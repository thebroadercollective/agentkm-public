"""Title text: the value order before any SQL, the normalisation and the SHAPE TEST.

DESIGN-TITLES r3.1 section 5 (VALUE ORDER, THE PICK). The shape test is the reviewed Python port of the W11-5 count
(/home/user/km-runs/s147/titles/filemeta_count.py ``norm`` / ``feats`` / ``cls0`` and sql/titles_count.py's ``L`` /
``HAN`` / ``D`` / ``GENERIC`` / ``GEN_TOKEN``; PORT-CHECK 1,069 of 1,069 against the SQL test), copied byte for byte
so the build's per-source counts can be put beside the count's (the second reader, DESIGN s6). It classifies a
candidate string as one of ``empty``, ``garbled``, ``too_long``, ``too_short``, ``low_letter``, ``repeats``,
``generic`` or ``None`` (usable). There is NO "shared" class at ingest (DESIGN s5: it is corpus-relative).

DESIGN-TITLES r3.2 R.4 B1 (owner R-147-161, titles for ALL languages; rule ``titles-pick-2``): the count's letter, digit
and Han classes are WIDENED by a union with Unicode categories (LETTERS, DIGITS, DENSE below), so a title in any
script can be picked and two different titles in a script outside the count's ranges no longer key 'same'. On strings
of characters the count's ranges cover the port is unchanged (tests/unit/titles/test_text_scripts.py, PORT EQUALITY).
GENERIC and the reply / forward prefixes stay enumerated per language (DESIGN r3.2 R.4 "NOT changed", R.9).

VALUE ORDER (every value, before json.dumps and before any SQL): Cf characters stripped EXCEPT U+200C (ZWNJ) and
U+200D (ZWJ), which are orthographic in Persian (T5) -> :func:`km.ingest.eml.pg_safe_text` (NUL and lone surrogates ->
U+FFFD; OI-916; reused, REV.03) -> a codepoint-safe UTF-8 cap. A U+FFFD then trips ``R_GARBLED``, so a sanitised
value is classed ``garbled`` and its rung is skipped: a handled case, counted, not a degradation.
"""

from __future__ import annotations

import re
import sys
import unicodedata
from typing import TypedDict

__all__ = [
    "RAW_CAP_BYTES",
    "agree",
    "cap_utf8",
    "classify",
    "feats",
    "filename_candidate",
    "key",
    "norm",
    "sanitize",
    "strip_cf",
    "strip_subject_prefix",
]

# ---- the count's constants (sql/titles_count.py, verbatim) ---------------------------------------------------------
#: Written with \u escapes on purpose: a CJK COMPATIBILITY ideograph (U+F900) typed literally is folded to its
#: canonical twin by editors and transports (it happened while this file was written), which would shift the ranges.
L = (
    "A-Za-z\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u024f\u0370-\u03ff\u0400-\u04ff\u0620-\u064a\u066e-"
    "\u06d3\u06d5\u06fa-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb50-\ufdff\ufe70-\ufeff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
)
HAN = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
D = "0-9\u0660-\u0669\u06f0-\u06f9"
GENERIC = [
    "contents", "table of contents", "abstract", "introduction", "summary", "overview", "index", "preface",
    "foreword", "references", "bibliography", "appendix", "chapter", "section", "part", "note", "notes", "draft",
    "final", "title", "agenda", "minutes", "memo", "report", "presentation", "slide", "sheet", "page", "document",
    "untitled", "home", "menu", "navigation", "skip to content", "skip to main content", "main menu", "search",
    "login", "log in", "sign in", "cookies", "table", "figure", "image", "re", "fw", "fwd", "no subject",
    "содержание", "оглавление", "введение", "аннотация", "реферат", "предисловие", "список литературы", "глава",
    "раздел", "приложение", "без темы", "目录", "目錄", "摘要", "前言", "引言", "概述", "附录", "附錄",
    "فهرست", "فهرست مطالب", "مقدمه", "چکیده", "پیشگفتار", "خلاصه", "فصل", "بخش", "پیوست",
    "índice", "indice", "resumen", "introducción", "sommaire", "résumé", "inhaltsverzeichnis", "einleitung",
    "zusammenfassung", "sommario", "introduzione", "sumário", "resumo", "introdução", "الفهرس", "المحتويات",
    "مقدمة", "ملخص",
]  # fmt: skip
GEN_TOKEN = (
    "^(img|dsc|dscn|scan|scanned|image|photo|pxl|screenshot|doc|docs|document|file|page|sheet|slide|"
    "untitled|new|download|attachment|copy|final|draft|output|export|print|unnamed|noname|mail|message|"
    "email|letter|report|data|table|book|presentation)( (img|doc|document|file|page|copy|final|draft|new))*$"
)

