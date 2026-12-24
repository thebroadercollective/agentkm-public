"""Deterministic citation post-check (Wave 3b Task 3) — no model calls.

Design §7 post-check (1), scoped to chunks-only Wave 3b: every ``[n]`` in the
composed Markdown must resolve to a supplied :class:`CiteBlock`, and every assertive
sentence must carry at least one ``[n]``. Sentence splitting uses the pinned RU-safe
rule — split on ``(?<=[.!?…])\\s+(?=[A-ZА-ЯЁ«"\\d])`` (plus the closing-quote variant
so ``.»`` ends a sentence) guarded by an abbreviation/designation list so «т. е.»,
«см. рис. 5» and «ГОСТ 12.1.005.» never fragment, plus an AMBIGUOUS tier (OI-246:
``St.``/``Mt.``/``Dr.``/``ул.``/``etc.``/``др.``) that splits only before a clear
sentence opener, so "Mount St. Helens" stays one sentence. The split rule is BUILT from the
active registry rows (``km.common.lang``): with the shipped ``active() == {"en","ru"}`` the
compiled pattern is byte-identical to the pre-E8 literal; activating a no-space language (zh)
adds one zero-width branch after its terminators and changes nothing on RU/EN.
Headings, blockquotes, questions, code fences, fragments under 4 WORD UNITS
(``km.common.lang.word_units`` — script-agnostic, so an unspaced Han paragraph is not one
"word") and lines with no letter in ANY script (``km.common.lang.has_letters``) are exempt
(the pinned list; OI-260 closed the third-script fail-open for the KNOWN scripts — Han,
Arabic — while unspaced scripts with no KNOWN owner (Thai, kana-only Japanese, Khmer …)
remain one word unit and so still exempt: OI-263); table DATA rows are
checkable content — only the structural header and delimiter rows are exempt.

Extraction is span-based: every checkable sentence carries its exact character span
in the ORIGINAL Markdown, so `strip_and_flag` (the M29 last-resort path) removes
offending sentences by span — never by global substitution. Identical text quoted
inside a cited sentence or duplicated inside a code fence is therefore preserved,
and whitespace normalization never touches fence content. Unresolved ``[n]`` markers
are stripped outside fences only, and the pinned warning blockquote is appended —
the persisted flagged answer contains only resolvable citations (provenance
invariant).
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Protocol

from km.common import lang
from km.common.config import Config, ConfigError, load_config
from km.common.lang import LanguageSpec
from km.retrieval.types import TensionCoverageResult
from km.synth.render import tension_pole_texts
from km.synth.types import CITE_MARKER_RE, TensionView

FLAG_NOTE = "> ⚠ Some statements were removed because they lacked resolvable citations."

#: OI-280 / D-IMPL-238 §3 — the note a ZERO-ASSERTION answer ships with. A separate string from
#: :data:`FLAG_NOTE` because nothing was removed: the generation itself asserted nothing (the
#: bare ``[1]`` collapse). Same blockquote shape, so the client renders it identically.
EMPTY_ANSWER_NOTE = "> ⚠ The generated answer contained no verifiable statement."

#: Exact anchor of an answer-side tension callout (FR-R5 structural template; mirrors
#: km.synth.render._TENSION_PREFIX so the page-side and answer-side callouts read alike).
TENSION_CALLOUT_PREFIX = "> ⚖ **Conflicting sources:**"

#: The cite-block kinds that are EVIDENCE OF RECORD (a raw span): a ``chunk``, and — session 111 lane r4, the
#: claim-table tier (DARK) — a ``claim_row``, whose text is its cluster's primary claim's verbatim quote, grounded before
#: it is offered. A ``page`` is a projection. :func:`page_only_answer` reads this; with the lever off no claim_row
#: exists, so the reading is today's.
EVIDENCE_KINDS = frozenset({"chunk", "claim_row"})


class _CiteIdBlock(Protocol):
    """Structural type of any composed cite block — the CiteBlockV2 union (page/chunk)
    and the Wave-3b :class:`CiteBlock` both satisfy it. citation_check only needs the id.

    ``cite_id`` is a read-only property so frozen-dataclass implementors (whose fields
    are not assignable) still satisfy the protocol."""

    @property
    def cite_id(self) -> int: ...


_CITE_RE = re.compile(r"\[(\d+)\]")

#: Any double-bracket span: the claim-store dialect (``[[c:<id>]]`` / ``[[claim:<id>]]``)
#: AND the degenerate ``[[11]]`` the model writes when it imitates it. Deliberately wide —
#: whatever wears double brackets in an ANSWER is dialect, because the answer contract has
#: exactly one fact-citation form (``[n]``) and one tension-pole form (inside the callout).
#: Bracket- and newline-free body, mirroring ``km.retrieval.composer._PROVENANCE_MARKER_RE``.
_DOUBLE_BRACKET_RE = re.compile(r"\[\[[^\[\]\n]{0,200}\]\]")


def _mask_double_brackets(text: str) -> str:
    """Blank out double-bracket spans, PRESERVING LENGTH (so character spans stay valid).

    OI-216(a): ``_CITE_RE`` is ``\\[(\\d+)\\]`` and ``[[11]]`` degenerately CONTAINS
    ``[11]`` — so a sentence citing nothing but ``[[11]][[12]][[13]]`` "carried a citation"
    and every ref "resolved". The pre-fix ``s6-t5`` answer shipped exactly that to the user
    and scored ``confirmed``. Masking first makes the two vocabularies disjoint: a
    double-bracket span is never a fact citation and never a resolvable ref.
    """
    return _DOUBLE_BRACKET_RE.sub(lambda m: "§" * len(m.group(0)), text)


#: Closing quotes that may sit between the terminator and the whitespace (``.»``).
#: NOTE the backslash before the apostrophe: it is regex-redundant, but it is PINNED so the
#: composed pattern string stays byte-identical to the pre-registry literal (asserted by
#: ``test_split_regex_pattern_is_byte_identical``).
_SPLIT_CLOSERS = "»”\"\\'"

#: The Persian half-space (ZERO WIDTH NON-JOINER).
_ZWNJ = "\u200c"

#: The opener the WHITESPACE branch requires, as it stood BEFORE E8 Task 2 step 11b —
#: kept ONLY as the pin the drift is measured against (``_build_split_pattern`` accepts it,
#: and the identity test asserts that with this class the composed pattern is the pre-E8
#: literal character for character). Nothing in the shipped path reads it.
_LEGACY_SPLIT_OPENER = r'(?=[A-ZА-ЯЁ«"\d])'


def _split_opener(active_codes: frozenset[str]) -> str:
    r"""The opener lookahead for the WHITESPACE branch, from the registry (E8 Task 2 step 11b).

    ACCEPTED FAIL-SAFE DRIFT (spec §A3 pattern): ``lang.sentence_opener_class`` returns every
    UPPERCASE codepoint of each ACTIVE script's range plus ``«"\d``, which for
    ``active == {en, ru}`` is WIDER than the pinned ``A-ZА-ЯЁ«"\d``. A sentence opening
    ``Ørsted``/``Émile``/``Łódź``/``Єдиний`` now OPENS a split where it used to be swallowed
    into its predecessor and inherit that sentence's citation (a fail-open on invariant 1).
    Nothing that split before stops splitting: ``Ё`` (U+0401) is inside the Cyrillic range,
    and the class is widened only in the uppercase direction.

    A no-space script (Han) has no case and no inter-sentence space, so its branch carries no
    opener lookahead — the terminator itself is the boundary.
    """
    return f"(?=[{lang.sentence_opener_class({'languages': {'active': sorted(active_codes)}})}])"


#: Characters that would change the MEANING of a ``[...]`` class if a registry row ever
#: carried them. A terminator set containing one is a registry bug, not something to escape
#: silently (escaping would also break the byte-identity pin).
_CLASS_METACHARS = frozenset("]\\^-")


def _terminator_class(specs: Sequence[LanguageSpec]) -> str:
    """The character-class BODY for these specs' terminators, first-seen order, de-duped."""
    out: list[str] = []
    for s in specs:
        for ch in s.sentence_terminators:
            if ch in _CLASS_METACHARS:
                raise ValueError(
                    f"language {s.code!r} terminator {ch!r} is a character-class metacharacter"
                )
            if ch not in out:
                out.append(ch)
    return "".join(out)


def _build_split_pattern(active_codes: frozenset[str], split_opener: str) -> str:
    """The split pattern STRING for these active codes and this opener lookahead.

    Split out from :func:`_compile_split_re` by E8 Task 2 step 11b so the identity test can
    compose the same pattern with ``_LEGACY_SPLIT_OPENER`` and prove that the drift is
    exactly the opener class and nothing else.
    """
    specs = [lang.spec(code) for code in sorted(active_codes)]
    ws_terms = _terminator_class([s for s in specs if s.terminator_needs_space])
    nows_terms = _terminator_class([s for s in specs if not s.terminator_needs_space])
    if not ws_terms:
        raise ValueError(
            "no whitespace-word language is active: the pinned RU/EN split branch would vanish"
        )
    # Farsi DESIGN §2.1.7: while a right-to-left language is active, a run of bidi marks /
    # controls may sit between the terminator (or closer) and the whitespace. None otherwise, so
    # the composed pattern is byte-identical with fa inactive.
    skip = lang.bidi_skip_class({"languages": {"active": sorted(active_codes)}})
    # OI-923: Persian text also writes a half-space (U+200C) there, ``شد.\u200c ظرفیت``. Unskipped, the
    # second sentence rode the first one's marker. Only between a terminator and whitespace: a
    # half-space INSIDE a word (``می\u200cشود``) follows no terminator.
    tail = f"[{skip}{_ZWNJ}]*" if skip else ""
    pattern = (
        rf"(?<=[{ws_terms}]){tail}\s+{split_opener}"
        rf"|(?<=[{ws_terms}][{_SPLIT_CLOSERS}]){tail}\s+{split_opener}"
    )
    if skip:
        # A run of marks may also sit BETWEEN the terminator and the closer (the HTML &rlm;
        # placement, ``شد.\u200f» ``). A lookbehind is fixed-width, so the run is BOUNDED:
        # one or two characters, one fixed-width alternative each. A run of three or more
        # there does not split (a known limit, recorded in the lane REPORT).
        for n in (1, 2):
            pattern += (
                rf"|(?<=[{ws_terms}][{skip}]{{{n}}}[{_SPLIT_CLOSERS}])"
                rf"{tail}\s+{split_opener}"
            )
    if nows_terms:
        pattern += rf"|(?<=[{nows_terms}])"
    return pattern


@lru_cache(maxsize=8)
def _compile_split_re(active_codes: frozenset[str]) -> re.Pattern[str]:
    """The pinned RU-safe split rule, built from the ACTIVE registry rows.

    Two families of branch:

    * the WHITESPACE branch (``terminator_needs_space=True`` — en/ru/fa): terminator, then
      whitespace, then the opener, plus the closing-quote variant. Unchanged in shape; the
      terminator class AND (since E8 Task 2 step 11b) the opener class come from the registry.
    * the NO-SPACE branch (``terminator_needs_space=False`` — zh): a zero-width boundary
      immediately AFTER the terminator, so the terminator stays with its sentence and the
      next sentence starts on the next character. No opener lookahead exists for it (Han has
      no case and no inter-sentence space); it is emitted only when such a language is
      active.

    The compiled pattern is NO LONGER byte-identical to the pre-E8 literal for
    ``{"en","ru"}``: step 11b widened the opener class (see :func:`_split_opener`). The
    identity test pins the difference to exactly that — with ``_LEGACY_SPLIT_OPENER`` the
    composed pattern is still the pre-E8 literal character for character.

    Cache key: the ACTIVE set alone remains correct — both the terminator classes and the
    opener class are derived from it and from nothing else.
    """
    return re.compile(_build_split_pattern(active_codes, _split_opener(active_codes)))


@lru_cache(maxsize=1)
def _active_codes() -> frozenset[str]:
    """Process-cached active set: ``lang.active()`` reads km.toml from disk, and the splitter
    runs per paragraph. Workers are restarted after any km.toml change (CLAUDE.md), so a
    process-lifetime cache is the correct scope; tests call ``.cache_clear()``."""
    return lang.active()


def _split_re() -> re.Pattern[str]:
    """The active split rule. Replaces the former module constant ``_SPLIT_RE``."""
    return _compile_split_re(_active_codes())


#: Session-90 lane P (OI-420, plan Rev 2 fold F1) — the CITATION-CHECK PRECISION profile.
#: ``"v1"`` is the shipped value and the pre-session-90 instrument byte for byte; ``"v2"`` adds
#: the framing/absence vocabulary of four languages, the display-math unit, four splitter tiers
#: and the ``**Label.**`` clause re-test. See :func:`citation_check_profile`.
CITATION_CHECK_PROFILE_DEFAULT = "v1"
CITATION_CHECK_PROFILES = ("v1", "v2")


