"""OI-603 support validator — the comparison-view FOLD REGISTRY (F1-F7) and the CLOSED LaTeX table.

Pure, deterministic, no DB, no model (PLAN-r5 section 3 Q3, eval/reports/session-131/a7p/PLAN-r5.txt).
The support validator (:mod:`km.claims.support`) never compares raw chunk text with a claim field: both
sides pass through ONE comparison view, built here, so a formatting difference that carries no meaning
(whitespace, typography, markdown, a LaTeX spelling of a Unicode symbol, a hard-wrap hyphen) never
decides a verdict. Every folded character keeps the ORIGINAL ``[start, end)`` it came from, so an
anchor found in the folded view maps back to an exact chunk slice (invariant 1 is then checked by the
caller with the unchanged :func:`km.claims.grounding.ground_claim`).

The registry (each entry has a positive and a known-worse unit test, tests/unit/claims/test_support_view.py):

* F1 whitespace runs -> ONE space; never a zero-width closure (two tokens never join through a fold).
* F2 newline-conditioned hard-wrap hyphenation ONLY: ``letter -\\n letter`` joins; digits never do.
* F3 NFKC + casefold (per source character); NO homoglyph fold (Cyrillic ``а`` stays apart from Latin ``a``).
* F4 punctuation: typographic quotes / dashes / NBSP / thin spaces / soft hyphen (``_PUNCT``).
* F5 markdown unwrap: emphasis / code / heading markers dropped, ``[text](url)`` -> ``text``, escapes.
* F6 the CLOSED LaTeX <-> Unicode table (:data:`LATEX_TABLE`) + ``\\frac{a}{b}`` -> ``a/b`` + the four text
  macros. An UNLISTED macro is kept verbatim (never folded to a guess); a letter macro matches only at a
  word boundary (``\\alphabet`` is not ``\\alpha`` + ``bet``).
* F7 an ellipsis is a RUN BREAK: a text run never matches across one, and a value spliced with one is
  matched part by part (applied by the support module's text-value test on the folded ``...``).

Digits are never joined across a fold — the ONE exception is F8's thousands join on fa chunks (OI-940, below): when a
dropped markup character or a compatibility mapping
(``10^{3}``, ``10²``) would put two digits from different source characters side by side, a run
break (:data:`DIGIT_BREAK`, U+2063, never a digit, a word character or a space — so neither the
numeral tokenizer nor its space-grouped-thousands rule can read across it) is kept between them.

F8, the Arabic-script fold, is NOT in the registry above: it is applied ONLY to a chunk whose language label is
``fa`` (:func:`rules_for_language`), through :class:`FaFoldRules`. Every other label gets the ``DEFAULT_RULES``
object itself, so the view of a non-fa chunk — and the ``VALIDATOR_VERSION`` stamp its records carry — is
byte-identical with or without the rule (session-142 plan CD-9). The fold is ``km.common.fa_fold``'s F0 table
(Arabic yeh / kaf -> Persian, presentation forms expanded, tatweel and every Arabic mark dropped) plus the split
delta: the half-space U+200C folds to a SPACE and Arabic-Indic / Persian digits fold to ASCII. With the digits go
the two Arabic numeric separators (Farsi DESIGN section 2.6): the decimal separator U+066B folds to ``.`` and the
thousands separator U+066C to ``,``, so a source number written ``12<U+066B>5`` is ONE numeral, 12.5, and a claim
value can never be a part cut out of it. U+066C between WELL-FORMED digit groups (one to three digits, then groups of
exactly three, nothing numeric glued to either end of the run but a decimal point after it) is a thousands separator
and nothing else, so there it is ABSORBED and the digits join (OI-940: ``12<U+066C>500`` reads 12500 only, never
the decimal 12.5 a comma also allows); any other U+066C still folds to ``,``. ONE declared departure from F0: the bidi marks and controls, which F0 deletes, fold to a SPACE here — they are token separators
in the default view, and F1 holds on fa chunks too (two tokens never join through a fold; a deletion would join
them wherever a source uses a bidi mark in the half-space's place). It carries its own version, ``FA_FOLD_VERSION``.

Owner ruling R-147-15 (lane s147-neg): a chunk labelled exactly ``fr`` / ``de`` / ``it`` / ``pt`` / ``ar`` gets
:class:`NegCueRules`, which FOLD exactly as the default rules and only add the language's negation cue table and the
narrower affirming refusal (``km.claims.support.governing_cues``); its records carry ``NEG_CUE_VERSION``.

``FOLDS_SHA8`` / ``LATEX_SHA8`` are folded into ``km.claims.support.VALIDATOR_VERSION``. They pin the
DECLARED tables and rule descriptions only — a behaviour change in the scanner does NOT move them, so every
rule change bumps the version MINOR by hand (pinned by ``test_version_minor_is_pinned``; Fable o3l1 r1 MINOR-3).
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import re
import unicodedata
from collections.abc import Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, replace
from types import MappingProxyType

from km.common import fa_fold

# ------------------------------------------------------------------------------------- the tables
#: F6 — the CLOSED LaTeX -> Unicode table. Anything not listed here stays verbatim.
LATEX_TABLE: Mapping[str, str] = MappingProxyType(
    {
        r"\Omega": "ω",
        r"\omega": "ω",
        r"\lambda": "λ",
        r"\mu": "μ",
        r"\sigma": "σ",
        r"\alpha": "α",
        r"\beta": "β",
        r"\gamma": "γ",
        r"\delta": "δ",
        r"\theta": "θ",
        r"\pi": "π",
        r"\rho": "ρ",
        r"\epsilon": "ε",
        r"\tau": "τ",
        r"\phi": "φ",
        r"\in": "∈",
        r"\subseteq": "⊆",
        r"\geq": "≥",
        r"\ge": "≥",
        r"\leq": "≤",
        r"\le": "≤",
        r"\neq": "≠",
        r"\ne": "≠",
        r"\cap": "∩",
        r"\cup": "∪",
        r"\to": "→",
        r"\rightarrow": "→",
        r"\infty": "∞",
        r"\cdot": "·",
        r"\times": "×",
        r"\sum": "σ",
        r"\int": "∫",
        r"\approx": "≈",
        r"\pm": "±",
        r"\forall": "∀",
        r"\exists": "∃",
        r"\ldots": "…",
        r"\dots": "…",
        r"\sqrt": "√",
        r"\partial": "∂",
        r"\nabla": "∇",
        r"\left": "",
        r"\right": "",
        r"\,": " ",
        r"\;": " ",
        r"\!": "",
    }
)
#: F6 — text-carrying macros whose ARGUMENT is kept (``\text{kg}`` -> ``kg``).
LATEX_TEXT_MACROS: tuple[str, ...] = ("text", "mathrm", "mathbf", "operatorname")
#: F5 — markup characters dropped from the view.
MARKUP_DROP = "*_`$^{}#"
#: F5 — characters a backslash escapes (the backslash is dropped, the character kept).
ESCAPABLE = "{}[]()_^%$#"
#: F2 — the hyphen characters a hard wrap may carry.
WRAP_HYPHENS = "-\u2010\u00ad"
#: F4 — punctuation fold.
PUNCT_FOLD: Mapping[str, str] = MappingProxyType(
    {
        "“": '"',
        "”": '"',
        "„": '"',
        "«": '"',
        "»": '"',
        "‘": "'",
        "’": "'",
        "‚": "'",
        "–": "-",
        "—": "-",
        "−": "-",
        "‐": "-",
        "\u00ad": "",
        "\u00a0": " ",
        "\u2009": " ",
        "\u202f": " ",
    }
)
_PUNCT = str.maketrans(dict(PUNCT_FOLD))
#: The run break kept between two digits a fold would otherwise join (U+2063 INVISIBLE SEPARATOR).
DIGIT_BREAK = "\u2063"


@dataclass(frozen=True)
class FoldEntry:
    """One registered fold (id, short name, the rule in words)."""

    fid: str
    name: str
    rule: str


FOLD_REGISTRY: tuple[FoldEntry, ...] = (
    FoldEntry(
        "F1", "whitespace", "a whitespace run folds to one space; never a zero-width closure"
    ),
    FoldEntry(
        "F2",
        "hard_wrap_hyphenation",
        "letter + hyphen + newline (+ spaces) + letter joins; digits never join",
    ),
    FoldEntry("F3", "nfkc_casefold", "NFKC then casefold per source character; no homoglyph fold"),
    FoldEntry("F4", "punctuation", "typographic quotes, dashes, NBSP, thin spaces, soft hyphen"),
    FoldEntry(
        "F5", "markdown", "emphasis/code/heading markers dropped; [text](url) -> text; escapes"
    ),
    FoldEntry(
        "F6", "latex", "the closed LATEX_TABLE, \\frac{a}{b} -> a/b, text macros; unlisted kept"
    ),
    FoldEntry("F7", "ellipsis_break", "an ellipsis is a run break for text-value matching"),
)


def _sha8(obj: object) -> str:
    blob = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:8]


FOLDS_SHA8: str = _sha8(
    {
        "registry": [[e.fid, e.name, e.rule] for e in FOLD_REGISTRY],
        "markup": MARKUP_DROP,
        "escapable": ESCAPABLE,
        "wrap_hyphens": WRAP_HYPHENS,
        "punct": dict(PUNCT_FOLD),
        "digit_join_break": "adjacent sources of one digit class (nd / <super> / <sub>) join; else DIGIT_BREAK",
        "wrap_newline": "\\r?\\n",
    }
)
LATEX_SHA8: str = _sha8(
    {
        "table": dict(LATEX_TABLE),
        "text_macros": list(LATEX_TEXT_MACROS),
        "frac": "a/b",
        "letter_macro_word_boundary": True,
    }
)


@dataclass(frozen=True)
class FoldRules:
    """Registered rule switches. Production uses :data:`DEFAULT_RULES` only; the other states exist
    so the replay (scripts/oi603/replay.py) can ATTRIBUTE a prototype-vs-module divergence to the rule
    that causes it (a divergence that no switch explains is reported as unexplained)."""

    f2_hyphenation: bool = True
    f7_ellipsis_break: bool = True
    latex_word_boundary: bool = True
    digit_join_break: bool = True
    boolean_phrase: bool = True
    comma_thousands_only: bool = True
    entity_word_boundary: bool = True
    han_run_boundary: bool = True

    def extra_neg_cues(self, folded: str) -> list[tuple[int, int]]:
        """Negation cues these rules add to the support validator's default cue reader
        (:func:`km.claims.support.neg_cue`), as folded ``(start, end)``. NONE for every state of this class: the
        default reader is the whole reader for every chunk but an fa one (:meth:`FaFoldRules.extra_neg_cues`)."""
        return []

    def joined_view(self) -> FoldRules | None:
        """The SECOND view of the support validator's two-view matcher (ruling R-142-49 effect 3,
        :func:`km.claims.support._decide`): NONE for every state of this class — the matcher reads one view for
        every chunk but an fa one (:meth:`FaFoldRules.joined_view`)."""
        return None

    def reads_marks(self) -> bool:
        """Whether the text matcher refuses an occurrence whose vowel marks CONFLICT with the source's (rulings
        R-142-78 / R-142-79): False for every state of this class (:meth:`FaFoldRules.reads_marks`)."""
        return False

    def governing_refusal(self) -> bool:
        """Owner ruling R-147-15 (option (c)): whether a negation cue counts against an AFFIRMING claim only where it
        GOVERNS the fact (:func:`km.claims.support.governing_cues`). False for every state of this class: every chunk
        but one of the five languages' (:class:`NegCueRules`) refuses an affirming claim on ANY cue, as before."""
        return False

    def guard_rules(self) -> FoldRules:
        """The rules the FA-GUARD compares with the default ones (:func:`retry_language`,
        ``km.claims.extract._reads_non_default``): the object itself for every state of this class and for the fa rules.
        The guard exists for FOLD differences; a negation-cue rule set (:class:`NegCueRules`: it adds cues, and for pt
        from support-v2.13 (OI-1256) drops the contraction 'no') folds like the default rules and answers
        :data:`DEFAULT_RULES`, so neither the sibling-retry labels nor the floor change
        for its chunks (R-147-15, lane s147-neg)."""
        return self

    def boundary_view(self) -> FoldRules | None:
        """W1-7 / OI-1132 (owner R-147-149): the rules of the SAFE FORM's second reading (the script boundary rule
        R-FA-SB, :func:`script_switch`). NONE for every state of this class: only the production fa view has one
        (:meth:`FaFoldRules.boundary_view`), so the selector of the second reading is the view's rules object, never a
        language string (DESIGN-W17-SAFE-r1 C-6)."""
        return None

    def reads_script_boundary(self) -> bool:
        """Whether a view under these rules reads R-FA-SB (:func:`km.claims.support.validate` turns the rule on for the
        call). False for every state of this class and for every production rules object."""
        return False