# ---- DESIGN-TITLES r3.2 R.4 B1: titles in EVERY script (owner R-147-161) -------------------------------------------
# The count's L was a fixed list of scripts: Hangul, Hebrew, Devanagari, Thai, Armenian, Georgian, Ethiopic and kana
# scored 0 letters (classed too_short; mixed kana-kanji low_letter) and an EMPTY comparison key (so agree() read any two
# such strings 'same'). The classes below are a UNION with the count's ranges, so a string made only of characters
# those ranges (and D) cover, plus characters that are neither a letter, a mark nor a decimal digit, classifies and keys
# exactly as before (the second reader stays exact on it, DESIGN r3.1 s6):
#   LETTERS = L, or Unicode category L* (Lu Ll Lt Lm Lo), or Mn / Mc: marks count as letters (Indic and Thai vowel
#             signs, Arabic harakat, decomposed accents); NOT a letter outside L: the enclosing marks (Me: the keycap
#             U+20E3, the enclosing circle) and the default-ignorable letters and marks (NOT_LETTERS: the variation
#             selectors, U+FE0F among them, the Hangul fillers, the grapheme joiner), so three emoji, keycaps or
#             fillers are not a title (REVIEW-TITLEB1-code F1);
#   DIGITS  = D, or category Nd (the comparison key's digits);
#   DENSE   = HAN, or a category-L* letter in the Hangul syllables, Hiragana or Katakana blocks or the supplementary
#             ideographic planes (too_short / too_long read it: a two-syllable Korean, two-kana or two-character
#             CJK extension B title is not too_short, as a two-character Han one is not; a combining voiced sound
#             mark U+3099 / U+309A is a letter, not dense, so a decomposed kana title counts as its composed twin).
# The stdlib re has no \p{L} and no dependency may be added (uv-locked .venv), so each class is GENERATED at import from
# unicodedata.category and PINNED by a test with UNIDATA_VERSION: a Python whose Unicode tables differ changes the shape
# test, a reviewed rule bump (km.titles.levers.PICK_RULE), never a silent drift.

#: The Unicode version the generated classes come from (the pin's other half).
UNIDATA_VERSION = unicodedata.unidata_version
#: The blocks whose letters join HAN in the dense class: Hangul syllables, Hiragana, Katakana, and the supplementary and
#: tertiary ideographic planes (CJK extensions B-H, the compatibility ideographs supplement).
DENSE_BLOCKS = "\uac00-\ud7af\u3040-\u309f\u30a0-\u30ff\U00020000-\U0003ffff"
#: Letters and marks that are NOT letters (Unicode 15.0 Default_Ignorable_Code_Point of category L* / M*; unicodedata
#: has no such property, so the list is written out and the class digest pins it): the combining grapheme joiner, the
#: Hangul fillers (U+115F, U+1160, U+3164, U+FFA0), the Khmer inherent vowels, the Mongolian free variation selectors,
#: the variation selectors 1-16 (U+FE0F, the emoji presentation selector) and 17-256. None is in L.
NOT_LETTERS = "\u034f\u115f-\u1160\u17b4-\u17b5\u180b-\u180d\u180f\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef"


_MAX_CP = 0x110000


def _range_spans(body: str) -> list[tuple[int, int]]:
    """The ``(first, last)`` codepoint spans of a class body of single characters and ``a-b`` ranges, as L, D, HAN and
    DENSE_BLOCKS are written (no escape, no class syntax; a test checks the spans against ``re`` on every codepoint)."""
    spans: list[tuple[int, int]] = []
    i = 0
    while i < len(body):
        if i + 2 < len(body) and body[i + 1] == "-":
            a, b = ord(body[i]), ord(body[i + 2])
            i += 3
        else:
            a = b = ord(body[i])
            i += 1
        if a > b:
            raise ValueError("a reversed range in a class body")
        spans.append((a, b))
    return spans


def _set(
    flags: bytearray, body: str, source: bytes | bytearray | None = None, value: int = 1
) -> None:
    """Set every codepoint of ``body``'s ranges in ``flags`` to ``value`` (copying ``source``'s flags when given)."""
    for a, b in _range_spans(body):
        flags[a : b + 1] = source[a : b + 1] if source is not None else bytes([value]) * (b - a + 1)


