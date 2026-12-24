#!/usr/bin/env python3
"""OCR gold-page renderer (Wave 1, Task 17).

Renders real corpus-document content (``eval/corpus/docs/``) to raster pages
and emits the OCR gold suite under ``eval/gold/ocr/``:

- ``images/ocr-NNNN.png`` — A4 pages rasterized at 200 DPI via PyMuPDF, using
  the embedded DejaVu fonts (REQUIRED for Cyrillic; base-14 fonts cannot
  render RU);
- ``pages.jsonl`` — one ``km.evalx.goldset.OCRPage`` per line;
- ``manifest.json`` — ``SuiteManifest`` with the pinned content-hash rule.

Same-ground-truth principle: the transcript of every page is emitted by the
renderer itself and is exactly the text drawn (headings carry their markdown
markers; ruled-grid tables are carried as GFM pipe-tables whose cells equal
``TableGold.cells``). Overflow guard: every ``insert_textbox`` return value is
asserted ``>= 0`` — PyMuPDF draws nothing on overflow, and the renderer either
paginates (flowing text) or raises :class:`PageOverflowError`; silent
truncation would poison gold.

Strata (>= 10 pages each, 60–80 total):

- ``en_print`` / ``ru_print`` — straight renders of corpus docs;
- ``mixed``    — bilingual pages interleaving paragraphs of an EN/RU doc pair;
- ``tables``   — ruled grids built from corpus-doc figures; transcript carries
  the GFM pipe-table;
- ``figures``  — simple labeled diagrams (rects + arrows) with captions;
- ``degraded`` — Pillow augmentations (gaussian blur sigma~1.2, noise, +-2 deg
  rotation, JPEG q=35 round-trip) of clean renders; transcript unchanged.

This module is a repo tool, not part of the shipped ``km`` package; tests load
it via importlib. It runs fully offline (NFR-1).
"""

from __future__ import annotations

import argparse
import email
import io
import json
import random
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import fitz  # PyMuPDF
import numpy as np
from PIL import Image, ImageFilter

REPO_ROOT = Path(__file__).resolve().parents[2]

FONT_REGULAR = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
FONT_BOLD = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")

PAGE_RECT = fitz.paper_rect("a4")  # 595.276 x 841.89 pt
MARGIN = 54.0
USABLE_X0 = MARGIN
USABLE_X1 = PAGE_RECT.width - MARGIN
USABLE_Y0 = MARGIN
USABLE_Y1 = PAGE_RECT.height - MARGIN
DPI = 200

# kind -> (bold?, fontsize, space_before, space_after, markdown prefix)
_STYLES: dict[str, tuple[bool, float, float, float, str]] = {
    "h1": (True, 15.0, 0.0, 14.0, "# "),
    "h2": (True, 12.5, 10.0, 10.0, "## "),
    "h3": (True, 11.0, 8.0, 8.0, "### "),
    "para": (False, 10.0, 0.0, 8.0, ""),
}


class PageOverflowError(RuntimeError):
    """A block cannot fit even on an empty page — refusing to truncate gold."""


@dataclass(frozen=True)
class Block:
    """One logical block of flowing text: kind is 'h1' | 'h2' | 'h3' | 'para'."""

    kind: str
    text: str

    def markdown(self) -> str:
        return _STYLES[self.kind][4] + self.text


