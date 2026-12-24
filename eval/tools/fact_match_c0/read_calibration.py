#!/usr/bin/env python3
"""W1 C0 — THE held-out read (ONCE): bars B1-B5 per cell, pinnability, the known-worse (d) arms (OI-487 lane M, M3).

Order it enforces (PREREG §4): phase 1 computes every verdict WITHOUT a label and validates the held-out label file
completely (ids, side, enums, completeness) without joining it — any input defect refuses there; then the read ledger
is written beside the pack, keyed by the pack's pairs sha; then labels and verdicts are joined. A ledger present REFUSES (a second held-out read needs a new PREREG revision and new labels/split). Inputs are sha-recorded.

Per scoring cell (calib.scoring_unit) over the held-out NON-canary pairs, verdicts from tiers 1-2 with the
FITTED bands (bands.json) and the FROZEN cosines, labels from labels-final-heldout (binary collapse; EXCL
dropped and counted):
  B1  Wilson LB of P(POS | MATCH) >= the cell's bar value (ceiling.json)          gated for [b1].gated_populations
  B2  Wilson LB of P(NEG | NO_MATCH) >= the same bar value                        gated for [b2].gated_populations
  B3  non-MATCH share among POS pairs <= [b3].max_share                           gated for [b3].gated_populations
      (printed as match_lower / match_upper recall on the labelled-same pairs, never a bare recall)
  B4  per arm, on POS pairs with a corrupted row: corrupted MATCH rate <= ratio x base MATCH rate AND <= max;
      a cell with NO base MATCH has NO READING (never a pass); the S attribute arm routes to B5 (1b)
  B5  S only, when judge verdicts exist: kappa(judge, label) on held-out UNDECIDED base items >= kappa_min AND
      false accept on the judged corrupted items <= max ([b5_judge].false_accept_scope: pooled | per_arm)
  Wilson n = distinct split units when smaller (calib.wilson_n); k is scaled to it.
PINNABLE POPULATION (R-109-35, [b1].pooling = "population"): every language cell labellable AND B1 / B2 (where gated)
read on the language cells POOLED against the pooled bar value AND each language cell's B1 point precision >= that bar
AND B3 (where gated) and every gated B4 arm per language cell. The per-cell reading is printed, report-only.
(pooling = "cell", the draft rule:) PINNABLE cell = B0 labellable AND B1 AND B2 (where gated) AND B3 (where gated) AND every gated B4 arm has a
reading and passes. A population is pinnable iff every one of its cells is.
Report-only readings (population-weighted precision, B2/B3 where not gated, the upper bounds, the 1b-composed S
reading, the known-worse arms) carry NO verdict word (the OI-386 trap).

PREREG revision 2 (C1): --no-cosines replaces --cosines (no embedder; a pinned band a scored policy consults refuses)
and --all-heldout refuses a pack with any non-held-out pair (C1 has no dev half).
Usage: python eval/tools/fact_match_c0/read_calibration.py --pack P --labels-heldout F --ceiling ceiling.json \
    --bands bands.json (--cosines cosines.jsonl | --no-cosines) [--all-heldout] --arms arms.jsonl --bars bars.toml \
    --prereg PREREG.txt \
    [--judge-verdicts judge-verdicts.jsonl] --out DIR
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fact_match_c0 import calib as c  # noqa: E402
from fact_match_c0 import report_only  # noqa: E402
from fact_match_c0 import scoring as sc  # noqa: E402

LEDGER_PREFIX = "HELDOUT-READ-LEDGER"


def ledger_path(pack: Path, pairs_sha: str) -> Path:
    """Fable r1 MINOR-1: the one-read marker lives BESIDE THE PACK and is keyed by the pack's pairs sha — so a copy of
    the label file in another directory (or a different label file for the same held-out pairs) cannot buy a second
    look; the label file's sha is recorded inside it."""
    return pack / f"{LEDGER_PREFIX}.{pairs_sha[:16]}.json"


def validate_heldout_labels(pairs: list[dict], rows: list[dict]) -> dict[str, dict]:
    """Fable r1 MAJOR-1: the held-out label file is validated COMPLETELY before the ledger is written — membership,
    side, duplicates, enums (calib.validate_label) and completeness over every held-out non-canary pair. No verdict
    is joined here."""
    by_id = {p["pair_id"]: p for p in pairs}
    out: dict[str, dict] = {}
    for n, r in enumerate(rows, 1):
        pid = r.get("pair_id")
        if pid not in by_id:
            raise c.CalibError(f"labels-heldout line {n}: pair {pid!r} is not in the pack")
        if by_id[pid]["split"] != "heldout":
            raise c.CalibError(f"labels-heldout carries a non-held-out pair {pid}")
        if pid in out:
            raise c.CalibError(f"labels-heldout line {n}: duplicate pair_id {pid}")
        c.validate_label(r, by_id[pid]["task"])
        out[pid] = r
    missing = sorted(
        p["pair_id"]
        for p in pairs
        if p["split"] == "heldout" and not p.get("canary") and p["pair_id"] not in out
    )
    if missing:
        raise c.CalibError(
            f"held-out pair {missing[0]} has no final label ({len(missing)} missing)"
        )
    return out


