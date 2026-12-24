"""B3 — the DIGIT-COVERAGE backing rule of PREREG-v3 (eval/reports/session-129/figcheck-v3/PREREG-v3.txt V3-B).

B1 (b1.py, unchanged) calls a figure BACKED when its clip's text layer holds >= 3 words and >= 1 digit word. The FIGCHECK v2
reading review (MAJOR-1) showed that this admits figures whose numerals are DRAWN as vector paths (outlined text): a title and
one year pass B1 while every printed number is absent from the text layer, so the check scores a correct reading a MISS.

B3 asks, from the PDF alone (blind to every model output for the figure), whether the clip's text layer can
cover the figure's numerals:
  * digit_chars = digit characters of the text-layer words whose bbox centre is inside the clip (B1's centre rule);
  * glyph_marks = vector drawings whose bbox centre is inside the clip, that are FILLED, glyph-sized (width < 12 pt and
    height < 14 pt) and have >= 3 path items — every such mark is counted as a POSSIBLE drawn numeral glyph (a digit outline
    is a closed shape of >= 3 segments; a one-item rectangle or a two-segment mark cannot outline a digit).
  BACKED (B3) iff B1 = BACKED, the kind is not a placed raster, and digit_chars >= glyph_marks — the text layer holds at least
  as many digit characters as there are marks that could be drawn numerals. A placed raster's numerals are pixels, never text
  (RASTER); any other B1 class is carried through unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

import fitz

from figcheck import b1 as B
from km.common.mupdf import page_drawings

#: PREREG-v3 V3-B — the glyph-size bounds (strict) and the minimum path items of a possible numeral outline
GLYPH_MAX_W = 12.0
GLYPH_MAX_H = 14.0
GLYPH_MIN_ITEMS = 3

Rect4 = tuple[float, float, float, float]


@dataclass(frozen=True)
class Census3:
    digit_chars: int
    glyph_marks: int


def is_glyph_mark(drawing: dict[str, Any]) -> bool:
    r = fitz.Rect(drawing["rect"])
    return (
        drawing.get("fill") is not None
        and r.width < GLYPH_MAX_W
        and r.height < GLYPH_MAX_H
        and len(drawing.get("items") or []) >= GLYPH_MIN_ITEMS
    )


def _inside(x: float, y: float, clip: Rect4) -> bool:
    return clip[0] <= x <= clip[2] and clip[1] <= y <= clip[3]


def clip_census(
    words: list[tuple[Any, ...]], drawings: list[dict[str, Any]], clip: Rect4
) -> Census3:
    """(digit characters of the text-layer words, possible drawn numeral glyphs) whose bbox CENTRE is inside clip."""
    dc = 0
    for w in words:
        if _inside((float(w[0]) + float(w[2])) / 2.0, (float(w[1]) + float(w[3])) / 2.0, clip):
            dc += sum(ch.isdigit() for ch in str(w[4]))
    gm = 0
    for d in drawings:
        r = fitz.Rect(d["rect"])
        if _inside((r.x0 + r.x1) / 2.0, (r.y0 + r.y1) / 2.0, clip) and is_glyph_mark(d):
            gm += 1
    return Census3(dc, gm)


def classify3(b1_cls: str, kind: str, digit_chars: int, glyph_marks: int) -> str:
    """PREREG-v3 V3-B, in order: a non-BACKED B1 class carries through; RASTER; DRAWN; BACKED."""
    if b1_cls != "BACKED":
        return b1_cls
    if kind == "pdf-raster":
        return "RASTER"
    if glyph_marks > digit_chars:
        return "DRAWN"
    return "BACKED"


def census_page(
    pdf: fitz.Document, pno: int, paths: list[str], cfg: dict, xref_cache: Any
) -> dict[str, Census3]:
    """B3's census for the figures of ONE native page (the clip of the k-th production candidate, as B1 maps it). A path
    with no candidate gets Census3(0, 0) — its B1 class is NOCLIP and carries through."""
    page = pdf[pno - 1]
    cands = B.page_candidates(pdf, page, cfg, xref_cache)
    words = cast(Any, page).get_text("words")
    drawings = page_drawings(page)
    out: dict[str, Census3] = {}
    for path in paths:
        k = B.fig_no(path)
        if k is None or k < 1 or k > len(cands):
            out[path] = Census3(0, 0)
            continue
        out[path] = clip_census(words, drawings, cands[k - 1].clip)
    return out
