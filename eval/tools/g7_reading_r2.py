#!/usr/bin/env python
"""OI-680 — the G.7 instrument REVISION (lane h-ruled, session 142): the qualifier's MATCHED-BRANCH control, re-derived.

THE DEFECT (deferred row OI-680; eval/reports/session-131/d1r/REPORT.txt section 4 (a) and section 11 (a)): on the matched
branch the registered rule (``silver-matched-control-v1``) takes ONE bar-setter sibling, picked by recall then precision
(``silver_strata_score._rank_key``), and bars BOTH metrics against it. On the fresh store html/ru and html/zh sit 0.032
apart on recall with the OPPOSITE precision order, so under resampling the setter flips and a true-parity html cell reads
decisive only ~0.78 (html/en) / ~0.87 (html/zh) of the time, not the registered 0.96
(eval/reports/session-131/d1r/probes/p06_fresh_sim_B1000.out, line FRESH_ACTUAL).

WHAT THIS MODULE IS: the guarded qualifier of eval/tools/g7_reading.py (PINNED by eval/packs/strata-silver/PREREG-g7-w9.txt;
imported here read-only, never edited) with the matched-branch control made a parameter. Three control rules:
  ``v1_setter``       the pinned behaviour (one setter by ``_rank_key``; both metrics against it) — the reference arm;
                      a test pins it equal to g7_reading's own margins and SEs on the committed session-131 tallies;
  ``max_per_metric``  each metric barred against the HIGHEST sibling on THAT metric (its own provenance per metric) —
                      candidate fix 1 of the deferred row ("bar each metric against the max over siblings");
  ``pooled_siblings`` each metric barred against the sibling POOL's ratio of sums (one joint control over every matched
                      sibling's documents) — candidate fix 2 ("a joint sibling control").
Everything else is the pinned instrument's: the δ = 0.10 bar (``silver_promote.RULES[RULE_ID].threshold_for``), the
4-place rounding of a rate, the document-cluster ratio-of-sums SE (``g7_reading.ratio_se``), SE_margin =
sqrt(SE_target^2 + SE_control^2), the band Z = 1.645, the three readings and the qualifier (``g7_reading.qualify``).
The RAW silver-matched-control-v1 reading stays the ruled reading, printed first, by the pinned tool; this revision
changes only which control the GUARDED qualifier reads on the matched branch. The median branch is not touched.

ALSO HERE: ``simulate`` — the design simulation the revised card sizes from: document-cluster resampling of the committed
counts-only tallies, every html cell resampled per draw, the target's per-document hits thinned / filled to the arm's
rates, and each control rule's qualified verdict tallied. Arms (per reading and metric): PARITY = the v1 setter's rates
(the registered parity, as p06); PARITY_MAX = the per-metric maximum over the siblings (the revised rule's parity);
ZERO / ZERO_MAX = the registered rule's BAR for the PARITY / PARITY_MAX control (the delta is read from
``silver_promote.RULES``, never a literal — each rule's zero-margin point); KW0.50 = half of PARITY.
The three readings are nested readings of the SAME items, so a document's hits are thinned / filled from ONE uniform stream
per document and metric shared by raw, loose and s_tier1 (fold F4 of REVIEW-r1: independent streams decoupled the readings
the qualifier needs together and lowered every pass rate).

REPORT-ONLY: no database, no model, no file written except by the caller. Inputs are counts-only tallies (no corpus
text, no ids). Usage::

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/g7_reading_r2.py --tallies <counts-only.json> \\
        [--targets html/en html/zh] [--simulate B] [--seed 680]
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import g7_reading as g7  # noqa: E402
import silver_strata_score as sss  # noqa: E402

from km.claims import silver_promote as sp  # noqa: E402

TOOL = "eval/tools/g7_reading_r2.py"
CONTROL_RULES = ("v1_setter", "max_per_metric", "pooled_siblings")
METRICS = tuple(sp.PROMOTION_METRICS)
ARMS = ("PARITY", "PARITY_MAX", "ZERO", "ZERO_MAX", "KW0.50")
DEFAULT_TARGETS = ("html/en", "html/zh")

Docs = list[dict[str, dict[str, int]]]


class Refusal(Exception):
    """A named refusal (exit 2)."""


def _rate(docs: Docs, reading: str, metric: str) -> float | None:
    hk, nk = g7.METRIC_KEYS[metric]
    n = sum(d[reading][nk] for d in docs)
    return round(sum(d[reading][hk] for d in docs) / n, 4) if n else None


def _se(docs: Docs, reading: str, metric: str) -> float:
    return g7.ratio_se({f"d{i:05d}": dict(d[reading]) for i, d in enumerate(docs)}, metric)


def matched_pool(tallies: Mapping[str, Any], key: str) -> list[str]:
    """The matched siblings exactly as the pinned scorer resolves them on the RAW reading (``resolve_controls``); a cell
    not on the matched branch refuses (this revision changes the matched branch only)."""
    scores = g7.scores_from_tallies(dict(tallies), "raw")
    rec = sss.resolve_controls(scores)[key]
    if rec.get("skip") or rec.get("control_source") != sss.CONTROL_MATCHED:
        raise Refusal(
            f"{key}: not on the matched branch ({rec.get('control_branch')}); r2 reads matched cells only"
        )
    return sorted(m["cell"] for m in rec["control_pool"])


def control_for(
    rule: str, docs_by_cell: Mapping[str, Docs], pool: Sequence[str], reading: str, metric: str
) -> tuple[float, float, str]:
    """(control value, SE of the control, provenance) for ONE metric of ONE reading under ``rule``."""
    if not pool:
        raise Refusal("empty matched pool")
    if rule == "v1_setter":
        # silver_strata_score._rank_key over the pool's readings: recall DESC, precision DESC, language ASC
        def key(c: str) -> tuple[float, float, str]:
            r = _rate(docs_by_cell[c], reading, "silver_recall_floor")
            p = _rate(docs_by_cell[c], reading, "silver_precision")
            return (
                -(r if r is not None else -1.0),
                -(p if p is not None else -1.0),
                c.split("/", 1)[1],
            )

        cell = min(pool, key=key)
    elif rule == "max_per_metric":

        def key_m(c: str) -> tuple[float, str]:
            v = _rate(docs_by_cell[c], reading, metric)
            return (-(v if v is not None else -1.0), c.split("/", 1)[1])

        cell = min(pool, key=key_m)
    elif rule == "pooled_siblings":
        joint = [d for c in sorted(pool) for d in docs_by_cell[c]]
        v = _rate(joint, reading, metric)
        if v is None:
            raise Refusal(f"pooled siblings carry no {metric} denominator")
        return float(v), _se(joint, reading, metric), "pooled:" + "+".join(sorted(pool))
    else:
        raise Refusal(f"unknown control rule {rule!r} (one of {CONTROL_RULES})")
    v = _rate(docs_by_cell[cell], reading, metric)
    if v is None:
        raise Refusal(f"{cell} carries no {metric} denominator")
    return float(v), _se(docs_by_cell[cell], reading, metric), cell


def read_matched(
    docs_by_cell: Mapping[str, Docs], key: str, pool: Sequence[str], reading: str, rule: str
) -> dict[str, Any]:
    """ONE guarded reading of ONE matched-branch cell under ``rule`` — the shape ``g7_reading.qualify`` reads."""
    threshold_for = sp.RULES[g7.RULE_ID].threshold_for
    metrics: dict[str, Any] = {}
    for m in METRICS:
        measured = _rate(docs_by_cell[key], reading, m)
        if measured is None:
            return {
                "point": "writer-skip",
                "skip": "absent",
                "guarded": "NO-READING",
                "metrics": {},
            }
        ctl, se_c, prov = control_for(rule, docs_by_cell, pool, reading, m)
        bar = threshold_for({"control": ctl})
        if bar is None:
            raise Refusal(f"{key}: the registered rule gave no bar for control {ctl}")
        margin = round(measured - bar, 6)
        se = math.sqrt(_se(docs_by_cell[key], reading, m) ** 2 + se_c**2)
        metrics[m] = {
            "measured": measured,
            "control": ctl,
            "control_cell": prov,
            "bar": float(bar),
            "margin": margin,
            "se_margin": se,
            "ci90": [margin - g7.Z * se, margin + g7.Z * se],
            "mde": (g7.Z + g7.Z_POWER) * se,
            "passing_point": g7.float32(measured) >= g7.float32(bar),
        }
    pass_all = all(v["margin"] >= g7.Z * v["se_margin"] for v in metrics.values())
    fail_any = any(v["margin"] <= -g7.Z * v["se_margin"] for v in metrics.values())
    return {
        "point": "PASS" if all(v["passing_point"] for v in metrics.values()) else "FAIL",
        "skip": None,
        "guarded": "PASS" if pass_all else ("FAIL" if fail_any else "NO-READING"),
        "metrics": metrics,
    }


def docs_of(tallies: Mapping[str, Any], cells: Sequence[str]) -> dict[str, Docs]:
    return {c: list(tallies["cells"][c]["docs"]) for c in cells}


def qualified(
    docs_by_cell: Mapping[str, Docs], key: str, pool: Sequence[str], rule: str
) -> dict[str, Any]:
    """The qualifier (the pinned ``g7_reading.qualify``) over the three readings under ``rule``."""
    return g7.qualify({r: read_matched(docs_by_cell, key, pool, r, rule) for r in g7.READINGS}, key)


# ----------------------------------------------------------------------------------------- the design simulation
def _scale_u(n_hit: int, n: int, have: float, want: float, u: Sequence[float]) -> int:
    """Thin (want < have) or fill (want > have) ONE document's hits so the cell's expected rate moves have -> want, reading
    the uniform draw of item position j from ``u[j]`` (a shared stream: hits sit at positions 0..n_hit-1, the misses a
    fill may turn into hits at n_hit..n-1)."""
    want = min(max(want, 0.0), 1.0)
    if n == 0 or have <= 0.0 and want <= 0.0:
        return n_hit
    if want <= have:
        q = want / have if have > 0 else 0.0
        return sum(1 for j in range(n_hit) if u[j] < q)
    q = (want - have) / (1.0 - have) if have < 1.0 else 0.0
    return n_hit + sum(1 for j in range(n_hit, n) if u[j] < q)


def _scale(n_hit: int, n: int, have: float, want: float, rng: random.Random) -> int:
    """:func:`_scale_u` for ONE reading on its own stream."""
    return _scale_u(n_hit, n, have, want, [rng.random() for _ in range(n)])


def _cell_rates(docs: Docs) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for r in g7.READINGS:
        out[r] = {}
        for m in METRICS:
            v = _rate(docs, r, m)
            out[r][m] = 0.0 if v is None else float(v)
    return out


def arm_rates(
    arm: str,
    target: str,
    pool: Sequence[str],
    rates: Mapping[str, Mapping[str, Mapping[str, float]]],
) -> dict[str, dict[str, float]]:
    """The target's rates under ``arm``, per reading and metric, from the observed sibling rates."""
    bar = sp.RULES[g7.RULE_ID].threshold_for

    def at_bar(control: float) -> float:
        b = bar({"control": control})
        if b is None:
            raise Refusal(f"the registered rule gave no bar for control {control}")
        return max(0.0, float(b))

    out: dict[str, dict[str, float]] = {}
    for r in g7.READINGS:
        setter = min(
            pool,
            key=lambda c: (
                -rates[c][r]["silver_recall_floor"],
                -rates[c][r]["silver_precision"],
                c.split("/", 1)[1],
            ),
        )
        par = dict(rates[setter][r])
        pmax = {m: max(rates[c][r][m] for c in pool) for m in METRICS}
        if arm == "PARITY":
            out[r] = par
        elif arm == "PARITY_MAX":
            out[r] = pmax
        elif arm == "ZERO":
            out[r] = {m: at_bar(par[m]) for m in METRICS}
        elif arm == "ZERO_MAX":
            out[r] = {m: at_bar(pmax[m]) for m in METRICS}
        elif arm.startswith("KW"):
            keep = float(arm[2:])
            out[r] = {m: par[m] * keep for m in METRICS}
        else:
            raise Refusal(f"unknown arm {arm!r}")
    return out


