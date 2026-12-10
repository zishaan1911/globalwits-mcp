"""Single-password login for the web app.

The password is stored as a scrypt hash in .state/web_auth.json, never in plaintext. Sessions are
signed cookies (HMAC-SHA256 with a random key kept in the same file); setting a new password
replaces the key, which signs everybody out. Failed logins are rate limited per client and overall.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import threading
import time

from globalwits_mcp.config import get_settings

MIN_PASSWORD_LENGTH = 20
SESSION_DAYS = 30
COOKIE_NAME = "gw_session"

# scrypt cost: ~50 ms per check, which makes guessing slow without bothering a person.
_SCRYPT = {"n": 2**15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024, "dklen": 32}


def _auth_path() -> Path:
    return get_settings().state_dir / "web_auth.json"


def _load() -> dict | None:
    path = _auth_path()
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def password_is_set() -> bool:
    data = _load()
    return bool(data and data.get("hash"))


def generate_password() -> str:
    """A random 32-character password (about 190 bits)."""
    return secrets.token_urlsafe(24)


def set_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Use at least {MIN_PASSWORD_LENGTH} characters.")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, **_SCRYPT)
    data = {
        "hash": digest.hex(),
        "salt": salt.hex(),
        "session_key": secrets.token_hex(32),  # new key: existing sessions end
        "updated_at": int(time.time()),
    }
    path = _auth_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def verify_password(password: str) -> bool:
    data = _load()
    if not data or not data.get("hash"):
        return False
    digest = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(data["salt"]), **_SCRYPT)
    return hmac.compare_digest(digest.hex(), data["hash"])


# --- sessions --------------------------------------------------------------------------------


def _session_key() -> bytes | None:
    data = _load()
    return bytes.fromhex(data["session_key"]) if data and data.get("session_key") else None


def _sign(key: bytes, payload: str) -> str:
    mac = hmac.new(key, payload.encode("ascii"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).decode("ascii").rstrip("=")


def new_session_token() -> str:
    key = _session_key()
    if key is None:
        raise RuntimeError("No web password is set.")
    payload = f"{int(time.time()) + SESSION_DAYS * 86400}.{secrets.token_urlsafe(12)}"
    return f"{payload}.{_sign(key, payload)}"


def session_valid(token: str | None) -> bool:
    if not token:
        return False
    key = _session_key()
    if key is None:
        return False
    try:
        expires, nonce, sig = token.split(".")
        payload = f"{expires}.{nonce}"
        return hmac.compare_digest(sig, _sign(key, payload)) and int(expires) > time.time()
    except ValueError:
        return False


# --- login rate limiting ---------------------------------------------------------------------


class LoginLimiter:
    """At most `per_client` failures per client and `overall` failures in total per window."""

    def __init__(self, per_client: int = 5, overall: int = 30, window_s: float = 15 * 60) -> None:
        self.per_client = per_client
        self.overall = overall
        self.window_s = window_s
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, now: float) -> None:
        for client in list(self._fails):
            kept = [t for t in self._fails[client] if now - t < self.window_s]
            if kept:
                self._fails[client] = kept
            else:
                del self._fails[client]

    def blocked_for(self, client: str) -> float:
        """Seconds until this client may try again (0 = allowed)."""
        now = time.time()
        with self._lock:
            self._prune(now)
            mine = self._fails.get(client, [])
            every = sorted(t for ts in self._fails.values() for t in ts)
            waits = []
            if len(mine) >= self.per_client:
                waits.append(mine[-self.per_client] + self.window_s - now)
            if len(every) >= self.overall:
                waits.append(every[-self.overall] + self.window_s - now)
            return max([0.0, *waits])

    def failed(self, client: str) -> None:
        with self._lock:
            self._fails.setdefault(client, []).append(time.time())

    def succeeded(self, client: str) -> None:
        with self._lock:
            self._fails.pop(client, None)
