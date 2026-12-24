"""The scorer of construct (1): the dual grade, per-query metrics, strata and coverage.

* DUAL GRADE — a view's grade is the MEAN of its template-A and template-B grades (0, 0.5, … 3). A view with only one
  of the two has NO grade: it is counted as ungraded and its query as incomplete. Nothing is averaged over a partial
  list (the RAGAS failure this kit exists to avoid: a headline that rises as rows fail).
* PER QUERY — ``mean_grade`` (the headline unit), ``share_ge2`` (dual grade >= 2: the OI-341 "relevant" line),
  ``relevant_count`` (how many kept chunks are relevant: the companion that a selection lever must not lower),
  ``max_grade`` and ``rank_weighted`` (DCG of the grades in retriever rank order over the DCG of an all-3 list of the
  same length; report-only). All are functions of the grades and the retriever's ranks only — the order of the
  record, the judging order and whitespace never enter.
* STRATA — by language pair (``en-en``, ``en-ru``, …) and by question language; a stratum is reported with its count
  and is never pooled silently into a headline it does not belong to (the reader takes strata first, R-114-5/6).
* FLAGS — ``no_relevant_chunk``: the queries whose kept list is empty or whose best dual grade is below 2 (the
  owner-bank flag of the OI's C0).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ctxrel.pack import KeptList
from ctxrel.store import JudgementStore, judgement_key
from ctxrel.templates import Template
from ctxrel.view import ChunkView, chunk_view

RELEVANT = 2.0
MAX_GRADE = 3.0


@dataclass(frozen=True)
class DualGrade:
    view_id: str
    a: int | None
    b: int | None

    @property
    def grade(self) -> float | None:
        if self.a is None or self.b is None:
            return None
        return (self.a + self.b) / 2.0


def dual_grades(
    store: JudgementStore,
    *,
    namespace: str,
    judge_id: str,
    templates: Sequence[Template],
    view_ids: Sequence[str] | None = None,
) -> dict[str, DualGrade]:
    """view id -> its two template grades under one namespace and one judge identity. With ``view_ids`` None, every
    view the store holds for that namespace and judge."""
    a_t, b_t = templates
    if view_ids is None:
        view_ids = sorted(
            {
                str(r["view_id"])
                for r in store.rows()
                if r.get("namespace") == namespace and r.get("judge_id") == judge_id
            }
        )
    out: dict[str, DualGrade] = {}
    for vid in view_ids:
        pair: list[int | None] = []
        for t in (a_t, b_t):
            row = store.get(judgement_key(namespace, judge_id, t.sha, vid))
            pair.append(
                int(row["grade"])
                if row and row.get("ok") and row.get("grade") is not None
                else None
            )
        out[vid] = DualGrade(vid, pair[0], pair[1])
    return out


def list_views(lst: KeptList) -> list[ChunkView | None]:
    """The view of every chunk of a kept list, in the record's order; None for a chunk with no viewable text (a POOL
    defect: counted, never graded)."""
    out: list[ChunkView | None] = []
    for c in lst.chunks:
        try:
            out.append(chunk_view(lst.query, c.text))
        except ValueError:
            out.append(None)
    return out


@dataclass(frozen=True)
class QueryScore:
    qid: str
    n_chunks: int
    n_graded: int
    defects: int
    empty: bool
    complete: bool
    mean_grade: float | None
    share_ge2: float | None
    max_grade: float | None
    rank_weighted: float | None
    #: how many kept chunks have a dual grade >= 2 (a count: a shorter, cleaner list raises the mean and lowers this)
    relevant_count: int | None = None


def score_list(lst: KeptList, grades: Mapping[str, DualGrade]) -> QueryScore:
    """One query's metrics. Scored only when EVERY chunk has a dual grade; otherwise ``complete`` is false and every
    metric is None (the query is counted as incomplete, never averaged over the chunks that did get a grade)."""
    ranked = lst.ranked()
    if not ranked:
        return QueryScore(lst.qid, 0, 0, 0, True, False, None, None, None, None)
    got: list[tuple[int, float]] = []
    defects = 0
    for c in ranked:
        try:
            v = chunk_view(lst.query, c.text)
        except ValueError:
            defects += 1
            continue
        d = grades.get(v.view_id)
        if d is not None and d.grade is not None:
            got.append((c.rank, d.grade))
    if len(got) != len(ranked):
        return QueryScore(
            lst.qid, len(ranked), len(got), defects, False, False, None, None, None, None
        )
    vals = [g for _, g in got]
    # positions 1..k in retriever rank order (ranks need not be contiguous after a cut)
    dcg = sum(g / math.log2(i + 1) for i, (_, g) in enumerate(sorted(got), start=1))
    ideal = sum(MAX_GRADE / math.log2(i + 1) for i in range(1, len(got) + 1))
    return QueryScore(
        qid=lst.qid,
        n_chunks=len(ranked),
        n_graded=len(got),
        defects=defects,
        empty=False,
        complete=True,
        mean_grade=sum(vals) / len(vals),
        share_ge2=sum(1 for g in vals if g >= RELEVANT) / len(vals),
        max_grade=max(vals),
        rank_weighted=dcg / ideal,
        relevant_count=sum(1 for g in vals if g >= RELEVANT),
    )


def per_query_mean(lists: Sequence[KeptList], grades: Mapping[str, DualGrade]) -> dict[str, float]:
    """qid -> mean dual grade, complete queries only (the unit of every comparison and of the noise floor)."""
    out: dict[str, float] = {}
    for lst in lists:
        sc = score_list(lst, grades)
        if sc.complete and sc.mean_grade is not None:
            out[lst.qid] = sc.mean_grade
    return out


def _mean(xs: Sequence[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def _stratum(scores: Sequence[QueryScore]) -> dict[str, Any]:
    done = [s for s in scores if s.complete]
    return {
        "n": len(scores),
        "scored": len(done),
        "mean_grade": _mean([s.mean_grade for s in done if s.mean_grade is not None]),
        "share_ge2": _mean([s.share_ge2 for s in done if s.share_ge2 is not None]),
        "rank_weighted": _mean([s.rank_weighted for s in done if s.rank_weighted is not None]),
        "relevant_count_mean": _mean(
            [float(s.relevant_count) for s in done if s.relevant_count is not None]
        ),
    }


def summarise(scores: Mapping[str, QueryScore], lists: Sequence[KeptList]) -> dict[str, Any]:
    """The report of one arm under one namespace: pooled and per-stratum means with their counts, coverage, and the
    ``no_relevant_chunk`` flag list (ids only)."""
    rows = [scores[lst.qid] for lst in lists]
    by_pair: dict[str, list[QueryScore]] = {}
    by_lang: dict[str, list[QueryScore]] = {}
    for lst in lists:
        by_pair.setdefault(lst.pair, []).append(scores[lst.qid])
        by_lang.setdefault(lst.language, []).append(scores[lst.qid])
    chunks = sum(s.n_chunks for s in rows)
    graded = sum(s.n_graded for s in rows)
    pooled = _stratum(rows)
    return {
        "queries": len(rows),
        "scored": pooled["scored"],
        "empty_kept": sum(1 for s in rows if s.empty),
        "incomplete": sum(1 for s in rows if not s.complete and not s.empty),
        "chunks": chunks,
        "graded_chunks": graded,
        "defect_chunks": sum(s.defects for s in rows),
        "ungraded_share": (chunks - graded) / chunks if chunks else 0.0,
        "mean_grade": pooled["mean_grade"],
        "share_ge2": pooled["share_ge2"],
        "rank_weighted": pooled["rank_weighted"],
        "relevant_count_mean": pooled["relevant_count_mean"],
        "by_pair": {k: _stratum(v) for k, v in sorted(by_pair.items())},
        "by_language": {k: _stratum(v) for k, v in sorted(by_lang.items())},
        "no_relevant_chunk": sorted(
            s.qid
            for s in rows
            if s.empty or (s.complete and s.max_grade is not None and s.max_grade < RELEVANT)
        ),
    }
