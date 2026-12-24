"""U-1 .. U-3 OF DESIGN-CONTRADICT-RETURN r1.2 (owner R-147-283 D1; the review's text of REVIEW-FABLE-CONTRADICT-r1 N1 with
r1.1's P1, P2 and P6): THE COMPARED UNIT, and the walk one subject's comparisons take. Pure: no database, no model.

THE UNIT. Every value group (a cluster's members in one property class) is split into SCOPE SUB-GROUPS: its members of
EQUAL canonical scope (:func:`canonical_scope`, the normalisation ``scope_compatibility`` applies). Equality is an
equivalence; comparability is not. A sub-group's POLE is its primary (tier, asserted date, id). Two sub-groups of two
value groups are a PAIR when their poles' scopes are comparable; the two sub-groups holding the two GROUP primaries are
paired whatever their scopes (today's scope_mismatch row; its key gains the suffix). No other incomparable pair is
formed. The same split, pole and key hold for the in-group point pairs (D-IMPL-440) and for two value groups of two
NEIGHBOUR classes (P6).

THE CANONICAL SCOPE IS PER FACT (P2): aliased where its own keys do not collide, raw where they do. While the alias lever
is on, a pair with a colliding scope on either side is formed whatever the scopes and HELD (:attr:`Sub.collided`).

THE KEY: today's key of the two value groups + :data:`MARK` + a 64-hex digest of the two ``(group, canonical scope)``,
sorted. Unconditional; never a claim id; no 32-character token (``decided._keyed`` reads those as cluster ids).

FULL PASS = every pair of the subject. DELTA = the pairs with a sub-group the job's facts TOUCHED (:func:`touched`): the
sub-groups an added or removed fact is in, and, where a value group's primary moved to another sub-group, both the old
primary's and the new (P1).

THE WALK (C-2, W-2, W-5): a subject's candidate sub-group pairs in one fixed order of SEGMENTS (each property class up to
``max_group_claims`` sub-groups, then the neighbour pairs of classes by size, then the classes over that cap), each a
row-major run of BLOCKS (two value groups' sub-groups, A x B). A position is an index into that order; a job walks from
its cursor and skips to it by arithmetic, never by enumeration. The order depends on the facts, the links, the category
list, the levers and ``max_group_claims`` only: the subject's layout digest (``detect``) covers each."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

from km.claims import value_canon
from km.claims.compare import _canon_value, normalize_scope_keys, scope_compatibility

__all__ = [
    "MARK",
    "Block",
    "Places",
    "Fact",
    "Segment",
    "Sub",
    "canonical_scope",
    "class_segment",
    "cluster_key",
    "is_pair",
    "key",
    "moved_primaries",
    "neighbour_segment",
    "pairs_of",
    "primary",
    "split",
    "touched",
    "walk",
]

#: The unit's own key marker (never ``,q:``: ``detect._inside_one_group`` reads that one to put a pair last).
MARK = ",u:"


class Fact(Protocol):
    @property
    def claim_id(self) -> str: ...
    @property
    def scope(self) -> dict: ...
    @property
    def authority_tier(self) -> int: ...
    @property
    def asserted_at(self) -> date | None: ...


def primary[F: Fact](members: Sequence[F]) -> F:
    """The cluster primary's order (``contradict._primary``): authority tier, asserted date (none last), claim id."""
    return min(members, key=lambda c: (c.authority_tier, c.asserted_at or date.max, c.claim_id))


def canonical_scope(
    scope: Mapping[str, Any] | None, *, normalize_keys: bool, canon_values: bool
) -> tuple[str, bool]:
    """``(canonical scope, collided)``: the scope as ``scope_compatibility`` compares it (key aliases under the lever,
    value canon, the RAW keys where two of this fact's keys alias together). Two facts of equal canonical scope compare
    alike with any third scope that does not collide."""
    s = dict(scope or {})
    collided = False
    if normalize_keys and s:
        norm, collided = normalize_scope_keys(s)
        if not collided:
            s = norm
    items = sorted(
        (str(k), _canon_value(value_canon.canon_scope_value(v) if canon_values else v))
        for k, v in s.items()
    )
    return json.dumps(items, ensure_ascii=False, separators=(",", ":")), collided


@dataclass(frozen=True)
class Sub[F: Fact]:
    """One scope sub-group of one value group."""

    group: str
    scope: str
    members: tuple[F, ...]
    collided: bool = False

    @property
    def pole(self) -> F:
        return primary(self.members)

    @property
    def ident(self) -> tuple[str, str]:
        return (self.group, self.scope)


