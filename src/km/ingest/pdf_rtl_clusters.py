"""OI-1037 (session 145, lane s145-fapdf; owner ruling R-145-40): right-to-left GLYPH CLUSTERS of a native PDF page.

THE DEFECT. A PDF font may map ONE glyph to SEVERAL characters (a one-to-many ToUnicode entry): the lam-alef ligature
to lam + alef, a final ``meem-yeh`` ligature to meem + yeh, the ``Allah`` ligature to alef + lam + lam + heh. MuPDF
hands the glyph's FIRST character to its text device with the glyph and the others as FILLERS (glyph id -1). Most
Arabic-script PDFs draw a line in VISUAL order (left to right on the page); the text device then puts the line into
logical order by reversing it CHARACTER by character, and the characters of such a glyph come out in reverse. So the
page text reads alef + lam where the page shows lam-alef, and yeh + meem where it shows meem-yeh: the letters are all
there, in an order no reader sees. Measured on every PDF of the e-Final raw store (lane s145-fapdf, probe
p03_cluster_scan, counts only): 29 of 300 PDFs carry such clusters (Farsi and Arabic), 10,635 emitted reversed and 35
in order; the other 271 PDFs carry none and read byte-identical.

THE REPAIR. Evidence first, nothing guessed: a cluster is repaired only when BOTH hold —

* the page's TEXT TRACE (``Page.get_texttrace``: the glyphs as the PDF draws them, with their glyph ids) shows a glyph
  followed by fillers whose characters include a strong right-to-left one (bidi class R / AL), and
* the text device's own characters (``rawdict``: the characters as MuPDF emitted them, with their origins and boxes)
  show, at that glyph's origin, the glyph's character DIRECTLY PRECEDED by its fillers in reverse order, each inside
  the glyph's own box.

Then, and only then, those ``n + 1`` characters are rewritten in the PDF's own order (the glyph's character, then its
fillers). A cluster the device emitted in order (a PDF drawn in logical order, every left-to-right ligature) is never
touched, nor one whose arrangement is neither (counted ``unmatched``), nor one that reads both ways unless its
fillers carry the device's filler signature (counted ``ambiguous``), nor a glyph with any character that is not a
letter or a combining mark. The edit is a PERMUTATION of adjacent
characters of one line: no character is added, removed or changed, the text keeps its length and every other character
keeps its offset. It is applied to MuPDF's own block text (never a rebuilt one: the character read can lack a character
the block read has), through an exact alignment, and a block whose edit cannot be placed character for character keeps
MuPDF's text (counted). A page with no strong right-to-left character is never read twice: its text is byte-identical
by construction.

INV.01 is untouched: canon is still the parser's text and every claim still resolves to an exact canon slice. What
changes is that canon now spells the word as the page shows it. NOT reached (ledgered): a glyph mapped to the WRONG
letters (a font with no usable ToUnicode map; only OCR sees those), and the text-layer route decision
(``km.ingest.parse.page_route`` reads ``Page.get_text()`` as before, so no page changes its OCR route).

KNOWN LIMIT (unguarded but for one case). The rule trusts the ORDER of the characters in the font's ToUnicode entry.
A producer that wrote the entry itself in visual order (lam-alef mapped to alef, lam) gets the right text from MuPDF
by a double reversal, and this repair would undo it. The one such entry that can be told from its letters, an alef
form followed by lam as a two-character glyph (the mirror of lam-alef, by far the commonest right-to-left ligature),
is REFUSED (:func:`visual_order_suspect`: MuPDF's text is kept). Any other visual-order entry is not detected. None
exists in the measured store (probe p03's kinds: no alef + lam glyph, every kind reads in logical order).

Pure and deterministic: :func:`clusters_from_trace`, :func:`line_edits` and :func:`repair_block_text` take plain data;
:func:`page_cluster_index`, :func:`page_block_repairs` and :func:`page_line_texts` are the fitz-reading seams.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import fitz

from km.common.mupdf import page_text_rawdict, page_text_trace

#: Strong right-to-left characters (Hebrew, Arabic and their presentation forms): a page whose block text carries
#: none is never read through the trace (byte-identical by construction, and no extra MuPDF pass).
RTL_CHAR_RE = re.compile(r"[֐-ࣿיִ-﷿ﹰ-ﻼ]")
_RTL_BIDI = frozenset({"R", "AL"})
#: A two-character glyph that reads ALEF FORM + LAM is the lam-alef ligature with its ToUnicode entry written in VISUAL
#: order (see KNOWN LIMIT above): never repaired. Refusing keeps MuPDF's text, which is today's text.
_ALEF_FORMS = frozenset("\u0627\u0622\u0623\u0625\u0671")
_LAM = "\u0644"


def visual_order_suspect(seq: tuple[str, ...]) -> bool:
    return len(seq) == 2 and seq[0] in _ALEF_FORMS and seq[1] == _LAM


#: Glyph origins are matched on a quarter-point grid, a neighbouring cell included (so within half a point).
_GRID = 4.0
#: A filler lies inside its glyph's box up to this many points (MuPDF gives a filler no width, or a share of the box).
_BOX_TOL = 0.05


@dataclass(frozen=True)
class GlyphCluster:
    """One glyph the PDF maps to several characters: ``chars`` in the PDF's own order (the glyph's character, then
    its fillers), at the glyph's origin."""

    chars: tuple[str, ...]
    x: float
    y: float


