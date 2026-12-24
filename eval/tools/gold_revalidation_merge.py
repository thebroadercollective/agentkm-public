"""Deterministic merge of the leg-1 Fable audit lane verdicts (session 58).

Enforces the plan's F4 delta: lanes emit CODES only; severity is derived HERE from the
fixed code->severity table, never chosen per-lane. Coverage is validated loudly: every
input id must appear exactly once across the lane outputs or the merge exits nonzero.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

GATE_CODES = frozenset(
    {
        "SPAN_UNREACHABLE",
        "SURFACE_NOT_SUBSTRING",
        "OFFSET_WRONG",
        "NORM_WRONG",
        "LABEL_WRONG",
        "SCHEMA_INVALID",
    }
)
ADVISORY_CODES = frozenset(
    {"LABEL_INCOMPLETE", "RU_UNNATURAL", "TRAP_NONBINDING", "CLAIM_SURFACE_UNANCHORED", "OTHER"}
)


def severity_for(code: str) -> str:
    if code in GATE_CODES:
        return "gate"
    if code in ADVISORY_CODES:
        return "advisory"
    raise ValueError(f"unknown defect code {code!r} — the closed vocabulary was violated")


def load_expected_ids(sources: list[Path]) -> set[str]:
    ids: set[str] = set()
    for src in sources:
        with src.open(encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    ids.add(json.loads(line)["id"])
    return ids


def merge(verdict_files: list[Path], expected: set[str]) -> tuple[list[dict], list[str]]:
    """(merged verdict rows, coverage errors). Rows carry derived severity per defect."""
    seen: Counter[str] = Counter()
    rows: list[dict] = []
    errors: list[str] = []
    for vf in verdict_files:
        with vf.open(encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as exc:
                    errors.append(f"{vf.name}:{n}: invalid JSON ({exc})")
                    continue
                iid = row.get("id")
                if iid is None:
                    errors.append(f"{vf.name}:{n}: verdict without id")
                    continue
                seen[iid] += 1
                row["lane"] = vf.stem
                for d in row.get("defects") or []:
                    try:
                        d["severity"] = severity_for(d.get("code", ""))
                    except ValueError as exc:
                        errors.append(f"{vf.name}:{n}: {exc}")
                rows.append(row)
    missing = sorted(expected - set(seen))
    extra = sorted(set(seen) - expected)
    dupes = sorted(i for i, c in seen.items() if c > 1)
    if missing:
        errors.append(f"{len(missing)} expected ids missing (first: {missing[:5]})")
    if extra:
        errors.append(f"{len(extra)} unexpected ids (first: {extra[:5]})")
    if dupes:
        errors.append(f"{len(dupes)} ids appear more than once (first: {dupes[:5]})")
    return rows, errors


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--verdicts-dir", type=Path, required=True)
    ap.add_argument(
        "--source", type=Path, action="append", required=True, help="input gold jsonl (repeatable)"
    )
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)

    expected = load_expected_ids(args.source)
    files = sorted(args.verdicts_dir.glob("*.jsonl"))
    rows, errors = merge(files, expected)
    with args.out.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    defect_rows = [r for r in rows if r.get("verdict") == "DEFECT"]
    by_code: Counter[str] = Counter()
    gate_items: set[str] = set()
    for r in defect_rows:
        for d in r.get("defects") or []:
            by_code[d.get("code", "?")] += 1
            if d.get("severity") == "gate":
                gate_items.add(r["id"])
    summary = {
        "expected_ids": len(expected),
        "verdict_rows": len(rows),
        "defect_items": len(defect_rows),
        "gate_flag_items": sorted(gate_items),
        "gate_flag_item_count": len(gate_items),
        "by_code": dict(by_code),
        "coverage_errors": errors,
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
