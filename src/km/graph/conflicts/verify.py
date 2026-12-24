"""D-3, THE VERIFIER (DESIGN-KG 1.8.1; R-116-21's pinned question; P-1 SERVE SCREEN): a model reads the pairs code could
not type, each statement WITH its passage, and answers GENUINE, NOT (with a class) or CANNOT TELL; for two wordings
also whether they name one property (1.7, PL-4).

REPLICATES are reconciled as the adjudication plane does: every replicate must say the same, else CANNOT TELL. The second
one is given the two statements the other way round (the entity plane's F4 verifier does): asked twice in one order at
temperature 0, a model says the same twice. No answer and no class depends on the order. An
answer that does not parse is no answer. GENUINE on two wordings needs SAME property from every replicate.

THE SERVE. One endpoint: the phase-resolved generation endpoint (``km.common.config.generate_model``); its engine-reported
root is read before the first call and recorded on every act. A root that cannot be read, or is not the one the cell's
certificate names, takes NO verdict: the pair is held and owed a re-run. There is no bypass.

COST AND WIDTH. Calls carry the purpose ``conflict_verify`` and their cell as the unit (A-6), state ``enable_thinking``
(PLANE.16), are cache-busted (OI-57) and fan out to the dispatcher's cap (OI-390); each still self-admits.

Worker threads do model I/O only. This file is part of ``plane.config_sha``: an edit of the prompt voids every
certificate."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ValidationError

from km.graph.conflicts import classes as K

__all__ = [
    "REPLICATES",
    "Question",
    "Statement",
    "Verdict",
    "ask_all",
    "messages",
    "reconcile",
    "screen",
]

REPLICATES = 2
MAX_TOKENS = 400
#: Characters of a passage sent with its statement, the statement in the middle.
PASSAGE_CHARS = 3000
QUOTE_CHARS = 800
VALUE_CHARS = 200

SYSTEM = """You compare two statements that a program extracted from documents. Both are about the same thing. For each \
you get the property it states, its value, its conditions, the words it was taken from and the passage around them.

Question 1, the property. Do the two statements speak of the same property of the same thing? Answer "yes", "no" or \
"unclear". Two wordings, or two languages, can name one property.

Question 2, the conflict. Can both statements be true of the same subject under the same conditions?
- "not": yes, both can be true. Say why, with one class:
  "C-PREC" the same value, rounded or stated at another precision or in another unit;
  "C-SAME" the same statement twice;
  "C-SCOPE" other conditions: another model, variant, part, place, method or case;
  "C-TIME" another time, with nothing saying that one value replaced the other;
  "C-MULTI" the property takes several values at once;
  "C-GEN" a general rule beside one particular case;
  "C-PROP" two different properties.
- "genuine": no, they cannot both be true. This includes a later statement that replaces an earlier one.
- "cannot_tell": the passages do not show which. Do not guess a condition the passages do not state.

Read the passages: the conditions are often there and not in the quoted words. Passages may be in any language; a \
difference of language is no evidence either way. Do not judge which statement is right, newer or more reliable.

