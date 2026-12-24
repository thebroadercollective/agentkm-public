"""Diagnostic-sitting readout (session 43) — plan §3, pure files.

Scores the owner's diagnostic verdicts against the three slice arms. Pre-declared
readouts only (docs/plans/session-43/diagnostic-sitting-plan.md §3):

- slot 2 + slot-3 merges: winner confident-merge false-merge count/rate (headline);
- slot-1 demotions: owner accept-rate among demoted baseline merges (demotion cost)
  vs owner rejects there (prevented false merges);
- slot 3: unbiased spot agreement/precision anchor, per arm;
- convention (§4.1): machine abstain on owner `unsure` = agreement; a confident
  machine verdict on `unsure` is EXCLUDED from precision denominators.

No gate is evaluated. DIAGNOSTIC output: sizes the risk, picks the final winner.

Exit codes: 0 clean · 2 input problem (missing/incomplete verdicts vs manifest).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from adjudication_diag_draw import has_signal

ARMS = ("f6-f2-m3-verifier-stack", "f6-m3-verifier-stack", "baseline-production")
WINNER = ARMS[0]
CONFIDENT = {"merge", "reject"}
#: owner verdict -> the machine action that agrees with it
AGREE = {"accept": "merge", "reject": "reject"}


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--gold", type=Path, default=Path("eval/reports/session-43/diag-sitting/gold"))
    ap.add_argument("--slice-dir", type=Path, default=Path("eval/reports/session-42/slice-3k"))
    ap.add_argument(
        "--out", type=Path, default=Path("eval/reports/session-43/diag-sitting/readout")
    )
    args = ap.parse_args(argv)

    manifest_lines = load_jsonl(args.gold / "manifest.jsonl")
    if not manifest_lines or not manifest_lines[0].get("_header"):
        print("input problem: gold manifest missing/headerless", file=sys.stderr)
        return 2
    items = {r["item_id"]: r for r in manifest_lines[1:]}
    verdicts = {v["item_id"]: v for v in load_jsonl(args.gold / "verdicts.jsonl")}
    # Skipped items (sit-tool `s`): counted and EXCLUDED, never silently absent
    # (review-2 advisory 4 — one accidental skip must not brick the readout).
    skipped = sorted(i for i in items if i not in verdicts)
    for i in skipped:
        del items[i]
    if not items:
        print("input problem: no manifest item carries a verdict", file=sys.stderr)
        return 2
    stray = [i for i in verdicts if i not in items]
    if stray:
        print(f"input problem: {len(stray)} verdicts not in the manifest", file=sys.stderr)
        return 2

    arm_by_pair: dict[str, dict[str, dict]] = {}
    for arm in ARMS:
        arm_by_pair[arm] = {
            r["pair_key"]: r for r in load_jsonl(args.slice_dir / arm / "decisions.jsonl")
        }

    def rowset(pred) -> list[tuple[dict, dict]]:
        return [(it, verdicts[iid]) for iid, it in items.items() if pred(it)]

    def score(rows: list[tuple[dict, dict]], arm: str) -> dict[str, Any]:
        """Agreement + confident-verdict precision for one arm over `rows`."""
        agree = disagree = excluded = 0
        fm = fr = 0  # false merge / false reject among confident verdicts
        conf = abstain_on_decided = 0
        for it, v in rows:
            action = arm_by_pair[arm][it["pair_key"]]["action"]
            owner = v["verdict"]
            if owner == "unsure":
                if action in CONFIDENT:
                    excluded += 1
                else:
                    agree += 1
                continue
            if action not in CONFIDENT:
                # review-2 advisory 5: not agreement, not an error — tracked apart so
                # more-abstaining arms are not debited as if wrong.
                abstain_on_decided += 1
                continue
            conf += 1
            if action == AGREE[owner]:
                agree += 1
            else:
                disagree += 1
                if action == "merge":
                    fm += 1
                else:
                    fr += 1
        n = agree + disagree
        return {
            "n": len(rows),
            "agreement": round(agree / n, 4) if n else None,
            "confident": conf,
            "abstain_on_decided": abstain_on_decided,
            "false_merges": fm,
            "false_rejects": fr,
            "confident_precision": round((conf - fm - fr) / conf, 4) if conf else None,
            "unsure_excluded": excluded,
        }

    out: dict[str, Any] = {
        "convention": "§4.1: abstain-on-unsure=agree; confident-on-unsure excluded"
    }

    # headline: winner confident merges — slots 2 + 3 ONLY (review-2 MUST-FIX 1: slot-1
    # merges are dispute-selected, not exchangeable with uniform draws; they are
    # reported in confident_changes/wr_boundary instead).
    merges = rowset(
        lambda it: it["diag_slot"] in ("winner_merges", "random_anchor")
        and arm_by_pair[WINNER][it["pair_key"]]["action"] == "merge"
    )
    fm_rows = [
        {
            "pair_key": it["pair_key"],
            "left": it["left"]["canonical_name"],
            "right": it["right"]["canonical_name"],
            "slot": it["diag_slot"],
            "cell": it["diag_cell"],
        }
        for it, v in merges
        if v["verdict"] == "reject"
    ]
    unsure_m = sum(1 for _, v in merges if v["verdict"] == "unsure")
    denom = len(merges) - unsure_m
    # Pre-declared post-stratified at-volume estimator (plan §3, review MUST-FIX 2):
    # slot 2 oversamples the signal stratum ~10x, so the raw pooled rate is biased.
    # Signal membership is recomputed per pair; population weights from the slice.
    slice_rows: dict[str, dict] = {}
    with (args.slice_dir / "manifest.jsonl").open(encoding="utf-8") as fh:
        fh.readline()
        for line in fh:
            if line.strip():
                r = json.loads(line)
                slice_rows[r["pair_key"]] = r
    pops = {"signal": 0, "nonsignal": 0}
    for pk, r in arm_by_pair[WINNER].items():
        if r["action"] == "merge":
            pops["signal" if has_signal(slice_rows[pk]) else "nonsignal"] += 1
    cell_stats = {"signal": {"n": 0, "fm": 0}, "nonsignal": {"n": 0, "fm": 0}}
    for it, v in merges:
        if v["verdict"] == "unsure":
            continue
        c = "signal" if has_signal(slice_rows[it["pair_key"]]) else "nonsignal"
        cell_stats[c]["n"] += 1
        if v["verdict"] == "reject":
            cell_stats[c]["fm"] += 1
    total_pop = pops["signal"] + pops["nonsignal"]
    weighted = (
        sum(
            pops[c] * (cell_stats[c]["fm"] / cell_stats[c]["n"])
            for c in cell_stats
            if cell_stats[c]["n"]
        )
        / total_pop
        if total_pop and all(cell_stats[c]["n"] for c in cell_stats)
        else None
    )
    out["winner_confident_merges"] = {
        "sampled": len(merges),
        "owner_reject": len(fm_rows),
        "owner_unsure": unsure_m,
        "fm_rate_raw_biased": round(len(fm_rows) / denom, 4) if denom else None,
        "fm_rate_post_stratified": round(weighted, 4) if weighted is not None else None,
        "population_weights": pops,
        "cell_stats": cell_stats,
        "false_merge_pairs": fm_rows,
    }

    # demotion cost: slot-1 demoted baseline merges
    dem = rowset(lambda it: it["diag_cell"] in ("m3_merge", "verifier_merge", "other_merge"))
    out["demotions_merge_to_abstain"] = {
        "sampled": len(dem),
        "owner_accept_lost_merges": sum(1 for _, v in dem if v["verdict"] == "accept"),
        "owner_reject_prevented_fm": sum(1 for _, v in dem if v["verdict"] == "reject"),
        "owner_unsure": sum(1 for _, v in dem if v["verdict"] == "unsure"),
        "by_cell": {
            c: {
                "n": len([1 for it, _ in dem if it["diag_cell"] == c]),
                "accept": sum(
                    1 for it, v in dem if it["diag_cell"] == c and v["verdict"] == "accept"
                ),
                "reject": sum(
                    1 for it, v in dem if it["diag_cell"] == c and v["verdict"] == "reject"
                ),
            }
            for c in ("m3_merge", "verifier_merge", "other_merge")
        },
    }
    # review-2 MUST-FIX 2: the W-vs-R boundary census. Under the classification
    # priority these pairs (all W abstain / R reject / B reject) are ALSO the entire
    # baseline reject→abstain demotion class — this section IS that readout.
    wr = rowset(lambda it: it["diag_cell"] == "wr_boundary")
    out["wr_boundary"] = {
        "sampled": len(wr),
        "owner_reject_runnerup_confirmed_w_undercoverage": sum(
            1 for _, v in wr if v["verdict"] == "reject"
        ),
        "owner_accept_runnerup_false_reject_w_abstain_vindicated": sum(
            1 for _, v in wr if v["verdict"] == "accept"
        ),
        "owner_unsure": sum(1 for _, v in wr if v["verdict"] == "unsure"),
        "pairs": [
            {
                "pair_key": it["pair_key"],
                "left": it["left"]["canonical_name"],
                "right": it["right"]["canonical_name"],
                "owner": v["verdict"],
                **{arm: arm_by_pair[arm][it["pair_key"]]["action"] for arm in ARMS},
            }
            for it, v in wr
        ],
    }
    cc = rowset(lambda it: it["diag_cell"] == "confident_change")
    out["confident_changes"] = [
        {
            "pair_key": it["pair_key"],
            "left": it["left"]["canonical_name"],
            "right": it["right"]["canonical_name"],
            "owner": v["verdict"],
            **{arm: arm_by_pair[arm][it["pair_key"]]["action"] for arm in ARMS},
        }
        for it, v in cc
    ]

    # spot anchor (slot 3 only) + informational all-80, per arm
    anchor = rowset(lambda it: it["diag_slot"] == "random_anchor")
    everything = [(it, verdicts[iid]) for iid, it in items.items()]
    out["random_anchor_per_arm"] = {arm: score(anchor, arm) for arm in ARMS}
    out["all_items_per_arm_informational"] = {arm: score(everything, arm) for arm in ARMS}
    out["verdict_totals"] = {
        k: sum(1 for v in verdicts.values() if v["verdict"] == k)
        for k in ("accept", "reject", "unsure")
    }
    out["skipped_items"] = {"count": len(skipped), "item_ids": skipped}

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    md = [
        "# Diagnostic sitting readout (session 43)",
        "",
        "DIAGNOSTIC gold — sizes risk, picks the final winner; never a certification denominator.",
        "",
        "```json",
        json.dumps(out, ensure_ascii=False, indent=2),
        "```",
        "",
    ]
    args.out.with_suffix(".md").write_text("\n".join(md), encoding="utf-8")
    print(
        json.dumps(
            out["winner_confident_merges"]
            | {"demotion_cost": out["demotions_merge_to_abstain"]["owner_accept_lost_merges"]},
            ensure_ascii=False,
        )
    )
    print(f"wrote {args.out.with_suffix('.json')} + .md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
