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
    assert not hasattr(summary, "avg_price_per_m3")  # no blended average across species
    assert summary.sheets == ["Summary", "By Customer", "By Supplier", "Price Guide", "Monthly", "YoY Comparison", "Shipments"]

    wb = load_workbook(str(out_file))
    assert wb.sheetnames == summary.sheets

    ws_summary = wb["Summary"]
    assert ws_summary["A1"].value == "EU Sawn Timber to SEA (ID)"
    assert ws_summary["A2"].value.endswith("|  Filters: HS: 440791, 440792, 440795, Purchasing: INDONESIA")
    assert ws_summary["A3"].value == "Date range: 2026-Sep-10 to 2026-Nov-20"
    assert ws_summary["A6"].value == 3  # shipments
    assert ws_summary["B6"].value == 201000.0  # total value
    assert ws_summary["A10"].value == "Sawn timber"
    assert ws_summary["F10"].value == "240 m³"
    # Top customers: legal forms dropped
    assert ws_summary["A15"].value == "Timber Indo" and ws_summary["F15"].value == "Holz"

    # By Customer: customers A-Z with totals only, then one priced row per specification + supplier.
    ws = wb["By Customer"]
    headers = [c.value for c in ws[5]]
    assert headers == ["Customer", "Species", "Origin", "Supplier", "Volume (m³)", "Value (USD)", "Price (USD/m³)"]
    assert [ws.cell(row=r, column=1).value for r in range(6, 12)] == [
        "Java Wood", "Java Wood", "Timber Indo", "Timber Indo", "Timber Indo", "Total"
    ]
    assert [ws.row_dimensions[r].outline_level for r in range(6, 11)] == [0, 1, 0, 1, 1]
    assert ws.cell(row=8, column=7).value is None  # no price on a customer row
    assert ws.cell(row=8, column=6).value == 147000
    assert {ws.cell(row=r, column=2).value: ws.cell(row=r, column=7).value for r in (9, 10)} == {
        "European Oak": 850, "Beech": 775
    }
    assert ws.cell(row=11, column=6).value == 201000
    # Drop-downs on the text columns only
    assert ws.auto_filter.ref == "A5:G10"
    hidden = {fc.colId for fc in ws.auto_filter.filterColumn if fc.hiddenButton}
    assert 1 not in hidden and 5 in hidden

    ws_sup = wb["By Supplier"]
    assert [ws_sup.cell(row=r, column=1).value for r in (6, 8)] == ["Bavaria Wood", "Holz"]

    ws_guide = wb["Price Guide"]
    assert [c.value for c in ws_guide[5]][:2] == ["Species", "Origin"]
    assert [ws_guide.cell(row=7, column=c).value for c in (1, 2, 6, 7, 8)] == ["European Oak", "GERMANY", 850, 850, 850]

    ws_monthly = wb["Monthly"]
    assert [c.value for c in ws_monthly[6]] == ["Customer", "Species", "Sep 2026", "Oct 2026", "Nov 2026", "Total"]
    assert ws_monthly["A15"].value == "Price (USD/m³) by month"

    ws_ship = wb["Shipments"]
    ship_headers = [c.value for c in ws_ship[1]]
    assert ship_headers[:5] == ["Date", "Customer", "Supplier", "Product", "Species"]
    assert ship_headers[-2:] == ["Customer as recorded", "Supplier as recorded"]
    assert ws_ship.max_row == 4
    assert ws_ship.auto_filter.ref.startswith("A1:")


def test_products_get_their_own_sheets(tmp_path: Path) -> None:
    veneer = ShipmentRecord(
        shipment_date=date(2026, 11, 2),
        hs_code="440890",
        product_desc="SLICED WALNUT VENEER 0.6 MM",
        species="Walnut",
        importer="PT Timber Indo",
        exporter="Veneer Works LLC",
        origin_country="UNITED STATES",
        destination_country="INDONESIA",
        quantity=10000,
        quantity_unit="MTK",
        value_usd=30000.0,
    )
    out_file = tmp_path / "families.xlsx"
    summary = build_excel_report(_sample_records() + [veneer], out_file)
    assert summary.total_volume_m3 == 240.0  # veneer m² are not added to solid wood m³
    assert "Sawn - By Customer" in summary.sheets and "Veneer - By Customer" in summary.sheets
    ws = load_workbook(out_file)["Veneer - By Customer"]
    headers = [c.value for c in ws[5]]
    assert "Price (USD per unit)" in headers and "Volume (m³)" not in headers
    row = [c.value for c in ws[7]]
    assert row[headers.index("Price (USD per unit)")] == 3.0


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
    assert ws_raw.auto_filter.ref == "A1:P4"  # last column: Data Source


def test_empty_report_builds(tmp_path: Path) -> None:
    summary = build_excel_report(records=[], output_path=tmp_path / "empty.xlsx")
    assert summary.total_shipments == 0
    assert summary.total_volume_m3 == 0.0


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
