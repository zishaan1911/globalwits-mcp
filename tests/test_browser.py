"""Visible windows keep extensions between runs and still get the saved GlobalWits session."""

from __future__ import annotations

import json
from pathlib import Path

from playwright.async_api import async_playwright
import pytest

from globalwits_mcp.config import GlobalWitsSettings
from globalwits_mcp.scraper import browser
from globalwits_mcp.scraper.browser import open_browser
from globalwits_mcp.scraper.popups import PopupGuard


@pytest.fixture
def no_windows(monkeypatch) -> None:
    """Use the real profile code path without showing windows during the tests."""
    launch = browser.launch_profile

    async def hidden(pw, cfg, **options):
        return await launch(pw, cfg, **{**options, "headless": True})

    monkeypatch.setattr(browser, "launch_profile", hidden)


def _state(tmp_path: Path, token: str) -> Path:
    path = tmp_path / "session.json"
    cookie = {"name": "Admin-Token", "value": token, "domain": "example.test", "path": "/", "expires": -1,
              "httpOnly": False, "secure": False, "sameSite": "Lax"}
    path.write_text(json.dumps({"cookies": [cookie], "origins": []}), encoding="utf-8")
    return path


async def test_visible_window_keeps_its_profile_and_uses_the_latest_session(tmp_path: Path, no_windows) -> None:
    cfg = GlobalWitsSettings(project_root=tmp_path)
    async with async_playwright() as pw:
        for token in ("old", "new"):
            async with open_browser(pw, cfg, headless=False, storage_state=_state(tmp_path, token)) as (context, _page):
                assert [c["value"] for c in await context.cookies()] == [token]
    assert (cfg.extension_profile_dir / "Default" / "Preferences").exists()


async def test_headless_run_leaves_the_profile_alone(tmp_path: Path) -> None:
    cfg = GlobalWitsSettings(project_root=tmp_path)
    async with async_playwright() as pw:
        async with open_browser(pw, cfg, headless=True, storage_state=_state(tmp_path, "t")) as (context, _page):
            assert [c["value"] for c in await context.cookies()] == ["t"]
    assert not cfg.extension_profile_dir.exists()


async def test_extension_tabs_are_not_closed() -> None:
    class Tab:
        closed = False

        def __init__(self, url: str) -> None:
            self.url = url

        async def wait_for_load_state(self, *_args, **_kwargs) -> None:
            pass

        async def close(self) -> None:
            self.closed = True

    async with async_playwright() as pw:
        chromium = await pw.chromium.launch()
        guard = PopupGuard(await chromium.new_page())
        extension, promo = Tab("chrome-extension://abc/welcome.html"), Tab("https://example.test/promo")
        await guard._on_page(extension)
        await guard._on_page(promo)
        await chromium.close()
    assert (extension.closed, promo.closed) == (False, True)
