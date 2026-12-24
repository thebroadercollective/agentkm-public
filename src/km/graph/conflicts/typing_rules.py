"""D-2, TYPING BY CODE (DESIGN-KG 1.8.1; R-147-43 M-1): which raised pairs are not conflicts, and why. The first class
that holds, in the design's order; ``None`` = code cannot tell, the verifier is asked.

ONE ERROR IS WORSE. A genuine conflict typed away is lost to recall (R4-D2) with nobody looking, a look-alike passed on
costs one verifier call. So each rule fires only on what it can read, and a missing column never fires one:

C-PREC  ``values.same_at_other_precision``: the finer value rounds to the coarser one, within the old 5 % band; a
        partial date holds the full one.
C-SAME  one cited text: the same words quoted, or overlapping spans of one document.
C-SCOPE the scopes name different conditions (the engine's own compare, CLM.09), or admission bound the two facts to
        different versions (claims.subject_scope, DESIGN-KG 1.4).
C-TIME  the scopes name different times AND no replacement evidence stands: a later value that replaces an earlier one
        is a conflict to settle, not two times. The years of the two cited texts are not read: "1900 rpm" beside "2000
        rpm", or the editions of two standards, are no times of the two values (the verifier, which reads the passages,
        has this class too). Document dates are not read (T-0a F-2: asserted_at is ingest metadata).
C-MULTI the property takes several values by its CATEGORY (property_categories.multi_valued, lane L4's). An unmapped
        wording has no category and is never typed so (today's per-attribute cardinality filter is not used).
C-GEN   a principle or finding beside an observation or specification, unless the specific one breaks the general
        one's own bounds (``bounds_anomaly``).

T-0a (the failure-cause census) adds no class: date values the old compare could not read are now compared
(``compare.values_conflict(partial_dates=True)``), and the pair cap applies after typing. Pure."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any

from km.claims.compare import canonical_scope_key, scope_compatibility
from km.graph.conflicts import classes as K
from km.graph.conflicts.values import norm_text, same_at_other_precision

__all__ = ["Side", "type_pair"]

GENERAL = frozenset({"principle", "finding"})
SPECIFIC = frozenset({"observation", "specification"})

#: Words of a scope KEY that say its value is a time.
_TIME_WORDS = frozenset(
    "year years date dates season period time asof month quarter day edition fiscal fy decade "
    "год годы дата период сезон месяц квартал año años fecha periodo temporada jahr datum zeitraum saison "
    "année période ano data anno stagione".split()
)


_YEAR = re.compile(r"(?<!\d)(?:1[89]|20)\d{2}(?!\d)")


@dataclass(frozen=True)
class Side:
    """One statement as the typing rules read it."""

    claim_id: str
    doc_id: uuid.UUID
    value_type: str
    value_norm: Any
    value_raw: str
    modality: str
    polarity: str
    scope: dict
    subject_scope: dict | None
    quote: str
    char_start: int
    char_end: int
    multi_valued: bool | None


def _is_time_key(key: object) -> bool:
    words = re.split(r"[_\s\-]+", str(canonical_scope_key(key)).casefold())
    return bool(_TIME_WORDS & set(words))


def _split(scope: dict) -> tuple[dict, dict]:
    """``(the time part, the rest)`` of one scope."""
    t = {k: v for k, v in scope.items() if _is_time_key(k)}
    return t, {k: v for k, v in scope.items() if k not in t}


def _years(scope: dict) -> frozenset[str]:
    return frozenset(y for v in scope.values() for y in _YEAR.findall(str(v)))


def _same_statement(a: Side, b: Side) -> bool:
    qa, qb = norm_text(a.quote), norm_text(b.quote)
    if qa and qa == qb:
        return True
    return a.doc_id == b.doc_id and a.char_start < b.char_end and b.char_start < a.char_end


def _other_scope(a: Side, b: Side) -> bool:
    if a.subject_scope and b.subject_scope and a.subject_scope != b.subject_scope:
        return True
    return (
        scope_compatibility(
            _split(a.scope)[1], _split(b.scope)[1], normalize_keys=True, canon_values=True
        )
        != "comparable"
    )


def _other_time(a: Side, b: Side) -> bool:
    ta, tb = _split(a.scope)[0], _split(b.scope)[0]
    if not ta and not tb:
        return False
    got = scope_compatibility(ta, tb, normalize_keys=True, canon_values=True)
    ya, yb = _years(ta), _years(tb)
    return got == "incompatible" or bool(ya and yb and ya.isdisjoint(yb))


def type_pair(a: Side, b: Side, *, ttype: str, replaced: bool) -> str | None:
    """The set-aside class of a raised pair, or ``None``. ``replaced``: code-checked replacement evidence stands
    between the two (``evidence.find_replacement``), which bars C-TIME alone."""
    # opposite polarity over one value is the clearest conflict there is (addendum M2), never a rounding
    if a.polarity == b.polarity and same_at_other_precision(
        a.value_type, a.value_norm, b.value_norm, a.value_raw, b.value_raw, a.quote, b.quote
    ):
        return K.C_PREC
    if _same_statement(a, b):
        return K.C_SAME
    if _other_scope(a, b):
        return K.C_SCOPE
    if not replaced and _other_time(a, b):
        return K.C_TIME
    if a.multi_valued and b.multi_valued:
        return K.C_MULTI
    mods = {a.modality, b.modality}
    if ttype != "bounds_anomaly" and mods & GENERAL and mods & SPECIFIC:
        return K.C_GEN
    return None