def citation_check_profile(cfg: Config) -> str:
    """Which citation-check PROFILE the deterministic guard runs, read off the RAW toml.

    km.toml-only (``ADMIN_EDITABLE_EXCLUDE``), for the same reason as ``[composer].reasoning``
    and ``[composer].page_only_regen``: this is the INSTRUMENT the surge/`/ask` provenance
    reading is taken with, so one admin PUT must never be able to move it between the two sides
    of an unrepeatable paired measurement — nor, on the production path, to widen the citation
    guard without a km.toml edit and a `km-api` restart (invariant 1).

    A non-string or unknown value RAISES, naming the key: a ``citation_check_profile = 2`` that
    silently read as the default would ship a whole run under the wrong instrument while the
    operator believed the opposite. ``km-api`` resolves it ONCE at boot
    (``app._composer_lever_boot_check``).
    """
    section = cfg.toml.get("composer", {})
    if "citation_check_profile" not in section:
        return CITATION_CHECK_PROFILE_DEFAULT
    value = section["citation_check_profile"]
    if not isinstance(value, str) or value not in CITATION_CHECK_PROFILES:
        raise ConfigError(
            f"[composer].citation_check_profile is not one of {list(CITATION_CHECK_PROFILES)}: "
            f"{value!r} (config key composer.citation_check_profile)."
        )
    return value


@lru_cache(maxsize=1)
def _profile() -> str:
    """Process-cached citation-check profile: the helpers below run per SENTENCE and carry no
    ``Config``. Workers and ``km-api`` are restarted after any km.toml change (CLAUDE.md), so a
    process-lifetime cache is the correct scope — the ``_active_codes`` precedent. Tests call
    ``.cache_clear()``."""
    return citation_check_profile(load_config())


def _v2() -> bool:
    """True when the v2 (session-90) precision rules are in force. Every v2 branch in this
    module is guarded by this call and by nothing else, so the v1 path is literally the
    pre-session-90 code."""
    return _profile() == "v2"


@contextmanager
def forced_profile(profile: str) -> Iterator[None]:
    """Run a block with the citation-check profile FORCED, whatever km.toml says.

    The ONE supported way to read the other profile's predicate inside a running process, and the
    only one this repo should contain (lane-P review round 1, fold 11: three analysis scripts had
    each re-implemented the same ``load_config`` monkeypatch). Two callers need it:

    * the offline analyses, which read v1 and v2 over the same frozen logs in one process;
    * the plan's F10 reading — "the framing proxy computed under BOTH ``_is_framing`` versions",
      the `answers_replay` OLD/NEW pattern — which a v2 process cannot otherwise take.

    It is a READING aid, never a configuration path: the lever itself stays km.toml-only, nothing
    inside `src/km`'s request path calls this, and the cache is cleared on BOTH sides so the next
    unforced read goes back to km.toml.
    """
    if profile not in CITATION_CHECK_PROFILES:
        raise ConfigError(
            f"forced_profile: {profile!r} is not one of {list(CITATION_CHECK_PROFILES)}."
        )
    global load_config
    original = load_config

    def _forced(*_a: object, **_k: object) -> Config:
        return Config(
            database_url=None,
            llm_base_url=None,
            llm_api_key=None,
            paths={},
            toml={"composer": {"citation_check_profile": profile}},
        )

    _profile.cache_clear()
    load_config = _forced  # type: ignore[assignment]
    try:
        yield
    finally:
        load_config = original  # type: ignore[assignment]
        _profile.cache_clear()


_LIST_MARKER_RE = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+")
_LAST_TOKEN_RE = re.compile(r"(\S+)$")

#: Source/corpus vocabulary (EN + RU) that a framing/abstention sentence names as its
#: subject. The two otherwise-unanchored patterns below ("does not contain",
#: "conflicting <values>") REQUIRE it so that a substantive uncited FACT — "The tank
#: does not contain a relief valve.", "The two gauges produced conflicting readings." —
#: is NOT exempted. Fail-safe toward requiring a citation: the provenance guard must
#: never be weakened by an over-broad framing exemption.
_SRC_SUBJECT = (
    r"(?:sources?|corpus|excerpts?"
    r"|provided\s+(?:sources?|materials?|documents?|excerpts?|text|context)"
    r"|документ\w*|источник\w*|корпус\w*|предоставленн\w*)"
)

#: Subjects that may carry a DISAGREEMENT/VARIANCE exemption but must never carry an
#: absence one. Session-32 Block-3 (S3b cause 2d): "standards" is a CONTENT word — "the
#: standards require six hours" is an ordinary uncited fact and must stay flagged — so it is
#: admitted ONLY by the paired patterns below, which additionally require a
#: disagreement/variance verb in the same sentence. ``_SRC_SUBJECT`` (which anchors the
#: absence patterns) is deliberately NOT extended with it.
_DISAGREEMENT_SUBJECT = re.compile(
    r"\b(?:sources?|corpus|excerpts?|standards?|documents?)\b"
    r"|источник\w*|корпус\w*|документ\w*|стандарт\w*",
    re.IGNORECASE,
)

#: The disagreement/variance predicate a ``_DISAGREEMENT_SUBJECT`` sentence must also carry.
#: EN and RU. Kept to verbs/adverbials that can only describe a spread ACROSS the corpus:
#: «расходятся» is excluded on purpose (‘расход’ = flow rate in this domain).
_DISAGREEMENT_TRIGGER = re.compile(
    r"\b(?:disagree\w*|conflict\w*|vary|varies|varying|differ|differs|inconsistent)\b"
    r"|не\s+соглас\w+|противоречив\w+|по-разному|варьиру\w+",
    re.IGNORECASE,
)

#: A standard/part DESIGNATION whose digits are an identifier, not a value: ``IMCC-7``,
#: ``KV-880S``, ``ГОСТ 12.1.005``, ``12.1.005``. Masked out BEFORE the value veto runs so
#: "IMCC-7 and GOST 12.1.005 disagree on X" — real framing — is not read as an enumerated
#: range (Fable review MAJOR, designation carve-out).
_DESIGNATION_TOKEN_RE = re.compile(
    r"\b[^\W\d_]{1,10}[-‑–]\d+[^\W\d_]{0,4}\b|\b\d+(?:\.\d+)+\b", re.UNICODE
)

#: Explicit VALUE assertions that veto the disagreement pairing (Fable review MAJOR). A
#: sentence may wear corpus vocabulary and a variance verb and STILL assert the values it is
#: allegedly only framing ("the documents vary from 4 to 8 hours") — that is a citable fact.
#: Ranges, deltas and two-valued enumerations are the measured shapes. Over-firing here is
#: FAIL-SAFE (it only means "cite it"), so the gaps are deliberately generous.
_VALUE_ASSERTION_PATTERNS = (
    re.compile(r"\bfrom\s+[-−]?\d", re.IGNORECASE),
    re.compile(r"\bbetween\s+[-−]?\d", re.IGNORECASE),
    re.compile(r"\bby\s+[-−]?\d(?:[.,]\d+)?", re.IGNORECASE),
    re.compile(r"\bот\s+(?:минус\s+)?\d", re.IGNORECASE),
    re.compile(r"\bдо\s+(?:минус\s+)?\d", re.IGNORECASE),
    # Two-valued enumeration: "6 hours in X, 8 hours in Y", «6 ч и 8 ч», "4 and 8".
    re.compile(r"[-−]?\d[^\d\n]{0,40}?(?:\bи\b|\band\b|\bor\b|\bили\b|,)[^\d\n]{0,40}?[-−]?\d"),
    # Spelled-out value + measurement unit ("takes six hours"). Unit-anchored so a counted
    # noun that is NOT a value ("the two standards") stays exempt.
    re.compile(
        r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+"
        r"(?:hours?|minutes?|seconds?|days?|weeks?|months?|years?|bar|megapascals?|"
        r"pallets?|degrees?|percent)\b",
        re.IGNORECASE,
    ),
)


def _asserts_a_value(sentence: str) -> bool:
    """True when the sentence states a range/delta/enumeration of its own (veto shapes).

    Designation tokens are masked first: their digits identify a standard, not a quantity.
    """
    masked = _DESIGNATION_TOKEN_RE.sub("§", sentence)
    return any(p.search(masked) for p in _VALUE_ASSERTION_PATTERNS)


#: Multi-source framing / abstention sentences (composer rule 4 — "absence is not
#: negation"). These assert no fact of their own (they state that the corpus is silent
#: or that sources conflict) so they carry no ``[n]``; stripping them destroys the
#: answer's framing (OI-28 D2c). Each pattern is anchored to source/absence/conflict
#: vocabulary (EN + RU) to avoid exempting a real uncited fact.
_FRAMING_PATTERNS = (
    re.compile(rf"\b{_SRC_SUBJECT}\b.*\bdo(?:es)?\s+not\s+contain", re.IGNORECASE),
    re.compile(r"\bsources?\b.*\b(?:do not|don't|does not|doesn't)\s+(?:agree|contain)", re.I),
    re.compile(r"\bsources?\b.*\b(?:disagree|conflict)", re.IGNORECASE),
    re.compile(
        rf"\b{_SRC_SUBJECT}\b.*conflicting\s+(?:values?|information|figures?|data|readings?)",
        re.IGNORECASE,
    ),
    # RU: "does not contain" — anchored to the source/corpus subject so a physical-subject
    # fact ("Бак не содержит предохранительного клапана.") stays FLAGGED, mirroring the EN twin.
    re.compile(rf"{_SRC_SUBJECT}.*не\s+содерж\w+", re.IGNORECASE),
    re.compile(r"информаци\w*\s+отсутствует", re.IGNORECASE),  # RU: information is absent
    re.compile(r"источник\w*.*отсутствует", re.IGNORECASE),  # RU: absent from the sources
    re.compile(r"источник\w*.*не\s+соглас\w+", re.IGNORECASE),  # RU: sources do not agree
    # RU: "conflicting values" — anchored so "Два датчика показали противоречивые значения."
    # (a genuine uncited fact) stays FLAGGED; only source-attributed conflict framing is exempt.
    re.compile(rf"{_SRC_SUBJECT}.*противоречив\w+\s+значени\w+", re.IGNORECASE),
)
#: ---------------------------------------------------------------------------------------
#: PROFILE v2 (session 90, OI-420) — the framing/absence vocabulary of four languages.
#:
#: Shape: a SUBJECT regex and a PREDICATE regex per language, paired ORDER-INSENSITIVELY (the
#: `_is_disagreement_framing` precedent — the frozen arms write the subject first in RU/EN and
#: last in ES/DE: «no figura entre los atributos listados en las fuentes proporcionadas»,
#: "…ist in den vorliegenden Quellen nicht enthalten"), and every pair is additionally routed
#: through the `_asserts_a_value` VETO. The legacy `_FRAMING_PATTERNS` are untouched: they keep
#: the leniency OI-28 gave them, and nothing here can make an already-exempt sentence flagged.
#:
#: Direction of error: over-firing here EXEMPTS a sentence from the citation requirement, i.e.
#: it is a fail-OPEN on invariant 1, so both halves are mandatory, the predicate sets are
#: informational-absence verbs only, and the value veto overrides both.
#:
#: ⚠ **Round-1 review MAJOR-A — every subject is SOURCE-QUALIFIED.** The first cut of these sets
#: admitted the bare nouns `source`, `material`, `block`, `fuente`, `bloque`, `Materialien`,
#: `материал`, `блок`, `фрагмент`, `корпус`, `источник`. Those are ordinary ENGINEERING nouns in
#: this corpus (power source, источник питания, блок управления, la fuente de alimentación), and
#: paired with ~15 absence verbs they exempted 17 of 17 constructed uncited FACTS. Session 32
#: rejected `standards` from `_SRC_SUBJECT` for exactly this reason; the legacy patterns survive
#: it only because they pair their ambiguous nouns with ONE verb (`contain`).
#:
#: So a subject qualifies only as: a SOURCE QUALIFIER + noun (`provided|supplied|given|cited|
#: available` / `bereitgestellt|vorliegend|geliefert|übermittelt` / `proporcionad|suministrad|
#: disponibles|citad` / `предоставленн|представленн|приведённ|указанн|имеющ|исходн|доступн`), a
#: corpus-only word (`corpus`, `Korpus`, `del corpus`), a PLURAL corpus noun under a corpus-only
#: determiner (`the sources`, `las fuentes`), or a RU prepositional plural (`в источниках`,
#: `в блоках`, `в корпусе`). Never a bare singular, never `materials`/`Materialien`.
#:
#: Three residuals, recorded rather than closed:
#:   * a BARE NUMBER that is the object of the absence predicate — "…do not state the 2500 figure"
#:     — is not a unit-bearing value, so `_v2_asserts_a_value` cannot see it. The narrow
#:     `the <N> <noun>` shape IS vetoed (`_V2_BARE_NUMBER_OBJECT_RE`); any other bare-number
#:     framing sentence stays exempt.
#:   * a digit-free prose fact carrying a QUALIFIED corpus subject and an absence predicate about
#:     something else escapes the veto — the limit `_is_disagreement_framing` documents. The
#:     comma+contrast veto (`_V2_CONTRAST_CLAUSE_RE`) closes the common compound shape
#:     ("…nicht enthalten, aber der Filter muss wöchentlich getauscht werden").
#:   * ⚠ round-2 R2-3, the COMPOUND / SUBORDINATE shape the contrast veto does NOT reach: a
#:     framing clause carrying an independent fact under `, and` / `und` / `;` / a relative or
#:     `that`-clause — "The provided sources do not include a relief valve…, AND THE PUMP RUNS AT
#:     FULL SPEED.", "The given text does not mention THAT THE PUMP WAS REPLACED…", "The corpus
#:     does not indicate the year; THE VALVE WAS INSTALLED IN 1998." Separating the two clauses
#:     needs sentence-level semantics, not a regex — the same limit
#:     `_is_disagreement_framing` records — so it is not closed here. What settles it is the
#:     GRADED hallucination reading, never an ungraded count (plan §3: no ungraded reading carries
#:     the provenance axis alone). The shapes are pinned as they stand in
#:     `tests/unit/retrieval/test_post_checks_profile_v2.py::ROUND2_DOCUMENTED_RESIDUALS`, so a
#:     later change that moves any of them is visible.
#: ⚠ Round-2 R2-2: `(?!\s+of\b)` after every plural corpus noun. A QUALIFIED subject can still be
#: a content collocation — "the available sources OF ERROR", "the sources OF THE RIVER" — and
#: `<corpus noun> of <something>` is never the corpus talking about itself in this corpus.
_V2_SRC_SUBJECT_EN = re.compile(
    r"\bcorpus\b"
    r"|\b(?:the\s+)?(?:provided|supplied|available|given|cited|furnished)\s+"
    r"(?:sources?|excerpts?|blocks?|documents?|context|text|evidence|corpus)\b(?!\s+of\b)"
    r"|\b(?:the\s+)?(?:provided|supplied|given|cited|furnished)\s+material\b(?!s)"
    r"|\b(?:the|these|those)\s+(?:sources|excerpts|blocks)\b(?!\s+of\b)",
    re.IGNORECASE,
)
#: The predicate list of the plan's §2 L1 row, verbatim, plus ONE optional adverb slot (the
#: frozen arms write "do not explicitly state" / "do not explicitly name").
_V2_ABSENCE_EN = re.compile(
    r"\b(?:do(?:es)?\s+not|don't|doesn't|cannot|can\s?not|can't|could\s+not)\s+"
    r"(?:\w+\s+){0,1}"
    r"(?:resolve|state|specify|provide|identify|mention|include|give|report|address"
    r"|indicate|list|name|confirm|quantify|cover)\b"
    r"|\b(?:is|are|was|were)\s+not\s+(?:\w+\s+){0,1}"
    r"(?:stated|specified|provided|given|mentioned|possible|included|listed|available"
    r"|resolved|reported|recorded|identified|indicated|used|discussed|defined|addressed)\b"
    r"[^.]{0,60}?\b(?:in|from)\s+(?:the|this|these|any)\s+"
    r"(?:supplied\s+|provided\s+|available\s+|given\s+)?"
    r"(?:sources?|material|blocks?|corpus|excerpts?|documents?|text|evidence)\b"
    r"|\bcannot\s+be\s+(?:determined|answered|established|derived|computed|confirmed|verified)\b"
    r"[^.]{0,60}?\b(?:in|from)\s+(?:the|this|these|any)\s+"
    r"(?:supplied\s+|provided\s+|available\s+|given\s+)?"
    r"(?:sources?|material|blocks?|corpus|excerpts?|documents?|text|evidence)\b",
    re.IGNORECASE,
)

