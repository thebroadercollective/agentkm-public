"""The calibration of construct (1): the noise floor that includes the judge, the legs, the WHOLE verdict rule.

Inputs: the real kept lists, the planted (known-bad) lists with their manifest, the silver ladder, and a judgement
store holding BOTH replicates — the same requests judged under two cache namespaces (``r0``, ``r1``), so every
replicate difference includes the judge's own run-to-run variation.

Noise floors (per statistic, never borrowed across statistics):

* ``mean_grade`` — the 95th percentile of |Δ mean| of the per-query mean grade of the REAL arm between r0 and r1
  (paired bootstrap over queries);
* ``g3_g2`` / ``g2_random`` — the same for each ladder gap (r0's gap minus r1's gap under shared query resamples).

Legs (each ``pass`` / ``fail`` / ``inconclusive`` by :func:`ctxrel.stats.separates`, read on the mean of the two
replicates' grades):

* ``ladder_g3_g2`` — mean grade of silver grade-3 chunks minus silver grade-2 chunks > 2 x its floor, interval wholly
  above 0. This is the GRADED leg: a judge that only tells relevant from garbage fails here.
* ``ladder_g2_random`` — silver grade-2 chunks minus random other-document chunks, same rule.
* ``planted_vs_real`` — the real arm's per-query mean minus the planted arm's > 2 x the mean-grade floor, interval
  wholly above 0; the OPERATING verdict of the planted arm read against the real arm (:func:`compare`, 1 x the floor)
  is reported beside it and must be ``worse``.
* ``planted_share_le1`` — the share of planted chunks graded <= 1 is >= 0.90 (``fail`` when its Wilson upper bound is
  below 0.90).

Strata (``strata_legs``): every language pair and every question language gets its OWN noise floor and its own planted
drop read against it; a stratum with fewer than 20 SCORED queries (real and planted mean present in both replicates)
is ``report-only``. The strata never change the pooled verdict (a stratum that fails is a named finding for the
reader, who takes strata before the pooled figure, R-114-5/6).

The whole rule, in this order:

1. NO READING — more than 2 % of the needed views lack a dual grade in either replicate; or fewer than 95 % of the
   queries with a kept list are SCORED (a query is scored only when every kept chunk of its real AND its planted list
   has a dual grade in BOTH replicates: at 38 chunks a list a view loss under 2 % can still unscore most queries, and
   the queries that survive a persistent view failure are not a random sample). Nothing is computed from a partial
   store.
2. FAIL — any leg fails.
3. NO READING — any leg is inconclusive; or a simulated P(same verdict) is below 0.95 (the whole calibration verdict,
   the known-good ladder's verdict, the known-bad planted arm's verdict; 200 query-resampled reruns with the floors
   held fixed); or the two replicates read alone do not both reach the pooled verdict; or the NEGATIVE CONTROL passes.
4. PASS — otherwise.

The negative control is the judge's OWN grades reassigned to views by ONE random permutation of the shared view ids,
applied to both replicates (a synthesized output of the same judge: the grade histogram and the replicate noise are
kept — each view carries another view's pair of replicate grades — and the relation to the passages is destroyed).
The rule must not PASS on it (``refused``); the control's verdict and each of its legs' verdicts are printed, so a
reader sees which legs fail on this data when the relation is gone and which only lose their conclusion.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from ctxrel import c1judge as J
from ctxrel import score as S
from ctxrel import stats as ST
from ctxrel.arms import Plant, SilverChunk, SilverItem
from ctxrel.pack import KeptList
from ctxrel.store import JudgementStore
from ctxrel.templates import Template
from ctxrel.view import chunk_view

SEED = ST.DEFAULT_SEED
LEG_ORDER = ("ladder_g3_g2", "ladder_g2_random", "planted_vs_real", "planted_share_le1")


@dataclass(frozen=True)
class Bars:
    #: a must-separate difference exceeds this multiple of its own noise floor
    sep_mult: float = 2.0
    #: the share of planted chunks graded <= ``le1`` that the judge must reach
    planted_le1_share: float = 0.90
    le1: float = 1.0
    #: R-129-13 C4 floor
    p_same: float = 0.95
    #: above this share of needed views without a dual grade there is no reading
    max_ungraded_share: float = 0.02
    #: below this share of SCORED queries (real and planted mean present in both replicates) there is no reading
    min_scored_query_share: float = 0.95
    #: a stratum (language pair, question language) is read on its own only with at least this many SCORED queries
    min_stratum: int = 20


def operating_verdict(delta: float, lo: float, hi: float, noise_floor: float) -> str:
    """better | worse | no_difference for (candidate - baseline) on a higher-is-better metric (kmeval's rule: the
    95 % interval wholly on one side of 0 AND |delta| beyond the noise floor)."""
    if lo > 0 and delta > noise_floor:
        return "better"
    if hi < 0 and -delta > noise_floor:
        return "worse"
    return "no_difference"


def compare(
    candidate: Mapping[str, float],
    baseline: Mapping[str, float],
    *,
    noise_floor: float,
    n: int = ST.DEFAULT_RESAMPLES,
    seed: int = SEED,
    lower_is_better: bool = False,
) -> dict[str, Any]:
    """The OPERATING comparison of two arms' per-unit values (per-query mean grade; per-answer uptake with
    ``lower_is_better``): the verdict a lever change is read by once the card passes."""
    pd = ST.paired_delta(candidate, baseline, n, seed)
    sign = -1.0 if lower_is_better else 1.0
    lo, hi = (pd.lo, pd.hi) if sign > 0 else (-pd.hi, -pd.lo)
    return {
        "verdict": operating_verdict(sign * pd.delta, lo, hi, noise_floor),
        "delta": pd.delta,
        "lo": pd.lo,
        "hi": pd.hi,
        "n": pd.n,
        "noise_floor": noise_floor,
    }


# ------------------------------------------------------------------------------------------------ per-query records


@dataclass(frozen=True)
class QRec:
    """One query's numbers under one grade map: the unit every bootstrap resamples."""

    qid: str
    real: float | None
    bad: float | None
    planted: tuple[float, ...]
    g3: tuple[float, ...]
    g2: tuple[float, ...]
    rnd: tuple[float, ...]


