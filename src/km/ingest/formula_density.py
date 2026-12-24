"""OI-334 — the formula-markup density of a document's canonical text (W8-3 lane H).

WHY THIS EXISTS. `Probability_Review.pdf` (Stanford CS 229 probability notes) was HARD-quarantined
during E-final at `citation_fail_rate` 0.75 against the 0.50 hard ceiling: the PDF parser transcribes
the mathematics as LaTeX-ish markup (`\\Omega`, `P(A) \\ge 0`, `\\begin{...}`), the extractor quotes it
back in rendered or simplified form, and the quote then cannot match canon byte for byte. Invariant 1
held — the fail-safe did its job — but the consequence is that a legitimate formula-dense textbook is
HIDDEN rather than merely low-trust. Owner ruling 26 (D-IMPL-279) took BOTH sides: (B) a document-class
rule that degrades such a document to advisory, built DARK in W8-3 and deployed at W8-4 step 2, and (A)
a LaTeX grounding normalisation as a separate W8-4 candidate with its own effect leg.

THIS MODULE IS THE MEASUREMENT ONLY. It classifies nothing and decides nothing. The side-(B) rule that
read it was DELETED in session 123 (plan citefail R1, decision D3): R-122-13 retired the hard
CITATION_FAIL quarantine it softened, so no formula-dense document is hidden for ungrounded claims any
more. The measurement stays for R-122-12's measure-first leg ahead of side (A).

THE TOKEN SET IS PRE-REGISTERED and was fixed before the census was read (round-1 MINOR-7):
a backslash-command, inline `$…$`, the escaped `\\(` / `\\[` delimiters, and an environment opener.

⚠ AND IT IS CONTAMINATED — measured, recorded, NOT tuned after the fact. Over the frozen 671-document
store (`eval/reports/session-94/w8-3/lane-H/oi334-density-census.json`) two documents score 1.000 and
are not mathematics at all: the OI-333 JSON-API-dump artefacts, whose `\\uXXXX` escapes match the
backslash-command token on a single canon line. A **v2 token set** is pre-registered for the W8-4
reading — exclude `\\u` + four hex digits, and require at least 20 non-empty canon lines — and is
deliberately NOT applied to the W8-3 reading, because changing an instrument after seeing its output is
how a criterion stops measuring anything.
"""

from __future__ import annotations

import re

#: The PRE-REGISTERED v1 token set. Do not edit it to make a reading come out better; register a v2
#: (see the module docstring) and say which one a number was taken with.
TEX_TOKEN_RE = re.compile(r"\\[A-Za-z]+|\$[^$\n]+\$|\\\(|\\\[|\\begin\{")

#: The key `prepare_extract` writes into the document counters and the gate split reads back.
COUNTER_KEY = "formula_line_share"


def formula_line_share(canon_text: str) -> float:
    """Share of NON-EMPTY canonical lines that carry formula markup, in ``[0.0, 1.0]``.

    LINES, not characters: a formula-dense page is one where the mathematics is the structure, and a
    character ratio would be dominated by whichever line happens to be longest. Empty lines are
    excluded from both sides so a document's blank-line style cannot move the number.
    """
    lines = [ln for ln in canon_text.splitlines() if ln.strip()]
    if not lines:
        return 0.0
    return sum(1 for ln in lines if TEX_TOKEN_RE.search(ln)) / len(lines)
