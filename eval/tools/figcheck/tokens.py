"""Number tokens of the figure check (PREREG P1): the plan's q07 tokenizer kept byte-for-byte, the split-token variant (a
REPORT-ONLY row) and the seeded one-digit misread (PREREG P3 A4)."""

from __future__ import annotations

import re

#: q07: a digit run with inner . , NBSP and space; separators stripped.
NUM = re.compile(r"\d(?:[\d.,  ]*\d)?")
_SEP = re.compile(r"[.,  ]")


def nums(s: str, min_digits: int = 1) -> set[str]:
    out: set[str] = set()
    for m in NUM.finditer(s):
        t = _SEP.sub("", m.group(0))
        if len(t) >= min_digits:
            out.add(t)
    return out


def nums_split(s: str) -> set[str]:
    """q07's tokens PLUS every whitespace-separated piece's tokens (a tick row "0 10 20" also yields "10", "20")."""
    out = nums(s)
    for piece in s.split():
        out |= nums(piece)
    return out


def checkable(value_raw: str) -> bool:
    return bool(nums(value_raw, 2))


def misses(value_raw: str, truth: set[str]) -> bool:
    """MISS = some checkable (>= 2-digit) token of the value is absent from the truth token set."""
    return not nums(value_raw, 2) <= truth


def perturb(tokens: set[str], char_start: int) -> str:
    """q07's seeded misread: the longest token (ties: sorted order), position (sum(ord)*7 + char_start) mod len, digit +1 mod 10."""
    tok = max(sorted(tokens), key=len)
    pos = (sum(map(ord, tok)) * 7 + char_start) % len(tok)
    return tok[:pos] + str((int(tok[pos]) + 1) % 10) + tok[pos + 1 :]


# --- PREREG-v3 V3-T: the split-thousands join (session 129; nums / nums_split above are unchanged) ----------------------

#: a piece's surrounding punctuation stripped before the digit test (the Fable v2 reading review's d_concat probe rule)
_PIECE_STRIP = "|,.;:()"
#: the longest join: a leading group + three 3-digit groups (<= 12 digits)
JOIN_MAX_GROUPS = 4


def thousands_joins(s: str) -> set[str]:
    """Numbers whose thousands groups sit in consecutive whitespace-separated pieces ("3\\n288" -> "3288"): a run of pure-digit
    pieces joins from a leading group of 1-3 digits through following groups of EXACTLY 3 digits (up to JOIN_MAX_GROUPS
    groups). A tick row ("0 10 20") never joins (its later pieces are not 3-digit groups); a non-digit piece breaks the run."""
    pieces = [p.strip(_PIECE_STRIP) for p in s.split()]
    out: set[str] = set()
    for i, lead in enumerate(pieces):
        if not (lead.isdigit() and lead.isascii() and 1 <= len(lead) <= 3):
            continue
        acc = lead
        for j in range(i + 1, min(len(pieces), i + JOIN_MAX_GROUPS)):
            grp = pieces[j]
            if not (grp.isdigit() and grp.isascii() and len(grp) == 3):
                break
            acc += grp
            out.add(acc)
    return out


def nums_join(s: str) -> set[str]:
    """PREREG-v3 truth tokens: nums_split(s) UNION thousands_joins(s)."""
    return nums_split(s) | thousands_joins(s)