def _vid(query: str, text: str) -> str | None:
    try:
        return chunk_view(query, text).view_id
    except ValueError:
        return None


def _list_mean(lst: KeptList, g: Mapping[str, float]) -> float | None:
    if not lst.chunks:
        return None
    vals: list[float] = []
    for c in lst.chunks:
        vid = _vid(lst.query, c.text)
        if vid is None or vid not in g:
            return None
        vals.append(g[vid])
    return sum(vals) / len(vals)


def _recs(
    lists: Sequence[KeptList],
    bad: Sequence[KeptList],
    plants: Sequence[Plant],
    ladder: Sequence[SilverItem],
    g: Mapping[str, float],
) -> list[QRec]:
    bad_by = {b.qid: b for b in bad}
    plant_ranks: dict[str, set[int]] = {}
    for p in plants:
        plant_ranks.setdefault(p.qid, set()).add(p.rank)
    lad: dict[str, dict[str, list[float]]] = {}
    for it in ladder:
        vid = _vid(it.query, it.text)
        if vid is not None and vid in g:
            lad.setdefault(it.qid, {}).setdefault(it.cls, []).append(g[vid])
    out: list[QRec] = []
    for lst in sorted(lists, key=lambda x: x.qid):
        b = bad_by.get(lst.qid)
        planted: list[float] = []
        if b is not None:
            for c in b.ranked():
                if c.rank in plant_ranks.get(lst.qid, ()):
                    vid = _vid(b.query, c.text)
                    if vid is not None and vid in g:
                        planted.append(g[vid])
        cls = lad.get(lst.qid, {})
        out.append(
            QRec(
                qid=lst.qid,
                real=_list_mean(lst, g),
                bad=_list_mean(b, g) if b is not None else None,
                planted=tuple(planted),
                g3=tuple(cls.get("g3", ())),
                g2=tuple(cls.get("g2", ())),
                rnd=tuple(cls.get("random", ())),
            )
        )
    return out


@dataclass(frozen=True)
class Floors:
    mean: float | None
    g3_g2: float | None
    g2_rnd: float | None


