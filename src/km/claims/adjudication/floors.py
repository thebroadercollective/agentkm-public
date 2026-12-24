"""The certified merge-side floors, in src (RS-5 §1, D-IMPL-200).

`f8-attempt2` — STAGE-1 CERTIFIED (D-IMPL-198) — declares
``merge_floors = ["M3_zero_claim_side_no_identity", "M6_single_token_containment"]``.
Until now those predicates existed only in `eval/tools/candidate_floors.py`, reachable
only through the candidate-loop seam, which `run_campaign` refuses with ``apply=True`` —
so **production had no M3** (addendum:10675). This module is the promotion: the same two
predicates, byte for byte, wired to `verdict.MergeFloor`.

Two rules this file exists to keep:

* **the eval registry is NOT edited.** `candidate_floors.py`'s sha ``7b5f10d1fca3493f`` is
  the attempt-2 predicate pin, journaled in the gold manifest header. The port is guarded
  by `inspect.getsource` equality in
  `tests/unit/claims/test_adjudication_floors.py`, so the pin never has to move;
* **the label is the floor's own NAME.** `adjudication_replay._adapt` (:139-155) wraps a
  boolean eval predicate and emits ``floor.floor_id`` — which, for a parameterless spec,
  IS the name (`candidate_floors.resolve_floor:267-284`). Emitting the same string here is
  what makes a production stream's ``override`` column the certified stream's.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from km.claims.adjudication import verdict as V
from km.claims.adjudication.signal_class import _tokens

#: Label namespaces EMITTED into ``DecisionRecord.override`` by a seam, the verifier or a
#: production guard — never resolvable as a registry floor. Mirrors
#: ``candidate_floors.RESERVED_LABEL_PREFIXES`` (:264) so a config that lists one gets the
#: same category error on both sides of the tree.
RESERVED_LABEL_PREFIXES: tuple[str, ...] = ("M0_", "M4_", "M5_", "M7_", "M8_", "M9_")


def m3_zero_claim_side_no_identity(
    features: Any,
    left_name: str = "",  # noqa: ARG001 - registry contract
    right_name: str = "",  # noqa: ARG001
) -> bool:
    """One side carries ZERO claims and no deterministic identity signal.

    The mechanism report's 6/6 floor (option 1b/1c): five of the six false merges have a
    zero-claim provisional side whose description was extracted from the other entity's own
    sentence, so the pack's evidence asserts co-reference by construction. With no
    name-equality, no shared alias and no shared identifier, nothing deterministic supports
    the merge and the only voice arguing for it is contaminated evidence.

    Cost, disclosed: 12 of 48 correct confident merges diverted on the s40b stream.
    """
    zero_side = min(int(features.left_claims), int(features.right_claims)) == 0
    identity = (
        bool(features.name_equal)
        or bool(features.alias_intersection)
        or bool(features.identifier_overlap)
    )
    return zero_side and not identity


def m6_single_token_containment(
    features: Any,  # noqa: ARG001 - see m1
    left_name: str,
    right_name: str,
) -> bool:
    """One side normalizes to a SINGLE token that is a strict subset of the other's.

    The session-43 diagnostic-sitting FM class (decision packet §1/§2): catches
    «latency»↔«Latency / E2E» and «V90»↔«turbiny 3 MVt (V90)» at a measured cost of
    2 accept-fires / 23 reject-fires on the 270 gold and 16 of 492 winner merges at
    slice volume (coverage 0.8307 → 0.8253). The multi-token contained shape (Japan
    Times ↔ Japan Times Online) is deliberately excluded — blanket containment
    measured 4:1 adverse (12 correct demoted per 3 caught); that shape rides the
    containment-gated hypernym verifier instead.
    """
    lt, rt = set(_tokens(left_name)), set(_tokens(right_name))
    if not lt or not rt or lt == rt:
        return False
    return (lt < rt and len(lt) == 1) or (rt < lt and len(rt) == 1)


#: The RAW boolean predicates, by name. Kept addressable so the byte-identity tests can
#: reach them and so a future floor is added in exactly one place.
MERGE_FLOOR_PREDICATES: dict[str, Callable[[Any, str, str], bool]] = {
    "M3_zero_claim_side_no_identity": m3_zero_claim_side_no_identity,
    "M6_single_token_containment": m6_single_token_containment,
}


def _labelled(name: str, fn: Callable[[Any, str, str], bool]) -> V.MergeFloor:
    """Wrap a boolean predicate into ``verdict.MergeFloor``'s LABEL protocol.

    Mirrors ``adjudication_replay._adapt`` (:139-155). ``None``, not ``False``, when the
    floor does not fire: ``verdict._merge_floor`` keys on truthiness and then VALIDATES
    the label, so a bare ``False`` would read as "did not fire" by luck rather than by
    contract.
    """

    def _floor(features: Any, left_name: str = "", right_name: str = "") -> str | None:
        return name if fn(features, left_name, right_name) else None

    _floor.__name__ = name
    return _floor


#: name -> ``verdict.MergeFloor``. THE registry ``CampaignConfig.merge_floors`` resolves
#: against. Exactly the two floors the certified configuration declares — a third would be
#: a configuration change and therefore a `scoring_sha` change (`certified.py`).
MERGE_FLOORS: dict[str, V.MergeFloor] = {
    name: _labelled(name, fn) for name, fn in MERGE_FLOOR_PREDICATES.items()
}


def floors_from_names(names: Sequence[str]) -> tuple[V.MergeFloor, ...]:
    """Resolve declared floor names, IN ORDER, into the ``decide(merge_floors=…)`` tuple.

    Order is the caller's and is NOT sorted: floors are not mutually exclusive and a
    shifting attribution would make the OI-173 disclosure counts incomparable run to run
    (the same reason ``verdict._reject_floor`` fixes its order).

    Unknown names RAISE and reserved demotion labels raise a DIFFERENT error, exactly as
    the eval registry does: a typo and a category error are not the same mistake, and a
    config that quietly ran unfloored would be a lie about what the plane is.
    """
    out: list[V.MergeFloor] = []
    for raw in names or ():
        name = (raw or "").strip()
        if name.startswith(RESERVED_LABEL_PREFIXES):
            raise ValueError(
                f"{name!r} is a reserved demotion label, not a registry floor: "
                f"{RESERVED_LABEL_PREFIXES} are labels EMITTED into DecisionRecord.override "
                "by the replay seam probe (M0), the F3 distinction seam inside "
                "verdict.decide (M4), the F4 swap verifier (M5), the hypernym stage (M7) "
                "and the production merge guards in verdict.merge_guard (M8/M9); "
                f"known floors {sorted(MERGE_FLOORS)}"
            )
        if name not in MERGE_FLOORS:
            raise KeyError(
                f"unknown merge floor {name!r}; known {sorted(MERGE_FLOORS)}. A config "
                "scored without its declared floor is not the configuration that was "
                "certified."
            )
        out.append(MERGE_FLOORS[name])
    return tuple(out)


__all__ = [
    "MERGE_FLOORS",
    "MERGE_FLOOR_PREDICATES",
    "RESERVED_LABEL_PREFIXES",
    "floors_from_names",
    "m3_zero_claim_side_no_identity",
    "m6_single_token_containment",
]
