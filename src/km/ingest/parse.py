"""Parse stage — text-layer probe, native format parsers, page renders.

Wave 3a Task 7 (FR-I2/I9/I10; addendum #9's PyMuPDF text-layer probe; Gate A
placement per M13). Pinned contract: docs/plans/wave-3a-spine-ingest.md.

Per-format parsers are pure-ish functions in ``PARSERS`` keyed by normalized
format. The stage handler is two-phase (review P-1): ``prepare`` reads the raw
(or converted) file, writes PageText artifacts / page renders / figure exports
atomically, and runs Gate A over the produced native pages; ``commit`` does the
fast DB writes (page_count, quarantine) and routes the next job — ``ocr`` when
any page failed the probe (ocr enqueues normalize itself), else ``normalize``.

Coverage note (review P-10): at parse time Gate A sees NATIVE pages only —
OCR-routed pages are excluded from numerator and denominator; the full-set
re-check happens at OCR completion (Task 8).
"""

from __future__ import annotations

import codecs
import functools
import itertools
import json
import logging
import re
import statistics
import unicodedata
import uuid
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from dataclasses import field as dc_field
from email import message_from_binary_file
from email import policy as email_policy
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, cast

import fitz  # PyMuPDF
import numpy as np
from sqlalchemy import text as sqltext
from sqlalchemy.engine import Connection

from km.common.config import count_tokens, get_tokenizer
from km.common.lang import (
    KNOWN,
    Script,
    dominant_script,
    is_multibyte_encoding,
    legacy_encoding_candidates,
)
from km.common.lang import active as active_languages
from km.common.mupdf import (
    page_find_tables,
    page_image_info,
    page_pixmap,
    page_text,
    page_text_clip_lines,
    page_text_dict,
    rect_area,
)
from km.ingest import pdf_digit_map as digit_map
from km.ingest import pdf_paragraphs as pj
from km.ingest.fences import is_fence_marker_line
from km.ingest.figures import (
    DroppedGraphic,
    FigureExporter,
    collapse_below_size_floor_blocks,
    collapse_below_size_floor_spans,
    docx_figures,
    figure_rel_path,
    figure_token,
    html_figures,
    image_png_at_edge,
    iter_pptx_shapes,
    merge_graphics_dropped,
    pdf_vector_figures,
    png_safe_pixmap,
    pptx_figures,
    record_drops,
)
from km.ingest.gates import (
    COVERAGE_CODE,
    GateOutcome,
    density_norm,
    gate_a,
    gate_eml_mojibake,
    gate_text_layer,
    region_lever,
    split_deferred_coverage,
)
from km.ingest.gates import _cfg as _gates_cfg
from km.ingest.letter_damage import UnnamedLetters, foreign_letters, unnamed_letters
from km.ingest.pagetext import (
    Figure,
    PageText,
    atomic_write_bytes,
    normalize_pagetext,
    read_pagetexts,
    write_pagetext,
)
from km.ingest.pdf_rtl_clusters import (
    ClusterIndex,
    ClusterTally,
    page_block_repairs,
    page_cluster_index,
    page_line_texts,
)
from km.ingest.pptx_structural import pptx_structural_lever, slide_runs, structural_verdict
from km.ingest.quarantine import (
    apply_quarantine,
    clear_deferred_quarantine,
    defer_quarantine,
    record_coverage_structural,
    record_digit_map_events,
    record_letter_damage,
    record_margin_lines,
    sync_digit_map_region,
    sync_encoding_residue_region,
)
from km.ingest.read_pass import (
    PassSupersededError,
    Publish,
    begin_pass,
    may_write,
    publisher,
    record_pass,
)
from km.ingest.text_layer import (
    TextLayerEvidence,
    TextLayerVerdict,
    arabic_dominant,
    check_text,
)
from km.ingest.typography import _SOFT_HYPHEN_RE as _SOFT_HYPHEN_RE
from km.ingest.typography import _strip_soft_hyphens as _strip_soft_hyphens
from km.ingest.typography import bidi_strip_tally, normalize_typography, strip_bidi_controls
from km.orchestrator.core import (
    DEDUPE_BATCH_CAP,
    Job,
    NextJob,
    StageContext,
    StageResult,
    batched_list,
)
from km.orchestrator.registry import register

if TYPE_CHECKING:  # lazy at runtime: both wheels are imported inside the functions that need them
    from bs4 import Tag
    from tokenizers import Tokenizer

    # lazy at runtime, as every langdetect import in this module
    from km.ingest.langdetect import TextLabels

logger = logging.getLogger(__name__)

# Fallback only — km.toml [intake].code_extensions (Task 1) is authoritative (M5).
DEFAULT_CODE_EXTENSIONS = ("py", "c", "h", "cpp", "js", "ts", "sql", "sh", "rs", "go", "java")

_HEADING_RE = re.compile(r"^Heading (\d)$")

#: OI-1084 (session 145 lane s145-pages): the AUTHORED docx code styles. Only an author writes a template's ``Code`` /
#: ``Source Code`` style, so consecutive paragraphs of it are a code run, fenced when THE LABEL GUARD allows
#: (:func:`_docx_render_parts`). Exact style names only. NOT a signal (two Opus FULL reviews, REVIEW-PAGES-opus M1 and
#: REVIEW-PAGES-r2-opus R2-M1): ``HTML Preformatted`` / ``HTML Code`` / ``Macro Text`` — Word's style for text pasted
#: from a web ``<pre>``, i.e. the bare-``<pre>`` case the html route refuses to fence without markup (OI-272 fold F1-1),
#: and no content signal separated code from list-shaped prose (RFC 5321's history list read und). ``Plain Text`` and
#: any font guess are not a signal either.
_DOCX_CODE_STYLES = frozenset({"Code", "Source Code"})


class UnsupportedFormatError(ValueError):
    """Extension/converted-path combination no parser handles (identify should not route these)."""


class MhtmlNoHtmlPartError(ValueError):
    """An mhtml archive with no text/html part — a saved page with nothing saved.
    Buckets as CORRUPT rather than surfacing as a bare stage exception."""


#: Longest edge (px) a scanned page image may have before parse_image re-encodes it.
#: parse_pdf's dpi=200 implicitly caps PDF-derived page renders; a raw image has no
#: such cap, and km-ocr has image limits. ~A4 at 200 dpi.
PNG_MAX_EDGE_PX = 2339
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class DocInfo:
    """The documents-row slice parse needs (loaded in prepare on a short connection)."""

    doc_id: uuid.UUID
    sha256: str
    ext: str
    source_type: str
    meta: dict
    filename: str


class ParsedFile(NamedTuple):
    """What every ``PARSERS[fmt]`` entry returns.

    A tuple subclass on purpose: ``pagetexts, ocr_pages, page_count`` keep their
    positions, so the pinned 3-value shape still holds for anything that unpacks the
    first three — ``encoding`` is a 4th, defaulted field.

    ``encoding`` is the charset that ACTUALLY produced the markdown in ``pagetexts``,
    reported by the parser that made the decision rather than re-derived afterwards
    (§A4; OI-272). It is ``None`` for formats with no byte-level charset decision to
    make: pdf/docx/pptx/xlsx text arrives already decoded from a container library, and
    an image carries no text at all. EML is not here — its body PageText is written at
    identify time, which is also where its MIME charset is recorded.
    """

    pagetexts: list[PageText]
    ocr_pages: list[int]
    page_count: int | None
    encoding: str | None = None
    #: A8 (OI-252): the graphics this parse decided NOT to recover as figures, in
    #: document order. A 5th, defaulted field — the 4-value shape every caller unpacks
    #: still holds, and `parse_document` reads this one by ATTRIBUTE. Carried out of the
    #: parser (rather than derived later) because only the parser knows WHY: a remote
    #: <img>, a DrawingML shape with no raster part, a sub-floor raster.
    drops: tuple[DroppedGraphic, ...] = ()
    #: A8 (fold m6): how many of those figures were exported on a CAPPED route — the only
    #: number `max_figures_per_doc` sizing may be read off. A 6th, defaulted field, read by
    #: ATTRIBUTE (the dry harvest); no unpacking caller sees it. Zero for the incumbent PDF
    #: raster route and for the OI-45 page route, both of which export uncapped.
    capped_figures: int = 0
    #: TC-FA-7 (Farsi DESIGN §2.1.2): the PDF parser's per-page text-layer readings — the pages
    #: routed to OCR on reversed-order evidence and the report-only ones. A 7th, defaulted
    #: field read by ATTRIBUTE; ``None`` for every document with no Arabic-script finding.
    text_layer: dict | None = None
    #: W1-6 / OI-1131 (DESIGN-W16 r1 2.7): rule pj1's stamp for ``documents.meta.pdf_paragraphs`` (counts only) — set
    #: only by the PDF parser with ``[pdf_paragraphs] join = "adjacent"`` and at least one native page. An 8th,
    #: defaulted field read by ATTRIBUTE; ``None`` everywhere else.
    pdf_paragraphs: dict | None = None
    #: OI-1230: the digit-map check's stamp (``km.ingest.pdf_digit_map.Reading.stamp``), a 9th defaulted field read by
    #: ATTRIBUTE; ``None`` with the lever off, for a non-PDF and for a PDF no font map of which names a digit.
    digit_map: dict | None = None
    #: OI-1284: the pages with letters the font does not name (``km.ingest.letter_damage``), a 10th defaulted field read
    #: by ATTRIBUTE; ``None`` for every PDF without one.
    letter_damage: dict | None = None
    #: D-3012: the bare-number lines a line-numbered document KEPT, counted by page; ``None`` writes nothing and retracts
    margin_lines: dict | None = None


@dataclass
class ParsePrep:
    """prepare() → commit() carrier."""

    page_count: int | None  # physical pages for paginated formats; None for page-0 formats
    ocr_pages: list[int]  # 1-based pages that failed the text-layer probe (sorted)
    outcomes: list[GateOutcome]  # Gate A over the native PageTexts
    encoding: str | None = None  # detected source charset; None unless a byte-oriented text format
    #: A8 (OI-252): graphics dropped rather than recovered, carried prepare -> commit so
    #: the audit rows, the ledger event and the `documents.meta` array are all written in
    #: the SAME transaction as the document's other rows (design §3's writing discipline —
    #: a rolled-back parse must leave no orphan record).
    drops: list[DroppedGraphic] = dc_field(default_factory=list)
    #: S75 seam 2 (OI-307): the 1-based pages that carry at least one EXPORTED figure. Page
    #: NUMBERS, not the PageTexts: the only consumer is
    #: ``gates.split_deferred_coverage``, and carrying the markdown through the
    #: prepare -> commit boundary for a set-membership test would put a whole document's text
    #: on the carrier for nothing.
    figure_pages: list[int] = dc_field(default_factory=list)
    #: OI-664 (R-122-43): whether ANY exported figure exists across the native PageTexts
    #: (page-0 formats included — ``figure_pages`` deliberately excludes page 0). The
    #: commit gate that decides whether the `figure` hop is needed reads this; a
    #: zero-figure document routes straight to normalize.
    has_figures: bool = False
    #: R-120-3 (c) (plan pcov row 2): the pptx structural-completeness reading, when the check RAN
    #: (lever ON, a pptx whose coverage verdict failed); ``None`` otherwise. Written to
    #: ``documents.meta.coverage_structural`` + one audit row in the parse transaction.
    coverage_structural: dict | None = None
    #: TC-FA-7 (Farsi DESIGN §2.1.2): the text-layer reading to record in
    #: ``documents.meta.text_layer`` — a PDF's per-page lists, or a non-PDF document's verdict
    #: with its counts. ``None`` (no Arabic-script finding) writes nothing and retracts a key an
    #: earlier parse of the same document left.
    text_layer: dict | None = None
    #: OI-917 / controller D-491: an e-mail body's ISOLATED C1 residue (counts only). Recorded as
    #: a DEGRADED ``ENCODING_RESIDUE`` region in commit unless a doc-scope quarantine wins;
    #: ``None`` retracts a region an earlier parse of the same document left.
    encoding_degraded: dict | None = None
    #: W11-5 (owner R-147-10 A; DESIGN-TITLES r3.1 s5): the file's own title field, read HERE in prepare by
    #: km.titles.file_title (bounded, fail-open: a raising reader is an error reading, never a parse failure) and
    #: written by commit into ``documents.meta.file_title`` as its own savepointed UPDATE (km.titles.pick.
    #: write_file_title). A ``km.titles.file_title.FileTitleReading``; ``None`` (a prep built elsewhere) writes nothing.
    file_title: Any = None
    #: W1-6 / OI-1131 (DESIGN-W16 r1 2.7): rule pj1's stamp, written by commit into ``documents.meta.pdf_paragraphs``;
    #: ``None`` (the lever off, a non-PDF, a PDF with no native page) retracts a key an earlier parse left.
    pdf_paragraphs: dict | None = None
    #: OI-1230: the digit-map check's stamp, written by commit into ``documents.meta.digit_map`` (``None`` retracts) with
    #: the degraded region of its ``refused_pages`` (native pages whose wrong digits could not be repaired).
    digit_map: dict | None = None
    #: OI-1284: ``documents.meta.letter_damage`` (a PDF's pages, or another format's count); ``None`` writes nothing and
    #: retracts an earlier parse's key.
    letter_damage: dict | None = None
    #: D-3012: the bare-number lines a line-numbered document KEPT, counted by page; ``None`` writes nothing and retracts
    margin_lines: dict | None = None


# --- BGE-M3 token counting (oversized-table check) ----------------------------
#
# Token counting delegates to km.common.config.get_tokenizer/count_tokens — the
# ONE home for the real BGE-M3 tokenizer (fail-loud ConfigError with fetch
# instructions when models/bge-m3-tokenizer.json is absent; no char-count
# heuristic, which UNDER-counts Cyrillic and would skip rasterizing oversized
# RU tables — reconciliation T7-3). A successful load is cached per path.

_tokenizers: dict[str, Tokenizer] = {}


def _tokenizer_for(cfg: dict) -> Tokenizer:
    key = str(cfg.get("chunk", {}).get("tokenizer_path", ""))
    tok = _tokenizers.get(key)
    if tok is None:
        tok = get_tokenizer(cfg)  # raises ConfigError when the artifact is missing
        _tokenizers[key] = tok
    return tok


# --- GFM helpers ---------------------------------------------------------------


# --- PDF table-detector artefact rejection (session 66 cover-layout defect) ------
#
# ``Page.find_tables()`` is a RULING/whitespace detector, not a semantic one: on a
# designed cover it finds an implicit grid over the layout's alignment guides and
# ``extract()`` then shreds the blurb per SYLLABLE across cells
# (``| L | a | su | pe | rvi | si | on |``). fr.pdf p.33 came out as a 31-column,
# 44-row pipe grid (45 pipe lines), 24 rows entirely empty, from a clean 1,343-char
# French text layer — text that survives but is unreadable, un-embeddable and un-quotable.
#
# Thresholds are measured (census over the 326 detector hits on every native page
# of the 20 table-bearing PDFs under /srv/km/raw, plus the T4 ground-truth tables
# under eval/synthetic-t4/corpus):
#
#   * empty-cell fraction — the artefact sits at 0.727. The highest real table with
#     short cells (a bit-numbering grid, 26 columns of single digits) sits at 0.269,
#     and the T4 merged-cell duty matrix (C2) at 0.150. 0.50 is mid-gap.
#   * median non-empty cell length — the artefact's syllable cells are 2 chars. The
#     T4 positives are 9 and 6. 4 chars is the smallest bound clearing both.
#
# Conjunctive on purpose: EITHER signal alone rejects a real table. A third
# candidate — "column count implausible for the page width" — was MEASURED AND
# REJECTED: the artefact's 31 columns over 594 pt is 19 pt/column, and the real
# bit-numbering table's 26 columns over 494 pt is the same 19 pt/column.
TABLE_ARTIFACT_EMPTY_FRACTION = 0.5
TABLE_ARTIFACT_MEDIAN_CELL_CHARS = 4


def table_is_layout_artifact(rows: Sequence[Sequence[object]]) -> bool:
    """True when a ``find_tables()`` hit is a LAYOUT artefact, not a table, and the
    region must fall back to the page's plain text flow.

    Deterministic, content-only (no model, no page geometry): a hit is rejected when
    it carries no content at all, or when it is BOTH mostly empty
    (``>= TABLE_ARTIFACT_EMPTY_FRACTION`` empty cells) AND made of sub-word
    fragments (median non-empty cell ``< TABLE_ARTIFACT_MEDIAN_CELL_CHARS`` chars).
    See the block comment above for the measured basis.
    """
    cells = [("" if c is None else " ".join(str(c).split())) for row in rows for c in row]
    if not cells:
        return True
    lengths = [len(c) for c in cells if c]
    if not lengths:
        return True  # a grid of nothing: 8 such hits in the /srv/km/raw census
    empty_fraction = 1.0 - len(lengths) / len(cells)
    return (
        empty_fraction >= TABLE_ARTIFACT_EMPTY_FRACTION
        and statistics.median(lengths) < TABLE_ARTIFACT_MEDIAN_CELL_CHARS
    )


# --- OI-982: Arabic-script PDF table cells in LOGICAL order (session 143, lane s143-falang) ----------------
#
# ``Table.extract()`` (PyMuPDF's find_tables port) assembles a cell's text from its characters in x order,
# so an Arabic-script cell comes out in VISUAL order — every word character-reversed ("کتابخانه" is extracted
# as "هناخباتک"). The page's text blocks (``page_text(page, "blocks")``, MuPDF's own text device) are in
# LOGICAL order on the same pages. Measured (lane probes p03/p04, counts only): every fa PDF table chunk on
# km with >= 10 Arabic-script words reads as reversed by TC-FA-7's lexicon detector, no fa HTML table does,
# and the extractor's quotes of those cells cannot ground (it writes the words in logical order).
#
# The fix re-reads ONLY a cell that carries an Arabic-script letter, through MuPDF's text device clipped to
# the cell's box, and ACCEPTS the re-read only when it holds exactly the same non-whitespace characters as
# the ``extract()`` text (a multiset: the same letters, digits, marks and punctuation, reordered) AND the same
# multiset of digit runs (measured: MuPDF's re-read reverses an Arabic-Indic digit run inside RTL text, 15
# cells on the fa pilot clone's PDFs, so a reordering that rewrites a number is refused). Anything else — a
# clip that picks up a neighbour's glyph or drops one, or a reversed number — keeps ``extract()``'s text and
# is counted as a fallback, so a cell is either the same characters (and numbers) in logical order or
# byte-identical to today. Review fold (REVIEW-falang-opus findings 1-2): the digit-run multiset alone admits a
# re-read that swaps the GROUPS around a separator (a decimal below one read back as hundreds over zero), so the
# multiset of WHOLE numeric tokens (digit runs joined by one or two non-digit, non-space characters or by
# whitespace alone, whitespace removed; see _NUM_TOKEN_RE) must match
# too; and the clip's lines come in content-stream order, so they are ordered top-down by baseline (lines on one
# baseline, within half a line height, keep stream order: a mixed-direction visual line stays as MuPDF reads it).
# A cell with no Arabic-script letter, and every table without one, is never touched (byte-identical).
_ARABIC_SCRIPT_LETTER_RE = re.compile(
    r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]"
)


@dataclass
class RtlCellTally:
    """Per-page counts of the OI-982 re-read (no text): Arabic-script cells seen, re-read (accepted), kept
    because the re-read's characters differed (fallback), kept because the re-read was identical."""

    rtl_cells: int = 0
    reread: int = 0
    fallback: int = 0
    unchanged: int = 0


#: A run of digits (ASCII, Arabic-Indic, extended Arabic-Indic / Persian): the OI-982 number guard's unit.
_DIGIT_RUN_RE = re.compile(r"[0-9\u0660-\u0669\u06F0-\u06F9]+")


def _nonws_multiset(s: str) -> list[str]:
    return sorted(ch for ch in s if not ch.isspace())


def _digit_runs(s: str) -> list[str]:
    return sorted(_DIGIT_RUN_RE.findall(s))


#: A whole numeric token: digit runs joined by ONE OR TWO non-digit, non-space characters (whitespace allowed on either
#: side) OR by whitespace alone; whitespace is removed before comparing. Two, not one (re-review r3 finding 2): a
#: separator can be carried as two code points (a letter plus ZWNJ / RLM / ZWSP / a combining mark, a tatweel plus a
#: letter, or "%" plus a dash in a range), and a wider joiner only ever adds refusals. Any character, not a list of separators:
#: re-review r2 finding 1 measured a font that carries the Persian decimal / grouping slash as an Arabic LETTER (U+0646),
#: and the re-read swapped the digit groups around it in 24 cells; a fixed list also missed a percent sign, an Arabic
#: comma, an en dash or a minus moving between numbers. Whitespace joins because a decimal whose separator the text
#: layer lacks reads as "0 67". The cost is conservative: two numbers around one joining character must keep their
#: order, so some correct re-reads fall back to today's text.
_NUM_TOKEN_RE = re.compile(
    r"[0-9\u0660-\u0669\u06F0-\u06F9]+"
    r"(?:(?:\s*[^\s0-9\u0660-\u0669\u06F0-\u06F9]{1,2}\s*|\s+)[0-9\u0660-\u0669\u06F0-\u06F9]+)*"
)


def _numeric_tokens(s: str) -> list[str]:
    return sorted("".join(m.group(0).split()) for m in _NUM_TOKEN_RE.finditer(s))


def clip_lines_top_down(lines: Sequence[tuple[float, float, str]]) -> str:
    """The clipped read's ``(baseline y, line height, text)`` lines (stream order) as text, ordered TOP-DOWN: a stable
    sort on the baseline, then every line within half a line height of its cluster's first baseline joins that
    cluster in STREAM order (one visual line split at a direction change keeps MuPDF's run order); clusters are
    emitted top to bottom, lines joined with newlines (OI-982 review finding 2)."""
    order = sorted(range(len(lines)), key=lambda i: lines[i][0])
    clusters: list[list[int]] = []
    anchor = 0.0
    for i in order:
        y, h, _t = lines[i]
        if clusters and y - anchor <= max(h, 1.0) / 2:
            clusters[-1].append(i)
        else:
            clusters.append([i])
            anchor = y
    return "\n".join(lines[i][2] for c in clusters for i in sorted(c))