def _gap_floor(
    recs0: Sequence[QRec], recs1: Sequence[QRec], hi: str, lo: str, n: int, seed: int
) -> float | None:
    if not recs0:
        return None
    idx = ST.cluster_idx(len(recs0), n, seed)
    d0 = ST.gap_dist(
        ST.class_sums([getattr(r, hi) for r in recs0]),
        ST.class_sums([getattr(r, lo) for r in recs0]),
        idx,
    )
    d1 = ST.gap_dist(
        ST.class_sums([getattr(r, hi) for r in recs1]),
        ST.class_sums([getattr(r, lo) for r in recs1]),
        idx,
    )
    return ST.nan_floor(d0 - d1)


def _real_map(recs: Sequence[QRec]) -> dict[str, float]:
    return {r.qid: r.real for r in recs if r.real is not None}


def _floors(recs0: Sequence[QRec], recs1: Sequence[QRec], n: int, seed: int) -> Floors:
    a, b = _real_map(recs0), _real_map(recs1)
    mean = ST.floor_value(ST.shared_diffs(a, b), n, seed) if set(a) & set(b) else None
    return Floors(
        mean=mean,
        g3_g2=_gap_floor(recs0, recs1, "g3", "g2", n, seed + 101),
        g2_rnd=_gap_floor(recs0, recs1, "g2", "rnd", n, seed + 202),
    )


def _ladder_leg(
    recs: Sequence[QRec], hi: str, lo: str, floor: float | None, bars: Bars, n: int, seed: int
) -> dict[str, Any]:
    his = ST.class_sums([getattr(r, hi) for r in recs])
    los = ST.class_sums([getattr(r, lo) for r in recs])
    point = ST.gap_point(his, los)
    ci = ST.nan_ci(ST.gap_dist(his, los, ST.cluster_idx(len(recs), n, seed))) if recs else None
    leg: dict[str, Any] = {
        "gap": point,
        "lo": ci[0] if ci else None,
        "hi": ci[1] if ci else None,
        "noise_floor": floor,
        "threshold": bars.sep_mult * floor if floor is not None else None,
        "n_hi": int(his.counts.sum()),
        "n_lo": int(los.counts.sum()),
    }
    if point is None or ci is None or floor is None:
        leg["verdict"] = "inconclusive"
    else:
        leg["verdict"] = ST.separates(
            delta=point, lo=ci[0], hi=ci[1], threshold=bars.sep_mult * floor
        )
    return leg


def _legs(recs: Sequence[QRec], floors: Floors, bars: Bars, n: int, seed: int) -> dict[str, Any]:
    legs: dict[str, Any] = {
        "ladder_g3_g2": _ladder_leg(recs, "g3", "g2", floors.g3_g2, bars, n, seed + 1),
        "ladder_g2_random": _ladder_leg(recs, "g2", "rnd", floors.g2_rnd, bars, n, seed + 2),
    }
    d = np.asarray(
        [r.real - r.bad for r in recs if r.real is not None and r.bad is not None], dtype=np.float64
    )
    if len(d) == 0 or floors.mean is None:
        legs["planted_vs_real"] = {
            "verdict": "inconclusive",
            "operating_verdict": "no_difference",
            "better_direction_verdict": "no_difference",
            "drop": None,
            "lo": None,
            "hi": None,
            "noise_floor": floors.mean,
            "threshold": None,
            "n": int(len(d)),
        }
    else:
        pd = ST.delta_ci(d, n, seed + 3)
        thr = bars.sep_mult * floors.mean
        legs["planted_vs_real"] = {
            "verdict": ST.separates(delta=pd.delta, lo=pd.lo, hi=pd.hi, threshold=thr),
            # candidate = the planted arm, baseline = the real arm (the known-worse direction)
            "operating_verdict": operating_verdict(-pd.delta, -pd.hi, -pd.lo, floors.mean),
            # candidate = the real arm, baseline = the planted arm (the known-better direction)
            "better_direction_verdict": operating_verdict(pd.delta, pd.lo, pd.hi, floors.mean),
            "drop": pd.delta,
            "lo": pd.lo,
            "hi": pd.hi,
            "noise_floor": floors.mean,
            "threshold": thr,
            "n": pd.n,
        }
    planted = [g for r in recs for g in r.planted]
    k = sum(1 for g in planted if g <= bars.le1)
    w_lo, w_hi = ST.wilson(k, len(planted))
    share = k / len(planted) if planted else None
    if share is None:
        v = "inconclusive"
    elif share >= bars.planted_le1_share:
        v = "pass"
    elif w_hi < bars.planted_le1_share:
        v = "fail"
    else:
        v = "inconclusive"
    legs["planted_share_le1"] = {
        "verdict": v,
        "share": share,
        "k": k,
        "n": len(planted),
        "wilson_lo": w_lo,
        "wilson_hi": w_hi,
        "bar": bars.planted_le1_share,
    }
    return legs


