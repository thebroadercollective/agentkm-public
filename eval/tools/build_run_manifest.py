"""T-M1 — merge every corpus-bucket manifest fragment into the RUN staging manifest.

Plan: ``docs/plans/session-16/2026-07-28-run-corpus-machine-gold-plan.md`` §3.2 (row shape,
fragment ownership, validation gates), §1.2 (composition), §1.2.1 (cost model), §1.6 (floors),
D-10 (freeze), D-14 (licence posture).

WHAT THIS IS
------------
The five buckets of the 500-document run corpus each own their own fragment; nothing here
authors a classification. This tool *merges* them deterministically, stamps the five new
§3.2 fields, and runs the §3.2 validation gates as assertions rather than a checklist.

Output is the **staging** manifest ``eval/real/corpus/manifest-run.json``. It is NEVER
promoted here: ``eval/real/corpus/manifest.json`` is the live ``[intake].manifest_path`` and
is frozen until the smoke completes (plan §"Global constraints"). :func:`emit` refuses to
write it.

FRAGMENT SOURCES (bucket -> owner)
----------------------------------
* **A** (125) — ``eval/real/corpus/manifest.json`` ``files[]``. Carried byte-identical; the
  existing field semantics are preserved verbatim, including ``stage`` (crawl|walk).
* **B** (24) — DERIVED HERE. The been-converted digital halves have no fragment of their
  own: ``eval/real/gold/ocr-differential/README.md`` §6 assigns their manifest rows to T-M1,
  and ``pairs.json``'s ``join_keys.corpus_manifest`` says T-M1 stamps both halves. The rows
  come from ``pairs.json`` (bucket B, ``excluded == false``), never from a basename glob.
* **C** (45) — DERIVED HERE, same authority: the scan halves of the bucket-C pairs, with
  ``scan_params`` joined out of ``corpus-prep/scan-manifest.json`` by ``output_sha256``.
* **D** (150) — ``eval/synthetic-run/manifest-generated.json`` (98 prose, D1/D2) +
  ``eval/synthetic-run/manifest-fragments/D*.json`` (D3 binaries, D5 scans).
* **E** (156) — ``corpus-prep/documents-run/manifest-fragments/*.json``.

SCHEMA POLICY
-------------
Permissive by precedent (bucket E ships ``licence_note``; D3/D5 ship ``language_declared``,
``worldspec_doc_path``, ``fact_ids``, ``scanned_pages``, ``pages``, ``pages_measurable``,
``scan_params``): unknown fragment keys are carried through verbatim. Only the *required*
keys are enforced, and only the gates fail.

Run:
    python eval/tools/build_run_manifest.py \
        --out eval/real/corpus/manifest-run.json \
        --report-dir eval/reports/session-20/tm1
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# eval/tools is this module's import root (pyproject pythonpath; run as a script, its own directory)
from rebalance_lists import (
    SHARE_TIERS,
    TIERS,
    HeldOutList,
    TranscriptRow,
    norm_path,
    norm_sha,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
#: The corpus-prep root. ``KM_CORPUS_PREP`` (an absolute path) overrides it for a future build; unset or empty keeps the
#: default. Read once at import: the :class:`Sources` defaults bind to it then.
CORPUS_PREP_DEFAULT = Path("/home/user/source/corpus-prep")


def _corpus_prep_root(value: str | None) -> Path:
    if not value:
        return CORPUS_PREP_DEFAULT
    root = Path(value)
    if not root.is_absolute():
        raise ValueError(f"KM_CORPUS_PREP must be an absolute path, not {value!r}")
    return root


CORPUS_PREP = _corpus_prep_root(os.environ.get("KM_CORPUS_PREP"))

# km.source_type enum (km.common.config.SOURCE_TYPES) — inlined so the tool needs no DB,
# no venv-resolved import and no config load. Asserted against the real enum by the gate
# below when km is importable.
SOURCE_TYPES: tuple[str, ...] = (
    "contract",
    "standard",
    "techdoc",
    "textbook",
    "paper",
    "email",
    "chat",
    "code",
    "spreadsheet",
    "html",
    "other",
)

STAGES = ("crawl", "walk", "run")

#: migration 0001-seeded `authority_tier_by_source_type`. INFORMATIONAL MIRROR ONLY —
#: intake derives the real tier (CLAUDE.md). Bucket A rows keep whatever they already
#: carry; only newly-derived rows use this.
AUTHORITY_TIER = {
    "contract": 1,
    "standard": 1,
    "techdoc": 2,
    "textbook": 2,
    "paper": 3,
    "html": 3,
    "email": 4,
    "chat": 4,
    "code": 3,
    "spreadsheet": 3,
    "other": 4,
}

#: §1.6 minimum cell occupancy (en, ru) for claim-eligible source types.
FLOORS: dict[str, tuple[int, int]] = {
    "html": (90, 30),
    "standard": (25, 18),
    "techdoc": (24, 16),
    "paper": (12, 10),
    "textbook": (12, 8),
    "contract": (6, 5),
    "email": (6, 5),
    "chat": (4, 3),
}

#: §1.6 owner-waived floor cells: (source_type, language) -> waiver record. A waiver is
#: cell- AND level-specific: it covers the cell only while the count stays >= waived_to,
#: so a further drop still FAILs. G16 reports a covered shortfall as WARN (promotion
#: allows WARN), with the full record in the gate detail — visible, never silent.
WAIVED_FLOOR_CELLS: dict[tuple[str, str], dict[str, Any]] = {
    ("textbook", "ru"): {
        "waived_to": 7,
        "reason": (
            "the 8th RU textbook does not exist in the corpus; the acquired 205-page "
            "candidate exceeds G10's 115-page headroom (4,385/4,500) and bucket E's "
            "chapters-as-published convention forbids hand-splitting it"
        ),
        "approved_by": "owner",
        "date": "2026-08-01",
        "reference": "docs/plans/session-20/run-sheet.md §1.3",
    },
}

#: §1.2.1 MEASURED per-format chunk densities (real corpus, sha256 join against live km).
CHUNKS_PER_PAGE_NATIVE_PDF = 1.46
CHUNKS_PER_PAGE_SCAN_PDF = 1.13
CHUNKS_PER_DOC_BY_FORMAT = {"html": 33.2, "mhtml": 31.0, "txt": 19.2, "text": 19.2, "png": 3.6}
#: Calibrated from bucket A's 14 real .txt documents: 832,861 bytes / (14 × 19.2 chunks).
#: Used ONLY for bucket D, whose synthetic prose docs are ~3.4 KB and would be wildly
#: over-projected by a flat 19.2 chunks/doc.
CHARS_PER_CHUNK = 3098.0
#: Office/binary containers: byte size is a compressed-archive proxy, not text length, so a
#: size model is worse than a flat one. Documented fallback, 22 documents corpus-wide.
CHUNKS_PER_BINARY_DOC = 3.0

DEFAULT_PAGE_CEILING = 4500
DEFAULT_DOC_PAGE_CEILING = 696  # Bitwig stays the makespan binder (§1.2.1)
DEFAULT_CHUNK_CEILING = 14000
DEFAULT_ARR_FRACTION_CEILING = 0.25  # D-14
#: D-14's FIXED licence vocabulary. A value outside this set is a typo, not a new licence:
#: it would otherwise pass silently as "not all-rights-reserved" and understate the fraction.
LICENCES: tuple[str, ...] = (
    "public-domain",
    "cc-by-sa",
    "cc-by",
    "all-rights-reserved-local-use-only",
    # W8-3 lane C: the acquisition brought OSS-licensed documentation, and D-14's original four
    # values cannot name it truthfully. Recording a copyleft licence as `public-domain`, or MIT as
    # `cc-by`, is a FALSE STATEMENT OF TERMS in a company's corpus manifest — the clause text would
    # be right and the field wrong, and `licence` is the field a licence census reads.
    "gpl-2.0",
    "mit",
    "apache-2.0",
    # Session 128 lane BUILDSHARED (Fable branch review r1 MINOR-2, controller decision): a PUBLISHER notice that permits a
    # reprint on the single condition of a source reference (Bank of Russia site terms; HSE ISSEK and Roshydromet "reprint only
    # with a reference" notices). It is not a Creative Commons licence, and recording it as `cc-by` would make a census reading
    # `licence` alone count it as CC — the same false statement of terms as MIT-as-cc-by above. It is NOT ARR: G9's ARR count
    # stays the count of rows with no reproduction right.
    "publisher-attribution",
)
#: G-L1's honest encoding of a row whose publisher grants NO reproduction right we could locate (Fable branch review r1
#: MINOR-1): `licence_grant_located` false, `licence_clause_source` "notice" (the clause is then the verbatim copyright NOTICE,
#: not a permitting term) and `licence` all-rights-reserved-local-use-only — all three together, or G-L1 fails the row. Rows
#: that carry neither key (every fragment before session 128) are judged as before.
LICENCE_CLAUSE_SOURCE_NOTICE = "notice"
#: MEASURED total rendered pages of the D5 synthetic scan set (30 × 2). The plan's ~160-page
#: bucket-D figure is a projection; this asserts the measurement.
DEFAULT_D_SCAN_PAGES = (
    60  # re-measured 2026-08-01 after the D-D filler re-scan (3pp -> 2pp per doc)
)
#: §1.2.1 MEASURED bucket-A chunk count (sha256 join against live km, read-only).
BUCKET_A_MEASURED_CHUNKS = 5933

BUCKET_TARGETS = {"A": 125, "B": 24, "C": 45, "D": 150, "E": 156}
BUCKET_TOTAL = 500


# --------------------------------------------------------------------------- dataclasses


@dataclass(frozen=True)
class Sources:
    corpus_manifest: Path = REPO_ROOT / "eval/real/corpus/manifest.json"
    # OI-288 (W8-5 lane G): the 13 re-keyed T2 pairs live in the SIBLING registry; the original
    # `ocr-differential/` is the CLOSED W8-4 instrument's frozen record, and a rebuild from it would
    # re-stamp 24 manifest rows with pre-regeneration `differential_pair` ids.
    pairs: Path = REPO_ROOT / "eval/real/gold/ocr-differential-oi288/pairs.json"
    scan_manifest: Path = CORPUS_PREP / "scan-manifest.json"
    generated_manifest: Path = REPO_ROOT / "eval/synthetic-run/manifest-generated.json"
    synthetic_fragment_dir: Path = REPO_ROOT / "eval/synthetic-run/manifest-fragments"
    synthetic_root: Path = REPO_ROOT / "eval/synthetic-run"
    e_fragment_dir: Path = CORPUS_PREP / "documents-run/manifest-fragments"
    worldspec: Path = REPO_ROOT / "eval/synthetic-run/worldspec-w2.json"
    worldspec_pin: Path = REPO_ROOT / "eval/reports/session-20/tm1/worldspec-pin.json"


@dataclass(frozen=True)
class Expected:
    counts: dict[str, int] = field(default_factory=lambda: dict(BUCKET_TARGETS))
    total: int = BUCKET_TOTAL


@dataclass
class Gate:
    gate_id: str
    name: str
    verdict: str  # PASS | FAIL | WARN | SKIP
    detail: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "gate_id": self.gate_id,
            "name": self.name,
            "verdict": self.verdict,
            "detail": self.detail,
        }


@dataclass
class BuildResult:
    rows: list[dict]
    manifest: dict
    gates: list[Gate]
    notes: list[str]

    @property
    def ok(self) -> bool:
        return not any(g.verdict == "FAIL" for g in self.gates)


#: The evidence path for §3.2's gate 2 and D-10's freeze — recorded rather than remembered.
NEXT_STEPS = {
    "T-M2": (
        "km corpus census over buckets B/C/D/E — measured language + page counts. The 24 "
        "bucket-B rows are language:null until this runs (G8 WARN). Never infer language "
        "from a filename (OI-43)."
    ),
    "T-M3": (
        'KM_DATABASE_URL="${KM_DATABASE_URL%/km}/km_test" km ingest manifest-check '
        "--manifest eval/real/corpus/manifest-run.json  -> must report 500/500. Run it "
        "against km_test ONLY, never km or km_e2e. This is the gate-2 evidence path, and "
        "D-10 freezes the corpus once it is clean."
    ),
    "promotion": (
        "python eval/tools/build_run_manifest.py promote — refuses unless freeze_eligible "
        "is true AND no gate FAILed. km.ingest.manifest.load_manifest ignores both the "
        "staging and freeze_eligible headers, so this guard is the only machine enforcement. "
        "D-115 C-a: on a rebalance candidate it accepts exactly two FAILs, recorded under "
        "promotion_acceptances: G-F1 when its re-read with 'text'-labelled .md/.eml/.txt rows "
        "counted by file extension passes, and G-S2 when every faulted row is on the pinned "
        "D-107 ruled-stay list (eval/real/rebalance/g-s2-ruled-stay-d107.json) with the same faults. "
        "OI-962: --expect-sha256 (the FULL sha256 of the approved list) and --approval (the ruling / decision and "
        "records commit that approved it) are required; the header's bucket counts must equal the rows; every row's "
        "file must exist and hash to its sha256; expected_ingested_documents is recounted by intake's attachment "
        "rule. A promoted manifest keeps freeze_eligible and the FAIL gate rows as built and says "
        "freeze_eligible_by_acceptance: true when the acceptances carried it."
    ),
}


class BuildError(RuntimeError):
    """A defect that makes the merge itself impossible (not a gate failure)."""


class PromotionRefused(RuntimeError):
    """The staging manifest is not fit to become the live [intake].manifest_path."""


# --------------------------------------------------------------------------- utilities


def _read_json(p: Path) -> Any:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except OSError as e:
        raise BuildError(f"unreadable: {p} ({e})") from e
    except ValueError as e:
        raise BuildError(f"not valid JSON: {p} ({e})") from e


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


_PDFINFO_CACHE: dict[str, int | None] = {}


def pdf_page_count(path: str) -> int | None:
    """Pages via ``pdfinfo``; None when the tool fails or the file is not a PDF."""
    if path in _PDFINFO_CACHE:
        return _PDFINFO_CACHE[path]
    result: int | None = None
    if path.lower().endswith(".pdf") and os.path.exists(path):
        try:
            out = subprocess.run(  # noqa: S603
                ["pdfinfo", path],  # noqa: S607
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            ).stdout
            for line in out.splitlines():
                if line.startswith("Pages:"):
                    result = int(line.split(":", 1)[1].strip())
                    break
        except (OSError, ValueError, subprocess.SubprocessError):
            result = None
    _PDFINFO_CACHE[path] = result
    return result


def _first_not_none(*values: Any) -> Any:
    """`or` is falsy on a legitimate 0/""; this is not."""
    for value in values:
        if value is not None:
            return value
    return None


def _fmt_from_path(path: str) -> str:
    return Path(path).suffix.lstrip(".").lower() or "none"


def _blank_row() -> dict[str, Any]:
    """Canonical key order; every row carries every §3.2 field."""
    return {
        "path": None,
        "sha256": None,
        "source_type": None,
        "implied_authority_tier": None,
        "bucket": None,
        "stage": None,
        "provenance": None,
        "format": None,
        "language": None,
        "lang_confidence": None,
        "language_projected": None,
        "pages": None,
        "pages_measurable": False,
        "scanned_pages": None,
        "purpose": None,
        "differential_pair": None,
        "pair_role": None,
        "twin_of": None,
        "planted_anomalies": [],
        "worldspec_ref": None,
        "scan_of": None,
        "scan_params": None,
    }


def _merge_row(base: dict, extra: dict) -> dict:
    """Canonical keys first, then every unknown fragment key verbatim (schema-permissive)."""
    row = dict(base)
    for k, v in extra.items():
        row[k] = v
    return row


# --------------------------------------------------------------------------- loaders


def load_bucket_a(sources: Sources) -> list[dict]:
    data = _read_json(sources.corpus_manifest)
    rows = []
    for f in data.get("files", []):
        row = _merge_row(_blank_row(), f)
        row["bucket"] = "A"
        # stage stays crawl|walk verbatim — bucket A is the byte-identical carryover.
        row["pages_measurable"] = f.get("pages") is not None
        row["purpose"] = f.get("purpose") or (
            f"bucket-A carryover ({f.get('provenance')}, {f.get('source_type')}) — "
            "byte-identical to the smoke/walk baseline; required for regression comparison"
        )
        row.setdefault("planted_anomalies", [])
        if row.get("planted_anomalies") is None:
            row["planted_anomalies"] = []
        rows.append(row)
    return rows


def _scan_index(sources: Sources) -> dict[str, dict]:
    data = _read_json(sources.scan_manifest)
    docs = data.get("documents", [])
    return {d["output_sha256"]: d for d in docs if d.get("output_sha256")}


def load_pairs(sources: Sources) -> list[dict]:
    data = _read_json(sources.pairs)
    return data["pairs"] if isinstance(data, dict) else data


def load_bucket_b(sources: Sources, pairs: list[dict]) -> list[dict]:
    """Digital halves of the bucket-B differential pairs (README §6 assigns these to T-M1)."""
    rows = []
    for pr in pairs:
        if pr.get("bucket") != "B" or pr.get("excluded"):
            continue
        d = pr["digital"]
        st = pr["source_type"]
        path = d["raw_path"]
        row = _blank_row()
        row.update(
            {
                "path": path,
                "sha256": d["sha256"],
                "source_type": st,
                "implied_authority_tier": AUTHORITY_TIER.get(st),
                "bucket": "B",
                "stage": "run",
                "provenance": "been-converted",
                "format": _fmt_from_path(path),
                # D-4 reversal: the digital halves have never been censused. NOT inferred
                # from the filename (OI-43) — T-M2 measures it.
                "language": pr.get("language"),
                "pages": pdf_page_count(path),
                "purpose": (
                    f"bucket-B differential digital half of pair {pr['pair_id'][:12]} "
                    f"({pr.get('slug')}); D-4 reversal — ingesting the born-digital original "
                    "completes the OCR differential at zero acquisition cost"
                ),
                "differential_pair": pr["pair_id"],
                "pair_role": "digital",
                "derived_by": "T-M1",
                "derived_from": "eval/real/gold/ocr-differential-oi288/pairs.json",
                "source_format": pr.get("source_format"),
            }
        )
        row["pages_measurable"] = row["pages"] is not None
        rows.append(row)
    return rows


def load_bucket_c(sources: Sources, pairs: list[dict]) -> list[dict]:
    """Scan halves of the bucket-C pairs, joined to scan-manifest by output_sha256."""
    scans = _scan_index(sources)
    rows = []
    for pr in pairs:
        if pr.get("bucket") != "C" or pr.get("excluded"):
            continue
        s = pr["scan"]
        st = pr["source_type"]
        path = s["raw_path"]
        sm = scans.get(s["sha256"], {})
        pages = s.get("pages_emitted")
        if pages is None:
            pages = sm.get("pages_emitted")  # explicit: 0 emitted pages is a real value
        row = _blank_row()
        row.update(
            {
                "path": path,
                "sha256": s["sha256"],
                "source_type": st,  # rubric §7: genre of the scanned ORIGINAL
                "implied_authority_tier": AUTHORITY_TIER.get(st),
                "bucket": "C",
                "stage": "run",
                "provenance": "scan-converted",
                "format": _fmt_from_path(path),
                "language": None,  # unknowable pre-OCR (rubric §7 / OI-43)
                "language_projected": pr.get("language"),
                "pages": pages,
                "pages_measurable": pages is not None,
                "scanned_pages": pages,
                "purpose": (
                    f"bucket-C differential scan half of pair {pr['pair_id'][:12]} "
                    f"({pr.get('slug')}); render of a bucket-A born-digital original so the "
                    "pair is complete by construction"
                ),
                "differential_pair": pr["pair_id"],
                "pair_role": "scan",
                "scan_of": sm.get("source_basename"),
                "scan_params": {
                    "tool": "eval/tools/render_scan_sim.py",
                    "seed": sm.get("seed"),
                    "degradation_tier": _first_not_none(
                        sm.get("degradation_tier"), pr.get("degradation_tier")
                    ),
                    "dpi": _first_not_none(sm.get("dpi"), pr.get("dpi")),
                    "native_page_count": sm.get("native_page_count"),
                    "pages_emitted": sm.get("pages_emitted"),
                    "capped": sm.get("capped"),
                    "source_sha256": _first_not_none(
                        sm.get("scan_of_sha256"), pr["digital"]["sha256"]
                    ),
                    "source_basename": sm.get("source_basename"),
                    # OI-175 fallback record, carried through from scan-manifest.json
                    # (OI-288 / owner ruling S72 #1 step 2). `None` means the render
                    # PRE-DATES the bookkeeping and knows nothing; `[]` means measured
                    # and no page fell back -- never collapse the two.
                    "tier_applied": sm.get("tier_applied"),
                    "degrade_fallback_pages": sm.get("degrade_fallback_pages"),
                },
                "derived_by": "T-M1",
                "derived_from": "eval/real/gold/ocr-differential-oi288/pairs.json + scan-manifest.json",
            }
        )
        rows.append(row)
    return rows


def load_bucket_d(sources: Sources) -> tuple[list[dict], str | None]:
    """D1/D2 from manifest-generated.json + D3/D5 from manifest-fragments/D*.json."""
    rows: list[dict] = []
    ws_version: str | None = None

    if sources.generated_manifest.exists():
        gen = _read_json(sources.generated_manifest)
        ws_version = gen.get("worldspec_version")
        for r in gen.get("documents", []):
            p = Path(r["path"])
            abspath = p if p.is_absolute() else (sources.synthetic_root / p)
            row = _merge_row(_blank_row(), r)
            row.update(
                {
                    "path": str(abspath),
                    "bucket": "D",
                    "stage": "run",
                    "provenance": r.get("provenance") or "synthetic",
                    "format": r.get("format") or _fmt_from_path(str(abspath)),
                    "implied_authority_tier": AUTHORITY_TIER.get(r["source_type"]),
                    "worldspec_ref": f"worldspec-w2.json@{ws_version}" if ws_version else None,
                    "purpose": r.get("purpose")
                    or (
                        f"bucket-D W2 synthetic prose ({r['source_type']}, {r.get('language')}) "
                        f"— generator row {r['path']}; gold is by construction"
                    ),
                    "generated_by": gen.get("tool"),
                    "generator_seed": gen.get("seed"),
                }
            )
            row["planted_anomalies"] = row.get("planted_anomalies") or []
            rows.append(row)

    if sources.synthetic_fragment_dir.exists():
        for frag in sorted(sources.synthetic_fragment_dir.glob("D*.json")):
            for r in _read_json(frag):
                p = Path(r["path"])
                abspath = p if p.is_absolute() else (sources.synthetic_root / p)
                row = _merge_row(_blank_row(), r)
                row.update(
                    {
                        "path": str(abspath),
                        "bucket": r.get("bucket") or "D",
                        "stage": r.get("stage") or "run",
                        "format": r.get("format") or _fmt_from_path(str(abspath)),
                        "implied_authority_tier": AUTHORITY_TIER.get(r["source_type"]),
                        "fragment": frag.name,
                    }
                )
                if row.get("planted_anomalies") is None:
                    row["planted_anomalies"] = []
                if row.get("pages") is None and row["format"] == "pdf":
                    row["pages"] = pdf_page_count(str(abspath))
                row["pages_measurable"] = bool(row.get("pages_measurable")) or (
                    row.get("pages") is not None
                )
                if row.get("language") is None and r.get("language_declared"):
                    row["language_projected"] = r["language_declared"]
                rows.append(row)
    return rows, ws_version


def load_bucket_e(sources: Sources) -> list[dict]:
    rows: list[dict] = []
    if not sources.e_fragment_dir.exists():
        return rows
    for frag in sorted(sources.e_fragment_dir.glob("*.json")):
        for r in _read_json(frag):
            path = r["path"]
            row = _merge_row(_blank_row(), r)
            row.update(
                {
                    "bucket": r.get("bucket") or "E",
                    "stage": r.get("stage") or "run",
                    "provenance": r.get("provenance") or "documents-run",
                    "format": r.get("format") or _fmt_from_path(path),
                    "implied_authority_tier": AUTHORITY_TIER.get(r["source_type"]),
                    "fragment": frag.name,
                }
            )
            if row.get("planted_anomalies") is None:
                row["planted_anomalies"] = []
            if row.get("pages") is None:
                row["pages"] = pdf_page_count(path)
            row["pages_measurable"] = row.get("pages") is not None
            rows.append(row)
    return rows


# --------------------------------------------------------------------------- projections


def rendered_pages(row: dict) -> int:
    """§3.2 gate 4: pages that are actually RASTERISED. 0 for html/txt/mhtml is the TRUE
    value, not a missing one — those formats have no page concept."""
    fmt = (row.get("format") or "").lower()
    if fmt in ("png", "jpg", "jpeg", "tif", "tiff"):
        return int(row.get("pages") or 1)
    if fmt == "pdf":
        return int(row.get("pages") or 0)
    return 0


def projected_chunks(row: dict) -> tuple[float, str]:
    """(chunks, basis) under §1.2.1's measured model."""
    fmt = (row.get("format") or "").lower()
    pages = row.get("pages")
    if fmt == "pdf" and pages:
        if row.get("scan_params") or row.get("pair_role") == "scan":
            return pages * CHUNKS_PER_PAGE_SCAN_PDF, "measured:scan-pdf-1.13/page"
        return pages * CHUNKS_PER_PAGE_NATIVE_PDF, "measured:native-pdf-1.46/page"
    if row.get("bucket") == "D":
        try:
            size = os.path.getsize(row["path"])
        except OSError:
            size = 0
        if fmt in ("docx", "doc", "pptx", "xlsx", "eml", "py", "pdf"):
            return CHUNKS_PER_BINARY_DOC, "fallback:binary-container-3.0/doc"
        return max(1.0, math.ceil(size / CHARS_PER_CHUNK)), "calibrated:3098-chars/chunk"
    if fmt in CHUNKS_PER_DOC_BY_FORMAT:
        return CHUNKS_PER_DOC_BY_FORMAT[fmt], f"measured:{fmt}-per-doc"
    return CHUNKS_PER_BINARY_DOC, "fallback:binary-container-3.0/doc"


