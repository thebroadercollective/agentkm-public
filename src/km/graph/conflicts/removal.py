"""THE REMOVAL RULES OF THE CONFLICT TABLES (DESIGN-KG 1.9; PLAN-W11DEL r1 section 3, P-1 .. P-9, and AL-5.1; R-147-82):
``property_links_rule`` and ``conflicts_rule`` with their reads, as km.graph.contract.removal.K3_RULES names them. They run
in the removal's AFTER phase: the document's facts and passages are already gone.

SHARED. A tension row is NEVER deleted. A tension with a removed pole:
  * a PERSON's (``acts.person_touched_sql``): flagged ``needs_reeval`` and left to the person;
  * a removal or a directed version (the pole never returns), the plane on and the cell's ':act' gate lit: RETRACTED
    (M-6), whatever the plane had written undone with it;
  * a re-ingest in place (the pole may return): flagged, as today; a row the plane had settled is HELD meanwhile, so it
    neither shows nor waits on a person until the document's own contradict run judges it again;
  * the plane off, or the cell dark: flagged, as today. What the MACHINE had written on it is undone even then: its act
    rests on a statement that is gone, and no lever keeps that shown.
Acts are records and stay (REM-1). A link goes with its last passage; the acts that rested on it keep its id in their
evidence and are held for a re-run. A person's link stays: it is their decision, and holds wordings, not a document.

THE LEVER. A rule gets a connection and a scope and nothing else (P-1), so ``plane.acts_on()`` reads this process's
km.toml, as every tension lever does (R-133-10).

PERSONAL. ``conflicts_rule`` DELETES the tensions of a deleted fact or of a retired subject (R-141b-17): exactly the
set the interim rule of W11-DEL deletes, whose place it takes the moment this module imports. ``property_links_rule``
does nothing. Neither names km.conflict_acts or km.property_links there (no grant, CONTRACT-K3 2.2)."""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Mapping
from typing import Any

from sqlalchemy import Connection, text

from km.common.db import current_plane
from km.graph.conflicts import acts, plane, recheck
from km.graph.conflicts import classes as K
from km.graph.contract.removal import RemovalAct, RemovalPolicy, RemovalScope, RuleResult

__all__ = [
    "conflicts_read",
    "conflicts_rule",
    "machine_pointers",
    "property_links_read",
    "property_links_rule",
]


def machine_pointers(
    conn: Connection, pairs: Iterable[tuple[str, str]]
) -> frozenset[tuple[str, str]]:
    """Of ``(superseded fact, its superseded_by)`` pairs, those a MACHINE act wrote AND that still stand as its act
    (``acts.POINTER_STANDS``: whatever the row's newest act says, every pointer of it counts), on a row no person has
    taken over: a pointer a person set to the same fact, or accepted, is the person's. The pairs are the caller's: it may
    have taken the pointers off already. For the two teardowns that take a
    pointer off a surviving fact (W11-DEL's claims rule, km.claims.reextract): a machine's pointer is undone by the
    machine, so no review item is filed for a person and no pointer is restored. Empty, without a statement, on a
    personal store."""
    want = sorted(set(pairs))
    if not want or current_plane() != "corpus":
        return frozenset()
    rows = conn.execute(
        text(
            "SELECT DISTINCT p.l, p.w FROM unnest(CAST(:l AS text[]), CAST(:w AS text[])) AS p(l, w)"
            f" JOIN km.conflict_acts a ON {acts.POINTER_STANDS}"
            " AND a.evidence -> 'supersede' = jsonb_build_array(p.l, p.w)"
            " JOIN km.tensions t ON t.tension_id = a.tension_id AND t.machine_act_id IS NOT NULL"
            f" WHERE NOT {acts.person_touched_sql('t')} AND NOT EXISTS (SELECT 1 FROM km.review_items i"
            " WHERE i.kind = 'supersession' AND i.status <> 'open'"
            " AND (i.decided_by IS NULL OR i.decided_by NOT LIKE 'system:%')"
            " AND i.ref ->> 'winner_claim_id' = p.w AND i.ref ->> 'loser_claim_id' = p.l)"
        ),
        {"l": [x for x, _y in want], "w": [y for _x, y in want]},
    )
    return frozenset((r.l, r.w) for r in rows)


# --- property links ---------------------------------------------------------------------------------------------------

_GONE_LINKS_SQL = (
    "FROM km.property_links l WHERE l.actor = 'machine' AND l.evidence_chunk_ids && CAST(:c AS uuid[])"
    " AND NOT EXISTS (SELECT 1 FROM km.chunks k WHERE k.chunk_id = ANY(l.evidence_chunk_ids))"
)


