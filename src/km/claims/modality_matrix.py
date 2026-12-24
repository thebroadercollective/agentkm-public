"""Modality-pair contradiction classification — addendum §5 #6, implemented exactly.

Classifies a pair of claim modalities into a tension type. The matrix is symmetric and
total; ``hard`` is reserved for authoritative-vs-authoritative pairs (protects the FR-E3
burn-in precision gate), and the closure rule means an added modality value can never
silently manufacture hard tensions.

Pinned precedence (Wave 1 plan, Task 1):

1. ``scope_compatible=False`` -> ``"scope_mismatch"`` (before any modality logic);
2. ``bounds_exceeded=True`` AND exactly one side is ``principle`` AND the other side is
   in {requirement, specification, observation} -> ``"bounds_anomaly"`` (otherwise the
   flag is ignored — e.g. principle x principle stays ``hard``, projection pairs stay
   ``semantic_advisory``);
3. named matrix rows (below);
4. closure: any unlisted pair -> ``"semantic_advisory"``, never ``"hard"``.
"""

from __future__ import annotations

TENSION_TYPES = (
    "hard",
    "requirement_gap",
    "governance",
    "scope_mismatch",
    "bounds_anomaly",
    "semantic_advisory",
)

#: Instance-plane modalities eligible for the bounds_anomaly shape (principle x one of these).
_INSTANCE_PLANE = frozenset({"requirement", "specification", "observation"})

#: Named rows of the addendum-#6 matrix, keyed by the unordered modality pair.
#: (projection x anything is handled as a guard — it names every pair containing projection.)
_NAMED_ROWS: dict[frozenset[str], str] = {
    frozenset({"specification"}): "hard",
    frozenset({"requirement"}): "hard",
    frozenset({"requirement", "specification"}): "requirement_gap",
    frozenset({"requirement", "observation"}): "requirement_gap",
    frozenset({"specification", "observation"}): "requirement_gap",
    frozenset({"observation"}): "semantic_advisory",
    frozenset({"decision", "requirement"}): "governance",
    frozenset({"decision", "specification"}): "governance",
    frozenset({"decision"}): "governance",
    frozenset({"finding"}): "hard",
    frozenset({"principle"}): "hard",
    frozenset({"finding", "principle"}): "hard",
}

_CLOSURE_DEFAULT = "semantic_advisory"


def classify_pair(
    modality_a: str,
    modality_b: str,
    *,
    scope_compatible: bool = True,
    bounds_exceeded: bool = False,
) -> str:
    """Classify a modality pair into a tension type (member of ``TENSION_TYPES``).

    Symmetric in ``modality_a``/``modality_b``; total over arbitrary strings via the
    closure rule. See module docstring for the pinned precedence.
    """
    if not scope_compatible:
        return "scope_mismatch"

    pair = frozenset({modality_a, modality_b})
    if (
        bounds_exceeded
        and "principle" in pair
        and len(pair) == 2  # exactly one side is principle...
        and len(pair & _INSTANCE_PLANE) == 1  # ...and the other is instance-plane
    ):
        return "bounds_anomaly"

    if "projection" in pair:
        return "semantic_advisory"

    return _NAMED_ROWS.get(pair, _CLOSURE_DEFAULT)
