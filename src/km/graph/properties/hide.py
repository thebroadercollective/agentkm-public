"""THE REVERSIBLE HIDE (DESIGN-KG 1.7 THE HIDE; R-147-66, R-147-67): claims.hidden_by, the reasons a fact is off the graph's
surfaces. The fact stays in the store and its passage stays searchable as text; every reader of facts asks
``hide_predicate`` (km.graph.contract.fragments; the census: :mod:`km.graph.properties.readers`).

A FACT IS HIDDEN FOR ITS PROPERTY ONLY WHEN ALL FOUR HOLD ('low_value_category'):
  1. the labelled check CONFIRMED this very wording, in this language, with this value type, as a kind (a ``label`` row of
     the wording table). A wording nobody read has no such row and stays visible, whatever a rule or a model calls it;
  2. that kind is on the hide list, [graph.hide].categories (km.toml, his);
  3. the category list gives the kind the value LOW: no list of ours can hide a fact about a work (who wrote, issued or
     published it) or a document kind whose value carries content;
  4. the value is no quantity, the numbering kind apart (the check's value-type veto).
AND FOR AN UNRESOLVED REFERENCE ('unresolved_reference') when [graph.hide].unresolved_reference is on and the detector fires.

BOTH COLUMNS ARE A PURE FUNCTION of the wording table, the hide levers and the fact: nothing is remembered on the claim. So a
recompute after a list or a mapping changed gives exactly what a store that never had the old one holds, and taking a list
back gives the store before it (the restore drill).

A HIDDEN FACT LEAVES ITS CLUSTER'S COUNT AND CANNOT BE ITS PRIMARY: km.claims.cluster_ops:recompute_cluster, called here for
every cluster a change touches. Its entity's pages are queued again; its standing is not touched (a thing the documents
state a fact about has standing, hidden or not: 1.7 ORDER).

ON A PERSONAL STORE NOTHING IS HIDDEN: the confirmations were read on the shared corpus, and how a personal store inherits
such a reading is the owner's to rule (DESIGN-KG 1.12 (iii), R-147-80)."""

from __future__ import annotations

import importlib
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Connection, text

from km.graph.contract.levers import GraphLevers
from km.graph.contract.vocab import HIDE_REASONS
from km.graph.errors import ContractViolation
from km.graph.properties import references
from km.graph.properties.categories import GROUP, VALUE
from km.graph.properties.wording import WordingKey, key_of
from km.graph.properties.wordmap import LABEL, MapRow, claim_value

__all__ = [
    "HIDEABLE",
    "NOTHING",
    "QUANTITY_VETO",
    "Changes",
    "HidePolicy",
    "hidden_for",
    "hide_policy",
    "queue_surfaces",
    "rewrite_claims",
]

LOW_VALUE, UNRESOLVED = HIDE_REASONS

#: The kinds a list may name: LOW by the category list.
HIDEABLE: tuple[str, ...] = tuple(c for c, v in VALUE.items() if v == "LOW")
#: Kinds a quantity is never confirmed for (CARD-PROPLABEL r1.2 section 2, the value-type veto; numbering is exempt).
QUANTITY_VETO: frozenset[str] = frozenset(HIDEABLE) - {"DOC_NUMBERING"}


@dataclass(frozen=True)
class HidePolicy:
    categories: frozenset[str] = frozenset()
    unresolved_reference: bool = False

    @property
    def on(self) -> bool:
        return bool(self.categories) or self.unresolved_reference

    def record(self) -> dict[str, Any]:
        return {
            "categories": sorted(self.categories),
            "unresolved_reference": self.unresolved_reference,
            "detector": references.DETECTOR_VERSION if self.unresolved_reference else None,
        }


NOTHING = HidePolicy()


def hide_policy(levers: GraphLevers, *, personal: bool = False) -> HidePolicy:
    """The policy the levers ask for, or a refusal: a kind that may not be hidden (or a misspelt one) never reads as 'not
    on the list', and no policy is given while a reader of facts does not ask the predicate yet."""
    for c in levers.hide_categories:
        if c not in GROUP:
            raise ContractViolation("[graph.hide].categories names an id outside the category list")
        if c not in HIDEABLE:
            raise ContractViolation(f"[graph.hide].categories: {c} is never hidden by a list")
    policy = HidePolicy(frozenset(levers.hide_categories), levers.hide_unresolved_reference)
    if personal or not policy.on:
        return NOTHING
    from km.graph.properties import readers

    waiting = readers.pending()
    if waiting:
        raise ContractViolation(
            "[graph.hide] is on and these readers of facts do not leave hidden ones out yet: "
            + ", ".join(waiting)
        )
    return policy


def hidden_for(
    row: MapRow | None, *, language: str, value_type: str, value: str | None, policy: HidePolicy
) -> tuple[str, ...]:
    """claims.hidden_by for one fact."""
    out = []
    if (
        row is not None
        and row.method == LABEL
        and row.outcome == "category"
        and row.category_id in policy.categories
        and row.category_id in HIDEABLE
        and not (value_type == "quantity" and row.category_id in QUANTITY_VETO)
    ):
        out.append(LOW_VALUE)
    if policy.unresolved_reference and references.is_unresolved(language, value_type, value):
        out.append(UNRESOLVED)
    return tuple(out)


# --- the one writer of the two claim columns ----------------------------------------------------------------------------


