"""Task-suite scorer (Wave 1, Task 9).

Pure function over gold ``TaskQuestion`` items and ``TaskAnswer`` predictions
keyed by gold item id. Metric definitions are normative from the Wave-1 plan:

- per question: ``fact_score`` = fraction of ``expected_facts`` regexes matching
  the answer text (``re.IGNORECASE | re.DOTALL``); ``provenance_score`` =
  |required ∩ cited| / |required|, **VACUOUS (``None``) when nothing is required**
  (OI-387); ``tension_score`` = the same coverage over surfaced tensions, where an
  empty requirement still scores 1.0 (``required_tensions`` is ALWAYS ``[]`` by pack
  rule, so excluding it would delete the metric rather than repair it). Suite metrics
  = macro averages over the NON-vacuous rows.
- stratum shape: ``{"kind": <point|synthesis|scaffolding|contradiction>}``.
- missing prediction = scored as an empty answer (never skipped).
"""

from __future__ import annotations

import re

from km.evalx.adapters import TaskAnswer
from km.evalx.goldset import TaskQuestion
from km.evalx.scoring import StratumResult, SuiteScores

__all__ = ["score_task"]

_EMPTY_ANSWER = TaskAnswer(text="", cited_docs=[], surfaced_tensions=[])

_METRIC_NAMES = ("fact_score", "provenance_score", "tension_score")


def _fact_score(expected_facts: list[str], text: str) -> float:
    """Fraction of expected-fact regexes matching the answer text (1.0 if none)."""
    if not expected_facts:
        return 1.0
    matched = sum(
        1 for pattern in expected_facts if re.search(pattern, text, re.IGNORECASE | re.DOTALL)
    )
    return matched / len(expected_facts)


def _coverage_score(required: list[str], provided: list[str]) -> float:
    """|required ∩ provided| / |required|, set-wise; 1.0 when nothing is required."""
    required_set = set(required)
    if not required_set:
        return 1.0
    return len(required_set & set(provided)) / len(required_set)


def _question_scores(q: TaskQuestion, answer: TaskAnswer) -> dict[str, float | None]:
    """One question's row. ``provenance_score`` is ``None`` when VACUOUS (OI-387).

    A question requiring no citation document cannot be right or wrong about citing the
    right documents — it has no reading. Scoring it 1.0 did not measure a strength; it
    diluted the macro with 22 free wins out of 44 on the OI-341 pack (0.9545 reported,
    0.9091 honest). ``None`` is excluded from the macro and COUNTED, so the denominator
    of every quoted provenance number is visible in the report.
    """
    return {
        "fact_score": _fact_score(q.expected_facts, answer.text),
        "provenance_score": (
            _coverage_score(q.required_citation_docs, answer.cited_docs)
            if q.required_citation_docs
            else None
        ),
        "tension_score": _coverage_score(q.required_tensions, answer.surfaced_tensions),
    }


def _macro_average(
    rows: list[dict[str, float | None]],
) -> tuple[dict[str, float], dict[str, int | float | str]]:
    """``(metrics, details)``: the macro over NON-vacuous rows per metric, plus the split.

    A metric with no scored row at all is OMITTED rather than invented — the counts in
    ``details`` say so explicitly, so an absent number never reads as a zero or a pass.
    """
    metrics: dict[str, float] = {}
    for name in _METRIC_NAMES:
        scored = [row[name] for row in rows if row.get(name) is not None]
        if scored:
            metrics[name] = sum(float(v) for v in scored) / len(scored)  # type: ignore[arg-type]
    provenance_scored = sum(1 for row in rows if row.get("provenance_score") is not None)
    details: dict[str, int | float | str] = {
        "provenance_scored": provenance_scored,
        "provenance_vacuous": len(rows) - provenance_scored,
    }
    return metrics, details


def score_task(gold: list[TaskQuestion], preds: dict[str, TaskAnswer]) -> SuiteScores:
    """Score task-suite predictions against gold questions.

    ``preds`` is keyed by gold item id; a missing prediction is scored as an
    empty answer. Suite metrics are macro averages over all questions; strata
    (one per ``kind`` present, in gold order) macro-average within the stratum.
    """
    per_question: list[dict[str, float | None]] = []
    by_kind: dict[str, list[dict[str, float | None]]] = {}
    for q in gold:
        row = _question_scores(q, preds.get(q.id, _EMPTY_ANSWER))
        per_question.append(row)
        by_kind.setdefault(q.kind, []).append(row)

    strata: list[StratumResult] = []
    for kind, rows in by_kind.items():
        stratum_metrics, stratum_details = _macro_average(rows)
        strata.append(
            StratumResult(
                stratum={"kind": kind},
                metrics=stratum_metrics,
                details={"count": len(rows), **stratum_details},
            )
        )
    metrics, details = _macro_average(per_question) if per_question else ({}, {})
    return SuiteScores(suite="task", metrics=metrics, strata=strata, details=details)
