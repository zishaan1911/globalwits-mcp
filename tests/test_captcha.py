"""LazyCaptcha solver and Playwright dialog handler for GTIS6.0 code=50020 prompts."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures" / "captcha"


@pytest.fixture(autouse=True)
def _fresh_solver_cache():
    from globalwits_mcp.scraper import captcha

    captcha._config_cache.clear()
    yield
    captcha._config_cache.clear()


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("word_9Bf0.jpg", "9bf0"),
        ("word_SKUR.jpg", "skur"),
        ("small_WK7g.jpg", "wk7g"),
        ("arith_9.jpg", "9"),
        ("arith_3.jpg", "3"),
    ],
)
def test_solves_lazycaptcha_fixtures(name: str, expected: str) -> None:
    from globalwits_mcp.scraper.captcha import solve_captcha_image

    assert solve_captcha_image((FIXTURES / name).read_bytes()).lower() == expected


async def test_detects_fills_and_submits_captcha_dialog(tmp_path: Path) -> None:
    from playwright.async_api import async_playwright

    from globalwits_mcp.scraper.captcha import detect_captcha_dialog, solve_and_submit_captcha

    image_b64 = base64.b64encode((FIXTURES / "word_SKUR.jpg").read_bytes()).decode()
    html = f"""<!doctype html>
<html><body>
<div class="el-dialog__wrapper" id="dialog">
  <img id="cap" src="data:image/jpeg;base64,{image_b64}" width="130" height="48">
  <input id="answer" placeholder="Enter your answer">
  <button id="ok">OK</button>
</div>
<script>
  document.getElementById('ok').onclick = () => {{
    const value = document.getElementById('answer').value;
    window.submitted = value;
    if (value.toLowerCase() === 'skur') document.getElementById('dialog').remove();
  }};
</script>
</body></html>"""
    page_file = tmp_path / "captcha.html"
    page_file.write_text(html, encoding="utf-8")

    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        await page.goto(page_file.as_uri())
        assert await detect_captcha_dialog(page) is not None
        messages: list[str] = []
        assert await solve_and_submit_captcha(page, messages.append)
        assert (await page.evaluate("window.submitted")).lower() == "skur"
        assert await detect_captcha_dialog(page) is None
        assert any("Captcha answer" in m for m in messages)
        await browser.close()
