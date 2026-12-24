"""The conflict plane's rows of ``km status`` (they follow the ``Tension plane:`` block, only while the acts are on) and
the plain read behind ``km conflicts status``. Reads only; counts and closed words only."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import Connection, text

from km.graph.conflicts import classes as K
from km.graph.conflicts import plane, supply
from km.graph.contract.vocab import ADMIT_CELLS, CONFLICT_GATE_KINDS

__all__ = ["overview", "rows"]

_STATES_SQL = text(
    "SELECT a.cell, t.machine_state AS state, a.evidence ->> 'held_reason' AS why, count(*) AS n"
    " FROM km.tensions t JOIN km.conflict_acts a ON a.act_id = t.machine_act_id"
    " WHERE t.machine_state IS NOT NULL GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
)


#: How many of the newest detection runs the dark-cell count looks back over.
RECENT_RUNS = 200
_DARK_SQL = text(
    "SELECT substr(k.key, length('act_gate_dark.') + 1) AS cell, sum(CAST(k.value AS bigint)) AS n FROM"
    " (SELECT ref -> 'conflict_plane' -> 'counts' AS counts FROM km.audit_log WHERE action = 'contradict.run'"
    " ORDER BY id DESC LIMIT :n) r CROSS JOIN LATERAL jsonb_each_text(r.counts) k"
    " WHERE jsonb_typeof(r.counts) = 'object' AND k.key LIKE 'act\\_gate\\_dark.%' GROUP BY 1 ORDER BY 1"
)


def _dark(conn: Connection) -> dict[str, int]:
    """Conflicts raised in a language whose ':act' gate is dark, over the newest runs: no row is minted for one, so they
    are put before no one, machine or person (REVIEW-L5-code, choice 1). A pair raised by two runs counts twice."""
    return {r.cell: int(r.n) for r in conn.execute(_DARK_SQL, {"n": RECENT_RUNS})}


def overview(conn: Connection) -> dict[str, Any]:
    gates = plane.read_gates(conn)
    states: dict[str, dict[str, int]] = {}
    for r in conn.execute(_STATES_SQL):
        name = f"{r.state}.{r.why}" if r.state == "held" and r.why else r.state
        states.setdefault(r.cell, {})[name] = int(r.n)
    return {
        "config_sha": gates.config_sha,
        "gates": {c: [k for k in CONFLICT_GATE_KINDS if gates.is_lit(c, k)] for c in ADMIT_CELLS},
        "gates_of_another_configuration": [f"{c}:{k}" for c, k in gates.stale],
        "shown_without_a_certificate": plane.outlived(conn, gates),
        "conflicts_of_dark_cells": _dark(conn),
        "states": states,
        "supply": {
            c: {
                "raised": s.raised,
                "replacements": s.replacements,
                "too_small": s.too_small,
                "supersede_waits": s.supersede_waits,
            }
            for c, s in supply.count(conn).items()
        },
    }


#: the coverage read (C-1) counts every eligible fact once: bounded on the status page
COVERAGE_TIMEOUT = "10s"


def _coverage_rows(conn: Connection, toml: Mapping[str, Any]) -> list[tuple[str, str, str]]:
    """C-1 / C-2's two rows, under a statement timeout inside a savepoint: an unreadable or slow read is said, never
    hidden and never fatal to the rest of the page."""
    from sqlalchemy.exc import SQLAlchemyError

    from km.graph.conflicts import coverage

    before = conn.execute(text("SELECT current_setting('statement_timeout')")).scalar_one()
    conn.execute(text("SAVEPOINT conflict_coverage"))
    try:
        conn.execute(
            text("SELECT set_config('statement_timeout', :t, true)"), {"t": COVERAGE_TIMEOUT}
        )
        got = coverage.rows(conn, toml)
        conn.execute(text("SELECT set_config('statement_timeout', :t, true)"), {"t": before})
        conn.execute(text("RELEASE SAVEPOINT conflict_coverage"))
        return got
    except (
        SQLAlchemyError,
        ValueError,
    ) as exc:  # ValueError: an unreadable hold (strata.contradiction_hold)
        conn.execute(text("ROLLBACK TO SAVEPOINT conflict_coverage"))
        why = (str(exc).splitlines() or [type(exc).__name__])[0]
        return [("WARN", "conflict coverage", f"unreadable ({why}): km conflicts coverage")]


def rows(conn: Connection, toml: Mapping[str, Any]) -> list[tuple[str, str, str]]:
    """``(status, label, detail)`` rows; none, and no statement, while the acts are off."""
    if not plane.acts_on(toml):
        return []
    o = overview(conn)
    act = [c for c in ADMIT_CELLS if "act" in o["gates"][c]]
    stale = o["gates_of_another_configuration"]
    outlived, dark = o["shown_without_a_certificate"], o["conflicts_of_dark_cells"]
    small = [c for c in act if o["supply"][c]["too_small"]]
    owed = sum(
        n
        for by in o["states"].values()
        for name, n in by.items()
        if name.removeprefix("held.") in K.HELD_FOR_RERUN
    )

    def lit(kind: str) -> str:
        return ",".join(c for c in ADMIT_CELLS if kind in o["gates"][c]) or "none"

    return [
        (
            "WARN" if stale or outlived or not act else "OK",
            "conflict gates",
            f"act {lit('act')}; show {lit('show')}; supersede {lit('supersede')}"
            + (f"; lit for ANOTHER configuration, read dark: {','.join(stale)}" if stale else "")
            + (
                "; NOTHING IS SHOWN: a pair is shown that its cell's certificate does not cover (km conflicts recheck)"
                if outlived
                else ""
            )
            + (
                f"; conflicts raised in a dark cell, put before no one (last {RECENT_RUNS} runs): "
                + ", ".join(f"{c} {n}" for c, n in dark.items())
                if dark
                else ""
            ),
        ),
        (
            "WARN" if small else "OK",
            "conflict supply",
            "; ".join(
                f"{c} {o['supply'][c]['raised']} raised, {o['supply'][c]['replacements']} replacements"
                for c in act
            )
            + f" (showing is readable from {supply.MIN_RAISED} raised, replacing by machine from"
            f" {supply.MIN_REPLACEMENTS} replacements)"
            if act
            else "no cell acts",
        ),
        (
            "WARN" if owed else "OK",
            "conflict pairs owed a re-run",
            str(owed) if not owed else f"{owed}: km conflicts recheck",
        ),
        *_coverage_rows(conn, toml),
    ]
