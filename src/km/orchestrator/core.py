"""Orchestrator core — jobs queue over km.jobs (D-NEW-2, addendum M34).

Pinned contract: docs/plans/wave-3a-spine-ingest.md "Fixed interfaces".
Two-phase stage handlers (review P-1): prepare() does ALL slow work (LLM calls,
parsing, atomic+idempotent artifact writes, DB reads on short-lived connections)
with NO DB writes; commit() does fast DB writes only, inside THE single
transaction that also enqueues next-stage jobs and completes the job (fenced).
"""

from __future__ import annotations

import json
import logging
import math
import os
import socket
import threading
import time
import uuid
import weakref
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from datetime import time as dtime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast

from sqlalchemy import text

from km.common import call_journal as _cj
from km.common import tension_levers, timeline
from km.common.llm import LLMClient
from km.common.logsafe import detach, exc_shape, exc_trace
from km.decide import hooks as _decide_hooks
from km.dispatch.client import DispatchContext, DispatchParams, load_params
from km.orchestrator import hold as _hold
from km.orchestrator import outage as _outage
from km.orchestrator import session_metrics as _sm
from km.orchestrator import stop as _stop
from km.synth.types import SubjectLocked

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection, Engine

    from km.common.config import Config

log = logging.getLogger(__name__)

#: OI-102 task 8: run_job builds ONE LLMClient per JOB (it used to share the worker's).
#: A module-level name rather than a direct call so tests can substitute a recording
#: client without a gateway; production never rebinds it.
make_llm_client = LLMClient

#: OI-102 task 14: what `km worker` puts in ``StageContext.llm`` at start-up. Since task 8
#: NOTHING but ``run_job`` constructs a client (each job gets its own, carrying that job's
#: DispatchContext), so the worker-level ctx has no client to hand over — and ``run_job``
#: overwrites the field via ``replace(ctx, llm=...)`` before any handler runs. It is a cast
#: None rather than an Optional field so the twelve ``ctx.llm`` call sites in the handlers
#: stay unguarded: by the time a handler sees a ctx, the field is a real client.
NO_CLIENT: LLMClient = cast(LLMClient, None)


@dataclass(frozen=True)
class Job:
    job_id: int
    stage: str
    doc_id: uuid.UUID | None
    payload: dict
    attempts: int
    priority: int
    #: Plan OUTAGE Row 2: claims re-queued FREE (outage / timeout; R-122-8/21). The CHARGED count is
    #: ``attempts - outage_requeues`` — read at all three exhaustion sites. LAST, with a default, so
    #: every keyword construction (``Job(..., attempts=0, priority=5)``) stays valid.
    outage_requeues: int = 0
    #: PUS-T2.1 (CONTRACTS.md section 4.3): the store of a job claimed by the PERSONAL claim
    #: (:func:`claim_personal`); ``None`` for every corpus claim. LAST, with a default, for the same reason.
    store_id: str | None = None

    @property
    def charged(self) -> int:
        """The claims that COUNT toward max_attempts (this claim included)."""
        return self.attempts - self.outage_requeues


@dataclass
class NextJob:
    stage: str
    doc_id: uuid.UUID | None = None
    payload: dict = field(default_factory=dict)
    #: None (the default) means "inherit the claimed job's priority" (OI-105). A handler
    #: sets an explicit int only when it deliberately wants a different dispatch priority
    #: for the next stage; that explicit value wins over inheritance. enqueue()'s own
    #: default when nothing is supplied anywhere is still 5.
    priority: int | None = None
    #: OI-1190 (session 147 lane s147-emlorder): None (the default) = claimable at once, exactly as before. A number
    #: makes the new job claimable only ``delay_s`` seconds after this commit: ``run_job`` passes it to
    #: :func:`enqueue`'s existing ``run_after``. The new row starts at attempts 0, so a delayed re-queue of the SAME
    #: stage (normalize's e-mail ancestor wait) charges no attempt and is not a retry. A delayed job that the dedupe
    #: suppresses would strand its document silently, so ``run_job`` raises :class:`DeferredRequeueLost` instead.
    delay_s: float | None = None


@dataclass
class StageResult:
    next_jobs: list[NextJob] = field(default_factory=list)
    reason_code: str | None = None  # gate/quarantine outcome; job still completes 'done'


@dataclass
class StageContext:
    config: Config
    #: The PER-JOB client (OI-102 task 8) — ``run_job`` builds it and injects it here; a ctx
    #: assembled outside run_job (``km worker`` start-up) carries ``NO_CLIENT``.
    llm: LLMClient
    derived_dir: Path
    raw_dir: Path
    heartbeat: Callable[[], None]  # refreshes jobs.claimed_at; bound by the worker loop
    #: The EXACT string claim_one used, or None for direct/test callers. The fan-out
    #: decide-and-declare UPDATE (design D7 §5.2) is fenced on
    #: (status='running' AND claimed_by=:worker) exactly like the heartbeat, and
    #: rowcount == 0 is the FENCE that tells a borrower it has been dispossessed.
    #: Never derive it — core.py's identity contract (review T3-R4) is that a
    #: differently-derived id silently abandons the job.
    worker_id: str | None = None


class StageHandler(Protocol):
    def prepare(self, job: Job, ctx: StageContext) -> object: ...

    def commit(
        self, conn: Connection, job: Job, ctx: StageContext, prep: object
    ) -> StageResult: ...


NIL_UUID = "00000000-0000-0000-0000-000000000000"

# Pinned defaults — mirror km.toml [orchestrator] so the orchestrator behaves per contract
# even before Task 1's config plumbing has seeded a full section.
_ORCH_DEFAULTS: dict = {
    "max_attempts": 3,
    "backoff_seconds": [60, 300],  # M34; attempt 3's failure is terminal (P-11.4)
    "stale_running_timeout_s": 7200,
    "heartbeat_interval_s": 60,
    "lane_gate_open": False,
    "mode": "steady",
    "overnight_start": "20:00",
    "overnight_end": "07:00",
    # K3 lane L1b (lane L3a's fragment F-2): `link` calls the model plane, so it is gated like relate
    "gated_stages": ["ocr", "extract", "resolve", "relate", "link", "contradict", "regen_pages"],
    "poll_interval_s": 2,
}


# Keys that may legitimately appear in a bare [orchestrator] section ("pools" is the
# per-stage worker-count subtable pinned in the wave plan; it has no scalar default).
_ORCH_KEYS = frozenset(_ORCH_DEFAULTS) | {"pools", "slots"}


def _orch_cfg(source: object) -> dict:
    """Merge the [orchestrator] section (from a Config, a full config dict, or the
    section itself) over the pinned defaults.

    Review T3-R2: a full config whose toml lacks an "orchestrator" key must NOT be
    treated as the section itself — a foreign top-level key that happened to collide
    with an orchestrator key name (e.g. "mode") would silently override orchestrator
    behavior everywhere. A Config always yields its "orchestrator" subsection; a plain
    dict counts as the bare section only if every key is a known orchestrator key.
    """
    section: object = source
    if hasattr(source, "toml"):  # km.common.config.Config → always a full config
        toml: object = getattr(source, "toml", None)
        section = toml.get("orchestrator", {}) if isinstance(toml, dict) else {}
    elif isinstance(source, dict):
        if "orchestrator" in source:
            section = source["orchestrator"]
        elif not set(source) <= _ORCH_KEYS:
            section = {}  # full config dict without the section → pure defaults
    merged: dict[str, Any] = dict(_ORCH_DEFAULTS)
    if section:
        if not isinstance(section, dict):
            raise TypeError(f"[orchestrator] config must be a table, got {type(section).__name__}")
        merged.update(section)
    return merged


def default_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


class _FenceLost(Exception):
    """The fenced done UPDATE matched 0 rows — another worker owns this job."""


# ---------------------------------------------------------------------------
# queue primitives
# ---------------------------------------------------------------------------

_ENQUEUE_SQL = text(
    """
    INSERT INTO km.jobs (stage, doc_id, payload, priority, run_after)
    VALUES (:stage, :doc_id, CAST(:payload AS jsonb), :priority, COALESCE(:run_after, now()))
    ON CONFLICT (stage, COALESCE(doc_id, '00000000-0000-0000-0000-000000000000'::uuid), payload)
    DO NOTHING
    """
)

# Durable variant: dedupes on md5(payload::text) instead of the raw jsonb, so an
# arbitrarily large payload no longer participates in the btree tuple. Active ONLY
# after migrations/0007 is applied (it swaps the jobs_dedupe_uniq index to this same md5
# expression AND drops the raw-payload one). payload::text is jsonb's canonical form, so
# the hash is stable regardless of key order — dedupe/AC-5 anchor semantics are preserved.
# CRITICAL self-consistency: once 0007 is live, EVERY enqueue (any size) must use this
# variant — including the common small-payload path — because the raw-payload index its
# ON CONFLICT would otherwise infer no longer exists. enqueue() picks the variant from a
# per-connection probe (_dedupe_mode), not from the payload size.
#
# PUS T1.2 (migration 0067): the WIDE variant names jobs_store_dedupe_uniq, the same md5
# expression with store_id leading. On `km` every job is store 'corpus' (a named CHECK), so a narrow
# conflict is always a wide one and the outcome is identical (T-PUS-ID-2); in km_personal the
# narrow index is dropped and only the wide one exists, so two stores' equal payloads stay two
# jobs. The NARROW md5 variant is kept for a database at 0007..0066 (code deployed before 0067 is
# applied: the column store_id does not exist there). The raw-payload variant above stays narrow:
# it is reached only on a pre-0007 database, and no raw wide index exists anywhere.
_ENQUEUE_SQL_HASH = text(
    """
    INSERT INTO km.jobs (stage, doc_id, payload, priority, run_after)
    VALUES (:stage, :doc_id, CAST(:payload AS jsonb), :priority, COALESCE(:run_after, now()))
    ON CONFLICT (store_id, stage, COALESCE(doc_id, '00000000-0000-0000-0000-000000000000'::uuid),
                 md5(payload::text))
    DO NOTHING
    """
)

_ENQUEUE_SQL_HASH_NARROW = text(
    """
    INSERT INTO km.jobs (stage, doc_id, payload, priority, run_after)
    VALUES (:stage, :doc_id, CAST(:payload AS jsonb), :priority, COALESCE(:run_after, now()))
    ON CONFLICT (stage, COALESCE(doc_id, '00000000-0000-0000-0000-000000000000'::uuid),
                 md5(payload::text))
    DO NOTHING
    """
)

# --- dedupe-index tuple-size guard (jobs_dedupe_uniq is a plain btree; migrations/0001) ----
#
# PostgreSQL caps a btree v4 index tuple at 2704 bytes on the default 8 KB page. The raw
# jobs_dedupe_uniq index carries the FULL payload jsonb in that tuple, so an enqueue whose
# tuple would exceed the cap must be rejected BEFORE the INSERT — otherwise Postgres raises
# 'index row size ... exceeds btree maximum' and, because enqueue() runs inside the stage's
# single transaction, rolls the whole stage back (defeating invariant #5). migrations/0007
# swaps the index to md5(payload::text), removing the cap; when that index is live enqueue()
# routes every insert to _ENQUEUE_SQL_HASH and this guard is skipped.
_BTREE_MAX_ITEM_BYTES = 2704

# jsonb's on-disk binary form frames each array element / object member with a ~4-byte
# JEntry, so it runs larger than the UTF-8 JSON text we measure. Counting structural
# separators is a cheap, recursion-free upper bound on member count; adding that framing back
# keeps the guard tracking the real jsonb tuple size rather than under-counting it (which
# would let an overflowing row through).
_JSONB_ENTRY_BYTES = 4

# Fixed non-payload contribution to the tuple, rounded up for safety: index-tuple header (8)
# + null-bitmap/alignment padding (~8) + stage-text varlena header (4) + the coalesced doc_id
# uuid (16) + the payload-jsonb varlena header (4).
_INDEX_FIXED_OVERHEAD_BYTES = 48

# Recommended SOFT ceiling for a payload's serialized JSON (UTF-8 bytes). Batch-producing
# enqueue sites (advisory_sweep contradict entity_ids, parse OCR pages, review
# attribute-accept) keep each payload under this so it sits well below the hard btree cap
# with generous headroom for jsonb framing + leading-column overhead. This is a PRODUCER
# target (consumed by their tests) — NOT the hard guard threshold. The guard measures the
# real indexed tuple size (_indexed_tuple_bytes) against _BTREE_MAX_ITEM_BYTES, so a payload
# between this budget and the true cap is admitted, not falsely rejected (round-1 review
# NIT 1: the old guard compared this 2200 figure directly against the 2704-byte cap and
# wrongly rejected [2200, 2704)-byte payloads that used to insert fine).
_MAX_INDEXED_PAYLOAD_BYTES = 2200


