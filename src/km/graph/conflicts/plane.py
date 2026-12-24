"""THE CONFLICT PLANE'S SWITCH, IDENTITY, CELLS AND GATES (DESIGN-KG 1.8.2, 1.8.4; P-1 signed, R-147-82; R-147-89).

THE SWITCH. The plane acts only when ALL hold: ``[graph.conflict].acts`` is on, this is the shared store, and the owner's
``[contradiction].producer_enabled`` is on (REV.02). Anything else: contradict runs today's code, no act is written, and
neither km.conflict_acts nor km.property_links is read. A personal store never acts (R-147-80; CONTRACT-K3 2.2). No
permission here is keyed on a database's NAME (DESIGN-KG 1.11a): a copy that is promoted keeps its rules.

A CELL is the language cell of the pair's entity (KG-REQ 4.0 TWO KEYS): admission's word for the entity, or, where no
admission read it, the two statements' one language; two languages and no admission: 'other'.

A GATE is the newest km.adjudication_gates row of ``conflict:<cell>:<kind>`` (the one gate table). No row: dark. A lit row
counts only while the CERTIFICATE it names is this plane: its ``evidence.config_sha`` is :func:`config_sha`, the deciding
code, the levers and the category list it reads. The model's
half (D-3) also needs ``evidence.engine_root``, the weights the certificate was read on (``verify.screen``): no bypass.
Property links (P-9) need ``evidence.property_links`` true: the link stratum was read (PL-5)."""

from __future__ import annotations

import ast
import hashlib
import json
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, text

from km.common import tension_levers
from km.common.config import Config, merge_effective
from km.common.db import current_plane
from km.graph.conflicts import population
from km.graph.contract.cells import admit_cell_of
from km.graph.contract.levers import GraphLevers, graph_levers
from km.graph.contract.vocab import ADMIT_CELLS, CONFLICT_GATE_KINDS, require
from km.review.qa_gate import STATUS_LIT

__all__ = [
    "GATE_LOCK",
    "Gates",
    "acts_on",
    "config_sha",
    "entity_cells",
    "gate_scope",
    "levers_of",
    "machine_show",
    "outlived",
    "pair_cell",
    "read_gates",
    "showing",
]

#: Serialises a gate change with the acts that read the gates (shared by the acts, exclusive for the change).
GATE_LOCK = "conflict-plane:gates"


def _toml(cfg: Config | Mapping[str, Any] | None) -> Mapping[str, Any]:
    if cfg is None:
        return tension_levers._process_toml()  # noqa: SLF001 - the one process-cached km.toml (R-133-10)
    toml = getattr(cfg, "toml", cfg)
    return toml if isinstance(toml, Mapping) else {}


def levers_of(cfg: Config | Mapping[str, Any] | None) -> GraphLevers:
    return graph_levers(_toml(cfg))


def acts_on(cfg: Config | Mapping[str, Any] | None = None) -> bool:
    """THE SWITCH (module docstring). Reads no database. ``None`` = this process's km.toml."""
    toml = _toml(cfg)
    return (
        graph_levers(toml).conflict_acts
        and current_plane() == "corpus"
        and tension_levers.producer_enabled(toml)
    )


# --- identity -----------------------------------------------------------------------------------------------------------

