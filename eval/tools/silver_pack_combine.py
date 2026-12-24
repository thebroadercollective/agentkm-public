#!/usr/bin/env python
"""Combine two or more Fable-silver strata packs into ONE pack that `silver_strata_score` can read.

Why (tranche 2, session 81 — `eval/silver/strata-tranche2/README.md` §4/§4a). The either-branch
retire rule reads a cell's CONTROL POOL. Scored alone, tranche 2's two RU cells are each other's
only candidate — matched pool 0, median pool 1 — so nothing can supersede. Scored inside the
COMBINED tranche-1 + tranche-2 pack they get a matched sibling (`techdoc/en`, `textbook/en`) and a
median pool of 7. The pack therefore has to be **scored wide**; the write stays **narrow**
(`write-gates --cells techdoc/ru textbook/ru`), so none of the 12 tranche-1 rows (6 cells — `paper/ru`
and `standard/en` were dropped `fail-report-only`; `session-78/e-final/g6/write-gates.log`) is
re-derived under a new pack sha or a changed control population.

**A combine is a UNION, never a transform.** Every record crosses BYTE-VERBATIM — the source files
are concatenated as bytes, never re-serialised — so:

* combining a pack with an EMPTY pack reproduces that pack's scores exactly, `pack_sha256`
  included (pinned by `tests/unit/eval_tools/test_silver_pack_combine.py`), and
* a combined cell's reading is identical to the reading it had in its own tranche. A combine adds
  cells; it never re-measures one. Only the CONTROL a cell resolves to can move, which is precisely
  what `--cells` exists to keep out of the gate table.

It REFUSES (writing nothing) on any `chunk_id`, `claim_id` or silver-`id` collision, on a record
missing its id key, on a `(source_type, language)` cell drawn by two sources — read from the CHUNK
ROWS as well as the manifest, since the chunk rows are what `resolve_controls` stratifies off — and
on fewer than two sources. A collision would make a record's tranche unnameable, and provenance is
the one thing a combined instrument cannot afford to lose.

Usage::

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/silver_pack_combine.py \\
        --packs eval/silver/strata-efinal eval/silver/strata-tranche2 \\
        --out eval/silver/strata-combined-t1t2
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

#: The chunk rows — named, because the cell-collision guard reads them as well as the manifest.
CHUNKS = "sample-chunks.jsonl"

#: The record files a pack carries, and the id each one is keyed on. `excluded-disputed.jsonl` is
#: keyed too: it is the audit trail of what pass 2 threw out, and a duplicate id there points at the
#: same ambiguity as a duplicate silver id. CHUNKS is FIRST: the loop below fills `chunk_cells`
#: from it before the cell guard runs.
RECORD_FILES: dict[str, str] = {
    CHUNKS: "chunk_id",
    "pipeline-claims.jsonl": "claim_id",
    "silver-final.jsonl": "id",
    "excluded-disputed.jsonl": "id",
}

MANIFEST = "sample-manifest.json"
SILVER = "silver-final.jsonl"
SILVER_SHA = "silver-final.sha256"


class CombineRefusal(RuntimeError):
    """A combine that cannot preserve provenance. Nothing is written."""


def _read_records(path: Path) -> tuple[bytes, list[dict[str, Any]]]:
    """The file's bytes AND its parsed records — the bytes are what gets written."""
    raw = path.read_bytes() if path.exists() else b""
    if raw and not raw.endswith(b"\n"):
        raise CombineRefusal(
            f"{path} does not end in a newline: concatenating it would fuse two records into one"
        )
    records = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    return raw, records


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def combine_packs(sources: Sequence[Path], out: Path) -> Path:
    """Build the combined pack at ``out`` from ``sources`` (in order). Returns ``out``.

    Order is load-bearing only for readability — it is the order records appear in and the order
    `sources` is recorded in. Every reading `silver_strata_score` computes is order-independent.
    """
    sources = [Path(s) for s in sources]
    if len(sources) < 2:
        raise CombineRefusal(
            f"a combine needs at least two source packs, got {len(sources)}; combining one pack "
            "with nothing is a copy, and a copy under a new path is a second pack identity for "
            "the same labels"
        )

    payload: dict[str, list[bytes]] = {name: [] for name in RECORD_FILES}
    seen: dict[str, dict[str, str]] = {name: {} for name in RECORD_FILES}
    cells: list[dict[str, Any]] = []
    cell_owner: dict[tuple[str, str], str] = {}
    source_records: list[dict[str, Any]] = []

    for index, src in enumerate(sources, start=1):
        if not (src / MANIFEST).is_file():
            raise CombineRefusal(f"{src} has no {MANIFEST}: not a silver pack")
        manifest = json.loads((src / MANIFEST).read_text(encoding="utf-8"))
        manifest_cells: list[dict[str, Any]] = manifest.get("cells", [])
        chunk_cells: set[tuple[str, str]] = set()
        files: dict[str, str] = {}

        for name, id_key in RECORD_FILES.items():
            raw, records = _read_records(src / name)
            for position, rec in enumerate(records, start=1):
                if id_key not in rec:
                    # A CombineRefusal, never a bare KeyError: the CLI must exit 2 with a readable
                    # message on a malformed pack, not a traceback (review round 1, F6a).
                    raise CombineRefusal(
                        f"{src / name} line {position} has no {id_key!r}: a record with no id "
                        "cannot be checked for collisions, so its tranche is unnameable"
                    )
                key = str(rec[id_key])
                prior = seen[name].get(key)
                if prior is not None:
                    raise CombineRefusal(
                        f"{name}: {id_key} {key!r} appears in both {prior} and {src}. A combined "
                        "pack must keep every record's tranche nameable; a shared id means one "
                        "record would silently stand for two draws"
                    )
                seen[name][key] = str(src)
            payload[name].append(raw)
            files[name] = _sha256_bytes(raw)
            if name == CHUNKS:
                chunk_cells = {(r["source_type"], r["language"]) for r in records}

        # The cell-collision guard reads the CHUNK ROWS as well as the manifest (review round 1,
        # F6b): a pack whose `sample-chunks.jsonl` carries a cell its manifest omits would
        # otherwise slip through and land in the combined pack with no draw provenance at all.
        # `resolve_controls` stratifies off the chunk rows, so those are the cells that get READ.
        for key in sorted(
            chunk_cells | {(c["source_type"], c["language"]) for c in manifest_cells}
        ):
            if key in cell_owner:
                raise CombineRefusal(
                    f"cell {key[0]}/{key[1]} is drawn by both {cell_owner[key]} and {src}: a "
                    "combined cell would carry two draws and one reading, and no reader could "
                    "name the instrument behind it"
                )
            cell_owner[key] = str(src)
        for cell in manifest_cells:
            cells.append({**cell, "tranche": str(src), "tranche_index": index})

        source_records.append(
            {
                "pack": str(src),
                "tranche_index": index,
                "files": files,
                "manifest": manifest,
            }
        )

    combined = {name: b"".join(parts) for name, parts in payload.items()}
    silver_sha = _sha256_bytes(combined[SILVER])

    manifest_out: dict[str, Any] = {
        "tool": "eval/tools/silver_pack_combine.py",
        "combined": True,
        "trust_label": "Fable-silver (machine, real-corpus, cell-stratified) — COMBINED pack",
        "note": (
            "A UNION of the source packs, byte-verbatim. No reading is re-measured; only the "
            "CONTROL a cell resolves to can differ from its own tranche's, which is why a write "
            "off this pack is --cells-scoped (strata-tranche2/README.md §4a)."
        ),
        "sources": source_records,
        "pack_sha256": silver_sha,
        "cells": cells,
        "total_chunks": len(seen["sample-chunks.jsonl"]),
        "total_claim_rows": len(seen["pipeline-claims.jsonl"]),
        "total_silver_labels": len(seen[SILVER]),
    }

    out = Path(out)
    tmp = out.parent / f".{out.name}.partial"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    for name, data in combined.items():
        (tmp / name).write_bytes(data)
    (tmp / MANIFEST).write_text(
        json.dumps(manifest_out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (tmp / SILVER_SHA).write_text(f"{silver_sha}  {out / SILVER}\n", encoding="utf-8")
    if out.exists():
        shutil.rmtree(out)
    tmp.rename(out)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--packs", nargs="+", required=True, help="source pack directories, in order")
    ap.add_argument("--out", required=True, help="the combined pack directory to create")
    args = ap.parse_args(argv)

    try:
        out = combine_packs([Path(p) for p in args.packs], Path(args.out))
    except CombineRefusal as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2

    manifest = json.loads((out / MANIFEST).read_text(encoding="utf-8"))
    print(f"combined {len(manifest['sources'])} packs -> {out}")
    for src in manifest["sources"]:
        print(f"  {src['pack']:40s} silver sha {src['files'][SILVER][:16]}…")
    print(
        f"  {len(manifest['cells'])} cells, {manifest['total_chunks']} chunks, "
        f"{manifest['total_claim_rows']} claim rows, "
        f"{manifest['total_silver_labels']} silver labels"
    )
    print(f"  combined pack sha256 {manifest['pack_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
