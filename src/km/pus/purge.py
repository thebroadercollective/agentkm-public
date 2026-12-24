"""PUS-T6.1b: purge a whole personal store in four ordered, repeatable steps across the two databases
(docs/plans/session-142/pus/IMPLEMENTATION-PLAN.md section 11; CONTRACTS.md 3.5 and 4.2; DESIGN.md section 6.3;
owner rulings R-141b-10 "user delete = purge" and R-141b-17 "personal purges delete the tensions").

The signature is published in eval/reports/session-142/lanes/pus-del/DELETE-SIGNATURE.txt, part B.

There is no transaction across the two databases, so the order is fixed and every step can run again:

1. **km** (the user-delete route of lane pus-api, then its idempotent second step): :func:`request_store_purge`
   freezes the registry row and sets ``purge_requested_at`` with one id-only audit row; :func:`mirror_purge_request`
   mirrors the flags into ``stores_mirror`` and calls :func:`ensure_purge_enqueued`. From here the personal claim
   refuses every pipeline job of the store (CONTRACTS 4.3) and authentication refuses the user (3.5).
2. **km_personal** (the ``store_purge`` job, :func:`run_store_purge`, as the app role, one transaction per batch, each
   scoped with ``SET LOCAL km.store``): first the mirror is frozen again (idempotent; after a crash between step 1's
   two halves the restart sweep only enqueues the job, and the personal claim reads the mirror alone); then the
   store's other jobs; the pointer columns that would make a batch order impossible (:data:`POINTER_CLEARS`); then
   every store-scoped table in :data:`PURGE_ORDER`, batch by batch. The pass is REPEATED until a check under the
   per-store lock finds no row of the store left (a row committed into a table the pass had already left, by a
   writer that passed its frozen check before step 1, is deleted by the next pass); after :data:`MAX_PASSES` passes
   with rows still arriving the run stops unmarked (status ``rows_still_arriving``; the job is run again). In the
   same locked transaction as the clean check: ``indexes_ready`` cleared and ONE ``store_ddl`` ``{"op": "drop"}`` job
   enqueued for the DDL worker (lane pus-pipe), which drops the four per-store indexes as the owner role outside a
   transaction.
3. **files**: ``<root>/<store dir>`` removed.
4. **km** (the corpus engine, its own short transaction): ``purged_at`` set with one id-only audit row; then the
   mirror row is deleted (last: it is what the claim reads to keep the store frozen until here).

Crash states (DESIGN 6.3): after step 1 only, the restart sweep (lane pus-pipe's reconcile, from
:func:`stores_awaiting_purge`) enqueues the job; part-way through step 2 the job re-runs and the batches continue
(each batch is ``DELETE … WHERE ctid IN (… LIMIT n)``, so a re-run deletes what is left); after step 2 or 3 the re-run
finds nothing to delete and goes on; after the mark the re-run deletes the mirror row. A run after a finished purge
deletes nothing and changes nothing (status ``already_purged``): the drop job is not enqueued again while one exists
and no index is back, the audit row is written only by the run that sets the mark.

Kept on purpose: the store's own ``store_purge`` and ``store_ddl`` job rows (CONTRACTS 4.2; the worker owns their
state), and the registry row (the second user-delete call removes it with the user row, mismatch M15).

Not in the design's order but deleted: the store's traces, answers, saved answers, conversations, its own audit log
and degradation rows (step label ``9a``). DESIGN 7.1 gives them no purge position because a DOCUMENT delete keeps
them; a store purge is the user's deletion (R-141b-10), and the leftover check fails on any row of a purged store.
No log line, payload or audit row carries content: ids, counts and timestamps only.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from sqlalchemy import Connection, Engine, TextClause, text

from km.orchestrator.core import enqueue
from km.orchestrator.hold import HOLD_TABLE
from km.pus import classification as cls
from km.pus import store_id as sid
from km.pus.delete import lock_store

#: The store-scoped tables in delete order, grouped by the step numbers of DESIGN 7.1's "purge order" column
#: (``9a``: the store's conversation and audit records, see the module docstring; ``10``: the mirror row, deleted
#: after the km mark). Every RLS and no-RLS table of km.pus.classification appears exactly once (a unit test), and
#: the order respects every foreign key of the personal schema (an integration test reads them from the catalog).
PURGE_ORDER: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("1", ("jobs", HOLD_TABLE)),
    ("2", ("review_items", "claim_sightings", "extraction_passes")),
    ("3", ("semantic_verdicts", "tensions", "entity_merge_unfiled")),
    # Session 147 K3 lane L1a (overlay personal/0005): the new graph's three store-scoped tables. entity_mentions
    # references entities, chunks and documents (all later steps); admission_ledger and property_map reference nothing.
    (
        "4",
        (
            "relations",
            "claims",
            "clusters",
            "page_revisions",
            "entity_mentions",
            "admission_ledger",
            "property_map",
        ),
    ),
    ("5", ("entity_aliases", "pages")),
    ("6", ("entities", "attributes", "chunk_extractions")),
    ("7", ("chunk_kw_tv", "chunks")),
    ("8", ("doc_links", "doc_regions", "job_llm_usage", "doc_flags")),
    (
        "9",
        (
            "personal_folder_files",
            "personal_upload_session_files",
            "personal_upload_sessions",
            "personal_folders",
            "documents",
        ),
    ),
    (
        "9a",
        (
            "saved_answers",
            "answers",
            "conversation_sources",
            "retrieval_traces",
            "conversations",
            "audit_log",
            "degradations",
        ),
    ),
    ("10", ("stores_mirror",)),
)

#: Columns that point at a row of their own table, or across a cycle (a trace names its answer, the answer its
#: trace). A batched delete cannot order such rows, so the purge sets them NULL first (batched too).
POINTER_CLEARS: Final[tuple[tuple[str, str], ...]] = (
    ("retrieval_traces", "answer_id"),
    ("claims", "superseded_by"),
    ("entities", "parent_id"),
    ("entities", "merged_into"),
    ("attributes", "merged_into"),
    ("documents", "supersedes"),
    # session 147 K3 lane L1a (migration 0087, MG-8): the version link, a self-pointer like supersedes (never written
    # on a personal store, R-147-70's keep-beside is the shared store's; cleared all the same so the order holds)
    ("documents", "version_kept_of"),
)

#: Step 2's passes over the tables before the run gives up for now (status ``rows_still_arriving``).
MAX_PASSES: Final = 16

#: The job kinds of the store plane (CONTRACTS 4.2): neither is a pipeline stage.
PURGE_KIND: Final = "store_purge"
DDL_KIND: Final = "store_ddl"
KEPT_JOB_KINDS: Final[tuple[str, ...]] = (PURGE_KIND, DDL_KIND)

AUDIT_REQUESTED: Final = "pus.store.purge_requested"
AUDIT_PURGED: Final = "pus.store.purged"
PURGE_ACTOR: Final = "system:pus-purge"

_IDENT = re.compile(r"[a-z_]+")

_SET_SCOPE_SQL = text("SELECT set_config('km.store', :s, true)")
_NONCE_SQL = text("SELECT nextval('km.regen_rerun_seq')")

_REQUEST_SQL = text(
    "UPDATE km.stores SET enabled = false, frozen_at = COALESCE(frozen_at, now()), purge_requested_at = now()"
    " WHERE store_id = :s AND purge_requested_at IS NULL RETURNING owner_user_id"
)
_MIRROR_REQUEST_SQL = text(
    "UPDATE km.stores_mirror SET enabled = false, frozen_at = COALESCE(frozen_at, now()),"
    " purge_requested_at = COALESCE(purge_requested_at, now()) WHERE store_id = :s"
)
_OPEN_PURGE_SQL = text(
    "SELECT EXISTS (SELECT 1 FROM km.jobs WHERE store_id = :s AND stage = 'store_purge'"
    " AND status IN ('queued', 'running'))"
)
_SCOPE_SQL = text("SELECT current_setting('km.store', true)")
_AWAITING_SQL = text(
    "SELECT store_id FROM km.stores WHERE purge_requested_at IS NOT NULL AND purged_at IS NULL"
    " ORDER BY purge_requested_at, store_id LIMIT 1000"
)
_REGISTRY_SQL = text(
    "SELECT purge_requested_at IS NOT NULL, purged_at IS NOT NULL FROM km.stores WHERE store_id = :s"
)
_RUNNING_SQL = text(
    "SELECT count(*) FROM km.jobs WHERE store_id = :s AND status = 'running'"
    " AND stage NOT IN ('store_purge', 'store_ddl')"
)
#: Step 2's jobs: every job of the store except the purge's own rows and the drop jobs; a QUEUED index build goes
#: too (it must not rebuild the indexes after the purge). A running build finishes and the drop job, enqueued after
#: it, removes what it built (one DDL worker instance claims one job at a time).
_PURGED_JOBS_WHERE: Final = (
    "store_id = :s AND (stage NOT IN ('store_purge', 'store_ddl')"
    " OR (stage = 'store_ddl' AND status = 'queued' AND payload ->> 'op' = 'create'))"
)
_DELETE_JOBS_SQL = text(
    "DELETE FROM km.jobs WHERE ctid = ANY(ARRAY(SELECT ctid FROM km.jobs WHERE "
    + _PURGED_JOBS_WHERE
    + " LIMIT :n))"
)
_CLEAR_INDEXES_READY_SQL = text(
    "UPDATE km.stores_mirror SET indexes_ready = false WHERE store_id = :s AND indexes_ready"
)
_INDEXES_PRESENT_SQL = text(
    "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
    " WHERE n.nspname = 'km' AND c.relname = ANY(:names)"
)
_DROP_JOBS_SQL = text(
    "SELECT status FROM km.jobs WHERE store_id = :s AND stage = 'store_ddl' AND payload ->> 'op' = 'drop'"
)
_MARK_SQL = text(
    "UPDATE km.stores SET purged_at = now() WHERE store_id = :s AND purge_requested_at IS NOT NULL"
    " AND purged_at IS NULL RETURNING owner_user_id"
)
_DELETE_MIRROR_SQL = text("DELETE FROM km.stores_mirror WHERE store_id = :s")
_AUDIT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb))"
)


def _checked(store_id: str) -> str:
    if not sid.is_store_id(store_id):
        raise ValueError("not a personal store id")
    return store_id


def _table(name: str) -> str:
    """A table name from this module's constants, checked before it is spliced into a statement."""
    if not _IDENT.fullmatch(name) or name not in (cls.RLS_TABLES | cls.NO_RLS_TABLES):
        raise ValueError("not a store-scoped table")
    return name