@dataclass
class RenderedPage:
    """A rasterized page plus its ground-truth transcript (exactly the drawn text)."""

    png: bytes
    transcript: str
    tables: list[list[list[str]]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# low-level drawing helpers
# ---------------------------------------------------------------------------


def _font(bold: bool) -> fitz.Font:
    return fitz.Font(fontfile=str(FONT_BOLD if bold else FONT_REGULAR))


def _insert(
    page: fitz.Page,
    rect: fitz.Rect,
    text: str,
    *,
    bold: bool = False,
    fontsize: float = 10.0,
    align: int = fitz.TEXT_ALIGN_LEFT,
) -> float:
    """``insert_textbox`` wrapper; returns the leftover height (negative = no fit,
    in which case PyMuPDF draws nothing)."""
    fontfile = FONT_BOLD if bold else FONT_REGULAR
    return page.insert_textbox(
        rect,
        text,
        fontname="djvb" if bold else "djv",
        fontfile=str(fontfile),
        fontsize=fontsize,
        align=align,
    )


def _rasterize(page: fitz.Page) -> bytes:
    return page.get_pixmap(dpi=DPI).tobytes("png")


# ---------------------------------------------------------------------------
# flowing text pages (en_print / ru_print / mixed)
# ---------------------------------------------------------------------------


def render_text_pages(blocks: list[Block]) -> list[RenderedPage]:
    """Render blocks onto as many A4 pages as needed (never truncates).

    Each returned page's transcript is the markdown of exactly the blocks drawn
    on it. A single block too large for an empty page raises
    :class:`PageOverflowError`.
    """
    if not blocks:
        raise ValueError("render_text_pages: no blocks to render")
    for block in blocks:
        if block.kind not in _STYLES:
            raise ValueError(f"unknown block kind {block.kind!r}")

    doc = fitz.open()
    pages: list[RenderedPage] = []
    page = doc.new_page(width=PAGE_RECT.width, height=PAGE_RECT.height)
    y = USABLE_Y0
    drawn: list[Block] = []

    def finalize() -> None:
        transcript = "\n\n".join(b.markdown() for b in drawn)
        pages.append(RenderedPage(png=_rasterize(page), transcript=transcript))

    for block in blocks:
        bold, size, before, after, _prefix = _STYLES[block.kind]
        for attempt in (0, 1):
            y_start = y + (before if drawn else 0.0)
            rect = fitz.Rect(USABLE_X0, y_start, USABLE_X1, USABLE_Y1)
            if rect.height > 0:
                leftover = _insert(page, rect, block.text, bold=bold, fontsize=size)
            else:
                leftover = -1.0
            if leftover >= 0:
                assert leftover >= 0  # overflow guard (plan-mandated invariant)
                y = y_start + (rect.height - leftover) + after
                drawn.append(block)
                break
            # did not fit (nothing was drawn); paginate — unless the page is
            # already empty, in which case the block can never fit.
            if not drawn:
                raise PageOverflowError(
                    f"block does not fit an empty page (kind={block.kind}, "
                    f"{len(block.text)} chars): {block.text[:60]!r}..."
                )
            if attempt == 1:  # pragma: no cover - defensive; empty page handled above
                raise PageOverflowError(f"block failed twice: {block.text[:60]!r}")
            finalize()
            page = doc.new_page(width=PAGE_RECT.width, height=PAGE_RECT.height)
            y = USABLE_Y0
            drawn = []
    if drawn:
        finalize()
    doc.close()
    return pages


# ---------------------------------------------------------------------------
# table pages
# ---------------------------------------------------------------------------


def _pipe_table(cells: list[list[str]]) -> str:
    header, *rows = cells
    lines = ["| " + " | ".join(header) + " |"]
    lines.append("| " + " | ".join("---" for _ in header) + " |")
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    return "\n".join(lines)


def _wrap_lines(text: str, width: float, font: fitz.Font, fontsize: float) -> int:
    """Number of lines greedy word-wrap needs inside ``width`` (>= 1)."""
    lines, current = 1, 0.0
    space = font.text_length(" ", fontsize=fontsize)
    for word in text.split():
        w = font.text_length(word, fontsize=fontsize)
        if current > 0 and current + space + w > width:
            lines += 1
            current = w
        else:
            current += (space if current > 0 else 0.0) + w
    return lines


def render_table_page(
    *,
    title: str,
    intro: str,
    cells: list[list[str]],
    note: str | None = None,
) -> RenderedPage:
    """One page: heading, intro paragraph, ruled grid, optional note.

    The transcript carries the grid as a GFM pipe-table whose cells equal the
    ``cells`` argument (== ``TableGold.cells``); ``RenderedPage.tables`` holds
    that same grid.
    """
    if not cells or any(len(row) != len(cells[0]) for row in cells):
        raise ValueError("cells must be a non-empty rectangular grid")

    doc = fitz.open()
    page = doc.new_page(width=PAGE_RECT.width, height=PAGE_RECT.height)
    y = USABLE_Y0

    for kind, text in (("h2", title), ("para", intro)):
        bold, size, _before, after, _prefix = _STYLES[kind]
        rect = fitz.Rect(USABLE_X0, y, USABLE_X1, USABLE_Y1)
        leftover = _insert(page, rect, text, bold=bold, fontsize=size)
        if leftover < 0:
            raise PageOverflowError(f"table page front matter does not fit: {text[:60]!r}")
        y += (rect.height - leftover) + after

    y += 6.0  # breathing room above the grid

    fontsize = 9.0
    pad_x, pad_y = 4.0, 4.0
    line_h = fontsize * 1.35
    usable_w = USABLE_X1 - USABLE_X0
    reg, bld = _font(False), _font(True)
    ncols = len(cells[0])

    natural = [
        max(
            (bld if r == 0 else reg).text_length(row[c], fontsize=fontsize)
            for r, row in enumerate(cells)
        )
        + 2 * pad_x
        + 2.0
        for c in range(ncols)
    ]
    scale = usable_w / sum(natural)
    col_w = [w * scale for w in natural]

    x_edges = [USABLE_X0]
    for w in col_w:
        x_edges.append(x_edges[-1] + w)

    for r, row in enumerate(cells):
        font = bld if r == 0 else reg
        lines = max(
            _wrap_lines(cell, col_w[c] - 2 * pad_x, font, fontsize) for c, cell in enumerate(row)
        )
        row_h = lines * line_h + 2 * pad_y
        if y + row_h > USABLE_Y1:
            raise PageOverflowError(f"table row {r} does not fit on the page: {row!r}")
        for c, cell in enumerate(row):
            cell_rect = fitz.Rect(x_edges[c], y, x_edges[c + 1], y + row_h)
            page.draw_rect(cell_rect, color=(0, 0, 0), width=0.8)
            text_rect = fitz.Rect(
                cell_rect.x0 + pad_x, cell_rect.y0 + pad_y, cell_rect.x1 - pad_x, cell_rect.y1
            )
            leftover = _insert(page, text_rect, cell, bold=(r == 0), fontsize=fontsize)
            if leftover < 0:
                raise PageOverflowError(f"table cell does not fit: {cell!r}")
        y += row_h

    transcript_parts = [f"## {title}", intro, _pipe_table(cells)]
    if note:
        y += 12.0
        rect = fitz.Rect(USABLE_X0, y, USABLE_X1, USABLE_Y1)
        leftover = _insert(page, rect, note, fontsize=10.0)
        if leftover < 0:
            raise PageOverflowError(f"table page note does not fit: {note[:60]!r}")
        transcript_parts.append(note)

    rendered = RenderedPage(
        png=_rasterize(page),
        transcript="\n\n".join(transcript_parts),
        tables=[cells],
    )
    doc.close()
    return rendered


# ---------------------------------------------------------------------------
# figure pages
# ---------------------------------------------------------------------------


def render_figure_page(*, title: str, labels: list[str], caption: str) -> RenderedPage:
    """One page: heading, a row of labeled boxes joined by arrows, a caption.

    Transcript reading order: title, box labels left-to-right, caption.
    """
    if not labels:
        raise ValueError("figure needs at least one labeled box")

    doc = fitz.open()
    page = doc.new_page(width=PAGE_RECT.width, height=PAGE_RECT.height)

    rect = fitz.Rect(USABLE_X0, USABLE_Y0, USABLE_X1, USABLE_Y1)
    leftover = _insert(page, rect, title, bold=True, fontsize=_STYLES["h2"][1])
    if leftover < 0:
        raise PageOverflowError(f"figure title does not fit: {title!r}")

    n = len(labels)
    gap = 36.0
    usable_w = USABLE_X1 - USABLE_X0
    box_w = (usable_w - (n - 1) * gap) / n
    box_h = 72.0
    box_y = 200.0
    fontsize = 9.5
    line_h = fontsize * 1.35
    font = _font(False)

    for i, label in enumerate(labels):
        x0 = USABLE_X0 + i * (box_w + gap)
        box = fitz.Rect(x0, box_y, x0 + box_w, box_y + box_h)
        page.draw_rect(box, color=(0, 0, 0), width=1.2)
        lines = _wrap_lines(label, box_w - 12.0, font, fontsize)
        text_y0 = box_y + max(6.0, (box_h - lines * line_h) / 2)
        text_rect = fitz.Rect(box.x0 + 6.0, text_y0, box.x1 - 6.0, box.y1 - 2.0)
        leftover = _insert(page, text_rect, label, fontsize=fontsize, align=fitz.TEXT_ALIGN_CENTER)
        if leftover < 0:
            raise PageOverflowError(f"figure label does not fit its box: {label!r}")
        if i < n - 1:  # arrow to the next box
            y_mid = box_y + box_h / 2
            x1, x2 = box.x1, box.x1 + gap
            page.draw_line(fitz.Point(x1, y_mid), fitz.Point(x2, y_mid), width=1.2)
            page.draw_line(fitz.Point(x2 - 7, y_mid - 4), fitz.Point(x2, y_mid), width=1.2)
            page.draw_line(fitz.Point(x2 - 7, y_mid + 4), fitz.Point(x2, y_mid), width=1.2)

    caption_rect = fitz.Rect(USABLE_X0, box_y + box_h + 42.0, USABLE_X1, USABLE_Y1)
    leftover = _insert(page, caption_rect, caption, fontsize=10.0, align=fitz.TEXT_ALIGN_CENTER)
    if leftover < 0:
        raise PageOverflowError(f"figure caption does not fit: {caption!r}")

    transcript = "\n\n".join([f"## {title}", *labels, caption])
    rendered = RenderedPage(png=_rasterize(page), transcript=transcript)
    doc.close()
    return rendered


# ---------------------------------------------------------------------------
# degradation (Pillow)
# ---------------------------------------------------------------------------


def degrade_png(png: bytes, rng: random.Random) -> bytes:
    """Scan-quality degradation: rotate +-2 deg, gaussian blur sigma 1.2, additive
    noise, JPEG q=35 round-trip. Deterministic for a given ``rng`` state."""
    img = Image.open(io.BytesIO(png)).convert("L")

    angle = rng.uniform(-2.0, 2.0)
    img = img.rotate(angle, resample=Image.BICUBIC, expand=False, fillcolor=255)

    noise_rng = np.random.default_rng(rng.getrandbits(32))
    arr = np.asarray(img, dtype=np.float32)
    arr += noise_rng.normal(0.0, 9.0, size=arr.shape).astype(np.float32)
    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))  # 2-D uint8 -> mode "L"

    img = img.filter(ImageFilter.GaussianBlur(radius=1.2))

    jpeg_buf = io.BytesIO()
    img.save(jpeg_buf, format="JPEG", quality=35)
    img = Image.open(io.BytesIO(jpeg_buf.getvalue()))

    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