DEFAULT_RULES = FoldRules()

# ------------------------------------------------------------------- F8: the fa Arabic-script fold
#: The half-space rules of the fa view. ``space`` is production (``fa_fold.DELTA_FTS_SPLIT``); ``delete``
#: (``fa_fold.DELTA_FTS_SOLID``) exists only so a reading can attribute a miss to the half-space rule.
FA_ZWNJ_RULES: tuple[str, ...] = ("space", "delete")
_FA_DELTAS: Mapping[str, fa_fold.Delta] = MappingProxyType(
    {"space": fa_fold.DELTA_FTS_SPLIT, "delete": fa_fold.DELTA_FTS_SOLID}
)
#: The one chunk-language label the fold applies to (Farsi DESIGN section 2.2 step 1: never ``ar``, ``ur``, ``ps``,
#: never ``mixed`` or ``und``, never an EN / RU chunk that quotes Arabic script).
FA_FOLD_LANGUAGE = "fa"


@dataclass(frozen=True)
class FaFoldRules(FoldRules):
    """The comparison-view rules of a chunk whose language label is ``fa``: every registered switch at
    its production value, plus F8. A SUBCLASS, not a new :class:`FoldRules` field: the registered switches
    are the set a prototype divergence may be attributed to (scripts/oi603/replay.py), and F8 is a
    per-language view, not one of them."""

    zwnj: str = "space"
    #: W1-7 / OI-1132 (owner R-147-149; DESIGN-W17-SAFE-r1 2.1): the SAFE FORM's second reading only
    #: (:meth:`boundary_view`). False on every rules object production selects (:func:`rules_for_language`), so every
    #: view that exists without the safe form reads today's code; True only on :data:`FA_SB_RULES` and its joined view.
    script_boundary: bool = False

    def __post_init__(self) -> None:
        if self.zwnj not in FA_ZWNJ_RULES:
            raise ValueError(f"zwnj must be one of {FA_ZWNJ_RULES}, got {self.zwnj!r}")

    def extra_neg_cues(self, folded: str) -> list[tuple[int, int]]:
        """The Persian negation cues of an fa view (ruling R-142-77): see :func:`fa_neg_cues`."""
        return fa_neg_cues(folded)

    def joined_view(self) -> FoldRules | None:
        """Ruling R-142-49 effect 3 (lane fa-matcher): the production view (``space``) has a second view, the same
        rules with the half-space and the bidi marks / controls DELETED (:data:`FA_JOINED_RULES`), where a value
        written solid meets a source written with the half-space (and the reverse). A real space is never deleted.
        The ``delete`` view is itself the joined one: it has no second view. W1-7: the boundary view's joined view
        carries the rule too (:data:`FA_SB_JOINED_RULES`)."""
        if self.zwnj != "space":
            return None
        return FA_SB_JOINED_RULES if self.script_boundary else FA_JOINED_RULES

    def reads_marks(self) -> bool:
        """Rulings R-142-78 / R-142-79: the fa text matcher reads the source's vowel marks (it refuses a CONFLICT)."""
        return True

    def boundary_view(self) -> FoldRules | None:
        """W1-7 / OI-1132: the production fa view's SAFE-FORM twin, :data:`FA_SB_RULES` (the same folds, the same
        joined view, plus R-FA-SB); None for the joined view and for a rules object that already reads the rule."""
        return FA_SB_RULES if self.zwnj == "space" and not self.script_boundary else None

    def reads_script_boundary(self) -> bool:
        return self.script_boundary


