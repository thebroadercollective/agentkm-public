"""Retrieval scorer for the km-eval harness (Wave 1, Task 8).

Normative metric definitions (wave-1 plan, "Metric definitions"):

- *relevant* = gold judgments with ``grade >= 2``.
- A fused candidate *hits* a judgment iff same ``doc`` AND span overlap
  (``max(start_a, start_b) < min(end_a, end_b)``); each judgment counts at
  most once — first hit by rank. One candidate may hit several judgments.
- ``recall_at_k`` = |relevant hit in ``fused[:k]``| / |relevant| per query,
  macro-averaged per stratum (``{"pair": ...}``). The suite-level aggregate is
  the macro average over all scored queries. Queries with zero relevant
  judgments have undefined recall: they are excluded from the averages and
  counted in ``details["zero_relevant_queries"]``; a stratum (or the suite)
  with no scoreable query omits ``recall_at_k`` entirely.
- **Invariant #8 (dense arms only):** required arms per query are
  ``dense_text`` (always) and ``dense_visual`` (iff ``pair == "visual"``);
  each required dense arm must return exactly
  ``min(dense_top_k[arm], universe_size)`` candidates. The ``fts`` arm count
  is NOT asserted. Violations are collected across ALL queries first (the
  violation count lands in ``metrics["candidate_count_violations"]``); only
  after scoring completes is :class:`~km.evalx.report.CandidateCountError`
  raised, carrying the per-query detail as ``e.args[0]``: a list of
  ``{"query_id", "arm", "expected", "observed"}`` dicts in gold order — plus
  the fully computed :class:`~km.evalx.scoring.SuiteScores` as ``e.scores``
  (G8: the runner still writes the full report before re-raising).
- Missing prediction = scored as an empty result (recall 0 for the query and
  ``observed = 0`` violations for its required dense arms), never skipped.

**OI-502 / PREREG-oi341x (session 111 lane PK, PK PLAN rev 3 row 1 items 4-5).**

- Every pair present is reported (F2: a zh stratum used to be scored into the suite
  aggregate and never reported). Order: the five GATED pairs first (:data:`GATED_PAIRS`,
  equal to the runner's Design-§9 floor table), then any other pair, sorted.
- A pair outside :data:`GATED_PAIRS` is REPORT-ONLY: its recall rides the metric
  :data:`REPORT_ONLY_METRIC`, never ``recall_at_k`` — ``km.evalx.report`` applies the
  per-stratum gate ``retrieval_recall_min`` to every stratum carrying ``recall_at_k``, so the
  metric name is what keeps a new stratum verdict-free. The suite ``recall_at_k`` (the gated
  ``retrieval_recall_suite_min``) is the macro over GATED-pair queries only; the macro over
  every pair is ``report_only_recall_at_k_all_pairs``, written only when an extra pair is
  present. A pack of the five pairs only scores byte-identically to before.
- Off-pair filter at SCORE time: a judgment stamped with ``doc_language`` counts toward its
  query's pair recall only when that language is the pair's answering-document language
  (:func:`pair_doc_language`; a ``visual`` pair imposes none; a ``chunk_kind == 'visual'``
  judgment is exempt) — the predicate the fold used to DROP it (OI-385; see ``_on_pair``).
  Unstamped judgments are never filtered (the old behaviour).
- Cells: when any judgment carries ``chunk_language``, one report-only stratum
  ``{"query_language": q, "chunk_language": c}`` per cell present: recall@k over the query's
  grade>=2 judgments of chunk language ``c`` (ALL of them, on- or off-pair), macro over queries
  with >= 1 such judgment.
"""

from __future__ import annotations

from km.evalx.adapters import RetrievalResult
from km.evalx.goldset import RelevanceJudgment, RetrievalQuery
from km.evalx.report import CandidateCountError
from km.evalx.scoring import StratumResult, SuiteScores

__all__ = [
    "GATED_PAIRS",
    "REPORT_ONLY_METRIC",
    "cell_recall_at_k",
    "pair_doc_language",
    "recall_at_k",
    "score_retrieval",
]

