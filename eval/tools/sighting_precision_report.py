"""REPORT-ONLY rows beside a sighting_precision reading (session 109, lane T0 row 3; PREREG-r108-21 section 2).

The pinned tool (eval/tools/sighting_precision.py, [pins].tool_sha256 of eval/packs/sighting-precision/PREREG-r108-21.txt)
must stay byte-identical until the reading of record, so the extra report rows the PREREG names live HERE, importing the
tool and reusing its estimator:
  reach        share of each group whose claim span overlaps ANY silver quote of its chunk (the silver-completeness
               bound of PREREG 7 (b)): a claim no silver fact even touches cannot be matched by a span-bound matcher;
  typed_only   the stratified gap over value_type in {quantity, date} (values compared through the deterministic
               recompute on both the key and the interim matcher — the wording-artefact discriminator);
  per_value_type  the stratified gap within each value_type (all languages; strata = language inside the type).
Nothing here enters the rule; the output is stamped REPORT-ONLY and carries no verdict word (D-IMPL-278 decision 1).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import sighting_precision as sp

STATUS = "REPORT-ONLY - interim; not the R-108-8 reading (R-c is the reading of record)"
TYPED = ("quantity", "date")


def reach(
    rows: Sequence[Mapping[str, Any]],
    single: Mapping[str, bool],
    silver_by_chunk: Mapping[str, list[Mapping[str, Any]]],
    chunk_text: Mapping[str, str],
) -> dict[str, dict[str, float | int]]:
    """Per group (and per language x group): the share of claims whose span overlaps any silver quote occurrence."""
    hits: dict[tuple[str, str], list[bool]] = defaultdict(list)
    for r in rows:
        span = r["span"]
        text = chunk_text[r["chunk_id"]]
        hit = any(
            min(span[1], e) - max(span[0], b) > 0
            for s in silver_by_chunk.get(r["chunk_id"], [])
            for b, e in sp._quote_spans(s.get("quote") or "", text)
        )
        g = "single" if single[r["claim_id"]] else "corr"
        hits[("all", g)].append(hit)
        hits[(r["language"], g)].append(hit)
    return {
        f"{lang}:{g}": {"n": len(v), "reach": sum(v) / len(v) if v else float("nan")}
        for (lang, g), v in sorted(hits.items())
    }


def typed_only(
    rows: Sequence[Mapping[str, Any]], single: Mapping[str, bool], matched: Mapping[str, bool]
) -> dict[str, Any]:
    typed = [r for r in rows if r["value_type"] in TYPED]
    return {
        "n": len(typed),
        "delta_stratified": sp.stratified_delta(typed, single, matched),
        "per_language": sp.per_language(typed, single, matched),
    }


def per_value_type(
    rows: Sequence[Mapping[str, Any]], single: Mapping[str, bool], matched: Mapping[str, bool]
) -> dict[str, Any]:
    by: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for r in rows:
        by[r["value_type"]].append(r)
    return {
        vt: {
            "n_single": sum(1 for r in rs if single[r["claim_id"]]),
            "n_corr": sum(1 for r in rs if not single[r["claim_id"]]),
            "delta_stratified": sp.stratified_delta(rs, single, matched),
        }
        for vt, rs in sorted(by.items())
    }


def report_rows(pack: Path, frame_dir: Path, key_spec: str, silver_mode: str) -> dict[str, Any]:
    """The three rows for one (key, silver) through the interim matcher, on exactly the tool's own population."""
    frame, _, sha = sp.read_frame(frame_dir)
    records = sp.join_pack(frame, pack)
    by_chunk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_chunk[r["chunk_id"]].append(r)
    groups, excluded = sp.assign_groups(
        records, sp.votes_for(records, by_chunk, sp.resolve_key(key_spec))
    )
    silver_by_chunk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in sp.load_silver(pack, silver_mode):
        silver_by_chunk[s["chunk_id"]].append(s)
    chunk_text = {c["chunk_id"]: c["text"] for c in sp._read_jsonl(pack / "sample-chunks.jsonl")}
    elig = [r for r in records if r["claim_id"] in groups]
    matched = sp.match_claims(elig, silver_by_chunk, chunk_text, sp.interim_t1_matcher).results
    return {
        "status": STATUS,
        "frame_sha256": sha,
        "key": key_spec,
        "matcher": "interim_t1",
        "silver_mode": silver_mode,
        "excluded": excluded,
        "reach": reach(elig, groups, silver_by_chunk, chunk_text),
        "typed_only": typed_only(elig, groups, matched),
        "per_value_type": per_value_type(elig, groups, matched),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--pack", required=True)
    ap.add_argument("--frame", required=True)
    ap.add_argument("--key", default="interim_t1")
    ap.add_argument(
        "--silver", default="prefinal", choices=["final", "prefinal", "prefinal+additions"]
    )
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    body = report_rows(Path(a.pack), Path(a.frame), a.key, a.silver)
    Path(a.out).write_text(json.dumps(body, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"status": body["status"], "out": a.out}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