FA_RULES = FaFoldRules()
#: The second view of the two-view matcher (:meth:`FaFoldRules.joined_view`): ``fa_fold.DELTA_FTS_SOLID``, the view
#: lane fa-ground measured as ``v2_fa_solid`` (TC-FA-2: either view 1033 of 1048, false locates 0).
FA_JOINED_RULES = FaFoldRules(zwnj="delete")
#: W1-7 / OI-1132 (owner R-147-149): the SAFE FORM's second-reading rules, :data:`FA_RULES` plus R-FA-SB, and its joined
#: view. They FOLD exactly as the production fa rules (no fold reads ``script_boundary``), so a view under them has the
#: same text, units and offsets; only the validator's four word-edge sites read differently (:func:`script_switch`).
FA_SB_RULES = replace(FA_RULES, script_boundary=True)
FA_SB_JOINED_RULES = replace(FA_JOINED_RULES, script_boundary=True)


# ---------------------------------------------- W1-7 / OI-1132: the script boundary rule R-FA-SB (the SAFE FORM)
#: Owner ruling R-147-149 (option (a), DESIGN-W17-SAFE-r1 with REVIEW-W17-SAFE-r1-SCOPED): in a chunk read under the fa
#: rules, a switch between an Arabic-script letter (:data:`km.common.fa_fold.ARABIC_LETTER`) and a digit (any Unicode
#: ``Nd``) or a Latin letter is a WORD BOUNDARY at the validator's four word-edge sites: (1) ``support._edge_ok``, (2) the
#: ``\w+`` tokenizer ``support._WORD`` and its readers, (3) ``support._short_token_in``, (4) :data:`_FA_TOKEN` (the
#: Persian negation cues). The rule file of record is the W1-7 kit's ``fa_boundary_rule.py`` (arm RULE); the build is
#: held to its table byte for byte (DESIGN-W17-SAFE-r1 6.6 A1). It is read ONLY inside :func:`km.claims.support.validate`
#: of a view whose rules say so (:meth:`FoldRules.reads_script_boundary`: :data:`FA_SB_RULES` and its joined twin), which
#: sets the context variable below for that call; every other call reads today's code. A stored claim is never read
#: under it (S1): only the safe form's second reading of a claim today's decision refused
#: (km.claims.extract._support_decide_boundary).
#: The stamp of a record read under it carries ``+fa-sb-1`` (:func:`rules_version_suffix`); VALIDATOR_VERSION does not move.
FA_SB_VERSION = "fa-sb-1"
_SCRIPT_BOUNDARY: ContextVar[bool] = ContextVar("km_claims_fa_script_boundary", default=False)
_ARAB_LETTER: frozenset[str] = fa_fold.ARABIC_LETTER


def script_boundary_on() -> bool:
    """Whether the current validator call reads R-FA-SB (set only by :func:`script_boundary_reading`)."""
    return _SCRIPT_BOUNDARY.get()


@contextlib.contextmanager
def script_boundary_reading() -> Iterator[None]:
    """Read R-FA-SB for the duration of the block (``km.claims.support.validate`` of a boundary view; tests)."""
    token = _SCRIPT_BOUNDARY.set(True)
    try:
        yield
    finally:
        _SCRIPT_BOUNDARY.reset(token)


@functools.lru_cache(maxsize=4096)
def _digit_or_latin(c: str) -> bool:
    """A digit (any ``Nd``: ASCII, Persian, Arabic-Indic) or a letter whose Unicode name starts LATIN."""
    if unicodedata.category(c) == "Nd":
        return True
    return c.isalpha() and unicodedata.name(c, "").startswith("LATIN")


def script_switch(a: str, b: str) -> bool:
    """R-FA-SB: an Arabic-script letter next to a digit or a Latin letter, in either order. A digit next to a Latin letter
    (``V12``) is never a switch."""
    return (a in _ARAB_LETTER and _digit_or_latin(b)) or (b in _ARAB_LETTER and _digit_or_latin(a))


_WORD_RE = re.compile(r"\w+")


def _boundary_runs(s: str) -> Iterator[tuple[int, int]]:
    """The ``\\w+`` runs of ``s``, each split at every R-FA-SB switch inside it."""
    for m in _WORD_RE.finditer(s):
        a, b = m.start(), m.end()
        cut = a
        for k in range(a + 1, b):
            if script_switch(s[k - 1], s[k]):
                yield cut, k
                cut = k
        yield cut, b


class WordRun:
    """One word of :meth:`WordTokenizer.finditer` under R-FA-SB (what the validator reads from a word match)."""

    __slots__ = ("_a", "_b", "_s")

    def __init__(self, s: str, a: int, b: int) -> None:
        self._s, self._a, self._b = s, a, b

    def group(self, k: int = 0) -> str:
        if k != 0:
            raise IndexError("no such group")
        return self._s

    def start(self) -> int:
        return self._a

    def end(self) -> int:
        return self._b


class WordTokenizer:
    """``re.compile(r"\\w+")`` as the validator reads it (``finditer`` / ``findall`` / ``match`` / ``search``): today's
    regex while R-FA-SB is off (:func:`script_boundary_on`), and each ``\\w+`` run split at the rule's switches while it
    is on. ``match`` / ``search`` keep today's single-character semantics (the boundary test reads one character)."""

    pattern = r"\w+"

    def finditer(self, s: str) -> Iterator[re.Match[str]] | Iterator[WordRun]:
        if not _SCRIPT_BOUNDARY.get():
            return _WORD_RE.finditer(s)
        return (WordRun(s[a:b], a, b) for a, b in _boundary_runs(s))

    def findall(self, s: str) -> list[str]:
        if not _SCRIPT_BOUNDARY.get():
            return _WORD_RE.findall(s)
        return [s[a:b] for a, b in _boundary_runs(s)]

    def match(self, s: str, pos: int = 0) -> re.Match[str] | None:
        return _WORD_RE.match(s, pos)

    def search(self, s: str, pos: int = 0) -> re.Match[str] | None:
        return _WORD_RE.search(s, pos)


