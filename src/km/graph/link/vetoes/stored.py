"""The STORED ROWS a code veto reads (lane L3b; DESIGN-KG r1.6 1.5.4): one entity, one MENTION, or a surface that has no row
yet, as plain data (:class:`Thing`), and two of them with what stands between them (:class:`StoredPair`).

The rules (:mod:`km.graph.link.vetoes.rules`) are pure functions of these records, so that a check may ask one of them
about any two rows of the store, about a row and a surface, or about TWO MENTIONS OF ONE ENTITY (did the join that put
them together go against a rule?), without a candidate row, a cell switched on or a job. :func:`load_things`,
:func:`load_pair`, :func:`load_mentions` and :func:`load_mention_pair` read them; READS ONLY, the corpus plane only."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType

from sqlalchemy import Connection, text

from km.claims.hardid import harvest_identifiers
from km.claims.translit import name_forms
from km.common.db import current_plane
from km.graph.contract.distinct import DistinctHit, distinct_params
from km.graph.contract.fragments import (
    DECISION_PAIR_SQL,
    DISTINCT_BLOCKS_MANY_SQL,
    DISTINCT_BLOCKS_SQL,
    MEMBER_KEYS_SQL,
)
from km.graph.contract.rows import MentionKey, NameKey
from km.graph.errors import ContractViolation
from km.graph.link.data import coarse_type_of

__all__ = [
    "Name",
    "RelationBetween",
    "StoredPair",
    "Thing",
    "load_mention_pair",
    "load_mentions",
    "load_pair",
    "load_pairs",
    "load_things",
    "refuse_personal",
    "surface_thing",
]


def refuse_personal() -> None:
    """The link plane's refusal, made before any statement (R-147-80; CONTRACT-K3 2.2)."""
    if current_plane() != "corpus":
        raise ContractViolation("the link plane does not run on a personal store (R-147-80)")


@dataclass(frozen=True)
class Name:
    """One written form of a thing: an alias row's text (or the canonical name) with the language of its row."""

    text: str
    language: str


@dataclass(frozen=True)
class Thing:
    """One whole entity as its rows stand, or a surface or a mention (``entity_id`` None: it says only what it carries
    itself; a bound mention has the ``standing`` and ``live`` of its entity)."""

    entity_id: uuid.UUID | None
    #: the ENTITY-TO-CELL language (the latest admission_ledger row's; 'und' when unassigned); a surface's own
    language: str
    names: tuple[Name, ...]
    #: entities.identifiers: {kind: values}; holds identifiers met in QUOTES too (km.claims.hardid)
    identifiers: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    #: the ten extraction types its mentions carry (km.entity_mentions.coarse_types); where it has no marked mention, the
    #: one its entity_type maps to
    types: frozenset[str] = frozenset()
    standing: str | None = None
    #: False: the row is gone or merged away, so it is no whole entity of today
    live: bool = True

    @property
    def forms(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(n.text for n in self.names if n.text.strip()))


@dataclass(frozen=True)
class RelationBetween:
    """A km.relations row whose two ends are the two things."""

    relation_id: uuid.UUID
    subj_id: uuid.UUID
    predicate: str
    obj_id: uuid.UUID


@dataclass(frozen=True)
class StoredPair:
    """Two things and the rows that stand between them. A surface has no relation and no recorded decision of its own:
    both are simply empty, unless the caller has some to give (a staged relation between two names)."""

    a: Thing
    b: Thing
    relations: tuple[RelationBetween, ...] = ()
    #: the rows of DISTINCT_BLOCKS_SQL for the two sides' member keys
    hits: tuple[DistinctHit, ...] = ()
    #: the rows of DECISION_PAIR_SQL for the hits' decisions
    decided: Mapping[int, tuple[uuid.UUID, uuid.UUID]] = field(default_factory=dict)
    #: of the hits' decisions, those V-YEAR or V-DESIG made: decision_id -> the veto and the two names (their keys) it
    #: was recorded under
    by_name: Mapping[int, tuple[str, Name, Name]] = field(default_factory=dict)

    def swapped(self) -> StoredPair:
        return StoredPair(self.b, self.a, self.relations, self.hits, self.decided, self.by_name)


