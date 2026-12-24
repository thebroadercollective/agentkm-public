"""THE AFTER-RELATE HOOK OF A RE-INGEST IN PLACE (PLAN-W11DEL r1 AL-2.6, X-8; W-r1 A3.4; CONTRACT-K3 3.7 THE JUDGED-ENTITY
LIST; km.graph.contract.removal.JUDGED_ENTITIES_META_KEY).

A re-ingest in place (ACT-I) tears a document's claim layer down (lane DEL-4's teardown, which records the subject rows it
took evidence from under documents.meta[JUDGED_ENTITIES_META_KEY]) and builds it again through resolve and relate. An
entity is judged ONLY AFTER that document's resolve and relate have committed: so in relate's own commit, after its
writes, this hook reads the list, REMOVES THE KEY ALWAYS, and, only while [removal].retire_unevidenced is on, retires the
listed rows that the new layer left with no fact and no relation (km.graph.subjects.retire.retire_entities, with
AL-2.2's closure). A chain that never reaches relate leaves the key; the sweep (sweep_unevidenced) is the net.

A PERSONAL store never retires (its delete hard-deletes, AL-2.2): there the key is removed and nothing is judged. The
lever is read from the stage's own config view (km.graph.contract.levers.removal_levers, CONTRACT-K3 3.5); the reader
census must be complete before the hook acts (km.graph.subjects.census.require_ready, AL-2.4)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from typing import Any, Final

from sqlalchemy import Connection, text

from km.graph.contract.ids import unique_uuids
from km.graph.contract.removal import JUDGED_ENTITIES_META_KEY, RuleResult
from km.graph.contract.rows import Touched
from km.graph.errors import ContractViolation

__all__ = ["HOOK_REASON", "judge_after_relate", "judged_list"]

#: the label of the hook's retirements (their admission_ledger evidence and audit rows)
HOOK_REASON: Final = "entities.reingest"

_READ_SQL = text("SELECT meta -> :k FROM km.documents WHERE doc_id = :d")
_DROP_SQL = text("UPDATE km.documents SET meta = meta - :k WHERE doc_id = :d AND meta ? :k")


def judged_list(conn: Connection, doc_id: uuid.UUID) -> tuple[uuid.UUID, ...]:
    """The judged-entity list a teardown left on the document (sorted, unique), or () when there is none. A value that is
    not a JSON array of entity ids is refused (the teardown writes ids only: anything else is a defect, never data)."""
    row = conn.execute(_READ_SQL, {"k": JUDGED_ENTITIES_META_KEY, "d": doc_id}).first()
    raw = row[0] if row is not None else None
    if raw is None:
        return ()
    value = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(value, list):
        raise ContractViolation("the judged-entity list: a JSON array of entity ids")
    try:
        return unique_uuids(value, "entity_ids")
    except (ValueError, TypeError) as exc:
        raise ContractViolation("the judged-entity list: a JSON array of entity ids") from exc


def judge_after_relate(
    conn: Connection,
    toml: Mapping[str, Any],
    doc_id: uuid.UUID,
    judged: tuple[uuid.UUID, ...],
    *,
    actor: str,
    touched: Touched | None = None,
) -> RuleResult | None:
    """In relate's commit, AFTER its writes: remove the key ALWAYS; retire the judged rows left with no evidence only
    while [removal].retire_unevidenced is on and on the corpus plane. ``judged`` is :func:`judged_list`'s read, taken at
    the start of the commit (so that the caller locks those rows with its own, sorted, before its first write).
    ``touched``: the commit's collector (OI-1349)."""
    conn.execute(_DROP_SQL, {"k": JUDGED_ENTITIES_META_KEY, "d": doc_id})
    if not judged:
        return None
    from km.graph.subjects import retire

    if not retire.retire_unevidenced_on(toml) or retire._personal():
        return None
    from km.graph.subjects.census import require_ready

    require_ready()
    # W-r1 A3.4 across documents: a row ANOTHER document's in-flight re-ingest also listed is that document's hook's to
    # judge (this document's own key is gone above, so it holds nothing here).
    held = retire.held_ids(conn)
    judged = tuple(j for j in judged if j not in held)
    if not judged:
        return None
    # the held read again AFTER the rows' locks (REVIEW-L2-continuation m-11): retire_unheld's read is the one of record
    return retire.retire_unheld(conn, judged, actor=actor, reason=HOOK_REASON, touched=touched)
