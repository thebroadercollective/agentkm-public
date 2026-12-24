"""Calibration readings (DESIGN §7.3, §11; plan Rev 2 §8 P6) over runs already in the kmeval store.

Subcommands (``python -m kmeval.calibrate …``):

- ``replicates --a RUN --b RUN --suite S``: two runs of the SAME model on the same pack, giving per
  language and overall the noise floor (95th percentile of |Δ mean| over paired resamples, with a
  nested-bootstrap interval), the paired SD, the MDD (alpha 0.05, power 0.8), the means, the paired Δ with
  its CI and the verdict the rule gives (it must be ``no_difference``).
- ``fresh-judge --run RUN --suite S --salt X``: re-score one suite into a NEW, non-current scoring whose judge
  cache namespace is salted, so every judgement is made afresh (the cache-off repeatability arm).
- ``judge-repeat --s1 SCORING --s2 SCORING --suite S``: item-label agreement between two scorings of one run
  (every judge-label leaf compared), plus the share of units whose headline score is identical.
- ``c1 --run RUN --suite S --copy PATH``: the C1 irrelevance audit. In a COPY of the store, the run's
  delivered outputs get rendering-only perturbations (every object's key order reversed; generate answer
  markdown with a trailing space on each line and extra blank lines) and the suite is re-scored there into a
  new non-current scoring, which is then compared with the original as a replicate pair.
- ``arm --test RUN --a RUN --b RUN --suite S --noise-json FILE``: a test arm (the known-bad arm) against
  both replicates on the shared units. It gives the verdict against each (C3) and, by resampling the shared
  units (or clusters), the probability that a rerun gives the same verdict (C4): P_SAME_KNOWN_WORSE from
  test-vs-A and P_SAME_KNOWN_BETTER from B-vs-test.

Every reading is a JSON document on stdout. Seeds are fixed (1390): a reading is reproducible from the store.
No model or network access, except ``fresh-judge``, which calls the judge exactly as a scoring does.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from kmeval import db
from kmeval.registry import SUITES, metric
from kmeval.scoring.core import current_scoring, disqualifier_counts, unit_clusters, unit_scores
from kmeval.stats.bootstrap import (
    DEFAULT_SEED,
    cluster_arrays,
    mdd,
    noise_floor,
    paired_bootstrap_delta,
    paired_sd,
    resample_cluster_means,
    resample_means,
)
from kmeval.stats.verdict import verdict

LANGS = ("en", "ru", "zh", "all")


def _scoring(conn: sqlite3.Connection, run_or_scoring: str) -> str:
    row = conn.execute("SELECT id FROM scorings WHERE id = ?", (run_or_scoring,)).fetchone()
    if row is not None:
        return str(row["id"])
    sid = current_scoring(conn, run_or_scoring)
    if sid is None:
        raise SystemExit(f"{run_or_scoring}: neither a scoring id nor a run with a current scoring")
    return sid


def _clusters(conn: sqlite3.Connection, sids: Sequence[str], suite: str, lang: str) -> dict[str, str] | None:
    out: dict[str, str] = {}
    for s in reversed(list(sids)):
        out.update(unit_clusters(conn, s, suite, lang))
    return out or None


def _cover(cl: Mapping[str, str] | None, units: set[str]) -> dict[str, str] | None:
    return None if cl is None else {u: cl.get(u, f"unit:{u}") for u in units}


def _r(x: float | None, k: int = 4) -> float | None:
    return None if x is None else round(float(x), k)


# ---------------------------------------------------------------------------------------------- replicates


def replicates(conn: sqlite3.Connection, a: str, b: str, suite: str) -> dict[str, Any]:
    sa, sb = _scoring(conn, a), _scoring(conn, b)
    direction = metric(suite, SUITES[suite].headline).direction
    out: dict[str, Any] = {
        "suite": suite,
        "headline": SUITES[suite].headline,
        "scorings": [sa, sb],
        "disqualifiers": {
            "a": disqualifier_counts(conn, sa, suite),
            "b": disqualifier_counts(conn, sb, suite),
        },
        "by_language": {},
    }
    for lang in LANGS:
        ua, ub = unit_scores(conn, sa, suite, lang), unit_scores(conn, sb, suite, lang)
        shared = set(ua) & set(ub)
        if len(shared) < 2:
            continue
        cl = _cover(_clusters(conn, [sa, sb], suite, lang), shared)
        a_s = {u: ua[u] for u in shared}
        b_s = {u: ub[u] for u in shared}
        nf = noise_floor(a_s, b_s, clusters=cl)
        psd = paired_sd(a_s, b_s)
        n_eff = len(set(cl.values())) if cl else len(shared)
        # MDD on the bootstrap unit: clusters (batches) for a clustered suite, so it is not overstated.
        if cl:
            sums, counts = cluster_arrays(
                sorted(shared), np.array([a_s[u] - b_s[u] for u in sorted(shared)]), cl
            )
            cm = sums / counts
            psd_eff = float(np.std(cm, ddof=1)) if len(cm) > 1 else 0.0
        else:
            psd_eff = psd
        md = mdd(psd_eff, n_eff)
        pd = paired_bootstrap_delta(a_s, b_s, clusters=cl)
        out["by_language"][lang] = {
            "n_units": len(shared),
            "n_clusters": n_eff if cl else None,
            "mean_a": _r(float(np.mean(list(a_s.values())))),
            "mean_b": _r(float(np.mean(list(b_s.values())))),
            "delta": _r(pd.delta),
            "delta_ci": [_r(pd.lo), _r(pd.hi)],
            "noise_floor": _r(nf.value),
            "noise_floor_ci": [_r(nf.lo), _r(nf.hi)],
            "paired_sd_unit": _r(psd),
            "paired_sd_bootstrap_unit": _r(psd_eff),
            "mdd": _r(md),
            "identical_unit_share": _r(sum(1 for u in shared if a_s[u] == b_s[u]) / len(shared)),
            "verdict_a_vs_b": verdict(pd.delta, pd.lo, pd.hi, nf.value, md, direction=direction),
        }
    return out


# ---------------------------------------------------------------------------------------------- judge


def _leaves(x: Any, path: str = "") -> dict[str, Any]:
    if isinstance(x, dict):
        out: dict[str, Any] = {}
        for k, v in x.items():
            out.update(_leaves(v, f"{path}.{k}"))
        return out
    if isinstance(x, list):
        out = {}
        for i, v in enumerate(x):
            out.update(_leaves(v, f"{path}[{i}]"))
        return out
    return {path: x}


#: judge-label leaf names that are free text (reasons, quotes); excluded from label agreement
_TEXT_LEAVES = frozenset(
    {
        "reason",
        "reasons",
        "rationale",
        "quote",
        "quotes",
        "evidence",
        "explanation",
        "note",
        "notes",
        "comment",
    }
)


def _is_text_leaf(path: str) -> bool:
    """Free text, or an identifier (``id`` / ``*_id``): ids always agree and would inflate the agreement."""
    last = path.rsplit(".", 1)[-1].split("[", 1)[0].lower()
    return last == "id" or last.endswith("_id") or last in _TEXT_LEAVES


def judge_repeat(conn: sqlite3.Connection, s1: str, s2: str, suite: str) -> dict[str, Any]:
    rows: dict[str, dict[str, dict[str, Any]]] = {}
    for sid in (s1, s2):
        rows[sid] = {
            r["unit_id"]: {
                "lang": r["language"],
                "judge": json.loads(r["judge"]) if r["judge"] else None,
                "score": r["score"],
            }
            for r in conn.execute(
                "SELECT unit_id, language, judge, score FROM item_results WHERE scoring_id=? AND suite=?",
                (sid, suite),
            )
        }
    shared = sorted(set(rows[s1]) & set(rows[s2]))
    per: dict[str, dict[str, int]] = {
        lg: {"leaves": 0, "agree": 0, "units": 0, "same_score": 0} for lg in LANGS
    }
    disagree_examples: list[str] = []
    for u in shared:
        r1, r2 = rows[s1][u], rows[s2][u]
        if r1["judge"] is None and r2["judge"] is None:
            continue
        l1 = {k: v for k, v in _leaves(r1["judge"]).items() if not _is_text_leaf(k)}
        l2 = {k: v for k, v in _leaves(r2["judge"]).items() if not _is_text_leaf(k)}
        keys = set(l1) | set(l2)
        agree = sum(1 for k in keys if l1.get(k, object()) == l2.get(k, object()))
        for lg in (r1["lang"], "all"):
            p = per[lg]
            p["leaves"] += len(keys)
            p["agree"] += agree
            p["units"] += 1
            p["same_score"] += int(r1["score"] == r2["score"])
        if agree < len(keys) and len(disagree_examples) < 20:
            disagree_examples.append(u)
    return {
        "suite": suite,
        "scorings": [s1, s2],
        "by_language": {
            lg: {
                "units": p["units"],
                "label_leaves": p["leaves"],
                "label_agreement": _r(p["agree"] / p["leaves"]) if p["leaves"] else None,
                "same_unit_score_share": _r(p["same_score"] / p["units"]) if p["units"] else None,
            }
            for lg, p in per.items()
            if p["units"]
        },
        "disagreeing_units_sample": disagree_examples,
    }


def fresh_judge(run_id: str, suite: str, salt: str, make_current: bool = False) -> str:
    """Score ``suite`` of ``run_id`` into a new NON-current scoring with a salted judge cache namespace."""
    import importlib

    from kmeval.packs import Pack
    from kmeval.runner import common
    from kmeval.runner.worker import isolate_environment
    from kmeval.scoring import score_run

    rdir = common.run_dir(run_id)
    spec = common.RunSpec.read(rdir)
    os.environ["KM_TOML"] = spec.km_toml
    os.environ["KMEVAL_JUDGE_CACHE_SALT"] = salt
    for note in isolate_environment():
        print(note, file=sys.stderr)
    conn = db.connect(common.db_path())
    pack = Pack(common.pack_dir(spec.pack_ids[suite]))
    mod = importlib.import_module(f"kmeval.scoring.{suite}")
    # make_current: the chosen REFERENCE judging of a baseline (review p6r2 MAJOR-R2-1: a baseline's current
    # scoring must not be an outlier judging; the salt namespace is recorded in the calibration provenance)
    return score_run(
        conn, run_id, suite, pack, mod.make_scorer(pack), scoring_id=None, make_current=make_current
    )


# ---------------------------------------------------------------------------------------------- C1


def perturb(x: Any, key: str = "") -> Any:
    """Rendering-only perturbation (C1): reversed key order everywhere, whitespace noise in markdown."""
    if isinstance(x, dict):
        return {k: perturb(x[k], k) for k in reversed(list(x))}
    if isinstance(x, list):
        return [perturb(v, key) for v in x]
    if isinstance(x, str) and key == "markdown":
        return "\n".join(line + " " for line in x.split("\n")).replace("\n \n", "\n \n\n")
    return x


def c1(run_id: str, suite: str, copy: Path) -> dict[str, Any]:
    rep = _rescore_transformed(run_id, suite, copy, lambda _item, out: perturb(out))
    rep["c1"] = rep.pop("transformed")
    return rep


def degrade_arm(
    run_id: str, suite: str, copy: Path, severity: float, seed: int, kind: str | None = None
) -> dict[str, Any]:
    """C3 / C4 known-worse arm (owner ruling R-139-13): the run's OWN outputs with realistic planted
    failures (``kmeval.degrade``) at ``severity``, re-scored in a COPY of the store into a new non-current
    scoring; read it with ``arm --db <copy> --test <degraded_scoring>`` against the replicates."""
    from kmeval.degrade import degrade

    rep = _rescore_transformed(
        run_id, suite, copy, lambda item, out: degrade(suite, out, severity, seed, item, kind)
    )
    rep["degrade"] = {**rep.pop("transformed"), "severity": severity, "seed": seed, "kind": kind or suite}
    rep["degraded_scoring"] = rep["degrade"]["perturbed_scoring"]
    return rep


def _rescore_transformed(
    run_id: str, suite: str, copy: Path, transform: Callable[[str, Any], Any]
) -> dict[str, Any]:
    import importlib

    from kmeval.packs import Pack
    from kmeval.runner import common
    from kmeval.runner.worker import isolate_environment
    from kmeval.scoring import score_run

    spec = common.RunSpec.read(common.run_dir(run_id))
    os.environ["KM_TOML"] = spec.km_toml
    for note in isolate_environment():
        print(note, file=sys.stderr)
    src = db.connect(common.db_path())
    if copy.exists():
        raise SystemExit(f"{copy} exists; a transformed re-score always starts from a fresh copy")
    dst = sqlite3.connect(str(copy))
    src.backup(dst)
    dst.close()
    os.environ["KMEVAL_DB"] = str(copy)  # the judge cache of the copy
    conn = db.connect(copy)
    orig = _scoring(conn, run_id)
    n = 0
    with db.tx(conn):
        for r in conn.execute(
            "SELECT item_id, output FROM item_status WHERE run_id=? AND suite=? AND output IS NOT NULL",
            (run_id, suite),
        ).fetchall():
            conn.execute(
                "UPDATE item_status SET output=? WHERE run_id=? AND suite=? AND item_id=?",
                (
                    json.dumps(transform(r["item_id"], json.loads(r["output"])), ensure_ascii=False),
                    run_id,
                    suite,
                    r["item_id"],
                ),
            )
            n += 1
    pack = Pack(common.pack_dir(spec.pack_ids[suite]))
    mod = importlib.import_module(f"kmeval.scoring.{suite}")
    new = score_run(conn, run_id, suite, pack, mod.make_scorer(pack), scoring_id=None, make_current=False)
    rep = replicates(conn, orig, new, suite)
    rep["transformed"] = {
        "perturbed_items": n,
        "original_scoring": orig,
        "perturbed_scoring": new,
        "copy": str(copy),
    }
    return rep


def rescore_run(run_id: str) -> str:
    """Re-score every suite of a finished run into ONE new current scoring, in this (fresh) process, so the
    scorer and judge code on disk are the ones that run (the API rescore runs in the long-lived API)."""
    import importlib

    from kmeval.packs import Pack
    from kmeval.runner import common
    from kmeval.runner.worker import isolate_environment
    from kmeval.scoring import rescore

    spec = common.RunSpec.read(common.run_dir(run_id))
    os.environ["KM_TOML"] = spec.km_toml
    for note in isolate_environment():
        print(note, file=sys.stderr)
    conn = db.connect(common.db_path())
    suites = json.loads(conn.execute("SELECT suites FROM runs WHERE id=?", (run_id,)).fetchone()["suites"])
    scorers: dict[str, Any] = {}
    for s in suites:
        pack = Pack(common.pack_dir(spec.pack_ids[s]))
        scorers[s] = (pack, importlib.import_module(f"kmeval.scoring.{s}").make_scorer(pack))
    return rescore(conn, run_id, scorers)


# ---------------------------------------------------------------------------------------------- arm (C3 / C4)


MIN_CLUSTERS_FOR_P_SAME = 5
INNER_RESAMPLES = 2_000  # the same n as _verdict_of (MINOR-8)


def _fired(hits: int, n: int, th: Mapping[str, Any] | None) -> bool:
    """The engine's firing rule (issues.engine.run_detectors) for one issue: count > th.count and, when the
    threshold carries a rate, hits / n > th.rate; no threshold = any hit."""
    if th is None:
        return hits > 0
    rate = th.get("rate")
    return hits > int(th.get("count", 0)) and (rate is None or (n > 0 and hits / n > float(rate)))


def _disq(hits_by_issue: Mapping[str, int], n: int, thresholds: Mapping[str, Any]) -> list[str]:
    return sorted(k for k, h in hits_by_issue.items() if _fired(h, n, thresholds.get(k)))


def critical_unit_hits(conn: sqlite3.Connection, scoring_id: str, suite: str) -> dict[str, list[str]]:
    """``{critical issue: [unit ids hit]}`` from the issues table's examples. Exact only while every hit is an
    example (count <= MAX_EXAMPLES, one hit per unit); otherwise ValueError (no silent truncation)."""
    crit = {i.id for i in SUITES[suite].issues if i.severity == "critical"}
    out: dict[str, list[str]] = {}
    for r in conn.execute(
        "SELECT issue_id, count, examples FROM issues WHERE scoring_id=? AND suite=?", (scoring_id, suite)
    ):
        if r["issue_id"] not in crit or not r["count"]:
            continue
        ex = json.loads(r["examples"])
        if len(ex) != int(r["count"]):
            raise ValueError(
                f"{r['issue_id']}: {r['count']} hits but {len(ex)} examples; per-unit hits unknown"
            )
        out[r["issue_id"]] = list(ex)
    return out


def _verdict_of(
    a: Mapping[str, float],
    b: Mapping[str, float],
    cl: Mapping[str, str] | None,
    nf: float | None,
    direction: Any,
    disq_a: Sequence[str] = (),
    disq_b: Sequence[str] = (),
) -> tuple[str, float, float, float]:
    pd = paired_bootstrap_delta(a, b, n=INNER_RESAMPLES, clusters=cl)
    v = verdict(pd.delta, pd.lo, pd.hi, nf, None, disq_a, disq_b, direction=direction)
    return v, pd.delta, pd.lo, pd.hi


def _p_same(
    a: Mapping[str, float],
    b: Mapping[str, float],
    cl: Mapping[str, str] | None,
    nf: float | None,
    direction: Any,
    observed: str,
    hits_a: Mapping[str, Sequence[str]] | None = None,
    hits_b: Mapping[str, Sequence[str]] | None = None,
    thresholds: Mapping[str, Any] | None = None,
    detected: frozenset[str] = frozenset(),
    n_outer: int = 200,
    seed: int = DEFAULT_SEED,
) -> tuple[float, float | None]:
    """Simulated reruns (resamples of the shared units / clusters): the share whose verdict equals
    ``observed`` and, when ``detected`` is given, the share whose verdict is in ``detected``.

    With ``thresholds`` the WHOLE rule is simulated (MAJOR-1): each side's critical-issue hits are recounted
    over the resampled units and fired with the engine's rule; the verdict includes disqualification."""
    units = sorted(set(a) & set(b))
    rng = np.random.default_rng(seed + 7)
    groups: dict[str, list[str]] = {}
    for u in units:
        groups.setdefault(cl[u] if cl else u, []).append(u)
    keys = sorted(groups)
    hit_sets = [{k: set(v) for k, v in (h or {}).items()} for h in (hits_a, hits_b)]
    same = det = 0
    for i in range(n_outer):
        pick = [keys[j] for j in rng.integers(0, len(keys), size=len(keys))]
        aa: dict[str, float] = {}
        bb: dict[str, float] = {}
        cc: dict[str, str] = {}
        counts = [dict.fromkeys(hs, 0) for hs in hit_sets]
        for k_i, g in enumerate(pick):
            for u in groups[g]:
                nu = f"{u}#{k_i}"
                aa[nu], bb[nu], cc[nu] = a[u], b[u], f"{g}#{k_i}"
                for side, hs in enumerate(hit_sets):
                    for iss, us in hs.items():
                        if u in us:
                            counts[side][iss] += 1
        d = np.array([aa[u] - bb[u] for u in sorted(aa)])
        sums, cnts = cluster_arrays(sorted(aa), d, cc)
        dist = (
            resample_cluster_means(sums, cnts, INNER_RESAMPLES, seed + 11 + i)
            if cl
            else resample_means(d, INNER_RESAMPLES, seed + 11 + i)
        )
        lo, hi = float(np.percentile(dist, 2.5)), float(np.percentile(dist, 97.5))
        da: list[str] = []
        dbb: list[str] = []
        if thresholds is not None:
            da = _disq(counts[0], len(aa), thresholds)
            dbb = _disq(counts[1], len(aa), thresholds)
        v = verdict(float(d.mean()), lo, hi, nf, None, da, dbb, direction=direction)
        same += int(v == observed)
        det += int(v in detected)
    return same / n_outer, (det / n_outer if detected else None)