def _draw(docs: Docs, rng: random.Random, n_factor: float = 1.0) -> Docs:
    """A document-cluster resample; ``n_factor`` > 1 draws that many times the cell's documents (a sizing arm: every
    html cell grows together, as a top-up of html cells would)."""
    k = max(2, round(len(docs) * n_factor))
    return [docs[rng.randrange(len(docs))] for _ in range(k)]


def _scaled(
    docs: Docs,
    have: Mapping[str, Mapping[str, float]],
    want: Mapping[str, Mapping[str, float]],
    rng: random.Random,
) -> Docs:
    """Scale every document of the target to the arm's rates: ONE uniform stream per document and metric, shared by the
    three readings (fold F4), so nested readings move together."""
    out: Docs = []
    for d in docs:
        nd: dict[str, dict[str, int]] = {r: dict(d[r]) for r in g7.READINGS}
        for m in METRICS:
            hk, nk = g7.METRIC_KEYS[m]
            u = [rng.random() for _ in range(max(int(d[r][nk]) for r in g7.READINGS))]
            for r in g7.READINGS:
                nd[r][hk] = _scale_u(int(d[r][hk]), int(d[r][nk]), have[r][m], want[r][m], u)
        out.append(nd)
    return out


def simulate(
    tallies: Mapping[str, Any],
    target: str,
    *,
    b: int,
    seed: int,
    rules: Sequence[str] = CONTROL_RULES,
    arms: Sequence[str] = ARMS,
    n_factor: float = 1.0,
) -> dict[str, Any]:
    """Per arm and rule: the qualified-verdict counts over ``b`` document-cluster resamples (every html cell resampled per
    draw; the target scaled to the arm's rates). Deterministic for a seed. Counts only."""
    pool = matched_pool(tallies, target)
    cells = sorted({target, *pool})
    base = docs_of(tallies, cells)
    rates = {c: _cell_rates(base[c]) for c in cells}
    rng = random.Random(seed)
    res: dict[str, dict[str, Counter]] = {a: {r: Counter() for r in rules} for a in arms}
    mdes: dict[str, list[float]] = {r: [] for r in rules}
    for arm in arms:
        want = arm_rates(arm, target, pool, rates)
        for _ in range(b):
            ds = {c: _draw(base[c], rng, n_factor) for c in cells}
            ds[target] = _scaled(ds[target], rates[target], want, rng)
            for rule in rules:
                q = qualified(ds, target, pool, rule)
                res[arm][rule][q["final"]] += 1
                if arm == "PARITY":
                    mdes[rule].extend(v["mde"] for v in q["readings"]["raw"]["metrics"].values())
    summary: dict[str, Any] = {}
    for rule in rules:
        par = res["PARITY"][rule] if "PARITY" in res else Counter()
        row = {
            "known_better_PARITY_pass": par["PASS"] / b if "PARITY" in res else None,
            "known_better_PARITY_MAX_pass": res["PARITY_MAX"][rule]["PASS"] / b
            if "PARITY_MAX" in res
            else None,
            "known_worse_KW0.50_fail": res["KW0.50"][rule]["FAIL"] / b if "KW0.50" in res else None,
            "ZERO_fail": res["ZERO"][rule]["FAIL"] / b if "ZERO" in res else None,
            "ZERO_MAX_fail": res["ZERO_MAX"][rule]["FAIL"] / b if "ZERO_MAX" in res else None,
            "wrong": max(
                [res[a][rule]["FAIL"] / b for a in ("PARITY", "PARITY_MAX") if a in res]
                + [res[a][rule]["PASS"] / b for a in ("ZERO", "KW0.50") if a in res]
            ),
            "mde_median_raw": sorted(mdes[rule])[len(mdes[rule]) // 2] if mdes[rule] else None,
            "counts": {a: dict(res[a][rule]) for a in arms},
        }
        summary[rule] = row
    return {
        "target": target,
        "pool": pool,
        "b": b,
        "seed": seed,
        "n_factor": n_factor,
        "rules": summary,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--tallies", type=Path, required=True)
    ap.add_argument("--targets", nargs="+", default=list(DEFAULT_TARGETS))
    ap.add_argument(
        "--simulate", type=int, default=0, help="B resamples per arm (0 = the reading only)"
    )
    ap.add_argument("--seed", type=int, default=680)
    ap.add_argument(
        "--n-factor",
        type=float,
        nargs="+",
        default=[1.0],
        help="sizing arms: html documents x factor",
    )
    ap.add_argument("--rules", nargs="+", default=list(CONTROL_RULES), choices=CONTROL_RULES)
    a = ap.parse_args(argv)
    try:
        tallies = json.loads(a.tallies.read_text(encoding="utf-8"))
        for t in a.targets:
            pool = matched_pool(tallies, t)
            ds = docs_of(tallies, sorted({t, *pool}))
            for rule in CONTROL_RULES:
                q = qualified(ds, t, pool, rule)
                raw = q["readings"]["raw"]["metrics"]
                print(
                    f"G7R2 {t} rule={rule} qualified={q['final']} cause={q['cause'] or '-'} "
                    + " ".join(
                        f"{m}:ctl={v['control']:.4f}({v['control_cell']}) margin={v['margin']:+.4f} "
                        f"se={v['se_margin']:.4f}"
                        for m, v in raw.items()
                    )
                )
            for nf in a.n_factor if a.simulate else ():
                s = simulate(tallies, t, b=a.simulate, seed=a.seed, rules=a.rules, n_factor=nf)
                for rule, row in s["rules"].items():
                    print(
                        f"G7R2-SIM {t} rule={rule} B={a.simulate} seed={a.seed} n_factor={nf} "
                        + " ".join(f"{k}={v:.3f}" for k, v in row.items() if isinstance(v, float))
                    )
    except (Refusal, g7.Refusal) as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
