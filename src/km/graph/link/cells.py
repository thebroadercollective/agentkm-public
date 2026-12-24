"""THE CELLS OF THE LINK STAGE: which cell may apply a merge, on what (DESIGN-KG r1.6 1.5.5 CELL_CERTIFICATES, 1.5.6, 1.5.6a (ii)
to (iv), 1.5.6b, 1.5.6c; CONTRACT-K3 3.8, C-18; INV.03a as signed, R-147-120, R-147-130; INV.03b). The successor of
km.claims.adjudication.certified's CERTIFIED_CONFIG_SHA, ADJUDICATION_READY and ADJUDICATION_LANGUAGES, which stay as they
are for the plane of the filed items.

A CELL MERGES ONLY WHEN EVERYTHING HERE SAYS SO, read again inside the transaction that merges (:func:`refusal`):
  its km.toml mode is 'apply'; the owner's standing-stage switch is on ([adjudication].enabled); its gate row
  (km.adjudication_gates, scope ``merge:<cell>``, newest row; no row = dark) is lit on a basis that holds:
    'certificate'  a :data:`CELL_CERTIFICATES` entry of THAT cell, with the gate row's scoring sha and engine root. An
                   entry is added only by a commit that cites the cell's own MET reading: never by km.toml, never
                   inherited from another language or a script;
    'test_switch'  the owner's test merging (R-147-44): only while [graph.merge].test_switch AND [adjudication].dev_mode
                   are true, only in :data:`TEST_SWITCH_CELLS`, so in no cross-script cell whatever else is set (g1);
  and the DECISION was made with the scoring configuration and on the engine root the gate row names: a decision made
  on another root is logged and not applied, with dev_mode on too (5.4 THE SERVE).

THE GATE IS THE KILL SWITCH: a row that goes dark stops the next merge; :func:`lock_gates` makes a darkening wait for the
merges of a transaction that read it lit, and every later one see it."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, Final

from sqlalchemy import Connection, text

from km.graph.contract.levers import GraphLevers, graph_levers
from km.graph.contract.vocab import GATE_BASES, MERGE_CELLS, require
from km.graph.errors import ContractViolation, ServeRootUnreadable
from km.review import qa_gate

#: The test-only cross-script cells and the report-only one: decided and logged; a DIFFERENT there would act on the graph (it
#: refuses later pairs, 1.5.6c g3), so it stays in the log.
NO_DISTINCT_ROWS: Final[tuple[str, ...]] = ("x_latin", "x_zh", "x_fa")

__all__ = [
    "CELL_CERTIFICATES",
    "TEST_SWITCH_CELLS",
    "CellCertificate",
    "CellGate",
    "Stated",
    "Switches",
    "darken",
    "gate_scope",
    "light",
    "lock_gates",
    "read_gate",
    "read_gates",
    "gate_mismatch",
    "refusal",
    "refused_now",
    "stated",
    "switches",
]


@dataclass(frozen=True)
class CellCertificate:
    """What one cell's MET reading was taken on (1.5.5)."""

    scoring_sha: str
    engine_root: str
    #: the recorded readings (R1-D2 and R1-G1; for a cross-script cell X-1 and X-2)
    reading_ids: tuple[str, ...]
    #: the D-IMPL row of the commit that added it
    d_impl: str


#: No cell is certified: the first entries come with Stage L's readings (PT-c), each by a commit that cites them.
CELL_CERTIFICATES: Final[Mapping[str, CellCertificate]] = MappingProxyType({})

#: The cells a test licenses (R-147-46 rows 0 to 2, R-147-69, R-147-102). Not 'ar' and 'other' (rows 3, 4), not 'x_latin'
#: (row 5, report only), not 'x_zh' and 'x_fa' (test-only: decided and logged, R-147-104): those merge on a certificate
#: of their own or never.
TEST_SWITCH_CELLS: Final[tuple[str, ...]] = ("en", "ru", "latn_cyrl", "es", "p_latin", "zh", "fa")


def gate_scope(cell: str) -> str:
    return f"merge:{require(cell, MERGE_CELLS, 'merge cell')}"


