"""OI-123 / OI-169 R1 — the WRITE-TIME ``value_raw`` polarity normaliser (PURE).

**What this is for.** The extractor double-encodes negation: it emits ``polarity="negates"``
*and* leaves the negation token inside ``value_raw`` ("не открыт", "not open"). OI-123 calls
that a semantics defect; the E6 w1 scorer measures it as ``polarity_double_encoding`` and its
``double_encoded`` predicate IS :func:`km.claims.scope_vote.has_neg_token`
(``polarity_probe.py:138,179,202``). This module is the R1 mechanism from the plan's five-route
table: strip ONE leading :data:`km.claims.scope_vote.NEG_TOKENS` match from a ``negates`` row's
``value_raw``, refuse everywhere a strip could change meaning.

**It is decision-free on purpose.** The ROUTE (R1 / R1+F / R1+FLIP / R2 / R3) is owner decision
§4-3b and is put with the gateway probe's result. Wave 1 builds only what every route needs, so
this module has **no hook, no km.toml key, no audit row and no registry class** — it decides and
it reports, and :mod:`km.claims.resolve` does not import it yet.

**What it does NOT do, stated because the plan makes the lane say it:** an R1 strip recovers no
split saturation vote. ``norm_key`` (``identity.py:296-347``) reads ``value_raw`` only for
``quantity``/``date``; ``text`` gets no cluster at all and ``boolean``/``enum``/``identifier``
key on ``value_norm``, and the unclustered text vote key
(``resolve._text_assertion_key``) has no value term. The double-encoded pair's two keys differ
on the ``polarity`` column, which cleaning ``value_raw`` does not touch. Vote recovery is a
FOLD's job (compare-time ``[resolution].polarity_fold_enabled`` or a write-time re-encode) or
the schema constraint's at mint.

**The refusal order (round-2 review, M1): interior → comparator → idiom → lexical_comparator
→ identity-input (quantity/date) → empty_result → punctuation.** ``interior`` moved to the FRONT
in round 2: the two direction rules are ANYWHERE matchers, so with them first they claimed rows
that carry no leading token — rows R1 could never strip — and the census's known-worse strata,
which are drawn BY REASON, filled with un-strippable rows (D-IMPL-246 (d)). After the fold every
reason but ``interior`` implies a leading match, so each hazard stratum is exactly the set of
rows the strip would have got wrong.

**The refusals, each a measured hazard:**

``comparator``
    ``bounds.py`` parses comparator phrases straight out of ``value_raw``
    (``_MIN_RES``/``_MAX_RES``, ``:121-143``); "не более 5 мм" minus its leading "не" is
    "более 5 мм" — an interval whose DIRECTION inverts. The lane's gated bar is
    bound-direction delta **0**, so the refusal takes the marker tuples BY REFERENCE: a marker
    added to ``bounds.py`` later inherits the refusal instead of drifting from a copy. It scans
    the WHOLE string, not just the head — a deliberate widening of the plan's "head matches"
    wording, because over-refusing costs strips (report-only) while under-refusing costs the
    gated bar. The two-bound ``_RANGE_RES`` markers and the ``min``/``max`` abbreviations are
    scanned for the same reason, even though neither can head with a ``NEG_TOKENS`` member.

``interior`` (decided FIRST — round-2 review, M1)
    A token anywhere but the head is not the double-encoding form this route addresses
    ("the valve is not open" is a sentence, not a value with a stray prefix). ≈ 28 % of live
    ``negates`` are this shape and they stay exactly as they are. Because there is no strip to
    get wrong, an interior row is reported as ``interior`` even when it also carries a bound
    marker or a lexical comparator ("the valve is not within spec").

``quantity``
    Refused outright: ``value_raw`` is an identity input for quantity (``recompute_value`` in
    ``norm_key``) and the class is ≈ 1 % of the double-encoded groups. Not worth the re-key.

``empty_result`` (a fourth, structural)
    A ``value_raw`` that IS the token would be emptied; an empty ``value_raw`` is not a value.

**Vocabulary, by binding.** The matcher is GENERATED from
:data:`km.claims.scope_vote.NEG_TOKENS` — the same constant the scorer and the compare-time fold
read — including the multi-word ``does/do/did not`` forms and the ``No.`` edge
(``_NEG_TOKEN_RE``'s ``no(?!\\.)``: "No. 5" is a numbering token). The word boundary is spelled
as an EXPLICIT Unicode class, never ``\\w``: the same generator feeds the R2 gateway probe's
schema ``pattern``, and ``\\w`` is ASCII in schema-pattern engines, which would let
"неправильно", "нетто", "Network", "Nominal" through.

**The order trap (plan [P1]).** A fold reading the stripped row folds it to itself and recovers
nothing. R1 therefore records the pre-strip string — which is also the ``claim_id`` recipe input
(``extract.py:1468-1477``), so a stored row whose ``value_raw`` no longer reproduces its
``claim_id`` still carries the input that does — and any fold composed with R1 reads it:
in-memory through :func:`fold_source_for_record` for the rest of the stage, and from the durable
``km.claims.value_raw_extractor`` column (migration 0042) through :func:`fold_source_for_row`
everywhere an identity key is RE-derived later. Both halves are needed: the first unifies the
pair at mint, the second stops ``cluster._repair_attribute`` / ``_repair_orphans`` and the human
entity-merge relink from re-keying the stripped row back out of that cluster (post-ruling review
round 1, B1 — OI-204's fragmentation, re-opened on this route's own rows).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from km.claims import bounds
from km.claims.scope_vote import NEG_TOKENS, has_neg_token

#: The vocabulary, by reference (never a copy — see the module docstring).
__all__ = [
    "AUDIT_ACTION",
    "CONFIG_KEYS",
    "IDENTITY_INPUT_VALUE_TYPES",
    "IDIOM_CONTINUATIONS",
    "IDIOM_PHRASES",
    "LEXICAL_COMPARATOR_PHRASES",
    "MAX_STRIP_EXAMPLES",
    "NEG_TOKENS",
    "POLARITY_NORMALIZE_DEFAULT",
    "POLARITY_NORMALIZE_KEY",
    "POLARITY_NORM_VERSION",
    "PolarityNormDecision",
    "PolarityNormReport",
    "RECORD_EXTRACTOR_KEY",
    "REFUSAL_REASONS",
    "VALUE_RAW_EXTRACTOR_KEY",
    "WORD_CHAR_CLASS",
    "apply_to_record",
    "comparator_patterns",
    "fold_source",
    "fold_source_for_record",
    "fold_source_for_row",
    "FA_NEG_WORDS",
    "has_comparator",
    "has_fa_neg_token",
    "has_interior_token",
    "has_leading_idiom",
    "has_lexical_comparator",
    "has_token",
    "idiom_pattern",
    "leading_match",
    "leading_pattern",
    "lexical_comparator_pattern",
    "normalize",
    "token_alternation",
    "token_heads",
    "write_time_enabled",
]

#: ``km.claims.value_raw_extractor`` — the DURABLE housekeeping column (migration 0042) holding
#: the extractor's own ``value_raw`` on the rows R1 stripped, ``NULL`` everywhere else. It is the
#: ``claim_id`` recipe input (``extract.py:1468-1477``) and the string every compare-time fold
#: must read (:func:`fold_source_for_row`); it is never an identity input itself. Named once here
#: so the hook, the re-derivation sites, the census and the replay tool cannot drift apart.
VALUE_RAW_EXTRACTOR_KEY = "value_raw_extractor"

#: Every reason a row can be refused for. Closed set: the census counts by it.
#: Round-1 review added ``lexical_comparator`` (M3), ``idiom`` (M1), ``date`` (M2) and
#: ``punctuation`` (m1).
REFUSAL_REASONS: tuple[str, ...] = (
    "comparator",
    "lexical_comparator",
    "interior",
    "idiom",
    "quantity",
    "date",
    "punctuation",
    "empty_result",
    # Farsi FA-B4 (DESIGN §2.6): a negates row under language 'fa' carrying any negation token.
    # Persian negation is verb MORPHOLOGY (the ن-/نمی- prefix, usually verb-final: «باز نیست»),
    # so there is no leading standalone token to strip, and the fa comparators are not in
    # bounds.py's marker list — a strip could invert a direction nobody can see. Never stripped.
    "fa_negation",
)

#: ``value_type``s whose ``value_raw`` is an IDENTITY input: ``identity.norm_key`` calls
#: ``recompute_value(value_type, value_raw)`` for both (``identity.py:329-340``), so a strip
#: re-keys the claim. Refused outright. ``date`` was missing in round 1 (review M2) and the one
#: live date strip — ``not until Sunday`` → ``until Sunday`` — both re-keyed AND inverted.
IDENTITY_INPUT_VALUE_TYPES: tuple[str, ...] = ("quantity", "date")

#: Word characters, spelled out. ``\w`` is Unicode-aware in Python but ASCII-only in the
#: schema-pattern engines the R2 probe targets, and ONE spelling is shared by both readers.
WORD_CHAR_CLASS = "A-Za-zА-Яа-яЁё0-9_"


def token_heads() -> tuple[str, ...]:
    """The distinct first words of :data:`NEG_TOKENS` ("does not" → "does")."""
    return tuple(dict.fromkeys(t.split()[0] for t in NEG_TOKENS))


def token_alternation() -> str:
    """A regex alternation over :data:`NEG_TOKENS`, GENERATED, longest first.

    Longest-first only makes the generated pattern readable — Python's alternation backtracks —
    but the R2 probe's target engines are not required to, so the order is part of the contract.
    Interior whitespace becomes ``\\s+`` (the model emits "does  not" too) and the bare ``no``
    carries the ``No.`` lookahead the census vocabulary defines.
    """
    parts: list[str] = []
    for token in sorted(NEG_TOKENS, key=lambda t: (-len(t), t)):
        piece = r"\s+".join(re.escape(w) for w in token.split())
        if token.casefold() == "no":
            piece += r"(?!\.)"
        parts.append(piece)
    return "|".join(parts)


def leading_pattern() -> str:
    """The LEADING-token pattern: optional leading whitespace, one token, a word boundary."""
    return rf"^\s*(?:{token_alternation()})(?![{WORD_CHAR_CLASS}])"


#: The module's OWN leading matcher is the generated pattern PLUS a Python ``\w`` guard, so it
#: can never be LOOSER than :func:`km.claims.scope_vote.has_neg_token` (review round 1, M4:
#: the explicit class stops at ASCII+Cyrillic, so "неї"/"not中文"/"noä" used to STRIP).
#: :func:`leading_pattern` itself stays class-only — it is what the R2 probe's schema pattern
#: is generated from, and schema engines have no Unicode ``\w``.
_LEADING_RE = re.compile(leading_pattern() + r"(?!\w)", re.IGNORECASE)

#: An ANYWHERE matcher over the same alternation, in the EXPLICIT class spelling the R2 probe's
#: schema pattern shares. It is NOT the module's token predicate — :func:`has_token` delegates
#: to :func:`km.claims.scope_vote.has_neg_token` (review round 1, M4) — it exists so the probe
#: generator and any future schema variant read one spelling.
_ANYWHERE_RE = re.compile(
    rf"(?<![{WORD_CHAR_CLASS}])(?:{token_alternation()})(?![{WORD_CHAR_CLASS}])",
    re.IGNORECASE,
)


def comparator_patterns() -> tuple[re.Pattern[str], ...]:
    """Every ``bounds.py`` marker that reads a direction out of ``value_raw``, BY REFERENCE."""
    return (
        *bounds._MIN_RES,
        *bounds._MAX_RES,
        *bounds._RANGE_RES,
        bounds._MIN_ABBREV_RE,
        bounds._MAX_ABBREV_RE,
    )


#: **Idiom continuations (review round 1, M1).** An idiom is a leading :data:`NEG_TOKENS`
#: member whose NEXT word is one of these: removing the head then leaves a non-value, not a
#: cleaned value ("no longer authorized" → "longer authorized", "not until Sunday" → "until
#: Sunday", "does not always provide …" → "always provide …", "None of these implementations
#: are certified" → "of these implementations …"). The class is spelled as CONTINUATIONS rather
#: than whole phrases so it composes with the multi-word heads too — the live sample's
#: offender was headed "does not", which a phrase list starting at "not always" cannot match.
#: Closed list, drawn from the live corpus census (50 ``no longer``, 3 ``not until``, 2 ``not
#: yet``, 2 ``не совсем`` and the ``None of`` form among 1,153 round-1 strips) plus the EN twins
#: of its RU members. Non-token-headed idioms ("уже не …", "ещё не …") cannot reach this check
#: at all — they are already refused as ``interior``.
IDIOM_CONTINUATIONS: tuple[str, ...] = (
    "longer",
    "yet",
    "until",
    "only",
    "just",
    "merely",
    "always",
    "necessarily",
    "of",
    "совсем",
    "только",
    "сразу",
    "всегда",
    "ещё",
    "еще",
)

#: Documentation shadow: the idiom forms the census actually saw, as whole phrases. Pinned by
#: test to be recognised by :func:`has_leading_idiom`; the RULE is the continuation list above.
IDIOM_PHRASES: tuple[str, ...] = (
    "no longer",
    "not yet",
    "not until",
    "not only",
    "not just",
    "not merely",
    "not always",
    "not necessarily",
    "none of",
    "does not always",
    "не совсем",
    "не только",
    "не сразу",
    "не всегда",
)


def idiom_pattern() -> str:
    """A leading token followed by an :data:`IDIOM_CONTINUATIONS` word, generated."""
    continuations = "|".join(
        re.escape(word) for word in sorted(IDIOM_CONTINUATIONS, key=lambda w: (-len(w), w))
    )
    return (
        rf"^\s*(?:{token_alternation()})(?![{WORD_CHAR_CLASS}])(?!\w)"
        rf"\s+(?:{continuations})(?![{WORD_CHAR_CLASS}])(?!\w)"
    )


_IDIOM_RE = re.compile(idiom_pattern(), re.IGNORECASE)


#: **Lexical comparators (review round 1, M3).** Direction-bearing words ``bounds.py`` has NO
#: marker for, so its parser reads no direction and the gated bound-direction delta cannot see
#: them — yet stripping the head inverts the reading exactly as it does for a parsed bound
#: ("не больше пяти циклов" → "больше пяти циклов"). Deliberately an INDEPENDENT hand-written
#: lexicon, never generated from ``bounds.py``: a bar and its instrument must not share a
#: reader (D-IMPL-246 (a)). Over-refusal costs strips, which are report-only; under-refusal
#: costs meaning.
LEXICAL_COMPARATOR_PHRASES: tuple[str, ...] = (
    # RU comparatives / temporal direction
    "больше",
    "меньше",
    "выше",
    "ниже",
    "дольше",
    "короче",
    "раньше",
    "позже",
    "быстрее",
    "медленнее",
    "чаще",
    "реже",
    "старше",
    "младше",
    "хуже",
    "лучше",
    "свыше",
    # EN comparatives / temporal direction
    "greater",
    "larger",
    "smaller",
    "fewer",
    "lower",
    "higher",
    "longer",
    "shorter",
    "faster",
    "slower",
    "earlier",
    "later",
    "sooner",
    "exceed",
    "exceeds",
    "exceeding",
    "above",
    "below",
    "beyond",
    "within",
)


#: **Correlative comparatives (review round 2, m5).** Direction lives in a PAIR of words, not
#: one: "not as significant as X" → "as significant as X" and "не столь значительным, как X" →
#: "столь значительным, как X" invert the comparison the same way a bound does, and neither the
#: ``bounds.py`` markers nor the single-word lexicon above sees them. Written as anchored PAIR
#: patterns rather than by adding "as"/"столь"/"такого" to the word lexicon: those words are
#: everywhere in the live corpus ("not intended as a security feature", "do not support forward
#: secrecy as is") and a bare-word rule would refuse 560 rows to catch four. Measured on corpus
#: A: 6 of 1,054 strips move to ``refused`` — four true comparatives plus two exemplifying
#: "такого как ОПЕК" rows, an over-refusal accepted on the module's standing trade (a lost
#: strip is report-only, a lost meaning is not).
#:
#: Review round 3, m2 — two shapes corrected and one named: (i) the bare ``так`` arm matched
#: ``так как`` = "because", a conjunction with no comparison in it, so adjacency is now
#: excluded; (iii) the EN middle admitted ONE word, missing "not as widely used as MD5", and now
#: takes one to three. (ii) is a KNOWN over-refusal left in place and named for the labelling
#: round: ``as well as`` ("in addition to") reads as a correlative frame and is refused, like the
#: "такого как" exemplifier. All three shapes are worth 0 rows on corpus A today — the census
#: re-run after this fold reproduces 1,048 strips / 1,064 refusals exactly.
CORRELATIVE_COMPARATIVE_PATTERNS: tuple[str, ...] = (
    # EN "as ADJ as" — the middle is one to three words ("as widely used as MD5"), review
    # round 3, m2 (iii); one word only missed every two-word adjective phrase.
    rf"(?<![{WORD_CHAR_CLASS}])as\s+(?:[\w-]+\s+){{1,3}}as(?![{WORD_CHAR_CLASS}])",
    # RU inflected head: "столь/такого/такие … как"
    rf"(?<![{WORD_CHAR_CLASS}])(?:стол[ья]|так(?:ой|ого|ому|ие|их|им|ими|ая|ое))"
    rf"(?![{WORD_CHAR_CLASS}])[^.;]{{0,80}}?(?<![{WORD_CHAR_CLASS}])как(?![{WORD_CHAR_CLASS}])",
    # RU bare "так … как" — but NOT "так как", which is the conjunction "because" and carries
    # no comparison at all (review round 3, m2 (i)). The pair needs something between the two
    # words ("не так важно, как безопасность"); adjacency is excluded outright.
    rf"(?<![{WORD_CHAR_CLASS}])так(?![{WORD_CHAR_CLASS}])"
    rf"(?!\s+как(?![{WORD_CHAR_CLASS}]))"
    rf"[^.;]{{0,80}}?(?<![{WORD_CHAR_CLASS}])как(?![{WORD_CHAR_CLASS}])",
)

_CORRELATIVE_RES = tuple(re.compile(p, re.IGNORECASE) for p in CORRELATIVE_COMPARATIVE_PATTERNS)


def has_correlative_comparative(value_raw: str | None) -> bool:
    """A two-word comparative frame ("as X as", "столь … как") anywhere in the string."""
    if not value_raw:
        return False
    return any(rx.search(value_raw) for rx in _CORRELATIVE_RES)


def lexical_comparator_pattern() -> str:
    """An anywhere matcher over :data:`LEXICAL_COMPARATOR_PHRASES`, generated."""
    parts = [
        re.escape(phrase)
        for phrase in sorted(LEXICAL_COMPARATOR_PHRASES, key=lambda p: (-len(p), p))
    ]
    return rf"(?<![{WORD_CHAR_CLASS}])(?:{'|'.join(parts)})(?![{WORD_CHAR_CLASS}])"


_LEXICAL_COMPARATOR_RE = re.compile(lexical_comparator_pattern(), re.IGNORECASE)


def has_leading_idiom(value_raw: str | None) -> bool:
    """The head is an :data:`IDIOM_PHRASES` member, not a bare negation token."""
    if not value_raw:
        return False
    return _IDIOM_RE.match(value_raw) is not None


def has_lexical_comparator(value_raw: str | None) -> bool:
    """A direction-bearing word from the INDEPENDENT lexicon, anywhere in the string."""
    if not value_raw:
        return False
    return _LEXICAL_COMPARATOR_RE.search(value_raw) is not None


def leading_match(value_raw: str | None) -> re.Match[str] | None:
    """The leading :data:`NEG_TOKENS` match, or ``None``."""
    if not value_raw:
        return None
    return _LEADING_RE.match(value_raw)


#: ONE predicate for "a token is present" (review round 1, M4). ``double_encoded`` in the E6
#: scorer IS :func:`km.claims.scope_vote.has_neg_token`; this module DELEGATES to it rather than
#: keeping a second matcher pinned equal on 17 literals. The generated explicit-class matchers
#: above survive only where the R2 probe needs their spelling.
has_token = has_neg_token

#: Farsi FA-B4 (DESIGN §2.6) — the Persian negation lexicon, consulted ONLY under
#: ``language == "fa"`` (EN/RU/ZH outcomes stay identical; it is NOT added to
#: :data:`km.claims.scope_vote.NEG_TOKENS`, which is an identity input through ``eff_polarity``).
#: Whole words (after F0, ZWNJ → space): نه 'no/not' and the common negated copula/'have' forms.
FA_NEG_WORDS: frozenset[str] = frozenset(
    {
        "نه",
        "نیست",
        "نیستم",
        "نیستی",
        "نیستیم",
        "نیستید",
        "نیستند",
        "ندارد",
        "ندارم",
        "نداری",
        "نداریم",
        "ندارید",
        "ندارند",
        "نبود",
        "نبودند",
        "نشد",
        "نشده",
        "نمی",  # the نمی‌ prefix, split off at its half-space
    }
)

#: The prefix rule is نمی- ONLY. A bare ن- prefix rule would fire on نان, نامه, نفت, نیرو, نمونه —
#: but نمی + at least two more letters, written solid («نمیتواند»), is the negated continuous.
_FA_NEG_PREFIX = "نمی"
_FA_NEG_PREFIX_MIN_REST = 2


def has_fa_neg_token(value_raw: str | None) -> bool:
    """True iff ``value_raw`` carries a Persian negation word (see :data:`FA_NEG_WORDS`) or a
    solid نمی- form. Read through the shared F0 fold, so ي/ك spellings and harakat match."""
    if not value_raw:
        return False
    from km.common import fa_fold

    view, _ = fa_fold.fold_view(value_raw, fa_fold.DELTA_FTS_SPLIT)
    for word in re.split(r"[^\w]+", view):
        if word in FA_NEG_WORDS:
            return True
        if word.startswith(_FA_NEG_PREFIX) and len(word) - len(_FA_NEG_PREFIX) >= (
            _FA_NEG_PREFIX_MIN_REST
        ):
            return True
    return False


def has_interior_token(value_raw: str | None) -> bool:
    """A token present but NOT at the head."""
    if not value_raw:
        return False
    return has_token(value_raw) and leading_match(value_raw) is None


def has_comparator(value_raw: str | None) -> bool:
    """``value_raw`` carries a bound/range marker ``bounds.py`` would read a direction from."""
    if not value_raw:
        return False
    # bounds._normalize is what bounds itself matches against (casefold + the two typographic
    # folds); matching a different string than bounds does is how a refusal quietly misses.
    text = bounds._normalize(value_raw)
    return any(rx.search(text) for rx in comparator_patterns())


@dataclass(frozen=True, slots=True)
class PolarityNormDecision:
    """What R1 does to ONE staged claim's ``value_raw``.

    ``value_raw is None`` means **leave the record exactly as it is**; it is the outcome for
    every action but ``stripped``, and it is deliberately distinct from a refusal, which the
    hook (wave 2) will still stamp so the row says why nothing happened.
    """

    #: ``stripped`` · ``refused`` · ``unchanged`` (no leading token) · ``not_negates``.
    action: str
    #: One of :data:`REFUSAL_REASONS` when ``action == "refused"``, else ``""``.
    reason: str = ""
    #: The new ``value_raw``, ONLY when stripped.
    value_raw: str | None = None
    #: The pre-strip string — the ``claim_id`` recipe input and any fold's input.
    value_raw_extractor: str | None = None
    #: The matched token, verbatim from the row (not casefolded).
    token: str | None = None

    @property
    def stripped(self) -> bool:
        return self.action == "stripped"


def normalize(
    value_type: str | None,
    polarity: str | None,
    value_raw: str | None,
    *,
    language: str | None = None,
) -> PolarityNormDecision:
    """Decide R1 for one claim. Pure: no config, no I/O, no clock.

    ``affirms`` rows are never touched (route R1+F would touch them; that branch is decision
    3b's and is not in this module).

    ``language`` (Farsi FA-B4): only ``"fa"`` changes anything — such a row is REFUSED
    (``fa_negation``) whenever it carries a Persian or an RU/EN token, and is never stripped.
    Every other value, ``None`` included, is byte-identical to the pre-fa behaviour.
    """
    if polarity != "negates":
        return PolarityNormDecision(action="not_negates")

    if language == "fa":
        if value_raw and (has_fa_neg_token(value_raw) or has_token(value_raw)):
            return PolarityNormDecision(action="refused", reason="fa_negation")
        return PolarityNormDecision(action="unchanged")

    if not value_raw or not has_token(value_raw):
        # nothing this route recognises — not a refusal, there was no decision to make
        return PolarityNormDecision(action="unchanged")

    match = leading_match(value_raw)
    if match is None:
        # A token, but not at the head: the ≈ 28 % interior form this route leaves alone.
        # Checked BEFORE every hazard rule (review round 2, M1). `has_comparator` and
        # `has_lexical_comparator` are ANYWHERE matchers, so before this fold a row like
        # "the valve is not within spec" — which R1 can never strip — was reported as
        # `lexical_comparator`, and the census's known-worse strata, drawn by reason, filled
        # with rows carrying no strip to get wrong (D-IMPL-246 (d): a known-worse stratum must
        # contain the case the instrument could get wrong). An interior row's honest reason is
        # that its token is interior; the direction rules only speak about strippable rows.
        return PolarityNormDecision(action="refused", reason="interior")

    if has_comparator(value_raw):
        return PolarityNormDecision(action="refused", reason="comparator")

    if has_leading_idiom(value_raw):
        # the head is half an idiom; its remainder is not a value (M1). Checked BEFORE the
        # lexical lexicon so "no longer …" reports the reason a reader can act on.
        return PolarityNormDecision(action="refused", reason="idiom")

    if has_lexical_comparator(value_raw) or has_correlative_comparative(value_raw):
        # a direction bounds.py cannot parse, so the gated delta cannot see it (M3); the
        # correlative frames are the round-2 m5 residual, reported under the same reason
        return PolarityNormDecision(action="refused", reason="lexical_comparator")

    if value_type in IDENTITY_INPUT_VALUE_TYPES:
        return PolarityNormDecision(action="refused", reason=str(value_type))

    remainder = value_raw[match.end() :].lstrip()
    if not remainder:
        return PolarityNormDecision(action="refused", reason="empty_result")

    if not re.match(r"\w", remainder):
        # "не, открыт" → ", открыт" is not a value either (m1)
        return PolarityNormDecision(action="refused", reason="punctuation")

    return PolarityNormDecision(
        action="stripped",
        value_raw=remainder,
        value_raw_extractor=value_raw,
        token=match.group(0).strip(),
    )


def fold_source(value_raw_extractor: object, value_raw: str | None) -> str | None:
    """The string a polarity fold must read when R1 runs first (plan [P1]).

    Returns the durable pre-strip ``value_raw`` when R1 recorded one, else the row's own
    ``value_raw``. A fold fed the STRIPPED row folds it to itself and recovers nothing, so R1
    and the fold would cancel on exactly the double-encoded rows OI-169 is about.
    """
    if isinstance(value_raw_extractor, str) and value_raw_extractor:
        return value_raw_extractor
    return value_raw


def fold_source_for_row(row: Mapping) -> str:
    """:func:`fold_source` for a STORED ``km.claims`` row (post-ruling review round 1, B1).

    Every re-derivation of a claim's identity key — ``cluster._repair_attribute`` /
    ``_repair_orphans`` and the human entity-merge relink ``merge._reattach_and_recompute`` —
    reads the stored row, not the staged record. Fed the stripped ``value_raw`` with
    ``fold=True`` it finds no token, keys the row ``negates|…`` and moves it out of the folded
    cluster ``_commit`` minted: OI-204's cross-vintage fragmentation, re-opened on exactly the
    rows this route unifies. Those sites SELECT ``value_raw_extractor`` beside ``value_raw`` and
    fold on this.

    The row must carry ``value_raw`` — ``km.claims.value_raw`` is ``NOT NULL``, so the return is
    always a string; ``value_raw_extractor`` may be absent (a caller reading a projection that
    predates migration 0042), which reads as "never stripped".
    """
    return fold_source(row.get(VALUE_RAW_EXTRACTOR_KEY), row.get("value_raw")) or ""


# =============================================================================================
# The WRITE-TIME hook's half (owner decision 3b, D-IMPL-258: route R1 + FLIP)
# =============================================================================================

#: The km.toml lever, dotted. km.toml-ONLY by its ``claims.`` prefix — outside
#: ``config.ADMIN_EDITABLE_PREFIXES``, so no admin PUT can reach it — exactly as A14's
#: ``claims.write_time_si_normalize`` is (D-IMPL-256). Flipping it is km.toml + the DEP.07
#: restart, and the marker that the restart took is the ``claim.polarity_norm`` audit row.
POLARITY_NORMALIZE_KEY = "claims.write_time_polarity_normalize"
CONFIG_KEYS = (POLARITY_NORMALIZE_KEY,)

#: Code default FALSE, mirrored in-module (the ``km.claims.write_norm`` precedent): a stale or
#: truncated km.toml leaves an IDENTITY lever dark rather than enabling it by an accident of
#: packaging.
POLARITY_NORMALIZE_DEFAULT: bool = False

#: Stamped into every audit row. Bump it when the DECISION changes, never for a counter or a
#: rendering change, or the ledger stops recording which code decided which document.
POLARITY_NORM_VERSION = "polarity-norm-v1"

#: The audit action. One row per resolved document that carried ``negates`` claims.
AUDIT_ACTION = "claim.polarity_norm"

#: The IN-MEMORY staged-record key carrying the pre-strip string for the rest of the stage.
#: ``_commit`` persists it into the ``value_raw_extractor`` COLUMN (migration 0042) so the
#: pre-strip string outlives the stage: every later re-derivation of an identity key
#: (:func:`fold_source_for_row`) must fold on the same string ``_commit`` folded on.
RECORD_EXTRACTOR_KEY = "polarity_value_raw_extractor"

#: Bounded audit examples (the ``WriteNormReport`` precedent — a 400-claim document must not
#: write a megabyte of jsonb). Twelve, against a measured live mean of ≈ 6 strips per document
#: (1,048 strips over 171 documents, leg (b)).
MAX_STRIP_EXAMPLES = 12


def write_time_enabled(cfg: dict) -> bool:
    """``[claims].write_time_polarity_normalize`` — the R1 write half's kill switch."""
    from km.common.config import cfg_value

    return bool(cfg_value(cfg, POLARITY_NORMALIZE_KEY, POLARITY_NORMALIZE_DEFAULT))


def apply_to_record(rec: dict, decision: PolarityNormDecision) -> str:
    """Apply ONE decision to a staged claim record, in place. Returns ``"stripped"`` | ``"noop"``.

    **What it writes:** the stripped ``value_raw``, and the extractor's own string under
    :data:`RECORD_EXTRACTOR_KEY` — read for the rest of the stage by
    :func:`fold_source_for_record` (the plan's ``[P1]`` order trap) and persisted by ``_commit``
    into :data:`VALUE_RAW_EXTRACTOR_KEY`, the durable housekeeping column, so every LATER
    re-derivation folds on the same string (review round 1, B1).

    **What it deliberately does NOT write, and why:** the plan's shape stamps
    ``value_norm.polarity_norm`` on every touched row. ``value_norm`` is an IDENTITY INPUT for
    exactly the classes R1 strips — ``identity.norm_key`` keys ``boolean``/``enum``/
    ``identifier`` on ``str(value_norm).casefold()`` (``identity.py:342-343``) — so replacing a
    scalar ``value_norm`` with an object, or wrapping it in an envelope, would re-key precisely
    the boolean pairs the R1+FLIP fold exists to unify (27 of the 112 token-carrying
    double-encoded groups on corpus A, leg (b)). A ``text`` row's ``value_norm`` is ``NULL`` and
    creating an object there would hand every downstream reader a shape the extractor schema
    says text claims do not have. The record of the strip is the durable column plus the
    bounded examples in the ``claim.polarity_norm`` audit row.
    """
    if not decision.stripped or decision.value_raw is None:
        return "noop"
    rec["value_raw"] = decision.value_raw
    rec[RECORD_EXTRACTOR_KEY] = decision.value_raw_extractor
    return "stripped"


def fold_source_for_record(rec: dict) -> str | None:
    """The string the COMPARE-TIME polarity fold must read for a staged record (plan ``[P1]``).

    The in-memory key first, then the ``value_norm`` stamp, then the row's own ``value_raw``.
    Fed the STRIPPED row, ``eff_polarity`` sees no token, folds the row to itself and recovers
    nothing — R1 and the fold would cancel on exactly the double-encoded rows OI-169 is about.

    Passing this string to ``norm_key(value_raw=…)`` is EXACT rather than approximate: the only
    value parts that read ``value_raw`` are ``quantity`` and ``date``
    (``identity.py:329-340``), and both are refused outright by :func:`normalize`
    (:data:`IDENTITY_INPUT_VALUE_TYPES`), so a record that carries a pre-strip string is never
    one whose value part could move.
    """
    recorded = rec.get(RECORD_EXTRACTOR_KEY)
    if isinstance(recorded, str) and recorded:
        return recorded
    return fold_source(rec.get(VALUE_RAW_EXTRACTOR_KEY), rec.get("value_raw"))


@dataclass
class PolarityNormReport:
    """Per-document tally → the ``claim.polarity_norm`` audit ref (the deploy marker).

    Pure and DB-free so the ref shape is unit-testable without a database, and bounded so a
    400-claim document cannot write a megabyte of jsonb.

    Counts are recorded in EVERY lever state, including dark: the hook computes the decision
    (pure, no I/O) and applies it only when the lever is on, so a dark document still writes a
    row saying how many rows WOULD have been stripped. That is A14's fold-round-2 lesson (Fable
    F1) — keyed on what was actually decided, the dark state wrote nothing and the status probe
    rendered a stale OK.
    """

    seen_negates: int = 0
    stripped: int = 0
    unchanged: int = 0
    applied: int = 0
    refused_by_reason: dict[str, int] = field(default_factory=dict)
    examples: list[dict] = field(default_factory=list)
    flags: dict[str, bool] = field(default_factory=dict)

    def configure(self, *, normalize: bool, fold: bool) -> None:
        """Record WHICH levers were in force for this document — both halves of the ruled route.

        In the ledger rather than inferred from km.toml at read time: a row read six months from
        now must say what the code did, not what the config says on the day it is read.
        """
        self.flags = {"normalize": bool(normalize), "fold": bool(fold)}

    def record(self, claim_id: str, rec: dict, d: PolarityNormDecision, applied: str = "") -> None:
        if d.action == "not_negates":
            return
        self.seen_negates += 1
        if d.action == "refused":
            reason = d.reason or "unknown"
            self.refused_by_reason[reason] = self.refused_by_reason.get(reason, 0) + 1
            return
        if d.action == "unchanged":
            self.unchanged += 1
            return
        self.stripped += 1
        if applied == "stripped":
            self.applied += 1
        if len(self.examples) < MAX_STRIP_EXAMPLES:
            self.examples.append(
                {
                    "claim_id": claim_id,
                    "value_type": rec.get("value_type"),
                    "language": rec.get("language"),
                    "value_raw_extractor": d.value_raw_extractor,
                    "value_raw_after": d.value_raw,
                    "token": d.token,
                }
            )

    def should_audit(self) -> bool:
        """No ``negates`` claims ⇒ no row. Everything else writes one, dark or not."""
        return self.seen_negates > 0

    def audit_ref(self, *, doc_id: object, run_id: object, rv: str) -> dict:
        return {
            "doc_id": str(doc_id),
            "run_id": str(run_id) if run_id else None,
            "resolver_version": rv,
            "polarity_norm_version": POLARITY_NORM_VERSION,
            "flags": dict(self.flags),
            "seen_negates": self.seen_negates,
            "stripped": self.stripped,
            "unchanged": self.unchanged,
            "refused": sum(self.refused_by_reason.values()),
            "refused_by_reason": dict(self.refused_by_reason),
            "applied": self.applied,
            "examples": list(self.examples),
        }
