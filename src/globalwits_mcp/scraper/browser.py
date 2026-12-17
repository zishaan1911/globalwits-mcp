"""Opens the browser: a clean one for headless runs, one that keeps your extensions for visible windows.

Visible windows use a profile folder of their own (.state/extension_profile), so extensions installed
there once are still there the next time. Chrome does not let automation use your everyday profile.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
import contextlib
from pathlib import Path
from typing import Any

from playwright.async_api import BrowserContext, Page, Playwright
from playwright.async_api import Error as PlaywrightError

from globalwits_mcp.config import GlobalWitsSettings

WEB_STORE_URL = "https://chromewebstore.google.com/category/extensions"


async def launch_profile(pw: Playwright, cfg: GlobalWitsSettings, **options: Any) -> BrowserContext:
    """Open a window on the profile that keeps extensions. Fails if another window is using it."""
    return await pw.chromium.launch_persistent_context(
        str(cfg.extension_profile_dir),
        # "chromium" is the full browser; Playwright's separate headless shell has no extensions.
        **{"channel": "chromium", "headless": False, **options},
        ignore_default_args=["--disable-extensions"],
    )


@contextlib.asynccontextmanager
async def open_browser(
    pw: Playwright,
    cfg: GlobalWitsSettings,
    *,
    headless: bool,
    storage_state: Path | None = None,
    emit: Callable[[str], None] | None = None,
    **options: Any,
) -> AsyncIterator[tuple[BrowserContext, Page]]:
    """A browser context and its page, signed in with `storage_state`; closed on leaving the block."""
    if not headless:
        try:
            context = await launch_profile(pw, cfg, **options)
        except PlaywrightError:
            # Only one browser at a time can use a profile. A report should not fail over that.
            if emit:
                emit("Opening a window without your extensions: their browser profile could not be opened "
                     "(is another GlobalWits window open?)")
        else:
            try:
                if storage_state is not None:
                    await context.set_storage_state(storage_state)
                yield context, context.pages[0] if context.pages else await context.new_page()
            finally:
                await context.close()
            return

    browser = await pw.chromium.launch(headless=headless)
    try:
        context = await browser.new_context(storage_state=storage_state, **options)
        yield context, await context.new_page()
    finally:
        await browser.close()