# ---------------------------------------------------------------------------
# corpus doc parsing
# ---------------------------------------------------------------------------


def blocks_from_markdown(text: str) -> list[Block]:
    """Markdown -> blocks. Headings keep their level; paragraph hard-wraps are
    joined; literal emphasis markers are dropped from the drawn text (the
    transcript equals the drawn text, not the raw file)."""
    blocks: list[Block] = []
    para_lines: list[str] = []

    def flush() -> None:
        if para_lines:
            text = " ".join(line.strip() for line in para_lines).replace("**", "")
            blocks.append(Block("para", text))
            para_lines.clear()

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            flush()
            continue
        if stripped.startswith("#"):
            flush()
            level = len(stripped) - len(stripped.lstrip("#"))
            kind = {1: "h1", 2: "h2"}.get(level, "h3")
            blocks.append(Block(kind, stripped.lstrip("#").strip()))
        else:
            para_lines.append(stripped)
    flush()
    return blocks


def blocks_from_text_lines(text: str) -> list[Block]:
    """Chat logs (.txt): every non-empty line is one paragraph."""
    return [Block("para", line.strip()) for line in text.splitlines() if line.strip()]


def blocks_from_eml(text: str) -> list[Block]:
    """Email (.eml): body paragraphs only (headers are transport metadata)."""
    # The corpus .eml files are UTF-8 text with 8bit transfer encoding; the
    # message was parsed from an already-decoded str, so take the payload as-is.
    msg = email.message_from_string(text)
    body = str(msg.get_payload())
    blocks: list[Block] = []
    for para in body.split("\n\n"):
        joined = " ".join(line.strip() for line in para.splitlines() if line.strip())
        if joined:
            blocks.append(Block("para", joined))
    return blocks


