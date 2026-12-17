"""Formatted multi-sheet Excel (.xlsx) workbook generator with configurable views & charts."""

from __future__ import annotations

from datetime import datetime, timezone
import math
from pathlib import Path

import pandas as pd
from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet
from pydantic import BaseModel, Field

from globalwits_mcp.reporting import companies, price_sheets
from globalwits_mcp.reporting.insights import InsightReport
from globalwits_mcp.reporting.species_classifier import refine_species_by_origin
from globalwits_mcp.scraper.models import SearchQuery, ShipmentRecord
from globalwits_mcp.scraper.sources import is_statistics, source_name

# APP Timber palette and shared cell styles (see theme.py)
from globalwits_mcp.reporting.theme import (
    BORDER_CELL,
    FILL_HEADER,
    FILL_TITLE,
    FILL_TOTAL,
    FILL_ZEBRA,
    FMT_DATE,
    FMT_INT,
    FMT_PCT,
    FMT_USD,
    FONT_BODY,
    FONT_BOLD,
    FONT_HEADER,
    FONT_SECTION,
    FONT_SUBTITLE,
    FONT_TITLE,
)

# The simple, price-per-m³ layout. Each view is one sheet; "monthly" is skipped when the data
# covers a single month.
DEFAULT_VIEWS: list[str] = [
    "summary",
    "by_customer",
    "by_supplier",
    "by_species",
    "monthly",
    "yoy",
    "shipments",
]

# The earlier detailed layout. Its views still work when asked for by name; a template that lists
# exactly this old default set gets the new default instead.
LEGACY_DEFAULT_VIEWS: list[str] = [
    "executive_summary",
    "purchaser_supplier",
    "purchaser_species",
    "supplier_purchaser",
    "monthly_trend",
    "raw_data",
]

ALL_VIEWS: list[str] = DEFAULT_VIEWS + LEGACY_DEFAULT_VIEWS + ["geography_ports"]


def resolve_views(views: list[str] | None) -> list[str]:
    """The views to build: the default when none are given or the old default set is given."""
    if not views:
        return list(DEFAULT_VIEWS)
    normalized = [v.strip().lower() for v in views if v and v.strip()]
    if set(normalized) == set(LEGACY_DEFAULT_VIEWS):
        return list(DEFAULT_VIEWS)
    return normalized or list(DEFAULT_VIEWS)


class ReportSummary(BaseModel):
    """Metadata and key metrics returned after generating an Excel workbook."""

    output_path: str
    title: str
    slice_label: str = "ALL"
    total_shipments: int
    total_value_usd: float
    total_weight_kg: float
    unique_buyers: int
    unique_suppliers: int
    statistics_rows: int = Field(0, description="Rows from trade-statistics sources: monthly totals with no companies, not shipments")
    unique_species: int = 0
    unique_hs_codes: int
    total_volume_m3: float = Field(0.0, description="Solid wood (logs, sawn timber, panels) only; veneer is not in m³")
    date_range: str
    sheets: list[str] = Field(default_factory=list)
    insights: list[str] = Field(default_factory=list, description="Top computed findings")
    ai_brief: list[str] = Field(default_factory=list, description="AI-written summary bullets, when an LLM key is set")
    ai_status: str = "not_requested"


def _safe_sheet_title(name: str, existing: set[str]) -> str:
    """Sanitize and truncate sheet title to Excel's 31-character limit while ensuring uniqueness."""
    cleaned = name.replace("/", "-").replace("\\", "-").replace("*", "").replace("?", "").replace(":", "").replace("[", "").replace("]", "").strip()
    base = cleaned[:31]
    candidate = base
    idx = 2
    while candidate in existing:
        suffix = f" ({idx})"
        candidate = base[: 31 - len(suffix)] + suffix
        idx += 1
    existing.add(candidate)
    return candidate


def _records_to_df(records: list[ShipmentRecord]) -> pd.DataFrame:
    # One name per company, however each shipment spells it ("PT. APP TIMBER" / "APP TIMBER").
    canon = companies.normalize_companies(
        {"buyers": [r.importer or "" for r in records], "suppliers": [r.exporter or "" for r in records]}
    )
    rows = []
    for r in records:
        rows.append(
            {
                "Date": r.shipment_date,
                "Month": r.shipment_date.strftime("%Y-%m") if r.shipment_date else "Unknown",
                "HS Code": r.hs_code or "Unknown",
                "Species": refine_species_by_origin(r.species or "Unspecified Timber", r.origin_country),
                "Product Description": r.product_desc,
                "Purchaser": canon["buyers"].get(r.importer or "", "Unknown"),
                "Supplier": canon["suppliers"].get(r.exporter or "", "Unknown"),
                "Purchaser (as recorded)": r.importer or "",
                "Supplier (as recorded)": r.exporter or "",
                "Origin Country": r.origin_country or "Unknown",
                "Destination Country": r.destination_country or "Unknown",
                "Origin Port": r.origin_port,
                "Destination Port": r.destination_port,
                "Quantity": r.quantity if r.quantity is not None else 0.0,
                "Unit": r.quantity_unit,
                "Weight (kg)": r.weight_kg if r.weight_kg is not None else 0.0,
                "Value (USD)": r.value_usd if r.value_usd is not None else 0.0,
                "Bill of Lading": r.bill_of_lading,
                "Data Source": source_name(r.raw.get("SID")),
                "Statistics": is_statistics(r.raw.get("SID")),
                **price_sheets.spec_columns(r),
            }
        )
    return pd.DataFrame(rows)


