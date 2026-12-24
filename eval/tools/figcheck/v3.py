"""PREREG-v3 phases of the figure number check (eval/reports/session-129/figcheck-v3/PREREG-v3.txt). 0 model-plane calls.

v3 changes three things against v2 and nothing else:
  * V3-B backing: B3 (b3.py) — B1 BACKED AND not a placed raster AND the clip's text-layer digit characters >= its possible
    drawn numeral glyphs (row key "b3");
  * V3-T truth: the split-thousands join (tokens.nums_join), identical on both arms (row key "miss_join"); s from "pert3";
  * V6-v3 rule: SUPPORTS needs the upper bound under max(se_m, se_c); AGAINST keeps se_m (stats.verdict_v3); V7-v3 bars =
    LANE-RULES 9b moved inward by 3 Monte-Carlo se at 20,000 replicates (stats.mc_margin_bars).
Phases: build (READ ONLY km; figcheck.run.build with v3=True), plan (PLAN-TIME, prints no FIG-arm hit or miss count),
acceptance, decisive, read (LAST).
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from figcheck import run as R
from figcheck import stats as S
from figcheck import v2 as V2

MISS, PERT = "miss_join", "pert3"
Row = dict[str, Any]
Pred = Callable[[Row], bool]


def backed3(r: Row) -> bool:
    return r.get("b3") == "BACKED"


def qty(r: Row) -> bool:
    return r["vtype"] == "quantity"


def primary_population(rows: list[Row]) -> tuple[S.Population, np.ndarray, int]:
    return R.population(rows, backed3, qty, miss_key=MISS, pert_key=PERT)


def detection_v3(rows: list[Row], vtype: str, key: str = PERT) -> tuple[int, float]:
    """(perturbed n, s) over the B3-BACKED FIG claims of `vtype` ("all" = every type); `key` pert3 (join) or pert2 (split)."""
    sel = [
        r[key]
        for r in rows
        if r["arm"] == "FIG"
        and backed3(r)
        and r.get(key) is not None
        and (vtype == "all" or r["vtype"] == vtype)
    ]
    return len(sel), (sum(sel) / len(sel) if sel else float("nan"))


def s_hit3(rows: list[Row]) -> float:
    """D1 carried into v3: pert3 over the B3-BACKED FIG quantity claims with miss_join = 0. READ phase only."""
    sel = [r[PERT] for r in rows if r["arm"] == "FIG" and backed3(r) and qty(r) and r[MISS] == 0]
    return sum(sel) / len(sel) if sel else float("nan")


def sufficiency(rows: list[Row]) -> tuple[int, int, bool]:
    """V5 unchanged in its bar (1,000 claims over 30 documents), read on B3-BACKED quantity + date FIG claims."""
    qd = [
        r for r in rows if r["arm"] == "FIG" and backed3(r) and r["vtype"] in ("quantity", "date")
    ]
    nd = len({r["doc"] for r in qd})
    return len(qd), nd, (len(qd) >= R.SUFF_CLAIMS and nd >= R.SUFF_DOCS)


def a1_rate(figs: list[Row], rows: list[Row], docs: list[Row]) -> tuple[float, int]:
    g = R.gate_state(figs, rows, docs, rule_word="-")
    return g.a1, g.a1_den


def bars(reps: int) -> tuple[float, float]:
    return S.mc_margin_bars(reps)


def print_sim(tag: str, pop: S.Population, reps: int, rule: str = "v3", seed: int = S.SEED) -> bool:
    pc, pw = bars(reps)
    sim = S.simulate(pop, reps=reps, seed=seed, rule=rule)
    print(
        f"[{tag}] rule={rule} population FIG claims={len(pop.fig_doc)} docs={len(pop.txt_n)} "
        f"figures={int(pop.fig_cl.max()) + 1} s={pop.s:.4f} reps={reps} seed={seed} bars P(correct)>={pc:.4f} P(wrong)<={pw:.4f}"
    )
    print(f"[{tag}] cols: variant k_doc lift | P(SUP) P(INC) P(AG) | mean_m")
    for r in sim:
        print(
            f"[{tag}] row variant={r.variant} k_doc={r.k_doc} lift={r.lift:.2f} | {r.p_sup:.4f} {r.p_inc:.4f} {r.p_ag:.4f} | {r.mean_m:.4f}"
        )
    ok, fails = S.decisive(sim, p_correct=pc, p_wrong=pw)
    for f in fails:
        print(f"[{tag}] FAIL {f}")
    print(
        f"[{tag}] LABEL {'DECISIVE' if ok else 'NOT DECISIVE'} (PREREG-v3 V7-v3 bars, rule {rule})"
    )
    return ok


# --- plan (PLAN-TIME; no FIG-arm hit or miss count is printed) --------------------------------------------------------


def plan(local: Path, reps: int) -> None:
    figs, rows, docs = R.load(local)
    fig_rows = [r for r in rows if r["arm"] == "FIG"]
    by_fig = collections.Counter(r["cluster"] for r in fig_rows)
    for k, n in sorted(
        collections.Counter(
            (f["b1"], f["b3"], f["kind"]) for f in figs if f"{f['doc']}:{f['path']}" in by_fig
        ).items()
    ):
        print(f"[p3-census] b1={k[0]} b3={k[1]} kind={k[2]} figures_with_checkable_FIG={n}")
    for k, n in sorted(collections.Counter((r["b3"], r["vtype"]) for r in fig_rows).items()):
        print(f"[p3-claims] b3={k[0]} vtype={k[1]} checkable_FIG={n}")
    moved = collections.Counter(
        (r["b1"], r["b3"]) for r in fig_rows if r["b1"] == "BACKED" and r["vtype"] == "quantity"
    )
    for k, n in sorted(moved.items()):
        print(f"[p3-moved] quantity b1={k[0]} -> b3={k[1]} checkable_FIG={n}")
    a1, den = a1_rate(figs, rows, docs)
    print(f"[p3-a1] A1={a1:.4f} (den {den}, bar {R.A1_BAR}) {'PASS' if a1 >= R.A1_BAR else 'FAIL'}")
    n, nd, ok = sufficiency(rows)
    print(
        f"[p3-suff] B3-BACKED quantity+date claims={n} docs={nd} (bar {R.SUFF_CLAIMS}/{R.SUFF_DOCS}) {'MET' if ok else 'NOT MET'}"
    )
    q = [r for r in fig_rows if backed3(r) and qty(r)]
    print(
        f"[p3-suff] B3-BACKED quantity claims={len(q)} docs={len({r['doc'] for r in q})} figures={len({r['cluster'] for r in q})}"
    )
    per_doc = collections.Counter(r["doc"] for r in q)
    top = per_doc.most_common(5)
    print(
        f"[p3-conc] quantity docs={len(per_doc)} top1_share={top[0][1] / max(1, len(q)):.3f} "
        f"top5_share={sum(c for _, c in top) / max(1, len(q)):.3f}"
        if top
        else "[p3-conc] quantity docs=0"
    )
    for vt in ("quantity", "date", "all"):
        n3, s3 = detection_v3(rows, vt)
        _n2, s2 = detection_v3(rows, vt, key="pert2")
        print(f"[p3-s] vtype={vt} perturbed={n3} s3(join)={s3:.4f} s2(split, same claims)={s2:.4f}")
    swallowed = sum(
        1 for r in q if r.get("pert2") == 1 and r.get(PERT) == 0
    )  # a misread the split truth catches and the join truth admits
    print(
        f"[p3-s] quantity perturbed tokens detected under split but admitted by the join: {swallowed} of {len(q)}"
    )
    txt = [r for r in rows if r["arm"] == "TXT"]
    flips = sum(1 for r in txt if r["miss_split"] == 1 and r[MISS] == 0)
    back = sum(1 for r in txt if r["miss_split"] == 0 and r[MISS] == 1)
    print(
        f"[p3-tok-txt] TXT arm (the comparator; no FIG count) rows={len(txt)} miss_split={sum(r['miss_split'] for r in txt) / max(1, len(txt)):.4f} "
        f"miss_join={sum(r[MISS] for r in txt) / max(1, len(txt)):.4f} split-miss->join-hit={flips} join-miss-not-split={back}"
    )
    doc_flip = collections.Counter(r["doc"] for r in txt if r["miss_split"] == 1 and r[MISS] == 0)
    doc_n = collections.Counter(r["doc"] for r in txt)
    for d, c in doc_flip.most_common(5):
        print(f"[p3-tok-txt] doc#{d} TXT rows={doc_n[d]} split-miss->join-hit={c}")
    pop, _m, _t = primary_population(rows)
    if len(pop.fig_doc) == 0:
        print("[p3-dec] population empty — no simulation")
        return
    print_sim("p3-dec", pop, reps, rule="v3")
    print_sim("p3-dec-v2rule", pop, reps, rule="v2")


# --- acceptance / decisive -----------------------------------------------------------------------------------------


def acceptance(local: Path) -> None:
    figs, rows, docs = R.load(local)
    a1, den = a1_rate(figs, rows, docs)
    print(
        f"[v3-acc] A1={a1:.4f} (den {den}, bar {R.A1_BAR}) {'PASS' if a1 >= R.A1_BAR else 'FAIL'}"
    )
    n, nd, ok = sufficiency(rows)
    print(
        f"[v3-acc] SUFFICIENCY B3-BACKED quantity+date claims={n} docs={nd} (bar {R.SUFF_CLAIMS}/{R.SUFF_DOCS}) {'MET' if ok else 'NOT MET'}"
    )
    for vt in ("quantity", "date", "text", "all"):
        n3, s3 = detection_v3(rows, vt)
        print(f"[v3-acc] A4-v3 vtype={vt} perturbed={n3} s={s3:.4f}")


def decisive(local: Path, reps: int) -> bool:
    _figs, rows, _docs = R.load(local)
    pop, _m, _n = primary_population(rows)
    return print_sim("v3-dec", pop, reps, rule="v3")


# --- read ----------------------------------------------------------------------------------------------------------


def _line(
    tag: str,
    rows: list[Row],
    fig_pred: Pred,
    vt_pred: Pred,
    *,
    miss_key: str = MISS,
    s_override: float,
) -> tuple[float, float, float] | None:
    pop, miss, n_txt = R.population(rows, fig_pred, vt_pred, miss_key=miss_key)
    if len(miss) == 0:
        print(f"[v3-read] {tag} n=0")
        return None
    est = S.estimate(pop.fig_doc, miss, pop.txt_r, pop.txt_n, len(pop.txt_n))
    s = s_override
    dc, sem, sec = est.delta / s, est.se_m / s, est.se_cluster / s
    print(
        f"[v3-read] {tag} FIG n={est.n} docs={len(pop.txt_n)} figures={int(pop.fig_cl.max()) + 1} miss_FIG={est.fig_rate:.4f} "
        f"TXT n={n_txt} miss_TXT_rw={est.txt_rw:.4f} delta={est.delta:.4f} s={s:.4f} delta_c={dc:.4f} se_m_c={sem:.4f} "
        f"se_c_c={sec:.4f} rule_v3={S.verdict_v3(dc, sem, sec)}"
    )
    return dc, sem, sec


def doc_weighted(rows: list[Row], s: float) -> tuple[float, float, int]:
    """Report-only: every document weighs the same — mean over documents of (FIG miss_d - TXT miss_d) / s, se = sd / sqrt(D)."""
    pop, miss, _n = primary_population(rows)
    d = len(pop.txt_n)
    n = np.bincount(pop.fig_doc, minlength=d)
    m = np.bincount(pop.fig_doc, weights=miss, minlength=d)
    diff = (m / np.maximum(n, 1) - pop.txt_r)[n > 0] / s
    se = float(diff.std(ddof=1) / math.sqrt(len(diff))) if len(diff) > 1 else float("nan")
    return float(diff.mean()), se, len(diff)


def read(local: Path, reps: int) -> None:
    figs, rows, docs = R.load(local)
    pop, miss, _n = primary_population(rows)
    est = S.estimate(pop.fig_doc, miss, pop.txt_r, pop.txt_n, len(pop.txt_n))
    s3 = pop.s
    dc, sem, sec = est.delta / s3, est.se_m / s3, est.se_cluster / s3
    rule = S.verdict_v3(dc, sem, sec)
    a1, _den = a1_rate(figs, rows, docs)
    _nq, _nd, suff = sufficiency(rows)
    word = "B1-FAILED" if a1 < R.A1_BAR else ("INSUFFICIENT" if not suff else rule)
    pc, pw = bars(reps)
    ok, _f = S.decisive(S.simulate(pop, reps=reps, rule="v3"), p_correct=pc, p_wrong=pw)
    label = "DECISIVE" if ok else "NOT DECISIVE"
    print(f"[v3-read] VERDICT_WORD={word} LABEL={label} (PREREG-v3 V5/V6-v3/V7-v3)")
    tag = (
        "" if (word == rule and ok) else " REPORT-ONLY (a PREREG-v3 gate is not met; not a verdict)"
    )
    print(
        f"[v3-read] PRIMARY quantity B3=BACKED join-token delta_c={dc:.4f} se_m_c={sem:.4f} se_c_c={sec:.4f} "
        f"upper(max se)={dc + 1.96 * max(sem, sec):.4f} lower(se_m)={dc - 1.645 * sem:.4f} rule_v3={rule}{tag}"
    )
    # V8-v3 (MAJOR-2): BOTH se's are relayed; the census-only and cluster-only words are printed beside the rule word
    w_m = S.verdict(dc, sem)
    w_c = S.verdict(dc, sec) if math.isfinite(sec) else "UNDEFINED"
    print(
        f"[v3-read] DUAL-SE census se_m={sem:.4f} -> {w_m}; superpopulation se_c={sec:.4f} -> {w_c}; rule_v3={rule} "
        "(relay BOTH intervals; never the census one alone)"
    )
    _line("primary quantity B3", rows, backed3, qty, s_override=s3)
    sh = s_hit3(rows)
    _line(
        f"D1 primary-with-s_hit (s_all={s3:.4f} s_hit={sh:.4f})", rows, backed3, qty, s_override=sh
    )
    for vt in ("date", "text", "identifier"):
        _n3, s_vt = detection_v3(rows, vt)
        _line(
            f"secondary vtype={vt}",
            rows,
            backed3,
            lambda r, vt=vt: r["vtype"] == vt,
            s_override=s_vt,
        )
    _line(
        "secondary pooled-all",
        rows,
        backed3,
        lambda r: True,
        s_override=detection_v3(rows, "all")[1],
    )
    # the two changes separated (report-only): B3 with the v2 split truth; B1 with the v3 join truth; the v2 primary twin
    _line(
        "secondary B3 + split truth (backing change only)",
        rows,
        backed3,
        qty,
        miss_key="miss_split",
        s_override=s3,
    )
    _line(
        "secondary B1 + join truth (tokenizer change only)",
        rows,
        lambda r: r["b1"] == "BACKED",
        qty,
        s_override=s3,
    )
    _line(
        "secondary v2-primary twin (B1 + split truth) on this store",
        rows,
        lambda r: r["b1"] == "BACKED",
        qty,
        miss_key="miss_split",
        s_override=V2.detection_v2(rows, "quantity")[1],
    )
    for cls in ("DRAWN", "RASTER", "PARTIAL", "FULLPAGE", "UNBACKED"):
        _line(
            f"secondary quantity b3={cls}",
            rows,
            lambda r, c=cls: r.get("b3") == c,
            qty,
            s_override=s3,
        )
    big = {
        f"{f['doc']}:{f['path']}"
        for f in figs
        if f["kind"] == "pdf-vector" and f["area_frac"] >= 0.5
    }
    _line(
        "secondary quantity vector-area>=0.5-removed",
        rows,
        lambda r: backed3(r) and r["cluster"] not in big,
        qty,
        s_override=s3,
    )
    fc_shas = {r["sha256"] for r in json.loads(V2.FRAGMENT.read_text(encoding="utf-8"))["rows"]}
    fc_docs = {d["doc"] for d in docs if d["sha256"] in fc_shas}
    _line(
        "secondary S128FC-only",
        rows,
        lambda r: backed3(r) and r["doc"] in fc_docs,
        qty,
        s_override=s3,
    )
    _line(
        "secondary pre-S128FC-only",
        rows,
        lambda r: backed3(r) and r["doc"] not in fc_docs,
        qty,
        s_override=s3,
    )
    dw, dw_se, dw_n = doc_weighted(rows, s3)
    print(
        f"[v3-read] secondary document-weighted delta_c={dw:.4f} se={dw_se:.4f} docs={dw_n} (report-only)"
    )
    tier = {d["doc"]: d["tier"] for d in docs}
    fig_q = [r for r in rows if r["arm"] == "FIG" and backed3(r) and qty(r)]
    print(
        "[v3-read-by] KIND ROWS answer where the scorer misses, never where the model misreads: join / split twin"
    )
    for label_, key in (
        ("tier", lambda r: tier[r["doc"]]),
        ("source_type", lambda r: r["st"]),
        ("harvest_kind", lambda r: r["harvest_kind"]),
        ("fig_kind_v0", lambda r: r["desc_kind"]),
        ("quote_script", lambda r: r["script"]),
    ):
        groups: dict[str, list[tuple[int, int]]] = collections.defaultdict(list)
        for r in fig_q:
            groups[key(r)].append((r[MISS], r["miss_split"]))
        for gk, v in sorted(groups.items(), key=lambda kv: (kv[0] != "SUPPORTED", kv[0])):
            nn = len(v)
            print(
                f"[v3-read-by] {label_}={gk} n={nn} rate_join={sum(a for a, _ in v) / nn:.4f} rate_split={sum(b for _, b in v) / nn:.4f}"
            )
    per_doc = collections.Counter(r["doc"] for r in fig_q)
    top = per_doc.most_common(5)
    print(
        f"[v3-read-conc] docs={len(per_doc)} top5_share={sum(n for _, n in top) / max(1, len(fig_q)):.3f}"
    )
    loo = []
    for d in per_doc:
        p2, m2, _ = primary_population([r for r in rows if r["doc"] != d])
        e2 = S.estimate(p2.fig_doc, m2, p2.txt_r, p2.txt_n, len(p2.txt_n))
        loo.append(S.verdict_v3(e2.delta / s3, e2.se_m / s3, e2.se_cluster / s3))
    print(
        f"[v3-read-loo] rule_v3 verdicts={sorted(collections.Counter(loo).items())} (full-population s)"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("phase", choices=("build", "plan", "acceptance", "decisive", "read"))
    ap.add_argument("--local", required=True)
    ap.add_argument("--toml", default=str(Path(__file__).resolve().parents[3] / "km.toml"))
    ap.add_argument("--reps", type=int, default=S.V3_REPS)
    a = ap.parse_args(argv)
    local = Path(a.local)
    if a.phase == "build":
        R.build(local, tomllib.loads(Path(a.toml).read_text(encoding="utf-8")), v3=True)
    elif a.phase == "plan":
        plan(local, a.reps)
    elif a.phase == "acceptance":
        acceptance(local)
    elif a.phase == "decisive":
        decisive(local, a.reps)
    else:
        read(local, a.reps)
    return 0


if __name__ == "__main__":
    sys.exit(main())
