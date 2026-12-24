"""Users / adjudication-grant API (Wave 6a Task B1; FR-A2, M9; scope widened by the
M9 amendment, Wave 6b Task 1H, addendum D-IMPL-66).

Two-role model (invariant 3, FR-A2): ``user`` vs ``admin``; adjudication is grantable
to a ``user`` via ``users.can_adjudicate``. Per governing **M9** (as amended),
granting or revoking ``can_adjudicate`` is **admin-only and audited** —
``can_adjudicate`` scopes ``/tensions`` adjudication **and** ``page_diff``
adjudication (publish/keep + topic-touch, ``api/review.py`` / ``api/pages.py``) and
is NOT a third role value: the grant stays a single boolean, ``require_reviewer``
(``role='admin' OR can_adjudicate``) is the ONE predicate both surfaces share, and
the four claim-layer review queues (entity_provisional/entity_merge/
attribute_proposal/supersession) remain admin-only — the widening is scoped to
page_diff only (least privilege). No stage or scheduled job ever writes
``can_adjudicate``; only this audited route does.

Routes (`[admin]`):

* ``GET  /admin/users`` — ``[{user_id, display, role, can_adjudicate}]``.
* ``POST /admin/users/{user_id}/adjudicate`` ``{grant:bool, note}`` — set
  ``can_adjudicate``, audit ``user.adjudicate.grant|revoke`` in ONE transaction. The
  ``note`` is a required governance rationale, rejected with 422 if missing/blank
  (enforced server-side, not just in the UI).

Personal User Stores (session 142 lane pus-api; docs/plans/session-142/pus/CONTRACTS.md C-C sections 3.4 and 3.5):

* ``POST /admin/users/{user_id}/store`` ``{enabled, quota_mb, note}`` — enable (mint the id, registry row, mirror
  row, ONE index job), freeze, unfreeze, quota; audited ``pus.store.*`` with ids and numbers only.
* ``GET  /admin/users/{user_id}/store`` — the store's NUMBERS: the thirteen columns of ``km.store_stats``, the
  size of its derived tree, and failures as ``(stage, reason code, count)``. No field is free text.
* ``POST /admin/users/{user_id}/delete`` — freeze + purge request, finished by a second call once the purge job
  has marked the store purged. ``km users delete`` calls the same function (:func:`delete_user`).
* ``GET  /admin/users`` — each row gains ``store`` (null or four values from the registry and the mirror).

These routes are corpus routes (``require_admin``; the scope header is ignored) that reach ``km_personal`` as the
APP role with NO store scope: numbers come through the two functions that take the store as an argument, the
mirror and the job row name the store explicitly. No admin code path sets ``km.store`` to another user's store.
The registry (``km``) is written first; the mirror in ``km_personal`` is an idempotent second step (C-D 4.5).
"""

from __future__ import annotations

import os
import types
import typing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

from km.api.auth import UserCtx
from km.api.config import require_note
from km.api.deps import audit, corpus_engine, require_admin
from km.common import db
from km.orchestrator.core import enqueue_store_job
from km.pus import scope as pus_scope
from km.pus.store_id import STORE_ID_SQL_REGEX, mint_store_id

router = APIRouter(prefix="/admin", tags=["users"])

#: A generated store id, a stage code and a reason code: the only strings the admin's store view may carry
#: besides the user id of the request path. The two code grammars are those of ``km.store_failures``.
StoreId = Annotated[str, StringConstraints(pattern=STORE_ID_SQL_REGEX)]
StageCode = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z_]{0,31}$")]
ReasonCode = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")]

#: String fields the no-free-text rule admits without a pattern: the user id the admin named in the path.
ADMIN_ID_FIELDS: frozenset[str] = frozenset({"user_id"})
#: Attempts at minting a store id before the enable is refused (CONTRACTS 1.1: "at most three times").
MINT_ATTEMPTS = 3
_OPEN_JOB = "('queued', 'running', 'blocked')"


