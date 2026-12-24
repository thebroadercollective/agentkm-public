"""OI-1230 (owner R-147-125): a PDF whose per-font ToUnicode map names the WRONG DIGIT for some glyphs is repaired in
memory when it is opened, before any page is read.

THE CLASS. The text of a PDF is what each font's ToUnicode map says a drawn glyph stands for. One word processor's
right-to-left export writes wrong digits into that map: the page draws one digit, the text layer reads another. The map
is many-to-one, so the text cannot be corrected afterwards; but the embedded font program still says which digit each
glyph is. DESIGN-OI1230-r0 option (B), as amended by REVIEW-DESIGN-OI1230-r0 (M-2, m-1, m-6).

THE EVIDENCE, per digit entry (a code whose map target is ONE digit character):

* ``own``: the embedded program's own character map, read backwards (glyph -> characters);
* ``outline``: the glyph's contour data, hashed and looked up in the pinned asset ``data/digit_outlines.json``
  (:data:`OUTLINES_SHA256`; hash -> digit, and which hashes only ONE source file gave; nothing else). An outline that
  merely repeats the font's own map is evidence only with two sources: the file under test may itself be the one. A
  rebuild of the asset can change which files are repaired: it is a code change with the test card's kit re-run
  (``eval/tools/digit_map_kit.py``).

THE GUARDS are evaluated ONLY on an entry whose evidence disagrees with the map (M-2): a font whose evidence agrees with
its map, or that no evidence reaches, is never refused (it is counted on the stamp, report-only).

* G1: an own map counts only when it is a real character map: it agrees with the font's ToUnicode on at least
  :data:`G1_MIN_SHARE` of at least :data:`G1_MIN_ENTRIES` non-digit entries. Otherwise it counts only where the outline
  names the same digit.
* G2: an entry is repaired only with an independent outline and no conflicting evidence (D-3012).
* G3 (:func:`verify`): after the repair every page has the length of the raw read and differs from it only digit for
  digit, at exactly the glyphs that read through a repaired entry. A repair that did not take is a refusal, never a silent
  success: MuPDF caches a font at its first page read, so an override written later changes nothing (m-1).
* G4: composite Identity fonts with an embedded TrueType program only; the replacement keeps the script of the map.
* m-6: the unit of repair is the ToUnicode STREAM; a stream shared by several fonts is repaired only where every
  sharer's evidence names the same digit.

A credible own map alone against the text sends the pages that draw the disputed digit to OCR; the font's other pages
read as they are.
Other refusals mark the native pages that draw the font with a degraded region
``TEXT_LAYER_DIGIT_MAP`` (``km.ingest.digit_region``, ``quarantine.sync_digit_map_region``); ``km.claims.resolve`` mints
the claims of those pages advisory, reason ``text_layer_digit_map``. The file on disk is never written.

NOTHING HERE IS SILENT (the code review's m-1, m-2; D-2207; ``quarantine.record_digit_map_events``). A check that itself
failed (the detector, or a font it could not read) leaves the map's digits unchecked: one ``warn`` row
``ingest.digit_map_check_failed``. Every repaired document writes one ``info`` row ``ingest.digit_map_repaired``; its
legacy ``entries_own_alone`` field now stays zero. ``ocr_routed_pages`` records referrals, not OCR success.

OUT OF THE CHECK'S REACH: simple and non-TrueType fonts, and fonts written inline in a page's resources (no object
number). They are counted (``fonts_out_of_scope``), never read: "clean" on a stamp covers ``fonts_verified`` only.

THE LEVER: km.toml ``[pdf_text] digit_map`` = ``"off"`` (code default: nothing is read) | ``"detect"`` (the stamp only:
no repair, no region) | ``"repair"``.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import re
import struct
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import fitz

from km.common.mupdf import page_text, page_text_trace

logger = logging.getLogger(__name__)

LEVER_TABLE = "pdf_text"
LEVER_KEY = "digit_map"
OFF = "off"
DETECT = "detect"
REPAIR = "repair"
LEVER_VALUES = (OFF, DETECT, REPAIR)

OUTLINES_PATH = Path(__file__).parent / "data" / "digit_outlines.json"
OUTLINES_SHA256 = "0efae0ab4f23b8c01bc492b73c2995aeb036a7a736f8f44594226310ee06e83a"

#: G1 (design 4.2): observed on the real wrong fonts 0.915 .. 1.0; a re-encoded subset reads near 0.
G1_MIN_SHARE = 0.80
G1_MIN_ENTRIES = 5

#: Refusal reasons (closed).
REFUSE_OWN_ALONE = "own_without_outline"
REFUSE_MAP_NOT_CREDIBLE = "own_map_not_credible"  # G1
REFUSE_EVIDENCE_CONFLICT = "evidence_conflict"  # G2
REFUSE_SHARED_MAP = "shared_map"  # m-6
REFUSE_SELF_CHECK = "self_check_failed"  # G3
REFUSE_NOT_APPLIED = "repair_not_applied"  # G3 / m-1
REFUSE_ERROR = "repair_error"

_DIGIT_BASES = (0x30, 0x660, 0x6F0)  # ASCII, Arabic-Indic, Persian
_IDENTITY = ("Identity-H", "Identity-V")


def digit_map_lever(toml: Mapping[str, Any]) -> str:
    """Read and STRICTLY validate ``[pdf_text]`` (the ``[pdf_paragraphs]`` precedent): absent = ``"off"``; a non-table,
    an unknown key or an unknown value raises ``ValueError``, so the parse stage fails loudly at its start."""
    raw = toml.get(LEVER_TABLE)
    if raw is None:
        return OFF
    if not isinstance(raw, Mapping):
        raise ValueError(f"[{LEVER_TABLE}] must be a table, got {raw!r}")
    unknown = set(raw) - {LEVER_KEY}
    if unknown:
        raise ValueError(f"[{LEVER_TABLE}] unknown key(s) {sorted(unknown)}")
    value = raw.get(LEVER_KEY, OFF)
    if not isinstance(value, str) or value not in LEVER_VALUES:
        raise ValueError(
            f"[{LEVER_TABLE}] {LEVER_KEY} must be one of {list(LEVER_VALUES)}, got {value!r}"
        )
    return value


# --------------------------------------------------------------------------- characters, maps, glyphs


def _digit_base(ch: str) -> int | None:
    """The first code point of the digit block ``ch`` sits in; None for anything but ONE digit character."""
    if len(ch) != 1:
        return None
    return next((b for b in _DIGIT_BASES if b <= ord(ch) <= b + 9), None)


def digit_value(ch: str) -> int | None:
    """0-9 for ONE digit character of the three blocks, else None."""
    base = _digit_base(ch)
    return None if base is None else ord(ch) - base


_SECTION_RE = re.compile(rb"begin(bfchar|bfrange)(.*?)endbf(?:char|range)", re.S)
_BFCHAR_RE = re.compile(rb"<([0-9A-Fa-f\s]+)>\s*<([0-9A-Fa-f\s]*)>")
_BFRANGE_RE = re.compile(
    rb"<([0-9A-Fa-f\s]+)>\s*<([0-9A-Fa-f\s]+)>\s*(?:<([0-9A-Fa-f\s]*)>|\[([^\]]*)\])"
)
_HEX_RE = re.compile(rb"<([0-9A-Fa-f\s]*)>")
_RANGE_CAP = 0x10000
#: Codes the ranges of ONE map may expand to; more is no real map (the corpus' largest expands 65,536) but a file that
#: would hold a parse worker for minutes: the font then reads as unreadable.
_EXPANDED_MAX = 1_000_000


def _utf16(hexed: bytes) -> str:
    raw = bytes.fromhex(hexed.decode("ascii"))
    return raw.decode("utf-16-be", "replace") if len(raw) > 1 else raw.decode("latin-1")


def parse_tounicode(stream: bytes) -> dict[int, str]:
    """code -> text of a ToUnicode map. Sections apply in STREAM order, a later definition replacing an earlier one, as
    MuPDF reads them (the repair below is one appended section). Codes a map inherits through ``usecmap`` are not seen.
    Raises ``ValueError`` on a map whose ranges expand past :data:`_EXPANDED_MAX`."""
    out: dict[int, str] = {}
    expanded = 0
    for m in _SECTION_RE.finditer(stream):
        if m.group(1) == b"bfchar":
            for code, dst in _BFCHAR_RE.findall(m.group(2)):
                out[int(b"".join(code.split()), 16)] = _utf16(dst)
            continue
        for lo_hex, hi_hex, dst, array in _BFRANGE_RE.findall(m.group(2)):
            lo, hi = int(b"".join(lo_hex.split()), 16), int(b"".join(hi_hex.split()), 16)
            if not lo <= hi < lo + _RANGE_CAP:
                continue
            expanded += hi - lo + 1
            if expanded > _EXPANDED_MAX:
                raise ValueError(f"the ranges of this map expand past {_EXPANDED_MAX} codes")
            if array:
                for code, item in zip(range(lo, hi + 1), _HEX_RE.findall(array), strict=False):
                    out[code] = _utf16(item)
            elif first := _utf16(dst):
                for i in range(hi - lo + 1):
                    if ord(first[-1]) + i <= 0x10FFFF:
                        out[lo + i] = first[:-1] + chr(ord(first[-1]) + i)
    return out


def font_program(pdf: fitz.Document, font: int) -> bytes | None:
    """The embedded TrueType program of a font object; None when it has none or another kind (G4)."""
    _name, ext, _type, program = pdf.extract_font(font)
    return program if ext == "ttf" and isinstance(program, bytes) and program else None


def own_characters(program: bytes) -> dict[int, frozenset[str]]:
    """glyph id -> the characters the embedded program's own character map gives it; {} when it has none."""
    font = fitz.Font(fontbuffer=program)
    rev: defaultdict[int, set[str]] = defaultdict(set)
    for cp in cast(Iterable[int], font.valid_codepoints()):
        gid = font.has_glyph(cp)
        if gid:
            rev[int(gid)].add(chr(cp))
    return {gid: frozenset(chars) for gid, chars in rev.items()}


