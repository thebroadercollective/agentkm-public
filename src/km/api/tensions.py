"""Tension adjudication API (Wave 5 Task 14; FR-A2, M9, Global constraints 4/6).

A PERSON's write side of the tension lifecycle. No machine ever sets
``tensions.status`` / ``visibility`` / ``attributes.status`` (via
``suppress-attribute``): those transitions happen ONLY here, each audited and
reversible where the schema allows it (invariant 3). ``dismissed_spurious`` is also
set by the certified conflict plane (``km.graph.conflicts``), never on a row a person
has touched. Every route requires
``role='admin' OR can_adjudicate`` (``require_reviewer``, M9); a non-privileged user
gets 403. Each action + its audit row commit in ONE transaction.

Actions (Design §8):

* ``POST /tensions/{id}/acknowledge``          -> status='acknowledged'
* ``POST /tensions/{id}/resolve``              -> status='resolved' (+ resolved_by /
  resolution_rationale / resolution_citation)
* ``POST /tensions/{id}/dismiss-spurious``     -> dismissed_spurious=true (verdict axis, #7)
* ``POST /tensions/{id}/promote-visibility``   -> visibility='user'  (FR-E3 FENCE, below)
* ``POST /tensions/{id}/demote-visibility``    -> visibility='admin'
* ``POST /tensions/{id}/mark-irreconcilable``  -> status='irreconcilable' (Wave 6a A2b)
* ``POST /tensions/{id}/suppress-attribute``   -> derives the tension's shared
  ``attribute_id`` from its pole claims (409 if not single-valued), sets
  ``attributes.status='suppressed'``, ALSO transitions THIS tension to
  ``status='resolved'`` (terminal — suppression removes the attribute from the
  contradict candidate query, so nothing would ever re-close an 'open' tension),
  requeues ``contradict``/``cluster`` for affected entities (mirrors ``review.py``'s
  ``_effect_attribute_proposal`` accept-branch requeue pattern) — Wave 6a A2b,
  closing the Rev-2 "suppress-attribute reconciliation" deviation (addendum M4:
  adjudication lives in the Tensions dashboard, not the review-queue reject path).

``promote-visibility`` is the AC-3 path: it flips a *planted-genuine*, adjudicated
tension to ``visibility='user'`` so the composer surfaces its ⚖ callout in answers
(Global constraint 6). This is a RECORDED, addendum-governed deviation from FR-E3's
burn-in precondition (admin-only *until* aggregate precision ≥ 70%): the audit row
records ``basis='manual_promote_pre_burnin'``, the promote is per-tension (never a
stratum-wide bypass), and Wave-6a's automatic burn-in offer remains the governing
production path. User-confirmed 2026-07-12.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text

from km.api.auth import UserCtx
from km.api.deps import audit, request_engine, require_scope_reviewer
from km.common.db import current_plane
from km.graph.conflicts.acts import ever_acted
from km.orchestrator.core import enqueue, enqueue_contradict_for_entities

router = APIRouter(tags=["tensions"])

# The fenced FR-E3 deviation basis (Global 6) — the ONLY promotion path this wave.
_MANUAL_PROMOTE_BASIS = "manual_promote_pre_burnin"


def _take_over(*, genuine: bool) -> str:
    """The SET clauses by which a person's act takes a tension from the conflict plane (K3 lane L5; DESIGN-KG 1.8.2):
    the machine's three columns are cleared, so nothing it disclosed, held or set aside outlives a person's word, and no
    machine act finds the row its own again (``machine_act_id`` is its ownership token). An act that calls the
    tension a real one (``genuine``) also lifts the MACHINE's dismissal, never a person's. The act rows stay; a machine
    supersession is undone by its own command (``km conflicts revert``), or with a person's "no conflict"
    (:func:`_undo_supersession`). Empty on a personal store, which has no
    machine column to clear (CONTRACT-K3 2.2)."""
    if current_plane() != "corpus":
        return ""
    lift = (
        ", dismissed_spurious = (dismissed_spurious AND machine_state IS DISTINCT FROM 'set_aside')"
        if genuine
        else ""
    )
    return f", machine_state = NULL, machine_class = NULL, machine_act_id = NULL{lift}"


def _undo_supersession(conn, tension_id: uuid.UUID, *, actor: str) -> None:
    """A person says there is NO CONFLICT: both statements hold, so a fact the machine superseded by the other comes back,
    in his own name and in his own transaction (K3 lane L5). Takes the subjects' locks BEFORE the caller locks the row,
    as every other writer of the plane does."""
    from km.graph.conflicts import acts

    row = acts.lock_free(conn, tension_id)
    if row is None or not acts.standing_pointers(conn, tension_id):
        return
    subjects = acts.subjects_of(conn, row)
    acts.lock_entities(conn, subjects)
    if acts.undo_pointers(
        conn, tension_id, actor=actor, reason="the person calls the tension no conflict"
    ):
        acts.judge_again(conn, subjects)


def _what_he_saw(conn, tension_id: uuid.UUID) -> dict:
    """While the conflict plane acts: ids and hashes by which the two statements he decides on are known again after a
    re-ingest has given their facts new ids (``km.graph.conflicts.decided``). Nothing, and no statement, otherwise."""
    from km.graph.conflicts import acts, plane

    if not plane.acts_on():
        return {}
    row = acts.lock_free(conn, tension_id)
    return {} if row is None else {"facts": acts.recorded_statements(conn, row)}


def _standing_supersession(conn, tension_id: uuid.UUID) -> int | None:
    from km.graph.conflicts import acts

    standing = acts.standing_pointers(conn, tension_id)
    return standing[0].act_id if standing else None


class AdjudicateBody(BaseModel):
    """Optional adjudication note; ``resolve`` records it as the resolution rationale."""

    note: str | None = None


class TensionState(BaseModel):
    tension_id: str
    status: str
    dismissed_spurious: bool
    visibility: str
    #: the machine act that still has one of the two facts superseded by the other (``km conflicts revert --act``)
    machine_supersession: int | None = None


def _adjudicate(
    tension_id: uuid.UUID,
    *,
    action: str,
    sets: str,
    params: dict,
    audit_ref: dict,
    actor: str,
    genuine: bool = True,
) -> TensionState:
    """Shared body: lock the tension, apply the field write + its audit row in ONE txn.

    ``FOR UPDATE`` serializes concurrent adjudications; ``updated_at`` is always stamped.
    """
    with request_engine().begin() as conn:
        machine = current_plane() == "corpus" and ever_acted(conn, tension_id)
        if machine and action == "dismiss_spurious":
            _undo_supersession(conn, tension_id, actor=actor)
        row = (
            conn.execute(
                text("SELECT tension_id FROM km.tensions WHERE tension_id = :t FOR UPDATE"),
                {"t": tension_id},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise HTTPException(status_code=404, detail=f"unknown tension {tension_id}")
        updated = (
            conn.execute(
                text(
                    f"UPDATE km.tensions SET {sets}{_take_over(genuine=genuine)}, updated_at = now()"
                    " WHERE tension_id = :t"
                    " RETURNING tension_id, status, dismissed_spurious, visibility"
                ),
                {"t": tension_id, **params},
            )
            .mappings()
            .one()
        )
        audit(
            conn,
            actor=actor,
            action=f"tension.{action}",
            ref={"tension_id": str(tension_id), **audit_ref, **_what_he_saw(conn, tension_id)},
        )
        standing = _standing_supersession(conn, tension_id) if machine else None
    return TensionState(
        tension_id=str(updated["tension_id"]),
        status=updated["status"],
        dismissed_spurious=updated["dismissed_spurious"],
        visibility=updated["visibility"],
        machine_supersession=standing,
    )


@router.post("/tensions/{tension_id}/acknowledge")
def acknowledge(
    tension_id: uuid.UUID,
    user: Annotated[UserCtx, Depends(require_scope_reviewer)],
    body: AdjudicateBody | None = None,
) -> TensionState:
    return _adjudicate(
        tension_id,
        action="acknowledge",
        sets="status = 'acknowledged'",
        params={},
        audit_ref={"note": None if body is None else body.note},
        actor=user.user_id,
    )


class ResolveBody(BaseModel):
    """Resolution rationale + citation (Wave 6a A2b; ``resolution_citation`` column
    predates this wave — Design §3 DDL). ``note`` is kept for backward compat with
    pre-6a callers (the original contract): when ``rationale`` is omitted, ``note``
    is used as the rationale, so an un-migrated caller sending only ``{"note": …}``
    keeps writing ``resolution_rationale`` exactly as before."""

    note: str | None = None
    rationale: str | None = None
    citation: str | None = None


@router.post("/tensions/{tension_id}/resolve")
def resolve(
    tension_id: uuid.UUID,
    user: Annotated[UserCtx, Depends(require_scope_reviewer)],
    body: ResolveBody | None = None,
) -> TensionState:
    note = None if body is None else body.note
    rationale = (
        None if body is None else (body.rationale if body.rationale is not None else body.note)
    )
    citation = None if body is None else body.citation
    return _adjudicate(
        tension_id,
        action="resolve",
        sets=(
            "status = 'resolved', resolved_by = :by,"
            " resolution_rationale = :rationale, resolution_citation = :citation"
        ),
        params={"by": user.user_id, "rationale": rationale, "citation": citation},
        audit_ref={"note": note, "rationale": rationale, "citation": citation},
        actor=user.user_id,
    )


@router.post("/tensions/{tension_id}/mark-irreconcilable")
def mark_irreconcilable(
    tension_id: uuid.UUID,
    user: Annotated[UserCtx, Depends(require_scope_reviewer)],
    body: AdjudicateBody | None = None,
) -> TensionState:
    return _adjudicate(
        tension_id,
        action="mark_irreconcilable",
        sets="status = 'irreconcilable'",
        params={},
        audit_ref={"note": None if body is None else body.note},
        actor=user.user_id,
    )


@router.post("/tensions/{tension_id}/dismiss-spurious")
def dismiss_spurious(
    tension_id: uuid.UUID,
    user: Annotated[UserCtx, Depends(require_scope_reviewer)],
    body: AdjudicateBody | None = None,
) -> TensionState:
    return _adjudicate(
        tension_id,
        action="dismiss_spurious",
        sets="dismissed_spurious = true",
        params={},
        audit_ref={"note": None if body is None else body.note},
        actor=user.user_id,
        genuine=False,
    )


@router.post("/tensions/{tension_id}/promote-visibility")
def promote_visibility(
    tension_id: uuid.UUID,
    user: Annotated[UserCtx, Depends(require_scope_reviewer)],
    body: AdjudicateBody | None = None,
) -> TensionState:
    # FR-E3 FENCE (Global 6): per-tension manual promote, basis pinned. This is the
    # AC-3 leg — a user-visible tension surfaces its ⚖ callout in answers.
    return _adjudicate(
        tension_id,
        action="promote_visibility",
        sets="visibility = 'user'",
        params={},
        audit_ref={"basis": _MANUAL_PROMOTE_BASIS, "note": None if body is None else body.note},
        actor=user.user_id,
    )


@router.post("/tensions/{tension_id}/demote-visibility")
def demote_visibility(
    tension_id: uuid.UUID,
    user: Annotated[UserCtx, Depends(require_scope_reviewer)],
    body: AdjudicateBody | None = None,
) -> TensionState:
    return _adjudicate(
        tension_id,
        action="demote_visibility",
        sets="visibility = 'admin'",
        params={},
        audit_ref={"note": None if body is None else body.note},
        actor=user.user_id,
        genuine=False,
    )


@router.post("/tensions/{tension_id}/suppress-attribute")
def suppress_attribute(
    tension_id: uuid.UUID,
    user: Annotated[UserCtx, Depends(require_scope_reviewer)],
    body: AdjudicateBody | None = None,
) -> dict:
    """Suppress the tension's shared attribute (Wave 6a A2b).

    A tension's ``pole_claims`` are expected to share one ``attribute_id`` (that is
    what makes them a ``hard`` value tension in the first place); this derives that
    attribute and 409s if the pole claims do NOT resolve to exactly one — an
    ambiguous/malformed tension must not silently suppress the wrong attribute.
    Effect + requeue + audit happen in ONE transaction (Global constraint 6),
    mirroring ``review.py``'s ``_effect_attribute_proposal`` accept-branch requeue
    (contradict for every entity still carrying a live claim on the attribute, plus
    an attribute-scoped cluster repair — suppression changes the attribute's
    canonical status unconditionally, so both requeues fire every time, unlike the
    reject-branch there which today enqueues neither).

    The acted-on tension is ALSO retired to ``status='resolved'`` in the same txn:
    the requeued ``contradict`` cannot re-refresh it (its candidate query JOINs
    ``km.attributes ON status='canonical'``, excluding the now-suppressed attribute),
    and invariant 3 forbids any stage/job from closing it — so an 'open' tension here
    would never be retired by anyone. This is a human route, so setting
    ``tensions.status`` is permitted.
    """
    note = None if body is None else body.note
    nonce = tension_id.hex
    with request_engine().begin() as conn:  # effect + requeue + audit: ONE txn
        row = (
            conn.execute(
                text(
                    "SELECT tension_id, pole_claims FROM km.tensions"
                    " WHERE tension_id = :t FOR UPDATE"
                ),
                {"t": tension_id},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise HTTPException(status_code=404, detail=f"unknown tension {tension_id}")
        pole_claims = list(row["pole_claims"])
        attr_ids = sorted(
            {
                r[0]
                for r in conn.execute(
                    text("SELECT DISTINCT attribute_id FROM km.claims WHERE claim_id = ANY(:ids)"),
                    {"ids": pole_claims},
                )
            }
        )
        if len(attr_ids) != 1:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"tension {tension_id} has no single well-defined attribute across its"
                    f" {len(pole_claims)} pole claim(s) ({len(attr_ids)} distinct attribute_id(s))"
                    " — cannot suppress; adjudicate the underlying claims/attribute directly"
                ),
            )
        attribute_id = attr_ids[0]
        conn.execute(
            text("UPDATE km.attributes SET status = 'suppressed' WHERE attribute_id = :a"),
            {"a": attribute_id},
        )
        # Retire THIS tension in the same txn: suppressing the shared attribute drops it
        # from the contradict candidate query (which JOINs attributes ON status='canonical'),
        # so a requeued contradict never re-refreshes the tension — left 'open' it would
        # accumulate forever, and invariant 3 forbids any stage/job from closing it. This is
        # a human route, so setting tensions.status here is permitted. Mirrors resolve()'s
        # column set (status/resolved_by/resolution_rationale + updated_at).
        rationale = f"attribute {attribute_id} suppressed via suppress-attribute" + (
            f"; {note}" if note else ""
        )
        conn.execute(
            text(
                "UPDATE km.tensions SET status = 'resolved', resolved_by = :by,"
                f" resolution_rationale = :rationale{_take_over(genuine=True)}, updated_at = now()"
                " WHERE tension_id = :t"
            ),
            {"by": user.user_id, "rationale": rationale, "t": tension_id},
        )
        # Requeue contradict for every entity still carrying a live claim on this
        # attribute, + an attribute-scoped cluster repair (mirrors review.py).
        entity_ids = sorted(
            str(r[0])
            for r in conn.execute(
                text(
                    "SELECT DISTINCT entity_id FROM km.claims"
                    " WHERE attribute_id = :a AND superseded_by IS NULL"
                ),
                {"a": attribute_id},
            )
        )
        if entity_ids:
            # Batched fan-out (OI-32): a common attribute (≥~59 entities) would overflow the
            # jobs_dedupe_uniq btree tuple and roll back this suppress transaction. ≤cap → 1 job.
            enqueue_contradict_for_entities(conn, entity_ids, nonce=nonce)
        enqueue(
            conn,
            "cluster",
            doc_id=None,
            payload={"attribute_id": str(attribute_id), "rerun": nonce},
        )
        audit(
            conn,
            actor=user.user_id,
            action="tension.suppress_attribute",
            ref={"tension_id": str(tension_id), "attribute_id": str(attribute_id), "note": note},
        )
    return {
        "tension_id": str(tension_id),
        "attribute_id": str(attribute_id),
        "attribute_status": "suppressed",
    }
