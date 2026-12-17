"""Drives the GTIS6.0 Trade Search page: filters, results, paging and the native Export.

What the portal does that this module has to respect (checked live on 2026-12-16):

* Pressing Escape opens and closes the Condition Setting panel, and the open panel covers the
  results. So nothing here presses Escape to "clean up"; `close_panel()` checks the panel first.
* The filter boxes suggest values after a delay. Clicking the first suggestion can pick a leftover
  from the previous entry (UNKNOWN instead of VIETNAM), so values are set on the form components
  directly, and each search is checked against the request the portal really received.
* On loading, the page runs a search of its own without filters. `open()` waits for it, and only an
  answer to a request sent after our click counts as ours.
* The page holds several hidden pagination bars; only the visible one belongs to the results.
* Export needs HS codes of 7+ digits, returns at most 1000 rows, has a limited allowance
  ("Export Times" in the Export menu), and silently leaves out some sources, such as Malaysia(EXP).
  Its row count is therefore always compared with the search total.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import time
from typing import Any

from playwright.async_api import BrowserContext, Page, Request, Response

from globalwits_mcp import jobs
from globalwits_mcp.alarm import beeping
from globalwits_mcp.config import LOGIN_COMMAND, GlobalWitsSettings
from globalwits_mcp.scraper.auth import is_login_url
from globalwits_mcp.scraper.export_parser import parse_export_file
from globalwits_mcp.scraper.models import (
    RateLimitedError,
    SearchQuery,
    SessionExpiredError,
    ShipmentRecord,
)
from globalwits_mcp.scraper.popups import PopupGuard

# Position of each filter among the panel's tag inputs, and its name in the search request.
FILTERS: dict[str, tuple[int, str]] = {
    "supplier": (0, "Exporter1"),
    "buyer": (1, "Importer1"),
    "product_desc": (2, "ProductDesc1"),
    "hs_code": (3, "HSCODE"),
    "origin_country": (5, "OrgCountry"),
    "destination_country": (6, "DesCountry"),
}

# Names used in our country groups -> the portal's own spelling.
PORTAL_COUNTRY_NAMES = {
    "BOSNIA AND HERZEGOVINA": "BOSNIA & HERZEGOVINA",
    "CZECH REPUBLIC": "CZECH",
    "TRINIDAD AND TOBAGO": "TRINIDAD & TOBAGO",
}

EXPORT_MAX_ROWS = 1000
EXPORT_MIN_CODE_DIGITS = 7
MIN_PAUSE_S = 1.0  # always leave this much between an answer and the next request
FIRST_SEARCH_WAIT_S = 8.0  # how long the page's own search on loading may take to come back
OK_CODE = 20000
LOCKED_CODE = 50020

OK_BUTTON = "button.filter-item.el-button--success"
PAGINATION = ".el-pagination:visible"

# Go to a page of the results through the pagination bar's own component.
_GO_TO_PAGE_JS = """(bar, page) => {
    if (!bar.__vue__ || !bar.__vue__.handleCurrentChange) return false;
    bar.__vue__.handleCurrentChange(page);
    return true;
}"""

_PANEL_OPEN_JS = """() => {
    const bg = document.querySelector('.conditionPanel-background');
    return !!bg && bg.getBoundingClientRect().width > 0;
}"""

# Set every filter on the form's own components, and report what they hold afterwards.
_FILL_JS = """async ({fields, start, end}) => {
    const selects = [...document.querySelectorAll('.conditionPanel .el-select')]
        .filter(el => el.querySelector('input.el-select__input'));
    const dates = document.querySelector('.conditionPanel .el-date-editor');
    if (!dates || !dates.__vue__ || selects.some(el => !el.__vue__)) return null;
    for (const [i, values] of fields) {
        if (!selects[i]) return null;
        selects[i].__vue__.$emit('input', values);
    }
    if (start || end) {
        const picker = dates.__vue__, now = picker.value || [];
        const month = (ym, old) => ym ? new Date(ym[0], ym[1] - 1, 1) : old;
        const range = [month(start, now[0]), month(end, now[1])];
        picker.$emit('input', range);
        picker.$emit('change', range);
    }
    await new Promise(done => setTimeout(done, 200));
    return selects.map(el => el.__vue__.value);
}"""


class IncompleteResultError(RuntimeError):
    """Paging ended with fewer rows than the portal said there are."""

    def __init__(self, rows: list[dict[str, Any]], expected: int) -> None:
        super().__init__(f"GlobalWits returned {len(rows):,} of {expected:,} rows")
        self.rows = rows
        self.expected = expected


class InterruptedSearchError(RuntimeError):
    """The search has to be run again from its start."""


class UnlockedError(RuntimeError):
    """Someone completed the unlock prompt: search again and continue from the rows already read."""


@dataclass
class ResultPage:
    total: int
    rows: list[dict[str, Any]]
    number: int = 1
    size: int = 10
    sent: dict[str, list[str]] = field(default_factory=dict)


def portal_country(name: str) -> str:
    return PORTAL_COUNTRY_NAMES.get(name, name)


def _query_model(request: Request) -> dict[str, Any]:
    try:
        return json.loads(request.post_data or "{}").get("queryModel") or {}
    except ValueError:
        return {}


def _is_search(request: Request, *, export: bool = False) -> bool:
    if "/api/TradeData/TradeSearch" not in request.url:
        return False
    return (str(_query_model(request).get("PageModel", {}).get("IsXls", "0")) == "1") == export


def sent_filters(model: dict[str, Any]) -> dict[str, list[str]]:
    """Field name -> values, as the portal received them."""
    return {
        cond["FieldESKey"][0]: [str(v) for v in cond.get("FieldValue") or []]
        for group in model.get("SearchModelArr") or []
        for cond in group.get("SearchCon") or []
        if cond.get("FieldESKey")
    }


def filter_values(query: SearchQuery) -> dict[str, list[str]]:
    return {
        "supplier": [query.supplier] if query.supplier else [],
        "buyer": [query.buyer] if query.buyer else [],
        "product_desc": [query.product_desc] if query.product_desc else [],
        "hs_code": query.all_hs_codes,
        "origin_country": [portal_country(c) for c in query.all_origin_countries],
        "destination_country": [portal_country(c) for c in query.all_destination_countries],
    }


def check_sent_filters(query: SearchQuery, sent: dict[str, list[str]]) -> None:
    """Raise if the portal searched for something other than `query`."""
    problems = []
    for name, values in filter_values(query).items():
        got = sent.get(FILTERS[name][1], [])
        if name in ("supplier", "buyer", "product_desc"):
            wrong = bool(values) != bool(got)  # free text: the portal may tidy up the spelling
        else:
            wrong = sorted(values) != sorted(got)
        if wrong:
            problems.append(f"{name.replace('_', ' ')}: asked for {values or 'nothing'}, searched {got or 'nothing'}")
    if query.start_date and query.end_date:
        months = [f"{query.start_date:%Y%m}", f"{query.end_date:%Y%m}"]
        if sent.get("Months") != months:
            problems.append(f"months: asked for {months}, searched {sent.get('Months')}")
    if problems:
        raise RuntimeError("GlobalWits did not take the filters correctly (" + "; ".join(problems) + ")")


class TradeSearchPage:
    """One open Trade Search page."""

    def __init__(
        self,
        page: Page,
        context: BrowserContext,
        guard: PopupGuard,
        settings: GlobalWitsSettings,
        emit: Callable[[str], None],
        *,
        state_path: Path,
        headless: bool,
    ) -> None:
        self.page = page
        self.context = context
        self.guard = guard
        self.settings = settings
        self.emit = emit
        self.state_path = state_path
        self.headless = headless
        self.countries: set[str] = set()
        self.can_export = True  # off for the rest of the run once an export is refused or falls short
        self._last_request = 0.0
        page.on("response", lambda r: asyncio.ensure_future(self._note_countries(r)))

    async def _note_countries(self, response: Response) -> None:
        if "/api/TradeCommon/CountryCode" not in response.url:
            return
        try:
            data = (await response.json()).get("data")
            listed = json.loads(data) if isinstance(data, str) else (data or [])
            self.countries = {str(c["Names_en"]).strip().upper() for c in listed if c.get("Names_en")}
        except Exception:
            pass  # only used for a clearer error message

    # --- opening ------------------------------------------------------------------------------

    async def open(self) -> None:
        """Load (or reload) Trade Search with an empty form."""
        page = self.page
        expired = SessionExpiredError(
            f"GlobalWits session expired (redirected to login). Run `{LOGIN_COMMAND}` to re-authenticate."
        )
        own_search = asyncio.ensure_future(
            page.wait_for_event("response", lambda r: _is_search(r.request), timeout=self.settings.timeout_ms)
        )
        try:
            await self._load(expired)
            await asyncio.wait({own_search}, timeout=FIRST_SEARCH_WAIT_S)
        finally:
            if not own_search.done():
                own_search.cancel()
            await asyncio.gather(own_search, return_exceptions=True)
        await page.wait_for_timeout(300)
        await self.guard.dismiss()
        if await self._at_login():
            raise expired

    async def _load(self, expired: SessionExpiredError) -> None:
        page = self.page
        await page.goto(self.settings.trade_search_url, wait_until="domcontentloaded")
        try:
            await page.wait_for_selector("button.showConBtn, input[type='password']", timeout=self.settings.timeout_ms)
        except Exception:
            if await self._at_login():
                raise expired from None
            raise RuntimeError(
                f"GTIS6.0 Trade Search did not finish loading (url={page.url!r}, title={await page.title()!r}). "
                "If GTIS6.0 is showing an unlock/verification prompt, run "
                f"`{LOGIN_COMMAND}` to complete it manually."
            ) from None
        if await self._at_login():
            raise expired

    async def _at_login(self) -> bool:
        return is_login_url(self.page.url) or await self.page.locator("input[type='password']").count() > 0

    # --- Condition Setting panel --------------------------------------------------------------

    async def panel_is_open(self) -> bool:
        return bool(await self.page.evaluate(_PANEL_OPEN_JS))

    async def _wait_panel(self, is_open: bool) -> bool:
        for _ in range(30):
            if await self.panel_is_open() == is_open:
                return True
            await self.page.wait_for_timeout(100)
        return False

    async def open_panel(self) -> None:
        if await self.panel_is_open():
            return
        await self.page.locator("button.showConBtn").first.click()
        if not await self._wait_panel(True):
            raise RuntimeError("GlobalWits' Condition Setting panel did not open")

    async def close_panel(self) -> None:
        """Make sure the panel is not covering the results."""
        if not await self.panel_is_open():
            return
        await self.page.keyboard.press("Escape")  # the portal's own shortcut; it toggles, so only when open
        if not await self._wait_panel(False):
            raise RuntimeError("GlobalWits' Condition Setting panel is open over the results and did not close")

    # --- requests -----------------------------------------------------------------------------

    async def _pace(self) -> None:
        """Let email requests go first, and keep at least `rate_limit_delay_s` between two requests."""
        await jobs.give_way()
        waited = time.monotonic() - self._last_request
        if self._last_request:
            await asyncio.sleep(max(MIN_PAUSE_S, self.settings.rate_limit_delay_s - waited))
        self._last_request = time.monotonic()

    async def _request(self, action: Callable[[], Awaitable[None]]) -> ResultPage:
        """Run `action` (a click that makes the portal search) and return the rows it brings back."""
        await self._pace()
        async with self.page.expect_request(_is_search, timeout=self.settings.timeout_ms) as info:
            await action()
        request = await info.value
        response = await asyncio.wait_for(request.response(), self.settings.timeout_ms / 1000)
        if response is None:
            raise RuntimeError("GlobalWits did not answer the search")
        body = await response.json()
        if body.get("code") != OK_CODE:
            await self._refused(body)
        data = body.get("data")
        inner = json.loads(data) if isinstance(data, str) and data else (data or {})
        model = _query_model(request)
        paging = model.get("PageModel") or {}
        return ResultPage(
            total=int(inner.get("total") or 0),
            rows=list(inner.get("responseList") or []),
            number=int(paging.get("CurrentPage") or 1),
            size=int(paging.get("PageSize") or 10),
            sent=sent_filters(model),
        )

    async def _refused(self, body: dict[str, Any]) -> None:
        message = f"GTIS6.0 API error (code={body.get('code')}): {body.get('msg')}"
        if body.get("code") != LOCKED_CODE:
            raise RuntimeError(message)
        from globalwits_mcp.scraper.captcha import solve_and_submit_captcha

        self.emit("GTIS6.0 unlock required (code=50020): solving captcha...")
        await self.page.wait_for_timeout(700)
        async with self.guard.paused():
            solved = await solve_and_submit_captcha(self.page, self.emit)
        if solved:
            await self.page.wait_for_timeout(400)
            try:
                await self.context.storage_state(path=str(self.state_path))
            except Exception:
                pass
            raise UnlockedError("GlobalWits was unlocked")
        if not self.headless:
            self.emit(
                "Could not solve the captcha automatically: please complete the unlock in the visible Chromium window..."
            )
            await self.page.bring_to_front()
            async with self.guard.paused(), beeping():  # the prompt is a dialog the user has to use
                unlocked = await self._wait_for_manual_unlock(self.settings.unlock_wait_s)
            if unlocked:
                raise UnlockedError("GlobalWits was unlocked")
        raise RateLimitedError(
            f"{message}. Please unlock manually in a visible browser (run `{LOGIN_COMMAND}`), "
            "complete the GTIS6.0 unlock prompt, and retry."
        )

    async def _wait_for_manual_unlock(self, timeout_s: int) -> bool:
        await self.page.wait_for_timeout(1500)
        saw_prompt = False
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            showing = await self.page.evaluate(
                r"""() => [...document.querySelectorAll(
                    '.el-dialog__wrapper, .el-message-box__wrapper, [class*="verify"], [class*="captcha"]'
                )].some(el => {
                    const s = getComputedStyle(el), r = el.getBoundingClientRect();
                    return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 50 && r.height > 50;
                })"""
            )
            if showing:
                saw_prompt = True
            elif saw_prompt:
                await self.page.wait_for_timeout(1000)
                try:
                    await self.context.storage_state(path=str(self.state_path))
                except Exception:
                    pass
                return True
            await self.page.wait_for_timeout(1000)
        return False

    # --- searching ----------------------------------------------------------------------------

    async def search(self, query: SearchQuery) -> ResultPage:
        """Search for exactly `query` and return the first page of results."""
        values = filter_values(query)
        if self.countries:
            unknown = [c for c in values["origin_country"] + values["destination_country"] if c not in self.countries]
            if unknown:
                raise ValueError(f"GlobalWits has no country called {', '.join(sorted(set(unknown)))}. Check the spelling.")

        await self.guard.dismiss()
        await self.open_panel()
        held = await self.page.evaluate(
            _FILL_JS,
            {
                "fields": [[FILTERS[name][0], vals] for name, vals in values.items()],
                "start": [query.start_date.year, query.start_date.month] if query.start_date else None,
                "end": [query.end_date.year, query.end_date.month] if query.end_date else None,
            },
        )
        if held is None:
            raise RuntimeError("GlobalWits' Condition Setting form has changed; its filters could not be set")
        result = await self._request(self.page.locator(OK_BUTTON).first.click)
        check_sent_filters(query, result.sent)
        # The panel closes by itself after a search; make sure, since it would cover the results.
        await self._wait_panel(False)
        await self.close_panel()
        return result

    async def _largest_page_size(self, current: ResultPage) -> ResultPage:
        """Switch to the most rows per page the portal offers (it keeps the choice for later searches)."""
        sizes = self.page.locator(f"{PAGINATION} .el-pagination__sizes .el-select").first
        if not await sizes.count():
            return current
        await sizes.click()
        options = self.page.locator(".el-select-dropdown:visible .el-select-dropdown__item")
        await options.first.wait_for(state="visible", timeout=5000)
        largest = options.last
        label = "".join(ch for ch in await largest.inner_text() if ch.isdigit())
        if not label or int(label) <= current.size:
            await sizes.click()  # close the list again
            return current
        return await self._request(largest.click)

    async def _go_to_page(self, number: int) -> ResultPage:
        async def go() -> None:
            if not await self.page.locator(PAGINATION).first.evaluate(_GO_TO_PAGE_JS, number):
                raise InterruptedSearchError("GlobalWits' page selector has changed")

        result = await self._request(go)
        if result.number != number:
            raise InterruptedSearchError(f"GlobalWits opened page {result.number} instead of {number}")
        return result

    async def read_all(
        self,
        first: ResultPage,
        *,
        limit: int | None = None,
        on_rows: Callable[[int, int], None] | None = None,
        rows: dict[str, dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Every row of the current search (or the first `limit`), page by page.

        `rows` collects them by id. When it already holds rows from an attempt at the same search
        that was cut short, reading continues from about there.
        """
        rows = {} if rows is None else rows
        wanted = first.total if limit is None else min(first.total, limit)
        current = first
        if wanted > len(first.rows):
            await self.close_panel()
            current = await self._largest_page_size(first)

        def add(page_rows: list[dict[str, Any]]) -> None:
            for row in page_rows:
                # ParDate is the portal's unique row id.
                rows[str(row.get("ParDate") or row.get("BID") or json.dumps(row, sort_keys=True))] = row

        already = len(rows)
        add(current.rows)
        # The last full page is read again, in case new rows moved the others along a little.
        resume_at = already // current.size
        if resume_at > current.number and len(rows) < wanted:
            current = await self._go_to_page(resume_at)
            if current.sent != first.sent:
                raise InterruptedSearchError("GlobalWits switched to another search while its pages were being read")
            add(current.rows)
        while len(rows) < wanted:
            if on_rows:
                on_rows(len(rows), wanted)
            await self.close_panel()
            next_button = self.page.locator(f"{PAGINATION} button.btn-next:not([disabled])").first
            if not await next_button.count():
                break
            following = await self._request(next_button.click)
            if following.number != current.number + 1:
                raise InterruptedSearchError(f"GlobalWits jumped from page {current.number} to {following.number}")
            if following.sent != first.sent:
                raise InterruptedSearchError("GlobalWits switched to another search while its pages were being read")
            if not following.rows:
                break
            current = following
            add(current.rows)
        found = list(rows.values())
        if len(found) < wanted:
            raise IncompleteResultError(found, wanted)
        return found[:wanted]

    # --- native Export ------------------------------------------------------------------------

    def export_fits(self, query: SearchQuery, total: int) -> bool:
        codes = query.all_hs_codes
        return (
            self.can_export
            and total <= EXPORT_MAX_ROWS
            and bool(codes)
            and all(len(c) >= EXPORT_MIN_CODE_DIGITS for c in codes)
        )

    async def export(self, total: int) -> list[ShipmentRecord] | None:
        """Download the current results as one file. None unless the file holds all `total` rows."""
        try:
            async with self.guard.paused():  # the confirmation is a message box this method answers
                path, refusal = await self._download_export()
        except Exception as exc:
            path, refusal = None, str(exc).splitlines()[0]
        if path is None:
            self.can_export = False
            self.emit(f"Export not available ({refusal}); reading the result pages instead")
            await self.guard.dismiss()
            return None
        records = parse_export_file(path)
        if len(records) < total:
            self.can_export = False
            self.emit(
                f"The export held only {len(records):,} of {total:,} rows (GlobalWits leaves some sources out); "
                "reading the result pages instead"
            )
            return None
        return records

    async def _download_export(self) -> tuple[Path | None, str]:
        page = self.page
        loop = asyncio.get_running_loop()
        refused: asyncio.Future[str] = loop.create_future()

        async def watch(response: Response) -> None:
            if not _is_search(response.request, export=True):
                return
            try:
                body = await response.json()
            except Exception:
                return  # the file itself
            if body.get("code") != OK_CODE and not refused.done():
                refused.set_result(str(body.get("msg") or f"code {body.get('code')}"))

        def listener(response: Response) -> None:
            asyncio.ensure_future(watch(response))

        page.on("response", listener)
        download = asyncio.ensure_future(page.wait_for_event("download", timeout=self.settings.export_timeout_ms))
        try:
            await self._pace()
            await page.locator("button:has-text('Export'):visible").first.click(timeout=5000)
            await page.locator(".el-dropdown-menu.myDropDown:visible li.el-dropdown-menu__item").first.click(timeout=5000)
            await page.locator(".el-message-box__wrapper:visible button.el-button--primary").first.click(timeout=8000)
            await asyncio.wait({download, refused}, return_when=asyncio.FIRST_COMPLETED)
            if refused.done():
                return None, refused.result()
            file = download.result()
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            target = self.settings.downloads_dir / f"{stamp}_{file.suggested_filename}"
            await file.save_as(str(target))
            return target, ""
        except Exception:
            if refused.done():  # refused before it asked for confirmation
                return None, refused.result()
            raise
        finally:
            page.remove_listener("response", listener)
            if not download.done():
                download.cancel()
            await asyncio.gather(download, return_exceptions=True)
