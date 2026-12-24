"""THE MODEL TIER (DESIGN-KG 1.7 BR-OQ12-B, -C): one closed choice a property wording, among the category list's option lines
(:mod:`km.graph.properties.categories`). It asks as the labelled check's generation arm asked (CARD-PROPLABEL r1.2 7.2, 7.5;
OI-1208), so that what the check reads is what runs: a generation endpoint, up to :data:`BATCH` wordings of ONE language a
call, a guided closed answer.

km-decide IS NOT HERE. The check reads it as an arm, but no path of the product may call it before the owner rules so
(R-142-13; the census in tests/unit/test_thinking_default_pin.py). :func:`km.graph.properties.step.method_of` refuses it by
name; its asker is built and tested as a patch, to land with that ruling.

THE INPUT is the language, the normalised wording, the value type and the option lines, and nothing else: never a value,
never a passage (REVIEW-PROPS m-4: one fact's reading would be kept for every fact with that wording).

WHAT IS NOT AN ANSWER (7.5): an option outside the list, a reply of another shape, a key missing or added. A failed call is made again once, a failed key once more; then the wording has NO answer:
nothing is stored, its facts stay unmapped and visible, it is counted, and the next run asks again. An OUTAGE or TIMEOUT of
the plane is re-raised (the job re-queues free, R-122-21).

THE RESPONSE CACHE IS NEVER USED: every request carries the no-cache body (EVAL.18), counted on the request itself;
:meth:`Calls.record` says so."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from km.graph.properties.categories import OPTION_IDS, options_block
from km.graph.properties.wording import WordingKey

__all__ = [
    "BATCH",
    "DECIDE",
    "Answer",
    "Calls",
    "Mapper",
    "messages",
]

#: the decision route's stable name: refused (see above)
DECIDE = "km-decide"
#: 7.2: wordings a generation call at most, and its answer budget
BATCH = 50
MAX_TOKENS = 2048

_LANGUAGE_NAMES = {"en": "English", "ru": "Russian", "zh": "Chinese", "fa": "Persian"}

#: The frozen instruction of the generation arm; the option lines follow it.
SYSTEM = (
    "You assign property wordings to categories.\n\n"
    'A property wording is the word or phrase that names a property of a thing in a knowledge store (as "length" or '
    '"author" do). It was extracted from a document in the stated language and is shown lower-cased with spacing '
    "folded; its value type says what kind of value the facts under it carry (text, quantity, date, boolean, "
    "identifier or enum). You see no values and no examples of use.\n\n"
    "For EVERY item choose exactly ONE option id from THE OPTIONS: the category the wording belongs to, judged by its "
    "meaning from the wording and its value type alone. AMBIGUOUS, NONE_FITS and NOT_A_PROPERTY are outcomes, defined "
    "in the list; use them as defined.\n\n"
    "Answer with one JSON object that maps every item id to its option id, and nothing else.\n\n"
    "THE OPTIONS (one line each; the id is before the colon)\n"
)


class Plane(Protocol):
    """What this module asks of the stage's model client (km.common.llm.LLMClient)."""

    def generate(self, messages: list[dict], **kw: Any) -> str: ...


@dataclass(frozen=True)
class Answer:
    """``option``: one of OPTION_IDS. ``confidence``: the top option's probability where the plane reports one."""

    option: str
    confidence: float | None = None


class Calls:
    """The model calls of one run, counted on the requests themselves. Thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.made = self.uncached = 0

    def generated(self, extra_body: Mapping[str, Any]) -> None:
        cache = extra_body.get("cache")
        with self._lock:
            self.made += 1
            self.uncached += isinstance(cache, Mapping) and cache.get("no-cache") is True

    def record(self) -> dict[str, Any]:
        return {
            "generation": self.made,
            "generation_uncached": self.uncached,
            "cache_bypassed": self.made == self.uncached,
        }


def _language(code: str) -> str:
    """The check's four names; any other language by its code (its wordings are mapped, never confirmed)."""
    return _LANGUAGE_NAMES.get(code, code)


# --- the generation endpoint ------------------------------------------------------------------------------------------


