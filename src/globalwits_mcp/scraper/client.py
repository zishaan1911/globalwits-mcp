"""Playwright client for GlobalWits GTIS6.0 Trade Search (Condition Setting -> TradeSearch JSON / Export)."""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from playwright.async_api import Page, async_playwright

from globalwits_mcp.config import LOGIN_COMMAND, GlobalWitsSettings, get_settings
from globalwits_mcp.reporting.hs8_cache import HS8Cache
from globalwits_mcp.scraper.auth import CHROME_USER_AGENT, ensure_session, is_login_url
from globalwits_mcp.scraper.export_parser import parse_export_file, parse_records_from_dicts
from globalwits_mcp.scraper.popups import PopupGuard
from globalwits_mcp.scraper.models import (
    CompanyProfile,
    PartnerSummary,
    RateLimitedError,
    SearchQuery,
    SessionExpiredError,
    ShipmentRecord,
)

# Verified el-select__input indices inside the GTIS6.0 Condition Setting drawer
# (confirmed against https://g4.globalwits.cn/tradesearch/index)
CONDITION_SELECT_INDEX: dict[str, int] = {
    "supplier": 0,             # * SUPPLIER
    "buyer": 1,                # * BUYER / IMPORTER
    "product_desc": 2,         # * PRODUCT DESCRIPTION
    "hs_code": 3,              # * HS CODE
    "origin_country": 5,       # COUNTRY OF ORIGIN
    "destination_country": 6,  # PURCHASING COUNTRY
}


MAX_HS_CODES_PER_QUERY = 10