#: ⚠ `Quellen` is NOT admitted bare, although the round-1 fold allowed it: "Die Quellen enthalten
#: keine Sulfate und kein Blei." is one of the 17 probe FACTS, and every frozen DE positive carries
#: a qualifier (`bereitgestellten`/`vorliegenden`/`gelieferten`). Requiring it costs nothing on the
#: measured corpus and keeps all 17 twins flagged, which is the checkable half of the fold.
#: `Material` is admitted only in the SINGULAR and only qualified; `Materialien` never.
_V2_SRC_SUBJECT_DE = re.compile(
    r"\bKorpus\b"
    r"|\b(?:bereitgestellt|vorliegend|geliefert|[üu]bermittelt|zitiert)\w*\s+"
    r"(?:Quellen\w*|Dokument\w*|Unterlagen|Bl[öo]ck\w*|Ausz[üu]g\w*|Textbl[öo]ck\w*|Material\b)",
    re.IGNORECASE,
)
_V2_ABSENCE_DE = re.compile(
    r"\benthalten\b[^.]{0,40}?\bkein\w*|\bnicht\s+enthalten\b"
    r"|\bgeben\b[^.]{0,80}?\b(?:nicht|kein\w*)\b[^.]{0,60}?\ban\b"
    r"|\bnicht\s+angegeben\b|\bnicht\s+genannt\b|\bkeine\s+Angabe\w*"
    r"|\bnicht\s+m(?:ö|oe|o)glich\b|\bnicht\s+ersichtlich\b|\bnicht\s+ableitbar\b"
    r"|\bnicht\s+beantwortet\b",
    re.IGNORECASE,
)

#: ⚠ Round-2 R2-2: `(?!\s+de\b)` after `fuentes` — `fuentes de alimentación` is a power SUPPLY, not
#: a corpus. The frozen "Las fuentes no contienen información específica…" positive is unaffected.
_V2_SRC_SUBJECT_ES = re.compile(
    r"\b(?:las\s+)?fuentes\b(?!\s+de\b)"
    r"|\b(?:fuentes|documentos|fragmentos|bloques|materiales|material)\s+"
    r"(?:proporcionad\w+|suministrad\w+|disponibles|citad\w+)"
    r"|\b(?:los|las)\s+(?:proporcionad\w+|suministrad\w+)\b"
    r"|\b(?:del|el)\s+corpus\b",
    re.IGNORECASE,
)
_V2_ABSENCE_ES = re.compile(
    r"\bno\s+(?:se\s+)?(?:contienen?|contiene|especifican?|indican?|proporcionan?|mencionan?"
    r"|incluyen?|permiten?|figura|encuentra|registra|precisan?)\b"
    r"|\bno\s+se\s+(?:indica|especifica|menciona|encuentra|proporciona|registra|precisa)\b"
    r"|\bno\s+est[áa]n?\s+(?:disponible\w*|indicad\w+|especificad\w+|recogid\w+)\b",
    re.IGNORECASE,
)

#: ⚠ Round-2 R2-1. Two trims, both because a SOURCE-QUALIFIED subject can still be a content
#: collocation in Russian technical prose:
#:   * `указанн|имеющ|доступн` are dropped — «указанные источники питания», «имеющиеся блоки
#:     управления», «доступные материалы корпуса» are a power supply, a controller and a housing
#:     material. No frozen positive needs them (the anchored ones use `предоставленн` /
#:     `приведённ` / `представленн`).
#:   * the bare prepositional list keeps only `в источниках|фрагментах|выдержках`. «в корпусе»
#:     (housing), «в блоках питания», «в материалах корпуса» and «в документах на поставку» are
#:     the ordinary engineering readings, and `корпус` is the single most common of them.
_V2_SRC_SUBJECT_RU = re.compile(
    r"(?:предоставленн|представленн|привед[её]нн|исходн|цитируем)\w*\s+"
    r"(?:источник\w*|документ\w*|материал\w*|фрагмент\w*|блок\w*|текст\w*|выдержк\w*)"
    r"|\bв\s+(?:источниках|фрагментах|выдержках)\b",
    re.IGNORECASE,
)
_V2_ABSENCE_RU = re.compile(
    r"не\s+(?:указан\w*|приведен\w*|привед[её]н\w*|содерж\w*|упомина\w*|представлен\w*"
    r"|описан\w*|позволя\w*|привод\w*|уточня\w*|зафиксирован\w*|урегулирован\w*)"
    r"|отсутств\w*",
    re.IGNORECASE,
)

#: (subject, predicate) per language. Both halves mandatory; the value veto overrides.
_V2_FRAMING_PAIRS = (
    (_V2_SRC_SUBJECT_EN, _V2_ABSENCE_EN),
    (_V2_SRC_SUBJECT_DE, _V2_ABSENCE_DE),
    (_V2_SRC_SUBJECT_ES, _V2_ABSENCE_ES),
    (_V2_SRC_SUBJECT_RU, _V2_ABSENCE_RU),
)


#: The v2 arm of the value veto. `_asserts_a_value` reads RANGE/DELTA/ENUMERATION shapes — the
#: ones the DISAGREEMENT pairing could otherwise swallow — and it masks dotted designations, so
#: it does not see a single measured value at all: "…do not state the 2.5 MPa figure" is a value
#: sentence the round-1 review names explicitly (MINOR-1) and `_asserts_a_value` returns False on
#: it. This pattern adds the MEASURED-VALUE shape (a number carrying a unit) for the NEW patterns
#: only. Over-firing is FAIL-SAFE (it only means "cite it"), so the unit set is short and common
#: rather than exhaustive, and a framing sentence that happens to quote a value stays flagged.
_V2_UNIT_TOKEN = (
    r"(?:%|‰|°[CF]?|\$|€|£|MPa|kPa|hPa|Pa|bar|atm|K|km|cm|mm|nm|µm|m|kg|mg|g|t|h|min|ms|s"
    r"|kV|mV|V|mA|A|kW|MW|GW|W|kHz|MHz|GHz|Hz|ml|l|L|USD|EUR|GBP"
    r"|руб\w*|долл\w*|октет\w*|octets?|bytes?|bits?|qubits?|баллов?|балла)"
)
#: Both orders: `2.5 MPa` (unit after) and `£2.5 million` (currency symbol before). The second arm
#: was added after the counterfactual read "…the £2.5 million package…" as framing (the currency
#: sign precedes its number, so the first arm cannot see it).
_V2_MEASURED_VALUE_RE = re.compile(rf"\d(?:[.,]\d+)?\s*{_V2_UNIT_TOKEN}(?![^\W\d_])|[$€£₽]\s?\d")


#: A BARE number that is the OBJECT of the absence predicate: "…do not state the 2500 figure",
#: "…does not confirm the 1996 championship result". No unit, so the measured-value arm cannot see
#: it, and it is a value the sentence is asserting about. Up to two words may sit between the
#: number and its head noun. Narrow on purpose: a blanket digit veto would flag every framing
#: sentence that names a year or a standard designation (`ГОСТ Р 70177—2022`, `2010–2013`), which
#: is most of the measured class.
_V2_BARE_NUMBER_OBJECT_RE = re.compile(
    r"\bthe\s+\d[\d.,]*(?:\s+[^\s.]{1,20}){0,2}\s+"
    r"(?:figure|value|result|number|reading|rate|total|count|score|record)\b",
    re.IGNORECASE,
)

#: A COMMA + CONTRAST conjunction: the common compound shape where a framing clause carries a
#: second, independent, assertive clause — "…ist in den gelieferten Unterlagen nicht enthalten,
#: aber der Filter muss wöchentlich getauscht werden." The framing half is not a licence for the
#: fact half, so the whole sentence must carry a citation. Frozen positives use ", and" / bare
#: "jedoch" / "однако" mid-clause and are unaffected.
_V2_CONTRAST_CLAUSE_RE = re.compile(
    r",\s*(?:but|yet|however|though|aber|jedoch|doch|sondern|pero|sin\s+embargo|но|однако)\b",
    re.IGNORECASE,
)


def _v2_asserts_a_value(sentence: str) -> bool:
    """The value veto as the NEW framing patterns read it: the legacy range/delta/enumeration
    shapes, a single measured value (a number carrying a unit), a bare number that is the OBJECT
    of the absence predicate, and a comma+contrast second clause."""
    if _asserts_a_value(sentence):
        return True
    if _V2_BARE_NUMBER_OBJECT_RE.search(sentence) or _V2_CONTRAST_CLAUSE_RE.search(sentence):
        return True
    # Deliberately NOT designation-masked: `_DESIGNATION_TOKEN_RE` reads `2.5` in "the 2.5 MPa
    # figure" as a dotted designation and blanks it, which is exactly the value this arm exists
    # to see. A designation followed by a UNIT token is not a shape this corpus produces, and
    # over-firing is fail-safe (it only means "cite it").
    return bool(_V2_MEASURED_VALUE_RE.search(sentence))


def _is_v2_framing(sentence: str) -> bool:
    """A profile-v2 framing/absence sentence: a source SUBJECT + an absence PREDICATE in the
    same sentence, in either order, and no value assertion of its own."""
    if _v2_asserts_a_value(sentence):
        return False
    return any(
        subject.search(sentence) and predicate.search(sentence)
        for subject, predicate in _V2_FRAMING_PAIRS
    )


#: Dotted numeric designations (ГОСТ 12.1.005.) — a trailing period after one never
#: ends a sentence (pinned example).
_DESIGNATION_RE = re.compile(r"\d+(?:\.\d+)+")

#: Lowercased abbreviation cores (token with trailing punctuation/quotes stripped)
#: after which a period never splits. Single alphabetic letters (initials, "т.",
#: units like "m.", RU "г.") are guarded by a general rule below.
_ABBREVIATIONS = frozenset(
    {
        "т.е",
        "т.к",
        "т.д",
        "т.п",
        "см",
        "рис",
        "табл",
        "стр",
        "гл",
        "разд",
        "пп",
        "ст",
        "им",
        "проч",
        "тыс",
        "млн",
        "млрд",
        "e.g",
        "i.e",
        "vs",
        "cf",
        "fig",
        "eq",
        "no",
        "vol",
        "pp",
        "approx",
        "ca",
    }
)


