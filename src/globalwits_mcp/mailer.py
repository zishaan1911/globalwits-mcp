"""Send generated reports by email through Gmail SMTP (or any SMTP server).

Gmail needs an *app password* (Google Account -> Security -> 2-Step Verification -> App passwords),
set as GLOBALWITS_SMTP_USER / GLOBALWITS_SMTP_PASSWORD in .env. The account password does not work.
"""

from __future__ import annotations

from email.message import EmailMessage
from email.utils import formataddr, make_msgid
import html
import logging
from pathlib import Path
import re
import smtplib
import ssl
from typing import Any

from globalwits_mcp.config import GlobalWitsSettings, get_settings

log = logging.getLogger("globalwits.mailer")

XLSX_MIME = ("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet")
_EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")


class MailError(RuntimeError):
    pass


def parse_recipients(raw: str | list[str] | None) -> list[str]:
    """Split 'a@x.com, b@y.com; c@z.com' (or a list) into clean addresses; raise on a bad one."""
    items = raw if isinstance(raw, list) else re.split(r"[,;\s]+", raw or "")
    out: list[str] = []
    for item in items:
        addr = item.strip()
        if not addr:
            continue
        if not _EMAIL_RE.match(addr):
            raise ValueError(f"Not a valid email address: {addr}")
        if addr.lower() not in (a.lower() for a in out):
            out.append(addr)
    return out


def send_email(
    *,
    to: list[str],
    subject: str,
    cc: list[str] | None = None,
    text: str,
    html_body: str | None = None,
    attachments: list[Path] | None = None,
    in_reply_to: str | None = None,
    settings: GlobalWitsSettings | None = None,
    review: bool = True,
) -> None:
    cfg = settings or get_settings()
    if not cfg.smtp_configured:
        raise MailError(
            "Email is not set up. Put GLOBALWITS_SMTP_USER (your Gmail address) and GLOBALWITS_SMTP_PASSWORD "
            "(a Gmail app password) in .env, then restart the service."
        )
    if not to:
        raise MailError("No recipients.")
    if review and cfg.review_emails and attachments:
        text, html_body = _reviewed(subject, text, html_body, attachments)

    msg = EmailMessage()
    msg["From"] = formataddr((cfg.mail_from_name, cfg.smtp_user or ""))
    msg["To"] = ", ".join(to)
    cc = [a for a in (cc or []) if a.lower() not in {t.lower() for t in to}]
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=(cfg.smtp_user or "localhost").split("@")[-1])
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg["Auto-Submitted"] = "auto-replied" if in_reply_to else "auto-generated"
    msg.set_content(text)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    for path in attachments or []:
        msg.add_attachment(path.read_bytes(), maintype=XLSX_MIME[0], subtype=XLSX_MIME[1], filename=path.name)

    context = ssl.create_default_context()
    try:
        if cfg.smtp_port == 465:
            with smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, context=context, timeout=60) as smtp:
                smtp.login(cfg.smtp_user or "", cfg.smtp_password or "")
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=60) as smtp:
                smtp.starttls(context=context)
                smtp.login(cfg.smtp_user or "", cfg.smtp_password or "")
                smtp.send_message(msg)
    except smtplib.SMTPAuthenticationError as exc:
        raise MailError(
            "Gmail refused the login. Use an app password (not your normal password) and check "
            "GLOBALWITS_SMTP_USER."
        ) from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError(f"Could not send email: {exc}") from exc


def _reviewed(subject: str, text: str, html_body: str | None, attachments: list[Path]) -> tuple[str, str | None]:
    """The text checked by the AI against the attached workbooks; corrected when it found mistakes."""
    from globalwits_mcp.reporting.review import review_email, text_to_html

    result = review_email(subject, text, attachments)
    if result.verdict == "revise" and result.revised_text:
        log.info("Review corrected %r: %s", subject, "; ".join(result.issues) or "no details")
        return result.revised_text, text_to_html(result.revised_text)
    if result.issues:
        log.info("Review of %r: %s", subject, "; ".join(result.issues))
    return text, html_body


