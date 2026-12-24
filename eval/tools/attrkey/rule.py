"""THE CONFIRMATION RULE'S NUMBERS, in one place (PLAN-ATTRNAMES-BUILD-r1.1 B1 to B3, S4; probe p21 of that plan).

Both the scorer (which applies the rule to labels) and the simulation (which says how often the rule passes and
fails) import THIS module, so the two cannot drift apart (the plan's review finding L6 was exactly such a drift).
The parameters are stated; every size is DERIVED from them by exact binomial arithmetic at import, never typed:

  :data:`TAIL_N`            388   the smallest two-step block at which a method wrong 1 time in 100 fails 95 times in
                                  100 when only 9 false links in 10 end up counted
  :data:`SHORT_TAIL_MIN`    332   the smallest full reading at which 0 counted still excludes 1 in 100
  :func:`head_claim_allow`        0 from 332, 1 from 526, 2 from 698 head accepts, all read
  :func:`guard_need`              34 of 40 planted "different" items; 68 of 80 once a top-up is read

Standard library only (the label kit may import it for the planted counts).
"""

from __future__ import annotations

from functools import cache
from math import ceil, comb

# ------------------------------------------------------------------------------------------------ the parameters
#: the false-link rate a PASS must exclude, and how surely (one-sided)
BAR, CONFIDENCE = 0.01, 0.95
#: the share of truly different pairs that end counted, which the sizes assume (plan B1: two rounds of reading)
CATCH_FLOOR = 0.90
#: a step's tail passes with at most this many counted pairs over both blocks; 0 in the first block passes at once
TAIL_ALLOW = 2
#: more counted pairs than TAIL_ALLOW anywhere FAIL: in the tail, and among the head rows (the backstop)
FAIL_AT = TAIL_ALLOW + 1
#: planted known-different / known-same items a step's block carries per language, and the observed catch below
#: which the step is NO READING
PLANTED_DIFFERENT_STEP, PLANTED_SAME_STEP, GUARD_FLOOR = 40, 10, 0.85
#: this many of a block's planted "same" items counted = NO READING (gross false alarms)
PLANTED_SAME_VOID = 2
#: the tuning round, per language (plan B2): FIT pairs, CHECK accepts a method, guard-check pairs, planted items
FIT_PAIRS, CHECK_PER_METHOD, GUARD_CHECK_PAIRS = 80, 40, 20
PLANTED_DIFFERENT_TUNE, PLANTED_SAME_TUNE = 15, 15
#: the pilot's synthetic lists per language (plan C3): known-good, and known-bad = same + different
PILOT_GOOD, PILOT_BAD_SAME, PILOT_BAD_DIFFERENT = 40, 30, 10
#: a method with this many counted pairs among its CHECK accepts is out of the language's chain (plan S4.2)
GROSS_CHECK_DROP = 2
#: this many noise events in a language's tuning round trip the owner's switch (plan B5)
NOISE_SWITCH_EVENTS = 2
#: the measured catch at or above which the card's C4 holds, and the planted items it is measured on (plan C4)
CATCH_CONDITION = 0.94
#: the d3 threshold grid of the fit, the margin added to the fitted value, and the fit's score bands (plan S4.1)
GRID = tuple(round(0.50 + 0.05 * i, 2) for i in range(10))
MARGIN = 0.05
FIT_BANDS = ((0.5, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 0.9), (0.9, 1.0001))

METHODS = ("M1", "M2", "M3", "M4")
#: a subset comes before its superset (plan S4.3 (i))
SUBSET_OF = {"M2": ("M1",), "M4": ("M1", "M3")}
#: which methods use the fitted d3 threshold, and which need the pack leg
USES_D3 = ("M1", "M2", "M4")
USES_PACK = ("M3", "M4")


# ------------------------------------------------------------------------------------------------ exact arithmetic
def pmf(n: int, k: int, p: float) -> float:
    return comb(n, k) * p**k * (1 - p) ** (n - k) if 0 <= k <= n else 0.0


def cdf(n: int, c: int, p: float) -> float:
    return sum(pmf(n, k, p) for k in range(min(c, n) + 1)) if c >= 0 else 0.0


