"""AI Trade & Commercial Decision Advisor with on-demand custom Excel workbook generation.

Triggered via email (`Globalwits: Ask ...` / `Globalwits: Advisor ...` / `Ask: ...`), this engine:
1. Plans 0 to 4 targeted GlobalWits queries needed to answer the user's decision question.
2. Fetches data via the monthly TradeStore cache and computes comparable trade/pricing metrics.
3. Synthesizes a responsible, balanced commercial recommendation (direct answer, numbers,
   risks & trade-offs, concrete next steps) plus custom AI-designed Excel tables.
4. Builds a polished custom `.xlsx` workbook whenever live data is pulled or requested.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
import html
import json
from pathlib import Path
import re
from typing import Any

from openpyxl import Workbook
from openpyxl.utils import get_column_letter
import pandas as pd

from globalwits_mcp.config import GlobalWitsSettings, get_settings
from globalwits_mcp.reporting import theme
from globalwits_mcp.reporting.companies import display_name
from globalwits_mcp.reporting.country_groups import load_country_groups
from globalwits_mcp.reporting.hs_catalog import load_hs_catalog
from globalwits_mcp.reporting.llm import llm_json, llm_provider
from globalwits_mcp.reporting.specs import spec_for
from globalwits_mcp.reporting.species_classifier import classify_records_species, refine_species_by_origin
from globalwits_mcp.reporting.templates import load_templates, resolve_date_window
from globalwits_mcp.reporting.trade_store import TradeStore, fetch_with_store
from globalwits_mcp.scraper.client import GlobalWitsClient
from globalwits_mcp.scraper.sources import without_double_counting
from globalwits_mcp.scraper.models import SearchQuery, ShipmentRecord

ADVISOR_PLANNER_PROMPT = """You are the senior AI Trade & Commercial Decision Advisor for APP Timber.
Read the user's question and any prior thread history, then decide how to answer responsibly using trade data.

Respond ONLY with a single JSON object:

Option A — Pull live/cached GlobalWits data to answer with evidence (1 to 4 targeted queries):
{
  "mode": "query_and_advise",
  "title": "<short title for this analysis>",
  "queries": [
    {
      "label": "<short slice label, e.g. 'Germany Oak'>",
      "hs_codes": ["440791"],
      "origin_group": "<group id or null>",
      "origin_countries": ["GERMANY"],
      "destination_group": "<group id or null>",
      "destination_countries": ["INDONESIA"],
      "buyer": "<company or null>",
      "supplier": "<company or null>",
      "date_window": "last_12_months | last_6_months | last_90_days | last_30_days | ytd | previous_year | custom",
      "start_date": "YYYY-MM-DD or null",
      "end_date": "YYYY-MM-DD or null"
    }
  ]
}

Option B — Answer directly without pulling new data (e.g. follow-up question on data already in thread_history, or general timber trade strategy):
{
  "mode": "answer_direct",
  "title": "<short title>",
  "attach_workbook": false
}

Option C — Ask 1 concise clarifying question ONLY if the question cannot be answered or queried without more info:
{
  "mode": "clarify",
  "question": "<short, direct question>"
}

Rules:
- Map product names (MDF, Oak, Pine, Plywood, Veneer, Logs) to Chapter 44 HS codes from the provided catalog.
- Country names MUST be uppercase English names (e.g. "GERMANY", "POLAND", "INDONESIA").
- Default date_window to "last_12_months" for strategic/sourcing questions unless another period is mentioned.
- Keep queries focused (max 4 slices) so the answer returns fast."""

ADVISOR_SYNTHESIS_PROMPT = """You are the senior AI Trade & Commercial Decision Advisor for APP Timber.
Help the user make a responsible, well-informed commercial decision using the real shipment data provided (and any prior thread history).

