"""The popup guard closes GlobalWits notices but never verification dialogs or the scraper's own UI."""

from __future__ import annotations

from pathlib import Path

from playwright.async_api import async_playwright
import pytest

FIXTURE = (Path(__file__).parent / "fixtures" / "popups.html").resolve().as_uri()
IDS = ("cond", "notice", "toast", "verify", "mbox")


@pytest.fixture(autouse=True)
def _isolated_state(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GLOBALWITS_PROJECT_ROOT", str(tmp_path))  # screenshots go to tmp


async def _visible(page) -> dict[str, bool]:
    return {i: await page.locator(f"#{i}").is_visible() for i in IDS}


async def _open(pw, *, start_guard: bool = True):
    from globalwits_mcp.scraper.popups import PopupGuard

    browser = await pw.chromium.launch()
    context = await browser.new_context()
    page = await context.new_page()
    messages: list[str] = []
    guard = PopupGuard(page, context, messages.append)
    if start_guard:
        await guard.start()
    await page.goto(FIXTURE)
    await page.locator("#mbox").wait_for(state="visible")
    return browser, context, page, guard, messages


async def test_popups_close_before_clicks_and_confirms_are_cancelled() -> None:
    async with async_playwright() as pw:
        browser, _ctx, page, _guard, messages = await _open(pw)
        await page.click("#search", timeout=10_000)  # covered by three popups at first
        assert await _visible(page) == {"cond": True, "notice": False, "toast": False, "verify": True, "mbox": False}
        assert await page.text_content("#log") == "CANCEL;searched;"  # cancelled, never accepted
        assert any("Maintenance tonight" in m for m in messages)
        assert not any("verify" in m for m in messages)
        await browser.close()


async def test_dismiss_closes_whatever_is_showing(tmp_path: Path) -> None:
    async with async_playwright() as pw:
        browser, _ctx, page, guard, _messages = await _open(pw, start_guard=False)
        assert await guard.dismiss() == 3
        assert await _visible(page) == {"cond": True, "notice": False, "toast": False, "verify": True, "mbox": False}
        assert list((tmp_path / ".state" / "popups").glob("*.png"))  # kept for diagnosis
        await browser.close()


async def test_paused_guard_leaves_the_scrapers_own_dialog_alone() -> None:
    async with async_playwright() as pw:
        browser, _ctx, page, guard, _messages = await _open(pw)
        async with guard.paused():
            # Like the Export confirmation: the scraper clicks its OK itself.
            await page.locator("#mbox .el-button--primary").evaluate("el => el.click()")
        assert "ACCEPTED;" in (await page.text_content("#log") or "")
        await browser.close()


async def test_stray_tabs_and_alerts_are_dismissed() -> None:
    async with async_playwright() as pw:
        browser, context, page, guard, messages = await _open(pw)
        await guard.dismiss()
        await page.click("#open-tab")
        await page.click("#alert")
        await page.wait_for_timeout(1500)
        assert context.pages == [page]
        assert "after-alert;" in (await page.text_content("#log") or "")
        assert any("tab the portal opened" in m for m in messages)
        assert any("Session will expire soon" in m for m in messages)
        await browser.close()