@dataclass
class Changes:
    """What one rewrite changed. Counts and ids only."""

    claims: int = 0
    categories: int = 0
    hidden: int = 0
    shown: int = 0
    unmapped: int = 0
    clusters: set[uuid.UUID] = field(default_factory=set)
    #: entities with a fact hidden or shown again: their pages are queued
    surface: set[uuid.UUID] = field(default_factory=set)
    #: entities with any change: what the conflict plane compares again (1.8.1 M-6)
    entities: set[uuid.UUID] = field(default_factory=set)
    jobs: int = 0

    def counts(self) -> dict[str, int]:
        return {
            "claims": self.claims,
            "categories": self.categories,
            "hidden": self.hidden,
            "shown": self.shown,
            "unmapped": self.unmapped,
            "clusters": len(self.clusters),
            "entities_queued": len(self.surface),
            "jobs": self.jobs,
        }

    def add(self, other: Changes) -> None:
        self.claims += other.claims
        self.categories += other.categories
        self.hidden += other.hidden
        self.shown += other.shown
        self.unmapped += other.unmapped
        self.clusters |= other.clusters
        self.surface |= other.surface
        self.entities |= other.entities
        self.jobs += other.jobs


_CLAIMS_SQL = (
    "SELECT c.claim_id, c.entity_id, c.cluster_id, c.language, c.attribute_surface, c.value_type,"
    " CASE WHEN :refs AND c.value_type = 'text' THEN c.value_raw END AS value, c.property_category, c.hidden_by"
    " FROM km.claims c WHERE {where} ORDER BY c.claim_id"
)
WHERE_DOCUMENT = "c.doc_id = :d"
WHERE_ENTITIES = "c.entity_id = ANY(CAST(:e AS uuid[]))"
WHERE_CLAIMS = "c.claim_id > :a AND c.claim_id <= :b"

_UPDATE_SQL = text(
    "UPDATE km.claims c SET property_category = v.category, hidden_by = string_to_array(v.hidden, ',')"
    " FROM unnest(CAST(:i AS text[]), CAST(:c AS text[]), CAST(:h AS text[])) AS v(claim_id, category, hidden)"
    " WHERE c.claim_id = v.claim_id"
)


def _lock(conn: Connection, entity_ids: Iterable[uuid.UUID]) -> None:
    """The M31 advisory locks, in the order every writer of claims takes them."""
    for e in sorted({str(x) for x in entity_ids}):
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:e))"), {"e": e})


def rewrite_claims(
    conn: Connection,
    *,
    where: str,
    params: Mapping[str, Any],
    rows: Callable[[Sequence[WordingKey]], Mapping[WordingKey, MapRow]],
    policy: HidePolicy,
    apply: bool = True,
) -> Changes:
    """Bring both columns of the facts ``where`` names to what the table and the policy say, recompute every cluster that
    gained or lost a visible fact, and say what moved. In the caller's transaction. The entity locks are taken before a fact
    is hidden or shown (one the caller holds already costs nothing), and the facts are read again under them."""
    from km.claims.cluster_ops import recompute_cluster

    bind = {**params, "refs": policy.unresolved_reference}

    def differences() -> tuple[Changes, list[tuple[str, str | None, str]]]:
        facts = conn.execute(text(_CLAIMS_SQL.format(where=where)), bind).all()
        keys = {r.claim_id: key_of(r.language, r.attribute_surface, r.value_type) for r in facts}
        table = rows(sorted(set(keys.values())))
        ch, updates = Changes(claims=len(facts)), []
        for r in facts:
            row = table.get(keys[r.claim_id])
            category = claim_value(row)
            hidden = hidden_for(
                row, language=r.language, value_type=r.value_type, value=r.value, policy=policy
            )
            ch.unmapped += category is None
            before = tuple(r.hidden_by)
            if (category, hidden) == (r.property_category, before):
                continue
            updates.append((r.claim_id, category, ",".join(hidden)))
            ch.entities.add(r.entity_id)
            ch.categories += category != r.property_category
            if bool(hidden) != bool(before):
                ch.hidden += bool(hidden)
                ch.shown += bool(before)
                ch.surface.add(r.entity_id)
                if r.cluster_id is not None:
                    ch.clusters.add(r.cluster_id)
        return ch, updates

    ch, updates = differences()
    if not apply or not updates:
        return ch
    held: set[uuid.UUID] = set()
    while not ch.surface <= held:
        _lock(conn, ch.surface - held)
        held |= ch.surface
        ch, updates = differences()  # a merge may have moved a fact while the locks were waited for
    if not updates:
        return ch
    conn.execute(
        _UPDATE_SQL,
        {
            "i": [u[0] for u in updates],
            "c": [u[1] for u in updates],
            "h": [u[2] for u in updates],
        },
    )
    for cluster_id in sorted(ch.clusters, key=str):
        recompute_cluster(conn, cluster_id)
    return ch


def queue_surfaces(conn: Connection, changes: Changes, levers: GraphLevers, *, nonce: str) -> int:
    """The pages of every entity that lost or regained a fact, and, while the conflict acts are on, the pairs of every entity
    whose facts changed category or were hidden (1.8.1 M-6). In the caller's transaction."""
    jobs = 0
    if changes.surface:
        from km.synth.regen_pages import enqueue_regen_pages  # lazy: an import cycle otherwise

        jobs += enqueue_regen_pages(conn, changes.surface)
    if changes.entities and levers.conflict_acts:
        # lane L5's, imported inside its lever's branch (CONTRACT-K3 3.7)
        recheck = importlib.import_module("km.graph.conflicts.recheck")
        jobs += int(recheck.subjects(conn, changes.entities, nonce=nonce))
    return jobs
