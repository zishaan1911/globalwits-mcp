"""GlobalWits sign-in credentials: .env / environment first, then the OS credential store.

Credentials saved from the Report Studio go into the OS store via `keyring` (Windows Credential
Manager, macOS Keychain, Secret Service on Linux), so the password is never written to a
plaintext file. Nothing in this module logs or returns the password except `get_credentials`,
which is only called by the sign-in code.
"""

from __future__ import annotations

import os

SERVICE = "globalwits-mcp"
_USERNAME_KEY = "__username__"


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
    try:
        stored_user = user or kr.get_password(SERVICE, _USERNAME_KEY)
        if not stored_user:
            return None
        stored_pwd = kr.get_password(SERVICE, stored_user)
    except Exception:
        return None
    return (stored_user, stored_pwd) if stored_pwd else None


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
    previous = kr.get_password(SERVICE, _USERNAME_KEY)
    if previous and previous != username:
        try:
            kr.delete_password(SERVICE, previous)
        except Exception:
            pass
    kr.set_password(SERVICE, username, password)
    kr.set_password(SERVICE, _USERNAME_KEY, username)


def clear_credentials() -> bool:
    kr = _keyring()
    if kr is None:
        return False
    removed = False
    try:
        user = kr.get_password(SERVICE, _USERNAME_KEY)
        if user:
            kr.delete_password(SERVICE, user)
            removed = True
        kr.delete_password(SERVICE, _USERNAME_KEY)
    except Exception:
        pass
    return removed