#: OI-246 — the AMBIGUOUS abbreviation tier. Unlike ``_ABBREVIATIONS`` (which never ends a
#: sentence) each core here CAN legitimately end one: a name/title abbreviation is usually
#: followed by the rest of the name ("Mount St. Helens", "ул. Ленина") but "…on Main St."
#: does end a sentence, and "etc." / "и др." routinely do. A period after one of these
#: therefore splits ONLY when the FOLLOWING token is a clear sentence opener
#: (:data:`_SENTENCE_OPENERS`). Anything else — a proper noun, a digit, a quoted title — is
#: read as a continuation.
#:
#: Measured trigger: the session-53 re-demonstration cut "The 1980 eruption of Mount St." /
#: "Helens was significant…" apart, and ``citation_check`` rejected both halves (the real
#: sentence's ``[n]`` sat at its end) — 5 of 20 rejections, driving s53-07 and s53-10 to
#: flagged/regen. See ``eval/reports/session-53/redemo/census/fr-r4.md``.
_AMBIGUOUS_ABBREVIATIONS = frozenset(
    {
        # EN name/title abbreviations
        "st",
        "mt",
        "dr",
        "mr",
        "mrs",
        "ms",
        "prof",
        # sentence-terminal-capable enumeration closers (moved OUT of the hard tier: they
        # never splitting was itself under-strict — "…, etc. The valve failed." hid an
        # uncited sentence from the check)
        "etc",
        "др",
        # RU address/designation abbreviations
        "ул",
        "просп",
    }
)

#: Words that clearly OPEN a new sentence. Only these re-admit a split after an ambiguous
#: abbreviation, so the rule stays conservative: an unrecognised follower keeps the two
#: fragments joined. Direction of error (OI-246 review, session 54): this removes the
#: measured over-strictness class, but it carries a BOUNDED residual leniency — for the
#: ambiguous abbreviations only, an uncited head can stay joined to a cited follower whose
#: first word is a non-opener ("…on Main St. Petrov's report confirms the failure [1]."
#: passes as one cited sentence). A wholly uncited pair still fails. The pre-existing hard
#: tier has the same property unconditionally, so this tier is strictly stricter than what
#: the codebase already accepted; every opener below is a function word that cannot be part
#: of a personal, mountain or street name. Compared case-insensitively; ``_SPLIT_RE``
#: already guarantees the follower is capitalised.
_SENTENCE_OPENERS = frozenset(
    {
        # EN
        "the",
        "this",
        "that",
        "these",
        "those",
        "it",
        "its",
        "there",
        "they",
        "we",
        "he",
        "she",
        "a",
        "an",
        "in",
        "on",
        "at",
        "for",
        "from",
        "by",
        "if",
        "when",
        "while",
        "after",
        "before",
        "during",
        "each",
        "such",
        "both",
        "all",
        "however",
        "therefore",
        "thus",
        "also",
        "additionally",
        "moreover",
        "according",
        "based",
        # RU
        "это",
        "этот",
        "эта",
        "эти",
        "он",
        "она",
        "они",
        "в",
        "во",
        "на",
        "при",
        "для",
        "по",
        "из",
        "до",
        "после",
        "если",
        "когда",
        "однако",
        "поэтому",
        "также",
        "таким",
        "кроме",
        "согласно",
    }
)

_FIRST_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)

#: ---------------------------------------------------------------------------------------
#: PROFILE v2 splitter tiers (session 90, OI-420; Fable round-1 MINOR-2). Each is anchored on a
#: fragment the frozen arms actually produced, and each is a SUPPRESSION of a split — i.e. it
#: joins an over-split pair back into ONE checkable sentence. Direction of error: a suppression
#: can hide an uncited sentence behind a cited neighbour, so every tier below is narrow, and the
#: tiers that CAN end a sentence go to the ambiguous tier rather than the hard one.
#:
#: New HARD-tier cores (a period after one never ends a sentence). ONE member: `bzw.` (German
#: "respectively"; frozen: "via ATIS, D-ATIS bzw. …", "Projektionen bzw. …"), which is a
#: conjunction and cannot close a German sentence. `usw.`/`etc.`-shaped closers are deliberately
#: NOT here — they END sentences routinely, which is why OI-246 moved `etc` OUT of the hard tier.
_V2_ABBREVIATIONS = frozenset({"bzw"})

#: New AMBIGUOUS-tier cores (OI-246 semantics: a period after one splits only when the FOLLOWER
#: is a pinned sentence opener). ⚠ `_SENTENCE_OPENERS` carries EN and RU openers ONLY, so for a
#: DE or ES follower this tier NEVER re-admits a split: for those languages it is effectively the
#: hard tier, and that is why only ENGLISH bibliographic finals are admitted here.
#:
#: ⚠ `долл`/`руб` are DELIBERATELY NOT ADMITTED, against the session-90 plan's own list. The
#: OI-181 P2 rejoin review (Fable MAJOR 2, `tests/unit/synth/test_lint_abbreviation_rejoin.py`
#: `TestSentenceFinalCapableAbbreviationsAreNotInTheTable`) measured exactly this shape and ruled
#: the other way: `долл.`/`руб.`/`гг.` are routinely SENTENCE-FINAL and the RU opener veto is
#: weak, because a Russian sentence typically opens with a capitalised NOUN rather than a
#: function word. Admitting them merges "Стоимость составила 500 руб." into the CITED sentence
#: behind it and silences a genuinely uncited head — the fail-open direction, demonstrated by
#: those two tests turning red when they were tried here. The frozen `долл.` fragment therefore
#: stays split under v2 and is reported as such in the counterfactual.
_V2_AMBIGUOUS_ABBREVIATIONS = frozenset({"res", "comm"})

#: Dotted initials on the token CORE, with the dots intact: `А.С.`, `U.K.`, `U.S.`, `H.J.`, `p.m.`.
#: Read in the AMBIGUOUS tier (round-1 MAJOR-B(b)), so the split is re-admitted before a pinned
#: sentence opener. ⚠ The opener gap noted above applies here too: `_SENTENCE_OPENERS` is EN/RU
#: only, so a DE or ES follower never re-admits the split after a dotted initial either.
_V2_DOTTED_INITIALS_RE = re.compile(r"(?:[^\W\d_]\.){1,4}", re.UNICODE)

#: Month names (de/es/ru + en) that make a preceding bare `\d{1,2}.` an ORDINAL DATE rather than
#: a sentence end. MONTH-ANCHORED on purpose (MINOR-2 b): a blanket "digit-period never splits"
#: would merge "…is 24. The valve failed [1]." into one cited sentence — the OI-246 fail-open.
_V2_MONTH_NAMES = frozenset(
    {
        # de
        "januar",
        "februar",
        "märz",
        "maerz",
        "april",
        "mai",
        "juni",
        "juli",
        "august",
        "september",
        "oktober",
        "november",
        "dezember",
        # es
        "enero",
        "febrero",
        "marzo",
        "abril",
        "mayo",
        "junio",
        "julio",
        "agosto",
        "septiembre",
        "setiembre",
        "octubre",
        "noviembre",
        "diciembre",
        # ru (nominative + genitive, which is the dated form)
        "январь",
        "января",
        "февраль",
        "февраля",
        "март",
        "марта",
        "апрель",
        "апреля",
        "май",
        "мая",
        "июнь",
        "июня",
        "июль",
        "июля",
        "август",
        "августа",
        "сентябрь",
        "сентября",
        "октябрь",
        "октября",
        "ноябрь",
        "ноября",
        "декабрь",
        "декабря",
        # en
        "january",
        "february",
        "march",
        "june",
        "july",
        "october",
        "december",
    }
)

#: Quote pairs whose OPENER, still unclosed at the candidate split, suppresses it — but only
#: while the matching CLOSER exists later in the SAME paragraph (MINOR-2 e: unbounded, one
#: unclosed quote would swallow the whole paragraph into a single sentence that a trailing `[n]`
#: then covers).
_V2_QUOTE_PAIRS = (("«", "»"), ("“", "”"))


def _v2_is_month_anchored_ordinal(core: str, suffix: str) -> bool:
    """`22.` + `Mai` — an ordinal date, not a sentence end."""
    if not (core.isdigit() and len(core) <= 2):
        return False
    m = _FIRST_WORD_RE.match(suffix.lstrip("«“\"'([* \t"))
    return m is not None and m.group(0).lower() in _V2_MONTH_NAMES


def _v2_quote_still_open(prefix: str, suffix: str) -> bool:
    """An opening «/“ is unclosed at the split AND **its own** closer stands later.

    ⚠ Round-1 review MAJOR-B(c): the first cut asked only whether a closer appeared anywhere in
    the rest of the paragraph, so a genuinely unclosed quote plus ANY later quoted phrase swallowed
    every sentence in between into one (3 → 1 on the probe). The closer must belong to THIS opener,
    i.e. occur before the paragraph's next opener of the same pair.
    """
    for opener, closer in _V2_QUOTE_PAIRS:
        if prefix.count(opener) <= prefix.count(closer):
            continue
        if closer in suffix.split(opener, 1)[0]:
            return True
    return False


@dataclass(frozen=True)
class CitationCheckResult:
    ok: bool
    unresolved_refs: list[int] = field(default_factory=list)
    uncited_sentences: list[str] = field(default_factory=list)
    #: Residual ``[[…]]`` spans found OUTSIDE a tension-callout blockquote and outside code
    #: fences (OI-216(a)). Non-empty means the answer carries claim-store dialect the ``[n]``
    #: contract forbids, so ``ok`` is False even when every sentence is otherwise cited.
    #: Appended LAST and defaulted, so existing constructors/comparisons are unaffected.
    dialect_markers: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Sentence:
    """One checkable sentence: reported text + exact span in the original Markdown.

    For wrapped paragraphs ``text`` is the space-joined form (line-wrap tolerant)
    while the span covers the original characters including interior newlines; for
    table data rows ``text`` is the cell content joined by spaces while the span
    covers the whole raw row (so removal deletes the row, pipes included).

    ``exempt`` marks a sentence exempt from the ``[n]`` requirement for a STRUCTURAL
    reason its own text can't reveal — a ``:``-terminated lead-in whose citation lives
    in the following list/table rows (OI-28 D2a). Text-only exemptions (headings,
    questions, bold labels, framing prose) stay in :func:`_exempt`.

    ``first_in_block`` is True only for the FIRST sentence of a paragraph or list item
    (never for a table data row). It is what keeps the OI-215 ``.``-terminated lead-in
    exemption from reaching a trailing sentence inside a multi-sentence bullet.
    """

    text: str
    start: int
    end: int
    exempt: bool = False
    first_in_block: bool = False


def _is_fence_delimiter(stripped: str) -> bool:
    return stripped.startswith(("```", "~~~"))


def _is_table_delimiter(stripped: str) -> bool:
    """GFM delimiter row: only pipes, dashes, colons and blanks, with a dash."""
    return "-" in stripped and not (set(stripped) - set("|-: \t"))


def _strip_code_fences(markdown: str) -> str:
    """Blank out fenced code blocks, preserving line structure."""
    out: list[str] = []
    in_fence = False
    for line in markdown.splitlines():
        if _is_fence_delimiter(line.lstrip()):
            in_fence = not in_fence
            out.append("")
            continue
        out.append("" if in_fence else line)
    return "\n".join(out)


def _opens_a_sentence(suffix: str) -> bool:
    """True when ``suffix`` (the text after the candidate split) clearly OPENS a new
    sentence, i.e. its first word is one of the pinned function-word openers (OI-246)."""
    m = _FIRST_WORD_RE.match(suffix.lstrip("«“\"'([ \t"))
    return m is not None and m.group(0).lower() in _SENTENCE_OPENERS


def _no_split_after(prefix: str, suffix: str = "") -> bool:
    """True when the terminator ending ``prefix`` belongs to an abbreviation,
    an initial/single letter, or a dotted numeric designation — not a sentence end.

    ``suffix`` is the text FOLLOWING the candidate split. It matters only for the
    ambiguous abbreviation tier (:data:`_AMBIGUOUS_ABBREVIATIONS`, OI-246), whose members
    can also end a sentence: there the split is kept only when the follower clearly opens
    a new sentence. Defaulted so the historical one-argument contract still holds for the
    unambiguous tiers.

    Under profile ``"v2"`` (session 90, OI-420) FIVE further tiers apply, each anchored on a
    fragment the frozen session-88 arms produced. Two are HARD suppressions — ``*`` is stripped on
    the LEFT with the other openers before the single-letter test (so ``**D.`` reads as the initial
    it is, while ``**A**.`` still ends a sentence), and a bare one-or-two-digit core followed by a
    MONTH NAME is an ordinal date. One is bounded — an unclosed «…»/“…” whose OWN closer stands
    later in the paragraph holds the sentence open. Two are AMBIGUOUS, i.e. they re-admit the split
    before a pinned sentence opener: a dotted-initials core (``А.С.``, ``U.K.``, ``p.m.``) and
    :data:`_V2_AMBIGUOUS_ABBREVIATIONS` (``Res.``, ``Comm.``). ``bzw.`` is the one new hard-tier
    core. The v1 path is byte-unchanged.
    """
    m = _LAST_TOKEN_RE.search(prefix)
    if m is None:
        return True
    v2 = _v2()
    raw = m.group(1)
    # ⚠ Round-1 review MAJOR-B(a): `*` is stripped on the LEFT ONLY. The frozen shape
    # (`**D. Wineland**`) needs the left strip alone; stripping the RIGHT turned `**A**.` and
    # `**No**.` into the cores `a`/`no` and suppressed a real sentence end — a bold one-word
    # answer closing a sentence is a routine model shape, and the next sentence's `[n]` then
    # covered the uncited head.
    token = raw.rstrip(".!?…»”\"'").lstrip("«“\"'([" + ("*" if v2 else ""))
    if not token:
        return False
    core = token.lower()
    if len(core) == 1 and core.isalpha():
        return True
    if core in _ABBREVIATIONS:
        return True
    if core in _AMBIGUOUS_ABBREVIATIONS:
        return not _opens_a_sentence(suffix)
    if v2:
        if core in _V2_ABBREVIATIONS:
            return True
        if _v2_is_month_anchored_ordinal(core, suffix):
            return True
        if _v2_quote_still_open(prefix, suffix):
            return True
        # ⚠ Round-1 review MAJOR-B(b): dotted initials are an AMBIGUOUS tier, not a hard one.
        # `U.S.`, `U.K.`, `p.m.`, `a.m.` are routinely SENTENCE-FINAL, and the hard tier joined
        # "…relocated to the U.S." onto the cited sentence behind it. This is the same OI-181 P2
        # argument that refuses `долл`/`руб` below, applied to the tier that was written first.
        dotted = raw.lstrip("«“\"'([*").rstrip("»”\"')]*")
        if _V2_DOTTED_INITIALS_RE.fullmatch(dotted) or core in _V2_AMBIGUOUS_ABBREVIATIONS:
            return not _opens_a_sentence(suffix)
    return bool(_DESIGNATION_RE.fullmatch(core))


