"""The personal workers (PUS-T2.1; docs/plans/session-142/pus/CONTRACTS.md C-D, sections 4.3 to 4.6; DESIGN 1.7, 2.1).

Two instance families, each started with ``KM_PLANE=personal``:

* ``km-workers@personal-<n>`` -- the APP role (``KM_PERSONAL_DATABASE_URL``): claims every personal kind except
  ``store_ddl`` (:func:`km.orchestrator.core.personal_app_kinds`), one store per job;
* ``km-workers@personal-ddl`` -- the OWNER role (``KM_PERSONAL_MAINT_DATABASE_URL``): claims ``store_ddl`` only
  (``km.pus.ddl``).

Entry point: ``python -m km.pus.worker [--ddl] [--once]``. The systemd units reach it through the worker template's
own command, ``km worker --stage personal`` (``km.cli.main``: ``--ddl`` when ``KM_WORKER_INSTANCE`` is ``personal-ddl``;
item pus2-t3, FA-1).

**The per-job scope.** A personal process holds ONE app-role engine (the personal engine of the plane router), shared
by the loop and every handler, as on the corpus plane. :func:`install_scope` adds a ``begin`` listener to it: every
transaction that BEGINS while a job is scoped (:func:`job_scope`) first runs ``set_config('km.store', <store>, true)``
-- a SET LOCAL, bound as a parameter. So the stage transaction, every prepare-side read and every heartbeat of the
job is scoped to the job's store, and a transaction begun outside a job is unscoped: ``km.current_store()`` then
refuses every read and write of a store-scoped table (no row is written without a scope). The scope is a process
value, not a context variable: a personal worker runs one job at a time. A handler's fan-out legs open no database
connection (the fan-out contract), and ``run_fanout`` does not join a straggler, so nothing may rely on a leg seeing
the scope: every transaction of a job begins on the job's own thread (review r1 note N2).

Nothing here logs a filename, a path, a payload or text: ids, stages, counts and codes only.
"""

from __future__ import annotations

import argparse
import dataclasses
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import Connection, Engine, event, text

from km.common.config import Config, load_config, system_phase
from km.common.db import process_plane
from km.orchestrator import core
from km.orchestrator.core import Job, StageContext, StageResult
from km.pus import files
from km.pus import store_id as sid
from km.pus.settings import PersonalSettings, personal_settings

log = logging.getLogger(__name__)

#: The reason code of a claimed personal job whose store column is not a store id (it is failed, never run).
BAD_STORE_REASON = "PUS_BAD_STORE"


class PersonalPlaneError(RuntimeError):
    """A personal worker was started outside the personal plane, or a scope rule was broken."""


# --------------------------------------------------------------------------------------------- the scope


