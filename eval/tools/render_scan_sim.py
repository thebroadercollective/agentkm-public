#!/usr/bin/env python3
"""Scan-simulation corpus renderer (Wave 6b Phase 2 rebuild).

Regenerates the "scanned paper" eval corpus from
``corpus-prep/been-converted/`` originals. Replaces the earlier page-1-only
ad hoc pipeline (never committed, no seed, no reproducibility) with a
committed, seeded, reproducible script.

Two output shapes, chosen per document (see ``SINGLE_PAGE_DOCS``):

- **Most documents -> one multi-page scanned PDF**, capped at
  ``--page-cap`` pages. A file is one *document* to the KM pipeline; N loose
  page PNGs would shatter one article into N unrelated single-page
  documents, each independently claim-extracted and entity-resolved with no
  cross-page context. A multi-page PDF is one document with N pages -- the
  shape the pipeline already handles (Allen-Strange 168pg, rfc5246 104pg).
- **A handful of documents -> a single degraded PNG** (the old shape),
  kept so the PNG single-page intake path and the single-page Gate-A
  exemption keep a real exercise against real corpus content.

Pipeline per document (matches ``corpus-prep/CLAUDE.md``'s Session-1
approach, now scripted and seeded):

1. Convert source -> PDF: ``.pdf`` used directly; ``.html``/``.mhtml`` via
   ``google-chrome --headless --print-to-pdf`` (run inside a
   ``unshare --net`` network namespace -- belt-and-suspenders with
   ``--disable-remote-fonts --disable-background-networking`` for
   determinism and the Locality invariant, NFR-1); ``.txt`` via
   ``soffice --headless --convert-to pdf``.
2. For each emitted page: ``pdftoppm -f N -l N -r <dpi>`` rasterizes the
   page to PNG, and ``pdftotext -f N -l N`` on the *same* PDF emits the
   page's ground-truth transcript. Because the raster IS a rendering of
   that exact page, the transcript is exact by construction -- there is no
   pagination-alignment problem to solve after the fact.
   **Before anything of a document is written**, a Farsi (``fa``) or
   Arabic (``ar``) render must pass the right-to-left transcript check of
   record, ``eval/tools/rtl_transcript_check.py`` (lane fa-scan's tool,
   imported here, never re-implemented; owner ruling R-142-40), on every
   page it emits: an HTML/web-archive/plain-text source is checked against
   its own logical-order text (``independent``), a PDF source against its
   own extracted text, every native page (``same-extraction``). A page the
   check refuses refuses the whole render. ``main`` checks every selected
   document this way before it renders or cleans anything.
3. Each page image is degraded with one of four augraphy tiers
   (light/medium/heavy/severe), assigned per-document: by hash of the
   document's name (as before), or the tier ``--tier`` requests.
4. Multi-page documents have their degraded pages reassembled into a
   single multi-page PDF (Pillow ``save_all``); single-page documents write
   one degraded PNG.

Safety contract (T-S1, 2026-07-28 -- this tool is run against a directory
tree that holds hand-placed, unreproducible data):

- **Nothing pre-existing is ever deleted.** The transcripts directory is no
  longer ``rmtree``'d; a document whose transcripts already exist is a loud
  refusal unless ``--clobber <transcripts-dir>`` is given, and even then only
  that document's *generated* ``<n>.txt`` / ``manifest.jsonl`` files go --
  foreign files and subdirectories (the OI-58 ``rfc5246/all.txt`` differential
  reference lives inside one) always survive.
- **The ``.hand-placed`` sentinel.** A per-document transcript directory
  containing a file named ``.hand-placed`` is refused outright -- with or
  without ``--clobber``, nothing in it is ever unlinked. Use it for
  unreproducible reference transcripts whose ``<n>.txt`` filenames are
  byte-indistinguishable from generated ones (the OI-58 rfc5246 pages, once
  split out of ``all.txt``, are exactly that).
- **The manifest is replaced atomically** (temp sibling + parse-back +
  ``os.replace``); ``scan-manifest.json`` lives in an unversioned directory,
  so a half-written file would be unrecoverable.
- **Selection is explicit.** ``--include-list FILE`` and/or positional file
  arguments; globbing the whole ``--source-dir`` requires ``--all``.
- **The manifest is merged**, keyed by ``output_filename`` (``--rewrite`` for
  the old full overwrite); re-rendering a document the manifest already knows
  needs ``--force``.
- **The one-shot old-PNG deprecation sweep is opt-in** (``--deprecate-old-pngs``).
- Every entry carries ``output_sha256`` + ``scan_of_sha256``; basename joins
  stay forbidden. ``--backfill-hashes`` fills them for older entries.
- **Every render record carries a declared language, its tier and the hash
  of its source** (session 142, plan step H-M1.5): ``language_declared``
  (``--language``, required for a render, one per invocation),
  ``degradation_tier`` with ``tier_basis`` (``requested`` / ``hash`` /
  ``legacy-pin``) and ``scan_of_sha256``. A checked render also records
  ``rtl_check`` (counts only, never text) on the entry and on each page.

Determinism: every random choice (tier assignment, DPI, augraphy's own
internal RNGs) is derived from ``--seed`` via ``doc_seed()``
(sha256-based, not Python's hash-randomization-sensitive ``hash()``), so a
fixed seed reproduces the manifest (tier/dpi/page-count per document)
exactly across runs -- and, since T-S1, *independently of which other
documents are in the same invocation* (see ``assign_tier``).
Chrome/soffice PDF *bytes* are not guaranteed byte-identical (embedded
timestamps, font-shaping nondeterminism); the per-page transcript and
manifest fields are what must reproduce, and that is what ``--seed``
controls. Nor are the degraded page bytes of every tier (measured, session
142, lane rb-render probe p02): augraphy's DirtyRollers (medium, severe)
draws from ``random`` inside numba-compiled code and BadPhotoCopy (severe)
from numba's parallel workers, generators that ``random_seed`` does not
reach. With no ``--tier``, the tier, DPI and per-page seeds are exactly
those of the renderer before the tier option was added.

Not part of the shipped ``km`` package -- a repo tool, loaded via
importlib.util by its test (plan convention for ``eval/tools/*.py``).

Run with the corpus-prep venv interpreter (has augraphy 8.2.6 + opencv;
do NOT add augraphy to agentkm's runtime deps):

    /home/user/source/corpus-prep/.venv/bin/python3 eval/tools/render_scan_sim.py \
        --language <code> (--include-list FILE | FILE ... | --all) [options]

(``--language`` is required for a render; ``--backfill-hashes`` needs none.)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, Literal

# The right-to-left transcript check of record lives beside this file (standard library only, by its own
# contract); this tool is run as a script and loaded by path, so its own folder is put on the import path.
_TOOLS_DIR = str(Path(__file__).resolve().parent)
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

import rtl_transcript_check as rtl  # noqa: E402

DEFAULT_SEED = 20260715
DEFAULT_PAGE_CAP = 20
DEFAULT_DPI_RANGE = (200, 300)
TIERS: tuple[str, ...] = ("light", "medium", "heavy", "severe")
SOURCE_EXTS = (".pdf", ".html", ".mhtml", ".txt")

#: The declared languages whose render must first pass the right-to-left transcript check (R-142-40).
RTL_CHECK_LANGUAGES: frozenset[str] = frozenset({"fa", "ar"})
#: Above this share of Arabic-script letters, a render declared as another language is refused: in the
#: corpus's languages such a text is Farsi or Arabic, and must be declared so and pass the check.
ARABIC_SCRIPT_MAJORITY = 0.5
#: A declared language is a two-letter lowercase ISO 639-1 code, the form of the manifest's language groups.
LANGUAGE_CODE_RE = re.compile(r"[a-z]{2}")
#: Where a render's tier came from: ``--tier``; the hash of the document's name; the pinned legacy table.
TIER_BASES: tuple[str, ...] = ("requested", "hash", "legacy-pin")

# Files this tool generates inside a per-document transcript directory. ONLY
# these are ever removed by --clobber; anything else (a hand-placed reference
# transcript, a subdirectory, a note) is left alone and reported.
GENERATED_TRANSCRIPT_RE = re.compile(r"^\d+\.txt$")
GENERATED_TRANSCRIPT_NAMES = frozenset({"manifest.jsonl"})

# Drop this file into a per-document transcript directory to declare its
# contents hand-placed and unreproducible: this tool then refuses to unlink
# ANYTHING there, even under --clobber. Needed because the OI-58 rfc5246
# reference, once split into `1.txt`, `2.txt`, ..., is byte-indistinguishable
# from generated output.
HAND_PLACED_SENTINEL = ".hand-placed"

# Drop this file into --output-dir to veto the one-shot old-PNG sweep for good.
NO_SWEEP_MARKER = ".no-deprecation-sweep"


class ScanSimError(RuntimeError):
    """A refusal: something would destroy or misdescribe existing data."""


# The documents kept as a single degraded PNG (old shape) rather than a
# multi-page PDF. Chosen as the narrowest-scope / shortest-rendered items in
# the 25-doc been-converted/ set -- the closest analogues to a genuine
# single-page slide/form/cover this corpus actually contains (none of the 25
# originals literally render to one page; these are the closest in spirit).
# Key = source basename WITHOUT extension. Value = the reason, for the
# manifest.
SINGLE_PAGE_DOCS: dict[str, str] = {
    "aiinference_dynamic-speculation-lookahead": (
        "shortest document in the 25-doc set (4 rendered pages) -- a short "
        "technical note, closest to a single-page memo"
    ),
    "crypto_ru_caesar-cipher-wikipedia": (
        "short encyclopedia stub describing a single algorithm (5 rendered pages)"
    ),
    "schumacher_en_1994-adelaide-collision-hill": (
        "single-incident summary article, narrow scope (5 rendered pages)"
    ),
    "ukraine_en_zaporizhzhia-iaea-wikinews": (
        "Wikinews brief -- news briefs are inherently short, single-topic items (5 rendered pages)"
    ),
    "schumacher_en_2002-season": (
        "shortest of the season-summary articles (6 rendered pages), still "
        "narrowly scoped vs. the 28-49pg multi-year articles in this set"
    ),
}

# The 25 bucket-A scans rendered on 2026-07-15 with ``DEFAULT_SEED`` under the
# OLD population-dependent `assign_tiers` cycle. Their tiers are SHIPPED
# metadata: they are recorded in corpus-prep/scan-manifest.json, copied into
# eval/real/corpus/manifest.json's `scan_params`, and describe binaries that
# are already ingested. The per-document derivation below cannot reproduce an
# arbitrary shuffle, so the shuffle's result is pinned here (for that seed
# only) rather than silently changed. New documents -- and any other --seed --
# use the derived tier.
LEGACY_TIERS: dict[str, str] = {
    "EPAImportRequirements": "medium",
    "GOST-56066-2014": "medium",
    "Nicky-Romero-Kickstart-2-Manual": "light",
    "aiinference_dynamic-speculation-lookahead": "severe",
    "aiinference_fp8-quantization-tensorrt": "heavy",
    "aiinference_kv-cache-reuse": "severe",
    "aiinference_llm-compressor-quantization-pruning": "light",
    "aiinference_mixture-of-experts": "light",
    "crypto_en_enigma-machine-wikipedia": "light",
    "crypto_en_rfc2104-hmac": "light",
    "crypto_en_sha-fips180-4": "medium",
    "crypto_ru_caesar-cipher-wikipedia": "medium",
    "crypto_ru_cryptanalysis-wikipedia": "heavy",
    "energy_ru_govt-energy-report": "medium",
    "energy_ru_natural-gas-wikipedia": "light",
    "energy_ru_ran-energy-forecast": "heavy",
    "schumacher_de_rivalitaet-villeneuve": "severe",
    "schumacher_en_1994-adelaide-collision-hill": "heavy",
    "schumacher_en_2002-season": "light",
    "skripal_govuk-response-statement": "medium",
    "skripal_wikipedia-overview": "heavy",
    "ukraine_en_bucha-massacre-wikipedia": "severe",
    "ukraine_en_zaporizhzhia-iaea-wikinews": "heavy",
    "ukraine_ru_mariupol-battle-wikipedia": "severe",
    "week-1-slides": "severe",
}


# ---------------------------------------------------------------------------
# Pure logic (unit tested hermetically -- no augraphy/cv2/chrome/soffice)
# ---------------------------------------------------------------------------


def doc_seed(seed: int, basename: str, salt: str = "") -> int:
    """Derive a reproducible non-negative signed-32-bit-safe seed for one
    (document, salt) pair from the run seed.

    Uses sha256 over an explicit UTF-8 string rather than Python's
    ``hash()``, which is deliberately randomized per-process
    (``PYTHONHASHSEED``) unless disabled -- sha256 gives the same integer on
    every run, every process, every Python version. Masked to 31 bits (not
    32): augraphy's ``AugraphyPipeline`` forwards ``random_seed`` straight
    into ``cv2.setRNGSeed()``, which takes a signed C int -- a full unsigned
    32-bit value can exceed ``INT32_MAX`` and raise ``ValueError``.
    """
    digest = hashlib.sha256(f"{seed}:{basename}:{salt}".encode()).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF


def assign_tier(basename: str, seed: int) -> str:
    """Degradation tier for ONE document -- a pure function of
    ``(seed, basename)``, exactly like :func:`assign_dpi`.

    T-S1 change 4. The previous implementation shuffled a balanced
    ``light/medium/heavy/severe`` cycle over the whole *sorted* basename list,
    so the tier of any given document depended on which OTHER documents were
    being rendered: adding bucket C (45 files) would silently rewrite the
    ``degradation_tier`` recorded for the 25 bucket-A scans already on disk and
    already referenced by ``eval/real/corpus/manifest.json``'s ``scan_params``,
    making their OCR stratification unreproducible. Per-document derivation is
    population-independent by construction.

    The price is that the spread is now statistical rather than exactly
    balanced (~n/4 per tier, not floor/ceil). Callers that need a balanced
    bucket -- T-S2's 45 -- check :func:`tier_histogram` over their selection
    and adjust the *selection*, never the assignment.
    """
    if seed == DEFAULT_SEED and basename in LEGACY_TIERS:
        return LEGACY_TIERS[basename]
    return TIERS[doc_seed(seed, basename, "tier") % len(TIERS)]


def resolve_tier(basename: str, seed: int, requested: str | None) -> tuple[str, str]:
    """The tier of one render and its basis (one of :data:`TIER_BASES`).

    ``requested`` (``--tier``) wins for every document, legacy-pinned or not.
    With no request the tier is exactly :func:`assign_tier`'s, unchanged."""
    if requested is not None:
        if requested not in TIERS:
            raise ScanSimError(f"unknown tier {requested!r}: want one of {', '.join(TIERS)}")
        return requested, "requested"
    basis = "legacy-pin" if seed == DEFAULT_SEED and basename in LEGACY_TIERS else "hash"
    return assign_tier(basename, seed), basis