GATED_WORDS = ("PASS", "FAIL", "NO READING")


def _lb(k: int, pairs: list[dict]) -> tuple[float, int]:
    n = len(pairs)
    if n == 0:
        return 0.0, 0
    ne = c.wilson_n(pairs)
    return c.wilson_lb(k * ne / n, ne), ne


def _word(ok: bool | None) -> str:
    return "NO READING" if ok is None else "PASS" if ok else "FAIL"


def bars_for(
    rows: list[tuple[dict, str, str]], arm_rows: dict, bar: float, pop: str, bars: dict
) -> dict:
    """rows = (pair, verdict, label) for ONE cell under ONE policy variant; arm_rows[(pair_id, arm)] = verdict."""
    out: dict = {}
    m = [p for p, v, lab in rows if v == "MATCH" and lab != c.EXCL]
    k1 = sum(1 for p, v, lab in rows if v == "MATCH" and lab == c.POS)
    lb1, n1 = _lb(k1, m)
    out["B1"] = {
        "k": k1,
        "n": len(m),
        "wilson_n": n1,
        "wilson_lb": lb1,
        "bar": bar,
        "gated": pop in bars["b1_match_precision"]["gated_populations"],
        "ok": (lb1 >= bar) if m else None,
    }
    nm = [p for p, v, lab in rows if v == "NO_MATCH" and lab != c.EXCL]
    k2 = sum(1 for p, v, lab in rows if v == "NO_MATCH" and lab == c.NEG)
    lb2, n2 = _lb(k2, nm)
    out["B2"] = {
        "k": k2,
        "n": len(nm),
        "wilson_n": n2,
        "wilson_lb": lb2,
        "bar": bar,
        "gated": pop in bars["b2_nomatch_predictive_value"]["gated_populations"],
        "ok": (lb2 >= bar) if nm else None,
    }
    same = [(p, v) for p, v, lab in rows if lab == c.POS]
    nsame = len(same)
    non = sum(1 for _p, v in same if v != "MATCH")
    und = sum(1 for _p, v in same if v == "UNDECIDED")
    share = non / nsame if nsame else None
    out["B3"] = {
        "n_same": nsame,
        "non_match": non,
        "non_match_share": share,
        "match_lower_recall_on_same": (nsame - non) / nsame if nsame else None,
        "match_upper_recall_on_same": (nsame - non + und) / nsame if nsame else None,
        "max_share": float(bars["b3_non_match_share_on_same"]["max_share"]),
        "gated": pop in bars["b3_non_match_share_on_same"]["gated_populations"],
        "ok": (share <= float(bars["b3_non_match_share_on_same"]["max_share"])) if nsame else None,
    }
    b4c = bars["b4_arm_separation"]
    b4: dict = {}
    pop_arms = b4c.get("arms_by_population", {}).get(pop, b4c["arms"])
    for arm in b4c["arms"]:
        sel = [(p, v) for p, v in same if (p["pair_id"], arm) in arm_rows]
        base_m = sum(1 for _p, v in sel if v == "MATCH")
        corr = [arm_rows[(p["pair_id"], arm)] for p, _v in sel]
        corr_m = sum(1 for v in corr if v == "MATCH")
        corr_u = sum(1 for v in corr if v == "UNDECIDED")
        base_rate = base_m / len(sel) if sel else None
        corr_rate = corr_m / len(sel) if sel else None
        routed = (
            pop == "S" and arm == "attribute" and b4c.get("s_attribute_arm_gate") == "b5_judge_1b"
        )
        ok = None
        if sel and base_m > 0 and corr_rate is not None and base_rate is not None:
            ok = corr_rate <= float(b4c["max_ratio_to_base"]) * base_rate and corr_rate <= float(
                b4c["max_absolute"]
            )
        b4[arm] = {
            "n": len(sel),
            "base_match_rate": base_rate,
            "corrupted_match_rate": corr_rate,
            "corrupted_match_or_undecided_rate_upper_non_separating": (corr_m + corr_u) / len(sel)
            if sel
            else None,
            # E-3: gated only if the population's arm list names it (default: every arm) and not routed to B5
            "gated": (not routed) and arm in pop_arms,
            "routed_to": "B5 (R-108-24 option 1b)"
            if routed
            else (None if arm in pop_arms else f"report-only for population {pop} (E-3)"),
            "ok": ok,
        }
    out["B4"] = b4
    # population-weighted MATCH precision (report-only)
    w = sum(p["weight"] for p in m)
    out["weighted_match_precision_report_only"] = (
        sum(p["weight"] for p, v, lab in rows if v == "MATCH" and lab == c.POS) / w if w else None
    )
    return out


