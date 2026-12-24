#!/usr/bin/env python3
"""Build the independent reference-text tree for the real corpus (Wave 6b Phase 2, T5).

Real retrieval/task gold is authored against TEXT files, but the raw corpus is
56 html / 46 pdf / 14 txt / 5 png / 4 mhtml — you cannot char-offset into a
PDF. The hinge (plan finding 5): ``map_gold_to_canonical`` slices the judged
span's TEXT out of the gold source file and locates that text in km's
CANONICAL text, so the gold source only needs to be *a text file containing
the same span text*. This tool derives that text from the immutable raw files
using extractors OUTSIDE km (wave-6b-real-gold-design.md §1 — gold must be
independent of the engine, or recall is 1.0 by construction):

- native PDF   → ``pdftotext`` (poppler; km parses with PyMuPDF/fitz)
- html         → ``lxml.html`` (libxml2; km uses bs4 + stdlib html.parser),
                 BLOCK-AWARE (newline at block boundaries — flat
                 ``text_content()`` measurably loses spans that straddle
                 blocks: 38/40 vs the 2 straddlers in the Phase-2 evidence)
- mhtml        → MIME-unpack first (stdlib ``email``, quoted-printable), THEN
                 lxml.html (lxml alone does not unpack MIME)
- image-only PDF / png → ``corpus-prep/scan-transcripts/`` (co-generated
                 ground truth, exact by construction). Image-only PDFs are
                 DETECTED (0 non-whitespace chars from pdftotext), never
                 hardcoded, and an empty extraction FAILS LOUD — a blank
                 reference file is never emitted.
- txt          → verbatim

Output tree: ``eval/real/corpus/{documents,scan-converted}/<raw filename>.txt``
(gitignored — NFR-1 / D-IMPL-73: corpus content never reaches the remote).
The corpus manifest (``eval/real/corpus/manifest.json``) gains a loader-shaped
``documents`` key (consumed by ``goldset._load_corpus_manifest``; relative
paths, ``format: "text"``, raw-file ``sha256`` for the content-addressed doc
join) while the census ``files`` key and its rubric-governed fields stay
untouched (``add_scan_manifest_rows.py`` round-trips unknown top-level keys).

``--divergence`` measures reference-vs-canonical agreement for every already-
ingested doc (canonical text under ``<canon>/<sha256>.txt``): samples spans
from the reference text and runs the REAL ``locate_span`` (verbatim →
whitespace-normalized) against km's canonical text. This is free content-loss
detection (OI-47's silently-dropped-alt-text bug class) and is a first-class
Phase-2 finding, not a footnote. Read-only: no database access at all.
"""

from __future__ import annotations

import argparse
import email
import email.policy
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

import lxml.html

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MANIFEST = REPO_ROOT / "eval" / "real" / "corpus" / "manifest.json"
DEFAULT_OUT_ROOT = REPO_ROOT / "eval" / "real" / "corpus"
DEFAULT_TRANSCRIPTS = Path.home() / "source" / "corpus-prep" / "scan-transcripts"
DEFAULT_CANON = Path("/srv/km/derived/canon")

#: HTML elements whose boundaries must become newlines in the reference text.
#: Flat text_content() concatenates site chrome/adjacent blocks into one line;
#: km's canonical text separates them with markdown structure, so a span
#: crossing a block boundary in flat text can NEVER locate. Inline tags
#: (a, b, i, span, em, code, …) are deliberately absent.
_BLOCK_TAGS = frozenset(
    """address article aside blockquote canvas caption dd details dialog div dl dt
    fieldset figcaption figure footer form h1 h2 h3 h4 h5 h6 header hgroup hr li
    main nav ol p pre section summary table tbody td tfoot th thead tr ul video
    """.split()
)
_SKIP_TAGS = frozenset({"script", "style", "head", "title", "noscript", "template"})


class ReferenceBuildError(RuntimeError):
    """A reference text could not be built — fail loud, never emit blank."""


# ---------------------------------------------------------------------------
# extractors
# ---------------------------------------------------------------------------


