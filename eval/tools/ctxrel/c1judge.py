"""C1 on the JUDGE side: the audit the deterministic half of the instrument cannot give (review r1, finding 5).

The instrument-side C1 probes (whitespace, record order, renamed ids leave every view id, prompt and score equal)
hold BY CONSTRUCTION of the view: they say nothing about whether the JUDGE's grade moves with a property that is
irrelevant to relevance, nor where its measured errors sit. Both need judged grades, so this file is written by the
calibration (``c1-judge.txt``) and is pending until then.

(a) IRRELEVANT PAIRS, judged.

* FORMAT TWINS — for one question, two silver chunks of the same silver grade whose documents are one document in
  two formats (one file stem, two paths: a typed text and its scan). Relevance is the same; format differs. The two
  pooled dual grades should sit within 0.5 of each other; the card's bar is 90 % of the graded pairs. Pairs that
  are one view (identical normalised text) are counted apart: they are equal by construction and prove nothing.
* THE TWO TEMPLATES — the same view judged under template A and under template B (swapped wording, scale order and
  item order): the share of views with equal grades, the share within one grade, the mean A minus B.

(b) ATTRIBUTION of measured error. A ladder DISAGREEMENT is a silver grade-3 chunk judged under 2, or a random
other-document chunk judged 2 or above (pooled dual grade). Every disagreement is counted by cause: language pair,
source type of the question's cell, passage-length quartile (of the normalised passage, over all ladder items) and
whether the raw passage is a table or a list that the view flattened (``ctxrel.view.has_line_structure``). The
targeted property dominates when the disagreements are few and no cell holds most of them.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from itertools import combinations
from typing import Any

import numpy as np

from ctxrel.arms import SilverChunk, SilverItem
from ctxrel.pack import KeptList, doc_key
from ctxrel.score import DualGrade
from ctxrel.view import chunk_view, has_line_structure, normalise

#: the card's bar for the format-twin pairs
TWIN_WITHIN = 0.5
TWIN_BAR_SHARE = 0.9


def _vid(query: str, text: str) -> str | None:
    try:
        return chunk_view(query, text).view_id
    except ValueError:
        return None


def agreement(dg: Mapping[str, DualGrade]) -> dict[str, Any]:
    """The two templates on one view: counts and shares over the views that have both grades."""
    both = [(d.a, d.b) for d in dg.values() if d.a is not None and d.b is not None]
    if not both:
        return {
            "n": 0,
            "equal_share": None,
            "within_one_share": None,
            "mean_abs_diff": None,
            "mean_a_minus_b": None,
        }
    return {
        "n": len(both),
        "equal_share": sum(1 for a, b in both if a == b) / len(both),
        "within_one_share": sum(1 for a, b in both if abs(a - b) <= 1) / len(both),
        "mean_abs_diff": sum(abs(a - b) for a, b in both) / len(both),
        "mean_a_minus_b": sum(a - b for a, b in both) / len(both),
    }


def _twins(
    silver_chunks: Sequence[SilverChunk],
    query_of: Mapping[str, str],
    grades: Mapping[str, float],
) -> dict[str, Any]:
    groups: dict[tuple[str, str, int], list[SilverChunk]] = {}
    for c in silver_chunks:
        if c.qid in query_of:
            groups.setdefault((c.qid, doc_key(c.doc), c.grade), []).append(c)
    pairs = graded = within = same_view = 0
    queries: set[str] = set()
    for (qid, _, _), chunks in sorted(groups.items()):
        for a, b in combinations(sorted(chunks, key=lambda c: (c.doc, c.chunk_id)), 2):
            if a.doc == b.doc:
                continue  # two chunks of ONE file are not a format pair
            va, vb = _vid(query_of[qid], a.text), _vid(query_of[qid], b.text)
            if va is None or vb is None:
                continue
            if va == vb:
                same_view += 1
                continue
            pairs += 1
            queries.add(qid)
            if va in grades and vb in grades:
                graded += 1
                within += int(abs(grades[va] - grades[vb]) <= TWIN_WITHIN)
    return {
        "pairs": pairs,
        "queries": len(queries),
        "graded_pairs": graded,
        "within_half_grade": within,
        "within_share": within / graded if graded else None,
        "one_view_pairs": same_view,
        "bar_share": TWIN_BAR_SHARE,
    }


def _cells(items: Sequence[tuple[bool, str]]) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for hit, cell in items:
        k, n = out.setdefault(cell, [0, 0])
        out[cell] = [k + int(hit), n + 1]
    return dict(sorted(out.items()))


def _attribution(
    ladder: Sequence[SilverItem],
    grades: Mapping[str, float],
    source_types: Mapping[str, str],
) -> dict[str, Any]:
    lengths = [len(normalise(it.text)) for it in ladder]
    cuts = [float(x) for x in np.percentile(lengths, [25, 50, 75])] if lengths else [0.0, 0.0, 0.0]

    def quartile(n: int) -> str:
        return f"q{1 + sum(1 for c in cuts if n > c)}"

    out: dict[str, Any] = {"length_quartile_cuts": cuts}
    for name, cls, wrong in (
        ("g3_judged_under_2", "g3", lambda g: g < 2.0),
        ("random_judged_2_or_above", "random", lambda g: g >= 2.0),
    ):
        rows: list[tuple[bool, SilverItem]] = []
        for it in ladder:
            vid = _vid(it.query, it.text)
            if it.cls == cls and vid is not None and vid in grades:
                rows.append((wrong(grades[vid]), it))
        out[name] = {
            "k": sum(1 for hit, _ in rows if hit),
            "n": len(rows),
            "by_pair": _cells([(hit, it.pair) for hit, it in rows]),
            "by_source_type": _cells(
                [(hit, source_types.get(it.qid) or "unknown") for hit, it in rows]
            ),
            "by_length_quartile": _cells(
                [(hit, quartile(len(normalise(it.text)))) for hit, it in rows]
            ),
            "by_line_structure": _cells(
                [
                    (hit, "table_or_list" if has_line_structure(it.text) else "plain")
                    for hit, it in rows
                ]
            ),
        }
    return out


def judge_side_c1(
    *,
    ladder: Sequence[SilverItem],
    silver_chunks: Sequence[SilverChunk],
    lists: Sequence[KeptList],
    grades: Mapping[str, float],
    dual: Mapping[str, Mapping[str, DualGrade]],
    source_types: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The judge-side C1 record (counts only). ``grades`` = the pooled dual grade per view; ``dual`` = per
    namespace, the two template grades per view."""
    return {
        "format_twins": _twins(silver_chunks, {x.qid: x.query for x in lists}, grades),
        "template_agreement": {ns: agreement(dg) for ns, dg in sorted(dual.items())},
        "attribution": _attribution(ladder, grades, source_types or {}),
    }


