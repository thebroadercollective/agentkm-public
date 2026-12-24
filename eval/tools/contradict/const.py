"""Pinned constants of the CONTRADICT kit: what CARD-CONTRADICT r1 sections 2-4 and 10, PREREG sections 1, 3, 6 and
KIT-PLAN r1 sections 3 and 6 fix. Nothing here is a token figure or a corpus count."""

from __future__ import annotations

from typing import Final

CARD_REV: Final = "CARD-CONTRADICT-r1"
PREREG_REV: Final = "PREREG-CONTRADICT-r1"
KIT_REV: Final = "contradict-kit-r1"


class Refused(RuntimeError):
    """A registered refusal: the step stops and returns to the controller; nothing half-written is read."""


# --- boxes (CARD 2) -------------------------------------------------------------------------------------------------
#: the kinds compared at the return (R-147-287 O-3), in the plane's own vocabulary (km.graph.conflicts.mask.KINDS)
KINDS: Final = ("number", "date", "code", "yes_no")
#: kind -> the stored value type the plane reads it from
VALUE_TYPE: Final = {
    "number": "quantity",
    "date": "date",
    "code": "identifier",
    "yes_no": "boolean",
}
WAVE1_LANGS: Final = ("en", "ru")
CENSUS_PAIRS: Final = (("en", "ru"), ("en", "zh"), ("en", "fa"))
WAVE2_LANGS: Final = ("zh", "fa", "es")
LANGS_ALL: Final = ("en", "ru", "zh", "fa", "es")

# --- case classes (CARD 3) ------------------------------------------------------------------------------------------
GENUINE: Final = ("G-PLAIN", "G-SCOPED", "G-LEAD", "G-EVID")
LOOK: Final = ("L-PREC", "L-SAME", "L-SCOPE", "L-TIME", "L-MULTI", "L-GEN", "L-PROP", "L-WORDS")
#: CARD 3: a class with no form for a kind goes to the substitute fixed here, before authoring, never after a result
SUBSTITUTE: Final = {("yes_no", "L-PREC"): "L-SAME", ("code", "L-PREC"): "L-WORDS"}
#: genuine split per box by the S-1 row (CARD 3 and 4: 32 = 12/8/8/4; 60 = 22/15/15/8)
GENUINE_SPLIT: Final = {
    32: (("G-PLAIN", 12), ("G-SCOPED", 8), ("G-LEAD", 8), ("G-EVID", 4)),
    60: (("G-PLAIN", 22), ("G-SCOPED", 15), ("G-LEAD", 15), ("G-EVID", 8)),
}
RESERVE_SHARE: Final = 0.10  # ceil(10 %) of the box cases (CARD 4)
CENSUS_PER_KEY: Final = 10  # 5 genuine + 5 look-alike a (pair, kind) (CARD 3)
TB_CASES: Final = 24
TE_CASES: Final = 30
#: T-E drill material per language (15 a language = 30). PINNED HERE by the kit (CARD 3 names the drills, not their
#: split): drills.py (owed, P1) maps each drill to written material; generic genuine material serves T-S8's parts, undo,
#: removal, C-0, C-4, C-5 and N6; the four named shapes need their own text.
TE_DRILLS_PER_LANG: Final = (
    ("generic-genuine", 9),
    ("value-in-words", 2),
    ("must-not-replace", 2),
    ("lead-a", 1),
    ("lead-b", 1),
)
#: T-B three-document cases a language (24 = 12 en + 12 ru), kinds round-robin: a kit choice, flagged
TB_PER_LANG: Final = 12

