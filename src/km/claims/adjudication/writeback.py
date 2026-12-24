"""The machine write path (Package 4 §6.1 / §6.2, Lane B).

Every close and every merge this plane performs goes through the SAME functions the human
decide route uses — ``_fetch_item(lock=True)`` → ``_require_open`` → effect → ``_finalize``
→ ``audit`` — in ONE transaction per item. There is deliberately no second raw-SQL writer:
a parallel writer is how two code paths end up disagreeing about what "closed" means, and
the human path is the one with the audit contract already proven.

Three things this module refuses to do, each for a recorded reason:

* **write while the gate is dark.** ``km.adjudication_gates`` has no row until someone
  certifies the plane, and no row means DARK. The check lives HERE and not only in the
  campaign loop, because a gate that can be bypassed by calling one layer lower is not a
  gate (plan §9.3).
* **decide an item a human touched.** ``decision IS NOT NULL`` means a defer note was
  written — a person looked at this pair. Re-checked inside the apply transaction, because
  the human may have arrived between judging and applying (MF-3 / §6.2 step 1).
* **trust judge-time facts.** Statuses and claim counts drift under ingest, so both are
  re-read FOR UPDATE inside the transaction and the D5 blast-radius cap is re-checked
  there (§6.2 step 3). A merge that was safe when it was judged is not necessarily safe
  when it is applied.

Every skip and downgrade is a NAMED outcome (:class:`Outcome`) and a first-class scorecard
field. A campaign that quietly dropped 6% of its applies would score identically to one
that applied them.
"""

from __future__ import annotations

import uuid as _uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sqlalchemy import text

from km.claims.adjudication import actors as _actors
from km.claims.adjudication import verdict as V

if TYPE_CHECKING:  # the pack is data this module only ever forwards and snapshots
    from km.claims.adjudication import packs as _packs

#: The companion audit action carrying FULL pre-state for a self-contained revert — the
#: same shape as v1's ``dev_adjudicate.decision`` (``eval/tools/dev_adjudicate.py``).
DECISION_AUDIT_ACTION = "adjudication.decision"

#: Gate scope this plane writes under (``km.review.qa_gate``).
GATE_SCOPE = "entity_merge_plane"


class GateDarkError(RuntimeError):
    """Raised when a machine write is attempted while the plane's gate is dark."""


@dataclass(frozen=True)
class Outcome:
    """One named apply/close result. ``applied`` is False for every skip and downgrade."""

    item_id: str
    outcome: str
    applied: bool = False
    detail: str = ""
    winner: str = ""
    loser: str = ""


# Outcome vocabulary. Named constants because the campaign scorecard's acceptance bounds
# (§8.5: ``skipped_status_drift`` ≤ 2% of applies) are stated in these words.
MERGED = "merged"
REJECT_CLOSED = "reject_closed"
RESIDUE_CLOSED = "residue_closed"
ALREADY_MERGED = "already_merged"
SKIPPED_NOT_OPEN = "skipped_not_open"
SKIPPED_HUMAN_TOUCHED = "skipped_human_touched"
SKIPPED_STATUS_DRIFT = "skipped_status_drift"
DOWNGRADED_CLAIM_DRIFT = "downgraded_claim_drift"
#: a person's standing record keeps the two apart (OI-1278; INV.03): nothing is written, the item stays open
SKIPPED_PERSON_KEEPS_APART = "skipped_person_keeps_apart"
SKIPPED_NOT_ACTIONABLE = "skipped_not_actionable"

#: Decision-jsonb reasons. 2d's refile predicate keys on the ``system:`` actor prefix; the
#: reason is what makes a keep-split close readable six weeks later without a scorecard.
REASON_RESIDUE_KEEP_SPLIT = "residue_keep_split"
REASON_REJECT = "machine_reject"
#: The confident-merge reason. ONE spelling: the merge-budget SQL
#: (:func:`km.claims.adjudication.campaign.unjudged_applied_merges`) and W2's 1c draw both
#: key on this exact string, and three inline copies of it is how a predicate silently
#: stops matching.
REASON_MACHINE_MERGE = "machine_merge"
REASON_ALREADY_MERGED = "already_merged"