def _fmt_money(v: Any) -> str:
    try:
        return f"${float(v):,.0f}"
    except (TypeError, ValueError):
        return "-"


def _stats_line(s: dict) -> str:
    """Shipments, value and named companies; trade-statistics rows are counted apart, as they are not shipments."""
    rows, stats_rows = int(s.get("total_shipments") or 0), int(s.get("statistics_rows") or 0)
    parts = []
    if rows - stats_rows:
        parts.append(f"{_fmt_int(rows - stats_rows)} shipments")
    if stats_rows:
        parts.append(f"{_fmt_int(stats_rows)} trade-statistics rows (monthly totals, no company names)")
    parts.append(_fmt_money(s.get("total_value_usd")))
    if s.get("unique_buyers") or s.get("unique_suppliers"):
        parts.append(f"{_fmt_int(s.get('unique_buyers'))} customers, {_fmt_int(s.get('unique_suppliers'))} suppliers")
    else:
        parts.append("no company names in this data")
    return ", ".join(parts)


def _fmt_int(v: Any) -> str:
    try:
        return f"{int(v):,}"
    except (TypeError, ValueError):
        return "-"


def report_summaries(result: dict[str, Any]) -> list[dict[str, Any]]:
    """The workbook summaries in a report result, whatever its mode."""
    if result.get("summaries"):
        return list(result["summaries"])
    return [result["summary"]] if result.get("summary") else []


def compose_report_email(
    *,
    schedule_name: str,
    result: dict[str, Any],
    settings: GlobalWitsSettings | None = None,
) -> tuple[str, str, str, list[Path]]:
    """Build (subject, text, html, attachments) for a finished report run."""
    cfg = settings or get_settings()
    summaries = report_summaries(result)
    limit_bytes = cfg.max_attachment_mb * 1024 * 1024
    attachments: list[Path] = []
    too_big: list[Path] = []
    total = 0
    for s in summaries:
        path = Path(s["output_path"])
        if not path.exists():
            continue
        size = path.stat().st_size
        if total + size <= limit_bytes:
            attachments.append(path)
            total += size
        else:
            too_big.append(path)

    title = summaries[0]["title"] if len(summaries) == 1 else schedule_name
    date_range = summaries[0].get("date_range", "") if summaries else ""
    subject = f"{title}" + (f" ({date_range})" if date_range else "")

    # One report titled like the run would print its name twice.
    same = len(summaries) == 1 and summaries[0].get("title") == schedule_name
    text_lines = [] if same else [f"{schedule_name}", ""]
    html_parts = [
        "<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#1f2933;max-width:640px'>",
        "" if same else f"<h2 style='margin:0 0 4px;font-size:18px'>{html.escape(schedule_name)}</h2>",
    ]
    for s in summaries:
        label = s.get("title", "Report")
        stats = _stats_line(s)
        text_lines += [label, f"  {s.get('date_range', '')}", f"  {stats}"]
        html_parts.append(
            f"<h3 style='margin:16px 0 2px;font-size:15px'>{html.escape(label)}</h3>"
            f"<div style='color:#52606d'>{html.escape(s.get('date_range', ''))}</div>"
            f"<div>{html.escape(stats)}</div>"
        )
        insights = [i for i in (s.get("insights") or []) if i][:5]
        if insights:
            text_lines += [f"  - {i}" for i in insights]
            html_parts.append("<ul style='margin:6px 0 0;padding-left:18px'>")
            html_parts += [f"<li>{html.escape(i)}</li>" for i in insights]
            html_parts.append("</ul>")
        text_lines.append("")

    if attachments:
        names = ", ".join(p.name for p in attachments)
        text_lines.append(f"Attached: {names}")
        html_parts.append(f"<p style='margin-top:16px'>Attached: {html.escape(names)}</p>")
    if too_big:
        note = f"Too large to attach: {', '.join(p.name for p in too_big)}. Saved in the reports folder on the server."
        text_lines.append(note)
        html_parts.append(f"<p>{html.escape(note)}</p>")
    html_parts.append("</div>")
    return subject, "\n".join(text_lines), "".join(html_parts), attachments