# ------------------------------------------------- F8's companion: the Persian negation cues (R-142-77)
#: Ruling R-142-77 (session 142): Persian negation cues join the support validator's POLARITY test for fa chunks only.
#: The table is matched on the FOLDED fa view, whole tokens only, so one entry covers the Arabic letter forms (ي / ك
#: fold to ی / ک) and every spelling of the half-space: the production rule folds it to a space (« نمی‌شود » ->
#: « نمی شود »: نمی is a word of its own), a source that writes the word SOLID (« نمیشود », « نکردهاند ») is read by
#: the prefix rule and the clitic rule below, and so is the ``delete`` rule's view.
#: NOT in FA_FOLD_SHA8 and no stamp moves (ruling R-142-81: no validator stamp bump; Farsi claims carry the stamp with
#: its Farsi suffix). A change to this table is a verdict change for fa chunks only and needs its own record.
#:
#: The negated verb forms are ن + a stem from a CLOSED list + a person ending. A bare ن- prefix rule is NOT used: it
#: fires on نان, نامه, نفت, نیرو, نمونه, نشان, نظر. Stems left out on purpose because ن + stem is an everyday word:
#: برد (نبرد 'battle'), شست (نشست 'meeting'), مود (نمود), هاد (نهاد). The privative بی‌ is left out (« بی‌شک » is
#: 'undoubtedly'); the full word بدون is the 'without' cue. خیر is left out ('good', 'charity'); نخیر is in.
#:
#: Known limits, each pinned by a test (tests/unit/claims/test_support_fa_negation.py, review fold r1), none changed
#: here because each is a verdict decision of its own:
#: - Arabic letter forms are the ones the fa view folds (ي, ك). Alef maksura as a final yeh (ى, U+0649: Arabic
#:   keyboards, PDF text layers) is NOT folded (Farsi DESIGN 2.2, km/common/fa_fold.py: out of F0 until measured),
#:   so « نمى‌شود » carries no cue; this moves only with that design measurement.
#: - « نه » is kept although it is also the numeral nine (« نه‌ماهه » 'nine-month' folds to the token « نه »): it
#:   can turn an affirming claim PARTIAL(polarity) and satisfy the guard of a wrong negating claim, as English "no"
#:   can; a yes/no table row is one unit, so a cue in one cell reads for every cell of the row.
#: - The affirming-numeral guard of support.py reads cues BEFORE the value only; Persian puts the negated verb after
#:   it (« ۱۲ درصد نبود »), which that guard does not see (a window change is outside R-142-77).
_FA_NEG_PRESENT_STEMS: tuple[str, ...] = (
    "ندار",  # داشتن  have
    "نباش",  # بودن (subjunctive)  be
    "نشو",  # شدن  become
    "نکن",  # کردن  do
    "نخواه",  # خواستن  want; the future auxiliary
    "نتوان",  # توانستن  can
    "نده",  # دادن  give
    "نگیر",  # گرفتن  take
    "نرو",  # رفتن  go
    "نیای",  # آمدن  come
    "نبین",  # دیدن  see
    "نگوی",  # گفتن  say
    "نیاب",  # یافتن  find
    "ندان",  # دانستن  know
    "نرس",  # رسیدن  reach
    "نمان",  # ماندن  stay
    "نپذیر",  # پذیرفتن  accept
    "نساز",  # ساختن  build
    "نگذار",  # گذاشتن  let / put
)
_FA_NEG_PAST_STEMS: tuple[str, ...] = (
    "نداشت",
    "نبود",
    "نشد",
    "نکرد",
    "نخواست",
    "نتوانست",
    "نداد",
    "نگرفت",
    "نرفت",
    "نیامد",
    "ندید",
    "نگفت",
    "نیافت",
    "ندانست",
    "نرسید",
    "نماند",
    "نپذیرفت",
    "نساخت",
    "نگذاشت",
)
#: Person endings: present (1sg..3pl) and past (3sg is the bare stem); ه makes the past participle (نکرده, نشده).
_FA_PRESENT_ENDINGS: tuple[str, ...] = ("م", "ی", "د", "یم", "ید", "ند")
_FA_PAST_ENDINGS: tuple[str, ...] = ("", "م", "ی", "یم", "ید", "ند", "ه")
#: The negated copula and the free negating words.
_FA_NEG_FREE: tuple[str, ...] = (
    "نیست",
    "نیستم",
    "نیستی",
    "نیستیم",
    "نیستید",
    "نیستند",
    "نه",  # 'no' / 'not' / 'neither … nor'
    "نخیر",  # 'no' (formal)
    "هرگز",  # 'never'
    "هیچ",  # 'no' / 'none' (هیچ‌کس, هیچ‌وقت split at the half-space)
    "بدون",  # 'without'
    "نباید",  # 'must not'
    "نبایست",
    "نبایستی",
    "نتوان",  # impersonal 'cannot'
    "نمی",  # the continuous prefix, split off at its half-space (or written with a space)
)
#: The negated verb forms: every closed stem with every ending of its tense.
_FA_NEG_VERB_FORMS: frozenset[str] = frozenset(
    tuple(s + e for s in _FA_NEG_PRESENT_STEMS for e in _FA_PRESENT_ENDINGS)
    + tuple(s + e for s in _FA_NEG_PAST_STEMS for e in _FA_PAST_ENDINGS)
)
#: Every whole-token cue of the table.
FA_NEG_WORDS: frozenset[str] = frozenset(_FA_NEG_FREE) | _FA_NEG_VERB_FORMS
#: The continuous prefix written SOLID: نمی + at least :data:`FA_NEG_PREFIX_MIN_REST` more letters (« نمیشود »).
FA_NEG_PREFIX = "نمی"
FA_NEG_PREFIX_MIN_REST = 2
#: The perfect / copula clitics a negated verb may be written SOLID with (« نکردهاند », « نشدهاست »).
FA_NEG_CLITICS: frozenset[str] = frozenset({"ام", "ای", "است", "ایم", "اید", "اند"})
#: The clitic rule applies to the negated VERB forms only, never to a free word (« نه » + « ای » is not a verb).
_FA_NEG_CLITIC_HOSTS: frozenset[str] = _FA_NEG_VERB_FORMS
#: W1-7 (R-FA-SB site 4): the ``\w+`` tokenizer, split at the rule's switches only while a boundary view is read.
_FA_TOKEN = WordTokenizer()


def _fa_neg_token(tok: str) -> bool:
    if tok in FA_NEG_WORDS:
        return True
    if tok.startswith(FA_NEG_PREFIX) and len(tok) - len(FA_NEG_PREFIX) >= FA_NEG_PREFIX_MIN_REST:
        return True
    return any(tok.endswith(c) and tok[: -len(c)] in _FA_NEG_CLITIC_HOSTS for c in FA_NEG_CLITICS)


def fa_neg_cues(folded: str) -> list[tuple[int, int]]:
    """The Persian negation cue positions (folded ``(start, end)``, whole tokens, in text order) of an fa view's
    folded text. Never consulted for any other chunk (:meth:`FoldRules.extra_neg_cues`)."""
    return [(m.start(), m.end()) for m in _FA_TOKEN.finditer(folded) if _fa_neg_token(m.group(0))]


