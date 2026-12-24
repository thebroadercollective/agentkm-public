"""WHAT THE MODEL SEES OF A PAIR (DESIGN-KG r1.6 1.5.5): per side, passages for a spread of the thing's name forms and
documents (the mention map), beside the registry facts and the fact sample of the plane's own packs; and the CODE EVIDENCE
(a passage that names both, shared relation ends). Built over the parts of a whole, so that a thing the plan has joined and
the store has not yet is shown as one.

:class:`LinkPack` is a :class:`km.claims.adjudication.packs.Pack`: scoring, the swapped re-ask, the guards and the floors of the
machine plane run on it unchanged. No id of a row, of a passage or of a document is in the payload, so one store gives one
payload on any copy of it; the similarity score is not there either (OI-110).

A row admission has read (standing 'entity' or 'term') is shown to the guards as confirmed: admission is what confirms a row in
the new graph, where the old plane had only the 'provisional' mark and refused a model merge of two such rows."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import Connection, text

from km.claims.adjudication.features import SideFacts
from km.claims.adjudication.packs import (
    CLAIM_SAMPLES_PER_SIDE,
    MERGE_SYSTEM_PROMPT,
    ClaimSample,
    Pack,
    PackSide,
    _side_payload,
)
from km.claims.entity_lint import is_fragment_name
from km.graph.contract.cells import merge_cell_of
from km.graph.contract.fragments import standing_predicate
from km.graph.contract.rows import Evidence
from km.graph.link.sides import Whole
from km.graph.link.witnesses import Witnesses

__all__ = [
    "LINK_PROMPT",
    "PACK_VERSION",
    "PASSAGES_PER_SIDE",
    "LinkPack",
    "LinkSidePack",
    "build_pack",
    "for_link",
    "member_json",
    "side_pack",
]

#: Part of the scoring sha: a change of what is shown, or of how it is drawn, is another plane. "link-pack-2" (OI-1247):
#: the fact sample leaves out advisory facts (:data:`_FACTS_SQL`). "link-pack-4" (OI-1395): a Cyrillic name, a side's own and
#: that of a shared relation end, is shown as written where it was romanised. The version under the link rules: 3 -> 5.
PACK_VERSION: Final = "link-pack-4"
WITNESS_VERSION: Final = "link-pack-5"
PASSAGES_PER_SIDE: Final = 5
#: Characters of a passage shown on each side of the name.
REACH: Final = 260
_SHARED_ENDS: Final = 6

_BILINGUAL: Final = "a bilingual (Russian/English) technical knowledge base"
_ADDENDUM: Final = (
    "\nTHE NAMES AND THE PASSAGES MAY BE IN ANY LANGUAGE AND SCRIPT, the two sides in two different ones: a name and its "
    "transliteration or its established translation are variants of one name. 'passages' are places in the documents that "
    "write one of the record's names; 'code_evidence' is COMPUTED: passages that name both records, and the things both "
    "are related to. A shared passage or a shared relation is not by itself proof that they are one thing. Two people, "
    "organisations or products with the same name are DIFFERENT unless the passages show that they are one."
)


def for_link(prompt: str) -> str:
    """A prompt of the machine plane as the link stage sends it: not bilingual, and told of what the link pack adds."""
    return prompt.replace(_BILINGUAL, "a multilingual technical knowledge base") + _ADDENDUM


LINK_PROMPT: Final = for_link(MERGE_SYSTEM_PROMPT)


@dataclass(frozen=True)
class LinkSidePack(PackSide):
    passages: tuple[Mapping[str, str], ...] = ()
    own: Mapping[str, str] | None = None


@dataclass(frozen=True)
class LinkPack(Pack):
    def as_model_json(self, *, payload_variant: str | None = None) -> dict[str, Any]:
        out = super().as_model_json(payload_variant=payload_variant)
        for name, side in (("left", self.left), ("right", self.right)):
            assert isinstance(side, LinkSidePack)
            out[name]["passages"] = [dict(p) for p in side.passages]
            if side.own is not None:
                out[name]["own_passage"] = dict(side.own)
        out["code_evidence"] = self.extra["code_evidence"]
        return out


_ROW_SQL = text(
    "SELECT entity_id, canonical_name, entity_class::text AS entity_class, entity_type, description, identifiers, status"
    " FROM km.entities WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
)
_NAMES_SQL = text(
    "SELECT alias FROM km.entity_aliases WHERE entity_id = ANY(CAST(:ids AS uuid[])) GROUP BY alias"
    ' ORDER BY sum(seen_count) DESC, alias COLLATE "C" LIMIT 6'
)
#: The plane's own fact sample (packs.CLAIM_SAMPLE_SQL) over all parts of a whole, with an order that has no tie.
#: OI-1247 (REVIEW-W17-SAFE-r0 check 1; DESIGN-W17-SAFE-r1 P-11): NO ADVISORY FACT. A fact the store marks advisory
#: (measured or checked short of its bar, INV.05) is shown to no model as merge evidence: the pack carries no flag the
#: prompt reads, so a shown fact would weigh as a checked one (INV.04: split over merge). The sample is the best
#: non-advisory facts in the same order; a side whose facts are all advisory shows none (its passages and names stay).
_FACTS_SQL = text(
    "SELECT c.quote, c.attribute_surface, c.value_raw, d.filename, d.sha256 AS doc_sha256"
    " FROM km.claims c JOIN km.documents d USING (doc_id)"
    " WHERE c.entity_id = ANY(CAST(:ids AS uuid[])) AND c.superseded_by IS NULL AND NOT c.advisory"
    " ORDER BY c.authority_tier, c.extraction_conf DESC, c.claim_id LIMIT :n"
)
#: One mention a (name form, document), the evidence's own first, then each name form's first before any one's second.
_PASSAGES_SQL = text(
    "WITH named AS ("
    "SELECT DISTINCT ON (m.name_key, m.doc_id) m.chunk_id, m.doc_id, m.surface, m.language, m.name_key,"
    " m.char_start, m.char_end, (m.chunk_id = ANY(CAST(:shown AS uuid[]))) AS asked"
    " FROM km.entity_mentions m WHERE m.entity_id = ANY(CAST(:ids AS uuid[]))"
    ' ORDER BY m.name_key, m.doc_id, (m.chunk_id = ANY(CAST(:shown AS uuid[]))) DESC, m.chunk_id, m.surface COLLATE "C"),'
    " ranked AS (SELECT n.*, d.filename, row_number() OVER ("
    "PARTITION BY n.name_key ORDER BY n.asked DESC, d.sha256, n.chunk_id) AS nth"
    " FROM named n JOIN km.documents d USING (doc_id))"
    " SELECT r.surface, r.language, r.filename, r.char_start, r.char_end, c.text FROM ranked r JOIN km.chunks c USING (chunk_id)"
    ' ORDER BY r.nth, r.asked DESC, r.name_key COLLATE "C", r.chunk_id LIMIT :n'
)
_BOTH_SQL = text(
    "SELECT c.text, a.surface AS left_name, b.surface AS right_name, a.char_start, a.char_end FROM km.entity_mentions a"
    " JOIN km.entity_mentions b ON b.chunk_id = a.chunk_id AND b.entity_id = ANY(CAST(:b AS uuid[]))"
    " JOIN km.chunks c ON c.chunk_id = a.chunk_id WHERE a.entity_id = ANY(CAST(:a AS uuid[]))"
    ' ORDER BY a.chunk_id, a.surface COLLATE "C", b.surface COLLATE "C" LIMIT 2'
)
_ENDS = (
    "SELECT CASE WHEN r.subj_id = ANY(CAST(:{0} AS uuid[])) THEN r.obj_id ELSE r.subj_id END FROM km.relations r"
    " WHERE r.subj_id = ANY(CAST(:{0} AS uuid[])) OR r.obj_id = ANY(CAST(:{0} AS uuid[]))"
)
_SHARED_ENDS_SQL = text(
    f"SELECT DISTINCT e.canonical_name FROM km.entities e WHERE e.entity_id IN ({_ENDS.format('a')})"
    f" AND e.entity_id IN ({_ENDS.format('b')})"
    " AND NOT e.entity_id = ANY(CAST(:a AS uuid[]) || CAST(:b AS uuid[]))"
    # the far end of a TRAVERSAL: never a holder or a retired row (DESIGN-KG 1.2; km.graph.subjects.census)
    f" AND {standing_predicate('e')} ORDER BY 1 LIMIT :n"
)


#: [graph.link].evidence = "located" (R-147-343; OI-1366): the mentions the sweep attached to a row by its name alone are
#: no evidence of it, as km.graph.link.witnesses holds them; and the start of a passage's document is shown with it.
_NOT_LISTED = " AND {}.listed_attach_id IS NULL"
_OPENING_CHARS: Final = 160
_LOCATED_PASSAGES_SQL = text(
    str(_PASSAGES_SQL.text)
    .replace(
        "WHERE m.entity_id = ANY(CAST(:ids AS uuid[]))",
        "WHERE m.entity_id = ANY(CAST(:ids AS uuid[]))" + _NOT_LISTED.format("m"),
    )
    .replace(
        "c.text FROM ranked r",
        "c.text, (SELECT left(regexp_replace(left(o.text, 1000), '\\s+', ' ', 'g'), "
        f"{_OPENING_CHARS}) FROM km.chunks o WHERE o.doc_id = r.doc_id ORDER BY o.seq LIMIT 1) AS opening FROM ranked r",
    )
)
_LOCATED_BOTH_SQL = text(
    str(_BOTH_SQL.text)
    .replace("(CAST(:b AS uuid[]))", "(CAST(:b AS uuid[]))" + _NOT_LISTED.format("b"))
    .replace("(CAST(:a AS uuid[]))", "(CAST(:a AS uuid[]))" + _NOT_LISTED.format("a"))
)


def _where(body: str, surface: str, start: int | None, end: int | None) -> tuple[int, int] | None:
    """Where the name stands in its passage: the mention's own place if the name is there, else where it is first written."""
    if start is not None and end is not None and body[start:end].casefold() == surface.casefold():
        return start, end
    at = body.find(surface)
    if at < 0:
        folded = body.casefold()
        # a fold that changes the length (ß, İ) would shift every place after it
        at = folded.find(surface.casefold()) if len(folded) == len(body) else -1
    return None if at < 0 else (at, at + len(surface))


