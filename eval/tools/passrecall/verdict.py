"""The whole verdict rule of the OI-793 reading, and the cluster bootstrap behind P(same verdict).

The decision reads TWO numbers over the DECISION chunks, both replicates pooled, at the production stop: ``R_stop``
by the assertion leg (one assertion per fact, wide spans one island per fact since r3) and ``R_stop`` by the island leg (one span island per fact; ``match``).
Each is compared with its OWN bar, frozen by the zero-cost calibration from the same stored run by the same count:

    bar = r_bad + recovery_fraction x (ceiling - r_bad)

``r_bad`` is the stored incumbent extraction's recall after TWO passes — the level registry row OI-793 was filed on —
measured by this same scorer on the same chunks. ``ceiling`` is what the count reads when every gold key fact is
quoted by its own claim (computed on the pack by the calibration; 1 when no two anchors are the same text).

**PASS needs BOTH legs at or above their bars**: production's own pass cap recovers at least the registered share of
the key facts the two-pass extraction missed, and it does so by claiming text it had not claimed, not only by
re-keying text it had (review r1, finding M1). Anything else that can be read is a FAIL, the direction that
schedules the prompt A/B. NO READING is reserved for a run that cannot be read (a void); a recall that falls short
is a FAIL, never a NO READING.
"""

from __future__ import annotations

import random
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any

from passrecall.score import ChunkRow

__all__ = [
    "BASE_PASS",
    "CALIBRATION_SCHEMA",
    "NARROW_BRANCHES",
    "RECOVERY_FRACTION",
    "Bars",
    "bar_value",
    "bootstrap_p_same",
    "decide",
    "decide_both",
    "decide_rule",
    "recovery",
    "stop_recall",
]

#: The registered share of the MISSED key facts production's pass cap must recover for a PASS. A card parameter.
#: Set where the lead put the reachable level: a reading of 0.747 against 0.505 is 49 % of the missed facts.
RECOVERY_FRACTION = 0.5
#: The calibration document schema a reading accepts bars from. v4 = card revision r3 (the assertion leg credits wide
#: spans by span island); bars frozen under v3 were frozen by the pre-r3 leg and are refused.
CALIBRATION_SCHEMA = "passrecall-calibration-v5"
#: v5 (card r3b, review finding m1): the calibration also freezes the count WITHOUT wide spans (``bar_narrow``) and the
#: branch it takes (card section 2, "Without wide spans"): ``gating`` when the synthesized known-good reaches
#: bar_narrow by that count (a PASS then also needs R_stop_narrow >= bar_narrow), else ``report-only``.
NARROW_BRANCHES: tuple[str, ...] = ("gating", "report-only")
#: The pass whose cumulative recall is the reference level (the cap the lead was read under).
BASE_PASS = 2


def bar_value(r_bad: float, fraction: float = RECOVERY_FRACTION, *, ceiling: float = 1.0) -> float:
    """The bar: the reference level plus the registered share of what it missed, up to ``ceiling``."""
    if not (0.0 < fraction <= 1.0):
        raise ValueError(f"the recovery fraction must be in (0, 1], got {fraction}")
    if r_bad >= ceiling:
        raise ValueError(
            f"the reference level {r_bad:.4f} is already at the ceiling {ceiling:.4f}: nothing is missed, no bar"
        )
    return r_bad + fraction * (ceiling - r_bad)


def recovery(r: float | None, r_bad: float, ceiling: float = 1.0) -> float | None:
    """The share of the reference level's misses that ``r`` recovers (negative when ``r`` is below the reference)."""
    if r is None or ceiling <= r_bad:
        return None
    return (r - r_bad) / (ceiling - r_bad)


