"""PREREG-cv Rev 3 — the GRADER switch of the governed keep/cut reading (A1, OI-537). Pure; no model calls.

Owner R-136-20: the grader is Opus 5.5 (``claude-opus-5-5``), not Fable 5.1; its readings are labelled Opus-graded,
never "fable-silver". Owner R-136-21 (amends R-136-20's stop rule): if the Opus grader's noise, measured on the
STORE-W re-pilot refresh, drops the re-run C4 decisiveness simulation below the R-129-13 floor at n 80 — P(same
verdict) >= 0.95 AND P(correct decisive verdict) >= 0.95 under BOTH known-better and known-worse — the grader REVERTS
to Fable 5.1 (``claude-fable-5-1``) with no re-ask, using the Fable noise input option A was simulated with; only if
the Fable reading ALSO misses the floor is the owner re-asked. Owner R-136-26: that floor (C4 and this grader test)
counts BY ACTION — keep / cut (CUT and CUT-HARM) / leave as is (INCONCLUSIVE); the strict four-label P_SAME is
report-only beside it. ``select_grader`` takes the two per-VERDICT tables (KEEP / CUT / CUT-HARM / INCONCLUSIVE
probabilities, known-better and known-worse) per grader and builds the action reading itself through
``C4Reading.from_verdict_probs``; it REFUSES anything else — a pre-computed ``C4Reading`` (e.g. one built from strict
figures through the public constructor) or a partial table — so the decision is never read off a hand-built reading.
The registered pre-tag re-run (a1r3_c4_action.py) builds its floor line through the same ``from_verdict_probs`` and
``FLOOR``, and ``claimvalue/grader_decision.py`` parses that output's per-verdict tables into ``select_grader``.

ONE pinned switch: ``PINNED_GRADER``. Changing it is a reviewed commit (the R-136-21 fallback included), and every
grading kit / fold records ``stamp()`` so the reading's instrument label names the grader that produced it.
Rater confinement is a TOOL property: each grader is dispatched only as its installed ``.claude/agents/`` type with
tools Read, Write (the controller installs the type; this module only names it).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import NamedTuple

#: R-129-13 C4 / R-127-4 floor, read on all four numbers of a C4 reading.
FLOOR = 0.95
#: R-136-26: the floor counts by action.
FLOOR_METRIC = "action"
OWNER_RE_ASK = "OWNER-RE-ASK"
VERDICTS = ("KEEP", "CUT", "CUT-HARM", "INCONCLUSIVE")


@dataclass(frozen=True)
class Grader:
    key: str
    model: str
    agent_type: str
    instrument_label: str
    tools: tuple[str, ...] = ("Read", "Write")


GRADERS: dict[str, Grader] = {
    "opus-5-5": Grader("opus-5-5", "claude-opus-5-5", "oi537-grader-opus", "opus-5-5-graded"),
    "fable-5-1": Grader("fable-5-1", "claude-fable-5-1", "oi537-grader-fable", "fable-5-1-graded"),
}
#: R-136-20: Opus 5.5 grades the governed reading.
PINNED_GRADER = "opus-5-5"
#: R-136-21: the one registered fallback.
FALLBACK = {"opus-5-5": "fable-5-1"}


class UnknownGrader(KeyError):
    """A grader name outside the registry (a model id is not a registry key)."""


def resolve(key: str) -> Grader:
    try:
        return GRADERS[key]
    except KeyError:
        raise UnknownGrader(f"unknown grader {key!r}; registered: {sorted(GRADERS)}") from None


def stamp(key: str = PINNED_GRADER) -> dict[str, str]:
    """The instrument stamp a grading kit summary and the fold record (``instrument_label`` names the reading)."""
    g = resolve(key)
    return {
        "grader": g.key,
        "model": g.model,
        "agent_type": g.agent_type,
        "instrument_label": g.instrument_label,
        "c4_floor_metric": FLOOR_METRIC,
    }


def _actions(p: Mapping[str, float]) -> dict[str, float]:
    if not isinstance(p, Mapping) or set(p) != set(VERDICTS) or abs(sum(p.values()) - 1.0) > 1e-9:
        raise ValueError(f"need P over exactly {VERDICTS} summing to 1, got {p}")
    return {"keep": p["KEEP"], "cut": p["CUT"] + p["CUT-HARM"], "leave": p["INCONCLUSIVE"]}


class C4Reading(NamedTuple):
    """One C4 simulation reading at the ruled configuration (option A, n 80), BY ACTION (R-136-26): P(same action) and
    P(correct action) under known-better (correct = keep) and known-worse (correct = cut)."""

    psame_better: float
    psame_worse: float
    correct_better: float
    correct_worse: float

    def passes_floor(self) -> bool:
        return all(x >= FLOOR for x in self)

    @classmethod
    def from_verdict_probs(
        cls, better: Mapping[str, float], worse: Mapping[str, float]
    ) -> C4Reading:
        ab, aw = _actions(better), _actions(worse)
        return cls(
            psame_better=sum(x * x for x in ab.values()),
            psame_worse=sum(x * x for x in aw.values()),
            correct_better=ab["keep"],
            correct_worse=aw["cut"],
        )


Tables = tuple[Mapping[str, float], Mapping[str, float]]


def _reading(tables: object, who: str) -> C4Reading:
    """The ONLY way select_grader obtains a reading: a (known-better, known-worse) pair of per-verdict tables."""
    if isinstance(tables, C4Reading) or not (
        isinstance(tables, tuple)
        and len(tables) == 2
        and all(isinstance(x, Mapping) for x in tables)
    ):
        raise TypeError(
            f"select_grader({who}): pass the (known-better, known-worse) per-verdict tables, never a pre-built "
            f"C4Reading or a strict figure (R-136-26 counts by action; got {type(tables).__name__})"
        )
    return C4Reading.from_verdict_probs(tables[0], tables[1])


def select_grader(opus: Tables, *, fable: Tables | None) -> str:
    """R-136-21 read BY ACTION (R-136-26): Opus if its re-run's action reading clears the floor; else Fable (no re-ask) if
    Fable's does; else the owner is re-asked. ``fable`` is required whenever Opus misses (the fallback is decided on its
    own reading). Both arguments are per-verdict table pairs; anything else refuses (TypeError)."""
    if _reading(opus, "opus").passes_floor():
        return "opus-5-5"
    if fable is None:
        raise ValueError(
            "Opus missed the C4 floor: the Fable fallback needs its own C4 reading (R-136-21)"
        )
    return FALLBACK["opus-5-5"] if _reading(fable, "fable").passes_floor() else OWNER_RE_ASK
