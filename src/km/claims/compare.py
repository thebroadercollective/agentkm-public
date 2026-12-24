"""Contradiction primitives — scope compatibility, value comparison, impact, dedupe_key.

Pure functions consumed by the contradiction engine (Task 9). This module owns the
*true tolerance comparison* used for conflict detection — deliberately NOT the coarse
``norm_key`` buckets, which are a corroboration-clustering convenience that can split
boundary-adjacent values (addendum D-IMPL note under Fixed interfaces / M2). The
modality-pair classification itself is NOT re-implemented here: reuse
``km.claims.modality_matrix.classify_pair`` (addendum #6). These primitives supply the
``scope_compatible`` boolean and the value-conflict verdict that the engine feeds into it.

Pinned interfaces (Wave-4 plan, Fixed interfaces / Task 5):
- ``scope_compatibility`` — keywise Design §5.4 classes.
- ``values_conflict`` — per-value-type tolerance bands (rel/abs quantity, casefold enum/
  boolean/identifier, day-banded date; text -> semantic-advisory path).
- ``authority_weight`` = ``5 - tier`` (M19 pins §5.4's tier->weight function).
- ``impact`` = ``max(pole weight) * log(1 + entity_claim_count) * recency`` (M19); the
  ``recency = 1/(1 + age_days/365)`` factor is recorded as a D-IMPL (see docstring). ``age_days``
  is clamped to non-negative so future-dated (document-derived) assertions are treated as fresh
  rather than dividing by zero / inverting the ranking — recorded as part of the recency D-IMPL.
- ``dedupe_key`` — ``"c:"`` (structured, sorted cluster-id hexes) / ``"s:"`` (semantic
  advisory, sorted claim ids) per #3.
"""

from __future__ import annotations

import calendar
import json
import logging
import math
import re
from datetime import date
from typing import TypeGuard

from km.claims import jalali, value_canon
from km.claims.si_units import convertible_via, si_recompute
from km.claims.value_shape import is_interval, si_dimension, si_endpoints

logger = logging.getLogger(__name__)

# Default quantity tolerance when the attribute pins none (matches norm_key / attributes.tolerance).
_DEFAULT_QUANTITY_TOLERANCE: dict = {"rel": 0.05}
# Fallback date band when neither the attribute nor cfg pins one.
_FALLBACK_DATE_BAND_DAYS = 30


# OI-141: dimension-safe unit-string equivalence, consulted BEFORE the unit-mismatch
# conflict in ``values_conflict``. NEVER collapse across dimensions (OI-124): every table
# row maps spellings of the SAME unit; anything not in a table gets only the narrow
# spelling normalization — unknowns that still differ (including case-only differences,
# e.g. "Gb" vs "GB") keep the warn-and-conflict behavior. Benign case variants are
# suppressible only by ADDING a table row, never by a blanket casefold.
#
# Case-SENSITIVE pre-pass first: "B"/"Б" = byte but "b"/"б" = bit (SI and GOST 8.417
# conventions; live km holds 823 bit-family and 372 byte-family claims), so the
# information-size family must resolve BEFORE casefold destroys the distinction.
_UNIT_CASE_SENSITIVE = {
    "B": "byte",
    "Б": "byte",
    "b": "bit",
    "б": "bit",
}
# Narrow spelling normalization ONLY: superscripts + caret. Deliberately NO stripping of
# spaces/hyphens (would collapse "N-m"/"N m" into "nm" = nanometer) and NO blanket
# degree-sign removal (would send RU "°С" through the Cyrillic-с=seconds alias).
_UNIT_SPELLING = str.maketrans({"³": "3", "²": "2"})
_UNIT_ALIASES = {
    # information size, caseless spellings (the case-ambiguous single letters live in
    # _UNIT_CASE_SENSITIVE above; octet ≡ byte is dimension-safe)
    "byte": "byte",
    "bytes": "byte",
    "байт": "byte",
    "octet": "byte",
    "octets": "byte",
    "bit": "bit",
    "bits": "bit",
    "бит": "bit",
    # scores
    "point": "point",
    "points": "point",
    "pts": "point",
    "pt": "point",
    # compute rates
    "gflop": "gflop",
    "gflops": "gflop",
    "gigaflop": "gflop",
    "gigaflops": "gflop",
    # temperature spellings (bare "c" claimed by celsius on the measured corpus; the
    # coulomb collision needs equal magnitudes on one attribute — accepted, in the row)
    "c": "c",
    "degc": "c",
    "deg c": "c",
    "°c": "c",
    "°с": "c",
    "celsius": "c",
    "f": "f",
    "degf": "f",
    "deg f": "f",
    "°f": "f",
    "fahrenheit": "f",
    # density spellings
    "kg/m3": "kg/m3",
    "kg/m^3": "kg/m3",
    # time spellings
    "s": "s",
    "sec": "s",
    "secs": "s",
    "second": "s",
    "seconds": "s",
    "с": "s",
    "сек": "s",
    # RU mass-quantity family (live: млн т ×24, млн тонн ×22)
    "млн т": "million_tonne",
    "млн тонн": "million_tonne",
}


