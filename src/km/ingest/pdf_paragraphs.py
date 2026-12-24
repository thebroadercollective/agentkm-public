"""W1-6 / OI-1131 (owner R-147-27): rule pj1, which decides where two printed lines of a native PDF page are one paragraph.

DESIGN-W16 r1 (``/home/user/km-runs/s147/fa-pdf/w1-6/DESIGN-W16-r1.txt``) sections 2.1-2.5 and 2.11. A pure leaf module in
the ``pdf_rtl_clusters`` pattern: no database, no configuration read, no model, no clock. It never reads a fitz page
itself: the caller hands it MuPDF's ``get_text("dict", flags=fitz.TEXTFLAGS_BLOCKS)`` blocks (plain dicts) and the page's
final item list.

What it decides. For every CANDIDATE PAIR ``(upper, lower)`` of items of one page, :func:`decide` returns every refusal
code in table order (:data:`REFUSALS`); a pair with none is a JOIN. A join is written as ONE line break in place of the
blank line between the two items (:func:`join_markdown`); no character of any item changes and no item moves. Every guard
only refuses, so any tightening of a constant or a new guard gives a SUBSET of the joins (the design's monotone
tightening).

The pairs come from a generator. pj1's generator, :func:`neighbour_pairs`, yields the stored neighbours only: no other
generator, no emitter that moves a line, exists here (design 2.11 INTERFACE; a second stage is the owner's to rule on).
The stack, its modal pitch and the budget follow the SUPPLIED pairs (for pj1 that is the stored order, as the design
words it); a census may hand other pairs to the same guards.

Constants live in :class:`Pj1Constants` under :data:`RULE_ID`, never in a lever. :data:`PINNED` holds the values the
constants D-row pinned (design 7 (d); lane s147-w16 CONSTANTS-DROW-DRAFT): the design's draft values, unchanged, with
the D-row's M-1 / M-2 guards on. :data:`DRAFT` is the same object (the census's "draft" setting). Any change after the
merge is a new RULE_ID. Comparisons use geometry rounded to 0.1 pt.

WIRED (design 7 (e)): :func:`km.ingest.parse.parse_pdf` calls :func:`join_page` for every native page when km.toml
``[pdf_paragraphs] join`` is ``"adjacent"`` (:func:`join_lever`, the one lever; KM.TOML-ONLY) and records a
:class:`JoinTally` stamp in ``documents.meta.pdf_paragraphs``. ``"off"`` is today's page text byte for byte, with no
dict read. The rule itself still reads no configuration: the lever only decides whether it runs.

LANGUAGE-SPECIFIC (owner R-147-155: a feature that fails in one language is made language-specific, not switched off;
lane s147-pj1lang): ``[pdf_paragraphs] exclude_languages`` (:func:`join_settings`; a closed list of ACTIVE codes, default
empty) names the languages whose documents pj1 leaves as today's text. The unit is the DOCUMENT: the parser labels the
document's unjoined native pages with the langdetect stage's own labeller (``km.ingest.parse._pdf_document_language``) and
:func:`excluded_language` decides; an excluded document's pages are the ``"off"`` bytes and get no dict read. An empty
list is today's ``"adjacent"`` (no label read, the same stamp); ``"off"`` reads neither, whatever the list says.
"""

from __future__ import annotations

import functools
import re
import unicodedata
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, cast

from km.common.lang import active as active_languages
from km.ingest.fences import is_fence_marker_line
from km.ingest.mdstruct import _HEADING_RE, _PIPE_ROW_RE
from km.ingest.typography import normalize_typography

#: The rule's identity. A document's canon records which rule made it (design 2.7, at wiring).
RULE_ID = "pj1"

#: The decision for a pair with no refusal.
JOIN = "join"

#: Every refusal code, in TABLE ORDER (design 2.3). :attr:`Decision.code` is the first that fires.
REFUSALS: tuple[str, ...] = (
    "not_text",
    "no_geometry",
    "fragment_map",
    "terminator",
    "structure_line",
    "list_marker",
    "bare_number",
    "leader_line",
    "number_fragment",
    "not_horizontal",
    "same_row",
    "other_column",
    "side_by_side",
    "not_below",
    "pitch",
    "font_size",
    "weight",
    "direction",
    "short_row",
    "indent",
    "small_stack",
    "not_prose",
    "budget",
)

#: The three barrier codes: a pair carrying one is not evaluated further (its items have no usable rows or text).
BARRIERS: frozenset[str] = frozenset({"not_text", "no_geometry", "fragment_map"})

ItemKind = Literal["text", "table", "figure", "marker"]
GeometryStatus = Literal["ok", "not_text", "no_geometry", "fragment_map"]


@dataclass(frozen=True)
class Pj1Constants:
    """pj1's constants (design 2.3 CONSTANTS). Module constants under :data:`RULE_ID`, never levers."""

    #: dict lines of one block whose baselines differ by at most this x line height are ONE row; also the
    #: same_row / not_below tolerance (x the upper row's height)
    baseline_tol: float = 0.5
    #: other_column: the x-overlap of the two rows must be at least this share of the narrower row
    column_overlap: float = 0.5
    #: the STACK's loose link bound: baseline distance at most this x the larger dominant font size of the two rows
    loose_pitch: float = 3.0
    #: pitch: baseline distance at most this x the stack's modal pitch
    pitch_tol: float = 1.25
    #: font_size: dominant sizes differ by more than this (pt)
    font_size_tol: float = 0.5
    #: weight: a row is all-bold when at least this share of its characters are bold
    all_bold: float = 0.9
    #: indent: the lower row starts deeper than the upper by more than this x the upper row's font size
    indent_tol: float = 1.5
    #: leader_line: a run of at least this many leader marks
    leader_run: int = 3
    #: small_stack: the stack holding the pair has fewer rows than this
    min_stack_rows: int = 3
    #: not_prose (1): a stack is prose-like only when MORE than this share of its non-final rows reach the far edge
    prose_share: float = 0.5
    #: not_prose (2): ... and its median row is at least this share of the page's body width (design 2.3: the audit
    #: "joined chains whose median row is under 0.6 of the page's body width" then reads zero by rule)
    prose_body_frac: float = 0.6
    #: not_prose (3): ... and a stack of at least this many rows holds a sentence end somewhere (the audit "joined
    #: chains of six or more rows with no sentence end inside" then reads zero by rule); 0 = off
    prose_unterminated_rows: int = 6
    #: the page's body width: this quantile of the widths of the page's text rows
    body_quantile: float = 0.9
    #: CENSUS TOGGLES (the pinned rule has each one True; the constants D-row measured each by switching it off):
    #: number_fragment (M-1): refuse when both rows end in a separate number fragment (a borderless numeric table)
    number_fragment: bool = True
    #: decimal_not_end (M-1): a '.' between two digits is no sentence end for not_prose (3)
    decimal_not_end: bool = True
    #: rtl_mirror_list (M-2): a right-to-left row's list marker may sit at the END of its string (the B-4 mechanism)
    rtl_mirror_list: bool = True
    #: rtl_mirror_terminator (B-4): a right-to-left row's sentence end may sit at the START of its string
    rtl_mirror_terminator: bool = True
    #: side_by_side (lane s147-w16 step (e) finding): refuse when EITHER row holds a gap of at least this x its font
    #: size between two of its fragments: two columns, or a label / value layout, set as ONE MuPDF block per baseline,
    #: where the pair-level same_row / other_column tests never look; 0 = off (the census toggle)
    side_gap: float = 2.0
    #: budget: the longest stretch without a sentence cut that a join creates, in characters
    stretch_max: int = 900
    #: budget: the paragraph a join creates, in characters
    para_max: int = 4000


