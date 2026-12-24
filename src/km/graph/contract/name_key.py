"""THE NAME KEY (DESIGN-KG r1.5 1.5.1 J-K; PLAN-K3 r0 PC-2: the function sits in L1's contract, not in L2's package).

A key join (J-K) is "the same NAME KEY in the same language, from different documents", decided by code in resolve.
The key unifies the WRITING class I-1 only: what two spellings of one name differ by when nothing about the name
differs. Stemming, transliteration and type-word stripping are NOT here: they are candidates (G-LOOSE, G-STEM,
G-TRANSLIT ...), decided by the link stage, never a join (INV.04: split over merge).

THE RECIPE, in order (every step reuses an existing fold of the codebase where one exists, REV.01):

1. :func:`km.claims.entity_lint.clean_mint_surface` — the surface every mint site keys on today: Python-``\\s``
   whitespace runs (the C1 control U+0085 and NBSP among them) collapsed to one space and stripped, then the OI-426
   closed trailing-set trim (which never reduces a surface to one alphanumeric);
2. :func:`km.common.format_fold.fold_format_separators` — the OI-1087 format-separator fold: bidi marks (LRM, RLM,
   ALM) in any script and the Persian half-space ZWNJ (in a string with an Arabic-script letter) become a space.
   ZWJ, ZWSP, WORD JOINER and BOM are NOT folded there; this recipe drops the three that carry no spacing (ZWSP,
   WORD JOINER, BOM) and the SOFT HYPHEN, all invisible, and keeps ZWJ (a joiner shapes script, it is no separator);
3. NFKC, then case-folding, then NFKC again (the Unicode caseless-matching closure: full-width forms, ligatures,
   compatibility spaces and the like fold to one form);
4. the QUOTE variants (the typographic single and double quotes, guillemets, low-9 and reversed forms, the
   modifier-letter apostrophe and the grave / acute accents used as quotes) become ``'``; the DASH and HYPHEN
   variants (U+2010 .. U+2015, minus U+2212, the small and full-width hyphen-minus, the two-em / three-em dashes)
   become ``-``; whitespace runs collapse again, and spaces around a ``-`` are removed (``a - b`` = ``a-b``);
5. EDGE PUNCTUATION from a CLOSED set is removed: leading quotes and leading dash / bullet characters; trailing
   quotes and trailing ``. , ; : ! ? …``; and one pair of brackets or quotes that encloses the whole key. The set is
   closed on purpose: ``C#``, ``.NET``, ``C++``, ``F#`` keep their marks (an open "strip every punctuation" rule
   would join ``C#`` with ``C``). A step that would leave at most ONE alphanumeric character is not taken (the
   ``short_residual`` rule of clean_mint_surface).

PURE: no I/O, no lever, no model. Deterministic across processes (no hash seed, no locale). The same surface always
gives the same key on any copy of the store (DESIGN-KG 1.11). Pinned by tests/unit/graph/contract/test_name_key.py
(a table of irrelevant differences that must join and of relevant ones that must not, C1 / whitespace codepoints
included: EVAL.03's audit).
"""

from __future__ import annotations

import unicodedata

from km.claims.entity_lint import clean_mint_surface
from km.common.format_fold import fold_format_separators

__all__ = ["DASH_CHARS", "DROPPED_INVISIBLES", "QUOTE_CHARS", "name_key"]

#: Invisible format characters that carry no spacing and no shaping: dropped (step 2).
DROPPED_INVISIBLES: frozenset[str] = frozenset({"​", "⁠", "﻿", "­"})

#: Quote variants unified to ``'`` (step 4). Primes (U+2032 ..) are NOT quotes (5′, 5″) and are not here.
QUOTE_CHARS: frozenset[str] = frozenset(
    {
        '"',
        "'",
        "`",
        "´",  # acute accent used as an apostrophe
        "ʼ",  # modifier letter apostrophe
        "‘",
        "’",
        "‚",
        "‛",
        "“",
        "”",
        "„",
        "‟",
        "«",
        "»",
        "‹",
        "›",
        "「",
        "」",
        "『",
        "』",
        "＂",
        "＇",
    }
)

#: Dash and hyphen variants unified to ``-`` (step 4).
DASH_CHARS: frozenset[str] = frozenset(
    {
        "-",
        "‐",
        "‑",
        "‒",
        "–",
        "—",
        "―",
        "−",
        "⸺",
        "⸻",
        "﹘",
        "﹣",
        "－",
    }
)

_UNIFY = {ord(c): "'" for c in QUOTE_CHARS} | {ord(c): "-" for c in DASH_CHARS}
_LEAD_STRIP = frozenset({"'", "-", "•", "·", "‣", "⁃", "*"})
_TRAIL_STRIP = frozenset({"'", ".", ",", ";", ":", "!", "?", "…", "。", "，", "：", "；"})
_ENCLOSING = {"(": ")", "[": "]", "{": "}", "'": "'", "（": "）", "【": "】"}


def _alnum(s: str) -> int:
    return sum(1 for ch in s if ch.isalnum())


def _collapse(s: str) -> str:
    return " ".join(s.split())


def _trim_edges(s: str) -> str:
    """Step 5: remove closed-set edge punctuation and one enclosing pair, never to <= 1 alphanumeric."""
    changed = True
    while changed and s:
        changed = False
        if s[0] in _LEAD_STRIP:
            cand = s[1:].lstrip()
            if _alnum(cand) >= 2:
                s, changed = cand, True
                continue
        if s and s[-1] in _TRAIL_STRIP:
            cand = s[:-1].rstrip()
            if _alnum(cand) >= 2:
                s, changed = cand, True
                continue
        if len(s) >= 2 and _ENCLOSING.get(s[0]) == s[-1]:
            inner = s[1:-1].strip()
            opener, closer = s[0], s[-1]
            # only a pair that ENCLOSES the whole key: no unmatched closer inside ("(a) (b)" stays)
            depth, ok = 0, True
            if opener != closer:
                for ch in inner:
                    if ch == opener:
                        depth += 1
                    elif ch == closer:
                        depth -= 1
                        if depth < 0:
                            ok = False
                            break
                ok = ok and depth == 0
            if ok and _alnum(inner) >= 2:
                s, changed = inner, True
    return s


def name_key(surface: str) -> str:
    """The J-K name key of ``surface`` (see the module docstring). ``''`` only for an empty or whitespace-only
    surface."""
    s = clean_mint_surface(surface)
    s = fold_format_separators(s)
    s = "".join(ch for ch in s if ch not in DROPPED_INVISIBLES)
    s = unicodedata.normalize("NFKC", s)
    s = unicodedata.normalize("NFKC", s.casefold())
    s = s.translate(_UNIFY)
    s = _collapse(s)
    s = s.replace(" - ", "-").replace(" -", "-").replace("- ", "-")
    return _trim_edges(s)