def is_blank(text: str) -> bool:
    """True when ``text`` carries zero non-whitespace characters."""
    return not text.strip()


def _collect_block_text(el, out: list[str]) -> None:
    tag = el.tag if isinstance(el.tag, str) else None  # comments/PIs have callable tags
    name = tag.lower() if tag else None
    if name in _SKIP_TAGS:
        return
    if name in _BLOCK_TAGS or name == "br":
        out.append("\n")
    if tag is not None and el.text:
        out.append(el.text)
    for child in el:
        _collect_block_text(child, out)
        if child.tail:
            out.append(child.tail)
    if name in _BLOCK_TAGS:
        out.append("\n")


def html_block_text(data: bytes | str) -> str:
    """Block-aware text rendering of an HTML document via lxml (libxml2)."""
    root = lxml.html.fromstring(data)
    out: list[str] = []
    _collect_block_text(root, out)
    text = "".join(out)
    text = re.sub(r"[ \t]+\n", "\n", text)  # strip trailing intra-line whitespace
    text = re.sub(r"\n{3,}", "\n\n", text)  # collapse blank-line runs
    return text.strip() + "\n"


def mhtml_block_text(data: bytes) -> str:
    """MIME-unpack an MHTML container (quoted-printable et al.), then lxml.

    Uses the FIRST ``text/html`` part — MHTML places the root document first
    (subresources follow). Raises ``ValueError`` when no HTML part exists.
    """
    msg = email.message_from_bytes(data, policy=email.policy.default)
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True)  # handles quoted-printable/base64
            charset = part.get_content_charset() or "utf-8"
            try:
                html = payload.decode(charset, errors="replace")
            except LookupError:  # unknown charset label in the wild
                html = payload.decode("utf-8", errors="replace")
            return html_block_text(html)
    raise ValueError("MHTML container has no text/html part")


def pdftotext(path: Path | str) -> str:
    """Poppler ``pdftotext`` in ``-raw`` (content-stream order) mode, UTF-8.

    ``-raw`` is a MEASURED choice, not a default: on the one ingested native
    PDF (GOST-70177-22, letter-spaced Cyrillic typography), poppler's default
    layout mode fabricates intra-word spaces ("возм ож ность") that neither
    verbatim nor whitespace-normalized span location can bridge — 8/40 sample
    spans located vs 38/40 with ``-raw`` against the same canonical text.
    Content-stream order can diverge from reading order on exotic layouts;
    that shows up as locate misses in ``--divergence`` and is rejected at
    gold-authoring time (gold_candidates.py), never silently mis-scored.
    Still km-independent by tool (poppler vs km's PyMuPDF/fitz)."""
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["pdftotext", "-enc", "UTF-8", "-raw", str(path), "-"],
        capture_output=True,
        check=True,
    )
    return proc.stdout.decode("utf-8")


def transcript_text(doc_dir: Path) -> str:
    """Concatenate a scan-transcript dir's per-page ``<N>.txt`` files in
    NUMERIC page order (1, 2, …, 10 — never the lexicographic 1, 10, 11 …),
    blank-line separated (block-aware by construction)."""
    doc_dir = Path(doc_dir)
    if not doc_dir.is_dir():
        raise FileNotFoundError(f"no scan-transcript directory: {doc_dir}")
    pages = sorted(
        (p for p in doc_dir.glob("*.txt") if p.stem.isdigit()), key=lambda p: int(p.stem)
    )
    if not pages:
        raise ReferenceBuildError(f"scan-transcript dir has no numbered pages: {doc_dir}")
    return "\n\n".join(p.read_text(encoding="utf-8").strip() for p in pages) + "\n"


