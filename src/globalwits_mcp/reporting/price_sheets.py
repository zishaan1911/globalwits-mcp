"""The simple, price-per-m³ report layout: Summary, By Customer, By Supplier, By Species, Monthly, Shipments.

Every sheet answers one question and leads with the figure buyers review: the price per cubic
metre. Customer and supplier sheets work like a collapsible pivot (group rows with totals, detail
rows underneath) so a reader can scan the totals, then open a customer to see what they bought.

Price per m³ is the value divided by the volume over the shipments whose volume is known. Where
the volume had to be estimated from weight, the price is shown in grey italics and the "Volume
from" column says so.
"""

from __future__ import annotations

from datetime import date
import math

import pandas as pd
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.filters import FilterColumn
from openpyxl.worksheet.worksheet import Worksheet

from globalwits_mcp.reporting import specs
from globalwits_mcp.reporting.theme import (
    ALIGN_CENTER,
    ALIGN_LEFT,
    ALIGN_RIGHT,
    BORDER_CELL,
    BORDER_KPI,
    FILL_GROUP,
    FILL_HEADER,
    FILL_SOFT,
    FILL_TITLE,
    FILL_TOTAL,
    FILL_ZEBRA,
    FMT_DATE,
    FMT_INT,
    FMT_M3,
    FMT_USD,
    FMT_USD0,
    FONT_BODY,
    FONT_BOLD,
    FONT_ESTIMATE,
    FONT_GROUP,
    FONT_HEADER,
    FONT_KPI,
    FONT_KPI_LABEL,
    FONT_NOTE,
    FONT_REPEAT,
    FONT_SECTION,
    FONT_SUBTITLE,
    FONT_TITLE,
)

# Short labels for the "Volume from" column.
SOURCE_LABELS = {
    specs.BASIS_DECLARED: "Declared m³",
    specs.BASIS_DESCRIPTION: "m³ in description",
    specs.BASIS_DIMENSIONS: "Size × pieces",
    specs.BASIS_AREA: "m² × thickness",
    specs.BASIS_ESTIMATED: "Estimated from weight",
    "": "Unknown",
}
SOURCE_CHECK = "Check: price looks wrong"

PRICE_HEADER = "Price (USD/m³)"
VALUE_HEADER = "Total (USD)"
VOLUME_HEADER = "Volume (m³)"

HOW_TO_READ = [
    "Price (USD/m³) = shipment value ÷ volume. It is the main figure to compare customers, suppliers and specs.",
    "Volume comes from the declared quantity when it is in m³, else from the m³ written in the goods description, "
    "else from the piece size × number of pieces (or m² × thickness), else it is estimated from the net weight (shown in grey italics: treat as indicative).",
    "Grade and thickness are read from the customs description; blank means the description does not state them.",
    "On the By Customer and By Supplier sheets, click the [-] / [+] buttons at the left (or the 1 / 2 above them) "
    "to collapse to totals or open the detail.",
]


# ---------------------------------------------------------------------------
# Data preparation
# ---------------------------------------------------------------------------


def spec_columns(record) -> dict:
    """Extra per-shipment columns: product spec, volume, price per m³ and the declared unit price."""
    spec = specs.spec_for(record)
    value = float(record.value_usd or 0.0)
    volume = spec.volume_m3
    price = value / volume if volume and value else None
    check = False
    if price is not None:
        lo, hi = specs.PLAUSIBLE_PRICE_M3
        if not lo <= price <= hi:
            price, check = None, True
    qty = float(record.quantity or 0.0)
    unit = (record.quantity_unit or "").strip().upper()
    return {
        "Product": spec.product,
        "Grade": spec.grade,
        "Thickness": spec.thickness,
        VOLUME_HEADER: volume if volume else math.nan,
        "Volume source": SOURCE_CHECK if check else SOURCE_LABELS.get(spec.volume_basis, "Unknown"),
        PRICE_HEADER: price if price is not None else math.nan,
        "Unit Price (USD)": value / qty if qty and value else math.nan,
        "Unit Price Unit": unit,
    }


def _source_label(sources: pd.Series) -> str:
    seen = [s for s in dict.fromkeys(sources) if s]
    if not seen:
        return "Unknown"
    if len(seen) == 1:
        return seen[0]
    if SOURCE_CHECK in seen:
        return "Mixed (some to check)"
    if SOURCE_LABELS[specs.BASIS_ESTIMATED] in seen:
        return "Mixed (part estimated)"
    return "Declared / description"


