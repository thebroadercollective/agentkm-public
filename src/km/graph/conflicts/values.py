"""Values as the conflict plane reads them (DESIGN-KG 1.8.1 C-PREC; 1.8.3 S-b): whether two unequal values are ONE value
at two precisions, and where a value stands in a text. Pure, deterministic, no I/O.

C-PREC IS A ROUNDING RULE, NOT A BAND. Today's 5 % tolerance hides real conflicts (KG-REQ P-7: 4 of 11 synthetic
genuine pairs), so while the plane's acts are on it compares exactly and this module says which unequal pairs are the
same value: the finer one, written with the coarser one's decimals, IS the coarser one. The rule never reaches past the
old band: a pair more than ``MAX_REL`` apart is left to the verifier."""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterator
from typing import Any, Protocol

from km.claims.compare import date_interval
from km.claims.si_units import si_recompute
from km.claims.value_shape import is_interval

__all__ = [
    "MAX_REL",
    "find_value",
    "norm_text",
    "numbers",
    "point_key",
    "same_at_other_precision",
    "stated_decimals",
    "value_extents",
]

#: The old tolerance band. C-PREC sets nothing aside that today's engine would not have hidden.
MAX_REL = 0.05
#: Two computed magnitudes this close are one number (a unit conversion's float noise).
EXACT_REL = 1e-9

#: A number as written: digits with inner group or decimal marks. It never starts or ends inside a longer number or a
#: word (``10`` is not found in ``100``, ``1.10``, ``A10`` or the range ``5-10``).
_NUMBER = re.compile(r"(?<![\w.,])(?<!\w[-−–])[-+−]?\d(?:[\d.,   ']*\d)?(?![\w]|[.,]\d)")
_GROUPED_COMMA = re.compile(r"\d{1,3}(?:,\d{3})+")
_GROUPED_DOT = re.compile(r"\d{1,3}(?:\.\d{3}){2,}")
#: A unit that goes on is another unit: "40 bar/min" does not state 40 bar.
_GOES_ON = re.compile(r"\w|[/·⋅*^]\s*\w")
_SPACES = re.compile(r"[\s  ']+")

#: "about": the only case in which trailing zeros of a whole number are read as rounding (1500 beside 1487).
_APPROX = re.compile(
    r"(?:~|≈|\babout\b|\bapprox|\baround\b|\broughly\b|\bcirca\b|\bca\.|\bnearly\b|\bоколо\b|\bпримерно\b|"
    r"\bприблизительно\b|\bпорядка\b|\balrededor\b|\baproximadamente\b|\bunos\b|\bcerca de\b|\betwa\b|\brund\b|"
    r"\bungefähr\b|\benviron\b)",
    re.IGNORECASE,
)


def norm_text(s: str | None) -> str:
    """NFKC, casefolded, every run of whitespace one space (all Unicode spaces and C1 NEL among them)."""
    return " ".join(unicodedata.normalize("NFKC", s or "").casefold().split())


def _parse(token: str) -> tuple[float, int] | None:
    """``(value, decimals)`` of one written number; ``None`` when its marks are ambiguous or wrong."""
    t = _SPACES.sub("", token).replace("−", "-").lstrip("+")
    body = t.lstrip("-")
    if "," in body and "." in body:
        dec = max(body.rfind(","), body.rfind("."))
        whole, frac = re.sub(r"[.,]", "", body[:dec]), body[dec + 1 :]
        if not whole.isdigit() or not frac.isdigit():
            return None
    elif "," in body:
        if _GROUPED_COMMA.fullmatch(body):
            whole, frac = body.replace(",", ""), ""
        else:
            whole, _, frac = body.partition(",")
    elif _GROUPED_DOT.fullmatch(body):
        whole, frac = body.replace(".", ""), ""
    else:
        whole, _, frac = body.partition(".")
    if not whole.isdigit() or (frac and not frac.isdigit()):
        return None
    value = float(f"{whole}.{frac or '0'}")
    return (-value if t.startswith("-") else value), len(frac)


def numbers(text: str) -> Iterator[tuple[float, int, int, int]]:
    """Every number of ``text``: ``(value, decimals, start, end)``."""
    for m in _NUMBER.finditer(text):
        got = _parse(m.group(0))
        if got is not None:
            yield got[0], got[1], m.start(), m.end()