@dataclass(frozen=True)
class CellGate:
    """The newest gate row of one cell, if it is lit and says what it rests on."""

    cell: str
    gate_id: int
    basis: str
    scoring_sha: str
    engine_root: str
    reading_ids: tuple[str, ...]


@dataclass(frozen=True)
class Switches:
    """What km.toml says about applying, read once a job or a campaign."""

    levers: GraphLevers
    #: [adjudication].enabled: the owner's switch of the standing stage (INV.03a), which the link stage is
    stage_on: bool = False
    #: [adjudication].dev_mode: INV.03b's own door for a known different serve, on the development corpus alone
    dev_mode: bool = False


def switches(toml: Mapping[str, Any]) -> Switches:
    adj = toml.get("adjudication")
    adj = adj if isinstance(adj, Mapping) else {}
    return Switches(
        graph_levers(toml), adj.get("enabled", False) is True, adj.get("dev_mode", False) is True
    )


def _gate(cell: str, row: Any) -> CellGate | None:
    ev = row.evidence if isinstance(row.evidence, Mapping) else {}
    basis, sha, root = (str(ev.get(k) or "") for k in ("basis", "scoring_sha", "engine_root"))
    readings = ev.get("reading_ids")
    if row.status != qa_gate.STATUS_LIT or not (sha and root) or basis not in GATE_BASES:
        return None
    if not isinstance(readings, list) or not readings:
        return None
    return CellGate(cell, row.gate_id, basis, sha, root, tuple(map(str, readings)))


_GATES_SQL = text(
    "SELECT DISTINCT ON (scope) scope, gate_id, status, evidence FROM km.adjudication_gates"
    " WHERE scope = ANY(CAST(:s AS text[])) ORDER BY scope, gate_id DESC"
)
_LOCK = "SELECT pg_advisory_xact_lock{0}(hashtext('km.graph.link.gates'))"


def lock_gates(conn: Connection, *, exclusive: bool = False) -> None:
    """Taken BEFORE any entity's lock: shared by a transaction that may merge, exclusive by one that moves a gate."""
    conn.execute(text(_LOCK.format("" if exclusive else "_shared")))


def read_gates(conn: Connection) -> dict[str, CellGate]:
    """The lit gates by cell. A cell with no row, a dark row, or a lit row that does not say what it rests on is not here:
    dark."""
    scopes = {gate_scope(c): c for c in MERGE_CELLS}
    out: dict[str, CellGate] = {}
    for row in conn.execute(_GATES_SQL, {"s": list(scopes)}):
        gate = _gate(scopes[row.scope], row)
        if gate is not None:
            out[gate.cell] = gate
    return out


def read_gate(conn: Connection, cell: str) -> CellGate | None:
    return read_gates(conn).get(cell)


def certified(cell: str, scoring_sha: str | None, engine_root: str | None) -> bool:
    """Does the cell hold a certificate for this scoring configuration on this root?"""
    c = CELL_CERTIFICATES.get(cell)
    return c is not None and (c.scoring_sha, c.engine_root) == (scoring_sha, engine_root)


def refusal(
    cell: str,
    gate: CellGate | None,
    on: Switches,
    *,
    scoring_sha: str | None,
    engine_root: str | None,
) -> str | None:
    """Why a decision of this cell, made with this scoring configuration on this root, may NOT be applied now: one label
    (a count's), or ``None``: it may. Pure; the one place that says so."""
    if on.levers.merge_cells[cell].mode != "apply":
        return "mode_not_apply"
    if not on.stage_on:
        return "stage_off"
    if gate is None or gate.cell != cell:
        return "gate_dark"
    if gate.basis == "test_switch":
        if cell not in TEST_SWITCH_CELLS:
            return "no_certificate"
        if not on.levers.merge_test_switch or not on.dev_mode:
            return "test_switch_off"
    elif not certified(cell, gate.scoring_sha, gate.engine_root):
        return "no_certificate"
    if not scoring_sha or scoring_sha != gate.scoring_sha:
        return "other_scoring"
    if not engine_root or engine_root != gate.engine_root:
        return "other_root"
    return None


