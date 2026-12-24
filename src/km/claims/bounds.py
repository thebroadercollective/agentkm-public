"""OI-20 bounds-envelope activation — deterministic ``value_raw`` -> ``{min,max}`` derivation.

**What OI-20 asks for.** The row (and the session-18 resolution doc, §1.1/§2.2) pins the
activation shape exactly:

    "Real activation (post-run, own measured A/B per D-IMPL-118 sequencing) = hybrid
    ``{mag,unit,si,min,max}`` emission OR an ``identity.py`` envelope key."

This module is the **hybrid-emission** half, done *deterministically* instead of by prompt.
The prompt route (the envelope-norm prompt revision under ``prompts/extractor/``; its filename
is deliberately NOT spelled here — ``tests/unit/claims/test_prompt_v2_envelope.py`` greps
``src/km`` for it as the "prompt is not wired in as active" gate, and this module must not trip
it) is the one the row calls unmeasurable twice over:
its canonical ``{min,max,unit_si}`` shape clusters only when ``value_raw`` is digit-initial
(``identity.py:244-252,130-141``), and swapping the deployed extractor prompt requires a live
A/B on endpoints that a campaign owns. A model-free derivation off the ``value_raw`` the v1
extractor **already** stores has neither problem:

* it produces the hybrid shape ``{mag,unit,si,min,max}`` — the shape the W2 gold declares and
  ``worldspec._check_value_norm`` already forces — so clustering is unchanged (the claim keeps
  its ``{unit, si}`` fallback key and clusters exactly as it does today);
* it needs no model call, so it is measurable on a frozen substrate with no endpoint budget.

**Precedent.** OI-157 landed the same shape one field over: ``si`` is recomputed at COMPARE
time only, and the store-side backfill (:mod:`km.claims.si_backfill`) is a separate, deferred,
revert-ledgered write. This module keeps that split — :func:`derive_envelope` is consumed by
``contradict._violates`` at compare time (flag-gated, default OFF); :func:`hybrid_value_norm`
exists so a later store-side backfill has a decided, provenance-stamped shape to write, and is
not on any write path today.

**This module is pure.** No DB, no config, no model. It decides or it abstains.

**Seven refusals, all deliberate** — an envelope feeds a DURABLE tension verdict, and a durable
tension can only ever be dismissed, never deleted (M30), so a guess is not recoverable:

1. *No bound marker in ``value_raw``* -> abstain. A point value is not an envelope; the
   marker vocabulary below is a closed list, not a heuristic.
2. *Number count that does not match the marker* -> abstain (a range marker with one number,
   two numbers with no range marker, three numbers).
3. *Comma followed by exactly three digits* -> abstain. RU decimal "1,500" (== 1.5) vs EN
   thousands "1,500" (== 1500) is genuinely ambiguous in a bilingual corpus — inherited
   verbatim from ``identity._parse_quantity_raw``'s F2 refusal, for the same reason.
4. *No derivable ``si``/``mag`` ratio* -> abstain. The envelope MUST live in the same frame as
   the instance pole's ``si``, and the only frame-faithful scale available is the claim's own
   ``si/mag``. An independent unit table would disagree with the extractor's ``si`` exactly
   where OI-157 measured it to be wrong (25.6% of RU quantity claims), turning a store defect
   into a fabricated tension. A non-positive ratio (an affine °C -> K conversion) abstains.
5. *The claim's own ``si`` falls outside the envelope it just stated* -> abstain. This is
   worldspec gate **G-5** ("the principle pole's own ``si`` lies inside its envelope";
   ``eval/tools/worldspec.py``) enforced engine-side: if the parse and the extractor disagree
   about what the sentence says, we do not adjudicate on it.
6. *A marker that is not unambiguously a bound word* -> abstain (wave-3 review). Two classes,
   both of which produced silently-WRONG envelopes rather than over-firing, and neither of
   which G-5 can catch (the fabricated bound equals the claim's own ``si``, so it trivially
   lies inside its own envelope):

   * **Unit collision.** ``min``/``max`` are bound abbreviations *and* unit tokens. ``"30 min"``
     (a point-valued duration, a real EN-techdoc population) derived ``{min: 1800}``. Resolved
     positionally — a bound abbreviation PRECEDES its number, a unit token FOLLOWS one
     (``_MIN_ABBREV_RE``) — plus an outright refusal when the abbreviation equals the claim's
     own ``unit``.
   * **RU prepositional readings.** Bare ``до``/``от`` are directional prepositions far more
     often than they are bounds: ``"5 шт. до отправки"`` ("5 units before dispatch") derived
     ``{max: 5}``, ``"увеличилась до 50 %"`` ("increased to 50%") derived ``{max: 0.5}``.
     Adjacency does not separate these — ``до 50 %`` is adjacent and still not a bound — so
     both are **removed from the one-sided vocabulary entirely**. They survive only inside the
     paired range pattern ``от X до Y``, where the construction is unambiguous. RU one-sided
     bounds keep full coverage through ``не менее``/``не ниже``/``минимум`` and
     ``не более``/``не выше``/``не превышает``/``максимум``.

   Both fixes cost recall and that is the intended direction: **abstention is always
   acceptable, a wrong envelope never is.** One of them BUYS recall — ``"10 min at most"``
   previously abstained (bare ``min`` and ``at most`` both fired -> ambiguous), and now
   derives correctly.
7. *A malformed Arabic thousands group* -> abstain (OI-1040). U+066C joins digits only where it is
   well-formed thousands grouping (OI-940's rule, ``support_folds.fa_thousands_join_at``); a numeric
   token holding any other U+066C refuses the whole value, in a range and in a single bound alike.
"""