@dataclass
class WriteStats:
    """Per-campaign tallies. Every field is printed; none of them is derived at read time."""

    counts: dict[str, int] = field(default_factory=dict)

    def record(self, outcome: Outcome) -> Outcome:
        self.counts[outcome.outcome] = self.counts.get(outcome.outcome, 0) + 1
        return outcome


# ---------------------------------------------------------------------------
# gate
# ---------------------------------------------------------------------------
def require_lit(conn, *, scope: str = GATE_SCOPE) -> None:
    """Raise unless the plane's gate is LIT. No row = dark = raise."""
    from km.review import qa_gate

    if qa_gate.is_dark(conn, scope):
        gate = qa_gate.effective(conn, scope)
        why = gate.reason if gate else "no gate row has ever been written for this scope"
        raise GateDarkError(
            f"the {scope!r} gate is DARK — machine closes are not permitted: {why}. "
            "QA remediation and gate writes remain allowed (plan §14 AD-C)."
        )


# ---------------------------------------------------------------------------
# apply-time re-validation (§6.2)
# ---------------------------------------------------------------------------
#: ⚠ Deliberately does NOT select ``canonical_name``. W2's first cut added it so ``_merge``
#: could classify the chased pair; the controller ruled ``signal_class`` must be the FILED
#: pair off the pack instead (fix round 1), so the registry name is not an input to any
#: audited field and an unused column would only invite one.
_ENTITY_SQL = (
    "SELECT entity_id, status, claim_count, entity_class::text AS entity_class, merged_into"
    " FROM km.entities WHERE entity_id = :e FOR UPDATE"
)

#: Bounded on purpose: an unbounded ``merged_into`` walk on a cycle is an infinite loop
#: holding row locks. A chain longer than this is a data defect, not a merge to apply.
MAX_MERGE_CHASE = 8


def chase_live(conn, entity_id) -> dict | None:
    """Follow ``merged_into`` to the terminal LIVE entity, or ``None`` if the chase fails.

    A pair judged an hour ago may have had a side merged away since — by another campaign
    item, by a human, or by 2a's translit auto-bind. The merge the model approved is still
    the right merge; it just has to be re-expressed against the rows that exist now.
    """
    seen: set[str] = set()
    eid = entity_id
    for _ in range(MAX_MERGE_CHASE):
        row = conn.execute(text(_ENTITY_SQL), {"e": eid}).mappings().one_or_none()
        if row is None:
            return None
        if str(row["entity_id"]) in seen:
            return None  # cycle — refuse rather than loop
        seen.add(str(row["entity_id"]))
        from km.claims.adjudication.features import LIVE_STATUSES

        if row["status"] in LIVE_STATUSES:
            return dict(row)
        if row["merged_into"] is None:
            return None
        eid = row["merged_into"]
    return None


def _fetch_locked(conn, item_id) -> dict | None:
    row = (
        conn.execute(
            text(
                "SELECT item_id, kind::text AS kind, ref, impact, status, decision, decided_by"
                " FROM km.review_items WHERE item_id = :i FOR UPDATE"
            ),
            {"i": item_id},
        )
        .mappings()
        .one_or_none()
    )
    return dict(row) if row else None


