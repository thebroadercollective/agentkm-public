#!/usr/bin/env python3
"""OI-288 option B (W8-5 lane G) — install the regenerated renders at their manifest paths.

The CONTROLLER's act at the W8-5 promotion, not the lane's: the staged manifest
(`oi288_rekey.py`'s `manifest.rekeyed.json`) KEEPS every `path` — the OI-341 retrieval pack joins
its judgments by manifest path — so the new bytes must land at the old paths before
`km ingest manifest-check` can pass. The order the promotion runs:

  0. PROVENANCE, before ANY write (code-review r1 M1): the live manifest must still hash to the
     re-key report's `input_manifest_sha256`, each live bridge to its `input_bridge_sha256` AND
     re-deriving each staged bridge from the live one must reproduce the staged bytes, and every
     staged file must hash to the report's value. A writer between staging and promotion (lane U's
     1.2 merge, anything) is REFUSED — never silently reverted. Re-stage (re-run the re-key) instead;
  1. `oi288_install.py --record … --staged-dir …` (dry run) → `--apply`: per document, the target
     must still hash to the OLD sha and the staged PDF to the NEW one; the staged page PNG count must
     equal the bridge row's `pages_emitted`; the old PDF and its page PNGs are COPIED into
     `--archive` (never deleted, never overwritten); then the staged PDF and pages are copied over.
     Four documents (the bucket-A carryovers) have no `page_images` and no page dir at the target:
     the install CREATES `scan-pages/<stem>/` for them (logged `created-dir`); their bridge rows keep
     no `page_images` key — harmless, recorded;
  2. the staged bridges and the staged manifest replace the live ones (each backed up beside itself);
  3. `km ingest manifest-check` rc 0.

NOT idempotent as a whole: the PDF phase is (a target already carrying the NEW sha is
`already-installed`), but after a full `--apply` the live manifest no longer carries the OLD shas, so
a second run REFUSES at the provenance check / `plan_from` — by design, nothing is ever swapped twice.

    python eval/tools/oi288_install.py --record <regen-record.json> --staged-dir <run root> \
        --archive <dir> [--apply]
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("oi288_rekey", REPO / "eval/tools/oi288_rekey.py")
if _spec is None or _spec.loader is None:  # pragma: no cover
    raise SystemExit("cannot load eval/tools/oi288_rekey.py")
rk = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("oi288_rekey", rk)
_spec.loader.exec_module(rk)
LIVE_MANIFEST = REPO / "eval/real/corpus/manifest.json"
BRIDGES = {
    "corpus-prep": Path("/home/user/source/corpus-prep/scan-manifest.json"),
    "synthetic-run": Path("/home/user/source/agentkm/eval/synthetic-run/render/scan-manifest.json"),
}


class InstallError(RuntimeError):
    """A refusal."""


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def plan_from(record: dict, manifest: dict, bridge_rows: dict[str, dict]) -> list[dict]:
    """One install step per regenerated document; the target is the manifest row's `path`."""
    by_sha = {r["sha256"]: r for r in manifest["files"]}
    plan = []
    for d in record["documents"]:
        old = d["old_sha256"]
        if old not in by_sha:
            raise InstallError(f"{old[:12]} is not a row of the live manifest (already re-keyed?)")
        br = bridge_rows[old]
        stem = Path(d["output_filename"]).stem
        pages_rel = (
            Path(br["page_images"][0]).parent
            if br.get("page_images")
            else Path("scan-pages") / stem
        )
        plan.append(
            {
                "target": by_sha[old]["path"],
                "old_sha256": old,
                "staged_pdf": d["staged_pdf"],
                "new_sha256": d["new_sha256"],
                "pages_target": str(Path(br["_root"]) / pages_rel),
                "pages_staged": str(Path(d["shard"]) / "pages" / stem),
                "pages_expected": br.get("pages_emitted"),
            }
        )
    return plan


def _archive(src: Path, archive: Path, apply: bool) -> Path:
    dest = archive / src.resolve().relative_to("/")
    if dest.exists():
        raise InstallError(f"archive copy already exists, refusing to overwrite: {dest}")
    if apply:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
    return dest


def install(plan: list[dict], archive: Path, *, apply: bool) -> list[dict]:
    """Check every step first (no partial installs), then archive + copy."""
    log: list[dict] = []
    todo = []
    for step in plan:
        target, staged = Path(step["target"]), Path(step["staged_pdf"])
        if sha256_file(staged) != step["new_sha256"]:
            raise InstallError(f"staged {staged} does not hash to the NEW sha")
        have = sha256_file(target) if target.exists() else None
        if have == step["new_sha256"]:
            log.append({"kind": "pdf", "target": str(target), "action": "already-installed"})
            continue
        if have != step["old_sha256"]:
            raise InstallError(f"{target} hashes to {have}, neither the OLD nor the NEW sha")
        n_png = len(list(Path(step["pages_staged"]).glob("*.png")))
        expected = step.get("pages_expected")
        if expected is not None and n_png != expected:
            raise InstallError(
                f"{step['pages_staged']}: {n_png} staged page PNGs, expected {expected} (pages_emitted)"
            )
        todo.append(step)
    for step in todo:
        target = Path(step["target"])
        a = _archive(target, archive, apply)
        if apply:
            shutil.copy2(step["staged_pdf"], target)
            if sha256_file(target) != step["new_sha256"]:
                raise InstallError(f"post-copy sha mismatch at {target}")
        log.append(
            {"kind": "pdf", "target": str(target), "action": "installed", "archived_to": str(a)}
        )
        pt, ps = Path(step["pages_target"]), Path(step["pages_staged"])
        if not pt.exists():
            log.append({"kind": "page-dir", "target": str(pt), "action": "created-dir"})
        for png in sorted(ps.glob("*.png")):
            dest = pt / png.name
            a2 = _archive(dest, archive, apply) if dest.exists() else None
            if apply:
                pt.mkdir(parents=True, exist_ok=True)
                shutil.copy2(png, dest)
            log.append(
                {
                    "kind": "page",
                    "target": str(dest),
                    "action": "installed",
                    "archived_to": str(a2) if a2 else None,
                }
            )
    return log