def rtl_cells_logical(
    rows: list[list[object]],
    cell_boxes: Sequence[Sequence[object]],
    clip_text: Callable[[tuple[float, float, float, float]], str],
    tally: RtlCellTally | None = None,
) -> list[list[object]]:
    """``rows`` (``Table.extract()``) with each Arabic-script cell replaced by ``clip_text(box)`` when that
    re-read holds the same non-whitespace characters (OI-982; see the block comment above). ``cell_boxes``
    are the table's ``rows[i].cells`` (a box or None per cell, the same shape as ``rows``). Pure of fitz:
    ``clip_text`` is the page's clipped text read (the caller binds it), so the rule is unit-testable."""
    out: list[list[object]] = []
    for ri, row in enumerate(rows):
        boxes = cell_boxes[ri] if ri < len(cell_boxes) else ()
        new_row: list[object] = []
        for ci, cell in enumerate(row):
            box = boxes[ci] if ci < len(boxes) else None
            if (
                not isinstance(cell, str)
                or box is None
                or not _ARABIC_SCRIPT_LETTER_RE.search(cell)
            ):
                new_row.append(cell)
                continue
            if tally is not None:
                tally.rtl_cells += 1
            x0, y0, x1, y1 = (float(v) for v in cast(Sequence[float], box))
            got = clip_text((x0, y0, x1, y1)).strip()
            if got == cell.strip():
                if tally is not None:
                    tally.unchanged += 1
                new_row.append(cell)
            elif (
                _nonws_multiset(got) == _nonws_multiset(cell)
                and _digit_runs(got) == _digit_runs(cell)
                and _numeric_tokens(got) == _numeric_tokens(cell)
            ):
                if tally is not None:
                    tally.reread += 1
                new_row.append(got)
            else:
                if tally is not None:
                    tally.fallback += 1
                new_row.append(cell)
        out.append(new_row)
    return out


def _table_rows_logical(
    page: fitz.Page,
    tab: Any,
    tally: RtlCellTally | None = None,
    clusters: ClusterIndex | None = None,
    cluster_tally: ClusterTally | None = None,
) -> list[list[object]]:
    """``tab.extract()`` with the OI-982 logical-order re-read applied (identity for a table with no
    Arabic-script letter: ``rtl_cells_logical`` is never asked to read a clip then). OI-1037: on a page with
    right-to-left glyph clusters (``clusters`` non-empty) the re-read's lines come with those clusters in the PDF's
    order (``km.ingest.pdf_rtl_clusters.page_line_texts``: the same characters, so OI-982's accept rule reads them
    as before); every other page reads ``page_text_clip_lines`` exactly as it did."""
    rows = [list(r) for r in tab.extract()]
    if not any(isinstance(c, str) and _ARABIC_SCRIPT_LETTER_RE.search(c) for r in rows for c in r):
        return rows
    boxes = [list(r.cells) for r in tab.rows]

    def clip_text(box: tuple[float, float, float, float]) -> str:
        rect = fitz.Rect(*box)
        if clusters:
            return clip_lines_top_down(page_line_texts(page, rect, clusters, cluster_tally))
        return clip_lines_top_down(page_text_clip_lines(page, rect))

    return rtl_cells_logical(rows, boxes, clip_text, tally)


def rows_to_gfm(rows: Sequence[Sequence[object]]) -> str:
    """Rows (first row = header) → GFM pipe table. Cells are flattened to one
    line, pipes escaped, short rows padded to the widest row."""
    if not rows:
        return ""

    def esc(cell: object) -> str:
        s = "" if cell is None else str(cell)
        return " ".join(s.split()).replace("|", "\\|")

    norm = [[esc(c) for c in row] for row in rows]
    width = max(len(r) for r in norm)
    norm = [r + [""] * (width - len(r)) for r in norm]
    lines = [
        "| " + " | ".join(norm[0]) + " |",
        "| " + " | ".join(["---"] * width) + " |",
    ]
    lines += ["| " + " | ".join(r) + " |" for r in norm[1:]]
    return "\n".join(lines)


# Phrasing-content tags whose text belongs to the enclosing block (T7-2).
_HTML_INLINE_TAGS = frozenset(
    "a abbr b bdi bdo br cite code data dfn em i ins kbd mark q s samp small "
    "span strong sub sup time u var wbr".split()
)

#: Longest ``<pre>`` (flattened chars) that ``html_to_markdown`` wraps in a GFM code
#: fence. Above it the block is emitted UNFENCED, exactly as before (OI-84).
#:
#: WHY A BOUND AT ALL: ``km.ingest.mdstruct`` makes a fence ONE block and
#: ``km.ingest.chunk`` makes that block one UNBREAKABLE atom, so an unbounded fence
#: is an unbounded chunk. This corpus holds the exact pathology: rfc793 saved from
#: rfc-editor.org is a single 166,492-char ``<pre>`` = 35,902 BGE-M3 tokens, which
#: fenced would exceed ``chunk.hard_cap_tokens`` (8,000) and quarantine the document
#: doc-scope (CHUNK_TOO_LONG).
#:
#: WHY 6,000: the bound has to be in CHARS (this function has no tokenizer and takes
#: no cfg). Measured over all 98 html/mhtml originals in /srv/km/raw: 85 ``<pre>``
#: blocks in 7 documents, min 1.483 chars per BGE-M3 token, median 1,627 chars, p95
#: 2,564, and exactly ONE block above 3,000 chars — rfc793's. So on the real corpus
#: this bound excludes only the block it exists for.
#:
#: WHAT IT DOES NOT GUARANTEE (fold F1-2 — both claims the first version made are
#: false): it is NOT a cap on chunk SIZE — 6,000 chars at this corpus' minimum
#: 1.483 chars/token is ~4,050 tokens, and the largest fenced atom actually measured
#: (RFC 791, before fold F1-1 unfenced it) was 972 tokens, above
#: `chunk.target_tokens_max` 900. And it is NOT a floor of 1 char/token: measured
#: with the shipped BGE-M3 tokenizer, 6,000 chars of Han = 4,808 tokens and
#: Hangul/Arabic/Devanagari/emoji ≈ 6,006, all under the cap, but an NFKC-EXPANDING
#: compatibility character breaks it outright — 6,000 × U+FDFA = 24,006 tokens. The
#: hard-cap safety therefore does NOT rest on this bound; it rests on
#: ``chunk._fence_atoms``, which line-splits a fence atom over
#: ``chunk.hard_cap_tokens`` instead of raising (the treatment tables already get).
_PRE_FENCE_MAX_CHARS = 6000

#: Fence marker this module emits, and the ONLY one it emits. Deliberately exactly
#: three backticks and never a longer run. HISTORY: before CL-1 (session 126) the
#: labeller closed a fence on ANY line whose stripped form started with ``` while the
#: chunker required a bare closer at least as long as the opener, so a 4-backtick fence
#: was scanned DIFFERENTLY by the two — chunk spans and language labels disagreed. Both
#: now read the ONE grammar ``km.ingest.fences`` (R-122-33), which removes that reason;
#: the marker and ``_pre_carries_fence_marker`` are nonetheless KEPT byte for byte
#: (plan codelabel 3.1 r2 (MINOR-6) decision (i): relaxing them would move html canon,
#: a separate canon-changing change). The cost of the fixed marker is that a ``<pre>``
#: whose own text carries a fence marker line cannot be fenced at all.
_PRE_FENCE = "```"

#: Language hint on a highlighted code block, in the three prefixed spellings that are
#: unambiguous: ``class="language-python"`` (GFM/Prism/highlight.js),
#: ``class="lang-python"``, and Sphinx/Pygments' wrapper ``class="highlight-python3"``.
#: Bare ``highlight`` (Pygments' inner div) carries no hint and must NOT match.
#: OI-630 (session 127) adds MediaWiki SyntaxHighlight's wrapper
#: ``<div class="mw-highlight mw-highlight-lang-c">`` (ru/es Wikibooks, Wikipedia). The
#: character class carries NO hyphen on purpose: no class can then name the
#: ``figure-text`` info string a figure transcription fence carries (``km.ingest.fences``).
_PRE_LANG_CLASS_RE = re.compile(
    r"^(?:language|lang|highlight|mw-highlight-lang)-([A-Za-z0-9_+#.]{1,20})$"
)

#: A class token that MARKS THE BLOCK AS CODE (fold F1-1). Same three families as
#: ``_PRE_LANG_CLASS_RE`` but the bare form counts too: Pygments' inner
#: ``<div class="highlight">`` carries no LANGUAGE, yet it is proof the block was
#: emitted by a syntax highlighter. Used only to decide WHETHER to fence, never to
#: name the language. OI-630: MediaWiki's ``mw-highlight`` / ``mw-highlight-lang-<x>``
#: wrapper is the same proof (its ``<pre>`` has no ``<code>`` child, and the ``mw-``
#: prefix defeated the ``^highlight`` anchor); its modifiers (``mw-highlight-lines``)
#: are not a signal alone, and ``mw-code`` (wikitext source display) is not one at all.
_PRE_CODE_CLASS_RE = re.compile(
    r"^(?:(?:language|lang|highlight)(?:-[A-Za-z0-9_+#.]{1,20})?"
    r"|mw-highlight(?:-lang-[A-Za-z0-9_+#.]{1,20})?)$"
)

#: A lone class on a ``<code>`` child of ``<pre>`` (``<pre><code class="python">``) is
#: taken as the hint. Restricted to the single-class case on purpose: multi-class
#: ``<code>`` markup is framework furniture (Sphinx inline code carries
#: ``xref std std-keyword docutils literal notranslate``) and guessing inside it would
#: fabricate a wrong info string.
_PRE_BARE_LANG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+#.]{0,19}$")


def _pre_info_string(class_tokens: Sequence[str], code_classes: Sequence[str]) -> str:
    """GFM info string (fence language hint) for a ``<pre>``, or ``""`` when unknown.

    ``class_tokens`` are the candidate class tokens in priority order (the ``<pre>``'s
    own, then its ``<code>`` child's, then each ancestor's nearest-first);
    ``code_classes`` are the classes of a ``<code>`` element that is the ``<pre>``'s
    child, used only for the single-class spelling. Pure, so the rule is unit-testable
    without a DOM.
    """
    for token in class_tokens:
        m = _PRE_LANG_CLASS_RE.match(token)
        if m:
            return m.group(1).lower()
    if len(code_classes) == 1 and _PRE_BARE_LANG_RE.match(code_classes[0]):
        hint = code_classes[0].lower()
        if hint not in {"highlight", "code", "pre", "source", "literal", "notranslate"}:
            return hint
    return ""


def _pre_has_code_signal(
    class_tokens: Sequence[str],
    has_code_child: bool,
    *,
    parent_classes: Sequence[str] = (),
    pre_classes: Sequence[str] = (),
) -> bool:
    """This ``<pre>`` is CODE (fence it), rather than preformatted PROSE (leave it).

    Fold F1-1 of the session-66 adversarial review. Fencing every ``<pre>`` is too
    broad: rfc-editor.org saves an RFC as ``<body><pre>…</pre><pre>…</pre>…`` — one
    bare ``<pre>`` per page, 100 % of the document's text — so fencing them made
    EVERY paragraph ``und``+structural, left ``doc_language()`` with zero votes and
    flipped RFC 791 and RFC 768 from ``en`` to ``und`` (32 and 2 chunks advisory
    under OI-42). Abstention is right for code and wrong for preformatted prose, so
    the trigger is markup an author only writes for code:

    * a direct ``<code>`` child (``<pre><code>``, the GFM/CommonMark spelling), or
    * a ``language-*`` / ``lang-*`` / ``highlight*`` class on the ``<pre>``, on that
      ``<code>``, or within the three ancestors the info-string walk already
      inspects (Sphinx/Pygments put both the wrapper ``highlight-python3`` and the
      inner ``highlight`` there).

    Measured on the target page (docs.python.org/es "Clases"): 30/30 ``<pre>`` carry
    a signal. Measured on corpus A: onnxruntime (``highlight``,
    ``language-plaintext``) and the vLLM blog (``<pre><code>``) keep their fences;
    RFC 791/768, the Moment-magnitude and AES wiki dumps are bare ``<pre>`` and fall
    back to the pre-OI-272 bytes. Pure, so the rule is testable without a DOM.

    OI-630 (session 127) adds one more author-written spelling: a ``code`` class on the
    ``<pre>``'s OWN PARENT (``parent_classes``) — go.dev writes ``<div class="code"><pre>``.
    Deliberately the parent only, never the three-ancestor walk: a ``code`` class further
    up is page structure (a docs theme's ``div.code`` column), not a code block.

    W9EA-467 (OI-630 fold r1 NOTE-2): the ``<pre>``'s OWN bare ``code`` class
    (``pre_classes``, ``<pre class="code">``) is the same author-written signal — it was the
    one asymmetry left (``_PRE_CODE_CLASS_RE`` never matches a bare ``code``). Exact token
    only: ``code-example`` is not code.
    """
    if has_code_child:
        return True
    if "code" in parent_classes or "code" in pre_classes:
        return True
    return any(_PRE_CODE_CLASS_RE.match(token) for token in class_tokens)


def _pre_carries_fence_marker(text: str) -> bool:
    """``text`` holds a fence-delimiter-SHAPED line (``km.ingest.fences.is_fence_marker_line``).

    Such a ``<pre>`` cannot be fenced with the fixed 3-backtick marker without the
    fence closing early (mangling every chunk span after it), so it stays unfenced.

    Splits with ``str.splitlines()`` and NOT ``split("\\n")`` (fold F1-3): both
    scanners this guard exists to protect — ``mdstruct.scan_markdown`` and
    ``langdetect.split_paragraphs``, both through ``km.ingest.fences.split_lines`` — use
    ``splitlines()``, which also breaks on
    ``\\x0c`` (form feed: RFC page breaks), ``\\x1c``-``\\x1e``, ``\\x85`` and
    U+2028/2029, none of which normalization removes. A marker sitting after one of
    those was invisible to the old split, so the guard passed and the emitted fence
    closed early.
    """
    return any(is_fence_marker_line(line) for line in text.splitlines())


def _fence_pre_block(text: str, info: str, *, code_signal: bool = True) -> str:
    """``text`` wrapped in a GFM code fence, or ``text`` unchanged when it must not be.

    OI-272 / session-66 F1. Sphinx code blocks (docs.python.org) reach canonical text
    as bare lines, so ``km.ingest.langdetect`` labels each doctest line as PROSE —
    ``>>> d = Dog('Fido')`` scores ``en`` @ 0.75 — and on a Spanish page those votes
    outvote the Spanish paragraphs in the chunk (measured: es.html 7/26 = 0.27 ``en``
    chunks). A fence is exactly the signal the pipeline already honours end to end:
    ``langdetect.split_paragraphs`` returns the block as ONE fenced paragraph,
    ``detect_paragraphs_full`` labels it ``und`` + ``structural`` with NO model call,
    ``smooth_paragraph_labels`` never lets it inherit, and ``chunk._span_language``
    treats ``und`` as an abstention. So the code stops voting while STAYING in the
    chunk (no content is dropped, provenance offsets are unaffected).

    Three guards, each returning the block unfenced — the pre-OI-272 behaviour:
    * no code signal (``code_signal=False``; fold F1-1 — preformatted PROSE keeps
      voting, see ``_pre_has_code_signal``),
    * over ``_PRE_FENCE_MAX_CHARS`` AND not splittable at a line boundary into pieces
      under it (a single line over the bound — an unbreakable atom must stay chunkable),
    * already carrying a fence-delimiter line (``_pre_carries_fence_marker``).

    OI-630 (session 127): a code-signalled block OVER the bound is no longer left whole
    and unfenced — learnxinyminutes ships each tutorial as ONE highlighted ``<pre>`` of
    16k-34k chars, so its code voted as prose. It is cut at line boundaries
    (:func:`_split_code_block`) into consecutive fences, each under the bound, with the
    same info string; a bare (signal-less) ``<pre>`` such as rfc793 is never fenced at
    any size. Only whitespace-only lines at a cut are dropped.
    """
    if not code_signal or _pre_carries_fence_marker(text):
        return text
    if len(text) <= _PRE_FENCE_MAX_CHARS:
        return f"{_PRE_FENCE}{info}\n{text}\n{_PRE_FENCE}"
    pieces = _split_code_block(text, _PRE_FENCE_MAX_CHARS)
    if pieces is None:
        return text
    return "\n\n".join(f"{_PRE_FENCE}{info}\n{piece}\n{_PRE_FENCE}" for piece in pieces)


def _split_code_block(text: str, cap: int) -> list[str] | None:
    """``text`` cut at line boundaries into pieces of at most ``cap`` chars, or None.

    OI-630. Greedy over ``\\n``-separated lines (``pre_text_with_images`` has already
    normalised CR/CRLF and rstripped every line): when the next line would push the
    current piece over ``cap``, the piece is cut at its LAST blank line if it has one
    (keeping a function or paragraph of code together), else just before the new line.
    Blank lines at a cut and at a piece's ends are dropped — whitespace between two
    fences, never content. Returns None when one line alone is over ``cap``: no line cut
    can then bound the pieces, and the caller keeps the pre-OI-630 unfenced text.
    Pure; no DOM.
    """
    lines = text.split("\n")
    if any(len(line) > cap for line in lines):
        return None
    pieces: list[list[str]] = []
    cur: list[str] = []
    for line in lines:
        if cur and len("\n".join(cur)) + 1 + len(line) > cap:
            blank = [i for i, row in enumerate(cur) if i > 0 and not row.strip()]
            if blank:
                k = blank[-1]
                pieces.append(cur[:k])
                cur = cur[k + 1 :]
            else:
                pieces.append(cur)
                cur = []
            if cur and len("\n".join(cur)) + 1 + len(line) > cap:
                pieces.append(cur)
                cur = []
        cur.append(line)
    pieces.append(cur)
    out: list[str] = []
    for piece in pieces:
        while piece and not piece[0].strip():
            piece = piece[1:]
        while piece and not piece[-1].strip():
            piece = piece[:-1]
        if piece:
            out.append("\n".join(piece))
    return out


def _attr(tag: Tag, name: str) -> str | None:
    """One HTML attribute as text, or None when the tag does not carry it.

    bs4 types ``Tag.get`` as ``str | AttributeValueList | None``: a handful of
    attributes (``class``, ``rel``, ``rev`` …) are space-split into a list by the
    parser. None of the ones read here is on that list, but the list case is
    joined rather than ``str()``-ed so a future parser change can never leak a
    repr like ``"['a', 'b']"`` into canonical text.
    """
    value = tag.get(name)
    if value is None or isinstance(value, str):
        return value
    return " ".join(value)


def html_to_markdown(html: str | bytes) -> str:
    """Markdown half of :func:`html_to_markdown_encoded` (unchanged signature — the eml
    body path and the tests call this name)."""
    return html_to_markdown_encoded(html)[0]


#: Encoding names are recorded in ``documents.meta.encoding`` and read by the corpus census, so
#: ONE spelling per encoding (OI-281's minor half). Python's codec aliases are the input; the IANA
#: name is what is stored. Only names this module can actually emit are listed — a map that
#: pretends to cover every codec would be a lie a reader could rely on.
_ENCODING_CANONICAL: dict[str, str] = {
    "cp1251": "windows-1251",
    "cp1252": "windows-1252",
    "cp1250": "windows-1250",
    "cp1253": "windows-1253",
    "cp1254": "windows-1254",
    "cp1255": "windows-1255",
    "cp1256": "windows-1256",
    "cp1257": "windows-1257",
    "cp1258": "windows-1258",
    "cp866": "ibm866",
    "latin_1": "iso-8859-1",
    "latin-1": "iso-8859-1",
    "iso8859-1": "iso-8859-1",
    "iso8859-5": "iso-8859-5",
    "iso8859-7": "iso-8859-7",
    "utf_8": "utf-8",
    "utf8": "utf-8",
    "utf_8_sig": "utf-8-sig",
    "koi8_r": "koi8-r",
    "koi8_u": "koi8-u",
}


def canonical_encoding_name(name: str | None) -> str | None:
    """One spelling per encoding for ``documents.meta.encoding`` (OI-281).

    ``cp1251`` and ``windows-1251`` are the same codec and were recorded both ways depending on
    which path decoded the bytes; a census keyed on the string then split one encoding into two.
    Unknown names pass through lowercased — this canonicalises, it never guesses.
    """
    if not name:
        return name
    key = name.strip().lower()
    return _ENCODING_CANONICAL.get(key, key)


def _declares_charset(data: bytes) -> bool:
    """Does the document itself name a charset in its first 4 KiB?

    The window matches what a sniffer reads: HTML requires the declaration inside the first 1024
    bytes, and 4 KiB is slack for a long comment or doctype ahead of it. THREE spellings count —
    ``<meta charset>``, the legacy ``<meta http-equiv="Content-Type">``, and the XML declaration
    ``<?xml … encoding="…"?>``.

    ⚠ The XML form is not decoration. ``bs4.EncodingDetector`` reads it FIRST, so an XHTML page that
    declares its charset there decodes correctly today — and without this arm it would have entered
    the pre-flight, which then overrides the declaration from the bytes. That is a contract breach
    even when the override happens to be right: "a declared charset is authoritative" is what the
    byte-identity half of the D-IMPL-191 demonstration rests on. Found by a reviewer driving an
    XML-declared page, not by reading the regex.
    """
    return bool(_META_CHARSET_RE.search(data[:4096]))


_META_CHARSET_RE = re.compile(
    rb"<meta[^>]+charset\s*=|<meta[^>]+http-equiv\s*=\s*[\"']?content-type"
    rb"|<\?xml[^>]+encoding\s*=",
    re.I,
)


