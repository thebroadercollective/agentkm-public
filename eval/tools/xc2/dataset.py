"""XC2-DS-1 — the frozen, hash-pinned dataset of the reusable extraction check (owner R-143-92; PREREG section 2).

    PYTHONPATH=src:eval/tools python -m xc2.dataset freeze      # write the frozen copy (refuses if it exists)
    PYTHONPATH=src:eval/tools python -m xc2.dataset verify      # the loader door, printed (exit 0 / 2)

WHAT IT IS. A BYTE COPY of what the repository already holds, no authoring:
  * the frozen r3 suite's three passage files (``eval/gold/frozen/extraction-9720f025/extraction``: en / ru / zh /
    mixed, 476 passages);
  * the existing Farsi slice ``eval/gold/extraction/passages-fa.jsonl`` (84 passages, sha256 d909891e…), with the
    LIVE suite's ``manifest.json`` (whose ``content_hash`` d1f3297c… covers exactly these four passage files);
  * every synthetic corpus document a passage anchors in (``eval/corpus/<doc>``, 42 files; the fa ones are checked
    against ``eval/gold/extraction/fa-pack/PACK.json``).
Laid out as ``<DS>/extraction/`` (a suite directory: ``km.evalx.goldset.compute_content_hash`` over it MUST give the
suite hash d1f3297c…, which proves the copy) and ``<DS>/corpus/docs/…``, plus ``<DS>/MANIFEST.json``: the dataset id,
version, the two suite hashes, one sha256 per file, per-language passage and key-fact counts and the source hashes.

COMMITTED (LANE.09 / .gitignore read): the text is synthetic, exactly as the frozen r3 copy and ``eval/corpus`` are
(neither path is ignored). Reused unchanged by every run; a change to any byte is XC2-DS-2 in a NEW directory with
its own manifest (PREREG section 2) — ``freeze`` refuses to write over an existing directory.

THE DOOR (:func:`load`): every file the manifest lists exists with its sha256; no file the manifest does not list;
the suite content hash recomputes; the counts recompute; passage ids are unique. Anything else refuses
(:class:`DatasetRefused`, exit 2). The manifest's own sha256 is what a run and a report stamp.

Zero model calls, no database, no network.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]

DATASET_ID = "XC2-DS-1"
VERSION = 1
FROZEN_ON = "2026-11-28"
DS_DIR = REPO / "eval" / "gold" / "frozen" / "extraction-xc2-ds1"
MANIFEST_NAME = "MANIFEST.json"
#: review m3: the manifest itself is pinned in code (the corpus docs are covered only by it); a DS-2 is a new directory
#: and a new constant
MANIFEST_SHA256 = "af3be1abf73800e5cd9170e4687854d5ff15867df3799ec3faf42e4524e9ef00"
SUITE_SUBDIR = "extraction"
CORPUS_SUBDIR = "corpus"

#: the r3 instrument's frozen suite (PREREG-w1-matcher-r3) and the live suite that adds the Farsi slice
R3_FROZEN_DIR = REPO / "eval" / "gold" / "frozen" / "extraction-9720f025" / "extraction"
R3_CONTENT_HASH = "9720f0256bc4e9cc61ac029a2fe0bb3725f5afa2b70f7f015f41799de2be75f7"
LIVE_SUITE_DIR = REPO / "eval" / "gold" / "extraction"
SUITE_CONTENT_HASH = "d1f3297c03244b33b65d243bca96a24573c4123c0bda6d3abaa824dd824a4a76"
FA_SLICE_SHA256 = "d909891ebe5dc8df1fc81cf9420cf659d9df3eecfcb015e4a5b0139a41b0aa22"
FA_PACK = LIVE_SUITE_DIR / "fa-pack" / "PACK.json"
CORPUS_ROOT = REPO / "eval" / "corpus"

#: published path (under ``extraction/``) -> source file
PASSAGE_SOURCES: dict[str, Path] = {
    "passages.jsonl": R3_FROZEN_DIR / "passages.jsonl",
    "passages-authored.jsonl": R3_FROZEN_DIR / "passages-authored.jsonl",
    "passages-zh.jsonl": R3_FROZEN_DIR / "passages-zh.jsonl",
    "passages-fa.jsonl": LIVE_SUITE_DIR / "passages-fa.jsonl",
}
SUITE_MANIFEST_SOURCE = LIVE_SUITE_DIR / "manifest.json"

#: the counts the design states ("XC2S DATASET XC2-DS-1"): passages and key facts per language
EXPECTED_PASSAGES = {"en": 217, "ru": 171, "zh": 84, "fa": 84, "mixed": 4}
EXPECTED_KEY_FACTS = {"en": 215, "ru": 171, "zh": 84, "fa": 70, "mixed": 8}


class DatasetRefused(RuntimeError):
    """The dataset door refused (exit 2)."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(Path(path).read_bytes())