#: The files that decide what the machine does with a pair: their CONTENT is the identity, so no edit of one can keep a
#: certificate (a named list: the import closure of the comparison would void every certificate at most claims merges).
#: The acts, the reverts, the removal rules and what a person has decided (``acts``, ``decided``) are not in it: they write
#: or withhold an act, they do not read a pair.
_DECIDING = (
    "graph/conflicts/classes.py",
    "graph/conflicts/cues.py",
    "graph/conflicts/detect.py",
    "graph/conflicts/evidence.py",
    "graph/conflicts/mask.py",
    "graph/conflicts/plane.py",
    "graph/conflicts/population.py",
    "graph/conflicts/typing_rules.py",
    "graph/conflicts/unit.py",
    "graph/conflicts/values.py",
    "graph/conflicts/verify.py",
    # whether two values differ, whether two scopes meet, what a date, a unit and an identifier are
    "claims/attribute_lint.py",
    "claims/bounds.py",
    "claims/compare.py",
    "claims/hardid.py",
    "claims/jalali.py",
    "claims/modality_matrix.py",
    "claims/si_backfill.py",
    "claims/si_units.py",
    "claims/value_canon.py",
    "claims/value_shape.py",
)
#: The guards of km.claims.contradict the comparison calls. The file itself is contradict's own stage, which changes for
#: many other reasons: these functions and rows, and every function and constant of that file they reach, are hashed by
#: their text.
_CONTRADICT = (
    "_PAIR_KEEP_RANK",
    "_bounds_exceeded",
    "_primary",
    "_same_span_artifact",
    "_same_span_suppression_enabled",
    "_scope_key_normalization_enabled",
    "_same_doc_scope_mismatch_suppression_enabled",
    "_single_document_pair",
    "same_doc_scope_subset",
    "same_doc_scope_subset_enabled",
)
#: The km.toml tables the comparison reads, whole (tension_adjudication.config.producer_sha's rule: a key view cannot go
#: stale), but for the keys that decide nothing about a pair: the owner's two switches (the plane is off, or shows
#: nothing, without them; a certificate must outlive his switching them), the rationale's width and budgets, and the caps.
_TABLES = ("claims", "contradiction")
_NOT_DECIDING = frozenset(
    {
        ("contradiction", "producer_enabled"),
        ("contradiction", "user_visible"),
        ("contradiction", "rationale_width"),
        ("contradiction", "rationale_max_tokens"),
        ("contradiction", "max_group_rationales"),
        # THE CAPS (C-2; R-147-283 D2 "adjustable"; P1a review L3): each bounds how much ONE JOB does, never what a pair's
        # verdict is, and none drops work (what a job leaves is its subject's continuation's). Adjusting one keeps every
        # certificate. What each bound is recorded on every run (``detect.Run.record``: caps in force) and on the
        # coverage row (the cap that left a subject partial, its measured peaks); ``max_group_claims``, the one that
        # orders a subject's walk, is in each subject's generation (``detect.layout_of``), so changing it restarts a
        # partial subject and never shifts a cursor.
        ("contradiction", "max_group_claims"),
        ("contradiction", "max_group_pairs"),
        ("contradiction", "max_neighbour_comparisons"),
        ("contradiction", "max_ask_pairs"),
        ("contradiction", "entity_set_limit"),
        ("contradiction", "max_candidate_rows"),
    }
)


def _reached(source: str, names: Iterable[str]) -> dict[str, str | None]:
    """The text of the module's functions and constants ``names`` and of every one they use, however far."""
    at: dict[str, ast.stmt] = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.FunctionDef):
            at[node.name] = node
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            at.update({t.id: node for t in targets if isinstance(t, ast.Name)})
    out: dict[str, str | None] = {}
    todo = [n for n in names if n in at]
    while todo:
        name = todo.pop()
        if name in out:
            continue
        out[name] = ast.get_source_segment(source, at[name])
        todo += [x.id for x in ast.walk(at[name]) if isinstance(x, ast.Name) and x.id in at]
    return out


@lru_cache(maxsize=1)
def _code_sha() -> str:
    root = Path(__file__).resolve().parents[2]
    parts = {m: hashlib.sha256((root / m).read_bytes()).hexdigest() for m in _DECIDING}
    named = _reached((root / "claims/contradict.py").read_text(encoding="utf-8"), _CONTRADICT)
    if not set(_CONTRADICT) <= set(named):  # a rename must not drop a guard out of the identity
        raise RuntimeError(
            "conflict plane: a guard of km.claims.contradict is not where its identity reads it"
        )
    parts["claims/contradict.py"] = hashlib.sha256(
        json.dumps(named, sort_keys=True).encode()
    ).hexdigest()
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def _levers_sha(toml: Mapping[str, Any]) -> str:
    view = {
        t: {k: v for k, v in (toml.get(t) or {}).items() if (t, k) not in _NOT_DECIDING}
        for t in _TABLES
    }
    canon = json.dumps(view, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canon.encode()).hexdigest()