def build_reference(entry: dict, *, transcripts_root: Path) -> tuple[str, str]:
    """Reference text for one census-manifest entry → ``(text, via)``.

    ``via`` ∈ verbatim-txt | lxml-html | mhtml+lxml-html | pdftotext |
    scan-transcripts. Image-only PDFs are detected by measurement (blank
    pdftotext output), and a blank final text always raises."""
    src = Path(entry["path"])
    fmt = entry["format"]
    if fmt == "txt":
        text, via = src.read_text(encoding="utf-8"), "verbatim-txt"
    elif fmt == "html":
        text, via = html_block_text(src.read_bytes()), "lxml-html"
    elif fmt == "mhtml":
        text, via = mhtml_block_text(src.read_bytes()), "mhtml+lxml-html"
    elif fmt == "pdf":
        text, via = pdftotext(src), "pdftotext"
        if is_blank(text):
            tdir = Path(transcripts_root) / src.stem
            if not tdir.is_dir():
                raise ReferenceBuildError(
                    f"{src.name}: image-only PDF (pdftotext extracted 0 non-whitespace "
                    f"chars) and no scan transcript at {tdir}"
                )
            text, via = transcript_text(tdir), "scan-transcripts"
    elif fmt == "png":
        tdir = Path(transcripts_root) / src.stem
        if not tdir.is_dir():
            raise ReferenceBuildError(f"{src.name}: png has no scan transcript at {tdir}")
        text, via = transcript_text(tdir), "scan-transcripts"
    else:
        raise ReferenceBuildError(f"{src.name}: unknown manifest format {fmt!r}")
    if is_blank(text):
        raise ReferenceBuildError(f"{src.name}: blank reference text (via {via})")
    return text, via


# ---------------------------------------------------------------------------
# tree + manifest build
# ---------------------------------------------------------------------------


def reference_relpath(entry: dict) -> str:
    """Manifest/gold doc path of an entry's reference text file, relative to
    the corpus root: ``<provenance dir>/<raw filename>.txt`` (the appended
    ``.txt`` keeps ``x.pdf`` / ``x.html`` siblings collision-free)."""
    src = Path(entry["path"])
    subdir = entry.get("provenance") or src.parent.name
    return f"{subdir}/{src.name}.txt"


def build_tree(manifest: dict, *, out_root: Path, transcripts_root: Path) -> tuple[list, list]:
    """Build every reference file + loader-shaped ``documents`` entries.

    Returns ``(documents_entries, failures)`` where failures are
    ``(raw_path, reason)`` — recorded loud, never silently skipped."""
    documents: list[dict] = []
    failures: list[tuple[str, str]] = []
    for entry in manifest["files"]:
        rel = reference_relpath(entry)
        try:
            text, via = build_reference(entry, transcripts_root=transcripts_root)
        except (ReferenceBuildError, ValueError, OSError, subprocess.CalledProcessError) as exc:
            failures.append((entry["path"], str(exc)))
            continue
        target = out_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        documents.append(
            {
                # loader-facing fields (goldset._load_corpus_manifest / _validate_retrieval)
                "path": rel,
                "format": "text",
                "sha256": entry["sha256"],  # RAW file sha — the km.documents join key
                # provenance / census extras (ride along, loader-tolerated)
                "raw_path": entry["path"],
                "source_format": entry["format"],
                "source_type": entry.get("source_type"),
                "language": entry.get("language"),
                "stage": entry.get("stage"),
                "provenance": entry.get("provenance"),
                "reference_via": via,
                "reference_chars": len(text),
                # pages km routes to OCR have no pdftotext-reachable reference
                # text — gold on those pages must come from transcripts or be
                # avoided (mixed docs: Bitwig, rfc5246, RU energy report).
                "scanned_pages": entry.get("scanned_pages"),
            }
        )
    documents.sort(key=lambda d: d["path"])
    return documents, failures


# ---------------------------------------------------------------------------
# reference-vs-canonical divergence (OI-47-class content-loss detection)
# ---------------------------------------------------------------------------


