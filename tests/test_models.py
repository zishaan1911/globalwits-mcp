"""Unit tests for export parsing, models, and YAML report templates."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd

from globalwits_mcp.reporting.templates import (
    ReportTemplate,
    build_query_from_template,
    load_templates,
    resolve_date_window,
)
from globalwits_mcp.scraper.client import GlobalWitsClient
from globalwits_mcp.scraper.export_parser import parse_dataframe, parse_export_file


def test_parse_dataframe_english_and_chinese_headers() -> None:
    df_en = pd.DataFrame(
        [
            {
                "Arrival Date": "2026-10-15",
                "HS Code": "850440",
                "Product Description": "Power Inverters",
                "Importer": "Acme Corp",
                "Exporter": "Shenzhen Tech Co",
                "Origin Country": "China",
                "Destination Country": "United States",
                "Port of Loading": "Shenzhen",
                "Port of Discharge": "Los Angeles",
                "Quantity": "1,200",
                "Unit": "PCS",
                "Weight (kg)": "4,500.5",
                "Value (USD)": "$125,000.50",
                "B/L No": "BL-001",
            }
        ]
    )
    recs = parse_dataframe(df_en)
    assert len(recs) == 1
    r = recs[0]
    assert r.shipment_date == date(2026, 10, 15)
    assert r.hs_code == "850440"
    assert r.importer == "Acme Corp"
    assert r.exporter == "Shenzhen Tech Co"
    assert r.quantity == 1200.0
    assert r.weight_kg == 4500.5
    assert r.value_usd == 125000.50

    df_zh = pd.DataFrame(
        [
            {
                "交易日期": "2026-11-01",
                "海关编码": "85044099",
                "产品描述": "电源适配器",
                "采购商": "EuroBuy GmbH",
                "供应商": "Ningbo Power Ltd",
                "原产国": "中国",
                "目的国": "德国",
                "重量(kg)": 800,
                "金额(美元)": 42000,
            }
        ]
    )
    recs_zh = parse_dataframe(df_zh)
    assert len(recs_zh) == 1
    assert recs_zh[0].importer == "EuroBuy GmbH"
    assert recs_zh[0].exporter == "Ningbo Power Ltd"
    assert recs_zh[0].value_usd == 42000.0


def test_parse_export_file_csv_and_xlsx(tmp_path: Path) -> None:
    df = pd.DataFrame(
        [
            {"Date": "2026-11-10", "HS Code": "850440", "Buyer": "Alpha LLC", "Supplier": "Beta Co", "Value (USD)": 50000},
            {"Date": "2026-11-12", "HS Code": "850440", "Buyer": "Alpha LLC", "Supplier": "Gamma Co", "Value (USD)": 30000},
        ]
    )
    csv_path = tmp_path / "gtis_export.csv"
    xlsx_path = tmp_path / "gtis_export.xlsx"
    df.to_csv(csv_path, index=False)
    df.to_excel(xlsx_path, index=False)

    csv_recs = parse_export_file(csv_path)
    xlsx_recs = parse_export_file(xlsx_path)
    assert len(csv_recs) == 2
    assert len(xlsx_recs) == 2
    assert sum(r.value_usd or 0 for r in xlsx_recs) == 80000.0


def test_resolve_date_window_and_template_loading(tmp_path: Path) -> None:
    ref = date(2026, 12, 8)
    s30, e30 = resolve_date_window("last_30_days", today=ref)
    assert s30 == date(2026, 11, 8)
    assert e30 == ref

    s_ytd, e_ytd = resolve_date_window("ytd", today=ref)
    assert s_ytd == date(2026, 1, 1)
    assert e_ytd == ref

    (tmp_path / "weekly.yaml").write_text(
        "title: Weekly Test\ndate_window: last_7_days\nhs_code: '8504'\nlimit: 250\n",
        encoding="utf-8",
    )
    templates = load_templates(tmp_path)
    assert "weekly" in templates
    q = build_query_from_template(templates["weekly"], today=ref)
    assert q.hs_code == "8504"
    assert q.start_date == date(2026, 12, 1)
    assert q.end_date == ref


def test_aggregate_company_profile() -> None:
    df = pd.DataFrame(
        [
            {"Date": "2026-10-01", "HS Code": "850440", "Buyer": "Acme", "Supplier": "Sup A", "Origin Country": "China", "Destination Country": "USA", "Value (USD)": 10000, "Weight (kg)": 500},
            {"Date": "2026-11-01", "HS Code": "850440", "Buyer": "Acme", "Supplier": "Sup B", "Origin Country": "Vietnam", "Destination Country": "USA", "Value (USD)": 25000, "Weight (kg)": 900},
        ]
    )
    recs = parse_dataframe(df)
    profile = GlobalWitsClient.aggregate_company_profile("Acme", recs, role="buyer")
    assert profile.total_shipments == 2
    assert profile.total_value_usd == 35000.0
    assert profile.top_partners[0].name == "Sup B"
    assert profile.active_countries == ["China", "USA", "Vietnam"]


def test_hs_catalog_loads_all_chapter_44_codes_and_expands_categories() -> None:
    from globalwits_mcp.reporting.hs_catalog import load_hs_catalog

    catalog = load_hs_catalog()
    assert len(catalog.entries) == 109
    assert "logs" in catalog.categories
    assert "sawn_timber" in catalog.categories
    assert "plywood_lvl_panels" in catalog.categories

    # 8-digit HS code resolves via 6-digit prefix
    entry = catalog.lookup("44079990")
    assert entry is not None
    assert entry.code == "440799"
    assert entry.category == "sawn_timber"

    tmpl = ReportTemplate(name="logs_test", title="Logs Test", hs_category="logs")
    q = build_query_from_template(tmpl, catalog=catalog)
    assert "440321" in q.all_hs_codes
    assert "440399" in q.all_hs_codes
    assert len(q.all_hs_codes) == 14


def test_hs8_cache_discovers_persists_and_expands_per_country(tmp_path: Path) -> None:
    from globalwits_mcp.reporting.hs8_cache import HS8Cache

    cache_file = tmp_path / "hs8_cache.yaml"
    cache = HS8Cache(cache_file)
    found = cache.record_from_raw_rows(
        "INDONESIA",
        [
            {"HSCODE8": "44079990"},
            {"HSCODE": "4407910000"},
            {"HSCODE8": "44079910"},
        ],
    )
    assert found == ["44079100", "44079910", "44079990"]
    assert cache_file.exists()

    # Reload from disk and verify expansion
    reloaded = HS8Cache(cache_file)
    expanded, uncached = reloaded.expand_codes(["440799", "440792"], country_scope="INDONESIA")
    assert expanded == ["44079910", "44079990", "440792"]
    assert uncached == ["440792"]
