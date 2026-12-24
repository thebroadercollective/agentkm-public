"""R-131-18 — the residual judge's RESCUES: their durable tag, their per-document record and their AUDITED REVERT.

Owner ruling R-131-18 (eval/reports/session-131/owner-rulings.txt): the OI-603 residual judge runs ON, its rescues
FULLY TRUSTED (normal standing, not advisory), under an owner override of the CARD_PASSED refusal
(``[extraction].support_judge_owner_override``, :mod:`km.claims.support_judge`); it is validated on the post-Wave-9
re-ingest with claim capture on, and a NEGATIVE reading disables it and runs the revert below. The ruling's condition:
"an audited, dry-run-default revert command ... exists BEFORE the lever is flipped".

THE TAG. A claim stored through a judge rescue carries ``km.claims.support -> 'judge' ->> 'acted' = 'true'`` (the v2
support record, migration 0056) — :data:`RESCUE_PREDICATE_SQL`, served by the partial index
``claims_judge_rescue_idx`` (migration 0057). The judge record beside it names the verdict (``verdict_id``), the model
alias, the gateway-ledger unit of the call, the override and ``card_passed``.

THE RECORD. ``resolve._commit`` writes ONE ``claim.judge_rescue`` audit row per resolved document that MINTED at least one
rescue, in the same transaction (:func:`audit_ref`) — the "workers execute the code they LOADED" marker of the flip.

THE REVERT (:func:`run_act`; CLI ``km claims revert-judge-rescues``). Dry-run by default (READ ONLY: the rescued claims,
by document, and what each mode would do). ``--apply`` REFUSES while ``[extraction].support_judge`` is ``accept`` (new
mints would keep rescuing while old ones were reverted — disable the judge first, owner act) and without ``--reason``.
Two modes:

* ``advisory`` — stamp :data:`ADVISORY_REASON` on every rescued claim not already carrying it (the advisory sweep's
  failing shape: ``array_append`` + ``advisory = true``); a claim that crossed the advisory boolean flags the tensions
  whose poles hold it ``needs_reeval`` (never a delete) and requeues contradict for its entities. Re-running it is a
  no-op (idempotent).
* ``remove`` — tear the rescued claims down (:func:`km.claims.reextract.teardown_claims`: the region-unaccept /
  re-extract teardown body at CLAIM scope — tensions flagged ``needs_reeval``, NEVER deleted; inbound human
  supersessions filed as orphan review items; clusters recomputed; pages regenerated) and requeue contradict for the
  entities that lost claims. REFUSES a document while any of its jobs is queued or running (the pipeline could re-mint
  into it). Re-running it finds nothing left (idempotent). ⚠ NOT TERMINAL against a resolve re-run from the STAGED
  payload (review r1 MINOR-4): the teardown keeps ``km.chunk_extractions`` (other claims of the chunk stand on it), and
  that payload still holds the rescued claim WITH its tag, so a resolve of the document without a re-extract (a resolve
  retry) re-mints it and writes a new ``claim.judge_rescue`` row. The tag keeps it findable and the revert re-runnable;
  the ORDER that keeps it closed is: disable the judge FIRST (the act refuses ``--apply`` while it accepts), then revert,
  then re-extract (not re-resolve) any document that must be re-run.

ONE ``claim.judge_rescue_revert`` audit row per document per apply — the REVERT LEDGER: the mode, the claim ids, each
claim's prior ``advisory`` / ``advisory_reason`` and verdict id, and the cascade counts. Never a tension delete.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

logger = logging.getLogger(__name__)

#: One row per resolved document that minted >= 1 judge rescue (resolve._commit).
AUDIT_ACTION = "claim.judge_rescue"
#: One row per document per revert apply (the revert ledger).
REVERT_ACTION = "claim.judge_rescue_revert"
#: The ``advisory_reason`` element the advisory revert stamps (``km.claims.advisory_reason`` is a free text[]).
ADVISORY_REASON = "judge_revert"
#: The revert modes.
MODES = ("advisory", "remove")
#: The durable tag, as SQL (the partial index ``claims_judge_rescue_idx``'s predicate, byte for byte).
RESCUE_PREDICATE_SQL = "(support #>> '{judge,acted}') = 'true'"
#: The audit row's claim-id list is bounded (a document can carry many rescues); the count is always exact.
AUDIT_ID_CAP = 500
#: entity_ids per requeued contradict job (the advisory sweep's bound).
_CONTRADICT_BATCH = 40
_IN_FLIGHT = ("queued", "running")


class JudgeRevertRefused(RuntimeError):
    """The revert cannot run as asked (lever on, no reason, a document's pipeline in flight); nothing was written."""


# --------------------------------------------------------------------------------------- the mint side
def is_rescue(support: Any) -> bool:
    """Does a staged / stored support record carry the judge-rescue tag (the judge ACTED on it)?"""
    if not isinstance(support, Mapping):
        return False
    j = support.get("judge")
    return isinstance(j, Mapping) and j.get("acted") is True


def rescue_entry(claim_id: str, support: Mapping | None) -> dict:
    """The per-claim entry of the document's ``claim.judge_rescue`` row (review r1 MAJOR-1: the ruling, the alias and
    the judge version ride EVERY entry, so the row stays a complete record after a ``--remove`` deletes the claim)."""
    j = (support or {}).get("judge") or {}
    return {
        "claim_id": str(claim_id),
        "verdict_id": j.get("verdict_id"),
        "from": j.get("from"),
        "anchor": j.get("anchor"),
        "override": j.get("override"),
        "model": j.get("model"),
        "judge_version": j.get("version"),
        "job_id": j.get("job_id"),
        "request_unit": j.get("request_unit"),
    }


def audit_ref(*, doc_id: Any, rv: str | None, entries: Sequence[Mapping]) -> dict:
    """The ONE ``claim.judge_rescue`` row of a resolved document: the exact count, the bounded entries, and the DISTINCT
    overrides / model aliases / judge versions the rescues were minted under (review r1 MAJOR-1 — normally one of each;
    a list, so a mixed document is never flattened to its first entry)."""

    def distinct(key: str) -> list:
        return sorted({e.get(key) for e in entries}, key=lambda v: (v is None, str(v)))

    return {
        "doc_id": str(doc_id),
        "resolver_version": rv,
        "rescued": len(entries),
        "overrides": distinct("override"),
        "models": distinct("model"),
        "judge_versions": distinct("judge_version"),
        "claims": [dict(e) for e in entries[:AUDIT_ID_CAP]],
        "claims_truncated": max(0, len(entries) - AUDIT_ID_CAP),
    }


# --------------------------------------------------------------------------------------- the revert
_PLAN_SQL = text(
    "SELECT claim_id, doc_id::text AS doc_id, entity_id, advisory, advisory_reason,"
    "       support #>> '{judge,verdict_id}' AS verdict_id, support #>> '{judge,override}' AS override,"
    "       support #>> '{judge,model}' AS model, support #>> '{judge,version}' AS judge_version"
    f"  FROM km.claims WHERE {RESCUE_PREDICATE_SQL}"
    "   AND (CAST(:doc AS uuid) IS NULL OR doc_id = CAST(:doc AS uuid))"
    " ORDER BY doc_id, claim_id"
)
_JOBS_SQL = text(
    "SELECT stage, count(*) FROM km.jobs WHERE doc_id = CAST(:d AS uuid) AND status = ANY(CAST(:st AS text[]))"
    " GROUP BY stage ORDER BY stage"
)
_STAMP_SQL = text(
    """
    UPDATE km.claims
       SET advisory_reason = array_append(advisory_reason, :reason),
           advisory = true
     WHERE claim_id = ANY(CAST(:ids AS text[]))
       AND NOT (:reason = ANY(advisory_reason))
    RETURNING claim_id, entity_id, cardinality(advisory_reason) AS card
    """
)
_TENSION_REEVAL_SQL = text(
    """
    UPDATE km.tensions
       SET needs_reeval = true, updated_at = now()
     WHERE EXISTS (SELECT 1 FROM unnest(pole_claims) pc WHERE pc = ANY(:claim_ids))
    RETURNING tension_id
    """
)


@dataclass
class DocPlan:
    doc_id: str
    claims: list[dict]
    jobs_in_flight: dict[str, int] = field(default_factory=dict)

    @property
    def to_stamp(self) -> list[str]:
        return [
            c["claim_id"]
            for c in self.claims
            if ADVISORY_REASON not in (c["advisory_reason"] or [])
        ]


@dataclass
class ActReport:
    mode: str
    applied: bool
    judge_mode: str
    by_doc: list[DocPlan]
    documents_applied: int = 0
    claims_stamped: int = 0
    claims_flipped: int = 0
    claims_removed: int = 0
    tensions_reeval: int = 0
    contradict_jobs: int = 0
    pointers_orphaned: int = 0
    refused_documents: list[str] = field(default_factory=list)

    @property
    def rescued(self) -> int:
        return sum(len(d.claims) for d in self.by_doc)


def plan(conn: Connection, *, doc_id: str | None = None) -> list[DocPlan]:
    """The rescued claims, grouped by document (index-backed by ``claims_judge_rescue_idx``), with each document's
    queued / running jobs."""
    by: dict[str, list[dict]] = {}
    for r in conn.execute(_PLAN_SQL, {"doc": doc_id}).mappings():
        by.setdefault(r["doc_id"], []).append(
            {
                "claim_id": str(r["claim_id"]),
                "entity_id": str(r["entity_id"]),
                "advisory": bool(r["advisory"]),
                "advisory_reason": list(r["advisory_reason"] or []),
                "verdict_id": r["verdict_id"],
                "override": r["override"],
                "model": r["model"],
                "judge_version": r["judge_version"],
            }
        )
    out = []
    for d, claims in by.items():
        jobs = {s: int(n) for s, n in conn.execute(_JOBS_SQL, {"d": d, "st": list(_IN_FLIGHT)})}
        out.append(DocPlan(d, claims, jobs))
    return out


def _requeue_contradict(conn: Connection, entities: Sequence[str], rerun: str) -> int:
    from km.orchestrator.core import enqueue

    ents = sorted(set(entities))
    jobs = 0
    for i in range(0, len(ents), _CONTRADICT_BATCH):
        enqueue(
            conn,
            "contradict",
            doc_id=None,
            payload={"entity_ids": ents[i : i + _CONTRADICT_BATCH], "rerun": rerun},
        )
        jobs += 1
    return jobs


def _ledger(dp: DocPlan) -> list[dict]:
    return [
        {
            "claim_id": c["claim_id"],
            "verdict_id": c["verdict_id"],
            "override": c["override"],
            "model": c["model"],
            "judge_version": c["judge_version"],
            "prior_advisory": c["advisory"],
            "prior_advisory_reason": c["advisory_reason"],
        }
        for c in dp.claims
    ]


def _audit(conn: Connection, actor: str, ref: dict) -> int:
    return conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"
        ),
        {"a": actor, "ac": REVERT_ACTION, "r": json.dumps(ref, default=str)},
    ).scalar_one()


