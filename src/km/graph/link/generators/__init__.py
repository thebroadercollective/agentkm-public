"""Lane L3b's CANDIDATE GENERATORS (DESIGN-KG r1.6 1.5.3): which pairs the link stage looks at. Code only: no model call, no
embed call, and no write: :func:`propose_candidates` is km.graph.contract.link.CandidateRun, called by the `link` handler (lane
L3a) in prepare(), which writes the rows in the stage's one commit.

  class  generators                                                module
  I-1    G-LOOSE                                                   forms, names
  I-2    G-STEM, G-TRGM                                            forms, search
  I-3    G-TRANSLIT; G-GLOSS; G-VEC; G-FAMILY                      search; passages; vectors; family
  I-4    G-PERSON                                                  forms
  I-5    G-ACRO (initials; the definition); G-SUBSET; G-VERSION    forms; passages
  I-6    G-GLOSS, G-VEC, G-FAMILY (G-XLATE is not built: R-147-78 (3))
  I-7    G-RENAME                                                  passages
  I-1    G-KEY is the key join of resolve (J-K) and writes no candidate; a key that two live rows of one language hold is
         lane L2's G-NAMESAKE, so such a pair is left to it and counted ('same_key').
  hand-over rows (G-NAMESAKE, G-HARDID): read again as they stand today (handover).

BOUNDS: at most :data:`BUDGET` candidates an entity a generator, ranked by the generator's own score; the hub guard of G-TRGM
and G-VEC; every drop counted in CandidateBatch.dropped. ORDER: rows come in the order of their two sides' name keys, so that
one store gives one batch on any copy (1.11 order rule (iii)).

THE CORPUS PLANE ONLY (R-147-80): on a personal store the call refuses before any statement. A document that is not live (a
held newer version, R-147-74) proposes nothing. No lever is read but [graph].terms: the cell modes are V-CELL's, so that a
pair in an off cell is still counted where it is decided about.

THE THRESHOLDS are constants of the package, not levers: TRGM_FLOOR, HAN_TRGM_FLOOR, TRANSLIT_FLOOR, HUB_DOCUMENTS (forms),
COSINE_FLOOR, PROBE_DEPTH (vectors), PROBE_ROWS (search), EVIDENCE_MENTIONS (sides)."""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Final

from sqlalchemy import Connection, text

from km.graph.contract.cells import merge_cell_of
from km.graph.contract.levers import GraphLevers
from km.graph.contract.link import CandidateBatch
from km.graph.contract.replay import ReplaySource
from km.graph.contract.rows import CandidateRow, Evidence
from km.graph.contract.vocab import GENERATORS, NO_KEYED_ALIAS
from km.graph.link.generators import family, forms, passages, stated, vectors
from km.graph.link.generators.handover import HandedOver, handed_over
from km.graph.link.generators.sides import Proposal, Side, Sides, evidence_of
from km.graph.link.generators.vectors import BUDGET, GvecCall
from km.graph.link.vetoes.stored import refuse_personal

__all__ = ["BUDGET", "GvecCall", "propose_candidates", "propose_recorded"]

_PAIR_RANK: Final = {g: i for i, g in enumerate(GENERATORS)}
_DOCUMENT_SQL = text("SELECT CAST(d.status AS text) FROM km.documents d WHERE d.doc_id = :doc")


def propose_candidates(
    conn: Connection,
    doc_id: uuid.UUID,
    entity_ids: Sequence[uuid.UUID],
    levers: GraphLevers,
    *,
    replay: ReplaySource | None = None,
) -> CandidateBatch:
    """The candidate rows of one document's entities against the graph as it stands, and what was left out."""
    return _propose(conn, doc_id, entity_ids, levers, replay)[0]


def propose_recorded(
    conn: Connection, doc_id: uuid.UUID, entity_ids: Sequence[uuid.UUID], levers: GraphLevers
) -> tuple[CandidateBatch, tuple[GvecCall, ...]]:
    """The same, with every G-VEC list as it was used: what a rebuild run with --record logs (1.11; lane L9b), taken
    from the ONE query that gave the batch. The batch has no place for it and the generators write nothing."""
    return _propose(conn, doc_id, entity_ids, levers, None)


