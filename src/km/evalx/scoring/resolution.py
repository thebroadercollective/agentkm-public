"""Resolution-suite scorer (Wave 1, Task 6).

Pure function over gold :class:`~km.evalx.goldset.ResolutionPair` items and
predictions keyed by gold item id (``"merge"`` or ``"split"``).

Metric definitions (plan, normative; addendum M7):

- ``false_merge_rate`` = #(pred=merge AND label=different) / #(label=different)
- ``false_split_rate`` = #(pred=split AND label=same) / #(label=same)
- Reported per stratum (``{"trap": ..., "language_pair": ...}``) and overall.
- Zero denominator -> the metric is omitted; counts live in ``details``.
- Missing prediction = scored as wrong, never skipped: a pair whose prediction
  is absent (or not a recognised decision) counts as the incorrect decision
  for its gold label.
"""

from __future__ import annotations

from km.evalx.goldset import ResolutionPair
from km.evalx.scoring import StratumResult, SuiteScores

__all__ = ["score_resolution"]

_DECISIONS = ("merge", "split")


def _tally(pairs: list[ResolutionPair], preds: dict[str, str]) -> dict[str, int]:
    """Count label denominators, errors, and missing predictions for `pairs`."""
    counts = {
        "same": 0,
        "different": 0,
        "false_merges": 0,
        "false_splits": 0,
        "missing": 0,
    }
    for pair in pairs:
        counts[pair.label] += 1
        pred = preds.get(pair.id)
        if pred not in _DECISIONS:
            # Missing (or unrecognised) prediction = scored as wrong.
            counts["missing"] += 1
            pred = "split" if pair.label == "same" else "merge"
        if pred == "merge" and pair.label == "different":
            counts["false_merges"] += 1
        elif pred == "split" and pair.label == "same":
            counts["false_splits"] += 1
    return counts


def _metrics(counts: dict[str, int]) -> dict[str, float]:
    """Error rates from tallied counts; zero-denominator metrics omitted."""
    metrics: dict[str, float] = {}
    if counts["different"] > 0:
        metrics["false_merge_rate"] = counts["false_merges"] / counts["different"]
    if counts["same"] > 0:
        metrics["false_split_rate"] = counts["false_splits"] / counts["same"]
    return metrics


def score_resolution(gold: list[ResolutionPair], preds: dict[str, str]) -> SuiteScores:
    """Score merge/split decisions against gold resolution pairs.

    ``preds`` maps gold pair id -> ``"merge"`` | ``"split"``. Pairs without a
    prediction (or with an unrecognised value) are scored as the wrong
    decision for their label and counted in ``details["counts"]["missing"]``.
    """
    by_stratum: dict[tuple[str, str], list[ResolutionPair]] = {}
    for pair in gold:
        by_stratum.setdefault((pair.trap, pair.language_pair), []).append(pair)

    strata: list[StratumResult] = []
    for trap, language_pair in sorted(by_stratum):
        counts = _tally(by_stratum[(trap, language_pair)], preds)
        strata.append(
            StratumResult(
                stratum={"trap": trap, "language_pair": language_pair},
                metrics=_metrics(counts),
                details={"counts": counts},
            )
        )

    overall = _tally(gold, preds)
    return SuiteScores(suite="resolution", metrics=_metrics(overall), strata=strata)
