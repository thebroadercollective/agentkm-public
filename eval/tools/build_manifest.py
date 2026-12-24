#!/usr/bin/env python3
"""Assemble ``eval/corpus/manifest.json`` from generator + bundle fragments (Task 13).

Ownership protocol (wave plan, "Corpus layout + worldspec" — no shared-file
races): the corpus generator writes ONLY ``manifest-generated.json``; each
authored bundle writes ONLY its own ``docs/<source_type>/manifest-fragment.json``;
this tool deterministically merges them (sorted by path, duplicate path ->
error) into ``manifest.json`` — which is therefore never hand-edited.

Entry shape (normative): ``{path, sha256, source_type, language, format:
"text"|"binary", provenance: "synthetic"}``. Inputs may be a bare JSON array of
entries or an object holding them under ``"documents"`` (or ``"entries"``).

No network access (NFR-1); pure file I/O.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REQUIRED_KEYS = ("path", "sha256", "source_type", "language", "format", "provenance")


class ManifestCollisionError(ValueError):
    """Two manifest inputs claim the same document path."""


def _read_entries(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        entries = data
    elif isinstance(data, dict):
        entries = data.get("documents", data.get("entries"))
        if entries is None:
            raise ValueError(f"{path}: expected a list or a 'documents'/'entries' key")
    else:
        raise ValueError(f"{path}: expected a JSON array or object, got {type(data).__name__}")
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(f"{path}: manifest entry is not an object: {entry!r}")
        missing = [k for k in REQUIRED_KEYS if k not in entry]
        if missing:
            raise ValueError(f"{path}: entry {entry.get('path', '<no path>')!r} missing {missing}")
    return entries


def _input_files(corpus_root: Path) -> list[Path]:
    """The generated manifest plus every bundle fragment, in deterministic order."""
    files: list[Path] = []
    generated = corpus_root / "manifest-generated.json"
    if generated.is_file():
        files.append(generated)
    files.extend(sorted((corpus_root / "docs").glob("*/manifest-fragment.json")))
    return files


def _refuse_a_drop(out_path: Path, merged_paths: set[str]) -> None:
    """OI-997 (D-153 MINOR-1): a rebuild never drops a row the existing ``manifest.json`` holds.

    Rows can reach the manifest by other tools than this merge (the zh and fa rows of ``eval/corpus`` are in no
    generator or fragment file), so a plain re-run would shrink it. Refuse instead, writing nothing; an unreadable
    existing manifest is refused too, never overwritten. To remove a row on purpose, take it out of the existing
    manifest by its own act first."""
    if not out_path.exists():
        return
    try:
        existing = _read_entries(out_path)
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"cannot read the existing {out_path} ({exc}); refusing to overwrite it"
        ) from exc
    dropped = sorted({str(e["path"]) for e in existing} - merged_paths)
    if dropped:
        raise ValueError(
            f"refusing to write {out_path}: the rebuild would drop {len(dropped)} row(s) it already holds "
            f"(first: {dropped[:3]}); add their manifest inputs, or remove them from the manifest by their own act"
        )


def build_manifest(corpus_root: Path) -> Path:
    """Merge manifest inputs under ``corpus_root`` into ``manifest.json``; return its path."""
    corpus_root = Path(corpus_root)
    inputs = _input_files(corpus_root)
    if not inputs:
        raise FileNotFoundError(f"no manifest-generated.json or fragments under {corpus_root}")

    merged: dict[str, dict[str, Any]] = {}
    origin: dict[str, Path] = {}
    for source in inputs:
        for entry in _read_entries(source):
            path = entry["path"]
            if path in merged:
                raise ManifestCollisionError(
                    f"duplicate corpus path {path!r}: declared by both "
                    f"{origin[path].name} and {source.name}"
                )
            merged[path] = {key: entry[key] for key in REQUIRED_KEYS}
            origin[path] = source

    entries = [merged[path] for path in sorted(merged)]
    out_path = corpus_root / "manifest.json"
    _refuse_a_drop(out_path, set(merged))
    out_path.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out_path


def _default_corpus_root() -> Path:
    return Path(__file__).resolve().parents[1] / "corpus"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Merge manifest-generated.json + bundle fragments into eval/corpus/manifest.json."
    )
    parser.add_argument(
        "--corpus-root",
        type=Path,
        default=_default_corpus_root(),
        help="corpus directory (default: eval/corpus)",
    )
    args = parser.parse_args(argv)
    try:
        out = build_manifest(args.corpus_root)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"build_manifest: {exc}", file=sys.stderr)
        return 1
    entries = json.loads(out.read_text(encoding="utf-8"))
    print(f"build_manifest: wrote {out} ({len(entries)} documents)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