def _propose(
    conn: Connection,
    doc_id: uuid.UUID,
    entity_ids: Sequence[uuid.UUID],
    levers: GraphLevers,
    replay: ReplaySource | None,
) -> tuple[CandidateBatch, tuple[GvecCall, ...]]:
    refuse_personal()
    if conn.execute(_DOCUMENT_SQL, {"doc": doc_id}).scalar() not in family.LIVE_DOCUMENT:
        return CandidateBatch((), {"documents.held": 1}), ()
    dropped: Counter[str] = Counter()
    calls: list[GvecCall] = []
    terms = levers.terms == "entity"
    sides = Sides(conn)
    sides.need(entity_ids)
    queries = _queries(sides, entity_ids, dropped, terms=terms)

    found: list[Proposal] = []
    if queries:
        found += forms.name_forms(conn, queries, dropped, terms=terms)
        found += forms.persons(conn, doc_id, queries, sides, dropped)
        found += family.propose(conn, doc_id, queries, sides)
        found += vectors.cross_script(
            conn, doc_id, queries, sides, dropped, calls, terms=terms, replay=replay
        )
        mine = {s.entity_id for s in queries}
        for p in passages.load(conn, doc_id):
            # a passage of this document names its entities; the query side is one of them
            found += (
                x if x.query in mine else _turned(x)
                for x in passages.propose(p)
                if {x.query, x.other} & mine
            )
        if levers.link_stated != "off":
            found += (
                x if x.query in mine else _turned(x)
                for x in stated.propose(conn, doc_id)
                if {x.query, x.other} & mine
            )
    sides.need({e for p in found for e in (p.query, p.other)})
    kept = _within_budget(_joinable(found, sides, dropped, terms=terms), sides, dropped)
    evidence = evidence_of(conn, sides, kept)
    rows: list[tuple[CandidateRow, Side, Side]] = []
    for p in kept:
        ev = evidence.get((p.query, p.other, p.generator))
        if ev is None:
            dropped["no_evidence"] += 1
            continue
        rows += _row(sides, p.generator, p.query, p.other, ev, p.score, dropped)
    rows += _handed_over(conn, sides, entity_ids, dropped, terms=terms)
    return CandidateBatch(_ordered(rows), dropped), tuple(calls)


def _turned(p: Proposal) -> Proposal:
    return Proposal(
        p.generator,
        p.other,
        p.query,
        p.score,
        p.keys,
        p.chunk_ids,
        p.claim_ids,
        p.mention_keys,
        p.spans,
    )


def _queries(
    sides: Sides, entity_ids: Iterable[uuid.UUID], dropped: Counter[str], *, terms: bool
) -> list[Side]:
    """The document's rows that may be a side, in the fixed order. Its holders come in the same payload (the chain's):
    they are no side, and no pair of them is looked for (H-5)."""
    out: list[Side] = []
    for e in set(entity_ids):
        s = sides.get(e)
        if s is None or not s.joinable(terms=terms):
            dropped["not_joinable"] += 1
        elif s.key is None:
            dropped[NO_KEYED_ALIAS] += 1
        else:
            out.append(s)
    return sorted(out, key=lambda s: s.order)


def _joinable(
    found: Iterable[Proposal], sides: Sides, dropped: Counter[str], *, terms: bool
) -> list[Proposal]:
    """One proposal a generator and ordered pair, of two rows that may be joined and are not lane L2's namesakes."""
    united: dict[tuple[str, uuid.UUID, uuid.UUID], Proposal] = {}
    for p in found:
        k = (p.generator, p.query, p.other)
        united[k] = united[k].united(p) if k in united else p
    out: list[Proposal] = []
    keyless: set[uuid.UUID] = set()
    for p in united.values():
        a, b = sides.get(p.query), sides.get(p.other)
        if a is None or b is None or not (a.joinable(terms=terms) and b.joinable(terms=terms)):
            dropped["not_joinable_pair"] += 1
        elif a.key is None or b.key is None:
            keyless |= {s.entity_id for s in (a, b) if s.key is None}
        elif {f.key for f in a.forms} & {f.key for f in b.forms}:
            dropped["same_key"] += 1
        else:
            out.append(p)
    dropped[NO_KEYED_ALIAS] += len(keyless)
    return out