def parse_split_recipients(raw: dict[str, Any] | str | None) -> dict[str, list[str]]:
    """Normalize per-country split recipients from a dict or 'CODE: a@b.com, c@d.com' lines."""
    if not raw:
        return {}
    out: dict[str, list[str]] = {}
    if isinstance(raw, str):
        for line in raw.splitlines():
            line = line.strip()
            if not line or ":" not in line:
                continue
            key, vals = line.split(":", 1)
            k = key.strip().upper()
            addrs = parse_recipients(vals)
            if k and addrs:
                out[k] = addrs
        return out
    for key, vals in raw.items():
        k = str(key).strip().upper()
        addrs = parse_recipients(vals)
        if k and addrs:
            out[k] = addrs
    return out


def send_report_result(
    *,
    title: str,
    result: dict[str, Any],
    recipients: list[str] | None = None,
    cc: list[str] | None = None,
    split_recipients: dict[str, list[str]] | None = None,
    settings: GlobalWitsSettings | None = None,
) -> list[str]:
    """Deliver a finished report result to recipients / CC / per-country split batches. Returns all emailed addresses."""
    to_default = list(recipients or [])
    cc_list = list(cc or [])
    split_map = {k.upper(): list(v) for k, v in (split_recipients or {}).items() if v}
    summaries = report_summaries(result)
    sent_to: list[str] = []

    if split_map and summaries:
        batches: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        for s in summaries:
            sl = (s.get("slice_label") or "").upper()
            targets = split_map.get(sl) or to_default
            if targets:
                batches.setdefault(tuple(targets), []).append(s)
        for batch_to, batch_sums in batches.items():
            subject, text, html_body, files = compose_report_email(
                schedule_name=title,
                result={"summaries": batch_sums},
                settings=settings,
            )
            send_email(
                to=list(batch_to),
                cc=cc_list or None,
                subject=subject,
                text=text,
                html_body=html_body,
                attachments=files,
                settings=settings,
            )
            for addr in batch_to:
                if addr not in sent_to:
                    sent_to.append(addr)
        return sent_to

    if to_default:
        subject, text, html_body, files = compose_report_email(
            schedule_name=title,
            result=result,
            settings=settings,
        )
        send_email(
            to=to_default,
            cc=cc_list or None,
            subject=subject,
            text=text,
            html_body=html_body,
            attachments=files,
            settings=settings,
        )
        return to_default
    return []


def compose_single_file_email(
    *,
    file_path: Path,
    note: str = "",
    settings: GlobalWitsSettings | None = None,
) -> tuple[str, str, str, list[Path]]:
    """Build (subject, text, html, attachments) for emailing an existing workbook from the Reports tab."""
    cfg = settings or get_settings()
    subject = f"GlobalWits Report: {file_path.stem}"
    limit_bytes = cfg.max_attachment_mb * 1024 * 1024
    attachments = [file_path] if file_path.exists() and file_path.stat().st_size <= limit_bytes else []
    clean_note = (note or "").strip()
    text_lines = [f"GlobalWits Trade Report: {file_path.name}", ""]
    html_parts = [
        "<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#1f2933;max-width:640px'>",
        f"<h2 style='margin:0 0 8px;font-size:17px'>{html.escape(file_path.name)}</h2>",
    ]
    if clean_note:
        text_lines += [clean_note, ""]
        html_parts.append(f"<p style='margin:0 0 12px'>{html.escape(clean_note)}</p>")
    if attachments:
        text_lines.append(f"Attached: {file_path.name}")
        html_parts.append(f"<p>Attached: <strong>{html.escape(file_path.name)}</strong></p>")
    else:
        msg = f"File exceeds the {cfg.max_attachment_mb} MB attachment limit."
        text_lines.append(msg)
        html_parts.append(f"<p>{html.escape(msg)}</p>")
    html_parts.append("</div>")
    return subject, "\n".join(text_lines), "".join(html_parts), attachments