@dataclass(frozen=True)
class DevChar:
    """One character as the text device emitted it: its origin and the horizontal extent of its box."""

    c: str
    x: float
    y: float
    x0: float
    x1: float


@dataclass
class ClusterTally:
    """Per-page counts (no text): clusters the trace shows, of them found in the device's characters reversed
    (``repaired``), in order, neither (``unmatched``), or both ways without the filler signature (``ambiguous``:
    left alone); edits the alignment could not place; blocks changed."""

    clusters: int = 0
    repaired: int = 0
    in_order: int = 0
    unmatched: int = 0
    ambiguous: int = 0
    unplaced: int = 0
    blocks_changed: int = 0


@dataclass
class ClusterIndex:
    """The page's clusters by (first character, origin grid cell)."""

    by_key: dict[tuple[str, int, int], GlyphCluster] = field(default_factory=dict)

    def add(self, cl: GlyphCluster) -> None:
        self.by_key.setdefault((cl.chars[0], round(cl.x * _GRID), round(cl.y * _GRID)), cl)

    def at(self, ch: DevChar) -> GlyphCluster | None:
        gx, gy = round(ch.x * _GRID), round(ch.y * _GRID)
        for dx in (0, -1, 1):
            for dy in (0, -1, 1):
                cl = self.by_key.get((ch.c, gx + dx, gy + dy))
                if cl is not None:
                    return cl
        return None

    def __bool__(self) -> bool:
        return bool(self.by_key)


def clusters_from_trace(trace: Iterable[Mapping[str, Any]]) -> list[GlyphCluster]:
    """The right-to-left one-to-many glyphs of a page's text trace (``Page.get_texttrace`` spans: ``chars`` is a
    sequence of ``(unicode, glyph id, origin, bbox)``; a filler has glyph id -1). A cluster with no strong
    right-to-left character, or whose characters are all the same, is left out (nothing to put in order); so is a
    visual-order lam-alef entry (:func:`visual_order_suspect`) and a glyph with any character that is not a letter
    or a combining mark (whitespace, format and control characters, digits, punctuation)."""
    out: list[GlyphCluster] = []
    for span in trace:
        chars = span.get("chars") or ()
        i = 0
        while i < len(chars):
            j = i + 1
            if int(chars[i][1]) >= 0:
                while j < len(chars) and int(chars[j][1]) < 0:
                    j += 1
                if j > i + 1:
                    ucs = [int(c[0]) for c in chars[i:j]]
                    if all(0 < u <= 0x10FFFF and not 0xD800 <= u <= 0xDFFF for u in ucs):
                        seq = tuple(chr(u) for u in ucs)
                        if (
                            len(set(seq)) > 1
                            and any(unicodedata.bidirectional(c) in _RTL_BIDI for c in seq)
                            and not visual_order_suspect(seq)
                            # LETTERS AND MARKS ONLY (review m2): a glyph that carries whitespace, a format or
                            # control character (ZWNJ, ZWJ, a bidi mark, a soft hyphen), a digit or punctuation is
                            # left as MuPDF emitted it. The repair never moves a space or a line break, and never
                            # a character the typography pass keeps or strips by its neighbours.
                            and all(unicodedata.category(c)[0] in "LM" for c in seq)
                        ):
                            ox, oy = chars[i][2]
                            out.append(GlyphCluster(seq, float(ox), float(oy)))
            i = j
    return out