_TAG_RE = re.compile(rb"<[^>]*>")
#: The html pre-flight's own selection rule, stricter than `_confirmed_candidates`' own floor
#: (which only asks that SOME candidate clear the script share and a 0.5 language confidence).
#: Pre-registered before any corpus reading; see `legacy_html_preflight`.
_HTML_PREFLIGHT_MIN_CONFIDENCE = 0.80
_HTML_PREFLIGHT_MIN_MARGIN = 0.15


def legacy_html_preflight(data: bytes) -> tuple[str, str] | None:
    """OI-281 — recover an UNDECLARED legacy-encoded html/mhtml body before BeautifulSoup sees it.

    THE HAZARD (D-IMPL-239). BeautifulSoup's sniff order with no chardet installed is
    declared/BOM -> utf-8 -> windows-1252, so an undeclared Cyrillic page in koi8-r or cp1251
    decodes to Latin-1 mojibake and reaches canon silently: Gate A's ``ENCODING`` rule counts only
    U+FFFD and ``GARBLED`` passes the ``À-ÿ`` range. ``detect_text_encoding`` (with its registry
    legacy candidates) runs only on the text and code paths, never on html.

    THE NARROWING, and why it is byte-identity-preserving BY CONSTRUCTION. All of:

    1. no BOM — a BOM is authoritative and is bs4's first test;
    2. the document declares NO charset — a declared charset is authoritative and is honoured;
    3. the bytes are NOT valid UTF-8 — every valid-UTF-8 page decodes as UTF-8 either way.

    Together those three are exactly the state in which bs4 falls through to its last-resort
    single-byte guess, so nothing that decodes correctly today can enter this path. Only then is
    :func:`_confirmed_candidates` asked, and it re-decodes ONLY on a candidate confirmed by script
    share AND by the local language identifier — the same machinery §A4 already trusts on the text
    path, not a new heuristic.

    MEASURED EXPOSURE (the row's "pick by measurement on the corpus"): on the 262 html/mhtml
    originals in the store and the 47 html files in lane C's acquisition set the narrowing fires on
    ZERO documents — every one of them is valid UTF-8. So this is PREVENTION for future inbound
    content and its firing rate is REPORT-ONLY; it is deliberately not proposed as a Gate A bar.
    Census: ``scripts/w8-3-laneH/charset_preflight_census.py``.

    WHAT IT CAN RECOVER. ⚠ Not a SHORT page: the confirmation needs a dominant script share, a
    minimum count of dominant-script letters and a language-identifier confidence, so a one-sentence
    undeclared cp1251 page is left alone and still reaches canon as windows-1252 mojibake. That is
    the confirmation floor working as designed — a short page carries too little evidence to re-decode
    on — and it is recorded here so the next reader does not file it as a bug. The firing rate is
    report-only in any case (see MEASURED EXPOSURE below).

    Only encodings the language registry lists as legacy candidates —
    ``km.common.lang.legacy_encoding_candidates``, today ``cp1251``, ``koi8-r`` and the ``cp1252``
    Western fallback. An undeclared ``iso-8859-5`` page is NOT in that set and is therefore NOT
    recovered; widening the registry is a language-plane act, not this row's.

    Returns ``(decoded text, canonical encoding name)`` or ``None`` to leave the bytes alone.
    """
    if (
        not data
        or data[:4] in (b"\xff\xfe\x00\x00",)
        or data.startswith(
            (
                codecs.BOM_UTF8,
                codecs.BOM_UTF16_LE,
                codecs.BOM_UTF16_BE,
                codecs.BOM_UTF32_LE,
                codecs.BOM_UTF32_BE,
            )
        )
    ):
        return None
    if _declares_charset(data):
        return None
    try:
        data.decode("utf-8")
        return None
    except UnicodeDecodeError:
        pass
    # ⚠ CONFIRM on the page's TEXT, not on its markup. `_confirmed_candidates` gates on the
    # dominant script's share of the whole decoded string (>= 0.8) and on the language
    # identifier's confidence; on an html page the tags are ASCII, so a page whose PROSE is
    # entirely Cyrillic can sit below that share purely because it is tag-heavy — measured: a
    # short repeated Russian sentence wrapped in html confirms nothing, the same prose at a
    # realistic text-to-markup ratio confirms `cp1251`. Stripping tags for the CONFIRMATION only
    # measures the property the criterion is about. The DECODE is always of the original bytes,
    # so not one byte of markup is reinterpreted.
    stripped = _TAG_RE.sub(b" ", data)
    confirmed = _confirmed_candidates(stripped)
    if not confirmed:
        return None
    # ⚠ NEVER take `confirmed[0]` — that is registry ORDER, not fit. Measured on the committed
    # fixture: koi8-r bytes confirm BOTH `cp1251` (0.531, and its text is mojibake:
    # "сДЕТОБС ЬОЕТЗЕФЙЛБ") and `koi8-r` (0.996, correct). Taking the first would have recorded a
    # confidently WRONG encoding — worse than today's windows-1252, which is at least a known
    # failure the recorded encoding makes inspectable. So: rank by confidence, and REFUSE when the
    # winner is not clear (below _HTML_PREFLIGHT_MIN_CONFIDENCE, or within
    # _HTML_PREFLIGHT_MIN_MARGIN of the runner-up). Both numbers are pre-registered HERE, before
    # any corpus reading, and the census reports how often each arm fires.
    ranked = sorted(confirmed, key=lambda c: -c[2])
    if ranked[0][2] < _HTML_PREFLIGHT_MIN_CONFIDENCE:
        return None
    if len(ranked) > 1 and ranked[0][2] - ranked[1][2] < _HTML_PREFLIGHT_MIN_MARGIN:
        return None
    enc = ranked[0][0]
    try:
        decoded = data.decode(enc)
    except (LookupError, UnicodeDecodeError):
        return None
    name = canonical_encoding_name(enc)
    assert name is not None
    return decoded, name


#: OI-76 / OI-325 (W8-3 lane H) — AUTHOR-DECLARED page landmarks. These are the page saying "this
#: is furniture, not content": the HTML sectioning elements and the ARIA landmark roles. The rule is
#: deliberately STRUCTURAL, never a text-marker allowlist ("Skip to main content", "Help improve
#: MDN"): a per-site phrase list generalises to nothing and fails OI-76's governing rule that recall
#: loss is worse than claim inflation. `<nav>` is absent because the converter already STRIPS it.
_LANDMARK_TAGS = frozenset({"header", "footer", "aside"})
_LANDMARK_ROLES = frozenset({"banner", "contentinfo", "navigation", "complementary", "search"})


def _is_landmark(tag: object) -> bool:
    """Is this element an author-declared page landmark (OI-76 html rule)?

    The same argument `figures._img_is_decorative` rests on: the AUTHOR is telling us this is not
    the content. `<main>`/`role=main` is deliberately NOT treated as a landmark — it is the opposite
    signal — and a role is read case-insensitively because the attribute is not case-sensitive in
    practice.
    """
    name = getattr(tag, "name", None)
    if not name:
        return False
    if name in _LANDMARK_TAGS:
        return True
    attrs = getattr(tag, "attrs", None) or {}
    role = attrs.get("role")
    if isinstance(role, list):
        role = " ".join(role)
    return str(role or "").strip().lower() in _LANDMARK_ROLES


def html_to_markdown_encoded(
    html: str | bytes,
    exporter: FigureExporter | None = None,
    resolve_local: Callable[[str], bytes | None] | None = None,
    landmark_spans: list[tuple[int, int]] | None = None,
) -> tuple[str, str | None]:
    """(markdown, source charset) — strip script/style/nav/noscript; headings → #,
    tables → GFM, block text kept.

    The second element is ``soup.original_encoding``: the charset BeautifulSoup
    ACTUALLY decoded these bytes with (declared ``<meta charset>``/BOM first, then its
    own sniff), i.e. exactly the charset that produced the markdown returned here — it
    is not a second, independent detection pass over the same bytes (§A4; no
    double-decoding). ``None`` when ``html`` came in as ``str``: the charset decision was
    then made by the caller, not here (the eml body path — identify records the MIME
    part's charset instead).

    Text held directly in container tags (<div>, <td>-less wrappers, bare in
    <body>) and in inline tags (<span>, <b>, …) is accumulated per block and
    flushed at block boundaries — div-based layout must not lose content
    (reconciliation T7-2).

    ``html`` may be raw bytes: BeautifulSoup then honours the declared charset
    (<meta charset>/BOM) instead of assuming UTF-8 — a cp1251 page must not
    become U+FFFD soup.

    ``exporter`` (A8 / OI-47a) turns LOCALLY-CARRIED ``<img>`` bytes into figures:
    ``data:`` URIs, and whatever ``resolve_local`` resolves (mhtml parts by
    ``Content-Location``/``Content-ID``; a file-relative path inside the intake tree).
    ``http(s)`` is NEVER fetched — NFR-1 and OI-47's own rule — so a remote image is
    permanently a drop marker. The tokens are appended as their own trailing blocks,
    NOT interleaved: the ``[[IMAGE: alt (src)]]`` text marker already sits at the exact
    position and carries the human-readable legend, while a figure/drop token must be a
    line of exactly itself (the pinned grammar `mdstruct` matches) — and html has no page
    geometry to interleave against anyway. Declared deviation, lane report.

    ``landmark_spans`` (OI-76 / OI-325, W8-3 lane H) is an OPTIONAL accumulator: pass a list and the
    converter appends ``(start, end)`` offsets into the RETURNED markdown for every block emitted
    from inside an author-declared page landmark (:func:`_is_landmark`). Pass nothing — as every
    pre-existing caller does — and not one byte of behaviour changes. The spans are carried on
    ``PageText.landmark_spans`` and mapped to canonical offsets by ``km.ingest.frontmatter``, so the
    chrome becomes EXTRACT-INELIGIBLE front matter; canon itself is untouched.

    ``html`` given as BYTES first goes through :func:`legacy_html_preflight` (OI-281): an
    UNDECLARED legacy-encoded body is decoded with a script- and language-CONFIRMED candidate
    instead of being left to BeautifulSoup's windows-1252 last resort. A page that declares its
    charset, carries a BOM or is valid UTF-8 never enters that path, so its bytes are untouched.

    Local helper by design — do NOT import from km.evalx (pinned in Task 7)."""
    from bs4 import BeautifulSoup, Tag
    from bs4.element import NavigableString, PreformattedString

    recovered_encoding: str | None = None
    if isinstance(html, bytes | bytearray):
        preflight = legacy_html_preflight(bytes(html))
        if preflight is not None:
            html, recovered_encoding = preflight

    soup = BeautifulSoup(html, "html.parser")
    # noscript: a <noscript> block is BY DEFINITION a fallback duplicate of the
    # scripted content next to it (measured on the crawl corpus: lazy-load
    # <img data-src> + <noscript><img src></noscript> pairs with identical alt,
    # plus "requires JavaScript" junk; RFE/RL galleries emitted every caption
    # twice through this). Duplicated text is not neutral here — extraction
    # grounding drops any claim whose quote occurs more than once in its chunk
    # (extract.py: "never guess among ambiguous matches"), so fallback copies
    # silently destroy provenance. Wave 6b Phase 2 defect D2.
    for tag in soup(["script", "style", "nav", "noscript"]):
        tag.decompose()

    # Defect D3 (same measurement): an <img> alt that the enclosing <figure>'s
    # <figcaption> already carries is the author captioning the same image
    # twice (gallery templates set alt == visible caption). Keep the visible
    # caption — the one a reader would cite — and blank the alt, which routes
    # the img through image_token's existing alt="" decorative-drop path.
    # Containment (not equality) because figcaptions add furniture around the
    # caption ("4/12 <caption>"). The img's remote URL is lost with the token;
    # accepted: the raw file still holds it, and a fabricated token text just
    # to carry a URL would be worse (OI-47 family).
    for figure in soup("figure"):
        figcaption = figure.find("figcaption")
        if figcaption is None:
            continue
        captext = " ".join(figcaption.get_text(" ", strip=True).split())
        if not captext:
            continue
        for img in figure("img"):
            alt = " ".join((_attr(img, "alt") or "").split())
            if alt and alt in captext:
                img["alt"] = ""

    parts: list[str] = []

    def image_token(img: Tag) -> str | None:
        """``<img>``'s alt/title as a text token, or None to drop it silently.

        OI-47 (text half): ``alt``/``title`` are free, source-language,
        human-authored prose describing the image — dropping them loses real
        content from canonical text/chunks/claims/retrieval alike (invariant
        1 does not distinguish "prose" from "alt text": both are provenance-
        bearing spans once emitted). Decorative images must still disappear,
        per the HTML spec: ``alt=""`` (present-but-empty) or
        ``role="presentation"/"none"`` is the AUTHOR asserting the image
        carries no content (this is how e.g. CDC's chrome logos/USWDS icons
        are marked) — that is different from a MISSING alt, which means "no
        legend supplied", not "decorative", so a missing alt falls back to
        ``title`` rather than being dropped outright. ``aria-hidden="true"``
        is treated the same way: verified live on Wikipedia's math markup,
        where every rendered-formula ``<img>`` carries both an
        ``aria-hidden="true"`` fallback image AND a sibling
        ``display:none`` MathML span holding the identical text — the ARIA
        attribute is the author saying assistive tech (and so, here, this
        text-extraction pass) should read the sibling instead, so honouring
        it avoids emitting the same formula twice into canonical text.

        Wrapped in a ``[[IMAGE: …]]`` marker so the text is visually
        distinguishable from body prose in canonical text (a different kind
        of assertion — "this describes an image" vs. "this IS the prose") —
        deliberately NOT the pinned ``[[FIGURE …]]`` grammar (parse.py's
        ``_figure_token`` / normalize.py's ``_FIGURE_TOKEN_RE`` / mdstruct's
        ``_FIGURE_RE``), which points at an actual rasterized file on disk;
        this token has no file (the visual/figure half is OUT of scope here
        — OI-45/OI-47's image half) and must never be mistaken for one by
        those scanners. A remote (``http(s)://``) ``src`` is appended as
        provenance text — OI-47 forbids FETCHING it (Locality/NFR-1, link
        rot, non-reproducible provenance), but recording the URL costs
        nothing and keeps the source recoverable later; this is exactly the
        "cannot be fetched → record URL + alt instead of pretending" case OI-47
        calls out. Anything else in ``src`` (a relative path, a ``cid:``
        reference into an mhtml archive, a ``data:`` URI) is omitted: it is
        either meaningless without the archive's own resolution (relative/
        cid:) or can be megabytes of base64 (data:) — neither is useful text
        and both would bloat canonical text / span offsets for no reader
        value.
        """
        role = (_attr(img, "role") or "").strip().lower()
        if role in ("presentation", "none"):
            return None
        if (_attr(img, "aria-hidden") or "").strip().lower() == "true":
            return None
        alt = _attr(img, "alt")
        if alt is not None:
            alt = " ".join(alt.split())
            if not alt:
                return None  # alt="" — the spec's own decorative marker
        title = " ".join((_attr(img, "title") or "").split())
        text = alt or title
        if not text:
            return None
        src = (_attr(img, "src") or "").strip()
        if not src.lower().startswith(("http://", "https://")):
            # Lazy-loading templates put the real URL in data-src and no (or a
            # placeholder) src; with <noscript> fallbacks now stripped (D2) this
            # is the only place the remote URL survives. Same http(s)-only rule.
            src = (_attr(img, "data-src") or "").strip()
        if not src.lower().startswith(("http://", "https://")):
            src = ""
        return f"[[IMAGE: {text} ({src})]]" if src else f"[[IMAGE: {text}]]"

    def text_with_images(tag: Tag) -> str:
        """``tag.get_text(" ", strip=True)``, but ``<img>`` alt/title survives.

        bs4's ``get_text`` only ever yields ``NavigableString`` descendants —
        void elements like ``<img>`` contribute nothing, no matter how deep
        they are nested (e.g. inside ``<p>``/``<li>``/``<td>``, which this
        module reads via a single ``get_text()`` call rather than recursing
        through ``walk`` — most real ``<img>``s are nested exactly like this,
        not bare children of a block, so fixing only the bare-child case in
        ``walk`` would leave the common case still dropping alt text).
        ``tag.descendants`` walks the same tree in the same document order but
        yields the Tags too, so images can be substituted in place.
        """
        return " ".join(raw_text_with_images(tag).split())

    def raw_text_with_images(tag: Tag) -> str:
        """`text_with_images` without the final whitespace collapse.

        Text nodes are concatenated with NO separator, because HTML inline elements do
        not imply whitespace — a browser renders `<b>foo</b><i>bar</i>` as `foobar`, and
        all real spacing already lives in the document's own text nodes. Joining node
        boundaries with " " fabricates spaces the source never had: on the crawl corpus
        it turned Wikipedia's `Foliant.[6][17]` into `Foliant . [ 6 ] [ 17 ]` (171
        space-padded citation markers in one document, 0 tight). That mangled text is
        what reaches canonical text, chunks, embeddings and FTS.

        Callers that build an inline run must concatenate these raw strings and collapse
        ONCE at the end, so boundary whitespace is neither lost nor invented.

        NON-inline descendants (and <br>) get a one-space separator on each side:
        a block boundary IS rendered whitespace in every browser — the exact
        complement of the inline-tight-join rule above. Without it, flattening a
        nested table/div into a cell fused words across the boundary: production
        canon held "BlackDisqualified", "AChETooltip", "vteCars" — garbage tokens
        no FTS query or embedding can match (Wave 6b Phase 2 defect D4). The
        classification mirrors walk()'s own: anything not in _HTML_INLINE_TAGS
        ends an inline run there, so it separates here. Runs of whitespace
        collapse to one space at flush, so over-padding is harmless.
        """
        chunks: list[str] = []

        def emit(t: Tag) -> None:
            for node in t.children:
                if isinstance(node, NavigableString):
                    if not isinstance(node, PreformattedString):
                        chunks.append(str(node))
                    continue
                if not isinstance(node, Tag):
                    continue
                if node.name == "img":
                    tkn = image_token(node)
                    if tkn:
                        # Synthetic insertion, not source text: pad so it cannot fuse
                        # onto neighbouring words now that real nodes join tightly
                        # (OI-47).
                        chunks.append(" " + tkn + " ")
                    continue
                sep = node.name == "br" or node.name not in _HTML_INLINE_TAGS
                if sep:
                    chunks.append(" ")
                emit(node)
                if sep:
                    chunks.append(" ")

        emit(tag)
        return "".join(chunks)

    def _classes(tag: Tag) -> list[str]:
        value = tag.get("class")
        if value is None:
            return []
        return [value] if isinstance(value, str) else [str(v) for v in value]

    def pre_fence_params(tag: Tag) -> tuple[str, bool]:
        """``(info string, code signal)`` for this ``<pre>`` (OI-272 + fold F1-1).

        Collects candidate class tokens ONCE, in priority order — the ``<pre>``'s own,
        its ``<code>`` child's, then each ancestor's nearest-first — and hands them to
        the two pure rules. The ancestor walk is what reads Sphinx: on docs.python.org
        the ``<pre>`` and the inner ``<div class="highlight">`` carry no hint, and the
        language lives two levels up in
        ``<div class="untranslated highlight-python3 notranslate">``. Bounded at three
        ancestors so an unrelated page-level ``highlight-…`` class cannot leak in —
        and, since F1-1, so that a page-level highlighter class cannot make an
        unrelated prose ``<pre>`` abstain either.
        """
        code_child = tag.find("code", recursive=False)
        code_classes = _classes(code_child) if isinstance(code_child, Tag) else []
        own_classes = _classes(tag)
        tokens = list(own_classes) + list(code_classes)
        parent_classes = _classes(tag.parent) if isinstance(tag.parent, Tag) else []
        parent = tag.parent
        for _ in range(3):
            if not isinstance(parent, Tag):
                break
            tokens += _classes(parent)
            parent = parent.parent
        return (
            _pre_info_string(tokens, code_classes),
            _pre_has_code_signal(
                tokens,
                isinstance(code_child, Tag),
                parent_classes=parent_classes,
                pre_classes=own_classes,
            ),
        )

    def highlighttable_code_pres(table: Tag) -> list[Tag] | None:
        """The ``<pre>`` blocks of a Pygments line-number table, or None (OI-630).

        Pygments' ``linenos="table"`` (OI-wiki / mkdocs-material, Sphinx ``linenos``)
        writes ``<table class="highlighttable"><tr><td class="linenos">…<pre>1 2 3</pre>
        <td class="code"><div><pre><code>…``: the generic table branch flattened the code
        into ONE GFM cell line, so the code voted as prose. Special-cased ONLY when every
        own cell is a ``linenos`` or a ``code`` cell, every ``code`` cell holds a
        ``<pre>``, and NO cell carries text or an ``<img>`` outside its ``<pre>`` blocks
        (fold r1 MINOR-2: a person's note in a highlighter cell must not be dropped);
        anything else falls back to the table path. The ``linenos`` ``<pre>`` is DROPPED:
        it is the highlighter's generated numbering, not the source (the same reason
        ``<nav>`` is stripped). Only OUTERMOST ``<pre>`` blocks are returned (fold r1
        MINOR-1): ``pre_text_with_images`` already renders a nested one, so returning it
        too would emit its text twice.
        """
        if "highlighttable" not in _classes(table):
            return None
        pres: list[Tag] = []
        for tr in table.find_all("tr"):
            if tr.find_parent("table") is not table:
                continue
            for cell in tr.find_all(["th", "td"]):
                if cell.find_parent("tr") is not tr:
                    continue
                cls = _classes(cell)
                if "linenos" not in cls and "code" not in cls:
                    return None
                outside = "".join(
                    s
                    for s in cell.find_all(string=True)
                    if not isinstance(s, PreformattedString) and s.find_parent("pre") is None
                )
                if outside.strip() or any(
                    img.find_parent("pre") is None for img in cell.find_all("img")
                ):
                    return None
                if "linenos" in cls:
                    continue
                found = [
                    p
                    for p in cell.find_all("pre")
                    if isinstance(p, Tag) and p.find_parent("pre") is None
                ]
                if not found:
                    return None
                pres.extend(found)
        return pres or None

    def pre_text_with_images(tag: Tag) -> str:
        """``<pre>`` flattened to text with source line breaks + indentation kept.

        WHY this exists (OI-84): browsers render ``<pre>`` whitespace verbatim —
        every newline and every column of leading indentation is meaningful. An
        RFC saved from rfc-editor.org is one giant ``<pre>`` (rfc793 = a single
        166 KB ``<pre>`` holding 4,864 newlines), so routing it through
        ``text_with_images``' ``" ".join(...split())`` collapse flattened the
        WHOLE document to one line and destroyed every ASCII protocol diagram,
        bit-field layout and paragraph boundary. This helper preserves them.

        It emits the block's TEXT only; the caller decides whether to wrap it in a
        code fence (``_fence_pre_block``, OI-272) — and only a ``<pre>`` that carries
        a CODE SIGNAL is fenced at all (``_pre_has_code_signal``, fold F1-1); a bare
        prose ``<pre>`` such as an RFC page keeps voting on the chunk's language.
        Fencing is not unconditional for a second reason too: this
        helper's original docstring recorded that ``_chunk_markdown`` treats a fence
        as one UNBREAKABLE atom, so rfc793's 166 KB ``<pre>`` fenced would become a
        single 35,902-token atom and trip ``ChunkTooLong`` (hard cap 8,000) →
        doc-scope quarantine. That hazard is unchanged and is exactly what
        ``_PRE_FENCE_MAX_CHARS`` bounds; every ``<pre>`` under the bound IS fenced,
        because an unfenced code block votes on the chunk's language.

        Structure mirrors ``raw_text_with_images`` (NavigableString verbatim,
        ``<img>`` → padded ``image_token``, non-inline descendants recursed
        exactly once), with two deltas: ``<br>`` emits ``"\n"`` (a hard line
        break inside ``<pre>``), and a non-inline descendant is bracketed by
        ``"\n"`` (not ``" "``) — rfc-editor errata widgets nest ``<div>``/``<pre>``
        inside the outer ``<pre>``, and a newline keeps them on their own line.
        Because it does not recurse through ``walk``, that nested content is
        emitted exactly once. Output is then CR/CRLF-normalized, each line is
        rstripped (trailing whitespace is not information and would pollute
        spans), runs of >=3 newlines collapse to a single blank line, and
        leading/trailing newlines are stripped.
        """
        chunks: list[str] = []

        def emit(t: Tag) -> None:
            for node in t.children:
                if isinstance(node, NavigableString):
                    if not isinstance(node, PreformattedString):
                        chunks.append(str(node))
                    continue
                if not isinstance(node, Tag):
                    continue
                if node.name == "img":
                    tkn = image_token(node)
                    if tkn:
                        # Synthetic insertion (see raw_text_with_images): pad so it
                        # cannot fuse onto neighbouring source text.
                        chunks.append(" " + tkn + " ")
                    continue
                if node.name == "br":
                    chunks.append("\n")
                    continue
                block = node.name not in _HTML_INLINE_TAGS
                if block:
                    chunks.append("\n")
                emit(node)
                if block:
                    chunks.append("\n")

        emit(tag)
        s = "".join(chunks).replace("\r\n", "\n").replace("\r", "\n")
        s = "\n".join(line.rstrip() for line in s.split("\n"))
        s = re.sub(r"\n{3,}", "\n\n", s)
        return s.strip("\n")

    # OI-76 html rule: which emitted blocks came from inside a landmark. One flag per `parts`
    # entry, appended by `add`, so the mapping cannot drift from the block list.
    part_in_landmark: list[bool] = []
    landmark_depth = [0]

    def add(part: str) -> None:
        parts.append(part)
        part_in_landmark.append(landmark_depth[0] > 0)

    def emit_pre(pre: Tag) -> None:
        """One ``<pre>`` block: its text, fenced when markup says it is code."""
        t = pre_text_with_images(pre)
        if t:
            info, code_signal = pre_fence_params(pre)
            add(_fence_pre_block(t, info, code_signal=code_signal))

    def walk(el: Tag) -> None:
        inline: list[str] = []

        def flush() -> None:
            # "" join: `inline` holds RAW source strings (see raw_text_with_images), so
            # the document's own whitespace is already in them. Collapse once, here.
            t = " ".join("".join(inline).split())
            inline.clear()
            if t:
                add(t)

        for child in el.children:
            if isinstance(child, NavigableString):
                # PreformattedString covers Comment/CData/Doctype/etc. — never content.
                if not isinstance(child, PreformattedString):
                    inline.append(str(child))
                continue
            if not isinstance(child, Tag):
                continue
            name = child.name or ""
            if name == "img":  # bare <img> child — same token, no get_text() involved
                t = image_token(child)
                if t:
                    inline.append(" " + t + " ")  # synthetic: pad (see raw_text_with_images)
                continue
            if name in _HTML_INLINE_TAGS:
                # RAW, not collapsed: flush() collapses the whole run once, so a tag's
                # boundary whitespace is preserved rather than stripped-then-reinvented.
                inline.append(raw_text_with_images(child))
                continue
            flush()  # a block element ends any accumulated inline run
            if name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                t = text_with_images(child)
                if t:
                    add("#" * int(name[1]) + " " + t)
            elif name == "table" and (code_pres := highlighttable_code_pres(child)) is not None:
                # OI-630: a Pygments line-number table is a code block, not data.
                for pre in code_pres:
                    emit_pre(pre)
            elif name == "table":
                # Only THIS table's own rows/cells: recursive find_all also
                # returned every NESTED table's tr/td (Wikipedia navboxes,
                # infoboxes, legend tables), so nested content was emitted up
                # to 3x per nesting level — flattened into the outer cell,
                # appended as extra cells of the outer row, AND re-emitted as
                # separate rows (measured: 871K duplicated table chars across
                # the crawl corpus; "Mario Almondo" raw DOM 1x -> canon 3x).
                # Nested content still survives exactly once, flattened into
                # its outer cell by text_with_images. Wave 6b Phase 2 defect D1.
                rows = []
                for tr in child.find_all("tr"):
                    if tr.find_parent("table") is not child:
                        continue
                    rows.append(
                        [
                            text_with_images(cell)
                            for cell in tr.find_all(["th", "td"])
                            if cell.find_parent("tr") is tr
                        ]
                    )
                rows = [r for r in rows if r]
                if rows:
                    add(rows_to_gfm(rows))
            elif name == "li":
                t = text_with_images(child)
                if t:
                    add("- " + t)
            elif name == "pre":
                # <pre> keeps source line breaks + indentation (OI-84): unlike
                # every other block, its whitespace is meaningful (RFC protocol
                # diagrams, bit-field layouts). A <pre> nested inside <td>/<li>
                # is still COLLAPSED by text_with_images by design — a GFM cell
                # cannot hold a newline, and _PIPE_ROW_RE would break, so a
                # fence must never reach one either.
                emit_pre(child)
            elif name == "p" and child.find("pre") is not None:
                # OI-630: html.parser does not apply HTML5's implied </p> before <pre>
                # (go.dev writes <p>…<div class="code"><pre>), so the paragraph branch
                # below flattened the pre — and any fence — into one prose line. A
                # browser renders the text before, the pre, and the text after as
                # separate blocks; walking the <p> does exactly that.
                walk(child)
            elif name in {"p", "blockquote"}:
                t = text_with_images(child)
                if t:
                    add(t)
            else:
                entered = _is_landmark(child)
                if entered:
                    landmark_depth[0] += 1
                walk(child)
                if entered:
                    landmark_depth[0] -= 1
        flush()

    root = soup.body or soup
    root_is_landmark = _is_landmark(root)
    if root_is_landmark:
        landmark_depth[0] += 1
    walk(root)
    if root_is_landmark:
        landmark_depth[0] -= 1
    if exporter is not None:
        figure_blocks = collapse_below_size_floor_blocks(
            [block for _key, block in html_figures(soup, exporter, resolve_local).blocks if block]
        )
        parts.extend(figure_blocks)
        # Figure and drop-marker tokens are appended as their own trailing blocks and are never
        # landmark chrome, so their flags are False — the two lists must stay the same length or
        # the span arithmetic below silently mis-attributes.
        part_in_landmark.extend([False] * len(figure_blocks))

    # Farsi FA-1a.6 (DESIGN §2.1.7, plan r2 A5): normalise each part BEFORE the join, so the
    # span arithmetic below sees POST-strip lengths. Typography is NOT offset-preserving 1-for-1
    # (ZWSP/ZWNJ/SHY strips delete characters), and the former normalise-after-join reused the
    # pre-normalisation part lengths, so a landmark block carrying a stripped character shifted
    # every later span. The one canon delta against normalise-after-join: a soft hyphen at the
    # very END of a part no longer swallows the "\n\n" join and glues the next block to it
    # (the typography module's recorded SHARP EDGE), which only ever applied across a join.
    parts = [_normalize_typography(part) for part in parts]
    markdown = "\n\n".join(parts)
    if landmark_spans is not None:
        # Offsets into the RETURNED markdown: every part is already normalised, so its length is
        # its length in the markdown. Adjacent landmark blocks are merged so the detector sees
        # one span per run of chrome rather than one per paragraph.
        pos = 0
        for part, in_landmark in zip(parts, part_in_landmark, strict=True):
            if in_landmark and part:
                start, end = pos, pos + len(part)
                if landmark_spans and landmark_spans[-1][1] + 2 >= start:
                    landmark_spans[-1] = (landmark_spans[-1][0], end)
                else:
                    landmark_spans.append((start, end))
            pos += len(part) + 2  # the "\n\n" join
    return markdown, (recovered_encoding or canonical_encoding_name(soup.original_encoding))


