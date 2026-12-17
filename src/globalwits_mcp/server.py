"""Local FastMCP stdio server for GlobalWits GTIS6.0 trade data and Excel reporting."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from openpyxl import load_workbook
from pydantic import ValidationError
import yaml

from globalwits_mcp import contacts, jobs, mailer, schedules
from globalwits_mcp.config import LOGIN_COMMAND, GlobalWitsSettings, get_settings
from globalwits_mcp.credentials import (
    clear_credentials,
    configured_username,
    credentials_source,
    save_credentials,
)
from globalwits_mcp.reporting.country_groups import load_country_groups
from globalwits_mcp.reporting.excel_builder import (
    DEFAULT_VIEWS,
    _compute_date_range,
    _format_filter_subtitle,
    _records_to_df,
    build_excel_report,
    build_multi_slice_workbook,
)
from globalwits_mcp.reporting.insights import (
    BRIEF_SYSTEM_PROMPT,
    Finding,
    InsightReport,
    brief_from_dict,
    generate_insights,
)
from globalwits_mcp.reporting.llm import llm_model, llm_provider, register_host_session
from globalwits_mcp.reporting.hs_catalog import load_hs_catalog
from globalwits_mcp.reporting.species_classifier import classify_records_species
from globalwits_mcp.reporting.trade_store import TradeStore, fetch_with_store
from globalwits_mcp.reporting.templates import (
    ReportTemplate,
    expand_template_queries,
    list_trash_batches,
    load_templates,
    resolve_date_window,
    restore_templates,
    template_files,
    trash_templates,
)
from globalwits_mcp.scraper.auth import check_session, login_until_ready
from globalwits_mcp.scraper.client import GlobalWitsClient
from globalwits_mcp.scraper.sources import source_name, without_double_counting
from globalwits_mcp.scraper.models import (
    RateLimitedError,
    SearchQuery,
    SessionExpiredError,
    ShipmentRecord,
    TradeDirection,
)

mcp = MCPServer("globalwits")

APP_URI = "ui://globalwits/app.html"
INLINE_META = {"ui": {"resourceUri": APP_URI}}
PANE_META = {
    "ui": {"resourceUri": APP_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "GlobalWits Reports"},
            {"type": "global", "title": "GlobalWits Reports"},
        ]
    },
}
APP_ONLY_META = {"ui": {"visibility": ["app"]}}


def _remember_client(ctx: Context | None) -> None:
    """Note the client session so report jobs can borrow its model via MCP sampling, if offered."""
    if ctx is None:
        return
    try:
        register_host_session(ctx.session)
    except Exception:
        pass


def _resolve_ui_html_path() -> Path:
    override = os.getenv("GLOBALWITS_APP_HTML")
    if override:
        return Path(override)
    return Path(__file__).resolve().parent / "ui" / "dist" / "index.html"


@mcp.resource(
    APP_URI,
    name="GlobalWits Report Studio",
    mime_type="text/html;profile=mcp-app",
    meta={"ui": {"prefersBorder": False}},
)
def globalwits_app_html() -> str:
    """Serve the bundled single-file GlobalWits MCP App HTML."""
    html_path = _resolve_ui_html_path()
    if not html_path.exists():
        return (
            "<!doctype html><html><body style='font-family:system-ui;padding:16px'>"
            "<h3>GlobalWits Report Studio UI bundle not built</h3>"
            "<p>Run <code>cd ui && npm install && npm run build</code> to build the MCP App UI.</p>"
            "</body></html>"
        )
    return html_path.read_text(encoding="utf-8")


@mcp.tool(name="globalwits_open_studio", title="GlobalWits Reports", meta=PANE_META)
async def globalwits_open_studio(ctx: Context | None = None) -> dict[str, Any]:
    """Open the interactive GlobalWits GTIS6.0 Report Studio in the Antigravity side pane or sidebar."""
    _remember_client(ctx)
    cfg = get_settings()
    auth = await check_session(cfg)
    templates = load_templates(cfg.report_configs_dir)
    cg = load_country_groups()
    catalog = load_hs_catalog()
    files = sorted(cfg.reports_dir.rglob("*.xlsx"), key=lambda p: p.stat().st_mtime, reverse=True)[:50]
    return {
        "ok": True,
        "auth_status": auth.model_dump(mode="json"),
        "sign_in": _sign_in_info(),
        "email": {
            "configured": cfg.smtp_configured,
            "sender": _mask(cfg.smtp_user),
        },
        "ai": {"provider": llm_provider(), "model": llm_model()},
        "deleted_template_batches": list_trash_batches(cfg.report_configs_dir),
        "jobs": jobs.list_jobs(),
        "templates": [t.model_dump(mode="json") for t in templates.values()],
        "schedules": [s.public() for s in sorted(schedules.load_schedules().values(), key=lambda s: s.name.lower())],
        "contacts": contacts.list_contacts(),
        "frequencies": list(schedules.FREQUENCIES),
        "windows": list(schedules.WINDOW_CHOICES),
        "country_groups": [
            {"name": name, "label": cg.labels.get(name, name), "count": len(countries), "countries": countries}
            for name, countries in cg.groups.items()
        ],
        "hs_categories": catalog.summary_by_category(),
        "reports": [
            {
                "name": f.name,
                "path": str(f.resolve()),
                "size_bytes": f.stat().st_size,
                "modified_utc": datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc).isoformat(),
            }
            for f in files
        ],
    }


@mcp.tool(meta=APP_ONLY_META)
def globalwits_app_save_template(
    name: str,
    title: str,
    description: str = "",
    date_window: str = "last_6_months",
    start_date: str | None = None,
    end_date: str | None = None,
    hs_codes: list[str] | None = None,
    hs_expand_4digit: bool = True,
    hs_auto_expand_to_8: bool = True,
    buyer: str | None = None,
    supplier: str | None = None,
    origin_group: str | None = None,
    origin_countries: list[str] | None = None,
    destination_group: str | None = None,
    destination_countries: list[str] | None = None,
    split_by: str = "none",
    split_output_mode: str = "separate_files",
    output_views: list[str] | None = None,
    classify_species: bool = True,
    ai_insights: bool = True,
    limit: int | None = None,
    top_n: int = 25,
    recipients: list[str] | str | None = None,
    cc: list[str] | str | None = None,
    split_recipients: dict[str, list[str]] | str | None = None,
) -> dict[str, Any]:
    """App-only tool: persist a report template edited in the Report Studio UI to configs/reports/<name>.yaml."""
    safe_name = "".join(ch for ch in name.strip().lower().replace(" ", "_") if ch.isalnum() or ch in ("_", "-"))
    if not safe_name:
        return {"ok": False, "error_code": "INVALID_NAME", "message": "Template name cannot be empty."}

    try:
        parsed_to = mailer.parse_recipients(recipients)
        parsed_cc = mailer.parse_recipients(cc)
        parsed_split = mailer.parse_split_recipients(split_recipients)
        tmpl = ReportTemplate(
            name=safe_name,
            title=title.strip() or safe_name,
            description=description.strip(),
            date_window=date_window,  # type: ignore[arg-type]
            start_date=_parse_iso_date(start_date) if date_window == "custom" else None,
            end_date=_parse_iso_date(end_date) if date_window == "custom" else None,
            hs_codes=list(hs_codes or []),
            hs_expand_4digit=True,
            hs_auto_expand_to_8=True,
            buyer=buyer or None,
            supplier=supplier or None,
            origin_group=origin_group or None,
            origin_countries=list(origin_countries or []),
            destination_group=destination_group or None,
            destination_countries=list(destination_countries or []),
            split_by=split_by,  # type: ignore[arg-type]
            split_output_mode=split_output_mode,  # type: ignore[arg-type]
            output_views=list(output_views) if output_views else list(DEFAULT_VIEWS),
            classify_species=classify_species,
            reuse_saved_data=True,
            ai_insights=ai_insights,
            limit=limit,
            top_n=top_n,
            output_prefix=safe_name,
            recipients=parsed_to,
            cc=parsed_cc,
            split_recipients=parsed_split,
        )
    except ValueError as exc:  # pydantic ValidationError and bad ISO dates
        return {"ok": False, "error_code": "INVALID_TEMPLATE", "message": str(exc)}
    cfg = get_settings()
    out_path = cfg.report_configs_dir / f"{safe_name}.yaml"
    payload = tmpl.model_dump(mode="json", exclude_none=True)
    out_path.write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return {"ok": True, "name": safe_name, "path": str(out_path.resolve())}


@mcp.tool(meta=APP_ONLY_META)
def globalwits_app_preview_report(report_path: str, max_rows: int = 150) -> dict[str, Any]:
    """App-only tool: read sheets from a generated .xlsx workbook for interactive table preview in the UI."""
    cfg = get_settings()
    target = Path(report_path).resolve()
    reports_root = cfg.reports_dir.resolve()
    if not target.exists() or target.suffix.lower() != ".xlsx":
        return {"ok": False, "error_code": "FILE_NOT_FOUND", "message": f"Workbook not found: {report_path}"}
    # Ensure preview only reads files inside reports/
    try:
        target.relative_to(reports_root)
    except ValueError:
        return {"ok": False, "error_code": "ACCESS_DENIED", "message": "Preview is restricted to reports/ directory."}

    wb = load_workbook(str(target), data_only=False, read_only=True)
    sheets_out: dict[str, dict[str, Any]] = {}
    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            all_rows = _evaluate_simple_formulas([list(r) for r in ws.iter_rows(values_only=True)])
            # Find first non-empty row with >=2 values as header row
            header_idx = 0
            for idx, r in enumerate(all_rows[:10]):
                non_empty = [c for c in r if c is not None and str(c).strip() != ""]
                # A header row is all text (a totals line above the table has numbers).
                if len(non_empty) >= 2 and all(isinstance(c, str) for c in non_empty):
                    header_idx = idx
                    break
            if not all_rows:
                sheets_out[sheet_name] = {"headers": [], "rows": []}
                continue
            headers = [str(c) if c is not None else "" for c in all_rows[header_idx]]
            body = [
                r for r in all_rows[header_idx + 1 :]
                if any(c is not None and str(c).strip() != "" for c in r)
            ]
            data_rows = [[_preview_value(c) for c in r[: len(headers)]] for r in body[:max_rows]]
            sheets_out[sheet_name] = {"headers": headers, "rows": data_rows, "total_rows": len(body)}
    finally:
        wb.close()

    return {"ok": True, "path": str(target), "sheets": sheets_out}


def _preview_value(val: Any) -> Any:
    if isinstance(val, datetime):
        return val.date().isoformat() if val.time() == datetime.min.time() else val.isoformat(sep=" ")
    if isinstance(val, date):
        return val.isoformat()
    return val


_SUM_RE = re.compile(r"^=(?:SUM\(|SUBTOTAL\(109,)\$?([A-Z]+)\$?(\d+):\$?([A-Z]+)\$?(\d+)\)$")
_IF_DIV_RE = re.compile(r"^=IF\((\$?[A-Z]+\$?\d+)>0,(\$?[A-Z]+\$?\d+)/(\$?[A-Z]+\$?\d+),0\)$")
_REF_RE = re.compile(r"^\$?([A-Z]+)\$?(\d+)$")


def _col_index(letters: str) -> int:
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - 64)
    return idx - 1


def _evaluate_simple_formulas(rows: list[list[Any]]) -> list[list[Any]]:
    """Resolve the SUM/IF-ratio formulas excel_builder writes, so previews show numbers.

    openpyxl-written workbooks carry no cached formula results, so reading them back gives the
    formula text. Anything other than those two patterns is left as-is.
    """
    cache: dict[tuple[int, int], Any] = {}

    def num(val: Any) -> float:
        return float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else 0.0

    def cell(r: int, c: int, depth: int = 0) -> Any:
        if r < 0 or r >= len(rows) or c < 0 or c >= len(rows[r]):
            return None
        val = rows[r][c]
        if not (isinstance(val, str) and val.startswith("=")) or depth > 20:
            return val
        if (r, c) in cache:
            return cache[(r, c)]
        result: Any = val
        if m := _SUM_RE.match(val):
            c1, r1, c2, r2 = _col_index(m[1]), int(m[2]) - 1, _col_index(m[3]), int(m[4]) - 1
            result = sum(num(cell(rr, cc, depth + 1)) for rr in range(r1, r2 + 1) for cc in range(c1, c2 + 1))
        elif m := _IF_DIV_RE.match(val):
            def ref(token: str) -> float:
                rm = _REF_RE.match(token)
                return num(cell(int(rm[2]) - 1, _col_index(rm[1]), depth + 1)) if rm else 0.0
            denom = ref(m[3])
            result = ref(m[2]) / denom if ref(m[1]) > 0 and denom else 0.0
        if isinstance(result, float):
            result = round(result, 4)
        cache[(r, c)] = result
        return result

    return [[cell(r, c) for c in range(len(row))] for r, row in enumerate(rows)]


@mcp.tool()
async def globalwits_start_report(
    template_name: str | None = None,
    title: str | None = None,
    hs_code: str | None = None,
    hs_codes: list[str] | None = None,
    hs_category: str | None = None,
    hs_expand_4digit: bool = True,
    hs_auto_expand_to_8: bool = True,
    product_desc: str | None = None,
    buyer: str | None = None,
    supplier: str | None = None,
    origin_country: str | None = None,
    origin_countries: list[str] | None = None,
    origin_group: str | None = None,
    destination_country: str | None = None,
    destination_countries: list[str] | None = None,
    destination_group: str | None = None,
    country: str | None = None,
    direction: str = "all",
    date_window: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int | None = None,
    top_n: int = 25,
    split_by: str | None = None,
    split_output_mode: str | None = None,
    output_views: list[str] | None = None,
    classify_species: bool = True,
    ai_insights: bool = True,
    show_browser: bool = False,
    local_export_path: str | None = None,
    output_filename: str | None = None,
    email_to: list[str] | str | None = None,
    email_cc: list[str] | str | None = None,
    split_recipients: dict[str, list[str]] | str | None = None,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Start report generation in the background and return a job_id at once.

    Prefer this over globalwits_generate_report for templates or any split / multi-country run:
    those take minutes and would hit the client's request timeout. Takes the same arguments as
    globalwits_generate_report. Poll globalwits_job_status(job_id) every 10-20s until status is
    'completed' or 'failed'. Jobs run one at a time; later ones wait with status 'queued'.
    """
    params = dict(locals())
    params.pop("ctx", None)
    raw_to = params.pop("email_to", None)
    raw_cc = params.pop("email_cc", None)
    raw_split = params.pop("split_recipients", None)
    try:
        to_list = mailer.parse_recipients(raw_to)
        cc_list = mailer.parse_recipients(raw_cc)
        split_map = mailer.parse_split_recipients(raw_split)
    except ValueError as exc:
        return {"ok": False, "error_code": "INVALID_RECIPIENT", "message": str(exc)}
    _remember_client(ctx)
    label = title or template_name or (f"HS {', '.join(hs_codes or [])}" if hs_codes else hs_code) or "Ad-hoc report"
    if local_export_path:
        label = f"Local export: {Path(local_export_path).name}"

    async def run(progress: jobs.ProgressFn) -> dict[str, Any]:
        result = await _run_generate_report_impl(**params, progress_cb=progress)
        if result.get("ok") and (to_list or split_map):
            progress("Sending report email...")
            sent_to = await asyncio.to_thread(
                mailer.send_report_result,
                title=label,
                result=result,
                recipients=to_list,
                cc=cc_list,
                split_recipients=split_map,
            )
            if sent_to:
                result = {**result, "emailed_to": sent_to, "emailed_cc": cc_list}
        return result

    return jobs.start_job("report", label, run, uses_portal=not local_export_path)


