#!/usr/bin/env python3
"""OI-629 Row 2 — build the SIBLING registry ``eval/real/gold/ocr-differential-zh-oi629`` from the two arm renders.

A JOIN, not a transcription (build_pairs_zh's own words): build_pairs_zh.build() runs ONCE PER ARM with that arm's scan manifest,
scan root and transcript root (the arms share stems, so they never share a transcript root — PLAN F7), and the two pair sets are
merged with an ``arm`` ("B" light / "W" severe) and a ``split`` ("pilot" / "test") field per pair. The pair_id rule, the
thin-page rule (< 50 whitespace-collapsed chars) and the content_hash rule are build_pairs_zh's, unchanged, so the pinned scorer
(score_ocr_differential.load_suite) reads this suite and recomputes its hash. The frozen zh pack is not touched.

``in_corpus_manifest`` is read from ``--census-manifest`` (default: the LIVE promoted manifest). Before the S129Z promotion the
lane builds against the STAGED manifest whose rows are the ones the promotion will add; after it, ``--check`` against the live
manifest must reproduce the committed bytes (the post-promotion check in the live sequence).

    python eval/tools/oi629/build_registry.py [--census-manifest PATH] [--out DIR] [--check] [--force]
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from oi629 import common as C  # noqa: E402

BUILDER = C.REPO / "eval" / "real" / "gold" / "ocr-differential-zh" / "build_pairs_zh.py"
LIVE_MANIFEST = C.REPO / "eval" / "real" / "corpus" / "manifest.json"
SUITE_NAME = "ocr-differential-zh-oi629"
SUITE_VERSION = "1.0.0-real-differential-zh-oi629-arms"
CREATED = "2026-10-12"


def load_builder() -> ModuleType:
    spec = importlib.util.spec_from_file_location("build_pairs_zh_oi629", BUILDER)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["build_pairs_zh_oi629"] = mod
    spec.loader.exec_module(mod)
    return mod


def dumps(doc: dict[str, Any]) -> str:
    return json.dumps(doc, indent=2, ensure_ascii=False, sort_keys=False) + "\n"


def merge(
    arm_docs: dict[str, tuple[dict[str, Any], dict[str, Any]]], *, live_manifest: Path
) -> tuple[dict, dict]:
    """Merge the per-arm (pairs_doc, dispositions_doc) into one suite (pure; tests pin it)."""
    pairs: list[dict[str, Any]] = []
    disps: list[dict[str, Any]] = []
    sources: dict[str, Any] = {}
    for arm, (pdoc, ddoc) in sorted(arm_docs.items()):
        for p in pdoc["pairs"]:
            q = dict(p)
            q["arm"] = arm
            q["arm_tier"] = C.ARMS[arm]
            q["split"] = C.split_of(Path(q["digital"]["raw_path"]).name)
            pairs.append(q)
        disps.extend(ddoc["dispositions"])
        # build_pairs_zh records the census path it read (a lane-local staging file): pin the LIVE path instead, so --check
        # reproduces the committed bytes whichever census file it is run against
        sources[arm] = {**pdoc["sources"], "corpus_manifest": str(live_manifest)}
    pairs.sort(key=lambda p: p["pair_id"])
    disps.sort(key=lambda d: (d["pair_id"], d["class"]))
    ids = [p["pair_id"] for p in pairs]
    if len(ids) != len(set(ids)):
        raise SystemExit("REFUSED: duplicate pair_id across arms")
    scorable = [p for p in pairs if not p["excluded"]]
    counts = {
        "pairs_total": len(pairs),
        "pairs_scorable": len(scorable),
        "pairs_by_arm": {a: sum(1 for p in pairs if p["arm"] == a) for a in sorted(arm_docs)},
        "pairs_by_split": {s: sum(1 for p in pairs if p["split"] == s) for s in C.SPLITS},
        "transcript_pages_scorable": sum(p["scorable_transcript_pages"] for p in scorable),
        "thin_pages_excluded": sum(len(p["thin_pages"]) for p in scorable),
        "cer_pages_after_thin_cut": sum(
            p["scorable_transcript_pages_after_thin_cut"] for p in scorable
        ),
        "thin_threshold_gold_chars": C.THIN_UNDER,
    }
    pairs_doc = {
        "suite": SUITE_NAME,
        "version": SUITE_VERSION,
        "provenance": "real",
        "trust_level": "T2",
        "stratum": "differential",
        "generated_by": "eval/tools/oi629/build_registry.py (build_pairs_zh.build per arm)",
        "sibling_of": "eval/real/gold/ocr-differential-zh",
        "report_only": True,
        "purpose": (
            "OI-629 (d): the SAME pages rendered at the shipped light tier (arm B) and the shipped severe tier (arm W); read by "
            "eval/tools/oi629/read.py (R1, PLAN.txt r3 section 2). Never a quality gate (D-IMPL-278)."
        ),
        "arms": C.ARMS,
        "splits": {s: list(v) for s, v in C.SPLITS.items()},
        "sources": {"corpus_manifest": str(live_manifest), "per_arm": sources},
        "join_keys": {
            "pair_id": "build_pairs_zh's rule: sha256('ocr-differential\\x1f<digital sha256>\\x1f<scan sha256>')",
            "arms": "arm B and arm W pages are joined on (digital.sha256, page) — never on slug or basename",
        },
        "counts": counts,
        "pairs": pairs,
    }
    disp_doc = {
        "purpose": "Everything the OI-629 arm suite leaves out of its denominators (build_pairs_zh's classes, per arm).",
        "generated_by": "eval/tools/oi629/build_registry.py",
        "dispositions": disps,
    }
    return pairs_doc, disp_doc


def suite_manifest(pairs_doc: dict[str, Any], disp_doc: dict[str, Any]) -> dict[str, Any]:
    payloads = {
        "dispositions.json": dumps(disp_doc).encode(),
        "pairs.json": dumps(pairs_doc).encode(),
    }
    lines = [f"{hashlib.sha256(payloads[n]).hexdigest()}  {n}" for n in sorted(payloads)]
    return {
        "suite": SUITE_NAME,
        "version": SUITE_VERSION,
        "provenance": "real",
        "content_hash": hashlib.sha256("\n".join(lines).encode()).hexdigest(),
        "item_count": pairs_doc["counts"]["pairs_scorable"],
        "annotation": {"trust_level": "T2", "report_only": True},
        "created": CREATED,
    }


def build(census_manifest: Path, corpus_prep: Path = C.CORPUS_PREP) -> tuple[dict, dict, dict]:
    bz = load_builder()
    bz.CORPUS_MANIFEST = (
        census_manifest  # in_corpus_manifest / source_type / language read from the census
    )
    arm_docs = {}
    for arm, tier in C.ARMS.items():
        arm_docs[arm] = bz.build(
            corpus_prep=corpus_prep,
            scan_manifest_path=corpus_prep / C.scan_manifest_rel(tier),
            source_roots=("zh-sources", C.scans_rel(tier)),
            transcript_root_rel=C.transcripts_rel(tier),
            page_images_root_rel=f"{C.scans_rel(tier)}/pages",
            bucket=C.BUCKET,
            thin_under=C.THIN_UNDER,
        )
    # recorded REPO-RELATIVE: an absolute path would carry the building checkout (a worktree) and --check from main would drift
    pairs_doc, disp_doc = merge(arm_docs, live_manifest=Path("eval/real/corpus/manifest.json"))
    return pairs_doc, disp_doc, suite_manifest(pairs_doc, disp_doc)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--census-manifest", type=Path, default=LIVE_MANIFEST)
    ap.add_argument("--out", type=Path, default=C.REGISTRY_DIR)
    ap.add_argument(
        "--check",
        action="store_true",
        help="rebuild in memory and diff against --out (exit 1 on drift)",
    )
    ap.add_argument("--force", action="store_true", help="overwrite differing files")
    a = ap.parse_args(argv)
    pairs_doc, disp_doc, manifest = build(a.census_manifest)
    outputs = {
        "pairs.json": dumps(pairs_doc),
        "dispositions.json": dumps(disp_doc),
        "manifest.json": dumps(manifest),
    }
    out: Path = a.out
    drift = [
        n
        for n, t in outputs.items()
        if not (out / n).is_file() or (out / n).read_text(encoding="utf-8") != t
    ]
    c = pairs_doc["counts"]
    absent = [p["pair_id"][:12] for p in pairs_doc["pairs"] if not p["scan"]["in_corpus_manifest"]]
    print(
        f"[registry] pairs {c['pairs_scorable']}/{c['pairs_total']} by arm {c['pairs_by_arm']} by split {c['pairs_by_split']}; "
        f"cer pages {c['transcript_pages_scorable']}, after the thin cut {c['cer_pages_after_thin_cut']} "
        f"(thin {c['thin_pages_excluded']}); scan halves not in the census manifest {len(absent)}; "
        f"content_hash {manifest['content_hash'][:12]}; census {a.census_manifest}"
    )
    if a.check:
        for n in drift:
            print(f"DRIFT: {out / n}", file=sys.stderr)
        return 1 if drift else 0
    existing_differs = [n for n in drift if (out / n).is_file()]
    if existing_differs and not a.force:
        print(
            f"REFUSED: {existing_differs} differ on disk — inspect, then --force", file=sys.stderr
        )
        return 1
    out.mkdir(parents=True, exist_ok=True)
    for n, t in outputs.items():
        (out / n).write_text(t, encoding="utf-8")
    print(f"[registry] wrote {sorted(outputs)} to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