def _located(rows: Sequence[Any], n: int) -> tuple[dict[str, str], ...]:
    """The passages with the window cut where the name stands, those that write it first; none is dropped for it."""
    found = [(r, _where(r.text or "", r.surface, r.char_start, r.char_end)) for r in rows]
    return tuple(
        {
            "name": r.surface,
            "language": r.language,
            "document": r.opening or "",
            "text": _window(r.text or "", *(at or (r.char_start, r.char_end))),
        }
        for r, at in sorted(found, key=lambda x: x[1] is None)[:n]
    )


def _window(body: str, start: int | None, end: int | None) -> str:
    lo, hi = (0, 0) if start is None or end is None else (start, end)
    return " ".join(body[max(lo - REACH, 0) : hi + REACH].split())


def _shared(r: Any, located: bool) -> str:
    """A passage that names both, cut where the left name stands."""
    body = r.text or ""
    at = _where(body, r.left_name, r.char_start, r.char_end) if located else None
    return _window(body, *(at or (r.char_start, r.char_end)))


def _passages(
    conn: Connection, ids: Sequence[uuid.UUID], shown: Sequence[uuid.UUID], located: bool
) -> tuple[Mapping[str, str], ...]:
    n = PASSAGES_PER_SIDE
    if located:
        # more than are shown: one that does not write the name gives way to one that does
        asked = {"ids": ids, "shown": list(shown), "n": 3 * n}
        return _located(conn.execute(_LOCATED_PASSAGES_SQL, asked).all(), n)
    return tuple(
        {
            "name": r.surface,
            "language": r.language,
            "doc": r.filename or "",
            "text": _window(r.text or "", r.char_start, r.char_end),
        }
        for r in conn.execute(_PASSAGES_SQL, {"ids": ids, "shown": list(shown), "n": n})
    )


