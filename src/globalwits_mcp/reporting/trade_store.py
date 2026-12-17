"""Shipments saved from earlier report runs, month by month, so a recurring report fetches only what is new.

A template with `reuse_saved_data: true` keeps every month it fetches under
.state/trade_store/<query key>/<YYYY-MM>.json. The next run reuses the months that are final and
fetches the rest in one query. Customs records keep arriving for weeks after a month ends, so a
month counts as final only when it was fetched at least FINAL_AFTER_DAYS after it ended, and only
when that fetch was not cut off by the row limit.

A run that stops halfway (an error, a locked session, a cancelled job) leaves its finished pieces in
.state/trade_store/unfinished/, and the next run with the same filters continues from them.

The key covers everything that decides which shipments match (HS codes, countries, parties,
direction, description), not the dates or the row limit, so the same filters share one store.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from globalwits_mcp.scraper.models import SearchQuery, ShipmentRecord

FINAL_AFTER_DAYS = 60
# Months saved without this version came from a fetch that could pick wrong countries, skip HS codes
# and stop at 1000 rows while calling the month complete (fixed 2026-12-16). They are fetched again.
FORMAT_VERSION = 2
# A long run can need several sittings, so the pieces of an unfinished run are kept for a while.
PIECE_MAX_AGE = timedelta(days=10)

Fetch = Callable[[SearchQuery], Awaitable[list[ShipmentRecord]]]


def query_key(query: SearchQuery) -> str:
    parts = {
        "hs": sorted(query.all_hs_codes),
        "origins": sorted(query.all_origin_countries),
        "dests": sorted(query.all_destination_countries),
        "buyer": (query.buyer or "").upper(),
        "supplier": (query.supplier or "").upper(),
        "desc": (query.product_desc or "").upper(),
        "direction": str(getattr(query.direction, "value", query.direction)),
    }
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]


def month_start(d: date) -> date:
    return date(d.year, d.month, 1)


def month_end(d: date) -> date:
    nxt = date(d.year + d.month // 12, d.month % 12 + 1, 1)
    return nxt - timedelta(days=1)


def months_between(start: date, end: date) -> list[date]:
    out, d = [], month_start(start)
    while d <= end:
        out.append(d)
        d = month_end(d) + timedelta(days=1)
    return out


def _write_json(path: Path, data: dict[str, Any]) -> None:
    """Write in one step, so a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


