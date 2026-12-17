"""Solve GlobalWits GTIS6.0's LazyCaptcha prompt and fill it in during a Playwright run.

GTIS6.0 asks for an image captcha (generated with LazyCaptcha) after every ~50
searches (API code 50020). LazyCaptcha lays each glyph out in a vertical slot on a
white background, in one of eleven bundled fonts, with 1px interference lines and
bubbles. We render every character in those fonts with PIL and match each glyph slot
against the screenshot, ignoring the thin interference noise. Arithmetic captchas
(``5-2=?``) are evaluated; word/number captchas are returned as typed.

The bundled fonts come from https://github.com/pojianbing/LazyCaptcha (MIT).
"""

from __future__ import annotations

from functools import lru_cache
from io import BytesIO
import re
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONT_DIR = Path(__file__).with_name("fonts")
FONT_NAMES = (
    "actionj", "epilog", "fresnel", "headache", "kaiti", "lexo",
    "prefix", "progbot", "ransom", "robot", "scandal",
)
# Characters.DEFAULT from LazyCaptcha (0-9, a-z, A-Z with look-alikes removed),
# plus the arithmetic captcha operators.
CHARS = "0123456789abcdefghkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ+-=?"
# Lowercase first, so visually identical upper/lower pairs (e.g. Actionj E/e)
# resolve to a canonical character; LazyCaptcha compares case-insensitively by default.
_CHAR_ORDER = "abcdefghkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ0123456789+-=?"
_INK_THRESHOLD = 80  # max RGB deviation from white; ignores JPEG ringing and faint lines
_TEMPLATE_THRESHOLD = 120
_ARITH_RE = re.compile(r"^[0-9]+(?:[+\-x][0-9]+)+=\?$")
_config_cache: dict[tuple[int, int], tuple[str, int, bool, str]] = {}


@lru_cache(maxsize=128)
def _templates(font: str, size: int, bold: bool) -> tuple[tuple[str, np.ndarray, np.ndarray], ...]:
    """Render every character in one LazyCaptcha font, as baseline-relative point lists."""
    path = FONT_DIR / f"{font}.ttf"
    if not path.exists():
        return ()
    pil_font = ImageFont.truetype(str(path), size)
    pad = 64
    entries: list[tuple[str, np.ndarray, np.ndarray]] = []
    seen: set[tuple[int, int, int, int, int, int]] = set()
    for ch in _CHAR_ORDER:
        img = Image.new("L", (2 * pad, 2 * pad), 0)
        ImageDraw.Draw(img).text((pad, pad), ch, fill=255, font=pil_font, anchor="ls")
        arr = np.asarray(img) > _TEMPLATE_THRESHOLD
        if bold:
            thick = arr.copy()
            thick[1:] |= arr[:-1]
            thick[:-1] |= arr[1:]
            thick[:, 1:] |= arr[:, :-1]
            thick[:, :-1] |= arr[:, 1:]
            arr = thick
        ys, xs = np.nonzero(arr)
        if len(ys) == 0:
            continue
        sig = (len(ys), int(ys.min()), int(ys.max()), int(xs.min()), int(xs.max()), hash(arr.tobytes()))
        if sig in seen:
            continue
        seen.add(sig)
        entries.append((ch, (ys - pad).astype(np.int16), (xs - pad).astype(np.int16)))
    return tuple(entries)


_REF_SIZE = 96


@lru_cache(maxsize=32)
def _base_templates(font: str, bold: bool) -> tuple[tuple[str, np.ndarray, np.ndarray], ...]:
    """Render every character once at a reference size, for scaling to any scan size."""
    path = FONT_DIR / f"{font}.ttf"
    if not path.exists():
        return ()
    pil_font = ImageFont.truetype(str(path), _REF_SIZE)
    pad = _REF_SIZE
    entries: list[tuple[str, np.ndarray, np.ndarray]] = []
    seen: set[tuple[int, int, int, int, int, int]] = set()
    for ch in _CHAR_ORDER:
        img = Image.new("L", (2 * pad, 2 * pad), 0)
        ImageDraw.Draw(img).text((pad, pad), ch, fill=255, font=pil_font, anchor="ls")
        arr = np.asarray(img) > _TEMPLATE_THRESHOLD
        if bold:
            thick = arr.copy()
            thick[1:] |= arr[:-1]
            thick[:-1] |= arr[1:]
            thick[:, 1:] |= arr[:, :-1]
            thick[:, :-1] |= arr[:, 1:]
            arr = thick
        ys, xs = np.nonzero(arr)
        if len(ys) == 0:
            continue
        sig = (len(ys), int(ys.min()), int(ys.max()), int(xs.min()), int(xs.max()), hash(arr.tobytes()))
        if sig in seen:
            continue
        seen.add(sig)
        entries.append((ch, (ys - pad).astype(np.float32), (xs - pad).astype(np.float32)))
    return tuple(entries)


