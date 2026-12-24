"""WHERE THE ENDS OF A RELATION THAT A MERGE DROPPED BELONG (OI-1267; INV.03, INV.04). Used by the reversal of a merge
(:func:`km.graph.link.moves.restore_relations`) and by lane L2's detach.

A merge that makes two relations of one passage equal keeps one row and DELETES the other (km.relations UNIQUE (subj_id,
predicate, obj_id, chunk_id); km.claims.merge step 3). The deleted one is FOLDED into the row that stayed: as long as the
ends of the two are equal there is one row for both, and when an act parts them each needs its own. While it is folded no
merge's record lists it, so its ends cannot be read from the record of the merge being undone alone: three shapes went
wrong (S: the row it was folded into left and nothing stayed behind; F: the end of a re-made relation was put at the row
that stands now, for good; K: a re-make folded again by the key was forgotten, and an outer reversal made it again at ITS
loser: an end on a thing the passage never named).

THE RULE: an end of a relation is an item like a mention, whether or not the relation has a row of its own just now. Every
merge takes the ends its loser holds; a reversal gives back those that stayed in the survivor's line since its merge
(CONTINUITY, the module text of km.graph.link.moves); a detach moves the ends it names. :func:`read` REPLAYS that rule over
the audit log for every relation a merge ever dropped among the things the act concerns. Nothing is recorded at the drop
beyond what merges always wrote: the dropped row whole, at its ends before the merge, and the merge's own order in the log.
So merges made before OI-1267 are read as well as those made since.

NO GUESSED END. Every other place that names such an end is a WITNESS of the replay: a later merge that moved or dropped
the relation, a reversal that gave the end back, the row in the store now. A MERGE that names the end at another thing
than the replay (after a reversal made before OI-1267 that put it elsewhere, or a repair that moves relation ends with no
record: km.claims.designator_split, km.claims.translit_bind) is right: the end was there at that act, and it left every
line it was in. So undoing that merge gives back exactly what it took. Where a reversal or the row in the store now is the
one that disagrees, or the log lacks a reversal (a merge of a row it still has merged), and no merge since names the end,
the record does not say where it belongs: the relation is LEFT as it is and reported (``Settled.left``: the reversal's
audit row, its log line and `km entities unmerge` say so).

A relation left without a row BEFORE this act is made again only where this act moves an end of it: a passage extracted
again has lost its old rows rightly, and a reversal beside it does not bring them back. One whose passage or document is
gone is not written (it would name a missing row) and not reported: there is nothing to restore."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from sqlalchemy import Connection, text

__all__ = ["Folds", "Settled", "read"]

#: One end of a relation: (relation id, 'subj' | 'obj').
End = tuple[str, str]
SIDES: Final = ("subj", "obj")

#: One reader at a time, to the end of its transaction: two reversals at once, one at each end of a relation, would each
#: read the log without the other's act, and one would put an end where the other has just taken it away.
_ALONE_SQL = text("SELECT pg_advisory_xact_lock(hashtext('km.graph.link.folds'))")
# The merges and reversals are read through audit_log_entity_merge_idx (a partial index on these two actions).
_DROPPED_SQL = text(
    "SELECT a.id, d.v ->> 'relation_id' AS r, d.v ->> 'subj_id' AS subj, d.v ->> 'obj_id' AS obj"
    " FROM km.audit_log a CROSS JOIN LATERAL jsonb_array_elements(a.ref -> 'dropped_relations') d(v)"
    " WHERE a.action = 'entity.merge' ORDER BY a.id"
)
_ACTS_SQL = text(
    "SELECT a.id, a.action = 'entity.merge' AS joins, a.ref ->> 'winner' AS winner, a.ref ->> 'loser' AS loser"
    " FROM km.audit_log a WHERE a.action IN ('entity.merge', 'entity.unmerge')"
)
#: From the first merge on (the primary key); one before it is told by the first merge that names the relation.
_DETACHES_SQL = text(
    "SELECT a.id, a.ref ->> 'entity_id' AS e, a.ref ->> 'new_entity_id' AS n, a.ref -> 'relation_ends' AS ends,"
    " a.ref -> 'relation_ids' AS ids FROM km.audit_log a WHERE a.action = 'entity.detach' AND a.id > :m"
)
_MOVED_SQL = text(
    "SELECT a.id, m.v ->> 'relation_id' AS r, m.v ->> 'subj_id' AS subj, m.v ->> 'obj_id' AS obj"
    " FROM km.audit_log a CROSS JOIN LATERAL jsonb_array_elements(a.ref -> 'moved_relation_ids') m(v)"
    " WHERE a.action = 'entity.merge' AND m.v ->> 'relation_id' = ANY(CAST(:r AS text[]))"
)
_GIVEN_SQL = text(
    "SELECT a.id, g.v ->> 0 AS r, g.v ->> 1 AS side FROM km.audit_log a"
    " CROSS JOIN LATERAL jsonb_array_elements(a.ref -> 'graph' -> 'returned' -> 'relation_ends') g(v)"
    " WHERE a.action = 'entity.unmerge' AND g.v ->> 0 = ANY(CAST(:r AS text[]))"
)
_ROWS_SQL = text(
    "SELECT CAST(relation_id AS text) AS r, CAST(subj_id AS text) AS subj, CAST(obj_id AS text) AS obj"
    " FROM km.relations WHERE relation_id = ANY(CAST(:r AS uuid[])) ORDER BY relation_id FOR UPDATE"
)
#: The dropped row as the newest merge that dropped it recorded it.
_PAYLOAD_SQL = text(
    "SELECT DISTINCT ON (d.v ->> 'relation_id') d.v AS row FROM km.audit_log a"
    " CROSS JOIN LATERAL jsonb_array_elements(a.ref -> 'dropped_relations') d(v)"
    " WHERE a.id = ANY(CAST(:a AS bigint[])) AND d.v ->> 'relation_id' = ANY(CAST(:r AS text[]))"
    " ORDER BY d.v ->> 'relation_id', a.id DESC"
)
_PASSAGES_SQL = text(
    "SELECT CAST(c.chunk_id AS text) FROM km.chunks c WHERE c.chunk_id = ANY(CAST(:c AS uuid[]))"
)
_DOCS_SQL = text(
    "SELECT CAST(d.doc_id AS text) FROM km.documents d WHERE d.doc_id = ANY(CAST(:d AS uuid[]))"
)
_HAS_KEY_SQL = text(
    "SELECT 1 FROM km.relations WHERE subj_id = :s AND predicate = :p AND obj_id = :o AND chunk_id = :c"
)
_STANDS_SQL = text(
    "SELECT 1 FROM km.entities WHERE entity_id = :e AND merged_into IS NULL AND standing IS DISTINCT FROM 'retired'"
)
_MOVE_SQL = text(
    "UPDATE km.relations r SET subj_id = :s, obj_id = :o WHERE r.relation_id = :r AND NOT EXISTS (SELECT 1"
    " FROM km.relations x WHERE x.subj_id = :s AND x.predicate = r.predicate AND x.obj_id = :o"
    " AND x.chunk_id = r.chunk_id AND x.relation_id <> r.relation_id)"
)
_MAKE_SQL = text(
    "INSERT INTO km.relations (relation_id, subj_id, predicate, obj_id, doc_id, chunk_id, quote, extraction_conf)"
    " VALUES (:r, :s, :p, :o, :d, :c, :q, :x) ON CONFLICT DO NOTHING RETURNING relation_id"
)


@dataclass(frozen=True)
class Settled:
    """What an act did to the relations a merge ever dropped."""

    #: the ends it gave the loser, on rows that are in the store now
    ends: tuple[End, ...] = ()
    #: the things at the ends of every row it moved or made
    touched: frozenset[str] = frozenset()
    #: the relations left as they are because the record does not say where they belong
    left: tuple[str, ...] = ()


@dataclass
class _Replay:
    """Who holds each end, by the rule (the module text), one act of the log after the other."""

    up: dict[str, str] = field(default_factory=dict)
    #: the merge in force of each merged row
    force: dict[str, int] = field(default_factory=dict)
    winner: dict[int, str] = field(default_factory=dict)
    at: dict[End, str] = field(default_factory=dict)
    held: dict[str, set[End]] = field(default_factory=lambda: defaultdict(set))
    #: the merges in force whose survivor's line each end never left
    line: dict[End, set[int]] = field(default_factory=dict)
    #: the ends whose place is not known (the module text), until a merge names them again
    bad: set[End] = field(default_factory=set)

    def stands(self, e: str) -> str:
        while e in self.up:
            e = self.up[e]
        return e

    def witness(self, end: End, e: str) -> None:
        if self.at.get(end) != e or end in self.bad:
            self._put(end, e, set())
            self.bad.discard(end)

    def _put(self, end: End, e: str, line: set[int]) -> None:
        if end in self.at:
            self.held[self.at[end]].discard(end)
        self.at[end] = e
        self.held[e].add(end)
        self.line[end] = line

    def merge(self, act: int, winner: str, loser: str) -> None:
        for e in (winner, loser):
            # two rows that stand are merged: one the log still has merged went back by a reversal the log lacks
            if self.up.pop(e, None) is not None:
                gone = self.force.pop(e)
                self.bad |= {end for end, line in self.line.items() if gone in line}
        for end in list(self.held[loser]):
            self._put(end, winner, self.line[end] | {act})
        self.up[loser], self.force[loser], self.winner[act] = winner, act, winner

    def unmerge(self, winner: str, loser: str) -> set[End]:
        """The ends that went back to the loser."""
        act = self.force.pop(loser, None)
        self.up.pop(loser, None)
        top = self.stands(winner)
        here = list(self.held[top])
        back = {end for end in here if act in self.line[end]}
        for end in back:
            self._put(end, loser, self.line[end])
        for end in (
            here
        ):  # the loser took its own line along: an end is in no line that stands elsewhere now
            self.line[end] = {
                m
                for m in self.line[end]
                if m != act and self.stands(self.winner[m]) == self.at[end]
            }
        return back

    def detach(self, e: str, new: str, ends: Iterable[End]) -> None:
        for end in ends:
            if self.at.get(end) == e:
                self._put(end, new, set())


def _detached(ends: Sequence[Sequence[str]] | None, ids: Sequence[str] | None) -> list[End]:
    """A detach's relation ends; a row written before OI-1265 names no side: those of both that its thing held."""
    if ends is not None:
        return [(str(r), str(s)) for r, s in ends]
    return [(str(r), s) for r in ids or () for s in SIDES]