def _body(flags: bytes | bytearray) -> str:
    """A regex class body (``\\U`` escapes, runs as ranges) of the codepoints marked in ``flags``."""
    out = []
    for m in re.finditer(b"\x01+", flags):
        a, b = m.start(), m.end() - 1
        out.append(f"\\U{a:08x}" if a == b else f"\\U{a:08x}-\\U{b:08x}")
    return "".join(out)


def _class_bodies() -> tuple[str, str, str]:
    """One category scan of every codepoint -> the class bodies of LETTERS, DIGITS and DENSE (about 0.2 s, once).
    The category names are interned: ~1.1 M fresh two-character strings would otherwise peak at ~65 MB."""
    cats = list(map(sys.intern, map(unicodedata.category, map(chr, range(_MAX_CP)))))
    letter_cats = {c for c in set(cats) if c[0] == "L" or c in ("Mn", "Mc")}
    letters = bytearray(1 if c in letter_cats else 0 for c in cats)
    _set(letters, NOT_LETTERS, value=0)
    # the union LAST: the count's ranges stay letters (U+0488 / U+0489 are Me inside L)
    _set(letters, L)
    digits = bytearray(1 if c == "Nd" else 0 for c in cats)
    _set(digits, D)
    dense = bytearray(_MAX_CP)
    # a category-L* letter of the blocks only (not U+30FB, U+30A0, U+309B / U+309C, nor the combining U+3099 /
    # U+309A, nor an unassigned codepoint of the planes), then HAN whole
    _set(dense, DENSE_BLOCKS, source=bytearray(1 if c[0] == "L" else 0 for c in cats))
    _set(dense, HAN)
    return _body(letters), _body(digits), _body(dense)


#: The generated class bodies (regex syntax, ``\U`` escapes). Each is a superset of its count constant (L, D, HAN).
LETTERS, DIGITS, DENSE = _class_bodies()

# ---- the Python port of the shape test (filemeta_count.py; its classes widened by B1 above) ------------------------
R_LET = re.compile(f"[^{LETTERS}]")
R_HAN = re.compile(f"[^{DENSE}]")  # the DENSE count; ``feats`` keeps the port's key name ``han``
R_KEY = re.compile(f"[^{LETTERS}{DIGITS}]")
R_WORDS = re.compile(f"[^{LETTERS} ]")
R_WS = re.compile(r"\s+")
R_LEAD = re.compile(r"^[\s#*>|•·–—-]+")
R_TRAIL = re.compile(r"[\s*|#]+$")
R_GARBLED = re.compile(
    "\ufffd|[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f]|[\ue000-\uf8ff]|[ÃÂÐÑØÙ][\u0080-¿]"
    r"|\[\[(GRAPHIC-DROPPED|FIGURE)"
)
R_REPEAT = re.compile(r"(.)\1{4,}")
R_GENPREFIX = re.compile(r"^(microsoft (word|powerpoint|excel)|copy of|untitled)")
R_HEX = re.compile(r"^[0-9a-f]{16,}$")
R_GENTOK = re.compile(GEN_TOKEN)
GENSET = frozenset(GENERIC)

#: The count's reply / forward prefix strip of an e-mail subject (sql/titles_count.py, the b_email_subject rung).
R_SUBJECT_PREFIX = re.compile(
    r"^\s*((re|fw|fwd|aw|wg|tr|rv|ответ|отв|пересл|回复|答复|转发|پاسخ|ارسال مجدد)\s*(\[\d+\])?\s*[:：]\s*)+",
    re.IGNORECASE,
)
#: The count's file-name candidate: the extension cut, runs of ``_ . +`` read as a space (the e_filename rung).
R_FN_EXT = re.compile(r"\.[A-Za-z0-9]{1,5}$")
R_FN_SEP = re.compile(r"[_.+]+")

#: The raw ``documents.meta.file_title.value`` cap (UTF-8 bytes; DESIGN n4 of r1). A value this long is far past the
#: shape test's 150-character ``too_long`` bound, so the cap never changes which rung wins.
RAW_CAP_BYTES = 2048

#: Format characters KEPT by the Cf strip (T5): ZWNJ and ZWJ are orthographic in Persian.
_KEEP_CF = frozenset({"\u200c", "\u200d"})


class Feats(TypedDict):
    len: int
    letters: int
    han: int
    key: str
    words: str