@dataclass(frozen=True)
class Stated:
    """The models stated for the stage's endpoints as its own door reads them (INV.03b; no engine is asked, R-147-264)."""

    roots: Mapping[str, str] = field(default_factory=dict)
    #: why the stage would not even ask: 'model_not_stated' | 'serve_refused'; ``None``: it would
    problem: str | None = None
    says: str = ""


def stated(serve: Any) -> Stated:
    """``serve``: :func:`km.graph.link.decide.configure`'s."""
    try:
        return Stated(dict(serve.screened().roots))
    except ServeRootUnreadable as exc:
        return Stated({}, "model_not_stated", str(exc))
    except ValueError as exc:
        return Stated({}, "serve_refused", str(exc))


def refused_now(
    cell: str, gate: CellGate | None, on: Switches, scoring_sha: str, now: Stated
) -> str | None:
    """:func:`refusal` of a decision the stage would make TODAY: on today's scoring sha and the models stated now, never on
    the gate's own word (OI-1363). ``None``: it would apply it, whichever endpoint answered."""
    own = refusal(
        cell,
        gate,
        on,
        scoring_sha=scoring_sha,
        engine_root=None if gate is None else gate.engine_root,
    )
    if own is not None or now.problem is not None:
        return own or now.problem
    said = (
        refusal(cell, gate, on, scoring_sha=scoring_sha, engine_root=root)
        for root in sorted(set(now.roots.values()))
    )
    return next((why for why in said if why is not None), None)


def gate_mismatch(cell: str, gate: CellGate | None, scoring_sha: str, now: Stated) -> str | None:
    """What of :func:`refused_now` is the GATE's own: asked as if every switch of km.toml were on, so that a cell that is
    off today does not hide a gate that names another scoring sha or another model."""
    on = Switches(GraphLevers(), stage_on=True, dev_mode=True)
    own = replace(on.levers.merge_cells[cell], mode="apply")
    levers = replace(
        on.levers, merge_test_switch=True, merge_cells={**on.levers.merge_cells, cell: own}
    )
    return refused_now(cell, gate, replace(on, levers=levers), scoring_sha, now)


# ------------------------------------------------------------------------------------------------------- the gate act


def light(
    conn: Connection,
    cell: str,
    *,
    basis: str,
    scoring_sha: str,
    engine_root: str,
    reading_ids: tuple[str, ...],
    d_row: str,
    actor: str,
    reason: str,
) -> int:
    """One lit gate row of a cell (the controller's act, with its D-row). REFUSES what can never hold: a test-switch basis in
    a cell no test licenses (g1), a certificate basis with no such entry in the code table, pins or readings left out."""
    require(basis, GATE_BASES, "gate basis")
    scope = gate_scope(cell)
    if not (
        scoring_sha.strip() and engine_root.strip() and d_row.strip() and reading_ids
    ) or not all(r.strip() for r in reading_ids):
        raise ContractViolation(
            f"{scope}: a gate names its scoring sha, its engine root, its readings and its D-row"
        )
    if basis == "test_switch" and cell not in TEST_SWITCH_CELLS:
        raise ContractViolation(f"{scope}: no test licenses this cell ('test_switch' refused)")
    if basis == "certificate" and not certified(cell, scoring_sha, engine_root):
        raise ContractViolation(
            f"{scope}: no CELL_CERTIFICATES entry for this scoring sha on this root"
        )
    lock_gates(conn, exclusive=True)
    return qa_gate.write(
        conn,
        scope,
        qa_gate.STATUS_LIT,
        reason=reason,
        actor=actor,
        evidence={
            "basis": basis,
            "scoring_sha": scoring_sha,
            "engine_root": engine_root,
            "reading_ids": list(reading_ids),
            "d_row": d_row,
        },
    )


def darken(conn: Connection, cell: str, *, actor: str, reason: str) -> int:
    """The kill switch of one cell: waits for the merges under way, and stops every later one."""
    lock_gates(conn, exclusive=True)
    return qa_gate.write(conn, gate_scope(cell), qa_gate.STATUS_DARK, reason=reason, actor=actor)