def thresholds_at(block: Mapping[str, Any], n: int) -> dict[str, Any]:
    """A block's issue thresholds re-derived for a run of ``n`` units (its ``threshold_basis``); thresholds
    without a basis are returned as written."""
    th = dict(block.get("issue_thresholds") or {})
    for k, b in (block.get("threshold_basis") or {}).items():
        th[k] = {"count": binom_quantile(n, int(b["hits"]) / int(b["n"]))}
    return th


def arm(
    conn: sqlite3.Connection,
    test: str,
    a: str,
    b: str,
    suite: str,
    noise: Mapping[str, Any],
    thresholds: Mapping[str, Any] | None = None,
    block: Mapping[str, Any] | None = None,
    n_outer: int = 2_000,
) -> dict[str, Any]:
    """The known-bad arm (C3 / C4). With ``thresholds`` (a calibration block's ``issue_thresholds``) the WHOLE
    verdict rule is applied, disqualification included; without, the headline rule only (as recorded)."""
    st, sa, sb = _scoring(conn, test), _scoring(conn, a), _scoring(conn, b)
    direction = metric(suite, SUITES[suite].headline).direction
    whole = thresholds is not None or block is not None
    hits: dict[str, dict[str, list[str]]] = {"test": {}, "a": {}, "b": {}}
    if whole:  # the headline-only path never needs per-unit hits (review p6r2 MINOR-R2-1)
        hits = {k: critical_unit_hits(conn, s, suite) for k, s in (("test", st), ("a", sa), ("b", sb))}
    out: dict[str, Any] = {
        "suite": suite,
        "rule": "whole (headline + calibrated disqualifiers)" if whole else "headline only",
        "scorings": {"test": st, "a": sa, "b": sb},
        "disqualifiers": {
            k: disqualifier_counts(conn, s, suite) for k, s in (("test", st), ("a", sa), ("b", sb))
        },
        "critical_hits": {k: {i: len(v) for i, v in h.items()} for k, h in hits.items()},
        "critical_hit_overlap": {
            k: (len(set.intersection(*(set(v) for v in h.values()))) if len(h) > 1 else None)
            for k, h in hits.items()
        },
        "n_outer": n_outer,
        "by_language": {},
    }
    for lang in LANGS:
        ut, ua, ub = (unit_scores(conn, s, suite, lang) for s in (st, sa, sb))
        shared = set(ut) & set(ua) & set(ub)
        if len(shared) < 2:
            continue
        cl = _cover(_clusters(conn, [sa, sb, st], suite, lang), shared)
        n_groups = len(set(cl.values())) if cl else len(shared)
        t_s, a_s, b_s = ({u: x[u] for u in shared} for x in (ut, ua, ub))
        nf = (noise.get("by_language", {}).get(lang) or {}).get("noise_floor")
        h_t, h_a, h_b = (
            {i: [u for u in v if u in shared] for i, v in hits[k].items()} for k in ("test", "a", "b")
        )
        n = len(shared)
        th = thresholds_at(block, n) if block is not None else (thresholds or {})
        whole = block is not None or thresholds is not None
        dq = {
            k: (_disq({i: len(v) for i, v in h.items()}, n, th) if whole else [])
            for k, h in (("test", h_t), ("a", h_a), ("b", h_b))
        }
        v_ta, d_ta, lo_ta, hi_ta = _verdict_of(t_s, a_s, cl, nf, direction, dq["test"], dq["a"])
        v_tb, d_tb, lo_tb, hi_tb = _verdict_of(t_s, b_s, cl, nf, direction, dq["test"], dq["b"])
        v_bt, d_bt, lo_bt, hi_bt = _verdict_of(b_s, t_s, cl, nf, direction, dq["b"], dq["test"])
        rec: dict[str, Any] = {
            "n_units": n,
            "thresholds_applied": th if whole else None,
            "n_clusters": n_groups if cl else None,
            "noise_floor_full_pack": nf,
            "disqualified": dq,
            "test_vs_a": {"verdict": v_ta, "delta": _r(d_ta), "ci": [_r(lo_ta), _r(hi_ta)]},
            "test_vs_b": {"verdict": v_tb, "delta": _r(d_tb), "ci": [_r(lo_tb), _r(hi_tb)]},
            "b_vs_test": {"verdict": v_bt, "delta": _r(d_bt), "ci": [_r(lo_bt), _r(hi_bt)]},
            "rerun_same_verdict": v_ta == v_tb,
        }
        if n_groups < MIN_CLUSTERS_FOR_P_SAME:
            rec["p_same_known_worse"] = rec["p_same_known_better"] = None
            rec["p_same_note"] = (
                f"only {n_groups} resampling groups (< {MIN_CLUSTERS_FOR_P_SAME}): not computed"
            )
        else:
            bad = frozenset({"worse", "disqualified"})
            good = frozenset({"better", "disqualified"})
            tw = th if whole else None
            ps_w, pd_w = _p_same(t_s, a_s, cl, nf, direction, v_ta, h_t, h_a, tw, bad, n_outer)
            ps_b, pd_b = _p_same(b_s, t_s, cl, nf, direction, v_bt, h_b, h_t, tw, good, n_outer)

            def mc(p: float) -> list[float | None]:
                se = math.sqrt(max(p * (1 - p), 0.0) / n_outer)
                return [_r(max(0.0, p - 1.96 * se), 3), _r(min(1.0, p + 1.96 * se), 3)]

            rec.update(
                {
                    "p_same_known_worse": _r(ps_w, 3),
                    "p_same_known_better": _r(ps_b, 3),
                    "p_same_known_worse_mc95": mc(ps_w),
                    "p_same_known_better_mc95": mc(ps_b),
                    "p_non_no_difference_vs_a": _r(1 - ps_w, 3) if v_ta == "no_difference" else None,
                    "p_detected_known_worse": _r(pd_w, 3),
                    "p_detected_known_better": _r(pd_b, 3),
                }
            )
        out["by_language"][lang] = rec
    return out


