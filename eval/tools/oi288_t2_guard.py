#!/usr/bin/env python3
"""OI-288 (W8-5 lane G) — does a T2 differential suite still describe the corpus the run manifest names?

Why a separate guard and not a check inside `score_ocr_differential.py`: that scorer is pinned by
COMMIT identity by the closed W8-4 OCR bake-off (`scripts/oi11/pin_verify.py` SCORER_FILES,
`tests/unit/eval_tools/test_oi11_pin_verify.py`); editing it moves the pin (lane-G full gate run 3).
So the scorer stays byte-frozen, its default `--suite-dir` stays the closed original, and every
runline that scores on the post-promotion corpus calls THIS guard first:
`scripts/w8-5/oi288/g_ocr_differential_leg.sh` (the E-final §G leg) and the control arm of
`scripts/session-102/zh_diff_score.sh` (the W8-6 zh leg).

Two readings over the run manifest (default: the suite's own `sources.corpus_manifest`):
* ``unresolved_carriers`` — distinct `differential_pair` ids carried by manifest rows that are NOT
  pair_ids of the suite (after the OI-288 promotion the ORIGINAL `ocr-differential/` reads 12 ids /
  24 rows here: they live in `ocr-differential-oi288/`);
* ``scan_absent`` — suite pairs whose scan half says `in_corpus_manifest` but whose sha is not a
  manifest row (it would score `not_in_db`, visible only in the states ledger).
Either non-zero ⇒ exit 2 with a banner.

    python eval/tools/oi288_t2_guard.py --suite-dir <dir> [--manifest <manifest.json>]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from score_ocr_differential import DiffSuite, load_suite, resolve_recorded_path


def manifest_pair_resolution(suite: DiffSuite, manifest: dict) -> dict:
    ids = {p["pair_id"] for p in suite.pairs}
    rows = manifest.get("files", [])
    shas = {r.get("sha256") for r in rows}
    unresolved = sorted({r["differential_pair"] for r in rows if r.get("differential_pair")} - ids)
    absent = sorted(
        p["pair_id"]
        for p in suite.pairs
        if (p.get("scan") or {}).get("in_corpus_manifest") and p["scan"]["sha256"] not in shas
    )
    return {"unresolved_carriers": unresolved, "scan_absent": absent}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--suite-dir", type=Path, required=True)
    ap.add_argument("--manifest", type=Path, default=None)
    args = ap.parse_args(argv)
    suite = load_suite(args.suite_dir)
    # OI-507: suites now record the corpus manifest repo-relative; resolve through the
    # scorer's OI-312 reader (a bare `Path(rel)` would depend on the cwd).
    mpath = args.manifest or resolve_recorded_path(str(suite.sources.get("corpus_manifest") or ""))
    if not mpath.is_file():
        print(f"REFUSED: no readable run manifest ({mpath})", file=sys.stderr)
        return 2
    res = manifest_pair_resolution(suite, json.loads(mpath.read_text(encoding="utf-8")))
    print(
        f"suite {args.suite_dir} vs manifest {mpath}: unresolved_carriers "
        f"{len(res['unresolved_carriers'])}, scan_absent {len(res['scan_absent'])}"
    )
    if res["unresolved_carriers"] or res["scan_absent"]:
        print(
            "="
            * 78
            + "\nSUITE / CORPUS MISMATCH (OI-288): the run manifest's differential_pair ids do not "
            "resolve against this suite.\nAfter the OI-288 promotion the re-keyed pairs live in "
            "eval/real/gold/ocr-differential-oi288 (content_hash 4965e69d…).\n" + "=" * 78,
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
