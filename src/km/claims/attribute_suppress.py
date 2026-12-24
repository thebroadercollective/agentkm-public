"""Attribute SUPPRESSION + reversal (session-39 Package 1, review disposition MF-3).

**Why this exists.** Before born-canonical mints, a garbage attribute had exactly two exits:
reject its ``attribute_proposal`` review item (``api/review.py``'s
``_effect_attribute_proposal``), or suppress it from a tension
(``POST /tensions/{id}/suppress-attribute``). Package 1 removes the first for lint-passing
mints — they never file a proposal — and the second needs a tension to exist. A garbage
CANONICAL attribute that has not yet produced a tension would have had NO suppression lane at
all. This module is that lane, and it is the reason born-canonical is a defensible policy
rather than a one-way door.

**Semantics** (Design §5.2 suppression list): a suppressed attribute is *bound but dark*. It
keeps its claims, and the exact-match arms of :func:`km.claims.resolve.resolve_attribute` will
keep binding new claims to it (they exclude only ``merged``) — it simply stops feeding the
contradiction engine, which joins ``attributes.status='canonical'``. Suppression is NOT
deletion and NOT a merge; nothing is rebound and no tension row is ever deleted (M30).

**Invariant 3.** ``actor`` is a required human identity, every act writes an audit row, and
every act is reversible from that row: the audit ref carries ``prior_status``, which is the
whole reversal payload. Effect + requeue + audit happen in ONE transaction (Global constraint
6), mirroring the tension route's effect body minus the tension retire.
"""

from __future__ import annotations

import json
import uuid
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from km.orchestrator.core import enqueue, enqueue_contradict_for_entities

__all__ = ["suppress_attribute", "suppress_impact", "unsuppress_attribute"]

#: Statuses a suppression may act on. A ``merged`` tombstone is refused because suppressing it
#: would strand its winner's rebound claims' provenance story, and an already-``suppressed``
#: row is refused because a second suppress would record ``prior_status='suppressed'`` and make
#: the reversal a no-op — a silently unreversible act.
SUPPRESSIBLE = ("canonical", "proposed")


def _audit(conn: Connection, actor: str, action: str, ref: dict) -> int:
    return conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref) "
            "VALUES (:actor, :action, CAST(:ref AS jsonb)) RETURNING id"
        ),
        {"actor": actor, "action": action, "ref": json.dumps(ref, default=str)},
    ).scalar_one()


def _live_entity_ids(conn: Connection, attribute_id: UUID) -> list[str]:
    return sorted(
        str(r[0])
        for r in conn.execute(
            text(
                "SELECT DISTINCT entity_id FROM km.claims"
                " WHERE attribute_id = :a AND superseded_by IS NULL"
            ),
            {"a": attribute_id},
        )
    )


def _requeue(conn: Connection, attribute_id: UUID, *, nonce: str) -> tuple[int, list[str]]:
    """Contradict for every entity still carrying a live claim + one attribute-scoped cluster
    repair. Both fire UNCONDITIONALLY — the same pair the tension route fires, for the same
    reason: the attribute's canonical status changed, and both consumers key off it. For a
    ``proposed`` attribute the contradict requeue is a cheap no-op (the engine joins canonical
    only); uniformity beats a special case nobody will remember."""
    entity_ids = _live_entity_ids(conn, attribute_id)
    jobs = 0
    if entity_ids:
        # Batched fan-out (OI-32): a common attribute (>=~59 entities) would overflow the
        # jobs_dedupe_uniq btree tuple and roll back this whole transaction.
        jobs += enqueue_contradict_for_entities(conn, entity_ids, nonce=nonce)
    if enqueue(
        conn, "cluster", doc_id=None, payload={"attribute_id": str(attribute_id), "rerun": nonce}
    ):
        jobs += 1
    return jobs, entity_ids