#: The values the constants D-row pinned (design 7 (d)): every design draft value unchanged (design 2.3 CONSTANTS), the
#: M-1 / M-2 / B-4 guards on. The rule as wired reads these and nothing else.
PINNED = Pj1Constants()
#: The census's "draft" setting: the same object (the early census ran the design's draft values; the D-row kept them).
DRAFT = PINNED

# ------------------------------------------------------------------------------------------------ text tests
#: terminator: a SUPERSET of p02's set and of the chunker's splitter (design 2.3): . ! ? : ; U+2026, Arabic U+061F
#: U+061B U+06D4, full-width U+3002 U+FF01 U+FF1F U+FF1B U+FF1A
TERMINATORS = frozenset(".!?:;\u2026\u061f\u061b\u06d4\u3002\uff01\uff1f\uff1b\uff1a")
#: not_prose (3): a sentence end anywhere in a row (the cut set's characters, U+06D4 added; no ':' or ';')
SENTENCE_ENDS = frozenset(".!?\u2026\u061f\u06d4\u3002\uff01\uff1f\uff1b")
#: trailing closers skipped before the terminator test: quotes, brackets, bidi marks, spaces (a superset of p02's
#: ``"'\u00bb)]`` + U+200F U+200E)
CLOSERS = (
    "\"'\u00bb\u203a)]}\u201d\u2019\u300d\u300f\uff09\u3011\u300b\u3009\u3015\uff3d\uff5d"
    "\u200e\u200f\u061c\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
    " \t\u00a0"
)
#: leading marks skipped before a right-to-left row's start-of-string terminator test (openers, mirrored in display)
OPENERS = "([{\u00ab\u2039\u201c\u2018\u300c\u300e\uff08\u3010\u300a\u3008\u3014\uff3b\uff5b"
_DIGIT = "0-9\u0660-\u0669\u06f0-\u06f9"
_FW_DIGIT = "\uff10-\uff19"
_HAN_NUM = "\u3007\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b\u4e5d\u5341\u767e\u5343"
#: list_marker (the closed table, design 2.3): bullets and dashes; 1. 1) (1) a) (a) A.; dotted numbers 1.2 / 1.2.3;
#: the same with Arabic-Indic and Persian digits; CJK enumerators (a digit or a Han numeral followed by the ideographic
#: comma, full-width digits with the full-width full stop, full-width parenthesised numbers, the parenthesised and
#: circled digit characters U+2474-U+2487 and U+2460-U+2473)
LIST_RE = re.compile(
    r"^\s*(?:"
    r"[-*+\u2022\u00b7\u25e6\u25aa\u25ab\u25a0\u25a1\u25cf\u25cb\u2013\u2014\u2023\u2043\u25b8\u25ba\u2713\u2714"
    r"\u27a2\u27a4\u2219\u2212](?:\s|$)"
    rf"|\(?[{_DIGIT}]{{1,3}}[.)](?:\s|$)"
    rf"|\([{_DIGIT}]{{1,3}}\)"
    r"|\(?[A-Za-z\u0410-\u044f\u0401\u0451][.)](?:\s|$)"
    rf"|[{_DIGIT}]{{1,3}}(?:\.[{_DIGIT}]{{1,3}})+\.?(?:\s|$)"
    rf"|[{_DIGIT}{_FW_DIGIT}{_HAN_NUM}]+\u3001"
    rf"|[{_FW_DIGIT}]+[\uff0e\u3001]"
    rf"|[\uff08(][{_DIGIT}{_FW_DIGIT}{_HAN_NUM}]+[\uff09)]"
    r"|[\u2460-\u2487]"
    r")"
)
#: bare_number: a bare 1-4 digit number (R1's own line pattern, ``parse._BARE_NUMBER_LINE_RE``; a test pins the two)
BARE_NUMBER_RE = re.compile(r"^\s*(\d{1,4})\s*$")
#: number_fragment (M-1): a fragment that is a number and nothing else (a figure in a borderless table: grouping and
#: decimal separators, a sign, a currency or percent sign, brackets); read on the row-END fragment of a row of several
#: fragments, so a number set apart from its label by a wide gap
NUMBER_FRAGMENT_RE = re.compile(
    r"^\s*[(\[]?[-+\u2212]?[$\u20ac\u00a3\u00a5]?\d[\d.,'\u2019\u00a0\u202f\u066b\u066c ]*%?[)\]]?\s*$"
)
_LEADER_MARK = "[.\u00b7\u2024\u2026]"
#: leader_line: a run of leader marks (each optionally followed by one space), then a final number (ASCII,
#: Arabic-Indic or Persian digits, or a lower-case Roman numeral) at the end; or a fragment of leader marks only
#: (design 2.3, REVIEW-W16 m2). The run length is :attr:`Pj1Constants.leader_run`.