class UserStoreSummary(BaseModel):
    enabled: bool
    frozen: bool
    quota_mb: int
    bytes_used: int


class UserRow(BaseModel):
    user_id: str
    display: str | None
    role: str
    can_adjudicate: bool
    store: UserStoreSummary | None = None


class AdjudicateGrantBody(BaseModel):
    grant: bool
    note: str | None = None


class StoreBody(BaseModel):
    enabled: bool
    quota_mb: int | None = Field(default=None, gt=0)
    note: str | None = None


class StoreState(BaseModel):
    store_id: StoreId
    enabled: bool
    frozen: bool
    quota_mb: int
    created_at: datetime | None
    indexes_ready: bool
    purge_requested: bool


class StoreEnvelope(BaseModel):
    user_id: str
    store: StoreState


class StoreStats(BaseModel):
    doc_count: int
    chunk_count: int
    bytes_used: int
    docs_queued: int
    docs_waiting_for_ocr: int
    docs_searchable: int
    docs_figures_pending: int
    docs_fully_processed: int
    docs_failed: int
    jobs_open: int
    jobs_failed: int
    pages_pending: int
    last_activity_at: datetime | None
    derived_bytes: int


class StoreFailure(BaseModel):
    stage: StageCode
    reason_code: ReasonCode
    n: int


class StoreNumbers(BaseModel):
    user_id: str
    store_id: StoreId
    enabled: bool
    frozen: bool
    quota_mb: int
    purge_requested_at: datetime | None
    purged_at: datetime | None
    indexes_ready: bool
    stats: StoreStats
    failures: list[StoreFailure]


class DeleteBody(BaseModel):
    confirm_user_id: str
    confirm_doc_count: int
    confirm_bytes: int
    note: str | None = None


class DeleteResult(BaseModel):
    status: Literal["deleted", "purge_pending"]


def free_text_fields(model: type[BaseModel], *, allow: frozenset[str]) -> list[str]:
    """The fields of ``model`` (nested models included) that could carry free text: a plain ``str``, a mapping,
    or a type this rule does not know. A string is admitted when a pattern constrains it (a code, a generated
    id), when it is a ``Literal``, or when its name is in ``allow``. An empty list is the pass
    (tests/unit/api/test_pus_admin_models.py; CONTRACTS 3.4: "a test asserts that no field is free text")."""
    out: list[str] = []

    def patterned(meta: Any) -> bool:
        return any(getattr(m, "pattern", None) for m in meta)

    def walk(tp: Any, meta: tuple, path: str, name: str) -> None:
        origin = typing.get_origin(tp)
        if origin is Annotated:
            base, *extra = typing.get_args(tp)
            walk(base, (*meta, *extra), path, name)
        elif origin in (typing.Union, types.UnionType):
            for arg in typing.get_args(tp):
                walk(arg, meta, path, name)
        elif origin in (list, tuple, set, frozenset):
            for arg in typing.get_args(tp):
                if arg is not Ellipsis:
                    walk(arg, meta, path + "[]", name)
        elif origin is Literal or tp in (int, float, bool, datetime, type(None)):
            return
        elif tp is str:
            if not patterned(meta) and name not in allow:
                out.append(path)
        elif isinstance(tp, type) and issubclass(tp, BaseModel):
            for fname, f in tp.model_fields.items():
                walk(f.annotation, tuple(f.metadata), f"{path}.{tp.__name__}.{fname}", fname)
        else:
            out.append(path)

    for fname, f in model.model_fields.items():
        walk(f.annotation, tuple(f.metadata), f"{model.__name__}.{fname}", fname)
    return out


# --------------------------------------------------------------------------------------------------------
# the personal side, reached WITHOUT a store scope
# --------------------------------------------------------------------------------------------------------