def _auto_fit_columns(ws: Worksheet, min_width: int = 12, max_width: int = 44) -> None:
    for col_cells in ws.columns:
        col_letter = get_column_letter(col_cells[0].column)
        max_len = 0
        for cell in col_cells:
            if cell.value is None:
                continue
            text = str(cell.value)
            max_len = max(max_len, 12 if text.startswith("=") else len(text))
        ws.column_dimensions[col_letter].width = max(min_width, min(max_width, max_len + 3))


def _style_table(
    ws: Worksheet,
    start_row: int,
    headers: list[str],
    rows: list[list],
    col_formats: dict[int, str] | None = None,
    start_col: int = 1,
    include_total_row: bool = False,
) -> int:
    """Write a styled table and return the last written row index."""
    col_formats = col_formats or {}
    for offset, h in enumerate(headers):
        cell = ws.cell(row=start_row, column=start_col + offset, value=h)
        cell.font = FONT_HEADER
        cell.fill = FILL_HEADER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = BORDER_CELL
    ws.row_dimensions[start_row].height = 24

    curr_row = start_row + 1
    for idx, row_vals in enumerate(rows):
        is_total = include_total_row and idx == len(rows) - 1
        for offset, val in enumerate(row_vals):
            cell = ws.cell(row=curr_row, column=start_col + offset, value=val)
            cell.font = FONT_BOLD if is_total else FONT_BODY
            cell.border = BORDER_CELL
            if is_total:
                cell.fill = FILL_TOTAL
            elif idx % 2 == 1:
                cell.fill = FILL_ZEBRA
            if offset in col_formats:
                cell.number_format = col_formats[offset]
                cell.alignment = Alignment(horizontal="right", vertical="center")
            else:
                cell.alignment = Alignment(horizontal="left", vertical="center")
        curr_row += 1

    return curr_row - 1


def _format_filter_subtitle(query: SearchQuery | None, generated_at: str, date_range_str: str) -> str:
    filter_bits = []
    if query:
        codes = query.all_hs_codes
        if codes:
            preview = ", ".join(codes[:5]) + (f" (+{len(codes) - 5} more)" if len(codes) > 5 else "")
            filter_bits.append(f"HS: {preview}")
        if query.product_desc:
            filter_bits.append(f"Product: {query.product_desc}")
        if query.buyer:
            filter_bits.append(f"Purchaser: {query.buyer}")
        if query.supplier:
            filter_bits.append(f"Supplier: {query.supplier}")
        origins = query.all_origin_countries
        if origins:
            preview = ", ".join(origins[:4]) + (f" (+{len(origins) - 4} more)" if len(origins) > 4 else "")
            filter_bits.append(f"Origin: {preview}")
        dests = query.all_destination_countries
        if dests:
            preview = ", ".join(dests[:4]) + (f" (+{len(dests) - 4} more)" if len(dests) > 4 else "")
            filter_bits.append(f"Purchasing: {preview}")
    subtitle = f"Generated: {generated_at}  |  Date Range: {date_range_str}"
    if filter_bits:
        subtitle += "  |  Filters: " + ", ".join(filter_bits)
    return subtitle