def validate_language(code: object) -> str:
    """The declared language of a render, or a refusal: a two-letter lowercase ISO 639-1 code."""
    if not isinstance(code, str) or not LANGUAGE_CODE_RE.fullmatch(code):
        raise ScanSimError(
            "the declared language must be a two-letter lowercase ISO 639-1 code "
            f"(fa, ar, en, ru, zh, es, ...), not {code!r}"
        )
    return code


def assign_tiers(basenames: Iterable[str], seed: int) -> dict[str, str]:
    """Per-document tier assignment for a whole selection (see
    :func:`assign_tier`). Order-independent and population-independent."""
    return {basename: assign_tier(basename, seed) for basename in sorted(basenames)}


def tier_histogram(basenames: Iterable[str], seed: int) -> dict[str, int]:
    """Tier counts for a candidate selection -- how T-S2 checks that its 45
    documents actually spread across the four levels before rendering."""
    assignment = assign_tiers(basenames, seed)
    return {tier: sum(1 for t in assignment.values() if t == tier) for tier in TIERS}


def assign_dpi(
    basename: str, seed: int, lo: int = DEFAULT_DPI_RANGE[0], hi: int = DEFAULT_DPI_RANGE[1]
) -> int:
    """Per-document DPI in [lo, hi], deterministic from (seed, basename)."""
    rng = random.Random(doc_seed(seed, basename, "dpi"))
    return rng.randint(lo, hi)


def cap_pages(total_pages: int, cap: int = DEFAULT_PAGE_CAP) -> tuple[int, bool]:
    """Returns (pages_emitted, was_capped)."""
    if total_pages <= cap:
        return total_pages, False
    return cap, True


def classify_document(basename: str) -> tuple[Literal["pdf", "png"], str | None]:
    """Returns (output_kind, single_page_reason_or_None)."""
    if basename in SINGLE_PAGE_DOCS:
        return "png", SINGLE_PAGE_DOCS[basename]
    return "pdf", None