def load_doc_blocks(corpus_docs_root: Path, rel_path: str) -> list[Block]:
    path = corpus_docs_root / rel_path
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".md":
        return blocks_from_markdown(text)
    if path.suffix == ".txt":
        return blocks_from_text_lines(text)
    if path.suffix == ".eml":
        return blocks_from_eml(text)
    raise ValueError(f"unsupported corpus doc format for OCR rendering: {rel_path}")


def _interleave(a: list[Block], b: list[Block]) -> list[Block]:
    out: list[Block] = []
    for i in range(max(len(a), len(b))):
        if i < len(a):
            out.append(a[i])
        if i < len(b):
            out.append(b[i])
    return out


# ---------------------------------------------------------------------------
# page inventory (real corpus content, per stratum)
# ---------------------------------------------------------------------------

# (corpus-doc path relative to eval/corpus/, pages to take from the render)
EN_PRINT_SPECS: list[tuple[str, int]] = [
    ("docs/techdoc/ns3000-datasheet-en.md", 2),
    ("docs/techdoc/hard-passages-en.md", 2),
    ("docs/techdoc/pkl40-manual-en.md", 1),
    ("docs/techdoc/vikhr120-datasheet-en.md", 1),
    ("docs/textbook/hydraulics-basics-en.md", 1),
    ("docs/textbook/seal-systems-en.md", 1),
    ("docs/standard/stp-7412-pump-acceptance-en.md", 1),
    ("docs/standard/tr-1108-pressure-vessels-en.md", 1),
    ("docs/contract/nova-supply-agreement-en.md", 1),
    ("docs/paper/mtbf-field-survey-en.md", 1),
]

RU_PRINT_SPECS: list[tuple[str, int]] = [
    ("docs/techdoc/ns3000-pasport-ru.md", 1),
    ("docs/techdoc/hard-passages-ru.md", 2),
    ("docs/techdoc/pkl40-rukovodstvo-ru.md", 1),
    ("docs/techdoc/zd25-pasport-ru.md", 1),
    ("docs/techdoc/ns3000m-dopolnenie-ru.md", 1),
    ("docs/textbook/osnovy-gidravliki-ru.md", 1),
    ("docs/textbook/tortsevye-uplotneniya-ru.md", 1),
    ("docs/standard/stp-7412-priemka-nasosov-ru.md", 1),
    ("docs/contract/dogovor-postavki-nasosov-ru.md", 1),
    ("docs/paper/issledovanie-kavitatsii-ru.md", 1),
    ("docs/chat/razbor-avarii-sever-ru.txt", 1),
]

