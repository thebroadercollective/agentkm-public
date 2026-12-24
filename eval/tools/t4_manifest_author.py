"""T4 manifest authoring: append the `eval/synthetic-t4/corpus/` rows to the run manifest.

Modelled on `eval/tools/oi190_manifest_author.py`. Reads
`eval/synthetic-t4/generator-manifest.json` (written by
`eval/tools/generate_t4_corpus.py` — the sha/source_type authority for this
bucket), re-hashes every referenced file, validates, and appends one row per NEW
file to ``eval/real/corpus/manifest.json`` ``files[]`` with:

    path            REPO-ROOT-RELATIVE (BINDING delta 10 — `km ingest
                    manifest-check` checks existence AS WRITTEN and is run from
                    the repo root)
    sha256          recomputed from the file on disk, not copied from the sidecar
    source_type     the generator's deliberate choice, rationale in the sidecar
    bucket          "T4"
    stage           "t4-structured"
    worldspec_ref   "eval/synthetic-t4/"
    format, language, provenance

Also updates ``expected_ingested_documents`` (+N) and ``bucket_counts["T4"]``.

Fail-loud, no partial writes: a missing file, a sha that disagrees with the
generator manifest, a sha collision with an existing manifest row, an invalid
``source_type``, or a duplicate inside the batch aborts before any write.
Writes atomically (tmp + rename).

This tool only AUTHORS the change; running it is the orchestrator's act.

Usage::

    python eval/tools/t4_manifest_author.py --dry-run    # from the repo root
    python eval/tools/t4_manifest_author.py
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
GEN_MANIFEST = Path("eval/synthetic-t4/generator-manifest.json")

BUCKET = "T4"
STAGE = "t4-structured"
WORLDSPEC_REF = "eval/synthetic-t4/"
PROVENANCE = "synthetic — eval/tools/generate_t4_corpus.py (E5 T4 build leg, session 59)"


def build_rows(gen_manifest: dict, repo_root: Path) -> tuple[list[dict], list[str]]:
    """`(new rows, errors)`. Never touches disk beyond reading the corpus files."""
    rows: list[dict] = []
    errors: list[str] = []
    seen: set[str] = set()
    for entry in gen_manifest.get("files", []):
        rel = entry["path"]
        path = repo_root / rel
        if not path.is_file():
            errors.append(f"{rel}: file does not exist")
            continue
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        if sha != entry.get("sha256"):
            errors.append(
                f"{rel}: sha on disk {sha[:12]} != generator manifest {str(entry.get('sha256'))[:12]}"
                " — regenerate the corpus before authoring manifest rows"
            )
            continue
        source_type = entry.get("source_type")
        if source_type not in VALID_SOURCE_TYPES:
            errors.append(f"{rel}: invalid source_type {source_type!r}")
            continue
        if sha in seen:
            errors.append(f"{rel}: duplicate bytes within the T4 batch")
            continue
        seen.add(sha)
        rows.append(
            {
                "path": rel,  # repo-root-relative (delta 10)
                "sha256": sha,
                "source_type": source_type,
                "bucket": BUCKET,
                "stage": STAGE,
                "worldspec_ref": WORLDSPEC_REF,
                "provenance": PROVENANCE,
                "format": entry.get("format", ""),
                "language": entry.get("language", ""),
            }
        )
    return rows, errors


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--manifest", type=Path, default=MANIFEST)
    ap.add_argument("--generator-manifest", type=Path, default=GEN_MANIFEST)
    args = ap.parse_args(argv)

    repo_root = Path.cwd()
    if not args.manifest.is_file():
        print(
            f"{args.manifest} not found — run this from the repo root (delta 10)", file=sys.stderr
        )
        return 2
    if not args.generator_manifest.is_file():
        print(
            f"{args.generator_manifest} not found — run generate_t4_corpus.py first",
            file=sys.stderr,
        )
        return 2

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    gen = json.loads(args.generator_manifest.read_text(encoding="utf-8"))
    rows, errors = build_rows(gen, repo_root)

    existing = {f["sha256"] for f in manifest["files"]}
    for row in rows:
        if row["sha256"] in existing:
            errors.append(
                f"{row['path']}: sha {row['sha256'][:12]} already in the manifest "
                "(not a new document)"
            )
    if not rows:
        errors.append("no T4 rows to append — the generator manifest lists no files")

    if errors:
        print("ABORT — no manifest write:", file=sys.stderr)
        for err in errors:
            print(f"  {err}", file=sys.stderr)
        return 1

    types: dict[str, int] = {}
    langs: dict[str, int] = {}
    for row in rows:
        types[row["source_type"]] = types.get(row["source_type"], 0) + 1
        langs[row["language"]] = langs.get(row["language"], 0) + 1
    print(f"new manifest rows: {len(rows)}")
    print(f"by source_type: {types}")
    print(f"by language: {langs}")

    if args.dry_run:
        print("dry-run: manifest untouched")
        return 0

    manifest["files"].extend(rows)
    manifest["expected_ingested_documents"] += len(rows)
    manifest.setdefault("bucket_counts", {})[BUCKET] = len(rows)
    tmp = args.manifest.with_suffix(".json.tmp")
    # indent=1 / ensure_ascii=False / trailing newline: byte-matches the existing
    # serialization, so the diff is append-only (the OI-190 recipe).
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.rename(args.manifest)
    print(f"manifest written: {len(manifest['files'])} total rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