def advisory_document(conn: Connection, dp: DocPlan, *, actor: str, reason: str) -> dict[str, int]:
    """Stamp :data:`ADVISORY_REASON` on one document's rescued claims, in the CALLER's transaction."""
    ids = dp.to_stamp
    rows = conn.execute(_STAMP_SQL, {"reason": ADVISORY_REASON, "ids": ids}).all() if ids else []
    flipped = [
        r for r in rows if r.card == 1
    ]  # the stamp is the ONLY reason: the claim just turned advisory
    fids = [r.claim_id for r in flipped]
    reeval = len(conn.execute(_TENSION_REEVAL_SQL, {"claim_ids": fids}).all()) if fids else 0
    jobs = _requeue_contradict(
        conn, [str(r.entity_id) for r in flipped], f"judge_revert:{dp.doc_id}"
    )
    # OI-1138 R-3 (lane s147-relfresh): the stamp re-keys the page; with the tension producer off the contradict
    # enqueue above is refused and with it the page regen its ``_apply`` would queue, so queue that regen here. Here,
    # not in ``_requeue_contradict``: ``remove_document`` shares that wrapper and regens through ``teardown_claims``.
    # With the producer on this returns before any statement.
    from km.synth.regen_pages import enqueue_regen_pages_when_producer_off

    enqueue_regen_pages_when_producer_off(conn, [str(r.entity_id) for r in flipped])
    _audit(
        conn,
        actor,
        {
            "doc_id": dp.doc_id,
            "mode": "advisory",
            "reason": reason,
            "advisory_reason": ADVISORY_REASON,
            "rescued": len(dp.claims),
            "claims_stamped": len(rows),
            "claims_flipped": len(flipped),
            "ledger": _ledger(dp),
            "tensions_needs_reeval": reeval,
            "contradict_jobs": jobs,
        },
    )
    return {
        "stamped": len(rows),
        "flipped": len(flipped),
        "reeval": reeval,
        "jobs": jobs,
        "removed": 0,
        "orphaned": 0,
    }