from __future__ import annotations

import math
import re
from typing import TypeGuard

__all__ = [
    "BOUNDS_SOURCE_KEY",
    "BOUNDS_SOURCE_VALUE",
    "derive_envelope",
    "hybrid_value_norm",
]

#: Provenance stamp for a derived envelope, so a reader can tell a derived ``{min,max}`` from
#: an extractor-native one without consulting an audit table (si_backfill's discipline).
BOUNDS_SOURCE_KEY = "bounds_source"
BOUNDS_SOURCE_VALUE = "derive_envelope"

#: Relative slack on the G-5 self-consistency check — float round-trips only, not a band.
_G5_REL_SLACK = 1e-9

#: A numeric token anywhere in ``value_raw``. Mirrors ``identity._QUANTITY_RAW_RE`` (embedded
#: thousands spaces incl. NBSP/narrow-NBSP, ``.`` or ``,`` decimal mark) but is NOT anchored:
#: a bound phrase puts its number after the marker ("no more than -16 °C").
_NUMBER_RE = re.compile(r"[-+]?\d(?:[\d   ]|٬(?=\d))*(?:[.,٫]\d+)?")

#: Refusal 7 (OI-1040, lane s143-qkey, D-622): ``_NUMBER_RE`` joins U+066C before ANY digit, so a malformed
#: group ("1<U+066C>5" -> 15) used to read as a number -- in a range ("1<U+066C>5–2 kg" keyed as 2..15), in a
#: single-bound phrase and with ASCII digits alike. :func:`_scan_numbers` now refuses a token whose U+066C
#: :func:`km.claims.support_folds.fa_thousands_join_at` (OI-940's rule) does not accept, exactly where the
#: OI-1038 point parse already abstains. A well-formed group reads as before.
#: Farsi FA-B4 (DESIGN §2.6): the Arabic decimal separator ٫ U+066B and thousands separator ٬
#: U+066C. ``\d`` already matches ۰–۹ / ٠–٩ and ``float`` already parses them; the separators were
#: the gap (``۳٫۵`` used to scan as two numbers, 3 and 5). "/" is deliberately NOT a separator:
#: ``۳/۵`` stays two numbers and abstains (split over merge applies to values too).
_FA_DECIMAL = "٫"
_FA_THOUSANDS = "٬"

#: RU decimal vs EN thousands ambiguity — refusal 3.
_AMBIGUOUS_COMMA_RE = re.compile(r",\d{3}$")

#: Two-bound (range) markers. Each is a PAIRED pattern, never a bare connective: a bare
#: ``" to "`` would read "not to exceed 5 Gbps at 10 °C" as a 5..10 range.
_RANGE_RES = (
    re.compile(r"\bbetween\b.*\band\b"),
    re.compile(r"\bfrom\b.*\bto\b"),
    re.compile(r"\d\s*\bto\b\s*[-+]?\d"),
    re.compile(r"\bот\b.*\bдо\b"),
    re.compile(r"\bв\s+диапазоне\b"),
    re.compile(r"\d\s*[–—]\s*[-+]?\d"),
    re.compile(r"\d\s*(?:\.\.\.?|…)\s*[-+]?\d"),
)

