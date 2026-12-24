"""OI-433 L17 synthetic re-test (R-145-36): DRAW a generated table on a full page (Pillow only).

A whole page at the production page size (A4 at km.toml ``[ocr].dpi`` = 200: 1654 x 2339 pixels), not a tight crop:
a title, a paragraph, a caption, the table, a paragraph and a page number, so the layout reader meets the table where
it meets one on a scanned report page. Merged cells are drawn merged (no rule through them, the label printed once,
centred or at the top of its block). A right-to-left table (fa, ar) is drawn mirrored — its first logical column at the
right — with shaped text (Pillow's raqm layout).

A :class:`Style` carries every layout choice (font, size, rule set, shading, alignment, stretch, orientation) and the
RULE FAULTS of the page's tier: fainter rules, rules broken by gaps and rules missing altogether. Those need the rule
geometry, so they are made here at draw time and not by ``degrade.py`` (which works on the finished image). No blob,
stamp, streak or picture is ever drawn: a ``Picture`` element would send the page off the layout reader's own route.

Deterministic: one ``random.Random`` per page drives every choice; no clock, no environment.
"""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from oi433_l17syn.gen import Cell, TableSpec
from oi433_l17syn.lexicon import LEX

PAGE_DPI = 200
PAGE_PORTRAIT = (1654, 2339)
FONT_DIRS = ("/usr/share/fonts/truetype", "/usr/share/fonts/opentype")
#: (regular, bold, face index, has Latin letters) per script family. Only fonts whose glyph coverage was checked.
FONTS: dict[str, tuple[tuple[str, str, int, bool], ...]] = {
    "latin": (
        ("dejavu/DejaVuSans.ttf", "dejavu/DejaVuSans-Bold.ttf", 0, True),
        ("dejavu/DejaVuSerif.ttf", "dejavu/DejaVuSerif-Bold.ttf", 0, True),
        ("liberation/LiberationSans-Regular.ttf", "liberation/LiberationSans-Bold.ttf", 0, True),
        ("liberation/LiberationSerif-Regular.ttf", "liberation/LiberationSerif-Bold.ttf", 0, True),
        ("freefont/FreeSerif.ttf", "freefont/FreeSerifBold.ttf", 0, True),
    ),
    "cjk": (
        ("noto/NotoSansCJK-Regular.ttc", "noto/NotoSansCJK-Bold.ttc", 2, True),
        ("noto/NotoSerifCJK-Regular.ttc", "noto/NotoSerifCJK-Bold.ttc", 2, True),
    ),
    "arabic": (
        ("noto/NotoNaskhArabic-Regular.ttf", "noto/NotoNaskhArabic-Bold.ttf", 0, False),
        ("noto/NotoSansArabic-Regular.ttf", "noto/NotoSansArabic-Bold.ttf", 0, False),
        ("dejavu/DejaVuSans.ttf", "dejavu/DejaVuSans-Bold.ttf", 0, True),
        ("freefont/FreeSerif.ttf", "freefont/FreeSerifBold.ttf", 0, True),
    ),
}
SCRIPT = {"en": "latin", "es": "latin", "ru": "latin", "zh": "cjk", "fa": "arabic", "ar": "arabic"}
RULE_SETS = ("grid", "grid", "grid", "hlines", "box", "booktabs")
#: rule faults per tier: (grey low, grey high, gap probability per rule, longest gap px, drop probability per rule)
RULE_FAULTS: dict[str, tuple[int, int, float, int, float]] = {
    "clean": (0, 40, 0.0, 0, 0.0),
    "light": (0, 90, 0.05, 10, 0.0),
    "medium": (40, 150, 0.25, 22, 0.03),
    "heavy": (90, 190, 0.5, 40, 0.08),
}


class Overflow(Exception):
    """The table does not fit the page at this font size."""


@dataclass(frozen=True)
class Style:
    font: int  # index into FONTS[script]
    size: int  # body font size in pixels
    rules: str  # grid | hlines | box | booktabs
    rule_width: int
    rule_grey: int
    gap_prob: float
    gap_max: int
    drop_prob: float
    bold_header: bool
    shade_header: int  # 0 = none, else the header fill grey
    align: str  # start | center
    valign_merged: str  # center | top
    stretch: float  # 0 = natural width, else the share of the text width the table fills
    landscape: bool
    pad: int
    margin: int
    paragraphs_before: int
    paragraphs_after: int

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def font_has_latin(lang: str, font_index: int) -> bool:
    return FONTS[SCRIPT[lang]][font_index][3]


