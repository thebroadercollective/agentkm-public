#!/usr/bin/env python3
"""The extraction gold's committed REGENERATION patch for hand-authored rows (OI-487 lane T, row T.2).

CLAUDE.md: gold is regenerated through a committed patch, never hand-edited. The extraction suite has three
item files with three owners:

* ``passages.jsonl`` — owned by ``eval/tools/generate_corpus.py``; its corrections ride the generator's own
  carrier ``eval/corpus/worldspec.revalidation-patch.jsonl`` (``_apply_revalidation_patch``), so a seed-42
  regeneration reproduces the committed bytes (``TestRegenerationOwnership``). This tool only READS that
  carrier (to verify it and to reverse it for the pre-patch suite).
* ``passages-authored.jsonl`` — hand-authored (Wave 1 Task 14), no generator. Its corrections ride
  ``eval/gold/extraction/patches/<name>.jsonl`` (a SUBDIRECTORY: the loader and the generator read only the
  ``*.jsonl`` directly in the suite dir) and are applied here.
* ``passages-zh.jsonl`` — owned by ``scripts/w8-3-laneC/track3_regenerate.py``; untouched by this patch.

Patch file: line 1 a header ``{"kind": "header", ...}`` recording the sha256 of every touched file BEFORE the
patch and the pre-patch suite content hash; then one ``{"kind": "row", "file", "id", "path", "old", "new",
"source", "reason"}`` per field. A row applies only when the field equals ``old``; a field already equal to
``new`` is already applied; anything else REFUSES (a drifted base is never silently patched over BY THIS TOOL).
⚠ The generator's carrier behaves differently (Fable r1 NIT 9): ``_apply_revalidation_patch`` SKIPS a row whose
current value is not ``old`` (a variant world), so for ``passages.jsonl`` the guard is the byte-parity ownership
test (``TestRegenerationOwnership``), not a refusal; ``verify`` here re-checks that row strictly.

Byte safety: every gold line round-trips through ``json.dumps(ensure_ascii=False)`` byte-identically (checked
at build time), so rewriting one record's line reproduces the file exactly.

Commands::

    python eval/tools/gold_patch.py verify               # rc 0 = the committed tree verifies
    python eval/tools/gold_patch.py apply [--gold-dir D] # apply the authored rows (idempotent)
    python eval/tools/gold_patch.py base-suite --out DIR # write DIR/extraction = the PRE-patch suite

(``verify`` and ``base-suite`` read the FROZEN post-patch suite FROZEN_SUITE_DIR; ``apply`` defaults to the live suite.)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
GOLD_DIR = REPO / "eval" / "gold" / "extraction"
PATCH_PATH = GOLD_DIR / "patches" / "oi487-t2.jsonl"
#: The suite this patch's POST state is: the extraction suite at content_hash 9720f025…, frozen byte-identical since the
#: Farsi pack's promotion (session 142 lane P3SUITE) added passages-fa.jsonl to GOLD_DIR — a file this patch never saw,
#: so the pre-patch reconstruction (9eb1cb4a…) and ``verify`` read the frozen copy by default. The live suite's three
#: files the patch knows are byte-identical to the frozen ones (tests/unit/eval_tools/test_gold_patch.py).
FROZEN_SUITE_DIR = REPO / "eval" / "gold" / "frozen" / "extraction-9720f025" / "extraction"
GENERATED_CARRIER = REPO / "eval" / "corpus" / "worldspec.revalidation-patch.jsonl"
GENERATED_FILE = "passages.jsonl"
#: The generated-carrier rows THIS patch owns (the carrier file may hold other patches' rows one day).
GENERATED_IDS = ("ext-0010",)

_STEP_RE = re.compile(r"([a-z_]+)(?:\[(\d+)\])?$")  # the generator's own path grammar


class GoldPatchError(RuntimeError):
    """A patch row that cannot be applied or verified."""


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _steps(path: str) -> list[tuple[str, int | None]]:
    out: list[tuple[str, int | None]] = []
    for step in path.split("."):
        m = _STEP_RE.fullmatch(step)
        if m is None:
            raise GoldPatchError(f"bad path step {step!r} in {path!r}")
        out.append((m.group(1), int(m.group(2)) if m.group(2) is not None else None))
    return out


def get_path(rec: Any, path: str) -> Any:
    target = rec
    for key, idx in _steps(path):
        target = target[key]
        if idx is not None:
            target = target[idx]
    return target


def set_path(rec: Any, path: str, value: Any) -> None:
    steps = _steps(path)
    target = rec
    for key, idx in steps[:-1]:
        target = target[key]
        if idx is not None:
            target = target[idx]
    key, idx = steps[-1]
    if idx is None:
        target[key] = value
    else:
        target[key][idx] = value


def load_patch(path: Path = PATCH_PATH) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        raise GoldPatchError(f"{path}: empty patch")
    header = json.loads(lines[0])
    if header.get("kind") != "header":
        raise GoldPatchError(f"{path}: line 1 is not a header")
    rows = [json.loads(ln) for ln in lines[1:]]
    for n, r in enumerate(rows, start=2):
        missing = {"kind", "file", "id", "path", "old", "new", "source", "reason"} - set(r)
        if r.get("kind") != "row" or missing:
            raise GoldPatchError(f"{path}:{n}: not a complete row (missing {sorted(missing)})")
    return header, rows


def load_generated_rows(path: Path = GENERATED_CARRIER) -> list[dict[str, Any]]:
    rows = [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    mine = [r for r in rows if r["id"] in GENERATED_IDS]
    if [r["id"] for r in mine] != list(GENERATED_IDS):
        raise GoldPatchError(
            f"{path}: expected rows {GENERATED_IDS}, found {[r['id'] for r in mine]}"
        )
    return mine


def _stage(
    file: Path, rows: list[dict[str, Any]], *, reverse: bool, strict_applied: bool
) -> tuple[str, int]:
    """Compute the text of ``file`` with ``rows`` applied (or reversed) WITHOUT writing it; return
    (new text, fields changed). Raises before anything is written on any refusal."""
    lines = file.read_text(encoding="utf-8").splitlines()
    index = {json.loads(ln)["id"]: i for i, ln in enumerate(lines) if ln.strip()}
    changed = 0
    for r in rows:
        if r["id"] not in index:
            raise GoldPatchError(f"{file.name}: unknown id {r['id']!r}")
        i = index[r["id"]]
        rec = json.loads(lines[i])
        if json.dumps(rec, ensure_ascii=False) != lines[i]:
            raise GoldPatchError(
                f"{file.name}:{r['id']}: line does not round-trip byte-identically"
            )
        frm, to = (r["new"], r["old"]) if reverse else (r["old"], r["new"])
        cur = get_path(rec, r["path"])
        if cur == to:
            if strict_applied:
                raise GoldPatchError(f"{file.name}:{r['id']} {r['path']}: already {to!r}")
            continue
        if cur != frm:
            raise GoldPatchError(
                f"{file.name}:{r['id']} {r['path']}: current {cur!r} is neither {frm!r} nor {to!r}"
            )
        set_path(rec, r["path"], to)
        lines[i] = json.dumps(rec, ensure_ascii=False)
        changed += 1
    return "\n".join(lines) + "\n", changed


def _rewrite(file: Path, rows: list[dict[str, Any]], *, reverse: bool, strict_applied: bool) -> int:
    """Apply (or reverse) ``rows`` to ONE file in place; return how many fields changed."""
    text, changed = _stage(file, rows, reverse=reverse, strict_applied=strict_applied)
    file.write_text(text, encoding="utf-8")
    return changed


def apply(gold_dir: Path = GOLD_DIR, patch: Path = PATCH_PATH) -> int:
    """Apply the authored rows to ``gold_dir``; idempotent. Returns the number of fields changed."""
    _header, rows = load_patch(patch)
    by_file: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_file.setdefault(r["file"], []).append(r)
    # ATOMIC across files (Fable r1 MINOR 8): stage every file first, write only when all staged cleanly.
    staged = {
        f: _stage(Path(gold_dir) / f, rs, reverse=False, strict_applied=False)
        for f, rs in sorted(by_file.items())
    }
    for f, (text, n) in staged.items():
        if n:
            (Path(gold_dir) / f).write_text(text, encoding="utf-8")
    return sum(n for _t, n in staged.values())


def write_base_suite(out_root: Path, gold_dir: Path = FROZEN_SUITE_DIR) -> Path:
    """Write ``out_root/extraction`` = the PRE-patch suite (authored rows AND this patch's generated rows
    reversed) with a manifest whose content_hash is recomputed; return ``out_root``. Refuses unless the
    result hashes to the header's ``base_suite_content_hash``."""
    from km.evalx.goldset import compute_content_hash

    header, rows = load_patch()
    d = Path(out_root) / "extraction"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    for p in sorted(Path(gold_dir).glob("*.jsonl")):
        shutil.copyfile(p, d / p.name)
    by_file: dict[str, list[dict[str, Any]]] = {GENERATED_FILE: load_generated_rows()}
    for r in rows:
        by_file.setdefault(r["file"], []).append(r)
    for f, rs in sorted(by_file.items()):
        _rewrite(d / f, rs, reverse=True, strict_applied=True)
    manifest = json.loads((Path(gold_dir) / "manifest.json").read_text(encoding="utf-8"))
    manifest["content_hash"] = compute_content_hash(d)
    if manifest["content_hash"] != header["base_suite_content_hash"]:
        raise GoldPatchError(
            f"reconstructed pre-patch suite hashes to {manifest['content_hash']}, header records "
            f"{header['base_suite_content_hash']}"
        )
    (d / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return Path(out_root)


def verify(gold_dir: Path = FROZEN_SUITE_DIR) -> dict[str, Any]:
    """Reverse the committed files -> the header's recorded pre-patch sha256 per file, and the suite hash;
    forward the reconstruction -> the committed bytes. Pure: works on a temp copy."""
    import tempfile

    header, rows = load_patch()
    gen = load_generated_rows()
    out: dict[str, Any] = {"ok": True, "authored_rows": len(rows), "generated_rows": len(gen)}
    with tempfile.TemporaryDirectory() as tmp:
        root = write_base_suite(Path(tmp), gold_dir)  # raises on a suite-hash mismatch
        d = root / "extraction"
        for name, want in sorted(header["base_file_sha256"].items()):
            got = _sha((d / name).read_bytes())
            out[f"base_sha256/{name}"] = got
            if got != want:
                out["ok"] = False
        apply(d)
        by_gen: dict[str, list[dict[str, Any]]] = {GENERATED_FILE: gen}
        for f, rs in by_gen.items():
            _rewrite(d / f, rs, reverse=False, strict_applied=True)
        for p in sorted(Path(gold_dir).glob("*.jsonl")):
            same = (d / p.name).read_bytes() == p.read_bytes()
            out[f"forward_equals_committed/{p.name}"] = same
            out["ok"] = out["ok"] and same
    return out


def index_gold(gold_dir: Path = GOLD_DIR) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for p in sorted(Path(gold_dir).glob("*.jsonl")):
        for ln in p.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                rec = json.loads(ln)
                out[rec["id"]] = rec
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("verify")
    a = sub.add_parser("apply")
    a.add_argument("--gold-dir", default=str(GOLD_DIR))
    b = sub.add_parser("base-suite")
    b.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "verify":
        rep = verify()
        print(json.dumps(rep, indent=1, sort_keys=True))
        return 0 if rep["ok"] else 1
    if args.cmd == "apply":
        print(f"fields changed: {apply(Path(args.gold_dir))}")
        return 0
    root = write_base_suite(Path(args.out))
    print(f"pre-patch suite written: {root / 'extraction'}")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(REPO / "src"))
    sys.exit(main())
