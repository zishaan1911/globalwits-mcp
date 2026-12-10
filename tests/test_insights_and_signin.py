"""Tests for derived insights, the AI brief, template trash/restore, and automatic sign-in logic."""

from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

from openpyxl import load_workbook
import pytest
import yaml

from globalwits_mcp.config import GlobalWitsSettings
from globalwits_mcp.reporting.excel_builder import _records_to_df, build_excel_report
from globalwits_mcp.reporting.insights import compute_insights, generate_insights
from globalwits_mcp.scraper.models import AuthStatus, ShipmentRecord


def _records() -> list[ShipmentRecord]:
    start = date(2026, 6, 1)
    recs: list[ShipmentRecord] = []
    # Early half: Old Buyer only; recent half: Big Buyer grows, New Buyer appears
    for i in range(6):
        recs.append(ShipmentRecord(shipment_date=start + timedelta(days=i * 5), hs_code="440791", species="Oak",
                                   importer="OLD BUYER", exporter="HOLZ GMBH", origin_country="GERMANY",
                                   destination_country="INDONESIA", value_usd=10_000, weight_kg=5_000))
    for i in range(8):
        recs.append(ShipmentRecord(shipment_date=start + timedelta(days=100 + i * 5), hs_code="440791", species="Oak",
                                   importer="BIG BUYER", exporter="HOLZ GMBH", origin_country="GERMANY",
                                   destination_country="INDONESIA", value_usd=40_000, weight_kg=20_000))
    recs.append(ShipmentRecord(shipment_date=start + timedelta(days=150), hs_code="440792", species="Beech",
                               importer="NEW BUYER", exporter="BUCHE AG", origin_country="AUSTRIA",
                               destination_country="VIETNAM", value_usd=25_000, weight_kg=1_000))  # pricey outlier
    for i in range(3):
        recs.append(ShipmentRecord(shipment_date=start + timedelta(days=120 + i), hs_code="440792", species="Beech",
                                   importer="NEW BUYER", exporter="BUCHE AG", origin_country="AUSTRIA",
                                   destination_country="VIETNAM", value_usd=5_000, weight_kg=5_000))
    return recs


def test_compute_insights_finds_momentum_new_lapsed_and_dependence() -> None:
    ins = compute_insights(_records_to_df(_records()), row_limit=18)
    cats = {f.category for f in ins.findings}
    assert {"Coverage", "Concentration", "Momentum", "Purchasers", "Suppliers", "Pricing", "Lanes"} <= cats
    text = " ".join(f.headline for f in ins.findings)
    assert "hit the 18-row limit" in text
    assert "rose" in text  # value grew in the recent half
    assert ins.metrics["new_purchasers"] >= 1 and ins.metrics["lapsed_purchasers"] == 1
    assert any(r["Purchaser"] == "OLD BUYER" for r in ins.tables["lapsed_purchasers"])
    assert any(r["Purchaser"] == "BIG BUYER" for r in ins.tables["supplier_dependence"])
    assert ins.tables["price_outliers"] and ins.tables["price_outliers"][0]["Species"] == "Beech"
    assert ins.headlines(3)


def test_compute_insights_handles_empty_and_undated_data() -> None:
    import pandas as pd

    assert compute_insights(_records_to_df([])).findings[0].tone == "warning"
    undated = [ShipmentRecord(importer="A", exporter="B", value_usd=100.0) for _ in range(3)]
    ins = compute_insights(_records_to_df(undated))
    assert "period" not in ins.metrics  # no momentum without dates
    assert isinstance(ins.findings, list) and isinstance(pd.DataFrame(), pd.DataFrame)