def outline_hash(program: bytes, gid: int) -> str | None:
    """Identity of one TrueType glyph's DRAWING: sha1 of its contour data (header, end points, flags, coordinates), the
    hinting instructions and the padding left out. None for an empty, composite or unreadable glyph."""
    try:
        if program[:4] not in (b"\x00\x01\x00\x00", b"true"):
            return None
        tables: dict[bytes, tuple[int, int]] = {}
        for i in range(struct.unpack_from(">H", program, 4)[0]):
            tag, _sum, off, length = struct.unpack_from(">4sIII", program, 12 + 16 * i)
            tables[tag] = (off, length)
        (head, _), (loca, loca_len), (glyf, glyf_len) = (
            tables[b"head"],
            tables[b"loca"],
            tables[b"glyf"],
        )
        long_loca = struct.unpack_from(">h", program, head + 50)[0] != 0
        size = 4 if long_loca else 2
        if gid < 0 or size * (gid + 2) > loca_len:
            return None
        a, b = struct.unpack_from(">II" if long_loca else ">HH", program, loca + size * gid)
        if not long_loca:
            a, b = a * 2, b * 2
        if b <= a or b > glyf_len:
            return None
        glyph = program[glyf + a : glyf + b]
        contours = struct.unpack_from(">h", glyph, 0)[0]
        if contours <= 0:
            return None
        ends = 10 + 2 * contours
        points = struct.unpack_from(">H", glyph, ends - 2)[0] + 1
        body = glyph[ends + 2 + struct.unpack_from(">H", glyph, ends)[0] :]
        flags: list[int] = []
        i = 0
        while len(flags) < points:
            flag = body[i]
            i += 1
            repeat = 0
            if flag & 8:
                repeat = body[i]
                i += 1
            flags.extend([flag] * (1 + repeat))
        for flag in flags[:points]:
            i += 1 if flag & 2 else 0 if flag & 16 else 2
            i += 1 if flag & 4 else 0 if flag & 32 else 2
        return hashlib.sha1(glyph[:ends] + body[:i]).hexdigest() if i <= len(body) else None
    except (struct.error, IndexError, KeyError):
        return None