@dataclass(frozen=True)
class Bars:
    """What the calibration freezes and the reading reads back."""

    pack_sha256: str
    theta: float
    recovery_fraction: float
    max_pass: int
    base_pass: int
    decision_chunks: tuple[str, ...]
    r_bad: float
    ceiling: float
    bar: float
    r_bad_islands: float
    ceiling_islands: float
    bar_islands: float
    r_bad_narrow: float
    ceiling_narrow: float
    bar_narrow: float
    narrow_branch: str
    calibration_sha256: str = ""

    @classmethod
    def from_calibration(cls, doc: dict[str, Any], *, sha256: str = "") -> Bars:
        if doc.get("schema") != CALIBRATION_SCHEMA:
            raise ValueError(
                f"the calibration's schema is {doc.get('schema')!r}, not {CALIBRATION_SCHEMA!r}: its bars were "
                "frozen under another scorer rule"
            )
        if not doc.get("bars_usable"):
            raise ValueError(
                "the calibration's bars are not usable: "
                + str(doc.get("usable_why") or "no reason recorded")
            )
        b = doc["bars"]
        absent = [
            k
            for k in ("r_bad_narrow", "ceiling_narrow", "bar_narrow", "narrow_branch")
            if b.get(k) is None
        ]
        if absent:
            raise ValueError(
                "the calibration does not freeze the count without wide spans and its branch "
                f"(missing {', '.join(absent)}): it is not a calibration of record (card section 2)"
            )
        if b["narrow_branch"] not in NARROW_BRANCHES:
            raise ValueError(
                f"the calibration's narrow branch {b['narrow_branch']!r} is not one of {NARROW_BRANCHES}"
            )
        bars = cls(
            pack_sha256=str(doc["pack_sha256"]),
            theta=float(b["theta"]),
            recovery_fraction=float(b["recovery_fraction"]),
            max_pass=int(b["max_pass"]),
            base_pass=int(b["base_pass"]),
            decision_chunks=tuple(str(c) for c in b["decision_chunks"]),
            r_bad=float(b["r_bad"]),
            ceiling=float(b["ceiling"]),
            bar=float(b["bar"]),
            r_bad_islands=float(b["r_bad_islands"]),
            ceiling_islands=float(b["ceiling_islands"]),
            bar_islands=float(b["bar_islands"]),
            r_bad_narrow=float(b["r_bad_narrow"]),
            ceiling_narrow=float(b["ceiling_narrow"]),
            bar_narrow=float(b["bar_narrow"]),
            narrow_branch=str(b["narrow_branch"]),
            calibration_sha256=sha256,
        )
        for leg, r_bad, ceiling, bar in (
            ("assertion", bars.r_bad, bars.ceiling, bars.bar),
            ("island", bars.r_bad_islands, bars.ceiling_islands, bars.bar_islands),
            ("narrow", bars.r_bad_narrow, bars.ceiling_narrow, bars.bar_narrow),
        ):
            if abs(bar - bar_value(r_bad, bars.recovery_fraction, ceiling=ceiling)) > 1e-12:
                raise ValueError(
                    f"the calibration's {leg}-leg bar is not the registered share of its own reference level"
                )
        if not bars.decision_chunks:
            raise ValueError("the calibration names no decision chunk")
        return bars


def stop_recall(
    rows: Sequence[ChunkRow],
    decision_chunks: Collection[str] | None,
    *,
    islands: bool = False,
    narrow: bool = False,
) -> tuple[int, int, float | None]:
    """``(facts covered at the stop, facts, recall)`` pooled over every row of the decision chunks (all replicates),
    by the assertion leg, by the island leg with ``islands=True``, or by the count without wide spans with
    ``narrow=True``.

    The stop is the last pass index: the per-pass counts are cumulative and flat after an extraction stopped."""
    sel = [r for r in rows if decision_chunks is None or r.chunk_id in decision_chunks]
    facts = sum(r.n_facts for r in sel)
    if islands and narrow:
        raise ValueError("choose one count: islands or narrow")
    got = sum(
        (r.matched_islands if islands else r.matched_narrow if narrow else r.matched)[-1]
        for r in sel
    )
    return got, facts, (got / facts if facts else None)