def _rows(path: Path) -> list[dict[str, Any]]:
    from km.common.jsonl import jsonl_lines

    return [json.loads(ln) for ln in jsonl_lines(path.read_text(encoding="utf-8")) if ln.strip()]


def _counts(rows: list[dict[str, Any]]) -> dict[str, Any]:
    passages = Counter(str(r["language"]) for r in rows)
    facts: Counter[str] = Counter()
    for r in rows:
        facts[str(r["language"])] += len(r.get("claims") or [])
    return {
        "passages": dict(sorted(passages.items())),
        "key_facts": dict(sorted(facts.items())),
        "passages_total": len(rows),
        "key_facts_total": sum(facts.values()),
        "passages_without_key_fact": sum(1 for r in rows if not r.get("claims")),
    }


def content_hash(suite_dir: Path) -> str:
    """The goldset content hash (``km.evalx.goldset.compute_content_hash``: the rule the suite manifests carry)."""
    from km.evalx.goldset import compute_content_hash

    return compute_content_hash(suite_dir)


# ------------------------------------------------------------------------------------------------------------ freeze


def _corpus_docs(rows: list[dict[str, Any]]) -> list[str]:
    return sorted({str(r["doc"]) for r in rows})


def plan_files(repo_rows: list[dict[str, Any]] | None = None) -> dict[str, Path]:
    """``{published relative path: source path}`` of every file the frozen copy holds (MANIFEST.json aside)."""
    files: dict[str, Path] = {f"{SUITE_SUBDIR}/{k}": v for k, v in PASSAGE_SOURCES.items()}
    files[f"{SUITE_SUBDIR}/manifest.json"] = SUITE_MANIFEST_SOURCE
    rows = (
        repo_rows
        if repo_rows is not None
        else [r for p in PASSAGE_SOURCES.values() for r in _rows(p)]
    )
    for doc in _corpus_docs(rows):
        files[f"{CORPUS_SUBDIR}/{doc}"] = CORPUS_ROOT / doc
    return dict(sorted(files.items()))


def _check_sources() -> list[dict[str, Any]]:
    """The source-side checks before a byte is copied; returns every passage row (source order)."""
    if sha256_file(PASSAGE_SOURCES["passages-fa.jsonl"]) != FA_SLICE_SHA256:
        raise DatasetRefused("the Farsi slice's sha256 is not d909891e… (PREREG section 2)")
    for name in ("passages.jsonl", "passages-authored.jsonl", "passages-zh.jsonl"):
        live, frozen = LIVE_SUITE_DIR / name, R3_FROZEN_DIR / name
        if sha256_file(live) != sha256_file(frozen):
            raise DatasetRefused(f"{name}: the live suite's bytes differ from the frozen r3 copy's")
    if content_hash(R3_FROZEN_DIR) != R3_CONTENT_HASH:
        raise DatasetRefused("the frozen r3 suite's content hash is not 9720f025…")
    pack = json.loads(FA_PACK.read_text(encoding="utf-8"))
    for rel, want in (pack.get("files") or {}).items():
        if not str(rel).startswith("docs/"):
            continue
        got = sha256_file(CORPUS_ROOT / rel)
        if got != want:
            raise DatasetRefused(f"fa corpus doc {rel}: sha256 {got[:12]} != PACK.json {want[:12]}")
    return [r for p in PASSAGE_SOURCES.values() for r in _rows(p)]


