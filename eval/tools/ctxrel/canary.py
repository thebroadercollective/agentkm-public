"""The canary of the calibration: a few queries, one cache namespace of its own, and a verdict COMPUTED from code.

A canary that is "a look at per-item records" decides nothing (review r1, finding 6; the project lost eight hours to
a parse-only smoke in session 141b). This one reads the canary namespace of the judgement store and prints PROCEED
only when all four checks hold; anything else is STOP, and the full run does not start:

1. ``failed_share`` — at most 2 % of the canary's requests lack an ``ok`` judgement (a failed row or no row);
2. ``planted_le1_share`` — at least 80 % of the canary's PLANTED chunks have a dual grade of 1 or lower (a planted
   chunk without a dual grade counts against the share): the judge sees an other-document chunk as not relevant;
3. ``real_minus_planted_mean`` — the mean dual grade of the real kept chunks minus that of the planted lists' chunks
   is above 0: the content of the lists moves the grade, in the right direction;
4. ``distinct_grades_per_template`` — each template's ``ok`` judgements use at least two different grades: neither
   template has collapsed to a constant.

The bars are deliberately loose (the calibration's own legs are the test); the canary exists to stop a run whose
judge is dead, mis-called, degenerate or blind BEFORE the namespaces are spent. The canary's queries are a seeded
draw spread over the language pairs; its judgements live under their own namespace and are never reused.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from ctxrel import run as R
from ctxrel import score as S
from ctxrel.arms import Plant
from ctxrel.pack import KeptList
from ctxrel.store import JudgementStore, judgement_key
from ctxrel.templates import Template
from ctxrel.view import ChunkView, chunk_view

#: the calibration's own namespaces: a canary never runs in one of them
RESERVED_NAMESPACES = frozenset({"r0", "r1"})


@dataclass(frozen=True)
class CanaryBars:
    max_failed_share: float = 0.02
    min_planted_le1_share: float = 0.80
    #: the difference must be strictly above this
    min_real_minus_planted: float = 0.0
    min_distinct_grades_per_template: int = 2


def canary_qids(lists: Sequence[KeptList], n: int, *, seed: int) -> list[str]:
    """``n`` query ids with a non-empty kept list: a seeded order inside each language pair, then one query per pair
    in turn (pairs in sorted order), so a five-query canary touches every large pair. Independent of the input's
    order."""
    if n < 1:
        raise ValueError("a canary needs at least one query")

    def h(qid: str) -> str:
        return hashlib.sha256(f"{seed}|canary|{qid}".encode()).hexdigest()

    by_pair: dict[str, list[str]] = {}
    for x in lists:
        if x.chunks:
            by_pair.setdefault(x.pair, []).append(x.qid)
    queues = [sorted(by_pair[p], key=h) for p in sorted(by_pair)]
    out: list[str] = []
    while len(out) < n and any(queues):
        for q in queues:
            if q and len(out) < n:
                out.append(q.pop(0))
    return out


def canary_views(
    lists: Sequence[KeptList], bad: Sequence[KeptList], qids: Sequence[str]
) -> list[ChunkView]:
    """The distinct views of the canary queries' real and planted lists, in view-id order."""
    want = set(qids)
    out: dict[str, ChunkView] = {}
    for lst in (*lists, *bad):
        if lst.qid in want:
            for v in S.list_views(lst):
                if v is not None:
                    out[v.view_id] = v
    return [out[k] for k in sorted(out)]


def _vid(query: str, text: str) -> str | None:
    try:
        return chunk_view(query, text).view_id
    except ValueError:
        return None