@lru_cache(maxsize=256)
def _scaled_templates(font: str, size: int, bold: bool) -> tuple[tuple[str, np.ndarray, np.ndarray], ...]:
    scale = size / _REF_SIZE
    out = []
    for ch, dy, dx in _base_templates(font, bold):
        ys = np.round(dy * scale).astype(np.int16)
        xs = np.round(dx * scale).astype(np.int16)
        pts = np.unique(np.stack([ys, xs], axis=1), axis=0)
        out.append((ch, pts[:, 0], pts[:, 1]))
    return tuple(out)


def _ink_mask(image: Image.Image) -> np.ndarray:
    arr = np.asarray(image.convert("RGB"), dtype=np.int16)
    return ((255 - arr).max(axis=2) > _INK_THRESHOLD).astype(np.int16)


@lru_cache(maxsize=128)
def _baseline(font: str, size: int, height: int) -> int:
    pil_font = ImageFont.truetype(str(FONT_DIR / f"{font}.ttf"), size)
    box = ImageDraw.Draw(Image.new("L", (1, 1))).textbbox((0, 0), "Ag", font=pil_font)
    return round((height + (box[3] - box[1])) / 2)


def _decode(
    mask: np.ndarray,
    font: str,
    size: int,
    bold: bool,
    slots: int,
    allowed: list[set[str]] | None = None,
    exact: bool = False,
) -> tuple[float, str]:
    """Match the ink mask against one font/size over `slots` equal-width glyph cells."""
    temps = _templates(font, size, bold) if exact else _scaled_templates(font, size, bold)
    if not temps:
        return -1.0, ""
    height, width = mask.shape
    baseline = _baseline(font, size, height)
    offsets = np.arange(-5, 6)
    cell = width / slots
    chars: list[str] = []
    total = 0.0
    for i in range(slots):
        left = round(i * cell)
        right = min(width - 1, round((i + 1) * cell) - 1)
        xs = np.arange(left, right + 1)
        ys_grid = (offsets + baseline)[:, None]
        xs_grid = xs[None, :]
        actual_ink = int(mask[:, max(0, left - 6) : min(width, right + 7)].sum())
        best_score, best_char = -1.0, ""
        permitted = allowed[i] if allowed is not None else None
        for ch, dy, dx in temps:
            if permitted is not None and ch not in permitted:
                continue
            yy = ys_grid[None, :, :] + dy[:, None, None]
            xx = xs_grid[None, :, :] + dx[:, None, None]
            ok = (yy >= 0) & (yy < height) & (xx >= 0) & (xx < width)
            hit = (mask[np.clip(yy, 0, height - 1), np.clip(xx, 0, width - 1)] * ok).sum(0)
            score = float(2 * hit.max() / (len(dy) + actual_ink + 1e-6))
            if score > best_score:
                best_score, best_char = score, ch
        total += best_score
        chars.append(best_char)
    return total / slots, "".join(chars)


def _evaluate_arithmetic(text: str) -> str | None:
    if not _ARITH_RE.match(text):
        return None
    expr = text[:-2].replace("x", "*")
    try:
        return str(int(eval(expr, {"__builtins__": {}}, {})))
    except Exception:
        return None


_DIGITS = set("0123456789")
_OPS = set("+-x")


def _decode_arithmetic(
    mask: np.ndarray, font: str, size: int, bold: bool, exact: bool = False
) -> tuple[float, str | None]:
    """Decode a two-operand LazyCaptcha arithmetic image (``d op d = ?``)."""
    allowed = [_DIGITS, _OPS, _DIGITS, {"="}, {"?"}]
    score, text = _decode(mask, font, size, bold, 5, allowed=allowed, exact=exact)
    return score, _evaluate_arithmetic(text)