def build_manifest(ds_dir: Path, files: dict[str, Path]) -> dict[str, Any]:
    rows = [r for name in PASSAGE_SOURCES for r in _rows(ds_dir / SUITE_SUBDIR / name)]
    return {
        "dataset_id": DATASET_ID,
        "version": VERSION,
        "frozen_on": FROZEN_ON,
        "what": (
            "XC2-DS-1: the frozen r3 suite (en / ru / zh / mixed) + the existing Farsi slice, byte copies, with the "
            "synthetic corpus documents the passages anchor in (owner R-143-92; PREREG-xc2 section 2)"
        ),
        "suite_dir": SUITE_SUBDIR,
        "corpus_dir": CORPUS_SUBDIR,
        "suite_content_hash": SUITE_CONTENT_HASH,
        "r3_content_hash": R3_CONTENT_HASH,
        "sources": {
            "r3_frozen_dir": R3_FROZEN_DIR.relative_to(REPO).as_posix(),
            "fa_slice": PASSAGE_SOURCES["passages-fa.jsonl"].relative_to(REPO).as_posix(),
            "fa_slice_sha256": FA_SLICE_SHA256,
            "fa_pack": FA_PACK.relative_to(REPO).as_posix(),
            "fa_pack_sha256": sha256_file(FA_PACK),
            "suite_manifest": SUITE_MANIFEST_SOURCE.relative_to(REPO).as_posix(),
            "corpus_root": CORPUS_ROOT.relative_to(REPO).as_posix(),
        },
        "counts": _counts(rows),
        "files": {rel: sha256_file(ds_dir / rel) for rel in files},
    }


def manifest_text(manifest: dict[str, Any]) -> str:
    return json.dumps(manifest, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


def freeze(ds_dir: Path = DS_DIR) -> dict[str, Any]:
    """Write the frozen copy. Refuses when ``ds_dir`` exists (XC2-DS-1 is never edited)."""
    if ds_dir.exists():
        raise DatasetRefused(f"{ds_dir} exists: XC2-DS-1 is never rewritten (a change is XC2-DS-2)")
    rows = _check_sources()
    files = plan_files(rows)
    tmp = ds_dir.with_name(ds_dir.name + ".tmp-freeze")
    if tmp.exists():
        shutil.rmtree(tmp)
    for rel, src in files.items():
        dst = tmp / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())
    if content_hash(tmp / SUITE_SUBDIR) != SUITE_CONTENT_HASH:
        shutil.rmtree(tmp)
        raise DatasetRefused("the copied suite does not hash to d1f3297c…")
    manifest = build_manifest(tmp, files)
    (tmp / MANIFEST_NAME).write_text(manifest_text(manifest), encoding="utf-8")
    tmp.rename(ds_dir)
    load(ds_dir)  # the door, on what was just written
    return manifest


# -------------------------------------------------------------------------------------------------------------- load


@dataclass(frozen=True)
class Passage:
    """One dataset passage (the fields the run reads; ``row`` is the whole gold row, key facts included)."""

    pid: str
    language: str
    source_type: str
    text: str
    file: str
    row: dict[str, Any] = field(repr=False)


@dataclass(frozen=True)
class Dataset:
    dataset_id: str
    version: int
    ds_dir: Path
    manifest: dict[str, Any]
    manifest_sha256: str
    passages: tuple[Passage, ...]

    def by_id(self) -> dict[str, Passage]:
        return {p.pid: p for p in self.passages}


