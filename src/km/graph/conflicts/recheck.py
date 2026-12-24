"""M-6's trigger (DESIGN-KG 1.8.2 RE-EVALUATION): queue contradict for subjects whose pairs must be judged again. The act
itself is the next run's. Callers: a property category or a hide that changed (lane L4), a link that went with its last
passage (``removal``), a revert (``acts``), a gate that was lit (``gates``), and the operator (``km conflicts recheck``).
Nothing is queued while the acts are off."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy import Connection, text

from km.graph.conflicts import classes as K
from km.graph.conflicts import plane

__all__ = ["owed", "shown_or_held", "subjects", "subjects_where"]

ACTION = "conflict.recheck"


def subjects(conn: Connection, entity_ids: Iterable[uuid.UUID], *, nonce: str | None = None) -> int:
    """Queue the subjects; the number of jobs inserted. ``nonce`` names the change, so one change queues once."""
    from km.orchestrator.core import enqueue_contradict_for_entities

    ids = sorted({str(e) for e in entity_ids})
    if not ids or not plane.acts_on():
        return 0
    return enqueue_contradict_for_entities(conn, ids, nonce=nonce or f"conflict-{uuid.uuid4()}")


def subjects_where(
    conn: Connection, query: str | Any, params: dict[str, Any], *, nonce: str
) -> int:
    """:func:`subjects` for the subjects a caller's statement reads (one entity id a row). Neither the statement nor the
    enqueue runs while the acts are off: a writer outside this package asks here, never the switch itself (C-7)."""
    if not plane.acts_on():
        return 0
    stmt = text(query) if isinstance(query, str) else query
    return subjects(conn, [r[0] for r in conn.execute(stmt, params)], nonce=nonce)


#: The subjects of tensions: the ones the row names and the ones its two facts stand on now (a merge moves the facts).
_SUBJECTS = (
    "SELECT DISTINCT u.e FROM km.tensions t LEFT JOIN km.conflict_acts a ON a.act_id = t.machine_act_id"
    " CROSS JOIN LATERAL (SELECT unnest(t.entity_ids) AS e UNION SELECT c.entity_id FROM km.claims c"
    " WHERE c.claim_id = ANY(t.pole_claims)) u WHERE t.retracted_at IS NULL AND {which}"
)
#: Held for a re-run; or judged once and left with no machine state by a machine's revert, in no person's hands.
_OWED = (
    "((t.machine_state = 'held' AND t.needs_reeval AND a.evidence ->> 'held_reason' = ANY(CAST(:w AS text[])))"
    " OR (t.machine_state IS NULL AND EXISTS (SELECT 1 FROM km.conflict_acts x WHERE x.tension_id = t.tension_id)"
    " AND NOT {person}))"
)


def shown_or_held(conn: Connection, cell: str) -> list[uuid.UUID]:
    """The subjects of a cell's standing GENUINE pairs, and of the pairs the show mask held (C-5): what a gate lit now lets
    the next run act on, with the verdict already given (no model call)."""
    which = (
        "a.cell = :c AND ((a.verdict = 'genuine' AND t.machine_state IN ('held', 'disclosed', 'preferred'))"
        " OR (t.machine_state = 'held' AND a.evidence ->> 'held_reason' = :mask))"
    )
    return list(
        conn.execute(
            text(_SUBJECTS.format(which=which)), {"c": cell, "mask": K.HELD_MASK}
        ).scalars()
    )


def owed(conn: Connection, *, actor: str, reason: str) -> dict[str, Any]:
    """Every subject with a pair that is owed a comparison (:data:`_OWED`); first, every pair shown under a certificate its
    cell no longer has is taken down. One audit row."""
    from km.graph.conflicts import acts

    if not reason.strip():
        raise ValueError("a recheck needs a reason")
    acts.lock_gates(conn, exclusive=True)
    unshown = acts.unshow_outlived(conn, plane.read_gates(conn), trigger="recheck")
    which = _OWED.format(person=acts.person_touched_sql("t"))
    ids = list(
        conn.execute(text(_SUBJECTS.format(which=which)), {"w": sorted(K.HELD_FOR_RERUN)}).scalars()
    )
    jobs = subjects(conn, ids)
    ref = {"subjects": len(ids), "jobs": jobs, "unshown": unshown, "reason": reason.strip()}
    conn.execute(
        text("INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb))"),
        {"a": actor, "ac": ACTION, "r": json.dumps(ref)},
    )
    return {"subjects": len(ids), "jobs": jobs, "unshown": unshown}