# --- step 1 ----------------------------------------------------------------------------------------------------


def request_store_purge(corpus_conn: Connection, store_id: str, *, actor: str) -> bool:
    """Step 1 in km, in the caller's corpus transaction: freeze the registry row and record the purge request, with
    one id-only ``pus.store.purge_requested`` audit row. True when the request is new; False when it was already
    recorded or the store has no registry row. Idempotent."""
    row = corpus_conn.execute(_REQUEST_SQL, {"s": _checked(store_id)}).first()
    if row is None:
        return False
    ref = {"store_id": store_id, "user_id": str(row[0])}
    corpus_conn.execute(_AUDIT_SQL, {"a": actor, "ac": AUDIT_REQUESTED, "r": json.dumps(ref)})
    return True


def ensure_purge_enqueued(personal_conn: Connection, store_id: str) -> bool:
    """Enqueue ONE ``store_purge`` job (``{"rerun": <fresh km.regen_rerun_seq value>}``) unless one is queued or
    running, in the caller's personal transaction (under the per-store lock). True when a job was enqueued."""
    lock_store(personal_conn, _checked(store_id))
    if personal_conn.execute(_OPEN_PURGE_SQL, {"s": store_id}).scalar_one():
        return False
    return _insert_job(personal_conn, store_id, PURGE_KIND, {})


