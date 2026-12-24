"""Jalali (Solar Hijri) dates -> ISO 8601, for VALUE COMPARISON only (FA-27; lane fa-pkg, session 142).

Design: docs/plans/session-141b/farsi/DESIGN.md section 2.6. A deterministic Jalali -> ISO converter, pure Python,
no dependency, used only for value comparison in clustering and contradiction. The stored value and the quote keep the
source surface: nothing here rewrites a claim, a span or a ``value_norm``.

What is recognised (:func:`jalali_iso`), the WHOLE value after trimming, nothing around it:

* the numeric form ``Y/M/D`` (or ``Y-M-D``) with a four-digit year, written with at least one Persian (U+06F0..U+06F9)
  or Arabic-Indic (U+0660..U+0669) digit. A Latin-digit ``1403/05/12`` is NOT recognised: without a month name it is
  not shown to be Jalali (split over merge, invariant 4);
* ``D <month> Y``, where ``<month>`` is one of the 12 Persian month names (:data:`PERSIAN_MONTHS`, plus the Amordad
  spelling), optionally followed by ``ماه`` once (solid, spaced or after a half-space), and the year optionally
  followed by ``هجری شمسی`` or ``ه.ش.``. Any digit family is accepted here, because the month name already makes it
  Persian.

In BOTH forms the year must lie in :data:`RECOGNISED_YEARS` (1178..1501). Persian text routinely writes GREGORIAN
dates in Persian digits (``۲۰۲۴/۰۵/۱۲``); a digit family alone does not show a date to be Jalali, so a year outside
the window -- every Gregorian year from 1502 on among them -- is not read as Jalali (split over merge). The window is
the set of whole Jalali years on which this module and ICU's Persian calendar agree on every day (below).

Anything else returns ``None`` -- a month-precision value, a two-digit or three-digit year, mixed separators,
surrounding words, the lunar or Gregorian era words, the Dari month names, a romanised month name. An impossible date
(``۱۴۰۲/۱۲/۳۰``: 1402 is a common year) also returns ``None``.

KNOWN LIMIT: a bare Persian-digit date whose year lies in the window but which the source means as a LUNAR Hijri date
(``۱۴۴۵/۰۵/۱۲``; lunar years 1400..1450 are current dates) is read as Solar Hijri. Nothing in the bare text tells
the two apart; a lunar date written with its era words (``ه.ق.``, ``هجری قمری``) is refused.

:func:`comparison_iso` adds the LANGUAGE guard: it answers only for a value whose claim language is ``fa``. Arabic-Indic
digits in an Arabic chunk are most often a lunar Hijri date, and converting them as Solar Hijri would merge values that
differ; so every language other than ``fa`` (``ar``, ``ur``, ``mixed``, ``und`` among them) gets ``None``.

The calendar arithmetic is the "breaks" algorithm of Borkowski as published in the jalaali-js library (MIT): the
Jalali year's leap status and the Gregorian day of its Nowruz. The converter functions (:func:`to_gregorian`,
:func:`from_gregorian`, :func:`is_leap_year`, :func:`month_length`) follow the breaks table for Jalali years 1..3177
(Gregorian 0622-03-22 .. 3799-03-19). That table and ICU's Persian calendar (node's Intl, ICU 78.3) agree on every day
from 1799-03-21 (1178/1/1) to 2124-03-19 (1502/12/29) and part at 1502's leap day; outside that span the two
authorities differ on some days (14,640 of the days of 1000..3000, in 40 Jalali years: lane fa-pkg review r1, F3).
The lane's tests check every day of 1900..2100 both ways and every Nowruz of 1178..1502 against ICU-read values.

Nothing in the pipeline calls this module yet. Wiring it into a comparison path changes how Farsi dates cluster and
contradict, so it is mint-affecting and belongs on the pre-reset branch (lane fa-pkg's report names the call sites).
"""

from __future__ import annotations

import re
from datetime import date, timedelta

#: The 12 Persian (Iranian) month names, in calendar order, as spelled with the Persian yeh and kaf.
PERSIAN_MONTHS: tuple[str, ...] = (
    "فروردین",
    "اردیبهشت",
    "خرداد",
    "تیر",
    "مرداد",
    "شهریور",
    "مهر",
    "آبان",
    "آذر",
    "دی",
    "بهمن",
    "اسفند",
)

#: Accepted alternative spellings -> month number.
_MONTH_VARIANTS: dict[str, int] = {"امرداد": 5}

_MONTH_NUMBER: dict[str, int] = {name: i for i, name in enumerate(PERSIAN_MONTHS, start=1)}
_MONTH_NUMBER.update(_MONTH_VARIANTS)

