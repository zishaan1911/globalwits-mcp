"""Scheduled reports: run a template daily / weekly / monthly / quarterly / yearly and email the workbook.

Schedules live in .state/schedules.json (they hold recipients' email addresses, so they stay out of
git). The scheduler loop runs inside the web service (`globalwits-web`), which must stay running for
schedules to fire. A run missed while the service was off happens once, as soon as it is back.
Times are the server's local time.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
import json
import logging
import os
from pathlib import Path
import threading
from typing import Any, Literal
import uuid

from pydantic import BaseModel, Field, field_validator, model_validator

from globalwits_mcp import jobs
from globalwits_mcp.config import get_settings

log = logging.getLogger("globalwits.schedules")

Frequency = Literal["daily", "weekly", "monthly", "quarterly", "yearly"]
FREQUENCIES: tuple[str, ...] = ("daily", "weekly", "monthly", "quarterly", "yearly")
QUARTER_MONTHS = (1, 4, 7, 10)

# The period a report covers when the schedule doesn't say: the whole period just finished.
DEFAULT_WINDOW: dict[str, str] = {
    "daily": "last_7_days",
    "weekly": "last_7_days",
    "monthly": "previous_month",
    "quarterly": "previous_quarter",
    "yearly": "previous_year",
}
WINDOW_CHOICES: tuple[str, ...] = (
    "auto",  # DEFAULT_WINDOW for the frequency
    "template",  # whatever the template says
    "last_7_days",
    "last_30_days",
    "last_90_days",
    "last_6_months",
    "last_12_months",
    "ytd",
    "previous_month",
    "previous_quarter",
    "previous_year",
    "previous_6_months",
    "previous_12_months",
)


def _now() -> datetime:
    """Local wall-clock time, naive (schedules are in the server's local time)."""
    return datetime.now().replace(microsecond=0)


class Schedule(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:10])
    name: str = Field(min_length=1, max_length=120)
    template_name: str = Field(min_length=1)
    frequency: Frequency = "monthly"
    time: str = Field(default="07:00", description="HH:MM, server local time")
    weekday: int = Field(default=0, ge=0, le=6, description="Weekly: 0 = Monday ... 6 = Sunday")
    day: int = Field(default=1, ge=1, le=28, description="Monthly / quarterly / yearly: day of the month")
    month: int = Field(default=1, ge=1, le=12, description="Yearly: month")
    date_window: str = Field(default="auto")
    recipients: list[str] = Field(default_factory=list, description="To: every workbook without its own recipients")
    cc: list[str] = Field(default_factory=list, description="Cc on every email")
    split_recipients: dict[str, list[str]] = Field(
        default_factory=dict,
        description="Per split (e.g. ID, MY): that workbook goes in its own email to these addresses",
    )
    enabled: bool = True
    created_at: datetime = Field(default_factory=_now)
    anchor_at: datetime = Field(default_factory=_now, description="Next run is the first slot after this")
    last_run_at: datetime | None = None
    last_status: str | None = None  # running | ok | failed
    last_message: str | None = None
    last_reports: list[str] = Field(default_factory=list)

    @field_validator("time")
    @classmethod
    def _check_time(cls, v: str) -> str:
        try:
            hh, mm = v.strip().split(":")
            h, m = int(hh), int(mm)
        except ValueError:
            raise ValueError("time must look like 07:30") from None
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise ValueError("time must be between 00:00 and 23:59")
        return f"{h:02d}:{m:02d}"

    @field_validator("date_window")
    @classmethod
    def _check_window(cls, v: str) -> str:
        if v not in WINDOW_CHOICES:
            raise ValueError(f"date_window must be one of {', '.join(WINDOW_CHOICES)}")
        return v

    @field_validator("recipients")
    @classmethod
    def _check_recipients(cls, v: list[str]) -> list[str]:
        from globalwits_mcp.mailer import parse_recipients

        return parse_recipients(v)

    @field_validator("cc")
    @classmethod
    def _check_cc(cls, v: list[str]) -> list[str]:
        from globalwits_mcp.mailer import parse_recipients

        return parse_recipients(v)

    @field_validator("split_recipients")
    @classmethod
    def _check_split(cls, v: dict[str, list[str]]) -> dict[str, list[str]]:
        from globalwits_mcp.mailer import parse_recipients

        out = {k.strip().upper(): parse_recipients(addrs) for k, addrs in (v or {}).items() if k.strip()}
        return {k: addrs for k, addrs in out.items() if addrs}

    @model_validator(mode="after")
    def _someone_to_send_to(self) -> "Schedule":
        if not self.recipients and not self.split_recipients:
            raise ValueError("add at least one recipient")
        return self

    def recipients_for(self, slice_label: str | None) -> list[str]:
        """Who gets the workbook for one split (falls back to the general recipients)."""
        return self.split_recipients.get((slice_label or "").upper()) or self.recipients

    # --- timing ---------------------------------------------------------------------------

    def _matches(self, d: date) -> bool:
        if self.frequency == "daily":
            return True
        if self.frequency == "weekly":
            return d.weekday() == self.weekday
        if d.day != self.day:
            return False
        if self.frequency == "monthly":
            return True
        if self.frequency == "quarterly":
            return d.month in QUARTER_MONTHS
        return d.month == self.month  # yearly

    def next_run_after(self, after: datetime) -> datetime:
        h, m = (int(x) for x in self.time.split(":"))
        d = after.date()
        for _ in range(400):  # a year and a bit covers every frequency
            if self._matches(d):
                slot = datetime(d.year, d.month, d.day, h, m)
                if slot > after:
                    return slot
            d += timedelta(days=1)
        raise RuntimeError("no upcoming run found")  # unreachable with validated fields

    @property
    def next_run_at(self) -> datetime:
        return self.next_run_after(self.anchor_at)

    def is_due(self, now: datetime | None = None) -> bool:
        return self.enabled and self.last_status != "running" and self.next_run_at <= (now or _now())

    @property
    def effective_window(self) -> str | None:
        """The date_window to pass to the report run (None = the template's own)."""
        if self.date_window == "template":
            return None
        if self.date_window == "auto":
            return DEFAULT_WINDOW[self.frequency]
        return self.date_window

    def describe(self) -> str:
        days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
        months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
        if self.frequency == "daily":
            when = "Every day"
        elif self.frequency == "weekly":
            when = f"Every {days[self.weekday]}"
        elif self.frequency == "monthly":
            when = f"Monthly on day {self.day}"
        elif self.frequency == "quarterly":
            when = f"Quarterly on day {self.day} of Jan, Apr, Jul, Oct"
        else:
            when = f"Yearly on {self.day} {months[self.month - 1]}"
        return f"{when} at {self.time}"

    def public(self) -> dict[str, Any]:
        data = self.model_dump(mode="json")
        data["next_run_at"] = self.next_run_at.isoformat() if self.enabled else None
        data["description"] = self.describe()
        data["effective_window"] = self.effective_window or "template"
        return data


