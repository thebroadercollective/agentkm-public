#!/usr/bin/env python3
"""TC-FA-6 — the rows simulation of gate G-5 (lane fa-cards fold r1, review finding 9). REPORT-ONLY. Seeded.

Input: a TC-FA-6 scores file, which carries the per-chunk count rows of every cell and arm and, beside each row, the
ORDINAL of the document it comes from (no id, no text). For every unit the reading reads (a cell at the decisive size,
or the pooled residual over its member cells) the simulation resamples the rows, target and control independently,
re-reads the unit by the shipped range rule, and reports how often the verdict comes out PASS / FAIL / INCONCLUSIVE /
UNDER_POWERED — two ways:

  chunk       rows resampled one by one with replacement (the r1 simulation's unit: a re-draw of chunks from the
              SAME documents);
  two_stage   documents resampled with replacement, then the chunks of each drawn document resampled with
              replacement (a re-draw of DOCUMENTS). With few documents behind an arm this is the honest figure for
              "would another set of documents read the same".

It decides nothing: the verdict is the scorer's. It is committed BEFORE the verdict line is read (PREREG section 5).

Usage: PYTHONPATH=$PWD/src:$PWD/eval/tools python tc_fa_6_rows_sim.py --scores <scores-fa.json> --out <json> [--iters N]
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from pathlib import Path

import lang_spot_check as L

RESIDUAL = "pooled-residual"
SEED = 20261111
VERDICTS = ("PASS", "FAIL", "INCONCLUSIVE", "UNDER_POWERED")


def resample(rows: list, docs: list[int], rng: random.Random, *, two_stage: bool) -> list:
    """One resample of an arm's count rows, drawn until it holds at least the arm's own number of SAMPLED CLAIMS
    (so a resample is never smaller than the reading it stands for). ``docs[i]`` is the document ordinal of
    ``rows[i]``. ``two_stage``: a document is drawn, then as many of its chunks as it has, with replacement."""
    if len(rows) != len(docs):
        raise ValueError(f"{len(rows)} count rows but {len(docs)} document ordinals")
    need = sum(r[5] for r in rows)
    out: list = []
    got = 0
    if not two_stage:
        while got < need:
            r = rows[rng.randrange(len(rows))]
            out.append(r)
            got += r[5]
        return out
    by_doc: dict[int, list] = {}
    for r, d in zip(rows, docs, strict=True):
        by_doc.setdefault(d, []).append(r)
    keys = sorted(by_doc)
    while got < need:
        chunk_rows = by_doc[keys[rng.randrange(len(keys))]]
        for _ in chunk_rows:
            r = chunk_rows[rng.randrange(len(chunk_rows))]
            out.append(r)
            got += r[5]
    return out


def _unit_arms(scores: dict, unit: str) -> dict[str, tuple[list, list[int]]]:
    members = scores["residual"]["members"] if unit == RESIDUAL else [unit]
    arms: dict[str, tuple[list, list[int]]] = {}
    for arm in ("target", "control"):
        rows: list = []
        docs: list[int] = []
        offset = 0
        for st in members:
            r = scores["count_rows"][st][arm]
            d = scores["count_row_documents"][st][arm]
            rows.extend(r)
            docs.extend(
                x + offset for x in d
            )  # ordinals are per cell: keep the cells' documents distinct
            offset += (max(d) + 1) if d else 0
        arms[arm] = (rows, docs)
    return arms


def simulate(scores: dict, *, iters: int = 2000, seed: int = SEED) -> dict:
    delta = scores.get("recall_only_delta")
    out: dict = {"seed": seed, "iters": iters, "units": {}}
    for unit in sorted(scores["units"]):
        arms = _unit_arms(scores, unit)
        rec: dict = {
            "reading": scores["units"][unit],
            "documents": {a: len(set(arms[a][1])) for a in ("target", "control")},
            "chunks": {a: len(arms[a][0]) for a in ("target", "control")},
        }
        for mode, two_stage in (("chunk", False), ("two_stage", True)):
            rng = random.Random(f"{seed}:{unit}:{mode}")
            tally: Counter = Counter()
            for _ in range(iters):
                t = L.arm_from_counts(resample(*arms["target"], rng, two_stage=two_stage))
                c = L.arm_from_counts(resample(*arms["control"], rng, two_stage=two_stage))
                v = L.range_verdicts(
                    language="fa",
                    per_cell={unit: t},
                    control={unit: c},
                    eval_run_id="tc-fa-6-rows-sim",
                    recall_only_delta=delta,
                )["verdict"][unit]
                tally[v] += 1
            rec[mode] = {v: round(tally[v] / iters, 4) for v in VERDICTS}
        out["units"][unit] = rec
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="TC-FA-6 rows simulation (report-only)")
    ap.add_argument("--scores", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--iters", type=int, default=2000)
    a = ap.parse_args(argv)
    out = simulate(json.loads(a.scores.read_text("utf-8")), iters=a.iters)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for unit, rec in out["units"].items():
        print(
            f"TC-FA-6 ROWS-SIM unit {unit} (reading {rec['reading']}; documents target {rec['documents']['target']} "
            f"control {rec['documents']['control']}; chunks {rec['chunks']['target']} / {rec['chunks']['control']}): "
            f"chunk resample {rec['chunk']}; two-stage resample {rec['two_stage']}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
