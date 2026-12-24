"""Cut the run-1 items a fix TARGETS, by a NAMED committed rule — W8-2 step 4 (D-IMPL-191).

A demonstrated-effect reading needs a subset chosen by a rule that is written down, executable and
frozen BEFORE the demonstration runs: the alternative is a subset drawn after the fact, which
demonstrates whatever it was drawn to demonstrate. Every rule here reads only FROZEN artefacts —
the run's ``raw.jsonl`` (the driver's records, whose ``citations`` are the blocks the composer was
OFFERED, not the ones the answer cited) and its ``citecheck.jsonl`` (the deterministic per-item
verdict block). No database, no model plane, no grades.

Rules
-----
``page_only_chunks_offered``
    Lane A1 / fix F1 / census H1: the item's answer cited NO chunk (``chunk_cites == 0``) while at
    least one ``<chunk>`` block was supplied to the composer. UNANSWERABLE items are deliberately
    kept: they carry the lane's STOP reading (a regen clause must not push a correct page-cited
    abstention into answering), and dropping them would hide it.

The summary also records each selected unit's RUN-1 SHAPE (Fable MINOR-3): ``page_cited`` when the
run-1 answer cited something, ``uncited`` when it cited nothing at all. The rule cuts on
``chunk_cites == 0``, which an answer citing NOTHING also satisfies — but ``page_only_answer`` is
False on an empty cited set, so the fix cannot act on those units and every share they sit in is
diluted by them. The shape goes in the SUMMARY and never on the pack row: ``SurgeItem`` forbids
extra keys, so a column there would make the subset unreadable by the driver it exists to feed.

The output is the PACK ROWS of the selected units, in pack order — a pack the driver can be pointed
at directly, byte-identical to the frozen pack's rows for those ids (so refusal 2's pack sha
reasoning still applies to every field the driver reads).

CLI::

    python -m surge.subset --raw run1/grade/raw.jsonl --citecheck run1/grade/citecheck.jsonl \\
        --pack eval/real/gold/surge/items.jsonl --rule page_only_chunks_offered \\
        --out demo/a1/items.jsonl
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from surge.citecheck import read_jsonl, write_jsonl

#: One rule = one callable over (pack row, raw record row, citecheck row) -> bool. A rule NEVER
#: sees a grade: a subset chosen on a model's judgement of the answer would make the paired
#: comparison circular.
Rule = Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], bool]


def _page_only_chunks_offered(
    item: dict[str, Any], record: dict[str, Any], check: dict[str, Any]
) -> bool:
    offered_chunks = sum(1 for c in record.get("citations", []) if c.get("kind") == "chunk")
    return int(check.get("chunk_cites", 0)) == 0 and offered_chunks >= 1


RULES: dict[str, Rule] = {"page_only_chunks_offered": _page_only_chunks_offered}


def select_subset(
    *, raw: Path, citecheck: Path, pack: Path, rule: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Apply ``rule`` and return (the selected pack rows, a summary).

    An item is skipped, never silently mis-read, when the run has no record for it, when the
    record carries an ``error`` (there is no answer to read) or when the citecheck row carries one.
    Those three counts are in the summary so the subset's denominator is always visible.
    """
    if rule not in RULES:
        raise KeyError(f"unknown subset rule {rule!r}; registered: {sorted(RULES)}")
    predicate = RULES[rule]

    items = [r for r in read_jsonl(pack)]
    records = {r["unit_id"]: r for r in read_jsonl(raw) if r.get("kind") != "header"}
    checks = {r["unit_id"]: r for r in read_jsonl(citecheck)}

    selected: list[dict[str, Any]] = []
    shapes: dict[str, str] = {}
    skipped = {"no_record": 0, "record_error": 0, "check_error": 0, "no_check": 0}
    for item in items:
        uid = item["id"]
        record = records.get(uid)
        check = checks.get(uid)
        if record is None:
            skipped["no_record"] += 1
            continue
        if record.get("error") is not None:
            skipped["record_error"] += 1
            continue
        if check is None:
            skipped["no_check"] += 1
            continue
        if check.get("error") is not None:
            skipped["check_error"] += 1
            continue
        if predicate(item, record, check):
            selected.append(item)
            # Fable MINOR-3. A selected item is NOT automatically "a page-only answer": the rule
            # cuts on `chunk_cites == 0`, and an answer that cited NOTHING satisfies that while
            # `post_checks.page_only_answer` is False on it by construction (it requires a
            # non-empty cited set). The fix cannot act on such an item; kept in the subset (it is
            # still a page-only-eligible offer and it carries the STOP reading when unanswerable),
            # but the shape is recorded so every reading can be split by it. It is written to the
            # SUMMARY, never onto the pack row: `SurgeItem` forbids extra keys, so a column on the
            # row would make the subset unreadable by the driver it exists to feed.
            shapes[uid] = "page_cited" if check.get("cited_ids") else "uncited"

    summary = {
        "rule": rule,
        "pack": str(pack),
        "raw": str(raw),
        "citecheck": str(citecheck),
        "n_pack": len(items),
        "n_selected": len(selected),
        "n_answerable": sum(1 for i in selected if i.get("answerable")),
        "n_unanswerable": sum(1 for i in selected if not i.get("answerable")),
        "skipped": skipped,
        "run1_shape": shapes,
        "n_page_cited": sum(1 for v in shapes.values() if v == "page_cited"),
        "n_uncited": sum(1 for v in shapes.values() if v == "uncited"),
        "unit_ids": [i["id"] for i in selected],
    }
    return selected, summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.subset",
        description="Cut the run-1 items a fix targets, by a named committed rule (no DB, no plane).",
    )
    ap.add_argument("--raw", required=True, type=Path, help="the source run's raw.jsonl")
    ap.add_argument(
        "--citecheck", required=True, type=Path, help="the source run's citecheck.jsonl"
    )
    ap.add_argument("--pack", required=True, type=Path, help="the frozen pack's items.jsonl")
    ap.add_argument("--rule", required=True, choices=sorted(RULES))
    ap.add_argument("--out", required=True, type=Path, help="the subset items.jsonl to write")
    ap.add_argument("--summary", type=Path, default=None, help="subset-summary.json")
    args = ap.parse_args(argv)

    selected, summary = select_subset(
        raw=args.raw, citecheck=args.citecheck, pack=args.pack, rule=args.rule
    )
    write_jsonl(args.out, selected)
    summary_path = args.summary or args.out.with_name("subset-summary.json")
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