# (EN doc, RU doc) — one bilingual page each, paragraphs interleaved;
# source_doc records the first (EN) document.
MIXED_SPECS: list[tuple[str, str]] = [
    ("docs/techdoc/ns3000-datasheet-en.md", "docs/techdoc/ns3000-pasport-ru.md"),
    ("docs/techdoc/hard-passages-en.md", "docs/techdoc/hard-passages-ru.md"),
    ("docs/techdoc/pkl40-manual-en.md", "docs/techdoc/pkl40-rukovodstvo-ru.md"),
    (
        "docs/standard/stp-7412-pump-acceptance-en.md",
        "docs/standard/stp-7412-priemka-nasosov-ru.md",
    ),
    ("docs/contract/nova-supply-agreement-en.md", "docs/contract/dogovor-postavki-nasosov-ru.md"),
    ("docs/textbook/hydraulics-basics-en.md", "docs/textbook/osnovy-gidravliki-ru.md"),
    ("docs/paper/cavitation-field-study-en.md", "docs/paper/issledovanie-kavitatsii-ru.md"),
    ("docs/paper/vibration-signatures-en.md", "docs/paper/analiz-otkazov-uplotneniy-ru.md"),
    ("docs/email/orion-commissioning-en.eml", "docs/email/perenos-sroka-orion-ru.eml"),
    ("docs/chat/incident-vikhr-review-en.txt", "docs/chat/razbor-avarii-sever-ru.txt"),
]