def b5(cell_rows: list[tuple[dict, str, str]], judge: dict, bars: dict) -> dict:
    cfg = bars["b5_judge"]
    jmap = {"SAME": c.POS, "DIFFERENT": c.NEG}
    kp, unclear = [], 0
    for p, v, lab in cell_rows:
        if v != "UNDECIDED" or lab == c.EXCL:
            continue
        j = judge.get((p["pair_id"], "base"))
        if j is None:
            continue
        jl = jmap.get(j["verdict"])
        if jl is None:
            unclear += 1
            continue
        kp.append((jl, lab))
    kappa = c.cohen_kappa(kp)
    fa: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for p, _v, lab in cell_rows:
        if lab != c.POS:
            continue
        for (pid, arm), j in judge.items():
            if pid != p["pair_id"] or arm == "base":
                continue
            # Fable r1 MINOR-3: the attribute read is the 1b check ONLY on the attribute arm (tiers 1-2 are blind to
            # it); on every other arm the judge accepts by its verdict — a correct "attribute Y" on a value / entity /
            # x10 twin is not a false accept (a twin tiers 1-2 still call MATCH there is B4's failure, not B5's)
            if arm == "attribute" and j["t12"] == "MATCH":
                accepted = j["attribute_same_property"] == "Y"
            else:
                accepted = j["verdict"] == "SAME"
            fa[arm][0] += int(accepted)
            fa[arm][1] += 1
    pooled = [sum(x[0] for x in fa.values()), sum(x[1] for x in fa.values())]
    rates = {arm: (x[0] / x[1] if x[1] else None) for arm, x in fa.items()}
    mx = float(cfg["max_false_accept_on_corrupted"])
    scope = cfg.get("false_accept_scope", "pooled")
    # Fable r1 MINOR-4: a per-arm rate is gated only at judged n >= false_accept_min_judged_per_arm (below it one
    # slip flips the arm); the pooled rate is gated in both scopes
    min_n = int(cfg.get("false_accept_min_judged_per_arm", 20))
    pooled_ok = pooled[1] > 0 and pooled[0] / pooled[1] <= mx
    gated_arms = [arm for arm, x in fa.items() if x[1] >= min_n]
    if scope == "per_arm":
        fa_ok = pooled_ok and all(rates[arm] is not None and rates[arm] <= mx for arm in gated_arms)
    else:
        fa_ok = pooled_ok
    ok = None if (kappa is None or pooled[1] == 0) else (kappa >= float(cfg["kappa_min"]) and fa_ok)
    return {
        "kappa_vs_labels": kappa,
        "kappa_n": len(kp),
        "unclear_excluded": unclear,
        "false_accept_by_arm": {
            a: {"accepted": x[0], "judged": x[1], "rate": rates[a]} for a, x in fa.items()
        },
        "false_accept_pooled": {"accepted": pooled[0], "judged": pooled[1]},
        "false_accept_arms_gated": sorted(gated_arms) if scope == "per_arm" else [],
        "false_accept_min_judged_per_arm": min_n,
        "false_accept_scope": scope,
        "gated": True,
        "ok": ok,
    }


def pinnable(cell: dict, labellable: bool) -> tuple[bool, list[str]]:
    why = []
    if not labellable:
        why.append("B0 unlabellable")
    b = cell["bars"]
    for name in ("B1", "B2", "B3"):
        if b[name]["gated"] and b[name]["ok"] is not True:
            why.append(f"{name} {_word(b[name]['ok'])}")
    for arm, e in b["B4"].items():
        if e["gated"] and e["ok"] is not True:
            why.append(f"B4[{arm}] {_word(e['ok'])}")
    return (not why), why


def verdict_tables(
    pairs: list[dict],
    ceiling: dict,
    bands: dict,
    chunks: dict[str, str],
    emb: c.FrozenEmbedder | None,
    arm_rows: list[dict],
    bars: dict,
) -> dict:
    """PHASE 1 — every verdict the read needs, WITHOUT any label: per cell, per matcher variant, the base and
    arm-corrupted verdicts. Any input defect (a policy needing an anchor on a cross-chunk pair, a missing
    cosine, a cell absent from ceiling.json) raises HERE, before the read ledger is written."""
    pols = sc.policies_with_bands(bands)
    cells: dict[str, list[dict]] = defaultdict(list)
    for p in pairs:
        if p.get("canary") or p["split"] != "heldout":
            continue
        cells[c.scoring_unit(p, bars)[0]].append(p)
    if (
        emb is None
    ):  # the no-cosines mode (PREREG rev 2): refuse a pinned band any scored policy would consult
        sc.refuse_no_cosines_with_a_band(
            pols, {c.scoring_unit(p, bars)[1] for ps in cells.values() for p in ps}
        )
    arms_by_pair: dict[str, list[dict]] = defaultdict(list)
    for r in arm_rows:
        if r.get("row_b") is not None:
            arms_by_pair[r["pair_id"]].append(r)
    out: dict = {}
    for key in sorted(cells):
        ps = cells[key]
        pops = {c.scoring_unit(p, bars)[1] for p in ps}
        if len(pops) != 1:
            raise c.CalibError(
                f"cell {key} mixes populations {sorted(pops)}: a cell is scored under ONE policy"
            )
        pop = pops.pop()
        if key not in ceiling["cells"]:
            raise c.CalibError(f"ceiling.json has no cell {key}")
        tab: dict = {"population": pop, "pairs": ps, "variants": {}}
        for var in ["matcher", *sc.KNOWN_WORSE]:
            pol = pols[pop] if var == "matcher" else sc.known_worse(pols[pop], var)
            if pol is None:
                continue
            base = {p["pair_id"]: sc.verdict(p, pol, chunks, emb).verdict for p in ps}
            arm_v = {
                (p["pair_id"], r["arm"]): sc.verdict(p, pol, chunks, emb, row_b=r["row_b"]).verdict
                for p in ps
                for r in arms_by_pair.get(p["pair_id"], [])
            }
            tab["variants"][var] = (base, arm_v)
        out[key] = tab
    return out


