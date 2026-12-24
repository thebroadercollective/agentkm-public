"""Arabic-script text-layer sanity check (Farsi DESIGN §2.1.2; B9 F-1) — evidence + verdict.

A PDF text layer in Arabic script can decode to plausible letters and still be garbage: visually
ordered (reversed) text from older producers, or font-mapped presentation forms. The parse
coverage gate cannot see either. This module MEASURES the two signals per page:

(a) **reversed-order evidence** — the share of words that are absent from a small fa lexicon
    while their REVERSAL is present, and (for presentation-form text, where the glyph form is
    visible) the share of multi-letter words that START with a FINAL-form glyph, which a
    logically ordered word never does;
(b) the **presentation-form share** among the page's Arabic letters.

**The bars are TC-FA-7's** (``docs/plans/session-142/farsi/TEST-CARD-TC-FA-7.md``; plan
FA-1a.4, DESIGN §4.1): θ_rev, the lexicon-hit floor, θ_pf and the population floor were written
from the committed calibration distributions over the staged trove and ``ar.pdf``
(``eval/reports/session-141b/farsi/bidi-census/tc-fa-7-calibration.json``) and frozen on the card
BEFORE :data:`FROZEN_THRESHOLDS` was set. With ``FROZEN_THRESHOLDS`` ``None`` (or an explicit
``None``) :func:`verdict` never routes. (a) routes a PDF page to OCR (a non-PDF document is
quarantined with ``FA_REVERSED_TEXT``); (b) without (a) is REPORT-ONLY — a PF-heavy page with
correct order and ToUnicode is not broken, and OCR's Persian quality is unmeasured (R-F3).

**The judged population** is a text whose dominant script is ARABIC (the registry predicate,
``[[…]]`` marker tokens stripped) and that carries at least ``min_arabic_letters`` Arabic
letters. Outside it (a) never routes: reversed evidence there is counted
(``reversed_report_only``), never acted on. Two reasons, both measured on the staged trove:
the rates are word shares, so a page with a dozen Arabic words moves by 0.07–0.08 per word; and
the only staged pages whose reversed rate cleared the bar are Latin-dominant reference lists
carrying one visually ordered running-header line — sending such a page to OCR would swap a good
Latin text layer for an OCR read to repair one line. A text with NO Arabic letter returns
``no_arabic`` without loading the lexicon, so the check is the identity on every page that
carries no Arabic-script evidence.

**Reversed evidence the lexicon does not corroborate** — the reversed rate (or the final-form
share) is above its bar while the lexicon hit rate is NOT below ``lexicon_floor`` — is a PARTLY
reversed text: correct lines beside visually ordered ones. It never routes (the 141b rule needs
both halves, and the card's bars were frozen on that rule), but it is RECORDED as
``reversed_uncorroborated`` at either scope, inside or outside the judged population, so no text
that clears θ_rev is stored without a trace (session 142 review r1, finding 1). Measured on
synthetic Persian: a text stays unrouted until roughly 70 % of its lines are reversed.

Nothing here touches canon: presentation forms stay verbatim in canon and are folded only in the
views (``km.common.fa_fold.F0_PF``), which is also how the lexicon lookup sees them.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from km.common.config import ConfigError
from km.common.fa_fold import ARABIC_LETTER, ARABIC_MN, DELTA_FTS_SOLID, ZWNJ, fold_view
from km.common.lang import KNOWN, Script, dominant_script

__all__ = [
    "CHECKS",
    "FROZEN_THRESHOLDS",
    "LEXICON_PATH",
    "LEXICON_SHA256",
    "REPORTED_REASONS",
    "TextLayerEvidence",
    "TextLayerThresholds",
    "TextLayerVerdict",
    "active_checks",
    "arabic_dominant",
    "arabic_text_layer_evidence",
    "check_text",
    "load_lexicon",
    "verdict",
]

LEXICON_PATH = Path(__file__).parent / "data" / "fa_lexicon.txt"

#: sha256 of the committed lexicon the TC-FA-7 calibration and bars were measured WITH. The
#: reversed rate and the lexicon hit rate are functions of this file, so a rebuild (the FA-18
#: body-content chrome filter, a new source set) voids :data:`FROZEN_THRESHOLDS`: re-run the
#: calibration leg, re-write the card's bars, and move this pin in the SAME commit.
LEXICON_SHA256 = "435b09406a4676abda3afe673e6d35b9c0783df5c394e162705627983ddd3f4f"

#: A ``[[…]]`` canon marker token (figure, dropped graphic, image alt) — not text. Stripped before
#: the dominant-script predicate, exactly as ``parse._page_items_in_reading_order`` does.
_MARKER_TOKEN_RE = re.compile(r"\[\[[^\]]*\]\]")

_PF_RANGES = ((0xFB50, 0xFDFF), (0xFE70, 0xFEFF))


def arabic_dominant(text: str) -> bool:
    """True iff ``text``'s dominant script is ARABIC — the registry predicate
    (:func:`km.common.lang.dominant_script`) over the TEXT only: ``[[…]]`` marker tokens
    (``[[FIGURE …]]``, ``[[GRAPHIC-DROPPED …]]``, ``[[IMAGE: …]]``) are stripped first, so their
    Latin letters never outvote a short Arabic caption on a figure-rich page. ONE definition
    for the three readers of a page's direction: the PDF block order (``parse``), the
    km-ocr-dots Picture-box order (``figures.page_direction``) and this module's judged
    population. False for empty or letterless text."""
    stripped = _MARKER_TOKEN_RE.sub(" ", text)
    return bool(stripped.strip()) and dominant_script(stripped)[0] is Script.ARABIC


def _is_pf(ch: str) -> bool:
    cp = ord(ch)
    return any(lo <= cp <= hi for lo, hi in _PF_RANGES)


@lru_cache(maxsize=4096)
def _is_final_form(ch: str) -> bool:
    return _is_pf(ch) and "FINAL FORM" in unicodedata.name(ch, "")


#: A word is a maximal run of Arabic letters, Arabic marks and ZWNJ.
_WORD_CHARS = ARABIC_LETTER | ARABIC_MN | frozenset({ZWNJ})


def _words(text: str) -> list[str]:
    out: list[str] = []
    cur: list[str] = []
    for ch in text:
        if ch in _WORD_CHARS:
            cur.append(ch)
        elif cur:
            out.append("".join(cur))
            cur = []
    if cur:
        out.append("".join(cur))
    return out


@lru_cache(maxsize=1 << 16)
def _fold(word: str) -> str:
    """The lexicon key: F0 (presentation forms → letters, ي/ك → ی/ک, marks and tatweel
    dropped) with ZWNJ deleted — the solid-variant fold of the FTS views. Cached: running
    text repeats its words, and the check now runs on every Arabic-script page."""
    return fold_view(word, DELTA_FTS_SOLID)[0]


@lru_cache(maxsize=1)
def load_lexicon() -> frozenset[str]:
    """The committed fa frequency lexicon: one token per line, ``#`` header lines skipped
    (they name the source shas and licences, DESIGN §2.1.2 storage class).

    Refuses a file whose bytes are not the ones the bars were calibrated with
    (:data:`LEXICON_SHA256`): frozen bars over another lexicon are not the card's bars. The
    refusal is a ``ConfigError`` — a deploy defect (a config alert), never a document fault."""
    data = LEXICON_PATH.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != LEXICON_SHA256:
        raise ConfigError(
            f"fa lexicon {LEXICON_PATH.name} sha256 {digest} is not the calibrated "
            f"{LEXICON_SHA256}: re-run the TC-FA-7 calibration and re-freeze the bars"
        )
    lines = data.decode("utf-8").splitlines()
    return frozenset(w for w in (ln.strip() for ln in lines) if w and not w.startswith("#"))


@dataclass(frozen=True)
class TextLayerEvidence:
    """Counts measured on one page's (or one document's) text layer."""

    arabic_letters: int
    pf_letters: int
    words: int
    lexicon_hits: int
    reversed_hits: int
    multi_letter_words: int
    final_first_words: int
    #: The text's dominant script is ARABIC (``[[…]]`` marker tokens stripped first). Part of
    #: the judged population (module docstring): (a) never routes a text where this is False.
    arabic_dominant: bool

    @property
    def pf_share(self) -> float:
        return self.pf_letters / self.arabic_letters if self.arabic_letters else 0.0

    @property
    def lexicon_hit_rate(self) -> float:
        return self.lexicon_hits / self.words if self.words else 0.0

    @property
    def reversed_rate(self) -> float:
        return self.reversed_hits / self.words if self.words else 0.0

    @property
    def final_first_share(self) -> float:
        return self.final_first_words / self.multi_letter_words if self.multi_letter_words else 0.0


def arabic_text_layer_evidence(
    text: str, *, lexicon: frozenset[str] | None = None
) -> TextLayerEvidence:
    """Measure (a) and (b) on ``text``. ``lexicon`` defaults to the committed one, which is
    NOT loaded for a text with no Arabic letter (the identity path of every non-Arabic page)."""
    arabic = sum(1 for ch in text if ch in ARABIC_LETTER)
    if arabic == 0:
        return TextLayerEvidence(0, 0, 0, 0, 0, 0, 0, False)
    lex = load_lexicon() if lexicon is None else lexicon
    pf = sum(1 for ch in text if ch in ARABIC_LETTER and _is_pf(ch))
    words = _words(text)
    hits = rev = multi = final_first = 0
    for w in words:
        key = _fold(w)
        if len(key) >= 2:
            if key in lex:
                hits += 1
            elif key[::-1] in lex:
                rev += 1
        letters = [ch for ch in w if ch in ARABIC_LETTER]
        if len(letters) >= 2 and _is_pf(letters[0]):
            multi += 1
            if _is_final_form(letters[0]):
                final_first += 1
    return TextLayerEvidence(
        arabic, pf, len(words), hits, rev, multi, final_first, arabic_dominant(text)
    )


@dataclass(frozen=True)
class TextLayerThresholds:
    """TC-FA-7's bars. Written from the calibration leg's distributions, then frozen."""

    theta_rev: float  # (a) reversed-word share above which a page is reversed
    theta_final_first: float  # (a) PF words starting with a FINAL form, above which reversed
    lexicon_floor: float  # (a) corroboration: the lexicon hit rate must be BELOW this
    theta_pf: float  # (b) presentation-form share — report-only
    #: The judged population's size floor: (a) routes only a text with at least this many
    #: Arabic letters (and ARABIC-dominant); below it reversed evidence is report-only.
    min_arabic_letters: int


#: TC-FA-7's FROZEN BARS (``docs/plans/session-142/farsi/TEST-CARD-TC-FA-7.md``, frozen
#: 2026-11-11; ``tests/unit/ingest/test_fa_text_layer_route.py`` pins these to the card's block).
#: Written from the committed calibration — never edit a value here without re-running the
#: calibration leg and re-freezing the card. ``None`` disables routing (the pre-freeze state).
FROZEN_THRESHOLDS: TextLayerThresholds | None = TextLayerThresholds(
    theta_rev=0.15,
    theta_final_first=0.30,
    lexicon_floor=0.25,
    theta_pf=0.30,
    min_arabic_letters=200,
)

Reason = Literal[
    "no_arabic",
    "uncalibrated",
    "reversed",
    "reversed_report_only",
    "reversed_uncorroborated",
    "pf_report_only",
    "ok",
]

#: The verdict reasons a caller RECORDS (the parse report, ``documents.meta.text_layer``):
#: the route and the three report-only readings. ``ok`` / ``no_arabic`` / ``uncalibrated`` are
#: never recorded, so a document with no Arabic-script finding carries no record at all.
#: Every reading whose reversed rate or final-form share clears its bar is in this set: reversed
#: evidence is never ``ok``.
REPORTED_REASONS: frozenset[str] = frozenset(
    {"reversed", "reversed_report_only", "reversed_uncorroborated", "pf_report_only"}
)


@dataclass(frozen=True)
class TextLayerVerdict:
    route: bool
    reason: Reason


class _Unset:
    """Sentinel type: :func:`verdict`'s ``thresholds`` argument was omitted."""