def _indexed_tuple_bytes(stage: str, payload_json: str) -> int:
    """Estimate the on-disk size of this row's jobs_dedupe_uniq btree tuple: the canonical
    payload JSON (UTF-8) as a proxy for the indexed jsonb, plus jsonb's per-member framing
    and the fixed leading-column (stage, coalesced doc_id) overhead. Deliberately errs high
    so a tuple we admit never overflows the btree item cap."""
    payload_bytes = len(payload_json.encode("utf-8"))
    member_hint = payload_json.count(",") + payload_json.count(":") + 1
    jsonb_bytes = payload_bytes + _JSONB_ENTRY_BYTES * member_hint
    return _INDEX_FIXED_OVERHEAD_BYTES + len(stage.encode("utf-8")) + jsonb_bytes


# Probe: which durable hash-based dedupe index is in place? Returns DEDUPE_WIDE_HASH (2) when the
# 0067 wide index jobs_store_dedupe_uniq exists, DEDUPE_HASH (1) when only 0007's narrow md5
# jobs_dedupe_uniq exists, DEDUPE_RAW (0) otherwise. Cached per Connection (see _dedupe_mode).
_HASH_PROBE_SQL = text(
    """
    SELECT COALESCE(max(CASE WHEN indexname = 'jobs_store_dedupe_uniq' THEN 2 ELSE 1 END), 0)
      FROM pg_indexes
     WHERE schemaname = 'km' AND indexname IN ('jobs_dedupe_uniq', 'jobs_store_dedupe_uniq')
       AND indexdef LIKE '%md5%'
    """
)

DEDUPE_RAW = 0
DEDUPE_HASH = 1
DEDUPE_WIDE_HASH = 2

# Per-Connection memo for the hash-index probe. Keyed on the SQLAlchemy Connection object,
# which engine.begin() creates fresh per transaction: a multi-enqueue stage transaction pays
# for the catalog probe once, yet a transaction opened after a maintenance-window 0007 apply
# re-probes and picks up the new index without a worker restart. WeakKeyDictionary so entries
# vanish when the Connection is collected.
_hash_dedupe_cache: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


class PayloadTooLargeError(ValueError):
    """An enqueue payload would overflow the jobs_dedupe_uniq btree index and no
    hash-based dedupe index (migrations/0007) is present to absorb it. Raised BEFORE the
    INSERT so the caller gets a clear, field-named error instead of a cryptic 'index row size
    exceeds btree maximum' that would silently roll back the enclosing stage transaction."""


class DeferredRequeueLost(RuntimeError):
    """OI-1190: a :class:`NextJob` with ``delay_s`` (a stage re-queueing itself to wait) inserted NO row: the dedupe
    (``ON CONFLICT DO NOTHING``) matched an existing job with the same (stage, document, payload). Completing the
    job anyway would leave the document with no next job and no error, so the stage transaction rolls back and the
    job takes the ordinary charged failure path (visible, retried, then failed)."""


def _oversized_field(payload: dict) -> tuple[str, int]:
    """Return the (name, serialized-byte-size) of the payload's largest top-level field,
    to name the culprit in the error message."""
    sizes = {k: len(json.dumps(v, ensure_ascii=False).encode("utf-8")) for k, v in payload.items()}
    if not sizes:
        return ("<payload>", 0)
    field = max(sizes, key=lambda k: sizes[k])
    return (field, sizes[field])


def _dedupe_mode(conn: Connection) -> int:
    """Which jobs dedupe index is live: DEDUPE_WIDE_HASH (0067), DEDUPE_HASH (0007) or DEDUPE_RAW.

    Cached per Connection: a stage transaction enqueueing several next-stage jobs runs the
    catalog probe once, while a transaction opened after the migration re-probes and adopts
    the new index with no worker restart (freshness that a process-global cache would lack)."""
    try:
        return _hash_dedupe_cache[conn]
    except KeyError:
        mode = int(conn.execute(_HASH_PROBE_SQL).scalar() or 0)
        _hash_dedupe_cache[conn] = mode
        return mode


_SUPPRESSED_AUDIT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref)"
    " VALUES ('orchestrator', :action, CAST(:ref AS jsonb))"
)


def _audit_suppressed_contradict(
    conn: Connection, doc_id: uuid.UUID | None, payload: dict, reason: str = "producer_disabled"
) -> None:
    """One ``contradict.enqueue_suppressed`` audit row for a contradict enqueue refused by R-133-10 (the producer lever)
    or by the plane guard (C-0, R-147-287: a personal store is not checked)."""
    eids = payload.get("entity_ids")
    personal = reason == tension_levers.PERSONAL_REASON
    ref = {
        "doc_id": str(doc_id) if doc_id is not None else None,
        "entity_count": len(eids) if isinstance(eids, list) else 0,
        "rerun": payload.get("rerun"),
        "reason": reason,
        "lever": "plane"
        if personal
        else f"[{tension_levers.SECTION}].{tension_levers.PRODUCER_KEY}",
        "ruling": tension_levers.PERSONAL_RULING if personal else "R-133-10",
    }
    conn.execute(
        _SUPPRESSED_AUDIT_SQL,
        {
            "action": tension_levers.SUPPRESSED_ENQUEUE_ACTION,
            "ref": json.dumps(ref, sort_keys=True, default=str),
        },
    )


def enqueue(
    conn: Connection,
    stage: str,
    doc_id: uuid.UUID | None = None,
    payload: dict | None = None,
    priority: int = 5,
    run_after=None,
) -> bool:
    """Idempotent enqueue: ON CONFLICT (jobs_dedupe_uniq expression) DO NOTHING.

    Returns True iff a new row was inserted. Done rows are never pruned (M34), so a
    completed job's row keeps suppressing accidental re-enqueue — AC-5's anchor.
    Page lists are sorted here so jsonb dedupe is deterministic (P-11).

    R-133-10: while ``[contradiction] producer_enabled`` is false a ``contradict`` enqueue inserts
    NOTHING, writes one ``contradict.enqueue_suppressed`` audit row in the caller's transaction and
    returns False (km.common.tension_levers).

    Dedupe-variant selection: the ON CONFLICT clause must infer the jobs_dedupe_uniq index
    that is actually in place, on EVERY path. We probe once per connection
    (:func:`_dedupe_mode`): with migrations/0007 applied the index is
    md5(payload::text) and every insert — including the common small-payload one — uses the
    hash variant, because the raw-payload index its ON CONFLICT would otherwise reference no
    longer exists. Without 0007 the raw-payload variant is used and we additionally guard the
    btree tuple-size cap.

    Guard: with the raw-payload index live, a payload whose dedupe-index tuple would exceed
    the 2704-byte btree item cap (:data:`_BTREE_MAX_ITEM_BYTES`, measured by
    :func:`_indexed_tuple_bytes`) would abort the whole stage transaction on INSERT, so we
    raise :class:`PayloadTooLargeError` naming the oversized field — a loud, actionable
    failure instead of a silent rollback (invariant #5 protection — see the advisory_sweep
    critical finding). Callers that legitimately carry large lists (e.g. OCR pages,
    attribute-accept entity_ids) must batch them below the cap at their enqueue site.
    """
    payload = dict(payload or {})
    refused = tension_levers.refusal() if stage == "contradict" else None
    if refused is not None:
        # R-133-10: the tension producer is OFF ([contradiction] producer_enabled = false); or C-0 (R-147-287): this
        # is a personal store, which is not checked. Every contradict enqueue site in src/km reaches THIS function
        # (the worker's NextJob loop, the enqueue_contradict_for_entities helper, every direct call), so refusing
        # here stops them all; one audit row per refusal, inside the caller's transaction, keeps it visible.
        _audit_suppressed_contradict(conn, doc_id, payload, refused)
        return False
    if isinstance(payload.get("pages"), list):
        payload["pages"] = sorted(payload["pages"])
    payload_json = json.dumps(payload, sort_keys=True, ensure_ascii=False)

    mode = _dedupe_mode(conn)
    if mode == DEDUPE_WIDE_HASH:
        sql = _ENQUEUE_SQL_HASH
    elif mode == DEDUPE_HASH:
        sql = _ENQUEUE_SQL_HASH_NARROW
    else:
        sql = _ENQUEUE_SQL
        tuple_bytes = _indexed_tuple_bytes(stage, payload_json)
        if tuple_bytes > _BTREE_MAX_ITEM_BYTES:
            field, size = _oversized_field(payload)
            raise PayloadTooLargeError(
                f"enqueue({stage!r}) dedupe-index tuple is ~{tuple_bytes} bytes "
                f"(> the {_BTREE_MAX_ITEM_BYTES}-byte btree cap); largest payload field "
                f"{field!r} is {size} bytes. Batch it below the cap at the enqueue site, or "
                "apply migrations/0007 to enable hash-based dedupe."
            )

    res = conn.execute(
        sql,
        {
            "stage": stage,
            "doc_id": doc_id,
            "payload": payload_json,
            "priority": priority,
            "run_after": run_after,
        },
    )
    return res.rowcount == 1


# ---------------------------------------------------------------------------
# store jobs enqueued from OUTSIDE a store scope (Personal User Stores, CONTRACTS C-D 4.1 and 4.2)
# ---------------------------------------------------------------------------

#: The job kinds of a personal store that are not pipeline stages (CONTRACTS C-D 4.2).
STORE_JOB_KINDS: frozenset[str] = frozenset({"store_ddl", "store_purge"})

_ENQUEUE_STORE_JOB_SQL = text(
    "INSERT INTO km.jobs (stage, payload, store_id) VALUES (:stage, CAST(:payload AS jsonb), :store_id)"
)


def enqueue_store_job(conn: Connection, stage: str, *, store_id: str, payload: dict) -> None:
    """Insert one job of a personal store with the store named EXPLICITLY, on a connection that carries no
    store scope (C-D 4.1: "every insert names the store explicitly or runs inside a scoped transaction").

    The callers are the admin's store routes and the user delete: no admin code path enters another user's
    store, so :func:`enqueue`'s scoped column default cannot fill ``store_id`` there. ONLY the two kinds that
    are not pipeline stages are accepted; any other stage raises ``ValueError`` and inserts nothing, so
    :func:`enqueue` stays the one way a pipeline stage (``contradict`` among them, R-133-10) is ever queued.
    The caller decides whether the job is needed and gives the payload its fresh ``rerun`` value (C-D 4.2)."""
    if stage not in STORE_JOB_KINDS:
        raise ValueError(f"enqueue_store_job: {stage!r} is not a store job kind")
    conn.execute(
        _ENQUEUE_STORE_JOB_SQL,
        {"stage": stage, "payload": json.dumps(payload, sort_keys=True), "store_id": store_id},
    )


# ---------------------------------------------------------------------------
# batched fan-out enqueue helpers (OI-32)
# ---------------------------------------------------------------------------
#
# Several enqueue sites fan a list-valued payload member out over one job: an OCR
# stage's ``pages`` list, an attribute-adjudication's ``entity_ids`` requeue. Because
# enqueue() writes the FULL payload jsonb into the jobs_dedupe_uniq btree tuple (until
# migrations/0007 swaps it to md5), a large list overflows the 2704-byte item cap and —
# running inside the stage/decide transaction — aborts the WHOLE operation on INSERT
# (invariant #5). These helpers split such lists into ≤cap-element jobs so every payload
# stays well under the cap. A ≤cap list still produces exactly ONE job whose payload is
# byte-identical to the un-batched form, so behavior at synthetic scale is unchanged.

#: Default per-job cap for a batched list-valued payload member. 40 UUIDs (~1.6 KB
#: serialized) or 40 page ints sit comfortably below both the btree item cap and the
#: _MAX_INDEXED_PAYLOAD_BYTES soft budget. Overflow thresholds observed in practice:
#: ~59 entity UUIDs / ~294 page ints. Mirrors advisory_sweep._CONTRADICT_BATCH.
DEDUPE_BATCH_CAP = 40