def read(
    pairs: list[dict],
    labels: dict[str, dict],
    ceiling: dict,
    bands: dict,
    chunks: dict[str, str],
    emb: c.FrozenEmbedder | None,
    arm_rows: list[dict],
    bars: dict,
    judge: dict | None,
    tables: dict | None = None,
    cluster_of: dict[str, str] | None = None,
    report_only_ids: frozenset[str] = frozenset(),
) -> dict:
    """PHASE 2 — join the held-out labels to the phase-1 verdicts and read every bar. ``cluster_of`` (chunk id ->
    document / family cluster) adds the report-only cluster-bootstrap reading (PREREG revision 2 §5a).
    ``report_only_ids`` (R-136-27): the registered report-only pairs, split OUT of ``pairs`` by the caller — their
    labels are legitimate (and required, over the whole pack, by validate_heldout_labels) but join no gated table."""
    tables = (
        tables
        if tables is not None
        else verdict_tables(pairs, ceiling, bands, chunks, emb, arm_rows, bars)
    )
    check_join(pairs, labels, tables, ceiling, bars, report_only_ids)
    out_cells: dict = {}
    rows_by: dict[str, dict[str, list]] = defaultdict(dict)
    for key, tab in tables.items():
        ps, pop = tab["pairs"], tab["population"]
        ce = ceiling["cells"][key]
        cell: dict = {"population": pop, "held_out_pairs": len(ps)}
        for var, (base, arm_v) in tab["variants"].items():
            rows = [
                (p, base[p["pair_id"]], c.collapse(p["task"], labels[p["pair_id"]], bars))
                for p in ps
            ]
            res = bars_for(rows, arm_v, float(ce["bar_value_b1_b2"]), pop, bars)
            rows_by[key][var] = rows
            if var == "matcher":
                cell["bars"] = res
                cell["excluded_labels"] = sum(1 for _p, _v, lab in rows if lab == c.EXCL)
                if pop == "S":
                    cell["B5"] = b5(rows, judge, bars) if judge else {"gated": True, "ok": None}
                    cell["fallback_option_2"] = cell["B5"]["ok"] is not True
                ok, why = pinnable(cell, bool(ce["labellable"]))
                cell["pinnable"], cell["not_pinnable_because"] = ok, why
            else:
                cell.setdefault("known_worse_report_only", {})[var] = {
                    "separates_on": [
                        name
                        for name in ("B1", "B2", "B3")
                        if cell["bars"][name]["ok"] is True and res[name]["ok"] is not True
                    ]
                    + [
                        f"B4[{arm}]"
                        for arm in res["B4"]
                        if cell["bars"]["B4"][arm]["ok"] is True
                        and res["B4"][arm]["ok"] is not True
                    ],
                    "bars": res,
                }
        out_cells[key] = cell
    pops: dict[str, list[str]] = defaultdict(list)
    for key, cell in out_cells.items():
        pops[cell["population"]].append(key)
    return {
        "cells": out_cells,
        "populations": {
            pop: population_reading(
                pop, sorted(ks), out_cells, rows_by, ceiling, bars, cluster_of=cluster_of
            )
            for pop, ks in sorted(pops.items())
        },
    }


def check_join(
    pairs: list[dict],
    labels: dict[str, dict],
    tables: dict,
    ceiling: dict,
    bars: dict,
    report_only_ids: frozenset[str] = frozenset(),
) -> None:
    """Every refusal the label JOIN can raise, as one label-blind check (Fable r4 MAJOR-1 on lane TRACKB): main() runs
    it BEFORE the one-read ledger is written, so nothing after the ledger can refuse. Membership: a label id is a
    held-out pair of the gated ``pairs`` or a registered report-only pair; completeness: every gated table pair is
    labelled; the pooled ceiling entry exists for every population read under [b1].pooling = "population"."""
    by_id = {p["pair_id"]: p for p in pairs}
    for pid in labels:
        if pid in report_only_ids:
            continue
        if pid not in by_id or by_id[pid]["split"] != "heldout":
            raise c.CalibError(f"labels-heldout carries a non-held-out pair {pid}")
    for tab in tables.values():
        for p in tab["pairs"]:
            if p["pair_id"] not in labels:
                raise c.CalibError(f"held-out pair {p['pair_id']} has no final label")
    # Fable r5 MINOR-1: the SHAPE of every ceiling entry the read will index, so a damaged ceiling.json refuses here
    # rather than crashing (KeyError) after the ledger
    for key in sorted(tables):
        _check_ceiling_entry(ceiling["cells"].get(key), key, need_labellable=True)
    if bars["b1_match_precision"].get("pooling", "cell") == "population":
        for pop in sorted({tab["population"] for tab in tables.values()}):
            if f"POP:{pop}" not in ceiling["cells"]:
                raise c.CalibError(f"ceiling.json has no pooled entry POP:{pop}")
            _check_ceiling_entry(
                ceiling["cells"][f"POP:{pop}"], f"POP:{pop}", need_labellable=False
            )