_UNSET = _Unset()


def verdict(
    ev: TextLayerEvidence, thresholds: TextLayerThresholds | None | _Unset = _UNSET
) -> TextLayerVerdict:
    """(a) routes (a PDF page → OCR; a non-PDF document → ``FA_REVERSED_TEXT``) inside the
    judged population and is ``reversed_report_only`` outside it; reversed evidence WITHOUT the
    low lexicon hit rate is ``reversed_uncorroborated`` (recorded, never routed, whatever the
    population); (b) alone is report-only; no thresholds → never routes (``uncalibrated``).
    The route itself is unchanged by the third reading: it fires exactly when it did before
    that reading had a name. An omitted ``thresholds`` resolves
    :data:`FROZEN_THRESHOLDS` at CALL time, so freezing the bars (or patching them in a test)
    reaches every caller that does not pass its own."""
    if isinstance(thresholds, _Unset):
        thresholds = FROZEN_THRESHOLDS
    if ev.arabic_letters == 0 or ev.words == 0:
        return TextLayerVerdict(False, "no_arabic")
    if thresholds is None:
        return TextLayerVerdict(False, "uncalibrated")
    low_lexicon = ev.lexicon_hit_rate < thresholds.lexicon_floor
    reversed_evidence = (
        ev.reversed_rate > thresholds.theta_rev
        or ev.final_first_share > thresholds.theta_final_first
    )
    if reversed_evidence and low_lexicon:
        judged = ev.arabic_dominant and ev.arabic_letters >= thresholds.min_arabic_letters
        return TextLayerVerdict(judged, "reversed" if judged else "reversed_report_only")
    if reversed_evidence:
        # (a)'s rate half without its corroboration: a partly reversed text. Before the
        # presentation-form branch, so the ORDER finding is the one a record carries.
        return TextLayerVerdict(False, "reversed_uncorroborated")
    if ev.pf_share > thresholds.theta_pf:
        return TextLayerVerdict(False, "pf_report_only")
    return TextLayerVerdict(False, "ok")