def batched_list(seq: list, n: int):
    """Yield successive ``n``-sized chunks of ``seq`` (order preserved, no copy of tail
    slices beyond the chunk). ``n`` must be ≥ 1."""
    for i in range(0, len(seq), n):
        yield seq[i : i + n]


def enqueue_contradict_for_entities(
    conn: Connection, entity_ids, *, nonce, cap: int = DEDUPE_BATCH_CAP
) -> int:
    """Enqueue ``contradict`` jobs for ``entity_ids``, split into ≤``cap``-id batches so no
    single job's payload overflows the jobs_dedupe_uniq btree tuple (which would abort the
    enclosing stage/decide transaction — see :func:`enqueue`'s guard and the OI-32 gotcha).

    Ids are de-duplicated and sorted, so a ≤cap set produces exactly ONE job whose payload is
    byte-identical to the pre-batching ``{"entity_ids": <sorted ids>, "rerun": nonce}`` — the
    dedupe key (AC-5 anchor) is unchanged at synthetic scale. EVERY batch carries the SAME
    ``rerun`` nonce, so a fresh adjudication supersedes the prior run's jobs consistently.
    Runs inside the caller's transaction (never opens its own). Returns the number of jobs
    actually inserted (ON CONFLICT DO NOTHING may drop exact repeats).
    """
    ids = sorted({str(e) for e in entity_ids})
    inserted = 0
    for batch in batched_list(ids, cap):
        if enqueue(conn, "contradict", doc_id=None, payload={"entity_ids": batch, "rerun": nonce}):
            inserted += 1
    return inserted


# model_width = NULL on claim: a requeued row may still carry the PREVIOUS claimant's
# declaration (design D7 §5.1). Clearing here alone would already make every re-claim
# correct; clearing in all four ownership-changing UPDATEs (the claim, the reaper's requeue, the
# retry and plan OUTAGE Row 2's free re-queue) is cheap and removes the need to reason about which
# one ran. Pinned by tests/integration/orchestrator/test_model_width_requeue.py (the lifecycle unit
# pin the old comment named was deleted in c7b94d484).
#
# Plan OUTAGE Row 2: the exhaustion filter reads the CHARGED count (attempts - outage_requeues), in
# lockstep with requeue_stale and _fail_or_retry (tests/unit/orchestrator/test_exhaustion_lockstep.py).
# Plan OUTAGE Row 2 (H) (R-122-32): a HELD document's jobs are never claimed — the anti-join is
# composed from hold.HELD_SQL (the one held predicate; never re-spelled). FOR UPDATE locks only the
# CTE's FROM table; the subquery is read, never locked. A NULL doc_id is never held.
_CLAIM_SQL = text(
    """
    WITH j AS (
      SELECT job_id FROM km.jobs
      WHERE stage = :stage AND status = 'queued' AND run_after <= now()
        AND attempts - outage_requeues < :max_attempts
        AND NOT """
    + _hold.HELD_SQL
    + """
      ORDER BY priority, job_id
      FOR UPDATE SKIP LOCKED LIMIT 1)
    UPDATE km.jobs SET status = 'running', claimed_by = :worker, claimed_at = now(),
                       started_at = COALESCE(km.jobs.started_at, now()),
                       attempts = attempts + 1, model_width = NULL
    FROM j WHERE km.jobs.job_id = j.job_id
    RETURNING km.jobs.job_id, km.jobs.stage, km.jobs.doc_id, km.jobs.payload,
              km.jobs.attempts, km.jobs.priority, km.jobs.outage_requeues
    """
)