@mcp.tool()
def globalwits_job_status(job_id: str, include_log: bool = False) -> dict[str, Any]:
    """Check a background job's status ('queued', 'running', 'completed', 'failed', 'cancelled'),
    its latest progress message, and, once finished, its result. include_log adds every step."""
    return jobs.snapshot(job_id, include_log=include_log)


@mcp.tool()
def globalwits_list_jobs(active_only: bool = False) -> dict[str, Any]:
    """List recent background jobs (reports and sign-ins), newest first, without their results."""
    return {"ok": True, "jobs": jobs.list_jobs(active_only=active_only)}


@mcp.tool()
def globalwits_cancel_job(job_id: str) -> dict[str, Any]:
    """Cancel a queued or running background job."""
    return jobs.cancel_job(job_id)


@mcp.tool()
async def globalwits_start_login(timeout_s: int = 300) -> dict[str, Any]:
    """Sign in to GlobalWits. Use when globalwits_auth_status reports the session expired.

    If credentials are configured (saved in the Report Studio, or GLOBALWITS_USERNAME /
    GLOBALWITS_PASSWORD in .env), it signs in automatically in the background. If the portal
    asks for a verification step, or no credentials are set, a Chromium window opens on the
    user's desktop for them to finish; verification is never solved automatically.
    Returns a job_id: poll globalwits_job_status until it finishes.
    """
    timeout_s = max(60, min(timeout_s, 900))

    async def run(progress: jobs.ProgressFn) -> dict[str, Any]:
        status = await login_until_ready(get_settings(), on_progress=progress, timeout_s=timeout_s)
        payload = status.model_dump(mode="json")
        if not status.authenticated:
            return {"ok": False, "error_code": "LOGIN_NOT_COMPLETED", "message": status.message, "auth_status": payload}
        return {"ok": True, "auth_status": payload}

    return jobs.start_job("login", "Sign in to GlobalWits", run)