@functools.lru_cache(maxsize=8)
def _leader_res(run: int) -> tuple[re.Pattern[str], re.Pattern[str]]:
    numbered = re.compile(
        rf"(?:{_LEADER_MARK} ?){{{run},}}[\s\u00a0]*(?:[0-9]+|[\u0660-\u0669]+|[\u06f0-\u06f9]+|[ivxlcdm]+)\s*$"
    )
    only = re.compile(rf"^\s*(?:{_LEADER_MARK} ?){{{run},}}\s*$")
    return numbered, only


#: the budget's cut set: a FIXED pattern (design 2.3 budget), equal to the chunker's splitter with en, ru, zh, fa active
#: (``km.common.lang.sentence_split_regex``; a test pins the two), never a read of [chunk] or [languages]
CUT_RE = re.compile(
    "(?<=[.!?\u2026\u061f])[\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069]*\\s+"
    "|(?<=[\u3002\uff01\uff1f\uff1b])"
)
#: Han, Hiragana, Katakana: the would-not-fit test reads ONE character of these (no spaces between words)
_CJK_CHAR_RE = re.compile(
    "[\u3040-\u309f\u30a0-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002ebef]"
)


def is_table_line(line: str) -> bool:
    """``km.claims.support._is_table_line`` (a leading '|' or two '|'; a test pins the two)."""
    return line.strip().startswith("|") or line.count("|") >= 2


def is_structure_line(line: str) -> bool:
    """A line a downstream scanner reads as structure (design 2.3 structure_line): a heading
    (``mdstruct._HEADING_RE``), a pipe row (``mdstruct._PIPE_ROW_RE``), a support-view table line, a fence-shaped line
    (``fences.is_fence_marker_line``: a superset of every opener) or a ``[[...]]`` marker line."""
    s = line.strip()
    return bool(
        _HEADING_RE.match(line)
        or _HEADING_RE.match(s)
        or _PIPE_ROW_RE.match(line)
        or is_table_line(line)
        or is_fence_marker_line(line)
        or s.startswith("[[")
    )


# RTL STRING ENDS (constants D-row B-4 + M-2: ONE mechanism). A right-to-left row's text line from MuPDF often carries
# the row's logical END or logical START at the other end of the string (neutral characters: punctuation, digits,
# bullets). A measured asymmetry, its mechanism not read: the early census found a terminator at the START of 5,808
# right-to-left fragment strings against 2,983 at the END (left-to-right 686 against 29,505), and a list-marker shape at
# the start of 562 right-to-left row-START strings against 550 at the end. So every test that reads a logical row end
# of a right-to-left row reads BOTH string ends: the terminator (B-4, :func:`ends_on_terminator`) and the list marker
# (M-2, :func:`starts_like_list_item`). Refusals only (monotone).

#: M-2: a list-marker shape at the END of a right-to-left row's string (the mirror of LIST_RE's bullets, dashes and
#: numbered markers, set apart by a space or alone)
LIST_END_RE = re.compile(
    r"(?:^|\s)(?:[-*+\u2022\u00b7\u25e6\u25aa\u25ab\u25a0\u25a1\u25cf\u25cb\u2013\u2014\u2023\u2043\u25b8\u25ba"
    rf"\u2219\u2212]|[{_DIGIT}]{{1,3}}[.)\-]|[.(][{_DIGIT}]{{1,3}}|\([{_DIGIT}]{{1,3}}\))\s*$"
)


def ends_on_terminator(text: str, rtl: bool = False) -> bool:
    """The text, after trailing closers are skipped, ends on a sentence end or a lead-in mark. ``rtl``: the start of
    the string counts too, after leading openers and closers are skipped (RTL STRING ENDS above, B-4)."""
    tail = text.rstrip(CLOSERS)
    if tail and tail[-1] in TERMINATORS:
        return True
    if rtl:
        head = text.lstrip(CLOSERS + OPENERS)
        return bool(head) and head[0] in TERMINATORS
    return False


def starts_like_list_item(text: str, rtl: bool = False, mirror: bool = True) -> bool:
    """The row-START text starts like a list item or a numbered heading (LIST_RE). ``rtl`` with ``mirror``: a list-
    marker shape at the END of the string counts too (RTL STRING ENDS above, M-2)."""
    if LIST_RE.match(text):
        return True
    return rtl and mirror and bool(LIST_END_RE.search(text))


def widest_gap(row: Row) -> float:
    """The widest horizontal gap between two fragments of the row, in pt (0.0 for a row of one fragment)."""
    fr = sorted(row.fragments, key=lambda f: f.x0)
    return max((_r(b.x0 - a.x1) for a, b in zip(fr, fr[1:], strict=False)), default=0.0)


def is_side_by_side_row(row: Row, side_gap: float) -> bool:
    """side_by_side: the row's widest gap between two fragments is at least ``side_gap`` x its font size (0 = off)."""
    return bool(side_gap) and widest_gap(row) >= _r(side_gap * row.size)


def is_number_fragment_row(row: Row) -> bool:
    """M-1: the row is set as label + number: more than one fragment, and its row-END fragment is a number alone."""
    return len(row.fragments) > 1 and bool(NUMBER_FRAGMENT_RE.match(row.end.text))


def has_sentence_end(text: str, decimal_not_end: bool = True) -> bool:
    """A sentence end anywhere in ``text`` (:data:`SENTENCE_ENDS`); with ``decimal_not_end`` a '.' between two digits
    (a decimal point) is none (M-1)."""
    for i, ch in enumerate(text):
        if ch not in SENTENCE_ENDS:
            continue
        if (
            ch == "."
            and decimal_not_end
            and 0 < i < len(text) - 1
            and text[i - 1].isdigit()
            and text[i + 1].isdigit()
        ):
            continue
        return True
    return False


def is_rtl_text(text: str) -> bool:
    """Right-to-left by the bidi class of the letters: more R / AL letters than L letters."""
    rtl = ltr = 0
    for ch in text:
        b = unicodedata.bidirectional(ch)
        if b in ("R", "AL"):
            rtl += 1
        elif b == "L":
            ltr += 1
    return rtl > ltr