def _in_force(conn: Connection | None) -> Mapping[str, Any]:
    """km.toml's tables as the stage runs on them: an admin-editable ``km.config`` row wins over km.toml."""
    toml = _toml(None)
    if conn is None:
        return toml
    rows = conn.execute(
        text(
            "SELECT key, value FROM km.config WHERE admin_editable"
            " AND split_part(key, '.', 1) = ANY(CAST(:t AS text[]))"
        ),
        {"t": list(_TABLES)},
    ).all()
    return merge_effective(
        {t: dict(toml.get(t) or {}) for t in _TABLES}, {r.key: r.value for r in rows}
    )


def _runs_on(mine: Mapping[str, Any], in_force: Mapping[str, Any]) -> bool:
    """Are the levers of ``mine`` the ones in force? A key ``mine`` does not carry is not its own to differ in."""
    laid = {t: {**(in_force.get(t) or {}), **(mine.get(t) or {})} for t in _TABLES}
    return _levers_sha(laid) == _levers_sha(in_force)


def _categories_sha(conn: Connection | None) -> str:
    """The category list as the comparison reads it: each kind's group (whom it compares) and whether the kind takes several
    values (what it sets aside). Without ``conn`` no list is in force, as in a database where lane L4's has not been filled."""
    rows = {} if conn is None else population.read_categories(conn).rows
    canon = json.dumps(sorted((c, g, m) for c, (g, m) in rows.items()), separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()


def config_sha(conn: Connection | None = None) -> str:
    """THE PLANE'S IDENTITY: the deciding code, the levers and the category list it reads. A certificate names it. With
    ``conn`` (every reader of the gates, so the worker, the API and the command line hash one view) the levers and the list
    are the ones in force in that database; without, km.toml's levers and no list (no reader of a gate asks so)."""
    parts = (_code_sha(), _levers_sha(_in_force(conn)), _categories_sha(conn))
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


# --- cells --------------------------------------------------------------------------------------------------------------


def entity_cells(conn: Connection, entity_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, str]:
    """The cell of each entity admission has read: its latest ledger row's."""
    rows = conn.execute(
        text(
            "SELECT DISTINCT ON (entity_id) entity_id, cell FROM km.admission_ledger"
            " WHERE entity_id = ANY(CAST(:e AS uuid[])) ORDER BY entity_id, ledger_id DESC"
        ),
        {"e": list(entity_ids)},
    )
    return {r.entity_id: r.cell for r in rows if r.cell in ADMIT_CELLS}


def pair_cell(known: str | None, language_a: str | None, language_b: str | None) -> str:
    if known is not None:
        return known
    return admit_cell_of(language_a or "") if language_a == language_b else "other"


# --- gates --------------------------------------------------------------------------------------------------------------


def gate_scope(cell: str, kind: str) -> str:
    return f"conflict:{require(cell, ADMIT_CELLS, 'cell')}:{require(kind, CONFLICT_GATE_KINDS, 'gate kind')}"


@dataclass(frozen=True)
class Gates:
    """The lit gates of every cell, as one read found them: ``(cell, kind) -> the gate row's evidence``."""

    lit: Mapping[tuple[str, str], Mapping[str, Any]]
    #: the plane's identity at that read (:func:`config_sha`)
    config_sha: str
    #: lit rows whose certificate names another configuration: they read dark (``km status`` names them)
    stale: tuple[tuple[str, str], ...] = ()

    def is_lit(self, cell: str, kind: str) -> bool:
        return (cell, kind) in self.lit

    def engine_root(self, cell: str) -> str | None:
        root = self.lit.get((cell, "act"), {}).get("engine_root")
        return root if isinstance(root, str) and root else None

    def links(self, cell: str) -> bool:
        return self.lit.get((cell, "act"), {}).get("property_links") is True

    def reads(self, cell: str, kind: str, mask_key: str | None) -> bool:
        """C-5: did the lit ``(cell, kind)`` gate's reading cover this mask key (``km.graph.conflicts.mask``)? A key it
        does not name, an unlit gate and a pair with no key read as NOT READ."""
        from km.graph.conflicts import mask

        if mask_key is None or (cell, kind) not in self.lit:
            return False
        return mask_key in mask.read(self.lit[(cell, kind)])


_GATES_SQL = text(
    "SELECT DISTINCT ON (scope) scope, status, evidence FROM km.adjudication_gates"
    " WHERE scope = ANY(CAST(:s AS text[])) ORDER BY scope, gate_id DESC"
)


def read_gates(conn: Connection, cfg: Config | Mapping[str, Any] | None = None) -> Gates:
    """Every conflict gate. ``:show`` and ``:supersede`` count only beside a lit ``:act``: a cell whose acts are dark shows
    and supersedes nothing. ``cfg``: the stage's own configuration; a worker whose levers are not the ones in force (it read
    them at its start) reads every gate dark."""
    scopes = {gate_scope(c, k): (c, k) for c in ADMIT_CELLS for k in CONFLICT_GATE_KINDS}
    now = config_sha(conn)
    ours = cfg is None or _runs_on(_toml(cfg), _in_force(conn))
    lit, stale = {}, []
    for r in conn.execute(_GATES_SQL, {"s": list(scopes)}):
        if r.status != STATUS_LIT:
            continue
        ev = r.evidence if isinstance(r.evidence, dict) else {}
        if ours and ev.get("config_sha") == now:
            lit[scopes[r.scope]] = ev
        else:
            stale.append(scopes[r.scope])
    return Gates({k: v for k, v in lit.items() if (k[0], "act") in lit}, now, tuple(sorted(stale)))


#: A row the machine shows that its cell's lit certificate does not cover: shown under another configuration or other
#: weights, or in a cell that may not show. ``:sha``, ``:cells`` and ``:roots`` are the lit ``:show`` cells' own.
OUTLIVED = (
    "(a.config_sha IS DISTINCT FROM :sha OR NOT EXISTS (SELECT 1 FROM unnest(CAST(:cells AS text[]),"
    " CAST(:roots AS text[])) AS g(cell, root) WHERE g.cell = a.cell AND g.root IS NOT DISTINCT FROM a.engine_root))"
)


def showing(gates: Gates) -> dict[str, Any]:
    """:data:`OUTLIVED`'s binds."""
    cells = sorted(c for c, k in gates.lit if k == "show")
    return {"sha": gates.config_sha, "cells": cells, "roots": [gates.engine_root(c) for c in cells]}


_OUTLIVED_SQL = text(
    "SELECT EXISTS (SELECT 1 FROM km.tensions t JOIN km.conflict_acts a ON a.act_id = t.machine_act_id"
    f" WHERE t.machine_state IN ('disclosed', 'preferred') AND {OUTLIVED})"
)


def machine_show(conn: Connection, cfg: Config | Mapping[str, Any] | None = None) -> bool:
    """The bind of the shown-tension predicate (km.graph.contract.fragments): may a reader show what the MACHINE
    disclosed or preferred? The owner's visibility lever, the acts lever, and one lit ``:show`` gate (CONTRACT-K3 3.4;
    the producer switch stops detection, not what stands). Each reader calls it with its own connection; with any
    lever off, and on a personal store, it returns False before any statement.

    NOTHING OUTLIVES ITS CERTIFICATE. The predicate sees a row's state and not its cell, so while ONE shown row is not
    covered by its cell's lit certificate (an edit, a rollback, other weights) nothing the machine shows is shown.
    ``gates.light`` and ``km conflicts recheck`` take such rows down (``acts.unshow_outlived``), and a gate that goes dark
    its cell's (``acts.unshow_cell``); ``km status`` says when one is due."""
    toml = _toml(cfg)
    if not graph_levers(toml).conflict_acts or current_plane() != "corpus":
        return False
    if not tension_levers.user_visible(toml):
        return False
    gates = read_gates(conn)
    if not any(k == "show" for _c, k in gates.lit):
        return False
    return not outlived(conn, gates)


def outlived(conn: Connection, gates: Gates) -> bool:
    """Is a pair shown that its cell's certificate does not cover?"""
    return bool(conn.execute(_OUTLIVED_SQL, showing(gates)).scalar_one())