def suppress_impact(conn: Connection, attribute_id: UUID) -> dict[str, Any]:
    """READ-ONLY impact of suppressing ``attribute_id`` — the ``--dry-run`` payload."""
    row = (
        conn.execute(
            text(
                "SELECT canonical_name, status, minted_by FROM km.attributes"
                " WHERE attribute_id = :a"
            ),
            {"a": attribute_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise ValueError(f"no attribute {attribute_id}")
    claims = conn.execute(
        text("SELECT count(*) FROM km.claims WHERE attribute_id = :a AND superseded_by IS NULL"),
        {"a": attribute_id},
    ).scalar_one()
    entity_ids = _live_entity_ids(conn, attribute_id)
    return {
        "attribute_id": str(attribute_id),
        "canonical_name": row["canonical_name"],
        "status": row["status"],
        "minted_by": row["minted_by"],
        "live_claims": int(claims),
        "entities": len(entity_ids),
    }


def suppress_attribute(
    conn: Connection, *, attribute_id: UUID, actor: str, reason: str | None = None
) -> dict[str, Any]:
    """Set ``status='suppressed'``, audit, and requeue — ONE transaction (caller's).

    Raises ``ValueError`` for an unknown attribute or a status outside :data:`SUPPRESSIBLE`;
    the message always names the ACTUAL status so the operator is not left guessing.
    """
    row = (
        conn.execute(
            text(
                "SELECT canonical_name, status, minted_by FROM km.attributes"
                " WHERE attribute_id = :a FOR UPDATE"
            ),
            {"a": attribute_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise ValueError(f"no attribute {attribute_id}")
    if row["status"] not in SUPPRESSIBLE:
        raise ValueError(
            f"attribute {attribute_id} is status={row['status']!r}; only "
            f"{'/'.join(SUPPRESSIBLE)} attributes can be suppressed"
        )
    conn.execute(
        text("UPDATE km.attributes SET status = 'suppressed' WHERE attribute_id = :a"),
        {"a": attribute_id},
    )
    nonce = uuid.uuid4().hex
    jobs, entity_ids = _requeue(conn, attribute_id, nonce=nonce)
    ref = {
        "attribute_id": str(attribute_id),
        "canonical_name": row["canonical_name"],
        # THE reversal payload: `unsuppress` restores exactly this, never a guessed default.
        "prior_status": row["status"],
        "reason": reason,
        "minted_by": row["minted_by"],
        "affected_entity_ids": entity_ids,
    }
    audit_id = _audit(conn, actor, "attribute.suppress", ref)
    return {**ref, "audit_id": audit_id, "jobs_enqueued": jobs}


def unsuppress_attribute(conn: Connection, *, audit_ref: dict, actor: str) -> dict[str, Any]:
    """Restore the ``prior_status`` recorded by a prior :func:`suppress_attribute`.

    Deliberately keyed on the AUDIT ROW (the ``attributes unmerge`` pattern), not on a bare
    attribute id: the prior status is knowledge only the suppression act had, and reading it
    from the audit trail is what makes the reversal exact instead of an assumption that every
    suppressed attribute used to be canonical.
    """
    attribute_id = uuid.UUID(str(audit_ref["attribute_id"]))
    prior_status = str(audit_ref.get("prior_status") or "canonical")
    if prior_status not in SUPPRESSIBLE:
        raise ValueError(f"audit ref carries prior_status={prior_status!r}, refusing to restore it")
    row = (
        conn.execute(
            text("SELECT status FROM km.attributes WHERE attribute_id = :a FOR UPDATE"),
            {"a": attribute_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise ValueError(f"no attribute {attribute_id}")
    if row["status"] != "suppressed":
        raise ValueError(
            f"attribute {attribute_id} is status={row['status']!r}, not 'suppressed' —"
            " nothing to reverse (was it already unsuppressed, or merged since?)"
        )
    conn.execute(
        text("UPDATE km.attributes SET status = :st WHERE attribute_id = :a"),
        {"st": prior_status, "a": attribute_id},
    )
    nonce = uuid.uuid4().hex
    jobs, entity_ids = _requeue(conn, attribute_id, nonce=nonce)
    ref = {
        "attribute_id": str(attribute_id),
        "restored_status": prior_status,
        "affected_entity_ids": entity_ids,
    }
    audit_id = _audit(conn, actor, "attribute.unsuppress", ref)
    return {**ref, "audit_id": audit_id, "jobs_enqueued": jobs}
