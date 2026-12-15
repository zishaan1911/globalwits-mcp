"""Company 360° Dossier Excel workbook builder with AI commercial brief."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.utils import get_column_letter
import pandas as pd

from globalwits_mcp.reporting import theme
from globalwits_mcp.reporting.companies import display_name
from globalwits_mcp.reporting.llm import llm_json, llm_provider
from globalwits_mcp.reporting.specs import spec_for
from globalwits_mcp.reporting.species_classifier import refine_species_by_origin
from globalwits_mcp.scraper.models import ShipmentRecord

DOSSIER_BRIEF_PROMPT = """You are a senior timber trade analyst preparing a commercial 360° dossier for APP Timber.
Given a company's shipment metrics, top counterparties, species/panel specs, and monthly trend, write a sharp,
decision-ready commercial brief.

Respond ONLY with JSON:
{
  "headline": "<1-sentence commercial positioning of this company>",
  "highlights": ["<bullet 1>", "<bullet 2>", "<bullet 3>"],
  "risks": ["<concentration, pricing, or trend risk 1>", "<risk 2>"],
  "negotiation_angles": ["<concrete commercial/negotiation action 1>", "<action 2>"]
}
Keep every bullet concise, specific, and grounded strictly in the provided numbers."""


def _dossier_df(records: list[ShipmentRecord]) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for r in records:
        spec = spec_for(r)
        species = refine_species_by_origin(r.species or "Unspecified Timber", r.origin_country)
        vol = spec.volume_m3 if spec.volume_m3 and spec.volume_m3 > 0 else None
        val = float(r.value_usd or 0.0)
        price_m3 = (val / vol) if (vol and val > 0) else None
        rows.append(
            {
                "Date": r.shipment_date,
                "Month": r.shipment_date.strftime("%Y-%m") if r.shipment_date else "",
                "Customer": display_name(r.importer) or "Unknown",
                "Supplier": display_name(r.exporter) or "Unknown",
                "Product": spec.product or "Timber",
                "Species": species,
                "Origin": (r.origin_country or "").title(),
                "Destination": (r.destination_country or "").title(),
                "Grade": spec.grade or "",
                "Thickness": spec.thickness or "",
                "Volume (m³)": vol,
                "Weight (kg)": float(r.weight_kg or 0.0) if r.weight_kg else None,
                "Value (USD)": val,
                "Price (USD/m³)": price_m3,
                "HS Code": r.hs_code or "",
                "Description": r.product_desc or "",
            }
        )
    return pd.DataFrame(rows)


def _style_banner(ws, title: str, subtitle: str, cols: int) -> None:
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=cols)
    c1 = ws.cell(1, 1, title)
    c1.font = theme.FONT_TITLE
    c1.fill = theme.FILL_TITLE
    c1.alignment = theme.ALIGN_LEFT
    ws.row_dimensions[1].height = 28

    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=cols)
    c2 = ws.cell(2, 1, subtitle)
    c2.font = theme.FONT_SUBTITLE
    c2.fill = theme.FILL_TITLE
    c2.alignment = theme.ALIGN_LEFT
    ws.row_dimensions[2].height = 18


def _write_table(ws, start_row: int, headers: list[str], rows: list[list[Any]], fmts: dict[int, str]) -> int:
    for ci, h in enumerate(headers, start=1):
        cell = ws.cell(start_row, ci, h)
        cell.font = theme.FONT_HEADER
        cell.fill = theme.FILL_HEADER
        cell.alignment = theme.ALIGN_CENTER
        cell.border = theme.BORDER_CELL
    ws.row_dimensions[start_row].height = 22

    r_idx = start_row + 1
    for idx, row in enumerate(rows):
        fill = theme.FILL_ZEBRA if idx % 2 == 1 else None
        for ci, val in enumerate(row, start=1):
            cell = ws.cell(r_idx, ci, val)
            cell.font = theme.FONT_BODY
            cell.border = theme.BORDER_CELL
            if fill:
                cell.fill = fill
            if ci in fmts:
                cell.number_format = fmts[ci]
                cell.alignment = theme.ALIGN_RIGHT
            else:
                cell.alignment = theme.ALIGN_LEFT
        r_idx += 1
    return r_idx


def _autofit(ws, max_width: int = 44) -> None:
    for col in ws.columns:
        col_letter = get_column_letter(col[0].column)
        best = 10
        for cell in col[2:]:
            if cell.value is not None:
                best = max(best, min(max_width, len(str(cell.value)) + 3))
        ws.column_dimensions[col_letter].width = best


async def _generate_dossier_brief(company: str, role: str, payload: dict[str, Any]) -> dict[str, Any]:
    if not llm_provider():
        return {
            "headline": f"{company} ({role}) recorded {payload['shipments']:,} shipments totaling ${payload['total_value_usd']:,.0f}.",
            "highlights": [
                f"Active across {payload['unique_partners']} counterparties and {payload['unique_species']} product/species lines.",
            ],
            "risks": [],
            "negotiation_angles": [],
        }
    try:
        return await llm_json(
            DOSSIER_BRIEF_PROMPT,
            json.dumps({"company": company, "role": role, **payload}, ensure_ascii=False),
            timeout_s=45.0,
        )
    except Exception:
        return {
            "headline": f"{company} ({role}) recorded {payload['shipments']:,} shipments totaling ${payload['total_value_usd']:,.0f}.",
            "highlights": [],
            "risks": [],
            "negotiation_angles": [],
        }


async def build_company_dossier(
    *,
    company_name: str,
    role: str,
    records: list[ShipmentRecord],
    output_path: Path,
    date_range: str = "",
) -> dict[str, Any]:
    """Build a 5-sheet Company 360° Dossier Excel workbook and return its summary dict."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    df = _dossier_df(records)
    total_shipments = len(df)
    total_val = float(df["Value (USD)"].sum()) if not df.empty else 0.0
    total_vol = float(df["Volume (m³)"].dropna().sum()) if not df.empty else 0.0
    total_wt = float(df["Weight (kg)"].dropna().sum()) if not df.empty else 0.0
    avg_price = (total_val / total_vol) if total_vol > 0 else 0.0

    partner_col = "Supplier" if role == "buyer" else "Customer"
    partners_df = (
        df.groupby(partner_col, dropna=False)
        .agg(
            Shipments=("Value (USD)", "count"),
            Volume=("Volume (m³)", "sum"),
            Value=("Value (USD)", "sum"),
            Latest=("Date", "max"),
        )
        .sort_values("Value", ascending=False)
        .reset_index()
        if not df.empty
        else pd.DataFrame(columns=[partner_col, "Shipments", "Volume", "Value", "Latest"])
    )

    specs_df = (
        df.groupby(["Species", "Origin", "Grade", "Thickness"], dropna=False)
        .agg(Shipments=("Value (USD)", "count"), Volume=("Volume (m³)", "sum"), Value=("Value (USD)", "sum"))
        .sort_values("Value", ascending=False)
        .reset_index()
        if not df.empty
        else pd.DataFrame(columns=["Species", "Origin", "Grade", "Thickness", "Shipments", "Volume", "Value"])
    )

    monthly_df = (
        df[df["Month"] != ""]
        .groupby("Month")
        .agg(Shipments=("Value (USD)", "count"), Volume=("Volume (m³)", "sum"), Value=("Value (USD)", "sum"))
        .sort_index()
        .reset_index()
        if not df.empty
        else pd.DataFrame(columns=["Month", "Shipments", "Volume", "Value"])
    )

    brief_input = {
        "date_range": date_range,
        "shipments": total_shipments,
        "total_value_usd": round(total_val, 2),
        "total_volume_m3": round(total_vol, 2),
        "avg_price_m3": round(avg_price, 2),
        "unique_partners": len(partners_df),
        "unique_species": int(df["Species"].nunique()) if not df.empty else 0,
        "top_partners": [
            {"name": str(r[partner_col]), "value_usd": round(float(r["Value"]), 2), "share_pct": round(float(r["Value"]) / total_val * 100, 1) if total_val else 0}
            for _, r in partners_df.head(8).iterrows()
        ],
        "top_specs": [
            {"species": str(r["Species"]), "origin": str(r["Origin"]), "value_usd": round(float(r["Value"]), 2), "avg_usd_m3": round(float(r["Value"]) / float(r["Volume"]), 2) if r["Volume"] else None}
            for _, r in specs_df.head(8).iterrows()
        ],
    }
    brief = await _generate_dossier_brief(company_name, role, brief_input)

    wb = Workbook()
    # 1. Executive Dossier
    ws = wb.active
    ws.title = "Executive Dossier"
    ws.views.sheetView[0].showGridLines = False
    _style_banner(
        ws,
        f"Company 360° Dossier — {company_name}",
        f"Role: {role.title()}  ·  Period: {date_range or 'All dates'}  ·  Generated {datetime.now(timezone.utc):%Y-%m-%d}",
        6,
    )
    kpis = [
        ("Shipments", total_shipments, theme.FMT_INT),
        ("Total Value (USD)", total_val, theme.FMT_USD0),
        ("Total Volume (m³)", total_vol, theme.FMT_M3),
        ("Avg Price ($/m³)", avg_price, theme.FMT_USD),
        (f"{partner_col}s", len(partners_df), theme.FMT_INT),
        ("Species / Panels", brief_input["unique_species"], theme.FMT_INT),
    ]
    for ci, (lbl, val, fmt) in enumerate(kpis, start=1):
        c_lbl = ws.cell(4, ci, lbl)
        c_lbl.font = theme.FONT_KPI_LABEL
        c_lbl.alignment = theme.ALIGN_CENTER
        c_val = ws.cell(5, ci, val)
        c_val.font = theme.FONT_KPI
        c_val.number_format = fmt
        c_val.alignment = theme.ALIGN_CENTER
        c_val.border = theme.BORDER_KPI
    ws.row_dimensions[5].height = 26

    row_ptr = 7
    ws.cell(row_ptr, 1, "AI Commercial Brief").font = theme.FONT_SECTION
    row_ptr += 1
    if brief.get("headline"):
        ws.merge_cells(start_row=row_ptr, start_column=1, end_row=row_ptr, end_column=6)
        c = ws.cell(row_ptr, 1, str(brief["headline"]))
        c.font = theme.FONT_BOLD
        c.fill = theme.FILL_SOFT
        row_ptr += 2
    for heading, key in (("Key Highlights", "highlights"), ("Commercial Risks", "risks"), ("Negotiation & Action Angles", "negotiation_angles")):
        items = [str(x) for x in (brief.get(key) or []) if x]
        if not items:
            continue
        ws.cell(row_ptr, 1, heading).font = theme.FONT_SECTION
        row_ptr += 1
        for item in items:
            ws.merge_cells(start_row=row_ptr, start_column=1, end_row=row_ptr, end_column=6)
            ws.cell(row_ptr, 1, f"• {item}").font = theme.FONT_BODY
            row_ptr += 1
        row_ptr += 1
    _autofit(ws, max_width=28)

    # 2. Partner Roster
    ws_p = wb.create_sheet("Partner Roster")
    _style_banner(ws_p, f"{partner_col} Roster — {company_name}", date_range, 6)
    p_rows = [
        [
            str(r[partner_col]),
            int(r["Shipments"]),
            float(r["Volume"]) if pd.notna(r["Volume"]) else 0.0,
            float(r["Value"]),
            (float(r["Value"]) / total_val) if total_val else 0.0,
            str(r["Latest"] or ""),
        ]
        for _, r in partners_df.iterrows()
    ]
    _write_table(
        ws_p,
        4,
        [partner_col, "Shipments", "Volume (m³)", "Value (USD)", "Share", "Latest Shipment"],
        p_rows,
        {2: theme.FMT_INT, 3: theme.FMT_M3, 4: theme.FMT_USD0, 5: theme.FMT_PCT},
    )
    _autofit(ws_p)

    # 3. Specs & Pricing
    ws_s = wb.create_sheet("Specs & Pricing")
    _style_banner(ws_s, f"Specs & Pricing — {company_name}", date_range, 8)
    s_rows = [
        [
            str(r["Species"]),
            str(r["Origin"]),
            str(r["Grade"]),
            str(r["Thickness"]),
            int(r["Shipments"]),
            float(r["Volume"]) if pd.notna(r["Volume"]) else 0.0,
            float(r["Value"]),
            (float(r["Value"]) / float(r["Volume"])) if r["Volume"] else None,
        ]
        for _, r in specs_df.iterrows()
    ]
    _write_table(
        ws_s,
        4,
        ["Species / Panel", "Origin", "Grade", "Thickness", "Shipments", "Volume (m³)", "Value (USD)", "Avg Price ($/m³)"],
        s_rows,
        {5: theme.FMT_INT, 6: theme.FMT_M3, 7: theme.FMT_USD0, 8: theme.FMT_USD},
    )
    _autofit(ws_s)

    # 4. Monthly Trend
    ws_m = wb.create_sheet("Monthly Trend")
    _style_banner(ws_m, f"Monthly Trend — {company_name}", date_range, 5)
    m_rows = [
        [
            str(r["Month"]),
            int(r["Shipments"]),
            float(r["Volume"]) if pd.notna(r["Volume"]) else 0.0,
            float(r["Value"]),
            (float(r["Value"]) / float(r["Volume"])) if r["Volume"] else None,
        ]
        for _, r in monthly_df.iterrows()
    ]
    _write_table(
        ws_m,
        4,
        ["Month", "Shipments", "Volume (m³)", "Value (USD)", "Avg Price ($/m³)"],
        m_rows,
        {2: theme.FMT_INT, 3: theme.FMT_M3, 4: theme.FMT_USD0, 5: theme.FMT_USD},
    )
    _autofit(ws_m)

    # 5. Shipments
    ws_l = wb.create_sheet("Shipments")
    _style_banner(ws_l, f"Shipments — {company_name}", date_range, 10)
    l_rows = [
        [
            str(r["Date"] or ""),
            str(r["Customer"]),
            str(r["Supplier"]),
            str(r["Species"]),
            str(r["Origin"]),
            str(r["Destination"]),
            float(r["Volume (m³)"]) if pd.notna(r["Volume (m³)"]) else None,
            float(r["Value (USD)"]),
            str(r["HS Code"]),
            str(r["Description"])[:120],
        ]
        for _, r in df.iterrows()
    ]
    _write_table(
        ws_l,
        4,
        ["Date", "Customer", "Supplier", "Species / Panel", "Origin", "Destination", "Volume (m³)", "Value (USD)", "HS Code", "Description"],
        l_rows,
        {7: theme.FMT_M3, 8: theme.FMT_USD0},
    )
    _autofit(ws_l)

    wb.save(output_path)

    insights = [str(brief["headline"])] if brief.get("headline") else []
    insights += [str(x) for x in (brief.get("highlights") or [])[:3]]
    insights += [str(x) for x in (brief.get("negotiation_angles") or [])[:2]]

    return {
        "output_path": str(output_path.resolve()),
        "title": f"Company 360° Dossier — {company_name}",
        "total_shipments": total_shipments,
        "total_value_usd": round(total_val, 2),
        "total_weight_kg": round(total_wt, 2),
        "total_volume_m3": round(total_vol, 2),
        "unique_buyers": int(df["Customer"].nunique()) if not df.empty else 0,
        "unique_suppliers": int(df["Supplier"].nunique()) if not df.empty else 0,
        "unique_species": brief_input["unique_species"],
        "date_range": date_range,
        "sheets": wb.sheetnames,
        "insights": insights,
        "brief": brief,
    }
