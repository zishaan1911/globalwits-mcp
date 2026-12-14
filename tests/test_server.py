"""Tests for FastMCP tool registration, session expiry handling, and local export reporting."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pandas as pd
import pytest

from globalwits_mcp.config import GlobalWitsSettings
from globalwits_mcp.scraper.models import SessionExpiredError
from globalwits_mcp.server import (
    globalwits_generate_report,
    globalwits_list_country_groups,
    globalwits_list_hs_catalog,
    globalwits_list_templates,
    globalwits_search_shipments,
    mcp,
)


@pytest.mark.asyncio
async def test_mcp_registers_expected_tools() -> None:
    tools = await mcp.list_tools()
    names = {t.name for t in tools}
    expected = {
        "globalwits_auth_status",
        "globalwits_list_hs_catalog",
        "globalwits_list_country_groups",
        "globalwits_search_shipments",
        "globalwits_company_profile",
        "globalwits_list_templates",
        "globalwits_list_reports",
        "globalwits_generate_report",
    }
    assert expected.issubset(names)


@pytest.mark.asyncio
async def test_search_shipments_returns_session_expired_payload() -> None:
    with patch("globalwits_mcp.server._make_client") as mock_factory:
        mock_client = mock_factory.return_value
        mock_client.search_shipments = AsyncMock(
            side_effect=SessionExpiredError("Session expired")
        )
        res = await globalwits_search_shipments(hs_code="850440")
        assert res["ok"] is False
        assert res["error_code"] == "SESSION_EXPIRED"
        assert "auth login" in res["action_required"]


@pytest.mark.asyncio
async def test_generate_report_from_local_export_file(tmp_path: Path) -> None:
    # Create a sample GTIS6.0 export CSV
    csv_path = tmp_path / "gtis_raw.csv"
    pd.DataFrame(
        [
            {"Date": "2026-11-01", "HS Code": "850440", "Buyer": "Buyer One", "Supplier": "Sup One", "Value (USD)": 45000, "Weight (kg)": 1200},
            {"Date": "2026-11-15", "HS Code": "850440", "Buyer": "Buyer Two", "Supplier": "Sup One", "Value (USD)": 55000, "Weight (kg)": 1500},
        ]
    ).to_csv(csv_path, index=False)

    test_settings = GlobalWitsSettings(project_root=tmp_path)
    with patch("globalwits_mcp.server.get_settings", return_value=test_settings):
        res = await globalwits_generate_report(
            local_export_path=str(csv_path),
            title="Local Export Smoke Report",
        )
        assert res["ok"] is True
        summary = res["summary"]
        assert summary["total_shipments"] == 2
        assert summary["total_value_usd"] == 100000.0
        assert Path(summary["output_path"]).exists()


def test_list_templates_includes_example() -> None:
    res = globalwits_list_templates()
    assert res["ok"] is True
    names = [t["name"] for t in res["templates"]]
    assert "example_hs_report" in names
    assert "timber_logs" in names
    assert "timber_sawn_lumber" in names


def test_list_hs_catalog_tool() -> None:
    all_res = globalwits_list_hs_catalog()
    assert all_res["ok"] is True
    assert all_res["total_codes"] == 109

    sawn_res = globalwits_list_hs_catalog(category="sawn_timber")
    assert sawn_res["ok"] is True
    assert any(e["code"] == "440799" for e in sawn_res["entries"])


def test_list_country_groups_and_app_timber_templates() -> None:
    cg_res = globalwits_list_country_groups()
    assert cg_res["ok"] is True
    group_names = {g["name"] for g in cg_res["groups"]}
    assert {"sea", "eu_timber", "logs_origins", "us_canada", "sam_origins", "americas"}.issubset(group_names)

    tmpl_res = globalwits_list_templates()
    tmpl_names = {t["name"] for t in tmpl_res["templates"]}
    expected_8 = {
        "logs_to_sea",
        "eu_sawn_timber_to_sea",
        "us_hardwood_sawn_to_sea",
        "sam_timber_to_sea",
        "eu_veneer_to_sea",
        "usa_veneer_to_sea",
        "sea_export_to_eu",
        "sea_export_to_americas",
    }
    assert expected_8.issubset(tmpl_names)


@pytest.mark.asyncio
async def test_split_template_separate_files_and_single_workbook(tmp_path: Path) -> None:
    from datetime import date
    from globalwits_mcp.scraper.models import ShipmentRecord

    sample = [
        ShipmentRecord(
            shipment_date=date(2026, 10, 1),
            hs_code="440391",
            product_desc="European Oak Logs",
            importer="PT Indo Wood",
            exporter="German Forst GmbH",
            origin_country="GERMANY",
            destination_country="INDONESIA",
            value_usd=50000.0,
            weight_kg=20000.0,
        )
    ]
    test_settings = GlobalWitsSettings(project_root=tmp_path)
    # Copy logs_to_sea template into tmp_path/configs/reports
    src_tmpl = Path("configs/reports/logs_to_sea.yaml").read_text(encoding="utf-8")
    (test_settings.report_configs_dir / "logs_to_sea.yaml").write_text(src_tmpl, encoding="utf-8")

    with (
        patch("globalwits_mcp.server.get_settings", return_value=test_settings),
        patch("globalwits_mcp.server._make_client") as mock_factory,
    ):
        mock_client = mock_factory.return_value
        mock_client.search_shipments = AsyncMock(return_value=sample)

        # Default separate_files mode -> 4 files (ID, MY, TH, VN)
        res_sep = await globalwits_generate_report(template_name="logs_to_sea")
        assert res_sep["ok"] is True
        assert res_sep["mode"] == "separate_files"
        assert res_sep["count"] == 4
        assert [s["slice_label"] for s in res_sep["summaries"]] == ["ID", "MY", "TH", "VN"]

        # Runtime override -> single_workbook mode
        res_single = await globalwits_generate_report(
            template_name="logs_to_sea",
            split_output_mode="single_workbook",
            output_views=["purchaser_supplier", "purchaser_species"],
        )
        assert res_single["ok"] is True
        assert res_single["mode"] == "single_workbook"
        assert res_single["summary"]["slice_label"] == "ID,MY,TH,VN"
        # 2 requested views + an AI Insights sheet, per country slice
        assert len(res_single["summary"]["sheets"]) == 12
        assert "ID - AI Insights" in res_single["summary"]["sheets"]


@pytest.mark.asyncio
async def test_mcp_app_ui_resource_and_app_tools(tmp_path: Path) -> None:
    from globalwits_mcp.reporting.excel_builder import build_excel_report
    from globalwits_mcp.scraper.models import ShipmentRecord
    from globalwits_mcp.server import (
        APP_URI,
        globalwits_app_html,
        globalwits_app_preview_report,
        globalwits_app_save_template,
    )

    # Check UI resource is registered with text/html;profile=mcp-app
    resources = await mcp.list_resources()
    ui_res = next((r for r in resources if str(r.uri) == APP_URI), None)
    assert ui_res is not None
    assert ui_res.mime_type == "text/html;profile=mcp-app"

    html = globalwits_app_html()
    assert "<html" in html.lower()

    # Check tool metadata includes open_studio entrypoint + app-only tools
    tools = await mcp.list_tools()
    by_name = {t.name: t for t in tools}
    assert "globalwits_open_studio" in by_name
    assert by_name["globalwits_open_studio"].meta["ui"]["resourceUri"] == APP_URI
    assert by_name["globalwits_app_save_template"].meta["ui"]["visibility"] == ["app"]
    assert by_name["globalwits_app_preview_report"].meta["ui"]["visibility"] == ["app"]

    # Test saving a template and previewing a generated workbook
    test_settings = GlobalWitsSettings(project_root=tmp_path)
    with patch("globalwits_mcp.server.get_settings", return_value=test_settings):
        save_res = globalwits_app_save_template(
            name="custom_oak_sea",
            title="Custom Oak to SEA",
            hs_codes=["440791"],
            origin_group="eu_timber",
            destination_group="sea",
            split_by="destination_country",
        )
        assert save_res["ok"] is True
        assert Path(save_res["path"]).exists()

        wb_path = test_settings.reports_dir / "sample.xlsx"
        build_excel_report(
            records=[
                ShipmentRecord(
                    hs_code="440791",
                    species="Oak",
                    importer="PT Indo",
                    exporter="Holz GmbH",
                    value_usd=12000.0,
                    weight_kg=4000.0,
                )
            ],
            output_path=wb_path,
        )
        prev_res = globalwits_app_preview_report(str(wb_path))
        assert prev_res["ok"] is True
        assert "By Customer" in prev_res["sheets"]
        assert "Shipments" in prev_res["sheets"]
        assert prev_res["sheets"]["By Customer"]["headers"][:2] == ["Customer", "Species"]
        # Formulas written by the builder come back as numbers, not "=SUM(...)" text
        for sheet in prev_res["sheets"].values():
            for row in sheet["rows"]:
                assert not any(isinstance(c, str) and c.startswith("=") for c in row), row


@pytest.mark.asyncio
async def test_background_job_start_and_poll(tmp_path: Path) -> None:
    import asyncio
    from globalwits_mcp.server import globalwits_job_status, globalwits_list_jobs, globalwits_start_report

    csv_path = tmp_path / "job_input.csv"
    pd.DataFrame(
        [{"Date": "2026-11-01", "HS Code": "440791", "Buyer": "PT Test", "Supplier": "Holz", "Value (USD)": 22000}]
    ).to_csv(csv_path, index=False)

    test_settings = GlobalWitsSettings(project_root=tmp_path)
    with patch("globalwits_mcp.server.get_settings", return_value=test_settings):
        start_res = await globalwits_start_report(local_export_path=str(csv_path), title="Async Job Test")
        assert start_res["ok"] is True
        job_id = start_res["job_id"]
        assert any(j["job_id"] == job_id for j in globalwits_list_jobs()["jobs"])

        for _ in range(60):
            st = globalwits_job_status(job_id, include_log=True)
            if st["status"] in ("completed", "failed"):
                break
            await asyncio.sleep(0.05)

        assert st["status"] == "completed", st
        assert st["result"]["ok"] is True
        assert Path(st["result"]["summary"]["output_path"]).exists()
        assert st["log"][-1]["msg"] == "Completed"


@pytest.mark.asyncio
async def test_portal_jobs_run_one_at_a_time() -> None:
    import asyncio
    from globalwits_mcp import jobs

    running = 0
    peak = 0

    async def work(progress):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.05)
        running -= 1
        return {"ok": True}

    ids = [jobs.start_job("report", f"j{i}", work)["job_id"] for i in range(3)]
    for _ in range(100):
        if all(jobs.snapshot(i)["status"] == "completed" for i in ids):
            break
        await asyncio.sleep(0.02)
    assert peak == 1
    assert all(jobs.snapshot(i)["status"] == "completed" for i in ids)


@pytest.mark.asyncio
async def test_job_failure_and_cancel_are_reported() -> None:
    import asyncio
    from globalwits_mcp import jobs

    async def fails(progress):
        return {"ok": False, "error_code": "SESSION_EXPIRED", "message": "expired", "action_required": "sign in"}

    async def slow(progress):
        await asyncio.sleep(5)
        return {"ok": True}

    failed_id = jobs.start_job("report", "fails", fails, uses_portal=False)["job_id"]
    slow_id = jobs.start_job("report", "slow", slow, uses_portal=False)["job_id"]
    await asyncio.sleep(0.05)
    assert jobs.cancel_job(slow_id)["ok"] is True
    await asyncio.sleep(0.05)

    failed = jobs.snapshot(failed_id)
    assert failed["status"] == "failed"
    assert failed["error_code"] == "SESSION_EXPIRED"
    assert failed["action_required"] == "sign in"
    assert jobs.snapshot(slow_id)["status"] == "cancelled"


def test_preview_evaluates_builder_formulas() -> None:
    from globalwits_mcp.server import _evaluate_simple_formulas

    rows = [
        ["Name", "Value", "Weight", "Unit"],
        ["A", 10, 4, "=IF(C2>0,B2/C2,0)"],
        ["B", 30, 0, "=IF(C3>0,B3/C3,0)"],
        ["Total", "=SUM(B2:B3)", "=SUM(C2:C3)", "=IF($C$4>0,B4/C4,0)"],
        ["Other", "=VLOOKUP(A1,B:B,1)", None, None],
    ]
    out = _evaluate_simple_formulas(rows)
    assert out[1][3] == 2.5
    assert out[2][3] == 0.0
    assert out[3][1] == 40.0 and out[3][2] == 4.0
    assert out[3][3] == 10.0
    assert out[4][1] == "=VLOOKUP(A1,B:B,1)"


def test_open_file_is_restricted_to_reports_dir(tmp_path: Path) -> None:
    from globalwits_mcp.server import globalwits_app_open_file

    test_settings = GlobalWitsSettings(project_root=tmp_path)
    outside = tmp_path / "secret.xlsx"
    outside.write_bytes(b"x")
    with patch("globalwits_mcp.server.get_settings", return_value=test_settings):
        res = globalwits_app_open_file(str(outside))
        assert res["error_code"] == "ACCESS_DENIED"
        missing = globalwits_app_open_file(str(test_settings.reports_dir / "nope.xlsx"))
        assert missing["error_code"] == "FILE_NOT_FOUND"