class PieceStore:
    """The finished searches of a run that has not completed yet."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, query: SearchQuery) -> Path:
        period = f"{query.start_date or 'any'}_{query.end_date or 'any'}"
        return self.root / f"{query_key(query)}_{period}.json"

    def save(self, query: SearchQuery, records: list[ShipmentRecord]) -> None:
        _write_json(
            self._path(query),
            {
                "version": FORMAT_VERSION,
                "saved_at": datetime.now().isoformat(timespec="seconds"),
                "records": [r.model_dump(mode="json") for r in records],
            },
        )

    def load(self, query: SearchQuery) -> list[ShipmentRecord] | None:
        path = self._path(query)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data["version"] != FORMAT_VERSION:
                return None
            if datetime.now() - datetime.fromisoformat(data["saved_at"]) > PIECE_MAX_AGE:
                path.unlink(missing_ok=True)
                return None
            return [ShipmentRecord.model_validate(r) for r in data["records"]]
        except (OSError, ValueError, KeyError):
            return None  # missing or damaged: searched again

    def discard(self, queries: list[SearchQuery]) -> None:
        for query in queries:
            self._path(query).unlink(missing_ok=True)


class TradeStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _dir(self, key: str) -> Path:
        return self.root / key

    def _path(self, key: str, month: date) -> Path:
        return self._dir(key) / f"{month:%Y-%m}.json"

    def load_month(self, key: str, month: date) -> dict[str, Any] | None:
        path = self._path(key, month)
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None  # a damaged file is fetched again

    def is_final(self, key: str, month: date) -> bool:
        data = self.load_month(key, month)
        if not data or not data.get("complete") or data.get("version") != FORMAT_VERSION:
            return False
        fetched = date.fromisoformat(str(data.get("fetched_on")))
        return fetched >= month_end(month) + timedelta(days=FINAL_AFTER_DAYS)

    def save_months(
        self, key: str, query: SearchQuery, months: list[date], records: list[ShipmentRecord], *, complete: bool, today: date
    ) -> None:
        folder = self._dir(key)
        folder.mkdir(parents=True, exist_ok=True)
        meta = folder / "query.json"
        if not meta.exists():
            meta.write_text(
                query.model_dump_json(include={"hs_codes", "origin_countries", "destination_countries", "buyer", "supplier", "product_desc", "direction"}, indent=2),
                encoding="utf-8",
            )
        by_month: dict[date, list[dict[str, Any]]] = {m: [] for m in months}
        for r in records:
            if r.shipment_date is None:
                continue
            m = month_start(r.shipment_date)
            if m in by_month:
                by_month[m].append(r.model_dump(mode="json"))
        for m, rows in by_month.items():
            _write_json(
                self._path(key, m),
                {
                    "version": FORMAT_VERSION,
                    "month": f"{m:%Y-%m}",
                    "fetched_on": today.isoformat(),
                    "complete": complete,
                    "records": rows,
                },
            )

    def records(self, key: str, month: date) -> list[ShipmentRecord]:
        data = self.load_month(key, month) or {}
        return [ShipmentRecord.model_validate(r) for r in data.get("records", [])]


async def fetch_with_store(
    store: TradeStore,
    query: SearchQuery,
    fetch: Fetch,
    *,
    today: date | None = None,
    progress: Callable[[str], None] | None = None,
) -> tuple[list[ShipmentRecord], dict[str, Any]]:
    """The shipments for `query`'s date range: final months from the store, the rest fetched in one query."""
    today = today or date.today()
    if query.start_date is None or query.end_date is None:
        return await fetch(query), {"reused_months": [], "fetched_from": None}

    key = query_key(query)
    months = months_between(query.start_date, query.end_date)
    final = [m for m in months if store.is_final(key, m)]
    # Fetch from the first month that is not final onwards; older final months come from the store.
    pending = [m for m in months if m not in final]
    reused = [m for m in months if m in final and (not pending or m < pending[0])]

    fetched: list[ShipmentRecord] = []
    if pending:
        fetch_from = pending[0]
        fetch_months = [m for m in months if m >= fetch_from]
        if progress:
            note = f", reusing {len(reused)} saved month(s)" if reused else ""
            progress(f"Fetching {len(fetch_months)} month(s) ({fetch_from:%b %Y} to {query.end_date:%b %Y}){note}")
        # One query for the whole range: the fetch splits it up itself when there are many rows, and
        # saves its own progress, so a stopped run continues instead of starting over.
        fetched = await fetch(query.model_copy(update={"start_date": max(fetch_from, query.start_date)}))
        complete = query.limit is None or len(fetched) < query.limit
        # Only months the query covered from the first to the last day.
        whole = [m for m in fetch_months if m >= query.start_date and month_end(m) <= query.end_date]
        store.save_months(key, query, whole, fetched, complete=complete, today=today)
    elif progress:
        progress(f"All {len(months)} months reused from saved data")

    saved = [r for m in reused for r in store.records(key, m)]
    combined = [
        r for r in saved + fetched
        if r.shipment_date is None or query.start_date <= r.shipment_date <= query.end_date
    ]
    return combined, {
        "store_key": key,
        "reused_months": [f"{m:%Y-%m}" for m in reused],
        "fetched_from": f"{pending[0]:%Y-%m}" if pending else None,
        "checked_at": datetime.now().isoformat(timespec="seconds"),
    }
