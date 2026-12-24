"""A per-document SUBSET of a tranche submit order (fold r3 MINOR-1: tranche B goes in ONE document at a time; R2 submits
P1-a ALONE). Reads the tranche's ``submit-order.json`` (eval/tools/build_submit_order.py's shape, the file
scripts/e-final/bulk_submit.sh reads) and writes a copy whose ``order`` holds only the named labels' rows, in the file's own
order. REFUSES a label whose sha is not in the order, or an empty subset.

    python -m figpilot.submit_order --order <tranche submit-order.json> --staging-tsv <s128f staging-files.tsv> \
        --labels P1-a --out <run>/order-P1-a.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from figpilot import common as C


def subset(order: dict[str, Any], shas: dict[str, str], labels: list[str]) -> dict[str, Any]:
    want = {shas[lab] for lab in labels}
    rows = [r for r in order.get("order", []) if r.get("sha256") in want]
    have = {r["sha256"] for r in rows}
    missing = [lab for lab in labels if shas[lab] not in have]
    if missing or not rows:
        raise ValueError(f"labels not in the order file: {missing or labels}")
    out = dict(order)
    out["order"] = rows
    out["figpilot_subset"] = {"labels": labels, "of_rows": len(order.get("order", []))}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="figpilot.submit_order")
    ap.add_argument("--order", required=True)
    ap.add_argument("--staging-tsv", required=True)
    ap.add_argument("--labels", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    shas = C.staging_labels(Path(a.staging_tsv))
    labels = [x for x in a.labels.split(",") if x]
    unknown = [x for x in labels if x not in shas]
    if unknown:
        print(f"REFUSED: unknown label(s) {unknown}", file=sys.stderr)
        return C.EXIT_USAGE
    try:
        out = subset(json.loads(Path(a.order).read_text("utf-8")), shas, labels)
    except ValueError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return C.EXIT_USAGE
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, indent=1, sort_keys=True), encoding="utf-8")
    print(f"[submit-order] labels={labels} rows={len(out['order'])} out={a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