def _check_ceiling_entry(ce: object, key: str, *, need_labellable: bool) -> None:
    if not isinstance(ce, dict):
        raise c.CalibError(f"ceiling.json cell {key} is not an object")
    bv = ce.get("bar_value_b1_b2")
    if isinstance(bv, bool) or not isinstance(bv, int | float):
        raise c.CalibError(
            f"ceiling.json cell {key}: bar_value_b1_b2 missing or not a number ({bv!r})"
        )
    if need_labellable and not isinstance(ce.get("labellable"), bool):
        raise c.CalibError(
            f"ceiling.json cell {key}: labellable missing or not a boolean ({ce.get('labellable')!r})"
        )


def _pooled(rows: list, verdict: str, want: str, bar: float) -> dict:
    sel = [p for p, v, lab in rows if v == verdict and lab != c.EXCL]
    k = sum(1 for _p, v, lab in rows if v == verdict and lab == want)
    lb, ne = _lb(k, sel)
    return {
        "k": k,
        "n": len(sel),
        "wilson_n": ne,
        "wilson_lb": lb,
        "bar": bar,
        "ok": (lb >= bar) if sel else None,
    }


#: PREREG revision 2 §5a: the CLUSTER-BOOTSTRAP reading (report-only) — clusters resampled with replacement within each
#: language cell (stratified), BOOT_B resamples, seed BOOT_SEED, the BOOT_ALPHA percentile as the lower bound
BOOT_B = 2000
BOOT_SEED = 118
BOOT_ALPHA = 0.025


def load_clusters(pack: Path, cluster_map: Path | None = None) -> dict[str, str] | None:
    """chunk id -> cluster: the pack's chunk-docs.jsonl document key, optionally merged into families by a JSON map
    {document key: family}. None when the pack carries no chunk-docs.jsonl."""
    f = pack / "chunk-docs.jsonl"
    if not f.is_file():
        return None
    fam = json.loads(cluster_map.read_text(encoding="utf-8")) if cluster_map else {}
    return {r["chunk_id"]: str(fam.get(r["doc"], r["doc"])) for r in c.read_jsonl(f)}


def check_clusters(pairs: list[dict], cluster_of: dict[str, str]) -> None:
    missing = sorted(
        p["pair_id"]
        for p in pairs
        if p["split"] == "heldout" and not p.get("canary") and p["chunk_id"] not in cluster_of
    )
    if missing:
        raise c.CalibError(f"{len(missing)} held-out pair(s) have no cluster (first {missing[0]})")


def cluster_bootstrap(
    groups: list[list[tuple[dict, str, str]]],
    verdict: str,
    want: str,
    cluster_of: dict[str, str],
    bar: float,
) -> dict:
    """Report-only: the BOOT_ALPHA percentile of k/n over cluster resamples, stratified by language cell. A thin
    cluster count (one textbook carrying a language) shows here as a wide interval; the Wilson bound cannot see it."""
    strata: list[list[tuple[int, int]]] = []
    k0 = n0 = 0
    for rows in groups:
        by: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for p, v, lab in rows:
            if v != verdict or lab == c.EXCL:
                continue
            cl = cluster_of[p["chunk_id"]]
            by[cl][0] += int(lab == want)
            by[cl][1] += 1
        strata.append([(x[0], x[1]) for _cl, x in sorted(by.items())])
        k0 += sum(x[0] for x in by.values())
        n0 += sum(x[1] for x in by.values())
    nc = sum(len(st) for st in strata)
    if n0 == 0:
        return {"clusters": 0, "n": 0, "percentile_lb": None, "bar": bar}
    rng = random.Random(BOOT_SEED)
    stats = []
    for _ in range(BOOT_B):
        k = n = 0
        for st in strata:
            for _j in range(len(st)):
                kk, nn = st[rng.randrange(len(st))]
                k += kk
                n += nn
        stats.append(k / n)
    stats.sort()
    lb = stats[int(BOOT_ALPHA * BOOT_B)]
    return {
        "clusters": nc,
        "n": n0,
        "point": k0 / n0,
        "percentile_lb": lb,
        "bar": bar,
        "B": BOOT_B,
        "seed": BOOT_SEED,
        "alpha": BOOT_ALPHA,
    }