# ------------------------------------------------------------------------------------------- MANIFEST block


def binom_quantile(n: int, p: float, q: float = 0.975) -> int:
    """The smallest k with P(X <= k) >= q for X ~ Binomial(n, p) (exact summation; n is a pack size)."""
    if not 0.0 <= p <= 1.0:
        raise ValueError("p must be in [0, 1]")
    cdf = 0.0
    for k in range(n + 1):
        cdf += math.comb(n, k) * p**k * (1 - p) ** (n - k)
        if cdf >= q - 1e-12:
            return k
    return n


def critical_issue_counts(
    conn: sqlite3.Connection, scoring_id: str, suite: str
) -> tuple[dict[str, int], int]:
    """(``{critical issue: count}`` regardless of whether it fired, main units scored) — the block's input
    (MAJOR-3: never the fired ``_disq:`` rows, which vanish once a threshold is in force)."""
    crit = {i.id for i in SUITES[suite].issues if i.severity == "critical"}
    counts = {
        r["issue_id"]: int(r["count"])
        for r in conn.execute(
            "SELECT issue_id, count FROM issues WHERE scoring_id=? AND suite=?", (scoring_id, suite)
        )
        if r["issue_id"] in crit
    }
    n = 0
    for r in conn.execute(
        "SELECT metrics FROM item_results WHERE scoring_id=? AND suite=?", (scoring_id, suite)
    ):
        n += 0 if json.loads(r["metrics"] or "{}").get("canary") else 1
    return counts, n


