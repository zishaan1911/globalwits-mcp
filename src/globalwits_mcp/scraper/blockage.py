"""Locate and solve GTIS6.0's code=50020 unlock dialog with globalwits-utils.

globalwits-utils' generic image/input matcher can miss GTIS6.0's Element UI prompt.
The portal's prompt uses exactly these elements:

* ``img.el-image__inner`` for the math image
* ``input.el-input__inner`` for the answer field

The dialog is also rendered by Vue only after the ``code=50020`` response arrives,
so we wait briefly for it instead of checking only once. ``globalwits-utils`` still
does the OCR, math evaluation, typing, submission and ``blockage-resolved`` event.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
import time
from typing import Any

from globalwits_utils import resolver as _resolver
from globalwits_utils.blockage import detect_blockage_dialog as _detect_generic
from globalwits_utils.resolver import BlockageError, resolve_blockage as _resolve_blockage

# Find the GTIS6.0 Element UI unlock prompt, tag its input/button for globalwits-utils,
# and return the image rectangle and bytes (or null so the generic detector can try).
_GTIS_DIALOG_JS = r"""() => {
  const visible = (el) => {
    const s = getComputedStyle(el), r = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0' && r.width > 0 && r.height > 0;
  };
  const boxOf = (el) => {
    const r = el.getBoundingClientRect();
    return {x: r.x, y: r.y, width: r.width, height: r.height};
  };
  const center = (el) => {
    const r = el.getBoundingClientRect();
    return {x: r.x + r.width / 2, y: r.y + r.height / 2};
  };
  const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
  const labelOf = (el) => String(
    el.innerText || el.value || el.getAttribute('aria-label') || ''
  ).replace(/\s+/g, '').trim();
  const dialogRoot = (el) => el.closest(
    '.el-dialog__wrapper, .el-dialog, .el-message-box__wrapper, ' +
    '.verifyDialog, [role="dialog"], [class*="dialog" i], ' +
    '[class*="verify" i], [class*="challenge" i], [class*="modal" i]'
  );
  const attrText = (el) => [
    el.getAttribute('placeholder'), el.getAttribute('aria-label'), el.getAttribute('title'),
    el.getAttribute('name'), el.getAttribute('id'), el.getAttribute('alt'),
    typeof el.className === 'string' ? el.className : ''
  ].filter(Boolean).join(' ');

  document.querySelectorAll('[data-gw-blockage]').forEach(el => el.removeAttribute('data-gw-blockage'));

  const images = Array.from(document.querySelectorAll('img.el-image__inner')).filter(el => {
    if (!visible(el)) return false;
    const r = el.getBoundingClientRect();
    return r.width >= 20 && r.height >= 10;
  });
  const inputs = Array.from(document.querySelectorAll('input.el-input__inner')).filter(el => {
    if (!visible(el) || el.disabled || el.readOnly) return false;
    const t = (el.getAttribute('type') || 'text').toLowerCase();
    return !['hidden', 'checkbox', 'radio', 'password', 'submit', 'button', 'file', 'image', 'reset'].includes(t);
  });
  if (!images.length || !inputs.length) return null;

  let best = null;
  for (const img of images) {
    const imgRect = img.getBoundingClientRect(), imgCenter = center(img);
    const imgDialog = dialogRoot(img);
    for (const input of inputs) {
      const inputRect = input.getBoundingClientRect(), inputCenter = center(input);
      const inputDialog = dialogRoot(input);
      const sharedDialog = imgDialog && inputDialog && (imgDialog === inputDialog ||
        imgDialog.contains(inputDialog) || inputDialog.contains(imgDialog));
      let score = -dist(imgCenter, inputCenter) * 0.4;
      if (sharedDialog) score += 1000;
      else if (imgDialog && inputDialog) score -= 200;
      if (/answer|verify|verification|code|challenge|captcha|请输入|验证|答案/i.test(attrText(input))) score += 100;
      if (inputRect.top >= imgRect.bottom - 30) score += 80;
      if (Math.abs(inputCenter.x - imgCenter.x) < Math.max(imgRect.width, 120)) score += 60;
      if (!best || score > best.score) best = {score, img, input, imgDialog, inputDialog};
    }
  }
  if (!best) return null;

  const { img, input } = best;
  const root = best.imgDialog || best.inputDialog || input.closest('form') || img.parentElement || document.body;
  const inRoot = Array.from(root.querySelectorAll('button, [role="button"], .el-button, a')).filter(visible);
  const everywhere = inRoot.length ? inRoot : Array.from(document.querySelectorAll('button, [role="button"], .el-button, a')).filter(visible);
  const inputCenter = center(input);
  let ok = null, okScore = -Infinity;
  for (const b of everywhere) {
    const label = labelOf(b);
    const exact = /^(ok|确定|确认|提交|submit|verify|验证|继续|continue)$/i.test(label);
    const partial = /(ok|确定|确认|提交|submit|verify|验证|继续|continue)/i.test(label);
    let score = -dist(center(b), inputCenter) * 0.4;
    if (exact) score += 1000;
    else if (partial) score += 500;
    if (b.classList && b.classList.contains('el-button--primary')) score += 100;
    if (b.tagName === 'BUTTON' || b.getAttribute('role') === 'button' ||
        (b.classList && b.classList.contains('el-button'))) score += 20;
    if (score > okScore) { okScore = score; ok = b; }
  }
  if (ok) {
    const label = labelOf(ok);
    const matched = /(ok|确定|确认|提交|submit|verify|验证|继续|continue)/i.test(label)
      || (ok.classList && ok.classList.contains('el-button--primary')) || ok.type === 'submit';
    if (!matched) ok = null;
  }

  input.setAttribute('data-gw-blockage', 'input');
  if (ok) ok.setAttribute('data-gw-blockage', 'ok');

  let data = null;
  if (img.complete && img.naturalWidth) {
    try {
      const c = document.createElement('canvas');
      c.width = img.naturalWidth;
      c.height = img.naturalHeight;
      c.getContext('2d').drawImage(img, 0, 0);
      data = c.toDataURL('image/png').split(',')[1];
    } catch (e) {}  // cross-origin image: Python falls back to an element screenshot
  }
  return {image: boxOf(img), data: data, hinted: true};
}"""


async def detect_blockage_dialog(page: Any) -> dict | None:
    """Find GTIS6.0's Element UI unlock dialog, falling back to globalwits-utils' detector."""
    try:
        info = await page.evaluate(_GTIS_DIALOG_JS)
        if info:
            return info
    except Exception:
        pass
    return await _detect_generic(page)


@contextlib.asynccontextmanager
async def _patched_detector() -> AsyncIterator[None]:
    """Make globalwits-utils' resolver use the GTIS-aware detector for this call."""
    original = _resolver.detect_blockage_dialog
    _resolver.detect_blockage_dialog = detect_blockage_dialog
    try:
        yield
    finally:
        _resolver.detect_blockage_dialog = original


async def _wait_for_prompt(page: Any, wait_s: float) -> None:
    """Wait for Vue to render the prompt.

    An unrelated Element UI notice can already be on screen when the code=50020
    response arrives; do not treat that as a reason to stop waiting for the
    actual img.el-image__inner / input.el-input__inner prompt.
    """
    deadline = time.monotonic() + max(0.0, wait_s)
    while True:
        if await detect_blockage_dialog(page):
            return
        now = time.monotonic()
        if now >= deadline:
            return
        await page.wait_for_timeout(min(150, max(0, int((deadline - now) * 1000))))


async def resolve_blockage(
    page: Any,
    *,
    delay_s: tuple[float, float] = _resolver.DEFAULT_DELAY_S,
    wait_s: float = 2.0,
    event_name: str = _resolver.RESOLVED_EVENT,
    emit: Any = None,
) -> None:
    """Wait for GTIS6.0's unlock dialog and solve it with globalwits-utils."""
    await _wait_for_prompt(page, wait_s)
    async with _patched_detector():
        await _resolve_blockage(
            page,
            delay_s=delay_s,
            wait_s=0.0,
            event_name=event_name,
            emit=emit,
        )


__all__ = ["BlockageError", "detect_blockage_dialog", "resolve_blockage"]
