"""The ``figure_text`` advisory reason, its lever and its lever-OFF RECOVER act.

Lane CODELABEL row CL-2 (session 127), plan eval/reports/session-126/plans/codelabel/PLAN.txt r2
section 3.6 + the 3.6b fold; owner ruling R-126-8 option A: "Label figure transcriptions by their
own language …, but keep the claims extracted from them not-trusted, exactly as they are today,
until there is a test that measures figure transcriptions … one new 'figure text' reason on those
claims and a setting that you alone switch off later (switching it off runs one audited,
dry-run-by-default step that clears the reason from the claims that carry it)."

Why a REASON and not strata machinery: CL-2 labels a figure transcription by its CONTENT (OI-573),
so its claims leave the 'und' stratum (fail-safe advisory) for real language cells — SUPPORTED
cells canonical by default, first-class cells whose instruments never scored a transcription.
A diagnostic is not a gate (D-IMPL-278 decision 1), so no ``km.strata_gates`` row is involved:
the reason is a plain ``advisory_reason`` element, and a cell LIGHTING cannot clear it (the
advisory sweep's recover arm removes only ``'stratum_gate'``, ``km.claims.advisory_sweep``).

The three parts:

* the FACT, recorded at extract: ``StagedClaim.figure_text`` = the claim's canonical span lies
  inside a figure-text fence of the shared scanner (:func:`figure_text_spans`,
  :func:`span_in_figure_text`) — staged in EVERY lever state, so the durable
  ``km.chunk_extractions.payload`` says what a re-resolve under either lever state needs;
* the REASON, at resolve's mint (``km.claims.resolve._commit``): appended iff the lever is on AND
  the document's source type is one of the seven of ``CLAIM_ELIGIBLE_SOURCE_TYPES`` (R-126-8's scope,
  not a trust rule) AND the staged fact is true (:func:`reason_applies`);
* the RECOVER act (:func:`plan_recover` / :func:`recover_document` / :func:`recover_figure_text`,
  CLI ``km claims recover-figure-text``): removes the element and recomputes ``advisory`` the
  advisory sweep's way; refuses to WRITE unless the lever is false (plan 3.6b MINOR-2 (i)).

The lever ``[claims].figure_text_advisory`` is km.toml-ONLY by code: the ``claims.`` prefix is in
neither ``ADMIN_EDITABLE_KEYS`` nor ``ADMIN_EDITABLE_PREFIXES`` (``km.common.config``), so no admin
PUT reaches it. STRICT bool (the ``[strata].t1_retire_on_silver`` precedent,
``km.claims.strata.t1_retire_enabled``): a quoted ``"false"`` is truthy and would silently leave
the posture lever ON, so a non-boolean raises. Code default TRUE — fail-safe, today's posture.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from km.common.config import ConfigError, cfg_value
from km.ingest import fences

logger = logging.getLogger(__name__)

#: The km.toml key, dotted.
CONFIG_KEY = "claims.figure_text_advisory"
#: Code default: ON (advisory) — the posture the store has today (R-126-8 option A).
ADVISORY_DEFAULT: bool = True
#: The ``advisory_reason`` element (``km.claims.advisory_reason`` is a free text[]).
ADVISORY_REASON = "figure_text"
#: The StagedClaim field / payload key carrying the extract-time fact.
RECORD_KEY = "figure_text"
#: One audit row per document the recover act writes.
AUDIT_ACTION = "claim.figure_text_recover"

#: Pinned copy of ``km.claims.strata.CLAIM_ELIGIBLE_SOURCE_TYPES`` is NOT kept here: the reason
#: reads that constant itself so the two can never drift (html/other exempt there and here).


def advisory_enabled(cfg: dict | None = None) -> bool:
    """Is ``[claims].figure_text_advisory`` on? ABSENT => :data:`ADVISORY_DEFAULT` (True).

    Read the RAW toml (a ``claims.`` key is never overlaid). Fail-loud on a non-boolean."""
    if cfg is None:
        from km.common.config import load_config

        cfg = load_config().toml
    value = cfg_value(cfg, CONFIG_KEY, ADVISORY_DEFAULT)
    if not isinstance(value, bool):
        raise ConfigError(
            f"{CONFIG_KEY} must be a TOML boolean, got {value!r} ({type(value).__name__}): a "
            "quoted 'false' is truthy and would silently leave the figure-text posture ON"
        )
    return value


def figure_text_spans(canon_text: str) -> list[tuple[int, int]]:
    """``[start, end)`` of every figure-text fence of the shared scanner (delimiters included)."""
    return [(f.start, f.end) for f in fences.scan_fences(canon_text) if f.kind == "figure_text"]


def span_in_figure_text(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    """The claim's canonical ``[start, end)`` lies wholly inside one figure-text fence."""
    return any(s <= start and end <= e for s, e in spans)


