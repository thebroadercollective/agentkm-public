"""Deterministic value canonicalisers for COMPARISON (OI-487 lane Q2, W7).

One km.toml-only lever, code-default OFF (the dark-landing precedent of
``claims.write_time_si_normalize``, D-IMPL-256); owner ruling R-108-14 lands it OFF and switches
it on in the Wave 9 opening act together with Lane R's scope fix:

* ``[claims].value_canon_enabled`` (L1) — identifiers compared by their published standard
  (ISBN-10/13 with check-digit validation and the 10->13 map, ISSN with its mod-11 check
  digit, DOI case-insensitively), a MIXED value_type pair and a MIXED-polarity boolean pair
  get no structured verdict, a non-``true``/``false`` boolean token gets no verdict, and an
  integral numeric string in a scope compares equal to the integer. Identity (``norm_key``)
  moves ONLY for identifiers.
* ``[claims].quantity_compare_v2`` (L2, owner ruling R-108-15, switch timing as L1) — the measured
  SI rows, and a unit-KIND mismatch resolved by the owner's design: DIRECTLY CONVERTIBLE kinds
  (Hz <-> 1/s, W <-> J/s, Pa <-> N/m2, the temperature scales) are normalised and compared;
  genuinely non-convertible kinds (VA vs W, currencies, J vs N.m) are "not comparable", counted.
  Temperature (plan §4c (a')): both the absolute and the delta reading are judged; they must
  AGREE with each other, else no verdict (``quantity_temperature_ambiguous``). The band form is
  ``[claims].quantity_temperature_band`` = ``"kelvin_rel"`` (default, owner ruling R-108-25:
  every temperature pair, same-scale included, compared in Kelvin with the relative band
  ``[claims].quantity_temperature_kelvin_rel`` = 0.01) | ``"pole_scale_rel"`` | ``"absolute"``.

Why nothing here compares free text: every canonical form is derived by a published standard
(ISBN/ISSN/DOI) or a closed token set; the generic identifier arm is today's casefold plus a
whitespace strip. A shape match with a FAILED check digit is never "repaired" — it falls to the
generic arm.

Why a mixed-polarity boolean pair gets no verdict (plan r1 M-1, probe p13): the extractor writes
one boolean fact BOTH as ``false``/``negates`` == ``false``/``affirms`` AND as ``false``/``negates``
== ``true``/``affirms``; no polarity rule can decide such a pair, and any rule that reads
``negates`` one fixed way MINTS contradictions (p13: 39 wrong). Declining to judge can only turn
a conflict into no tension.

The lever is ``claims.``-prefixed so it is NOT admin-editable (an admin PUT plus a restart
must never re-key claims); readers accept a ``Config`` (``.toml``) or a toml-shaped dict.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

__all__ = [
    "CONFIG_KEYS",
    "VALUE_CANON_DEFAULT",
    "QUANTITY_V2_DEFAULT",
    "QUANTITY_V2_KEY",
    "TEMPERATURE_ABS_BAND_KEY",
    "TEMPERATURE_BAND_KEY",
    "TEMPERATURE_KELVIN_REL_KEY",
    "VALUE_CANON_KEY",
    "canon_boolean_token",
    "canon_identifier",
    "canon_scope_value",
    "identifier_kind",
    "new_report",
    "quantity_compare_v2_enabled",
    "temperature_band",
    "value_canon_enabled",
]

VALUE_CANON_KEY = "claims.value_canon_enabled"
QUANTITY_V2_KEY = "claims.quantity_compare_v2"
TEMPERATURE_BAND_KEY = "claims.quantity_temperature_band"
TEMPERATURE_ABS_BAND_KEY = "claims.quantity_temperature_abs_band"
TEMPERATURE_KELVIN_REL_KEY = "claims.quantity_temperature_kelvin_rel"
CONFIG_KEYS = (
    VALUE_CANON_KEY,
    QUANTITY_V2_KEY,
    TEMPERATURE_BAND_KEY,
    TEMPERATURE_ABS_BAND_KEY,
    TEMPERATURE_KELVIN_REL_KEY,
)
TEMPERATURE_BANDS = ("kelvin_rel", "pole_scale_rel", "absolute")
#: Owner ruling R-108-25: "Kelvin 1% for ALL temps" — the landed band form for the v2 switch's ON state.
TEMPERATURE_BAND_DEFAULT = "kelvin_rel"
TEMPERATURE_ABS_BAND_DEFAULT = 1.0
#: The owner's temperature convention (R-108-25); R-108-23 keeps 5 % for every OTHER quantity.
TEMPERATURE_KELVIN_REL_DEFAULT = 0.01

#: Code default: DARK. An identity lever that defaults ON would be enabled by an accident of
#: packaging (the write_norm precedent).
VALUE_CANON_DEFAULT: bool = False
QUANTITY_V2_DEFAULT: bool = False


def _lever(cfg: Any, dotted: str, default: bool) -> bool:
    """Read a ``claims.*`` lever from a Config (``.toml``) or a toml-shaped dict.

    A non-boolean value is REFUSED loudly (the ``[strata].t1_retire_on_silver`` precedent): a
    typo'd ``"false"`` string would otherwise read as True and silently re-key claims.
    """
    toml = getattr(cfg, "toml", cfg)
    if not isinstance(toml, dict):
        return default
    section, key = dotted.split(".", 1)
    node = toml.get(section)
    if not isinstance(node, dict) or key not in node:
        return default
    value = node[key]
    if not isinstance(value, bool):
        raise ValueError(f"[{section}].{key} must be a boolean, got {value!r}")
    return value


def value_canon_enabled(cfg: Any) -> bool:
    """``[claims].value_canon_enabled`` (L1), default OFF."""
    return _lever(cfg, VALUE_CANON_KEY, VALUE_CANON_DEFAULT)


def quantity_compare_v2_enabled(cfg: Any) -> bool:
    """``[claims].quantity_compare_v2`` (L2), default OFF."""
    return _lever(cfg, QUANTITY_V2_KEY, QUANTITY_V2_DEFAULT)


def _claims_section(cfg: Any) -> dict:
    toml = getattr(cfg, "toml", cfg)
    node = toml.get("claims") if isinstance(toml, dict) else None
    return node if isinstance(node, dict) else {}


def temperature_band(cfg: Any) -> tuple[str, float, float]:
    """``(form, absolute_band, kelvin_rel)`` for temperature pairs; an unknown form is REFUSED."""
    sec = _claims_section(cfg)
    form = sec.get("quantity_temperature_band", TEMPERATURE_BAND_DEFAULT)
    if form not in TEMPERATURE_BANDS:
        raise ValueError(
            f"[claims].quantity_temperature_band must be one of {TEMPERATURE_BANDS}, got {form!r}"
        )
    band = sec.get("quantity_temperature_abs_band", TEMPERATURE_ABS_BAND_DEFAULT)
    if isinstance(band, bool) or not isinstance(band, int | float) or band < 0:
        raise ValueError(
            f"[claims].quantity_temperature_abs_band must be a number >= 0, got {band!r}"
        )
    krel = sec.get("quantity_temperature_kelvin_rel", TEMPERATURE_KELVIN_REL_DEFAULT)
    if isinstance(krel, bool) or not isinstance(krel, int | float) or not 0 <= krel < 1:
        raise ValueError(
            f"[claims].quantity_temperature_kelvin_rel must be a number in [0, 1), got {krel!r}"
        )
    return form, float(band), float(krel)


# --------------------------------------------------------------------------- identifiers

_ISBN_SHAPE = re.compile(r"^(?:ISBN(?:-1[03])?[:\s]*)?[0-9][0-9\s-]{8,16}[0-9Xx]$", re.IGNORECASE)
_ISSN_SHAPE = re.compile(r"^(?:ISSN[:\s]*)?(\d{4})-?(\d{3}[\dXx])$", re.IGNORECASE)
_DOI_SHAPE = re.compile(
    r"^(?:doi:?\s*|https?://(?:dx\.)?doi\.org/)?(10\.\d{4,9}/\S+)$", re.IGNORECASE
)


def _isbn13_from(digits: str) -> str | None:
    """The ISBN-13 for a VALID ISBN-10 or ISBN-13 digit string, else None (never repaired)."""
    if len(digits) == 13 and digits.isdigit():
        if not digits.startswith(("978", "979")):
            return None  # an EAN/GTIN, not an ISBN (branch review n-2)
        s = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(digits[:12]))
        return digits if (10 - s % 10) % 10 == int(digits[12]) else None
    if len(digits) == 10 and digits[:9].isdigit() and (digits[9].isdigit() or digits[9] == "X"):
        s = sum(int(d) * (10 - i) for i, d in enumerate(digits[:9]))
        s += 10 if digits[9] == "X" else int(digits[9])
        if s % 11 != 0:
            return None
        core = "978" + digits[:9]
        s13 = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(core))
        return core + str((10 - s13 % 10) % 10)
    return None


def _issn_valid(eight: str) -> bool:
    s = sum(int(d) * w for d, w in zip(eight[:7], range(8, 1, -1), strict=True))
    check = (11 - s % 11) % 11
    return eight[7] == ("X" if check == 10 else str(check))


def identifier_kind(value: object) -> str:
    """``isbn`` | ``issn`` | ``doi`` | ``generic`` — the kind :func:`canon_identifier` applies."""
    return canon_identifier(value).split(":", 1)[0]


def canon_identifier(value: object) -> str:
    """Canonical comparison form of an identifier value, decided by its SHAPE.

    ``doi:<casefolded name>`` / ``issn:<8 chars>`` / ``isbn:<ISBN-13>`` when the shape matches AND
    the check digit validates; otherwise ``generic:<casefold, whitespace removed>`` — today's
    casefold comparison plus a whitespace strip. Never inferred from any label.
    """
    s = str(value).strip()
    m = _DOI_SHAPE.match(s)
    if m:
        return "doi:" + m.group(1).casefold()
    m = _ISSN_SHAPE.match(s)
    if m:
        eight = (m.group(1) + m.group(2)).upper()
        if _issn_valid(eight):
            return "issn:" + eight
    if _ISBN_SHAPE.match(s):
        digits = re.sub(r"[^0-9Xx]", "", re.sub(r"(?i)^ISBN(?:-1[03])?", "", s)).upper()
        i13 = _isbn13_from(digits)
        if i13 is not None:
            return "isbn:" + i13
    return "generic:" + re.sub(r"\s+", "", s).casefold()


# --------------------------------------------------------------------------- booleans


def canon_boolean_token(value: object) -> bool | None:
    """``True``/``False`` for the closed token set (JSON booleans and ``true``/``false`` in any
    case), ``None`` for anything else (``conditional``, ``''``, a date …) — no verdict."""
    if isinstance(value, bool):
        return value
    tok = str(value).strip().casefold() if value is not None else ""
    if tok == "true":
        return True
    if tok == "false":
        return False
    return None


# --------------------------------------------------------------------------- scope values

_INT_STR = re.compile(r"^-?\d+$")


def canon_scope_value(value: object) -> object:
    """An integral numeric string or an integral float compares as the integer; else unchanged."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and _INT_STR.match(value.strip()):
        return int(value.strip())
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def new_report() -> Counter:
    """The counter the contradict stage fills (``contradict.run`` ref key ``value_canon``)."""
    return Counter()
