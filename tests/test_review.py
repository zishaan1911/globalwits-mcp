"""Client emails with a workbook are checked by the AI against that workbook before they are sent."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from globalwits_mcp import mailer
from globalwits_mcp.reporting import llm, review


@pytest.fixture
def workbook(tmp_path: Path) -> Path:
    path = tmp_path / "gabon.xlsx"
    pd.DataFrame({"Date": ["2026-01-01", "2026-02-01"], "Purchaser": ["Unknown", "Unknown"],
                  "Supplier": ["Unknown", "Unknown"], "Value (USD)": [100.0, 200.0],
                  "Data Source": ["European Union(Stats)", "European Union(Stats)"]}).to_excel(path, index=False)
    return path


def test_facts_show_that_no_company_is_named(workbook: Path) -> None:
    sheet = review.workbook_facts(workbook)["sheets"][0]
    assert sheet["companies"]["Purchaser"] == {"rows": 2, "distinct_named": 0}
    assert sheet["data_sources"] == {"European Union(Stats)": 2}


@pytest.fixture
def sent(monkeypatch) -> list[dict]:
    """Capture what would be sent instead of talking to Gmail."""
    out: list[dict] = []

    class SMTP:
        def __init__(self, *a, **k): ...
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self, **k): ...
        def login(self, *a): ...
        def send_message(self, msg): out.append(msg)

    monkeypatch.setattr(mailer.smtplib, "SMTP", SMTP)
    monkeypatch.setenv("GLOBALWITS_SMTP_USER", "bot@example.com")
    monkeypatch.setenv("GLOBALWITS_SMTP_PASSWORD", "x")
    monkeypatch.setenv("GLOBALWITS_REVIEW_EMAILS", "true")
    return out


def _body(msg) -> str:
    return msg.get_body(("plain",)).get_content()


def test_corrected_text_is_sent_to_the_client(monkeypatch, sent, workbook: Path) -> None:
    async def reviewer(system, user, **_):
        assert "European Union(Stats)" in user and "1 customer" in user
        return {"verdict": "revise", "issues": ["NONE counted as a customer"],
                "revised_text": "$300 of trade. Company names are not available in this data."}

    monkeypatch.setattr(llm, "llm_json", reviewer)
    mailer.send_email(to=["client@example.com"], subject="Gabon", text="2 shipments, $300, 1 customer",
                      html_body="<p>2 shipments</p>", attachments=[workbook])
    assert _body(sent[0]).strip() == "$300 of trade. Company names are not available in this data."
    assert "not available" in sent[0].get_body(("html",)).get_content()
    assert sent[0]["To"] == "client@example.com"


def test_accurate_email_goes_out_unchanged(monkeypatch, sent, workbook: Path) -> None:
    async def reviewer(system, user, **_):
        return {"verdict": "send", "issues": [], "revised_text": None}

    monkeypatch.setattr(llm, "llm_json", reviewer)
    mailer.send_email(to=["client@example.com"], subject="Gabon", text="$300 of trade.", attachments=[workbook])
    assert _body(sent[0]).strip() == "$300 of trade."


def test_email_is_still_sent_when_the_ai_is_down(monkeypatch, sent, workbook: Path) -> None:
    async def down(system, user, **_):
        raise RuntimeError("agy not found")

    monkeypatch.setattr(llm, "llm_json", down)
    mailer.send_email(to=["client@example.com"], subject="Gabon", text="$300 of trade.", attachments=[workbook])
    assert _body(sent[0]).strip() == "$300 of trade."


def test_short_notes_without_a_workbook_are_not_reviewed(monkeypatch, sent) -> None:
    async def never(*_a, **_k):
        raise AssertionError("no review expected")

    monkeypatch.setattr(llm, "llm_json", never)
    mailer.send_email(to=["client@example.com"], subject="Re: Ask", text="Analyzing your question...")
    assert len(sent) == 1
