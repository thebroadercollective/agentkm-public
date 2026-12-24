#!/usr/bin/env python3
"""OI-629 Row 3 — THE GATE RULE, run on the pilot reading (PLAN.txt r3 section 2; the rule is stated there once).

Inputs: the pilot reading (read.py --split pilot: its per-document W-B page deltas = the effect pool) and the registry's TEST split
(the realised kept page counts per test source: build_pairs_zh's scorable_transcript_pages_after_thin_cut of the B pair, which the
W pair shares by the render contract). Runs r1.gate (render-null of record + x1.0 pilot pool, GATE_SIMS readings, pinned seed).
No DB, no model plane. Exit 0 = GO, 20 = NO-GO (the 24 test documents are NOT submitted; the pilot reading goes to the owner),
2 = refused (a refused or missing pilot reading, a registry/test-count mismatch).

    python eval/tools/oi629/go.py --pilot-read <run>/read-pilot.json --out <run>/go.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from oi629 import common as C  # noqa: E402
from oi629 import r1 as R  # noqa: E402


def test_page_counts(pairs_doc: dict) -> list[int]:
    """Kept pages per TEST source (arm B pair), in TEST_SOURCES order (pure)."""
    by_src = {
        Path(p["digital"]["raw_path"]).name: int(p["scorable_transcript_pages_after_thin_cut"])
        for p in pairs_doc["pairs"]
        if p.get("split") == "test" and p.get("arm") == "B" and not p.get("excluded")
    }
    missing = [s for s in C.TEST_SOURCES if s not in by_src]
    if missing:
        raise SystemExit(f"REFUSED: the registry has no arm-B test pair for {missing}")
    return [by_src[s] for s in C.TEST_SOURCES]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--pilot-read", type=Path, required=True)
    ap.add_argument("--registry", type=Path, default=C.REGISTRY_DIR)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    if not a.pilot_read.is_file():
        print(f"REFUSED: no pilot reading at {a.pilot_read}", file=sys.stderr)
        return 2
    pr = json.loads(a.pilot_read.read_text(encoding="utf-8"))
    if pr.get("split") != "pilot" or pr.get("refusals") or "deltas" not in pr:
        print(
            f"REFUSED: the pilot reading is not a clean pilot reading (refusals {pr.get('refusals')})",
            file=sys.stderr,
        )
        return 2
    pool = [v for _, v in sorted(pr["deltas"].items()) if v]
    # branch review r1 MINOR-2: the test counts come from the PINNED registry only (load_suite's content-hash cross-check)
    import score_ocr_differential as S

    suite = S.load_suite(a.registry)
    if suite.warnings or not suite.gold_is_pinned:
        print(f"REFUSED: the registry is not pinned: {suite.warnings}", file=sys.stderr)
        return 2
    counts = test_page_counts(json.loads((a.registry / "pairs.json").read_text(encoding="utf-8")))
    if sum(counts) < C.FLOOR_PAIRS or sum(1 for c in counts if c) < C.FLOOR_DOCS:
        print(f"REFUSED: the realised test counts {counts} are below R1's floors", file=sys.stderr)
        return 2
    g = R.gate(pool, counts)  # GATE_SIMS / GATE_SEED as pinned — no override flag
    g["rule"] = (
        "PLAN.txt r3 section 2 THE GATE RULE (x1.0 pilot pool; KW DNS>=0.80 SEP<=0.05; KB SEP>=0.80 DNS<=0.05)"
    )
    g["pilot_read"] = str(a.pilot_read)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(g, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"[go] {'GO' if g['go'] else 'NO-GO'}: known-worse {g['known_worse']} ok={g['known_worse_ok']}; "
        f"known-better x1.0 {g['known_better_x1']} ok={g['known_better_ok']}; pilot pool {g['pilot_pool_docs']} docs / "
        f"{g['pilot_pool_pairs']} pairs; test page counts {counts} -> {a.out}"
    )
    return 0 if g["go"] else 20


if __name__ == "__main__":
    raise SystemExit(main())
