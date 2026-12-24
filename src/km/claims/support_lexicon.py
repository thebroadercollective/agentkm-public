"""support-v2.13 (OI-1255; controller D-2428; REVIEW-OI1255-1256-r0 sections 3 and 4.3): the NEGATION LEXICON that may
satisfy a NEGATING fact's polarity on a unit where the cue reader (:func:`km.claims.support.read_cues`) reads no cue.

SATISFY-ONLY. A lexicon hit is read for exactly one question: does the unit that holds a negating fact's value negate?
It never counts against an affirming fact, never lowers any verdict and is never read where the cue reader decides alone
(the chunk-wide boolean read, ``km.claims.support._no_value``). Its only failure is a wrong negating fact stored, so each
tier ships only on the evidence its kind needs:

  G  GRAMMATICAL negators the cue reader lacks for a chunk label: es has no cue table at all; en / ru lack the negative
     pronouns; zh the prohibitive. Whole forms, one left-bounded ru stem, one Han character. The same evidence class as
     owner ruling R-147-15's cue tables (a zero-model both-ways replay and a Fable list review, no precision read; D-2428).
     The review's two notes are folded: zh 毋 is left out (it negates inside affirming idioms, 毋庸置疑; it brought back no
     fact on the stores), and a hit that is only a word of the fact's ENTITY (« Ni », nickel, read as es « ni ») is not
     admitted (``km.claims.support.lexical_negation``).
  L  LEXICAL negations (a negative verb, adjective or noun: « lacks », « 禁止 »): the CODE only. Its tables ship EMPTY,
     so support-v2.13 reads no L word. A hit is admitted only as the fact's OWN VALUE wording (the review's arm GX: it
     starts inside a value anchor on the unit, or it is one whole token of the folded value). The L tables go on later as
     their own rule minor after the owner's decision (D-2428), never as a lever: no km.toml key, no switch; a table edit
     moves :data:`NEGLEX_SHA8`, so the stamp.

WHICH LEXICON: the chunk's own LANGUAGE LABEL (:func:`lexicon_languages`), carried by the support view
(``km.claims.support.build_view``'s ``lexicon_label``): en / es / pt / ru / fa / zh their own, ``mixed`` the union of the
six, every other label none. The fold rules cannot choose it (en / es / ru / zh / mixed all read ``DEFAULT_RULES``). A
sibling in the retry is read with ITS OWN label's lexicon, whatever rules the retry reads it under.

MATCHING, on the view's FOLDED text (the default fold: NFKC + casefold; an fa view: the fa fold): whole ``\\w+`` tokens; a
stem matches a token that starts with it and with none of its closed exclusions (never an open prefix rule); an L bigram
matches two consecutive tokens (fa: the half-space folds to a space); a Han entry matches as a substring (Chinese is
unsegmented, as ``NEG_HAN``). The tables and these rules are hashed into :data:`NEGLEX_SHA8`.

Pure and deterministic: no DB, no model, no clock, no set-order dependence.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from km.claims.support_folds import _sha8

#: The six lexicon languages, in a fixed order; a ``mixed`` chunk reads all six.
LEXICON_LANGUAGES: tuple[str, ...] = ("en", "es", "pt", "ru", "fa", "zh")
MIXED_LABEL = "mixed"

# ------------------------------------------------------------------------------------------------ G: grammatical
#: Whole forms. pt / fa / zh have none: the pt table (R-147-15) and the default reader already read every pt grammatical
#: negator, the fa table (R-142-77) the Persian ones; zh's one entry is Han (:data:`G_HAN`).
G_WHOLE: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "en": frozenset({"nothing", "nobody", "nowhere", "noone"}),
        "es": frozenset(
            {
                "ningún",
                "ningun",
                "ninguno",
                "ninguna",
                "ningunos",
                "ningunas",
                "nada",
                "nadie",
                "jamás",
                "jamas",
                "tampoco",
                "ni",
            }
        ),
        "ru": frozenset(
            {
                "нельзя",
                "никто",
                "никого",
                "никому",
                "никем",
                "ничего",
                "ничто",
                "ничем",
                "ничему",
                "нигде",
                "никуда",
                "нисколько",
                "отнюдь",
                "ниоткуда",
            }
        ),
    }
)
#: Left-bounded stems (a token that STARTS with the stem): ru « никак- » (никак, никакой, никакого ...).
G_STEMS: Mapping[str, tuple[str, ...]] = MappingProxyType({"ru": ("никак",)})
#: Han entries (substrings), read for a chunk whose lexicon includes zh. 毋 left out (REVIEW-OI1255-1256-r0 section 3).
G_HAN: frozenset[str] = frozenset({"勿"})

# ---------------------------------------------------------------------------------------------------- L: lexical
#: EMPTY in support-v2.13 (D-2428): the code reads these tables, which hold nothing. Whole forms by language.
L_WHOLE: Mapping[str, frozenset[str]] = MappingProxyType({})
#: (stem, its closed excluded prefixes) by language: a token that starts with the stem and with none of the exclusions.
L_STEMS: Mapping[str, tuple[tuple[str, tuple[str, ...]], ...]] = MappingProxyType({})
#: Two consecutive tokens by language (fa: « غیر‌ممکن » reads as two tokens once the half-space folds to a space).
L_BIGRAMS: Mapping[str, frozenset[tuple[str, str]]] = MappingProxyType({})
#: Han entries (substrings), read for a chunk whose lexicon includes zh.
L_HAN: frozenset[str] = frozenset()

#: The matching and admission rules in words (hashed with the tables).
RULES_TEXT: Mapping[str, str] = MappingProxyType(
    {
        "match": (
            "folded view text; whole \\w+ tokens; a stem matches a token starting with it and with none of its "
            "exclusions; a bigram two consecutive tokens; a Han entry a substring; one hit per (start, end, tier)"
        ),
        "read": (
            "only for a fact the validator reads as negating, only on a unit where read_cues reads no cue, never on "
            "the chunk-wide boolean read; satisfy-only, never against an affirming fact"
        ),
        "admit_g": "every G hit but one that is only a word of the entity (not of the value or the attribute)",
        "admit_l": (
            "an L hit only as the fact's own value: it starts inside a value anchor on the unit, or it is one whole "
            "token of the folded value (a Han hit: a substring of it); a bigram by position only"
        ),
        "anchor": "the first admitted hit in text order is the cue anchor; the record names it (polarity_by)",
        "label": "the chunk's own language label; mixed = the six; any other label none",
    }
)


def tables_sha8() -> str:
    """The sha8 of the tables as they stand and of :data:`RULES_TEXT` (:data:`NEGLEX_SHA8` is its value at import)."""
    return _sha8(
        {
            "g_whole": {k: sorted(v) for k, v in G_WHOLE.items()},
            "g_stems": {k: list(v) for k, v in G_STEMS.items()},
            "g_han": sorted(G_HAN),
            "l_whole": {k: sorted(v) for k, v in L_WHOLE.items()},
            "l_stems": {k: [[s, list(x)] for s, x in v] for k, v in L_STEMS.items()},
            "l_bigrams": {k: sorted([list(p) for p in v]) for k, v in L_BIGRAMS.items()},
            "l_han": sorted(L_HAN),
            "rules": dict(RULES_TEXT),
        }
    )


NEGLEX_SHA8: str = tables_sha8()

_TOK = re.compile(r"\w+")


@dataclass(frozen=True)
class LexHit:
    """One lexicon hit on a folded text: ``[s, e)``, its tier (``G`` / ``L``) and its entry id (``<lang>:<entry>``, a
    stem written with a trailing ``-``, a bigram as its two tokens)."""

    s: int
    e: int
    tier: str
    entry: str

    @property
    def by(self) -> str:
        """The record's ``polarity_by`` value: ``<tier>:<lang>:<entry>``."""
        return f"{self.tier}:{self.entry}"


