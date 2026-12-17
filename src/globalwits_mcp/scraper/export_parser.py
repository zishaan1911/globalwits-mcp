"""Normalize GlobalWits GTIS6.0 exported Excel/CSV files and JSON rows into ShipmentRecords."""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from globalwits_mcp.scraper.models import ShipmentRecord

# Map canonical field names -> candidate GTIS6.0 English & Chinese header aliases (lowercased)
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "shipment_date": (
        "dates",
        "date",
        "shipment date",
        "arrival date",
        "trade date",
        "declaration date",
        "日期",
        "交易日期",
        "到港日期",
        "申报日期",
        "进出口日期",
    ),
    "hs_code": (
        "hscode",
        "hscode8",
        "hs code",
        "hs_code",
        "tariff code",
        "海关编码",
        "hs编码",
        "商品编码",
        "税则号",
    ),
    "product_desc": (
        "description of the goods",
        "productdesc1",
        "product description",
        "goods description",
        "product desc",
        "product",
        "description",
        "产品描述",
        "商品描述",
        "货物描述",
        "品名",
    ),
    "importer": (
        "importer1",
        "importer",
        "buyer",
        "consignee",
        "purchaser",
        "采购商",
        "进口商",
        "收货人",
        "买方",
    ),
    "exporter": (
        "exporter1",
        "exporter",
        "supplier",
        "shipper",
        "seller",
        "供应商",
        "出口商",
        "发货人",
        "卖方",
    ),
    "origin_country": (
        "orgcountry",
        "origin country",
        "country of origin",
        "export country",
        "supplier country",
        "原产国",
        "起运国",
        "出口国",
        "来源国",
    ),
    "destination_country": (
        "descountry",
        "destination country",
        "import country",
        "buyer country",
        "dest country",
        "目的国",
        "进口国",
        "采购国",
    ),
    "origin_port": (
        "port of departure",
        "origin port",
        "port of loading",
        "loading port",
        "departure port",
        "起运港",
        "装货港",
        "出口港",
    ),
    "destination_port": (
        "port of destination",
        "destination port",
        "port of discharge",
        "unloading port",
        "arrival port",
        "目的港",
        "卸货港",
        "进口港",
    ),
    "quantity": (
        "quantity",
        "qty",
        "数量",
        "件数",
    ),
    "quantity_unit": (
        "unit",
        "quantity unit",
        "qty unit",
        "单位",
        "数量单位",
    ),
    "weight_kg": (
        "wt",
        "weight",
        "weight(kg)",
        "weight (kg)",
        "gross weight",
        "net weight",
        "weight_kg",
        "重量",
        "净重",
        "毛重",
        "重量(kg)",
    ),
    "value_usd": (
        "total($)",
        "totalprice",
        "value",
        "value(usd)",
        "value (usd)",
        "amount",
        "amount(usd)",
        "amount (usd)",
        "fob",
        "cif",
        "cif value",
        "fob value",
        "value_usd",
        "金额",
        "金额(美元)",
        "美元金额",
        "交易金额",
    ),
    "bill_of_lading": (
        "bill of ladingnumber",
        "declaratio nnumber",
        "bid",
        "bill of lading",
        "b/l",
        "bl no",
        "bill_of_lading",
        "提单号",
        "运单号",
    ),
}


def _normalize_header(col: Any) -> str:
    return re.sub(r"\s+", " ", str(col).strip().lower())


def _resolve_column_map(columns: list[Any]) -> dict[str, Any]:
    """Match source dataframe/dict columns to canonical ShipmentRecord fields."""
    normalized = {_normalize_header(c): c for c in columns}
    mapping: dict[str, Any] = {}
    for canonical, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            if alias in normalized:
                mapping[canonical] = normalized[alias]
                break
        if canonical not in mapping:
            # Substring fallback (e.g. "Importer Name (EN)" -> "importer")
            for norm_col, orig_col in normalized.items():
                if any(alias in norm_col for alias in aliases):
                    mapping[canonical] = orig_col
                    break
    return mapping


def _parse_date(val: Any) -> date | None:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    text = str(val).strip()
    if not text or text.lower() in ("nan", "nat", "none", "-"):
        return None
    parsed = pd.to_datetime(text, errors="coerce")
    if pd.isna(parsed):
        return None
    return parsed.date()


def _parse_float(val: Any) -> float | None:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    cleaned = re.sub(r"[^\d.\-]", "", str(val).replace(",", ""))
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _parse_str(val: Any) -> str:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return ""
    text = str(val).strip()
    return "" if text.lower() in ("nan", "none") else text


def parse_dataframe(df: pd.DataFrame) -> list[ShipmentRecord]:
    """Convert a pandas DataFrame from a GTIS6.0 export into ShipmentRecord objects."""
    if df.empty:
        return []
    col_map = _resolve_column_map(list(df.columns))
    records: list[ShipmentRecord] = []

    for row_dict in df.to_dict(orient="records"):
        def _get(field: str) -> Any:
            src_col = col_map.get(field)
            return row_dict.get(src_col) if src_col is not None else None

        records.append(
            ShipmentRecord(
                shipment_date=_parse_date(_get("shipment_date")),
                hs_code=_parse_str(_get("hs_code")),
                product_desc=_parse_str(_get("product_desc")),
                importer=_parse_str(_get("importer")),
                exporter=_parse_str(_get("exporter")),
                origin_country=_parse_str(_get("origin_country")),
                destination_country=_parse_str(_get("destination_country")),
                origin_port=_parse_str(_get("origin_port")),
                destination_port=_parse_str(_get("destination_port")),
                quantity=_parse_float(_get("quantity")),
                quantity_unit=_parse_str(_get("quantity_unit")),
                weight_kg=_parse_float(_get("weight_kg")),
                value_usd=_parse_float(_get("value_usd")),
                bill_of_lading=_parse_str(_get("bill_of_lading")),
                raw={str(k): (None if isinstance(v, float) and pd.isna(v) else v) for k, v in row_dict.items()},
            )
        )
    return records


_HIGHLIGHT = re.compile(r"</?font[^>]*>|</f\b[^>]*>?", re.IGNORECASE)


def _unhighlight(value: Any) -> Any:
    """GTIS6.0 wraps the words a search matched in <font color="red">...</font>; keep only the text."""
    return _HIGHLIGHT.sub("", value) if isinstance(value, str) and "<f" in value.lower() else value


def parse_records_from_dicts(rows: list[dict[str, Any]]) -> list[ShipmentRecord]:
    """Convert a list of raw JSON dicts into normalized ShipmentRecord objects."""
    if not rows:
        return []
    return parse_dataframe(pd.DataFrame([{k: _unhighlight(v) for k, v in row.items()} for row in rows]))


def parse_export_file(path: Path) -> list[ShipmentRecord]:
    """Load and normalize a GTIS6.0 exported .xlsx, .xls, or .csv file."""
    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xlsm", ".xls"):
        df = pd.read_excel(path)
    elif suffix == ".csv":
        try:
            df = pd.read_csv(path, encoding="utf-8-sig")
        except UnicodeDecodeError:
            df = pd.read_csv(path, encoding="gb18030")
    else:
        raise ValueError(f"Unsupported GTIS6.0 export file format: {path.suffix}")
    return parse_dataframe(df)