# Jalali years at which the 33-year leap pattern breaks (jalaali-js). The algorithm is valid for
# BREAKS[0] < jy < BREAKS[-1].
_BREAKS: tuple[int, ...] = (
    -61,
    9,
    38,
    199,
    426,
    686,
    756,
    818,
    1111,
    1181,
    1210,
    1635,
    2060,
    2097,
    2192,
    2262,
    2324,
    2394,
    2456,
    3178,
)

MIN_YEAR = 1
MAX_YEAR = _BREAKS[-1] - 1

#: The Jalali years the RECOGNISER (:func:`jalali_iso`) accepts: the whole years on which the breaks table and ICU
#: agree on every day, leap day included (1502 is where they part: the table makes it a leap year, ICU does not).
RECOGNISED_YEARS = range(1178, 1502)

_PERSIAN_DIGITS = "۰۱۲۳۴۵۶۷۸۹"
_ARABIC_INDIC_DIGITS = "٠١٢٣٤٥٦٧٨٩"
_DIGIT_MAP = str.maketrans(_PERSIAN_DIGITS + _ARABIC_INDIC_DIGITS, "0123456789" * 2)
_NON_LATIN_DIGITS = frozenset(_PERSIAN_DIGITS + _ARABIC_INDIC_DIGITS)

# Letter folds for matching a month name: Arabic yeh / alef maksura -> Persian yeh, Arabic kaf -> Persian kaf;
# tatweel and the bidi / joiner marks a copy can carry are deleted. The ZWNJ (U+200C) becomes a space so that
# "مرداد<ZWNJ>ماه" reads like "مرداد ماه".
_LETTER_FOLD = str.maketrans(
    {
        "ي": "ی",  # ARABIC LETTER YEH -> FARSI YEH
        "ى": "ی",  # ARABIC LETTER ALEF MAKSURA -> FARSI YEH
        "ك": "ک",  # ARABIC LETTER KAF -> KEHEH
        "ـ": None,  # TATWEEL
        "‌": " ",  # ZWNJ (half-space)
        "‍": None,  # ZWJ
        "‎": None,  # LRM
        "‏": None,  # RLM
        "؜": None,  # ARABIC LETTER MARK
        "‪": None,
        "‫": None,
        "‬": None,
        "‭": None,
        "‮": None,
        "⁦": None,
        "⁧": None,
        "⁨": None,
        "⁩": None,
    }
)

_ANY_DIGIT = "[0-9۰-۹٠-٩]"
_NUMERIC_RE = re.compile(rf"({_ANY_DIGIT}{{4}})([/-])({_ANY_DIGIT}{{1,2}})\2({_ANY_DIGIT}{{1,2}})")
_NAMED_RE = re.compile(
    rf"({_ANY_DIGIT}{{1,2}}) +(\S+?)( *ماه)? +({_ANY_DIGIT}{{4}})(?: +(?:هجری شمسی|ه\.ش\.?))?"
)


def _tdiv(a: int, b: int) -> int:
    """Integer division truncating toward zero (JavaScript's ``~~(a / b)``), as the algorithm is written."""
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def _tmod(a: int, b: int) -> int:
    return a - _tdiv(a, b) * b


def _jal_cal(jy: int) -> tuple[int, int, int]:
    """``(leap, gy, march)`` for Jalali year ``jy``: ``leap`` is the years since the last leap year (0 = ``jy`` is a
    leap year), ``gy`` the Gregorian year in which ``jy`` begins, and ``march`` the March day of its Nowruz."""
    if not (MIN_YEAR <= jy <= MAX_YEAR):
        raise ValueError(f"Jalali year {jy} is outside {MIN_YEAR}..{MAX_YEAR}")
    gy = jy + 621
    leap_j = -14
    jp = _BREAKS[0]
    jump = 0
    for jm in _BREAKS[1:]:
        jump = jm - jp
        if jy < jm:
            break
        leap_j += _tdiv(jump, 33) * 8 + _tdiv(_tmod(jump, 33), 4)
        jp = jm
    n = jy - jp
    leap_j += _tdiv(n, 33) * 8 + _tdiv(_tmod(n, 33) + 3, 4)
    if _tmod(jump, 33) == 4 and jump - n == 4:
        leap_j += 1
    leap_g = _tdiv(gy, 4) - _tdiv((_tdiv(gy, 100) + 1) * 3, 4) - 150
    march = 20 + leap_j - leap_g
    if jump - n < 6:
        n = n - jump + _tdiv(jump + 4, 33) * 33
    leap = _tmod(_tmod(n + 1, 33) - 1, 4)
    if leap == -1:
        leap = 4
    return leap, gy, march


