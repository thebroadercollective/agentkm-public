"""The H4 adjacency sheet's three tables, computed from frozen logs — review fold MINOR-3.

The sheet `eval/reports/session-85/surge/run1-wrong-evidence-gap.md` states run 1's
`wrong_evidence` class sub-counted by `wrong_evidence_gap_chars`, with a repeat leg as the control
column. The construct-validity rule says such a reading is "computed from frozen logs by a
committed script, never assumed", so this is that script: it takes the two gap citechecks and the
two grade roots and prints (1) the band table, (2) the gap distribution, (3) the band table
restricted to the stable core (the items whose CLASS SET agreed between the two runs).

**REPORT-ONLY** (D-IMPL-278 decision 1). It prints counts. There is no bar, no verdict, no
`km.strata_gates` row, and no PASS/FAIL word anywhere in its output.

It does not recompute a citecheck (that is `python -m surge.citecheck`, which needs
`/srv/km/derived`); it reads the two gap jsonls that command wrote.

CLI::

    python -m surge.gap_sheet --pack eval/real/gold/surge/items.jsonl \\
        --a-gap  eval/reports/session-85/surge/run1-citecheck-gap.jsonl \\
        --c-gap  eval/reports/session-85/surge/run1-repeat-citecheck-gap.jsonl \\
        --a-root eval/reports/session-84/surge/run1/grade \\
        --c-root eval/reports/session-84/surge/run1/grade-repeat
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any

from surge.citecheck import CiteCheck, read_jsonl
from surge.models import SurgeItem
from surge.score import GAP_BANDS, Run, classes_for_item

#: The bands, in report order, as `score` defines them.
BAND_ORDER = tuple(GAP_BANDS)


def load_gaps(path: Path) -> dict[str, CiteCheck]:
    return {
        str(row["unit_id"]): CiteCheck.model_validate(row)
        for row in read_jsonl(path)
        if "unit_id" in row
    }


def _quantile(values: list[int], q: float) -> float | None:
    """The q-quantile by the sheet's own convention (nearest-rank on the sorted values)."""
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return ordered[idx]


def wrong_evidence_units(
    items: dict[str, SurgeItem], run: Run, gaps: dict[str, CiteCheck]
) -> dict[str, int | None]:
    """`unit_id -> gap reading` for every item the run reads as `wrong_evidence`."""
    out: dict[str, int | None] = {}
    for unit_id, check in run.checks.items():
        item = items.get(unit_id)
        if item is None:
            continue
        found, _subs = classes_for_item(item, check, run.grades.get(unit_id))
        if "wrong_evidence" not in found:
            continue
        gap_check = gaps.get(unit_id)
        out[unit_id] = None if gap_check is None else gap_check.wrong_evidence_gap_chars
    return out


def band_counts(readings: dict[str, int | None]) -> dict[str, int]:
    from surge.score import wrong_evidence_gap_band

    counts = dict.fromkeys(BAND_ORDER, 0)
    counts["no_reading"] = 0
    for gap in readings.values():
        if gap is None:
            counts["no_reading"] += 1
        else:
            counts[wrong_evidence_gap_band(int(gap))] += 1
    return counts


def stable_core(items: dict[str, SurgeItem], run_a: Run, run_c: Run) -> set[str]:
    """The items whose CLASS SET was identical in the two runs — `score`'s own definition."""
    core: set[str] = set()
    for unit_id, item in items.items():
        if unit_id not in run_a.checks or unit_id not in run_c.checks:
            continue
        a_classes, _ = classes_for_item(item, run_a.checks[unit_id], run_a.grades.get(unit_id))
        c_classes, _ = classes_for_item(item, run_c.checks[unit_id], run_c.grades.get(unit_id))
        if set(a_classes) == set(c_classes):
            core.add(unit_id)
    return core


