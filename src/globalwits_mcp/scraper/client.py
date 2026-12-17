"""Playwright client for GlobalWits GTIS6.0 Trade Search: fetches every shipment that matches a query."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import time
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from globalwits_mcp import jobs
from globalwits_mcp.config import GlobalWitsSettings, get_settings
from globalwits_mcp.reporting.trade_store import PieceStore, month_end, months_between
from globalwits_mcp.scraper.auth import CHROME_USER_AGENT, ensure_session
from globalwits_mcp.scraper.browser import open_browser
from globalwits_mcp.scraper.export_parser import parse_export_file, parse_records_from_dicts
from globalwits_mcp.scraper.models import (
    CompanyProfile,
    PartnerSummary,
    RateLimitedError,
    SearchQuery,
    SessionExpiredError,
    ShipmentRecord,
)
from globalwits_mcp.scraper.popups import PopupGuard
from globalwits_mcp.scraper.search_page import (
    IncompleteResultError,
    InterruptedSearchError,
    ResultPage,
    TradeSearchPage,
)

MAX_HS_CODES_PER_QUERY = 10  # GTIS6.0: "Up to 10 6-digit HSCODE" per search
# A search with more rows than this is read month by month, so an interruption costs minutes, not hours.
MAX_ROWS_PER_PIECE = 3000
# Below this, reading the result pages is as quick as an Export and does not use up the allowance.
MIN_ROWS_FOR_EXPORT = 300
ATTEMPTS = 3
# The portal's total can move by a row or two while a long result is being read.
TOLERATED_MISSING = 0.005
PROGRESS_EVERY_S = 15.0

Emit = Callable[[str], None]


def hs_batches(codes: list[str], size: int = MAX_HS_CODES_PER_QUERY) -> list[list[str]]:
    """Codes in groups of `size`. Codes are prefixes, so one covered by a shorter code is dropped:
    searching both would return the same shipments twice."""
    kept = [c for c in codes if not any(c != other and c.startswith(other) for other in codes)]
    return [kept[i : i + size] for i in range(0, len(kept), size)] or [[]]


def period_label(query: SearchQuery) -> str:
    if not query.start_date or not query.end_date:
        return "all dates"
    start, end = f"{query.start_date:%b %Y}", f"{query.end_date:%b %Y}"
    return start if start == end else f"{start} to {end}"


def by_month(query: SearchQuery) -> list[SearchQuery]:
    if not query.start_date or not query.end_date:
        return [query]
    return [
        query.model_copy(
            update={"start_date": max(m, query.start_date), "end_date": min(month_end(m), query.end_date)}
        )
        for m in months_between(query.start_date, query.end_date)
    ]


def _first_line(exc: BaseException) -> str:
    """Playwright errors carry a long call log; the first line says what happened."""
    return next(iter(str(exc).splitlines()), "") or type(exc).__name__


@dataclass
class _Piece:
    """One search whose rows are read and saved together."""

    query: SearchQuery
    label: str
    rows: int  # expected


class _Progress:
    """Reports rows read and the time left, at most every few seconds."""

    def __init__(self, emit: Emit, total: int) -> None:
        self.emit = emit
        self.total = total
        self.done = 0
        self.read = 0  # rows read in this run, which is what the speed is based on
        self._started = time.monotonic()
        self._last = 0.0

    def update(self, label: str, in_piece: int, piece_total: int) -> None:
        now = time.monotonic()
        if now - self._last < PROGRESS_EVERY_S:
            return
        self._last = now
        read = self.read + in_piece
        left = ""
        if read and now - self._started > 10:
            seconds = (self.total - self.done - in_piece) * (now - self._started) / read
            left = f", about {max(1, round(seconds / 60))} min left"
        self.emit(f"{label}: {in_piece:,} of {piece_total:,} rows ({self.done + in_piece:,} of {self.total:,} overall{left})")

    def finished(self, rows: int, *, read: bool) -> None:
        self.done += rows
        self.read += rows if read else 0


class GlobalWitsClient:
    """High-level async client for querying GlobalWits GTIS6.0 trade data."""

    def __init__(self, settings: GlobalWitsSettings | None = None) -> None:
        self.settings = settings or get_settings()

    def _require_storage_state(self) -> Path:
        path = self.settings.storage_state_path
        if not path.exists():
            raise SessionExpiredError(
                f"No saved GlobalWits session at {path}. "
                "Run `python -m globalwits_mcp.scraper.auth login` first."
            )
        return path

    async def search_shipments(
        self,
        query: SearchQuery,
        on_progress: Emit | None = None,
        headless: bool | None = None,
    ) -> list[ShipmentRecord]:
        """Every shipment matching `query` (or the newest `query.limit` per HS batch, up to the limit).

        HS codes are searched at most 10 at a time. Large results are read month by month, and each
        finished piece is saved at once: if the run stops, the next run with the same filters
        continues from there. The number of rows is checked against the portal's own total.
        """
        async with jobs.portal_file_lock(on_progress):
            return await self._search_shipments(query, on_progress, headless)

    async def _search_shipments(
        self, query: SearchQuery, on_progress: Emit | None, headless: bool | None
    ) -> list[ShipmentRecord]:
        # Signs in automatically first when the session has expired and credentials are in .env
        auth_status = await ensure_session(self.settings, on_progress=on_progress)
        if not auth_status.authenticated:
            raise SessionExpiredError(auth_status.message)
        state_path = self._require_storage_state()

        emit: Emit = on_progress or (lambda _msg: None)
        run_headless = self.settings.headless if headless is None else headless
        async with async_playwright() as pw:
            emit("Opening GlobalWits Trade Search...")
            async with open_browser(
                pw,
                self.settings,
                headless=run_headless,
                storage_state=state_path,
                emit=emit,
                viewport={"width": 1440, "height": 1100},
                user_agent=CHROME_USER_AGENT,
                accept_downloads=True,
            ) as (context, page):
                page.set_default_timeout(self.settings.timeout_ms)
                # Portal notices and promos would cover the buttons; close them as they appear.
                guard = await PopupGuard(page, context, emit).start()
                portal = TradeSearchPage(
                    page, context, guard, self.settings, emit, state_path=state_path, headless=run_headless
                )
                await portal.open()
                if query.limit is not None:
                    return await self._fetch_newest(portal, query, query.limit)
                return await self._fetch_all(portal, query, emit)

    def _batches(self, query: SearchQuery) -> list[tuple[str, SearchQuery]]:
        batches = hs_batches(query.all_hs_codes)
        return [
            (
                f"HS batch {i}/{len(batches)}" if len(batches) > 1 else period_label(query),
                query.model_copy(update={"hs_code": None, "hs_codes": codes}),
            )
            for i, codes in enumerate(batches, start=1)
        ]

    async def _fetch_newest(self, portal: TradeSearchPage, query: SearchQuery, limit: int) -> list[ShipmentRecord]:
        records: list[ShipmentRecord] = []
        for label, batch in self._batches(query):
            records += await self._read(portal, _Piece(batch, label, 0), limit=limit - len(records))
            if len(records) >= limit:
                break
        return records[:limit]

    async def _fetch_all(self, portal: TradeSearchPage, query: SearchQuery, emit: Emit) -> list[ShipmentRecord]:
        saved = PieceStore(self.settings.state_dir / "trade_store" / "unfinished")
        used: list[SearchQuery] = []
        records: list[ShipmentRecord] = []

        def keep(piece_query: SearchQuery, rows: list[ShipmentRecord]) -> None:
            saved.save(piece_query, rows)
            used.append(piece_query)
            records.extend(rows)

        def reuse(piece_query: SearchQuery) -> int | None:
            rows = saved.load(piece_query)
            if rows is None:
                return None
            used.append(piece_query)
            records.extend(rows)
            return len(rows)

        label = "Counting"
        try:
            # First count every batch, so the progress can say how much is left.
            pieces: list[_Piece] = []
            reused = 0
            for label, batch in self._batches(query):
                found = reuse(batch)
                if found is not None:
                    reused += found
                    continue
                first = await self._count(portal, batch, label)
                if first.total <= len(first.rows):
                    keep(batch, parse_records_from_dicts(first.rows))
                elif first.total <= MAX_ROWS_PER_PIECE or len(by_month(batch)) == 1:
                    pieces.append(_Piece(batch, label, first.total))
                else:
                    months = by_month(batch)
                    # The share of each month is not known yet; spread the total for the estimate.
                    prefix = "" if label == period_label(batch) else f"{label}, "
                    pieces += [_Piece(m, prefix + period_label(m), first.total // len(months)) for m in months]
            progress = _Progress(emit, len(records) + sum(p.rows for p in pieces))
            progress.finished(len(records), read=False)
            if pieces:
                emit(f"{period_label(query)}: about {progress.total:,} rows to collect in {len(pieces)} part(s)")

            for piece in pieces:
                label = piece.label
                found = reuse(piece.query)
                if found is None:
                    rows = await self._read(portal, piece, progress=progress)
                    keep(piece.query, rows)
                    found = len(rows)
                    progress.finished(found, read=True)
                else:
                    reused += found
                    progress.finished(found, read=False)
                progress.total += found - piece.rows
            if reused:
                emit(f"Reused {reused:,} rows saved by the run that stopped earlier")
        except (PlaywrightError, RuntimeError, TimeoutError) as exc:
            if not used:
                raise
            note = (
                f"Stopped at {label}. The {len(records):,} rows collected so far are saved: "
                "run the same report again and it continues from there."
            )
            kind = type(exc) if isinstance(exc, (SessionExpiredError, RateLimitedError)) else RuntimeError
            raise kind(f"{_first_line(exc)} {note}") from exc
        saved.discard(used)  # only an unfinished run leaves pieces behind
        return records

    async def _count(self, portal: TradeSearchPage, query: SearchQuery, label: str) -> ResultPage:
        return await self._retrying(portal, label, lambda: portal.search(query))

    async def _read(
        self,
        portal: TradeSearchPage,
        piece: _Piece,
        *,
        limit: int | None = None,
        progress: _Progress | None = None,
    ) -> list[ShipmentRecord]:
        collected: dict[str, dict[str, Any]] = {}  # kept between attempts, so an unlock costs no rows

        async def attempt() -> list[ShipmentRecord]:
            first = await portal.search(piece.query)
            worth_it = first.total >= MIN_ROWS_FOR_EXPORT and (limit is None or limit >= first.total)
            if worth_it and portal.export_fits(piece.query, first.total):
                exported = await portal.export(first.total)
                if exported is not None:
                    return exported
            on_rows = (lambda got, of: progress.update(piece.label, got, of)) if progress else None
            try:
                rows = await portal.read_all(first, limit=limit, on_rows=on_rows, rows=collected)
            except InterruptedSearchError:
                collected.clear()
                raise
            except IncompleteResultError as exc:
                collected.clear()
                missing = exc.expected - len(exc.rows)
                if missing > max(1, exc.expected * TOLERATED_MISSING):
                    raise
                portal.emit(f"{piece.label}: {exc}; continuing without the missing {missing}")
                rows = exc.rows
            return parse_records_from_dicts(rows)

        return await self._retrying(portal, piece.label, attempt, rows_read=lambda: len(collected))

    async def _retrying(self, portal: TradeSearchPage, label: str, attempt, rows_read: Callable[[], int] = lambda: 0):
        """Run `attempt`, reloading Trade Search and starting it again if the page misbehaves.

        Gives up after ATTEMPTS failures in a row that brought no new rows.
        """
        failures = before = 0
        while True:
            try:
                return await attempt()
            except (SessionExpiredError, RateLimitedError):
                raise  # the user has to act
            except (PlaywrightError, RuntimeError, TimeoutError) as exc:
                now = rows_read()
                failures = 1 if now > before else failures + 1
                before = now
                if failures >= ATTEMPTS:
                    raise
                portal.emit(f"{label}: trying again ({_first_line(exc)})")
                await portal.open()

    def load_local_export(self, file_path: str | Path) -> list[ShipmentRecord]:
        """Parse an already-downloaded GTIS6.0 Excel/CSV export file."""
        return parse_export_file(Path(file_path))

    @staticmethod
    def aggregate_company_profile(
        company_name: str,
        records: list[ShipmentRecord],
        role: str = "buyer",
    ) -> CompanyProfile:
        """Compute a structured CompanyProfile from a list of ShipmentRecords."""
        partner_stats: dict[str, dict[str, float]] = defaultdict(
            lambda: {"shipments": 0, "value": 0.0, "weight": 0.0}
        )
        hs_counts: Counter[str] = Counter()
        countries: set[str] = set()
        dates = [r.shipment_date for r in records if r.shipment_date is not None]

        total_value = 0.0
        total_weight = 0.0

        for rec in records:
            val = rec.value_usd or 0.0
            wt = rec.weight_kg or 0.0
            total_value += val
            total_weight += wt

            partner = rec.exporter if role == "buyer" else rec.importer
            if partner:
                partner_stats[partner]["shipments"] += 1
                partner_stats[partner]["value"] += val
                partner_stats[partner]["weight"] += wt

            if rec.hs_code:
                hs_counts[rec.hs_code] += 1
            if rec.origin_country:
                countries.add(rec.origin_country)
            if rec.destination_country:
                countries.add(rec.destination_country)

        top_partners = [
            PartnerSummary(
                name=name,
                shipments=int(stats["shipments"]),
                total_value_usd=round(stats["value"], 2),
                total_weight_kg=round(stats["weight"], 2),
            )
            for name, stats in sorted(
                partner_stats.items(),
                key=lambda item: (item[1]["value"], item[1]["shipments"]),
                reverse=True,
            )[:15]
        ]

        top_hs = [
            {"hs_code": code, "shipments": count}
            for code, count in hs_counts.most_common(10)
        ]

        return CompanyProfile(
            company_name=company_name,
            role=role,
            total_shipments=len(records),
            total_value_usd=round(total_value, 2),
            total_weight_kg=round(total_weight, 2),
            first_shipment_date=min(dates) if dates else None,
            last_shipment_date=max(dates) if dates else None,
            top_partners=top_partners,
            top_hs_codes=top_hs,
            active_countries=sorted(countries),
        )