def personal_admin_engine(role: db.Role = "api") -> Engine:
    """``km_personal`` as the APP role with no store scope: the admin store routes and ``km users delete``.

    Row-level security refuses every store-scoped table to such a connection (``km.current_store()`` raises), so
    it can do exactly three things: call the two numbers functions that take a store argument, write the mirror
    row (no RLS, the store named explicitly) and insert a job row with an explicit store."""
    with db.request_plane("personal"):
        return db.get_engine(role)


def _personal_admin_engine_if_configured() -> Engine | None:
    """The personal admin engine, or None when this process has no ``km_personal`` DSN (the rule of
    ``km users delete``, km.cli.users._engines): a user WITHOUT a store is deleted on the corpus alone, and
    :func:`delete_user` raises :class:`PersonalPlaneMissing` only when a store needs the personal side."""
    if not db.load_config().personal_database_url:
        return None
    return personal_admin_engine()


@dataclass(frozen=True)
class LiveValues:
    doc_count: int
    bytes_used: int


def confirm_echo(values: LiveValues) -> str:
    """What the admin must echo to delete a user: ``"<N documents, X MB>"`` (CONTRACTS 3.5)."""
    return f"{values.doc_count} documents, {values.bytes_used // (1024 * 1024)} MB"


def _stats_row(personal: Connection, store_id: str) -> dict[str, Any]:
    return dict(
        personal.execute(text("SELECT * FROM km.store_stats(:s)"), {"s": store_id}).mappings().one()
    )


def live_values(personal: Engine | None, store: pus_scope.StoreRow | None) -> LiveValues:
    """The two confirm values of a user delete: the store's document count and bytes; zeros without a store or
    once it is purged."""
    if store is None or store.purged_at is not None:
        return LiveValues(0, 0)
    if personal is None:
        raise PersonalPlaneMissing()
    with personal.connect() as conn:
        row = _stats_row(conn, store.store_id)
    return LiveValues(int(row["doc_count"]), int(row["bytes_used"]))


def _tree_bytes(root: Path) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            try:
                total += (Path(dirpath) / name).stat().st_size
            except OSError:
                continue
    return total


class UnknownUser(Exception):
    pass


class NoStore(Exception):
    pass


class PurgePending(Exception):
    pass


class QuotaRequired(Exception):
    pass


class MintExhausted(Exception):
    pass


class PersonalPlaneMissing(Exception):
    """A store exists but this process has no ``km_personal`` DSN."""


class StaleConfirm(Exception):
    def __init__(self, values: LiveValues) -> None:
        super().__init__("stale_confirm")
        self.values = values


class CannotDeleteSelf(Exception):
    pass


def _user_exists(conn: Connection, user_id: str) -> bool:
    return (
        conn.execute(text("SELECT 1 FROM km.users WHERE user_id = :u"), {"u": user_id}).first()
        is not None
    )


def _lock_store(conn: Connection, user_id: str) -> pus_scope.StoreRow | None:
    """The user's registry row, locked for this transaction (the user row is locked first, so two concurrent
    enables for one user serialise before either reads the registry)."""
    conn.execute(text("SELECT 1 FROM km.users WHERE user_id = :u FOR UPDATE"), {"u": user_id})
    return pus_scope.read_store(conn, user_id)


def _insert_store(conn: Connection, user_id: str, quota_mb: int) -> str:
    """Mint the id INSIDE the registry transaction; a primary-key collision is retried with a fresh id."""
    for _ in range(MINT_ATTEMPTS):
        store_id = mint_store_id()
        try:
            with conn.begin_nested():
                conn.execute(
                    text(
                        "INSERT INTO km.stores (store_id, owner_user_id, quota_mb)"
                        " VALUES (:s, :u, :q)"
                    ),
                    {"s": store_id, "u": user_id, "q": quota_mb},
                )
        except IntegrityError as e:
            if "stores_pkey" in str(e.orig):
                continue
            raise
        return store_id
    raise MintExhausted()