def _is_estimated(source: str) -> bool:
    return "estimated" in source.lower() or source == "Unknown" or "check" in source.lower()


def _unit_price_text(group: pd.DataFrame) -> str:
    units = [u for u in group["Unit Price Unit"].unique() if u]
    if len(units) != 1:
        return "mixed units" if units else ""
    qty = group["Quantity"].sum()
    value = group["Value (USD)"].sum()
    if not qty or not value:
        return ""
    return f"${value / qty:,.2f} / {units[0]}"


def _aggregate(group: pd.DataFrame) -> dict:
    """Totals and the volume-weighted price for a set of shipments."""
    priced = group[group[PRICE_HEADER].notna()]
    vol_priced = float(priced[VOLUME_HEADER].sum())
    price = float(priced["Value (USD)"].sum()) / vol_priced if vol_priced else None
    per_shipment = priced[PRICE_HEADER]
    return {
        "shipments": int(len(group)),
        "volume": float(group[VOLUME_HEADER].sum(skipna=True)) or None,
        "value": float(group["Value (USD)"].sum()),
        "price": price,
        "low": float(per_shipment.min()) if len(per_shipment) else None,
        "high": float(per_shipment.max()) if len(per_shipment) else None,
        "source": _source_label(group["Volume source"]),
        "unit_price": _unit_price_text(group),
    }


def report_totals(df: pd.DataFrame) -> dict:
    if df.empty:
        return {"volume": 0.0, "price": None}
    agg = _aggregate(df)
    return {"volume": agg["volume"] or 0.0, "price": agg["price"]}


# ---------------------------------------------------------------------------
# Cell helpers
# ---------------------------------------------------------------------------


