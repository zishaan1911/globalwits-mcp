"""Interactive headed login and headless session verification for GlobalWits GTIS6.0."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import urllib.parse

import httpx
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page, async_playwright

from globalwits_mcp.config import GlobalWitsSettings, get_settings
from globalwits_mcp.credentials import get_credentials
from globalwits_mcp.scraper.browser import WEB_STORE_URL, launch_profile, open_browser
from globalwits_mcp.scraper.models import AuthStatus
from globalwits_mcp.scraper.popups import PopupGuard

CHROME_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
LOGIN_INDICATORS = ("login", "signin", "passport", "auth/login", "user/login")


def extract_admin_token(storage_state_path) -> str | None:
    """Extract and URL-decode the GTIS6.0 Admin-Token cookie from storage_state.json."""
    try:
        data = json.loads(storage_state_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    for cookie in data.get("cookies", []):
        if cookie.get("name") == "Admin-Token" and cookie.get("value"):
            return urllib.parse.unquote(cookie["value"])
    return None


def is_login_url(url: str) -> bool:
    """Return True if the URL looks like a login/authentication redirect."""
    lower = url.lower()
    return any(token in lower for token in LOGIN_INDICATORS)


async def check_session(settings: GlobalWitsSettings | None = None) -> AuthStatus:
    """Verify the saved session; see `_check_session` for how."""
    cfg = settings or get_settings()
    status = await _check_session(cfg)
    status.auto_login_configured = cfg.has_credentials and cfg.auto_login
    return status


async def _check_session(settings: GlobalWitsSettings | None = None) -> AuthStatus:
    """Verify whether the saved storage_state.json still authenticates against GTIS6.0.

    Uses the fast `/api/Login/GetUserInfo` endpoint first (< 300ms) with the saved
    `Admin-Token` cookie, falling back to a headless Playwright check if needed.
    """
    cfg = settings or get_settings()
    state_path = cfg.storage_state_path

    if not state_path.exists():
        return AuthStatus(
            authenticated=False,
            storage_state_exists=False,
            portal_url=cfg.trade_search_url,
            message=(
                f"No saved session at {state_path}. "
                "Run `python -m globalwits_mcp.scraper.auth login` to sign in manually."
            ),
        )

    token = extract_admin_token(state_path)
    if token:
        try:
            async with httpx.AsyncClient(timeout=15.0) as http:
                resp = await http.post(
                    f"{cfg.base_url.rstrip('/')}/api/Login/GetUserInfo",
                    json={},
                    headers={
                        "Authorization": token,
                        "Referer": cfg.trade_search_url,
                        "Origin": cfg.base_url.rstrip("/"),
                        "User-Agent": CHROME_USER_AGENT,
                        "lang": "1",
                        "Accept": "application/json, text/plain, */*",
                    },
                )
            if resp.status_code == 200:
                body = resp.json()
                if body.get("code") == 20000:
                    org_name = ""
                    raw_data = body.get("data")
                    if isinstance(raw_data, str):
                        try:
                            org_name = json.loads(raw_data).get("introduction", "")
                        except Exception:
                            pass
                    suffix = f" ({org_name})" if org_name else ""
                    return AuthStatus(
                        authenticated=True,
                        storage_state_exists=True,
                        portal_url=cfg.trade_search_url,
                        current_url=cfg.trade_search_url,
                        message=f"GlobalWits GTIS6.0 session is active{suffix}.",
                    )
                return AuthStatus(
                    authenticated=False,
                    storage_state_exists=True,
                    portal_url=cfg.trade_search_url,
                    message=(
                        f"GlobalWits session expired (API code={body.get('code')}, msg={body.get('msg')}). "
                        "Run `python -m globalwits_mcp.scraper.auth login` to refresh your session."
                    ),
                )
        except Exception:
            # Fall back to headless browser verification on transient network errors
            pass

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            context = await browser.new_context(
                storage_state=str(state_path),
                user_agent=CHROME_USER_AGENT,
            )
            page = await context.new_page()
            page.set_default_timeout(cfg.timeout_ms)
            await page.goto(cfg.trade_search_url, wait_until="domcontentloaded")
            await page.wait_for_timeout(2000)
            current_url = page.url

            has_password_input = await page.locator("input[type='password']").count() > 0
            if is_login_url(current_url) or has_password_input:
                return AuthStatus(
                    authenticated=False,
                    storage_state_exists=True,
                    portal_url=cfg.trade_search_url,
                    current_url=current_url,
                    message=(
                        "GlobalWits session has expired (redirected to login). "
                        "Run `python -m globalwits_mcp.scraper.auth login` to refresh your session."
                    ),
                )

            return AuthStatus(
                authenticated=True,
                storage_state_exists=True,
                portal_url=cfg.trade_search_url,
                current_url=current_url,
                message="GlobalWits GTIS6.0 session is active.",
            )
        finally:
            await browser.close()


async def login_interactive(settings: GlobalWitsSettings | None = None) -> AuthStatus:
    """Launch a visible browser so the user can manually sign in to GlobalWits GTIS6.0.

    We intentionally never automate or bypass CAPTCHAs/2FA. Once the user completes
    sign-in and reaches the Trade Search page, storage_state.json is saved locally.
    """
    cfg = settings or get_settings()
    state_path = cfg.storage_state_path

    print(f"Opening {cfg.trade_search_url} in a visible Chromium window...")
    print("Please sign in manually (including any CAPTCHA/2FA).")
    print("Once you see the Trade Search page, return here and press ENTER to save your session.")

    async with async_playwright() as pw:
        async with open_browser(
            pw, cfg, headless=False, storage_state=state_path if state_path.exists() else None, emit=print
        ) as (context, page):
            await page.goto(cfg.trade_search_url, wait_until="domcontentloaded")

            # Wait for user confirmation in terminal so 2FA/CAPTCHAs are never interrupted
            await asyncio.to_thread(input, "\nPress ENTER after signing in to save session... ")

            current_url = page.url
            await context.storage_state(path=str(state_path))
            print(f"Saved session state to: {state_path}")
            return AuthStatus(
                authenticated=not is_login_url(current_url),
                storage_state_exists=True,
                portal_url=cfg.trade_search_url,
                current_url=current_url,
                message=f"Session saved to {state_path}.",
            )


async def manage_extensions(settings: GlobalWitsSettings | None = None) -> None:
    """Open the visible windows' browser profile so the user can add extensions; wait until it is closed."""
    cfg = settings or get_settings()
    async with async_playwright() as pw:
        context = await launch_profile(pw, cfg, no_viewport=True)
        closed = asyncio.Event()
        context.on("close", lambda *_: closed.set())
        page = context.pages[0] if context.pages else await context.new_page()
        print("Add the extensions you want from the Chrome Web Store, then close the window.")
        try:
            await page.goto(WEB_STORE_URL, wait_until="domcontentloaded")
        except PlaywrightError as exc:
            print(f"The Web Store did not load ({str(exc).splitlines()[0]}). You can still use the window.")
        await closed.wait()


