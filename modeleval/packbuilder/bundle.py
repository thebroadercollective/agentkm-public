"""The frozen kmeval source bundle (plan §4.6, p1-M8) and its independence test (§13 NEW-m1).

``build_bundle(staging_dir, out_dir) -> sha`` freezes the STORE-DERIVED inputs into
``out_dir/source-bundle-<sha8>/``:

* ``clone/{docs,chunks,known_attributes,pages,han_queue}.jsonl`` + ``clone/export_meta.json`` (export_clone);
* ``han/han_owner_pairs.jsonl`` + ``han/han_owner_meta.json`` (export_han_dump) when present;
* ``canon/<sha256>.txt`` for every exported document, copied from ``/srv/km/derived/canon`` (byte copy;
checked
  against ``documents.canon_sha256`` when the row carries one);
* ``MANIFEST.json``: every file with its sha256 + size, and the overall sha = sha256 over the sorted
  ``"<path>\\t<sha256>\\n"`` lines (so the sha names the CONTENT, not the build time).

``load_bundle(root)`` verifies and validates every file using the stdlib only (no km, no DB, no network), and
:func:`independence_check` runs it in a subprocess under an audit hook that refuses any ``open()`` outside an
allowlist, refuses ``/etc/km/env`` explicitly and refuses ``socket.connect`` — proving the bundle is
self-sufficient.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

BUNDLE_SCHEMA_VERSION = 1
CANON_DIR = Path("/srv/km/derived/canon")
CLONE_FILES: tuple[str, ...] = (
    "docs.jsonl",
    "chunks.jsonl",
    "known_attributes.jsonl",
    "pages.jsonl",
    "han_queue.jsonl",
    "export_meta.json",
)
HAN_FILES: tuple[str, ...] = ("han_owner_pairs.jsonl", "han_owner_meta.json")
_BUF = 1 << 22


class BundleError(ValueError):
    pass


def _sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while b := fh.read(_BUF):
            h.update(b)
    return h.hexdigest()


def overall_sha(files: dict[str, dict[str, Any]]) -> str:
    lines = "".join(f"{p}\t{files[p]['sha256']}\n" for p in sorted(files))
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def _jsonl(path: Path) -> Iterator[dict[str, Any]]:
    with path.open("r", encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            if line.strip():
                try:
                    yield json.loads(line)
                except json.JSONDecodeError as exc:
                    raise BundleError(f"{path.name}:{n}: {exc}") from exc


# ----------------------------------------------------------------------------------------------- build


def build_bundle(staging_dir: Path, out_dir: Path, *, canon_dir: Path = CANON_DIR) -> str:
    """Freeze ``staging_dir`` (``clone/`` [+ ``han/``]) + the docs' canon files into
    ``out_dir/source-bundle-<sha8>/``. Returns the overall sha. Idempotent for identical content."""
    staging_dir, out_dir = Path(staging_dir), Path(out_dir)
    clone = staging_dir / "clone"
    missing = [f for f in CLONE_FILES if not (clone / f).is_file()]
    if missing:
        raise BundleError(f"{clone}: missing {missing}")
    out_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".bundle-build-", dir=out_dir))
    try:
        (work / "clone").mkdir()
        for f in CLONE_FILES:
            shutil.copyfile(clone / f, work / "clone" / f)
        han = staging_dir / "han"
        if all((han / f).is_file() for f in HAN_FILES):
            (work / "han").mkdir()
            for f in HAN_FILES:
                shutil.copyfile(han / f, work / "han" / f)
        (work / "canon").mkdir()
        canon_problems: Counter[str] = Counter()
        for d in _jsonl(work / "clone" / "docs.jsonl"):
            src = canon_dir / f"{d['sha256']}.txt"
            if not src.is_file():
                canon_problems["missing"] += 1
                continue
            dst = work / "canon" / src.name
            shutil.copyfile(src, dst)
            if d.get("canon_sha256") and _sha_file(dst) != d["canon_sha256"]:
                canon_problems["canon_sha256_mismatch"] += 1
        if canon_problems:
            raise BundleError(f"canon problems: {dict(canon_problems)}")
        files = {
            p.relative_to(work).as_posix(): {"sha256": _sha_file(p), "bytes": p.stat().st_size}
            for p in sorted(work.rglob("*"))
            if p.is_file()
        }
        sha = overall_sha(files)
        manifest = {
            "schema_version": BUNDLE_SCHEMA_VERSION,
            "bundle_sha256": sha,
            "files": files,
            "counts": bundle_counts(work),
        }
        (work / "MANIFEST.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", "utf-8")
        final = out_dir / f"source-bundle-{sha[:8]}"
        if final.exists():
            if json.loads((final / "MANIFEST.json").read_text("utf-8"))["bundle_sha256"] != sha:
                raise BundleError(f"{final} exists with a different sha")
            shutil.rmtree(work)
        else:
            work.rename(final)
        return sha
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise


def bundle_counts(root: Path) -> dict[str, Any]:
    """Counts only (no text): per language docs / chunks / eligible chunks / extractable docs / pages, and the
    Han rows by stratum x signal."""
    lang_of: dict[str, str] = {}
    per: dict[str, Counter[str]] = {}
    for d in _jsonl(root / "clone" / "docs.jsonl"):
        lang_of[d["sha256"]] = d["language"]
        per.setdefault(d["language"], Counter())["docs"] += 1
    for c in _jsonl(root / "clone" / "chunks.jsonl"):
        pl = per[lang_of[c["doc_sha256"]]]
        pl["chunks"] += 1
        pl["eligible_chunks"] += int(bool(c["production_extract_eligible"]))
    for k in _jsonl(root / "clone" / "known_attributes.jsonl"):
        per[k["language"]]["docs_with_known_attributes"] += int(k["known_attributes"] is not None)
    for p in _jsonl(root / "clone" / "pages.jsonl"):
        for lang in {lang_of[s] for s in p["cited_doc_sha256s"]}:
            per[lang][f"pages_{p['kind']}"] += 1
    han_q = Counter(
        f"{r['stratum']}|{r['signal_class']}"
        for r in _jsonl(root / "clone" / "han_queue.jsonl")
        if "_header" not in r
    )
    out: dict[str, Any] = {
        "per_language": {k: dict(sorted(v.items())) for k, v in sorted(per.items())},
        "han_queue_by_stratum_signal": dict(sorted(han_q.items())),
        "han_queue": sum(han_q.values()),
    }
    owner = root / "han" / "han_owner_pairs.jsonl"
    if owner.is_file():
        rows = [r for r in _jsonl(owner) if "_header" not in r]
        out["han_owner_pairs"] = len(rows)
        out["han_owner_gold"] = dict(sorted(Counter(r["gold"] for r in rows).items()))
        out["han_owner_by_stratum_signal"] = dict(
            sorted(Counter(f"{r['stratum']}|{r['signal_class']}" for r in rows).items())
        )
    return out


# ----------------------------------------------------------------------------------------------- load + valid

_CHUNK_KEYS = frozenset(
    {
        "chunk_id",
        "doc_id",
        "doc_sha256",
        "seq",
        "kind",
        "section",
        "language",
        "text",
        "char_start",
        "char_end",
        "token_count",
        "page",
        "kind_eligible",
        "quoted",
        "extract_eligible",
        "retrievable",
        "graphic_dropped",
        "code_share",
        "production_extract_eligible",
    }
)
_SNAPSHOT_KEYS = frozenset({"canonical_name", "entity_class", "aliases", "claims"})


def _check_snapshot(side: Any, where: str) -> None:
    if not isinstance(side, dict) or not _SNAPSHOT_KEYS <= side.keys():
        raise BundleError(f"{where}: snapshot side lacks {sorted(_SNAPSHOT_KEYS)}")


def load_bundle(root: Path) -> dict[str, Any]:
    """Verify every MANIFEST sha, then validate every file's records. Returns counts (no text).

    Stdlib only: this is what the independence test runs with no DSN, no network and an open() allowlist."""
    root = Path(root)
    manifest = json.loads((root / "MANIFEST.json").read_text(encoding="utf-8"))
    files: dict[str, dict[str, Any]] = manifest["files"]
    on_disk = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()} - {"MANIFEST.json"}
    if on_disk != set(files):
        raise BundleError(
            f"file set differs from MANIFEST: +{sorted(on_disk - set(files))[:5]} "
            f"-{sorted(set(files) - on_disk)[:5]}"
        )
    for rel, meta in files.items():
        if _sha_file(root / rel) != meta["sha256"]:
            raise BundleError(f"{rel}: sha256 differs from MANIFEST")
    if overall_sha(files) != manifest["bundle_sha256"]:
        raise BundleError("overall sha differs from MANIFEST")

    docs = {d["sha256"]: d for d in _jsonl(root / "clone" / "docs.jsonl")}
    canon: dict[str, str] = {}
    for sha in docs:
        p = root / "canon" / f"{sha}.txt"
        canon[sha] = p.read_bytes().decode("utf-8")
    stats: Counter[str] = Counter()
    seen: set[str] = set()
    for c in _jsonl(root / "clone" / "chunks.jsonl"):
        if set(c) != _CHUNK_KEYS:
            raise BundleError(f"chunk {c.get('chunk_id')}: keys {sorted(set(c) ^ _CHUNK_KEYS)}")
        if c["doc_sha256"] not in docs or c["chunk_id"] in seen:
            raise BundleError(f"chunk {c['chunk_id']}: unknown doc or duplicate id")
        seen.add(c["chunk_id"])
        if not (0 <= c["char_start"] <= c["char_end"] <= len(canon[c["doc_sha256"]])):
            raise BundleError(f"chunk {c['chunk_id']}: offsets outside canon")
        stats["chunks"] += 1
        stats["chunks_text_equals_canon_slice"] += int(
            canon[c["doc_sha256"]][c["char_start"] : c["char_end"]] == c["text"]
        )
        stats["eligible_chunks"] += int(c["production_extract_eligible"])
    for k in _jsonl(root / "clone" / "known_attributes.jsonl"):
        if k["doc_sha256"] not in docs:
            raise BundleError(f"known_attributes row for unknown doc {k['doc_sha256'][:12]}")
        if k["known_attributes"] is not None:
            for a in k["known_attributes"]:
                if not {"canonical_name", "value_type", "unit", "aliases"} <= a.keys():
                    raise BundleError("known attribute lacks the prompt-contract keys")
        stats["known_attribute_rows"] += 1
    for p in _jsonl(root / "clone" / "pages.jsonl"):
        if p["kind"] not in ("entity", "topic") or not isinstance(p["markdown"], str) or not p["title"]:
            raise BundleError(f"page {p.get('page_id')}: bad PageRef fields")
        if not set(p["cited_doc_sha256s"]) <= docs.keys():
            raise BundleError(f"page {p['page_id']}: cites an unexported doc")
        stats["pages"] += 1
    for name in ("clone/han_queue.jsonl", "han/han_owner_pairs.jsonl"):
        if name not in files:
            continue
        for r in _jsonl(root / name):
            if "_header" in r:
                continue
            _check_snapshot(r.get("left"), f"{name} {r.get('item_id')}")
            _check_snapshot(r.get("right"), f"{name} {r.get('item_id')}")
            if not r.get("pair_key") or not r.get("item_id"):
                raise BundleError(f"{name}: row without pair_key/item_id")
            stats[name] += 1
    json.loads((root / "clone" / "export_meta.json").read_text(encoding="utf-8"))
    return {"bundle_sha256": manifest["bundle_sha256"], "docs": len(docs), **dict(stats)}


# ----------------------------------------------------------------------------------------------- independence

#: The child program. The audit hook is installed BEFORE any non-stdlib import, so every later open() and
#: socket.connect() is checked. ``argv``: <json config>.
_CHILD = r"""
import json, os, sys
cfg = json.loads(sys.argv[1])
ALLOW = tuple(os.path.realpath(p) for p in cfg["allow"])
DENY = tuple(os.path.realpath(p) for p in cfg["deny"])
REFUSED = []