_MIRROR_UPSERT = text(
    "INSERT INTO km.stores_mirror (store_id, enabled, frozen_at, purge_requested_at)"
    " VALUES (:s, :e, :f, :p)"
    " ON CONFLICT (store_id) DO UPDATE SET enabled = EXCLUDED.enabled, frozen_at = EXCLUDED.frozen_at,"
    "   purge_requested_at = EXCLUDED.purge_requested_at"
    " RETURNING indexes_ready"
)


def sync_mirror(personal: Engine, row: pus_scope.StoreRow) -> bool:
    """The idempotent second step (C-D 4.5): copy the registry flags into the mirror row, the store named
    EXPLICITLY, and make sure the job the state needs exists — ONE ``store_ddl`` create job while a live store's
    indexes are not ready, ONE ``store_purge`` job once a purge is requested. Returns ``indexes_ready``.

    Payloads hold a kind and a ``rerun`` nonce, nothing else (C-D 4.2)."""
    with personal.begin() as conn:
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('pus-mirror:' || :s))"),
            {"s": row.store_id},
        )
        ready = bool(
            conn.execute(
                _MIRROR_UPSERT,
                {
                    "s": row.store_id,
                    "e": row.enabled and row.frozen_at is None,
                    "f": row.frozen_at,
                    "p": row.purge_requested_at,
                },
            ).scalar_one()
        )
        if row.purge_requested:
            if row.purged_at is None:
                _enqueue_once(conn, row.store_id, "store_purge", None, any_status=True)
        elif row.usable and not ready:
            _enqueue_once(conn, row.store_id, "store_ddl", "create", any_status=False)
    return ready


def _enqueue_once(
    conn: Connection, store_id: str, stage: str, op: str | None, *, any_status: bool
) -> None:
    status = "" if any_status else f" AND status IN {_OPEN_JOB}"
    opf = " AND payload->>'op' = :op" if op is not None else ""
    exists = conn.execute(
        text(f"SELECT 1 FROM km.jobs WHERE store_id = :s AND stage = :g{status}{opf} LIMIT 1"),  # noqa: S608
        {"s": store_id, "g": stage, "op": op},
    ).first()
    if exists is not None:
        return
    payload: dict[str, object] = {
        "rerun": int(conn.execute(text("SELECT nextval('km.regen_rerun_seq')")).scalar_one())
    }
    if op is not None:
        payload["op"] = op
    _insert_store_job(conn, stage, store_id, payload)


def _insert_store_job(conn: Connection, stage: str, store_id: str, payload: dict) -> None:
    """Insert one job of a store kind (``store_ddl`` / ``store_purge``) with the store named EXPLICITLY: this
    connection carries no store scope (no admin code path enters another user's store), so the scoped default
    of ``km.orchestrator.core.enqueue`` cannot fill the column (CONTRACTS C-D 4.1). The INSERT itself lives in
    the orchestrator, behind ``enqueue_store_job``, which accepts the two store kinds only."""
    enqueue_store_job(conn, stage, store_id=store_id, payload=payload)


