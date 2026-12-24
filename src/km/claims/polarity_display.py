"""N2 (s147-n2; REVIEW-V213-code section 4, F1-F5): how a stored fact's VALUE is SHOWN, with its polarity (PURE).

THE DEFECT. A fact stored with ``polarity = 'negates'`` was shown as its bare value: the projections that render a value
(pages, the overview model's input, tension poles, claim-table rows, the review API) read ``value_raw`` and never
``polarity``. Two causes leave a negating fact's value bare:
  - R1, the write-time strip (:mod:`km.claims.polarity_norm`, ``[claims].write_time_polarity_normalize``), removes ONE
    leading negation token from the stored ``value_raw`` ("not supported" -> "supported") and keeps the extractor's own
    string in ``km.claims.value_raw_extractor``;
  - the negation was never in the value ("does not exceed 5 mm": value "5 mm").

THE RULE (display only: the store is never touched; ``value_raw`` feeds identity keys and ``norm_key`` carries the
polarity). For a negating fact, in this order:
  1. R1 stripped the value (``value_raw_extractor`` is set and differs) -> the extractor's own string, VERBATIM (source
     language, ING.22): the source's words are right whatever stands beside them. It is read before the attribute (until
     D-2597 it was not: "caracteres no-ASCII" beside the stripped "uses ..." told the reader to use them, the source says
     not to) and before the stored value ("not without X" -> "without X" would show inverted);
  2. the ATTRIBUTE the surface shows beside the value already states the negation -> the stored value, unchanged;
  3. the stored value already states the negation (a cue of the validator's reader, an R1 token) -> unchanged
     (``eff_polarity``'s double-encoded class: "not open" with ``negates`` reads "not open");
  4. otherwise -> the stored value, verbatim, followed by a NOTE in the reader's language ("5 mm — negative statement,
     see source"). Until D-2597 a "not" was put before the value: on km it turned "prohibited" into "not prohibited".
An affirming fact is shown exactly as stored: every affirming line stays byte-identical.

"STATES THE NEGATION" is the validator's own reader, never a copy: the negation cues of
:func:`km.claims.support.read_cues` on the value folded by its language's rules, and the R1 tokens
(:func:`km.claims.scope_vote.has_neg_token`). That is the split REVIEW-V213-code section 4 sized N2 by (its
``s_cue`` / ``s_tok``), so the replay census can show this module changes the bare class and nothing else. The v2.13
lexicon (``km.claims.support_lexicon``, OI-1255) is read too (its grammatical G tier; the review's ``s_lex``),
so a G-only value ("nothing", "ninguno") is never marked twice.

A bare FALSE-class truth token (``support._FALSE_TOKENS``: "false", "no", "нет", "ложь", "否", "falso") IS read as a
stated negation and shown as stored (REVIEW-N2 ruling (c)): on the replay's 13 + 105 such records the cited line carries
the negative answer itself (the double-encoded form), so "not false" would invert them; one rule for every token.

F3. The two poles of a polarity tension never render the same: :func:`pole_texts` forces the marker onto a negating
pole whose shown text equals an affirming pole's (compared after the whitespace collapse the renderers apply and a
casefold, so an NBSP, a line break or a capital cannot hide the collision). The conflict engine mints "equal value,
opposite polarity" as a conflict (``contradict``'s polarity rule), so a negating pole whose value already reads negated
("the valve is not open" against an affirming "the valve is not open") shows the engine's literal reading, marked.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from km.claims import support_lexicon
from km.claims.scope_vote import has_neg_token
from km.claims.support import _FALSE_TOKENS, _alnum, read_cues
from km.claims.support_folds import fold, rules_for_language, script_boundary_reading

__all__ = [
    "MARKER_FALLBACK",
    "MARKER_SEPARATOR",
    "NEGATES",
    "NEGATION_MARKERS",
    "Shown",
    "collapse",
    "display",
    "marker_for",
    "pole_texts",
    "render",
    "shown",
    "states_negation",
]

#: The stored polarity of a negating fact (``km.claims.polarity``; anything else reads affirming, as the validator does).
NEGATES = "negates"

#: The note shown AFTER a negating fact's value when nothing on the line reads negated, by the language of the surface
#: that shows it (a page: its language; a pole, an API row: the fact's own). IT NEVER NEGATES THE VALUE (D-2597): a
#: negating fact's value often carries the negative sense in a word no cue list knows ("prohibited", "immutable", "less
#: than 1 degree", "disable"), and a "not" before it states the opposite of the source. The note says what is known, that
#: the source makes a negative statement, and sends the reader to it.
NEGATION_MARKERS: Mapping[str, str] = MappingProxyType(
    {
        "en": "negative statement, see source",
        "ru": "отрицательное утверждение, смотрите источник",
        "zh": "否定性陈述，见来源",  # NEEDS NATIVE CHECK (zh)
        # NEEDS NATIVE CHECK (fa)
        "fa": "گزاره منفی، منبع را ببینید",
        "es": "afirmación negativa, ver la fuente",
        "pt": "afirmação negativa, ver a fonte",
        "de": "verneinende Aussage, siehe Quelle",
    }
)
MARKER_FALLBACK = NEGATION_MARKERS["en"]
#: Between the verbatim value and the note.
MARKER_SEPARATOR = " \u2014 "


def marker_for(language: object) -> str:
    """The note of ``language``; English for any other label (``mixed``, ``und``, a missing one)."""
    return (
        NEGATION_MARKERS.get(language, MARKER_FALLBACK)
        if isinstance(language, str)
        else MARKER_FALLBACK
    )


def collapse(text: str) -> str:
    """Every whitespace run (NBSP and line breaks included: ``str.split``) as one space, trimmed. The pole renderers
    show a value this way, so F3 compares what is shown."""
    return " ".join(str(text).split())


def _read(s: str, language: object) -> tuple[str, bool]:
    """``s`` folded by ``language``'s rules, and whether the validator's cue reader reads a negation in it."""
    rules = rules_for_language(language)
    folded = fold(s, rules=rules)
    return folded, bool(read_cues(folded, rules))


def states_negation(text: str | None, language: object = None) -> bool:
    """Does ``text`` itself state a negation, as the support validator reads one? A negation cue of
    :func:`km.claims.support.read_cues` on the text folded by ``language``'s rules, or an R1 token anywhere."""
    if not text or not str(text).strip():
        return False
    s = str(text)
    if has_neg_token(s):
        return True
    # REVIEW-N2 ruling (c): a bare FALSE-class truth token (the validator's own set and token reading) states the
    # negation itself ("false" / "no" / "否" with negates is the double-encoded form): never marked "not false"
    if _alnum(fold(s)) in _FALSE_TOKENS:
        return True
    folded, cued = _read(s, language)
    if cued:
        return True
    # integration 6 (W1-7 x N2): the validator reads an fa-majority MIXED chunk under the fa rules, and the safe form
    # reads a Persian cue glued to a digit or a Latin letter; a value that states its negation so is never marked twice
    if language in ("fa", "mixed"):
        with script_boundary_reading():
            if _read(s, "fa")[1]:
                return True
    # v2.13 (OI-1255): a word of the negation lexicon (its G tier; the L tables ship empty) states it too
    return bool(support_lexicon.hits(folded, support_lexicon.lexicon_languages(language)))