@dataclass(frozen=True)
class Outlines:
    """The outline dictionary: hash -> digit, and the hashes a single source file gave."""

    digits: Mapping[str, int]
    one_source: frozenset[str] = frozenset()

    def digit(self, outline: str | None, own: int | None) -> int | None:
        """The digit of an outline, as evidence BESIDE the font's own reading ``own`` (None = the font names none)."""
        digit = None if outline is None else self.digits.get(outline)
        return None if digit == own and outline in self.one_source else digit


@functools.lru_cache(maxsize=1)
def load_outlines() -> Outlines:
    """The pinned outline dictionary (hash -> digit). Refuses any other bytes: the test card was read WITH this asset."""
    data = OUTLINES_PATH.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != OUTLINES_SHA256:
        raise ValueError(
            f"{OUTLINES_PATH.name} sha256 {digest} is not the pinned {OUTLINES_SHA256}: rebuild it with "
            "scripts/ops/build_digit_outlines.py and re-run the OI-1230 test kit before moving the pin"
        )
    asset = json.loads(data)
    return Outlines(asset["outlines"], frozenset(asset["one_source"]))


# --------------------------------------------------------------------------- the findings


@dataclass(frozen=True)
class Entry:
    """One digit entry of one font: the code, the glyph it draws, what the map says, what the evidence says."""

    font: int
    tounicode: int
    code: int
    gid: int
    said: str
    digit: int | None  # the evidence's digit; None = no evidence, or it conflicts
    evidence: str | None  # "own" | "outline" (the tier that names ``digit``)
    refusal: str | None = None
    own_alone: bool = False  # evidence "own", and no outline the dictionary knows beside it

    @property
    def wrong(self) -> bool:
        return (
            self.refusal is None and self.digit is not None and self.digit != digit_value(self.said)
        )

    @property
    def repaired(self) -> str:
        """The character the repair writes: the evidence's digit in the script block the map already names."""
        base = _digit_base(self.said)
        assert base is not None and self.digit is not None
        return chr(base + self.digit)


