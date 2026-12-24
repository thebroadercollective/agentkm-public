"""Recount the E-smoke waiver slate by disposition cell (slate Rev 3 method, fold residual S-4).

The slate's headline line — `122 open = 21 RESOLVE / 13 OWNER / 14 DONE / 74 WAIVE` — was produced
by a scratchpad script that was never committed. This is that recount, committed: it reads every
`| OI-N |` row of the four lane tables, classifies it by the FIRST token of its proposed-disposition
cell (column 5 in slices A/B/C, column 6 in slice D), then applies the three adjustments the slate
records in prose (the Rev-2 re-dispositions PB-3/SM-2, the two rows filed after the lanes ran, and
the OI-37 close from `66a764da`). A row present in two slices counts once.

Usage:
    python eval/tools/waiver_slate_recount.py            # prints the table + the headline line
    python eval/tools/waiver_slate_recount.py --closed OI-276,OI-183,...   # subtract rows closed since
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

SLATE = Path(__file__).resolve().parents[2] / "docs/plans/evolution-2/e-smoke-waiver-slate.md"
SLICE_RE = re.compile(r"^## Lane output — .*slice ([A-D])")
ROW_RE = re.compile(r"^\|\s*\**\[?(OI-\d+)")

#: first-token → bucket
BUCKETS = {
    "RESOLVE-BEFORE-SMOKE": "RESOLVE",
    "RESOLVE": "RESOLVE",
    "OWNER-DECISION": "OWNER",
    "ALREADY-DONE-RECORD-ONLY": "DONE",
    "ALREADY-DONE": "DONE",
    "WAIVE": "WAIVE",
    "STAY-DEFERRED-WAIVE": "WAIVE",
}
#: Rev-2 re-dispositions (slate §"The resolve-before-smoke list", PB-3 + SM-2): rows whose lane cell
#: still reads WAIVE / OWNER-DECISION / ALREADY-DONE but were moved to RESOLVE-BEFORE-SMOKE.
REDISPOSITIONED_TO_RESOLVE = {
    "OI-11",
    "OI-45",
    "OI-47",
    "OI-169",
    "OI-123",
    "OI-157",
    "OI-249",
    "OI-240",
    "OI-243",
    "OI-218",
}
#: filed after the lanes ran (slate totals table, penultimate row) — and the three session-66
#: rows the slate never saw (OI-281/282/283, filed after Rev 3; Fable fold of the sitting slate, S67).
#: A row not in any lane table has NO proposed disposition: it is reported as UNSLATED, never guessed.
FILED_AFTER_LANES = {
    "OI-280": "RESOLVE",
    "OI-279": "WAIVE",
    "OI-281": "UNSLATED",
    "OI-282": "UNSLATED",
    "OI-283": "UNSLATED",
}
#: the id range no lane covered (slice A = OI-7…93, slice B = OI-100…199). Only OI-99 is open there
#: (DISPOSITIONED-SCHEDULED to E-final's post-drain census, D-IMPL-231); OI-94/96 are RESOLVED.
LANE_GAP = {"OI-99": "SCHEDULED"}
#: closed by the registry corrections the slate itself ordered (S-1, commit 66a764da)
CLOSED_BY_SLATE_CORRECTIONS = {"OI-37"}


def classify(cell: str) -> str | None:
    head = cell.strip().lstrip("*")
    tok = head.split()[0].rstrip("*—:,") if head else ""
    # "**RULED — RESOLVE-BEFORE-SMOKE (Rev 2, PB-3)**": the ruling word leads, the disposition follows
    if tok == "RULED":
        tok = head.split("—", 1)[1].strip().split()[0] if "—" in head else tok
    for key, bucket in BUCKETS.items():
        if tok.startswith(key):
            return bucket
    return None


def recount(text: str) -> tuple[dict[str, str], list[str]]:
    rows: dict[str, str] = {}
    unclassified: list[str] = []
    slice_id = None
    for line in text.splitlines():
        m = SLICE_RE.match(line)
        if m:
            slice_id = m.group(1)
            continue
        if slice_id is None or line.startswith("## "):
            if line.startswith("## ") and not SLICE_RE.match(line):
                slice_id = None
            continue
        r = ROW_RE.match(line)
        if not r:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        col = 5 if slice_id == "D" else 4
        oi = r.group(1)
        if oi in rows:
            continue
        bucket = classify(cells[col]) if len(cells) > col else None
        if bucket is None:
            unclassified.append(
                f"{oi} (slice {slice_id}): {cells[col][:60] if len(cells) > col else '<no cell>'}"
            )
            continue
        rows[oi] = bucket
    for oi in REDISPOSITIONED_TO_RESOLVE:
        if oi in rows:
            rows[oi] = "RESOLVE"
    rows.update(FILED_AFTER_LANES)
    rows.update(LANE_GAP)
    for oi in CLOSED_BY_SLATE_CORRECTIONS:
        rows.pop(oi, None)
    return rows, unclassified


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--closed", default="", help="comma-separated OI ids closed since the slate")
    ap.add_argument("--slate", type=Path, default=SLATE)
    ns = ap.parse_args(argv)
    rows, unclassified = recount(ns.slate.read_text(encoding="utf-8"))
    closed = {c.strip() for c in ns.closed.split(",") if c.strip()}
    for oi in closed:
        rows.pop(oi, None)
    c = Counter(rows.values())
    order = ["RESOLVE", "OWNER", "DONE", "WAIVE", "UNSLATED", "SCHEDULED"]
    print(
        f"{len(rows)} open = "
        + " / ".join(f"{c[b]} {b}" for b in order if b in c or b in order[:4])
    )
    for b in order:
        ids = sorted((oi for oi, v in rows.items() if v == b), key=lambda s: int(s[3:]))
        print(f"  {b:8} {len(ids):3}  {' '.join(ids)}")
    if unclassified:
        print("UNCLASSIFIED rows (fix the slate cell or this script):", file=sys.stderr)
        for u in unclassified:
            print("  " + u, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