def sample_spans(text: str, *, n: int = 40, size: int = 180, min_chars: int = 40) -> list[str]:
    """Up to ``n`` word-boundary-trimmed sample spans spread evenly over ``text``."""
    spans: list[str] = []
    stripped = text.strip()
    if len(text) <= size:
        return [stripped] if len(stripped) >= min_chars else []
    step = max((len(text) - size) // max(n, 1), 1)
    for off in range(0, len(text) - size, step):
        window = text[off : off + size]
        start, end = window.find(" "), window.rfind(" ")
        span = window[start + 1 : end].strip() if 0 <= start < end else window.strip()
        if len(span) >= min_chars:
            spans.append(span)
        if len(spans) >= n:
            break
    return spans


def measure_divergence(
    documents: list[dict], *, out_root: Path, canon_root: Path, n: int = 40
) -> dict:
    """Locate reference-sourced spans in km's canonical text, per ingested doc.

    Uses the REAL ``locate_span`` (verbatim → whitespace-normalized, ambiguity
    fails loud) so the number measured here is exactly the mapping the live
    adapter will apply to gold. Docs without canonical text (not yet ingested /
    OCR pending) are reported as skipped, never counted as agreement."""
    from km.common.spanmap import read_canon_file
    from km.evalx.adapters_live_retrieval import AmbiguousSpanError, locate_span

    per_doc: list[dict] = []
    skipped: list[str] = []
    for entry in documents:
        canon_file = Path(canon_root) / f"{entry['sha256']}.txt"
        if not canon_file.is_file():
            skipped.append(entry["path"])
            continue
        canon = read_canon_file(canon_file)  # verbatim bytes (OI-641), never universal newlines
        ref = (Path(out_root) / entry["path"]).read_text(encoding="utf-8")
        located = ambiguous = missed = 0
        miss_samples: list[str] = []
        spans = sample_spans(ref, n=n)
        for span in spans:
            try:
                loc = locate_span(canon, span)
            except AmbiguousSpanError:
                ambiguous += 1
                continue
            if loc is None:
                missed += 1
                if len(miss_samples) < 3:
                    miss_samples.append(" ".join(span.split())[:80])
            else:
                located += 1
        per_doc.append(
            {
                "path": entry["path"],
                "via": entry.get("reference_via"),
                "source_format": entry.get("source_format"),
                "spans": len(spans),
                "located": located,
                "ambiguous": ambiguous,
                "missed": missed,
                "located_fraction": located / len(spans) if spans else None,
                "miss_samples": miss_samples,
            }
        )
    by_via: dict[str, dict] = defaultdict(lambda: {"spans": 0, "located": 0, "ambiguous": 0})
    for d in per_doc:
        agg = by_via[d["via"]]
        agg["spans"] += d["spans"]
        agg["located"] += d["located"]
        agg["ambiguous"] += d["ambiguous"]
    for agg in by_via.values():
        agg["located_fraction"] = agg["located"] / agg["spans"] if agg["spans"] else None
    return {"per_doc": per_doc, "by_via": dict(by_via), "skipped_not_ingested": skipped}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    ap.add_argument("--out-root", type=Path, default=DEFAULT_OUT_ROOT)
    ap.add_argument("--transcripts", type=Path, default=DEFAULT_TRANSCRIPTS)
    ap.add_argument("--canon", type=Path, default=DEFAULT_CANON)
    ap.add_argument("--divergence", action="store_true", help="measure only; build first")
    ap.add_argument("--spans", type=int, default=40)
    args = ap.parse_args(argv)

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))

    if args.divergence:
        documents = manifest.get("documents") or []
        if not documents:
            print("no `documents` entries in the manifest — run the build first", file=sys.stderr)
            return 1
        result = measure_divergence(
            documents, out_root=args.out_root, canon_root=args.canon, n=args.spans
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    documents, failures = build_tree(
        manifest, out_root=args.out_root, transcripts_root=args.transcripts
    )
    manifest["documents"] = documents
    manifest["documents_note"] = (
        "loader-shaped reference-text index (goldset._load_corpus_manifest): "
        "independently-extracted text derived from the raw files by "
        "eval/tools/build_reference_text.py; sha256 is the RAW file's hash "
        "(the km.documents join key). Census rows live under `files` (rubric-governed)."
    )
    args.manifest.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"reference files written: {len(documents)} / {len(manifest['files'])}")
    for path, reason in failures:
        print(f"FAILED: {path}: {reason}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
