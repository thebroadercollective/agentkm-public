"""The per-store index worker (PUS-PU-1; CONTRACTS.md section 4.2 ``store_ddl`` and section 4.6; DESIGN 1.5.1).

``km-workers@personal-ddl`` connects as the personal database's OWNER role (``KM_PERSONAL_MAINT_DATABASE_URL``,
pool 1/0) and claims ``store_ddl`` jobs only, through the personal claim. A ``store_ddl`` payload is
``{"op": "create" | "drop", "rerun": n}``:

* ``create`` -- for each of the store's four partial indexes (``km.pus.store_id.per_store_index_ddl``): drop it
  first if it exists and is INVALID (a failed concurrent build leaves one, and ``IF NOT EXISTS`` would skip it), then
  ``CREATE INDEX CONCURRENTLY IF NOT EXISTS``; when all four exist and are valid, set ``stores_mirror.indexes_ready``;
* ``drop`` -- ``DROP INDEX CONCURRENTLY IF EXISTS`` for the four names.

``CREATE INDEX CONCURRENTLY`` cannot run in a transaction, so this is the one job whose work and state transition
are NOT one transaction: every step is idempotent, and a crash re-runs the job to the same end state. The statements,
the names and the store literal come only from ``km.pus.store_id``.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import Connection, Engine, text

from km.common.config import Config, system_phase
from km.common.db import process_plane
from km.common.logsafe import detach
from km.orchestrator import core
from km.orchestrator.core import Job
from km.pus import store_id as sid
from km.pus.settings import make_maint_engine

log = logging.getLogger(__name__)

OPS = ("create", "drop")

_INDEX_STATE_SQL = text(
    "SELECT c.relname, i.indisvalid FROM pg_class c JOIN pg_index i ON i.indexrelid = c.oid"
    " WHERE c.relnamespace = 'km'::regnamespace AND c.relname = ANY(:names)"
)
_READY_SQL = text("UPDATE km.stores_mirror SET indexes_ready = true WHERE store_id = :s")


class StoreDdlError(ValueError):
    """A ``store_ddl`` job that cannot be run: an unknown op, or a store that is not a store id."""


@dataclass(frozen=True)
class DdlOutcome:
    op: str
    #: names (in kind order) of the indexes that were dropped because they were invalid
    rebuilt_invalid: tuple[str, ...]
    #: True when, after the op, all four indexes exist and are valid (create) / none exists (drop)
    complete: bool
    #: create only: the mirror row was marked ``indexes_ready`` (False when the store has no mirror row)
    marked_ready: bool


def index_state(maint: Engine, store: str) -> dict[str, bool]:
    """``{index name: valid}`` for the store's per-store indexes that exist."""
    names = list(sid.store_index_names(store))
    with maint.connect() as c:
        rows = c.execute(_INDEX_STATE_SQL, {"names": names}).all()
        c.rollback()
    return {r[0]: bool(r[1]) for r in rows}


#: the lease heartbeat of a DDL job, called between builds WITH THE CONNECTION THE BUILDS HOLD (:func:`held_heartbeat`)
Beat = Callable[[Connection], None]


def _no_beat(_conn: Connection) -> None:
    return None


def held_heartbeat(job_id: int, worker_id: str, min_interval_s: float) -> Beat:
    """The DDL job's lease heartbeat, run ON the connection the builds hold (AUTOCOMMIT, so the UPDATE commits by
    itself), throttled like ``core.make_heartbeat`` and with its statement. The DDL worker's engine is pool 1/0
    (``km.pus.settings.make_maint_engine``, DESIGN section 1.6): a heartbeat on its own connection waits for the one
    the builds hold and fails with the pool's TimeoutError after 30 s, so every create failed and nothing became ready
    (item pus2-t3, wave 8: found by running the worker unit's own command on the lane pair)."""
    last = -math.inf

    def beat(conn: Connection) -> None:
        nonlocal last
        now = time.monotonic()
        if now - last < min_interval_s:
            return
        conn.execute(core.HEARTBEAT_SQL, {"id": job_id, "worker": worker_id})
        last = now

    return beat


def create_store_indexes(maint: Engine, store: str, *, beat: Beat = _no_beat) -> DdlOutcome:
    """The ``create`` op (idempotent). ``beat`` is called between builds with the held connection (the job's lease
    heartbeat, :func:`held_heartbeat`)."""
    ddl = sid.per_store_index_ddl(store, concurrently=True)
    drops = sid.per_store_drop_ddl(store, concurrently=True)
    rebuilt: list[str] = []
    with maint.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        for (name, create), drop in zip(ddl, drops, strict=True):
            valid = c.execute(_INDEX_STATE_SQL, {"names": [name]}).all()
            if valid and not bool(valid[0][1]):
                c.exec_driver_sql(drop)
                rebuilt.append(name)
            c.exec_driver_sql(create)
            beat(c)
    state = index_state(maint, store)
    complete = len(state) == len(ddl) and all(state.values())
    marked = False
    if complete:
        with maint.begin() as c:
            marked = c.execute(_READY_SQL, {"s": store}).rowcount == 1
    return DdlOutcome("create", tuple(rebuilt), complete, marked)


