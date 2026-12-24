"""A DIFFERENT GIVEN WITHOUT THE FACTS ([graph.link].first_without_claims; R-147-341, INV.04). The first pass of a listed cell
shows a pair without its two sides' facts. Two things under unlike names that only their facts show to be one are then a sure
"different" (26 of 30 built pairs; with the facts 26 of 30 are joined), and a DIFFERENT stands for good: under the two names, for
every holder of them (V-DIFF, DESIGN-KG 1.5.4). Three things are done about it.

1. A PAIR WHOSE SHOWN FACTS AGREE KEEPS THEM (:func:`agree`): code sees that there is something to read.
2. THE ANSWER SAYS SO: its log row carries :data:`MARK`, with what the two sides had then.
3. IT GIVES WAY (:func:`look_again`): where a document proposes a pair that such an answer closes, the pair is asked again, with
   its facts, if the facts now agree or the two share an identifier (its own pair or another holder of the names), or, its own
   pair, if a side has gained a fact or an identifier since. The commit reads the same. A DIFFERENT given with the facts stands
   beside it then, and gives way to nothing. The reads of the OPEN pairs leave such a pair closed (as they leave one that the
   short question set aside): each fact a thing gains would open all its pairs again.

WHAT STAYS: another holder of the two names, whose facts do not agree in what code reads, is closed by such an answer unread. A
full look for each would cost about 19 in 100 of what leaving the facts out saves (km, 23 December: 3,883 pairs of names closed
8,914 later pairs, 2,560 more 3,691 of their own commit). Where code sees at once that others wait for the answer, the first is
asked with its facts (:meth:`km.graph.link.plan._Run._by_name`)."""

from __future__ import annotations

import hashlib
import re
import unicodedata
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import Connection, text

from km.graph.contract.levers import GraphLevers
from km.graph.contract.link import LinkPair, VetoHit

if TYPE_CHECKING:
    from km.claims.adjudication.packs import Pack

__all__ = ["MARK", "agree", "look_again", "mark"]

#: The key in ``replicates`` of a DIFFERENT whose first pass did not show facts that the two sides have.
MARK: Final = "without_facts"
#: What of the facts must agree; part of the link sha (km.graph.link.asking).
AGREE_RULE: Final = "a value, a sentence, a number of three digits or more"
_DIGITS: Final = 3
_NUMBER = re.compile(r"\d(?:[\d.,\u00a0 ]*\d)?")


def _norm(value: Any) -> str:
    return re.sub(
        r"[\W_]+", " ", unicodedata.normalize("NFKC", str(value or "")).casefold()
    ).strip()


def _numbers(facts: Iterable[Mapping[str, Any]]) -> set[str]:
    """Each number with its separators taken out, and each run of digits in it: '1,284.6' and '1284.6', 'HX-20931-B'."""
    out: set[str] = set()
    for f in facts:
        for said in (f.get("quote"), f.get("value_raw")):
            for m in _NUMBER.findall(unicodedata.normalize("NFKC", str(said or ""))):
                for run in (re.sub(r"\D", "", m), *re.findall(r"\d+", m)):
                    if len(run.lstrip("0")) >= _DIGITS:
                        out.add(run.lstrip("0"))
    return out


def agree(a: Iterable[Mapping[str, Any]], b: Iterable[Mapping[str, Any]]) -> bool:
    """Do the facts of two sides agree in :data:`AGREE_RULE`? Not "are they one": only "is there something to read"."""
    a, b = list(a), list(b)
    for key in ("value_raw", "quote"):
        if {_norm(f.get(key)) for f in a} & {_norm(f.get(key)) for f in b} - {""}:
            return True
    return bool(_numbers(a) & _numbers(b))


def _identifiers(of: Mapping[str, Any] | None) -> set[str]:
    return {
        hashlib.sha256(f"{kind}|{_norm(v)}".encode()).hexdigest()[:16]
        for kind, values in (of or {}).items()
        for v in (values if isinstance(values, list | tuple) else [values])
        if _norm(v)
    }