Respond ONLY with a single JSON object:
{
  "headline": "<1-sentence bottom-line recommendation>",
  "direct_answer": "<2-4 sentence clear, balanced answer directly addressing the user's question>",
  "key_findings": ["<data-backed bullet 1>", "<bullet 2>", "<bullet 3>", "<bullet 4>"],
  "risks_and_tradeoffs": ["<supply, concentration, quality, or price risk 1>", "<risk 2>"],
  "recommended_actions": ["<concrete next step 1>", "<next step 2>"],
  "custom_tables": [
    {
      "sheet_name": "<short Excel tab name <= 28 chars>",
      "title": "<table heading>",
      "headers": ["Col 1", "Col 2", "..."],
      "rows": [["val", 123, "..."]]
    }
  ]
}

Rules:
- Cite exact figures ($/m³, m³, USD, shipment counts, partner share %) strictly from the provided data. Never invent numbers.
- Be transparent about data caveats (e.g., low shipment count, estimated volumes, missing specs).
- Each slice lists its destinations (top_destinations); report them, and never say destinations are missing when that list has entries.
- shipments_without_value counts bill-of-lading records, which name the parties and the cargo but carry no USD value: count them as shipments, and do not let them lower averages or buyer shares.
- The data is a mix of national customs records and shipping manifests, not one country's complete exports: say so when the user asks for a company's total exports.
- Design 1-2 clean custom_tables tailored to the user's exact question when data is present (empty list [] if no data was pulled)."""