# ---------------------------------------------------------------------------
# the write path
# ---------------------------------------------------------------------------
def apply_decision_on(
    conn,
    rec: V.DecisionRecord,
    *,
    campaign_id: str,
    max_loser_claims: int,
    model: str = "",
    check_gate: bool = True,
    config_sha: str = "",
    pack: _packs.Pack | None = None,
    pair_script: str = "",
    pair_language: str = "",
) -> Outcome:
    """Apply ONE decision on the caller's connection/transaction (plan §6.1-§6.2).

    The caller owns the transaction — ``apply_decision`` below wraps this in
    ``engine.begin()`` to get the per-item isolation the ``POST /admin/review/batch``
    contract already guarantees for humans.

    ``config_sha`` is the scoring configuration this decision was produced under
    (:meth:`~km.claims.adjudication.campaign.CampaignConfig.scoring_sha`); it lands on the
    ``adjudication.decision`` audit ref. It defaults to ``""`` — written as ``null``, which
    reads as "pre-W1, configuration unrecorded" — so every existing caller keeps working.

    ``pack`` is the :class:`~km.claims.adjudication.packs.Pack` the machine SCORED (W2
    §3.1). It is snapshotted into the decision ref, because after the merge lands the loser
    is ``status='merged'`` and a live pack build would render evidence nobody judged — the
    same trap ``--offline-packs`` exists for. ``None`` is a real, documented path (a resume
    with no pack in hand, or an item whose row vanished from ``load_packs``): everything
    derivable from the LIVE rows is still recorded and only the snapshot is omitted, which
    is what the sitting reports as un-renderable.
    """
    from km.api.deps import audit
    from km.api.review import _apply_effect, _finalize

    if check_gate:
        require_lit(conn)

    actor = _actors.campaign_actor(campaign_id)
    item_id = rec.item_id if isinstance(rec.item_id, _uuid.UUID) else _uuid.UUID(str(rec.item_id))
    item = _fetch_locked(conn, item_id)
    if item is None:
        raise ValueError(f"decision names an unknown review item {rec.item_id!r}")

    if item["status"] != "open":
        return Outcome(str(item_id), SKIPPED_NOT_OPEN, detail=f"status={item['status']!r}")
    if item["decision"] is not None:
        # A defer note appeared since judging. Whoever wrote it looked at this pair.
        return Outcome(str(item_id), SKIPPED_HUMAN_TOUCHED, detail="decision is not NULL")

    if rec.action == V.ACTION_REJECT:
        return _close(
            conn,
            item,
            rec,
            actor=actor,
            campaign_id=campaign_id,
            model=model,
            reason=REASON_REJECT,
            outcome=REJECT_CLOSED,
            config_sha=config_sha,
            pack=pack,
            pair_script=pair_script,
            pair_language=pair_language,
            audit=audit,
            finalize=_finalize,
            apply_effect=_apply_effect,
        )
    if rec.action == V.ACTION_ABSTAIN and rec.tier == V.TIER_RESIDUE:
        return _close(
            conn,
            item,
            rec,
            actor=actor,
            campaign_id=campaign_id,
            model=model,
            reason=REASON_RESIDUE_KEEP_SPLIT,
            outcome=RESIDUE_CLOSED,
            config_sha=config_sha,
            pack=pack,
            pair_script=pair_script,
            pair_language=pair_language,
            audit=audit,
            finalize=_finalize,
            apply_effect=_apply_effect,
        )
    if rec.action != V.ACTION_MERGE:
        # A plain abstain is not a write. The item stays open for a human.
        return Outcome(str(item_id), SKIPPED_NOT_ACTIONABLE, detail=f"action={rec.action!r}")

    return _merge(
        conn,
        item,
        rec,
        actor=actor,
        campaign_id=campaign_id,
        model=model,
        max_loser_claims=max_loser_claims,
        audit=audit,
        finalize=_finalize,
        config_sha=config_sha,
        pack=pack,
        pair_script=pair_script,
        pair_language=pair_language,
    )


def _decision_extra(rec: V.DecisionRecord, *, campaign_id: str, reason: str, **more) -> dict:
    """The self-describing decision jsonb (review_hygiene's shape, plan §6.1)."""
    return {
        "campaign_id": campaign_id,
        "reason": reason,
        "verdict": rec.action,
        "confidence": rec.confidence,
        "tier": rec.tier,
        "override": rec.override,
        "replicates": len(rec.replicates),
        "replicate_flip": rec.replicate_flip,
        **more,
    }