def make_style(rng: random.Random, lang: str, tier: str) -> Style:
    g_lo, g_hi, gap_prob, gap_max, drop = RULE_FAULTS[tier]
    fonts = FONTS[SCRIPT[lang]]
    return Style(
        font=rng.randrange(len(fonts)),
        size=rng.choice((22, 24, 25, 26, 28, 30, 32)),
        rules=rng.choice(RULE_SETS),
        rule_width=rng.choice((1, 2, 2, 3))
        if tier in ("clean", "light")
        else rng.choice((1, 1, 2)),
        rule_grey=rng.randint(g_lo, g_hi),
        gap_prob=gap_prob,
        gap_max=gap_max,
        drop_prob=drop,
        bold_header=rng.random() < 0.5,
        shade_header=rng.choice((0, 0, 0, 225, 235)),
        align=rng.choice(("start", "start", "center")),
        valign_merged=rng.choice(("center", "center", "top")),
        stretch=rng.choice((0.0, 0.0, 0.9, 1.0)),
        landscape=rng.random() < 0.15,
        pad=rng.choice((8, 10, 12, 14)),
        margin=rng.choice((120, 140, 160, 180)),
        paragraphs_before=rng.choice((1, 1, 2)),
        paragraphs_after=rng.choice((0, 1, 1)),
    )


@lru_cache(maxsize=256)
def _font(rel: str, index: int, size: int) -> Any:
    from PIL import ImageFont

    for d in FONT_DIRS:
        p = Path(d) / rel
        if p.is_file():
            return ImageFont.truetype(
                str(p), size, index=index, layout_engine=ImageFont.Layout.RAQM
            )
    raise FileNotFoundError(f"font {rel} not installed under {FONT_DIRS}")


def fonts_missing() -> list[str]:
    """Every font file the kit names that is not installed ([] = the pack can be drawn on this host)."""
    out = []
    for fam in FONTS.values():
        for reg, bold, _i, _l in fam:
            for rel in (reg, bold):
                if not any((Path(d) / rel).is_file() for d in FONT_DIRS) and rel not in out:
                    out.append(rel)
    return out


class _Pen:
    """Text measuring and drawing for one language (direction and shaping language fixed)."""

    def __init__(self, draw: Any, lang: str, style: Style) -> None:
        self.draw = draw
        self.lang = lang
        self.rtl = lang in ("fa", "ar")
        reg, bold, index, _latin = FONTS[SCRIPT[lang]][style.font]
        self.files = (reg, bold, index)
        self.kw: dict[str, Any] = {"direction": "rtl" if self.rtl else "ltr", "language": lang}

    def font(self, size: int, bold: bool = False) -> Any:
        return _font(self.files[1] if bold else self.files[0], self.files[2], size)

    def width(self, text: str, font: Any) -> float:
        return float(font.getlength(text, **self.kw)) if text else 0.0

    def wrap(self, text: str, font: Any, max_w: float) -> list[str]:
        if not text:
            return [""]
        if self.width(text, font) <= max_w:
            return [text]
        cjk = self.lang == "zh"
        tokens = list(text) if cjk else text.split(" ")
        joiner = "" if cjk else " "
        lines: list[str] = []
        cur = ""
        for tok in tokens:
            trial = tok if not cur else cur + joiner + tok
            if self.width(trial, font) <= max_w or not cur:
                cur = trial
            else:
                lines.append(cur)
                cur = tok
        lines.append(cur)
        return lines

    def text(self, x: float, y: float, text: str, font: Any, anchor: str, fill: int = 0) -> None:
        if text:
            self.draw.text((x, y), text, font=font, fill=fill, anchor=anchor, **self.kw)