def claim_one(
    conn: Connection, stage: str, worker_id: str, max_attempts: int = _ORCH_DEFAULTS["max_attempts"]
) -> Job | None:
    """FOR UPDATE SKIP LOCKED claim; attempts increments AT CLAIM (a kill -9 mid-stage
    counts as an attempt — poison-job protection, review P-2). Caller owns the txn;
    the worker loop keeps it short (claim + commit, nothing else)."""
    row = (
        conn.execute(
            _CLAIM_SQL, {"stage": stage, "worker": worker_id, "max_attempts": max_attempts}
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    job = Job(
        job_id=row["job_id"],
        stage=row["stage"],
        doc_id=row["doc_id"],
        payload=row["payload"],
        attempts=row["attempts"],
        priority=row["priority"],
        outage_requeues=row["outage_requeues"],
    )
    # OI-54: claim is one of the three points ("claim/progress/commit") an operator
    # tailing the worker's log needs to see forward motion — without this the log
    # can stay empty for a job's entire (possibly hours-long) runtime.
    log.info(
        "claimed job %d (stage=%s doc_id=%s attempt=%d free=%d) worker=%s",
        job.job_id,
        job.stage,
        job.doc_id,
        job.attempts,
        job.outage_requeues,
        worker_id,
    )
    return job


# ---------------------------------------------------------------------------
# PUS-T2.1 / PUS-T2.2: the PERSONAL claim (docs/plans/session-142/pus/CONTRACTS.md section 4.3)
# ---------------------------------------------------------------------------
#
# A personal worker (``km-workers@personal-<n>``, KM_PLANE=personal) claims ANY kind it serves, on the personal
# database's ``km.jobs``, and gets the job's store back with it. The claim runs BEFORE any scope exists, so it reads
# only the no-RLS tables: the jobs table, the hold table, ``km.doc_flags`` and ``km.stores_mirror``. A job is NOT
# claimable when (one condition per line of the contract's table):
#
# 1. its store's mirror row has ``frozen_at`` or ``purge_requested_at`` set -- pipeline stages only: ``store_purge``
#    and ``store_ddl`` are still claimed (the purge of a frozen store must run, and so must its index drop);
# 2. the phase is retrieval and the stage is ``ocr`` or a claim stage -- pipeline stages ("waiting for OCR", M12);
# 3. its document has ``figure_deferred`` set and the stage is a claim stage -- either phase;
# 4. the kind is ``store_ddl`` -- unless the claimant is the DDL worker, which claims nothing else.
#
# Condition 4 is the ``kinds`` argument: an app-role worker passes :func:`personal_app_kinds`, the DDL worker
# :data:`PERSONAL_DDL_KINDS`. Conditions 2 and 3 take their stage lists from ``km.orchestrator.stages`` (derived by
# position, pinned by tests/unit/orchestrator/test_pus_stage_sets.py). The steady-mode lane gate is applied by
# leaving out the gated stages whose lane is closed (``closed``), and the hold anti-join is the corpus claim's own.

#: The two personal job kinds that are not pipeline stages (CONTRACTS.md section 4.2).
STORE_DDL_KIND = "store_ddl"
STORE_PURGE_KIND = "store_purge"
#: The kinds that the store-level conditions (1, 2, 3) never hold back.
PERSONAL_STORE_KINDS: tuple[str, ...] = (STORE_DDL_KIND, STORE_PURGE_KIND)
#: PUS-T2.3 (fold r1, F1/F8): the reason code a personal ``figure`` job completes ``done`` with when its pass was
#: DEFERRED (retrieval phase; ``km.ingest.figure_stage.personal_figure_deferral``). Not a gate or quarantine code: a
#: job-row mark that the re-index sweep and the flag-clearing hook read to tell a deferred pass from one that ran.
PERSONAL_FIGURE_DEFERRED_REASON = "PUS_FIGURE_DEFERRED"


def personal_app_kinds() -> tuple[str, ...]:
    """What an app-role personal worker claims: every pipeline stage and the store purge; never ``store_ddl``.
    A function, not a constant: the stage order lives in ``km.orchestrator.stages``, which imports the handler
    modules, which import this module."""
    from km.orchestrator.stages import ALL_STAGES

    return (*ALL_STAGES, STORE_PURGE_KIND)


#: What the DDL worker (``km-workers@personal-ddl``, the owner role) claims: ``store_ddl`` only.
PERSONAL_DDL_KINDS: tuple[str, ...] = (STORE_DDL_KIND,)

_PERSONAL_CLAIM_SQL = text(
    """
    WITH j AS (
      SELECT job_id FROM km.jobs
      WHERE status = 'queued' AND run_after <= now()
        AND attempts - outage_requeues < :max_attempts
        AND stage = ANY(CAST(:kinds AS text[]))
        AND stage <> ALL(CAST(:closed AS text[]))
        AND NOT """
    + _hold.HELD_SQL
    + """
        AND (stage = ANY(CAST(:store_kinds AS text[]))
             OR NOT EXISTS (SELECT 1 FROM km.stores_mirror m
                             WHERE m.store_id = km.jobs.store_id
                               AND (m.frozen_at IS NOT NULL OR m.purge_requested_at IS NOT NULL)))
        AND stage <> ALL(CAST(:phase_blocked AS text[]))
        AND NOT (stage = ANY(CAST(:claim_stages AS text[]))
                 AND EXISTS (SELECT 1 FROM km.doc_flags f
                              WHERE f.doc_id = km.jobs.doc_id AND f.figure_deferred))
      ORDER BY priority, job_id
      FOR UPDATE SKIP LOCKED LIMIT 1)
    UPDATE km.jobs SET status = 'running', claimed_by = :worker, claimed_at = now(),
                       started_at = COALESCE(km.jobs.started_at, now()),
                       attempts = attempts + 1, model_width = NULL
    FROM j WHERE km.jobs.job_id = j.job_id
    RETURNING km.jobs.job_id, km.jobs.stage, km.jobs.doc_id, km.jobs.payload,
              km.jobs.attempts, km.jobs.priority, km.jobs.outage_requeues, km.jobs.store_id
    """
)


def personal_claim_params(
    *,
    kinds: tuple[str, ...],
    phase: str,
    closed: tuple[str, ...] = (),
) -> dict[str, Any]:
    """The bind parameters of the personal claim for one claimant and one phase (pure; unit-testable)."""
    from km.orchestrator.stages import CLAIM_STAGES, OCR_STAGE

    if phase not in ("ingestion", "retrieval"):
        raise ValueError(f"unknown phase {phase!r}")
    return {
        "kinds": list(kinds),
        "closed": list(closed),
        "store_kinds": list(PERSONAL_STORE_KINDS),
        "phase_blocked": [OCR_STAGE, *CLAIM_STAGES] if phase == "retrieval" else [],
        "claim_stages": list(CLAIM_STAGES),
    }


def claim_personal(
    conn: Connection,
    worker_id: str,
    *,
    kinds: tuple[str, ...],
    phase: str,
    max_attempts: int = _ORCH_DEFAULTS["max_attempts"],
    closed: tuple[str, ...] = (),
) -> Job | None:
    """The personal claim (see the block comment above): FOR UPDATE SKIP LOCKED over every kind in ``kinds``,
    attempts counted at claim as in :func:`claim_one`; returns the job WITH its store. Caller owns the
    transaction, which must be on the personal database (no scope is needed or set: only no-RLS tables are read).
    """
    params = personal_claim_params(kinds=kinds, phase=phase, closed=closed)
    params.update({"worker": worker_id, "max_attempts": max_attempts})
    row = conn.execute(_PERSONAL_CLAIM_SQL, params).mappings().one_or_none()
    if row is None:
        return None
    job = Job(
        job_id=row["job_id"],
        stage=row["stage"],
        doc_id=row["doc_id"],
        payload=row["payload"],
        attempts=row["attempts"],
        priority=row["priority"],
        outage_requeues=row["outage_requeues"],
        store_id=row["store_id"],
    )
    # ids only (the store id is an id; no payload, filename or text): the personal log rule
    log.info(
        "claimed personal job %d (stage=%s doc_id=%s attempt=%d free=%d) worker=%s",
        job.job_id,
        job.stage,
        job.doc_id,
        job.attempts,
        job.outage_requeues,
        worker_id,
    )
    return job


#: OI-1345: the running rows of a stage claimed on THIS host — the candidates for the dead-owner test.
_RUNNING_HERE_SQL = text(
    "SELECT job_id, claimed_by, claimed_at FROM km.jobs"
    " WHERE stage = :stage AND status = 'running' AND claimed_by LIKE :prefix"
)

#: A process that started this long after a claim's last heartbeat is not its owner (a reused pid).
#: The slack covers /proc's one-second boot-time grain.
_PID_REUSE_SLACK_S = 2.0


def _process_start_epoch(pid: int) -> float | None:
    """The start time (epoch seconds) of ``pid`` from /proc, ``-1.0`` when no such process exists (or it
    is a zombie), and ``None`` when it cannot be read (then the owner is taken as ALIVE: the lease
    decides, as before)."""
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as fh:
            stat = fh.read()
    except FileNotFoundError:
        return -1.0
    except OSError:
        return None
    try:
        # after the ")" that ends field 2: field 3 is the state, field 22 the start (ticks since boot)
        fields = stat[stat.rindex(")") + 2 :].split()
        if fields[0] in ("Z", "X"):
            return -1.0  # exited, not yet reaped: gone
        ticks = int(fields[19])
        with open("/proc/stat", encoding="ascii") as fh:
            btime = next(int(line.split()[1]) for line in fh if line.startswith("btime "))
        return btime + ticks / os.sysconf("SC_CLK_TCK")
    except (ValueError, IndexError, StopIteration, OSError):
        return None


def owner_gone(claimed_by: str | None, claimed_at: datetime | None, *, host: str) -> bool:
    """True when the process that claimed a row is certainly gone (OI-1345): the claim names THIS host
    (``<host>:<pid>:<instance>``, :func:`default_worker_id`) and that pid is not running, or is running
    but started after the claim's last heartbeat (the pid was reused). Anything else — another host, an
    unparsable claim, an unreadable /proc — is NOT gone: the lease decides, exactly as before.

    Assumes (true today, REVIEW-OPUS-r1 m4): every worker of this host runs in ONE pid namespace as ONE user,
    with /proc mounted without ``hidepid``. A forward step of the realtime clock (m1: chrony makestep) can make
    a live owner look newer than its last heartbeat for one cycle: one charged re-queue, its commit fenced."""
    parts = (claimed_by or "").split(":")
    if len(parts) < 2 or parts[0] != host:
        return False
    try:
        pid = int(parts[1])
    except ValueError:
        return False
    if pid <= 0:
        return False
    started = _process_start_epoch(pid)
    if started is None:
        return False
    if started < 0:
        return True
    return claimed_at is not None and started > claimed_at.timestamp() + _PID_REUSE_SLACK_S


def _dead_owner_claims(conn: Connection, stage: str) -> tuple[list[int], list[str]]:
    """The running rows of ``stage`` whose owner process on this host is gone: (job ids, their claims)."""
    host = socket.gethostname()
    ids: list[int] = []
    owners: list[str] = []
    for r in conn.execute(_RUNNING_HERE_SQL, {"stage": stage, "prefix": f"{host}:%"}):
        if owner_gone(r.claimed_by, r.claimed_at, host=host):
            ids.append(int(r.job_id))
            owners.append(str(r.claimed_by))
    return ids, owners


def requeue_stale(conn: Connection, stage: str, timeout_s: int, max_attempts: int) -> int:
    """Stale running → queued; attempts-exhausted → failed('STALE_MAX_ATTEMPTS') (P-1/P-2).

    Staleness is measured against claimed_at, which heartbeats refresh. Returns the
    number of rows transitioned (requeued + failed). Exhaustion is the CHARGED count
    (attempts - outage_requeues, plan OUTAGE Row 2): an outage-cycled job with 7 claims of which 5
    were free is NOT failed the first time a worker dies under it. A reaped claim itself stays
    CHARGED (P-2 poison protection, unchanged).

    OI-1345: a row whose owner process on THIS host is gone (:func:`owner_gone`) is stale AT ONCE,
    not after the lease — a worker that died (SIGKILL, OOM, a crash) no longer leaves its job
    ``running`` for two hours. Still CHARGED: a death no handler saw may be the job's own doing (P-2).
    A worker STOPPED by SIGTERM re-queues its own job free before it exits (km.orchestrator.stop)."""
    gone, owners = _dead_owner_claims(conn, stage)
    params = {
        "stage": stage,
        "t": timeout_s,
        "max": max_attempts,
        "gone": gone,
        "owners": owners,
    }
    failed_rows = conn.execute(
        text(
            """
            UPDATE km.jobs SET status = 'failed', reason_code = 'STALE_MAX_ATTEMPTS'
            WHERE stage = :stage AND status = 'running'
              AND (claimed_at < now() - make_interval(secs => :t)
                   OR (job_id = ANY(CAST(:gone AS bigint[]))
                       AND claimed_by = ANY(CAST(:owners AS text[]))))
              AND attempts - outage_requeues >= :max
            RETURNING job_id, doc_id, attempts
            """
        ),
        params,
    ).all()
    failed = len(failed_rows)
    # D-584 (lane s143-failmark): the reaper's exhaustion is the second terminal failure transition (a worker died
    # under the job on every charged claim); the same document mark, in this same transaction, for exactly the rows
    # this UPDATE moved.
    for r in failed_rows:
        _mark_claim_stage_failed(
            conn,
            doc_id=r.doc_id,
            stage=stage,
            reason_code="STALE_MAX_ATTEMPTS",
            job_id=int(r.job_id),
            attempts=int(r.attempts),
        )
    requeued = conn.execute(
        text(
            """
            UPDATE km.jobs SET status = 'queued', claimed_by = NULL, claimed_at = NULL,
                               model_width = NULL
            WHERE stage = :stage AND status = 'running'
              AND (claimed_at < now() - make_interval(secs => :t)
                   OR (job_id = ANY(CAST(:gone AS bigint[]))
                       AND claimed_by = ANY(CAST(:owners AS text[]))))
              AND attempts - outage_requeues < :max
            """
        ),
        params,
    ).rowcount
    if failed or requeued:
        log.warning(
            "requeue_stale stage=%s: requeued=%d failed(STALE_MAX_ATTEMPTS)=%d (dead owner: %d)",
            stage,
            requeued,
            failed,
            len(gone),
        )
    return failed + requeued


# ---------------------------------------------------------------------------
# job execution
# ---------------------------------------------------------------------------

# OI-105: finished_at = now() is set inside the SAME transaction as the fenced done UPDATE
# (see run_job), so it records the exact commit instant for durable per-stage duration
# analysis (migration 0015). started_at is stamped at claim (_CLAIM_SQL).
_DONE_SQL = text(
    """
    UPDATE km.jobs SET status = 'done', reason_code = :rc, finished_at = now()
    WHERE job_id = :id AND status = 'running' AND claimed_by = :worker
    """
)

# OI-105: a terminally-failed job also stamps finished_at, so failures are not silently
# excluded from duration analysis (a job that only ever carried started_at would look
# perpetually in-flight). Retries do NOT set it — _RETRY_SQL requeues the job.
_FAIL_SQL = text(
    """
    UPDATE km.jobs SET status = 'failed', reason_code = :rc, finished_at = now()
    WHERE job_id = :id AND status = 'running' AND claimed_by = :worker
    """
)

#: Session 143 lane s143-failmark (controller D-584; the OI-29 silent-loss class behind D-562 / D-581). Embed flips
#: a document to 'active' (km.ingest.embed._ACTIVATE_SQL) BEFORE extract, resolve, relate and contradict run, so a
#: TERMINAL failure of one of those stages used to leave the document active and retrievable by chunk with nothing
#: in the claim layer and no mark anywhere on it. Both terminal failure transitions (:func:`_fail_or_retry`'s charged
#: arm and :func:`requeue_stale`'s STALE_MAX_ATTEMPTS) now write ``documents.meta.claim_stage_failed`` =
#: {stage, reason_code, job_id, attempts, at} in THEIR OWN transaction — only for a row the transition actually moved,
#: a job with a doc_id, a CLAIM stage, and a live (active / degraded) document.
#: ⚠ The status is deliberately LEFT as it is: the chunks are valid (quarantining would turn a claim-layer loss into
#: a retrieval loss), and 'degraded' is the wrong value — km.claims.resolve reads status 'degraded' as force_accept
#: and would make every claim of a later successful re-run advisory. The mark is read by the
#: ``claims.claim_stage_failed`` degradation class (km status line, km health per-class alert); it notifies only.
#: Cleared by that stage's next DONE transaction for the document (:data:`_CLEAR_CLAIM_STAGE_FAILED_SQL`), never by a
#: requeue: a requeued job that fails again must not leave a window with no mark.
#: The key is LAST-WRITER-WINS: a later terminal failure of another stage on the same document replaces the earlier
#: mark. One chain cannot do that (a stage that failed enqueues no successor); overlapping re-runs could, and the job
#: rows stay the primary evidence (D-581).
CLAIM_STAGE_FAILED_KEY = "claim_stage_failed"

_MARK_CLAIM_STAGE_FAILED_SQL = text(
    """
    UPDATE km.documents
       SET meta = meta || jsonb_build_object('claim_stage_failed', jsonb_build_object(
             'stage', CAST(:stage AS text), 'reason_code', CAST(:rc AS text),
             'job_id', CAST(:job_id AS bigint), 'attempts', CAST(:attempts AS integer), 'at', now()))
     WHERE doc_id = :d AND status IN ('active', 'degraded')
    """
)

#: Only the mark of THIS stage is cleared: a done extract never clears a failed resolve's mark.
_CLEAR_CLAIM_STAGE_FAILED_SQL = text(
    """
    UPDATE km.documents SET meta = meta - 'claim_stage_failed'
     WHERE doc_id = :d AND meta -> 'claim_stage_failed' ->> 'stage' = :stage
    """
)


def _is_claim_stage(stage: str) -> bool:
    # late import: km.orchestrator.stages imports the handler modules, which import this module
    from km.orchestrator.stages import CLAIM_STAGES

    return stage in CLAIM_STAGES


def _mark_claim_stage_failed(
    conn: Connection,
    *,
    doc_id: uuid.UUID | str | None,
    stage: str,
    reason_code: str,
    job_id: int,
    attempts: int,
) -> bool:
    """Write the D-584 mark on a live document whose CLAIM stage just failed terminally; True when a row moved.

    Runs on the caller's transaction under a SAVEPOINT: a failure here is logged and swallowed, so the job's own
    failure transition always commits (a raise would strand the job in 'running' until the reaper). A pre-embed
    stage, a job with no doc_id (the fan-in contradict batches) and a document that is not live write nothing."""
    if doc_id is None:
        return False
    try:
        # the stage guard (a late import) sits INSIDE the try: if it ever raised, the failure transition still commits
        if not _is_claim_stage(stage):
            return False
        with conn.begin_nested():
            n = conn.execute(
                _MARK_CLAIM_STAGE_FAILED_SQL,
                {
                    "d": doc_id,
                    "stage": stage,
                    "rc": reason_code,
                    "job_id": job_id,
                    "attempts": attempts,
                },
            ).rowcount
    except Exception as exc:  # noqa: BLE001 — the failure transition must commit regardless
        log.error(
            "job %d (stage=%s): the claim_stage_failed mark could not be written (swallowed): %s",
            job_id,
            stage,
            type(exc).__name__,
        )
        return False
    if n:
        log.warning(
            "job %d (stage=%s) failed terminally (%s): document %s stays active with its claim stage marked "
            "failed (documents.meta.claim_stage_failed; D-584)",
            job_id,
            stage,
            reason_code,
            doc_id,
        )
    return bool(n)


def _clear_claim_stage_failed(conn: Connection, job: Job) -> None:
    """Clear this stage's mark in the stage's DONE transaction (after the fenced done UPDATE). A failure is logged and
    swallowed under a SAVEPOINT: the stage stays done and the mark stays (over-reporting, the safe direction)."""
    if job.doc_id is None:
        return
    try:
        if not _is_claim_stage(job.stage):
            return
        with conn.begin_nested():
            conn.execute(_CLEAR_CLAIM_STAGE_FAILED_SQL, {"d": job.doc_id, "stage": job.stage})
    except Exception as exc:  # noqa: BLE001 — never roll back a good stage over its mark
        log.error(
            "job %d (stage=%s): the claim_stage_failed mark could not be cleared (swallowed): %s",
            job.job_id,
            job.stage,
            type(exc).__name__,
        )


_RETRY_SQL = text(
    """
    UPDATE km.jobs SET status = 'queued', claimed_by = NULL, claimed_at = NULL,
                       model_width = NULL,
                       reason_code = :rc, run_after = now() + make_interval(secs => :delay)
    WHERE job_id = :id AND status = 'running' AND claimed_by = :worker
    """
)

# Plan OUTAGE Row 2 (R-122-8/9/21): an OUTAGE / TIMEOUT failure re-queues the job WITHOUT charging the
# attempt — attempts stays the true claim count (every claim keeps its own usage row) and
# outage_requeues counts the free ones. Fenced exactly like _RETRY_SQL; the attempts >= max test is
# NOT consulted (an outage on the third attempt re-queues, never fails). reason_code = the bare type
# name, as the two charged arms stamp it.
_OUTAGE_REQUEUE_SQL = text(
    """
    UPDATE km.jobs SET status = 'queued', claimed_by = NULL, claimed_at = NULL,
                       model_width = NULL, outage_requeues = outage_requeues + 1,
                       reason_code = :rc, run_after = now() + make_interval(secs => :delay)
    WHERE job_id = :id AND status = 'running' AND claimed_by = :worker
    """
)


#: PUS-T2.3: a hook run INSIDE the stage transaction, after the next-stage enqueue and before the fenced done
#: UPDATE (the personal worker clears a document's figure-deferred flag in the transaction that enqueues its one
#: re-indexed extract). A raise rolls the whole stage back, like any commit failure.
CommitHook = Callable[["Connection", Job, StageResult], None]


def run_job(
    engine: Engine,
    job: Job,
    ctx: StageContext,
    *,
    worker_id: str | None = None,
    commit_hook: CommitHook | None = None,
) -> None:
    """prepare() outside any txn; then ONE txn: commit() + next-job enqueue + FENCED done.

    The done UPDATE is fenced on (status='running' AND claimed_by=worker): 0 rows means
    another worker owns the job (the reaper reassigned it) — the WHOLE transaction rolls
    back and this worker abandons the job (review P-1). A "rerun" key in the claimed
    payload is merged into every NextJob payload (review P-3); handlers stay ignorant.

    IDENTITY CONTRACT (review T3-R4): `worker_id` MUST be the exact string that was
    passed to claim_one — every completion/failure UPDATE is fenced on claimed_by, so
    a mismatched id silently abandons the work (rolls back, waits for the stale reaper,
    burns attempts). worker_loop passes its claim id; direct callers must do the same.
    Never rely on the default matching a differently-derived claim id.
    """
    defaulted = worker_id is None
    worker_id = worker_id or default_worker_id()
    # OI-392 (review MINOR-2): the STAGE's own wall-clock bounds for the usage row. `Job` carries
    # no started_at (km.jobs stamps it at claim, _CLAIM_SQL), and reading it back would be an
    # extra query on the hot path for a telemetry column — this worker's view of when it began
    # the attempt is the honest and free answer. Without it `job_llm_usage.started_at` would be
    # NULL forever and `job_llm_usage_doc_idx (doc_id, started_at)` would be a doc_id index
    # wearing a second column.
    job_started_at = datetime.now(tz=UTC)
    orch = _orch_cfg(ctx.config)
    from km.orchestrator.registry import HANDLERS  # late import: registry imports core

    # OI-102 task 8: ONE client per JOB, carrying WHO is asking. stage/job_id/doc_id/
    # priority are per-job facts the dispatcher schedules on, and ``on_wait`` is this
    # job's lease heartbeat — it must fire between the dispatcher's long polls or the
    # stale reaper requeues a job that is merely queueing. DispatchContext stamps
    # ``owner_thread`` with the CONSTRUCTING thread (here, run_job's), which is what keeps
    # fan-out worker threads — which hold no DB session — from beating the lease
    # (km.dispatch.client property 2 / H3). Built INSIDE the try so that a construction
    # failure takes the ordinary fenced-failure path instead of escaping run_job and
    # stranding the job in 'running'; the None guards below cover only that window.
    #
    # NO dispatcher demand here (Fable H2 residual): a worker whose KM_DISPATCH_URL is
    # unset gets a dark client and keeps working against the gateway exactly as before.
    # The demand lives in `km worker` start-up (task 14), before claim_one ever runs.
    llm: LLMClient | None = None
    aborted = False
    stop_token: int | None = None
    #: OI-1323 (b): this claim's call journal (a corpus job of a journaled stage), or None.
    journal: _cj.CallJournal | None = None
    #: OI-1345 (REVIEW-OPUS-r1 M1): set when a worker stop cancelled this job's calls; the job then
    #: never commits — it is re-queued FREE (_refuse_if_cancelled) whatever its handler made of the cut.
    stop_cancelled = threading.Event()
    if _stop.stop_requested():
        # OI-1345: claimed in the instant the stop arrived — hand it straight back, FREE, unrun.
        _requeue_on_stop(engine, job, worker_id)
        return
    try:
        llm = make_llm_client(ctx.config)
        # OI-1340 / OI-1345: a worker stop cancels THIS job's model calls and, past the grace,
        # re-queues it FREE under its fence (km.orchestrator.stop's watchdog).
        _client, _claim_id = llm, worker_id

        def _cancel_for_stop() -> None:
            # REVIEW-OPUS-r1 M1: marked BEFORE the calls are cut, so a stage that swallows the cut call
            # (a rationale left out, a figure recorded refused) can never commit its degraded result.
            stop_cancelled.set()
            _abort_calls(_client)

        stop_token = _stop.job_begin(
            cancel=_cancel_for_stop,
            requeue=lambda: _requeue_on_stop(engine, job, _claim_id),
        )
        # OI-1323 (b): the call journal — the earlier claim's answers, loaded ONCE at claim — attached to the per-job
        # client, flushed by the OWNER thread on the heartbeat tick (never from a fan-out thread).
        journal = _open_journal(engine, job, ctx, worker_id)
        if journal is not None:
            llm.journal = journal
            ctx = replace(
                ctx,
                heartbeat=_flushing_heartbeat(
                    engine, journal, ctx.heartbeat, float(orch["heartbeat_interval_s"])
                ),
            )
        llm.dispatch_ctx = DispatchContext(
            stage=job.stage,
            job_id=job.job_id,
            doc_id=str(job.doc_id) if job.doc_id else None,
            priority=job.priority,
            # PUS-P3-R2 (CONTRACTS.md section 4.4): a personal job is admitted under its store (the dispatcher's
            # owner rotation, R-141b-8); a corpus job keeps the client's default owner ("corpus")
            owner=job.store_id if job.store_id is not None else DispatchContext.owner,
            on_wait=ctx.heartbeat,
            # Plan OUTAGE Row 3 (d): the start-of-outage notification for an outage the dispatcher
            # cannot see (it is down; the OCR door's gateway read failed) — the orchestrator's writer,
            # on its OWN short transaction, never fatal (DispatchContext.outage's guard).
            on_outage=_outage_notifier(engine, job),
            # Owner R-131-1: a door pass that read a configuration SOUND closes its configuration alert.
            on_config_ok=_config_clearer(engine, job),
        )
        # The per-job client REPLACES whatever ctx carried (since task 14 that is
        # NO_CLIENT — `km worker` no longer builds a shared one). ctx is a dataclass, so
        # replace() copies; the caller's ctx is untouched by this and by the finally below.
        ctx = replace(ctx, llm=llm)
        handler = HANDLERS[job.stage]  # inside try: missing handler → fenced failure
        prep = handler.prepare(job, ctx)
        _refuse_if_cancelled(stop_cancelled, "after prepare")
        if journal is not None:
            journal.allow_flush = (
                False  # Trap 5: no journal flush while the stage transaction is open
            )
        with engine.begin() as conn:
            result = handler.commit(conn, job, ctx, prep) or StageResult()
            for nj in result.next_jobs:
                payload = dict(nj.payload)
                if "rerun" in job.payload:
                    payload["rerun"] = job.payload["rerun"]
                # OI-105: downstream jobs inherit the document's dispatch priority so that
                # longest-processing-time-first submission (`km ingest submit --priority`)
                # actually reaches the extract stage — previously every NextJob carried the
                # default 5 and extract ran in submission order, so the biggest document
                # submitted late added its full serial makespan to the campaign tail. A
                # handler that set nj.priority explicitly still wins. CAVEAT: enqueue()'s
                # dedupe (ON CONFLICT DO NOTHING) keeps a pre-existing queued row's priority,
                # so a duplicate does not adopt the propagated value — per-doc pipeline jobs
                # are unique per doc so the walk path is unaffected, but fan-in contradict
                # batches (entity_ids) do not meaningfully inherit a single document's
                # priority.
                priority = nj.priority if nj.priority is not None else job.priority
                if nj.delay_s is None:
                    enqueue(conn, nj.stage, doc_id=nj.doc_id, payload=payload, priority=priority)
                else:
                    # OI-1190: a delayed self re-queue. The worker's clock sets run_after (the workers and
                    # PostgreSQL share one host); _CLAIM_SQL compares it with the database's now().
                    run_after = datetime.now(tz=UTC) + timedelta(seconds=float(nj.delay_s))
                    if not enqueue(
                        conn,
                        nj.stage,
                        doc_id=nj.doc_id,
                        payload=payload,
                        priority=priority,
                        run_after=run_after,
                    ):
                        raise DeferredRequeueLost(
                            f"job {job.job_id} (stage={job.stage}): the delayed {nj.stage!r} job for doc "
                            f"{nj.doc_id} was suppressed by the dedupe (an identical job exists)"
                        )
            if commit_hook is not None:
                commit_hook(conn, job, result)
            # the stop may have cut a call the commit made (rolls the whole stage back)
            _refuse_if_cancelled(stop_cancelled, "before done")
            done = conn.execute(
                _DONE_SQL, {"id": job.job_id, "worker": worker_id, "rc": result.reason_code}
            ).rowcount
            if done == 0:
                raise _FenceLost()
            # D-584 (lane s143-failmark): a CLAIM stage that is done clears its own terminal-failure mark on the
            # document, in this same transaction, after the fenced done UPDATE (a lost fence never reaches here).
            _clear_claim_stage_failed(conn, job)
            # OI-1323 (b): the job's call journal leaves with its done commit (a rollback keeps it).
            if journal is not None:
                _cj.delete_for_job(conn, job.job_id)
            # OI-392 SITE 1: the per-(job, attempt) model-request aggregate, written INSIDE this
            # same transaction — no second transaction, no second connection, no extra pool
            # checkout on the stage path (the orchestrator's core guarantee). It is under a
            # SAVEPOINT inside write_job_usage, so a telemetry failure degrades to a minimal
            # `incomplete` row instead of rolling this stage back. It sits AFTER the fenced
            # done-UPDATE on purpose: if the fence was lost, this transaction is going to roll
            # back anyway and the spend is recorded by the _FenceLost arm below instead.
            _usage = _job_usage_of(llm)
            if _usage is not None:
                timeline.write_job_usage(
                    conn,
                    _usage,
                    job_id=job.job_id,
                    attempt=job.attempts,
                    doc_id=str(job.doc_id) if job.doc_id else None,
                    stage=job.stage,
                    worker_id=worker_id,
                    started_at=job_started_at,
                    finished_at=datetime.now(tz=UTC),
                    job_outcome="done",
                    reason_code=result.reason_code,
                    inflight=_inflight_of(llm),
                )
            # OI-605 (R-122-20): the ingestion-session metrics, in THIS stage transaction, after the
            # fenced done-UPDATE (a lost fence rolls them back with the stage). Both writers sit under
            # their own savepoints and never raise; with no open session they write nothing.
            if job.doc_id is not None:
                _sm.write_stage_metrics(
                    conn,
                    doc_id=job.doc_id,
                    stage=job.stage,
                    metrics=[
                        _sm.outcome_metric("done"),
                        *(
                            [_sm.Metric("reason_code", str(result.reason_code), 1)]
                            if result.reason_code
                            else []
                        ),
                        *_sm.usage_metrics(_usage),
                    ],
                )
                _sm.write_hook_metrics(conn, handler, job, prep)
                # Session 143 lane s143-d3rec (DESIGN r1 §7): the d3 recorders' rows, in THIS transaction after the
                # fenced done-UPDATE (a lost fence rolls them back with the stage, TST.19), each site batch under its
                # own savepoint with a bounded lock wait. A prep that carries none (every lever off) returns at once
                # and touches nothing; never raises.
                _decide_hooks.write_stage_records(conn, job, prep)
        # OI-54: the third of "claim/progress/commit" — logged AFTER the `with
        # engine.begin()` block exits, i.e. only once the writes + job-state
        # transition have actually committed (the one-transaction guarantee this
        # log line must never appear to precede).
        log.info(
            "job %d (stage=%s) committed done reason_code=%s next_jobs=%d worker=%s",
            job.job_id,
            job.stage,
            result.reason_code,
            len(result.next_jobs),
            worker_id,
        )
    except _FenceLost:
        # The lease is gone and the handler's threads are being torn down; hand back every
        # ticket still presented on an in-flight forward so the dispatcher cancels those
        # forwards now instead of at ticket expiry (task 6 abort_inflight; dark = no-op).
        if llm is not None:
            llm.abort_inflight()
            aborted = True
            # OI-392 SITE 3. The job did not happen — but the GPU SPEND DID, and the next
            # attempt's row cannot know about it, so without this the slot-seconds simply vanish
            # with no `incomplete` carrier anywhere. This arm runs only AFTER the
            # `with engine.begin()` block has exited by exception, so the stage transaction is
            # already rolled back and its connection returned: this short transaction is
            # SEQUENTIAL, never nested, and takes no second concurrent checkout. It is written
            # after abort_inflight() so the in-flight count it records is the settled one, and it
            # is ALWAYS incomplete=true (stragglers may still be recording — run_fanout's
            # shutdown(wait=False) does not join them). The PK cannot collide with the reaper's
            # successor: `attempts` increments only at CLAIM, so that successor is attempt N+1.
            _write_fenced_out_usage(engine, job, llm, worker_id, job_started_at)
        # ERROR when worker_id was defaulted: the near-certain cause is a caller that
        # claimed under a different id (T3-R4 footgun), not a reaper reassignment.
        (log.error if defaulted else log.warning)(
            "job %d (stage=%s) fence lost for worker %s%s — another worker owns it; "
            "transaction rolled back, abandoning",
            job.job_id,
            job.stage,
            worker_id,
            " (worker_id was DEFAULTED — pass the exact claim_one worker_id)" if defaulted else "",
        )
    except Exception as exc:
        # OI-1196: every stage failure of a run_job job passes here (corpus and personal stage workers; the personal
        # store_ddl runner, km.pus.ddl.run_ddl_job, has its own arm under the same rule), and its MESSAGE can quote a
        # model reply, a chunk or an HTTP body. The journal gets the trace with every message withheld (frames,
        # classes, errno / HTTP status / SQLSTATE, the message length): never log.exception / exc_info, never the
        # exception object as an argument. This line comes BEFORE the transition (pinned): a failed transition must
        # still leave the stage failure in the journal, since detach() below hides it from the dying worker's trace.
        # OI-1339: a page whose subject is held is no failure: the free re-queue below is its one line.
        if not isinstance(exc, SubjectLocked):
            log.error(
                "job %d (stage=%s) attempt %d failed:\n%s",
                job.job_id,
                job.stage,
                job.attempts,
                exc_trace(exc),
            )
        try:
            if llm is not None:
                llm.abort_inflight()  # before the retry transition: give the slots back now
                aborted = True
            if journal is not None:
                # OI-1323 (b4): the answers finished so far, in a SEQUENTIAL short transaction (the stage's is
                # rolled back), before the transition decides whether they may be replayed (free) or not (charged).
                journal.allow_flush = True
                _cj.flush(engine, journal)
            _fail_or_retry(
                engine,
                job,
                worker_id,
                orch,
                exc,
                usage=_job_usage_of(llm),
                inflight=_inflight_of(llm),
                started_at=job_started_at,
                dispatch=load_params(getattr(ctx.config, "toml", None)),
                dispatch_url=getattr(ctx.config, "dispatch_url", None),
                journaled=journal is not None,
            )
        except BaseException as transition_exc:
            # OI-1196: an exception escaping the failure transition (the database gone, a stop signal) ends the
            # worker, and Python's default printer would print the stage failure's MESSAGE as an implicit context
            # somewhere down this exception's chain ("During handling of the above exception ..."; a library error
            # raised FROM a driver error carries it one link down). Cut that link (the line above already carries the
            # stage failure, message withheld); nothing else about the raise changes.
            detach(transition_exc, exc)
            raise
    finally:
        # The client is per-JOB now, so this is the only place that closes it. NOTE: with
        # a fan-out stage this can close the httpx pool while a fan-out worker thread is
        # still running — run_fanout's shutdown(wait=False) does not join stragglers (see
        # the task-8 report). Those threads' results are already discarded by the
        # propagating exception; the effect is a logged transport error, not lost work
        # (and a straggler that has not POSTed yet is stopped by abort_inflight's gate).
        # SWALLOWED on purpose: a raise from close() in a `finally` would REPLACE the
        # exception the except-arms just handled and escape into worker_loop, killing the
        # worker over a socket teardown. Nothing downstream depends on close() succeeding.
        # OI-1340: EVERY job end cancels what the job still has in flight BEFORE the client is
        # closed — the done path included (a handler that returned with a straggler; nothing in
        # flight costs one flag and an empty sweep). Closing alone neither wakes a thread blocked
        # on a forward nor tells the dispatcher (session 147: a failed link job's call held its
        # slot for its whole 3,800 s timeout). The failure arms above already aborted (once).
        _stop.job_end(stop_token)
        # OI-1339: what the stage kept for this job across prepare and commit (a page's waiting seat) goes back
        if (over := getattr(HANDLERS.get(job.stage), "job_over", None)) is not None:
            over(job)
        if llm is not None and not aborted:
            _abort_calls(llm)
        if llm is not None:
            try:
                llm.close()
            except Exception as exc:  # noqa: BLE001 — teardown must never fail the job
                log.warning(
                    "job %d: LLM client close failed (swallowed): %s", job.job_id, exc_shape(exc)
                )


def _journal_nonce(job: Job) -> str:
    """The run's nonce: the ``rerun`` audit id every ``reextract`` payload carries, else ``job`` (the same rule as
    ``km.claims.extract.partial_run_key``, spelled here so the orchestrator imports no stage module)."""
    payload = job.payload if isinstance(job.payload, dict) else {}
    rerun = payload.get("rerun")
    if isinstance(rerun, int) and not isinstance(rerun, bool):
        return str(rerun)
    return "job"


def _open_journal(
    engine: Engine, job: Job, ctx: StageContext, worker_id: str | None = None
) -> _cj.CallJournal | None:
    """OI-1323 (b): this claim's journal — a CORPUS job (a personal job never journals: the tables are GLOBAL_EMPTY on
    km_personal) of a stage ``[llm.call_journal].stages`` names. Never raises: a journal that cannot be read is no
    journal (the job runs as before)."""
    try:
        if job.store_id is not None:
            return None
        if job.stage not in _cj.load_stages(getattr(ctx.config, "toml", None)):
            return None
        return _cj.open_journal(
            engine,
            job_id=job.job_id,
            doc_id=str(job.doc_id) if job.doc_id else None,
            stage=job.stage,
            nonce=_journal_nonce(job),
            worker_id=worker_id,
        )
    except Exception as exc:  # noqa: BLE001 — an optimisation must never fail the job
        log.warning(
            "job %d: call journal unavailable (%s); running without it", job.job_id, exc_shape(exc)
        )
        return None


def _flushing_heartbeat(
    engine: Engine,
    journal: _cj.CallJournal,
    beat: Callable[[], None] | None,
    interval_s: float,
) -> Callable[[], None]:
    """The lease heartbeat followed by a throttled journal flush — on the OWNER thread only (the thread that built
    it, run_job's), so a fan-out thread can never take a connection for it."""
    owner = threading.get_ident()

    def tick() -> None:
        if beat is not None:
            beat()
        if threading.get_ident() == owner:
            _cj.flush(engine, journal, min_interval_s=interval_s)

    return tick


def _job_usage_of(llm: object | None) -> timeline.JobUsage | None:
    """The per-job accumulator, or None for a client that has none.

    A typed SEAM rather than scattered ``getattr``/``# type: ignore`` (CLAUDE.md forbids the
    scatter): callers hand ``run_job`` objects that are not ``LLMClient`` — every fake in the
    suite is one — and telemetry must never be the reason a job fails. One narrowing, here.
    """
    usage = getattr(llm, "job_usage", None)
    return usage if isinstance(usage, timeline.JobUsage) else None


def _inflight_of(llm: object | None) -> int:
    """In-flight forwards, or 0 for anything that cannot answer. Never raises."""
    if llm is None:
        return 0
    try:
        return int(getattr(llm, "inflight_count", lambda: 0)())
    except Exception:  # noqa: BLE001 — a diagnostic must never break teardown
        return 0


def _refuse_if_cancelled(cancelled: threading.Event, where: str) -> None:
    """REVIEW-OPUS-r1 M1: a job whose calls a worker stop cancelled must not commit. Some stages swallow a
    failed call by design (contradict's rationale, a refused figure, link's last re-ask), so a cut call can
    end in a result that LOOKS finished but is degraded; ``WorkerStopping`` re-queues the job FREE instead
    (plan OUTAGE Row 1's class; _fail_or_retry's stop arm)."""
    if cancelled.is_set():
        raise _stop.WorkerStopping(
            f"worker stopping: this job's model calls were cancelled ({where}); re-queued without "
            "penalty, never committed (OI-1345)",
            where=where,
        )


def _abort_calls(llm: object) -> None:
    """``llm.abort_inflight()`` for anything that has it (a test fake may not). Never raises."""
    abort = getattr(llm, "abort_inflight", None)
    if abort is None:
        return
    try:
        abort()
    except Exception as exc:  # noqa: BLE001 — teardown / a stop step must never fail
        log.warning("abort_inflight failed (swallowed): %s", exc_shape(exc))


#: OI-1345: the stop's FREE re-queue of a job this worker still owns. The same statement as the
#: outage arm (``_OUTAGE_REQUEUE_SQL``), fenced on (running, claimed_by), run_after = now.
_STOP_REASON = "WorkerStopping"


def _requeue_on_stop(engine: Engine, job: Job, worker_id: str) -> int:
    """Re-queue ``job`` FREE and at once because this worker is stopping (OI-1345). Fenced: a job
    that already moved (done, re-queued, another owner) is left alone. Its own lock wait is bounded
    (a stage commit holding the row finishes first; the fence then matches nothing). Returns the
    rows moved; never raises (a failure is logged, and the row is the reaper's, as before)."""
    try:
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            rows = conn.execute(
                _OUTAGE_REQUEUE_SQL,
                {"id": job.job_id, "worker": worker_id, "rc": _STOP_REASON, "delay": 0.0},
            ).rowcount
    except Exception as exc:  # noqa: BLE001 — the stop must go on; the reaper is the fallback
        log.error("job %d: stop re-queue failed: %s", job.job_id, exc_shape(exc))
        return 0
    log.warning(
        "job %d (stage=%s) re-queued FREE at once: worker %s is stopping (OI-1345; rows=%d)",
        job.job_id,
        job.stage,
        worker_id,
        rows,
    )
    return rows


def _write_fenced_out_usage(
    engine: Engine,
    job: Job,
    llm: object,
    worker_id: str,
    started_at: datetime | None = None,
) -> None:
    """OI-392 SITE 3: record a fence-lost attempt's model spend in its OWN short transaction.

    The stage transaction is gone by the time this runs (the ``with engine.begin()`` block exited by
    exception), so there is nothing to ride; this is the same shape as ``make_heartbeat``'s own
    short connection — SEQUENTIAL, never nested, no second concurrent checkout. ALWAYS
    ``incomplete = true``: fan-out stragglers may still be recording, and a fence-lost attempt is by
    definition one whose accounting nobody completed.
    """
    _write_fenced_out_row(
        engine,
        job,
        _job_usage_of(llm),
        _inflight_of(llm),
        worker_id,
        started_at,
        reason_code="fence_lost",
    )


#: ``_write_fenced_out_row``'s two guards: the job row still exists AND its attempt has no usage row yet.
_FENCED_OUT_WRITABLE_SQL = text(
    "SELECT EXISTS (SELECT 1 FROM km.jobs WHERE job_id = :id)"
    " AND NOT EXISTS (SELECT 1 FROM km.job_llm_usage WHERE job_id = :id AND attempt = :attempt)"
)


def _write_fenced_out_row(
    engine: Engine,
    job: Job,
    usage: timeline.JobUsage | None,
    inflight: int,
    worker_id: str,
    started_at: datetime | None,
    *,
    reason_code: str,
) -> bool:
    """The ``fenced_out`` usage row of an attempt whose job another worker now owns, in its OWN short transaction.

    Two callers: SITE 3 (``_FenceLost`` on the done path, ``reason_code='fence_lost'``) and — OI-705 — SITE 2's
    ``rows == 0`` arm (the failure transition fenced out; ``reason_code`` = the failure's exception type). Both run
    AFTER the block that lost the fence has exited, so the write is SEQUENTIAL, never nested, and is not part of
    any fenced transition: it moves no job state, only records that THIS attempt (``job.attempts``, the count at
    this worker's claim) spent model calls that nothing else will record. The successor's claim increments
    ``attempts``, so its rows are attempt N+1. ALWAYS ``incomplete = true`` (``inflight`` never 0). Never raises;
    True = a row written.

    Two guards in the same transaction (s143-watch review MINOR-1 / MINOR-2), checked before the write:
    * ABSENT ONLY — a fenced-out row never replaces an existing row of its attempt. The writer's ON CONFLICT is an
      overwrite, so without this a done COMMIT the client saw fail (connection drop at COMMIT) would be relabelled
      fenced_out by the failure path, and an A3 requeue that reset ``attempts`` could collide with a successor.
    * JOB STILL EXISTS — a late write after a document purge (which deletes the job and its usage rows) would
      recreate a widowed row naming the purged document; with no ``km.jobs`` row nothing is written.
    """
    if usage is None or not usage.made_calls():
        return False
    try:
        with engine.begin() as conn:
            ok = conn.execute(
                _FENCED_OUT_WRITABLE_SQL, {"id": job.job_id, "attempt": job.attempts}
            ).scalar_one()
            if not ok:
                log.info(
                    "job %d attempt %d: fenced_out row NOT written (job purged or the attempt already has a row)",
                    job.job_id,
                    job.attempts,
                )
                return False
            timeline.write_job_usage(
                conn,
                usage,
                job_id=job.job_id,
                attempt=job.attempts,
                doc_id=str(job.doc_id) if job.doc_id else None,
                stage=job.stage,
                worker_id=worker_id,
                started_at=started_at,
                finished_at=datetime.now(tz=UTC),
                job_outcome="fenced_out",
                reason_code=reason_code,
                # Never 0: this row is incomplete BY CONSTRUCTION, not by observation.
                inflight=max(1, inflight),
            )
        return True
    except Exception as exc:  # noqa: BLE001 — a dying job must not raise out of its own teardown
        log.warning(
            "job %d: fenced-out usage row failed (swallowed): %s", job.job_id, exc_shape(exc)
        )
        return False


def _outage_notifier(engine: Engine, job: Job) -> Callable[[str, dict], None]:
    """``DispatchContext.on_outage`` for this job: open ``orchestrator.outage:<kind>`` (Row 3 (d))."""

    def notify(kind: str, facts: dict) -> None:
        key = _outage.outage_key(kind)
        if key is None:
            return
        _outage.write_outage_alert(
            engine,
            key,
            {
                "via": "hold",
                "job_id": job.job_id,
                "doc_id": str(job.doc_id) if job.doc_id else None,
                "stage": job.stage,
                "facts": facts,
            },
        )

    return notify


#: R-131-1 closer throttle: ``{key: monotonic time}`` of this process's last read that found the configuration key
#: NOT open — so a healthy OCR stream pays at most one alert-stream read per key per ``_CONFIG_OK_RECHECK_S``.
_CONFIG_OK_CHECKED: dict[str, float] = {}
_CONFIG_OK_RECHECK_S = 60.0


def _config_clearer(engine: Engine, job: Job) -> Callable[[str], None]:
    """``DispatchContext.on_config_ok`` for this job: close ``orchestrator.config:<fault>`` (owner R-131-1) when a door
    pass read that configuration sound, or (owner R-142-75) an identify conversion was started inside the converter's
    empty network namespace. Never raises (``DispatchContext.config_ok``'s guard and the writer's own)."""

    def ok(fault: str) -> None:
        key = _outage.config_key(fault)
        if key is None:
            return
        now = time.monotonic()
        last = _CONFIG_OK_CHECKED.get(key)
        if last is not None and now - last < _CONFIG_OK_RECHECK_S:
            return
        cleared = _outage.clear_config_alert(
            engine,
            key,
            {
                "job_id": job.job_id,
                "doc_id": str(job.doc_id) if job.doc_id else None,
                "stage": job.stage,
            },
        )
        if cleared is False:
            _CONFIG_OK_CHECKED[key] = now

    return ok


def _fail_or_retry(
    engine: Engine,
    job: Job,
    worker_id: str,
    orch: dict,
    exc: Exception,
    *,
    usage: timeline.JobUsage | None = None,
    inflight: int = 0,
    started_at: datetime | None = None,
    dispatch: DispatchParams | None = None,
    dispatch_url: str | None = None,
    journaled: bool = False,
) -> None:
    """Fenced failure transition, in three arms:

    * plan OUTAGE Row 2's FIRST arm — ``outage.classify(exc)`` is OUTAGE or TIMEOUT (R-122-8/9/21):
      queued again with attempts UNCHANGED as charged (``outage_requeues + 1``), never failed,
      ``run_after`` = now() + the r6 cadence rule (``outage.requeue_delay``: the dispatch ladder's
      first step, or ``hold_s`` for a read timeout on a LIVE engine / a ceiling-bound breach);
    * the CHARGED count (``attempts - outage_requeues``) >= max → failed(reason_code);
    * else queued with run_after = now() + backoff[charged - 1] (the ladder is indexed by the
      CHARGED count, so free cycles before the first real failure still get its first step).

    ``usage`` is the failed attempt's model-request accumulator (OI-392 SITE 2). Keyword-only with
    a default, so the one caller is the only thing that changes.

    The cadence rule's one bounded dispatcher ``/status`` read happens BEFORE the transaction (never
    an HTTP read inside the fenced block), and Row 3 (d)'s alert writer runs AFTER it committed and
    its connection went back to the pool (never two connections at once — r6 NIT-2).

    ⚠ THE FAILURE ROW IS WRITTEN ONLY WHEN ``rows == 1``. This block COMMITS even when the fenced
    UPDATE matched nothing — on ``rows == 0`` another worker owns the job. An unconditional INSERT
    INSIDE the block would therefore be the first UNFENCED write in a module whose whole contract is
    the fence, and it would record a failed / retry transition that never happened.

    OI-705 (fenced-out failure transitions): on ``rows == 0`` the attempt's model spend is recorded
    AFTER the block, in its own short transaction, as SITE 3 records a fence-lost done path — one
    ``job_outcome = 'fenced_out'`` row, ``incomplete = true``, ``reason_code`` = the failure's exception
    type (:func:`_write_fenced_out_row`). Before this the spend reached the worker log only, so the
    wake's L1 lost-work leg (``km.job_llm_usage``, outcome not done) could not see it. It writes no
    job state and no stage metric; the job stays the new owner's.
    """
    reason = type(exc).__name__
    verdict = _outage.classify(exc)
    delay: float = 0.0
    why = ""
    # OI-1345: a failure that ends after this worker was told to stop is the stop's doing (its calls
    # were cancelled, its holds woken): re-queued FREE and at once, never charged, no outage alert,
    # stamped WorkerStopping (the stage's own exception class is in the journal line before this).
    stopping = _stop.stop_requested()
    if stopping:
        verdict = _outage.Verdict.OUTAGE
        reason = _STOP_REASON
        why = "worker_stop"
    elif verdict is not _outage.Verdict.CHARGED:
        params = dispatch or load_params(None)
        engine_name = _outage.needs_engine_state(exc, verdict)
        state: dict[str, bool | None] = {}
        if engine_name is not None:
            state[engine_name] = _outage.read_engine_down(dispatch_url, engine_name)
        delay, why = _outage.requeue_delay(exc, verdict, params, lambda e: state.get(e))
    with engine.begin() as conn:
        if verdict is not _outage.Verdict.CHARGED:
            rows = conn.execute(
                _OUTAGE_REQUEUE_SQL,
                {"id": job.job_id, "worker": worker_id, "rc": reason, "delay": delay},
            ).rowcount
            outcome = "outage_requeue"
        elif job.charged >= orch["max_attempts"]:
            rows = conn.execute(
                _FAIL_SQL, {"id": job.job_id, "worker": worker_id, "rc": reason}
            ).rowcount
            outcome = "failed"
            # D-584 (lane s143-failmark): the document-level mark, in THIS fenced transaction and only when the fence
            # matched (rows == 1; on rows == 0 another worker owns the job and nothing may be written).
            if rows == 1:
                _mark_claim_stage_failed(
                    conn,
                    doc_id=job.doc_id,
                    stage=job.stage,
                    reason_code=reason,
                    job_id=job.job_id,
                    attempts=job.attempts,
                )
        else:
            backoff = orch["backoff_seconds"]
            delay = backoff[max(1, min(job.charged, len(backoff))) - 1]
            rows = conn.execute(
                _RETRY_SQL,
                {"id": job.job_id, "worker": worker_id, "rc": reason, "delay": delay},
            ).rowcount
            outcome = "retry"
        # OI-1323 (b4a): reuse ONLY after a FREE verdict. A CHARGED failure (a content or request fault: a schema-invalid
        # reply, a citation gate, a request-specific 5xx) would replay the same failing answers on every attempt where
        # today a retry resamples, so the journal is discarded in THIS transition (terminal failure included); an
        # OUTAGE / TIMEOUT / CONFIG verdict (and a worker stop) keeps it for the next claim.
        if journaled and rows == 1 and verdict is _outage.Verdict.CHARGED:
            _cj.delete_for_job(conn, job.job_id)
        if rows == 1 and usage is not None:
            timeline.write_job_usage(
                conn,
                usage,
                job_id=job.job_id,
                attempt=job.attempts,
                doc_id=str(job.doc_id) if job.doc_id else None,
                stage=job.stage,
                worker_id=worker_id,
                started_at=started_at,
                finished_at=datetime.now(tz=UTC),
                job_outcome=outcome,
                reason_code=reason,
                inflight=inflight,
            )
        # OI-605 (R-122-20): the failed attempt's outcome (a FREE requeue keyed by its verdict, so a
        # timeout is countable) and its SPEND — fenced like the usage row (rows == 1 only).
        if rows == 1 and job.doc_id is not None:
            _sm.write_stage_metrics(
                conn,
                doc_id=job.doc_id,
                stage=job.stage,
                metrics=[
                    _sm.outcome_metric(outcome, verdict=verdict.value),
                    *_sm.usage_metrics(usage),
                ],
            )
    if rows == 1 and outcome == "outage_requeue":
        log.warning(
            "job %d (stage=%s) %s failure %s re-queued FREE (attempts %d, free %d, run_after +%.0fs "
            "%s) — plan OUTAGE Row 2, R-122-8/21",
            job.job_id,
            job.stage,
            verdict.value,
            reason,
            job.attempts,
            job.outage_requeues + 1,
            delay,
            why,
        )
        key = None if stopping else _outage.alert_key_for(exc)
        if key is not None:  # Row 3 (d)'s backstop: a no-op while the key is open
            _outage.write_outage_alert(
                engine,
                key,
                {
                    "via": "outage_arm",
                    "error": reason,
                    "job_id": job.job_id,
                    "doc_id": str(job.doc_id) if job.doc_id else None,
                    "stage": job.stage,
                    # R-131-1: a configuration fault's own structured facts (the conflicting routes), when it has any
                    **(
                        {"facts": facts}
                        if isinstance(facts := getattr(exc, "facts", None), dict)
                        else {}
                    ),
                },
            )
    if rows == 0:
        if usage is not None and usage.made_calls():
            # OI-705: AFTER the block (sequential, never nested) — the spend reaches km.job_llm_usage, where the
            # wake's L1 leg reads it, instead of the worker log alone
            written = _write_fenced_out_row(
                engine, job, usage, inflight, worker_id, started_at, reason_code=reason
            )
            log.warning(
                "job %d: fenced out before the failure transition; %d model attempt(s) / "
                "%d call(s) %s (fenced_out, %s)",
                job.job_id,
                usage.n_attempts,
                usage.n_calls,
                "recorded as a fenced_out usage row"
                if written
                else "are NOT recorded (the row write failed)",
                reason,
            )
        log.warning(
            "job %d failure transition fenced out (worker %s no longer owns it)",
            job.job_id,
            worker_id,
        )


#: the lease heartbeat's statement (:func:`make_heartbeat`; the DDL worker's held-connection beat, km.pus.ddl)
HEARTBEAT_SQL = text(
    "UPDATE km.jobs SET claimed_at = now() "
    "WHERE job_id = :id AND status = 'running' AND claimed_by = :worker"
)


def make_heartbeat(
    engine: Engine, job_id: int, worker_id: str, min_interval_s: float = 60.0
) -> Callable[[], None]:
    """Heartbeat bound to a claimed job: refreshes jobs.claimed_at on its OWN short
    connection (never the stage transaction), throttled to min_interval_s."""
    last = -math.inf

    def beat() -> None:
        nonlocal last
        now = time.monotonic()
        if now - last < min_interval_s:
            return
        with engine.begin() as conn:
            conn.execute(HEARTBEAT_SQL, {"id": job_id, "worker": worker_id})
        last = now

    return beat


#: OI-1323 (b5): how often a corpus worker of a journaled stage prunes orphaned journal rows (cheap, indexed; the
#: rows of a job are normally deleted with its done / charged transition — this catches a job that left by any other
#: path: an admin cancel, a reaped-and-failed claim).
JOURNAL_PRUNE_EVERY_S = 600.0
_journal_pruned_at: dict[str, float] = {}


def _maybe_prune_journal(engine: Engine, stage: str, orch: dict, toml: object) -> None:
    """The housekeeper prune of :mod:`km.common.call_journal`: rows whose job is neither queued nor running and older
    than 2 x ``stale_running_timeout_s``. Throttled per stage; never raises."""
    try:
        if stage not in _cj.load_stages(toml if isinstance(toml, dict) else None):
            return
        now = time.monotonic()
        if now - _journal_pruned_at.get(stage, -math.inf) < JOURNAL_PRUNE_EVERY_S:
            return
        _journal_pruned_at[stage] = now
        with engine.begin() as conn:
            _cj.prune(conn, older_than_s=2.0 * float(orch["stale_running_timeout_s"]))
    except Exception as exc:  # noqa: BLE001 — a prune must never stop the worker loop
        log.warning("call journal prune (%s) failed: %s", stage, exc_shape(exc))


#: OI-1336 (c): how often an OCR worker holds the kept cut pages to their age and size bounds (the writer does it too;
#: this is what ages them out while nothing is ingested).
CUT_BODIES_PRUNE_EVERY_S = 6 * 3600.0
_cut_bodies_pruned_at: list[float] = []


def _maybe_prune_cut_bodies(stage: str, toml: object) -> None:
    """:func:`km.ingest.cut_capture.prune_kept`, throttled, from the OCR workers only (it refuses off the corpus plane
    and never raises)."""
    if stage != "ocr" or not isinstance(toml, dict):
        return
    now = time.monotonic()
    if _cut_bodies_pruned_at and now - _cut_bodies_pruned_at[0] < CUT_BODIES_PRUNE_EVERY_S:
        return
    _cut_bodies_pruned_at[:] = [now]
    from km.ingest.cut_capture import prune_kept

    prune_kept(toml)


def worker_loop(
    engine: Engine, stage: str, ctx: StageContext, *, once: bool = False, slots: int = 1
) -> None:
    """Claim-and-run loop for one stage. Runs requeue_stale at startup and every poll
    cycle; binds a per-job heartbeat; honors the steady-mode lane gate (M32).

    ``slots`` > 1 (OI-1339; km.orchestrator.worker_plan.job_slots): up to that many jobs run side by side, each on its
    own thread with its own client, context and transaction (:func:`_run_slots`)."""
    orch = _orch_cfg(ctx.config)
    # jobs.claimed_by = "<host>:<pid>:<systemd-instance-or-stage>". When systemd sets
    # KM_WORKER_INSTANCE (the km-workers@.service template exports %i), the suffix is the
    # replica-qualified instance name (e.g. "extract-11"), which is the DURABLE record of
    # which systemd replica ran the job. Since the OI-102 cut-over the instance suffix is
    # attribution-only — it no longer names which extract endpoint served the job (there is
    # no more static round-robin over [extraction].endpoints); the dispatcher arbitrates
    # engines per-request, and which engine actually produced a document's claims lives in
    # group_meta["endpoints"] / the x-km-endpoint response header (see
    # km.common.gateway_ledger.UPSTREAM_HEADERS), not in claimed_by. Fencing is
    # exact-string equality on claimed_by (claim/done/heartbeat/requeue); the ONE parser is the
    # OI-1345 dead-owner reaper (owner_gone), which reads only the "<host>:<pid>" prefix — so a
    # richer suffix is safe, but the prefix's shape is load-bearing.
    worker_id = f"{default_worker_id()}:{os.environ.get('KM_WORKER_INSTANCE') or stage}"
    if slots > 1 and not once:
        _run_slots(engine, stage, ctx, orch, worker_id, slots)
        return
    while True:
        # Plan OUTAGE Row 4: a SIGTERM decided FREE (this worker's job only HELD at an admission
        # point) lets the held job's WorkerStopping take the ordinary failure path inside run_job;
        # the loop then RETURNS -> `km worker` exits 0 (its atexit ledger flush runs). Checked
        # before every claim so a stopping worker never takes new work.
        if _stop.stop_requested():
            log.warning("worker %s: stop requested — exiting the claim loop", worker_id)
            return
        # Reap every poll cycle (pinned by the wave plan). NOTE (review T3-R5): both
        # reaper UPDATEs filter (stage, status='running') with no matching partial
        # index (jobs_pick_idx covers status='queued' only) and done rows are never
        # pruned (M34) — at bulk-campaign row counts, reap on a longer cadence than
        # poll_interval_s or add a partial running-status index via a future migration.
        with engine.begin() as conn:
            requeue_stale(conn, stage, orch["stale_running_timeout_s"], orch["max_attempts"])
        _maybe_prune_journal(engine, stage, orch, getattr(ctx.config, "toml", None))
        _maybe_prune_cut_bodies(stage, getattr(ctx.config, "toml", None))
        job: Job | None = None
        if lane_open(stage, {"orchestrator": orch}):
            with engine.begin() as conn:
                job = claim_one(conn, stage, worker_id, max_attempts=orch["max_attempts"])
        if job is not None:
            _run_claimed(engine, job, ctx, orch, worker_id)
        if once or _stop.stop_requested():
            return
        if job is None:
            # OI-1345: wakes at once on a stop (a bare sleep resumes after the handler, PEP 475)
            _stop.stop_wait(orch["poll_interval_s"])


def _run_claimed(engine: Engine, job: Job, ctx: StageContext, orch: dict, worker_id: str) -> None:
    """:func:`run_job` under the claim's own heartbeat."""
    beat = make_heartbeat(
        engine, job.job_id, worker_id, min_interval_s=orch["heartbeat_interval_s"]
    )
    run_job(engine, job, replace(ctx, heartbeat=beat, worker_id=worker_id), worker_id=worker_id)


def _run_slots(
    engine: Engine, stage: str, ctx: StageContext, orch: dict, worker_id: str, slots: int
) -> None:
    """The claim loop of a worker that runs ``slots`` jobs side by side (OI-1339).

    THIS (main) thread is the only claimer and reaper: it claims while a slot is free and otherwise waits for one, so a
    slow job never holds up the others and no job is claimed that cannot start. Every job is a whole :func:`run_job`
    on a slot thread: its fence, lease heartbeat, client, stage transaction and stop registration are its own. A stop
    ends the claiming; the jobs' calls are cancelled and they re-queue free as one job's do (km.orchestrator.stop,
    whose watchdog bounds the join below). An error that escapes run_job (its failure transition could not be written)
    ends the worker, as in the single loop, once the other jobs are over."""
    poll = orch["poll_interval_s"]
    log.info("worker %s: up to %d jobs side by side (stage=%s)", worker_id, slots, stage)
    running: set[Future[None]] = set()
    reaped_at = -math.inf
    with ThreadPoolExecutor(max_workers=slots, thread_name_prefix=f"km-{stage}") as pool:
        while not _stop.stop_requested():
            for f in [f for f in running if f.done()]:
                running.discard(f)
                f.result()
            if time.monotonic() - reaped_at >= poll:
                reaped_at = time.monotonic()
                with engine.begin() as conn:
                    requeue_stale(
                        conn, stage, orch["stale_running_timeout_s"], orch["max_attempts"]
                    )
                _maybe_prune_journal(engine, stage, orch, getattr(ctx.config, "toml", None))
                _maybe_prune_cut_bodies(stage, getattr(ctx.config, "toml", None))
            job: Job | None = None
            if len(running) < slots and lane_open(stage, {"orchestrator": orch}):
                with engine.begin() as conn:
                    job = claim_one(conn, stage, worker_id, max_attempts=orch["max_attempts"])
            if job is not None:
                running.add(pool.submit(_run_claimed, engine, job, ctx, orch, worker_id))
            elif len(running) == slots:
                wait(running, timeout=poll, return_when=FIRST_COMPLETED)
            else:
                _stop.stop_wait(poll)
        log.warning("worker %s: stop requested — exiting the claim loop", worker_id)


# ---------------------------------------------------------------------------
# observability + lane gate
# ---------------------------------------------------------------------------


def progress(conn: Connection) -> dict:
    """Per-stage job-status histogram + documents-by-status (NFR-8 / FR-I14), plus
    per-stage in-flight age (OI-54): ``running_age_s[stage]`` is the oldest running
    job's ``now() - claimed_at`` in seconds — heartbeats (make_heartbeat) refresh
    claimed_at on a healthy job every ``heartbeat_interval_s``, so this is what makes
    a job held far beyond its stage's expected duration visible to `km status`
    without reading pg_stat_activity. A new top-level key, not a new key inside
    each stage's histogram dict — callers that assert exact histogram equality
    (e.g. test_progress_histograms) stay unaffected."""
    jobs: dict[str, dict[str, int]] = {}
    for stage, status, n in conn.execute(
        text("SELECT stage, status, count(*) FROM km.jobs GROUP BY stage, status")
    ):
        jobs.setdefault(stage, {"queued": 0, "running": 0, "done": 0, "failed": 0})[status] = n
    documents = {
        status: n
        for status, n in conn.execute(
            text("SELECT status, count(*) FROM km.documents GROUP BY status")
        )
    }
    # `claimed_at IS NOT NULL` is load-bearing: a running row can carry a NULL claimed_at
    # (nothing in the schema forbids it, and fixtures that insert status='running'
    # directly do exactly that), which makes max(...) NULL for the whole stage and
    # float(None) raise — taking `km status` and `km ingest progress` down with it.
    running_age_s = {
        stage: float(age_s)
        for stage, age_s in conn.execute(
            text(
                "SELECT stage, max(EXTRACT(EPOCH FROM now() - claimed_at))"
                " FROM km.jobs WHERE status = 'running' AND claimed_at IS NOT NULL"
                " GROUP BY stage"
            )
        )
        if age_s is not None
    }
    # OI-61/OI-29: open region quarantines by code. This is the ONLY surface for an
    # OCR_RUNAWAY page loss — an aborted page is region-scoped (km.doc_regions), so no
    # doc-status counter ever moves for it and it is invisible in `documents`. A new
    # top-level key (never inside a stage histogram — test_progress_histograms asserts
    # those by exact equality). Empty dict when nothing is quarantined.
    regions = {
        code: n
        for code, n in conn.execute(
            text(
                "SELECT quarantine_code, count(*) FROM km.doc_regions"
                " WHERE status = 'quarantined' GROUP BY quarantine_code"
            )
        )
    }
    # Plan OUTAGE Row 2 (H): the operator holds (R-122-32) — a NEW top-level key, never inside a
    # stage histogram (the histogram's queued= INCLUDES held jobs; this says how many of them are).
    held = _hold.held_view(conn)
    return {
        "jobs": jobs,
        "documents": documents,
        "running_age_s": running_age_s,
        "regions": regions,
        "held": held,
    }


def _parse_hhmm(value: str) -> dtime:
    hh, mm = value.split(":")
    return dtime(int(hh), int(mm))


def lane_open(stage: str, cfg: dict, now=None) -> bool:
    """Steady mode: gated stages run only in the overnight window 20:00–07:00 (M32),
    unless the admin override `orchestrator.lane_gate_open` is true. Bulk mode and
    ungated stages are always open."""
    orch = _orch_cfg(cfg)
    if stage not in orch["gated_stages"]:
        return True
    if orch["mode"] != "steady":
        return True
    if orch["lane_gate_open"]:
        return True
    t = (now or datetime.now()).time()
    start = _parse_hhmm(orch["overnight_start"])
    end = _parse_hhmm(orch["overnight_end"])
    if start <= end:
        return start <= t < end
    return t >= start or t < end  # window wraps midnight
