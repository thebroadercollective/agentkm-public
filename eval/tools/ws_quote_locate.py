"""The R-136-37 whitespace-codepoint-tolerant verbatim-quote locate, shared by eval/tools quote SCREENS.

Lane FOLLOWUPS (session 136). CLAUDE.md TEST CARD C1: "A verbatim-quote check treats whitespace CODEPOINTS as irrelevant
before the first pass (raters cannot see U+00A0)". The rule is lane WSFIX's ``claimvalue.mainpack.locate_quote`` (owner
ruling R-136-37), COPIED here byte-for-byte in behaviour — the claimvalue package is in use by a live run, so this TOOL neither imports
nor edits it (only the pin test, tests/unit/eval_tools/test_ws_quote_locate.py, imports it read-only to pin the two equal
on a shared battery):

1. EXACT first (``passage.find(quote)``): an exact quote resolves byte-identically to a byte-exact screen;
2. else WHITESPACE-TOLERANT: the quote's leading/trailing whitespace is dropped, every whitespace run inside it matches any
   NON-EMPTY whitespace run of the passage, every other codepoint matches only ITSELF (regex-escaped: no case folding, no
   punctuation, digit or Unicode normalization). The FIRST (leftmost) match; it starts and ends on a non-whitespace
   codepoint of the passage.

Whitespace = Python's Unicode whitespace (``str.isspace``) PLUS U+200B, U+2060, U+FEFF (zero-width, invisible to an
author) as RUN MEMBERS — never ignorable between two letters. U+200C / U+200D are NOT whitespace. Consequence (the
INHERITED R-136-37 rule, stated plainly, report-only): an author who types "totalmass" for a source reading
"total<U+200B>mass" is REFUSED — the zero-width codepoint is a whitespace run the quote omitted, not an ignorable one.

A caller that STORES a located quote stores ``passage[i:j]`` — the exact source slice, never the author's spelling — so
provenance stays exact (invariant 1). Pure: no database, no model, no network.

(eval/tools/oi341_quote_match.py is the session-133 rater-quote matcher of the OI-341x prepass/fold; it folds
``str.isspace`` only. This module carries the newer R-136-37 rule for screens forked after it.)
"""

from __future__ import annotations

import re

__all__ = ["count_quote", "locate_quote"]

_WS_CLASS = r"[\s\u200b\u2060\ufeff]"
_WS_RUN = re.compile(_WS_CLASS + "+")
_WS_EDGE = re.compile(rf"^{_WS_CLASS}+|{_WS_CLASS}+$")


def _tolerant(quote: str) -> re.Pattern[str] | None:
    core = _WS_EDGE.sub("", quote)
    if not core:
        return None
    return re.compile((_WS_CLASS + "+").join(re.escape(t) for t in _WS_RUN.split(core)))


def locate_quote(passage: str, quote: str) -> tuple[int, int, bool] | None:
    """``(i, j, relocated)`` of ``quote`` in ``passage`` (``relocated`` = the whitespace-tolerant path); None = absent."""
    if not quote:
        return None
    idx = passage.find(quote)
    if idx >= 0:
        return idx, idx + len(quote), False
    pat = _tolerant(quote)
    if pat is None:
        return None
    m = pat.search(passage)
    if m is None:
        return None
    return m.start(), m.end(), True


def count_quote(passage: str, quote: str) -> int:
    """Non-overlapping occurrences: the EXACT count when the quote occurs exactly (a byte-exact screen's count, unchanged),
    else the number of whitespace-tolerant matches. 0 for an empty or whitespace-only quote."""
    if not quote:
        return 0
    n = passage.count(quote)
    if n:
        return n
    pat = _tolerant(quote)
    return 0 if pat is None else sum(1 for _ in pat.finditer(passage))
