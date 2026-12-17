"""GTIS6.0's Element UI unlock dialog is found by its exact image/input selectors."""

from __future__ import annotations

import base64
from pathlib import Path

from playwright.async_api import async_playwright

FIXTURES = Path(__file__).parent / "fixtures" / "prompts"


async def test_finds_gitis_unlock_dialog_by_element_ui_selectors(tmp_path: Path) -> None:
    from globalwits_mcp.scraper.blockage import resolve_blockage

    image = base64.b64encode((FIXTURES / "math_90_minus_9.jpg").read_bytes()).decode()
    html = f"""<!doctype html>
<html><body>
<div class="el-dialog__wrapper" style="position:fixed;inset:0;pointer-events:none">
  <div class="el-dialog"><p>Unrelated system notice</p></div>
</div>
<div id="host"></div>
<script>
  window.events = [];
  document.addEventListener('blockage-resolved', e => window.events.push(e.detail));
  // GTIS renders the prompt shortly after the code=50020 response arrives.
  setTimeout(() => {{
    document.getElementById('host').innerHTML = `
      <div class="el-dialog__wrapper">
        <div class="el-dialog">
          <div class="el-image">
            <img class="el-image__inner" src="data:image/jpeg;base64,{image}" width="130" height="48">
          </div>
          <div class="el-input">
            <input class="el-input__inner" type="text" placeholder="验证码">
          </div>
          <button class="el-button el-button--primary" id="ok"><span>确 定</span></button>
        </div>
      </div>`;
    document.getElementById('ok').onclick = () => {{
      window.filled = document.querySelector('input.el-input__inner').value;
      document.querySelector('.el-dialog__wrapper').remove();
    }};
  }}, 700);
</script>
</body></html>"""
    page_file = tmp_path / "gitis_unlock.html"
    page_file.write_text(html, encoding="utf-8")

    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        await page.goto(page_file.as_uri())
        await resolve_blockage(page, delay_s=(0.0, 0.0), wait_s=3.0)
        assert await page.evaluate("window.filled") == "81"
        assert await page.evaluate("window.events") == [{"expression": "90 - 9", "result": 81}]
        await browser.close()