def messages(keys: Sequence[WordingKey]) -> tuple[list[dict[str, str]], list[str]]:
    ids = [f"k{i + 1:02d}" for i in range(len(keys))]
    lines = [
        json.dumps(
            {
                "id": i,
                "language": _language(k.language),
                "value_type": k.value_type,
                "wording": k.norm_surface,
            },
            ensure_ascii=False,
        )
        for i, k in zip(ids, keys, strict=True)
    ]
    user = f"ITEMS ({len(keys)})\n" + "\n".join(lines) + "\n"
    return [
        {"role": "system", "content": SYSTEM + options_block()},
        {"role": "user", "content": user},
    ], ids


def _schema(ids: Sequence[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {i: {"type": "string", "enum": list(OPTION_IDS)} for i in ids},
        "required": list(ids),
        "additionalProperties": False,
    }


def _ask_once(
    llm: Plane, keys: Sequence[WordingKey], *, model: str, calls: Calls
) -> dict[WordingKey, Answer] | None:
    """One call: an answer a key (a key with none is left out), or None when the reply as a whole is none."""
    from km.claims.adjudication.campaign import NO_CACHE
    from km.common.gateway_ledger import PURPOSE_PROPERTY_MAP, purpose, request_unit
    from km.common.llm import thinking_kwargs
    from km.orchestrator.outage import is_free

    body, ids = messages(keys)
    extra = {
        **NO_CACHE,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "proplabel_map", "schema": _schema(ids), "strict": True},
        },
    }
    with purpose(PURPOSE_PROPERTY_MAP), request_unit(f"property:mapper:{model}"):
        calls.generated(extra)
        try:
            raw = llm.generate(
                body,
                model=model,
                max_tokens=MAX_TOKENS,
                temperature=0.0,
                extra_body={**extra, **thinking_kwargs(False)},
            )
        except Exception as exc:  # noqa: BLE001 - a content failure leaves the wordings unmapped, never fails the job
            if is_free(exc):
                raise
            return None
    try:
        got = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(got, dict) or set(got) != set(ids):
        return None
    return {
        k: Answer(got[i])
        for i, k in zip(ids, keys, strict=True)
        if isinstance(got[i], str) and got[i] in OPTION_IDS
    }


def _ask_batch(
    llm: Plane, keys: Sequence[WordingKey], *, model: str, calls: Calls
) -> dict[WordingKey, Answer]:
    got = _ask_once(llm, keys, model=model, calls=calls)
    if got is None:
        return _ask_once(llm, keys, model=model, calls=calls) or {}
    missing = [k for k in keys if k not in got]
    if missing:
        got |= _ask_once(llm, missing, model=model, calls=calls) or {}
    return got


def _batches(keys: Sequence[WordingKey]) -> list[list[WordingKey]]:
    out: list[list[WordingKey]] = []
    for lang in sorted({k.language for k in keys}):
        of = sorted(k for k in keys if k.language == lang)
        out += [of[i : i + BATCH] for i in range(0, len(of), BATCH)]
    return out


# --- the door ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Mapper:
    """One model tier at one endpoint NAME (R-146-14). ``method`` is what its rows carry."""

    endpoint: str

    @property
    def method(self) -> str:
        return f"mapper:{self.endpoint}"

    def ask(
        self,
        llm: Plane,
        keys: Sequence[WordingKey],
        *,
        calls: Calls,
        heartbeat: Callable[[], None] | None = None,
        width: int | None = None,
    ) -> dict[WordingKey, Answer]:
        """An answer for every key that got one, fanned out to the engine's own cap (PLANE.13)."""
        from km.common.bounded_run import default_width
        from km.common.fanout import run_fanout

        if not keys:
            return {}
        batches = _batches(keys)
        k = min(len(batches), default_width([self.endpoint], requested=width).k)
        out: dict[WordingKey, Answer] = {}
        for part in run_fanout(
            batches,
            lambda b: _ask_batch(llm, b, model=self.endpoint, calls=calls),
            k=k,
            on_tick=heartbeat,
        ):
            out |= part
        return out