def mirror_purge_request(personal_conn: Connection, store_id: str) -> bool:
    """Step 1's idempotent second step in km_personal: the mirror's ``enabled`` / ``frozen_at`` /
    ``purge_requested_at``, then :func:`ensure_purge_enqueued`. True when a job was enqueued."""
    personal_conn.execute(_MIRROR_REQUEST_SQL, {"s": _checked(store_id)})
    return ensure_purge_enqueued(personal_conn, store_id)


def stores_awaiting_purge(corpus_conn: Connection) -> list[str]:
    """Registry rows with a purge request and no purge mark (at most 1000, oldest request first): the restart sweep
    calls :func:`ensure_purge_enqueued` for each."""
    return [str(s) for s in corpus_conn.execute(_AWAITING_SQL).scalars()]


def _insert_job(conn: Connection, store_id: str, kind: str, payload: Mapping[str, object]) -> bool:
    """Enqueue one store-plane job through the orchestrator's one enqueue (``km.orchestrator.core.enqueue``, the
    single INSERT into the jobs table), with a fresh ``rerun`` nonce.

    The job's ``store_id`` comes from the column default ``km.current_store()``, so the insert runs under the store's
    scope: a transaction already scoped to this store keeps its scope; an UNSCOPED one (the admin's user-delete
    transaction, which reads nothing of the store) is scoped for this one insert and put back to unscoped right after
    it. A transaction scoped to ANOTHER store is refused. When the insert raises, the scope is NOT put back: the
    transaction is to be rolled back, and a statement in an aborted transaction would hide the insert's own error."""
    previous = conn.execute(_SCOPE_SQL).scalar()
    if previous not in (None, "", store_id):
        raise ValueError("the transaction is scoped to another store")
    nonce = int(conn.execute(_NONCE_SQL).scalar_one())
    conn.execute(_SET_SCOPE_SQL, {"s": store_id})
    inserted = enqueue(conn, kind, doc_id=None, payload={**payload, "rerun": nonce})
    if previous != store_id:
        conn.execute(_SET_SCOPE_SQL, {"s": previous or ""})
    return inserted


