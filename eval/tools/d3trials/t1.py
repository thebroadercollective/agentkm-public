"""Trial 1 (plan step F-T1): the citation clear before the external check.

Card: docs/plans/session-142/d3/TEST-CARD-T1-citation.md. Pack CITE-CAL-v1 (GOLD-SPECS.md section 3): one cited
answer sentence per item with EVERY block it cites, whole. Two splits: DEV (stage A) and HELD-OUT (stage B); the
held-out leg runs only on a stage-A fit on the grid (driver), and the size of stage B's natural-unsupported class
is the controller's to compute before stage B is built (d3card.t1_stage_b_natural), not this harness's.

State (card section 2): JSON with ``question``, ``answer_sentence`` and ``cited_passages`` (id, title, full text),
in that key order; a passage is never trimmed. The variant slice sends the cited passages in reversed order.
Row: ``p`` = P(S), "fully supported".
"""

from __future__ import annotations

from collections.abc import Mapping

from d3trials.contract import Answer, Plane, Question, State
from d3trials.spec import Item, Row, TrialSpec, Unscorable, diagnostics, number

SUPPORTED = "supported"
UNSUPPORTED = ("clause_fused", "natural_unsupported", "number_swap", "cite_swap")


def state(item: Item) -> State:
    return {
        "question": item["question"],
        "answer_sentence": item["answer_sentence"],
        "cited_passages": [
            {"id": p["id"], "title": p["title"], "text": p["text"]} for p in item["cited_passages"]
        ],
    }


def variant(
    st: State, questions: Mapping[str, Question], plane: Plane
) -> tuple[State, Mapping[str, Question]]:
    if not isinstance(st, dict):
        raise ValueError("t1: the state is an object")
    return {**st, "cited_passages": list(reversed(st["cited_passages"]))}, questions


def row(item: Item, answers: Mapping[str, Answer]) -> Row:
    a = answers["support"]
    if "S" not in a.probabilities:
        raise Unscorable("support: no P(S)")
    return {
        "id": item["id"],
        "cluster": item["cluster"],
        "lang": item["lang"],
        "cls": item["cls"],
        "gold": item["gold"],
        "p": number(a.probabilities["S"], "support: P(S)"),
        **diagnostics(answers),
    }


def item_check(item: Item) -> str | None:
    cls = item["cls"]
    if cls != SUPPORTED and cls not in UNSUPPORTED:
        return f"cls {cls!r} is not a class of the card"
    if item["gold"] != (1 if cls == SUPPORTED else 0):
        return f"gold {item['gold']!r} does not follow class {cls!r}"
    ps = item["cited_passages"]
    if not isinstance(ps, list) or not ps:
        return "cited_passages is empty"
    if any(not isinstance(p, dict) or not {"id", "title", "text"} <= set(p) for p in ps):
        return "a cited passage lacks id, title or text"
    return None


SPEC = TrialSpec(
    trial="T1",
    card="docs/plans/session-142/d3/TEST-CARD-T1-citation.md",
    card_stamp="ba4f03fefe7c",
    pack_name="CITE-CAL-v1",
    site="src/km/retrieval/post_checks.py + src/km/api/verify.py",
    splits=("dev", "heldout"),
    langs=("en", "ru", "zh", "es", "fa"),
    item_fields=("cluster", "cls", "gold", "question", "answer_sentence", "cited_passages"),
    variant_note="the cited passages sent in reversed order",
    state=state,
    variant=variant,
    row=row,
    item_check=item_check,
)
