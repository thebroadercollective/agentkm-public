#!/usr/bin/env python3
"""OI-435 — the v2 OCR-silver scoring ENTRY POINT (`ocr-silver-canon-v2`).

The pinned scorer ``eval/tools/ocr_silver_score.py`` (PREREG-oi11, tag
``oi11-pin-bakeoff``) is reused BY IMPORT and left byte-identical; the only thing this
module changes is the canonicalisation, through
:func:`ocr_silver_canon_v2.canonicaliser_override`. Read
``eval/tools/ocr_silver_canon_v2.py``'s docstring for the closed mapping and why each
excluded character is excluded.

**Report-only until a pre-registration names it.** PREREG-oi11's readings are NOT re-scored
by this file; it exists for the NEXT pre-registration, which must name this entry point and
pin ``ocr_silver_canon_v2.rule_sha256()`` (see
``eval/packs/ocr-bakeoff/SCORER-v2-NOTE.md``).

Every record carries ``canon_rule_id``, ``canon_rule_sha256`` and ``canon_v2_bullet_markers``
(the marker count removed from each side) on top of the pinned scorer's keys, so a reader can
never mistake a v2 number for a v1 one.

⚠ **Serial use only.** The override is a process-global rebind of the pinned module's
``canonical_text``: scoped and exception-safe, not thread-safe. A threaded harness must not
interleave v1 and v2 scoring.

No DB, no endpoints, no network.

CLI (the pinned scorer's, with the v2 canonicaliser)::

    ocr_silver_score_v2.py score --page-id <id> --silver silver.txt [--mask mask.json] \\
        --ocr-json <pagetext>.json --out-jsonl records.jsonl
    ocr_silver_score_v2.py rule        # the rule id, its content sha and the mapping
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import ocr_silver_canon_v2 as canon_v2
import ocr_silver_score as score_v1

__all__ = ["main", "score_page_v2"]


def score_page_v2(
    page_id: str,
    silver: str,
    uncertain_spans: Any,
    ocr_markdown: str,
    *,
    ocr_conf: float | None = None,
    stratum: Mapping[str, Any] | None = None,
    language: str | None = None,
) -> dict[str, Any]:
    """:func:`ocr_silver_score.score_page`, scored under ``ocr-silver-canon-v2``.

    Both sides go through the SAME equivalence (round-1 MAJOR F1): the OCR markdown through
    :func:`ocr_silver_canon_v2.canonical_text_v2` (the override), the silver through
    :func:`ocr_silver_canon_v2.prepare_silver`, which strips its bullet markers too and
    REMAPS ``uncertain_spans`` through that deletion — so the mask still covers exactly the
    characters it was written for.
    """
    folded_silver, spans, silver_markers = canon_v2.prepare_silver(silver, uncertain_spans)
    with canon_v2.canonicaliser_override():
        record = score_v1.score_page(
            page_id,
            folded_silver,
            spans,
            ocr_markdown,
            ocr_conf=ocr_conf,
            stratum=stratum,
            language=language,
        )
    record["canon_rule_id"] = canon_v2.RULE_ID
    record["canon_rule_sha256"] = canon_v2.rule_sha256()
    record["canon_v2_bullet_markers"] = {
        "silver": silver_markers,
        "ocr": canon_v2.bullet_marker_count(ocr_markdown),
    }
    return record


def _cmd_score(args: argparse.Namespace) -> int:
    record = score_page_v2(
        args.page_id,
        Path(args.silver).read_text(encoding="utf-8"),
        score_v1.load_uncertain_spans(args.mask),
        score_v1.load_ocr_markdown(args.ocr_json),
        ocr_conf=score_v1.load_ocr_conf(args.ocr_json),
        language=args.language,
    )
    out = Path(args.out_jsonl)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a" if args.append else "w", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    cer = record["cer"]
    print(
        f"{args.page_id}: verdict={record['verdict']} "
        f"cer={'n/a' if cer is None else f'{cer:.4f}'} "
        f"rule={record['canon_rule_id']} sha={record['canon_rule_sha256'][:12]} "
        f"[{score_v1.TRUST_LABEL}; report-only until a PREREG names this entry point]"
    )
    return 0


def _cmd_rule(_args: argparse.Namespace) -> int:
    print(
        json.dumps(
            {"rule_sha256": canon_v2.rule_sha256(), **canon_v2.rule_spec()},
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_score = subparsers.add_parser("score", help="score one page under canon v2")
    p_score.add_argument("--page-id", required=True)
    p_score.add_argument("--silver", required=True)
    p_score.add_argument("--mask", default=None)
    p_score.add_argument("--ocr-json", required=True)
    p_score.add_argument("--language", default=None)
    p_score.add_argument("--out-jsonl", required=True)
    p_score.add_argument("--append", action="store_true")
    p_score.set_defaults(func=_cmd_score)

    p_rule = subparsers.add_parser("rule", help="print the rule id, its content sha and mapping")
    p_rule.set_defaults(func=_cmd_rule)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