def _solve_auto(image: Image.Image) -> str:
    mask = _ink_mask(image)
    height, width = mask.shape
    key = (width, height)
    cached = _config_cache.get(key)

    if cached:
        font, size, bold, kind = cached
        if kind == "arith":
            score, text = _decode(
                mask, font, size, bold, 5,
                allowed=[_DIGITS, _OPS, _DIGITS, {"="}, {"?"}],
                exact=True,
            )
            answer = _evaluate_arithmetic(text)
            if answer is not None and score > 0.3:
                return answer
        else:
            score, text = _decode(mask, font, size, bold, 4, exact=True)
            if score > 0.3 and "?" not in text and "=" not in text:
                return text
        _config_cache.pop(key, None)

    lo = max(10, round(height * 0.4))
    hi = max(lo + 2, min(80, round(height * 0.95)))
    base = round(height * 0.58)
    quick_sizes = sorted(
        {s for s in range(base - 4, base + 5) if lo <= s <= hi}
        | {s for s in (round(height * 0.5), round(height * 0.64)) if lo <= s <= hi}
    )
    word_candidates: list[tuple[float, str, int, bool]] = []
    arith_candidates: list[tuple[float, str, int, bool]] = []

    def scan(font: str, sizes: list[int], exact: bool = False) -> None:
        for bold in (False, True):
            for size in sizes:
                score, text = _decode(mask, font, size, bold, 4, exact=exact)
                word_candidates.append((score, font, size, bold))
                if "?" in text or "=" in text:
                    ascore, answer = _decode_arithmetic(mask, font, size, bold, exact=exact)
                    if answer is not None:
                        arith_candidates.append((ascore, font, size, bold))

    scan("actionj", quick_sizes)
    best_word_scan = max((c[0] for c in word_candidates), default=-1.0)
    best_arith_scan = max((c[0] for c in arith_candidates), default=-1.0)
    if best_arith_scan < 0.35 and best_word_scan < 0.52:
        scan("actionj", list(range(lo, hi + 1)))
        best_word_scan = max((c[0] for c in word_candidates), default=-1.0)
        best_arith_scan = max((c[0] for c in arith_candidates), default=-1.0)
    if best_arith_scan < 0.35 and best_word_scan < 0.52:
        coarse = sorted(set(range(lo, hi + 1, 2)) | {lo, hi})
        for font in FONT_NAMES:
            if font != "actionj":
                scan(font, coarse)

    # Re-score the best candidates with exact (non-scaled) templates.
    word_candidates.sort(reverse=True)
    arith_candidates.sort(reverse=True)
    best_word = (-1.0, "actionj", base, False, "")
    seen: set[tuple[str, int, bool]] = set()
    for _score, font, size, bold in word_candidates:
        if (font, size, bold) in seen:
            continue
        seen.add((font, size, bold))
        escore, etext = _decode(mask, font, size, bold, 4, exact=True)
        if escore > best_word[0]:
            best_word = (escore, font, size, bold, etext)
        if len(seen) >= 5:
            break
    if best_word[0] > 0:
        for size in (best_word[2] - 1, best_word[2] + 1):
            if lo <= size <= hi:
                escore, etext = _decode(mask, best_word[1], size, best_word[3], 4, exact=True)
                if escore > best_word[0]:
                    best_word = (escore, best_word[1], size, best_word[3], etext)
    best_arith = (-1.0, "actionj", base, False, None)
    seen.clear()
    for _score, font, size, bold in arith_candidates:
        if (font, size, bold) in seen:
            continue
        seen.add((font, size, bold))
        escore, etext = _decode(
            mask, font, size, bold, 5,
            allowed=[_DIGITS, _OPS, _DIGITS, {"="}, {"?"}],
            exact=True,
        )
        answer = _evaluate_arithmetic(etext)
        if answer is not None and escore > best_arith[0]:
            best_arith = (escore, font, size, bold, answer)
        if len(seen) >= 5:
            break

    if best_arith[4] is not None and best_arith[0] > best_word[0] - 0.03:
        _config_cache[key] = (best_arith[1], best_arith[2], best_arith[3], "arith")
        return best_arith[4]
    if best_word[0] > 0.35:
        _config_cache[key] = (best_word[1], best_word[2], best_word[3], "word")
    return best_word[4]


def solve_captcha_image(data: bytes) -> str:
    """Return the answer for a LazyCaptcha image (solved text or arithmetic result)."""
    image = Image.open(BytesIO(data))
    return _solve_auto(image)


