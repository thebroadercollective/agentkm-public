"""WHAT THE GRAPH IS AND WHAT A SHADOW CELL WOULD MAKE OF IT: two reads (DESIGN-KG r1.6 1.5.6, 1.5.6c g3, 1.11).

:func:`applied_digest` is over the rows as they stand, by the mentions each holds: what was joined, whoever joined it. A
shadow decision is not in it, because it changed nothing. :func:`would_be_joins` is over the log: each SAME that was decided
and not applied, one pair a decision (a closure over them would claim joins nobody decided)."""

from __future__ import annotations

import hashlib
import uuid

from sqlalchemy import Connection, text

from km.graph.contract.fragments import DECISION_PAIR_SQL
from km.graph.contract.vocab import LINK_VERDICTS, MERGE_CELLS, require
from km.graph.link.ledger import COMMITTED_SQL, REFUSED_ROW_SQL, UNHEARD_ROW_SQL

__all__ = ["applied_digest", "sample", "would_be_joins"]

_PARTITION_SQL = text(
    "SELECT encode(sha256(convert_to(string_agg(m.chunk_id::text || chr(31) || m.surface, chr(30)"
    " ORDER BY m.chunk_id, m.surface COLLATE \"C\"), 'UTF8')), 'hex') AS thing FROM km.entity_mentions m"
    " JOIN km.entities e USING (entity_id) WHERE e.merged_into IS NULL GROUP BY m.entity_id ORDER BY 1"
)
_SAME_SQL = text(
    "SELECT decision_id FROM km.link_decisions WHERE cell = :c AND verdict = 'same' AND merge_audit_id IS NULL"
    # D-3155 (re-review m-a): a SAME the commit refused and only logged is no decision a join was owed to
    f" AND evidence_lost_at IS NULL AND NOT {REFUSED_ROW_SQL} AND {COMMITTED_SQL.format('')} ORDER BY decision_id"
)


def applied_digest(conn: Connection) -> str:
    """One sha256 for the partition of the mentions into things: equal on two stores iff the same mentions are together.
    Ids of rows do not enter."""
    h = hashlib.sha256()
    for thing in conn.execute(_PARTITION_SQL).scalars():
        h.update(thing.encode("ascii") + b"\n")
    return h.hexdigest()


_SAMPLE_SQL = text(
    "SELECT decision_id FROM km.link_decisions WHERE cell = :c AND verdict = :v AND veto IS NULL AND evidence_lost_at IS NULL"
    # D-3155 (REVIEW-unheard m3, m-a): the decided answers only, as `link status` counts them
    f" AND NOT {UNHEARD_ROW_SQL} AND NOT {REFUSED_ROW_SQL} AND {COMMITTED_SQL.format('')}"
    " ORDER BY md5(:seed || evidence_hash || LEAST(name_key_a, name_key_b) || GREATEST(name_key_a, name_key_b)), decision_id"
    " LIMIT :n"
)


def sample(conn: Connection, cell: str, verdict: str, *, n: int, seed: str) -> list[int]:
    """``n`` of the model's decisions of one cell, for a change-triggered check (OWN.04): the same draw from the same log on
    any copy of the store. A split marked unheard and an answer the commit only logged are not drawn (D-3155)."""
    require(cell, MERGE_CELLS, "merge cell")
    require(verdict, LINK_VERDICTS, "link_decisions.verdict")
    return list(
        conn.execute(_SAMPLE_SQL, {"c": cell, "v": verdict, "seed": seed, "n": n}).scalars()
    )


def would_be_joins(conn: Connection, cell: str) -> dict[int, tuple[uuid.UUID, uuid.UUID]]:
    """{decision id: the two live rows it would join}; a pair that is one row today is left out."""
    ids = list(conn.execute(_SAME_SQL, {"c": require(cell, MERGE_CELLS, "merge cell")}).scalars())
    rows = conn.execute(text(DECISION_PAIR_SQL), {"decision_ids": ids})
    return {r.decision_id: (r.entity_a, r.entity_b) for r in rows if r.entity_a != r.entity_b}