def _inside(filler: DevChar, glyph: DevChar) -> bool:
    return filler.x0 >= glyph.x0 - _BOX_TOL and filler.x1 <= glyph.x1 + _BOX_TOL


def _filler_signature(filler: DevChar, glyph: DevChar) -> bool:
    """The text device's own mark of a filler: no width, at the glyph's right edge (review m1; measured on the store
    for 10,435 of 10,596 plain repairs)."""
    return abs(filler.x1 - filler.x0) <= _BOX_TOL and abs(filler.x0 - glyph.x1) <= _BOX_TOL


def line_edits(
    line: Sequence[DevChar], index: ClusterIndex, tally: ClusterTally
) -> list[tuple[int, tuple[str, ...]]]:
    """The reversed clusters of one device line, as ``(start, characters in the PDF's order)``: the ``len`` characters
    from ``start`` are to be rewritten. Edits never overlap."""
    edits: list[tuple[int, tuple[str, ...]]] = []
    used = -1
    for i, ch in enumerate(line):
        cl = index.at(ch)
        if cl is None:
            continue
        tally.clusters += 1
        fill = cl.chars[1:]
        n = len(fill)
        lo = i - n
        before = line[lo:i] if lo > used else ()
        after = line[i + 1 : i + 1 + n]
        is_reversed = (
            len(before) == n
            and tuple(x.c for x in before) == fill[::-1]
            and all(_inside(x, ch) for x in before)
        )
        is_in_order = tuple(x.c for x in after) == fill and all(_inside(x, ch) for x in after)
        if is_reversed and is_in_order and not all(_filler_signature(x, ch) for x in before):
            # BOTH arrangements stand around the glyph (the same letters on either side): evidence, not
            # precedence, decides (review m1). The reversed reading is taken only when its fillers carry the
            # device's filler signature; otherwise nothing is edited.
            tally.ambiguous += 1
        elif is_reversed:
            edits.append((lo, cl.chars))
            used = i
            tally.repaired += 1
        elif is_in_order:
            tally.in_order += 1
        else:
            tally.unmatched += 1
    return edits


def repair_block_text(
    btext: str, lines: Sequence[Sequence[DevChar]], index: ClusterIndex, tally: ClusterTally
) -> str:
    """MuPDF's block text with every reversed cluster of ``lines`` (the same block's device lines) put in the PDF's
    order. The device lines are assembled as MuPDF assembles a block (each line's characters, then a newline) and
    aligned with ``btext``; the alignment is used only when the two differ by inserted or deleted characters alone
    (a replaced character refuses the block), and an edit is applied only where its characters lie inside ONE
    exactly-equal stretch and ``btext`` holds the reversed arrangement there. Anything else keeps ``btext``'s
    characters (``unplaced``)."""
    asm: list[str] = []
    edits: list[tuple[int, tuple[str, ...]]] = []
    for line in lines:
        base = len(asm)
        edits.extend((base + lo, seq) for lo, seq in line_edits(line, index, tally))
        asm.extend(ch.c for ch in line)
        asm.append("\n")
    if not edits:
        return btext
    asm_s = "".join(asm)
    if asm_s == btext:
        stretches = [(0, 0, len(btext))]
    else:
        sm = difflib.SequenceMatcher(None, asm_s, btext, autojunk=False)
        if any(tag == "replace" for tag, *_ in sm.get_opcodes()):
            # MuPDF's block text may HOLD characters the character read lacks (or lack some): an insert or a
            # delete. A stretch where the two reads DISAGREE on a character is not an alignment to edit through
            # (review m3): the whole block keeps MuPDF's text.
            tally.unplaced += len(edits)
            return btext
        stretches = [(m.a, m.b, m.size) for m in sm.get_matching_blocks() if m.size]
    out = list(btext)
    changed = False
    for start, seq in edits:
        n = len(seq)
        hit = next((s for s in stretches if s[0] <= start and start + n <= s[0] + s[2]), None)
        if hit is None:
            tally.unplaced += 1
            continue
        at = hit[1] + (start - hit[0])
        reversed_now = (*seq[1:][::-1], seq[0])
        if tuple(out[at : at + n]) != reversed_now:
            tally.unplaced += 1
            continue
        out[at : at + n] = seq
        changed = True
    if not changed:
        return btext
    new = "".join(out)
    if len(new) != len(btext) or sorted(new) != sorted(
        btext
    ):  # a permutation, or MuPDF's text (fail closed)
        tally.unplaced += len(edits)
        return btext
    tally.blocks_changed += 1
    return new


