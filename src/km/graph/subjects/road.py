"""THE ROAD OF A SURFACE IN ONE DOCUMENT (DESIGN-KG r1.6 1.2 HOW A HOLDER IS MINTED; 1.3; 1.5.1). Shared by resolve and relate
while [graph].enabled is on: which surfaces of a document are one row, and which are holders.

ONE ROW A NAME, IN ONE DOCUMENT. The plan keys of resolve and relate (the cleaned surface casefolded, a language) that share a
(language, name key) are ONE row of the document: the first key in sorted order LEADS (it is planned, minted or joined) and
the others bind to the same row. A surface with no key (vocab.EMPTY_NAME_KEY, vocab.SURFACE_TOO_LONG) leads alone; its row
can never be joined by key.

THE TYPE SPLIT (OI-1301, D-3189; INV.04 split over merge): one row a name UNLESS the document types the name both ways of
an incompatible pair (:data:`SIDES`: a person is never a text, a text is never a person). Then every use of the name (one
surface in one chunk) is typed by ITS OWN chunk's records and the name is planned as up to three rows, never one row a
chunk: the person uses, the text uses, and the UNSURE uses (typed both ways in one chunk, untyped, or of a type on no
side), which bridge nothing. A plan key of a split name carries its part as a third element (:func:`TypeSplit.key`); a
name the document does not type both ways keeps today's two-element key, so its plan is unchanged.

THE HOLDER RULE (1.2): a name whose staged entity records in the document are ALL marked 'generic' (and there is one at
least) is minted as a HOLDER at once: no blocking, no vector, no alias row, no identifier (H-1 .. H-3); a holder's key is
(document, language, name key), so a document's second write of it joins it (km.graph.subjects.identity DOC_KEY). A name
marked named on any record, or with no marked record (a v2 payload), takes the entity road.

PURE: no I/O."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Final

from km.claims.entity_lint import clean_mint_surface
from km.graph.contract.name_key import name_key
from km.graph.contract.rows import fits_index

__all__ = [
    "SIDES",
    "UNSURE",
    "DocMarks",
    "Grouping",
    "PlanKey",
    "TypeSplit",
    "doc_marks",
    "group_keys",
    "side_of",
    "sides_conflict",
    "type_split",
]

#: (cleaned surface casefold, language), and for a use of a split name its part as a third element
PlanKey = tuple[str, ...]

#: THE INCOMPATIBLE SIDES of the type split, in the extraction's closed coarse types (km.graph.link.data's ten). Two
#: sides only, and why: a person is never a text, and a text never a person, so a name one document types as both names
#: two things there (a work named after or about a person, a report that bears a person's name). The text side is
#: V-DOC's DOCUMENT_TYPES (km.graph.link.vetoes.rules, "a thing that is itself a text"). No other pair is a side: the
#: other types share names with each other by kind of case (an organization and its product or system, a project and
#: its system, a place and the body named after it, a standard and the document that states it) and the extractor
#: confuses them for one referent too, so their difference is the link stage's to weigh, never a code split. An unknown
#: or empty type is on no side and never causes a split (the swept-listing type refusal reads it the same way).
SIDES: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {"person": frozenset({"person"}), "text": frozenset({"document", "standard"})}
)
#: the part of a split name's use that is on no one side: typed both ways in one chunk, untyped, or of no side's type
UNSURE: Final = "unsure"


def side_of(types: Iterable[str]) -> str | None:
    """The one side ``types`` is on, or None: on no side, or on both (one surface typed both ways in one chunk)."""
    got = set(types)
    on = [name for name, members in SIDES.items() if got & members]
    return on[0] if len(on) == 1 else None


def sides_conflict(a: Iterable[str], b: Iterable[str]) -> bool:
    """Two type sets on two different sides. Unknown, empty or both-sided sets never conflict."""
    sa, sb = side_of(a), side_of(b)
    return sa is not None and sb is not None and sa != sb


@dataclass
class DocMarks:
    """The marks every staged entity record of the document gives a name key."""

    kinds: dict[str, list[frozenset[str]]] = field(default_factory=dict)
    coarse: dict[str, set[str]] = field(default_factory=dict)

    def holder(self, key: str) -> bool:
        marks = self.kinds.get(key) or []
        return bool(marks) and all(m == frozenset({"generic"}) for m in marks)

    def coarse_types(self, key: str) -> tuple[str, ...]:
        return tuple(sorted(self.coarse.get(key, set())))


def doc_marks(staged: Iterable[tuple[Any, Mapping[str, Any]]]) -> DocMarks:
    out = DocMarks()
    for _chunk, payload in staged:
        for e in payload.get("entities") or []:
            k = name_key(clean_mint_surface(e.get("surface") or ""))
            if not k:
                continue
            kind = e.get("kind")
            out.kinds.setdefault(k, []).append(
                frozenset({kind}) if isinstance(kind, str) and kind else frozenset()
            )
            ct = e.get("coarse_type")
            if isinstance(ct, str) and ct:
                out.coarse.setdefault(k, set()).add(ct)
    return out


@dataclass
class Grouping:
    """plan key -> its name key (None: a named outcome) and its LEAD plan key."""

    key: dict[PlanKey, str | None] = field(default_factory=dict)
    lead: dict[PlanKey, PlanKey] = field(default_factory=dict)

    def leads(self) -> list[PlanKey]:
        return sorted({v for v in self.lead.values()})

    def members(self, lead: PlanKey) -> list[PlanKey]:
        return sorted(k for k, v in self.lead.items() if v == lead)


def group_keys(surfaces: Mapping[PlanKey, str]) -> Grouping:
    """``surfaces``: plan key -> its cleaned surface. Groups the keys of one (language, name key), and of one part where
    the name is split (:class:`TypeSplit`)."""
    g = Grouping()
    first: dict[tuple[str, str, str], PlanKey] = {}
    for pk in sorted(surfaces):
        s = surfaces[pk]
        k = name_key(s) if s else ""
        if not k or not fits_index(s, k):
            g.key[pk] = None
            g.lead[pk] = pk
            continue
        g.key[pk] = k
        g.lead[pk] = first.setdefault((pk[1], k, part_of_key(pk)), pk)
    return g


def part_of_key(pk: PlanKey) -> str:
    """The part a plan key carries ('' for a name that is not split)."""
    return pk[2] if len(pk) > 2 else ""


#: one use of a surface: (chunk id, cleaned surface), matched EXACTLY as km.graph.subjects.mentions marks a mention row,
#: so the types a use is split by are the coarse types its stored mention row carries
Use = tuple[Any, str]


@dataclass
class TypeSplit:
    """The type split of one document (module text): the name keys it types both ways, and each use's own marks."""

    split: frozenset[str] = frozenset()
    types: dict[Use, frozenset[str]] = field(default_factory=dict)
    kinds: dict[Use, list[frozenset[str]]] = field(default_factory=dict)
    records: dict[Use, list[Mapping[str, Any]]] = field(default_factory=dict)
    order: dict[Any, int] = field(default_factory=dict)
    #: plan key of a split name -> its uses as (chunk id, cleaned surface) (filled by :meth:`key`)
    members: dict[PlanKey, list[tuple[Any, str]]] = field(default_factory=dict)

    def part(self, chunk_id: Any, surface: str) -> str:
        """The part of the use of cleaned ``surface`` in ``chunk_id``: '' where its name is not split."""
        k = name_key(surface) if surface else ""
        if not k or k not in self.split:
            return ""
        return side_of(self.types.get((chunk_id, surface), ())) or UNSURE

    def key(self, chunk_id: Any, surface: str, language: str) -> PlanKey:
        """The plan key of one use: today's (surface casefold, language), with its part where the name is split."""
        pk: PlanKey = (surface.casefold(), language)
        part = self.part(chunk_id, surface)
        if not part:
            return pk
        pk = (*pk, part)
        uses = self.members.setdefault(pk, [])
        if (chunk_id, surface) not in uses:
            uses.append((chunk_id, surface))
        return pk

    def uses(self, pks: Iterable[PlanKey]) -> list[tuple[Any, str]]:
        """The uses (chunk id, cleaned surface) of split keys, in chunk order."""
        got = {u for pk in pks for u in self.members.get(pk, ())}
        return sorted(got, key=lambda u: (self.order.get(u[0], 1 << 30), str(u[0]), u[1]))

    def coarse_types(self, pks: Iterable[PlanKey]) -> tuple[str, ...]:
        """The coarse types of split keys' own uses (never the document's union)."""
        return tuple(sorted({t for c, s in self.uses(pks) for t in self.types.get((c, s), ())}))

    def holder(self, pks: Iterable[PlanKey]) -> bool:
        """THE HOLDER RULE over split keys' own uses: every record marked 'generic', and one at least."""
        marks = [m for c, s in self.uses(pks) for m in self.kinds.get((c, s), ())]
        return bool(marks) and all(m == frozenset({"generic"}) for m in marks)

    def first_record(self, pks: Iterable[PlanKey]) -> Mapping[str, Any] | None:
        """The first staged entity record of split keys' own uses, in chunk order: the type and class of their row."""
        for c, s in self.uses(pks):
            for r in self.records.get((c, s), ()):
                return r
        return None


def type_split(staged: Iterable[tuple[Any, Mapping[str, Any]]]) -> TypeSplit:
    """The type split of one document from EVERY staged row the caller has of it ((chunk id, payload), in chunk order):
    each use's marks from its own chunk's records, and the names typed on two sides anywhere in the document."""
    out = TypeSplit()
    sides: dict[str, set[str]] = {}
    for i, (chunk_id, payload) in enumerate(staged):
        out.order.setdefault(chunk_id, i)
        for e in payload.get("entities") or []:
            s = clean_mint_surface(e.get("surface") or "")
            k = name_key(s) if s else ""
            if not k:
                continue
            use = (chunk_id, s)
            kind = e.get("kind")
            out.kinds.setdefault(use, []).append(
                frozenset({kind}) if isinstance(kind, str) and kind else frozenset()
            )
            out.records.setdefault(use, []).append(e)
            ct = e.get("coarse_type")
            if isinstance(ct, str) and ct:
                out.types[use] = out.types.get(use, frozenset()) | {ct}
                side = side_of((ct,))
                if side is not None:
                    sides.setdefault(k, set()).add(side)
    out.split = frozenset(k for k, on in sides.items() if len(on) > 1)
    return out