# --- PDF -----------------------------------------------------------------------


# `_figure_rel_path` / `_figure_token` / `_png_safe_pixmap` MOVED to km.ingest.figures
# (A8 design §4.1: one home for figure discovery, drop accounting and the shared export
# writer) and re-exported here under their old names, so no call site outside changed and
# the path grammar — which normalize._existing_figures's W-1 containment rule depends on —
# is byte-identical.
_figure_rel_path = figure_rel_path
_figure_token = figure_token
_png_safe_pixmap = png_safe_pixmap


def _mostly_inside(rect: fitz.Rect, boxes: list[fitz.Rect]) -> bool:
    area = rect_area(rect)
    if area <= 0:
        return False
    for box in boxes:
        inter = fitz.Rect(rect) & box
        if not inter.is_empty and rect_area(inter) > 0.5 * area:
            return True
    return False


class _XrefDigestCache:
    """Per-DOCUMENT digest→xref map for resolving placed images to their xref.

    Exists because PyMuPDF's ``get_image_info(xrefs=True)`` is O(resource-dict) per
    PAGE. Its implementation decodes **every** image in the page's resource list to
    an MD5 digest, then matches the placed images against that map — and it rebuilds
    the map on every call (the ``page._image_info`` cache covers the textpage info,
    not the digests). On a 696-page manual whose pages share an 844-image resource
    dictionary that is ~587,000 full image decodes to place ~348 figures: measured
    4.7 s/page, ~55 min/doc, versus 0.000 s for the identical ``get_image_info()``
    without the flag.

    Resource images do not change between pages, so the map is a property of the
    document, not the page. Hoisting it here is measured at ~11x on a 12-page slice
    (56.16 s → 4.93 s; 10,128 decodes → 844) and the gain grows with page count,
    since the decode is paid once. Byte-identical (xref, bbox) results.

    Built LAZILY and incrementally: a page with no placed image never triggers a
    decode, and each xref is decoded at most once even if pages carry different
    resource lists (a shared list is a quirk of one PDF, not a guarantee). Peak
    memory is one Pixmap — each is released after digesting.
    """

    def __init__(self, pdf: fitz.Document) -> None:
        self._pdf = pdf
        self._digests: dict[bytes, int] = {}
        self._seen: set[int] = set()

    def xref_for(self, page: fitz.Page, info: dict) -> int:
        """The xref of a placed image, by digest. 0 when unresolvable (same as
        PyMuPDF's own miss behaviour)."""
        for item in page.get_images(full=True):  # cheap: the resource list itself
            xref = item[0]
            if xref in self._seen:
                continue
            self._seen.add(xref)
            try:
                pix = fitz.Pixmap(self._pdf, xref)
            except (RuntimeError, ValueError):
                continue  # an undecodable resource cannot be a placed figure
            self._digests[pix.digest] = xref
            del pix
        return self._digests.get(info.get("digest", b""), 0)


class NativePageItem(NamedTuple):
    """One block of a native PDF page, as the page text writes it (W1-6 seam; DESIGN-W16 r1 2.1).

    ``(y0, x0, markdown)`` first, so the reading-order sort and the drop-marker collapse treat it exactly as the
    ``(y0, x0, markdown)`` triple they always sorted. The side record: ``kind`` (``text`` for a MuPDF text block,
    ``table`` for a ruled table's GFM, ``figure`` for a ``[[FIGURE …]]`` token, ``marker`` for a drop marker), and for
    a text block its MuPDF block number and the blocks-read box (rule pj1 keys the page's dict read on them)."""

    y0: float
    x0: float
    markdown: str
    kind: str
    bno: int | None = None
    bbox: tuple[float, float, float, float] | None = None


def _graphic_item(y0: float, x0: float, block: str) -> NativePageItem:
    """A figure-export block placed at a graphic's position: a ``[[FIGURE …]]`` token or a drop marker."""
    return NativePageItem(y0, x0, block, "figure" if block.startswith("[[FIGURE ") else "marker")


@dataclass(frozen=True)
class NativePageItems:
    """A native page's FINAL item list (after reading order and the drop-marker collapse) and its exported figures:
    the ONE behaviour-neutral seam the page text and the W1-6 census harness share (DESIGN-W16 r1 2.1, 7 (b))."""

    items: tuple[NativePageItem, ...]
    figures: list[Figure]


def native_page_items(
    pdf: fitz.Document,
    page: fitz.Page,
    pno: int,
    sha256: str,
    derived: Path,
    cfg: dict,
    xref_cache: _XrefDigestCache,
    exporter: FigureExporter | None = None,
) -> NativePageItems:
    """One native PDF page → its final item list: text blocks in reading order, ruled tables
    as GFM (oversized ones also rasterized, review P-7), raster images ≥100×100 px
    exported with [[FIGURE …]] placeholders. :func:`_pdf_native_page` joins the items with a blank line."""
    target_tokens_max = int(cfg.get("chunk", {}).get("target_tokens_max", 900))
    items: list[NativePageItem] = []
    # A8: the per-DOCUMENT exporter owns the ordinal, the floor and the caps. A caller
    # that passes none gets a page-scoped one, which keeps this function usable on its
    # own (the table/figure tests call it directly).
    exporter = exporter or FigureExporter(sha256, derived, cfg)
    before_figs = len(exporter.figures)

    def export_figure(png_bytes: bytes, kind: str) -> str:
        """Export and return the BLOCK to place at the graphic's position: a
        ``[[FIGURE …]]`` token, a drop marker if a cap turned this export into a drop, or
        "" for a cap drop the exporter has already marked once. ``kind`` is what the
        graphic is recorded as in that drop.

        ``enforce_caps=False``: BOTH exports on this page are the INCUMBENT PDF path (the
        oversized-table raster and the raster XObjects), which worked before A8 and which
        the §1.2 contract promises byte-identical. Measured (round-1 fold M3): at the plan
        commit `Bitwig_Studio_User_Guide_en_53.pdf` exports **545** figures; with the caps
        reaching this route it exported 200 and recorded 345 of the rest as `per-doc-cap`
        drops — a recovery item making a working path recover LESS. The caps bound the new
        routes (vector clusters, docx/pptx shapes, html `<img>`, the OCR page figure)."""
        return exporter.export(pno, png_bytes, kind=kind, enforce_caps=False)

    # OI-1037: the page's right-to-left glyph clusters (a ligature glyph the text device emitted with its characters
    # reversed). Empty, with no further read of the page, unless a text block carries a right-to-left character.
    text_blocks = page_text(page, "blocks", sort=True)
    clusters = page_cluster_index(page, text_blocks)
    cluster_tally = ClusterTally()

    # Ruled tables → GFM (rasterized too when the GFM exceeds the chunk target).
    table_boxes: list[fitz.Rect] = []
    rtl_tally = RtlCellTally()
    for tab in page_find_tables(page).tables:
        # OI-982: Arabic-script cells in logical order (identity for a table without one)
        rows = _table_rows_logical(page, tab, rtl_tally, clusters, cluster_tally)
        if table_is_layout_artifact(rows):
            # A designed layout, not a table: leave the region to the text-block
            # flow below (its bbox never enters table_boxes, so nothing is skipped).
            continue
        gfm = rows_to_gfm(rows)
        if not gfm:
            continue
        bbox = fitz.Rect(tab.bbox)
        table_boxes.append(bbox)
        md = gfm
        if count_tokens(gfm, _tokenizer_for(cfg)) > target_tokens_max:
            pix = _png_safe_pixmap(page_pixmap(page, clip=bbox, dpi=200))
            block = export_figure(pix.tobytes("png"), "pdf-table-raster")
            md = gfm + ("\n\n" + block if block else "")
        items.append(NativePageItem(bbox.y0, bbox.x0, md, "table"))
    if rtl_tally.rtl_cells:
        logger.info(
            "parse doc=%s page=%d OI-982 rtl table cells=%d reread=%d unchanged=%d fallback=%d",
            sha256,
            pno,
            rtl_tally.rtl_cells,
            rtl_tally.reread,
            rtl_tally.unchanged,
            rtl_tally.fallback,
        )

    # Text blocks in reading order, skipping those already rendered by a table.
    repaired = page_block_repairs(page, text_blocks, clusters, cluster_tally)
    for block in text_blocks:
        x0, y0, x1, y1, btext, bno, btype = block
        if btype != 0:
            continue  # image blocks handled below via get_image_info
        if _mostly_inside(fitz.Rect(x0, y0, x1, y1), table_boxes):
            continue
        # OI-1037: a block with a reversed cluster reads in the PDF's own character order (a permutation inside
        # the cluster; every other block is MuPDF's text, byte for byte)
        t = _normalize_typography(repaired.get(int(bno), btext)).strip()
        if t:
            items.append(NativePageItem(y0, x0, t, "text", int(bno), (x0, y0, x1, y1)))
    if clusters:
        logger.info(
            "parse doc=%s page=%d OI-1037 rtl glyph clusters=%d repaired=%d in_order=%d unmatched=%d unplaced=%d "
            "blocks_changed=%d ambiguous=%d",
            sha256,
            pno,
            cluster_tally.clusters,
            cluster_tally.repaired,
            cluster_tally.in_order,
            cluster_tally.unmatched,
            cluster_tally.unplaced,
            cluster_tally.blocks_changed,
            cluster_tally.ambiguous,
        )

    # Embedded raster images ≥ 100×100 px (source-pixel dims) → exported figures.
    # hashes=True (not xrefs=True) — the xref comes from the document-scoped cache,
    # which is the same digest match PyMuPDF does but paid once per doc instead of
    # once per page. See _XrefDigestCache.
    min_edge = int(exporter.settings["min_edge_px"])
    for info in page_image_info(page, hashes=True):
        bx0, by0, _bx1, _by1 = info["bbox"]
        if info.get("width", 0) < min_edge or info.get("height", 0) < min_edge:
            # A8: was a silent `continue`. The floor stands (100 px = the incumbent
            # value, so the working path is byte-identical), but the drop is now
            # RECORDED and marked in canon instead of vanishing.
            items.append(
                _graphic_item(
                    by0,
                    bx0,
                    exporter.drop(
                        "pdf-raster",
                        "below-size-floor",
                        pno,
                        {"width": info.get("width", 0), "height": info.get("height", 0)},
                    ),
                )
            )
            continue
        xref = xref_cache.xref_for(page, info)
        if not xref:
            items.append(
                _graphic_item(
                    by0, bx0, exporter.drop("pdf-raster", "render-failed", pno, {"xref": 0})
                )
            )
            continue
        pix = _png_safe_pixmap(fitz.Pixmap(pdf, xref))
        block = export_figure(pix.tobytes("png"), "pdf-raster")
        if block:
            items.append(_graphic_item(by0, bx0, block))

    # A8 (design §4.1): VECTOR graphics — a born-digital chart drawn as paths is
    # invisible to get_image_info, so today the whole pipeline loses it silently. The
    # table boxes are excluded: a ruled table is already GFM (and rasterized when
    # oversized), and clipping it again would duplicate it into canon as a picture.
    for key, block in pdf_vector_figures(page, pno, exporter, table_boxes).blocks:
        items.append(_graphic_item(key[0], key[1], block))

    items = _page_items_in_reading_order(items)
    # OI-663 (R-122-35): below-size-floor drops COLLAPSE to one marker per (page, kind)
    # carrying a count, at the first drop's position — a write-time presentation
    # decision; the per-graphic `DroppedGraphic` records are unchanged.
    items = [
        items[i]._replace(markdown=md)
        for i, md in collapse_below_size_floor_spans([it.markdown for it in items])
    ]
    return NativePageItems(items=tuple(items), figures=exporter.figures[before_figs:])


def _pdf_native_page(
    pdf: fitz.Document,
    page: fitz.Page,
    pno: int,
    sha256: str,
    derived: Path,
    cfg: dict,
    xref_cache: _XrefDigestCache,
    exporter: FigureExporter | None = None,
    tally: pj.JoinTally | None = None,
) -> PageText:
    """One native PDF page → PageText: the final items of :func:`native_page_items` joined by a blank line.

    W1-6 / OI-1131 (DESIGN-W16 r1 2.1, 7 (e)): with a ``tally`` (the caller read ``[pdf_paragraphs] join =
    "adjacent"``) the page's dict text blocks are read — ONLY then — and rule pj1 decides each stored-neighbour pair
    (:func:`km.ingest.pdf_paragraphs.join_page`, the function the census harness shares): a JOIN writes one line break in
    place of the blank line; no character of any item changes and no item moves. Without one, today's text byte for
    byte."""
    got = native_page_items(pdf, page, pno, sha256, derived, cfg, xref_cache, exporter)
    return _native_page_text(page, pno, got, tally)


