"""Trial 0 (plan step F-T0): router fallback with the vagueness flag.

Card: docs/plans/session-142/d3/TEST-CARD-T0-router.md. Pack ROUTE-LABELLED-v1 (GOLD-SPECS.md section 6): one
synthetic question per item, its gold route and scope, and km-generate's own router verdict (``kmgen_route``),
which is a FIELD OF THE PACK: gate A2 reads it, and this harness never asks km-generate. No DEV split: the answer
is the argmax and no threshold is fitted (card section 3).

State (card section 2): the user question as typed after the router's normalisation, NFC and whitespace collapse.
One request carries both questions (route and scope). The variant slice (card section 4) sends the options of each
question in the other order: reversed.

Row (d3card's T0 row): ``d3_*`` is the option the engine names, ``conf_*`` its confidence, ``second_*`` the second
largest option probability; ``p`` is the route confidence (what the drift guard moves, as the card's probes did);
the diagnostics are the worst over BOTH questions (the card's probes read the route question's only: this is
stricter, never looser).
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping

from d3trials.contract import Answer, Plane, Question, State
from d3trials.spec import Item, Row, TrialSpec, Unscorable, diagnostics, number, wire_sha256

ROUTES = ("point", "synthesis")
SCOPES = ("specific", "broad", "vague")


def state(item: Item) -> State:
    return " ".join(unicodedata.normalize("NFC", item["question"]).split())


def variant(
    st: State, questions: Mapping[str, Question], plane: Plane
) -> tuple[State, Mapping[str, Question]]:
    """The same questions with their options in reversed order, built with the client's own choice builder (the
    client refuses a question of any other type before anything is sent: probe p02 found the first version's
    wrapper refused)."""
    out: dict[str, Question] = {}
    for qid, q in questions.items():
        body = q.body()
        crit = body.get("criteria")
        if body.get("type") != "choice" or not isinstance(crit, dict):
            raise ValueError("t0: the variant reorders the options of a choice question only")
        rev = dict(reversed(list(crit.items())))
        out[qid] = plane.choice(body["instructions"], rev)
        got = out[qid].body()
        # order-sensitive: the option ORDER is the change, so it is compared as a list and as wire bytes
        if list(got.get("criteria") or {}) != list(rev) or wire_sha256(got) != wire_sha256(
            {**body, "criteria": rev}
        ):
            raise ValueError(
                f"t0: the reordered question {qid} does not carry the reversed option order and nothing else"
            )
    return st, out


def _top2(a: Answer, what: str) -> tuple[str, float, float, str]:
    """(choice, its confidence, the second largest probability, the option that holds it: the runner-up the drift
    re-score promotes when the top-two log ratio crosses 0, card Rev 4 / review MAJOR-2)."""
    if not a.choice:
        raise Unscorable(f"{what}: no choice")
    conf = number(a.confidence, f"{what}: no confidence")
    ranked = sorted(
        ((number(p, f"{what}: probability"), k) for k, p in a.probabilities.items()),
        key=lambda x: (-x[0], x[1]),
    )
    if len(ranked) < 2:
        raise Unscorable(f"{what}: fewer than two option probabilities")
    others = [x for x in ranked if x[1] != a.choice]
    runner = others[0][1] if others else ranked[1][1]
    return a.choice, conf, ranked[1][0], runner


def row(item: Item, answers: Mapping[str, Answer]) -> Row:
    d3_route, conf_route, second_route, runner_route = _top2(answers["route"], "route")
    d3_scope, conf_scope, second_scope, runner_scope = _top2(answers["scope"], "scope")
    return {
        "id": item["id"],
        "cluster": item["id"],
        "lang": item["lang"],
        "cls": item["gold_scope"],
        "gold": 1,
        "gold_route": item["gold_route"],
        "gold_scope": item["gold_scope"],
        "kmgen_route": item["kmgen_route"],
        "d3_route": d3_route,
        "conf_route": conf_route,
        "second_route": second_route,
        "runner_route": runner_route,
        "d3_scope": d3_scope,
        "conf_scope": conf_scope,
        "second_scope": second_scope,
        "runner_scope": runner_scope,
        "p": conf_route,
        **diagnostics(answers),
    }


def item_check(item: Item) -> str | None:
    if item["gold_route"] not in ROUTES:
        return f"gold_route {item['gold_route']!r} is not one of {ROUTES}"
    if item["gold_scope"] not in SCOPES:
        return f"gold_scope {item['gold_scope']!r} is not one of {SCOPES}"
    # None is allowed through: the card's trial guard kmgen_route_on_every_row trips on it at the reading
    if item["kmgen_route"] is not None and item["kmgen_route"] not in ROUTES:
        return f"kmgen_route {item['kmgen_route']!r} is not one of {ROUTES}"
    if not isinstance(item["question"], str) or not item["question"].strip():
        return "question is empty"
    return None


SPEC = TrialSpec(
    trial="T0",
    card="docs/plans/session-142/d3/TEST-CARD-T0-router.md",
    card_stamp="28033c9b661d",
    pack_name="ROUTE-LABELLED-v1",
    site="src/km/retrieval/router.py",
    splits=("heldout",),
    langs=("en", "ru", "zh", "es", "fa"),
    item_fields=("question", "gold_route", "gold_scope", "kmgen_route"),
    variant_note="the options of each question sent in another order (reversed)",
    state=state,
    variant=variant,
    row=row,
    item_check=item_check,
)