def _first_word(text: str) -> str:
    s = text.strip()
    if not s:
        return ""
    if _CJK_CHAR_RE.match(s):
        return s[0]
    return s.split()[0]


def _r(x: float) -> float:
    return round(float(x), 1)


# ------------------------------------------------------------------------------------------------ geometry
@dataclass(frozen=True)
class Fragment:
    """One dict line of a row (a row of several dict lines has several fragments, design 2.3 ROW FRAGMENTS). ``text``
    is the canon text line tied to the dict line (or, untied, the dict line's own normalised text)."""

    text: str
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass(frozen=True)
class Row:
    """A printed line of a block: the dict lines of the block that share a baseline."""

    fragments: tuple[Fragment, ...]
    x0: float
    y0: float
    x1: float
    y1: float
    base: float
    size: float
    allbold: bool
    horizontal: bool
    rtl: bool

    @property
    def height(self) -> float:
        return max(1.0, _r(self.y1 - self.y0))

    @property
    def width(self) -> float:
        return max(0.1, _r(self.x1 - self.x0))

    @property
    def end(self) -> Fragment:
        """The row-END fragment: at the far edge (rightmost left-to-right, leftmost right-to-left)."""
        if self.rtl:
            return min(self.fragments, key=lambda f: f.x0)
        return max(self.fragments, key=lambda f: f.x1)

    @property
    def start(self) -> Fragment:
        """The row-START fragment: at the near edge."""
        if self.rtl:
            return max(self.fragments, key=lambda f: f.x1)
        return min(self.fragments, key=lambda f: f.x0)

    @property
    def char_width(self) -> float:
        """The row's mean character width (its width over its characters)."""
        n = sum(len(f.text.strip()) for f in self.fragments) + max(0, len(self.fragments) - 1)
        return self.width / max(1, n)


@dataclass(frozen=True)
class PjItem:
    """One item of the page's FINAL list (after reading order and the drop-marker collapse) with its geometry.

    ``status``: ``ok`` (rows tied to the canon text), ``not_text`` (a table, figure or marker item), ``no_geometry``
    (no dict block under the block number, or its box differs by more than 0.01 pt), ``fragment_map`` (the canon text
    lines cannot be tied to the dict lines; the rows are kept for the stack's geometry). ``tie_differs`` counts the
    tied lines whose canon text differs from the dict line's own normalised text (an audit count: the OI-1037 cluster
    repair, typography)."""

    kind: ItemKind
    text: str
    rows: tuple[Row, ...] = ()
    status: GeometryStatus = "ok"
    bno: int | None = None
    tie_differs: int = 0


def _line_raw(line: Mapping[str, Any]) -> str:
    return "".join(str(s.get("text", "")) for s in line.get("spans", ()) or ())


def _tie(lines: Sequence[Mapping[str, Any]], text: str) -> tuple[list[str] | None, int]:
    """Tie the canon text lines of an item to its dict lines BY INDEX (design 2.3, REVIEW-W16 m1).

    Both sides drop blank lines. A dict line whose text ends (before spaces) on a soft hyphen U+00AD continues into the
    next one, because typography's soft-hyphen strip removes that break from the canon text (``typography._SOFT_HYPHEN_RE``);
    such a group is ONE canon line, and each of its dict lines then carries its own normalised text. Equal counts tie;
    any other count is ``None`` (the item becomes a ``fragment_map`` barrier, the conservative side). Returns the text
    per dict line (``""`` for a blank one) and the number of tied single lines whose canon text differs from the dict
    line's own normalised text."""
    raws = [_line_raw(ln) for ln in lines]
    groups: list[list[int]] = []
    cur: list[int] = []
    for i, r in enumerate(raws):
        cur.append(i)
        if i + 1 < len(raws) and r.rstrip(" \t").endswith("\xad"):
            continue
        groups.append(cur)
        cur = []
    if cur:
        groups.append(cur)
    nonblank = [g for g in groups if "".join(raws[i] for i in g).replace("\xad", "").strip()]
    tlines = [ln for ln in text.split("\n") if ln.strip()]
    if len(nonblank) != len(tlines):
        return None, 0
    out = [""] * len(raws)
    differs = 0
    for g, tl in zip(nonblank, tlines, strict=True):
        if len(g) == 1:
            out[g[0]] = tl
            differs += int(normalize_typography(raws[g[0]]).strip() != tl.strip())
        else:
            for i in g:
                out[i] = normalize_typography(raws[i]).strip()
    return out, differs


def _rows(
    lines: Sequence[Mapping[str, Any]], texts: Sequence[str], c: Pj1Constants
) -> tuple[Row, ...]:
    """The rows of a block from its dict lines (consecutive lines sharing a baseline are one row)."""
    acc: list[dict[str, Any]] = []
    for ln, txt in zip(lines, texts, strict=True):
        spans = [s for s in ln.get("spans", ()) or () if str(s.get("text", "")).strip()]
        if not spans or not txt.strip():
            continue
        x0, y0, x1, y1 = (_r(v) for v in ln["bbox"])
        sizes: Counter[float] = Counter()
        bold = n = 0
        for s in spans:
            k = len(str(s["text"]).strip())
            sizes[_r(s.get("size", 0.0))] += k
            n += k
            if int(s.get("flags", 0)) & 16:  # fitz.TEXT_FONT_BOLD
                bold += k
        base = _r(spans[0]["origin"][1])
        d = ln.get("dir", (1.0, 0.0))
        horiz = (
            abs(float(d[0]) - 1.0) < 0.01
            and abs(float(d[1])) < 0.01
            and int(ln.get("wmode", 0)) == 0
        )
        frag = Fragment(txt, x0, y0, x1, y1)
        h = max(1.0, y1 - y0)
        if acc and abs(acc[-1]["base"] - base) <= c.baseline_tol * h:
            r = acc[-1]
            r["frags"].append(frag)
            r["x0"], r["x1"] = min(r["x0"], x0), max(r["x1"], x1)
            r["y0"], r["y1"] = min(r["y0"], y0), max(r["y1"], y1)
            r["sizes"].update(sizes)
            r["n"] += n
            r["bold"] += bold
            r["horiz"] = r["horiz"] and horiz
        else:
            acc.append(
                {
                    "frags": [frag],
                    "x0": x0,
                    "y0": y0,
                    "x1": x1,
                    "y1": y1,
                    "base": base,
                    "sizes": sizes,
                    "n": n,
                    "bold": bold,
                    "horiz": horiz,
                }
            )
    out: list[Row] = []
    for r in acc:
        frags = tuple(r["frags"])
        size = max(r["sizes"].items(), key=lambda kv: (kv[1], -kv[0]))[0] if r["sizes"] else 0.0
        out.append(
            Row(
                fragments=frags,
                x0=r["x0"],
                y0=r["y0"],
                x1=r["x1"],
                y1=r["y1"],
                base=r["base"],
                size=size,
                allbold=r["n"] > 0 and r["bold"] >= c.all_bold * r["n"],
                horizontal=r["horiz"],
                rtl=is_rtl_text(" ".join(f.text for f in frags)),
            )
        )
    return tuple(out)


