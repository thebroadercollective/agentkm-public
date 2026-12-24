"""SIZING by exact binomial (SENS.03 stage 1; FIX-PROPOSAL r0's binom_proto): for a RATE reading whose verdict
depends on the count of wrong units alone, the EXACT chance the rule prints each world's word at n independent units,
and the n floor. Always stage=sizing (independent units are an assumption; a clustered population needs its design
effect: ``--deff`` scales the floor, labelled approximate). The proof itself is simulated on the reading's exemplars.

The rule is the kit's own count function ``rule(k_wrong, n) -> word`` (``--rule path.py:function``, imported), or the
built-in bar rule: PASS iff k / n <= bar (``--direction low``: a wrong share) or k / n >= bar (``--direction high``: a
right share such as a precision), compared in exact fractions.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction

from sensproof.line import P_MIN


def binom_pmf(n: int, p: float) -> list[float]:
    """P(K = k) for k = 0..n (log-space, stable for n in the thousands)."""
    if p <= 0.0:
        return [1.0] + [0.0] * n
    if p >= 1.0:
        return [0.0] * n + [1.0]
    lp, lq = math.log(p), math.log1p(-p)
    out = []
    for k in range(n + 1):
        lc = math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)
        out.append(math.exp(lc + k * lp + (n - k) * lq))
    return out


def bar_rule(bar: float, direction: str) -> Callable[[int, int], str]:
    fb = Fraction(str(bar))
    if direction not in ("low", "high"):
        raise ValueError("direction is low (a wrong share) or high (a right share)")

    def rule(k: int, n: int) -> str:
        r = Fraction(k, n)
        ok = r <= fb if direction == "low" else r >= fb
        return "PASS" if ok else "FAIL"

    return rule


@dataclass
class Exact:
    n: int
    p_good: float
    p_bad: float

    @property
    def ok(self) -> bool:
        return self.p_good >= P_MIN and self.p_bad >= P_MIN


def at_n(
    n: int,
    good: float,
    bad: float,
    rule: Callable[[int, int], str],
    word_good: str = "PASS",
    word_bad: str = "FAIL",
) -> Exact:
    """Exact P(rule prints word_good | rate good) and P(rule prints word_bad | rate bad) at n units. K counts the units
    that carry the given rate's property (wrong units for --direction low, right units for --direction high) and the
    rule reads K / n."""
    words = [rule(k, n) for k in range(n + 1)]
    pg = sum(pr for pr, w in zip(binom_pmf(n, good), words, strict=True) if w == word_good)
    pb = sum(pr for pr, w in zip(binom_pmf(n, bad), words, strict=True) if w == word_bad)
    return Exact(n, min(1.0, pg), min(1.0, pb))


def n_floor(
    good: float,
    bad: float,
    rule: Callable[[int, int], str],
    n_max: int,
    word_good: str = "PASS",
    word_bad: str = "FAIL",
) -> tuple[int | None, int | None]:
    """(the smallest n <= n_max at which both worlds read right at >= 0.95; the smallest n from which EVERY n up to
    n_max does — a fixed bar's cut moves in steps, so the first can be followed by a failing n)."""
    first = None
    oks: list[bool] = []
    for n in range(1, n_max + 1):
        ok = at_n(n, good, bad, rule, word_good, word_bad).ok
        oks.append(ok)
        if ok and first is None:
            first = n
    stable = None
    for n in range(n_max, 0, -1):
        if not oks[n - 1]:
            break
        stable = n
    return first, stable


def sizing_line(
    case: str,
    good: float,
    bad: float,
    bar_text: str,
    rule_text: str,
    n: int | None,
    n_max: int,
    deff: float,
    rule: Callable[[int, int], str],
    word_good: str = "PASS",
    word_bad: str = "FAIL",
) -> str:
    parts = [
        f"SENSPROOF-SIZING case={case} form=RATE stage=sizing method=exact-binomial good={good:g} bad={bad:g}",
        f"bar={bar_text} rule={rule_text} words={word_good}/{word_bad}",
    ]
    if n is not None:
        e = at_n(n, good, bad, rule, word_good, word_bad)
        parts.append(
            f"n={n} P_good={e.p_good:.4f} P_bad={e.p_bad:.4f} at_n={'reads-both' if e.ok else 'FAILS'}"
        )
    first, stable = n_floor(good, bad, rule, n_max, word_good, word_bad)
    parts.append(
        f"n_floor={first if first is not None else f'>{n_max}'} "
        f"n_floor_stable={stable if stable is not None else f'>{n_max}'} n_max={n_max} deff={deff:g}"
    )
    if deff != 1.0 and stable is not None:
        parts.append(f"n_floor_stable_deff_approx={math.ceil(stable * deff)}")
    parts.append("verdict=SIZING-ONLY")
    return " ".join(parts)
