"""The closed words of the conflict plane (DESIGN-KG 1.8.1, 1.8.2; KG-REQ 4.4): the set-aside classes, the reasons a
pair is held or a tension retracted, and the class text a row the machine keeps from readers carries instead of a model
rationale. Pure data. A new word is a change of the plane's identity (``plane.config_sha``)."""

from __future__ import annotations

from typing import Final

C_PREC: Final = "C-PREC"
C_SAME: Final = "C-SAME"
C_SCOPE: Final = "C-SCOPE"
C_TIME: Final = "C-TIME"
C_MULTI: Final = "C-MULTI"
C_GEN: Final = "C-GEN"
C_PROP: Final = "C-PROP"

#: tensions.machine_class of an M-1 act. The first six are DESIGN-KG 1.8.1 D-2's, in its order. C-PROP is the property
#: question's NO (1.7 ATTRIBUTE IDENTITY: "do these two statements speak of the same property of the same thing?"),
#: which only the verifier answers: D-2 has no word for it, and without one a true NO would have to borrow a false one.
CLASS_TEXT: Final[dict[str, str]] = {
    C_PREC: "the same value at another precision",
    C_SAME: "the same statement twice",
    C_SCOPE: "another scope",
    C_TIME: "another time",
    C_MULTI: "a property that takes several values",
    C_GEN: "a general statement beside a specific one",
    C_PROP: "two different properties",
}
#: The classes code may give (D-2). The verifier (D-3) may give any of CLASS_TEXT.
CODE_CLASSES: Final = (C_PREC, C_SAME, C_SCOPE, C_TIME, C_MULTI, C_GEN)

# --- why a pair is HELD (M-5): conflict_acts.evidence.held_reason ---------------------------------------------------------
HELD_CANNOT_TELL: Final = "cannot_tell"  # the verifier's third answer, or replicates that disagree
HELD_NOT_SHOWN: Final = (
    "genuine_show_dark"  # GENUINE while the cell's ':show' gate is dark (R-147-89)
)
HELD_SERVE: Final = "serve_not_certified"  # the engine root is unreadable or not the certificate's
HELD_VERIFIER: Final = "verifier_failed"  # no usable answer (a content-class failure)
HELD_POLE_CHANGED: Final = "pole_changed"  # a statement changed between the reading and the write
HELD_GATE: Final = (
    "act_gate_dark"  # the cell's ':act' gate went dark between the reading and the write
)
HELD_LINK: Final = "link_removed"  # the property link it rested on went with its last evidence
HELD_OUTLIVED: Final = (
    "certificate_outlived"  # it was shown under a certificate its cell no longer has
)
HELD_MASK: Final = (
    "mask_key_unread"  # C-5: the gate's reading did not cover the pair's kind x languages (mask.py)
)
#: P2 of DESIGN-CONTRADICT-RETURN r1.2: the scope-key alias lever is on and a side's scope has two keys that alias together
#: (its raw scope stands): the members of one sub-group may read differently against it, so the pair is held, counted
HELD_SCOPE: Final = "scope_key_collision"
HELD_REASONS: Final = (
    HELD_MASK,
    HELD_SCOPE,
    HELD_CANNOT_TELL,
    HELD_NOT_SHOWN,
    HELD_SERVE,
    HELD_VERIFIER,
    HELD_POLE_CHANGED,
    HELD_GATE,
    HELD_LINK,
    HELD_OUTLIVED,
)
#: The holds a re-run is owed for: their row keeps ``needs_reeval`` true.
HELD_FOR_RERUN: Final = frozenset(
    {HELD_SERVE, HELD_VERIFIER, HELD_POLE_CHANGED, HELD_GATE, HELD_LINK, HELD_OUTLIVED}
)

# --- why the machine RETRACTS a tension (M-6): tensions.retracted_reason ------------------------------------------------
RETRACT_POLE_REMOVED: Final = "pole_removed"
RETRACT_PAIR_GONE: Final = "pair_no_longer_holds"
#: the same two statements are a pair a person has decided, under another row (``decided``)
RETRACT_DECIDED: Final = "decided_by_a_person"
RETRACT_REASONS: Final = (RETRACT_POLE_REMOVED, RETRACT_PAIR_GONE, RETRACT_DECIDED)


def class_rationale(ttype: str, cls: str) -> str:
    """engine_rationale (NOT NULL) of a NEW row the machine sets aside: no model call (1.8.2)."""
    return f"{ttype}: set aside by the machine ({cls}, {CLASS_TEXT[cls]})."


def held_rationale(ttype: str) -> str:
    """engine_rationale of a NEW row the machine holds. Neutral: the column is never rewritten, so it must still read
    true if the pair is shown later."""
    return f"{ttype}: two statements of one property that the machine has compared; see the two statements."