# Grids built from figures stated in the corpus docs (values verbatim).
TABLE_SPECS: list[dict] = [
    {
        "source_doc": "docs/techdoc/ns3000-datasheet-en.md",
        "title": "Nasos-3000 Centrifugal Pump — Datasheet Summary",
        "intro": "Key figures from the Nasos-3000 technical datasheet.",
        "cells": [
            ["Parameter", "Value"],
            ["Power consumption", "45 kW"],
            ["Efficiency (impeller 265 mm)", "78 %"],
            ["Efficiency (impeller 240 mm)", "71 %"],
            ["Required NPSH", "3.5 m"],
            ["Rated pressure", "1.6 MPa"],
            ["Maximum flow rate", "120 L/s"],
            ["Maximum operating temperature", "105 °C"],
            ["Dry mass", "412 kg"],
            ["Seal material", "EPDM"],
            ["Warranty period", "18 months"],
        ],
        "note": "Efficiency depends on the installed impeller trim; state the trim when ordering.",
    },
    {
        "source_doc": "docs/techdoc/ns3000-pasport-ru.md",
        "title": "Насос-3000. Технические характеристики по паспорту",
        "intro": "Паспортные значения центробежного насоса Насос-3000.",
        "cells": [
            ["Параметр", "Значение"],
            ["Номинальное давление", "1,6 МПа"],
            ["Сухая масса", "415 кг"],
            ["Напряжение питания", "380 В"],
            ["Диаметр рабочего колеса", "265 мм"],
            ["Максимальный расход", "95 л/с"],
            ["Взрывозащищённое исполнение", "не предусмотрено"],
        ],
        "note": "Изготовитель — НПО «Север»; рекламации направляются в адрес изготовителя.",
    },
    {
        "source_doc": "docs/techdoc/vikhr120-datasheet-en.md",
        "title": "Vikhr-120 Slurry Pump — Duty Points",
        "intro": "Figures from the Vikhr-120 technical datasheet.",
        "cells": [
            ["Parameter", "Condition", "Value"],
            ["Maximum flow rate", "standard trim", "80 L/s"],
            ["Maximum flow rate", "reduced trim", "64 L/s"],
            ["Power consumption", "nominal duty", "30 kW"],
            ["Power consumption", "peak duty", "38 kW"],
            ["Required NPSH", "—", "4 m"],
            ["Rated pressure", "—", "1 MPa"],
            ["Seal material", "—", "FKM"],
        ],
        "note": "The Vikhr-120 is a slurry pump; do not confuse it with the Vikhr-120K.",
    },
    {
        "source_doc": "docs/techdoc/hard-passages-en.md",
        "title": "Orion Engineering Notes — Key Figures",
        "intro": "Condition-scoped values collected in technical note TD-77.",
        "cells": [
            ["Item", "Condition", "Value"],
            ["Nasos-3000 efficiency", "265 mm impeller", "78 %"],
            ["Nasos-3000 efficiency", "240 mm impeller", "71 %"],
            ["PKL-40 response time", "firmware 2.1", "40 ms"],
            ["PKL-40 scan cycle", "any firmware", "20 ms"],
            ["Delta-2 scan cycle", "fast profile", "10 ms"],
            ["Delta-2 scan cycle", "standard profile", "50 ms"],
        ],
        "note": "Values are quoted from the governing documents; scope matters for every row.",
    },
    {
        "source_doc": "docs/paper/mtbf-field-survey-en.md",
        "title": "MTBF Field Survey — Two-Site Results",
        "intro": "Mean time between failures from the 36-month Orion-program survey.",
        "cells": [
            ["Unit", "Scope", "MTBF"],
            ["Nasos-3000", "Sever pumping station", "18000 h"],
            ["Nasos-3000", "Baltika coastal terminal", "26000 h"],
            ["Nasos-3000M", "pooled, both sites", "21000 h"],
            ["GT-80 mechanical seal", "all monitored units", "11000 h"],
        ],
        "note": "Site conditions strongly modulate legacy-fleet reliability; always state the site.",
    },
    {
        "source_doc": "docs/contract/nova-supply-agreement-en.md",
        "title": "Supply Agreement NOVA-2024-17 — Contractual Requirements",
        "intro": "Obligations fixed in the supply agreement for the Orion program.",
        "cells": [
            ["Item", "Requirement"],
            ["Nasos-3000 warranty period", "24 months"],
            ["GT-80 mechanical seal warranty period", "12 months"],
            ["Vikhr-120 certification", "ATEX"],
            ["Orion commissioning date", "30 September 2025"],
            ["Governing standard", "STP-7412"],
        ],
        "note": "Equipment supplied under the Agreement shall conform to STP-7412 before shipment.",
    },
    {
        "source_doc": "docs/techdoc/ns3000m-dopolnenie-ru.md",
        "title": "Насос-3000М. Температурные режимы и характеристики",
        "intro": "Значения из дополнения к паспорту модернизированного насоса Насос-3000М.",
        "cells": [
            ["Параметр", "Условие", "Значение"],
            ["Максимальная рабочая температура", "уплотнение EPDM", "90 °C"],
            ["Максимальная рабочая температура", "уплотнение FKM", "140 °C"],
            ["Диаметр рабочего колеса", "—", "270 мм"],
            ["КПД", "—", "78 %"],
            ["Материал уплотнения", "—", "фторопласт (PTFE)"],
        ],
        "note": "В заявках на ремонт указывайте тип установленного торцевого уплотнения.",
    },
    {
        "source_doc": "docs/chat/zhurnal-smeny-ru.txt",
        "title": "Журнал смены. Сводка замеров",
        "intro": "Значения, зафиксированные сменой по SCADA-пакету «Вектор».",
        "cells": [
            ["Оборудование", "Параметр", "Значение"],
            ["Вихрь-120", "уровень шума", "80 дБ(А)"],
            ["Насос-3000", "уровень шума", "84 дБ(А)"],
            ["Насос-3000", "потребляемая мощность", "46 кВт"],
            ["Терминал «Балтика»", "состояние", "в работе"],
        ],
        "note": "Задвижку ЗД-25 осмотрели специалисты НПО «Север».",
    },
    {
        "source_doc": "docs/standard/stp-7412-priemka-nasosov-ru.md",
        "title": "СТП-7412. Критерии приёмки",
        "intro": "Требования стандарта СТП-7412 к приёмо-сдаточным испытаниям.",
        "cells": [
            ["Требование", "Значение"],
            ["Уровень шума насоса Насос-3000", "80 дБ(А)"],
            ["КПД оборудования класса «центробежный насос»", "70 %"],
            ["Сертификация изделия Вихрь-120К", "ATEX"],
        ],
        "note": "Насос-3000 должен соответствовать требованиям СТП-7412 до отгрузки.",
    },
    {
        "source_doc": "docs/techdoc/zd25-pasport-ru.md",
        "title": "Задвижка ЗД-25. Паспортные данные",
        "intro": "Характеристики клиновой задвижки ЗД-25 с ручным приводом.",
        "cells": [
            ["Параметр", "Значение"],
            ["Сухая масса", "68 кг"],
            ["Максимальная рабочая температура", "120 °C"],
            ["Номинальное давление", "2,5 МПа"],
            ["Нормативный документ", "ТР-1108"],
        ],
        "note": "При назначении номинального давления учитывался гидравлический удар.",
    },
    {
        "source_doc": "docs/techdoc/hard-passages-ru.md",
        "title": "ТД-78. Сводные значения по программе «Орион»",
        "intro": "Значения из сводных инженерных заметок программы модернизации «Орион».",
        "cells": [
            ["Объект", "Параметр", "Значение"],
            ["Блок управления Вектор-М", "напряжение питания", "24 В"],
            ["SCADA-пакет «Вектор»", "версия", "5.2"],
            ["Насос-3000, станция «Север»", "наработка на отказ", "17 800 ч"],
            ["Насос-3000М", "КПД по паспорту", "78 %"],
            ["ПКЛ-40, прошивка 3.0", "время отклика", "25 мс"],
        ],
        "note": "Слово «Север» означает и поставщика (НПО «Север»), и площадку (станцию).",
    },
]