def load(ds_dir: Path = DS_DIR) -> Dataset:
    """THE DOOR: the frozen copy, verified byte for byte against its manifest, or :class:`DatasetRefused`."""
    mpath = ds_dir / MANIFEST_NAME
    if not mpath.is_file():
        raise DatasetRefused(f"{mpath}: no manifest")
    mbytes = mpath.read_bytes()
    manifest = json.loads(mbytes.decode("utf-8"))
    if manifest.get("dataset_id") != DATASET_ID or manifest.get("version") != VERSION:
        raise DatasetRefused(
            f"{mpath}: dataset {manifest.get('dataset_id')!r} v{manifest.get('version')!r}, "
            f"this loader reads {DATASET_ID} v{VERSION}"
        )
    if sha256_bytes(mbytes) != MANIFEST_SHA256:
        raise DatasetRefused(
            f"{mpath}: manifest sha256 {sha256_bytes(mbytes)[:12]} is not XC2-DS-1's pinned {MANIFEST_SHA256[:12]}"
        )
    listed: dict[str, str] = dict(manifest.get("files") or {})
    present = {
        p.relative_to(ds_dir).as_posix() for p in ds_dir.rglob("*") if p.is_file() and p != mpath
    }
    extra = sorted(present - set(listed))
    missing = sorted(set(listed) - present)
    if extra or missing:
        raise DatasetRefused(f"{ds_dir}: unlisted files {extra[:5]}, missing files {missing[:5]}")
    moved = [rel for rel, want in sorted(listed.items()) if sha256_file(ds_dir / rel) != want]
    if moved:
        raise DatasetRefused(
            f"{ds_dir}: {len(moved)} file(s) differ from the manifest: {moved[:5]}"
        )
    suite = ds_dir / str(manifest.get("suite_dir") or SUITE_SUBDIR)
    if content_hash(suite) != manifest.get("suite_content_hash") or (
        manifest.get("suite_content_hash") != SUITE_CONTENT_HASH
    ):
        raise DatasetRefused(f"{suite}: the suite content hash does not recompute to d1f3297c…")
    passages: list[Passage] = []
    rows: list[dict[str, Any]] = []
    for name in PASSAGE_SOURCES:
        for r in _rows(suite / name):
            rows.append(r)
            passages.append(
                Passage(
                    pid=str(r["id"]),
                    language=str(r["language"]),
                    source_type=str(r["source_type"]),
                    text=str(r["text"]),
                    file=name,
                    row=r,
                )
            )
    ids = [p.pid for p in passages]
    if len(set(ids)) != len(ids):
        raise DatasetRefused(f"{ds_dir}: passage ids are not unique")
    counts = _counts(rows)
    if counts != manifest.get("counts"):
        raise DatasetRefused(f"{ds_dir}: the counts do not recompute ({counts})")
    if counts["passages"] != EXPECTED_PASSAGES or counts["key_facts"] != EXPECTED_KEY_FACTS:
        raise DatasetRefused(f"{ds_dir}: counts {counts} are not the design's")
    return Dataset(
        dataset_id=DATASET_ID,
        version=VERSION,
        ds_dir=ds_dir,
        manifest=manifest,
        manifest_sha256=sha256_bytes(mbytes),
        passages=tuple(passages),
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m xc2.dataset", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("freeze", "verify"):
        p = sub.add_parser(name)
        p.add_argument("--dir", default=str(DS_DIR))
    a = ap.parse_args(argv)
    try:
        if a.cmd == "freeze":
            freeze(Path(a.dir))
        ds = load(Path(a.dir))
    except DatasetRefused as exc:
        print(f"XC2DS REFUSED {exc}", file=sys.stderr)
        return 2
    c = ds.manifest["counts"]
    print(
        f"XC2DS OK dataset={ds.dataset_id} v{ds.version} manifest_sha256={ds.manifest_sha256} "
        f"passages={c['passages_total']} key_facts={c['key_facts_total']} files={len(ds.manifest['files'])} "
        f"suite_content_hash={ds.manifest['suite_content_hash'][:12]}"
    )
    print(f"XC2DS passages {json.dumps(c['passages'], sort_keys=True)}")
    print(f"XC2DS key_facts {json.dumps(c['key_facts'], sort_keys=True)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
