"""Typed façade for PyMuPDF methods that exist only at runtime.

PyMuPDF binds ``Page.get_text``, ``Page.get_pixmap``, ``Page.get_image_info``,
``Page.find_tables`` and ``Rect.get_area`` onto the classes at import time
(``pymupdf/__init__.py`` does ``Page.get_pixmap = utils.get_pixmap`` etc.), so no
static checker can see them on the class — every direct call fires
``reportAttributeAccessIssue``. A stub cannot fix this either: pyright's partial-stub
fallback is per-module, so a ``pymupdf/__init__.pyi`` would *replace* the package's
inline types instead of merging class members (measured: 16 → 36 errors).

Route src-side calls through these helpers instead of scattering per-site casts.
The single ``cast(Any, ...)`` per helper is the one deliberate escape hatch, and the
signatures written here restore the checking the cast forfeits.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any, Literal, NamedTuple, cast, overload

import fitz
import numpy as np


@overload
def page_text(page: fitz.Page, option: Literal["text"] = "text", *, sort: bool = ...) -> str: ...
@overload
def page_text(
    page: fitz.Page, option: Literal["blocks"], *, sort: bool = ...
) -> list[tuple[float, float, float, float, str, int, int]]: ...


def page_text(page: fitz.Page, option: str = "text", *, sort: bool = False) -> Any:
    """``Page.get_text`` for the two option shapes the pipeline uses."""
    return cast(Any, page).get_text(option, sort=sort)


def page_text_unmapped(page: fitz.Page) -> str:
    """``Page.get_text()`` with U+FFFD where the font names no character for a glyph. The default read puts the GLYPH
    NUMBER there as if it were a code point (OI-1284: ``km.ingest.letter_damage``)."""
    flags = fitz.TEXTFLAGS_TEXT & ~fitz.TEXT_CID_FOR_UNKNOWN_UNICODE
    return cast(Any, page).get_text("text", flags=flags)


class PageGlyph(NamedTuple):
    """One character of a line of text as it is drawn; ``char`` None = ink the font does not name."""

    font: str
    char: str | None
    #: how far the drawing reaches above the baseline, (lower edge, upper edge) in type sizes; None off a level line
    reach: tuple[float, float] | None
    #: glyph 0: the box a font draws for a character it does not have
    missing: bool = False


def page_unmapped_lines(page: fitz.Page) -> Iterator[list[PageGlyph]]:
    """The lines of :func:`page_text_unmapped`'s read, every unnamed glyph told apart by the GLYPH itself: one without an
    outline is a blank, whatever line or frame runs through its place; one that leaves no ink on the page (hidden text)
    reads as a blank too; any other is ``char`` None. A glyph's number is never asked whether it can be a character
    (a number can fall on a control character)."""
    flags = fitz.TEXTFLAGS_TEXT & ~fitz.TEXT_CID_FOR_UNKNOWN_UNICODE

    def at(origin: Sequence[float]) -> tuple[float, float]:
        return round(origin[0], 1), round(origin[1], 1)

    def chars(flags: int) -> Iterator[tuple[dict[str, Any], list[tuple[dict[str, Any], Any]]]]:
        for block in page_text_rawdict(page, flags=flags)["blocks"]:
            for line in block.get("lines", ()):
                yield line, [(sp, c) for sp in line["spans"] for c in sp["chars"]]

    outlines: dict[tuple[float, float], fitz.Rect] = {}
    for _line, cs in chars(flags | fitz.TEXT_ACCURATE_BBOXES):
        for (
            _sp,
            c,
        ) in (
            cs
        ):  # a glyph of several characters is drawn by its first: the others stand there empty
            if outlines.get(at(c["origin"]), fitz.Rect()).is_empty:
                outlines[at(c["origin"])] = fitz.Rect(c["bbox"])
    # in a Type 3 font 0 is a code like any other
    boxes = (
        set()
        if any(f[2] == "Type3" for f in page.get_fonts())
        else {at(c[2]) for sp in page_text_trace(page) for c in sp["chars"] if c[1] == 0}
    )
    pix = page_pixmap(page, dpi=100, colorspace=fitz.csGRAY)
    ink = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)

    def drawn(bbox: Sequence[float]) -> bool:
        box = fitz.Rect(bbox) * page.rotation_matrix * (100 / 72)
        side = 0.15 * box.width  # a neighbour's edge reaches into the box
        part = ink[
            max(0, int(box.y0)) : int(box.y1) + 1,
            max(0, int(box.x0 + side)) : int(box.x1 - side) + 1,
        ]
        return bool(part.size) and int(part.max()) - int(part.min()) > 60

    for line, cs in chars(flags):
        level = tuple(line["dir"]) == (1, 0)
        out = []
        for sp, c in cs:
            key = at(c["origin"])
            outline = outlines.get(key)
            char = c["c"]
            if char == "\ufffd":
                blank = outline is not None and outline.is_empty
                char = None if not blank and drawn(c["bbox"]) else " "
            reach = None
            if outline is not None and level and sp["size"] > 0:
                y = c["origin"][1]
                reach = ((y - outline.y1) / sp["size"], (y - outline.y0) / sp["size"])
            out.append(PageGlyph(sp["font"], char, reach, char is None and key in boxes))
        yield out


def page_text_clip_lines(page: fitz.Page, rect: fitz.Rect) -> list[tuple[float, float, str]]:
    """``Page.get_text("dict", clip=rect)``'s text lines in MuPDF's STREAM order, each as ``(baseline y, line height,
    text)`` — the span texts joined, i.e. MuPDF's own text device (logical order within a line) (OI-982)."""
    d = cast(Any, page).get_text("dict", clip=rect)
    out: list[tuple[float, float, str]] = []
    for block in d.get("blocks", ()):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", ()):
            spans = line.get("spans") or []
            if not spans:
                continue
            x0, y0, x1, y1 = line["bbox"]
            out.append(
                (
                    float(spans[0]["origin"][1]),
                    float(y1 - y0),
                    "".join(str(sp["text"]) for sp in spans),
                )
            )
    return out