def mark(pack: Pack) -> dict[str, Any]:
    """What the two sides had when the answer was given: the count of their facts, and digests of their identifiers."""
    return {
        s.facts.entity_id: {
            "facts": s.facts.claim_count,
            "identifiers": sorted(_identifiers(s.facts.identifiers)),
        }
        for s in (pack.left, pack.right)
    }


#: Of the recorded DIFFERENTs that a V-DIFF rests on, those of an answer that was given without the facts.
_MARKED_SQL = text(
    "SELECT x.distinct_id, d.decision_id, d.entity_a, d.entity_b, d.replicates -> 'without_facts' AS had"
    " FROM km.entity_distinct x JOIN km.link_decisions d ON d.decision_id = x.decision_id"
    " WHERE x.distinct_id = ANY(CAST(:ids AS bigint[])) AND x.source = 'decision'"
    " AND (d.replicates -> 'without_facts') IS NOT NULL"
)
#: The facts a pack may show and the identifiers, as km.graph.link.sides and km.graph.link.packs read them.
_HAS_SQL = text(
    "SELECT e.entity_id, e.identifiers, (SELECT count(*) FROM km.claims c WHERE c.entity_id = e.entity_id"
    " AND c.superseded_by IS NULL AND NOT c.advisory) AS facts"
    " FROM km.entities e WHERE e.entity_id = ANY(CAST(:ids AS uuid[]))"
)


def look_again(
    conn: Connection, pair: LinkPair, levers: GraphLevers, hit: VetoHit | None
) -> tuple[VetoHit | None, bool]:
    """``hit`` as it stands (:func:`km.graph.link.vetoes.run_vetoes`), or, where it is a V-DIFF that rests on nothing but
    answers given without the facts and they give way, what the vetoes say without it; and whether they gave way. One
    statement more for a V-DIFF, none for any other pair. Reads only."""
    if hit is None or hit.veto != "v_diff" or not hit.ids:
        return hit, False
    ids = [int(i) for i in hit.ids if i.isdigit()]
    rows = conn.execute(_MARKED_SQL, {"ids": ids}).all()
    if len({r.distinct_id for r in rows}) != len(set(hit.ids)):
        return hit, False  # a DIFFERENT given with the facts, or by code, stands too
    from km.claims.adjudication.packs import CLAIM_SAMPLES_PER_SIDE
    from km.graph.link.packs import _FACTS_SQL
    from km.graph.link.vetoes import _first, _load

    stored = _load(conn, pair)
    sides = (pair.a.entity_id, pair.b.entity_id)
    has = {r.entity_id: r for r in conn.execute(_HAS_SQL, {"ids": list(sides)})}
    if len(has) != 2:
        return hit, False
    a, b = (
        conn.execute(_FACTS_SQL, {"ids": [e], "n": CLAIM_SAMPLES_PER_SIDE}).mappings().all()
        for e in sides
    )
    shared = _identifiers(has[sides[0]].identifiers) & _identifiers(has[sides[1]].identifiers)
    if not (shared or agree([dict(r) for r in a], [dict(r) for r in b])):
        for r in rows:
            now = stored.decided.get(r.decision_id)
            if now is None or set(now) != set(sides) or not _gained(r, now, has):
                return hit, False
    gone = {r.distinct_id for r in rows}
    stored = replace(stored, hits=tuple(h for h in stored.hits if h.distinct_id not in gone))
    return _first(stored, levers), True


def _gained(row: Any, now: tuple[uuid.UUID, uuid.UUID], has: Mapping[uuid.UUID, Any]) -> bool:
    """Has a side more facts, or an identifier it had not? A side the mark does not know (the log of another copy of the
    store) says nothing."""
    for then, e in zip((row.entity_a, row.entity_b), now, strict=True):
        had = row.had.get(str(then))
        if had is not None and (
            has[e].facts > had["facts"]
            or _identifiers(has[e].identifiers) - set(had["identifiers"])
        ):
            return True
    return False
