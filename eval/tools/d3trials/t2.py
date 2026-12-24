"""Trial 2 (plan step F-T2): the relevance re-judge of sub-floor passages on broad questions.

Card: docs/plans/session-142/d3/TEST-CARD-T2-relevance.md. Pack SUBFLOOR-BROAD-v1 (GOLD-SPECS.md section 4): one
(broad question, sub-floor passage) pair per item, graded 0 to 3; relevant = grade 2 or 3; the cluster is the
question. Two splits, DEV and HELD-OUT, fixed in the pack by a seeded hash of the question id before any answer.

State (card section 2): JSON with ``question`` and ``passage`` (the whole chunk text), in that key order. The variant
slice sends the two keys in the other order. Row: ``p`` = P(yes); ``rerank`` = km-rerank's score of the pair when the
pack carries one (optional field ``rerank``; it feeds report-only lines only, and the readers never saw it).
"""

from __future__ import annotations

from collections.abc import Mapping

from d3trials.contract import Answer, Plane, Question, State
from d3trials.spec import Item, Row, TrialSpec, diagnostics, number


def state(item: Item) -> State:
    return {"question": item["question"], "passage": item["passage"]}


def variant(
    st: State, questions: Mapping[str, Question], plane: Plane
) -> tuple[State, Mapping[str, Question]]:
    if not isinstance(st, dict):
        raise ValueError("t2: the state is an object")
    return dict(reversed(list(st.items()))), questions


def row(item: Item, answers: Mapping[str, Answer]) -> Row:
    return {
        "id": item["id"],
        "cluster": item["cluster"],
        "lang": item["lang"],
        "cls": "pair",
        "grade": item["grade"],
        "gold": int(item["grade"] >= 2),
        "p": number(answers["rel"].p_yes, "rel: no P(yes)"),
        # km-rerank's score of the pair, when the pack carries it (report-only lines of card T2 section 4)
        "rerank": None if item.get("rerank") is None else float(item["rerank"]),
        **diagnostics(answers),
    }


def item_check(item: Item) -> str | None:
    g = item["grade"]
    if isinstance(g, bool) or g not in (0, 1, 2, 3):
        return f"grade {g!r} is not 0 to 3"
    rr = item.get("rerank")
    if rr is not None and (isinstance(rr, bool) or not isinstance(rr, int | float)):
        return f"rerank {rr!r} is not a number"
    return None


SPEC = TrialSpec(
    trial="T2",
    card="docs/plans/session-142/d3/TEST-CARD-T2-relevance.md",
    card_stamp="5d93bc75a576",
    pack_name="SUBFLOOR-BROAD-v1",
    site="src/km/retrieval/tier3.py",
    splits=("dev", "heldout"),
    langs=("en", "ru", "zh", "es", "fa"),
    item_fields=("cluster", "grade", "question", "passage"),
    variant_note="the question and passage keys of the state sent in the other order",
    state=state,
    variant=variant,
    row=row,
    item_check=item_check,
)