def _native_page_text(
    page: fitz.Page, pno: int, got: NativePageItems, tally: pj.JoinTally | None
) -> PageText:
    """The seam's items of one native page -> its PageText: joined by a blank line (``tally`` None, today's text), or
    through rule pj1 (the dict read happens ONLY here, ONLY with a tally). :func:`_pdf_native_page`'s second half, shared
    with the language-gated path of :func:`parse_pdf` (lane s147-pj1lang), so both write the same bytes."""
    if tally is None:
        markdown = "\n\n".join(it.markdown for it in got.items)
    else:
        blocks = pj.text_blocks_by_number(page_text_dict(page, flags=fitz.TEXTFLAGS_BLOCKS))
        joined = pj.join_page(got.items, blocks)
        tally.add(
            joined,
            sum(
                hyphen_wrap_at_join(got.items[d.upper].markdown, got.items[d.lower].markdown)
                for d in joined.decisions
                if d.joined
            ),
        )
        markdown = joined.markdown
    return PageText(page=pno, source="native", markdown=markdown, figures=got.figures)


def _page_items_in_reading_order[ItemT: tuple[Any, ...]](items: list[ItemT]) -> list[ItemT]:
    """A PDF page's ``(y0, x0, markdown)`` items in reading order (Farsi DESIGN §2.1.3).

    Top→bottom by row band (``round(y0, 1)``), then left→right — EXCEPT when the page's text is
    ARABIC-script dominant (:func:`km.common.lang.dominant_script` over the items' markdown),
    where a row band reads right→left. Default-off for every non-ARABIC page, so the sort is
    byte-identical to the pre-FA ``(round(y0, 1), x0)`` key there. The x key is the item's LEFT
    edge (the only x the items carry), which orders same-band blocks right→left whenever they do
    not overlap horizontally — the case a row band of separate blocks is.

    The predicate reads the page's TEXT only: ``[[…]]`` marker tokens (``[[FIGURE …]]``,
    ``[[GRAPHIC-DROPPED …]]``, ``[[IMAGE: …]]``) are stripped first, so their Latin letters
    never outvote a short Arabic caption on a figure-rich page
    (:func:`km.ingest.text_layer.arabic_dominant`, the ONE definition the OCR Picture-box order
    and the text-layer check share)."""
    if arabic_dominant(" ".join(it[2] for it in items)):
        return sorted(items, key=lambda it: (round(it[0], 1), -it[1]))
    return sorted(items, key=lambda it: (round(it[0], 1), it[1]))


def _page_has_bpc1_dct_image(pdf: fitz.Document, page: fitz.Page) -> int | None:
    """xref of a page image whose dict LIES (``/BitsPerComponent 1`` on a
    ``/Filter /DCTDecode`` JPEG), or None if the page carries no such image.

    DCT (JPEG) is inherently ≥8-bit, so ``bpc 1`` on a DCT stream is always a
    forged/wrong dict, never legitimate. ``page.get_pixmap()`` obeys the 1-bpc
    claim and renders dither NOISE from the 8-bit stream — the OCR model then
    loops or hallucinates. The raw DCT stream decodes to clean text, so the
    caller must bypass get_pixmap for this page and decode the stream directly.
    Confirmed on every page of Allen-Strange-Electronic-Music.pdf. Shared by the
    render branch, the remediation CLI, and the corpus census so all three agree.
    """
    return next(iter(_bpc1_dct_images(pdf, page)), None)


def _bpc1_dct_images(pdf: fitz.Document, page: fitz.Page) -> list[int]:
    out = []
    for item in page.get_images(full=True):
        xref = item[0]
        bpc = pdf.xref_get_key(xref, "BitsPerComponent")
        if not (bpc and bpc[0] == "int" and bpc[1] == "1"):
            continue
        filt = pdf.xref_get_key(xref, "Filter")
        # Filter may be a name (/DCTDecode) or an array ([/FlateDecode /DCTDecode]).
        if filt and filt[0] != "null" and "DCT" in str(filt[1]):
            out.append(xref)
    return out


def _whole_page_png(pdf: fitz.Document, page: fitz.Page, dpi: int) -> bytes:
    """The page as it is drawn. A lying image header (:func:`_page_has_bpc1_dct_image`) is set right for the render and
    put back: the picture is drawn beside the text, never instead of it (D-3042)."""
    lying = _bpc1_dct_images(pdf, page)
    try:
        for xref in lying:
            pdf.xref_set_key(xref, "BitsPerComponent", "8")
        return _png_safe_pixmap(page_pixmap(page, dpi=dpi)).tobytes("png")
    finally:
        for xref in lying:
            pdf.xref_set_key(xref, "BitsPerComponent", "1")


def _rotate_pixmap(pix: fitz.Pixmap, rotation: int) -> fitz.Pixmap:
    """``pix`` rotated CLOCKWISE by ``rotation`` degrees (a multiple of 90).

    Lossless: the sample buffer is transposed, never re-rendered/resampled.
    Non-multiples of 90 (impossible per the PDF spec, and PyMuPDF normalizes
    ``page.rotation`` anyway) are rounded to the nearest quarter turn.
    """
    turns = round((rotation % 360) / 90) % 4  # clockwise quarter turns
    if turns == 0:
        return pix
    colorspace = pix.colorspace
    if colorspace is None:  # stencil mask: 1 component, no colorspace object
        if pix.n - pix.alpha != 1:
            raise ValueError(f"cannot rotate a colorspace-less {pix.n}-component pixmap")
        colorspace = fitz.csGRAY
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    # np.rot90's positive k is COUNTER-clockwise, so clockwise is k=-turns.
    out = np.ascontiguousarray(np.rot90(arr, k=-turns))
    return fitz.Pixmap(colorspace, out.shape[1], out.shape[0], out.tobytes(), pix.alpha)


def _decode_embedded_image_png(pdf: fitz.Document, xref: int, rotation: int = 0) -> bytes:
    """PNG bytes for an embedded image decoded from its RAW stream, bypassing the
    page's lying image dict (see ``_page_has_bpc1_dct_image``). ``extract_image``
    returns the undecoded DCT bytes; a fresh Pixmap over those bytes decodes at
    the stream's true bit depth instead of the forged 1-bpc value.

    ``rotation`` is the page's ``/Rotate`` (``page.rotation``) and MUST be passed by
    any caller that is substituting this for ``page.get_pixmap()``: the embedded
    stream lives in UNROTATED page space, while ``get_pixmap`` applies ``/Rotate``
    before rasterising. Dropping it rendered 82/168 pages of
    Allen-Strange-Electronic-Music.pdf upside-down and sent km-ocr into
    sentence-length transcription loops (session-13 OCR investigation). The default
    of 0 keeps the non-page callers (the remediation CLI / census, which report on
    the stream itself) byte-identical.
    """
    pix = _png_safe_pixmap(fitz.Pixmap(pdf.extract_image(xref)["image"]))
    return _rotate_pixmap(pix, rotation).tobytes("png")


# --- OI-167 / OI-168 canon-artifact rules (session-22 recovery plan Rev 2) ----
#
# Native-PDF-only, applied in parse_pdf AFTER the page loop (never inside
# _normalize_typography — eml.py imports that name and the EML body path must not
# change). R1 strips margin line-number columns: bare 1–4-digit lines whose values
# form monotone +1 runs of length ≥ 5 in page order (line-level, because the numbers
# are typically FUSED inside multi-line text blocks; measured: every affected page in
# the quarantined docs is a perfect run). OI-1238: the same shape is also a chart axis,
# a row of years, a contents page or a numbered table, so R1 runs ONLY in a document
# that is line-numbered as a whole (is_line_numbered_document), and only for the runs that count its lines
# (margin_number_lines, D-3012). R2 rejoins end-of-line hyphen wraps with
# DOCUMENT-level attestation: merged form seen intact anywhere in the doc → merge;
# otherwise keep the hyphen and remove only the break (safe both directions — a real
# compound quoted with its hyphen then grounds exactly).

_BARE_NUMBER_LINE_RE = re.compile(r"^\s*(\d{1,4})\s*$")
_MARGIN_RUN_MIN = 5
#: A number that is the first or the last word of a line.
_EDGE_NUMBER_RE = re.compile(r"^\s*\d{1,4}(?=\s|$)|(?<=\s)\d{1,4}(?=\s*$)")
#: The rule under a table's header: no row of the page.
_TABLE_RULE_RE = re.compile(r"^\|(?=[^-]*-)[\s:|-]*$")
# OI-1238, the document gate of R1. A LINE-NUMBERED PAGE carries a run of at least 15 numbers with exactly one text line
# between them (the median step over the page's non-blank lines is 2); a LINE-NUMBERED DOCUMENT has at least 3 such pages
# and they are at least half of its native pages. Measured on 977 distinct PDFs: 85-91 % of the pages in the three
# line-numbered documents, at most 2.2 % in any other file with 3 such pages (numbered tables and code listings of long
# manuals: the reason a bare count of pages is not enough). In doubt the numbers STAY: a kept margin number costs the
# facts whose words cross a printed line end (a high citation-failure rate where the numbers stand between the lines, no
# sign at all where they were drawn as a block), and the page can be read again; a lost value leaves nothing to find.
_LINE_NUMBERED_PAGE_RUN = 15
_LINE_NUMBERED_MIN_PAGES = 3
_LINE_NUMBERED_MIN_PAGE_SHARE = 0.5
_HYPHEN_WRAP_RE = re.compile(r"([A-Za-zА-Яа-яЁё]+)-[ \t]*\n([A-Za-zА-Яа-яЁё]+)")
_VOCAB_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё]+")


def hyphen_wrap_at_join(upper: str, lower: str) -> bool:
    """R2's hyphen-wrap shape (:data:`_HYPHEN_WRAP_RE`) across the break between two items, read as if they were
    joined: the upper item's last line ends ``word-`` and the lower item's first line starts with a letter of the same
    class. W1-6 (DESIGN-W16 r1 2.7): ``r2_at_join`` of the ``documents.meta.pdf_paragraphs`` stamp counts these joins
    (a "\n\n" break never matches the shape, so a join is what puts the pair in R2's reach)."""
    return (
        _HYPHEN_WRAP_RE.search(upper.rsplit("\n", 1)[-1] + "\n" + lower.split("\n", 1)[0])
        is not None
    )


def _number_runs(lines: list[str]) -> list[list[int]]:
    """The line indices of every maximal +1 run of ≥ _MARGIN_RUN_MIN bare-number lines (text lines between the numbers
    do not break a run)."""
    runs: list[list[int]] = []
    run: list[int] = []
    last = 0
    for idx, line in enumerate(lines):
        m = _BARE_NUMBER_LINE_RE.match(line)
        if not m:
            continue
        val = int(m.group(1))
        if run and val == last + 1:
            run.append(idx)
        else:
            runs.append(run)
            run = [idx]
        last = val
    runs.append(run)
    return [r for r in runs if len(r) >= _MARGIN_RUN_MIN]


def _without_lines(text: str, drop: Collection[int]) -> str:
    return "\n".join(ln for i, ln in enumerate(text.split("\n")) if i not in drop) if drop else text


def strip_margin_line_numbers(text: str) -> str:
    """Drop bare-number lines that form monotone +1 runs of ≥ _MARGIN_RUN_MIN. What a run LOOKS like, on one text alone:
    which runs of a document are its margin numbers is :func:`margin_number_lines`, the only one the parser asks (D-3012)."""
    return _without_lines(text, {i for run in _number_runs(text.split("\n")) for i in run})


def _is_line_numbered_page(text: str) -> bool:
    lines = [line for line in text.split("\n") if line.strip()]
    return any(
        len(run) >= _LINE_NUMBERED_PAGE_RUN
        and statistics.median(b - a for a, b in itertools.pairwise(run)) == 2
        for run in _number_runs(lines)
    )


def is_line_numbered_document(texts: Iterable[str], *, newly_routed: int = 0) -> bool:
    """OI-1238, D-3058: a page lost to digit/contact OCR still counts against the share.
    Its disputed text never qualifies it. Pages already requiring OCR stay out as before.
    """
    numbered = [_is_line_numbered_page(t) for t in texts]
    n = sum(numbered)
    total = len(numbered) + newly_routed
    return n >= _LINE_NUMBERED_MIN_PAGES and n >= _LINE_NUMBERED_MIN_PAGE_SHARE * total


def doc_vocabulary(texts: Iterable[str]) -> set[str]:
    """Lowercased word tokens across all page texts (R2's attestation index)."""
    vocab: set[str] = set()
    for t in texts:
        vocab.update(w.lower() for w in _VOCAB_WORD_RE.findall(t))
    return vocab


def dehyphenate(text: str, vocab: set[str]) -> str:
    """Rejoin EOL hyphen wraps; document-attested merges drop the hyphen,
    everything else keeps it. Iterates so double-wrapped words converge."""

    def repl(m: re.Match[str]) -> str:
        x, y = m.group(1), m.group(2)
        if y[0].islower() and (x + y).lower() in vocab:
            return x + y
        return f"{x}-{y}"

    for _ in range(3):  # double/triple wraps: apply until stable
        new = _HYPHEN_WRAP_RE.sub(repl, text)
        if new == text:
            break
        text = new
    return text


def margin_number_lines(
    pagetexts: Iterable[PageText], *, newly_routed: int = 0
) -> tuple[dict[int, set[int]], dict[int, int]]:
    """D-3012: the printed margin line numbers of a document (its native pages in order), as ``(page -> line indices to
    drop, page -> bare-number lines of the runs that stay)``; both empty unless it is line-numbered as a
    whole (:func:`is_line_numbered_document`).

    Margin numbers COUNT lines; a column of years or values does not. A run (:func:`_number_runs`) is margin when

    * it starts at 1, or at the number after the last margin run's, whatever pages stand between. The count that has gone
      on stays open beside a later 1..n: a short list does not end the count of a document numbered throughout;
    * on its page the numbers between are explained one by one: read together with a text line (its first or last word),
      or beside the rows of a table, where the table reader leaves the margin out: at most one a row;
    * it belongs to one count over as many line-numbered pages as make a line-numbered document, and the numbers missing
      before that count are no more than the lines that stand there to be counted. A page that went to recognition can
      hold as many as the document's longest run, before the count and between two of its runs.

    In doubt the numbers stay. NOT TOLD APART, dropped as before: a register numbered from 1, or on from the count, in a
    line-numbered document."""
    pages = list(pagetexts)
    if not is_line_numbered_document((pt.markdown for pt in pages), newly_routed=newly_routed):
        return {}, {}
    texts = {pt.page: pt.markdown.split("\n") for pt in pages}
    numbered = {pt.page for pt in pages if _is_line_numbered_page(pt.markdown)}
    runs = [(p, run) for p, lines in texts.items() for run in _number_runs(lines)]
    ends = [(int(texts[p][run[0]]), int(texts[p][run[-1]])) for p, run in runs]
    longest = max(len(run) for _p, run in runs)

    def unread(a: int, b: int) -> int:
        """What the recognised pages between ``a`` and ``b`` can hold."""
        return longest * sum(p not in texts for p in range(a + 1, b))

    counts: list[list[int]] = []  # the runs that do not start at 1, those of one count together
    for k, (first, _last) in enumerate(ends):
        if first == 1:
            continue
        if counts:
            before = counts[-1][-1]
            if 0 <= first - ends[before][1] - 1 <= unread(runs[before][0], runs[k][0]):
                counts[-1].append(k)
                continue
        counts.append([k])
    long = {
        k: count[0]
        for count in counts
        if len({runs[j][0] for j in count} & numbered) >= _LINE_NUMBERED_MIN_PAGES
        for k in count
    }

    drop: dict[int, set[int]] = defaultdict(set)
    kept: dict[int, int] = defaultdict(int)
    margin: set[int] = set()
    latest = going_on = 0  # the last margin number, and the last one of the count that has gone on
    on_page = at_line = 0  # where the last one stands
    for k, (page, run) in enumerate(runs):
        first, last = ends[k]
        above = texts[page][: run[0]]

        after = latest if on_page == page else 0
        seen = {int(n) for ln in above for n in _EDGE_NUMBER_RE.findall(ln)}
        rows = sum(ln.startswith("|") and not _TABLE_RULE_RE.match(ln) for ln in above)
        missing = set(range(after + 1, first)) - seen
        explained = first > after and len(missing) <= rows and (after > 0 or 1 in seen)

        counted = k in long and long[k] in margin  # a count goes or stays as one
        if long.get(k) == k:
            since = [(p, i) for p in range(on_page, page) for i in range(len(texts.get(p, ())))]
            lines = [texts[p][i] for p, i in since if (p, i) > (on_page, at_line)] + above
            room = sum(bool(ln.strip()) and not _BARE_NUMBER_LINE_RE.match(ln) for ln in lines)
            short = first - 1 - max(latest, going_on)
            counted = 0 <= short <= room + unread(on_page, page)

        if first == 1 or first - 1 in (latest, going_on) or explained or counted:
            margin.add(k)
            drop[page] |= set(run)
            latest, on_page, at_line = last, page, run[-1]
            if first != 1 or not going_on:
                going_on = last
        else:
            kept[page] += len(run)
    return dict(drop), dict(kept)


def _apply_line_artifact_rules(
    pagetexts: list[PageText], *, newly_routed: int = 0
) -> list[PageText]:
    """R1 then R2. Only R1's denominator sees the count of formerly native pages."""
    drop, _kept = margin_number_lines(pagetexts, newly_routed=newly_routed)
    stripped = [
        pt.model_copy(update={"markdown": _without_lines(pt.markdown, drop[pt.page])})
        if pt.page in drop
        else pt
        for pt in pagetexts
    ]
    vocab = doc_vocabulary(pt.markdown for pt in stripped)
    return [pt.model_copy(update={"markdown": dehyphenate(pt.markdown, vocab)}) for pt in stripped]


def page_needs_ocr(text: str, cfg: dict, *, active_set: frozenset[str] | None = None) -> bool:
    """The per-page text-layer probe decision, as a pure function (E9 B1 W1.5).

    A page whose text layer is thinner than `coverage_page_fraction` of the page's
    density-scaled `chars_per_page_norm` is rendered and sent to OCR. The norm comes from
    `km.ingest.gates.density_norm` — the SAME helper the doc-scope PARSE_COVERAGE gate uses —
    so the probe and the gate cannot disagree about a dense Han page (review MJ-10/M-4). On
    Han-free pages the divisor is 1.0 and the threshold is exactly today's 0.25 × 1500 = 375.
    """
    fraction = float(_gates_cfg(cfg, "coverage_page_fraction", 0.25))
    return len(text.strip()) < fraction * density_norm(text, cfg, active_set=active_set)


#: ``documents.meta.text_layer`` list key per recorded page verdict (TC-FA-7): one key for every
#: reason in ``km.ingest.text_layer.REPORTED_REASONS`` (a unit test pins the two together).
_TEXT_LAYER_PAGE_KEYS = {
    "reversed": "ocr_routed_pages",
    "reversed_report_only": "reversed_report_only_pages",
    "reversed_uncorroborated": "reversed_uncorroborated_pages",
    "pf_report_only": "pf_report_only_pages",
}


class PageRoute(NamedTuple):
    """One PDF page's route: OCR or native, and the text-layer reading to record (if any)."""

    needs_ocr: bool
    #: ``(check name, evidence, verdict)`` from :func:`km.ingest.text_layer.check_text`, or
    #: ``None`` — always ``None`` for a page the coverage probe already sends to OCR, for a page
    #: with no Arabic-script finding, and when no active language registers a check.
    reading: tuple[str, TextLayerEvidence, TextLayerVerdict] | None


def page_route(text: str, cfg: dict, *, active_set: frozenset[str] | None = None) -> PageRoute:
    """THE per-page decision of the PDF parser, as a pure function: OCR or native.

    Two rules, in order: the coverage probe (:func:`page_needs_ocr` — a text layer too thin to
    trust), then, for a page that clears it, the active languages' text-layer check (TC-FA-7,
    Farsi DESIGN §2.1.2: reversed-order Arabic-script text under the frozen bars, inside the
    judged population). ``parse_pdf`` takes every page's branch from here, so a tool that
    sizes or screens a corpus by "which pages go to OCR" must call THIS, not the coverage probe
    alone — for a page with no Arabic-script finding the two agree by construction.

    ``active_set`` is passed through to the coverage probe unchanged (``None`` = the live
    toml, as before); the text-layer check reads it, or ``[languages].active`` of ``cfg``.

    OI-851 check C-a: the text-layer check reads the probe WITHOUT the nine bidi controls Rule S
    strips from canon. The check cuts a word at any character outside its word class, so a
    control inside a word would halve it, lower the lexicon hit rate and can make a correctly
    ordered page read as reversed. Only those nine code points are removed - no other typography
    rule - so on every probe that carries none the check reads exactly the raw probe TC-FA-7's
    bars were frozen on. The coverage probe keeps reading the raw probe, as before.
    """
    if page_needs_ocr(text, cfg, active_set=active_set):
        return PageRoute(True, None)
    reading = check_text(
        strip_bidi_controls(text), active_languages(cfg) if active_set is None else active_set
    )
    return PageRoute(reading is not None and reading[2].route, reading)


class PageDecision(NamedTuple):
    """:func:`route_page`'s answer: :class:`PageRoute`'s two fields, the page's text, and the OI-1284 reading to record."""

    needs_ocr: bool
    reading: tuple[str, TextLayerEvidence, TextLayerVerdict] | None
    text: str
    unnamed: UnnamedLetters | None
    #: the page goes to OCR because it HAS no text layer to speak of: a picture. Any other page goes whole (D-3042).
    picture: bool = False
    #: D-3058: this OCR page would previously have counted toward the margin-rule denominator.
    newly_routed: bool = False