def _build_summary_sheet(
    ws: Worksheet,
    df: pd.DataFrame,
    title: str,
    query: SearchQuery | None,
    generated_at: str,
    date_range_str: str,
    insights: InsightReport | None = None,
) -> None:
    ws.views.sheetView[0].showGridLines = True

    ws.merge_cells("A1:G1")
    ws["A1"] = title
    ws["A1"].font = FONT_TITLE
    ws["A1"].fill = FILL_TITLE
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 34

    ws.merge_cells("A2:G2")
    ws["A2"] = _format_filter_subtitle(query, generated_at, date_range_str)
    ws["A2"].font = FONT_SUBTITLE
    ws["A2"].fill = FILL_TITLE
    ws["A2"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[2].height = 20

    ws["A4"] = "Key Performance Indicators"
    ws["A4"].font = FONT_SECTION

    total_shipments = len(df)
    total_val = float(df["Value (USD)"].sum()) if not df.empty else 0.0
    total_wt = float(df["Weight (kg)"].sum()) if not df.empty else 0.0
    uniq_buyers = _named_count(df, "Purchaser")
    uniq_suppliers = _named_count(df, "Supplier")
    stats_rows = _statistics_rows(df)
    uniq_species = int(df["Species"].nunique()) if not df.empty else 0
    uniq_hs = int(df["HS Code"].nunique()) if not df.empty else 0
    avg_val = (total_val / total_shipments) if total_shipments else 0.0
    avg_per_kg = (total_val / total_wt) if total_wt else 0.0

    kpi_rows = [
        ["Total Shipments", total_shipments],
        ["Total Trade Value (USD)", round(total_val, 2)],
        ["Average Shipment Value (USD)", round(avg_val, 2)],
        ["Total Weight (kg)", round(total_wt, 2)],
        ["Weighted Avg Price ($/kg)", round(avg_per_kg, 2)],
        ["Unique Purchasers", uniq_buyers],
        ["Unique Suppliers", uniq_suppliers],
        ["Unique Species", uniq_species],
        ["Unique HS Codes", uniq_hs],
    ]
    if stats_rows:
        kpi_rows[0] = ["Total Shipments", total_shipments - stats_rows]
        kpi_rows.insert(1, ["Trade-statistics rows (monthly totals, no company names)", stats_rows])
    _style_table(ws, start_row=5, headers=["Metric", "Value"], rows=kpi_rows)
    formats = [FMT_INT, FMT_USD, FMT_USD, FMT_INT, FMT_USD, FMT_INT, FMT_INT, FMT_INT, FMT_INT]
    for offset, fmt in enumerate(formats):
        cell = ws.cell(row=6 + offset, column=2)
        cell.number_format = fmt
        cell.alignment = Alignment(horizontal="right", vertical="center")

    ws["A16"] = "Top 10 Purchasers by Total $ (USD)"
    ws["A16"].font = FONT_SECTION

    if not df.empty:
        buyers = (
            df.groupby("Purchaser", as_index=False)
            .agg(Shipments=("HS Code", "count"), Value_USD=("Value (USD)", "sum"), Weight_kg=("Weight (kg)", "sum"))
            .sort_values(["Value_USD", "Shipments"], ascending=False)
            .head(10)
        )
        buyer_rows = [
            [row["Purchaser"], int(row["Shipments"]), round(float(row["Value_USD"]), 2), round(float(row["Weight_kg"]), 2)]
            for _, row in buyers.iterrows()
        ]
        end_row = _style_table(
            ws,
            start_row=17,
            headers=["Purchaser", "Shipments", "Total $ (USD)", "Weight (kg)"],
            rows=buyer_rows,
            col_formats={1: FMT_INT, 2: FMT_USD, 3: FMT_INT},
        )
        if len(buyer_rows) > 0:
            chart = BarChart()
            chart.type = "col"
            chart.style = 10
            chart.title = "Top Purchasers by Total $ (USD)"
            chart.y_axis.title = "Total $ (USD)"
            chart.x_axis.title = "Purchaser"
            data_ref = Reference(ws, min_col=3, min_row=17, max_row=end_row)
            cats_ref = Reference(ws, min_col=1, min_row=18, max_row=end_row)
            chart.add_data(data_ref, titles_from_data=True)
            chart.set_categories(cats_ref)
            chart.legend = None
            chart.width = 16
            chart.height = 10
            ws.add_chart(chart, "D4")

    _auto_fit_columns(ws)

    if insights is not None:
        bullets = (insights.brief.summary if insights.brief and insights.brief.summary else insights.headlines(6))
        row = max(ws.max_row + 2, 30)
        label = "Key Insights (AI)" if insights.brief and insights.brief.summary else "Key Insights"
        ws.cell(row=row, column=1, value=label).font = FONT_SECTION
        for text in bullets:
            row += 1
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=8)
            cell = ws.cell(row=row, column=1, value=f"•  {text}")
            cell.font = FONT_BODY
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            ws.row_dimensions[row].height = _wrapped_height(text, 150)
        ws.cell(row=row + 2, column=1, value="See the 'AI Insights' sheet for all findings and supporting tables.").font = Font(
            name="Calibri", size=9, italic=True, color="6B7280"
        )


TONE_FILLS = {
    "positive": PatternFill(start_color="E6F4EA", end_color="E6F4EA", fill_type="solid"),
    "negative": PatternFill(start_color="FCE8E6", end_color="FCE8E6", fill_type="solid"),
    "warning": PatternFill(start_color="FEF3E2", end_color="FEF3E2", fill_type="solid"),
    "neutral": PatternFill(start_color="EEF2F7", end_color="EEF2F7", fill_type="solid"),
}
TONE_LABELS = {"positive": "Opportunity", "negative": "Decline", "warning": "Watch", "neutral": "Info"}