class _Scope:
    """The process's current job store (one job at a time per personal worker)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.store: str | None = None


_SCOPE = _Scope()
_INSTALLED_ATTR = "_km_pus_scope_installed"
_SET_SCOPE_SQL = "SELECT set_config('km.store', %(s)s, true)"


def current_job_store() -> str | None:
    """The store of the job this process is running, or ``None`` between jobs."""
    return _SCOPE.store


@contextmanager
def job_scope(store: str) -> Iterator[None]:
    """Scope every transaction begun inside the body to ``store``. Refuses anything that is not a store id, and a
    nested scope (a personal worker runs one job at a time)."""
    if not sid.is_store_id(store):
        raise ValueError("not a personal store id")
    with _SCOPE._lock:
        if _SCOPE.store is not None:
            raise PersonalPlaneError("a job scope is already open in this process")
        _SCOPE.store = store
    try:
        yield
    finally:
        with _SCOPE._lock:
            _SCOPE.store = None


def _on_begin(conn: Connection) -> None:
    store = _SCOPE.store
    if store is not None:
        conn.exec_driver_sql(_SET_SCOPE_SQL, {"s": store})


def install_scope(engine: Engine) -> Engine:
    """Add the per-transaction scope listener to ``engine`` (idempotent)."""
    if not getattr(engine, _INSTALLED_ATTR, False):
        event.listen(engine, "begin", _on_begin)
        setattr(engine, _INSTALLED_ATTR, True)
    return engine


# --------------------------------------------------------------------------------------------- one job


_FAIL_BAD_STORE_SQL = text(
    "UPDATE km.jobs SET status = 'failed', reason_code = :rc, finished_at = now()"
    " WHERE job_id = :id AND status = 'running' AND claimed_by = :worker"
)

_FLAG_SET_SQL = text(
    "SELECT figure_deferred FROM km.doc_flags WHERE doc_id = :d AND store_id = km.current_store()"
)
_DROP_STRAY_CLAIM_JOBS_SQL = text(
    "DELETE FROM km.jobs WHERE doc_id = :d AND store_id = km.current_store() AND status = 'queued'"
    " AND stage = ANY(CAST(:claim_stages AS text[]))"
    " AND (payload ->> 'rerun') IS DISTINCT FROM :rerun"
)
#: Fold r1, F8 (open point O-5): the same nonce's figure job ran its REAL pass (done, not deferred).
_NONCE_FIGURE_RAN_SQL = text(
    "SELECT EXISTS (SELECT 1 FROM km.jobs WHERE doc_id = :d AND store_id = km.current_store()"
    " AND stage = 'figure' AND status = 'done' AND (payload ->> 'rerun') = :rerun"
    " AND reason_code IS DISTINCT FROM :deferred)"
)
_FLAG_CLEAR_SQL = text(
    "UPDATE km.doc_flags SET figure_deferred = false"
    " WHERE doc_id = :d AND store_id = km.current_store()"
)


def figure_reindex_commit_hook(phase: str) -> core.CommitHook:
    """PUS-T2.3 (DESIGN section 2.6, "Re-index"): the embed commit of a figure RE-INDEX clears the document's
    ``figure_deferred`` flag in the transaction that enqueues the re-index's one ``extract``.

    A re-index chain is the one the start sweep (``km.pus.reconcile.figure_reindex_sweep``) begins: a ``figure`` job
    with a fresh ``rerun`` nonce, in the ingestion phase, which ``run_job`` carries down every next job. So the hook
    acts on an ``embed`` job that carries a ``rerun``, enqueued an ``extract``, runs in the ingestion phase, whose
    document is flagged, and whose SAME-nonce ``figure`` job ran its real pass (done, not marked
    ``core.PERSONAL_FIGURE_DEFERRED_REASON``; fold r1, F8: a nonced chain whose figure step deferred in the retrieval
    phase and whose embed commits after a flip leaves the flag set, and the next sweep re-indexes it). In the same
    transaction it first deletes any queued claim-stage job of the document that does NOT carry this nonce (a stray
    of a first pass), so exactly one extract runs, on the re-indexed chunks."""

    def hook(conn: Connection, job: Job, result: StageResult) -> None:
        from km.orchestrator.stages import CLAIM_STAGES

        if phase != "ingestion" or job.stage != "embed" or job.doc_id is None:
            return
        rerun = (job.payload or {}).get("rerun")
        if rerun is None or not any(nj.stage == "extract" for nj in result.next_jobs):
            return
        if not conn.execute(_FLAG_SET_SQL, {"d": job.doc_id}).scalar():
            return
        ran = conn.execute(
            _NONCE_FIGURE_RAN_SQL,
            {
                "d": job.doc_id,
                "rerun": str(rerun),
                "deferred": core.PERSONAL_FIGURE_DEFERRED_REASON,
            },
        ).scalar()
        if not ran:
            return
        conn.execute(
            _DROP_STRAY_CLAIM_JOBS_SQL,
            {"d": job.doc_id, "claim_stages": list(CLAIM_STAGES), "rerun": str(rerun)},
        )
        conn.execute(_FLAG_CLEAR_SQL, {"d": job.doc_id})

    return hook


def run_personal_job(
    engine: Engine,
    job: Job,
    ctx: StageContext,
    settings: PersonalSettings,
    *,
    worker_id: str,
    phase: str,
) -> None:
    """Run one claimed personal job under its store's scope, with its store's file tree in the context."""
    store = job.store_id
    if not sid.is_store_id(store):
        # never run a job whose store is not a store id: fail it, ids only
        with engine.begin() as conn:
            conn.execute(
                _FAIL_BAD_STORE_SQL,
                {"id": job.job_id, "worker": worker_id, "rc": BAD_STORE_REASON},
            )
        log.error("personal job %d failed: %s", job.job_id, BAD_STORE_REASON)
        return
    assert store is not None  # narrowed by is_store_id
    paths = files.store_paths(settings.root, store)
    job_ctx = dataclasses.replace(
        ctx,
        config=files.store_config(ctx.config, settings.root, store),
        raw_dir=paths.raw,
        derived_dir=paths.derived,
    )
    with job_scope(store):
        core.run_job(
            engine,
            job,
            job_ctx,
            worker_id=worker_id,
            commit_hook=figure_reindex_commit_hook(phase),
        )


# --------------------------------------------------------------------------------------------- the loop


def _closed_stages(orch: dict[str, Any]) -> tuple[str, ...]:
    return tuple(s for s in orch["gated_stages"] if not core.lane_open(s, {"orchestrator": orch}))


def personal_worker_loop(
    engine: Engine,
    ctx: StageContext,
    *,
    settings: PersonalSettings | None = None,
    corpus_engine: Engine | None = None,
    once: bool = False,
    reconcile: Callable[[], object] | None = None,
) -> None:
    """Claim-and-run loop of ``km-workers@personal-<n>``: the personal claim over every app kind, one store per job.

    At start and every ``[personal].reconcile_interval_s`` it runs ``reconcile`` (by default
    :func:`km.pus.reconcile.run_all`: the mirror repair, the purge-request sweep and, in the ingestion phase, the
    figure re-index sweep). The stale reaper runs every cycle over every app kind."""
    if process_plane() != "personal":
        raise PersonalPlaneError("a personal worker runs only with KM_PLANE=personal")
    from km.orchestrator import stop as _stop

    settings = settings or personal_settings(ctx.config)
    install_scope(engine)
    orch = core._orch_cfg(ctx.config)
    phase = system_phase(ctx.config)
    kinds = core.personal_app_kinds()
    worker_id = f"{core.default_worker_id()}:{os.environ.get('KM_WORKER_INSTANCE') or 'personal'}"
    if reconcile is None:
        from km.pus import reconcile as _rec

        def _default() -> object:
            from km.common.db import get_corpus_engine

            return _rec.run_all(corpus_engine or get_corpus_engine(), engine, phase=phase)

        reconcile = _default
    last_reconcile = -float("inf")
    while True:
        if _stop.stop_requested():
            log.warning("personal worker %s: stop requested", worker_id)
            return
        now = time.monotonic()
        if now - last_reconcile >= settings.reconcile_interval_s:
            try:
                reconcile()
            except Exception as exc:  # noqa: BLE001 -- a failed sweep never stops the worker; it is retried
                log.error(
                    "personal reconcile failed (retried next interval): %s", type(exc).__name__
                )
            last_reconcile = now
        with engine.begin() as conn:
            for kind in kinds:
                core.requeue_stale(
                    conn, kind, orch["stale_running_timeout_s"], orch["max_attempts"]
                )
        with engine.begin() as conn:
            job = core.claim_personal(
                conn,
                worker_id,
                kinds=kinds,
                phase=phase,
                max_attempts=orch["max_attempts"],
                closed=_closed_stages(orch),
            )
        if job is not None:
            job_ctx = dataclasses.replace(
                ctx,
                heartbeat=core.make_heartbeat(
                    engine, job.job_id, worker_id, min_interval_s=orch["heartbeat_interval_s"]
                ),
                worker_id=worker_id,
            )
            run_personal_job(engine, job, job_ctx, settings, worker_id=worker_id, phase=phase)
        if once or _stop.stop_requested():
            return
        if job is None:
            _stop.stop_wait(orch["poll_interval_s"])  # OI-1345: wakes at once on a stop


# --------------------------------------------------------------------------------------------- entry point


def build_context(config: Config) -> StageContext:
    """The worker-level context: the effective configuration read from the CORPUS (the read allowlist's
    ``km.config``), no client (``run_job`` builds one per job), and placeholder directories that every job replaces
    with its store's own (:func:`run_personal_job`)."""
    from km.common.config import effective_config
    from km.common.db import get_corpus_engine

    with get_corpus_engine().connect() as conn:
        run_cfg = dataclasses.replace(config, toml=effective_config(conn, config.toml))
    root = personal_settings(run_cfg).root
    return StageContext(
        config=run_cfg,
        llm=core.NO_CLIENT,
        derived_dir=root,
        raw_dir=root,
        heartbeat=lambda: None,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m km.pus.worker")
    ap.add_argument(
        "--ddl", action="store_true", help="the DDL instance (owner role; store_ddl only)"
    )
    ap.add_argument("--once", action="store_true", help="claim at most one job, then exit")
    args = ap.parse_args(argv)
    if process_plane() != "personal":
        raise PersonalPlaneError("set KM_PLANE=personal")
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    cfg = load_config()
    if args.ddl:
        from km.pus import ddl

        ddl.ddl_worker_loop(cfg, once=args.once)
        return 0
    from km.cli import main as cli_main
    from km.common.db import get_engine
    from km.orchestrator import stages  # noqa: F401 -- registers every stage handler
    from km.orchestrator.stop import install_worker_sigterm

    # the corpus worker's start checks, BEFORE anything claims a job
    cli_main._require_dispatcher(cfg)
    cli_main._require_valid_tension_levers(cfg)
    cli_main._require_valid_search_header(cfg, cli_main.PERSONAL_WORKER_STAGE)
    install_worker_sigterm()
    personal_worker_loop(get_engine(), build_context(cfg), once=args.once)
    return 0


__all__ = [
    "BAD_STORE_REASON",
    "PersonalPlaneError",
    "build_context",
    "current_job_store",
    "figure_reindex_commit_hook",
    "install_scope",
    "job_scope",
    "main",
    "personal_worker_loop",
    "run_personal_job",
]

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
