"""FastAPI auth dependencies + audit helper (Wave 3b Task 4).

``require_user`` / ``require_admin`` read the ``km_session`` cookie and resolve
it via ``km.api.auth.get_session_user`` → 401 when missing/expired, 403 when a
route needs ``role='admin'``. Tension-adjudication routes (Wave 5) use
``role='admin' OR can_adjudicate`` per addendum M9 — that check lives with
those routes, not here.

``audit`` writes km.audit_log WITHIN THE CALLER'S TRANSACTION — an audited
action and its audit row commit or roll back together.

This module is the ONE override point for auth in tests:
``app.dependency_overrides[km.api.deps.require_user]`` bypasses EVERY
user-guarded route (including /auth/me and /auth/logout — T4-DA-2). To keep
that true, routes must depend on ``km.api.deps.require_user`` directly, never
on a local wrapper. The auth-module imports here are lazy (call-time) so
``km.api.auth`` can import this module at module level without a cycle.
"""

from __future__ import annotations

import dataclasses
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import Depends, HTTPException, Request
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from km.common.db import current_plane, request_plane
from km.pus import scope as pus_scope

if TYPE_CHECKING:  # import at type-check time only — runtime import is lazy
    from km.api.auth import UserCtx


def corpus_engine():
    """The API's long-lived CORPUS (``km``) engine, whatever the request scope.

    The readers of the corpus-global tables (users, sessions, config, strata gates, the store registry) call
    this, never :func:`request_engine`: under a personal request those tables are empty in ``km_personal``
    (PUS-P4-H2; DESIGN 1.7 read-side allowlist).

    Lazy import: km.api.app imports the auth router, which imports this
    module — resolving app attributes at call time (not import time) breaks
    the cycle AND picks up test monkeypatches of km.api.app.load_config.
    """
    from km.api import app as app_module

    # Built (once per DSN) on the CORPUS plane even when the first caller is inside a personal request:
    # make_engine() refuses on the personal plane, and this IS the sanctioned corpus read of DESIGN 1.7.
    with request_plane("corpus"):
        return app_module._engine_for(app_module.load_config())


def request_engine():
    """The engine of the CURRENT request (public seam for route modules; T8-DA-4).

    Corpus scope (and every route that takes no scope): the corpus engine, as before. Scope ``mine`` (bound by
    :func:`require_scope` / :func:`require_store`): the API's ``km_personal`` engine, whose every transaction is
    scoped to the caller's own store (``km.pus.scope``). A route's SQL is the same on both.
    """
    if current_plane() == "personal":
        return pus_scope.personal_engine()
    return corpus_engine()


_engine = (
    corpus_engine  # backward-compat alias (pre-T8-DA-4 name): the session read is a corpus read
)


def require_user(request: Request) -> UserCtx:
    """FastAPI dependency: the authenticated user, or 401."""
    from km.api.auth import SESSION_COOKIE, get_session_user  # lazy: no auth<->deps cycle

    raw = request.cookies.get(SESSION_COOKIE)
    if raw:
        try:
            session_id = uuid.UUID(raw)
        except ValueError:
            session_id = None
        if session_id is not None:
            with corpus_engine().begin() as conn:  # begin(): the lazy expiry sweep must commit
                user = get_session_user(conn, session_id)
            if user is not None:
                return user
    raise HTTPException(status_code=401, detail="authentication required")


@dataclass(frozen=True)
class Scope:
    """What a scoped route runs under: the session user, the scope name and, in scope ``mine``, the caller's
    own registry row. The store is never taken from the request (CONTRACTS C-C, section 3.1)."""

    user: UserCtx
    name: pus_scope.ScopeName
    store: pus_scope.StoreRow | None

    @property
    def personal(self) -> bool:
        return self.store is not None

    @property
    def store_id(self) -> str | None:
        return self.store.store_id if self.store is not None else None


def _lookup_store(user_id: str) -> pus_scope.StoreRow | None:
    """ONE read of the registry on the corpus engine."""
    with corpus_engine().connect() as conn:
        return pus_scope.read_store(conn, user_id)


async def _own_store(user: UserCtx) -> pus_scope.StoreRow:
    """The caller's usable store, or the fixed 403 of CONTRACTS 3.1."""
    row = await run_in_threadpool(_lookup_store, user.user_id)
    try:
        return pus_scope.usable_store(row)
    except pus_scope.ScopeRefused as e:
        raise HTTPException(status_code=403, detail=e.detail) from None


async def require_scope(
    request: Request, user: Annotated[Any, Depends(require_user)]
) -> AsyncIterator[Scope]:
    """FastAPI dependency: the ONE scope mechanism of every scoped route (PUS-T4.1).

    Reads ``X-KM-Scope`` (absent = ``corpus``; any value but ``corpus`` / ``mine`` is 422). In scope ``mine`` it
    derives the store from the SESSION user by one registry read on the corpus engine, refuses with the fixed
    403 bodies, and binds the request plane and store for the rest of the request.

    Deliberately ``async``: a ContextVar set inside a sync dependency lives in a thread-pool context copy and
    never reaches the endpoint. Set here, in the request task, it is inherited by the endpoint and by every
    sync sub-dependency; it is reset when the request ends.
    """
    try:
        name = pus_scope.parse_scope_header(request.headers.get(pus_scope.SCOPE_HEADER))
    except ValueError:
        raise HTTPException(status_code=422, detail="unknown scope") from None
    if name == "corpus":
        yield Scope(user=user, name="corpus", store=None)
        return
    store = await _own_store(user)
    with pus_scope.store_scope(store.store_id):
        yield Scope(user=user, name="mine", store=store)


