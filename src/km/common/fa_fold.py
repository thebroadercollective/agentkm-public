"""Farsi (``fa``) fold tables and the index-mapped fold view (FA-0b; Farsi DESIGN §2.1.1, §2.2, §2.3).

One module, imported by every consumer, so the typography KEEP predicate, the locate tier, the FTS
SQL functions (generated from these constants) and the entity key can never disagree on what a
letter, a mark or a fold is (the E9 R-9 two-copies lesson).

**Nothing here touches canon.** ``fold_view`` builds a throw-away VIEW of a text plus an index map
from every view character back to the canonical offset it came from, so a match found in the view
maps back to an exact canonical slice ``canon[s:e]`` (provenance invariant 1).

The sets are computed from :mod:`unicodedata` at import time and pinned by
``UNIDATA_VERSION``: a Python upgrade that moves the Unicode tables fails the unit test instead of
silently moving the sets.

Operation order in :func:`fold_view`, per canonical character:

1. **F0** — ``F0_DELETE`` drops it; ``F0_PF`` expands a presentation form to its NFKC expansion
   (1→N; every expanded character is then itself subject to ``F0_DELETE`` / ``F0_SUBST``);
   ``F0_SUBST`` replaces Arabic yeh/kaf with the Persian letters 1:1.
2. **The delta** — the ZWNJ rule (``delete`` / ``space`` / ``keep``), then whitespace drop, then
   the digit fold to ASCII, then a per-character casefold.

Every view character produced from one canonical character maps to that character's offset, so a
1→N expansion (a ligature, or a casefold such as ß → ss) is N view characters sharing one offset.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

__all__ = [
    "ARABIC_BLOCKS",
    "ARABIC_INDIC_DIGITS",
    "ARABIC_LETTER",
    "ARABIC_MN",
    "ASCII_DIGITS",
    "BIDI_CONTROLS",
    "BIDI_MARKS",
    "DELTA_FTS_SOLID",
    "DELTA_FTS_SPLIT",
    "DELTA_KEY",
    "DELTA_LOCATE",
    "DIGIT_TO_ASCII",
    "Delta",
    "F0_DELETE",
    "F0_PF",
    "F0_SUBST",
    "F0_TABLE",
    "PERSIAN_DIGITS",
    "QUOTE_ONLY_ZERO_WIDTH",
    "SKIPPABLE",
    "UNIDATA_VERSION",
    "ZWNJ",
    "ZwnjRule",
    "f0_char",
    "fold_view",
    "view_range_respects_glyphs",
]

#: The ``unicodedata.unidata_version`` the sets below were measured under (974 letters, 105 marks,
#: 731 changing presentation forms). Asserted equal to the running interpreter's by the unit test.
UNIDATA_VERSION = "15.0.0"

ZWNJ = "‌"

#: Inclusive code-point ranges of the Arabic script blocks (DESIGN §2.1.1). Arabic Extended-B
#: (U+0870–089F) is deliberately ABSENT: it is outside the ruled block list and carries no Persian
#: orthography (FA-0b review r1 finding 4c; DESIGN §2.2 Rev 0.7).
ARABIC_BLOCKS: tuple[tuple[int, int], ...] = (
    (0x0600, 0x06FF),  # Arabic
    (0x0750, 0x077F),  # Arabic Supplement
    (0x08A0, 0x08FF),  # Arabic Extended-A
    (0xFB50, 0xFDFF),  # Arabic Presentation Forms-A
    (0xFE70, 0xFEFF),  # Arabic Presentation Forms-B
)

_PRESENTATION_BLOCKS: tuple[tuple[int, int], ...] = ((0xFB50, 0xFDFF), (0xFE70, 0xFEFF))


def _block_chars(blocks: tuple[tuple[int, int], ...]) -> list[str]:
    return [chr(cp) for lo, hi in blocks for cp in range(lo, hi + 1)]


#: Every code point in ``ARABIC_BLOCKS`` whose general category starts with ``L`` (tatweel U+0640
#: is ``Lm`` and so counts; U+06D5 and the presentation forms count).
ARABIC_LETTER: frozenset[str] = frozenset(
    c for c in _block_chars(ARABIC_BLOCKS) if unicodedata.category(c).startswith("L")
)

#: Every code point in ``ARABIC_BLOCKS`` with category ``Mn`` (harakat U+064B–0652, U+0670, …).
#: The SAME set is ``F0_DELETE``'s mark part, so KEEP and the views never disagree on a mark.
ARABIC_MN: frozenset[str] = frozenset(
    c for c in _block_chars(ARABIC_BLOCKS) if unicodedata.category(c) == "Mn"
)

#: The typography strip set (ZWSP, ZWNJ, ZWJ, WORD JOINER, BOM) — mirrors ``_STRIP_CHARS`` in
#: ``km.ingest.typography`` as of the fork; KEEP skips over these when looking for a neighbour.
_STRIP_SET: frozenset[str] = frozenset({"​", "‌", "‍", "⁠", "﻿"})

#: What the KEEP predicate skips when looking for the nearest neighbour of a ZWNJ (DESIGN §2.1.1).
SKIPPABLE: frozenset[str] = ARABIC_MN | _STRIP_SET | frozenset({"­"})

#: Directional marks LRM / RLM and U+061C ARABIC LETTER MARK (the Arabic RLM, common in HTML) —
#: kept in canon under both bidi rules, handled by every consumer (DESIGN §2.1.7).
BIDI_MARKS: frozenset[str] = frozenset({"\u200e", "\u200f", "\u061c"})

#: Embeddings / overrides (U+202A–202E) and isolates (U+2066–2069) (DESIGN §2.1.7 Rule S/K).
BIDI_CONTROLS: frozenset[str] = frozenset(
    {chr(c) for c in range(0x202A, 0x202F)} | {chr(c) for c in range(0x2066, 0x206A)}
)

#: ZWSP, ZWJ, WORD JOINER: canon never carries them (typography strips them), but a model quote or a
#: query can, so every view deletes them for symmetry (DESIGN §2.2 Rev 0.7). ZWNJ and BOM are not
#: here: ZWNJ is a per-delta decision, and BOM is stripped from canon and has no view role.
QUOTE_ONLY_ZERO_WIDTH: frozenset[str] = frozenset({"\u200b", "\u200d", "\u2060"})

ASCII_DIGITS = "0123456789"
ARABIC_INDIC_DIGITS = "".join(chr(c) for c in range(0x0660, 0x066A))
PERSIAN_DIGITS = "".join(chr(c) for c in range(0x06F0, 0x06FA))

#: Arabic-Indic and Persian digits → ASCII (the one digit class of the views).
DIGIT_TO_ASCII: Mapping[str, str] = MappingProxyType(
    {d: str(i) for i, d in enumerate(ARABIC_INDIC_DIGITS)}
    | {d: str(i) for i, d in enumerate(PERSIAN_DIGITS)}
)

#: F0 1:1 letter substitutions: Arabic yeh → Persian yeh, Arabic kaf → keheh. ى U+0649 → ی and
#: ە U+06D5 → ه are deliberately ABSENT until the C2 corpus and the minimal-pair trap set measure
#: them (DESIGN §2.2: in Arabic ى and ي are distinct letters).
F0_SUBST: Mapping[str, str] = MappingProxyType({"ي": "ی", "ك": "ک"})

#: F0 deletions: tatweel, every Arabic Mn mark, the bidi marks, the bidi controls and the
#: quote-only zero-width characters. ZWNJ is NOT here: what happens to it is each delta's decision.
F0_DELETE: frozenset[str] = (
    frozenset({"ـ"}) | ARABIC_MN | BIDI_MARKS | BIDI_CONTROLS | QUOTE_ONLY_ZERO_WIDTH
)


def _pf_expansion(ch: str) -> str:
    nfkc = unicodedata.normalize("NFKC", ch)
    # The isolated harakat forms (U+FE70…FE7E, U+FC5E…FC63) decompose to U+0020 + mark(s); the
    # space is a rendering carrier, not a word separator, so it is dropped from the expansion.
    if nfkc.startswith(" ") and len(nfkc) >= 2 and all(c in ARABIC_MN for c in nfkc[1:]):
        return nfkc[1:]
    return nfkc


#: F0 presentation-form fold: each changing presentation form → its NFKC expansion (1→N; views
#: only, canon keeps the glyph verbatim; DESIGN §2.1.2).
F0_PF: Mapping[str, str] = MappingProxyType(
    {
        c: _pf_expansion(c)
        for c in _block_chars(_PRESENTATION_BLOCKS)
        if unicodedata.normalize("NFKC", c) != c
    }
)

ZwnjRule = Literal["delete", "space", "keep"]
_ZWNJ_RULES: frozenset[str] = frozenset({"delete", "space", "keep"})


@dataclass(frozen=True)
class Delta:
    """A per-consumer delta applied after F0 (DESIGN §2.2 table)."""

    zwnj: ZwnjRule
    drop_whitespace: bool
    digit_fold: bool
    casefold: bool

    def __post_init__(self) -> None:
        if self.zwnj not in _ZWNJ_RULES:
            raise ValueError(f"zwnj must be one of {sorted(_ZWNJ_RULES)}, got {self.zwnj!r}")
        if self.zwnj == "space" and self.drop_whitespace:
            # ZWNJ -> U+0020 would then be deleted by the whitespace drop: a contradictory delta.
            raise ValueError("zwnj='space' contradicts drop_whitespace=True (use zwnj='delete')")


#: The ``_persian_fold_view`` locate tier: ZWNJ AND whitespace deleted, digits folded.
DELTA_LOCATE = Delta(zwnj="delete", drop_whitespace=True, digit_fold=True, casefold=False)
#: ``km.fa_fold`` (FTS split form): ZWNJ → U+0020, digits folded.
DELTA_FTS_SPLIT = Delta(zwnj="space", drop_whitespace=False, digit_fold=True, casefold=False)
#: ``km.fa_fold_solid`` (FTS solid form): ZWNJ deleted, digits folded.
DELTA_FTS_SOLID = Delta(zwnj="delete", drop_whitespace=False, digit_fold=True, casefold=False)
#: ``fa_key`` (entity blocking / exact keys only): ZWNJ deleted, casefold, digits untouched.
DELTA_KEY = Delta(zwnj="delete", drop_whitespace=False, digit_fold=False, casefold=True)


def _f0(ch: str) -> str:
    """F0 on one canonical character → 0..N characters (deletion, 1:1 substitution, 1→N)."""
    if ch in F0_DELETE:
        return ""
    expansion = F0_PF.get(ch)
    if expansion is not None:
        return "".join("" if c in F0_DELETE else F0_SUBST.get(c, c) for c in expansion)
    return F0_SUBST.get(ch, ch)


#: The composed F0 per canonical character (DELETE / SUBST / PF expansion incl. the carrier-space
#: rule) for every character F0 changes; any other character is F0-identity. This is the table the
#: L-SQL generator emits into ``km.fa_fold`` — never re-derive the composition elsewhere.
F0_TABLE: Mapping[str, str] = MappingProxyType(
    {c: _f0(c) for c in sorted(F0_DELETE | set(F0_SUBST) | set(F0_PF))}
)


def f0_char(ch: str) -> str:
    """F0 on one canonical character (public alias of the composition behind ``F0_TABLE``)."""
    return _f0(ch)


def _delta(ch: str, delta: Delta) -> str:
    """The delta on one post-F0 character → 0..N characters."""
    if ch == ZWNJ:
        if delta.zwnj == "delete":
            return ""
        if delta.zwnj == "space":
            ch = " "
    if delta.drop_whitespace and ch.isspace():
        return ""
    if delta.digit_fold:
        ch = DIGIT_TO_ASCII.get(ch, ch)
    if delta.casefold:
        return ch.casefold()
    return ch


def fold_view(text: str, delta: Delta) -> tuple[str, list[int]]:
    """Return ``(view, index_map)``: F0 then ``delta`` applied to ``text``.

    ``index_map[i]`` is the canonical offset in ``text`` of view character ``i``. All view
    characters produced by one canonical character share its offset, so the map is
    non-decreasing and a view range always maps back to a contiguous canonical slice.
    """
    out: list[str] = []
    imap: list[int] = []
    for offset, ch in enumerate(text):
        for f in _f0(ch):
            produced = _delta(f, delta)
            out.append(produced)
            imap.extend([offset] * len(produced))
    return "".join(out), imap


def view_range_respects_glyphs(index_map: list[int], start: int, end: int) -> bool:
    """True iff the view range ``[start, end)`` does not cut one canonical character's expansion.

    A match must start on the FIRST view character of a canonical character and end one past its
    LAST (a quote cannot contain half a ligature; DESIGN §2.1.2). Raises ``ValueError`` on an
    empty, inverted or out-of-range range.
    """
    if not 0 <= start < end <= len(index_map):
        raise ValueError(f"invalid view range [{start}, {end}) for a view of {len(index_map)}")
    if start > 0 and index_map[start - 1] == index_map[start]:
        return False
    if end < len(index_map) and index_map[end] == index_map[end - 1]:
        return False
    return True