@dataclass
class Findings:
    """What the digit maps of one PDF say against the fonts themselves. Counts are FONT OBJECTS unless named entries."""

    entries: list[Entry] = field(default_factory=list)  # every in-scope digit entry
    #: fonts G4 leaves alone whose map names a digit, and fonts with no object number (never read)
    out_of_scope: int = 0
    unreadable: int = 0  # in-scope fonts the detector could not read: their digits are UNCHECKED
    checked: int = 0  # in-scope fonts whose map names a digit and whose program was read
    #: EVERY font object the pages list: xref -> (the name MuPDF's text trace gives it, its 1-based pages)
    fonts: dict[int, tuple[str, frozenset[int]]] = field(default_factory=dict)

    @property
    def wrong(self) -> list[Entry]:
        return [e for e in self.entries if e.wrong]

    @property
    def refused(self) -> list[Entry]:
        return [e for e in self.entries if e.refusal is not None]


def _judge(
    said: int, own: int | None, outline: int | None, credible: Callable[[], bool]
) -> tuple[int | None, str | None, str | None]:
    """(digit, evidence, refusal) of one entry. ``credible`` (G1) is asked only for an own map that disagrees."""
    if own is None:
        return outline, None if outline is None else "outline", None
    if own == said and outline in (None, said):
        return said, "own", None
    if outline is not None and outline != own:
        # the two disagree: only a map G1 does not credit, against an outline that says the text is RIGHT, is settled
        if outline == said and not credible():
            return said, "outline", None
        return None, None, REFUSE_EVIDENCE_CONFLICT
    if outline is not None:
        return own, "own" if credible() else "outline", None
    # D-3012: agreement on letters cannot establish which map gives this digit.
    return None, None, REFUSE_OWN_ALONE if credible() else REFUSE_MAP_NOT_CREDIBLE


def _share_agrees(said: str, own: frozenset[str]) -> bool:
    nfkc = unicodedata.normalize
    return (
        said in own
        or nfkc("NFKC", said) in {nfkc("NFKC", c) for c in own}
        or bool(unicodedata.mirrored(said))
    )


def map_agreement(
    tounicode: Mapping[int, str], gids: Mapping[int, int], own: Mapping[int, frozenset[str]]
) -> tuple[int, int]:
    """G1's reading: (non-digit single-character entries whose glyph the own map names, how many it agrees with)."""
    n = same = 0
    for code, said in tounicode.items():
        chars = own.get(gids.get(code, code))
        if len(said) != 1 or digit_value(said) is not None or not chars:
            continue
        n += 1
        same += _share_agrees(said, chars)
    return n, same


def _ref(pdf: fitz.Document, xref: int, key: str) -> int | None:
    kind, value = pdf.xref_get_key(xref, key)
    return int(value.split()[0]) if kind == "xref" else None