# --------------------------------------------------------------------------- gates


def _is_scan_row(row: dict) -> bool:
    return bool(
        row.get("pair_role") == "scan"
        or row.get("scan_params")
        or row.get("provenance") == "scan-converted"
        or row.get("scan_of")
    )


def run_gates(
    rows: list[dict],
    sources: Sources,
    expected: Expected,
    *,
    hash_sample: int | None,
    page_ceiling: int,
    doc_page_ceiling: int,
    chunk_ceiling: int,
    arr_ceiling: float,
    expected_d_scan_pages: int | None,
    floors: dict[str, tuple[int, int]],
    waivers: dict[tuple[str, str], dict[str, Any]] | None,
    ws_version: str | None,
    notes: list[str],
) -> list[Gate]:
    gates: list[Gate] = []
    v = lambda ok: "PASS" if ok else "FAIL"  # noqa: E731

    counts: dict[str, int] = {}
    for r in rows:
        counts[r["bucket"]] = counts.get(r["bucket"], 0) + 1

    # G1 total
    gates.append(
        Gate(
            "G1",
            "total document count == target",
            v(len(rows) == expected.total),
            {"actual": len(rows), "target": expected.total, "delta": len(rows) - expected.total},
        )
    )
    # G2 per-bucket
    mism = {b: [counts.get(b, 0), n] for b, n in expected.counts.items() if counts.get(b, 0) != n}
    extra = sorted(set(counts) - set(expected.counts))
    gates.append(
        Gate(
            "G2",
            "per-bucket counts == plan §1.2",
            v(not mism and not extra),
            {"actual": counts, "target": expected.counts, "mismatch": mism, "unknown": extra},
        )
    )
    # G3 duplicate sha256
    seen: dict[str, list[str]] = {}
    for r in rows:
        seen.setdefault(r["sha256"], []).append(r["path"])
    dup_sha = {k: p for k, p in seen.items() if len(p) > 1}
    gates.append(Gate("G3", "zero duplicate sha256", v(not dup_sha), {"duplicates": dup_sha}))
    # G4 duplicate path
    seen_p: dict[str, int] = {}
    for r in rows:
        seen_p[r["path"]] = seen_p.get(r["path"], 0) + 1
    dup_path = {k: n for k, n in seen_p.items() if n > 1}
    gates.append(Gate("G4", "zero duplicate path", v(not dup_path), {"duplicates": dup_path}))
    # G5 existence
    missing = [r["path"] for r in rows if not os.path.exists(r["path"])]
    gates.append(
        Gate(
            "G5",
            "every path exists on disk",
            v(not missing),
            {"missing": missing[:50], "missing_count": len(missing)},
        )
    )
    # G6 re-hash
    if hash_sample == 0:
        gates.append(Gate("G6", "bytes re-hash to declared sha256", "SKIP", {"reason": "disabled"}))
    else:
        present = [r for r in rows if os.path.exists(r["path"])]
        if hash_sample is None:
            subject, mode = present, "full"
        else:
            rng = random.Random(20260801)
            subject = rng.sample(present, min(hash_sample, len(present)))
            mode = f"sample:{len(subject)}"
        t0 = datetime.now(UTC)
        bad: list[str] = []
        unreadable: list[str] = []
        nbytes = 0
        for r in subject:
            # TOCTOU: G5's exists() and this read are two syscalls apart. A file that
            # vanishes or turns unreadable in between is a GATE FAILURE, never a crash
            # and never a silent skip.
            try:
                nbytes += os.path.getsize(r["path"])
                digest = _sha256_file(Path(r["path"]))
            except OSError as e:
                unreadable.append(r["path"])
                notes.append(f"G6: {r['path']} became unreadable mid-gate ({e})")
                continue
            if digest != r["sha256"]:
                bad.append(r["path"])
        secs = (datetime.now(UTC) - t0).total_seconds()
        gates.append(
            Gate(
                "G6",
                "bytes re-hash to declared sha256",
                v(not bad and not unreadable),
                {
                    "mode": mode,
                    "checked": len(subject),
                    "mismatched": bad,
                    "unreadable": unreadable,
                    "bytes_hashed": nbytes,
                    "seconds": round(secs, 2),
                },
            )
        )
    # G7 source_type
    bad_st = [
        {"path": r["path"], "source_type": r.get("source_type")}
        for r in rows
        if r.get("source_type") not in SOURCE_TYPES
    ]
    gates.append(
        Gate(
            "G7",
            "source_type present and in km.source_type",
            v(not bad_st),
            {"invalid": bad_st, "histogram": _hist(rows, "source_type")},
        )
    )
    # G8 language conventions
    lang_bad, lang_deferred = [], []
    for r in rows:
        lang = r.get("language")
        if lang is None:
            if _is_scan_row(r):
                continue  # null pre-OCR BY DESIGN (rubric §7)
            if r["bucket"] == "B":
                lang_deferred.append(r["path"])  # README §6 gap, closed by T-M2
                continue
            lang_bad.append(r["path"])
        elif not isinstance(lang, str) or not lang:
            lang_bad.append(r["path"])
    gates.append(
        Gate(
            "G8",
            "language null only where the plan allows",
            "FAIL" if lang_bad else ("WARN" if lang_deferred else "PASS"),
            {
                "illegal_nulls": lang_bad,
                "deferred_to_T-M2": lang_deferred,
                "null_by_design_scans": sum(
                    1 for r in rows if r.get("language") is None and _is_scan_row(r)
                ),
                "histogram": _hist(rows, "language"),
            },
        )
    )
    # G9 licence (D-14)
    e_rows = [r for r in rows if r["bucket"] == "E"]
    lic = _hist(e_rows, "licence")
    arr = lic.get("all-rights-reserved-local-use-only", 0)
    frac = (arr / len(e_rows)) if e_rows else 0.0
    missing_lic = [r["path"] for r in e_rows if not r.get("licence")]
    invalid_lic = [
        {"path": r["path"], "licence": r.get("licence")}
        for r in e_rows
        if r.get("licence") and r["licence"] not in LICENCES
    ]
    gates.append(
        Gate(
            "G9",
            f"D-14: licence in vocabulary, bucket-E ARR fraction <= {arr_ceiling:.0%}",
            "FAIL" if (frac > arr_ceiling or missing_lic or invalid_lic) else "PASS",
            {
                "bucket_e": len(e_rows),
                "licence_histogram": lic,
                "arr_count": arr,
                "arr_fraction": round(frac, 4),
                "ceiling": arr_ceiling,
                "rows_missing_licence": missing_lic,
                "invalid_licences": invalid_lic,
                "vocabulary": list(LICENCES),
                "note": (
                    "an out-of-vocabulary value would count as NON-ARR and understate the "
                    "fraction, so a typo must fail rather than pass quietly"
                ),
            },
        )
    )
    # G10 rendered pages. §3.2 gate 4 is "computable EXACTLY" — so an UNRESOLVED page
    # count is a gate failure, not a zero. pdf_page_count() returns None on any pdfinfo
    # failure, and rendered_pages() would otherwise score that None as 0 pages: with
    # pdfinfo absent the whole 1,398-page B+E contribution would vanish and the gate would
    # PASS against a ceiling it has 85 pages of headroom on.
    unresolved_pdf = [
        {"path": r["path"], "bucket": r["bucket"]}
        for r in rows
        if (r.get("format") or "").lower() == "pdf" and r.get("pages") is None
    ]
    by_bucket_pages: dict[str, int] = {}
    for r in rows:
        by_bucket_pages[r["bucket"]] = by_bucket_pages.get(r["bucket"], 0) + rendered_pages(r)
    total_pages = sum(by_bucket_pages.values())
    gates.append(
        Gate(
            "G10",
            f"rendered pages <= {page_ceiling} (and every PDF page count resolved)",
            v(total_pages <= page_ceiling and not unresolved_pdf),
            {
                "rendered_pages": total_pages,
                "ceiling": page_ceiling,
                "headroom": page_ceiling - total_pages,
                "by_bucket": by_bucket_pages,
                "unresolved_pdf_rows": unresolved_pdf,
                "unresolved_pdf_count": len(unresolved_pdf),
                "note": (
                    "an unresolved PDF page count means `pdfinfo` failed or is absent — the "
                    "budget below is then an UNDERCOUNT and the gate is vacuous, so it fails"
                ),
            },
        )
    )
    # G11 projected chunks
    by_bucket_chunks: dict[str, float] = {}
    basis_hist: dict[str, int] = {}
    for r in rows:
        c, basis = projected_chunks(r)
        by_bucket_chunks[r["bucket"]] = by_bucket_chunks.get(r["bucket"], 0.0) + c
        basis_hist[basis] = basis_hist.get(basis, 0) + 1
    total_chunks = round(sum(by_bucket_chunks.values()))
    gates.append(
        Gate(
            "G11",
            f"projected chunks <= {chunk_ceiling} (PROJECTION, not a measurement)",
            v(total_chunks <= chunk_ceiling),
            {
                "projected_chunks": total_chunks,
                "ceiling": chunk_ceiling,
                "by_bucket": {k: round(x) for k, x in by_bucket_chunks.items()},
                "basis_histogram": basis_hist,
                "with_bucket_a_measured": round(
                    total_chunks - by_bucket_chunks.get("A", 0.0) + BUCKET_A_MEASURED_CHUNKS
                ),
                "note": (
                    "bucket A's row-level projection is a model re-derivation; §1.2.1 MEASURED "
                    f"{BUCKET_A_MEASURED_CHUNKS} by sha256 join against live km. Both figures "
                    "are reported; neither is a measurement of B/C/D/E."
                ),
            },
        )
    )
    # G12 single-document page ceiling
    over = [
        {"path": r["path"], "pages": r.get("pages")}
        for r in rows
        if (r.get("pages") or 0) > doc_page_ceiling
    ]
    biggest = max(((r.get("pages") or 0), r["path"]) for r in rows) if rows else (0, None)
    gates.append(
        Gate(
            "G12",
            f"no single document > {doc_page_ceiling} pages (Bitwig stays the binder)",
            v(not over),
            {"violations": over, "largest": {"pages": biggest[0], "path": biggest[1]}},
        )
    )
    # G13 bucket-A sha identity vs the smoke manifest
    baseline = {f["sha256"] for f in _read_json(sources.corpus_manifest).get("files", [])}
    got = {r["sha256"] for r in rows if r["bucket"] == "A"}
    gates.append(
        Gate(
            "G13",
            "bucket-A sha256 set byte-identical to the smoke manifest",
            v(got == baseline),
            {
                "baseline": len(baseline),
                "carried": len(got),
                "missing": sorted(baseline - got)[:20],
                "extra": sorted(got - baseline)[:20],
            },
        )
    )
    # G14 worldspec pin
    gates.append(_worldspec_gate(rows, sources, ws_version, notes))
    # G15 declared scan pages == measured pages_emitted
    bad_pages = []
    for r in rows:
        sp = r.get("scan_params") or {}
        emitted = sp.get("pages_emitted")
        if emitted is None:
            continue
        for key in ("pages", "scanned_pages"):
            if r.get(key) is not None and r[key] != emitted:
                bad_pages.append(
                    {"path": r["path"], "field": key, "declared": r[key], "pages_emitted": emitted}
                )
    d5_rows = [r for r in rows if r["bucket"] == "D" and (r.get("scan_params") or {})]
    d5_pages = sum(rendered_pages(r) for r in d5_rows)
    d5_ok = expected_d_scan_pages is None or d5_pages == expected_d_scan_pages
    gates.append(
        Gate(
            "G15",
            "declared scan pages == render-measured pages_emitted (and bucket-D scan total)",
            v(not bad_pages and d5_ok),
            {
                "mismatches": bad_pages,
                "bucket_d_scan_rows": len(d5_rows),
                "bucket_d_scan_pages_measured": d5_pages,
                "bucket_d_scan_pages_expected": expected_d_scan_pages,
                "note": (
                    "asserted against the MEASURED D5 render (90 pages), NOT the plan's ~160 "
                    "page projection for bucket D"
                ),
            },
        )
    )
    # G16 §1.6 floors
    gates.append(_floor_gate(rows, floors, waivers))
    # G17 differential pair integrity
    gates.append(_pair_gate(rows))
    # G18 stage enum
    bad_stage = [
        {"path": r["path"], "stage": r.get("stage")} for r in rows if r.get("stage") not in STAGES
    ]
    gates.append(
        Gate(
            "G18",
            "stage in {crawl, walk, run}",
            v(not bad_stage),
            {"invalid": bad_stage, "histogram": _hist(rows, "stage")},
        )
    )
    # G19 informational-mirror drift (never blocking: intake derives the real tier)
    drift = {}
    for r in rows:
        want = AUTHORITY_TIER.get(r.get("source_type"))
        got = r.get("implied_authority_tier")
        if want is not None and got is not None and got != want:
            key = f"{r['source_type']}:{got}!={want}"
            drift[key] = drift.get(key, 0) + 1
    gates.append(
        Gate(
            "G19",
            "implied_authority_tier mirrors config (INFORMATIONAL — intake derives the real one)",
            "WARN" if drift else "PASS",
            {
                "drift": drift,
                "note": (
                    "implied_authority_tier is an informational mirror only (CLAUDE.md). Bucket-A "
                    "rows are carried verbatim, so pre-existing drift is preserved rather than "
                    "silently rewritten. NEVER blocking."
                ),
            },
        )
    )
    return gates


