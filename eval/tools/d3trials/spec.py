"""What one trial is to the harness: its card, its pack, its questions, its state, its variant and its row.

A trial module (t0, t1, t2) builds one :class:`TrialSpec`; the shared harness (pack, driver, record, score) does the
rest. The question text is never typed here: it is read from the cards' QUESTIONS-v1.json and refused unless its
stamp is the card's (each card, section 2: "A wording change is a new stamp, a new DEV fit and a new card
revision").

Two stamps, two definitions, both recorded:
  * the CARD stamp: the first 12 hex of sha256 over the canonical JSON of the trial's whole question set (sorted
    keys, ',' ':' separators, non-ASCII as written) — the value each card and QUESTIONS-v1.json print;
  * the WIRE stamp of one question (lane d3-plumb's ``decide_wire_sha256``): the full sha256 of that question's
    compact wire object in its own key order — the value a later site row would carry.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from d3trials.contract import Answer, Plane, Question, State

REPO = Path(__file__).resolve().parents[3]
#: the exact question sets of the six trials, as the cards fix them (docs/plans/session-142/d3/QUESTIONS-v1.json)
QUESTIONS_PATH = REPO / "docs/plans/session-142/d3/QUESTIONS-v1.json"
#: the cards' reference rule (each card, section 4), loaded by path in score.py and pinned by its bytes
RULE_PATH = REPO / "eval/reports/session-142/lanes/d3-cards/instrument/d3card.py"
#: sha256 of d3card.py (card T0 Rev 4 fold, lane s143-t0: T0 FORM 1 + the live T0 drift re-score; before it
#: a0b4a18c..., the bytes the cards were written against at main db42a55ae); a DEV fit records it and
#: is refused under another
RULE_SHA256 = "6adc05141bfde58b693ddc29a13c00a137111675af014df854466a15424505a8"

Item = dict[str, Any]
Row = dict[str, Any]
Questions = dict[str, dict[str, Any]]


def card_stamp(obj: Any) -> str:
    """The card's version stamp of a question set (d3card.stamp)."""
    blob = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def wire_sha256(body: Mapping[str, Any]) -> str:
    """The wire stamp of one question (d3-plumb's decide_wire_sha256 at 583b7e51a, section 9 of the signature)."""
    wire = json.dumps(dict(body), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(wire.encode("utf-8")).hexdigest()


class Unscorable(Exception):
    """An answer that lacks the number its row needs (no probability, no confidence). Counted as a request error:
    the card's guard "no request error left" covers it. Nothing is repaired."""


@dataclass(frozen=True)
class TrialSpec:
    trial: str
    #: the card, repo-relative
    card: str
    card_stamp: str
    #: the frozen pack the card names (section 5)
    pack_name: str
    #: the site the trial informs (card section 1); recorded, never imported
    site: str
    #: the splits the pack carries, DEV first; a trial without a DEV split fits nothing
    splits: tuple[str, ...]
    #: the languages the card names for its strata (section 6); every one is in the record, even with 0 rows
    langs: tuple[str, ...]
    #: the item fields a pack row must carry beyond id, split and lang
    item_fields: tuple[str, ...]
    #: the variant slice the card owes (section 4, "Variant slice owed")
    variant_note: str
    #: item -> the state sent to d3 (card section 2, "State")
    state: Callable[[Item], State]
    #: (state, questions, plane) -> the irrelevant variant of that call (the thing that must not matter); a changed
    #: question is rebuilt with the plane's own builder (the client refuses any other question type)
    variant: Callable[[State, Mapping[str, Question], Plane], tuple[State, Mapping[str, Question]]]
    #: (item, answers) -> the row the card's rule scores (d3card's row shape); raises Unscorable
    row: Callable[[Item, Mapping[str, Answer]], Row]
    #: item -> why the item is refused (its labels are not the card's), or None
    item_check: Callable[[Item], str | None]
    #: True only for a trial whose card fits on RECORDED answers of an earlier serve (T3, card section 3): a frozen
    #: fit with ``dev_source: recorded`` may then bind a held-out leg read on another serve (CROSS-SERVE, stated in
    #: the leg and the score), and only on a pack with no DEV item. Every other trial stays identity-bound.
    recorded_dev: bool = False

    @property
    def needs_fit(self) -> bool:
        return "dev" in self.splits

    @property
    def scored_split(self) -> str:
        return "heldout"


def load_questions(spec: TrialSpec) -> Questions:
    """The trial's question set from QUESTIONS-v1.json, refused unless its stamp is the card's."""
    raw = json.loads(QUESTIONS_PATH.read_text(encoding="utf-8"))
    entry = raw.get(spec.trial)
    if not isinstance(entry, dict) or not isinstance(entry.get("questions"), dict):
        raise ValueError(f"{spec.trial}: no question set in {QUESTIONS_PATH.name}")
    qs: Questions = entry["questions"]
    got = card_stamp(qs)
    if got != spec.card_stamp or entry.get("stamp") != spec.card_stamp:
        raise ValueError(
            f"{spec.trial}: question stamp {got} (file says {entry.get('stamp')}) is not the card's "
            f"{spec.card_stamp}: a changed wording needs a new card revision"
        )
    return qs


def build_questions(spec: TrialSpec, plane: Plane) -> dict[str, Question]:
    """The card's questions built with the client's own builders (yes/no or choice), in the card's order."""
    out: dict[str, Question] = {}
    for qid, q in load_questions(spec).items():
        if q["type"] == "noul":
            out[qid] = plane.yesno(q["instructions"])
        elif q["type"] == "choice":
            out[qid] = plane.choice(q["instructions"], dict(q["criteria"]))
        else:
            raise ValueError(f"{spec.trial}: question {qid} has type {q['type']!r}, not built here")
        # compared as WIRE bytes, so the option order counts (a dict comparison would not see a reordering)
        if wire_sha256(out[qid].body()) != wire_sha256(q):
            raise ValueError(
                f"{spec.trial}: the built question {qid} does not send the card's wire object"
            )
    return out


def fit_bytes(fit: Mapping[str, Any]) -> bytes:
    """The canonical bytes of a DEV fit record: what ``cli.py fit`` writes and what its sha256 pins."""
    return (json.dumps(dict(fit), ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode(
        "utf-8"
    )


def fit_sha256(fit: Mapping[str, Any]) -> str:
    return hashlib.sha256(fit_bytes(fit)).hexdigest()


def diagnostics(answers: Mapping[str, Answer]) -> dict[str, Any]:
    """The row's two diagnostics over every question of the call: the SMALLEST label mass and whether EVERY argmax
    was a label. One missing value on any question leaves the row's value missing (None): the strict guard then
    trips. Never a default."""
    lms = [a.label_mass for a in answers.values()]
    ams = [a.argmax_is_label for a in answers.values()]
    return {
        "label_mass": None if any(x is None for x in lms) else min(x for x in lms if x is not None),
        "argmax_is_label": None if any(x is None for x in ams) else all(bool(x) for x in ams),
    }


def number(x: float | None, what: str) -> float:
    if x is None or isinstance(x, bool) or not isinstance(x, int | float):
        raise Unscorable(what)
    return float(x)