def surface_thing(
    surface: str,
    language: str,
    *,
    types: Iterable[str] = (),
    standing: str | None = None,
    live: bool = True,
) -> Thing:
    """A surface that has no row, or one mention: its identifiers are what the name itself carries, as resolve harvests
    them. ``standing`` and ``live`` are those of the entity it is bound to, where it is (V-HOLD)."""
    found = harvest_identifiers(surface, "")
    return Thing(
        entity_id=None,
        language=language,
        names=(Name(surface, language),),
        identifiers=MappingProxyType({k: tuple(v) for k, v in found.items()}),
        types=frozenset(types),
        standing=standing,
        live=live,
    )


_THINGS_SQL = text(
    "SELECT e.entity_id, e.canonical_name, e.identifiers, e.entity_type, e.standing,"
    " (e.merged_into IS NULL AND e.status <> 'merged') AS live,"
    " (SELECT l.language FROM km.admission_ledger l WHERE l.entity_id = e.entity_id"
    "   ORDER BY l.ledger_id DESC LIMIT 1) AS ledger_language,"
    " (SELECT m.language FROM km.entity_mentions m WHERE m.entity_id = e.entity_id"
    "   AND m.listed_attach_id IS NULL"
    '   GROUP BY m.language ORDER BY count(*) DESC, m.language COLLATE "C" LIMIT 1) AS mention_language,'
    " ARRAY(SELECT DISTINCT t FROM km.entity_mentions m, unnest(m.coarse_types) t"
    "   WHERE m.entity_id = e.entity_id AND m.listed_attach_id IS NULL) AS coarse_types"
    " FROM km.entities e WHERE e.entity_id = ANY(CAST(:ids AS uuid[]))"
)
_NAMES_SQL = text(
    "SELECT a.entity_id, a.alias, a.language FROM km.entity_aliases a"
    " WHERE a.entity_id = ANY(CAST(:ids AS uuid[]))"
    ' ORDER BY a.entity_id, a.language COLLATE "C", a.alias COLLATE "C"'
)
_RELATIONS_SQL = text(
    "SELECT r.relation_id, r.subj_id, r.predicate, r.obj_id FROM km.relations r"
    " WHERE (r.subj_id = :a AND r.obj_id = :b) OR (r.subj_id = :b AND r.obj_id = :a)"
    " ORDER BY r.relation_id"
)


def _values(raw: object) -> Mapping[str, tuple[str, ...]]:
    """entities.identifiers as {kind: strings}; a value that is no list of strings is left out (free-form metadata)."""
    out: dict[str, tuple[str, ...]] = {}
    for kind, values in (raw if isinstance(raw, Mapping) else {}).items():
        listed = values if isinstance(values, list) else [values]
        kept = tuple(sorted({v for v in listed if isinstance(v, str) and v.strip()}))
        if kept:
            out[str(kind)] = kept
    return MappingProxyType(out)


def load_things(conn: Connection, entity_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Thing]:
    """The rows of these entities, one :class:`Thing` each; an id with no row is left out. Reads only."""
    refuse_personal()
    ids = sorted(set(entity_ids), key=str)
    if not ids:
        return {}
    names: dict[uuid.UUID, list[Name]] = {}
    for r in conn.execute(_NAMES_SQL, {"ids": ids}):
        names.setdefault(r.entity_id, []).append(Name(r.alias, r.language))
    out: dict[uuid.UUID, Thing] = {}
    for r in conn.execute(_THINGS_SQL, {"ids": ids}):
        own = names.get(r.entity_id, [])
        # no ledger row yet (admission has not read it): the mentions' language, else the first alias row's
        language = r.ledger_language or r.mention_language or (own[0].language if own else "und")
        # a Cyrillic name in its romanised form too: the rules that stand down between two scripts read that one
        forms = [*(Name(f, language) for f in name_forms(r.canonical_name)), *own]
        types = frozenset(r.coarse_types) or frozenset(
            filter(None, [coarse_type_of(r.entity_type)])
        )
        out[r.entity_id] = Thing(
            entity_id=r.entity_id,
            language=language,
            names=tuple(dict.fromkeys(forms)),
            identifiers=_values(r.identifiers),
            types=types,
            standing=r.standing,
            live=bool(r.live),
        )
    return out