def population_reading(
    pop: str,
    keys: list[str],
    cells: dict,
    rows_by: dict,
    ceiling: dict,
    bars: dict,
    cluster_of: dict[str, str] | None = None,
) -> dict:
    """R-109-35: B1 / B2 read on the population's language cells POOLED (bar value from the POOLED agreement, ceiling
    entry "POP:<pop>"), each language cell's own B1 point precision must reach that bar, B3 and every gated B4 arm per
    language cell, every language cell labellable. With [b1].pooling = "cell" the old per-cell rule applies (a
    population is pinnable iff every cell is)."""
    b1c, b2c = bars["b1_match_precision"], bars["b2_nomatch_predictive_value"]
    if b1c.get("pooling", "cell") != "population":
        return {
            "cells": keys,
            "rule": "per-cell",
            "pinnable": all(cells[k]["pinnable"] for k in keys),
        }
    pe = ceiling["cells"].get(f"POP:{pop}")
    if pe is None:
        raise c.CalibError(f"ceiling.json has no pooled entry POP:{pop}")
    bar = float(pe["bar_value_b1_b2"])
    out: dict = {
        "cells": keys,
        "rule": "pooled (R-109-35)",
        "bar": bar,
        "B1_gated": pop in b1c["gated_populations"],
        "B2_gated": pop in b2c["gated_populations"],
        "point_check": bool(b1c.get("per_language_point_check", False)),
        "variants": {},
    }
    for var in sorted(rows_by[keys[0]]):
        if any(var not in rows_by[k] for k in keys):
            continue
        rows = [r for k in keys for r in rows_by[k][var]]
        point = {}
        for k in keys:
            m = [lab for _p, v, lab in rows_by[k][var] if v == "MATCH" and lab != c.EXCL]
            prec = (sum(1 for lab in m if lab == c.POS) / len(m)) if m else None
            point[k] = {
                "n": len(m),
                "precision": prec,
                "ok": (prec >= bar) if prec is not None else None,
            }
        out["variants"][var] = {
            "B1_pooled": _pooled(rows, "MATCH", c.POS, bar),
            "B2_pooled": _pooled(rows, "NO_MATCH", c.NEG, bar),
            "B1_point_by_language": point,
        }
    mv = out["variants"]["matcher"]
    if cluster_of is not None:
        groups = [rows_by[k]["matcher"] for k in keys]
        out["cluster_bootstrap_report_only"] = {
            "B1_pooled": cluster_bootstrap(groups, "MATCH", c.POS, cluster_of, bar),
            "B2_pooled": cluster_bootstrap(groups, "NO_MATCH", c.NEG, cluster_of, bar),
            "B1_by_language": {
                k: cluster_bootstrap([rows_by[k]["matcher"]], "MATCH", c.POS, cluster_of, bar)
                for k in keys
            },
        }
    why = []
    for k in keys:
        if not ceiling["cells"][k]["labellable"]:
            why.append(f"{k}: B0 unlabellable")
        b = cells[k]["bars"]
        if b["B3"]["gated"] and b["B3"]["ok"] is not True:
            why.append(f"{k}: B3 {_word(b['B3']['ok'])}")
        for arm, e in b["B4"].items():
            if e["gated"] and e["ok"] is not True:
                why.append(f"{k}: B4[{arm}] {_word(e['ok'])}")
    if out["B1_gated"]:
        if mv["B1_pooled"]["ok"] is not True:
            why.append(f"pooled B1 {_word(mv['B1_pooled']['ok'])}")
        if out["point_check"]:
            for k, e in mv["B1_point_by_language"].items():
                if e["ok"] is not True:
                    why.append(f"{k}: B1 point precision {_word(e['ok'])}")
    if out["B2_gated"] and mv["B2_pooled"]["ok"] is not True:
        why.append(f"pooled B2 {_word(mv['B2_pooled']['ok'])}")
    out["pinnable"], out["not_pinnable_because"] = (not why), why
    return out