def route_page(
    page: fitz.Page,
    cfg: dict,
    *,
    active_set: frozenset[str] | None = None,
    digits: digit_map.Reading | None = None,
) -> PageDecision:
    """THE per-page decision on an open page: :func:`page_route` over its text, then, for a page that stays native, how
    many of its letters the font does not name (OI-1284; ``km.ingest.letter_damage``), which the text no longer shows. An
    unreadable page takes the same OCR route; its text-layer reading is dropped, since it was read off wrong letters. Any
    other page keeps its text as it is. A tool that sizes a corpus by "which pages go to OCR" calls THIS."""
    # No disputed text goes to the native parser, the document language vote,
    # or the sizing probes. The regular OCR pending barrier applies on a reread.
    disputed = bool(
        digits is not None
        and digits.ocr_pages
        and (page.number is None or page.number + 1 in digits.ocr_pages)
    )
    # Even a disputed page gets the old coverage/language and density tests, solely to
    # distinguish *additional* OCR referrals. No text from it leaves this function.
    text = page_text(page)
    needs_ocr, reading = page_route(text, cfg, active_set=active_set)
    if needs_ocr:
        if disputed:
            return PageDecision(True, None, "", None)
        return PageDecision(True, reading, text, None, picture=reading is None)
    unnamed = unnamed_letters(page)
    if disputed:
        return PageDecision(True, None, "", None, newly_routed=not (unnamed and unnamed.dense))
    if unnamed is not None and unnamed.unreadable:
        return PageDecision(True, None, text, unnamed, newly_routed=not unnamed.dense)
    return PageDecision(False, reading, text, unnamed)


def parse_pdf(
    path: Path, doc: DocInfo, derived: Path, cfg: dict, heartbeat: Callable[[], None]
) -> ParsedFile:
    """Per-page text-layer probe (#9): pages with a real text layer parse natively;
    the rest are rendered to derived/pages/<sha>/<NNNN>.png for the ocr stage.

    TC-FA-7 (Farsi DESIGN §2.1.2): a page whose text layer is THICK enough but whose
    Arabic-script text reads reversed (criterion (a) under the frozen bars, inside the judged
    population) takes the same OCR route. The check is the active languages' — none is
    registered by en/ru/zh — and it returns nothing for a page with no Arabic letter, so every
    such page takes exactly the branch the coverage probe alone gives it. Both rules live in
    :func:`page_route`; :func:`route_page`, the ONE per-page decision, adds the letters the font does not name (OI-1284)."""
    dpi = int(cfg.get("ocr", {}).get("dpi", 200))
    # W1-6 / OI-1131: rule pj1 runs only with [pdf_paragraphs] join = "adjacent" (validated at the stage start too).
    # Lane s147-pj1lang (owner R-147-155): with a non-empty exclude_languages the native pages are HELD (their items
    # only) until the document's label is known (_pdf_document_language), then joined or written as today's text; with
    # an empty list or the lever off, the loop below is today's, unchanged.
    settings = pj.join_settings(cfg)
    tally = pj.JoinTally(exclude=settings.exclude) if settings.join == pj.JOIN_ADJACENT else None
    held: list[tuple[fitz.Page, int, NativePageItems]] | None = (
        [] if settings.reads_language else None
    )
    pagetexts: list[PageText] = []
    ocr_pages: list[int] = []
    newly_routed = 0
    text_layer: dict[str, list[int]] = {}
    check_name: str | None = None  # the check that gave the first recorded reading
    damage: dict[str, dict[str, dict]] = {}  # OI-1284: route -> page -> counts
    # A8: ONE exporter per document — the drop ordinal is a document-scoped identity and
    # `max_figures_per_doc` is a document-scoped cap.
    exporter = FigureExporter(doc.sha256, derived, cfg)
    # OI-1230: the open itself repairs a wrong digit map (lever [pdf_text] digit_map). It must come before the first page
    # read: MuPDF caches a font at its first use, and an override written after that changes nothing.
    with digit_map.open_pdf(path, cfg) as (pdf, digits):
        page_count = pdf.page_count
        xref_cache = _XrefDigestCache(pdf)  # doc-scoped: see the class docstring
        for i in range(page_count):
            page = pdf[i]
            pno = i + 1
            decision = route_page(page, cfg, digits=digits)
            newly_routed += int(decision.newly_routed)
            needs_ocr, reading, unnamed, picture = (
                decision.needs_ocr,
                decision.reading,
                decision.unnamed,
                decision.picture,
            )
            if unnamed is not None:
                key = "ocr_routed_pages" if needs_ocr else "kept_pages"
                damage.setdefault(key, {})[str(pno)] = unnamed.counts()
            if reading is not None:
                check_name = check_name or reading[0]
                text_layer.setdefault(_TEXT_LAYER_PAGE_KEYS[reading[2].reason], []).append(pno)
            if not needs_ocr and held is not None:
                held.append(
                    (
                        page,
                        pno,
                        native_page_items(
                            pdf, page, pno, doc.sha256, derived, cfg, xref_cache, exporter
                        ),
                    )
                )
            elif not needs_ocr:
                pagetexts.append(
                    _pdf_native_page(
                        pdf, page, pno, doc.sha256, derived, cfg, xref_cache, exporter, tally
                    )
                )
            else:
                defect_xref = _page_has_bpc1_dct_image(pdf, page) if picture else None
                if defect_xref is not None:
                    # BitsPerComponent-1-on-DCT lie: get_pixmap would render dither
                    # noise. Decode the embedded stream directly instead — and apply
                    # the page's /Rotate by hand, which get_pixmap would have done
                    # (dropping it fed km-ocr upside-down pages; session 13).
                    png_bytes = _decode_embedded_image_png(pdf, defect_xref, page.rotation)
                else:
                    png_bytes = _whole_page_png(pdf, page, dpi)
                atomic_write_bytes(
                    Path(derived) / "pages" / doc.sha256 / f"{pno:04d}.png",
                    png_bytes,
                )
                ocr_pages.append(pno)
            heartbeat()
        # inside the open: a joined page's dict read needs the document
        if held and tally is not None:
            pagetexts = _language_gated_pages(held, cfg, tally, heartbeat)
    if digits is not None:
        # an OCR page's digits are read off the page: only a native page stays suspect
        digits.refused_pages = sorted(set(digits.refused_pages) - set(ocr_pages))
    drop, kept = margin_number_lines(pagetexts, newly_routed=newly_routed)
    margins: dict[str, Any] | None = None
    if kept or (newly_routed and drop):
        margins = {"rule": "count-v1", "kept_pages": {str(p): n for p, n in kept.items()}}
        if newly_routed:
            margins.update(
                rule="count-v2",
                newly_routed=newly_routed,
                dropped_pages={str(p): len(lines) for p, lines in drop.items()},
            )
    if pagetexts:
        pagetexts = _apply_line_artifact_rules(pagetexts, newly_routed=newly_routed)
    return ParsedFile(
        pagetexts,
        ocr_pages,
        page_count,
        None,
        tuple(exporter.drops),
        exporter.capped_figures,
        {"check": check_name, "scope": "page", **text_layer} if text_layer else None,
        tally.stamp() if tally is not None and tally.stamped else None,
        digits.stamp() if digits is not None else None,
        {"scope": "page", "rule": "contact-v2", **damage} if damage else None,
        margins,
    )


def _pdf_document_language(pagetexts: list[PageText], cfg: dict) -> TextLabels:
    """The labels the LANGDETECT STAGE would store for these native pages as TODAY's (unjoined) text, as the seam writes
    them: the pagetext normalisation and the canonical build, then :func:`km.ingest.langdetect.label_text` with the
    stage's own config (the :func:`_docx_document_language` pattern; pure; no DB, no write). OCR pages are not read at
    parse time, so this is the NATIVE pages' label (lane s147-pj1lang probe P2: equal to the stored document label on
    40 of 40 native PDFs of the small store).

    The document-level line rules (:func:`_apply_line_artifact_rules`: margin line numbers, hyphen-wrap repair) are NOT
    run here: they move no language evidence, parse_pdf runs them once on the pages it returns, and two test kits hook
    that one call per parse (eval/tools/digit_map_kit.py, margin_lines_kit.py)."""
    from km.ingest.langdetect import label_text
    from km.ingest.normalize import build_canonical
    from km.ingest.pagetext import normalize_pagetext

    # a nested tally SHADOWS the parse stage's own (typography.bidi_strip_tally): this throw-away render must not add to
    # the document's logged bidi-strip count (the docx guard's REVIEW-PAGES-r3 n4)
    with bidi_strip_tally():
        pts = [normalize_pagetext(pt) for pt in pagetexts]
    canon, _spanmap, _figures = build_canonical(pts, sha256="0" * 64)
    return label_text(canon, cfg)


def _language_gated_pages(
    held: list[tuple[fitz.Page, int, NativePageItems]],
    cfg: dict,
    tally: pj.JoinTally,
    heartbeat: Callable[[], None],
) -> list[PageText]:
    """Lane s147-pj1lang (owner R-147-155): the per-language exclusion, decided per DOCUMENT. The held native pages'
    today's text is labelled (:func:`_pdf_document_language`); an excluded document (:func:`pdf_paragraphs.
    excluded_language`) keeps today's text on every page with no dict read; any other document goes through rule pj1
    page by page exactly as :func:`_pdf_native_page` would have taken it (:func:`_native_page_text`, the shared half).
    The decision is recorded in the tally's stamp."""
    off = [_native_page_text(page, pno, got, None) for page, pno, got in held]
    labels = _pdf_document_language(off, cfg)
    if tally.decide_language(
        labels.language, (p.label for p in labels.labels if p.votes), len(held)
    ):
        return off
    out: list[PageText] = []
    for page, pno, got in held:
        out.append(_native_page_text(page, pno, got, tally))
        heartbeat()
    return out


# --- source-charset detection (byte-oriented text formats) ---------------------
#
# TXT/MD/code files carry no format-level encoding declaration, so a cp1251/koi8-r
# Russian file — or (OI-261) a GBK Chinese file — decoded blindly becomes mojibake.
# Order: BOM → strict UTF-8 (ASCII is a subset — the common case) → the registry's
# legacy candidates → UTF-8-with-replace, so genuinely corrupt input still surfaces
# as U+FFFD for Gate A's ENCODING/GARBLED checks.
#
# OI-261's defect: `_LEGACY_CANDIDATES` was single-byte only and cp1251 decodes GBK
# bytes at plausibility 0.9451 (≥ the 0.85 bar) with ZERO U+FFFD — fluent-looking
# Cyrillic garbage that no gate can see. Adding gb18030 naively is worse, not better:
# gb18030 accepts nearly any even-aligned high-byte run, so a short RU string
# ("ГОСТ 34233-2017") decodes to plausible Han at plausibility 1.0.
#
# The rule that IS measured to separate them (E8 §A4; probe table in the plan):
#   1. plausibility >= _LEGACY_MIN_PLAUSIBILITY (today's bar, unchanged), AND
#   2. the decode's dominant script holds >= _ENCODING_MIN_SCRIPT_SHARE of its letters
#      and IS the script of the language that OWNS the codec, AND
#   3. that dominant script carries >= _ENCODING_MIN_DOMINANT_LETTERS letters (short
#      fragments are exactly where gb18030 false-accepts RU), AND
#   4. lid.176 reads the decode as a language written in the OWNER'S SCRIPT
#      (_SCRIPT_LABELS) at >= _ENCODING_MIN_LANG_CONFIDENCE.
# Candidates passing all four are "language-confirmed". Multi-byte confirmations beat
# single-byte ones (§A4). Inside the winning pool: if the confirmations disagree about the
# SCRIPT, the highest lid confidence wins outright; if they agree (cp1251 vs koi8-r — both
# Russian), the registry's preference order holds unless a challenger leads by
# _ENCODING_CONFIDENCE_MARGIN, which is how genuine koi8-r beats cp1251 (0.999 vs 0.624) while
# the OI-79 raw-0xAD cp1251 file still keeps cp1251 (0.97, unbeatable by 0.25).
# With NO confirmation we fall back to today's exact plausibility rule over
# ("cp1251","koi8-r","cp1252") — that fallback is what keeps RU/EN behaviour identical
# wherever lid.176 abstains.
#
# lid.176 rather than charset-normalizer/chardet as the §A4 advisor: neither is
# installed (verified 2026-09-02) or in pyproject, while fasttext-wheel + models/lid.176.bin
# already ship, are local (NFR-1), and are MEASURED decisive on every case the
# plausibility score gets wrong. The model loads lazily and ONLY on the non-UTF-8 path.

#: Fallback candidates for the no-confirmation path — today's list, byte-for-byte.
_LEGACY_CANDIDATES = ("cp1251", "koi8-r", "cp1252")
#: Minimum plausibility for a legacy decode to be trusted over UTF-8-with-replace.
_LEGACY_MIN_PLAUSIBILITY = 0.85
#: A confirmed decode must be this script-coherent (share of its letters). §A4.
_ENCODING_MIN_SCRIPT_SHARE = 0.8
#: …over at least this many letters (measured: gb18030 false-accepts RU only on short runs).
_ENCODING_MIN_DOMINANT_LETTERS = 20
#: lid.176 confidence bar — the same DEFAULT_MIN_CONFIDENCE the langdetect stage uses.
_ENCODING_MIN_LANG_CONFIDENCE = 0.5
#: A later candidate overrides the registry's preference order only by this margin. It applies
#: ONLY among candidates whose owner languages share a SCRIPT (its design case is
#: cp1251-vs-koi8-r, both Russian); across scripts the order carries no information, so the
#: highest lid confidence picks the SCRIPT GROUP outright (review M4 iii) and this margin then
#: decides inside that group (review M1).
_ENCODING_CONFIDENCE_MARGIN = 0.25

#: lid.176 labels written in each script. Confirmation is by SCRIPT FAMILY, not by the codec's
#: owner CODE (review M4 ii): an Arabic-language file stored in cp1256 must not be rejected
#: merely because the registry lists cp1256 under `fa`. Only languages a candidate codec can
#: plausibly produce need listing; anything absent simply fails to confirm, which is the
#: fail-safe direction (the pre-E8 plausibility fallback then runs).
#: `Script.LATIN` is deliberately EMPTY — cp1252 owns no language and stays a
#: plausibility-only fallback, exactly as today.
_SCRIPT_LABELS: dict[Script, frozenset[str]] = {
    Script.CYRILLIC: frozenset({"ru", "uk", "be", "bg", "sr", "mk", "kk", "ky", "tt", "mn"}),
    Script.ARABIC: frozenset({"ar", "fa", "ur", "ps", "ckb", "sd", "ug"}),
    Script.HAN: frozenset({"zh"}),
    Script.LATIN: frozenset(),
}


def _encoding_owners() -> dict[str, tuple[str, Script]]:
    """{legacy codec: (owner language code, its script)} from the registry. A codec listed
    by NO KNOWN language (cp1252, the Western fallback) is absent — it can never be
    language-confirmed, which is deliberate: it stays a plausibility-only fallback exactly
    as today, so Latin-1 French/German files behave identically to before."""
    owners: dict[str, tuple[str, Script]] = {}
    for code, language in KNOWN.items():
        for enc in language.legacy_encodings:
            owners.setdefault(enc, (code, language.script))
    return owners


_ENCODING_OWNERS = _encoding_owners()


# Typography normalization moved to the km.ingest.typography leaf module and is now
# GUARANTEED at the write_pagetext choke point (pagetext.py) — the per-parser calls below
# (404, 522, 938) are belt-and-braces and, being idempotent, harmless. `_normalize_typography`
# is kept as a back-compat re-export because tests and eml.py import this name.
# `_strip_soft_hyphens` / `_SOFT_HYPHEN_RE` are likewise re-exported (imported above) for
# existing tests that reference them through this module.
_normalize_typography = normalize_typography


def _text_plausibility(text: str) -> float:
    """Rough 0..1 score: fraction of characters that look like real text
    (letters/digits/whitespace/punctuation) rather than control codes or the
    U+FFFD replacement char. Used to reject a legacy decode that produced
    binary garbage in favour of UTF-8-with-replace (so Gate A still fires)."""
    if not text:
        return 0.0
    good = 0.0
    bad = 0.0
    for ch in text:
        if ch in "\n\r\t":
            good += 1
        elif ch == "�":
            bad += 2
        else:
            cat = unicodedata.category(ch)
            if cat[0] in ("L", "N", "P", "Z") or ch.isspace():
                good += 1
            elif cat[0] == "C":  # control / other-invisible
                bad += 2
            else:  # symbols (So/Sm/Sk) and marks — real prose is letter-dominated;
                # a legacy decode that turns high-byte garbage into box-drawing / stray
                # symbols must NOT pass as plausible (else Gate A's GARBLED quarantine is
                # silently defeated), while genuine cp1251 text (letters/space/punct) stays high.
                bad += 1
    total = good + bad
    return good / total if total else 0.0


def _confirmed_candidates(data: bytes) -> list[tuple[str, str, float]]:
    """(encoding, decoded text, lid.176 confidence) for every language-confirmed candidate,
    in the registry's preference order. See the rule in the block comment above."""
    from km.ingest.langdetect import predict_top_label  # lazy: keeps the 130 MB model off

    confirmed: list[tuple[str, str, float]] = []
    for enc in legacy_encoding_candidates():
        owner = _ENCODING_OWNERS.get(enc)
        if owner is None:
            continue  # cp1252 — fallback codec, never language-confirmed
        try:
            text = data.decode(enc)
        except UnicodeDecodeError:
            continue
        if _text_plausibility(text) < _LEGACY_MIN_PLAUSIBILITY:
            continue
        script, share = dominant_script(text)
        if script is not owner[1] or share < _ENCODING_MIN_SCRIPT_SHARE:
            continue
        letters = sum(1 for ch in text if ch.isalpha())
        if round(share * letters) < _ENCODING_MIN_DOMINANT_LETTERS:
            continue
        label, confidence = predict_top_label(text)
        if (
            label in _SCRIPT_LABELS.get(owner[1], frozenset())
            and confidence >= _ENCODING_MIN_LANG_CONFIDENCE
        ):
            confirmed.append((enc, text, confidence))
    return confirmed


def _decode_by_plausibility(data: bytes) -> tuple[str, str]:
    """The pre-OI-261 rule, verbatim: most plausible single-byte decode, ties keeping the
    higher-preference candidate; UTF-8-with-replace when nothing clears the bar."""
    best_text: str | None = None
    best_enc = ""
    best_score = 0.0
    for enc in _LEGACY_CANDIDATES:
        try:
            text = data.decode(enc)
        except UnicodeDecodeError:
            continue  # e.g. cp1251 rejects the few undefined bytes
        score = _text_plausibility(text)
        if score > best_score:
            best_score, best_text, best_enc = score, text, enc
    if best_text is not None and best_score >= _LEGACY_MIN_PLAUSIBILITY:
        return best_text, best_enc
    return data.decode("utf-8", "replace"), "utf-8-replace"


def detect_text_encoding(data: bytes) -> tuple[str, str]:
    """(decoded text, encoding name) for raw bytes of a byte-oriented text format.

    The encoding name is recorded in ``documents.meta.encoding`` (§A4) and reported by the
    corpus census, so a silent mis-decode becomes an inspectable fact (OI-29 class)."""
    if not data:
        return "", "utf-8"
    # An explicit BOM is authoritative. NOTE the UTF-16 test precedes the UTF-32 one, so a
    # UTF-32-LE BOM (ff fe 00 00) is read as UTF-16 — pre-existing behaviour, preserved
    # deliberately; changing it is out of scope for OI-261.
    if data.startswith(codecs.BOM_UTF8):
        return data[len(codecs.BOM_UTF8) :].decode("utf-8", "replace"), "utf-8-sig"
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", "replace"), "utf-16"
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return data.decode("utf-32", "replace"), "utf-32"
    # Strict UTF-8 — succeeds for ASCII and any real UTF-8 (the common case). Nothing below
    # this line runs for a UTF-8 corpus, which is what makes RU/EN behaviour identical.
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    confirmed = _confirmed_candidates(data)
    if confirmed:
        multibyte = [c for c in confirmed if is_multibyte_encoding(c[0])]
        pool = multibyte or confirmed
        # Cross-script confirmations are resolved at SCRIPT-GROUP level: registry order carries
        # no information ACROSS scripts (the margin was designed for two Russian codecs), so
        # lid.176 picks the group outright — but INSIDE the winning group the registry order +
        # margin guard still decide (review M1). Deciding outright across the whole pool
        # disabled the cp1251-vs-koi8-r guard on any RU text whose cp1256 decode happened to
        # confirm as Arabic, which all-caps Cyrillic headings routinely do.
        by_script: dict[Script, list[tuple[str, str, float]]] = {}
        for cand in pool:
            by_script.setdefault(_ENCODING_OWNERS[cand[0]][1], []).append(cand)
        group = by_script[max(by_script, key=lambda s: max(c[2] for c in by_script[s]))]
        preferred = group[0]  # registry preference order, preserved by the grouping
        leader = max(group, key=lambda c: c[2])
        pick = leader if leader[2] - preferred[2] >= _ENCODING_CONFIDENCE_MARGIN else preferred
        return pick[1], pick[0]
    return _decode_by_plausibility(data)


def decode_text_bytes(data: bytes) -> str:
    """Decode raw bytes of a byte-oriented text format to str, detecting the source
    encoding. Signature unchanged (km.evalx.walk_estimate:287,342 and parse_text/parse_code
    call it); the encoding half is available via ``detect_text_encoding``."""
    return detect_text_encoding(data)[0]


# --- Office / text formats -------------------------------------------------------


@dataclass
class _DocxCodeRun:
    """OI-1084: consecutive docx paragraphs of an authored code style (``_DOCX_CODE_STYLES``), as their raw text."""

    paragraphs: list[str] = dc_field(default_factory=list)

    def code_lines(self) -> list[str]:
        """The run as code lines: soft breaks split, each line rstripped (indentation kept), outer blank lines dropped."""
        lines = [line.rstrip() for text in self.paragraphs for line in text.split("\n")]
        while lines and not lines[-1].strip():
            lines.pop()
        while lines and not lines[0].strip():
            lines.pop(0)
        return lines

    def legacy_parts(self) -> list[str]:
        """The pre-OI-1084 bytes: one stripped block per non-empty paragraph."""
        return [t.strip() for t in self.paragraphs if t.strip()]


