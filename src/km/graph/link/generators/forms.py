"""THE NAME-FORM GENERATORS (lane L3b; DESIGN-KG r1.6 1.5.3): G-LOOSE, G-STEM, G-TRGM, G-TRANSLIT, G-PERSON, G-ACRO's
initials, G-SUBSET and G-VERSION over the document's entities against the existing graph. Each yields proposals; budget, order,
cell and evidence are the caller's (km.graph.link.generators)."""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterator, Sequence
from typing import Final

from sqlalchemy import Connection, text

from km.common.lang import Script
from km.graph.link.generators import names, search
from km.graph.link.generators.search import Hit, Probe
from km.graph.link.generators.sides import Proposal, Side, Sides

__all__ = [
    "HAN_TRGM_FLOOR",
    "HUB_DOCUMENTS",
    "TRANSLIT_FLOOR",
    "TRGM_FLOOR",
    "name_forms",
    "persons",
]

#: [BUDGET] G-TRGM's floor: under today's reject band (0.65), because a candidate is decided, not accepted.
TRGM_FLOOR: Final = 0.5
#: Two Han names need more: one shared character of three is already 0.2 .. 0.4 (E9 B4 W4.1's pre-registered fence).
HAN_TRGM_FLOOR: Final = 0.6
#: [BUDGET] G-TRANSLIT's candidate threshold (1.5.3: "lower than today's accept band", 0.83; T-0c's quoted point).
TRANSLIT_FLOOR: Final = 0.5
#: THE HUB GUARD: an entity named in more documents than this is not expanded by G-TRGM or G-VEC.
HUB_DOCUMENTS: Final = 40
#: An acronym of two letters fits too many names: two letters are believed only where a passage defines them.
MIN_ACRONYM: Final = 3


def _of(generator: str, hit: Hit, score: float) -> Proposal:
    return Proposal(
        generator=generator,
        query=hit.probe.entity_id,
        other=hit.entity_id,
        score=score,
        keys=frozenset({(hit.probe.language, hit.probe.key), (hit.language, hit.name_key)}),
    )


def _alias_probes(side: Side) -> Iterator[Probe]:
    for f in side.forms:
        yield Probe(side.entity_id, f.alias, f.language, f.alias, f.name_key)


def _part_probes(side: Side) -> Iterator[Probe]:
    """What a longer name may share with a shorter one: the name without its type word, its designator, its parent."""
    for f in side.forms:
        parts = {rest for rest, _cls in names.loose_view(f.alias, f.language).dropped}
        parts |= names.designators(f.alias)
        ref = names.version_reference(f.alias, f.language)
        if ref is not None:
            parts.add(" ".join(ref.parent))
        for part in sorted(parts - {f.name_key}):
            yield Probe(side.entity_id, part, f.language, f.alias, f.name_key)


def _version_pair(a: str, la: str, b: str, lb: str) -> bool:
    """One name is the other plus a version reference. Siblings (two references of one parent) are no pair."""
    ra, rb = names.version_reference(a, la), names.version_reference(b, lb)
    if (ra is None) == (rb is None):
        return False
    ref, parent = (ra, b) if ra is not None else (rb, a)
    return ref is not None and "".join(ref.parent) == "".join(names.tokens(parent))


def _read_hit(hit: Hit, *, hub: bool) -> Iterator[Proposal]:
    """What the name functions say of one look-alike row."""
    form, la, alias, lb = hit.probe.form, hit.probe.language, hit.alias, hit.language
    loose = names.loose_match(names.loose_view(form, la), names.loose_view(alias, lb))
    if loose is not None:
        yield _of("g_loose", hit, loose)
    if names.subset_match(form, alias):
        yield _of("g_subset", hit, 1.0)
    if la != lb:
        return
    if _version_pair(form, la, alias, lb):
        yield _of("g_version", hit, 1.0)
    if hit.probe.text != form:
        return  # a part's similarity says nothing about the two names
    if hit.same_stems:
        yield _of("g_stem", hit, 1.0)
    both_han = names.name_script(form) is Script.HAN and names.name_script(alias) is Script.HAN
    if not hub and hit.score >= (HAN_TRGM_FLOOR if both_han else TRGM_FLOOR):
        yield _of("g_trgm", hit, hit.score)


