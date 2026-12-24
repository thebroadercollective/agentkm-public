"""The property plane's rows of ``km status`` and the read behind ``km graph properties status``. Reads only; ids, counts and
closed words. NO ROW while the method is off, no hide is on and no fact is hidden: one look-up in the partial index says so.

It says what would otherwise be silent (OI-29): facts whose wording got no category, a method that would refuse, a hide list
that has changed since the last recompute (the pages and the store then disagree with km.toml), and facts still hidden after
the levers went off."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from sqlalchemy import Connection, text

from km.graph.contract.fragments import hidden_facts_predicate
from km.graph.contract.levers import graph_levers
from km.graph.errors import ContractViolation
from km.graph.properties import hide, readers, step, wordmap
from km.graph.properties.fill import RECOMPUTE_ACTION

__all__ = ["overview", "refusals", "rows"]

OK, WARN = "OK", "WARN"


def refusals(config: Any) -> list[str]:
    """Why a job would fail at the mapping step or at the hide as the levers stand now; empty = it would not."""
    out = []
    try:
        method = step.method_of(config)
        if method.rules:
            from km.graph.properties.rules import load_rules

            load_rules()
    except ContractViolation as exc:
        out.append(str(exc))
    try:
        hide.hide_policy(graph_levers(config.toml))
    except ContractViolation as exc:
        out.append(str(exc))
    return out


def _ran_under(conn: Connection, hide_now: Mapping[str, Any], labels_now: str) -> bool:
    """Did the newest recompute finish under today's list and confirmed wordings, and has no document's job worked under
    another list since it STARTED (a job that commits behind the walk is not seen by it)?"""
    last = conn.execute(
        text("SELECT ref FROM km.audit_log WHERE action = :a ORDER BY id DESC LIMIT 1"),
        {"a": RECOMPUTE_ACTION},
    ).first()
    if last is None or last.ref.get("finished") is not True:
        return False
    if (last.ref["hide"], last.ref["labels"]["sha256"]) != (hide_now, labels_now):
        return False
    return not conn.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM km.audit_log WHERE action = :a AND id > (SELECT min(id) FROM km.audit_log"
            " WHERE action = :r AND ref ->> 'run' = :run) AND ref -> 'hide' IS DISTINCT FROM CAST(:h AS jsonb))"
        ),
        {
            "a": step.AUDIT_ACTION,
            "r": RECOMPUTE_ACTION,
            "run": last.ref["run"],
            "h": json.dumps(hide_now),
        },
    ).scalar_one()


def _hidden(conn: Connection) -> dict[str, int]:
    return {
        r.reason: int(r.n)
        for r in conn.execute(
            text(
                "SELECT r.reason, count(*) AS n FROM km.claims c CROSS JOIN LATERAL unnest(c.hidden_by) AS r(reason)"
                f" WHERE {hidden_facts_predicate('c')} GROUP BY 1 ORDER BY 1"
            )
        )
    }


def overview(conn: Connection, config: Any) -> dict[str, Any]:
    levers = graph_levers(config.toml)
    asked = hide.HidePolicy(frozenset(levers.hide_categories), levers.hide_unresolved_reference)
    labels, digest = wordmap.labels_digest(conn)
    hidden = _hidden(conn)
    return {
        "method": levers.property_method,
        "hide": asked.record(),
        "refusals": refusals(config),
        "wordings": {
            f"{r.method}.{r.outcome}": int(r.n)
            for r in conn.execute(
                text(
                    "SELECT method, outcome, count(*) AS n FROM km.property_map GROUP BY 1, 2 ORDER BY 1, 2"
                )
            )
        },
        "confirmed": {
            f"{r.category_id}-{r.language}": int(r.n)
            for r in conn.execute(
                text(
                    "SELECT category_id, language, count(*) AS n FROM km.property_map WHERE method = :l"
                    " GROUP BY 1, 2 ORDER BY 1, 2"
                ),
                {"l": wordmap.LABEL},
            )
        },
        "confirmed_wordings": labels,
        "facts_without_a_category": int(
            conn.execute(
                text("SELECT count(*) FROM km.claims WHERE property_category IS NULL")
            ).scalar_one()
        ),
        "hidden_facts": hidden,
        # nothing hidden and nothing asked for needs no recompute; a fact hidden while nothing asks for it always does;
        # otherwise the last one must have finished under today's
        "recompute_owed": (bool(hidden) and not asked.on)
        or (asked.on and not _ran_under(conn, asked.record(), digest)),
        "readers_without_the_predicate": list(readers.pending()),
    }


def rows(conn: Connection, config: Any) -> list[tuple[str, str, str]]:
    """``(status, label, detail)`` rows for ``km status``."""
    levers = graph_levers(config.toml)
    on = levers.property_method != "off"
    hiding = bool(levers.hide_categories) or levers.hide_unresolved_reference
    if not on and not hiding and not _hidden(conn):
        return []
    o = overview(conn, config)
    by: dict[str, int] = {}
    for name, n in o["wordings"].items():
        tier = name.partition(".")[0].partition(":")[0]
        by[tier] = by.get(tier, 0) + n
    unmapped = o["facts_without_a_category"]
    refused = "; ".join(o["refusals"])
    out = [
        (
            WARN if refused or (on and unmapped) else OK,
            "property categories",
            f"method {o['method']}; wordings: {by.get('rule', 0)} by rule, {by.get('mapper', 0)} by model,"
            f" {by.get(wordmap.LABEL, 0)} confirmed; {unmapped} facts without a category"
            + (" (km graph properties map)" if on and unmapped else "")
            + (f"; THE STEP WOULD REFUSE: {refused}" if refused else ""),
        )
    ]
    listed = ", ".join(o["hide"]["categories"]) or "no kind"
    hidden = ", ".join(f"{k} {n}" for k, n in o["hidden_facts"].items()) or "none"
    out.append(
        (
            WARN if o["recompute_owed"] else OK,
            "property hide",
            f"list: {listed}; unresolved references {'on' if o['hide']['unresolved_reference'] else 'off'};"
            f" hidden facts: {hidden}"
            + (
                "; THE LEVERS OR THE CONFIRMED WORDINGS CHANGED since the last recompute"
                " (km graph properties recompute)"
                if o["recompute_owed"]
                else ""
            ),
        )
    )
    return out