def _rule(
    draw: Any, rng: random.Random, style: Style, p0: tuple[int, int], p1: tuple[int, int]
) -> None:
    """One rule segment with the page's faults: dropped, or broken by gaps, at the page's rule grey."""
    if style.drop_prob and rng.random() < style.drop_prob:
        return
    horizontal = p0[1] == p1[1]
    length = (p1[0] - p0[0]) if horizontal else (p1[1] - p0[1])
    if length <= 0:
        return
    runs: list[tuple[int, int]] = [(0, length)]
    if style.gap_prob and rng.random() < style.gap_prob:
        runs = []
        at = 0
        while at < length:
            run = rng.randint(30, 160)
            runs.append((at, min(length, at + run)))
            at += run + rng.randint(3, max(3, style.gap_max))
    for a, b in runs:
        if horizontal:
            draw.line(
                [(p0[0] + a, p0[1]), (p0[0] + b, p0[1])],
                fill=style.rule_grey,
                width=style.rule_width,
            )
        else:
            draw.line(
                [(p0[0], p0[1] + a), (p0[0], p0[1] + b)],
                fill=style.rule_grey,
                width=style.rule_width,
            )


def render_page(
    spec: TableSpec, style: Style, seed: int, *, size_cut: int = 0
) -> tuple[Any, tuple[int, int, int, int]]:
    """The page image (mode ``L``) and the table's box (x0, y0, x1, y1). Raises :class:`Overflow` when the table
    does not fit; the caller retries with ``size_cut`` (pixels off the font size)."""
    from PIL import Image, ImageDraw

    rng = random.Random(f"draw:{seed}")
    w, h = PAGE_PORTRAIT if not style.landscape else (PAGE_PORTRAIT[1], PAGE_PORTRAIT[0])
    img = Image.new("L", (w, h), 255)
    draw = ImageDraw.Draw(img)
    pen = _Pen(draw, spec.lang, style)
    size = style.size - size_cut
    if size < 15:
        raise Overflow("font size floor reached")
    body, head, title_font = (
        pen.font(size),
        pen.font(size, style.bold_header),
        pen.font(round(size * 1.45), True),
    )
    lex = LEX[spec.lang]
    line_h = round(size * (1.75 if spec.rtl else 1.4))
    left, right = style.margin, w - style.margin
    avail = right - left
    start_x = right if spec.rtl else left
    start_anchor = "ra" if spec.rtl else "la"
    y = style.margin

    def paragraph(texts: list[str], font: Any, gap: int) -> None:
        nonlocal y
        for line in pen.wrap(" ".join(texts), font, avail):
            pen.text(start_x, y, line, font, start_anchor)
            y += line_h if font is body else round(line_h * 1.45)
        y += gap

    paragraph([rng.choice(lex["title"])], title_font, round(size * 0.9))
    for _ in range(style.paragraphs_before):
        paragraph(rng.sample(list(lex["sentences"]), rng.choice((2, 3))), body, round(size * 0.8))
    paragraph([rng.choice(lex["caption"]).format(n=rng.randint(1, 12))], body, round(size * 0.5))

    # ---- column widths
    pad = style.pad
    singles = [c for c in spec.cells if c.colspan == 1]
    natural = [0.0] * spec.n_cols
    for c in singles:
        f = head if c.row < spec.header_rows else body
        natural[c.col] = max(natural[c.col], pen.width(c.text, f) + 2 * pad)
    cap = avail * 0.36
    widths = [max(70.0, min(n, cap)) for n in natural]
    total = sum(widths)
    if total > avail:
        widths = [x * avail / total for x in widths]
    elif style.stretch:
        widths = [x * (avail * style.stretch) / total for x in widths]
    widths_px = [max(40, round(x)) for x in widths]
    table_w = sum(widths_px)
    # column x ranges in DRAWN order (mirrored for a right-to-left table)
    x_of: dict[int, tuple[int, int]] = {}
    if spec.rtl:
        x = right
        for col in range(spec.n_cols):
            x_of[col] = (x - widths_px[col], x)
            x -= widths_px[col]
        table_x0, table_x1 = right - table_w, right
    else:
        x = left
        for col in range(spec.n_cols):
            x_of[col] = (x, x + widths_px[col])
            x += widths_px[col]
        table_x0, table_x1 = left, left + table_w

    def span_x(c: Cell) -> tuple[int, int]:
        xs = [x_of[col] for col in range(c.col, c.col + c.colspan)]
        return min(a for a, _b in xs), max(b for _a, b in xs)

    # ---- wrapped lines and row heights
    lines: dict[tuple[int, int], list[str]] = {}
    row_h = [line_h + 2 * pad] * spec.n_rows
    for c in spec.cells:
        f = head if c.row < spec.header_rows else body
        x0, x1 = span_x(c)
        ls = pen.wrap(c.text, f, x1 - x0 - 2 * pad)
        lines[(c.row, c.col)] = ls
        need = len(ls) * line_h + 2 * pad
        if c.rowspan == 1:
            row_h[c.row] = max(row_h[c.row], need)
    for c in spec.cells:  # a merged cell taller than its rows: the last covered row takes the rest
        if c.rowspan > 1:
            have = sum(row_h[c.row : c.row + c.rowspan])
            need = len(lines[(c.row, c.col)]) * line_h + 2 * pad
            if need > have:
                row_h[c.row + c.rowspan - 1] += need - have
    y_top = y
    y_of = [y_top]
    for rh in row_h:
        y_of.append(y_of[-1] + rh)
    bottom_room = style.margin + line_h * (2 + 3 * style.paragraphs_after)
    if y_of[-1] > h - bottom_room:
        raise Overflow(f"table bottom {y_of[-1]} beyond {h - bottom_room}")

    # ---- shading, text
    if style.shade_header:
        draw.rectangle(
            [table_x0, y_of[0], table_x1, y_of[spec.header_rows]], fill=style.shade_header
        )
    for c in spec.cells:
        f = head if c.row < spec.header_rows else body
        x0, x1 = span_x(c)
        cy0, cy1 = y_of[c.row], y_of[c.row + c.rowspan]
        ls = lines[(c.row, c.col)]
        block = len(ls) * line_h
        if c.rowspan > 1 and style.valign_merged == "top":
            ty = cy0 + pad
        else:
            ty = cy0 + max(pad, (cy1 - cy0 - block) // 2)
        centre = style.align == "center" or c.row < spec.header_rows
        for i, line in enumerate(ls):
            if centre:
                pen.text((x0 + x1) / 2, ty + i * line_h, line, f, "ma")
            elif spec.rtl:
                pen.text(x1 - pad, ty + i * line_h, line, f, "ra")
            else:
                pen.text(x0 + pad, ty + i * line_h, line, f, "la")

    # ---- rules: one segment per cell edge, so a merged cell has no rule through it
    hseg: set[tuple[int, int, int]] = set()  # (y, x0, x1)
    vseg: set[tuple[int, int, int]] = set()  # (x, y0, y1)
    for c in spec.cells:
        x0, x1 = span_x(c)
        cy0, cy1 = y_of[c.row], y_of[c.row + c.rowspan]
        hseg.add((cy0, x0, x1))
        hseg.add((cy1, x0, x1))
        vseg.add((x0, cy0, cy1))
        vseg.add((x1, cy0, cy1))
    head_y = y_of[spec.header_rows]
    outer_y = {y_of[0], y_of[-1]}
    # A rule set without inner horizontals still rules off every merged cell's top and bottom edge (across the table,
    # never through a merged cell): otherwise NOTHING on the page says how many rows the cell covers and the known
    # table would not be the only reading of the image.
    group_y = {
        y for c in spec.cells if c.rowspan > 1 for y in (y_of[c.row], y_of[c.row + c.rowspan])
    }
    for yy, x0, x1 in sorted(hseg):
        keep = style.rules in ("grid", "hlines") or yy in outer_y or yy == head_y or yy in group_y
        if keep:
            _rule(draw, rng, style, (x0, yy), (x1, yy))
    for xx, y0, y1 in sorted(vseg):
        if style.rules in ("grid", "box"):
            _rule(draw, rng, style, (xx, y0), (xx, y1))

    # ---- text after the table, page number
    y = y_of[-1] + round(size * 0.9)
    for _ in range(style.paragraphs_after):
        paragraph(rng.sample(list(lex["sentences"]), 2), body, round(size * 0.8))
    pen.text(w / 2, h - style.margin + round(size * 0.6), str(rng.randint(2, 180)), body, "ma")
    return img, (table_x0, y_of[0], table_x1, y_of[-1])
