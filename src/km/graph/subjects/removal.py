"""LANE L2's REMOVAL RULES (CONTRACT-K3 section 6; PLAN-W11DEL r1 section 3 P-1 .. P-9, AL-2.1 .. AL-2.8; DESIGN-KG r1.6 1.9):
the three rows of km.graph.contract.removal.K3_RULES this lane owns, each with its READ (P-8).

  entity_mentions     BEFORE  the rows of the removed documents' passages go (they go with the chunk, R-147-71), on both
                              policies.
  entities.standing   AFTER   SHARED: every row that lost a fact, a relation or a mention and has none of the first two
                              left is RETIRED (km.graph.subjects.retire:retire_entities, with AL-2.2's closure).
                              PERSONAL: writes nothing and returns the retire set under ids[RETIRE_SET_LABEL]; the
                              personal store's own rule (km.removal.rules_personal:rule_entities) hard-deletes it.
  admission_ledger    AFTER   SHARED: kept (a RECORD, REM-1); the retirement row above is its new row; every VECTOR held
                              in a before-image of the removed document's rows is deleted (R-147-71).
                              PERSONAL: the store's rows of the removed document's subject rows whose subject is gone
                              or whose name key no live mention of the store carries any more are deleted.

THE LEVER. A SHARED removal runs only while [removal].retire_unevidenced is on (the removal core refuses otherwise:
km.removal.core._levers_missing), so the standing rule reads no lever. THE READER CENSUS (AL-2.4) is the removal core's
to ask before it runs at all, beside its PENDING-rule refusal (km.graph.subjects.census.pending; a fragment for lane
DEL-1 in lane L2's hand-back): a rule that refused mid-plan would fail every document instead. Every rule runs inside the
core's transaction (P-5), never commits, and is idempotent (P-6)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping

from sqlalchemy import Connection, text

from km.graph.contract.removal import (
    RETIRE_SET_LABEL,
    RemovalPolicy,
    RemovalScope,
    RuleResult,
)

__all__ = [
    "admission_ledger_read",
    "admission_ledger_rule",
    "mentions_read",
    "mentions_rule",
    "standing_read",
    "standing_rule",
]

_ACTOR_REASON = "entities.removal"


def _p(scope: RemovalScope) -> dict[str, object]:
    return {
        "docs": [str(d) for d in scope.doc_ids],
        "chunks": [str(c) for c in scope.chunk_ids],
        "ids": [str(e) for e in scope.entity_ids],
    }


# --- km.entity_mentions (BEFORE) --------------------------------------------------------------------------------------

_MENTIONS_OF_SQL = (
    " FROM km.entity_mentions m WHERE (m.doc_id = ANY(CAST(:docs AS uuid[]))"
    " OR m.chunk_id = ANY(CAST(:chunks AS uuid[])))"
)


def mentions_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    """The removed documents' mention rows go (by document and by passage: a re-ingest in place keeps the documents
    row). On a personal store row-level security keeps the delete to the store in scope."""
    n = conn.execute(text("DELETE" + _MENTIONS_OF_SQL), _p(scope)).rowcount
    return RuleResult("entity_mentions", counts={"entity_mentions.deleted": n})


def mentions_read(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    """P-8: the removed documents' mention rows left (0 after the rule)."""
    n = int(conn.execute(text("SELECT count(*)" + _MENTIONS_OF_SQL), _p(scope)).scalar_one())
    return {"entity_mentions.left": n}


# --- entities.standing (AFTER) ----------------------------------------------------------------------------------------


def _personal_set(conn: Connection, scope: RemovalScope) -> list[uuid.UUID]:
    from km.removal.rules_personal import (
        retirement_set,  # the personal store's own closure, unchanged
    )

    assert scope.store is not None
    return sorted(retirement_set(conn, scope.store, scope.entity_ids), key=str)


def standing_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    """SHARED: retire every judged row left with no fact and no relation (AL-2.2, R-147-79). PERSONAL: write nothing,
    return the retire set (the merged rows that go with their survivor included) under ids[RETIRE_SET_LABEL]."""
    if scope.policy is RemovalPolicy.PERSONAL:
        got = _personal_set(conn, scope)
        return RuleResult(
            "entities",
            counts={RETIRE_SET_LABEL: len(got)},
            ids={RETIRE_SET_LABEL: tuple(str(e) for e in got)},
        )
    if not scope.entity_ids:
        return RuleResult("entities")
    from km.graph.subjects.retire import retire_unheld

    judged = _not_held(conn, scope)
    if not judged:
        return RuleResult("entities")
    # the held read again AFTER the rows' locks (REVIEW-L2-continuation m-11): retire_unheld's read is the one of record
    return retire_unheld(
        conn, judged, actor=scope.actor, reason=_ACTOR_REASON, touched=scope.touched
    )


