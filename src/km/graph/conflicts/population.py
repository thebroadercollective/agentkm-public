"""D-1, WHO IS COMPARED WITH WHOM while the plane's acts are on (DESIGN-KG 1.8.1 D-1; 1.7 ATTRIBUTE IDENTITY, PL-1 ..
PL-4; P-9 signed, R-147-88): the candidate statements and the PROPERTY CLASSES of one entity.

THE STATEMENTS are contradict's own with two more tests: hidden facts out, and a holder's facts only for the document
whose job this is (H-1). The contradiction hold stays byte for byte (INV.05f; R-143-81): nothing here widens it.

A PROPERTY CLASS is a closure over an entity's WORDINGS (language, normalised words):
  (a) equal wordings are one;  a wording that IS the name or an alias of its attribute joins that attribute
      (code equality; a person's attribute merge lives in the aliases and in the moved facts, so it groups too);
  (b) a SAME link of THIS entity joins two wordings, a person's before a machine's;
  (c) a hint bind or a trigram bind joins nothing: two wordings it put under one attribute are only NEIGHBOURS.
A recorded DIFFERENT keeps two classes apart: a machine SAME whose edge would join them is not taken. It never parts
what (a) joined: equality is the key, and a person's merge stands over a machine's link (V-HUMAN).

NEIGHBOURS: pairs of two classes that may still be one property: the verifier is asked the property question. They are
the classes whose facts' categories sit in one GROUP, or, where a wording has no category yet, under one attribute.
"Neighbouring groups" (1.7) is a table lane L4's category list does not have: :data:`NEIGHBOUR_GROUPS` is empty.

THE ONE READER of km.property_links is :func:`read_links` (PL-2, pinned by a source census)."""

from __future__ import annotations

import re
import unicodedata
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import Any

from sqlalchemy import Connection, text
from sqlalchemy.sql.elements import TextClause

from km.common.db import allowlist_read
from km.graph.contract.fragments import hide_predicate
from km.graph.contract.levers import graph_levers

__all__ = [
    "NEIGHBOUR_GROUPS",
    "Categories",
    "Link",
    "PropertyClasses",
    "Wording",
    "graph_population",
    "hidden_out",
    "hide_on",
    "property_classes",
    "qualifier_key",
    "read_categories",
    "read_links",
]

#: (language, normalised words): the key of km.property_links (PL-1). km.property_map is keyed FINER, on purpose
#: (km.graph.properties.wording: punctuation kept, the grain the labelled check read): two wordings of one key there have one
#: key here (pinned there). A category is read from the fact (claims.property_category), so the two tables are never joined.
Wording = tuple[str, str]
#: Unordered pairs of category groups read as neighbours. Empty until the category list states them (OI-1208).
NEIGHBOUR_GROUPS: frozenset[frozenset[str]] = frozenset()

_PUNCT = re.compile(r"[\W_]+", re.UNICODE)


def qualifier_key(surface: str | None) -> str:
    """A property wording's normalised words: NFKC, casefold, every run of punctuation, underscore or space one space."""
    return " ".join(
        _PUNCT.sub(" ", unicodedata.normalize("NFKC", surface or "").casefold()).split()
    )


# --- the candidate statements -----------------------------------------------------------------------------------------


def hide_on(toml: Mapping[str, Any]) -> bool:
    """Is any hide of lane L4 switched on ([graph.hide])?"""
    levers = graph_levers(toml)
    return bool(levers.hide_categories) or levers.hide_unresolved_reference


def hidden_out(base: TextClause) -> TextClause:
    """``base`` (one of contradict's candidate statements) without hidden facts: for the hide alone, acts off."""
    return text(f"{base.text} AND {hide_predicate('c')}")


def graph_population(base: TextClause) -> TextClause:
    """``base`` while the acts are on: hidden facts out, and a holder only inside its own document. Binds
    ``:job_doc`` (the job's document or NULL) and ``:job_entities`` (the job's own subjects, before the 1-hop walk): a
    holder reached over a relation belongs to another document and is not compared here; its own document's job does
    it. A holder's facts are one document's (H-1), so nothing crosses documents on one."""
    return text(
        f"{base.text} AND {hide_predicate('c')}"
        " AND NOT EXISTS (SELECT 1 FROM km.entities h WHERE h.entity_id = c.entity_id AND h.standing = 'holder'"
        " AND NOT (c.entity_id = ANY(CAST(:job_entities AS uuid[]))"
        " AND (CAST(:job_doc AS uuid) IS NULL OR c.doc_id = CAST(:job_doc AS uuid))))"
    )


# --- categories (lane L4's rows) --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Categories:
    """``category id -> (group, multi_valued)``. Empty before lane L4's fill: nothing is typed C-MULTI and no two
    wordings are neighbours by group."""

    rows: Mapping[str, tuple[str, bool]]

    def group(self, category: str | None) -> str | None:
        got = self.rows.get(category or "")
        return got[0] if got else None

    def multi_valued(self, category: str | None) -> bool | None:
        got = self.rows.get(category or "")
        return got[1] if got else None


def read_categories(conn: Connection) -> Categories:
    """Through the contract's one road to the category list (CONTRACT-K3 2.2, C-2)."""
    with allowlist_read(conn) as c:
        rows = c.execute(
            text("SELECT category_id, category_group, multi_valued FROM km.property_categories")
        ).all()
    return Categories(
        {str(r.category_id): (str(r.category_group), bool(r.multi_valued)) for r in rows}
    )