def reason_applies(*, enabled: bool, source_type: str, staged: dict) -> bool:
    """The mint's predicate: lever on AND claim-eligible source type AND the staged fact."""
    from km.claims.strata import CLAIM_ELIGIBLE_SOURCE_TYPES

    return (
        enabled and str(source_type) in CLAIM_ELIGIBLE_SOURCE_TYPES and bool(staged.get(RECORD_KEY))
    )


# --------------------------------------------------------------------------- the recover act


class FigureTextRecoverRefused(RuntimeError):
    """``--apply`` while ``[claims].figure_text_advisory`` is still true."""


#: The documents holding claims that carry the reason, with the would-flip count. COST (CL-2 branch
#: review r1 MINOR-6, EXPLAIN on km): a Parallel Seq Scan of km.claims — the btree partial index
#: ``claims_advisory_reason_idx`` cannot serve ``= ANY(advisory_reason)``. One scan per dry run or
#: apply, under the act's own statement_timeout; an operator act, so the cost REPORTS and never
#: blocks (R-121-10). A GIN on advisory_reason would serve it (a later item, not CL-2's).
_PLAN_SQL = text(
    """
    SELECT doc_id,
           count(*) AS carrying,
           count(*) FILTER (WHERE array_remove(advisory_reason, :reason) = '{}') AS would_flip
      FROM km.claims
     WHERE advisory AND :reason = ANY(advisory_reason)
     GROUP BY doc_id
     ORDER BY doc_id
    """
)