def _is_eml_row(row: dict) -> bool:
    """An e-mail row, by its format label OR its file extension: the legacy "text" label sits on .eml rows too (G-F1)."""
    label = str(row.get("format") or "").lower()
    return label == "eml" or str(row.get("path") or "").lower().endswith(".eml")


def _row_file(path: object, row_root: Path | None) -> Path:
    """A row's file: an absolute path as it stands, a relative one under ``row_root`` (the repository by default)."""
    p = Path(str(path))
    return p if p.is_absolute() else (row_root or REPO_ROOT) / p


def eml_attachment_names(raw: bytes) -> list[str]:
    """The attachments intake makes documents of, by INTAKE'S OWN RULE (``km.ingest.eml.parse_eml``): every part that
    is not multipart, is not the body part (html preferred, else plain) and carries a filename. A parity test pins
    this against ``parse_eml``; ``email.message.iter_attachments`` is a different rule and is not used."""
    import email
    from email import policy
    from email.message import EmailMessage

    msg = email.message_from_bytes(raw, policy=policy.default)
    if not isinstance(msg, EmailMessage):  # policy.default always builds an EmailMessage
        raise BuildError("the e-mail parser did not return an EmailMessage")
    body_part = msg.get_body(preferencelist=("html", "plain"))
    names: list[str] = []
    for part in msg.walk():
        if part.is_multipart() or part is body_part:
            continue
        filename = part.get_filename()
        if filename:
            names.append(str(filename))
    return names


def eml_attachment_children(rows: list[dict], *, row_root: Path | None = None) -> list[dict]:
    """E-mail rows whose message carries attachments intake unpacks (:func:`eml_attachment_names`).

    Intake unpacks each attachment into its own document, so these ingest as EXTRA documents that are deliberately NOT
    manifest rows (they have no independent sha256 in any fragment). Reported so the run's document count reconciles:
    N manifest rows -> N + attachments ingested documents. A row is an e-mail by its format label or its .eml extension
    (OI-962 / OI-918 EML-A2: the count must be right before promotion). An e-mail file that cannot be read raises
    :class:`BuildError`: a silent skip would undercount.
    """
    out = []
    for r in rows:
        if not _is_eml_row(r):
            continue
        try:
            raw = _row_file(r["path"], row_root).read_bytes()
        except OSError as e:
            raise BuildError(
                f"e-mail row {str(r.get('sha256'))[:16]} cannot be read to count its attachments "
                f"({type(e).__name__})"
            ) from e
        names = eml_attachment_names(raw)
        if names:
            out.append({"path": r["path"], "sha256": r["sha256"], "attachments": names})
    return out


def expected_ingested(rows: list[dict], children: list[dict]) -> int:
    """Rows plus the attachments intake makes documents of."""
    return len(rows) + sum(len(c["attachments"]) for c in children)