def sha256_file(path: Path) -> str:
    """Streaming sha256 of a file (scans run to tens of MB)."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Source selection (T-S1 change 2)
# ---------------------------------------------------------------------------


def read_include_list(path: Path) -> list[str]:
    """One basename per line; blank lines and ``#`` comments ignored.
    Extensions optional (``foo`` and ``foo.pdf`` both work)."""
    entries: list[str] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        stripped = line.split("#", 1)[0].strip()
        if stripped:
            entries.append(stripped)
    return entries


def _resolve_entry(source_dir: Path, entry: str) -> Path:
    """Resolve one include-list entry / positional arg to a source file."""
    candidate = Path(entry)
    if candidate.is_absolute() or candidate.parent != Path("."):
        if not candidate.is_file():
            raise ScanSimError(f"selected source does not exist: {entry}")
        if candidate.suffix.lower() not in SOURCE_EXTS:
            raise ScanSimError(f"unsupported source extension: {entry} (want {SOURCE_EXTS})")
        return candidate

    exact = source_dir / candidate.name
    if exact.is_file():
        if exact.suffix.lower() not in SOURCE_EXTS:
            raise ScanSimError(f"unsupported source extension: {entry} (want {SOURCE_EXTS})")
        return exact
    if exact.is_dir():
        raise ScanSimError(f"selected source is a directory, not a file: {exact}")

    matches = sorted(
        p
        for p in source_dir.glob(f"{candidate.name}.*")
        if p.is_file() and p.suffix.lower() in SOURCE_EXTS
    )
    if not matches:
        stem_dirs = sorted(p for p in source_dir.glob(f"{candidate.name}.*") if p.is_dir())
        if stem_dirs:
            raise ScanSimError(
                f"selected source {entry!r} matches only director(y|ies): "
                + ", ".join(str(p) for p in stem_dirs)
            )
        raise ScanSimError(f"selected source does not exist under {source_dir}: {entry}")
    if len(matches) > 1:
        names = ", ".join(p.name for p in matches)
        raise ScanSimError(f"ambiguous selection {entry!r} under {source_dir}: matches {names}")
    return matches[0]


def select_sources(
    source_dir: Path,
    *,
    include_list: Path | None = None,
    positional: Sequence[Path | str] = (),
    select_all: bool = False,
) -> list[Path]:
    """Decide WHICH documents this invocation renders.

    Globbing the whole ``--source-dir`` used to be the only behaviour, which
    made "render 45 of these 100 files" impossible without physically moving
    files around. It is now opt-in via ``--all``; the normal path is an
    ``--include-list`` and/or positional arguments. No selection at all is a
    refusal, never an implicit "everything".
    """
    if select_all and (include_list is not None or positional):
        raise ScanSimError("--all is exclusive: drop it, or drop the explicit file selection")

    if select_all:
        picked = [
            p for p in source_dir.glob("*") if p.is_file() and p.suffix.lower() in SOURCE_EXTS
        ]
    elif include_list is None and not positional:
        raise ScanSimError(
            "no documents selected: pass file arguments, --include-list FILE, or --all "
            "(refusing to silently render every file under the source dir)"
        )
    else:
        entries = list(read_include_list(include_list)) if include_list is not None else []
        entries += [str(p) for p in positional]
        picked = [_resolve_entry(source_dir, entry) for entry in entries]

    unique = sorted({p.resolve(): p for p in picked}.values(), key=lambda p: p.name)
    if not unique:
        raise ScanSimError(f"selection resolved to zero source documents (source-dir={source_dir})")
    return unique


# ---------------------------------------------------------------------------
# Transcript-directory safety (T-S1 change 1)
# ---------------------------------------------------------------------------


def _is_generated_transcript(path: Path) -> bool:
    if path.name == HAND_PLACED_SENTINEL:
        return False
    return path.is_file() and (
        bool(GENERATED_TRANSCRIPT_RE.match(path.name)) or path.name in GENERATED_TRANSCRIPT_NAMES
    )


def is_hand_placed(doc_dir: Path) -> bool:
    """True if the directory is declared hand-placed (see
    :data:`HAND_PLACED_SENTINEL`) and must never be cleaned."""
    return (Path(doc_dir) / HAND_PLACED_SENTINEL).exists()


def generated_transcript_entries(doc_dir: Path) -> list[Path]:
    if not doc_dir.is_dir():
        return []
    return sorted(p for p in doc_dir.iterdir() if _is_generated_transcript(p))


def foreign_transcript_entries(doc_dir: Path) -> list[Path]:
    """Everything in a per-document transcript dir this tool did NOT write --
    the OI-58 rfc5246 reference is exactly this. Never deleted, ever."""
    if not doc_dir.is_dir():
        return []
    return sorted(p for p in doc_dir.iterdir() if not _is_generated_transcript(p))


def clean_generated_transcripts(doc_dir: Path) -> None:
    """Remove one document's generated transcripts (``--clobber``); foreign entries are kept and named."""
    for path in generated_transcript_entries(doc_dir):
        path.unlink()
    kept = foreign_transcript_entries(doc_dir)
    if kept:
        print(
            f"[render_scan_sim] kept {len(kept)} non-generated entr(y|ies) in {doc_dir}: "
            + ", ".join(p.name for p in kept)
        )


def prepare_transcripts_dir(
    transcripts_dir: Path,
    basenames: Iterable[str],
    *,
    clobber: Path | None,
    defer_clean: bool = False,
) -> list[Path]:
    """Make room for this invocation's transcripts WITHOUT destroying anything.

    Replaces the old unconditional ``shutil.rmtree(transcripts_dir)``, which
    would take the hand-placed OI-58 differential-OCR reference with it.

    - Documents not being rendered are never touched.
    - A document being re-rendered over existing generated transcripts is a
      refusal unless ``--clobber`` names this very directory.
    - Even under ``--clobber``, only generated ``<n>.txt`` / ``manifest.jsonl``
      files are removed; foreign files and subdirectories survive.
    - A directory carrying the ``.hand-placed`` sentinel is refused outright,
      ``--clobber`` or not: its ``<n>.txt`` files look generated but are not.

    Returns the per-document directories that were cleaned -- or, with
    ``defer_clean``, that are to be cleaned: every refusal above is made, and
    nothing is removed; the caller cleans each one with
    :func:`clean_generated_transcripts` just before it writes that document
    (``main`` does, so a document refused or never reached keeps its old
    transcripts; review r1 F2).
    """
    transcripts_dir = Path(transcripts_dir)
    targets = [(name, transcripts_dir / name) for name in sorted(set(basenames))]

    sentinelled = [(name, d) for name, d in targets if is_hand_placed(d)]
    if sentinelled:
        listed = ", ".join(str(d) for _name, d in sentinelled)
        raise ScanSimError(
            f"selected document(s) have hand-placed transcripts ({HAND_PLACED_SENTINEL} "
            f"sentinel present): {listed}. Refusing to render over them -- these files are "
            "unreproducible reference data (OI-58). Remove the sentinel deliberately, or "
            "render to a different --transcripts-dir."
        )

    occupied = [(name, d) for name, d in targets if generated_transcript_entries(d)]
    if not occupied:
        return []

    clobber_ok = clobber is not None and Path(clobber).resolve() == transcripts_dir.resolve()
    if not clobber_ok:
        listed = ", ".join(name for name, _ in occupied)
        raise ScanSimError(
            f"{len(occupied)} selected document(s) already have transcripts under "
            f"{transcripts_dir}: {listed}. Refusing to overwrite. Re-run with "
            f"--clobber {transcripts_dir} to replace ONLY those documents' generated "
            "transcripts (other documents, foreign files and subdirectories are never touched)."
        )

    cleaned: list[Path] = []
    for _name, doc_dir in occupied:
        if not defer_clean:
            clean_generated_transcripts(doc_dir)
        cleaned.append(doc_dir)
    return cleaned


# ---------------------------------------------------------------------------
# scan-manifest.json read / merge / backfill (T-S1 changes 3 and 5)
# ---------------------------------------------------------------------------


def load_manifest(path: Path) -> dict | None:
    path = Path(path)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def check_rerender_conflicts(
    existing: dict | None, output_filenames: Iterable[str], *, force: bool
) -> None:
    """Pre-flight (before an hour of rendering): refuse to re-render a
    document the manifest already describes unless --force says so."""
    if existing is None or force:
        return
    known = {d["output_filename"] for d in existing.get("documents", [])}
    clash = sorted(set(output_filenames) & known)
    if clash:
        raise ScanSimError(
            "manifest already describes: "
            + ", ".join(clash)
            + " -- pass --force to re-render them (or --rewrite to start a new manifest)"
        )


def check_output_conflicts(
    output_dir: Path, output_filenames: Iterable[str], *, force: bool
) -> None:
    """Refuse to overwrite a rendered scan that is already on disk.

    The manifest check above is not enough on its own: a file can exist in
    ``--output-dir`` without a manifest row (or with the manifest pointed
    somewhere else), and overwriting it would silently change the bytes -- and
    therefore the sha256 -- of a document that is already ingested."""
    if force:
        return
    clash = sorted(n for n in set(output_filenames) if (Path(output_dir) / n).exists())
    if clash:
        raise ScanSimError(
            f"output files already exist under {output_dir}: "
            + ", ".join(clash)
            + " -- pass --force to overwrite them (their sha256 will change)"
        )