def set_store(
    corpus: Engine,
    personal: Engine,
    *,
    user_id: str,
    enabled: bool,
    quota_mb: int | None,
    note: str,
    actor: str,
) -> StoreState:
    """The cases of CONTRACTS 3.4, registry first (one ``km`` transaction with its audit rows), mirror second."""
    with corpus.begin() as conn:
        if not _user_exists(conn, user_id):
            raise UnknownUser()
        row = _lock_store(conn, user_id)
        if row is not None and (row.purge_requested or row.purged_at is not None):
            raise PurgePending()

        def log(action: str, store_id: str, quota: int) -> None:
            audit(
                conn,
                actor=actor,
                action=action,
                ref={"store_id": store_id, "user_id": user_id, "quota_mb": quota, "note": note},
            )

        if row is None:
            if not enabled:
                raise NoStore()
            if quota_mb is None:
                raise QuotaRequired()
            store_id = _insert_store(conn, user_id, quota_mb)
            log("pus.store.enable", store_id, quota_mb)
        else:
            quota = row.quota_mb
            if quota_mb is not None and quota_mb != row.quota_mb:
                conn.execute(
                    text("UPDATE km.stores SET quota_mb = :q WHERE store_id = :s"),
                    {"q": quota_mb, "s": row.store_id},
                )
                quota = quota_mb
            if enabled and row.frozen:
                conn.execute(
                    text(
                        "UPDATE km.stores SET enabled = true, frozen_at = NULL WHERE store_id = :s"
                    ),
                    {"s": row.store_id},
                )
                log("pus.store.unfreeze", row.store_id, quota)
            elif not enabled and not row.frozen:
                conn.execute(
                    text(
                        "UPDATE km.stores SET enabled = false, frozen_at = now() WHERE store_id = :s"
                    ),
                    {"s": row.store_id},
                )
                log("pus.store.freeze", row.store_id, quota)
            if quota != row.quota_mb:
                log("pus.store.quota", row.store_id, quota)
        after = pus_scope.read_store(conn, user_id)
    assert after is not None
    ready = sync_mirror(personal, after)
    return StoreState(
        store_id=after.store_id,
        enabled=after.enabled and after.frozen_at is None,
        frozen=after.frozen,
        quota_mb=after.quota_mb,
        created_at=after.created_at,
        indexes_ready=ready,
        purge_requested=after.purge_requested,
    )


def delete_user(
    corpus: Engine,
    personal: Engine | None,
    *,
    user_id: str,
    confirm_user_id: str,
    confirm_doc_count: int,
    confirm_bytes: int,
    note: str,
    actor: str,
    actor_user_id: str | None,
) -> Literal["deleted", "purge_pending"]:
    """The state table of CONTRACTS 3.5. The route and ``km users delete`` both call THIS function.

    ``actor`` is the audit actor (the admin's user id, or ``cli:<os user>``); ``actor_user_id`` is the admin's
    own user id when the caller is a user (the self-delete refusal), None for the command."""
    with corpus.connect() as conn:
        if not _user_exists(conn, user_id):
            raise UnknownUser()
        store = pus_scope.read_store(conn, user_id)
    if store is not None and store.purge_requested and store.purged_at is None:
        # the purge is running: nothing changes. The second step is re-run because it is idempotent and a call
        # that died between the registry write and the mirror write must not leave the purge without its job.
        if personal is None:
            raise PersonalPlaneMissing()
        sync_mirror(personal, store)
        return "purge_pending"
    values = live_values(personal, store)
    if (confirm_user_id, confirm_doc_count, confirm_bytes) != (
        user_id,
        values.doc_count,
        values.bytes_used,
    ):
        raise StaleConfirm(values)
    if actor_user_id is not None and actor_user_id == user_id:
        raise CannotDeleteSelf()

    if store is None or store.purged_at is not None:
        with corpus.begin() as conn:
            ref: dict[str, Any] = {"user_id": user_id, "note": note}
            if store is not None:
                ref["store_id"] = store.store_id
                conn.execute(
                    text("DELETE FROM km.stores WHERE store_id = :s AND purged_at IS NOT NULL"),
                    {"s": store.store_id},
                )
            conn.execute(text("DELETE FROM km.sessions WHERE user_id = :u"), {"u": user_id})
            conn.execute(text("DELETE FROM km.users WHERE user_id = :u"), {"u": user_id})
            audit(conn, actor=actor, action="user.delete", ref=ref)
        return "deleted"

    if personal is None:
        raise PersonalPlaneMissing()
    with corpus.begin() as conn:
        requested = conn.execute(
            text(
                "UPDATE km.stores SET enabled = false, frozen_at = COALESCE(frozen_at, now()),"
                "       purge_requested_at = now()"
                " WHERE store_id = :s AND purge_requested_at IS NULL RETURNING store_id"
            ),
            {"s": store.store_id},
        ).first()
        conn.execute(text("DELETE FROM km.sessions WHERE user_id = :u"), {"u": user_id})
        if requested is not None:
            audit(
                conn,
                actor=actor,
                action="pus.store.purge_requested",
                ref={"store_id": store.store_id, "user_id": user_id, "note": note},
            )
        after = pus_scope.read_store(conn, user_id)
    assert after is not None
    sync_mirror(personal, after)
    return "purge_pending"


