"""`globalwits-mail`: Natural-language Email-to-Report IMAP bot + recurring report scheduler.

Zero public web server, tunnels, or rigid email formatting required. Authorized team members
can email the mailbox in plain English (or any format). An AI parser extracts the report
parameters (or replies in-thread with a short clarifying question if anything is unclear),
runs the GlobalWits query, and replies-all with the formatted `.xlsx` workbook attached.

CLI:
    globalwits-mail run                        run the IMAP inbox listener + scheduler loop
    globalwits-mail check-once                 process unread report emails once and exit
    globalwits-mail test-email [address]       send a test email to verify SMTP settings
    globalwits-mail autostart on|off           start automatically when you log in
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import email
from email.header import decode_header
from email.message import Message
from email.utils import getaddresses, parseaddr
import imaplib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

from globalwits_mcp import contacts, jobs, mailer, schedules
from globalwits_mcp.config import GlobalWitsSettings, get_settings
from globalwits_mcp.reporting.country_groups import load_country_groups
from globalwits_mcp.reporting.hs_catalog import load_hs_catalog
from globalwits_mcp.reporting.llm import llm_json, llm_provider
from globalwits_mcp.reporting.templates import ReportTemplate, load_templates

TASK_NAME = "GlobalWits Mail Bot"
SYSTEMD_UNIT = "globalwits-mail.service"

WINDOW_ALIASES: dict[str, str] = {
    "last 7 days": "last_7_days",
    "7 days": "last_7_days",
    "last 30 days": "last_30_days",
    "30 days": "last_30_days",
    "last 90 days": "last_90_days",
    "90 days": "last_90_days",
    "last 6 months": "last_6_months",
    "6 months": "last_6_months",
    "last 12 months": "last_12_months",
    "12 months": "last_12_months",
    "last year": "last_12_months",
    "ytd": "ytd",
    "year to date": "ytd",
    "previous month": "previous_month",
    "last month": "previous_month",
    "previous quarter": "previous_quarter",
    "last quarter": "previous_quarter",
    "previous year": "previous_year",
    "previous 6 months": "previous_6_months",
    "previous 12 months": "previous_12_months",
}

VALID_WINDOWS = set(WINDOW_ALIASES.values()) | {"custom"}

SPLIT_ALIASES: dict[str, str] = {
    "none": "none",
    "no": "none",
    "destination": "destination_country",
    "destination_country": "destination_country",
    "purchasing": "destination_country",
    "buyer_country": "destination_country",
    "origin": "origin_country",
    "origin_country": "origin_country",
}

_DATE_RANGE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\s*(?:to|\.\.|-)\s*(\d{4}-\d{2}-\d{2})", re.IGNORECASE)

AI_EMAIL_SYSTEM_PROMPT = """You are the GlobalWits Trade Intelligence email assistant for APP Timber.
Read the user's email (and any prior messages in the thread) and decide what action to take.

Respond ONLY with a single JSON object matching one of these shapes:

1) Run a report (when you have at least a matching template OR at least one concrete filter like HS codes, product, country, buyer, or supplier):
{
  "action": "run",
  "template_name": "<exact template name or null>",
  "title": "<short human title for the report>",
  "hs_codes": ["4407", ...],
  "origin_group": "<exact country group name or null>",
  "origin_countries": ["GERMANY", ...],
  "destination_group": "<exact country group name or null>",
  "destination_countries": ["INDONESIA", ...],
  "buyer": "<buyer name or null>",
  "supplier": "<supplier name or null>",
  "date_window": "last_6_months | last_30_days | last_90_days | last_12_months | ytd | last_7_days | previous_month | previous_quarter | previous_year | previous_6_months | previous_12_months | custom",
  "start_date": "YYYY-MM-DD or null (only when date_window is custom)",
  "end_date": "YYYY-MM-DD or null (only when date_window is custom)",
  "split_by": "none | destination_country | origin_country",
  "extra_to": ["email@domain.com"],
  "extra_cc": ["email@domain.com"]
}

2) Build a Company 360° Dossier (when the user asks to profile / analyze a specific buyer or supplier company):
{
  "action": "dossier",
  "company_name": "<company name>",
  "role": "auto | buyer | supplier",
  "date_window": "last_12_months | last_6_months | ytd | custom",
  "hs_codes": []
}

3) Manage templates, schedules, or Address Book contacts (save template, schedule, list/pause/resume/edit/delete schedules, list/add/edit/delete contact groups):
{
  "action": "manage",
  "manage_op": "save_or_schedule | list_schedules | pause_schedule | resume_schedule | edit_schedule | delete_schedule | list_contacts | save_contact | delete_contact",
  "target_id": "<exact schedule id or contact id from context when editing/pausing/resuming/deleting, or null>",
  "contact": {
    "name": "<group name>",
    "emails": ["a@co.com"],
    "append": true,
    "notes": ""
  },
  "save_template": true,
  "schedule": {
    "name": "<short schedule name>",
    "frequency": "daily | weekly | monthly | quarterly | yearly",
    "weekday": 0,
    "day_of_month": 1,
    "month_of_year": 1,
    "time_hhmm": "07:00",
    "date_window": "auto"
  },
  "template_name": "<existing template name or null>",
  "title": "<short human title for the template>",
  "hs_codes": ["4407", ...],
  "origin_group": "<exact country group name or null>",
  "origin_countries": ["GERMANY", ...],
  "destination_group": "<exact country group name or null>",
  "destination_countries": ["INDONESIA", ...],
  "buyer": "<buyer name or null>",
  "supplier": "<supplier name or null>",
  "date_window": "last_6_months",
  "split_by": "none | destination_country | origin_country",
  "extra_to": ["email@domain.com"],
  "extra_cc": ["email@domain.com"]
}
(Set "schedule": null if only saving a template. Copy report filters from thread_history's last_report when the user says "this".)

4) Ask a concise clarifying question (ONLY when the request is genuinely ambiguous or missing essential info like what product/template or trade flow they want):
{
  "action": "clarify",
  "question": "<short, friendly, direct question to email back>"
}

4) List available templates / explain how to request reports:
{
  "action": "help"
}

5) Not a report request at all (newsletter, auto-reply, unrelated email):
{
  "action": "ignore"
}

