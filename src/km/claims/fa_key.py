"""Farsi entity keys (FA-B4, L-ENT, session 141b; Farsi DESIGN §2.5).

``fa_key(surface)`` = F0 + :data:`km.common.fa_fold.DELTA_KEY`: tatweel, every Arabic Mn mark,
the bidi marks/controls and the quote-only zero-width characters dropped; Arabic yeh/kaf → the
Persian letters; presentation forms → their NFKC letters; ZWNJ deleted (so «علی‌رضا» ≡ «علیرضا»);
casefold. Digits are NOT folded. The tables are IMPORTED from the shared fold module, never
copied (the E9 R-9 two-copies lesson), so the locate tier, the FTS functions and this key can
never disagree on what a letter or a mark is.

**Where the key is used, and where it is not (DESIGN §2.5, r1 findings 3 and 12):**

* it is stored ONLY in ``km.entity_aliases.alias_key_fa`` (migration 0070) for an alias whose
  claim language is ``fa`` AND that carries an Arabic letter — :func:`alias_key_fa` is that
  gate. An ``ar``/``ur``/``ps`` surface keeps today's casefold behaviour exactly;
* it is read ONLY by the ``fa_key`` blocking arm (:data:`km.claims.blocking.FA_KEY_VIA`), whose
  hits are capped below ``accept_band`` UNCONDITIONALLY — an exact match on the folded key that
  unifies two DIFFERENT verbatim surfaces reaches the LLM disambiguator, never an auto-merge;
* it is NEVER a canonical name, an alias text, a plan key (``resolve._surface_key`` stays
  ``casefold``), an AC-5 dedup key (``entity_dedup.existing_provisional_mint`` matches verbatim
  first and then only a FORMAT VARIANT, ``entity_lint.mint_twin_key`` — never ``fa_key``'s
  ZWNJ deletion, OI-1087) or a
  trigram SCORING surface (``pg_trgm`` keeps scoring verbatim aliases: an exact-surface trigram is
  1.0, "above ANY band", so a folded alias inside scoring would be an auto-merge channel).

Split over merge: F0 unifies only spellings of the same Persian word. ى U+0649 and ە U+06D5 stay
out of F0, no suffix is ever stripped, and the harakat-only minimal pairs that F0 DOES collapse
(عَلِمَ / عُلِّمَ) are exactly why the arm is capped (``tests/unit/claims/test_fa_entity_keys.py``).
"""

from __future__ import annotations

import re

from km.common import fa_fold

__all__ = [
    "ARABIC_LETTER_CLASS",
    "ARABIC_LETTER_RE",
    "FA_LANGUAGE",
    "alias_key_fa",
    "fa_alias_columns",
    "fa_key",
    "has_arabic_letter",
]

FA_LANGUAGE = "fa"


def _ranges(chars: frozenset[str]) -> list[tuple[int, int]]:
    cps = sorted(ord(c) for c in chars)
    out: list[tuple[int, int]] = []
    for cp in cps:
        if out and cp == out[-1][1] + 1:
            out[-1] = (out[-1][0], cp)
        else:
            out.append((cp, cp))
    return out


def _class_body(chars: frozenset[str]) -> str:
    parts = []
    for lo, hi in _ranges(chars):
        parts.append(chr(lo) if lo == hi else f"{chr(lo)}-{chr(hi)}")
    return "".join(parts)


#: The body of a regex bracket class (LITERAL characters and ranges, no escapes) matching exactly
#: :data:`km.common.fa_fold.ARABIC_LETTER`. Literal characters, so ONE string serves both Python
#: ``re`` and the Postgres ARE engine (a UTF8 database): every Arabic-script test in the claim
#: plane — blocking's ANN script flag, the twin sweep, the attribute-name tokeniser — is
#: generated from it, never hand-spelled.
ARABIC_LETTER_CLASS: str = _class_body(fa_fold.ARABIC_LETTER)

ARABIC_LETTER_RE = re.compile(f"[{ARABIC_LETTER_CLASS}]")


def has_arabic_letter(s: str | None) -> bool:
    """True if ANY character of ``s`` is an Arabic-script letter (digits/punctuation are not)."""
    return bool(s) and ARABIC_LETTER_RE.search(s or "") is not None


def fa_key(surface: str) -> str:
    """F0 + ``DELTA_KEY`` over ``surface`` (no language gate — see :func:`alias_key_fa`)."""
    return fa_fold.fold_view(surface, fa_fold.DELTA_KEY)[0]


def alias_key_fa(surface: str | None, language: str | None) -> str | None:
    """The ``alias_key_fa`` column value: :func:`fa_key` for an ``fa`` surface carrying an
    Arabic letter, else ``None`` (the column stays NULL and the arm cannot see the alias).

    Whitespace is collapsed so a key never differs from another on a run of spaces alone (the
    alias itself is already cleaned at the plan entry; this only makes the key robust to a
    writer that did not clean)."""
    if language != FA_LANGUAGE or not surface or not has_arabic_letter(surface):
        return None
    key = " ".join(fa_key(surface).split())
    return key or None


def fa_alias_columns(surface: str | None, language: str | None) -> dict[str, str | None]:
    """The two migration-0070 column values for an alias row — ``{"key_fa", "translit_fa"}``.

    BOTH are gated on ``language == "fa"`` and an Arabic letter in the surface: an ``ar``/``ur``/
    ``ps`` alias is not romanised with the Persian table and gets no folded key, so its blocking
    is exactly today's. Every RECOMPUTING writer of ``km.entity_aliases`` calls this; a CARRYING
    writer (a merge, a split move) copies the stored values verbatim instead."""
    key = alias_key_fa(surface, language)
    if key is None:
        return {"key_fa": None, "translit_fa": None}
    from km.claims.translit import fa_romanize

    return {"key_fa": key, "translit_fa": fa_romanize(surface or "")}