def rows_of(
    block: Mapping[str, Any], text: str, constants: Pj1Constants = DRAFT
) -> tuple[tuple[Row, ...], bool, int]:
    """The rows of a MuPDF dict text block, each with its fragments, tied to the item's canon ``text``.

    Returns ``(rows, tied, tie_differs)``. Untied (a line-count mismatch), the rows carry each dict line's own
    normalised text and serve the stack's geometry only."""
    lines = list(block.get("lines", ()) or ())
    texts, differs = _tie(lines, text)
    if texts is None:
        own = [normalize_typography(_line_raw(ln)).strip() for ln in lines]
        return _rows(lines, own, constants), False, 0
    return _rows(lines, texts, constants), True, differs


def geometry_item(
    kind: ItemKind,
    text: str,
    bno: int | None,
    bbox: Sequence[float] | None,
    dict_blocks: Mapping[int, Mapping[str, Any]],
    constants: Pj1Constants = DRAFT,
) -> PjItem:
    """One final-list item with its geometry: the dict block under the item's block number whose box equals the
    blocks-read box within 0.01 pt (design 2.1), else a ``no_geometry`` barrier."""
    if kind != "text":
        return PjItem(kind=kind, text=text, status="not_text", bno=bno)
    block = dict_blocks.get(int(bno)) if bno is not None else None
    if block is None or bbox is None:
        return PjItem(kind=kind, text=text, status="no_geometry", bno=bno)
    if max(abs(float(a) - float(b)) for a, b in zip(block["bbox"], bbox, strict=True)) > 0.01:
        return PjItem(kind=kind, text=text, status="no_geometry", bno=bno)
    rows, tied, differs = rows_of(block, text, constants)
    if not rows:
        return PjItem(kind=kind, text=text, status="no_geometry", bno=bno)
    return PjItem(
        kind=kind,
        text=text,
        rows=rows,
        status="ok" if tied else "fragment_map",
        bno=bno,
        tie_differs=differs,
    )


def text_blocks_by_number(page_dict: Mapping[str, Any]) -> dict[int, Mapping[str, Any]]:
    """The text blocks of a ``get_text("dict", flags=fitz.TEXTFLAGS_BLOCKS)`` read, keyed by block number."""
    return {int(b["number"]): b for b in page_dict.get("blocks", ()) or () if b.get("type") == 0}


# ------------------------------------------------------------------------------------------------ decisions
@dataclass(frozen=True)
class Decision:
    """The decision on one candidate pair: every refusal that fires, in table order; none = JOIN.

    ``measures`` carries the figures the census bins (baseline distance over font size, over the modal pitch, the
    stack's rows and prose share); it never feeds the decision."""

    upper: int
    lower: int
    codes: tuple[str, ...]
    measures: Mapping[str, float] = field(default_factory=dict)

    @property
    def code(self) -> str:
        return self.codes[0] if self.codes else JOIN

    @property
    def joined(self) -> bool:
        return not self.codes


def neighbour_pairs(items: Sequence[object]) -> list[tuple[int, int]]:
    """pj1's candidate pairs: the stored neighbours, in stored order (design 2.11 INTERFACE)."""
    return [(i, i + 1) for i in range(len(items) - 1)]


def _check_pairs(n: int, pairs: Sequence[tuple[int, int]]) -> None:
    uppers: set[int] = set()
    lowers: set[int] = set()
    for u, lo in pairs:
        if not (0 <= u < n and 0 <= lo < n) or u == lo:
            raise ValueError(f"pj1: pair ({u}, {lo}) out of range for {n} items")
        if u in uppers or lo in lowers:
            raise ValueError(
                f"pj1: item {u if u in uppers else lo} appears twice on one side of the pairs"
            )
        uppers.add(u)
        lowers.add(lo)


def _modal_pitch(rows: Sequence[Row]) -> float | None:
    """The mode of the consecutive positive baseline distances (rounded to 0.1 pt); a tie goes to the SMALLER
    distance; fewer than two distances: no pitch (design 2.3 PITCH)."""
    dists = [
        _r(b.base - a.base) for a, b in zip(rows, rows[1:], strict=False) if _r(b.base - a.base) > 0
    ]
    if len(dists) < 2:
        return None
    counts = Counter(dists)
    return min(counts, key=lambda d: (-counts[d], d))


def _room_need(a: Row, b: Row, far: float) -> tuple[float, float]:
    """The room after ``a``'s row-END fragment to the far edge, and what the first word of ``b``'s row-START fragment
    (one character for Han, Hiragana, Katakana) plus one space would take at ``b``'s mean character width."""
    room = _r(a.end.x0 - far) if a.rtl else _r(far - a.end.x1)
    need = _r((len(_first_word(b.start.text)) + 1) * b.char_width)
    return room, need


@dataclass
class _Stack:
    items: list[int]
    rows: list[Row]
    pitch: float | None = None
    far_ltr: float = 0.0
    far_rtl: float = 0.0
    prose: float = 0.0
    median_width: float = 0.0
    has_end: bool = False


