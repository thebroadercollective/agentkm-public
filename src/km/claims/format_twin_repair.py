"""OI-1087 repair: merge the stored SAME-DOCUMENT format-variant twin entities (session 143).

The forward fix (``resolve._coalesce_cross_language_mints`` and
``relate._coalesce_format_variant_mints`` on :func:`km.claims.entity_lint.mint_twin_key`) stops one
name written two ways in one document from minting two entities. This module repairs the twins
minted BEFORE it, and ONLY the population that fix would have coalesced:

* every member is LIVE (``active`` / ``provisional``, never merged);
* every member was minted by one resolver/relate MINT audit row (``resolver.mint``,
  ``resolver.mint_provisional``, ``relate.mint``, ``relate.mint_provisional``; a ``concepts.seed``
  mint is NOT in the population, review m5) naming the SAME document, by the SAME producer, in the SAME stage transaction (equal
  ``created_at``, which is the transaction's ``now()``);
* their minted surfaces share one :func:`mint_twin_key` and differ verbatim (relate groups per
  language, as its coalesce does).

Twins minted by DIFFERENT documents or stage runs are NOT this population: some of them were
deliberate splits (a homonym divert, the LLM's "new", a vetoed accept) and stay with their review
items (invariant 4: split over merge).

Each group folds into ONE winner (an ``active`` member first, then the most claims, then the
smallest uuid) through :func:`km.claims.merge.merge_entities` — the review-accept path's own
operation: claims, relations and aliases move, clusters recompute, contradict re-runs for the
winner and the loser's page retires (invariant 2), and every merge writes its own ``entity.merge``
reversal record. All merges of one run carry ONE actor, ``system:oi1087-format-twin-repair:<nonce>``,
and one ``entity.format_twin_repair`` audit row lists them, so :func:`revert` (``km entities
unmerge-format-twins``) replays every merge backwards (invariant 3: audited and reversible).
An OPEN ``entity_merge`` review item whose two sides are both in one repaired group is the
question the repair answers: it is closed ``auto_resolved`` by the same actor and reopened by the
revert. An open ``entity_merge`` item naming a loser against an OUTSIDE entity has that side
re-pointed to the winner (restored by the revert); an ``entity_provisional`` item naming a loser
is counted and left (its accept is a no-op on a merged entity).

Dry run by default (a READ ONLY transaction); ``apply`` refuses unless ``expect`` equals the
number of merges the population gives at apply time. Counts only are printed (LANE.09).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import text

from km.claims.entity_lint import mint_twin_key
from km.graph.contract.fragments import standing_predicate
from km.graph.contract.levers import GraphLevers
from km.graph.contract.rows import Touched
from km.graph.errors import MergeRefusedByPerson

ACTOR_PREFIX = "system:oi1087-format-twin-repair"
RUN_ACTION = "entity.format_twin_repair"
REVERT_ACTION = "entity.format_twin_repair_revert"
MINT_ACTIONS = (
    "resolver.mint",
    "resolver.mint_provisional",
    "relate.mint",
    "relate.mint_provisional",
)

_LIVE_SQL = text(
    "SELECT e.entity_id, e.canonical_name, e.status, e.created_at, e.claim_count FROM km.entities e "
    f"WHERE e.merged_into IS NULL AND e.status IN ('active', 'provisional') AND {standing_predicate('e')}"
)

_MINTS_SQL = text(
    "SELECT ref->>'entity_id' AS entity_id, action, ref->>'surface' AS surface, "
    "       ref->>'language' AS language, ref->>'doc_id' AS doc_id "
    "  FROM km.audit_log WHERE action = ANY(:actions) AND ref->>'entity_id' = ANY(:ids) "
    " ORDER BY id"  # review m6: the FIRST mint row of an entity (a re-drain may write more)
)

_OPEN_ITEMS_SQL = text(
    "SELECT item_id, kind::text AS kind, ref->>'left_entity_id' AS l, "
    "       ref->>'right_entity_id' AS r, ref->>'entity_id' AS e "
    "  FROM km.review_items WHERE status = 'open' "
    "   AND kind IN ('entity_merge', 'entity_provisional') "
    "   AND (ref->>'left_entity_id' = ANY(:ids) OR ref->>'right_entity_id' = ANY(:ids) "
    "        OR ref->>'entity_id' = ANY(:ids))"
)


@dataclass(frozen=True)
class Member:
    entity_id: str
    status: str
    claim_count: int
    surface: str


@dataclass(frozen=True)
class TwinGroup:
    doc_id: str
    producer: str  # 'resolver' | 'relate' | 'concepts'
    members: tuple[Member, ...]

    @property
    def winner(self) -> Member:
        return sorted(
            self.members, key=lambda m: (m.status != "active", -m.claim_count, m.entity_id)
        )[0]

    @property
    def losers(self) -> tuple[Member, ...]:
        w = self.winner
        return tuple(m for m in self.members if m.entity_id != w.entity_id)


@dataclass
class Plan:
    groups: list[TwinGroup] = field(default_factory=list)
    excluded_groups: int = 0
    pair_items: list[str] = field(default_factory=list)  # open entity_merge items inside a group
    #: open entity_merge items naming a loser on ONE side and an entity outside its group on the
    #: other: (item_id, 'left' | 'right', loser uuid, winner uuid). Accepting such an item after
    #: the merge would fold a tombstone (merge_entities refuses a non-live side), so the side is
    #: RE-POINTED to the winner -- the question "is X the same as this name?" now asks it of the
    #: entity that carries the name (the OI-547 rule) -- and restored by the revert.
    repoint_items: list[tuple[str, str, str, str]] = field(default_factory=list)
    #: open entity_merge items naming a loser against an outside entity that ALREADY has an open
    #: item with the winner (or with another loser of the group, re-pointed first): re-pointing
    #: would leave two open items on one pair, and accepting one would make the other name a
    #: tombstone again -- so these are closed like the pair items (reopened by the revert).
    duplicate_items: list[str] = field(default_factory=list)
    #: open entity_provisional items naming a loser: left alone (accepting one is a no-op on a
    #: merged entity), counted.
    provisional_items_naming_a_loser: int = 0

    @property
    def merges(self) -> int:
        return sum(len(g.losers) for g in self.groups)

    def counts(self) -> dict[str, Any]:
        statuses: dict[str, int] = {}
        for g in self.groups:
            k = "+".join(sorted({m.status for m in g.members}))
            statuses[k] = statuses.get(k, 0) + 1
        return {
            "groups": len(self.groups),
            "merges": self.merges,
            "documents": len({g.doc_id for g in self.groups}),
            "claims_moved": sum(m.claim_count for g in self.groups for m in g.losers),
            "groups_by_status": dict(sorted(statuses.items())),
            "groups_by_producer": _tally(g.producer for g in self.groups),
            "excluded_groups": self.excluded_groups,
            "pair_items_to_close": len(self.pair_items),
            "merge_items_to_repoint": len(self.repoint_items),
            "duplicate_items_to_close": len(self.duplicate_items),
            "provisional_items_naming_a_loser": self.provisional_items_naming_a_loser,
        }


def _tally(xs: Iterable[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for x in xs:
        out[x] = out.get(x, 0) + 1
    return dict(sorted(out.items()))


def find_groups(
    live: Iterable[Mapping[str, Any]],
    mints: Mapping[str, Mapping[str, Any]],
) -> list[TwinGroup]:
    """PURE: the repair population from live entity rows and their mint audit rows.

    ``live`` rows carry entity_id, canonical_name, status, created_at, claim_count; ``mints`` maps
    entity_id -> {action, surface, language, doc_id}. A candidate bucket (equal created_at, equal
    mint_twin_key of the canonical name) becomes a group only if every member has a mint row of
    one producer naming one document, the minted surfaces share one mint_twin_key, and at least
    two of them differ verbatim (case-insensitively)."""
    buckets: dict[tuple[Any, str], list[Mapping[str, Any]]] = {}
    for r in live:
        name = r["canonical_name"] or ""
        buckets.setdefault((r["created_at"], mint_twin_key(name)), []).append(r)
    groups: list[TwinGroup] = []
    for (_, key), rows in buckets.items():
        if len(rows) < 2 or not key:
            continue
        rows_m = [(r, mints.get(str(r["entity_id"]))) for r in rows]
        if any(m is None for _, m in rows_m):
            continue
        producers = {str(m["action"]).split(".")[0] for _, m in rows_m if m is not None}
        docs = {m["doc_id"] for _, m in rows_m if m is not None}
        if len(producers) != 1 or len(docs) != 1 or None in docs:
            continue
        surfaces = [str((m or {}).get("surface") or "") for _, m in rows_m]
        if len({mint_twin_key(s) for s in surfaces}) != 1:
            continue
        producer = producers.pop()
        if producer != "resolver":  # relate's coalesce groups per language
            if len({(m or {}).get("language") for _, m in rows_m}) != 1:
                continue
        if len({s.casefold() for s in surfaces}) < 2:
            continue  # identical spellings: not this defect's twins
        members = tuple(
            sorted(
                (
                    Member(
                        entity_id=str(r["entity_id"]),
                        status=str(r["status"]),
                        claim_count=int(r["claim_count"] or 0),
                        surface=s,
                    )
                    for (r, _), s in zip(rows_m, surfaces, strict=True)
                ),
                key=lambda m: m.entity_id,
            )
        )
        groups.append(TwinGroup(doc_id=str(docs.pop()), producer=producer, members=members))
    groups.sort(key=lambda g: (g.doc_id, g.members[0].entity_id))
    return groups


def build_plan(conn, *, exclude_doc_ids: Iterable[str] = ()) -> Plan:
    """Read the population (reads only)."""
    live = [dict(r) for r in conn.execute(_LIVE_SQL).mappings()]
    by_bucket: dict[tuple[Any, str], list[str]] = {}
    for r in live:
        by_bucket.setdefault(
            (r["created_at"], mint_twin_key(r["canonical_name"] or "")), []
        ).append(str(r["entity_id"]))
    cand_ids = sorted({i for ids in by_bucket.values() if len(ids) > 1 for i in ids})
    cand = set(cand_ids)
    mints: dict[str, dict[str, Any]] = {}
    if cand_ids:
        for r in conn.execute(
            _MINTS_SQL, {"actions": list(MINT_ACTIONS), "ids": cand_ids}
        ).mappings():
            mints.setdefault(str(r["entity_id"]), dict(r))
    groups = find_groups((r for r in live if str(r["entity_id"]) in cand), mints)
    excluded = {str(d) for d in exclude_doc_ids}
    plan = Plan(
        groups=[g for g in groups if g.doc_id not in excluded],
        excluded_groups=sum(1 for g in groups if g.doc_id in excluded),
    )
    _sort_items(conn, plan)
    return plan


def _sort_items(conn, plan: Plan) -> None:
    """Read the open items that name a member of the plan's groups and say what each becomes once every loser of a group is
    its winner: closed with the pair, re-pointed, or closed as a duplicate."""
    group_of = {m.entity_id: i for i, g in enumerate(plan.groups) for m in g.members}
    winner_of = {m.entity_id: g.winner.entity_id for g in plan.groups for m in g.losers}
    member_ids = sorted(group_of)
    if member_ids:
        rows = sorted(
            conn.execute(_OPEN_ITEMS_SQL, {"ids": member_ids}).mappings(),
            key=lambda r: str(r["item_id"]),
        )
        # (winner, outside entity) pairs that already carry an open entity_merge item.
        covered: set[frozenset[str]] = set()
        for r in rows:
            if r["kind"] == "entity_merge" and r["l"] and r["r"]:
                for a, b in ((r["l"], r["r"]), (r["r"], r["l"])):
                    if a in group_of and a not in winner_of and b not in group_of:
                        covered.add(frozenset((a, b)))
        for r in rows:
            touches_loser = (r["l"] in winner_of) or (r["r"] in winner_of) or (r["e"] in winner_of)
            if not touches_loser:
                continue
            if r["kind"] != "entity_merge":
                plan.provisional_items_naming_a_loser += 1
                continue
            gl, gr = group_of.get(r["l"] or ""), group_of.get(r["r"] or "")
            if gl is not None and gl == gr:
                plan.pair_items.append(str(r["item_id"]))
                continue
            sides = [
                (side, eid)
                for side, eid in (("left", r["l"]), ("right", r["r"]))
                if eid in winner_of
            ]
            if not sides:
                continue
            if len(sides) == 2:  # two losers of two groups: re-point both, nothing to dedupe on
                plan.repoint_items.extend(
                    (str(r["item_id"]), side, eid, winner_of[eid]) for side, eid in sides
                )
                continue
            outside = r["r"] if sides[0][0] == "left" else r["l"]
            key = frozenset((winner_of[sides[0][1]], str(outside)))
            if key in covered:
                plan.duplicate_items.append(str(r["item_id"]))
                continue
            covered.add(key)
            for side, eid in sides:
                plan.repoint_items.append((str(r["item_id"]), side, eid, winner_of[eid]))
    plan.pair_items.sort()
    plan.repoint_items.sort()
    plan.duplicate_items.sort()


def _as_merged(conn, plan: Plan, refused: list[dict[str, str]]) -> Plan:
    """The plan of what was DONE, where a person kept a pair apart (OI-1278): a refused loser is a row outside its group, and a
    group with no loser left is none. The open items are sorted again on those groups, so that none is closed, or
    pointed elsewhere, for a merge that did not happen, and none is left on a row that was merged."""
    out = {r["loser"] for r in refused}
    groups = [
        replace(g, members=tuple(m for m in g.members if m.entity_id not in out))
        for g in plan.groups
    ]
    done = Plan(
        groups=[g for g in groups if len(g.members) > 1], excluded_groups=plan.excluded_groups
    )
    _sort_items(conn, done)
    return done


def apply(
    conn,
    plan: Plan,
    *,
    merge_flags: Mapping[str, bool],
    graph: GraphLevers | None,
    operator: str,
    note: str = "",
) -> dict[str, Any]:
    """Merge every group's losers into its winner on ``conn`` (the caller's ONE transaction),
    close the pair-internal open entity_merge items, write the run audit row. Returns its ref."""
    from km.claims.merge import merge_entities

    if not operator or not operator.strip():
        raise ValueError("apply needs the human operator who runs the owner act (invariant 3)")
    nonce = uuid.uuid4().hex[:12]
    actor = f"{ACTOR_PREFIX}:{nonce}"
    merged: list[dict[str, str]] = []
    refused: list[dict[str, str]] = []
    for g in plan.groups:
        w = g.winner
        for loser in g.losers:
            try:
                merge_entities(
                    conn,
                    winner=uuid.UUID(w.entity_id),
                    loser=uuid.UUID(loser.entity_id),
                    actor=actor,
                    by="machine",
                    graph=graph,
                    fold=bool(merge_flags.get("fold")),
                    intervals=bool(merge_flags.get("intervals")),
                    canon=bool(merge_flags.get("canon")),
                )
            except MergeRefusedByPerson:
                # a person keeps the two apart (OI-1278): raised before any write; the run goes on with the next pair
                refused.append({"winner": w.entity_id, "loser": loser.entity_id})
                continue
            merged.append({"winner": w.entity_id, "loser": loser.entity_id})
    if refused:
        plan = _as_merged(conn, plan, refused)
    # Invariant 2: the WINNER's page re-renders from the merged claim store. merge_entities queues
    # it itself while the contradiction producer is off (OI-1138 F-1; the contradict requeue is
    # refused at enqueue, D-763), so this enqueue then coalesces to 0; with the producer on,
    # merge_entities leaves it to the contradict requeue and this enqueue covers it at once.
    from km.synth.regen_pages import enqueue_regen_pages

    enqueue_regen_pages(conn, sorted({g.winner.entity_id for g in plan.groups}))
    closed: list[str] = []
    to_close = sorted({*plan.pair_items, *plan.duplicate_items})
    if to_close:
        closed = [
            str(r[0])
            for r in conn.execute(
                text(
                    "UPDATE km.review_items SET status = 'auto_resolved', decided_by = :a, "
                    "decided_at = now(), decision = jsonb_build_object('action', 'auto_resolved', "
                    "'reason', 'format_twin_repair', 'oi', 'OI-1087') "
                    "WHERE item_id = ANY(CAST(:ids AS uuid[])) AND status = 'open' "
                    "RETURNING item_id"
                ),
                {"a": actor, "ids": to_close},
            ).all()
        ]
    repointed: list[dict[str, str]] = []
    for item_id, side, loser_id, winner_id in plan.repoint_items:
        hit = conn.execute(
            text(
                "UPDATE km.review_items SET ref = jsonb_set(ref, CAST(:path AS text[]), "
                "to_jsonb(CAST(:w AS text))) "
                "WHERE item_id = CAST(:i AS uuid) AND status = 'open' AND ref->>:k = :l "
                "RETURNING item_id"
            ),
            {
                "path": "{" + side + "_entity_id}",
                "w": winner_id,
                "i": item_id,
                "k": side + "_entity_id",
                "l": loser_id,
            },
        ).first()
        if hit is not None:
            repointed.append({"item_id": item_id, "side": side, "from": loser_id, "to": winner_id})
    ref = {
        "oi": "OI-1087",
        "actor": actor,
        "operator": operator.strip(),
        "nonce": nonce,
        "note": note,
        "counts": plan.counts() | ({"refused_by_a_person": len(refused)} if refused else {}),
        "merges": merged,
        **({"refused_by_a_person": refused} if refused else {}),
        "closed_items": sorted(closed),
        "repointed_items": repointed,
    }
    conn.execute(
        text("INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb))"),
        {"a": actor, "ac": RUN_ACTION, "r": json.dumps(ref)},
    )
    return ref


def revert(
    conn,
    *,
    run_audit_id: int,
    actor: str,
    merge_flags: Mapping[str, bool],
    graph: GraphLevers | None,
) -> dict[str, Any]:
    """Reverse one repair run: unmerge every ``entity.merge`` of its actor, newest first, and
    reopen the items it closed. Refuses a row that is not a repair run or was already reverted."""
    from km.claims.merge import unmerge_entities
    from km.graph.subjects.listed import reconcile_touched

    row = (
        conn.execute(
            text("SELECT action, actor, ref FROM km.audit_log WHERE id = :i"), {"i": run_audit_id}
        )
        .mappings()
        .first()
    )
    if row is None or row["action"] != RUN_ACTION:
        raise ValueError(f"audit row {run_audit_id} is not a {RUN_ACTION} row")
    run_actor = str(row["actor"])
    done = conn.execute(
        text("SELECT 1 FROM km.audit_log WHERE action = :ac AND ref->>'run_audit_id' = :i"),
        {"ac": REVERT_ACTION, "i": str(run_audit_id)},
    ).first()
    if done is not None:
        raise ValueError(f"repair run {run_audit_id} was already reverted")
    merges = conn.execute(
        text(
            "SELECT id, ref FROM km.audit_log WHERE action = 'entity.merge' AND actor = :a "
            "ORDER BY id DESC"
        ),
        {"a": run_actor},
    ).all()
    touched = Touched()
    for m in merges:
        unmerge_entities(
            conn,
            audit_ref=dict(m.ref),
            actor=actor,
            by="run",
            graph=graph,
            fold=bool(merge_flags.get("fold")),
            intervals=bool(merge_flags.get("intervals")),
            canon=bool(merge_flags.get("canon")),
            touched=touched,
        )
    # once, after the last entity lock (OI-1349)
    reconcile_touched(conn, touched, levers=graph, actor=actor)
    items = list((row["ref"] or {}).get("closed_items") or [])
    reopened = 0
    if items:
        reopened = len(
            conn.execute(
                text(
                    "UPDATE km.review_items SET status = 'open', decided_by = NULL, "
                    "decided_at = NULL, decision = NULL "
                    "WHERE item_id = ANY(CAST(:ids AS uuid[])) AND decided_by = :a "
                    "AND status = 'auto_resolved' RETURNING item_id"
                ),
                {"ids": items, "a": run_actor},
            ).all()
        )
    restored = 0
    for rp in (row["ref"] or {}).get("repointed_items") or []:
        side = rp["side"]
        hit = conn.execute(
            text(
                "UPDATE km.review_items SET ref = jsonb_set(ref, CAST(:path AS text[]), "
                "to_jsonb(CAST(:l AS text))) "
                "WHERE item_id = CAST(:i AS uuid) AND status = 'open' AND ref->>:k = :w "
                "RETURNING item_id"  # review m4: never rewrite an item a human has decided since
            ),
            {
                "path": "{" + side + "_entity_id}",
                "l": rp["from"],
                "i": rp["item_id"],
                "k": side + "_entity_id",
                "w": rp["to"],
            },
        ).first()
        restored += hit is not None
    ref = {
        "oi": "OI-1087",
        "run_audit_id": str(run_audit_id),
        "unmerged": len(merges),
        "reopened_items": reopened,
        "restored_item_sides": restored,
    }
    conn.execute(
        text("INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb))"),
        {"a": actor, "ac": REVERT_ACTION, "r": json.dumps(ref)},
    )
    return ref
