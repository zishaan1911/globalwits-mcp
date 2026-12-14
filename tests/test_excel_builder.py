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


def test_default_layout_is_price_per_m3(tmp_path: Path) -> None:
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
    assert summary.total_volume_m3 == 240.0
    assert summary.avg_price_per_m3 == 837.5  # 201,000 / 240 m³
    assert summary.sheets == ["Summary", "By Customer", "By Supplier", "By Species", "Monthly", "Shipments"]

    wb = load_workbook(str(out_file))
    assert wb.sheetnames == summary.sheets

    ws_summary = wb["Summary"]
    assert ws_summary["A1"].value == "EU Sawn Timber to SEA (ID)"
    assert ws_summary["A5"].value == 3  # shipments
    assert ws_summary["B5"].value == 201000.0  # total value
    assert ws_summary["A8"].value == 837.5  # average price per m³
    assert ws_summary["B8"].value == 2  # customers
    assert len(ws_summary._charts) == 1

    # By Customer: customer row, then a row per species, then a row per spec + supplier.
    ws = wb["By Customer"]
    headers = [c.value for c in ws[5]]
    assert headers[:6] == ["Customer", "Species", "Product", "Grade", "Thickness", "Supplier"]
    assert "Price (USD/m³)" in headers and "Unit price (as declared)" in headers
    price_col = headers.index("Price (USD/m³)") + 1
    assert ws.cell(row=6, column=1).value == "PT Timber Indo"
    assert ws.cell(row=6, column=price_col).value == (85000 + 62000) / 180
    levels = [ws.row_dimensions[r].outline_level for r in range(6, 11)]
    assert levels == [0, 1, 2, 1, 2]  # customer, Oak, Oak spec, Beech, Beech spec
    species_rows = {ws.cell(row=r, column=2).value: ws.cell(row=r, column=price_col).value for r in (7, 9)}
    assert species_rows == {"Oak": 850.0, "Beech": 775.0}
    assert ws.cell(row=8, column=headers.index("Unit price (as declared)") + 1).value == "$850.00 / CBM"
    assert ws.cell(row=ws.max_row, column=1).value == "Grand total (all rows)"
    # Species filter drop-down, and a total that follows the filter
    assert ws.auto_filter.ref.startswith("A5:")
    hidden = {fc.colId for fc in ws.auto_filter.filterColumn if fc.hiddenButton}
    assert 1 not in hidden and 6 in hidden  # Species (column B) keeps its drop-down; figures do not
    assert str(ws.cell(row=4, column=9).value).startswith("=SUBTOTAL(109,")

    ws_species = wb["By Species"]
    assert ws_species.cell(row=5, column=1).value == "Oak"

    ws_monthly = wb["Monthly"]
    assert [c.value for c in ws_monthly[5]][:5] == ["Customer", "Species", "Sep 2026", "Oct 2026", "Nov 2026"]

    ws_ship = wb["Shipments"]
    ship_headers = [c.value for c in ws_ship[1]]
    assert ship_headers[:4] == ["Date", "Customer", "Supplier", "Species"]
    assert ws_ship.max_row == 4
    assert ws_ship.auto_filter.ref.startswith("A1:")


def test_monthly_sheet_skipped_for_one_month(tmp_path: Path) -> None:
    recs = [r.model_copy(update={"shipment_date": date(2026, 11, 3)}) for r in _sample_records()]
    summary = build_excel_report(records=recs, output_path=tmp_path / "one_month.xlsx")
    assert "Monthly" not in summary.sheets
    assert summary.sheets[:2] == ["Summary", "By Customer"]


def test_old_default_view_list_gets_new_layout(tmp_path: Path) -> None:
    old_default = ["executive_summary", "purchaser_supplier", "purchaser_species",
                   "supplier_purchaser", "monthly_trend", "raw_data"]
    summary = build_excel_report(_sample_records(), tmp_path / "old.xlsx", output_views=old_default)
    assert summary.sheets[0] == "Summary"


def test_legacy_views_still_available(tmp_path: Path) -> None:
    out_file = tmp_path / "legacy.xlsx"
    summary = build_excel_report(
        records=_sample_records(),
        output_path=out_file,
        title="EU Sawn Timber to SEA (ID)",
        output_views=["executive_summary", "purchaser_species", "raw_data"],
    )
    assert summary.sheets == ["Executive Summary", "Purchaser x Species", "Raw Data"]
    wb = load_workbook(str(out_file))
    ws_summary = wb["Executive Summary"]
    assert ws_summary["A1"].value == "EU Sawn Timber to SEA (ID)"
    assert ws_summary["B6"].value == 3
    assert ws_summary["B7"].value == 201000.0
    ws_ps = wb["Purchaser x Species"]
    assert str(ws_ps["D4"].value).startswith("=IF(")
    ws_raw = wb["Raw Data"]
    assert ws_raw["C1"].value == "Species"
    assert ws_raw.auto_filter.ref == "A1:O4"


def test_empty_report_builds(tmp_path: Path) -> None:
    summary = build_excel_report(records=[], output_path=tmp_path / "empty.xlsx")
    assert summary.total_shipments == 0
    assert summary.total_volume_m3 == 0.0
    assert summary.avg_price_per_m3 is None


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
