"""Who may use the dashboard: one optional password and the sessions it grants.

The password comes from ``ADVISOR_PASSWORD`` when that is set; otherwise the reader sets it on the
Settings page and only a salted scrypt digest is kept. It lives in its own settings section,
which the Settings API never reads, so nothing about it is ever sent to a browser.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque

from . import wording
from .store import Store

SESSION_SECONDS = 30 * 86400
LOGIN_ATTEMPTS, LOGIN_WINDOW = 6, 300.0
MIN_PASSWORD_CHARS = 8
SECTION = "access"


class TooManyAttempts(Exception):
    """Password guesses from one client are being throttled."""


def _digest(password: str, salt: bytes) -> str:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32).hex()


class Gate:
    def __init__(self, store: Store, fixed_password: str = "") -> None:
        self._store = store
        self._fixed = fixed_password
        self._saved: dict[str, str] = store.load_settings().get(SECTION) or {}
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    @property
    def required(self) -> bool:
        return bool(self._fixed or self._saved.get("hash"))

    @property
    def managed_here(self) -> bool:
        """False when the environment fixes the password and the dashboard cannot change it."""
        return not self._fixed

    def _key(self) -> bytes:
        # Changing the password changes the key, which signs every earlier session out.
        material = self._fixed or f"{self._saved.get('secret', '')}:{self._saved.get('hash', '')}"
        return hashlib.sha256(f"advisor-session:{material}".encode()).digest()

    def _sign(self, issued: str) -> str:
        return hmac.new(self._key(), issued.encode(), hashlib.sha256).hexdigest()

    def approval_seal(self, ident: str, terms: str) -> str:
        """Invalidate a private live mandate on a dashboard key change, even across restarts."""
        return self._sign(f"portfolio-approval:{ident}:{terms}") if self.required else ""

    def _session_digest(self, token: str) -> str:
        # Only the browser holds the random cookie. A different password cannot match its record.
        return self._sign(f"dashboard-session:{token}")

    def issue(self) -> str:
        token = secrets.token_hex(32)
        self._store.add_dashboard_session(self._session_digest(token), SESSION_SECONDS)
        return token

    def valid(self, token: str | None) -> bool:
        return not self.required or bool(
            token and self._store.dashboard_session_active(self._session_digest(token))
        )

    def revoke(self, token: str | None) -> None:
        if token:
            self._store.revoke_dashboard_session(self._session_digest(token))

    def _matches(self, password: str) -> bool:
        if self._fixed:
            return hmac.compare_digest(password.encode(), self._fixed.encode())
        if not self._saved.get("hash"):
            return False
        return hmac.compare_digest(_digest(password, bytes.fromhex(self._saved["salt"])), self._saved["hash"])

    def check(self, client: str, password: str) -> bool:
        """Whether the password is right; repeated misses from one client are refused for a while."""
        attempts = self._failures[client]
        while attempts and time.time() - attempts[0] > LOGIN_WINDOW:
            attempts.popleft()
        if len(attempts) >= LOGIN_ATTEMPTS:
            raise TooManyAttempts
        if self._matches(password):
            attempts.clear()
            return True
        attempts.append(time.time())
        return False

    def set_password(self, password: str) -> None:
        """Set or change the dashboard's own password; an empty string removes it."""
        if self._fixed:
            raise ValueError(wording.say("访问密码由环境变量 ADVISOR_PASSWORD 设定，请在那里修改"))
        if password and len(password) < MIN_PASSWORD_CHARS:
            raise ValueError(wording.say("密码至少需要 {count} 个字符", count=MIN_PASSWORD_CHARS))
        saved = {}
        if password:
            salt = secrets.token_bytes(16)
            saved = {
                "salt": salt.hex(),
                "hash": _digest(password, salt),
                "secret": secrets.token_hex(32),
            }
        with self._store.transaction():
            self._store.save_settings(SECTION, saved)
            self._store.clear_dashboard_sessions()
        self._saved = saved
