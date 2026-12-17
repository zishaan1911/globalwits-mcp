"""Tests for reusing shipments saved by earlier runs, and the whole-month date windows."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from pathlib import Path

from globalwits_mcp.reporting.templates import resolve_date_window
from globalwits_mcp.reporting.trade_store import PieceStore, TradeStore, fetch_with_store, query_key
from globalwits_mcp.scraper.models import SearchQuery, ShipmentRecord


def _rec(d: date, value: float = 100.0) -> ShipmentRecord:
    return ShipmentRecord(shipment_date=d, hs_code="440791", importer="Buyer", exporter="Seller", value_usd=value)


def _query(start: date, end: date, limit: int | None = None) -> SearchQuery:
    return SearchQuery(hs_codes=["440791"], destination_countries=["INDONESIA"], start_date=start, end_date=end, limit=limit)


class FakePortal:
    """Answers with one shipment on the 15th of every month in the asked range."""

    def __init__(self) -> None:
        self.asked: list[tuple[date, date]] = []

    async def __call__(self, q: SearchQuery) -> list[ShipmentRecord]:
        self.asked.append((q.start_date, q.end_date))
        out, d = [], date(q.start_date.year, q.start_date.month, 15)
        while d <= q.end_date:
            out.append(_rec(d))
            d = date(d.year + d.month // 12, d.month % 12 + 1, 15)
        return out


def test_whole_month_windows() -> None:
    assert resolve_date_window("previous_12_months", date(2027, 1, 1)) == (date(2026, 1, 1), date(2026, 12, 31))
    assert resolve_date_window("previous_6_months", date(2026, 12, 14)) == (date(2026, 6, 1), date(2026, 11, 30))


def test_key_ignores_dates_and_limit() -> None:
    a = _query(date(2026, 1, 1), date(2026, 12, 31))
    b = _query(date(2025, 1, 1), date(2025, 6, 30), limit=5)
    assert query_key(a) == query_key(b)
    assert query_key(a) != query_key(a.model_copy(update={"destination_countries": ["MALAYSIA"]}))


async def test_second_run_fetches_only_months_not_final(tmp_path: Path) -> None:
    store, portal = TradeStore(tmp_path), FakePortal()

    # 1 Jan 2027: one query for the whole year, saved month by month.
    recs, stats = await fetch_with_store(store, _query(date(2026, 1, 1), date(2026, 12, 31)), portal, today=date(2027, 1, 1))
    assert len(recs) == 12
    assert portal.asked == [(date(2026, 1, 1), date(2026, 12, 31))]
    assert stats["reused_months"] == []

    # 1 Feb 2027: Feb-Oct 2026 were fetched 60+ days after they ended, so only Nov, Dec 2026 & Jan 2027 are fetched.
    portal.asked.clear()
    recs, stats = await fetch_with_store(store, _query(date(2026, 2, 1), date(2027, 1, 31)), portal, today=date(2027, 2, 1))
    assert portal.asked == [(date(2026, 11, 1), date(2027, 1, 31))]
    assert stats["reused_months"][0] == "2026-02" and stats["reused_months"][-1] == "2026-10"
    assert sorted(r.shipment_date for r in recs) == [date(2026 + (m > 12), (m - 1) % 12 + 1, 15) for m in range(2, 14)]


async def test_a_cut_off_fetch_is_never_final(tmp_path: Path) -> None:
    store, portal = TradeStore(tmp_path), FakePortal()
    q = _query(date(2026, 1, 1), date(2026, 3, 31), limit=1)  # 1 row per month == the per-query limit
    await fetch_with_store(store, q, portal, today=date(2026, 12, 1))
    portal.asked.clear()
    await fetch_with_store(store, q, portal, today=date(2026, 12, 2))
    assert portal.asked == [(date(2026, 1, 1), date(2026, 3, 31))]


async def test_mid_month_end_is_not_saved_as_a_whole_month(tmp_path: Path) -> None:
    store, portal = TradeStore(tmp_path), FakePortal()
    q = _query(date(2026, 1, 1), date(2026, 3, 10))
    await fetch_with_store(store, q, portal, today=date(2026, 9, 1))
    key = query_key(q)
    assert store.is_final(key, date(2026, 1, 1)) and not store.load_month(key, date(2026, 3, 1))


async def test_months_saved_by_the_old_fetch_are_fetched_again(tmp_path: Path) -> None:
    """Before format version 2, a "complete" month could lack countries, HS codes and rows past 1000."""
    store, portal = TradeStore(tmp_path), FakePortal()
    q = _query(date(2026, 1, 1), date(2026, 1, 31))
    await fetch_with_store(store, q, portal, today=date(2026, 12, 1))
    path = tmp_path / query_key(q) / "2026-01.json"
    old = json.loads(path.read_text(encoding="utf-8"))
    del old["version"]
    path.write_text(json.dumps(old), encoding="utf-8")
    assert not store.is_final(query_key(q), date(2026, 1, 1))
    await fetch_with_store(store, q, portal, today=date(2026, 12, 2))
    assert len(portal.asked) == 2 and store.is_final(query_key(q), date(2026, 1, 1))


def test_pieces_are_kept_per_period_and_expire(tmp_path: Path) -> None:
    pieces = PieceStore(tmp_path)
    jan, feb = _query(date(2026, 1, 1), date(2026, 1, 31)), _query(date(2026, 2, 1), date(2026, 2, 28))
    pieces.save(jan, [_rec(date(2026, 1, 15))])
    assert len(pieces.load(jan) or []) == 1 and pieces.load(feb) is None

    path = next(tmp_path.glob("*.json"))
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, "saved_at": (datetime.now() - timedelta(days=11)).isoformat()}), encoding="utf-8")
    assert pieces.load(jan) is None
