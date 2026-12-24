#!/usr/bin/env python3
"""OI-18 — the twin-sweep band's MACHINE-ADJUDICATED DISPOSITION MIX, read from the journal.

**What this is, in its first sentence: the disposition mix the MACHINE produced over the
twin-sweep band. It is not sweep precision.** A machine verdict is not ground truth, and
``review_items.ref.score`` is not evidence (OI-110). The word "precision" is used below only where
human keys from the OI-423 / OI-340 sittings overlap the band, with n stated — or not at all.

The instrument is the campaign's own decision journal, not a scan: every row of
``decisions.jsonl`` carries ``stratum`` and ``action``, and the twin-sweep band is the rows whose
stratum names ``twin_sweep``. That is a FILE read (round-1 MINOR-8) — cheaper and exact against a
``(kind, status, created_at)`` index scan with a heap filter on the unindexed ``ref->>'source'``
across every ``entity_merge`` row. The DB is needed only for an ``= ANY`` cross-check.

⚠ The journal is streamed, never slurped: `decisions.jsonl` is 29 MB / 29,319 rows.
⚠ The journal directory is READ-ONLY to this instrument. It is never written to.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

#: The band's marker. `twin_sweep.py:244` writes `ref.source = 'twin_sweep'` on the review item;
#: the campaign copies the producer/source into the record's `stratum` as `twin_sweep:<path>`.
BAND = "twin_sweep"


def stream(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                yield json.loads(line)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def census(journal: Path) -> dict[str, Any]:
    by_action: Counter[str] = Counter()
    by_tier: Counter[str] = Counter()
    by_stratum: Counter[str] = Counter()
    overrides: Counter[str] = Counter()
    flips = 0
    total = 0
    item_ids: list[str] = []
    confidences: list[float] = []
    for row in stream(journal):
        stratum = str(row.get("stratum") or "")
        if BAND not in stratum:
            continue
        total += 1
        by_action[str(row.get("action") or "")] += 1
        by_tier[str(row.get("tier") or "")] += 1
        by_stratum[stratum] += 1
        if row.get("override"):
            overrides[str(row["override"])] += 1
        if row.get("replicate_flip"):
            flips += 1
        item_ids.append(str(row.get("item_id") or ""))
        if row.get("confidence") is not None:
            confidences.append(float(row["confidence"]))
    return {
        "journal": str(journal),
        "journal_sha256": sha256(journal),
        "band": BAND,
        "n": total,
        "by_action": dict(sorted(by_action.items())),
        "by_tier": dict(sorted(by_tier.items())),
        "by_stratum": dict(sorted(by_stratum.items())),
        "overrides": dict(sorted(overrides.items())),
        "replicate_flips": flips,
        "confidence_min": min(confidences) if confidences else None,
        "confidence_max": max(confidences) if confidences else None,
        "item_ids": item_ids,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--journal", type=Path, required=True)
    ap.add_argument("--json", type=Path)
    ap.add_argument("--ids", type=Path, help="write the band's item ids, one per line")
    args = ap.parse_args()
    out = census(args.journal)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        body = {k: v for k, v in out.items() if k != "item_ids"}
        args.json.write_text(json.dumps(body, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.ids:
        args.ids.parent.mkdir(parents=True, exist_ok=True)
        args.ids.write_text("\n".join(out["item_ids"]) + "\n", encoding="utf-8")
    print(f"band n={out['n']}  by_action={out['by_action']}  by_tier={out['by_tier']}")
    print(f"journal sha256 {out['journal_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
