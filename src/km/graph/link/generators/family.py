"""G-FAMILY (lane L3b; DESIGN-KG r1.6 1.5.3, classes I-3 and I-6): two documents the STORE KNOWS to be one document in two
languages, or one document and its other version, align their entities by type, shared numbers and shared hard identifiers.

WHAT THE STORE HOLDS OF A FAMILY is little: documents.supersedes, documents.version_kept_of, and the file's name. DRAW-B1's
families were read off file names by a person; code reads only what cannot be misread: two names equal but for ONE
language mark ('report_en.pdf', 'report_ru.docx'; km.graph.link.data.FILE_LANGUAGE_MARKS), the marks different, and each
marked file's own language the marked one. A family it does not see is a pair other generators must find.

A document that is not live (held, quarantined, rejected, replaced) is no member. Reads only."""

from __future__ import annotations

import re
import unicodedata
import uuid
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Final

from sqlalchemy import Connection, text

from km.claims.hardid import harvest_binding_identifiers
from km.graph.link.generators.names import designators, family_stem
from km.graph.link.generators.sides import Proposal, Side, Sides

__all__ = ["LIVE_DOCUMENT", "family_of", "propose"]

#: The document states whose content is in the graph. A HELD newer version stands at 'intake' with no job (R-147-74;
#: PLAN-W11DEL r0 I-11) and contributes nothing.
LIVE_DOCUMENT: Final = ("active", "degraded")
#: A number that more entities of one document share says nothing about which is which.
_COMMON: Final = 3
#: The shared numbers that stand in for a shared identifier.
_ENOUGH: Final = 2

_DOCUMENTS_SQL = text(
    "SELECT d.doc_id, d.filename, d.language, d.supersedes, d.version_kept_of FROM km.documents d"
    " WHERE d.status::text = ANY(CAST(:live AS text[]))"
)
_MEMBERS_SQL = text(
    "SELECT DISTINCT m.entity_id FROM km.entity_mentions m WHERE m.doc_id = :doc AND m.entity_id IS NOT NULL"
)
#: OI-1247: the numbers that stand in for a shared identifier are read from NON-ADVISORY facts only: an advisory fact
#: (INV.05) is evidence of nothing in the link stage, and two shared numbers propose a pair as G-FAMILY's own finding.
_FACTS_SQL = text(
    "SELECT c.entity_id, c.claim_id, c.chunk_id, c.value_raw FROM km.claims c"
    " WHERE c.doc_id = :doc AND c.superseded_by IS NULL AND NOT c.advisory"
    " AND c.entity_id = ANY(CAST(:ids AS uuid[]))"
)


def family_of(conn: Connection, doc_id: uuid.UUID) -> tuple[uuid.UUID, ...]:
    """The other live documents of this one's family, sorted."""
    rows = {r.doc_id: r for r in conn.execute(_DOCUMENTS_SQL, {"live": list(LIVE_DOCUMENT)})}
    me = rows.get(doc_id)
    if me is None:
        return ()
    stem, mark = family_stem(me.filename)
    out: set[uuid.UUID] = set()
    for d, r in rows.items():
        if d == doc_id:
            continue
        if doc_id in (r.supersedes, r.version_kept_of) or d in (me.supersedes, me.version_kept_of):
            out.add(d)
            continue
        other, theirs = family_stem(r.filename)
        if (
            stem == other
            and mark is not None
            and theirs is not None
            and mark != theirs
            and me.language == mark
            and r.language == theirs
        ):
            out.add(d)
    return tuple(sorted(out, key=str))


_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


def _numbers(value: str) -> set[str]:
    """The numbers of a value that two languages write alike: digits folded, separators dropped, two digits at least."""
    s = "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in value)
    found = (re.sub(r"[.,]", "", n).lstrip("0") for n in _NUMBER.findall(s))
    return {n for n in found if len(n) >= 2}


@dataclass
class _Member:
    side: Side
    #: what its NAMES carry: hard identifiers and designators
    marks: frozenset[str]
    #: number -> the facts that state it
    numbers: dict[str, set[tuple[str, uuid.UUID]]] = field(default_factory=dict)


def _members(
    conn: Connection, doc_id: uuid.UUID, entity_ids: Sequence[uuid.UUID], sides: Sides
) -> list[_Member]:
    sides.need(entity_ids)
    out: dict[uuid.UUID, _Member] = {}
    for e in entity_ids:
        s = sides.get(e)
        if s is None or s.key is None or not s.thing.types:
            continue
        marks = {t for f in s.forms for t in designators(f.alias)}
        marks |= {
            v for f in s.forms for vs in harvest_binding_identifiers(f.alias).values() for v in vs
        }
        out[e] = _Member(s, frozenset(marks))
    if out:
        rows = conn.execute(_FACTS_SQL, {"doc": doc_id, "ids": sorted(out, key=str)})
        for e, claim, chunk, value in rows:
            for n in _numbers(value):
                out[e].numbers.setdefault(n, set()).add((claim, chunk))
    common = {
        n for n, c in Counter(n for m in out.values() for n in m.numbers).items() if c > _COMMON
    }
    for m in out.values():
        m.numbers = {n: f for n, f in m.numbers.items() if n not in common}
    return [m for e, m in sorted(out.items(), key=lambda kv: str(kv[0])) if m.marks or m.numbers]


def propose(
    conn: Connection, doc_id: uuid.UUID, queries: Sequence[Side], sides: Sides
) -> Iterator[Proposal]:
    """The pairs of this document's entities with those of its family: one type in common AND either a shared identifier
    or designator in the names, or two shared numbers in the facts."""
    family = family_of(conn, doc_id)
    if not family:
        return
    ours = _members(conn, doc_id, [s.entity_id for s in queries], sides)
    for d in family:
        theirs = _members(conn, d, list(conn.execute(_MEMBERS_SQL, {"doc": d}).scalars()), sides)
        for a in ours:
            for b in theirs:
                if (
                    a.side.entity_id == b.side.entity_id
                    or not a.side.thing.types & b.side.thing.types
                ):
                    continue
                named = a.marks & b.marks
                numbers = a.numbers.keys() & b.numbers.keys()
                if not named and len(numbers) < _ENOUGH:
                    continue
                facts = {f for n in numbers for m in (a, b) for f in m.numbers[n]}
                assert a.side.key is not None and b.side.key is not None
                yield Proposal(
                    "g_family",
                    a.side.entity_id,
                    b.side.entity_id,
                    float(2 * len(named) + len(numbers)),
                    keys=frozenset({a.side.key, b.side.key}),
                    claim_ids=frozenset(c for c, _chunk in facts),
                    chunk_ids=frozenset(chunk for _c, chunk in facts),
                )