LOGIN_URL_PATH = "/login"
VERIFY_DIALOG = ".verifyDialog"


async def _visible(page: Page, selector: str) -> bool:
    try:
        loc = page.locator(selector)
        for i in range(await loc.count()):
            if await loc.nth(i).is_visible():
                return True
    except Exception:
        pass
    return False


async def _submit_credentials(page: Page, cfg: GlobalWitsSettings, emit) -> str:
    """Fill the account-login form with the configured credentials and submit it.

    Returns "signed_in", "verification" (the portal asked for its slider/verification step,
    which is left to the user), "no_form", or "error: <portal message>".
    Never logs or returns the password.
    """
    password_input = page.locator("input[type='password']:visible").first
    if await password_input.count() == 0:
        # The account tab may not be the active one
        tab = page.locator(".el-tabs__item:visible").first
        if await tab.count():
            await tab.click()
            await page.wait_for_timeout(400)
        if await password_input.count() == 0:
            return "no_form"

    creds = get_credentials()
    if not creds:
        return "error: no credentials configured."
    username_input = page.locator("input.el-input__inner[type='text']:visible").first
    await username_input.fill(creds[0])
    await password_input.fill(creds[1])

    # The scraper relies on the portal's English labels ("Clean", "Export", "Start time"...)
    english = page.locator("label.el-radio:has-text('English')").first
    if await english.count() and await english.is_visible():
        await english.click()

    emit("Submitting GlobalWits credentials...")
    await page.locator("button.loginbutton:visible").first.click()

    for _ in range(40):  # ~20s
        await page.wait_for_timeout(500)
        if not is_login_url(page.url):
            return "signed_in"
        if await _visible(page, VERIFY_DIALOG):
            return "verification"
        for sel in (".el-message--error", ".el-form-item__error", ".el-message-box__message"):
            loc = page.locator(f"{sel}:visible").first
            if await loc.count():
                text = (await loc.inner_text()).strip()
                if text:
                    return f"error: {text}"
    return "error: the portal did not respond to the sign-in."


async def _finish_and_save(page: Page, context, cfg: GlobalWitsSettings) -> bool:
    """Open Trade Search, confirm it loads, and save the session."""
    if "tradesearch" not in page.url:
        await page.goto(cfg.trade_search_url, wait_until="domcontentloaded")
    try:
        await page.wait_for_selector("button.showConBtn", timeout=cfg.timeout_ms)
    except Exception:
        return False
    await page.wait_for_timeout(1200)  # let the portal finish writing its auth cookies
    await context.storage_state(path=str(cfg.storage_state_path))
    return True


async def auto_login(settings: GlobalWitsSettings | None = None, on_progress=None) -> str:
    """Sign in headlessly with the credentials from .env.

    Returns "signed_in", "verification" (a human must finish in a visible window),
    "no_credentials", or "error: ...".
    """
    cfg = settings or get_settings()
    if not cfg.has_credentials:
        return "no_credentials"

    def emit(msg: str) -> None:
        if on_progress:
            on_progress(msg)

    emit("Signing in to GlobalWits automatically...")
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            context = await browser.new_context(user_agent=CHROME_USER_AGENT, viewport={"width": 1360, "height": 960})
            page = await context.new_page()
            page.set_default_timeout(cfg.timeout_ms)
            guard = await PopupGuard(page, context, emit).start()
            await page.goto(cfg.base_url.rstrip("/") + LOGIN_URL_PATH, wait_until="domcontentloaded")
            await page.wait_for_timeout(1500)
            await guard.dismiss()
            outcome = await _submit_credentials(page, cfg, emit)
            if outcome == "signed_in":
                if await _finish_and_save(page, context, cfg):
                    emit("Signed in automatically. Session saved.")
                    return "signed_in"
                return "error: signed in, but Trade Search did not load."
            return outcome
        finally:
            await browser.close()