def _cid_to_gid(pdf: fitz.Document, font: int) -> bytes | None:
    """The CIDToGIDMap stream of a composite font's descendant; None = Identity (the glyph id is the code)."""
    kind, value = pdf.xref_get_key(font, "DescendantFonts")
    if kind == "xref":
        value = pdf.xref_object(int(value.split()[0]), compressed=True)
    m = re.search(r"(\d+)\s+\d+\s+R", value)
    stream = _ref(pdf, int(m.group(1)), "CIDToGIDMap") if m else None
    return None if stream is None else pdf.xref_stream(stream)


def _font_entries(
    pdf: fitz.Document,
    font: int,
    tounicode: int,
    tmap: Mapping[int, str],
    outlines: Outlines,
) -> list[Entry] | None:
    """The digit entries of one composite Identity font with their evidence; None when its program is not an embedded
    TrueType one (G4)."""
    program = font_program(pdf, font)
    if program is None:
        return None
    to_gid = _cid_to_gid(pdf, font)
    gids = (
        {}
        if to_gid is None
        else {c: int.from_bytes(to_gid[2 * c : 2 * c + 2], "big") for c in tmap}
    )
    own = own_characters(program)

    @functools.cache
    def credible() -> bool:
        n, same = map_agreement(tmap, gids, own)
        return n >= G1_MIN_ENTRIES and same >= G1_MIN_SHARE * n

    out: list[Entry] = []
    for code, said in sorted(tmap.items()):
        value = digit_value(said)
        if value is None:
            continue
        gid = gids.get(code, code)
        named = {d for d in map(digit_value, own.get(gid, ())) if d is not None}
        mine = next(iter(named)) if len(named) == 1 else None
        outline = outlines.digit(outline_hash(program, gid), mine)
        digit, evidence, refusal = _judge(value, mine, outline, credible)
        alone = evidence == "own" and outline is None
        out.append(Entry(font, tounicode, code, gid, said, digit, evidence, refusal, alone))
    return out


def _settle_shared(entries: list[Entry], sharers: Mapping[int, int]) -> list[Entry]:
    """m-6: one override changes every font that uses the stream, so a wrong entry of a SHARED stream stands only when
    every sharer names the same digit for that code; otherwise it is refused."""
    votes: defaultdict[tuple[int, int], list[int | None]] = defaultdict(list)
    for e in entries:
        votes[e.tounicode, e.code].append(e.digit)
    out = []
    for e in entries:
        mine = votes[e.tounicode, e.code]
        agreed = len(mine) == sharers[e.tounicode] and set(mine) == {e.digit}
        if e.wrong and not agreed:
            e = Entry(e.font, e.tounicode, e.code, e.gid, e.said, None, None, REFUSE_SHARED_MAP)
        out.append(e)
    return out


def _trace_name(basefont: str) -> str:
    """A BaseFont as ``Page.get_texttrace`` prints it: no subset tag, cut at MuPDF's 31 characters."""
    return re.sub(r"^[A-Z]{6}\+", "", basefont)[:31]


def findings(pdf: fitz.Document, outlines: Outlines | None = None) -> Findings:
    """Read every font object the pages reference. Loads NO page (the repair must come before the first page read)."""
    outlines = load_outlines() if outlines is None else outlines
    pages: defaultdict[int, set[int]] = defaultdict(set)
    info: dict[int, tuple[str, str, str]] = {}
    inline: set[tuple[str, str, str]] = set()
    for pno in range(pdf.page_count):
        for xref, _ext, ftype, name, _res, encoding, *_rest in pdf.get_page_fonts(pno, full=True):
            if not xref:
                inline.add((ftype, name, encoding or ""))
                continue
            info[xref] = (ftype, name, encoding or "")
            pages[xref].add(pno + 1)
    streams = {x: t for x in info if (t := _ref(pdf, x, "ToUnicode")) is not None}
    maps: dict[int, dict[int, str]] = {}
    out = Findings(fonts={x: (_trace_name(info[x][1]), frozenset(ps)) for x, ps in pages.items()})
    out.out_of_scope = len(inline)
    entries: list[Entry] = []
    for font, stream in sorted(streams.items()):
        ftype, _name, encoding = info[font]
        in_scope = ftype == "Type0" and encoding in _IDENTITY
        try:
            if stream not in maps:
                maps[stream] = parse_tounicode(pdf.xref_stream(stream) or b"")
            if not any(digit_value(said) is not None for said in maps[stream].values()):
                continue
            got = _font_entries(pdf, font, stream, maps[stream], outlines) if in_scope else None
        except Exception as exc:  # noqa: BLE001 — one unreadable font never fails a parse: counted, no evidence
            logger.warning("digit map: font %d unreadable (%s)", font, type(exc).__name__)
            if in_scope:
                out.unreadable += 1
            else:
                out.out_of_scope += 1
            continue
        if got is None:
            out.out_of_scope += 1
            continue
        out.checked += 1
        entries += got
    out.entries = _settle_shared(entries, Counter(streams.values()))
    return out


