#!/usr/bin/env python3
"""OI-629 Row 2 — render the two ARM scan halves (B = light, W = severe) of every pilot + test source, OFFLINE.

Through the renderer's OWN ``process_document`` (eval/tools/render_scan_sim.py — the renderer is NOT changed), per source and arm:
seed = the zh pack's (20260902), dpi = assign_dpi(<source stem>, seed), page cap 8, tier FORCED to the arm's tier, into the arm's
OWN fresh roots under corpus-prep: ``zh-oi629-<tier>-scans/<stem>.pdf`` and ``zh-oi629-<tier>-transcripts/<stem>/``, plus one
arm scan manifest ``zh-oi629-<tier>-scan-manifest.json`` in the renderer's manifest shape (build_pairs_zh reads it).

THE CONTRACT (asserted per source; any miss exits 1 and the run is not usable): the per-page augraphy seeds are identical across
arms (doc_seed(seed, stem, "augraphy:<page>") is keyed on the SOURCE stem); the per-page transcripts (the gold) are BYTE-identical
across arms; the two scan outputs are byte-distinct. REFUSES (exit 2) an existing arm root or scan manifest — fresh roots only,
never a clobber. No OCR, no DB, no model plane. Prints shas and counts only (no corpus text).

Run with the corpus-prep venv (augraphy lives there):
    /home/user/source/corpus-prep/.venv/bin/python eval/tools/oi629/render_arms.py [--corpus-prep DIR] [--sources a,b] [--dry-run]
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from oi629 import common as C  # noqa: E402

RENDERER = C.REPO / "eval" / "tools" / "render_scan_sim.py"


def load_renderer() -> ModuleType:
    spec = importlib.util.spec_from_file_location("render_scan_sim", RENDERER)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["render_scan_sim"] = mod
    spec.loader.exec_module(mod)
    return mod


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def contract(per_arm: dict[str, dict[str, Any]]) -> list[str]:
    """The cross-arm contract over one source's two arm records (pure; tests pin it)."""
    b, w = per_arm["B"], per_arm["W"]
    problems = []
    if b["seeds"] != w["seeds"]:
        problems.append("per-page augraphy seeds differ across arms")
    if b["transcript_shas"] != w["transcript_shas"]:
        problems.append("per-page transcripts (the gold) differ across arms")
    if b["entry"]["output_sha256"] == w["entry"]["output_sha256"]:
        problems.append("the two arm scans are byte-identical")
    if b["entry"]["pages_emitted"] != w["entry"]["pages_emitted"]:
        problems.append("the two arms emitted different page counts")
    for arm, tier in C.ARMS.items():
        if per_arm[arm]["entry"]["degradation_tier"] != tier:
            problems.append(
                f"arm {arm} was rendered at {per_arm[arm]['entry']['degradation_tier']}, not {tier}"
            )
    return problems


def manifest_doc(entries: list[dict[str, Any]], *, tier: str) -> dict[str, Any]:
    return {
        "seed": C.SEED,
        "page_cap": C.PAGE_CAP,
        "dpi_range": list(C.DPI_RANGE),
        "generated_by": "eval/tools/render_scan_sim.py process_document via eval/tools/oi629/render_arms.py",
        "oi629_arm_tier": tier,
        "generated_at": datetime.now(UTC).isoformat(),
        "documents": entries,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--corpus-prep", type=Path, default=C.CORPUS_PREP)
    ap.add_argument(
        "--sources", default=None, help="comma list (default: every pilot + test source)"
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="print the plan and the refusals only; render nothing",
    )
    ap.add_argument(
        "--no-netns",
        action="store_true",
        help="for a sandbox without user namespaces (lane tests only)",
    )
    a = ap.parse_args(argv)
    names = (
        [s for s in a.sources.split(",") if s] if a.sources else [*C.PILOT_SOURCES, *C.TEST_SOURCES]
    )
    prep: Path = a.corpus_prep
    roots = {
        arm: {
            "scans": prep / C.scans_rel(t),
            "transcripts": prep / C.transcripts_rel(t),
            "work": prep / f"{C.arm_root(t)}-work",
            "manifest": prep / C.scan_manifest_rel(t),
        }
        for arm, t in C.ARMS.items()
    }
    existing = [str(p) for r in roots.values() for p in r.values() if p.exists()]
    missing = [n for n in names if not (prep / "zh-sources" / n).is_file()]
    print(
        f"[render-arms] sources {len(names)} arms {C.ARMS} seed {C.SEED} page_cap {C.PAGE_CAP} corpus_prep {prep}"
    )
    if existing:
        print(f"REFUSED: arm root(s) already exist (fresh roots only): {existing}", file=sys.stderr)
        return 2
    if missing:
        print(f"REFUSED: source(s) missing under zh-sources: {missing}", file=sys.stderr)
        return 2
    if a.dry_run:
        for n in names:
            print(f"[render-arms] would render {n} ({C.split_of(n)}) x {list(C.ARMS.values())}")
        print("DRY RUN — nothing rendered")
        return 0
    rs = load_renderer()
    for r in roots.values():
        for key in ("scans", "transcripts", "work"):
            r[key].mkdir(parents=True)
    entries: dict[str, list[dict[str, Any]]] = {"B": [], "W": []}
    bad = 0
    for n in names:
        src = prep / "zh-sources" / n
        stem = src.stem
        dpi = rs.assign_dpi(stem, C.SEED)
        per_arm: dict[str, dict[str, Any]] = {}
        for arm, tier in C.ARMS.items():
            r = roots[arm]
            entry = rs.process_document(
                src,
                seed=C.SEED,
                tier=tier,
                dpi=dpi,
                page_cap=C.PAGE_CAP,
                output_dir=r["scans"],
                transcripts_dir=r["transcripts"],
                work_dir=r["work"],
                use_netns=not a.no_netns,
            ).to_dict()
            tdir = r["transcripts"] / stem
            pages = range(1, entry["pages_emitted"] + 1)
            per_arm[arm] = {
                "entry": entry,
                "transcript_shas": [_sha(tdir / f"{p}.txt") for p in pages],
                "seeds": [rs.doc_seed(C.SEED, stem, f"augraphy:{p}") for p in pages],
            }
            entries[arm].append(entry)
        problems = contract(per_arm)
        bad += bool(problems)
        print(
            f"[render-arms] {n} split {C.split_of(n)} pages {per_arm['B']['entry']['pages_emitted']} "
            f"B {per_arm['B']['entry']['output_sha256'][:12]} W {per_arm['W']['entry']['output_sha256'][:12]} "
            f"W fallback {per_arm['W']['entry']['degrade_fallback_pages']} contract {'OK' if not problems else problems}"
        )
    for arm, tier in C.ARMS.items():
        roots[arm]["manifest"].write_text(
            json.dumps(manifest_doc(entries[arm], tier=tier), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    print(
        f"[render-arms] contract failures {bad}; manifests {[str(r['manifest']) for r in roots.values()]}"
    )
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
