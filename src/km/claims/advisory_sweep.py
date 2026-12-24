"""advisory_sweep stage — FR-E2 retroactive degradation (Wave 4 Task 13, M20).

When ``km-eval run --write-gates`` records a strata_gates flip, it enqueues one
``advisory_sweep`` job per **extraction** stratum whose effective degradation
state crossed (see :func:`km.evalx.report.write_strata_gates`). This handler is
the *retroactive half* of M20: it flips ``claims.advisory`` + ``advisory_reason``
for the already-stored claims of that stratum, then propagates the structural
consequences.

Job shape (``doc_id`` NULL): payload
``{"source_type": s, "language": l, "failing": bool, "basis": {"f1": bool,
"modality_accuracy": bool, "marginal": bool}, "eval_run_id": id}``. The third basis key is
OI-182's ([F19], D-IMPL-240 A3): a lit->marginal crossing degrades a cell whose metric rows all
PASSED, so without it the recorded basis would read "degraded for no basis". This handler reads
``basis`` with ``.get`` and only records it, so the key is additive for every producer. ``eval_run_id`` doubles as the
M1 repeatable-enqueue nonce (Global constraint 7) — a later run with a different
run id re-enqueues legitimately; a re-drain of the SAME job is idempotent.

Optional payload key ``exclude_chunk_ids`` (same ruling, PAGE granularity: the chunks of one page of a document)
is read the same way and held out the same way; both keys may be present.
Optional payload key ``exclude_doc_ids`` (owner ruling R-143-82; ``km strata resweep``): a list of document ids
whose claims this sweep must NOT touch — they keep whatever stamp they carry. Absent = no exclusion (every
gate-write producer). A PRESENT key that is not a list of UUID strings FAILS the job (fail closed: a hold-out the
handler cannot read must never become "sweep everything").

``advisory_reason`` is a multi-source array (M20): ``born_advisory`` /
``force_accept`` / ``stratum_gate`` never clobber each other. This sweep only
adds/removes the ``'stratum_gate'`` element; ``advisory`` is kept as
``advisory_reason <> '{}'``.

Locking exemption (pinned rationale, M31): the stratum-wide claim UPDATE takes NO
per-entity advisory locks. It is a single statement touching only the two advisory
columns (never cluster/tension structure), so row-level locks suffice; the
structural consequences (re-contradiction) run later in the requeued ``contradict``
jobs, which DO take the M31 sorted per-entity locks.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Connection

from km.common.degradations.record import record
from km.orchestrator.core import Job, StageContext, StageResult, enqueue
from km.orchestrator.registry import register

logger = logging.getLogger(__name__)

#: entity_ids per requeued contradict job. Two constraints bound this:
#:   * M31 lock-bounding — keep each contradict job's sorted per-entity lock set small.
#:   * jobs_dedupe_uniq btree tuple cap (2704 bytes): enqueue() writes the FULL payload
#:     jsonb into the dedupe index, so a payload's ``entity_ids`` list of ~65+ UUIDs
#:     (~40 index bytes each) overflows the btree and the INSERT aborts the WHOLE sweep
#:     transaction — reverting the FR-E2 advisory stamping (invariant #5). 40 UUIDs
#:     (~1.6 KB serialized) stays well under both the index cap and enqueue()'s guard.
#:     The durable fix (hash-based dedupe index) is drafted in migrations/0007; this cap
#:     is the low-risk enqueue-site protection that holds regardless.
_CONTRADICT_BATCH = 40

_STRATUM_GATE = "stratum_gate"

# Failing direction: add 'stratum_gate' to claims of the stratum that lack it, set
# advisory=true. RETURNING cardinality lets us detect the advisory-boolean flip:
# a claim that gains its FIRST reason (cardinality 1 post-append) crossed
# advisory false->true; one that already carried a reason (born_advisory /
# force_accept) is unchanged in eligibility.
_FAIL_SQL = text(
    """
    UPDATE km.claims
       SET advisory_reason = array_append(advisory_reason, :reason),
           advisory = true
     WHERE source_type::text = :st AND language = :lang
       AND NOT (:reason = ANY(advisory_reason))
       AND NOT (doc_id = ANY(CAST(:excl AS uuid[])))
       AND NOT (chunk_id = ANY(CAST(:excl_chunks AS uuid[])))
    RETURNING claim_id, entity_id, cardinality(advisory_reason) AS card
    """
)

# Recover direction: remove 'stratum_gate'; advisory follows the remaining sources.
# A claim whose ONLY reason was 'stratum_gate' (cardinality 0 post-remove) crossed
# advisory true->false and re-enters the contradiction join.
_RECOVER_SQL = text(
    """
    UPDATE km.claims
       SET advisory_reason = array_remove(advisory_reason, :reason),
           advisory = (array_remove(advisory_reason, :reason) <> '{}')
     WHERE source_type::text = :st AND language = :lang
       AND :reason = ANY(advisory_reason)
       AND NOT (doc_id = ANY(CAST(:excl AS uuid[])))
       AND NOT (chunk_id = ANY(CAST(:excl_chunks AS uuid[])))
    RETURNING claim_id, entity_id, cardinality(advisory_reason) AS card
    """
)

# needs_reeval on any open/resolved tension whose poles intersect the flipped claims
# (their advisory eligibility changed — the §4.5 cascade). unnest+ANY avoids array
# operator type-inference ambiguity.
_TENSION_REEVAL_SQL = text(
    """
    UPDATE km.tensions
       SET needs_reeval = true, updated_at = now()
     WHERE EXISTS (
        SELECT 1 FROM unnest(pole_claims) pc WHERE pc = ANY(:claim_ids)
     )
    """
)


@dataclass
class SweepPrep:
    source_type: str
    language: str
    failing: bool
    eval_run_id: str | None
    basis: dict
    #: R-143-82: documents whose claims this sweep leaves untouched (canonical UUID strings, sorted)
    exclude_doc_ids: tuple[str, ...] = ()
    #: R-143-82 at page granularity: chunks whose claims this sweep leaves untouched (same form)
    exclude_chunk_ids: tuple[str, ...] = ()


def _exclusions(payload: dict, key: str = "exclude_doc_ids") -> tuple[str, ...]:
    """``payload[key]`` (``exclude_doc_ids`` / ``exclude_chunk_ids``) as canonical UUID strings, or RAISE.
    Absent = none. Fail closed: a present key the handler cannot read fails the job instead of sweeping the
    documents or pages it was meant to hold out."""
    if key not in payload:
        return ()
    raw = payload[key]
    if not isinstance(raw, list) or any(not isinstance(v, str) for v in raw):
        raise ValueError(f"advisory_sweep payload {key} must be a list of id strings")
    try:
        return tuple(sorted({str(uuid.UUID(v)) for v in raw}))
    except ValueError as exc:
        raise ValueError(f"advisory_sweep payload {key} holds a non-UUID value: {exc}") from exc


def _prepare(job: Job) -> SweepPrep:
    p = job.payload
    return SweepPrep(
        source_type=p["source_type"],
        language=p["language"],
        failing=bool(p["failing"]),
        eval_run_id=p.get("eval_run_id"),
        basis=p.get("basis", {}),
        exclude_doc_ids=_exclusions(p),
        exclude_chunk_ids=_exclusions(p, "exclude_chunk_ids"),
    )


def _batched(seq: list[str], n: int):
    for i in range(0, len(seq), n):
        yield seq[i : i + n]


def _commit(conn: Connection, job: Job, ctx: StageContext, prep: SweepPrep) -> StageResult:
    sql = _FAIL_SQL if prep.failing else _RECOVER_SQL
    # The first line keeps its literal form: tests/unit/health/test_levers.py pins `{"reason": _STRATUM_GATE` (the
    # sweep's remover binds the ONE reason it may remove).
    binds = {"reason": _STRATUM_GATE, "st": prep.source_type, "lang": prep.language}
    binds |= {"excl": list(prep.exclude_doc_ids), "excl_chunks": list(prep.exclude_chunk_ids)}
    rows = conn.execute(sql, binds).all()

    # A row "flipped" its advisory boolean iff it now sits at the boundary cardinality:
    # 1 after an append (failing), 0 after a remove (recover). Only those change a
    # claim's contradiction eligibility, so only those drive needs_reeval + requeue.
    boundary = 1 if prep.failing else 0
    flipped = [r for r in rows if r.card == boundary]
    flipped_claim_ids = [r.claim_id for r in flipped]
    flipped_entities = sorted({str(r.entity_id) for r in flipped})

    if flipped_claim_ids:
        conn.execute(_TENSION_REEVAL_SQL, {"claim_ids": flipped_claim_ids})

    requeued = 0
    for batch in _batched(flipped_entities, _CONTRADICT_BATCH):
        enqueue(
            conn,
            "contradict",
            doc_id=None,
            payload={"entity_ids": batch, "rerun": prep.eval_run_id},
        )
        requeued += 1
    # OI-1138 R-3 (lane s147-relfresh): a flip re-keys the page (the advisory tokens, OI-1090), and the page regen
    # rides the contradict jobs above (``contradict._apply``). While the tension producer is off ``enqueue`` refuses
    # them, so queue the regen of the same entities here; with it on this returns before any statement.
    from km.synth.regen_pages import enqueue_regen_pages_when_producer_off

    enqueue_regen_pages_when_producer_off(conn, flipped_entities)

    # OI-29 §2.0 MOVE: this used to be a km.audit_log row with actor='advisory_sweep'. The
    # ledger row REPLACES it — the audit write is deleted, not duplicated — because a gate flip
    # is a pure degradation event with no other consumer, so single-homing it is free and a
    # second home is a drift bug waiting to happen. `conn=` keeps the record atomic with the
    # claim UPDATE it describes: a flip that rolls back must not be in the ledger. `throttle`
    # off because a flip is rare and each one is individually meaningful — throttling would
    # lose a real crossing, which is the opposite of what the throttle is for.
    record(
        "claims.advisory_sweep_flip",
        severity="warn",
        subject_type="stratum",
        subject_id=f"{prep.source_type}/{prep.language}",
        detail={
            "source_type": prep.source_type,
            "language": prep.language,
            "failing": prep.failing,
            "basis": prep.basis,
            "eval_run_id": prep.eval_run_id,
            "claims_touched": len(rows),
            "claims_flipped": len(flipped_claim_ids),
            "contradict_jobs": requeued,
            "excluded_docs": len(prep.exclude_doc_ids),
            "excluded_chunks": len(prep.exclude_chunk_ids),
        },
        conn=conn,
        throttle=False,
    )
    logger.info(
        "advisory_sweep %s/%s failing=%s: touched=%d flipped=%d contradict_jobs=%d",
        prep.source_type,
        prep.language,
        prep.failing,
        len(rows),
        len(flipped_claim_ids),
        requeued,
    )
    return StageResult()


@register("advisory_sweep")
class AdvisorySweepHandler:
    """Two-phase advisory_sweep handler (Wave 4 Task 13)."""

    def prepare(self, job: Job, ctx: StageContext) -> SweepPrep:
        return _prepare(job)

    def commit(self, conn: Connection, job: Job, ctx: StageContext, prep: SweepPrep) -> StageResult:
        return _commit(conn, job, ctx, prep)
