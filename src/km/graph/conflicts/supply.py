"""THE SUPPLY COUNT (DESIGN-KG 1.8.4; R-147-47, R-147-89, R-147-135): how many real conflicts the plane has raised, per
cell, and whether that is enough for showing or superseding ever to be read. A COUNT, never a verdict; it switches nothing.

RAISED = the pairs that stand GENUINE: shown, superseded, or held with that verdict because the cell may not show.
REPLACEMENTS = those of them the machine replaces, or would if ':supersede' were lit: document evidence that code checked
names one winner, no authority and no person forbids it (``detect._replaces``, recorded on the act as ``replaceable``), and
the act was taken under the plane as it is now. One pair counts once, whatever was written on it since. Nothing else is a
replacement: no set-aside, no hold, no act taken because the serve was down.

After each detection run one ``conflict.supply`` audit row per cell the run raised in, and while a cell is below either
readable supply the degradation ``claims.conflict_supply_too_small`` (one throttled row carrying every such cell with both
numbers): the state is never silent. Both numbers and both bars stand in that row, in `km status`, in `km conflicts
status` / `supply` and in the gate tool's refusal: they are the owner's notice.

THE PLANTED DOCUMENTS never count as natural (KG-REQ R4-D1, bucket D). Code does not know them: the operator's count
(``km conflicts supply --exclude-doc-sha-file``) takes the list, and a count made without one says so. THE NOTICE to the
owner at every count is the controller's (R-147-89)."""

from __future__ import annotations

import json
from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection, text

from km.graph.conflicts import plane
from km.graph.conflicts.acts import person_touched_sql
from km.graph.contract.vocab import ADMIT_CELLS

if TYPE_CHECKING:  # pragma: no cover
    from km.graph.conflicts.detect import Run

__all__ = ["MIN_RAISED", "MIN_REPLACEMENTS", "Supply", "count", "record", "record_after_run"]

#: Fewer raised conflicts than this cannot be read: show and supersede stay off in the cell (R-147-89, "about 85").
MIN_RAISED = 85
#: Fewer machine replacements than this: replacing by machine waits (R-147-135, "about 260 machine replacements read a
#: language"; the least that could read it is 257, R-147-89).
MIN_REPLACEMENTS = 260
ACTION = "conflict.supply"
DEGRADATION = "claims.conflict_supply_too_small"


@dataclass(frozen=True)
class Supply:
    cell: str
    raised: int
    excluded: int
    replacements: int

    @property
    def too_small(self) -> bool:
        return self.raised < MIN_RAISED

    @property
    def supersede_waits(self) -> bool:
        return self.too_small or self.replacements < MIN_REPLACEMENTS


_RAISED_SQL = text(
    "SELECT a.cell, count(*) FILTER (WHERE NOT x.planted) AS raised, count(*) FILTER (WHERE x.planted) AS excluded,"
    " count(*) FILTER (WHERE NOT x.planted AND a.evidence ? 'replaceable' AND a.config_sha = :sha"
    f" AND NOT {person_touched_sql('t')}) AS replacements"
    " FROM km.tensions t JOIN km.conflict_acts a ON a.act_id = t.machine_act_id"
    " CROSS JOIN LATERAL (SELECT EXISTS (SELECT 1 FROM km.documents d WHERE d.sha256 = ANY(CAST(:x AS text[]))"
    " AND d.doc_id::text IN (SELECT jsonb_array_elements_text(COALESCE(a.evidence -> 'docs', '[]'::jsonb))))"
    " AS planted) x"
    " WHERE a.verdict = 'genuine' AND t.retracted_at IS NULL AND NOT t.dismissed_spurious"
    " AND t.machine_state IN ('held', 'disclosed', 'preferred', 'superseded') GROUP BY a.cell"
)


def count(conn: Connection, *, exclude_shas: Collection[str] = ()) -> dict[str, Supply]:
    """Every cell's count, zeros included. Reads only."""
    got = {
        r.cell: (int(r.raised), int(r.excluded), int(r.replacements))
        for r in conn.execute(
            _RAISED_SQL, {"x": sorted(exclude_shas), "sha": plane.config_sha(conn)}
        )
    }
    return {c: Supply(c, *got.get(c, (0, 0, 0))) for c in ADMIT_CELLS}


def record(
    conn: Connection,
    cells: Collection[str],
    *,
    run_id: str,
    actor: str,
    exclude_shas: Collection[str] = (),
) -> list[Supply]:
    """Count and write: one audit row per cell of ``cells``, one degradation row for those too small to read (to show, or to replace)."""
    from km.common.degradations import record as degradations

    got = count(conn, exclude_shas=exclude_shas)
    rows = [got[c] for c in ADMIT_CELLS if c in cells]
    for s in rows:
        ref: dict[str, Any] = {
            "run": run_id,
            "cell": s.cell,
            "raised": s.raised,
            "replacements": s.replacements,
            "too_small": s.too_small,
            "supersede_waits": s.supersede_waits,
            "readable_from": {"raised": MIN_RAISED, "replacements": MIN_REPLACEMENTS},
            # None = no list was given, so planted documents may be among the raised
            "excluded_planted": s.excluded if exclude_shas else None,
        }
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb))"
            ),
            {"a": actor, "ac": ACTION, "r": json.dumps(ref)},
        )
    small = [s for s in rows if s.supersede_waits]
    if small:
        degradations.record(
            DEGRADATION,
            severity="warn",
            detail={
                "run": run_id,
                "raised": {s.cell: s.raised for s in small},
                "readable_from": MIN_RAISED,
                "replacements": {s.cell: s.replacements for s in small},
                "replacements_readable_from": MIN_REPLACEMENTS,
                "show_waits": [s.cell for s in small if s.too_small],
            },
            conn=conn,
        )
    return rows


def record_after_run(conn: Connection, gates: plane.Gates, run: Run) -> None:
    cells = {c for c in run.cells if gates.is_lit(c, "act")}
    if cells:
        record(conn, cells, run_id=run.run_id, actor="system:conflict-plane")