# --- storage ---------------------------------------------------------------------------------

_LOCK = threading.RLock()


def _store_path() -> Path:
    return get_settings().state_dir / "schedules.json"


def load_schedules() -> dict[str, Schedule]:
    with _LOCK:
        path = _store_path()
        if not path.exists():
            return {}
        raw = json.loads(path.read_text(encoding="utf-8") or "[]")
        out: dict[str, Schedule] = {}
        for item in raw:
            try:
                s = Schedule.model_validate(item)
                out[s.id] = s
            except Exception as exc:  # keep the others usable if one entry is broken
                log.warning("Skipping invalid schedule %r: %s", item.get("id"), exc)
        return out


def _save_all(items: dict[str, Schedule]) -> None:
    path = _store_path()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps([s.model_dump(mode="json") for s in items.values()], indent=2), encoding="utf-8")
    os.replace(tmp, path)


def upsert_schedule(data: dict[str, Any], schedule_id: str | None = None) -> Schedule:
    """Create a schedule, or update one (keeping its run history). Restarts its timing from now."""
    with _LOCK:
        items = load_schedules()
        if schedule_id:
            if schedule_id not in items:
                raise KeyError(schedule_id)
            current = items[schedule_id].model_dump()
            editable = {k: v for k, v in data.items() if k in _EDITABLE}
            sched = Schedule.model_validate({**current, **editable, "anchor_at": _now()})
        else:
            sched = Schedule.model_validate({k: v for k, v in data.items() if k in _EDITABLE})
        items[sched.id] = sched
        _save_all(items)
        return sched


_EDITABLE = {
    "name", "template_name", "frequency", "time", "weekday", "day", "month", "date_window",
    "recipients", "cc", "split_recipients", "enabled",
}


def delete_schedule(schedule_id: str) -> bool:
    with _LOCK:
        items = load_schedules()
        if items.pop(schedule_id, None) is None:
            return False
        _save_all(items)
        return True


def _update(schedule_id: str, **fields: Any) -> Schedule | None:
    with _LOCK:
        items = load_schedules()
        sched = items.get(schedule_id)
        if sched is None:
            return None
        sched = sched.model_copy(update=fields)
        items[schedule_id] = sched
        _save_all(items)
        return sched


# --- running ---------------------------------------------------------------------------------


