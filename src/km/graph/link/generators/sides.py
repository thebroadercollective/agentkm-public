"""THE TWO SIDES OF A CANDIDATE as the generators read them (lane L3b; DESIGN-KG r1.6 1.5.3, 1.11): what an entity is
called, where it is named, the fixed ORDER of entities, and the EVIDENCE a pair rests on.

NOTHING HERE ORDERS BY AN ENTITY ID: ids are random per store (1.11), so a budget cut or a batch order that broke a tie
on one would give two copies of one store two graphs. :meth:`Side.order` is the own name key, then the first mention key;
only two rows equal in both fall back to the id. Reads only."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final

from sqlalchemy import Connection, text

from km.graph.contract.rows import Evidence, MentionKey, NameKey
from km.graph.link.generators.names import scripts_of
from km.graph.link.vetoes.stored import Thing, load_things

__all__ = [
    "EVIDENCE_MENTIONS",
    "Form",
    "Proposal",
    "Side",
    "Sides",
    "evidence_of",
]

#: The mentions of one name of one side a name-form candidate rests on, in the fixed order: enough to find the pair again
#: from any one of them, few enough that a hub's row stays small.
EVIDENCE_MENTIONS: Final = 20


@dataclass(frozen=True)
class Form:
    """One keyed alias row: a name of a side."""

    alias: str
    language: str
    name_key: str

    @property
    def key(self) -> NameKey:
        return (self.language, self.name_key)


@dataclass(frozen=True)
class Side:
    """One entity."""

    thing: Thing
    entity_id: uuid.UUID
    #: its keyed alias rows, in code-point order; empty = it is no side of a pair (vocab.NO_KEYED_ALIAS)
    forms: tuple[Form, ...]
    #: the own key (LinkSide.key): of the canonical name's alias row; else of its first keyed alias row
    key: NameKey | None
    first_mention: tuple[str, str]
    n_documents: int
    n_mentions: int
    n_relations: int

    @property
    def language(self) -> str:
        return self.thing.language

    @property
    def order(self) -> tuple[str, str, str, str, str]:
        language, key = self.key or ("", "")
        return (key, language, *self.first_mention, str(self.entity_id))

    @property
    def scripts(self) -> frozenset[Any]:
        return scripts_of(f.alias for f in self.forms)

    def joinable(self, *, terms: bool) -> bool:
        """It may be a side at all (V-HOLD asked early: H-5; a term only while it is treated as an entity)."""
        t = self.thing
        return t.live and (t.standing in (None, "entity") or (t.standing == "term" and terms))


@dataclass(frozen=True)
class Proposal:
    """One reason to look at a pair, as a generator finds it. ``query`` is the document's entity whose budget it is."""

    generator: str
    query: uuid.UUID
    other: uuid.UUID
    score: float
    #: the name keys that met, of either side; their mentions are the evidence
    keys: frozenset[NameKey] = frozenset()
    chunk_ids: frozenset[uuid.UUID] = frozenset()
    claim_ids: frozenset[str] = frozenset()
    mention_keys: frozenset[MentionKey] = frozenset()
    #: where one passage itself puts the two side by side: (passage id, start, end), offsets in the passage's text
    spans: frozenset[tuple[str, int, int]] = frozenset()

    def united(self, o: Proposal) -> Proposal:
        """The same pair by the same generator, found again (from its other side, in another passage)."""
        return replace(
            self,
            score=max(self.score, o.score),
            keys=self.keys | o.keys,
            chunk_ids=self.chunk_ids | o.chunk_ids,
            claim_ids=self.claim_ids | o.claim_ids,
            mention_keys=self.mention_keys | o.mention_keys,
            spans=self.spans | o.spans,
        )