def _acronym_pairs(
    conn: Connection, sides: Sequence[Side], *, minimum: int = MIN_ACRONYM
) -> Iterator[Proposal]:
    """The initials of a long name equal a short one's letters: the document's short forms against every long name, and its
    long names against every short form."""
    short: dict[str, list[Probe]] = {}
    long: dict[str, list[Probe]] = {}
    partners: set[str] = set()
    for p in (p for s in sides for p in _alias_probes(s)):
        letters = names.acronym_letters(p.form)
        partners |= set(search.partner_languages(p.language))
        if letters is not None and len(letters) >= minimum:
            short.setdefault(letters, []).append(p)
        for a in names.acronyms_of(p.form, p.language):
            if len(a) >= minimum:
                long.setdefault(a, []).append(p)

    def pairs(p: Probe, e: uuid.UUID, alias: str, language: str, key: str) -> Iterator[Proposal]:
        if e != p.entity_id and language in search.partner_languages(p.language):
            yield _of("g_acro", Hit(p, e, alias, language, key, 0.8), 0.8)

    for e, alias, language, key in search.acronym_rows(conn, short, partners) if short else ():
        for a in names.acronyms_of(alias, language):
            for p in short.get(a, ()):
                yield from pairs(p, e, alias, language, key)
    for key, rows in search.by_name_key(conn, long, partners).items():
        for e, alias, language in rows:
            if names.acronym_letters(alias) == key:
                for p in long[key]:
                    yield from pairs(p, e, alias, language, key)


def name_forms(
    conn: Connection, sides: Sequence[Side], dropped: Counter[str], *, terms: bool
) -> Iterator[Proposal]:
    """Every name-form generator but G-PERSON."""
    hubs = {s.entity_id for s in sides if s.n_documents > HUB_DOCUMENTS}
    if hubs:
        dropped["g_trgm.hub"] += len(hubs)
    whole = [p for s in sides for p in _alias_probes(s)]
    parts = [p for s in sides for p in _part_probes(s)]
    for hit in search.look_alikes(conn, [*whole, *parts], dropped, terms=terms):
        yield from _read_hit(hit, hub=hit.probe.entity_id in hubs)
    for hit in search.by_farsi_key(conn, whole, dropped, terms=terms):
        yield _of("g_translit", hit, 1.0)
    spelled = [
        r for p in whole for r in search.romanised_probes(p.entity_id, p.form, p.language, p.key)
    ]
    for hit in search.romanised(conn, spelled, dropped, terms=terms):
        if hit.score >= TRANSLIT_FLOOR and names.name_script(hit.alias) is not names.name_script(
            hit.probe.form
        ):
            yield _of("g_translit", hit, hit.score)
    yield from _acronym_pairs(conn, sides)


# ------------------------------------------------------------------------------------------------------------ G-PERSON

_PERSON_ROWS_SQL = text(
    "SELECT DISTINCT a.entity_id FROM unnest(CAST(:words AS text[])) AS w(word)"
    " JOIN km.entity_aliases a ON a.alias ILIKE '%' || w.word || '%'"
    " JOIN km.entities e ON e.entity_id = a.entity_id"
    " WHERE a.name_key IS NOT NULL AND e.merged_into IS NULL AND e.status <> 'merged'"
    " AND a.language = ANY(CAST(:languages AS text[]))"
    " AND (EXISTS (SELECT 1 FROM km.entity_mentions m WHERE m.entity_id = a.entity_id"
    "       AND 'person' = ANY(m.coarse_types)) OR lower(e.entity_type) = ANY(CAST(:types AS text[])))"
)
_IN_DOCUMENT_SQL = text(
    "SELECT DISTINCT m.entity_id FROM km.entity_mentions m WHERE m.doc_id = :doc AND m.entity_id = ANY(CAST(:ids AS uuid[]))"
)
#: The things a person is tied to: the other end of a relation, or an entity named in a passage that names him.
_TIES_SQL = text(
    "SELECT r.subj_id AS person, r.obj_id AS tie, r.chunk_id FROM km.relations r WHERE r.subj_id = ANY(CAST(:ids AS uuid[]))"
    " UNION SELECT r.obj_id, r.subj_id, r.chunk_id FROM km.relations r WHERE r.obj_id = ANY(CAST(:ids AS uuid[]))"
    " UNION SELECT m.entity_id, o.entity_id, m.chunk_id FROM km.entity_mentions m"
    "   JOIN km.entity_mentions o ON o.chunk_id = m.chunk_id AND o.entity_id <> m.entity_id"
    "   WHERE m.entity_id = ANY(CAST(:ids AS uuid[]))"
)
_PERSON_TYPES: Final = ("person", "author", "researcher", "scientist")