#: Lower-bound markers (casefolded ``value_raw``). Every entry is an UNAMBIGUOUS bound word:
#: nothing here doubles as a unit token or a bare preposition. See ``_ABBREV_*`` for the two
#: that are ambiguous, and refusal 6 for the RU prepositions that are excluded entirely.
_MIN_RES = (
    re.compile(r"\bat least\b"),
    re.compile(r"\bno less than\b"),
    re.compile(r"\bnot less than\b"),
    re.compile(r"\bminimum\b"),
    re.compile(r"[≥]|>="),
    re.compile(r"\bне менее\b"),
    re.compile(r"\bне ниже\b"),
    re.compile(r"\bминимум\w*"),
)

#: Upper-bound markers (casefolded ``value_raw``). Same rule as ``_MIN_RES``.
_MAX_RES = (
    re.compile(r"\bno more than\b"),
    re.compile(r"\bnot more than\b"),
    re.compile(r"\b(?:shall not|must not|may not|not)\s+(?:to\s+)?exceed\b"),
    re.compile(r"\bat most\b"),
    re.compile(r"\bup to\b"),
    re.compile(r"\bmaximum\b"),
    re.compile(r"[≤]|<="),
    re.compile(r"\bне более\b"),
    re.compile(r"\bне выше\b"),
    re.compile(r"\bне превыш\w*"),
    re.compile(r"\bмаксимум\w*"),
)

#: ``min``/``max`` are bound ABBREVIATIONS *and* unit tokens ("30 min" is thirty minutes, a
#: point-valued duration). A bare ``\bmin\b`` read the duration as a lower bound and built
#: ``{min: 1800}`` — silently, because G-5 cannot catch it: the fabricated bound IS the claim's
#: own ``si``, so it trivially lies inside its own envelope. Under the activation flag that is a
#: fabricated durable ``bounds_anomaly`` on an entire real population (EN techdoc durations).
#:
#: The disambiguator is POSITION: a bound abbreviation PRECEDES its number ("max 5 MPa",
#: "min. of 10 MPa"); a unit token FOLLOWS one ("30 min"). Anything else abstains — including
#: the trailing-abbreviation form "30 min max", which is a real bound phrasing we deliberately
#: give up rather than re-open the collision. The abbreviation is additionally refused outright
#: when it equals the claim's own ``unit`` (defence in depth, and the rule a future marker
#: addition inherits).
_MIN_ABBREV_RE = re.compile(r"\bmin\b\.?\s*(?:of\s+)?[-+]?\d")
_MAX_ABBREV_RE = re.compile(r"\bmax\b\.?\s*(?:of\s+)?[-+]?\d")
_ABBREV_UNITS = {"min": "min", "max": "max"}


def _is_number(value: object) -> TypeGuard[int | float]:
    """Numeric and not a bool (``True`` is an ``int`` in Python and is never a magnitude)."""
    return isinstance(value, int | float) and not isinstance(value, bool)


def _normalize(text: str) -> str:
    """Casefold + fold the two typographic characters that break plain regexes: the Unicode
    MINUS SIGN (U+2212) and the non-breaking spaces the RU corpus uses as thousands marks."""
    return text.replace("−", "-").replace(" ", " ").replace(" ", " ").replace(" ", " ").casefold()


def _scan_numbers(text: str) -> list[float] | None:
    """All numeric tokens in ``text``, or ``None`` if any token is ambiguous/non-finite, or holds a
    U+066C that is not well-formed thousands grouping (refusal 7)."""
    out: list[float] = []
    for m in _NUMBER_RE.finditer(text):
        if _FA_THOUSANDS in m.group(0):
            # Refusal 7 (OI-1040). Lazy import: support_folds owns the OI-940 thousands rule.
            from km.claims.support_folds import fa_thousands_join_at

            if not all(
                fa_thousands_join_at(text, i)
                for i in range(m.start(), m.end())
                if text[i] == _FA_THOUSANDS
            ):
                return None
        tok = m.group(0).strip().replace(" ", "").replace(_FA_THOUSANDS, "")
        tok = tok.replace(_FA_DECIMAL, ".")
        if _AMBIGUOUS_COMMA_RE.search(tok):
            return None  # refusal 3
        try:
            number = float(tok.replace(",", "."))
        except ValueError:  # pragma: no cover - the regex cannot produce one
            return None
        if not math.isfinite(number):
            return None  # digit-run garbage -> inf
        out.append(number)
    return out