def _group(pairs: Iterable[tuple[str, str]]) -> dict[str, str]:
    """Union-find over the pairs: each thing's group."""
    root: dict[str, str] = {}

    def find(e: str) -> str:
        root.setdefault(e, e)
        while root[e] != e:
            root[e] = root[root[e]]
            e = root[e]
        return e

    for a, b in pairs:
        root[find(a)] = find(b)
    return {e: find(e) for e in list(root)}


def read(conn: Connection, *, holder: uuid.UUID) -> Folds:
    """The relations a merge ever dropped that the things ever joined to ``holder`` may hold an end of, as they stand BEFORE
    the act: call it before the act moves anything, then one of :class:`Folds`' two acts when its own writes are done.
    Nothing was ever dropped: one query and its lock, nothing to do."""
    me = str(holder)
    conn.execute(_ALONE_SQL)
    drops = conn.execute(_DROPPED_SQL).all()
    if not drops:
        return Folds(conn, me)
    acts = conn.execute(_ACTS_SQL).all()
    detaches = conn.execute(_DETACHES_SQL, {"m": min(a.id for a in acts)}).all()
    group = _group([(a.winner, a.loser) for a in acts] + [(d.e, d.n) for d in detaches])
    mine = group.get(me, me)
    rids = sorted({d.r for d in drops if mine in (group.get(d.subj), group.get(d.obj))})
    if not rids:
        return Folds(conn, me)
    wanted = set(rids)
    # what each act's record says of an end: where it stood just before a merge, where a reversal put it
    before: dict[int, list[tuple[End, str]]] = defaultdict(list)
    dropped_at: dict[str, list[int]] = defaultdict(list)
    for d in drops:
        if d.r in wanted:
            before[d.id] += [((d.r, "subj"), d.subj), ((d.r, "obj"), d.obj)]
            dropped_at[d.r].append(d.id)
    for m in conn.execute(_MOVED_SQL, {"r": rids}):
        before[m.id] += [((m.r, "subj"), m.subj), ((m.r, "obj"), m.obj)]
    given: dict[int, list[End]] = defaultdict(list)
    for g in conn.execute(_GIVEN_SQL, {"r": rids}):
        given[g.id].append((g.r, g.side))
    now = _Replay()
    for a in sorted([*acts, *detaches], key=lambda a: a.id):
        for end, e in before.get(a.id, ()):
            now.witness(end, e)
        if hasattr(a, "n"):
            now.detach(a.e, a.n, _detached(a.ends, a.ids))
        elif a.joins:
            now.merge(a.id, a.winner, a.loser)
        else:
            now.unmerge(a.winner, a.loser)
            now.bad |= {end for end in given.get(a.id, ()) if now.at.get(end) != a.loser}
    rows = {r.r: {"subj": r.subj, "obj": r.obj} for r in conn.execute(_ROWS_SQL, {"r": rids})}
    scope = {r for r, _s in now.held[me]} | {r for r, ends in rows.items() if me in ends.values()}
    # of several equal ones the one that had the row is made again: it was dropped last (an undone chain is exact)
    last_first = sorted(scope, key=lambda r: (-max(dropped_at[r]), r))
    folds = Folds(conn, me, frozenset(wanted), now, rows, last_first)
    folds.load(dropped_at)
    return folds


