"""The personal worker's start and interval sweeps (PUS-P2-H4, PUS-T2.3; CONTRACTS.md sections 4.2 and 4.5; DESIGN
2.6 "Re-index", 6.3 "Crash states").

Three sweeps, each idempotent, each safe to run from every personal worker at once:

* :func:`reconcile_mirror` -- repairs ``km_personal.km.stores_mirror`` from the registry ``km.stores``, which it reads
  on the CORPUS engine only (the read allowlist's ``stores``). It inserts a missing mirror row and rewrites the three
  flags (``enabled``, ``frozen_at``, ``purge_requested_at``) where they differ. It never deletes a mirror row (a row
  whose registry row exists must stay; a mirror row with no registry row is counted, not removed) and never touches
  the counters or ``indexes_ready``. A purged store (``purged_at`` set) is skipped: its mirror row is the purge job's
  to delete. **No stale write (fold r1, F6):** the two databases share no transaction, so each store's write is
  checked AFTER it is made and BEFORE it commits: the store's registry row is read again on the corpus, and a write
  whose registry row changed since the first read (a freeze, an unfreeze, a purge request, a purge mark, a deleted
  row) is rolled back and counted (``stale_skipped``); the next interval repairs it from a fresh read. The API writes
  the registry first and the mirror second (CONTRACTS.md 4.5), and the mirror row stays locked by this write until
  it commits, so an API mirror write that lands after the re-read waits for it and wins.
* :func:`purge_request_sweep` -- for every store with a purge request and no purge mark that has no OPEN
  ``store_purge`` job, enqueues one with a fresh ``rerun`` nonce (crash state "after step 1 only", and the re-run of
  a purge whose job finished before its mark). The purge itself is lane E-DEL's handler. **Bounded (fold r1, F9):**
  a store whose LATEST purge job FAILED (its retries exhausted) is held, not re-enqueued on every interval: the
  sweep logs their count at ERROR on every pass (the admin's signal; no store id is logged), and an operator
  re-queues the failed job once its cause is fixed.
* :func:`figure_reindex_sweep` -- in the INGESTION phase only, for every live store (enabled, not frozen, no purge
  request), each document with ``figure_deferred`` set gets, in ONE transaction scoped to its store: its queued
  claim-stage jobs deleted, and one ``figure`` job with a fresh ``rerun`` nonce (without the nonce the enqueue would
  collide with the first pass's done ``figure`` row and be swallowed by the dedupe index). A document whose first
  pass (or an earlier re-index) still has an open job before the claim stages is skipped until it settles. The
  embed commit of the re-index clears the flag (``km.pus.worker.figure_reindex_commit_hook``).
  **Bounded (fold r1, F1):** a document whose LATEST nonced ``figure`` job has settled (done or failed) WITHOUT
  deferring is skipped for good: its re-index ran and its chain ended before the embed commit that clears the flag
  (the figure stage's own coverage outcome, a later gate or quarantine, a permanent failure). The flag stays set and
  the document's own job rows say why (the store's document status reads them); a new figure pass is not started on
  every interval. A nonced figure job that DEFERRED again (done with ``core.PERSONAL_FIGURE_DEFERRED_REASON``: the
  phase flipped back while it was queued) does not count, so that document is re-indexed after the next flip.
  **Finished, not stuck (fold r2, V3):** the hook acts in the ingestion phase only, so a re-index whose figure pass
  ran in the ingestion phase but whose SAME-nonce embed committed outside it (a store frozen mid-chain across a phase
  switch, unfrozen during retrieval) leaves the flag set and that nonce's ``extract`` queued, held by the flag. The
  sweep tells that case apart from "settled before the embed commit" by the same nonce's ``embed`` job (done) and
  ``extract`` job (queued), and does what the hook would have done: in one transaction it deletes the queued
  claim-stage jobs of the document that do not carry the nonce and clears the flag. It starts no new re-index.

The "recompute knobs at worker start" of row PUS-P2-H4's title are the S4V arm's per-store scan knobs; the chosen
layout (S4+PU) has none (inventory row PUS-PU-4: superseded), so there is nothing to recompute.

Nothing here logs a store's content: store ids are not logged either, only counts.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import Connection, Engine, text

from km.orchestrator import core
from km.pus import store_id as sid

log = logging.getLogger(__name__)

_REGISTRY_SQL = text(
    "SELECT store_id, enabled, frozen_at, purge_requested_at, purged_at FROM km.stores"
    " ORDER BY store_id"
)
_REGISTRY_ONE_SQL = text(
    "SELECT store_id, enabled, frozen_at, purge_requested_at, purged_at FROM km.stores"
    " WHERE store_id = :s"
)
_REGISTRY_FIELDS = ("store_id", "enabled", "frozen_at", "purge_requested_at", "purged_at")
_MIRROR_IDS_SQL = text("SELECT store_id FROM km.stores_mirror")
_UPSERT_MIRROR_SQL = text(
    """
    INSERT INTO km.stores_mirror AS m (store_id, enabled, frozen_at, purge_requested_at)
    VALUES (:s, :enabled, :frozen_at, :purge_requested_at)
    ON CONFLICT (store_id) DO UPDATE
       SET enabled = EXCLUDED.enabled, frozen_at = EXCLUDED.frozen_at,
           purge_requested_at = EXCLUDED.purge_requested_at
     WHERE (m.enabled, m.frozen_at, m.purge_requested_at)
           IS DISTINCT FROM (EXCLUDED.enabled, EXCLUDED.frozen_at, EXCLUDED.purge_requested_at)
    RETURNING (xmax = 0) AS inserted
    """
)
_SCOPE_SQL = text("SELECT set_config('km.store', :s, true)")
_RERUN_SQL = text("SELECT nextval('km.regen_rerun_seq')")
_PURGE_LOCK_SQL = text("SELECT pg_advisory_xact_lock(hashtext('store_purge'), hashtext(:s))")
_OPEN_PURGE_SQL = text(
    "SELECT EXISTS (SELECT 1 FROM km.jobs WHERE store_id = :s AND stage = :k"
    " AND status IN ('queued', 'running'))"
)
_LAST_PURGE_STATUS_SQL = text(
    "SELECT status FROM km.jobs WHERE store_id = :s AND stage = :k ORDER BY job_id DESC LIMIT 1"
)
_LIVE_STORES_SQL = text(
    "SELECT store_id FROM km.stores_mirror"
    " WHERE enabled AND frozen_at IS NULL AND purge_requested_at IS NULL ORDER BY store_id"
)
_FLAGGED_DOCS_SQL = text(
    "SELECT doc_id FROM km.doc_flags WHERE store_id = :s AND figure_deferred ORDER BY doc_id"
)
_REINDEX_LOCK_SQL = text(
    "SELECT pg_advisory_xact_lock(hashtext('figure_reindex'), hashtext(CAST(:d AS text)))"
)
_STILL_FLAGGED_SQL = text(
    "SELECT figure_deferred FROM km.doc_flags WHERE doc_id = :d AND store_id = km.current_store()"
)
_OPEN_PRE_CLAIM_SQL = text(
    "SELECT EXISTS (SELECT 1 FROM km.jobs WHERE doc_id = :d AND store_id = km.current_store()"
    " AND status IN ('queued', 'running') AND stage = ANY(CAST(:pre AS text[])))"
)
#: Fold r1, F1: the LATEST nonced figure job of the document (the last re-index attempt), with its end state.
_LAST_REINDEX_SQL = text(
    "SELECT status, reason_code, payload ->> 'rerun' FROM km.jobs WHERE doc_id = :d"
    " AND store_id = km.current_store() AND stage = 'figure' AND payload ? 'rerun'"
    " ORDER BY job_id DESC LIMIT 1"
)
#: Fold r2, V3: the same nonce's embed committed (done) and its extract is queued: the hook's own condition, read back
_NONCE_EMBED_COMMITTED_SQL = text(
    "SELECT EXISTS (SELECT 1 FROM km.jobs WHERE doc_id = :d AND store_id = km.current_store()"
    " AND stage = 'embed' AND status = 'done' AND (payload ->> 'rerun') = :rerun)"
    " AND EXISTS (SELECT 1 FROM km.jobs WHERE doc_id = :d AND store_id = km.current_store()"
    " AND stage = 'extract' AND status = 'queued' AND (payload ->> 'rerun') = :rerun)"
)
_DROP_OTHER_NONCE_CLAIM_JOBS_SQL = text(
    "DELETE FROM km.jobs WHERE doc_id = :d AND store_id = km.current_store() AND status = 'queued'"
    " AND stage = ANY(CAST(:claim_stages AS text[])) AND (payload ->> 'rerun') IS DISTINCT FROM :rerun"
)
_FLAG_CLEAR_SQL = text(
    "UPDATE km.doc_flags SET figure_deferred = false WHERE doc_id = :d AND store_id = km.current_store()"
)
_CANCEL_CLAIM_JOBS_SQL = text(
    "DELETE FROM km.jobs WHERE doc_id = :d AND store_id = km.current_store() AND status = 'queued'"
    " AND stage = ANY(CAST(:claim_stages AS text[]))"
)


def _scope(conn: Connection, store: str) -> None:
    if not sid.is_store_id(store):
        raise ValueError("not a personal store id")
    conn.execute(_SCOPE_SQL, {"s": store})


@dataclass(frozen=True)
class MirrorRepair:
    inserted: int
    updated: int
    registry_live: int
    registry_purged: int
    malformed: int
    mirror_without_registry: int
    #: writes rolled back because the store's registry row changed between the read and the write (F6)
    stale_skipped: int = 0


def reconcile_mirror(corpus: Engine, personal: Engine) -> MirrorRepair:
    with corpus.connect() as c:
        rows = c.execute(_REGISTRY_SQL).mappings().all()
        c.rollback()
    live = [r for r in rows if r["purged_at"] is None and sid.is_store_id(r["store_id"])]
    malformed = sum(1 for r in rows if not sid.is_store_id(r["store_id"]))
    inserted = updated = stale = 0
    for r in live:
        with personal.connect() as c:
            got = c.execute(
                _UPSERT_MIRROR_SQL,
                {
                    "s": r["store_id"],
                    "enabled": r["enabled"],
                    "frozen_at": r["frozen_at"],
                    "purge_requested_at": r["purge_requested_at"],
                },
            ).first()
            if got is None:  # nothing written: nothing can go backwards
                c.rollback()
                continue
            if _registry_row(corpus, r["store_id"]) != tuple(r[k] for k in _REGISTRY_FIELDS):
                c.rollback()  # the registry moved since the read: never write the stale state (F6)
                stale += 1
                continue
            c.commit()
            if got[0]:
                inserted += 1
            else:
                updated += 1
    with personal.connect() as c:
        mirror = {x[0] for x in c.execute(_MIRROR_IDS_SQL)}
        c.rollback()
    registry = {r["store_id"] for r in rows}
    out = MirrorRepair(
        inserted=inserted,
        updated=updated,
        registry_live=len(live),
        registry_purged=sum(1 for r in rows if r["purged_at"] is not None),
        malformed=malformed,
        mirror_without_registry=len(mirror - registry),
        stale_skipped=stale,
    )
    if inserted or updated or malformed or out.mirror_without_registry or stale:
        log.warning(
            "personal mirror reconcile: inserted=%d updated=%d malformed_registry_ids=%d "
            "mirror_without_registry=%d stale_skipped=%d",
            inserted,
            updated,
            malformed,
            out.mirror_without_registry,
            stale,
        )
    return out


def _registry_row(corpus: Engine, store: str) -> tuple | None:
    """The store's registry row read again, now, on the corpus engine (``None`` when it is gone)."""
    with corpus.connect() as c:
        row = c.execute(_REGISTRY_ONE_SQL, {"s": store}).mappings().first()
        c.rollback()
    return None if row is None else tuple(row[k] for k in _REGISTRY_FIELDS)


