"""Send generated reports by email through Gmail SMTP (or any SMTP server).

Gmail needs an *app password* (Google Account -> Security -> 2-Step Verification -> App passwords),
set as GLOBALWITS_SMTP_USER / GLOBALWITS_SMTP_PASSWORD in .env. The account password does not work.
"""

from __future__ import annotations

from email.message import EmailMessage
from email.utils import formataddr, make_msgid
import html
from pathlib import Path
import re
import smtplib
import ssl
from typing import Any

from globalwits_mcp.config import GlobalWitsSettings, get_settings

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
    text: str,
    html_body: str | None = None,
    attachments: list[Path] | None = None,
    settings: GlobalWitsSettings | None = None,
) -> None:
    cfg = settings or get_settings()
    if not cfg.smtp_configured:
        raise MailError(
            "Email is not set up. Put GLOBALWITS_SMTP_USER (your Gmail address) and GLOBALWITS_SMTP_PASSWORD "
            "(a Gmail app password) in .env, then restart the service."
        )
    if not to:
        raise MailError("No recipients.")

    msg = EmailMessage()
    msg["From"] = formataddr((cfg.mail_from_name, cfg.smtp_user or ""))
    msg["To"] = ", ".join(to)
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=(cfg.smtp_user or "localhost").split("@")[-1])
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


def _fmt_money(v: Any) -> str:
    try:
        return f"${float(v):,.0f}"
    except (TypeError, ValueError):
        return "-"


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

    text_lines = [f"{schedule_name}", ""]
    html_parts = [
        "<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#1f2933;max-width:640px'>",
        f"<h2 style='margin:0 0 4px;font-size:18px'>{html.escape(schedule_name)}</h2>",
    ]
    for s in summaries:
        label = s.get("title", "Report")
        stats = f"{_fmt_int(s.get('total_shipments'))} shipments, {_fmt_money(s.get('total_value_usd'))}"
        if s.get("total_volume_m3"):
            stats += f", {_fmt_int(s.get('total_volume_m3'))} m³"
        if s.get("avg_price_per_m3"):
            stats += f", average {_fmt_money(s.get('avg_price_per_m3'))}/m³"
        stats += f", {_fmt_int(s.get('unique_buyers'))} customers, {_fmt_int(s.get('unique_suppliers'))} suppliers"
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
        where = f" Download it from {cfg.public_url}" if cfg.public_url else " It is in the reports folder on the server."
        note = f"Too large to attach: {', '.join(p.name for p in too_big)}.{where}"
        text_lines.append(note)
        html_parts.append(f"<p>{html.escape(note)}</p>")
    if cfg.public_url:
        text_lines.append(f"Manage reports: {cfg.public_url}")
        html_parts.append(
            f"<p style='color:#52606d'>Manage reports: <a href='{html.escape(cfg.public_url)}'>"
            f"{html.escape(cfg.public_url)}</a></p>"
        )
    html_parts.append("</div>")
    return subject, "\n".join(text_lines), "".join(html_parts), attachments