def _sentence_spans(paragraph: str) -> list[tuple[int, int]]:
    """Sentence spans within ``paragraph`` per the pinned RU-safe rule."""
    spans: list[tuple[int, int]] = []
    prev = 0
    for m in _split_re().finditer(paragraph):
        if _no_split_after(paragraph[: m.start()], paragraph[m.end() :]):
            continue
        spans.append((prev, m.start()))
        prev = m.end()
    spans.append((prev, len(paragraph)))
    return spans


def split_sentences(paragraph: str) -> list[str]:
    """Split one prose paragraph with the pinned RU-safe rule + abbreviation guard."""
    parts = [paragraph[a:b].strip() for a, b in _sentence_spans(paragraph)]
    return [p for p in parts if p]


def _split_segments(segments: list[tuple[str, int]]) -> list[_Sentence]:
    """Sentence-split a paragraph given as (stripped line, original offset) segments,
    mapping each sentence back to its exact span in the original Markdown."""
    text = " ".join(seg for seg, _ in segments)
    orig: list[int] = []
    for j, (seg, start) in enumerate(segments):
        if j:
            orig.append(-1)  # joiner space; never a stripped-sentence endpoint
        orig.extend(range(start, start + len(seg)))
    out: list[_Sentence] = []
    for a, b in _sentence_spans(text):
        while a < b and text[a].isspace():
            a += 1
        while b > a and text[b - 1].isspace():
            b -= 1
        if a >= b:
            continue
        out.append(_Sentence(text[a:b], orig[a], orig[b - 1] + 1, first_in_block=not out))
    return out


#: ---------------------------------------------------------------------------------------
#: PROFILE v2 (session 90, OI-420; Fable round-1 MAJOR-2) — DISPLAY MATH as a checkable unit.
#:
#: Three shapes: a line that is `$$` (or `\[` / `\]`) ALONE opening a block closed by its twin,
#: and the one-line forms `$$ … $$` / `\[ … \]`. The block is emitted as ONE `_Sentence` whose
#: text is the block and whose span covers it whole — exactly the table-DATA-ROW treatment
#: (a data row is checkable content; only the structural header and delimiter rows are exempt).
#:
#: It is NOT exempt: `$$ P_{max} = 2.5\\,\\text{MPa} $$` is a bare uncited value, so "display math
#: is structural" would have been a fail-OPEN on invariant 1. What v2 changes is that the block
#: is judged AS A BLOCK instead of being glued into the surrounding paragraph and fragmented by
#: the prose splitter, and that a `:`-terminated lead-in above it can be exempt — but ONLY when
#: the block itself carries a `[n]` (:func:`_math_block_after`).
_MATH_ONE_LINE_RE = re.compile(r"^\$\$(?P<b>.*)\$\$$|^\\\[(?P<c>.*)\\\]$")
_MATH_OPENERS = {"$$": "$$", "\\[": "\\]"}


def _math_block_ranges(lines: list[tuple[str, int]]) -> dict[int, tuple[int, str]]:
    """``{first line index: (last line index, block text)}`` for every display-math block.

    Code fences are honoured (a `$$` inside a fence is quoted evidence, never a unit). An
    UNTERMINATED opener is not a block at all — the lines fall through to ordinary paragraph
    handling, which is the v1 reading and the conservative one.
    """
    out: dict[int, tuple[int, str]] = {}
    in_fence = False
    i = 0
    while i < len(lines):
        stripped = lines[i][0].strip()
        if _is_fence_delimiter(stripped):
            in_fence = not in_fence
            i += 1
            continue
        if in_fence:
            i += 1
            continue
        one = _MATH_ONE_LINE_RE.match(stripped)
        if one is not None:
            body = one.group("b") if one.group("b") is not None else one.group("c")
            if body.strip():
                out[i] = (i, stripped)
                i += 1
                continue
        closer = _MATH_OPENERS.get(stripped)
        if closer is not None:
            for j in range(i + 1, len(lines)):
                inner = lines[j][0].strip()
                if _is_fence_delimiter(inner):
                    break
                if inner == closer:
                    body = " ".join(
                        lines[k][0].strip() for k in range(i + 1, j) if lines[k][0].strip()
                    )
                    if body:
                        out[i] = (j, f"{stripped} {body} {closer}")
                        i = j
                    break
        i += 1
    return out


def _math_block_after(lines: list[tuple[str, int]], char_end: int) -> str | None:
    """The display-math block that is the next CONTENT after ``char_end``, or None.

    Blank lines are skipped, exactly as :func:`_next_content_line` does; a bold pseudo-header is
    NOT skipped here (the OI-215 shape-1 lookahead is a list/table rule and is left alone).
    """
    idx = -1
    for j, (_, off) in enumerate(lines):
        if off <= char_end - 1:
            idx = j
        else:
            break
    blocks = _math_block_ranges(lines)
    for j in range(idx + 1, len(lines)):
        if not lines[j][0].strip():
            continue
        block = blocks.get(j)
        return block[1] if block is not None else None
    return None


def _extract_sentences(markdown: str) -> list[_Sentence]:
    """Yield checkable sentences with original-Markdown spans.

    Skips code fences, headings, blockquotes, horizontal rules and structural table
    rows (header + delimiter); list items are split with their marker excluded from
    the sentence text but a data row's span covers the whole row.
    """
    lines: list[tuple[str, int]] = []
    pos = 0
    for raw in markdown.splitlines(keepends=True):
        line = raw.rstrip("\r\n")
        lines.append((line, pos))
        pos += len(raw)

    sentences: list[_Sentence] = []
    para: list[tuple[str, int]] = []

    def flush() -> None:
        if para:
            sentences.extend(_split_segments(para))
            para.clear()

    math_blocks = _math_block_ranges(lines) if _v2() else {}
    skip_until = -1

    in_fence = False
    for i, (line, off) in enumerate(lines):
        stripped = line.strip()
        if i <= skip_until:
            continue
        if _is_fence_delimiter(stripped):
            in_fence = not in_fence
            flush()
            continue
        if in_fence:
            continue
        block = math_blocks.get(i)
        if block is not None:
            # v2: ONE checkable unit spanning the whole block (see _math_block_ranges).
            flush()
            last, text = block
            lead = len(line) - len(line.lstrip())
            last_line, last_off = lines[last]
            sentences.append(_Sentence(text, off + lead, last_off + len(last_line)))
            skip_until = last
            continue
        if not stripped:
            flush()
            continue
        if stripped.startswith(("#", ">")) or re.fullmatch(r"[-*_]{3,}", stripped):
            flush()
            continue
        lead = len(line) - len(line.lstrip())
        if stripped.startswith("|"):
            flush()
            if _is_table_delimiter(stripped):
                continue
            nxt = lines[i + 1][0].strip() if i + 1 < len(lines) else ""
            if _is_table_delimiter(nxt):
                continue  # header row (structural, exempt)
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            content = " ".join(c for c in cells if c)
            if content:
                sentences.append(_Sentence(content, off + lead, off + lead + len(stripped)))
            continue
        marker = _LIST_MARKER_RE.match(stripped)
        if marker:
            flush()
            item = stripped[marker.end() :]
            if item:
                segs = _split_segments([(item, off + lead + marker.end())])
                if len(segs) == 1:
                    # Single-sentence item: extend the span to the line start so a strip
                    # removes the whole bullet (marker + indentation) — never leaving a
                    # dangling "- " marker behind (OI-28 minor).
                    only = segs[0]
                    segs = [
                        _Sentence(
                            only.text,
                            off,
                            only.end,
                            exempt=only.exempt,
                            first_in_block=only.first_in_block,
                        )
                    ]
                sentences.extend(segs)
            continue
        if _is_bold_label(stripped):
            # OI-215 shape 3: a bold pseudo-header ALONE on its line is structural, like a
            # `#` heading — it must break the paragraph. Before this, the paragraph joiner
            # glued `**Меры защиты**` to the next line's prose into ONE sentence, which
            # `_is_bold_label` (whole-sentence bold span) could no longer recognise, so a
            # strip of the uncited prose deleted the section header with it (s32-s09-2).
            # Dropping it here is exactly equivalent for the check itself: standing alone it
            # was already exempt via `_exempt`; what changes is that the PROSE is now judged
            # on its own merits and the header survives `strip_and_flag`.
            flush()
            continue
        para.append((stripped, off + lead))
    flush()
    return _tag_colon_lead_ins(sentences, lines)


#: How many consecutive ``**Bold header**``-only lines the lead-in lookahead may skip
#: before it gives up. One is the measured shape (s32-s08/s32-s10); the bound exists so a
#: run of bold labels can never carry an exemption an arbitrary distance down the answer.
_MAX_SKIPPED_HEADER_LINES = 2

#: Word ceiling on the ``.``-terminated lead-in (OI-215 shape 2), counted on the clause
#: AFTER any ``**Label:**`` prefix. A lead-in is short by nature; s32-s03's clause is 10
#: words. Full-length prose above a cited list is prose, and stays flagged.
_MAX_LEAD_IN_WORDS = 14

_DIGIT_RE = re.compile(r"\d")


def _next_content_line(lines: list[tuple[str, int]], char_end: int) -> tuple[str, bool]:
    """The first non-blank, non-``**Bold header**`` line starting after ``char_end``.

    Returns ``(stripped line, crossed_bold_header)``. Bold-label-only lines are SKIPPED
    (up to ``_MAX_SKIPPED_HEADER_LINES``) because the model routinely writes
    ``lead-in:`` / ``**Мощность**`` / list — the header sits between a lead-in and the
    cited block that carries its evidence (OI-215 shape 1). ``crossed_bold_header`` reports
    whether one was skipped; the ``.``-terminated rule uses it as structural evidence that
    the sentence introduces a SECTION.
    """
    idx = -1
    for j, (_, off) in enumerate(lines):
        if off <= char_end - 1:
            idx = j
        else:
            break
    crossed = False
    skipped = 0
    for j in range(idx + 1, len(lines)):
        s = lines[j][0].strip()
        if not s:
            continue
        if _is_bold_label(s) and skipped < _MAX_SKIPPED_HEADER_LINES:
            crossed = True
            skipped += 1
            continue
        return s, crossed
    return "", crossed


def _leads_a_block(nxt: str) -> bool:
    """True when the following content line is a list item or a table row."""
    return bool(nxt) and bool(_LIST_MARKER_RE.match(nxt) or nxt.startswith("|"))


def _leads_a_cited_math_block(lines: list[tuple[str, int]], char_end: int) -> bool:
    """v2 only: the next content is a display-math block that CARRIES a ``[n]``.

    The `[n]` requirement is the whole rule (Fable round-1 MAJOR-2). A list/table below a
    `:`-lead-in is exempted unconditionally because its rows are themselves checked; a math block
    is checked too, so the lead-in above an UNCITED block gains nothing and both stay flagged —
    which is the reading the frozen arms produce and the one this lane deliberately does not
    "fix".
    """
    if not _v2():
        return False
    block = _math_block_after(lines, char_end)
    return block is not None and bool(_CITE_RE.search(block))


def _is_dot_lead_in(sentence: _Sentence, nxt: str, crossed_bold_header: bool) -> bool:
    """A ``.``-terminated section lead-in whose evidence lives in the block below it.

    OI-215 shape 2 (s32-s03). ``_tag_colon_lead_ins`` requires a ``:``-terminated sentence,
    so this whole family was never examined; its removal orphaned the following bullet.
    The extension is deliberately NARROW — every condition below must hold:

    * it is the FIRST sentence of its paragraph or bullet (never a trailing sentence
      inside a multi-sentence bullet, which would otherwise inherit the next bullet as its
      "following block");
    * it ends in ``.``, carries no ``[n]`` of its own, contains no digit and trips no
      ``_asserts_a_value`` shape — a sentence stating a value is a citable fact however it
      is positioned;
    * the clause (after any ``**Label:**`` prefix) is at most ``_MAX_LEAD_IN_WORDS`` words;
    * it is STRUCTURALLY marked as a lead-in: it wears a ``**Label:**`` prefix, or a bold
      pseudo-header line stands between it and the content below;
    * and the content below is a list/table row or a line that actually carries a ``[n]``.

    The negative twins in ``tests/unit/retrieval/test_post_checks_lead_ins.py`` pin each
    condition: a value-bearing labelled sentence, a plain uncited fact above cited prose,
    and a full-length labelled assertion above a cited list all stay flagged.
    """
    text = sentence.text.strip()
    if not sentence.first_in_block or not text.endswith("."):
        return False
    if _CITE_RE.search(text) or _DIGIT_RE.search(text) or _asserts_a_value(text):
        return False
    clause = _strip_bold_label_prefix(text)
    if clause is None and not crossed_bold_header:
        return False
    if len((clause or text).split()) > _MAX_LEAD_IN_WORDS:
        return False
    return _leads_a_block(nxt) or bool(_CITE_RE.search(nxt))