def drop_store_indexes(maint: Engine, store: str, *, beat: Beat = _no_beat) -> DdlOutcome:
    """The ``drop`` op (idempotent)."""
    with maint.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        for drop in sid.per_store_drop_ddl(store, concurrently=True):
            c.exec_driver_sql(drop)
            beat(c)
    return DdlOutcome("drop", (), not index_state(maint, store), False)


def run_store_ddl(maint: Engine, job: Job, *, beat: Beat = _no_beat) -> DdlOutcome:
    store = job.store_id
    if not sid.is_store_id(store):
        raise StoreDdlError("store_ddl job without a store id")
    assert store is not None
    op = (job.payload or {}).get("op")
    if op == "create":
        return create_store_indexes(maint, store, beat=beat)
    if op == "drop":
        return drop_store_indexes(maint, store, beat=beat)
    raise StoreDdlError("store_ddl op must be one of " + ", ".join(OPS))


_DONE_SQL = text(
    "UPDATE km.jobs SET status = 'done', reason_code = :rc, finished_at = now()"
    " WHERE job_id = :id AND status = 'running' AND claimed_by = :worker"
)


def run_ddl_job(maint: Engine, job: Job, *, worker_id: str, orch: dict) -> DdlOutcome | None:
    """Run one claimed ``store_ddl`` job: the work outside a transaction, then the fenced done UPDATE in its own.
    A failure takes the ordinary fenced failure path (retry, then failed); an incomplete op is a failure too
    (``StoreDdlIncomplete``), so the job re-runs. A create whose four indexes are valid but that could not set
    ``indexes_ready`` (the store has no mirror row yet) is incomplete as well (fold r1, F7): it is never ``done``
    with the store left not ready, since nothing else would enqueue a second create."""
    beat = held_heartbeat(job.job_id, worker_id, orch["heartbeat_interval_s"])
    try:
        outcome = run_store_ddl(maint, job, beat=beat)
        if not outcome.complete:
            raise StoreDdlIncomplete(outcome.op)
        if outcome.op == "create" and not outcome.marked_ready:
            raise StoreDdlIncomplete("create: the store was not marked ready")
    except Exception as exc:
        log.error("store_ddl job %d failed (%s)", job.job_id, type(exc).__name__)
        try:
            core._fail_or_retry(maint, job, worker_id, orch, exc)
        except BaseException as transition_exc:
            # OI-1196 (REVIEW-PRIV2 F-3), as run_job's arm: a failed transition ends the worker, and Python's printer
            # must not print this job's failure message down the new exception's chain
            detach(transition_exc, exc)
            raise
        return None
    with maint.begin() as c:
        done = c.execute(_DONE_SQL, {"id": job.job_id, "worker": worker_id, "rc": None}).rowcount
    log.info(
        "store_ddl job %d done op=%s rebuilt_invalid=%d marked_ready=%s fenced_out=%s",
        job.job_id,
        outcome.op,
        len(outcome.rebuilt_invalid),
        outcome.marked_ready,
        done == 0,
    )
    return outcome


class StoreDdlIncomplete(RuntimeError):
    """A create left an index missing or invalid, or a drop left one behind: the job re-runs."""


def ddl_worker_loop(cfg: Config, *, once: bool = False, engine: Engine | None = None) -> None:
    """The claim-and-run loop of ``km-workers@personal-ddl`` (``store_ddl`` only)."""
    import os
    import time

    from km.orchestrator import stop as _stop

    if process_plane() != "personal":
        raise RuntimeError("the DDL worker runs only with KM_PLANE=personal")
    maint = engine or make_maint_engine(cfg)
    orch = core._orch_cfg(cfg)
    phase = system_phase(cfg)
    worker_id = (
        f"{core.default_worker_id()}:{os.environ.get('KM_WORKER_INSTANCE') or 'personal-ddl'}"
    )
    while True:
        if _stop.stop_requested():
            return
        with maint.begin() as c:
            core.requeue_stale(
                c, core.STORE_DDL_KIND, orch["stale_running_timeout_s"], orch["max_attempts"]
            )
        with maint.begin() as c:
            job = core.claim_personal(
                c,
                worker_id,
                kinds=core.PERSONAL_DDL_KINDS,
                phase=phase,
                max_attempts=orch["max_attempts"],
            )
        if job is not None:
            run_ddl_job(maint, job, worker_id=worker_id, orch=orch)
        if once or _stop.stop_requested():
            return
        if job is None:
            time.sleep(orch["poll_interval_s"])


__all__ = [
    "DdlOutcome",
    "StoreDdlError",
    "StoreDdlIncomplete",
    "Beat",
    "create_store_indexes",
    "ddl_worker_loop",
    "drop_store_indexes",
    "held_heartbeat",
    "index_state",
    "run_ddl_job",
    "run_store_ddl",
]
