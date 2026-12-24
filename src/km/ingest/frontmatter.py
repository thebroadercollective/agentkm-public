"""Front-matter / TOC detection — pure, deterministic, precision-first (OI-76).

Design: docs/plans/2026-07-19-oi76-frontmatter-eligibility.md §Detection.

Returns CANONICAL-text ``[start, end)`` spans that should be marked
extraction-INELIGIBLE (the chunk stage suppresses claim extraction over chunks
fully inside one — see km.ingest.chunk._fully_frontmatter). Front-matter chunks
stay ``retrievable=true``; only claim extraction is suppressed.

GOVERNING PRINCIPLE (Fable-5 review verdict, invariant 4): recall loss —
suppressing real content — is strictly WORSE than the 14% front-matter inflation.
Every rule is section/block-scoped and verified against the real review docs
(RFC 8446, ГОСТ Р 70177-2022). When nothing matches, we SUPPRESS NOTHING. The
originally-proposed GOST page-range body-start anchor and the HTML leading-region
prose rule are DELIBERATELY DROPPED (they were refuted on the actual documents).

Detection branches on HEADING-AVAILABILITY, not on format name (Fable
correction): HTML/DOCX and OCR'd PDFs emit ``#`` headings; born-digital PDF and
TXT/RFC do not. Marker/TOC-title lists live in ``km.toml
[extraction.frontmatter]`` (admin-editable, mirrored to the ``config`` table);
a ``rule_version`` in the per-doc rollup makes a re-ingest diff attributable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from km.common.spanmap import SpanMap
from km.ingest.mdstruct import scan_markdown
from km.ingest.pagetext import PageText

# Real section header at column 0: "1.  Introduction" / "1 Область применения".
_SECTION_RE = re.compile(r"^\d+[.\s]\s*\w")
# A TOC entry (dot leaders + trailing page number) — never a real section header.
_DOTLEADER_RE = re.compile(r"\.{2,}\s*\d+\s*$")
# RFC running furniture that occurs INSIDE the multi-page TOC (must not end it early).
_RFC_FOOTER_RE = re.compile(r"^\S.*\[Page \d+\]\s*$")
_RFC_HEADER_RE = re.compile(r"^RFC \d+ .*\d{4}\s*$")
# Born-digital-PDF page furniture that precedes the real first content line and hides a
# standalone TOC title (real GOST-70177 pages open with BOTH): a figure placeholder
# (parse.py emits ``[[FIGURE …]]``) and a per-page GOST running header (``ГОСТ Р … 2022``).
_FIGURE_RE = re.compile(r"^\s*\[\[FIGURE\b")
# A8 (OI-252): the same furniture treatment for a DROP marker. Leading drop markers must
# not consume the four-content-line TOC budget — a picture-only cover page can now open
# with several of them where before it opened with nothing at all. Its own pattern
# because `_FIGURE_RE`'s `\b` does NOT match `[[GRAPHIC-DROPPED` (that mismatch is why
# the token is spelled GRAPHIC; see km.ingest.figures).
_GRAPHIC_DROPPED_RE = re.compile(r"^\s*\[\[GRAPHIC-DROPPED\b")
_PDF_RUNNING_HEADER_RE = re.compile(r"^\s*ГОСТ\b.*\d{4}\s*$")
# How many real (non-furniture) content lines to inspect for a standalone TOC title.
_TOC_PAGE_CONTENT_LINES = 4

# Detector labels recorded in the per-doc rollup (documents.meta.frontmatter).
HEADER = "header"
TOC = "toc"
TITLE_PAGE = "title_page"

_HEADING_FORMATS = {"html", "mhtml", "docx"}
_PDF_LIKE = {"pdf", "image"}

# The detector branches on a FORMAT vocabulary — the token set below. This is NOT the
# ``documents.source_type`` content-class enum (standard|contract|techdoc|…): passing that
# enum here is the OI-76 wiring bug (a born-digital ``standard`` PDF is source_type
# 'standard', never 'pdf', so no branch would ever fire). The real format token lives in
# ``documents.meta.identified_format`` (set by identify — km.ingest.identify.sniff_format).
_DETECTOR_TOKENS = {"pdf", "image", "html", "mhtml", "docx", "text"}
# Translate identify's vocabulary (pdf|doc|xls|ppt|docx|pptx|xlsx|eml|mhtml|html|txt|md|
# code|png|jpg, and the converted formats odt|ods|odp|ott|ots|otp|fodt|fods|fodp|rtf|pages|
# numbers|key) — plus a few raw-extension synonyms used only on the ext-fallback path —
# into the detector token set. Anything not resolving into _DETECTOR_TOKENS FAILS OPEN to
# "" (no branch fires → no suppression); OI-76's governing rule is that recall loss is
# worse than inflation, so an unknown format must never guess into a suppressing branch.
_FORMAT_ALIASES = {
    "txt": "text",
    # OI-82: aliased 2026-08-01, when the run corpus first carried .md rows (71 of 500 —
    # all bucket-D W2 gold). Markdown prose takes the same text branch as txt; leaving it
    # fail-open split the gold corpus (14 suppressed .txt rows vs 71 unsuppressed .md).
    "md": "text",
    "png": "image",
    "jpg": "image",
    "jpeg": "image",
    "tiff": "image",
    "tif": "image",
    "doc": "docx",  # legacy binary Office → converted to OOXML → heading-bearing markdown
    # the other text-document formats that take the same conversion route (identify.LEGACY_TARGETS → docx)
    "odt": "docx",
    "ott": "docx",
    "fodt": "docx",
    "rtf": "docx",
    "pages": "docx",
    "htm": "html",  # ext-fallback synonym (identify already emits "html")
    "mht": "mhtml",  # ext-fallback synonym (identify already emits "mhtml")
}


def _format_for_frontmatter(identified_format: str, ext: str) -> str:
    """Map a doc's real FORMAT token onto the front-matter detector's token set
    ``{pdf, image, html, mhtml, docx, text}``.

    Prefers ``documents.meta.identified_format`` (identify's magic-byte sniff);
    falls back to the raw file ``ext`` only when identified_format is missing.
    Unrecognized/empty ⇒ ``""`` (fail-open: detect_frontmatter then fires no branch
    and suppresses nothing). NEVER pass ``documents.source_type`` here — that is the
    content-class enum, not a format (OI-76 wiring bug)."""
    tok = (identified_format or "").strip().lower() or (ext or "").strip().lower()
    tok = _FORMAT_ALIASES.get(tok, tok)
    return tok if tok in _DETECTOR_TOKENS else ""


@dataclass(frozen=True)
class DetectResult:
    """Detection output: canonical spans + which rules fired (for the rollup)."""

    spans: list[tuple[int, int]]
    detectors: list[str]


def _cfg_list(cfg: dict, key: str) -> list[str]:
    val = cfg.get(key) if isinstance(cfg, dict) else None
    return [str(x) for x in val] if isinstance(val, list) else []


def _line_offsets(text: str) -> list[tuple[int, int, str]]:
    """(start, end-excl-newline, content) per line — matches mdstruct's convention."""
    out: list[tuple[int, int, str]] = []
    pos = 0
    for raw in text.splitlines(keepends=True):
        content = raw.rstrip("\n").rstrip("\r")
        out.append((pos, pos + len(content), content))
        pos += len(raw)
    return out


def _compact(s: str) -> str:
    """Whitespace-stripped, case-folded — tolerates letter-spacing / block shuffle
    (PyMuPDF splits ``Н А Ц И О Н А Л Ь Н Ы Й``)."""
    return re.sub(r"\s+", "", s).casefold()


def _all_words_present_in_order(words: list[str], compact_text: str) -> bool:
    """Each word (already compacted) appears in ``compact_text``, in order but NOT
    necessarily contiguously. Tolerates a phrase whose words are BLOCK-SHUFFLED apart
    on the real page — e.g. the GOST title page interleaves the standard number between
    ``НАЦИОНАЛЬНЫЙ`` and ``СТАНДАРТ`` (``…национальный…гостр70177—2022…стандарт…``), so a
    contiguous substring test can never see the phrase. Empty word list → False."""
    if not words:
        return False
    pos = 0
    for w in words:
        if not w:
            continue
        idx = compact_text.find(w, pos)
        if idx < 0:
            return False
        pos = idx + len(w)
    return True


# --- Rule 1: offset-0 header block (TXT/RFC, born-digital) ----------------------------


def _rule1_header_block(md: str, cfg: dict) -> tuple[int, int] | None:
    """Suppress ``[0, first_boundary)`` where first_boundary is the first line that
    is NOT recognized RFC stream/metadata furniture (i.e. the title). Fires ONLY
    when an RFC stream token anchors the leading block, so it never touches plain
    prose. Stops at the title — well before the Abstract and the TOC."""
    stream = _cfg_list(cfg, "rfc_stream_tokens")
    metas = _cfg_list(cfg, "rfc_meta_prefixes")
    if not stream:
        return None
    saw_stream = False
    boundary: int | None = None
    for start, _end, content in _line_offsets(md):
        stripped = content.strip()
        if not stripped:
            continue
        if any(tok in content for tok in stream):
            saw_stream = True
            continue
        if any(stripped.startswith(p) for p in metas):
            continue
        boundary = start  # first non-furniture line = the title
        break
    if saw_stream and boundary is not None and boundary > 0:
        return (0, boundary)
    return None


# --- Rule 2: TOC (section-scoped; never a leading-prefix side effect) ------------------


def _rule2_toc_text(md: str, cfg: dict) -> tuple[int, int] | None:
    """TXT/RFC: a standalone TOC-title line → suppress until the first column-0 real
    section header (``^\\d+[.\\s]``), skipping RFC running furniture and dot-leader
    TOC entries so the multi-page TOC is not ended early."""
    toc = {_compact(t) for t in _cfg_list(cfg, "toc_titles")}
    lines = _line_offsets(md)
    toc_start: int | None = None
    start_idx = 0
    for i, (start, _end, content) in enumerate(lines):
        if _compact(content) in toc and content.strip():
            toc_start, start_idx = start, i
            break
    if toc_start is None:
        return None
    end = lines[-1][1] if lines else toc_start
    for start, _end, content in lines[start_idx + 1 :]:
        if not content.strip():
            continue
        if _RFC_FOOTER_RE.match(content) or _RFC_HEADER_RE.match(content):
            continue  # running furniture INSIDE the TOC — do not end here
        if content[:1].isspace():
            continue  # indented → a TOC entry, not a real section header
        if _SECTION_RE.match(content) and not _DOTLEADER_RE.search(content):
            end = start  # first real col-0 section header ends the TOC
            break
    return (toc_start, end)


def _rule2_toc_headings(md: str, cfg: dict) -> list[tuple[int, int]]:
    """Heading-bearing (HTML/DOCX/OCR'd-PDF): a heading whose text is a TOC title →
    suppress from that heading to the next same-or-higher-level heading."""
    toc = {_compact(t) for t in _cfg_list(cfg, "toc_titles")}
    blocks = scan_markdown(md)
    out: list[tuple[int, int]] = []
    for idx, b in enumerate(blocks):
        if b.kind != "heading" or _compact(b.info) not in toc:
            continue
        end = len(md)
        for nb in blocks[idx + 1 :]:
            if nb.kind == "heading" and nb.level <= b.level:
                end = nb.start
                break
        out.append((b.start, end))
    return out


def _rule2_toc_page_pdf(md: str, cfg: dict) -> bool:
    """Born-digital PDF: a page whose first real content line is a standalone TOC title →
    whole-page suppress (GOST-70177 page 3). Real pages open with a ``[[FIGURE …]]``
    placeholder AND a ``ГОСТ Р … 2022`` running header BEFORE the ``Содержание`` line, so
    SKIP that leading furniture (uncounted), then inspect the next few real content lines.

    FP guard: the match is a STANDALONE-line exact-match (``_compact(line) in toc``), so a
    body page that mentions "Содержание" inside prose (real page 8) never fires — do NOT
    switch this to substring matching."""
    toc = {_compact(t) for t in _cfg_list(cfg, "toc_titles")}
    if not toc:
        return False
    seen = 0
    for _start, _end, content in _line_offsets(md):
        if not content.strip():
            continue
        # Skip leading furniture (figure placeholders + per-page running headers); it does
        # not count against the content-line budget, so the real first line is reachable.
        if (
            _FIGURE_RE.match(content)
            or _GRAPHIC_DROPPED_RE.match(content)
            or _PDF_RUNNING_HEADER_RE.match(content)
        ):
            continue
        if _compact(content) in toc:
            return True
        seen += 1
        if seen >= _TOC_PAGE_CONTENT_LINES:
            break
    return False


# --- Rule 4: html/mhtml author-declared landmarks (OI-76 / OI-325) --------------------


def _rule4_html_landmarks(pt: PageText) -> list[tuple[int, int]]:
    """OI-325 reading (1): SITE CHROME on an html page is front matter (W8-3 lane H).

    `es.html` reached E-smoke with five `en` chunks of 43 that are MDN furniture — "Skip to main
    content", "Help improve MDN…" — navigational furniture of exactly the shape OI-76 removes from
    the extractable population elsewhere. This rule classifies it.

    The SIGNAL is author-declared page landmarks, recorded by the html converter on
    ``PageText.landmark_spans`` (``km.ingest.parse._is_landmark``); this function only maps them.
    Nothing is guessed from the text, and a page whose author declares no landmark is untouched —
    the precision-first direction OI-76 demands, since recall loss is worse than claim inflation.

    ⚠ Two honest limits, recorded rather than glossed:
    * ``<nav>`` never appears here because the converter STRIPS it before this point, so the
      population is the header/footer/aside/role set only;
    * this changes EXTRACT-ELIGIBILITY, not canon and not the chunk-language tally, so the
      other-language sheet's en-share reading does not move (that tally counts every chunk —
      ``eval/tools/other_lang_check.py`` — and it is lane S's file).
    """
    return [(s, e) for s, e in pt.landmark_spans if 0 <= s < e <= len(pt.markdown)]


# --- Rule 3: title page (born-digital PDF, page 1 only) --------------------------------


def _rule3_title_page(md: str, cfg: dict) -> bool:
    """Whitespace-insensitive marker CONJUNCTION, stronger than bare ГОСТ: require a
    national-standard-class marker AND (an official-edition marker OR an imprint line).
    Any GOST-citing body doc satisfies bare ГОСТ, so bare ГОСТ is never enough.

    The national-standard-class fires on EITHER (a) a national-standard phrase whose words
    are present IN ORDER — the real title page block-shuffles the standard number between
    ``НАЦИОНАЛЬНЫЙ`` and ``СТАНДАРТ`` so they are never contiguous — OR (b) the GOST
    title-page agency line (``ФЕДЕРАЛЬНОЕ АГЕНТСТВО ПО ТЕХНИЧЕСКОМУ РЕГУЛИРОВАНИЮ``), which
    IS contiguous on the page and is a distinctive title-page-only marker. The conjunction
    structure is preserved so neither a bare agency mention nor a bare ГОСТ ever fires."""
    compact = _compact(md)

    def has_contiguous(key: str) -> bool:
        return any(_compact(p) in compact for p in _cfg_list(cfg, key))

    def has_words_in_order(key: str) -> bool:
        return any(
            _all_words_present_in_order([_compact(w) for w in p.split()], compact)
            for p in _cfg_list(cfg, key)
        )

    national_standard_class = has_words_in_order("title_page_national_standard") or (
        has_contiguous("title_page_agency")
    )
    return national_standard_class and (
        has_contiguous("title_page_markers") or has_contiguous("title_page_imprint")
    )


# --- dispatch -------------------------------------------------------------------------


def _merge(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[list[int]] = []
    for s, e in sorted(spans):
        if e <= s:
            continue
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged]


def detect_frontmatter(
    pages: list[PageText],
    spanmap: SpanMap,
    doc_format: str,
    language: str,
    cfg: dict,
) -> DetectResult:
    """Detect front-matter spans + the detectors that fired. ``cfg`` is the
    ``[extraction.frontmatter]`` sub-config. ``language`` is advisory — the marker
    lists carry both RU and EN, so detection is language-agnostic (language is
    often still 'und' at normalize time, before langdetect runs).

    ``doc_format`` is a FORMAT token from ``_DETECTOR_TOKENS`` ({pdf, image, html,
    mhtml, docx, text}), NOT the ``documents.source_type`` content-class enum. Callers
    must translate identify's ``meta.identified_format`` via ``_format_for_frontmatter``
    (OI-76 wiring fix). An empty/unknown token fires no branch → suppresses nothing."""
    if not isinstance(cfg, dict) or not cfg:
        return DetectResult(spans=[], detectors=[])
    base = {seg.page: seg.canon_start for seg in spanmap.segments}
    pages_by_num = {pt.page: pt for pt in pages}
    # OI-83 — OCR-ness is a property of a PAGE, not of a document. `any_ocr` stays
    # doc-granular ONLY where a doc-wide decision is genuinely required (the OI-84
    # RFC-shaped fallback below, which reasons over the whole page set); every
    # per-page RULE below asks `_page_is_ocr` instead. Before this split, one scanned
    # page anywhere in a mixed native+OCR PDF flipped the whole document to the
    # heading-bearing branch and silently disabled BOTH born-digital rules (Rule 2's
    # whole-TOC-page test, Rule 3's title page) on every NATIVE page — the walk corpus
    # holds at least three such documents (Bitwig 54/696 scanned, Smith deposition
    # 32/255, Sturgess inquiry 22/179), and the resulting title-page/TOC "claims" are
    # byte-grounded, so nothing downstream flags them (the pre-OI-76 failure class).
    any_ocr = any(pt.source == "ocr" for pt in pages)
    pdf_like = doc_format in _PDF_LIKE

    def _page_is_ocr(pt: PageText) -> bool:
        return pt.source == "ocr"

    def _page_heading_bearing(pt: PageText) -> bool:
        """A page reaches the markdown-heading TOC rule when its FORMAT is heading-
        bearing (html/mhtml/docx — source-independent) or it is a SCANNED pdf/image
        page (OCR output carries markdown headings; native PDF text does not)."""
        return doc_format in _HEADING_FORMATS or (pdf_like and _page_is_ocr(pt))

    def _page_born_digital_pdf(pt: PageText) -> bool:
        return doc_format == "pdf" and not _page_is_ocr(pt)

    # Doc-granular views, kept for the branch-selection decisions that are genuinely
    # doc-wide (the txt_like promotion below) and as the "is any page eligible for
    # this rule family" guards on the per-page loops.
    heading_bearing = doc_format in _HEADING_FORMATS or (pdf_like and any_ocr)
    born_digital_pdf = doc_format == "pdf" and not all(_page_is_ocr(pt) for pt in pages)
    txt_like = doc_format == "text"

    # OI-84 Part 2 — heading-less RFC-shaped HTML/mhtml. An RFC saved from
    # rfc-editor.org is one giant <pre> with ZERO <h1>..<h6> tags, so after Part 1
    # restores its line structure the canon holds a real multi-page TOC + RFC
    # boilerplate header, yet the only branch a heading-bearing format reaches
    # (_rule2_toc_headings) finds nothing. Route such a doc to the TXT/RFC text
    # branch (Rules 1+2 on page 0) instead — but ONLY when it emits NO markdown
    # heading AND carries >=3 lines of RFC running furniture (_RFC_FOOTER_RE,
    # "…[Page N]"). The furniture precondition is a MANDATORY precision guard:
    # _rule2_toc_text defaults its span end to end-of-document, so an unguarded
    # fallback could suppress a whole heading-less html page that merely contains a
    # stray standalone "Contents" line — the recall loss OI-76 forbids. Setting
    # txt_like=True here ALSO enables Rule 1 (_rule1_header_block) on page 0; that
    # is intentional (it suppresses the RFC stream/boilerplate header block).
    if heading_bearing and not txt_like:
        has_heading = any(b.kind == "heading" for pt in pages for b in scan_markdown(pt.markdown))
        if not has_heading:
            footer_lines = sum(
                1 for pt in pages for line in pt.markdown.splitlines() if _RFC_FOOTER_RE.match(line)
            )
            if footer_lines >= 3:
                txt_like = True
                heading_bearing = False

    spans: list[tuple[int, int]] = []
    detectors: set[str] = set()

    # Rule 1 — offset-0 header block (TXT/RFC).
    if txt_like and 0 in base and 0 in pages_by_num:
        r1 = _rule1_header_block(pages_by_num[0].markdown, cfg)
        if r1 is not None:
            spans.append((base[0] + r1[0], base[0] + r1[1]))
            detectors.add(HEADER)

    # Rule 2 — TOC (branches on heading-availability).
    if txt_like and 0 in base and 0 in pages_by_num:
        r2 = _rule2_toc_text(pages_by_num[0].markdown, cfg)
        if r2 is not None:
            spans.append((base[0] + r2[0], base[0] + r2[1]))
            detectors.add(TOC)
    elif heading_bearing or born_digital_pdf:
        # OI-83: ONE loop, per-page branch selection. A mixed native+OCR PDF now takes
        # the heading rule on its scanned pages and the whole-TOC-page rule on its
        # native ones, instead of the whole document following whichever branch a
        # doc-granular `is_ocr` happened to select.
        for pt in pages:
            if pt.page not in base:
                continue
            if _page_heading_bearing(pt):
                for s, e in _rule2_toc_headings(pt.markdown, cfg):
                    spans.append((base[pt.page] + s, base[pt.page] + e))
                    detectors.add(TOC)
            elif _page_born_digital_pdf(pt) and _rule2_toc_page_pdf(pt.markdown, cfg):
                spans.append((base[pt.page], base[pt.page] + len(pt.markdown)))
                detectors.add(TOC)

    # Rule 4 — html/mhtml author-declared landmarks (OI-76 / OI-325, W8-3 lane H).
    if doc_format in {"html", "mhtml"}:
        for pt in pages:
            if pt.page not in base:
                continue
            for s0, e0 in _rule4_html_landmarks(pt):
                spans.append((base[pt.page] + s0, base[pt.page] + e0))
                detectors.add(HEADER)

    # Rule 3 — title page (born-digital PDF, page 1 only). OI-83: page 1's OWN source
    # decides, so a scanned title page in an otherwise-native PDF is not treated as
    # born-digital (and vice versa).
    if (
        born_digital_pdf
        and 1 in base
        and 1 in pages_by_num
        and _page_born_digital_pdf(pages_by_num[1])
    ):
        md = pages_by_num[1].markdown
        if _rule3_title_page(md, cfg):
            spans.append((base[1], base[1] + len(md)))
            detectors.add(TITLE_PAGE)

    return DetectResult(spans=_merge(spans), detectors=sorted(detectors))


def detect_frontmatter_spans(
    pages: list[PageText],
    spanmap: SpanMap,
    doc_format: str,
    language: str,
    cfg: dict,
) -> list[tuple[int, int]]:
    """Pinned signature (OI-76 spec): canonical front-matter ``[start, end)`` spans.
    ``doc_format`` is a format token (see ``detect_frontmatter``), not a content class."""
    return detect_frontmatter(pages, spanmap, doc_format, language, cfg).spans