async def run_schedule(schedule_id: str, progress: jobs.ProgressFn) -> dict[str, Any]:
    """Build the schedule's report and email it. Failures are emailed to the sender address."""
    from globalwits_mcp import mailer
    from globalwits_mcp.server import _run_generate_report_impl

    sched = load_schedules().get(schedule_id)
    if sched is None:
        return {"ok": False, "error_code": "SCHEDULE_NOT_FOUND", "message": f"Schedule {schedule_id} no longer exists."}
    _update(schedule_id, last_status="running", last_run_at=_now(), anchor_at=_now(), last_message="Running")

    try:
        result = await _run_generate_report_impl(
            template_name=sched.template_name,
            date_window=sched.effective_window,
            progress_cb=progress,
        )
    except Exception as exc:  # report the failure like any other
        result = {"ok": False, "error_code": "REPORT_FAILED", "message": f"{type(exc).__name__}: {exc}"}

    if not result.get("ok"):
        message = result.get("message") or result.get("error_code") or "Report failed"
        if result.get("action_required"):
            message += f" {result['action_required']}"
        _notify_failure(sched, message, progress)
        _update(schedule_id, last_status="failed", last_message=message)
        return result

    summaries = mailer.report_summaries(result)
    reports = [s["output_path"] for s in summaries]
    sent_to: list[str] = []
    skipped: list[str] = []
    try:
        for to, batch in email_batches(sched, summaries):
            if not to:
                skipped += [s.get("slice_label") or "ALL" for s in batch]
                continue
            label = ", ".join(s.get("slice_label") or "ALL" for s in batch)
            progress(f"Emailing {label} to {', '.join(to)}" + (f" (cc {', '.join(sched.cc)})" if sched.cc else "") + "...")
            part = {**result, "summaries": batch, "summary": None}
            subject, text, html_body, attachments = mailer.compose_report_email(schedule_name=sched.name, result=part)
            await asyncio.to_thread(
                mailer.send_email, to=to, cc=sched.cc, subject=subject, text=text, html_body=html_body, attachments=attachments
            )
            sent_to += [a for a in to if a not in sent_to]
    except Exception as exc:
        message = f"Report built but the email failed: {exc}"
        if sent_to:
            message += f" (already sent to {', '.join(sent_to)})"
        _update(schedule_id, last_status="failed", last_message=message, last_reports=reports)
        return {**result, "ok": False, "error_code": "EMAIL_FAILED", "message": message}

    message = f"Sent to {', '.join(sent_to)}" if sent_to else "Nothing sent"
    if skipped:
        message += f"; no recipient for {', '.join(skipped)}"
    _update(schedule_id, last_status="ok", last_message=message, last_reports=reports)
    return {**result, "emailed_to": sent_to, "cc": sched.cc, "no_recipient": skipped}


def email_batches(sched: Schedule, summaries: list[dict[str, Any]]) -> list[tuple[list[str], list[dict[str, Any]]]]:
    """Group workbooks by who receives them: a split with its own recipients gets its own email."""
    batches: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for s in summaries:
        to = tuple(sched.recipients_for(s.get("slice_label")))
        batches.setdefault(to, []).append(s)
    return [(list(to), batch) for to, batch in batches.items()]


def _notify_failure(sched: Schedule, message: str, progress: jobs.ProgressFn) -> None:
    from globalwits_mcp import mailer

    cfg = get_settings()
    if not cfg.smtp_configured:
        return
    try:
        mailer.send_email(
            to=[cfg.smtp_user or ""],
            subject=f"Scheduled report failed: {sched.name}",
            text=f"The scheduled report '{sched.name}' ({sched.describe()}) failed:\n\n{message}\n"
            + (f"\nManage reports: {cfg.public_url}\n" if cfg.public_url else ""),
        )
        progress(f"Failure notice sent to {cfg.smtp_user}")
    except Exception as exc:
        progress(f"Could not send the failure notice: {exc}")


def start_schedule_job(schedule_id: str) -> dict[str, Any]:
    sched = load_schedules().get(schedule_id)
    label = f"Scheduled: {sched.name}" if sched else f"Scheduled: {schedule_id}"

    async def fn(progress: jobs.ProgressFn) -> dict[str, Any]:
        return await run_schedule(schedule_id, progress)

    return jobs.start_job("schedule", label, fn)


def recover_interrupted() -> None:
    """A schedule left 'running' by a crash or restart is marked failed, so it can run again."""
    for sched in load_schedules().values():
        if sched.last_status == "running":
            _update(sched.id, last_status="failed", last_message="Interrupted (the service stopped during the run)")


async def scheduler_loop(poll_s: float = 30.0) -> None:
    """Start every due schedule; runs until cancelled."""
    recover_interrupted()
    log.info("Scheduler started")
    while True:
        try:
            for sched in load_schedules().values():
                if sched.is_due():
                    log.info("Starting scheduled report %s (%s)", sched.name, sched.id)
                    _update(sched.id, last_status="running", anchor_at=_now(), last_message="Queued")
                    start_schedule_job(sched.id)
        except Exception:
            log.exception("Scheduler tick failed")
        await asyncio.sleep(poll_s)