def _banner(ws: Worksheet, title: str, subtitle: str, width: int) -> None:
    last = get_column_letter(width)
    ws.merge_cells(f"A1:{last}1")
    ws["A1"] = title
    ws["A1"].font = FONT_TITLE
    ws["A1"].fill = FILL_TITLE
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 32
    ws.merge_cells(f"A2:{last}2")
    ws["A2"] = subtitle
    ws["A2"].font = FONT_SUBTITLE
    ws["A2"].fill = FILL_TITLE
    ws["A2"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[2].height = 20


def _header_row(ws: Worksheet, row: int, headers: list[str], start_col: int = 1) -> None:
    for offset, text in enumerate(headers):
        cell = ws.cell(row=row, column=start_col + offset, value=text)
        cell.font = FONT_HEADER
        cell.fill = FILL_HEADER
        cell.alignment = ALIGN_CENTER
        cell.border = BORDER_CELL
    ws.row_dimensions[row].height = 30


def _put(ws: Worksheet, row: int, col: int, value, fmt: str | None = None, font=FONT_BODY, fill=None):
    if isinstance(value, float) and math.isnan(value):
        value = None
    cell = ws.cell(row=row, column=col, value=value)
    cell.font = font
    cell.border = BORDER_CELL
    if fill is not None:
        cell.fill = fill
    if fmt:
        cell.number_format = fmt
        cell.alignment = ALIGN_RIGHT
    else:
        cell.alignment = ALIGN_LEFT
    return cell


def _widths(ws: Worksheet, widths: list[float], start_col: int = 1) -> None:
    for offset, width in enumerate(widths):
        ws.column_dimensions[get_column_letter(start_col + offset)].width = width


def _empty(ws: Worksheet, row: int) -> None:
    ws.cell(row=row, column=1, value="No shipment records for this report.").font = FONT_NOTE


def _ranked(df: pd.DataFrame, col: str) -> list[tuple[str, pd.DataFrame]]:
    """Groups by value, largest first, with an "Unknown" name always last."""
    return sorted(
        df.groupby(col),
        key=lambda x: (str(x[0]).strip().lower() in ("unknown", ""), -float(x[1]["Value (USD)"].sum())),
    )


def _month_label(ym: str) -> str:
    try:
        return date(int(ym[:4]), int(ym[5:7]), 1).strftime("%b %Y")
    except (ValueError, TypeError):
        return ym


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


def build_summary(ws: Worksheet, df: pd.DataFrame, title: str, subtitle: str, insights=None) -> None:
    ws.sheet_view.showGridLines = False
    _widths(ws, [34, 16, 16, 18, 16, 3, 28, 16, 16, 16])
    _banner(ws, title, subtitle, 10)

    total = _aggregate(df) if not df.empty else None
    kpis = [
        ("Shipments", len(df), FMT_INT),
        ("Total value (USD)", total["value"] if total else 0.0, FMT_USD0),
        ("Volume (m³)", total["volume"] if total else 0.0, FMT_INT),
        ("Average price (USD/m³)", total["price"] if total else None, FMT_USD0),
        ("Customers", int(df["Purchaser"].nunique()) if not df.empty else 0, FMT_INT),
        ("Suppliers", int(df["Supplier"].nunique()) if not df.empty else 0, FMT_INT),
    ]
    # Two rows of three big figures.
    for idx, (label, value, fmt) in enumerate(kpis):
        row = 4 + (idx // 3) * 3
        col = (1, 2, 4)[idx % 3]
        if col > 1:  # columns B:C and D:E share one big figure each
            ws.merge_cells(start_row=row + 1, start_column=col, end_row=row + 1, end_column=col + 1)
        label_cell = ws.cell(row=row, column=col, value=label)
        label_cell.font = FONT_KPI_LABEL
        value_cell = ws.cell(row=row + 1, column=col, value=value)
        value_cell.font = FONT_KPI
        value_cell.number_format = fmt
        value_cell.alignment = Alignment(horizontal="left", vertical="center")
        value_cell.border = BORDER_KPI
        ws.row_dimensions[row + 1].height = 28

    row = 11
    ws.cell(row=row, column=1, value="How to read this report").font = FONT_SECTION
    for text in HOW_TO_READ:
        row += 1
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=10)
        cell = ws.cell(row=row, column=1, value=f"•  {text}")
        cell.font = FONT_BODY
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[row].height = 15 * max(1, math.ceil(len(text) / 175)) + 3

    if df.empty:
        _empty(ws, row + 2)
        return

    row += 2
    top_start = row
    ws.cell(row=row, column=1, value="Top customers").font = FONT_SECTION
    headers = ["Customer", "Shipments", VOLUME_HEADER, VALUE_HEADER, PRICE_HEADER]
    _header_row(ws, row + 1, headers)
    customers = sorted(
        ((name, _aggregate(g)) for name, g in df.groupby("Purchaser")), key=lambda x: -x[1]["value"]
    )[:10]
    r = row + 2
    for idx, (name, agg) in enumerate(customers):
        fill = FILL_ZEBRA if idx % 2 else None
        est = _is_estimated(agg["source"])
        _put(ws, r, 1, name, fill=fill)
        _put(ws, r, 2, agg["shipments"], FMT_INT, fill=fill)
        _put(ws, r, 3, agg["volume"], FMT_M3, fill=fill)
        _put(ws, r, 4, agg["value"], FMT_USD0, fill=fill)
        _put(ws, r, 5, agg["price"], FMT_USD0, font=FONT_ESTIMATE if est else FONT_BOLD, fill=fill)
        r += 1

    # Price by species, beside the customers.
    ws.cell(row=top_start, column=7, value="Price by species").font = FONT_SECTION
    _header_row(ws, top_start + 1, ["Species", VOLUME_HEADER, VALUE_HEADER, PRICE_HEADER], start_col=7)
    species = sorted(
        ((name, _aggregate(g)) for name, g in df.groupby("Species")), key=lambda x: -x[1]["value"]
    )[:12]
    sr = top_start + 2
    for idx, (name, agg) in enumerate(species):
        fill = FILL_ZEBRA if idx % 2 else None
        est = _is_estimated(agg["source"])
        _put(ws, sr, 7, name, fill=fill)
        _put(ws, sr, 8, agg["volume"], FMT_M3, fill=fill)
        _put(ws, sr, 9, agg["value"], FMT_USD0, fill=fill)
        _put(ws, sr, 10, agg["price"], FMT_USD0, font=FONT_ESTIMATE if est else FONT_BOLD, fill=fill)
        sr += 1

    if species:
        chart = BarChart()
        chart.type = "bar"
        chart.style = 2
        chart.title = "Average price per m³ by species (USD)"
        chart.add_data(Reference(ws, min_col=10, min_row=top_start + 1, max_row=sr - 1), titles_from_data=True)
        chart.set_categories(Reference(ws, min_col=7, min_row=top_start + 2, max_row=sr - 1))
        chart.legend = None
        chart.y_axis.numFmt = "$#,##0"
        chart.x_axis.scaling.orientation = "maxMin"
        chart.width = 18
        chart.height = max(6.0, 0.7 * len(species) + 2)
        series = chart.series[0]
        series.graphicalProperties.solidFill = "366C30"
        series.graphicalProperties.line.solidFill = "366C30"
        ws.add_chart(chart, f"A{max(r, sr) + 2}")
        end = max(r, sr) + 2 + int(chart.height * 2) + 2
    else:
        end = max(r, sr) + 2

    if insights is not None:
        bullets = insights.brief.summary if insights.brief and insights.brief.summary else insights.headlines(6)
        if bullets:
            ws.cell(row=end, column=1, value="Key insights").font = FONT_SECTION
            for text in bullets:
                end += 1
                ws.merge_cells(start_row=end, start_column=1, end_row=end, end_column=10)
                cell = ws.cell(row=end, column=1, value=f"•  {text}")
                cell.font = FONT_BODY
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                ws.row_dimensions[end].height = 15 * max(1, math.ceil(len(text) / 175)) + 3
            ws.cell(row=end + 2, column=1, value="See the 'AI Insights' sheet for all findings.").font = FONT_NOTE


# ---------------------------------------------------------------------------
# By Customer / By Supplier (collapsible pivot)
# ---------------------------------------------------------------------------

SPEC_COLS = ["Species", "Product", "Grade", "Thickness"]


def build_grouped(ws: Worksheet, df: pd.DataFrame, group_col: str, partner_col: str, title: str, subtitle: str) -> None:
    """Customer (or supplier) -> species -> spec rows, like an expandable pivot.

    Level 0 is the customer with its totals, level 1 each species it bought, level 2 one row per
    product / grade / thickness / supplier. The Species header has a filter drop-down: picking a
    species leaves that species' rows for every customer, and the "rows shown" line above the
    table totals what is visible (hidden helper columns hold the detail-only figures for it).
    """
    group_label = "Customer" if group_col == "Purchaser" else "Supplier"
    partner_label = "Supplier" if partner_col == "Supplier" else "Customer"
    headers = [
        group_label,
        "Species",
        "Product",
        "Grade",
        "Thickness",
        partner_label,
        "Shipments",
        VOLUME_HEADER,
        VALUE_HEADER,
        PRICE_HEADER,
        "Unit price (as declared)",
        "Volume from",
    ]
    helpers = ["_shipments", "_volume", "_value", "_priced_value", "_priced_volume"]
    n_main = len(headers)
    first_helper = n_main + 1
    _banner(ws, title, subtitle, n_main)
    _widths(ws, [34, 16, 22, 12, 13, 34, 10, 12, 15, 13, 23, 22])
    ws.sheet_view.showGridLines = False
    note = ws.cell(row=3, column=1, value=(
        "Pick a species with the ▼ on the Species header.  Use [-] / [+] at the left (or 1 / 2 / 3 above) "
        f"to show {group_label.lower()}s only, species, or every spec.  Grey italic price = volume estimated from weight."
    ))
    note.font = FONT_NOTE
    shown_row, header_row = 4, 5
    _header_row(ws, header_row, headers + helpers)
    ws.freeze_panes = ws.cell(row=header_row + 1, column=2)
    ws.sheet_properties.outlinePr.summaryBelow = False
    for offset in range(len(helpers)):
        ws.column_dimensions[get_column_letter(first_helper + offset)].hidden = True

    if df.empty:
        _empty(ws, header_row + 1)
        return

    def totals(r: int, agg: dict, font_label, fill, label_cols: dict[int, object], price_font=None, unit_price=None):
        for col in range(1, 7):
            value = label_cols.get(col)
            _put(ws, r, col, value, font=font_label.get(col, FONT_BODY) if isinstance(font_label, dict) else font_label,
                 fill=fill)
        est = _is_estimated(agg["source"])
        _put(ws, r, 7, agg["shipments"], FMT_INT, font=FONT_BOLD, fill=fill)
        _put(ws, r, 8, agg["volume"], FMT_M3, font=FONT_BOLD, fill=fill)
        _put(ws, r, 9, agg["value"], FMT_USD0, font=FONT_BOLD, fill=fill)
        _put(ws, r, 10, agg["price"], FMT_USD0, font=FONT_ESTIMATE if est else (price_font or FONT_BOLD), fill=fill)
        cell = _put(ws, r, 11, unit_price, fill=fill)
        cell.alignment = ALIGN_RIGHT
        _put(ws, r, 12, agg["source"], font=FONT_ESTIMATE if est else FONT_BODY, fill=fill)

    first_data = header_row + 1
    row = first_data
    for name, g in _ranked(df, group_col):
        totals(row, _aggregate(g), {1: FONT_GROUP}, FILL_GROUP, {1: name}, price_font=FONT_GROUP)
        row += 1
        for sp, sg in _ranked(g, "Species"):
            sp_name = "" if pd.isna(sp) else sp
            totals(row, _aggregate(sg), {1: FONT_REPEAT, 2: FONT_BOLD}, FILL_SOFT, {1: name, 2: sp_name})
            ws.row_dimensions[row].outline_level = 1
            row += 1
            details = [(keys, d) for keys, d in sg.groupby(SPEC_COLS[1:] + [partner_col], dropna=False, sort=False)]
            details.sort(key=lambda x: (str(x[0][0]), -float(x[1]["Value (USD)"].sum())))
            for idx, (keys, d) in enumerate(details):
                product, grade, thickness, partner = (("" if pd.isna(k) else k) for k in keys)
                agg = _aggregate(d)
                fill = FILL_ZEBRA if idx % 2 else None
                totals(row, agg, {1: FONT_REPEAT, 2: FONT_REPEAT}, fill,
                       {1: name, 2: sp_name, 3: product, 4: grade, 5: thickness, 6: partner},
                       unit_price=agg["unit_price"])
                for c in range(7, 10):
                    ws.cell(row=row, column=c).font = FONT_BODY
                # Detail-only figures for the "rows shown" total.
                priced = d[d[PRICE_HEADER].notna()]
                for offset, value in enumerate([
                    agg["shipments"],
                    agg["volume"] or 0.0,
                    agg["value"],
                    float(priced["Value (USD)"].sum()),
                    float(priced[VOLUME_HEADER].sum()),
                ]):
                    ws.cell(row=row, column=first_helper + offset, value=value)
                ws.row_dimensions[row].outline_level = 2
                row += 1
    last_data = row - 1

    total = _aggregate(df)
    totals(row, total, FONT_BOLD, FILL_TOTAL, {1: "Grand total (all rows)"})

    # "Rows shown" line: SUBTOTAL(109, ...) ignores rows hidden by the filter or collapsed.
    def helper(offset: int) -> str:
        return get_column_letter(first_helper + offset)

    _put(ws, shown_row, 6, "Total of rows shown", font=FONT_GROUP, fill=FILL_TOTAL).alignment = ALIGN_RIGHT
    for col, offset, fmt in ((7, 0, FMT_INT), (8, 1, FMT_M3), (9, 2, FMT_USD0)):
        letter = helper(offset)
        _put(ws, shown_row, col, f"=SUBTOTAL(109,{letter}{first_data}:{letter}{last_data})", fmt,
             font=FONT_BOLD, fill=FILL_TOTAL)
    for offset in (3, 4):
        letter = helper(offset)
        ws.cell(row=shown_row, column=first_helper + offset,
                value=f"=SUBTOTAL(109,{letter}{first_data}:{letter}{last_data})")
    pv, pvol = f"{helper(3)}{shown_row}", f"{helper(4)}{shown_row}"
    _put(ws, shown_row, 10, f"=IF({pvol}>0,{pv}/{pvol},0)", FMT_USD0, font=FONT_GROUP, fill=FILL_TOTAL)

    # Filter drop-downs on the name columns only; hide them on the figures and helpers.
    ws.auto_filter.ref = f"A{header_row}:{helper(len(helpers) - 1)}{last_data}"
    for col_id in range(6, n_main + len(helpers)):
        ws.auto_filter.filterColumn.append(FilterColumn(colId=col_id, hiddenButton=True))


# ---------------------------------------------------------------------------
# By Species (price benchmark per spec)
# ---------------------------------------------------------------------------


def build_species(ws: Worksheet, df: pd.DataFrame, title: str, subtitle: str) -> None:
    headers = [
        "Species",
        "Product",
        "Grade",
        "Thickness",
        "Shipments",
        "Customers",
        "Suppliers",
        VOLUME_HEADER,
        VALUE_HEADER,
        "Average (USD/m³)",
        "Lowest (USD/m³)",
        "Highest (USD/m³)",
        "Volume from",
    ]
    _banner(ws, title, subtitle, len(headers))
    _widths(ws, [24, 22, 12, 13, 10, 10, 10, 12, 15, 13, 13, 13, 22])
    ws.sheet_view.showGridLines = False
    ws.cell(row=3, column=1, value="Price range per spec across all customers and suppliers: "
            "use it to check whether a price is in line with the market.").font = FONT_NOTE
    header_row = 4
    _header_row(ws, header_row, headers)
    ws.freeze_panes = ws.cell(row=header_row + 1, column=2)
    ws.sheet_properties.outlinePr.summaryBelow = False
    if df.empty:
        _empty(ws, header_row + 1)
        return

    def counts(g: pd.DataFrame) -> tuple[int, int]:
        return int(g["Purchaser"].nunique()), int(g["Supplier"].nunique())

    row = header_row + 1
    species_groups = _ranked(df, "Species")
    for name, g in species_groups:
        agg = _aggregate(g)
        cust, supp = counts(g)
        values = [name, None, None, None, agg["shipments"], cust, supp, agg["volume"], agg["value"],
                  agg["price"], agg["low"], agg["high"], agg["source"]]
        fmts = [None, None, None, None, FMT_INT, FMT_INT, FMT_INT, FMT_M3, FMT_USD0, FMT_USD0, FMT_USD0, FMT_USD0, None]
        for col, (val, fmt) in enumerate(zip(values, fmts), start=1):
            _put(ws, row, col, val, fmt, font=FONT_GROUP if col in (1, 10) else FONT_BOLD, fill=FILL_GROUP)
        row += 1
        details = [(keys, d) for keys, d in g.groupby(["Product", "Grade", "Thickness"], dropna=False, sort=False)]
        details.sort(key=lambda x: -float(x[1]["Value (USD)"].sum()))
        for idx, (keys, d) in enumerate(details):
            agg = _aggregate(d)
            cust, supp = counts(d)
            product, grade, thickness = (("" if pd.isna(k) else k) for k in keys)
            fill = FILL_ZEBRA if idx % 2 else None
            est = _is_estimated(agg["source"])
            values = [name, product, grade, thickness, agg["shipments"], cust, supp, agg["volume"], agg["value"],
                      agg["price"], agg["low"], agg["high"], agg["source"]]
            for col, (val, fmt) in enumerate(zip(values, fmts), start=1):
                font = FONT_REPEAT if col == 1 else (FONT_ESTIMATE if est and col in (10, 11, 12, 13) else
                                                     FONT_BOLD if col == 10 else FONT_BODY)
                _put(ws, row, col, val, fmt, font=font, fill=fill)
            ws.row_dimensions[row].outline_level = 1
            row += 1
    ws.auto_filter.ref = f"A{header_row}:{get_column_letter(len(headers))}{row - 1}"


# ---------------------------------------------------------------------------
# Monthly (customer × month, like a pivot table)
# ---------------------------------------------------------------------------


def months_in(df: pd.DataFrame) -> list[str]:
    return sorted(m for m in df["Month"].unique() if m and m != "Unknown") if not df.empty else []


def build_monthly(ws: Worksheet, df: pd.DataFrame, title: str, subtitle: str) -> None:
    months = months_in(df)
    width = 2 + len(months) + 1
    _banner(ws, title, subtitle, max(width, 6))
    ws.sheet_view.showGridLines = False
    _widths(ws, [34, 18] + [13] * len(months) + [15])
    ws.sheet_properties.outlinePr.summaryBelow = False
    if df.empty or not months:
        _empty(ws, 4)
        return

    groups = _ranked(df, "Purchaser")

    def table(start: int, heading: str, metric: str) -> int:
        ws.cell(row=start, column=1, value=heading).font = FONT_SECTION
        headers = ["Customer", "Species"] + [_month_label(m) for m in months] + ["Total"]
        _header_row(ws, start + 1, headers)
        row = start + 2

        def cells(g: pd.DataFrame, font, fill, label_font=None):
            for offset, m in enumerate(months):
                part = g[g["Month"] == m]
                if metric == "value":
                    val = float(part["Value (USD)"].sum()) or None
                else:
                    val = _aggregate(part)["price"] if len(part) else None
                est = metric == "price" and len(part) and _is_estimated(_aggregate(part)["source"])
                _put(ws, row, 3 + offset, val, FMT_USD0, font=FONT_ESTIMATE if est else font, fill=fill)
            agg = _aggregate(g)
            total = agg["value"] if metric == "value" else agg["price"]
            _put(ws, row, 3 + len(months), total, FMT_USD0, font=FONT_BOLD, fill=fill)

        for name, g in groups:
            _put(ws, row, 1, name, font=FONT_GROUP, fill=FILL_GROUP)
            _put(ws, row, 2, None, fill=FILL_GROUP)
            cells(g, FONT_BOLD, FILL_GROUP)
            row += 1
            species = _ranked(g, "Species")
            for idx, (sp, sg) in enumerate(species):
                fill = FILL_ZEBRA if idx % 2 else None
                _put(ws, row, 1, name, font=FONT_REPEAT, fill=fill)
                _put(ws, row, 2, sp, fill=fill)
                cells(sg, FONT_BODY, fill)
                ws.row_dimensions[row].outline_level = 1
                row += 1
        _put(ws, row, 1, "Grand total", font=FONT_BOLD, fill=FILL_TOTAL)
        _put(ws, row, 2, None, fill=FILL_TOTAL)
        cells(df, FONT_BOLD, FILL_TOTAL)
        return row

    end = table(4, "Total value (USD) by month", "value")
    table(end + 3, "Price (USD/m³) by month", "price")
    ws.freeze_panes = ws.cell(row=6, column=3)


# ---------------------------------------------------------------------------
# Shipments (every row, with the computed columns)
# ---------------------------------------------------------------------------

SHIPMENT_COLUMNS: list[tuple[str, str, str | None, float]] = [
    # (header, dataframe column, number format, width)
    ("Date", "Date", FMT_DATE, 11),
    ("Customer", "Purchaser", None, 30),
    ("Supplier", "Supplier", None, 30),
    ("Species", "Species", None, 16),
    ("Product", "Product", None, 20),
    ("Grade", "Grade", None, 11),
    ("Thickness", "Thickness", None, 12),
    (VOLUME_HEADER, VOLUME_HEADER, FMT_M3, 11),
    ("Volume from", "Volume source", None, 20),
    (VALUE_HEADER, "Value (USD)", FMT_USD, 14),
    (PRICE_HEADER, PRICE_HEADER, FMT_USD0, 12),
    ("Quantity", "Quantity", "#,##0.###", 11),
    ("Unit", "Unit", None, 7),
    ("Unit price (USD)", "Unit Price (USD)", FMT_USD, 12),
    ("Weight (kg)", "Weight (kg)", FMT_INT, 11),
    ("HS Code", "HS Code", None, 10),
    ("Origin", "Origin Country", None, 14),
    ("Destination", "Destination Country", None, 14),
    ("Description", "Product Description", None, 60),
    ("Bill of Lading", "Bill of Lading", None, 16),
    ("Customer (as recorded)", "Purchaser (as recorded)", None, 30),
    ("Supplier (as recorded)", "Supplier (as recorded)", None, 30),
]


def build_shipments(ws: Worksheet, df: pd.DataFrame) -> None:
    headers = [c[0] for c in SHIPMENT_COLUMNS]
    _header_row(ws, 1, headers)
    _widths(ws, [c[3] for c in SHIPMENT_COLUMNS])
    ordered = df.sort_values(["Purchaser", "Date"], na_position="last") if not df.empty else df
    price_col = headers.index(PRICE_HEADER) + 1
    for idx, (_, rec) in enumerate(ordered.iterrows()):
        row = idx + 2
        fill = FILL_ZEBRA if idx % 2 else None
        est = _is_estimated(str(rec.get("Volume source", "")))
        for col, (_, key, fmt, _) in enumerate(SHIPMENT_COLUMNS, start=1):
            val = rec.get(key)
            if val is not None and not isinstance(val, (str, int, float, date)):
                val = None if pd.isna(val) else val
            font = FONT_ESTIMATE if est and col == price_col else FONT_BODY
            _put(ws, row, col, val, fmt, font=font, fill=fill)
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(len(ordered) + 1, 1)}"
    style_tab(ws, "849C5A")


def style_tab(ws: Worksheet, color: str = "366C30") -> None:
    """Brand tab colour, and print landscape one page wide."""
    ws.sheet_properties.tabColor = color
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True


__all__ = [
    "build_grouped",
    "build_monthly",
    "build_shipments",
    "build_species",
    "build_summary",
    "months_in",
    "report_totals",
    "spec_columns",
    "style_tab",
]