_PURGE_REQUESTS_SQL = text(
    "SELECT store_id FROM km.stores WHERE purge_requested_at IS NOT NULL AND purged_at IS NULL"
    " ORDER BY store_id"
)


def purge_request_sweep(corpus: Engine, personal: Engine) -> int:
    """Enqueue a ``store_purge`` for every requested, unmarked purge with no open purge job. Returns how many."""
    with corpus.connect() as c:
        stores = [s for (s,) in c.execute(_PURGE_REQUESTS_SQL) if sid.is_store_id(s)]
        c.rollback()
    enqueued = held = 0
    for store in stores:
        with personal.begin() as c:
            _scope(c, store)
            c.execute(_PURGE_LOCK_SQL, {"s": store})
            if c.execute(_OPEN_PURGE_SQL, {"s": store, "k": core.STORE_PURGE_KIND}).scalar():
                continue
            last = c.execute(
                _LAST_PURGE_STATUS_SQL, {"s": store, "k": core.STORE_PURGE_KIND}
            ).scalar()
            if last == "failed":  # F9: held for the operator, never re-enqueued on every interval
                held += 1
                continue
            rerun = int(c.execute(_RERUN_SQL).scalar_one())
            if core.enqueue(c, core.STORE_PURGE_KIND, doc_id=None, payload={"rerun": rerun}):
                enqueued += 1
    if enqueued:
        log.warning("personal purge sweep: enqueued=%d", enqueued)
    if held:
        log.error(
            "personal purge sweep: failed_purges_held=%d (a requested purge whose last job failed; "
            "re-queue it once the cause is fixed)",
            held,
        )
    return enqueued


