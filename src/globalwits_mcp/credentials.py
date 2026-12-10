"""GlobalWits sign-in credentials: .env / environment first, then the OS credential store.

Credentials saved from the Report Studio go into the OS store via `keyring` (Windows Credential
Manager, macOS Keychain, Secret Service on Linux), so the password is never written to a
plaintext file. Nothing in this module logs or returns the password except `get_credentials`,
which is only called by the sign-in code.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from typing import TypeVar

SERVICE = "globalwits-mcp"
_USERNAME_KEY = "__username__"

# A locked keyring (common on Linux) makes keyring calls wait for the user to unlock it in a system
# prompt. Never wait on that longer than these, so the MCP client does not time out first.
READ_TIMEOUT_S = 5.0
SAVE_TIMEOUT_S = 20.0

T = TypeVar("T")


class CredentialStoreTimeout(RuntimeError):
    """The OS credential store did not answer in time (usually: it is locked and waiting for a password)."""


def _with_timeout(fn: Callable[[], T], timeout_s: float) -> T:
    """Run a keyring call in a daemon thread; give up after timeout_s (the call may finish later)."""
    result: dict[str, object] = {}

    def target() -> None:
        try:
            result["value"] = fn()
        except BaseException as exc:  # handed back to the caller below
            result["error"] = exc

    worker = threading.Thread(target=target, name="globalwits-keyring", daemon=True)
    worker.start()
    worker.join(timeout_s)
    if worker.is_alive():
        raise CredentialStoreTimeout("The system credential store did not answer in time.")
    if "error" in result:
        raise result["error"]  # type: ignore[misc]
    return result.get("value")  # type: ignore[return-value]


def _locked_store_help() -> str:
    from globalwits_mcp.config import ENV_FILE

    return (
        "Your system keyring did not answer in time. On Linux this usually means it is locked: a window "
        "asking for a password is the keyring's own prompt. Enter your computer login password there "
        "(not your GlobalWits password), then click Save again. Or skip the keyring: put "
        f"GLOBALWITS_USERNAME and GLOBALWITS_PASSWORD in {ENV_FILE} and restart the MCP server."
    )


def _keyring():
    try:
        import keyring

        return keyring
    except Exception:  # keyring missing or no usable backend
        return None


def get_credentials() -> tuple[str, str] | None:
    """Return (username, password), or None when no complete pair is configured."""
    user = os.getenv("GLOBALWITS_USERNAME")
    pwd = os.getenv("GLOBALWITS_PASSWORD")
    if user and pwd:
        return user, pwd
    kr = _keyring()
    if kr is None:
        return None

    def read() -> tuple[str, str] | None:
        stored_user = user or kr.get_password(SERVICE, _USERNAME_KEY)
        if not stored_user:
            return None
        stored_pwd = kr.get_password(SERVICE, stored_user)
        return (stored_user, stored_pwd) if stored_pwd else None

    try:
        return _with_timeout(read, READ_TIMEOUT_S)
    except Exception:
        return None


def credentials_source() -> str | None:
    """Where credentials come from: 'env', 'credential_store', or None."""
    if os.getenv("GLOBALWITS_USERNAME") and os.getenv("GLOBALWITS_PASSWORD"):
        return "env"
    return "credential_store" if get_credentials() else None


def configured_username() -> str | None:
    creds = get_credentials()
    return creds[0] if creds else None


def save_credentials(username: str, password: str) -> None:
    kr = _keyring()
    if kr is None:
        raise RuntimeError("No OS credential store is available. Put GLOBALWITS_USERNAME / GLOBALWITS_PASSWORD in .env instead.")

    def write() -> None:
        previous = kr.get_password(SERVICE, _USERNAME_KEY)
        if previous and previous != username:
            try:
                kr.delete_password(SERVICE, previous)
            except Exception:
                pass
        kr.set_password(SERVICE, username, password)
        kr.set_password(SERVICE, _USERNAME_KEY, username)

    try:
        _with_timeout(write, SAVE_TIMEOUT_S)
    except CredentialStoreTimeout:
        raise RuntimeError(_locked_store_help()) from None


def clear_credentials() -> bool:
    kr = _keyring()
    if kr is None:
        return False

    def remove() -> bool:
        removed = False
        user = kr.get_password(SERVICE, _USERNAME_KEY)
        if user:
            kr.delete_password(SERVICE, user)
            removed = True
        try:
            kr.delete_password(SERVICE, _USERNAME_KEY)
        except Exception:
            pass
        return removed

    try:
        return _with_timeout(remove, SAVE_TIMEOUT_S)
    except Exception:
        return False