# --- links (PL-1, PL-2) ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Link:
    link_id: int
    entity_id: uuid.UUID
    a: Wording
    b: Wording
    verdict: str
    person: bool


_LINKS_SQL = text(
    "SELECT link_id, entity_id, language_a, norm_surface_a, language_b, norm_surface_b, verdict, actor"
    " FROM km.property_links WHERE entity_id = ANY(CAST(:e AS uuid[])) AND reverted_by IS NULL ORDER BY link_id"
)


def read_links(conn: Connection, entity_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, list[Link]]:
    """THE ONE READER of km.property_links (PL-2). Never on a personal store (no grant)."""
    out: dict[uuid.UUID, list[Link]] = {}
    for r in conn.execute(_LINKS_SQL, {"e": list(entity_ids)}):
        out.setdefault(r.entity_id, []).append(
            Link(
                int(r.link_id),
                r.entity_id,
                (r.language_a, r.norm_surface_a),
                (r.language_b, r.norm_surface_b),
                r.verdict,
                r.actor != "machine",
            )
        )
    return out


# --- the closure ------------------------------------------------------------------------------------------------------


class _Union:
    def __init__(self) -> None:
        self.parent: dict[Any, Any] = {}

    def find(self, x: Any) -> Any:
        self.parent.setdefault(x, x)
        root = x
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[x] != root:
            self.parent[x], x = root, self.parent[x]
        return root

    def join(self, x: Any, y: Any) -> None:
        rx, ry = self.find(x), self.find(y)
        if rx != ry:
            lo, hi = sorted((rx, ry), key=repr)
            self.parent[hi] = lo


@dataclass(frozen=True)
class PropertyClasses[T]:
    """One entity's statements by property class, and the pairs of classes the property question is open for."""

    groups: tuple[tuple[T, ...], ...]
    neighbours: tuple[tuple[int, int], ...]
    #: wording -> its class by (a) and a PERSON's links alone; two wordings of one group that differ here stand
    #: together only by a machine's SAME links
    base: Mapping[Wording, int]
    #: per group, the machine SAME links that were taken to build it
    machine_links: tuple[tuple[int, ...], ...]

    def rests_on(self, group: int, a: Wording, b: Wording) -> tuple[int, ...]:
        """The machine links a comparison inside ``group`` rests on (PL-3, PL-5); none where equality or a person
        joined the two wordings."""
        return () if self.base[a] == self.base[b] else self.machine_links[group]


def property_classes[T](
    facts: Sequence[T],
    links: Sequence[Link],
    categories: Categories,
    *,
    wording: Callable[[T], Wording],
    attribute: Callable[[T], uuid.UUID],
    names_attribute: Callable[[T], bool],
    category: Callable[[T], str | None],
) -> PropertyClasses[T]:
    """The closure of the module docstring over one entity's facts. Deterministic in the facts' and links' order."""
    u = _Union()
    nodes: dict[Wording, list[T]] = {}
    for f in facts:
        w = wording(f)
        u.find(w)
        nodes.setdefault(w, []).append(f)
        if names_attribute(f):
            u.join(w, ("attribute", str(attribute(f))))

    live = [x for x in links if x.a in nodes and x.b in nodes]
    cuts = [x for x in live if x.verdict == "different"]

    def parted(x: Link) -> bool:
        """Would joining x's ends close a path across a recorded DIFFERENT?"""
        ends = {u.find(x.a), u.find(x.b)}
        return any(u.find(c.a) != u.find(c.b) and {u.find(c.a), u.find(c.b)} == ends for c in cuts)

    for x in (x for x in live if x.verdict == "same" and x.person):
        if not any(c.person and {c.a, c.b} == {x.a, x.b} and c.link_id > x.link_id for c in cuts):
            u.join(x.a, x.b)
    base_ids: dict[Any, int] = {}
    base = {w: base_ids.setdefault(u.find(w), len(base_ids)) for w in nodes}
    taken: list[Link] = []
    for x in (x for x in live if x.verdict == "same" and not x.person):
        if u.find(x.a) != u.find(x.b) and not parted(x):
            u.join(x.a, x.b)
            taken.append(x)

    by_root: dict[Any, list[T]] = {}
    for w, members in nodes.items():
        by_root.setdefault(u.find(w), []).extend(members)
    roots = sorted(by_root, key=repr)
    groups = tuple(tuple(by_root[r]) for r in roots)

    cut_roots = {frozenset((u.find(c.a), u.find(c.b))) for c in cuts}
    facets = []
    for g in groups:
        cats = {categories.group(category(f)) for f in g}
        unmapped = {attribute(f) for f in g if categories.group(category(f)) is None}
        facets.append((cats - {None}, unmapped, {attribute(f) for f in g}))
    near = []
    for i, j in combinations(range(len(groups)), 2):
        if frozenset((roots[i], roots[j])) in cut_roots:
            continue  # a recorded DIFFERENT: two properties, not compared
        (gi, ui, ai), (gj, uj, aj) = facets[i], facets[j]
        by_group = bool(gi & gj) or any(
            frozenset((x, y)) in NEIGHBOUR_GROUPS for x in gi for y in gj
        )
        if by_group or (ui & aj) or (uj & ai):
            near.append((i, j))
    on = tuple(tuple(x.link_id for x in taken if u.find(x.a) == r) for r in roots)
    return PropertyClasses(groups, tuple(near), base, on)