def _verdict_of(legs: Mapping[str, Any]) -> str:
    vs = [legs[k]["verdict"] for k in LEG_ORDER]
    if "fail" in vs:
        return "FAIL"
    if "inconclusive" in vs:
        return "NO READING"
    return "PASS"


def _p_same(
    recs: Sequence[QRec],
    floors: Floors,
    bars: Bars,
    observed: Mapping[str, str],
    n_outer: int,
    n_inner: int,
    seed: int,
) -> dict[str, float]:
    """Share of ``n_outer`` simulated reruns (query resamples, floors held fixed, the WHOLE rule re-applied) whose
    verdict equals the observed one — for the calibration verdict, for the KNOWN-GOOD case (the silver ladder's
    verdict: both ladder legs) and for the KNOWN-BAD case (the planted arm's verdict: the drop, the operating verdict
    and the planted share). The last two are different statistics on different legs, never mirror images."""
    rng = np.random.default_rng(seed + 7)
    same = {k: 0 for k in observed}
    for i in range(n_outer):
        pick = rng.integers(0, len(recs), size=len(recs))
        legs = _legs([recs[int(j)] for j in pick], floors, bars, n_inner, seed + 11 + i)
        got = _case_verdicts(legs)
        for k in same:
            same[k] += int(got[k] == observed[k])
    return {k: v / n_outer for k, v in same.items()}


def known_good_word(legs: Mapping[str, Any]) -> str:
    """The known-good case's verdict word: PASS only when both ladder legs pass."""
    a, b = legs["ladder_g3_g2"]["verdict"], legs["ladder_g2_random"]["verdict"]
    if a == b == "pass":
        return "PASS"
    return "NOT-SEPARATED" if "fail" in (a, b) else "INCONCLUSIVE"


def known_bad_word(legs: Mapping[str, Any]) -> str:
    """The known-bad case's verdict word: FAIL (caught) only when the planted arm is caught on every count."""
    p, s = legs["planted_vs_real"], legs["planted_share_le1"]
    caught = p["verdict"] == "pass" and p["operating_verdict"] == "worse" and s["verdict"] == "pass"
    return "FAIL" if caught else "UNDETECTED"


def _case_verdicts(legs: Mapping[str, Any]) -> dict[str, str]:
    return {
        "calibration": _verdict_of(legs),
        "known_better": known_good_word(legs),
        "known_worse": known_bad_word(legs),
    }


