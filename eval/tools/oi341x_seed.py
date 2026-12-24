"""R-132-12 (2) — the SEEDED known-good for PREREG-oi341x Rev 3 R-COUNT (lane RRR, session 132, round 4).

Owner ruling R-132-12 (eval/reports/session-132/owner-rulings.txt): after the tag, before the R-COUNT reading counts, a SEEDED
known-good on the round's own real labels — real relevant passages moved from inside the top 12 to just past them — read through
R-COUNT's own parts must read "use more", else NO READING.

``seed_known_good`` builds that copy. For every governed question whose arm U is MOVABLE (``is_movable``: more >= tau
passages than the 12-passage head) and whose U head holds a relevant unit (grade >= 2 after A1's min-of-two-grades, the
``on_pair`` population first, else ``all_judged``), it takes the DEEPEST such unit inside U's top 12 and, in EVERY arm, moves
each chunk overlapping that unit from inside the top 12 to the positions just past it (index 12 onward). The SCORE SEQUENCE
of each arm is kept by position (the moved chunk takes the score of the slot it lands in), so U's >= tau count, its MOVABLE
status and every other chunk's relative order are unchanged; in U the moved chunk stays >= tau (it lands at rank 13 of a list
with more than 12 >= tau), so headN still holds it while head12 no longer does. The WIRE order (fusedN, the built-in
known-worse) is left as it was: the seeded world changes the reranker's ranking only.

The copy is a NEW object; the inputs are never mutated. Zero model calls, no DB. Counts only in the record (no label ids).
The reader (``oi341x_fliprules.read_rules`` with ``r_count_seeded_known_good``) calls this and reads the copy; pre-tag it is
exercised ONLY on synthetic fixtures (eval/reports/session-132/rrr/probes/p28_seeded_known_good.py and the unit tests; never on
real labels before the tag, R3.7).
"""

from __future__ import annotations

import copy
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from rp_readings import relevant_units  # noqa: E402


def _overlaps(c: Mapping[str, Any], u: Mapping[str, Any]) -> bool:
    return (
        c.get("doc") is not None
        and c.get("doc") == u.get("doc")
        and max(int(c["char_start"]), int(u["char_start"]))
        < min(int(c["char_end"]), int(u["char_end"]))
    )


def _move_past_head(
    reranked: list[Any], moved: set[str], keep_top: int
) -> tuple[list[list[Any]], bool]:
    """Move every chunk in ``moved`` that sits inside the top ``keep_top`` to the slots just past it; scores stay by slot."""
    ids = [str(c) for c, _s in reranked]
    scores = [float(s) for _c, s in reranked]
    inside = [c for c in ids[:keep_top] if c in moved]
    if not inside:
        return [[c, s] for c, s in zip(ids, scores, strict=True)], False
    rest = [c for c in ids if c not in set(inside)]
    order = (
        rest[:keep_top] + inside + rest[keep_top:]
    )  # the head refills from below; the moved chunks land at 13+
    return [[c, s] for c, s in zip(order, scores, strict=True)], True


def _move_all_past(
    reranked: list[Any], moved: set[str], landing: int
) -> tuple[list[list[Any]], bool]:
    """Move EVERY chunk in ``moved`` — wherever it sits, inside the landing window or below it — to the slots starting at
    ``landing`` (their relative order kept); scores stay by slot. Moving only the in-window chunks (``_move_past_head``) would let
    the refill pull a relevant chunk from just below the window INTO the head (Fable seedfix r1 MAJOR-1)."""
    ids = [str(c) for c, _s in reranked]
    scores = [float(s) for _c, s in reranked]
    picked = [c for c in ids if c in moved]
    rest = [c for c in ids if c not in moved]
    order = rest[:landing] + picked + rest[landing:]
    return [[c, s] for c, s in zip(order, scores, strict=True)], order != ids