def _rs5_decision_fields(
    rec: V.DecisionRecord,
    *,
    pack: _packs.Pack | None,
    winner_claims: int,
    loser_claims: int,
) -> dict:
    """The session-46 W2 §3.1 additions to the ``adjudication.decision`` ref.

    Written ONLY for the two DRAWABLE classes (confident merge, confident reject) — a
    residue keep-split close is never drawn (ruling 6) and would pay 4-5 KB for nothing.

    Every field here stops being recoverable once the merge lands: the snapshot is the
    surface the machine judged (after the merge the loser is ``status='merged'``);
    ``signal_class`` classifies the pair by the EXACT call the attempt-2 draw used AND on
    the same basis it used — the **FILED pair, off the pack**
    (``adjudication_cert_draw.py:183-187`` classifies ``it.left["canonical_name"]`` from
    the pool pack) — so the relight pool, the 44-item seed and the ``evidence_snapshot``
    sitting beside it in this ref are one population by construction. It is NOT computed
    from the chased live rows: the chase can re-target a side between judging and applying,
    and classifying the post-chase pair would file the decision under a stratum the draw
    would never have drawn it into. A chased decision stays identifiable — its
    ``prior_state.winner``/``loser`` differ from ``prior_state.filed_left``/``filed_right``.
    With no pack there is no filed-name basis, so the key is OMITTED rather than guessed.

    ``combined_claims`` is the LIVE apply-time count that D-IMPL-195 defines claim-bearing
    on, while ``rec.combined_claims`` is what the model saw and drifts under ingest — both
    are kept, because "what the model judged" and "what the merge folded" are different
    questions.

    ⚠ The winner/loser naming is a MERGE naming. A reject has no winner and no loser: there
    ``winner_claims`` carries the LEFT side's count and ``combined_claims`` the pair's
    total, which is what the 1c/detector arithmetic reads either way.
    """
    from km.claims.adjudication import packs as _p
    from km.claims.adjudication import signal_class as _sc

    # NB: no ``config_sha``, ``orientation`` or ``prior_state`` key — this dict is SPREAD
    # into a ref after those are set, so a key shared with another writer would silently
    # overwrite the audited value. Enforced by
    # ``test_the_rs5_fields_never_shadow_a_key_another_writer_owns``, not by this comment.
    out: dict = {
        "winner_claim_count": int(winner_claims or 0),
        "combined_claims": int(winner_claims or 0) + int(loser_claims or 0),
        "combined_claims_judged": int(rec.combined_claims or 0),
    }
    if pack is not None:
        # ``_side_name`` is the reader the floors already classify packs through — one
        # spelling of "the pack's canonical name for this side", pack-shape-tolerant.
        out["signal_class"] = _sc.signal_class(
            V._side_name(pack, "left"), V._side_name(pack, "right")
        )
        out["evidence_snapshot"] = _p.pack_snapshot(pack)
    return out