Answer with one JSON object and nothing else:
{"same_property": "yes" | "no" | "unclear", "verdict": "genuine" | "not" | "cannot_tell", "class": one class or null}"""


class LLM(Protocol):
    def generate(self, messages: list[dict], **kw: Any) -> str: ...


@dataclass(frozen=True)
class Statement:
    wording: str
    value: str
    conditions: dict
    modality: str
    polarity: str
    quote: str
    passage: str


@dataclass(frozen=True)
class Question:
    key: str
    cell: str
    a: Statement
    b: Statement
    #: the two sit in one PROPERTY CLASS already (population): "unclear" then reads yes; a plain "no" still stands
    one_property: bool = True


@dataclass(frozen=True)
class Verdict:
    """``verdict`` is a km.graph.contract.vocab.VERIFIER_VERDICTS word, or None: no usable answer (``failed``)."""

    verdict: Literal["genuine", "not", "cannot_tell"] | None
    machine_class: str | None = None
    same_property: Literal["yes", "no", "unclear"] = "unclear"


class _Reply(BaseModel):
    same_property: Literal["yes", "no", "unclear"]
    verdict: Literal["genuine", "not", "cannot_tell"]
    # the wire name of the class field is a Python keyword
    model_config = {"extra": "ignore"}


def _parse(raw: str | None) -> Verdict | None:
    """One reply, or None. The outermost braces are read, so a fenced answer passes."""
    m = re.search(r"\{.*\}", raw or "", flags=re.DOTALL)
    if m is None:
        return None
    try:
        body = json.loads(m.group(0))
        got = _Reply.model_validate(body)
    except (json.JSONDecodeError, ValidationError):
        return None
    cls = body.get("class")
    if got.verdict == "not":
        return Verdict("not", cls, got.same_property) if cls in K.CLASS_TEXT else None
    return Verdict(got.verdict, None, got.same_property)


def reconcile(answers: Sequence[Verdict | None], *, one_property: bool = False) -> Verdict:
    """One verdict from the replicates (module docstring)."""
    if len(answers) != REPLICATES or any(a is None for a in answers):
        return Verdict(None)
    got = [a for a in answers if a is not None]
    prop = got[0].same_property if len({a.same_property for a in got}) == 1 else "unclear"
    if one_property and prop == "unclear" and all(a.same_property != "no" for a in got):
        prop = "yes"
    if prop == "no":
        return Verdict("not", K.C_PROP, "no")
    if len({a.verdict for a in got}) != 1:
        return Verdict("cannot_tell", None, prop)
    if got[0].verdict == "not":
        classes = {a.machine_class for a in got}
        if K.C_PROP in classes:  # a class that contradicts the property answer beside it
            return Verdict("cannot_tell", None, prop)
        # both say "no conflict" and differ only in why: the first replicate's class stands
        return Verdict("not", got[0].machine_class, prop)
    if got[0].verdict == "genuine" and prop != "yes":
        return Verdict("cannot_tell", None, prop)
    return Verdict(got[0].verdict, None, prop)


def _window(passage: str, quote: str) -> str:
    """The part of a passage around its quote."""
    if len(passage) <= PASSAGE_CHARS:
        return passage
    at = max(0, passage.find(quote))
    start = max(
        0, min(at - (PASSAGE_CHARS - len(quote[:QUOTE_CHARS])) // 2, len(passage) - PASSAGE_CHARS)
    )
    return passage[start : start + PASSAGE_CHARS]


def messages(q: Question) -> list[dict]:
    def one(s: Statement) -> dict[str, Any]:
        return {
            "property": s.wording[:VALUE_CHARS],
            "value": s.value[:VALUE_CHARS],
            "conditions": s.conditions,
            "kind": s.modality,
            "polarity": s.polarity,
            "words": s.quote[:QUOTE_CHARS],
            "passage": _window(s.passage, s.quote),
        }

    body = {"statement_1": one(q.a), "statement_2": one(q.b)}
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": json.dumps(body, ensure_ascii=False)},
    ]


def ask(llm: LLM, q: Question, *, model: str) -> Verdict:
    """Both replicates of one question. An OUTAGE or TIMEOUT is re-raised (the job re-queues free and pauses like any
    other, R-122-21); any other failure is no answer."""
    from km.claims.adjudication.campaign import NO_CACHE
    from km.common.gateway_ledger import PURPOSE_CONFLICT_VERIFY, purpose, request_unit
    from km.common.llm import thinking_kwargs
    from km.orchestrator.outage import is_free

    answers: list[Verdict | None] = []
    turned = replace(q, a=q.b, b=q.a)
    with purpose(PURPOSE_CONFLICT_VERIFY), request_unit(f"conflict:{q.cell}"):
        for n in range(REPLICATES):
            try:
                raw = llm.generate(
                    messages(turned if n % 2 else q),
                    model=model,
                    max_tokens=MAX_TOKENS,
                    temperature=0.0,
                    extra_body={**NO_CACHE, **thinking_kwargs(False)},
                )
            except Exception as exc:  # noqa: BLE001 - a content failure holds the pair, never the job
                if is_free(exc):
                    raise
                raw = None
            answers.append(_parse(raw))
    return reconcile(answers, one_property=q.one_property)


def ask_all(
    llm: LLM,
    questions: Sequence[Question],
    *,
    model: str,
    width: int | None = None,
    heartbeat: Callable[[], None] | None = None,
) -> dict[str, Verdict]:
    """``question key -> verdict``, fanned out to the running dispatcher's cap."""
    from km.common.bounded_run import default_width
    from km.common.fanout import run_fanout

    if not questions:
        return {}
    k = min(len(questions), default_width([model], requested=width).k)
    got = run_fanout(questions, lambda q: ask(llm, q, model=model), k=k, on_tick=heartbeat)
    return {q.key: v for q, v in zip(questions, got, strict=True)}


def screen(endpoint: str, *, get: Any = None) -> str | None:
    """The weights root STATED for ``endpoint`` (campaign.read_serve_roots: the endpoint -> model record, no engine
    read; owner R-147-263 / R-147-264), or None when none is stated."""
    from km.claims.adjudication.campaign import SERVE_ROOT_UNREADABLE, read_serve_roots

    root = read_serve_roots([endpoint], get=get).get(endpoint)
    return None if not root or root == SERVE_ROOT_UNREADABLE else root
