"""The tension plane's verdict vocabulary and replicate reconciliation (PLAN row T1.1).

The model answers the REFERENT question with one of the five verdicts of the inert OI-113 producer
(``km.claims.semantic_producer.MODEL_VERDICTS`` — the same set, pinned equal by test). The engine maps
each to an ACTION, and only one action writes:

* ``contradiction``                              → KEEP   (the tension stands; nothing is written)
* ``same_statement`` / ``compatible`` / ``unrelated`` → DISMISS (the only write: ``dismissed_spurious``)
* ``underspecified``                             → ABSTAIN (nothing is written)

Replicates: every replicate must agree on the ACTION, else ABSTAIN (the worst-replicate precedent of the
entity-merge plane — a disagreement is noise, and noise never dismisses). A missing or unparsable
replicate is ABSTAIN. Every criterion downstream compares these ENUMS with an enum human verdict; no
criterion, key or vote ever compares free text (CLAUDE.md, OI-487) — ``reason`` is display-only.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

from pydantic import BaseModel, ValidationError, field_validator

VERDICT_CONTRADICTION = "contradiction"
VERDICT_COMPATIBLE = "compatible"
VERDICT_UNRELATED = "unrelated"
VERDICT_SAME_STATEMENT = "same_statement"
VERDICT_UNDERSPECIFIED = "underspecified"
MODEL_VERDICTS: frozenset[str] = frozenset(
    {
        VERDICT_CONTRADICTION,
        VERDICT_COMPATIBLE,
        VERDICT_UNRELATED,
        VERDICT_SAME_STATEMENT,
        VERDICT_UNDERSPECIFIED,
    }
)

ACTION_KEEP = "keep"
ACTION_DISMISS = "dismiss"
ACTION_ABSTAIN = "abstain"
ACTIONS: frozenset[str] = frozenset({ACTION_KEEP, ACTION_DISMISS, ACTION_ABSTAIN})

#: The pinned verdict → action map. A scoring-active field (``config.TensionConfig.scoring_config``):
#: changing it changes what the machine does, so it moves the configuration sha.
VERDICT_ACTION: dict[str, str] = {
    VERDICT_CONTRADICTION: ACTION_KEEP,
    VERDICT_SAME_STATEMENT: ACTION_DISMISS,
    VERDICT_COMPATIBLE: ACTION_DISMISS,
    VERDICT_UNRELATED: ACTION_DISMISS,
    VERDICT_UNDERSPECIFIED: ACTION_ABSTAIN,
}

REASON_MAX = 300


class ReplicateRow(BaseModel):
    """One tension's answer inside one replicate's reply. Validated at the model boundary."""

    id: str
    verdict: str
    reason: str = ""

    @field_validator("verdict")
    @classmethod
    def _known(cls, v: str) -> str:
        v = (v or "").strip().lower()
        if v not in MODEL_VERDICTS:
            raise ValueError(f"unknown verdict {v!r}")
        return v

    @field_validator("reason")
    @classmethod
    def _clip(cls, v: str) -> str:
        return (v or "")[:REASON_MAX]


_ARRAY_RE = re.compile(r"\[.*\]", flags=re.DOTALL)


def parse_reply(raw: str) -> dict[str, ReplicateRow]:
    """``{tension_id: row}`` from one reply. Invalid rows are DROPPED (their tension abstains).

    Tolerates a fenced block or prose around the array; takes the outermost ``[...]``. A reply that
    names the same id twice keeps NEITHER row — two answers for one tension is not an answer.
    """
    m = _ARRAY_RE.search(raw or "")
    if not m:
        return {}
    try:
        body = json.loads(m.group(0))
    except json.JSONDecodeError:
        return {}
    if not isinstance(body, list):
        return {}
    out: dict[str, ReplicateRow] = {}
    dup: set[str] = set()
    for item in body:
        if not isinstance(item, dict):
            continue
        try:
            row = ReplicateRow.model_validate(item)
        except ValidationError:
            continue
        if row.id in out:
            dup.add(row.id)
        out[row.id] = row
    for d in dup:
        out.pop(d, None)
    return out


def action_of(verdict: str | None) -> str:
    return VERDICT_ACTION.get(verdict or "", ACTION_ABSTAIN)


def reconcile(replicate_verdicts: Sequence[str | None], *, replicates: int) -> str:
    """The reconciled ACTION over ``replicates`` answers (``None`` = no parsable answer).

    ABSTAIN unless there are exactly ``replicates`` answers and every one maps to the same action.
    """
    if len(replicate_verdicts) != replicates or replicates < 1:
        return ACTION_ABSTAIN
    acts = {action_of(v) for v in replicate_verdicts}
    if len(acts) != 1 or None in replicate_verdicts:
        return ACTION_ABSTAIN
    return acts.pop()