Rules:
- Be helpful and practical: if the user gives a product (like "MDF", "sawn oak", "plywood", "logs") and a country, map it to the matching Chapter 44 HS codes from the catalog provided and set action="run" rather than asking unnecessary questions.
- If no time period is specified on a custom report, default date_window to "last_6_months" (do NOT clarify just for a default period).
- Country names MUST be uppercase English names (e.g. "INDONESIA", "GERMANY", "UNITED STATES", "SYRIA").
- Use exact template_name / origin_group / destination_group IDs from the provided lists when they match.
"""


@dataclass
class ParsedEmailRequest:
    """Structured action/parameters extracted from an incoming email."""

    kind: str  # "run" | "dossier" | "manage" | "clarify" | "help" | "ignore"
    question: str | None = None
    company_name: str | None = None
    company_role: str = "auto"
    manage_op: str = "save_or_schedule"
    target_id: str | None = None
    contact_payload: dict[str, Any] | None = None
    save_template: bool = False
    schedule: dict[str, Any] | None = None
    template_name: str | None = None
    title: str | None = None
    hs_codes: list[str] = field(default_factory=list)
    origin_group: str | None = None
    origin_countries: list[str] = field(default_factory=list)
    destination_group: str | None = None
    destination_countries: list[str] = field(default_factory=list)
    buyer: str | None = None
    supplier: str | None = None
    date_window: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    split_by: str | None = None
    extra_to: list[str] = field(default_factory=list)
    extra_cc: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Thread state store (for multi-turn AI clarification replies)
# ---------------------------------------------------------------------------


def _threads_path(cfg: GlobalWitsSettings) -> Path:
    return cfg.state_dir / "inbox_threads.json"


def _load_threads(cfg: GlobalWitsSettings) -> dict[str, list[dict[str, str]]]:
    path = _threads_path(cfg)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_threads(cfg: GlobalWitsSettings, threads: dict[str, list[dict[str, str]]]) -> None:
    path = _threads_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep only the 200 most recent threads
    if len(threads) > 200:
        keys = list(threads.keys())[-200:]
        threads = {k: threads[k] for k in keys}
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(threads, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _thread_key(msg: Message) -> str:
    refs = (msg.get("References") or "").strip().split()
    if refs:
        return refs[0].strip()
    in_reply = (msg.get("In-Reply-To") or "").strip()
    if in_reply:
        return in_reply
    return (msg.get("Message-ID") or "").strip() or _decode_mime(msg.get("Subject")).lower()


# ---------------------------------------------------------------------------
# Email decoding & allowlist
# ---------------------------------------------------------------------------


def _decode_mime(raw: str | None) -> str:
    if not raw:
        return ""
    parts: list[str] = []
    for chunk, enc in decode_header(raw):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(enc or "utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts).strip()


def _extract_plain_body(msg: Message) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and "attachment" not in str(part.get("Content-Disposition") or ""):
                payload = part.get_payload(decode=True)
                if payload is not None:
                    charset = part.get_content_charset() or "utf-8"
                    return payload.decode(charset, errors="replace")
        return ""
    payload = msg.get_payload(decode=True)
    if payload is None:
        return str(msg.get_payload() or "")
    return payload.decode(msg.get_content_charset() or "utf-8", errors="replace")


def _strip_quoted_reply(text: str) -> str:
    lines: list[str] = []
    for line in (text or "").splitlines():
        s = line.strip()
        if s.startswith(">") or s in ("--", "---") or re.match(r"^on .+ wrote:$", s, re.IGNORECASE):
            break
        lines.append(line)
    return "\n".join(lines).strip()


def is_sender_allowed(sender_email: str, allowed_raw: str, smtp_user: str | None = None) -> bool:
    """Check whether `sender_email` matches the allowlist (exact address or `@domain.com`)."""
    addr = parseaddr(sender_email)[1].strip().lower()
    if not addr or "@" not in addr:
        return False
    rules = [r.strip().lower() for r in re.split(r"[,;\s]+", allowed_raw or "") if r.strip()]
    if not rules:
        return bool(smtp_user and addr == smtp_user.strip().lower())
    for rule in rules:
        if rule == "*":
            return True
        if rule.startswith("@"):
            if addr.endswith(rule):
                return True
        elif addr == rule:
            return True
    return False


# ---------------------------------------------------------------------------
# Deterministic fallback parser (used when no LLM is configured)
# ---------------------------------------------------------------------------


def _match_template(query: str, templates: dict[str, ReportTemplate]) -> str | None:
    q = query.strip().lower()
    if not q:
        return None
    for name, tmpl in templates.items():
        if q == name.lower() or q == tmpl.title.strip().lower():
            return name
    matches = [name for name, tmpl in templates.items() if q in name.lower() or q in tmpl.title.lower()]
    return matches[0] if len(matches) == 1 else None


def _parse_window(val: str) -> tuple[str | None, str | None, str | None]:
    clean = val.strip()
    m = _DATE_RANGE_RE.search(clean)
    if m:
        date.fromisoformat(m.group(1))
        date.fromisoformat(m.group(2))
        return "custom", m.group(1), m.group(2)
    norm = re.sub(r"[_\s]+", " ", clean.lower()).strip()
    if norm in WINDOW_ALIASES:
        return WINDOW_ALIASES[norm], None, None
    snake = norm.replace(" ", "_")
    if snake in VALID_WINDOWS:
        return snake, None, None
    raise ValueError(
        f"Unrecognized period '{val}'. Use e.g. 'last 6 months', 'previous month', 'ytd', or '2026-01-01 to 2026-12-15'."
    )


def _split_countries_or_group(raw: str, known_groups: set[str]) -> tuple[str | None, list[str]]:
    tokens = [t.strip() for t in re.split(r"[,;]+", raw) if t.strip()]
    if len(tokens) == 1 and tokens[0].lower() in known_groups:
        return tokens[0].lower(), []
    return None, [t.upper() for t in tokens]


def parse_report_email(
    subject: str,
    body: str,
    templates: dict[str, ReportTemplate],
    *,
    subject_prefix: str = "Report:",
    country_group_names: set[str] | None = None,
) -> ParsedEmailRequest | None:
    """Deterministic fallback parser for structured key:value emails when no LLM is available."""
    subj = (subject or "").strip()
    prefix = (subject_prefix or "").strip()
    if subj.lower().startswith("re:") or subj.lower().startswith("fwd:"):
        return None
    if prefix:
        if not subj.lower().startswith(prefix.lower()):
            return None
        tail = subj[len(prefix) :].strip()
    else:
        tail = re.sub(r"^report\s*:\s*", "", subj, flags=re.IGNORECASE).strip()

    if tail.lower() in ("help", "templates", "list", "?"):
        return ParsedEmailRequest(kind="help")

    groups = {g.lower() for g in (country_group_names or set())}
    req = ParsedEmailRequest(kind="run")
    if tail and tail.lower() not in ("custom", "ad-hoc", "adhoc"):
        matched = _match_template(tail, templates)
        if matched:
            req.template_name = matched
        else:
            req.title = tail

    for raw_line in _strip_quoted_reply(body).splitlines():
        line = raw_line.strip()
        if not line or ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = re.sub(r"[\s\-]+", "_", k.strip().lower())
        val = v.strip()
        if not val:
            continue
        if key in ("template", "report"):
            matched = _match_template(val, templates)
            if not matched:
                raise ValueError(f"Unknown template '{val}'.")
            req.template_name = matched
        elif key == "title":
            req.title = val
        elif key in ("hs", "hs_code", "hs_codes"):
            req.hs_codes = [c.strip() for c in re.split(r"[,;\s]+", val) if c.strip()]
        elif key in ("origin", "origins", "origin_country", "origin_countries", "from_country"):
            grp, countries = _split_countries_or_group(val, groups)
            req.origin_group = grp
            req.origin_countries = countries
        elif key in ("destination", "destinations", "dest", "purchasing", "country", "countries", "destination_country"):
            grp, countries = _split_countries_or_group(val, groups)
            req.destination_group = grp
            req.destination_countries = countries
        elif key in ("buyer", "purchaser", "importer", "customer"):
            req.buyer = val
        elif key in ("supplier", "exporter", "seller"):
            req.supplier = val
        elif key in ("period", "window", "date_window", "range"):
            win, s_dt, e_dt = _parse_window(val)
            req.date_window = win
            if s_dt:
                req.start_date = s_dt
            if e_dt:
                req.end_date = e_dt
        elif key in ("start", "start_date", "from"):
            date.fromisoformat(val)
            req.date_window = "custom"
            req.start_date = val
        elif key in ("end", "end_date", "to_date"):
            date.fromisoformat(val)
            req.date_window = "custom"
            req.end_date = val
        elif key in ("split", "split_by"):
            mapped = SPLIT_ALIASES.get(val.lower())
            if not mapped:
                raise ValueError(f"Unknown split '{val}'. Use none, destination, or origin.")
            req.split_by = mapped
        elif key == "to":
            req.extra_to.extend(mailer.parse_recipients(val))
        elif key == "cc":
            req.extra_cc.extend(mailer.parse_recipients(val))

    if not req.template_name and not (
        req.hs_codes
        or req.origin_group
        or req.origin_countries
        or req.destination_group
        or req.destination_countries
        or req.buyer
        or req.supplier
    ):
        return ParsedEmailRequest(
            kind="clarify",
            question="Which template, product/HS code, or country route would you like me to pull? "
            "(Reply with e.g. 'EU sawn timber to Indonesia for the last 6 months' or 'help' to see saved templates.)",
        )
    return req


# ---------------------------------------------------------------------------
# AI natural-language parser (primary path)
# ---------------------------------------------------------------------------


def _req_from_ai_dict(
    data: dict[str, Any],
    templates: dict[str, ReportTemplate],
    known_groups: set[str],
) -> ParsedEmailRequest:
    action = str(data.get("action") or "").strip().lower()
    if action == "ignore":
        return ParsedEmailRequest(kind="ignore")
    if action == "help":
        return ParsedEmailRequest(kind="help")
    if action == "clarify":
        q = str(data.get("question") or "").strip()
        return ParsedEmailRequest(
            kind="clarify",
            question=q or "Could you clarify which product, country route, or template you need for this report?",
        )

    if action == "dossier":
        comp = str(data.get("company_name") or "").strip()
        if not comp:
            return ParsedEmailRequest(kind="clarify", question="Which company would you like a 360° dossier on?")
        return ParsedEmailRequest(
            kind="dossier",
            company_name=comp,
            company_role=str(data.get("role") or "auto").lower(),
            date_window=str(data.get("date_window") or "last_12_months").lower(),
            hs_codes=[str(c).strip() for c in (data.get("hs_codes") or []) if str(c).strip()],
        )

    req = ParsedEmailRequest(kind="manage" if action == "manage" else "run")
    if action == "manage":
        req.manage_op = str(data.get("manage_op") or "save_or_schedule").strip().lower()
        req.target_id = str(data.get("target_id") or "").strip() or None
        if isinstance(data.get("contact"), dict):
            req.contact_payload = dict(data["contact"])
        req.save_template = bool(data.get("save_template"))
        if isinstance(data.get("schedule"), dict):
            req.schedule = dict(data["schedule"])
    raw_tmpl = data.get("template_name")
    if isinstance(raw_tmpl, str) and raw_tmpl.strip():
        matched = _match_template(raw_tmpl, templates)
        if matched:
            req.template_name = matched
    if isinstance(data.get("title"), str) and data["title"].strip():
        req.title = data["title"].strip()
    if isinstance(data.get("hs_codes"), list):
        req.hs_codes = [str(c).strip() for c in data["hs_codes"] if str(c).strip()]

    og = str(data.get("origin_group") or "").strip().lower()
    if og and og in known_groups:
        req.origin_group = og
    if isinstance(data.get("origin_countries"), list):
        req.origin_countries = [str(c).strip().upper() for c in data["origin_countries"] if str(c).strip()]

    dg = str(data.get("destination_group") or "").strip().lower()
    if dg and dg in known_groups:
        req.destination_group = dg
    if isinstance(data.get("destination_countries"), list):
        req.destination_countries = [str(c).strip().upper() for c in data["destination_countries"] if str(c).strip()]

    if isinstance(data.get("buyer"), str) and data["buyer"].strip():
        req.buyer = data["buyer"].strip()
    if isinstance(data.get("supplier"), str) and data["supplier"].strip():
        req.supplier = data["supplier"].strip()

    win = str(data.get("date_window") or "").strip().lower()
    if win in VALID_WINDOWS:
        req.date_window = win
    if req.date_window == "custom":
        for k in ("start_date", "end_date"):
            v = str(data.get(k) or "").strip()
            if v:
                date.fromisoformat(v)
                setattr(req, k, v)

    sb = str(data.get("split_by") or "").strip().lower()
    if sb in ("none", "destination_country", "origin_country"):
        req.split_by = sb

    try:
        if data.get("extra_to"):
            req.extra_to = mailer.parse_recipients(data["extra_to"])
        if data.get("extra_cc"):
            req.extra_cc = mailer.parse_recipients(data["extra_cc"])
    except ValueError:
        pass

    # Safety check: if AI returned "run" with zero filters and no template, ask to clarify instead
    if req.kind == "run" and not req.template_name and not (
        req.hs_codes
        or req.origin_group
        or req.origin_countries
        or req.destination_group
        or req.destination_countries
        or req.buyer
        or req.supplier
    ):
        return ParsedEmailRequest(
            kind="clarify",
            question="I didn't catch which product, HS code, country, or template you'd like in this report. Could you reply with a few details?",
        )
    return req


async def ai_parse_email_request(
    subject: str,
    body: str,
    templates: dict[str, ReportTemplate],
    *,
    thread_history: list[dict[str, str]] | None = None,
) -> ParsedEmailRequest:
    """Parse any free-form email (and thread history) using the configured LLM, with deterministic fallback."""
    cg = load_country_groups()
    known_groups = {k.lower() for k in cg.groups.keys()}

    if not llm_provider():
        parsed = parse_report_email(
            subject,
            body,
            templates,
            subject_prefix="",
            country_group_names=known_groups,
        )
        return parsed or ParsedEmailRequest(kind="ignore")

    catalog = load_hs_catalog()
    context = {
        "today": date.today().isoformat(),
        "saved_templates": [
            {
                "name": t.name,
                "title": t.title,
                "description": t.description,
                "hs_codes": t.hs_codes,
                "origin_group": t.origin_group,
                "destination_group": t.destination_group,
            }
            for t in templates.values()
        ],
        "country_groups": [
            {"name": k, "label": cg.labels.get(k, k), "countries": v} for k, v in cg.groups.items()
        ],
        "hs_catalog": catalog.summary_by_category(),
        "schedules": [
            {"id": s.id, "name": s.name, "template_name": s.template_name, "enabled": s.enabled, "summary": s.describe()}
            for s in schedules.load_schedules().values()
        ],
        "contacts": contacts.list_contacts(),
        "thread_history": thread_history or [],
        "latest_email": {
            "subject": subject,
            "body": _strip_quoted_reply(body),
        },
    }
    try:
        raw = await llm_json(AI_EMAIL_SYSTEM_PROMPT, json.dumps(context, ensure_ascii=False), timeout_s=45.0)
        return _req_from_ai_dict(raw, templates, known_groups)
    except Exception:
        logging.exception("AI email parser failed; falling back to structured parser")
        parsed = parse_report_email(
            subject,
            body,
            templates,
            subject_prefix="",
            country_group_names=known_groups,
        )
        return parsed or ParsedEmailRequest(
            kind="clarify",
            question="I couldn't quite parse that request. Could you reply with the template name or HS code + countries you want?",
        )


def format_help_reply(templates: dict[str, ReportTemplate]) -> str:
    """Plain-text help email explaining free-form requests and listing saved templates."""
    lines = [
        "GlobalWits Email-to-Report Assistant",
        "====================================",
        "",
        "Just email this address in plain English — no special format needed!",
        "Examples:",
        '  - "Send me the last 6 months of Indonesian MDF exports to Syria"',
        '  - "Run EU Sawn Timber to SEA for Malaysia only, previous quarter"',
        '  - "Show me German oak logs into Vietnam this year and cc john@apptimber.com"',
        "",
        "If anything is unclear, I will reply with a quick question and run the report once you answer.",
        "",
        "Saved templates:",
    ]
    for t in sorted(templates.values(), key=lambda x: x.title.lower()):
        lines.append(f"  - {t.title}  (id: {t.name})")
    return "\n".join(lines)


def _reply_recipients(
    msg: Message,
    req: ParsedEmailRequest | None,
    bot_email: str | None,
) -> tuple[list[str], list[str]]:
    bot = (bot_email or "").strip().lower()
    sender = parseaddr(msg.get("Reply-To") or msg.get("From") or "")[1].strip()
    to_list: list[str] = []
    seen: set[str] = set()
    for addr in ([sender] if sender else []) + (req.extra_to if req else []):
        low = addr.lower()
        if low and low != bot and low not in seen:
            seen.add(low)
            to_list.append(addr)

    cc_raw = [addr.strip() for _, addr in getaddresses(msg.get_all("Cc", [])) if addr.strip()]
    cc_list: list[str] = []
    for addr in cc_raw + (req.extra_cc if req else []):
        low = addr.lower()
        if low and low != bot and low not in seen:
            seen.add(low)
            cc_list.append(addr)
    return to_list, cc_list


def is_advisor_subject(subject: str, prefixes_raw: str) -> bool:
    """Return True if the email subject starts with one of the configured Advisor prefixes (e.g. 'Globalwits: Ask')."""
    clean = re.sub(r"^(?:re|fwd)\s*:\s*", "", (subject or "").strip(), flags=re.IGNORECASE).strip().lower()
    prefixes = [p.strip().lower() for p in (prefixes_raw or "").split(",") if p.strip()]
    return any(clean.startswith(p) for p in prefixes)


def _reply_subject(subject: str) -> str:
    return subject if subject.lower().startswith("re:") else f"Re: {subject}"


async def process_incoming_message(msg: Message, cfg: GlobalWitsSettings | None = None) -> bool:
    """Process one incoming email (Advisor chatbot, Reports, Company Dossier, Schedule & Contact manager)."""
    from globalwits_mcp.reporting import advisor
    from globalwits_mcp.server import _run_company_dossier_impl, _run_generate_report_impl

    cfg = cfg or get_settings()
    if str(msg.get("Auto-Submitted") or "").lower() not in ("", "no"):
        return False

    sender = parseaddr(msg.get("From") or "")[1].strip()
    bot = (cfg.smtp_user or "").strip().lower()
    if bot and sender.lower() == bot and msg.get("In-Reply-To"):
        return False  # never respond to our own replies

    subject = _decode_mime(msg.get("Subject"))
    msg_id = (msg.get("Message-ID") or "").strip() or None
    tkey = _thread_key(msg)
    threads = _load_threads(cfg)
    history = threads.get(tkey, [])

    advisor_mode = is_advisor_subject(subject, cfg.advisor_subject_prefixes) or any(
        isinstance(item, dict) and item.get("mode") == "advisor" for item in history
    )

    prefix = cfg.inbox_subject_prefix.strip()
    if prefix and not history and not advisor_mode and not subject.lower().startswith(prefix.lower()):
        return False

    if not is_sender_allowed(sender, cfg.inbox_allowed_senders, cfg.smtp_user):
        logging.warning("Ignored email from unauthorized sender: %s", sender)
        return False

    body = _extract_plain_body(msg)

    # --- Advisor Chatbot Mode (`Globalwits: Ask ...` / `Ask: ...`) ---
    if advisor_mode:
        to_list, cc_list = _reply_recipients(msg, None, cfg.smtp_user)
        if not to_list:
            return False

        async def _send_advisor_ack(title: str, labels: list[str]) -> None:
            try:
                await asyncio.to_thread(
                    mailer.send_email,
                    to=to_list,
                    subject=_reply_subject(subject),
                    text=f"Analyzing your question ({title}) — pulling live trade data ({', '.join(labels)}). I'll reply with the full decision memo and custom workbook shortly.",
                    in_reply_to=msg_id,
                    settings=cfg,
                )
            except Exception:
                pass

        res = await advisor.handle_advisor_email(
            subject=subject,
            body=_strip_quoted_reply(body),
            thread_history=history,
            on_start_queries=_send_advisor_ack,
            cfg=cfg,
        )
        if res["kind"] == "clarify":
            q = res["question"]
            threads[tkey] = history + [
                {"role": "user", "mode": "advisor", "subject": subject, "text": _strip_quoted_reply(body)},
                {"role": "assistant", "mode": "advisor", "text": q},
            ]
            _save_threads(cfg, threads)
            await asyncio.to_thread(
                mailer.send_email,
                to=to_list,
                cc=cc_list or None,
                subject=_reply_subject(subject),
                text=q,
                in_reply_to=msg_id,
                settings=cfg,
            )
            return True
        if res["kind"] == "error":
            await asyncio.to_thread(
                mailer.send_email,
                to=to_list,
                subject=_reply_subject(subject),
                text=res["text"],
                in_reply_to=msg_id,
                settings=cfg,
            )
            return True
        threads[tkey] = history + [
            {"role": "user", "mode": "advisor", "subject": subject, "text": _strip_quoted_reply(body)},
            {"role": "assistant", **res["memory"]},
        ]
        _save_threads(cfg, threads)
        await asyncio.to_thread(
            mailer.send_email,
            to=to_list,
            cc=cc_list or None,
            subject=_reply_subject(subject),
            text=res["text"],
            html_body=res["html"],
            attachments=res["attachments"],
            in_reply_to=msg_id,
            settings=cfg,
        )
        return True

    templates = load_templates(cfg.report_configs_dir)
    req = await ai_parse_email_request(subject, body, templates, thread_history=history)

    if req.kind == "ignore":
        return False

    to_list, cc_list = _reply_recipients(msg, req, cfg.smtp_user)
    if not to_list:
        return False

    if req.kind == "help":
        await asyncio.to_thread(
            mailer.send_email,
            to=to_list,
            subject=_reply_subject(subject),
            text=format_help_reply(templates),
            in_reply_to=msg_id,
            settings=cfg,
        )
        return True

    if req.kind == "clarify":
        question = req.question or "Could you clarify which product, country, or template you need?"
        threads[tkey] = history + [
            {"role": "user", "subject": subject, "text": _strip_quoted_reply(body)},
            {"role": "assistant", "text": question},
        ]
        _save_threads(cfg, threads)
        await asyncio.to_thread(
            mailer.send_email,
            to=to_list,
            cc=cc_list or None,
            subject=_reply_subject(subject),
            text=f"{question}\n\n(Just reply to this email and I will generate the report right away.)",
            in_reply_to=msg_id,
            settings=cfg,
        )
        logging.info("Sent clarification question to %s for thread %s", to_list, tkey)
        return True

    if req.kind == "dossier" and req.company_name:
        try:
            await asyncio.to_thread(
                mailer.send_email,
                to=to_list,
                subject=_reply_subject(subject),
                text=f"Got it — preparing the Company 360° Dossier for {req.company_name} ({req.date_window or 'last 12 months'}). You'll receive the workbook here once ready.",
                in_reply_to=msg_id,
                settings=cfg,
            )
        except Exception:
            pass
        result = await _run_company_dossier_impl(
            company_name=req.company_name,
            role=req.company_role,
            date_window=req.date_window or "last_12_months",
            hs_codes=req.hs_codes or None,
        )
        if not result.get("ok"):
            await asyncio.to_thread(
                mailer.send_email,
                to=to_list,
                cc=cc_list or None,
                subject=_reply_subject(subject),
                text=f"Could not generate dossier: {result.get('message')}",
                in_reply_to=msg_id,
                settings=cfg,
            )
            return True
        _, text, html_body, files = mailer.compose_report_email(
            schedule_name=f"Company 360° Dossier — {req.company_name}",
            result=result,
            settings=cfg,
        )
        await asyncio.to_thread(
            mailer.send_email,
            to=to_list,
            cc=cc_list or None,
            subject=_reply_subject(subject),
            text=text,
            html_body=html_body,
            attachments=files,
            in_reply_to=msg_id,
            settings=cfg,
        )
        return True

    if req.kind == "manage":
        from globalwits_mcp.server import globalwits_app_save_template

        op = req.manage_op or "save_or_schedule"
        confirm_lines: list[str] = []

        if op == "list_schedules":
            all_s = sorted(schedules.load_schedules().values(), key=lambda x: x.name.lower())
            confirm_lines = (
                ["Active & Paused Schedules:"]
                + [
                    f"  - [{ 'ACTIVE' if s.enabled else 'PAUSED' }] {s.name} (id: {s.id}) — {s.describe()} · To: {', '.join(s.recipients)}"
                    for s in all_s
                ]
                if all_s
                else ["No schedules configured yet."]
            )
        elif op in ("pause_schedule", "resume_schedule") and req.target_id:
            enabled = op == "resume_schedule"
            sched = schedules.upsert_schedule({"enabled": enabled}, req.target_id)
            confirm_lines.append(f"{'Resumed' if enabled else 'Paused'} schedule: {sched.name} ({sched.describe()})")
        elif op == "delete_schedule" and req.target_id:
            ok = schedules.delete_schedule(req.target_id)
            confirm_lines.append("Schedule deleted." if ok else f"Schedule '{req.target_id}' not found.")
        elif op == "edit_schedule" and req.target_id and req.schedule:
            sc = req.schedule
            updates: dict[str, Any] = {}
            for src_k, dst_k in (("name", "name"), ("frequency", "frequency"), ("weekday", "weekday"), ("day", "day"), ("day_of_month", "day"), ("month", "month"), ("month_of_year", "month"), ("time", "time"), ("time_hhmm", "time"), ("date_window", "date_window")):
                if sc.get(src_k) is not None:
                    updates[dst_k] = sc[src_k]
            if req.extra_to:
                updates["recipients"] = req.extra_to
            if req.extra_cc:
                updates["cc"] = req.extra_cc
            sched = schedules.upsert_schedule(updates, req.target_id)
            confirm_lines.append(f"Updated schedule: {sched.name} — {sched.describe()}")
        elif op == "list_contacts":
            all_c = contacts.list_contacts()
            confirm_lines = (
                ["Address Book Groups:"]
                + [f"  - {c['name']} (id: {c['id']}): {', '.join(c['emails'])}" for c in all_c]
                if all_c
                else ["Address Book is empty."]
            )
        elif op == "save_contact" and req.contact_payload:
            cp = req.contact_payload
            existing_map = contacts.load_contacts()
            target_cid = req.target_id
            if not target_cid and cp.get("name"):
                for cid, grp in existing_map.items():
                    if grp.name.lower() == str(cp["name"]).strip().lower():
                        target_cid = cid
                        break
            emails_in = mailer.parse_recipients(cp.get("emails") or [])
            if target_cid and target_cid in existing_map and cp.get("append", True):
                merged = list(existing_map[target_cid].emails)
                for e in emails_in:
                    if e.lower() not in {x.lower() for x in merged}:
                        merged.append(e)
                grp = contacts.upsert_contact({"emails": merged, **({"notes": cp["notes"]} if cp.get("notes") else {})}, target_cid)
            else:
                grp = contacts.upsert_contact(
                    {"name": str(cp.get("name") or "Group"), "emails": emails_in, "notes": str(cp.get("notes") or "")},
                    target_cid,
                )
            confirm_lines.append(f"Saved Address Book group '{grp.name}': {', '.join(grp.emails)}")
        elif op == "delete_contact" and req.target_id:
            ok = contacts.delete_contact(req.target_id)
            confirm_lines.append("Contact group deleted." if ok else f"Contact group '{req.target_id}' not found.")
        else:
            tmpl_name = req.template_name
            tmpl_title = req.title or (templates[tmpl_name].title if tmpl_name and tmpl_name in templates else subject)
            if req.save_template or (req.schedule and not tmpl_name):
                slug = tmpl_name or re.sub(r"[^a-z0-9]+", "_", tmpl_title.lower()).strip("_")[:48] or "saved_report"
                save_res = globalwits_app_save_template(
                    name=slug,
                    title=tmpl_title,
                    hs_codes=req.hs_codes or None,
                    buyer=req.buyer,
                    supplier=req.supplier,
                    origin_group=req.origin_group,
                    origin_countries=req.origin_countries or None,
                    destination_group=req.destination_group,
                    destination_countries=req.destination_countries or None,
                    date_window=req.date_window or "last_6_months",
                    start_date=req.start_date,
                    end_date=req.end_date,
                    split_by=req.split_by or "none",
                    recipients=to_list,
                    cc=cc_list,
                )
                if not save_res.get("ok"):
                    await asyncio.to_thread(
                        mailer.send_email,
                        to=to_list,
                        cc=cc_list or None,
                        subject=_reply_subject(subject),
                        text=f"Could not save template: {save_res.get('message')}",
                        in_reply_to=msg_id,
                        settings=cfg,
                    )
                    return True
                tmpl_name = str(save_res["name"])
                confirm_lines.append(f"Saved template: {tmpl_title} (id: {tmpl_name})")

            if req.schedule and tmpl_name:
                sc = req.schedule
                sched_payload: dict[str, Any] = {
                    "name": str(sc.get("name") or f"{tmpl_title} ({sc.get('frequency') or 'monthly'})"),
                    "template_name": tmpl_name,
                    "frequency": str(sc.get("frequency") or "monthly").lower(),
                    "weekday": int(sc.get("weekday") or 0),
                    "day": int(sc.get("day") or sc.get("day_of_month") or 1),
                    "month": int(sc.get("month") or sc.get("month_of_year") or 1),
                    "time": str(sc.get("time") or sc.get("time_hhmm") or "07:00"),
                    "date_window": str(sc.get("date_window") or "auto"),
                    "recipients": to_list,
                    "cc": cc_list,
                    "enabled": True,
                }
                sched = schedules.upsert_schedule(sched_payload)
                confirm_lines.append(f"Scheduled: {sched.name} — {sched.describe()}")
                confirm_lines.append(f"Recipients: {', '.join(to_list)}" + (f" (CC: {', '.join(cc_list)})" if cc_list else ""))
                confirm_lines.append(f"Next run: {sched.next_run_at.isoformat(timespec='minutes')}")

        reply_text = "\n".join(confirm_lines) if confirm_lines else "Done."
        threads[tkey] = history + [
            {"role": "user", "subject": subject, "text": _strip_quoted_reply(body)},
            {"role": "assistant", "text": reply_text},
        ]
        _save_threads(cfg, threads)
        await asyncio.to_thread(
            mailer.send_email,
            to=to_list,
            cc=cc_list or None,
            subject=_reply_subject(subject),
            text=reply_text,
            in_reply_to=msg_id,
            settings=cfg,
        )
        logging.info("Handled manage email from %s: %s", sender, reply_text)
        return True

    # action == "run"
    logging.info("Running email-triggered report from %s: %s", sender, subject)
    report_title = req.title or (templates[req.template_name].title if req.template_name and req.template_name in templates else subject)
    ack_parts = [f"Got it — your report ({report_title}) is being prepared now."]
    if req.hs_codes:
        ack_parts.append(f"HS codes: {', '.join(req.hs_codes)}")
    if req.origin_group or req.origin_countries:
        ack_parts.append(f"Origin: {req.origin_group or ', '.join(req.origin_countries)}")
    if req.destination_group or req.destination_countries:
        ack_parts.append(f"Destination: {req.destination_group or ', '.join(req.destination_countries)}")
    if req.date_window:
        period_str = f"{req.start_date} to {req.end_date}" if req.date_window == "custom" else req.date_window.replace("_", " ")
        ack_parts.append(f"Period: {period_str}")
    ack_parts.append("\nYou'll receive the Excel workbook in this thread as soon as it's ready.")
    try:
        await asyncio.to_thread(
            mailer.send_email,
            to=to_list,
            subject=_reply_subject(subject),
            text="\n".join(ack_parts),
            in_reply_to=msg_id,
            settings=cfg,
        )
    except Exception:
        logging.warning("Could not send acknowledgement email to %s", to_list)

    kwargs: dict[str, Any] = {}
    if req.template_name:
        kwargs["template_name"] = req.template_name
    if req.title:
        kwargs["title"] = req.title
    if req.hs_codes:
        kwargs["hs_codes"] = req.hs_codes
    if req.origin_group:
        kwargs["origin_group"] = req.origin_group
    if req.origin_countries:
        kwargs["origin_countries"] = req.origin_countries
    if req.destination_group:
        kwargs["destination_group"] = req.destination_group
    if req.destination_countries:
        kwargs["destination_countries"] = req.destination_countries
    if req.buyer:
        kwargs["buyer"] = req.buyer
    if req.supplier:
        kwargs["supplier"] = req.supplier
    if req.date_window:
        kwargs["date_window"] = req.date_window
    if req.start_date:
        kwargs["start_date"] = req.start_date
    if req.end_date:
        kwargs["end_date"] = req.end_date
    if req.split_by:
        kwargs["split_by"] = req.split_by

    try:
        result = await _run_generate_report_impl(**kwargs)
    except Exception as exc:
        logging.exception("Email-triggered report failed")
        await asyncio.to_thread(
            mailer.send_email,
            to=to_list,
            cc=cc_list or None,
            subject=_reply_subject(subject),
            text=f"Report failed:\n\n{exc}",
            in_reply_to=msg_id,
            settings=cfg,
        )
        return True

    if not result.get("ok"):
        err_msg = str(result.get("message") or "Report generation failed.")
        await asyncio.to_thread(
            mailer.send_email,
            to=to_list,
            cc=cc_list or None,
            subject=_reply_subject(subject),
            text=f"Report could not be generated:\n\n{err_msg}",
            in_reply_to=msg_id,
            settings=cfg,
        )
        return True

    # Keep thread memory of the report that just ran so follow-up replies ("save this template", "schedule monthly") work
    report_title = req.title or (templates[req.template_name].title if req.template_name in templates else subject)
    threads[tkey] = history + [
        {"role": "user", "subject": subject, "text": _strip_quoted_reply(body)},
        {
            "role": "assistant",
            "text": f"Generated report '{report_title}'.",
            "last_report": {
                "title": report_title,
                "template_name": req.template_name,
                "hs_codes": req.hs_codes,
                "origin_group": req.origin_group,
                "origin_countries": req.origin_countries,
                "destination_group": req.destination_group,
                "destination_countries": req.destination_countries,
                "buyer": req.buyer,
                "supplier": req.supplier,
                "date_window": req.date_window or "last_6_months",
                "start_date": req.start_date,
                "end_date": req.end_date,
                "split_by": req.split_by or "none",
            },
        },
    ]
    _save_threads(cfg, threads)
    _, text, html_body, files = mailer.compose_report_email(
        schedule_name=report_title,
        result=result,
        settings=cfg,
    )
    await asyncio.to_thread(
        mailer.send_email,
        to=to_list,
        cc=cc_list or None,
        subject=_reply_subject(subject),
        text=text,
        html_body=html_body,
        attachments=files,
        in_reply_to=msg_id,
        settings=cfg,
    )
    logging.info("Replied with report to %s (cc: %s)", to_list, cc_list)
    return True


def _fetch_unread_messages(cfg: GlobalWitsSettings) -> list[Message]:
    if not cfg.smtp_configured:
        return []
    messages: list[Message] = []
    prefix = cfg.inbox_subject_prefix.strip().lower()
    with imaplib.IMAP4_SSL(cfg.imap_host, cfg.imap_port, timeout=30) as conn:
        conn.login(cfg.smtp_user or "", cfg.smtp_password or "")
        conn.select(cfg.imap_folder)
        status, data = conn.search(None, "UNSEEN")
        if status != "OK" or not data or not data[0]:
            return []
        for uid in data[0].split():
            st, msg_data = conn.fetch(uid, "(RFC822)")
            if st != "OK" or not msg_data:
                continue
            raw_bytes = next((part[1] for part in msg_data if isinstance(part, tuple) and isinstance(part[1], bytes)), None)
            if not raw_bytes:
                continue
            parsed = email.message_from_bytes(raw_bytes)
            sender = parseaddr(parsed.get("From") or "")[1].strip()
            subj = _decode_mime(parsed.get("Subject"))
            allowed = is_sender_allowed(sender, cfg.inbox_allowed_senders, cfg.smtp_user)
            matches_prefix = (
                (not prefix)
                or subj.lower().startswith(prefix)
                or is_advisor_subject(subj, cfg.advisor_subject_prefixes)
                or bool(parsed.get("In-Reply-To"))
            )
            if allowed and matches_prefix and str(parsed.get("Auto-Submitted") or "").lower() in ("", "no"):
                messages.append(parsed)
                conn.store(uid, "+FLAGS", "\\Seen")
            else:
                conn.store(uid, "-FLAGS", "\\Seen")
    return messages


async def poll_inbox_once(cfg: GlobalWitsSettings | None = None) -> int:
    """Check the IMAP inbox once and process all matching unread report requests."""
    cfg = cfg or get_settings()
    if not cfg.smtp_configured:
        return 0
    msgs = await asyncio.to_thread(_fetch_unread_messages, cfg)
    handled = 0
    for m in msgs:
        with jobs.urgent():  # someone is waiting for the answer
            if await process_incoming_message(m, cfg):
                handled += 1
    return handled


async def inbox_loop(poll_s: float | None = None) -> None:
    """Poll the IMAP inbox continuously in the background."""
    cfg = get_settings()
    interval = max(10.0, poll_s or cfg.inbox_poll_s)
    while True:
        try:
            await poll_inbox_once()
        except asyncio.CancelledError:
            raise
        except (TimeoutError, OSError, imaplib.IMAP4.error) as exc:
            logging.warning("Inbox poll transient network error (will retry in %ss): %s", interval, exc)
        except Exception:
            logging.exception("Inbox poll error")
        await asyncio.sleep(interval)


async def check_session_watchdog_once(cfg: GlobalWitsSettings | None = None) -> bool:
    """Check GTIS6.0 session health; if expired & unrecoverable, send a debounced (24h) alert email. Returns True if alerted."""
    from globalwits_mcp.scraper.auth import check_session

    cfg = cfg or get_settings()
    if not cfg.smtp_configured or not cfg.smtp_user:
        return False
    status = await check_session(cfg)
    if status.authenticated:
        return False

    wd_path = cfg.state_dir / "watchdog.json"
    now = datetime.now(timezone.utc)
    if wd_path.exists():
        try:
            prev = json.loads(wd_path.read_text(encoding="utf-8"))
            last_alert = datetime.fromisoformat(str(prev.get("last_alert_utc") or ""))
            if now - last_alert < timedelta(hours=24):
                return False
        except Exception:
            pass

    await asyncio.to_thread(
        mailer.send_email,
        to=[cfg.smtp_user],
        subject="Action required: GlobalWits GTIS6.0 session expired",
        text=(
            f"The GlobalWits GTIS6.0 session is currently signed out ({status.message}).\n\n"
            "Please sign in from Antigravity Report Studio or run:\n"
            "  .\\.venv\\Scripts\\python -m globalwits_mcp.scraper.auth login\n\n"
            "Re-authenticating now ensures your upcoming scheduled reports run without interruption."
        ),
        settings=cfg,
    )
    wd_path.parent.mkdir(parents=True, exist_ok=True)
    wd_path.write_text(json.dumps({"last_alert_utc": now.isoformat()}), encoding="utf-8")
    logging.warning("Sent GTIS6.0 session expiration alert to %s", cfg.smtp_user)
    return True


async def session_watchdog_loop() -> None:
    """Periodically check GTIS6.0 session health and alert before scheduled runs fail."""
    cfg = get_settings()
    interval_s = max(1800.0, cfg.session_check_hours * 3600.0)
    while True:
        try:
            await check_session_watchdog_once(cfg)
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.exception("Session watchdog check failed")
        await asyncio.sleep(interval_s)


async def run_daemon() -> None:
    """Run the Email-to-Report IMAP listener, recurring report scheduler, and GTIS6.0 session watchdog."""
    cfg = get_settings()
    logging.info(
        "GlobalWits Mail Bot started (IMAP=%s:%s, poll=%ss, ai=%s, scheduler + watchdog active)",
        cfg.imap_host,
        cfg.imap_port,
        cfg.inbox_poll_s,
        llm_provider() or "fallback",
    )
    await asyncio.gather(inbox_loop(), schedules.scheduler_loop(), session_watchdog_loop())


def _setup_logging() -> None:
    log_file = get_settings().state_dir / "mail.log"
    handlers: list[logging.Handler] = [logging.FileHandler(log_file, encoding="utf-8")]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=handlers)


def _autostart_windows(on: bool) -> int:
    if not on:
        return subprocess.call(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"])
    py = Path(sys.executable)
    pythonw = py.with_name("pythonw.exe")
    exe = str(pythonw if pythonw.exists() else py)
    tr = f'"{exe}" -m globalwits_mcp.inbox run'
    rc = subprocess.call(["schtasks", "/Create", "/TN", TASK_NAME, "/TR", tr, "/SC", "ONLOGON", "/RL", "LIMITED", "/F"])
    if rc == 0:
        print(f'Autostart enabled (Windows Scheduled Task "{TASK_NAME}").')
    return rc


def _autostart_linux(on: bool) -> int:
    unit_dir = Path.home() / ".config/systemd/user"
    unit = unit_dir / SYSTEMD_UNIT
    if not on:
        subprocess.call(["systemctl", "--user", "disable", "--now", SYSTEMD_UNIT])
        unit.unlink(missing_ok=True)
        return 0
    unit_dir.mkdir(parents=True, exist_ok=True)
    unit.write_text(
        "[Unit]\nDescription=GlobalWits Mail Bot & Report Scheduler\nAfter=network-online.target\n\n"
        f"[Service]\nExecStart={sys.executable} -m globalwits_mcp.inbox run\n"
        f"WorkingDirectory={get_settings().project_root}\nRestart=on-failure\nRestartSec=10\n\n"
        "[Install]\nWantedBy=default.target\n",
        encoding="utf-8",
    )
    return subprocess.call(["systemctl", "--user", "enable", "--now", SYSTEMD_UNIT])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="globalwits-mail", description="GlobalWits Email-to-Report bot & scheduler.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="Run the IMAP Email-to-Report listener and recurring scheduler")
    sub.add_parser("check-once", help="Check inbox once for unread report requests and exit")
    te = sub.add_parser("test-email", help="Send a test email to verify SMTP settings")
    te.add_argument("to", nargs="?", help="Recipient address (defaults to GLOBALWITS_SMTP_USER)")
    au = sub.add_parser("autostart", help="Start automatically when you log in")
    au.add_argument("action", choices=["on", "off"])

    args = parser.parse_args(argv)
    if args.cmd == "run":
        _setup_logging()
        try:
            asyncio.run(run_daemon())
        except KeyboardInterrupt:
            pass
        return 0
    if args.cmd == "check-once":
        _setup_logging()
        count = asyncio.run(poll_inbox_once())
        print(f"Processed {count} report request email(s).")
        return 0
    if args.cmd == "test-email":
        cfg = get_settings()
        to = mailer.parse_recipients(args.to or cfg.smtp_user or "")
        if not to:
            print("Provide an email address or set GLOBALWITS_SMTP_USER in .env.")
            return 1
        mailer.send_email(
            to=to,
            subject="GlobalWits Mail Bot test",
            text="Email-to-Report is ready. Just email this address in plain English with what report you need!",
            settings=cfg,
        )
        print(f"Test email sent to {', '.join(to)}.")
        return 0
    if args.cmd == "autostart":
        on = args.action == "on"
        if sys.platform == "win32":
            return _autostart_windows(on)
        if shutil.which("systemctl"):
            return _autostart_linux(on)
        print("Autostart is supported on Windows (Task Scheduler) and Linux (systemd).")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
