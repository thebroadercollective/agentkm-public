#!/usr/bin/env python3
"""The fact_match calibration DOORS (Fable r2 on lane TRACKB, session 136: MAJOR-1 + MINOR-A) — non-model mechanisms for
two PREREG rules that used to live in text only.

MODULE PIN  check_module_pin(pin, manifest=None): a pin file (eval/packs/fact-match/module-pin-<revision>.json,
            {"revision": ..., "files": {repo-relative path: sha256}}) names the instrument files a revision's §1 pins.
            REFUSES (CalibError) when any pinned file's sha256 at the RUNNING checkout differs, and — given a pack's
            draw-manifest.json — when its "module_sha" omits a pinned file or records a different sha256 (a pack drawn
            at another instrument). Used by draw.py --g-pack (--module-pin) and read_calibration.py (--module-pin), and
            as a CLI for any other runline (the C1 draw of revision 2.1: run it BEFORE draw.py --c1-pack).
MIN BAR     check_min_bar(ceiling, min_bar): REFUSES when the ceiling's POOLED bar value (every "POP:*" entry's
            bar_value_b1_b2) is below min_bar — PREREG r3 §5 reads ONLY the bar-0.90 branch (a < 0.95 -> NO READING),
            so read_calibration.py --min-bar 0.90 makes that a refusal before the held-out ledger is consumed.

CLI:  python pins.py --module-pin <pin.json> [--manifest <draw-manifest.json>]   (exit 0 ok, 2 refused)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fact_match_c0 import calib as c

REPO = Path(__file__).resolve().parents[3]


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load_pin(pin: Path) -> dict[str, str]:
    d = json.loads(Path(pin).read_text(encoding="utf-8"))
    files = d.get("files")
    if not isinstance(files, dict) or not files:
        raise c.CalibError(f"{pin}: no 'files' table")
    return {str(k): str(v) for k, v in files.items()}


def check_module_pin(
    pin: Path, manifest: Path | None = None, *, root: Path = REPO
) -> dict[str, str]:
    files = load_pin(pin)
    for rel, want in sorted(files.items()):
        f = root / rel
        if not f.is_file():
            raise c.CalibError(f"module pin {pin}: {rel} does not exist at the running checkout")
        got = _sha(f)
        if got != want:
            raise c.CalibError(f"module pin {pin}: {rel} sha256 {got} != pinned {want}")
    if manifest is not None:
        ms = json.loads(Path(manifest).read_text(encoding="utf-8")).get("module_sha") or {}
        for rel, want in sorted(files.items()):
            if rel not in ms:
                raise c.CalibError(f"draw-manifest {manifest} does not record {rel} (module_sha)")
            if ms[rel] != want:
                raise c.CalibError(
                    f"draw-manifest {manifest}: {rel} sha256 {ms[rel]} != pinned {want}"
                )
    return files


def check_min_bar(ceiling: dict[str, Any], min_bar: float) -> None:
    pooled = {k: v for k, v in (ceiling.get("cells") or {}).items() if str(k).startswith("POP:")}
    if not pooled:
        raise c.CalibError("min-bar: the ceiling has no pooled POP:* entry")
    for k, v in sorted(pooled.items()):
        bar = float(v["bar_value_b1_b2"])
        if bar < min_bar:
            raise c.CalibError(
                f"min-bar: {k} bar_value_b1_b2 {bar} is below {min_bar} — the PREREG reads no verdict below it "
                "(NO READING: labeller agreement below the decisive bar)"
            )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--module-pin", type=Path, required=True)
    ap.add_argument("--manifest", type=Path, default=None)
    a = ap.parse_args(argv)
    try:
        files = check_module_pin(a.module_pin, a.manifest)
    except c.CalibError as e:
        print(f"PIN REFUSED: {e}")
        return 2
    print(
        f"PIN OK {a.module_pin.name} files {len(files)} manifest {'checked' if a.manifest else 'not given'}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