async def ensure_session(settings: GlobalWitsSettings | None = None, on_progress=None) -> AuthStatus:
    """Return the session status, signing in automatically first if it has expired."""
    cfg = settings or get_settings()
    status = await check_session(cfg)
    if status.authenticated or not (cfg.has_credentials and cfg.auto_login):
        return status
    outcome = await auto_login(cfg, on_progress=on_progress)
    if outcome == "signed_in":
        return await check_session(cfg)
    if outcome == "verification":
        status.message = (
            "GlobalWits asked for a verification step during automatic sign-in. "
            "Use 'Sign in' (globalwits_start_login) to finish it in a visible window."
        )
    elif outcome.startswith("error"):
        status.message = f"Automatic sign-in failed ({outcome[7:]}). Check GLOBALWITS_USERNAME / GLOBALWITS_PASSWORD in .env."
    return status


async def login_until_ready(
    settings: GlobalWitsSettings | None = None,
    on_progress=None,
    timeout_s: int = 300,
) -> AuthStatus:
    """Sign in, automatically if credentials are configured, otherwise in a visible window.

    With credentials, a headless sign-in is tried first. If the portal then asks for its
    verification step (or there are no credentials), a visible Chromium window opens with the
    credentials already filled in, and the user completes the remaining step themselves.
    Verification and CAPTCHA challenges are never solved automatically.
    """
    cfg = settings or get_settings()
    state_path = cfg.storage_state_path

    def emit(msg: str) -> None:
        if on_progress:
            on_progress(msg)

    if cfg.has_credentials:
        outcome = await auto_login(cfg, on_progress=on_progress)
        if outcome == "signed_in":
            return await check_session(cfg)
        if outcome == "verification":
            emit("GlobalWits wants a verification step. Opening a window so you can finish it...")
        else:
            emit(f"Automatic sign-in didn't work ({outcome}). Opening a window to sign in manually...")

    async with async_playwright() as pw:
        async with open_browser(
            pw,
            cfg,
            headless=False,
            storage_state=state_path if state_path.exists() else None,
            emit=emit,
            user_agent=CHROME_USER_AGENT,
            viewport={"width": 1360, "height": 960},
        ) as (context, page):
            page.set_default_timeout(cfg.timeout_ms)
            guard = await PopupGuard(page, context, emit).start()
            await page.goto(cfg.trade_search_url, wait_until="domcontentloaded")
            await page.wait_for_timeout(1500)
            await guard.dismiss()
            if cfg.has_credentials and is_login_url(page.url):
                result = await _submit_credentials(page, cfg, emit)
                if result == "verification":
                    emit("Complete the verification in the Chromium window; it continues by itself afterwards.")
                elif result.startswith("error"):
                    emit(f"Portal said: {result[7:]}. Fix it in the window, or update .env.")
            else:
                emit("A Chromium window is open. Sign in to GlobalWits there (complete any CAPTCHA/2FA).")

            deadline = asyncio.get_running_loop().time() + timeout_s
            while asyncio.get_running_loop().time() < deadline:
                if page.is_closed():
                    emit("The browser window was closed before sign-in finished.")
                    break
                if not is_login_url(page.url):
                    if await _finish_and_save(page, context, cfg):
                        emit("Signed in. Session saved.")
                    break
                await asyncio.sleep(1.5)
            else:
                emit(f"Timed out after {timeout_s}s waiting for sign-in.")

    return await check_session(cfg)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="GlobalWits GTIS6.0 session manager")
    parser.add_argument(
        "action",
        choices=["login", "status", "extensions"],
        help="'login' to sign in (automatically if GLOBALWITS_USERNAME/PASSWORD are set in .env); 'status' to check; "
        "'extensions' to add browser extensions to the visible windows",
    )
    parser.add_argument("--manual", action="store_true", help="always sign in by hand in a visible window")
    args = parser.parse_args(argv)

    if args.action == "extensions":
        try:
            asyncio.run(manage_extensions())
        except PlaywrightError as exc:
            print(f"Could not open the window. Close any other GlobalWits browser window and try again.\n{exc}")
            return 1
        return 0

    if args.action == "login" and (args.manual or not get_settings().has_credentials):
        status = asyncio.run(login_interactive())
    elif args.action == "login":
        status = asyncio.run(login_until_ready(on_progress=print))
    else:
        status = asyncio.run(check_session())

    print(json.dumps(status.model_dump(mode="json"), indent=2))
    return 0 if status.authenticated else 1


if __name__ == "__main__":
    sys.exit(main())
