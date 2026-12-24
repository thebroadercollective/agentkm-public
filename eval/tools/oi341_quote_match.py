"""OI-341x (session 133, lane QWS) — the ONE rater-quote matcher the prepass and the fold share.

A rater quote (pass-1 ``quote``, a pass-2 addition's ``quote``) is checked against the SOURCE chunk
text — a verbatim source check, legal under OI-487. The session-133 pass-1 prepass refused seven
grade >= 2 quotes whose only difference from the chunk was a whitespace CODEPOINT (the chunk carried
U+00A0, the rater typed U+0020): an instrument-irrelevant class (CLAUDE.md TEST CARD C1). So:

* ``exact``    — the quote is an exact substring (checked FIRST, on the raw quote, unchanged).
* ``ws_canon`` — after mapping EVERY character with ``str.isspace()`` (U+00A0, U+202F, U+2009,
  U+3000, newline, tab, CR, ...) to U+0020 and collapsing runs to one space on BOTH sides, with the
  quote's leading/trailing whitespace stripped, the quote is a substring.

NOTHING else is normalised: no case folding, no NFKC, no punctuation / quote-mark / dash / ellipsis
folding, no homoglyph folding, and whitespace that is ABSENT on one side is not invented. An empty
or whitespace-only quote never matches.

:func:`locate_quote` returns the span in the ORIGINAL text, so the fold can emit the SOURCE-verbatim
substring as the judgment's quote — the gold loader and the live adapter verify
``canon[char_start:char_end] == quote`` (``src/km/evalx/goldset.py``), so the rater's own spelling
must never be written at those offsets. Pure: no database, no model, no network.
"""

from __future__ import annotations

from typing import Literal

__all__ = ["MatchMode", "count_quote", "locate_quote", "quote_in_text", "quote_match"]

MatchMode = Literal["exact", "ws_canon"]


def _canon(text: str) -> tuple[str, list[int], list[int]]:
    """``text`` with every whitespace run as ONE U+0020, plus per-canonical-char ORIGINAL [start, end)."""
    out: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    i, n = 0, len(text)
    while i < n:
        if text[i].isspace():
            j = i
            while j < n and text[j].isspace():
                j += 1
            out.append(" ")
            starts.append(i)
            ends.append(j)
            i = j
        else:
            out.append(text[i])
            starts.append(i)
            ends.append(i + 1)
            i += 1
    return "".join(out), starts, ends


def _canon_quote(quote: str) -> str:
    return " ".join(quote.split())


def locate_quote(quote: str | None, text: str | None) -> tuple[int, int, MatchMode] | None:
    """First occurrence of ``quote`` in ``text`` as ``(start, end, mode)`` in ORIGINAL offsets, else None."""
    if not quote or not str(quote).strip():
        return None
    quote, text = str(quote), str(text or "")
    offset = text.find(quote)
    if offset >= 0:
        return offset, offset + len(quote), "exact"
    cq = _canon_quote(quote)
    ct, starts, ends = _canon(text)
    ci = ct.find(cq)
    if ci < 0:
        return None
    # cq is stripped, so its first and last characters are non-space and map one-to-one
    return starts[ci], ends[ci + len(cq) - 1], "ws_canon"


def quote_match(quote: str | None, text: str | None) -> MatchMode | None:
    """``"exact"`` / ``"ws_canon"`` / None — which path (if any) finds the quote."""
    span = locate_quote(quote, text)
    return None if span is None else span[2]


def quote_in_text(quote: str | None, text: str | None) -> bool:
    """True iff the quote is an exact substring, or one up to whitespace codepoints and run length."""
    return locate_quote(quote, text) is not None


def count_quote(quote: str | None, text: str | None) -> int:
    """Occurrences (non-overlapping) — exact if the quote occurs exactly, else whitespace-canonical."""
    if not quote or not str(quote).strip():
        return 0
    quote, text = str(quote), str(text or "")
    if quote in text:
        return text.count(quote)
    return _canon(text)[0].count(_canon_quote(quote))
