"""Lane A3 demonstration subset builder (W8-2 step 4, D-IMPL-191).

Lane A1 owns ``surge/subset.py``; this module is the A3 twin, separate ONLY to avoid a
file collision between two concurrent lanes. It writes a SUBSET of the frozen pack
(`eval/real/gold/surge/items.jsonl`, pack sha unchanged per item) selected on run 1's
recorded outcome, so the demonstration can be read against the run-1 grades for the same
items — and, because selecting on an outcome invites regression to the mean (Fable
MAJOR-3), against `run1/grade-repeat` as the NO-FIX control.

Three rules, unioned and deduped (plan §2 lane A3):

* ``h1_page_only``  — run-1 ``citecheck.chunk_cites == 0`` AND the record was offered at
  least one ``kind == "chunk"`` block (``raw.citations``). The H1/H2 target.
* ``h3_multi_doc``  — pack ``multi_doc`` items classed ``incomplete`` in
  ``run1/score/report.json``'s ``per_item_classes`` AND ``evidence_hits < evidence_total``
  in citecheck. The H3 target.
* ``h5_unanswerable`` — EVERY item with ``unanswerable_kind`` in {topic_adjacent, off_topic}
  (120 + 30). Both halves are mandatory: the risk direction of the H5 clause is
  OVER-abstention, so the correct-abstention control half must be in the subset.

Report-only (D-IMPL-278 decision 1): no bar, no verdict, no gate row.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from km.retrieval.post_checks import EVIDENCE_KINDS

__all__ = ["RULES", "select_units", "main"]

RULES = ("h1_page_only", "h3_multi_doc", "h5_unanswerable")

_UNANSWERABLE_KINDS = frozenset({"topic_adjacent", "off_topic"})


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def _chunk_blocks_offered(record: dict[str, Any]) -> bool:
    # OI-509 residual (session 114 lane L-FIX): a claim-table ROW block is evidence offered too
    # (km.retrieval.post_checks.EVIDENCE_KINDS); with no row block this is the pre-lane chunk test.
    return any(c.get("kind") in EVIDENCE_KINDS for c in record.get("citations") or ())


def select_units(
    *,
    pack: Iterable[dict[str, Any]],
    raw: Iterable[dict[str, Any]],
    citecheck: Iterable[dict[str, Any]],
    per_item_classes: dict[str, list[str]],
) -> dict[str, list[str]]:
    """Return ``{rule: [unit_id, …]}`` — each list sorted, ids unique within a rule.

    Header records in ``raw.jsonl`` (no ``unit_id``) are ignored; an item present in the
    pack but absent from run 1 simply cannot satisfy the two outcome-selected rules.
    """
    pack_by_id = {i["id"]: i for i in pack}
    raw_by_id = {r["unit_id"]: r for r in raw if r.get("unit_id")}
    cc_by_id = {c["unit_id"]: c for c in citecheck if c.get("unit_id")}

    h1: list[str] = []
    h3: list[str] = []
    h5: list[str] = []
    for uid, item in pack_by_id.items():
        cc = cc_by_id.get(uid)
        rec = raw_by_id.get(uid)
        if cc is not None and rec is not None:
            # OI-509 residual: zero EVIDENCE-bearing cites (chunk + claim row; claim_row_cites is ABSENT at 0).
            evidence_cites = (cc.get("chunk_cites") or 0) + (cc.get("claim_row_cites") or 0)
            if evidence_cites == 0 and _chunk_blocks_offered(rec):
                h1.append(uid)
            if (
                item.get("multi_doc")
                and "incomplete" in (per_item_classes.get(uid) or [])
                and (cc.get("evidence_hits") or 0) < (cc.get("evidence_total") or 0)
            ):
                h3.append(uid)
        if item.get("unanswerable_kind") in _UNANSWERABLE_KINDS:
            h5.append(uid)
    return {"h1_page_only": sorted(h1), "h3_multi_doc": sorted(h3), "h5_unanswerable": sorted(h5)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.subset_a3",
        description="Build the lane-A3 demonstration subset (H1 ∪ H3 ∪ H5) from run 1.",
    )
    ap.add_argument("--pack", required=True, type=Path, help="the frozen pack items.jsonl")
    ap.add_argument("--raw", required=True, type=Path, help="run1/grade/raw.jsonl")
    ap.add_argument("--citecheck", required=True, type=Path, help="run1/grade/citecheck.jsonl")
    ap.add_argument("--score", required=True, type=Path, help="run1/score/report.json")
    ap.add_argument("--out", required=True, type=Path, help="the subset items.jsonl to write")
    ap.add_argument(
        "--selection",
        type=Path,
        default=None,
        help="sidecar JSON recording per-rule membership (default: <out>.selection.json)",
    )
    args = ap.parse_args(argv)

    pack = read_jsonl(args.pack)
    raw = read_jsonl(args.raw)
    citecheck = read_jsonl(args.citecheck)
    score = json.loads(args.score.read_text(encoding="utf-8"))
    per_item = score["run_a"]["per_item_classes"]

    by_rule = select_units(pack=pack, raw=raw, citecheck=citecheck, per_item_classes=per_item)
    union = sorted({u for ids in by_rule.values() for u in ids})

    pack_by_id = {i["id"]: i for i in pack}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as fh:
        for uid in union:
            fh.write(json.dumps(pack_by_id[uid], ensure_ascii=False, sort_keys=True) + "\n")

    selection = args.selection or args.out.with_suffix(".selection.json")
    selection.write_text(
        json.dumps(
            {
                "rules": {r: by_rule[r] for r in RULES},
                "counts": {r: len(by_rule[r]) for r in RULES},
                "union_n": len(union),
                "union": union,
                "pack_path": str(args.pack),
                "pack_sha256": hashlib.sha256(args.pack.read_bytes()).hexdigest(),
                "subset_sha256": hashlib.sha256(args.out.read_bytes()).hexdigest(),
                "source_run": str(args.raw.parent),
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    print(json.dumps({r: len(by_rule[r]) for r in RULES} | {"union": len(union)}, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    raise SystemExit(main())