def split[F: Fact](
    group: str, members: Sequence[F], *, normalize_keys: bool, canon_values: bool
) -> tuple[Sub[F], ...]:
    """A value group's scope sub-groups, in canonical-scope order."""
    by: dict[str, list[F]] = {}
    col: dict[str, bool] = {}
    for m in members:
        s, c = canonical_scope(m.scope, normalize_keys=normalize_keys, canon_values=canon_values)
        by.setdefault(s, []).append(m)
        col[s] = col.get(s, False) or c
    return tuple(
        Sub(group, s, tuple(sorted(ms, key=lambda m: m.claim_id)), col[s])
        for s, ms in sorted(by.items())
    )


def primary_sub[F: Fact](subs: Sequence[Sub[F]]) -> Sub[F]:
    """The sub-group holding the value group's primary."""
    p = primary([m for s in subs for m in s.members])
    return next(s for s in subs if p in s.members)


def is_pair(
    sa: Sub, sb: Sub, pa: Sub, pb: Sub, *, normalize_keys: bool, canon_values: bool
) -> bool:
    """U-1: comparable poles, or the two group primaries' sub-groups, or (P2, the alias lever on) a colliding side."""
    if (sa is pa and sb is pb) or (normalize_keys and (sa.collided or sb.collided)):
        return True
    return (
        scope_compatibility(
            sa.pole.scope, sb.pole.scope, normalize_keys=normalize_keys, canon_values=canon_values
        )
        == "comparable"
    )