def _stratum_legs(
    recs0: Sequence[QRec],
    recs1: Sequence[QRec],
    recs: Sequence[QRec],
    key_of: Mapping[str, str],
    bars: Bars,
    n: int,
    seed: int,
) -> dict[str, Any]:
    """Per stratum: its OWN mean-grade noise floor (r0 vs r1 inside the stratum) and the planted drop read against
    2 x that floor. A stratum with fewer than ``bars.min_stratum`` SCORED queries (the paired count the drop is read
    on: real and planted mean present in both replicates) is ``report-only`` (numbers shown, never a verdict) — its
    query count alone never makes it readable. The three record lists are in the same query order."""
    groups: dict[str, list[int]] = {}
    for i, r in enumerate(recs):
        groups.setdefault(key_of[r.qid], []).append(i)
    out: dict[str, Any] = {}
    for key in sorted(groups):
        idx = groups[key]
        a, b = _real_map([recs0[i] for i in idx]), _real_map([recs1[i] for i in idx])
        nf = ST.floor_value(ST.shared_diffs(a, b), n, seed) if set(a) & set(b) else None
        d = np.asarray(
            [
                recs[i].real - recs[i].bad
                for i in idx
                if recs[i].real is not None and recs[i].bad is not None
            ],
            dtype=np.float64,
        )
        pd = ST.delta_ci(d, n, seed + 3) if len(d) else None
        planted = [g for i in idx for g in recs[i].planted]
        reals = [recs[i].real for i in idx if recs[i].real is not None]
        readable = len(d) >= bars.min_stratum
        if not readable:
            verdict = "report-only"
        elif nf is None or pd is None:
            verdict = "inconclusive"
        else:
            verdict = ST.separates(delta=pd.delta, lo=pd.lo, hi=pd.hi, threshold=bars.sep_mult * nf)
        out[key] = {
            "n": len(idx),
            "n_scored": len(d),
            "readable": readable,
            "mean_grade": sum(reals) / len(reals) if reals else None,
            "noise_floor": nf,
            "drop": pd.delta if pd else None,
            "lo": pd.lo if pd else None,
            "hi": pd.hi if pd else None,
            "planted_le1_share": (
                sum(1 for g in planted if g <= bars.le1) / len(planted) if planted else None
            ),
            "verdict": verdict,
        }
    return out


def _float_map(dg: Mapping[str, S.DualGrade]) -> dict[str, float]:
    return {vid: d.grade for vid, d in dg.items() if d.grade is not None}


def _pooled(g0: Mapping[str, float], g1: Mapping[str, float]) -> dict[str, float]:
    return {vid: (g0[vid] + g1[vid]) / 2.0 for vid in sorted(set(g0) & set(g1))}


def _permuted_pair(
    g0: Mapping[str, float], g1: Mapping[str, float], seed: int
) -> tuple[dict[str, float], dict[str, float]]:
    """The negative control's grade maps: ONE permutation of the view ids graded in both replicates, applied to both.
    Every view then carries another view's PAIR of replicate grades, so the replicate noise (and with it the
    control's own noise floor) is the judge's, while the relation between a grade and its passage is destroyed. Two
    different permutations would add the grade spread itself to the replicate difference and inflate the control's
    floor, so its legs would fail on the threshold rather than on the destroyed relation."""
    ids = sorted(set(g0) & set(g1))
    h = int(hashlib.sha256(f"{seed}|permute|shared".encode()).hexdigest()[:16], 16)
    perm = np.random.default_rng(h).permutation(len(ids))
    src = [ids[int(perm[i])] for i in range(len(ids))]
    return (
        {ids[i]: g0[src[i]] for i in range(len(ids))},
        {ids[i]: g1[src[i]] for i in range(len(ids))},
    )


def needed_views(
    lists: Sequence[KeptList], bad: Sequence[KeptList], ladder: Sequence[SilverItem]
) -> tuple[list[str], int]:
    """(sorted distinct view ids the calibration reads, count of chunks with no viewable text)."""
    ids: set[str] = set()
    defects = 0
    for lst in (*lists, *bad):
        for c in lst.chunks:
            vid = _vid(lst.query, c.text)
            if vid is None:
                defects += 1
            else:
                ids.add(vid)
    for it in ladder:
        vid = _vid(it.query, it.text)
        if vid is None:
            defects += 1
        else:
            ids.add(vid)
    return sorted(ids), defects


