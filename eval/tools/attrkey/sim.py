"""How often the confirmation rule passes, fails and gives no reading: exact arithmetic over :mod:`attrkey.rule`.

This is the plan's probe p21 as an importable module (PLAN-ATTRNAMES-BUILD-r1.1; the probe's printed figures are
pinned as literals in tests/unit/eval_tools/attrkey/test_rule_sim.py). The card of step 8 runs :func:`step` with
the rates the pilot and the tuning round measure. No model, no database, no randomness.

A pair is COUNTED when its final label is "different" or it is still undecided after the panel. With p = the
method's true false-link rate, c = the chance a truly different pair ends counted (the catch), a = the chance a
truly same pair ends counted (a false alarm), u = the chance any pair stays undecided:
    q = p * (c + (1 - c) * u) + (1 - p) * (a + (1 - a) * u)
The planted guard is SEQUENTIAL, as the rule is written: the first block's planted items are checked first; only
when a top-up is read is the second block added and the guard pooled. Planted counts, head counts and tail counts
are treated as independent.

ONE DIFFERENCE FROM p21, in the split between FAIL and NO READING only: p21 counted a top-up's pooled guard even
when the head rows read with the first block had already failed the step. The rule stops there (3 counted head
pairs FAIL the step), so with 150 head rows read a 1-in-100 method at a catch of 0.90 is FAILED 0.8575 of the
time (p21: 0.856) and gets NO READING 0.105 (p21: 0.106). P(PASS) is the same in every row, and with no head rows read
every figure is p21's. The planted "same" items' void is not modelled (labellers who never false-alarm on them).
"""

from __future__ import annotations

from collections.abc import Callable

from attrkey import rule as R


def counted_rate(p: float, c: float, a: float = 0.0, u: float = 0.0) -> float:
    return p * (c + (1 - c) * u) + (1 - p) * (a + (1 - a) * u)


def guard(k: int, catch: float) -> tuple[float, float]:
    """(P(the first block's guard holds), P(it holds AND the pooled guard over two blocks holds))."""
    n1, n2 = R.guard_need(k), R.guard_need(2 * k)
    g1 = 1 - R.cdf(k, n1 - 1, catch)
    g12 = sum(R.pmf(k, c1, catch) * (1 - R.cdf(k, n2 - c1 - 1, catch)) for c1 in range(n1, k + 1))
    return g1, g12


def step(  # noqa: PLR0913 - the rule's inputs are the point
    p: float,
    catch: float,
    false_alarm: float = 0.0,
    undecided: float = 0.0,
    *,
    head: int = 0,
    planted_catch: float | None = None,
) -> dict[str, float]:
    """One step's outcome probabilities. ``catch`` is the catch on REAL false links; the guard sees
    ``planted_catch`` (default: the same). ``head`` = head accepts read in full (0 = none)."""
    if head >= R.HEAD_TWO_STEP_MIN:
        raise ValueError(
            "the simulation covers a head stratum read in full, not its own two-step reading"
        )
    n = R.TAIL_N
    q = counted_rate(p, catch, false_alarm, undecided)
    zero, top_pass, top = R.two_step(n, n, R.TAIL_ALLOW, q)
    g1, g12 = guard(R.PLANTED_DIFFERENT_STEP, catch if planted_catch is None else planted_catch)
    head_ok = R.cdf(head, R.FAIL_AT - 1, q) if head else 1.0
    p_pass = head_ok * (g1 * zero + g12 * top_pass)
    # a top-up is read only when the head rows have not already failed the step (rule.step_verdict)
    void = (1 - g1) + (g1 - g12) * top * head_ok
    return {"q": q, "PASS": p_pass, "NO_READING": void, "FAIL": 1 - void - p_pass, "TOPUP": top}


def short_tail_pass(n: int, q: float) -> float:
    """P(PASS) of the short-tail rule: n accepts all read, 0 counted (the guard not included)."""
    return R.pmf(n, 0, q)


def tolerated(pass_fn: Callable[[float], float], level: float = 0.95) -> float:
    """The largest counted rate at which ``pass_fn`` still passes ``level`` of the time (bisection)."""
    lo, hi = 0.0, 0.02
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if pass_fn(mid) >= level else (lo, mid)
    return lo


def noise_switch_trips(units: int, event_rate: float) -> float:
    """P(the tuning round's noise switch trips) with that many units and that chance of a noise event a unit."""
    return 1 - R.cdf(units, R.NOISE_SWITCH_EVENTS - 1, event_rate)


def gross_check_drops(n: int, rate: float) -> float:
    """P(a method with that counted rate is dropped by the gross check on n CHECK accepts)."""
    return 1 - R.cdf(n, R.GROSS_CHECK_DROP - 1, rate)


def catch_lower_bound(n: int, missed: int, level: float = 0.95) -> float:
    """The exact one-sided lower bound of the catch when ``missed`` of n planted "different" items were missed."""
    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if (1 - R.cdf(n, n - missed - 1, mid)) < 1 - level else (lo, mid)
    return lo
