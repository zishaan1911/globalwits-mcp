"""Check a client email against the workbook it carries, with the AI (agy first), before it is sent.

The reviewer sees the email text and what the attached workbooks really hold: every sheet's first rows,
how many companies are named, which data sources the rows come from. It answers with one of:

* "send": the email is accurate and goes out as written;
* "revise": the corrected text goes out instead. Where the data cannot support a claim, the corrected email says so
  plainly to the client ("company names are not available in this data"), rather than holding the email back.

When the AI cannot be reached the email goes out as written, and the failure is logged.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import logging
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

log = logging.getLogger("globalwits.review")

ROWS_PER_SHEET = 12
MAX_FACTS_CHARS = 24_000
NAME_COLUMNS = ("purchaser", "supplier", "customer", "buyer", "importer", "exporter")
UNNAMED = {"", "unknown", "none", "nan", "n/a", "not disclosed"}

REVIEW_PROMPT = """You are the quality reviewer for APP Timber's trade-data emails. Before an email goes to a client,
check it against the data actually attached (given to you as `workbooks`). Catch anything that would mislead.

Check in particular:
- Every figure in the email (shipments, values, volumes, shares, counts of customers/suppliers, dates) matches the data.
- Rows from trade-statistics sources (data source names containing "Stats") are monthly totals, not shipments, and
  name no companies. The email must not call them shipments or count "NONE"/"Unknown" as a customer or supplier.
- Placeholder names (NONE, Unknown, blank) must never be presented as a company.
- Claims that something is missing (destinations, species, companies) must be true of the data.
- Shipping-manifest rows (bill of lading) often have no value or HS code: they are shipments, but carry no USD value.
- The email must not present partial coverage (one importing country's records) as a company's or a country's total.

Respond ONLY with one JSON object:
{
  "verdict": "send" | "revise",
  "issues": ["<each problem, short and specific>"],
  "revised_text": "<only for revise: the full corrected plain-text email, same structure and tone; else null>"
}
Use "send" when there is nothing material to fix. Otherwise use "revise" and return the whole corrected email:
- correct wrong figures from the data;
- remove claims the data does not support;
- where the client asked for something the data cannot give (company names, values, a complete total, recent
  months), say so plainly in the email in one short sentence, e.g. "Company names are not available in this data:
  these figures are national trade statistics." If the workbook is empty or unreadable, say the data is unavailable.
The email goes straight to the client: never address the reviewer, never mention this review."""


class Review(BaseModel):
    verdict: str = "send"
    issues: list[str] = Field(default_factory=list)
    revised_text: str | None = None
    reviewer: str = ""


def _cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, float):
        return round(value, 2)
    text = str(value)
    return text if len(text) <= 80 else text[:77] + "..."


def workbook_facts(path: Path) -> dict[str, Any]:
    """What a workbook really holds, compactly: per sheet its size, first rows, named companies and data sources."""
    import openpyxl

    facts: dict[str, Any] = {"file": path.name, "sheets": []}
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:  # the reviewer then tells the client the data is unavailable
        facts["error"] = f"could not open: {exc}"
        return facts
    for ws in wb.worksheets:
        rows = [[_cell(v) for v in row] for row in ws.iter_rows(values_only=True)]
        rows = [r for r in rows if any(v != "" for v in r)]
        sheet: dict[str, Any] = {"name": ws.title, "rows": len(rows), "first_rows": rows[:ROWS_PER_SHEET]}
        header_at = next((i for i, r in enumerate(rows[:6]) if sum(1 for v in r if isinstance(v, str) and v) >= 3), None)
        if header_at is not None:
            header = [str(v) for v in rows[header_at]]
            body = rows[header_at + 1 :]
            for idx, name in enumerate(header):
                low = name.lower()
                values = [str(r[idx]).strip() for r in body if idx < len(r)]
                if any(key in low for key in NAME_COLUMNS) and values:
                    named = {v for v in values if v.lower() not in UNNAMED}
                    sheet.setdefault("companies", {})[name] = {"rows": len(values), "distinct_named": len(named)}
                if low == "data source" and values:
                    counts: dict[str, int] = {}
                    for v in values:
                        counts[v] = counts.get(v, 0) + 1
                    sheet["data_sources"] = counts
        facts["sheets"].append(sheet)
    wb.close()
    return facts


def _facts_text(attachments: list[Path]) -> str:
    text = json.dumps([workbook_facts(p) for p in attachments], ensure_ascii=False, default=str)
    return text if len(text) <= MAX_FACTS_CHARS else text[:MAX_FACTS_CHARS] + " ...(truncated)"


async def _ask(subject: str, text: str, attachments: list[Path]) -> Review:
    from globalwits_mcp.reporting.llm import llm_json, llm_provider

    user = json.dumps({"subject": subject, "email_text": text}, ensure_ascii=False) + "\nworkbooks: " + _facts_text(attachments)
    raw = await llm_json(REVIEW_PROMPT, user, timeout_s=120.0)
    verdict = str(raw.get("verdict") or "").lower()
    if verdict not in ("send", "revise"):
        raise ValueError(f"reviewer gave no verdict: {raw!r}"[:300])
    revised = raw.get("revised_text") or None
    if verdict == "revise" and not (isinstance(revised, str) and revised.strip()):
        verdict = "send"  # asked to fix it but gave no fixed text: nothing better to send
    issues = [str(i) for i in (raw.get("issues") or []) if str(i).strip()]
    return Review(verdict=verdict, issues=issues, revised_text=revised if verdict == "revise" else None, reviewer=llm_provider() or "")


def review_email(subject: str, text: str, attachments: list[Path]) -> Review:
    """Review synchronously; safe from any thread, with or without a running event loop."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            return pool.submit(asyncio.run, _ask(subject, text, attachments)).result()
        except Exception as exc:
            log.warning("Review could not run; sending the email as written: %s", exc)
            return Review(verdict="send", issues=[f"review unavailable: {str(exc)[:200]}"])


def text_to_html(text: str) -> str:
    """A plain rendering of revised text, so the HTML part never contradicts it."""
    import html

    parts, items = [], []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("- ", "• ")):
            items.append(f"<li style='margin:3px 0'>{html.escape(stripped[2:])}</li>")
            continue
        if items:
            parts.append("<ul style='margin:0 0 8px;padding-left:18px'>" + "".join(items) + "</ul>")
            items = []
        if stripped:
            parts.append(f"<p style='margin:0 0 10px;line-height:1.5'>{html.escape(stripped)}</p>")
    if items:
        parts.append("<ul style='margin:0 0 8px;padding-left:18px'>" + "".join(items) + "</ul>")
    return "<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#0f172a;max-width:680px'>" + "".join(parts) + "</div>"