def _rest_on(conn: Connection, links: Collection[int]) -> list[uuid.UUID]:
    """The tensions whose standing act rests on one of ``links``."""
    return list(
        conn.execute(
            text(
                "SELECT t.tension_id FROM km.conflict_acts a JOIN km.tensions t ON t.machine_act_id = a.act_id"
                " WHERE t.machine_state IS NOT NULL AND (a.link_id = ANY(CAST(:l AS bigint[])) OR EXISTS"
                " (SELECT 1 FROM jsonb_array_elements_text(COALESCE(a.evidence -> 'links', '[]'::jsonb)) x"
                " WHERE x::bigint = ANY(CAST(:l AS bigint[])))) ORDER BY t.tension_id"
            ),
            {"l": list(links)},
        ).scalars()
    )


def property_links_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    if scope.policy is RemovalPolicy.PERSONAL or not scope.chunk_ids:
        return RuleResult("property_links")
    p = {"c": list(scope.chunk_ids)}
    gone = [
        int(x)
        for x in conn.execute(text(f"SELECT l.link_id {_GONE_LINKS_SQL} ORDER BY 1"), p).scalars()
    ]
    held: list[uuid.UUID] = []
    if gone:
        for tid in _rest_on(conn, gone):
            row = acts.lock_tension(conn, tid)
            if row is None or row.person or row.state is None:
                continue
            got = acts.write_act(
                conn,
                row,
                acts.Act(
                    "M-6",
                    "held",
                    acts.cell_of_row(conn, row),
                    evidence={"trigger": "removal", "held_reason": K.HELD_LINK},
                    needs_reeval=True,
                ),
            )
            if got is not None:
                held.append(tid)
        # the key has no delete action and no constraint is changed (INV.07): an act keeps the id in its evidence
        conn.execute(
            text(
                "UPDATE km.conflict_acts SET link_id = NULL WHERE link_id = ANY(CAST(:l AS bigint[]))"
            ),
            {"l": gone},
        )
        conn.execute(
            text("DELETE FROM km.property_links WHERE link_id = ANY(CAST(:l AS bigint[]))"),
            {"l": gone},
        )
    narrowed = conn.execute(
        text(
            "UPDATE km.property_links l SET evidence_chunk_ids = ARRAY(SELECT u.x FROM unnest(l.evidence_chunk_ids)"
            " WITH ORDINALITY u(x, n) JOIN km.chunks k ON k.chunk_id = u.x ORDER BY u.n)"
            " WHERE l.evidence_chunk_ids && CAST(:c AS uuid[]) AND EXISTS (SELECT 1 FROM unnest(l.evidence_chunk_ids) y"
            " WHERE NOT EXISTS (SELECT 1 FROM km.chunks k WHERE k.chunk_id = y))"
        ),
        p,
    ).rowcount
    if held:
        owners = conn.execute(
            text(
                "SELECT DISTINCT unnest(entity_ids) FROM km.tensions WHERE tension_id = ANY(CAST(:t AS uuid[]))"
            ),
            {"t": held},
        ).scalars()
        recheck.subjects(conn, owners)
    return RuleResult(
        "property_links",
        counts={
            "property_links": len(gone),
            "property_links.narrowed": narrowed,
            "tensions.held": len(held),
        },
        ids={"property_links": tuple(str(x) for x in gone), "tensions.held": tuple(map(str, held))},
    )