#: The advisory sweep's recover shape (``km.claims.advisory_sweep._RECOVER_SQL``), per document.
_RECOVER_SQL = text(
    """
    UPDATE km.claims
       SET advisory_reason = array_remove(advisory_reason, :reason),
           advisory = (array_remove(advisory_reason, :reason) <> '{}')
     WHERE doc_id = :doc AND :reason = ANY(advisory_reason)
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

#: entity_ids per requeued contradict job — the advisory sweep's bound and reason
#: (``km.claims.advisory_sweep._CONTRADICT_BATCH``: M31 lock-bounding + the dedupe btree cap).
_CONTRADICT_BATCH = 40


@dataclass
class RecoverPlan:
    documents: int = 0
    carrying: int = 0
    would_flip: int = 0
    by_doc: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class RecoverReport:
    mode: str
    lever_on: bool
    plan: RecoverPlan
    applied_documents: int = 0
    touched: int = 0
    flipped: int = 0
    tensions_reeval: int = 0
    contradict_jobs: int = 0


def plan_recover(conn: Connection) -> RecoverPlan:
    """Read-only: what the act would touch, per document."""
    plan = RecoverPlan()
    for r in conn.execute(_PLAN_SQL, {"reason": ADVISORY_REASON}).all():
        plan.by_doc.append(
            {"doc_id": str(r.doc_id), "carrying": int(r.carrying), "would_flip": int(r.would_flip)}
        )
        plan.documents += 1
        plan.carrying += int(r.carrying)
        plan.would_flip += int(r.would_flip)
    return plan


def recover_document(conn: Connection, doc_id: Any, *, actor: str, reason: str) -> dict[str, int]:
    """Remove ``'figure_text'`` from one document's claims, in the CALLER's transaction.

    Structural consequences exactly as the advisory sweep's recover direction: a claim whose
    LAST reason this was crossed advisory true->false, so the tensions whose poles hold it are
    flagged ``needs_reeval`` (never deleted) and its entities' contradiction is requeued. One
    ``claim.figure_text_recover`` audit row per document."""
    from km.orchestrator.core import enqueue

    rows = conn.execute(_RECOVER_SQL, {"reason": ADVISORY_REASON, "doc": doc_id}).all()
    flipped = [r for r in rows if r.card == 0]
    flipped_ids = [r.claim_id for r in flipped]
    reeval = 0
    if flipped_ids:
        reeval = len(conn.execute(_TENSION_REEVAL_SQL, {"claim_ids": flipped_ids}).all())
    entities = sorted({str(r.entity_id) for r in flipped})
    jobs = 0
    for i in range(0, len(entities), _CONTRADICT_BATCH):
        enqueue(
            conn,
            "contradict",
            doc_id=None,
            payload={
                "entity_ids": entities[i : i + _CONTRADICT_BATCH],
                "rerun": f"figure_text_recover:{doc_id}",
            },
        )
        jobs += 1
    # OI-1138 R-3 (lane s147-relfresh): the flip re-keys the page; with the tension producer off the contradict
    # enqueue above is refused and with it the page regen its ``_apply`` would queue, so queue that regen here. With
    # the producer on this returns before any statement.
    from km.synth.regen_pages import enqueue_regen_pages_when_producer_off

    enqueue_regen_pages_when_producer_off(conn, entities)
    ref = {
        "doc_id": str(doc_id),
        "reason": reason,
        "lever": CONFIG_KEY,
        "claims_touched": len(rows),
        "claims_flipped": len(flipped_ids),
        "tensions_needs_reeval": reeval,
        "contradict_jobs": jobs,
    }
    conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref) "
            "VALUES (:actor, :action, CAST(:ref AS jsonb))"
        ),
        {"actor": actor, "action": AUDIT_ACTION, "ref": json.dumps(ref)},
    )
    return {
        "touched": len(rows),
        "flipped": len(flipped_ids),
        "tensions_reeval": reeval,
        "contradict_jobs": jobs,
    }


def recover_figure_text(
    engine: Engine,
    *,
    apply: bool,
    actor: str,
    reason: str,
    cfg: dict | None = None,
    statement_timeout: str = "120s",
) -> RecoverReport:
    """The audited, dry-run-by-default act (plan 3.6b MINOR-2 (i)).

    Dry run: counts only, in a READ ONLY transaction, in EITHER lever state (so the owner can size
    the step before switching). ``apply``: refuses with :class:`FigureTextRecoverRefused` while the
    lever is on — nothing is written — else ONE transaction per document."""
    lever_on = advisory_enabled(cfg)
    if apply and lever_on:
        raise FigureTextRecoverRefused(
            f"--apply refused: {CONFIG_KEY} is true. Clearing the 'figure_text' reason is the "
            "lever-OFF half of R-126-8 option A: set the key false in km.toml (an owner act, with "
            "the full worker restart) and re-run; drop --apply for the dry run."
        )
    with engine.connect() as conn:
        # The first statement of the autobegun transaction: the plan read is READ ONLY.
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(
            text("SELECT set_config('statement_timeout', :t, true)"), {"t": statement_timeout}
        )
        plan = plan_recover(conn)
        conn.rollback()
    report = RecoverReport(mode="apply" if apply else "dry-run", lever_on=lever_on, plan=plan)
    if not apply:
        return report
    for row in plan.by_doc:
        with engine.begin() as conn:
            conn.execute(
                text("SELECT set_config('statement_timeout', :t, true)"), {"t": statement_timeout}
            )
            got = recover_document(conn, row["doc_id"], actor=actor, reason=reason)
        report.applied_documents += 1
        report.touched += got["touched"]
        report.flipped += got["flipped"]
        report.tensions_reeval += got["tensions_reeval"]
        report.contradict_jobs += got["contradict_jobs"]
    logger.info(
        "figure_text recover: documents=%d touched=%d flipped=%d",
        report.applied_documents,
        report.touched,
        report.flipped,
    )
    return report