def report_lines(res: dict) -> list[str]:
    """Gated bars carry PASS / FAIL / NO READING; report-only readings carry the word 'reading' only."""
    lines = []
    for key, cell in res["cells"].items():
        lines.append(f"CELL {key} (policy {cell['population']}, held-out {cell['held_out_pairs']})")
        for name in ("B1", "B2", "B3"):
            e = cell["bars"][name]
            fig = (
                f"LB {e['wilson_lb']:.4f} vs {e['bar']:.4f} (k {e['k']} / n {e['n']}, wilson_n {e['wilson_n']})"
                if name != "B3"
                else f"non-match share {e['non_match_share']} (match_lower_recall_on_same "
                f"{e['match_lower_recall_on_same']}, match_upper_recall_on_same {e['match_upper_recall_on_same']})"
            )
            lines.append(f"  {name} {_word(e['ok']) if e['gated'] else 'reading'}: {fig}")
        for arm, e in cell["bars"]["B4"].items():
            tag = _word(e["ok"]) if e["gated"] else f"reading ({e['routed_to']})"
            lines.append(
                f"  B4[{arm}] {tag}: corrupted {e['corrupted_match_rate']} vs base {e['base_match_rate']} "
                f"(n {e['n']})"
            )
        if "B5" in cell:
            lines.append(
                f"  B5 {_word(cell['B5']['ok'])}: {json.dumps(cell['B5'], sort_keys=True)[:300]}"
            )
        lines.append(
            f"  weighted MATCH precision reading: {cell['bars']['weighted_match_precision_report_only']}"
        )
        for var, kw in cell.get("known_worse_report_only", {}).items():
            lines.append(
                f"  known-worse {var} reading: separates on {kw['separates_on'] or 'nothing'}"
            )
        lines.append(
            f"  cell-alone pinnable reading: {'yes' if cell['pinnable'] else 'no'} "
            + "; ".join(cell["not_pinnable_because"])
            .replace("FAIL", "fails")
            .replace("NO READING", "no-reading")
        )
    for pop, e in res["populations"].items():
        if e.get("rule", "").startswith("pooled"):
            mv = e["variants"]["matcher"]
            for name, key, gated in (
                ("B1", "B1_pooled", e["B1_gated"]),
                ("B2", "B2_pooled", e["B2_gated"]),
            ):
                f = mv[key]
                tag = _word(f["ok"]) if gated else "reading"
                lines.append(
                    f"POPULATION {pop} pooled {name} {tag}: LB {f['wilson_lb']:.4f} vs {f['bar']:.4f} "
                    f"(k {f['k']} / n {f['n']}, wilson_n {f['wilson_n']})"
                )
            for k, pt in mv["B1_point_by_language"].items():
                tag = _word(pt["ok"]) if (e["B1_gated"] and e["point_check"]) else "reading"
                lines.append(f"  {k} B1 point precision {tag}: {pt['precision']} (n {pt['n']})")
            cb = e.get("cluster_bootstrap_report_only")
            if cb:
                for name in ("B1_pooled", "B2_pooled"):
                    f = cb[name]
                    lines.append(
                        f"  cluster-bootstrap {name} reading (report-only): percentile LB {f['percentile_lb']}, "
                        f"pooled bar {f['bar']} ({f['clusters']} clusters, n {f['n']})"
                    )
                for k, f in cb["B1_by_language"].items():
                    lines.append(
                        f"  cluster-bootstrap {k} B1 reading (report-only): percentile LB {f['percentile_lb']} "
                        f"({f['clusters']} clusters, n {f['n']})"
                    )
            for var, ve in e["variants"].items():
                if var != "matcher":
                    lines.append(
                        f"  known-worse {var} reading: pooled B1 LB {ve['B1_pooled']['wilson_lb']:.4f} "
                        f"(n {ve['B1_pooled']['n']}), pooled B2 LB {ve['B2_pooled']['wilson_lb']:.4f}"
                    )
        why = "; ".join(e.get("not_pinnable_because", []))
        lines.append(
            f"POPULATION {pop}: pinnable {'yes' if e['pinnable'] else 'no'} ({len(e['cells'])} cells) {why}".rstrip()
        )
    return lines