def seed_known_bad(
    rows: list[Mapping[str, Any]],
    pack: Mapping[str, Mapping[str, Any]],
    *,
    strata: list[str] | None,
    is_movable: Any,
    landing: Callable[[Mapping[str, Any]], int],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """The seeded KNOWN-BAD twin of ``seed_known_good`` (session 133, lane SEEDFIX; REPORT-ONLY in the reader — Fable seedfix
    r1 MAJOR-2: with every relevant chunk past the landing its primary nets are 0 by construction, so it can never be a
    criterion). For every governed MOVABLE question, EVERY chunk overlapping ANY relevant unit (``all_judged``, a superset of
    ``on_pair``) moves — from anywhere in the arm's rerank list — to the slots starting at ``landing(arm_record)`` (the reader
    passes max(12, |headN|)), in every arm. Because the moved chunks occupy slots >= landing and every refill comes from the
    non-relevant remainder, no head12 and no headN of a seeded question holds a relevant chunk (given the arm carries at least
    ``landing`` non-relevant chunks). Scores stay by slot; the wire
    (fusedN) is untouched; the inputs are never mutated. Counts-only record; ``moved_any_relevant`` counts questions whose order
    changed (a different class from the known-good's ``seeded``: the deepest on_pair-first unit inside the 12-passage head)."""
    out: list[dict[str, Any]] = []
    rec = {
        "governed": 0,
        "governed_movable": 0,
        "moved_any_relevant": 0,
        "movable_nothing_moved": 0,
    }
    for row in rows:
        r = copy.deepcopy(dict(row))
        out.append(r)
        if strata is not None and r.get("stratum") not in strata:
            continue
        rec["governed"] += 1
        u_arm = r["arms"].get("U")
        if u_arm is None or not is_movable(u_arm):
            continue
        rec["governed_movable"] += 1
        item = pack.get(str(r["qid"]))
        units = relevant_units(item) if item else []
        chunks = r["chunks"]
        moved = {c for c, meta in chunks.items() if any(_overlaps(meta, u) for u in units)}
        any_moved = False
        for arm in r["arms"].values():
            arm["reranked"], did = _move_all_past(arm["reranked"], moved, landing(arm))
            any_moved = any_moved or did
        rec["moved_any_relevant" if any_moved else "movable_nothing_moved"] += 1
    return out, rec


def seed_known_good(
    rows: list[Mapping[str, Any]],
    pack: Mapping[str, Mapping[str, Any]],
    *,
    strata: list[str] | None,
    keep_top: int,
    is_movable: Any,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """The seeded copy and a counts-only record (``seeded`` = questions in which a chunk MOVED, not effective gains: a relevant
    refill from rank 13 nets zero for that question). ``pack`` is the pack AFTER A1 (the grades the reading uses);
    ``is_movable`` is the reader's own predicate (passed in so this module never imports the reader)."""
    out: list[dict[str, Any]] = []
    rec = {"governed": 0, "governed_movable": 0, "seeded": 0, "movable_without_unit_in_head": 0}
    for row in rows:
        r = copy.deepcopy(dict(row))
        out.append(r)
        if strata is not None and r.get("stratum") not in strata:
            continue
        rec["governed"] += 1
        u_arm = r["arms"].get("U")
        if u_arm is None or not is_movable(u_arm):
            continue
        rec["governed_movable"] += 1
        item = pack.get(str(r["qid"]))
        units = (relevant_units(item, population="on_pair") or relevant_units(item)) if item else []
        head = [str(c) for c, _s in u_arm["reranked"][:keep_top]]
        chunks = r["chunks"]
        pick = None
        for pos in range(len(head) - 1, -1, -1):  # the DEEPEST relevant unit inside U's head
            hit = [u for u in units if _overlaps(chunks[head[pos]], u)]
            if hit:
                pick = hit[0]
                break
        if pick is None:
            rec["movable_without_unit_in_head"] += 1
            continue
        moved = {c for c, meta in chunks.items() if _overlaps(meta, pick)}
        any_moved = False
        for arm in r["arms"].values():
            arm["reranked"], did = _move_past_head(arm["reranked"], moved, keep_top)
            any_moved = any_moved or did
        rec["seeded"] += int(any_moved)
    return out, rec