def _gone(entity_id: uuid.UUID | None) -> Thing:
    return Thing(entity_id=entity_id, language="und", names=(), live=False)


def load_pair(
    conn: Connection,
    entity_a: uuid.UUID,
    entity_b: uuid.UUID,
    member_keys_a: Sequence[NameKey] | None = None,
    member_keys_b: Sequence[NameKey] | None = None,
) -> StoredPair:
    """Two entities and what stands between them, as they stand now on the caller's connection. The member keys are the
    caller's (LinkSide.member_keys), or, not given, read by the contract's one statement (MEMBER_KEYS_SQL). A side
    without any has no row in the distinct ledger to find."""
    refuse_personal()
    keys_a = _member_keys(conn, entity_a) if member_keys_a is None else member_keys_a
    keys_b = _member_keys(conn, entity_b) if member_keys_b is None else member_keys_b
    things = load_things(conn, [entity_a, entity_b])
    relations = tuple(
        RelationBetween(r.relation_id, r.subj_id, r.predicate, r.obj_id)
        for r in conn.execute(_RELATIONS_SQL, {"a": entity_a, "b": entity_b})
    )
    hits, decided = _recorded(conn, keys_a, keys_b)
    by_name = _by_name(conn, hits)
    return StoredPair(
        a=things.get(entity_a) or _gone(entity_a),
        b=things.get(entity_b) or _gone(entity_b),
        relations=relations,
        hits=hits,
        decided=decided,
        by_name=by_name,
    )


_RELATIONS_MANY_SQL = text(
    "SELECT q.i, r.relation_id, r.subj_id, r.predicate, r.obj_id"
    " FROM unnest(CAST(:i AS int[]), CAST(:a AS uuid[]), CAST(:b AS uuid[])) AS q(i, a, b)"
    " JOIN km.relations r ON (r.subj_id = q.a AND r.obj_id = q.b) OR (r.subj_id = q.b AND r.obj_id = q.a)"
    " ORDER BY q.i, r.relation_id"
)

#: One pair :func:`load_pairs` reads: the two ids and their member keys (the caller's, as load_pair takes them).
PairAsk = tuple[uuid.UUID, uuid.UUID, Sequence[NameKey], Sequence[NameKey]]