def _words(side: Side) -> set[str]:
    return {w for f in side.forms for w in names.person_name(f.alias, f.language).words}


def _person_pair(a: Side, b: Side) -> Proposal | None:
    for f in a.forms:
        for g in b.forms:
            if f.language == g.language and names.person_match(
                names.person_name(f.alias, f.language), names.person_name(g.alias, g.language)
            ):
                return Proposal(
                    "g_person", a.entity_id, b.entity_id, 0.5, frozenset({f.key, g.key})
                )
    return None


def persons(
    conn: Connection,
    doc_id: uuid.UUID,
    queries: Sequence[Side],
    sides: Sides,
    dropped: Counter[str],
) -> Iterator[Proposal]:
    """G-PERSON: a shorter form of a personal name beside a longer one, for rows typed person. Inside one document it is
    proposed; across documents only where the two share a tie (a relation end, a co-mentioned entity): a surname alone is
    no reason."""
    people = [s for s in queries if "person" in s.thing.types]
    if not people:
        return
    words = {
        w for s in people for w in _words(s) if len(w) >= 3 or names.name_script(w) is Script.HAN
    }
    # the folded word and the ones as written: an alias keeps its diacritics
    words |= {
        t
        for s in people
        for f in s.forms
        for t in f.name_key.split()
        if len(t) >= 3 and t.isalnum()
    }
    languages = sorted({f.language for s in people for f in s.forms})
    found = conn.execute(
        _PERSON_ROWS_SQL,
        {"words": sorted(words), "languages": languages, "types": list(_PERSON_TYPES)},
    ).scalars()
    others = sorted({*found}, key=str)
    sides.need(others)
    holders: dict[str, set[uuid.UUID]] = {}
    for e in others:
        b = sides.get(e)
        if b is not None and "person" in b.thing.types:
            for w in _words(b):
                holders.setdefault(w, set()).add(e)
    pairs: dict[tuple[uuid.UUID, uuid.UUID], Proposal] = {}
    for a in people:
        alike = set().union(*(holders.get(w, set()) for w in _words(a))) - {a.entity_id}
        for e in sorted(alike, key=str):
            b = sides.get(e)
            p = _person_pair(a, b) if b is not None else None
            if p is not None:
                pairs[(a.entity_id, e)] = p
    if not pairs:
        return
    ids = sorted({e for pair in pairs for e in pair}, key=str)
    here = set(conn.execute(_IN_DOCUMENT_SQL, {"doc": doc_id, "ids": ids}).scalars())
    apart = {e for (a, b) in pairs if not (a in here and b in here) for e in (a, b)}
    ties: dict[uuid.UUID, dict[uuid.UUID, set[uuid.UUID]]] = {}
    if apart:
        for person, tie, chunk in conn.execute(_TIES_SQL, {"ids": sorted(apart, key=str)}):
            ties.setdefault(person, {}).setdefault(tie, set()).add(chunk)
    for (a, b), p in pairs.items():
        if a in here and b in here:
            yield p
            continue
        shared = (ties.get(a, {}).keys() & ties.get(b, {}).keys()) - {a, b}
        if not shared:
            dropped["g_person.no_tie"] += 1
            continue
        where = {min(ties[e][t], key=str) for t in shared for e in (a, b)}
        score = min(0.9, 0.5 + 0.1 * len(shared))
        yield p.united(
            Proposal("g_person", a, b, score, chunk_ids=frozenset(sorted(where, key=str)[:20]))
        )