def _side(
    conn: Connection,
    w: Whole,
    shown: Sequence[uuid.UUID],
    own: Mapping[str, str] | None = None,
    *,
    located: bool = False,
) -> LinkSidePack:
    ids = sorted(w.ids, key=str)
    rows = {r.entity_id: r for r in conn.execute(_ROW_SQL, {"ids": ids})}
    head = rows[w.head.entity_id]
    identifiers: dict[str, list[str]] = {}
    for part in w.parts:
        for kind, values in (rows[part.entity_id].identifiers or {}).items():
            have = identifiers.setdefault(str(kind), [])
            listed = values if isinstance(values, list) else [values]
            have += [v for v in map(str, listed) if v not in have]
    admitted = w.head.standing in ("entity", "term")
    claims: list[ClaimSample] = [
        dict(c)
        for c in conn.execute(_FACTS_SQL, {"ids": ids, "n": CLAIM_SAMPLES_PER_SIDE}).mappings()
    ]
    return LinkSidePack(
        facts=SideFacts(
            entity_id=str(w.head.entity_id),
            canonical_name=head.canonical_name or "",
            entity_class=head.entity_class or "",
            entity_type=head.entity_type or "",
            status="active" if admitted else (head.status or ""),
            # OI-1247 (R-4): the facts the pack may show, so claims_total, M3 and the residue tier agree with it
            claim_count=w.checked_claims,
            aliases=tuple(conn.execute(_NAMES_SQL, {"ids": ids}).scalars()),
            identifiers={k: sorted(v) for k, v in sorted(identifiers.items())},
        ),
        description=head.description or "",
        claims=tuple(claims),
        own=own,
        passages=_passages(conn, ids, shown, located),
    )