@mcp.tool(meta=APP_ONLY_META)
def globalwits_app_open_file(path: str, reveal: bool = False) -> dict[str, Any]:
    """App-only tool: open a generated workbook in its default app (Excel), or show it in its folder."""
    cfg = get_settings()
    target = Path(path).resolve()
    try:
        target.relative_to(cfg.reports_dir.resolve())
    except ValueError:
        return {"ok": False, "error_code": "ACCESS_DENIED", "message": "Only files under reports/ can be opened."}
    if not target.exists():
        return {"ok": False, "error_code": "FILE_NOT_FOUND", "message": f"File not found: {target}"}
    try:
        if sys.platform == "win32":
            if reveal:
                subprocess.Popen(["explorer", f"/select,{target}"])
            else:
                os.startfile(str(target))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(target)] if reveal else ["open", str(target)])
        else:
            subprocess.Popen(["xdg-open", str(target.parent if reveal else target)])
    except OSError as exc:
        return {"ok": False, "error_code": "OPEN_FAILED", "message": str(exc)}
    return {"ok": True, "path": str(target)}


_BATCH_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@mcp.tool()
def globalwits_delete_templates(names: list[str] | None = None, delete_all: bool = False) -> dict[str, Any]:
    """Delete report templates (by name, or all of them with delete_all=True) to start fresh.

    Files are moved to configs/reports/.trash/<batch_id>/, not destroyed; pass the returned
    batch_id to globalwits_restore_templates to undo. Confirm with the user before delete_all.
    """
    cfg = get_settings()
    targets = list(template_files(cfg.report_configs_dir)) if delete_all else list(names or [])
    if not targets:
        return {"ok": False, "error_code": "NOTHING_TO_DELETE", "message": "No templates named (or none exist)."}
    batch_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    moved, unknown = trash_templates(cfg.report_configs_dir, targets, batch_id)
    return {
        "ok": bool(moved),
        "batch_id": batch_id if moved else None,
        "deleted": moved,
        "not_found": unknown,
        "message": f"Moved {len(moved)} template(s) to configs/reports/.trash/{batch_id}/." if moved else "No matching templates.",
    }


@mcp.tool()
def globalwits_restore_templates(batch_id: str | None = None) -> dict[str, Any]:
    """Restore templates deleted by globalwits_delete_templates: the latest batch, or the given batch_id.
    An unknown batch_id returns the list of available batches."""
    cfg = get_settings()
    batches = list_trash_batches(cfg.report_configs_dir)
    if not batches:
        return {"ok": False, "error_code": "TRASH_EMPTY", "message": "There are no deleted templates to restore."}
    chosen = batch_id or batches[0]["batch_id"]
    if not _BATCH_RE.match(chosen) or chosen not in {b["batch_id"] for b in batches}:
        return {"ok": False, "error_code": "BATCH_NOT_FOUND", "message": f"Unknown batch '{chosen}'.", "batches": batches}
    restored, skipped = restore_templates(cfg.report_configs_dir, chosen)
    msg = f"Restored {len(restored)} template(s)."
    if skipped:
        msg += f" Skipped {len(skipped)} because a template file with the same name exists now: {', '.join(skipped)}."
    return {"ok": True, "restored": restored, "skipped": skipped, "message": msg}


@mcp.tool(meta=APP_ONLY_META)
async def globalwits_app_save_credentials(username: str, password: str, sign_in_now: bool = True) -> dict[str, Any]:
    """App-only tool: store GlobalWits credentials in the OS credential store for automatic sign-in.

    Kept app-only so the password is never shown to the model. Optionally starts a sign-in job.
    """
    username = username.strip()
    if not username or not password:
        return {"ok": False, "error_code": "INVALID_CREDENTIALS", "message": "Enter both a username and a password."}
    try:
        # In a thread: a locked keyring can wait on a system prompt, which must not block the server.
        await asyncio.to_thread(save_credentials, username, password)
    except Exception as exc:
        return {"ok": False, "error_code": "CREDENTIAL_STORE_FAILED", "message": str(exc)}
    out: dict[str, Any] = {"ok": True, "sign_in": _sign_in_info()}
    if sign_in_now:
        out["job"] = await globalwits_start_login()
    return out


@mcp.tool(meta=APP_ONLY_META)
def globalwits_app_clear_credentials() -> dict[str, Any]:
    """App-only tool: remove saved GlobalWits credentials from the OS credential store."""
    removed = clear_credentials()
    return {"ok": True, "removed": removed, "sign_in": _sign_in_info()}


@mcp.tool(meta=APP_ONLY_META)
def globalwits_app_delete_report(report_path: str) -> dict[str, Any]:
    """App-only tool: delete a generated .xlsx report (and its sidecar .inputs.json) inside the reports folder."""
    target = _report_in_reports_dir(report_path)
    if target is None:
        return {"ok": False, "error_code": "NOT_FOUND", "message": "Report file not found inside the reports folder."}
    target.unlink(missing_ok=True)
    target.with_suffix(".inputs.json").unlink(missing_ok=True)
    return {"ok": True, "deleted": target.name}