_FORMS_SQL = text(
    "SELECT a.entity_id, a.alias, a.language, a.name_key, e.canonical_name FROM km.entity_aliases a"
    " JOIN km.entities e ON e.entity_id = a.entity_id"
    " WHERE a.entity_id = ANY(CAST(:ids AS uuid[])) AND a.name_key IS NOT NULL"
    ' ORDER BY a.entity_id, a.language COLLATE "C", a.name_key COLLATE "C", a.alias COLLATE "C"'
)
_COUNTS_SQL = text(
    "SELECT u.entity_id, m.n, m.docs, f.chunk_id, f.surface,"
    " (SELECT count(*) FROM km.relations r WHERE r.subj_id = u.entity_id OR r.obj_id = u.entity_id) AS relations"
    " FROM unnest(CAST(:ids AS uuid[])) AS u(entity_id)"
    " CROSS JOIN LATERAL (SELECT count(*) AS n, count(DISTINCT doc_id) AS docs FROM km.entity_mentions m"
    "   WHERE m.entity_id = u.entity_id) m"
    " LEFT JOIN LATERAL (SELECT m.chunk_id::text AS chunk_id, m.surface FROM km.entity_mentions m"
    "   WHERE m.entity_id = u.entity_id"
    '   ORDER BY m.chunk_id::text COLLATE "C", m.surface COLLATE "C" LIMIT 1) f ON true'
)
#: The first mentions of one (entity, language, name key), in the fixed order.
_WITH_KEY_SQL = text(
    "SELECT u.entity_id, u.language, u.name_key, m.chunk_id, m.surface FROM"
    " unnest(CAST(:ids AS uuid[]), CAST(:languages AS text[]), CAST(:keys AS text[])) AS u(entity_id, language, name_key)"
    " CROSS JOIN LATERAL (SELECT m.chunk_id, m.surface FROM km.entity_mentions m"
    "   WHERE m.entity_id = u.entity_id AND m.language = u.language AND m.name_key = u.name_key"
    '   ORDER BY m.chunk_id::text COLLATE "C", m.surface COLLATE "C" LIMIT :n) m'
)
#: ... and of the entity under any name, for a name that no bound mention carries (an alias a merge brought along).
_ANY_MENTIONS_SQL = text(
    "SELECT u.entity_id, m.chunk_id, m.surface FROM unnest(CAST(:ids AS uuid[])) AS u(entity_id)"
    " CROSS JOIN LATERAL (SELECT m.chunk_id, m.surface FROM km.entity_mentions m WHERE m.entity_id = u.entity_id"
    '   ORDER BY m.chunk_id::text COLLATE "C", m.surface COLLATE "C" LIMIT :n) m'
)
_FACTS_SQL = text(
    "SELECT u.entity_id, c.chunk_id, c.claim_id FROM unnest(CAST(:ids AS uuid[])) AS u(entity_id)"
    " CROSS JOIN LATERAL (SELECT c.chunk_id, c.claim_id FROM km.claims c"
    "   WHERE c.entity_id = u.entity_id AND c.superseded_by IS NULL"
    '   ORDER BY c.claim_id COLLATE "C" LIMIT :n) c'
)


@dataclass
class Sides:
    """The sides one run has read, each once."""

    conn: Connection
    _got: dict[uuid.UUID, Side] = field(default_factory=dict)

    def need(self, entity_ids: Iterable[uuid.UUID]) -> None:
        ids = sorted(set(entity_ids) - self._got.keys(), key=str)
        if not ids:
            return
        things = load_things(self.conn, ids)
        forms: dict[uuid.UUID, list[Form]] = {}
        canonical: dict[uuid.UUID, str] = {}
        for r in self.conn.execute(_FORMS_SQL, {"ids": ids}):
            forms.setdefault(r.entity_id, []).append(Form(r.alias, r.language, r.name_key))
            canonical[r.entity_id] = r.canonical_name
        for r in self.conn.execute(_COUNTS_SQL, {"ids": ids}):
            thing = things.get(r.entity_id)
            if thing is None:
                continue
            own = tuple(forms.get(r.entity_id, ()))
            named = [f for f in own if f.alias == canonical[r.entity_id]]
            self._got[r.entity_id] = Side(
                thing=thing,
                entity_id=r.entity_id,
                forms=own,
                key=(named or own)[0].key if own else None,
                first_mention=(r.chunk_id or "", r.surface or ""),
                n_documents=r.docs,
                n_mentions=r.n,
                n_relations=r.relations,
            )

    def get(self, entity_id: uuid.UUID) -> Side | None:
        """The side, or ``None``: no such row. :meth:`need` has been asked for it."""
        return self._got.get(entity_id)


