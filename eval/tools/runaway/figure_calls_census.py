"""Plan RUNAWAY R4 / R-122-26 / R-122-45 (OI-609 step 1): the census of the figure stage's per-figure records.

Reads ``PageText.figure_calls`` off the artifacts of a document set and prints COUNTS only — kind_desc x first
finish_reason x screen x analyzer verdict x retry outcome x cut_at, decisions, and final_chars histograms per kind —
plus the documents.meta counters it can see on disk (none: those are DB-side; the census reads artifacts only).
REPORT-ONLY (a diagnostic, D-IMPL-278 decision 1); never a gate.

``--validate-kind <figure-cut-eval local-only dir>``: the fig-kind-v0 validation leg — agreement of the shipped
``figure_kind_desc`` with the R-122-30 blind raters' q5 kind on the rated items where BOTH raters agree, against the
known-worse constant "most frequent class" classifier. Inputs stay local-only; counts out.

    python eval/tools/runaway/figure_calls_census.py --derived-root <derived> [--sha <sha> ...]
    python eval/tools/runaway/figure_calls_census.py --validate-kind eval/reports/session-122/figure-cut-eval/local-only
"""

from __future__ import annotations

import argparse
import glob
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runaway._common import DEFAULT_DERIVED  # noqa: E402  (sys.path set above)

#: fig-kind-v0 class -> the raters' q5 vocabulary (data-table / chart-values / diagram-labels / prose-text / mixed /
#: other). ``mixed`` has no fig-kind-v0 counterpart, so a mixed item can only be missed (stated).
KIND_TO_Q5 = {
    "table": "data-table",
    "chart-graph": "chart-values",
    "diagram-schematic": "diagram-labels",
    "text-page": "prose-text",
    "photo": "other",
    "map": "other",
    "formula": "other",
    "other": "other",
}
CHAR_BUCKETS = (0, 1, 250, 500, 1000, 2000, 4000, 8000)


def _bucket(n: int) -> str:
    lo = max(b for b in CHAR_BUCKETS if n >= b)
    return f">={lo}"


def census(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts over ``figure_calls`` records (the JSON shape on disk). Pure."""
    cells: Counter = Counter()
    decisions: Counter = Counter()
    hist: Counter = Counter()
    for rec in records:
        kind = (rec.get("kind_desc") or {}).get("cls")
        first = rec.get("first") or {}
        retry = rec.get("retry") or {}
        analyzer = (rec.get("analyzer") or {}).get("verdict")
        cells[
            (
                kind,
                first.get("finish_reason"),
                rec.get("screen"),
                analyzer,
                retry.get("outcome"),
                rec.get("cut_at"),
            )
        ] += 1
        decisions[rec.get("decision")] += 1
        hist[(kind, _bucket(int(rec.get("final_chars") or 0)))] += 1
    return {
        "figures": len(records),
        "cut_first_calls": sum(
            1 for r in records if (r.get("first") or {}).get("finish_reason") == "length"
        ),
        "kept_cut": sum(1 for r in records if r.get("cut_at") is not None),
        "retried": sum(1 for r in records if r.get("retry")),
        "decisions": dict(sorted(decisions.items(), key=lambda kv: str(kv[0]))),
        "cells": {
            " | ".join(map(str, k)): v for k, v in sorted(cells.items(), key=lambda kv: str(kv[0]))
        },
        "final_chars_by_kind": {
            f"{k} {b}": v for (k, b), v in sorted(hist.items(), key=lambda kv: str(kv[0]))
        },
    }


def read_records(derived_root: str, shas: list[str] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    dirs = (
        [Path(derived_root) / "pagetext" / s for s in shas]
        if shas
        else sorted(p for p in (Path(derived_root) / "pagetext").iterdir() if p.is_dir())
    )
    for d in dirs:
        for p in sorted(glob.glob(f"{d}/*.json")):
            pt = json.loads(Path(p).read_text(encoding="utf-8"))
            out.extend((pt.get("figure_calls") or {}).values())
    return out


def validate_kind(local_only: Path) -> dict[str, Any]:
    """fig-kind-v0 vs the blind raters' agreed q5 kind (counts only; inputs local-only)."""
    from km.ingest.figure_stage import figure_kind_desc, parse_figure_output

    items = {
        (row := json.loads(ln))["item_id"]: row
        for ln in (local_only / "items.jsonl").read_text(encoding="utf-8").splitlines()
        if ln.strip()
    }
    key = json.loads((local_only / "blind" / "key.json").read_text(encoding="utf-8"))
    votes: dict[str, dict[str, str]] = {"A": {}, "B": {}}
    for f in sorted((local_only / "blind").glob("ratings-*-*.json")):
        rater = f.name.split("-")[1]
        data = json.loads(f.read_text(encoding="utf-8"))
        for row in data["ratings"] if isinstance(data, dict) else data:
            votes[rater][key[row["id"]]] = row["q5"]
    agreed = {i: votes["A"][i] for i in votes["A"] if votes["B"].get(i) == votes["A"][i]}
    gold = Counter(agreed.values())
    constant = gold.most_common(1)[0][0] if gold else None
    hit = hit_const = 0
    confusion: Counter = Counter()
    for iid, q5 in agreed.items():
        text = Path(items[iid]["text_path"]).read_text(encoding="utf-8")
        cls = figure_kind_desc(parse_figure_output(text).description)["cls"]
        pred = KIND_TO_Q5[cls]
        confusion[(q5, pred)] += 1
        hit += pred == q5
        hit_const += constant == q5
    return {
        "rule": "fig-kind-v0",
        "rated_items": len(votes["A"]),
        "agreed_items": len(agreed),
        "gold_q5": dict(gold),
        "fig_kind_v0_agree": hit,
        "constant_classifier": constant,
        "constant_agree": hit_const,
        "confusion(q5 -> pred)": {f"{a} -> {b}": v for (a, b), v in sorted(confusion.items())},
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--derived-root", default=DEFAULT_DERIVED)
    ap.add_argument("--sha", action="append", default=None)
    ap.add_argument("--validate-kind", default=None)
    args = ap.parse_args(argv)
    if args.validate_kind:
        print(json.dumps(validate_kind(Path(args.validate_kind)), indent=1))
        return 0
    print(
        json.dumps(census(read_records(args.derived_root, args.sha)), indent=1, ensure_ascii=False)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