def _any(patterns, text: str) -> bool:
    return any(p.search(text) for p in patterns)


def _bounds_in_display_units(
    value_raw: str, unit: object = None
) -> tuple[float | None, float | None] | None:
    """Parse the bound phrase. Returns display-unit ``(lo, hi)`` (either may be ``None``) or
    ``None`` to abstain. No SI conversion happens here.

    ``unit`` is the claim's own ``value_norm['unit']``, used only to refuse an abbreviation
    marker that IS the unit (see ``_MIN_ABBREV_RE``).
    """
    text = _normalize(value_raw)
    numbers = _scan_numbers(text)
    if not numbers:
        return None

    if _any(_RANGE_RES, text):
        if len(numbers) != 2:
            return None  # refusal 2
        return (min(numbers), max(numbers))

    if len(numbers) != 1:
        return None  # refusal 2

    unit_tok = unit.strip().casefold().rstrip(".") if isinstance(unit, str) else ""
    has_min = _any(_MIN_RES, text) or (
        unit_tok != _ABBREV_UNITS["min"] and bool(_MIN_ABBREV_RE.search(text))
    )
    has_max = _any(_MAX_RES, text) or (
        unit_tok != _ABBREV_UNITS["max"] and bool(_MAX_ABBREV_RE.search(text))
    )
    if has_min == has_max:
        return None  # refusal 1 (neither) / ambiguous (both)
    return (numbers[0], None) if has_min else (None, numbers[0])


def derive_envelope(value_raw: str | None, value_norm: object) -> dict | None:
    """Derive ``{"min": lo, "max": hi}`` (SI, in the claim's own frame) from a bound-phrased
    ``value_raw`` plus its hybrid ``{mag, unit, si}`` ``value_norm``.

    Returns ``None`` — never a partial or guessed envelope — on any of the five refusals in
    the module docstring. Never raises: it runs inside the contradiction engine's transaction.
    """
    if not value_raw or not isinstance(value_raw, str):
        return None
    if not isinstance(value_norm, dict):
        return None
    mag, si = value_norm.get("mag"), value_norm.get("si")
    if not _is_number(mag) or not _is_number(si):
        return None
    if mag == 0:
        return None  # refusal 4: no derivable ratio
    ratio = float(si) / float(mag)
    if not math.isfinite(ratio) or ratio <= 0:
        return None  # refusal 4 (incl. affine/sign-flipping conversions)

    parsed = _bounds_in_display_units(value_raw, value_norm.get("unit"))
    if parsed is None:
        return None
    lo_d, hi_d = parsed
    lo = None if lo_d is None else lo_d * ratio
    hi = None if hi_d is None else hi_d * ratio
    if lo is not None and hi is not None and lo > hi:
        return None
    if (lo is not None and not math.isfinite(lo)) or (hi is not None and not math.isfinite(hi)):
        return None

    # Refusal 5 / worldspec G-5: the claim's own si must lie inside the envelope it states.
    si_f = float(si)
    slack = abs(si_f) * _G5_REL_SLACK
    if lo is not None and si_f < lo - slack:
        return None
    if hi is not None and si_f > hi + slack:
        return None

    return {"min": lo, "max": hi}


def hybrid_value_norm(value_raw: str | None, value_norm: object) -> dict | None:
    """The full hybrid ``{mag,unit,si,min,max}`` shape for a bound-phrased claim, provenance-
    stamped, or ``None`` when the derivation abstains.

    Not on any write path today (see the module docstring): this is the decided shape a later
    store-side backfill writes, kept next to the derivation so the two can never drift. An
    extractor-native envelope (prompt v2, or a spontaneous emission) is left ALONE — the
    derivation is a backfill for the dark v1 path, not a rewrite of a model's own statement.
    """
    if not isinstance(value_norm, dict):
        return None
    if "min" in value_norm or "max" in value_norm:
        return None
    env = derive_envelope(value_raw, value_norm)
    if env is None:
        return None
    return {**value_norm, **env, BOUNDS_SOURCE_KEY: BOUNDS_SOURCE_VALUE}
