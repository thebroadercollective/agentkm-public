#!/usr/bin/env python3
"""OI-629 Row 2 — the S129Z staging fragments (one per split) + their staging-files TSVs, from the two arm scan manifests.

Each row is in the zh pack's OWN scan-row shape (PLAN F6, p17): differential_pair None, pair_role 'scan', scan_of = the source
basename, derived_from = the digital half's sha256, licence fields copied from the source's PROMOTED digital row, source_type
from the pack's own scan row where one exists else the digital row's, and language "zh" (load_fragment REQUIRES a non-empty
language; the pack's scan rows carry None — km's langdetect still decides the document). The row path is the STAGED path
/srv/km/intake-staging/oi629-s129/<stem>.oi629-<tier>.pdf (the controller's stage-files phase copies the arm scan there).

Writes (tracked; shas, sizes and paths only — no corpus text) under eval/reports/session-129/oi629/stage/:
  fragment-s129z-<split>.json   staging-files-<split>.tsv  (filename<TAB>sha256<TAB>bytes<TAB>id<TAB>source path)

    python eval/tools/oi629/build_fragment.py [--live-manifest PATH] [--out-dir DIR] [--check]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from oi629 import common as C  # noqa: E402

LIVE_MANIFEST = C.REPO / "eval" / "real" / "corpus" / "manifest.json"
COPY = (
    "licence",
    "licence_terms_url",
    "licence_clause",
    "acquisition_url",
    "implied_authority_tier",
)


def rows_for(
    arm_manifests: dict[str, dict[str, Any]], live: dict[str, Any], *, corpus_prep: Path, split: str
) -> tuple[list[dict[str, Any]], list[tuple[str, str, int, str, str]]]:
    """(fragment rows, TSV rows) for one split, arm B then arm W per source in the split's order (pure; tests pin it)."""
    by_path = {r["path"]: r for r in live["files"]}
    rows: list[dict[str, Any]] = []
    tsv: list[tuple[str, str, int, str, str]] = []
    for name in C.SPLITS[split]:
        stem = Path(name).stem
        digital = by_path.get(str(corpus_prep / "zh-sources" / name))
        if digital is None:
            raise SystemExit(f"REFUSED: no promoted digital row for {name}")
        pack_scan = by_path.get(str(corpus_prep / "zh-scan-converted" / f"{stem}.pdf"))
        for arm, tier in C.ARMS.items():
            entries = [e for e in arm_manifests[arm]["documents"] if e["source_basename"] == name]
            if len(entries) != 1:
                raise SystemExit(
                    f"REFUSED: arm {arm} scan manifest has {len(entries)} entries for {name}"
                )
            e = entries[0]
            if e["scan_of_sha256"] != digital["sha256"]:
                raise SystemExit(
                    f"REFUSED: {name} arm {arm} scan_of_sha256 != the promoted digital row's sha256"
                )
            src = corpus_prep / C.scans_rel(tier) / e["output_filename"]
            staged = C.STAGING_DIR / C.staged_name(stem, tier)
            rows.append(
                {
                    "path": str(staged),
                    "sha256": e["output_sha256"],
                    "source_type": (pack_scan or digital)["source_type"],
                    "bucket": C.BUCKET,
                    "provenance": f"oi629-arm-{arm}",
                    "stage": "s129z",
                    "language": "zh",
                    "language_projected": "zh",
                    "format": "pdf",
                    "pages": e["pages_emitted"],
                    "pages_measurable": True,
                    "scanned_pages": e["pages_emitted"],
                    "differential_pair": None,
                    "pair_role": "scan",
                    "scan_of": name,
                    "derived_from": digital["sha256"],
                    "scan_params": {
                        "tool": "eval/tools/render_scan_sim.py process_document via eval/tools/oi629/render_arms.py",
                        "oi629_arm": arm,
                        "oi629_split": split,
                        "degradation_tier": tier,
                        "seed": e["seed"],
                        "dpi": e["dpi"],
                        "native_page_count": e["native_page_count"],
                        "pages_emitted": e["pages_emitted"],
                        "capped": e["capped"],
                        "tier_applied": e.get("tier_applied"),
                        "degrade_fallback_pages": e.get("degrade_fallback_pages") or [],
                    },
                    "purpose": (
                        f"OI-629 (d) arm {arm} ({tier}) scan half of {name} ({split}; session 129 lane OI629, R-129-8) — "
                        "joined by eval/real/gold/ocr-differential-zh-oi629, never by manifest pair ids"
                    ),
                    **{k: digital.get(k) for k in COPY},
                }
            )
            size = src.stat().st_size if src.is_file() else -1
            tsv.append((staged.name, e["output_sha256"], size, f"{stem}:{arm}", str(src)))
    return rows, tsv


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--live-manifest", type=Path, default=LIVE_MANIFEST)
    ap.add_argument("--corpus-prep", type=Path, default=C.CORPUS_PREP)
    ap.add_argument("--out-dir", type=Path, default=C.STAGE_DIR)
    ap.add_argument("--check", action="store_true", help="diff against --out-dir; exit 1 on drift")
    a = ap.parse_args(argv)
    live = json.loads(a.live_manifest.read_text(encoding="utf-8"))
    arm_manifests = {
        arm: json.loads((a.corpus_prep / C.scan_manifest_rel(t)).read_text(encoding="utf-8"))
        for arm, t in C.ARMS.items()
    }
    drift = []
    for split in C.SPLITS:
        rows, tsv = rows_for(arm_manifests, live, corpus_prep=a.corpus_prep, split=split)
        bad = [
            t
            for t in tsv
            if t[2] < 0 or hashlib.sha256(Path(t[4]).read_bytes()).hexdigest() != t[1]
        ]
        if bad:
            print(
                f"REFUSED: {len(bad)} arm scan(s) missing or not matching their manifest sha: {[b[3] for b in bad]}",
                file=sys.stderr,
            )
            return 2
        frag = {
            "bucket": C.BUCKET,
            "provenance": f"oi629-{split}",
            "target": len(rows),
            "supersede": {},
            "rows": rows,
        }
        texts = {
            f"fragment-s129z-{split}.json": json.dumps(frag, indent=1, ensure_ascii=False) + "\n",
            f"staging-files-{split}.tsv": "".join("\t".join(map(str, t)) + "\n" for t in tsv),
        }
        for n, t in texts.items():
            p = a.out_dir / n
            if p.is_file() and p.read_text(encoding="utf-8") == t:
                continue
            drift.append(n)
            if not a.check:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(t, encoding="utf-8")
        print(
            f"[fragment] {split}: rows {len(rows)} (sources {len(C.SPLITS[split])} x arms {len(C.ARMS)}) bucket {C.BUCKET}"
        )
    if a.check and drift:
        for n in drift:
            print(f"DRIFT: {n}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