def load_pairs(conn: Connection, asks: Sequence[PairAsk]) -> list[StoredPair]:
    """:func:`load_pair` for many pairs, in order, by a fixed number of statements (D-IMPL-443, the OPEN census): the
    things of every id once, the relations and the recorded DIFFERENTs of every pair keyed by its index, and the live
    pair of every hit's decision once. Each :class:`StoredPair` equals load_pair's for the same two and keys."""
    refuse_personal()
    if not asks:
        return []
    things = load_things(conn, {e for a, b, _ka, _kb in asks for e in (a, b)})
    relations: dict[int, list[RelationBetween]] = {}
    rel = {"i": list(range(len(asks))), "a": [x[0] for x in asks], "b": [x[1] for x in asks]}
    for r in conn.execute(_RELATIONS_MANY_SQL, rel):
        relations.setdefault(r.i, []).append(
            RelationBetween(r.relation_id, r.subj_id, r.predicate, r.obj_id)
        )
    keys: dict[str, list[object]] = {
        k: [] for k in ("ia", "languages_a", "name_keys_a", "ib", "languages_b", "name_keys_b")
    }
    for i, (_a, _b, keys_a, keys_b) in enumerate(asks):
        if not keys_a or not keys_b:
            continue  # _recorded asks nothing: no row of names can concern it
        for side, own in (("a", keys_a), ("b", keys_b)):
            for language, name_key in own:
                keys[f"i{side}"].append(i)
                keys[f"languages_{side}"].append(language)
                keys[f"name_keys_{side}"].append(name_key)
    hits: dict[int, list[DistinctHit]] = {}
    if keys["ia"]:
        for r in conn.execute(text(DISTINCT_BLOCKS_MANY_SQL), keys).mappings():
            row = dict(r)
            hits.setdefault(row.pop("i"), []).append(DistinctHit(**row))
    ids = sorted({h.decision_id for hs in hits.values() for h in hs if h.decision_id is not None})
    pairs: dict[int, tuple[uuid.UUID, uuid.UUID]] = {}
    if ids:
        for d in conn.execute(text(DECISION_PAIR_SQL), {"decision_ids": ids}):
            pairs[d.decision_id] = (d.entity_a, d.entity_b)
    vetoed = _by_name(conn, [h for hs in hits.values() for h in hs])
    out: list[StoredPair] = []
    for i, (a, b, _ka, _kb) in enumerate(asks):
        own = tuple(hits.get(i, ()))
        decided = {h.decision_id: pairs[h.decision_id] for h in own if h.decision_id in pairs}
        out.append(
            StoredPair(
                a=things.get(a) or _gone(a),
                b=things.get(b) or _gone(b),
                relations=tuple(relations.get(i, ())),
                hits=own,
                decided=MappingProxyType(dict(sorted(decided.items()))),
                by_name=MappingProxyType(
                    {d: vetoed[d] for h in own if (d := h.decision_id) is not None and d in vetoed}
                ),
            )
        )
    return out


def _member_keys(conn: Connection, entity_id: uuid.UUID) -> tuple[NameKey, ...]:
    rows = conn.execute(text(MEMBER_KEYS_SQL), {"entity_id": entity_id})
    return tuple((r.language, r.name_key) for r in rows)


def _recorded(
    conn: Connection, keys_a: Sequence[NameKey], keys_b: Sequence[NameKey]
) -> tuple[tuple[DistinctHit, ...], Mapping[int, tuple[uuid.UUID, uuid.UUID]]]:
    """The recorded DIFFERENTs between two sets of name keys, and the live pair each machine decision stands for."""
    if not keys_a or not keys_b:
        return (), MappingProxyType({})
    rows = conn.execute(text(DISTINCT_BLOCKS_SQL), distinct_params(keys_a, keys_b)).mappings()
    hits = tuple(DistinctHit(**r) for r in rows)
    decided: dict[int, tuple[uuid.UUID, uuid.UUID]] = {}
    ids = sorted({h.decision_id for h in hits if h.decision_id is not None})
    if ids:
        for d in conn.execute(text(DECISION_PAIR_SQL), {"decision_ids": ids}):
            decided[d.decision_id] = (d.entity_a, d.entity_b)
    return hits, MappingProxyType(decided)


_BY_NAME_SQL = text(
    "SELECT decision_id, veto, name_key_a, language_a, name_key_b, language_b FROM km.link_decisions"
    " WHERE decision_id = ANY(CAST(:ids AS bigint[])) AND veto IN ('v_year', 'v_desig') ORDER BY decision_id"
)


def _by_name(conn: Connection, hits: Iterable[DistinctHit]) -> Mapping[int, tuple[str, Name, Name]]:
    """Of the decisions behind the hits a code veto wrote, those of V-YEAR and V-DESIG, each with its two names."""
    ids = sorted({h.decision_id for h in hits if h.source == "veto" and h.decision_id is not None})
    if not ids:
        return MappingProxyType({})
    return MappingProxyType(
        {
            r.decision_id: (
                r.veto,
                Name(r.name_key_a, r.language_a),
                Name(r.name_key_b, r.language_b),
            )
            for r in conn.execute(_BY_NAME_SQL, {"ids": ids})
        }
    )


# ------------------------------------------------------------------------------------------------------------ mentions

