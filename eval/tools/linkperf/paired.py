"""Q-1, PAIRED DECISIONS (DESIGN-LINKPERF r2.1 5 Q-1, Q-2; owner R-147-295 S1-4 "each used only where it passes its quality
test"). ON A COPY at LINKQ's watermark: the candidate asking decides the frame's pairs through the plane itself
(km.graph.link.decide.ask: the same floors, swap and containment re-asks, thresholds); TODAY'S verdict is the frame's record
(a free frame: production already decided it). Optionally today's configuration decides them again too (``--today``), so
a difference the model's own drift makes is told apart from one the new asking makes.

THE READING, by cell x stratum x old verdict (words by sign and interval; no automatic threshold, R-146-46):
  merges lost      today SAME, candidate not SAME;          merges gained   today not SAME, candidate SAME;
  new DIFFERENTs   today not DIFFERENT, candidate DIFFERENT (a standing record);
  not heard        the candidate's answer was not heard (left open, never a verdict);
  confidence shift the first look's stated confidence, candidate minus today, where both looks took the same action.
THE UNITS for LINKQ's reader: every discordant pair and a seeded sample of concordant ones, as ids and cell (no text):
LINKQ's kit renders them blind in its own unit format with its controls."""

from __future__ import annotations

import dataclasses
import random
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from km.graph.link import decide as D
from km.graph.link.packs import LinkPack
from linkperf.frame import FramePair


def decide(
    llm: Any,
    packs: Sequence[tuple[FramePair, LinkPack]],
    serve: D.Serve,
    *,
    width: int,
    label: str,
    reverse: bool = False,
) -> list[dict[str, Any]]:
    """Each frame pair decided under ``serve`` (one plan round a cell and stratum, production's labels): no text.
    ``reverse``: the round's packs in the other order, so each pair is batched beside other pairs and in another place
    (Q-2: the same pair in two groupings and two orders must get one answer; :func:`invariance` reads it)."""
    groups: dict[tuple[str, str], list[tuple[FramePair, LinkPack]]] = defaultdict(list)
    for p, pack in packs:
        groups[(p.cell, p.stratum)].append((p, pack))
    out: list[dict[str, Any]] = []
    for _key, members in sorted(groups.items()):
        members.sort(
            key=lambda x: (x[1].left.facts.canonical_name, x[1].right.facts.canonical_name)
        )
        if reverse:
            members.reverse()
        asked = [dataclasses.replace(pk, item_id=f"p{i}") for i, (_p, pk) in enumerate(members)]
        calls = D.Calls(llm)
        answers = D.ask(calls, asked, serve, width=width)
        for (p, _pk), a in zip(members, answers, strict=True):
            first = [(x["answer"], x["confidence"]) for x in a.replicates.get("first") or []]
            out.append(
                {
                    "pair": p.key,
                    "entity_a": p.entity_a,
                    "entity_b": p.entity_b,
                    "cell": p.cell,
                    "stratum": p.stratum,
                    "old": p.verdict,
                    "old_first": [list(x) for x in p.first],
                    label: a.verdict,
                    f"{label}_first": [list(x) for x in first],
                    f"{label}_override": a.replicates.get("override"),
                    f"{label}_scoring_sha": serve.scoring_sha,
                }
            )
    return out


def _shift(old: Sequence[Sequence[Any]], new: Sequence[Sequence[Any]]) -> float | None:
    if not old or not new or old[0][0] != new[0][0]:
        return None
    if old[0][1] is None or new[0][1] is None:
        return None
    return float(new[0][1]) - float(old[0][1])