INSIGHT_TABLES: list[tuple[str, str]] = [
    ("purchaser_movers", "Biggest purchaser movers (recent half vs earlier half)"),
    ("new_purchasers", "New purchasers (no shipments in the earlier half)"),
    ("lapsed_purchasers", "Purchasers gone quiet (no shipments in the recent half)"),
    ("supplier_dependence", "Purchasers buying ≥80% from one supplier"),
    ("price_by_species", "Price by species ($/kg, shipments with weight)"),
    ("price_outliers", "Price outliers (over 3× from the species median)"),
    ("top_lanes", "Top origin → destination lanes"),
]


def _wrapped_height(text: str, chars_per_line: int) -> float:
    lines = max(1, math.ceil(len(text) / chars_per_line))
    return 15 * lines + 3


def _format_for_header(header: str) -> str | None:
    h = header.lower()
    if "share" in h:
        return FMT_PCT
    if "$/kg" in h:
        return "#,##0.00"
    if "$" in h:
        return FMT_USD
    if "shipments" in h or "used" in h:
        return FMT_INT
    return None


def _build_insights_sheet(ws: Worksheet, ins: InsightReport, title: str) -> None:
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 34
    for col in "BCDEFGH":
        ws.column_dimensions[col].width = 18

    ws.merge_cells("A1:H1")
    ws["A1"] = f"AI Insights — {title}"
    ws["A1"].font = FONT_TITLE
    ws["A1"].fill = FILL_TITLE
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 34

    if ins.brief:
        writer = {
            "host": "Antigravity's model",
            "agy": "Antigravity (agy CLI)",
            "agent": "the Antigravity agent",
        }.get(ins.brief.provider, f"{ins.brief.provider} ({ins.brief.model})")
        note = f"AI brief written by {writer} from the computed findings below. Verify before acting."
    elif ins.brief_status == "pending_agent":
        note = "Computed findings. AI brief not written yet: ask the Antigravity agent to \"write the AI brief\" for this report."
    else:
        note = "Computed findings."
    ws.merge_cells("A2:H2")
    ws["A2"] = note
    ws["A2"].font = FONT_SUBTITLE
    ws["A2"].fill = FILL_TITLE
    ws["A2"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[2].height = 20

    row = 4
    if ins.brief:
        for heading, items in (
            ("Summary", ins.brief.summary),
            ("Opportunities", ins.brief.opportunities),
            ("Risks", ins.brief.risks),
            ("Recommended actions", ins.brief.actions),
        ):
            if not items:
                continue
            ws.cell(row=row, column=1, value=heading).font = FONT_SECTION
            for idx, text in enumerate(items):
                ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=8)
                cell = ws.cell(row=row, column=2, value=f"{idx + 1}. {text}" if heading == "Recommended actions" else f"•  {text}")
                cell.font = FONT_BODY
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                ws.row_dimensions[row].height = _wrapped_height(text, 120)
                row += 1
            row += 1

    ws.cell(row=row, column=1, value="Key findings").font = FONT_SECTION
    row += 1
    for col, header in ((1, "Category"), (2, "Finding"), (6, "Why it matters / detail")):
        cell = ws.cell(row=row, column=col, value=header)
        cell.font = FONT_HEADER
        cell.fill = FILL_HEADER
    ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=5)
    ws.merge_cells(start_row=row, start_column=6, end_row=row, end_column=8)
    for col in range(1, 9):
        ws.cell(row=row, column=col).fill = FILL_HEADER
    row += 1
    for f in ins.findings:
        cat = ws.cell(row=row, column=1, value=f"{f.category} · {TONE_LABELS.get(f.tone, '')}")
        cat.font = FONT_BOLD
        cat.fill = TONE_FILLS.get(f.tone, TONE_FILLS["neutral"])
        cat.alignment = Alignment(vertical="top", wrap_text=True)
        ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=5)
        head = ws.cell(row=row, column=2, value=f.headline)
        head.font = FONT_BODY
        head.alignment = Alignment(wrap_text=True, vertical="top")
        ws.merge_cells(start_row=row, start_column=6, end_row=row, end_column=8)
        det = ws.cell(row=row, column=6, value=f.detail)
        det.font = Font(name="Calibri", size=9, color="4B5563")
        det.alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[row].height = max(_wrapped_height(f.headline, 68), _wrapped_height(f.detail, 52))
        for col in range(1, 9):
            ws.cell(row=row, column=col).border = BORDER_CELL
        row += 1

    for key, heading in INSIGHT_TABLES:
        data = ins.tables.get(key) or []
        if not data:
            continue
        row += 2
        ws.cell(row=row, column=1, value=heading).font = FONT_SECTION
        headers = list(data[0].keys())
        formats = {i: f for i, h in enumerate(headers) if (f := _format_for_header(h))}
        row = _style_table(ws, start_row=row + 1, headers=headers, rows=[[d.get(h) for h in headers] for d in data], col_formats=formats)

    ws.freeze_panes = "A3"