# --------------------------------------------------------------------------- the repair and its self-check


def override_section(chars: Mapping[int, str]) -> bytes:
    """``bfchar`` sections (at most 100 entries each) mapping each code to its character."""
    items = sorted(chars.items())
    out = b""
    for i in range(0, len(items), 100):
        part = items[i : i + 100]
        rows = "".join(f"<{code:04X}> <{ord(ch):04X}>\n" for code, ch in part)
        out += f"{len(part)} beginbfchar\n{rows}endbfchar\n".encode("ascii")
    return out


def append_override(pdf: fitz.Document, stream: int, chars: Mapping[int, str]) -> None:
    """Append ``chars`` to a ToUnicode stream of the OPEN document (in memory; the file is never written)."""
    raw = pdf.xref_stream(stream) or b""
    at = raw.rfind(b"endcmap")
    section = override_section(chars)
    pdf.update_stream(stream, raw + b"\n" + section if at < 0 else raw[:at] + section + raw[at:])


def _override(pdf: fitz.Document, found: Findings, char: Callable[[Entry], str]) -> None:
    fixes: defaultdict[int, dict[int, str]] = defaultdict(dict)
    for e in found.wrong:
        fixes[e.tounicode][e.code] = char(e)
    for stream, chars in fixes.items():
        append_override(pdf, stream, chars)


def repair(pdf: fitz.Document, found: Findings) -> None:
    """Override every wrong entry. Call BEFORE any page of ``pdf`` is read: MuPDF caches a font at its first use."""
    _override(pdf, found, lambda e: e.repaired)


def mark(pdf: fitz.Document, found: Findings) -> dict[str, str]:
    """The self-check's ruler: on a handle of its own, give every wrong entry a private-use character of its own, so the
    text trace shows exactly which drawn glyphs read through it (a font name cannot: two subsets of one face share it).
    Returns private-use character -> the character the repair writes there."""
    keys = sorted({(e.tounicode, e.code) for e in found.wrong})
    marks = {key: chr(0xE000 + i) for i, key in enumerate(keys)}
    _override(pdf, found, lambda e: marks[e.tounicode, e.code])
    return {marks[e.tounicode, e.code]: e.repaired for e in found.wrong}


@dataclass
class SelfCheck:
    """G3's reading: ``refusal`` None = the repair holds. Counts are characters of ``Page.get_text``."""

    refusal: str | None = None
    chars_changed: int = 0
    pages_changed: list[int] = field(default_factory=list)


def _trace_chars(page: fitz.Page) -> list[tuple[str, int, str]]:
    """(font name, glyph id, character) of every drawn character, in content-stream order."""
    return [
        (str(span["font"]), int(ch[1]), chr(ch[0]) if ch[0] > 0 else "")
        for span in page_text_trace(page)
        for ch in span["chars"]
    ]