def _tag_colon_lead_ins(
    sentences: list[_Sentence], lines: list[tuple[str, int]]
) -> list[_Sentence]:
    """Mark lead-in sentences exempt (OI-28 D2a, extended by OI-215).

    A sentence ending in ``:`` whose next content line is a list item or a table row is a
    lead-in — its supporting citation lives in the following (cited) block, so it must not
    itself be flagged uncited. Scoped narrowly: only when a list/table follows. The
    lookahead now steps over ``**Bold header**``-only lines (OI-215 shape 1: the model
    writes lead-in / bold section header / list, and the header hid the list from the
    rule). The ``.``-terminated form is handled by :func:`_is_dot_lead_in` (shape 2).
    """
    if not sentences:
        return sentences
    out: list[_Sentence] = []
    for s in sentences:
        if not s.exempt:
            nxt, crossed = _next_content_line(lines, s.end)
            colon_lead_in = s.text.rstrip().endswith(":") and (
                _leads_a_block(nxt) or _leads_a_cited_math_block(lines, s.end)
            )
            if colon_lead_in or _is_dot_lead_in(s, nxt, crossed):
                out.append(
                    _Sentence(s.text, s.start, s.end, exempt=True, first_in_block=s.first_in_block)
                )
                continue
        out.append(s)
    return out


#: A bold pseudo-label opening a sentence, WITH its colon: ``**Label:** clause`` or
#: ``**Label**: clause``. The label body carries no ``*`` and no line break, and at least one
#: character of clause must follow.
_BOLD_LABEL_PREFIX_RE = re.compile(r"^\s*\*\*(?![\s*])[^*\n]{1,120}?(?::\*\*|\*\*:)[ \t]+(?=\S)")


def _is_bold_label(sentence: str) -> bool:
    """A GFM pseudo-header: the whole sentence is ONE bold span (``**Label**`` /
    ``**Label:**``) with no prose outside the ``**`` fence (OI-28 D2b)."""
    t = sentence.strip()
    if t.endswith(":"):
        t = t[:-1].rstrip()
    if len(t) <= 4 or not (t.startswith("**") and t.endswith("**")):
        return False
    inner = t[2:-2]
    return bool(inner.strip()) and "**" not in inner


def _is_disagreement_framing(sentence: str) -> bool:
    """A source/standard DISAGREEMENT or VARIANCE framing sentence, order-insensitively.

    Session-32 Block-3 (S3b cause 2a/2c/2d). The regex framing patterns are written
    subject-first (``\\bsources?\\b.*conflict``), so "Conflicting sources exist regarding …"
    missed purely on word order. This pair test requires BOTH a corpus/standard subject and
    a disagreement/variance predicate anywhere in the same sentence, in either order — which
    also admits the RU «в различных источниках указывается по-разному» / «варьируется в
    зависимости от источника» vocabulary the RU patterns lacked.

    Both halves are mandatory, so the two shapes the OI-28 negative tests pin stay flagged:
    a physical conflict with no corpus subject ("The two gauges produced conflicting
    readings.") and a corpus subject with no disagreement predicate ("The two standards
    require six hours.").

    A VALUE-ASSERTION VETO (``_asserts_a_value``, Fable review MAJOR) overrides the pairing:
    a sentence naming a range, a delta or an enumeration of values is asserting a fact
    however it is framed, and must carry a citation. The veto is scoped to THIS pairing —
    the legacy ``_FRAMING_PATTERNS`` are untouched, so "The provided sources contain
    conflicting values for the flow rate, ranging from 118 to 120 L/s" keeps the exemption
    OI-28 gave it.

    **Accepted heuristic limit.** A pure-prose fact carrying a corpus word, a variance verb
    and no digits or spelled-out unit value — "the documents vary in their treatment of the
    setpoint" — still escapes the veto. Closing that needs sentence-level semantics, not a
    regex; the shape is framing far more often than fact, and the regen belt plus the human
    reviewer remain downstream of it.
    """
    return bool(
        _DISAGREEMENT_SUBJECT.search(sentence)
        and _DISAGREEMENT_TRIGGER.search(sentence)
        and not _asserts_a_value(sentence)
    )


def _is_framing(sentence: str) -> bool:
    """A multi-source framing / abstention sentence (composer rule 4) — states corpus
    silence or a source conflict, asserts no citable fact of its own (OI-28 D2c).

    Profile v2 adds the four-language subject-anchored, value-vetoed pairs of
    :func:`_is_v2_framing`; v1 is the pre-session-90 predicate byte for byte."""
    if any(p.search(sentence) for p in _FRAMING_PATTERNS) or _is_disagreement_framing(sentence):
        return True
    return _v2() and _is_v2_framing(sentence)


def _strip_bold_label_prefix(sentence: str) -> str | None:
    """The clause after a ``**Label:**`` / ``**Label**:`` lead-in, or None if there is none.

    Session-32 Block-3 (S3b cause 2e). ``_tag_colon_lead_ins`` only fires on a sentence that
    ENDS in ``:``; a bold label and its clause written on one line ("**Maximum Set-Point
    Temperature:** The maximum set-point temperature varies by source …") is a SINGLE
    sentence with a mid colon, so the lead-in was never recognised and the whole thing —
    label included — was stripped. A colon is required (a bold span with no colon is
    emphasis, not a label), and only the CLAUSE is re-tested, for framing alone (see
    ``_exempt``).
    """
    m = _BOLD_LABEL_PREFIX_RE.match(sentence)
    if m is None:
        return None
    rest = sentence[m.end() :].strip()
    return rest or None


#: A bold pseudo-label closed with a PERIOD rather than a colon: ``**Conversion note.** clause``
#: (session 90, OI-420). Deliberately a SEPARATE pattern from `_BOLD_LABEL_PREFIX_RE`, read at
#: exactly ONE site (:func:`_label_clause_for_framing`): `_strip_bold_label_prefix` also feeds
#: `_is_dot_lead_in`, whose lead-in exemption is structural and must not widen.
_BOLD_DOT_LABEL_PREFIX_RE = re.compile(
    r"^\s*\*\*(?![\s*])(?P<label>[^*\n]{1,120}?)\.\*\*[ \t]+(?=\S)"
)

#: Word ceiling on a `**Label.**` label (Fable round-1 MINOR-3: "the label must be short").
_MAX_DOT_LABEL_WORDS = 4


def _label_clause_for_framing(sentence: str) -> str | None:
    """The clause after a bold label prefix, for the FRAMING re-test in :func:`_exempt`.

    v1: the ``**Label:**`` colon form alone (:func:`_strip_bold_label_prefix`).

    v2 additionally accepts the ``**Label.**`` PERIOD form when the label is SHORT (at most
    :data:`_MAX_DOT_LABEL_WORDS` words) and carries NO digit. The contract of MINOR-3 is kept
    exactly: the clause is re-tested for FRAMING ONLY, never exempted outright, so the review's
    own example — ``**TLS 1.2 (RFC 5246)** removed DES cipher suites.`` — stays flagged (it is a
    bold-led FACT, and its label carries digits besides).
    """
    clause = _strip_bold_label_prefix(sentence)
    if clause is not None or not _v2():
        return clause
    m = _BOLD_DOT_LABEL_PREFIX_RE.match(sentence)
    if m is None:
        return None
    label = m.group("label")
    # ⚠ Round-1 review MINOR-A: the digit gate alone let `**Six hours.**` through — a spelled-out
    # value + unit, the very shape `_VALUE_ASSERTION_PATTERNS` vetoes. A label that asserts a value
    # is not a label; strip it and the sentence would read as pure framing.
    if _DIGIT_RE.search(label) or len(label.split()) > _MAX_DOT_LABEL_WORDS:
        return None
    if _v2_asserts_a_value(label):
        return None
    rest = sentence[m.end() :].strip()
    return rest or None


def _exempt(sentence: str) -> bool:
    """Sentences the citation requirement does not apply to (pinned list)."""
    if sentence.rstrip("»”\"')").endswith("?"):
        return True
    # OI-260: script-agnostic. ``[A-Za-zА-Яа-яЁё]`` exempted every Han/Arabic/Greek sentence
    # unconditionally — a silent fail-open in the plane invariant 1 governs (D4 §1.8).
    if not lang.has_letters(sentence):
        return True
    # OI-260: an unspaced Han paragraph whitespace-splits to ONE token and slid under the
    # <4 floor. ``word_units`` counts a Han run as ceil(n / chars_per_word) units and is
    # identical to ``len(text.split())`` on Latin/Cyrillic/Arabic text. It expands runs of
    # KNOWN unspaced scripts only — Thai/kana-only/Khmer map to Script.OTHER and are still
    # one unit, i.e. still exempt (documented residual OI-263, pinned by
    # tests/unit/retrieval/test_post_checks_third_script.py).
    # OI-263 (W8-3 lane Z): the fail-SAFE floor, evaluated on the citation-STRIPPED
    # sentence (a citation marker carries Latin letters and would take a Thai sentence out
    # of the all-OTHER class) and BEFORE the word-unit count. A sentence of >= 8 letters,
    # ALL in Script.OTHER, with no whitespace-script token, is never exempted by the
    # word-unit floor. RU/EN cannot reach it: they carry whitespace-script letters.
    _stripped = _CITE_RE.sub(" ", sentence)
    if lang.unspaced_other_floor(_stripped):
        return False
    if lang.word_units(_stripped) < 4:
        return True
    if _is_bold_label(sentence):
        return True
    if _is_framing(sentence):
        return True
    # A bold-label lead-in glued to its clause: test the CLAUSE, and only for framing. The
    # other exemptions are deliberately NOT re-applied to it — re-applying the <4-word rule
    # would exempt "**Rated pressure:** 2.5 MPa", a bare uncited value.
    clause = _label_clause_for_framing(sentence)
    return clause is not None and _is_framing(clause)


def has_framing_sentence(markdown: str) -> bool:
    """Does this answer carry at least one composer rule-4 FRAMING/abstention sentence?

    A public, deterministic (non-model) reader over the SAME objects the citation check
    judges: :func:`_extract_sentences` for the split, :func:`_is_framing` for the predicate —
    the very predicate that exempts a rule-4 sentence from ``citation_strip``. Added for the
    W8-2 step-4 lane-A3 demonstration (Fable MAJOR-2): the "answerable item with no cites at
    all" over-abstention proxy sits at its floor (0-1 of 96) under these arms' real emissions,
    because an over-abstaining answer on this stack normally states the gap BESIDE a partial
    cited answer (rule 5). Counting answers that carry a framing sentence reads that shape.

    Report-only: this counts, it never judges. Pinned equal to ``_is_framing`` over
    ``_extract_sentences`` by ``tests/unit/retrieval/test_composer_v4_prompt.py``.
    """
    return any(_is_framing(s.text) for s in _extract_sentences(markdown))


def _assertive_sentences(markdown: str) -> Iterator[_Sentence]:
    for sentence in _extract_sentences(markdown):
        if not sentence.exempt and not _exempt(sentence.text):
            yield sentence


def assertive_sentence_count(markdown: str) -> int:
    """How many CHECKABLE (assertive) sentences the composed answer contains.

    OI-280 / D-IMPL-238 §3. ``citation_check`` asks "does every assertive sentence carry a
    resolvable ``[n]``?"; over an answer with NO assertive sentence that question is vacuously
    ``ok`` — the bare string ``[1]`` (P-GENERATE gen-099, 4 completion tokens, deterministic at
    temperature 0), an empty/whitespace answer, and a marker-only answer all pass. This counter
    is the deterministic NON-model discriminator for that class (D-IMPL-191): it reuses the SAME
    :func:`_assertive_sentences` walk the citation check uses, so the fence / heading /
    blockquote (tension-callout) / structural-table stripping and the ``_exempt`` rules — the
    active-language-aware sentence splitter included, so ``zh``/``ru``/``en`` count alike — are
    identical BY CONSTRUCTION rather than by a second, drifting copy.

    Counting the same objects ``citation_check`` judges is the point: an answer with zero of
    them is one the citation check cannot speak about.
    """
    return sum(1 for _ in _assertive_sentences(markdown))


def _has_content(text: str) -> bool:
    """Does this fragment carry anything a reader would call CONTENT?

    Citation markers are removed first (``[1] [2]`` is not content), then the remainder must
    contain at least one letter in ANY script (``lang.has_letters`` — the E8 Han/Cyrillic/Arabic
    aware test, never ``[A-Za-z]``) or at least one digit in any script (a bare ``2,5`` cell is
    content). ``""``, whitespace, ``[1]``, ``。[1]`` and ``**`` decoration alone are not.
    """
    bare = _CITE_RE.sub(" ", text)
    return lang.has_letters(bare) or bool(_DIGIT_RE.search(bare))