#: The checks a ``LanguageSpec.text_layer_check`` may name (the registry stays import-free of
#: ``km.ingest``: it names the check, this module resolves it).
CHECKS = {"arabic": arabic_text_layer_evidence}


def active_checks(active: Iterable[str]) -> tuple[str, ...]:
    """The check names the ACTIVE languages register, deduplicated, in name order. Empty when
    no active language has one (en/ru/zh only): then no caller measures anything."""
    return tuple(
        sorted({name for code in active if (name := KNOWN[code].text_layer_check) is not None})
    )


def check_text(
    text: str, active: Iterable[str]
) -> tuple[str, TextLayerEvidence, TextLayerVerdict] | None:
    """Run the active languages' text-layer checks on one text (a PDF page's text layer, or a
    non-PDF document's native text) under :data:`FROZEN_THRESHOLDS`.

    Returns ``(check name, evidence, verdict)`` of the first check that ROUTES, else of the
    first whose reading is recorded (:data:`REPORTED_REASONS`), else ``None`` — which is the
    answer for every text with no Arabic-script evidence and for every active set without a
    check, so the caller's behaviour there is exactly what it was before the check existed."""
    reported: tuple[str, TextLayerEvidence, TextLayerVerdict] | None = None
    for name in active_checks(active):
        ev = CHECKS[name](text)
        v = verdict(ev)
        if v.route:
            return name, ev, v
        if reported is None and v.reason in REPORTED_REASONS:
            reported = (name, ev, v)
    return reported
