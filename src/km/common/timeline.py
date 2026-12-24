"""OI-392 (W8-3 lane L) — the per-document ingestion timeline.

WHAT WAS UNANSWERABLE
=====================
"What happened to this document?" had no answer that was not a hand-join. ``km.jobs`` carries stage
timings; ``km.audit_log`` receives almost nothing from ingestion; the degradation ledger is throttled
per class; the gateway ledger is per-attempt JSONL per host with no bodies and (until this session)
no ``doc_id``; ``LLMClient.last_usage`` was read by nothing. ``km ingest progress`` is corpus-wide.

THE SHAPE: A PROJECTION PLUS ONE CARRIER
========================================
Three of the four things a timeline shows already have durable, SQL-queryable, per-document homes,
and this module READS them rather than writing a second copy — a timeline with its own quarantine
record would be a second source of truth for quarantine, which is the defect class OI-29 exists to
prevent:

* **stage transitions** — ``km.jobs`` (done rows are never pruned, M34);
* **verdicts** — ``documents.meta`` rollups, ``km.doc_regions``, ``km.degradations``, and a BOUNDED
  newest-N window of ``km.audit_log``;
* **derived artefacts** — ``km.pages``, ``km.chunks`` (counted ``NOT graphic_dropped``, OI-323).

The fourth, the **model-request census**, had no durable home at all. That is ``km.job_llm_usage``
(migration 0046) and it is the only thing this module WRITES.

WHY AN AGGREGATE PER (JOB, ATTEMPT) AND NOT PER REQUEST
=======================================================
``km.common.gateway_ledger``'s module docstring argues the shape for this system: a row per attempt
in Postgres "grows faster than every content table" on a host whose 20 GiB ceiling is PERMANENT, and
45 workers taking a pool checkout on a per-model-request path is precisely what the 116/120
connection budget forbids. Its own suggested shape is an aggregate. (A module design note, not an
owner ruling — but the argument holds on its own terms.) Per-request detail is not lost: since
session 93 the JSONL records carry ``doc_id``/``job_id``/``unit``, so ``--requests`` can drill into
them — host-local, and a LOWER BOUND until the OI-322 fix deploys.

THE ONE-TRANSACTION GUARANTEE
=============================
The write happens INSIDE the stage's existing transaction (``orchestrator.core.run_job``), under a
SAVEPOINT, so a telemetry failure degrades instead of rolling the stage back — and a failure falls
back to a MINIMAL row under a second savepoint, because a row that is simply ABSENT renders as "this
job made no model calls", which is the exact silence OI-392 exists to remove.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from km.common.logsafe import exc_shape

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.engine import Connection

logger = logging.getLogger(__name__)

__all__ = [
    "AUDIT_WINDOW_ROWS",
    "MODEL_CALLING_STAGES",
    "JobUsage",
    "TimelineConfigError",
    "TimelinePolicy",
    "TimelineRetentionPolicy",
    "build_timeline",
    "load_timeline_policy",
    "load_timeline_retention_policy",
    "prune",
    "prune_plan",
    "render_timeline",
    "write_job_usage",
    "write_minimal_usage",
]

#: The stages that CAN call the model plane. A HAND-MAINTAINED CLOSED SET, not something derived:
#: ``orchestrator.registry.HANDLERS`` maps a stage to a handler and carries no model-calling
#: attribute — whether a stage calls the plane is a property of the handler's BODY. Pinned by test
#: as a subset of ``HANDLERS.keys()`` so a typo cannot hide here, and adding a model-calling stage
#: is an edit of this set.
#:
#: Derived by reading each handler for a ``ctx.llm`` use: ocr, figure_stage, embed, extract, resolve,
#: relate (``embed_texts``), contradict (``_make_rationale``), regen_pages (``prepare_regen``).
#: NOT members: identify, parse, normalize, langdetect, chunk, cluster, advisory_sweep.
#: K3 lane L1b (lane L3a's fragment F-2; CONTRACT-K3 section 4 m-9): ``link`` asks the adjudication plane (its pair
#: packs, km.graph.link.run). NOT ``admit``: its residue's model arm is not built (lane L2's fragment), so it calls
#: nothing; it joins this set with that arm.
#:
#: ⚠ ``regen_pages`` IS a member. It is easy to assume otherwise because it dominates the job count
#: (278,575 of E-final's 285,942 jobs) and most of its jobs no-op — but it does reach ``ctx.llm``,
#: and the volume bound on ``km.job_llm_usage`` rests on the WRITE RULE (a row only when the job
#: actually made an attempt), never on stage membership.
MODEL_CALLING_STAGES: frozenset[str] = frozenset(
    {
        "ocr",
        "figure",
        "embed",
        "extract",
        "resolve",
        "relate",
        "link",
        "contradict",
        "regen_pages",
    }
)

#: The engine key used when nothing named an engine: a DARK client (no dispatcher, so no ticket and
#: no ``x-km-endpoint``) or a response that never arrived on one. It is deliberately NOT used for a
#: timeout under a slot-holding ticket — that engine IS known, from the grant, and bucketing its
#: long hold here would move slot-seconds OUT of the very engine that was saturated.
UNKNOWN_ENGINE = "unknown"

#: Prefix for an observe-mode / exempt grant, whose ``Ticket.endpoint`` is the ALIAS rather than an
#: engine (``dispatch/server.py`` returns ``{"endpoint": model}`` in observe mode, which is the whole
#: retrieval phase). Recorded distinctly so an alias can never be counted as an engine.
ALIAS_PREFIX = "alias:"


def _bump(bucket: dict[str, Any], key: str, value: float) -> None:
    bucket[key] = (bucket.get(key) or 0) + value


def _max(bucket: dict[str, Any], key: str, value: float) -> None:
    current = bucket.get(key)
    bucket[key] = value if current is None else max(current, value)


@dataclass
class JobUsage:
    """The per-JOB model-request accumulator.

    A LOCK-PROTECTED INSTANCE ATTRIBUTE of one ``LLMClient``, deliberately NOT thread-local.
    ``last_usage`` and ``last_endpoint`` are thread-local precisely because each fan-out thread reads
    its OWN last call; this is the opposite question — the SUM over the job — and a thread-local
    version would record one of extract's 16 threads and silently drop the other 15.
    """

    n_calls: int = 0
    n_attempts: int = 0
    n_retries: int = 0
    n_acquire_failed: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms_sum: float = 0.0
    latency_ms_max: float = 0.0
    dispatch_wait_ms_sum: float = 0.0
    by_model: dict[str, dict[str, Any]] = field(default_factory=dict)
    by_outcome: dict[str, int] = field(default_factory=dict)
    by_unit: dict[str, int] = field(default_factory=dict)
    by_endpoint: dict[str, dict[str, Any]] = field(default_factory=dict)
    first_call_at: float | None = None
    last_call_at: float | None = None
    bodies: list[dict[str, Any]] = field(default_factory=list)
    bodies_bytes: int = 0
    bodies_truncated: bool = False
    dropped: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # ---------------------------------------------------------------- write path (from llm.py)

    def note_replayed(self) -> None:
        """OI-1323 (b): one call answered from the job's call journal — counted APART (``by_outcome["replayed"]``),
        never as a call, an attempt or engine tokens."""
        with self._lock:
            self.by_outcome["replayed"] = self.by_outcome.get("replayed", 0) + 1

    def note_attempt(
        self,
        *,
        model: str,
        outcome: str,
        latency_ms: float,
        busy_ms: float | None,
        wait_ms: float | None,
        engine: str,
        unit: str | None,
        final: bool,
        attempt: int,
        model_id: str | None = None,
        at: float | None = None,
    ) -> None:
        """Book one transport ATTEMPT. Never raises — it is on the request path."""
        try:
            now = at if at is not None else time.time()
            with self._lock:
                self.n_attempts += 1
                if final:
                    self.n_calls += 1
                if attempt > 0:
                    self.n_retries += 1
                self.latency_ms_sum += latency_ms
                self.latency_ms_max = max(self.latency_ms_max, latency_ms)
                if wait_ms is not None:
                    self.dispatch_wait_ms_sum += wait_ms
                self.by_outcome[outcome] = self.by_outcome.get(outcome, 0) + 1
                if unit:
                    self.by_unit[unit] = self.by_unit.get(unit, 0) + 1

                alias = self.by_model.setdefault(model, {})
                _bump(alias, "n_attempts", 1)
                if final:
                    _bump(alias, "n_calls", 1)
                _bump(alias, "latency_ms_sum", latency_ms)
                _max(alias, "latency_ms_max", latency_ms)
                if model_id:
                    ids = alias.setdefault("model_ids", [])
                    if model_id not in ids:
                        ids.append(model_id)

                eng = self.by_endpoint.setdefault(engine, {})
                _bump(eng, "n_attempts", 1)
                if final:
                    _bump(eng, "n_calls", 1)
                _bump(eng, "latency_ms_sum", latency_ms)
                _max(eng, "latency_ms_max", latency_ms)
                # busy_ms is the SLOT HOLD (grant -> forward end), never latency_ms, which
                # includes the queueing wait. Absent for a dark client: there was no slot.
                _bump(eng, "busy_ms", busy_ms if busy_ms is not None else 0.0)

                self.first_call_at = now if self.first_call_at is None else self.first_call_at
                self.last_call_at = now
        except Exception as exc:  # noqa: BLE001 — telemetry must never break a model call
            logger.warning("timeline: note_attempt failed (swallowed): %s", exc_shape(exc))
            with self._lock:
                self.dropped += 1

    def note_tokens(self, *, model: str, usage: dict | None) -> None:
        """Book the ``usage`` block of one response.

        Fed where ``usage`` is actually PARSED (``_chat`` / the embeddings path), not at
        ``_record_attempt``, which by the ledger's "no bodies" rule sees headers only. Streamed
        calls never parse usage, so they are recorded TOKEN-LESS — stated rather than silently zero.
        """
        if not usage:
            return
        try:
            prompt = int(usage.get("prompt_tokens") or 0)
            completion = int(usage.get("completion_tokens") or 0)
            with self._lock:
                self.tokens_in += prompt
                self.tokens_out += completion
                alias = self.by_model.setdefault(model, {})
                _bump(alias, "tokens_in", prompt)
                _bump(alias, "tokens_out", completion)
        except Exception as exc:  # noqa: BLE001
            logger.warning("timeline: note_tokens failed (swallowed): %s", exc_shape(exc))

    def note_acquire_failed(self) -> None:
        """An ``_acquire_slot`` that RAISED. It never reaches the ledger, so it is the stated
        exclusion from ``sum(busy_ms) + dispatch_wait_ms_sum ~= sum(latency_ms_sum)`` — and it makes
        the row incomplete, because a request the system tried to make is missing from every term."""
        with self._lock:
            self.n_acquire_failed += 1

    def note_body(self, *, kind: str, text_: str, cap_bytes: int) -> None:
        """Capture one prompt/response body, capped ACROSS THE WHOLE ROW.

        Only called when ``[timeline].capture_bodies`` is true, which is false in code. Bodies are
        CORPUS CONTENT: on-network always, but they enter the nightly off-host database copy, which
        is why this is a lever and not a default.

        Controller D-1688 (owner R-141b-3, R-141b-10): a process (or request) not on the CORPUS plane captures
        NOTHING (``km.common.db.on_corpus_plane``; an unreadable plane fails closed), whatever the lever says.
        """
        try:
            from km.common.db import on_corpus_plane

            corpus = on_corpus_plane()
        except Exception:  # noqa: BLE001 — an unreadable plane is never the corpus plane
            corpus = False
        if not corpus:
            return
        with self._lock:
            if self.bodies_truncated:
                return
            payload = text_.encode("utf-8", "replace")
            room = cap_bytes - self.bodies_bytes
            if room <= 0:
                self.bodies_truncated = True
                return
            if len(payload) > room:
                payload = payload[:room]
                self.bodies_truncated = True
            self.bodies_bytes += len(payload)
            self.bodies.append({"kind": kind, "text": payload.decode("utf-8", "replace")})

    # ---------------------------------------------------------------- read path

    def made_calls(self) -> bool:
        """The WRITE RULE: a row exists iff the job made at least one attempt, or the accumulator
        knows it lost something. ``regen_pages``'s no-op jobs therefore write nothing, which is what
        bounds the table."""
        return self.n_attempts >= 1 or self.dropped > 0 or self.n_acquire_failed > 0

    def is_incomplete(self, *, inflight: int = 0) -> bool:
        return bool(self.dropped or self.n_acquire_failed or inflight)


# ===============================================================================================
# The writer. TWO savepoints, and what each one is for.
# ===============================================================================================

_INSERT_SQL = text(
    """
    INSERT INTO km.job_llm_usage (
        job_id, attempt, doc_id, stage, worker_id, started_at, finished_at,
        job_outcome, reason_code,
        n_calls, n_attempts, n_retries, n_acquire_failed,
        tokens_in, tokens_out, latency_ms_sum, latency_ms_max, dispatch_wait_ms_sum,
        by_model, by_outcome, by_unit, by_endpoint,
        first_call_at, last_call_at,
        bodies, bodies_truncated, incomplete
    ) VALUES (
        :job_id, :attempt, :doc_id, :stage, :worker_id, :started_at, :finished_at,
        :job_outcome, :reason_code,
        :n_calls, :n_attempts, :n_retries, :n_acquire_failed,
        :tokens_in, :tokens_out, :latency_ms_sum, :latency_ms_max, :dispatch_wait_ms_sum,
        CAST(:by_model AS jsonb), CAST(:by_outcome AS jsonb), CAST(:by_unit AS jsonb),
        CAST(:by_endpoint AS jsonb),
        :first_call_at, :last_call_at,
        CAST(:bodies AS jsonb), :bodies_truncated, :incomplete
    )
    ON CONFLICT (job_id, attempt) DO UPDATE SET
        doc_id = EXCLUDED.doc_id, stage = EXCLUDED.stage, worker_id = EXCLUDED.worker_id,
        started_at = EXCLUDED.started_at, finished_at = EXCLUDED.finished_at,
        job_outcome = EXCLUDED.job_outcome, reason_code = EXCLUDED.reason_code,
        n_calls = EXCLUDED.n_calls, n_attempts = EXCLUDED.n_attempts,
        n_retries = EXCLUDED.n_retries, n_acquire_failed = EXCLUDED.n_acquire_failed,
        tokens_in = EXCLUDED.tokens_in, tokens_out = EXCLUDED.tokens_out,
        latency_ms_sum = EXCLUDED.latency_ms_sum, latency_ms_max = EXCLUDED.latency_ms_max,
        dispatch_wait_ms_sum = EXCLUDED.dispatch_wait_ms_sum,
        by_model = EXCLUDED.by_model, by_outcome = EXCLUDED.by_outcome,
        by_unit = EXCLUDED.by_unit, by_endpoint = EXCLUDED.by_endpoint,
        first_call_at = EXCLUDED.first_call_at, last_call_at = EXCLUDED.last_call_at,
        bodies = EXCLUDED.bodies, bodies_truncated = EXCLUDED.bodies_truncated,
        incomplete = EXCLUDED.incomplete
    """
)

_MINIMAL_SQL = text(
    """
    INSERT INTO km.job_llm_usage (job_id, attempt, doc_id, stage, incomplete)
    VALUES (:job_id, :attempt, :doc_id, :stage, true)
    ON CONFLICT (job_id, attempt) DO UPDATE SET incomplete = true
    """
)


def _ts(epoch: float | None) -> Any:
    import datetime as _dt

    return None if epoch is None else _dt.datetime.fromtimestamp(epoch, tz=_dt.UTC)


def _params(
    usage: JobUsage,
    *,
    job_id: int,
    attempt: int,
    doc_id: str | None,
    stage: str | None,
    worker_id: str | None,
    started_at: Any,
    finished_at: Any,
    job_outcome: str,
    reason_code: str | None,
    incomplete: bool,
) -> dict[str, Any]:
    import json

    return {
        "job_id": job_id,
        "attempt": attempt,
        "doc_id": doc_id,
        "stage": stage,
        "worker_id": worker_id,
        "started_at": started_at,
        "finished_at": finished_at,
        "job_outcome": job_outcome,
        "reason_code": reason_code,
        "n_calls": usage.n_calls,
        "n_attempts": usage.n_attempts,
        "n_retries": usage.n_retries,
        "n_acquire_failed": usage.n_acquire_failed,
        "tokens_in": usage.tokens_in,
        "tokens_out": usage.tokens_out,
        "latency_ms_sum": round(usage.latency_ms_sum, 3),
        "latency_ms_max": round(usage.latency_ms_max, 3),
        "dispatch_wait_ms_sum": round(usage.dispatch_wait_ms_sum, 3),
        "by_model": json.dumps(usage.by_model),
        "by_outcome": json.dumps(usage.by_outcome),
        "by_unit": json.dumps(usage.by_unit),
        "by_endpoint": json.dumps(usage.by_endpoint),
        "first_call_at": _ts(usage.first_call_at),
        "last_call_at": _ts(usage.last_call_at),
        "bodies": json.dumps(usage.bodies) if usage.bodies else None,
        "bodies_truncated": usage.bodies_truncated,
        "incomplete": incomplete,
    }


def write_minimal_usage(
    conn: Connection,
    *,
    job_id: int,
    attempt: int,
    doc_id: str | None,
    stage: str | None,
) -> bool:
    """The DEGRADE row: identity + ``incomplete = true``, nothing else.

    This exists because an ABSENT row and "this job made no model calls" are the same thing to every
    reader — so a failed full write would render as zero, which is the silence OI-392 was opened to
    remove. Migration 0046 makes every non-PK column NULLable or NOT NULL-with-DEFAULT precisely so
    this insert cannot itself be refused by the schema.
    """
    try:
        with conn.begin_nested():
            conn.execute(
                _MINIMAL_SQL,
                {"job_id": job_id, "attempt": attempt, "doc_id": doc_id, "stage": stage},
            )
        return True
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "timeline: MINIMAL usage row failed for job %s attempt %s (swallowed): %s",
            job_id,
            attempt,
            exc_shape(exc),
        )
        return False


def write_job_usage(
    conn: Connection,
    usage: JobUsage,
    *,
    job_id: int,
    attempt: int,
    doc_id: str | None,
    stage: str | None,
    worker_id: str | None = None,
    started_at: Any = None,
    finished_at: Any = None,
    job_outcome: str = "done",
    reason_code: str | None = None,
    inflight: int = 0,
) -> bool:
    """Write one ``km.job_llm_usage`` row inside the CALLER'S transaction. Never raises.

    ⚠ The ``try``/``except`` sits OUTSIDE ``with conn.begin_nested()`` on purpose: that context
    manager rolls back to the savepoint and RE-RAISES, so catching inside it would catch nothing.

    Failure path: savepoint 1 (full row) → savepoint 2 (minimal row, ``incomplete = true``) → a
    ``meta.marker_write_failed`` ledger event. The stage's transaction survives all three, which is
    the whole point — a telemetry insert that can fail a stage is worse than no telemetry.
    """
    if not usage.made_calls():
        return False
    incomplete = usage.is_incomplete(inflight=inflight)
    try:
        # ⚠ _params() is INSIDE the try, not above it. Building the row serialises the jsonb
        # columns, and a value the encoder refuses (found by this lane's own Q3 pin-a test, which
        # injects one) would otherwise raise BEFORE the savepoint and propagate straight out of
        # here — failing the stage over telemetry, the single thing this function must never do.
        params = _params(
            usage,
            job_id=job_id,
            attempt=attempt,
            doc_id=doc_id,
            stage=stage,
            worker_id=worker_id,
            started_at=started_at,
            finished_at=finished_at,
            job_outcome=job_outcome,
            reason_code=reason_code,
            incomplete=incomplete,
        )
        with conn.begin_nested():
            conn.execute(_INSERT_SQL, params)
        return True
    except Exception as exc:  # noqa: BLE001 — a telemetry write must never fail a stage
        logger.error(
            "timeline: usage row failed for job %s attempt %s; falling back to the minimal "
            "row (swallowed): %s",
            job_id,
            attempt,
            # OI-1196 (REVIEW-PRIV2 F-4): the row's jsonb bodies can be refused, and PostgreSQL QUOTES the refused
            # JSON input in its message (22P05) whatever hide_parameters does: the class and errno only
            exc_shape(exc),
        )
    if write_minimal_usage(conn, job_id=job_id, attempt=attempt, doc_id=doc_id, stage=stage):
        return True
    _record_double_failure(job_id=job_id, attempt=attempt, stage=stage)
    return False


def _record_double_failure(*, job_id: int, attempt: int, stage: str | None) -> None:
    """Both savepoints failed. Make it DISCOVERABLE rather than journal-only.

    ``meta.marker_write_failed`` is the registered "the surface is lying to itself" class, and this
    lane puts it on ``km status``'s instrumented-events line (it was on no line at all before —
    ``shape='N'``, no probe, in no ``covers=`` tuple).
    """
    try:
        from km.common.db import get_engine
        from km.common.degradations import record

        record.record(
            "meta.marker_write_failed",
            engine=get_engine(),
            subject_type="job",
            subject_id=str(job_id),
            detail={"stage": stage, "attempt": attempt, "source": "timeline.write_job_usage"},
        )
    except Exception as exc:  # noqa: BLE001 — nothing useful is left to do
        logger.error("timeline: could not record the double write failure: %s", exc_shape(exc))


# ===============================================================================================
# The PROJECTION. Everything below READS; nothing here writes.
# ===============================================================================================

#: How many `km.audit_log` rows the timeline will look at, newest first.
#:
#: ⚠ WHY A NEWEST-N WINDOW AND NOT A DOCUMENT FILTER. `km.audit_log` has NO `doc_id` index and no
#: `ts` index — only the pkey and three action-partial indexes. An earlier draft of this module
#: proposed bounding the read "by job_id-correlated id bounds"; that mechanism DOES NOT EXIST:
#: `audit_log.id` and `jobs.job_id` are independent sequences and no ingest audit ref carries a
#: `job_id`, so the bounds could only be found by the scan the bound was meant to avoid. So the read
#: is honestly bounded instead — newest N by pkey, filtered in the projection — and the render
#: DISCLOSES "newest N audit rows only" rather than implying completeness. The document's real
#: verdict carriers are `documents.meta`, `doc_regions` and `degradations`, which ARE doc-keyed;
#: the audit band is a convenience, not the evidence. A `km.audit_log ((ref->>'doc_id'))` partial
#: index is a PROPOSAL for lane H's 0047, never built here.
AUDIT_WINDOW_ROWS = 2000

_DOC_SQL = text(
    """
    SELECT doc_id, sha256, filename, ext, source_type, authority_tier, language,
           status::text AS status, meta
      FROM km.documents
     WHERE doc_id = :doc_id
    """
)

_JOBS_SQL = text(
    """
    SELECT job_id, stage, status, attempts, outage_requeues, reason_code, claimed_by,
           started_at, finished_at, run_after
      FROM km.jobs
     WHERE doc_id = :doc_id
     ORDER BY COALESCE(started_at, run_after), job_id
    """
)

_USAGE_SQL = text(
    """
    SELECT job_id, attempt, stage, worker_id, started_at, finished_at, job_outcome, reason_code,
           n_calls, n_attempts, n_retries, n_acquire_failed, tokens_in, tokens_out,
           latency_ms_sum, latency_ms_max, dispatch_wait_ms_sum,
           by_model, by_outcome, by_unit, by_endpoint, first_call_at, last_call_at,
           bodies_truncated, incomplete
      FROM km.job_llm_usage
     WHERE doc_id = :doc_id
     ORDER BY started_at NULLS LAST, job_id, attempt
    """
)

_REGIONS_SQL = text(
    """
    SELECT region_id, quarantine_code, status, page_start, page_end
      FROM km.doc_regions
     WHERE doc_id = :doc_id
     ORDER BY region_id
     LIMIT :lim
    """
)

_DEGRADATIONS_SQL = text(
    """
    SELECT ts, class, severity, detail, dropped_since_last
      FROM km.degradations
     WHERE subject_type = 'document' AND subject_id = :doc_id_text
     ORDER BY ts DESC, id DESC
     LIMIT :lim
    """
)

_AUDIT_SQL = text(
    """
    SELECT ts, actor, action, ref
      FROM (
        SELECT ts, actor, action, ref, id
          FROM km.audit_log
         ORDER BY id DESC
         LIMIT :window
      ) recent
     WHERE ref ->> 'doc_id' = :doc_id_text
     ORDER BY ts, id
    """
)

_ARTEFACTS_SQL = text(
    """
    -- NOTE: km.pages is the SYNTHESIS page store (entity / topic pages), not a per-document page
    -- table — a document's page count is not a row count anywhere, so it is read from
    -- documents.meta by the projection rather than invented here.
    SELECT
      -- OI-323: count chunks with NOT graphic_dropped, NEVER the text predicate. A drop-marker
      -- chunk is a CANON RECORD, not a search or embed unit.
      (SELECT count(*) FROM km.chunks
        WHERE doc_id = :doc_id AND NOT graphic_dropped) AS chunks,
      (SELECT count(*) FROM km.chunks
        WHERE doc_id = :doc_id AND graphic_dropped) AS drop_markers,
      (SELECT count(*) FROM km.chunks
        WHERE doc_id = :doc_id AND NOT graphic_dropped AND embedding IS NULL) AS unembedded,
      (SELECT count(*) FROM km.chunks
        WHERE doc_id = :doc_id AND NOT retrievable) AS not_retrievable
    """
)


def build_timeline(
    conn: Connection,
    doc_id: str,
    *,
    audit_window: int = AUDIT_WINDOW_ROWS,
    limit: int = 500,
) -> dict[str, Any]:
    """The per-document timeline, as data. Read-only; every query is doc-scoped and bounded.

    OI-201 posture, per query: `documents` by pk; `jobs` via `jobs_doc_idx` (migration 0046 — the
    table had NO doc_id index before, so this read used to be a parallel seq scan of a 378,693-row
    table on a box where page cache counts against the container limit); `job_llm_usage` via
    `job_llm_usage_doc_idx`; `doc_regions`/`chunks` by doc_id; `degradations` by
    (subject_type, subject_id), LIMIT-bounded; `audit_log` a newest-N window (see
    :data:`AUDIT_WINDOW_ROWS`). Nothing touches `embedding`/`embedding_v`.
    """
    doc = conn.execute(_DOC_SQL, {"doc_id": doc_id}).mappings().one_or_none()
    if doc is None:
        raise LookupError(f"no document {doc_id}")

    jobs = [dict(r) for r in conn.execute(_JOBS_SQL, {"doc_id": doc_id}).mappings()]
    usage = [dict(r) for r in conn.execute(_USAGE_SQL, {"doc_id": doc_id}).mappings()]
    regions = [
        dict(r) for r in conn.execute(_REGIONS_SQL, {"doc_id": doc_id, "lim": limit}).mappings()
    ]
    degradations = [
        dict(r)
        for r in conn.execute(
            _DEGRADATIONS_SQL, {"doc_id_text": str(doc_id), "lim": limit}
        ).mappings()
    ]
    audit = [
        dict(r)
        for r in conn.execute(
            _AUDIT_SQL, {"doc_id_text": str(doc_id), "window": audit_window}
        ).mappings()
    ]
    artefacts = dict(conn.execute(_ARTEFACTS_SQL, {"doc_id": doc_id}).mappings().one())

    disclosures, notices = _disclosures(jobs, usage, degradations, audit, audit_window)

    return {
        "document": dict(doc),
        "jobs": jobs,
        "usage": usage,
        # ⚠ NO tuple-keyed map here. `km ingest timeline --json` does json.dumps(tl, default=str),
        # and `default=` applies to VALUES only — a tuple KEY raises TypeError. An earlier draft
        # returned {(job_id, attempt): row} and the --json test happened to seed a document with
        # no usage row, so the empty dict serialised and the crash shipped. The pairing is a
        # RENDER concern and is built in render_timeline (_usage_index) instead.
        "regions": regions,
        "degradations": degradations,
        "audit": audit,
        "audit_window": audit_window,
        "artefacts": artefacts,
        "disclosures": disclosures,
        "notices": notices,
        # `complete` means EVIDENCE-BEARING loss only — an incomplete usage row, a throttled
        # degradation write, or a recorded marker-write failure. It deliberately does NOT go false
        # on the informational lines in `notices`, which fire on almost every document (a
        # figure-less document has done `figure`/`embed` jobs with no usage row; any document with
        # an audit row gets the newest-N caveat). A flag that is false on every render is a flag
        # nobody reads — the same argument OI-29 makes about the lines themselves.
        "complete": not disclosures,
    }


def _disclosures(
    jobs: list[dict],
    usage: list[dict],
    degradations: list[dict],
    audit: list[dict],
    audit_window: int,
) -> tuple[list[str], list[str]]:
    """THE THREE LOWER-BOUND TRIGGERS. A timeline never renders an unqualified count.

    1. an `incomplete` usage row;
    2. a throttled degradation write (`dropped_since_last > 0`);
    3. **a done/failed job in a MODEL-CALLING stage with NO usage row.**

    Trigger 3 is the one an earlier draft lacked, and without it a job whose usage write failed
    renders as a job with no MODEL line — i.e. zero — which is exactly the silent degradation
    OI-392 was opened to remove.

    ⚠ Its wording carries an IRREDUCIBLE AMBIGUITY and must not overstate: a missing row means
    EITHER the stage genuinely made no call (a figure-less document, a born-digital page, a no-op
    page regen — all common) OR both savepoints failed. Saying "data was lost" on every figure-less
    document would train everyone to ignore the line within a day, which is the failure mode OI-29
    documents. So the line names both readings, and ESCALATES to naming the write failure only when
    a `meta.marker_write_failed` event is present in the window.
    """
    out: list[str] = []  # ⚠ evidence-bearing: something IS missing
    notices: list[str] = []  # ℹ informational: a bound, or an ambiguity with no evidence

    n_incomplete = sum(1 for u in usage if u.get("incomplete"))
    if n_incomplete:
        out.append(
            f"{n_incomplete} job-usage row(s) are flagged INCOMPLETE — every model count below "
            "is a LOWER BOUND, never a count"
        )

    dropped = sum(int(d.get("dropped_since_last") or 0) for d in degradations)
    if dropped:
        out.append(
            f"{dropped} degradation ledger write(s) were dropped by the per-class throttle — "
            "the verdict counts below are a LOWER BOUND"
        )

    have = {(u["job_id"], u["attempt"]) for u in usage}
    missing = [
        j
        for j in jobs
        if j["stage"] in MODEL_CALLING_STAGES
        and j["status"] in ("done", "failed")
        and (j["job_id"], j["attempts"]) not in have
    ]
    if missing:
        write_failed = any(d.get("class") == "meta.marker_write_failed" for d in degradations)
        if write_failed:
            # EVIDENCE: a recorded marker-write failure turns the ambiguity into a finding.
            out.append(
                f"{len(missing)} job(s) in model-calling stages carry NO usage row AND a "
                "meta.marker_write_failed event is present — at least one usage write was LOST"
            )
        else:
            # NO evidence of loss. This fires on nearly every document — a figure-less document
            # has a done `figure` job, a born-digital one a done `ocr` job, and almost every
            # document has no-op `regen_pages` jobs — so it is INFORMATIONAL. Raising it to a
            # warning would put a ⚠ on every render, and a warning on every render is a warning
            # nobody reads: exactly the failure mode OI-29 documents, and the reason this split
            # exists at all.
            notices.append(
                f"{len(missing)} job(s) in model-calling stages carry no usage row: either the "
                "stage made no model call (a figure-less document, a born-digital page, a no-op "
                "page regen) or the write was lost — these are indistinguishable here"
            )

    if len(audit) >= 1:
        # A stated BOUND, not a loss: informational for the same reason.
        notices.append(
            f"audit rows are the newest {audit_window} in km.audit_log, filtered to this "
            "document — older audit rows for it are NOT shown (km.audit_log has no doc_id index)"
        )
    return out, notices


def _usage_index(usage: list[dict[str, Any]]) -> dict[tuple[int, int], dict[str, Any]]:
    """(job_id, attempt) -> row, for the render's job/usage pairing.

    Built HERE and not returned by :func:`build_timeline`: a tuple-keyed dict cannot be JSON
    serialised, and the projection's return value is what ``--json`` and the admin view emit.
    """
    return {(u["job_id"], u["attempt"]): u for u in usage}


def _fmt_ms(v: Any) -> str:
    return "-" if v is None else f"{float(v):,.0f}"


def render_timeline(tl: dict[str, Any]) -> str:
    """The `km ingest timeline <doc>` text render. Shared with the golden so the CLI cannot drift.

    Order is chronological across BANDS, not within one table: a stage transition, the model spend
    that stage incurred and the verdict it produced belong next to each other — which is the join
    nobody could do by hand before.
    """
    doc = tl["document"]
    art = tl["artefacts"]
    lines: list[str] = []
    lines.append(f"Timeline — {doc['filename']}  ({doc['doc_id']})")
    lines.append(
        f"  sha256 {doc['sha256'][:16]}…   source_type {doc['source_type']}   "
        f"language {doc['language']}   status {doc['status']}"
    )
    lines.append(
        f"  chunks {art['chunks']:,} (NOT graphic_dropped)   drop markers {art['drop_markers']:,}"
        f"   unembedded {art['unembedded']:,}   not retrievable {art['not_retrievable']:,}"
    )
    lines.append("")

    usage_by_job = _usage_index(tl["usage"])
    if not tl["jobs"]:
        lines.append("  (no jobs recorded for this document)")
    for job in tl["jobs"]:
        started = job["started_at"].isoformat(timespec="seconds") if job["started_at"] else "-"
        lines.append(
            f"  {started:<26s} {job['stage']:<13s} job {job['status']}"
            f" (attempt {job['attempts']}"
            + (f", {job['reason_code']}" if job["reason_code"] else "")
            + ")"
        )
        u = usage_by_job.get((job["job_id"], job["attempts"]))
        if u is not None:
            aliases = ", ".join(sorted(u["by_model"] or {}))
            engines = ", ".join(sorted(u["by_endpoint"] or {}))
            outcomes = ", ".join(f"{k} {v}" for k, v in sorted((u["by_outcome"] or {}).items()))
            units = ", ".join(f"{k} {v}" for k, v in sorted((u["by_unit"] or {}).items()))
            busy = sum(float(e.get("busy_ms") or 0) for e in (u["by_endpoint"] or {}).values())
            lines.append(
                f"  {'':<26s} {'':<13s} MODEL  {aliases or '-'}"
                f"  {u['n_calls'] or 0} call(s) / {u['n_attempts'] or 0} attempt(s)"
                f" / {u['n_retries'] or 0} retry(ies)"
            )
            lines.append(
                f"  {'':<26s} {'':<13s}   tokens {u['tokens_in'] or 0:,} in /"
                f" {u['tokens_out'] or 0:,} out · latency max {_fmt_ms(u['latency_ms_max'])} ms"
                f" · dispatcher wait {_fmt_ms(u['dispatch_wait_ms_sum'])} ms"
            )
            lines.append(
                f"  {'':<26s} {'':<13s}   slot-seconds {busy / 1000.0:,.1f} s across"
                f" [{engines or '-'}] · outcomes {outcomes or '-'} · units {units or '-'}"
            )
            if u["incomplete"]:
                lines.append(f"  {'':<26s} {'':<13s}   ⚠ INCOMPLETE — this row is a LOWER BOUND")
        elif job["stage"] in MODEL_CALLING_STAGES and job["status"] in ("done", "failed"):
            lines.append(f"  {'':<26s} {'':<13s} MODEL  (no usage row — see the disclosures below)")

    if tl["regions"]:
        lines.append("")
        lines.append("  Region verdicts")
        for r in tl["regions"]:
            span = f"pp.{r['page_start']}-{r['page_end']}"
            if r["page_start"] is None and r["page_end"] is None:
                # OI-315: NULL bounds on a doc_regions row mean DOCUMENT scope on both sides.
                span = "document scope (both bounds NULL, OI-315)"
            lines.append(f"    {r['quarantine_code']:<22s} {r['status']:<10s} {span}")

    if tl["degradations"]:
        lines.append("")
        lines.append("  Degradation events")
        for d in tl["degradations"]:
            ts = d["ts"].isoformat(timespec="seconds") if d["ts"] else "-"
            lines.append(f"    {ts:<26s} {d['severity']:<6s} {d['class']}")

    if tl["audit"]:
        lines.append("")
        lines.append("  Audit")
        for a in tl["audit"]:
            ts = a["ts"].isoformat(timespec="seconds") if a["ts"] else "-"
            lines.append(f"    {ts:<26s} {a['actor'] or '-':<18s} {a['action']}")

    if tl["disclosures"] or tl.get("notices"):
        lines.append("")
        for d in tl["disclosures"]:
            lines.append(f"  ⚠ {d}")
        for n in tl.get("notices", []):
            lines.append(f"  ℹ {n}")
    lines.append("")
    return "\n".join(lines)


# ===============================================================================================
# Retention and the body lever. km.toml-ONLY, read off the RAW toml, code defaults OFF.
# ===============================================================================================


class TimelineConfigError(ValueError):
    """A malformed ``[timeline]`` or ``[retention].timeline_*`` policy.

    Raised at LOAD time and never silently defaulted — a retention policy that falls back to a
    default is the exact silent-degradation class this project files rows about
    (``trace_retention`` makes the same argument in the same words).
    """


#: Code defaults. Every one of them is OFF or bounded, and km.toml ships the same values, so the
#: km.toml delta is INERT: an unrestarted worker behaves identically and a restarted one reads
#: false. ⚠ `[timeline]` and `[retention]` are km.toml-ONLY: neither prefix is in
#: ``config.ADMIN_EDITABLE_PREFIXES``, so ``seed_config_table`` stamps ``admin_editable = false``
#: and ``effective_config`` (which overlays only admin-editable rows) can never overlay them — and
#: the reader below takes the RAW toml anyway, the ``semantic_producer`` insulation pattern. They
#: WILL appear in ``km.config`` as non-editable visibility rows after the next seed; expected.
CAPTURE_BODIES_DEFAULT = False
CAPTURE_BODIES_MAX_BYTES_DEFAULT = 4096
RETENTION_BATCH_DEFAULT = 1000


@dataclass(frozen=True)
class TimelinePolicy:
    """The body-capture lever. Inert unless ``capture_bodies``."""

    capture_bodies: bool = CAPTURE_BODIES_DEFAULT
    capture_bodies_max_bytes: int = CAPTURE_BODIES_MAX_BYTES_DEFAULT

    def __post_init__(self) -> None:
        if not isinstance(self.capture_bodies, bool):
            raise TimelineConfigError(
                f"timeline.capture_bodies must be a bool (got {self.capture_bodies!r})"
            )
        if not isinstance(self.capture_bodies_max_bytes, int) or isinstance(
            self.capture_bodies_max_bytes, bool
        ):
            raise TimelineConfigError(
                "timeline.capture_bodies_max_bytes must be an int "
                f"(got {self.capture_bodies_max_bytes!r})"
            )
        if self.capture_bodies_max_bytes < 1:
            raise TimelineConfigError(
                "timeline.capture_bodies_max_bytes must be >= 1 "
                f"(got {self.capture_bodies_max_bytes})"
            )


@dataclass(frozen=True)
class TimelineRetentionPolicy:
    """``km.job_llm_usage`` retention. Inert unless ``enabled``, and a no-op with no bound set.

    Enabled-but-unbounded deletes NOTHING rather than everything — the conservative direction for
    a storage guard, and the same choice ``trace_retention`` made.
    """

    enabled: bool = False
    max_age_days: int | None = None
    max_rows: int | None = None
    batch_size: int = RETENTION_BATCH_DEFAULT

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise TimelineConfigError(
                f"retention.timeline_enabled must be a bool (got {self.enabled!r})"
            )
        for name, value in (
            ("timeline_max_age_days", self.max_age_days),
            ("timeline_max_rows", self.max_rows),
        ):
            if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
                raise TimelineConfigError(f"retention.{name} must be an int (got {value!r})")
            if value is not None and value < 1:
                raise TimelineConfigError(f"retention.{name} must be >= 1 (got {value})")
        if not isinstance(self.batch_size, int) or self.batch_size < 1:
            raise TimelineConfigError(
                f"retention.timeline_batch_size must be >= 1 (got {self.batch_size})"
            )

    @property
    def bounded(self) -> bool:
        return self.max_age_days is not None or self.max_rows is not None


def load_timeline_policy(toml: dict | None) -> TimelinePolicy:
    section = (toml or {}).get("timeline") or {}
    if not isinstance(section, dict):
        raise TimelineConfigError("[timeline] must be a table")
    return TimelinePolicy(
        capture_bodies=section.get("capture_bodies", CAPTURE_BODIES_DEFAULT),
        capture_bodies_max_bytes=section.get(
            "capture_bodies_max_bytes", CAPTURE_BODIES_MAX_BYTES_DEFAULT
        ),
    )


def load_timeline_retention_policy(toml: dict | None) -> TimelineRetentionPolicy:
    section = (toml or {}).get("retention") or {}
    if not isinstance(section, dict):
        raise TimelineConfigError("[retention] must be a table")
    return TimelineRetentionPolicy(
        enabled=section.get("timeline_enabled", False),
        max_age_days=section.get("timeline_max_age_days"),
        max_rows=section.get("timeline_max_rows"),
        batch_size=section.get("timeline_batch_size", RETENTION_BATCH_DEFAULT),
    )


_PRUNE_AGE_SQL = text(
    """
    SELECT job_id, attempt FROM km.job_llm_usage
     WHERE created_at < now() - make_interval(days => :days)
     ORDER BY created_at
     LIMIT :lim
    """
)

_PRUNE_ROWS_SQL = text(
    """
    SELECT job_id, attempt FROM km.job_llm_usage
     ORDER BY created_at DESC, job_id DESC
     OFFSET :keep
     LIMIT :lim
    """
)

_DELETE_SQL = text(
    "DELETE FROM km.job_llm_usage WHERE (job_id, attempt) IN "
    "(SELECT * FROM unnest(CAST(:jobs AS bigint[]), CAST(:attempts AS smallint[])))"
)


def prune_plan(conn: Connection, policy: TimelineRetentionPolicy) -> list[tuple[int, int]]:
    """The rows :func:`prune` WOULD remove. Removes nothing.

    Single-homed with :func:`prune` on purpose: a dry run that recomputes the horizon in its own
    arithmetic is a dry run that can disagree with the act it previews.
    """
    if not policy.enabled or not policy.bounded:
        return []
    doomed: dict[tuple[int, int], None] = {}
    if policy.max_age_days is not None:
        for row in conn.execute(
            _PRUNE_AGE_SQL, {"days": policy.max_age_days, "lim": policy.batch_size}
        ):
            doomed[(int(row.job_id), int(row.attempt))] = None
    if policy.max_rows is not None:
        for row in conn.execute(
            _PRUNE_ROWS_SQL, {"keep": policy.max_rows, "lim": policy.batch_size}
        ):
            doomed[(int(row.job_id), int(row.attempt))] = None
    return list(doomed)


def prune(conn: Connection, policy: TimelineRetentionPolicy) -> int:
    """Delete what :func:`prune_plan` names. Returns rows removed."""
    doomed = prune_plan(conn, policy)
    if not doomed:
        return 0
    conn.execute(
        _DELETE_SQL,
        {"jobs": [d[0] for d in doomed], "attempts": [d[1] for d in doomed]},
    )
    return len(doomed)