def calibration_block(
    rep: Mapping[str, Any],
    issue_counts: Sequence[tuple[Mapping[str, int], int]],
    n_pack: int,
    provenance: str,
) -> dict[str, Any]:
    """The pack MANIFEST ``calibration`` from a judge-inclusive replicate reading (API-CONTRACT storage).

    - ``noise_floor[lang]`` = max(the language's own reading, the overall reading x sqrt(n_all / n_lang)):
      one replicate pair moves only a handful of units, so a single language's floor can read near 0 by
      chance while the mean of a third of the units is ~sqrt(3) noisier than the overall mean.
    - ``mdd`` is NOT written (MAJOR-5): a replicate paired SD is judge noise, not the between-model SD the
      "this pack can detect" sentence needs; the UI then says "MDD not calibrated".
    - ``issue_thresholds``: for every CRITICAL issue the incumbent itself hits, ``count`` = the 97.5%
      quantile of Binomial(n_pack, pooled incumbent rate) (MAJOR-2: the predictive bound for a pack-sized
      run, so an incumbent-equal candidate is disqualified with probability <= 2.5%); other critical issues
      keep the default (any hit disqualifies). ``issue_counts`` = per replicate scoring (counts, n units).
    """
    by = rep["by_language"]
    allv = by["all"]
    nf: dict[str, float] = {"all": round(float(allv["noise_floor"]), 4)}
    for lang in ("en", "ru", "zh"):
        if lang not in by:
            continue
        scale = math.sqrt(allv["n_units"] / by[lang]["n_units"])
        nf[lang] = round(max(float(by[lang]["noise_floor"]), float(allv["noise_floor"]) * scale), 4)
    pooled: dict[str, int] = {}
    n_total = 0
    for counts, n in issue_counts:
        n_total += n
        for k, v in counts.items():
            pooled[k] = pooled.get(k, 0) + int(v)
    th: dict[str, Any] = {}
    basis: dict[str, Any] = {}
    rules: list[str] = []
    for k, c in sorted(pooled.items()):
        if c <= 0 or n_total <= 0:
            continue
        p = c / n_total
        q = binom_quantile(n_pack, p)
        th[k] = {"count": q}
        basis[k] = {"hits": c, "n": n_total, "n_pack": n_pack}
        rules.append(
            f"{k}: pooled {c}/{n_total} = {p:.4f}; fires when count > {q} of {n_pack} (Binomial 97.5%)"
        )
    return {
        "noise_floor": nf,
        "issue_thresholds": th,
        "threshold_rules": rules,
        # the pooled incumbent counts behind each threshold, so a run on a SUBSET (a known-bad arm) re-derives
        # the 97.5% quantile at its own size instead of applying the pack-sized count
        "threshold_basis": basis,
        "mdd_note": "not calibrated: a replicate SD is judge noise, not a between-model SD (p6 MAJOR-5)",
        "provenance": provenance,
    }