def _sha(p: Path) -> str:
    return sha256_file(p)


def check_swap_provenance(
    staged_dir: Path,
    manifest: Path,
    bridges: dict[str, Path],
    resha: dict[str, str],
    entries: dict[str, dict],
) -> dict:
    """REFUSE unless every live file the swap replaces is still the one the staging read."""
    report = json.loads((staged_dir / "rekey-report.json").read_text(encoding="utf-8"))
    live = manifest.resolve()
    if _sha(live) != report["input_manifest_sha256"]:
        raise InstallError(
            f"the live manifest {live} hashes to {_sha(live)[:12]}…, not the staged input "
            f"{report['input_manifest_sha256'][:12]}… — a writer touched it after staging; re-stage"
        )
    if _sha(staged_dir / "manifest.rekeyed.json") != report["staged_manifest_sha256"]:
        raise InstallError("the staged manifest does not hash to the re-key report's value")
    recorded = report.get("input_bridge_sha256") or {}
    staged_sha = report.get("staged_bridge_sha256") or {}
    for name, path in bridges.items():
        staged = staged_dir / f"bridge-{name}.rekeyed.json"
        if name not in recorded:
            raise InstallError(f"the re-key report records no input sha for bridge {name!r}")
        if _sha(path.resolve()) != recorded[name]:
            raise InstallError(f"bridge {name} moved after staging ({path}); re-stage")
        if staged_sha.get(name) and _sha(staged) != staged_sha[name]:
            raise InstallError(f"staged bridge {name} does not hash to the re-key report's value")
        text, _ = rk.rekey_bridge(path.resolve(), resha, entries)
        if text != staged.read_text(encoding="utf-8"):
            raise InstallError(
                f"re-deriving bridge {name} from the live file does not reproduce the staged bytes"
            )
    return report


def swap(
    staged_dir: Path, manifest: Path, bridges: dict[str, Path], *, apply: bool, stamp: str
) -> list[dict]:
    log = []
    pairs = [(staged_dir / f"bridge-{k}.rekeyed.json", p) for k, p in bridges.items()]
    pairs.append((staged_dir / "manifest.rekeyed.json", manifest))
    for src, dest0 in pairs:
        dest = dest0.resolve()  # a worktree's manifest is a symlink to the live one
        if not src.exists():
            raise InstallError(f"staged file missing: {src}")
        backup = dest.with_name(f"{dest.name}.pre-oi288-rekey-{stamp}")
        log.append({"kind": "swap", "target": str(dest), "from": str(src), "backup": str(backup)})
        if apply:
            shutil.copy2(dest, backup)
            shutil.copy2(src, dest)
    return log


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--record", type=Path, required=True)
    ap.add_argument("--staged-dir", type=Path, required=True, help="oi288_rekey.py's --out-dir")
    ap.add_argument("--archive", type=Path, required=True)
    ap.add_argument("--manifest", type=Path, default=LIVE_MANIFEST)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    record = json.loads(args.record.read_text(encoding="utf-8"))
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    bridge_rows: dict[str, dict] = {}
    for p in BRIDGES.values():
        for e in json.loads(p.read_text(encoding="utf-8"))["documents"]:
            bridge_rows[e.get("output_sha256")] = {**e, "_root": str(p.parent)}
    plan = plan_from(record, manifest, bridge_rows)
    resha = {d["old_sha256"]: d["new_sha256"] for d in record["documents"]}
    entries = {
        d["old_sha256"]: {
            "tier_applied": d["tier_applied"],
            "degrade_fallback_pages": d["degrade_fallback_pages"],
            "degrade_retries_total": d["degrade_retries_total"],
        }
        for d in record["documents"]
    }
    # provenance BEFORE any write: a refusal here leaves every live file untouched
    check_swap_provenance(args.staged_dir, args.manifest, BRIDGES, resha, entries)
    log = install(plan, args.archive, apply=args.apply)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    log += swap(args.staged_dir, args.manifest, BRIDGES, apply=args.apply, stamp=stamp)
    for e in log:
        print(json.dumps(e))
    print(("APPLIED" if args.apply else "DRY RUN — nothing written") + f": {len(log)} actions")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except InstallError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        sys.exit(2)