def verify(
    raw: fitz.Document, marked: fitz.Document, repaired: fitz.Document, found: Findings
) -> SelfCheck:
    """G3, page by page on three fresh handles of one file (``marked`` carries :func:`mark`, ``repaired``
    :func:`repair`). The text keeps its length and changes only digit for digit; in the text trace exactly the marked
    glyphs changed, each to the digit the repair writes. A marked glyph that did NOT change, or one that only wrong entries
    can have drawn and that carries no mark, says the override never took: a refusal, never a silent success (m-1)."""
    out = SelfCheck()
    target = mark(marked, found)
    for i in range(raw.page_count):
        before, after = page_text(raw[i]), page_text(repaired[i])
        if len(before) != len(after):
            return SelfCheck(REFUSE_SELF_CHECK)
        diff = [(a, b) for a, b in zip(before, after, strict=True) if a != b]
        if any(_digit_base(a) is None or _digit_base(a) != _digit_base(b) for a, b in diff):
            return SelfCheck(REFUSE_SELF_CHECK)
        if diff:
            out.chars_changed += len(diff)
            out.pages_changed.append(i + 1)
        drawn, ruler, now = (_trace_chars(d[i]) for d in (raw, marked, repaired))
        if not [c[:2] for c in drawn] == [c[:2] for c in ruler] == [c[:2] for c in now]:
            return SelfCheck(REFUSE_SELF_CHECK)
        sure = _only_wrong(found, i + 1)
        for (name, gid, a), (_n, _g, m), (_n2, _g2, b) in zip(drawn, ruler, now, strict=True):
            if m == a and b == a:
                if (name, gid, a) in sure:
                    return SelfCheck(REFUSE_NOT_APPLIED)
            elif b == a:
                return SelfCheck(REFUSE_NOT_APPLIED)
            elif b != target.get(m):
                return SelfCheck(REFUSE_SELF_CHECK)
    return out


def _only_wrong(found: Findings, pno: int) -> set[tuple[str, int, str]]:
    """(trace name, glyph, map character) that EVERY font of that name on the page reads through a wrong entry."""
    here: defaultdict[str, list[int]] = defaultdict(list)
    for font, (name, pages) in found.fonts.items():
        if pno in pages:
            here[name].append(font)
    wrong: defaultdict[int, set[tuple[int, str]]] = defaultdict(set)
    for e in found.wrong:
        wrong[e.font].add((e.gid, e.said))
    return {
        (name, gid, said)
        for name, fonts in here.items()
        for gid, said in set.intersection(*(wrong.get(f, set()) for f in fonts))
    }


def pages_drawing(
    pdf: fitz.Document, found: Findings, fonts: Mapping[int, Collection[int] | None]
) -> list[int]:
    """The 1-based pages that DRAW one of ``fonts``, by the text trace's font names: one of the glyphs given for the font,
    or any (None). A page that only lists the font is left out, unless the trace draws under a name no font of that page
    carries: then nothing proves the font undrawn."""
    out = []
    for i in range(pdf.page_count):
        here = {f: gids for f, gids in fonts.items() if i + 1 in found.fonts[f][1]}
        if not here:
            continue
        listed = {name for name, pages in found.fonts.values() if i + 1 in pages}
        drawn = {(name, gid) for name, gid, _ch in _trace_chars(pdf[i])}
        if {name for name, _gid in drawn} - listed or any(
            name == found.fonts[f][0] and (gids is None or gid in gids)
            for f, gids in here.items()
            for name, gid in drawn
        ):
            out.append(i + 1)
    return out


# --------------------------------------------------------------------------- the one opener


@dataclass
class Reading:
    """One PDF through the check: what the parse stage stamps and, on a refusal, marks."""

    mode: str
    found: Findings = field(default_factory=Findings)
    check: SelfCheck = field(default_factory=SelfCheck)
    applied: bool = False
    error: str | None = (
        None  # the detector itself failed (exception class): nothing repaired, nothing refused
    )
    #: pages that draw a font the guards refused, mode "repair" only; the parse stage keeps its native ones
    refused_pages: list[int] = field(default_factory=list)
    ocr_pages: set[int] = field(default_factory=set)

    def refusals(self) -> dict[str, int]:
        """Refusal reason -> digit entries left as the map has them."""
        n = Counter(e.refusal for e in self.found.refused if e.refusal)
        if self.check.refusal is not None:
            n[self.check.refusal] += len(self.found.wrong)
        return dict(sorted(n.items()))

    def stamp(self) -> dict[str, Any] | None:
        """``documents.meta.digit_map`` (counts and page numbers only); None when no font map names a digit and no font
        went unread."""
        f = self.found
        if not (f.checked or f.out_of_scope or f.unreadable or self.error):
            return None
        by_font: defaultdict[int, list[Entry]] = defaultdict(list)
        for e in f.entries:
            by_font[e.font].append(e)
        clean = [es for es in by_font.values() if not any(e.wrong or e.refusal for e in es)]
        undecided = sum(1 for es in clean if any(e.digit is None for e in es))
        wrong = f.wrong
        return {
            "mode": self.mode,
            "rule": "outline-v2",
            "ocr_routed_pages": sorted(self.ocr_pages),
            "asset_sha256": OUTLINES_SHA256,
            "fonts": f.checked,
            "fonts_verified": len(clean) - undecided,
            "fonts_undecided": undecided,
            "fonts_unreadable": f.unreadable,
            "fonts_out_of_scope": f.out_of_scope,
            "fonts_wrong": len({e.font for e in wrong}),
            "entries_wrong": len(wrong),
            "entries_repaired": len(wrong) if self.applied else 0,
            "evidence": dict(sorted(Counter(str(e.evidence) for e in wrong).items())),
            "entries_own_alone": sum(e.own_alone for e in wrong),
            "chars_changed": self.check.chars_changed,
            "pages_changed": list(self.check.pages_changed),
            "refusals": self.refusals(),
            "refused_pages": list(self.refused_pages),
            "error": self.error,
        }


