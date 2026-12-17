"""Tests for scheduled email reports, the mailer, and the password-protected web app."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

PASSWORD = "correct horse battery staple 42"


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    """An empty project root with one template, and email settings that never reach a real server."""
    monkeypatch.setenv("GLOBALWITS_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("GLOBALWITS_SMTP_USER", "sender@example.com")
    monkeypatch.setenv("GLOBALWITS_SMTP_PASSWORD", "app-password")
    monkeypatch.delenv("GLOBALWITS_PUBLIC_URL", raising=False)
    reports = tmp_path / "configs" / "reports"
    reports.mkdir(parents=True)
    (reports / "sawn.yaml").write_text("name: sawn\ntitle: Sawn timber\nhs_codes: ['4407']\n", encoding="utf-8")
    return tmp_path


def _sched(**kw):
    from globalwits_mcp.schedules import Schedule

    base = {"name": "S", "template_name": "sawn", "recipients": ["a@example.com"]}
    return Schedule.model_validate({**base, **kw})


# --- timing ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "after", "expected"),
    [
        ({"frequency": "daily", "time": "07:00"}, datetime(2026, 12, 10, 8, 0), datetime(2026, 12, 11, 7, 0)),
        ({"frequency": "daily", "time": "07:00"}, datetime(2026, 12, 10, 6, 0), datetime(2026, 12, 10, 7, 0)),
        ({"frequency": "weekly", "weekday": 0, "time": "09:30"}, datetime(2026, 12, 10, 0, 0), datetime(2026, 12, 14, 9, 30)),
        ({"frequency": "monthly", "day": 1}, datetime(2026, 12, 10), datetime(2027, 1, 1, 7, 0)),
        ({"frequency": "monthly", "day": 15}, datetime(2026, 12, 10), datetime(2026, 12, 15, 7, 0)),
        ({"frequency": "quarterly", "day": 2}, datetime(2026, 12, 10), datetime(2027, 1, 2, 7, 0)),
        ({"frequency": "quarterly", "day": 2}, datetime(2026, 4, 2, 7, 0), datetime(2026, 7, 2, 7, 0)),
        ({"frequency": "yearly", "day": 5, "month": 3}, datetime(2026, 12, 10), datetime(2027, 3, 5, 7, 0)),
    ],
)
def test_next_run_for_each_frequency(fields, after, expected) -> None:
    assert _sched(**fields).next_run_after(after) == expected


def test_due_once_after_a_missed_slot_and_default_windows() -> None:
    s = _sched(frequency="monthly", day=1, anchor_at=datetime(2026, 10, 20))
    assert s.is_due(datetime(2026, 12, 10))  # Nov 1 and Dec 1 were missed: due (once)
    assert not s.model_copy(update={"anchor_at": datetime(2026, 12, 10)}).is_due(datetime(2026, 12, 10, 12))
    assert not s.model_copy(update={"enabled": False}).is_due(datetime(2026, 12, 10))
    assert s.effective_window == "previous_month"
    assert _sched(frequency="quarterly").effective_window == "previous_quarter"
    assert _sched(date_window="template").effective_window is None


def test_schedule_validation() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        _sched(time="25:00")
    with pytest.raises(ValidationError):
        _sched(recipients=["not-an-email"])
    with pytest.raises(ValidationError):
        _sched(day=31)
    assert _sched(recipients=["A@x.com", "a@x.com", "b@y.org"]).recipients == ["A@x.com", "b@y.org"]


def test_schedule_store_create_update_delete(project: Path) -> None:
    from globalwits_mcp import schedules

    s = schedules.upsert_schedule(
        {"name": "Monthly", "template_name": "sawn", "recipients": ["a@example.com"], "last_status": "hacked"}
    )
    assert s.last_status is None  # run history can't be set from outside
    s2 = schedules.upsert_schedule({"frequency": "quarterly", "day": 3}, s.id)
    assert (s2.id, s2.name, s2.frequency, s2.day) == (s.id, "Monthly", "quarterly", 3)
    assert schedules.load_schedules()[s.id].frequency == "quarterly"
    assert schedules.delete_schedule(s.id) and not schedules.load_schedules()


# --- running and emailing -------------------------------------------------------------------


async def test_run_schedule_builds_and_emails(project: Path, monkeypatch) -> None:
    from globalwits_mcp import mailer, schedules, server

    xlsx = project / "reports" / "r.xlsx"
    xlsx.parent.mkdir(parents=True, exist_ok=True)
    xlsx.write_bytes(b"PK fake workbook")
    calls: dict = {}

    async def fake_impl(**kw):
        calls["impl"] = kw
        return {
            "ok": True,
            "summary": {
                "output_path": str(xlsx),
                "title": "Sawn timber",
                "date_range": "2026-11-01 to 2026-11-30",
                "total_shipments": 12,
                "total_value_usd": 34567.8,
                "unique_buyers": 3,
                "unique_suppliers": 4,
                "insights": ["Buyer X doubled volume"],
            },
        }

    monkeypatch.setattr(server, "_run_generate_report_impl", fake_impl)
    monkeypatch.setattr(mailer, "send_email", lambda **kw: calls.setdefault("mail", kw))
    s = schedules.upsert_schedule({"name": "Monthly sawn", "template_name": "sawn", "recipients": ["boss@example.com"]})

    result = await schedules.run_schedule(s.id, lambda m: None)

    assert result["ok"] and result["emailed_to"] == ["boss@example.com"]
    assert calls["impl"]["template_name"] == "sawn" and calls["impl"]["date_window"] == "previous_month"
    mail = calls["mail"]
    assert mail["to"] == ["boss@example.com"] and mail["attachments"] == [xlsx]
    assert "Sawn timber" in mail["subject"] and "12 shipments" in mail["text"] and "Buyer X" in mail["html_body"]
    stored = schedules.load_schedules()[s.id]
    assert stored.last_status == "ok" and stored.last_reports == [str(xlsx)]


async def test_failed_run_notifies_the_sender_not_recipients(project: Path, monkeypatch) -> None:
    from globalwits_mcp import mailer, schedules, server

    async def fake_impl(**kw):
        return {"ok": False, "error_code": "SESSION_EXPIRED", "message": "Session expired.", "action_required": "Sign in."}

    sent: list = []
    monkeypatch.setattr(server, "_run_generate_report_impl", fake_impl)
    monkeypatch.setattr(mailer, "send_email", lambda **kw: sent.append(kw))
    s = schedules.upsert_schedule({"name": "Weekly", "template_name": "sawn", "recipients": ["boss@example.com"]})

    result = await schedules.run_schedule(s.id, lambda m: None)

    assert result["ok"] is False
    assert [m["to"] for m in sent] == [["sender@example.com"]]
    stored = schedules.load_schedules()[s.id]
    assert stored.last_status == "failed" and "Sign in." in (stored.last_message or "")


def test_large_workbooks_are_linked_not_attached(project: Path, monkeypatch) -> None:
    from globalwits_mcp import mailer

    monkeypatch.setenv("GLOBALWITS_MAX_ATTACHMENT_MB", "0.001")
    big = project / "big.xlsx"
    big.write_bytes(b"x" * 5000)
    result = {"ok": True, "summary": {"output_path": str(big), "title": "Big", "total_shipments": 1}}
    _subject, text, _html, attachments = mailer.compose_report_email(schedule_name="Big", result=result)
    assert attachments == []
    assert "Too large to attach: big.xlsx" in text


async def test_scheduler_loop_starts_due_schedules_once(project: Path, monkeypatch) -> None:
    import asyncio

    from globalwits_mcp import schedules

    started: list[str] = []
    monkeypatch.setattr(schedules, "start_schedule_job", lambda sid: started.append(sid))
    due = schedules.upsert_schedule({"name": "Due", "template_name": "sawn", "recipients": ["a@example.com"]})
    later = schedules.upsert_schedule({"name": "Later", "template_name": "sawn", "recipients": ["a@example.com"]})
    schedules._update(due.id, anchor_at=datetime(2026, 1, 1))  # its Feb 1 slot has passed

    task = asyncio.create_task(schedules.scheduler_loop(poll_s=0.05))
    await asyncio.sleep(0.3)  # several ticks
    task.cancel()

    assert started == [due.id]
    assert schedules.load_schedules()[due.id].last_status == "running"
    assert schedules.load_schedules()[later.id].last_status is None


async def test_portal_lock_makes_runs_take_turns(project: Path) -> None:
    import asyncio

    from globalwits_mcp import jobs

    events: list[str] = []

    async def run(tag: str) -> None:
        async with jobs.portal_file_lock(lambda m: events.append("wait"), poll_s=0.02):
            events.append(f"{tag} in")
            await asyncio.sleep(0.1)
            events.append(f"{tag} out")

    await asyncio.gather(run("a"), run("b"))
    assert events == ["a in", "wait", "a out", "b in", "b out"]


async def test_email_request_goes_before_a_long_run(project: Path) -> None:
    import asyncio

    from globalwits_mcp import jobs

    events: list[str] = []

    async def long_run() -> None:
        async with jobs.portal_file_lock(events.append, poll_s=0.02):
            for page in range(10):
                await jobs.give_way()
                events.append(f"page {page}")
                await asyncio.sleep(0.03)

    async def email() -> None:
        await asyncio.sleep(0.08)
        with jobs.urgent():
            async with jobs.portal_file_lock(poll_s=0.02):
                async with jobs.portal_file_lock(poll_s=0.02):  # already held: no deadlock
                    events.append("email in")
                    await asyncio.sleep(0.1)
                    events.append("email out")

    await asyncio.wait_for(asyncio.gather(long_run(), email()), 10)
    at = events.index("email in")
    assert events[at + 1] == "email out"
    assert events[at - 1].startswith("Paused") and events[at + 2].startswith("Email request done")
    assert [e for e in events if e.startswith("page")] == [f"page {n}" for n in range(10)]
    assert not list((project / ".state").glob("portal.urgent-*"))


async def test_each_country_file_goes_to_its_own_people_with_cc(project: Path, monkeypatch) -> None:
    from globalwits_mcp import mailer, schedules, server

    files = {}
    for label in ("ID", "MY", "TH"):
        files[label] = project / "reports" / f"r_{label}.xlsx"
        files[label].parent.mkdir(parents=True, exist_ok=True)
        files[label].write_bytes(b"PK fake workbook")

    async def fake_impl(**kw):
        return {
            "ok": True,
            "mode": "separate_files",
            "summaries": [
                {"output_path": str(f), "title": f"Logs ({k})", "slice_label": k, "total_shipments": 1}
                for k, f in files.items()
            ],
        }

    sent: list[dict] = []
    monkeypatch.setattr(server, "_run_generate_report_impl", fake_impl)
    monkeypatch.setattr(mailer, "send_email", lambda **kw: sent.append(kw))
    s = schedules.upsert_schedule({
        "name": "Logs to SEA",
        "template_name": "sawn",
        "split_recipients": {"id": ["salesid@example.com"], "MY": ["salesmy@example.com"]},
        "cc": ["boss@example.com"],
    })
    assert s.recipients == [] and s.split_recipients["ID"] == ["salesid@example.com"]

    result = await schedules.run_schedule(s.id, lambda m: None)

    by_to = {tuple(m["to"]): m for m in sent}
    assert set(by_to) == {("salesid@example.com",), ("salesmy@example.com",)}
    assert by_to[("salesid@example.com",)]["attachments"] == [files["ID"]]
    assert all(m["cc"] == ["boss@example.com"] for m in sent)
    assert result["ok"] and result["no_recipient"] == ["TH"]
    assert "no recipient for TH" in schedules.load_schedules()[s.id].last_message


def test_schedule_needs_someone_to_send_to() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        _sched(recipients=[])
    assert _sched(recipients=[], split_recipients={"VN": ["v@example.com"]}).recipients_for("vn") == ["v@example.com"]
    assert _sched(split_recipients={"VN": ["v@example.com"]}).recipients_for("ID") == ["a@example.com"]


def test_cc_header_skips_addresses_already_in_to(monkeypatch) -> None:
    from globalwits_mcp import mailer
    from globalwits_mcp.config import GlobalWitsSettings

    seen = {}

    class FakeSMTP:
        def __init__(self, *a, **kw): ...
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def login(self, *a): ...
        def send_message(self, msg): seen["msg"] = msg

    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", FakeSMTP)
    cfg = GlobalWitsSettings(smtp_user="s@example.com", smtp_password="x", smtp_port=465)
    mailer.send_email(to=["a@example.com"], cc=["A@example.com", "c@example.com"], subject="s", text="t", settings=cfg)
    assert seen["msg"]["Cc"] == "c@example.com"
