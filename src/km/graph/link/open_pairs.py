"""The link stage's unfinished work, computed from the store, never a new queue.

Count pairs of current wholes, not generators or attempts. Age is the oldest proposal
still connecting them (not a claim to know when an answer became inapplicable).
A recheck BY HAND (:func:`recheck_open`) is ONE round: only fresh answers can act. A new
whole after a join is counted afresh, never chased with another call outside the
operator's selection. The ingest's own recheck (:mod:`km.graph.link.reask`, OI-1364)
shares this census and gives what it finds to the stage's own plan and commit.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Mapping
from typing import Any

from sqlalchemy import Connection, Engine

from km.claims.merge import _lock_entities
from km.graph.contract.vocab import MERGE_CELLS, require
from km.graph.link import ledger
from km.graph.link.cells import Switches, lock_gates, switches
from km.graph.link.decide import Calls, Serve, configure
from km.graph.link.plan import Step, _Run, stored_round
from km.graph.link.run import LinkWork, Parts, built_parts, commit_work

Pair = frozenset[uuid.UUID]


def _key(step: Step) -> Pair:
    return step.a.ids | step.b.ids


def _read(
    conn: Connection,
    on: Switches,
    parts: Parts,
    serve: Serve,
    cells: set[str],
    *,
    only: set[Pair] | None = None,
) -> tuple[_Run, list[Step], dict[Pair, int]]:
    ids = None if only is None else {e for pair in only for e in pair}
    stored = ledger.stored_candidates(conn, ids)
    if only is not None:
        stored = [r for r in stored if frozenset((r.a, r.b)) in only]
    ages: dict[Pair, int] = {}
    for row in stored:
        pair = frozenset((row.a, row.b))
        ages[pair] = max(ages.get(pair, 0), row.age_seconds)
    run = stored_round(
        conn, stored, on=on, vetoes=parts.vetoes, serve=serve, vetoes_many=parts.vetoes_many
    )
    todo = [s for s in run.open_pairs() if s.cell in cells]
    # D-IMPL-443: a fixed number of statements a batch of pairs; by_code(census=True) is its per-pair oracle
    left = run.leave_aside(conn, run.census(conn, todo))
    left.sort(key=lambda s: -ages[_key(s)])  # ties retain the stage's stable order
    return run, left, ages


def open_steps(
    conn: Connection, on: Switches, parts: Parts, serve: Serve, cells: set[str], *, only: set[Pair]
) -> tuple[list[Step], list[Step]]:
    """Of these pairs of today's wholes, in these cells, as this census reads them: the OPEN ones, the oldest first, and
    those the short question set aside, which are not open (:meth:`km.graph.link.plan._Run.leave_aside`)."""
    if not only:
        return [], []
    run, left, _ = _read(conn, on, parts, serve, cells, only=only)
    return left, run.aside


def _deciding(on: Switches) -> set[str]:
    # Modes govern deciding. The gate and standing switch govern merging, not
    # logging (including shadow cells); commit_work rechecks them under lock.
    return {c for c in MERGE_CELLS if on.levers.enabled and on.levers.merge_cells[c].mode != "off"}


def summary(
    conn: Connection, toml: Mapping[str, Any], *, parts: Parts | None = None
) -> dict[str, tuple[int, int | None, int]]:
    """By deciding cell: the OPEN pairs, the oldest one's age in seconds, and the pairs the short question set aside, which
    are not open. No identity or model call."""
    on = switches(toml)
    cells = _deciding(on)
    if not cells:
        return {}
    run, left, ages = _read(conn, on, parts or built_parts(), configure(toml), cells)
    counts, aside = Counter(s.cell for s in left), Counter(s.cell for s in run.aside)
    oldest: dict[str, int] = {}
    for s in left:
        oldest.setdefault(s.cell, ages[_key(s)])
    return {cell: (counts[cell], oldest.get(cell), aside[cell]) for cell in sorted(cells)}


def _commit(
    engine: Engine, run: _Run, asked: list[Step], parts: Parts, toml: Mapping[str, Any]
) -> Counter[str]:
    """Re-read even the candidate evidence and cache under the ordinary writer locks.

    Another command may have answered while we were asking. Do not overwrite
    that answer, log a new veto, or act on an obsolete pair. No lock spans a call.
    """
    if not run.plan.steps:
        return Counter()
    before = {_key(s): s for s in asked}
    pairs = {_key(s) for s in run.plan.steps}
    ids = tuple(sorted({e for pair in pairs for e in pair}, key=str))
    with engine.begin() as conn:
        lock_gates(conn)
        _lock_entities(conn, list(ids))
        _, left, _ = _read(conn, run.on, parts, run.serve, {asked[0].cell}, only=pairs)
        unchanged = {_key(s) for s in left if before[_key(s)] == s}
        run.plan.counts["changed_during_call"] += len(pairs - unchanged)
        run.plan.steps = [s for s in run.plan.steps if _key(s) in unchanged]
        run.plan.states = {e: run.plan.states[e] for e in ids}
        run.join_round(conn)
        return commit_work(conn, LinkWork(ids, run.plan, toml, parts)).applied.counts


def recheck_open(
    engine: Engine,
    cell: str,
    *,
    toml: Mapping[str, Any],
    llm: Any | None = None,
    limit: int | None = None,
    parts: Parts | None = None,
    width: int | None = None,
) -> dict[str, Any]:
    """Oldest OPEN pairs in one cell. No client means a dry run, including no root probe."""
    require(cell, MERGE_CELLS, "merge cell")
    if limit is not None and limit < 1:
        raise ValueError("limit must be positive")
    on = switches(toml)
    result: dict[str, Any] = {
        "cell": cell,
        "dry_run": llm is None,
        "open": 0,
        "selected": 0,
        "oldest_seconds": None,
        "calls": 0,
        "counts": {},
        "still_open": 0,
    }
    if cell not in _deciding(on):
        return {**result, "refused": "graph_off" if not on.levers.enabled else "cell_off"}
    parts = parts or built_parts()
    serve = configure(toml)
    with engine.connect() as conn:
        initial, left, ages = _read(conn, on, parts, serve, {cell})
    if not left:
        return result
    selected = {_key(s) for s in left[:limit]}
    result.update(
        open=len(left),
        selected=len(selected),
        oldest_seconds=ages[_key(left[0])],
        still_open=len(left),
    )
    if llm is None:
        return result

    initial_gate = initial.gates.get(cell)
    del initial, left, ages
    screened = serve.screened()
    roots = set(screened.roots.values())
    if len(roots) != 1:
        raise ValueError("recheck-open needs one unambiguous engine root")
    calls = Calls(llm)
    with engine.connect() as conn:
        # The identity read can take time. Recheck today's cell, gate, sides,
        # vetoes, witnesses and answers before sending even the first pack.
        run, asked, _ = _read(conn, on, parts, serve, {cell}, only=selected)
        gate = run.gates.get(cell)
        if gate != initial_gate:
            result["refused"] = "gate_changed"
        elif gate and gate.engine_root not in roots:
            result["refused"] = "other_root"
        elif asked:
            run.round_serve = screened
            run.ask(conn, asked, calls, conn.rollback, None, width)
    committed = _commit(engine, run, asked, parts, toml)
    with engine.connect() as conn:
        _, remaining, _ = _read(conn, on, parts, serve, {cell})
    planned = run.plan.counts.copy()
    # D-IMPL-442: `unheard` is the commit's count of marked rows written; the plan's own is `not_heard`
    planned.pop("unheard", None)
    result.update(
        counts=dict(planned + committed),
        calls=calls.made,
        still_open=len(remaining),
    )
    return result