def _hist(rows: list[dict], key: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in rows:
        k = r.get(key)
        out[str(k)] = out.get(str(k), 0) + 1
    return dict(sorted(out.items()))


def _worldspec_gate(
    rows: list[dict], sources: Sources, ws_version: str | None, notes: list[str]
) -> Gate:
    """Staleness gate for the W2 renders.

    Authoritative pin: D3/D5 rows carry ``worldspec_sha256`` — the sha256 of
    ``worldspec-w2.json``'s BYTES at render time. ``worldspec_ref``
    (``worldspec-w2.json@<version>``) is human-readable and NOT trustworthy alone: a
    sterilize wave can rewrite the spec in place without touching the version string.
    The gate recomputes the live file's sha256 and FAILs on any mismatch — that failure is
    the DESIGNED signal that D3/D5 must be re-rendered before the freeze.

    Fallback (fragments that carry no ``worldspec_sha256``, e.g. the D1/D2 generated
    manifest, which records only a version): a content hash is pinned to
    ``worldspec-pin.json`` on first run and enforced thereafter.
    """
    refs = sorted({r["worldspec_ref"] for r in rows if r.get("worldspec_ref")})
    # A bucket-D row carrying NEITHER pin mechanism is invisible to this gate: it would be
    # skipped by the fragment-hash branch (no worldspec_sha256) AND by the version branch
    # (no worldspec_ref), so a sterilize wave could leave it stale undetected.
    no_pin = [
        r["path"]
        for r in rows
        if r.get("bucket") == "D" and not r.get("worldspec_ref") and not r.get("worldspec_sha256")
    ]
    detail: dict[str, Any] = {
        "fragment_refs": refs,
        "worldspec": str(sources.worldspec),
        "d_rows_with_no_pin": no_pin,
    }
    if no_pin:
        detail["error"] = (
            f"{len(no_pin)} bucket-D rows carry neither worldspec_ref nor worldspec_sha256 — "
            "they are invisible to BOTH staleness mechanisms. Their fragment must pin the "
            "worldspec before the freeze."
        )
        return Gate("G14", "worldspec pin matches the live spec", "FAIL", detail)
    if not sources.worldspec.exists():
        detail["error"] = "worldspec file missing"
        return Gate("G14", "worldspec pin matches the live spec", "FAIL", detail)

    live = _read_json(sources.worldspec)
    live_version = live.get("version")
    live_hash = _sha256_file(sources.worldspec)
    detail.update({"live_version": live_version, "live_content_sha256": live_hash})

    pinned_versions = {ref.split("@", 1)[1] for ref in refs if "@" in ref}
    detail["pinned_versions"] = sorted(pinned_versions)
    if ws_version:
        pinned_versions.add(ws_version)
        detail["generated_manifest_version"] = ws_version

    if pinned_versions and {live_version} != pinned_versions:
        detail["error"] = (
            f"version mismatch: fragments pin {sorted(pinned_versions)}, live spec is "
            f"{live_version!r} — the renders are stale and must be rebuilt"
        )
        return Gate("G14", "worldspec pin matches the live spec", "FAIL", detail)

    # --- authoritative content pin carried by the fragment rows themselves -------------
    by_fragment: dict[str, set[str]] = {}
    unpinned: dict[str, int] = {}
    for r in rows:
        if not r.get("worldspec_ref"):
            continue
        frag = r.get("fragment") or "manifest-generated.json"
        pinned = r.get("worldspec_sha256")
        if pinned:
            by_fragment.setdefault(frag, set()).add(pinned)
        else:
            unpinned[frag] = unpinned.get(frag, 0) + 1
    detail["content_pin_by_fragment"] = {k: sorted(v) for k, v in by_fragment.items()}
    detail["rows_without_content_pin"] = unpinned

    if by_fragment:
        multi = {k: sorted(v) for k, v in by_fragment.items() if len(v) > 1}
        if multi:
            detail["error"] = (
                f"worldspec_sha256 is not single-valued within a fragment: {multi} — the "
                "fragment mixes renders from two different spec revisions"
            )
            return Gate("G14", "worldspec pin matches the live spec", "FAIL", detail)
        stale = {k: sorted(v)[0] for k, v in by_fragment.items() if sorted(v)[0] != live_hash}
        if stale:
            detail["error"] = (
                "worldspec CONTENT changed since these renders were built "
                f"(fragments pin {stale}, live spec is {live_hash[:12]}…). The D3/D5 files on "
                "disk no longer reflect the spec: REBUILD the renders and re-run T-M1 before "
                "the freeze."
            )
            return Gate("G14", "worldspec pin matches the live spec", "FAIL", detail)
        detail["verified_against"] = "fragment worldspec_sha256 (authoritative)"
        if not unpinned:
            return Gate("G14", "worldspec pin matches the live spec", "PASS", detail)
        # Rows that pin only a version string still need the pin-file fallback, or a
        # sterilize wave that keeps the version would leave THEM silently stale.
        notes.append(
            f"worldspec content pin absent on {sum(unpinned.values())} D rows "
            f"({sorted(unpinned)}) — they pin only the version string, so the pin FILE is their "
            "staleness check."
        )

    pin_path = sources.worldspec_pin
    if pin_path.exists():
        pin = _read_json(pin_path)
        detail["pin_file"] = str(pin_path)
        detail["pinned_content_sha256"] = pin.get("content_sha256")
        if pin.get("version") != live_version or pin.get("content_sha256") != live_hash:
            detail["error"] = (
                "worldspec CONTENT changed since the W2 renders were pinned "
                f"(pinned {pin.get('content_sha256', '')[:12]} v{pin.get('version')} -> live "
                f"{live_hash[:12]} v{live_version}). The renders on disk no longer reflect the "
                "spec: REBUILD the W2 documents (and re-run T-M1) before the freeze."
            )
            return Gate("G14", "worldspec pin matches the live spec", "FAIL", detail)
        return Gate("G14", "worldspec pin matches the live spec", "PASS", detail)

    pin_path.parent.mkdir(parents=True, exist_ok=True)
    pin_path.write_text(
        json.dumps(
            {
                "version": live_version,
                "content_sha256": live_hash,
                "pinned_at": datetime.now(UTC).isoformat(),
                "pinned_by": "eval/tools/build_run_manifest.py (T-M1)",
                "why": (
                    "D3/D5 fragments pin only a version STRING. This file adds the content "
                    "hash so a later sterilize wave that edits the spec in place is detected "
                    "and the renders are rebuilt."
                ),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    detail["pin_file"] = str(pin_path)
    detail["action"] = "PIN CREATED this run — advisory only; enforced from the next run"
    notes.append(
        f"worldspec content pin CREATED at {pin_path} "
        f"({live_hash[:12]}, v{live_version}) — advisory this run."
    )
    return Gate("G14", "worldspec pin matches the live spec", "WARN", detail)


def _floor_gate(
    rows: list[dict],
    floors: dict[str, tuple[int, int]],
    waivers: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> Gate:
    waivers = WAIVED_FLOOR_CELLS if waivers is None else waivers
    measured: dict[tuple[str, str], int] = {}
    projected: dict[tuple[str, str], int] = {}
    for r in rows:
        st = r.get("source_type") or ""
        for table, lang in (
            (measured, r.get("language")),
            (projected, r.get("language") or r.get("language_projected")),
        ):
            if lang in ("en", "ru"):
                table[(st, lang)] = table.get((st, lang), 0) + 1

    def _eval(table):
        out, fails, waived = {}, [], []
        for st, (fe, fr) in floors.items():
            e, ru = table.get((st, "en"), 0), table.get((st, "ru"), 0)
            out[st] = {"en": e, "en_floor": fe, "ru": ru, "ru_floor": fr}
            for lang, got, floor in (("en", e, fe), ("ru", ru, fr)):
                if got >= floor:
                    continue
                w = waivers.get((st, lang))
                if w is not None and got >= int(w["waived_to"]):
                    waived.append(f"{st}.{lang} {got}/{floor} (waived at {w['waived_to']})")
                else:
                    fails.append(f"{st}.{lang} {got}/{floor}")
        return out, fails, waived

    m_tab, m_fail, m_waived = _eval(measured)
    p_tab, p_fail, p_waived = _eval(projected)
    detail = {
        "measured": m_tab,
        "measured_shortfalls": m_fail,
        "measured_waived": m_waived,
        "projected": p_tab,
        "projected_shortfalls": p_fail,
        "projected_waived": p_waived,
        "waivers": {f"{st}.{lang}": dict(w) for (st, lang), w in waivers.items()},
        "projection_basis": (
            "language_projected = the pair's digital-half language (bucket C) or the "
            "fragment's language_declared (D5). Scan rows resolve for real after OCR; "
            "bucket B resolves at T-M2. NOT a filename inference (OI-43)."
        ),
    }
    verdict = "FAIL" if p_fail else ("WARN" if p_waived else "PASS")
    return Gate("G16", "§1.6 source_type x language floors", verdict, detail)


def _pair_gate(rows: list[dict]) -> Gate:
    by_pair: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("differential_pair"):
            by_pair.setdefault(r["differential_pair"], []).append(r)
    orphans, role_bad = [], []
    for pid, members in by_pair.items():
        roles = sorted(m.get("pair_role") for m in members)
        if len(members) != 2:
            orphans.append(
                {"pair_id": pid, "rows": len(members), "paths": [m["path"] for m in members]}
            )
        elif roles != ["digital", "scan"]:
            role_bad.append({"pair_id": pid, "roles": roles})
    stamped = len(by_pair)
    ok = not orphans and not role_bad
    return Gate(
        "G17",
        "every differential pair has exactly one digital + one scan row",
        "PASS" if ok else "FAIL",
        {
            "pairs_stamped": stamped,
            "rows_with_pair": sum(len(m) for m in by_pair.values()),
            "orphan_halves": orphans,
            "bad_roles": role_bad,
        },
    )


# --------------------------------------------------------------------------- build / emit


def build(
    sources: Sources,
    expected: Expected | None = None,
    *,
    hash_sample: int | None = None,
    page_ceiling: int = DEFAULT_PAGE_CEILING,
    doc_page_ceiling: int = DEFAULT_DOC_PAGE_CEILING,
    chunk_ceiling: int = DEFAULT_CHUNK_CEILING,
    arr_ceiling: float = DEFAULT_ARR_FRACTION_CEILING,
    expected_d_scan_pages: int | None = DEFAULT_D_SCAN_PAGES,
    floors: dict[str, tuple[int, int]] | None = None,
    waivers: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> BuildResult:
    expected = expected or Expected()
    notes: list[str] = []

    pairs = load_pairs(sources)
    rows_a = load_bucket_a(sources)
    rows_b = load_bucket_b(sources, pairs)
    rows_c = load_bucket_c(sources, pairs)
    rows_d, ws_version = load_bucket_d(sources)
    rows_e = load_bucket_e(sources)

    rows = rows_a + rows_b + rows_c + rows_d + rows_e

    # Stamp the differential pair onto the halves that live in bucket A (a bucket-B pair's
    # scan half and a bucket-C pair's digital half are both already bucket-A rows).
    by_sha = {r["sha256"]: r for r in rows}
    for pr in pairs:
        if pr.get("excluded"):
            continue
        for role in ("digital", "scan"):
            half = pr[role]
            row = by_sha.get(half["sha256"])
            if row is not None and not row.get("differential_pair"):
                row["differential_pair"] = pr["pair_id"]
                row["pair_role"] = role

    rows.sort(key=lambda r: (r["bucket"], r["path"]))

    gates = run_gates(
        rows,
        sources,
        expected,
        hash_sample=hash_sample,
        page_ceiling=page_ceiling,
        doc_page_ceiling=doc_page_ceiling,
        chunk_ceiling=chunk_ceiling,
        arr_ceiling=arr_ceiling,
        expected_d_scan_pages=expected_d_scan_pages,
        floors=FLOORS if floors is None else floors,
        waivers=waivers,
        ws_version=ws_version,
        notes=notes,
    )

    counts: dict[str, int] = {}
    for r in rows:
        counts[r["bucket"]] = counts.get(r["bucket"], 0) + 1

    children = eml_attachment_children(rows)
    if children:
        notes.append(
            f"{len(children)} .eml rows carry MIME attachments; intake unpacks each into its own "
            f"document, so the run ingests {len(rows) + sum(len(c['attachments']) for c in children)}"
            f" documents from {len(rows)} manifest rows. The children are NOT manifest rows and "
            "must not be counted against the 500 target."
        )

    ok = not any(g.verdict == "FAIL" for g in gates)
    manifest = {
        "manifest_version": 2,
        "staging": True,
        "generated": datetime.now(UTC).isoformat(),
        "generated_by": "eval/tools/build_run_manifest.py (T-M1)",
        "plan": "docs/plans/session-16/2026-07-28-run-corpus-machine-gold-plan.md §3.2",
        "freeze_eligible": ok,
        "freeze_note": (
            "D-10: the corpus freezes at T-M3, not here. This is the STAGING manifest; "
            "eval/real/corpus/manifest.json stays the live [intake].manifest_path until the "
            "pre-run reset promotes this file."
        ),
        "bucket_counts": counts,
        "eml_attachment_children": children,
        "expected_ingested_documents": expected_ingested(rows, children),
        "bucket_sources": {
            "A": str(sources.corpus_manifest),
            "B": f"DERIVED by T-M1 from {sources.pairs} (bucket-B digital halves)",
            "C": f"DERIVED by T-M1 from {sources.pairs} + {sources.scan_manifest}",
            "D": f"{sources.generated_manifest} + {sources.synthetic_fragment_dir}/D*.json",
            "E": f"{sources.e_fragment_dir}/*.json",
        },
        "projection_note": (
            "`pages`/`pages_measurable` are MEASURED (pdfinfo / pages_emitted); 0-page formats "
            "(html/txt/mhtml) carry pages=null, which is the true value, not a backfill gap. "
            "Chunk counts in the report are a PROJECTION under §1.2.1's measured densities and "
            "must be reconciled against actuals in the run scorecard."
        ),
        "gates": [g.as_dict() for g in gates],
        "notes": notes,
        "files": rows,
    }
    return BuildResult(rows=rows, manifest=manifest, gates=gates, notes=notes)


def emit(result: BuildResult, *, out: Path, report_dir: Path) -> None:
    out = Path(out)
    if out.name == "manifest.json":
        raise ValueError(
            f"refuses to write {out}: eval/real/corpus/manifest.json is the LIVE "
            "[intake].manifest_path and is frozen until the smoke completes. T-M1 writes the "
            "staging path manifest-run.json only."
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result.manifest, indent=1, ensure_ascii=False) + "\n", "utf-8")

    report_dir = Path(report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "task": "T-M1",
        "generated": result.manifest["generated"],
        "output_manifest": str(out),
        "ok": result.ok,
        "freeze_eligible": result.manifest["freeze_eligible"],
        "total_rows": len(result.rows),
        "bucket_counts": result.manifest["bucket_counts"],
        "notes": result.notes,
        "next_steps": NEXT_STEPS,
        "gates": [g.as_dict() for g in result.gates],
    }
    (report_dir / "tm1-report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", "utf-8"
    )
    (report_dir / "tm1-report.md").write_text(_markdown(result, out), "utf-8")


#: D-115 C-a: the ONLY two FAILs promote() accepts, each on a rebalance candidate and each by name. There is no flag
#: that skips a gate: any other FAIL, an extra fault or a missing list is refused.
ACCEPT_F1_TEXT_LABEL = (
    "G-F1 re-read with every row labelled 'text' counted by its file extension passes (the legacy-label fault, "
    "rb-m1 REPORT 7.2; D-115 C-a)"
)
ACCEPT_S2_RULED_STAY = "every G-S2 fault is a row of the D-107 C-1/C-2 ruled-stay list, by sha256, with the same faults (D-115 C-a)"
G_S2_STAY_KIND = "km-g-s2-ruled-stay"
G_S2_STAY_VERSION = 1
#: The D-107 ruled-stay list is PINNED (C-a review MAJOR): only the committed file, by sha256 and row count, is read;
#: an edited or other conforming file is refused, so the list can never widen the acceptance.
G_S2_STAY_DEFAULT = REPO_ROOT / "eval" / "real" / "rebalance" / "g-s2-ruled-stay-d107.json"
G_S2_STAY_SHA256 = "f592a7906b3b670bb8a020f359e933552d5c471660b4eb861933db89d8ec2525"
G_S2_STAY_ROWS = 24


def _hex64(v: object) -> bool:
    return isinstance(v, str) and len(v) == 64 and all(c in "0123456789abcdef" for c in v)


def _accept_f1(data: dict, gate: dict) -> tuple[dict | None, str]:
    if not isinstance(data.get("rebalance"), dict):
        return None, "the acceptance applies to a rebalance candidate only"
    detail = gate.get("detail") or {}
    rows = data.get("files") or []
    recorded = {
        g: {f: n for f, n in d.items() if n}
        for g, d in (detail.get("documents_by_format") or {}).items()
    }
    by_label = {
        g: {f: n for f, n in d.items() if n}
        for g, d in _f1_docs(rows, text_label_by_extension=False).items()
    }
    if recorded != by_label or (detail.get("short") or {}) != _f1_short(by_label):
        return None, "the gate record does not match the candidate's rows (counts by format differ)"
    short_ext = _f1_short(_f1_docs(rows, text_label_by_extension=True))
    if short_ext:
        return None, f"still short when 'text' rows are counted by file extension: {short_ext}"
    n_text = sum(1 for r in rows if str(r.get("format") or "").lower() == LEGACY_TEXT_LABEL)
    return {
        "gate": "G-F1",
        "acceptance": ACCEPT_F1_TEXT_LABEL,
        "short_as_recorded": detail.get("short"),
        "short_by_extension": short_ext,
        "text_label_rows": n_text,
    }, ""


def _load_stay_list(path: Path) -> tuple[dict[str, dict] | None, str, str | None]:
    try:
        raw = Path(path).read_bytes()
        doc = json.loads(raw)
    except (OSError, ValueError) as e:
        return None, f"the ruled-stay list {path} cannot be read ({type(e).__name__})", None
    got = hashlib.sha256(raw).hexdigest()
    if got != G_S2_STAY_SHA256:
        return (
            None,
            f"the ruled-stay list {path} is not the pinned list (sha256 {got[:16]} != {G_S2_STAY_SHA256[:16]})",
            None,
        )
    if not isinstance(doc, dict) or doc.get("kind") != G_S2_STAY_KIND:
        return None, f"the ruled-stay list {path}: kind is not {G_S2_STAY_KIND!r}", None
    if doc.get("version") != G_S2_STAY_VERSION:
        return None, f"the ruled-stay list {path}: version is not {G_S2_STAY_VERSION}", None
    if not str(doc.get("ruling") or "").strip():
        return None, f"the ruled-stay list {path}: ruling is blank", None
    rows = doc.get("rows")
    if not isinstance(rows, list):
        return None, f"the ruled-stay list {path}: rows is not a list", None
    out: dict[str, dict] = {}
    for i, r in enumerate(rows):
        ok = (
            isinstance(r, dict)
            and _hex64(r.get("sha256"))
            and str(r.get("ruling") or "").strip()
            and str(r.get("reading") or "").strip()
            and isinstance(r.get("faults"), list)
            and r["faults"]
            and all(isinstance(f, str) and f.strip() for f in r["faults"])
        )
        if not ok:
            return None, f"the ruled-stay list {path}: rows[{i}] is malformed", None
        if r["sha256"] in out:
            return None, f"the ruled-stay list {path}: rows[{i}] repeats a sha256", None
        out[r["sha256"]] = r
    if len(out) != G_S2_STAY_ROWS:
        return (
            None,
            f"the ruled-stay list {path} has {len(out)} rows, the pinned list {G_S2_STAY_ROWS}",
            None,
        )
    return out, "", got


def _accept_s2(data: dict, gate: dict, stay_list: Path | None) -> tuple[dict | None, str]:
    if not isinstance(data.get("rebalance"), dict):
        return None, "the acceptance applies to a rebalance candidate only"
    if stay_list is None:
        return None, "no ruled-stay list given (--g-s2-stay-list)"
    listed, why, list_sha = _load_stay_list(stay_list)
    if listed is None:
        return None, why
    detail = gate.get("detail") or {}
    faulty = detail.get("faulty")
    if not isinstance(faulty, list) or not faulty or detail.get("faulty_count") != len(faulty):
        return None, "the gate record does not list every faulted row (faulty_count != len(faulty))"
    by_path: dict[str, list[str]] = {}
    for r in data.get("files") or []:
        by_path.setdefault(str(r.get("path")), []).append(str(r.get("sha256")))
    for f in faulty:
        shas = by_path.get(str(f.get("path")), [])
        if len(shas) != 1:
            return None, "a faulted row is not exactly one row of the candidate"
        sha = shas[0]
        if sha not in listed:
            return None, f"row {sha[:16]} is not on the ruled-stay list"
        if list(f.get("faults") or []) != list(listed[sha]["faults"]):
            return None, f"row {sha[:16]}: its faults differ from the ruled-stay list's"
    return {
        "gate": "G-S2",
        "acceptance": ACCEPT_S2_RULED_STAY,
        "accepted_rows": len(faulty),
        "stay_list": str(stay_list),
        "stay_list_sha256": list_sha,
        "stay_list_rows": len(listed),
    }, ""


#: OI-962 (D-240 MINOR-1 / NIT-3 / NIT-5): the promotion names the approved list by the sha256 of its bytes and by the
#: record that approved it; the header must count the rows; every row's file must exist and hash to its sha256.
APPROVAL_MIN_CHARS = 8


def _header_problems(data: dict, rows: list[dict]) -> list[str]:
    """OI-906 (1): the header's ``bucket_counts`` equals the rows' own count, per bucket and in total."""
    recorded = data.get("bucket_counts")
    if not isinstance(recorded, dict):
        return ["the header carries no bucket_counts"]
    actual: dict[str, int] = {}
    for r in rows:
        b = r.get("bucket")
        if not isinstance(b, str) or not b:
            return [f"row {str(r.get('sha256'))[:16]} has no bucket"]
        actual[b] = actual.get(b, 0) + 1
    if recorded == actual:
        return []
    diff = {
        b: {"header": recorded.get(b, 0), "rows": actual.get(b, 0)}
        for b in sorted(set(recorded) | set(actual))
        if recorded.get(b, 0) != actual.get(b, 0)
    }
    total = sum(v for v in recorded.values() if isinstance(v, int))
    return [f"the header counts {total} rows where the file holds {len(rows)} (by bucket: {diff})"]


def _row_problems(rows: list[dict], row_root: Path | None) -> list[str]:
    """NIT-5: one row per sha256 and per path; each row's file exists and its bytes hash to the row's sha256. Only
    counts and sha256 prefixes are printed (LANE.09)."""
    problems: list[str] = []
    seen_sha: set[str] = set()
    seen_path: set[str] = set()
    missing: list[str] = []
    mismatch: list[str] = []
    for i, r in enumerate(rows):
        sha, path = r.get("sha256"), r.get("path")
        if not _hex64(sha) or not isinstance(path, str) or not path:
            problems.append(f"files[{i}] has no lower-case 64-hex sha256 or no path")
            continue
        assert isinstance(sha, str)
        if sha in seen_sha:
            problems.append(f"row {sha[:16]} appears twice")
        if path in seen_path:
            problems.append(f"files[{i}] ({sha[:16]}) repeats another row's path")
        seen_sha.add(sha)
        seen_path.add(path)
        f = _row_file(path, row_root)
        if not f.is_file():
            missing.append(sha[:16])
        elif _sha256_file(f) != sha:
            mismatch.append(sha[:16])
    if missing:
        problems.append(f"{len(missing)} row file(s) missing (first: {missing[:3]})")
    if mismatch:
        problems.append(
            f"{len(mismatch)} row file(s) do not hash to their sha256 (first: {mismatch[:3]})"
        )
    return problems


def promote(
    staged: Path,
    live: Path,
    *,
    expect_sha256: str,
    approval: str,
    g_s2_stay_list: Path | None = None,
    row_root: Path | None = None,
) -> dict:
    """Copy the staging manifest over the live one — but ONLY if it is fit.

    D-10 freezes the corpus at T-M3 and `source_type` is permanent with no re-ingest path,
    so promotion is the irreversible step. `km.ingest.manifest.load_manifest` reads neither
    ``staging`` nor ``freeze_eligible``: it will happily serve a manifest that failed every
    gate. This guard is therefore the ONLY machine enforcement of the freeze discipline —
    header text plus care is not enforcement.

    Raises :class:`PromotionRefused` (leaving ``live`` untouched, no backup written) when the staged manifest is not
    freeze-eligible or any gate FAILed. WARN gates do not block.

    D-115 C-a: on a rebalance candidate exactly two FAILs are accepted, each by name and recorded under
    ``promotion_acceptances``: G-F1 when its re-read with "text"-labelled rows counted by file extension passes
    (:func:`_accept_f1`), and G-S2 when every faulted row is on the D-107 ruled-stay list ``g_s2_stay_list`` with the
    same faults (:func:`_accept_s2`). Every other FAIL is refused, as before.

    OI-962 (D-240 review): ``expect_sha256`` is the full sha256 of the approved list's bytes — the bytes read, hashed
    and parsed here are one read, so the promotion proves which file it promoted (``promoted_from_sha256``; it also
    covers MINOR-2, a G-S2 record edited after the build). ``approval`` names the record that approved the list (its
    ruling / decision and records commit), written as ``promoted_approval``. The header's bucket counts must equal the
    rows (OI-906), every row's file must exist and hash to its sha256 (NIT-5; a relative path resolves under
    ``row_root``, the repository by default), and ``expected_ingested_documents`` / ``eml_attachment_children`` are
    RECOUNTED over the rows by intake's attachment rule (the staged values are kept under ``promotion_recount``).
    ``files`` and ``gates`` are written unchanged.
    """
    staged, live = Path(staged), Path(live)
    want = str(expect_sha256 or "").strip()
    if not _hex64(want):
        raise PromotionRefused(
            "expect_sha256 must be the FULL lower-case 64-hex sha256 of the approved list's bytes (a prefix is refused)"
        )
    why_approval = str(approval or "").strip()
    if len(why_approval) < APPROVAL_MIN_CHARS:
        raise PromotionRefused(
            "approval must name the record that approved this list (its ruling / decision and records commit)"
        )
    try:
        raw = staged.read_bytes()
    except OSError as e:
        raise BuildError(f"unreadable: {staged} ({e})") from e
    got = hashlib.sha256(raw).hexdigest()
    if got != want:
        raise PromotionRefused(
            f"refusing to promote {staged}: its sha256 {got[:16]}... is not the approved list's {want[:16]}..."
        )
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as e:
        raise BuildError(f"not valid JSON: {staged} ({e})") from e
    if not isinstance(data, dict) or not isinstance(data.get("files"), list):
        raise PromotionRefused(f"refusing to promote {staged}: it holds no files[] list")

    gates = data.get("gates", [])
    failed = [g["gate_id"] for g in gates if g.get("verdict") == "FAIL"]
    acceptances: list[dict] = []
    problems: list[str] = []
    for g in gates:
        if g.get("verdict") != "FAIL":
            continue
        if g["gate_id"] == "G-F1":
            acc, why = _accept_f1(data, g)
        elif g["gate_id"] == "G-S2":
            acc, why = _accept_s2(data, g, g_s2_stay_list)
        else:
            acc, why = None, "no acceptance exists for this gate"
        if acc is None:
            problems.append(f"{g['gate_id']}: {why}")
        else:
            acceptances.append(acc)
    if problems:
        raise PromotionRefused(
            f"refusing to promote {staged} -> {live}: {len(failed)} gate(s) FAILED "
            f"({', '.join(failed)}); not accepted: {'; '.join(problems)}. Fix them and re-run the "
            "build; a failing manifest that becomes [intake].manifest_path writes a PERMANENT "
            "source_type with no re-ingest path (D-10)."
        )
    if not data.get("freeze_eligible") and not failed:
        raise PromotionRefused(
            f"refusing to promote {staged} -> {live}: freeze_eligible is not true. Only a "
            "manifest whose every gate passed may become the live [intake].manifest_path."
        )
    rows = data["files"]
    checks = _header_problems(data, rows) + _row_problems(rows, row_root)
    if checks:
        raise PromotionRefused(f"refusing to promote {staged} -> {live}: {'; '.join(checks)}")
    children = eml_attachment_children(rows, row_root=row_root)

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    if live.exists():
        backup = live.with_name(f"{live.name}.pre-promote-{stamp}")
        backup.write_bytes(live.read_bytes())

    data["promotion_recount"] = {
        "rule": "rows + the attachments intake unpacks (eml_attachment_names; OI-962, OI-918 EML-A2)",
        "staged_expected_ingested_documents": data.get("expected_ingested_documents"),
        "staged_eml_attachment_parents": len(data.get("eml_attachment_children") or []),
        "eml_attachment_parents": len(children),
        "attachments": sum(len(c["attachments"]) for c in children),
    }
    data["eml_attachment_children"] = children
    data["expected_ingested_documents"] = expected_ingested(rows, children)
    data["staging"] = False
    data["promotion_acceptances"] = acceptances
    data["promoted_with_acceptances"] = bool(acceptances)
    # NIT-3: freeze_eligible and the FAIL rows stay as the build wrote them; this says the promotion accepted them
    data["freeze_eligible_by_acceptance"] = bool(acceptances) and not data.get("freeze_eligible")
    data["promoted_from"] = str(staged)
    data["promoted_from_sha256"] = got
    data["promoted_approval"] = why_approval
    data["promoted_rows_verified"] = len(rows)
    data["promoted_at"] = datetime.now(UTC).isoformat()
    live.parent.mkdir(parents=True, exist_ok=True)
    live.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return data


def _markdown(result: BuildResult, out: Path) -> str:
    icon = {"PASS": "PASS", "FAIL": "**FAIL**", "WARN": "WARN", "SKIP": "SKIP"}
    lines = [
        "# T-M1 — run staging manifest build report",
        "",
        f"- generated: `{result.manifest['generated']}`",
        f"- output: `{out}`",
        f"- rows: **{len(result.rows)}**  (target {BUCKET_TOTAL})",
        f"- overall: **{'PASS' if result.ok else 'FAIL'}**  "
        f"(freeze_eligible = {result.manifest['freeze_eligible']})",
        "",
        "## Bucket arithmetic",
        "",
        "| bucket | rows | target | delta | source |",
        "|---|---:|---:|---:|---|",
    ]
    counts = result.manifest["bucket_counts"]
    for b in sorted(set(counts) | set(BUCKET_TARGETS)):
        got, tgt = counts.get(b, 0), BUCKET_TARGETS.get(b, 0)
        lines.append(
            f"| {b} | {got} | {tgt} | {got - tgt:+d} | "
            f"{result.manifest['bucket_sources'].get(b, '')} |"
        )
    lines += [
        f"| **Σ** | **{len(result.rows)}** | **{BUCKET_TOTAL}** | "
        f"**{len(result.rows) - BUCKET_TOTAL:+d}** | |",
        "",
        "## Gates",
        "",
        "| gate | check | verdict |",
        "|---|---|---|",
    ]
    for g in result.gates:
        lines.append(f"| {g.gate_id} | {g.name} | {icon.get(g.verdict, g.verdict)} |")
    lines += ["", "## Gate detail", ""]
    for g in result.gates:
        lines += [
            f"### {g.gate_id} — {g.name}  ({g.verdict})",
            "",
            "```json",
            json.dumps(g.detail, indent=2, ensure_ascii=False)[:6000],
            "```",
            "",
        ]
    if result.notes:
        lines += ["## Notes", ""] + [f"- {n}" for n in result.notes] + [""]
    lines += ["## Next steps (evidence paths, not reminders)", ""]
    for key, text in NEXT_STEPS.items():
        lines += [f"**{key}** — {text}", ""]
    return "\n".join(lines)


def _main_promote(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="build_run_manifest.py promote")
    ap.add_argument("--staged", type=Path, default=REPO_ROOT / "eval/real/corpus/manifest-run.json")
    ap.add_argument("--live", type=Path, default=REPO_ROOT / "eval/real/corpus/manifest.json")
    ap.add_argument(
        "--g-s2-stay-list",
        type=Path,
        default=G_S2_STAY_DEFAULT,
        help="the D-107 ruled-stay list (D-115 C-a), pinned by sha256: G-S2 faults of exactly these rows are accepted",
    )
    ap.add_argument(
        "--expect-sha256",
        required=True,
        help="the FULL sha256 of the approved list's bytes (OI-962); any other file is refused",
    )
    ap.add_argument(
        "--approval",
        required=True,
        help="the record that approved the list: its ruling / decision and records commit (OI-962)",
    )
    ap.add_argument(
        "--row-root",
        type=Path,
        default=REPO_ROOT,
        help="where a row's relative path resolves (default: this checkout)",
    )
    args = ap.parse_args(argv)
    try:
        promote(
            args.staged,
            args.live,
            expect_sha256=args.expect_sha256,
            approval=args.approval,
            g_s2_stay_list=args.g_s2_stay_list,
            row_root=args.row_root,
        )
    except (PromotionRefused, BuildError) as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    print(f"promoted {args.staged} -> {args.live}")
    print("Reminder: restart workers after promotion — they cache the loaded manifest.")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "promote":
        return _main_promote(argv[1:])
    if argv and argv[0] == "stage-acquisition":
        return _main_stage(argv[1:])
    if argv and argv[0] == "stage-rebalance":
        return _main_stage_rebalance(argv[1:])
    if argv and argv[0] == "rebuild":
        return _main_rebuild(argv[1:])

    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--out", type=Path, default=REPO_ROOT / "eval/real/corpus/manifest-run.json")
    ap.add_argument("--report-dir", type=Path, default=REPO_ROOT / "eval/reports/session-20/tm1")
    ap.add_argument(
        "--hash-sample",
        type=int,
        default=None,
        help="re-hash only N files (default: ALL); 0 disables the gate",
    )
    ap.add_argument("--page-ceiling", type=int, default=DEFAULT_PAGE_CEILING)
    ap.add_argument("--doc-page-ceiling", type=int, default=DEFAULT_DOC_PAGE_CEILING)
    ap.add_argument("--chunk-ceiling", type=int, default=DEFAULT_CHUNK_CEILING)
    args = ap.parse_args(argv)

    result = build(
        Sources(),
        Expected(),
        hash_sample=args.hash_sample,
        page_ceiling=args.page_ceiling,
        doc_page_ceiling=args.doc_page_ceiling,
        chunk_ceiling=args.chunk_ceiling,
    )
    emit(result, out=args.out, report_dir=args.report_dir)

    for g in result.gates:
        print(f"{g.verdict:5s} {g.gate_id:4s} {g.name}")
    print(f"\nrows={len(result.rows)} buckets={result.manifest['bucket_counts']}")
    print(f"manifest -> {args.out}\nreport   -> {args.report_dir}")
    return 0 if result.ok else 1


# ---------------------------------------------------------------- W8-3 incremental staging
#
# `build()` above is a ONE-SHOT 500-document merge: `load_bucket_a` re-stamps every row of the
# LIVE manifest as bucket "A" and `build` then re-adds B/C/D/E from their fragments, so re-running
# it against today's promoted 669-row manifest produces 1,044 rows with 375 duplicate shas and
# nine failing gates (`deferred-items.md:116`). It is not the first incremental append either:
# buckets F, T4 and L were each appended by their own tool (`oi190_manifest_author.py`,
# `t4_manifest_author.py`, `other_lang_check.py --merge-manifest`), none of which ran a gate.
#
# `stage_acquisition` is the fourth such path and the FIRST that gates: it reads the promoted
# rows VERBATIM (no re-bucketing), applies an explicit supersede map, appends the W8-3 fragments
# and runs G1-G6 plus the lane-local licence gate G-L1 over the union. It writes a STAGING file;
# promotion stays W8-5's act through `promote()`, which is untouched.

#: The W8-3 acquisition's buckets. "ZH" = the zh set (tracks 1, 1-en, 2); "TU" = the de/es/other
#: top-up, which D0-4 rules into a NEW corpus-prep directory; "OI333" = the two re-materialised
#: MediaWiki articles, which are neither (one is Russian, one English) and must not be counted as
#: zh-set files by anyone reading the bucket.
W8_3_BUCKETS: tuple[str, ...] = ("ZH", "TU", "OI333")

#: Session 110 lane CP (owner rulings R-110-5 / R-110-6): the retrieval-language top-up (new es and zh documents
#: plus their English originals) in the NEW corpus-prep directory s110-top-up/. A bucket of its own, never "TU":
#: the W8-3 buckets are closed acquisitions whose counts the promoted manifest already records.
S110_BUCKETS: tuple[str, ...] = ("S110",)

#: Session 116 lane ACQ (owner rulings R-116-7/8/9, list approved R-116-34): the hydro / seismo genre top-up, the
#: original-zh paper / standard / textbook rows and the original-es rows, in the NEW corpus-prep directory
#: s116-top-up/. A bucket of its own for the same reason as S110: earlier acquisitions stay closed.
S116_BUCKETS: tuple[str, ...] = ("S116",)

#: Session 127 lane CODESPLIT (OI-606 / R-122-34; R-126-9 into km now; list approved R-127-6): the 29 code-bearing
#: MDN / React / Kubernetes html pages for the prose/code split measurement, staged from /srv/km/intake-staging/
#: codesplit-s127/. A bucket of its own for the same reason as S110 / S116: earlier acquisitions stay closed.
S127C_BUCKETS: tuple[str, ...] = ("S127C",)

#: Session 128 lane FIGPILOT (R-127-9; scope R-128-3): the figure-transcription pilot's eight page-subset PDFs cut from four
#: public EIA / Bank of Russia documents (P1-P4 x tranche A/B), staged from /srv/km/intake-staging/figpilot-s128/. A bucket
#: of its own for the same reason as S127C.
S128F_BUCKETS: tuple[str, ...] = ("S128F",)

#: Session 128 lane O608PILOT (R-127-10; list approved R-128-4): the OI-608 pilot's 35 primary + 6 spare PDFs, staged from
#: /srv/km/intake-staging/oi608-s128/. Rows only in session 128 (the pilot runs the figure step outside km); the documents
#: join the next full ingest. A bucket of its own, separate from S128F: two pilots, two acquisitions.
S128O_BUCKETS: tuple[str, ...] = ("S128O",)

#: Session 128 lane FIGCHECK Part 2 (R-128-7 (4): the figure number check's gap documents): born-digital statistical
#: compendia with labelled VECTOR figures, screened with B1 itself (eval/tools/figcheck/screen.py), staged from
#: /srv/km/intake-staging/figcheck-s128/ and INGESTED in full so their claims exist. A bucket of its own: a third acquisition.
S128FC_BUCKETS: tuple[str, ...] = ("S128FC",)

#: Session 128 lane V2 (R-128-7 (2): the OI-608 validation's batch-1 acquisition, list eval/reports/session-128/v608/
#: CANDIDATES-v608.txt): 292 PDFs staged from /srv/km/intake-staging/v608-s128/. Rows only (the validation runs the figure
#: step outside km, leg L-608V); every acquired document joins the next full ingest. A bucket of its own: a fourth
#: session-128 acquisition, separate from the pilot's S128O.
S128V_BUCKETS: tuple[str, ...] = ("S128V",)

#: Session 129 lane OI629 (OI-629, owner ruling R-129-8): the zh OCR-differential (d) redesign's ARM scan halves — a light-tier
#: and a severe-tier render of the SAME pages of 17 held zh sources (eval/tools/oi629/), staged from
#: /srv/km/intake-staging/oi629-s129/. Rows only differential_pair None / pair_role 'scan' (the zh pack's shape); joined by the
#: sibling registry eval/real/gold/ocr-differential-zh-oi629, never by manifest pair ids. Two promotions (pilot, then test on
#: GO), one bucket. A bucket of its own: an instrument acquisition, separate from every earlier one.
S129Z_BUCKETS: tuple[str, ...] = ("S129Z",)

#: Session 129 lane CODESPLIT (OI-606 / R-122-34; R-127-6 ordered an original-language top-up after the OI-630 converter fix;
#: list approved R-129-11): ten ORIGINAL-Russian ru Wikibooks code pages (CC BY-SA 4.0) for the prose/code split measurement,
#: staged from /srv/km/intake-staging/codesplit-s129/ and INGESTED. A bucket of its own: earlier acquisitions stay closed.
S129C_BUCKETS: tuple[str, ...] = ("S129C",)

#: Session 142 lane fa-manifest (plan lane C1, OI-857; owner rulings R-141b-14 / R-141b-22, list approval = plan Q6): the
#: session-141b FA-STAGE Farsi set — Persian and Dari documents (Dari is labelled `fa`, the dialect in the row's notes) and the
#: English siblings of the parallel reports — fetched under eval/reports/session-141b/fa-staging/ (FETCH-LEDGER.tsv carries each
#: row's G-L1 verdict). Named like "ZH" (the first set of a language), and like it the bucket holds that set's English siblings,
#: so nobody reading the bucket may count it as fa documents: count by `language`. Every row is claim-eligible; a translation
#: row (`claim_eligible` false + a translation link) is NOT part of this bucket. A later Farsi top-up takes a bucket of its own.
FA_BUCKETS: tuple[str, ...] = ("FA",)

#: Session 142 corpus rebalance (plan step H-M0.7; docs/plans/session-142/corpus-rebalance-plan.md section 6). Every
#: rebalance bucket stages ONLY with the rebalance inputs (`Rebalance`: the held-out list at least), which add the
#: group stamp and the gates of `rebalance_gates`; its rows are held to "the terms are recorded" (G-L2), never to G-L1.
#: S142X — EXCERPTS of documents over the 60-pe cap, made by eval/tools/excerpt (R-142-30 / R-142-31; plan step M0.8).
#:   Every row carries its record under the key `excerpt` and `derived_from` = the parent's sha256; gate G-X1 reads
#:   them. The parents are held out, never rows beside their excerpt. (Name and gate as the excerpt lane proposed.)
S142X_BUCKETS: tuple[str, ...] = ("S142X",)
#: S142R — NEW simulated renders (plan step M1.5): each row carries `language_declared`, `scan_params.degradation_tier`
#:   (the renderer's vocabulary) and `scan_params.source_sha256` = its held-out original (R-142-38 / R-142-39).
S142R_BUCKETS: tuple[str, ...] = ("S142R",)
#: S142S — ADDED synthetic documents (plan step M1.6; R-142-43 / R-142-44): capped by gate G-Y1.
S142S_BUCKETS: tuple[str, ...] = ("S142S",)
#: S142B<n> — one bucket per APPROVED acquisition batch (R-142-46 clause 1), n = the batch number. A batch bucket is
#: staged from one fragment once; a later batch takes the next number.
REBALANCE_BATCH_MAX = 30
S142B_BUCKETS: tuple[str, ...] = tuple(f"S142B{n}" for n in range(1, REBALANCE_BATCH_MAX + 1))
REBALANCE_BUCKETS: tuple[str, ...] = S142X_BUCKETS + S142R_BUCKETS + S142S_BUCKETS + S142B_BUCKETS

#: Every bucket a staging fragment may carry. `load_fragment` refuses any other value.
STAGING_BUCKETS: tuple[str, ...] = (
    W8_3_BUCKETS
    + S110_BUCKETS
    + S116_BUCKETS
    + S127C_BUCKETS
    + S128F_BUCKETS
    + S128O_BUCKETS
    + S128FC_BUCKETS
    + S128V_BUCKETS
    + S129Z_BUCKETS
    + S129C_BUCKETS
    + FA_BUCKETS
    + REBALANCE_BUCKETS
)

#: Keys a fragment row must carry beyond the §3.2 row shape, so a staged row is self-evidencing.
#: `licence_clause` is G-L1's subject: a VERBATIM quote of the term that permits a local copy.
FRAGMENT_REQUIRED_KEYS: tuple[str, ...] = (
    "path",
    "sha256",
    "source_type",
    "bucket",
    "provenance",
    "language",
    "licence",
    "licence_terms_url",
    "licence_clause",
)


class StagingRefused(RuntimeError):
    """The fragments cannot be staged onto the promoted manifest."""


def _render_language_unknowable(bucket: object, row: dict) -> bool:
    """rb-manifest open point O12, decided D-107 C-4 (review folds D-112 A-1/A-2): a NEW simulated render keeps
    `language` null (unknowable before OCR; RENDER-ROW-SCHEMA.txt, as every legacy scan row) when the row and its
    fragment are in bucket S142R, it carries its renderer tier and its `language_declared` is in one of the six groups.
    Null means absent or None: a blank string is refused. Every other row still needs `language`."""
    return (
        row.get("language") is None
        and bucket in S142R_BUCKETS
        and row.get("bucket") in S142R_BUCKETS
        and render_tier(row) is not None
        and language_group(_lang_code(row.get("language_declared"))) is not None
    )


def load_fragment(path: Path) -> dict:
    """Read one acquisition fragment.

    Shape::

        {"bucket": "ZH", "provenance": "w8-3-zh", "target": 52,
         "supersede": {"<old sha256>": "<new sha256>"},
         "rows": [ {...§3.2 row...}, ... ]}

    ``supersede`` is EXPLICIT and keyed by sha (R2-NOTE-5): never a path match and never a
    provenance match, because both would silently take rows nobody named.
    """
    data = _read_json(Path(path))
    if not isinstance(data, dict):
        raise StagingRefused(f"{path}: fragment is not an object")
    bucket = data.get("bucket")
    if bucket not in STAGING_BUCKETS:
        known = ", ".join(b for b in STAGING_BUCKETS if b not in S142B_BUCKETS)
        raise StagingRefused(
            f"{path}: bucket {bucket!r} is not one of the staging buckets ({known}, "
            f"S142B1..S142B{REBALANCE_BATCH_MAX})"
        )
    rows = data.get("rows")
    if not isinstance(rows, list):
        raise StagingRefused(f"{path}: fragment carries no rows[]")
    out_rows = []
    for i, r in enumerate(rows):
        if not isinstance(r, dict):
            raise StagingRefused(f"{path}: rows[{i}] is not an object")
        missing = [k for k in FRAGMENT_REQUIRED_KEYS if not str(r.get(k) or "").strip()]
        exempt = "language" in missing and _render_language_unknowable(bucket, r)
        if exempt:
            missing.remove("language")
        if missing:
            raise StagingRefused(f"{path}: rows[{i}] ({r.get('path')}) is missing {missing}")
        if r["bucket"] != bucket:
            raise StagingRefused(
                f"{path}: rows[{i}] says bucket {r['bucket']!r}, fragment says {bucket!r}"
            )
        if r["source_type"] not in SOURCE_TYPES:
            raise StagingRefused(
                f"{path}: rows[{i}] source_type {r['source_type']!r} is not in the km enum"
            )
        row = _merge_row(_blank_row(), r)
        if exempt:
            row["language"] = None  # D-112 A-1: the loaded row says null, never a blank
        row.setdefault("stage", "w8-3")
        if row.get("planted_anomalies") is None:
            row["planted_anomalies"] = []
        out_rows.append(row)
    supersede = data.get("supersede") or {}
    if not isinstance(supersede, dict):
        raise StagingRefused(f"{path}: supersede is not an object")
    return {
        "path": str(path),
        "bucket": bucket,
        "provenance": data.get("provenance") or bucket,
        "target": data.get("target"),
        "supersede": supersede,
        "rows": out_rows,
    }


def stage_gates(
    rows: list[dict],
    new_rows: list[dict],
    expected_counts: dict[str, int],
    expected_total: int,
    *,
    notes: list[str],
) -> list[Gate]:
    """G1-G6 over the union, with the same meanings as :func:`run_gates`, plus G-L1.

    G6 hashes the NEW rows at full strength; the promoted rows are skipped with that stated —
    they were hashed when they were promoted and re-reading 669 files here would buy nothing a
    sha mismatch on a file this lane did not touch could not already be read from a live
    `manifest-check`.
    """
    gates: list[Gate] = []
    v = lambda ok: "PASS" if ok else "FAIL"  # noqa: E731

    counts: dict[str, int] = {}
    for r in rows:
        counts[r["bucket"]] = counts.get(r["bucket"], 0) + 1

    gates.append(
        Gate(
            "G1",
            "total document count == promoted + acquired",
            v(len(rows) == expected_total),
            {"actual": len(rows), "target": expected_total, "delta": len(rows) - expected_total},
        )
    )
    mism = {b: [counts.get(b, 0), n] for b, n in expected_counts.items() if counts.get(b, 0) != n}
    extra = sorted(set(counts) - set(expected_counts))
    gates.append(
        Gate(
            "G2",
            "per-bucket counts == promoted buckets carried + the W8-3 targets",
            v(not mism and not extra),
            {"actual": counts, "target": expected_counts, "mismatch": mism, "unknown": extra},
        )
    )
    seen: dict[str, list[str]] = {}
    for r in rows:
        seen.setdefault(r["sha256"], []).append(r["path"])
    dup_sha = {k: p for k, p in seen.items() if len(p) > 1}
    gates.append(Gate("G3", "zero duplicate sha256", v(not dup_sha), {"duplicates": dup_sha}))

    seen_p: dict[str, int] = {}
    for r in rows:
        seen_p[r["path"]] = seen_p.get(r["path"], 0) + 1
    dup_path = {k: n for k, n in seen_p.items() if n > 1}
    gates.append(Gate("G4", "zero duplicate path", v(not dup_path), {"duplicates": dup_path}))

    missing = [r["path"] for r in rows if not os.path.exists(r["path"])]
    gates.append(
        Gate(
            "G5",
            "every path exists on disk",
            v(not missing),
            {"missing": missing[:50], "missing_count": len(missing)},
        )
    )

    bad_hash: list[dict] = []
    unreadable: list[str] = []
    for r in new_rows:
        try:
            actual = _sha256_file(Path(r["path"]))
        except OSError as e:
            unreadable.append(f"{r['path']} ({e})")
            continue
        if actual != r["sha256"]:
            bad_hash.append({"path": r["path"], "declared": r["sha256"], "actual": actual})
    gates.append(
        Gate(
            "G6",
            "acquired bytes re-hash to the declared sha256 (full strength on new rows)",
            v(not bad_hash and not unreadable),
            {
                "checked": len(new_rows),
                "mismatched": bad_hash,
                "unreadable": unreadable,
                "promoted_rows_skipped": len(rows) - len(new_rows),
            },
        )
    )

    # G-L1: the uniform licence gate (owner's S15 condition, generalised by controller ruling). Since session 142
    # (R-142-46 clause 3: "no licence check gates" a rebalance row; "terms are recorded, never judged") it judges the
    # new rows of the earlier buckets only; a rebalance bucket's rows are G-L2's (`rebalance_gates`).
    judged = [r for r in new_rows if r.get("bucket") not in REBALANCE_BUCKETS]
    no_clause = [r["path"] for r in judged if not str(r.get("licence_clause") or "").strip()]
    no_url = [r["path"] for r in judged if not str(r.get("licence_terms_url") or "").strip()]
    bad_vocab = sorted({str(r.get("licence")) for r in judged if r.get("licence") not in LICENCES})
    notice_rows, inconsistent = 0, []
    for r in judged:
        is_notice = r.get("licence_clause_source") == LICENCE_CLAUSE_SOURCE_NOTICE
        if "licence_grant_located" not in r and not is_notice:
            continue  # pre-session-128 fragments: no claim made either way
        grant = r.get("licence_grant_located")
        ok = isinstance(grant, bool) and (
            (grant is True and not is_notice)
            or (
                grant is False
                and is_notice
                and r.get("licence") == "all-rights-reserved-local-use-only"
            )
        )
        if not ok:
            inconsistent.append(r["path"])
        elif is_notice:
            notice_rows += 1
    gates.append(
        Gate(
            "G-L1",
            "every acquired row carries a verbatim licence clause, a terms URL and a D-14 licence",
            v(not no_clause and not no_url and not bad_vocab and not inconsistent),
            {
                "rows_without_clause": no_clause,
                "rows_without_terms_url": no_url,
                "licence_values_outside_D14": bad_vocab,
                "D14_vocabulary": list(LICENCES),
                # a NOTICE (no grant located) is admitted as the clause only under ARR with the row saying so
                "rows_clause_is_notice_not_grant": notice_rows,
                "rows_notice_encoding_inconsistent": inconsistent,
                "rebalance_rows_left_to_G-L2": len(new_rows) - len(judged),
            },
        )
    )
    if bad_vocab:
        notes.append(
            "G-L1: `licence` is D-14's CLOSED vocabulary; keep the SPDX id in `licence_terms_url` "
            "/ `licence_clause` and map the permission to the nearest D-14 value."
        )

    # G-X1 (session 142, plan step M0.8; R-142-30 / R-142-31). The excerpt lane's handoff patch 01, applied by lane
    # rb-manifest. The body is the excerpt tool's own code (tested there: tests/unit/eval_tools/test_excerpt_cli.py).
    # What it checks, and from what:
    #   (a) EVERY row of the union that carries `excerpt`, from the ROW alone (no file is read): the row agrees with its
    #       record (sha256, derived_from, format, pages for a PDF); the record's range is well-formed; the record's pe is above 0
    #       and within 60; it is its parent's only excerpt; its parent is not a row (the union is used so that a parent
    #       still among the promoted rows is seen). Here "within the cap" is the record's own statement.
    #   (b) EVERY unpaged (txt / md / html) excerpt row of the union, from the row and THIS checkout's km.toml (no file
    #       is read): the record's meter fingerprint is the one in force now, so a change to [chunk], to a tokenizer
    #       file, or to the row's source type / language after the cut FAILS here instead of going unseen.
    #   (c) each NEW excerpt row, from the FILES (the parent at the record's parent_path and the excerpt at the row's
    #       path are read; `verify_files=True`):
    #         PDF: the excerpt's pages are compared with the parent's pages first..last (text layer and text blocks,
    #           page geometry, placed images, no page object beyond its own); the page count is the pe; under the same
    #           tool and PyMuPDF versions a fresh cut must give the same bytes.
    #         txt / md / html: the excerpt is the recorded parent byte segments; its BOUNDARIES are re-derived from the
    #           parent (character boundaries; block starts for a seeded text run; html cut points, and the segments
    #           are exactly the page frame, the entered sections' tags and the body); its SIZE is MEASURED AGAIN with
    #           the project's dry chunker under this checkout's km.toml and the record's source type and language, must
    #           equal the recorded chunk tokens and must be within the cap.
    #   NOT re-derived: the files of excerpt rows promoted by an EARLIER stage (only (a) and (b) see them); and, for
    #   an UNPAGED row, WHICH range the seeded rule chose (the record states the seed and min_fill; a re-cut by the
    #   tool reproduces the bytes). A PDF record that names the seeded rule IS held to the pages the rule chooses for
    #   its parent, its seed and its cap (tool 1.3.0).
    # (eval/tools is this module's own import root)
    from excerpt.fragment import check_rows, fingerprint_drift

    x_rows = [r for r in rows if r.get("excerpt") is not None]
    x_problems = (
        check_rows(rows)
        + fingerprint_drift(rows)
        + check_rows([r for r in new_rows if r.get("excerpt") is not None], verify_files=True)
    )
    gates.append(
        Gate(
            "G-X1",
            "every excerpt row agrees with its record, states a pe within the 60-pe cap, is its parent's only "
            "excerpt and its parent is not a row; every unpaged excerpt's count was made under the chunk "
            "configuration in force; each NEW excerpt re-derives from its parent file (pages compared; an "
            "unpaged excerpt's boundaries re-derived and its size measured again against the cap)",
            v(not x_problems),
            {"excerpt_rows": len(x_rows), "problems": sorted(set(x_problems))[:50]},
        )
    )
    return gates


def carry_promoted(base_doc: dict) -> list[dict]:
    """The promoted rows as every staging path carries them: VERBATIM, in order, nothing added (a shallow copy each)."""
    return [dict(r) for r in base_doc.get("files", [])]


def stage_acquisition(
    promoted: Path,
    fragment_paths: list[Path],
    *,
    notes: list[str] | None = None,
    rebalance: Rebalance | None = None,
) -> BuildResult:
    """Append the W8-3 fragments to the promoted rows and gate the union.

    With ``rebalance`` (session 142, H-M0.7): the promoted rows on the held-out list leave the candidate (they stay on
    record in the list); a fragment row on the list, by sha256 or by path, is REFUSED; every row is stamped with its
    group; the gates of :func:`rebalance_gates` follow G1..G-X1. A rebalance bucket without ``rebalance`` is refused.
    """
    notes = [] if notes is None else notes
    base_doc = _read_json(Path(promoted))
    base_rows = carry_promoted(base_doc)

    fragments = [load_fragment(Path(p)) for p in fragment_paths]

    held_removed: list[str] = []
    rb_buckets = [fr["bucket"] for fr in fragments if fr["bucket"] in REBALANCE_BUCKETS]
    if rb_buckets and rebalance is None:
        raise StagingRefused(
            f"rebalance bucket(s) {sorted(set(rb_buckets))} stage only with the rebalance inputs (the held-out list "
            "at least): use `stage-rebalance`"
        )
    if rebalance is not None:
        dup = sorted({b for b in rb_buckets if rb_buckets.count(b) > 1})
        if dup:
            raise StagingRefused(
                f"rebalance bucket(s) {dup} named by more than one fragment: one batch, one fragment"
            )
        promoted_buckets = {str(r.get("bucket")) for r in base_rows}
        again = sorted(set(rb_buckets) & promoted_buckets & set(S142B_BUCKETS))
        if again:
            raise StagingRefused(
                f"batch bucket(s) {again} are already promoted rows: a later batch takes the next number"
            )
        held_sha = rebalance.held_out.by_sha()
        held_path = rebalance.held_out.by_path()
        for fr in fragments:
            for r in fr["rows"]:
                # fold r1 F4: the hash in lower case, the path normalised (rebalance_lists.norm_path)
                hit = held_sha.get(norm_sha(r["sha256"])) or held_path.get(norm_path(r["path"]))
                if hit is not None:
                    how = (
                        "the same bytes" if hit.sha256 == norm_sha(r["sha256"]) else "the same path"
                    )
                    raise StagingRefused(
                        f"{fr['path']}: row {r['path']} is held out ({how} as held-out {hit.sha256[:16]}"
                        f"{' at ' + hit.path if hit.path else ''}; reason: {hit.reason}; ruling {hit.ruling}). A "
                        "held-out document does not come back under any name; take it off the list by a ruling first."
                    )
        kept_after_held: list[dict] = []
        for r in base_rows:
            if norm_sha(r.get("sha256")) in held_sha:
                held_removed.append(str(r.get("sha256")))
            else:
                kept_after_held.append(r)
        base_rows = kept_after_held
        if held_removed:
            notes.append(
                f"held-out list {rebalance.held_out.source}: {len(held_removed)} promoted row(s) left the candidate; "
                "each stays on record in the list (sha256, reason, ruling)"
            )
    base_by_sha = {r.get("sha256"): r for r in base_rows}

    # --- explicit supersede, keyed by sha (R2-NOTE-5) ---------------------------------------
    superseded: dict[str, str] = {}
    for fr in fragments:
        new_by_sha = {r["sha256"]: r for r in fr["rows"]}
        for old_sha, new_sha in fr["supersede"].items():
            if old_sha not in base_by_sha:
                raise StagingRefused(
                    f"{fr['path']}: supersede names {old_sha[:12]}, which is not a promoted row"
                )
            if new_sha not in new_by_sha:
                raise StagingRefused(
                    f"{fr['path']}: supersede maps {old_sha[:12]} -> {new_sha[:12]}, which is not "
                    "one of this fragment's rows"
                )
            superseded[old_sha] = new_sha

    kept = [r for r in base_rows if r.get("sha256") not in superseded]
    if superseded:
        notes.append(
            f"OI-333: {len(superseded)} promoted row(s) SUPERSEDED in this STAGING manifest by an "
            "explicit sha map — the promoted file on disk is untouched; the swap becomes real at "
            "W8-5 promotion: "
            + ", ".join(f"{o[:12]}->{n[:12]}" for o, n in sorted(superseded.items()))
        )

    kept_shas = {r.get("sha256") for r in kept}
    new_rows: list[dict] = []
    for fr in fragments:
        for r in fr["rows"]:
            if r["sha256"] in kept_shas:
                raise StagingRefused(
                    f"{fr['path']}: sha {r['sha256'][:12]} ({r['path']}) is ALREADY a promoted row "
                    "— stage a replacement through `supersede`, never as a second row"
                )
            new_rows.append(r)

    rows = kept + new_rows

    expected_counts: dict[str, int] = {}
    for r in kept:
        b = str(r.get("bucket"))
        expected_counts[b] = expected_counts.get(b, 0) + 1
    for fr in fragments:
        target = fr["target"] if fr["target"] is not None else len(fr["rows"])
        expected_counts[fr["bucket"]] = expected_counts.get(fr["bucket"], 0) + int(target)
    expected_total = sum(expected_counts.values())

    twins: dict[str, Any] | None = None
    if rebalance is not None:
        stamp_groups(rows)
        if rebalance.worldspec is not None:
            twins = stamp_twins(rows, rebalance.worldspec)
    gates = stage_gates(rows, new_rows, expected_counts, expected_total, notes=notes)
    if rebalance is not None:
        gates += rebalance_gates(rows, rebalance, removed=held_removed)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["bucket"]] = counts.get(r["bucket"], 0) + 1
    ok = not any(g.verdict == "FAIL" for g in gates)
    try:
        children = eml_attachment_children(rows)
        expected_docs: int | None = expected_ingested(rows, children)
    except BuildError as e:
        # an unreadable e-mail row is G5's / G6's to name; the staging still writes its gate report, and the count is
        # left unknown (None) on record, never a guess
        children, expected_docs = [], None
        notes.append(f"expected_ingested_documents NOT counted: {e}")

    manifest = {
        "manifest_version": 2,
        "staging": True,
        "generated": datetime.now(UTC).isoformat(),
        "generated_by": "eval/tools/build_run_manifest.py (W8-3 stage-acquisition, lane C)",
        "plan": "docs/plans/wave-8/w8-3/lane-C-plan.md §3 / §5 T5",
        "freeze_eligible": ok,
        "freeze_note": (
            "STAGING only. Promotion is W8-5 (`build_run_manifest.py promote`), which refuses a "
            "manifest with a FAILed gate. eval/real/corpus/manifest.json stays the live "
            "[intake].manifest_path until then."
        ),
        "base_manifest": str(promoted),
        "fragments": [fr["path"] for fr in fragments],
        "superseded": superseded,
        "bucket_counts": counts,
        # OI-962 / P5: recounted over THESE rows by intake's rule, never carried from the base manifest
        "eml_attachment_children": children,
        "expected_ingested_documents": expected_docs,
        "gates": [g.as_dict() for g in gates],
        "notes": notes,
        "files": rows,
    }
    if rebalance is not None:
        manifest["rebalance"] = {
            "plan": "docs/plans/session-142/corpus-rebalance-plan.md section 6, step M0.7 (H-M0.7)",
            "held_out_list": rebalance.held_out.source,
            "held_out_entries": len(rebalance.held_out.entries),
            "held_out_removed": held_removed,
            "protected_count": len(rebalance.protected),
            "transcript_registry_rows": (
                None if rebalance.transcripts is None else len(rebalance.transcripts)
            ),
            "twins": twins,
            "inputs_sha256": {
                "worldspec": (
                    None if rebalance.worldspec is None else _sha256_file(Path(rebalance.worldspec))
                ),
                "promoted": _sha256_file(Path(promoted)),
                "held_out": _sha256_file(Path(rebalance.held_out.source)),
                "protected": rebalance.protected_sha256,
                "transcript_registry": rebalance.transcripts_sha256,
                "fragments": {str(p): _sha256_file(Path(p)) for p in fragment_paths},
            },
        }
    return BuildResult(rows=rows, manifest=manifest, gates=gates, notes=notes)


# ---------------------------------------------------------------- session 142: the corpus-rebalance frame (H-M0.7)
#
# Rulings (eval/reports/session-142/owner-rulings.txt): R-142-25 (1 pe = 800 chunk tokens for an unpaged document; a page,
# a slide and an image each one), R-142-26 (the group is the MEASURED language; undetermined documents are held out),
# R-142-27 (Other = de, fr, pt, it, ar), R-142-29 (a group tag on every row), R-142-30 (60-pe cap; keep-first documents
# exempt), R-142-36..40 (simulated render pages only; 80% light, 20% moderate = the renderer's medium; per group;
# originals held out), R-142-43 (added synthetic <= 15% of a group's pe and <= 20% of its documents), R-142-45 (format
# floors), R-142-46 clause 3 (terms recorded, never judged), R-142-47 (the reset floor). Every figure below is one of
# those rulings' values; the plan's "aims" (2,000 pe "close", 225-275 scan pages) are NOT gates.

GROUPS: tuple[str, ...] = ("en", "zh", "ru", "fa", "es", "other")  # R-142-25 goal 3 / R-142-29
OTHER_LANGUAGES: tuple[str, ...] = ("de", "fr", "pt", "it", "ar")  # R-142-27
GROUP_FLOOR_PE = 1500  # R-142-47: the reset goes when every group holds at least 1,500 pe
GROUP_TARGET_PE = 2500  # R-142-25 goal 2/3 (15,000 pe in six groups); reported, never gated
DOC_CAP_PE = 60  # R-142-30
SCAN_FLOOR_PAGES = 150  # R-142-47
SCAN_TARGET_PAGES = 250  # R-142-37 / R-142-40; reported
SCAN_LIGHT_SHARE = 0.8  # R-142-37
SCAN_MODERATE_SHARE = 0.2  # R-142-37 (moderate = the renderer's "medium")
SYNTH_MAX_PE_SHARE = 0.15  # R-142-43
SYNTH_MAX_DOC_SHARE = 0.20  # R-142-43
#: R-142-45 / R-142-47 before the reset: each of these present in every group (Other: its five languages together) ...
FORMATS_PRESENT: tuple[str, ...] = ("pdf", "html", "docx", "txt")
#: ... and these at a document count.
FORMAT_FLOOR_DOCS: dict[str, int] = {"pptx": 2, "eml": 5, "md": 5}
#: R-142-45 final targets (later in Wave 10): REPORTED by G-F2, never failed.
FORMAT_FINAL_PE_SHARE: dict[str, float] = {
    "pdf": 0.05,
    "html": 0.05,
    "docx": 0.05,
    "txt": 0.05,
    "pptx": 0.03,
}
FORMAT_FINAL_DOCS: dict[str, int] = {"eml": 10, "md": 10}
PDF_HTML_MAX_SHARE = 0.70
OTHER_FORMAT_FAMILIES: dict[str, tuple[str, ...]] = {
    "xlsx": ("xlsx",),
    "legacy-office": ("doc", "xls", "ppt"),
    "open-office": ("odt", "ods", "odp"),
    "rtf": ("rtf",),
    "apple": ("pages", "numbers", "key"),
}
OTHER_FAMILY_MIN_GROUPS = 3
#: Names a row's `format` may carry for one of the formats above.
FORMAT_ALIASES: dict[str, str] = {"text": "txt", "htm": "html", "markdown": "md", "jpeg": "jpg"}
#: A page or a slide is one pe (R-142-25) where the row states `pages`; an image is one.
PAGED_FORMATS: tuple[str, ...] = ("pdf", "pptx", "ppt", "odp", "key")
IMAGE_FORMATS: tuple[str, ...] = ("png", "jpg", "tif", "tiff")
#: R-142-46 clause 3's NO-TERMS ENCODING: a rebalance row for which no terms of use were found records exactly this
#: value in all four keys. Anything less (a row with no terms recorded, or a partial encoding) fails G-L2.
NO_TERMS = "no-terms-found"
NO_TERMS_KEYS: tuple[str, ...] = (
    "licence",
    "licence_terms_url",
    "licence_clause",
    "licence_clause_source",
)
TERMS_KEYS: tuple[str, ...] = ("licence", "licence_terms_url", "licence_clause")
#: R-142-26 (fold r1 F1): the MEASURED language of a row has its own key, with the basis of the measurement (the
#: acquisition lane's measurement, the store's label, or the chunk-token majority of a mixed document). `language` and
#: `language_declared` are LABELS on record: they never decide the group of a row that is not a render.
MEASURED_KEY = "language_measured"
MEASURED_BASIS_KEY = "language_measured_basis"
LABEL_KEYS: tuple[str, ...] = ("language", "language_declared")
#: The value a label or a measurement carries for a document in more than one language: it counts in its MAJORITY
#: language (R-142-26), which the row must record as its measurement.
MIXED = "mixed"


@dataclass(frozen=True)
class Rebalance:
    """The rebalance inputs. The held-out list is required (it may hold no entry); the protected list (the census's
    KEEP-FIRST sha256) exempts documents from the cap; the transcript registry, once built (H-M1.5b), is checked
    against every render row (G-S3; SKIP without it)."""

    held_out: HeldOutList
    protected: frozenset[str] = frozenset()
    transcripts: tuple[TranscriptRow, ...] | None = None
    protected_sha256: str | None = None
    transcripts_sha256: str | None = None
    #: OI-906 (2): the synthetic set's specification; with it, `twin_of` is filled from its declared twin pairs
    worldspec: Path | None = None


def _lang_code(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip().lower().replace("_", "-").split("-")[0]


def language_group(code: str | None) -> str | None:
    if code in GROUPS and code != "other":
        return code
    if code in OTHER_LANGUAGES:
        return "other"
    return None


def render_tier(row: dict) -> str | None:
    """The renderer tier of a simulated render row (its `scan_params.degradation_tier`), else None."""
    sp = row.get("scan_params")
    if isinstance(sp, dict) and sp.get("degradation_tier") is not None:
        return str(sp["degradation_tier"])
    return None


@dataclass(frozen=True)
class GroupReading:
    group: str | None
    basis: str
    measured: str | None  # the language code that decided the group (None when none did)
    declared: str | None  # the first label on record (`language_declared`, else `language`)
    problem: str | None
    labels: dict[str, str] = field(default_factory=dict)  # every label on record, by key


def _labels(row: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for k in LABEL_KEYS:
        code = _lang_code(row.get(k))
        if code is not None:
            out[k] = code
    return out


def derive_group(row: dict) -> GroupReading:
    """R-142-26 (option A): the declared label checked by measurement, the measured majority winning where they
    disagree, a mixed document in its majority language, an undetermined document held out.

    The measurement is `language_measured`, stated with `language_measured_basis` (fold r1 F1). A row that is not a
    render and states no measurement has no group: its label alone is not the measurement. A render has no measurement
    before OCR: a stated `language_measured` decides, else its original's measured language (`language_projected`),
    else its declared one."""
    labels = _labels(row)
    declared = labels.get("language_declared") or labels.get("language")
    is_render = render_tier(row) is not None

    def reading(group: str | None, basis: str, measured: str | None, problem: str | None):
        return GroupReading(group, basis, measured, declared, problem, labels)

    measured = _lang_code(row.get(MEASURED_KEY))
    if measured is not None:
        basis_text = str(row.get(MEASURED_BASIS_KEY) or "").strip()
        if not basis_text:
            return reading(
                None,
                "none",
                measured,
                f"{MEASURED_KEY} {measured!r} states no {MEASURED_BASIS_KEY}: record how it was measured "
                "(R-142-26)",
            )
        basis = f"measured: {basis_text}"
    elif is_render and _lang_code(row.get("language_projected")) is not None:
        measured, basis = (
            _lang_code(row.get("language_projected")),
            "measured (the render's original)",
        )
    elif is_render and labels.get("language_declared") is not None:
        d = labels["language_declared"]
        g = language_group(d)
        problem = None if g else f"declared language {d!r} is in no group"
        return reading(
            g, "declared (a render: no measurement before OCR)", d if g else None, problem
        )
    elif MIXED in labels.values():
        return reading(
            None,
            "none",
            None,
            f"a mixed document: record its majority language in {MEASURED_KEY} with {MEASURED_BASIS_KEY} "
            "(R-142-26: a mixed document counts in its majority language)",
        )
    else:
        return reading(
            None,
            "none",
            None,
            f"no measurement: record {MEASURED_KEY} and {MEASURED_BASIS_KEY} (the acquisition lane's measurement, "
            "the store's label, or the chunk-token majority of a mixed document); the label on record is not the "
            "measurement (R-142-26)",
        )
    if measured == MIXED:
        return reading(
            None,
            basis,
            None,
            f"measured {MIXED!r}: record the majority language in {MEASURED_KEY} (R-142-26: a mixed document "
            "counts in its majority language)",
        )
    g = language_group(measured)
    problem = (
        None
        if g
        else f"measured language {measured!r} is in no group: hold the row out (R-142-26 / R-142-27)"
    )
    return reading(g, basis, measured if g else None, problem)


#: Where the synthetic set's documents live, relative to a checkout: a spec path ``docs/...`` is a row path ending in
#: ``/eval/synthetic-run/docs/...`` (absolute) or equal to ``eval/synthetic-run/docs/...`` (relative).
SYNTHETIC_RUN_REL = "eval/synthetic-run"


def stamp_twins(rows: list[dict], spec_path: Path) -> dict[str, Any]:
    """OI-906 (2): fill `twin_of` from the specification's declared twin pairs (`documents[].twin_of`), both ways: each
    side's `twin_of` is the OTHER side's sha256. A pair with a side that is no row (held out, say) stays unfilled and is
    counted; a spec path that matches two rows, or a row whose stated `twin_of` is another value, is refused."""
    spec = _read_json(Path(spec_path))
    docs = spec.get("documents") if isinstance(spec, dict) else None
    if not isinstance(docs, list):
        raise BuildError(f"{spec_path}: no documents[] list")
    pairs = [
        (str(d["path"]), str(d["twin_of"]))
        for d in docs
        if isinstance(d, dict) and d.get("path") and d.get("twin_of")
    ]

    def row_of(spec_rel: str) -> dict | None:
        rel = f"{SYNTHETIC_RUN_REL}/{spec_rel}"
        hits = [
            r for r in rows if str(r.get("path")) == rel or str(r.get("path")).endswith("/" + rel)
        ]
        if len(hits) > 1:
            raise StagingRefused(f"twin spec path {spec_rel} matches {len(hits)} rows")
        return hits[0] if hits else None

    filled = not_both = 0
    for a, b in pairs:
        ra, rb = row_of(a), row_of(b)
        if ra is None or rb is None:
            not_both += 1
            continue
        for row, twin in ((ra, rb), (rb, ra)):
            if row.get("twin_of") not in (None, twin["sha256"]):
                raise StagingRefused(
                    f"row {str(row.get('sha256'))[:16]} states twin_of {str(row.get('twin_of'))[:16]}, the "
                    f"specification's twin is {str(twin['sha256'])[:16]}"
                )
            row["twin_of"] = twin["sha256"]
        filled += 1
    return {
        "spec": str(spec_path),
        "spec_pairs": len(pairs),
        "pairs_filled": filled,
        "pairs_not_both_rows": not_both,
    }


def stamp_groups(rows: list[dict]) -> None:
    """Add `group` to every row whose group can be derived and that states none (R-142-29). A stated group is kept
    as stated; G-G1 fails it where it is not the derived one."""
    for r in rows:
        if r.get("group") is None:
            g = derive_group(r).group
            if g is not None:
                r["group"] = g


def _num(v: object) -> float | None:
    """A measurement: a finite, non-negative number (never a bool, a string, NaN or an infinity; fold r1 F2)."""
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v) or v < 0:
        return None
    return v


def row_pe(row: dict) -> tuple[float | None, str]:
    """(pe, basis) of a row under R-142-25, or (None, "unmeasured"). Order: an excerpt's record; a paged format's
    `pages` (a page or a slide is one pe: a stated `pe` never overrides them, see :func:`pe_conflict`); a measured `pe`
    on the row; one for an image."""
    x = row.get("excerpt")
    if isinstance(x, dict) and _num(x.get("pe")) is not None:
        return _num(x.get("pe")), "excerpt-record"
    fmt = _norm_format(row)
    if fmt in PAGED_FORMATS and _num(row.get("pages")) is not None:
        return _num(row.get("pages")), "pages"
    if _num(row.get("pe")) is not None:
        return _num(row.get("pe")), str(row.get("pe_basis") or "row")
    if fmt in IMAGE_FORMATS:
        return 1, "image"
    return None, "unmeasured"


def pe_conflict(row: dict) -> dict[str, Any] | None:
    """A paged row that states its pages AND a `pe` that differs (fold r1 F2): the pages are the pe (R-142-25); the
    stated pe fails G-G2 and G-C1 by name. An excerpt's record pe is the excerpt tool's and is not compared here."""
    x = row.get("excerpt")
    if isinstance(x, dict) and _num(x.get("pe")) is not None:
        return None
    pages = _num(row.get("pages"))
    if _norm_format(row) not in PAGED_FORMATS or pages is None or row.get("pe") is None:
        return None
    if _num(row.get("pe")) == pages:
        return None
    pe = row.get("pe")
    return {
        "path": row.get("path"),
        "pages": _num_out(pages),
        "pe": pe if isinstance(pe, int | float) and math.isfinite(pe) else str(pe),
    }


def _norm_format(row: dict) -> str:
    fmt = str(row.get("format") or _fmt_from_path(str(row.get("path") or ""))).lower()
    return FORMAT_ALIASES.get(fmt, fmt)


def _is_synthetic(row: dict) -> bool:
    return row.get("bucket") in S142S_BUCKETS or str(row.get("provenance") or "").startswith(
        "synthetic"
    )


def _num_out(x: float) -> float | int:
    return int(x) if float(x).is_integer() else round(x, 3)


def _f1_short(fdocs: dict[str, dict[str, int]]) -> dict[str, list[str]]:
    """G-F1's shortfall per group from its document counts by format (R-142-45 / R-142-47)."""
    short: dict[str, list[str]] = {}
    for g in GROUPS:
        docs = fdocs.get(g, {})
        miss = [f"{f} absent" for f in FORMATS_PRESENT if docs.get(f, 0) < 1]
        miss += [
            f"{f} {docs.get(f, 0)} < {n}"
            for f, n in FORMAT_FLOOR_DOCS.items()
            if docs.get(f, 0) < n
        ]
        if miss:
            short[g] = miss
    return short


#: The legacy manifest label that G-F1 reads as txt (rb-m1 REPORT 7.2): the existing synthetic set's .md and .eml files
#: carry it.
LEGACY_TEXT_LABEL = "text"
#: The only file extensions the D-115 C-a re-read takes from a "text"-labelled row (review MINOR-2); any other stays txt.
LEGACY_TEXT_EXTENSIONS: tuple[str, ...] = ("md", "eml", "txt")


def _f1_docs(rows: list[dict], *, text_label_by_extension: bool) -> dict[str, dict[str, int]]:
    """G-F1's document counts by format over a candidate's stamped rows (`group`); with ``text_label_by_extension`` a
    row labelled "text" counts by its file extension instead (D-115 C-a)."""
    fdocs: dict[str, dict[str, int]] = {g: {} for g in GROUPS}
    for r in rows:
        g = r.get("group")
        if g not in fdocs:
            continue
        f = _norm_format(r)
        if text_label_by_extension and str(r.get("format") or "").lower() == LEGACY_TEXT_LABEL:
            ext = _fmt_from_path(str(r.get("path") or ""))
            f = ext if ext in LEGACY_TEXT_EXTENSIONS else "txt"
        fdocs[g][f] = fdocs[g].get(f, 0) + 1
    return fdocs


def rebalance_gates(rows: list[dict], rb: Rebalance, *, removed: list[str]) -> list[Gate]:
    """The gates of H-M0.7 over a candidate's rows (pure: no file is read). Each failing detail names its rows."""
    v = lambda ok: "PASS" if ok else "FAIL"  # noqa: E731
    gates: list[Gate] = []
    readings = [(r, derive_group(r)) for r in rows]
    group_of = {id(r): gr.group for r, gr in readings}
    held_sha = rb.held_out.by_sha()
    held_path = rb.held_out.by_path()
    row_shas = {r.get("sha256") for r in rows}

    # G-H1 -----------------------------------------------------------------------------------------------------
    on_list = []
    for r in rows:
        # fold r1 F4: the hash in lower case, the path normalised
        hit = held_sha.get(norm_sha(r.get("sha256"))) or held_path.get(norm_path(r.get("path")))
        if hit is not None:
            on_list.append(
                {"path": r.get("path"), "sha256": r.get("sha256"), "held_out_reason": hit.reason}
            )
    gates.append(
        Gate(
            "G-H1",
            "no row of the candidate is on the held-out list (by sha256 or by path)",
            v(not on_list),
            {
                "held_out_entries": len(rb.held_out.entries),
                "removed_from_promoted": len(removed),
                "rows_on_the_list": on_list[:50],
            },
        )
    )

    # G-G1 -----------------------------------------------------------------------------------------------------
    problems = [{"path": r.get("path"), "problem": gr.problem} for r, gr in readings if gr.problem]
    stated_wrong = [
        {"path": r.get("path"), "stated": r.get("group"), "derived": gr.group}
        for r, gr in readings
        if r.get("group") is not None and gr.group is not None and r.get("group") != gr.group
    ]
    # every label on record that names another group than the measurement's (the measurement wins; R-142-26)
    disagree = [
        {
            "path": r.get("path"),
            "labels": gr.labels,
            "measured": gr.measured,
            "basis": gr.basis,
            "group": gr.group,
        }
        for r, gr in readings
        if gr.group is not None
        and gr.measured is not None
        and any(language_group(code) != gr.group for code in gr.labels.values())
    ]
    mixed_by_majority = sum(
        1 for _, gr in readings if gr.group is not None and MIXED in gr.labels.values()
    )
    gates.append(
        Gate(
            "G-G1",
            "every row is in one of the six groups by its measured language (R-142-26 / R-142-27 / R-142-29)",
            v(not problems and not stated_wrong),
            {
                "groups": _hist([{"g": gr.group} for _, gr in readings], "g"),
                "basis": _hist([{"b": gr.basis} for _, gr in readings], "b"),
                "undetermined_or_off_list": problems[:50],
                "undetermined_or_off_list_count": len(problems),
                "stated_group_not_measured": stated_wrong[:50],
                "declared_disagrees_measured_wins": disagree[:50],
                "declared_disagrees_count": len(disagree),
                "mixed_counted_in_majority_language": mixed_by_majority,
                "measurement_keys": {"language": MEASURED_KEY, "basis": MEASURED_BASIS_KEY},
            },
        )
    )

    # per-group tallies -------------------------------------------------------------------------------------------
    pe_of: dict[int, float | None] = {}
    unmeasured: list[str] = []
    conflicts: list[dict[str, Any]] = []
    for r in rows:
        pe, _basis = row_pe(r)
        pe_of[id(r)] = pe
        if pe is None:
            unmeasured.append(str(r.get("path")))
        c = pe_conflict(r)
        if c is not None:
            conflicts.append(c)
    grouped = [(r, group_of[id(r)]) for r in rows if group_of[id(r)] is not None]
    lang_of = {id(r): gr.measured for r, gr in readings}

    def tally() -> dict[str, dict[str, Any]]:
        return {g: {"pe": 0.0, "docs": 0} for g in GROUPS}

    per = tally()
    other_by_lang: dict[str, float] = dict.fromkeys(OTHER_LANGUAGES, 0.0)
    for r, g in grouped:
        pe = pe_of[id(r)] or 0.0
        per[g]["pe"] += pe
        per[g]["docs"] += 1
        if g == "other":
            lang = lang_of[id(r)]  # the language that decided the group (fold r1 F1)
            if lang in other_by_lang:
                other_by_lang[lang] += pe

    # G-G2 -----------------------------------------------------------------------------------------------------
    short = {g: _num_out(t["pe"]) for g, t in per.items() if t["pe"] < GROUP_FLOOR_PE}
    gates.append(
        Gate(
            "G-G2",
            f"every group holds at least {GROUP_FLOOR_PE} pe and every row's pe is known (R-142-25 / R-142-47)",
            v(not short and not unmeasured and not conflicts),
            {
                "groups": {
                    g: {
                        "pe": _num_out(t["pe"]),
                        "docs": t["docs"],
                        "floor": GROUP_FLOOR_PE,
                        "target": GROUP_TARGET_PE,
                    }
                    for g, t in per.items()
                },
                "short_of_floor": short,
                "other_by_language_pe": {k: _num_out(x) for k, x in other_by_lang.items()},
                "unmeasured": unmeasured[:50],
                "unmeasured_count": len(unmeasured),
                "pe_conflicts": conflicts[:50],
                "pe_conflicts_count": len(conflicts),
                "note": "pe: an excerpt's record, else a paged format's pages, else the row's measured `pe`, else 1 "
                "for an image; an unpaged row with no `pe` is UNMEASURED and fails here (the dry count states it); a "
                "paged row whose stated `pe` differs from its pages fails here by name (pe_conflicts); a pe that is "
                "not a finite non-negative number is no measurement",
            },
        )
    )

    # G-C1 -----------------------------------------------------------------------------------------------------
    over, exempt = [], []
    for r in rows:
        pe = pe_of[id(r)]
        if pe is not None and pe > DOC_CAP_PE:
            item = {"path": r.get("path"), "pe": _num_out(pe)}
            (exempt if r.get("sha256") in rb.protected else over).append(item)
    gates.append(
        Gate(
            "G-C1",
            f"no row above {DOC_CAP_PE} pe unless it is protected (R-142-30); every row's pe known",
            v(not over and not unmeasured and not conflicts),
            {
                "over_cap": over[:50],
                "over_cap_count": len(over),
                "exempt_protected": exempt[:50],
                "protected_list_size": len(rb.protected),
                "unmeasured": unmeasured[:50],
                "pe_conflicts": conflicts[:50],
            },
        )
    )

    # formats ----------------------------------------------------------------------------------------------------
    fpe: dict[str, dict[str, float]] = {g: {} for g in GROUPS}
    fdocs: dict[str, dict[str, int]] = {g: {} for g in GROUPS}
    for r, g in grouped:
        f = _norm_format(r)
        fpe[g][f] = fpe[g].get(f, 0.0) + (pe_of[id(r)] or 0.0)
        fdocs[g][f] = fdocs[g].get(f, 0) + 1

    # G-F1
    f1_short = _f1_short(fdocs)
    gates.append(
        Gate(
            "G-F1",
            "every group has pdf, html, docx and txt, 2 decks, 5 emails and 5 Markdown files (R-142-45 / R-142-47)",
            v(not f1_short),
            {"short": f1_short, "documents_by_format": fdocs},
        )
    )

    # G-F2 (report-only)
    f2_short: dict[str, list[str]] = {}
    for g in GROUPS:
        tot = per[g]["pe"]
        miss = []
        for f, share in FORMAT_FINAL_PE_SHARE.items():
            if tot <= 0 or fpe[g].get(f, 0.0) < share * tot:
                miss.append(f"{f} >= {share:.0%} of pages")
        for f, n in FORMAT_FINAL_DOCS.items():
            if fdocs[g].get(f, 0) < n:
                miss.append(f"{f} >= {n} documents")
        if tot > 0 and fpe[g].get("pdf", 0.0) + fpe[g].get("html", 0.0) > PDF_HTML_MAX_SHARE * tot:
            miss.append(f"pdf+html <= {PDF_HTML_MAX_SHARE:.0%} of pages")
        if miss:
            f2_short[g] = miss
    families = {
        fam: sorted(g for g in GROUPS if any(fdocs[g].get(f, 0) for f in fmts))
        for fam, fmts in OTHER_FORMAT_FAMILIES.items()
    }
    thin = [fam for fam, gs in families.items() if len(gs) < OTHER_FAMILY_MIN_GROUPS]
    gates.append(
        Gate(
            "G-F2",
            "the final format targets (R-142-45; later in Wave 10): REPORTED, never failed",
            "WARN" if (f2_short or thin) else "PASS",
            {
                "short": f2_short,
                "pe_by_format": {g: {f: _num_out(x) for f, x in d.items()} for g, d in fpe.items()},
                "families_by_group": families,
                "families_in_fewer_than_3_groups": thin,
            },
        )
    )

    # scans ------------------------------------------------------------------------------------------------------
    renders = [r for r in rows if render_tier(r) is not None]
    scan = {g: {"light": 0.0, "moderate": 0.0, "outside_share_pages": 0.0} for g in GROUPS}
    other_scan: dict[str, dict[str, float]] = {
        lang: {"light": 0.0, "moderate": 0.0} for lang in OTHER_LANGUAGES
    }
    ocr_beside: dict[str, float] = dict.fromkeys(GROUPS, 0.0)
    real_scan_beside: dict[str, float] = dict.fromkeys(GROUPS, 0.0)
    s2: list[dict[str, Any]] = []
    for r in rows:
        g = group_of[id(r)]
        tier = render_tier(r)
        if tier is None:
            # reported beside the share, never in it (fold r1 F6): the OCR'd pages of a digital document and the
            # pages of a real scan (`scanned_pages` on a row that is not a simulated render)
            if g is not None:
                ocr_beside[g] += _num(r.get("ocr_pages")) or 0.0
                real_scan_beside[g] += _num(r.get("scanned_pages")) or 0.0
            continue
        pages = pe_of[id(r)] or 0.0
        sp = r.get("scan_params") or {}
        protected = r.get("sha256") in rb.protected
        faults: list[str] = []
        if not _lang_code(r.get("language_declared")):
            faults.append("no language_declared")
        if tier not in TIERS:
            faults.append(f"tier {tier!r} is not one of the renderer's {list(TIERS)}")
        elif tier not in SHARE_TIERS and not protected:
            faults.append(
                f"tier {tier} is outside the share and the render is not protected (R-142-39)"
            )
        orig = sp.get("source_sha256")
        # fold r1 F3: the `not protected` exemption below does not make a protected render whose original is a row
        # pass: that original is then not on the held-out list (the next fault), and putting it on the list fails
        # G-H1. Both plan readings this touches (D-SCAN reading 2, both stay; reading 1, the synthetic set's heavy and
        # severe renders stay unprotected) are unruled and FAIL here today (REPORT open point O8). Settle them, then
        # complete or remove this clause.
        if not orig:
            faults.append("no scan_params.source_sha256 (its original)")
        else:
            if orig in row_shas and not protected:
                faults.append("its original is a row of the candidate (R-142-38)")
            if orig not in held_sha:
                faults.append("its original is not on the held-out list (R-142-38)")
        if faults:
            s2.append({"path": r.get("path"), "faults": faults})
        if g is None:
            continue
        if tier == "light":
            scan[g]["light"] += pages
        elif tier == "medium":
            scan[g]["moderate"] += pages
        else:
            scan[g]["outside_share_pages"] += pages
        if g == "other" and tier in SHARE_TIERS:
            lang = lang_of[id(r)]
            if lang in other_scan:
                other_scan[lang]["light" if tier == "light" else "moderate"] += pages

    # G-S1
    s1_short: dict[str, list[str]] = {}
    light_floor = SCAN_LIGHT_SHARE * SCAN_FLOOR_PAGES
    mod_floor = SCAN_MODERATE_SHARE * SCAN_FLOOR_PAGES
    s1_groups: dict[str, dict[str, Any]] = {}
    for g in GROUPS:
        lt, md = scan[g]["light"], scan[g]["moderate"]
        counted = lt + md
        miss = []
        if counted < SCAN_FLOOR_PAGES:
            miss.append(f"scan pages {_num_out(counted)} < {SCAN_FLOOR_PAGES}")
        if lt < light_floor:
            miss.append(f"light {_num_out(lt)} < {_num_out(light_floor)}")
        if md < mod_floor:
            miss.append(f"moderate {_num_out(md)} < {_num_out(mod_floor)}")
        if miss:
            s1_short[g] = miss
        s1_groups[g] = {
            "light": _num_out(lt),
            "moderate": _num_out(md),
            "counted": _num_out(counted),
            "moderate_share_pct": round(100 * md / counted, 1) if counted else None,
            "target": SCAN_TARGET_PAGES,
            "outside_share_pages": _num_out(scan[g]["outside_share_pages"]),
            "ocr_pages_reported_beside": _num_out(ocr_beside[g]),
            "scanned_pages_reported_beside": _num_out(real_scan_beside[g]),
        }
    gates.append(
        Gate(
            "G-S1",
            f"every group holds at least {SCAN_FLOOR_PAGES} simulated-scan pages in the 80/20 mix: at least "
            f"{_num_out(light_floor)} light and {_num_out(mod_floor)} moderate (R-142-36 / R-142-37 / R-142-47)",
            v(not s1_short),
            {
                "short": s1_short,
                "groups": s1_groups,
                "other_by_language": {
                    k: {t: _num_out(x) for t, x in d.items()} for k, d in other_scan.items()
                },
                "note": "simulated render pages only (R-142-36); heavy and severe pages are outside the share; "
                "real scans (`scanned_pages` of a row that is not a render) and the OCR'd pages of digital documents "
                "(`ocr_pages`) are reported beside it",
            },
        )
    )

    # G-S2
    gates.append(
        Gate(
            "G-S2",
            "every render row states its declared language, a renderer tier in the share (or is protected) and its "
            "original, which is held out and is not a row (R-142-38 / R-142-39)",
            v(not s2),
            {"render_rows": len(renders), "faulty": s2[:50], "faulty_count": len(s2)},
        )
    )

    # G-S3
    if rb.transcripts is None:
        gates.append(
            Gate(
                "G-S3",
                "every render row agrees with the transcript registry (R-142-39)",
                "SKIP",
                {
                    "reason": "no transcript registry given: the pair source is not switched before step H-M1.5b "
                    "(build() still reads the old pair registry)"
                },
            )
        )
    else:
        reg = {t.render_sha256: t for t in rb.transcripts}
        not_in_reg = [str(r.get("path")) for r in renders if r.get("sha256") not in reg]
        disagree_reg = []
        for r in renders:
            t = reg.get(r.get("sha256"))
            if t is None:
                continue
            sp = r.get("scan_params") or {}
            diffs = [
                k
                for k, mine, theirs in (
                    ("original_sha256", sp.get("source_sha256"), t.original_sha256),
                    ("tier", render_tier(r), t.tier),
                    (
                        "language_declared",
                        _lang_code(r.get("language_declared")),
                        _lang_code(t.language_declared),
                    ),
                    ("pages", pe_of[id(r)], t.pages),
                )
                if mine != theirs
            ]
            if diffs:
                disagree_reg.append({"path": r.get("path"), "fields": diffs})
        orphans = sorted(t.render_path for s, t in reg.items() if s not in row_shas)
        gates.append(
            Gate(
                "G-S3",
                "every render row agrees with the transcript registry and every registry row is a render of the "
                "candidate (R-142-39)",
                v(not not_in_reg and not disagree_reg and not orphans),
                {
                    "registry_rows": len(reg),
                    "renders_not_in_registry": not_in_reg[:50],
                    "disagreements": disagree_reg[:50],
                    "registry_rows_not_in_candidate": orphans[:50],
                },
            )
        )

    # G-Y1 -----------------------------------------------------------------------------------------------------
    y: dict[str, dict[str, Any]] = {
        g: {"added_pe": 0.0, "added_docs": 0, "existing_pe": 0.0, "existing_docs": 0}
        for g in GROUPS
    }
    for r, g in grouped:
        if not _is_synthetic(r):
            continue
        key = "added" if r.get("bucket") in REBALANCE_BUCKETS else "existing"
        y[g][f"{key}_pe"] += pe_of[id(r)] or 0.0
        y[g][f"{key}_docs"] += 1
    y_over: dict[str, list[str]] = {}
    for g in GROUPS:
        tot_pe, tot_docs = per[g]["pe"], per[g]["docs"]
        miss = []
        if y[g]["added_pe"] > SYNTH_MAX_PE_SHARE * tot_pe:
            miss.append(
                f"added pe {_num_out(y[g]['added_pe'])} > {SYNTH_MAX_PE_SHARE:.0%} of {_num_out(tot_pe)}"
            )
        if y[g]["added_docs"] > SYNTH_MAX_DOC_SHARE * tot_docs:
            miss.append(
                f"added documents {y[g]['added_docs']} > {SYNTH_MAX_DOC_SHARE:.0%} of {tot_docs}"
            )
        if miss:
            y_over[g] = miss
    gates.append(
        Gate(
            "G-Y1",
            "added synthetic documents are at most 15% of each group's pe and 20% of its documents; the existing set "
            "is reported beside the cap (R-142-43)",
            v(not y_over),
            {
                "over": y_over,
                "groups": {g: {k: _num_out(x) for k, x in d.items()} for g, d in y.items()},
                "note": "added = a synthetic row (bucket S142S, or provenance 'synthetic...') in a rebalance bucket",
            },
        )
    )

    # G-L2 -----------------------------------------------------------------------------------------------------
    terms_rows, no_terms_rows, l2_bad = 0, 0, []
    for r in rows:
        if r.get("bucket") not in REBALANCE_BUCKETS:
            continue
        marked = [k for k in NO_TERMS_KEYS if str(r.get(k) or "").strip() == NO_TERMS]
        if marked:
            if len(marked) == len(NO_TERMS_KEYS):
                no_terms_rows += 1
            else:
                l2_bad.append(
                    {
                        "path": r.get("path"),
                        "fault": f"a partial no-terms encoding ({marked} of {list(NO_TERMS_KEYS)})",
                    }
                )
            continue
        blank = [k for k in TERMS_KEYS if not str(r.get(k) or "").strip()]
        if blank:
            l2_bad.append({"path": r.get("path"), "fault": f"no terms recorded: {blank} blank"})
        else:
            terms_rows += 1
    gates.append(
        Gate(
            "G-L2",
            "every rebalance row records the terms it found, or the no-terms encoding; terms are never judged "
            "(R-142-46 clause 3)",
            v(not l2_bad),
            {
                "terms_rows": terms_rows,
                "no_terms_rows": no_terms_rows,
                "no_terms_encoding": {k: NO_TERMS for k in NO_TERMS_KEYS},
                "rows_without_terms": l2_bad[:50],
                "note": "G9's all-rights-reserved ceiling does not apply to rebalance buckets (R-142-46 clause 5)",
            },
        )
    )
    return gates


# ---------------------------------------------------------------- the identity: rebuild with no new input

#: The json.dumps layouts the promoted manifest has been written in (indent, trailing newline), most recent first.
LAYOUTS: tuple[tuple[int, bool], ...] = ((1, False), (1, True), (2, True), (2, False))


def serialise(doc: dict, indent: int, newline: bool) -> bytes:
    return (json.dumps(doc, indent=indent, ensure_ascii=False) + ("\n" if newline else "")).encode(
        "utf-8"
    )


def detect_layout(raw: bytes) -> tuple[int, bool]:
    doc = json.loads(raw.decode("utf-8"))
    for indent, newline in LAYOUTS:
        if serialise(doc, indent, newline) == raw:
            return indent, newline
    raise BuildError(
        f"the manifest is in no json layout this tool writes ({[f'indent={i} newline={n}' for i, n in LAYOUTS]}): "
        "a rebuild could not be byte for byte"
    )


def rebuild(promoted: Path) -> tuple[bytes, bytes]:
    """(the promoted bytes, the bytes the tool rebuilds from them with NO new input).

    The rows go through the staging carry (:func:`carry_promoted`), nothing is stamped (no group, no pe), no row is
    held out, the header is kept, and the document is written in the promoted file's own layout. Equal bytes prove
    that the tool, with no new input, gives back today's manifest. Pure: no gate runs and no corpus file is read."""
    raw = Path(promoted).read_bytes()
    indent, newline = detect_layout(raw)
    doc = json.loads(raw.decode("utf-8"))
    out = dict(doc)
    out["files"] = carry_promoted(doc)
    return raw, serialise(out, indent, newline)


def _main_rebuild(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="build_run_manifest.py rebuild")
    ap.add_argument("--promoted", type=Path, default=REPO_ROOT / "eval/real/corpus/manifest.json")
    ap.add_argument(
        "--out",
        type=Path,
        default=None,
        help="also write the rebuilt bytes here (never manifest.json)",
    )
    args = ap.parse_args(argv)
    if args.out is not None and Path(args.out).name == "manifest.json":
        print(
            f"REFUSED: {args.out}: the rebuild never writes a file named manifest.json",
            file=sys.stderr,
        )
        return 2
    try:
        raw, rebuilt = rebuild(args.promoted)
    except (BuildError, OSError, ValueError) as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    a, b = hashlib.sha256(raw).hexdigest(), hashlib.sha256(rebuilt).hexdigest()
    if args.out is not None:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_bytes(rebuilt)
    same = raw == rebuilt
    print(
        f"rebuild: promoted sha256 {a} ({len(raw)} bytes); rebuilt sha256 {b} ({len(rebuilt)} bytes)"
    )
    print("IDENTICAL" if same else "DIFFERENT")
    return 0 if same else 1


def emit_staging(result: BuildResult, *, out: Path, report_dir: Path) -> None:
    out = Path(out)
    if out.name == "manifest.json":
        raise ValueError(
            f"refuses to write {out}: eval/real/corpus/manifest.json is the LIVE "
            "[intake].manifest_path. stage-acquisition writes a STAGING path only; promotion is "
            "W8-5's act through `promote`."
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result.manifest, indent=1, ensure_ascii=False) + "\n", "utf-8")

    report_dir = Path(report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "task": "W8-3 lane C stage-acquisition",
        "generated": result.manifest["generated"],
        "output_manifest": str(out),
        "ok": result.ok,
        "freeze_eligible": result.manifest["freeze_eligible"],
        "total_rows": len(result.rows),
        "bucket_counts": result.manifest["bucket_counts"],
        "superseded": result.manifest["superseded"],
        "notes": result.notes,
        "gates": [g.as_dict() for g in result.gates],
        "output_sha256": _sha256_file(out),
    }
    if "rebalance" in result.manifest:
        report["rebalance"] = result.manifest["rebalance"]
    (report_dir / "stage-acquisition-report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", "utf-8"
    )


def _main_stage(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="build_run_manifest.py stage-acquisition")
    ap.add_argument("--promoted", type=Path, default=REPO_ROOT / "eval/real/corpus/manifest.json")
    ap.add_argument("--fragment", type=Path, action="append", default=[], required=True)
    ap.add_argument("--out", type=Path, default=REPO_ROOT / "eval/real/corpus/manifest-w8-3.json")
    ap.add_argument(
        "--report-dir", type=Path, default=REPO_ROOT / "eval/reports/session-93/w8-3/lane-C"
    )
    args = ap.parse_args(argv)
    try:
        result = stage_acquisition(args.promoted, list(args.fragment))
    except StagingRefused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    emit_staging(result, out=args.out, report_dir=args.report_dir)
    for g in result.gates:
        print(f"{g.verdict:5s} {g.gate_id:5s} {g.name}")
    print(f"\nrows={len(result.rows)} buckets={result.manifest['bucket_counts']}")
    print(f"manifest -> {args.out}\nreport   -> {args.report_dir}")
    return 0 if result.ok else 1


def _main_stage_rebalance(argv: list[str]) -> int:
    """The corpus-rebalance staging (H-M0.7): the promoted (or candidate) manifest, minus the held-out list, plus the
    fragments, every row stamped with its group, gated by G1..G-X1 and the rebalance gates. With no fragment it gates
    a candidate as it stands (plan step M1.7). It writes the --out path and the report only; never manifest.json."""
    from rebalance_lists import ListRefused, load_held_out, load_protected, load_transcript_registry

    ap = argparse.ArgumentParser(prog="build_run_manifest.py stage-rebalance")
    ap.add_argument("--promoted", type=Path, default=REPO_ROOT / "eval/real/corpus/manifest.json")
    ap.add_argument(
        "--held-out", type=Path, required=True, help="the held-out list (it may hold no entry)"
    )
    ap.add_argument(
        "--protected", type=Path, default=None, help="the keep-first sha256 (census KEEP-FIRST.tsv)"
    )
    ap.add_argument("--transcript-registry", type=Path, default=None)
    ap.add_argument(
        "--worldspec",
        type=Path,
        default=Sources().worldspec,
        help="the synthetic set's specification: twin_of is filled from its twin pairs (OI-906)",
    )
    ap.add_argument("--fragment", type=Path, action="append", default=[])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--report-dir", type=Path, required=True)
    args = ap.parse_args(argv)
    # fold r1 F7: a run never writes over the manifest it reads. Exit 1 is the normal state until every floor is met,
    # so a caller reads the verdicts by gate id and stages each run to a NEW file before it replaces the candidate.
    if Path(args.out).resolve() == Path(args.promoted).resolve():
        print(
            f"REFUSED: --out {args.out} is the --promoted file: write the run to a new file, read its gates, then "
            "replace the candidate",
            file=sys.stderr,
        )
        return 2
    try:
        rb = Rebalance(
            held_out=load_held_out(args.held_out),
            protected=load_protected(args.protected) if args.protected else frozenset(),
            transcripts=(
                load_transcript_registry(args.transcript_registry)
                if args.transcript_registry
                else None
            ),
            protected_sha256=_sha256_file(args.protected) if args.protected else None,
            transcripts_sha256=(
                _sha256_file(args.transcript_registry) if args.transcript_registry else None
            ),
            worldspec=args.worldspec,
        )
        result = stage_acquisition(args.promoted, list(args.fragment), rebalance=rb)
    except (StagingRefused, ListRefused, BuildError) as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    try:
        emit_staging(result, out=args.out, report_dir=args.report_dir)
    except ValueError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    for g in result.gates:
        print(f"{g.verdict:5s} {g.gate_id:5s} {g.name}")
    print(f"\nrows={len(result.rows)} buckets={result.manifest['bucket_counts']}")
    print(f"manifest -> {args.out}\nreport   -> {args.report_dir}")
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
