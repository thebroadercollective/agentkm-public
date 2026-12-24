"""OI-190 manifest authoring (addendum §1): append batch rows to the corpus manifest.

Reads the per-topic acquisition sidecars (``*_meta.json``) in the batch
directory, sha256-hashes every referenced file, validates, and appends one row
per NEW file to ``eval/real/corpus/manifest.json`` ``files[]`` with:
``path`` (absolute), ``sha256``, ``source_type`` (from the sidecar's
``proposed_source_type``), ``format``, ``language``, ``bucket: "F"``,
``stage: "oi190-incremental"``, ``provenance`` (source URL).

Also updates ``expected_ingested_documents`` (+N new rows) and
``bucket_counts["F"]`` (advisory 4). Duplicate-resubmission files (suffix
``__dup-oi190``) are SKIPPED — their sha rows already exist (F7).

Fail-loud: a sidecar filename with no file, a sha collision with an existing
manifest row (would mean the "new" doc is already in the corpus), or an invalid
source_type aborts with no write. Writes atomically (tmp + rename).

Usage: python eval/tools/oi190_manifest_author.py <batch-dir> [--dry-run]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

VALID_SOURCE_TYPES = {
    "contract",
    "standard",
    "techdoc",
    "textbook",
    "paper",
    "email",
    "chat",
    "code",
    "spreadsheet",
    "html",
    "other",
}

MANIFEST = Path("eval/real/corpus/manifest.json")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("batch_dir", type=Path)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    existing_shas = {f["sha256"] for f in manifest["files"]}

    sidecars = sorted(args.batch_dir.glob("*_meta.json"))
    if not sidecars:
        print("no *_meta.json sidecars found", file=sys.stderr)
        return 2

    new_rows: list[dict] = []
    errors: list[str] = []
    seen_files: set[str] = set()
    for sc in sidecars:
        entries = json.loads(sc.read_text(encoding="utf-8"))
        for e in entries:
            fname = e["filename"]
            if "__dup-oi190" in fname:
                continue
            path = args.batch_dir / fname
            if not path.is_file():
                errors.append(f"{sc.name}: {fname} does not exist")
                continue
            st = e.get("proposed_source_type")
            if st not in VALID_SOURCE_TYPES:
                errors.append(f"{sc.name}: {fname} invalid source_type {st!r}")
                continue
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            if sha in existing_shas:
                errors.append(
                    f"{sc.name}: {fname} sha {sha[:12]} already in manifest (not a new document)"
                )
                continue
            if sha in {r["sha256"] for r in new_rows}:
                errors.append(f"{sc.name}: {fname} duplicate bytes within batch")
                continue
            seen_files.add(fname)
            new_rows.append(
                {
                    "path": str(path.resolve()),
                    "sha256": sha,
                    "source_type": st,
                    "bucket": "F",
                    "stage": "oi190-incremental",
                    "provenance": e.get("url", ""),
                    "format": e.get("format", ""),
                    "language": e.get("language", ""),
                }
            )

    # Files on disk with no sidecar row (excluding dups + sidecars themselves)
    on_disk = {
        p.name
        for p in args.batch_dir.iterdir()
        if p.is_file() and "__dup-oi190" not in p.name and not p.name.endswith("_meta.json")
    }
    orphans = on_disk - seen_files
    for o in sorted(orphans):
        errors.append(f"file on disk with NO sidecar row (would glob-fallback!): {o}")

    if errors:
        print("ABORT — no manifest write:", file=sys.stderr)
        for err in errors:
            print(f"  {err}", file=sys.stderr)
        return 1

    print(f"new manifest rows: {len(new_rows)}")
    langs: dict[str, int] = {}
    types: dict[str, int] = {}
    for r in new_rows:
        langs[r["language"]] = langs.get(r["language"], 0) + 1
        types[r["source_type"]] = types.get(r["source_type"], 0) + 1
    print(f"by language: {langs}")
    print(f"by source_type: {types}")

    if args.dry_run:
        print("dry-run: manifest untouched")
        return 0

    manifest["files"].extend(new_rows)
    manifest["expected_ingested_documents"] += len(new_rows)
    manifest.setdefault("bucket_counts", {})["F"] = len(new_rows)
    tmp = MANIFEST.with_suffix(".json.tmp")
    # indent=1 / ensure_ascii=False / trailing newline: byte-matches the existing
    # serialization (verified round-trip), so the diff is append-only.
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.rename(MANIFEST)
    print(f"manifest written: {len(manifest['files'])} total rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
