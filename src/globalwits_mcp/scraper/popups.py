"""Close GlobalWits popups (notices, announcements, promos) that get in the way of a report run.

GTIS6.0 sometimes shows Element UI dialogs, message boxes or notifications on top of Trade Search.
They cover the buttons the scraper clicks, so a run stalls until it times out. This module:

* registers a Playwright locator handler, so any such popup is closed right before each click
  (`PopupGuard.paused()` switches that off while the scraper uses a dialog on purpose, such as the
  Export confirmation, or while the user completes an unlock prompt);
* offers `dismiss()` for quiet moments (page load, before a batch), to close what is already showing;
* closes stray tabs or windows the portal opens, and dismisses browser alert/confirm dialogs.

It never touches verification, slider or CAPTCHA dialogs (those are for the user), or the scraper's
own Condition Setting panel. Each popup it closes is reported through `emit` and screenshotted to
.state/popups/, so new kinds can be recognised.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
import contextlib
from datetime import datetime
import logging
from pathlib import Path
import re
import uuid

from playwright.async_api import BrowserContext, Dialog, Locator, Page

log = logging.getLogger("globalwits.popups")

# Never close these: the user has to complete them.
PROTECTED = "[class*='verify' i], [class*='captcha' i], [class*='slider' i], [class*='unlock' i]"
# Never close the scraper's own Condition Setting panel (it holds the select inputs and Search button).
OWN_UI = "input.el-select__input, button.filter-item, button.showConBtn"

# Not a protected dialog, not inside one, not containing one, and not the scraper's own panel.
_EXCLUDE = f":not({PROTECTED}):not(:is({PROTECTED}) *):not(:has({PROTECTED})):not(:has({OWN_UI}))"
POPUPS = ", ".join(
    f"{sel}:visible{_EXCLUDE}"
    for sel in (".el-dialog__wrapper", ".el-message-box__wrapper", ".el-notification", ".el-drawer__wrapper")
)

CLOSE_BUTTONS = (
    ".el-dialog__headerbtn, .el-message-box__headerbtn, .el-notification__closeBtn, "
    ".el-drawer__close-btn, [aria-label='Close' i], [aria-label='close' i]"
)
# Buttons that dismiss a notice, tried in this order: leaving beats accepting.
CANCEL_TEXT = re.compile(
    r"^\s*(close|关闭|×|x|skip|跳过|later|稍后|以后再说|no thanks|不再提示|cancel|取消)\s*$", re.IGNORECASE
)
OK_TEXT = re.compile(r"^\s*(got it|i know|知道了|我知道了|ok|okay|确定|确认)\s*$", re.IGNORECASE)
MAX_SCREENSHOTS = 30

Emit = Callable[[str], None]


def _shots_dir() -> Path:
    from globalwits_mcp.config import get_settings

    path = get_settings().state_dir / "popups"
    path.mkdir(parents=True, exist_ok=True)
    return path


async def _describe(popup: Locator) -> str:
    try:
        return " ".join((await popup.inner_text(timeout=1000)).split())[:120]
    except Exception:
        return ""


async def _screenshot(page: Page) -> None:
    """Keep a picture of each popup (before closing it), so new kinds can be recognised later."""
    try:
        folder = _shots_dir()
        shots = sorted(folder.glob("*.png"))
        for old in shots[: max(0, len(shots) - MAX_SCREENSHOTS + 1)]:
            old.unlink(missing_ok=True)
        await page.screenshot(path=str(folder / f"{datetime.now():%Y%m%d_%H%M%S_%f}.png"), timeout=5000)
    except Exception:
        pass


def _report(emit: Emit | None, msg: str) -> None:
    log.info(msg)
    if emit:
        emit(msg)


async def _close(page: Page, popup: Locator, emit: Emit | None) -> bool:
    """Close one popup: its X button, else a cancel-type button, else an OK-type one, else Escape."""
    # Pin this exact element: `popup` may be a "first visible popup" locator that moves on to the
    # next popup as soon as this one closes.
    tag = uuid.uuid4().hex[:12]
    try:
        if not await popup.is_visible():
            return True
        await popup.evaluate("(el, tag) => el.setAttribute('data-gw-popup', tag)", tag, timeout=2000)
    except Exception:
        return False
    popup = page.locator(f"[data-gw-popup='{tag}']")
    text = await _describe(popup)
    await _screenshot(page)
    buttons = "button, a, span[role=button]"
    attempts = (
        popup.locator(CLOSE_BUTTONS).filter(visible=True).first,
        popup.locator(buttons, has_text=CANCEL_TEXT).filter(visible=True).first,
        popup.locator(buttons, has_text=OK_TEXT).filter(visible=True).first,
    )
    closed = False
    for target in attempts:
        try:
            if await target.count():
                # A direct element click: works even when another popup is stacked on top.
                await target.evaluate("el => el.click()", timeout=2000)
                await page.wait_for_timeout(300)
                if not await popup.is_visible():
                    closed = True
                    break
        except Exception:
            continue
    if not closed:
        try:
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(300)
            closed = not await popup.is_visible()
        except Exception:
            closed = False
    if closed:
        _report(emit, f"Closed a GlobalWits popup{': ' + text if text else ''}")
    else:
        log.debug("Could not close popup yet: %s", text)
    return closed


async def dismiss_popups(page: Page, emit: Emit | None = None, *, rounds: int = 3) -> int:
    """Close every popup showing now. Call only when the scraper has no dialog of its own open."""
    closed = 0
    loc = page.locator(POPUPS)
    for _ in range(rounds):
        try:
            count = await loc.count()
        except Exception:
            count = 0
        if count == 0:
            break
        # Last in the DOM is usually on top: close from the top down.
        for i in reversed(range(count)):
            if await _close(page, loc.nth(i), emit):
                closed += 1
    return closed


class PopupGuard:
    """Keeps GlobalWits popups out of the scraper's way on one page."""

    def __init__(self, page: Page, context: BrowserContext | None = None, emit: Emit | None = None) -> None:
        self.page = page
        self.context = context
        self.emit = emit
        # .first: Playwright checks a handler's locator in strict mode, and popups can stack.
        self._locator = page.locator(POPUPS).first
        self._active = False

    async def _handler(self, popup: Locator) -> None:
        await _close(self.page, popup, self.emit)

    async def _enable(self) -> None:
        if not self._active:
            await self.page.add_locator_handler(self._locator, self._handler, no_wait_after=True)
            self._active = True

    async def _disable(self) -> None:
        if self._active:
            await self.page.remove_locator_handler(self._locator)
            self._active = False

    async def start(self) -> PopupGuard:
        await self._enable()
        self.page.on("dialog", self._on_dialog)
        if self.context is not None:
            self.context.on("page", self._on_page)
        return self

    async def dismiss(self) -> int:
        return await dismiss_popups(self.page, self.emit)

    @contextlib.asynccontextmanager
    async def paused(self) -> AsyncIterator[None]:
        """Leave dialogs alone inside this block (the scraper's own Export confirm, an unlock prompt)."""
        was_active = self._active
        await self._disable()
        try:
            yield
        finally:
            if was_active:
                await self._enable()

    async def _on_dialog(self, dialog: Dialog) -> None:
        _report(self.emit, f"Dismissed a browser {dialog.type}: {dialog.message[:120]}")
        try:
            await dialog.dismiss()
        except Exception:
            pass

    async def _on_page(self, new_page: Page) -> None:
        if new_page is self.page:
            return
        try:
            await new_page.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception:
            pass
        url = new_page.url
        if url.startswith(("chrome-extension://", "chrome://")):
            return  # a tab of one of the user's extensions, or one they opened themselves
        try:
            await new_page.close()
        except Exception:
            return
        _report(self.emit, f"Closed a tab the portal opened: {url[:120]}")
