"""Matcher M — character-4-gram coverage of a reference entry inside the OCR page text (order-free).

Verbatim-against-SOURCE class (OI-487 permits it; its failure rate is MEASURED by the reading's known-good arms, never assumed).
All constants below are pinned by PREREG-oi258 §4; a change after the tag is a new pre-registration.
"""

from __future__ import annotations

import re
import statistics
import unicodedata
from collections.abc import Iterable, Sequence

K = 4
THETA_ABS = 0.30
THETA = 0.80
THETA_ABS_SWEEP = (0.2, 0.3, 0.4)
THETA_SWEEP = (0.7, 0.8, 0.9)
#: same-page noise control
PROSE_MIN_CHARS = 30
PROSE_MIN_LINES = 3
FLOOR_MIN = 0.80
#: entry-length strata (normalised characters)
LENGTH_BANDS = ((0, 30, "<30"), (30, 81, "30-80"), (81, 10**9, ">80"))

ABSENT, DEGRADED, RECOVERED, UNREADABLE = "ABSENT", "DEGRADED", "RECOVERED", "TOO_SHORT"

_HYPHEN_EOL = re.compile(r"(\w)[-­]\n(\w)")
_MARKER = re.compile(
    r"^\s{0,3}(?:[-*+•·▪●◦–—]\s+|\d{1,3}[.)]\s+|\[\d{1,3}\]\s*|\(\d{1,3}\)\s+|↑\s*)+"
)
_MD = re.compile(r"[#*_`|>]+")


def normalise(text: str) -> str:
    """NFC, end-of-line hyphenation joined, list markers + markdown stripped per line, casefold, whitespace collapsed."""
    text = unicodedata.normalize("NFC", text)
    text = _HYPHEN_EOL.sub(r"\1\2", text)
    lines = [_MD.sub(" ", _MARKER.sub("", ln)) for ln in text.splitlines()]
    return " ".join(" ".join(lines).casefold().split())


def grams(s: str, k: int = K) -> set[str]:
    return {s[i : i + k] for i in range(max(0, len(s) - k + 1))}


def coverage(entry: str, page_grams: set[str]) -> float | None:
    """Share of the entry's 4-grams present in the page; None when the normalised entry has no 4-gram."""
    g = grams(normalise(entry))
    if not g:
        return None
    return len(g & page_grams) / len(g)


def band(cov: float | None, theta_abs: float = THETA_ABS, theta: float = THETA) -> str:
    if cov is None:
        return UNREADABLE
    if cov < theta_abs:
        return ABSENT
    if cov < theta:
        return DEGRADED
    return RECOVERED


def length_band(entry: str) -> str:
    n = len(normalise(entry))
    for lo, hi, name in LENGTH_BANDS:
        if lo <= n < hi:
            return name
    return LENGTH_BANDS[-1][2]


def page_floor(
    prose_covs: Sequence[float], entry_covs: Sequence[float], theta_abs: float = THETA_ABS
) -> tuple[float | None, str]:
    """The page's recognition floor (r1 MAJOR-2b): the median coverage of its prose lines (>= PROSE_MIN_LINES of them,
    each >= PROSE_MIN_CHARS chars — the caller filters), else the median of its own non-ABSENT entries ("entry-floored")."""
    if len(prose_covs) >= PROSE_MIN_LINES:
        return statistics.median(prose_covs), "prose"
    live = [c for c in entry_covs if c >= theta_abs]  # the sweep cell's theta_abs (r3 NIT-1)
    if live:
        return statistics.median(live), "entry-floored"
    return None, "no-floor"


def readable(floor: float | None) -> bool:
    return floor is not None and floor >= FLOOR_MIN


def prose_lines(lines: Iterable[str]) -> list[str]:
    return [ln for ln in lines if len(normalise(ln)) >= PROSE_MIN_CHARS]