def _docx_document_language(parts: Sequence[str], cfg: dict) -> str:
    """The document label the LANGDETECT STAGE would store for these parts: the same join, the pagetext normalisation
    and canonical build, then ``langdetect.label_text`` with the stage's own config (pure; no DB, no write)."""
    from km.ingest.langdetect import label_text
    from km.ingest.normalize import build_canonical
    from km.ingest.pagetext import normalize_pagetext

    md = "\n\n".join(collapse_below_size_floor_blocks(list(parts)))
    # a nested tally SHADOWS the parse stage's own (typography.bidi_strip_tally): the guard's two throw-away renders
    # must not add to the document's logged bidi-strip count (REVIEW-PAGES-r3 n4)
    with bidi_strip_tally():
        pt = normalize_pagetext(PageText(page=0, source="native", markdown=md))
    canon, _spanmap, _figures = build_canonical([pt], sha256="0" * 64)
    return label_text(canon, cfg).language


def _docx_render_parts(
    items: Sequence[str | _DocxCodeRun], cfg: dict, *, sha256: str = ""
) -> list[str]:
    """Render parse_docx's items, deciding the code runs ALL OR NOTHING (OI-1084).

    A run is fenceable when ``_fence_pre_block`` accepts it (no fence-marker line; splittable under the bound).
    THE LABEL GUARD (REVIEW-PAGES-r2-opus R2-M1; the coordinator's fix (a)): the fenced render and the unfenced render
    are each labelled as the langdetect stage would label them (:func:`_docx_document_language`); when the two
    document labels differ, NOTHING is fenced. Fencing therefore never moves a document's language (no ``und`` flip,
    no wrong-language flip), for any run. Without the langdetect / languages config (a bare ``{}``) nothing is fenced:
    the guard cannot run. A labelling FAILURE (an exception from either label call) also fences nothing and logs one
    warning naming the document (REVIEW-PAGES-r3 n1; a silent fail-safe must be discoverable, OI-29): the parse never
    fails on the guard. A run not fenced is emitted as the pre-OI-1084 bytes.
    """
    unfenced: list[str] = []
    fenced: list[str] = []
    any_fence = False
    for it in items:
        if isinstance(it, _DocxCodeRun):
            old = it.legacy_parts()
            unfenced.extend(old)
            lines = it.code_lines()
            text = "\n".join(lines)
            block = _fence_pre_block(text, "") if lines else text
            if lines and block != text:
                fenced.append(block)
                any_fence = True
            else:
                fenced.extend(old)
        else:
            unfenced.append(it)
            fenced.append(it)
    if not any_fence:
        return unfenced
    if not (isinstance(cfg, dict) and "langdetect" in cfg and "languages" in cfg):
        return unfenced
    try:
        same = _docx_document_language(fenced, cfg) == _docx_document_language(unfenced, cfg)
    except Exception as exc:  # noqa: BLE001 — the guard is advisory to parse; never fail the parse on it
        logger.warning(
            "docx code-fence label guard FAILED for %s (%s: %s): no run fenced (OI-1084 fallback)",
            sha256 or "<unknown sha>",
            type(exc).__name__,
            exc,
        )
        return unfenced
    return fenced if same else unfenced


def parse_docx(
    path: Path, doc: DocInfo, derived: Path, cfg: dict, heartbeat: Callable[[], None]
) -> ParsedFile:
    import docx
    from docx.table import Table as DocxTable

    d = docx.Document(str(path))
    # A8 (design §4.1): pictures were invisible here — `iter_inner_content` yields tables
    # and paragraph text only, so every embedded image in a docx was a total, silent loss.
    # The relationship walk is keyed by the SAME enumeration this loop walks, so a picture
    # lands in paragraph order with no soffice round trip and no re-render.
    exporter = FigureExporter(doc.sha256, derived, cfg)
    by_index: dict[int, list[str]] = {}
    for key, block in docx_figures(d, exporter).blocks:
        by_index.setdefault(int(key), []).append(block)
    # OI-1084: consecutive paragraphs of an AUTHORED code style (``_DOCX_CODE_STYLES``) are one RUN. Runs are decided
    # at the end, all or nothing (:func:`_docx_render_parts`), because the label guard needs the whole document: a
    # fenced run goes through the html route's ``_fence_pre_block`` (bound, line split, fence-marker guard), so the
    # shared fence grammar carries "code does not vote" (R-122-31) to docx; otherwise the pre-OI-1084 bytes.
    items: list[str | _DocxCodeRun] = []
    run: _DocxCodeRun | None = None

    for idx, item in enumerate(d.iter_inner_content()):
        if isinstance(item, DocxTable):
            run = None
            rows = [[cell.text for cell in row.cells] for row in item.rows]
            gfm = rows_to_gfm(rows)
            if gfm:
                items.append(gfm)
            items.extend(by_index.get(idx, ()))
            continue
        style = getattr(item.style, "name", "") or ""
        # a code-styled paragraph carrying a picture keeps the ordinary path, so its figure block is never lost
        if style in _DOCX_CODE_STYLES and not by_index.get(idx):
            if run is None:
                run = _DocxCodeRun()
                items.append(run)
            run.paragraphs.append(item.text)
            continue
        run = None
        t = item.text.strip()
        m = _HEADING_RE.match(style)
        if not t:
            # An image-only paragraph carries no text: its blocks are the whole content,
            # and skipping the paragraph outright is what used to lose them.
            items.extend(by_index.get(idx, ()))
            continue
        if m:
            items.append("#" * int(m.group(1)) + " " + t)
        elif style == "Title":
            items.append("# " + t)
        else:
            items.append(t)
        items.extend(by_index.get(idx, ()))
    parts = _docx_render_parts(items, cfg, sha256=doc.sha256)
    markdown = "\n\n".join(collapse_below_size_floor_blocks(parts))
    pt = PageText(page=0, source="native", markdown=markdown, figures=exporter.figures)
    return ParsedFile([pt], [], None, None, tuple(exporter.drops), exporter.capped_figures)


def parse_pptx(
    path: Path, doc: DocInfo, derived: Path, cfg: dict, heartbeat: Callable[[], None]
) -> ParsedFile:
    from pptx import Presentation
    from pptx.shapes.autoshape import Shape as PptxShape
    from pptx.shapes.graphfrm import GraphicFrame

    # ``has_table`` is only ever True on a GraphicFrame and ``has_text_frame`` only on
    # a Shape (every other class inherits BaseShape's ``False``), so pairing each flag
    # with its isinstance test is behaviour-identical and gives the checker the class
    # that actually carries ``.table`` / ``.text_frame``.
    prs = Presentation(str(path))
    pagetexts: list[PageText] = []
    exporter = FigureExporter(doc.sha256, derived, cfg)
    for pno, slide in enumerate(prs.slides, start=1):
        title = slide.shapes.title
        parts: list[str] = []
        # A8: the picture blocks are interleaved by the SAME (top, left) sort the text
        # pass uses. A picture-and-title slide used to yield an empty markdown — the
        # ZERO-CHUNK case A8 was opened on.
        before_figs = len(exporter.figures)
        picture_blocks: dict[tuple[int, int], list[str]] = {}
        for key, block in pptx_figures(slide, pno, exporter).blocks:
            # Keyed by (top, left) — two shapes CAN share a position, so the value is a
            # list; a dict of scalars would silently drop one shape's token out of the
            # flow while its file and its PageText.figures entry still existed.
            picture_blocks.setdefault(key, []).append(block)
        # OI-427: the walk DESCENDS into groups (a GroupShape carries no text frame, so the
        # pre-OI-427 one-level loop lost every run inside one: 30 of 33 slides on
        # edge_en_who-hiap-training-module-10-slides.pptx, 243 runs / 5,561 characters). The
        # same helper keys `pptx_figures`, so a group's pictures interleave with its text
        # instead of falling to the leftover tail.
        shapes = sorted(iter_pptx_shapes(slide.shapes), key=lambda sk: sk[1])
        for shape, shape_key in shapes:
            if isinstance(shape, GraphicFrame) and shape.has_table:
                rows = [[cell.text for cell in row.cells] for row in shape.table.rows]
                gfm = rows_to_gfm(rows)
                if gfm:
                    parts.append(gfm)
            elif isinstance(shape, PptxShape) and shape.has_text_frame:
                t = shape.text_frame.text.strip()
                if not t:
                    continue
                if title is not None and shape.shape_id == title.shape_id:
                    parts.append("# " + t)
                else:
                    parts.append(t)
            parts.extend(picture_blocks.pop(shape_key, ()))
        # Anything the shape loop did not consume (a shape sorted differently by the two
        # passes) still reaches canon rather than vanishing.
        for leftover in picture_blocks.values():
            parts.extend(leftover)
        pagetexts.append(
            PageText(
                page=pno,
                source="native",
                markdown="\n\n".join(collapse_below_size_floor_blocks(parts)),
                figures=exporter.figures[before_figs:],
            )
        )
        heartbeat()
    return ParsedFile(
        pagetexts, [], len(pagetexts), None, tuple(exporter.drops), exporter.capped_figures
    )


def parse_xlsx(
    path: Path, doc: DocInfo, derived: Path, cfg: dict, heartbeat: Callable[[], None]
) -> ParsedFile:
    from openpyxl import load_workbook

    wb = load_workbook(str(path), read_only=True, data_only=True)  # values-only
    parts: list[str] = []
    try:
        for ws in wb.worksheets:
            rows = [
                ["" if v is None else str(v) for v in row] for row in ws.iter_rows(values_only=True)
            ]
            while rows and all(c == "" for c in rows[-1]):
                rows.pop()
            if not rows:
                continue
            parts.append(f"## {ws.title}\n\n{rows_to_gfm(rows)}")
            heartbeat()
    finally:
        wb.close()
    return ParsedFile([PageText(page=0, source="native", markdown="\n\n".join(parts))], [], None)


def parse_html(
    path: Path, doc: DocInfo, derived: Path, cfg: dict, heartbeat: Callable[[], None]
) -> ParsedFile:
    # Raw bytes → BeautifulSoup honours the page's declared charset
    # (<meta charset>/Content-Type/BOM); no blind UTF-8 assumption. The charset it
    # settled on comes back with the markdown (§A4 / OI-272) — same single decode.
    data = path.read_bytes()
    exporter = FigureExporter(doc.sha256, derived, cfg)
    # No local-file resolver (round-1 fold m6): on the production path this parser reads
    # the `/srv/km/raw/<xx>/<sha>.html` COPY, whose siblings are not the page's, so the
    # file-relative arm could never fire for a real document — and shipping containment
    # code that reads as a feature and cannot fire is worse than not having it. The local
    # carriers are the ones that travel INSIDE the document: `data:` URIs here, MIME parts
    # in `parse_mhtml`. Copying `<img>` siblings at intake is a v2 owner question (OI-47a).
    landmarks: list[tuple[int, int]] = []
    markdown, encoding = html_to_markdown_encoded(data, exporter, landmark_spans=landmarks)
    return ParsedFile(
        [
            PageText(
                page=0,
                source="native",
                markdown=markdown,
                figures=list(exporter.figures),
                landmark_spans=landmarks,
            )
        ],
        [],
        None,
        encoding,
        tuple(exporter.drops),
        exporter.capped_figures,
    )


def _mhtml_message(path: Path):
    """Parse an RFC 2557 archive with the stdlib. No new dependency, and it
    handles the quoted-printable/base64 part encodings Chrome emits."""
    with open(path, "rb") as f:
        return message_from_binary_file(f, policy=email_policy.default)


def mhtml_source_url(path: Path) -> str | None:
    """The saved page's original URL (Blink's ``Snapshot-Content-Location``),
    or the root html part's ``Content-Location``. Free provenance — identify
    stamps it into ``documents.meta``. None when the producer wrote neither
    (IE/Edge .mht)."""
    msg = _mhtml_message(path)
    url = msg.get("Snapshot-Content-Location")
    if url:
        return str(url).strip()
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            loc = part.get("Content-Location")
            return str(loc).strip() if loc else None
    return None


def parse_mhtml(
    path: Path, doc: DocInfo, derived: Path, cfg: dict, heartbeat: Callable[[], None]
) -> ParsedFile:
    """MHTML ("Save page as, Web Page Complete") → the html path.

    An mhtml archive is an HTML document plus its inline resources in a MIME
    envelope, so the only job here is to unwrap the root ``text/html`` part and
    hand its RAW BYTES to ``html_to_markdown`` — byte-identical treatment to
    ``parse_html``, which matters because the MIME part often declares no charset
    while the HTML itself carries a ``<meta charset>`` (rfc791.mhtml declares
    windows-1252 exactly this way). Decoding to str here would lose that.

    Non-html parts (inline images/CSS) are intentionally dropped: the
    html-to-markdown pass ``parse_mhtml`` shares with ``parse_html`` already
    turns each in-body ``<img>``'s alt/title text into a padded
    ``[[IMAGE: …]]`` marker (decorative images dropped, a remote ``src``
    recorded as provenance text) — dropping the MIME parts here loses no
    text this pass would otherwise keep, only the raster bytes, and no
    visual chunk is produced from html/mhtml either way. That visual gap
    (no visual chunk from html/mhtml) is a known limitation owned by
    OI-45/OI-47 — permanent-deferred by D-IMPL-220 ruling 4, defer lifted
    by D-IMPL-225 ruling 4 and now on the E-smoke waiver slate — not a
    limit of this function.

    The recorded charset (§A4 / OI-272) is the BODY part's — the root ``text/html``
    one, the only part that becomes canonical text; a resource part's own charset is
    never consulted because its bytes are dropped above, so no ``encoding_parts`` list
    would carry information. It is the charset the html path DECODED with, which is the
    MIME part's ``charset=`` only when the HTML declares nothing itself: the payload
    goes to ``html_to_markdown_encoded`` as raw bytes precisely so an inner
    ``<meta charset>`` outranks a wrong/absent part header (rfc791.mhtml). The part
    header is the fallback for the case bs4 makes no decision (a ``str`` payload —
    unreachable through ``decode=True``, kept as a belt-and-braces default).
    """
    msg = _mhtml_message(path)
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            data = part.get_payload(decode=True)
            if not isinstance(data, bytes):
                # decode=True yields bytes (or None for a multipart/undecodable part);
                # anything else is not a body this parser can hand to the html path.
                continue
            exporter = FigureExporter(doc.sha256, derived, cfg)
            landmarks: list[tuple[int, int]] = []
            markdown, encoding = html_to_markdown_encoded(
                data, exporter, _mhtml_part_resolver(msg), landmark_spans=landmarks
            )
            return ParsedFile(
                [
                    PageText(
                        page=0,
                        source="native",
                        markdown=markdown,
                        figures=list(exporter.figures),
                        landmark_spans=landmarks,
                    )
                ],
                [],
                None,
                encoding or part.get_content_charset(),
                tuple(exporter.drops),
                exporter.capped_figures,
            )
    raise MhtmlNoHtmlPartError(f"mhtml archive has no text/html part (doc {doc.doc_id})")


def _mhtml_part_resolver(msg: Any) -> Callable[[str], bytes | None]:
    """An mhtml archive's inline resources, by ``Content-Location`` / ``Content-ID``.

    OI-47a's local half: the bytes are already IN the archive, so recovering them fetches
    nothing. Built once per document (the walk is cheap next to the parse) and keyed both
    ways because Chrome writes ``Content-Location`` URLs while an ``<img src="cid:…">``
    names the ``Content-ID``.
    """
    parts: dict[str, bytes] = {}
    for part in msg.walk():
        if part.get_content_maintype() != "image":
            continue
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes):
            continue
        for header in ("Content-Location", "Content-ID"):
            value = part.get(header)
            if not value:
                continue
            key = str(value).strip().strip("<>")
            parts[key] = payload
            parts.setdefault(f"cid:{key}", payload)

    def resolve(src: str) -> bytes | None:
        return parts.get(src.strip()) or parts.get(src.strip().strip("<>"))

    return resolve


def parse_image(
    path: Path, doc: DocInfo, derived: Path, cfg: dict, heartbeat: Callable[[], None]
) -> ParsedFile:
    """A scanned page image (png/jpg/jpeg) — the 1-page case of the fully-scanned-PDF shape.

    Returning ``([], [1], 1)`` reuses the existing OCR path wholesale: no native
    PageText means parse skips Gate A (which would otherwise fire PARSE_COVERAGE
    'empty_document' and kill the OCR flow), the ocr stage transcribes page 1,
    and the doc-scope Gate A re-check runs at OCR completion.

    Three details are load-bearing:
    * ``page_count=1``, never None — None makes ``_normalize_ready`` treat the
      document as ungated, silently defeating the OCR completeness guard.
    * a PNG that already fits is copied VERBATIM. The image is already a page
      render; round-tripping it through ``get_pixmap(dpi=…)`` upscales (a
      1422x1840pt / 3.7 MB scan re-renders to 3950x5111 / 9.5 MB) for no gain.
      JPEG and oversized images ARE re-encoded — the ocr stage reads ``<NNNN>.png``,
      and ``parse_pdf``'s dpi cap does not apply here while km-ocr has image limits.
    * the size decision is made in PIXELS, the scale in POINTS. ``page.rect`` is a
      *point* box derived from the image's DPI metadata, so it is NOT the pixel
      size: the corpus's 96-dpi scans report 1600x2210 pt while carrying
      2134x2947 px. Comparing the rect against a pixel cap silently under-triggers.
      Rendering is ``output_px = rect_pt * scale``, hence the two different bases.
    """
    dest = Path(derived) / "pages" / doc.sha256 / "0001.png"
    data = path.read_bytes()
    native = fitz.Pixmap(str(path))  # native pixels, whatever the DPI metadata says
    native_max = max(native.width, native.height)
    is_png = data.startswith(PNG_MAGIC)
    if not is_png or native_max > PNG_MAX_EDGE_PX:
        # Cap oversized images; re-encode an in-bounds JPEG at its native size. The render
        # (points-based scale, png-safe colorspace) is the shared km.ingest.figures helper.
        data = image_png_at_edge(path, min(native_max, PNG_MAX_EDGE_PX))
    atomic_write_bytes(dest, data)
    heartbeat()
    return ParsedFile([], [1], 1)


def parse_text(
    path: Path, doc: DocInfo, derived: Path, cfg: dict, heartbeat: Callable[[], None]
) -> ParsedFile:
    # Verbatim (TXT and MD). Source-charset detection first (cp1251/koi8-r RU
    # files are common); only genuine mojibake surfaces as U+FFFD, which is
    # exactly what Gate A's ENCODING/GARBLED checks count.
    text, encoding = detect_text_encoding(path.read_bytes())
    body = _normalize_typography(text)
    return ParsedFile([PageText(page=0, source="native", markdown=body)], [], None, encoding)


def parse_code(
    path: Path, doc: DocInfo, derived: Path, cfg: dict, heartbeat: Callable[[], None]
) -> ParsedFile:
    body, encoding = detect_text_encoding(path.read_bytes())
    if not body.endswith("\n"):
        body += "\n"
    markdown = f"```{doc.ext.lower()}\n{body}```"
    return ParsedFile([PageText(page=0, source="native", markdown=markdown)], [], None, encoding)


PARSERS: dict[str, Callable[..., ParsedFile]] = {
    "pdf": parse_pdf,
    "docx": parse_docx,
    "pptx": parse_pptx,
    "xlsx": parse_xlsx,
    "html": parse_html,
    "mhtml": parse_mhtml,
    "image": parse_image,
    "text": parse_text,
    "code": parse_code,
}


# --- format routing --------------------------------------------------------------


# identify's magic-byte sniff (sniff_format) → the extension parse should route
# by, so magic wins over a lying extension (PDF-as-.txt, rfc822-as-.txt).
# every format of identify.LEGACY_TARGETS is omitted — a converted document always carries a converted_path
# that takes precedence; 'code' is omitted — magic never reroutes TO code, and
# the real code extension routes it anyway.
_SNIFF_TO_EXT = {
    "pdf": "pdf",
    "docx": "docx",
    "pptx": "pptx",
    "xlsx": "xlsx",
    "html": "html",
    "mhtml": "mhtml",
    "png": "png",
    "jpg": "jpg",
    "txt": "txt",
    "md": "md",
    "eml": "eml",
}


def effective_ext(ext: str, meta: dict) -> str:
    """The extension the pipeline should BELIEVE, by the pinned precedence:
    ``meta.converted_path`` (a document converted through LibreOffice) > identify's magic-byte sniff
    (``meta.identified_format``) > the raw extension. Split out of
    :func:`normalize_format` so a consumer that needs the *format* rather than the
    parser key (the chunk stage's `.txt`-vs-`.md` question, OI-272) cannot drift
    from that precedence."""
    converted = meta.get("converted_path")
    if converted:
        return Path(converted).suffix.lstrip(".").lower()
    sniffed = str(meta.get("identified_format") or "")
    return (_SNIFF_TO_EXT.get(sniffed, "") or ext).lower()


def is_plain_text_source(ext: str, meta: dict) -> bool:
    """True when the document's markdown is VERBATIM plain text — a `.txt`, where a
    `# ` line is a shell prompt or a config comment, not an ATX heading (OI-272).
    False for `.md` (real Markdown) and for every parser-generated markdown."""
    return effective_ext(ext, meta) == "txt"


def normalize_format(doc: DocInfo, cfg: dict) -> str:
    """Normalized parser key from identify's converted_path / sniffed format /
    ext. Precedence: converted_path (the actual file parse reads for legacy
    Office) > identify's magic-byte sniff (``meta.identified_format`` — so a
    PDF-as-.txt or rfc822-as-.txt is not mis-parsed as text) > raw extension.
    'eml' is a read-only branch (the body PageText was written at identify time,
    review P-9)."""
    ext = effective_ext(doc.ext, doc.meta)
    if ext == "pdf":
        return "pdf"
    if ext == "docx":
        return "docx"
    if ext == "pptx":
        return "pptx"
    if ext == "xlsx":
        return "xlsx"
    if ext in ("html", "htm"):
        return "html"
    if ext in ("mhtml", "mht"):
        return "mhtml"
    if ext in ("png", "jpg", "jpeg"):
        return "image"
    if ext in ("txt", "md"):
        return "text"
    if ext == "eml":
        return "eml"
    code_exts = set(cfg.get("intake", {}).get("code_extensions", DEFAULT_CODE_EXTENSIONS))
    if ext in code_exts:
        return "code"
    raise UnsupportedFormatError(f"no parser for extension {ext!r} (doc {doc.doc_id})")