def _close(
    conn,
    item: dict,
    rec: V.DecisionRecord,
    *,
    actor: str,
    campaign_id: str,
    model: str,
    reason: str,
    outcome: str,
    audit,
    finalize,
    apply_effect,
    config_sha: str = "",
    pack: _packs.Pack | None = None,
    pair_script: str = "",
    pair_language: str = "",
) -> Outcome:
    """A machine close with NO registry effect: reject-close or keep-split residue.

    ``_apply_effect(..., 'reject')`` is still called: for ``entity_merge`` it is a no-op by
    construction, and going through it keeps this path identical to the human one should a
    future kind grow a reject-side effect.
    """
    ref = item["ref"] or {}
    note = f"{actor}[{rec.tier}]: {rec.why}"[:500]

    # W2 §3.1: only a CONFIDENT REJECT is drawable. A residue keep-split is not drawn
    # (ruling 6) and an ALREADY_MERGED close is bookkeeping, not a decision — neither pays
    # the snapshot. A reject changes nothing, so the two sides are read directly for their
    # LIVE claim counts rather than chased. (The names are NOT read here: signal_class'
    # basis is the filed pack, not the registry — see ``_rs5_decision_fields``.)
    extra_fields: dict = {}
    if reason == REASON_REJECT:
        # ⚠ ``entity_id`` is a uuid column and the ref carries STRINGS. Passing a str[] to
        # ``= ANY(:e)`` raises ``operator does not exist: uuid = text``. Convert — and
        # tolerate a side that is missing or unparseable rather than raising: a reject
        # close must not fail because one side has since been deleted.
        want: list[_uuid.UUID] = []
        for key in ("left_entity_id", "right_entity_id"):
            raw = ref.get(key)
            try:
                want.append(_uuid.UUID(str(raw)))
            except (TypeError, ValueError):
                continue
        counts: dict[str, int] = {}
        if want:
            counts = {
                str(r["entity_id"]): int(r["claim_count"] or 0)
                for r in conn.execute(
                    text(
                        "SELECT entity_id, claim_count FROM km.entities WHERE entity_id = ANY(:e)"
                    ),
                    {"e": want},
                ).mappings()
            }
        # A side that could not be read contributes nothing to the pair's total, which is
        # the honest arithmetic for a pair one of whose sides no longer exists.
        extra_fields = _rs5_decision_fields(
            rec,
            pack=pack,
            winner_claims=counts.get(str(ref.get("left_entity_id")), 0),
            loser_claims=counts.get(str(ref.get("right_entity_id")), 0),
        )
    audit(
        conn,
        actor=actor,
        action=DECISION_AUDIT_ACTION,
        ref={
            "item_id": str(item["item_id"]),
            "kind": item["kind"],
            "campaign_id": campaign_id,
            "action": rec.action,
            "reason": reason,
            "model": model or None,
            "model_consulted": bool(rec.replicates),
            "confidence": rec.confidence,
            "tier": rec.tier,
            "override": rec.override,
            "replicate_flip": rec.replicate_flip,
            "pair_key": rec.pair_key,
            # RS-5 §1: which CONFIGURATION produced this decision. The stream is a file
            # that can be lost or moved; the ref is durable, and W2's 1c pool filters on
            # exactly this value (``config_sha == CERTIFIED_CONFIG_SHA``).
            "config_sha": config_sha or None,
            # W8-5 lane Z (R-104-5, Fable r1 M1): the SCRIPT the language-scope fence
            # resolved for this pair (``campaign.pair_script``), so a stream is attributable
            # by script after the fact and the per-script rule-1c pool can filter on script
            # AND sha. ``None`` = not resolved (a pre-lane-Z caller, or an unreadable pair).
            "pair_script": pair_script or None,
            # R-143-104: the LANGUAGE CODE the run-time screen admitted the pair under
            # (``campaign.screen_manifest``). The QA draw and the rule-1c pool admit only
            # ``certified.ADJUDICATION_LANGUAGES``; ``None`` = not stamped, which is OUT.
            "pair_language": pair_language or None,
            **extra_fields,
            "prior_state": {
                "status": item["status"],
                "left_entity_id": str(ref.get("left_entity_id") or ""),
                "right_entity_id": str(ref.get("right_entity_id") or ""),
            },
        },
    )
    apply_effect(conn, item, "reject", actor=actor, by="machine", extra=None)
    finalize(
        conn,
        item,
        "reject",
        note,
        actor=actor,
        close_status="auto_resolved",
        decision_extra=_decision_extra(rec, campaign_id=campaign_id, reason=reason),
    )
    audit(
        conn,
        actor=actor,
        action="review.decide",
        ref={
            "item_id": str(item["item_id"]),
            "kind": item["kind"],
            "action": "reject",
            "note": note,
        },
    )
    return Outcome(str(item["item_id"]), outcome, applied=True, detail=reason)