def _canonical_unit(unit: str | None) -> str | None:
    """Canonical spelling of a unit label — dimension-safe by construction (OI-141).

    Two labels that canonicalize equal denote the SAME unit at the SAME scale; labels that
    stay different keep the caller's warn-and-conflict behavior. Unknown labels pass through
    the narrow spelling normalization only (superscripts + caret), never a dimension guess.

    Casefolding is used ONLY as the table-lookup key: a table MISS returns the case-PRESERVED
    spelling. Casefolding a miss would create an implicit, non-table equivalence class — and
    live km holds case-only-differing labels that are NOT the same unit ("G" gigaflop-shorthand
    vs "g" grams, "T" tesla vs "t" tonne, "nM" nanomolar vs "nm" nanometre, "Gb" vs "GB"), so
    every collapse stays a deliberate table row (OI-124).
    """
    if unit is None:
        return None
    u = str(unit).strip()
    if u in _UNIT_CASE_SENSITIVE:
        return _UNIT_CASE_SENSITIVE[u]
    norm = u.translate(_UNIT_SPELLING).replace("^", "")
    return _UNIT_ALIASES.get(norm.casefold(), norm)


def _finite_number(value: object) -> TypeGuard[int | float]:
    """True for a real, finite numeric magnitude (``bool`` is an int subclass but not a value).

    Declared as a ``TypeGuard`` so the callers below can hand the (untyped, JSON-sourced)
    ``value_norm`` members straight to ``float()`` without re-asserting what this already proved.
    """
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _canon_value(value) -> str:
    """Canonical JSON of a single scope value — case-preserving, key-order independent."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


# --------------------------------------------------------------------- OI-142 scope-key vocab
#
# **Where this lives and where it must NOT live.** The G3 ``km.claims.scope_vote``
# canonicalizer decides claim IDENTITY and is FROZEN (the session-28/29 A/B campaign measures
# it). This table is COMPARE-TIME ONLY: it builds a throwaway renamed view of two scopes for
# the duration of one :func:`scope_compatibility` call. It never writes ``claims.scope``,
# never feeds ``norm_key``, and is reached only through an explicit keyword argument, so every
# existing caller — including ``eval/tools/scope_ab_score.py`` and ``oi144_ab_score.py``,
# which the live campaign runs — keeps its byte-identical pre-OI-142 verdict.
#
# **What it can and cannot change.** A disjoint-key pair is ``incomparable`` today and both
# ``incomparable`` and ``incompatible`` route to ``scope_mismatch`` downstream. So aliasing
# can only produce an OBSERVABLE change when the two aliased keys carry EQUAL values, turning
# a fragmented pair into a real value comparison — which is precisely the recall OI-142 is
# after (measured: 152 of 428 disjoint-key, only 10 with byte-identical ``value_norm``).
#
# **Curation rule: same SCOPING DIMENSION, same GRANULARITY.** Deliberately excluded, with
# the reason, because every one of them is tempting:
#   * ``date`` <-> ``year`` — the largest measured variant class (14 pairs) and a granularity
#     pair, not a synonym. A date value is never byte-equal to a year value, so the alias
#     could only ever yield ``incompatible`` (no observable change) while risking a genuine
#     granularity error. Pinned by ``test_no_alias_collapses_date_into_the_year_family``.
#   * ``location`` <-> ``region`` <-> ``country`` — same argument, spatial.
#   * ``time`` <-> ``period`` <-> ``duration`` — an instant is not an interval.
#   * ``context`` / ``scope`` / ``source`` / ``type`` — catch-all keys whose values are not
#     drawn from one vocabulary at all.
# There is NO generic depluralization: ``status`` -> ``statu`` and ``series`` -> ``serie``
# are the reason. Plurals are explicit rows.
SCOPE_KEY_ALIASES: dict[str, str] = {
    # recurring-event edition (measured: year<->season 8+7)
    "year": "year",
    "years": "year",
    "season": "year",
    "seasons": "year",
    "год": "year",
    "годы": "year",
    "сезон": "year",
    # event instance within an edition (measured: race<->round 5)
    "round": "round",
    "rounds": "round",
    "race": "round",
    "races": "round",
    "гонка": "round",
    "этап": "round",
    # crypto parameter size (measured: prime_size<->p 10+6)
    "prime_size": "prime_size",
    "prime_bits": "prime_size",
    "p": "prime_size",
    # plain plural variants observed in the live vocabulary
    "condition": "condition",
    "conditions": "condition",
    "event": "event",
    "events": "event",
    "dose": "dose",
    "doses": "dose",
    "step": "step",
    "steps": "step",
    "phase": "phase",
    "phases": "phase",
    "stage": "stage",
    "stages": "stage",
    "scenario": "scenario",
    "scenarios": "scenario",
    "team": "team",
    "teams": "team",
    "month": "month",
    "months": "month",
    "месяц": "month",
}

#: Canonical keys that NAME the occurrence of a recurring event. When either pole's scope
#: carries one of these, the §5.4 scope gate has already decided the pair and the OI-140
#: evidence-derived guard stands down (``date`` is included here even though it is not an
#: alias target — it is an occurrence key, it is just not a synonym of ``year``).
_OCCURRENCE_SCOPE_KEYS = frozenset({"year", "round", "date"})


def canonical_scope_key(key):
    """Canonical spelling of ONE scope key (OI-142). Non-strings pass through unchanged.

    Lookup is casefolded and whitespace-stripped; a table MISS returns the casefolded,
    stripped key (scope keys are machine-generated identifiers, not prose, so unlike the unit
    labels in :func:`_canonical_unit` there is no case-distinguished pair to protect).
    """
    if not isinstance(key, str):
        return key
    k = key.strip().casefold()
    return SCOPE_KEY_ALIASES.get(k, k)


def normalize_scope_keys(scope: dict | None) -> tuple[dict, bool]:
    """``(renamed scope, collided)`` — the compare-time normalized view of one scope.

    ``collided`` is True when two DISTINCT keys of this scope canonicalize together (e.g.
    ``{"race": 6, "round": 7}``). Renaming would have to drop one of the two values, so the
    RAW scope is returned instead and the caller falls back to unnormalized comparison. That
    is the conservative direction: a fabricated scope is worse than a missed normalization.
    """
    src = scope or {}
    if not src:
        return {}, False
    out: dict = {}
    for key, value in src.items():
        canon = canonical_scope_key(key)
        if canon in out:
            logger.debug("scope-key normalization collision on %r — comparing raw scopes", canon)
            return dict(src), True
        out[canon] = value
    return out, False


def scope_compatibility(
    scope_a: dict | None,
    scope_b: dict | None,
    *,
    normalize_keys: bool = False,
    canon_values: bool = False,
) -> str:
    """Classify two scopes keywise (Design §5.4).

    - shared key with differing values -> ``"incompatible"``;
    - both non-empty with no shared keys (disjoint) -> ``"incomparable"``;
    - equal, subset, or overlapping with every shared key equal -> ``"comparable"``
      (empty vs non-empty is the subset case).

    Values are compared by case-preserving canonical-JSON equality (nested dict key order
    is irrelevant; ``"A" != "a"``).

    ``normalize_keys`` (OI-142, default OFF) first renames both scopes' keys through
    :data:`SCOPE_KEY_ALIASES`. It is a keyword-only argument with a False default so that the
    positional two-argument call every existing caller makes is bit-for-bit the pre-OI-142
    function. The engine passes it from ``[contradiction] scope_key_normalization_enabled``.

    ``canon_values`` (OI-487 lane Q2, default OFF; the engine passes it from the km.toml-only
    ``[claims].value_canon_enabled``) compares an integral numeric string / integral float as the
    integer (``"2018" == 2018 == 2018.0``) and nothing else. COMPARE-TIME ONLY, like the key table.
    """
    a = scope_a or {}
    b = scope_b or {}
    if normalize_keys:
        norm_a, collided_a = normalize_scope_keys(a)
        norm_b, collided_b = normalize_scope_keys(b)
        if not (collided_a or collided_b):
            a, b = norm_a, norm_b
    shared = a.keys() & b.keys()
    for key in shared:
        va, vb = a[key], b[key]
        if canon_values:
            va, vb = value_canon.canon_scope_value(va), value_canon.canon_scope_value(vb)
        if _canon_value(va) != _canon_value(vb):
            return "incompatible"
    # all shared keys (if any) are equal here
    if not a or not b:
        return "comparable"  # empty vs non-empty -> subset
    if shared:
        return "comparable"  # overlap/subset with consistent shared dims
    return "incomparable"  # both non-empty, disjoint keys


# ------------------------------------------------------------ OI-140 recurring-event guard
#
# The class OI-140 names as its precondition: two claims on ONE (entity, attribute) whose
# scopes do not name the occurrence, but whose EVIDENCE names different editions of a
# recurring event ("2000 season: 3 wins" vs "2004 season: 5 wins"). Scopes compare
# ``comparable`` (both empty), values differ, a hard tension is minted — and it is an
# artifact of the corpus not scoping the claim, not a contradiction.
#
# Deliberately NARROWER than the resolver's OI-156 veto, because the two risks point opposite
# ways. There, an unguarded pair becomes a FALSE MERGE, so asymmetry (one side dated) vetoes.
# Here, an over-eager veto SUPPRESSES a contradiction, and the undated pole is very often the
# specification or the standard — exactly the pair a KM system must surface. So only
# ``year_mismatch`` (both poles dated, no year in common) vetoes.
#
# The regex is a deliberate COPY of ``km.claims.decide._YEAR_RE`` rather than an import:
# ``km.claims.decide`` pulls in ``km.claims.blocking`` -> ``km.ingest.embed``, and this module
# is a leaf imported by the live A/B scorers. ``test_compare_recurring_event.py`` pins the two
# to agree on a shared corpus so the copy cannot drift silently.
_YEAR_RE = re.compile(r"(?<!\d)(1[89]\d{2}|20\d{2})(?!\d)")


def _year_tokens(value: str | None) -> frozenset[str]:
    """Every 4-digit year token in ``value`` (mirror of ``km.claims.decide.year_tokens``)."""
    if not value:
        return frozenset()
    return frozenset(_YEAR_RE.findall(value))


def occurrence_year_tokens(quote: str | None, value_raw: str | None) -> frozenset[str]:
    """Years that mark the EDITION this claim belongs to, not the ones that ARE its value.

    Subtracting ``value_raw``'s own years is what keeps the guard clear of genuine date
    contradictions: for a date-valued claim ("held on 26 October 1997" / "held on 30 May
    2004") the year is the value, both sides reduce to the empty set, and nothing is vetoed.
    """
    return _year_tokens(quote) - _year_tokens(value_raw)


def recurring_event_veto(
    scope_a: dict | None,
    quote_a: str | None,
    value_raw_a: str | None,
    scope_b: dict | None,
    quote_b: str | None,
    value_raw_b: str | None,
) -> str | None:
    """``"year_mismatch"`` when this pole pair is a recurring-event artifact, else ``None``.

    Pure and symmetric. The engine consults it only when it is about to mint a structured
    tension, and only under ``[contradiction] recurring_event_veto_enabled``.
    """
    for scope in (scope_a, scope_b):
        for key in scope or {}:
            if canonical_scope_key(key) in _OCCURRENCE_SCOPE_KEYS:
                return None  # the §5.4 scope gate already owns this pair
    years_a = occurrence_year_tokens(quote_a, value_raw_a)
    years_b = occurrence_year_tokens(quote_b, value_raw_b)
    if years_a and years_b and years_a.isdisjoint(years_b):
        return "year_mismatch"
    return None


def _date_band_days(cfg) -> int:
    """Read ``contradiction.date_band_days`` from a Config or a plain toml-shaped dict."""
    toml = getattr(cfg, "toml", cfg)
    if isinstance(toml, dict):
        return toml.get("contradiction", {}).get("date_band_days", _FALLBACK_DATE_BAND_DAYS)
    return _FALLBACK_DATE_BAND_DAYS


def _as_date(value) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return None


_PARTIAL_DATE_RE = re.compile(r"(\d{4})(?:-(\d{2}))?")


def date_interval(value) -> tuple[date, date] | None:
    """The days a stored date value names, first and last: a full ISO date is one day, ``YYYY-MM`` its month, ``YYYY``
    its year; anything else ``None``. The extractor writes a partial norm where the text itself gives only a year or a
    year and a month (the failure-cause census T-0a, F-1), so the partial form is faithful and is READ here, never
    completed to a day."""
    full = _as_date(value)
    if full is not None:
        return full, full
    m = _PARTIAL_DATE_RE.fullmatch(value.strip()) if isinstance(value, str) else None
    if m is None:
        return None
    year, month = int(m.group(1)), int(m.group(2) or 0)
    if year < 1 or month > 12 or (m.group(2) is not None and month < 1):
        return None
    if not month:
        return date(year, 1, 1), date(year, 12, 31)
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def _partial_date_conflict(norm_a, norm_b, band: float) -> bool | None:
    """The verdict of a date pair with at least one PARTIAL side: the days between the two intervals against the
    band. Two intervals that overlap (one holds the other, or they are the same) are the same date at another
    precision: no conflict. ``None`` when either side is no date at all."""
    ia, ib = date_interval(norm_a), date_interval(norm_b)
    if ia is None or ib is None:
        return None
    gap = max((ib[0] - ia[1]).days, (ia[0] - ib[1]).days)
    return gap > max(0, band)


def date_comparison_value(value_raw: str | None, value_norm, *, language: str | None):
    """The value a DATE claim compares as (FA-27 wiring, lane H-VERSION; fa-pkg INDEX P6): the converter's ISO date
    for a Farsi Jalali ``value_raw`` (:func:`km.claims.jalali.comparison_iso`: ``fa`` claims only, a recognised Jalali
    shape only), else the claim's own ``value_norm`` unchanged. So a Farsi Jalali date contradicts on the converter's
    arithmetic, never on the model's calendar conversion; every other claim (any other language, or a fa value the
    recogniser refuses) is byte-identical to before."""
    iso = jalali.comparison_iso(value_raw, language=language)
    return value_norm if iso is None else iso


# ------------------------------------------------------------------- OI-147 interval compare
#
# A source RANGE has no representable ``value_norm`` shape under the deployed v1 extractor, so
# the model flattens it to a scalar with no rule to follow — the same range stored once as the
# span WIDTH and once as the BOUND, minting a durable HARD self-contradiction (OI-147). The
# store-side fix is :mod:`km.claims.value_shape`; THIS is the compare-layer half, and it is
# flag-gated exactly like the OI-20/OI-140/OI-142 levers because it CHANGES MINTED OUTPUT.
#
# Verdict table (design §3), owner-ruled 2026-08-25:
#   interval x interval, both endpoints equal within tol   -> agreement (False)
#   interval x interval, disjoint beyond tol               -> conflict  (True)
#   interval x interval, overlapping but not equal         -> ABSTAIN   (None)  [§3.1]
#     (strict containment is an overlap, and abstains too)
#   interval x scalar,   scalar inside [lo-tol, hi+tol]    -> agreement (False)
#   interval x scalar,   scalar outside                    -> conflict  (True)
#   either side's dimension unresolvable / dimensions differ -> unchanged from the scalar path
#
# **Tolerance applies PER ENDPOINT. The interval's WIDTH never enters a tolerance computation**
# — banding on a width is the same category error this row exists to remove.


def interval_compare_enabled(cfg) -> bool:
    """``[contradiction] interval_compare_enabled`` — OI-147, DEFAULT OFF.

    The default lives here rather than in ``km.toml`` so the flag is inert everywhere until the
    owner seeds it after the measured offline effect review (D-IMPL-191), mirroring
    ``contradict._bounds_envelope_derivation_enabled``. ``cfg`` may be a ``Config`` or a plain
    toml-shaped dict; anything else (including ``None``) reads as OFF.
    """
    toml = getattr(cfg, "toml", cfg)
    if isinstance(toml, dict):
        return bool(toml.get("contradiction", {}).get("interval_compare_enabled", False))
    return False


#: Private alias kept for symmetry with the other flag readers in this module.
_interval_compare_enabled = interval_compare_enabled


def _tol(x: float, y: float, tolerance: dict) -> float:
    """The existing band, per endpoint: ``abs`` if the attribute pins one, else
    ``rel * max(|x|,|y|)`` with ``rel`` defaulting to 0.05."""
    if "abs" in tolerance:
        return float(tolerance["abs"])
    rel = tolerance.get("rel", _DEFAULT_QUANTITY_TOLERANCE["rel"])
    return float(rel) * max(abs(x), abs(y))


def _interval_si(norm: dict, *, extended: bool = False) -> tuple[tuple[float, float], str] | None:
    """``((si_lo, si_hi), dimension)`` recomputed from ``(endpoint, unit)``, or ``None``."""
    endpoints = si_endpoints(norm, extended=extended)
    if endpoints is None:
        return None
    dim = si_dimension(norm, extended=extended)
    if dim is None:  # pragma: no cover - si_endpoints already resolved the same unit
        return None
    return endpoints, dim


def _scalar_si(norm: dict, *, extended: bool = False) -> tuple[float, str] | None:
    """``(si, dimension)`` recomputed from ``(mag, unit)``, or ``None`` to abstain."""
    rec = si_recompute(norm.get("mag"), norm.get("unit"), extended=extended)
    return None if rec is None else (rec.value, rec.dimension)


#: The temperature dimensions (the SI table's "opaque" family, factor 1, never multiplied).
_TEMPERATURE_DIMS = frozenset({"degC", "degF", "K"})


def _to_kelvin(v: float, dim: str, *, delta: bool) -> float:
    if dim == "K":
        return v
    if dim == "degC":
        return v if delta else v + 273.15
    return v * 5.0 / 9.0 if delta else (v - 32.0) * 5.0 / 9.0 + 273.15  # degF


def _from_kelvin(k: float, dim: str, *, delta: bool) -> float:
    if dim == "K":
        return k
    if dim == "degC":
        return k if delta else k - 273.15
    return k * 9.0 / 5.0 if delta else (k - 273.15) * 9.0 / 5.0 + 32.0  # degF


def _band_conflict(x: float, y: float, tolerance: dict) -> bool:
    """The ordinary quantity band: attribute ``abs``, else attribute/default ``rel``."""
    if "abs" in tolerance:
        return abs(x - y) > float(tolerance["abs"])
    rel = float(tolerance.get("rel", _DEFAULT_QUANTITY_TOLERANCE["rel"]))
    return abs(x - y) > rel * max(abs(x), abs(y))


def _temperature_verdict(
    va: float, da: str, vb: float, db: str, tolerance: dict, cfg, report
) -> bool | None:
    """R-108-15 / R-108-25 / plan §4c (a'): a temperature pair under quantity-compare v2.

    A label cannot say whether "10 °C" is a temperature or a DIFFERENCE, so for a CROSS-SCALE pair
    both readings are judged — ABSOLUTE (affine) and DELTA (scale only). Both agree -> agreement;
    both conflict -> contradiction; they DISAGREE -> no verdict, counted
    ``quantity_temperature_ambiguous`` (never "agree": 0 °C vs 0 K is not an agreement). A
    SAME-scale pair has no scale ambiguity (one label, one reading) and is judged on its absolute
    reading only.

    The band is ``[claims].quantity_temperature_band``:
      * ``kelvin_rel`` (the landed default; owner ruling R-108-25 "Kelvin 1% for ALL temps") — both
        values in KELVIN, relative band ``[claims].quantity_temperature_kelvin_rel`` (0.01), for
        EVERY temperature pair, same-scale included; spelling- and pole-order-independent;
      * ``pole_scale_rel`` — the pair's ordinary band in a fixed-precedence scale (°C > K > °F);
      * ``absolute`` — ``[claims].quantity_temperature_abs_band`` degrees of that scale.
    """
    form, abs_band, kelvin_rel = value_canon.temperature_band(cfg)
    same_scale = da == db
    # fixed precedence, so the verdict never depends on which pole is `a` (branch review M-2)
    target = next(d for d in ("degC", "K", "degF") if d in (da, db))
    readings = []
    for delta in (False,) if same_scale else (False, True):
        if form == "kelvin_rel":
            x, y = _to_kelvin(va, da, delta=delta), _to_kelvin(vb, db, delta=delta)
            readings.append(abs(x - y) > kelvin_rel * max(abs(x), abs(y)))
            continue
        x = _from_kelvin(_to_kelvin(va, da, delta=delta), target, delta=delta)
        y = _from_kelvin(_to_kelvin(vb, db, delta=delta), target, delta=delta)
        if form == "absolute":
            readings.append(abs(x - y) > abs_band)
        else:
            readings.append(_band_conflict(x, y, tolerance))
    if same_scale:
        if report is not None:
            report["quantity_temperature_same_scale"] += 1
        return readings[0]
    if readings[0] != readings[1]:
        if report is not None:
            report["quantity_temperature_ambiguous"] += 1
        return None
    if report is not None:
        report["quantity_converted_temperature"] += 1
    return readings[0]


def _mismatch_verdict(
    va: float, da: str, vb: float, db: str, tolerance: dict, cfg, *, v2: bool, report
) -> bool | None:
    """Verdict for a pair whose recomputed DIMENSIONS differ.

    Default (quantity-compare v2 OFF): a conflict — the OI-124 pin, byte for byte. Under
    ``[claims].quantity_compare_v2`` (owner ruling R-108-15): a DIRECTLY CONVERTIBLE pair (a
    closed alias, ``si_units.CONVERTIBLE_ALIASES``: Hz <-> 1/s, W <-> J/s, Pa <-> N/m2; or two
    temperature scales) is normalised and compared on the ordinary band; anything else is "not
    comparable" (None). A None writes NO row anywhere (the semantic producer is text-only), so
    every outcome here is counted in ``report`` (persisted in the ``contradict.run`` ref).
    """
    if not v2:
        return True
    if da in _TEMPERATURE_DIMS and db in _TEMPERATURE_DIMS:
        return _temperature_verdict(va, da, vb, db, tolerance, cfg, report)
    alias = convertible_via(da, db)
    if alias is not None:
        if report is not None:
            report[f"quantity_converted_{alias}"] += 1
        return _band_conflict(va, vb, tolerance)
    if report is not None:
        report["quantity_dimension_abstain"] += 1
    return None


def interval_verdict(
    norm_a, norm_b, tolerance: dict, *, v2: bool = False, report=None
) -> tuple[bool, bool | None]:
    """``(applicable, verdict)`` for a pair where at least one side is interval-shaped.

    ``applicable`` is False when NEITHER side carries ``shape == "interval"`` — the caller then
    falls through to the byte-identical pre-OI-147 scalar path. Pure and symmetric.

    ``v2`` (quantity-compare v2, default OFF): the extended SI rows, and on a dimension mismatch a
    convertible ALIAS pair is compared as one dimension while every other mismatch (temperature
    intervals included — no both-readings rule is defined for an interval) is "not comparable".
    """
    ia, ib = is_interval(norm_a), is_interval(norm_b)
    if not ia and not ib:
        return False, None
    if not isinstance(norm_a, dict) or not isinstance(norm_b, dict):  # pragma: no cover
        return True, None

    if ia and ib:
        ra, rb = _interval_si(norm_a, extended=v2), _interval_si(norm_b, extended=v2)
        if ra is None or rb is None:
            return True, None  # abstain -> semantic-advisory, never a manufactured conflict
        (lo_a, hi_a), dim_a = ra
        (lo_b, hi_b), dim_b = rb
        if dim_a != dim_b:
            logger.warning(
                "quantity SI-dimension mismatch in interval conflict check: %s vs %s",
                dim_a,
                dim_b,
            )
            if not v2:
                return True, True
            alias = convertible_via(dim_a, dim_b)
            if alias is None:
                if report is not None:
                    report["quantity_dimension_abstain"] += 1
                return True, None
            if report is not None:
                report[f"quantity_converted_{alias}"] += 1
        if abs(lo_a - lo_b) <= _tol(lo_a, lo_b, tolerance) and abs(hi_a - hi_b) <= _tol(
            hi_a, hi_b, tolerance
        ):
            return True, False  # agreement — they corroborate
        if hi_a < lo_b - _tol(hi_a, lo_b, tolerance) or hi_b < lo_a - _tol(hi_b, lo_a, tolerance):
            return True, True  # disjoint beyond tolerance
        logger.debug(
            "OI-147: overlapping-but-unequal intervals [%s,%s] vs [%s,%s] -> abstain (§3.1)",
            lo_a,
            hi_a,
            lo_b,
            hi_b,
        )
        return True, None  # overlapping but not equal (incl. strict containment)

    iv, sc = (norm_a, norm_b) if ia else (norm_b, norm_a)
    ri, rs = _interval_si(iv, extended=v2), _scalar_si(sc, extended=v2)
    if ri is None or rs is None:
        return True, None
    (lo, hi), dim_i = ri
    value, dim_s = rs
    if dim_i != dim_s:
        logger.warning(
            "quantity SI-dimension mismatch in interval conflict check: %s vs %s", dim_i, dim_s
        )
        if not v2:
            return True, True
        alias = convertible_via(dim_i, dim_s)
        if alias is None:
            if report is not None:
                report["quantity_dimension_abstain"] += 1
            return True, None
        if report is not None:
            report[f"quantity_converted_{alias}"] += 1
    inside = (value >= lo - _tol(lo, value, tolerance)) and (
        value <= hi + _tol(hi, value, tolerance)
    )
    return True, not inside


def values_conflict(
    value_type: str,
    norm_a,
    norm_b,
    tolerance: dict | None,
    cfg,
    *,
    report=None,
    partial_dates: bool = False,
) -> bool | None:
    """True/False iff the two normalized values conflict; None when not comparable here.

    None means "no structured verdict on this path" — text-valued claims (and any side with
    a missing/None ``value_norm``) route to the semantic-advisory path (Task 9), never to a
    structured tension. Uses true tolerance bands, NOT ``norm_key`` buckets.

    ⚠ For a STRUCTURED type, None writes no row at all (the semantic producer takes text claims
    only), which is why OI-487 lane Q2's new abstains are counted in ``report`` (a
    ``collections.Counter``; the contradict stage persists it). Two km.toml-only levers, both
    default OFF (``km.claims.value_canon``): ``[claims].value_canon_enabled`` compares identifiers
    by their standard and booleans over the closed token set; ``[claims].quantity_compare_v2``
    adds the measured SI rows and resolves a unit-KIND mismatch by owner ruling R-108-15 (convert
    what is directly convertible, else "not comparable" — see :func:`_mismatch_verdict`).

    ``partial_dates`` (K3 lane L5; keyword-only, DEFAULT OFF, passed only by the conflict plane while its acts are
    on): a date pair with a ``YYYY`` or ``YYYY-MM`` side is compared as intervals (:func:`date_interval`) instead of
    getting no verdict. Off, or with two full dates, every verdict is the one it was.
    """
    if value_type == "text":
        return None
    if norm_a is None or norm_b is None:
        return None
    tolerance = tolerance or {}

    if value_type == "quantity":
        if not isinstance(norm_a, dict) or not isinstance(norm_b, dict):
            return None
        v2 = value_canon.quantity_compare_v2_enabled(cfg)
        # OI-147, flag-gated (DEFAULT OFF). Runs BEFORE the scalar path so an interval pair is
        # never banded on a flattened BOUND; with the flag off, or with no interval on either
        # side, this is a no-op and everything below is byte-identical to pre-OI-147.
        if _interval_compare_enabled(cfg):
            applicable, verdict = interval_verdict(norm_a, norm_b, tolerance, v2=v2, report=report)
            if applicable:
                return verdict
        si_a = norm_a.get("si")
        si_b = norm_b.get("si")
        if si_a is None or si_b is None:
            return None
        # Non-numeric si (e.g. the model emits {"si": "100"}) is the same cannot-compare-
        # structurally case as a missing si — route to the semantic-advisory path, never crash
        # the contradict stage. bool is an int subclass but is not a meaningful quantity.
        if isinstance(si_a, bool) or isinstance(si_b, bool):
            return None
        if not isinstance(si_a, int | float) or not isinstance(si_b, int | float):
            return None
        # OI-157 / OI-146 (owner-ratified 2026-08-01): the model-emitted ``si`` is NOT trusted
        # and the canonical-unit-LABEL shortcut is GONE. Both poles are recomputed from
        # ``(mag, unit)`` by the deterministic table in ``km.claims.si_units``; comparability is
        # decided on the recomputed DIMENSION, never on a spelling.
        #   * both sides resolve, dimensions equal  -> compare recomputed values (tolerance
        #     machinery unchanged);
        #   * both sides resolve, dimensions differ -> conflict, preserving OI-124's pin that
        #     "si 7 mg/m3 vs si 7 kg must STAY a conflict";
        #   * either side unresolvable              -> ABSTAIN (None) -> semantic-advisory path,
        #     never a manufactured conflict — EXCEPT when both labels canonicalize to the same
        #     spelling (OI-141's remaining job), in which case the same label implies the same
        #     scale and the magnitudes are directly comparable.
        unit_a = norm_a.get("unit")
        unit_b = norm_b.get("unit")
        canon_a = _canonical_unit(unit_a)
        canon_b = _canonical_unit(unit_b)
        if v2 and isinstance(canon_a, str) and isinstance(canon_b, str):
            # v2: "third_places" and "third places" are one label (no plural folding).
            canon_a, canon_b = canon_a.replace("_", " "), canon_b.replace("_", " ")
        mag_a = norm_a.get("mag")
        mag_b = norm_b.get("mag")
        rec_a = si_recompute(mag_a, unit_a, extended=v2)
        rec_b = si_recompute(mag_b, unit_b, extended=v2)
        if rec_a is not None and rec_b is not None:
            if rec_a.dimension != rec_b.dimension:
                logger.warning(
                    "quantity SI-unit mismatch in conflict check: %r vs %r (dimensions %s vs %s)",
                    unit_a,
                    unit_b,
                    rec_a.dimension,
                    rec_b.dimension,
                )
                return _mismatch_verdict(
                    rec_a.value,
                    rec_a.dimension,
                    rec_b.value,
                    rec_b.dimension,
                    tolerance,
                    cfg,
                    v2=v2,
                    report=report,
                )
            if v2 and rec_a.dimension in _TEMPERATURE_DIMS:
                # R-108-25: under v2 a SAME-scale temperature pair is judged by the temperature
                # rule too (Kelvin, 1 %), not the ordinary 5 % band in its own scale.
                return _temperature_verdict(
                    rec_a.value,
                    rec_a.dimension,
                    rec_b.value,
                    rec_b.dimension,
                    tolerance,
                    cfg,
                    report,
                )
            val_a, val_b = rec_a.value, rec_b.value
        elif canon_a == canon_b and _finite_number(mag_a) and _finite_number(mag_b):
            # Same label, unknown to the table: same scale by construction, compare magnitudes.
            val_a, val_b = float(mag_a), float(mag_b)
        elif (
            canon_a == canon_b
            and not _finite_number(mag_a)
            and not _finite_number(mag_b)
            and _finite_number(si_a)
            and _finite_number(si_b)
        ):
            # Legacy shape: a value_norm carrying si but no mag (≈2% of live quantity claims).
            # Nothing better exists to compare, and an IDENTICAL canonical unit label means the
            # two si are on the same scale whatever that scale is — so the pre-OI-157 behaviour
            # is retained here and ONLY here. It can never rescue a cross-label pair, and a
            # one-sided missing mag abstains rather than mixing a mag against an si.
            val_a, val_b = float(si_a), float(si_b)
        else:
            logger.debug(
                "quantity si_recompute abstained (unit %r / %r) — routing to semantic-advisory",
                unit_a,
                unit_b,
            )
            return None
        diff = abs(val_a - val_b)
        if "abs" in tolerance:
            conflict = diff > tolerance["abs"]
        else:
            rel = tolerance.get("rel", _DEFAULT_QUANTITY_TOLERANCE["rel"])
            conflict = diff > rel * max(abs(val_a), abs(val_b))
        if conflict and canon_a != canon_b:
            # A value conflict between differently-spelled units stays visible (OI-124).
            logger.warning("quantity SI-unit mismatch in conflict check: %r vs %r", unit_a, unit_b)
        elif not conflict and unit_a != unit_b:
            # A would-be conflict suppressed by aliasing stays observable, not silent.
            logger.debug(
                "quantity unit alias suppressed a would-be conflict: %r vs %r -> %r",
                unit_a,
                unit_b,
                canon_a,
            )
        return conflict

    if value_type in ("identifier", "boolean") and value_canon.value_canon_enabled(cfg):
        if value_type == "identifier":
            ca, cb = value_canon.canon_identifier(norm_a), value_canon.canon_identifier(norm_b)
            if ca == cb and str(norm_a).casefold() != str(norm_b).casefold():
                if report is not None:
                    report["identifier_dissolved"] += 1
            return ca != cb
        ta, tb = value_canon.canon_boolean_token(norm_a), value_canon.canon_boolean_token(norm_b)
        if ta is None or tb is None:
            if report is not None:
                report["boolean_nontoken_abstain"] += 1
            return None
        return ta != tb

    if value_type in ("enum", "boolean", "identifier"):
        return str(norm_a).casefold() != str(norm_b).casefold()

    if value_type == "date":
        da = _as_date(norm_a)
        db = _as_date(norm_b)
        if da is None or db is None:
            if not partial_dates:
                return None
            return _partial_date_conflict(
                norm_a, norm_b, tolerance.get("days", _date_band_days(cfg))
            )
        band = tolerance.get("days", _date_band_days(cfg))
        return abs((da - db).days) > band

    # Unknown value type -> no structured comparison path.
    return None


def authority_weight(tier: int) -> int:
    """§5.4 tier -> weight, pinned by M19: ``weight = 5 - tier``."""
    return 5 - tier


def impact(pole_weights: list[int], entity_claim_count: int, newest_asserted: date | None) -> float:
    """Tension impact (Design §5.4 + M19).

    ``impact = max(pole authority weight) * log(1 + entity_claim_count) * recency`` where
    ``recency = 1.0 / (1.0 + age_days / 365.0)`` and ``age_days`` is the days from the newest
    pole claim's assertion date to today (recency formula recorded as a D-IMPL). A missing
    assertion date (None) yields ``recency = 1.0`` (treated as no aging). Empty ``pole_weights``
    -> impact 0.
    """
    if not pole_weights:
        return 0.0
    if newest_asserted is None:
        recency = 1.0
    else:
        # Clamp to non-negative: future-dated assertions (planned/effective dates, projection
        # claims) are document-derived and realistic; a future date would drive the recency
        # denominator to 0 (ZeroDivisionError at exactly +365 days) or negative (silently
        # inverting the tension ranking). Treating future-dated claims as fresh (recency 1.0)
        # is the only monotone-consistent reading of the pinned formula (recency D-IMPL).
        age_days = max(0, (date.today() - newest_asserted).days)
        recency = 1.0 / (1.0 + age_days / 365.0)
    return max(pole_weights) * math.log(1 + entity_claim_count) * recency


def dedupe_key(structured: bool, pole_ids: list[str]) -> str:
    """Tension identity key (#3).

    Structured tensions key on their poles' cluster ids (``"c:"`` prefix); semantic-advisory
    tensions key on their poles' claim ids (``"s:"`` prefix). Callers pass the already-stringified
    ids (cluster_id.hex / claim_id); this sorts them so the key is order-independent.
    """
    prefix = "c:" if structured else "s:"
    return prefix + ",".join(sorted(pole_ids))
