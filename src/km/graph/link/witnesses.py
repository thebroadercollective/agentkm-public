"""Link-pack-3 witnesses. One selection drives both the payload and the extra cache input.

The ordinary passage sample may miss the sole independent occurrence. Look over the
whole's mentions, not the sample; never rely on absence of a bound mention of the other
side. Only durable addresses and digests (no text, no entity ids) enter the evidence.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import Connection, text

from km.claims.translit import name_forms
from km.graph.contract.levers import GraphLevers
from km.graph.contract.name_key import name_key
from km.graph.contract.rows import Evidence
from km.graph.link.generators import stated
from km.graph.link.sides import Whole


@dataclass(frozen=True)
class Witness:
    chunk: uuid.UUID
    start: int
    end: int
    shown: Mapping[str, str]

    def key(self) -> list[Any]:
        return [str(self.chunk), self.start, self.end, _digest(self.shown)]


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


@dataclass(frozen=True)
class Witnesses:
    rules: Mapping[str, str]
    left: Witness | None
    right: Witness | None
    statement: Witness | None
    sides: tuple[str, str]

    def evidence(self, base: Evidence) -> Evidence:
        chunks = {w.chunk for w in (self.left, self.right, self.statement) if w}
        sides = sorted(
            [key, w.key() if w else []]
            for key, w in zip(self.sides, (self.left, self.right), strict=True)
        )
        return replace(
            base,
            chunk_ids=tuple(sorted(chunks.union(base.chunk_ids), key=str)),
            extra={
                **base.extra,
                "link_witnesses": {
                    "sides": sides,
                    "statement": self.statement.key() if self.statement else [],
                },
            },
        )


_FORMS = text(
    "SELECT e.entity_id, e.canonical_name, e.identifiers, a.alias FROM km.entities e"
    " LEFT JOIN km.entity_aliases a ON a.entity_id = e.entity_id"
    " WHERE e.entity_id = ANY(CAST(:ids AS uuid[]))"
)
#: REVIEW prescreen m2 (attach D-3129): a swept listing (listed_attach_id set) is listed-only, as attach's other identity
#: readers hold: it picks no passage and stands for no entity in one (its surface is still read, as an unbound mark), so
#: it never satisfies floor M3's own passage nor a statement witness.
_PASSAGES = text(
    "SELECT c.chunk_id, c.language, c.text, d.filename,"
    ' array_agg(CASE WHEN m.listed_attach_id IS NULL THEN m.entity_id END ORDER BY m.surface COLLATE "C") AS ids,'
    ' array_agg(m.surface ORDER BY m.surface COLLATE "C") AS surfaces'
    " FROM (SELECT DISTINCT chunk_id FROM km.entity_mentions WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
    " AND listed_attach_id IS NULL) k"
    " JOIN km.chunks c USING (chunk_id) JOIN km.documents d ON d.doc_id = c.doc_id"
    " JOIN km.entity_mentions m ON m.chunk_id = c.chunk_id"
    " GROUP BY c.chunk_id, d.filename ORDER BY c.chunk_id"
)


def _forms(conn: Connection, side: Whole) -> tuple[set[str], str]:
    return _side_forms(side, conn.execute(_FORMS, {"ids": list(side.ids)}))


def _side_forms(side: Whole, rows: Iterable[Any]) -> tuple[set[str], str]:
    names = {name_key(k) for _, k in side.side().member_keys}
    identifiers = set()
    for r in rows:
        names.update(name_key(n) for n in (*name_forms(r.canonical_name or ""), r.alias) if n)
        identifiers.add(_digest(r.identifiers))
    names.discard("")
    return names, _digest([sorted(names), sorted(identifiers), side.checked_claims])


def _reads_passages(rules: Mapping[str, str], a: Whole, b: Whole) -> bool:
    return any("m3" in rules and not w.checked_claims for w in (a, b)) or "stated" in rules


def select_witnesses(conn: Connection, a: Whole, b: Whole, levers: GraphLevers) -> Witnesses | None:
    rules = levers.link_rules()
    if not rules:
        return None
    left = _forms(conn, a)
    right = _forms(conn, b)
    rows: Iterable[Any] = ()
    if _reads_passages(rules, a, b):
        rows = conn.execute(_PASSAGES, {"ids": list(a.ids | b.ids)})
    return _choose(rules, a, b, left, right, rows)


def select_witnesses_many(
    conn: Connection, pairs: Sequence[tuple[Whole, Whole]], levers: GraphLevers
) -> list[Witnesses | None]:
    """:func:`select_witnesses` for each pair, in order, by at most two statements (D-IMPL-443, the OPEN census): the
    forms of every id once, and every passage any pair reads once. A passage row is the same whichever ids found it
    (it aggregates every mention of its chunk), so each pair sees the rows its own read gives, in chunk order."""
    rules = levers.link_rules()
    if not rules or not pairs:
        return [None] * len(pairs)
    forms: dict[uuid.UUID, list[Any]] = {}
    ids = sorted({e for a, b in pairs for e in a.ids | b.ids}, key=str)
    for r in conn.execute(_FORMS, {"ids": ids}):
        forms.setdefault(r.entity_id, []).append(r)
    reads = {i for i, (a, b) in enumerate(pairs) if _reads_passages(rules, a, b)}
    passages: list[Any] = []
    where: dict[uuid.UUID, list[int]] = {}
    if reads:
        wanted = sorted({e for i in reads for e in pairs[i][0].ids | pairs[i][1].ids}, key=str)
        passages = list(conn.execute(_PASSAGES, {"ids": wanted}))
        for n, r in enumerate(passages):
            for e in set(r.ids):
                if e is not None:
                    where.setdefault(e, []).append(n)
    out: list[Witnesses | None] = []
    for i, (a, b) in enumerate(pairs):
        left = _side_forms(a, [r for e in a.ids for r in forms.get(e, ())])
        right = _side_forms(b, [r for e in b.ids for r in forms.get(e, ())])
        rows: list[Any] = []
        if i in reads:
            rows = [
                passages[n] for n in sorted({n for e in a.ids | b.ids for n in where.get(e, ())})
            ]
        out.append(_choose(rules, a, b, left, right, rows))
    return out


def _choose(
    rules: Mapping[str, str],
    a: Whole,
    b: Whole,
    forms_a: tuple[set[str], str],
    forms_b: tuple[set[str], str],
    rows: Iterable[Any],
) -> Witnesses:
    from km.graph.link.packs import _window

    left, key_a = forms_a
    right, key_b = forms_b
    sides = (a.ids, b.ids)
    own: list[Witness | None] = [None, None]
    needed = ["m3" in rules and not w.checked_claims for w in (a, b)]
    statement = None
    for r in rows:
        marks = list(zip(r.ids, r.surfaces, strict=True))
        body = r.text or ""
        both = all(ids.intersection(r.ids) for ids in sides)
        if both and "stated" in rules and statement is None:
            matches = [
                h
                for h in stated.links(body, r.language, marks)
                if h.affirmative
                and ((h.a in a.ids and h.b in b.ids) or (h.a in b.ids and h.b in a.ids))
            ]
            if len(matches) == 1:
                h = matches[0]
                statement = Witness(
                    r.chunk_id,
                    h.start,
                    h.end,
                    {
                        "kind": h.generator,
                        "text": body[h.start : h.end],
                        "language": r.language,
                        "doc": r.filename or "",
                    },
                )
                # A strong statement supports both sides; no extra windows are needed.
                own = [None, None]
                break
        if both:
            continue
        i = 0 if a.ids.intersection(r.ids) else 1
        if not needed[i] or own[i]:
            continue
        other = right if i == 0 else left
        # Include unextracted names and variants, not just the other side's bound marks.
        normalized = name_key(body)
        if not other or any(name in normalized for name in other):
            continue
        for p in stated.places(body, marks):
            if p.entity in sides[i] and p.unique:
                own[i] = Witness(
                    r.chunk_id,
                    p.start,
                    p.end,
                    {
                        "name": p.surface,
                        "language": r.language,
                        "doc": r.filename or "",
                        "text": _window(body, p.start, p.end),
                    },
                )
                break
        if "stated" not in rules and all(not needed[j] or own[j] for j in range(2)):
            break
    return Witnesses(rules, own[0], own[1], statement, (key_a, key_b))