@dataclass(frozen=True)
class Shown:
    """What a surface shows for one fact. ``text``: the VERBATIM value (the stored ``value_raw``, or R1's pre-strip
    string); ``negates``: the stored polarity negates; ``marked``: the note goes after ``text``; ``how``: which rule
    decided (``affirms`` | ``attribute`` | ``pre_strip`` | ``value`` | ``marker``; the census counts by it)."""

    text: str
    negates: bool
    marked: bool
    how: str


def shown(
    value_raw: str | None,
    *,
    polarity: str | None,
    value_raw_extractor: str | None = None,
    language: object = None,
    attribute: str | None = None,
) -> Shown:
    """The module docstring's rule. ``language`` is the FACT's language label (the fold rules of the reader);
    ``attribute`` is the attribute name the surface shows beside the value, ``None`` where none is shown (a pole)."""
    value = "" if value_raw is None else str(value_raw)
    if str(polarity or "").lower() != NEGATES:
        return Shown(value, False, False, "affirms")
    pre = value_raw_extractor
    if pre is not None and str(pre).strip() and str(pre) != value:
        return Shown(str(pre), True, False, "pre_strip")
    if attribute is not None and states_negation(attribute, language):
        return Shown(value, True, False, "attribute")
    if states_negation(value, language):
        return Shown(value, True, False, "value")
    return Shown(value, True, True, "marker")


def render(s: Shown, marker_language: object) -> str:
    """The shown string: ``text``, or ``"<text> \u2014 <note>"`` when marked (the note alone for an empty value). The
    value stays verbatim and first, so the line can be read against its source and never states its opposite."""
    if not s.marked:
        return s.text
    note = marker_for(marker_language)
    return f"{s.text}{MARKER_SEPARATOR}{note}" if s.text.strip() else note


def display(
    value_raw: str | None,
    *,
    polarity: str | None,
    value_raw_extractor: str | None = None,
    language: object = None,
    attribute: str | None = None,
    marker_language: object = None,
) -> str:
    """:func:`shown` then :func:`render`; ``marker_language`` defaults to the fact's own ``language``."""
    s = shown(
        value_raw,
        polarity=polarity,
        value_raw_extractor=value_raw_extractor,
        language=language,
        attribute=attribute,
    )
    return render(s, language if marker_language is None else marker_language)


def pole_texts(poles: Sequence[tuple[str, Shown, object]]) -> dict[str, str]:
    """F3: the shown string of each pole ``(claim_id, shown, marker_language)``, the marker forced onto a negating pole
    whose shown text equals (after :func:`collapse`) an affirming pole's. A pole shows no attribute, so its
    :class:`Shown` is built with ``attribute=None``."""
    out = {cid: render(s, lang) for cid, s, lang in poles}
    affirming = {collapse(out[cid]).casefold() for cid, s, _ in poles if not s.negates}
    for cid, s, lang in poles:
        if s.negates and not s.marked and collapse(out[cid]).casefold() in affirming:
            out[cid] = render(Shown(s.text, True, True, "marker"), lang)
    return out