# --------------------------------------------------------------------------------------------------------
# routes
# --------------------------------------------------------------------------------------------------------


def _store_summaries(rows: list[pus_scope.StoreRow]) -> dict[str, UserStoreSummary]:
    """user id -> the four values of the user list, the usage read from the MIRROR (ids and numbers; no RLS)."""
    live = [r for r in rows if r.purged_at is None]
    used: dict[str, int] = {}
    if live:
        with personal_admin_engine().connect() as conn:
            used = {
                r[0]: int(r[1])
                for r in conn.execute(
                    text(
                        "SELECT store_id, bytes_used FROM km.stores_mirror WHERE store_id = ANY(:ids)"
                    ),
                    {"ids": [r.store_id for r in live]},
                )
            }
    return {
        r.owner_user_id: UserStoreSummary(
            enabled=r.enabled and r.frozen_at is None,
            frozen=r.frozen,
            quota_mb=r.quota_mb,
            bytes_used=used.get(r.store_id, 0),
        )
        for r in live
    }


@router.get("/users")
def list_users(user: Annotated[UserCtx, Depends(require_admin)]) -> list[UserRow]:
    with corpus_engine().connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT user_id, display, role, can_adjudicate  FROM km.users ORDER BY user_id"
                )
            )
            .mappings()
            .all()
        )
        stores = [
            pus_scope.StoreRow(
                store_id=s["store_id"],
                owner_user_id=s["owner_user_id"],
                enabled=bool(s["enabled"]),
                quota_mb=int(s["quota_mb"]),
                created_at=s["created_at"],
                frozen_at=s["frozen_at"],
                purge_requested_at=s["purge_requested_at"],
                purged_at=s["purged_at"],
            )
            for s in conn.execute(
                text(
                    "SELECT store_id, owner_user_id, enabled, quota_mb, created_at, frozen_at,"
                    "       purge_requested_at, purged_at FROM km.stores"
                )
            ).mappings()
        ]
    summaries = _store_summaries(stores)
    return [
        UserRow(
            user_id=r["user_id"],
            display=r["display"],
            role=r["role"],
            can_adjudicate=r["can_adjudicate"],
            store=summaries.get(r["user_id"]),
        )
        for r in rows
    ]


@router.post("/users/{user_id}/adjudicate")
def set_adjudicate(
    user_id: str,
    body: AdjudicateGrantBody,
    user: Annotated[UserCtx, Depends(require_admin)],
) -> UserRow:
    """Grant/revoke ``can_adjudicate`` (M9, admin-only) + audit in ONE transaction."""
    with corpus_engine().begin() as conn:  # effect + audit: ONE txn
        updated = (
            conn.execute(
                text(
                    "UPDATE km.users SET can_adjudicate = :g WHERE user_id = :u"
                    " RETURNING user_id, display, role, can_adjudicate"
                ),
                {"g": body.grant, "u": user_id},
            )
            .mappings()
            .one_or_none()
        )
        if updated is None:
            raise HTTPException(404, detail=f"unknown user {user_id!r}")
        note = require_note(body.note)  # governance: every grant/revoke records a rationale (M9)
        audit(
            conn,
            actor=user.user_id,
            action="user.adjudicate.grant" if body.grant else "user.adjudicate.revoke",
            ref={"user_id": user_id, "grant": body.grant, "note": note},
        )
    return UserRow(
        user_id=updated["user_id"],
        display=updated["display"],
        role=updated["role"],
        can_adjudicate=updated["can_adjudicate"],
    )