def property_links_read(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    if scope.policy is RemovalPolicy.PERSONAL:
        return {}
    return {
        "property_links.ungrounded": int(
            conn.execute(
                text(f"SELECT count(*) {_GONE_LINKS_SQL}"), {"c": list(scope.chunk_ids)}
            ).scalar_one()
        )
    }


# --- tensions and acts --------------------------------------------------------------------------------------------------

_GONE_POLE = "EXISTS (SELECT 1 FROM unnest(t.pole_claims) p WHERE NOT EXISTS (SELECT 1 FROM km.claims c WHERE c.claim_id = p))"


def conflicts_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    if scope.policy is RemovalPolicy.PERSONAL:
        return _delete_personal(conn, scope)
    done: dict[str, list[uuid.UUID]] = {}
    returns = scope.act is RemovalAct.REINGEST_IN_PLACE
    gates = plane.read_gates(conn) if scope.tension_ids and plane.acts_on() else None
    for tid in scope.tension_ids:
        row = acts.lock_tension(conn, tid)
        if row is None:
            continue
        gone = conn.execute(
            text(f"SELECT {_GONE_POLE} FROM km.tensions t WHERE t.tension_id = :t"), {"t": tid}
        ).scalar_one()
        cell = acts.cell_of_row(conn, row)
        lit = gates is not None and gates.is_lit(cell, "act")
        if gone and not returns and not row.person and lit:
            if (
                acts.retract(conn, row, reason=K.RETRACT_POLE_REMOVED, trigger="removal", cell=cell)
                is not None
            ):
                done.setdefault("tensions.retracted", []).append(tid)
            continue
        if not row.person and row.values["retracted_at"] is not None:
            continue  # retracted already: a second run changes nothing
        if gone and not row.person and row.state is not None and not (lit and row.state == "held"):
            why = {"held_reason": K.HELD_POLE_CHANGED} if lit else {}
            acts.write_act(
                conn,
                row,
                acts.Act(
                    "M-6",
                    "held" if lit else None,
                    cell,
                    evidence={"trigger": "removal", **why},
                    needs_reeval=True,
                ),
            )
            done.setdefault("tensions.held" if lit else "tensions.undone", []).append(tid)
            continue
        if conn.execute(
            text(
                "UPDATE km.tensions SET needs_reeval = true WHERE tension_id = :t AND NOT needs_reeval"
            ),
            {"t": tid},
        ).rowcount:
            done.setdefault("tensions.flagged", []).append(tid)
    return RuleResult(
        "tensions",
        counts={k: len(v) for k, v in done.items()},
        ids={k: tuple(map(str, v)) for k, v in done.items()},
    )


def conflicts_read(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    """SHARED, every count 0 after the rule but none is a gate: ``tensions.missing`` (a deleted row),
    ``tensions.unmarked`` (a gone pole, and neither retracted nor flagged), ``tensions.machine_state`` (a gone pole under
    a standing machine state no person took over). PERSONAL: the tensions left to delete."""
    if scope.policy is RemovalPolicy.PERSONAL:
        return {"tensions": len(_personal_set(conn, scope))}
    p = {"t": list(scope.tension_ids)}

    def n(where: str) -> int:
        return int(
            conn.execute(
                text(
                    f"SELECT count(*) FROM km.tensions t WHERE t.tension_id = ANY(CAST(:t AS uuid[])) AND {where}"
                ),
                p,
            ).scalar_one()
        )

    return {
        "tensions.missing": len(scope.tension_ids) - n("true"),
        "tensions.unmarked": n(f"{_GONE_POLE} AND t.retracted_at IS NULL AND NOT t.needs_reeval"),
        "tensions.machine_state": 0
        if scope.act is RemovalAct.REINGEST_IN_PLACE
        else n(
            f"{_GONE_POLE} AND t.machine_state IS NOT NULL AND NOT {acts.person_touched_sql('t')}"
        ),
    }


# --- the personal half ----------------------------------------------------------------------------------------------------


def _personal_set(conn: Connection, scope: RemovalScope) -> list[uuid.UUID]:
    """The tensions a deleted fact was a pole of, and those naming a subject that no longer exists (the retirement
    runs before this rule)."""
    p: dict[str, Any] = {"s": scope.store}
    lost = list(scope.entity_ids)
    live: set[uuid.UUID] = set()
    if lost:
        live = set(
            conn.execute(
                text(
                    "SELECT entity_id FROM km.entities WHERE store_id = :s AND entity_id = ANY(:e)"
                ),
                {**p, "e": lost},
            ).scalars()
        )
    gone = [e for e in lost if e not in live]
    if not scope.claim_ids and not gone:
        return []
    return list(
        conn.execute(
            text(
                "SELECT tension_id FROM km.tensions WHERE store_id = :s"
                " AND (pole_claims && CAST(:c AS text[]) OR entity_ids && CAST(:g AS uuid[]))"
            ),
            {**p, "c": list(scope.claim_ids), "g": gone},
        ).scalars()
    )


def _delete_personal(conn: Connection, scope: RemovalScope) -> RuleResult:
    ids = _personal_set(conn, scope)
    if not ids:
        return RuleResult("tensions")
    n = conn.execute(
        text("DELETE FROM km.tensions WHERE store_id = :s AND tension_id = ANY(:t)"),
        {"s": scope.store, "t": ids},
    ).rowcount
    return RuleResult("tensions", counts={"tensions": max(0, n)})
