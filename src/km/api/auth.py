"""Cookie-session auth (Wave 3b Task 4; addendum M9, Design §8).

Primitives (pinned signatures in the wave plan):
- ``hash_password`` / ``verify_password`` — bcrypt, rounds from ``[auth]``;
  passwords over 72 BYTES are rejected (bcrypt silently truncates there).
- ``create_session`` / ``get_session_user`` — ``km.sessions`` rows (migration
  0003); lookup lazily deletes expired rows.
- ``UserCtx`` — the authenticated-user view handed to routes.

Routes (``router`` is mounted at ``/auth`` by ``km.api.app``):
- ``POST /auth/login`` — by display, case-insensitive; sets the ``km_session``
  cookie (HttpOnly, SameSite=Lax; ``Secure`` omitted DELIBERATELY — this is a
  LAN-HTTP deployment per NFR-1, an https-only cookie would never be sent).
  Failures are audited with the attempted display (truncated to 120 chars) as
  actor; successes with actor=display.
- ``POST /auth/logout`` — deletes the session row, clears the cookie.
- ``GET /auth/me`` — the caller's ``UserCtx``.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Annotated

import bcrypt
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import text

from km.api.deps import (  # deps imports auth lazily — no cycle (T4-DA-2)
    audit,
    corpus_engine,
    require_user,
)
from km.common.config import cfg_value

_BCRYPT_MAX_BYTES = 72
SESSION_COOKIE = "km_session"


# ---------------------------------------------------------------------------
# Password primitives
# ---------------------------------------------------------------------------


def hash_password(pw: str, *, rounds: int) -> str:
    """bcrypt hash. Rejects passwords over 72 bytes (UTF-8) — bcrypt would
    silently truncate them, so two distinct long passwords would verify
    against each other's hash."""
    raw = pw.encode("utf-8")
    if len(raw) > _BCRYPT_MAX_BYTES:
        raise ValueError(f"password exceeds bcrypt's {_BCRYPT_MAX_BYTES}-byte limit")
    return bcrypt.hashpw(raw, bcrypt.gensalt(rounds=rounds)).decode("ascii")


# Static hash of an unguessable random value, verified against when the user is
# unknown so unknown-user and wrong-password 401s take the same bcrypt time
# (login user-enumeration timing; wave gate MINOR-2).
_DUMMY_HASH = "$2b$12$XZkP8aFqLmN0oQ2rS4tUvOeH6wJ8yB1cD3fG5hK7jL9mN1pR3sT5u"


def verify_password(pw: str, pw_hash: str) -> bool:
    """Constant-time bcrypt check; malformed/over-length inputs are False, never raise."""
    raw = pw.encode("utf-8")
    if len(raw) > _BCRYPT_MAX_BYTES:
        return False
    try:
        return bcrypt.checkpw(raw, pw_hash.encode("ascii"))
    except (ValueError, TypeError):
        return False  # not a bcrypt hash (or empty) — treat as no match


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UserCtx:
    user_id: str
    display: str
    role: str
    can_adjudicate: bool


def create_session(conn, *, user_id: str, ttl_hours: int) -> uuid.UUID:
    """INSERT a km.sessions row on the caller's transaction; returns session_id."""
    return conn.execute(
        text(
            "INSERT INTO km.sessions (user_id, expires_at)"
            " VALUES (:u, now() + make_interval(hours => :ttl))"
            " RETURNING session_id"
        ),
        {"u": user_id, "ttl": ttl_hours},
    ).scalar_one()


