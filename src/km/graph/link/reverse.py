"""TAKING THE LINK STAGE'S MERGES BACK (DESIGN-KG r1.6 1.5.5, 1.5.6: every merge is logged and reversible one at a time or per
cell; 1.5.7). One command a cell: its gate goes dark first, so that nothing is merged behind the act; then its merges in
force are undone, newest first, each in its own transaction by its own reversal record.

A MERGE ON TOP. A merge whose survivor was merged away since can be undone only after that later one. Where the later one is
the link stage's, in whatever cell, it is taken back first and counted ('unwound'): its decision stays in the log and the
pair is applied again when it is next proposed, if its own cell still may. Where it is anybody else's (a person's, above
all), THIS merge is left as it is and named: a machine undoes no person's act (P-2).

A person's own reversal of one merge is `km entities unmerge`, unchanged; the decision learns of it
(:func:`km.graph.link.moves.stamp_reversal`) and the two are never joined by machine again."""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Connection, Engine, text

from km.claims.merge import _lock_entities, unmerge_entities
from km.graph.contract.rows import Touched
from km.graph.link import moves
from km.graph.link.apply import IdentityFlags
from km.graph.link.cells import darken

__all__ = ["Reversed", "reverse_cell", "take_back"]


@dataclass
class Reversed:
    counts: Counter[str] = field(default_factory=Counter)
    #: the decisions whose merge stands because somebody else's merge is on top of it
    left: list[int] = field(default_factory=list)


_MERGE_SQL = text(
    "SELECT a.id, a.ref, d.decision_id FROM km.audit_log a JOIN km.link_decisions d ON d.merge_audit_id = a.id"
    " WHERE a.id = :m AND a.action = 'entity.merge'"
)
_ROW_SQL = text("SELECT status, merged_into FROM km.entities WHERE entity_id = CAST(:e AS uuid)")
#: The merge that took this row away: the newest one that names it as the loser.
_ON_TOP_SQL = text(
    "SELECT max(a.id) AS id, (SELECT count(*) FROM km.link_decisions d WHERE d.merge_audit_id = max(a.id)) AS ours"
    " FROM km.audit_log a WHERE a.action = 'entity.merge' AND a.ref ->> 'loser' = CAST(:e AS text)"
)
#: Both ends of a merge and every row above them: locked in one sorted pass, as every other writer locks (M31).
_LINE_SQL = text(
    "WITH RECURSIVE line AS (SELECT CAST(x.id AS uuid) AS entity_id FROM km.audit_log a"
    " CROSS JOIN LATERAL (VALUES (a.ref ->> 'winner'), (a.ref ->> 'loser')) AS x(id) WHERE a.id = :m"
    " UNION SELECT e.merged_into FROM km.entities e JOIN line USING (entity_id) WHERE e.merged_into IS NOT NULL)"
    " SELECT entity_id FROM line"
)
_CLOSE_SQL = text(
    "UPDATE km.link_decisions SET reverted_audit_id = (SELECT max(id) FROM km.audit_log"
    " WHERE action = 'entity.unmerge' AND ref ->> 'winner' = CAST(:w AS text) AND ref ->> 'loser' = CAST(:l AS text))"
    " WHERE decision_id = :d AND reverted_audit_id IS NULL"
)


def take_back(
    conn: Connection,
    merge_audit_id: int,
    *,
    actor: str,
    by: str,
    flags: IdentityFlags,
    out: Reversed,
    touched: Touched | None = None,
) -> bool:
    """Undo one merge of the link stage, and first every one of its own on top of it; True when the merge is out of force
    (undone here; undone before; or its row is retired: counted, nothing written). False, and NOTHING written: somebody
    else's merge is on top. ``touched``: the transaction's collector where it does more than this; None: the listed-only
    mentions are reconciled here, once for the whole chain (OI-1349)."""
    _lock_entities(conn, sorted(conn.execute(_LINE_SQL, {"m": merge_audit_id}).scalars(), key=str))
    chain: list[Any] = []
    at: int | None = merge_audit_id
    while at is not None:
        m = conn.execute(_MERGE_SQL, {"m": at}).one()
        chain.append(m)
        _lock_entities(conn, [m.ref["winner"], m.ref["loser"]])
        loser = conn.execute(_ROW_SQL, {"e": m.ref["loser"]}).one()
        winner = conn.execute(_ROW_SQL, {"e": m.ref["winner"]}).one()
        if loser.status != "merged" or str(loser.merged_into) != m.ref["winner"]:
            chain.pop()
            if at == merge_audit_id:
                out.counts["not_in_force"] += 1
                return True
            break
        if winner.merged_into is None:
            break
        top = conn.execute(_ON_TOP_SQL, {"e": m.ref["winner"]}).one()
        if top.id is None or not top.ours or top.id in {c.id for c in chain}:
            out.left.append(chain[0].decision_id)
            out.counts["left_under_anothers_merge"] += 1
            return False
        at = top.id
    if moves.retired_in_line(conn, loser=uuid.UUID(chain[0].ref["loser"])) is not None:
        # not in force (km.graph.link.moves.refuse_retired): there is nothing to take back, and a rule does not fail on it
        out.counts["not_in_force_retired"] += 1
        return True
    names = Touched() if touched is None else touched
    for m in reversed(chain):
        unmerge_entities(
            conn,
            audit_ref=dict(m.ref),
            actor=actor,
            by=by,
            graph=flags.graph,
            touched=names,
            **flags.kw(),
        )
        ends = {"w": m.ref["winner"], "l": m.ref["loser"], "d": m.decision_id}
        conn.execute(_CLOSE_SQL, ends)  # a record without mentions or keys stamps nothing itself
        out.counts["undone" if m.id == merge_audit_id else "unwound"] += 1
    if touched is None:
        from km.graph.subjects.listed import reconcile_touched

        reconcile_touched(conn, names, levers=flags.graph, actor=actor)
    return True


_CELL_MERGES_SQL = text(
    "SELECT merge_audit_id FROM km.link_decisions WHERE cell = :c AND merge_audit_id IS NOT NULL"
    " AND reverted_audit_id IS NULL ORDER BY merge_audit_id DESC"
)


def reverse_cell(
    engine: Engine, cell: str, *, actor: str, reason: str, toml: Mapping[str, Any]
) -> Reversed:
    """THE ONE COMMAND (module docstring). Run again, it goes on where it was stopped."""
    out = Reversed()
    flags = IdentityFlags.read(toml)
    with engine.begin() as conn:
        darken(conn, cell, actor=actor, reason=reason)
    with engine.connect() as conn:
        merges = list(conn.execute(_CELL_MERGES_SQL, {"c": cell}).scalars())
    for m in merges:
        with engine.begin() as conn:
            # an earlier step may have unwound it
            take_back(conn, m, actor=actor, by="run", flags=flags, out=out)
    return out