def stated_decimals(value_raw: str | None, value: float) -> int | None:
    """How many decimals ``value`` is WRITTEN with in ``value_raw``; ``None`` when it is not there."""
    for v, dec, _s, _e in numbers(value_raw or ""):
        if abs(v - value) <= EXACT_REL * max(1.0, abs(value)):
            return dec
    return None


def _mag(norm: Any) -> float | None:
    m = norm.get("mag") if isinstance(norm, dict) else None
    if isinstance(m, bool) or not isinstance(m, int | float) or not math.isfinite(m):
        return None
    return float(m)


def point_key(norm: Any) -> str | None:
    """D-IMPL-440: exact sub-pole inside one coarse quantity cluster, never a store key.

    Collapse converted equivalents, not rounded neighbours (rounding is pairwise, not
    transitive). Recompute as in _scales; never use a model's bare SI as a magnitude.
    """
    mag = _mag(norm)
    if mag is None or is_interval(norm):
        return None
    unit = str(norm.get("unit") or "")  # a bare count has none, as _scales reads it
    si = si_recompute(mag, unit, extended=True)
    scale, value = (
        ("unit:" + norm_text(unit), mag) if si is None else ("si:" + si.dimension, si.value)
    )
    if not math.isfinite(value):
        return None
    return f"{scale}:{value or 0:.15g}"


def _scales(norm_a: dict, norm_b: dict) -> tuple[float, float, float, float] | None:
    """``(a, b, b in a's unit, a in b's unit)`` of two quantities on one scale, else ``None``."""
    ma, mb = _mag(norm_a), _mag(norm_b)
    if ma is None or mb is None:
        return None
    ua, ub = norm_text(str(norm_a.get("unit") or "")), norm_text(str(norm_b.get("unit") or ""))
    if ua == ub:
        return ma, mb, mb, ma
    ra = si_recompute(norm_a.get("mag"), norm_a.get("unit"), extended=True)
    rb = si_recompute(norm_b.get("mag"), norm_b.get("unit"), extended=True)
    if ra is None or rb is None or ra.dimension != rb.dimension or not ma or not mb:
        return None
    fa, fb = ra.value / ma, rb.value / mb
    if not fa or not fb:
        return None
    return ma, mb, rb.value / fa, ra.value / fb


def _rounds_to(fine: float, coarse: float, decimals: int) -> bool:
    half = 0.5 * 10.0**-decimals
    return abs(fine - coarse) <= half * (1 + EXACT_REL)


def same_at_other_precision(
    value_type: str,
    norm_a: Any,
    norm_b: Any,
    raw_a: str | None,
    raw_b: str | None,
    quote_a: str | None = None,
    quote_b: str | None = None,
) -> bool:
    """C-PREC: True iff two UNEQUAL values are one value written at two precisions (either order)."""
    if value_type == "date":
        ia, ib = date_interval(norm_a), date_interval(norm_b)
        if ia is None or ib is None or ia == ib:
            return False
        return (ia[0] <= ib[0] and ib[1] <= ia[1]) or (ib[0] <= ia[0] and ia[1] <= ib[1])
    if value_type != "quantity" or not isinstance(norm_a, dict) or not isinstance(norm_b, dict):
        return False
    if is_interval(norm_a) or is_interval(norm_b):
        return False
    got = _scales(norm_a, norm_b)
    if got is None:
        return False
    a, b, b_in_a, a_in_b = got
    if abs(a - b_in_a) > MAX_REL * max(abs(a), abs(b_in_a)):
        return False
    da, db = stated_decimals(raw_a, a), stated_decimals(raw_b, b)
    # the coarser side is the one written with the larger last place, on ONE scale
    sides = []
    if da is not None:
        sides.append((10.0**-da, b_in_a, a, da, f"{raw_a} {quote_a or ''}"))
    if db is not None:
        step_in_a = 10.0**-db * (abs(b_in_a / b) if b else 1.0)
        sides.append((step_in_a, a_in_b, b, db, f"{raw_b} {quote_b or ''}"))
    if len(sides) != 2:
        return False
    coarse = max(sides, key=lambda s: s[0])
    if sides[0][0] == sides[1][0]:
        coarse = (
            None  # written alike: rounding cannot explain the difference, but "about" may (below)
        )
    if coarse is not None and _rounds_to(coarse[1], coarse[2], coarse[3]):
        return True
    for _step, fine, value, dec, words in sides:
        whole = str(int(abs(value))) if dec == 0 else ""
        zeros = len(whole) - len(whole.rstrip("0"))
        if zeros and value and _APPROX.search(words) and _rounds_to(fine, value, -zeros):
            return True
    return False