async def require_store(
    request: Request, user: Annotated[Any, Depends(require_user)]
) -> AsyncIterator[Scope]:
    """FastAPI dependency of the always-personal family ``/me/store/*``: the header is IGNORED; the caller's own
    store, or the fixed 403 when there is none or it is switched off."""
    store = await _own_store(user)
    with pus_scope.store_scope(store.store_id):
        yield Scope(user=user, name="mine", store=store)


async def require_store_view(
    request: Request, user: Annotated[Any, Depends(require_user)]
) -> AsyncIterator[Scope]:
    """FastAPI dependency of ``GET /me/store`` alone: a user WITHOUT a store is answered (200, ``enabled`` false:
    the screen decides with one call whether to show the scope selector), and so is the owner of a FROZEN store
    (he sees his list; ``frozen`` true). A store whose purge is requested is the fixed 403."""
    row = await run_in_threadpool(_lookup_store, user.user_id)
    if row is None:
        yield Scope(user=user, name="corpus", store=None)
        return
    if row.purge_requested or row.purged_at is not None:
        raise HTTPException(status_code=403, detail=pus_scope.DETAIL_SWITCHED_OFF)
    with pus_scope.store_scope(row.store_id):
        yield Scope(user=user, name="mine", store=row)


def plane_user(scope: Scope) -> UserCtx:
    """The user a scoped route acts as. On the corpus: the session user. In scope ``mine``: the same user with
    the CORPUS roles removed (``role='user'``, no ``can_adjudicate``) — the admin role grants nothing in a
    personal store (R-141b-3; CONTRACTS 3.7), so every role test a route or an access rule makes downstream
    (traces, conversations, "another user's") reads own-user-only there. Row-level security already confines the
    request to the caller's own store; this is the same rule in code, so that it does not rest on one layer."""
    if not scope.personal:
        return scope.user
    return dataclasses.replace(scope.user, role="user", can_adjudicate=False)


def require_scope_user(scope: Annotated[Scope, Depends(require_scope)]) -> UserCtx:
    """A scoped route that needs only the user: the scope is bound, the user returned."""
    return plane_user(scope)


def require_scope_reviewer(scope: Annotated[Scope, Depends(require_scope)]) -> UserCtx:
    """Scope-aware reviewer rule. Corpus: ``role='admin' OR can_adjudicate`` (as :func:`require_reviewer`). Scope
    ``mine``: the store's OWNER decides, whatever ``can_adjudicate`` says — that flag governs the corpus
    (R-141b-3; IMPLEMENTATION-PLAN section 9, "Who may decide"). In scope ``mine`` the caller IS the owner."""
    user = scope.user
    if not scope.personal and user.role != "admin" and not user.can_adjudicate:
        raise HTTPException(
            status_code=403, detail="reviewer role required (admin or can_adjudicate)"
        )
    return plane_user(scope)


def require_scope_admin(scope: Annotated[Scope, Depends(require_scope)]) -> UserCtx:
    """Scope-aware admin rule. Corpus: admin only (as :func:`require_admin`). Scope ``mine``: the owner."""
    user = scope.user
    if not scope.personal and user.role != "admin":
        raise HTTPException(status_code=403, detail="admin role required")
    return plane_user(scope)


def require_admin(request: Request) -> UserCtx:
    """FastAPI dependency: the authenticated admin, or 401/403."""
    user = require_user(request)
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="admin role required")
    return user


def require_reviewer(request: Request) -> UserCtx:
    """FastAPI dependency: an adjudicating reviewer (``role='admin' OR
    can_adjudicate``), or 401/403.

    M4/M9 seam (promised in this module's header; scope widened by the **M9
    amendment**, Wave 6b Task 1H, addendum D-IMPL-66): ``can_adjudicate`` grants
    TENSION adjudication **and** ``page_diff`` adjudication (publish/keep +
    topic-touch) — the four claim-layer review queues (entity_provisional/
    entity_merge/attribute_proposal/supersession) and their merges/supersessions/
    registry decisions stay admin-only (``require_admin``). Wave 4 uses this on
    the READ-ONLY tension routes; its write-side use arrives with Wave 5's
    adjudication routes and Wave 6b's page_diff delegation.
    """
    user = require_user(request)
    if user.role != "admin" and not user.can_adjudicate:
        raise HTTPException(
            status_code=403, detail="reviewer role required (admin or can_adjudicate)"
        )
    return user


def audit(conn, *, actor: str, action: str, ref: dict) -> None:
    """INSERT km.audit_log on the caller's connection/transaction (pinned)."""
    conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref)"
            " VALUES (:actor, :action, CAST(:ref AS jsonb))"
        ),
        {"actor": actor, "action": action, "ref": json.dumps(ref)},
    )