@mcp.tool(meta=APP_ONLY_META)
async def globalwits_app_email_report(
    report_path: str,
    to: list[str] | str,
    cc: list[str] | str | None = None,
    note: str = "",
) -> dict[str, Any]:
    """App-only tool: email an existing generated .xlsx report to recipients and optional CC."""
    target = _report_in_reports_dir(report_path)
    if target is None:
        return {"ok": False, "error_code": "NOT_FOUND", "message": "Report file not found inside the reports folder."}
    try:
        to_list = mailer.parse_recipients(to)
        cc_list = mailer.parse_recipients(cc)
    except ValueError as exc:
        return {"ok": False, "error_code": "INVALID_RECIPIENT", "message": str(exc)}
    if not to_list:
        return {"ok": False, "error_code": "INVALID_RECIPIENT", "message": "Enter at least one recipient email."}
    subject, text, html_body, files = mailer.compose_single_file_email(file_path=target, note=note)
    try:
        await asyncio.to_thread(
            mailer.send_email,
            to=to_list,
            cc=cc_list or None,
            subject=subject,
            text=text,
            html_body=html_body,
            attachments=files,
        )
    except mailer.MailError as exc:
        return {"ok": False, "error_code": "EMAIL_FAILED", "message": str(exc)}
    return {"ok": True, "message": f"Sent {target.name} to {', '.join(to_list)}."}


@mcp.tool(meta=APP_ONLY_META)
def globalwits_app_list_schedules() -> dict[str, Any]:
    """App-only tool: list all configured recurring report schedules."""
    items = [s.public() for s in sorted(schedules.load_schedules().values(), key=lambda s: s.name.lower())]
    return {"ok": True, "schedules": items}


@mcp.tool(meta=APP_ONLY_META)
def globalwits_app_save_schedule(
    name: str,
    template_name: str,
    frequency: str = "monthly",
    weekday: int = 0,
    day_of_month: int = 1,
    month_of_year: int = 1,
    time_hhmm: str = "07:00",
    date_window: str = "auto",
    recipients: list[str] | str | None = None,
    cc: list[str] | str | None = None,
    split_recipients: dict[str, list[str]] | str | None = None,
    enabled: bool = True,
    schedule_id: str | None = None,
) -> dict[str, Any]:
    """App-only tool: create or update a recurring report schedule."""
    try:
        payload: dict[str, Any] = {
            "name": name,
            "template_name": template_name,
            "frequency": frequency,
            "weekday": weekday,
            "day": day_of_month,
            "month": month_of_year,
            "time": time_hhmm,
            "date_window": date_window,
            "recipients": mailer.parse_recipients(recipients),
            "cc": mailer.parse_recipients(cc),
            "split_recipients": mailer.parse_split_recipients(split_recipients),
            "enabled": enabled,
        }
        sched = schedules.upsert_schedule(payload, schedule_id or None)
    except KeyError:
        return {"ok": False, "error_code": "NOT_FOUND", "message": "Schedule not found."}
    except (ValidationError, ValueError) as exc:
        msg = exc.errors()[0].get("msg", str(exc)).removeprefix("Value error, ") if isinstance(exc, ValidationError) and exc.errors() else str(exc)
        return {"ok": False, "error_code": "INVALID_SCHEDULE", "message": msg}
    return {"ok": True, "schedule": sched.public()}


@mcp.tool(meta=APP_ONLY_META)
def globalwits_app_delete_schedule(schedule_id: str) -> dict[str, Any]:
    """App-only tool: delete a recurring report schedule."""
    if not schedules.delete_schedule(schedule_id):
        return {"ok": False, "error_code": "NOT_FOUND", "message": "Schedule not found."}
    return {"ok": True}


@mcp.tool(meta=APP_ONLY_META)
def globalwits_app_run_schedule_now(schedule_id: str) -> dict[str, Any]:
    """App-only tool: trigger a recurring schedule immediately in the background."""
    sched = schedules.load_schedules().get(schedule_id)
    if sched is None:
        return {"ok": False, "error_code": "NOT_FOUND", "message": "Schedule not found."}
    if sched.last_status == "running":
        return {"ok": False, "error_code": "ALREADY_RUNNING", "message": "This schedule is already running."}
    return {"ok": True, "job": schedules.start_schedule_job(sched.id)}


@mcp.tool(meta=APP_ONLY_META)
def globalwits_app_list_contacts() -> dict[str, Any]:
    """App-only tool: list all saved Address Book recipient presets."""
    return {"ok": True, "contacts": contacts.list_contacts()}


@mcp.tool(meta=APP_ONLY_META)
def globalwits_app_save_contact(
    name: str,
    emails: list[str] | str,
    notes: str = "",
    contact_id: str | None = None,
) -> dict[str, Any]:
    """App-only tool: create or update a named recipient preset in the Address Book."""
    try:
        group = contacts.upsert_contact({"name": name, "emails": emails, "notes": notes}, contact_id or None)
    except KeyError:
        return {"ok": False, "error_code": "NOT_FOUND", "message": "Contact group not found."}
    except (ValidationError, ValueError) as exc:
        msg = exc.errors()[0].get("msg", str(exc)).removeprefix("Value error, ") if isinstance(exc, ValidationError) and exc.errors() else str(exc)
        return {"ok": False, "error_code": "INVALID_CONTACT", "message": msg}
    return {"ok": True, "contact": group.public()}


@mcp.tool(meta=APP_ONLY_META)
def globalwits_app_delete_contact(contact_id: str) -> dict[str, Any]:
    """App-only tool: delete a named recipient preset from the Address Book."""
    if not contacts.delete_contact(contact_id):
        return {"ok": False, "error_code": "NOT_FOUND", "message": "Contact group not found."}
    return {"ok": True}