def content_sentence_count(markdown: str) -> int:
    """How many CONTENT-bearing units the composed answer contains (OI-280, S66 fold).

    The zero-assertion guard's discriminator. It is deliberately NOT
    :func:`assertive_sentence_count`: that counter inherits every ``_exempt`` LENIENCE rule
    (``?``-ending, ``< 4`` word units, bold label, framing/abstention), and those rules exist to
    say "this sentence is legitimate but not citable". Reused as an ABSENCE test they say "this
    answer is not an answer", which flags a designed composer output — the EN/RU abstention of
    composer rule 4 — plus short cited values (``2.5 MPa [1].``, ``14 轮 [1]。``), a single cited
    "sources disagree … [1] … [2]" sentence, table-only answers and cited bullet fragments.

    So this walks the SAME :func:`_extract_sentences` output (identical fence / heading /
    horizontal-rule / structural-table-row stripping and the same active-language-aware
    splitter) and applies only the STRUCTURAL filters:

    * a lead-in tagged ``exempt`` by :func:`_tag_colon_lead_ins` is scaffolding for the block
      below it, and that block is itself counted;
    * the remainder must pass :func:`_has_content`.

    Tension-callout blockquote lines are counted too (they are stripped by
    ``_extract_sentences`` as blockquotes, but a callout-only synthesis answer IS an answer and
    every pole line is self-cited). Only LEGITIMATE callout runs count — the ``> ⚠`` flag notes
    this module appends must never make an empty answer look contentful.
    """
    n = sum(1 for s in _extract_sentences(markdown) if not s.exempt and _has_content(s.text))
    lines = markdown.split("\n")
    callouts = _callout_line_numbers(markdown)
    n += sum(1 for i in sorted(callouts) if _has_content(lines[i].lstrip().lstrip(">")))
    n += sum(1 for _ in _bold_sentence_lines(lines))
    return n


#: Terminal punctuation that makes a whole-bold line a SENTENCE rather than a label.
_BOLD_SENTENCE_TERMINALS = ".!。！"


def _bold_sentence_lines(lines: list[str]) -> Iterator[str]:
    """Whole-bold lines that are sentences, not pseudo-headers (S66 fold-verification residual).

    ``_extract_sentences`` drops a ``**Bold label**``-only line as structural (OI-215 shape 3),
    which is a CITABILITY lenience. Reused as an absence test it makes ``**2.5 MPa [1]**`` or
    ``**The pump pressure is 2.5 MPa [1].**`` read as an empty answer. A bold-only line counts as
    content when it carries a citation marker or ends in terminal punctuation — a label does
    neither — and is outside code fences.
    """
    in_fence = False
    for raw in lines:
        stripped = raw.strip()
        if _is_fence_delimiter(stripped):
            in_fence = not in_fence
            continue
        if in_fence or not _is_bold_label(stripped):
            continue
        inner = stripped[2:-2] if stripped.endswith("**") else stripped[2:-3]
        body = inner.strip()
        if not _has_content(body):
            continue
        if _CITE_RE.search(body) or body.rstrip().endswith(tuple(_BOLD_SENTENCE_TERMINALS)):
            yield stripped


def is_zero_assertion_answer(markdown: str) -> bool:
    """True when the answer carries NO content at all (:func:`content_sentence_count` == 0).

    The caller-facing predicate (``ask.py``'s composition seam) for the gen-099 collapse class:
    the bare ``[1]``, ``""``, whitespace, ``[1] [2]``, ``。[1]``, marker-only lines. Deliberately
    SEPARATE from :func:`citation_check`, whose return semantics other callers depend on, and
    (since the S66 review fold) from :func:`assertive_sentence_count`, whose lenience tier is a
    citability judgement rather than an absence one.
    """
    return content_sentence_count(markdown) == 0


@dataclass(frozen=True)
class PageOnlyResult:
    """The deterministic PAGE-ONLY reading of one composed answer (W8-2 step 4, fix F1).

    ``page_only`` is True when a ``<chunk>`` block was SUPPLIED, the answer cited something, and
    nothing it cited was a chunk — census H1: the answer was built from a projection (invariant 2)
    while the evidence of record sat unread in the context. It is a READING, never a verdict: a
    page citation resolves to claims that resolve to raw spans, so a page-only answer is legitimate
    provenance and is never stripped or flagged. What it drives is one regeneration attempt.

    A ZERO-ASSERTION answer (OI-280: the bare ``[1]`` collapse) is never page-only — it has its own
    regen trigger and its own correction turn, and reading it as page-only too would attach the
    wrong correction to it. A template abstention cites nothing, so it falls out by ``cited_ids``.
    """

    cited_ids: frozenset[int]
    chunk_ids: frozenset[int]
    page_only: bool


def cited_ids(markdown: str) -> frozenset[int]:
    """The ``[n]`` ids the answer CITES — outside code fences and outside the ``[[…]]`` dialect.

    The public spelling of the set :func:`citation_check` resolves against the supplied blocks
    (W8-2 lane A1, Fable MINOR-2: ``_CITE_RE`` and :func:`_strip_code_fences` are private, so a
    second reader would have re-spelled the rule and the two could drift). Pinned equal to
    ``citation_check``'s resolved set by ``test_post_checks_page_only``.
    """
    scanned = _mask_double_brackets(_strip_code_fences(markdown))
    return frozenset(int(m.group(1)) for m in _CITE_RE.finditer(scanned))


def page_only_answer(markdown: str, blocks: Sequence[_CiteIdBlock]) -> PageOnlyResult:
    """Read :class:`PageOnlyResult` over the composed Markdown and the blocks the model was shown.

    ``blocks`` is the ADMITTED set (``build_blocks_v2`` over the :class:`ContextFit`), the same
    sequence :func:`citation_check` resolves against; a block with no ``kind`` (the Wave-3b
    chunk-only :class:`CiteBlock` on the point path) counts as a chunk, which is what it is.
    Deterministic and model-free — no LLM, no DB, no config.
    """
    cited = cited_ids(markdown)
    chunk_ids = frozenset(
        b.cite_id for b in blocks if getattr(b, "kind", "chunk") in EVIDENCE_KINDS
    )
    page_only = bool(
        chunk_ids and cited and not (cited & chunk_ids) and not is_zero_assertion_answer(markdown)
    )
    return PageOnlyResult(cited_ids=cited, chunk_ids=chunk_ids, page_only=page_only)


def flag_zero_assertion(markdown: str) -> str:
    """Append :data:`EMPTY_ANSWER_NOTE` to an answer that asserts nothing (OI-280).

    The zero-assertion counterpart of :func:`strip_and_flag`: there is nothing to strip (the
    citations present, if any, resolve), so the answer is byte-preserved and the note appended;
    an empty/whitespace-only answer becomes the note alone. Deterministic, model-free.
    """
    body = markdown.strip()
    return f"{body}\n\n{EMPTY_ANSWER_NOTE}" if body else EMPTY_ANSWER_NOTE


def _callout_line_numbers(markdown: str) -> set[int]:
    """Indices of the lines belonging to a LEGITIMATE tension-callout blockquote run.

    A run is a maximal block of ``>`` lines; it is legitimate iff one of its lines opens
    with :data:`TENSION_CALLOUT_PREFIX`. This is the rule-6 carve-out ``2d03ea3``
    established — the ONE place ``[[claim:<id>]]`` is legal — expressed per line so the
    dialect scan can exempt it without un-skipping blockquotes wholesale (OI-216(a)).
    Mirrors the run logic in :func:`_callout_claim_ids`.
    """
    lines = markdown.split("\n")
    legit: set[int] = set()
    run: list[int] = []

    def flush() -> None:
        if run and any(lines[i].lstrip().startswith(TENSION_CALLOUT_PREFIX) for i in run):
            legit.update(run)
        run.clear()

    for i, line in enumerate(lines):
        if line.lstrip().startswith(">"):
            run.append(i)
        else:
            flush()
    flush()
    return legit


def _residual_dialect_markers(markdown: str) -> list[str]:
    """Double-bracket spans outside a tension callout and outside code fences, in order.

    Code fences are quoted evidence and are left alone — the same posture
    ``km.retrieval.composer.sanitize_page_prose`` takes; what the model imitates is the
    surrounding prose. Duplicates are reported once, first-occurrence order.
    """
    if "[[" not in markdown:
        return []
    legit = _callout_line_numbers(markdown)
    found: list[str] = []
    seen: set[str] = set()
    in_fence = False
    for i, line in enumerate(markdown.split("\n")):
        if _is_fence_delimiter(line.lstrip()):
            in_fence = not in_fence
            continue
        if in_fence or i in legit:
            continue
        for m in _DOUBLE_BRACKET_RE.finditer(line):
            if m.group(0) not in seen:
                seen.add(m.group(0))
                found.append(m.group(0))
    return found


#: Residue left where a marker was removed: a space before closing punctuation, a run of
#: spaces after a non-space. Mirrors the page-prose sanitizer's tidy-up.
_SPACE_BEFORE_PUNCT_RE = re.compile(r"[ \t]+(?=[.,;:!?)»”\"'])")
_SPACE_RUN_RE = re.compile(r"(?<=\S)[ \t]{2,}")


def _strip_dialect_outside_callouts(markdown: str) -> str:
    """Remove residual ``[[…]]`` spans outside tension callouts and code fences.

    The counterpart of the detection above: a flagged answer must not SHIP the dialect it
    was flagged for. Legitimate callout lines and fence content are byte-preserved.
    """
    if "[[" not in markdown:
        return markdown
    legit = _callout_line_numbers(markdown)
    out: list[str] = []
    in_fence = False
    for i, line in enumerate(markdown.split("\n")):
        if _is_fence_delimiter(line.lstrip()):
            in_fence = not in_fence
        elif not in_fence and i not in legit and "[[" in line:
            line = _DOUBLE_BRACKET_RE.sub("", line)
            line = _SPACE_BEFORE_PUNCT_RE.sub("", line)
            line = _SPACE_RUN_RE.sub(" ", line).rstrip()
        out.append(line)
    return "\n".join(out)


#: A citation marker written with Persian (U+06F0–06F9) or Arabic-Indic (U+0660–0669) digits,
#: e.g. ``[۱]`` (Farsi DESIGN §2.7). At least one non-ASCII digit, so ``[1]`` never matches.
_NON_ASCII_CITE_RE = re.compile(
    r"\[([0-9\u0660-\u0669\u06f0-\u06f9]*[\u0660-\u0669\u06f0-\u06f9][0-9\u0660-\u0669\u06f0-\u06f9]*)\]"
)
_CITE_DIGIT_FOLD = str.maketrans(
    {chr(0x0660 + i): str(i) for i in range(10)} | {chr(0x06F0 + i): str(i) for i in range(10)}
)


def fold_citation_digits(markdown: str) -> str:
    """Fold ``[۱]`` / ``[١]`` citation markers to ASCII ``[1]``, outside code fences
    (Farsi DESIGN §2.7: the backend ASCII-digit guarantee the UI relies on, as defence in depth
    behind the composer instruction). Digits OUTSIDE a marker (``سال ۱۴۰۰``) are content and are
    never touched; fence content is quoted evidence and is byte-preserved. Deterministic and
    idempotent; a markdown with no such marker is returned unchanged (same object)."""
    if not _NON_ASCII_CITE_RE.search(markdown):
        return markdown
    out: list[str] = []
    in_fence = False
    for line in markdown.split("\n"):
        if _is_fence_delimiter(line.lstrip()):
            in_fence = not in_fence
        elif not in_fence:
            line = _NON_ASCII_CITE_RE.sub(
                lambda m: "[" + m.group(1).translate(_CITE_DIGIT_FOLD) + "]", line
            )
        out.append(line)
    return "\n".join(out)


#: OI-926 / R-142-114: the Arabic yeh / kaf a Persian answer must not carry (``km.common.fa_fold.F0_SUBST`` keys).
_ARABIC_YEH_KAF_RE = re.compile("[\u064a\u0643]")
#: Spans of a line that are not the composer's own prose and are byte-preserved by :func:`fold_persian_letters`:
#: inline code, guillemet / curly / straight quotes, claim markers ``[[...]]``, citation markers ``[n]``, a markdown
#: link target ``](...)`` and bare URLs.
_FA_FOLD_PROTECTED_RE = re.compile(
    r"`[^`]*`"
    "|\u00ab[^\u00bb]*\u00bb"
    "|\u201c[^\u201d]*\u201d"
    r'|"[^"]*"'
    r"|\[\[[^\]]*\]\]"
    r"|\[[0-9\u0660-\u0669\u06f0-\u06f9]+\]"
    r"|\]\([^)]*\)"
    r"|https?://\S+"
)
_FA_WORD_RE = re.compile(r"\S+")
#: The line breaks the citation code treats as breaks (str.splitlines' set), kept verbatim so the fold is byte-exact.
_FA_LINE_SPLIT_RE = re.compile("(\r\n|\n|\r|\x0b|\x0c|\x1c|\x1d|\x1e|\x85|\u2028|\u2029)")


def _fa_word_core(word: str) -> str:
    """A word with its edge punctuation and symbols removed (Unicode categories P* and S*), so a passage word written
    inside curly quotes, dashes, a slash or an ellipsis still matches the passage byte-exact."""
    import unicodedata

    a, b = 0, len(word)
    while a < b and unicodedata.category(word[a])[0] in "PS":
        a += 1
    while b > a and unicodedata.category(word[b - 1])[0] in "PS":
        b -= 1
    return word[a:b]


def fa_fold_inputs(blocks: Sequence[object]) -> tuple[list[str], list[str]]:
    """``(passages, titles)`` the composer saw, read off any cite block shape (CiteBlock: text / doc_title;
    CiteBlockV2: text / title)."""
    passages = [str(getattr(b, "text", "") or "") for b in blocks]
    titles = [str(getattr(b, "doc_title", "") or getattr(b, "title", "") or "") for b in blocks]
    return passages, titles


