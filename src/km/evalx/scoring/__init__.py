"""Shared scoring contracts for the km-eval harness (Wave 1, Task 2).

``StratumResult`` and ``SuiteScores`` are defined ONCE here per the Wave-1
plan's fixed interfaces; scorer modules (``scoring/{extraction,resolution,
contradiction,retrieval,task,ocr}.py``, Tasks 5-10) import them from this
package and MUST NOT redefine them. Scorers are pure functions over gold
items + predictions keyed by gold item id.
"""

from __future__ import annotations

from pydantic import BaseModel

__all__ = ["StratumResult", "SuiteScores"]


class StratumResult(BaseModel):
    """Metrics for one stratum of a suite (stratum shapes pinned per suite)."""

    stratum: dict[str, str]
    metrics: dict[str, float]
    details: dict = {}  # confusion matrices, counts


class SuiteScores(BaseModel):
    """A suite's scored result: suite-level aggregate metrics + per-stratum results."""

    suite: str
    metrics: dict[str, float]  # suite-level aggregates
    strata: list[StratumResult]
    #: Suite-level counts/diagnostics that are NOT metrics — the deliberate twin of
    #: :attr:`StratumResult.details` (OI-387 needs the vacuous/scored split of a macro's
    #: denominator at suite level, and a denominator is not a score). Typed narrower than
    #: its stratum twin on purpose (Fable r1 finding 9): everything written here is a scalar
    #: count, and keeping it scalar is what lets a reader recompute a denominator from the
    #: report JSON without decoding a nested shape.
    details: dict[str, int | float | str] = {}