def summarize(rows: Sequence[Mapping[str, Any]], *, label: str = "candidate") -> dict[str, Any]:
    """The reading by cell x stratum x old verdict (counts and the mean confidence shift)."""
    acc: dict[str, Counter[str]] = defaultdict(Counter)
    shifts: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        key = f"{r['cell']}/{r['stratum']}/{r['old']}"
        new = r.get(label)
        k = acc[key]
        k["pairs"] += 1
        if new is None:
            k["not_heard"] += 1
            continue
        k["heard"] += 1
        k["concordant" if new == r["old"] else "discordant"] += 1
        if r["old"] == "same" and new != "same":
            k["merges_lost"] += 1
        if r["old"] != "same" and new == "same":
            k["merges_gained"] += 1
        if r["old"] != "different" and new == "different":
            k["new_different"] += 1
        s = _shift(r.get("old_first") or [], r.get(f"{label}_first") or [])
        if s is not None:
            shifts[key].append(s)
    return {
        key: {
            **dict(k),
            "confidence_shift_mean": None
            if not shifts[key]
            else sum(shifts[key]) / len(shifts[key]),
            "confidence_shift_n": len(shifts[key]),
        }
        for key, k in sorted(acc.items())
    }


#: The bars every threshold reads: merge/reject 0.90, and the 0.97 notch stage 2's re-check bar would sit on.
BARS = (0.90, 0.97)


def notches(rows: Sequence[Mapping[str, Any]], *, label: str = "candidate") -> dict[str, Any]:
    """REVIEW-FABLE-PROMPTS-r1 G1: BY CELL x LOOK, the count of each stated (action, confidence) today and under the
    candidate, and the pairs whose stated confidence crosses 0.90 and 0.97 each way (a mean cannot show coarsening:
    0.85 written as 0.9 crosses the merge bar upward). Report-only."""
    acc: dict[str, Counter[str]] = defaultdict(Counter)
    for r in rows:
        old, new = r.get("old_first") or [], r.get(f"{label}_first") or []
        for look in range(max(len(old), len(new))):
            k = acc[f"{r['cell']}/look{look + 1}"]
            o = old[look] if look < len(old) else None
            n = new[look] if look < len(new) else None
            if o and o[1] is not None:
                k[f"today.{o[0]}@{float(o[1]):.2f}"] += 1
            if n and n[1] is not None:
                k[f"{label}.{n[0]}@{float(n[1]):.2f}"] += 1
            if o and n and o[1] is not None and n[1] is not None:
                for bar in BARS:
                    if float(o[1]) < bar <= float(n[1]):
                        k[f"up_{bar:.2f}.{n[0]}"] += 1
                    elif float(n[1]) < bar <= float(o[1]):
                        k[f"down_{bar:.2f}.{n[0]}"] += 1
    return {key: dict(sorted(v.items())) for key, v in sorted(acc.items())}


def invariance(
    one: Sequence[Mapping[str, Any]], two: Sequence[Mapping[str, Any]], *, label: str = "candidate"
) -> dict[str, Any]:
    """Q-2: the same pairs decided in two groupings and orders; every pair answered differently, by cell (ids only)."""
    by = {r["pair"]: r for r in two}
    acc: dict[str, Counter[str]] = defaultdict(Counter)
    differ = []
    for r in one:
        other = by.get(r["pair"])
        if other is None:
            continue
        k = acc[str(r["cell"])]
        k["pairs"] += 1
        if r.get(label) != other.get(label):
            k["answered_differently"] += 1
            differ.append(
                {"pair": r["pair"], "cell": r["cell"], "one": r.get(label), "two": other.get(label)}
            )
    return {"by_cell": {c: dict(k) for c, k in sorted(acc.items())}, "pairs": differ}


def units(
    rows: Sequence[Mapping[str, Any]], *, concordant: int, seed: str, label: str = "candidate"
) -> list[dict[str, Any]]:
    """Every discordant pair and ``concordant`` concordant ones a cell (seeded), ids and cell only, shuffled so no reader
    order says which is which."""
    rng = random.Random(seed)
    disc = [r for r in rows if r.get(label) is not None and r.get(label) != r["old"]]
    conc_by_cell: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for r in rows:
        if r.get(label) == r["old"]:
            conc_by_cell[r["cell"]].append(r)
    picked = list(disc)
    for cell in sorted(conc_by_cell):
        pool = sorted(conc_by_cell[cell], key=lambda r: r["pair"])
        picked += rng.sample(pool, min(concordant, len(pool)))
    out = [
        {"pair": r["pair"], "entity_a": r["entity_a"], "entity_b": r["entity_b"], "cell": r["cell"]}
        for r in picked
    ]
    rng.shuffle(out)
    return out
