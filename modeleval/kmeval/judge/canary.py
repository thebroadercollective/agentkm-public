"""Judge-canary reliability (DESIGN §7.3).

A judge is reliable iff the Wilson 95% lower bound of its accuracy over the canaries it judged is >= 0.85 AND
it judged enough of them (:func:`enough_answered`). A canary without a judgement (refused, cut off, schema
failed) is neither right nor wrong: it is left out of the accuracy, which alone would let a judge that
refuses many read reliable on the rest.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from kmeval.judge.client import JudgeResult
from kmeval.packs import JudgeCanary
from kmeval.stats import wilson

log = logging.getLogger(__name__)

RELIABLE_LOWER_BOUND = 0.85
#: Percent of ALL canaries that must be judged: a judge that leaves out more than one in ten of these plain
#: texts leaves out real units too, and the accuracy on the rest says nothing about them.
MIN_ANSWERED_PCT = 90
#: Percent of EACH planted-defect kind that must be judged: one it mostly leaves out is not measured.
MIN_KIND_ANSWERED_PCT = 50

#: ``{planted-defect kind: (canaries without a judgement, canaries of the kind)}``
Unanswered = Mapping[str, tuple[int, int]]


def unanswered_by_kind(
    canaries: Sequence[JudgeCanary], results: Sequence[JudgeResult[Any]]
) -> dict[str, tuple[int, int]]:
    """Per planted-defect kind, how many canaries got no judgement, of how many (every kind is listed)."""
    out: dict[str, tuple[int, int]] = {}
    for c, r in zip(canaries, results, strict=True):
        missing, n = out.get(c.defect, (0, 0))
        out[c.defect] = (missing + int(r.not_judged), n + 1)
    return out


def short_kinds(unanswered: Unanswered) -> list[str]:
    """The kinds of which less than :data:`MIN_KIND_ANSWERED_PCT` percent was judged."""
    return sorted(k for k, (m, n) in unanswered.items() if 100 * (n - m) < MIN_KIND_ANSWERED_PCT * n)


def enough_answered(unanswered: Unanswered) -> bool:
    """The answered-share rule, over all canaries and over each kind (integers: exactly 90 % passes)."""
    n = sum(t for _, t in unanswered.values())
    judged = n - sum(m for m, _ in unanswered.values())
    return n > 0 and 100 * judged >= MIN_ANSWERED_PCT * n and not short_kinds(unanswered)


def is_reliable(n: int, lo: float | None, unanswered: Unanswered | None) -> bool:
    """THE reliability rule, for a fresh scoring and for a stored one. ``unanswered`` None = not counted (a
    scoring stored before the count existed: its unanswered canaries count as wrong in its accuracy)."""
    if n <= 0 or lo is None or lo < RELIABLE_LOWER_BOUND:
        return False
    return unanswered is None or enough_answered(unanswered)


def judge_canary_accuracy(
    results: Iterable[bool], unanswered: Unanswered | None = None
) -> tuple[float, float, float, int, bool]:
    """``(acc, wilson_lo, wilson_hi, n, reliable)`` over per-canary correctness flags of the JUDGED canaries.

    With no canary at all the judge is NOT reliable (``(0.0, 0.0, 0.0, 0, False)``): an unmeasured
    judge never backs a comparison.
    """
    flags = [bool(r) for r in results]
    n = len(flags)
    if n == 0:
        return 0.0, 0.0, 0.0, 0, False
    k = sum(flags)
    lo, hi = wilson(k, n)
    return k / n, lo, hi, n, is_reliable(n, lo, unanswered)


def warn_unjudged(suite: str, results: Sequence[JudgeResult[Any]]) -> None:
    """Name the canaries the judge gave no judgement on (they are not in the accuracy or its ``n``)."""
    kinds = Counter(r.error_kind for r in results if r.not_judged)
    if kinds:
        log.warning(
            "judge canaries (%s): %d of %d gave no judgement and are not counted: %s",
            suite,
            kinds.total(),
            len(results),
            ", ".join(f"{k}={n}" for k, n in sorted(kinds.items(), key=str)),
        )
