"""THE SIDES OF A PAIR AS THEY STAND (CONTRACT-K3 3.8 LinkSide, C-29, C-31; DESIGN-KG r1.6 1.5.4 NO MERGE BY CLOSURE).

:class:`Row` is one entity as the store has it; :class:`Whole` is one thing of a plan: an entity, or several that the plan
has joined and the store has not yet. A decision is always about two wholes, and is applied only to the same two: each row
carries a digest of what was read (:attr:`Row.state`), which the commit reads again under the locks."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, text

from km.graph.contract.fragments import MEMBER_KEYS_MANY_SQL, MEMBER_KEYS_SQL
from km.graph.contract.link import LinkSide
from km.graph.contract.rows import NameKey
from km.graph.contract.vocab import STANDINGS_SCANNABLE

__all__ = ["Row", "Whole", "joined", "read_rows", "survivor"]


@dataclass(frozen=True)
class Row:
    """One entity."""

    entity_id: uuid.UUID
    #: it can be a side: not merged away, not gone, no holder and no retired row
    live: bool
    #: it is another row now
    merged: bool
    active: bool
    standing: str | None
    #: the latest admission_ledger row's (the ENTITY-TO-CELL RULE, CONTRACT-K3 3.8 LinkSide); 'und' where admission has
    #: not read the row: such a pair has no cell an engine may decide in (V-CELL), and is proposed again by the link job
    #: of its own document, which runs after its admission. Never the language of its mentions or of an alias row: a
    #: row no rule has read may yet be a holder (H-5), and a cell is never taken from how a name is written (1.5.6a (iv))
    language: str
    #: C-31; ``None``: it has no keyed alias row and is no side of a pair (vocab.NO_KEYED_ALIAS)
    key: NameKey | None
    member_keys: tuple[NameKey, ...]
    claims: int
    #: OI-1247 (REVIEW-OI1246-code R-4): the facts a pack may SHOW (not advisory, INV.05): the count the plane's guards,
    #: floors and the payload's claims_total read, so a side whose facts are all advisory reads as factless there.
    #: ``claims`` (every fact) stays the digest's, the survivor's order and the old fact cap's.
    checked_claims: int
    mentions: int
    #: a sum over its mention keys: of two rows joined, the sum of theirs; the same on every copy of the store
    mention_sum: int
    relations: int
    #: (chunk id, surface) of its first mention: an order that is the same on every copy of the store
    first_mention: tuple[str, str]
    #: a digest of its facts, mentions, relations, names, standing and language
    state: str


_ROWS_SQL = text(
    "SELECT e.entity_id, e.standing, e.status, e.merged_into,"
    " (SELECT l.language FROM km.admission_ledger l WHERE l.entity_id = e.entity_id ORDER BY l.ledger_id DESC LIMIT 1)"
    "   AS ledger_language,"
    " k.language AS key_language, k.name_key,"
    " c.n AS claims, c.n_checked AS checked_claims, c.d AS claims_d, r.n AS relations, r.d AS relations_d, m.n AS mentions, m.s AS mention_sum, m.d AS mentions_d,"
    " first.chunk_id AS first_chunk, first.surface AS first_surface, a.d AS aliases_d"
    " FROM km.entities e"
    # C-31: the keyed alias row spelled as the canonical name, else the first keyed one in code-point order
    " LEFT JOIN LATERAL (SELECT a.language, a.name_key FROM km.entity_aliases a WHERE a.entity_id = e.entity_id"
    "   AND a.name_key IS NOT NULL ORDER BY (a.alias = e.canonical_name) DESC,"
    '   a.language COLLATE "C", a.name_key COLLATE "C" LIMIT 1) k ON true'
    " CROSS JOIN LATERAL (SELECT count(*) AS n, count(*) FILTER (WHERE NOT advisory) AS n_checked,"
    "   md5(string_agg(claim_id, ' ' ORDER BY claim_id COLLATE \"C\")) AS d"
    "   FROM km.claims WHERE entity_id = e.entity_id AND superseded_by IS NULL) c"
    " CROSS JOIN LATERAL (SELECT count(*) AS n, md5(string_agg(relation_id::text, ' ' ORDER BY relation_id)) AS d"
    "   FROM km.relations WHERE subj_id = e.entity_id OR obj_id = e.entity_id) r"
    " CROSS JOIN LATERAL (SELECT count(*) AS n, COALESCE(sum(('x' || substr(md5(chunk_id::text || surface), 1, 12))"
    "::bit(48)::bigint), 0) AS s, md5(string_agg(chunk_id::text || surface, ' '"
    '   ORDER BY chunk_id, surface COLLATE "C")) AS d FROM km.entity_mentions WHERE entity_id = e.entity_id) m'
    " CROSS JOIN LATERAL (SELECT md5(string_agg(alias || language || COALESCE(name_key, ''), ' '"
    '   ORDER BY alias COLLATE "C")) AS d FROM km.entity_aliases WHERE entity_id = e.entity_id) a'
    " LEFT JOIN LATERAL (SELECT chunk_id::text AS chunk_id, surface FROM km.entity_mentions WHERE entity_id = e.entity_id"
    '   ORDER BY chunk_id, surface COLLATE "C" LIMIT 1) first ON true'
    " WHERE e.entity_id = ANY(CAST(:ids AS uuid[]))"
)


def read_rows(
    conn: Connection, entity_ids: Iterable[uuid.UUID], *, keys_at_once: bool = False
) -> dict[uuid.UUID, Row]:
    """These entities; an id with no row is left out. Reads only. ``keys_at_once``: every row's member keys by ONE
    statement (MEMBER_KEYS_MANY_SQL, the OPEN census, D-IMPL-443) instead of one a row; the rows are the same."""
    ids = sorted(set(entity_ids), key=str)
    if not ids:
        return {}
    many: dict[uuid.UUID, list[NameKey]] | None = None
    if keys_at_once:
        many = {}
        for m in conn.execute(text(MEMBER_KEYS_MANY_SQL), {"ids": ids}):
            many.setdefault(m.entity_id, []).append((m.language, m.name_key))
    out: dict[uuid.UUID, Row] = {}
    for r in conn.execute(_ROWS_SQL, {"ids": ids}).all():
        members = (
            tuple(
                (m.language, m.name_key)
                for m in conn.execute(text(MEMBER_KEYS_SQL), {"entity_id": r.entity_id})
            )
            if many is None
            else tuple(many.get(r.entity_id, ()))
        )
        language = r.ledger_language or "und"
        digests = (r.claims_d, r.relations_d, r.mentions_d, r.aliases_d)
        out[r.entity_id] = Row(
            entity_id=r.entity_id,
            live=r.merged_into is None
            and r.status != "merged"
            and (r.standing is None or r.standing in STANDINGS_SCANNABLE),
            merged=r.merged_into is not None or r.status == "merged",
            active=r.status == "active",
            standing=r.standing,
            language=language,
            key=None if r.name_key is None else (r.key_language, r.name_key),
            member_keys=members,
            claims=r.claims,
            checked_claims=r.checked_claims,
            mentions=r.mentions,
            mention_sum=int(r.mention_sum),
            relations=r.relations,
            first_mention=(r.first_chunk or "", r.first_surface or ""),
            state="|".join(
                str(x or "") for x in (r.status, r.merged_into, r.standing, language, *digests)
            ),
        )
    return out


@dataclass(frozen=True)
class Whole:
    """One thing: the row that stands for it, and every row of it."""

    head: Row
    parts: tuple[Row, ...]

    @classmethod
    def of(cls, row: Row) -> Whole:
        return cls(row, (row,))

    @property
    def ids(self) -> frozenset[uuid.UUID]:
        return frozenset(p.entity_id for p in self.parts)

    @property
    def claims(self) -> int:
        return sum(p.claims for p in self.parts)

    @property
    def checked_claims(self) -> int:
        """OI-1247: the non-advisory facts of every part (what a pack may show)."""
        return sum(p.checked_claims for p in self.parts)

    @property
    def mentions(self) -> int:
        return sum(p.mentions for p in self.parts)

    @property
    def mention_sum(self) -> int:
        return sum(p.mention_sum for p in self.parts)

    @property
    def relations(self) -> int:
        return sum(p.relations for p in self.parts)

    @property
    def order(self) -> tuple[str, str, str, str]:
        """An order without an entity id in it: ids are random per store (1.11)."""
        language, key = self.head.key or ("", "")
        return (key, language, *self.head.first_mention)

    def side(self) -> LinkSide:
        """The contract's side. The caller has asked for the key first (vocab.NO_KEYED_ALIAS)."""
        assert self.head.key is not None
        keys = {k for p in self.parts for k in p.member_keys}
        return LinkSide(self.head.entity_id, self.head.language, self.head.key, tuple(sorted(keys)))


def survivor(a: Whole, b: Whole) -> tuple[Whole, Whole]:
    """``(the one that stays, the one that is merged into it)``: an active row before a provisional one (INV.04: never
    consolidate onto a row nothing has confirmed), an entity before a term, then the one with more facts, more mentions,
    and last the order of their names, which is the same on every copy of the store."""

    def rank(w: Whole) -> tuple[Any, ...]:
        return (not w.head.active, w.head.standing == "term", -w.claims, -w.mentions, w.order)

    return (a, b) if rank(a) <= rank(b) else (b, a)


def joined(a: Whole, b: Whole) -> Whole:
    """The two as one, as the store will have them after the merge."""
    stays, goes = survivor(a, b)
    return Whole(stays.head, (*stays.parts, *goes.parts))