def _by_entity(rows: Iterable[Any]) -> dict[uuid.UUID, set[tuple[uuid.UUID, str]]]:
    out: dict[uuid.UUID, set[tuple[uuid.UUID, str]]] = {}
    for entity_id, chunk_id, what in rows:
        out.setdefault(entity_id, set()).add((chunk_id, what))
    return out


def evidence_of(
    conn: Connection, sides: Sides, proposals: Sequence[Proposal]
) -> dict[tuple[uuid.UUID, uuid.UUID, str], Evidence]:
    """The evidence of each proposal, by (query, other, generator): the passages and facts it found, the mentions of the
    names that met, and ``support``, the number of mentions and of relations the two things have today. ``support`` is what
    makes ANY new mention or relation on either side change the evidence hash and so re-open an UNSURE pair (1.5.5); the
    count says nothing about which, which keeps a hub's row small.

    A pair with no passage, fact or mention behind it gets NO evidence (it is left out: it could never be removed by
    evidence, and a candidate of nothing is none)."""
    wanted: set[tuple[uuid.UUID, str, str]] = set()
    for p in proposals:
        for e in (p.query, p.other):
            side = sides.get(e)
            wanted |= {(e, *f.key) for f in (side.forms if side else ()) if f.key in p.keys}
    by_key: dict[tuple[uuid.UUID, NameKey], set[MentionKey]] = {}
    if wanted:
        listed = sorted(wanted, key=lambda w: (str(w[0]), w[1], w[2]))
        rows = conn.execute(
            _WITH_KEY_SQL,
            {
                "ids": [w[0] for w in listed],
                "languages": [w[1] for w in listed],
                "keys": [w[2] for w in listed],
                "n": EVIDENCE_MENTIONS,
            },
        )
        for entity_id, language, key, chunk_id, surface in rows:
            by_key.setdefault((entity_id, (language, key)), set()).add((chunk_id, surface))

    def named(p: Proposal, e: uuid.UUID) -> set[MentionKey]:
        return set().union(*(by_key.get((e, k), set()) for k in p.keys)) if p.keys else set()

    bare = {e for p in proposals if p.keys for e in (p.query, p.other) if not named(p, e)}
    params = {"ids": sorted(bare, key=str), "n": EVIDENCE_MENTIONS}
    anywhere = _by_entity(conn.execute(_ANY_MENTIONS_SQL, params)) if bare else {}
    factless = bare - anywhere.keys()
    params = {"ids": sorted(factless, key=str), "n": EVIDENCE_MENTIONS}
    facts = _by_entity(conn.execute(_FACTS_SQL, params)) if factless else {}

    out: dict[tuple[uuid.UUID, uuid.UUID, str], Evidence] = {}
    for p in proposals:
        chunks, claims, mentions = set(p.chunk_ids), set(p.claim_ids), set(p.mention_keys)
        for e in (p.query, p.other):
            if not p.keys:
                continue
            mentions |= named(p, e) or anywhere.get(e, set())
            chunks |= {c for c, _claim in facts.get(e, ())}
            claims |= {claim for _c, claim in facts.get(e, ())}
        if not (chunks or claims or mentions):
            continue
        a, b = sides.get(p.query), sides.get(p.other)
        extra: dict[str, Any] = {
            "support": {
                "mentions": sum(s.n_mentions for s in (a, b) if s),
                "relations": sum(s.n_relations for s in (a, b) if s),
            }
        }
        if p.spans:
            extra["co_mention_span"] = [list(s) for s in sorted(p.spans)]
        out[(p.query, p.other, p.generator)] = Evidence(
            chunk_ids=tuple(sorted(chunks, key=str)),
            claim_ids=tuple(sorted(claims)),
            mention_keys=tuple(sorted(mentions, key=lambda m: (str(m[0]), m[1]))),
            extra=extra,
        )
    return out
