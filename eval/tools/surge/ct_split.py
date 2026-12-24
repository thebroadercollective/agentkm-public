"""Split cross-arm grader output back into per-arm grade files — lane L-CT (branch review r2 NIT 3).

``grade_fold`` must read each arm's OWN ``grade_prep`` registry (it carries answerable / language_method / items_sent);
the ct registry (``surge.ct_shards``) only maps grading_id -> {arm, unit_id}. So: grade the ct lanes, run this, then
``python -m surge.grade_fold --grades <out-dir>/<arm>.jsonl --registry <that arm's grade_prep registry.json> ...``
once per arm. Report-only plumbing.

CLI::

    python -m surge.ct_split --grades lanes/*.jsonl --ct-registry ct-registry.json --out-dir per-arm/
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from surge.citecheck import read_jsonl, write_jsonl
from surge.ct_shards import split_grades


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.ct_split", description=__doc__.splitlines()[0]
    )
    ap.add_argument("--grades", required=True, nargs="+", type=Path)
    ap.add_argument("--ct-registry", required=True, type=Path)
    ap.add_argument("--out-dir", required=True, type=Path)
    args = ap.parse_args(argv)
    reg = json.loads(args.ct_registry.read_text(encoding="utf-8"))["units"]
    rows: list[dict[str, Any]] = []
    for p in args.grades:
        rows.extend(read_jsonl(p))
    try:
        by_arm = split_grades(rows, reg)
    except ValueError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 6
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for arm, arm_rows in sorted(by_arm.items()):
        write_jsonl(args.out_dir / f"{arm}.jsonl", arm_rows)
    print(json.dumps({arm: len(r) for arm, r in sorted(by_arm.items())}, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
