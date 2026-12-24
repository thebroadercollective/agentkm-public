"""Langdetect stage — fastText lid.176 paragraph-level language detection.

Wave 3a Task 10 (FR-I3; addendum M13: Gate A's OCR_LANG_MISMATCH sub-check is
evaluated HERE, after langdetect — all other Gate A checks fired at parse/ocr).
Pinned contract: docs/plans/wave-3a-spine-ingest.md. Rewritten for E8 spec §A2
(owner ruling 2026-09-02): paragraphs carry their REAL ISO code and `foreign` is retired.

Paragraph rule (spec §A2.1). Paragraphs are the canonical text split on blank lines (fences from
the ONE shared scanner, ``km.ingest.fences``). Lane CODELABEL row CL-2 (plan 3.2, owner rulings
R-122-31 "chunk language = the prose language; code does not vote" and R-126-8 option A) sorts
every paragraph into a KIND before the model is asked anything:

  (a) a CODE fence (every fence whose info string is not ``figure-text``, an empty one included —
      CL-1 review MINOR-4, decided) is STRUCTURAL: 'und', no model call, no vote, no inheritance;
  (b) code FURNITURE — a single-line, whitespace-free, Latin-only (``^[A-Za-z0-9_+#.-]+$``)
      paragraph of <= 15 characters immediately followed by a CODE fence (a tab label ``js``, a
      file name) — is STRUCTURAL;
  (c) a FIGURE-TEXT fence is NOT code (OI-573): its BODY (delimiter lines excluded) is labelled by
      the paragraph rule below and may inherit like prose, but it NEVER votes in `doc_language` or
      `page_language` (s119 measured that letting it vote adds OCR_LANG_MISMATCH regions; the
      plan's P-V arm moved a real en document to mixed);
  (c') a figure-text body with fewer than `FIGURE_SHORT_LETTERS` (10) letters casts NO own label
      (no model call): after the document label is known it takes the CONTEXT label of rule (d),
      marked inherited so it never votes and never feeds another paragraph;
  (d) CONTEXT (:func:`context_label`) = the nearest non-structural, non-inherited VOTING paragraph
      label in canon order (previous first at equal distance, no distance cap, no script guard —
      code script is not evidence of natural language), else the document language. Every
      structural paragraph's context is stored in ``documents.meta.paragraph_context`` so the
      chunker can give a CODE-ONLY chunk its context (``chunk.chunk_language``).
  ``[[IMAGE: …]]``-, ``[[FIGURE …]]``- and ``[[GRAPHIC-DROPPED …]]``-only paragraphs stay STRUCTURAL
  markers as before. Every other paragraph is PROSE, over lid.176's top-1 `raw` at confidence `conf`:

  R1  conf < `langdetect.min_confidence` (0.5)                       -> 'und' (WEAK)
  R2  `raw` has no `km.common.lang.FASTTEXT_SCRIPTS` entry           -> 'und' (a label no
      table can place must not mint an unplaceable chunk language)
  R3  `raw` not active AND len(normalized) < `foreign_min_chars` (30) -> 'und' (the pinned junk
      bar: lid.176 calls ')' Spanish at 0.9994)
  R4  CREDIBILITY — no script of `FASTTEXT_SCRIPTS[raw]` has a non-zero CHARACTER share
      in the paragraph                                                -> 'und'
  R5  LAUNDERING — the word-unit mass of the UNIQUELY OWNED scripts (`UNIQUE_SCRIPT_OWNER`:
      HAN->zh, ARABIC->fa) that `raw`'s own scripts do NOT include reaches
      `[languages].foreign_script_share` (0.30), on a paragraph past the length bar
                                                                      -> that script's owner
  R5b SIZE FLOOR — a candidate script with fewer than `LAUNDER_MIN_SCRIPT_CHARS` (40) LETTERS
      in the paragraph never enters R5's candidate set. A shorter minority-script run is a
      title, a name or a citation fragment: it cannot carry a claim worth re-stratifying,
      however large its word-unit share looks (`script_unit_shares` weighs a Han run at ~1 unit
      per 2.5 characters against 1 unit per Latin TOKEN, which inflates a quoted headline
      against a long English citation tail — the 10 kanji-only Japanese headlines the §A2
      demonstration stopped on, at 11-15 Han letters each). Applies to the ARABIC arm equally.
  R5a KANA VETO — the Han-owned half of R5 is refused when the paragraph's CHARACTER-level
      `Script.OTHER` letter share exceeds `HAN_OTHER_VETO_RATIO` (0.20) x its HAN share.
      Kana and hangul are OTHER, so OTHER beside Han means Japanese or Korean hanja, not
      Chinese. This is the SECOND door on the owner rule "ja must never become zh": the
      structural exclusion keys on a `ja` RAW label and cannot see a Japanese-titled ENGLISH
      bibliography line, which is what the §A2 demonstration stopped on (23 `en -> zh`).
  R5c AR→FA VETO (Farsi DESIGN §2.1.5) — only while `fa` is ACTIVE: a RAW `ar` paragraph with
      >= `FA_VETO_MIN_PERSIAN_LETTERS` (3) Persian-only letters (پ چ ژ گ ی ک) and no ة
                                                                      -> 'fa'
      (a raw ur/ckb/ps label is never touched; nothing is relabelled INTO `ar`)
  R5d AR->FA ARABIC LETTER FORMS (OI-985 (b), R-142-238) — HELD: off unless `R5D_ENABLED` (default False, D-495,
      until the OI-985 (a) reading, R-143-16); then only while `fa` is ACTIVE, on a RAW
      `ar` paragraph R5c declined: Persian TYPED with the Arabic yeh / kaf (U+064A / U+0643, a
      legacy keyboard, code page or PDF glyph map) carries none of R5c's letters, so the evidence
      is lid.176's own label of the paragraph with those two letters written in their Persian
      forms (`km.common.fa_fold.F0_SUBST`). The paragraph must carry at least one of them, no ة,
      no letter of another Arabic-script language (`NON_PERSIAN_ARABIC_SCRIPT_LETTERS`) and an
      ال-prefix share no higher than `FA_AL_PREFIX_FLAG_SHARE`; the second label must be `fa` at
      the paragraph's own confidence floor                            -> 'fa'
      (same keys as R5c: raw `ar` only, only out of `ar`; one extra lid.176 call, only for a raw
      `ar` paragraph that passes the cheap guards)
  R6  otherwise                                                       -> `raw`

OI-1305: a TABLE is read from its words, never its layout (:func:`_table_words`); a digit-heavy
non-active figure body its words do not support abstains; and between detection and smoothing
:func:`settle_home_language` lets a paragraph contradict its document in a language of the SAME
script only when its words alone say so. A set-aside reading is recorded with its span and reason
in paragraph_flags. Page and caption calls have no document and skip the last step.

'und' means WEAK, not "no language": `smooth_paragraph_labels` then fills each WEAK paragraph
from the nearest NON-INHERITED neighbour within `smoothing_max_distance` (previous first at
equal distance), else the document majority — accepting a candidate only when it is
SCRIPT-COMPATIBLE with the paragraph. Inherited labels are never sources for further
inheritance and never vote at document level.

Roll-ups (§A2.3) count votes over real ISO codes; `und` (and a stored `foreign`) abstain.
`doc_language` is the plurality, with `mixed` decided over the FIRST-CLASS votes alone: the
winner must be first-class and the first-class runner-up must hold >= `mixed_secondary_fraction`
of the first-class votes, so a third language can neither create nor destroy `mixed`. OI-638
(session 143, dark by default): with `[langdetect].mixed_min_mass_share` set, a DOCUMENT `mixed`
verdict also needs that runner-up to hold that share of the first-class voting LETTER mass, else
the document takes its plurality winner (`_mass_floor`: it never changes a winner and never
creates `mixed`); page, OCR-page and chunk roll-ups do not read it.
`page_language` is a STRICT plurality over ACTIVE codes only (a German page is not an en-vs-ru
contradiction), and `gate_a_lang` fires only on an ACTIVE-vs-ACTIVE disagreement.

Retirement of `foreign` (supersedes the OI-43 paragraph this replaces). No stage MINTS `foreign`
any more — OI-43's real requirement (a ~95% German document with a few English citation
paragraphs must not be called `en`) is delivered better by the plurality over real codes, which
calls it `de`. What still ACCEPTS the value, because live rows carry it until the E-smoke reset:
`documents.language` (text column, no CHECK — 7 rows); `doc_language`, where it abstains;
`_span_language`, where a stored `foreign` paragraph abstains and a stored `foreign` DOCUMENT
language still falls back to 'und' (`km.common.lang.script_of_code` cannot place it), while a
placeable code like `de` now survives that defensive branch; migration 0039's
`km.lang_regconfig`, which returns NULL for it and so keeps today's russian||english union.
The consumers these real labels exist for are `km.claims.strata.stratum_failing` and
`km.common.lang.tier_of`: a `Tier.UNSUPPORTED` language's claims degrade to advisory without
activating anything (OI-262), which is what `foreign` could never express.

Handler: sets `documents.language`; stores `documents.meta.paragraph_langs` as
`[[start, end, lang], ...]` canonical spans (the Task-11 chunker derives `chunks.language` from
exactly that shape) plus `documents.meta.paragraph_langs_raw` as
`[[start, end, raw, conf, inherited], ...]` for the CHANGED paragraphs only (the audit trail for
"why is this chunk `de`?") plus (CL-2) `documents.meta.paragraph_context` as
`[[start, end, kind, context], ...]` for every STRUCTURAL paragraph (rule (d)'s input) plus (FA-19, only for a
document with at least one flagged paragraph) `documents.meta.paragraph_flags` as `[[start, end, flag], ...]`, the
report-only low-confidence flags of `fa` paragraphs and the OI-1305 abstentions (stale keys retracted); runs `gate_a_lang` over OCR transcript languages
(region-scoped OCR_LANG_MISMATCH -> apply_quarantine; the doc itself continues); NextJob(`chunk`).

The lid.176.bin model (~130 MB, fetched at setup — deploy/fetch-models.sh) is
loaded once per process, lazily, at module level.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from collections import Counter
from dataclasses import dataclass, field
from typing import NamedTuple, cast

from sqlalchemy import text as sqltext
from sqlalchemy.engine import Connection

from km.common import fa_fold
from km.common.config import REPO_ROOT, ConfigError
from km.common.lang import (
    DEFAULT_ACTIVE,
    DEFAULT_FIRST_CLASS,
    FASTTEXT_SCRIPTS,
    HAN_OTHER_VETO_RATIO,
    LAUNDER_MIN_SCRIPT_CHARS,
    SCRIPT_RANGES,
    TIE_BREAK_ORDER,
    UNIQUE_SCRIPT_OWNER,
    Script,
    script_of,
    script_shares,
    script_unit_shares,
)
from km.common.lang import DEFAULT_FOREIGN_SCRIPT_SHARE as _REGISTRY_FOREIGN_SCRIPT_SHARE
from km.common.lang import active as active_languages
from km.common.lang import first_class as cfg_first_class
from km.common.lang import foreign_script_share as cfg_foreign_script_share
from km.common.lang import smoothing_max_distance as cfg_smoothing_max_distance
from km.common.lang import smoothing_min_letters as cfg_smoothing_min_letters
from km.common.spanmap import canon_paths, read_canon_file
from km.ingest import fences
from km.ingest.gates import GateOutcome, gate_a_lang, ocr_lang_mismatch_admitted
from km.ingest.pagetext import PageText, read_pagetexts
from km.ingest.quarantine import apply_quarantine
from km.orchestrator.core import Job, NextJob, StageContext, StageResult
from km.orchestrator.registry import register

MODEL_PATH = REPO_ROOT / "models" / "lid.176.bin"

DEFAULT_MIN_CONFIDENCE = 0.5
DEFAULT_MIXED_SECONDARY_FRACTION = 0.2
# A 'foreign' vote needs a paragraph long enough for lid.176 to be meaningful
# (whitespace-normalized chars). Corpus-measured: text-dump articles carry
# one-character "paragraphs" (math notation: 'y', 'i', ')') that lid.176
# confidently labels es/sv/it — without this bar, 183 such junk votes flipped
# a 96-paragraph-English doc to 'foreign'. {en, ru} voting is deliberately
# NOT length-gated: that behavior predates OI-43 and existing calls must hold.
DEFAULT_FOREIGN_MIN_CHARS = 30

DEFAULT_ACTIVE_SET: frozenset[str] = frozenset(DEFAULT_ACTIVE)
#: The `mixed` rule's key — NOT the active set (fold ruling R-3, spec §A2.3).
DEFAULT_FIRST_CLASS_SET: frozenset[str] = frozenset(DEFAULT_FIRST_CLASS)
DEFAULT_FOREIGN_SCRIPT_SHARE: float = _REGISTRY_FOREIGN_SCRIPT_SHARE

#: The registry's PINNED tie-break order (km.common.lang.TIE_BREAK_ORDER = en, ru, zh, fa) —
#: what keeps the pinned `en >= ru -> en` behaviour when the roll-ups are generalized past two
#: languages. It is read from the stated tuple and NOT from `enumerate(KNOWN)` (OI-394): a
#: query-side registry row (de, es) must not re-rank tied votes on the corpus side.
LANG_ORDER: dict[str, int] = {code: i for i, code in enumerate(TIE_BREAK_ORDER)}

# `UNIQUE_SCRIPT_OWNER` ({HAN: 'zh', ARABIC: 'fa'}) comes from the registry (Task 1b step 4b).
# Do NOT rebuild it here, and do NOT reach for `language_for_script` instead: that helper is
# ACTIVE-keyed and its contract is pinned by Task 1's tests, while rule R5 must be active-set
# independent (Fable code review M3-4).


#: Paragraph KINDS (lane CODELABEL row CL-2, plan 3.2). ``prose`` is the default and the only kind
#: that VOTES; the three structural kinds never call the model; the two figure kinds are labelled
#: (by content, or — short — by context) but never vote.
KIND_PROSE = "prose"
KIND_CODE = "code"  # (a) a fence whose info string is not figure-text
KIND_FURNITURE = "furniture"  # (b) a tab label / file name right before a CODE fence
KIND_MARKER = "marker"  # [[IMAGE: …]] / [[FIGURE …]] / [[GRAPHIC-DROPPED …]]-only
KIND_FIGURE = "figure_text"  # (c) a figure-text fence body with >= FIGURE_SHORT_LETTERS letters
KIND_FIGURE_SHORT = "figure_text_short"  # (c') fewer letters: context label, no model call
#: Kinds that never vote at document or page level, whatever their label.
NON_VOTING_KINDS = frozenset(
    {KIND_CODE, KIND_FURNITURE, KIND_MARKER, KIND_FIGURE, KIND_FIGURE_SHORT}
)
#: Kinds whose ``documents.meta.paragraph_context`` row the chunker reads (rule (d)).
STRUCTURAL_KINDS = frozenset({KIND_CODE, KIND_FURNITURE, KIND_MARKER})

#: Rule (c'): a figure-text body with fewer letters than this casts no own label (plan 3.2(c') r2
#: (MINOR-7), the s119 F-e' predicate; p12 measured it moves 70 chunks against the r1 prototype
#: while a floor-to-'und' would have mislabelled 215 that are right today).
FIGURE_SHORT_LETTERS = 10

#: Rule (b)'s furniture grammar (plan 3.2(b); zhl0 ZHL0-2 arm LBLL) and its length bar.
_FURNITURE_RE = re.compile(r"^[A-Za-z0-9_+#.\-]+$")
FURNITURE_MAX_CHARS = 15


class ParagraphLabel(NamedTuple):
    """One paragraph's label, with everything the roll-ups and the demonstration need.

    `label` is the FINAL (possibly inherited) label; `raw` is lid.176's top-1 before any rule;
    `inherited` marks a label the smoothing pass (or rule (c')'s context) supplied — inherited
    labels never vote at document level (spec §A2.2; measured: letting them vote flips two RU
    articles to `mixed`). `structural` marks a code fence, code furniture or a pipeline marker:
    no model call, no vote, no inheritance. `kind` is the CL-2 paragraph kind (``KIND_*``); a
    figure-text paragraph is NOT structural (it is labelled) but never votes.
    """

    span: tuple[int, int]
    label: str
    conf: float
    raw: str
    inherited: bool = False
    structural: bool = False
    kind: str = KIND_PROSE
    #: OI-1305: why a confident reading was set aside (``numeric-figure`` / ``home-language``).
    abstention: str | None = None

    @property
    def votes(self) -> bool:
        """Casts a document/page vote: confident PROSE only (never inherited, structural or figure)."""
        return (
            self.kind == KIND_PROSE
            and not self.inherited
            and not self.structural
            and self.label not in ("und", "foreign")
        )


_MODEL = None  # lazy singleton — load_model takes ~1 s and ~130 MB


def _get_model():
    global _MODEL
    if _MODEL is None:
        if not MODEL_PATH.exists():
            raise ConfigError(
                f"fastText model not found at {MODEL_PATH}. models/ is gitignored and "
                "fetched at setup time — run deploy/fetch-models.sh to download lid.176.bin."
            )
        import fasttext  # lazy: keep the module importable without the wheel

        _MODEL = fasttext.load_model(str(MODEL_PATH))
    return _MODEL


# ---------------------------------------------------------------------------
# pure detection functions
# ---------------------------------------------------------------------------


def split_paragraphs(text: str) -> list[tuple[int, int, bool]]:
    """Paragraph spans over canonical text: (start, end, is_fenced).

    A paragraph is a maximal run of non-blank lines; blank (whitespace-only)
    lines separate paragraphs. A fenced block is ONE paragraph even across
    internal blank lines; its span is exactly the shared scanner's
    (``km.ingest.fences.scan_fences``: opener at any indentation, bare
    CommonMark closer, an unclosed fence runs to the end of the text). Spans
    exclude the trailing newline.
    """
    lines = fences.split_lines(text)
    fence_at = {f.start: f for f in fences.scan_fences(text)}

    spans: list[tuple[int, int, bool]] = []
    cur_start: int | None = None
    cur_end = 0

    def flush() -> None:
        nonlocal cur_start
        if cur_start is not None and cur_end > cur_start:
            spans.append((cur_start, cur_end, False))
        cur_start = None

    i, n = 0, len(lines)
    while i < n:
        start, end, body = lines[i]
        fence = fence_at.get(start)
        if fence is not None:
            flush()  # a fence opener ends any accumulated prose paragraph
            spans.append((fence.start, fence.end, True))
            while i < n and lines[i][0] <= fence.end:
                i += 1
            continue
        if not body.strip():
            flush()
        else:
            if cur_start is None:
                cur_start = start
            cur_end = end
        i += 1
    flush()
    return spans


def _script_letter_count(text: str, script: Script) -> int:
    """Letters of ``script`` in ``text``, counted the way :func:`script_shares` counts them
    (letters only — digits, punctuation and CJK joiners never count). R5b's input."""
    return sum(1 for ch in text if ch.isalpha() and script_of(ch) is script)


def _han_relabel_vetoed(char_shares: dict[Script, float]) -> bool:
    """R5a — the KANA VETO (spec §A2.1; orchestrator ruling, session 64).

    Han-owned re-attribution (`-> zh`) is refused when the paragraph carries `Script.OTHER`
    letters out of proportion to its Han letters. Kana and hangul are OTHER (no KNOWN language
    owns them), so OTHER standing next to Han is the evidence that the Han is JAPANESE or
    Korean hanja, not Chinese.

    This is a SECOND door on the same owner rule ("ja must never become zh"), and it is needed
    because the structural BL-1 exclusion keys on fastText's RAW label: a Japanese-titled
    ENGLISH bibliography line is labelled `en`, so HAN is never excluded from the candidate set,
    while `script_unit_shares` DROPS OTHER by construction and the kana contributes nothing to
    the mass that clears `foreign_script_share`. The E8 §A2 demonstration stopped on exactly 23
    such lines (all `en -> zh`, other/han ~= 0.44).

    CHARACTER-level on purpose — the unit-weighted view is the one that cannot see kana at all.
    Measured 2026-09-02: the stopped lines 0.44, the real `ZH_EN_MIXED` fixture and pure Chinese
    0.00, Korean hanja ~7.2, so the 0.20 ratio (`km.common.lang.HAN_OTHER_VETO_RATIO`) separates
    them by more than an order of magnitude in both directions.
    """
    han = char_shares.get(Script.HAN, 0.0)
    return char_shares.get(Script.OTHER, 0.0) > HAN_OTHER_VETO_RATIO * han


#: Farsi DESIGN §2.1.5 — the Persian LETTER EVIDENCE. **ONE OWNER (FA-20, session 142):** the
#: paragraph veto below (R5c) and the query-side branch (``km.retrieval.qlang``) read THESE
#: values; ``tests/unit/ingest/test_langdetect_fa_flag_and_constants.py`` pins the two sides in
#: lockstep, boundary rows included. Change a value here and both sides move together.
#:
#: Letters Persian writes and Arabic does not (پ چ ژ گ). NOT a Persian test on their own: Urdu,
#: Pashto and Sorani write them too.
PERSIAN_NOT_ARABIC_LETTERS = frozenset("\u067e\u0686\u0698\u06af")
#: The Persian yeh / keheh (ی ک) — also Urdu, Sorani and Pashto letters, which is why the
#: paragraph relabel keys on RAW == ``ar`` only and the query side counts them against a floor.
PERSIAN_YEH_KEHEH = frozenset("\u06cc\u06a9")
#: Every letter that counts as Persian evidence in a raw-``ar`` paragraph (the six letters).
PERSIAN_ONLY_LETTERS = PERSIAN_NOT_ARABIC_LETTERS | PERSIAN_YEH_KEHEH
#: ة (taa marbuta) is Arabic morphology Persian orthography does not use productively: its
#: presence refuses the relabel on both sides.
ARABIC_TAA_MARBUTA = "\u0629"
#: Letters of OTHER Arabic-script languages that Persian orthography never uses — Urdu
#: ٹ ڈ ڑ ں ھ ہ ے, Pashto ټ ډ ړ ږ ښ ګ ڼ ۍ ې, Sorani / Kurdish ڕ ڵ ۆ ێ ە, Sindhi ڄ ڃ ڇ ڙ ڻ ڦ.
#: The QUERY side refuses a relabel on one of them (an unsure Urdu question must not be answered
#: in Persian). The PARAGRAPH veto does not consult it: it keys on the raw label instead, and
#: TC-FA-1's reading found no Urdu / Sorani / Pashto unit that lid.176 calls ``ar``.
NON_PERSIAN_ARABIC_SCRIPT_LETTERS = frozenset(
    "\u0679\u0688\u0691\u06ba\u06be\u06c1\u06d2"
    "\u067c\u0689\u0693\u0696\u069a\u06ab\u06bc\u06cd\u06d0"
    "\u0695\u06b5\u06c6\u06ce\u06d5"
    "\u0684\u0683\u0687\u0699\u06bb\u06a6"
)
#: THE floor, for both sides: the paragraph relabel fires at >= this many Persian-only letters
#: (and no ة), and the query side needs this many ی / ک when no letter of
#: :data:`PERSIAN_NOT_ARABIC_LETTERS` is present. 3, because TC-FA-1's bar (iv) plants up to 2
#: ی / ک per genuine Arabic unit and allows <= 0.02 false relabels (read 0 of 1,887 and, with
#: k = 1 as the known-bad arm, 0.15: docs/plans/session-142/farsi/TEST-CARD-TC-FA-1.md).
FA_VETO_MIN_PERSIAN_LETTERS = 3
#: The ال-prefix share of Arabic-script words above which an fa paragraph WITHOUT Persian-only
#: letters is flagged low-confidence (DESIGN §2.1.5 second bullet). An UNLABELLED PRIOR, never
#: a route: the flag relabels nothing (split-over-merge; never relabel INTO ``ar``).
FA_AL_PREFIX_FLAG_SHARE = 0.25
#: The flag name stored in ``documents.meta.paragraph_flags`` rows (FA-19).
FLAG_FA_ARABIC_MORPHOLOGY = "fa_arabic_morphology"

#: Any Arabic-script code point, built from the registry's ranges (one C-level scan of a
#: canonical text; :func:`fa_low_confidence_flags` uses it to leave every other document alone).
_ARABIC_SCRIPT_RE = re.compile(
    "[" + "".join(f"{chr(lo)}-{chr(hi)}" for lo, hi in SCRIPT_RANGES[Script.ARABIC]) + "]"
)


def _persian_only_count(text: str) -> int:
    return sum(1 for ch in text if ch in PERSIAN_ONLY_LETTERS)


def _ar_to_fa_veto(text: str, *, raw: str, active: frozenset[str]) -> bool:
    """True iff a RAW ``ar`` paragraph is Persian by letter evidence (Farsi DESIGN §2.1.5).

    Inert unless ``fa`` is ACTIVE, so the deployed en/ru/zh behaviour is untouched. A raw
    ``ur``/``ckb``/``ps`` (or any non-``ar``) label never reaches the evidence test (TC-FA-1 bar
    i), and the rule only ever relabels OUT of ``ar`` (bar ii)."""
    if raw != "ar" or "fa" not in active:
        return False
    if ARABIC_TAA_MARBUTA in text:
        return False
    return _persian_only_count(text) >= FA_VETO_MIN_PERSIAN_LETTERS


#: OI-985 (b) / R5d: the two Arabic letter forms Persian is often typed with — Arabic yeh U+064A and Arabic kaf
#: U+0643 — and their Persian forms. ONE owner: ``km.common.fa_fold.F0_SUBST`` (the grounding fold reads the same
#: map); alef maksura U+0649 stays out, as it does there (Farsi DESIGN 2.2).
ARABIC_YEH_KAF: frozenset[str] = frozenset(fa_fold.F0_SUBST)
_ARABIC_FORMS_TO_PERSIAN = str.maketrans(dict(fa_fold.F0_SUBST))


#: OI-985 (b): R5d is HELD, default OFF (controller D-495 on the FULL review's condition; owner R-143-16: the OI-985 (a)
#: real-Arabic reading decides whether R5d ships for the re-ingest). Turning it on is a one-line code change with its
#: own scoped review (REV.01). While False, R5d makes no model call and changes no label.
R5D_ENABLED = False

#: Characters that carry no letter: format (bidi marks, ZWNJ / ZWJ), controls, non-spacing marks (harakat) and tatweel.
_INVISIBLE_CATEGORIES = frozenset({"Cf", "Cc", "Mn"})
_TATWEEL = "\u0640"
#: Arabic alef wasla (U+0671): ٱل is the definite article as Quranic / classical typesetting writes it.
_ALEF_WASLA, _ALEF = "\u0671", "\u0627"
#: The definite article and its clitic forms, read at a word start in R5d's reading: ال; و / ب / ف + ال ("and the",
#: "with the", "so the"); لل (li- + al-, the alef dropped). A Persian word can begin with these letters too (بالا, والد):
#: counting them makes R5d REFUSE more, never relabel more (split over merge: only out of ar).
_AL_PREFIXES = ("ال", "وال", "بال", "فال", "لل")


def _letters_only(word: str) -> str:
    return "".join(
        c for c in word if c != _TATWEEL and unicodedata.category(c) not in _INVISIBLE_CATEGORIES
    )


def _r5d_word(word: str) -> str:
    """A word as R5d's ال guard reads it: no letterless character anywhere, no punctuation (P*) at either end (a
    bracket, quote, guillemet, dash or Arabic comma glued to the word), alef wasla read as alef."""
    w = _letters_only(word)
    lo, hi = 0, len(w)
    while lo < hi and unicodedata.category(w[lo]).startswith("P"):
        lo += 1
    while hi > lo and unicodedata.category(w[hi - 1]).startswith("P"):
        hi -= 1
    return w[lo:hi].replace(_ALEF_WASLA, _ALEF)


def _al_prefix_share(text: str, *, r5d_reading: bool = False) -> float:
    """The share of Arabic-script words of ``text`` that start with ال (0.0 when it has none).

    ``r5d_reading`` (R5d only): each word is read by :func:`_r5d_word` (format characters, controls, marks, tatweel and
    edge punctuation removed; ٱ read as ا) and counted when it starts with any of :data:`_AL_PREFIXES`, so neither an
    invisible character, nor visible typography, nor a clitic can switch R5d's Arabic-morphology guard off (review
    m1). The FA-19 flag keeps the plain reading (unchanged by OI-985 (b); those forms hide an ال from it, a limit
    pinned by a test)."""
    words = [w for w in text.split() if any(script_of(c) is Script.ARABIC for c in w)]
    if not words:
        return 0.0
    if r5d_reading:
        return sum(1 for w in words if _r5d_word(w).startswith(_AL_PREFIXES)) / len(words)
    return sum(1 for w in words if w.startswith("ال")) / len(words)


def _ar_to_fa_arabic_forms(
    text: str, *, raw: str, active: frozenset[str], min_confidence: float
) -> bool:
    """R5d (OI-985 (b), R-142-238): True iff a RAW ``ar`` paragraph is Persian typed with the Arabic yeh / kaf.

    Called only after R5c's letter test declined. Same keys as R5c — raw ``ar`` only, only while ``fa`` is active,
    only OUT of ``ar``, ة refuses — plus three cheap guards before the one extra lid.176 call: the paragraph carries
    an Arabic yeh or kaf (else folding changes nothing), no letter of another Arabic-script language (an Urdu,
    Pashto or Sorani paragraph lid.176 calls ``ar`` is never made Persian; Pashto writes ي), and an ال-prefix share
    no higher than :data:`FA_AL_PREFIX_FLAG_SHARE` (the share above which an ``fa`` paragraph is already flagged as
    Arabic morphology, so a paragraph R5d relabels never carries that flag). The evidence is lid.176's label of the
    paragraph with the two letters in their Persian forms: ``fa`` at ``min_confidence`` (the paragraph's R1 floor)."""
    if not R5D_ENABLED:  # held, default off (D-495; R-143-16)
        return False
    if raw != "ar" or "fa" not in active:
        return False
    if ARABIC_TAA_MARBUTA in text:
        return False
    if not any(ch in ARABIC_YEH_KAF for ch in text):
        return False
    if any(ch in NON_PERSIAN_ARABIC_SCRIPT_LETTERS for ch in text):
        return False
    if _al_prefix_share(text, r5d_reading=True) > FA_AL_PREFIX_FLAG_SHARE:
        return False
    labels, probs = _get_model().predict(text.translate(_ARABIC_FORMS_TO_PERSIAN), k=1)
    if not labels:
        return False
    return labels[0] == "__label__fa" and float(probs[0]) >= min_confidence


def fa_arabic_morphology_flag(text: str) -> bool:
    """The LOW-CONFIDENCE flag for an ``fa`` paragraph (Farsi DESIGN §2.1.5): it carries ة or an
    ال-prefix share > :data:`FA_AL_PREFIX_FLAG_SHARE` and NO Persian-only letter. Report-only:
    the label stays ``fa`` (never relabel into ``ar`` on heuristics). Persisted per paragraph by
    :func:`fa_low_confidence_flags` in ``documents.meta.paragraph_flags``."""
    if _persian_only_count(text) > 0:
        return False
    if ARABIC_TAA_MARBUTA in text:
        return True
    return _al_prefix_share(text) > FA_AL_PREFIX_FLAG_SHARE


def fa_low_confidence_flags(text: str, labels: list[ParagraphLabel]) -> list[list] | None:
    """``[[start, end, flag], ...]`` for ``documents.meta.paragraph_flags`` (FA-19 / SW-18): the
    paragraphs whose FINAL label is ``fa`` and that :func:`fa_arabic_morphology_flag` marks
    (Arabic morphology, no Persian-only letter). Report-only — it changes no label, no vote and
    no chunk; a reader of the document row sees which Persian-labelled spans may be Arabic.

    ``None`` when the canonical text carries NO Arabic-script code point (nothing was scanned),
    ``[]`` when it does and no paragraph is flagged. Either way the stage writes NO key
    (:func:`langdetect_patch`), so the meta patch of every document without a flagged ``fa``
    paragraph — an ``ar`` / ``ur`` document, an English one quoting an Arabic name — is exactly
    what it was; a flag an earlier run stored is retracted by :func:`write_langdetect_result`.
    Structural paragraphs (code, furniture, markers) are never flagged."""
    if _ARABIC_SCRIPT_RE.search(text) is None:
        return None
    return [
        [p.span[0], p.span[1], FLAG_FA_ARABIC_MORPHOLOGY]
        for p in labels
        if p.label == "fa"
        and not p.structural
        and fa_arabic_morphology_flag(text[p.span[0] : p.span[1]])
    ]


def _predict_label(
    text: str,
    min_confidence: float,
    foreign_min_chars: int,
    *,
    active: frozenset[str] = DEFAULT_ACTIVE_SET,
    foreign_script_share: float = DEFAULT_FOREIGN_SCRIPT_SHARE,
) -> tuple[str, float]:
    """The pinned 2-tuple view of :func:`_predict_label_full` — label and confidence."""
    label, conf, _raw = _predict_label_full(
        text,
        min_confidence,
        foreign_min_chars,
        active=active,
        foreign_script_share=foreign_script_share,
    )
    return label, conf


def _predict_label_full(
    text: str,
    min_confidence: float,
    foreign_min_chars: int,
    *,
    active: frozenset[str] = DEFAULT_ACTIVE_SET,
    foreign_script_share: float = DEFAULT_FOREIGN_SCRIPT_SHARE,
) -> tuple[str, float, str]:
    """label, confidence AND lid.176's RAW top-1 for the same paragraph — ONE model call.

    `detect_paragraphs_full` needs the raw label beside the adjudicated one and used to ask the
    model a second time for it (~51k redundant predictions per corpus pass, review m4). The raw
    label is already in hand at every return point here, so it is returned rather than re-derived.

    lid.176's top label, emitted as its REAL ISO code and adjudicated against the paragraph's, emitted as its REAL ISO code and adjudicated against the paragraph's
    scripts (spec §A2.1, owner ruling 2026-09-02).

    R1 confidence bar (unchanged); R2 a label no table places abstains; R3 the pinned 30-char bar
    for non-active codes (unchanged); R4 CREDIBILITY — the label's own script must appear in the
    paragraph; R5 LAUNDERING — a substantial word-unit share of a UNIQUELY OWNED script the label
    does not itself use re-attributes the paragraph to that script's owner, EXCEPT that R5a's
    kana veto (:func:`_han_relabel_vetoed`) refuses the Han-owned relabel on a paragraph whose
    OTHER letters are out of proportion to its Han letters and R5b's absolute floor refuses any
    candidate script with fewer than `LAUNDER_MIN_SCRIPT_CHARS` letters; R6 the raw code.

    'und' here means WEAK ("no usable signal"), and the smoothing pass (`smooth_paragraph_labels`)
    gets the next word. `foreign` is retired: it was never a language, and with real codes it has
    no referent (spec §A2.4).

    Identity on RU/EN is structural, not lucky: for a paragraph whose letters are all Latin
    and/or Cyrillic, R4 passes and R5's mass is zero (LATIN and CYRILLIC are shared scripts and
    own nothing), so the result is R1-R3's legacy behaviour with the raw code in place of
    'foreign'.
    """
    normalized = " ".join(text.split())
    labels, probs = _get_model().predict(normalized, k=1)
    if not labels:
        return "und", 0.0, ""
    raw = labels[0].removeprefix("__label__")
    conf = float(probs[0])
    if conf < min_confidence:  # R1
        return "und", conf, raw
    own_scripts = FASTTEXT_SCRIPTS.get(raw)
    if own_scripts is None:  # R2
        return "und", conf, raw
    long_enough = len(normalized) >= foreign_min_chars
    if raw not in active and not long_enough:  # R3 (today's junk bar)
        return "und", conf, raw
    char_shares = script_shares(normalized)
    if not any(char_shares.get(s, 0.0) > 0.0 for s in own_scripts):  # R4 credibility
        return "und", conf, raw
    if long_enough:  # R5 laundering
        unit_shares = script_unit_shares(normalized)
        claimed = {
            script: owner
            for script, owner in UNIQUE_SCRIPT_OWNER.items()
            if owner != raw
            and script not in own_scripts
            and unit_shares.get(script, 0.0) > 0.0
            # R5b ABSOLUTE SIZE FLOOR — a minority-script run under LAUNDER_MIN_SCRIPT_CHARS
            # letters is a title, a name or a citation fragment and cannot carry a claim worth
            # re-stratifying, whatever share of the word-unit mass it appears to hold.
            and _script_letter_count(normalized, script) >= LAUNDER_MIN_SCRIPT_CHARS
        }
        if Script.HAN in claimed and _han_relabel_vetoed(char_shares):  # R5a KANA VETO
            del claimed[Script.HAN]
        if claimed:
            mass = sum(unit_shares[script] for script in claimed)
            if mass >= foreign_script_share:
                winner = max(claimed, key=lambda s: (unit_shares[s], s.value))
                return claimed[winner], conf, raw
    if _ar_to_fa_veto(normalized, raw=raw, active=active):  # R5c ar→fa letter evidence
        return "fa", conf, raw
    if _ar_to_fa_arabic_forms(  # R5d ar→fa: Persian typed with the Arabic yeh / kaf (OI-985 (b))
        normalized, raw=raw, active=active, min_confidence=min_confidence
    ):
        return "fa", conf, raw
    return raw, conf, raw  # R6


def predict_top_label(text: str) -> tuple[str, float]:
    """lid.176's RAW top label and confidence for a whole text — no {en, ru} mapping,
    no 'foreign'/'und' collapse (that mapping is _predict_label's paragraph rule).

    Added for the source-encoding detector (OI-261 / E8 §A4), which must ask "is this
    candidate decode Russian / Chinese / Persian?" of each legacy-codec decode. Whitespace-only
    text returns ('und', 0.0) rather than asking the model about an empty string."""
    normalized = " ".join(text.split())
    if not normalized:
        return "und", 0.0
    labels, probs = _get_model().predict(normalized, k=1)
    if not labels:
        return "und", 0.0
    return labels[0].removeprefix("__label__"), float(probs[0])


#: A paragraph consisting only of parser-emitted ``[[IMAGE: …]]`` markers (see
#: ``km.ingest.parse.html_to_markdown``). Matched, rather than stripped, so the
#: paragraph's span still maps 1:1 onto the canonical text — invariant 1.
#:
#: ⚠ OI-328 (W8-3 lane G): the trailing ``\s*`` sits OUTSIDE the repeated group ON PURPOSE, and the
#: body class excludes newlines — the SAME fold the sibling ``_GRAPHIC_DROPPED_ONLY_RE`` took in the
#: OI-323 code review (MAJOR-1), whose comment below states the mechanism in full. With one inside
#: the group a NON-matching paragraph of N marker lines costs 2^N splits (measured 0.34 s at 22
#: lines on this rule; the sibling read 3.9 s at 24 before its fold), and ``split_paragraphs`` keeps
#: ``marker\nmarker\n…\nprose`` as ONE paragraph, so a source ``.md``/``.txt`` with literal marker
#: lines reaches this verbatim — on a POOL-OF-1 stage, i.e. a worker hang. Never move that ``\s*``
#: back inside the group, in either rule (``test_image_marker_regex.py`` pins both shapes).
_IMAGE_MARKER_ONLY_RE = re.compile(r"^(?:\s*\[\[IMAGE:[^\]\n]+\]\])+\s*$")


def _is_image_marker_only(paragraph: str) -> bool:
    return bool(_IMAGE_MARKER_ONLY_RE.match(paragraph))


#: A paragraph consisting only of ``[[FIGURE …]]`` placeholder tokens (OI-335, W8-3 lane L).
#: The THIRD sibling of the image-marker and drop-marker rules, and the same argument: a pipeline
#: token is not source prose, and this one's Latin path VOTES.
#:
#: ⚠ THE ROW'S STATED CAUSE WAS WRONG, and the fix that followed from it would have been a no-op.
#: OI-335 reads "an English figure DESCRIPTION on a picture-only page … raises
#: ``OCR_LANG_MISMATCH``". On the named page
#: (``std_ru_sanpin-2-1-2-2631-10-personal-services.pdf`` p5,
#: ``/srv/km/derived/pagetext/91dc59d0…/0005.json``) the page's ``markdown`` is EXACTLY
#: ``[[FIGURE pages/91dc59d0…/0005-f01.png]]``; the English description lives in the
#: ``figure_text`` JSON and NEVER ENTERS THE MARKDOWN. And a ``figure-text`` fence is a FENCED
#: paragraph, which the fence rule (``km.ingest.fences`` since CL-1) has always routed to ``structural`` — it never voted either.
#: MEASURED on that artefact: the bare token line alone reads ``en`` at confidence **0.5153**
#: (``DEFAULT_MIN_CONFIDENCE`` is 0.5, so it clears by 0.0153); appending an ENGLISH fence body
#: leaves it ``en`` with the fence itself ``('und', 0.0)``; and appending a RUSSIAN fence body
#: STILL reads ``en``. That last reading is the discriminator: the cause is the TOKEN LINE, and it
#: is INDEPENDENT of the transcription's language.
#:
#: Blast radius on the derived tree: 62 token-only OCR pages across 27 documents of 1,511.
#:
#: NOT a fifth ``[[FIGURE …]]`` scanner. CLAUDE.md pins four (``mdstruct``, ``normalize``, the
#: chunker, ``figure_stage``) and a fifth must join that pin — but this is a PARAGRAPH-SHAPE
#: recogniser, not a token scanner: it extracts no path, no id and no span, and it answers "is
#: this paragraph nothing but marker tokens?", exactly as its two siblings do for their own
#: markers, neither of which joined the scanner pin either. Its token grammar is nevertheless
#: pinned EQUAL to ``figure_stage.FIGURE_TOKEN_RE``'s inner ``[^\]\n]+`` so it cannot drift.
#:
#: ⚠ The trailing ``\s*`` sits OUTSIDE the repeated group, for the reason spelled out on both
#: siblings: with it inside, a NON-matching paragraph of N marker lines costs 2^N splits, and
#: ``langdetect`` is a POOL-OF-1 stage, so that is a worker hang.
_FIGURE_TOKEN_ONLY_RE = re.compile(r"^(?:\s*\[\[FIGURE [^\]\n]+\]\])+\s*$")


def _is_figure_token_only(paragraph: str) -> bool:
    return bool(_FIGURE_TOKEN_ONLY_RE.match(paragraph))


#: A paragraph consisting only of A8 ``[[GRAPHIC-DROPPED …]]`` markers (OI-323 / D-IMPL-272,
#: review MAJOR-4). Same shape and same reason as the image-marker rule above: a pipeline
#: token is not source prose, and its Latin `type=`/`reason=` vocabulary biases the vote.
#: Before this rule every marker paragraph cost one lid.176 call (2,759 on the E-smoke
#: corpus, 1,593 on one document) and cast no vote ONLY because the model happened to answer
#: below `DEFAULT_MIN_CONFIDENCE` on all of them — a model property on an OPEN vocabulary
#: (`figures.py`'s reason list grows), where D-IMPL-191 asks for a mechanism.
#:
#: The grammar is ``km.ingest.mdstruct._GRAPHIC_DROPPED_RE``'s, per line (the chunker's own
#: reader). ⚠ HISTORICAL NOTE, kept because it explains the choice: `figures.DROP_MARKER_RE` USED
#: TO BE DRIFTED — `id=…-g\d{2}` against a `:02d` writer that pads to two digits but grows past
#: them — and was not safe to recognise a marker with. **That drift is FIXED (OI-327, W8-3 lane L:
#: the reader is now `g\d+`)**, so the warning no longer describes the tree. This rule keeps
#: `mdstruct`'s grammar anyway: it is the chunker's own reader and the one this paragraph rule must
#: agree with. Matched, never stripped, so the paragraph's span still maps 1:1 onto canonical text
#: (invariant 1).
#:
#: ⚠ The trailing `\s*` sits OUTSIDE the repeated group ON PURPOSE (code review round 1,
#: MAJOR-1). With one inside it — `(?:\s*…\]\]\s*)+` — the trailing `\s*` of iteration k and
#: the leading `\s*` of iteration k+1 both accept the "\n" between two marker lines, so a
#: paragraph of N marker lines that then FAILS (a prose tail) costs 2^N splits: measured 0.24 s
#: at 20 lines, 3.9 s at 24, hours at 40. `split_paragraphs` keeps `marker\nmarker\n…\nprose`
#: as ONE paragraph, and a source `.md`/`.txt` carrying literal marker lines reaches this
#: verbatim, so that input is reachable — and `langdetect` is a POOL-OF-1 stage, so it would be
#: a worker hang, not a slow job. In this form 2,000 lines + a tail answer in well under a
#: millisecond. Never move that `\s*` back inside the group.
_GRAPHIC_DROPPED_ONLY_RE = re.compile(r"^(?:\s*\[\[GRAPHIC-DROPPED [^\]\n]+\]\])+\s*$")


def _is_graphic_dropped_only(paragraph: str) -> bool:
    return bool(_GRAPHIC_DROPPED_ONLY_RE.match(paragraph))


#: The Arabic-Indic and Persian digits: they belong to the Arabic script, unlike 0-9 and full-width digits.
_ARABIC_DIGITS = frozenset(
    "\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669"
) | frozenset("\u06f0\u06f1\u06f2\u06f3\u06f4\u06f5\u06f6\u06f7\u06f8\u06f9")


def _lexical_body(text: str, *, keep: frozenset[str] = frozenset()) -> str:
    """Mask number/layout runs for detection only. Keep combining marks on their letters (and ``keep``)."""
    chars: list[str] = []
    for ch in text:
        if (
            ch.isalpha()
            or ch in keep
            or (chars and chars[-1] != " " and unicodedata.category(ch).startswith("M"))
        ):
            chars.append(ch)
        elif chars and chars[-1] != " ":
            chars.append(" ")
    return "".join(chars).rstrip()


#: A Markdown table's delimiter row (``| --- | :---: |``), or a bare empty-cell row of a table cut in two.
_TABLE_LAYOUT_RE = re.compile(
    r"^[ \t]*(?:\|[ \t]*:?-{3,}|:?-{3,}:?[ \t]*\||\|(?:[ \t]*\|)+[ \t]*$)", re.M
)


def _table_words(body: str) -> str | None:
    """A Markdown table's words without its layout, or ``None`` for any other paragraph.

    OI-1305: to lid.176 pipes, delimiter rows and digits look ENGLISH (a small Spanish, French or Italian table
    read ``en`` at 0.53-0.97), so a table's label was the layout's, in every language and with no prose needed.
    R3's length bar counts these words too: two headers over a column of numbers are no language.
    A script's OWN digits stay: a Persian table of years and Persian numbers is Persian."""
    if _TABLE_LAYOUT_RE.search(body) is None:
        return None
    return _lexical_body(body, keep=_ARABIC_DIGITS)


def _has_kana(text: str) -> bool:
    """Actual kana (half-width forms included), not every ``Script.OTHER`` letter (a Greek unit is one)."""
    return any(
        ch.isalpha()
        and unicodedata.name(ch, "").startswith(("HIRAGANA", "KATAKANA", "HALFWIDTH KATAKANA"))
        for ch in text
    )


def _own_text(text: str, p: ParagraphLabel) -> str:
    """The paragraph's own text: a figure-text fence's BODY, never its Latin delimiter lines."""
    body = text[p.span[0] : p.span[1]]
    if p.kind == KIND_FIGURE:
        fence = next(iter(fences.scan_fences(body)), None)
        if fence is not None:
            return body[fence.body_start : fence.body_end]
    return body


def _abstain_numeric_figures(
    labels: list[ParagraphLabel], text: str, *, active: frozenset[str], min_confidence: float
) -> list[ParagraphLabel]:
    """OI-1305: a digit-dominated figure body keeps a non-active label only if its words alone read the same.

    Never a script correction (``label != raw``) and never real kana. The second reading is never assigned; the
    ordinary smoothing fills the abstention. This step needs no document, so page and caption readers have it too."""
    for i, p in enumerate(labels):
        if p.kind != KIND_FIGURE or p.label == "und" or p.label in active or p.label != p.raw:
            continue
        body = _own_text(text, p)
        digits = sum(c.isdecimal() for c in body)
        if not digits or digits < sum(c.isalpha() for c in body):
            continue
        if p.label == "ja" and _has_kana(body):
            continue
        code, conf = predict_top_label(_lexical_body(body))
        if code != p.label or conf < min_confidence:
            labels[i] = p._replace(label="und", abstention="numeric-figure")
    return labels


#: The support at which the document's own language is a material reading of a paragraph's words, not one of
#: lid.176's long tail of near-zero scores (OI-1305; the value the repeated-template guard was reviewed with).
_HOME_MIN_SUPPORT = 0.05


def _word_scores(words: str) -> dict[str, float]:
    if not words:
        return {}
    names, scores = _get_model().predict(words, k=-1)
    return {n.removeprefix("__label__"): float(v) for n, v in zip(names, scores, strict=True)}


def _top_script(words: str) -> Script | None:
    shares = script_shares(words)
    return max(shares, key=lambda s: (shares[s], s.value)) if shares else None


def settle_home_language(
    text: str,
    labels: list[ParagraphLabel],
    *,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    foreign_min_chars: int = DEFAULT_FOREIGN_MIN_CHARS,
    second_share: float = DEFAULT_MIXED_SECONDARY_FRACTION,
) -> list[ParagraphLabel]:
    """OI-1305: a paragraph contradicts its document in a language of the SAME script only on its words.

    lid.176 cannot tell sibling languages (es/ca/pt, ru/uk/bg, zh/ja, fa/sd) apart on sparse or laid-out text, and
    one such vote spreads through the smoothing. The HOME language of a paragraph is the document's most used voted
    language in the paragraph's main script, weighed in letters of that script (Japanese prose counts for Han too)
    with repeated wording counted once: many copies of one numbered line are one piece of evidence. Tables count only
    where no prose does (long listings do not outweigh the text around them). Then:

    * a confident label that is not the home language stands if the WORDS alone still read as it, at
      ``min_confidence``, hold :data:`FIGURE_SHORT_LETTERS` letters of different wording (a bare name or a unit
      reads as anything), and do not also support the home language (:data:`_HOME_MIN_SUPPORT`; not asked of a
      SECOND language of the document, one whose full lines hold the ``mixed`` share of the home language's letters:
      a bilingual page favours neither). Neighbouring paragraphs of one such label are read TOGETHER first: short
      lines of a genuine passage support each other. A paragraph that fails takes the home language when its words
      support it, and is WEAK (the smoothing decides) when they do not;
    * a TABLE that also holds letters of the document's main script takes another language only if its reading WITH
      the layout agrees: program code in the cells under a Russian title does not make an English voter;
    * kana-free Han text read ja is a misreading of Chinese only where no paragraph read ja has kana AND the document
      holds more Chinese than such text: there it makes no home language and yields to a Chinese one. Otherwise
      Japanese is a language of the document (most Japanese tables have no kana) and is never made Chinese;
    * a weak paragraph whose top reading IS the language most of the document is written in takes it, before any
      neighbour is asked. (Not a second script's home language: a stray Latin line of a Russian document would turn
      its chunk ``mixed``.)

    A label of another script is script evidence and is never questioned; nor is a script correction
    (``label != raw``), nor Arabic against Persian in either direction (R5c / R5d own that pair, R-143-16). The home
    language's own paragraphs are never touched, so no document loses its last voter. A settled label is INHERITED:
    it neither votes nor feeds a neighbour. Pages and captions have no document to ask and do not come here."""
    own: dict[int, tuple[str, Script]] = {}
    mass: dict[Script, Counter[str]] = {}
    table_mass: dict[Script, Counter[str]] = {}
    full_lines: Counter[str] = Counter()
    seen: set[tuple[str, str]] = set()
    for i, p in enumerate(labels):
        if p.structural or p.kind == KIND_FIGURE_SHORT:
            continue
        words = _lexical_body(_own_text(text, p))
        script = _top_script(words)
        if script is None:
            continue
        own[i] = (words, script)

    def full_line(
        script: Script,
    ) -> int:  # ten Han letters are a full line; thirty are two sentences
        return FIGURE_SHORT_LETTERS if script is Script.HAN else foreign_min_chars

    # Kana-free "ja" misreads Chinese only where nothing else says Japanese: no kana in any paragraph read ja (a
    # short one too: a Japanese sentence is often under R3's bar), and more Chinese than such text.
    read_ja = {w for i, (w, _) in own.items() if labels[i].raw == "ja"}
    kana_free = {w for i, (w, _) in own.items() if labels[i].label == labels[i].raw == "ja"}
    chinese = {w for i, (w, _) in own.items() if labels[i].label == "zh" and labels[i].votes}
    lone_ja = not any(map(_has_kana, read_ja)) and _script_letter_count(
        "".join(chinese), Script.HAN
    ) > _script_letter_count("".join(kana_free), Script.HAN)
    for i, (words, script) in own.items():
        p = labels[i]
        key = (p.label, words.casefold())
        if not p.votes or key in seen or (lone_ja and p.label == "ja"):
            continue
        seen.add(key)
        if len(words) >= full_line(script):
            full_lines[p.label] += sum(ch.isalpha() for ch in words)
        into = mass if _table_words(text[p.span[0] : p.span[1]]) is None else table_mass
        for ch in words:
            if ch != " " and (sc := script_of(ch)) in FASTTEXT_SCRIPTS.get(p.label, frozenset()):
                into.setdefault(sc, Counter())[p.label] += 1
    whole = sum((mass or table_mass).values(), Counter())
    main = _rank(whole)[0][0] if whole else None
    tops = {script: _rank(votes)[0][0] for script, votes in {**table_mass, **mass}.items()}
    # A second script's home language needs two full lines: a row of product names is no language of the document.
    home = {
        script: code
        for script, code in tops.items()
        if code == main or full_lines[code] >= 2 * full_line(script)
    }

    def table_disagrees(p: ParagraphLabel, words: str, main: str) -> bool:
        body = _own_text(text, p)
        if p.kind != KIND_PROSE or _table_words(body) is None:
            return False
        shares = script_shares(words)
        if not any(shares.get(sc, 0.0) > 0.0 for sc in FASTTEXT_SCRIPTS.get(main, frozenset())):
            return False
        code, conf = predict_top_label(body)
        return code != p.label or conf < min_confidence

    def stands(words: str, scores: dict[str, float], code: str, h: str) -> bool:
        distinct = " ".join(dict.fromkeys(words.casefold().split()))
        if sum(ch.isalpha() for ch in distinct) < FIGURE_SHORT_LETTERS:
            return False
        if scores.get(code, 0.0) < min_confidence:
            return False
        return scores.get(h, 0.0) < _HOME_MIN_SUPPORT or full_lines[code] >= second_share * whole[h]

    out = list(labels)
    runs: list[list[int]] = []  # neighbouring contradictions of one label against one home language
    previous: tuple[str, str] | None = None
    for i, (words, script) in own.items():
        p, h = labels[i], home.get(script)
        if p.label == "und":  # says nothing either way: it does not end a passage
            if p.raw and p.raw == h == main:
                out[i] = p._replace(label=h, inherited=True)
            continue
        if lone_ja and p.label == p.raw == "ja" and home.get(Script.HAN) == "zh":
            out[i] = p._replace(label="zh", inherited=True, abstention="home-language")
            continue
        if (
            main not in (None, p.label)
            # the layout reads as Latin: it says nothing against a table in a script the document's language lacks
            and (script is Script.LATIN or script in FASTTEXT_SCRIPTS.get(main, frozenset()))
            and p.label == p.raw
            and table_disagrees(p, words, main)
        ):
            out[i] = p._replace(label="und", abstention="home-language")
            continue
        if (
            h is None
            or p.label == h
            or p.label != p.raw
            or {p.label, h} == {"ar", "fa"}
            or (
                p.label == "ja" and (h == "zh" or _has_kana(words))
            )  # Japanese never becomes Chinese
            or script not in FASTTEXT_SCRIPTS.get(p.label, frozenset())
        ):
            previous = None
            continue
        if previous != (p.label, h):
            runs.append([])
            previous = (p.label, h)
        runs[-1].append(i)

    for run in runs:
        code, h = labels[run[0]].label, home[own[run[0]][1]]
        together = " ".join(dict.fromkeys(own[i][0] for i in run))
        if len(run) > 1 and stands(together, _word_scores(together), code, h):
            continue
        for i in run:
            scores = _word_scores(own[i][0])
            if stands(own[i][0], scores, code, h):
                continue
            supported = scores.get(h, 0.0) >= _HOME_MIN_SUPPORT
            out[i] = labels[i]._replace(
                label=h if supported else "und", inherited=supported, abstention="home-language"
            )
    return out


def detect_paragraphs_full(
    text: str,
    *,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    foreign_min_chars: int = DEFAULT_FOREIGN_MIN_CHARS,
    active: frozenset[str] = DEFAULT_ACTIVE_SET,
    foreign_script_share: float = DEFAULT_FOREIGN_SCRIPT_SHARE,
) -> list[ParagraphLabel]:
    """Per-paragraph labels with raw label, confidence, the structural flag and the CL-2 kind.

    UNSMOOTHED and context-free: rule (c')'s short figure bodies come back 'und' here and receive
    their context label only in :func:`label_text`, once the document label is known.

    Code fences (rule (a)), code furniture (rule (b)) and `[[IMAGE: …]]`-only,
    `[[GRAPHIC-DROPPED …]]`-only and `[[FIGURE …]]`-only paragraphs are labelled 'und' WITHOUT a
    model call and flagged structural — they are code or pipeline tokens, not source prose, and
    the marker embeds Latin-script vocabulary that biases every non-English page toward English
    (measured: it flipped ``ukraine_ru_zaporizhzhia-npp-svoboda`` from 'ru' to 'mixed'; the A8
    drop marker put a raw `en` label on 2,252 of the E-smoke corpus's 2,759 marker paragraphs,
    OI-323). A figure-text fence (rule (c)) is labelled from its BODY alone (the delimiter lines
    never reach the model), unless the body is short (rule (c')).
    """
    fence_at = {(f.start, f.end): f for f in fences.scan_fences(text)}
    paras = split_paragraphs(text)
    kinds: list[str] = []
    for start, end, fenced in paras:
        body = text[start:end]
        if fenced:
            fence = fence_at[(start, end)]
            if fence.kind == "figure_text":
                letters = sum(ch.isalpha() for ch in text[fence.body_start : fence.body_end])
                kinds.append(KIND_FIGURE if letters >= FIGURE_SHORT_LETTERS else KIND_FIGURE_SHORT)
            else:
                kinds.append(KIND_CODE)
        elif (
            _is_image_marker_only(body)
            or _is_graphic_dropped_only(body)
            or _is_figure_token_only(body)  # OI-335
        ):
            kinds.append(KIND_MARKER)
        else:
            kinds.append(KIND_PROSE)
    # Rule (b) needs the NEXT paragraph's kind, so it is a second pass.
    for i, (start, end, _fenced) in enumerate(paras):
        if kinds[i] == KIND_PROSE and i + 1 < len(paras) and kinds[i + 1] == KIND_CODE:
            if _is_code_furniture(text[start:end]):
                kinds[i] = KIND_FURNITURE

    results: list[ParagraphLabel] = []
    for (start, end, _fenced), kind in zip(paras, kinds, strict=True):
        if kind in STRUCTURAL_KINDS:
            results.append(ParagraphLabel((start, end), "und", 0.0, "", False, True, kind))
            continue
        if kind == KIND_FIGURE_SHORT:  # (c'): no model call; label_text supplies the context
            results.append(ParagraphLabel((start, end), "und", 0.0, "", False, False, kind))
            continue
        if kind == KIND_FIGURE:
            fence = fence_at[(start, end)]
            body = text[fence.body_start : fence.body_end]
        else:
            body = text[start:end]
        words = _table_words(body) if kind == KIND_PROSE else None
        # One raw prediction. Only the script rules and the separate lexical check on
        # digit-heavy figure bodies may require a prediction on a different input.
        lang, conf, raw = _predict_label_full(
            body if words is None else words,
            min_confidence,
            foreign_min_chars,
            active=active,
            foreign_script_share=foreign_script_share,
        )
        results.append(ParagraphLabel((start, end), lang, conf, raw, False, False, kind))
    return _abstain_numeric_figures(results, text, active=active, min_confidence=min_confidence)


def _is_code_furniture(paragraph: str) -> bool:
    """Rule (b)'s SHAPE (the caller checks that a CODE fence follows): one line, no whitespace,
    Latin letters / digits / ``_+#.-`` only, at most :data:`FURNITURE_MAX_CHARS` characters."""
    stripped = paragraph.strip()
    return (
        "\n" not in stripped
        and len(stripped) <= FURNITURE_MAX_CHARS
        and _FURNITURE_RE.match(stripped) is not None
    )


def detect_paragraphs(
    text: str,
    *,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    foreign_min_chars: int = DEFAULT_FOREIGN_MIN_CHARS,
    active: frozenset[str] = DEFAULT_ACTIVE_SET,
    foreign_script_share: float = DEFAULT_FOREIGN_SCRIPT_SHARE,
) -> list[tuple[tuple[int, int], str, float]]:
    """The pinned 3-tuple view of :func:`detect_paragraphs_full` — UNSMOOTHED, so every existing
    caller and test keeps today's shape and today's semantics."""
    return [
        (p.span, p.label, p.conf)
        for p in detect_paragraphs_full(
            text,
            min_confidence=min_confidence,
            foreign_min_chars=foreign_min_chars,
            active=active,
            foreign_script_share=foreign_script_share,
        )
    ]


def smooth_paragraph_labels(
    text: str,
    labels: list[ParagraphLabel],
    *,
    max_distance: int = 2,
    min_letters: int = 5,
) -> list[ParagraphLabel]:
    """Fill WEAK ('und') paragraph labels from their neighbours (spec §A2.2).

    Deterministic, no model, no config beyond the two distances. Rules:

    * a WEAK paragraph takes the nearest NON-INHERITED label within `max_distance`, preferring
      the PREVIOUS paragraph at equal distance (both agreeing is the same answer either way);
    * failing that, the document majority of NON-INHERITED labels;
    * either candidate is accepted only if it is SCRIPT-COMPATIBLE with the paragraph: a
      paragraph with fewer than `min_letters` letters is structural and compatible with
      anything, otherwise one of the candidate's scripts must actually appear in it. Without
      this guard, measured, 3.8% of inherited labels contradict their own script — the English
      bibliography block inside a Russian paper inheriting `ru`;
    * fences and image markers (`structural=True`) never inherit: they are parser tokens, not
      prose, and giving them a language biases nothing but also means nothing;
    * inherited labels are NOT sources for further inheritance, and never vote at document level
      (`doc_language` filters on `inherited`). Both investigation lanes measured that letting
      them vote flips exactly two Russian articles to `mixed`.
    """
    out = list(labels)
    # CL-2: the SOURCES are exactly the population that votes in `doc_language` — confident,
    # non-inherited PROSE. A content-labelled figure-text paragraph (rule (c)) may be a smoothing
    # TARGET (a weak body inherits like prose) but is never a SOURCE: a transcription labels
    # neither its document nor a prose neighbour. MEASURED against the plan's P arm (which let it
    # feed smoothing): C2 and C5 unchanged, chunk moves AWAY from the document's language 6 -> 3
    # (eval/reports/session-127/cl2/d02_smoothing_source.out). A SHORT figure body (rule (c')) is
    # neither source nor target — its label is rule (d)'s context, supplied by `label_text`.
    sources: list[str | None] = [
        p.label
        if (
            p.label != "und"
            and not p.inherited
            and not p.structural
            and p.kind not in NON_VOTING_KINDS
        )
        else None
        for p in out
    ]
    majority = Counter(s for s in sources if s)
    doc_majority = None
    if majority:
        doc_majority = sorted(
            majority.items(), key=lambda kv: (-kv[1], LANG_ORDER.get(kv[0], len(LANG_ORDER)), kv[0])
        )[0][0]

    def compatible(code: str, para: ParagraphLabel) -> bool:
        # CL-2 branch review r1 MINOR-1: the guard reads the BODY (as the model call does), never the
        # figure-text delimiter lines, whose Latin letters would otherwise make any Latin-script
        # neighbour "compatible" with an all-Cyrillic/Han transcription.
        body = _own_text(text, para)
        if (
            para.raw == "ja"
            and _script_letter_count(body, Script.HAN)
            and Script.HAN not in FASTTEXT_SCRIPTS.get(code, frozenset())
        ):
            return False  # two Japanese headers under a Russian label would become zh by the chunk's Han veto
        if sum(1 for ch in body if ch.isalpha()) < min_letters:
            return True
        shares = script_shares(body)
        if code == "zh" and _has_kana(body) and _han_relabel_vetoed(shares):
            return (
                False  # Japanese, however short (R5a's ratio: a Chinese line may quote a kana word)
            )
        scripts = FASTTEXT_SCRIPTS.get(code, frozenset())
        if para.abstention and shares.get(Script.HAN, 0.0) > 0.5:
            # A Latin unit abbreviation is not evidence for inheriting English.
            return Script.HAN in scripts
        return any(shares.get(s, 0.0) > 0.0 for s in scripts)

    for i, para in enumerate(out):
        if para.label != "und" or para.structural or para.kind == KIND_FIGURE_SHORT:
            continue
        chosen: str | None = None
        for d in range(1, max_distance + 1):
            for j in (i - d, i + d):  # previous first — the pinned tie-break
                if 0 <= j < len(sources):
                    candidate = sources[j]
                    if candidate and compatible(candidate, para):
                        chosen = candidate
                        break
            if chosen:
                break
        if chosen is None and doc_majority and compatible(doc_majority, para):
            chosen = doc_majority
        if chosen:
            out[i] = para._replace(label=chosen, inherited=True)
    return out


def _rank(votes: Counter[str]) -> list[tuple[str, int]]:
    """All voted codes, most first, ties by registry order then code — so the pinned
    `en >= ru -> en` tie-break survives the generalization past two languages."""
    return sorted(
        votes.items(),
        key=lambda kv: (-kv[1], LANG_ORDER.get(kv[0], len(LANG_ORDER)), kv[0]),
    )


def _rollup(votes: Counter[str], first_class: frozenset[str], mixed_fraction: float) -> str:
    """The shared plurality/`mixed` rule (spec §A2.3, fold ruling R-3).

    Plurality over EVERY confident ISO code. `mixed` is then decided over the FIRST-CLASS votes
    alone: the winner must be first-class, and the runner-up AMONG THE FIRST-CLASS CODES must hold
    >= mixed_fraction of the first-class votes. With two first-class languages that runner-up IS
    `min(en, ru)`, so this is bit-identical to the pinned en/ru formula.

    Keying `mixed` on the first-class votes — rather than on the overall top two — is what makes
    a third language unable to CREATE or DESTROY `mixed`, which is today's semantics generalised.
    `["en"]*8 + ["ru"]*2 + ["de"]*3` is `mixed` (first-class votes en 8, ru 2 -> 0.2 >= 0.2), and
    `["de"]*19 + ["en"]` is `de`, not `mixed` — which is what OI-43's `foreign` rule was reaching
    for. Do NOT rewrite this as "ranked[1][0] in active": that returns `en` for the first case and
    silently flips real RU/EN documents carrying a German citation block (Fable review M1).
    """
    ranked = _rank(votes)
    if not ranked:
        return "und"
    fc = [(code, n) for code, n in ranked if code in first_class]
    fc_total = sum(n for _code, n in fc)
    if (
        ranked[0][0] in first_class
        and len(fc) > 1
        and fc_total
        and fc[1][1] / fc_total >= mixed_fraction
    ):
        return "mixed"
    return ranked[0][0]


def voting_letter_mass(text: str, span: tuple[int, int]) -> int:
    """OI-638: a voting paragraph's LETTER MASS — the ``str.isalpha`` characters of ``text[span]``.
    Digits, punctuation, spaces and marks never count, so a short English identifier line weighs
    what its letters weigh. No per-script weight: the card's sweep read Han weights 1, 2 and 3 and
    no verdict differed (eval/reports/session-143/lanes/s143-falang/probes/p01_oi638_docvote.out)."""
    return sum(1 for ch in text[span[0] : span[1]] if ch.isalpha())


def _mass_floor(
    label: str,
    votes: Counter[str],
    mass: Counter[str],
    first_class: frozenset[str],
    min_share: float,
) -> str:
    """OI-638 (test card eval/reports/session-143/lanes/s143-falang/TEST-CARD-OI638.txt, arm MF): the
    letter-mass floor on a DOCUMENT `mixed` verdict.

    ``label`` is :func:`_rollup`'s verdict over ``votes`` (paragraph counts). Anything but `mixed` is
    returned UNCHANGED — the floor never changes a winner and never creates `mixed`. A `mixed`
    verdict stands only if the SAME first-class runner-up the count rule chose (the second
    first-class code of :func:`_rank`) also holds ``>= min_share`` of the first-class letter
    ``mass``; otherwise the verdict is the plurality winner (``_rank(votes)[0]``, first-class by
    construction of `mixed`). No first-class mass at all keeps `mixed` (no evidence against it)."""
    if label != "mixed":
        return label
    ranked = _rank(votes)
    fc = [code for code, _n in ranked if code in first_class]
    fc_mass = sum(mass[c] for c in first_class)
    if len(fc) < 2 or fc_mass <= 0:
        return label
    if mass[fc[1]] / fc_mass >= min_share:
        return label
    return ranked[0][0]


def doc_language(
    paragraph_labels: list[str] | list[ParagraphLabel],
    *,
    mixed_secondary_fraction: float = DEFAULT_MIXED_SECONDARY_FRACTION,
    first_class: frozenset[str] = DEFAULT_FIRST_CLASS_SET,
    text: str | None = None,
    mixed_min_mass_share: float | None = None,
) -> str:
    """The document's language: plurality of the CONFIDENT (non-inherited) paragraph labels,
    with the FIRST-CLASS-keyed `mixed` rule (spec §A2.3, fold ruling R-3).

    Accepts either the pinned list of label strings (every existing caller) or a list of
    :class:`ParagraphLabel`, in which case INHERITED labels are excluded — they must never vote.
    Measured: letting them vote flips exactly two Russian articles
    (`ukraine_ru_zaporizhzhia-npp-svoboda`, `ukraine_ru_kherson-liberation-svoboda`) `ru ->
    mixed`, because headings next to an English citation block inherit `en` and push the English
    share past 0.2 — the same trap the image-marker rule already records.

    'und' never votes. `foreign` is retired (spec §A2.4); OI-43's rule (a ~95% German document
    with a few English citation paragraphs must not be called `en`) is delivered better by the
    plurality over real codes, which calls it `de`.

    KNOWN semantic change, recorded not celebrated (Fable review m10): `{en: 10, de: 8, fr: 4}`
    was `foreign` under OI-43's "non-en/ru strictly outvotes en+ru" rule and is `en` under
    plurality. Measured incidence on the corpus: 0.
    """
    if paragraph_labels and isinstance(paragraph_labels[0], ParagraphLabel):
        # CL-2 rule (c)/(c'): a figure-text paragraph carries a CONTENT (or context) label but
        # never votes — the plan's P-V arm (figure text votes) moved a real en document to mixed.
        codes = [
            p.label  # type: ignore[union-attr]
            for p in paragraph_labels
            if not p.inherited and p.kind not in NON_VOTING_KINDS  # type: ignore[union-attr]
        ]
    else:
        codes = [str(label) for label in paragraph_labels]
    # 'und' abstains; the RETIRED 'foreign' abstains too — this stage never mints it any more, and
    # a stored one reaching here through an old meta blob must not out-vote a real code.
    votes = Counter(c for c in codes if c not in ("und", "foreign"))
    label = _rollup(votes, first_class, mixed_secondary_fraction)
    if mixed_min_mass_share is None or label != "mixed":
        return label
    # OI-638: the letter-mass floor reads the SAME voters as the counts above, so it needs the
    # ParagraphLabel spans and the text they index; a plain label list (or no text) cannot carry it.
    if text is None or not paragraph_labels or not isinstance(paragraph_labels[0], ParagraphLabel):
        raise ValueError(
            "doc_language: mixed_min_mass_share needs ParagraphLabel input and the text"
        )
    mass: Counter[str] = Counter()
    for p in cast(list[ParagraphLabel], paragraph_labels):
        if p.inherited or p.kind in NON_VOTING_KINDS or p.label in ("und", "foreign"):
            continue
        mass[p.label] += voting_letter_mass(text, p.span)
    return _mass_floor(label, votes, mass, first_class, mixed_min_mass_share)


def page_language(
    markdown: str,
    *,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    active: frozenset[str] = DEFAULT_ACTIVE_SET,
    foreign_script_share: float = DEFAULT_FOREIGN_SCRIPT_SHARE,
) -> str:
    """A page transcript's language: STRICT plurality of its confident ACTIVE paragraphs (M13);
    a tie at the top, or no confident active paragraph, -> 'und' (which gate_a_lang never fires
    on). Deliberately NOT the doc-level mixed rule: a 60/40 page whose majority contradicts the
    document language is a mismatch, not 'mixed'. Non-active codes do not vote here — a German
    page inside a German document must not read as a mismatch against anything."""
    votes = Counter(
        p.label
        for p in detect_paragraphs_full(
            markdown,
            min_confidence=min_confidence,
            active=active,
            foreign_script_share=foreign_script_share,
        )
        # CL-2 rule (c): only PROSE votes — a figure transcription in another language is not
        # evidence about the page's text (s119: letting it vote adds OCR_LANG_MISMATCH regions).
        if p.kind == KIND_PROSE and p.label in active
    )
    ranked = _rank(votes)
    if not ranked:
        return "und"
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return "und"
    return ranked[0][0]


def context_label(labels: list[ParagraphLabel], idx: int, doc_language_: str) -> str:
    """Rule (d)'s CONTEXT for paragraph ``idx`` (plan 3.2(d)): the nearest VOTING paragraph's
    label in canon order — non-structural, non-inherited PROSE with a real code
    (:attr:`ParagraphLabel.votes`) — previous first at equal distance, NO distance cap and NO
    script-compatibility guard (the script of code or of a short figure fragment is not evidence
    of natural language); with no voting paragraph anywhere, the document language.

    A figure-text paragraph is never a context (it does not vote), nor is an inherited one."""
    n = len(labels)
    for d in range(1, n):
        for j in (idx - d, idx + d):  # previous first — the smoothing pass's pinned tie-break
            if 0 <= j < n and labels[j].votes and labels[j].label != "mixed":
                return labels[j].label
    return doc_language_


class TextLabels(NamedTuple):
    """:func:`label_text`'s result — what the stage stores, computed from text alone."""

    labels: list[ParagraphLabel]  # FINAL per-paragraph labels (smoothed + rule (c') context)
    language: str  # the document label (prose votes only)
    #: [[start, end, kind, context], ...] for every STRUCTURAL paragraph (code, furniture,
    #: marker) — rule (d)'s input for the chunker (``documents.meta.paragraph_context``).
    paragraph_context: list[list]


def label_text(text: str, cfg: dict | None, *, params: StageParams | None = None) -> TextLabels:
    """The whole labelling pass over a canonical text (CL-2): detect -> smooth -> document label
    -> rule (c')'s context for short figure bodies -> rule (d)'s context for every structural
    paragraph. Pure of DB; the stage, the relabel act (CL-4) and the demonstration call THIS."""
    sp = params if params is not None else stage_params(cfg)
    toml = cfg if isinstance(cfg, dict) else None
    raw_labels = detect_paragraphs_full(
        text,
        min_confidence=sp.min_confidence,
        foreign_min_chars=sp.foreign_min_chars,
        active=sp.active,
        foreign_script_share=sp.foreign_script_share,
    )
    smoothed = smooth_paragraph_labels(
        text,
        settle_home_language(
            text,
            raw_labels,
            min_confidence=sp.min_confidence,
            foreign_min_chars=sp.foreign_min_chars,
            second_share=sp.mixed_fraction,
        ),
        max_distance=cfg_smoothing_max_distance(toml),
        min_letters=cfg_smoothing_min_letters(toml),
    )
    # The document label votes on CONFIDENT PROSE labels only (§A2.2 + CL-2 rule (c)).
    language = doc_language(
        smoothed,
        mixed_secondary_fraction=sp.mixed_fraction,
        first_class=sp.first_class,
        text=text,
        mixed_min_mass_share=sp.mixed_min_mass_share,
    )
    final = list(smoothed)
    context: list[list] = []
    for i, p in enumerate(smoothed):
        if p.kind == KIND_FIGURE_SHORT:
            final[i] = p._replace(label=context_label(smoothed, i, language), inherited=True)
        elif p.kind in STRUCTURAL_KINDS:
            context.append([p.span[0], p.span[1], p.kind, context_label(smoothed, i, language)])
    return TextLabels(final, language, context)


def ocr_page_langs(
    pagetexts: list[PageText],
    *,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    active: frozenset[str] = DEFAULT_ACTIVE_SET,
    foreign_script_share: float = DEFAULT_FOREIGN_SCRIPT_SHARE,
) -> dict[int, str]:
    """{page: language} for OCR-sourced pages only — gate_a_lang's input."""
    return {
        pt.page: page_language(
            pt.markdown,
            min_confidence=min_confidence,
            active=active,
            foreign_script_share=foreign_script_share,
        )
        for pt in pagetexts
        if pt.source == "ocr"
    }


# ---------------------------------------------------------------------------
# stage handler
# ---------------------------------------------------------------------------


@dataclass
class LangdetectPrep:
    """prepare() -> commit() carrier."""

    doc_language: str
    paragraph_langs: list[list]  # [[start, end, lang], ...] — pinned meta shape (Task 11)
    paragraph_langs_raw: list[list]  # [[start, end, raw, conf, inherited], ...] — CHANGED only
    outcomes: list[GateOutcome]  # gate_a_lang failures (region-scoped)
    #: OI-497 / FC-1: ``documents.meta.figures`` re-emitted WHOLE with ``caption_language``
    #: stamped on every entry (:func:`stamp_caption_languages`), or ``None`` when the document
    #: carries no figure — then the commit's patch has no ``figures`` key at all, so a
    #: figure-less document's meta is byte-for-byte what it was.
    figures: list[dict] | None = None
    #: CL-2 rule (d): ``[[start, end, kind, context], ...]`` per STRUCTURAL paragraph — written to
    #: ``documents.meta.paragraph_context`` (the chunker's input for a code-only chunk).
    paragraph_context: list[list] = field(default_factory=list)
    #: FA-19 and OI-1305: ``[[start, end, flag], ...]``. An empty or absent
    #: reading puts no ``paragraph_flags`` key in the patch and retracts a stale one.
    paragraph_flags: list[list] | None = None
    #: R-147-25 (D-1750): ``{str(page): language}`` of the OCR pages the English exception ADMITTED
    #: (:func:`km.ingest.gates.ocr_lang_mismatch_admitted`) — written to
    #: ``documents.meta.ocr_lang_mismatch_admitted``, the census marker; ``None`` when none was, and then
    #: the patch carries no key (a document with nothing admitted keeps its meta byte for byte).
    lang_mismatch_admitted: dict[str, str] | None = None


class StageParams(NamedTuple):
    """The stage's own ``[langdetect]`` / ``[languages]`` parameters, read ONCE, so every
    consumer — the document pass, the caption label (FC-1) and the figure prompt's target
    (FC-2, ``figure_stage``) — labels with the same rule and cannot drift."""

    min_confidence: float
    mixed_fraction: float
    foreign_min_chars: int
    active: frozenset[str]
    first_class: frozenset[str]
    foreign_script_share: float
    #: OI-638: ``[langdetect].mixed_min_mass_share`` — None (the code default; km.toml sets 0.2 since 2026-11-25, D-630)
    #: is today's document rule byte for byte; a share in [0, 1] turns the letter-mass floor on.
    mixed_min_mass_share: float | None = None


def stage_params(cfg: dict | None) -> StageParams:
    ld_cfg = cfg.get("langdetect", {}) if isinstance(cfg, dict) else {}
    # [languages] is toml-governed (its km.config row is a non-editable visibility row —
    # effective_config overlays admin_editable keys only). ONE read of the active set for the
    # whole stage: the paragraph rule, the smoothing pass, the roll-up and gate_a_lang must all
    # see the SAME set or they disagree silently.
    toml = cfg if isinstance(cfg, dict) else None
    return StageParams(
        min_confidence=float(ld_cfg.get("min_confidence", DEFAULT_MIN_CONFIDENCE)),
        mixed_fraction=float(
            ld_cfg.get("mixed_secondary_fraction", DEFAULT_MIXED_SECONDARY_FRACTION)
        ),
        foreign_min_chars=int(ld_cfg.get("foreign_min_chars", DEFAULT_FOREIGN_MIN_CHARS)),
        active=active_languages(toml),
        first_class=cfg_first_class(toml),  # the `mixed` key — NOT the active set (ruling R-3)
        foreign_script_share=cfg_foreign_script_share(toml),
        mixed_min_mass_share=cfg_mixed_min_mass_share(ld_cfg),
    )


def cfg_mixed_min_mass_share(ld_cfg: object) -> float | None:
    """OI-638: ``[langdetect].mixed_min_mass_share`` read STRICTLY — absent = None (off); a bool,
    a non-number or a value outside [0, 1] raises (a typo never silently relabels a re-ingest)."""
    if not isinstance(ld_cfg, dict) or "mixed_min_mass_share" not in ld_cfg:
        return None
    v = ld_cfg["mixed_min_mass_share"]
    if isinstance(v, bool) or not isinstance(v, int | float) or not 0.0 <= float(v) <= 1.0:
        raise ValueError(f"[langdetect].mixed_min_mass_share must be a number in [0, 1], got {v!r}")
    return float(v)


def caption_language(
    caption: str | None, cfg: dict | None, *, params: StageParams | None = None
) -> str:
    """OI-497 / FC-1 (controller calls D1 = L-a, D2 = W-1): a figure chunk's language is the
    detected language of its STORED CAPTION, by the SAME rule a text chunk's label comes from.

    The string labelled is the one ``embed`` stores as the figure chunk's text:
    ``normalize_ocr_markdown(caption).strip()`` (``embed._caption_and_embed``). When that is
    EMPTY, embed keeps the placeholder text, so the label is ``'und'`` — decided HERE, without a
    model call and without ``chunk._span_language``, whose no-overlap branch would otherwise hand
    back a document language (FC plan rev 4, MINOR-4 (b)).

    Otherwise: :func:`detect_paragraphs_full` with the stage's own parameters, then
    ``chunk._span_language`` over the whole caption span with ``rule="corrected"`` and
    ``body=`` the caption (the production text-chunk call shape) and ``doc_language="und"`` —
    a caption has no document to fall back on. NO smoothing: that is a canon-neighbourhood pass
    and a caption has no neighbours. This is the rule probe P05 applied to all 3,032 stored
    captions (``eval/reports/session-110/lanes/fc/probes/p05_caption_label_rule.py``).
    """
    # Lazy: km.ingest.chunk imports this module at load time.
    from km.evalx.ocr_normalize import normalize_ocr_markdown
    from km.ingest.chunk import _span_language

    body = normalize_ocr_markdown(caption or "").strip()
    if not body:
        return "und"
    p = params if params is not None else stage_params(cfg)
    labels = detect_paragraphs_full(
        body,
        min_confidence=p.min_confidence,
        foreign_min_chars=p.foreign_min_chars,
        active=p.active,
        foreign_script_share=p.foreign_script_share,
    )
    return _span_language(
        0,
        len(body),
        [[lab.span[0], lab.span[1], lab.label] for lab in labels],
        "und",
        p.mixed_fraction,
        p.first_class,
        body=body,
        rule="corrected",
    )


def stamp_caption_languages(figures: list, cfg: dict | None) -> list[dict]:
    """``documents.meta.figures`` with ``caption_language`` stamped on every entry.

    Returns NEW dicts carrying every existing key unchanged (``path``, ``canon_start``,
    ``canon_end``, ``page``, ``caption`` …) — the commit's ``meta || patch`` is a SHALLOW merge,
    so the whole array is re-emitted from this read copy (FC plan rev 4, MINOR-4 (a)). An entry
    with no ``caption`` key reads as an empty caption: ``'und'``.
    """
    params = stage_params(cfg)
    out: list[dict] = []
    for fig in figures:
        entry = dict(fig)
        entry["caption_language"] = caption_language(
            str(entry.get("caption") or ""), cfg, params=params
        )
        out.append(entry)
    return out


def _paragraph_flags(text: str, labels: list[ParagraphLabel]) -> list[list] | None:
    """Carry the OI-1305 reasons in the existing journalled, retractable span/flag list."""
    flags = fa_low_confidence_flags(text, labels)
    numeric = [[*p.span, p.abstention] for p in labels if p.abstention]
    return sorted([*(flags or []), *numeric]) if numeric else flags


def analyze_document(
    sha256: str, derived_dir, cfg: dict, *, figures: list | None = None
) -> LangdetectPrep:
    """Prepare-side work, pure of DB: read canonical text + PageTexts, label paragraphs, smooth,
    derive the doc label from the CONFIDENT labels, run gate_a_lang over OCR pages.

    ``figures`` = ``documents.meta.figures`` as read (OI-497 / FC-1): when non-empty, each entry
    is returned with its ``caption_language`` stamped (:func:`stamp_caption_languages`)."""
    sp = stage_params(cfg)
    min_confidence = sp.min_confidence
    active = sp.active
    script_share = sp.foreign_script_share

    canon_txt, _ = canon_paths(derived_dir, sha256)
    canonical = read_canon_file(canon_txt)

    # CL-2: detect -> smooth -> document label (confident PROSE votes only, §A2.2 + rule (c)) ->
    # rule (c') / (d) context, in ONE pure pass the relabel act re-runs identically.
    labelled = label_text(canonical, cfg, params=sp)
    smoothed = labelled.labels
    language = labelled.language

    pagetexts = read_pagetexts(derived_dir, sha256)
    # ONE page-language reading feeds both the held regions and the R-147-25 admitted pages.
    page_langs = ocr_page_langs(
        pagetexts,
        min_confidence=min_confidence,
        active=active,
        foreign_script_share=script_share,
    )
    outcomes = gate_a_lang(language, page_langs, active=active)
    admitted = ocr_lang_mismatch_admitted(language, page_langs, active=active)

    return LangdetectPrep(
        doc_language=language,
        paragraph_langs=[[p.span[0], p.span[1], p.label] for p in smoothed],
        # Only the paragraphs whose final label differs from lid.176's raw top-1, or that were
        # inherited: ~12k of 51k corpus-wide. Storing all of them would double a jsonb blob that
        # already reaches ~300 KB on the largest document for no added signal — the demonstration
        # re-derives from the canon files, and this key exists for the health check and for
        # answering "why is this chunk `de`?" after the fact.
        # `not p.structural` is load-bearing (Fable review m8): a fence or image marker has
        # raw == "" and label == "und", so `p.label != p.raw` is TRUE for every one of them and
        # ~245 junk rows would ride along in the "changed only" key. They carry no signal —
        # they were never model-called.
        paragraph_langs_raw=[
            [p.span[0], p.span[1], p.raw, round(p.conf, 4), p.inherited]
            for p in smoothed
            if not p.structural and (p.inherited or p.label != p.raw)
        ],
        outcomes=list(outcomes),
        figures=stamp_caption_languages(figures, cfg) if figures else None,
        paragraph_context=labelled.paragraph_context,
        paragraph_flags=_paragraph_flags(canonical, smoothed),
        lang_mismatch_admitted={str(p): lang for p, lang in sorted(admitted.items())} or None,
    )


#: The ``documents.meta`` keys the stage writes on EVERY run (``figures`` additionally when the
#: document carries figures) — the C6 equality set of codelabel CL-4's relabel act.
META_KEYS_ALWAYS: tuple[str, ...] = ("paragraph_langs", "paragraph_langs_raw", "paragraph_context")


def langdetect_patch(prep: LangdetectPrep) -> dict:
    """The ``documents.meta`` patch a langdetect result writes (shallow ``meta || patch``).

    ONE definition for the stage commit and codelabel CL-4's relabel act
    (:mod:`km.claims.relabel`), so the act writes the SAME patch shape the stage writes
    (plan codelabel r2 3.5 B2; PLAN-FOLD-r3 F3 adds ``paragraph_context``)."""
    patch: dict = {
        "paragraph_langs": prep.paragraph_langs,
        "paragraph_langs_raw": prep.paragraph_langs_raw,
        # CL-2 rule (d): written on EVERY run (an empty list included), so a re-labelled
        # document never keeps a stale context from an earlier run (shallow `||` merge).
        "paragraph_context": prep.paragraph_context,
    }
    if prep.figures is not None:
        # OI-497 / FC-1: the WHOLE array, re-emitted from prepare's read copy with
        # `caption_language` stamped — `||` is a shallow top-level merge. No interleaving
        # writer exists: normalize wrote the array one stage earlier and chunk reads it one
        # stage later, both through this document's own job chain.
        patch["figures"] = prep.figures
    if prep.paragraph_flags:
        # FA-19: only when a paragraph IS flagged. No flag, no key — never an empty list (review
        # r1 finding 3: an empty list on every Arabic-script document made the relabel act read
        # them all as differing). A stale key is retracted in `write_langdetect_result`.
        patch["paragraph_flags"] = prep.paragraph_flags
    if prep.lang_mismatch_admitted:
        # R-147-25 (D-1750): only when the English exception admitted a page; a stale key is
        # retracted in `write_langdetect_result`, as for `paragraph_flags`.
        patch["ocr_lang_mismatch_admitted"] = prep.lang_mismatch_admitted
    return patch


def write_langdetect_result(conn: Connection, doc_id: uuid.UUID, prep: LangdetectPrep) -> None:
    """Persist a langdetect result in the CALLER's transaction: ``documents.language``, the meta
    patch (:func:`langdetect_patch`) and every gate_a_lang outcome through ``apply_quarantine``.

    The stage commit and codelabel CL-4's relabel act both call THIS (one writer, so the act's
    document-level writes cannot drift from the stage's).

    FA-19: a result with no flagged paragraph RETRACTS a ``paragraph_flags`` key an earlier run
    left (the shallow ``meta || patch`` cannot remove a key). The statement is guarded on the
    key's presence, so it updates no row that never carried one."""
    import json

    conn.execute(
        sqltext(
            "UPDATE km.documents SET language = :lang,"
            " meta = meta || CAST(:patch AS jsonb) WHERE doc_id = :d"
        ),
        {
            "lang": prep.doc_language,
            "patch": json.dumps(langdetect_patch(prep), ensure_ascii=False),
            "d": doc_id,
        },
    )
    if not prep.paragraph_flags:
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta - 'paragraph_flags'"
                " WHERE doc_id = :d AND jsonb_exists(meta, 'paragraph_flags')"
            ),
            {"d": doc_id},
        )
    if not prep.lang_mismatch_admitted:
        # R-147-25 (D-1750): a re-run that admits nothing retracts an earlier run's marker.
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta - 'ocr_lang_mismatch_admitted'"
                " WHERE doc_id = :d AND jsonb_exists(meta, 'ocr_lang_mismatch_admitted')"
            ),
            {"d": doc_id},
        )
    for outcome in prep.outcomes:
        apply_quarantine(conn, doc_id, outcome)


