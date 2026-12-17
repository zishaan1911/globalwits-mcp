"""Fetching shipments from Trade Search, against a local stand-in for the portal."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import threading

import pandas as pd
import pytest

from globalwits_mcp.config import GlobalWitsSettings
from globalwits_mcp.scraper import client as client_module
from globalwits_mcp.scraper.client import GlobalWitsClient, by_month, hs_batches
from globalwits_mcp.scraper.models import AuthStatus, RateLimitedError, SearchQuery
from globalwits_mcp.scraper.search_page import check_sent_filters

PAGE = (Path(__file__).parent / "fixtures" / "trade_search.html").read_bytes()
COUNTRIES = ("VIETNAM", "MALAYSIA", "CHINA", "GERMANY", "CZECH", "UNKNOWN")


class Portal:
    """Answers like GTIS6.0, from a fixed list of shipments."""

    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.searches: list[dict] = []  # every search it received, without exports
        self.exports = 0
        self.export_allowance = 0
        self.not_exportable = "MALAYSIA"
        self.fail_after: int | None = None  # answer "locked" from this search on

    def add(self, count: int, *, hs: str = "44111400", origin: str = "VIETNAM", dest: str = "GERMANY", month: int = 11) -> None:
        for _ in range(count):
            n = len(self.rows)
            self.rows.append({
                "ParDate": f"row-{n}", "BID": str(n), "Dates": f"2026-{month:02d}-{n % 28 + 1:02d}", "HSCODE": hs,
                "OrgCountry": origin, "DesCountry": dest, "Importer1": "Buyer", "Exporter1": "Seller",
                "ProductDesc1": "MDF", "TotalPrice": "10.0", "WT": "5.0", "QTY": "1", "UNIT": "MTQ",
            })

    def _matching(self, model: dict) -> list[dict]:
        rows = self.rows
        for group in model["SearchModelArr"]:
            for cond in group["SearchCon"]:
                key, values = cond["FieldESKey"][0], cond["FieldValue"]
                if key == "Months":
                    rows = [r for r in rows if values[0] <= r["Dates"][:7].replace("-", "") <= values[1]]
                elif key == "HSCODE":
                    rows = [r for r in rows if r["HSCODE"].startswith(tuple(values))]
                else:
                    rows = [r for r in rows if r[key] in values]
        return rows

    def search(self, model: dict) -> dict:
        rows, paging = self._matching(model), model["PageModel"]
        if paging["IsXls"] == "1":
            self.exports += 1
            if self.exports > self.export_allowance:
                return {"code": -1, "msg": "The number of exports is zero!"}
            self.file = [r for r in rows if r["OrgCountry"] != self.not_exportable][:1000]
            return {"code": 20000, "data": "/export.xlsx"}
        if len(model["SearchModelArr"]) > 1:  # not the page's own search on loading
            self.searches.append(model)
        if self.fail_after is not None and len(self.searches) > self.fail_after:
            return {"code": 50020, "msg": "Too many requests"}
        start = (paging["CurrentPage"] - 1) * paging["PageSize"]
        shown = rows[start : start + paging["PageSize"]]
        return {"code": 20000, "data": json.dumps({"total": len(rows), "responseList": shown})}


@pytest.fixture
def portal(tmp_path: Path, monkeypatch) -> Iterator[Portal]:
    fake = Portal()

    class Handler(BaseHTTPRequestHandler):
        def _send(self, body: bytes, kind: str, **headers: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/export.xlsx":
                out = io.BytesIO()
                pd.DataFrame(fake.file).to_excel(out, index=False)
                self._send(out.getvalue(), "application/octet-stream", Content_Disposition='attachment; filename="export.xlsx"')
            else:
                self._send(PAGE, "text/html; charset=utf-8")

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path.endswith("CountryCode"):
                answer = {"code": 20000, "data": json.dumps([{"Names_en": c} for c in COUNTRIES])}
            else:
                answer = fake.search(json.loads(body)["queryModel"])
            self._send(json.dumps(answer).encode(), "application/json")

        def log_message(self, *_args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fake.url = f"http://127.0.0.1:{server.server_port}"

    async def signed_in(_settings, on_progress=None) -> AuthStatus:
        return AuthStatus(authenticated=True, storage_state_exists=True, portal_url=fake.url, message="ok")

    monkeypatch.setattr(client_module, "ensure_session", signed_in)
    monkeypatch.setattr("globalwits_mcp.scraper.search_page.MIN_PAUSE_S", 0.0)
    monkeypatch.setenv("GLOBALWITS_PROJECT_ROOT", str(tmp_path))
    (tmp_path / ".state").mkdir()
    (tmp_path / ".state" / "storage_state.json").write_text('{"cookies": [], "origins": []}', encoding="utf-8")
    yield fake
    server.shutdown()


def _client(portal: Portal) -> GlobalWitsClient:
    return GlobalWitsClient(GlobalWitsSettings(base_url=portal.url, rate_limit_delay_s=0.0, timeout_ms=5000, headless=True))


def _query(**changes) -> SearchQuery:
    base = dict(
        hs_codes=["441114"], origin_countries=["VIETNAM", "MALAYSIA"], destination_countries=["GERMANY"],
        start_date=date(2026, 11, 1), end_date=date(2026, 11, 30),
    )
    return SearchQuery(**{**base, **changes})


async def test_reads_every_page_at_the_largest_size(portal: Portal) -> None:
    portal.add(95)
    portal.add(40, origin="UNKNOWN")  # not asked for
    records = await _client(portal).search_shipments(_query())
    assert len(records) == 95
    assert {r.origin_country for r in records} == {"VIETNAM"}
    assert [(s["PageModel"]["CurrentPage"], s["PageModel"]["PageSize"]) for s in portal.searches[-4:]] == [
        (1, 30), (2, 30), (3, 30), (4, 30),
    ]


async def test_refused_export_falls_back_to_the_pages(portal: Portal) -> None:
    """The crash of 2026-12-16: the allowance ran out, and cleaning up reopened the filter panel over the Next button."""
    portal.add(320)
    messages: list[str] = []
    records = await _client(portal).search_shipments(_query(hs_codes=["44111400"]), on_progress=messages.append)
    assert len(records) == 320 and portal.exports == 1
    assert any("The number of exports is zero!" in m for m in messages)


async def test_export_is_used_only_when_it_holds_every_row(portal: Portal) -> None:
    portal.export_allowance = 5
    portal.add(310)
    query = _query(hs_codes=["44111400"])
    before = len(portal.searches)
    assert len(await _client(portal).search_shipments(query)) == 310
    assert len(portal.searches) - before == 2 and portal.exports == 1  # counted, searched, exported: no paging

    portal.add(10, origin="MALAYSIA")  # left out of exports without a warning
    assert len(await _client(portal).search_shipments(query)) == 320


async def test_a_stopped_run_continues_where_it_was(portal: Portal, monkeypatch) -> None:
    monkeypatch.setattr(client_module, "MAX_ROWS_PER_PIECE", 50)
    for month in (9, 10, 11):
        portal.add(45, month=month)
    query = _query(start_date=date(2026, 9, 1))
    portal.fail_after = 5  # the count, September (search, page size, next page), and half of October
    with pytest.raises(RateLimitedError, match="Stopped at Oct 2026. The 45 rows collected so far are saved"):
        await _client(portal).search_shipments(query)

    portal.fail_after = None
    portal.searches.clear()
    records = await _client(portal).search_shipments(query)
    assert len(records) == 135 and len({r.bill_of_lading for r in records}) == 135
    asked = [s["SearchModelArr"][0]["SearchCon"][0]["FieldValue"] for s in portal.searches]
    assert ["202609", "202609"] not in asked and ["202610", "202610"] in asked
    assert not list((Path(GlobalWitsSettings().state_dir) / "trade_store" / "unfinished").glob("*.json"))


async def test_an_unlock_continues_from_the_same_page(portal: Portal, monkeypatch) -> None:
    """More locks than ATTEMPTS in one month: each one costs a page or so, not the rows already read."""
    from globalwits_mcp.scraper.search_page import TradeSearchPage

    waits: list[int] = []

    async def unlock(self, timeout_s: int) -> bool:
        waits.append(timeout_s)
        portal.fail_after = len(portal.searches) + 6
        return True

    monkeypatch.setattr(TradeSearchPage, "_wait_for_manual_unlock", unlock)
    monkeypatch.setattr("globalwits_mcp.alarm._beep_beep", lambda: None)
    launch = client_module.TradeSearchPage.__init__

    def as_if_visible(self, *args, **kwargs) -> None:
        launch(self, *args, **{**kwargs, "headless": False})

    monkeypatch.setattr(TradeSearchPage, "__init__", as_if_visible)
    portal.add(600)
    portal.fail_after = 6
    records = await _client(portal).search_shipments(_query())
    assert len(records) == 600 and len({r.bill_of_lading for r in records}) == 600
    assert len(waits) > client_module.ATTEMPTS and set(waits) == {1800}


async def test_limit_stops_early(portal: Portal) -> None:
    portal.add(200)
    records = await _client(portal).search_shipments(_query(limit=35))
    assert len(records) == 35 and len(portal.searches) == 3


async def test_country_names_are_translated_and_checked(portal: Portal) -> None:
    portal.add(3, dest="CZECH")
    assert len(await _client(portal).search_shipments(_query(destination_countries=["CZECH REPUBLIC"]))) == 3
    with pytest.raises(ValueError, match="no country called ATLANTIS"):
        await _client(portal).search_shipments(_query(destination_countries=["ATLANTIS"]))


def test_a_search_for_something_else_is_rejected() -> None:
    sent = {"HSCODE": ["441114"], "OrgCountry": ["UNKNOWN", "MALAYSIA"], "DesCountry": ["GERMANY"], "Months": ["202611", "202611"]}
    with pytest.raises(RuntimeError, match="origin country"):
        check_sent_filters(_query(), sent)
    check_sent_filters(_query(), {**sent, "OrgCountry": ["MALAYSIA", "VIETNAM"]})


def test_batches_and_months() -> None:
    assert hs_batches([]) == [[]]
    assert hs_batches(["440710", "44071090", "4411"]) == [["440710", "4411"]]  # 44071090 is inside 440710
    assert [len(b) for b in hs_batches([str(441100 + i) for i in range(23)])] == [10, 10, 3]
    months = by_month(_query(start_date=date(2026, 9, 10)))
    assert [(m.start_date, m.end_date) for m in months] == [
        (date(2026, 9, 10), date(2026, 9, 30)), (date(2026, 10, 1), date(2026, 10, 31)), (date(2026, 11, 1), date(2026, 11, 30)),
    ]
