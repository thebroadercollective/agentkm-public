#!/usr/bin/env python
"""Build the T1 OCR calibration registry (30 D5 synthetic scans, 90 pages).

Plan: ``docs/plans/session-16/2026-07-28-run-corpus-machine-gold-plan.md`` §2.1 (D5 —
"Highest-trust OCR gold that exists: the transcript is *exactly* the text the renderer
drew") and §2.2 ("the 30 T1 synthetic scans as the calibration control"), task **T-G2**.

**This is the CEILING, not a substitute for the real arm.** T1 tells you what the OCR path
does on a render whose ground truth is exact; the T2 differential suite
(``eval/real/gold/ocr-differential/``) tells you the real-document reality. **D-12: the two
are never pooled** — they are scored into two separately-stamped reports.

Why a registry and not a ``km-eval`` suite
------------------------------------------
The same reason T-G2 is standalone, verified in its docstring: ``goldset.OCRPage.stratum``
and ``SuiteManifest.suite`` are closed ``Literal``s, and ``runner._OCR_STRATA`` +
``volume_floor_violations`` (``runner.py:779-783``) enforce ≥10 items/stratum and ≥60
total. Adding a seventh stratum raises the implied total floor 60 → 70 while the six
existing strata live in a *different* gold root (``eval/gold/ocr/``, 67 synthetic items),
which makes **both** suites unsatisfiable. This registry reuses ``score_ocr_differential``'s
channel-(i) machinery instead, and requires **zero** ``src/km/evalx`` edits.

Shape
-----
Deliberately the SAME ``pairs.json`` shape as the T-S4 differential registry, so one scorer
reads both. The ``digital`` half is the scan's **render input** — a plain-text file under
``render/scan-sources/`` — not a corpus document: it is never ingested, so
``claim_differential`` is structurally unavailable and every item declares that channel
``false`` rather than letting it read as a run-time miss.

Provenance rules honoured here
------------------------------
* ``source_type`` and ``language`` come from ``worldspec-w2.json``'s document row, joined by
  the repo-relative render path — **never inferred from the filename** (OI-43).
* Every join is by **sha256** (``scan_of_sha256`` / ``output_sha256``); basenames are
  display-only, exactly as in the T-S4 registry.
* Regeneration is deterministic and idempotent; ``--check`` exits 1 on drift.

Usage::

    python eval/synthetic-run/gold/ocr-t1/build_registry.py           # rewrite
    python eval/synthetic-run/gold/ocr-t1/build_registry.py --check   # exit 1 on drift
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[3]
RENDER_ROOT = REPO_ROOT / "eval/synthetic-run/render"
SCAN_MANIFEST = RENDER_ROOT / "scan-manifest.json"
WORLDSPEC = REPO_ROOT / "eval/synthetic-run/worldspec-w2.json"
D5_FRAGMENT = REPO_ROOT / "eval/synthetic-run/manifest-fragments/D5.json"

SUITE = "ocr-t1-calibration"
VERSION = "1.0.0-synthetic-calibration"
TRUST_LEVEL = "T1"
STRATUM = "synthetic-scan"

TRUST_NOTE = (
    "T1 / CONSTRUCTED. The transcript is EXACTLY the text render_scan_sim drew onto the "
    "page, so the only way this gold can be wrong is a renderer bug. It is the CALIBRATION "
    "CEILING for the T2 differential suite, never a substitute for it (D-12: never pooled)."
)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pair_id(digital_sha: str, scan_sha: str) -> str:
    """Same construction as the T-S4 registry, with this suite's own namespace.

    ``sha256(<suite> \\x1f <digital sha> \\x1f <scan sha>)`` — 64 hex chars, stable across
    renames, reproducible from the two halves alone, and tuple order is FIXED (digital
    first) because the halves are not interchangeable.
    """
    return hashlib.sha256(f"{SUITE}\x1f{digital_sha}\x1f{scan_sha}".encode()).hexdigest()


def load_worldspec_index() -> dict[str, dict]:
    """``docs/<source_type>/<filename>`` → worldspec document row (source_type, language)."""
    spec = json.loads(WORLDSPEC.read_text(encoding="utf-8"))
    return {d["path"]: d for d in spec.get("documents") or []}


def load_d5_index() -> dict[str, dict]:
    """``output_sha256`` → the T-M1 D5 manifest fragment row (path, source_type)."""
    rows = json.loads(D5_FRAGMENT.read_text(encoding="utf-8"))
    return {r["sha256"]: r for r in rows}


def find_source(basename: str, expected_sha: str) -> Path | None:
    """Locate a render input by sha256 — never by basename alone."""
    for candidate in sorted(RENDER_ROOT.rglob(basename)):
        if "scan-transcripts" in candidate.parts:
            continue
        if sha256_file(candidate) == expected_sha:
            return candidate
    return None


def build() -> tuple[dict, dict]:
    manifest = json.loads(SCAN_MANIFEST.read_text(encoding="utf-8"))
    ws_index = load_worldspec_index()
    d5_index = load_d5_index()

    pairs: list[dict] = []
    dispositions: list[dict] = []
    problems: list[str] = []

    for doc in sorted(manifest["documents"], key=lambda d: d["output_filename"]):
        scan_sha = doc["output_sha256"]
        digital_sha = doc["scan_of_sha256"]
        d5_row = d5_index.get(scan_sha)
        if d5_row is None:
            problems.append(f"{doc['output_filename']}: no D5 manifest-fragment row")
            continue
        scan_path = Path(d5_row["path"])
        ws_path = "docs/" + scan_path.relative_to(RENDER_ROOT).as_posix()
        ws_row = ws_index.get(ws_path)
        if ws_row is None:
            problems.append(f"{doc['output_filename']}: no worldspec row at {ws_path}")
            continue

        source_path = find_source(doc["source_basename"], digital_sha)
        if source_path is None:
            problems.append(f"{doc['output_filename']}: render input not found by sha256")
            continue

        stem = Path(doc["output_filename"]).stem
        transcript_dir = f"scan-transcripts/{stem}"
        emitted = int(doc["pages_emitted"])

        excluded_pages: list[int] = []
        transcript_pages = 0
        for page in range(1, emitted + 1):
            path = RENDER_ROOT / transcript_dir / f"{page}.txt"
            if not path.is_file():
                problems.append(f"{stem}: transcript page {page} missing")
                continue
            transcript_pages += 1
            if not path.read_text(encoding="utf-8").strip():
                # scoring.ocr._score_page RAISES on an empty gold transcript, so a blank
                # page must leave the denominator by a NAMED class, exactly as in T-S4.
                excluded_pages.append(page)
                dispositions.append(
                    {
                        "id": f"{pair_id(digital_sha, scan_sha)[:16]}-blank",
                        "class": "blank-transcript-page",
                        "pair_id": pair_id(digital_sha, scan_sha),
                        "slug": stem,
                        "role": "scan",
                        "pages": [page],
                        "page_count": 1,
                        "decision": "out-of-denominator: page has no reference text",
                        "channels_affected": ["cer", "span_locatability"],
                        "rationale": (
                            "render_scan_sim drew nothing on this page, so the transcript is "
                            "whitespace-only and scoring.ocr._score_page would raise. On a "
                            "T1 render this is a RENDERER defect, not a source property — "
                            "investigate rather than accept."
                        ),
                    }
                )

        pairs.append(
            {
                "pair_id": pair_id(digital_sha, scan_sha),
                "slug": stem,
                "bucket": "D5",
                "stratum": STRATUM,
                "trust_level": TRUST_LEVEL,
                "excluded": False,
                "degradation_tier": doc["degradation_tier"],
                "dpi": doc["dpi"],
                "source_type": ws_row["source_type"],
                "language": ws_row["language"],
                "source_format": doc["source_ext"],
                "digital": {
                    "role": "digital",
                    "sha256": digital_sha,
                    "raw_path": str(source_path),
                    "corpus_root": source_path.parent.relative_to(RENDER_ROOT).as_posix(),
                    "in_corpus_manifest": False,
                    "is_render_input_only": True,
                    "reference_text": None,
                    "reference_via": "verbatim-txt",
                },
                "scan": {
                    "role": "scan",
                    "sha256": scan_sha,
                    "raw_path": str(scan_path),
                    "corpus_root": scan_path.parent.relative_to(RENDER_ROOT).as_posix(),
                    "in_corpus_manifest": True,
                    "reference_text": None,
                    "reference_via": "scan-transcripts",
                    "output_kind": doc["output_kind"],
                    "native_page_count": doc["native_page_count"],
                    "pages_emitted": emitted,
                    "capped": bool(doc["capped"]),
                    "transcript_dir": transcript_dir,
                    "transcript_pages": transcript_pages,
                    "page_images_dir": f"scan-pages/{stem}",
                    "page_images_count": len(doc.get("page_images") or []),
                },
                "excluded_pages": excluded_pages,
                "scorable_transcript_pages": transcript_pages - len(excluded_pages),
                "channels": {
                    "cer": (transcript_pages - len(excluded_pages)) > 0,
                    "span_locatability": (transcript_pages - len(excluded_pages)) > 0,
                    # The digital half is a RENDER INPUT, not a corpus document: it is never
                    # ingested, so there is no claim set to difference against. Declaring
                    # this false is the difference between "structurally unavailable" and
                    # "the run lost it".
                    "claim_differential": False,
                },
            }
        )

    if problems:
        raise SystemExit(
            "registry build FAILED (fail-loud, never partial):\n  " + "\n  ".join(problems)
        )

    scorable = [p for p in pairs if not p["excluded"]]
    counts = {
        "pairs_total": len(pairs),
        "pairs_excluded": 0,
        "pairs_scorable": len(scorable),
        "pairs_by_tier": dict(collections.Counter(p["degradation_tier"] for p in scorable)),
        "pairs_by_source_type": dict(collections.Counter(p["source_type"] for p in scorable)),
        "pairs_by_language": dict(collections.Counter(p["language"] for p in scorable)),
        "pairs_by_channel": {
            "cer": sum(1 for p in scorable if p["channels"]["cer"]),
            "span_locatability": sum(1 for p in scorable if p["channels"]["span_locatability"]),
            "claim_differential": sum(1 for p in scorable if p["channels"]["claim_differential"]),
        },
        "rendered_pages_total": sum(p["scan"]["pages_emitted"] for p in pairs),
        "transcript_pages_excluded": sum(len(p["excluded_pages"]) for p in pairs),
        "transcript_pages_scorable": sum(p["scorable_transcript_pages"] for p in scorable),
        "pages_beyond_cap_excluded": 0,
        "dispositions_by_class": dict(collections.Counter(d["class"] for d in dispositions)),
    }

    pairs_doc = {
        "suite": SUITE,
        "version": VERSION,
        "provenance": "synthetic",
        "trust_level": TRUST_LEVEL,
        "stratum": STRATUM,
        "generated_by": "eval/synthetic-run/gold/ocr-t1/build_registry.py",
        "sources": {
            "scan_manifest": str(SCAN_MANIFEST),
            "worldspec": str(WORLDSPEC),
            "d5_manifest_fragment": str(D5_FRAGMENT),
            "corpus_prep_root": str(RENDER_ROOT),
            "scan_manifest_seed": manifest.get("seed"),
            "scan_manifest_page_cap": manifest.get("page_cap"),
        },
        "join_keys": {
            "primary": "pair_id = sha256('ocr-t1-calibration\\x1f<digital sha256>\\x1f<scan sha256>')",
            "digital": "digital.sha256 == scan-manifest.documents[].scan_of_sha256",
            "scan": "scan.sha256 == scan-manifest.documents[].output_sha256",
            "metadata": "worldspec-w2.json documents[].path == 'docs/' + <render-relative scan path>",
            "forbidden": "basename joins, and filename-derived language (OI-43)",
        },
        "role_note": (
            "the DIGITAL half is render input only — a plain-text file under "
            "render/scan-sources/ that is never ingested. Channel (iii) is therefore "
            "structurally unavailable on this suite and is declared false per item."
        ),
        "counts": counts,
        "pairs": pairs,
    }

    disp_doc = {
        "purpose": (
            "Explicit, complete statement of everything the T1 calibration registry leaves "
            "OUT of its denominators. A page absent from this file and present in "
            "pairs.json IS in the denominator; there is no third state."
        ),
        "scope": (
            "T1 OCR calibration registry (eval/synthetic-run/gold/ocr-t1/) only. The real "
            "differential suite's dispositions live in "
            "eval/real/gold/ocr-differential/dispositions.json and are NOT restated here."
        ),
        "authored": datetime.now(UTC).date().isoformat(),
        "authored_by": "session-20, corpus-plan T-G2 (T1 calibration arm)",
        "generated_by": "eval/synthetic-run/gold/ocr-t1/build_registry.py",
        "classes": {
            "blank-transcript-page": (
                "a page render_scan_sim drew nothing on — no reference text. On a T1 render "
                "this is a renderer defect, not a source property."
            )
        },
        "counts": dict(collections.Counter(d["class"] for d in dispositions)),
        "dispositions": dispositions,
    }
    return pairs_doc, disp_doc


def content_hash(pairs_bytes: bytes, disp_bytes: bytes) -> str:
    """``goldset.compute_content_hash``'s normative rule over the two data files."""
    lines = [
        f"{hashlib.sha256(disp_bytes).hexdigest()}  dispositions.json",
        f"{hashlib.sha256(pairs_bytes).hexdigest()}  pairs.json",
    ]
    return hashlib.sha256(
        "\n".join(sorted(lines, key=lambda x: x.split("  ")[1])).encode()
    ).hexdigest()