_FIND_CAPTCHA_JS = r"""() => {
  const visible = (el) => {
    const s = getComputedStyle(el), r = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0;
  };
  const inputs = Array.from(document.querySelectorAll('input')).filter(visible);
  const input = inputs.find(i => /answer/i.test(i.getAttribute('placeholder') || ''))
    || inputs.find(i => i.closest('.verifyDialog, [class*="captcha" i], [class*="verify" i]'));
  if (!input) return null;
  const root = input.closest('.verifyDialog, .el-dialog__wrapper, .el-message-box__wrapper, .el-dialog, [class*="captcha" i], [class*="verify" i], [role="dialog"]') || document.body;
  const box = (el) => {
    const r = el.getBoundingClientRect();
    return {x: r.x, y: r.y, width: r.width, height: r.height};
  };
  const images = Array.from(root.querySelectorAll('img, canvas')).filter(el => {
    if (!visible(el)) return false;
    const r = el.getBoundingClientRect();
    return r.width >= 40 && r.height >= 15;
  }).sort((a, b) => {
    const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
    return rb.width * rb.height - ra.width * ra.height;
  });
  const buttons = Array.from(root.querySelectorAll('button, [role="button"], .el-button')).filter(visible);
  const ok = buttons.find(b => /^(ok|确定|确认|submit|提交)$/i.test((b.innerText || '').trim()));
  const refresh = Array.from(root.querySelectorAll('[class*="refresh" i], .el-icon-refresh')).find(visible);
  input.setAttribute('data-gw-captcha', 'input');
  if (ok) ok.setAttribute('data-gw-captcha', 'ok');
  if (refresh) refresh.setAttribute('data-gw-captcha', 'refresh');
  let data = null;
  if (images.length && images[0].tagName === 'IMG' && images[0].complete && images[0].naturalWidth) {
    try {
      const c = document.createElement('canvas');
      c.width = images[0].naturalWidth;
      c.height = images[0].naturalHeight;
      c.getContext('2d').drawImage(images[0], 0, 0);
      data = c.toDataURL('image/png').split(',')[1];
    } catch (e) {}
  }
  return {image: images.length ? box(images[0]) : null, data: data};
}"""


async def detect_captcha_dialog(page) -> dict | None:
    """Return details of the captcha dialog if it is showing, else None."""
    try:
        return await page.evaluate(_FIND_CAPTCHA_JS)
    except Exception:
        return None


async def solve_and_submit_captcha(page, emit=None, attempts: int = 3) -> bool:
    """Detect the LazyCaptcha dialog, solve its image, fill the answer and click OK."""
    import asyncio
    import base64

    def report(msg: str) -> None:
        if emit:
            emit(msg)

    for attempt in range(attempts):
        info = await detect_captcha_dialog(page)
        if not info and attempt == 0:
            # The dialog is rendered asynchronously after GTIS6.0 returns code=50020.
            for _ in range(20):
                await page.wait_for_timeout(250)
                info = await detect_captcha_dialog(page)
                if info:
                    break
        if not info:
            return False
        rect = info.get("image")
        if not rect:
            report("Captcha dialog found but its image could not be located.")
            return False
        if info.get("data"):
            shot = base64.b64decode(info["data"])
        else:
            try:
                shot = await page.screenshot(clip=rect)
            except Exception as exc:
                report(f"Could not capture the captcha image: {exc}")
                return False
        try:
            answer = await asyncio.to_thread(solve_captcha_image, shot)
        except Exception as exc:
            report(f"Captcha solver failed: {exc}")
            return False
        if not answer:
            report("Captcha solver returned an empty answer.")
            break
        report(f"Captcha answer: {answer} (attempt {attempt + 1}/{attempts})")
        inp = page.locator("[data-gw-captcha='input']").first
        try:
            await inp.fill(answer)
            ok = page.locator("[data-gw-captcha='ok']").first
            if await ok.count():
                await ok.click()
            else:
                await inp.press("Enter")
        except Exception as exc:
            report(f"Could not submit the captcha answer: {exc}")
            return False
        for _ in range(12):
            await page.wait_for_timeout(250)
            if not await detect_captcha_dialog(page):
                return True
        refresh = page.locator("[data-gw-captcha='refresh']").first
        if await refresh.count():
            try:
                await refresh.click()
                await page.wait_for_timeout(500)
            except Exception:
                pass
    return False