def _num(x: float | None, nd: int = 4) -> str:
    return "n/a" if x is None else repr(round(float(x), nd))


def _cell_text(cells: Mapping[str, Sequence[int]]) -> str:
    return json.dumps({k: f"{v[0]}/{v[1]}" for k, v in cells.items()}, sort_keys=True)


def c1_lines(rep: Mapping[str, Any]) -> list[str]:
    """``c1-judge.txt``: the keyed lines the card's two C1 fields cite for the judge side (counts only)."""
    tw = rep["format_twins"]
    ag = " ".join(
        f"{ns}: equal {_num(a['equal_share'])} within_one {_num(a['within_one_share'])} "
        f"mean_A_minus_B {_num(a['mean_a_minus_b'])} (n={a['n']})"
        for ns, a in rep["template_agreement"].items()
    )
    lines = [
        f"ctxrel C1 judge-side irrelevant pairs format twins: {tw['within_half_grade']} of {tw['graded_pairs']} "
        f"graded twin pairs within {TWIN_WITHIN} of each other (share {_num(tw['within_share'])}, bar "
        f"{tw['bar_share']}; {tw['pairs']} pairs in {tw['queries']} queries; {tw['one_view_pairs']} further pairs "
        f"are one view and are not counted); the two templates on one view {ag}"
    ]
    att = rep["attribution"]
    for key, label in (
        ("g3_judged_under_2", "g3 judged under 2"),
        ("random_judged_2_or_above", "random judged 2 or above"),
    ):
        a = att[key]
        lines.append(
            f"ctxrel C1 judge-side attribution {label}: {a['k']} of {a['n']}; by pair "
            f"{_cell_text(a['by_pair'])}; by source type {_cell_text(a['by_source_type'])}; by passage-length "
            f"quartile {_cell_text(a['by_length_quartile'])}; by line structure "
            f"{_cell_text(a['by_line_structure'])}"
        )
    return lines
