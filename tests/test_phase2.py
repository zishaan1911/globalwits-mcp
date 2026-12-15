"""Tests for Phase 2 AI & Analytics features:
- #2 Engineered Panel Classification (MDF / Plywood / OSB / Particleboard)
- #3 Company 360° Dossier workbook
- #4 Full Email Schedule & Address Book management
- #5 YoY Comparison sheet
- #6 Proactive GTIS6.0 Session Watchdog
- AI Trade Decision Advisor (`Globalwits: Ask ...`) with custom Excel workbook
"""

from __future__ import annotations

from datetime import date
from email.message import EmailMessage
import json
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
import pytest

from globalwits_mcp import contacts, inbox, mailer, schedules
from globalwits_mcp.reporting import advisor
from globalwits_mcp.reporting.company_dossier import build_company_dossier
from globalwits_mcp.reporting.excel_builder import build_excel_report
from globalwits_mcp.reporting.species_classifier import fallback_classify_species
from globalwits_mcp.scraper.models import ShipmentRecord


def _sample_records() -> list[ShipmentRecord]:
    return [
        ShipmentRecord(
            shipment_date=date(2025, 4, 15),
            hs_code="44111400",
            product_desc="MEDIUM DENSITY FIBERBOARD (MDF) 18MM",
            species="MDF (>9mm)",
            importer="AL-SHAMEL TRADING",
            exporter="PT. SUMATERA PRIMA FIBREBOARD",
            origin_country="INDONESIA",
            destination_country="SYRIA",
            quantity=500.0,
            quantity_unit="MTQ",
            value_usd=95_000.0,
        ),
        ShipmentRecord(
            shipment_date=date(2026, 4, 20),
            hs_code="44111400",
            product_desc="MEDIUM DENSITY FIBERBOARD (MDF) 18MM",
            species="MDF (>9mm)",
            importer="AL-SHAMEL TRADING",
            exporter="PT. SUMATERA PRIMA FIBREBOARD",
            origin_country="INDONESIA",
            destination_country="SYRIA",
            quantity=700.0,
            quantity_unit="MTQ",
            value_usd=140_000.0,
        ),
        ShipmentRecord(
            shipment_date=date(2026, 5, 10),
            hs_code="44111200",
            product_desc="MEDIUM DENSITY FIBERBOARD (MDF) 3MM",
            species="MDF (≤5mm)",
            importer="DAMASCUS WOOD CO",
            exporter="PT. SUMATERA PRIMA FIBREBOARD",
            origin_country="INDONESIA",
            destination_country="SYRIA",
            quantity=300.0,
            quantity_unit="MTQ",
            value_usd=66_000.0,
        ),
    ]


def test_engineered_panel_classification() -> None:
    assert fallback_classify_species("44111200", "MEDIUM DENSITY FIBERBOARD (MDF)") == "MDF (≤5mm)"
    assert fallback_classify_species("44111300", "MEDIUM DENSITY FIBERBOARD (MDF)") == "MDF (5–9mm)"
    assert fallback_classify_species("44111400", "MEDIUM DENSITY FIBERBOARD (MDF)") == "MDF (>9mm)"
    assert fallback_classify_species("44101100", "PLAIN PARTICLEBOARD") == "Particleboard"
    assert fallback_classify_species("44101200", "ORIENTED STRAND BOARD") == "OSB"
    assert fallback_classify_species("44123100", "COMMERCIAL PLYWOOD") == "Tropical Plywood"
    # Solid wood species still win when explicitly named
    assert fallback_classify_species("44123300", "BIRCH PLYWOOD 18MM") == "Birch"


async def test_company_360_dossier_workbook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("globalwits_mcp.reporting.company_dossier.llm_provider", lambda: None)
    out = tmp_path / "dossier.xlsx"
    summary = await build_company_dossier(
        company_name="SUMATERA PRIMA FIBREBOARD",
        role="supplier",
        records=_sample_records(),
        output_path=out,
        date_range="2025-04-01 to 2026-05-31",
    )
    assert out.exists()
    assert summary["total_shipments"] == 3
    wb = load_workbook(out)
    assert wb.sheetnames == ["Executive Dossier", "Partner Roster", "Specs & Pricing", "Monthly Trend", "Shipments"]


def test_yoy_comparison_sheet_generated(tmp_path: Path) -> None:
    out = tmp_path / "yoy_report.xlsx"
    summary = build_excel_report(
        records=_sample_records(),
        output_path=out,
        title="Indonesia MDF to Syria",
        output_views=["summary", "yoy", "shipments"],
    )
    assert out.exists()
    assert "YoY Comparison" in summary.sheets


