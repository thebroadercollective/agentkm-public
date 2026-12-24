"""PREREG-v2 phases of the figure number check (eval/reports/session-128/figcheck/PREREG-v2.txt). 0 model-plane calls.

The v1 `build` phase (figcheck.run) produces the indicator rows; v2 reads them with:
  * the split-token scorer as PRIMARY (row key "miss_split", truth identical on both arms — V3);
  * s from "pert2": EVERY checkable B1-BACKED FIG claim perturbed, detection on the split truth (V4) — no hit count is printed
    before the read phase;
  * 10,000 replicates and the margin bars 0.85 / 0.04 (V7).
Phases: plan (V8 a/b/c — plan-time only), acceptance (V5 + s), decisive (V7), read (V6 + V9 secondaries).
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np

from figcheck import run as R
from figcheck import stats as S

PRIMARY_MISS, PRIMARY_PERT = "miss_split", "pert2"
#: PREREG-v2 V8 (c): p04 "claims_per_survivor=1.704"; the v1 run's quantity share of BACKED quantity + date = 784 / 888
CLAIMS_PER_SURVIVOR = 1.704
QTY_SHARE = 784 / 888
FRAGMENT = (
    Path(__file__).resolve().parents[2] / "reports/session-128/figcheck/stage/fragment-s128fc.json"
)


def _backed(r: dict[str, Any]) -> bool:
    return r["b1"] == "BACKED"


def _qty(r: dict[str, Any]) -> bool:
    return r["vtype"] == "quantity"


def primary_population(rows: list[dict[str, Any]]) -> tuple[S.Population, np.ndarray, int]:
    return R.population(rows, _backed, _qty, miss_key=PRIMARY_MISS, pert_key=PRIMARY_PERT)


def detection_v2(rows: list[dict[str, Any]], vtype: str) -> tuple[int, float]:
    """(perturbed n, s) over the B1-BACKED FIG claims of `vtype` ("all" = every type). The n is the BACKED claim count."""
    sel = [
        r
        for r in rows
        if r["arm"] == "FIG"
        and _backed(r)
        and r.get(PRIMARY_PERT) is not None
        and (vtype == "all" or r["vtype"] == vtype)
    ]
    return len(sel), (sum(r[PRIMARY_PERT] for r in sel) / len(sel) if sel else float("nan"))


def s_hit(rows: list[dict[str, Any]]) -> float:
    """D1: pert2 over the B1-BACKED FIG quantity claims that HIT under the primary scorer (miss_split = 0). READ phase only."""
    sel = [
        r[PRIMARY_PERT]
        for r in rows
        if r["arm"] == "FIG"
        and _backed(r)
        and _qty(r)
        and r.get(PRIMARY_PERT) is not None
        and r[PRIMARY_MISS] == 0
    ]
    return sum(sel) / len(sel) if sel else float("nan")


def split_line(primary_word: str, removed_word: str, share: float) -> str:
    """D3: a disagreement between the primary and the vector-area>=0.5-removed row is relayed AS A SPLIT."""
    if primary_word == removed_word:
        return f"[v2-read] vector-page rows AGREE: primary={primary_word} removed={removed_word} share={share:.3f}"
    return (
        f"[v2-read] SPLIT (D3 — relay both words, never the primary alone): primary={primary_word} "
        f"vector-area>=0.5-removed={removed_word} share_of_primary_claims_in_those_figures={share:.3f}"
    )


def print_sim(tag: str, pop: S.Population, reps: int, seed: int = S.SEED) -> bool:
    sim = S.simulate(pop, reps=reps, seed=seed)
    print(
        f"[{tag}] population FIG claims={len(pop.fig_doc)} docs={len(pop.txt_n)} figures={int(pop.fig_cl.max()) + 1} "
        f"s={pop.s:.4f} reps={reps} seed={seed} bars P(correct)>={S.V2_P_CORRECT} P(wrong)<={S.V2_P_WRONG}"
    )
    for r in sim:
        print(
            f"[{tag}] row variant={r.variant} k_doc={r.k_doc} lift={r.lift:.2f} | {r.p_sup:.4f} {r.p_inc:.4f} {r.p_ag:.4f} | {r.mean_m:.4f}"
        )
    ok, fails = S.decisive(sim, p_correct=S.V2_P_CORRECT, p_wrong=S.V2_P_WRONG)
    for f in fails:
        print(f"[{tag}] FAIL {f}")
    print(f"[{tag}] LABEL {'DECISIVE' if ok else 'NOT DECISIVE'} (PREREG-v2 V7 margin bars)")
    return ok


def plan(local: Path, reps: int) -> None:
    """V8: (a) s under V3/V4 on the current store; (b) V7 on the current population; (c) V7 on the projected one. PLAN-TIME."""
    _figs, rows, _docs = R.load(local)
    for vt in ("quantity", "date", "all"):
        n, s = detection_v2(rows, vt)
        print(f"[plan-a] PLAN-TIME s(v2) vtype={vt} perturbed={n} s={s:.4f}")
    pop, _miss, _n = primary_population(rows)
    print_sim("plan-b", pop, reps)
    frag = json.loads(FRAGMENT.read_text(encoding="utf-8"))
    surv = [int(r["screen_survivors"]) for r in frag["rows"]]
    proj = S.project_population(
        pop, survivors=surv, claims_per_survivor=CLAIMS_PER_SURVIVOR, qty_share=QTY_SHARE
    )
    print(
        f"[plan-c] PROJECTED (+{len(surv)} S128FC documents, survivors={surv}, claims/survivor={CLAIMS_PER_SURVIVOR}, "
        f"quantity share={QTY_SHARE:.4f}, seed={S.V2_PROJECTION_SEED}) added FIG quantity claims={len(proj.fig_doc) - len(pop.fig_doc)}"
    )
    print_sim("plan-c", proj, reps)


def acceptance(local: Path) -> None:
    figs, rows, docs = R.load(local)
    g = R.gate_state(figs, rows, docs, rule_word="-")
    print(
        f"[v2-acc] A1={g.a1:.4f} (den {g.a1_den}, bar {R.A1_BAR}) {'PASS' if g.a1 >= R.A1_BAR else 'FAIL'}"
    )
    print(
        f"[v2-acc] SUFFICIENCY BACKED quantity+date claims={g.suff_claims} docs={g.suff_docs} "
        f"(bar {R.SUFF_CLAIMS}/{R.SUFF_DOCS}) {'MET' if g.sufficient else 'NOT MET'}"
    )
    for vt in ("quantity", "date", "text", "all"):
        n, s = detection_v2(rows, vt)
        print(f"[v2-acc] A4-v2 vtype={vt} perturbed={n} s={s:.4f}")


def decisive(local: Path, reps: int) -> None:
    _figs, rows, _docs = R.load(local)
    pop, _miss, _n = primary_population(rows)
    print_sim("v2-dec", pop, reps)


def read(local: Path, reps: int) -> None:
    figs, rows, docs = R.load(local)
    pop, miss, _n = primary_population(rows)
    est = S.estimate(pop.fig_doc, miss, pop.txt_r, pop.txt_n, len(pop.txt_n))
    dc, sem = est.delta / pop.s, est.se_m / pop.s
    rule = S.verdict(dc, sem)
    g = R.gate_state(figs, rows, docs, rule_word=rule)
    ok, _f = S.decisive(S.simulate(pop, reps=reps), p_correct=S.V2_P_CORRECT, p_wrong=S.V2_P_WRONG)
    label = "DECISIVE" if ok else "NOT DECISIVE"
    print(f"[v2-read] VERDICT_WORD={g.word} LABEL={label} (PREREG-v2 V5/V6/V7)")
    tag = (
        ""
        if (g.word == rule and ok)
        else " REPORT-ONLY (a PREREG-v2 gate is not met; not a verdict)"
    )
    print(
        f"[v2-read] PRIMARY quantity B1=BACKED split-token delta_c={dc:.4f} se_m_c={sem:.4f} lower={dc - 1.645 * sem:.4f} "
        f"upper={dc + 1.96 * sem:.4f} rule_reads={rule}{tag}"
    )
    s_q = pop.s
    R._est_line("v2 primary quantity", rows, _backed, _qty, miss_key=PRIMARY_MISS, s_override=s_q)
    for vt in ("date", "text", "identifier"):
        n, s = detection_v2(rows, vt)
        R._est_line(
            f"v2 secondary vtype={vt}",
            rows,
            _backed,
            lambda r, vt=vt: r["vtype"] == vt,
            miss_key=PRIMARY_MISS,
            s_override=s,
        )
    R._est_line(
        "v2 secondary pooled-all",
        rows,
        _backed,
        lambda r: True,
        miss_key=PRIMARY_MISS,
        s_override=detection_v2(rows, "all")[1],
    )
    R._est_line(
        "v2 secondary quantity v1-q07-tokenizer",
        rows,
        _backed,
        _qty,
        miss_key="miss",
        s_override=s_q,
    )
    # D1 (dated section): the s_hit twin of the primary — REPORT-ONLY, computed here in the read phase only
    sh = s_hit(rows)
    R._est_line(
        f"v2 secondary quantity primary-with-s_hit (D1; s_all={s_q:.4f} s_hit={sh:.4f})",
        rows,
        _backed,
        _qty,
        miss_key=PRIMARY_MISS,
        s_override=sh,
    )
    big = {
        f"{f['doc']}:{f['path']}"
        for f in figs
        if f["kind"] == "pdf-vector" and f["area_frac"] >= 0.5
    }
    est_v = R._est_line(
        "v2 secondary quantity vector-area>=0.5-removed",
        rows,
        lambda r: _backed(r) and r["cluster"] not in big,
        _qty,
        miss_key=PRIMARY_MISS,
        s_override=s_q,
    )
    if est_v is not None:
        pop_v, _m, _t = R.population(
            rows,
            lambda r: _backed(r) and r["cluster"] not in big,
            _qty,
            miss_key=PRIMARY_MISS,
            pert_key=PRIMARY_PERT,
        )
        word_v = S.verdict(est_v.delta / s_q, est_v.se_m / s_q)
        share = 1.0 - len(pop_v.fig_doc) / max(1, len(pop.fig_doc))
        print(split_line(rule, word_v, share))
    fc_rows = json.loads(FRAGMENT.read_text(encoding="utf-8"))["rows"]
    fc_shas = {r["sha256"] for r in fc_rows}
    fc_docs = {d["doc"] for d in docs if d["sha256"] in fc_shas}
    print(f"[v2-read] S128FC documents in the run: {len(fc_docs)} of {len(fc_shas)}")
    # D2 (dated section): every S128FC row absent from the run is NAMED; its status / quarantine / failed jobs are in the
    # ingest runline's post-state record (runlines/01-ingest.sh assert -> post-state.txt and the non-active listing)
    present = {d["sha256"] for d in docs}
    for r in fc_rows:
        if r["sha256"] not in present:
            print(
                f"[v2-read] S128FC NOT IN THE RUN: {r['acq_row_id']} (not an active claim-eligible document with figure-text "
                "spans; name its status from the ingest post-state)"
            )
    R._est_line(
        "v2 secondary quantity S128FC-only",
        rows,
        lambda r: _backed(r) and r["doc"] in fc_docs,
        _qty,
        miss_key=PRIMARY_MISS,
        s_override=s_q,
    )
    R._est_line(
        "v2 secondary quantity pre-S128FC-only",
        rows,
        lambda r: _backed(r) and r["doc"] not in fc_docs,
        _qty,
        miss_key=PRIMARY_MISS,
        s_override=s_q,
    )
    for cls in ("PARTIAL", "FULLPAGE", "UNBACKED"):
        R._est_line(
            f"v2 secondary quantity b1={cls}",
            rows,
            lambda r, c=cls: r["b1"] == c,
            _qty,
            miss_key=PRIMARY_MISS,
            s_override=s_q,
        )
    tier = {d["doc"]: d["tier"] for d in docs}
    fig_q = [r for r in rows if r["arm"] == "FIG" and _backed(r) and _qty(r)]
    print(
        "[v2-read-by] KIND ROWS answer where the scorer misses, never where the model misreads (r1 MINOR-1): split / v1 twin"
    )
    for label, key in (
        ("tier", lambda r: tier[r["doc"]]),
        ("source_type", lambda r: r["st"]),
        ("harvest_kind", lambda r: r["harvest_kind"]),
        ("fig_kind_v0", lambda r: r["desc_kind"]),
        ("quote_script", lambda r: r["script"]),
    ):
        groups: dict[str, list[tuple[int, int]]] = collections.defaultdict(list)
        for r in fig_q:
            groups[key(r)].append((r[PRIMARY_MISS], r["miss"]))
        for gk, v in sorted(groups.items(), key=lambda kv: (kv[0] != "SUPPORTED", kv[0])):
            n = len(v)
            print(
                f"[v2-read-by] {label}={gk} n={n} rate_split={sum(a for a, _ in v) / n:.4f} rate_v1={sum(b for _, b in v) / n:.4f}"
            )
    per_doc = collections.Counter(r["doc"] for r in fig_q)
    top = per_doc.most_common(5)
    print(
        f"[v2-read-conc] docs={len(per_doc)} top5_share={sum(n for _, n in top) / max(1, len(fig_q)):.3f}"
    )
    loo = []
    for d in per_doc:
        p2, m2, _ = primary_population([r for r in rows if r["doc"] != d])
        e2 = S.estimate(p2.fig_doc, m2, p2.txt_r, p2.txt_n, len(p2.txt_n))
        loo.append((e2.delta / s_q, e2.se_m / s_q))
    print(
        f"[v2-read-loo] delta_c min={min(a for a, _ in loo):.4f} max={max(a for a, _ in loo):.4f} "
        f"verdicts={sorted(collections.Counter(S.verdict(a, b) for a, b in loo).items())}"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("phase", choices=("plan", "acceptance", "decisive", "read"))
    ap.add_argument("--local", required=True)
    ap.add_argument("--reps", type=int, default=S.V2_REPS)
    a = ap.parse_args(argv)
    {"plan": plan, "acceptance": lambda p, _r: acceptance(p), "decisive": decisive, "read": read}[
        a.phase
    ](Path(a.local), a.reps)
    return 0


if __name__ == "__main__":
    sys.exit(main())