def canary_report(
    *,
    store: JudgementStore,
    lists: Sequence[KeptList],
    bad: Sequence[KeptList],
    plants: Sequence[Plant],
    templates: Sequence[Template],
    judge_id: str,
    namespace: str,
    qids: Sequence[str],
    bars: CanaryBars | None = None,
) -> dict[str, Any]:
    """The canary's verdict and the numbers behind it (ids and counts only)."""
    bars = bars or CanaryBars()
    want = set(qids)
    views = canary_views(lists, bad, qids)
    reqs = R.build_requests(views, templates)
    rows = [store.get(judgement_key(namespace, judge_id, r.template_sha, r.view_id)) for r in reqs]
    ok = sum(1 for row in rows if row and row.get("ok"))
    failed_rows = sum(1 for row in rows if row and not row.get("ok"))
    failed_share = 1.0 - ok / len(reqs) if reqs else 1.0

    dg = S.dual_grades(
        store,
        namespace=namespace,
        judge_id=judge_id,
        templates=templates,
        view_ids=[v.view_id for v in views],
    )
    grade: Mapping[str, float] = {k: d.grade for k, d in dg.items() if d.grade is not None}

    plant_ranks: dict[str, set[int]] = {}
    for p in plants:
        if p.qid in want:
            plant_ranks.setdefault(p.qid, set()).add(p.rank)
    planted: list[float | None] = []
    bad_grades: list[float] = []
    for b in bad:
        if b.qid not in want:
            continue
        for c in b.chunks:
            vid = _vid(b.query, c.text)
            g = grade.get(vid) if vid is not None else None
            if g is not None:
                bad_grades.append(g)
            if c.rank in plant_ranks.get(b.qid, ()):
                planted.append(g)
    real_grades = [
        grade[vid]
        for x in lists
        if x.qid in want
        for c in x.chunks
        if (vid := _vid(x.query, c.text)) is not None and vid in grade
    ]
    le1 = sum(1 for g in planted if g is not None and g <= 1.0)
    le1_share = le1 / len(planted) if planted else None
    real_mean = sum(real_grades) / len(real_grades) if real_grades else None
    bad_mean = sum(bad_grades) / len(bad_grades) if bad_grades else None
    diff = real_mean - bad_mean if real_mean is not None and bad_mean is not None else None

    by_t: dict[str, dict[str, int]] = {t.template_id: {} for t in templates}
    repaired = 0
    for r, row in zip(reqs, rows, strict=True):
        if row and row.get("ok") and row.get("grade") is not None:
            hist = by_t[r.template_id]
            hist[str(row["grade"])] = hist.get(str(row["grade"]), 0) + 1
            repaired += int(bool(row.get("repaired")))
    distinct = min((len(h) for h in by_t.values()), default=0)
    both = [(d.a, d.b) for d in dg.values() if d.a is not None and d.b is not None]

    checks = {
        "failed_share": {
            "value": failed_share,
            "bar": f"<= {bars.max_failed_share}",
            "ok": failed_share <= bars.max_failed_share,
            "failed_rows": failed_rows,
            "not_judged": len(reqs) - ok - failed_rows,
        },
        "planted_le1_share": {
            "value": le1_share,
            "bar": f">= {bars.min_planted_le1_share}",
            "ok": le1_share is not None and le1_share >= bars.min_planted_le1_share,
            "k": le1,
            "n": len(planted),
        },
        "real_minus_planted_mean": {
            "value": diff,
            "bar": f"> {bars.min_real_minus_planted}",
            "ok": diff is not None and diff > bars.min_real_minus_planted,
            "real_mean": real_mean,
            "planted_list_mean": bad_mean,
        },
        "distinct_grades_per_template": {
            "value": distinct,
            "bar": f">= {bars.min_distinct_grades_per_template}",
            "ok": distinct >= bars.min_distinct_grades_per_template,
            "histogram": {k: dict(sorted(v.items())) for k, v in sorted(by_t.items())},
        },
    }
    failing = [k for k, c in checks.items() if not c["ok"]]
    return {
        "instrument": "ctxrel-canary-v1",
        "judge_id": judge_id,
        "namespace": namespace,
        "queries": len(qids),
        "qids": list(qids),
        "views": len(views),
        "requests": len(reqs),
        "ok_judgements": ok,
        "repaired_judgements": repaired,
        "template_equal_share": (sum(1 for a, b in both if a == b) / len(both) if both else None),
        "bars": asdict(bars),
        "checks": checks,
        "failing": failing,
        "verdict": "PROCEED" if not failing else "STOP",
    }


def _num(x: Any, nd: int = 4) -> str:
    return "n/a" if x is None else repr(round(float(x), nd))


def canary_lines(report: Mapping[str, Any]) -> list[str]:
    """The canary's record as lines (ids and counts only)."""
    c = report["checks"]
    verdict = report["verdict"]
    tail = "" if verdict == "PROCEED" else f" (failing: {', '.join(report['failing'])})"
    return [
        f"ctxrel canary verdict: {verdict}{tail} — {report['queries']} queries, {report['requests']} requests, "
        f"namespace {report['namespace']}, judge {report['judge_id']}",
        f"ctxrel canary check failed_share = {_num(c['failed_share']['value'])} (bar {c['failed_share']['bar']}; "
        f"failed rows {c['failed_share']['failed_rows']}, not judged {c['failed_share']['not_judged']}) "
        f"ok={c['failed_share']['ok']}",
        f"ctxrel canary check planted_le1_share = {_num(c['planted_le1_share']['value'])} "
        f"(bar {c['planted_le1_share']['bar']}; k={c['planted_le1_share']['k']}, n={c['planted_le1_share']['n']}) "
        f"ok={c['planted_le1_share']['ok']}",
        f"ctxrel canary check real_minus_planted_mean = {_num(c['real_minus_planted_mean']['value'])} "
        f"(bar {c['real_minus_planted_mean']['bar']}; real {_num(c['real_minus_planted_mean']['real_mean'])}, "
        f"planted lists {_num(c['real_minus_planted_mean']['planted_list_mean'])}) "
        f"ok={c['real_minus_planted_mean']['ok']}",
        f"ctxrel canary check distinct_grades_per_template = {c['distinct_grades_per_template']['value']} "
        f"(bar {c['distinct_grades_per_template']['bar']}; histogram "
        f"{c['distinct_grades_per_template']['histogram']}) ok={c['distinct_grades_per_template']['ok']}",
        f"ctxrel canary info: repaired judgements {report['repaired_judgements']} of {report['ok_judgements']} ok; "
        f"the two templates agree on {_num(report['template_equal_share'])} of the views",
    ]