def get_session_user(conn, session_id: uuid.UUID) -> UserCtx | None:
    """Resolve a session to its user; None when missing/expired.

    Expired rows are deleted lazily here (plan pin) — no cron needed for
    session hygiene; the sessions_expires_idx index keeps the sweep cheap.
    """
    conn.execute(text("DELETE FROM km.sessions WHERE expires_at <= now()"))
    row = (
        conn.execute(
            text(
                "SELECT u.user_id, u.display, u.role, u.can_adjudicate"
                " FROM km.sessions s JOIN km.users u USING (user_id)"
                " WHERE s.session_id = :sid AND s.expires_at > now()"
            ),
            {"sid": session_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    return UserCtx(
        user_id=row["user_id"],
        display=row["display"] or row["user_id"],
        role=row["role"],
        can_adjudicate=row["can_adjudicate"],
    )


# ---------------------------------------------------------------------------
# /auth routes
# ---------------------------------------------------------------------------

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginBody(BaseModel):
    username: str
    password: str


def _auth_cfg() -> tuple[int, int]:
    """(session_ttl_hours, bcrypt_rounds) from km.toml [auth]."""
    from km.api.app import load_config  # app's (test-patchable) config source

    toml = load_config().toml
    return (
        int(cfg_value(toml, "auth.session_ttl_hours", default=720)),
        int(cfg_value(toml, "auth.bcrypt_rounds", default=12)),
    )


def _engine():
    """The CORPUS engine: users, sessions and the store registry are corpus-global tables (PUS-P4-H2), whatever
    the scope of the request that asks."""
    return corpus_engine()


def _purge_requested(conn, user_id: str) -> bool:
    """True when the user's personal store has a purge request (the user is being deleted)."""
    return (
        conn.execute(
            text(
                "SELECT 1 FROM km.stores WHERE owner_user_id = :u AND purge_requested_at IS NOT NULL"
            ),
            {"u": user_id},
        ).first()
        is not None
    )


log = logging.getLogger(__name__)

# OI-221 login-failure throttle (Fable review advisory 5). With km-api LAN-bound,
# /auth/login is the one unauthenticated POST: bcrypt alone (~250 ms/verify) still
# allows order-100/s parallel guessing across uvicorn's thread pool, and every
# failure writes an audit row (an unauthenticated write path). In-process per-IP
# sliding window: after _THROTTLE_MAX failures in _THROTTLE_WINDOW_S, respond 429
# WITHOUT touching the DB (no bcrypt burn, no audit write) until the window drains.
# In-process state is deliberate: single-unit deployment (one km-api), and a restart
# clearing the window is acceptable — this is a brake, not a bank vault.
# ⚠ If km-api is EVER proxied, every user shares the proxy-IP bucket and 5 failures
# lock the whole LAN out of login — direct TCP is the standing rule (session-17).
_THROTTLE_MAX = 5
_THROTTLE_WINDOW_S = 60.0
_login_failures: dict[str, list[float]] = {}
_throttle_warned: set[str] = set()
_throttle_lock = threading.Lock()


def _throttled(ip: str) -> bool:
    now = time.monotonic()
    with _throttle_lock:
        window = [t for t in _login_failures.get(ip, []) if now - t < _THROTTLE_WINDOW_S]
        _login_failures[ip] = window
        hit = len(window) >= _THROTTLE_MAX
        # Silent-degradation discoverability: a sustained guessing campaign goes
        # audit-dark after _THROTTLE_MAX rows — leave ONE log trace per IP.
        if hit and ip not in _throttle_warned:
            _throttle_warned.add(ip)
            log.warning("login throttle engaged for %s (first time this process)", ip)
        return hit


def _record_failure(ip: str) -> None:
    with _throttle_lock:
        _login_failures.setdefault(ip, []).append(time.monotonic())


@router.post("/login")
def login(body: LoginBody, request: Request, response: Response) -> dict:
    client_ip = request.client.host if request.client else "unknown"
    if _throttled(client_ip):
        raise HTTPException(
            status_code=429,
            detail="too many failed login attempts; wait a minute",
            headers={"Retry-After": "60"},
        )
    ttl_hours, _rounds = _auth_cfg()
    engine = _engine()
    body_out: dict[str, str] = {}
    with engine.begin() as conn:
        row = (
            conn.execute(
                text(
                    "SELECT user_id, display, pw_hash FROM km.users"
                    " WHERE lower(display) = lower(:d)"
                ),
                {"d": body.username},
            )
            .mappings()
            .one_or_none()
        )
        # Unknown user: burn the same bcrypt cost as a wrong password (MINOR-2).
        pw_ok = verify_password(body.password, row["pw_hash"] if row else _DUMMY_HASH)
        # PUS-T4.5 (CONTRACTS 3.5, D17): from the purge request on the user cannot log in. Refused exactly as a
        # wrong password is (same status, same body, same audit row): no oracle that a purge is running.
        purging = row is not None and _purge_requested(conn, row["user_id"])
        if row is None or not pw_ok or purging:
            audit(
                conn,
                actor=body.username[:120],
                action="auth.login",
                ref={"ok": False},
            )
            # The audit row must survive the 401 → raise AFTER the txn commits.
            failed = True
        else:
            failed = False
            session_id = create_session(conn, user_id=row["user_id"], ttl_hours=ttl_hours)
            audit(
                conn,
                actor=row["display"] or row["user_id"],
                action="auth.login",
                ref={"ok": True, "user_id": row["user_id"]},
            )
            # Built here, under the `row is not None` branch — the 401 must be raised
            # AFTER the txn commits, so the success payload cannot be built after it.
            body_out = {"user_id": row["user_id"], "display": row["display"] or row["user_id"]}
    if failed:
        _record_failure(client_ip)
        raise HTTPException(status_code=401, detail="invalid credentials")
    response.set_cookie(
        SESSION_COOKIE,
        str(session_id),
        max_age=ttl_hours * 3600,
        httponly=True,
        samesite="lax",
        # Secure omitted deliberately: LAN-HTTP deployment (NFR-1) — a
        # Secure cookie would never be sent over plain http on the LAN.
    )
    return body_out


@router.post("/logout")
def logout(
    request: Request, response: Response, user: Annotated[UserCtx, Depends(require_user)]
) -> dict:
    # require_user guarantees a valid cookie in production; the guard below
    # keeps logout harmless when tests override the dependency (no cookie).
    raw = request.cookies.get(SESSION_COOKIE)
    try:
        session_id = uuid.UUID(raw) if raw else None
    except ValueError:
        session_id = None
    if session_id is not None:
        engine = _engine()
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM km.sessions WHERE session_id = :sid"),
                {"sid": session_id},
            )
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True, "user_id": user.user_id}


@router.get("/me")
def me(user: Annotated[UserCtx, Depends(require_user)]) -> dict:
    return {
        "user_id": user.user_id,
        "display": user.display,
        "role": user.role,
        "can_adjudicate": user.can_adjudicate,
    }


__all__ = [
    "SESSION_COOKIE",
    "UserCtx",
    "create_session",
    "get_session_user",
    "hash_password",
    "router",
    "verify_password",
]
