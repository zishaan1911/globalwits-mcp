"""Tests for formatted Excel (.xlsx) workbook generation with configurable views, formulas, and charts."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from openpyxl import load_workbook

from globalwits_mcp.reporting.excel_builder import build_excel_report, build_multi_slice_workbook
from globalwits_mcp.scraper.models import SearchQuery, ShipmentRecord


def _sample_records() -> list[ShipmentRecord]:
    return [
        ShipmentRecord(
            shipment_date=date(2026, 9, 10),
            hs_code="440791",
            product_desc="European White Oak Sawn Timber",
            species="Oak",
            importer="PT Timber Indo",
            exporter="Holz GmbH",
            origin_country="GERMANY",
            destination_country="INDONESIA",
            quantity=100,
            quantity_unit="CBM",
            weight_kg=25000.0,
            value_usd=85000.0,
            bill_of_lading="BL-1001",
        ),
        ShipmentRecord(
            shipment_date=date(2026, 10, 14),
            hs_code="440792",
            product_desc="Steamed Beech Lumber",
            species="Beech",
            importer="PT Timber Indo",
            exporter="Bavaria Wood AG",
            origin_country="GERMANY",
            destination_country="INDONESIA",
            quantity=80,
            quantity_unit="CBM",
            weight_kg=21000.0,
            value_usd=62000.0,
            bill_of_lading="BL-1002",
        ),
        ShipmentRecord(
            shipment_date=date(2026, 11, 20),
            hs_code="440795",
            product_desc="American White Ash Boards",
            species="Ash",
            importer="CV Java Wood",
            exporter="Holz GmbH",
            origin_country="UNITED STATES",
            destination_country="INDONESIA",
            quantity=60,
            quantity_unit="CBM",
            weight_kg=18000.0,
            value_usd=54000.0,
            bill_of_lading="BL-1003",
        ),
    ]


def test_build_excel_report_sheets_formulas_and_charts(tmp_path: Path) -> None:
    out_file = tmp_path / "test_report.xlsx"
    query = SearchQuery(hs_codes=["440791", "440792", "440795"], destination_countries=["INDONESIA"])

    summary = build_excel_report(
        records=_sample_records(),
        output_path=out_file,
        title="EU Sawn Timber to SEA (ID)",
        query=query,
    )

    assert out_file.exists()
    assert summary.total_shipments == 3
    assert summary.total_value_usd == 201000.0
    assert summary.unique_buyers == 2
    assert summary.unique_suppliers == 2
    assert summary.unique_species == 3
    assert summary.sheets == [
        "Executive Summary",
        "Purchaser x Supplier",
        "Purchaser x Species",
        "Supplier x Purchaser",
        "Monthly Trend",
        "Raw Data",
    ]

    wb = load_workbook(str(out_file), data_only=False)
    assert wb.sheetnames == summary.sheets

    # Executive Summary KPIs + chart
    ws_summary = wb["Executive Summary"]
    assert ws_summary["A1"].value == "EU Sawn Timber to SEA (ID)"
    assert ws_summary["B6"].value == 3
    assert ws_summary["B7"].value == 201000.0
    assert len(ws_summary._charts) == 1

    # Purchaser x Species view has Share % formula and Top Species bar chart
    ws_ps = wb["Purchaser x Species"]
    assert str(ws_ps["D4"].value).startswith("=IF(")
    assert len(ws_ps._charts) == 1

    # Raw Data includes Species column and autofilter
    ws_raw = wb["Raw Data"]
    assert ws_raw["C1"].value == "Species"
    assert ws_raw.max_row == 4
    assert ws_raw.auto_filter.ref == "A1:O4"


def test_build_multi_slice_single_workbook(tmp_path: Path) -> None:
    out_file = tmp_path / "combined_sea.xlsx"
    recs = _sample_records()
    summary = build_multi_slice_workbook(
        slices=[
            ("ID", recs[:2], None),
            ("MY", recs[2:], None),
        ],
        output_path=out_file,
        title="Logs to SEA",
        output_views=["purchaser_supplier", "purchaser_species"],
    )
    assert out_file.exists()
    assert summary.slice_label == "ID,MY"
    assert summary.sheets == [
        "ID - Purchaser x Supplier",
        "ID - Purchaser x Species",
        "MY - Purchaser x Supplier",
        "MY - Purchaser x Species",
    ]