def _link(a: Row, b: Row, c: Pj1Constants) -> dict[str, bool]:
    """The pair-local geometry tests (True = the refusal fires) and the stack's loose bound."""
    h = max(1.0, a.height)
    dy = _r(b.base - a.base)
    ov = _r(min(a.x1, b.x1) - max(a.x0, b.x0))
    narrower = max(0.1, min(a.width, b.width))
    return {
        "not_horizontal": not (a.horizontal and b.horizontal),
        "same_row": abs(dy) <= c.baseline_tol * h,
        "other_column": ov < c.column_overlap * narrower,
        "not_below": dy < c.baseline_tol * h,
        "loose": dy > c.loose_pitch * max(a.size, b.size),
        "font_size": abs(a.size - b.size) > c.font_size_tol,
        "weight": a.allbold != b.allbold,
        "direction": a.rtl != b.rtl,
    }


def _linked(t: Mapping[str, bool]) -> bool:
    return not any(
        t[k]
        for k in (
            "same_row",
            "other_column",
            "not_below",
            "loose",
            "font_size",
            "weight",
            "direction",
        )
    )


def _stacks(
    items: Sequence[PjItem],
    pairs: Sequence[tuple[int, int]],
    links: Sequence[bool],
    c: Pj1Constants,
) -> dict[int, _Stack]:
    """Item index -> its STACK: the maximal chain of linked pairs (design 2.3 STACK), its modal pitch, far edges and
    prose share, from geometry alone BEFORE any join decision."""
    nxt: dict[int, int] = {}
    prv: dict[int, int] = {}
    for (u, lo), ok in zip(pairs, links, strict=True):
        if ok:
            nxt[u] = lo
            prv[lo] = u
    out: dict[int, _Stack] = {}
    for head in sorted(set(nxt) - set(prv)):
        chain = [head]
        seen = {head}
        while chain[-1] in nxt and nxt[chain[-1]] not in seen:
            chain.append(nxt[chain[-1]])
            seen.add(chain[-1])
        rows = [r for i in chain for r in items[i].rows]
        st = _Stack(items=chain, rows=rows)
        st.pitch = _modal_pitch(rows)
        st.far_ltr = max(r.x1 for r in rows)
        st.far_rtl = min(r.x0 for r in rows)
        rtl = sum(r.rtl for r in rows) * 2 > len(rows)
        far = st.far_rtl if rtl else st.far_ltr
        reach = []
        for a, b in zip(rows, rows[1:], strict=False):
            room, need = _room_need(a, b, far)
            reach.append(room < need)
        st.prose = sum(reach) / len(reach) if reach else 0.0
        widths = sorted(r.width for r in rows)
        st.median_width = widths[len(widths) // 2]
        st.has_end = any(
            has_sentence_end(f.text, c.decimal_not_end) for r in rows for f in r.fragments
        )
        for i in chain:
            out[i] = st
    return out


def body_width(items: Sequence[PjItem], constants: Pj1Constants = DRAFT) -> float:
    """The page's body width: the :attr:`Pj1Constants.body_quantile` quantile of its horizontal text rows' widths."""
    widths = sorted(r.width for it in items for r in it.rows if r.horizontal)
    if not widths:
        return 0.0
    return widths[min(len(widths) - 1, int(constants.body_quantile * len(widths)))]


def _not_prose(st: _Stack, body: float, c: Pj1Constants) -> bool:
    """not_prose (design 2.3): the stack is NOT prose-like unless most of its non-final rows reach the far edge, its
    median row is a fair share of the page's body width, and a long stack holds a sentence end."""
    if not st.prose > c.prose_share:
        return True
    if st.median_width < _r(c.prose_body_frac * body):
        return True
    return (
        bool(c.prose_unterminated_rows)
        and len(st.rows) >= c.prose_unterminated_rows
        and not st.has_end
    )


def _stretch_across(left: str, right: str) -> int:
    """The length of the stretch without a sentence cut (:data:`CUT_RE`) that contains the join of ``left`` and
    ``right`` by one line break."""
    s = left + "\n" + right
    at = len(left)
    prev, nxt = 0, len(s)
    for m in CUT_RE.finditer(s):
        if m.end() <= at:
            prev = m.end()
        elif m.start() > at:
            nxt = min(nxt, m.start())
            break
        else:  # the cut's whitespace covers the join itself: no stretch crosses it
            return 0
    return nxt - prev


def decide(
    items: Sequence[PjItem], pairs: Sequence[tuple[int, int]], constants: Pj1Constants = DRAFT
) -> list[Decision]:
    """pj1's decision for every candidate pair, in the order given (design 2.3; 2.11 INTERFACE).

    Each item index appears at most once as an upper and once as a lower item. The budget is evaluated in the order of
    ``pairs`` against the paragraphs the earlier joins made."""
    c = constants
    numbered, only = _leader_res(c.leader_run)
    _check_pairs(len(items), pairs)
    tests: list[dict[str, bool] | None] = []
    links: list[bool] = []
    for u, lo in pairs:
        a_it, b_it = items[u], items[lo]
        if a_it.rows and b_it.rows:
            t = _link(a_it.rows[-1], b_it.rows[0], c)
            tests.append(t)
            links.append(_linked(t))
        else:
            tests.append(None)
            links.append(False)
    stacks = _stacks(items, pairs, links, c)
    body = body_width(items, c)
    joined_next: dict[int, int] = {}
    joined_prev: dict[int, int] = {}
    out: list[Decision] = []
    for (u, lo), t in zip(pairs, tests, strict=True):
        A, B = items[u], items[lo]
        barrier = [
            code
            for code, fired in (
                ("not_text", A.status == "not_text" or B.status == "not_text"),
                ("no_geometry", A.status == "no_geometry" or B.status == "no_geometry"),
                ("fragment_map", A.status == "fragment_map" or B.status == "fragment_map"),
            )
            if fired
        ]
        if barrier or t is None:
            out.append(Decision(u, lo, tuple(barrier) or ("no_geometry",)))
            continue
        a, b = A.rows[-1], B.rows[0]
        frags = (*a.fragments, *b.fragments)
        flags: dict[str, bool] = {
            "terminator": ends_on_terminator(a.end.text, a.rtl and c.rtl_mirror_terminator),
            "structure_line": any(is_structure_line(f.text) for f in frags),
            "list_marker": starts_like_list_item(b.start.text, b.rtl, c.rtl_mirror_list),
            "bare_number": any(BARE_NUMBER_RE.match(f.text) for f in frags),
            "leader_line": any(numbered.search(f.text) or only.match(f.text) for f in frags),
            "number_fragment": c.number_fragment
            and is_number_fragment_row(a)
            and is_number_fragment_row(b),
            "not_horizontal": t["not_horizontal"],
            "same_row": t["same_row"],
            "other_column": t["other_column"],
            "side_by_side": is_side_by_side_row(a, c.side_gap)
            or is_side_by_side_row(b, c.side_gap),
            "not_below": t["not_below"],
            "font_size": t["font_size"],
            "weight": t["weight"],
            "direction": t["direction"],
        }
        dy = _r(b.base - a.base)
        st = stacks.get(u) if stacks.get(u) is stacks.get(lo) else None
        m: dict[str, float] = {"dy": dy, "size": a.size, "dy_size": round(dy / max(0.1, a.size), 3)}
        if st is None:
            flags["pitch"] = t["loose"]
            flags["small_stack"] = True
            flags["not_prose"] = False
            room, need = _room_need(a, b, max(a.x0, b.x0) if a.rtl else max(a.x1, b.x1))
            flags["short_row"] = room >= need
            m["stack_rows"] = 0.0
        else:
            flags["pitch"] = t["loose"] or (
                st.pitch is not None and dy > _r(st.pitch * c.pitch_tol)
            )
            far = st.far_rtl if a.rtl else st.far_ltr
            room, need = _room_need(a, b, far)
            flags["short_row"] = room >= need
            flags["small_stack"] = len(st.rows) < c.min_stack_rows
            flags["not_prose"] = _not_prose(st, body, c)
            m["stack_rows"] = float(len(st.rows))
            m["prose"] = round(st.prose, 3)
            m["width_frac"] = round(st.median_width / body, 3) if body else 0.0
            m["has_end"] = float(st.has_end)
            if st.pitch is not None:
                m["pitch"] = st.pitch
                m["dy_pitch"] = round(dy / st.pitch, 3)
        m["room"], m["need"] = room, need
        flags["indent"] = (_r(a.x1 - b.x1) if a.rtl else _r(b.x0 - a.x0)) > _r(
            c.indent_tol * a.size
        )
        # budget: the paragraphs the earlier joins made (each index is joined at most once on each side)
        head = u
        while head in joined_prev:
            head = joined_prev[head]
        left = [head]
        while left[-1] in joined_next:
            left.append(joined_next[left[-1]])
        right = [lo]
        while right[-1] in joined_next:
            right.append(joined_next[right[-1]])
        ltext = "\n".join(items[i].text for i in left)
        rtext = "\n".join(items[i].text for i in right)
        stretch = _stretch_across(ltext, rtext)
        m["stretch"] = float(stretch)
        flags["budget"] = stretch > c.stretch_max or len(ltext) + 1 + len(rtext) > c.para_max
        codes = tuple(code for code in REFUSALS if flags.get(code))
        d = Decision(u, lo, codes, m)
        if d.joined:
            joined_next[u] = lo
            joined_prev[lo] = u
        out.append(d)
    return out


def join_markdown(texts: Sequence[str], decisions: Iterable[Decision]) -> str:
    """The page markdown: the item texts joined by a blank line, and by ONE line break where a decision on a stored
    neighbour pair is a JOIN (design 2.2). A joined pair that is not a stored neighbour is refused: nothing here moves a
    line."""
    joined: set[int] = set()
    for d in decisions:
        if not d.joined:
            continue
        if d.lower != d.upper + 1:
            raise ValueError(
                f"pj1: a join of ({d.upper}, {d.lower}) would move a line; only stored neighbours join"
            )
        joined.add(d.upper)
    parts: list[str] = []
    for i, t in enumerate(texts):
        if i:
            parts.append("\n" if (i - 1) in joined else "\n\n")
        parts.append(t)
    return "".join(parts)


# ------------------------------------------------------------------------------------------------ the wired path
#: The lever (design 2.9): km.toml ``[pdf_paragraphs] join``, KM.TOML-ONLY (``pdf_paragraphs.`` sits in
#: ``config.ADMIN_EDITABLE_EXCLUDE_PREFIXES``). ``"off"`` = today's page text byte for byte; ``"adjacent"`` = rule pj1
#: on the stored neighbours. A second stage, if the owner rules one in, is a further value of the same key.
LEVER_TABLE = "pdf_paragraphs"
JOIN_OFF = "off"
JOIN_ADJACENT = "adjacent"
JOIN_VALUES = (JOIN_OFF, JOIN_ADJACENT)
#: lane s147-pj1lang (owner R-147-155): the per-language exclusion beside the lever, a list of ACTIVE language codes.
EXCLUDE_KEY = "exclude_languages"
#: the stamp's ``exclude.decision`` values (:meth:`JoinTally.stamp`)
DECISION_EXCLUDED = "excluded"
DECISION_INCLUDED = "included"


@dataclass(frozen=True)
class JoinSettings:
    """``[pdf_paragraphs]`` as read by :func:`join_settings`: the lever and the excluded codes (sorted, unique, every one
    in ``[languages].active``)."""

    join: str = JOIN_OFF
    exclude: tuple[str, ...] = ()

    @property
    def reads_language(self) -> bool:
        """The document label is read ONLY with the lever on AND a non-empty list: ``"off"`` reads neither, whatever
        the list says, and an empty list is today's ``"adjacent"``."""
        return self.join == JOIN_ADJACENT and bool(self.exclude)


def join_settings(toml: Mapping[str, Any]) -> JoinSettings:
    """Read and STRICTLY validate ``[pdf_paragraphs]`` from a full km.toml dict (the ``gates_ingest.region``
    precedent). Absent table = ``"off"`` with no exclusion. A non-table value, an unknown key, a ``join`` outside
    :data:`JOIN_VALUES`, or an ``exclude_languages`` that is not a list of distinct strings each in
    ``[languages].active`` (:func:`km.common.lang.active`, the one reader of that list) raises ``ValueError`` naming the
    table: the parse stage reads it at STAGE START, whatever the lever's value, so a misconfigured table fails every
    document loudly instead of silently running one branch. ``[languages]`` is read only for a non-empty list."""
    raw = toml.get(LEVER_TABLE)
    if raw is None:
        return JoinSettings()
    if not isinstance(raw, Mapping):
        raise ValueError(f"[{LEVER_TABLE}] must be a table, got {raw!r}")
    unknown = set(raw) - {"join", EXCLUDE_KEY}
    if unknown:
        raise ValueError(f"[{LEVER_TABLE}] unknown key(s) {sorted(unknown)}")
    value = raw.get("join", JOIN_OFF)
    if not isinstance(value, str) or value not in JOIN_VALUES:
        raise ValueError(f"[{LEVER_TABLE}] join must be one of {list(JOIN_VALUES)}, got {value!r}")
    codes = raw.get(EXCLUDE_KEY, [])
    if not isinstance(codes, list) or not all(isinstance(c, str) for c in codes):
        raise ValueError(
            f"[{LEVER_TABLE}] {EXCLUDE_KEY} must be a list of language codes, got {codes!r}"
        )
    if len(set(codes)) != len(codes):
        raise ValueError(f"[{LEVER_TABLE}] {EXCLUDE_KEY} repeats a code: {codes!r}")
    if codes:
        act = active_languages(dict(toml))
        outside = sorted(set(codes) - act)
        if outside:
            raise ValueError(
                f"[{LEVER_TABLE}] {EXCLUDE_KEY} names {outside}, outside [languages].active {sorted(act)}"
            )
    return JoinSettings(value, tuple(sorted(codes)))


def join_lever(toml: Mapping[str, Any]) -> str:
    """The lever alone (:func:`join_settings` validates the WHOLE table, the exclusion included)."""
    return join_settings(toml).join


def excluded_language(language: str, voting: Iterable[str], exclude: Collection[str]) -> bool:
    """THE exclusion decision for one document, from the label the langdetect stage would store for its unjoined native
    pages (``language``) and the labels of its VOTING paragraphs (``voting``): excluded when the label is listed, or when
    the label is ``"mixed"`` and a listed language casts a vote (the protective reading of a mixed document; measured
    incidence 0 of 185 native PDFs, lane s147-pj1lang probe P1). ``"und"`` (no voter) is never excluded. An empty list
    excludes nothing."""
    if not exclude:
        return False
    if language in exclude:
        return True
    return language == "mixed" and any(code in exclude for code in voting)


class NativeItem(Protocol):
    """One item of the parser's final page list (``km.ingest.parse.NativePageItem``): the fields pj1 reads."""

    @property
    def markdown(self) -> str: ...

    @property
    def kind(self) -> str: ...

    @property
    def bno(self) -> int | None: ...

    @property
    def bbox(self) -> Sequence[float] | None: ...


def page_items(
    items: Sequence[NativeItem],
    dict_blocks: Mapping[int, Mapping[str, Any]],
    constants: Pj1Constants = PINNED,
) -> list[PjItem]:
    """The page's final items with their geometry (:func:`geometry_item`, one per item, in the stored order)."""
    return [
        geometry_item(cast(ItemKind, it.kind), it.markdown, it.bno, it.bbox, dict_blocks, constants)
        for it in items
    ]


@dataclass(frozen=True)
class PageJoin:
    """One page through pj1: the page markdown (:func:`join_markdown`), the decision on every stored-neighbour pair and
    the items the decisions read."""

    markdown: str
    decisions: tuple[Decision, ...]
    items: tuple[PjItem, ...]


def join_page(
    items: Sequence[NativeItem],
    dict_blocks: Mapping[int, Mapping[str, Any]],
    constants: Pj1Constants = PINNED,
) -> PageJoin:
    """THE page function the wired parser and the census harness share (design 2.1: one seam, so the harness's decisions
    are production's): items + the page's dict text blocks keyed by block number -> decisions -> page markdown."""
    its = page_items(items, dict_blocks, constants)
    decisions = decide(its, neighbour_pairs(its), constants)
    return PageJoin(join_markdown([it.text for it in its], decisions), tuple(decisions), tuple(its))


@dataclass
class JoinTally:
    """The document's ``documents.meta.pdf_paragraphs`` stamp (design 2.7; counts only): native pages read, candidate
    pairs, joins, joins where R2's hyphen-wrap shape spans the joined break (``r2_at_join``) and each refused pair's
    FIRST refusal code.

    With a non-empty exclusion (``exclude``, lane s147-pj1lang) the stamp also carries the document's decision
    (:meth:`decide_language`): ``exclude = {"languages", "language", "decision", "pages"}``, where ``pages`` counts the
    native pages left as today's text by the exclusion (0 when included). An excluded document is stamped too (``pages``
    / ``pairs`` / ``joined`` 0: pj1 read none of its pages), so the switch probe sees the exclusion work; with an empty
    list the stamp is today's, key for key."""

    pages: int = 0
    pairs: int = 0
    joined: int = 0
    r2_at_join: int = 0
    refused: Counter[str] = field(default_factory=Counter)
    exclude: tuple[str, ...] = ()
    language: str | None = None
    excluded: bool = False
    excluded_pages: int = 0

    def decide_language(self, language: str, voting: Iterable[str], native_pages: int) -> bool:
        """Record the document's label and :func:`excluded_language`'s decision over its ``native_pages``; True =
        excluded (the caller then writes today's text and reads no dict)."""
        self.language = language
        self.excluded = excluded_language(language, voting, self.exclude)
        self.excluded_pages = native_pages if self.excluded else 0
        return self.excluded

    @property
    def stamped(self) -> bool:
        """The stamp is written when pj1 read a native page, or the exclusion left one as today's text."""
        return bool(self.pages or self.excluded_pages)

    def add(self, page: PageJoin, r2_at_join: int = 0) -> None:
        self.pages += 1
        self.pairs += len(page.decisions)
        for d in page.decisions:
            if d.joined:
                self.joined += 1
            else:
                self.refused[d.code] += 1
        self.r2_at_join += r2_at_join

    def stamp(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "rule": RULE_ID,
            "pages": self.pages,
            "pairs": self.pairs,
            "joined": self.joined,
            "r2_at_join": self.r2_at_join,
            "refused": dict(sorted(self.refused.items())),
        }
        if self.exclude:
            out["exclude"] = {
                "languages": list(self.exclude),
                "language": self.language,
                "decision": DECISION_EXCLUDED if self.excluded else DECISION_INCLUDED,
                "pages": self.excluded_pages,
            }
        return out
