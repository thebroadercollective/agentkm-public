"""Contradiction-suite scorer (Wave 1, Task 7).

Pure function over gold :class:`~km.evalx.goldset.ContradictionPair` items and
predictions keyed by gold item id (a tension-type value or ``"none"``).

Metric definitions (plan, normative; addendum M7):

- Confusion over all 7 classes (6 tension types + ``"none"``): ``"none"`` is a
  first-class class, not an absence marker.
- ``per_type_accuracy`` = MIN over gold classes that carry at least
  :data:`PER_TYPE_MIN_SAMPLE` gold pairs, of that class's accuracy
  (correct/total) — the M7 gate metric (per-type accuracy >= 0.8).
  **OI-6 amendment (Wave 4, Task 14):** the per-class gate applies ONLY to
  classes with n >= 5 gold pairs; thinner classes are report-only (their
  accuracy is still recorded per stratum, marked ``"n<5: report-only"``, but
  never drives the gate). When NO present class reaches the floor the metric is
  OMITTED entirely (the suite gate is skipped — thin synthetic gold cannot gate
  a per-type floor; Wave 6b real-corpus gold regrows thin classes to >= 10).
  Classes with no gold items are ignored, as before.
- ``accuracy`` = overall fraction correct.
- Missing prediction = scored as wrong, never skipped (recorded in the
  confusion matrix under the pred key ``""``); out-of-vocabulary prediction
  strings are wrong and recorded under their own key.
- Stratum shape: ``{"expected": <class>, "cross_language": "true"|"false"}``,
  ordered by (:data:`CLASSES` order, ``"false"`` before ``"true"``).

The pinned :class:`~km.evalx.scoring.SuiteScores` model carries no suite-level
``details`` field, so (matching the resolution scorer's precedent) confusion
matrices live in each :class:`~km.evalx.scoring.StratumResult`'s ``details``
with full 7-gold-class rows — strata partition the gold, so summing the
per-stratum matrices reconstructs the suite-level matrix exactly. The full
FR-E1 matrix is also available directly via :func:`confusion_matrix`.
"""

from __future__ import annotations

from km.claims.modality_matrix import TENSION_TYPES
from km.evalx.goldset import ContradictionPair
from km.evalx.scoring import StratumResult, SuiteScores

__all__ = ["CLASSES", "confusion_matrix", "score_contradiction"]

#: The 7 classification classes: the addendum-#6 tension types + "none".
CLASSES: tuple[str, ...] = (*TENSION_TYPES, "none")

#: Confusion-matrix key for a missing prediction ("scored as empty/wrong").
_MISSING = ""

#: OI-6 (Wave 4, Task 14): the per-class gate applies only to classes with at
#: least this many gold pairs; thinner classes are report-only.
PER_TYPE_MIN_SAMPLE = 5

#: Per-stratum ``details`` marker for a report-only (thin) gold class.
_REPORT_ONLY_MARKER = "n<5: report-only"
_GATED_MARKER = "gated (n>=5)"


def _pred_for(pair: ContradictionPair, preds: dict[str, str]) -> str:
    """The predicted class for `pair`; a missing prediction maps to ``""``."""
    pred = preds.get(pair.id)
    return _MISSING if pred is None else pred


def confusion_matrix(
    gold: list[ContradictionPair], preds: dict[str, str]
) -> dict[str, dict[str, int]]:
    """Full confusion matrix ``{gold_class: {pred_class: count}}``.

    Rows and columns cover all 7 :data:`CLASSES` (zero-filled); missing
    predictions land in the ``""`` column and out-of-vocabulary prediction
    strings get their own column, so every gold item is counted exactly once.
    """
    matrix: dict[str, dict[str, int]] = {g: {p: 0 for p in CLASSES} for g in CLASSES}
    for pair in gold:
        row = matrix[pair.expected]
        pred = _pred_for(pair, preds)
        row[pred] = row.get(pred, 0) + 1
    return matrix


def _accuracy_counts(pairs: list[ContradictionPair], preds: dict[str, str]) -> tuple[int, int]:
    """(correct, total) over `pairs`."""
    correct = sum(1 for pair in pairs if _pred_for(pair, preds) == pair.expected)
    return correct, len(pairs)


def score_contradiction(gold: list[ContradictionPair], preds: dict[str, str]) -> SuiteScores:
    """Score tension-type classifications against gold contradiction pairs.

    ``preds`` maps gold pair id -> predicted class (tension type or
    ``"none"``). Pairs without a prediction, or with a value outside
    :data:`CLASSES`, are scored as wrong. With empty ``gold`` both suite
    metrics are omitted (zero denominator, per the harness convention).
    """
    by_stratum: dict[tuple[str, bool], list[ContradictionPair]] = {}
    for pair in gold:
        by_stratum.setdefault((pair.expected, pair.cross_language), []).append(pair)

    #: Gold pairs per class (across cross_language) — drives the OI-6 min-sample gate.
    class_total: dict[str, int] = {}
    for pair in gold:
        class_total[pair.expected] = class_total.get(pair.expected, 0) + 1

    strata: list[StratumResult] = []
    for expected, cross_language in sorted(
        by_stratum, key=lambda key: (CLASSES.index(key[0]), key[1])
    ):
        pairs = by_stratum[(expected, cross_language)]
        correct, total = _accuracy_counts(pairs, preds)
        n_class = class_total.get(expected, 0)
        strata.append(
            StratumResult(
                stratum={
                    "expected": expected,
                    "cross_language": "true" if cross_language else "false",
                },
                metrics={"accuracy": correct / total},
                details={
                    "correct": correct,
                    "total": total,
                    # OI-6: the class's total across cross_language + its gate role.
                    "class_total": n_class,
                    "per_type_gate": (
                        _GATED_MARKER if n_class >= PER_TYPE_MIN_SAMPLE else _REPORT_ONLY_MARKER
                    ),
                    "confusion": confusion_matrix(pairs, preds),
                },
            )
        )

    metrics: dict[str, float] = {}
    if gold:
        correct, total = _accuracy_counts(gold, preds)
        metrics["accuracy"] = correct / total
        full = confusion_matrix(gold, preds)
        # OI-6 (Task 14): MIN over classes present with n >= PER_TYPE_MIN_SAMPLE
        # gold pairs; thinner classes are report-only. When no class reaches the
        # floor the metric is omitted (the suite gate is then skipped).
        gated = [
            full[cls][cls] / row_total
            for cls in CLASSES
            if (row_total := sum(full[cls].values())) >= PER_TYPE_MIN_SAMPLE
        ]
        if gated:
            metrics["per_type_accuracy"] = min(gated)

    return SuiteScores(suite="contradiction", metrics=metrics, strata=strata)