FIGURE_SPECS: list[dict] = [
    {
        "source_doc": "docs/techdoc/ns3000-datasheet-en.md",
        "title": "Pumping unit layout",
        "labels": ["Electric motor", "Coupling", "Nasos-3000 pump"],
        "caption": "Figure 1 — Nasos-3000 pumping unit: drive train and pump.",
    },
    {
        "source_doc": "docs/chat/razbor-avarii-sever-ru.txt",
        "title": "Тракт затворной жидкости",
        "labels": [
            "Бак затворной жидкости",
            "Вентиль подводящей линии",
            "Торцевое уплотнение ГТ-80",
        ],
        "caption": "Рис. 1 — Подача затворной жидкости к торцевому уплотнению ГТ-80.",
    },
    {
        "source_doc": "docs/techdoc/hard-passages-en.md",
        "title": "Measurement and control loop",
        "labels": ["DF-7 sensor", "PKL-40 controller", "Actuator"],
        "caption": "Figure 2 — Control loop with the PKL-40 controller (scan cycle 20 ms).",
    },
    {
        "source_doc": "docs/techdoc/hard-passages-ru.md",
        "title": "Контур управления",
        "labels": ["Датчик ДФ-7", "Контроллер ПКЛ-40", "Задвижка ЗД-25"],
        "caption": "Рис. 2 — Контур управления: датчик, контроллер, исполнительный механизм.",
    },
    {
        "source_doc": "docs/textbook/hydraulics-basics-en.md",
        "title": "Suction line arrangement",
        "labels": ["Feed tank", "Suction strainer", "Nasos-3000 pump"],
        "caption": "Figure 3 — Suction line of the Nasos-3000; keep an NPSH margin of at least 1.5 m.",
    },
    {
        "source_doc": "docs/standard/stp-7412-priemka-nasosov-ru.md",
        "title": "Схема приёмо-сдаточных испытаний",
        "labels": ["Испытательный стенд", "Насос-3000", "Пункт замера шума"],
        "caption": "Рис. 3 — Схема приёмки по СТП-7412: уровень шума не выше 80 дБ(А).",
    },
    {
        "source_doc": "docs/techdoc/vikhr120-datasheet-en.md",
        "title": "Vikhr-120 duty modes",
        "labels": ["Nominal duty: 30 kW", "Peak duty: 38 kW"],
        "caption": "Figure 4 — Vikhr-120 power draw by duty mode.",
    },
    {
        "source_doc": "docs/techdoc/hard-passages-ru.md",
        "title": "Объекты программы «Орион»",
        "labels": ["НПО «Север» — поставщик", "Станция «Север» — площадка", "Терминал «Балтика»"],
        "caption": "Рис. 4 — Объекты программы «Орион»: поставщик и две площадки.",
    },
    {
        "source_doc": "docs/textbook/seal-systems-en.md",
        "title": "GT-80 mechanical seal — main elements",
        "labels": ["Rotating face", "Stationary face", "Barrier fluid port"],
        "caption": "Figure 5 — GT-80 mechanical end-face seal: main elements.",
    },
    {
        "source_doc": "docs/techdoc/hard-passages-ru.md",
        "title": "Диспетчеризация насосного агрегата",
        "labels": ["SCADA «Вектор» 5.2", "Блок управления Вектор-М", "Насосный агрегат"],
        "caption": "Рис. 5 — Диспетчеризация: SCADA-пакет и блок управления (питание 24 В).",
    },
]

# Which clean pages get a degraded variant: (stratum, ordinal within stratum).
DEGRADED_SOURCES: list[tuple[str, int]] = [
    ("en_print", 0),
    ("en_print", 3),
    ("en_print", 6),
    ("en_print", 9),
    ("ru_print", 0),
    ("ru_print", 4),
    ("ru_print", 7),
    ("ru_print", 10),
    ("mixed", 1),
    ("mixed", 5),
    ("tables", 0),
    ("tables", 7),
]


@dataclass
class PageEntry:
    stratum: str
    page: RenderedPage
    source_doc: str | None


