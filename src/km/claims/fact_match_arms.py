"""Known-worse ARMS for the W1 matcher's construct check (d) (OI-487, lane M plan M1/M3 B4).

Pure, seeded corruptions of :class:`km.claims.fact_match.Side` rows. Two families:

* ROTATION within one passage / candidate list (t1diag's construction) — reported, not gated: on
  real chunks whose claims share an entity it under-corrupts (lane M probe p15: the entity changes
  on only 0.5945 of candidates);
* FOREIGN replacement — the field is taken from a row of a DIFFERENT document and is guaranteed to
  differ (normalised) from the original: the GATED arm of bar B4.

Plus ``num_x10`` (the first numeral multiplied by ten; ``None`` when the value has no digit, it reads zero, or its
separator is followed by exactly three digits), ``quote_shift`` (the quote moved to a span of the same passage that
overlaps neither row — the anchor's own corruption, session-109 lane M E-5) and ``drop50`` (a consumer-level arm:
meaningless per pair).
"""

from __future__ import annotations

import random
import re
from collections.abc import Sequence
from dataclasses import replace
from typing import Literal

from km.claims.fact_match import FactMatchError, Side, _norm, _spans

Field = Literal["entity", "attribute", "value"]
_ATTR = {"entity": "entity", "attribute": "attribute", "value": "value_raw"}


def rotate(sides: Sequence[Side], field: Field) -> list[Side]:
    """Each row takes the NEXT row's ``field`` (cyclic). Fewer than 2 rows: unchanged copies."""
    attr = _ATTR[field]
    if len(sides) < 2:
        return list(sides)
    vals = [getattr(s, attr) for s in sides]
    new = vals[1:] + vals[:1]
    return [replace(s, **{attr: v}) for s, v in zip(sides, new, strict=True)]


def foreign(
    s: Side,
    field: Field,
    *,
    pool: Sequence[tuple[str, Side]],
    doc_id: str,
    rng: random.Random,
) -> Side:
    """``s`` with ``field`` replaced by the same field of a pool row from ANOTHER document whose
    normalised value differs. Refuses when no such row exists (never a silent no-op arm)."""
    attr = _ATTR[field]
    mine = _norm(getattr(s, attr))
    cands = [p for d, p in pool if d != doc_id and _norm(getattr(p, attr)) != mine]
    if not cands:
        raise FactMatchError(f"foreign arm: no {field} from another document in the pool")
    return replace(s, **{attr: getattr(rng.choice(cands), attr)})


_NUM = re.compile(r"(\d+)(?:([.,])(\d+))?")


def num_x10(s: Side) -> Side | None:
    """The FIRST numeral of the value multiplied by ten, re-rendered in place ("0.5 kW" -> "5 kW", "0,05" -> "0,5",
    "10.5" -> "105", "12" -> "120"); the decimal separator (``.`` or ``,``) is kept. ``None`` when the value has no
    digit or its first numeral is zero — a zero times ten is the same number, never a corruption (session-109 lane M
    Fable r1 MAJOR-3: appending a digit to a leading all-zero run left the value unchanged)."""
    m = _NUM.search(s.value_raw or "")
    if m is None:
        return None
    whole, sep, frac = m.group(1), m.group(2), m.group(3)
    if int(whole) == 0 and not (frac and int(frac)):
        return None
    if frac is not None and len(frac) == 3:
        # Fable r2 NIT-1: "1,000" / "1.000,5" read as a thousands group OR a decimal; no in-place rendering is x10
        # under both readings, so the arm is not applicable rather than mint a malformed number
        return None
    if frac:
        new_whole, new_frac = (whole + frac[0]).lstrip("0") or "0", frac[1:]
        rendered = new_whole + (sep + new_frac if new_frac else "")
    else:
        rendered = whole + "0"
    return replace(s, value_raw=s.value_raw[: m.start()] + rendered + s.value_raw[m.end() :])


_SENTENCE = re.compile(r"[^.!?。！？\n]+[.!?。！？]?")
MIN_SHIFT_CHARS = 10


def quote_shift(s: Side, text: str, *, avoid: Sequence[Side], rng: random.Random) -> Side | None:
    """``s`` with its quote replaced by a sentence of ``text`` that overlaps no located span of ``s`` or of any row in
    ``avoid`` (entity, attribute and value kept). ``None`` when no such sentence of at least ``MIN_SHIFT_CHARS``
    non-space characters exists — never a silent no-op arm. Seeded by ``rng``."""
    taken = [sp for row in (s, *avoid) for sp in _spans(row, text)]
    cands: list[str] = []
    for m in _SENTENCE.finditer(text or ""):
        frag = m.group(0).strip()
        if len("".join(frag.split())) < MIN_SHIFT_CHARS:
            continue
        lo = m.start() + (len(m.group(0)) - len(m.group(0).lstrip()))
        hi = lo + len(frag)
        if any(a < hi and lo < b for a, b in taken):
            continue
        if frag not in cands:
            cands.append(frag)
    if not cands:
        return None
    return replace(s, quote=rng.choice(sorted(cands)), span=None)


def drop50[T](items: Sequence[T]) -> list[T]:
    return list(items[::2])