@contextmanager
def open_pdf(
    path: Path | str, toml: Mapping[str, Any]
) -> Iterator[tuple[fitz.Document, Reading | None]]:
    """``fitz.open`` for every reader of a PDF's TEXT: the document with its digit maps repaired per the lever, and the
    reading (None with the lever off, where this IS ``fitz.open``). No page has been read through the yielded handle
    unless the self-check read it. A repair the self-check refuses is dropped with its handle: the caller gets a freshly
    opened raw document."""
    mode = digit_map_lever(toml)
    pdf = fitz.open(str(path))
    reading: Reading | None = None
    try:
        if mode != OFF and pdf.is_pdf:
            reading = Reading(mode)
            outlines = (
                load_outlines()
            )  # an asset off its pin is our fault, not the file's: the stage fails loudly
            try:
                reading.found = findings(pdf, outlines)
            except Exception as exc:  # noqa: BLE001 — the check never fails a parse; the stamp carries the class
                logger.warning("digit map: detector failed (%s)", type(exc).__name__)
                reading.error = type(exc).__name__
            if mode == REPAIR and (reading.found.wrong or reading.found.refused):
                with fitz.open(str(path)) as raw, fitz.open(str(path)) as marked:
                    _repair_checked(raw, marked, pdf, reading)
                if reading.check.refusal is not None:
                    pdf.close()
                    pdf = fitz.open(str(path))
        yield pdf, reading
    finally:
        pdf.close()


def _repair_checked(
    raw: fitz.Document, marked: fitz.Document, pdf: fitz.Document, reading: Reading
) -> None:
    """Repair ``pdf``, check it against ``raw`` and name the pages a refusal leaves suspect."""
    found = reading.found
    if found.wrong:
        try:
            repair(pdf, found)
            reading.check = verify(raw, marked, pdf, found)
        except Exception as exc:  # noqa: BLE001 — a failed repair is a refusal (the raw text and a marked region)
            logger.warning("digit map: repair failed (%s)", type(exc).__name__)
            reading.check = SelfCheck(REFUSE_ERROR)
        reading.applied = reading.check.refusal is None
    # A shared override requires every vote. If withheld because one vote was
    # own-only, the other would-be repairs on that stream are disputed too.
    disputes = {(e.tounicode, e.code) for e in found.refused if e.refusal == REFUSE_OWN_ALONE}
    routed: defaultdict[int, set[int]] = defaultdict(set)
    suspect: dict[int, None] = {}
    for e in found.refused:
        if (e.tounicode, e.code) in disputes:
            routed[e.font].add(e.gid)
        else:
            suspect[e.font] = None
    if reading.check.refusal is not None:
        suspect |= {e.font: None for e in found.wrong}

    def affected(fonts: Mapping[int, Collection[int] | None]) -> list[int]:
        if not fonts:
            return []
        try:
            return pages_drawing(raw, found, fonts)
        except Exception as exc:  # noqa: BLE001 — nothing then proves a suspect font undrawn: every page that lists one
            logger.warning("digit map: page search failed (%s)", type(exc).__name__)
            return sorted(set().union(*(found.fonts[f][1] for f in fonts)))

    reading.ocr_pages = set(affected(routed))
    reading.refused_pages = affected(suspect)