def is_leap_year(jy: int) -> bool:
    """True when Jalali year ``jy`` has 366 days (Esfand 30 exists). ValueError outside the valid range."""
    return _jal_cal(jy)[0] == 0


def month_length(jy: int, jm: int) -> int:
    """Days in month ``jm`` of Jalali year ``jy``: 31 for months 1-6, 30 for 7-11, 29 or 30 for Esfand."""
    if not (1 <= jm <= 12):
        raise ValueError(f"Jalali month {jm} is outside 1..12")
    if jm <= 6:
        return 31
    if jm <= 11:
        return 30
    return 30 if is_leap_year(jy) else 29


def _nowruz(jy: int) -> date:
    _leap, gy, march = _jal_cal(jy)
    return date(gy, 3, march)


def to_gregorian(jy: int, jm: int, jd: int) -> date:
    """The Gregorian date of Jalali ``jy/jm/jd``. Raises ValueError for an impossible date (month 13, Mehr 31,
    Esfand 30 of a common year, day 0) or a year outside the algorithm's range; TypeError for a bool (an int
    subclass that would otherwise read as 0 or 1)."""
    if any(isinstance(x, bool) for x in (jy, jm, jd)):
        raise TypeError("Jalali year, month and day must be int, not bool")
    length = month_length(jy, jm)
    if not (1 <= jd <= length):
        raise ValueError(f"Jalali day {jd} is outside 1..{length} for {jy}/{jm}")
    offset = (jm - 1) * 31 - max(0, jm - 7) + jd - 1
    return _nowruz(jy) + timedelta(days=offset)


def from_gregorian(d: date) -> tuple[int, int, int]:
    """The Jalali ``(year, month, day)`` of Gregorian date ``d``. The same range as :func:`to_gregorian`:
    0622-03-22 (1/1/1) .. 3799-03-19 (3177/12/29); ValueError outside it."""
    jy = d.year - 621
    if jy == MAX_YEAR + 1:
        # the first days of Gregorian 3799 belong to Jalali 3177, whose successor is outside the table
        last = _nowruz(MAX_YEAR) + timedelta(days=364 if not is_leap_year(MAX_YEAR) else 365)
        if d > last:
            raise ValueError(f"{d.isoformat()} is after the last convertible day {last}")
        jy = MAX_YEAR
    start = _nowruz(jy)
    if d < start:
        jy -= 1
        start = _nowruz(jy)
    k = (d - start).days
    if k < 186:
        return jy, 1 + k // 31, 1 + k % 31
    k -= 186
    return jy, 7 + k // 30, 1 + k % 30


def _iso_or_none(jy: int, jm: int, jd: int) -> str | None:
    if jy not in RECOGNISED_YEARS:
        return None
    try:
        return to_gregorian(jy, jm, jd).isoformat()
    except ValueError:
        return None


def jalali_iso(text: str | None) -> str | None:
    """ISO 8601 (``YYYY-MM-DD``) for a recognised Jalali date text, else ``None``. Language-blind: callers that
    compare claim values go through :func:`comparison_iso`, which adds the ``fa`` guard."""
    if not text:
        return None
    s = " ".join(text.translate(_LETTER_FOLD).split())
    if not s:
        return None
    m = _NUMERIC_RE.fullmatch(s)
    if m:
        if not any(ch in _NON_LATIN_DIGITS for ch in s):
            return None
        y, _sep, mo, dd = m.groups()
        return _iso_or_none(
            int(y.translate(_DIGIT_MAP)),
            int(mo.translate(_DIGIT_MAP)),
            int(dd.translate(_DIGIT_MAP)),
        )
    m = _NAMED_RE.fullmatch(s)
    if m:
        # the optional "mah" suffix is its own group, so a doubled suffix leaves "<month>ماه" as the name: refused
        dd, name, _mah, y = m.groups()
        jm = _MONTH_NUMBER.get(name)
        if jm is None:
            return None
        return _iso_or_none(int(y.translate(_DIGIT_MAP)), jm, int(dd.translate(_DIGIT_MAP)))
    return None


def comparison_iso(value: str | None, *, language: str | None) -> str | None:
    """The ISO date a claim value compares as, when it is a Jalali date in a Farsi claim; ``None`` otherwise.

    ``None`` means "this module has no answer": the caller keeps its own path (today's ISO parse, then the model's
    ``value_norm``). A value of any other language is never converted.
    """
    if language != "fa":
        return None
    return jalali_iso(value)
