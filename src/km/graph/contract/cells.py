"""THE CELL OF A LANGUAGE AND OF A PAIR (interface I-f, first part; CONTRACT-K3 3.8; DESIGN-KG r1.5 1.5.1 THE CELL OF A
JOIN and 1.5.6's table; KG-REQ r2.3.2 4.0 LANGUAGES and TWO KEYS; R-147-46 rows 1-5, R-147-104).

Closed lookups over ruled data, no I/O. Three lanes call them: L2 (the admission ledger's cell; the cell of a hand-over
pair), L3b (the generators' rows; V-CELL) and L3a (the decision's cell). They sit in the contract, not in L3a's
package, because L2 and L3b need them before L3a merges. Lane L3a owns the TABLE the cells key: modes
([graph.merge.cells.<cell>], read through km.graph.contract.levers), gate rows (km.adjudication_gates) and
CELL_CERTIFICATES. A change of the mapping goes through lane L1 (a language enters a cell by a ruling only).

THE LANGUAGE OF AN ENTITY is the ENTITY-TO-CELL RULE's (KG-REQ 4.0: the language holding most of its claims, counting
only codes that have a cell of their own), computed by lane L2's admission and kept on the row's latest
km.admission_ledger entry (`language`, `cell`). An UNASSIGNED entity is written with the language 'und'.
"""

from __future__ import annotations

__all__ = ["OWN_CELL_LANGUAGES", "P_LATIN_LANGUAGES", "admit_cell_of", "merge_cell_of"]

#: The languages with a cell of their own (the cell id is the language code).
OWN_CELL_LANGUAGES: tuple[str, ...] = ("en", "ru", "zh", "fa", "es", "ar")
#: R-147-46 row 2: ONE pooled cell, 'p_latin', for SAME-LANGUAGE pairs of each of the six.
P_LATIN_LANGUAGES: tuple[str, ...] = ("de", "pt", "it", "fr", "ca", "eu")

#: The cross cells (the unordered pair of languages -> the cell). Every other pair of two languages has NO cell.
_CROSS: dict[frozenset[str], str] = {
    frozenset(("en", "ru")): "latn_cyrl",
    frozenset(("en", "zh")): "x_zh",
    frozenset(("en", "fa")): "x_fa",
    frozenset(("en", "es")): "x_latin",
    **{frozenset(("en", lang)): "x_latin" for lang in P_LATIN_LANGUAGES},
}


def admit_cell_of(language: str) -> str:
    """The ADMIT cell of one language (total): its own, 'p_latin', or 'other' (R-147-46 row 4: every other code,
    'mixed' and 'und' among them)."""
    if language in OWN_CELL_LANGUAGES:
        return language
    return "p_latin" if language in P_LATIN_LANGUAGES else "other"


def merge_cell_of(language_a: str, language_b: str) -> str | None:
    """The MERGE cell of a pair, in either order, or ``None`` when the pair has no cell (V-CELL refuses it, counted):
    a pair across two non-English languages, ru-zh, ru-fa and zh-fa among them. Two sides of ONE language take that
    language's cell ('other' for a code of row 4)."""
    if language_a == language_b:
        return admit_cell_of(language_a)
    return _CROSS.get(frozenset((language_a, language_b)))
