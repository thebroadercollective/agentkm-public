"""KW-S — the WRONG-CLAIM-SPAN known-worse of lane L-CT (session 115; PLAN ROW 1 (b)), applied OFFLINE to a FROZEN
capture (probe p11: a wrong span injected at the builder is dropped by the tier's grounding, so it can only be tested on
the capture — lane L-FIX p10's pattern). Report-only; no DB, no plane.

Every captured claim_row citation's claim span is moved to its HOLDING CHUNK's start, keeping its length and its quote
sha256 — the residual's exact case "a wrong span inside the correct chunk". citecheck must then read claim_span_failed
on every perturbed row cite (and, under C2, such a row is off-evidence). A row already starting at its chunk start
cannot be moved this way: counted, not perturbed.

CLI::

    python -m surge.ct_perturb --raw <ROWS raw.jsonl> --out <KW-S raw.jsonl>
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any


def perturb_record(row: dict[str, Any]) -> tuple[dict[str, Any], dict[str, int]]:
    out = copy.deepcopy(row)
    stats = {"row_cites_perturbed": 0, "row_cites_already_at_chunk_start": 0}
    for c in out.get("citations") or []:
        if c.get("kind") != "claim_row":
            continue
        cs, ce, chs = c.get("claim_char_start"), c.get("claim_char_end"), c.get("char_start")
        if cs is None or ce is None or chs is None:
            continue
        if cs == chs:
            stats["row_cites_already_at_chunk_start"] += 1
            continue
        c["claim_char_start"] = chs
        c["claim_char_end"] = chs + (ce - cs)
        stats["row_cites_perturbed"] += 1
    return out, stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.ct_perturb", description=__doc__.splitlines()[0]
    )
    ap.add_argument("--raw", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args(argv)
    total: Counter = Counter()
    lines = []
    for line in args.raw.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("kind") == "header":
            row = {**row, "ct_arm": "kw-s", "ct_kws_source_raw": str(args.raw)}
        else:
            row, stats = perturb_record(row)
            total.update(stats)
        lines.append(json.dumps(row, ensure_ascii=False))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps(dict(total), sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
