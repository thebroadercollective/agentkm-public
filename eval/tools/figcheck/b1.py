"""B1 — figure selection from the PDF clip (PREREG P2), BLIND to the model's output for the figure.

A figure path ``pages/<sha>/<page>-f<NN>.png`` is mapped back to its clip by replaying the PRODUCTION native-page harvest order of
``km.ingest.parse._pdf_native_page``: oversized ruled-table rasters (find_tables order), then placed rasters >= min_edge_px with a
resolvable xref (get_image_info order), then vector clusters (the ``km.ingest.figures.pdf_vector_figures`` loop). The k-th
exported candidate is f<k>. The mapping is VALID iff the candidate re-rendered as production renders it has the stored PNG's
pixel size (byte equality is recorded too). The class then reads ONLY the page's text-layer words inside the clip.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import fitz

from km.common.config import count_tokens
from km.common.mupdf import page_drawings, page_find_tables, page_image_info, page_pixmap
from km.ingest.figures import (
    _PAGE_FURNITURE_FRAC,
    _mostly_inside,
    _rect_area,
    _union,
    cluster_drawing_rects,
    figure_config,
    png_safe_pixmap,
)
from km.ingest.parse import _tokenizer_for, rows_to_gfm, table_is_layout_artifact

Rect4 = tuple[float, float, float, float]

#: PREREG P2 (iii)
MIN_WORDS = 3
MIN_DIGIT_WORDS = 1
FULLPAGE_FRAC = 0.5
TABLE_DPI = 200  # parse.py's hard-coded oversized-table raster dpi

_WORD = re.compile(r"[^\W_]")
_DIGIT = re.compile(r"\d")
_FIG_NO = re.compile(r"-f(\d{2,})\.png$")


@dataclass(frozen=True)
class Candidate:
    kind: str  # pdf-table-raster | pdf-raster | pdf-vector
    clip: Rect4
    xref: int = 0


@dataclass(frozen=True)
class FigureB1:
    kind: str
    cls: str
    valid: bool
    bytes_equal: bool
    n_words: int
    n_digit: int
    area_frac: float
    clip_text: str  # held in memory only (corpus text) — never written


def _r4(r: fitz.Rect) -> Rect4:
    return (float(r.x0), float(r.y0), float(r.x1), float(r.y1))


def page_candidates(
    pdf: fitz.Document, page: fitz.Page, cfg: dict, xref_cache: Any
) -> list[Candidate]:
    """The page's exported-figure candidates in production export order (no file is written)."""
    settings = figure_config(cfg)
    out: list[Candidate] = []
    target = int(cfg.get("chunk", {}).get("target_tokens_max", 900))
    table_boxes: list[fitz.Rect] = []
    for tab in page_find_tables(page).tables:
        rows = tab.extract()
        if table_is_layout_artifact(rows):
            continue
        gfm = rows_to_gfm(rows)
        if not gfm:
            continue
        bbox = fitz.Rect(tab.bbox)
        table_boxes.append(bbox)
        if count_tokens(gfm, _tokenizer_for(cfg)) > target:
            out.append(Candidate("pdf-table-raster", _r4(bbox)))
    min_edge = int(settings["min_edge_px"])
    for info in page_image_info(page, hashes=True):
        if info.get("width", 0) < min_edge or info.get("height", 0) < min_edge:
            continue
        xref = xref_cache.xref_for(page, info)
        if not xref:
            continue
        out.append(Candidate("pdf-raster", _r4(fitz.Rect(info["bbox"]) & page.rect), int(xref)))
    if not settings["enabled"]:
        return out
    drawings = page_drawings(page)
    if len(drawings) > int(settings["pdf_vector_max_paths_per_page"]):
        return out
    page_area = abs(page.rect.x1 - page.rect.x0) * abs(page.rect.y1 - page.rect.y0)
    rects = [fitz.Rect(d["rect"]) for d in drawings]
    keep = [i for i, r in enumerate(rects) if _rect_area(r) < _PAGE_FURNITURE_FRAC * page_area]
    groups = cluster_drawing_rects(
        [rects[i] for i in keep], float(settings["pdf_vector_cluster_gap_pt"])
    )
    pad = float(settings["pdf_vector_clip_pad_pt"])
    for group in groups:
        if len(group) < int(settings["pdf_vector_min_paths"]):
            continue
        box = _union(rects[keep[i]] for i in group)
        if (
            page_area <= 0
            or _rect_area(box) < float(settings["pdf_vector_min_area_frac"]) * page_area
        ):
            continue
        if _mostly_inside(box, table_boxes):
            continue
        clip = fitz.Rect(fitz.Rect(box) + (-pad, -pad, pad, pad)) & page.rect
        out.append(Candidate("pdf-vector", _r4(clip)))
    return out