def figure_reindex_sweep(personal: Engine, *, phase: str) -> int:
    """Start the re-index of every figure-deferred document of every live store (ingestion phase only)."""
    from km.orchestrator.stages import ALL_STAGES, CLAIM_STAGES

    if phase != "ingestion":
        return 0
    pre_claim = list(ALL_STAGES[: ALL_STAGES.index(CLAIM_STAGES[0])])
    with personal.connect() as c:
        stores = [s for (s,) in c.execute(_LIVE_STORES_SQL) if sid.is_store_id(s)]
        c.rollback()
    started = settled = finished = 0
    for store in stores:
        with personal.connect() as c:
            docs = [d for (d,) in c.execute(_FLAGGED_DOCS_SQL, {"s": store})]
            c.rollback()
        for doc in docs:
            with personal.begin() as c:
                _scope(c, store)
                c.execute(_REINDEX_LOCK_SQL, {"d": doc})
                if not c.execute(_STILL_FLAGGED_SQL, {"d": doc}).scalar():
                    continue
                if c.execute(_OPEN_PRE_CLAIM_SQL, {"d": doc, "pre": pre_claim}).scalar():
                    continue
                last = c.execute(_LAST_REINDEX_SQL, {"d": doc}).first()
                if (
                    last is not None
                    and last[0] in ("done", "failed")
                    and last[1] != core.PERSONAL_FIGURE_DEFERRED_REASON
                ):
                    nonce = {"d": doc, "rerun": last[2]}
                    if last[0] == "done" and c.execute(_NONCE_EMBED_COMMITTED_SQL, nonce).scalar():
                        # V3: the embed committed outside the ingestion phase; finish what the hook would have done
                        c.execute(
                            _DROP_OTHER_NONCE_CLAIM_JOBS_SQL,
                            {**nonce, "claim_stages": list(CLAIM_STAGES)},
                        )
                        c.execute(_FLAG_CLEAR_SQL, {"d": doc})
                        finished += 1
                        continue
                    settled += 1
                    continue
                c.execute(_CANCEL_CLAIM_JOBS_SQL, {"d": doc, "claim_stages": list(CLAIM_STAGES)})
                rerun = int(c.execute(_RERUN_SQL).scalar_one())
                if core.enqueue(c, "figure", doc_id=doc, payload={"rerun": rerun}):
                    started += 1
    if started:
        log.info("personal figure re-index sweep: started=%d", started)
    if finished:
        log.info(
            "personal figure re-index sweep: finished_after_an_embed_outside_ingestion=%d", finished
        )
    if settled:
        # counts only; each such document's failed or reason-coded job row is its own record
        log.warning(
            "personal figure re-index sweep: flagged_after_a_settled_reindex=%d (not restarted)",
            settled,
        )
    return started


@dataclass(frozen=True)
class SweepReport:
    mirror: MirrorRepair
    purges_enqueued: int
    reindexes_started: int


def run_all(corpus: Engine, personal: Engine, *, phase: str) -> SweepReport:
    """The three sweeps, in order (the mirror first: the other two read the flags it repairs)."""
    mirror = reconcile_mirror(corpus, personal)
    purges = purge_request_sweep(corpus, personal)
    reindex = figure_reindex_sweep(personal, phase=phase)
    return SweepReport(mirror, purges, reindex)


__all__ = [
    "MirrorRepair",
    "SweepReport",
    "figure_reindex_sweep",
    "purge_request_sweep",
    "reconcile_mirror",
    "run_all",
]