def _build_pair_breakdown_sheet(
    ws: Worksheet,
    df: pd.DataFrame,
    primary_col: str,
    secondary_col: str,
    heading: str,
    chart_title: str | None = None,
) -> None:
    """Build a 2-dimension Total$ breakdown sheet (Purchaser x Supplier, Purchaser x Species, Supplier x Purchaser)."""
    ws["A1"] = heading
    ws["A1"].font = FONT_SECTION

    if df.empty:
        ws["A3"] = "No shipment records available."
        return

    grouped = (
        df.groupby([primary_col, secondary_col], as_index=False)
        .agg(
            Value_USD=("Value (USD)", "sum"),
            Shipments=("HS Code", "count"),
            Weight_kg=("Weight (kg)", "sum"),
        )
    )
    # Sort by primary group total descending, then pair value descending
    primary_totals = grouped.groupby(primary_col)["Value_USD"].transform("sum")
    grouped = grouped.assign(_primary_total=primary_totals).sort_values(
        ["_primary_total", primary_col, "Value_USD"],
        ascending=[False, True, False],
    )

    total_row_idx = 3 + len(grouped) + 1
    rows = []
    for row_idx, (_, r) in enumerate(grouped.iterrows(), start=4):
        val = round(float(r["Value_USD"]), 2)
        wt = round(float(r["Weight_kg"]), 2)
        rows.append(
            [
                r[primary_col],
                r[secondary_col],
                val,
                f"=IF($C${total_row_idx}>0,C{row_idx}/$C${total_row_idx},0)",
                int(r["Shipments"]),
                wt,
                f"=IF(F{row_idx}>0,C{row_idx}/F{row_idx},0)",
            ]
        )

    rows.append(
        [
            "Total",
            "",
            f"=SUM(C4:C{total_row_idx - 1})",
            f"=SUM(D4:D{total_row_idx - 1})",
            f"=SUM(E4:E{total_row_idx - 1})",
            f"=SUM(F4:F{total_row_idx - 1})",
            f"=IF(F{total_row_idx}>0,C{total_row_idx}/F{total_row_idx},0)",
        ]
    )

    last_row = _style_table(
        ws,
        start_row=3,
        headers=[primary_col, secondary_col, "Total $ (USD)", "Share %", "Shipments", "Weight (kg)", "Avg $/kg"],
        rows=rows,
        col_formats={2: FMT_USD, 3: FMT_PCT, 4: FMT_INT, 5: FMT_INT, 6: FMT_USD},
        include_total_row=True,
    )

    ws.freeze_panes = "A4"
    ws.auto_filter.ref = f"A3:G{max(last_row - 1, 3)}"

    if chart_title and len(grouped) > 0:
        # Build a compact species/secondary summary chart when helpful
        top_sec = (
            df.groupby(secondary_col, as_index=False)["Value (USD)"]
            .sum()
            .sort_values("Value (USD)", ascending=False)
            .head(10)
        )
        sec_rows = [[r[secondary_col], round(float(r["Value (USD)"]), 2)] for _, r in top_sec.iterrows()]
        sec_end = _style_table(
            ws,
            start_row=3,
            start_col=9,
            headers=[secondary_col, "Total $ (USD)"],
            rows=sec_rows,
            col_formats={1: FMT_USD},
        )
        chart = BarChart()
        chart.type = "bar"
        chart.style = 11
        chart.title = chart_title
        chart.x_axis.title = "Total $ (USD)"
        data_ref = Reference(ws, min_col=10, min_row=3, max_row=sec_end)
        cats_ref = Reference(ws, min_col=9, min_row=4, max_row=sec_end)
        chart.add_data(data_ref, titles_from_data=True)
        chart.set_categories(cats_ref)
        chart.legend = None
        chart.width = 15
        chart.height = 10
        ws.add_chart(chart, f"I{sec_end + 2}")

    _auto_fit_columns(ws)