def decide(r_stop: float | None, bar: float, voids: Sequence[str]) -> str:
    """ONE leg against its bar: ``NO READING`` on any void or an unreadable recall; else ``PASS`` iff
    ``r_stop >= bar``. The verdict of a reading is :func:`decide_both`."""
    if voids or r_stop is None:
        return "NO READING"
    return "PASS" if r_stop >= bar else "FAIL"


def decide_both(
    r_stop: float | None,
    bar: float,
    r_stop_islands: float | None,
    bar_islands: float,
    voids: Sequence[str],
) -> str:
    """The verdict: ``NO READING`` on any void or an unreadable leg; ``PASS`` iff BOTH legs are at or above their
    own bars; otherwise ``FAIL``."""
    legs = (decide(r_stop, bar, voids), decide(r_stop_islands, bar_islands, voids))
    if "NO READING" in legs:
        return "NO READING"
    return "PASS" if legs == ("PASS", "PASS") else "FAIL"


def decide_rule(
    r_stop: float | None,
    bar: float,
    r_stop_islands: float | None,
    bar_islands: float,
    r_stop_narrow: float | None,
    bar_narrow: float,
    narrow_branch: str,
    voids: Sequence[str],
) -> str:
    """The WHOLE verdict rule (card section 2): :func:`decide_both`, and on the ``gating`` branch a PASS also needs
    the count without wide spans at or above ``bar_narrow``; on ``report-only`` that count never moves the verdict."""
    if narrow_branch not in NARROW_BRANCHES:
        raise ValueError(f"unknown narrow branch {narrow_branch!r}")
    both = decide_both(r_stop, bar, r_stop_islands, bar_islands, voids)
    if both != "PASS" or narrow_branch == "report-only":
        return both
    narrow = decide(r_stop_narrow, bar_narrow, voids)
    return "NO READING" if narrow == "NO READING" else narrow


def bootstrap_p_same(
    rows: Sequence[ChunkRow],
    decision_chunks: Collection[str] | None,
    bar: float,
    expect: str,
    *,
    bar_islands: float | None = None,
    bar_narrow: float | None = None,
    n_boot: int = 2000,
    seed: int = 793,
) -> float:
    """P(the rule returns ``expect``) when the ITEMS of ``rows`` are resampled with replacement (seeded).

    With ``bar_islands`` the WHOLE rule is resampled (both legs, :func:`decide_both`); without it, the assertion leg
    alone; with ``bar_narrow`` as well (the gating branch) the count without wide spans is the third condition.
    Items are the clusters (one frozen production batch: its chunks are correlated). An unreadable resample
    counts as a different verdict."""
    sel = [r for r in rows if decision_chunks is None or r.chunk_id in decision_chunks]
    by_item: dict[str, tuple[int, int, int, int]] = {}
    for r in sel:
        got, isl, nar, facts = by_item.get(r.item_id, (0, 0, 0, 0))
        by_item[r.item_id] = (
            got + r.matched[-1],
            isl + r.matched_islands[-1],
            nar + r.matched_narrow[-1],
            facts + r.n_facts,
        )
    items = sorted(by_item)
    if not items or n_boot < 1:
        return 0.0
    rng = random.Random(seed)
    same = 0
    for _ in range(n_boot):
        got = isl = nar = facts = 0
        for _ in items:
            g, i, n, f = by_item[items[rng.randrange(len(items))]]
            got += g
            isl += i
            nar += n
            facts += f
        r = got / facts if facts else None
        if bar_islands is None:
            verdict = decide(r, bar, [])
        elif bar_narrow is None:
            verdict = decide_both(r, bar, isl / facts if facts else None, bar_islands, [])
        else:
            verdict = decide_rule(
                r,
                bar,
                isl / facts if facts else None,
                bar_islands,
                nar / facts if facts else None,
                bar_narrow,
                "gating",
                [],
            )
        if verdict == expect:
            same += 1
    return same / n_boot
