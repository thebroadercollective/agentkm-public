"""OI-254 Layer 1 — the figure-to-HUMAN-caption span link (owner R-136-95; design
``eval/reports/session-136/lanes/c1415/OI254-DESIGN.txt`` sections 3 to 5).

Name discipline (load-bearing): ``documents.meta.figures[].caption`` and a visual chunk's stored text
are the MODEL DESCRIPTION. The thing linked here is the HUMAN CAPTION — a span of canonical text the
author wrote. Never one word for both.

What a link asserts: ADJACENCY + SHAPE, nothing else. It never says the caption describes the figure,
it creates and edits no claim, and it touches no span: canonical text is byte-identical with the link
on or off. No model call, ever — the link is a span, never free text.

Rule ``caption-v1``, in precedence order, per figure:

1. STRUCTURAL — a parser-recorded caption span anchored to this figure's path (``structural_spans``).
   The consumer side is built and tested here; NO parser records such spans yet (the html
   ``<figcaption>`` producer lives in ``km.ingest.parse`` / ``pagetext``, outside this lane's files),
   so normalize passes an empty list today.
2. LABEL — the paragraph block right AFTER the figure's run (skipping each figure's OWN ``figure-text``
   fence), else the paragraph block right BEFORE it, when that paragraph starts with a closed
   per-language label (figure word + number + label delimiter) and sits on the figure's page. Any
   other block in between — a heading, a table, a code fence, a figure-text fence that is not the
   figure's own — ends the search.

A RUN is one or more figure blocks with nothing but their own figure-text fences between them, on one
page: sub-figures sharing one caption (the design's "one caption MAY serve several figures").

Not a link: a prose reference (``Figure 2 shows that …`` — the delimiter clause), a caption across a
page break, a caption behind a heading, a paragraph inside front matter or a quoted span, and a
paragraph an earlier run already took as its AFTER caption (it is never reused as the BEFORE caption
of the next run).

The switch is the km.toml-only ``[ingest].figure_caption_link`` (strict bool; absent or false = today's
normalize output byte for byte).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from km.ingest.mdstruct import Block

RULE = "caption-v1"
LEVER_SECTION = "ingest"
LEVER_KEY = "figure_caption_link"
SOURCES = ("structural", "label")

#: The CLOSED label registry, keyed by language (en, ru, zh, es — the retrieval first-class set — then
#: de, fr, pt). Extended only by a procedure: a row here plus a unit case in
#: tests/unit/ingest/test_figure_caption_link.py. Case-sensitive on purpose: a label opens a paragraph
#: capitalised or in capitals. Every row is tried on every paragraph (normalize runs before langdetect,
#: so the document's language is not known here).
LABEL_WORDS: dict[str, tuple[str, ...]] = {
    "en": ("Figure", "FIGURE", "Fig.", "FIG.", "Fig", "FIG"),
    "ru": ("Рисунок", "РИСУНОК", "Рис.", "РИС.", "Рис", "РИС"),
    "zh": ("图", "圖"),
    "es": ("Figura", "FIGURA", "Fig.", "FIG."),
    "de": ("Abbildung", "ABBILDUNG", "Abb.", "ABB.", "Bild"),
    "fr": ("Figure", "FIGURE", "Fig.", "FIG."),
    "pt": ("Figura", "FIGURA", "Fig.", "FIG."),
}

#: Words of a script without letter case (the delimiter clause cannot use "space + capital" there).
_UNCASED_WORDS = frozenset(LABEL_WORDS["zh"])

#: After an uncased label + number + space, these openers mark running prose ("Figure 3 shows …"), not
#: a caption. Closed, like the registry.
_UNCASED_PROSE_OPENERS = (
    "显示",
    "顯示",
    "所示",
    "表明",
    "说明",
    "說明",
    "给出",
    "給出",
    "可见",
    "可見",
    "可以",
)

#: A figure number: digits with dotted / dashed parts and one optional letter ("2", "2.1", "3-1", "2a"),
#: or an upper-case roman numeral; it must end at a word boundary ("12th" is not a number).
_NUMBER = r"(?:\d+(?:[.\-–]\d+)*[A-Za-zА-Яа-я]?|[IVXLCDM]+)(?!\w)"

_WORD_ALTERNATION = "|".join(
    re.escape(w)
    for w in sorted({w for words in LABEL_WORDS.values() for w in words}, key=len, reverse=True)
)
#: word, then the number. A word ending in a letter must not run into more letters ("Figures",
#: "Figurehead"): the number has to follow after optional whitespace only.
_LABEL_RE = re.compile(rf"(?P<word>{_WORD_ALTERNATION})\s*(?P<num>{_NUMBER})")

#: Markdown emphasis markers. They are removed from the paragraph's HEAD for matching only; the span
#: that is minted is always the paragraph's own characters.
_EMPHASIS_RE = re.compile(r"[*_]+")

#: How much of a paragraph the label match reads.
_HEAD_CHARS = 160


def figure_caption_link_enabled(cfg: dict) -> bool:
    """``[ingest].figure_caption_link`` (OI-254, owner R-136-95; km.toml-only — ``ingest.`` is not an
    admin-editable prefix, so there is no ``km.config`` second path). Absent => False (today's
    normalize byte for byte); a non-bool value raises ``ValueError`` (the stage fails loudly, the
    ``[chunk].bare_heading_merge`` posture)."""
    section = cfg.get(LEVER_SECTION)
    if not isinstance(section, dict) or LEVER_KEY not in section:
        return False
    value = section[LEVER_KEY]
    if not isinstance(value, bool):
        raise ValueError(f"{LEVER_SECTION}.{LEVER_KEY} must be a bool, got {value!r}")
    return value


def is_caption_label(paragraph: str) -> bool:
    """True when ``paragraph`` STARTS with a closed label: figure word + number + label delimiter.

    The delimiter clause is what separates a caption from a prose reference: after the number comes
    ``.`` or ``:`` (also the full-width forms), a dash set off by a space, or whitespace followed by a
    capital letter. For an uncased script (zh) the last form is whitespace followed by any character,
    unless a closed list of prose openers follows.
    """
    head = _EMPHASIS_RE.sub("", paragraph[:_HEAD_CHARS]).lstrip()
    m = _LABEL_RE.match(head)
    if m is None:
        return False
    rest = head[m.end() :]
    stripped = rest.lstrip()
    if stripped[:1] in (".", ":", "：", "．"):
        return True
    if stripped[:1] in ("–", "—", "-") and stripped[1:2].isspace():
        return True
    if not stripped or stripped == rest:
        return False  # nothing follows, or no whitespace before what follows
    if m.group("word") in _UNCASED_WORDS:
        return not stripped.startswith(_UNCASED_PROSE_OPENERS)
    return stripped[0].isupper()


def _overlaps(start: int, end: int, spans: Sequence[Sequence[int]]) -> bool:
    return any(start < int(sp[1]) and end > int(sp[0]) for sp in spans)


def _trim(canonical: str, start: int, end: int) -> tuple[int, int]:
    while start < end and canonical[start].isspace():
        start += 1
    while end > start and canonical[end - 1].isspace():
        end -= 1
    return start, end


def _link(start: int, end: int, side: str, source: str) -> dict:
    return {"start": start, "end": end, "side": side, "source": source, "rule": RULE}


def link_captions(
    canonical: str,
    blocks: Sequence[Block],
    figures: Sequence[dict],
    figure_text_regions: Sequence[tuple[int, int, str]],
    structural_spans: Sequence[tuple[int, int, str]],
    *,
    page_of: Callable[[int], int],
    excluded_spans: Sequence[Sequence[int]] = (),
) -> list[dict | None]:
    """Pure: one entry per figure of ``figures`` (same order) — the ``human_caption`` dict
    ``{"start", "end", "side", "source", "rule"}`` or ``None``.

    ``canonical`` is the canonical text; ``blocks`` its ``mdstruct.scan_markdown`` scan; ``figures`` the
    ``documents.meta.figures[]`` list (``path``, ``canon_start``, ``canon_end``);
    ``figure_text_regions`` is ``figure_stage.figure_text_regions(canonical)`` — ``(body_start,
    body_end, path)``, which is how a fence is known to be a figure's OWN; ``structural_spans`` are
    parser-recorded captions ``(start, end, figure_path)`` in canonical offsets. ``page_of`` maps a
    canonical offset to its page (the spanmap). ``excluded_spans`` are canonical regions a caption may
    not touch (front matter, quoted spans).

    Every returned span is a whitespace-trimmed slice of ONE paragraph block of ``blocks`` (the whole
    block for the label rule). At most one caption per figure; one caption may serve every figure of a
    run. This function adds no ``[[FIGURE …]]`` scanner: it reads ``blocks`` only.
    """
    index_of_block = {b.start: i for i, b in enumerate(blocks) if b.kind == "figure"}
    para_blocks = [b for b in blocks if b.kind == "para"]

    def same_page(fig_start: int, start: int, end: int) -> bool:
        page = page_of(fig_start)
        return page_of(start) == page and page_of(end - 1) == page

    def own_fence(block: Block, path: str) -> bool:
        return block.kind == "fence" and any(
            p == path and block.start <= s and e <= block.end for s, e, p in figure_text_regions
        )

    def structural_for(fig: dict) -> dict | None:
        for raw_start, raw_end, path in sorted(structural_spans, key=lambda sp: (sp[0], sp[1])):
            if path != fig["path"] or not (0 <= raw_start < raw_end <= len(canonical)):
                continue
            start, end = _trim(canonical, int(raw_start), int(raw_end))
            if start >= end or _overlaps(start, end, excluded_spans):
                continue
            if not any(b.start <= start and end <= b.end for b in para_blocks):
                continue  # a caption is paragraph text: never a heading, a table, a fence or a token
            if not same_page(fig["canon_start"], start, end):
                continue
            side = "after" if start >= fig["canon_end"] else "before"
            return _link(start, end, side, "structural")
        return None

    def label_candidate(block: Block | None, fig_start: int) -> tuple[int, int] | None:
        if block is None or block.kind != "para":
            return None
        start, end = _trim(canonical, block.start, block.end)
        if start >= end or _overlaps(start, end, excluded_spans):
            return None
        if not same_page(fig_start, start, end) or not is_caption_label(canonical[start:end]):
            return None
        return start, end

    # --- runs of figure blocks (sub-figures): only their own figure-text fences between them, one page
    figure_indexes = [index_of_block.get(fig["canon_start"]) for fig in figures]
    run_of: dict[
        int, tuple[int, int]
    ] = {}  # figure block index -> (first block index, last block index)
    ordered = sorted(i for i in figure_indexes if i is not None)
    pos = 0
    while pos < len(ordered):
        first = last = ordered[pos]
        tail = first  # the last block that belongs to the run (a figure or its own fence)
        while True:
            nxt = tail + 1
            if nxt < len(blocks) and own_fence(blocks[nxt], blocks[last].info):
                tail = nxt
                continue
            follows = pos + 1 < len(ordered) and ordered[pos + 1] == nxt
            if follows and page_of(blocks[nxt].start) == page_of(blocks[first].start):
                pos += 1
                last = tail = nxt
                continue
            break
        members = [i for i in ordered if first <= i <= last]
        for i in members:
            run_of[i] = (first, tail)
        pos += 1

    taken_as_after: set[int] = (
        set()
    )  # block.start of paragraphs already serving as an AFTER caption
    label_for_run: dict[tuple[int, int], dict | None] = {}
    for run in sorted(set(run_of.values())):
        first, tail = run
        fig_start = blocks[first].start
        after_block = blocks[tail + 1] if tail + 1 < len(blocks) else None
        before_block = blocks[first - 1] if first > 0 else None
        found: dict | None = None
        cand = label_candidate(after_block, fig_start)
        if cand is not None and after_block is not None:
            taken_as_after.add(after_block.start)
            found = _link(cand[0], cand[1], "after", "label")
        elif before_block is not None and before_block.start not in taken_as_after:
            cand = label_candidate(before_block, fig_start)
            if cand is not None:
                found = _link(cand[0], cand[1], "before", "label")
        label_for_run[run] = found

    out: list[dict | None] = []
    for fig, idx in zip(figures, figure_indexes, strict=True):
        structural = structural_for(fig)
        if structural is not None:
            out.append(structural)
        elif idx is None:
            out.append(
                None
            )  # a figure with no figure block in this scan: nothing to anchor a label to
        else:
            label = label_for_run[run_of[idx]]
            out.append(dict(label) if label is not None else None)
    return out


def census(links: Sequence[dict | None]) -> dict:
    """The report-only carrier ``documents.meta.figure_caption_links``: counts only."""
    by_source = dict.fromkeys(SOURCES, 0)
    for lk in links:
        if lk is not None:
            by_source[lk["source"]] += 1
    return {"n": sum(by_source.values()), "by_source": by_source, "rule": RULE}