@pytest.mark.asyncio
async def test_ai_brief_uses_llm_when_configured_and_falls_back_otherwise() -> None:
    df = _records_to_df(_records())
    with patch("globalwits_mcp.reporting.insights.llm_provider", return_value=None):
        ins = await generate_insights(df)
        # No model available: left for the client's agent, with the facts it needs attached
        assert ins.brief is None and ins.brief_status == "pending_agent"
        assert ins.brief_facts and ins.brief_facts["findings"]

    fake = {"summary": ["Big Buyer drove growth."], "opportunities": ["Pitch New Buyer."], "risks": ["Old Buyer lapsed."], "actions": ["Call New Buyer."]}
    with patch("globalwits_mcp.reporting.insights.llm_provider", return_value="gemini"), patch(
        "globalwits_mcp.reporting.insights.llm_model", return_value="gemini-2.5-flash"
    ), patch("globalwits_mcp.reporting.insights.llm_json", new=AsyncMock(return_value=fake)) as mocked:
        ins = await generate_insights(df, context={"title": "Oak to SEA"})
        assert ins.brief_status == "ok" and ins.brief.summary == ["Big Buyer drove growth."]
        prompt = mocked.call_args.args[1]
        assert "BIG BUYER" in prompt and "Oak to SEA" in prompt  # grounded in computed facts

    with patch("globalwits_mcp.reporting.insights.llm_provider", return_value="openai"), patch(
        "globalwits_mcp.reporting.insights.llm_json", new=AsyncMock(side_effect=TimeoutError())
    ):
        ins = await generate_insights(df)
        assert ins.brief is None and ins.brief_status == "pending_agent" and ins.findings


def test_workbook_gets_insights_sheet_and_summary_fields(tmp_path: Path) -> None:
    ins = compute_insights(_records_to_df(_records()))
    ins.brief_status = "pending_agent"
    out = tmp_path / "r.xlsx"
    summary = build_excel_report(_records(), out, title="Oak", insights=ins)
    assert summary.sheets[:2] == ["Executive Summary", "AI Insights"]
    assert summary.insights and summary.ai_status == "pending_agent"
    wb = load_workbook(out)
    values = [c for row in wb["AI Insights"].iter_rows(values_only=True) for c in row if c]
    assert "Key findings" in values
    assert any(isinstance(v, str) and "Antigravity agent" in v for v in values)
    exec_vals = [c for row in wb["Executive Summary"].iter_rows(values_only=True) for c in row if c]
    assert "Key Insights" in exec_vals


def test_delete_and_restore_templates(tmp_path: Path) -> None:
    from globalwits_mcp.server import globalwits_delete_templates, globalwits_list_templates, globalwits_restore_templates

    cfg = GlobalWitsSettings(project_root=tmp_path)
    for name in ("alpha", "beta"):
        (cfg.report_configs_dir / f"{name}.yaml").write_text(yaml.safe_dump({"name": name, "title": name}), encoding="utf-8")

    with patch("globalwits_mcp.server.get_settings", return_value=cfg):
        res = globalwits_delete_templates(names=["alpha", "missing"])
        assert res["deleted"] == ["alpha"] and res["not_found"] == ["missing"]
        assert [t["name"] for t in globalwits_list_templates()["templates"]] == ["beta"]

        res_all = globalwits_delete_templates(delete_all=True)
        assert res_all["deleted"] == ["beta"]
        assert globalwits_list_templates()["templates"] == []

        assert globalwits_restore_templates()["restored"] == ["beta"]  # latest batch first
        assert globalwits_restore_templates(batch_id="../../etc")["error_code"] == "BATCH_NOT_FOUND"
        assert globalwits_restore_templates(batch_id=res["batch_id"])["restored"] == ["alpha"]
        assert sorted(t["name"] for t in globalwits_list_templates()["templates"]) == ["alpha", "beta"]
        assert globalwits_restore_templates()["error_code"] == "TRASH_EMPTY"


class _FakeKeyring:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service, user):
        return self.store.get((service, user))

    def set_password(self, service, user, pwd):
        self.store[(service, user)] = pwd

    def delete_password(self, service, user):
        self.store.pop((service, user), None)


