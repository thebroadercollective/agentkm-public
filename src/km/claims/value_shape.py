"""OI-147 — interval-native ``value_norm`` for range-valued quantities.

**The defect.** ``value_norm`` for ``value_type='quantity'`` has exactly one shape —
``{mag, unit, si}`` — so a source RANGE has no representable form. The extractor flattens it
to a scalar with no rule to follow: the same source range ``-36.00 … +36.00`` was stored once
as the span WIDTH (``si 72``) and once as the BOUND (``si 36.0``), and the two poles then mint
a durable HARD self-contradiction (OI-147; tension ``9525363a``, impact 7.43). A durable
tension can only ever be dismissed, never deleted (M30), so the class re-mints forever.

**The shape** (design §2, owner-binding direction of 2026-08-16 recorded with R17)::

    { "shape": "interval",              # discriminator; absent/"point" == today's shape
      "unit": "deg",                    # display unit, unchanged semantics
      "lo": -36.0, "hi": 36.0,          # endpoints in DISPLAY units
      "si_lo": -36.0, "si_hi": 36.0,    # endpoints via si_recompute (NOT the si/mag ratio)
      "mag": 36.0, "si": 36.0,          # FORCED SCALAR = the BOUND
      "value_shape_prior": {...},       # the scalar this replaced (reversibility)
      "value_shape_source": "renorm_v1" }

**The forced scalar is the BOUND** (§2.2; owner-CONFIRMED 2026-08-25, session 54): the endpoint
of greatest ABSOLUTE magnitude, ties to ``hi``. A deterministic function of ``(lo, hi)`` — which
is exactly what removes the non-determinism. ``mag``/``si`` stay present so every existing
consumer (``identity._quantity_value_part``, ``compare.values_conflict``,
``si_backfill.plan_backfill``) keeps working unchanged and now deterministically, and a reader
that ignores ``shape`` degrades to a BOUND comparison, never to a WIDTH one.

**Why not ``{min,max}``** (§2.3): those keys already mean the allowed band a PRINCIPLE states
about OTHER claims (``bounds.py``, ``contradict._principle_envelope``). An interval-valued
quantity is the claim's OWN value. Overloading them would make "the spec's range is −36…+36"
indistinguishable from "the spec forbids values outside −36…+36". A claim may carry both.

**SI endpoints come from :func:`km.claims.si_units.si_recompute`, never from
``derive_envelope``'s ``si/mag`` ratio frame** (Fable F5). That ratio abstains outright on a
sign-flipping affine claim (``bounds.py`` refusal 4 — e.g. ``mag=-40`` with a Kelvin ``si``)
and silently mis-scales the rest, which would drop or corrupt the whole °C population;
``−40 … +85 °C`` is among the commonest range forms in the corpus. ``si_recompute`` is already
the compare layer's trusted source (OI-157/OI-146).

**OI-299 (owner ruling 2026-09-08, option (a)) — a scale word that TRAILS the range applies to
BOTH endpoints.** ``"2,1—2,3 тыс. долларов/кВт"`` is ``2100 … 2300``, not ``2.1 … 2.3``. The
rule lives in :func:`parse_display_range` and reads the token after the range's LAST number,
through ``si_backfill``'s reader and ``si_units``' vocabulary — one list for both paths. Two
consequences to state rather than discover:

* **It is unconditional** — unlike A14/B-ii there is no lever — and it changes the
  ``recompute_value`` identity key of every range claim carrying a trailing scale token. So the
  ``norm_key`` STORED on such rows in the current ``km`` corpus is stale against what
  ``cluster._repair_attribute`` / ``cluster._repair_orphans`` / ``merge._reattach_and_recompute``
  re-derive today. Acceptable because that corpus is reset next; it is recorded in
  CURRENT-STATE and the OI close rather than left for a reader to find.
* **The tie-break takes the extractor's ``mag`` placement as the authority on where the scale
  went**, so a row whose ``mag`` and label DISAGREE by the factor is minted in ``mag``'s sense:
  ``"2,1—2,3 тыс. долларов/кВт"`` with ``unit="kUSD/kW"`` and ``mag=2200`` mints ``2100…2300``
  at a kilo-dollar label — 10³ HIGH, where suppression would have been right by accident. The
  single-value path reads that same row the same way, so the two paths agree; the row's ``mag``
  and ``si`` were already wrong by the extractor's hand. Zero such rows on the frozen set.
* **Re-running ``km claims renormalize-intervals`` does NOT repair the rows already minted low.**
  ``plan_renorm`` skips ``already_shaped`` and :func:`interval_value_norm` returns ``None`` on a
  row that already carries ``shape``, so a pre-fix mint keeps its 10³-low ``si_lo``/``si_hi``/
  ``si`` forever. Corrected numbers reach the store only through the write-time path on freshly
  resolved claims (after the worker restart), or through the reset and re-ingest.

**This module is pure.** No DB, no config, no model. It decides or it abstains, and it
inherits every one of ``bounds.py``'s seven refusals verbatim: abstention leaves the claim
exactly as it is today.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from typing import TypeGuard

from km.claims.bounds import _NUMBER_RE, _RANGE_RES, _bounds_in_display_units
from km.claims.si_units import label_prefix_carries_factor, si_recompute

__all__ = [
    "SHAPE_INTERVAL",
    "SHAPE_KEY",
    "SHAPE_POINT",
    "VALUE_SHAPE_PRIOR_KEY",
    "VALUE_SHAPE_SOURCE_KEY",
    "VALUE_SHAPE_SOURCE_VALUE",
    "bound_scalar",
    "display_endpoints",
    "interval_value_norm",
    "is_interval",
    "looks_like_range",
    "parse_display_range",
    "UNAPPLIED_REASONS",
    "scale_was_applied",
    "si_endpoints",
    "unapplied_scale",
]

#: The discriminator. Absent — or ``"point"`` — is today's scalar shape, byte-for-byte.
SHAPE_KEY = "shape"
SHAPE_INTERVAL = "interval"
SHAPE_POINT = "point"

#: Provenance stamp (precedent: ``bounds.BOUNDS_SOURCE_KEY``, ``si_backfill.SI_SOURCE_KEY``) so
#: a reader can tell a derived interval from an extractor-native one without an audit table.
VALUE_SHAPE_SOURCE_KEY = "value_shape_source"
VALUE_SHAPE_SOURCE_VALUE = "renorm_v1"

#: The scalar the forced BOUND replaced, kept on the row so the rewrite is reversible without
#: the ledger file. Deliberately NOT ``si_extractor`` — that key is ``si_backfill``'s and means
#: something narrower ("the extractor's ``si``, recomputed in place").
VALUE_SHAPE_PRIOR_KEY = "value_shape_prior"

#: The 1:1 character folds ``bounds._normalize`` applies BEFORE casefolding. Applied alone they
#: preserve offsets into the original string, which is what lets :func:`parse_display_range`
#: slice a VERBATIM unit token out (identity F1: casefolding conflates ``mW``/``MW``).
_CHAR_FOLDS = {"−": "-", " ": " ", " ": " ", " ": " "}


#: Unicode categories a residue may consist of and still BE a unit: currency signs (``Sc`` —
#: ``$``, ``₽``) and the percent family (``Po`` covers ``%``/``‰``/``‱``, which si_units resolves
#: as a real dimensionless unit). Everything else letter-less is punctuation.
_UNIT_SIGN_CATEGORIES = frozenset({"Sc"})
_UNIT_SIGN_CHARS = frozenset("%‰‱")

#: A run of word characters (no digits, no separators) — the shape a scale word takes.
_WORD_RUN_RE = re.compile(r"[^\W\d_]+", re.UNICODE)


def _fold_chars(text: str) -> str:
    for src, dst in _CHAR_FOLDS.items():
        text = text.replace(src, dst)
    return text


def _is_number(value: object) -> TypeGuard[int | float]:
    """Finite, real, and not a ``bool`` (``True`` is an ``int`` and is never a magnitude)."""
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


# --------------------------------------------------------------------------- the BOUND rule


def bound_scalar(lo: float | None, hi: float | None) -> float | None:
    """The forced scalar for an interval: the endpoint of greatest ABSOLUTE magnitude, ties
    to ``hi`` (§2.2, owner-confirmed). One-sided ranges carry the stated bound.

    Deterministic in ``(lo, hi)`` — that determinism IS the OI-147 fix. It is never the width:
    ``bound_scalar(-36, 36) == 36``, not ``72``.
    """
    if not _is_number(lo) and not _is_number(hi):
        return None
    if not _is_number(lo):
        return float(hi)  # type: ignore[arg-type]
    if not _is_number(hi):
        return float(lo)
    return float(lo) if abs(float(lo)) > abs(float(hi)) else float(hi)


# --------------------------------------------------------------------------- range detection


def looks_like_range(value_raw: str | None) -> bool:
    """True iff ``value_raw`` matches one of ``bounds._RANGE_RES`` — the PAIRED range patterns
    (never a bare connective: a bare ``" to "`` would read "not to exceed 5 Gbps at 10 °C" as a
    5..10 range). This is the §4.1 candidate set, and nothing else.
    """
    if not value_raw or not isinstance(value_raw, str):
        return False
    text = _fold_chars(value_raw).casefold()
    return any(p.search(text) for p in _RANGE_RES)


@dataclass(frozen=True, slots=True)
class _RangeScale:
    """The scale word that TRAILS a range, and what was done about it (OI-299)."""

    factor: float
    token: str
    #: ``applied`` · ``unit_word`` · ``unit_prefix_carries`` · ``unit_prefix_ambiguous`` ·
    #: ``endpoint_conflict``.
    reason: str

    @property
    def applied(self) -> bool:
        return self.reason == "applied"


def _scale_word(text: str | None) -> tuple[float, str] | None:
    """The first scale word in ``text``, through ``si_backfill``'s reader and vocabulary.

    Imported lazily because ``si_backfill`` imports THIS module. One vocabulary, one
    word-boundary rule, one short-form exclusion ("k"/"mn" are excluded as bare words: they
    collide with real unit spellings far more often than they mean a multiplier).
    """
    from km.claims.si_backfill import scale_word_in

    return scale_word_in(text)


def _within(value: object, lo: float, hi: float) -> bool:
    """``lo <= value <= hi`` with the usual relative tolerance at both ends."""
    if not _is_number(value):
        return False
    v = float(value)
    low, high = (lo, hi) if lo <= hi else (hi, lo)
    if v < low and not math.isclose(v, low, rel_tol=1e-9, abs_tol=0.0):
        return False
    return v <= high or math.isclose(v, high, rel_tol=1e-9, abs_tol=0.0)


def _trailing_scale(
    value_raw: str, matches: list, unit: object, mag: object, lo: float, hi: float
) -> _RangeScale | None:
    """The scale token that follows the range's LAST number, and whether it may be applied.

    The rule is ASYMMETRIC on purpose (OI-299). Not consuming a scale word leaves the
    pre-existing defect — the endpoints are low by that factor, exactly as they are today.
    Consuming one the LABEL already accounts for would make a currently-correct row high by
    that factor: a new corruption written by the fix. So the scale is applied only where the
    label cannot be shown to account for it, and the residue is enumerable through
    :func:`unapplied_scale`.

    Three carriers, in order of how much they settle:

    * a scale WORD in the label ("thousand USD/kW") — ``si_recompute`` applies it there, so
      applying it here too is a double count. ``si_backfill``'s own guard, verbatim.
    * a leading SI PREFIX in the label ("kUSD/kW") — which a label alone cannot tell from the
      unit's own kilo ("kW"). The row is not only a label, so the tie-break is the extractor's
      ``mag``: inside ``[lo·f, hi·f]`` the extractor put the scale on the NUMBER and the label
      is scale-free (apply); inside ``[lo, hi]`` it read the label as carrying the scale
      (suppress); neither, both (overlapping ranges) or no usable ``mag`` is doubt (suppress).

      ⚠ **Same evidence as ``effective_magnitude``, OPPOSITE reading** (Fable round 2, N1). The
      single-value path reads ``mag`` inside ``[lo, hi]`` as "the extractor DROPPED the scale
      word" and marks a multiplier candidate; here it is read as "the LABEL carries the scale"
      and the value is left alone. The evidence genuinely cannot separate ``kUSD/kW, mag 2.2``
      (label carries it — the value is right) from ``kW, mag 2.5`` (word dropped — the value is
      10³ low), and the readings differ because the consequences do: a range has NO repair path
      (``plan_backfill`` refuses every interval shape), so suppressing preserves a
      currently-correct row instead of writing a new 10³ error. **Both non-applied prefix
      verdicts are therefore MARKED** — ``unit_prefix_carries`` as well as
      ``unit_prefix_ambiguous`` — so the class the single-value path enumerates is enumerable
      here too, under its own census key, instead of being a silent unmarked mint.
    * nothing — apply.
    """
    remainder = value_raw[matches[-1].end() :].strip()
    head = remainder.split()[0] if remainder else ""
    hit = _scale_word(head)
    if hit is None:
        return None
    factor, token = hit
    # "from 2 thousand to 3 million": two different scales, no rule that reads them. Applying
    # the trailing one to both endpoints would fabricate the low one.
    interior = _scale_word(value_raw[matches[0].end() : matches[-1].start()])
    if interior is not None and interior[0] != factor:
        return _RangeScale(factor, token, "endpoint_conflict")
    if _scale_word(unit if isinstance(unit, str) else None) is not None:
        return _RangeScale(factor, token, "unit_word")
    if label_prefix_carries_factor(unit, factor):
        on_the_number = _within(mag, lo * factor, hi * factor)
        on_the_label = _within(mag, lo, hi)
        if on_the_number and not on_the_label:
            return _RangeScale(factor, token, "applied")
        if on_the_label and not on_the_number:
            return _RangeScale(factor, token, "unit_prefix_carries")
        return _RangeScale(factor, token, "unit_prefix_ambiguous")
    return _RangeScale(factor, token, "applied")


def _consume_scale_token(head: str, token: str) -> str | None:
    """What remains of the head token once its leading scale word is consumed, or ``None``.

    ``"тыс.долларов"`` -> ``"долларов"``; ``"тыс."`` -> ``None`` (the unit is the NEXT token).
    Glueing is real in the corpus and dropping the whole token silently emptied ``unit_token``
    on rows that state their unit perfectly well.

    A residue with no letter, digit, currency sign or percent-family sign is punctuation, not a
    unit (Fable round 2, N3 + round 3, NEW-1): ``"(thousand)"`` -> ``None`` (the unit is the
    next token, not ``")"``), while ``"$"``, ``"%"``, ``"‰"`` and ``"руб."`` are kept — a bare
    ``%`` IS the unit of "2–3 тыс.%" and dropping it loses the only unit the row states.
    """
    m = _WORD_RUN_RE.search(head)
    if m is None or m.group(0).casefold().rstrip(".") != token:  # pragma: no cover - by caller
        return None
    rest = head[m.end() :].lstrip(". ,;:)]}\u00a0\u202f\u2009")
    if not any(
        c.isalnum() or c in _UNIT_SIGN_CHARS or unicodedata.category(c) in _UNIT_SIGN_CATEGORIES
        for c in rest
    ):
        return None
    return rest


def _glued_endpoints(
    folded: str, matches: list
) -> tuple[tuple[float, str] | None, tuple[float, str] | None] | None:
    """The glued scale form (``si_backfill.glued_scale_at``) on the FIRST and LAST numeric
    literal, in TEXT order, or ``None`` when neither endpoint carries one (OI-317)."""
    from km.claims.si_backfill import glued_scale_at

    first = glued_scale_at(folded, matches[0].end())
    last = glued_scale_at(folded, matches[-1].end())
    if first is None and last is None:
        return None
    return first, last


def _first_token(text: str) -> str:
    parts = text.split()
    return parts[0] if parts else ""


def _close(value: object, target: float) -> bool:
    return _is_number(value) and math.isclose(float(value), target, rel_tol=1e-9, abs_tol=0.0)


def _apply_glued(
    folded: str,
    matches: list,
    glued: tuple[tuple[float, str] | None, tuple[float, str] | None],
    unit: object,
    mag: object,
    lo: float,
    hi: float,
) -> tuple[float, float, str, _RangeScale | None, tuple[str, ...]] | None:
    """OI-317: apply a glued scale to the TEXT-POSITION endpoint it abuts, or abstain.

    ``lo``/``hi`` arrive from ``bounds._bounds_in_display_units`` as ``(min, max)``, NOT text
    order — "18 Hz and about 1k Hz" arrives as ``(1, 18)`` — so the numbers are re-read in text
    order, scaled where glued, and re-sorted.

    * both endpoints glued: one factor scales both; two different factors abstain.
    * ONE endpoint glued: the other must RESTATE the same unit token, byte for byte ("18 Hz and
      22k Hz"). Otherwise the text cannot say whether "18–22k Hz" is 18k…22k or 18…22000, and a
      wrong interval is never acceptable — abstain. Deliberately byte-exact: "18 Hz, and 22k Hz"
      and "18 hz … 22k Hz" abstain too; and the restated token must contain a LETTER, so a
      sign-only unit ("between 18 % and 22k %") abstains.
    * the label guard is OI-299's (:func:`_trailing_scale`): a scale WORD in the label is never
      applied twice; a label whose SI prefix may carry the factor is settled by ``mag`` — per
      glued endpoint, on ITS OWN number ``v``: ``mag ≈ v·f`` applied, ``mag ≈ v`` the label
      carries it, otherwise ambiguous (OI-299's interval test cannot reach "carries" when only
      one endpoint scales: ``[lo, hi·f]`` contains ``[lo, hi]``). With both glued it is OI-299's
      interval test. Both non-applied prefix verdicts are MARKED via :func:`unapplied_scale`.
    """
    from km.claims.bounds import _scan_numbers

    if len(matches) != 2:
        return None
    values = _scan_numbers(folded)
    if values is None or len(values) != 2:
        return None
    g_first, g_last = glued
    m_first, m_last = matches
    after_last = folded[m_last.end() + (len(g_last[1]) if g_last else 0) :]
    unit_token = _first_token(after_last)
    tail = tuple(after_last.split()[1:])
    if g_first is not None and g_last is not None:
        if g_first[0] != g_last[0]:
            return None
    else:
        # one glued endpoint: the other must restate the unit the glued one is followed by
        if g_first is not None:
            glued_unit = _first_token(folded[m_first.end() + len(g_first[1]) : m_last.start()])
            other_unit = unit_token
        else:
            glued_unit = unit_token
            other_unit = _first_token(folded[m_first.end() : m_last.start()])
        if not glued_unit or glued_unit != other_unit or not any(c.isalpha() for c in glued_unit):
            return None
    g = g_last if g_last is not None else g_first
    assert g is not None
    factor, token = g
    f_first = g_first[0] if g_first is not None else 1.0
    f_last = g_last[0] if g_last is not None else 1.0
    a, b = values[0] * f_first, values[1] * f_last
    new_lo, new_hi = (a, b) if a <= b else (b, a)

    if _scale_word(unit if isinstance(unit, str) else None) is not None:
        reason = "unit_word"
    elif label_prefix_carries_factor(unit, factor):
        if g_first is not None and g_last is not None:
            on_the_number = _within(mag, lo * factor, hi * factor)
            on_the_label = _within(mag, lo, hi)
        else:
            v = values[0] if g_first is not None else values[1]
            on_the_number = _close(mag, v * factor)
            on_the_label = _close(mag, v)
        if on_the_number and not on_the_label:
            reason = "applied"
        elif on_the_label and not on_the_number:
            reason = "unit_prefix_carries"
        else:
            reason = "unit_prefix_ambiguous"
    else:
        reason = "applied"
    scale = _RangeScale(factor, token, reason)
    if not scale.applied:
        return lo, hi, unit_token, scale, tail
    return new_lo, new_hi, unit_token, scale, tail


def _parse_range(
    value_raw: str | None, unit: object, mag: object = None
) -> tuple[float, float, str, _RangeScale | None] | None:
    full = _parse_range_full(value_raw, unit, mag)
    return None if full is None else full[:4]


def _parse_range_full(
    value_raw: str | None, unit: object, mag: object = None
) -> tuple[float, float, str, _RangeScale | None, tuple[str, ...]] | None:
    """:func:`_parse_range` plus the whitespace tokens that FOLLOW the unit token (OI-1041)."""
    if not value_raw or not isinstance(value_raw, str):
        return None
    if not looks_like_range(value_raw):
        return None
    parsed = _bounds_in_display_units(value_raw, None)
    if parsed is None:
        return None
    lo, hi = parsed
    if not _is_number(lo) or not _is_number(hi):
        return None
    lo, hi = float(lo), float(hi)

    # Offset-preserving fold (no casefold) so the slices below are verbatim source text.
    folded = _fold_chars(value_raw)
    matches = list(_NUMBER_RE.finditer(folded))
    if not matches:  # pragma: no cover - _bounds_in_display_units already found two
        return None
    scale = _trailing_scale(value_raw, matches, unit, mag, lo, hi)
    if scale is not None and scale.reason == "endpoint_conflict":
        return None
    glued = _glued_endpoints(folded, matches)
    if glued is not None:
        # OI-317: a short scale form GLUED to an endpoint's digits ("22k Hz").
        if scale is None:
            return _apply_glued(folded, matches, glued, unit, mag, lo, hi)
        # Two carriers. The same scale as an APPLIED trailing word is one scale written twice
        # ("between 2k Hz and 3 thousand Hz"): OI-299's reading below applies it once to both
        # endpoints. Anything else — a different factor, a suppressed trailing word — abstains.
        if not scale.applied or any(g[0] != scale.factor for g in glued if g is not None):
            return None

    remainder = value_raw[matches[-1].end() :].strip()
    tokens = remainder.split()
    if scale is not None and scale.applied:
        lo, hi = lo * scale.factor, hi * scale.factor
        glued = _consume_scale_token(tokens[0], scale.token)
        # the scale token is consumed; the unit is what follows it, glued or spaced
        tokens = [glued, *tokens[1:]] if glued is not None else tokens[1:]
    unit_token = tokens[0] if tokens else ""
    return lo, hi, unit_token, scale, tuple(tokens[1:])


def parse_display_range_tail(
    value_raw: str | None,
) -> tuple[float, float, str, tuple[str, ...]] | None:
    """``(lo, hi, unit_token, tail)``: :func:`parse_display_range` on the raw text alone, plus ``tail``,
    the whitespace tokens that follow ``unit_token`` (OI-1041, lane s143-qkey). The first three members
    are exactly what ``parse_display_range(value_raw)`` returns; ``tail`` is empty when the unit token
    is the last token (or there is none). One reader: ``identity.recompute_value``, which keys a range
    whose unit token is not a clean unit on the rest of the text too."""
    full = _parse_range_full(value_raw, None, None)
    if full is None:
        return None
    return full[0], full[1], full[2], full[4]


def parse_display_range(
    value_raw: str | None, unit: object = None, mag: object = None
) -> tuple[float, float, str] | None:
    """``(lo, hi, unit_token)`` in DISPLAY units, or ``None`` to abstain.

    The endpoints come from ``bounds._bounds_in_display_units``, so all seven refusals are
    inherited verbatim (notably refusal 3, the RU-decimal/EN-thousands ``1,500`` ambiguity, and
    refusal 2, a range marker whose number count disagrees).

    **A scale word that TRAILS the range applies to BOTH endpoints** (OI-299, owner ruling
    2026-09-08, option (a)): ``"2,1—2,3 тыс. долларов/кВт"`` is ``2100 … 2300``, not
    ``2.1 … 2.3``, exactly as the single-value path reads ``"2,2 тыс. долларов/кВт"`` — same
    vocabulary, same reader (``si_backfill``'s), no second list. A scale token BETWEEN the
    endpoints ("from 2 thousand to 3 thousand") is the same token trailing the last number and
    is applied once; two DIFFERENT scales across the endpoints abstain. Only the FIRST token
    after the last number is read, so a scale word belonging to the unit or to the next clause
    is never consumed. ``unit_token`` is then what follows the scale word — the next token, or
    the rest of a glued one (``"тыс.долларов"`` -> ``"долларов"``).

    ``unit`` and ``mag`` — the claim's own ``value_norm`` members, when the caller has them —
    are read ONLY by the suppression guard in :func:`_trailing_scale`, never to compute a
    value. Callers that key on the raw text alone (``identity.recompute_value``) pass neither
    and read the text as written, which is what "the same text keys the same way" requires.

    ⚠ **Identity lever.** For a range claim carrying a trailing scale token this changes
    ``lo``/``hi``/``si_lo``/``si_hi``/``si`` and the ``recompute_value`` identity key, so those
    rows — 27 of the 233 interval mints on the frozen session-19 set, 18 of them in the
    position this rule reads — RE-KEY on a re-resolve. Nothing else moves: a range with no
    trailing scale token, and every non-range claim, is byte-identical. On a fresh mint nothing
    is re-keyed; the corpus is simply minted on the corrected endpoints from the start.

    ``unit_token`` is kept **verbatim** — ``identity._parse_quantity_raw``'s F1 rule, for the
    same reason: casefolding conflated ``10 mW``/``10 MW`` (1e9 apart) and ``10 Gb``/``10 GB``
    into one cluster, durably SUPPRESSING the tension between them. Empty string when nothing
    follows.
    """
    parsed = _parse_range(value_raw, unit, mag)
    if parsed is None:
        return None
    lo, hi, unit_token, _scale = parsed
    return lo, hi, unit_token


def scale_was_applied(value_raw: str | None, unit: object = None, mag: object = None) -> bool:
    """True iff :func:`parse_display_range` CONSUMED a trailing scale word on this row.

    Exists for one reader (``si_backfill.looks_like_calendar_year``): a year is never written
    "1.9–2.0 thousand", so a range that consumed a scale word can never be a calendar-year
    range — without this, ``"1.9–2.0 thousand hours"`` scales to ``1900…2000``, trips the
    four-digit-year test, and the write-time normaliser refuses a perfectly ordinary duration
    with a durable and false ``calendar_year_not_duration`` stamp (Fable round 1, M1).
    """
    parsed = _parse_range(value_raw, unit, mag)
    return parsed is not None and parsed[3] is not None and parsed[3].applied


#: The two verdicts :func:`unapplied_scale` reports: the trailing scale word was found on a
#: range and NOT applied, because the label's leading SI prefix might carry the factor —
#: ``unit_prefix_carries`` when the extractor's ``mag`` says it does, ``unit_prefix_ambiguous``
#: when nothing settles it. Neither is a "multiplier candidate": such a row MAY be right, and
#: no ruled instrument repairs an interval shape.
UNAPPLIED_REASONS = ("unit_prefix_carries", "unit_prefix_ambiguous")


def unapplied_scale(
    value_raw: str | None, unit: object, mag: object = None
) -> tuple[float, str, str] | None:
    """``(factor, token, reason)`` for a range whose trailing scale word was found and NOT
    applied because the LABEL may carry it as an SI prefix — otherwise ``None`` (OI-299).

    Both non-applied prefix verdicts report (Fable round 2, N1). A label carrying the scale as
    a WORD does not: there ``si_recompute`` demonstrably applies the factor at the label, so
    nothing was dropped and there is nothing to enumerate. Under a PREFIX the same cannot be
    demonstrated — ``kW`` is the unit's own kilo on one row and the dropped ``тыс.`` on the
    next, and the ``mag`` that decides between them is the extractor's own arithmetic, which
    A14 exists because it cannot be trusted. So the verdict decides the VALUE and the marker
    keeps the row findable either way, with ``reason`` saying which reading was taken.
    """
    parsed = _parse_range(value_raw, unit, mag)
    if parsed is None:
        return None
    scale = parsed[3]
    if scale is None or scale.reason not in UNAPPLIED_REASONS:
        return None
    return scale.factor, scale.token, scale.reason


# --------------------------------------------------------------------------- readers/guards


def is_interval(value_norm: object) -> TypeGuard[dict]:
    """True iff ``value_norm`` is an interval-shaped quantity WITH usable endpoints.

    A shape stamp carrying no numeric ``lo``/``hi`` is not an interval anything can compare —
    treating it as one would be exactly the fabricate-rather-than-abstain move this row exists
    to remove.
    """
    if not isinstance(value_norm, dict):
        return False
    if value_norm.get(SHAPE_KEY) != SHAPE_INTERVAL:
        return False
    return _is_number(value_norm.get("lo")) and _is_number(value_norm.get("hi"))


def display_endpoints(value_norm: object) -> tuple[float, float] | None:
    """``(lo, hi)`` in display units for an interval ``value_norm``, else ``None``."""
    if not is_interval(value_norm):
        return None
    lo, hi = float(value_norm["lo"]), float(value_norm["hi"])
    return (lo, hi) if lo <= hi else (hi, lo)


def si_endpoints(value_norm: object, *, extended: bool = False) -> tuple[float, float] | None:
    """``(si_lo, si_hi)`` RECOMPUTED from ``(endpoint, unit)``, or ``None`` to abstain.

    §3's dimension discipline in full: the stored ``si_lo``/``si_hi`` are **not trusted** (they
    are a convenience for readers that cannot recompute), exactly as ``values_conflict`` does
    not trust the stored ``si`` (OI-157). Either endpoint unresolvable — or the two endpoints
    resolving to DIFFERENT dimensions, which a hand-edited row could produce — abstains.
    """
    pair = display_endpoints(value_norm)
    if pair is None:
        return None
    assert isinstance(value_norm, dict)
    lo, hi = pair
    unit = value_norm.get("unit")
    rec_lo = si_recompute(lo, unit, extended=extended)
    rec_hi = si_recompute(hi, unit, extended=extended)
    if rec_lo is None or rec_hi is None:
        return None
    if rec_lo.dimension != rec_hi.dimension:  # pragma: no cover - same unit label both sides
        return None
    si_lo, si_hi = rec_lo.value, rec_hi.value
    if not math.isfinite(si_lo) or not math.isfinite(si_hi):  # pragma: no cover
        return None
    return (si_lo, si_hi) if si_lo <= si_hi else (si_hi, si_lo)


def si_dimension(value_norm: object, *, extended: bool = False) -> str | None:
    """The SI dimension both endpoints resolve to, or ``None``.

    ``extended`` (both functions): the quantity-compare-v2 SI rows — passed only by
    ``km.claims.compare`` under ``[claims].quantity_compare_v2``; default False is unchanged.
    """
    pair = display_endpoints(value_norm)
    if pair is None:
        return None
    assert isinstance(value_norm, dict)
    rec = si_recompute(pair[0], value_norm.get("unit"), extended=extended)
    return None if rec is None else rec.dimension


# --------------------------------------------------------------------------- the derivation


def interval_value_norm(value_raw: str | None, value_norm: object) -> dict | None:
    """The interval ``value_norm`` for a range-phrased quantity claim, or ``None`` to abstain.

    Model-free and deterministic, off ``value_raw`` (§4.1). Two things it will never do:

    * **rewrite an extractor-native envelope or interval** — a model that stated a
      ``{min,max}`` envelope, or an already-interval shape, owns it (``hybrid_value_norm``'s
      rule);
    * **manufacture an SI endpoint** — either endpoint unresolvable by ``si_recompute``
      abstains (F5), leaving the claim exactly as it is today.
    """
    if not isinstance(value_norm, dict):
        return None
    if "min" in value_norm or "max" in value_norm:
        return None
    if SHAPE_KEY in value_norm:
        return None

    unit = value_norm.get("unit")
    parsed = parse_display_range(value_raw, unit, value_norm.get("mag"))
    if parsed is None:
        return None
    lo, hi, _unit_token = parsed

    rec_lo = si_recompute(lo, unit)
    rec_hi = si_recompute(hi, unit)
    if rec_lo is None or rec_hi is None:
        return None  # F5: unresolvable unit -> abstain, never a ratio-frame guess
    if rec_lo.dimension != rec_hi.dimension:  # pragma: no cover - same label both sides
        return None
    si_lo, si_hi = rec_lo.value, rec_hi.value
    if not math.isfinite(si_lo) or not math.isfinite(si_hi):  # pragma: no cover
        return None
    if si_lo > si_hi:
        si_lo, si_hi = si_hi, si_lo

    mag = bound_scalar(lo, hi)
    if mag is None:  # pragma: no cover - both endpoints are numbers by construction
        return None
    rec_bound = si_recompute(mag, unit)
    if rec_bound is None:  # pragma: no cover - same unit as the endpoints above
        return None

    out = dict(value_norm)
    prior = {k: value_norm[k] for k in ("mag", "si") if k in value_norm}
    if prior and VALUE_SHAPE_PRIOR_KEY not in out:
        out[VALUE_SHAPE_PRIOR_KEY] = prior
    out[SHAPE_KEY] = SHAPE_INTERVAL
    out["lo"] = lo
    out["hi"] = hi
    out["si_lo"] = si_lo
    out["si_hi"] = si_hi
    out["mag"] = mag
    out["si"] = rec_bound.value
    out[VALUE_SHAPE_SOURCE_KEY] = VALUE_SHAPE_SOURCE_VALUE
    return out
