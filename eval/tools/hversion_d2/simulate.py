"""C4 repeatability of the D2 not-worse verdict (EVAL.06): P(same verdict) for a known-neutral and a known-worse arm.

    python eval/tools/hversion_d2/simulate.py --gold-root eval/gold --sims 400 --seed 142 --out <json>

Runs the REAL verdict rule (``score.reading``: every bar leg, both metrics, both runs, the NO READING rules, the margin
fixed from the B runs) over SYNTHESIZED prediction sets on the committed suite's gold (R-139-13: synthesized outputs,
never manipulated inputs). Zero model cost, DB-free, deterministic for a seed.

THE GENERATIVE MODEL (stated, not measured — the imperfection ledger of CARD.txt): every gold claim has a latent
"found" state, found with probability ``q`` (default 0.85, a plausible suite recall). Inside one arm the two runs differ
by ``eps`` flips (default 0.01: temperature 0 is near-deterministic). The prompt edit RE-DRAWS a share ``move``
(default 0.12) of the claims for arm C, with the same ``q`` (a symmetric move: the arm is NEUTRAL in distribution).
Predictions are the gold claims found (precision 1, modality always right), so only the f1 bar can move.

* KNOWN-NEUTRAL (the card's "known better" side, since this card decides "not worse"): C as above -> target PASS.
* KNOWN-WORSE: C additionally loses, on ONE leg (en), enough found claims that its expected f1 falls by
  ``margin + 0.31 x se`` (the card's verdict-level 0.95 FAIL point, TC-FA-4 section 2) -> target FAIL.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from hversion_d2 import score as S
from km.evalx.adapters import ExtractionPrediction
from km.evalx.goldset import ExtractionPassage

C_SHA = "simulated-c-arm"
IDENT = {"sim": {"api_base": "sim", "served_name": "sim"}}


def _f1(recall: float) -> float:
    return 2 * recall / (1 + recall)


def _preds(
    gold: Sequence[ExtractionPassage], found: dict[tuple[str, int], bool]
) -> dict[str, ExtractionPrediction]:
    return {
        p.id: ExtractionPrediction(
            entities=[],
            relations=[],
            claims=[c for j, c in enumerate(p.claims) if found[(p.id, j)]],
        )
        for p in gold
    }


def _run(arm: str, n: int, preds: dict[str, ExtractionPrediction]) -> S.Run:
    h = {
        "arm": arm,
        "run": n,
        "adapter_kind": "live",
        "rendered_sha256": S.MINUS_D2_SHA if arm == "B" else C_SHA,
        "thinking": "false",
        "gold_content_hash": "sim",
        "identity_start": IDENT,
        "identity_end": IDENT,
        "errors": 0,
        "extract_counters": {"truncation_failures": 0},
        "truncations_by_item": {},
        "items": 1000,
    }
    return S.Run(arm=arm, run=n, header=h, preds=preds, target={})


def one(
    gold: Sequence[ExtractionPassage],
    rnd: random.Random,
    *,
    q: float,
    eps: float,
    move: float,
    worse_leg: str | None,
    worse_drop: float,
) -> str:
    keys = [(p.id, j) for p in gold for j in range(len(p.claims))]
    lang = {p.id: p.language for p in gold}
    base = {k: rnd.random() < q for k in keys}
    c_base = {k: (rnd.random() < q) if rnd.random() < move else v for k, v in base.items()}
    if worse_leg is not None:
        c_base = {
            k: (v and not (lang[k[0]] == worse_leg and rnd.random() < worse_drop))
            for k, v in c_base.items()
        }

    def jitter(state: dict[tuple[str, int], bool]) -> dict[tuple[str, int], bool]:
        return {k: (not v) if rnd.random() < eps else v for k, v in state.items()}

    runs = {
        ("B", 1): _run("B", 1, _preds(gold, jitter(base))),
        ("B", 2): _run("B", 2, _preds(gold, jitter(base))),
        ("C", 1): _run("C", 1, _preds(gold, jitter(c_base))),
        ("C", 2): _run("C", 2, _preds(gold, jitter(c_base))),
    }
    return S.reading(gold, runs, expect_sha={"B": S.MINUS_D2_SHA, "C": C_SHA}, gold_hash="sim")[
        "verdict"
    ]


def worse_drop_for(
    gold: Sequence[ExtractionPassage], leg: str, *, q: float, move: float, eps: float
) -> float:
    """The share of the leg's found claims C must lose so its expected f1 falls by margin + 0.31 x se."""
    n = sum(len(p.claims) for p in gold if p.language == leg)
    legs = [x for x in S.BAR_LEGS if any(p.language == x for p in gold)]
    margin = S.margin_factor(len(legs)) * math.sqrt(max(0.0, S.D_FLOOR) / n)
    d_cb = 2 * q * (1 - q) * move + 2 * eps  # expected discordance of C_r vs B_r under the model
    se = math.sqrt(d_cb / n)
    target = margin + 0.31 * se
    r1 = target_recall(_f1(q) - target)
    return 1 - r1 / q


def target_recall(f1: float) -> float:
    return f1 / (2 - f1)


def simulate(
    gold: Sequence[ExtractionPassage],
    *,
    sims: int,
    seed: int,
    q: float = 0.85,
    eps: float = 0.01,
    move: float = 0.12,
) -> dict[str, Any]:
    rnd = random.Random(seed)
    drop = worse_drop_for(gold, "en", q=q, move=move, eps=eps)
    tally: dict[str, dict[str, int]] = {"neutral": {}, "worse": {}}
    for _ in range(sims):
        v = one(gold, rnd, q=q, eps=eps, move=move, worse_leg=None, worse_drop=0.0)
        tally["neutral"][v] = tally["neutral"].get(v, 0) + 1
        v = one(gold, rnd, q=q, eps=eps, move=move, worse_leg="en", worse_drop=drop)
        tally["worse"][v] = tally["worse"].get(v, 0) + 1
    p_better = tally["neutral"].get(S.PASS, 0) / sims
    p_worse = tally["worse"].get(S.FAIL, 0) / sims
    return {
        "sims": sims,
        "seed": seed,
        "model": {
            "q": q,
            "eps": eps,
            "move": move,
            "worse_leg": "en",
            "worse_drop_share": round(drop, 6),
        },
        "tally": tally,
        "P_SAME_KNOWN_BETTER": round(p_better, 4),
        "P_SAME_KNOWN_WORSE": round(p_worse, 4),
        "meets_0.95": p_better >= 0.95 and p_worse >= 0.95,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="C4 repeatability of the D2 not-worse verdict (simulated)."
    )
    ap.add_argument("--gold-root", type=Path, required=True)
    ap.add_argument("--sims", type=int, default=400)
    ap.add_argument("--seed", type=int, default=142)
    ap.add_argument("--q", type=float, default=0.85)
    ap.add_argument("--eps", type=float, default=0.01)
    ap.add_argument("--move", type=float, default=0.12)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    from km.evalx.goldset import load_suite

    gold = [
        p for p in load_suite(a.gold_root, "extraction").items if isinstance(p, ExtractionPassage)
    ]
    res = simulate(gold, sims=a.sims, seed=a.seed, q=a.q, eps=a.eps, move=a.move)
    a.out.write_text(json.dumps(res, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"P_SAME_KNOWN_BETTER={res['P_SAME_KNOWN_BETTER']} P_SAME_KNOWN_WORSE={res['P_SAME_KNOWN_WORSE']} "
        f"meets={res['meets_0.95']} out={a.out}"
    )
    return 0 if res["meets_0.95"] else 1


if __name__ == "__main__":
    sys.exit(main())
