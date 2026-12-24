"""Deterministic SI recomputation of a quantity's ``(mag, unit)`` — OI-157 / OI-146.

**Why this module exists.** ``value_norm.si`` is produced by the extractor LLM doing float
arithmetic in-token. The session-19 census (`eval/reports/session-19/oi157/res.json`, every
quantity claim on the smoke DB) measured **25.6% of RU quantity claims wrong** (EN 4.3%), 93%
of the errors by more than three orders of magnitude, concentrated in derived/rate units (mass
rate 97.9% wrong) and multiplier-word phrasings. There is no code-side SI normalizer anywhere
else in ``src/km`` — ``extract.py`` stores the model's ``value_norm`` verbatim. A prompt fix
cannot repair in-token arithmetic.

**Scope (owner-ratified 2026-08-01).** COMPARE TIME ONLY. This module is consumed by
``km.claims.compare.values_conflict``; it does not write, backfill or re-normalize anything.
No schema change, no store change, no re-extraction. The store-side backfill is post-run.

**Contract.** ``si_recompute(mag, unit)`` returns an :class:`SiValue` — a value expressed in the
canonical base unit of its dimension, plus a canonical ``dimension`` string — or ``None`` when
the unit label is not in the table (ABSTAIN; the caller must not manufacture a verdict from an
abstention).

**Design decisions worth knowing before you extend the table:**

1. *Case-SENSITIVE lookup* (OI-141/OI-124). ``b``/``B`` and ``б``/``Б`` are bit/byte; ``t`` is a
   tonne but ``T`` is not; ``nm``/``nM`` are different units; ``Mt`` is a megatonne and ``mt`` is
   nothing. Unattested case variants ABSTAIN — they are never guessed into an existing row.
2. *Never alias across scale.* ``t`` and ``Mt`` share a DIMENSION (``kg``) and differ by 10⁶ in
   VALUE. Dimension equality is the comparability test; the value carries the scale.
3. *Quasi-base dimensions.* ``J``, ``W``, ``V``, ``A``, ``VA``, ``Hz``, ``Pa``, ``N``, ``ohm``
   are treated as INDEPENDENT base symbols rather than decomposed into kg·m·s. Decomposing
   would silently equate N·m (torque) with J (energy) and ``1/s`` with ``Hz`` — a merge, and
   this codebase splits over merges (invariant 4). The cost is that ``GWh/a`` renders ``J/s``
   rather than ``W``; both were already conflicting label pairs before this change, so nothing
   regresses.
4. *Byte = 8 bit, one dimension.* ``126 octets`` and ``1008 bits`` are the same information
   content (two live smoke tensions asserted otherwise). ``8 b`` vs ``8 B`` still conflicts —
   on the VALUE (8 vs 64 bit), which is the honest reason.
5. *Counts are dimensionless.* ``laps``, ``points``, ``races``, ``count``, ``unitless``,
   ``ratio``, ``1``, ``""``/``None`` all render dimension ``"1"``. A count noun that is NOT in
   the table abstains rather than being assumed dimensionless.
6. *Temperature is not converted.* ``degC``/``degF``/``K`` are separate dimensions with factor
   1 — offset scales cannot be folded into a multiplicative table, and a delta-vs-absolute
   confusion would be worse than the conservative outcome this produces: a °C-vs-°F (or
   °C-vs-K) pair is a DIMENSION MISMATCH and therefore a CONFLICT, never a silent conversion
   and never an abstention.
7. *Gas-industry volume shorthands* (``Bcm``, ``Gm3``, ``Mm3``, ``Tcm`` …) use the industry
   multiplier reading (``Gm3`` = 10⁹ m³), NOT the SI reading of a prefixed metre cubed
   ((Gm)³ = 10²⁷ m³). They are explicit rows for exactly this reason.
8. *The year is the Julian year*, 31 557 600 s — the constant used by the session-19 census
   instrument that produced the ground truth this table is validated against.

⚠ **KNOWN LIMITATION — do NOT blind-reuse this table for the post-run store-side si backfill.**
The denominator-only alias ``г`` → ``год`` (see ``_DENOM_ALIAS``) makes a rate label like
``млн т/г`` read as "per year", which is right for the rate vocabulary this corpus uses, but it
also makes a genuine per-gram label such as ``мг/г`` read as "per year" — a 10⁻⁶-vs-10⁻¹¹ error
in the wrong direction. There are ZERO such rows in the live corpus and the compare-time blast
radius of a wrong per-gram reading is one abstention-or-conflict on one pair, so it is accepted
here. A backfill WRITES the result to every claim, so the ambiguity must be resolved first
(candidate: consult ``value_raw`` for "в год"/"/г" context, or abstain on ``/г`` outright).
Pinned by ``test_mg_per_g_limitation_documented``.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass

__all__ = [
    "CONVERTIBLE_ALIASES",
    "SiValue",
    "convertible_via",
    "label_prefix_carries_factor",
    "si_recompute",
]

YEAR = 31557600.0  # Julian year, s
DAY = 86400.0
HOUR = 3600.0
BBL = 0.1589873  # m3
BTU = 1055.06  # J
LB = 0.45359237  # kg


@dataclass(frozen=True, slots=True)
class SiValue:
    """A magnitude expressed in its dimension's canonical base unit.

    ``dimension`` is a canonical string (``"kg"``, ``"m3"``, ``"J"``, ``"kg/s"``, ``"USD/J"``,
    ``"1"``). Two quantities are comparable **iff** their ``dimension`` strings are equal.
    """

    value: float
    dimension: str


# --------------------------------------------------------------------------- dimension algebra
# A dimension is a base-symbol -> integer-exponent map. Base symbols are quasi-base (see
# decision 3 in the module docstring): SI bases for L/M/T plus opaque family symbols.
_Dim = dict[str, int]


def _render(dims: _Dim) -> str:
    """Canonical rendering of an exponent map. Products join with ``.``; quotient with ``/``."""

    def _fmt(sym: str, exp: int) -> str:
        return sym if abs(exp) == 1 else f"{sym}{abs(exp)}"

    num = sorted(s for s, e in dims.items() if e > 0)
    den = sorted(s for s, e in dims.items() if e < 0)
    top = ".".join(_fmt(s, dims[s]) for s in num) or "1"
    if not den:
        return top
    return top + "/" + ".".join(_fmt(s, dims[s]) for s in den)


def _combine(dims: _Dim, other: _Dim, sign: int) -> _Dim:
    out = dict(dims)
    for sym, exp in other.items():
        out[sym] = out.get(sym, 0) + sign * exp
        if out[sym] == 0:
            del out[sym]
    return out


def _d(sym: str, exp: int = 1) -> _Dim:
    return {sym: exp}


_NONE: _Dim = {}

# ------------------------------------------------------------------------------- unit table
# unit label -> (factor to the dimension's canonical base unit, dimension map).
# CASE-SENSITIVE. Rows are drawn from the labels actually observed in
# eval/reports/session-19/oi157/res.json (530 distinct labels over 12,575 claims) plus the RU
# spellings the run corpus is expected to add.
_ATOM: dict[str, tuple[float, _Dim]] = {}


def _row(factor: float, dims: _Dim, *labels: str) -> None:
    for label in labels:
        _ATOM[label] = (factor, dims)


# --- length (base m)
_row(1.0, _d("m"), "m", "metre", "meter", "metres", "meters", "м", "метр", "метров")
_row(1e3, _d("m"), "km", "kilometre", "kilometer", "км")
_row(1e-2, _d("m"), "cm", "см")
_row(1e-3, _d("m"), "mm", "мм")
_row(1e-6, _d("m"), "um", "мкм")
_row(1e-9, _d("m"), "nm", "нм")
_row(0.0254, _d("m"), "in", "inch", "inches", "дюйм", "дюймов")
_row(0.3048, _d("m"), "ft", "foot", "feet", "фут", "футов")
_row(0.9144, _d("m"), "yd", "yard", "yards")
_row(1609.344, _d("m"), "mi", "mile", "miles", "миль")
_row(1852.0, _d("m"), "nmi")

# --- area (base m2)
_row(1.0, _d("m", 2), "m2", "кв.м", "кв. м", "м2")
_row(1e6, _d("m", 2), "km2", "км2")
_row(1e4, _d("m", 2), "ha", "hectare", "hectares", "га")
_row(0.09290304, _d("m", 2), "ft2")

# --- volume (base m3)
_row(1.0, _d("m", 3), "m3", "куб.м", "куб. м", "кубометр", "кубометра", "кубометров", "м3")
_row(1e-3, _d("m", 3), "l", "L", "liter", "litre", "liters", "litres", "л", "литр", "литров")
_row(1e-6, _d("m", 3), "ml", "mL", "мл")
_row(1e-9, _d("m", 3), "ul", "uL", "мкл")
_row(1e-6, _d("m", 3), "cm3")
_row(1e9, _d("m", 3), "km3")
_row(BBL, _d("m", 3), "bbl", "barrel", "barrels", "баррель", "баррелей")
_row(0.003785412, _d("m", 3), "gal", "gallon", "gallons")
# gas-industry multiplier shorthands (decision 7)
_row(1e9, _d("m", 3), "Bcm", "bcm", "BCM", "Bm3", "Gm3", "млрд м3", "млрд куб.м")
_row(1e6, _d("m", 3), "Mcm", "mcm", "Mm3", "млн м3", "млн куб.м")
_row(1e12, _d("m", 3), "Tcm", "tcm", "Tm3")
_row(0.02831685, _d("m", 3), "cf")
_row(28316.85, _d("m", 3), "MMcf")
_row(2.831685e7, _d("m", 3), "Bcf")

# --- mass (base kg)
_row(1.0, _d("kg"), "kg", "kilogram", "kilograms", "кг")
_row(1e-3, _d("kg"), "g", "gram", "grams", "gramme", "grammes", "г", "грамм")
_row(1e-6, _d("kg"), "mg", "milligram", "milligrams", "мг")
_row(1e-9, _d("kg"), "ug", "mcg", "microgram", "micrograms", "мкг")
_row(1e-12, _d("kg"), "ng", "nanogram", "nanograms", "нг")
_row(1e3, _d("kg"), "t", "ton", "tons", "tonne", "tonnes", "т", "тонн", "тонна", "тонны")
_row(1e6, _d("kg"), "kt", "kilotonne", "kilotonnes", "тыс т", "тыс тонн")
_row(1e9, _d("kg"), "Mt", "megatonne", "megatonnes", "Mtce")
_row(1e12, _d("kg"), "Gt", "gigatonne", "gigatonnes", "Gtce")
_row(1e9 / YEAR, {"kg": 1, "s": -1}, "Mtpa")  # "megatonnes per annum" written as one token
_row(LB, _d("kg"), "lb", "lbs", "pound", "pounds")
_row(0.028349523, _d("kg"), "oz", "ounce", "ounces")

# --- time (base s)
_row(1.0, _d("s"), "s", "sec", "secs", "second", "seconds", "с", "сек", "секунд", "секунда")
_row(1e-3, _d("s"), "ms", "мс")
_row(1e-6, _d("s"), "us", "мкс")
_row(1e-9, _d("s"), "ns", "нс")
_row(60.0, _d("s"), "min", "minute", "minutes", "мин", "минут", "минута")
_row(HOUR, _d("s"), "h", "hr", "hrs", "hour", "hours", "ч", "час", "часов", "часа")
_row(DAY, _d("s"), "d", "day", "days", "сут", "сутки", "суток", "день", "дней", "дня")
_row(7 * DAY, _d("s"), "wk", "week", "weeks", "нед", "неделя", "недель")
_row(YEAR / 12, _d("s"), "mo", "month", "months", "мес", "месяц", "месяцев", "месяца")
_row(YEAR / 4, _d("s"), "q", "quarter", "quarters", "кв", "квартал", "кварталов")
_row(YEAR, _d("s"), "a", "y", "yr", "year", "years", "annum", "год", "года", "лет", "годов")
_row(1e6 * YEAR, _d("s"), "Ma", "Myr")

# --- energy / power / electrical / mechanical (quasi-base symbols, decision 3)
_row(1.0, _d("J"), "J", "joule", "joules", "Дж")
_row(1e3, _d("J"), "kJ", "кДж")
_row(1e6, _d("J"), "MJ", "МДж")
_row(1e9, _d("J"), "GJ", "ГДж")
_row(1e12, _d("J"), "TJ", "ТДж")
_row(HOUR, _d("J"), "Wh", "Вт·ч", "Втч")
_row(3.6e6, _d("J"), "kWh", "kW·h", "кВт·ч", "кВтч", "кВт*ч")
_row(3.6e9, _d("J"), "MWh", "МВт·ч", "МВтч")
_row(3.6e12, _d("J"), "GWh", "ГВт·ч", "ГВтч")
_row(3.6e15, _d("J"), "TWh", "ТВт·ч", "ТВтч")
_row(BTU, _d("J"), "Btu", "BTU", "БТЕ")
_row(1e6 * BTU, _d("J"), "MMBtu", "MMBTU", "mmbtu")
_row(4.184, _d("J"), "cal", "кал")
_row(4184.0, _d("J"), "kcal", "ккал")
_row(1.0, _d("W"), "W", "watt", "watts", "Вт")
_row(1e-3, _d("W"), "mW", "мВт")
_row(1e3, _d("W"), "kW", "кВт")
_row(1e6, _d("W"), "MW", "МВт")
_row(1e9, _d("W"), "GW", "ГВт")
_row(1e12, _d("W"), "TW", "ТВт")
_row(1.0, _d("VA"), "VA", "ВА")
_row(1e3, _d("VA"), "kVA", "кВА")
_row(1e6, _d("VA"), "MVA", "МВА")
_row(1.0, _d("V"), "V", "volt", "volts", "В", "вольт")
_row(1e-3, _d("V"), "mV", "мВ")
_row(1e3, _d("V"), "kV", "кВ")
_row(1.0, _d("A"), "A", "amp", "amps", "ampere", "amperes", "А", "ампер")
_row(1e-3, _d("A"), "mA", "мА")
_row(1e3, _d("A"), "kA", "кА")
_row(1.0, _d("Hz"), "Hz", "hertz", "Гц")
_row(1e3, _d("Hz"), "kHz", "кГц")
_row(1e6, _d("Hz"), "MHz", "МГц")
_row(1e9, _d("Hz"), "GHz", "ГГц")
_row(1.0, _d("Pa"), "Pa", "pascal", "Па")
_row(1e3, _d("Pa"), "kPa", "кПа")
_row(1e6, _d("Pa"), "MPa", "МПа")
_row(1e9, _d("Pa"), "GPa", "ГПа")
_row(1e5, _d("Pa"), "bar", "бар")
_row(101325.0, _d("Pa"), "atm", "атм")
_row(1.0, _d("N"), "N", "newton", "newtons", "Н")
_row(1e3, _d("N"), "kN", "кН")
_row(1e6, _d("N"), "MN", "МН")
_row(1.0, _d("ohm"), "ohm", "ohms", "Ω", "Ом", "ом")
_row(1e3, _d("ohm"), "kohm", "kΩ", "кОм")
_row(1e6, _d("ohm"), "Mohm", "MΩ", "МОм")

# --- information (base bit; byte == 8 bit, decision 4; case-SENSITIVE, decision 1)
_row(1.0, _d("bit"), "bit", "bits", "b", "б", "бит", "бита", "битов")
_row(1e3, _d("bit"), "kbit", "kb", "кбит")
_row(1e6, _d("bit"), "Mbit", "Mb", "Мбит")
_row(1e9, _d("bit"), "Gbit", "Gb", "Гбит")
_row(1e12, _d("bit"), "Tbit", "Tb", "Тбит")
_row(8.0, _d("bit"), "byte", "bytes", "octet", "octets", "B", "Б", "байт", "байта", "байтов")
_row(8e3, _d("bit"), "kB", "кБ", "кбайт")
_row(8e6, _d("bit"), "MB", "МБ", "Мбайт")
_row(8e9, _d("bit"), "GB", "ГБ", "Гбайт")
_row(8e12, _d("bit"), "TB", "ТБ", "Тбайт")

# --- currency (each its own dimension: there is no FX table and there must not be one)
_row(1.0, _d("USD"), "USD", "$", "usd")
_row(1.0, _d("RUB"), "RUB", "руб", "руб.", "рублей", "₽", "rub")
_row(1.0, _d("EUR"), "EUR", "€", "eur")
_row(1.0, _d("GBP"), "GBP", "£", "gbp")
_row(1.0, _d("CNY"), "CNY", "¥", "cny")

# --- opaque families: own dimension, factor 1, never interconverted (decisions 3 and 6)
_row(1.0, _d("degC"), "C", "°C", "°С", "degC", "deg C", "celsius", "Celsius")
_row(1.0, _d("degF"), "F", "°F", "degF", "deg F", "fahrenheit", "Fahrenheit")
_row(1.0, _d("K"), "K", "kelvin", "К")
_row(1.0, _d("dB"), "dB", "decibel", "decibels", "дБ")
_row(1.0, _d("deg"), "deg", "°", "degree", "degrees", "град")
_row(1.0, _d("rad"), "rad", "radian", "radians", "рад")
_row(1.0, _d("semitone"), "semitone", "semitones", "st", "полутон", "полутонов")
_row(1.0, _d("octave"), "octave", "octaves", "октава", "октав")
_row(1.0, _d("cent"), "cent", "cents")
_row(1.0, _d("flop"), "flop", "flops")
_row(1e9, _d("flop"), "gflop", "gflops", "GFLOP", "GFLOPS", "Gflop", "Gflops")
_row(1.0, _d("mol"), "mol", "моль")

# --- speeds that are not spelled as a quotient
_row(1609.344 / HOUR, _d("m") | {"s": -1}, "mph")
_row(0.514444, _d("m") | {"s": -1}, "kn", "knot", "knots")

# ------------------------------------------------------------------------ QUANTITY-COMPARE V2 rows
# OI-487 lane Q2 (W7/S9), consulted ONLY when the caller passes ``extended=True`` — which only
# ``km.claims.compare`` does, and only under the km.toml-only lever ``[claims].quantity_compare_v2``
# (default OFF). With ``extended=False`` (every other caller, and the default) this table is never
# read, so ``si_recompute`` is byte-identical to the pre-lane function.
#
# Drawn from the MEASURED miss list (eval/reports/session-108/lanes/q2/probes/p02 + p03): every row
# maps into a dimension the base table ALREADY has — no new currency dimension (KRW/TWD stay
# unresolved), no count noun made dimensionless (that would turn "kg" vs "satellites" into a
# dimension mismatch), no case-insensitive reading ("Mw" moment magnitude is not "MW"), and
# decision 3's split is kept (rpm joins 1/min's "1/s", never Hz).
#
# Two rows OVERRIDE a base reading: "Mtce"/"Gtce" are read by the base table as MASS (a megatonne,
# above); a tonne of coal EQUIVALENT is an ENERGY unit (29.3076 GJ), so under v2 they are energy.
# And "b/d" — which the split parse reads as bit/day — is barrels/day under v2 (whole-label-first
# lookup, :data:`_WHOLE_V2`).
_ATOM_V2: dict[str, tuple[float, _Dim]] = {}

TCE = 29.3076e9  # J, tonne of coal equivalent
TOE = 41.868e9  # J, tonne of oil equivalent


def _row_v2(factor: float, dims: _Dim, *labels: str) -> None:
    for label in labels:
        _ATOM_V2[label] = (factor, dims)


_row_v2(TCE, _d("J"), "tce")
_row_v2(1e3 * TCE, _d("J"), "ktce")
_row_v2(1e6 * TCE, _d("J"), "Mtce")
_row_v2(1e9 * TCE, _d("J"), "Gtce")
_row_v2(TOE, _d("J"), "toe")
_row_v2(1e3 * TOE, _d("J"), "ktoe")
_row_v2(1e6 * TOE, _d("J"), "Mtoe")
_row_v2(1e9 * TOE, _d("J"), "Gtoe")
_row_v2(1e6 * BBL, _d("m", 3), "Mbbl", "MMbbl")
_row_v2(1e9 * BBL, _d("m", 3), "Gbbl")
_row_v2(1.0, _d("m", 3), "cubic meter", "cubic meters", "cubic metre", "cubic metres")
_row_v2(1.0 / 60.0, {"s": -1}, "rpm", "RPM", "r/min", "об/мин")
_row_v2(735.49875, _d("W"), "PS")  # Pferdestärke; case-exact: "ps" stays the picosecond
_row_v2(0.003785412 / 60.0, _d("m", 3) | {"s": -1}, "gpm", "GPM")
_row_v2(4046.8564224, _d("m", 2), "acre", "acres")
_row_v2(1.0 / 3600.0, _d("deg"), "arcsec", "arcsecond", "arcseconds")
_row_v2(1.0, _d("CNY"), "yuan", "RMB", "юань", "юаней")
# §4c r1 M-2: convertible-in-kind labels attested in the sample's unresolved class (probe p16 + the
# reviewer's census: psi vs kPa/Pa, kW vs hp, kN vs lbf). mmHg / torr: 0 attestations — not added.
_row_v2(6894.757293168, _d("Pa"), "psi", "PSI", "psia", "psig")
_row_v2(745.69987158227, _d("W"), "hp", "HP", "bhp")  # mechanical horsepower; "PS" is metric
_row_v2(4.4482216152605, _d("N"), "lbf")
_row_v2(4448.2216152605, _d("N"), "kip")

#: Whole labels resolved BEFORE the ``/`` split (a split would read "b" as a bit). Keyed on the
#: pre-normalized label with ``_`` folded to a space.
_WHOLE_V2: dict[str, tuple[float, _Dim]] = {
    "b/d": (BBL / DAY, _d("m", 3) | {"s": -1}),
    "bbl/day": (BBL / DAY, _d("m", 3) | {"s": -1}),
    "kb/d": (1e3 * BBL / DAY, _d("m", 3) | {"s": -1}),
    "kbbl/d": (1e3 * BBL / DAY, _d("m", 3) | {"s": -1}),
    "Mb/d": (1e6 * BBL / DAY, _d("m", 3) | {"s": -1}),
    "Mbbl/d": (1e6 * BBL / DAY, _d("m", 3) | {"s": -1}),
    "thousand bbl/day": (1e3 * BBL / DAY, _d("m", 3) | {"s": -1}),
    "thousand b/d": (1e3 * BBL / DAY, _d("m", 3) | {"s": -1}),
}

# ------------------------------------------------------------------------ dimensionless set
# Countable / dimensionless nouns -> dimension "1" (decision 5). Casefolded lookup with a
# singularizing "-s" fallback. Everything NOT listed here ABSTAINS; membership is never
# inferred from shape.
_DIMLESS: frozenset[str] = frozenset(
    """
    1 count counts unit units unitless dimensionless ratio fraction probability x none n/a na
    item items thing things element elements object objects entry entries record records
    point points pt pts score scores value values number numbers digit digits decimal digits
    percentage_point
    people person persons individual individuals population child children female females
    male males patient patients volunteer volunteers civilian civilians diplomat diplomats
    victim victims death deaths dead casualty casualties case cases doctor doctors
    country countries state states party parties bank banks company companies plant plants
    project projects site sites terminal terminals vessel vessels boat boats ship ships
    vehicle vehicles machine machines module modules device devices cylinder cylinders
    rotor rotors wheel wheels wire wires cable cables socket sockets contact contacts
    connection connections port ports channel channels slot slots lane lanes track tracks
    band bands notch notches tooth teeth grain grains pot pots jack jacks filter filters
    oscillator oscillators waveshape waveshapes waveshaper waveshapers effect effects
    instrument instruments voice voices note notes beat beats clip clips pattern patterns
    variation variations sideband sidebands
    race races lap laps win wins victory victories title titles championship championships
    trophy trophies pole poles podium podiums driver drivers car cars team teams
    season seasons round rounds start starts finish finishes retirement retirements
    constructor constructors position positions pos rank ranks place places grid
    stop stops corner corners tyre tyres shot shots step steps
    word words char chars character characters letter letters symbol symbols token tokens
    message messages fragment fragments packet packets hop hops cycle cycles iteration
    iterations operation operations combination combinations permutation permutations
    plaintext plaintexts key keys sequence sequences pair pairs group groups grouping
    batch batches shipment shipments cargo delivery deliveries transaction transactions
    contract contracts call calls trip trips visit visits view views vote votes
    page pages sheet sheets column columns row rows report reports document documents
    version versions variant variants mode modes method methods way ways setting settings
    configuration configurations option options input inputs output outputs
    increment increments change changes time times occurrence occurrences
    dose doses vial vials syringe syringes cell cells symptom symptoms abnormality
    abnormalities body bodies head heads brigade brigades battalion battalions
    layer layers circuit circuits path paths name names voltage voltages
    transcript transcripts protocol protocols principle principles
    source sources reference references statement statements term terms standard standards
    issue issues member members type types level levels stake takes take
    шт штук штуки единиц единица единицы раз разы циклов цикл симв символ символов
    """.split()
)

# --- word multipliers usable INSIDE a unit label ("million tonnes/year", "млн т", "trln RUB")
_WORD_MULT: dict[str, float] = {
    "hundred": 1e2,
    "сотен": 1e2,
    "thousand": 1e3,
    "thousands": 1e3,
    "k": 1e3,
    "тыс": 1e3,
    "тысяч": 1e3,
    "тысячи": 1e3,
    "million": 1e6,
    "millions": 1e6,
    "mln": 1e6,
    "mn": 1e6,
    "млн": 1e6,
    "миллион": 1e6,
    "миллионов": 1e6,
    "миллиона": 1e6,
    "billion": 1e9,
    "billions": 1e9,
    "bln": 1e9,
    "bn": 1e9,
    "млрд": 1e9,
    "миллиард": 1e9,
    "миллиардов": 1e9,
    "trillion": 1e12,
    "trillions": 1e12,
    "trln": 1e12,
    "trn": 1e12,
    "трлн": 1e12,
    "триллион": 1e12,
    "триллионов": 1e12,
}

# --- Short-form multipliers that COLLIDE with a real unit spelling once casefolded: "mN"
# (millinewton) casefolds to "mn" (×10⁶), "kN"/"k", "Bn"/"bn". They are honoured only as an
# EXACT LOWERCASE token; every other scale word keeps the casefolded lookup ("Million",
# "МЛН", "Billion" are all still recognised). Without this, 5 mN resolved to a dimensionless
# 5×10⁶ instead of 0.005 N (Fable review finding 1).
_SHORT_MULT_EXACT_LOWER: frozenset[str] = frozenset({"mn", "bn", "k", "trn"})


def _word_mult(token: str) -> float | None:
    """Scale-word multiplier for one token, or None. Short forms are exact-lowercase-only."""
    stripped = token.rstrip(".")
    low = stripped.casefold()
    if low in _SHORT_MULT_EXACT_LOWER and stripped != low:
        return None
    return _WORD_MULT.get(low)


# --- DENOMINATOR-ONLY aliases. "г" is a gram in a numerator but a year ("год") in a rate
# denominator ("млн т/г"), exactly as Latin "a"/"y" are only ever annum/year in a denominator.
# Position-scoped so the numerator reading of "г" (gram) is never disturbed.
#
# ⚠ LIMITATION (Fable review finding 2, accepted for compare-time use only): this makes a
# GENUINE per-gram label — "мг/г", "г/г" — read as per-YEAR. Zero such rows exist in the live
# corpus, and at compare time the cost is one wrong verdict on one pair. It is NOT acceptable
# for the post-run store-side backfill; see the module docstring's KNOWN LIMITATION note.
_DENOM_ALIAS: dict[str, str] = {"г": "год", "г.": "год", "гг": "год", "мес.": "мес"}

# --- SI prefixes (case-SENSITIVE), applied only to the allowlist below and only after an
# exact table miss. Deliberately NOT applied to "t" (so "mt" abstains instead of becoming
# 1 kg) nor to "a" (so "Ma" stays the explicit 10^6-year row).
_PREFIX: tuple[tuple[str, float], ...] = (
    ("da", 1e1),
    ("Y", 1e24),
    ("Z", 1e21),
    ("E", 1e18),
    ("P", 1e15),
    ("T", 1e12),
    ("G", 1e9),
    ("M", 1e6),
    ("k", 1e3),
    ("h", 1e2),
    ("d", 1e-1),
    ("c", 1e-2),
    ("m", 1e-3),
    ("u", 1e-6),
    ("n", 1e-9),
    ("p", 1e-12),
    ("f", 1e-15),
)
_PREFIXABLE: frozenset[str] = frozenset(
    {
        "m",
        "g",
        "s",
        "J",
        "W",
        "Wh",
        "V",
        "A",
        "VA",
        "Hz",
        "Pa",
        "N",
        "ohm",
        "bit",
        "b",
        "byte",
        "B",
        "l",
        "L",
        "cal",
        "mol",
        "USD",
        "RUB",
        "EUR",
        "GBP",
        "CNY",
    }
)

#: The first Latin (or micro-sign) run of a unit label — where an SI prefix symbol sits.
_LATIN_RUN_RE = re.compile("[A-Za-z\u00b5]+")

_PERCENT: frozenset[str] = frozenset({"%", "percent", "pct", "процент", "процентов", "%%"})

# " в год" / " per year" style denominators, and superscript/caret spelling normalization.
_RU_PER = re.compile(r"\s+в\s+(год|году|сутки|сут|день|дня|час|часа|минуту|секунду|месяц|неделю)\b")
_RU_PER_MAP = {
    "год": "год",
    "году": "год",
    "сутки": "сут",
    "сут": "сут",
    "день": "день",
    "дня": "день",
    "час": "час",
    "часа": "час",
    "минуту": "мин",
    "секунду": "с",
    "месяц": "мес",
    "неделю": "нед",
}
_NUM_PREFIX = re.compile(r"^([0-9][0-9,\s  ]*(?:\.[0-9]+)?)\s*(.*)$")
_EXPONENT = re.compile(r"^(.+?)([2-9])$")


def _pre_normalize(u: str) -> str:
    """NFKC + superscript/caret/micro spelling normalization + ``per``/``в`` -> ``/``."""
    u = unicodedata.normalize("NFKC", u).strip()
    u = u.replace("μ", "u").replace("µ", "u")  # micro sign / greek mu -> "u"
    u = u.replace("^", "")
    u = _RU_PER.sub(lambda m: "/" + _RU_PER_MAP[m.group(1)], u)
    u = re.sub(r"\s+per\s+", "/", u, flags=re.IGNORECASE)
    u = re.sub(r"^per\s+", "/", u, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", u).strip()


def _to_number(tok: str) -> float | None:
    cleaned = tok.replace(",", "").replace(" ", "").replace(" ", "").replace(" ", "")
    try:
        return float(cleaned)
    except ValueError:
        return None


def _atom(tok: str, *, denom: bool, ext: bool = False) -> tuple[float, _Dim] | None:
    """Resolve ONE component of a unit label, or None (abstain).

    ``ext`` (quantity-compare v2) consults :data:`_ATOM_V2` FIRST (so its two overrides win) and
    accepts a TRAILING scale word ("KRW trillion", "yuan billion"); ``ext=False`` is the base
    function, byte for byte.
    """
    tok = tok.strip()
    if not tok:
        return (1.0, _NONE)
    if ext:
        hit_v2 = _ATOM_V2.get(tok)
        if hit_v2 is not None:
            return hit_v2
    if tok in _PERCENT or tok.casefold() in _PERCENT:
        return (0.01, _NONE)
    if denom:
        aliased = _DENOM_ALIAS.get(tok)
        if aliased is not None and aliased in _ATOM:
            return _ATOM[aliased]
    # 1. exact, case-SENSITIVE row
    hit = _ATOM.get(tok)
    if hit is not None:
        return hit
    # 2. embedded scale word ("million tonnes", "млн т", "thousand USD"); bare word = a pure
    #    multiplier ("cases/million").
    head, _, tail = tok.partition(" ")
    mult = _word_mult(head)
    if mult is not None and tail:
        sub = _atom(tail, denom=denom, ext=ext)
        if sub is not None:
            return (mult * sub[0], sub[1])
    if ext:
        front, _, last = tok.rpartition(" ")
        tmult = _word_mult(last)
        if tmult is not None and front:
            sub = _atom(front, denom=denom, ext=ext)
            if sub is not None:
                return (tmult * sub[0], sub[1])
    if not tail:
        bare = _word_mult(tok)
        if bare is not None:
            return (bare, _NONE)
    # 3. numeric prefix / bare number ("1000m3", "100,000", "8 bit")
    m = _NUM_PREFIX.match(tok)
    if m:
        num = _to_number(m.group(1))
        rest = m.group(2).strip()
        if num is not None and num != 0.0:
            if not rest:
                return (num, _NONE)
            sub = _atom(rest, denom=denom, ext=ext)
            if sub is not None:
                return (num * sub[0], sub[1])
    # 4. trailing integer exponent on a single-base unit ("m2", "km3", "s2", "cm3")
    m = _EXPONENT.match(tok)
    if m:
        sub = _atom(m.group(1), denom=denom, ext=ext)
        if sub is not None and len(sub[1]) == 1:
            sym, exp = next(iter(sub[1].items()))
            if exp == 1:
                n = int(m.group(2))
                return (sub[0] ** n, _d(sym, n))
    # 5. dimensionless count nouns (casefolded, with a singularizing fallback)
    low = tok.casefold()
    if low in _DIMLESS or (low.endswith("s") and low[:-1] in _DIMLESS):
        return (1.0, _NONE)
    # 6. SI prefix on an allowlisted base symbol (case-SENSITIVE)
    for prefix, factor in _PREFIX:
        if len(tok) > len(prefix) and tok.startswith(prefix):
            stem = tok[len(prefix) :]
            if stem in _PREFIXABLE:
                base = _ATOM[stem]
                return (factor * base[0], base[1])
    return None


def _whole_v2(u: str) -> tuple[float, _Dim] | None:
    """v2 whole-label lookup (before the ``/`` split), with an optional leading number or scale
    word ("1000 b/d", "thousand b/d" is also an explicit row)."""
    hit = _WHOLE_V2.get(u)
    if hit is not None:
        return hit
    m = _NUM_PREFIX.match(u)
    if m and m.group(2).strip():
        num = _to_number(m.group(1))
        rest = _WHOLE_V2.get(m.group(2).strip())
        if num is not None and num != 0.0 and rest is not None:
            return (num * rest[0], rest[1])
    head, _, tail = u.partition(" ")
    mult = _word_mult(head)
    rest = _WHOLE_V2.get(tail) if tail else None
    if mult is not None and rest is not None:
        return (mult * rest[0], rest[1])
    return None


def _parse_unit(unit, *, ext: bool = False) -> tuple[float, _Dim] | None:
    """Factor + dimension map for a possibly-compound unit label, or None (abstain).

    ``ext`` (quantity-compare v2): ``_`` reads as a space, and a WHOLE-label lookup in
    :data:`_WHOLE_V2` runs before the ``/`` split; a miss falls to the base split parse.
    """
    if unit is None:
        return (1.0, _NONE)
    if not isinstance(unit, str):
        return None
    u = _pre_normalize(unit.replace("_", " ") if ext else unit)
    if not u:
        return (1.0, _NONE)
    if ext:
        whole = _whole_v2(u)
        if whole is not None:
            return whole
    parts = [p.strip() for p in u.split("/")]
    if len(parts) > 4:
        return None
    head = _atom(parts[0], denom=False, ext=ext)
    if head is None:
        return None
    factor, dims = head
    for part in parts[1:]:
        sub = _atom(part, denom=True, ext=ext)
        if sub is None:
            return None
        if sub[0] == 0.0:
            return None
        factor /= sub[0]
        dims = _combine(dims, sub[1], -1)
    return (factor, dims)


def label_prefix_carries_factor(unit: object, factor: float) -> bool:
    """True iff ``unit``'s label MAY already account for ``factor`` through a leading SI
    PREFIX — ``kUSD/kW`` for 1e3, ``MW`` for 1e6 — as opposed to a scale WORD, which
    ``si_backfill._multiplier_in`` already sees.

    Used by :func:`km.claims.value_shape.parse_display_range` (OI-299) as a SUPPRESSION guard,
    which is why it answers "may" rather than "does": ``kW`` under a trailing "тыс." is
    genuinely ambiguous — the ``k`` is the unit's own kilo in "2–3 тыс. кВт" and is the dropped
    scale word in "2,1—2,3 тыс. долларов/кВт" rendered as ``kUSD/kW``, and nothing in a label
    can tell those apart. The caller must therefore treat True as "do not apply the scale, and
    mark the row", never as "the label carries it".

    Positive only on evidence from THIS table: the prefix symbol's value must equal ``factor``
    exactly, and removing it from the label's first alphabetic run must leave a label that
    still resolves, at the SAME dimension, with its conversion factor divided by ``factor``.
    An unresolvable label is no evidence and answers False.
    """
    if not isinstance(unit, str) or not _is_number(factor) or factor <= 0:
        return False
    base = _parse_unit(unit)
    if base is None:
        return False
    m = _LATIN_RUN_RE.search(unit)
    if m is None:
        return False
    token = m.group(0)
    for sym, value in _PREFIX:
        if value != factor or not token.startswith(sym) or len(token) <= len(sym):
            continue
        candidate = unit[: m.start()] + token[len(sym) :] + unit[m.end() :]
        cand = _parse_unit(candidate)
        if cand is None or cand[1] != base[1] or cand[0] == 0.0:
            continue
        if math.isclose(base[0] / cand[0], factor, rel_tol=1e-9):
            return True
    return False


def _is_number(value) -> bool:
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


#: OI-487 lane Q2 / R-108-15: the CLOSED alias expansion of three quasi-base symbols that are directly
#: convertible into others (decision 3 keeps them independent; this map is consulted ONLY when two
#: recomputed dimensions DIFFER, by ``km.claims.compare`` under ``[claims].quantity_compare_v2``).
#: Deliberately NOT here: VA (apparent power needs a power factor), N.m vs J (torque is not energy),
#: currencies (a dated exchange rate). Each alias is named so a converted pair is counted by alias.
CONVERTIBLE_ALIASES: dict[str, dict[str, int]] = {
    "Hz": {"s": -1},
    "W": {"J": 1, "s": -1},
    "Pa": {"N": 1, "m": -2},
}
_DIM_TOKEN = re.compile(r"^([A-Za-z]+?)(\d*)$")


def _parse_rendered(dimension: str) -> _Dim | None:
    """Invert :func:`_render` (``"J/s"``, ``"kg/m3"``, ``"m3/s"``, ``"1"``), or None if unparseable."""
    top, _, bottom = dimension.partition("/")
    out: _Dim = {}
    for sign, part in ((1, top), (-1, bottom)):
        if not part or part == "1":
            continue
        for tok in part.split("."):
            m = _DIM_TOKEN.match(tok)
            if m is None:
                return None
            sym, exp = m.group(1), int(m.group(2) or 1)
            out[sym] = out.get(sym, 0) + sign * exp
    return {k: v for k, v in out.items() if v}


def convertible_via(dim_a: str, dim_b: str) -> str | None:
    """The alias ("hz" / "w" / "pa", joined with "+" when several) under which two DIFFERENT
    rendered dimensions are the same quantity, else None. Values in canonical base units are then
    directly comparable (1 Hz = 1 s^-1, 1 W = 1 J/s, 1 Pa = 1 N/m2 — all factor 1)."""
    if dim_a == dim_b:
        return None
    pa, pb = _parse_rendered(dim_a), _parse_rendered(dim_b)
    if pa is None or pb is None:
        return None
    used: set[str] = set()

    def expand(dims: _Dim) -> _Dim:
        out: _Dim = {}
        for sym, e in dims.items():
            repl = CONVERTIBLE_ALIASES.get(sym)
            if repl is None:
                out[sym] = out.get(sym, 0) + e
            else:
                used.add(sym.lower())
                for s2, e2 in repl.items():
                    out[s2] = out.get(s2, 0) + e2 * e
        return {k: v for k, v in out.items() if v}

    if expand(pa) != expand(pb) or not used:
        return None
    return "+".join(sorted(used))


def si_recompute(mag, unit, *, extended: bool = False) -> SiValue | None:
    """Deterministically recompute ``mag × unit`` in canonical base units.

    Returns ``None`` (ABSTAIN) when ``mag`` is not a finite number or the unit label is not
    resolvable by the table. Abstention is a first-class outcome: the caller must route the
    pair to the semantic-advisory path, never manufacture a conflict verdict from it.

    ``extended`` (OI-487 lane Q2) adds the quantity-compare-v2 rows; default False is the base
    table byte for byte. Only ``km.claims.compare`` passes it, under ``[claims].quantity_compare_v2``.
    """
    if not _is_number(mag):
        return None
    parsed = _parse_unit(unit, ext=extended)
    if parsed is None:
        return None
    factor, dims = parsed
    return SiValue(value=float(mag) * factor, dimension=_render(dims))