# --------------------------------- R-147-15: the negation cues of fr / de / it / pt / ar and the narrower refusal
#: Owner ruling R-147-15 (session 147, option (c); lane s147-neg, D-1666): a chunk whose language label is EXACTLY one
#: of these gets a per-language negation cue table (the R-142-77 pattern: :meth:`FoldRules.extra_neg_cues`, never the
#: global ``km.claims.support.NEG`` list, which every chunk of every language reads) TOGETHER WITH the narrower
#: affirming refusal (:meth:`NegCueRules.governing_refusal`, ``km.claims.support.governing_cues``). Language
#: activation is untouched (CLM.12): the tables only add cue words for chunks already labelled so.
#:
#: Each table is matched on the DEFAULT fold (NFKC + casefold, F4 punctuation), whole tokens only, so one entry covers
#: every letter case and the typographic apostrophe; no entry is a word the default reader already reads (« no »,
#: « nunca », « sin », « not » stay in the global list and are read for these chunks as before). Homographs left out ON
#: PURPOSE, each a common non-negating word: fr « plus » (more), « point » (point), « personne » (person); it « ne »
#: (the pronoun 'of it'; the accented « né » is in); ar « ما » (also 'what' / 'which'), « كلا » (also 'both'), « إلا »
#: (except). The lists were fixed after the zero-model two-direction replay of the stored extractions (R-147-13;
#: conditions C-1 .. C-4 of REVIEW-W112-r2; the counts and the per-cue table are the lane's REPORT, the replay itself is
#: kept local-only, LANE.09) by a rule set before any flip was read (a cue whose sole-cue refusals of affirming facts
#: were at least 3 and at least three times the negating facts it alone brought back is left out): that rule removed
#: ar « غير » ('non-' / 'other than') and « عدم » ('lack of'), both lexical negators of a noun rather than of the fact.
#: Fable 5.2 reviews the lists (REV.14). A change to a table is a verdict change for that language's chunks only and moves
#: :data:`NEG_CUE_VERSION`.
NEG_CUE_LANGUAGES: tuple[str, ...] = ("fr", "de", "it", "pt", "ar")
NEG_CUES_FR: frozenset[str] = frozenset(
    {
        "ne",
        "pas",
        "non",
        "sans",
        "jamais",
        "aucun",
        "aucune",
        "aucuns",
        "aucunes",
        "ni",
        "nul",
        "nulle",
        "nuls",
        "nulles",
        "rien",
        "nullement",
        "guère",
    }
)
NEG_CUES_DE: frozenset[str] = frozenset(
    {
        "nicht",
        "nichts",
        "kein",
        "keine",
        "keinen",
        "keinem",
        "keiner",
        "keines",
        "keinerlei",
        "keineswegs",
        "nie",
        "niemals",
        "niemand",
        "niemanden",
        "niemandem",
        "nirgends",
        "nirgendwo",
        "ohne",
        "weder",
        "nein",
    }
)
NEG_CUES_IT: frozenset[str] = frozenset(
    {
        "non",
        "senza",
        "mai",
        "nessun",
        "nessuno",
        "nessuna",
        "né",
        "niente",
        "nulla",
        "neanche",
        "nemmeno",
        "neppure",
        "mica",
    }
)
NEG_CUES_PT: frozenset[str] = frozenset(
    {
        "não",
        "nao",
        "nem",
        "sem",
        "nenhum",
        "nenhuma",
        "nenhuns",
        "nenhumas",
        "jamais",
        "nada",
        "ninguém",
        "ninguem",
        "tampouco",
    }
)
NEG_CUES_AR: frozenset[str] = frozenset(
    {
        "لا",  # not / no (present)
        "لم",  # not (past)
        "لن",  # will not
        "ليس",  # is not, and its person forms
        "ليست",
        "ليسا",
        "ليستا",
        "ليسوا",
        "لست",
        "لسنا",
        "لستم",
        "بدون",  # without
        "دون",  # without (also 'below')
        "بلا",  # without
        "أبدا",  # never
        "ابدا",
        "إطلاقا",  # not at all
        "اطلاقا",
    }
)
#: The per-language tables, by chunk label.
NEG_CUE_TABLES: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "fr": NEG_CUES_FR,
        "de": NEG_CUES_DE,
        "it": NEG_CUES_IT,
        "pt": NEG_CUES_PT,
        "ar": NEG_CUES_AR,
    }
)
#: French elision: « n' » before a word (« n'est », « n'a »). The default tokenizer reads it as the bare letter « n »,
#: so it is its own rule; the apostrophe is the F4-folded one.
FR_ELIDED_NE = re.compile(r"(?<!\w)n'(?=\w)")
#: Arabic: the conjunction clitics و / ف written SOLID with a cue (« ولا », « فلم »). The Arabic marks (harakat, the
#: ``fa_fold.ARABIC_MN`` set) are skipped inside a token: the default fold keeps them on a non-fa chunk, and a mark is
#: not a word character, so « لَا » would otherwise read as two tokens.
AR_NEG_CLITICS: tuple[str, ...] = ("و", "ف")
#: A clitic form that is an everyday word: « فلم » is also 'film'.
AR_NEG_CLITIC_EXCLUDED: frozenset[str] = frozenset({"فلم"})
_AR_TOKEN = re.compile(r"(?:\w|[" + re.escape("".join(sorted(fa_fold.ARABIC_MN))) + r"])+")
_NEG_WORD = re.compile(r"\w+")
#: The narrower refusal's CLAUSE punctuation, as it reads after the default fold (F4 makes the dashes a '-'): a new
#: clause starts after each of these, except a ',' or ':' between two digits (a decimal comma, a time, a ratio); a '-'
#: splits only when set off by a space on both sides (a dash, never a hyphenated word). A quotation mark is NO clause
#: boundary (it delimits a quoted name or value inside a clause: « le mode « actif » n'est pas disponible »).
CLAUSE_PUNCT: frozenset[str] = frozenset(",;:()[]{}!?…،؛؟")
#: A content word of the attribute or the value anchors a claim on its unit when it has at least this many letters
#: (shorter words are mostly function words).
GOVERN_MIN_LETTERS = 4
NEG_CUE_SHA8: str = _sha8(
    {
        "tables": {k: sorted(v) for k, v in NEG_CUE_TABLES.items()},
        "fr_elided_ne": FR_ELIDED_NE.pattern,
        "ar_clitics": list(AR_NEG_CLITICS),
        "ar_clitic_excluded": sorted(AR_NEG_CLITIC_EXCLUDED),
        "ar_marks_skipped": True,
        "clause_punct": sorted(CLAUSE_PUNCT),
        "clause_rule": "no split on ',' / ':' between two digits; '-' splits only with a space on both sides",
        "govern_min_letters": GOVERN_MIN_LETTERS,
        "governing": (
            "an affirming claim is refused / read PARTIAL(polarity) only by a cue that is not part of its value and "
            "lies in a clause holding one of its anchors on the unit (value, entity, a content word of the attribute "
            "or the value); with no anchor on the unit every cue counts"
        ),
    }
)
#: The version of the R-147-15 rule sets, stamped as a suffix on the records they decide (:func:`rules_version_suffix`).
NEG_CUE_VERSION: str = f"neg-cues-1+{NEG_CUE_SHA8}"


def neg_cues_for(language: str, folded: str) -> list[tuple[int, int]]:
    """The negation cue positions (folded ``(start, end)``, in text order) the rule set of ``language`` ADDS to the
    default reader (:data:`NEG_CUE_TABLES`). Read only through :meth:`NegCueRules.extra_neg_cues`."""
    table = NEG_CUE_TABLES[language]
    if language == "ar":
        out = []
        for m in _AR_TOKEN.finditer(folded):
            tok = "".join(c for c in m.group(0) if c not in fa_fold.ARABIC_MN)
            if tok in table or (
                len(tok) > 1
                and tok[0] in AR_NEG_CLITICS
                and tok[1:] in table
                and tok not in AR_NEG_CLITIC_EXCLUDED
            ):
                out.append((m.start(), m.end()))
        return out
    out = [(m.start(), m.end()) for m in _NEG_WORD.finditer(folded) if m.group(0) in table]
    if language == "fr":
        out += [(m.start(), m.end()) for m in FR_ELIDED_NE.finditer(folded)]
    return sorted(out)


@dataclass(frozen=True)
class NegCueRules(FoldRules):
    """The comparison-view rules of a chunk labelled fr / de / it / pt / ar (R-147-15): every registered switch at its
    production value (the view FOLDS exactly as the default rules do), plus the language's negation cue table and the
    narrower affirming refusal. A SUBCLASS, like :class:`FaFoldRules`, so the registered switch set is unchanged.
    ``narrow`` False (the table without the narrower refusal: the owner's option (b)) exists only so the replay can show
    what the narrower rule changes; production uses :data:`NEG_CUE_RULES` only."""

    neg_lang: str = ""
    narrow: bool = True

    def __post_init__(self) -> None:
        if self.neg_lang not in NEG_CUE_TABLES:
            raise ValueError(f"neg_lang must be one of {NEG_CUE_LANGUAGES}, got {self.neg_lang!r}")

    def extra_neg_cues(self, folded: str) -> list[tuple[int, int]]:
        """The language's negation cues (:func:`neg_cues_for`)."""
        return neg_cues_for(self.neg_lang, folded)

    def governing_refusal(self) -> bool:
        """R-147-15: a cue counts against an affirming claim only where it governs the fact (``narrow``)."""
        return self.narrow

    def guard_rules(self) -> FoldRules:
        """A cue table (and, for pt from support-v2.13, the contraction rule) is no fold: the FA-GUARD reads these chunks
        as default-rules chunks."""
        return DEFAULT_RULES


#: The production rule set of each of the five languages (the only states :func:`rules_for_language` returns).
NEG_CUE_RULES: Mapping[str, NegCueRules] = MappingProxyType(
    {lang: NegCueRules(neg_lang=lang) for lang in NEG_CUE_LANGUAGES}
)


#: The chunk label a language PLURALITY may move (ruling R-142-80, decision F-O11 of R-141b-16).
MIXED_LABEL = "mixed"


def rules_for_language(language: object, *, plurality: object = None) -> FoldRules:
    """The fold rules of a chunk by its language LABEL: :data:`FA_RULES` for exactly ``"fa"``, the five languages'
    rule set (:data:`NEG_CUE_RULES`, R-147-15) for exactly ``fr`` / ``de`` / ``it`` / ``pt`` / ``ar``, and the
    :data:`DEFAULT_RULES` object itself for every other value (``en``, ``ru``, ``zh``, ``es``, ``mixed``, ``und``, a
    missing label). This is the only door to F8 and to the five cue tables; a ``mixed`` chunk never gets a cue table.

    Ruling R-142-80 (lane C2b, F-O11's intent): a ``mixed`` chunk whose language-vote PLURALITY is exactly ``"fa"``
    is read as Farsi too. ``plurality`` is the winner of the chunk's paragraph votes (the vote ``chunk_language``
    takes before it decides ``mixed``); it is read for the ``mixed`` label ONLY, and its default (``None``) leaves
    every call as it was."""
    if language == FA_FOLD_LANGUAGE or (language == MIXED_LABEL and plurality == FA_FOLD_LANGUAGE):
        return FA_RULES
    if isinstance(language, str) and language in NEG_CUE_RULES:
        return NEG_CUE_RULES[language]
    return DEFAULT_RULES