def _load_doc(doc_id: uuid.UUID) -> tuple[str, list | None]:
    """Short-connection documents-row read (prepare phase; no writes): the sha256 and
    ``meta->'figures'`` (``None`` when absent or not a list — OI-497 / FC-1)."""
    from km.common.db import get_engine

    with get_engine().connect() as conn:
        row = conn.execute(
            sqltext(
                "SELECT sha256, meta -> 'figures' AS figures FROM km.documents WHERE doc_id = :d"
            ),
            {"d": doc_id},
        ).one()
    figures = row.figures
    return str(row.sha256), (figures if isinstance(figures, list) else None)


@register("langdetect")
class LangdetectHandler:
    """Two-phase stage handler for `langdetect` (pinned StageHandler contract)."""

    def prepare(self, job: Job, ctx: StageContext) -> LangdetectPrep:
        # `Job.doc_id` is nullable for doc-less stages (sweeps); langdetect is doc-scoped
        # and every enqueue carries one. A NULL here is a corrupt queue row — fail loud
        # rather than read/quarantine a NULL doc.
        if job.doc_id is None:
            raise ValueError(f"langdetect job {job.job_id} has no doc_id")
        sha256, figures = _load_doc(job.doc_id)
        return analyze_document(sha256, ctx.derived_dir, ctx.config.toml, figures=figures)

    def commit(
        self, conn: Connection, job: Job, ctx: StageContext, prep: LangdetectPrep
    ) -> StageResult:
        if job.doc_id is None:  # doc-scoped stage; see prepare()
            raise ValueError(f"langdetect job {job.job_id} has no doc_id")
        write_langdetect_result(conn, job.doc_id, prep)
        # OCR_LANG_MISMATCH is region-scoped: the doc continues to chunk (the chunk
        # handler consults doc_regions and lands affected chunks retrievable=false,
        # review P-5). reason_code records the gate hit per the inline-gate contract
        # (M34); the job still completes 'done'.
        return StageResult(
            next_jobs=[NextJob(stage="chunk", doc_id=job.doc_id)],
            reason_code=prep.outcomes[-1].code if prep.outcomes else None,
        )