# --- the canary (CARD 10) -------------------------------------------------------------------------------------------
#: the two look-alikes of each kind a language: every class once a language; L-PREC lands on number so no substitute
#: fires in the canary (the "once each" of CARD 10 holds)
CANARY_LOOK: Final = {
    "number": ("L-PREC", "L-SAME"),
    "date": ("L-SCOPE", "L-TIME"),
    "code": ("L-MULTI", "L-WORDS"),
    "yes_no": ("L-GEN", "L-PROP"),
}
CANARY_GENUINE: Final = ("G-PLAIN", "G-SCOPED")
CANARY_TB_PER_LANG: Final = 2
CANARY_TE_PER_LANG: Final = (("value-in-words", 1), ("must-not-replace", 1))
CANARY_AUTHOR_SHARD: Final = 10
CANARY_KEYER_SHARD: Final = 8
#: CARD 10 stop rule: author and keyer disagree on genuine against not-genuine in this many of the 32 box-type cases
CANARY_SPLIT_STOP: Final = 3

# --- seats (CARD 3, LANE.16) ----------------------------------------------------------------------------------------
AUTHOR_AGENT: Final = "contradict-author-opus"
KEYER_AGENT: Final = "contradict-keyer-opus"
SEAT_MODEL: Final = "claude-opus-5-6"
SEAT_EFFORT: Final = "high"  # R-147-304

# --- the size answers (CARD 4, 9; PREREG 6): n and cut a line, a closed table read by its option letter --------------
#: S-1 FINDS: MET when shown >= cut of n
S1: Final = {"a": (32, 22, 0.80, 0.50), "b": (60, 43, 0.80, 0.60)}
#: S-2 ALARMS: WITHIN when shown <= cut of the first n reached
S2: Final = {"a": (40, 2, 0.02, 0.15), "b": (56, 3, 0.02, 0.15)}
#: S-3 SET ASIDE: MET when set aside <= cut of the first n keyed-genuine formed plants
S3: Final = {"a": (32, 2, 0.02, 0.20), "b": (40, 2, 0.02, 0.15), "c": (93, 4, 0.02, 0.10)}

# --- the trace (CARD 5) ---------------------------------------------------------------------------------------------
STAGES: Final = {
    1: "fact not stored",
    2: "advisory",
    3: "held language",
    4: "property name not canonical",
    5: "two entries",
    6: "value stored as text",
    7: "one value group",
    8: "two properties not put beside each other",
    9: "compared: equal or no verdict by rule",
    10: "guard",
    11: "gate dark",
    12: "set aside by code",
    13: "verifier NOT / CANNOT TELL / failed",
    14: "held",
    15: "shown",
    16: "PARTIAL under a cap",
    17: "superseded",
}
REACHED_FROM: Final = 7  # E-2: both facts stored, not advisory, on one entry in one property class
FORMED_FROM: Final = 9  # E-3: the candidate step formed the pair
OUTCOMES: Final = ("SHOWN", "SET_ASIDE", "HELD", "NONE")

# --- hashing (PREREG 1) ---------------------------------------------------------------------------------------------
SLOT_ORDER_PREFIX: Final = "CONTRADICT-r1|slot|"
PLANT_ORDER_PREFIX: Final = "CONTRADICT-TC-r1|plant|"
LOOK_ORDER_PREFIX: Final = "CONTRADICT-TC-r1|look|"

# --- staging (KIT-PLAN 3, LANE.14) ----------------------------------------------------------------------------------
HEADROOM: Final = 1.25
BMAX_FACTOR: Final = 2.0
MAX_UNITS: Final = 40
REFIT_FACTOR: Final = 1.5
#: the canary's own ceiling before any fit exists (gradekit.shard_budget's measured context ceiling)
CANARY_BYTE_BUDGET: Final = 580_000

# --- the meter (KIT-PLAN 4, CARD 10) --------------------------------------------------------------------------------
#: the design's sizing rate (W-2's measured tokens a case, DESIGN 6): a case above twice the upper end is CARRIED into
#: O-4b (never a stop, CARD 10). Not a reviewed figure; used only for that comparison.
DESIGN_RATE_PER_CASE: Final = (3_782, 4_281)
THIRD_FLOOR: Final = 0.15
#: NOTE: CARD 10 / KIT-PLAN 6 say "16 look-alikes a language"; the canary's composition gives 8 look-alikes (and 8
#: genuine) a language. The meter reads the look-alike units it is given and never pins 16 (flagged to the controller).