@router.post("/users/{user_id}/store")
def set_user_store(
    user_id: str, body: StoreBody, user: Annotated[UserCtx, Depends(require_admin)]
) -> StoreEnvelope:
    """Enable, freeze, unfreeze or re-quota a user's personal store (CONTRACTS 3.4)."""
    note = require_note(body.note)
    try:
        state = set_store(
            corpus_engine(),
            personal_admin_engine(),
            user_id=user_id,
            enabled=body.enabled,
            quota_mb=body.quota_mb,
            note=note,
            actor=user.user_id,
        )
    except UnknownUser:
        raise HTTPException(404, detail="unknown user") from None
    except NoStore:
        raise HTTPException(404, detail="no personal store") from None
    except QuotaRequired:
        raise HTTPException(422, detail="quota_mb is required to enable a store") from None
    except PurgePending:
        raise HTTPException(409, detail="purge_pending") from None
    except MintExhausted:
        raise HTTPException(503, detail="store id could not be minted; retry") from None
    return StoreEnvelope(user_id=user_id, store=state)


@router.get("/users/{user_id}/store")
def get_user_store(user_id: str, user: Annotated[UserCtx, Depends(require_admin)]) -> StoreNumbers:
    """A store's numbers (CONTRACTS 3.4): numbers, booleans, timestamps and two code columns only."""
    from km.api import app as app_module

    with corpus_engine().connect() as conn:
        row = pus_scope.read_store(conn, user_id)
    if row is None:
        raise HTTPException(404, detail="no personal store")
    with personal_admin_engine().connect() as conn:
        stats = _stats_row(conn, row.store_id)
        failures = conn.execute(
            text("SELECT stage, reason_code, n FROM km.store_failures(:s)"), {"s": row.store_id}
        ).all()
        ready = conn.execute(
            text("SELECT indexes_ready FROM km.stores_mirror WHERE store_id = :s"),
            {"s": row.store_id},
        ).scalar_one_or_none()
    derived = pus_scope.store_tree(app_module.load_config().toml, row.store_id) / "derived"
    return StoreNumbers(
        user_id=user_id,
        store_id=row.store_id,
        enabled=row.enabled and row.frozen_at is None,
        frozen=row.frozen,
        quota_mb=row.quota_mb,
        purge_requested_at=row.purge_requested_at,
        purged_at=row.purged_at,
        indexes_ready=bool(ready),
        stats=StoreStats(**stats, derived_bytes=_tree_bytes(derived)),
        failures=[StoreFailure(stage=f[0], reason_code=f[1], n=int(f[2])) for f in failures],
    )


@router.post("/users/{user_id}/delete", response_model=DeleteResult)
def delete_user_route(
    user_id: str, body: DeleteBody, user: Annotated[UserCtx, Depends(require_admin)]
) -> JSONResponse:
    """Delete a user (CONTRACTS 3.5). A POST, not a DELETE: the confirm values travel in a body."""
    note = require_note(body.note)
    try:
        status = delete_user(
            corpus_engine(),
            _personal_admin_engine_if_configured(),
            user_id=user_id,
            confirm_user_id=body.confirm_user_id,
            confirm_doc_count=body.confirm_doc_count,
            confirm_bytes=body.confirm_bytes,
            note=note,
            actor=user.user_id,
            actor_user_id=user.user_id,
        )
    except UnknownUser:
        raise HTTPException(404, detail="unknown user") from None
    except StaleConfirm as e:
        return JSONResponse(
            status_code=409,
            content={
                "detail": "stale_confirm",
                "doc_count": e.values.doc_count,
                "bytes_used": e.values.bytes_used,
            },
        )
    except CannotDeleteSelf:
        raise HTTPException(409, detail="cannot_delete_self") from None
    except PersonalPlaneMissing:
        # the user has a store, and this process has no km_personal DSN: nothing was changed
        raise HTTPException(503, detail="personal_plane_unavailable") from None
    return JSONResponse(
        status_code=200 if status == "deleted" else 202,
        content=DeleteResult(status=status).model_dump(),
    )