def _source_path(doc: DocInfo, ctx: StageContext) -> Path:
    converted = doc.meta.get("converted_path")
    if converted:
        p = Path(converted)
        if p.is_absolute():
            return p
        if p.parts and p.parts[0] == "derived":
            p = Path(*p.parts[1:])
        return Path(ctx.derived_dir) / p
    return Path(ctx.raw_dir) / doc.sha256[:2] / f"{doc.sha256}.{doc.ext}"


def parse_document(
    doc: DocInfo,
    ctx: StageContext,
    *,
    begin: Callable[[Sequence[int]], None] = lambda _ocr_pages: None,
    publish: Publish = nullcontext,
) -> ParsePrep:
    """Prepare-side work: parse (or, for EML, read) PageTexts, write artifacts,
    run Gate A over the native pages (coverage/encoding/garbled — M13).

    ``begin`` is called with the OCR pages before the first page file, ``publish`` wraps each file's write: the stage's
    pass-and-claim check (``km.ingest.read_pass``); a direct call has neither."""
    cfg = ctx.config.toml
    # Plan pcov (R-120-3 / R-122-10): read + validate the region-hold lever at STAGE START, before any
    # parse work — a misconfigured lever fails every document loudly, not only the mixed ones.
    region = region_lever(cfg)
    structural = pptx_structural_lever(cfg)  # R-120-3 (c), same stage-start validation
    # W1-6 / OI-1131 [pdf_paragraphs]: the same stage-start validation of the WHOLE table, the lever and lane
    # s147-pj1lang's exclude_languages (whatever the lever's value); parse_pdf reads the values
    pj.join_settings(cfg)
    digit_map.digit_map_lever(cfg)  # OI-1230 [pdf_text]: the same; open_pdf reads the value
    derived = Path(ctx.derived_dir)
    fmt = normalize_format(doc, cfg)
    if fmt == "eml":
        # Task 13 wrote the body PageText during identify — read, never re-parse (P-9).
        # Its charset was likewise decided (and recorded into documents.meta.encoding) at
        # identify time, from the MIME body part; leaving None here is what keeps parse's
        # commit from overwriting that with a null.
        pagetexts = read_pagetexts(derived, doc.sha256)
        ocr_pages: list[int] = []
        page_count: int | None = None
        encoding: str | None = None
        drops: list[DroppedGraphic] = []
        text_layer: dict | None = None
        pdf_paragraphs: dict | None = None
        digit_stamp: dict | None = None
        letter_damage: dict | None = None
        margin_lines: dict | None = None
    else:
        source_path = _source_path(doc, ctx)
        # §A4 / OI-272: the charset comes back FROM the parser that decoded the bytes —
        # every text-bearing format (text, code, html, mhtml), not just text/code, and
        # without a second decode of the same file. None for the container formats
        # (pdf/docx/pptx/xlsx/image), which have no byte-level charset decision.
        # Read by ATTRIBUTE, not by unpacking: `ParsedFile` gained a 5th field (A8's
        # `drops`) and an N-value unpack here is exactly how a defaulted field turns into
        # a ValueError at the one call site that matters.
        #
        # OI-851 hunk H4: the parser call and both choke-point passes run inside ONE tally of the
        # bidi controls typography deletes (Rule S), so the strip is discoverable on NATIVE
        # pages, which persist no typography counter. Only a deletion counts, so a control that
        # passes the per-part normaliser and then the two choke-point passes is counted once.
        with bidi_strip_tally() as bidi_tally:
            parsed = PARSERS[fmt](source_path, doc, derived, cfg, ctx.heartbeat)
            pagetexts, ocr_pages, page_count, encoding = (
                parsed.pagetexts,
                parsed.ocr_pages,
                parsed.page_count,
                parsed.encoding,
            )
            drops = list(parsed.drops)
            text_layer = parsed.text_layer  # the PDF parser's per-page readings; None elsewhere
            pdf_paragraphs = parsed.pdf_paragraphs  # W1-6: rule pj1's stamp; None unless it ran
            digit_stamp = parsed.digit_map  # OI-1230: the digit-map check's stamp
            margin_lines = parsed.margin_lines
            letter_damage = parsed.letter_damage  # OI-1284: the PDF parser's per-page readings
            # Apply the typography choke point HERE too (not only inside write_pagetext) so
            # Gate A below scores exactly the bytes that are stored — otherwise its
            # char/garbled ratios diverge from the persisted document (OI-70). Idempotent +
            # identity-fast.
            pagetexts = [normalize_pagetext(pt) for pt in pagetexts]
            begin(ocr_pages)
            for pt in pagetexts:
                with publish():
                    write_pagetext(derived, doc.sha256, pt)
        # UNCONDITIONAL (a clean document logs 0), in the shape of the OCR stage's line: the walk
        # journal then distinguishes "measured clean" from "a stale worker never ran this code".
        # The EML branch above logs nothing here: its body was normalised - and its line written -
        # by the identify stage.
        logger.info("parse doc=%s typography: bidi_ctl=%d", doc.sha256, bidi_tally.stripped)
    if not pagetexts and ocr_pages:
        # Fully-scanned document: every page is OCR-routed, so Gate A has nothing
        # native to check — P-10 excludes OCR-routed pages from numerator AND
        # denominator (gate_a([]) would fire PARSE_COVERAGE 'empty_document' and
        # kill the primary OCR flow — reconciliation T7-1). The full-set Gate A
        # re-check runs at OCR completion (Task 8).
        outcomes: list[GateOutcome] = []
    else:
        outcomes = list(
            gate_a([pt.model_dump(mode="json") for pt in pagetexts], cfg.get("gates_ingest", {}))
        )
    encoding_degraded: dict | None = None
    # review r3 m2: skipped when gate_a already holds the document at doc scope (ENCODING,
    # GARBLED, PARSE_COVERAGE): its quarantine_code then stays what base records.
    if fmt == "eml" and pagetexts and not any(o.pages is None and not o.passed for o in outcomes):
        # OI-917 (owner R-142-292): mojibake that decodes with zero U+FFFD passes gate_a's
        # ENCODING and GARBLED checks; an e-mail body the identify-time repair could not make
        # whole is quarantined here instead of becoming claim-eligible silently. Skipped when
        # gate_a already holds the document at doc scope (see above).
        eml_reading = gate_eml_mojibake([pt.model_dump(mode="json") for pt in pagetexts], doc.meta)
        if eml_reading.outcome is not None:
            outcomes.append(eml_reading.outcome)
        encoding_degraded = eml_reading.degraded
    if fmt != "pdf" and pagetexts:
        # TC-FA-7 (Farsi DESIGN §2.1.2): a non-PDF format has no per-page OCR route, so
        # reversed-order Arabic-script text quarantines the DOCUMENT (FA_REVERSED_TEXT). A PDF
        # is never judged here — its reversed pages already took the OCR route in `parse_pdf`.
        reversed_text, text_layer = gate_text_layer(
            [pt.model_dump(mode="json") for pt in pagetexts], active_set=active_languages(cfg)
        )
        if reversed_text is not None:
            outcomes.append(reversed_text)
    if fmt != "pdf" and (odd := sum(foreign_letters(pt.markdown) for pt in pagetexts)):
        letter_damage = {"scope": "document", "foreign_letters": odd}  # OI-1284: a count, no act
    if region.enabled and ocr_pages:
        # Plan pcov MAJOR-1 (Fable r1): a MIXED document's native-only coverage reading is a PARTIAL
        # population — its trigger and its good-page floor would be computed before any OCR page
        # exists, and a region row written here could never be retracted (apply_quarantine only
        # inserts). So parse emits NO coverage-family outcome while OCR pages are pending; the
        # complete set is judged at the two ruled sites (the OCR commit, the figure re-take).
        # ENCODING / GARBLED are untouched; a native-only document keeps today's rule and stop.
        outcomes = [o for o in outcomes if not (o.pages is None and o.code == COVERAGE_CODE)]
    coverage_structural: dict | None = None
    file_title = _read_file_title(doc, ctx, pagetexts, encoding)
    if structural.enabled and fmt == "pptx":
        coverage = [o for o in outcomes if o.pages is None and o.code == COVERAGE_CODE]
        if coverage:
            # R-120-3 (c): a deck whose chars-per-page verdict failed is judged on the READ instead —
            # every slide's run letters recalled in its stored read (the bytes just written above).
            complete, coverage_structural = structural_verdict(
                slide_runs(_source_path(doc, ctx)),
                {pt.page: pt.markdown for pt in pagetexts},
                structural,
            )
            if complete:
                outcomes = [o for o in outcomes if o not in coverage]
    return ParsePrep(
        page_count=page_count,
        ocr_pages=sorted(ocr_pages),
        outcomes=outcomes,
        encoding=encoding,
        drops=drops,
        figure_pages=sorted({pt.page for pt in pagetexts if pt.figures and pt.page >= 1}),
        has_figures=any(pt.figures for pt in pagetexts),
        coverage_structural=coverage_structural,
        text_layer=text_layer,
        encoding_degraded=encoding_degraded,
        file_title=file_title,
        pdf_paragraphs=pdf_paragraphs,
        digit_map=digit_stamp,
        letter_damage=letter_damage,
        margin_lines=margin_lines,
    )


def _read_file_title(
    doc: DocInfo, ctx: StageContext, pagetexts: Sequence[PageText], encoding: str | None = None
) -> Any:
    """W11-5: the file's own title field (km.titles.file_title.read_file_title; NEVER raises). The parsed file for
    pdf / html / Office (legacy Office through its converted OOXML), the RAW original for OpenDocument / RTF, the
    parsed text for md / txt; e-mail reads nothing (its subject is stored at identify) and retracts any old key.
    ``encoding`` is the charset this parse decoded an html / mhtml body with (REVIEW-TITLES-code M2: the title follows
    it). Imported lazily: km.titles reaches km.ingest.eml, which imports this module."""
    from km.titles.file_title import read_file_title
    from km.titles.levers import format_of

    try:
        title_format = format_of(doc.ext, doc.meta)
        source_path = _source_path(doc, ctx)
        raw_path = Path(ctx.raw_dir) / doc.sha256[:2] / f"{doc.sha256}.{doc.ext}"
        markdown = [pt.markdown for pt in pagetexts if pt.page == 0][:1]
    except Exception as exc:  # noqa: BLE001 — a title must never fail a parse (DESIGN-TITLES s5, R2)
        from km.titles.file_title import FileTitleReading

        return FileTitleReading(meta_value=None, error=type(exc).__name__)
    return read_file_title(
        title_format,
        source_path=source_path,
        raw_path=raw_path,
        markdown=markdown,
        html_encoding=encoding if title_format == "html" else None,
    )


def _load_doc(doc_id: uuid.UUID) -> DocInfo:
    """Short-connection documents-row read (prepare phase; no writes)."""
    from km.common.db import get_engine

    with get_engine().connect() as conn:
        row = (
            conn.execute(
                sqltext(
                    "SELECT sha256, ext, source_type, meta, filename"
                    " FROM km.documents WHERE doc_id = :d"
                ),
                {"d": doc_id},
            )
            .mappings()
            .one()
        )
    return DocInfo(
        doc_id=doc_id,
        sha256=row["sha256"],
        ext=row["ext"],
        source_type=str(row["source_type"]),
        meta=dict(row["meta"] or {}),
        filename=row["filename"],
    )


def _require_doc_id(job: Job) -> uuid.UUID:
    """`Job.doc_id` is Optional because doc-less stages exist (cluster, advisory_sweep).

    `parse` is doc-scoped on every enqueue path, so a null here is a corrupt job row, not a
    supported shape — fail loud with the job identity rather than letting it surface as an
    opaque `NoResultFound` from the documents lookup (or a silent 0-row page_count UPDATE).
    """
    if job.doc_id is None:
        raise ValueError(f"parse job {job.job_id} has no doc_id (parse is a doc-scoped stage)")
    return job.doc_id


@register("parse")
class ParseHandler:
    """Two-phase stage handler for `parse` (pinned StageHandler contract)."""

    def session_metrics(self, conn: Connection, job: Job, prep: ParsePrep) -> list:
        """OI-605: this stage's ingestion-session metrics (run_job writes them in the stage txn)."""
        from km.orchestrator import session_metrics as _sm

        return _sm.parse_metrics(prep)

    def prepare(self, job: Job, ctx: StageContext) -> ParsePrep:
        doc = _load_doc(_require_doc_id(job))
        try:
            return parse_document(
                doc, ctx, begin=functools.partial(begin_pass, job), publish=publisher(job)
            )
        except PassSupersededError as e:
            logger.warning("parse %s: %s", doc.sha256, e)
            return ParsePrep(
                page_count=None, ocr_pages=[], outcomes=[]
            )  # the commit refuses it too

    def commit(self, conn: Connection, job: Job, ctx: StageContext, prep: ParsePrep) -> StageResult:
        doc_id = _require_doc_id(job)
        if not may_write(conn, job):
            return StageResult()  # a later pass has begun: this one records and queues nothing
        conn.execute(
            sqltext("UPDATE km.documents SET page_count = :pc WHERE doc_id = :d"),
            {"pc": prep.page_count, "d": doc_id},
        )
        if prep.encoding is not None:
            conn.execute(
                sqltext(
                    "UPDATE km.documents SET meta = meta || CAST(:m AS jsonb) WHERE doc_id = :d"
                ),
                {"m": json.dumps({"encoding": prep.encoding}), "d": doc_id},
            )
        # W11-5 (owner R-147-10 A; DESIGN-TITLES r3.1 s5): the file's own title, merged into (or retracted from)
        # documents.meta.file_title as its OWN UPDATE inside a SAVEPOINT; a failure writes a constant-valued marker
        # and an ingest.title_degraded row and never fails this stage (km.titles.pick.write_file_title).
        from km.titles.pick import write_file_title

        write_file_title(conn, doc_id, prep.file_title)
        # A8 (design §3), all four carriers in ONE transaction with the document's other
        # rows: the uncapped meta array + the stored int the census reads, the capped
        # per-graphic audit rows (+ the summary row past the cap), and the throttled
        # per-document ledger event. The canonical marker is already in the PageText
        # artifacts written in prepare.
        #
        # The merge runs even when this parse dropped NOTHING (fold m2): it is the
        # idempotent carrier, and an empty list is how a re-parse that now recovers every
        # graphic RETRACTS the previous run's entries. Guarding it left a stale array and
        # a stale `graphics_dropped_n` — the number the census reads. The audit rows and
        # the ledger event are EVENTS and stay guarded: nothing happened, nothing to log.
        merge_graphics_dropped(conn, doc_id, prep.drops, "parse")
        # TC-FA-7: the text-layer reading (pages routed to OCR, report-only pages; a non-PDF
        # document's verdict). Written only when there IS one; otherwise the key an earlier
        # parse left is retracted — and that statement touches no row that lacks the key, so a
        # document with no Arabic-script finding keeps its meta byte for byte.
        if prep.text_layer is not None:
            conn.execute(
                sqltext(
                    "UPDATE km.documents SET meta = meta || CAST(:m AS jsonb) WHERE doc_id = :d"
                ),
                {"m": json.dumps({"text_layer": prep.text_layer}), "d": doc_id},
            )
        else:
            conn.execute(
                sqltext(
                    "UPDATE km.documents SET meta = meta - 'text_layer'"
                    " WHERE doc_id = :d AND jsonb_exists(meta, 'text_layer')"
                ),
                {"d": doc_id},
            )
        # W1-6 / OI-1131 (DESIGN-W16 r1 2.7): which rule made a PDF's canon. Written when rule pj1 ran (the lever on and
        # a native page), retracted otherwise — the text_layer discipline: the retraction touches only a row that
        # carries the key. A held fix leaves a mixed store; this key is how a later reading tells the two apart.
        if prep.pdf_paragraphs is not None:
            conn.execute(
                sqltext(
                    "UPDATE km.documents SET meta = meta || CAST(:m AS jsonb) WHERE doc_id = :d"
                ),
                {"m": json.dumps({"pdf_paragraphs": prep.pdf_paragraphs}), "d": doc_id},
            )
        else:
            conn.execute(
                sqltext(
                    "UPDATE km.documents SET meta = meta - 'pdf_paragraphs'"
                    " WHERE doc_id = :d AND jsonb_exists(meta, 'pdf_paragraphs')"
                ),
                {"d": doc_id},
            )
        # OI-1274: the OCR-page record belongs to the parse that routed pages to OCR. A re-parse starts without it and
        # the OCR commit writes the new one: a count left by an earlier scan would refuse a now all-native document.
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta - 'ocr_conf_census'"
                " WHERE doc_id = :d AND jsonb_exists(meta, 'ocr_conf_census')"
            ),
            {"d": doc_id},
        )
        # OI-1230: the digit-map stamp, by the same discipline
        if prep.digit_map is not None:
            conn.execute(
                sqltext(
                    "UPDATE km.documents SET meta = meta || CAST(:m AS jsonb) WHERE doc_id = :d"
                ),
                {"m": json.dumps({"digit_map": prep.digit_map}), "d": doc_id},
            )
        else:
            conn.execute(
                sqltext(
                    "UPDATE km.documents SET meta = meta - 'digit_map'"
                    " WHERE doc_id = :d AND jsonb_exists(meta, 'digit_map')"
                ),
                {"d": doc_id},
            )
        record_letter_damage(conn, doc_id, prep.letter_damage)  # OI-1284
        record_margin_lines(conn, doc_id, prep.margin_lines)  # D-3012
        record_pass(conn, job, prep.ocr_pages)
        if prep.coverage_structural is not None:
            record_coverage_structural(conn, doc_id, prep.coverage_structural)
        if prep.drops:
            record_drops(conn, doc_id, prep.drops, ctx.config.toml, "parse")
        failed, deferred = split_deferred_coverage(
            [o for o in prep.outcomes if not o.passed], prep.figure_pages
        )
        # OI-917 / D-491: the isolated-C1 degradation of an e-mail body — written, kept or
        # retracted by THIS parse's reading; never alongside a doc-scope quarantine.
        sync_encoding_residue_region(
            conn,
            doc_id,
            None if any(o.pages is None for o in failed) else prep.encoding_degraded,
        )
        # OI-1230: native pages whose wrong digits could not be repaired; never beside a doc-scope quarantine
        digits = prep.digit_map or {}
        sync_digit_map_region(
            conn,
            doc_id,
            [] if any(o.pages is None for o in failed) else digits.get("refused_pages", []),
            {"refusals": digits.get("refusals")},
        )
        record_digit_map_events(conn, doc_id, prep.digit_map)
        # S75 seam 2 (OI-307), review round 1 M2: this stage has just EVALUATED the
        # complete decision, so any flag an earlier run (or the other deferring stage) left
        # is stale by construction — a re-parse that now passes, or a mixed document whose
        # native-only pass deferred and whose complete set then passed, must not leave
        # `figure` acting on a decision that has already been taken. Clear FIRST, then record
        # what THIS run decided: clear -> defer -> apply, all in the stage transaction.
        clear_deferred_quarantine(conn, doc_id)
        if deferred is not None:
            # A picture-only page's markdown is a `[[FIGURE …]]` token and nothing else HERE —
            # its text arrives one stage later, from `figure`. Hold the coverage decision
            # (recorded + audited) rather than quarantining the document before the recovery
            # has been attempted. `figure` re-takes it over the transcribed pages, with the
            # same code, the same detail shape and the same `apply_quarantine` call, and
            # clears the flag whichever way it lands.
            defer_quarantine(conn, doc_id, deferred, "parse")
        if failed:
            for outcome in failed:
                apply_quarantine(conn, doc_id, outcome)
            # apply_quarantine's doc-scope UPDATE is last-write-wins on
            # documents.quarantine_code — jobs.reason_code must record the SAME
            # code for a consistent audit trail (reconciliation T7-5; every
            # outcome is individually audit-logged by apply_quarantine).
            doc_scope = [o for o in failed if o.pages is None]
            return StageResult(reason_code=(doc_scope[-1] if doc_scope else failed[-1]).code)
        if prep.ocr_pages:
            # OI-34 / OI-32: split the OCR pages into ≤DEDUPE_BATCH_CAP-page `ocr` jobs so
            # a >294-page scan can't overflow the jobs_dedupe_uniq btree tuple (a single
            # {"pages": [...]} payload would, aborting this parse txn on INSERT). Safe now
            # that ocr.py gates the `normalize` enqueue on count(pagetexts) >= page_count:
            # each ocr batch runs (possibly concurrently) and only the batch that completes
            # the page set routes normalize — an early batch never fires it over a partial
            # set → no silently truncated canonical text (invariant #1). A ≤cap set still
            # produces exactly ONE job whose payload is byte-identical to the un-batched form.
            return StageResult(
                next_jobs=[
                    NextJob(stage="ocr", doc_id=doc_id, payload={"pages": batch})
                    for batch in batched_list(sorted(prep.ocr_pages), DEDUPE_BATCH_CAP)
                ]
            )
        # A8 / L2: parse hands off to `figure`, which enqueues `normalize` (design §4.2).
        # OI-664 (R-122-43): a document with ZERO figures and no deferred-coverage record
        # has no figure-stage work (transcriptions / the deferred re-take) — skip the
        # `figure` hop and route straight to normalize.
        from km.ingest.figure_stage import doc_needs_figure_stage

        next_stage = (
            "figure"
            if doc_needs_figure_stage(
                has_figures=prep.has_figures,
                coverage_deferred=deferred is not None,
            )
            else "normalize"
        )
        return StageResult(next_jobs=[NextJob(stage=next_stage, doc_id=doc_id)])