def _within_budget(
    found: Iterable[Proposal], sides: Sides, dropped: Counter[str]
) -> list[Proposal]:
    """The best :data:`BUDGET` of each (generator, entity of the document); then one proposal a generator and pair, when
    both its sides are of the document."""
    ranked: dict[tuple[str, uuid.UUID], list[tuple[float, tuple[str, ...], Proposal]]] = {}
    for p in found:
        other = sides.get(p.other)
        assert other is not None  # _joinable kept it
        ranked.setdefault((p.generator, p.query), []).append((-p.score, other.order, p))
    pairs: dict[tuple[str, frozenset[uuid.UUID]], Proposal] = {}
    for (generator, _query), hits in ranked.items():
        hits.sort(key=lambda h: (h[0], h[1]))
        if len(hits) > BUDGET:
            dropped[f"{generator}.over_budget"] += len(hits) - BUDGET
        for _score, _order, p in hits[:BUDGET]:
            k = (generator, frozenset((p.query, p.other)))
            pairs[k] = pairs[k].united(p) if k in pairs else p
    return list(pairs.values())


def _row(
    sides: Sides,
    generator: str,
    a: uuid.UUID,
    b: uuid.UUID,
    evidence: Evidence,
    score: float | None,
    dropped: Counter[str],
) -> list[tuple[CandidateRow, Side, Side]]:
    """The row, or none: a pair with no merge cell is not written, it is counted under its two languages (V-CELL; the
    counts R1-r3 reports)."""
    sa, sb = sides.get(a), sides.get(b)
    assert sa is not None and sb is not None and sa.key is not None and sb.key is not None
    cell = merge_cell_of(sa.language, sb.language)
    if cell is None:
        x, y = sorted((sa.language, sb.language))
        label = (
            f"no_cell.{x}_{y}"
            if x.isascii() and x.isalpha() and y.isascii() and y.isalpha()
            else "no_cell.other"
        )
        dropped[label.lower()] += 1
        return []
    row = CandidateRow(
        generator=generator,
        entity_a=a,
        entity_b=b,
        name_key_a=sa.key[1],
        name_key_b=sb.key[1],
        language_a=sa.language,
        language_b=sb.language,
        cell=cell,
        evidence=evidence,
        score=score,
    )
    return [(row, sa, sb)]


def _handed_over(
    conn: Connection,
    sides: Sides,
    entity_ids: Sequence[uuid.UUID],
    dropped: Counter[str],
    *,
    terms: bool,
) -> list[tuple[CandidateRow, Side, Side]]:
    """Lane L2's hand-over pairs as they stand today, beside the generators' own. A pair whose two rows have become one is
    decided; hand-overs that a merge made one pair give one row over all their evidence; the same pair and evidence written
    again changes nothing (INSERT_CANDIDATE_SQL)."""
    handed = handed_over(conn, entity_ids)
    sides.need({e for h in handed for e in (h.a, h.b)})
    pairs: dict[tuple[str, frozenset[uuid.UUID]], HandedOver] = {}
    for h in handed:
        a, b = sides.get(h.a), sides.get(h.b)
        if h.a == h.b:
            dropped[f"{h.generator}.one_row_now"] += 1
        elif a is None or b is None or not (a.joinable(terms=terms) and b.joinable(terms=terms)):
            dropped["not_joinable_pair"] += 1
        elif a.key is None or b.key is None:
            dropped[NO_KEYED_ALIAS] += 1
        else:
            k = (h.generator, frozenset((h.a, h.b)))
            pairs[k] = h.united(pairs[k]) if k in pairs else h
    return [
        row
        for h in pairs.values()
        for row in _row(sides, h.generator, h.a, h.b, h.evidence, h.score, dropped)
    ]


def _ordered(rows: Iterable[tuple[CandidateRow, Side, Side]]) -> tuple[CandidateRow, ...]:
    def place(item: tuple[CandidateRow, Side, Side]) -> tuple[object, ...]:
        row, a, b = item
        first, second = sorted((a.order, b.order))
        return (first, second, _PAIR_RANK[row.generator])

    return tuple(row for row, _a, _b in sorted(rows, key=place))