def retry_language(emitter_language: object, sibling_language: object) -> object:
    """The label whose rules read a SIBLING in the v2 sibling retry of a claim emitted by a chunk labelled
    ``emitter_language`` (FA-GUARD, ruling R-142-71; design FA-GUARD-D r1 2.2): the sibling's own label when the
    emitter itself selects non-default rules, ``None`` otherwise (``None`` is "a missing label": DEFAULT_RULES through
    :func:`rules_for_language`). So a claim a default-rules chunk emitted is retried exactly as with F8 off, and only
    a claim an fa chunk emitted reads its siblings under their own labels' rules.

    Defined THROUGH :func:`rules_for_language` (never ``== "fa"``), so the guard follows whatever LABEL the selector
    gives F8. It receives no vote: an fa-majority ``mixed`` chunk (F-O11 / R-142-80, HP-M1) reads its OWN view under
    the fa rules through :func:`rules_for_language`'s ``plurality``, but as an emitter here it is a ``mixed`` label
    (its siblings are read under the default rules) and as a sibling it keeps its ``mixed`` label (default rules); the
    FA-GUARD floor tests a sibling as this retry reads it (``km.claims.extract._support_decide``). Pure, no I/O. The one seam that disables the guard AND the floor together (the f1 instrument's arm
    ``on_unguarded`` patches it to answer ``sibling_language``)."""
    # R-147-15: through guard_rules, so an emitter whose rules only ADD negation cues (fr / de / it / pt / ar) retries
    # its siblings exactly as a default-rules emitter does (every sibling under DEFAULT_RULES)
    if rules_for_language(emitter_language).guard_rules() is DEFAULT_RULES:
        return None
    return sibling_language


#: F8's one departure from ``fa_fold``'s F0 under the production (``space``) rule: these fold to a SPACE instead of
#: being deleted. They separate tokens in the default view (a format character is not a word character), so a
#: deletion would JOIN two of today's tokens — measured on the fa pack: 45 right-to-left marks between two letters,
#: all in one PDF-derived document that writes the mark where the half-space belongs
#: (eval/reports/session-142/lanes/fa-ground/probes/p60_pack_probes.out). The ``delete`` rule keeps pure F0.
FA_SEPARATOR_OVERRIDE: frozenset[str] = fa_fold.BIDI_MARKS | fa_fold.BIDI_CONTROLS


#: F8's numeric separators (Farsi DESIGN section 2.6: U+066B is the decimal separator, U+066C the thousands
#: separator). They go with the digit fold under BOTH half-space rules: with the digits folded and the separators
#: left alone, the numeral tokenizer read ``12<U+066B>5`` as two numerals, so the cut value ``12`` was SUPPORTED and
#: the normalised ``12.5`` was not (session-142 lane fa-ground review r1 finding 1). Both characters are
#: punctuation in the default view already, so no token is joined or split; only the numeral reading changes.
#: ``km.common.fa_fold`` carries no separator rule (the value plane has its own: ``km.claims.bounds``), so this
#: is declared here, beside the other departure.
FA_NUMERIC_SEPARATORS: Mapping[str, str] = MappingProxyType({"\u066b": ".", "\u066c": ","})
#: OI-940 (R-142-49 (2), R-142-294): U+066C is unambiguous in the source, the comma it folds to is not (the validator's
#: numeral rule reads ``12,500`` as 12500 AND as 12.5, for every language). Where the source writes it between
#: well-formed thousands groups it is ABSORBED instead (its source span joins the digit before it) and the digit
#: after it JOINS that digit, so the numeral is the whole number and the decimal reading never exists. The test
#: is on the SOURCE, the maximal run of decimal digits and U+066C around the separator: it must be
#: ``\d{1,3}(<U+066C>\d{3})+``, the character before it no digit, separator or point (``.`` ``,`` U+066B), the
#: character after it no digit or comma. Anything else (a group not three digits long, a space, NBSP, half-space,
#: bidi mark or C1 control beside the separator) keeps the ``,`` fold: split over merge (Farsi DESIGN 2.6).
FA_THOUSANDS_SEPARATOR = "\u066c"
_FA_THOUSANDS_RUN = re.compile(r"\d{1,3}(?:\u066c\d{3})+")
_FA_RUN_CHARS = re.compile(r"[\d\u066c]")
_FA_RUN_LEFT_REFUSE = frozenset(".,\u066b\u066c")
_FA_RUN_RIGHT_REFUSE = frozenset(",\u066c")


def fa_thousands_join_at(text: str, i: int) -> bool:
    """True iff ``text[i]`` is a U+066C the fa view absorbs (OI-940): the maximal run of decimal digits and U+066C
    around it is well-formed thousands grouping and nothing numeric is glued to either end."""
    if text[i] != FA_THOUSANDS_SEPARATOR:
        return False
    lo = i
    while lo > 0 and _FA_RUN_CHARS.match(text[lo - 1]):
        lo -= 1
    hi = i + 1
    while hi < len(text) and _FA_RUN_CHARS.match(text[hi]):
        hi += 1
    if _FA_THOUSANDS_RUN.fullmatch(text, lo, hi) is None:
        return False
    if lo > 0 and text[lo - 1] in _FA_RUN_LEFT_REFUSE:
        return False
    return not (hi < len(text) and text[hi] in _FA_RUN_RIGHT_REFUSE)


#: OI-1037 (session 143, lane s143-faground): GLYPH JUNK a broken PDF text layer writes INTO Persian words. Some Persian
#: PDF fonts map a yeh's dots or a joining stroke to a stray code point, so the text layer reads «X<U+0295>یY» for «XیY»
#: (a pattern, no word): the letters are all there, plus one character no Persian word carries. Measured on the
#: kept claim captures of the first Farsi ingest and on the Version 2 pilot clones (lane probes p01-p05, counts only):
#: U+0295 and U+029E are the two junk LETTERS, and Latin combining marks (U+0315, U+030C) sit on Arabic letters.
#: The fa view (both half-space rules) DROPS such a character, and only where it touches Persian writing:
#:   * a junk letter (:data:`FA_GLYPH_JUNK_LETTERS`, a CLOSED set) whose source neighbour on either side, across any
#:     run of marks and junk letters, is an Arabic letter (``fa_fold.ARABIC_LETTER``);
#:   * a combining mark (category Mn) that is NOT an Arabic mark and follows an Arabic letter, directly or across other
#:     marks and junk letters (an Arabic mark is in ``fa_fold.ARABIC_MN`` and F0 already drops it).
#: The character leaves the VIEW only; canon is never touched. A dropped character directly after an emitted one extends
#: that character's source end (as a dropped Arabic mark does), so a view match still maps back to an exact canonical
#: slice (INV.01). A junk letter or a Latin mark with no Arabic letter beside it (Latin / IPA text) is kept as before.
FA_GLYPH_JUNK_LETTERS: frozenset[str] = frozenset({"\u0295", "\u029e"})


def _fa_junk_attached(text: str, i: int, step: int) -> bool:
    """Whether the run of marks / junk letters beside ``text[i]`` (towards ``step``) ends on an Arabic letter."""
    j = i + step
    while 0 <= j < len(text):
        c = text[j]
        if c in fa_fold.ARABIC_LETTER:
            return True
        if c in FA_GLYPH_JUNK_LETTERS or unicodedata.category(c) == "Mn":
            j += step
            continue
        return False
    return False


def fa_glyph_junk_at(text: str, i: int) -> bool:
    """True iff ``text[i]`` is glyph junk the fa view drops (:data:`FA_GLYPH_JUNK_LETTERS`; OI-1037)."""
    ch = text[i]
    if ch in FA_GLYPH_JUNK_LETTERS:
        return _fa_junk_attached(text, i, -1) or _fa_junk_attached(text, i, 1)
    if unicodedata.category(ch) == "Mn" and ch not in fa_fold.ARABIC_MN:
        return _fa_junk_attached(text, i, -1)
    return False