def test_credentials_prefer_env_then_credential_store(monkeypatch) -> None:
    from globalwits_mcp import credentials

    fake = _FakeKeyring()
    monkeypatch.setattr(credentials, "_keyring", lambda: fake)
    monkeypatch.delenv("GLOBALWITS_USERNAME", raising=False)
    monkeypatch.delenv("GLOBALWITS_PASSWORD", raising=False)
    assert credentials.get_credentials() is None

    credentials.save_credentials("trader1", "s3cret")
    assert credentials.get_credentials() == ("trader1", "s3cret")
    assert credentials.credentials_source() == "credential_store"

    monkeypatch.setenv("GLOBALWITS_USERNAME", "envuser")
    monkeypatch.setenv("GLOBALWITS_PASSWORD", "envpass")
    assert credentials.get_credentials() == ("envuser", "envpass")
    assert credentials.credentials_source() == "env"

    monkeypatch.delenv("GLOBALWITS_USERNAME")
    monkeypatch.delenv("GLOBALWITS_PASSWORD")
    assert credentials.clear_credentials() is True
    assert credentials.get_credentials() is None


class _LockedKeyring:
    """A keyring stuck on an unlock prompt nobody answers (seen on Linux with a locked login keyring)."""

    def __init__(self) -> None:
        import threading

        self.release = threading.Event()

    def get_password(self, service, user):
        self.release.wait(10)
        return None

    set_password = delete_password = lambda self, *a: self.release.wait(10)


@pytest.mark.asyncio
async def test_locked_keyring_times_out_with_help(monkeypatch) -> None:
    import time

    from globalwits_mcp import credentials
    from globalwits_mcp.server import globalwits_app_save_credentials

    locked = _LockedKeyring()
    monkeypatch.setattr(credentials, "_keyring", lambda: locked)
    monkeypatch.setattr(credentials, "READ_TIMEOUT_S", 0.2)
    monkeypatch.setattr(credentials, "SAVE_TIMEOUT_S", 0.3)
    monkeypatch.delenv("GLOBALWITS_USERNAME", raising=False)
    monkeypatch.delenv("GLOBALWITS_PASSWORD", raising=False)
    try:
        started = time.monotonic()
        assert credentials.get_credentials() is None
        res = await globalwits_app_save_credentials("trader1", "s3cret", sign_in_now=False)
        assert time.monotonic() - started < 3
        assert res["ok"] is False and res["error_code"] == "CREDENTIAL_STORE_FAILED"
        assert "keyring" in res["message"] and "GLOBALWITS_USERNAME" in res["message"]
        assert "s3cret" not in json.dumps(res)
    finally:
        locked.release.set()


@pytest.mark.asyncio
async def test_save_credentials_tool_never_echoes_password(monkeypatch) -> None:
    from globalwits_mcp import credentials
    from globalwits_mcp.server import globalwits_app_save_credentials

    fake = _FakeKeyring()
    monkeypatch.setattr(credentials, "_keyring", lambda: fake)
    monkeypatch.delenv("GLOBALWITS_USERNAME", raising=False)
    monkeypatch.delenv("GLOBALWITS_PASSWORD", raising=False)
    res = await globalwits_app_save_credentials("trader1", "s3cret-pass", sign_in_now=False)
    assert res["ok"] is True and res["sign_in"]["source"] == "credential_store"
    assert "s3cret-pass" not in repr(res) and "trader1" not in repr(res)  # username is masked too


def _status(ok: bool) -> AuthStatus:
    return AuthStatus(authenticated=ok, storage_state_exists=True, portal_url="x", message="m")


@pytest.mark.asyncio
async def test_ensure_session_signs_in_automatically_only_when_needed(tmp_path: Path) -> None:
    from globalwits_mcp.scraper import auth

    cfg = GlobalWitsSettings(project_root=tmp_path)
    with patch.object(GlobalWitsSettings, "has_credentials", new=property(lambda self: True)):
        with patch.object(auth, "check_session", new=AsyncMock(return_value=_status(True))), patch.object(
            auth, "auto_login", new=AsyncMock()
        ) as auto:
            assert (await auth.ensure_session(cfg)).authenticated
            auto.assert_not_called()

        with patch.object(auth, "check_session", new=AsyncMock(side_effect=[_status(False), _status(True)])), patch.object(
            auth, "auto_login", new=AsyncMock(return_value="signed_in")
        ) as auto:
            assert (await auth.ensure_session(cfg)).authenticated
            auto.assert_awaited_once()

        with patch.object(auth, "check_session", new=AsyncMock(return_value=_status(False))), patch.object(
            auth, "auto_login", new=AsyncMock(return_value="verification")
        ):
            st = await auth.ensure_session(cfg)
            assert not st.authenticated and "verification" in st.message

    with patch.object(GlobalWitsSettings, "has_credentials", new=property(lambda self: False)), patch.object(
        auth, "check_session", new=AsyncMock(return_value=_status(False))
    ), patch.object(auth, "auto_login", new=AsyncMock()) as auto:
        assert not (await auth.ensure_session(cfg)).authenticated
        auto.assert_not_called()