def check_page_png_conflicts(page_png_root: Path, basenames: Iterable[str], *, force: bool) -> None:
    """``--emit-page-pngs`` writes outside the output/manifest guards, and its
    PNGs become T-S4 goldset inputs (``OCRPage.image``) where silent byte drift
    is exactly the failure mode gold sets exist to prevent."""
    if force:
        return
    root = Path(page_png_root)
    clash = sorted(name for name in set(basenames) if any((root / name).glob("*.png")))
    if clash:
        raise ScanSimError(
            f"page PNGs already exist under {root} for: "
            + ", ".join(clash)
            + " -- pass --force to overwrite them (they may be goldset inputs)"
        )


def relative_page_paths(paths: Iterable[Path], manifest_dir: Path | None) -> list[str]:
    """Page-PNG paths as recorded in the manifest: relative to the manifest's
    own directory, so an entry stays resolvable if the tree is moved."""
    if manifest_dir is None:
        return [str(p) for p in paths]
    base = Path(manifest_dir).resolve()
    return [os.path.relpath(Path(p).resolve(), base) for p in paths]


def merge_manifest(
    existing: dict | None,
    new_entries: list[dict],
    *,
    seed: int,
    page_cap: int,
    dpi_range: list[int],
    force: bool = False,
) -> dict:
    """Read-modify-write the scan manifest, keyed by ``output_filename``.

    The old code ``write_text``-ed a manifest built only from THIS run's
    documents, which would have deleted the 25 bucket-A entries -- the only
    A<->B bridge that exists. Existing entries are preserved; a conflicting
    re-render (same output filename, different metadata) is an error unless
    ``force``.

    Top-level run parameters are NOT rewritten on merge -- they described the
    existing rows and would misdescribe them under a new seed. Each invocation
    appends its own parameters to ``runs`` instead; every entry also carries
    its own ``seed``.
    """
    if existing is None:
        merged = {
            "seed": seed,
            "page_cap": page_cap,
            "dpi_range": list(dpi_range),
            "generated_by": "eval/tools/render_scan_sim.py",
            "documents": [],
        }
        by_name: dict[str, dict] = {}
    else:
        merged = dict(existing)
        by_name = {d["output_filename"]: d for d in merged.get("documents", [])}

    conflicts = []
    for entry in new_entries:
        name = entry["output_filename"]
        prior = by_name.get(name)
        if prior is not None and prior != entry and not force:
            conflicts.append(name)
        by_name[name] = entry
    if conflicts:
        raise ScanSimError(
            "refusing to overwrite differing manifest entr(y|ies): "
            + ", ".join(sorted(conflicts))
            + " -- pass --force if the re-render is intended"
        )

    merged["documents"] = [by_name[k] for k in sorted(by_name)]
    merged.setdefault("generated_by", "eval/tools/render_scan_sim.py")
    if existing is not None:
        runs = list(merged.get("runs", []))
        # Never deduped: two genuinely distinct invocations can share every
        # parameter, and collapsing them would hide one. `index` + `at` keep
        # them distinguishable (wall-clock is fine -- this is a CLI tool).
        runs.append(
            {
                "index": len(runs) + 1,
                "at": datetime.now(UTC).isoformat(timespec="seconds"),
                "seed": seed,
                "page_cap": page_cap,
                "dpi_range": list(dpi_range),
                "documents": len(new_entries),
            }
        )
        merged["runs"] = runs
    return merged


def backfill_hashes(manifest: dict, *, output_dir: Path, source_dir: Path) -> int:
    """Fill in ``output_sha256`` / ``scan_of_sha256`` for entries written
    before those join keys existed (the shipped 25). Never overwrites a hash
    that is already recorded; never invents one for a file it cannot read --
    a missing file leaves the field ``None`` and prints a warning, because a
    fabricated join key is worse than an absent one."""
    filled = 0
    for entry in manifest.get("documents", []):
        changed = False
        if not entry.get("output_sha256"):
            out_path = Path(output_dir) / entry["output_filename"]
            if out_path.is_file():
                entry["output_sha256"] = sha256_file(out_path)
                changed = True
            else:
                entry.setdefault("output_sha256", None)
                print(f"[render_scan_sim] WARNING missing output file: {out_path}")
        if not entry.get("scan_of_sha256"):
            src_path = Path(source_dir) / entry["source_basename"]
            if src_path.is_file():
                entry["scan_of_sha256"] = sha256_file(src_path)
                changed = True
            else:
                entry.setdefault("scan_of_sha256", None)
                print(f"[render_scan_sim] WARNING missing source file: {src_path}")
        filled += int(changed)
    return filled


# ---------------------------------------------------------------------------
# Manifest shape
# ---------------------------------------------------------------------------


@dataclass
class ManifestEntry:
    source_basename: str
    source_ext: str
    output_filename: str
    output_kind: str
    dpi: int
    degradation_tier: str
    native_page_count: int
    pages_emitted: int
    capped: bool
    seed: int
    single_page_reason: str | None = None
    # Join keys (T-S1 change 5). Basename joins are forbidden -- the skripal
    # pair is the standing counter-example -- so every entry carries the
    # sha256 of the rendered output AND of the original it is a scan of.
    output_sha256: str | None = None
    scan_of_sha256: str | None = None
    # Relative paths (from the manifest's dir) of the per-page degraded PNGs,
    # when --emit-page-pngs kept them; needed for goldset `OCRPage.image`.
    page_images: list[str] | None = field(default=None)
    # OI-175: the tier APPLIED, as opposed to `degradation_tier` (the tier
    # REQUESTED, unchanged). Uniform value across the document's pages, or
    # "mixed" when a page fell back. `degrade_fallback_pages` lists the pages
    # whose severe pipeline was substituted; `degrade_retries_total` sums the
    # failed augraphy attempts across pages. Per-page detail lives in the
    # transcript manifest.jsonl. None on entries written before OI-175.
    tier_applied: str | None = None
    degrade_fallback_pages: list[int] | None = None
    degrade_retries_total: int | None = None
    # Session 142 (plan step H-M1.5). The declared language (None only when a
    # direct caller of `process_document` declared none, e.g. an arm renderer
    # of left-to-right text); where `degradation_tier` came from (TIER_BASES;
    # None for a direct caller); and, for a Farsi or Arabic render, the summary
    # of the right-to-left transcript check it passed (counts only).
    language_declared: str | None = None
    tier_basis: str | None = None
    rtl_check: dict | None = None

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# Conversion / rasterization / transcript extraction (subprocess-based; not
# unit tested -- exercised only by the live run)
# ---------------------------------------------------------------------------


def convert_to_pdf(src: Path, work_dir: Path, *, use_netns: bool = True) -> Path:
    """Convert `src` to a PDF under `work_dir`, returning the PDF path.

    ``.pdf`` sources are used directly (no copy). ``.html``/``.mhtml`` go
    through headless Chrome print-to-pdf; ``.txt`` through headless
    LibreOffice. Both external processes are run with no page
    header/footer (``--no-pdf-header-footer`` -- NOT
    ``--print-to-pdf-no-header``, which this Chrome version silently
    ignores) so the transcript extracted from the same PDF later is pure
    document content, not injected date/URL/page-number chrome.
    """
    ext = src.suffix.lower()
    if ext == ".pdf":
        return src

    out_pdf = work_dir / f"{src.stem}.pdf"
    if ext in (".html", ".mhtml"):
        chrome_cmd = [
            "google-chrome",
            "--headless",
            "--disable-gpu",
            "--no-sandbox",
            "--disable-remote-fonts",
            "--disable-background-networking",
            "--no-pdf-header-footer",
            f"--print-to-pdf={out_pdf}",
            str(src),
        ]
        cmd = (
            ["unshare", "--net", "--map-root-user", "--", *chrome_cmd] if use_netns else chrome_cmd
        )
        subprocess.run(cmd, check=True, capture_output=True)
    elif ext == ".txt":
        soffice_cmd = [
            "soffice",
            "--headless",
            "--convert-to",
            "pdf",
            "--outdir",
            str(work_dir),
            str(src),
        ]
        # The five words of km.common.soffice.NO_NETWORK_PREFIX, written out: this tool runs under the
        # corpus-prep interpreter, where the km package cannot be imported. The two are compared by
        # tests/unit/test_soffice_call_sites.py, which reads this file with ast.
        cmd = (
            ["unshare", "--user", "--map-current-user", "--net", "--", *soffice_cmd]
            if use_netns
            else soffice_cmd
        )
        subprocess.run(cmd, check=True, capture_output=True)
    else:
        raise ValueError(f"unsupported source extension: {ext!r} ({src})")

    if not out_pdf.exists() or out_pdf.stat().st_size == 0:
        raise RuntimeError(f"conversion produced no output PDF for {src}")
    return out_pdf