def render_candidate(
    pdf: fitz.Document, page: fitz.Page, cand: Candidate, cfg: dict
) -> bytes | None:
    """The PNG bytes production writes for this candidate; None when the render fails (production drops it)."""
    try:
        if cand.kind == "pdf-raster":
            return png_safe_pixmap(fitz.Pixmap(pdf, cand.xref)).tobytes("png")
        dpi = (
            TABLE_DPI
            if cand.kind == "pdf-table-raster"
            else int(figure_config(cfg)["pdf_vector_clip_dpi"])
        )
        return png_safe_pixmap(page_pixmap(page, clip=fitz.Rect(cand.clip), dpi=dpi)).tobytes("png")
    except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase):
        return None


def png_dims(data: bytes) -> tuple[int, int] | None:
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    w, h = struct.unpack(">II", data[16:24])
    return int(w), int(h)


def clip_counts(words: list[tuple[Any, ...]], clip: Rect4) -> tuple[int, int, str]:
    """(words with a letter or digit, of them holding a digit, their text joined) for words whose bbox CENTRE is inside clip."""
    x0, y0, x1, y1 = clip
    n = d = 0
    kept: list[str] = []
    for w in words:
        cx, cy = (float(w[0]) + float(w[2])) / 2.0, (float(w[1]) + float(w[3])) / 2.0
        if not (x0 <= cx <= x1 and y0 <= cy <= y1):
            continue
        s = str(w[4])
        if not _WORD.search(s):
            continue
        n += 1
        d += int(bool(_DIGIT.search(s)))
        kept.append(s)
    return n, d, " ".join(kept)


def classify(kind: str, n_words: int, n_digit: int, area_frac: float, valid: bool) -> str:
    """PREREG P2 (iii), in order: NOCLIP, FULLPAGE, BACKED, UNBACKED, PARTIAL."""
    if not valid:
        return "NOCLIP"
    if kind == "pdf-raster" and area_frac >= FULLPAGE_FRAC:
        return "FULLPAGE"
    if n_words >= MIN_WORDS and n_digit >= MIN_DIGIT_WORDS:
        return "BACKED"
    if n_words == 0:
        return "UNBACKED"
    return "PARTIAL"


def fig_no(path: str) -> int | None:
    m = _FIG_NO.search(path)
    return int(m.group(1)) if m else None


def classify_page(
    pdf: fitz.Document, pno: int, stored: dict[str, Path], cfg: dict, xref_cache: Any
) -> dict[str, FigureB1]:
    """B1 for the figures of ONE native page; ``stored`` maps figure path -> the stored PNG file."""
    page = pdf[pno - 1]
    cands = page_candidates(pdf, page, cfg, xref_cache)
    words = cast(Any, page).get_text("words")
    pr = page.rect
    page_area = abs(pr.x1 - pr.x0) * abs(pr.y1 - pr.y0)
    out: dict[str, FigureB1] = {}
    for path, png_path in stored.items():
        k = fig_no(path)
        if k is None or k < 1 or k > len(cands):
            out[path] = FigureB1("?", "NOCLIP", False, False, 0, 0, 0.0, "")
            continue
        cand = cands[k - 1]
        mine = render_candidate(pdf, page, cand, cfg)
        try:
            theirs = Path(png_path).read_bytes()
        except OSError:
            theirs = b""
        valid = (
            mine is not None and png_dims(mine) is not None and png_dims(mine) == png_dims(theirs)
        )
        clip = fitz.Rect(cand.clip) & pr
        frac = (_rect_area(clip) / page_area) if page_area > 0 else 0.0
        n, d, text = clip_counts(words, cand.clip)
        out[path] = FigureB1(
            kind=cand.kind,
            cls=classify(cand.kind, n, d, frac, valid),
            valid=valid,
            bytes_equal=bool(mine is not None and mine == theirs),
            n_words=n,
            n_digit=d,
            area_frac=frac,
            clip_text=text,
        )
    return out
