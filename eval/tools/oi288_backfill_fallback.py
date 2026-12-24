#!/usr/bin/env python3
"""OI-288 backfill — put the severe-fallback record into `scan-manifest.json`.

Owner ruling S72 #1 (Option A) step 2: the renderer records WHICH pages fell back to
`_severe_fallback_pipeline` (`ManifestEntry.degrade_fallback_pages`, OI-175), but the
shipped 70-document `scan-manifest.json` was rendered in 2026-07, BEFORE that
bookkeeping landed (`c9662e5a`) — which is why the session-71 investigation had to
recover the fallback pages from page GEOMETRY instead of reading them. Future renders
carry the record on their own; this script backfills the existing rows so nothing has
to re-derive it.

What it writes, per affected document row:

- `degrade_fallback_pages`: the sorted page numbers, from
  `eval/reports/session-71/e6/investigations/flips.json`;
- `tier_applied`: `severe-fallback` when EVERY emitted page fell back, else `mixed`
  (the same rule `render_scan_sim.py` applies at render time);
- `degrade_fallback_provenance`: a block saying this was RECOVERED, not recorded — a
  reader must never mistake it for a render's own bookkeeping.

Deliberately NOT written: `degrade_retries_total`. The geometry replay cannot see how
many augraphy attempts failed, and a fabricated join key is worse than an absent one
(the same rule `backfill_hashes` follows).

The 4 `sp-s*` rows in `flips.json` are `eval/synthetic-run/render/` documents, not
corpus-prep scans; they have no `scan-manifest.json` row and are skipped (reported by
name).

After a backfill, an untouched row's absent `degrade_fallback_pages` means TWO different
things (round-1 review m10): for a non-severe row nothing could have fallen back at all,
and for a severe row the geometry replay recovered no fallback page. Neither is written
as `[]`, deliberately — `[]` is a render's own measurement ("I ran the fallback check and
no page took it") and this script has not made that measurement.

Idempotent: a row this script already wrote is left alone. A row carrying a DIFFERENT
`degrade_fallback_pages` that this script did not write is a REFUSAL — that would be a
real render record, and overwriting it with a recovery is exactly the silent
falsification this whole item is about.

    python eval/tools/oi288_backfill_fallback.py --dry-run
    python eval/tools/oi288_backfill_fallback.py --apply     # controller's call
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
FLIPS_JSON = REPO_ROOT / "eval" / "reports" / "session-71" / "e6" / "investigations" / "flips.json"
SCAN_MANIFEST = Path("/home/user/source/corpus-prep/scan-manifest.json")
SCAN_DIR_MARKER = "/corpus-prep/scan-converted/"

#: `render_scan_sim.SEVERE_FALLBACK_TIER` — kept as a literal so this script does not
#: importlib-load a module that defers augraphy imports; asserted equal in the tests.
SEVERE_FALLBACK_TIER = "severe-fallback"

PROVENANCE = {
    "recovered_by": "eval/tools/oi288_backfill_fallback.py",
    "recovered_from": "eval/reports/session-71/e6/investigations/flips.json",
    "method": (
        "page-geometry replay of the severe fallback pipeline (OI-288 investigation, "
        "session 71) — NOT this render's own bookkeeping, which pre-dates OI-175"
    ),
    "ruling": "owner S72 #1, Option A",
}


class BackfillError(RuntimeError):
    """A refusal: applying would overwrite or misdescribe an existing record."""


def load_json(path: Path | str) -> dict | list:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def fallback_pages_by_sha(flips: list[dict]) -> tuple[dict[str, list[int]], list[dict]]:
    """`output_sha256 -> sorted fallback pages` for the corpus-prep scans, plus the
    records that belong to no scan-manifest row (the `sp-s*` synthetic renders)."""
    by_sha: dict[str, set[int]] = {}
    skipped: list[dict] = []
    for rec in flips:
        path = str(rec.get("path") or "")
        sha = rec.get("sha256")
        if SCAN_DIR_MARKER not in path or not sha:
            skipped.append(rec)
            continue
        by_sha.setdefault(sha, set()).add(int(rec["page"]))
    return {sha: sorted(pages) for sha, pages in by_sha.items()}, skipped


def plan(manifest: dict, flips: list[dict]) -> dict:
    """Compute the change set. Pure: reads nothing, writes nothing."""
    by_sha, skipped = fallback_pages_by_sha(flips)
    docs = manifest.get("documents", [])
    index = {d.get("output_sha256"): d for d in docs if d.get("output_sha256")}

    changes: list[dict] = []
    unchanged: list[str] = []
    unmatched: list[str] = []
    conflicts: list[dict] = []

    for sha in sorted(by_sha):
        pages = by_sha[sha]
        entry = index.get(sha)
        if entry is None:
            unmatched.append(sha)
            continue
        name = entry["output_filename"]
        emitted = entry.get("pages_emitted")
        if pages and min(pages) < 1:
            raise BackfillError(
                f"{name}: fallback page {min(pages)} < 1 — page numbers are 1-based "
                "(render_scan_sim enumerates from 1); the flips table is malformed"
            )
        if emitted is not None and pages and max(pages) > emitted:
            raise BackfillError(
                f"{name}: fallback page {max(pages)} > pages_emitted {emitted} — the "
                "flips table and the manifest describe different renders"
            )
        tier_applied = SEVERE_FALLBACK_TIER if emitted == len(pages) else "mixed"
        existing = entry.get("degrade_fallback_pages")
        if existing is not None and list(existing) != pages:
            conflicts.append(
                {"output_filename": name, "existing": list(existing), "computed": pages}
            )
            continue
        if existing == pages and entry.get("tier_applied") == tier_applied:
            unchanged.append(name)
            continue
        changes.append(
            {
                "output_filename": name,
                "output_sha256": sha,
                "pages_emitted": emitted,
                "before": {
                    "tier_applied": entry.get("tier_applied"),
                    "degrade_fallback_pages": existing,
                },
                "after": {"tier_applied": tier_applied, "degrade_fallback_pages": pages},
            }
        )
    return {
        "changes": changes,
        "unchanged": unchanged,
        "unmatched_sha256": unmatched,
        "conflicts": conflicts,
        "skipped_records": skipped,
        "documents_in_manifest": len(docs),
        "fallback_documents": len(by_sha),
        "fallback_pages": sum(len(v) for v in by_sha.values()),
    }


def apply_plan(manifest: dict, plan_: dict) -> dict:
    """Return a NEW manifest with the planned changes applied."""
    if plan_["conflicts"]:
        raise BackfillError(
            "refusing to overwrite an existing fallback record: "
            + ", ".join(c["output_filename"] for c in plan_["conflicts"])
        )
    out = json.loads(json.dumps(manifest))  # deep copy; the manifest is plain JSON
    index = {d.get("output_sha256"): d for d in out.get("documents", [])}
    for change in plan_["changes"]:
        entry = index[change["output_sha256"]]
        entry["tier_applied"] = change["after"]["tier_applied"]
        entry["degrade_fallback_pages"] = list(change["after"]["degrade_fallback_pages"])
        entry["degrade_fallback_provenance"] = dict(PROVENANCE)
    return out


def write_manifest_atomic(path: Path, manifest: dict) -> None:
    """Temp sibling + parse-back + `os.replace` — `scan-manifest.json` lives in an
    unversioned directory, so a half-written file would be unrecoverable
    (`render_scan_sim._write_manifest`'s contract).

    `mkstemp` creates its file `0600` and `os.replace` carries that mode onto the
    target, so the existing file's permission bits are copied onto the temp fd first
    (round-1 review m1): the live manifest is `0664` and silently losing group/other
    read is a regression `_write_manifest` — a `write_text` under the umask — does not
    have."""
    path = Path(path)
    text = json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
    json.loads(text)
    mode = path.stat().st_mode & 0o7777 if path.exists() else None
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        if mode is not None:
            os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def render_diff(plan_: dict) -> str:
    lines = [
        f"documents in manifest: {plan_['documents_in_manifest']}",
        f"fallback documents: {plan_['fallback_documents']}  "
        f"fallback pages: {plan_['fallback_pages']}",
        f"records skipped (not corpus-prep scans): {len(plan_['skipped_records'])}",
        f"rows already correct: {len(plan_['unchanged'])}",
        f"rows to change: {len(plan_['changes'])}",
    ]
    for c in plan_["changes"]:
        lines.append(
            f"  {c['output_filename']} (pages_emitted={c['pages_emitted']})\n"
            f"    - tier_applied: {c['before']['tier_applied']!r} -> "
            f"{c['after']['tier_applied']!r}\n"
            f"    - degrade_fallback_pages: {c['before']['degrade_fallback_pages']!r} -> "
            f"{c['after']['degrade_fallback_pages']!r}"
        )
    for rec in plan_["skipped_records"]:
        lines.append(
            f"  SKIPPED {rec.get('basename')} p{rec.get('page')} ({rec.get('path')}) — "
            "no corpus-prep scan-manifest row"
        )
    for sha in plan_["unmatched_sha256"]:
        lines.append(f"  UNMATCHED sha256 (no manifest row): {sha}")
    for c in plan_["conflicts"]:
        lines.append(
            f"  CONFLICT {c['output_filename']}: existing {c['existing']!r} != "
            f"computed {c['computed']!r}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--manifest", type=Path, default=SCAN_MANIFEST)
    ap.add_argument("--flips", type=Path, default=FLIPS_JSON)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="print the diff, write nothing")
    mode.add_argument("--apply", action="store_true", help="write the manifest (atomically)")
    args = ap.parse_args(argv)

    manifest = load_json(args.manifest)
    flips = load_json(args.flips)
    assert isinstance(manifest, dict) and isinstance(flips, list)
    plan_ = plan(manifest, flips)
    print(render_diff(plan_))
    if plan_["conflicts"]:
        print("REFUSED: an existing fallback record differs from the recovered one")
        return 2
    if args.dry_run:
        print("dry run — nothing written")
        return 0
    if not plan_["changes"]:
        print("nothing to do")
        return 0
    write_manifest_atomic(args.manifest, apply_plan(manifest, plan_))
    print(f"applied {len(plan_['changes'])} row(s) -> {args.manifest}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
