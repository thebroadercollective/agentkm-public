"""C4 repeatability and the known-better / known-worse calibration hooks (plan §5 "Lane DRIVER" row 3; the TEST CARD
template's C3 / C4, ``docs/runbooks/test-card-template.txt``).

A C4 leg is the driver with ``--repeats k`` (k >= 2): each repeat is a FRESH conversation per item on the same serve
(the identity watch voids the leg on a change). From the scored units (:func:`convask.score.score_units`):

* ``noise_floor`` — kmeval's noise floor (95th percentile of |Δ mean| between two replicates, nested-bootstrap CI)
  between repeat pairs of the SAME arm (r0 vs r1, …): the floor the isolation arm's must-separate threshold is
  computed from (the card states the number);
* ``rerun`` — the verdict of each calibration comparison computed on each repeat ALONE; ``same_verdict_share`` =
  share of repeats whose verdict equals repeat 0's (an EXECUTED re-run re-scored to the same verdict);
* ``p_same`` — simulated P(same verdict) under each case (the template's rule: resamples of the shared units, the
  WHOLE verdict rule applied each time, an inconclusive verdict counts as different), for every case of
  :data:`convask.score.COMPARISONS` that carries an expectation: the known-better headline (conv vs isolation,
  pooled AND on the context-dependent follow-ups), the per-metric known-worse cases (planted-omission → completeness,
  planted-unsupported → faithfulness, concatenation → duplicate rate (lower is better) / corrections honoured /
  organisation, Card A and Card B), and the completeness NO-LOSS floor vs concatenation; each at its own metric's
  direction and floor (``case_floors``: the conv arm's measured repeat-pair floor per case; the pooled answer score
  uses ``noise_floor_used``);
* ``deterministic`` — :func:`score_digest` of the scoring twice over frozen inputs (byte-identical required);
* ``comparisons`` — every :data:`convask.score.COMPARISONS` row at the same floors as ``calibration``. The reading's
  runline is two-pass: ``convask.score`` → ``convask.repeat --out c4.json`` → ``convask.score --case-floors c4.json``,
  after which score.json's ``comparisons`` equal this block row for row (Fable r2 N2).

Calibration hooks: :data:`CALIBRATION` names each case, its arms and its expected verdict; :func:`calibration` runs
them on any scored set (a canary, the reading, a C4 leg).
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from convask import arms as AR
from convask import judge as J
from convask.score import COMPARISONS, Comparison, comparisons, floor_for, per_unit

#: The calibration cases = the score report's comparison table (ONE source: :data:`convask.score.COMPARISONS`):
#: every known-better / known-worse / no-loss-floor row; report-only rows carry no expectation and are left out.
CALIBRATION: tuple[Comparison, ...] = tuple(c for c in COMPARISONS if c.role != "report_only")

N_OUTER = 200
INNER = 2000
SEED = 20261108


def _verdict(
    a: Mapping[str, float], b: Mapping[str, float], nf: float | None, direction: str = "higher"
) -> tuple[str, float, float, float]:
    st = J.kmeval("kmeval.stats")
    vd = J.kmeval("kmeval.stats.verdict")
    pd = st.paired_bootstrap_delta(a, b, n=INNER, tolerance=1.0)
    return (
        vd.verdict(pd.delta, pd.lo, pd.hi, nf, None, direction=direction),
        pd.delta,
        pd.lo,
        pd.hi,
    )


def p_same(
    a: Mapping[str, float],
    b: Mapping[str, float],
    nf: float | None,
    observed: str,
    *,
    n_outer: int = N_OUTER,
    seed: int = SEED,
    direction: str = "higher",
) -> float:
    """Share of ``n_outer`` simulated reruns (unit resamples) whose WHOLE verdict equals ``observed``."""
    st = J.kmeval("kmeval.stats")
    vd = J.kmeval("kmeval.stats.verdict")
    units = sorted(set(a) & set(b))
    if not units:
        return 0.0
    d = np.asarray([a[u] - b[u] for u in units], dtype=np.float64)
    rng = np.random.default_rng(seed + 7)
    same = 0
    for i in range(n_outer):
        dd = d[rng.integers(0, len(d), size=len(d))]
        dist = st.resample_means(dd, INNER, seed + 11 + i)
        lo, hi = float(np.percentile(dist, 2.5)), float(np.percentile(dist, 97.5))
        same += int(vd.verdict(float(dd.mean()), lo, hi, nf, None, direction=direction) == observed)
    return same / n_outer


def _maps(
    scored: Sequence[Mapping[str, Any]],
    arm: str,
    task: str,
    repeat: int | None,
    metric: str = "score",
    follow_up_types: Collection[str] | None = None,
) -> dict[str, float]:
    return per_unit(
        scored,
        arm,
        task=task,
        metric=metric,
        followups_only=(task == "answer"),
        repeat=repeat,
        follow_up_types=follow_up_types,
    )


def repeats_of(scored: Sequence[Mapping[str, Any]]) -> list[int]:
    return sorted({int(r["repeat"]) for r in scored})


def noise_floors(
    scored: Sequence[Mapping[str, Any]],
    arms: Sequence[str] = (AR.ARM_CONV, AR.ARM_ISOLATION),
    task: str = "answer",
    metric: str = "score",
    follow_up_types: Collection[str] | None = None,
) -> dict[str, Any]:
    st = J.kmeval("kmeval.stats")
    reps = repeats_of(scored)
    out: dict[str, Any] = {}
    for arm in arms:
        pairs = []
        for r1, r2 in zip(reps, reps[1:], strict=False):
            a = _maps(scored, arm, task, r1, metric, follow_up_types)
            b = _maps(scored, arm, task, r2, metric, follow_up_types)
            if len(set(a) & set(b)) < 2:
                continue
            nf = st.noise_floor(a, b, tolerance=1.0)
            pairs.append(
                {"repeats": [r1, r2], "value": nf.value, "lo": nf.lo, "hi": nf.hi, "n": nf.n}
            )
        out[arm] = {
            "pairs": pairs,
            "max_value": max((p["value"] for p in pairs), default=None),
            "max_hi": max((p["hi"] for p in pairs), default=None),
        }
    return out


def case_floors(scored: Sequence[Mapping[str, Any]]) -> dict[str, float | None]:
    """The conv arm's measured repeat-pair noise floor per calibration case's (task, metric, subset), every case
    except the pooled answer score (that one is :func:`c4_report`'s ``noise_floor_used``)."""
    out: dict[str, float | None] = {}
    for c in CALIBRATION:
        if c.task == "answer" and c.metric == "score" and c.follow_up_types is None:
            continue
        nf = noise_floors(
            scored,
            arms=(AR.ARM_CONV,),
            task=c.task,
            metric=c.metric,
            follow_up_types=c.follow_up_types,
        )
        out[c.key] = nf[AR.ARM_CONV]["max_value"]
    return out


def calibration(
    scored: Sequence[Mapping[str, Any]],
    noise_floor: float | None,
    floors: Mapping[str, float | None] | None = None,
) -> dict[str, Any]:
    """Every :data:`CALIBRATION` case on the pooled repeats (means per unit), each repeat alone, and P_same, each
    at its own metric's direction and floor (:func:`convask.score.floor_for`)."""
    out: dict[str, Any] = {}
    reps = repeats_of(scored)
    for c in CALIBRATION:
        expected = list(c.expected)
        a, b = c.maps(scored)
        nf = floor_for(c, noise_floor, floors)
        if not set(a) & set(b):
            out[c.case] = {"n": 0, "verdict": None, "expected": expected, "key": c.key}
            continue
        v, delta, lo, hi = _verdict(a, b, nf, c.direction)
        per_rep = []
        for r in reps:
            ar, br = c.maps(scored, r)
            if set(ar) & set(br):
                per_rep.append({"repeat": r, "verdict": _verdict(ar, br, nf, c.direction)[0]})
        first = per_rep[0]["verdict"] if per_rep else None
        out[c.case] = {
            "key": c.key,
            "arms": [c.a, c.b],
            "task": c.task,
            "metric": c.metric,
            "direction": c.direction,
            "role": c.role,
            "subset": c.subset,
            "noise_floor": nf,
            "n": len(set(a) & set(b)),
            "delta": delta,
            "lo": lo,
            "hi": hi,
            "verdict": v,
            "expected": expected,
            "passes": v in c.expected,
            "p_same": p_same(a, b, nf, v, direction=c.direction),
            "rerun": {
                "per_repeat": per_rep,
                "same_verdict_share": (
                    sum(1 for x in per_rep if x["verdict"] == first) / len(per_rep)
                )
                if per_rep
                else None,
            },
        }
    return out


def score_digest(score_json: Mapping[str, Any]) -> str:
    """sha256 of the canonical JSON of a score report (two scorings over frozen inputs must agree byte for byte)."""
    raw = json.dumps(
        score_json, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def c4_report(
    scored: Sequence[Mapping[str, Any]],
    *,
    noise_floor: float | None = None,
    run_root: str | None = None,
) -> dict[str, Any]:
    """Noise floors, then the calibration block at the given floor (default: the conv arm's largest measured).
    ``run_root`` = the C4 run root the scored rows came from (armfix r4 L1: the scorer's plant-sizing guard requires
    the full reading's sizing artefact to name this root)."""
    nfs = noise_floors(scored)
    nf = noise_floor if noise_floor is not None else nfs.get(AR.ARM_CONV, {}).get("max_value")
    floors = case_floors(scored)
    return {
        "run_root": run_root,
        "repeats": repeats_of(scored),
        "noise_floors": nfs,
        "noise_floor_used": nf,
        "case_floors": floors,
        "calibration": calibration(scored, nf, floors),
        # the full COMPARISONS table (report-only rows too) at the SAME floors as the calibration block: the one
        # artefact the card cites; ``convask.score --case-floors`` re-scores score.json to match it (Fable r2 N2)
        "comparisons": comparisons(scored, noise_floor=nf, metric_floors=floors),
    }


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - reads a scored run
    ap = argparse.ArgumentParser(description="convask C4 repeatability + calibration")
    ap.add_argument(
        "--score", type=Path, required=True, help="a score.json from convask.score (per_unit rows)"
    )
    ap.add_argument("--noise-floor", type=float, default=None)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    rep = json.loads(a.score.read_text(encoding="utf-8"))
    out = c4_report(rep["per_unit"], noise_floor=a.noise_floor, run_root=rep.get("run_root"))
    out["score_digest"] = score_digest(rep)
    a.out.write_text(json.dumps(out, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    for case, c in out["calibration"].items():
        print(case, c.get("verdict"), "expected", c.get("expected"), "p_same", c.get("p_same"))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
