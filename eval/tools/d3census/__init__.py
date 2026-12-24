"""The d3 pre-reset census tools (session 142, plan lanes F-CENSUS and F-GOLD-C; design:
docs/plans/session-142/d3/CENSUS-DESIGN.md).

Four record reads and one reading rule, none of which calls a model:

    ledger          read A1  the gateway ledger: calls, tokens and seconds per decision site
    journals        read A2  the adjudication campaign journals: parse losses and what the second vote bought
    store           reads A3 and B1  the working database, bounded and read-only — MUST PRECEDE THE WAVE 10 RESET
    figures_frame   read B2  the per-figure sampling frame of the labelled figure census, its seeded draw and kit
    figure_score    the reading rule of the labelled figure census (rater round 9)

Every tracked output carries counts and code-shaped tokens only; per-document rows and crop paths go to a
``local-only`` directory beside the output. A malformed record is counted and never stops a read (registry row
OI-903).
"""

from __future__ import annotations

import re

#: what a printed token may look like: a model name, a purpose, a stage, a reason code, a campaign id, a file name
CODE = re.compile(r"^[A-Za-z0-9_./@+-]{1,96}$")
#: printed in place of any value that is not a code-shaped token (so no free text can reach a tracked file)
NON_CODE = "non-code"


def code(value: object) -> str:
    """``value`` when it is a code-shaped token, ``""`` when it is absent, else :data:`NON_CODE`."""
    if value is None or value == "":
        return ""
    if isinstance(value, str) and CODE.match(value):
        return value
    return NON_CODE


def whole(value: object) -> int | None:
    """``value`` as a non-negative whole number, ``0`` when absent, ``None`` when it is anything else."""
    if value is None:
        return 0
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, float) and value >= 0 and value.is_integer():
        return int(value)
    return None