@pytest.mark.asyncio
async def test_agent_writes_and_saves_brief_without_any_api_key(tmp_path: Path) -> None:
    import pandas as pd

    from globalwits_mcp.server import globalwits_get_brief_request, globalwits_generate_report, globalwits_save_ai_brief

    csv = tmp_path / "export.csv"
    pd.DataFrame(
        [{"Date": f"2026-0{m}-1{d}", "HS Code": "440791", "Buyer": f"BUYER {d}", "Supplier": "HOLZ", "Value (USD)": 1000 * (m + d), "Weight (kg)": 500}
         for m in range(4, 10) for d in range(3)]
    ).to_csv(csv, index=False)
    cfg = GlobalWitsSettings(project_root=tmp_path)
    with patch("globalwits_mcp.server.get_settings", return_value=cfg), patch(
        "globalwits_mcp.reporting.insights.llm_provider", return_value=None
    ):
        res = await globalwits_generate_report(local_export_path=str(csv), title="Oak", classify_species=False)
        assert res["summary"]["ai_status"] == "pending_agent"
        req = res["ai_brief_request"]
        assert "globalwits_save_ai_brief" in req["instructions"]
        entry = req["pending"][0]
        assert entry["facts"]["findings"]

        path = res["summary"]["output_path"]
        assert globalwits_get_brief_request(path)["pending"][0]["slice_label"] == entry["slice_label"]
        saved = globalwits_save_ai_brief(
            path, summary=["Buyer 2 leads."], opportunities=["Pitch Buyer 0."], risks=["One supplier."], actions=["Call Buyer 1."]
        )
        assert saved["ok"] is True and saved["still_pending_slices"] == []
        assert saved["summary"]["ai_brief"] == ["Buyer 2 leads."]
        assert globalwits_get_brief_request(path)["pending"] == []

        wb = load_workbook(path)
        vals = [c for row in wb["AI Insights"].iter_rows(values_only=True) for c in row if isinstance(c, str)]
        assert any("Buyer 2 leads." in v for v in vals)
        assert any("written by the Antigravity agent" in v for v in vals)
        assert wb["Executive Summary"]._charts  # rebuilt from inputs, so charts survive
        assert globalwits_save_ai_brief(str(tmp_path / "x.xlsx"), ["a"], [], [], [])["error_code"] == "FILE_NOT_FOUND"


@pytest.mark.asyncio
async def test_host_model_is_used_via_mcp_sampling(monkeypatch) -> None:
    from mcp import types

    from globalwits_mcp.reporting import llm

    class FakeSession:
        def __init__(self) -> None:
            self.calls = 0

        def check_client_capability(self, caps) -> bool:
            return caps.sampling is not None

        async def create_message(self, messages, **kwargs):
            self.calls += 1
            return types.CreateMessageResult(
                role="assistant", model="gemini-in-antigravity",
                content=types.TextContent(type="text", text='```json\n{"summary": ["From the host model."]}\n```'),
            )

    for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    fake = FakeSession()
    monkeypatch.setattr(llm, "_HOST_SESSION", None)
    llm.register_host_session(fake)
    try:
        assert llm.llm_provider() == "host"
        ins = await generate_insights(_records_to_df(_records()))
        assert ins.brief_status == "ok" and ins.brief.summary == ["From the host model."] and ins.brief.provider == "host"
        assert fake.calls == 1
    finally:
        monkeypatch.setattr(llm, "_HOST_SESSION", None)