def lexicon_languages(label: object) -> tuple[str, ...]:
    """The lexicon languages a chunk LABEL reads: its own for the six, all six for ``mixed``, none for any other."""
    if isinstance(label, str) and label in LEXICON_LANGUAGES:
        return (label,)
    if label == MIXED_LABEL:
        return LEXICON_LANGUAGES
    return ()


def _stem(tok: str, stems: tuple[tuple[str, tuple[str, ...]], ...]) -> str | None:
    for st, excluded in stems:
        if tok.startswith(st) and not any(tok.startswith(x) for x in excluded):
            return st
    return None


def hits(folded: str, langs: tuple[str, ...]) -> list[LexHit]:
    """Every lexicon hit in ``folded`` for the lexicon languages ``langs``, in text order (``(s, e, tier, entry)``; one
    hit per ``(s, e, tier)``, the first entry in that order)."""
    out: list[tuple[int, int, str, str]] = []
    if not langs:
        return []
    toks = [(m.start(), m.end(), m.group(0)) for m in _TOK.finditer(folded)]
    for i, (s, e, t) in enumerate(toks):
        for lg in langs:
            if t in G_WHOLE.get(lg, ()):
                out.append((s, e, "G", f"{lg}:{t}"))
            else:
                st = _stem(t, tuple((x, ()) for x in G_STEMS.get(lg, ())))
                if st:
                    out.append((s, e, "G", f"{lg}:{st}-"))
            if t in L_WHOLE.get(lg, ()):
                out.append((s, e, "L", f"{lg}:{t}"))
            else:
                st = _stem(t, L_STEMS.get(lg, ()))
                if st:
                    out.append((s, e, "L", f"{lg}:{st}-"))
                elif i + 1 < len(toks) and (t, toks[i + 1][2]) in L_BIGRAMS.get(lg, ()):
                    out.append((s, toks[i + 1][1], "L", f"{lg}:{t} {toks[i + 1][2]}"))
    if "zh" in langs:
        for tier, words in (("G", G_HAN), ("L", L_HAN)):
            for w in sorted(words):
                for m in re.finditer(re.escape(w), folded):
                    out.append((m.start(), m.end(), tier, f"zh:{w}"))
    seen: set[tuple[int, int, str]] = set()
    res: list[LexHit] = []
    for s, e, tier, entry in sorted(out):
        if (s, e, tier) not in seen:
            seen.add((s, e, tier))
            res.append(LexHit(s, e, tier, entry))
    return res