#: The pairs whose strata carry the GATED metric ``recall_at_k`` — exactly the floored set
#: (``km.evalx.runner._RETRIEVAL_PAIR_FLOORS``, pinned equal by test). A floor and a gate for a
#: new pair land together with gold that meets them (PK PLAN rev 3 row 1 item 5), never here.
GATED_PAIRS = ("en-en", "en-ru", "ru-en", "ru-ru", "visual")
_PAIR_ORDER = GATED_PAIRS
#: The metric name of every REPORT-ONLY retrieval stratum (extra pairs, language cells). No gate
#: in ``km.evalx.report`` reads it, so no PASS/FAIL can be printed for it (OI-386).
REPORT_ONLY_METRIC = "report_only_recall_at_k"
_EMPTY_RESULT = RetrievalResult(arms=[], fused=[])


def _overlaps(a: RelevanceJudgment, b: RelevanceJudgment) -> bool:
    return a.doc == b.doc and max(a.char_start, b.char_start) < min(a.char_end, b.char_end)


def pair_doc_language(pair: str) -> str | None:
    """The answering-document language a ``pair`` pins (``q-d`` -> ``d``); ``visual`` -> None."""
    query_lang, sep, doc_lang = pair.partition("-")
    return doc_lang if sep and query_lang and doc_lang else None


def _on_pair(query: RetrievalQuery, judgment: RelevanceJudgment) -> bool:
    """The OI-385 fold predicate (``oi341_gold_fold.judgment_from_silver``) at SCORE time.

    Parity by class (Fable r1 finding 1; pinned by test against the default fold):
    a VISUAL-kind chunk is exempt (the fold exempts ``kind == 'visual'`` from the pair test);
    no expectation (``visual`` pair) or no ``doc_language`` stamp (a pre-oi341x pack) counts;
    otherwise the stamped document language must equal the pair's (``und``/``mixed`` never
    do — the fold's ``unlabelled_chunk_language`` class). A ``None``/``''`` document language
    on a chunk the pair test APPLIES to (non-visual kind, a pair with an expectation) never
    reaches a keep-off-pair pack — the fold still DROPS it (controller ruling r1); a VISUAL-kind
    chunk is exempt on both sides and CAN carry ``None`` (kept by the fold, counted here).
    """
    expected = pair_doc_language(query.pair)
    if expected is None or judgment.chunk_kind == "visual" or judgment.doc_language is None:
        return True
    return judgment.doc_language == expected


def _recall(relevant: list[RelevanceJudgment], result: RetrievalResult, k: int) -> float | None:
    if not relevant:
        return None
    hit = [False] * len(relevant)
    for candidate in result.fused[:k]:
        for i, judgment in enumerate(relevant):
            if not hit[i] and _overlaps(candidate, judgment):
                hit[i] = True
    return sum(hit) / len(relevant)


def recall_at_k(query: RetrievalQuery, result: RetrievalResult, k: int) -> float | None:
    """Per-query PAIR recall@k; ``None`` when the query has no on-pair relevant judgment.

    Relevant = grade >= 2 and on-pair (a ``doc_language``-stamped judgment off the pair's
    answering-document language is excluded — the OI-385 fold predicate applied at score time).
    """
    return _recall([j for j in query.judgments if j.grade >= 2 and _on_pair(query, j)], result, k)


def cell_recall_at_k(
    query: RetrievalQuery, result: RetrievalResult, k: int, chunk_language: str
) -> float | None:
    """Per-query recall@k over the grade>=2 judgments of ONE chunk language (on- or off-pair)."""
    relevant = [j for j in query.judgments if j.grade >= 2 and j.chunk_language == chunk_language]
    return _recall(relevant, result, k)


def _candidate_count_violations(
    query: RetrievalQuery,
    result: RetrievalResult,
    dense_top_k: dict[str, int],
    universe_size: int | dict[str, int],
) -> list[dict[str, object]]:
    """Invariant #8 for one query: required dense arms, exact counts.

    ``universe_size`` is per-arm when a dict (Wave 3b / OI-3: each dense arm
    asserts against ITS OWN retrievable-chunk universe — the visual universe is
    legitimately tiny); an int applies to all arms (Wave-1 manifest semantics).
    """
    required = ["dense_text"]
    if query.pair == "visual":
        required.append("dense_visual")
    observed_counts = {arm.arm: len(arm.candidates) for arm in result.arms}
    violations: list[dict[str, object]] = []
    for arm in required:
        universe = universe_size[arm] if isinstance(universe_size, dict) else universe_size
        expected = min(dense_top_k[arm], universe)
        observed = observed_counts.get(arm, 0)
        if observed != expected:
            violations.append(
                {
                    "query_id": query.id,
                    "arm": arm,
                    "expected": expected,
                    "observed": observed,
                }
            )
    return violations


