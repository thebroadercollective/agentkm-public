"""OI-192 — WHAT INSTRUMENT lit or failed a ``km.strata_gates`` cell, as a declared vocabulary.

**Owner ruling (session 67, 2026-09-04; D-IMPL-240 row A4):** a Fable-silver real-corpus
reading MAY light a cell, *with the trust column recorded on the row and rendered by
``km status``*. D-IMPL-224 stands unchanged — Fable-silver is never human truth — and this
column is the honesty mechanism that lets both be true at once.

The vocabulary is ORDERED, weakest first, and the order is load-bearing:
``km.claims.spot_check.write_gate_rows`` refuses an upsert that would LOWER a cell's
recorded trust, so a silver run can never overwrite a ``human-gold`` row under the same
primary key (the promotion-side twin of the demotion instrument's first-class refusal).

The words themselves are pinned to the ``strata_gates_trust_vocab`` CHECK constraint in
``migrations/0041_strata_gates_margin_trust.sql`` by
``tests/unit/claims/test_strata_trust.py::test_vocabulary_matches_migration_check`` — the
module and the DDL cannot drift.

Reading the labels, for an operator:

``seed-unevidenced``
    ``km strata seed`` — the OI-66 walk seed. Thirteen of its sixteen rows carry NO
    measurement at all (NULL/NULL posture rows): a deliberate, revertible suspension of
    invariant 5. Never cite these as "the strata passed".
``T1-transferred``
    A W2 SYNTHETIC gold reading transferred onto a real corpus. This is what every gate row
    on live ``km`` is today (OI-182/192, trust ``T1-transferred (known-weak)``): a lit cell
    is *not* evidence that the stratum's extractions are good.
``fable-silver-real``
    A Fable-silver real-corpus reading (D-IMPL-240 A4). Machine reference, real documents —
    stronger than transferred synthetic, and still NEVER human truth (D-IMPL-224).
``human-gold``
    Real human gold (OI-15/25). The only instrument read for a language trusted by ruling, for
    text that names no single language and for a script that is not built (``km.claims.strata``).
"""

from __future__ import annotations

from enum import StrEnum

__all__ = [
    "LABELS",
    "TRUST_ORDER",
    "Trust",
    "at_least",
    "coerce",
    "rank",
]


class Trust(StrEnum):
    """The recorded instrument behind a gate row, weakest to strongest."""

    SEED = "seed-unevidenced"
    T1 = "T1-transferred"
    SILVER_REAL = "fable-silver-real"
    HUMAN_GOLD = "human-gold"


#: Weakest -> strongest. The ONE place the ordering lives.
TRUST_ORDER: tuple[Trust, ...] = (Trust.SEED, Trust.T1, Trust.SILVER_REAL, Trust.HUMAN_GOLD)

#: Operator-facing labels — the spelling ``km status`` / ``km strata show`` / the D-IMPL text
#: use, so nobody invents a second one for the same instrument.
#:
#: Scope, stated because round 1's comment here overclaimed it (review F4): these are the
#: labels for a ``km.strata_gates`` row's trust column. Eval-side scripts carry their OWN
#: trust prose for their own artefacts — ``eval/tools/tg4_s52_compare.TRUST_CAVEAT`` (a
#: paragraph, not a label) and ``eval/tools/ocr_silver_align.TRUST_LABEL`` (``Fable-silver
#: (machine, OCR)``, a DIFFERENT instrument: OCR transcription, not extraction) — and are
#: deliberately not re-pointed here. Only a script that labels a gate ROW should import this.
LABELS: dict[Trust, str] = {
    Trust.SEED: "seed-unevidenced (no evidence at all)",
    Trust.T1: "T1-transferred (known-weak)",
    Trust.SILVER_REAL: "Fable-silver (machine, real-corpus)",
    Trust.HUMAN_GOLD: "human gold",
}


def rank(trust: Trust | str) -> int:
    """Position in :data:`TRUST_ORDER` (0 = weakest)."""
    return TRUST_ORDER.index(coerce(trust))


def coerce(trust: Trust | str) -> Trust:
    """Accept either the enum or its stored string; raise on anything else.

    Raising rather than defaulting is the point: a trust value the vocabulary does not know
    is a bug, and silently mapping it to the weakest member would hide the CHECK constraint's
    job in Python.
    """
    if isinstance(trust, Trust):
        return trust
    try:
        return Trust(str(trust))
    except ValueError as exc:
        known = ", ".join(t.value for t in TRUST_ORDER)
        raise ValueError(f"unknown trust {trust!r}; the vocabulary is: {known}") from exc


def at_least(a: Trust | str, b: Trust | str) -> bool:
    """True iff ``a`` is at least as strong an instrument as ``b``."""
    return rank(a) >= rank(b)