#: PREREG r3's bars file: a read with it MUST carry --module-pin and --min-bar and honour the report-only class.
#: Keyed on CONTENT too (Fable r4 MINOR-2): the sha256 PREREG r3 G2 pins — a renamed copy is still the r3 bars.
R3_BARS_NAME = "bars-r3-fmg.toml"
R3_BARS_SHA256 = "14485ebe42652f6ebf7723bb1ce0b807b37ef3e261e1d32f2c2eba60fdf419f6"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    for f in (
        "pack",
        "labels-heldout",
        "ceiling",
        "bands",
        "arms",
        "bars",
        "prereg",
        "out",
    ):
        ap.add_argument(f"--{f}", type=Path, required=True)
    ap.add_argument("--judge-verdicts", type=Path, default=None)
    ap.add_argument("--cosines-sha", default=None)
    # PREREG-w1-matcher revision 2 (session-117 lane R1 PLAN R1.1 (c) TOOLING (1) / (2)): the C1 read
    ap.add_argument(
        "--cosines", type=Path, default=None, help="the frozen tier-2 cosines (else --no-cosines)"
    )
    ap.add_argument(
        "--no-cosines",
        action="store_true",
        help="no embedder: refuses when a scored policy has a pinned band (the S-only C1 read)",
    )
    ap.add_argument(
        "--all-heldout",
        action="store_true",
        help="the pack is ALL held-out (C1): any non-held-out pair refuses; chunk-docs.jsonl required",
    )
    ap.add_argument(
        "--cluster-map",
        type=Path,
        default=None,
        help="JSON {document key: family}: merge document clusters into families for the bootstrap reading",
    )
    # Fable r2 on lane TRACKB (session 136): the two PREREG doors as refusals (pins.py), checked BEFORE the ledger
    ap.add_argument(
        "--module-pin",
        type=Path,
        default=None,
        help="the revision's module-pin JSON: running files + the pack's draw-manifest module_sha must equal it",
    )
    ap.add_argument(
        "--min-bar",
        type=float,
        default=None,
        help="refuse when the ceiling's pooled bar value is below this (PREREG r3: 0.90)",
    )
    a = ap.parse_args(argv)
    try:
        ledger = ledger_path(a.pack, c.sha256_file(a.pack / "pairs.jsonl"))
        if ledger.exists():
            raise c.CalibError(
                f"{ledger} exists: the held-out half was already read — a second read needs a new PREREG revision"
            )
        is_r3 = a.bars.name == R3_BARS_NAME or c.sha256_file(a.bars) == R3_BARS_SHA256
        if is_r3 and (a.module_pin is None or a.min_bar is None):
            # Fable r3 MINOR-1 on lane TRACKB: the FM-G read (PREREG r3 §4) carries BOTH doors or does not run
            raise c.CalibError(
                f"--bars {a.bars.name} (PREREG r3): --module-pin and --min-bar are mandatory (r3 §4's read command)"
            )
        if a.module_pin is not None:
            from fact_match_c0 import pins

            pins.check_module_pin(a.module_pin, a.pack / "draw-manifest.json")
        if a.min_bar is not None:
            from fact_match_c0 import pins

            pins.check_min_bar(json.loads(a.ceiling.read_text(encoding="utf-8")), a.min_bar)
        bars, bars_sha = c.load_bars(a.bars)
        shas = {
            "prereg": c.sha256_file(a.prereg),
            "bars": bars_sha,
            "pairs": c.sha256_file(a.pack / "pairs.jsonl"),
            "labels_heldout": c.sha256_file(a.labels_heldout),
            "ceiling": c.sha256_file(a.ceiling),
            "bands": c.sha256_file(a.bands),
            "cosines": c.sha256_file(a.cosines) if a.cosines is not None else None,
            "embedder": "none (--no-cosines)" if a.no_cosines else "frozen cosines",
            "all_heldout": bool(a.all_heldout),
            "arms": c.sha256_file(a.arms),
            "judge_verdicts": c.sha256_file(a.judge_verdicts) if a.judge_verdicts else None,
            "module_pin": c.sha256_file(a.module_pin) if a.module_pin is not None else None,
            "min_bar": a.min_bar,
        }
        pairs = c.read_jsonl(a.pack / "pairs.jsonl")
        # R-136-27 (owner, option B): the registered report-only class is re-derived from the rows and checked against
        # the pack's stamps + manifest (a hand-edited flag refuses); it is kept OUT of every gated table
        man_p = a.pack / "draw-manifest.json"
        manifest = json.loads(man_p.read_text(encoding="utf-8")) if man_p.is_file() else {}
        held_ids: set[str] = set()
        if "report_only" in manifest or is_r3:
            held_ids = report_only.check_pack(pairs, manifest)
        all_pairs = pairs
        pairs, held_pairs = report_only.split(all_pairs, held_ids)
        shas["report_only_pair_ids"] = sorted(held_ids)
        chunks = {r["chunk_id"]: r["text"] for r in c.read_jsonl(a.pack / "chunks.jsonl")}
        ceiling = json.loads(a.ceiling.read_text(encoding="utf-8"))
        bands = json.loads(a.bands.read_text(encoding="utf-8"))["bands"]
        emb = c.resolve_embedder(a.cosines, a.no_cosines, a.cosines_sha)
        if a.all_heldout:
            c.require_all_heldout(all_pairs)
        cluster_of = load_clusters(a.pack, a.cluster_map)
        if cluster_of is None and a.all_heldout:
            raise c.CalibError(
                "--all-heldout: the pack has no chunk-docs.jsonl (the cluster bootstrap needs it)"
            )
        if cluster_of is not None:
            check_clusters(pairs, cluster_of)
        shas["cluster_map"] = c.sha256_file(a.cluster_map) if a.cluster_map else None
        arm_rows = c.read_jsonl(a.arms)
        judge = None
        if a.judge_verdicts:
            judge = {(r["pair_id"], r["arm"]): r for r in c.read_jsonl(a.judge_verdicts)}
        # phase 1: every verdict computed WITHOUT a label, and the label file validated completely (ids, side,
        # enums, completeness) without joining it — every input defect refuses BEFORE the ledger is consumed
        tables = verdict_tables(pairs, ceiling, bands, chunks, emb, arm_rows, bars)
        labels = validate_heldout_labels(all_pairs, c.read_jsonl(a.labels_heldout))
        check_join(pairs, labels, tables, ceiling, bars, frozenset(held_ids))
        ledger.write_text(
            json.dumps(
                {"utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "shas": shas}, indent=1
            )
            + "\n",
            encoding="utf-8",
        )
        res = read(
            pairs,
            labels,
            ceiling,
            bands,
            chunks,
            emb,
            arm_rows,
            bars,
            judge,
            tables,
            cluster_of,
            report_only_ids=frozenset(held_ids),
        )
        if held_ids:
            res["report_only_sub_cell"] = report_only.sub_cell(held_pairs, labels, bars)
    except c.CalibError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    a.out.mkdir(parents=True, exist_ok=True)
    doc = {
        "shas": shas,
        "status": "REPORT-ONLY until the owner pins (D-IMPL-278 decision 1)",
        **c.jsonable(res),
    }
    (a.out / "results.json").write_text(
        json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    lines = [f"prereg_sha {shas['prereg']}", f"bars_sha {shas['bars']}", *report_lines(res)]
    if "report_only_sub_cell" in res:
        sub = res["report_only_sub_cell"]
        lines.append(
            f"REPORT-ONLY SUB-CELL ({sub['rule']}, R-136-27; outside pass/fail, no verdict): n {sub['n']} "
            f"grades by language {json.dumps(sub['by_language'], sort_keys=True)} "
            f"same_fact by language {json.dumps(sub['same_fact_by_language'], sort_keys=True)}"
        )
    (a.out / "report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