def pdf_page_count(pdf_path: Path) -> int:
    result = subprocess.run(["pdfinfo", str(pdf_path)], check=True, capture_output=True, text=True)
    for line in result.stdout.splitlines():
        if line.startswith("Pages:"):
            return int(line.split(":", 1)[1].strip())
    raise RuntimeError(f"pdfinfo did not report a Pages: line for {pdf_path}")


def extract_page_text(pdf_path: Path, page: int) -> str:
    result = subprocess.run(
        ["pdftotext", "-f", str(page), "-l", str(page), str(pdf_path), "-"],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def rasterize_page(pdf_path: Path, page: int, dpi: int, work_dir: Path) -> Path:
    """Rasterize one page to PNG, returning its path.

    ``pdftoppm -png <prefix>`` zero-pads the page number in a width that
    depends on internal poppler behaviour, not just this invocation's `-f/-l`
    range -- glob for the single output file rather than hardcoding a name.
    """
    prefix = work_dir / f"page_render_{page}"
    subprocess.run(
        [
            "pdftoppm",
            "-f",
            str(page),
            "-l",
            str(page),
            "-r",
            str(dpi),
            "-png",
            str(pdf_path),
            str(prefix),
        ],
        check=True,
        capture_output=True,
    )
    matches = sorted(work_dir.glob(f"{prefix.name}-*.png"))
    if not matches:
        raise RuntimeError(f"pdftoppm produced no output for page {page} of {pdf_path}")
    return matches[0]


# ---------------------------------------------------------------------------
# Augraphy degradation (lazy imports: augraphy/cv2 live ONLY in
# corpus-prep/.venv, never in agentkm's; importing them at module scope
# would break `pytest tests/unit/evalx/test_render_scan_sim.py` under
# agentkm's venv, which only exercises the pure logic above)
# ---------------------------------------------------------------------------


def _tier_pipeline(tier: str, seed: int):
    from augraphy import (
        AugraphyPipeline,
        BadPhotoCopy,
        DirtyDrum,
        DirtyRollers,
        Faxify,
        Folding,
        InkBleed,
        Jpeg,
        LowInkRandomLines,
        NoiseTexturize,
        ShadowCast,
    )

    if tier == "light":
        return AugraphyPipeline(
            ink_phase=[InkBleed(intensity_range=(0.1, 0.2), p=1)],
            paper_phase=[NoiseTexturize(sigma_range=(2, 4), p=1)],
            post_phase=[Jpeg(quality_range=(80, 92), p=1)],
            random_seed=seed,
        )
    if tier == "medium":
        return AugraphyPipeline(
            ink_phase=[InkBleed(intensity_range=(0.3, 0.5), p=1), LowInkRandomLines(p=1)],
            paper_phase=[NoiseTexturize(sigma_range=(3, 7), p=1), DirtyRollers(p=1)],
            post_phase=[Jpeg(quality_range=(60, 78), p=1)],
            random_seed=seed,
        )
    if tier == "heavy":
        return AugraphyPipeline(
            ink_phase=[InkBleed(intensity_range=(0.4, 0.7), p=1)],
            paper_phase=[NoiseTexturize(sigma_range=(5, 10), p=1), DirtyDrum(p=1), ShadowCast(p=1)],
            post_phase=[Faxify(p=1), Jpeg(quality_range=(40, 60), p=1)],
            random_seed=seed,
        )
    if tier == "severe":
        return AugraphyPipeline(
            paper_phase=[DirtyDrum(p=1), DirtyRollers(p=1)],
            post_phase=[
                BadPhotoCopy(p=1),
                Faxify(p=1),
                Folding(fold_count=3, p=1),
                Jpeg(quality_range=(25, 40), p=1),
            ],
            random_seed=seed,
        )
    raise ValueError(f"unknown degradation tier: {tier!r}")


def _severe_fallback_pipeline(seed: int):
    """Substitute stack without BadPhotoCopy, for the documented intermittent
    Numba JIT AssertionError (NoiseGenerator.generate_worley_noise parfor
    lowering). Not seed-driven around the bug -- the bug is a JIT compilation
    race, not RNG-dependent, so retries reuse the SAME seed first.

    NOT "equivalent severity" (OI-288): since ``randomize=0`` its geometry is a
    ±2° integer rotation with canvas expansion and nothing else, where the
    ``randomize=1`` era added a ±10° draw plus random scale, crop, translation,
    padding -- and the flips. Pages produced by this stack BEFORE and AFTER the
    ``randomize=0`` commit are not geometrically comparable, and the post-commit
    ones are milder than the severe tier they substitute."""
    from augraphy import AugraphyPipeline, DirtyDrum, DirtyRollers, Faxify, Folding, Geometric, Jpeg

    return AugraphyPipeline(
        paper_phase=[DirtyDrum(p=1), DirtyRollers(p=1)],
        post_phase=[
            Faxify(p=1),
            Folding(fold_count=3, p=1),
            # OI-288 / owner ruling S72 #1 (Option A): `randomize=1` made augraphy
            # DISCARD this ±2° skew and re-draw every geometric parameter, including
            # independent `fliplr`/`flipud` coin flips -- 42 of the corpus's 54
            # fallback pages came out rotated 180° or mirrored. `randomize=0` keeps
            # the configured skew and augraphy's no-flip defaults.
            #
            # It also removes everything else `randomize_parameters` drew: the
            # ±10° rotate_range, the anisotropic scale, the crop, the translation
            # and the padding. What remains is `run_rotation`'s INTEGER draw from
            # {-2..2} (so one page in five gets no skew at all) applied with
            # `expand=1`, which grows the canvas. Consequences: (i) future
            # `severe-fallback` pages are geometrically MILDER than the 54 shipped
            # ones -- never fold the two together in a stratified reading; (ii) the
            # investigation's "anomalous dims vs modal" detector will no longer
            # reliably spot a fallback page, which is exactly why the fallback
            # record (`degrade_fallback_pages`) is now the thing to read.
            Geometric(rotate_range=(-2, 2), randomize=0, p=1),
            Jpeg(quality_range=(25, 40), p=1),
        ],
        random_seed=seed,
    )


#: The ``tier_applied`` value recorded when the severe tier's pipeline was
#: replaced by ``_severe_fallback_pipeline`` (OI-175). Deliberately NOT
#: ``"severe"``: a stratifier that keys on ``tier_applied`` sees the
#: substitution and decides for itself whether to fold it into ``severe``.
SEVERE_FALLBACK_TIER = "severe-fallback"


@dataclass
class DegradeRecord:
    """What ``degrade_array`` actually did to one page (OI-175).

    Every tier-stratified number used to key on the tier REQUESTED; the
    retries and the severe-tier fallback substitution left no trace. This
    record travels with the page into the transcript ``manifest.jsonl`` and,
    summarised, into the ``ManifestEntry``.
    """

    tier_requested: str
    tier_applied: str
    #: Failed invocations of the requested tier's pipeline before the one that
    #: produced the image (0 on a clean render; == ``attempts`` on fallback).
    retries: int = 0
    fallback: bool = False
    #: ``repr``-ish text of the last failure seen, when any attempt failed.
    last_error: str | None = None

    def to_dict(self) -> dict:
        return {
            "tier_requested": self.tier_requested,
            "tier_applied": self.tier_applied,
            "degrade_retries": self.retries,
            "degrade_fallback": self.fallback,
            "degrade_last_error": self.last_error,
        }


def degrade_array(
    img,
    tier: str,
    seed: int,
    *,
    attempts: int = 3,
    tier_pipeline: Callable[[str, int], Any] | None = None,
    fallback_pipeline: Callable[[int], Any] | None = None,
) -> tuple[Any, DegradeRecord]:
    """Runs one decoded page image through the tier's augraphy pipeline and
    returns ``(image, record)``.

    Retries the SAME (tier, seed) pipeline up to `attempts` times to absorb
    the documented intermittent BadPhotoCopy/Numba JIT AssertionError; if it
    still fails on the severe tier, substitutes the documented
    equivalent-severity fallback combo rather than failing the whole page.
    Either way the ``DegradeRecord`` says what happened (OI-175).

    ``tier_pipeline`` / ``fallback_pipeline`` default to the augraphy
    builders; they are injectable so the retry/fallback bookkeeping is unit
    testable without augraphy (which lives only in corpus-prep/.venv).
    """
    build_tier = tier_pipeline or _tier_pipeline
    build_fallback = fallback_pipeline or _severe_fallback_pipeline

    last_exc: Exception | None = None
    for attempt in range(attempts):
        try:
            pipeline = build_tier(tier, seed)
            out = pipeline(img)
        except Exception as exc:  # noqa: BLE001 -- augraphy's Numba JIT bug is intermittent
            last_exc = exc
            continue
        return out, DegradeRecord(
            tier_requested=tier,
            tier_applied=tier,
            retries=attempt,
            fallback=False,
            last_error=_describe_exc(last_exc),
        )

    if tier == "severe":
        pipeline = build_fallback(seed)
        out = pipeline(img)
        return out, DegradeRecord(
            tier_requested=tier,
            tier_applied=SEVERE_FALLBACK_TIER,
            retries=attempts,
            fallback=True,
            last_error=_describe_exc(last_exc),
        )
    raise RuntimeError(
        f"augraphy pipeline for tier={tier!r} failed after {attempts} attempts"
    ) from last_exc


def _describe_exc(exc: Exception | None) -> str | None:
    if exc is None:
        return None
    return f"{type(exc).__name__}: {exc}"[:500]


def degrade_page_recorded(
    image_path: Path, tier: str, seed: int, *, attempts: int = 3
) -> tuple[Any, DegradeRecord]:
    """Reads ``image_path`` with cv2 and runs ``degrade_array`` on it.

    Returns ``(ndarray, DegradeRecord)`` -- the ndarray is BGR, per augraphy's
    ``AugraphyPipeline.__call__`` contract in 8.2.6 (it returns the augmented
    image directly, not a dict).
    """
    import cv2

    img = cv2.imread(str(image_path))
    if img is None:
        raise RuntimeError(f"cv2 could not read {image_path}")
    return degrade_array(img, tier, seed, attempts=attempts)


def degrade_page(image_path: Path, tier: str, seed: int, *, attempts: int = 3):
    """Compatibility wrapper: ``degrade_page_recorded`` minus the record."""
    return degrade_page_recorded(image_path, tier, seed, attempts=attempts)[0]


def _bgr_to_pil(bgr_ndarray):
    import cv2
    from PIL import Image

    rgb = cv2.cvtColor(bgr_ndarray, cv2.COLOR_BGR2RGB)
    return Image.fromarray(rgb)


def assemble_pdf(page_images: list, out_path: Path) -> None:
    if not page_images:
        raise ValueError("no pages to assemble into a PDF")
    first, rest = page_images[0], page_images[1:]
    first.save(out_path, save_all=True, append_images=rest)


# ---------------------------------------------------------------------------
# The right-to-left transcript check (session 142, plan step H-M1.5; R-142-40)
# ---------------------------------------------------------------------------


def emitted_pages(basename: str, native_pages: int, page_cap: int) -> tuple[list[int], bool]:
    """The pages a render emits and whether it was capped: page 1 alone for a
    single-page (PNG) document, pages ``1..cap`` otherwise."""
    if classify_document(basename)[0] == "png":
        return [1], native_pages > 1
    count, capped = cap_pages(native_pages, page_cap)
    return list(range(1, count + 1)), capped


@dataclass(frozen=True)
class Converted:
    """One document converted to PDF, with the transcripts of the pages a render would emit."""

    pdf_path: Path
    native_pages: int
    pages: list[int]
    capped: bool
    texts: dict[int, str]


def convert_and_read(src: Path, work_dir: Path, *, page_cap: int, use_netns: bool) -> Converted:
    """Convert ``src`` (the renderer's ONE call of :func:`convert_to_pdf`, so
    every conversion runs behind its no-network prefix; the call-site pin
    tests/unit/test_soffice_call_sites.py counts it) and extract the text of
    each page a render would emit. Shared by :func:`preflight_rtl` and
    :func:`process_document`. The isolation flag is keyword-only, with no
    default, so the pin's keyword scan sees every caller's value (review r1 F1)."""
    pdf_path = convert_to_pdf(src, work_dir, use_netns=use_netns)
    native_pages = pdf_page_count(pdf_path)
    pages, capped = emitted_pages(src.stem, native_pages, page_cap)
    texts = {page: extract_page_text(pdf_path, page) for page in pages}
    return Converted(pdf_path, native_pages, pages, capped, texts)


@dataclass(frozen=True)
class RtlChecked:
    """The check's results for the pages of one render (counts only, never text)."""

    source_kind: str
    results: dict[int, rtl.RtlCheckResult]

    def summary(self) -> dict:
        verdicts = Counter(result.verdict for result in self.results.values())
        return {
            "check_version": rtl.CHECK_VERSION,
            "check_sha256": sha256_file(Path(rtl.__file__)),
            "source_kind": self.source_kind,
            "modes": dict(sorted(Counter(r.mode for r in self.results.values()).items())),
            "pages_checked": len(self.results),
            "verdicts": dict(sorted(verdicts.items())),
        }


def arabic_script_share(texts: Iterable[str]) -> float:
    """The share of Arabic-script letters (Unicode bidirectional class AL)
    among all letters of ``texts``; 0.0 when there is no letter."""
    letters = arabic = 0
    for text in texts:
        for ch in text:
            if unicodedata.category(ch).startswith("L"):
                letters += 1
                arabic += unicodedata.bidirectional(ch) == "AL"
    return arabic / letters if letters else 0.0


def check_rtl_transcripts(
    src: Path, pdf_path: Path, native_pages: int, texts: dict[int, str], language: str | None
) -> RtlChecked | None:
    """Run the right-to-left transcript check of record on the transcripts a
    render is about to write, or refuse the render (``ScanSimError``).

    - A declared ``fa`` or ``ar`` render: every page in ``texts`` must pass
      (``pass`` or ``pass-ltr``) and at least one must hold right-to-left text
      (a render whose every page reads ``pass-ltr`` has a wrong label or no
      text layer); one refused page refuses the render. The
      reference is the source's own logical-order text when it has one (HTML,
      web archive, plain text: ``independent``), else the PDF's own extracted
      text, every native page joined (``same-extraction``) -- the reading lane
      fa-scan's pack builder uses (scripts/fa/fa_scan_pack.py reference_text);
      also when the source's own text holds no right-to-left word. The
      summary records the reference that ran (``source_kind``) and the
      check's modes per page (``modes``).
    - Another declared language: not checked (``None``) -- unless most of the
      letters are Arabic script (more than :data:`ARABIC_SCRIPT_MAJORITY`):
      then the label is wrong for this corpus's languages and the render is
      refused, so that a wrong label cannot step round the check.
    - No declared language (a direct caller of ``process_document``): a
      transcript holding right-to-left text is refused, since nothing says it
      is not Farsi or Arabic; left-to-right text is not checked.

    The refusal names pages, verdicts and the check's count-only reasons, never
    transcript text."""
    if language is None:
        if any(rtl.has_rtl(text) for text in texts.values()):
            raise ScanSimError(
                f"{src.name}: the transcript holds right-to-left text and no language was "
                "declared: declare the language (a Farsi or Arabic render must first pass the "
                "right-to-left transcript check)"
            )
        return None
    if language not in RTL_CHECK_LANGUAGES:
        share = arabic_script_share(texts.values())
        if share > ARABIC_SCRIPT_MAJORITY:
            raise ScanSimError(
                f"{src.name}: declared {language!r}, but {share:.0%} of the letters of the pages it "
                "would emit are Arabic script: a Farsi or Arabic render is declared fa or ar and must "
                "first pass the right-to-left transcript check (no other Arabic-script language has "
                "a check of record); nothing of it was written"
            )
        return None
    source_kind = rtl.source_kind_of(src)
    reference = rtl.independent_reference(src) if source_kind == "independent" else None
    if reference is None or not rtl.has_rtl(reference):
        # A source reference with no right-to-left word (a mis-decoded charset, a web archive without an
        # HTML part) would leave the check with its built-in marks only (mode lexicon): the PDF's own
        # text is the stronger reference (review r1 F3).
        source_kind = "same-extraction"
        reference = "\f".join(
            texts[page] if page in texts else extract_page_text(pdf_path, page)
            for page in range(1, native_pages + 1)
        )
    results = {
        page: rtl.check_transcript(texts[page], reference, source_kind=source_kind)
        for page in sorted(texts)
    }
    if all(result.verdict == "pass-ltr" for result in results.values()):
        raise ScanSimError(
            f"{src.name}: declared {language!r}, but no page it would emit holds right-to-left text "
            "(every page reads pass-ltr): the label is wrong or the text layer is missing; nothing "
            "of it was written"
        )
    refused = [page for page, result in results.items() if not result.ok]
    if refused:
        detail = "; ".join(
            f"page {page}: {results[page].verdict} ({results[page].reason})" for page in refused
        )
        raise ScanSimError(
            f"{src.name}: the right-to-left transcript check ({rtl.CHECK_VERSION}, source "
            f"{source_kind}) refused page(s) {', '.join(str(p) for p in refused)} of this "
            f"{language!r} render; nothing of it was written: {detail}"
        )
    return RtlChecked(source_kind=source_kind, results=results)


def preflight_rtl(
    sources: Sequence[Path], *, language: str, page_cap: int, work_dir: Path, use_netns: bool
) -> None:
    """``main``'s first step for a Farsi or Arabic invocation: convert every
    selected document and check the pages it would emit, BEFORE any document is
    rendered and before any transcript is cleaned. Every refusal is listed.
    (``process_document`` checks again on the transcripts it actually writes.)"""
    refusals: list[str] = []
    for src in sources:
        doc_work = work_dir / src.stem
        doc_work.mkdir(parents=True, exist_ok=True)
        converted = convert_and_read(src, doc_work, use_netns=use_netns, page_cap=page_cap)
        try:
            check_rtl_transcripts(
                src, converted.pdf_path, converted.native_pages, converted.texts, language
            )
        except ScanSimError as exc:
            refusals.append(str(exc))
    if refusals:
        raise ScanSimError(
            f"{len(refusals)} of {len(sources)} selected document(s) refused by the right-to-left "
            "transcript check; nothing was rendered or cleaned:\n" + "\n".join(refusals)
        )


# ---------------------------------------------------------------------------
# Per-document orchestration
# ---------------------------------------------------------------------------


def process_document(
    src: Path,
    *,
    seed: int,
    tier: str,
    dpi: int,
    page_cap: int,
    output_dir: Path,
    transcripts_dir: Path,
    work_dir: Path,
    use_netns: bool,
    emit_page_pngs: bool = False,
    page_png_dir: Path | None = None,
    manifest_dir: Path | None = None,
    language: str | None = None,
    tier_basis: str | None = None,
    before_write: Callable[[], None] | None = None,
) -> ManifestEntry:
    """Render one document. ``language`` is its declared language (see
    :func:`check_rtl_transcripts` for what ``None`` means); a Farsi or Arabic
    render is refused, before anything of it is written, unless every page it
    emits passes the right-to-left transcript check. ``tier_basis`` is
    recorded as given (``main`` passes :func:`resolve_tier`'s). ``before_write``
    runs once the check has passed and before anything of the document is
    written (``main`` cleans the document's old transcripts there)."""
    if language is not None:
        validate_language(language)
    if tier_basis is not None and tier_basis not in TIER_BASES:
        raise ScanSimError(
            f"unknown tier basis {tier_basis!r}: want one of {', '.join(TIER_BASES)}"
        )
    basename = src.stem
    kind, reason = classify_document(basename)
    doc_work = work_dir / basename
    doc_work.mkdir(parents=True, exist_ok=True)

    converted = convert_and_read(src, doc_work, use_netns=use_netns, page_cap=page_cap)
    pdf_path, native_pages = converted.pdf_path, converted.native_pages
    pages, capped, texts = converted.pages, converted.capped, converted.texts
    # Refuses (ScanSimError) before any transcript, page image or output of this document is written.
    checked = check_rtl_transcripts(src, pdf_path, native_pages, texts, language)
    if before_write is not None:
        before_write()

    doc_transcript_dir = transcripts_dir / basename
    doc_transcript_dir.mkdir(parents=True, exist_ok=True)

    transcript_records: list[dict] = []
    page_png_paths: list[Path] = []
    pages_root = (page_png_dir or (output_dir / "pages")) / basename
    if emit_page_pngs:
        pages_root.mkdir(parents=True, exist_ok=True)

    def _keep_page_png(page: int, pil_img) -> None:
        if not emit_page_pngs:
            return
        page_path = pages_root / f"{page}.png"
        pil_img.save(page_path)
        page_png_paths.append(page_path)

    degrade_records: list[DegradeRecord] = []

    def _render_page(page: int) -> Any:
        """Transcript + rasterize + degrade for one page; appends the
        transcript record (with the OI-175 applied-tier fields) and returns
        the degraded PIL image."""
        text = texts[page]
        (doc_transcript_dir / f"{page}.txt").write_text(text, encoding="utf-8")

        raw_png = rasterize_page(pdf_path, page, dpi, doc_work)
        degraded, record = degrade_page_recorded(
            raw_png, tier, doc_seed(seed, basename, f"augraphy:{page}")
        )
        degrade_records.append(record)
        page_record = {
            "page": page,
            "file": f"{page}.txt",
            "provenance": "exact",
            "chars": len(text),
            **record.to_dict(),
        }
        if checked is not None:
            page_record["rtl_check"] = checked.results[page].to_dict()
        transcript_records.append(page_record)
        pil_img = _bgr_to_pil(degraded)
        _keep_page_png(page, pil_img)
        return pil_img

    pages_emitted = len(pages)
    if kind == "png":
        pil_img = _render_page(1)
        out_path = output_dir / f"{basename}.png"
        pil_img.save(out_path)
    else:
        pil_pages = [_render_page(page) for page in pages]
        out_path = output_dir / f"{basename}.pdf"
        assemble_pdf(pil_pages, out_path)

    with (doc_transcript_dir / "manifest.jsonl").open("w", encoding="utf-8") as fh:
        for record in transcript_records:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    applied = {r.tier_applied for r in degrade_records}
    return ManifestEntry(
        source_basename=src.name,
        source_ext=src.suffix.lstrip("."),
        output_filename=out_path.name,
        output_kind=kind,
        dpi=dpi,
        degradation_tier=tier,
        native_page_count=native_pages,
        pages_emitted=pages_emitted,
        capped=capped,
        seed=seed,
        single_page_reason=reason,
        output_sha256=sha256_file(out_path),
        scan_of_sha256=sha256_file(src),
        page_images=relative_page_paths(page_png_paths, manifest_dir) or None,
        tier_applied=applied.pop() if len(applied) == 1 else "mixed",
        degrade_fallback_pages=[
            page for page, r in enumerate(degrade_records, start=1) if r.fallback
        ],
        degrade_retries_total=sum(r.retries for r in degrade_records),
        language_declared=language,
        tier_basis=tier_basis,
        rtl_check=checked.summary() if checked is not None else None,
    )


def deprecate_old_set(output_dir: Path, deprecated_dir: Path) -> int:
    """Moves (not deletes) any pre-existing page-1-only PNGs out of
    `output_dir` into `deprecated_dir`, once. Idempotent via a marker file
    -- a second invocation (e.g. a reproducibility-test rerun) must NOT
    re-sweep that run's own freshly generated outputs into the deprecated
    pile."""
    marker = deprecated_dir / ".deprecated-marker"
    if marker.exists():
        return 0
    if (output_dir / NO_SWEEP_MARKER).exists():
        print(f"[render_scan_sim] {NO_SWEEP_MARKER} present in {output_dir}: sweep vetoed")
        return 0
    deprecated_dir.mkdir(parents=True, exist_ok=True)
    moved = 0
    if output_dir.exists():
        for png in output_dir.glob("*.png"):
            shutil.move(str(png), str(deprecated_dir / png.name))
            moved += 1
    marker.write_text(
        f"deprecated {moved} page-1-only PNG(s) on migration to render_scan_sim.py\n",
        encoding="utf-8",
    )
    return moved


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "files",
        nargs="*",
        help=(
            "source documents to render (basenames resolved under --source-dir, "
            "or absolute/relative paths). Combine with --include-list; mutually "
            "exclusive with --all"
        ),
    )
    parser.add_argument(
        "--include-list",
        type=Path,
        default=None,
        help="file with one source basename per line (# comments allowed)",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="render EVERY supported file under --source-dir (was the old implicit default)",
    )
    parser.add_argument(
        "--source-dir", type=Path, default=Path("/home/user/source/corpus-prep/been-converted")
    )
    parser.add_argument(
        "--output-dir", type=Path, default=Path("/home/user/source/corpus-prep/scan-converted")
    )
    parser.add_argument(
        "--transcripts-dir", type=Path, default=Path("/home/user/source/corpus-prep/scan-transcripts")
    )
    parser.add_argument(
        "--deprecated-dir",
        type=Path,
        default=Path("/home/user/source/corpus-prep/scan-converted-page1-DEPRECATED"),
    )
    parser.add_argument(
        "--manifest", type=Path, default=Path("/home/user/source/corpus-prep/scan-manifest.json")
    )
    parser.add_argument(
        "--work-dir", type=Path, default=None, help="scratch dir; a tempdir if omitted"
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument(
        "--tier",
        choices=TIERS,
        default=None,
        help=(
            "request this degradation tier for every selected document (recorded as "
            "tier_basis=requested). Default: the tier assigned by hash of the document's name, "
            "exactly as before"
        ),
    )
    parser.add_argument(
        "--language",
        default=None,
        help=(
            "REQUIRED for a render: the declared language of every selected document, a "
            "two-letter lowercase ISO 639-1 code (fa, ar, en, ...); one language per invocation. "
            "A Farsi (fa) or Arabic (ar) render must first pass the right-to-left transcript "
            "check (eval/tools/rtl_transcript_check.py) on every page it emits"
        ),
    )
    parser.add_argument("--page-cap", type=int, default=DEFAULT_PAGE_CAP)
    parser.add_argument("--dpi-min", type=int, default=DEFAULT_DPI_RANGE[0])
    parser.add_argument("--dpi-max", type=int, default=DEFAULT_DPI_RANGE[1])
    parser.add_argument(
        "--no-netns",
        action="store_true",
        help=(
            "skip `unshare --net` isolation for Chrome (only for hosts where "
            "unprivileged user namespaces are unavailable; --disable-remote-fonts "
            "--disable-background-networking still apply)"
        ),
    )
    parser.add_argument("--keep-work-dir", action="store_true")
    parser.add_argument(
        "--deprecate-old-pngs",
        action="store_true",
        help=(
            "run the one-shot 2026-07-15 migration sweep that MOVES pre-existing "
            "*.png out of --output-dir into --deprecated-dir. Opt-in: it already ran, "
            "and firing it again would sweep shipped bucket-A PNG scans"
        ),
    )
    parser.add_argument(
        "--clobber",
        type=Path,
        default=None,
        help=(
            "must name --transcripts-dir exactly; permits replacing the GENERATED "
            "transcripts of the selected documents only. Foreign files and "
            "subdirectories (e.g. the OI-58 rfc5246 reference) are never removed"
        ),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="allow re-rendering documents the manifest already describes",
    )
    parser.add_argument(
        "--rewrite",
        action="store_true",
        help=(
            "write a manifest containing ONLY this run's documents (the old "
            "overwrite behaviour). Default is read-modify-write merge"
        ),
    )
    parser.add_argument(
        "--emit-page-pngs",
        action="store_true",
        help="also keep each degraded page as a PNG (goldset OCRPage.image)",
    )
    parser.add_argument(
        "--page-png-dir",
        type=Path,
        default=None,
        help="where --emit-page-pngs writes (default: <output-dir>/pages/<basename>/)",
    )
    parser.add_argument(
        "--backfill-hashes",
        action="store_true",
        help=(
            "render nothing; fill missing output_sha256 / scan_of_sha256 on existing "
            "manifest entries from files already on disk"
        ),
    )
    return parser


def _write_manifest(path: Path, manifest: dict) -> None:
    """Atomic replace: serialize -> temp sibling -> parse back -> os.replace.

    ``scan-manifest.json`` is the only A<->B bridge and lives in a directory
    with no version control, so a partial write is unrecoverable. Serialization
    happens BEFORE anything touches the real path, the temp file is parsed back
    to prove it is valid JSON, and the temp file is removed on any failure.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        json.loads(tmp.read_text(encoding="utf-8"))
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)

    existing_manifest = load_manifest(args.manifest)

    if args.backfill_hashes:
        if existing_manifest is None:
            raise SystemExit(f"--backfill-hashes: no manifest at {args.manifest}")
        filled = backfill_hashes(
            existing_manifest, output_dir=args.output_dir, source_dir=args.source_dir
        )
        _write_manifest(args.manifest, existing_manifest)
        print(f"[render_scan_sim] backfilled join keys on {filled} entr(y|ies) -> {args.manifest}")
        return 0

    if args.language is None:
        raise SystemExit(
            "--language is required for a render: the declared language of the selected "
            "documents, a two-letter lowercase ISO 639-1 code (fa, ar, en, ...), one per invocation"
        )
    try:
        language = validate_language(args.language)
    except ScanSimError as exc:
        raise SystemExit(f"--language: {exc}") from exc

    try:
        sources = select_sources(
            args.source_dir,
            include_list=args.include_list,
            positional=args.files,
            select_all=args.all,
        )
    except ScanSimError as exc:
        raise SystemExit(str(exc)) from exc

    basenames = [s.stem for s in sources]
    tiers = {basename: resolve_tier(basename, args.seed, args.tier) for basename in basenames}

    planned_outputs = [
        f"{basename}.{'png' if classify_document(basename)[0] == 'png' else 'pdf'}"
        for basename in basenames
    ]
    try:
        check_rerender_conflicts(
            existing_manifest, planned_outputs, force=args.force or args.rewrite
        )
        check_output_conflicts(args.output_dir, planned_outputs, force=args.force)
        if args.emit_page_pngs:
            check_page_png_conflicts(
                args.page_png_dir or (args.output_dir / "pages"), basenames, force=args.force
            )
    except ScanSimError as exc:
        raise SystemExit(str(exc)) from exc

    owns_work_dir = args.work_dir is None
    work_dir = args.work_dir or Path(tempfile.mkdtemp(prefix="render_scan_sim_"))
    work_dir.mkdir(parents=True, exist_ok=True)

    entries: list[ManifestEntry] = []
    refusal: str | None = None
    try:
        if language in RTL_CHECK_LANGUAGES:
            # Before any document is rendered and before any transcript is cleaned (--clobber).
            preflight_dir = Path(tempfile.mkdtemp(prefix="rtl-preflight-", dir=work_dir))
            try:
                preflight_rtl(
                    sources,
                    language=language,
                    page_cap=args.page_cap,
                    work_dir=preflight_dir,
                    use_netns=not args.no_netns,
                )
            except ScanSimError as exc:
                raise SystemExit(str(exc)) from exc
            finally:
                if not args.keep_work_dir:
                    shutil.rmtree(preflight_dir, ignore_errors=True)

        args.output_dir.mkdir(parents=True, exist_ok=True)
        args.transcripts_dir.mkdir(parents=True, exist_ok=True)
        try:
            # Every refusal now; each document's old transcripts are cleaned just before it is written.
            to_clean = {
                doc_dir.name: doc_dir
                for doc_dir in prepare_transcripts_dir(
                    args.transcripts_dir, basenames, clobber=args.clobber, defer_clean=True
                )
            }
        except ScanSimError as exc:
            raise SystemExit(str(exc)) from exc

        if args.deprecate_old_pngs:
            moved = deprecate_old_set(args.output_dir, args.deprecated_dir)
            if moved:
                print(
                    f"[render_scan_sim] deprecated {moved} old page-1-only PNG(s) -> "
                    f"{args.deprecated_dir}"
                )

        for src in sources:
            basename = src.stem
            tier, tier_basis = tiers[basename]
            dpi = assign_dpi(basename, args.seed, args.dpi_min, args.dpi_max)
            try:
                entry = process_document(
                    src,
                    seed=args.seed,
                    tier=tier,
                    dpi=dpi,
                    page_cap=args.page_cap,
                    output_dir=args.output_dir,
                    transcripts_dir=args.transcripts_dir,
                    work_dir=work_dir,
                    use_netns=not args.no_netns,
                    emit_page_pngs=args.emit_page_pngs,
                    page_png_dir=args.page_png_dir,
                    manifest_dir=args.manifest.parent,
                    language=language,
                    tier_basis=tier_basis,
                    before_write=(
                        partial(clean_generated_transcripts, to_clean[basename])
                        if basename in to_clean
                        else None
                    ),
                )
            except ScanSimError as exc:
                # A refusal at write time (a wrong label in a run that is not Farsi or Arabic, or a Farsi
                # or Arabic second conversion that no longer passes): the documents already rendered are
                # still recorded below, then the run stops. This document's old transcripts, and those of
                # the documents after it, were not cleaned (review r1 F2).
                refusal = (
                    f"{exc} -- stopped; "
                    + (
                        f"the {len(entries)} document(s) rendered before it are recorded"
                        if entries
                        else "nothing was rendered"
                    )
                    + "; the transcripts of this document and of those after it were not cleaned"
                )
                break
            entries.append(entry)
            print(
                f"[render_scan_sim] {basename}: kind={entry.output_kind} tier={tier} dpi={dpi} "
                f"pages={entry.pages_emitted}/{entry.native_page_count} capped={entry.capped} "
                f"tier_basis={tier_basis} language={language}"
                + (f" rtl_check={entry.rtl_check['verdicts']}" if entry.rtl_check else "")
            )
    finally:
        if owns_work_dir and not args.keep_work_dir:
            shutil.rmtree(work_dir, ignore_errors=True)
    if refusal is not None and not entries:
        raise SystemExit(refusal)

    try:
        manifest = merge_manifest(
            None if args.rewrite else existing_manifest,
            [e.to_dict() for e in entries],
            seed=args.seed,
            page_cap=args.page_cap,
            dpi_range=[args.dpi_min, args.dpi_max],
            force=args.force or args.rewrite,
        )
    except ScanSimError as exc:
        raise SystemExit(str(exc)) from exc
    _write_manifest(args.manifest, manifest)
    print(
        f"[render_scan_sim] merged {len(entries)} document(s) into a manifest of "
        f"{len(manifest['documents'])} -> {args.manifest}"
    )
    if refusal is not None:
        raise SystemExit(refusal)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