def two_step(n1: int, n2: int, allow: int, q: float) -> tuple[float, float, float]:
    """(P(0 counted in the first block), P(a top-up is read AND the total stays within allow), P(top-up read))
    for a counted rate q."""
    zero, top_pass, top = pmf(n1, 0, q), 0.0, 0.0
    for x1 in range(1, allow + 1):
        w = pmf(n1, x1, q)
        top += w
        top_pass += w * cdf(n2, allow - x1, q)
    return zero, top_pass, top


def two_step_pass(n: int, allow: int, q: float) -> float:
    zero, top_pass, _ = two_step(n, n, allow, q)
    return zero + top_pass


#: the counted rate of a method that is exactly at the bar, at the catch floor
Q_AT_BAR = BAR * CATCH_FLOOR


@cache
def _tail_n() -> int:
    n = 1
    while two_step_pass(n, TAIL_ALLOW, Q_AT_BAR) > 1 - CONFIDENCE:
        n += 1
    return n


@cache
def head_claim_allow(n: int) -> int:
    """With n accepts ALL read, the largest counted number that still excludes the bar; -1 = no claim possible."""
    k = -1
    while cdf(n, k + 1, Q_AT_BAR) <= 1 - CONFIDENCE:
        k += 1
    return k


@cache
def _short_tail_min() -> int:
    n = 1
    while head_claim_allow(n) < 0:
        n += 1
    return n


def guard_need(planted_different: int) -> int:
    """The fewest planted "different" items that must end counted among that many, or the step is NO READING."""
    return ceil(GUARD_FLOOR * planted_different - 1e-9)


TAIL_N = _tail_n()
SHORT_TAIL_MIN = _short_tail_min()
#: a head stratum this large gets its own two-step reading instead of a full one
HEAD_TWO_STEP_MIN = 2 * TAIL_N

# ------------------------------------------------------------------------------------------------ the step rule
PASS, FAIL, NO_READING, PENDING, NOT_IN_CHAIN = (
    "PASS",
    "FAIL",
    "NO READING",
    "PENDING",
    "NOT IN CHAIN",
)
Planted = tuple[int, int, int, int]
"""(planted "different" items read, how many of them ended counted, planted "same" items read, how many of THEM
ended counted), pooled over the label files of one reading. The wording agreed with the label lane: "the first
reading carries at least 40 planted different and 10 planted same; a top-up reading at least 40 planted different
and no planted same (D-926)." Fewer than 10 planted same is refused on a step's FIRST reading only."""


def tail_blocks(n_tail: int) -> tuple[int, int]:
    """(pairs of the first tail reading, pairs of its top-up) for a method with that many HELD tail accepts."""
    if n_tail < SHORT_TAIL_MIN:
        return 0, 0
    if n_tail < TAIL_N:
        return n_tail, 0
    return TAIL_N, TAIL_N if n_tail >= 2 * TAIL_N else 0


def head_blocks(n_head: int) -> tuple[int, int]:
    """(head pairs read first, head pairs of a top-up): all of them, unless the head is large enough for its own
    two-step reading."""
    return (TAIL_N, TAIL_N) if n_head >= HEAD_TWO_STEP_MIN else (n_head, 0)