def page_text_trace(page: fitz.Page) -> list[dict[str, Any]]:
    """``Page.get_texttrace``: the page's text as the PDF DRAWS it, one dict per span, ``chars`` a sequence of
    ``(unicode, glyph id, origin, bbox)`` in content-stream order. A glyph the font maps to several characters is its
    first character followed by FILLERS with glyph id -1 (OI-1037: ``km.ingest.pdf_rtl_clusters``)."""
    return cast(Any, page).get_texttrace()


def page_text_rawdict(
    page: fitz.Page, *, flags: int, clip: fitz.Rect | None = None
) -> dict[str, Any]:
    """``Page.get_text("rawdict")``: MuPDF's text device per CHARACTER (``blocks`` -> ``lines`` -> ``spans`` ->
    ``chars``, each with ``c``, ``origin`` and ``bbox``). ``flags`` is REQUIRED: a caller that pairs this read with
    ``get_text("blocks")`` / ``get_text("dict")`` passes that format's own flag set, so both reads see one text page
    (the same blocks under the same numbers)."""
    return cast(Any, page).get_text("rawdict", flags=flags, clip=clip)


def page_text_dict(page: fitz.Page, *, flags: int) -> dict[str, Any]:
    """``Page.get_text("dict")``: MuPDF's text device per LINE and SPAN (``blocks`` -> ``lines`` -> ``spans``; a line
    with ``bbox``, ``dir``, ``wmode``; a span with ``text``, ``size``, ``flags``, ``origin``). ``flags`` is REQUIRED,
    as for :func:`page_text_rawdict`: paired with ``get_text("blocks")`` it is ``fitz.TEXTFLAGS_BLOCKS``, so both reads
    see the same blocks under the same numbers (W1-6 rule pj1, ``km.ingest.pdf_paragraphs``)."""
    return cast(Any, page).get_text("dict", flags=flags)


def page_pixmap(page: fitz.Page, **kwargs: Any) -> fitz.Pixmap:
    """``Page.get_pixmap`` (kwargs: ``dpi=``, ``clip=``, ``matrix=``, ...)."""
    return cast(Any, page).get_pixmap(**kwargs)


def page_image_info(page: fitz.Page, *, hashes: bool = False) -> list[dict[str, Any]]:
    """``Page.get_image_info``."""
    return cast(Any, page).get_image_info(hashes=hashes)


def page_drawings(page: fitz.Page) -> list[dict[str, Any]]:
    """``Page.get_drawings`` — the page's vector paths, each with its ``rect``.

    A8's PDF-vector route reads this (a born-digital chart drawn as paths is invisible
    to ``get_image_info``). Goes through the façade like every other bound PyMuPDF
    method: the upstream stubs do not carry it.
    """
    return cast(Any, page).get_drawings()


def page_find_tables(page: fitz.Page) -> Any:
    """``Page.find_tables`` → a ``TableFinder`` (itself untyped upstream)."""
    return cast(Any, page).find_tables()


def rect_area(rect: fitz.Rect) -> float:
    """``Rect.get_area``."""
    return cast(Any, rect).get_area()


def doc_new_page(doc: fitz.Document, *, width: float, height: float) -> fitz.Page:
    """``Document.new_page`` (bound at import time like the page helpers above; session 96)."""
    return cast(Any, doc).new_page(width=width, height=height)


def page_insert_textbox(page: fitz.Page, rect: fitz.Rect, text: str, **kwargs: Any) -> float:
    """``Page.insert_textbox`` (kwargs: ``fontsize=``, ``fontname=``, ...)."""
    return cast(Any, page).insert_textbox(rect, text, **kwargs)


def page_insert_image(page: fitz.Page, rect: fitz.Rect, *, filename: str) -> None:
    """``Page.insert_image`` from a file path."""
    cast(Any, page).insert_image(rect, filename=filename)


def pixmap_from_bytes(data: bytes) -> fitz.Pixmap:
    """Decode an image file's bytes (the OI-45 crop route decodes a page render ONCE per page
    through this seam; ``tests/unit/ingest/test_ocr_dots_picture.py`` counts calls here)."""
    return fitz.Pixmap(data)


def pixmap_crop(src: fitz.Pixmap, rect: tuple[int, int, int, int]) -> fitz.Pixmap:
    """A new pixmap holding ``src``'s pixels inside ``rect`` (render-pixel ``x0, y0, x1, y1``).
    Pixel-equal to a PIL crop on real renders (session-107 OI-45 probe p04, 12 of 12)."""
    ir = fitz.IRect(*rect)
    out = fitz.Pixmap(src.colorspace, ir, src.alpha)
    cast(Any, out).copy(src, ir)
    return out
