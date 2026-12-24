#!/usr/bin/env python3
"""W1 C0 — B0, the labeller ceiling per cell (OI-487 lane M, M3). No matcher is involved.

Per scoring cell (calib.scoring_unit), over the NON-canary pairs:
  * binary-collapse raw agreement a and Cohen's kappa, labeller A vs B, on the cell's primary label
    (fact_match: same_fact; attribute_identity: [inputs].ai_positive_components); pairs where EITHER labeller's
    collapse is EXCL are excluded from a and kappa and counted;
  * the 4-class kappa on the raw primary field (reported);
  * each labeller vs labels-final (binary agreement + kappa);
  * labellable = kappa >= [b0_ceiling].kappa_min_labellable AND excluded share <= [inputs].max_excluded_share;
  * the derived bar value max(0.85, min(0.90, a - 0.05)) for B1/B2;
  * canary attention per labeller (SAME canaries must collapse POS, DIFFERENT canaries NEG; < 9 of 10 flagged);
  * and one POOLED entry per population, "POP:<pop>" (R-109-35): the pooled agreement sets the pooled B1/B2 bar value.
B0 is REPORT-ONLY: it conditions the other bars (an unlabellable cell cannot be pinned); it has no verdict word.

Usage: python eval/tools/fact_match_c0/ceiling.py --pack P --labels-a DIR --labels-b DIR --final-dir D \
           --bars eval/packs/fact-match/bars.toml --out ceiling.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fact_match_c0 import calib as c  # noqa: E402
from fact_match_c0 import merge_labels as ml  # noqa: E402


def load_final(final_dir: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for name in ("labels-final-dev.jsonl", "labels-final-heldout.jsonl"):
        for r in c.read_jsonl(final_dir / name):
            out[r["pair_id"]] = r
    return out


def ceiling(
    pairs: dict[str, dict],
    a: dict[str, dict],
    b: dict[str, dict],
    final: dict[str, dict],
    bars: dict,
) -> dict:
    kmin = float(bars["b0_ceiling"]["kappa_min_labellable"])
    max_ex = float(bars["inputs"]["max_excluded_share"])
    cells: dict[str, list[dict]] = defaultdict(list)
    canary: dict[str, list[dict]] = defaultdict(list)
    for p in pairs.values():
        key, _pop = c.scoring_unit(p, bars)
        (canary if p.get("canary") else cells)[key].append(p)
    out: dict[str, dict] = {}
    pop_binary: dict[str, list] = defaultdict(list)
    pop_n: dict[str, int] = defaultdict(int)
    pop_ex: dict[str, int] = defaultdict(int)
    for key in sorted(set(cells) | set(canary)):
        ps = cells.get(key, [])
        binary, four, excluded = [], [], 0
        va, vb = [], []
        for p in ps:
            t = p["task"]
            ca, cb = c.collapse(t, a[p["pair_id"]], bars), c.collapse(t, b[p["pair_id"]], bars)
            f = final.get(p["pair_id"])
            cf = c.collapse(t, f, bars) if f else c.EXCL
            four.append((str(a[p["pair_id"]][c.PRIMARY[t]]), str(b[p["pair_id"]][c.PRIMARY[t]])))
            if c.EXCL in (ca, cb):
                excluded += 1
            else:
                binary.append((ca, cb))
            if cf != c.EXCL:
                if ca != c.EXCL:
                    va.append((ca, cf))
                if cb != c.EXCL:
                    vb.append((cb, cf))
        if ps:
            pop = c.scoring_unit(ps[0], bars)[1]
            pop_binary[pop] += binary
            pop_n[pop] += len(ps)
            pop_ex[pop] += excluded
        a_raw = c.raw_agreement(binary)
        kappa = c.cohen_kappa(binary)
        ex_share = excluded / len(ps) if ps else 1.0
        labellable = kappa is not None and kappa >= kmin and ex_share <= max_ex
        cs = {}
        for who, lab in (("A", a), ("B", b)):
            ok = 0
            for p in canary.get(key, []):
                want = c.POS if p["canary"] == "SAME" else c.NEG
                ok += c.collapse(p["task"], lab[p["pair_id"]], bars) == want
            n_c = len(canary.get(key, []))
            cs[who] = {"correct": ok, "n": n_c, "flag_below_9_of_10": n_c > 0 and ok < 0.9 * n_c}
        out[key] = {
            "pairs": len(ps),
            "excluded": excluded,
            "excluded_share": ex_share,
            "binary_n": len(binary),
            "raw_agreement_a": a_raw,
            "kappa_binary": kappa,
            "kappa_4class": c.cohen_kappa(four),
            "A_vs_final": {"agreement": c.raw_agreement(va), "kappa": c.cohen_kappa(va)},
            "B_vs_final": {"agreement": c.raw_agreement(vb), "kappa": c.cohen_kappa(vb)},
            "labellable": labellable,
            "unlabellable_reason": None
            if labellable
            else (
                "kappa undefined"
                if kappa is None
                else f"kappa {kappa:.4f} < {kmin}"
                if kappa < kmin
                else f"excluded share {ex_share:.4f} > {max_ex}"
            ),
            "bar_value_b1_b2": c.bar_value(a_raw),
            "canaries": cs,
        }
    # R-109-35: the POOLED agreement per population sets the pooled B1 / B2 bar value (read_calibration POP:<pop>)
    for pop in sorted(pop_binary):
        a_raw, kappa = c.raw_agreement(pop_binary[pop]), c.cohen_kappa(pop_binary[pop])
        ex_share = pop_ex[pop] / pop_n[pop] if pop_n[pop] else 1.0
        out[f"POP:{pop}"] = {
            "pairs": pop_n[pop],
            "excluded": pop_ex[pop],
            "excluded_share": ex_share,
            "binary_n": len(pop_binary[pop]),
            "raw_agreement_a": a_raw,
            "kappa_binary": kappa,
            "labellable": kappa is not None and kappa >= kmin and ex_share <= max_ex,
            "bar_value_b1_b2": c.bar_value(a_raw),
            "pooled": True,
        }
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--pack", type=Path, required=True)
    ap.add_argument("--labels-a", type=Path, required=True)
    ap.add_argument("--labels-b", type=Path, required=True)
    ap.add_argument("--final-dir", type=Path, required=True)
    ap.add_argument("--bars", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    try:
        bars, bars_sha = c.load_bars(a.bars)
        pairs = ml.load_pairs(a.pack)
        la = ml.load_labels(a.labels_a, pairs, "labeller A")
        lb = ml.load_labels(a.labels_b, pairs, "labeller B")
        res = ceiling(pairs, la, lb, load_final(a.final_dir), bars)
    except c.CalibError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    doc = {
        "b0": "REPORT-ONLY (conditions B1-B5; no verdict word)",
        "bars_sha": bars_sha,
        "pairs_sha": c.sha256_file(a.pack / "pairs.jsonl"),
        "cells": c.jsonable(res),
    }
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    for k, v in res.items():
        print(
            f"{k}: n={v['pairs']} a={v['raw_agreement_a']} kappa={v['kappa_binary']} "
            f"labellable={v['labellable']} bar={v['bar_value_b1_b2']:.4f}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