def side_pack(
    conn: Connection, w: Whole, shown: Sequence[uuid.UUID], *, located: bool = False
) -> LinkSidePack:
    """One whole as a pair's side shows it (LINKPERF B5: a member of a group confirmation). Reads only."""
    return _side(conn, w, shown, located=located)


def member_json(item_id: str, side: LinkSidePack) -> dict[str, Any]:
    """One record of a group question: a side's payload as a pair shows it, under the group's own label."""
    out: dict[str, Any] = {"id": item_id, **_side_payload(side)}
    # the code's own fragment flag (a pair carries it in its feature block; a group, on the record)
    # shown only when TRUE: the group text says "a record marked fragment_name", and a present false reads as the mark
    if is_fragment_name(side.facts.compared_name):
        out["fragment_name"] = True
    out["passages"] = [dict(p) for p in side.passages]
    if side.own is not None:
        out["own_passage"] = dict(side.own)
    return out


def build_pack(
    conn: Connection,
    item_id: str,
    left: Whole,
    right: Whole,
    evidence: Evidence,
    generators: Sequence[str],
    witnesses: Witnesses | None = None,
    *,
    located: bool = False,
) -> LinkPack:
    """One pair as the model sees it. ``item_id``: the caller's label, unique in a call, never a row's id. Reads only.
    ``located``: [graph.link].evidence = "located" (:data:`_LOCATED_PASSAGES_SQL`)."""
    shown = evidence.all_chunk_ids()
    a, b = sorted(left.ids, key=str), sorted(right.ids, key=str)
    both = conn.execute(_LOCATED_BOTH_SQL if located else _BOTH_SQL, {"a": a, "b": b}).all()
    ends = conn.execute(_SHARED_ENDS_SQL, {"a": a, "b": b, "n": _SHARED_ENDS}).scalars().all()
    return LinkPack(
        item_id=item_id,
        left=_side(
            conn,
            left,
            shown,
            witnesses.left.shown if witnesses and witnesses.left else None,
            located=located,
        ),
        right=_side(
            conn,
            right,
            shown,
            witnesses.right.shown if witnesses and witnesses.right else None,
            located=located,
        ),
        extra={
            # for the code that asks, the model is not shown it: every cell the rows of the two sides fall in (a whole may
            # hold rows of two languages); "" is no cell
            "cells": sorted(
                {
                    merge_cell_of(x.language, y.language) or ""
                    for x in left.parts
                    for y in right.parts
                }
            ),
            **({"link_rules": witnesses.rules} if witnesses else {}),
            "code_evidence": {
                **(
                    {"statement": witnesses.statement.shown}
                    if witnesses and witnesses.statement
                    else {}
                ),
                "found_by": sorted(generators),
                "passages_naming_both": [
                    {
                        "left_name": r.left_name,
                        "right_name": r.right_name,
                        "text": _shared(r, located),
                    }
                    for r in both
                ],
                "related_to_both": list(ends),
            },
        },
    )