#: OI-1037 T4 (session 143, lane s143-faground; review D-621): the heh forms. U+06C0 (heh with yeh above) is the
#: precomposed form of the heh + hamza-above the fold already reads as a heh (U+0654 is an Arabic mark, F0 drops it), so it
#: folds 1:1 to U+0647 too; both mark the ezafe. U+06D5 (ae) stays OUT (Farsi DESIGN section 2.2, pinned by
#: test_known_better_a_real_letter_difference_never_folds).
FA_HEH_FORMS: Mapping[str, str] = MappingProxyType({"\u06c0": "\u0647"})
#: T4's second half: the EZAFE yeh written as a word of its own after a heh («خانه ی» / «خانه<ZWNJ>ی» for «خانۀ»). A
#: yeh (U+06CC, or the Arabic U+064A the fold reads as one) is dropped from the view when it is a WHOLE token (no word
#: character, Arabic mark or half-space follows it) and the character run before it, back to the nearest other
#: character, is a GAP of >= 1 of :data:`FA_EZAFE_GAP` characters (whitespace and line breaks, the half-space, the
#: zero-width characters, the bidi marks and controls, and the sentence points '.' and '،' a PDF text layer puts there)
#: ending on a word-final heh (U+0647 / U+06C0, optionally with its Arabic marks). A yeh written solid with the heh
#: («ماهی») is a letter of the word and is never dropped, nor one after any other letter, nor one with a bracket, a
#: table pipe or other punctuation on either side (an abjad list label «ی)», a lone table cell «| ی |»): the character
#: after the yeh, too, must be whitespace, a gap character or the end of the text. The test is one rule for the chunk
#: and the claim field alike, so a field «X ی Y» meets a source «X<RLM> ی Y», «X .ی Y» or «X<newline>ی Y» (lane r2
#: sizing: a gap of spaces alone lost 5 + 3 claims the T1-only tree stored; review r2 m1 bounded the gap to this set).
FA_EZAFE_YEH: frozenset[str] = frozenset({"\u06cc", "\u064a"})
_FA_EZAFE_HOSTS: frozenset[str] = frozenset({"\u0647", "\u06c0"})
#: The characters an ezafe yeh's gap may hold (besides any whitespace, line breaks included).
FA_EZAFE_GAP: frozenset[str] = (
    frozenset({fa_fold.ZWNJ, ".", "\u060c"})
    | fa_fold.BIDI_MARKS
    | fa_fold.BIDI_CONTROLS
    | fa_fold.QUOTE_ONLY_ZERO_WIDTH
)


def _fa_word_char(c: str) -> bool:
    return c.isalnum() or c in fa_fold.ARABIC_LETTER


def fa_ezafe_yeh_at(text: str, i: int) -> bool:
    """True iff ``text[i]`` is a stand-alone ezafe yeh the fa view drops (:data:`FA_EZAFE_YEH`; OI-1037 T4)."""
    if text[i] not in FA_EZAFE_YEH:
        return False
    if i + 1 < len(text):
        nxt = text[i + 1]
        if nxt == fa_fold.ZWNJ or not (nxt.isspace() or nxt in FA_EZAFE_GAP):
            return False  # a letter, a mark or a half-space continues a word; a bracket / pipe makes it a label or cell
    j = i - 1
    gap = 0
    while j >= 0 and (text[j].isspace() or text[j] in FA_EZAFE_GAP):
        j -= 1
        gap += 1
    if gap == 0:
        return False
    while j >= 0 and text[j] in fa_fold.ARABIC_MN:
        j -= 1
    return j >= 0 and text[j] in _FA_EZAFE_HOSTS


def _fa_table(zwnj: str) -> Mapping[str, str]:
    # generated from fa_fold's public constants — the composition is never re-derived here (the two-copies lesson)
    keys = set(fa_fold.F0_TABLE) | set(fa_fold.DIGIT_TO_ASCII) | {fa_fold.ZWNJ}
    delta = _FA_DELTAS[zwnj]
    table = {c: fa_fold.fold_view(c, delta)[0] for c in sorted(keys)}
    if zwnj == "space":
        table.update(dict.fromkeys(FA_SEPARATOR_OVERRIDE, " "))
    table.update(FA_NUMERIC_SEPARATORS)
    table.update(FA_HEH_FORMS)
    return MappingProxyType(table)


_FA_TABLES: Mapping[str, Mapping[str, str]] = MappingProxyType(
    {z: _fa_table(z) for z in FA_ZWNJ_RULES}
)


def fa_char_table(zwnj: str = "space") -> Mapping[str, str]:
    """F8's per-character map (source character -> 0..N view characters); any other character is unchanged."""
    return _FA_TABLES[zwnj]


FA_FOLD_ENTRY = FoldEntry(
    "F8",
    "fa_arabic_script",
    "fa chunks only: fa_fold F0 (yeh/kaf, presentation forms, tatweel, Arabic marks) + the half-space and the bidi "
    "marks / controls to a space + Arabic-Indic / Persian digits to ASCII, the Arabic decimal separator U+066B to "
    "'.' and the thousands separator U+066C to ','; a dropped mark belongs to the letter before it; a U+066C between "
    "well-formed thousands groups is absorbed and the digits join; PDF glyph junk touching an Arabic letter (U+0295, "
    "U+029E, a non-Arabic combining mark after an Arabic letter) is dropped; U+06C0 reads as heh and a stand-alone ezafe "
    "yeh after a heh is dropped",
)
FA_FOLD_SHA8: str = _sha8(
    {
        "entry": [FA_FOLD_ENTRY.fid, FA_FOLD_ENTRY.name, FA_FOLD_ENTRY.rule],
        "language": FA_FOLD_LANGUAGE,
        "unidata": fa_fold.UNIDATA_VERSION,
        "tables": {z: dict(t) for z, t in _FA_TABLES.items()},
        "separator_override": sorted(FA_SEPARATOR_OVERRIDE),
        "numeric_separators": dict(FA_NUMERIC_SEPARATORS),
        "thousands_join": (
            "U+066C absorbed into the digit before it when its maximal digit/U+066C run is \\d{1,3}(U+066C\\d{3})+, "
            "the character before the run is not one of . , U+066B U+066C and the one after it is not , or U+066C"
        ),
        "folded_separator_between_digits": "DIGIT_BREAK, never a space",
        "mark_end": "ARABIC_MN directly after an emitted character extends that character's source end",
        "glyph_junk": {
            "letters": sorted(FA_GLYPH_JUNK_LETTERS),
            "rule": (
                "a junk letter whose neighbour on either side, across marks and junk letters, is an ARABIC_LETTER, and a "
                "non-ARABIC_MN combining mark after an ARABIC_LETTER (across marks and junk letters), are dropped; directly "
                "after an emitted character it extends that character's source end"
            ),
        },
        "heh_forms": dict(FA_HEH_FORMS),
        "ezafe_yeh": {
            "yeh": sorted(FA_EZAFE_YEH),
            "hosts": sorted(_FA_EZAFE_HOSTS),
            "rule": (
                "a yeh followed by whitespace, a non-ZWNJ FA_EZAFE_GAP character or the end, after a gap of >= 1 "
                "whitespace or FA_EZAFE_GAP characters ending on a host heh (its ARABIC_MN skipped), is dropped"
            ),
            "gap": sorted(FA_EZAFE_GAP),
        },
    }
)
#: The version of F8, stamped apart from ``VALIDATOR_VERSION`` (which pins the default view only).
FA_FOLD_VERSION: str = f"fa-fold-1+{FA_FOLD_SHA8}"


def rules_version_suffix(rules: FoldRules) -> str:
    """What a support record's rule stamp must ADD for these rules: the fa fold's version for an fa chunk, the R-147-15
    cue version and the language for a chunk of the five languages (``+broad`` on the replay-only state without the
    narrower refusal), empty for every other chunk."""
    if isinstance(rules, NegCueRules):
        return f"+{NEG_CUE_VERSION}+{rules.neg_lang}" + ("" if rules.narrow else "+broad")
    if not isinstance(rules, FaFoldRules):
        return ""
    # W1-7 (OI-1132): a record the SAFE FORM's second reading made also names R-FA-SB (DESIGN-W17-SAFE-r1 2.7, m8)
    return (
        f"+{FA_FOLD_VERSION}"
        + ("" if rules.zwnj == "space" else f"+zwnj-{rules.zwnj}")
        + (f"+{FA_SB_VERSION}" if rules.script_boundary else "")
    )


# ------------------------------------------------------------------------------------ the scanner
_FRAC_RE = re.compile(r"\\frac\{([^{}]*)\}\{([^{}]*)\}")
_TEXT_RE = re.compile(r"\\(?:" + "|".join(LATEX_TEXT_MACROS) + r")\{([^{}]*)\}")
_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_LATEX_KEYS = sorted(LATEX_TABLE, key=len, reverse=True)
_LATEX_RE_LOOSE = re.compile("|".join(re.escape(k) for k in _LATEX_KEYS))
_LATEX_RE_BOUNDED = re.compile(
    "|".join(re.escape(k) + (r"(?![A-Za-z])" if k[-1].isalpha() else "") for k in _LATEX_KEYS)
)
_WRAP_RE = re.compile("[" + re.escape(WRAP_HYPHENS) + r"][ \t]*\r?\n[ \t]*(?=[^\W\d_])")