def build(
    items: dict[str, SurgeItem],
    run_a: Run,
    run_c: Run,
    gaps_a: dict[str, CiteCheck],
    gaps_c: dict[str, CiteCheck],
) -> dict[str, Any]:
    a_readings = wrong_evidence_units(items, run_a, gaps_a)
    c_readings = wrong_evidence_units(items, run_c, gaps_c)
    core = stable_core(items, run_a, run_c)
    a_values = [int(v) for v in a_readings.values() if v is not None]
    c_values = [int(v) for v in c_readings.values() if v is not None]
    all_a = [c.wrong_evidence_gap_chars for c in gaps_a.values()]
    return {
        "bands": {"run_a": band_counts(a_readings), "run_c": band_counts(c_readings)},
        "totals": {"run_a": len(a_readings), "run_c": len(c_readings)},
        "distribution": {
            side: {
                "n": len(values),
                "min": min(values) if values else None,
                "median": statistics.median(values) if values else None,
                "p90": _quantile(values, 0.90),
                "max": max(values) if values else None,
            }
            for side, values in (("run_a", a_values), ("run_c", c_values))
        },
        "stable_core": {
            "n": len(core),
            "run_a": band_counts({u: g for u, g in a_readings.items() if u in core}),
            "run_c": band_counts({u: g for u, g in c_readings.items() if u in core}),
            "run_a_total": sum(1 for u in a_readings if u in core),
            "run_c_total": sum(1 for u in c_readings if u in core),
        },
        "pack_coverage": {
            "items_with_a_gap_reading": sum(1 for v in all_a if v is not None),
            "items_reading_zero": sum(1 for v in all_a if v == 0),
            "items_without_a_reading": sum(1 for v in all_a if v is None),
            "n_rows": len(all_a),
        },
    }


def render(sheet: dict[str, Any]) -> str:
    lines = ["# H4 adjacency sheet (report-only: counts, no bar, no verdict)", ""]
    lines += ["| gap band | run A | run C (control) |", "|---|---|---|"]
    for band in (*BAND_ORDER, "no_reading"):
        lines.append(
            f"| `{band}` | {sheet['bands']['run_a'][band]} | {sheet['bands']['run_c'][band]} |"
        )
    lines.append(f"| **total** | **{sheet['totals']['run_a']}** | **{sheet['totals']['run_c']}** |")
    lines += ["", "| | run A | run C (control) |", "|---|---|---|"]
    for key in ("n", "min", "median", "p90", "max"):
        lines.append(
            f"| {key} | {sheet['distribution']['run_a'][key]} | {sheet['distribution']['run_c'][key]} |"
        )
    core = sheet["stable_core"]
    lines += ["", f"stable core: {core['n']} items", ""]
    lines += ["| gap band | run A on the core | run C on the core |", "|---|---|---|"]
    for band in (*BAND_ORDER, "no_reading"):
        lines.append(f"| `{band}` | {core['run_a'][band]} | {core['run_c'][band]} |")
    lines.append(f"| **total** | **{core['run_a_total']}** | **{core['run_c_total']}** |")
    cov = sheet["pack_coverage"]
    lines += [
        "",
        f"pack coverage (run A rows): {cov['items_with_a_gap_reading']} of {cov['n_rows']} carry a "
        f"gap reading, {cov['items_reading_zero']} of those read 0, "
        f"{cov['items_without_a_reading']} carry none.",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.gap_sheet",
        description="The H4 adjacency tables from two frozen gap citechecks (report-only).",
    )
    ap.add_argument("--pack", required=True, type=Path)
    ap.add_argument("--a-gap", required=True, type=Path)
    ap.add_argument("--c-gap", required=True, type=Path)
    ap.add_argument("--a-root", required=True, type=Path)
    ap.add_argument("--c-root", required=True, type=Path)
    ap.add_argument("--json-out", type=Path, default=None)
    args = ap.parse_args(argv)

    items = {str(row["id"]): SurgeItem.model_validate(row) for row in read_jsonl(args.pack)}
    run_a = Run(args.a_root, label="run_a")
    run_c = Run(args.c_root, label="run_c")
    sheet = build(items, run_a, run_c, load_gaps(args.a_gap), load_gaps(args.c_gap))
    print(render(sheet))
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(sheet, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