def norm(raw: str | None) -> str:
    """The count's normalisation: whitespace runs collapsed, leading bullets / markers and trailing ``* | #`` cut."""
    s = R_WS.sub(" ", raw or "")
    s = R_LEAD.sub("", s)
    s = R_TRAIL.sub("", s)
    return s.strip(" \t\n\r\f\v")


def feats(s: str) -> Feats:
    """The port's features: ``letters`` counts LETTERS, ``han`` counts the DENSE class (the port's key name), ``key`` is
    LETTERS and DIGITS lower-cased (marks KEPT), ``words`` is LETTERS and spaces, lower-cased."""
    words = R_WS.sub(" ", R_WORDS.sub(" ", s)).strip().lower()
    return {
        "len": len(s),
        "letters": len(R_LET.sub("", s)),
        "han": len(R_HAN.sub("", s)),
        "key": R_KEY.sub("", s).lower(),
        "words": words,
    }


def classify(s: str) -> str | None:
    """The shape class of a NORMALISED candidate; ``None`` = usable (the port's ``cls0``)."""
    f = feats(s)
    if f["len"] == 0:
        return "empty"
    if R_GARBLED.search(s):
        return "garbled"
    if f["len"] > 150 or f["han"] > 60:
        return "too_long"
    if f["letters"] < 3 and f["han"] < 2:
        return "too_short"
    if f["letters"] / f["len"] < 0.5:
        return "low_letter"
    if R_REPEAT.search(s):
        return "repeats"
    w = f["words"]
    if w in GENSET or R_GENPREFIX.search(w) or R_HEX.search(f["key"]) or R_GENTOK.search(w):
        return "generic"
    return None


def key(s: str) -> str:
    """The comparison key: LETTERS and DIGITS only, lower-cased (drops ZWNJ / ZWJ, punctuation and spaces; KEEPS marks,
    so a precomposed / decomposed mismatch reads 'differ': a title equal to its file name may be shown, rather than one
    that differs skipped, DESIGN r3.2 R.4 B1)."""
    return feats(s)["key"]


def agree(a: str, b: str) -> str:
    """``same`` / ``contains`` / ``differ`` on comparison keys (the port's ``agree``)."""
    ka, kb = key(a), key(b)
    if ka == kb:
        return "same"
    if min(len(ka), len(kb)) >= 4 and (ka in kb or kb in ka):
        return "contains"
    return "differ"


def strip_cf(s: str) -> str:
    """Remove Unicode format characters (category Cf: bidi controls, LRM / RLM / ALM, zero-width space, word joiner,
    BOM, tag characters) EXCEPT ZWNJ / ZWJ (T5)."""
    if not any(unicodedata.category(ch) == "Cf" for ch in s):
        return s
    return "".join(ch for ch in s if ch in _KEEP_CF or unicodedata.category(ch) != "Cf")


def cap_utf8(s: str, max_bytes: int) -> tuple[str, bool]:
    """The longest prefix of ``s`` whose UTF-8 encoding fits ``max_bytes`` (codepoint-safe; the pattern of
    km.ingest.eml's attachment-name cap) and whether it was cut. ``s`` must already be pg-safe (no lone surrogate)."""
    data = s.encode("utf-8")
    if len(data) <= max_bytes:
        return s, False
    return data[:max_bytes].decode("utf-8", errors="ignore"), True


def sanitize(raw: str, max_bytes: int = RAW_CAP_BYTES) -> tuple[str, bool]:
    """THE VALUE ORDER: Cf strip (keeping ZWNJ / ZWJ) -> pg_safe_text -> codepoint-safe cap. Returns the value and
    whether it was truncated. Safe to hand to json.dumps and to a text or jsonb parameter.

    pg_safe_text is imported here, not at module level: km.ingest.eml imports km.ingest.parse, which imports this
    package lazily for the parse stage's file-title read (a module-level import would be a cycle)."""
    from km.ingest.eml import pg_safe_text

    return cap_utf8(pg_safe_text(strip_cf(raw)), max_bytes)


def strip_subject_prefix(subject: str) -> str:
    """An e-mail subject with its reply / forward prefixes removed (the count's rule)."""
    return R_SUBJECT_PREFIX.sub("", subject)


def filename_candidate(filename: str) -> str:
    """The count's file-name candidate (extension cut, ``_ . +`` runs as a space), normalised."""
    return norm(R_FN_SEP.sub(" ", R_FN_EXT.sub("", filename or "")))