def _build_monthly_trend_sheet(ws: Worksheet, df: pd.DataFrame) -> None:
    ws["A1"] = "Monthly Shipment & Trade Value Trend"
    ws["A1"].font = FONT_SECTION

    if df.empty:
        ws["A3"] = "No shipment records available."
        return

    monthly = (
        df.groupby("Month", as_index=False)
        .agg(Shipments=("HS Code", "count"), Value_USD=("Value (USD)", "sum"), Weight_kg=("Weight (kg)", "sum"))
        .sort_values("Month")
    )
    rows = []
    for _, row in monthly.iterrows():
        ships = int(row["Shipments"])
        val = round(float(row["Value_USD"]), 2)
        wt = round(float(row["Weight (kg"]), 2) if "Weight (kg" in row else round(float(row["Weight_kg"]), 2)
        avg = round(val / ships, 2) if ships else 0.0
        rows.append([row["Month"], ships, val, wt, avg])

    total_row_idx = 3 + len(rows) + 1
    rows.append(
        [
            "Total",
            f"=SUM(B4:B{total_row_idx - 1})",
            f"=SUM(C4:C{total_row_idx - 1})",
            f"=SUM(D4:D{total_row_idx - 1})",
            f"=IF(B{total_row_idx}>0,C{total_row_idx}/B{total_row_idx},0)",
        ]
    )

    last_row = _style_table(
        ws,
        start_row=3,
        headers=["Month", "Shipments", "Total $ (USD)", "Weight (kg)", "Avg Value / Shipment"],
        rows=rows,
        col_formats={1: FMT_INT, 2: FMT_USD, 3: FMT_INT, 4: FMT_USD},
        include_total_row=True,
    )

    data_end_row = last_row - 1
    if data_end_row >= 4:
        chart = LineChart()
        chart.style = 12
        chart.title = "Monthly Trade Value (USD)"
        chart.y_axis.title = "Total $ (USD)"
        chart.x_axis.title = "Month"
        data_ref = Reference(ws, min_col=3, min_row=3, max_row=data_end_row)
        cats_ref = Reference(ws, min_col=1, min_row=4, max_row=data_end_row)
        chart.add_data(data_ref, titles_from_data=True)
        chart.set_categories(cats_ref)
        chart.width = 18
        chart.height = 10
        ws.add_chart(chart, "G3")

    ws.freeze_panes = "A4"
    _auto_fit_columns(ws)


def _build_geography_sheet(ws: Worksheet, df: pd.DataFrame, top_n: int) -> None:
    if df.empty:
        ws["A1"] = "No shipment records available."
        return

    ws["A1"] = "Origin Country Breakdown"
    ws["A1"].font = FONT_SECTION
    origin = (
        df.groupby("Origin Country", as_index=False)
        .agg(Shipments=("HS Code", "count"), Value_USD=("Value (USD)", "sum"), Weight_kg=("Weight (kg)", "sum"))
        .sort_values(["Value_USD", "Shipments"], ascending=False)
        .head(top_n)
    )
    origin_rows = [
        [r["Origin Country"], int(r["Shipments"]), round(float(r["Value_USD"]), 2), round(float(r["Weight_kg"]), 2)]
        for _, r in origin.iterrows()
    ]
    end_origin = _style_table(
        ws,
        start_row=3,
        headers=["Origin Country", "Shipments", "Total $ (USD)", "Weight (kg)"],
        rows=origin_rows,
        col_formats={1: FMT_INT, 2: FMT_USD, 3: FMT_INT},
    )

    dest_title = end_origin + 3
    ws.cell(row=dest_title, column=1, value="Purchasing Country Breakdown").font = FONT_SECTION
    dest = (
        df.groupby("Destination Country", as_index=False)
        .agg(Shipments=("HS Code", "count"), Value_USD=("Value (USD)", "sum"), Weight_kg=("Weight (kg)", "sum"))
        .sort_values(["Value_USD", "Shipments"], ascending=False)
        .head(top_n)
    )
    dest_rows = [
        [r["Destination Country"], int(r["Shipments"]), round(float(r["Value_USD"]), 2), round(float(r["Weight_kg"]), 2)]
        for _, r in dest.iterrows()
    ]
    _style_table(
        ws,
        start_row=dest_title + 2,
        headers=["Purchasing Country", "Shipments", "Total $ (USD)", "Weight (kg)"],
        rows=dest_rows,
        col_formats={1: FMT_INT, 2: FMT_USD, 3: FMT_INT},
    )

    ws.freeze_panes = "A4"
    _auto_fit_columns(ws)


def _build_raw_data_sheet(ws: Worksheet, df: pd.DataFrame) -> None:
    headers = [
        "Date",
        "HS Code",
        "Species",
        "Product Description",
        "Purchaser",
        "Supplier",
        "Origin Country",
        "Destination Country",
        "Origin Port",
        "Destination Port",
        "Quantity",
        "Unit",
        "Weight (kg)",
        "Value (USD)",
        "Bill of Lading",
        "Data Source",
    ]
    rows = [[row[h] for h in headers] for _, row in df.iterrows()]
    last_row = _style_table(
        ws,
        start_row=1,
        headers=headers,
        rows=rows,
        col_formats={0: FMT_DATE, 10: FMT_INT, 12: FMT_INT, 13: FMT_USD},
    )
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(last_row, 1)}"
    _auto_fit_columns(ws)


