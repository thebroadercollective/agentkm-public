"""Adjudication utility (DESIGN §5.3): the raw per-pair value the headline bootstrap runs on.

+1 for a correct merge or reject, 0 for an abstain, -3 for a wrong reject (a true duplicate rejected:
irreversible), -10 for a false merge. ``unsure`` gold scores 0 whatever the verdict. The weights are
owner question 2 (asked at P4 exit), so they are a parameter with these defaults.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Decision = Literal["merge", "reject", "abstain"]
Gold = Literal["accept", "reject", "unsure"]


@dataclass(frozen=True)
class UtilityWeights:
    correct: float = 1.0
    abstain: float = 0.0
    wrong_reject: float = -3.0
    false_merge: float = -10.0


DEFAULT_WEIGHTS = UtilityWeights()


def utility(decision: Decision, gold: Gold, weights: UtilityWeights = DEFAULT_WEIGHTS) -> float:
    """The per-pair utility of one final decision against its gold label (pure)."""
    if gold == "unsure":
        return 0.0
    if decision == "abstain":
        return weights.abstain
    if decision == "merge":
        return weights.correct if gold == "accept" else weights.false_merge
    if decision == "reject":
        return weights.correct if gold == "reject" else weights.wrong_reject
    raise ValueError(f"unknown decision {decision!r}")
