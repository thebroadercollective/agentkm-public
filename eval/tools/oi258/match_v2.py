"""Matcher M v2 — the FIXED matcher for the OI-258 confirmatory re-read (R-118-12, W9-E). NOT pinned by any PREREG yet.

The tagged v1 matcher (`oi258.match`, pinned byte-for-byte by PREREG-oi258 / tag oi258-prereg-r1) failed its own planted-deletion
arm (eval/reports/session-118/lanes/ocrref/REPORT.txt section 2 (d)). Two of the three named defects are matcher-side; v2 fixes
both and changes NOTHING else (same K, same bands, same thresholds — re-exported from v1, never rebound):

  D-1 DOT LEADERS — v1's normalisation keeps TOC dot-leader runs that OCR and transcribers drop, so a present TOC entry reads
      DEGRADED. v2 replaces every leader run (3+ dots, optionally space-separated, or an ellipsis run) by a space BEFORE the v1
      normalisation, on BOTH the entry and the page. A decimal number ("4.2.1", "0.75") is not a leader (no dot run).
  D-2 SHARED BOILERPLATE — reference entries share most 4-grams with siblings ("Archived from the original", dates, publishers),
      so a removed entry stays covered by its neighbours. v2's `specific_coverage` counts only the entry's 4-grams that occur in
      NO sibling entry of the same reference page; fewer than MIN_SPECIFIC_GRAMS such grams -> None (TOO_SHORT, never ABSENT).

Both were demonstrated post hoc in session 118 (probes/p12_posthoc.py variants A and B), so v2 is NOT blind to the frozen pages'
natural counts under these variants (REPORT section 5, D-2 note): any reading with v2 must be pre-registered as such and read on
pages the variant was not tuned on, or carry that caveat.
"""

from __future__ import annotations

import re

from oi258 import match as _v1

K = _v1.K
THETA_ABS = _v1.THETA_ABS
THETA = _v1.THETA
ABSENT, DEGRADED, RECOVERED, UNREADABLE = _v1.ABSENT, _v1.DEGRADED, _v1.RECOVERED, _v1.UNREADABLE
band = _v1.band
grams = _v1.grams

#: a dot-leader run: three or more dots, each optionally preceded by one space, or a run of ellipsis characters
#: (the session-118 p12 diagnostic's LEADER, unchanged)
LEADER = re.compile(r"(?:\s?\.){3,}|…+")
#: an entry needs at least this many sibling-free 4-grams to be scored by `specific_coverage` (p12 variant B's floor)
MIN_SPECIFIC_GRAMS = 4


def normalise(text: str) -> str:
    """v1 normalisation after replacing every dot-leader run by a space (D-1)."""
    return _v1.normalise(LEADER.sub(" ", text))


def page_grams(page_text: str) -> set[str]:
    return grams(normalise(page_text))


def coverage(entry: str, page: set[str]) -> float | None:
    """Share of the leader-stripped entry's 4-grams present in the page; None when it has no 4-gram."""
    g = grams(normalise(entry))
    if not g:
        return None
    return len(g & page) / len(g)


def specific_coverage(entry: str, siblings: list[str], page: set[str]) -> float | None:
    """Coverage over the entry's SIBLING-FREE 4-grams only (D-2). With no siblings it equals `coverage`.

    None when fewer than MIN_SPECIFIC_GRAMS sibling-free grams remain (the entry is not distinguishable from its siblings on
    this page, so its absence cannot be read)."""
    g = grams(normalise(entry))
    if not siblings:
        return coverage(entry, page)
    shared: set[str] = set().union(*(grams(normalise(s)) for s in siblings))
    own = g - shared
    if len(own) < MIN_SPECIFIC_GRAMS:
        return None
    return len(own & page) / len(own)
