"""Admin auth: one bcrypt-hashed password, a stdlib-HMAC-signed session cookie (no itsdangerous in km's lock).

A token is ``<expiry>.<nonce>.<hex hmac-sha256(secret, "<expiry>.<nonce>")>``. Logout revokes the nonce in
memory (a restart drops the revocation list; tokens still expire after :data:`SESSION_TTL_S`, and a restart
without ``KMEVAL_SESSION_SECRET`` set invalidates every token because the secret is then random).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time

import bcrypt

COOKIE = "kmeval_session"
SESSION_TTL_S = 12 * 3600


def check_password(password: str, password_hash: str | None) -> bool:
    """bcrypt check; False (never an exception) for a missing hash, a malformed hash or an over-long
    password."""
    if not password_hash or not password:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


class SessionSigner:
    def __init__(self, secret: str | bytes | None, ttl_s: int = SESSION_TTL_S) -> None:
        if not secret:
            secret = secrets.token_bytes(32)
        self._key = secret.encode("utf-8") if isinstance(secret, str) else secret
        self.ttl_s = ttl_s
        self._revoked: dict[str, float] = {}
        self._lock = threading.Lock()

    def _sig(self, payload: str) -> str:
        return hmac.new(self._key, payload.encode("ascii"), hashlib.sha256).hexdigest()

    def issue(self, now: float | None = None) -> str:
        exp = int((now if now is not None else time.time()) + self.ttl_s)
        payload = f"{exp}.{secrets.token_hex(16)}"
        return f"{payload}.{self._sig(payload)}"

    def _parse(self, token: str | None) -> tuple[int, str] | None:
        if not token:
            return None
        parts = token.split(".")
        if len(parts) != 3:
            return None
        exp_s, nonce, sig = parts
        if not exp_s.isdigit() or not nonce.isalnum():
            return None
        if not hmac.compare_digest(self._sig(f"{exp_s}.{nonce}"), sig):
            return None
        return int(exp_s), nonce

    def verify(self, token: str | None, now: float | None = None) -> bool:
        p = self._parse(token)
        if p is None:
            return False
        exp, nonce = p
        t = now if now is not None else time.time()
        if exp < t:
            return False
        with self._lock:
            return nonce not in self._revoked

    def revoke(self, token: str | None) -> None:
        p = self._parse(token)
        if p is None:
            return
        exp, nonce = p
        t = time.time()
        with self._lock:
            self._revoked = {n: e for n, e in self._revoked.items() if e >= t}
            self._revoked[nonce] = exp