async def test_email_manage_schedules_and_contacts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GLOBALWITS_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("GLOBALWITS_SMTP_USER", "bot@apptimber.com")
    monkeypatch.setenv("GLOBALWITS_SMTP_PASSWORD", "pass")
    monkeypatch.setenv("GLOBALWITS_INBOX_ALLOWED_SENDERS", "@apptimber.com")
    monkeypatch.setenv("GLOBALWITS_INBOX_SUBJECT_PREFIX", "")
    (tmp_path / "configs" / "reports").mkdir(parents=True)

    s = schedules.upsert_schedule({"name": "Syria MDF", "template_name": "mdf", "recipients": ["a@apptimber.com"]})
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(mailer, "send_email", lambda **kw: sent.append(kw))
    monkeypatch.setattr(inbox, "llm_provider", lambda: "agy")

    # 1) Pause schedule via email
    async def fake_pause(system: str, user: str, timeout_s: float = 45.0) -> dict[str, Any]:
        return {"action": "manage", "manage_op": "pause_schedule", "target_id": s.id}

    monkeypatch.setattr(inbox, "llm_json", fake_pause)
    m1 = EmailMessage()
    m1["From"] = "zishaan@apptimber.com"
    m1["Subject"] = "Globalwits: Pause Syria MDF"
    m1["Message-ID"] = "<m1@apptimber.com>"
    m1.set_content("Pause the Syria MDF schedule")
    assert await inbox.process_incoming_message(m1) is True
    assert schedules.load_schedules()[s.id].enabled is False
    assert "Paused schedule" in sent[0]["text"]

    # 2) Add contact to Address Book via email
    async def fake_contact(system: str, user: str, timeout_s: float = 45.0) -> dict[str, Any]:
        return {
            "action": "manage",
            "manage_op": "save_contact",
            "contact": {"name": "SEA Sales", "emails": ["john@apptimber.com"], "append": True},
        }

    monkeypatch.setattr(inbox, "llm_json", fake_contact)
    m2 = EmailMessage()
    m2["From"] = "zishaan@apptimber.com"
    m2["Subject"] = "Globalwits: Add John to SEA Sales"
    m2["Message-ID"] = "<m2@apptimber.com>"
    m2.set_content("Add john@apptimber.com to SEA Sales")
    assert await inbox.process_incoming_message(m2) is True
    assert any(c["name"] == "SEA Sales" and "john@apptimber.com" in c["emails"] for c in contacts.list_contacts())


async def test_session_watchdog_alerts_and_debounces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GLOBALWITS_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("GLOBALWITS_SMTP_USER", "bot@apptimber.com")
    monkeypatch.setenv("GLOBALWITS_SMTP_PASSWORD", "pass")

    class FakeStatus:
        authenticated = False
        message = "Session expired"

    sent: list[dict[str, Any]] = []
    async def fake_check(cfg):
        return FakeStatus()

    monkeypatch.setattr("globalwits_mcp.scraper.auth.check_session", fake_check)
    monkeypatch.setattr(mailer, "send_email", lambda **kw: sent.append(kw))

    assert await inbox.check_session_watchdog_once() is True
    assert len(sent) == 1 and "session expired" in sent[0]["subject"].lower()
    # Second check within 24h is debounced
    assert await inbox.check_session_watchdog_once() is False
    assert len(sent) == 1


async def test_advisor_chatbot_globalwits_ask_with_custom_workbook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GLOBALWITS_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("GLOBALWITS_SMTP_USER", "bot@apptimber.com")
    monkeypatch.setenv("GLOBALWITS_SMTP_PASSWORD", "pass")
    monkeypatch.setenv("GLOBALWITS_INBOX_ALLOWED_SENDERS", "@apptimber.com")
    monkeypatch.setenv("GLOBALWITS_INBOX_SUBJECT_PREFIX", "")
    (tmp_path / "configs" / "reports").mkdir(parents=True)

    monkeypatch.setattr(advisor, "llm_provider", lambda: "agy")
    step = {"n": 0}

    async def fake_llm(system: str, user: str, timeout_s: float = 60.0) -> dict[str, Any]:
        step["n"] += 1
        if step["n"] == 1:
            return {
                "mode": "query_and_advise",
                "title": "Syria MDF Pricing Strategy",
                "queries": [
                    {
                        "label": "Indonesia MDF to Syria",
                        "hs_codes": ["441114"],
                        "origin_countries": ["INDONESIA"],
                        "destination_countries": ["SYRIA"],
                        "date_window": "last_12_months",
                    }
                ],
            }
        return {
            "headline": "Hold pricing near $200/m³ on 18mm MDF into Syria; demand is growing YoY.",
            "direct_answer": "Volume rose from 500 m³ to 700 m³ (+40%) while average price rose from $190 to $200/m³.",
            "key_findings": ["18mm MDF averaged $200/m³ in 2026 vs $190/m³ in 2025."],
            "risks_and_tradeoffs": ["High customer concentration with AL-SHAMEL TRADING."],
            "recommended_actions": ["Lock Q3 volume with AL-SHAMEL at $198-$202/m³."],
            "custom_tables": [
                {
                    "sheet_name": "Price Benchmark",
                    "title": "Syria MDF Price Benchmark",
                    "headers": ["Spec", "Avg $/m³", "Volume (m³)"],
                    "rows": [["MDF (>9mm)", 195.8, 1200]],
                }
            ],
        }

    async def fake_fetch(store, q, fetch):
        return _sample_records(), {}

    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(advisor, "llm_json", fake_llm)
    monkeypatch.setattr(advisor, "fetch_with_store", fake_fetch)
    monkeypatch.setattr(mailer, "send_email", lambda **kw: sent.append(kw))

    msg = EmailMessage()
    msg["From"] = "zishaan@apptimber.com"
    msg["Subject"] = "Globalwits: Ask should we raise MDF prices to Syria?"
    msg["Message-ID"] = "<ask-1@apptimber.com>"
    msg.set_content("Looking at last 12 months of Indonesian MDF to Syria, should we raise prices?")

    assert await inbox.process_incoming_message(msg) is True
    assert len(sent) == 2
    assert "Analyzing your question" in sent[0]["text"]
    assert "Hold pricing near $200/m³" in sent[1]["text"]
    assert len(sent[1]["attachments"]) == 1
    wb = load_workbook(sent[1]["attachments"][0])
    assert "Decision Memo" in wb.sheetnames and "Price Benchmark" in wb.sheetnames and "Underlying Data" in wb.sheetnames