def build_pages(corpus_root: Path, seed: int = 42) -> list[PageEntry]:
    """The full deterministic page inventory, in final id order."""
    rng = random.Random(seed)
    entries: list[PageEntry] = []

    for specs, stratum in ((EN_PRINT_SPECS, "en_print"), (RU_PRINT_SPECS, "ru_print")):
        for rel_path, take in specs:
            pages = render_text_pages(load_doc_blocks(corpus_root, rel_path))
            if len(pages) < take:
                raise RuntimeError(
                    f"{rel_path}: wanted {take} page(s), render produced {len(pages)}"
                )
            entries.extend(PageEntry(stratum, p, rel_path) for p in pages[:take])

    for en_path, ru_path in MIXED_SPECS:
        blocks = _interleave(
            load_doc_blocks(corpus_root, en_path), load_doc_blocks(corpus_root, ru_path)
        )
        page = render_text_pages(blocks)[0]  # one bilingual page per pair
        entries.append(PageEntry("mixed", page, en_path))

    for spec in TABLE_SPECS:
        page = render_table_page(
            title=spec["title"], intro=spec["intro"], cells=spec["cells"], note=spec.get("note")
        )
        entries.append(PageEntry("tables", page, spec["source_doc"]))

    for spec in FIGURE_SPECS:
        page = render_figure_page(
            title=spec["title"], labels=spec["labels"], caption=spec["caption"]
        )
        entries.append(PageEntry("figures", page, spec["source_doc"]))

    by_stratum: dict[str, list[PageEntry]] = {}
    for entry in entries:
        by_stratum.setdefault(entry.stratum, []).append(entry)
    for stratum, ordinal in DEGRADED_SOURCES:
        src = by_stratum[stratum][ordinal]
        degraded = RenderedPage(
            png=degrade_png(src.page.png, rng),
            transcript=src.page.transcript,  # transcript unchanged by design
            tables=src.page.tables,
        )
        entries.append(PageEntry("degraded", degraded, src.source_doc))

    return entries


# ---------------------------------------------------------------------------
# gold-suite emission
# ---------------------------------------------------------------------------


def write_gold_suite(entries: list[PageEntry], gold_root: Path) -> None:
    """Write images/, pages.jsonl and manifest.json under ``<gold_root>/ocr``."""
    from km.evalx.goldset import (
        OCRPage,
        SuiteManifest,
        TableGold,
        compute_content_hash,
        item_stratum,
        serialize_stratum,
    )

    suite_dir = gold_root / "ocr"
    images_dir = suite_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    for stale in images_dir.glob("*.png"):
        stale.unlink()

    pages: list[OCRPage] = []
    for i, entry in enumerate(entries, start=1):
        page_id = f"ocr-{i:04d}"
        image_rel = f"images/{page_id}.png"
        (suite_dir / image_rel).write_bytes(entry.page.png)
        pages.append(
            OCRPage(
                id=page_id,
                image=image_rel,
                stratum=entry.stratum,  # type: ignore[arg-type]
                transcript=entry.page.transcript,
                tables=[TableGold(cells=cells) for cells in entry.page.tables],
                source_doc=entry.source_doc,
            )
        )

    with (suite_dir / "pages.jsonl").open("w", encoding="utf-8") as fh:
        for page in pages:
            fh.write(json.dumps(page.model_dump(), ensure_ascii=False) + "\n")

    strata_counts = dict(
        Counter(serialize_stratum("ocr", item_stratum("ocr", page)) for page in pages)
    )
    manifest = SuiteManifest(
        suite="ocr",
        version="1.0.0-synthetic",
        provenance="synthetic",
        content_hash=compute_content_hash(suite_dir),  # jsonl + images/*.png, pinned rule
        item_count=len(pages),
        strata_counts=strata_counts,
        annotation={},
        created=date.today().isoformat(),
    )
    (suite_dir / "manifest.json").write_text(
        json.dumps(manifest.model_dump(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render the OCR gold page set (Task 17).")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--corpus-root", type=Path, default=REPO_ROOT / "eval" / "corpus")
    parser.add_argument("--gold-root", type=Path, default=REPO_ROOT / "eval" / "gold")
    args = parser.parse_args(argv)

    if not FONT_REGULAR.is_file() or not FONT_BOLD.is_file():
        raise SystemExit(f"DejaVu fonts missing ({FONT_REGULAR}, {FONT_BOLD}) — required for RU")

    entries = build_pages(args.corpus_root, seed=args.seed)
    write_gold_suite(entries, args.gold_root)

    # fail-loud self-check: the emitted suite must pass the Task-2 loader
    from km.evalx.goldset import load_suite

    suite = load_suite(args.gold_root, "ocr", corpus_root=args.corpus_root)
    counts = suite.manifest.strata_counts
    assert 60 <= suite.manifest.item_count <= 80, suite.manifest.item_count
    assert all(v >= 10 for v in counts.values()), counts
    print(f"ocr gold set: {suite.manifest.item_count} pages  strata={counts}")
    print(f"content_hash: {suite.manifest.content_hash}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
