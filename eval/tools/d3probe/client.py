"""The d3probe client — RE-POINTED at the shared model client (session 142, lane d3-plumb; inventory block D3-PL-7).

HISTORY. This module was the session-141 assessment's EXPLORATORY client: it called the d3 engine on its own host
and port, outside the gateway, because no gateway route existed. That was allowed for that assessment only (owner
rules R-118-26 and R-135-6: always the gateway). The owner has since created the route (R-142-14, R-142-15).

NOW. Every call here goes through ``km.common.llm.LLMClient.decide()``: the gateway path route, dispatcher admission
under the stable name, the gateway ledger, the typed response contract, and no re-send of a 4xx. This module makes no
request of its own and names no engine host. A NEW instrument should call ``LLMClient.decide()`` directly with typed
questions inside ``km.common.llm.decide_reading``; this shim exists so that the session-141 record scripts
(``eval/reports/session-141/d3``) still import and read as they did. Those scripts are RECORDS and are not re-run.

What changed for a caller of the old API:

* ``decide(state, questions, instructions=None)``: a non-empty top-level ``instructions`` is REFUSED with
  ``ValueError``. The serve answers status 400 to that field, and the shared client offers no way to send it; a
  question's task context goes inside that question's own ``instructions``.
* errors are the shared client's ``DecideError`` family, not ``RuntimeError`` strings;
* ``decide_many``: the ``workers`` argument is an upper bound only. The width is bounded by the engine's cap, read
  through ``km.common.llm.decide_width`` (never from the operator's number alone);
* ``BASE`` no longer holds an address. It is kept as a NAME because a record script imports it.

Question types: ``choice`` (criteria = {option id: description or None}), ``noul`` (yes/no; the answer ``noul`` is
P(yes)), ``score`` (criteria = ordered level labels). Every answer carries ``probabilities`` and ``confidence``;
``diagnostics`` gives ``label_mass`` and ``argmax_is_label`` per question.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from km.common.bounded_run import _fetch_dispatch_status
from km.common.config import DECIDE_ALIAS, ConfigError, load_config
from km.common.llm import (
    DecideQuestion,
    LLMClient,
    decide_choice,
    decide_score,
    decide_width,
    decide_yesno,
)

#: RETIRED. The session-141 client kept the engine's own address here; no code path reads this value any more. It is
#: kept as a name only because a session-141 record script imports it.
BASE = "retired:host-direct-d3probe"
#: The stable name the calls are admitted and booked under. The engine's own model name is configuration
#: (km.toml ``[decide].engine_model``), read by the shared client — never a constant here.
MODEL = DECIDE_ALIAS
#: The gateway-ledger purpose stamped on every call made through this shim.
PURPOSE = "d3probe"


def _make_client() -> LLMClient:
    """One shared-client instance per call (a seam: the unit tests replace it with a stub-transport client)."""
    return LLMClient(load_config(), purpose=PURPOSE)


def _dispatch_status(root: str) -> dict | None:
    """The running dispatcher's status (a seam for the unit tests)."""
    return _fetch_dispatch_status(root)


def _typed(qid: str, question: Any) -> DecideQuestion:
    """A legacy question dict -> the shared client's typed question. ``ValueError`` on anything else."""
    if isinstance(question, DecideQuestion):
        return question
    if not isinstance(question, dict):
        raise ValueError(f"question {qid!r} is not a question object")
    kind = question.get("type")
    text = question.get("instructions")
    criteria = question.get("criteria")
    if kind == "noul":
        return decide_yesno(text)
    if kind == "choice":
        if not isinstance(criteria, dict):
            raise ValueError(
                f"question {qid!r}: a choice needs criteria {{option id: description}}"
            )
        return decide_choice(text, criteria)
    if kind == "score":
        if not isinstance(criteria, list | tuple):
            raise ValueError(f"question {qid!r}: a score needs a list of level labels")
        return decide_score(text, list(criteria))
    raise ValueError(f"question {qid!r}: unknown type {kind!r}")


def decide(
    state: Any,
    questions: dict[str, dict],
    instructions: str | None = None,
    timeout: float = 300.0,
) -> dict:
    """One decide call through the shared client. Returns the engine's JSON plus ``_wall_s`` (client wall seconds).

    ``instructions`` must be empty: see the module docstring. Raises the shared client's ``DecideError`` family.
    """
    if instructions:
        raise ValueError(
            "top-level instructions are refused: the serve answers status 400 to that field — put the task "
            "context inside each question's own instructions"
        )
    typed = {qid: _typed(qid, q) for qid, q in questions.items()}
    client = _make_client()
    try:
        result = client.decide(state, typed, read_timeout_s=timeout)
    finally:
        client.close()
    out = dict(result.raw)
    out["_wall_s"] = result.wall_s
    return out


def fanout_width(workers: int) -> int:
    """The width ``decide_many`` runs at: ``workers`` bounded by the engine's cap; 1 when no cap is known.

    The cap is read through ``km.common.llm.decide_width`` (the running dispatcher and this checkout's dispatcher
    configuration), never taken from ``workers`` alone. ``ConfigError`` when ``workers`` is not a positive integer.
    """
    if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
        raise ConfigError(f"workers must be a positive integer, got {workers!r}")
    client = _make_client()
    try:
        config = client.config
    finally:
        client.close()
    return max(1, min(workers, decide_width(config, fetch=_dispatch_status).k))


def decide_many(items: list[tuple[Any, dict, str | None]], workers: int = 4) -> list[dict]:
    """Fan out (state, questions, instructions) triples, in input order, never wider than the engine's cap."""
    with ThreadPoolExecutor(max_workers=fanout_width(workers)) as ex:
        return list(ex.map(lambda t: decide(*t), items))


def choice(instructions: str, options: dict[str, str | None]) -> dict:
    return {"type": "choice", "instructions": instructions, "criteria": options}


def yesno(instructions: str) -> dict:
    return {"type": "noul", "instructions": instructions}


def score(instructions: str, levels: list[str]) -> dict:
    return {"type": "score", "instructions": instructions, "criteria": levels}