def key(base: str, sa: Sub, sb: Sub) -> str:
    """The pair's tension key: ``base`` (today's key of the two value groups) + :data:`MARK` + the digest."""
    two = sorted([[sa.group, sa.scope], [sb.group, sb.scope]])
    return (
        base
        + MARK
        + hashlib.sha256(
            json.dumps(two, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()
    )


# --- delta -----------------------------------------------------------------------------------------------------------


def moved_primaries(before: Sequence[Sub], after: Sequence[Sub]) -> set[tuple[str, str]]:
    """P1: where the value group's primary moved to another sub-group, both the old primary's and the new."""
    if not before or not after:
        return set()
    a, b = primary_sub(before).ident, primary_sub(after).ident
    return set() if a == b else {a, b}


def touched(before: Sequence[Sub], after: Sequence[Sub], changed: set[str]) -> set[tuple[str, str]]:
    """The sub-groups of ONE value group a job touched: every sub-group (before or after) holding a fact it added or
    removed (``changed``, claim ids), and the primary's two sub-groups where it moved (:func:`moved_primaries`)."""
    out = {s.ident for s in (*before, *after) if any(m.claim_id in changed for m in s.members)}
    return out | moved_primaries(before, after)


# --- the walk ----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Block:
    """The candidate pairs of two value groups, row-major (``a[i]`` x ``b[j]`` at offset ``i * len(b) + j``)."""

    a: tuple[Sub, ...]
    b: tuple[Sub, ...]
    #: the sub-groups of the two GROUP primaries (paired whatever their scopes)
    pa: Sub
    pb: Sub
    #: today's key of the two value groups (the cluster key; ``,q:`` and its digest for two points of one cluster)
    base: str
    #: ``class`` (two value groups of one class), ``inner`` (two points of one value group), ``neighbour``
    kind: str
    #: the class indices of the two sides (equal unless ``neighbour``)
    ga: int
    gb: int

    @property
    def size(self) -> int:
        return len(self.a) * len(self.b)

    def at(self, offset: int) -> tuple[Sub, Sub]:
        i, j = divmod(offset, len(self.b))
        return self.a[i], self.b[j]


@dataclass(frozen=True)
class _Group:
    """One value group of one class: its token, its sub-groups and their primary's sub-group."""

    token: str
    subs: tuple[Sub, ...]
    prim: Sub


@dataclass(frozen=True)
class Segment:
    """One run of blocks: one class's comparisons, or one neighbour pair of classes'. ``bounded``: its comparisons count
    against ``max_neighbour_comparisons`` (a neighbour pair, a class over ``max_group_claims``)."""

    kind: str
    ga: int
    gb: int
    bounded: bool
    left: tuple[_Group, ...]
    right: tuple[_Group, ...]
    size: int
    #: per value group (its token), its distinct in-group points (D-IMPL-440), each a group of its own
    points: tuple[tuple[str, tuple[_Group, ...]], ...] = ()

    def blocks(self, offset: int) -> Iterator[tuple[int, Block]]:
        """``(the block's first position in this segment, the block)``, from the block holding ``offset`` on: every two
        value groups first (row-major), then the in-group point blocks (never in the place of a pair of two value
        groups, D-IMPL-440). Whole rows are skipped by their sizes: reaching ``offset`` costs the number of value
        groups, not of pairs."""
        pos = 0
        same = self.kind != "neighbour"
        right_total = sum(len(g.subs) for g in self.right)
        by_token = {g.token: len(g.subs) for g in self.right}
        suffix = right_total
        for i, ga in enumerate(self.left):
            if same:
                suffix -= len(ga.subs)
                row = len(ga.subs) * suffix
            else:
                row = len(ga.subs) * (right_total - by_token.get(ga.token, 0))
            if pos + row <= offset:
                pos += row
                continue
            for j, gb in enumerate(self.right):
                if (same and j <= i) or (not same and gb.token == ga.token):
                    continue
                n = len(ga.subs) * len(gb.subs)
                if pos + n > offset:
                    yield (
                        pos,
                        Block(
                            ga.subs,
                            gb.subs,
                            ga.prim,
                            gb.prim,
                            cluster_key(ga.token, gb.token),
                            "class" if same else "neighbour",
                            self.ga,
                            self.gb,
                        ),
                    )
                pos += n
        for token, pts in self.points:
            for x, y, at in _rows(pts, pos, offset):
                base = cluster_key(token, token) + ",q:" + _points_digest(x.token, y.token, token)
                yield at, Block(x.subs, y.subs, x.prim, y.prim, base, "inner", self.ga, self.gb)
            pos += _square(pts)


def _square(groups: Sequence[_Group]) -> int:
    """The candidates of every two of ``groups``: sum over i < j of |subs i| x |subs j|."""
    total = sum(len(g.subs) for g in groups)
    n = 0
    for g in groups:
        total -= len(g.subs)
        n += len(g.subs) * total
    return n


def _rows(groups: Sequence[_Group], pos: int, offset: int) -> Iterator[tuple[_Group, _Group, int]]:
    """Every two of ``groups`` (i < j) from the pair holding ``offset`` on, with each pair's first position; whole rows are
    skipped by their sizes."""
    suffix = sum(len(g.subs) for g in groups)
    for i, x in enumerate(groups):
        suffix -= len(x.subs)
        row = len(x.subs) * suffix
        if pos + row <= offset:
            pos += row
            continue
        for y in groups[i + 1 :]:
            n = len(x.subs) * len(y.subs)
            if pos + n > offset:
                yield x, y, pos
            pos += n


def cluster_key(a: str, b: str) -> str:
    """Today's key of two value groups (the cluster key, ``compare.dedupe_key``)."""
    from km.claims.compare import dedupe_key

    return dedupe_key(True, [a, b])


def _groups[F: Fact](
    members: Sequence[F],
    cluster: Callable[[F], str],
    *,
    normalize_keys: bool,
    canon_values: bool,
) -> tuple[_Group, ...]:
    by: dict[str, list[F]] = {}
    for m in members:
        by.setdefault(cluster(m), []).append(m)
    out = []
    for token in sorted(by):
        subs = split(token, by[token], normalize_keys=normalize_keys, canon_values=canon_values)
        out.append(_Group(token, subs, primary_sub(subs)))
    return tuple(out)


def class_segment[F: Fact](
    g: int,
    members: Sequence[F],
    *,
    cluster: Callable[[F], str],
    points: Callable[[Sequence[F]], Sequence[tuple[str, Sequence[F]]]],
    normalize_keys: bool,
    canon_values: bool,
    bounded: bool,
) -> Segment:
    """One property class: every two value groups, then the in-group point blocks of each value group (``points`` gives
    its distinct points, each ``(point token, members)``, in their fixed order)."""
    groups = _groups(members, cluster, normalize_keys=normalize_keys, canon_values=canon_values)
    by: dict[str, list[F]] = {}
    for m in members:
        by.setdefault(cluster(m), []).append(m)
    inner: list[tuple[str, tuple[_Group, ...]]] = []
    for token in sorted(by):
        pts = []
        for p, ms in points(by[token]):
            subs = split(
                f"{token}|{p}", ms, normalize_keys=normalize_keys, canon_values=canon_values
            )
            pts.append(_Group(f"{token}|{p}", subs, primary_sub(subs)))
        if len(pts) > 1:
            inner.append((token, tuple(pts)))
    n = _square(groups) + sum(_square(pts) for _t, pts in inner)
    return Segment("class", g, g, bounded, groups, groups, n, tuple(inner))


def _points_digest(x: str, y: str, token: str) -> str:
    """The ``,q:`` digest of two points of one cluster, as ``detect`` has always keyed them: the two point keys, sorted."""
    ka, kb = json.loads(x[len(token) + 1 :]), json.loads(y[len(token) + 1 :])
    return hashlib.sha256(json.dumps(sorted((ka, kb))).encode()).hexdigest()


def neighbour_segment[F: Fact](
    ga: int,
    gb: int,
    left: Sequence[F],
    right: Sequence[F],
    *,
    cluster: Callable[[F], str],
    normalize_keys: bool,
    canon_values: bool,
) -> Segment:
    """Two neighbour classes: every value group of the one against every OTHER value group of the other."""
    lg = _groups(left, cluster, normalize_keys=normalize_keys, canon_values=canon_values)
    rg = _groups(right, cluster, normalize_keys=normalize_keys, canon_values=canon_values)
    total = sum(len(g.subs) for g in rg)
    n = sum(len(g.subs) * (total - sum(len(h.subs) for h in rg if h.token == g.token)) for g in lg)
    return Segment("neighbour", ga, gb, True, lg, rg, n)


def walk(segments: Sequence[Segment], start: int) -> Iterator[tuple[int, Segment, Block, int]]:
    """``(position, segment, block, offset in the block)`` of every candidate from ``start`` to the end, in order."""
    pos = 0
    for seg in segments:
        if pos + seg.size <= start:
            pos += seg.size
            continue
        for at, blk in seg.blocks(max(0, start - pos)):
            first = pos + at
            for off in range(max(0, start - first), blk.size):
                yield first + off, seg, blk, off
        pos += seg.size


def pairs_of(
    blk: Block, *, normalize_keys: bool, canon_values: bool
) -> Iterator[tuple[int, Sub, Sub]]:
    """The block's pairs (U-1) with their offsets: the full pass over one block."""
    for off in range(blk.size):
        sa, sb = blk.at(off)
        if is_pair(
            sa, sb, blk.pa, blk.pb, normalize_keys=normalize_keys, canon_values=canon_values
        ):
            yield off, sa, sb


# --- one key, one comparison -------------------------------------------------------------------------------------------


class Places:
    """Where each sub-group stands in a subject's walk. A value group's facts can sit under two wordings (two classes, or
    two neighbour classes), so ONE pair of sub-groups (one key) can be a candidate of several segments, or twice of one
    neighbour segment. ONE KEY, ONE COMPARISON: of the candidates that are raised, the one that stands is the best by
    (the caller's tier: a lit cell before a standing row before a dark one; a pair of ONE CLASS before two wordings that
    may be one, whatever the classes' sizes and so whatever ``max_group_claims`` is; the earlier segment; the smaller
    left sub-group). The rule reads the layout alone (and the gates and rows the caller's tier reads), so every window
    and every job of a generation agrees on it (REVIEW-FABLE-r1 of lane s147-p1b, N1 and N2, L7)."""

    def __init__(self, segments: Sequence[Segment]) -> None:
        self.rank = {id(seg): k for k, seg in enumerate(segments)}
        self.where: dict[tuple[str, str], list[tuple[int, str, Sub, Sub]]] = {}
        for k, seg in enumerate(segments):
            sides = (
                (("left", seg.left), ("right", seg.right))
                if seg.kind == "neighbour"
                else (("both", seg.left),)
            )
            for side, groups in sides:
                for g in groups:
                    for s in g.subs:
                        self.where.setdefault(s.ident, []).append((k, side, s, g.prim))

    def stands(
        self, seg: Segment, sa: Sub, sb: Sub, tier: Callable[[Sub, Sub, Sub, Sub, str], int | None]
    ) -> bool:
        """Does this candidate (``sa`` on the block's left) stand for its key? ``tier(a, b, pa, pb, kind)``: None when the
        candidate is not raised, else its tier (lower stands first)."""
        a, b = self.where.get(sa.ident, ()), self.where.get(sb.ident, ())
        if len(a) < 2 or len(b) < 2:
            return True
        me = (self.rank[id(seg)], sa.ident)
        best: tuple | None = None
        for k1, s1, x, px in a:
            for k2, s2, y, py in b:
                if k2 != k1 or not (s1 == s2 == "both" or {s1, s2} == {"left", "right"}):
                    continue
                kind = "class" if s1 == "both" else "neighbour"
                left, right, pl, pr = (x, y, px, py) if s1 in ("both", "left") else (y, x, py, px)
                t = tier(left, right, pl, pr, kind)
                if t is None:
                    continue
                cand = (t, 0 if kind == "class" else 1, k1, left.ident)
                if best is None or cand < best:
                    best = cand
        return best is None or (best[2], best[3]) == me