def step_verdict(  # noqa: PLR0911, PLR0912, PLR0913 - the rule is a list of cases, written as one
    *,
    n_tail: int,
    n_head: int,
    tail1: int | None,
    head1: int | None,
    planted1: Planted | None,
    tail2: int | None = None,
    head2: int | None = None,
    planted2: Planted | None = None,
) -> dict[str, object]:
    """ONE STEP'S VERDICT from counts alone (plan B1, B3). The only implementation of the rule: the scorer feeds
    it label counts, the simulation's test enumerates it.

    ``tail1`` / ``head1``: counted pairs among the first tail block and the head pairs read with it (None = not
    labelled yet). ``tail2`` / ``head2``: the same for a top-up. ``planted1`` / ``planted2``: the planted items
    of the first reading and of the top-up(s).

    Returns ``verdict`` (PASS, FAIL, NO READING, PENDING or NOT IN CHAIN), ``why``, ``need`` (what must be
    labelled next when PENDING) and ``head_claim`` (True / False, or None when no head claim is possible or it is
    not decided yet). A PASS covers the tail rows; the head rows only where ``head_claim`` is True.
    """

    def out(
        verdict: str, why: str, need: str | None = None, head_claim: bool | None = None
    ) -> dict[str, object]:
        return {"verdict": verdict, "why": why, "need": need, "head_claim": head_claim}

    if n_tail < SHORT_TAIL_MIN:
        return out(NOT_IN_CHAIN, f"fewer than {SHORT_TAIL_MIN} HELD tail accepts")
    first_tail, top_tail = tail_blocks(n_tail)
    first_head, _ = head_blocks(n_head)
    if tail1 is None or planted1 is None or (first_head and head1 is None):
        return out(PENDING, "the first reading is not labelled", need="first")
    n1, caught1, n_same1, same1 = planted1
    if n1 < PLANTED_DIFFERENT_STEP:
        return out(
            NO_READING, f"fewer than {PLANTED_DIFFERENT_STEP} planted different items were read"
        )
    if n_same1 < PLANTED_SAME_STEP:
        return out(NO_READING, f"fewer than {PLANTED_SAME_STEP} planted same items were read")
    if caught1 < guard_need(n1):
        return out(
            NO_READING,
            f"the labellers caught {caught1} of {n1} planted different items; {guard_need(n1)} needed",
        )
    if same1 >= PLANTED_SAME_VOID:
        return out(NO_READING, f"{same1} planted same items were counted")
    h1 = head1 or 0
    if tail1 >= FAIL_AT:
        return out(FAIL, f"{tail1} counted among the first {first_tail} tail accepts")
    if h1 >= FAIL_AT:
        return out(FAIL, f"{h1} counted among the head accepts read")
    need_tail2 = tail1 > 0 and first_tail == TAIL_N
    need_head2 = n_head >= HEAD_TWO_STEP_MIN and h1 > 0
    if tail1 > 0 and first_tail < TAIL_N:
        return out(
            NO_READING,
            f"{tail1} counted in a short tail of {first_tail}: the rule cannot be completed",
        )
    if need_tail2 and not top_tail:
        return out(
            NO_READING,
            f"{tail1} counted at {TAIL_N} and fewer than {TAIL_N} further HELD tail accepts",
        )
    if need_tail2 or need_head2:
        missing = (
            (need_tail2 and tail2 is None) or (need_head2 and head2 is None) or planted2 is None
        )
        if missing:
            return out(PENDING, "a top-up is not labelled", need="topup")
        assert planted2 is not None
        n2, caught2, _, same2 = planted2
        if n2 < PLANTED_DIFFERENT_STEP:
            return out(
                NO_READING,
                f"fewer than {PLANTED_DIFFERENT_STEP} planted different items in the top-up",
            )
        if caught1 + caught2 < guard_need(n1 + n2):
            return out(
                NO_READING,
                f"the labellers caught {caught1 + caught2} of {n1 + n2} planted different items; "
                f"{guard_need(n1 + n2)} needed",
            )
        if same1 + same2 >= PLANTED_SAME_VOID:
            return out(NO_READING, f"{same1 + same2} planted same items were counted")
    total_tail = tail1 + ((tail2 or 0) if need_tail2 else 0)
    total_head = h1 + ((head2 or 0) if need_head2 else 0)
    if total_tail > TAIL_ALLOW:
        return out(FAIL, f"{total_tail} counted over {2 * TAIL_N} tail accepts")
    if total_head >= FAIL_AT:
        return out(FAIL, f"{total_head} counted among the head accepts read")
    if n_head < SHORT_TAIL_MIN:
        claim = None
    elif n_head < HEAD_TWO_STEP_MIN:
        claim = h1 <= head_claim_allow(n_head)
    else:
        claim = total_head <= TAIL_ALLOW
    return out(PASS, f"{total_tail} counted in the tail reading", head_claim=claim)