# --- steps 2 to 4 ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PurgeOutcome:
    """What one run did. ``status``: ``purged`` (this run set the mark), ``already_purged`` (the mark was set
    before), ``not_requested`` / ``no_registry_row`` (nothing was touched), ``waiting_for_running_jobs`` (a pipeline
    job of the store is still running; nothing was deleted, the job is to be run again), ``rows_still_arriving``
    (:data:`MAX_PASSES` passes each found new rows; the store is not marked, the job is to be run again)."""

    store_id: str
    status: str
    deleted: Mapping[str, int] = field(default_factory=dict)
    ddl_drop_enqueued: bool = False
    dir_removed: bool = False
    marked: bool = False
    mirror_deleted: bool = False


def _batches(
    personal: Engine,
    store_id: str,
    stmt: TextClause,
    params: Mapping[str, object],
    label: str,
    on_step: Callable[[str], None],
) -> int:
    """Run ``stmt`` (one ``… LIMIT :n`` batch) in its own scoped transaction until it touches nothing."""
    total = 0
    while True:
        with personal.begin() as c:
            c.execute(_SET_SCOPE_SQL, {"s": store_id})
            n = c.execute(stmt, dict(params)).rowcount
        n = n if isinstance(n, int) and n > 0 else 0
        if n == 0:
            return total
        total += n
        on_step(label)


def _noop(_label: str) -> None:
    return None


def _any_left_sql() -> TextClause:
    """One statement: does the store still hold a row step 2 deletes (any table but the mirror; jobs by kind)?"""
    arms = [f"EXISTS (SELECT 1 FROM km.jobs WHERE {_PURGED_JOBS_WHERE})"]
    for _label, tables in PURGE_ORDER:
        for table in tables:
            if table not in ("jobs", "stores_mirror"):
                arms.append(f"EXISTS (SELECT 1 FROM km.{_table(table)} WHERE store_id = :s)")
    return text("SELECT " + " OR ".join(arms))


def _table_pass(
    personal: Engine,
    store_id: str,
    p: Mapping[str, object],
    deleted: dict[str, int],
    step: Callable[[str], None],
) -> None:
    """One whole pass of step 2: the store's other jobs, the pointer columns, then every table in order."""
    deleted["jobs"] = deleted.get("jobs", 0) + _batches(
        personal, store_id, _DELETE_JOBS_SQL, p, "batch:jobs", step
    )
    step("jobs")
    for table, column in POINTER_CLEARS:
        t, col = _table(table), column
        if not _IDENT.fullmatch(col):
            raise ValueError("not a column name")
        stmt = text(
            f"UPDATE km.{t} SET {col} = NULL WHERE ctid = ANY(ARRAY(SELECT ctid FROM km.{t}"
            f" WHERE store_id = :s AND {col} IS NOT NULL LIMIT :n))"
        )
        _batches(personal, store_id, stmt, p, f"clear:{t}.{col}", step)
    step("pointers")
    for _label, tables in PURGE_ORDER:
        for table in tables:
            if table in ("jobs", "stores_mirror"):
                continue
            t = _table(table)
            stmt = text(
                f"DELETE FROM km.{t} WHERE ctid = ANY(ARRAY(SELECT ctid FROM km.{t}"
                " WHERE store_id = :s LIMIT :n))"
            )
            deleted[t] = deleted.get(t, 0) + _batches(
                personal, store_id, stmt, p, f"batch:{t}", step
            )
    step("rows")


