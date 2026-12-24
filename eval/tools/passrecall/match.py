"""The deterministic cover rule: which gold facts a set of extracted claims covers. No model, no free text.

A gold fact is an ANCHOR SPAN in a chunk. An extracted claim carries the exact span of the text it quotes (production
verifies it, invariant 1). A claim span COVERS an anchor when their overlap is at least ``theta`` of the SHORTER of
the two: a short quote inside a long anchor covers it; a long quote that contains a short anchor covers it; a quote
that merely touches the anchor's edge does not.

Facts are then counted TWO ways, and the test card registers both (the verdict needs both, ``verdict.decide_both``):

1. **The assertion leg — one assertion, one fact; one WIDE span island, one fact** (card revision r3). Claims
   whose span covers at most one anchor are folded into ASSERTIONS (the same entity / attribute / value / polarity,
   whatever span each sighting quoted); claims whose span covers two or more anchors (WIDE) are grouped into span
   islands, since such a span does not say which of its facts a claim asserts. The count is the size of a MAXIMUM
   matching between facts and those assertions and islands (``matched_wide_by_island``). ONE claim that quotes a
   whole six-item list counts as one fact, and an assertion repeated on three spans counts once. Before r3 this leg
   matched facts to assertions only (``matched``, kept as a helper), so ``k`` DIFFERENTLY-keyed claims on one wide
   span took ``k`` facts whatever they asserted (review r1, finding M1); the first calibration on stored runs read
   that above an independent judge on 9 of 58 chunks per run. What r3 gives up: an honest sentence that states
   several facts under one quote now reads one fact (as on the island leg) — the FAIL direction.
2. **The island leg — one span island, one fact.** The distinct claim spans of a chunk are grouped into SPAN
   ISLANDS by production's own measure for "text not claimed before" (character-range Jaccard of at least
   :data:`ISLAND_JACCARD`, the ``spans_new`` rule of ``km.claims.extract._merge_pass``); the count is the size of
   a maximum matching between facts and islands. Re-keyed or re-quoted claims on one span add nothing. It does not
   look at what a claim asserts, and it undercounts an honest sentence that states several facts under one quote.
   It is the lower reading of the later passes.

Recall after pass ``k`` uses what was first sighted in a valid pass ``<= k``. A maximum matching's SIZE is unique,
and spans are taken in a fixed order (first sighting pass, then offsets), so neither count depends on the order of
the claims; the level after pass ``k`` never depends on a later pass.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

__all__ = [
    "ASSERTION_LEG_RULE",
    "DEFAULT_THETA",
    "ISLAND_JACCARD",
    "WIDE_MIN_ANCHORS",
    "Assertion",
    "Island",
    "anchors_covered",
    "assertions_of",
    "assignment",
    "assignment_islands",
    "assignment_wide_by_island",
    "claim_key",
    "covers",
    "curve",
    "curve_islands",
    "curve_wide_by_island",
    "islands_of",
    "matched",
    "matched_islands",
    "matched_narrow",
    "matched_wide_by_island",
    "range_jaccard",
]

#: The registered overlap share (of the shorter span). Changing it is a card change.
DEFAULT_THETA = 0.5
#: The registered island measure: two spans are the same text when their character-range Jaccard is at least this
#: (production's ``spans_new`` threshold). Changing it is a card change.
ISLAND_JACCARD = 0.5
#: A claim span is WIDE when it covers at least this many gold anchors of its chunk (``anchors_covered``).
WIDE_MIN_ANCHORS = 2
#: The assertion leg's credit rule since card revision r3 (the scorer's rows carry it in ``ChunkRow.matched``):
#: narrow claims one assertion per fact, wide claims one SPAN ISLAND per fact. Changing it is a card change.
ASSERTION_LEG_RULE = "wide-spans-by-island"

Span = tuple[int, int]


def _norm(value: object) -> str:
    return " ".join(str(value or "").split()).casefold()


def claim_key(claim: Mapping[str, Any]) -> str:
    """The assertion identity of a staged claim: 16 hex of a hash over its normalised entity, attribute, value and
    polarity. It is used ONLY to fold repeats of one assertion; it is never compared with gold wording."""
    blob = json.dumps(
        [
            _norm(claim.get("entity_surface")),
            _norm(claim.get("attribute_surface")),
            _norm(claim.get("value_raw")),
            _norm(claim.get("polarity")),
        ],
        ensure_ascii=False,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class Assertion:
    key: str
    spans: tuple[Span, ...]  # chunk-local, sorted, distinct
    passes: tuple[int, ...]  # valid-pass numbers it was sighted in, sorted, distinct

    @property
    def first_pass(self) -> int:
        return self.passes[0] if self.passes else 1


def assertions_of(records: Sequence[Mapping[str, Any]]) -> list[Assertion]:
    """Fold text-free claim records ``{"key", "s", "e", "passes"}`` into assertions, in key order.

    A record without sighting passes is a single-pass extraction: pass 1."""
    spans: dict[str, set[Span]] = {}
    passes: dict[str, set[int]] = {}
    for r in records:
        key = str(r["key"])
        spans.setdefault(key, set()).add((int(r["s"]), int(r["e"])))
        passes.setdefault(key, set()).update(int(p) for p in (r.get("passes") or [1]))
    return [Assertion(k, tuple(sorted(spans[k])), tuple(sorted(passes[k]))) for k in sorted(spans)]


def covers(span: Span, anchor: Span, theta: float = DEFAULT_THETA) -> bool:
    """True when ``span`` and ``anchor`` overlap by at least ``theta`` of the shorter one. Empty spans cover nothing."""
    len_s, len_a = span[1] - span[0], anchor[1] - anchor[0]
    if len_s <= 0 or len_a <= 0:
        return False
    overlap = min(span[1], anchor[1]) - max(span[0], anchor[0])
    return overlap > 0 and overlap >= theta * min(len_s, len_a)


def _matching(adj: Sequence[Sequence[int]], n_right: int) -> list[int]:
    """Kuhn's augmenting-path maximum bipartite matching. ``adj[i]`` lists the right vertices of left vertex ``i``;
    returns, per right vertex, the left vertex it is matched to (``-1`` = unmatched)."""
    owner = [-1] * n_right

    def _augment(i: int, seen: list[bool]) -> bool:
        for j in adj[i]:
            if seen[j]:
                continue
            seen[j] = True
            if owner[j] == -1 or _augment(owner[j], seen):
                owner[j] = i
                return True
        return False

    for i in range(len(adj)):
        _augment(i, [False] * n_right)
    return owner


def assignment(
    anchors: Sequence[Span],
    assertions: Sequence[Assertion],
    upto_pass: int | None,
    theta: float = DEFAULT_THETA,
) -> list[bool]:
    """Per anchor: is the fact covered in ONE maximum matching (facts taken in the given order, assertions in key
    order — deterministic). The NUMBER of covered facts is the same in every maximum matching; which facts they are
    can differ between matchings, so this is used to pick the facts an arm plants, never to score."""
    live = [a for a in assertions if upto_pass is None or a.first_pass <= upto_pass]
    adj = [
        [j for j, a in enumerate(live) if any(covers(s, anchor, theta) for s in a.spans)]
        for anchor in anchors
    ]
    owned = {i for i in _matching(adj, len(live)) if i >= 0}
    return [i in owned for i in range(len(anchors))]


def matched(
    anchors: Sequence[Span],
    assertions: Sequence[Assertion],
    upto_pass: int | None,
    theta: float = DEFAULT_THETA,
) -> int:
    """How many of ``anchors`` are covered, one assertion per fact, using assertions first sighted by ``upto_pass``
    (``None`` = every assertion)."""
    return sum(assignment(anchors, assertions, upto_pass, theta))


def curve(
    anchors: Sequence[Span],
    assertions: Sequence[Assertion],
    max_pass: int,
    theta: float = DEFAULT_THETA,
) -> list[int]:
    """Facts covered after pass 1 … ``max_pass`` (cumulative; flat once the extraction stopped)."""
    return [matched(anchors, assertions, k, theta) for k in range(1, max_pass + 1)]


# ------------------------------------------------------------------------------------------- the island leg


def range_jaccard(a: Span, b: Span) -> float:
    """Character-range Jaccard of two half-open spans (``km.claims.extract._range_jaccard``); 0.0 when disjoint."""
    inter = min(a[1], b[1]) - max(a[0], b[0])
    if inter <= 0:
        return 0.0
    union = (a[1] - a[0]) + (b[1] - b[0]) - inter
    return inter / union if union > 0 else 0.0


@dataclass(frozen=True)
class Island:
    spans: tuple[Span, ...]  # member spans, in joining order
    first_pass: int  # the pass its first span was sighted in


def _first_passes(records: Sequence[Mapping[str, Any]]) -> dict[Span, int]:
    """Each distinct non-empty claim span with the first valid pass ANY claim quoted it in."""
    first: dict[Span, int] = {}
    for r in records:
        span = (int(r["s"]), int(r["e"]))
        if span[1] <= span[0]:
            continue
        p = min((int(x) for x in (r.get("passes") or [1])), default=1)
        first[span] = min(first.get(span, p), p)
    return first


def islands_of(records: Sequence[Mapping[str, Any]], upto_pass: int | None = None) -> list[Island]:
    """The span islands of one chunk's claim records, using the spans first sighted by ``upto_pass``.

    Spans are taken in the order (first sighting pass, start, end). A span joins the FIRST island that already
    holds a span it overlaps by a range Jaccard of at least :data:`ISLAND_JACCARD`; otherwise it starts an island.
    Islands never merge, so the islands after pass ``k`` are exactly those of the passes up to ``k``. (Production
    compares a new span with an island's widening envelope; this compares it with the island's member spans, so a
    repeat of a span that is already a member always lands in an existing island.)"""
    first = _first_passes(records)
    order = sorted(first, key=lambda sp: (first[sp], sp[0], sp[1]))
    islands: list[list[Span]] = []
    born: list[int] = []
    for span in order:
        if upto_pass is not None and first[span] > upto_pass:
            continue
        home = next(
            (
                members
                for members in islands
                if any(range_jaccard(span, m) >= ISLAND_JACCARD for m in members)
            ),
            None,
        )
        if home is None:
            islands.append([span])
            born.append(first[span])
        else:
            home.append(span)
    return [Island(tuple(members), p) for members, p in zip(islands, born, strict=True)]


def assignment_islands(
    anchors: Sequence[Span],
    records: Sequence[Mapping[str, Any]],
    upto_pass: int | None,
    theta: float = DEFAULT_THETA,
) -> list[bool]:
    """Per anchor: is the fact covered in ONE maximum matching of facts to span islands (deterministic). As with
    :func:`assignment`, only the NUMBER is unique; this picks the facts an arm plants, it never scores."""
    islands = islands_of(records, upto_pass)
    adj = [
        [j for j, isl in enumerate(islands) if any(covers(s, anchor, theta) for s in isl.spans)]
        for anchor in anchors
    ]
    owned = {i for i in _matching(adj, len(islands)) if i >= 0}
    return [i in owned for i in range(len(anchors))]


def matched_islands(
    anchors: Sequence[Span],
    records: Sequence[Mapping[str, Any]],
    upto_pass: int | None,
    theta: float = DEFAULT_THETA,
) -> int:
    """How many of ``anchors`` are covered, one SPAN ISLAND per fact, using spans first sighted by ``upto_pass``."""
    return sum(assignment_islands(anchors, records, upto_pass, theta))


def curve_islands(
    anchors: Sequence[Span],
    records: Sequence[Mapping[str, Any]],
    max_pass: int,
    theta: float = DEFAULT_THETA,
) -> list[int]:
    """Facts covered by the island leg after pass 1 … ``max_pass`` (cumulative, never falling)."""
    return [matched_islands(anchors, records, k, theta) for k in range(1, max_pass + 1)]


def anchors_covered(span: Span, anchors: Sequence[Span], theta: float = DEFAULT_THETA) -> int:
    """How many of ``anchors`` the span covers. A span that covers :data:`WIDE_MIN_ANCHORS` or more is WIDE."""
    return sum(1 for a in anchors if covers(span, a, theta))


def _is_wide(r: Mapping[str, Any], anchors: Sequence[Span], theta: float) -> bool:
    return anchors_covered((int(r["s"]), int(r["e"])), anchors, theta) >= WIDE_MIN_ANCHORS


def assignment_wide_by_island(
    anchors: Sequence[Span],
    records: Sequence[Mapping[str, Any]],
    upto_pass: int | None,
    theta: float = DEFAULT_THETA,
) -> list[bool]:
    """The ASSERTION LEG since card revision r3 (:data:`ASSERTION_LEG_RULE`), per anchor, in ONE maximum matching.

    A claim whose span covers :data:`WIDE_MIN_ANCHORS` or more anchors does not say, by its span, WHICH of them it
    asserts; so the wide claims of a chunk are grouped into span islands (:func:`islands_of`, the registered island
    measure) and one island takes at most one fact, however many differently-keyed claims quote it. Every other
    claim keeps the registered rule: claims folded into assertions, one assertion per fact. The count is the size of a
    maximum matching between facts and (narrow assertions + wide islands), using what was first sighted by
    ``upto_pass``. No constant is added: the wide test is the one ``matched_narrow`` and ``arms.recarve_wide`` use.
    As with :func:`assignment`, only the NUMBER is unique; this picks the facts an arm plants, it never scores."""
    narrow = [r for r in records if not _is_wide(r, anchors, theta)]
    wide = [r for r in records if _is_wide(r, anchors, theta)]
    nodes: list[tuple[Span, ...]] = [
        a.spans for a in assertions_of(narrow) if upto_pass is None or a.first_pass <= upto_pass
    ]
    nodes += [isl.spans for isl in islands_of(wide, upto_pass)]
    adj = [
        [j for j, spans in enumerate(nodes) if any(covers(s, anchor, theta) for s in spans)]
        for anchor in anchors
    ]
    owned = {i for i in _matching(adj, len(nodes)) if i >= 0}
    return [i in owned for i in range(len(anchors))]


def matched_wide_by_island(
    anchors: Sequence[Span],
    records: Sequence[Mapping[str, Any]],
    upto_pass: int | None,
    theta: float = DEFAULT_THETA,
) -> int:
    """How many of ``anchors`` the assertion leg covers (:func:`assignment_wide_by_island`)."""
    return sum(assignment_wide_by_island(anchors, records, upto_pass, theta))


def curve_wide_by_island(
    anchors: Sequence[Span],
    records: Sequence[Mapping[str, Any]],
    max_pass: int,
    theta: float = DEFAULT_THETA,
) -> list[int]:
    """Facts covered by the assertion leg after pass 1 … ``max_pass`` (cumulative, never falling)."""
    return [matched_wide_by_island(anchors, records, k, theta) for k in range(1, max_pass + 1)]


def matched_narrow(
    anchors: Sequence[Span],
    records: Sequence[Mapping[str, Any]],
    upto_pass: int | None,
    theta: float = DEFAULT_THETA,
) -> int:
    """The assertion-leg count with every WIDE span removed. ``matched`` minus this is the number of credited facts
    that rest on a span covering two or more anchors — the measured size of what re-keying a wide span could move."""
    narrow = [r for r in records if not _is_wide(r, anchors, theta)]
    return matched(anchors, assertions_of(narrow), upto_pass, theta)