@dataclass(frozen=True)
class FoldedText:
    """A folded comparison view with BOTH offset maps.

    ``text[i]`` came from ``source[src_start[i]:src_end[i]]`` (a run-break space maps to the
    whitespace it replaced; a :data:`DIGIT_BREAK` maps to the gap between the two digits it separates)."""

    source: str
    text: str
    src_start: tuple[int, ...]
    src_end: tuple[int, ...]

    def orig_span(self, fs: int, fe: int) -> tuple[int, int]:
        """Folded ``[fs, fe)`` (non-empty) -> the original ``[start, end)`` covering it."""
        if not 0 <= fs < fe <= len(self.text):
            raise ValueError(f"folded span out of range: {fs}, {fe} (len {len(self.text)})")
        return self.src_start[fs], self.src_end[fe - 1]

    def folded_pos(self, orig: int) -> int:
        """Original offset -> the first folded index whose source ends after it (``len`` if none)."""
        for i, e in enumerate(self.src_end):
            if e > orig:
                return i
        return len(self.text)


#: compatibility digit classes whose ADJACENT members form one numeral (besides decimal digits)
JOIN_DIGIT_CLASSES = ("<super>", "<sub>")


def _digit_class(source: str, a: int, b: int) -> str | None:
    """The digit RUN class of a one-character source: ``nd`` (a decimal digit), ``super`` / ``sub``
    (a superscript / subscript digit) or another compatibility class; ``None`` for a multi-character
    source (a LaTeX macro). Two digits join only when their sources are ADJACENT and of ONE class, so
    ``V₁₂₈`` stays one numeral while ``10²`` and ``10^{3}`` never become ``102`` / ``103``."""
    if b != a + 1:
        return None
    ch = source[a]
    if unicodedata.category(ch) == "Nd":
        return "nd"
    tag = unicodedata.decomposition(ch).split(" ", 1)[0]
    # only super- / subscript RUNS are one number; enclosed / circled digits (list markers) never join
    return tag if tag in JOIN_DIGIT_CLASSES else None


def fold_text(text: str, *, rules: FoldRules = DEFAULT_RULES) -> FoldedText:
    """Build the folded comparison view of ``text`` (F1-F6; F7 is applied on the folded ``...``).

    Under :class:`FaFoldRules` (an ``fa`` chunk and the claim fields compared with it) every source character
    first passes F8 — ``fa_fold``'s F0, the half-space / digit delta and the two numeric separators — and only
    then F3 / F4. A dropped
    Arabic mark that directly follows an emitted character extends that character's source end (a mark
    belongs to its letter, so an anchor never ends between a letter and its harakat); nothing else is ever
    absorbed — except a U+066C between well-formed thousands groups (:func:`fa_thousands_join_at`, OI-940), which
    joins the digit before it and the digit after it. A half-space or bidi character between two digits is a
    :data:`DIGIT_BREAK`, never a grouping space."""
    fa = _FA_TABLES[rules.zwnj] if isinstance(rules, FaFoldRules) else None
    raw: list[tuple[str, int, int]] = []  # (char, src_start, src_end) after F2 / F5 / F6
    latex_re = _LATEX_RE_BOUNDED if rules.latex_word_boundary else _LATEX_RE_LOOSE
    i, n = 0, len(text)
    while i < n:
        m = _FRAC_RE.match(text, i)
        if m:
            raw.extend((c, m.start(1) + k, m.start(1) + k + 1) for k, c in enumerate(m.group(1)))
            raw.append(("/", m.end(1), m.start(2)))
            raw.extend((c, m.start(2) + k, m.start(2) + k + 1) for k, c in enumerate(m.group(2)))
            i = m.end()
            continue
        m = _TEXT_RE.match(text, i)
        if m:
            raw.extend((c, m.start(1) + k, m.start(1) + k + 1) for k, c in enumerate(m.group(1)))
            i = m.end()
            continue
        m = latex_re.match(text, i)
        if m:
            raw.extend((c, i, m.end()) for c in LATEX_TABLE[m.group(0)])
            i = m.end()
            continue
        m = _LINK_RE.match(text, i)
        if m:
            raw.extend((c, i + 1 + k, i + 2 + k) for k, c in enumerate(m.group(1)))
            i = m.end()
            continue
        ch = text[i]
        if rules.f2_hyphenation and ch in WRAP_HYPHENS and i > 0 and text[i - 1].isalpha():
            w = _WRAP_RE.match(text, i)
            if w:
                i = w.end()
                continue
        if ch in MARKUP_DROP:
            i += 1
            continue
        if ch == "\\" and i + 1 < n and text[i + 1] in ESCAPABLE:
            i += 1
            continue
        raw.append((ch, i, i + 1))
        i += 1
    chars: list[str] = []
    ss: list[int] = []
    se: list[int] = []
    in_ws = False
    ws_zw = (
        False  # F8: the pending whitespace run is made of folded half-spaces / bidi characters only
    )
    ws_s = ws_e = 0
    last_src = (-1, -1)
    join_digit = False  # OI-940: the last source character was an absorbed U+066C
    for ch, a, b in raw:
        zw = False
        if (
            fa is not None
            and ch == FA_THOUSANDS_SEPARATOR
            and b == a + 1
            and chars  # never empty here: the join test needs a digit at text[a - 1], so chars[-1] is its fold
            and fa_thousands_join_at(text, a)
        ):
            se[-1] = b
            last_src = (last_src[0], b)
            join_digit = True
            continue
        if fa is not None and b == a + 1 and fa_glyph_junk_at(text, a):
            # OI-1037: PDF glyph junk touching Persian writing leaves the view; after an emitted character it belongs
            # to that character's source span, as a dropped Arabic mark does
            if chars and not in_ws and se[-1] == a:
                se[-1] = b
                last_src = (last_src[0], b)
            continue
        if fa is not None and b == a + 1 and fa_ezafe_yeh_at(text, a):
            # OI-1037 T4: a stand-alone ezafe yeh after a heh leaves the view; it sits after a separator run, so it is
            # inside that run's source span (the run's emitted space maps over it), never inside a letter's
            continue
        if fa is not None:
            mapped = fa.get(ch)
            if mapped is not None:
                if not mapped:
                    if ch in fa_fold.ARABIC_MN and chars and not in_ws and se[-1] == a:
                        se[-1] = b
                        last_src = (last_src[0], b)
                    continue
                zw = mapped == " "  # a format character folded to a separator (never a real space)
                ch = mapped
        for c in unicodedata.normalize("NFKC", ch).casefold().translate(_PUNCT):
            if c.isspace():
                if not in_ws:
                    ws_s = a
                    ws_zw = zw
                else:
                    ws_zw = ws_zw and zw
                in_ws, ws_e = True, b
                continue
            if in_ws and chars:
                chars.append(DIGIT_BREAK if ws_zw and c.isdigit() and chars[-1].isdigit() else " ")
                ss.append(ws_s)
                se.append(ws_e)
            elif (
                rules.digit_join_break
                and not join_digit
                and c.isdigit()
                and chars
                and chars[-1].isdigit()
                and (a, b) != last_src
                and not (
                    last_src[1] == a
                    and _digit_class(text, *last_src) is not None
                    and _digit_class(text, *last_src) == _digit_class(text, a, b)
                )
            ):
                chars.append(DIGIT_BREAK)
                ss.append(last_src[1])
                se.append(max(last_src[1], a))
            in_ws = False
            join_digit = False
            chars.append(c)
            ss.append(a)
            se.append(b)
            last_src = (a, b)
    return FoldedText(text, "".join(chars), tuple(ss), tuple(se))


def fold(s: str, *, rules: FoldRules = DEFAULT_RULES) -> str:
    """The folded form of a claim FIELD (surrounding `` .,;:`` trimmed)."""
    return fold_text(s or "", rules=rules).text.strip(" .,;:")