# ---------------------------------------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m kmeval.calibrate")
    ap.add_argument("--db", default=os.environ.get("KMEVAL_DB", "/srv/kmeval/db/kmeval.sqlite"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("replicates")
    r.add_argument("--a", required=True)
    r.add_argument("--b", required=True)
    r.add_argument("--suite", required=True, choices=list(SUITES))
    f = sub.add_parser("fresh-judge")
    f.add_argument("--run", required=True)
    f.add_argument("--suite", required=True, choices=["extract", "generate"])
    f.add_argument("--salt", required=True)
    f.add_argument("--make-current", action="store_true", help="make this judging the run's current scoring")
    j = sub.add_parser("judge-repeat")
    j.add_argument("--s1", required=True)
    j.add_argument("--s2", required=True)
    j.add_argument("--suite", required=True, choices=list(SUITES))
    dg = sub.add_parser("degrade")
    dg.add_argument("--run", required=True)
    dg.add_argument("--suite", required=True, choices=list(SUITES))
    dg.add_argument("--copy", type=Path, required=True)
    dg.add_argument("--severity", type=float, required=True)
    dg.add_argument("--seed", type=int, default=1390)
    dg.add_argument(
        "--kind", default=None, help="degrader (default: the suite's); extract-judge = judge reliance"
    )
    rs = sub.add_parser("rescore-run")
    rs.add_argument("--run", required=True)
    c = sub.add_parser("c1")
    c.add_argument("--run", required=True)
    c.add_argument("--suite", required=True, choices=list(SUITES))
    c.add_argument("--copy", type=Path, required=True)
    m = sub.add_parser("arm")
    m.add_argument("--test", required=True)
    m.add_argument("--a", required=True)
    m.add_argument("--b", required=True)
    m.add_argument("--suite", required=True, choices=list(SUITES))
    m.add_argument("--noise-json", type=Path, required=True)
    m.add_argument(
        "--block-json", type=Path, help="a calibration block: apply the WHOLE rule with its thresholds"
    )
    m.add_argument("--n-outer", type=int, default=2_000)
    cb = sub.add_parser("block")
    cb.add_argument("--replicates", type=Path, required=True)
    cb.add_argument("--suite", required=True, choices=list(SUITES))
    cb.add_argument("--scorings", required=True, help="comma-separated replicate scorings (issue counts)")
    cb.add_argument("--n-pack", type=int, required=True)
    cb.add_argument("--provenance", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "block":
        rep = json.loads(a.replicates.read_text(encoding="utf-8"))
        bconn = db.connect(a.db)
        counts = [critical_issue_counts(bconn, s.strip(), a.suite) for s in a.scorings.split(",")]
        print(json.dumps(calibration_block(rep, counts, a.n_pack, a.provenance), indent=1))
        return 0
    if a.cmd == "fresh-judge":
        print(json.dumps({"scoring_id": fresh_judge(a.run, a.suite, a.salt, a.make_current)}))
        return 0
    if a.cmd == "rescore-run":
        print(json.dumps({"scoring_id": rescore_run(a.run)}))
        return 0
    if a.cmd == "degrade":
        res = degrade_arm(a.run, a.suite, a.copy, a.severity, a.seed, a.kind)
        print(json.dumps(res, indent=1, ensure_ascii=False))
        return 0
    if a.cmd == "c1":
        print(json.dumps(c1(a.run, a.suite, a.copy), indent=1, ensure_ascii=False))
        return 0
    conn = db.connect(a.db)
    if a.cmd == "replicates":
        res = replicates(conn, a.a, a.b, a.suite)
    elif a.cmd == "judge-repeat":
        res = judge_repeat(conn, a.s1, a.s2, a.suite)
    else:
        blk = json.loads(a.block_json.read_text(encoding="utf-8")) if a.block_json else None
        nj = json.loads(a.noise_json.read_text(encoding="utf-8"))
        res = arm(conn, a.test, a.a, a.b, a.suite, nj, None, blk, a.n_outer)
    print(json.dumps(res, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
