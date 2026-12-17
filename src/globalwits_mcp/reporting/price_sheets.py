"""The report layout: what each customer pays, per comparable specification.

Rules the layout follows:

* Products are never mixed. Logs, sawn timber, veneer and panels each get their own sheets, and
  each is priced in the unit the trade uses: solid wood per m³, veneer per declared unit (m², piece,
  ton...), because most veneer is declared by area or piece count with no weight.
* A price is only shown for rows that are comparable: one species, origin, grade, thickness and
  form. Group rows (a customer, a supplier, a species) show only figures that add up: value and
  volume. A blended average across species or grades would mean nothing, so there is none.
* Columns that are empty for a whole sheet are left out.

Sheets per product: By Customer, By Supplier, Price Guide, Monthly; plus Summary and Shipments.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
import math
import re

import pandas as pd
from openpyxl.styles import Alignment, Font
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
    FILL_TITLE,
    FILL_TOTAL,
    FILL_ZEBRA,
    FMT_DATE,
    FMT_INT,
    FMT_M3,
    FMT_PCT,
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

# ---------------------------------------------------------------------------
# Products, families and price units
# ---------------------------------------------------------------------------

# Each product belongs to one family; a family gets its own sheets and one way of pricing.
FAMILY_OF_PRODUCT = {
    "Logs": "Logs",
    "Sawn timber": "Sawn timber",
    "Decking": "Sawn timber",
    "Flooring": "Sawn timber",
    "Mouldings": "Sawn timber",
    "Mouldings / flooring": "Sawn timber",
    "Laminated / finger-jointed": "Sawn timber",
    "Sleepers": "Sawn timber",
    "Veneer": "Veneer",
    "Plywood / LVL": "Panels",
    "Particleboard / OSB": "Panels",
    "Fibreboard / MDF": "Panels",
}
FAMILY_ORDER = ["Logs", "Sawn timber", "Veneer", "Panels", "Other"]
SHORT_FAMILY = {"Logs": "Logs", "Sawn timber": "Sawn", "Veneer": "Veneer", "Panels": "Panels", "Other": "Other"}
SHORT_PRODUCT = {"Laminated / finger-jointed": "Laminated", "Mouldings / flooring": "Mouldings"}
PER_M3_FAMILIES = {"Logs", "Sawn timber", "Panels"}  # priced per m³; the rest per declared unit

UNIT_NAMES = {
    "MTK": "m²", "M2": "m²", "SQM": "m²",
    "MTQ": "m³", "M3": "m³", "CBM": "m³",
    "TNE": "ton", "KGM": "kg",
    "PCS": "piece", "PCE": "piece", "NPR": "pair", "SET": "set",
    "LNM": "metre", "MTR": "metre", "MIL": "1,000 pieces",
}

SOURCE_LABELS = {
    specs.BASIS_DECLARED: "Declared m³",
    specs.BASIS_DESCRIPTION: "m³ in description",
    specs.BASIS_DIMENSIONS: "Size × pieces",
    specs.BASIS_AREA: "m² × thickness",
    specs.BASIS_ESTIMATED: "Estimated from weight",
    "": "",
}
SOURCE_CHECK = "Check: price looks wrong"
ESTIMATED = SOURCE_LABELS[specs.BASIS_ESTIMATED]

PRICE_M3 = "Price (USD/m³)"
PRICE_UNIT = "Price (USD per unit)"
VALUE = "Value (USD)"
VOLUME = "Volume (m³)"
SPEC_FIELDS = [  # (dataframe column, header)
    ("Species", "Species"),
    ("Origin Country", "Origin"),
    ("Grade", "Grade"),
    ("Thickness", "Thickness"),
    ("Form", "Form"),
]
WIDTH = {"Customer": 42, "Supplier": 40, "Species": 16, "Origin": 15, "Grade": 13, "Thickness": 13, "Form": 18}


def is_per_m3(family: str) -> bool:
    return family in PER_M3_FAMILIES


def spec_columns(record) -> dict:
    """Per-shipment columns: product, spec, volume and the prices worked out from them."""
    spec = specs.spec_for(record)
    family = FAMILY_OF_PRODUCT.get(spec.product, "Other")
    value = float(record.value_usd or 0.0)
    volume = spec.volume_m3
    price = value / volume if volume and value else None
    check = False
    if price is not None:
        lo, hi = specs.PLAUSIBLE_PRICE_M3
        if not lo <= price <= hi:  # wrong weight or value at source: trust neither the m³ nor the price
            price, volume, check = None, None, True
    qty = float(record.quantity or 0.0)
    unit_code = (record.quantity_unit or "").strip().upper()
    form = spec.form
    if spec.product != family and family != "Other":  # e.g. "Decking" within sawn timber
        kind = SHORT_PRODUCT.get(spec.product, spec.product)
        form = f"{kind}, {form}" if form else kind
    return {
        "Family": family,
        "Product": spec.product,
        "Form": form[:1].upper() + form[1:] if form else "",
        "Grade": spec.grade,
        "Thickness": spec.thickness,
        VOLUME: volume if volume else math.nan,
        "Volume source": SOURCE_CHECK if check else SOURCE_LABELS.get(spec.volume_basis, ""),
        PRICE_M3: price if price is not None else math.nan,
        "Unit Price (USD)": value / qty if qty and value else math.nan,
        "Price unit": UNIT_NAMES.get(unit_code, unit_code.lower() or "unit"),
    }


def families_in(df: pd.DataFrame) -> list[str]:
    if df.empty:
        return []
    present = set(df["Family"].unique())
    return [f for f in FAMILY_ORDER if f in present]


def report_totals(df: pd.DataFrame) -> dict:
    """Solid-wood m³ in the report (veneer and other per-unit products are not counted)."""
    if df.empty:
        return {"volume": 0.0}
    solid = df[df["Family"].isin(PER_M3_FAMILIES)]
    return {"volume": float(solid[VOLUME].sum(skipna=True))}


def months_in(df: pd.DataFrame) -> list[str]:
    return sorted(m for m in df["Month"].unique() if m and m != "Unknown") if not df.empty else []


# ---------------------------------------------------------------------------
# Figures for a set of shipments
# ---------------------------------------------------------------------------


def _figures(group: pd.DataFrame, per_m3: bool) -> dict:
    """Totals that add up, plus a price that is only meaningful when the rows are comparable."""
    value = float(group["Value (USD)"].sum())
    shipments = int(len(group))
    if per_m3:
        priced = group[group[PRICE_M3].notna()]
        vol_priced = float(priced[VOLUME].sum())
        per_shipment = priced[PRICE_M3]
        return {
            "value": value,
            "shipments": shipments,
            "volume": float(group[VOLUME].sum(skipna=True)) or None,
            "price": float(priced["Value (USD)"].sum()) / vol_priced if vol_priced else None,
            "low": float(per_shipment.min()) if len(per_shipment) else None,
            "high": float(per_shipment.max()) if len(per_shipment) else None,
            "estimated": bool((priced["Volume source"] == ESTIMATED).any()),
        }
    qty = float(group["Quantity"].sum())
    per_shipment = group["Unit Price (USD)"].dropna()
    return {
        "value": value,
        "shipments": shipments,
        "quantity": qty or None,
        "price": value / qty if qty and value else None,
        "low": float(per_shipment.min()) if len(per_shipment) else None,
        "high": float(per_shipment.max()) if len(per_shipment) else None,
        "estimated": False,
    }


def _clean(value) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    text = str(value)
    return "" if text == "Unknown" else text


def _named(names: pd.Series) -> int:
    """Distinct real names; trade statistics and some customs sources record none ("Unknown")."""
    return int(names[~names.astype(str).str.strip().str.lower().isin(("unknown", ""))].nunique())


def _stat_count(df: pd.DataFrame) -> int:
    return int(df["Statistics"].sum()) if "Statistics" in df and not df.empty else 0


def _ranked(df: pd.DataFrame, col: str) -> list[tuple[str, pd.DataFrame]]:
    """Groups by value, largest first, with an "Unknown" name always last."""
    return sorted(
        df.groupby(col),
        key=lambda x: (str(x[0]).strip().lower() in ("unknown", ""), -float(x[1]["Value (USD)"].sum())),
    )


def _alphabetical(df: pd.DataFrame, col: str) -> list[tuple[str, pd.DataFrame]]:
    """Groups in A-Z order of name, with "Unknown" last."""
    return sorted(df.groupby(col), key=lambda x: (str(x[0]).strip().lower() in ("unknown", ""), str(x[0]).upper()))


def _spec_fields(df: pd.DataFrame) -> list[tuple[str, str]]:
    """The spec columns that have a value somewhere in this data (Species always)."""
    if df.empty:
        return SPEC_FIELDS[:1]
    return [(c, h) for c, h in SPEC_FIELDS if c == "Species" or df[c].map(_clean).astype(bool).any()]


def _leaf_groups(df: pd.DataFrame, keys: list[str]) -> list[tuple[tuple, pd.DataFrame]]:
    """Rows grouped on the given columns, ordered by species value, then spec, then value."""
    species_rank = {name: i for i, (name, _) in enumerate(_ranked(df, "Species"))}
    groups = [(k if isinstance(k, tuple) else (k,), g) for k, g in df.groupby(keys, dropna=False, sort=False)]

    def order(item):
        key, g = item
        named = dict(zip(keys, key))
        return (
            species_rank.get(named.get("Species"), 0),
            *(_clean(named.get(c, "")) or "~" for c in ("Origin Country", "Grade", "Thickness", "Form")),
            -float(g["Value (USD)"].sum()),
        )

    return sorted(groups, key=order)


# ---------------------------------------------------------------------------
# Cell helpers
# ---------------------------------------------------------------------------


def pretty_date_range(date_range: str) -> str:
    """ "2026-01-01 to 2026-12-03" -> "2026-Jan-01 to 2026-Dec-03" (other text unchanged)."""

    def one(text: str) -> str:
        try:
            return date.fromisoformat(text.strip()).strftime("%Y-%b-%d")
        except ValueError:
            return text.strip()

    parts = date_range.split(" to ")
    return " to ".join(one(p) for p in parts) if len(parts) == 2 else date_range


def _banner(ws: Worksheet, title: str, subtitle: str, date_range: str, width: int) -> int:
    """Title, generated/filter line and date range; returns the next free row."""
    last = get_column_letter(max(width, 4))
    if date_range:  # the date range gets its own line; keep it out of the subtitle
        subtitle = re.sub(r"\s*\|\s*Date Range:[^|]*?(?=\s*\||$)", "", subtitle)
    lines = [
        (title, FONT_TITLE, 30),
        (subtitle, FONT_SUBTITLE, 18),
        (f"Date range: {pretty_date_range(date_range)}" if date_range else None,
         Font(name="Calibri", size=11, bold=True, color="E8EFE2"), 20),
    ]
    for row, (text, font, height) in enumerate(lines, start=1):
        ws.merge_cells(f"A{row}:{last}{row}")
        cell = ws.cell(row=row, column=1, value=text)
        cell.font = font
        cell.fill = FILL_TITLE
        cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
        ws.row_dimensions[row].height = height
    return len(lines) + 1


def _note(ws: Worksheet, row: int, text: str) -> None:
    ws.cell(row=row, column=1, value=text).font = FONT_NOTE


def _header_row(ws: Worksheet, row: int, headers: list[str], start_col: int = 1) -> None:
    for offset, text in enumerate(headers):
        if text is None:
            continue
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


def _widths(ws: Worksheet, widths: list[float]) -> None:
    for offset, width in enumerate(widths):
        ws.column_dimensions[get_column_letter(1 + offset)].width = width


def _filters(ws: Worksheet, header_row: int, last_row: int, n_cols: int, text_cols: int) -> None:
    """Drop-down filters on the first text_cols columns only."""
    if last_row <= header_row:
        return
    ws.auto_filter.ref = f"A{header_row}:{get_column_letter(n_cols)}{last_row}"
    for col_id in range(text_cols, n_cols):
        ws.auto_filter.filterColumn.append(FilterColumn(colId=col_id, hiddenButton=True))


def _empty(ws: Worksheet, row: int) -> None:
    ws.cell(row=row, column=1, value="No shipment records for this report.").font = FONT_NOTE


def _price_format(per_m3: bool) -> str:
    return FMT_USD0 if per_m3 else FMT_USD


def _month_label(ym: str) -> str:
    try:
        return date(int(ym[:4]), int(ym[5:7]), 1).strftime("%b %Y")
    except (ValueError, TypeError):
        return ym


def _bullets(ws: Worksheet, row: int, items: list[str], width: int = 9) -> int:
    for text in items:
        row += 1
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=width)
        cell = ws.cell(row=row, column=1, value=f"•  {text}")
        cell.font = FONT_BODY
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[row].height = 15 * max(1, math.ceil(len(text) / 170)) + 3
    return row


def style_tab(ws: Worksheet, color: str = "366C30") -> None:
    """Brand tab colour, and print landscape one page wide."""
    ws.sheet_properties.tabColor = color
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

HOW_TO_READ = [
    "Each product (sawn timber, veneer, logs ...) has its own sheets: By Customer, By Supplier, Price Guide and "
    "Monthly. Products are never added together.",
    "Prices are shown only for comparable rows: one species, origin, grade, thickness and form. Customer, "
    "supplier and species rows show totals only, because an average across different specs means nothing.",
    "Customers and suppliers are listed A-Z under one name each: legal forms (PT, CV, GmbH, Ltd, S.A. de C.V. ...) "
    "are dropped and different spellings of one company are merged; the Shipments sheet keeps each name as recorded.",
    "Solid wood is priced per m³. Volume is the declared m³, else the m³ in the goods description, else size × "
    "pieces, else estimated from the net weight; prices that rely on an estimate are in grey italics.",
    "Veneer is priced per declared unit (m², piece, ton ...), because most veneer is declared that way.",
    "Grade, thickness and form are read from the customs description; blank means it does not say.",
]


def _main_species(g: pd.DataFrame, n: int = 3) -> str:
    names = [name for name, _ in _ranked(g, "Species") if name not in ("Unknown", "Unspecified Timber")]
    return ", ".join(names[:n]) + (f" +{len(names) - n}" if len(names) > n else "")


def build_summary(
    ws: Worksheet, df: pd.DataFrame, title: str, subtitle: str, insights=None, date_range: str = ""
) -> None:
    ws.sheet_view.showGridLines = False
    _widths(ws, [42, 34, 16, 9, 3, 40, 34, 16, 9])
    row = _banner(ws, title, subtitle, date_range, 9) + 1

    total_value = float(df["Value (USD)"].sum()) if not df.empty else 0.0
    for label, value, fmt, col in (
        ("Shipments" if not _stat_count(df) else "Rows (incl. trade statistics)", len(df), FMT_INT, 1),
        ("Total value (USD)", total_value, FMT_USD0, 2),
        ("Customers", _named(df["Purchaser"]) if not df.empty else 0, FMT_INT, 6),
        ("Suppliers", _named(df["Supplier"]) if not df.empty else 0, FMT_INT, 7),
    ):
        ws.cell(row=row, column=col, value=label).font = FONT_KPI_LABEL
        cell = ws.cell(row=row + 1, column=col, value=value)
        cell.font = FONT_KPI
        cell.number_format = fmt
        cell.alignment = Alignment(horizontal="left", vertical="center")
        cell.border = BORDER_KPI
    ws.row_dimensions[row + 1].height = 28
    row += 3

    if df.empty:
        _empty(ws, row)
        return

    # One line per product: the report never adds veneer to sawn timber.
    ws.cell(row=row, column=1, value="Products in this report").font = FONT_SECTION
    row += 1
    _header_row(ws, row, ["Product", "Species", VALUE, "Share", None,
                          "Volume / quantity", "Shipments · customers · suppliers"])
    for idx, family in enumerate(families_in(df)):
        g = df[df["Family"] == family]
        r = row + 1 + idx
        fill = FILL_ZEBRA if idx % 2 else None
        fam_value = float(g["Value (USD)"].sum())
        if is_per_m3(family):
            amount = f"{float(g[VOLUME].sum(skipna=True)):,.0f} m³"
        else:
            units = g.groupby("Price unit")["Quantity"].sum().sort_values(ascending=False)
            amount = " + ".join(f"{q:,.0f} {u}" for u, q in units.head(2).items())
        _put(ws, r, 1, family, font=FONT_BOLD, fill=fill)
        _put(ws, r, 2, _main_species(g), fill=fill)
        _put(ws, r, 3, fam_value, FMT_USD0, fill=fill)
        _put(ws, r, 4, fam_value / total_value if total_value else None, FMT_PCT, fill=fill)
        _put(ws, r, 6, amount, fill=fill).alignment = ALIGN_RIGHT
        _put(ws, r, 7, f"{len(g):,} · {_named(g['Purchaser']):,} · {_named(g['Supplier']):,}",
             fill=fill).alignment = ALIGN_RIGHT
    row += len(families_in(df)) + 3

    # Top customers and suppliers by value. No prices here: each buys many different specs.
    for col, heading, group_col, label in (
        (1, "Top 10 customers", "Purchaser", "Customer"),
        (6, "Top 10 suppliers", "Supplier", "Supplier"),
    ):
        ws.cell(row=row, column=col, value=heading).font = FONT_SECTION
        _header_row(ws, row + 1, [label, "Species", VALUE, "Share"], start_col=col)
        if not _named(df[group_col]):
            _put(ws, row + 2, col, "Not named in this data" + (" (national trade statistics)" if _stat_count(df) else ""))
        for idx, (name, g) in enumerate([] if not _named(df[group_col]) else _ranked(df, group_col)[:10]):
            r = row + 2 + idx
            fill = FILL_ZEBRA if idx % 2 else None
            value = float(g["Value (USD)"].sum())
            _put(ws, r, col, name, fill=fill)
            _put(ws, r, col + 1, _main_species(g), fill=fill)
            _put(ws, r, col + 2, value, FMT_USD0, fill=fill)
            _put(ws, r, col + 3, value / total_value if total_value else None, FMT_PCT, fill=fill)
    row += 14

    ws.cell(row=row, column=1, value="How to read this report").font = FONT_SECTION
    row = _bullets(ws, row, HOW_TO_READ)

    if insights is not None:
        bullets = insights.brief.summary if insights.brief and insights.brief.summary else insights.headlines(6)
        if bullets:
            row += 2
            ws.cell(row=row, column=1, value="Key insights").font = FONT_SECTION
            row = _bullets(ws, row, list(bullets))
            ws.cell(row=row + 2, column=1, value="See the 'AI Insights' sheet for all findings.").font = FONT_NOTE


# ---------------------------------------------------------------------------
# By Customer / By Supplier
# ---------------------------------------------------------------------------


def _figure_headers(per_m3: bool) -> list[str]:
    return [VOLUME, VALUE, PRICE_M3] if per_m3 else ["Quantity", "Unit", VALUE, PRICE_UNIT]


def _put_figures(ws: Worksheet, r: int, col: int, fig: dict, per_m3: bool, fill, *, group: bool,
                 unit: str = "") -> None:
    """Volume (or quantity), value and price. Group rows get no price and, for veneer, no quantity."""
    font = FONT_BOLD if group else FONT_BODY
    if per_m3:
        _put(ws, r, col, fig.get("volume"), FMT_M3, font=font, fill=fill)
        _put(ws, r, col + 1, fig["value"], FMT_USD0, font=font, fill=fill)
        price_col = col + 2
    else:
        _put(ws, r, col, None if group else fig.get("quantity"), "#,##0.##", font=font, fill=fill)
        _put(ws, r, col + 1, None if group else (unit or None), font=font, fill=fill)
        _put(ws, r, col + 2, fig["value"], FMT_USD0, font=font, fill=fill)
        price_col = col + 3
    _put(ws, r, price_col, None if group else fig.get("price"), _price_format(per_m3),
         font=FONT_ESTIMATE if fig.get("estimated") else FONT_BOLD, fill=fill)


def build_partner_sheet(
    ws: Worksheet, df: pd.DataFrame, family: str, group_col: str, title: str, subtitle: str, date_range: str
) -> None:
    """Customer (or supplier) rows with totals; under each, one priced row per spec and partner."""
    per_m3 = is_per_m3(family)
    partner_col = "Supplier" if group_col == "Purchaser" else "Purchaser"
    group_label = "Customer" if group_col == "Purchaser" else "Supplier"
    partner_label = "Supplier" if group_label == "Customer" else "Customer"
    fields = _spec_fields(df)
    headers = [group_label] + [h for _, h in fields] + [partner_label] + _figure_headers(per_m3)
    n_text = 2 + len(fields)
    fig_col = n_text + 1

    row = _banner(ws, title, subtitle, date_range, len(headers))
    _widths(ws, [WIDTH[group_label]] + [WIDTH[h] for _, h in fields] + [WIDTH[partner_label]]
            + ([12, 15, 14] if per_m3 else [12, 9, 15, 14]))
    ws.sheet_view.showGridLines = False
    _note(ws, row, f"Each {group_label.lower()} with its totals, then one row per specification and "
                   f"{partner_label.lower()}. Filter with the ▼ on the headers; the 1 / 2 buttons above the row "
                   f"numbers show totals only or everything."
          + ("  Grey italic price = volume estimated from weight." if per_m3 else ""))
    header_row = row + 1
    _header_row(ws, header_row, headers)
    ws.freeze_panes = ws.cell(row=header_row + 1, column=2)
    ws.sheet_properties.outlinePr.summaryBelow = False
    if df.empty:
        _empty(ws, header_row + 1)
        return

    leaf_keys = [c for c, _ in fields] + [partner_col] + ([] if per_m3 else ["Price unit"])
    r = header_row + 1
    for name, g in _alphabetical(df, group_col):
        for col in range(1, n_text + 1):
            _put(ws, r, col, name if col == 1 else None, font=FONT_GROUP, fill=FILL_GROUP)
        _put_figures(ws, r, fig_col, _figures(g, per_m3), per_m3, FILL_GROUP, group=True)
        r += 1
        for idx, (key, leaf) in enumerate(_leaf_groups(g, leaf_keys)):
            named = dict(zip(leaf_keys, key))
            fill = FILL_ZEBRA if idx % 2 else None
            _put(ws, r, 1, name, font=FONT_REPEAT, fill=fill)
            for offset, (col_name, _) in enumerate(fields):
                _put(ws, r, 2 + offset, _clean(named[col_name]) or None, fill=fill)
            _put(ws, r, 2 + len(fields), _clean(named[partner_col]) or None, fill=fill)
            _put_figures(ws, r, fig_col, _figures(leaf, per_m3), per_m3, fill, group=False,
                         unit=named.get("Price unit", ""))
            ws.row_dimensions[r].outline_level = 1
            r += 1
    for col in range(1, n_text + 1):
        _put(ws, r, col, "Total" if col == 1 else None, font=FONT_BOLD, fill=FILL_TOTAL)
    _put_figures(ws, r, fig_col, _figures(df, per_m3), per_m3, FILL_TOTAL, group=True)
    _filters(ws, header_row, r - 1, len(headers), n_text)


# ---------------------------------------------------------------------------
# Price guide (what the market paid per specification)
# ---------------------------------------------------------------------------


def build_price_guide(ws: Worksheet, df: pd.DataFrame, family: str, title: str, subtitle: str, date_range: str) -> None:
    per_m3 = is_per_m3(family)
    fields = _spec_fields(df)
    amount_headers = [VOLUME, VALUE] if per_m3 else ["Quantity", "Unit", VALUE]
    unit_word = "USD/m³" if per_m3 else "USD per unit"
    headers = ([h for _, h in fields] + ["Shipments"] + amount_headers
               + [f"Average ({unit_word})", f"Lowest ({unit_word})", f"Highest ({unit_word})"])
    n_text = len(fields)
    row = _banner(ws, title, subtitle, date_range, len(headers))
    _widths(ws, [WIDTH[h] for _, h in fields] + [10] + ([12, 15] if per_m3 else [12, 9, 15]) + [14, 14, 14])
    ws.sheet_view.showGridLines = False
    _note(ws, row, "What the market paid for each specification, across all customers and suppliers. "
                   "Compare a price only within its own row."
          + ("  Grey italic = includes volumes estimated from weight." if per_m3 else ""))
    header_row = row + 1
    _header_row(ws, header_row, headers)
    ws.freeze_panes = ws.cell(row=header_row + 1, column=2)
    ws.sheet_properties.outlinePr.summaryBelow = False
    if df.empty:
        _empty(ws, header_row + 1)
        return

    fmt_price = _price_format(per_m3)
    leaf_keys = [c for c, _ in fields] + ([] if per_m3 else ["Price unit"])
    r = header_row + 1
    for species, g in _ranked(df, "Species"):
        fig = _figures(g, per_m3)
        for col in range(1, len(headers) + 1):
            _put(ws, r, col, None, fill=FILL_GROUP)
        _put(ws, r, 1, species, font=FONT_GROUP, fill=FILL_GROUP)
        _put(ws, r, n_text + 1, fig["shipments"], FMT_INT, font=FONT_BOLD, fill=FILL_GROUP)
        if per_m3:
            _put(ws, r, n_text + 2, fig["volume"], FMT_M3, font=FONT_BOLD, fill=FILL_GROUP)
        _put(ws, r, n_text + len(amount_headers) + 1, fig["value"], FMT_USD0, font=FONT_BOLD, fill=FILL_GROUP)
        r += 1
        for idx, (key, leaf) in enumerate(_leaf_groups(g, leaf_keys)):
            named = dict(zip(leaf_keys, key))
            fig = _figures(leaf, per_m3)
            fill = FILL_ZEBRA if idx % 2 else None
            est = fig["estimated"]
            _put(ws, r, 1, species, font=FONT_REPEAT, fill=fill)
            for offset, (col_name, _) in enumerate(fields[1:], start=2):
                _put(ws, r, offset, _clean(named[col_name]) or None, fill=fill)
            c = n_text + 1
            _put(ws, r, c, fig["shipments"], FMT_INT, fill=fill)
            if per_m3:
                _put(ws, r, c + 1, fig["volume"], FMT_M3, fill=fill)
            else:
                _put(ws, r, c + 1, fig["quantity"], "#,##0.##", fill=fill)
                _put(ws, r, c + 2, named["Price unit"], fill=fill)
            c += len(amount_headers)
            _put(ws, r, c, fig["value"], FMT_USD0, fill=fill)
            _put(ws, r, c + 1, fig["price"], fmt_price, font=FONT_ESTIMATE if est else FONT_BOLD, fill=fill)
            _put(ws, r, c + 2, fig["low"], fmt_price, font=FONT_ESTIMATE if est else FONT_BODY, fill=fill)
            _put(ws, r, c + 3, fig["high"], fmt_price, font=FONT_ESTIMATE if est else FONT_BODY, fill=fill)
            ws.row_dimensions[r].outline_level = 1
            r += 1
    _filters(ws, header_row, r - 1, len(headers), n_text)


# ---------------------------------------------------------------------------
# Monthly
# ---------------------------------------------------------------------------


def _spec_label(named: dict, fields: list[tuple[str, str]], unit: str = "") -> str:
    parts = [_clean(named.get(c)) for c, _ in fields if c != "Species"]
    label = "  ·  ".join(p for p in parts if p) or "(spec not stated)"
    return f"{label}  ·  per {unit}" if unit else label


def build_monthly(ws: Worksheet, df: pd.DataFrame, family: str, title: str, subtitle: str, date_range: str) -> None:
    per_m3 = is_per_m3(family)
    months = months_in(df)
    row = _banner(ws, title, subtitle, date_range, 3 + len(months))
    ws.sheet_view.showGridLines = False
    _widths(ws, [42, 46] + [12] * len(months) + [14])
    ws.sheet_properties.outlinePr.summaryBelow = False
    if df.empty or not months:
        _empty(ws, row)
        return
    fmt_price = _price_format(per_m3)

    def month_cells(r: int, g: pd.DataFrame, metric: str, font, fill) -> None:
        for offset, m in enumerate(months):
            part = g[g["Month"] == m]
            if metric == "value":
                val, est = (float(part["Value (USD)"].sum()) or None), False
            else:
                fig = _figures(part, per_m3) if len(part) else {"price": None, "estimated": False}
                val, est = fig["price"], fig["estimated"]
            _put(ws, r, 3 + offset, val, FMT_USD0 if metric == "value" else fmt_price,
                 font=FONT_ESTIMATE if est else font, fill=fill)
        whole = _figures(g, per_m3)
        if metric == "value":
            _put(ws, r, 3 + len(months), whole["value"], FMT_USD0, font=FONT_BOLD, fill=fill)
        else:
            _put(ws, r, 3 + len(months), whole["price"], fmt_price,
                 font=FONT_ESTIMATE if whole["estimated"] else FONT_BOLD, fill=fill)

    # 1. Value by customer and species: values add up, so customer rows carry totals.
    row += 1
    ws.cell(row=row, column=1, value="Value (USD) by month").font = FONT_SECTION
    _header_row(ws, row + 1, ["Customer", "Species"] + [_month_label(m) for m in months] + ["Total"])
    freeze_at = row + 2
    r = row + 2
    for name, g in _alphabetical(df, "Purchaser"):
        _put(ws, r, 1, name, font=FONT_GROUP, fill=FILL_GROUP)
        _put(ws, r, 2, None, fill=FILL_GROUP)
        month_cells(r, g, "value", FONT_BOLD, FILL_GROUP)
        r += 1
        for idx, (species, sg) in enumerate(_ranked(g, "Species")):
            fill = FILL_ZEBRA if idx % 2 else None
            _put(ws, r, 1, name, font=FONT_REPEAT, fill=fill)
            _put(ws, r, 2, species, fill=fill)
            month_cells(r, sg, "value", FONT_BODY, fill)
            ws.row_dimensions[r].outline_level = 1
            r += 1
    _put(ws, r, 1, "Total", font=FONT_BOLD, fill=FILL_TOTAL)
    _put(ws, r, 2, None, fill=FILL_TOTAL)
    month_cells(r, df, "value", FONT_BOLD, FILL_TOTAL)

    # 2. Price trend for each comparable specification (never a blended species price).
    r += 3
    fields = _spec_fields(df)
    ws.cell(row=r, column=1, value=f"{PRICE_M3 if per_m3 else PRICE_UNIT} by month").font = FONT_SECTION
    _header_row(ws, r + 1, ["Species", "Specification"] + [_month_label(m) for m in months] + ["Whole period"])
    r += 2
    leaf_keys = [c for c, _ in fields] + ([] if per_m3 else ["Price unit"])
    for species, g in _ranked(df, "Species"):
        _put(ws, r, 1, species, font=FONT_GROUP, fill=FILL_GROUP)
        for col in range(2, 4 + len(months)):
            _put(ws, r, col, None, fill=FILL_GROUP)
        r += 1
        for idx, (key, leaf) in enumerate(_leaf_groups(g, leaf_keys)):
            named = dict(zip(leaf_keys, key))
            fill = FILL_ZEBRA if idx % 2 else None
            _put(ws, r, 1, species, font=FONT_REPEAT, fill=fill)
            _put(ws, r, 2, _spec_label(named, fields, named.get("Price unit", "")), fill=fill)
            month_cells(r, leaf, "price", FONT_BODY, fill)
            ws.row_dimensions[r].outline_level = 1
            r += 1
    ws.freeze_panes = ws.cell(row=freeze_at, column=3)


# ---------------------------------------------------------------------------
# Shipments (every row, for checking)
# ---------------------------------------------------------------------------

SHIPMENT_COLUMNS: list[tuple[str, str, str | None, float]] = [
    # (header, dataframe column, number format, width)
    ("Date", "Date", FMT_DATE, 11),
    ("Customer", "Purchaser", None, 34),
    ("Supplier", "Supplier", None, 32),
    ("Product", "Family", None, 12),
    ("Species", "Species", None, 15),
    ("Origin", "Origin Country", None, 14),
    ("Grade", "Grade", None, 11),
    ("Thickness", "Thickness", None, 12),
    ("Form", "Form", None, 14),
    ("Quantity", "Quantity", "#,##0.##", 11),
    ("Unit", "Unit", None, 7),
    ("Weight (kg)", "Weight (kg)", FMT_INT, 11),
    (VOLUME, VOLUME, FMT_M3, 11),
    ("Volume from", "Volume source", None, 19),
    (VALUE, "Value (USD)", FMT_USD, 13),
    (PRICE_M3, PRICE_M3, FMT_USD0, 12),
    ("Unit price (USD)", "Unit Price (USD)", FMT_USD, 12),
    ("Destination", "Destination Country", None, 13),
    ("HS Code", "HS Code", None, 11),
    ("Description", "Product Description", None, 60),
    ("Customer as recorded", "_customer_recorded", None, 30),
    ("Supplier as recorded", "_supplier_recorded", None, 30),
]


def build_shipments(ws: Worksheet, df: pd.DataFrame) -> None:
    """Every shipment. "As recorded" names are filled in only where the merged name differs."""
    headers = [c[0] for c in SHIPMENT_COLUMNS]
    _header_row(ws, 1, headers)
    _widths(ws, [c[3] for c in SHIPMENT_COLUMNS])
    if not df.empty:
        df = df.assign(
            _customer_recorded=[raw if raw and raw != name else "" for raw, name in
                                zip(df["Purchaser (as recorded)"], df["Purchaser"])],
            _supplier_recorded=[raw if raw and raw != name else "" for raw, name in
                                zip(df["Supplier (as recorded)"], df["Supplier"])],
        ).sort_values(["Family", "Purchaser", "Date"], na_position="last")
    price_col = headers.index(PRICE_M3) + 1
    for idx, (_, rec) in enumerate(df.iterrows()):
        r = idx + 2
        fill = FILL_ZEBRA if idx % 2 else None
        est = rec.get("Volume source") == ESTIMATED
        for col, (_, key, fmt, _) in enumerate(SHIPMENT_COLUMNS, start=1):
            val = rec.get(key)
            if isinstance(val, str) and val == "Unknown" and key not in ("Purchaser", "Supplier"):
                val = None
            elif key == "Weight (kg)" and not val:
                val = None
            elif val is not None and not isinstance(val, (str, int, float, date)):
                val = None if pd.isna(val) else val
            _put(ws, r, col, val, fmt, font=FONT_ESTIMATE if est and col == price_col else FONT_BODY, fill=fill)
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(len(df) + 1, 1)}"
    style_tab(ws, "849C5A")


def build_yoy(ws: Worksheet, df: pd.DataFrame, family: str, title: str, subtitle: str, date_range: str) -> None:
    """Period-over-Period / YoY comparison: Recent vs Prior period KPIs, Customers, and Species/Panels."""
    months = months_in(df)
    if len(months) < 2:
        return
    years = sorted({m[:4] for m in months})
    if len(years) >= 2:
        recent_yr, prior_yr = years[-1], years[-2]
        recent_df = df[df["Month"].str.startswith(recent_yr)]
        prior_df = df[df["Month"].str.startswith(prior_yr)]
        recent_lbl, prior_lbl = recent_yr, prior_yr
    else:
        mid = len(months) // 2
        prior_m, recent_m = set(months[:mid]), set(months[mid:])
        prior_df = df[df["Month"].isin(prior_m)]
        recent_df = df[df["Month"].isin(recent_m)]
        prior_lbl = f"{months[0]}..{months[mid - 1]}"
        recent_lbl = f"{months[mid]}..{months[-1]}"

    ws.views.sheetView[0].showGridLines = False
    ws.merge_cells("A1:G1")
    c1 = ws.cell(1, 1, title)
    c1.font, c1.fill, c1.alignment = FONT_TITLE, FILL_TITLE, ALIGN_LEFT
    ws.row_dimensions[1].height = 26
    ws.merge_cells("A2:G2")
    c2 = ws.cell(2, 1, f"{subtitle}  ·  Comparing {prior_lbl} vs {recent_lbl}")
    c2.font, c2.fill, c2.alignment = FONT_SUBTITLE, FILL_TITLE, ALIGN_LEFT
    ws.row_dimensions[2].height = 18

    def _agg(frame: pd.DataFrame) -> tuple[int, float, float, float]:
        n = len(frame)
        val = float(frame["Value (USD)"].sum()) if not frame.empty else 0.0
        vol = float(frame["Volume (m³)"].dropna().sum()) if ("Volume (m³)" in frame.columns and not frame.empty) else 0.0
        avg = (val / vol) if vol > 0 else 0.0
        return n, vol, val, avg

    def _pct(a: float, b: float) -> float | None:
        return ((b - a) / a) if a else None

    p_n, p_vol, p_val, p_avg = _agg(prior_df)
    r_n, r_vol, r_val, r_avg = _agg(recent_df)

    ws.cell(4, 1, "Period Overview").font = FONT_SECTION
    headers = ["Metric", prior_lbl, recent_lbl, "Change", "% Change"]
    for ci, h in enumerate(headers, start=1):
        c = ws.cell(5, ci, h)
        c.font, c.fill, c.alignment, c.border = FONT_HEADER, FILL_HEADER, ALIGN_CENTER, BORDER_CELL
    overview_rows = [
        ("Shipments", p_n, r_n, r_n - p_n, _pct(p_n, r_n), FMT_INT),
        ("Volume (m³)", p_vol, r_vol, r_vol - p_vol, _pct(p_vol, r_vol), FMT_M3),
        ("Value (USD)", p_val, r_val, r_val - p_val, _pct(p_val, r_val), FMT_USD0),
        ("Avg Price ($/m³)", p_avg, r_avg, r_avg - p_avg, _pct(p_avg, r_avg), FMT_USD),
    ]
    for idx, (lbl, pv, rv, diff, pct, fmt) in enumerate(overview_rows, start=6):
        ws.cell(idx, 1, lbl).font = FONT_BOLD
        for ci, v in ((2, pv), (3, rv), (4, diff)):
            c = ws.cell(idx, ci, v)
            c.font, c.number_format, c.alignment, c.border = FONT_BODY, fmt, ALIGN_RIGHT, BORDER_CELL
        cp = ws.cell(idx, 5, pct)
        cp.font, cp.number_format, cp.alignment, cp.border = FONT_BOLD, FMT_PCT, ALIGN_RIGHT, BORDER_CELL
        ws.cell(idx, 1).border = BORDER_CELL

    # Customers YoY
    row_ptr = 12
    ws.cell(row_ptr, 1, "Top Customers — Period Comparison").font = FONT_SECTION
    row_ptr += 1
    c_headers = ["Customer", f"{prior_lbl} Value", f"{recent_lbl} Value", "Value Delta", "% Change", "Status"]
    for ci, h in enumerate(c_headers, start=1):
        c = ws.cell(row_ptr, ci, h)
        c.font, c.fill, c.alignment, c.border = FONT_HEADER, FILL_HEADER, ALIGN_CENTER, BORDER_CELL
    row_ptr += 1

    p_cust = prior_df.groupby("Purchaser")["Value (USD)"].sum().to_dict() if not prior_df.empty else {}
    r_cust = recent_df.groupby("Purchaser")["Value (USD)"].sum().to_dict() if not recent_df.empty else {}
    all_custs = sorted(set(p_cust) | set(r_cust), key=lambda k: r_cust.get(k, 0.0) + p_cust.get(k, 0.0), reverse=True)[:25]
    for i, name in enumerate(all_custs):
        pv, rv = float(p_cust.get(name, 0.0)), float(r_cust.get(name, 0.0))
        status = "New" if pv == 0 and rv > 0 else ("Quiet" if rv == 0 and pv > 0 else ("Growing" if rv >= pv else "Declining"))
        fill = FILL_ZEBRA if i % 2 == 1 else None
        vals = [name, pv, rv, rv - pv, _pct(pv, rv), status]
        fmts = {2: FMT_USD0, 3: FMT_USD0, 4: FMT_USD0, 5: FMT_PCT}
        for ci, v in enumerate(vals, start=1):
            c = ws.cell(row_ptr, ci, v)
            c.font, c.border = FONT_BODY, BORDER_CELL
            if fill:
                c.fill = fill
            if ci in fmts:
                c.number_format = fmts[ci]
                c.alignment = ALIGN_RIGHT
            else:
                c.alignment = ALIGN_LEFT
        row_ptr += 1

    # Species / Panels YoY
    row_ptr += 2
    ws.cell(row_ptr, 1, "Species / Panels — Volume & Price Shift").font = FONT_SECTION
    row_ptr += 1
    s_headers = ["Species / Panel", f"{prior_lbl} m³", f"{recent_lbl} m³", f"{prior_lbl} $/m³", f"{recent_lbl} $/m³", "Price % Shift", f"{recent_lbl} Value"]
    for ci, h in enumerate(s_headers, start=1):
        c = ws.cell(row_ptr, ci, h)
        c.font, c.fill, c.alignment, c.border = FONT_HEADER, FILL_HEADER, ALIGN_CENTER, BORDER_CELL
    row_ptr += 1

    def _sp_map(frame: pd.DataFrame) -> dict[str, tuple[float, float]]:
        if frame.empty:
            return {}
        g = frame.groupby("Species").agg(val=("Value (USD)", "sum"), vol=("Volume (m³)", "sum"))
        return {str(k): (float(r["vol"]), float(r["val"])) for k, r in g.iterrows()}

    p_sp, r_sp = _sp_map(prior_df), _sp_map(recent_df)
    all_sp = sorted(set(p_sp) | set(r_sp), key=lambda k: r_sp.get(k, (0, 0))[1] + p_sp.get(k, (0, 0))[1], reverse=True)[:25]
    for i, sp in enumerate(all_sp):
        pvol, pval = p_sp.get(sp, (0.0, 0.0))
        rvol, rval = r_sp.get(sp, (0.0, 0.0))
        pp = (pval / pvol) if pvol > 0 else None
        rp = (rval / rvol) if rvol > 0 else None
        pshift = ((rp - pp) / pp) if (pp and rp) else None
        fill = FILL_ZEBRA if i % 2 == 1 else None
        vals = [sp, pvol, rvol, pp, rp, pshift, rval]
        fmts = {2: FMT_M3, 3: FMT_M3, 4: FMT_USD, 5: FMT_USD, 6: FMT_PCT, 7: FMT_USD0}
        for ci, v in enumerate(vals, start=1):
            c = ws.cell(row_ptr, ci, v)
            c.font, c.border = FONT_BODY, BORDER_CELL
            if fill:
                c.fill = fill
            if ci in fmts:
                c.number_format = fmts[ci]
                c.alignment = ALIGN_RIGHT
            else:
                c.alignment = ALIGN_LEFT
        row_ptr += 1

    for ci, w in enumerate((30, 16, 16, 15, 15, 14, 16), start=1):
        ws.column_dimensions[get_column_letter(ci)].width = w


# ---------------------------------------------------------------------------
# Sheets per product family
# ---------------------------------------------------------------------------

FAMILY_VIEWS = {
    "by_customer": "By Customer",
    "by_supplier": "By Supplier",
    "by_species": "Price Guide",
    "monthly": "Monthly",
    "yoy": "YoY Comparison",
}


def build_family_views(
    df: pd.DataFrame,
    views: list[str],
    next_sheet: Callable[[str], Worksheet],
    title: str,
    subtitle: str,
    date_range: str,
) -> None:
    """The per-product sheets, product by product (all sawn timber sheets, then all veneer ...)."""
    families = families_in(df) or ["Sawn timber"]
    many = len(families) > 1
    for family in families:
        g = df[df["Family"] == family] if not df.empty else df
        label = f"{title} — {family.lower()}" if many else title
        for view in views:
            base = FAMILY_VIEWS[view]
            if view in ("monthly", "yoy") and len(months_in(g)) < 2:
                continue
            ws = next_sheet(f"{SHORT_FAMILY[family]} - {base}" if many else base)
            heading = f"{label} — {base.lower()}"
            if view == "by_customer":
                build_partner_sheet(ws, g, family, "Purchaser", heading, subtitle, date_range)
            elif view == "by_supplier":
                build_partner_sheet(ws, g, family, "Supplier", heading, subtitle, date_range)
            elif view == "by_species":
                build_price_guide(ws, g, family, heading, subtitle, date_range)
            elif view == "yoy":
                build_yoy(ws, g, family, heading, subtitle, date_range)
            else:
                build_monthly(ws, g, family, heading, subtitle, date_range)
            style_tab(ws)
