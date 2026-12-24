"""Detector D1 v2 — the FIXED ordinal-gap detector for the OI-258 re-read (R-118-12, W9-E). NOT pinned by any PREREG yet.

Defect D-3 of the session-118 reading (eval/reports/session-118/lanes/ocrref/REPORT.txt section 5): v1's `ordinal` reads the
first number of a MULTI-LEVEL heading ("19.29.2.3. Special cases", "4.2 Scope") as a list ordinal, so a clean table of contents
with nested section numbers shows non-+1 steps and flags (10 of D1's 14 false flags on untouched readable S1 pages). v2 treats a
multi-level number as NOT an ordinal (the line is a non-ordinal line for the block walk); single-level ordinals ("12.", "[7]",
"(3)") parse exactly as in v1. Everything else (block rules, D1_MIN_BLOCK, D1_MAX_GAP_LINES, D2) is v1's, unchanged.

Caveat carried from the session-118 DECISION: this fix was chosen from D1's false flags on the very frozen pages, so a guard
reading with it is NOT independent there — a confirmatory guard reading needs held-out dense-list pages.
"""

from __future__ import annotations

import re

from oi258 import detectors as _v1

D1_MIN_BLOCK = _v1.D1_MIN_BLOCK
D1_MAX_GAP_LINES = _v1.D1_MAX_GAP_LINES

#: a multi-level section number at the line start: digits, a dot, then a digit ("4.2", "19.29.2.3.")
_MULTI = re.compile(r"^\s{0,3}(?:[-*+]\s+)?\d{1,3}\.\d")


def ordinal(line: str) -> int | None:
    if _MULTI.match(line):
        return None
    return _v1.ordinal(line)


def d1_ordinal_gap(markdown: str) -> dict:
    """v1's block walk with the v2 `ordinal`. Return {"flag": bool, "blocks": n_blocks_ge_min, "faults": n_faulty_steps}."""
    blocks: list[list[int]] = []
    cur: list[int] = []
    gap = 0
    for ln in markdown.splitlines():
        if not ln.strip():
            continue
        n = ordinal(ln)
        if n is None:
            gap += 1
            if gap > D1_MAX_GAP_LINES and cur:
                blocks.append(cur)
                cur = []
            continue
        gap = 0
        if cur and n == 1:
            blocks.append(cur)
            cur = []
        cur.append(n)
    if cur:
        blocks.append(cur)
    big = [b for b in blocks if len(b) >= D1_MIN_BLOCK]
    faults = sum(1 for b in big for a, c in zip(b, b[1:], strict=False) if c != a + 1)
    return {"flag": faults > 0, "blocks": len(big), "faults": faults}