def score_retrieval(
    gold: list[RetrievalQuery],
    preds: dict[str, RetrievalResult],
    *,
    k: int,
    dense_top_k: dict[str, int],
    universe_size: int | dict[str, int],
) -> SuiteScores:
    """Score retrieval predictions against gold queries.

    ``preds`` is keyed by gold query ``id``; a missing prediction is scored
    as an empty result. Raises :class:`CandidateCountError` after all queries
    are scored if any required dense arm violates invariant #8.
    ``universe_size``: per-arm dict (Wave 3b live semantics, OI-3 item 3) or a
    single int (Wave-1 corpus-manifest semantics).
    """
    per_query_recall: dict[str, float | None] = {}
    violations: list[dict[str, object]] = []
    by_pair: dict[str, list[RetrievalQuery]] = {}

    for query in gold:
        result = preds.get(query.id, _EMPTY_RESULT)
        per_query_recall[query.id] = recall_at_k(query, result, k)
        violations.extend(_candidate_count_violations(query, result, dense_top_k, universe_size))
        by_pair.setdefault(query.pair, []).append(query)

    strata: list[StratumResult] = []
    extra_pairs = sorted(p for p in by_pair if p not in _PAIR_ORDER)
    for pair in (*_PAIR_ORDER, *extra_pairs):
        queries = by_pair.get(pair)
        if queries is None:
            continue
        recalls = [r for q in queries if (r := per_query_recall[q.id]) is not None]
        gated = pair in _PAIR_ORDER
        metrics: dict[str, float] = {}
        if recalls:
            metrics["recall_at_k" if gated else REPORT_ONLY_METRIC] = sum(recalls) / len(recalls)
        details: dict[str, object] = {
            "queries": len(queries),
            "scored_queries": len(recalls),
            "zero_relevant_queries": len(queries) - len(recalls),
        }
        if not gated:
            details["report_only"] = True
        strata.append(StratumResult(stratum={"pair": pair}, metrics=metrics, details=details))

    # Report-only language cells (query language x chunk language), only when stamped.
    cell_langs = sorted(
        {j.chunk_language for q in gold for j in q.judgments if j.chunk_language is not None}
    )
    query_langs = sorted({q.language for q in gold})
    for qlang in query_langs:
        for clang in cell_langs:
            n_queries = 0
            cell: list[float] = []
            for query in gold:
                if query.language != qlang:
                    continue
                result = preds.get(query.id, _EMPTY_RESULT)
                value = cell_recall_at_k(query, result, k, clang)
                if value is not None:
                    n_queries += 1
                    cell.append(value)
            if not n_queries:
                continue
            strata.append(
                StratumResult(
                    stratum={"query_language": qlang, "chunk_language": clang},
                    metrics={REPORT_ONLY_METRIC: sum(cell) / len(cell)},
                    details={"scored_queries": n_queries, "report_only": True},
                )
            )

    gated_recalls = [
        r for q in gold if q.pair in _PAIR_ORDER and (r := per_query_recall[q.id]) is not None
    ]
    all_recalls = [r for r in per_query_recall.values() if r is not None]
    suite_metrics: dict[str, float] = {}
    if gated_recalls:
        suite_metrics["recall_at_k"] = sum(gated_recalls) / len(gated_recalls)
    if extra_pairs and all_recalls:
        suite_metrics[f"{REPORT_ONLY_METRIC}_all_pairs"] = sum(all_recalls) / len(all_recalls)
    suite_metrics["candidate_count_violations"] = float(len(violations))

    scores = SuiteScores(suite="retrieval", metrics=suite_metrics, strata=strata)
    if violations:
        # G8: carry the computed scores on the exception so the runner can
        # still write the full report before the run fails.
        raise CandidateCountError(violations, scores=scores)
    return scores