def _append_views_to_workbook(
    wb: Workbook,
    df: pd.DataFrame,
    title: str,
    query: SearchQuery | None,
    generated_at: str,
    date_range_str: str,
    views: list[str],
    top_n: int,
    tab_prefix: str = "",
    existing_names: set[str] | None = None,
    reuse_active: bool = False,
    insights: InsightReport | None = None,
) -> None:
    names = existing_names if existing_names is not None else set()
    used_active = not reuse_active

    def _next_sheet(base_name: str) -> Worksheet:
        nonlocal used_active
        full_name = f"{tab_prefix}{base_name}" if tab_prefix else base_name
        safe = _safe_sheet_title(full_name, names)
        if not used_active:
            ws = wb.active
            ws.title = safe
            used_active = True
            return ws
        return wb.create_sheet(title=safe)

    normalized = resolve_views(views)
    # A sheet per customer or supplier would only say "Unknown" when the data names no companies
    # (national trade statistics, several customs sources).
    if not df.empty and not _named_count(df, "Purchaser"):
        normalized = [v for v in normalized if v != "by_customer"]
    if not df.empty and not _named_count(df, "Supplier"):
        normalized = [v for v in normalized if v != "by_supplier"]
    if insights is not None and not {"executive_summary", "summary"} & set(normalized):
        _build_insights_sheet(_next_sheet("AI Insights"), insights, title)

    subtitle = _format_filter_subtitle(query, generated_at, date_range_str)
    family_done = False
    for v in normalized:
        if v == "summary":
            ws = _next_sheet("Summary")
            price_sheets.build_summary(ws, df, title, subtitle, insights, date_range=date_range_str)
            price_sheets.style_tab(ws)
            if insights is not None:
                _build_insights_sheet(_next_sheet("AI Insights"), insights, title)
        elif v in price_sheets.FAMILY_VIEWS:
            # All per-product sheets are built together, at the first of them, product by product.
            if not family_done:
                family_views = [x for x in normalized if x in price_sheets.FAMILY_VIEWS]
                price_sheets.build_family_views(df, family_views, _next_sheet, title, subtitle, date_range_str)
                family_done = True
        elif v == "shipments":
            price_sheets.build_shipments(_next_sheet("Shipments"), df)
        elif v == "executive_summary":
            _build_summary_sheet(_next_sheet("Executive Summary"), df, title, query, generated_at, date_range_str, insights)
            if insights is not None:
                _build_insights_sheet(_next_sheet("AI Insights"), insights, title)
        elif v == "purchaser_supplier":
            _build_pair_breakdown_sheet(
                _next_sheet("Purchaser x Supplier"),
                df,
                primary_col="Purchaser",
                secondary_col="Supplier",
                heading=f"{title} — Purchaser × Supplier (Total $)",
            )
        elif v == "purchaser_species":
            _build_pair_breakdown_sheet(
                _next_sheet("Purchaser x Species"),
                df,
                primary_col="Purchaser",
                secondary_col="Species",
                heading=f"{title} — Purchaser × Species (Total $)",
                chart_title="Top Species by Total $ (USD)",
            )
        elif v == "supplier_purchaser":
            _build_pair_breakdown_sheet(
                _next_sheet("Supplier x Purchaser"),
                df,
                primary_col="Supplier",
                secondary_col="Purchaser",
                heading=f"{title} — Supplier × Purchaser (Total $)",
            )
        elif v == "monthly_trend":
            _build_monthly_trend_sheet(_next_sheet("Monthly Trend"), df)
        elif v == "geography_ports":
            _build_geography_sheet(_next_sheet("Geography & Ports"), df, top_n=top_n)
        elif v == "raw_data":
            _build_raw_data_sheet(_next_sheet("Raw Data"), df)


def _compute_date_range(records: list[ShipmentRecord], query: SearchQuery | None) -> str:
    valid_dates = [r.shipment_date for r in records if r.shipment_date is not None]
    if valid_dates:
        return f"{min(valid_dates).isoformat()} to {max(valid_dates).isoformat()}"
    if query and (query.start_date or query.end_date):
        return f"{query.start_date or '?'} to {query.end_date or '?'}"
    return "Unspecified"