def _ok(path):
    if isinstance(path, int):
        return True  # an already-open descriptor: its path was checked when it was opened
    p = os.path.realpath(os.fsdecode(path))
    if any(p == d or p.startswith(d + os.sep) for d in DENY):
        return False
    return any(p == a or p.startswith(a + os.sep) for a in ALLOW)

def hook(event, args):
    if event == "open":
        if not _ok(args[0]):
            REFUSED.append(("open", str(args[0])))
            raise PermissionError(f"kmeval independence: open refused: {args[0]!r}")
    elif event == "socket.connect":
        REFUSED.append(("socket.connect", str(args[1])))
        raise PermissionError(f"kmeval independence: socket.connect refused: {args[1]!r}")

sys.addaudithook(hook)
sys.path[:0] = cfg["path"]
try:
    if cfg.get("probe"):
        exec(cfg["probe"], {})
        res = {"ok": True}
    else:
        from packbuilder.bundle import load_bundle
        res = {"ok": True, "counts": load_bundle(cfg["bundle"])}
except BaseException as exc:  # noqa: BLE001 - reported to the parent verbatim
    res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
res["refused"] = REFUSED
print("KMEVAL-INDEPENDENCE " + json.dumps(res))
"""

MODELEVAL_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = MODELEVAL_DIR.parent


def default_allowlist(bundle_copy: Path, output_dir: Path) -> list[str]:
    stdlib = {sysconfig.get_paths()[k] for k in ("stdlib", "platstdlib", "purelib", "platlib")}
    return sorted(
        {
            sys.prefix,  # the venv (site-packages); NOT sys.base_prefix (= /usr), only its stdlib dirs below
            *stdlib,
            str(MODELEVAL_DIR),
            str(REPO_DIR / "src"),
            str(REPO_DIR / "models"),
            str(bundle_copy),
            str(output_dir),
        }
    )


def run_isolated(
    *,
    bundle: Path | None,
    allow: Iterable[str],
    deny: Iterable[str] = ("/etc/km/env",),
    probe: str | None = None,
    python: str = sys.executable,
) -> dict[str, Any]:
    """Run the child under the audit hook with ``KM_DATABASE_URL`` (and every ``KM_*`` var) removed."""
    cfg = {
        "allow": list(allow),
        "deny": list(deny),
        "path": [str(MODELEVAL_DIR)],
        "bundle": str(bundle) if bundle else "",
        "probe": probe,
    }
    env = {k: v for k, v in os.environ.items() if not k.startswith("KM_") and k != "PYTHONPATH"}
    proc = subprocess.run(
        [python, "-I", "-c", _CHILD, json.dumps(cfg)],
        env=env,
        cwd=tempfile.gettempdir(),
        capture_output=True,
        text=True,
        timeout=3600,
    )
    for line in proc.stdout.splitlines():
        if line.startswith("KMEVAL-INDEPENDENCE "):
            return json.loads(line.split(" ", 1)[1])
    raise BundleError(f"independence child produced no verdict (rc {proc.returncode}): {proc.stderr[-2000:]}")


def independence_check(bundle_dir: Path, output_dir: Path) -> dict[str, Any]:
    """Copy the bundle to a fresh tmp dir and load + validate it there under the isolation hook."""
    with tempfile.TemporaryDirectory(prefix="kmeval-bundle-") as tmp:
        copy = Path(tmp) / Path(bundle_dir).name
        shutil.copytree(bundle_dir, copy)
        return run_isolated(bundle=copy, allow=default_allowlist(copy, Path(output_dir)))


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="build + independence-check the kmeval source bundle")
    ap.add_argument("--staging", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    sha = build_bundle(args.staging, args.out)
    final = args.out / f"source-bundle-{sha[:8]}"
    res = independence_check(final, args.out)
    print(
        json.dumps({"bundle_sha256": sha, "path": str(final), "independence": res}, indent=2, sort_keys=True)
    )
    return 0 if res.get("ok") and not res.get("refused") else 1


if __name__ == "__main__":
    sys.exit(main())
