#!/usr/bin/env python3
"""OI-288 / E-smoke §D1 step 0 — put the OI-175 applied-tier record into the PROMOTED
run manifest, in place, keyed by sha256.

Why this exists instead of a rebuild
------------------------------------
The E-smoke plan's §D1 step 0 said "re-run `build_run_manifest.py` and promote" so that
the bucket-C rows carry `tier_applied` + `degrade_fallback_pages` (the S72 backfill,
`eval/tools/oi288_backfill_fallback.py`, wrote them only into the corpus-prep BRIDGE
`scan-manifest.json`). The session-77 pre-execution review (blocker B1) demonstrated by
dry-run that the rebuild is IMPOSSIBLE at HEAD: `build_run_manifest.load_bucket_a()`
reads the live 669-row manifest and stamps every row `bucket="A"`, and the builder has no
loader for buckets F / T4 / L at all (they were merged by other tools). The owner ruled
route (a): a targeted, sha-keyed, in-place backfill. This script is it.

What it writes
--------------
For every manifest row whose `sha256` equals a bridge document's `output_sha256` where
that bridge document carries `tier_applied` and/or `degrade_fallback_pages`, the two keys
are copied into the row's **`scan_params`** — the same place, with the same names, that
`build_run_manifest.load_bucket_c()` writes them from the same source
(`build_run_manifest.py`, the `# OI-175 fallback record, carried through from
scan-manifest.json` block) and that `add_scan_manifest_rows.py` writes them into for
bucket D. A rebuild, were one possible, would land these keys in exactly these slots.

`degrade_fallback_provenance` is copied too when the bridge row carries it (it does: the
S72 record is RECOVERED from page geometry, not a render's own bookkeeping, and a reader
of the promoted manifest must not mistake one for the other). That key is ADDITIVE — the
builder does not emit it — so `--no-provenance` drops it for strict builder parity.

Safety properties (the ones under test)
---------------------------------------
* **sha256 join ONLY.** Never a basename: the e-smoke plan's §E rule 6 forbids it and
  the corpus carries same-named scan/digital pairs.
* **Byte-identical untouched rows.** The manifest was written by
  `build_run_manifest.promote()` as `json.dumps(data, indent=1, ensure_ascii=False)+"\\n"`.
  This script asserts, before planning, that re-serialising the parsed file reproduces
  the original bytes EXACTLY, and asserts after planning that reverting the planned
  changes reproduces them again — so the only bytes that can move are the ones named in
  the diff.
* **Refuses to overwrite a real record.** A row already carrying a DIFFERENT non-null
  value for either key is a conflict, not an update.
* **Refuses a row with no `scan_params`.** A manifest row without a `scan_params` object
  is not a scan row; writing scan bookkeeping onto it would be a fabrication.
* **`--expect-rows`.** A matched-row count other than the pre-registered number (the plan
  says 15) is a refusal in **BOTH** modes — exit 3 on the dry run exactly as on `--apply`,
  so a `set -e` runline or an `&&` chain cannot sail past §D1 step 0 act 1's STOP (Fable
  round 1, M1).
* **A pre-backfill copy of the authority file.** `--apply` copies the CURRENT bytes to
  `manifest.json.pre-backfill-<UTC stamp>` beside the manifest before the atomic rename,
  and prints the path — `promote()`'s own `pre-promote-<stamp>` convention. The manifest is
  gitignored, the staging `manifest-run.json` is NOT equal to it, and no `--revert` exists,
  so without this copy the pre-backfill bytes would exist nowhere (Fable round 1, M2).
* **Duplicate join keys refused on BOTH sides.** A repeated `output_sha256` in the bridge
  and a repeated `sha256` in the manifest are each a refusal: the join key must be unique
  or `matched` is a lie (Fable round 1, m2).
* **A null is never written.** A bridge key whose value is `null` carries no record and is
  skipped, so this script only ever ADDS a real value. **Absent and `null` are equivalent
  to every reader** — `build_run_manifest.load_bucket_c()` and `add_scan_manifest_rows.py`
  both read these through `.get()`, and the builder's own comment defines `None` as "render
  pre-dates the bookkeeping" — so the scan rows this script does not match keep the keys
  ABSENT rather than gaining explicit nulls. Byte identity of the untouched rows is the
  owner's stated property and outranks cosmetic uniformity (Fable round 1, m4).
* **Dry-run by default**, atomic (`mkstemp` + `os.replace`) on `--apply`, printing the
  old and new file sha256 in both modes.

    python eval/tools/backfill_manifest_scan_keys.py --expect-rows 15       # dry run
    python eval/tools/backfill_manifest_scan_keys.py --apply --expect-rows 15
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFEST = REPO_ROOT / "eval" / "real" / "corpus" / "manifest.json"
BRIDGE = Path("/home/user/source/corpus-prep/scan-manifest.json")

#: The keys this script carries from a bridge document into `row["scan_params"]`.
#: The first two are `build_run_manifest.load_bucket_c()`'s own names; the third is
#: additive (see the module docstring) and suppressed by `--no-provenance`.
CARRIED_KEYS = ("tier_applied", "degrade_fallback_pages")
PROVENANCE_KEY = "degrade_fallback_provenance"

#: The exact serialisation `build_run_manifest.promote()` uses. Asserted against the
#: real file on every run; a mismatch aborts before anything is planned.
_INDENT = 1


class BackfillError(RuntimeError):
    """A refusal. Applying under this condition would corrupt or misdescribe the
    `source_type` authority, so every one of these is fail-loud."""


def serialise(manifest: dict) -> str:
    """Reproduce `build_run_manifest.promote()`'s writer byte for byte."""
    return json.dumps(manifest, indent=_INDENT, ensure_ascii=False) + "\n"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_manifest(path: Path) -> tuple[dict, str]:
    """Return `(parsed, raw_text)` and PIN the round-trip: if re-serialising the parsed
    document does not reproduce the file, this script cannot promise byte-identical
    untouched rows and must not run."""
    raw = Path(path).read_text(encoding="utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("files"), list):
        raise BackfillError(f"{path}: not a run manifest (no `files` list)")
    if serialise(data) != raw:
        raise BackfillError(
            f"{path}: does not round-trip through "
            f"json.dumps(indent={_INDENT}, ensure_ascii=False) — the file was not "
            "written by build_run_manifest.promote(); refusing to rewrite it, because "
            "untouched rows could not be kept byte-identical"
        )
    return data, raw


def bridge_index(bridge: dict) -> dict[str, dict]:
    """`output_sha256 -> bridge document`, for the documents that actually CARRY the
    OI-175 record. A bridge row without either key knows nothing and is not a source."""
    docs = bridge.get("documents")
    if not isinstance(docs, list):
        raise BackfillError("bridge: not a scan manifest (no `documents` list)")
    index: dict[str, dict] = {}
    for d in docs:
        sha = d.get("output_sha256")
        if not sha:
            continue
        if any(k in d for k in CARRIED_KEYS):
            if sha in index:
                raise BackfillError(
                    f"bridge: duplicate output_sha256 {sha} carrying the OI-175 record — "
                    "the join key is not unique, refusing"
                )
            index[sha] = d
    return index


def plan(manifest: dict, bridge: dict, *, provenance: bool = True) -> dict[str, Any]:
    """Compute the change set. Pure — reads nothing, writes nothing."""
    src = bridge_index(bridge)
    rows = manifest["files"]

    # m2: the manifest side of the join key must be unique too — the bridge side already
    # refuses duplicates, and two manifest rows sharing a sha would both be written while
    # `matched` double-counted them against `--expect-rows`.
    seen: dict[str, int] = {}
    for pos, row in enumerate(rows):
        sha = row.get("sha256")
        if not sha:
            continue
        if sha in seen:
            raise BackfillError(
                f"manifest: duplicate sha256 {sha} (rows {seen[sha]} and {pos}) — the join "
                "key is not unique, refusing"
            )
        seen[sha] = pos

    changes: list[dict] = []
    unchanged: list[dict] = []
    conflicts: list[dict] = []
    no_scan_params: list[dict] = []
    matched = 0

    for pos, row in enumerate(rows):
        sha = row.get("sha256")
        doc = src.get(sha) if sha else None
        if doc is None:
            continue
        matched += 1
        keys = list(CARRIED_KEYS) + ([PROVENANCE_KEY] if provenance else [])
        # m4: a null bridge value carries no record — skip it, never write an explicit null.
        after = {k: doc[k] for k in keys if doc.get(k) is not None}
        sp = row.get("scan_params")
        if not isinstance(sp, dict):
            no_scan_params.append(
                {"sha256": sha, "path": row.get("path"), "bucket": row.get("bucket")}
            )
            continue
        before = {k: sp.get(k) for k in after}
        bad = {
            k: (before[k], after[k])
            for k in after
            if before[k] is not None and before[k] != after[k]
        }
        if bad:
            conflicts.append(
                {
                    "sha256": sha,
                    "path": row.get("path"),
                    "bucket": row.get("bucket"),
                    "keys": bad,
                }
            )
            continue
        entry = {
            "index": pos,
            "sha256": sha,
            "path": row.get("path"),
            "bucket": row.get("bucket"),
            "before": before,
            "after": after,
        }
        (unchanged if before == after else changes).append(entry)

    return {
        "manifest_rows": len(rows),
        "bridge_sources": len(src),
        "matched": matched,
        "changes": changes,
        "unchanged": unchanged,
        "conflicts": conflicts,
        "no_scan_params": no_scan_params,
        "unmatched_sources": sorted(
            sha for sha in src if not any(r.get("sha256") == sha for r in rows)
        ),
    }


def apply_plan(manifest: dict, plan_: dict) -> dict:
    """Return a NEW manifest with the planned changes applied. Refuses on any conflict
    or `scan_params`-less match."""
    if plan_["conflicts"]:
        raise BackfillError(
            "refusing to overwrite an existing record on: "
            + ", ".join(str(c["path"]) for c in plan_["conflicts"])
        )
    if plan_["no_scan_params"]:
        raise BackfillError(
            "matched row(s) carry no `scan_params` object — not scan rows, refusing: "
            + ", ".join(str(c["path"]) for c in plan_["no_scan_params"])
        )
    out = json.loads(json.dumps(manifest))  # deep copy; the manifest is plain JSON
    for change in plan_["changes"]:
        sp = out["files"][change["index"]]["scan_params"]
        for key, value in change["after"].items():
            sp[key] = json.loads(json.dumps(value))
    return out


def verify_untouched_byte_identical(original_raw: str, updated: dict, plan_: dict) -> None:
    """Revert exactly the planned rows in `updated` and require the result to be the
    ORIGINAL bytes. This is what pins "every other byte of every other row identical" —
    a key-ordering or escaping surprise anywhere else in the file fails here."""
    reverted = json.loads(json.dumps(updated))
    for change in plan_["changes"]:
        sp = reverted["files"][change["index"]]["scan_params"]
        for key, value in change["before"].items():
            if value is None:
                sp.pop(key, None)
            else:
                sp[key] = value
    if serialise(reverted) != original_raw:
        raise BackfillError(
            "untouched-rows check FAILED: reverting the planned changes did not "
            "reproduce the original bytes — refusing to write"
        )


def backup_path(path: Path, *, now: datetime | None = None) -> Path:
    """`<name>.pre-backfill-<UTC stamp>`, mirroring `promote()`'s `pre-promote-<stamp>`."""
    path = Path(path)
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    return path.with_name(path.name + f".pre-backfill-{stamp}")


def write_atomic(path: Path, text: str) -> Path | None:
    """Pre-backfill sibling copy, then temp sibling + parse-back + `os.replace`, preserving
    the existing mode bits (`mkstemp` creates 0600 and `os.replace` carries that onto the
    target). Returns the backup's path, or None if there was no file to copy.

    The backup is M2 of the Fable round-1 review: the manifest is gitignored, the staging
    `manifest-run.json` is not equal to it and no `--revert` exists, so without this copy
    the pre-backfill bytes would exist nowhere after the rename."""
    path = Path(path)
    json.loads(text)
    backup: Path | None = None
    if path.exists():
        backup = backup_path(path)
        shutil.copy2(path, backup)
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
    return backup


def render(plan_: dict, *, old_sha: str, new_sha: str, manifest: Path, bridge: Path) -> str:
    lines = [
        f"manifest: {manifest}",
        f"bridge:   {bridge}",
        "",
        f"manifest rows:                  {plan_['manifest_rows']}",
        f"bridge documents carrying keys: {plan_['bridge_sources']}",
        f"rows matched by sha256:         {plan_['matched']}",
        f"rows to change:                 {len(plan_['changes'])}",
        f"rows already correct:           {len(plan_['unchanged'])}",
        f"rows untouched:                 {plan_['manifest_rows'] - len(plan_['changes'])}",
        "",
    ]
    if plan_["changes"] or plan_["unchanged"]:
        lines += [
            "| sha256 (12) | basename | bucket | key | old | new |",
            "|---|---|---|---|---|---|",
        ]
        for c in plan_["changes"] + plan_["unchanged"]:
            name = Path(str(c["path"] or "")).name
            for key in c["after"]:
                old = json.dumps(c["before"][key], ensure_ascii=False)
                new = json.dumps(c["after"][key], ensure_ascii=False)
                lines.append(
                    f"| `{c['sha256'][:12]}` | `{name}` | {c['bucket']} | {key} | {old} | {new} |"
                )
        lines.append("")
    for c in plan_["no_scan_params"]:
        lines.append(f"NO scan_params (refusal): {c['sha256'][:12]} {c['path']}")
    for c in plan_["conflicts"]:
        lines.append(f"CONFLICT (refusal): {c['sha256'][:12]} {c['path']} {c['keys']}")
    for sha in plan_["unmatched_sources"]:
        lines.append(f"bridge source with no manifest row: {sha[:12]}")
    lines += ["", f"file sha256 old: {old_sha}", f"file sha256 new: {new_sha}"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--manifest", type=Path, default=MANIFEST)
    ap.add_argument("--bridge", type=Path, default=BRIDGE)
    ap.add_argument(
        "--expect-rows",
        type=int,
        default=None,
        help="pre-registered matched-row count; ANY other count exits 3 — dry run included",
    )
    ap.add_argument(
        "--no-provenance",
        action="store_true",
        help=f"do not carry `{PROVENANCE_KEY}` (strict build_run_manifest parity)",
    )
    ap.add_argument(
        "--apply",
        action="store_true",
        help="write the manifest in place (atomic); DRY RUN without it",
    )
    args = ap.parse_args(argv)

    try:
        manifest, raw = load_manifest(args.manifest)
        bridge = json.loads(Path(args.bridge).read_text(encoding="utf-8"))
        plan_ = plan(manifest, bridge, provenance=not args.no_provenance)
        updated = apply_plan(manifest, plan_)
        verify_untouched_byte_identical(raw, updated, plan_)
    except BackfillError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    new_text = serialise(updated)
    old_sha, new_sha = sha256_text(raw), sha256_text(new_text)
    print(
        render(plan_, old_sha=old_sha, new_sha=new_sha, manifest=args.manifest, bridge=args.bridge)
    )

    if args.expect_rows is not None and plan_["matched"] != args.expect_rows:
        # M1: the plan's act-1 STOP must be an EXIT CODE in both modes. A dry run that
        # returned 0 here let a `set -e` runline or an `&&` chain sail straight past it.
        print(
            f"\nEXPECT-ROWS MISMATCH: matched {plan_['matched']}, expected {args.expect_rows}",
            file=sys.stderr,
        )
        print("REFUSED: not writing.", file=sys.stderr)
        return 3
    if not args.apply:
        print("\nDRY RUN — nothing written. Re-run with --apply to write.")
        return 0
    backup = write_atomic(args.manifest, new_text)
    print(f"\nAPPLIED — wrote {args.manifest}\n  old sha256 {old_sha}\n  new sha256 {new_sha}")
    if backup is not None:
        print(f"  pre-backfill copy of the ORIGINAL bytes: {backup}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
