"""Interactive Playwright recorder for GlobalWits GTIS6.0 Trade Search endpoints and DOM."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timezone
from typing import Any

from playwright.async_api import Download, Response, async_playwright

from globalwits_mcp.config import GlobalWitsSettings, get_settings

REDACTED_HEADERS = {"authorization", "cookie", "set-cookie", "x-token", "token"}


def _redact_headers(headers: dict[str, str]) -> dict[str, str]:
    return {
        k: ("<REDACTED>" if k.lower() in REDACTED_HEADERS else v)
        for k, v in headers.items()
    }


def _summarize_json(payload: Any) -> Any:
    """Capture structural shape of JSON responses without dumping huge payloads."""
    if isinstance(payload, dict):
        return {k: _summarize_json(v) for k, v in list(payload.items())[:25]}
    if isinstance(payload, list):
        if not payload:
            return []
        return {"_list_len": len(payload), "_first_item": _summarize_json(payload[0])}
    if isinstance(payload, str) and len(payload) > 120:
        return payload[:120] + "..."
    return payload


async def inspect_portal(settings: GlobalWitsSettings | None = None) -> dict[str, Any]:
    """Open GTIS6.0 Trade Search and record XHR/fetch endpoints, DOM controls, and downloads."""
    cfg = settings or get_settings()
    if not cfg.storage_state_path.exists():
        raise FileNotFoundError(
            f"Missing {cfg.storage_state_path}. Run `python -m globalwits_mcp.scraper.auth login` first."
        )

    captured_requests: list[dict[str, Any]] = []
    captured_downloads: list[dict[str, Any]] = []

    print(f"Launching GTIS6.0 inspector at {cfg.trade_search_url}")
    print("1. In the browser, open the 'Condition Setting' tab, enter a sample filter, and search.")
    print("2. Open the 'Export' tab and trigger one sample export.")
    print("3. Return here and press ENTER to save the discovered endpoints and DOM selectors.")

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=False)
        try:
            context = await browser.new_context(
                storage_state=str(cfg.storage_state_path),
                accept_downloads=True,
            )
            page = await context.new_page()

            async def on_response(response: Response) -> None:
                req = response.request
                if req.resource_type not in ("xhr", "fetch"):
                    return
                entry: dict[str, Any] = {
                    "url": response.url,
                    "method": req.method,
                    "status": response.status,
                    "request_headers": _redact_headers(req.headers),
                    "post_data": (req.post_data[:1000] if req.post_data else None),
                }
                content_type = response.headers.get("content-type", "")
                if "json" in content_type.lower():
                    try:
                        data = await response.json()
                        entry["response_shape"] = _summarize_json(data)
                    except Exception:
                        entry["response_shape"] = "<unparseable json>"
                captured_requests.append(entry)

            async def on_download(download: Download) -> None:
                target = cfg.downloads_dir / f"inspect_{download.suggested_filename}"
                await download.save_as(str(target))
                captured_downloads.append(
                    {
                        "suggested_filename": download.suggested_filename,
                        "saved_path": str(target),
                        "url": download.url,
                    }
                )
                print(f"[inspector] Captured download: {target}")

            page.on("response", lambda r: asyncio.create_task(on_response(r)))
            page.on("download", lambda d: asyncio.create_task(on_download(d)))

            await page.goto(cfg.trade_search_url, wait_until="domcontentloaded")
            await asyncio.to_thread(input, "\nPress ENTER after completing a sample search + export... ")

            # Snapshot visible tabs, buttons, and inputs to help lock down exact selectors
            dom_snapshot = await page.evaluate(
                """() => {
                    const pick = (sel) => Array.from(document.querySelectorAll(sel))
                        .slice(0, 80)
                        .map(el => ({
                            tag: el.tagName.toLowerCase(),
                            id: el.id || null,
                            name: el.getAttribute('name'),
                            type: el.getAttribute('type'),
                            placeholder: el.getAttribute('placeholder'),
                            role: el.getAttribute('role'),
                            classes: (el.className || '').toString().slice(0, 120),
                            text: (el.innerText || '').trim().slice(0, 80),
                        }));
                    return {
                        url: window.location.href,
                        title: document.title,
                        tabs: pick('[role="tab"], .el-tabs__item, .ant-tabs-tab, .nav-tabs li, .tab'),
                        buttons: pick('button, input[type="button"], input[type="submit"], a.btn'),
                        inputs: pick('input:not([type="hidden"]), select, textarea'),
                    };
                }"""
            )

            report = {
                "captured_at": datetime.now(timezone.utc).isoformat(),
                "portal_url": cfg.trade_search_url,
                "xhr_requests": captured_requests,
                "downloads": captured_downloads,
                "dom_snapshot": dom_snapshot,
            }
            cfg.site_map_path.write_text(
                json.dumps(report, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            print(f"\nSaved site map to: {cfg.site_map_path}")
            print(f"Captured {len(captured_requests)} XHR/fetch calls and {len(captured_downloads)} downloads.")
            return report
        finally:
            await browser.close()


def main() -> int:
    asyncio.run(inspect_portal())
    return 0


if __name__ == "__main__":
    sys.exit(main())