def run_store_purge(
    personal_engine: Engine,
    corpus_engine: Engine,
    store_id: str,
    *,
    root: Path,
    batch_size: int = 1000,
    on_step: Callable[[str], None] | None = None,
) -> PurgeOutcome:
    """The ``store_purge`` job's body: steps 2 to 4 (module docstring). ``personal_engine`` is the personal worker's
    (app role); ``corpus_engine`` writes only the purge mark and its audit row in km.

    ``on_step(label)`` is called after each committed unit of work (``jobs``, ``pointers``, ``batch:<table>`` after
    every batch, ``rows``, ``indexes``, ``files``, ``mark``, ``mirror``): the crash-state tests raise there."""
    store_id = _checked(store_id)
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    step = on_step or _noop
    with corpus_engine.connect() as c:
        reg = c.execute(_REGISTRY_SQL, {"s": store_id}).first()
    if reg is None:
        return PurgeOutcome(store_id, "no_registry_row")
    requested = bool(reg[0])
    if not requested:
        return PurgeOutcome(store_id, "not_requested")
    # step 2, first: the mirror frozen again (F6 of the r1 review: after a crash between step 1's two halves the
    # sweep only enqueues this job), BEFORE the running jobs are read, so no queued job of the store is claimed after
    with personal_engine.begin() as c:
        c.execute(_SET_SCOPE_SQL, {"s": store_id})
        c.execute(_MIRROR_REQUEST_SQL, {"s": store_id})
    with personal_engine.connect() as c:
        if c.execute(_RUNNING_SQL, {"s": store_id}).scalar_one():
            return PurgeOutcome(store_id, "waiting_for_running_jobs")

    deleted: dict[str, int] = {}
    p = {"s": store_id, "n": batch_size}
    any_left = _any_left_sql()

    # step 2: whole passes until a check under the per-store lock finds nothing left; in that same transaction the
    # index flag and the one drop job
    enqueued: bool | None = None
    for _ in range(MAX_PASSES):
        _table_pass(personal_engine, store_id, p, deleted, step)
        with personal_engine.begin() as c:
            c.execute(_SET_SCOPE_SQL, {"s": store_id})
            lock_store(c, store_id)
            if c.execute(any_left, {"s": store_id}).scalar_one():
                continue
            c.execute(_CLEAR_INDEXES_READY_SQL, {"s": store_id})
            present = int(
                c.execute(
                    _INDEXES_PRESENT_SQL, {"names": list(sid.store_index_names(store_id))}
                ).scalar_one()
            )
            drops = list(c.execute(_DROP_JOBS_SQL, {"s": store_id}).scalars())
            open_drop = any(s in ("queued", "running") for s in drops)
            need_drop = not drops or (present > 0 and not open_drop)
            enqueued = _insert_job(c, store_id, DDL_KIND, {"op": "drop"}) if need_drop else False
        break
    if enqueued is None:
        return PurgeOutcome(
            store_id, "rows_still_arriving", deleted={k: v for k, v in deleted.items() if v}
        )
    step("indexes")

    # step 3: the store's directory
    store_root = Path(root) / sid.store_dir(store_id)
    if store_root.is_symlink():
        raise ValueError("the store's directory is a symbolic link; refusing to follow it")
    removed = False
    if store_root.exists():
        shutil.rmtree(store_root)
        removed = True
    step("files")

    # step 4: the mark in km (its own short transaction), then the mirror row
    marked = False
    with corpus_engine.begin() as c:
        row = c.execute(_MARK_SQL, {"s": store_id}).first()
        if row is not None:
            ref = {
                "store_id": store_id,
                "user_id": str(row[0]),
                "rows_deleted": sum(deleted.values()),
            }
            c.execute(_AUDIT_SQL, {"a": PURGE_ACTOR, "ac": AUDIT_PURGED, "r": json.dumps(ref)})
            marked = True
    step("mark")
    with personal_engine.begin() as c:
        mirror = bool(c.execute(_DELETE_MIRROR_SQL, {"s": store_id}).rowcount)
    step("mirror")

    return PurgeOutcome(
        store_id=store_id,
        status="purged" if marked else "already_purged",
        deleted={k: v for k, v in deleted.items() if v},
        ddl_drop_enqueued=enqueued,
        dir_removed=removed,
        marked=marked,
        mirror_deleted=mirror,
    )


__all__ = [
    "AUDIT_PURGED",
    "AUDIT_REQUESTED",
    "DDL_KIND",
    "KEPT_JOB_KINDS",
    "MAX_PASSES",
    "POINTER_CLEARS",
    "PURGE_KIND",
    "PURGE_ORDER",
    "PurgeOutcome",
    "ensure_purge_enqueued",
    "mirror_purge_request",
    "request_store_purge",
    "run_store_purge",
    "stores_awaiting_purge",
]
