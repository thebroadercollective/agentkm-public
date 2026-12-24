"""Store-side ``value_norm.si`` backfill decisions — OI-157 residuals (a) and (b).

**What this closes, and what it deliberately does not.** OI-157's landed fix recomputes SI at
COMPARE time only; the stored ``si`` remains the extractor LLM's in-token arithmetic, wrong for
**25.6% of RU quantity claims** (EN 4.3%), 93% of the errors by more than three orders of
magnitude. Adjudication is repaired; every quantitative ANSWER over those claims is still wrong
by construction, because the retrieval/composer plane reads the stored value. That is residual
(a). Residual (b) is the ~17% of the error mass the compare-time recompute cannot reach: the
multiplier word ("млн"/"млрд"/"тыс"/"million") that survives in ``value_raw`` but was dropped
from BOTH ``mag`` and ``unit``, so ``si_recompute(mag, unit)`` faithfully recomputes the wrong
number. :func:`effective_magnitude` recovers it; that is the only part of the census's four
mechanisms that is reachable without re-extraction.

**This module is pure.** It decides; it never writes. The applying tool is
``eval/tools/oi157_si_backfill.py`` (dry-run by default, ``--apply`` required, emits a revert
ledger). Execution is deferred to the post-drain window: a backfill is a mass write to
``km.claims`` and the A/B campaign is reading that database.

**Four refusals, all deliberate:**

1. *Unresolvable unit* → abstain. Inherited from ``si_recompute``'s contract: an abstention is
   a first-class outcome and must never be converted into a guess.
2. *Ambiguous denominator* → abstain. ``km.claims.si_units``'s ``_DENOM_ALIAS`` reads a bare
   Cyrillic ``г`` denominator as "per year", which is right for this corpus's rate vocabulary
   and wrong for a genuine per-gram label. The module docstring marks this ACCEPTED FOR
   COMPARE TIME ONLY and explicitly NOT acceptable for a backfill — at compare time the cost
   is one verdict on one pair; a backfill writes it forever. :data:`_AMBIGUOUS_DENOM_RE`
   is that refusal.
3. *``mag`` that is not the bare number in ``value_raw``* → no multiplier recovery. If the
   extractor already folded something into ``mag`` we do not know what, so we leave it.
4. *An INTERVAL-shaped ``value_norm``* (OI-147, Fable F7) → abstain. :meth:`BackfillDecision.apply`
   rewrites ``si`` from ``mag`` alone and would leave ``si_lo``/``si_hi`` stale beside it — an
   internally inconsistent interval, worse than none. An interval's ``si`` is already
   ``si_recompute``d from the BOUND endpoint by
   :func:`km.claims.value_shape.interval_value_norm`, so there is nothing here to repair.

**Nothing is destroyed.** :meth:`BackfillDecision.apply` writes the recomputed value into
``si``, preserves the extractor's original under ``si_extractor`` (once — a second pass never
overwrites it), and stamps ``si_source = "si_recompute"`` so a reader can tell a backfilled
claim from an extractor-native one without consulting an audit table.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TypeGuard

from km.claims.si_units import _WORD_MULT, si_recompute
from km.claims.value_shape import (
    SHAPE_INTERVAL,
    SHAPE_KEY,
    parse_display_range,
    scale_was_applied,
)

__all__ = [
    "BackfillCensus",
    "BackfillDecision",
    "SI_DIMENSION_KEY",
    "SI_EXTRACTOR_KEY",
    "SI_SOURCE_KEY",
    "SI_SOURCE_VALUE",
    "TIME_DIMENSION",
    "effective_magnitude",
    "glued_scale_at",
    "looks_like_calendar_year",
    "multiplier_candidate",
    "multiplier_unit_class",
    "plan_backfill",
    "scale_word_in",
]

#: Where the extractor's original ``si`` is preserved. Written at most once.
SI_EXTRACTOR_KEY = "si_extractor"
#: Provenance stamp so a backfilled ``si`` is distinguishable from an extractor-native one.
SI_SOURCE_KEY = "si_source"
SI_SOURCE_VALUE = "si_recompute"
#: The canonical base unit the backfilled ``si`` is expressed in. The extractor-native ``si``
#: field is dimension-FREE, which is how "19 млн т" (kg) and "20 млн т/год" (kg/s) end up
#: side by side in one column looking comparable. Writing the dimension alongside is the one
#: piece of information that makes a backfilled value safe for the answer plane to use.
SI_DIMENSION_KEY = "si_dimension"

#: Relative band inside which a recomputed ``si`` is treated as already correct. Purely an
#: anti-churn device: without it, float round-trips would rewrite millions of rows to change
#: the 15th digit.
_UNCHANGED_REL = 1e-9

#: A bare Cyrillic ``г`` (optionally dotted) as a rate DENOMINATOR — the one label shape
#: ``si_units`` resolves by an accepted-for-compare-time-only assumption. See refusal 2.
_AMBIGUOUS_DENOM_RE = re.compile(r"/\s*г\.?\s*$|/\s*г\.?\s*/")

#: A leading numeric token in ``value_raw`` — Cyrillic corpora use both "," and "." as the
#: decimal separator and both NBSP and thin space as the thousands separator.
#: Farsi FA-B4 (DESIGN §2.6): ٬ U+066C (thousands, only between digits) and ٫ U+066B (decimal)
#: are part of the number, exactly as ``bounds._NUMBER_RE`` reads them.
_LEADING_NUMBER_RE = re.compile(r"[-+]?\d(?:[\d\s  ]|٬(?=\d))*(?:[.,٫]\d+)?")

#: A ``value_raw`` that is nothing but a 4-digit calendar year. Found by the FIRST dry run
#: against live ``km``: claims like ``value_raw='1956'``, ``unit='year'`` are CALENDAR YEARS
#: mis-labelled with a duration unit, and ``si_recompute`` faithfully reads them as "1956
#: years" = 6.17e10 s. At compare time that is harmless — two such claims recompute the same
#: way and still compare correctly. A BACKFILL would write 6.17e10 into the store and destroy
#: the only usable number on the row: exactly the class of damage a dry run exists to catch.
_BARE_YEAR_RE = re.compile(r"^\s*(1[89]\d{2}|20\d{2})\s*$")
#: A ``value_raw`` that is nothing but TWO calendar years and a range separator. Deliberately
#: NOT built on ``bounds._RANGE_RES``: that vocabulary excludes the ASCII hyphen on purpose
#: (a bare "-" is a sign, and "5 - 3 kV" must not read as a range), and the exclusion leaves
#: "1956 - 1960" looking like a scalar to every parser in the tree — so the scalar planner
#: below used to rewrite its ``si`` to 6.17e10 s. Anchored end to end on two 4-digit years,
#: which is the one context where a hyphen cannot be a sign.
_BARE_YEAR_RANGE_RE = re.compile(
    r"^\s*(?:1[89]\d{2}|20\d{2})\s*(?:[-‐-―−~]+|\.{2,3}|…|to|по|до)"
    r"\s*(?:1[89]\d{2}|20\d{2})\s*$",
    re.IGNORECASE,
)
#: The dimension a calendar-year confusion produces. Explicit rather than "anything time-like"
#: so a genuine duration expressed in seconds is never refused.
_TIME_DIMENSION = "s"
#: Public alias — the write-time normaliser (``km.claims.write_norm``) has to apply the SAME
#: composite guard on the interval path, which never reaches :func:`plan_backfill`. Exported so
#: the two paths cannot drift into two different ideas of "time-like" (fold round 2, F3).
TIME_DIMENSION = _TIME_DIMENSION


def looks_like_calendar_year(value_raw: object) -> bool:
    """Is this ``value_raw`` a bare calendar YEAR, or a bare calendar-year RANGE?

    The single-year half is the refusal the first live dry run bought: ``value_raw='1956'``
    with ``unit='year'`` is a calendar year mis-labelled with a duration unit, and writing
    6.17e10 s over it destroys the only usable number on the row.

    The RANGE half was added in session 74's fold round 2 (Fable F3). ``"1956–1960"`` is the
    same confusion one shape over, and it reaches TWO writers: this planner (which used to see
    only the bare form and would happily rewrite ``si`` from ``mag=1956``) and
    ``value_shape.interval_value_norm``, which would mint an interval spanning
    6.17e10…6.19e10 s. The endpoints are read with the existing range parser rather than a
    second separator vocabulary, so "1956 - 1960", "1956–1960" and "2010…2015" are one rule.

    This predicate is only ever used TOGETHER with a :data:`TIME_DIMENSION` check on the
    resolved unit, so "1956–1960 MW" (a real range that happens to be written with two
    year-shaped numbers) is untouched.
    """
    if not isinstance(value_raw, str):
        return False
    if _BARE_YEAR_RE.match(value_raw) or _BARE_YEAR_RANGE_RE.match(value_raw):
        return True
    # OI-299 (Fable round 1, M1): a year is never written "1.9–2.0 thousand", so a range that
    # CONSUMED a trailing scale word is never a calendar-year range. Without this,
    # "1.9–2.0 thousand hours" scales to 1900…2000, trips the four-digit test, and the
    # write-time normaliser refuses an ordinary duration with a durable, false
    # `calendar_year_not_duration` stamp — a new mislabelled refusal, not an inherited one.
    if scale_was_applied(value_raw):
        return False
    parsed = parse_display_range(value_raw)
    if parsed is None:
        return False
    lo, hi, _unit_token = parsed
    return _is_year_number(lo) and _is_year_number(hi)


def _is_year_number(value: object) -> bool:
    """A whole number that IS a four-digit year, tested through the same regex as the text."""
    if not _is_number(value):
        return False
    f = float(value)
    return f.is_integer() and _BARE_YEAR_RE.match(str(int(f))) is not None


def _is_number(value: object) -> TypeGuard[int | float]:
    """Declared as a ``TypeGuard`` (mirroring ``compare._finite_number``) so callers can hand
    the untyped, JSON-sourced ``value_norm`` members straight to ``float()``."""
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _to_float(token: str) -> float | None:
    cleaned = re.sub(r"[\s  ٬]", "", token).replace(",", ".").replace("٫", ".")
    try:
        return float(cleaned)
    except ValueError:
        return None


#: OI-317 — the ONE short scale form honoured when GLUED to a number ("22k Hz"). Only ``k``:
#: the frozen session-19 set carries 54 rows of it and 0 of a glued ``mn``/``bn`` (which also
#: collide — "30mn" is minutes), and every uppercase form is a unit ("300K" kelvin, "5M" molar,
#: "2B" bytes). Exact lowercase, like ``si_units._SHORT_MULT_EXACT_LOWER``.
_GLUED_SCALE_TOKENS: frozenset[str] = frozenset({"k"})

#: A maximal run of letters — the token shape every scale word takes.
_LETTER_RUN_RE = re.compile(r"[^\W\d_]+", re.UNICODE)


def glued_scale_at(text: str | None, pos: int) -> tuple[float, str] | None:
    """``(factor, token)`` for a short scale form GLUED at ``pos`` — just after a numeric
    literal — or ``None`` (OI-317).

    Three conditions, all required: the character before ``pos`` is a digit (glued, never
    spaced); the letter run starting at ``pos`` is MAXIMAL and is exactly a member of
    :data:`_GLUED_SCALE_TOKENS`, case-sensitively — so ``"22kHz"`` (the run is ``kHz``, a unit),
    ``"5km"``, ``"5kg"``, ``"300K"`` and Cyrillic ``"22к"`` never match. The one primitive both
    the single-value reader (:func:`_multiplier_in`) and the range parser
    (``value_shape._parse_range``) call, so the two paths cannot drift.
    """
    if not text or pos <= 0 or pos >= len(text) or not text[pos - 1].isdigit():
        return None
    m = _LETTER_RUN_RE.match(text, pos)
    if m is None or m.group(0) not in _GLUED_SCALE_TOKENS:
        return None
    token = m.group(0)
    return _WORD_MULT[token], token


def _multiplier_in(text: str | None) -> tuple[float, str] | None:
    """The first scale word in ``text`` as ``(factor, token)``, or None.

    Word-boundary matched against ``si_units._WORD_MULT`` so the vocabulary cannot drift from
    the table that does the actual conversion. Short exact-lowercase-only forms ("k", "mn")
    are excluded here: on their own inside prose they collide with ordinary words far more
    often than they mean a multiplier, and every measured case in the census is a long form.

    **One exception (OI-317):** a ``k`` GLUED to the LEADING number (:func:`glued_scale_at` at
    the end of the :data:`_LEADING_NUMBER_RE` match) — "1k Hz", "€900k". Anchored on purpose:
    the leading number is the one :func:`multiplier_candidate` compares ``mag`` against, so in
    "400 Hz to 1k Hz" the ``k`` belongs to the 1, not the 400, and is not read. ⚠ A row this
    admits can carry ``value_norm.si_multiplier_candidate``, the OI-157 ON pass's selector — the
    ON pass then multiplies its ``si`` by 1e3, under the unchanged OI-338 guards.
    """
    if not text:
        return None
    norm = unicodedata.normalize("NFKC", text)
    lead = _LEADING_NUMBER_RE.search(norm)
    for m in _LETTER_RUN_RE.finditer(norm):
        token = m.group(0)
        low = token.casefold()
        if len(low) < 3:
            if lead is not None and m.start() == lead.end():
                hit = glued_scale_at(norm, m.start())
                if hit is not None:
                    return hit
            continue
        factor = _WORD_MULT.get(low)
        if factor is not None:
            return factor, low
    return None


def scale_word_in(text: str | None) -> tuple[float, str] | None:
    """Public accessor for :func:`_multiplier_in` — the ONE scale-word reader.

    Added for OI-299: ``value_shape`` needs the same vocabulary and the same word-boundary /
    short-form rules to read a scale word that trails a RANGE, and cannot import a private
    name across the module boundary (nor keep a second list, which is how the two paths would
    drift). No rule of its own; a rename would be a lie.
    """
    return _multiplier_in(text)


def effective_magnitude(
    value_raw: str | None, mag: object, unit: str | None
) -> tuple[float | None, str]:
    """``(magnitude to feed si_recompute, reason)`` — OI-157 residual (b).

    ``reason`` is ``"multiplier_recovered"`` when a scale word present in ``value_raw`` but
    absent from ``unit`` was applied, ``"unchanged"`` when ``mag`` is used as-is, and
    ``"no_magnitude"`` when ``mag`` is not a finite number (abstain).
    """
    if not _is_number(mag):
        return None, "no_magnitude"
    magf = float(mag)
    hit = _multiplier_in(value_raw)
    if hit is None:
        return magf, "unchanged"
    factor, token = hit
    # Already carried by the unit label ("млн т") — si_recompute applies it there; applying it
    # again would be a 10^6 double-count.
    if _multiplier_in(unit) is not None:
        return magf, "unchanged"
    # Only recover when ``mag`` IS the bare number that precedes the scale word. Anything else
    # means the extractor folded something in and we cannot tell what.
    m = _LEADING_NUMBER_RE.search(unicodedata.normalize("NFKC", value_raw or ""))
    if m is None:
        return magf, "unchanged"
    bare = _to_float(m.group())
    if bare is None or not math.isclose(bare, magf, rel_tol=1e-9, abs_tol=0.0):
        return magf, "unchanged"
    del token
    return magf * factor, "multiplier_recovered"


#: OI-338 item (1) — the unit labels whose SI conversion factor CANNOT be a decimal scale word,
#: keyed by the label as it is stored (NFKC-normalised, rate denominator stripped) and mapped to
#: its class. Only a label in this table may be repaired by the ``si_extractor`` arm below;
#: **anything unlisted is skipped**, and the skipped labels are listed on the census so an owner
#: disposes of a measured population rather than a guess.
#:
#: Why a table and not a rule. For ``Mt`` the two readings COINCIDE: "33,75 млн. т" stored with
#: ``unit='Mt'`` has ``si_extractor = 3.375e7 = mag × 1e6`` *because the label's own prefix is
#: that same 1e6*, and the stored ``si`` (3.375e10 kg) is already right — so the discriminator
#: fires on a row that must not be touched. Nothing in the label text says which of the two it
#: is; only the knowledge that ``USD``/``t``/``m3`` carry no prefix does. The population is the
#: E-final §G.5 candidate split (``eval/reports/session-78/e-final/g5/candidate-split.txt``):
#: 185 currency + 36 prefix-less tonnage + 3 ``m3`` are eligible; ``Mt`` (146), ``Gt`` (21),
#: ``Mt/a`` + ``Mt/year`` (26), ``Ma`` (20), ``Bcm/a`` + ``bn m3/yr`` (6) and the 10 unlisted
#: labels are not.
#:
#: Case-SENSITIVE (OI-124's rule): ``t`` is a tonne and ``T`` is a tesla.
_PREFIX_FREE_UNIT_SYMBOLS: dict[str, str] = {
    "USD": "currency",
    "EUR": "currency",
    "RUB": "currency",
    "$": "currency",
    "€": "currency",
    "₽": "currency",
    "t": "mass",
    "т": "mass",
    "m3": "volume",
    "м3": "volume",
    "m³": "volume",
    "м³": "volume",
}

#: The same table for WORD forms, matched case-INSENSITIVELY (a word form has no case-bearing
#: SI symbol to collide with). RU and EN, per OI-338's "currency + their RU/EN word forms";
#: ``si_units`` resolves these to the same dimensions as the codes above.
_PREFIX_FREE_UNIT_WORDS: dict[str, str] = {
    "usd": "currency",
    "eur": "currency",
    "rub": "currency",
    "dollar": "currency",
    "dollars": "currency",
    "euro": "currency",
    "euros": "currency",
    "ruble": "currency",
    "rubles": "currency",
    "rouble": "currency",
    "roubles": "currency",
    "доллар": "currency",
    "доллара": "currency",
    "долларов": "currency",
    "доллары": "currency",
    "рубль": "currency",
    "рубля": "currency",
    "рублей": "currency",
    "евро": "currency",
    "ton": "mass",
    "tons": "mass",
    "tonne": "mass",
    "tonnes": "mass",
    "тонна": "mass",
    "тонны": "mass",
    "тонн": "mass",
}

#: Relative band for the ``si_extractor`` comparisons. The same 1e-6 the self-consistency guard
#: uses, for the same reason: the extractor's number is the product of in-token arithmetic on a
#: decimal literal, so exact equality would miss half the class and a looser band would start
#: reading 1e3 apart as equal.
_EXTRACTOR_AGREE_REL = 1e-6

#: Every reason this module gives for "a scale word was found and something was decided about
#: it". Named once so the ``unchanged`` line below cannot fold one back into
#: ``already_correct`` — which is exactly what hid the class on the §G.5 artefact (E-44).
MULTIPLIER_REASONS = frozenset(
    {
        "multiplier_candidate",
        "multiplier_in_unit",
        "multiplier_no_si_extractor",
        "multiplier_extractor_agrees",
        "multiplier_extractor_unreadable",
    }
)

#: The subset of :data:`MULTIPLIER_REASONS` that means "found, and NOT repairable" — the
#: population whose unit labels the census lists.
MULTIPLIER_SKIP_REASONS = frozenset(MULTIPLIER_REASONS - {"multiplier_candidate"})


#: Scale prefixes a DENOMINATOR token may carry. ``MM`` (industry "million", as in ``MMBtu``)
#: comes first so it is not read as a bare ``M``. Over-broad on purpose: holding one honest
#: ``USD/kg`` costs nothing, and mis-scaling a price per unit costs a factor of a thousand.
_DENOM_SCALE_PREFIXES = ("MM", "M", "G", "T", "P", "B", "k")


def _denominator_carries_scale(denominator: str) -> bool:
    """Does this rate label's DENOMINATOR carry a scale of its own? — OI-338 fold, Fable F1.

    The MAJOR finding of round 1, on a real row: ``до 1937 долл. за тыс. кубов`` is stored
    ``mag=1937``, ``unit='USD/1000m3'``, ``si=1.937 USD/m3`` — which is CORRECT, because the
    ``тыс`` belongs to the *thousand cubic metres* in the denominator and the label's ``1000``
    already encodes it. :func:`_multiplier_in` has no positional rule (it takes the first scale
    word anywhere in ``value_raw``), so the arm read the extractor's 1,937,000 as "the store
    lost a scale word" and would have written a value 1000× too large. The same shape is live
    for the 40 ``USD/MMBtu`` rows (``10.84 долларов США за миллион британских термических
    единиц``).

    So a label whose denominator carries a digit run, a scale WORD, or a scale-PREFIXED token is
    not classed at all: the row lands in ``multiplier_in_unit`` and is LISTED, which is the
    treatment every other "the label may already carry it" shape gets. This is the predicate
    that makes the arm safe — the ``si_extractor`` agreement never was, because the extractor's
    own number is just as happy to be scaled by the denominator's word.
    """
    denom = denominator.strip()
    if not denom:
        return False
    if any(ch.isdigit() for ch in denom):
        return True
    if _multiplier_in(denom) is not None:
        return True
    for token in re.findall(r"[^\W_]+", denom, flags=re.UNICODE):
        for prefix in _DENOM_SCALE_PREFIXES:
            if token.startswith(prefix) and len(token) > len(prefix):
                return True
    return False


def multiplier_unit_class(unit: object) -> str | None:
    """The class of ``unit`` in the prefix-free table, or ``None`` for "not listed → skip".

    A rate denominator is stripped before the lookup (``USD/year`` is currency, ``Mt/a`` is
    still an ``Mt``), because the class is a property of the numerator's label.

    But a denominator that carries a scale of its OWN disqualifies the label entirely
    (:func:`_denominator_carries_scale`) — ``USD/1000m3`` and ``USD/MMBtu`` are rates *per
    thousand cubic metres* and *per million Btu*, and the scale word in their ``value_raw``
    belongs to that denominator, not to the magnitude. Round 1's review found a real row where
    the earlier "strip the denominator" reading planned a value 1000× too large; this is the
    correction, and it is the predicate the arm's safety actually rests on.
    """
    if not isinstance(unit, str):
        return None
    label = unicodedata.normalize("NFKC", unit).strip()
    numerator, _, denominator = label.partition("/")
    numerator = numerator.strip()
    if not numerator:
        return None
    if _denominator_carries_scale(denominator):
        return None
    hit = _PREFIX_FREE_UNIT_SYMBOLS.get(numerator)
    if hit is not None:
        return hit
    return _PREFIX_FREE_UNIT_WORDS.get(numerator.casefold())


def _prefix_less_verdict(
    value_norm: Mapping[str, object],
    plain_mag: float,
    factor: float,
    unit: object,
    plain_si: float,
) -> str:
    """Why a SELF-CONSISTENT row is (or is not) a prefix-less multiplier candidate — OI-338 (1).

    Reached only when the extractor's stored ``si`` agrees with ``si_recompute(mag, unit)``,
    which for a prefix-BEARING label means "the pair is complete, nothing was dropped" and for a
    prefix-LESS one means nothing at all (``si_recompute(26.9, USD) == 26.9`` always). The
    second reader is the extractor's OWN number, preserved as ``si_extractor`` by write-norm-v1:
    if it equals ``mag × factor`` — the scaled reading, in the LABEL's display scale, which is
    how the extractor writes it — and does NOT equal the plain recompute, then the model read
    the scale word and the store lost it. ``19 тыс. т`` is the case the second clause exists
    for: there ``mag × factor`` and ``si_recompute`` are the same 19,000 and nothing is settled.
    """
    if multiplier_unit_class(unit) is None:
        return "multiplier_in_unit"
    si_extractor = value_norm.get(SI_EXTRACTOR_KEY)
    if not _is_number(si_extractor):
        return "multiplier_no_si_extractor"
    extractor = float(si_extractor)
    scaled = plain_mag * factor
    agrees_scaled = math.isclose(extractor, scaled, rel_tol=_EXTRACTOR_AGREE_REL, abs_tol=0.0)
    agrees_plain = math.isclose(extractor, plain_si, rel_tol=_EXTRACTOR_AGREE_REL, abs_tol=0.0)
    if agrees_scaled and not agrees_plain:
        return "multiplier_candidate"
    if agrees_plain:
        return "multiplier_extractor_agrees"
    # Fable F2: on the E-final population 59 rows land here — the extractor's number matches
    # NEITHER reading ("27,2 миллиона тонн в год" with `t/y` and `si_extractor` 8.6e8: it plainly
    # read the scale word, in some base of its own). Held, like everything else this function
    # cannot settle — but under a name that says so, because calling it "the extractor agrees"
    # would tell the owner the opposite of what happened on the rows they are disposing of.
    return "multiplier_extractor_unreadable"


def multiplier_candidate(
    value_raw: str | None, mag: object, unit: str | None
) -> tuple[float, str] | None:
    """The scale word this claim DROPPED, as ``(factor, token)`` -- or ``None``.

    OI-157 residual (b), read-only half. :func:`effective_magnitude` already finds exactly this
    and then ``del``etes the token; A14's write-time normaliser needs the token itself, to stamp
    ``value_norm.si_multiplier_candidate`` on the row so the post-drain reviewed ON pass is a
    ``SELECT`` over an enumerated population rather than a re-derivation.

    A pure accessor: it applies the SAME three guards as :func:`effective_magnitude` (``mag`` is
    a finite number; the multiplier is not already carried by the unit label; ``mag`` IS the bare
    leading number of ``value_raw``) and adds no rule of its own. Anything it returns,
    ``effective_magnitude`` would have recovered -- which is the point: the marked population and
    the recovered population are the same population, by construction rather than by comment.
    """
    if not _is_number(mag):
        return None
    hit = _multiplier_in(value_raw)
    if hit is None:
        return None
    if _multiplier_in(unit) is not None:
        return None
    m = _LEADING_NUMBER_RE.search(unicodedata.normalize("NFKC", value_raw or ""))
    if m is None:
        return None
    bare = _to_float(m.group())
    if bare is None or not math.isclose(bare, float(mag), rel_tol=1e-9, abs_tol=0.0):
        return None
    return hit


@dataclass(frozen=True, slots=True)
class BackfillDecision:
    """What the backfill would do to ONE claim's ``value_norm``.

    ``action`` is ``"update"`` (write ``new_si``), ``"unchanged"`` (already correct) or
    ``"abstain"`` (refused — ``new_si`` is None and ``reason`` says why).
    """

    action: str
    reason: str
    old_si: float | None
    new_si: float | None
    dimension: str | None

    def apply(self, value_norm: dict) -> dict:
        """A NEW ``value_norm`` dict carrying the recomputed ``si``. Never mutates the input.

        Raises ``ValueError`` on a non-``update`` decision — an abstention that silently
        produced a value would be the exact failure mode this module exists to prevent.
        """
        if self.action != "update" or self.new_si is None:
            raise ValueError(f"cannot apply a {self.action!r} decision ({self.reason})")
        out = dict(value_norm)
        if SI_EXTRACTOR_KEY not in out:
            out[SI_EXTRACTOR_KEY] = self.old_si
        out["si"] = self.new_si
        out[SI_SOURCE_KEY] = SI_SOURCE_VALUE
        out[SI_DIMENSION_KEY] = self.dimension
        return out


def plan_backfill(
    value_norm: object, value_raw: str | None, *, recover_multipliers: bool = False
) -> BackfillDecision:
    """Decide the backfill for one quantity claim's ``value_norm``.

    ``recover_multipliers`` (residual (b)) is DEFAULT OFF, on measured evidence rather than
    caution. The first live dry run surfaced the counter-class: ``value_raw='33,75 млн. т'``
    with ``unit='Mt'`` and ``value_raw='98,00 млрд кВт·ч'`` with ``unit='TWh'`` already carry
    the multiplier in the unit — as an SI/industry PREFIX SYMBOL, which no scale-WORD check
    can see — so re-applying it is a 10⁶/10⁹ double-count in the wrong direction. The
    self-consistency guard below removes exactly that class (the extractor's own ``si`` agrees
    with ``mag × unit``, which is what a prefix-carrying unit looks like). OI-554 (ledger row
    21) closes the residual hole: the guard only fires while ``old_si`` agrees, so a FRESH
    mint whose extractor ``si`` disagrees slipped past it and was double-counted — recovery is
    now additionally gated on the unit being a listed PREFIX-FREE label, in BOTH lever states.

    **OI-338 (E-final §G.5): that guard is VACUOUS for a PREFIX-LESS unit**, and on the E-final
    corpus that was 453 of the 970 scalar candidates. ``si_recompute(26.9, USD)`` is 26.9
    whatever the claim means, so ``26,9 млрд долларов США`` reads "self-consistent" while being
    1e9 too small. The second reader is the extractor's own number, kept as ``si_extractor`` by
    write-norm-v1: a row whose ``si_extractor`` equals ``mag × factor`` and NOT the plain
    recompute is a candidate after all — but only for a unit in
    :data:`_PREFIX_FREE_UNIT_SYMBOLS` / :data:`_PREFIX_FREE_UNIT_WORDS`, because for ``Mt`` the
    two readings coincide and repairing would be the very double-count above. Anything unlisted
    is SKIPPED and its label listed on the census.

    **Every verdict names itself** (item (4), finding E-44): ``update:multiplier_recovered``
    when recovery applies one, and, when it does not, ``unchanged:multiplier_candidate`` (found,
    repairable, lever off), ``unchanged:multiplier_in_unit`` (the label may carry the factor),
    ``unchanged:multiplier_no_si_extractor`` (eligible label, nothing to discriminate with),
    ``unchanged:multiplier_extractor_agrees`` (the extractor read it the plain way) or
    ``unchanged:multiplier_extractor_unreadable`` (it read neither way — held, and its ``si`` is
    very likely still understated). None of them is folded into ``already_correct`` any more — that folding is why the §G.5 artefact
    showed a single 93,507-row line where four different verdicts had been taken.
    """
    if not isinstance(value_norm, dict):
        return BackfillDecision("abstain", "not_a_quantity_value_norm", None, None, None)

    old = value_norm.get("si")
    old_si = float(old) if _is_number(old) else None
    unit = value_norm.get("unit")

    # Refusal 4 (OI-147 / Fable F7). :meth:`BackfillDecision.apply` recomputes ``si`` from
    # ``mag`` and writes ONLY ``si``; on an interval-shaped ``value_norm`` that would leave
    # ``si_lo``/``si_hi`` stale beside it — an internally INCONSISTENT interval, which is worse
    # than no interval at all. There is also nothing to repair: an interval's ``si`` is already
    # ``si_recompute``d from the BOUND endpoint at renormalization time
    # (:func:`km.claims.value_shape.interval_value_norm`). So this module abstains, by name.
    if value_norm.get(SHAPE_KEY) == SHAPE_INTERVAL:
        return BackfillDecision("abstain", "interval_shape", old_si, None, None)

    if isinstance(unit, str) and _AMBIGUOUS_DENOM_RE.search(unicodedata.normalize("NFKC", unit)):
        return BackfillDecision("abstain", "ambiguous_denominator", old_si, None, None)

    raw_mag = value_norm.get("mag")
    if not _is_number(raw_mag):
        return BackfillDecision("abstain", "no_magnitude", old_si, None, None)
    plain_mag = float(raw_mag)
    mag, mag_reason = effective_magnitude(value_raw, raw_mag, unit)
    if mag is None:  # pragma: no cover - _is_number above already covers the abstention
        return BackfillDecision("abstain", mag_reason, old_si, None, None)

    if mag_reason == "multiplier_recovered":
        plain_rec = si_recompute(plain_mag, unit)
        self_consistent = (
            plain_rec is not None
            and old_si is not None
            and math.isclose(old_si, plain_rec.value, rel_tol=1e-6, abs_tol=0.0)
        )
        verdict = "multiplier_in_unit"
        if self_consistent and plain_rec is not None:
            # OI-338 item (1). The guard above is RIGHT for a prefix-bearing label and VACUOUS
            # for a prefix-less one, where `si_recompute(mag, unit)` is `mag` by definition. A
            # listed prefix-free label plus an extractor number that reads the scale word turns
            # the suppression back into a candidate; everything else keeps the suppression, by
            # a name that says which of the four things happened.
            hit = multiplier_candidate(value_raw, raw_mag, unit)
            if hit is not None:
                verdict = _prefix_less_verdict(value_norm, plain_mag, hit[0], unit, plain_rec.value)
            if verdict == "multiplier_candidate":
                self_consistent = False
        # OI-554 (ledger row 21, S117-Q017). Recovery must never fire on a unit the
        # classifier cannot verify as PREFIX-FREE. For ``Mt``/``TWh``/... the label's own
        # SI-prefix symbol is invisible to the scale-WORD check, so re-applying the word on
        # top of ``si_recompute``'s own prefix conversion double-counts by the factor (1e6
        # for Mt, 1e9 for TWh). The self-consistency guard above catches the class only
        # while ``old_si ≈ si_recompute(mag, unit)``; a fresh mint whose extractor ``si``
        # disagrees slips past it. The unit CLASS is the durable discriminator (OI-338 item
        # (1)): only a listed prefix-free label may be repaired, and everything else is held
        # as ``multiplier_in_unit`` in BOTH lever states.
        if multiplier_unit_class(unit) is None:
            mag, mag_reason = plain_mag, "multiplier_in_unit"
        elif self_consistent or not recover_multipliers:
            mag, mag_reason = (
                plain_mag,
                (verdict if self_consistent else "multiplier_candidate"),
            )

    rec = si_recompute(mag, unit)
    if rec is None:
        return BackfillDecision("abstain", "unresolvable_unit", old_si, None, None)

    if rec.dimension == _TIME_DIMENSION and looks_like_calendar_year(value_raw):
        return BackfillDecision("abstain", "calendar_year_not_duration", old_si, None, None)

    if old_si is not None and math.isclose(old_si, rec.value, rel_tol=_UNCHANGED_REL, abs_tol=0.0):
        # OI-338 item (4) / E-final finding E-44: a suppressed multiplier row is NOT part of the
        # agreeing majority, and folding it in (the pre-fix behaviour) is why the §G.5 census
        # showed one 93,507-row line where four distinct verdicts had been taken. Every
        # multiplier reason survives to the census; only a genuinely untouched row is
        # `already_correct`.
        reason = mag_reason if mag_reason in MULTIPLIER_REASONS else "already_correct"
        return BackfillDecision("unchanged", reason, old_si, rec.value, rec.dimension)

    reason = mag_reason if mag_reason != "unchanged" else "si_recomputed"
    return BackfillDecision("update", reason, old_si, rec.value, rec.dimension)


#: Reason string of the one abstention whose population feeds OI-157 residual (c).
UNRESOLVABLE_UNIT_REASON = "unresolvable_unit"


class BackfillCensus:
    """Pure tally of :func:`plan_backfill` decisions over a stream of claim rows.

    The dry-run tool used to keep only counts. That was enough for residuals (a) and (b) but
    threw away the one population residual (c) needs: **the unit LABELS ``si_recompute``
    abstains on** (4,695 of 63,605 quantity claims on the session-29 census). A same-scale
    alias row (OI-141's ``_UNIT_ALIASES`` / a ``si_units`` table row) may only ever be added
    for a label that is attested — never guessed (``si_units`` decision 1) — so the census
    keeps the label histogram, case-PRESERVED (``Gb`` and ``gb`` are different labels,
    OI-124), for the post-drain sitting to dispose of. Rows refused for any OTHER reason
    (calendar year, ambiguous denominator, interval, no magnitude) are not alias candidates
    and stay out of the histogram.

    ``record`` takes the row as a plain mapping (``value_norm``, ``value_raw``, ``language``,
    ``claim_id``) so it can be pinned without a database.
    """

    __slots__ = (
        "abstain_units",
        "by_action",
        "by_language_action",
        "by_reason",
        "examined",
        "examples",
        "max_examples",
        "multiplier_skipped_units",
    )

    def __init__(self, *, max_examples: int = 6) -> None:
        self.max_examples = max_examples
        self.examined = 0
        self.by_action: Counter[str] = Counter()
        self.by_reason: Counter[str] = Counter()
        self.by_language_action: Counter[str] = Counter()
        self.abstain_units: Counter[str] = Counter()
        #: OI-338 item (1): the labels of rows that carried a dropped scale word and were NOT
        #: repaired — the population an owner disposes of. Case-preserved like
        #: :attr:`abstain_units`, and for the same reason.
        self.multiplier_skipped_units: Counter[str] = Counter()
        self.examples: list[dict] = []

    def record(self, row: Mapping[str, object], decision: BackfillDecision) -> None:
        self.examined += 1
        self.by_action[decision.action] += 1
        self.by_reason[f"{decision.action}:{decision.reason}"] += 1
        self.by_language_action[f"{row.get('language')}:{decision.action}"] += 1
        value_norm = row.get("value_norm")
        unit = value_norm.get("unit") if isinstance(value_norm, dict) else None
        if decision.reason == UNRESOLVABLE_UNIT_REASON:
            self.abstain_units["<none>" if unit is None else str(unit)] += 1
        if decision.reason in MULTIPLIER_SKIP_REASONS:
            self.multiplier_skipped_units["<none>" if unit is None else str(unit)] += 1
        if decision.action == "update" and len(self.examples) < self.max_examples:
            claim_id = row.get("claim_id")
            self.examples.append(
                {
                    "claim_id": "" if claim_id is None else str(claim_id),
                    "value_raw": row.get("value_raw"),
                    "unit": unit,
                    "old_si": decision.old_si,
                    "new_si": decision.new_si,
                    "dimension": decision.dimension,
                    "reason": decision.reason,
                }
            )

    def summary(self, *, top_units: int = 40) -> dict:
        """JSON-shaped snapshot; ``abstain_units`` is the top-``top_units`` labels by count."""
        return {
            "examined": self.examined,
            "by_action": dict(self.by_action),
            "by_reason": dict(self.by_reason),
            "by_language_action": dict(self.by_language_action),
            "abstain_units": [[label, n] for label, n in self.abstain_units.most_common(top_units)],
            "abstain_units_distinct": len(self.abstain_units),
            "multiplier_skipped_units": [
                [label, n] for label, n in self.multiplier_skipped_units.most_common(top_units)
            ],
            "examples": list(self.examples),
        }