async def _run_company_dossier_impl(
    company_name: str,
    role: str = "auto",
    date_window: str = "last_12_months",
    start_date: str | None = None,
    end_date: str | None = None,
    hs_codes: list[str] | None = None,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """Fetch shipments for a buyer/supplier and build a 5-sheet Company 360° Dossier workbook."""
    from globalwits_mcp.reporting.company_dossier import build_company_dossier

    cfg = get_settings()
    client = _make_client(cfg)
    resolved_start = _parse_iso_date(start_date)
    resolved_end = _parse_iso_date(end_date)
    if date_window != "custom" and (resolved_start is None or resolved_end is None):
        win_start, win_end = resolve_date_window(date_window)  # type: ignore[arg-type]
        resolved_start = resolved_start or win_start
        resolved_end = resolved_end or win_end

    effective_role = role.lower().strip()
    if effective_role not in ("buyer", "supplier", "auto"):
        effective_role = "auto"

    expanded_hs = _expand_hs_filters(None, hs_codes, None, expand_4digit=True) if hs_codes else []
    records: list[ShipmentRecord] = []
    chosen_role = effective_role

    try:
        if effective_role in ("buyer", "auto"):
            q_buyer = SearchQuery(
                buyer=company_name,
                hs_codes=expanded_hs,
                start_date=resolved_start,
                end_date=resolved_end,
                limit=None,
            )
            recs_b, _ = await fetch_with_store(
                TradeStore(cfg.state_dir / "trade_store"),
                q_buyer,
                lambda fq: client.search_shipments(fq),
                progress=progress_cb,
            )
            if recs_b:
                records = recs_b
                chosen_role = "buyer"
        if effective_role == "supplier" or (effective_role == "auto" and not records):
            q_sup = SearchQuery(
                supplier=company_name,
                hs_codes=expanded_hs,
                start_date=resolved_start,
                end_date=resolved_end,
                limit=None,
            )
            recs_s, _ = await fetch_with_store(
                TradeStore(cfg.state_dir / "trade_store"),
                q_sup,
                lambda fq: client.search_shipments(fq),
                progress=progress_cb,
            )
            if recs_s:
                records = recs_s
                chosen_role = "supplier"
    except SessionExpiredError as exc:
        return _session_expired_payload(exc)
    except RateLimitedError as exc:
        return {"ok": False, "error_code": "RATE_LIMITED_UNLOCK_REQUIRED", "message": str(exc)}

    if not records:
        return {"ok": False, "error_code": "NO_DATA", "message": f"No shipments found for '{company_name}' in this period."}

    await classify_records_species(records, cache_path=cfg.state_dir / "species_cache.json")
    now = datetime.now(timezone.utc)
    slug = re.sub(r"[^a-z0-9]+", "_", company_name.lower()).strip("_")[:36] or "company"
    out_path = cfg.reports_dir / now.strftime("%Y-%m-%d") / f"dossier_{slug}_{now.strftime('%H%M%S')}.xlsx"
    date_range = f"{resolved_start} to {resolved_end}" if resolved_start and resolved_end else date_window
    summary = await build_company_dossier(
        company_name=company_name,
        role=chosen_role if chosen_role != "auto" else "buyer",
        records=records,
        output_path=out_path,
        date_range=date_range,
    )
    return {"ok": True, "summary": summary}


@mcp.tool()
async def globalwits_company_dossier(
    company_name: str,
    role: str = "auto",
    date_window: str = "last_12_months",
    start_date: str | None = None,
    end_date: str | None = None,
    hs_codes: list[str] | None = None,
) -> dict[str, Any]:
    """Generate a 5-sheet Company 360° Dossier Excel workbook (Executive Dossier + AI Brief, Partner Roster, Specs & Pricing, Monthly Trend, Shipments)."""
    return await _run_company_dossier_impl(
        company_name=company_name,
        role=role,
        date_window=date_window,
        start_date=start_date,
        end_date=end_date,
        hs_codes=hs_codes,
    )


def _mask(username: str | None) -> str | None:
    if not username:
        return None
    return username[:2] + "•" * max(1, len(username) - 3) + username[-1:] if len(username) > 3 else username[0] + "••"


def _sign_in_info() -> dict[str, Any]:
    cfg = get_settings()
    return {
        "auto_login": cfg.auto_login and cfg.has_credentials,
        "source": credentials_source(),
        "username": _mask(configured_username()),
    }


def _parse_iso_date(val: str | None) -> date | None:
    if not val:
        return None
    return date.fromisoformat(val)


def _session_expired_payload(exc: SessionExpiredError) -> dict[str, Any]:
    return {
        "ok": False,
        "error_code": "SESSION_EXPIRED",
        "message": str(exc),
        "action_required": f"Run `{LOGIN_COMMAND}` in the workspace terminal and sign in manually.",
    }


def _make_client(settings: GlobalWitsSettings | None = None) -> GlobalWitsClient:
    return GlobalWitsClient(settings=settings or get_settings())


def _expand_hs_filters(
    hs_code: str | None,
    hs_codes: list[str] | None,
    hs_category: str | None,
    expand_4digit: bool = True,
) -> list[str]:
    catalog = load_hs_catalog()
    merged: list[str] = list(hs_codes or [])
    if hs_category:
        merged.extend(catalog.codes_for_category(hs_category))
    if hs_code:
        merged.insert(0, hs_code)
    return catalog.expand_codes(merged, expand_4digit=expand_4digit)


@mcp.tool()
async def globalwits_auth_status(ctx: Context | None = None) -> dict[str, Any]:
    """Check whether the saved GlobalWits GTIS6.0 Playwright session is active."""
    _remember_client(ctx)
    status = await check_session(get_settings())
    return {**status.model_dump(mode="json"), "sign_in": _sign_in_info()}


@mcp.tool()
def globalwits_list_hs_catalog(category: str | None = None) -> dict[str, Any]:
    """List the configured Chapter 44 timber HS code catalog (optionally filtered by category)."""
    catalog = load_hs_catalog()
    if category:
        try:
            codes = catalog.codes_for_category(category)
        except KeyError as exc:
            return {"ok": False, "error_code": "INVALID_CATEGORY", "message": str(exc)}
        return {
            "ok": True,
            "category": category.lower(),
            "label": catalog.categories[category.lower()],
            "entries": [catalog.entries[c].model_dump(mode="json") for c in codes],
        }
    return {
        "ok": True,
        "total_codes": len(catalog.entries),
        "categories": catalog.summary_by_category(),
    }


@mcp.tool()
def globalwits_list_country_groups() -> dict[str, Any]:
    """List reusable country groups (e.g. sea, eu_timber, logs_origins, us_canada, sam_origins, americas)."""
    cg = load_country_groups()
    return {
        "ok": True,
        "groups": [
            {"name": name, "label": cg.labels.get(name, name), "count": len(countries), "countries": countries}
            for name, countries in cg.groups.items()
        ],
    }


@mcp.tool()
async def globalwits_search_shipments(
    hs_code: str | None = None,
    hs_codes: list[str] | None = None,
    hs_category: str | None = None,
    hs_expand_4digit: bool = True,
    hs_auto_expand_to_8: bool = True,
    product_desc: str | None = None,
    buyer: str | None = None,
    supplier: str | None = None,
    origin_country: str | None = None,
    origin_countries: list[str] | None = None,
    origin_group: str | None = None,
    destination_country: str | None = None,
    destination_countries: list[str] | None = None,
    destination_group: str | None = None,
    country: str | None = None,
    direction: str = "all",
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """Query GlobalWits GTIS6.0 Trade Search (Condition Setting -> TradeSearch) and return normalized shipments."""
    try:
        expanded_hs = _expand_hs_filters(hs_code, hs_codes, hs_category, expand_4digit=hs_expand_4digit)
        cg = load_country_groups()
        origins = cg.expand(
            countries=([origin_country] if origin_country else []) + list(origin_countries or []),
            group=origin_group,
        )
        dests = cg.expand(
            countries=([destination_country] if destination_country else [])
            + ([country] if country else [])
            + list(destination_countries or []),
            group=destination_group,
        )
    except KeyError as exc:
        return {"ok": False, "error_code": "INVALID_FILTER", "message": str(exc)}

    query = SearchQuery(
        hs_codes=expanded_hs,
        product_desc=product_desc,
        buyer=buyer,
        supplier=supplier,
        origin_countries=origins,
        destination_countries=dests,
        direction=TradeDirection(direction.lower()),
        start_date=_parse_iso_date(start_date),
        end_date=_parse_iso_date(end_date),
        limit=limit,
    )
    client = _make_client()
    try:
        records = await client.search_shipments(query)
    except SessionExpiredError as exc:
        return _session_expired_payload(exc)

    total_value = round(sum((r.value_usd or 0.0) for r in records), 2)
    total_weight = round(sum((r.weight_kg or 0.0) for r in records), 2)
    return {
        "ok": True,
        "count": len(records),
        "total_value_usd": total_value,
        "total_weight_kg": total_weight,
        "sample_records": [r.model_dump(mode="json", exclude={"raw"}) for r in records[:25]],
    }


@mcp.tool()
async def globalwits_company_profile(
    company_name: str,
    role: str = "buyer",
    hs_code: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int = 500,
) -> dict[str, Any]:
    """Fetch trade records for a buyer or supplier and build an aggregated CompanyProfile."""
    normalized_role = role.lower()
    if normalized_role not in ("buyer", "supplier"):
        return {"ok": False, "error_code": "INVALID_ARGUMENT", "message": "role must be 'buyer' or 'supplier'"}

    query = SearchQuery(
        buyer=company_name if normalized_role == "buyer" else None,
        supplier=company_name if normalized_role == "supplier" else None,
        hs_code=hs_code,
        start_date=_parse_iso_date(start_date),
        end_date=_parse_iso_date(end_date),
        limit=limit,
    )
    client = _make_client()
    try:
        records = await client.search_shipments(query)
    except SessionExpiredError as exc:
        return _session_expired_payload(exc)

    profile = client.aggregate_company_profile(company_name, records, role=normalized_role)
    return {"ok": True, "profile": profile.model_dump(mode="json")}


@mcp.tool()
def globalwits_list_templates() -> dict[str, Any]:
    """List saved recurring YAML report templates under configs/reports/."""
    cfg = get_settings()
    templates = load_templates(cfg.report_configs_dir)
    return {
        "ok": True,
        "configs_dir": str(cfg.report_configs_dir),
        "templates": [t.model_dump(mode="json") for t in templates.values()],
    }


@mcp.tool()
def globalwits_list_reports(limit: int = 20) -> dict[str, Any]:
    """List recently generated Excel (.xlsx) reports under reports/."""
    cfg = get_settings()
    files = sorted(
        cfg.reports_dir.rglob("*.xlsx"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )[:limit]
    return {
        "ok": True,
        "reports_dir": str(cfg.reports_dir),
        "reports": [
            {
                "name": f.name,
                "path": str(f.resolve()),
                "size_bytes": f.stat().st_size,
                "modified_utc": datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc).isoformat(),
            }
            for f in files
        ],
    }


@mcp.tool(meta=INLINE_META)
async def globalwits_generate_report(
    template_name: str | None = None,
    title: str | None = None,
    hs_code: str | None = None,
    hs_codes: list[str] | None = None,
    hs_category: str | None = None,
    hs_expand_4digit: bool = True,
    hs_auto_expand_to_8: bool = True,
    product_desc: str | None = None,
    buyer: str | None = None,
    supplier: str | None = None,
    origin_country: str | None = None,
    origin_countries: list[str] | None = None,
    origin_group: str | None = None,
    destination_country: str | None = None,
    destination_countries: list[str] | None = None,
    destination_group: str | None = None,
    country: str | None = None,
    direction: str = "all",
    date_window: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int | None = None,
    top_n: int = 25,
    split_by: str | None = None,
    split_output_mode: str | None = None,
    output_views: list[str] | None = None,
    classify_species: bool = True,
    ai_insights: bool = True,
    show_browser: bool = False,
    local_export_path: str | None = None,
    output_filename: str | None = None,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Generate formatted Excel (.xlsx) report(s) with configurable filters, views, and AI species classification.

    Blocks until done, so use it only for quick runs: a local_export_path, or one small
    unsplit query. For templates, split_by runs or country groups, call globalwits_start_report
    and poll globalwits_job_status instead, or the request will time out.
    """
    _remember_client(ctx)
    return await _run_generate_report_impl(
        template_name=template_name,
        title=title,
        hs_code=hs_code,
        hs_codes=hs_codes,
        hs_category=hs_category,
        hs_expand_4digit=hs_expand_4digit,
        hs_auto_expand_to_8=hs_auto_expand_to_8,
        product_desc=product_desc,
        buyer=buyer,
        supplier=supplier,
        origin_country=origin_country,
        origin_countries=origin_countries,
        origin_group=origin_group,
        destination_country=destination_country,
        destination_countries=destination_countries,
        destination_group=destination_group,
        country=country,
        direction=direction,
        date_window=date_window,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
        top_n=top_n,
        split_by=split_by,
        split_output_mode=split_output_mode,
        output_views=output_views,
        classify_species=classify_species,
        ai_insights=ai_insights,
        show_browser=show_browser,
        local_export_path=local_export_path,
        output_filename=output_filename,
        progress_cb=None,
    )


async def _run_generate_report_impl(
    template_name: str | None = None,
    title: str | None = None,
    hs_code: str | None = None,
    hs_codes: list[str] | None = None,
    hs_category: str | None = None,
    hs_expand_4digit: bool = True,
    hs_auto_expand_to_8: bool = True,
    product_desc: str | None = None,
    buyer: str | None = None,
    supplier: str | None = None,
    origin_country: str | None = None,
    origin_countries: list[str] | None = None,
    origin_group: str | None = None,
    destination_country: str | None = None,
    destination_countries: list[str] | None = None,
    destination_group: str | None = None,
    country: str | None = None,
    direction: str = "all",
    date_window: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int | None = None,
    top_n: int = 25,
    split_by: str | None = None,
    split_output_mode: str | None = None,
    output_views: list[str] | None = None,
    classify_species: bool = True,
    ai_insights: bool = True,
    show_browser: bool = False,
    local_export_path: str | None = None,
    output_filename: str | None = None,
    progress_cb: Any = None,
) -> dict[str, Any]:
    cfg = get_settings()
    client = _make_client(cfg)
    cache_path = cfg.state_dir / "species_cache.json"
    now = datetime.now(timezone.utc)
    day_dir = cfg.reports_dir / now.strftime("%Y-%m-%d")
    ts_str = now.strftime("%H%M%S")

    report_title = title or "GlobalWits Trade Intelligence Report"
    prefix = "globalwits_report"
    views = list(output_views) if output_views else list(DEFAULT_VIEWS)
    effective_split_mode = split_output_mode or "separate_files"
    do_classify = classify_species
    do_insights = ai_insights
    row_limit: int | None = limit
    reuse_saved = True
    store_stats: list[dict[str, Any]] = []

    async def _insights_for(label: str, recs: list[ShipmentRecord], q: SearchQuery | None) -> InsightReport | None:
        if not do_insights:
            return None
        if progress_cb:
            progress_cb(f"{label}: deriving insights and writing the AI brief..." if llm_provider() else f"{label}: deriving insights...")
        context = {
            "title": report_title,
            "slice": label,
            "filters": _format_filter_subtitle(q, "", _compute_date_range(recs, q)) if q else "local export",
            "row_limit": row_limit,
        }
        return await generate_insights(_records_to_df(recs), context=context, row_limit=row_limit)

    if local_export_path:
        src = Path(local_export_path)
        if not src.exists():
            return {"ok": False, "error_code": "FILE_NOT_FOUND", "message": f"Local export file not found: {src}"}
        records = client.load_local_export(src)
        species_meta = (
            await classify_records_species(records, cache_path=cache_path)
            if do_classify
            else {"provider": "disabled"}
        )
        filename = output_filename or f"{src.stem}_{ts_str}.xlsx"
        if not filename.lower().endswith(".xlsx"):
            filename += ".xlsx"
        row_limit = None  # a local export is complete, not capped by a query limit
        summary = _build_single_recorded(
            records=records,
            output_path=day_dir / filename,
            title=report_title,
            query=None,
            top_n=top_n,
            output_views=views,
            slice_label="ALL",
            insights=await _insights_for(src.name, records, None),
        )
        return _with_brief_request(
            {"ok": True, "summary": summary.model_dump(mode="json"), "species_classification": species_meta}
        )

    slices_to_run: list[tuple[str, SearchQuery]] = []
    if template_name:
        templates = load_templates(cfg.report_configs_dir)
        if template_name not in templates:
            return {
                "ok": False,
                "error_code": "TEMPLATE_NOT_FOUND",
                "message": f"Template '{template_name}' not found. Available: {list(templates.keys())}",
            }
        tmpl = templates[template_name]
        # Apply any runtime overrides cleanly
        updates: dict[str, Any] = {}
        if date_window:
            updates["date_window"] = date_window
        if start_date:
            updates["start_date"] = _parse_iso_date(start_date)
        if end_date:
            updates["end_date"] = _parse_iso_date(end_date)
        if buyer is not None:
            updates["buyer"] = buyer
        if supplier is not None:
            updates["supplier"] = supplier
        if hs_code is not None:
            updates["hs_code"] = hs_code
        if hs_codes is not None:
            updates["hs_codes"] = hs_codes
        if origin_countries is not None:
            updates["origin_countries"] = origin_countries
            updates["origin_group"] = None
        if origin_group is not None:
            updates["origin_group"] = origin_group
        if destination_countries is not None:
            updates["destination_countries"] = destination_countries
            updates["destination_group"] = None
        if destination_group is not None:
            updates["destination_group"] = destination_group
        if limit is not None:
            updates["limit"] = limit
        if split_by is not None:
            updates["split_by"] = split_by
        if split_output_mode is not None:
            updates["split_output_mode"] = split_output_mode
        if output_views is not None:
            updates["output_views"] = output_views

        tmpl = tmpl.model_copy(update=updates)
        report_title = title or tmpl.title
        top_n = tmpl.top_n
        prefix = tmpl.output_prefix or tmpl.name
        views = list(tmpl.output_views)
        effective_split_mode = tmpl.split_output_mode
        do_classify = tmpl.classify_species and classify_species
        do_insights = tmpl.ai_insights and ai_insights
        row_limit = tmpl.limit
        reuse_saved = True
        slices_to_run = expand_template_queries(tmpl)
    else:
        try:
            expanded_hs = _expand_hs_filters(hs_code, hs_codes, hs_category, expand_4digit=hs_expand_4digit)
            cg = load_country_groups()
            origins = cg.expand(
                countries=([origin_country] if origin_country else []) + list(origin_countries or []),
                group=origin_group,
            )
            dests = cg.expand(
                countries=([destination_country] if destination_country else [])
                + ([country] if country else [])
                + list(destination_countries or []),
                group=destination_group,
            )
        except KeyError as exc:
            return {"ok": False, "error_code": "INVALID_FILTER", "message": str(exc)}

        resolved_start = _parse_iso_date(start_date)
        resolved_end = _parse_iso_date(end_date)
        if date_window and date_window != "custom" and (resolved_start is None or resolved_end is None):
            win_start, win_end = resolve_date_window(date_window)  # type: ignore[arg-type]
            resolved_start = resolved_start or win_start
            resolved_end = resolved_end or win_end

        query = SearchQuery(
            hs_codes=expanded_hs,
            product_desc=product_desc,
            buyer=buyer,
            supplier=supplier,
            origin_countries=origins,
            destination_countries=dests,
            direction=TradeDirection(direction.lower()),
            start_date=resolved_start,
            end_date=resolved_end,
            limit=limit,
            auto_expand_to_8=hs_auto_expand_to_8,
        )
        row_limit = query.limit
        if hs_category:
            prefix = f"timber_{hs_category}_report"
        elif hs_code:
            prefix = f"hs_{hs_code}_report"
        elif expanded_hs:
            prefix = f"hs_{expanded_hs[0]}_multi_report"
        elif buyer:
            prefix = f"buyer_{buyer[:24].replace(' ', '_')}"
        elif supplier:
            prefix = f"supplier_{supplier[:24].replace(' ', '_')}"

        if split_by == "destination_country" and dests:
            slices_to_run = [
                (cg.short_label(d), query.model_copy(update={"destination_countries": [d]}))
                for d in dests
            ]
        elif split_by == "origin_country" and origins:
            slices_to_run = [
                (cg.short_label(o), query.model_copy(update={"origin_countries": [o]}))
                for o in origins
            ]
        else:
            slices_to_run = [("ALL", query)]

    # Execute queries and classify species
    fetched_slices: list[tuple[str, list[ShipmentRecord], SearchQuery]] = []
    statistics_set_aside: dict[str, dict[str, Any]] = {}
    species_stats: list[dict[str, Any]] = []
    total_slices = len(slices_to_run)
    for slice_idx, (label, q) in enumerate(slices_to_run, start=1):
        slice_prefix = f"Slice {slice_idx}/{total_slices} ({label})"
        if progress_cb:
            progress_cb(f"{slice_prefix}: starting GTIS6.0 search...")
        try:
            search_kwargs: dict[str, Any] = {}
            if progress_cb:
                search_kwargs["on_progress"] = lambda m, sp=slice_prefix: progress_cb(f"{sp} · {m}")
            if show_browser:
                search_kwargs["headless"] = False
            if reuse_saved:
                recs, stats = await fetch_with_store(
                    TradeStore(cfg.state_dir / "trade_store"),
                    q,
                    lambda fq, kw=search_kwargs: client.search_shipments(fq, **kw),
                    progress=(lambda m, sp=slice_prefix: progress_cb(f"{sp} · {m}")) if progress_cb else None,
                )
                store_stats.append({"slice": label, **stats})
            else:
                recs = await client.search_shipments(q, **search_kwargs)
        except SessionExpiredError as exc:
            return _session_expired_payload(exc)
        except RateLimitedError as exc:
            return {
                "ok": False,
                "error_code": "RATE_LIMITED_UNLOCK_REQUIRED",
                "message": str(exc),
                "action_required": f"Run `{LOGIN_COMMAND}` to complete the GTIS6.0 unlock challenge manually, then retry.",
            }
        recs, set_aside = without_double_counting(recs)
        if set_aside:
            value = sum(r.value_usd or 0 for r in set_aside)
            statistics_set_aside[label] = {"rows": len(set_aside), "value_usd": round(value, 2),
                                           "sources": sorted({source_name(r.raw.get("SID")) for r in set_aside})}
            if progress_cb:
                progress_cb(f"{slice_prefix}: left out {len(set_aside)} trade-statistics rows (${value:,.0f}) that "
                            "count the same trade as the shipment records")
        if do_classify and recs:
            if progress_cb:
                progress_cb(f"{slice_prefix}: classifying species for {len(recs)} shipments...")
            meta = await classify_records_species(recs, cache_path=cache_path)
            species_stats.append({"slice": label, **meta})
        fetched_slices.append((label, recs, q))
    if progress_cb:
        progress_cb("Writing formatted Excel workbook(s)...")

    insights_by_slice: dict[str, InsightReport] = {}
    for label, recs, q in fetched_slices:
        ins = await _insights_for(label, recs, q)
        if ins is not None:
            aside = statistics_set_aside.get(label)
            if aside:
                ins.findings.insert(0, Finding(
                    category="Data",
                    headline=(
                        f"Totals cover the shipment records only. {aside['rows']} trade-statistics rows "
                        f"(${aside['value_usd']:,.0f}, {', '.join(aside['sources'])}) were left out: they count the "
                        "same trade from the other side, so adding them would double it."
                    ),
                    tone="warning",
                ))
            insights_by_slice[label] = ins

    if len(fetched_slices) > 1 and effective_split_mode == "single_workbook":
        filename = output_filename or f"{prefix}_{ts_str}.xlsx"
        if not filename.lower().endswith(".xlsx"):
            filename += ".xlsx"
        summary = _build_multi_recorded(
            slices=fetched_slices,
            output_path=day_dir / filename,
            title=report_title,
            top_n=top_n,
            output_views=views,
            insights_by_slice=insights_by_slice,
        )
        return _with_brief_request(
            {
                "ok": True,
                "mode": "single_workbook",
                "summary": summary.model_dump(mode="json"),
                "species_classification": species_stats,
            }
        )

    summaries = []
    for label, recs, q in fetched_slices:
        slice_suffix = "" if label == "ALL" else f"_{label}"
        slice_title = report_title if label == "ALL" else f"{report_title} ({label})"
        filename = (
            output_filename
            if (output_filename and len(fetched_slices) == 1)
            else f"{prefix}{slice_suffix}_{ts_str}.xlsx"
        )
        if not filename.lower().endswith(".xlsx"):
            filename += ".xlsx"
        s = _build_single_recorded(
            records=recs,
            output_path=day_dir / filename,
            title=slice_title,
            query=q,
            top_n=top_n,
            output_views=views,
            slice_label=label,
            insights=insights_by_slice.get(label),
        )
        summaries.append(s.model_dump(mode="json"))

    extra: dict[str, Any] = {"saved_data": store_stats} if store_stats else {}
    if len(summaries) == 1:
        return _with_brief_request(
            {"ok": True, "summary": summaries[0], "species_classification": species_stats, **extra}
        )
    return _with_brief_request(
        {
            "ok": True,
            "mode": "separate_files",
            "count": len(summaries),
            "summaries": summaries,
            "species_classification": species_stats,
            **extra,
        }
    )


# ---------------------------------------------------------------------------
# AI brief written by the agent in the client (no API key needed)
# ---------------------------------------------------------------------------
#
# Each workbook's build inputs are saved under .state/report_inputs/, so it can be rebuilt with an
# agent-written brief. (Editing the .xlsx in place with openpyxl would drop its charts.)

AGENT_BRIEF_INSTRUCTIONS = (
    "Write the AI brief yourself from `facts` (pre-computed from the shipment data), then call "
    "globalwits_save_ai_brief(report_path, slice_label, summary, opportunities, risks, actions) once per entry. "
    + BRIEF_SYSTEM_PROMPT.replace("Respond with a JSON object: ", "Lists: ")
)


def _inputs_path(report_path: Path) -> Path:
    key = hashlib.sha1(str(report_path.resolve()).lower().encode("utf-8")).hexdigest()[:16]
    path = get_settings().state_dir / "report_inputs"
    path.mkdir(parents=True, exist_ok=True)
    return path / f"{key}.json"


def _dump_records(records: list[ShipmentRecord]) -> list[dict[str, Any]]:
    return [r.model_dump(mode="json", exclude={"raw"}) for r in records]


def _build_single_recorded(*, records, output_path: Path, title, query, top_n, output_views, slice_label, insights):
    summary = build_excel_report(
        records=records, output_path=output_path, title=title, query=query, top_n=top_n,
        output_views=output_views, slice_label=slice_label, insights=insights,
    )
    _inputs_path(output_path).write_text(
        json.dumps(
            {
                "kind": "single",
                "output_path": str(output_path.resolve()),
                "title": title,
                "query": query.model_dump(mode="json") if query else None,
                "top_n": top_n,
                "output_views": output_views,
                "slice_label": slice_label,
                "records": _dump_records(records),
                "insights": {slice_label: insights.model_dump(mode="json")} if insights else {},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return summary


def _build_multi_recorded(*, slices, output_path: Path, title, top_n, output_views, insights_by_slice):
    summary = build_multi_slice_workbook(
        slices=slices, output_path=output_path, title=title, top_n=top_n,
        output_views=output_views, insights_by_slice=insights_by_slice,
    )
    _inputs_path(output_path).write_text(
        json.dumps(
            {
                "kind": "multi",
                "output_path": str(output_path.resolve()),
                "title": title,
                "top_n": top_n,
                "output_views": output_views,
                "slices": [
                    {"label": label, "query": q.model_dump(mode="json") if q else None, "records": _dump_records(recs)}
                    for label, recs, q in slices
                ],
                "insights": {k: v.model_dump(mode="json") for k, v in insights_by_slice.items()},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return summary


def _pending_brief_entries(report_path: Path) -> list[dict[str, Any]]:
    path = _inputs_path(report_path)
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return [
        {"report_path": data["output_path"], "slice_label": label, "facts": ins.get("brief_facts")}
        for label, ins in data.get("insights", {}).items()
        if ins.get("brief_status") == "pending_agent" and ins.get("brief_facts")
    ]


def _with_brief_request(result: dict[str, Any]) -> dict[str, Any]:
    """Attach what the agent needs to write any AI briefs that are still pending."""
    paths = [s["output_path"] for s in ([result["summary"]] if "summary" in result else result.get("summaries", []))]
    pending = [e for p in paths for e in _pending_brief_entries(Path(p))]
    if pending:
        result["ai_brief_request"] = {"instructions": AGENT_BRIEF_INSTRUCTIONS, "pending": pending}
    return result


def _rebuild_from_inputs(data: dict[str, Any]) -> Any:
    insights = {k: InsightReport.model_validate(v) for k, v in data.get("insights", {}).items()}
    out = Path(data["output_path"])
    if data["kind"] == "single":
        return build_excel_report(
            records=[ShipmentRecord.model_validate(r) for r in data["records"]],
            output_path=out,
            title=data["title"],
            query=SearchQuery.model_validate(data["query"]) if data.get("query") else None,
            top_n=data["top_n"],
            output_views=data["output_views"],
            slice_label=data["slice_label"],
            insights=insights.get(data["slice_label"]),
        )
    slices = [
        (
            s["label"],
            [ShipmentRecord.model_validate(r) for r in s["records"]],
            SearchQuery.model_validate(s["query"]) if s.get("query") else None,
        )
        for s in data["slices"]
    ]
    return build_multi_slice_workbook(
        slices=slices, output_path=out, title=data["title"], top_n=data["top_n"],
        output_views=data["output_views"], insights_by_slice=insights,
    )


def _report_in_reports_dir(report_path: str) -> Path | None:
    target = Path(report_path).resolve()
    try:
        target.relative_to(get_settings().reports_dir.resolve())
    except ValueError:
        return None
    return target


@mcp.tool()
def globalwits_get_brief_request(report_path: str) -> dict[str, Any]:
    """Get the pre-computed facts for a report whose AI brief has not been written yet.

    Use when a report's ai_status is 'pending_agent' (e.g. it was run from the Report Studio).
    Write the brief from the facts, then save it with globalwits_save_ai_brief.
    """
    target = _report_in_reports_dir(report_path)
    if target is None:
        return {"ok": False, "error_code": "ACCESS_DENIED", "message": "Only reports under reports/ are supported."}
    pending = _pending_brief_entries(target)
    if not pending:
        return {"ok": True, "pending": [], "message": "No AI brief is pending for this report."}
    return {"ok": True, "instructions": AGENT_BRIEF_INSTRUCTIONS, "pending": pending}


@mcp.tool()
def globalwits_save_ai_brief(
    report_path: str,
    summary: list[str],
    opportunities: list[str],
    risks: list[str],
    actions: list[str],
    slice_label: str | None = None,
) -> dict[str, Any]:
    """Save an AI brief you wrote from globalwits_get_brief_request facts into the report workbook.

    The workbook is regenerated with the brief on its 'AI Insights' sheet and in the Executive
    Summary. Each item is one plain sentence; use only numbers and names present in the facts.
    slice_label picks the country slice in a multi-country workbook (omit for single reports).
    """
    target = _report_in_reports_dir(report_path)
    if target is None or not target.exists():
        return {"ok": False, "error_code": "FILE_NOT_FOUND", "message": f"Report not found under reports/: {report_path}"}
    inputs = _inputs_path(target)
    if not inputs.exists():
        return {"ok": False, "error_code": "NO_BUILD_INPUTS", "message": "This report predates AI briefs; generate it again."}
    data = json.loads(inputs.read_text(encoding="utf-8"))
    labels = list(data.get("insights", {}))
    label = slice_label or (labels[0] if len(labels) == 1 else None)
    if label not in data.get("insights", {}):
        return {"ok": False, "error_code": "SLICE_NOT_FOUND", "message": f"Pass slice_label as one of: {labels}"}
    brief = brief_from_dict(
        {"summary": summary, "opportunities": opportunities, "risks": risks, "actions": actions}, "agent", "client agent"
    )
    if not brief.summary:
        return {"ok": False, "error_code": "EMPTY_BRIEF", "message": "summary needs at least one bullet."}
    data["insights"][label]["brief"] = brief.model_dump(mode="json")
    data["insights"][label]["brief_status"] = "ok"
    try:
        rebuilt = _rebuild_from_inputs(data)
    except PermissionError:
        return {"ok": False, "error_code": "FILE_LOCKED", "message": "Close the workbook in Excel, then try again."}
    inputs.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    remaining = [e["slice_label"] for e in _pending_brief_entries(target)]
    return {"ok": True, "summary": rebuilt.model_dump(mode="json"), "still_pending_slices": remaining}


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
