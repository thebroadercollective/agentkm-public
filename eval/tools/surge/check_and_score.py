"""Run the deterministic citation check and the committed scorer over a FROZEN surge log.

The E6 tier-2 wrapper (``model_validator.surge_leg._check_and_score``) does exactly this after its
in-process leg, but a run produced by the ``surge.driver grade`` CLI has no wrapper to do it — the
CLI writes ``raw.jsonl`` + ``leg-summary.json`` and stops (``driver.main``). Session 90's composer
pass drives every variant through that CLI under ``KM_TOML=<variant>/km.toml``, so the four
artefacts the readers want — ``citecheck.jsonl``, ``citecheck-summary.json``, ``report.json``,
``report.md`` — need a producer of their own.

**A copy, deliberately.** The fifteen-line body is duplicated from ``surge_leg._check_and_score``
rather than imported: ``surge_leg`` imports ``surge``, so a ``surge`` module importing
``model_validator`` would close a cycle, and ``eval/tools/surge`` is the package that must stay
importable with nothing but ``km`` beside it. The two copies call the SAME committed functions
(``citecheck.check_run``, ``score.build_report``, ``score.render_markdown``), so they cannot drift
in what they compute — only in what they wrap around it, and this one wraps a CLI.

Report-only: nothing here compares a number to a bar (D-IMPL-278 decision 1). The word
``PASS``/``FAIL`` appears in no output.

Usage::

    python -m surge.check_and_score \\
        --pack eval/real/gold/surge \\
        --run-root eval/reports/session-90/composer-pass/<variant>/surge \\
        --derived-root /srv/km/derived
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from surge.citecheck import read_jsonl
from surge.models import SurgeItem


def load_items(pack: Path) -> dict[str, SurgeItem]:
    """``{id: SurgeItem}`` from a pack DIRECTORY or from an ``items.jsonl`` directly.

    Deliberately NOT ``loader.load_surge_pack``: that verifies the manifest's ``content_hash``,
    ``item_count`` and ``cells`` against the frozen 992-item pack and re-reads every authored quote
    out of the canon root. A session-90 PILOT pack is a legitimate SUBSET of that pack (its rows
    copied byte-for-byte), so it has a different content hash and a different cell census by
    construction — verifying it against the full pack's manifest would refuse the very file it was
    built to be. Row validation (``SurgeItem``) is unchanged; the quotes were verified when the
    frozen pack was built and the pilot copies its bytes.
    """
    items_path = pack / "items.jsonl" if pack.is_dir() else pack
    items: dict[str, SurgeItem] = {}
    for row in read_jsonl(items_path):
        item = SurgeItem.model_validate(row)
        if item.id in items:
            raise SystemExit(f"REFUSE: duplicate item id {item.id!r} in {items_path}")
        items[item.id] = item
    if not items:
        raise SystemExit(f"REFUSE: {items_path} carries no items")
    return items


def check_and_score(
    items: dict[str, SurgeItem], run_root: Path, *, derived_root: Path | str
) -> dict[str, Any]:
    """The copied body. Writes the four artefacts beside the log and returns the report."""
    from surge.citecheck import check_run, load_records, write_jsonl
    from surge.score import Run, build_report, render_markdown

    records = load_records(run_root / "raw.jsonl")
    checks, cite_summary = check_run(records, items, derived_root=derived_root)
    write_jsonl(run_root / "citecheck.jsonl", [c.model_dump() for c in checks])
    (run_root / "citecheck-summary.json").write_text(
        json.dumps(cite_summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    # `Run` re-reads the artefacts from disk on purpose (the wrapper's own comment): the report is
    # then the report of the FROZEN files a later paired scoring will read, not of an in-memory
    # state nothing else can see.
    report = build_report(items, Run(run_root, label=run_root.name))
    (run_root / "report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (run_root / "report.md").write_text(render_markdown(report), encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.check_and_score",
        description="citecheck + score over a frozen surge run root (report-only)",
    )
    ap.add_argument(
        "--pack",
        required=True,
        type=Path,
        help="the pack DIRECTORY (its items.jsonl is read) or an items.jsonl path",
    )
    ap.add_argument("--run-root", required=True, type=Path)
    ap.add_argument("--derived-root", default="/srv/km/derived")
    args = ap.parse_args(argv)

    raw = args.run_root / "raw.jsonl"
    if not raw.exists():
        print(f"REFUSE: {raw} does not exist — the leg has not run", file=sys.stderr)
        return 2
    items = load_items(args.pack)
    report = check_and_score(items, args.run_root, derived_root=args.derived_root)
    census = report["run_a"]
    print(
        json.dumps(
            {
                "run_root": str(args.run_root),
                "pack": str(args.pack),
                "n_items_recorded": census["n_items_recorded"],
                "n_items_graded": census["n_items_graded"],
                "items_clean": census["items_clean"],
                "items_with_any_class": census["items_with_any_class"],
                "class_multiset": census["class_multiset"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