def _dev_lines(block: Mapping[str, Any]) -> list[list[DevChar]]:
    out: list[list[DevChar]] = []
    for line in block.get("lines", ()):
        chars: list[DevChar] = []
        for span in line.get("spans", ()):
            for c in span.get("chars", ()):
                ox, oy = c["origin"]
                bx0, _by0, bx1, _by1 = c["bbox"]
                chars.append(DevChar(str(c["c"]), float(ox), float(oy), float(bx0), float(bx1)))
        out.append(chars)
    return out


def page_cluster_index(
    page: fitz.Page, blocks: Sequence[tuple[float, float, float, float, str, int, int]]
) -> ClusterIndex:
    """The page's right-to-left glyph clusters: EMPTY, with no second read of the page, when no text block of
    ``blocks`` (``Page.get_text("blocks")``) carries a strong right-to-left character; empty for almost every other
    page too."""
    index = ClusterIndex()
    if any(b[6] == 0 and RTL_CHAR_RE.search(b[4]) for b in blocks):
        for cl in clusters_from_trace(page_text_trace(page)):
            index.add(cl)
    return index


def page_block_repairs(
    page: fitz.Page,
    blocks: Sequence[tuple[float, float, float, float, str, int, int]],
    index: ClusterIndex,
    tally: ClusterTally | None = None,
) -> dict[int, str]:
    """``{block number: repaired text}`` for the text blocks of ``blocks`` (``Page.get_text("blocks")``) whose text
    changes; empty when the page has no right-to-left cluster (``index`` empty: the page is not read again)."""
    if not index:
        return {}
    tally = tally if tally is not None else ClusterTally()
    raw = page_text_rawdict(page, flags=fitz.TEXTFLAGS_BLOCKS)
    by_no = {int(b["number"]): b for b in raw.get("blocks", ()) if b.get("type") == 0}
    out: dict[int, str] = {}
    for _x0, _y0, _x1, _y1, btext, bno, btype in blocks:
        rb = by_no.get(int(bno))
        if btype != 0 or rb is None or not RTL_CHAR_RE.search(btext):
            continue
        new = repair_block_text(btext, _dev_lines(rb), index, tally)
        if new != btext:
            out[int(bno)] = new
    return out


def page_line_texts(
    page: fitz.Page, rect: fitz.Rect, index: ClusterIndex, tally: ClusterTally | None = None
) -> list[tuple[float, float, str]]:
    """The clipped text lines of ``rect`` in MuPDF's stream order, each ``(baseline y, line height, text)`` with its
    reversed clusters put in order — :func:`km.common.mupdf.page_text_clip_lines`'s shape, for the OI-982 table-cell
    re-read of a page that has clusters (``index`` non-empty). The line's text is the device's own characters (the
    span texts joined are exactly these), permuted only inside a cluster."""
    tally = tally if tally is not None else ClusterTally()
    raw = page_text_rawdict(page, flags=fitz.TEXTFLAGS_DICT, clip=rect)
    out: list[tuple[float, float, str]] = []
    for block in raw.get("blocks", ()):
        if block.get("type") != 0:
            continue
        for line, chars in zip(block.get("lines", ()), _dev_lines(block), strict=True):
            if not (line.get("spans") or []):
                continue
            text = [ch.c for ch in chars]
            for lo, seq in line_edits(chars, index, tally):
                text[lo : lo + len(seq)] = seq
            _x0, y0, _x1, y1 = line["bbox"]
            # a span's origin is its first character's (the baseline ``page_text_clip_lines`` reads off the span)
            base_y = chars[0].y if chars else float(y1)
            out.append((base_y, float(y1 - y0), "".join(text)))
    return out