def build_excel_report(
    records: list[ShipmentRecord],
    output_path: Path,
    title: str = "GlobalWits Trade Intelligence Report",
    query: SearchQuery | None = None,
    top_n: int = 25,
    output_views: list[str] | None = None,
    slice_label: str = "ALL",
    insights: InsightReport | None = None,
) -> ReportSummary:
    """Create a multi-sheet formatted Excel workbook with configurable views, formulas, and charts."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    df = _records_to_df(records)
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    date_range_str = _compute_date_range(records, query)
    views = resolve_views(output_views)

    wb = Workbook()
    _append_views_to_workbook(
        wb=wb,
        df=df,
        title=title,
        query=query,
        generated_at=generated_at,
        date_range_str=date_range_str,
        views=views,
        top_n=top_n,
        reuse_active=True,
        insights=insights,
    )
    wb.save(str(output_path))

    return ReportSummary(
        output_path=str(output_path.resolve()),
        title=title,
        slice_label=slice_label,
        total_shipments=len(records),
        total_value_usd=round(float(df["Value (USD)"].sum()) if not df.empty else 0.0, 2),
        total_weight_kg=round(float(df["Weight (kg)"].sum()) if not df.empty else 0.0, 2),
        unique_buyers=_named_count(df, "Purchaser"),
        unique_suppliers=_named_count(df, "Supplier"),
        statistics_rows=_statistics_rows(df),
        unique_species=int(df["Species"].nunique()) if not df.empty else 0,
        unique_hs_codes=int(df["HS Code"].nunique()) if not df.empty else 0,
        **_volume_summary_fields(df),
        date_range=date_range_str,
        sheets=list(wb.sheetnames),
        **_insight_summary_fields(insights),
    )


def _named_count(df: pd.DataFrame, col: str) -> int:
    """Companies with a name: trade statistics and many customs sources record none ("Unknown")."""
    return int(df.loc[~df[col].isin(("Unknown", "")), col].nunique()) if not df.empty else 0


def _statistics_rows(df: pd.DataFrame) -> int:
    return int(df["Statistics"].sum()) if not df.empty and "Statistics" in df else 0


def _volume_summary_fields(df: pd.DataFrame) -> dict:
    return {"total_volume_m3": round(float(price_sheets.report_totals(df)["volume"]), 2)}


def _insight_summary_fields(insights: InsightReport | None) -> dict:
    if insights is None:
        return {}
    return {
        "insights": insights.headlines(6),
        "ai_brief": list(insights.brief.summary) if insights.brief else [],
        "ai_status": insights.brief_status,
    }


def build_multi_slice_workbook(
    slices: list[tuple[str, list[ShipmentRecord], SearchQuery | None]],
    output_path: Path,
    title: str = "GlobalWits Trade Intelligence Report",
    top_n: int = 25,
    output_views: list[str] | None = None,
    insights_by_slice: dict[str, InsightReport] | None = None,
) -> ReportSummary:
    """Combine multiple country slices (e.g. ID, MY, TH, VN) into one workbook with prefixed tabs."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    views = resolve_views(output_views)

    all_records = [r for _, recs, _ in slices for r in recs]
    all_df = _records_to_df(all_records)
    date_range_str = _compute_date_range(all_records, slices[0][2] if slices else None)

    wb = Workbook()
    existing_names: set[str] = set()
    for idx, (label, recs, query) in enumerate(slices):
        df = _records_to_df(recs)
        _append_views_to_workbook(
            wb=wb,
            df=df,
            title=f"{title} ({label})",
            query=query,
            generated_at=generated_at,
            date_range_str=_compute_date_range(recs, query),
            views=views,
            top_n=top_n,
            tab_prefix=f"{label} - ",
            existing_names=existing_names,
            reuse_active=(idx == 0),
            insights=(insights_by_slice or {}).get(label),
        )
    wb.save(str(output_path))

    return ReportSummary(
        output_path=str(output_path.resolve()),
        title=title,
        slice_label=",".join(label for label, _, _ in slices),
        insights=[f"{label}: {h}" for label, ins in (insights_by_slice or {}).items() for h in ins.headlines(2)],
        ai_brief=[f"{label}: {b}" for label, ins in (insights_by_slice or {}).items() if ins.brief for b in ins.brief.summary[:2]],
        ai_status=next(iter({ins.brief_status for ins in (insights_by_slice or {}).values()}), "not_requested"),
        total_shipments=len(all_records),
        total_value_usd=round(float(all_df["Value (USD)"].sum()) if not all_df.empty else 0.0, 2),
        total_weight_kg=round(float(all_df["Weight (kg)"].sum()) if not all_df.empty else 0.0, 2),
        unique_buyers=_named_count(all_df, "Purchaser"),
        unique_suppliers=_named_count(all_df, "Supplier"),
        statistics_rows=_statistics_rows(all_df),
        unique_species=int(all_df["Species"].nunique()) if not all_df.empty else 0,
        unique_hs_codes=int(all_df["HS Code"].nunique()) if not all_df.empty else 0,
        **_volume_summary_fields(all_df),
        date_range=date_range_str,
        sheets=list(wb.sheetnames),
    )