def _summarize_slice(label: str, records: list[ShipmentRecord]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    ledger: list[dict[str, Any]] = []
    for r in records:
        spec = spec_for(r)
        species = refine_species_by_origin(r.species or "Unspecified Timber", r.origin_country)
        vol = spec.volume_m3 if spec.volume_m3 and spec.volume_m3 > 0 else None
        val = float(r.value_usd or 0.0)
        price = (val / vol) if (vol and val > 0) else None
        ledger.append(
            {
                "Slice": label,
                "Date": str(r.shipment_date or ""),
                "Month": r.shipment_date.strftime("%Y-%m") if r.shipment_date else "",
                "Customer": display_name(r.importer) or "Unknown",
                "Supplier": display_name(r.exporter) or "Unknown",
                "Species / Panel": species,
                "Origin": (r.origin_country or "").title(),
                "Destination": (r.destination_country or "").title(),
                "Grade": spec.grade or "",
                "Thickness": spec.thickness or "",
                "Volume (m³)": round(vol, 2) if vol else None,
                "Value (USD)": round(val, 2),
                "Price ($/m³)": round(price, 2) if price else None,
                "HS Code": r.hs_code or "",
            }
        )

    df = pd.DataFrame(ledger)
    if df.empty:
        return {"label": label, "shipments": 0, "total_value_usd": 0.0, "total_volume_m3": 0.0}, ledger

    total_val = float(df["Value (USD)"].sum())
    total_vol = float(df["Volume (m³)"].dropna().sum())
    prices = df["Price ($/m³)"].dropna()
    def _ranked(column: str) -> list[dict[str, Any]]:
        """By value, then by shipments: bill-of-lading records name the parties but carry no value."""
        grouped = df.groupby(column).agg(val=("Value (USD)", "sum"), n=("Value (USD)", "size"))
        return [
            {
                "name": str(k),
                "shipments": int(r["n"]),
                "value_usd": round(float(r["val"]), 2),
                "share_pct": round(float(r["val"]) / total_val * 100, 1) if total_val else 0,
            }
            for k, r in grouped.sort_values(["val", "n"], ascending=False).head(8).iterrows()
        ]

    top_buyers = _ranked("Customer")
    top_suppliers = [
        {"name": str(k), "value_usd": round(float(v), 2), "share_pct": round(float(v) / total_val * 100, 1) if total_val else 0}
        for k, v in df.groupby("Supplier")["Value (USD)"].sum().sort_values(ascending=False).head(8).items()
    ]
    top_species = [
        {
            "species": str(k),
            "value_usd": round(float(r["val"]), 2),
            "volume_m3": round(float(r["vol"]), 2),
            "avg_usd_m3": round(float(r["val"]) / float(r["vol"]), 2) if r["vol"] > 0 else None,
        }
        for k, r in df.groupby("Species / Panel").agg(val=("Value (USD)", "sum"), vol=("Volume (m³)", "sum")).sort_values("val", ascending=False).head(8).iterrows()
    ]
    monthly = [
        {"month": str(k), "value_usd": round(float(r["val"]), 2), "volume_m3": round(float(r["vol"]), 2)}
        for k, r in df[df["Month"] != ""].groupby("Month").agg(val=("Value (USD)", "sum"), vol=("Volume (m³)", "sum")).sort_index().iterrows()
    ]

    summary = {
        "label": label,
        "shipments": len(df),
        "shipments_without_value": int((df["Value (USD)"] <= 0).sum()),
        "top_destinations": _ranked("Destination"),
        "total_value_usd": round(total_val, 2),
        "total_volume_m3": round(total_vol, 2),
        "avg_usd_m3": round(total_val / total_vol, 2) if total_vol > 0 else None,
        "median_usd_m3": round(float(prices.median()), 2) if not prices.empty else None,
        "p25_usd_m3": round(float(prices.quantile(0.25)), 2) if not prices.empty else None,
        "p75_usd_m3": round(float(prices.quantile(0.75)), 2) if not prices.empty else None,
        "unique_buyers": int(df["Customer"].nunique()),
        "unique_suppliers": int(df["Supplier"].nunique()),
        "top_buyers": top_buyers,
        "top_suppliers": top_suppliers,
        "top_species": top_species,
        "monthly": monthly,
    }
    return summary, ledger


def build_advisor_workbook(
    *,
    title: str,
    question: str,
    synthesis: dict[str, Any],
    slice_summaries: list[dict[str, Any]],
    ledger_rows: list[dict[str, Any]],
    output_path: Path,
) -> Path:
    """Build a custom Decision Memo + AI-designed tables + Underlying Data Excel workbook."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()

    # 1. Decision Memo sheet
    ws = wb.active
    ws.title = "Decision Memo"
    ws.views.sheetView[0].showGridLines = False
    ws.merge_cells("A1:G1")
    c1 = ws.cell(1, 1, f"AI Decision Memo — {title}")
    c1.font, c1.fill, c1.alignment = theme.FONT_TITLE, theme.FILL_TITLE, theme.ALIGN_LEFT
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:G2")
    c2 = ws.cell(2, 1, f"Question: {question[:140]}  ·  Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}")
    c2.font, c2.fill, c2.alignment = theme.FONT_SUBTITLE, theme.FILL_TITLE, theme.ALIGN_LEFT
    ws.row_dimensions[2].height = 18

    row_ptr = 4
    if synthesis.get("headline"):
        ws.merge_cells(start_row=row_ptr, start_column=1, end_row=row_ptr, end_column=7)
        ch = ws.cell(row_ptr, 1, str(synthesis["headline"]))
        ch.font, ch.fill = theme.FONT_GROUP, theme.FILL_GROUP
        ws.row_dimensions[row_ptr].height = 24
        row_ptr += 2

    if synthesis.get("direct_answer"):
        ws.cell(row_ptr, 1, "Recommendation").font = theme.FONT_SECTION
        row_ptr += 1
        ws.merge_cells(start_row=row_ptr, start_column=1, end_row=row_ptr, end_column=7)
        ca = ws.cell(row_ptr, 1, str(synthesis["direct_answer"]))
        ca.font = theme.FONT_BODY
        ca.alignment = theme.Alignment(horizontal="left", vertical="top", wrap_text=True)
        ws.row_dimensions[row_ptr].height = 46
        row_ptr += 2

    if slice_summaries:
        ws.cell(row_ptr, 1, "Data Summary by Slice").font = theme.FONT_SECTION
        row_ptr += 1
        headers = ["Slice", "Shipments", "Volume (m³)", "Value (USD)", "Avg $/m³", "Median $/m³", "Buyers / Suppliers"]
        for ci, h in enumerate(headers, start=1):
            c = ws.cell(row_ptr, ci, h)
            c.font, c.fill, c.alignment, c.border = theme.FONT_HEADER, theme.FILL_HEADER, theme.ALIGN_CENTER, theme.BORDER_CELL
        row_ptr += 1
        for i, s in enumerate(slice_summaries):
            fill = theme.FILL_ZEBRA if i % 2 == 1 else None
            vals = [
                s["label"],
                s["shipments"],
                s["total_volume_m3"],
                s["total_value_usd"],
                s.get("avg_usd_m3"),
                s.get("median_usd_m3"),
                f"{s.get('unique_buyers', 0)} / {s.get('unique_suppliers', 0)}",
            ]
            fmts = {2: theme.FMT_INT, 3: theme.FMT_M3, 4: theme.FMT_USD0, 5: theme.FMT_USD, 6: theme.FMT_USD}
            for ci, v in enumerate(vals, start=1):
                c = ws.cell(row_ptr, ci, v)
                c.font, c.border = theme.FONT_BODY, theme.BORDER_CELL
                if fill:
                    c.fill = fill
                if ci in fmts:
                    c.number_format = fmts[ci]
                    c.alignment = theme.ALIGN_RIGHT
                else:
                    c.alignment = theme.ALIGN_LEFT
            row_ptr += 1
        row_ptr += 1

    for sec_title, key in (
        ("Key Findings", "key_findings"),
        ("Risks & Trade-Offs", "risks_and_tradeoffs"),
        ("Recommended Next Steps", "recommended_actions"),
    ):
        items = [str(x) for x in (synthesis.get(key) or []) if x]
        if not items:
            continue
        ws.cell(row_ptr, 1, sec_title).font = theme.FONT_SECTION
        row_ptr += 1
        for item in items:
            ws.merge_cells(start_row=row_ptr, start_column=1, end_row=row_ptr, end_column=7)
            c = ws.cell(row_ptr, 1, f"• {item}")
            c.font = theme.FONT_BODY
            row_ptr += 1
        row_ptr += 1

    for ci, w in enumerate((26, 14, 15, 16, 14, 14, 18), start=1):
        ws.column_dimensions[get_column_letter(ci)].width = w

    # 2. Custom AI-designed tables
    used_names = {"Decision Memo", "Underlying Data"}
    for idx, tbl in enumerate(synthesis.get("custom_tables") or []):
        if not isinstance(tbl, dict) or not tbl.get("headers") or not tbl.get("rows"):
            continue
        raw_name = re.sub(r"[\[\]:*?/\\]", "", str(tbl.get("sheet_name") or f"Analysis {idx + 1}")).strip()[:28] or f"Analysis {idx + 1}"
        name = raw_name
        n = 2
        while name in used_names:
            name = f"{raw_name[:25]} {n}"
            n += 1
        used_names.add(name)

        ws_t = wb.create_sheet(name)
        headers = [str(h) for h in tbl["headers"]]
        ncols = max(1, len(headers))
        ws_t.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncols)
        ct = ws_t.cell(1, 1, str(tbl.get("title") or name))
        ct.font, ct.fill, ct.alignment = theme.FONT_TITLE, theme.FILL_TITLE, theme.ALIGN_LEFT
        ws_t.row_dimensions[1].height = 24

        for ci, h in enumerate(headers, start=1):
            c = ws_t.cell(3, ci, h)
            c.font, c.fill, c.alignment, c.border = theme.FONT_HEADER, theme.FILL_HEADER, theme.ALIGN_CENTER, theme.BORDER_CELL
        for ri, rvals in enumerate(tbl["rows"], start=4):
            fill = theme.FILL_ZEBRA if ri % 2 == 1 else None
            for ci, v in enumerate(list(rvals)[:ncols], start=1):
                c = ws_t.cell(ri, ci, v)
                c.font, c.border = theme.FONT_BODY, theme.BORDER_CELL
                if fill:
                    c.fill = fill
                if isinstance(v, (int, float)):
                    c.alignment = theme.ALIGN_RIGHT
        for ci in range(1, ncols + 1):
            ws_t.column_dimensions[get_column_letter(ci)].width = 18

    # 3. Underlying Data ledger
    if ledger_rows:
        ws_d = wb.create_sheet("Underlying Data")
        cols = list(ledger_rows[0].keys())
        for ci, h in enumerate(cols, start=1):
            c = ws_d.cell(1, ci, h)
            c.font, c.fill, c.alignment, c.border = theme.FONT_HEADER, theme.FILL_HEADER, theme.ALIGN_CENTER, theme.BORDER_CELL
        for ri, row in enumerate(ledger_rows, start=2):
            for ci, k in enumerate(cols, start=1):
                c = ws_d.cell(ri, ci, row.get(k))
                c.font, c.border = theme.FONT_BODY, theme.BORDER_CELL
        for ci in range(1, len(cols) + 1):
            ws_d.column_dimensions[get_column_letter(ci)].width = 18

    wb.save(output_path)
    return output_path


def _format_advisor_email(title: str, synthesis: dict[str, Any], attachment: Path | None) -> tuple[str, str]:
    headline = str(synthesis.get("headline") or title)
    direct = str(synthesis.get("direct_answer") or "")
    findings = [str(x) for x in (synthesis.get("key_findings") or []) if x]
    risks = [str(x) for x in (synthesis.get("risks_and_tradeoffs") or []) if x]
    actions = [str(x) for x in (synthesis.get("recommended_actions") or []) if x]

    text_lines = [headline, ""]
    if direct:
        text_lines += [direct, ""]
    if findings:
        text_lines += ["Key Findings:"] + [f"  - {x}" for x in findings] + [""]
    if risks:
        text_lines += ["Risks & Trade-Offs:"] + [f"  - {x}" for x in risks] + [""]
    if actions:
        text_lines += ["Recommended Next Steps:"] + [f"  - {x}" for x in actions] + [""]
    if attachment:
        text_lines.append(f"Attached custom workbook: {attachment.name}")
    text_lines.append("(Reply in this thread to drill deeper, adjust filters, or save this as a recurring template.)")

    html_parts = [
        "<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#0f172a;max-width:680px'>",
        f"<h2 style='margin:0 0 6px;font-size:17px;color:#1b365d'>{html.escape(headline)}</h2>",
    ]
    if direct:
        html_parts.append(f"<p style='margin:0 0 12px;line-height:1.5'>{html.escape(direct)}</p>")
    for sec_title, items in (("Key Findings", findings), ("Risks & Trade-Offs", risks), ("Recommended Next Steps", actions)):
        if not items:
            continue
        html_parts.append(f"<h3 style='margin:12px 0 4px;font-size:14px;color:#1b365d'>{html.escape(sec_title)}</h3><ul style='margin:0 0 8px;padding-left:18px'>")
        html_parts += [f"<li style='margin:3px 0'>{html.escape(x)}</li>" for x in items]
        html_parts.append("</ul>")
    if attachment:
        html_parts.append(f"<p style='margin-top:12px'><strong>Attached workbook:</strong> {html.escape(attachment.name)}</p>")
    html_parts.append("<p style='color:#64748b;font-size:12px'>Reply in this thread to refine filters, ask follow-up questions, or save as a recurring template.</p></div>")
    return "\n".join(text_lines), "".join(html_parts)


async def handle_advisor_email(
    *,
    subject: str,
    body: str,
    thread_history: list[dict[str, Any]],
    on_start_queries: Any = None,
    cfg: GlobalWitsSettings | None = None,
) -> dict[str, Any]:
    """Run the AI Trade Decision Advisor for an incoming email and return action/reply/attachments/memory."""
    cfg = cfg or get_settings()
    if not llm_provider():
        return {
            "kind": "error",
            "text": "The AI Decision Advisor requires an AI provider (Antigravity CLI `agy`, `GEMINI_API_KEY`, or `OPENAI_API_KEY`).",
        }

    templates = load_templates(cfg.report_configs_dir)
    cg = load_country_groups()
    catalog = load_hs_catalog()
    planner_input = {
        "today": date.today().isoformat(),
        "saved_templates": [{"name": t.name, "title": t.title, "hs_codes": t.hs_codes} for t in templates.values()],
        "country_groups": [{"name": k, "label": cg.labels.get(k, k), "countries": v} for k, v in cg.groups.items()],
        "hs_catalog": catalog.summary_by_category(),
        "thread_history": thread_history,
        "latest_email": {"subject": subject, "body": body},
    }
    plan = await llm_json(ADVISOR_PLANNER_PROMPT, json.dumps(planner_input, ensure_ascii=False), timeout_s=45.0)
    mode = str(plan.get("mode") or "answer_direct").lower()
    title = str(plan.get("title") or subject or "Trade Advisory").strip()

    if mode == "clarify":
        return {
            "kind": "clarify",
            "question": str(plan.get("question") or "Could you clarify which product, origin/destination, or decision you're weighing?"),
        }

    slice_summaries: list[dict[str, Any]] = []
    ledger_rows: list[dict[str, Any]] = []
    planned_queries = (plan.get("queries") or [])[:4] if mode == "query_and_advise" else []

    if planned_queries:
        if on_start_queries:
            await on_start_queries(title, [str(q.get("label") or "Query") for q in planned_queries])
        client = GlobalWitsClient(settings=cfg)
        store = TradeStore(cfg.state_dir / "trade_store")
        for idx, pq in enumerate(planned_queries, start=1):
            label = str(pq.get("label") or f"Slice {idx}")
            win = str(pq.get("date_window") or "last_12_months")
            s_dt = date.fromisoformat(pq["start_date"]) if pq.get("start_date") else None
            e_dt = date.fromisoformat(pq["end_date"]) if pq.get("end_date") else None
            if win != "custom" and (s_dt is None or e_dt is None):
                s_dt, e_dt = resolve_date_window(win)  # type: ignore[arg-type]
            origins = cg.expand(countries=list(pq.get("origin_countries") or []), group=pq.get("origin_group"))
            dests = cg.expand(countries=list(pq.get("destination_countries") or []), group=pq.get("destination_group"))
            raw_hs = [str(c).strip() for c in (pq.get("hs_codes") or []) if str(c).strip()]
            if pq.get("buyer") or pq.get("supplier"):
                # A company search is narrow already, and bill-of-lading sources (e.g. Global Shipping)
                # record no HS code: filtering by product would drop all of their shipments.
                raw_hs = []
            expanded_hs = catalog.expand_codes(raw_hs, expand_4digit=True) if raw_hs else []
            q = SearchQuery(
                hs_codes=expanded_hs,
                origin_countries=origins,
                destination_countries=dests,
                buyer=pq.get("buyer") or None,
                supplier=pq.get("supplier") or None,
                start_date=s_dt,
                end_date=e_dt,
                limit=None,
            )
            recs, _ = await fetch_with_store(store, q, lambda fq: client.search_shipments(fq))
            recs, set_aside = without_double_counting(recs)
            if recs:
                await classify_records_species(recs, cache_path=cfg.state_dir / "species_cache.json")
            summary, ledger = _summarize_slice(label, recs)
            if set_aside:
                summary["statistics_left_out"] = {
                    "rows": len(set_aside),
                    "value_usd": round(sum(r.value_usd or 0 for r in set_aside), 2),
                    "why": "trade statistics counting the same trade as the shipment records; not added to totals",
                }
            slice_summaries.append(summary)
            ledger_rows.extend(ledger)

    synth_input = {
        "question": f"{subject}\n{body}".strip(),
        "thread_history": thread_history,
        "data_slices": slice_summaries,
    }
    synthesis = await llm_json(ADVISOR_SYNTHESIS_PROMPT, json.dumps(synth_input, ensure_ascii=False), timeout_s=60.0)

    attachments: list[Path] = []
    if slice_summaries or plan.get("attach_workbook"):
        now = datetime.now(timezone.utc)
        slug = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:36] or "advisor"
        out_path = cfg.reports_dir / now.strftime("%Y-%m-%d") / f"advisor_{slug}_{now.strftime('%H%M%S')}.xlsx"
        build_advisor_workbook(
            title=title,
            question=f"{subject} — {body}".strip(),
            synthesis=synthesis,
            slice_summaries=slice_summaries,
            ledger_rows=ledger_rows,
            output_path=out_path,
        )
        attachments.append(out_path)

    text, html_body = _format_advisor_email(title, synthesis, attachments[0] if attachments else None)
    return {
        "kind": "advise",
        "title": title,
        "text": text,
        "html": html_body,
        "attachments": attachments,
        "memory": {
            "mode": "advisor",
            "title": title,
            "headline": synthesis.get("headline"),
            "data_slices": slice_summaries,
        },
    }