def remove_document(conn: Connection, dp: DocPlan, *, actor: str, reason: str) -> dict[str, int]:
    """Tear down one document's rescued claims, in the CALLER's transaction. Refuses while its pipeline is in flight
    (re-checked here, inside the transaction that writes)."""
    from km.claims.reextract import teardown_claims

    jobs_now = {
        s: int(n) for s, n in conn.execute(_JOBS_SQL, {"d": dp.doc_id, "st": list(_IN_FLIGHT)})
    }
    if jobs_now:
        shown = ", ".join(f"{s}={n}" for s, n in sorted(jobs_now.items()))
        raise JudgeRevertRefused(
            f"document {dp.doc_id}: the pipeline is in flight ({shown} queued/running); remove its rescues once its "
            "jobs are idle"
        )
    # the TENSIONS of the claims about to go: flagged by teardown_claims (needs_reeval), counted here first
    ids = [c["claim_id"] for c in dp.claims]
    td = teardown_claims(conn, uuid.UUID(dp.doc_id), ids, actor=actor, via=REVERT_ACTION)
    reeval = len(
        conn.execute(
            text("SELECT 1 FROM km.tensions WHERE needs_reeval AND pole_claims && :d"), {"d": ids}
        ).all()
    )
    jobs = _requeue_contradict(conn, td["entities"], f"judge_revert:{dp.doc_id}")
    _audit(
        conn,
        actor,
        {
            "doc_id": dp.doc_id,
            "mode": "remove",
            "reason": reason,
            "rescued": len(dp.claims),
            "claims_removed": td["claims_deleted"],
            "ledger": _ledger(dp),
            "pointers_orphaned": td["pointers_orphaned"],
            "tensions_needs_reeval": reeval,
            "regen_jobs": td["regen_jobs"],
            "contradict_jobs": jobs,
        },
    )
    return {
        "stamped": 0,
        "flipped": 0,
        "reeval": reeval,
        "jobs": jobs,
        "removed": td["claims_deleted"],
        "orphaned": td["pointers_orphaned"],
    }