def _merge(
    conn,
    item: dict,
    rec: V.DecisionRecord,
    *,
    actor: str,
    campaign_id: str,
    model: str,
    max_loser_claims: int,
    audit,
    finalize,
    config_sha: str = "",
    pack: _packs.Pack | None = None,
    pair_script: str = "",
    pair_language: str = "",
) -> Outcome:
    from km.api.review import _merge_entities, _person_keeps_apart

    item_id = str(item["item_id"])
    ref = item["ref"] or {}
    left = chase_live(conn, ref["left_entity_id"])
    right = chase_live(conn, ref["right_entity_id"])
    if left is None or right is None:
        return Outcome(item_id, SKIPPED_STATUS_DRIFT, detail="a side has no live terminal entity")
    if str(left["entity_id"]) == str(right["entity_id"]):
        # The chase collapsed: something already merged these two. The item's question is
        # answered — close it, do not re-merge.
        return _close(
            conn,
            item,
            rec,
            actor=actor,
            campaign_id=campaign_id,
            model=model,
            reason=REASON_ALREADY_MERGED,
            outcome=ALREADY_MERGED,
            pair_script=pair_script,
            pair_language=pair_language,
            audit=audit,
            finalize=finalize,
            apply_effect=lambda *a, **k: None,
        )
    if left["entity_class"] != right["entity_class"]:
        # The chase crossed a plane. Merging across entity_class is a different decision
        # from the one that was judged.
        return Outcome(item_id, SKIPPED_STATUS_DRIFT, detail="chase crossed entity_class")

    # §5.3 orientation, recomputed against the LIVE statuses (not the judge-time snapshot).
    swapped = _orientation_swapped(left, right)
    winner, loser = (right, left) if swapped else (left, right)

    # D5, re-checked IN the transaction: judge-time counts drift under ingest.
    if int(loser["claim_count"] or 0) > max_loser_claims:
        return Outcome(
            item_id,
            DOWNGRADED_CLAIM_DRIFT,
            detail=f"live loser carries {loser['claim_count']} claims (> {max_loser_claims})",
        )

    # asked under both rows' locks and before the decision's audit row: a refused merge leaves no trace of one made
    if _person_keeps_apart(
        conn, _uuid.UUID(str(winner["entity_id"])), _uuid.UUID(str(loser["entity_id"]))
    ):
        return Outcome(item_id, SKIPPED_PERSON_KEEPS_APART, detail="a person keeps the two apart")

    orientation = V.ORIENTATION_SWAPPED if swapped else V.ORIENTATION_AS_FILED
    note = f"{actor}[{rec.tier}]: {rec.why}"[:500]
    audit(
        conn,
        actor=actor,
        action=DECISION_AUDIT_ACTION,
        ref={
            "item_id": item_id,
            "kind": item["kind"],
            "campaign_id": campaign_id,
            "action": "merge",
            "reason": REASON_MACHINE_MERGE,
            "model": model or None,
            "model_consulted": bool(rec.replicates),
            "confidence": rec.confidence,
            "tier": rec.tier,
            "override": rec.override,
            "replicate_flip": rec.replicate_flip,
            "pair_key": rec.pair_key,
            # RS-5 §1: which CONFIGURATION produced this decision. The stream is a file
            # that can be lost or moved; the ref is durable, and W2's 1c pool filters on
            # exactly this value (``config_sha == CERTIFIED_CONFIG_SHA``).
            "config_sha": config_sha or None,
            # W8-5 lane Z (R-104-5, Fable r1 M1): the SCRIPT the language-scope fence
            # resolved for this pair (``campaign.pair_script``), so a stream is attributable
            # by script after the fact and the per-script rule-1c pool can filter on script
            # AND sha. ``None`` = not resolved (a pre-lane-Z caller, or an unreadable pair).
            "pair_script": pair_script or None,
            # R-143-104: the LANGUAGE CODE the run-time screen admitted the pair under
            # (``campaign.screen_manifest``). The QA draw and the rule-1c pool admit only
            # ``certified.ADJUDICATION_LANGUAGES``; ``None`` = not stamped, which is OUT.
            "pair_language": pair_language or None,
            "orientation": orientation,
            **_rs5_decision_fields(
                rec,
                pack=pack,
                winner_claims=int(winner["claim_count"] or 0),
                loser_claims=int(loser["claim_count"] or 0),
            ),
            "prior_state": {
                "winner": str(winner["entity_id"]),
                "loser": str(loser["entity_id"]),
                "loser_status": loser["status"],
                "loser_claim_count": int(loser["claim_count"] or 0),
                "filed_left": str(ref.get("left_entity_id") or ""),
                "filed_right": str(ref.get("right_entity_id") or ""),
            },
        },
    )
    # NB: ``_merge_entities`` rather than ``_apply_effect``. ``_apply_effect`` hardwires
    # winner=ref.left, which §5.3 exists to override and which the merged_into chase may
    # have re-pointed. This is the SAME function ``_apply_effect`` calls (fold threaded,
    # OI-204) — it writes the ``entity.merge`` audit row under OUR actor, which is exactly
    # what makes the campaign selectively revertible.
    _merge_entities(
        conn,
        winner=_uuid.UUID(str(winner["entity_id"])),
        loser=_uuid.UUID(str(loser["entity_id"])),
        actor=actor,
        by="machine",
    )
    finalize(
        conn,
        item,
        "accept",
        note,
        actor=actor,
        close_status="auto_resolved",
        decision_extra=_decision_extra(
            rec,
            campaign_id=campaign_id,
            reason=REASON_MACHINE_MERGE,
            orientation=orientation,
            winner=str(winner["entity_id"]),
            loser=str(loser["entity_id"]),
            # Recorded on the ROW, not only in the audit trail, so the QA sampler can
            # oversample claim-carrying merges (MF-6) with a predicate instead of a join:
            # a uniform draw sees 2-3 a week of the one error class that costs anything.
            loser_claims=int(loser["claim_count"] or 0),
        ),
    )
    audit(
        conn,
        actor=actor,
        action="review.decide",
        ref={"item_id": item_id, "kind": item["kind"], "action": "accept", "note": note},
    )
    return Outcome(
        item_id,
        MERGED,
        applied=True,
        detail=orientation,
        winner=str(winner["entity_id"]),
        loser=str(loser["entity_id"]),
    )