def calibrate(
    *,
    store: JudgementStore,
    lists: Sequence[KeptList],
    bad: Sequence[KeptList],
    plants: Sequence[Plant],
    ladder: Sequence[SilverItem],
    templates: Sequence[Template],
    judge_id: str,
    namespaces: tuple[str, str] = ("r0", "r1"),
    bars: Bars | None = None,
    n_boot: int = ST.DEFAULT_RESAMPLES,
    n_outer: int = 200,
    n_inner: int = 1000,
    seed: int = SEED,
    silver_chunks: Sequence[SilverChunk] = (),
    source_types: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The calibration report (JSON-able, byte-deterministic for a frozen store). See the module doc for the rule.
    ``silver_chunks`` (with their documents) and ``source_types`` (qid -> the question's source type) feed the
    judge-side C1 record only (:mod:`ctxrel.c1judge`); they never enter a leg."""
    bars = bars or Bars()
    ns0, ns1 = namespaces
    views, defects = needed_views(lists, bad, ladder)
    dg = {
        ns: S.dual_grades(
            store, namespace=ns, judge_id=judge_id, templates=templates, view_ids=views
        )
        for ns in namespaces
    }
    cov = {
        ns: {
            "views": len(views),
            "graded": sum(1 for d in dg[ns].values() if d.grade is not None),
        }
        for ns in namespaces
    }
    for c in cov.values():
        c["ungraded_share"] = (c["views"] - c["graded"]) / c["views"] if c["views"] else 1.0
    report: dict[str, Any] = {
        "instrument": "ctxrel-calibration-v1",
        "judge_id": judge_id,
        "namespaces": list(namespaces),
        "templates": {t.template_id: t.sha for t in templates},
        "bars": vars(bars),
        "counts": {
            "queries": len(lists),
            "kept_chunks": sum(len(x.chunks) for x in lists),
            "planted_chunks": len(plants),
            "ladder_items": {
                cls: sum(1 for it in ladder if it.cls == cls) for cls in ("g3", "g2", "random")
            },
            "defect_chunks": defects,
        },
        "coverage": {
            "by_namespace": cov,
            "ungraded_share": max(c["ungraded_share"] for c in cov.values()),
        },
        "template_agreement": {ns: J.agreement(dg[ns]) for ns in namespaces},
        "reasons": [],
    }
    if report["coverage"]["ungraded_share"] > bars.max_ungraded_share:
        report["verdict"] = "NO READING"
        report["reasons"].append(
            f"ungraded share {report['coverage']['ungraded_share']:.4f} exceeds "
            f"{bars.max_ungraded_share} — nothing is computed from a partial store"
        )
        report["legs"] = {}
        return report

    g0, g1 = _float_map(dg[ns0]), _float_map(dg[ns1])
    recs0 = _recs(lists, bad, plants, ladder, g0)
    recs1 = _recs(lists, bad, plants, ladder, g1)
    recs = _recs(lists, bad, plants, ladder, _pooled(g0, g1))

    # the QUERY gate: the view gate above can be met while most queries are unscored (a query needs every chunk)
    with_list = {x.qid for x in lists if x.chunks}
    scored = sum(
        1
        for r0, r1 in zip(recs0, recs1, strict=True)
        if r0.qid in with_list and None not in (r0.real, r0.bad, r1.real, r1.bad)
    )
    share = scored / len(with_list) if with_list else 0.0
    report["coverage"].update(
        {"queries": len(with_list), "queries_scored": scored, "scored_query_share": share}
    )
    if share < bars.min_scored_query_share:
        report["verdict"] = "NO READING"
        report["reasons"].append(
            f"scored queries {scored} of {len(with_list)} (share {share:.4f}) below "
            f"{bars.min_scored_query_share} — a query is scored only when every kept chunk of its real and planted "
            "list has a dual grade in both namespaces; the queries that survive are not a random sample"
        )
        report["legs"] = {}
        return report

    floors = _floors(recs0, recs1, n_boot, seed)
    legs = _legs(recs, floors, bars, n_boot, seed)
    legs_verdict = _verdict_of(legs)

    a, b = _real_map(recs0), _real_map(recs1)
    nf = ST.noise_floor(a, b, n_boot, seed) if set(a) & set(b) else None
    report["noise_floor"] = {
        "mean_grade": {"value": nf.value, "lo": nf.lo, "hi": nf.hi, "n": nf.n} if nf else None,
        "g3_g2": floors.g3_g2,
        "g2_random": floors.g2_rnd,
        "replicate_namespace": ns1,
    }
    report["legs"] = legs
    report["legs_verdict"] = legs_verdict
    report["judge_side_c1"] = J.judge_side_c1(
        ladder=ladder,
        silver_chunks=silver_chunks,
        lists=lists,
        grades=_pooled(g0, g1),
        dual=dg,
        source_types=source_types,
    )
    report["strata_legs"] = {
        "by_pair": _stratum_legs(
            recs0, recs1, recs, {x.qid: x.pair for x in lists}, bars, n_boot, seed
        ),
        "by_language": _stratum_legs(
            recs0, recs1, recs, {x.qid: x.language for x in lists}, bars, n_boot, seed
        ),
    }
    report["strata"] = {
        ns: {
            arm: S.summarise({x.qid: S.score_list(x, dg[ns]) for x in arm_lists}, arm_lists)
            for arm, arm_lists in (("real", lists), ("planted", bad))
        }
        for ns in namespaces
    }

    rerun = {
        ns0: _verdict_of(_legs(recs0, floors, bars, n_boot, seed)),
        ns1: _verdict_of(_legs(recs1, floors, bars, n_boot, seed)),
    }
    observed = _case_verdicts(legs)
    ps = _p_same(recs, floors, bars, observed, n_outer, n_inner, seed)
    report["repeatability"] = {
        "n_outer": n_outer,
        "n_inner": n_inner,
        "observed": observed,
        "p_same_calibration": ps["calibration"],
        "p_same_known_better": ps["known_better"],
        "p_same_known_worse": ps["known_worse"],
        "rerun": rerun,
        "rerun_same": all(v == legs_verdict for v in rerun.values()),
    }

    p0, p1 = _permuted_pair(g0, g1, seed)
    c0 = _recs(lists, bad, plants, ladder, p0)
    c1 = _recs(lists, bad, plants, ladder, p1)
    c_floors = _floors(c0, c1, n_boot, seed)
    c_legs = _legs(_recs(lists, bad, plants, ladder, _pooled(p0, p1)), c_floors, bars, n_boot, seed)
    c_verdict = _verdict_of(c_legs)
    report["negative_control"] = {
        "what": (
            "the judge's own grades reassigned to views by one permutation of the shared view ids, applied to both "
            "replicates (replicate noise kept, the relation to the passages destroyed)"
        ),
        "legs": c_legs,
        "noise_floor": {
            "mean_grade": c_floors.mean,
            "g3_g2": c_floors.g3_g2,
            "g2_random": c_floors.g2_rnd,
        },
        "verdict": c_verdict,
        #: the rule's criterion, and the one the evidence line prints: the control must not PASS
        "refused": c_verdict != "PASS",
    }

    reasons: list[str] = report["reasons"]
    for name in LEG_ORDER:
        if legs[name]["verdict"] != "pass":
            reasons.append(f"leg {name}: {legs[name]['verdict']}")
    if legs["planted_vs_real"]["operating_verdict"] != "worse":
        reasons.append(
            "the planted arm does not read worse than the real arm under the operating rule"
        )
    verdict = legs_verdict
    if verdict == "PASS" and legs["planted_vs_real"]["operating_verdict"] != "worse":
        verdict = "NO READING"
    if verdict == "PASS":
        rp = report["repeatability"]
        for key in ("p_same_calibration", "p_same_known_better", "p_same_known_worse"):
            if rp[key] < bars.p_same:
                reasons.append(f"{key} {rp[key]:.3f} below {bars.p_same}")
                verdict = "NO READING"
        if not rp["rerun_same"]:
            reasons.append(f"the replicates read alone disagree with the pooled verdict: {rerun}")
            verdict = "NO READING"
        if not report["negative_control"]["refused"]:
            reasons.append(
                "the negative control (permuted grades) passes: the rule cannot fail on this data"
            )
            verdict = "NO READING"
    report["verdict"] = verdict
    return report


def digest(report: Mapping[str, Any]) -> str:
    """sha256 of the canonical JSON of a report (two calibrations of one frozen store must agree byte for byte)."""
    raw = json.dumps(report, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _num(x: float | None, nd: int = 4) -> str:
    return "n/a" if x is None else repr(round(float(x), nd))


def artifact_lines(report: Mapping[str, Any]) -> dict[str, list[str]]:
    """The card's evidence files as lines (ids and counts only). Each keyed line is printed exactly once; the
    known-good line carries a pass word only when the ladder passes, the known-bad line a fail word only when the
    planted arm is caught on every count (the lint reads the words)."""
    legs = report.get("legs") or {}
    c3: list[str] = []
    c4: list[str] = []
    if not legs:
        c3.append(
            f"ctxrel C3 calibration verdict: {report['verdict']} ({'; '.join(report['reasons'])})"
        )
        return {"c3-verdicts.txt": c3, "c4-repeat.txt": c4}
    a, b = legs["ladder_g3_g2"], legs["ladder_g2_random"]
    lad = known_good_word(legs)
    c3.append(
        f"ctxrel C3 known-good silver ladder: verdict={lad} g3_minus_g2={_num(a['gap'])} "
        f"(threshold {_num(a['threshold'])}, interval {_num(a['lo'])}..{_num(a['hi'])}, n_g3={a['n_hi']}, "
        f"n_g2={a['n_lo']}) g2_minus_random={_num(b['gap'])} (threshold {_num(b['threshold'])}, interval "
        f"{_num(b['lo'])}..{_num(b['hi'])}, n_random={b['n_lo']})"
    )
    p, s = legs["planted_vs_real"], legs["planted_share_le1"]
    cov = report["coverage"]
    c3.append(
        f"ctxrel C3 known-bad planted arm read against the real arm: verdict={known_bad_word(legs)} "
        f"operating={p['operating_verdict']} drop={_num(p['drop'])} (threshold {_num(p['threshold'])}, interval "
        f"{_num(p['lo'])}..{_num(p['hi'])}, n={p['n']}) planted_le1_share={_num(s['share'])} (k={s['k']}, "
        f"n={s['n']}, bar {s['bar']}) queries_scored={cov['queries_scored']} of {cov['queries']}"
    )
    nc = report["negative_control"]
    c3.append(
        f"ctxrel C3 negative control permuted grades: control_verdict={nc['verdict'].replace(' ', '-')} "
        f"refused={nc['refused']} (the rule requires that the control does not pass) legs "
        + " ".join(f"{k}={nc['legs'][k]['verdict']}" for k in LEG_ORDER)
    )
    c3.append(f"ctxrel C3 calibration verdict: {report['verdict']}")
    for r in report["reasons"]:
        c3.append(f"ctxrel C3 reason: {r}")
    rp = report["repeatability"]
    obs = rp["observed"]
    c4.append(
        f"ctxrel C4 P_same known-better = {_num(rp['p_same_known_better'], 3)} (the known-good case, the silver "
        f"ladder's verdict over both ladder legs: {obs['known_better']}; {rp['n_outer']} query-resampled reruns)"
    )
    c4.append(
        f"ctxrel C4 P_same known-worse = {_num(rp['p_same_known_worse'], 3)} (the known-bad case, the planted arm's "
        f"verdict over the drop, the operating verdict and the planted share: {obs['known_worse']}; "
        f"{rp['n_outer']} query-resampled reruns)"
    )
    c4.append(f"ctxrel C4 P_same calibration verdict = {_num(rp['p_same_calibration'], 3)}")
    c4.append(
        "ctxrel C4 rerun per-namespace verdicts: "
        + " ".join(f"{ns}={v.replace(' ', '-')}" for ns, v in sorted(rp["rerun"].items()))
        + f" pooled={report['legs_verdict'].replace(' ', '-')} same={rp['rerun_same']}"
    )
    nf = report["noise_floor"]["mean_grade"]
    if nf:
        c4.append(
            f"ctxrel C4 noise floor of the per-query mean grade = {_num(nf['value'])} (95% {_num(nf['lo'])}.."
            f"{_num(nf['hi'])}, n={nf['n']}); the replicate was judged afresh under namespace "
            f"{report['noise_floor']['replicate_namespace']}"
        )
    return {
        "c3-verdicts.txt": c3,
        "c4-repeat.txt": c4,
        "c1-judge.txt": J.c1_lines(report["judge_side_c1"]),
    }


def write_artifacts(report: Mapping[str, Any], out_dir: Path) -> None:
    """Write ``calibration.json``, ``c3-verdicts.txt``, ``c4-repeat.txt``, ``c1-judge.txt`` and ``digest.txt`` (no
    corpus text). ``c1-judge.txt`` exists only when a reading was taken (the gates passed)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "calibration.json").write_text(
        json.dumps(report, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    for name, lines in artifact_lines(report).items():
        (out_dir / name).write_text("".join(ln + "\n" for ln in lines), encoding="utf-8")
    (out_dir / "digest.txt").write_text(
        f"ctxrel calibration report digest sha256={digest(report)}\n", encoding="utf-8"
    )
