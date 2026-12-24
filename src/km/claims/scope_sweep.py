"""OI-332 — the disposition campaign for the same-document ``scope_mismatch`` explosion.

The producer fix (:mod:`km.claims.contradict`, ``[contradiction]
same_document_scope_mismatch_suppression``) stops MINTING these rows. It does nothing about the
ones already in ``km.tensions``. This module disposes of them.

**Contract row 14 governs: a tension is NEVER deleted.** ``dismissed_spurious = true`` is the
compliant path, and it is deliberately separate from the lifecycle ``status``, which this sweep
never advances. Every clause below is copied from the OI-147 T5 sweep
(:func:`km.claims.renorm.sweep_interval_tensions`) because that contract was already correct:

* **Keyed on the SAME predicate as the producer guard — MEMBER-level, not pole-level.** A
  campaign that dismisses a row the fixed producer would still mint leaves the store in a state
  the running engine disagrees with, and the re-enqueue does NOT undo it (``ON CONFLICT DO
  UPDATE`` never clears ``dismissed_spurious``). So the predicate is exactly
  ``contradict._single_document_pair`` restricted to ``ttype = 'scope_mismatch'``: both pole
  claims in one document AND neither pole's CLUSTER carrying a member elsewhere. The second half
  is :data:`_CLUSTER_ELSEWHERE_SQL`; without it this sweep would have dismissed 489 live rows
  the engine still asserts.
* **The halt gate is absolute** — :data:`km.claims.renorm.HALT_PREDICATE_SQL`, the same bytes.
  If ANY candidate carries user visibility, an existing dismissal, an adjudicated status, or any
  non-``system:%`` audit-actor touch, the whole sweep writes NOTHING and the matches go to the
  owner. Its basis is OI-147 T5 and contract row 14 — *a human has adjudicated a tension in this
  set, so the machine stops* — and it stands on that alone. It is **not** D-IMPL-131, which
  governs machine-ACCEPT campaigns on the entity-merge plane (and which the session-81 owner
  ruling scopes to PRODUCTION); the §G.9 relight and its QA sitting touched ``entity_merge``
  review items, not tensions. Measured on live `km` 2026-09-11: 0 of 11,411 ``scope_mismatch``
  rows match any halt arm, and the store carries 0 human ``tension.*`` audit rows — so the gate
  is a standing guard here, not an expected outcome.
* **Dry-run by default.** ``--apply`` is an owner act and is not authorised by this module.
* **Not idempotent, on purpose.** ``dismissed_spurious = true`` is itself a halt arm, so a
  second run over an applied corpus HALTS on its own prior dismissals. That is the safe
  direction and never a reason to loosen the predicate.

A separate ``--reenqueue-plan`` mode lists the documents a contradict re-run would touch. It
plans only; enqueuing is the owner's act (and the re-run is additive — dedupe keys are stable).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

from sqlalchemy import text

# `_sql_literal` is imported rather than re-implemented on purpose: two spellings of SQL
# literal escaping in one codebase is one spelling too many, and the revert ledger is the
# place that would bite. `HALT_PREDICATE_SQL` must be the SAME BYTES as OI-147's gate.
from km.claims.renorm import HALT_PREDICATE_SQL, _sql_literal

log = logging.getLogger(__name__)

__all__ = [
    "SCOPE_SWEEP_ACTOR",
    "ScopeSweepHalted",
    "ScopeSweepReport",
    "reenqueue_plan",
    "sweep_scope_explosion",
]

#: Every write this module makes carries it. ``km.reports.precision`` filters machine
#: dismissals on the ``system:`` prefix, so the prefix is load-bearing, not decoration.
SCOPE_SWEEP_ACTOR = "system:oi332-scope-sweep"

#: The dismissal rationale. It states the MECHANISM, because a human re-adjudicating this node
#: reads this text as evidence — and overclaiming ("these poles agree") would be false: the
#: poles were never compared on value at all, which is the whole point.
DISMISSAL_RATIONALE = (
    "OI-332: both poles are claims of the SAME (entity, attribute) in the SAME source "
    "document — and neither pole's cluster is sighted in any other document, so nothing "
    "corroborates the pair from outside it — and the engine classified them "
    "`scope_mismatch`, a verdict reached BEFORE any "
    "value comparison, meaning 'not comparable', never 'they disagree'. Within one document "
    "that incomparability is the author's own sectioning of a SET (an enumeration listed under "
    "headings), flattened by the extractor into one claim per element and paired C(n,2) by the "
    "producer. The fixed producer no longer mints this shape "
    "([contradiction] same_document_scope_mismatch_suppression). Machine dismissal by "
    + SCOPE_SWEEP_ACTOR
    + " — the node is PRESERVED, reversible, and carries no supersession (M30 / invariant 3)."
)


class ScopeSweepHalted(RuntimeError):
    """Raised by :func:`sweep_scope_explosion` in apply mode when the halt gate fires.

    Carries the report so a caller renders the SAME halt block, and exits with the SAME
    code, whether the gate fired in dry-run or under ``--apply`` (the OI-147 lesson: a halt
    that means one thing at exit 3 and another at exit 1 is a halt an operator misreads).
    """

    def __init__(self, message: str, report: ScopeSweepReport | None = None):
        super().__init__(message)
        self.report = report


_AUDIT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb))"
)

#: Candidates are keyset-walked by ``tension_id`` and pre-filtered to ``scope_mismatch`` in SQL;
#: the same-document test is then taken over the poles' ``doc_id`` (the producer's own rule).
_TENSION_PAGE_SQL = text(
    "SELECT t.tension_id, t.ttype, t.status, t.pole_claims, t.impact,"
    "       t.resolution_rationale, t.updated_at,"
    f"       {HALT_PREDICATE_SQL} AS halt"
    "  FROM km.tensions t"
    " WHERE t.ttype = 'scope_mismatch' AND t.tension_id > :after"
    # K3 lane L5: what the conflict plane settled, or retracted, is not a sweep's to dismiss
    " AND t.machine_act_id IS NULL"
    " ORDER BY t.tension_id"
    " LIMIT :limit"
)

_POLE_SQL = text(
    "SELECT c.claim_id, c.doc_id::text AS doc_id, c.entity_id::text AS entity_id,"
    "       c.attribute_id::text AS attribute_id, c.cluster_id::text AS cluster_id"
    "  FROM km.claims c WHERE c.claim_id = ANY(:ids)"
)

#: ⚠ THE PREDICATE, part two — and the whole of review r1's MAJOR-1.
#:
#: The producer's guard is MEMBER-level: `contradict._single_document_pair` suppresses only when
#: every MEMBER of both clusters lives in one document, because a cluster sighted in a second
#: document carries independent corroboration (the OI-109 rule). Comparing the two POLE claims'
#: `doc_id` is a WEAKER test, and the difference is not academic: measured on live `km`
#: 2026-09-11, 489 of 10,703 pole-same-document `scope_mismatch` rows (4.6 %) have a cluster
#: member elsewhere. A pole-level sweep would dismiss all 489 — rows the FIXED producer still
#: mints — and `_UPSERT_TENSION_SQL`'s `ON CONFLICT DO UPDATE` never clears
#: `dismissed_spurious`, so the re-enqueue would not undo it: 489 tensions the engine still
#: asserts, hidden from the admin inbox forever, carrying a rationale that is false for them.
#:
#: One bounded existence check per pole closes it. `km.claims (cluster_id)` is indexed
#: (`claims_cluster_idx`, migration 0001), the probe is `LIMIT 1`, and a NULL `cluster_id`
#: cannot be corroborated by anything, so it answers false.
_CLUSTER_ELSEWHERE_SQL = text(
    "SELECT 1 FROM km.claims m"
    " WHERE m.cluster_id = CAST(:cid AS uuid) AND m.doc_id <> CAST(:doc AS uuid) LIMIT 1"
)

_DISMISS_SQL = text(
    "UPDATE km.tensions"
    "   SET dismissed_spurious = true,"
    "       updated_at = now(),"
    "       resolution_rationale = COALESCE(resolution_rationale, :rat)"
    " WHERE tension_id = :t AND dismissed_spurious = false"
)


def _revert_statement(entry: dict) -> str:
    """Restore the tension BYTE-EXACTLY — the dismissal flag AND the two columns
    ``_DISMISS_SQL`` also writes. A ledger that restores only ``dismissed_spurious`` leaves the
    machine's rationale text and a rewritten timestamp on a node it claims to have left alone.
    """
    rationale = entry.get("prior_rationale")
    updated_at = entry.get("prior_updated_at")
    return (
        "UPDATE km.tensions SET dismissed_spurious = false,"
        " resolution_rationale = "
        + ("NULL" if rationale is None else _sql_literal(str(rationale)))
        + ", updated_at = "
        + ("NULL" if updated_at is None else _sql_literal(updated_at.isoformat()) + "::timestamptz")
        + " WHERE tension_id = "
        + _sql_literal(entry["tension_id"])
        + "::uuid;"
    )


@dataclass
class ScopeSweepReport:
    mode: str
    examined: int = 0
    candidates: int = 0
    cross_document: int = 0
    #: pole claims share a document, but a pole's CLUSTER has a member elsewhere — the producer
    #: still mints these, so the sweep leaves them (review r1 MAJOR-1). Reported, never hidden:
    #: the gap between this and `candidates` is the whole difference between the pole-level and
    #: member-level predicates, and an operator reading a dry run needs to see it.
    cluster_corroborated_elsewhere: int = 0
    unresolvable_poles: int = 0
    halt_matches: list[dict] = field(default_factory=list)
    dismissible: list[dict] = field(default_factory=list)
    written: int = 0
    revert: list[str] = field(default_factory=list)

    @property
    def halted(self) -> bool:
        return bool(self.halt_matches)

    def as_dict(self) -> dict:
        return {
            "mode": self.mode,
            "examined": self.examined,
            "candidates": self.candidates,
            "cross_document": self.cross_document,
            "cluster_corroborated_elsewhere": self.cluster_corroborated_elsewhere,
            "unresolvable_poles": self.unresolvable_poles,
            "halted": self.halted,
            "halt_matches": list(self.halt_matches),
            "dismissible": list(self.dismissible),
            "written": self.written,
        }


def sweep_scope_explosion(
    engine,
    *,
    apply: bool = False,
    batch: int = 500,
    max_rows: int = 0,
    statement_timeout: str = "120s",
    work_mem: str = "16MB",
) -> ScopeSweepReport:
    """Dispose of the same-document ``scope_mismatch`` rows, or (by default) plan it.

    Pass 1 is a read-only census over the WHOLE candidate set, so the halt gate cannot be
    outrun by a row on a later page; pass 2 does the writes, PK-keyed, in one bounded
    transaction. Identical structure to :func:`km.claims.renorm.sweep_interval_tensions`.
    """
    rep = ScopeSweepReport(mode="APPLIED" if apply else "DRY RUN (nothing written)")

    after = "00000000-0000-0000-0000-000000000000"
    while True:
        with engine.connect() as conn, conn.begin() as tx:
            conn.execute(text(f"SET LOCAL statement_timeout = '{statement_timeout}'"))
            conn.execute(text(f"SET LOCAL work_mem = '{work_mem}'"))
            # Pass 1 stays read-only even in apply mode: every write happens in pass 2, after
            # the gate has seen the whole candidate set.
            conn.execute(text("SET TRANSACTION READ ONLY"))
            limit = batch
            if max_rows:
                limit = min(limit, max_rows - rep.examined)
                if limit <= 0:
                    tx.rollback()
                    break
            rows = (
                conn.execute(_TENSION_PAGE_SQL, {"after": after, "limit": limit}).mappings().all()
            )
            if not rows:
                tx.rollback()
                break
            after = str(rows[-1]["tension_id"])
            rep.examined += len(rows)
            for t in rows:
                pole_ids = list(t["pole_claims"] or [])
                if len(pole_ids) != 2:
                    rep.unresolvable_poles += 1
                    continue
                poles = conn.execute(_POLE_SQL, {"ids": pole_ids}).mappings().all()
                if len(poles) != 2:
                    # A pole that no longer exists is not this tool's business: the
                    # same-document predicate is unanswerable, so the row is left alone.
                    rep.unresolvable_poles += 1
                    continue
                if poles[0]["doc_id"] != poles[1]["doc_id"]:
                    rep.cross_document += 1
                    continue
                # MAJOR-1: the pole claims sharing a doc_id is necessary but NOT sufficient —
                # the producer's guard is member-level. Ask each pole's CLUSTER whether it has a
                # member in another document; if either does, the fixed producer still mints
                # this row and the sweep must leave it alone.
                if any(
                    p["cluster_id"] is not None
                    and conn.execute(
                        _CLUSTER_ELSEWHERE_SQL, {"cid": p["cluster_id"], "doc": p["doc_id"]}
                    ).first()
                    is not None
                    for p in poles
                ):
                    rep.cluster_corroborated_elsewhere += 1
                    continue
                rep.candidates += 1
                entry = {
                    "tension_id": str(t["tension_id"]),
                    "ttype": t["ttype"],
                    "status": t["status"],
                    "impact": float(t["impact"]),
                    "doc_id": poles[0]["doc_id"],
                    "entity_id": poles[0]["entity_id"],
                    "attribute_id": poles[0]["attribute_id"],
                    "pole_claims": pole_ids,
                    "prior_rationale": t["resolution_rationale"],
                    "prior_updated_at": t["updated_at"],
                }
                if t["halt"]:
                    rep.halt_matches.append(entry)
                    continue
                rep.dismissible.append(entry)
            tx.rollback()

    if rep.halted:
        # The gate is not a per-row skip. Candidates collected before the halting row was
        # reached are discarded too, so a caller cannot mistake a partial list for a plan.
        rep.dismissible.clear()
        log.warning(
            "OI-332 sweep HALTED: %d candidate tension(s) carry human adjudication history or "
            "user visibility. Nothing was written; the list is for the owner.",
            len(rep.halt_matches),
        )
        if apply:
            raise ScopeSweepHalted(
                f"{len(rep.halt_matches)} candidate tension(s) match the halt predicate; "
                "refusing to write. Run the dry run and take the list to the owner.",
                rep,
            )
        return rep

    rep.revert = [_revert_statement(d) for d in rep.dismissible]

    if not apply:
        return rep

    with engine.connect() as conn, conn.begin() as tx:
        conn.execute(text(f"SET LOCAL statement_timeout = '{statement_timeout}'"))
        conn.execute(text(f"SET LOCAL work_mem = '{work_mem}'"))
        for d in rep.dismissible:
            res = conn.execute(_DISMISS_SQL, {"t": d["tension_id"], "rat": DISMISSAL_RATIONALE})
            if res.rowcount:
                conn.execute(
                    _AUDIT_SQL,
                    {
                        "a": SCOPE_SWEEP_ACTOR,
                        "ac": "tension.dismiss_spurious",
                        "r": json.dumps(
                            {
                                "tension_id": d["tension_id"],
                                "reason": "oi332_same_document_scope_mismatch",
                                "doc_id": d["doc_id"],
                                "entity_id": d["entity_id"],
                                "attribute_id": d["attribute_id"],
                                "pole_claims": d["pole_claims"],
                                "rationale": DISMISSAL_RATIONALE,
                                "prior_resolution_rationale": d["prior_rationale"],
                            },
                            ensure_ascii=False,
                            default=str,
                        ),
                    },
                )
                rep.written += 1
        tx.commit()
    return rep


def reenqueue_plan(rep: ScopeSweepReport) -> list[dict]:
    """The documents a contradict re-run would touch, derived from the sweep's OWN candidate
    set — never from a second query, so the plan can never name a document the sweep did not
    actually find. Planning only: nothing is enqueued here or anywhere in this module.
    """
    by_doc: dict[str, dict] = {}
    for d in rep.dismissible:
        row = by_doc.setdefault(
            d["doc_id"], {"doc_id": d["doc_id"], "tensions": 0, "entities": set()}
        )
        row["tensions"] += 1
        row["entities"].add(d["entity_id"])
    plan = [
        {"doc_id": k, "tensions": v["tensions"], "entities": len(v["entities"])}
        for k, v in by_doc.items()
    ]
    plan.sort(key=lambda r: (-r["tensions"], r["doc_id"]))
    return plan