def serialize(doc: dict) -> bytes:
    return (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="exit 1 if the on-disk files drift")
    args = ap.parse_args(argv)

    pairs_doc, disp_doc = build()
    pairs_bytes = serialize(pairs_doc)
    disp_bytes = serialize(disp_doc)
    manifest_doc = {
        "suite": SUITE,
        "version": VERSION,
        "provenance": "synthetic",
        "content_hash": content_hash(pairs_bytes, disp_bytes),
        "item_count": pairs_doc["counts"]["pairs_scorable"],
        "strata_counts": {STRATUM: pairs_doc["counts"]["pairs_scorable"]},
        "annotation": {
            "trust_level": TRUST_LEVEL,
            "trust_note": TRUST_NOTE,
            "hand_transcription": 0,
            "reference_root": str(RENDER_ROOT / "scan-transcripts"),
            "role": "calibration ceiling for eval/real/gold/ocr-differential (D-12: never pooled)",
            "denominators": {
                "cer_pages": pairs_doc["counts"]["transcript_pages_scorable"],
                "pairs": pairs_doc["counts"]["pairs_scorable"],
                "excluded_transcript_pages": pairs_doc["counts"]["transcript_pages_excluded"],
            },
        },
        "created": datetime.now(UTC).date().isoformat(),
    }
    manifest_bytes = serialize(manifest_doc)

    targets = {
        HERE / "pairs.json": pairs_bytes,
        HERE / "dispositions.json": disp_bytes,
        HERE / "manifest.json": manifest_bytes,
    }
    if args.check:
        drift = [str(p) for p, want in targets.items() if not p.is_file() or p.read_bytes() != want]
        # `created` moves daily; compare everything except that one line.
        drift = [d for d in drift if not d.endswith("manifest.json")] + (
            ["manifest.json (content_hash)"]
            if (HERE / "manifest.json").is_file()
            and json.loads((HERE / "manifest.json").read_text(encoding="utf-8")).get("content_hash")
            != manifest_doc["content_hash"]
            else []
        )
        if drift:
            print("DRIFT:\n  " + "\n  ".join(drift), file=sys.stderr)
            return 1
        print("registry matches disk")
        return 0

    for path, payload in targets.items():
        path.write_bytes(payload)
    c = pairs_doc["counts"]
    print(
        f"{SUITE}: {c['pairs_scorable']} items · {c['transcript_pages_scorable']} scorable "
        f"pages · tiers {c['pairs_by_tier']} · langs {c['pairs_by_language']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
