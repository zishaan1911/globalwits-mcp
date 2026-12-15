"""Tests for the GlobalWits overhaul: unlimited defaults, contacts, email delivery, and Studio/Web APIs."""

from __future__ import annotations

from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest

from globalwits_mcp import contacts, inbox, mailer, server
from globalwits_mcp.reporting.templates import ReportTemplate
from globalwits_mcp.scraper.models import SearchQuery


def test_unlimited_and_monthly_cache_defaults() -> None:
    q = SearchQuery(hs_codes=["440791"])
    assert q.limit is None
    t = ReportTemplate(name="test", title="Test Report")
    assert t.limit is None
    assert t.reuse_saved_data is True
    assert t.recipients == []
    assert t.cc == []
    assert t.split_recipients == {}


def test_contacts_crud(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GLOBALWITS_STATE_DIR", str(tmp_path))
    assert contacts.list_contacts() == []
    g = contacts.upsert_contact({"name": "SEA Sales", "emails": "a@co.com, b@co.com", "notes": "Regional"})
    assert g.name == "SEA Sales"
    assert g.emails == ["a@co.com", "b@co.com"]
    assert len(contacts.list_contacts()) == 1

    updated = contacts.upsert_contact({"emails": ["c@co.com"]}, g.id)
    assert updated.emails == ["c@co.com"]
    assert contacts.delete_contact(g.id) is True
    assert contacts.list_contacts() == []


def test_send_report_result_with_cc_and_split(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f_id = tmp_path / "report_ID.xlsx"
    f_my = tmp_path / "report_MY.xlsx"
    f_id.write_bytes(b"PK\x03\x04id")
    f_my.write_bytes(b"PK\x03\x04my")

    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(mailer, "send_email", lambda **kw: sent.append(kw))

    result = {
        "summaries": [
            {"title": "Logs (ID)", "slice_label": "ID", "output_path": str(f_id), "total_shipments": 10},
            {"title": "Logs (MY)", "slice_label": "MY", "output_path": str(f_my), "total_shipments": 5},
        ]
    }
    emailed = mailer.send_report_result(
        title="Logs to SEA",
        result=result,
        recipients=["fallback@co.com"],
        cc=["boss@co.com"],
        split_recipients={"ID": ["id@co.com"]},
    )
    assert set(emailed) == {"id@co.com", "fallback@co.com"}
    assert len(sent) == 2
    assert all(call["cc"] == ["boss@co.com"] for call in sent)


def test_studio_app_tools_contacts_and_reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GLOBALWITS_PROJECT_ROOT", str(tmp_path))
    (tmp_path / "reports").mkdir()
    (tmp_path / "configs" / "reports").mkdir(parents=True)
    # Save template with recipients & CC
    res = server.globalwits_app_save_template(
        name="eu_sawn",
        title="EU Sawn",
        hs_codes=["4407"],
        recipients=["a@co.com"],
        cc=["boss@co.com"],
        split_recipients={"ID": ["id@co.com"]},
    )
    assert res["ok"] is True

    # Contacts tools
    c = server.globalwits_app_save_contact(name="Mgmt", emails="boss@co.com")
    assert c["ok"] is True
    cid = c["contact"]["id"]
    assert len(server.globalwits_app_list_contacts()["contacts"]) == 1
    assert server.globalwits_app_delete_contact(cid)["ok"] is True

    # Delete report tool
    rep = tmp_path / "reports" / "sample.xlsx"
    rep.write_bytes(b"PK\x03\x04")
    sidecar = rep.with_suffix(".inputs.json")
    sidecar.write_text("{}", encoding="utf-8")
    del_res = server.globalwits_app_delete_report(str(rep))
    assert del_res["ok"] is True
    assert not rep.exists() and not sidecar.exists()


def test_inbox_sender_allowlist() -> None:
    assert inbox.is_sender_allowed("Alice <alice@apptimber.com>", "@apptimber.com") is True
    assert inbox.is_sender_allowed("bob@evil.com", "@apptimber.com") is False
    assert inbox.is_sender_allowed("partner@ext.com", "@apptimber.com, partner@ext.com") is True
    # Empty allowlist only allows self (smtp_user)
    assert inbox.is_sender_allowed("bot@apptimber.com", "", smtp_user="bot@apptimber.com") is True
    assert inbox.is_sender_allowed("other@apptimber.com", "", smtp_user="bot@apptimber.com") is False


def test_inbox_parse_template_custom_and_help() -> None:
    templates = {"eu_sawn": ReportTemplate(name="eu_sawn", title="EU Sawn Timber to SEA", hs_codes=["4407"])}

    assert inbox.parse_report_email("Re: Report: EU Sawn Timber to SEA", "", templates) is None
    assert inbox.parse_report_email("Hello world", "", templates) is None
    assert inbox.parse_report_email("Report: help", "", templates).kind == "help"

    req = inbox.parse_report_email(
        "Report: EU Sawn Timber to SEA",
        "period: last 6 months\ndestination: Indonesia, Malaysia\ncc: boss@apptimber.com\n> quoted text",
        templates,
        country_group_names={"sea"},
    )
    assert req is not None and req.template_name == "eu_sawn"
    assert req.date_window == "last_6_months"
    assert req.destination_countries == ["INDONESIA", "MALAYSIA"]
    assert req.extra_cc == ["boss@apptimber.com"]

    custom = inbox.parse_report_email(
        "Report: MDF to Syria",
        "hs: 441112, 441113\norigin: Indonesia\ndestination: Syria\nperiod: 2026-01-01 to 2026-12-15\nsplit: destination",
        templates,
    )
    assert custom is not None and custom.template_name is None
    assert custom.title == "MDF to Syria"
    assert custom.hs_codes == ["441112", "441113"]
    assert custom.date_window == "custom" and custom.start_date == "2026-01-01" and custom.end_date == "2026-12-15"
    assert custom.split_by == "destination_country"


async def test_inbox_process_incoming_message_replies_all(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GLOBALWITS_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("GLOBALWITS_SMTP_USER", "bot@apptimber.com")
    monkeypatch.setenv("GLOBALWITS_SMTP_PASSWORD", "app-pass")
    monkeypatch.setenv("GLOBALWITS_INBOX_ALLOWED_SENDERS", "@apptimber.com")
    monkeypatch.setenv("GLOBALWITS_INBOX_SUBJECT_PREFIX", "")
    (tmp_path / "configs" / "reports").mkdir(parents=True)
    (tmp_path / "configs" / "reports" / "eu_sawn.yaml").write_text(
        "name: eu_sawn\ntitle: EU Sawn\nhs_codes: ['4407']\n", encoding="utf-8"
    )
    xlsx = tmp_path / "eu_sawn.xlsx"
    xlsx.write_bytes(b"PK\x03\x04")

    async def fake_run(**kw: Any) -> dict[str, Any]:
        return {"ok": True, "summary": {"title": "EU Sawn", "output_path": str(xlsx), "total_shipments": 42}}

    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(server, "_run_generate_report_impl", fake_run)
    monkeypatch.setattr(mailer, "send_email", lambda **kw: sent.append(kw))

    # Unauthorized sender is ignored
    bad = EmailMessage()
    bad["From"] = "stranger@other.com"
    bad["Subject"] = "Report: EU Sawn"
    bad.set_content("")
    assert await inbox.process_incoming_message(bad) is False
    assert sent == []

    # Authorized sender triggers report and receives reply-all with CC + attachment (fallback parser)
    monkeypatch.setattr(inbox, "llm_provider", lambda: None)
    good = EmailMessage()
    good["From"] = "Alice <alice@apptimber.com>"
    good["Cc"] = "boss@apptimber.com, bot@apptimber.com"
    good["Subject"] = "Report: EU Sawn"
    good["Message-ID"] = "<req-123@apptimber.com>"
    good.set_content("period: last 30 days\ncc: sales@apptimber.com\n")
    assert await inbox.process_incoming_message(good) is True
    assert len(sent) == 2
    assert "being prepared" in sent[0]["text"]
    assert sent[1]["to"] == ["alice@apptimber.com"]
    assert sent[1]["cc"] == ["boss@apptimber.com", "sales@apptimber.com"]
    assert sent[1]["in_reply_to"] == "<req-123@apptimber.com>"
    assert sent[1]["attachments"] == [xlsx]


async def test_inbox_ai_natural_language_and_clarification_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GLOBALWITS_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("GLOBALWITS_SMTP_USER", "bot@apptimber.com")
    monkeypatch.setenv("GLOBALWITS_SMTP_PASSWORD", "app-pass")
    monkeypatch.setenv("GLOBALWITS_INBOX_ALLOWED_SENDERS", "@apptimber.com")
    monkeypatch.setenv("GLOBALWITS_INBOX_SUBJECT_PREFIX", "")
    (tmp_path / "configs" / "reports").mkdir(parents=True)
    xlsx = tmp_path / "mdf_syria.xlsx"
    xlsx.write_bytes(b"PK\x03\x04")

    monkeypatch.setattr(inbox, "llm_provider", lambda: "agy")

    calls: list[dict[str, Any]] = []

    async def fake_llm(system: str, user: str, timeout_s: float = 45.0) -> dict[str, Any]:
        import json

        payload = json.loads(user)
        calls.append(payload)
        body = payload["latest_email"]["body"].lower()
        if "schedule" in body:
            last = payload["thread_history"][-1]["last_report"]
            return {
                "action": "manage",
                "save_template": True,
                "schedule": {"frequency": "monthly", "day_of_month": 1, "time_hhmm": "07:00"},
                **last,
            }
        if not payload["thread_history"]:
            return {"action": "clarify", "question": "Which destination country do you want for Indonesian MDF?"}
        return {
            "action": "run",
            "title": "Indonesian MDF to Syria",
            "hs_codes": ["441112", "441113", "441114"],
            "origin_countries": ["INDONESIA"],
            "destination_countries": ["SYRIA"],
            "date_window": "last_6_months",
        }

    run_kwargs: list[dict[str, Any]] = []

    async def fake_run(**kw: Any) -> dict[str, Any]:
        run_kwargs.append(kw)
        return {"ok": True, "summary": {"title": "Indonesian MDF to Syria", "output_path": str(xlsx), "total_shipments": 12}}

    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(inbox, "llm_json", fake_llm)
    monkeypatch.setattr(server, "_run_generate_report_impl", fake_run)
    monkeypatch.setattr(mailer, "send_email", lambda **kw: sent.append(kw))

    # Turn 1: vague plain-English email with NO special subject prefix or format
    m1 = EmailMessage()
    m1["From"] = "zishaan@apptimber.com"
    m1["Subject"] = "Need MDF numbers"
    m1["Message-ID"] = "<t1@apptimber.com>"
    m1.set_content("Hey can you pull Indonesian MDF exports for the last 6 months?")
    assert await inbox.process_incoming_message(m1) is True
    assert len(sent) == 1
    assert "Which destination country" in sent[0]["text"]
    assert sent[0]["in_reply_to"] == "<t1@apptimber.com>"

    # Turn 2: user replies in plain English to the clarification email
    m2 = EmailMessage()
    m2["From"] = "zishaan@apptimber.com"
    m2["Subject"] = "Re: Need MDF numbers"
    m2["Message-ID"] = "<t2@apptimber.com>"
    m2["In-Reply-To"] = "<bot-reply@apptimber.com>"
    m2["References"] = "<t1@apptimber.com> <bot-reply@apptimber.com>"
    m2.set_content("Syria please\n\nOn Tue, bot wrote:\n> Which destination country...")
    assert await inbox.process_incoming_message(m2) is True
    assert len(calls) == 2 and len(calls[1]["thread_history"]) == 2
    assert run_kwargs[0]["origin_countries"] == ["INDONESIA"]
    assert run_kwargs[0]["destination_countries"] == ["SYRIA"]
    assert len(sent) == 3 and "being prepared" in sent[1]["text"] and sent[2]["attachments"] == [xlsx]

    # Turn 3: user replies "save this template, and schedule monthly."
    m3 = EmailMessage()
    m3["From"] = "zishaan@apptimber.com"
    m3["Subject"] = "Re: Need MDF numbers"
    m3["Message-ID"] = "<t3@apptimber.com>"
    m3["In-Reply-To"] = "<bot-report@apptimber.com>"
    m3["References"] = "<t1@apptimber.com> <bot-report@apptimber.com>"
    m3.set_content("save this template, and schedule monthly.")
    assert await inbox.process_incoming_message(m3) is True
    assert len(sent) == 4
    assert "Saved template:" in sent[3]["text"] and "Scheduled:" in sent[3]["text"]
    assert (tmp_path / "configs" / "reports" / "indonesian_mdf_to_syria.yaml").exists()
    from globalwits_mcp import schedules as sched_mod

    saved_scheds = list(sched_mod.load_schedules().values())
    assert len(saved_scheds) == 1 and saved_scheds[0].frequency == "monthly" and saved_scheds[0].template_name == "indonesian_mdf_to_syria"