@dataclass
class Folds:
    """See :func:`read`. One use: :meth:`reversed` or :meth:`detached`."""

    conn: Connection
    holder: str
    #: every relation a merge ever dropped in reach: the act's own path leaves them to this one
    ids: frozenset[str] = frozenset()
    now: _Replay = field(default_factory=_Replay)
    #: those with a row of their own, and its two ends
    rows: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    #: those with an end at ``holder``, by the record or in the store, the one dropped last first
    scope: Sequence[str] = ()
    _payload: dict[str, Mapping[str, Any]] = field(default_factory=dict)
    #: of those with no row: the ones a row of the same key stands for
    _covered: set[str] = field(default_factory=set)

    def load(self, dropped_at: Mapping[str, Sequence[int]]) -> None:
        absent = [r for r in self.scope if r not in self.rows]
        if not absent:
            return
        ids = sorted({a for r in absent for a in dropped_at[r]})
        found = [p.row for p in self.conn.execute(_PAYLOAD_SQL, {"a": ids, "r": absent}) if p.row]
        chunks = {d["chunk_id"] for d in found}
        docs = {d["doc_id"] for d in found}
        has_chunk = set(self.conn.execute(_PASSAGES_SQL, {"c": sorted(chunks)}).scalars())
        has_doc = set(self.conn.execute(_DOCS_SQL, {"d": sorted(docs)}).scalars())
        for d in found:
            if d["chunk_id"] in has_chunk and d["doc_id"] in has_doc:
                self._payload[str(d["relation_id"])] = d
        self._covered = {r for r in self._payload if self._has_key(r)}

    def _key(self, r: str) -> dict[str, Any]:
        d = self._payload[r]
        return {
            "s": self.now.at[(r, "subj")],
            "p": d["predicate"],
            "o": self.now.at[(r, "obj")],
            "c": d["chunk_id"],
        }

    def _has_key(self, r: str) -> bool:
        return self.conn.execute(_HAS_KEY_SQL, self._key(r)).first() is not None

    def reversed(self, *, winner: uuid.UUID, loser: uuid.UUID) -> Settled:
        """The merge of ``loser`` into ``winner`` is being undone."""
        if not self.ids:
            return Settled()
        was = dict(self.now.at)
        back = self.now.unmerge(str(winner), str(loser))
        return self._settle(was, back, alive=str(loser))

    def detached(self, *, new: uuid.UUID, ends: Sequence[Sequence[str]]) -> Settled:
        """``ends`` of ``holder``'s relations went to the row ``new`` (the detach has moved them itself)."""
        if not self.ids:
            return Settled()
        was = dict(self.now.at)
        moved = set(_detached(ends, None))
        self.now.detach(self.holder, str(new), moved)
        return self._settle(was, set(), alive=str(new), moved=moved)

    def _settle(
        self,
        was: Mapping[End, str],
        back: set[End],
        *,
        alive: str,
        moved: set[End] | None = None,
    ) -> Settled:
        gave: list[End] = []
        touched: set[str] = set()
        left: set[str] = set()
        for r in self.scope:
            row = self.rows.get(r)
            if row is None:
                continue
            good = {s for s in SIDES if (r, s) not in self.now.bad and was.get((r, s)) == row[s]}
            if len(good) < len(SIDES):
                left.add(r)
            # an end the detach has moved already is where it put it
            ends = {s: alive if moved and (r, s) in moved else row[s] for s in SIDES}
            mine = [s for s in SIDES if s in good and (r, s) in back]
            if not mine:
                continue
            ends |= {s: self.now.at[(r, s)] for s in mine}
            args = {"r": r, "s": ends["subj"], "o": ends["obj"]}
            if self.conn.execute(_MOVE_SQL, args).rowcount:
                gave += [(r, s) for s in mine]
                touched |= set(ends.values())
            else:
                left.add(r)
        for r in self.scope:
            if r not in self._payload:
                continue  # it has a row, or its passage is gone
            mine = [s for s in SIDES if (r, s) in back]
            if any((r, s) in self.now.bad for s in SIDES):
                left.add(r)
            elif mine or r in self._covered:
                if self._make(r, alive):
                    gave += [(r, s) for s in mine]
                    touched |= {self.now.at[(r, s)] for s in SIDES}
                elif not self._has_key(r):
                    left.add(r)
            else:
                left.add(r)
        return Settled(tuple(gave), frozenset(touched), tuple(sorted(left)))

    def _make(self, r: str, alive: str) -> bool:
        d, key = self._payload[r], self._key(r)
        for e in (key["s"], key["o"]):
            # ``alive``: the loser, whose own row the reversal writes after this
            if e != alive and self.conn.execute(_STANDS_SQL, {"e": e}).first() is None:
                return False
        args = {**key, "r": r, "d": d["doc_id"], "q": d["quote"], "x": d["extraction_conf"]}
        return self.conn.execute(_MAKE_SQL, args).first() is not None