def _not_held(conn: Connection, scope: RemovalScope) -> list[uuid.UUID]:
    """The scope's judged rows less those another document's in-flight re-ingest still lists (W-r1 A3.4: its own hook
    judges them; km.graph.subjects.retire.held_ids)."""
    from km.graph.subjects.retire import held_ids

    held = held_ids(conn)
    return [e for e in scope.entity_ids if e not in held]


def standing_read(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    """P-8. SHARED: the judged rows a further run would still retire (0 after the rule: idempotence as the proof) and
    the judged rows now retired. PERSONAL: the rows a further run would still return."""
    if scope.policy is RemovalPolicy.PERSONAL:
        return {"entities.retirable": len(_personal_set(conn, scope))}
    from km.graph.subjects.retire import retire_set

    retired = int(
        conn.execute(
            text(
                "SELECT count(*) FROM km.entities WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
                " AND standing = 'retired'"
            ),
            _p(scope),
        ).scalar_one()
    )
    return {
        "entities.retirable": len(retire_set(conn, _not_held(conn, scope))),
        RETIRE_SET_LABEL: retired,
    }


# --- km.admission_ledger (AFTER) --------------------------------------------------------------------------------------

#: PERSONAL: the store's ledger rows that the removed document alone held: a row whose subject is gone (the hard delete,
#: the merged rows that went with their survivor included: they are in no scope), or a row of the removed document's
#: subject rows whose (language, name key) no live mention of the store carries any more. Row-level security keeps both
#: to the store in scope.
_PERSONAL_GONE_SQL = (
    " FROM km.admission_ledger l WHERE (l.entity_id IS NOT NULL"
    " AND NOT EXISTS (SELECT 1 FROM km.entities e WHERE e.entity_id = l.entity_id))"
    " OR (l.entity_id = ANY(CAST(:ids AS uuid[]))"
    " AND NOT EXISTS (SELECT 1 FROM km.entity_mentions m WHERE m.entity_id = l.entity_id"
    " AND m.language = l.language AND m.name_key = l.name_key))"
)
_SHARED_VECTORS_SQL = (
    " FROM km.admission_ledger l WHERE l.entity_id = ANY(CAST(:ids AS uuid[]))"
    " AND l.before_vector IS NOT NULL"
)


def admission_ledger_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    """SHARED: the ledger is kept (REM-1); the vector held in any before-image of the removed document's subject rows
    is deleted (DESIGN-KG 1.9 r1.3). PERSONAL: the rows the document alone held are deleted."""
    p = _p(scope)
    if not scope.entity_ids:
        return RuleResult("admission_ledger")
    if scope.policy is RemovalPolicy.PERSONAL:
        n = conn.execute(
            text("DELETE FROM km.admission_ledger l2 WHERE l2.ledger_id IN (SELECT l.ledger_id"
                 + _PERSONAL_GONE_SQL + ")"),
            p,
        ).rowcount  # fmt: skip
        return RuleResult("admission_ledger", counts={"admission_ledger.deleted": n})
    n = conn.execute(
        text("UPDATE km.admission_ledger SET before_vector = NULL WHERE ledger_id IN (SELECT l.ledger_id"
             + _SHARED_VECTORS_SQL + ")"),
        p,
    ).rowcount  # fmt: skip
    return RuleResult("admission_ledger", counts={"admission_ledger.vectors_deleted": n})


def admission_ledger_read(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    """P-8: SHARED, the before-image vectors left on the removed document's subject rows (0 after the rule); PERSONAL,
    the rows the document alone held that are left (0 after the rule)."""
    if not scope.entity_ids:
        return {"admission_ledger.left": 0}
    sql = _PERSONAL_GONE_SQL if scope.policy is RemovalPolicy.PERSONAL else _SHARED_VECTORS_SQL
    n = int(conn.execute(text("SELECT count(*)" + sql), _p(scope)).scalar_one())
    return {"admission_ledger.left": n}