def _token_spans(text: str, needle: str) -> list[tuple[int, int]]:
    """Where ``needle`` stands in ``text`` as whole words (both already normalised)."""
    if not needle:
        return []
    # words that open with a digit are never the tail of a longer number, of a range or of a negative one
    left = r"(?<![\w.,\-−–])" if needle[0].isdigit() else r"(?<!\w)"
    pat = left + re.escape(needle) + rf"(?!{_GOES_ON.pattern}|[.,]\d)"
    return [m.span() for m in re.finditer(pat, text)]


def find_value(
    text: str, *, value_type: str, value_norm: Any, value_raw: str | None
) -> list[tuple[int, int]]:
    """THE VALUE NORMALISER'S MATCH (1.8.3 S-b): every place of ``text`` (normalised by :func:`norm_text` by the
    caller) that states this value. A quantity: its raw words, or its exact magnitude followed by its own unit's words.
    Anything else: its raw words or its normalised value, as whole words. A date: its raw words only (a date in a text
    is compared by the date parser, never by string)."""
    hits = set(_token_spans(text, norm_text(value_raw)))
    if value_type == "quantity":
        mag = _mag(value_norm)
        unit = norm_text(str(value_norm.get("unit") or "")) if isinstance(value_norm, dict) else ""
        units = {u for u in (unit, _raw_unit(value_raw)) if u}
        if mag is not None:
            for v, _dec, s, e in numbers(text):
                if abs(v - mag) > EXACT_REL * max(1.0, abs(mag)):
                    continue
                rest = text[e:].lstrip()
                if not units or any(
                    rest.startswith(u) and not _GOES_ON.match(rest[len(u) :]) for u in units
                ):
                    hits.add((s, e))
        # a raw value that is a bare number never matches another unit's number
        if units:
            hits = {h for h in hits if _unit_ok(text, h, units)}
    elif value_type != "date" and isinstance(value_norm, str):
        hits |= set(_token_spans(text, norm_text(value_norm)))
    return sorted(hits)


def _unit_ok(text: str, span: tuple[int, int], units: set[str]) -> bool:
    inside, rest = text[span[0] : span[1]], text[span[1] :].lstrip()
    if any(_token_spans(inside, u) or inside.endswith(u) for u in units):
        return True
    return any(rest.startswith(u) and not _GOES_ON.match(rest[len(u) :]) for u in units)


class _Valued(Protocol):
    @property
    def value_type(self) -> str: ...
    @property
    def value_norm(self) -> Any: ...
    @property
    def value_raw(self) -> str: ...


def value_extents(text: str, side: _Valued) -> list[tuple[int, int]]:
    """:func:`find_value`'s places, each WITH its unit and without overlaps: what stands right beside the value begins
    where the value ends."""
    units: set[str] = set()
    if side.value_type == "quantity" and isinstance(side.value_norm, dict):
        units = {norm_text(str(side.value_norm.get("unit") or "")), _raw_unit(side.value_raw)} - {
            ""
        }
    out: list[tuple[int, int]] = []
    for a, b in find_value(
        text, value_type=side.value_type, value_norm=side.value_norm, value_raw=side.value_raw
    ):
        gap = len(text[b:]) - len(text[b:].lstrip())
        for u in sorted(units, key=len, reverse=True):
            if text.startswith(u, b + gap) and not _GOES_ON.match(text[b + gap + len(u) :]):
                b += gap + len(u)
                break
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(b, out[-1][1]))
        else:
            out.append((a, b))
    return out


def _raw_unit(value_raw: str | None) -> str:
    raw = norm_text(value_raw)
    for _v, _d, _s, e in numbers(raw):
        return raw[e:].strip()
    return ""