def run_act(
    engine: Engine,
    *,
    mode: str,
    apply: bool,
    actor: str,
    reason: str,
    judge_mode: str,
    doc_id: str | None = None,
    statement_timeout: str = "120s",
) -> ActReport:
    """The audited, dry-run-by-default revert. ``mode``: advisory | remove. ``judge_mode`` is the caller's reading of
    ``[extraction].support_judge``; ``apply`` refuses while it is ``accept``. One transaction per document."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
    if apply and judge_mode == "accept":
        raise JudgeRevertRefused(
            "--apply refused: [extraction].support_judge is 'accept' — new mints would keep rescuing while old ones "
            "are reverted. Set it 'off' (owner act, full worker restart) first; drop --apply for the dry run."
        )
    if apply and not reason.strip():
        raise JudgeRevertRefused(
            "--apply needs --reason (it is recorded on every revert-ledger row)"
        )
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(
            text("SELECT set_config('statement_timeout', :t, true)"), {"t": statement_timeout}
        )
        docs = plan(conn, doc_id=doc_id)
        conn.rollback()
    rep = ActReport(mode=mode, applied=apply, judge_mode=judge_mode, by_doc=docs)
    if not apply:
        return rep
    for dp in docs:
        if mode == "advisory" and not dp.to_stamp:
            continue  # idempotent: nothing left to stamp
        try:
            with engine.begin() as conn:
                conn.execute(
                    text("SELECT set_config('statement_timeout', :t, true)"),
                    {"t": statement_timeout},
                )
                got = (
                    advisory_document(conn, dp, actor=actor, reason=reason)
                    if mode == "advisory"
                    else remove_document(conn, dp, actor=actor, reason=reason)
                )
        except JudgeRevertRefused as exc:
            logger.warning("judge revert: %s", exc)
            rep.refused_documents.append(dp.doc_id)
            continue
        rep.documents_applied += 1
        rep.claims_stamped += got["stamped"]
        rep.claims_flipped += got["flipped"]
        rep.claims_removed += got["removed"]
        rep.tensions_reeval += got["reeval"]
        rep.contradict_jobs += got["jobs"]
        rep.pointers_orphaned += got["orphaned"]
    return rep