def _chunk_list(items: list[str], size: int) -> list[list[str]]:
    if not items:
        return [[]]
    return [items[i : i + size] for i in range(0, len(items), size)]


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
        on_progress: Callable[[str], None] | None = None,
        headless: bool | None = None,
    ) -> list[ShipmentRecord]:
        """Execute a live GTIS6.0 Trade Search via Condition Setting and capture TradeSearch JSON pages.

        Automatically chunks HS codes into batches of <= 10 (GTIS6.0 enforces 'Up to 10 6-digit HSCODE'
        per search), selects the largest page size available (50-100 rows/page), and reuses a single
        Playwright browser session across chunks.
        """
        # Signs in automatically first when the session has expired and credentials are in .env
        auth_status = await ensure_session(self.settings, on_progress=on_progress)
        if not auth_status.authenticated:
            raise SessionExpiredError(auth_status.message)
        state_path = self._require_storage_state()

        hs8_cache = HS8Cache(self.settings.state_dir / "hs8_cache.yaml")
        dests = query.all_destination_countries
        origs = query.all_origin_countries
        country_scope = dests[0] if len(dests) == 1 else (origs[0] if len(origs) == 1 else "ALL")

        effective_hs = query.all_hs_codes
        if query.auto_expand_to_8 and effective_hs:
            effective_hs, _ = hs8_cache.expand_codes(effective_hs, country_scope=country_scope)

        hs_chunks = _chunk_list(effective_hs, MAX_HS_CODES_PER_QUERY)
        all_records: list[ShipmentRecord] = []
        seen_ids: set[str] = set()
        page_size_upgraded = False

        def _emit(msg: str) -> None:
            if on_progress:
                on_progress(msg)

        run_headless = self.settings.headless if headless is None else headless
        async with async_playwright() as pw:
            _emit("Launching GTIS6.0 Trade Search...")
            browser = await pw.chromium.launch(headless=run_headless)
            try:
                context = await browser.new_context(
                    storage_state=str(state_path),
                    viewport={"width": 1440, "height": 1100},
                    user_agent=CHROME_USER_AGENT,
                    accept_downloads=True,
                )
                page = await context.new_page()
                page.set_default_timeout(self.settings.timeout_ms)
                # Portal notices and promos would cover the buttons below; close them as they appear.
                guard = await PopupGuard(page, context, _emit).start()

                chunk_rows: list[dict[str, Any]] = []
                last_page_count = 10
                total_available: int | None = None
                api_error: str | None = None
                api_error_code: int | None = None
                page_event = asyncio.Event()
                capturing = False

                async def _on_response(response) -> None:
                    nonlocal total_available, api_error, api_error_code, last_page_count
                    if not capturing or "/api/TradeData/TradeSearch" not in response.url:
                        return
                    try:
                        body = await response.json()
                    except Exception:
                        return
                    if body.get("code") != 20000:
                        api_error_code = body.get("code")
                        api_error = f"GTIS6.0 API error (code={api_error_code}): {body.get('msg')}"
                        page_event.set()
                        return
                    raw_data = body.get("data")
                    inner = json.loads(raw_data) if isinstance(raw_data, str) else (raw_data or {})
                    rows = inner.get("responseList", [])
                    if isinstance(inner.get("total"), int):
                        total_available = inner["total"]
                    if rows:
                        last_page_count = max(last_page_count, len(rows))
                        chunk_rows.extend(rows)
                    page_event.set()

                page.on("response", lambda r: asyncio.create_task(_on_response(r)))

                await page.goto(self.settings.trade_search_url, wait_until="domcontentloaded")
                try:
                    await page.wait_for_selector(
                        "button.showConBtn, input[type='password']",
                        timeout=self.settings.timeout_ms,
                    )
                except Exception:
                    if is_login_url(page.url) or await page.locator("input[type='password']").count() > 0:
                        raise SessionExpiredError(
                            "GlobalWits session expired (redirected to login). "
                            f"Run `{LOGIN_COMMAND}` to re-authenticate."
                        )
                    raise RuntimeError(
                        f"GTIS6.0 Trade Search did not finish loading (url={page.url!r}, title={await page.title()!r}). "
                        "If GTIS6.0 is showing an unlock/verification prompt, run "
                        f"`{LOGIN_COMMAND}` to complete it manually."
                    )
                await page.wait_for_timeout(1200)
                await guard.dismiss()

                if is_login_url(page.url) or await page.locator("input[type='password']").count() > 0:
                    raise SessionExpiredError(
                        "GlobalWits session expired (redirected to login). "
                        f"Run `{LOGIN_COMMAND}` to re-authenticate."
                    )

                for chunk_idx, hs_batch in enumerate(hs_chunks):
                    if query.limit is not None and len(all_records) >= query.limit:
                        break
                    if chunk_idx > 0:
                        await asyncio.sleep(max(2.5, self.settings.rate_limit_delay_s))
                    chunk_rows.clear()
                    total_available = None
                    api_error = None
                    api_error_code = None
                    capturing = False
                    batch_tag = f"Batch {chunk_idx + 1}/{len(hs_chunks)}"
                    _emit(f"{batch_tag}: entering filters ({len(hs_batch)} HS codes)...")

                    await guard.dismiss()
                    # Ensure Condition Setting drawer is open
                    hs_box = await page.locator("input.el-select__input").nth(CONDITION_SELECT_INDEX["hs_code"]).bounding_box()
                    if not hs_box or hs_box["x"] < 0:
                        await page.locator("button.showConBtn").first.click()
                        await page.wait_for_timeout(500)

                    # Clear previous conditions
                    clean_btn = page.locator("button:has-text('Clean')").first
                    if await clean_btn.count() > 0 and await clean_btn.is_visible():
                        await clean_btn.click()
                        await page.wait_for_timeout(300)

                    chunk_query = query.model_copy(update={"hs_code": None, "hs_codes": hs_batch})
                    await self._fill_conditions(page, chunk_query)

                    # Arm response listener and click OK (Search)
                    capturing = True
                    page_event.clear()
                    _emit(f"{batch_tag}: running GTIS6.0 search...")
                    await page.locator("button.filter-item.el-button--success").first.click()

                    try:
                        await asyncio.wait_for(page_event.wait(), timeout=self.settings.timeout_ms / 1000.0)
                    except asyncio.TimeoutError:
                        raise RuntimeError(
                            f"Timed out waiting for GTIS6.0 /api/TradeData/TradeSearch response ({batch_tag})."
                        )

                    if api_error:
                        if api_error_code == 50020 and not run_headless:
                            _emit(
                                f"{batch_tag}: GTIS6.0 unlock required (code=50020) — "
                                "please complete the unlock manually in the visible Chromium window..."
                            )
                            unlocked = await self._wait_for_manual_unlock(page, context, state_path, guard)
                            if unlocked:
                                api_error = None
                                api_error_code = None
                                page_event.clear()
                                await page.locator("button.filter-item.el-button--success").first.click()
                                await asyncio.wait_for(page_event.wait(), timeout=self.settings.timeout_ms / 1000.0)
                        if api_error:
                            if api_error_code == 50020:
                                raise RateLimitedError(
                                    f"{api_error}. Please unlock manually in a visible browser "
                                    f"(run `{LOGIN_COMMAND}`), "
                                    "complete the GTIS6.0 unlock prompt, and retry."
                                )
                            raise RuntimeError(api_error)

                    if (total_available or 0) == 0 and not chunk_rows:
                        _emit(f"{batch_tag}: 0 matching rows")
                        continue

                    # Harvest & cache active 8-digit HS codes from GTIS6.0 results
                    discovered_hs8 = hs8_cache.record_from_raw_rows(country_scope, chunk_rows)

                    # Primary path: 1-shot native GTIS6.0 Export download (requires all HS codes >= 8 digits)
                    can_native_export = bool(hs_batch) and all(len(c) >= 8 for c in hs_batch)
                    exported_recs: list[ShipmentRecord] | None = None

                    # If we searched 6-digit HS codes, discovered active 8-digit codes, and there are more rows
                    # than page 1, upgrade this batch to the discovered 8-digit codes for 1-shot native Export!
                    if (
                        not can_native_export
                        and query.auto_expand_to_8
                        and discovered_hs8
                        and (total_available or 0) > len(chunk_rows)
                    ):
                        hs8_batch = discovered_hs8[:MAX_HS_CODES_PER_QUERY]
                        _emit(
                            f"{batch_tag}: discovered {len(hs8_batch)} active 8-digit HS code(s) "
                            f"({', '.join(hs8_batch[:4])}) — re-querying for 1-shot native Export..."
                        )
                        await asyncio.sleep(max(2.5, self.settings.rate_limit_delay_s))
                        hs_box2 = await page.locator("input.el-select__input").nth(CONDITION_SELECT_INDEX["hs_code"]).bounding_box()
                        if not hs_box2 or hs_box2["x"] < 0:
                            await page.locator("button.showConBtn").first.click()
                            await page.wait_for_timeout(400)
                        if await clean_btn.count() > 0 and await clean_btn.is_visible():
                            await clean_btn.click()
                            await page.wait_for_timeout(300)
                        await self._fill_conditions(
                            page,
                            query.model_copy(update={"hs_code": None, "hs_codes": hs8_batch}),
                        )
                        chunk_rows.clear()
                        api_error = None
                        api_error_code = None
                        page_event.clear()
                        await page.locator("button.filter-item.el-button--success").first.click()
                        try:
                            await asyncio.wait_for(page_event.wait(), timeout=self.settings.timeout_ms / 1000.0)
                            if not api_error:
                                can_native_export = True
                        except asyncio.TimeoutError:
                            pass

                    if can_native_export:
                        _emit(f"{batch_tag}: downloading native GTIS6.0 Export ({total_available or len(chunk_rows)} rows)...")
                        await guard.dismiss()
                        exported_recs = await self._trigger_native_export(page, guard)

                    if exported_recs is not None and len(exported_recs) > 0:
                        batch_records = exported_recs
                    else:
                        # Paginated JSON path with automatic max page-size upgrade (50-100 rows/page)
                        if not page_size_upgraded and (total_available or 0) > len(chunk_rows):
                            upgraded = await self._select_max_page_size(page, page_event, chunk_rows)
                            if upgraded:
                                page_size_upgraded = True

                        remaining = (query.limit - len(all_records)) if query.limit is not None else None
                        page_num = 1
                        page_size = max(10, last_page_count)
                        target_total = (
                            min(remaining, total_available)
                            if remaining is not None and total_available is not None
                            else (remaining if remaining is not None else total_available)
                        )
                        est_pages = max(1, (target_total + page_size - 1) // page_size) if target_total else None
                        page_label = f"{page_num}/{est_pages}" if est_pages else str(page_num)
                        total_label = str(target_total) if target_total is not None else "all"
                        _emit(
                            f"{batch_tag}: fallback page {page_label} ({len(all_records) + len(chunk_rows)} / {total_label} rows)"
                        )
                        while True:
                            if remaining is not None and len(chunk_rows) >= remaining:
                                break
                            if total_available is not None and len(chunk_rows) >= total_available:
                                break
                            next_btn = page.locator(".el-pagination button.btn-next:not([disabled])").first
                            if await next_btn.count() == 0 or not await next_btn.is_visible():
                                break
                            before_count = len(chunk_rows)
                            page_event.clear()
                            await asyncio.sleep(self.settings.rate_limit_delay_s)
                            await next_btn.click()
                            try:
                                await asyncio.wait_for(page_event.wait(), timeout=self.settings.timeout_ms / 1000.0)
                            except asyncio.TimeoutError:
                                break
                            if api_error:
                                if api_error_code == 50020 and not run_headless:
                                    _emit(
                                        f"{batch_tag}: GTIS6.0 unlock required (code=50020) — "
                                        "please complete the unlock manually in the visible Chromium window..."
                                    )
                                    unlocked = await self._wait_for_manual_unlock(page, context, state_path, guard)
                                    if unlocked:
                                        api_error = None
                                        api_error_code = None
                                        continue
                                if api_error_code == 50020:
                                    raise RateLimitedError(
                                        f"{api_error}. Please unlock manually in a visible browser "
                                        f"(run `{LOGIN_COMMAND}`), "
                                        "complete the GTIS6.0 unlock prompt, and retry."
                                    )
                                raise RuntimeError(api_error)
                            if len(chunk_rows) == before_count:
                                break
                            page_num += 1
                            page_label = f"{page_num}/{est_pages}" if est_pages else str(page_num)
                            _emit(
                                f"{batch_tag}: fallback page {page_label} ({len(all_records) + len(chunk_rows)} / {total_label} rows)"
                            )
                        batch_records = parse_records_from_dicts(chunk_rows)

                    for rec in batch_records:
                        dedup_key = (
                            f"{rec.bill_of_lading}|{rec.shipment_date}|{rec.hs_code}|"
                            f"{rec.importer}|{rec.exporter}|{rec.value_usd}|{rec.weight_kg}"
                        )
                        if dedup_key not in seen_ids:
                            seen_ids.add(dedup_key)
                            all_records.append(rec)

                return all_records[: query.limit] if query.limit is not None else all_records
            finally:
                await browser.close()

    async def _wait_for_manual_unlock(
        self,
        page: Page,
        context,
        state_path: Path,
        guard: PopupGuard | None = None,
        timeout_s: int = 180,
    ) -> bool:
        """Pause in headed mode so the user can manually complete GTIS6.0's unlock prompt in Chromium."""
        if guard is not None:
            # The unlock prompt is a dialog the user must use: keep the popup guard off meanwhile.
            async with guard.paused():
                return await self._wait_for_manual_unlock(page, context, state_path, None, timeout_s)
        # Give the unlock modal a moment to appear
        await page.wait_for_timeout(1500)
        saw_modal = False
        for _ in range(timeout_s):
            modal_visible = await page.evaluate(
                r"""() => {
                    const els = document.querySelectorAll('.el-dialog__wrapper, .el-message-box__wrapper, [class*="verify"], [class*="captcha"]');
                    return Array.from(els).some(el => {
                        const s = getComputedStyle(el);
                        const r = el.getBoundingClientRect();
                        return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 50 && r.height > 50;
                    });
                }"""
            )
            if modal_visible:
                saw_modal = True
            elif saw_modal:
                # User finished dismissing/completing the unlock modal — persist refreshed session
                await page.wait_for_timeout(1000)
                try:
                    await context.storage_state(path=str(state_path))
                except Exception:
                    pass
                return True
            await page.wait_for_timeout(1000)
        return False

    async def _trigger_native_export(self, page: Page, guard: PopupGuard | None = None) -> list[ShipmentRecord] | None:
        """Click GTIS6.0 Export -> Export -> OK to download the full result set in 1 request."""
        if guard is not None:
            # The Export confirmation is a message box the scraper answers itself.
            async with guard.paused():
                return await self._trigger_native_export(page, None)
        try:
            await page.wait_for_timeout(600)
            exp_btn = page.locator("button:has-text('Export')").first
            if await exp_btn.count() == 0 or not await exp_btn.is_visible():
                return None
            await exp_btn.click(timeout=5000)
            await page.wait_for_timeout(450)

            menu_item = page.locator(".el-dropdown-menu.myDropDown:visible li.el-dropdown-menu__item").first
            if await menu_item.count() == 0:
                await page.keyboard.press("Escape")
                return None
            await menu_item.click(timeout=5000)
            await page.wait_for_timeout(500)

            ok_btn = page.locator(
                ".el-message-box button.el-button--primary, .el-message-box button:has-text('OK')"
            ).first
            if await ok_btn.count() == 0 or not await ok_btn.is_visible():
                return None

            async with page.expect_download(timeout=self.settings.export_timeout_ms) as dl_info:
                await ok_btn.click(timeout=5000)
            download = await dl_info.value
            ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            target = self.settings.downloads_dir / f"{ts}_{download.suggested_filename}"
            await download.save_as(str(target))
            return parse_export_file(target)
        except Exception:
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass
            return None

    async def _select_max_page_size(
        self,
        page: Page,
        page_event: asyncio.Event,
        chunk_rows: list[dict[str, Any]],
    ) -> bool:
        """Select the largest page size option in GTIS6.0 pagination to minimize page clicks."""
        try:
            sizes_sel = page.locator(".el-pagination__sizes .el-select").first
            if await sizes_sel.count() == 0 or not await sizes_sel.is_visible():
                return False
            await sizes_sel.click(timeout=2000)
            await page.wait_for_timeout(250)
            items = page.locator(".el-select-dropdown:visible .el-select-dropdown__item")
            cnt = await items.count()
            if cnt <= 1:
                await page.keyboard.press("Escape")
                return False
            # Pick the last (largest) option, e.g. "100/page" or "50/page"
            chunk_rows.clear()
            page_event.clear()
            await items.nth(cnt - 1).click(timeout=2000)
            await asyncio.wait_for(page_event.wait(), timeout=15.0)
            return True
        except Exception:
            return False

    async def _fill_conditions(self, page: Page, query: SearchQuery) -> None:
        # Date range inputs (YYYY-MM format on GTIS6.0)
        if query.start_date:
            start_inp = page.locator("input[placeholder='Start time']").first
            if await start_inp.count() > 0:
                await start_inp.click()
                await start_inp.fill(query.start_date.strftime("%Y-%m"))
                await start_inp.press("Enter")
                await page.wait_for_timeout(200)
        if query.end_date:
            end_inp = page.locator("input[placeholder='End time']").first
            if await end_inp.count() > 0:
                await end_inp.click()
                await end_inp.fill(query.end_date.strftime("%Y-%m"))
                await end_inp.press("Enter")
                await page.wait_for_timeout(200)

        # Element UI tag-select fields inside the Condition Setting drawer
        field_values: list[tuple[str, list[str]]] = [
            ("supplier", [query.supplier] if query.supplier else []),
            ("buyer", [query.buyer] if query.buyer else []),
            ("product_desc", [query.product_desc] if query.product_desc else []),
            ("hs_code", query.all_hs_codes),
            ("origin_country", query.all_origin_countries),
            ("destination_country", query.all_destination_countries),
        ]
        selects = page.locator("input.el-select__input")
        for field_key, values in field_values:
            if not values:
                continue
            idx = CONDITION_SELECT_INDEX[field_key]
            loc = selects.nth(idx)
            await loc.scroll_into_view_if_needed()
            for raw_val in values:
                await loc.click(force=True)
                await loc.fill(str(raw_val))
                await page.wait_for_timeout(180)
                # Commit via active Element UI dropdown option if clickable within 1.5s, else Enter
                dropdown_item = page.locator(".el-select-dropdown:visible .el-select-dropdown__item").first
                clicked = False
                try:
                    if await dropdown_item.count() > 0 and await dropdown_item.is_visible():
                        await dropdown_item.click(timeout=1500)
                        clicked = True
                except Exception:
                    clicked = False
                if not clicked:
                    await page.keyboard.press("Enter")
                await page.wait_for_timeout(80)
            # Close multi-select dropdown once finished with this field
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(120)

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