def fold_persian_letters(
    markdown: str,
    *,
    passages: Sequence[str] = (),
    titles: Sequence[str] = (),
    answer_language: str | None,
) -> tuple[str, int]:
    """OI-926 / R-142-114: fold Arabic yeh / kaf to the Persian letters in a PERSIAN answer's own prose.

    ``(markdown, folded_count)``. Applies ``km.common.fa_fold.F0_SUBST`` (1:1, length- and offset-preserving,
    idempotent) only when ``answer_language`` is ``fa``. The callers pass the composer's TARGET language: the
    explicit choice, else the detected query language (``answer_language or result.query_language``) — the language
    the composer was told to write in. Never touched: fenced code and blockquote lines; inline code, quoted spans
    («…», “…”, "…"), claim / citation markers, link targets and URLs (only their own characters: a word glued to a
    marker is still folded outside it); any word found byte-exact in a passage the composer saw (real Persian sources
    can carry Arabic yeh / kaf, so a quote of them stays byte-exact); any title the composer saw. Runs after the
    citation check and before the system-written tension callouts and coverage line, so those are never touched.
    Returns the SAME object and 0 when nothing changes."""
    from km.common.fa_fold import F0_SUBST

    if answer_language != "fa" or not _ARABIC_YEH_KAF_RE.search(markdown):
        return markdown, 0
    table = str.maketrans(dict(F0_SUBST))
    folded = 0
    out: list[str] = []
    in_fence = False
    parts = _FA_LINE_SPLIT_RE.split(markdown)
    for idx, line in enumerate(parts):
        if idx % 2 == 1:  # a line break, verbatim
            out.append(line)
            continue
        stripped = line.lstrip()
        if _is_fence_delimiter(stripped) and (idx == 0 or parts[idx - 1] in ("\n", "\r\n", "\r")):
            # code re-review: a fence toggles only at a \n / \r line start, as fold_citation_digits
            in_fence = not in_fence
            out.append(line)
            continue
        if in_fence or stripped.startswith(">") or not _ARABIC_YEH_KAF_RE.search(line):
            out.append(line)
            continue
        protected = [False] * len(line)
        for m in _FA_FOLD_PROTECTED_RE.finditer(line):
            for k in range(*m.span()):
                protected[k] = True
        for title in titles:
            if title:
                start = line.find(title)
                while start != -1:
                    for k in range(start, start + len(title)):
                        protected[k] = True
                    start = line.find(title, start + 1)
        chars = list(line)
        for m in _FA_WORD_RE.finditer(line):
            ws, we = m.span()
            free = [k for k in range(ws, we) if not protected[k]]
            if not any(chars[k] in F0_SUBST for k in free):
                continue
            core = _fa_word_core("".join(line[k] for k in free))
            if core and any(core in p for p in passages):
                continue
            for k in free:
                if chars[k] in F0_SUBST:
                    chars[k] = chars[k].translate(table)
                    folded += 1
        out.append("".join(chars))
    if not folded:
        return markdown, 0
    return "".join(out), folded


def citation_check(markdown: str, blocks: Sequence[_CiteIdBlock]) -> CitationCheckResult:
    """Deterministic Design-§7 citation check over the composed Markdown.

    ``blocks`` is any sequence of composed cite blocks carrying a ``cite_id`` — the
    Wave-3b chunk-only :class:`CiteBlock` OR the composer-v2 ``CiteBlockV2`` union
    (page/chunk), so a page-cite ``[n]`` resolves exactly like a chunk-cite one.
    """
    cite_ids = {b.cite_id for b in blocks}
    markdown = fold_citation_digits(markdown)  # Farsi DESIGN §2.7: [۱] resolves as [1]
    scanned = _mask_double_brackets(_strip_code_fences(markdown))
    refs = {int(m.group(1)) for m in _CITE_RE.finditer(scanned)}
    unresolved = sorted(refs - cite_ids)
    uncited = [
        s.text
        for s in _assertive_sentences(markdown)
        if not _CITE_RE.search(_mask_double_brackets(s.text))
    ]
    dialect = _residual_dialect_markers(markdown)
    return CitationCheckResult(
        ok=not unresolved and not uncited and not dialect,
        unresolved_refs=unresolved,
        uncited_sentences=uncited,
        dialect_markers=dialect,
    )


def _delete_spans(markdown: str, spans: list[tuple[int, int]]) -> str:
    out = markdown
    for start, end in sorted(spans, reverse=True):
        out = out[:start] + out[end:]
    return out


def _strip_refs_outside_fences(markdown: str, refs: set[int]) -> str:
    """Remove unresolved ``[n]`` citation markers outside code fences.

    Token-precise: only a bracketed integer whose value is in ``refs`` is removed (via
    ``_CITE_RE``), never an arbitrary substring — so an ``[9]`` that is part of some
    other token, or a resolved marker on the same line, is left intact (OI-28 minor)."""

    def _sub(m: re.Match[str]) -> str:
        return "" if int(m.group(1)) in refs else m.group(0)

    out: list[str] = []
    in_fence = False
    for line in markdown.split("\n"):
        if _is_fence_delimiter(line.lstrip()):
            in_fence = not in_fence
        elif not in_fence:
            line = _CITE_RE.sub(_sub, line)
        out.append(line)
    return "\n".join(out)


def _normalize_outside_fences(markdown: str) -> str:
    """Collapse removal residue (doubled spaces, trailing space, blank runs) on
    non-fence lines only; fence content is preserved byte-for-byte."""
    out: list[str] = []
    in_fence = False
    blank_run = 0
    for line in markdown.split("\n"):
        if _is_fence_delimiter(line.lstrip()):
            in_fence = not in_fence
            out.append(line)
            blank_run = 0
            continue
        if in_fence:
            out.append(line)
            continue
        lead = line[: len(line) - len(line.lstrip())]
        rest = re.sub(r"[ \t]{2,}", " ", line.lstrip()).rstrip()
        if not rest:
            blank_run += 1
            if blank_run == 1:
                out.append("")
            continue
        blank_run = 0
        out.append(lead + rest)
    return "\n".join(out).strip()


def strip_and_flag(markdown: str, check: CitationCheckResult) -> str:
    """M29 last resort: strip offending content, append the pinned warning.

    Removes the check's uncited sentences AND any sentence whose only citations are
    unresolved refs — by exact character span, so quoted duplicates inside cited
    sentences and code-fence content are never touched — then strips remaining
    unresolved ``[n]`` markers outside fences. The persisted flagged answer carries
    only resolvable citations. A clean check returns the Markdown unchanged.

    **Dangling anaphora, knowingly accepted (session-32 Block-3, S3b).** Stripping a lead-in
    can orphan the sentence after it ("**18 bar**: Several sources specify …" removed, leaving
    "This value is cited in technical documentation …"). The strip is span-correct and
    provenance-safe; the damage is readability. The MINIMAL safe response taken here is to
    reduce the *incidence* upstream — ``_strip_bold_label_prefix`` now exempts the
    bold-label lead-in shape that produced it — and to leave the strip itself alone.
    Rewriting or cascading the removal to a following sentence is deliberately NOT done:
    deleting a sentence the check found acceptable would remove CITED content on a heuristic,
    which is a strictly worse failure than an awkward opening. The regen belt (ask.py) remains
    the mechanism that produces a readable answer.
    """
    if check.ok:
        return markdown
    # Farsi DESIGN §2.7: the same length-preserving fold citation_check scanned under, so the
    # sentence texts and spans line up and the flagged answer ships ASCII markers.
    markdown = fold_citation_digits(markdown)
    unresolved = set(check.unresolved_refs)
    uncited = set(check.uncited_sentences)
    spans: list[tuple[int, int]] = []
    for sentence in _assertive_sentences(markdown):
        if sentence.text in uncited:
            spans.append((sentence.start, sentence.end))
            continue
        refs = {int(m.group(1)) for m in _CITE_RE.finditer(_mask_double_brackets(sentence.text))}
        if refs and refs <= unresolved:
            spans.append((sentence.start, sentence.end))
    out = _delete_spans(markdown, spans)
    if unresolved:
        out = _strip_refs_outside_fences(out, unresolved)
    if check.dialect_markers:
        out = _strip_dialect_outside_callouts(out)
    out = _normalize_outside_fences(out)
    return f"{out}\n\n{FLAG_NOTE}" if out else FLAG_NOTE


# ---------------------------------------------------------------------------
# Wave-5 tension-coverage post-check (Task 12) — deterministic, NO model waiver.
# ---------------------------------------------------------------------------


def _callout_claim_ids(markdown: str) -> set[str]:
    """Union of the claim/cluster ids cited inside every ``> ⚖ Conflicting sources:``
    callout block. A callout block is a maximal run of blockquote (``>``) lines that
    contains the exact anchor prefix; a blank/non-blockquote line ends the run, so
    separate callouts never bleed their pole ids into one another."""
    ids: set[str] = set()
    run: list[str] = []

    def flush() -> None:
        if run and any(line.lstrip().startswith(TENSION_CALLOUT_PREFIX) for line in run):
            block = "\n".join(run)
            ids.update(m.group(2) for m in CITE_MARKER_RE.finditer(block))
        run.clear()

    for line in markdown.split("\n"):
        if line.lstrip().startswith(">"):
            run.append(line)
        else:
            flush()
    flush()
    return ids


def tension_coverage_check(markdown: str, tensions: Sequence[TensionView]) -> TensionCoverageResult:
    """Verify every supplied (user-visible) tension is rendered as a callout.

    A tension is covered iff a ``> ⚖ Conflicting sources:`` callout block cites all of
    its ``pole_claims``. This is purely structural: prose that dismisses a tension as
    "trivial" without emitting the callout does NOT satisfy the check (addendum #1 —
    the composer tension waiver is deleted). A tension with no ``pole_claims`` cannot be
    structurally verified and is therefore reported missing.
    """
    cited = _callout_claim_ids(markdown)
    missing = [
        t.tension_id for t in tensions if not t.pole_claims or not set(t.pole_claims) <= cited
    ]
    return TensionCoverageResult(ok=not missing, missing_tension_ids=tuple(missing))


def _render_pole_bullet(tension: TensionView, pole_claim_id: str) -> str:
    """One mechanical pole bullet — the RICH FR-R5 line when the pole is resolved, else the marker.

    When ``synth_select`` resolved the pole to a :class:`~km.synth.types.PoleView`, the bullet is
    ``> - **<value>** — <source title>, authority tier <t>, <date> [[claim:<id>]]`` (poles,
    authority tiers, dates, links — FR-R5). N2: ``<value>`` of a negating pole is its pre-strip value or carries the
    marker (:func:`km.synth.render.tension_pole_texts`), so two poles of opposite polarity never read the same (F3). Without a PoleView the bullet degrades to the bare
    ``> - [[claim:<id>]]`` marker. Either way it ENDS with ``[[claim:<pole_claim_id>]]``, which is
    exactly what ``tension_coverage_check`` keys on, so append output verifies as covered.
    Whitespace in value/source is collapsed so the bullet stays one blockquote line.
    """
    marker = f"[[claim:{pole_claim_id}]]"
    view = next((p for p in tension.poles if p.claim_id == pole_claim_id), None)
    if view is None:
        return f"> - {marker}"
    # N2 (s147-n2): a negating pole shows negated, and never the same as an opposite pole (F3)
    value = " ".join(tension_pole_texts(tension)[pole_claim_id].split())
    source = " ".join(str(view.source_title).split())
    meta = f"{source}, authority tier {view.authority_tier}"
    if view.date:
        meta = f"{meta}, {view.date}"
    return f"> - **{value}** — {meta} {marker}"


def _render_callout(tension: TensionView) -> str:
    """One mechanical ``> ⚖ Conflicting sources:`` callout resolved from ``pole_claims``.

    Whitespace in ``engine_rationale`` is collapsed so the subject stays on the single
    anchor line (a wrapped continuation would escape the blockquote run and break the
    callout — the same guard km.synth.render applies page-side). Each pole renders as the
    RICH FR-R5 bullet (value — source title, authority tier, date) carrying its
    ``[[claim:<id>]]`` provenance marker when ``synth_select`` resolved the pole
    (:class:`~km.synth.types.PoleView`), falling back to the bare marker otherwise — the marker
    is what the coverage check matches, so either form verifies as covered.
    """
    subject = " ".join(tension.engine_rationale.split()) or tension.ttype
    lines = [f"{TENSION_CALLOUT_PREFIX} {subject}"]
    lines.extend(_render_pole_bullet(tension, claim_id) for claim_id in tension.pole_claims)
    return "\n".join(lines)


def append_tension_callouts(markdown: str, missing_tensions: Sequence[TensionView]) -> str:
    """Mechanically append a callout for each missing tension (deterministic UI fallback).

    Emits the exact ``> ⚖ Conflicting sources:`` block resolved from each tension's
    ``pole_claims`` so that ``tension_coverage_check`` on the returned Markdown reports
    the appended tensions as covered — the structural coverage guarantee (addendum #1).
    A clean input (nothing missing) is returned unchanged.
    """
    if not missing_tensions:
        return markdown
    appended = "\n\n".join(_render_callout(t) for t in missing_tensions)
    base = markdown.rstrip()
    return f"{base}\n\n{appended}" if base else appended
