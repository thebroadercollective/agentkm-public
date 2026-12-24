"""OI-1087 (session 143): the format-separator fold for NAME keys.

Lives beside, not inside, :mod:`km.common.fa_fold`: that module's bytes are pinned by a stamped
evaluation kit (``eval/tools/tc_fa_6_round14_run.py``), so it stays byte-identical. The sets used
here are IMPORTED from it, never copied (the E9 R-9 two-copies lesson).
"""

from __future__ import annotations

from km.common.fa_fold import ARABIC_LETTER, BIDI_MARKS, ZWNJ

__all__ = ["FORMAT_SEPARATORS", "fold_format_separators"]


#: OI-1087 (session 143): the FORMAT characters that stand where a word separator stands in a NAME.
#: The extractor writes one Persian name two ways for one passage (U+200C where its twin has a
#: space, U+200C against U+200F, a stray U+200E), so the resolver minted two entities for one
#: name. ``fold_format_separators`` maps each of these to ONE space, then collapses whitespace:
#:
#: * the bidi marks LRM / RLM / ALM (:data:`BIDI_MARKS`) in ANY script -- invisible, never part of
#:   a spelling (the one Latin twin pair on km differs by a trailing LRM alone);
#: * ZWNJ only in a string that carries an Arabic-script letter -- there it is the Persian
#:   half-space, the typographic variant of a space; elsewhere (Indic shaping) it is left alone.
#:
#: NOT folded, deliberately (split over merge, invariant 4): ZWJ U+200D (a JOINER -- the opposite
#: of a separator), ZWSP / WORD JOINER / BOM (no twin observed; canon strips them), and ZWNJ versus
#: NOTHING (``X<ZWNJ>Y`` and ``XY`` stay distinct -- that pair is :mod:`km.claims.fa_key`'s capped
#: recall arm, never a fold). NBSP and every other Python-``\s`` space are already whitespace.
#: The fold is a KEY: it is never written back into a name, an alias, a claim or a span.
FORMAT_SEPARATORS: frozenset[str] = BIDI_MARKS | frozenset({ZWNJ})


def fold_format_separators(s: str) -> str:
    """``s`` with every :data:`FORMAT_SEPARATORS` member that applies (see there) replaced by a
    space and every whitespace run collapsed to one space, stripped. PURE; no casefold."""
    if not s:
        return s
    zwnj = ZWNJ in s and any(ch in ARABIC_LETTER for ch in s)
    out = "".join(" " if (ch in BIDI_MARKS or (zwnj and ch == ZWNJ)) else ch for ch in s)
    return " ".join(out.split())