def _orientation_swapped(left: dict, right: dict) -> bool:
    """§5.3 against live rows: the ACTIVE side wins; ties by claim count then row age."""
    la, ra = left["status"] == "active", right["status"] == "active"
    if la != ra:
        return ra
    if not la and not ra:  # both provisional
        lc, rc = int(left["claim_count"] or 0), int(right["claim_count"] or 0)
        if rc != lc:
            return rc > lc
    return False


def apply_decision(
    engine,
    rec: V.DecisionRecord,
    *,
    campaign_id: str,
    max_loser_claims: int,
    model: str = "",
    check_gate: bool = True,
    config_sha: str = "",
    pack: _packs.Pack | None = None,
    pair_script: str = "",
    pair_language: str = "",
) -> Outcome:
    """One decision, one transaction — the per-item isolation contract (review.py:288-310).

    A mid-run failure therefore leaves earlier items applied and later ones untouched,
    which is the recoverable shape: ``km adjudicate verify-clean`` reports it and
    ``km adjudicate revert`` undoes exactly what landed.

    ``config_sha``, ``pack`` and ``pair_script`` are threaded to the audit ref — see
    :func:`apply_decision_on`.
    """
    with engine.begin() as conn:
        return apply_decision_on(
            conn,
            rec,
            campaign_id=campaign_id,
            max_loser_claims=max_loser_claims,
            model=model,
            check_gate=check_gate,
            config_sha=config_sha,
            pack=pack,
            pair_script=pair_script,
            pair_language=pair_language,
        )