_MENTIONS_SQL = text(
    "SELECT m.chunk_id, m.surface, m.language, m.name_key, m.coarse_types, m.entity_id, e.standing,"
    " (m.entity_id IS NULL OR (e.merged_into IS NULL AND e.status <> 'merged')) AS live"
    " FROM unnest(CAST(:chunks AS uuid[]), CAST(:surfaces AS text[])) AS u(chunk_id, surface)"
    " JOIN km.entity_mentions m USING (chunk_id, surface) LEFT JOIN km.entities e ON e.entity_id = m.entity_id"
)
#: A relation says something about two NAMES of one entity only where its own quote has both of them, the shorter one
#: also outside the longer ("Norvik" beside "Norvik hull", not inside it).
_BETWEEN_MENTIONS_SQL = text(
    "SELECT DISTINCT r.relation_id, r.subj_id, r.predicate, r.obj_id FROM km.relations r"
    " JOIN km.entity_mentions a ON a.chunk_id = :chunk_a AND a.surface = :surface_a"
    " JOIN km.entity_mentions b ON b.chunk_id = :chunk_b AND b.surface = :surface_b"
    " WHERE ((r.subj_id = a.entity_id AND r.obj_id = b.entity_id)"
    "     OR (r.subj_id = b.entity_id AND r.obj_id = a.entity_id))"
    " AND (a.entity_id <> b.entity_id OR (a.surface <> b.surface"
    "      AND strpos(r.quote, :longer) > 0 AND strpos(replace(r.quote, :longer, '|'), :shorter) > 0))"
    " ORDER BY r.relation_id"
)


def load_mentions(conn: Connection, keys: Iterable[MentionKey]) -> dict[MentionKey, Thing]:
    """Each of these mentions as a :class:`Thing` of its own: ONE name, the passage's language, the types extraction gave
    THIS mention, and the standing of the entity it is bound to. Nothing of that entity's other names: that is what
    makes two mentions of one entity comparable. A key with no row is left out."""
    return {k: thing for k, (thing, _key) in _mention_rows(conn, keys).items()}


def _mention_rows(
    conn: Connection, keys: Iterable[MentionKey]
) -> dict[MentionKey, tuple[Thing, NameKey]]:
    refuse_personal()
    asked = sorted(set(keys), key=lambda k: (str(k[0]), k[1]))
    if not asked:
        return {}
    params = {"chunks": [c for c, _s in asked], "surfaces": [s for _c, s in asked]}
    return {
        (r.chunk_id, r.surface): (
            surface_thing(
                r.surface, r.language, types=r.coarse_types, standing=r.standing, live=bool(r.live)
            ),
            (r.language, r.name_key),
        )
        for r in conn.execute(_MENTIONS_SQL, params)
    }


def load_mention_pair(conn: Connection, a: MentionKey, b: MentionKey) -> StoredPair:
    """Two mentions, of one entity or of two, and what stands between them: the recorded DIFFERENTs of their two name
    keys, and the relations between their entities (inside ONE entity: those whose quote has both names; resolve and
    relate write no relation of a thing to itself, so such a row can only come from a merge). A key with no row is a
    row gone (V-HOLD)."""
    rows = _mention_rows(conn, [a, b])
    gone = (_gone(None), None)
    (thing_a, key_a), (thing_b, key_b) = rows.get(a, gone), rows.get(b, gone)
    shorter, longer = sorted((a[1], b[1]), key=lambda x: (len(x), x))
    between = {
        "chunk_a": a[0],
        "surface_a": a[1],
        "chunk_b": b[0],
        "surface_b": b[1],
        "shorter": shorter,
        "longer": longer,
    }
    relations = tuple(
        RelationBetween(r.relation_id, r.subj_id, r.predicate, r.obj_id)
        for r in conn.execute(_BETWEEN_MENTIONS_SQL, between)
    )
    hits, decided = _recorded(conn, [key_a] if key_a else [], [key_b] if key_b else [])
    return StoredPair(thing_a, thing_b, relations, hits, decided, _by_name(conn, hits))
