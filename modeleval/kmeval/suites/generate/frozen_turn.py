"""One FIRST TURN of a conversation on a frozen context, through production's own turn code (OI-1165).

Every live ``/ask`` is a conversation turn: ``km.api.ask._conversation_ask`` -> ``km.conversation.turn``. The
part that talks to the model and decides what it is told is ``turn._execute``: evidence, path, the budget
split, the numbering, the prompt and message, the streamed draft, the post-checks and the one regeneration.
That function runs here as it stands. What it asks of a DATABASE goes through a few named functions, each of
which gets the ``engine`` (or something the engine gave); :func:`install` puts a switch in front of each.
Called with a :class:`FrozenStore` it answers from the item; called with anything else it is production's
function. Nothing between those calls is copied.

ANSWERED FROM THE ITEM: the point path's selection and blocks, the router's choice (an item with pages is a
synthesis turn), the synthesis context, tier 3 (not run: its map call is a secondary task), the open tensions
(none), the source numbers (1..n in the order given, as the first turn of a new conversation gets them) and
the persist, which here is the delivered artefact. The machine-written coverage line is left out: code writes
it from the rerank pool, after every check, and no model sees it.

FAIL CLOSED. A named function km no longer has refuses the run at once (:func:`install`); a store access that
is not one of them raises (:class:`NoStore`), so a turn that starts to read something new cannot pass
unnoticed.

A FIRST TURN ONLY: the pack has no earlier turn, so the interpreter, the reshape and the consolidation are
not asked.
"""

from __future__ import annotations

import functools
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from kmeval.packs import GenerateItem

_NS = uuid.UUID("0c1165f0-7a11-4b8e-9a50-000000000001")


class NoStore(RuntimeError):
    """Production's turn asked the store for something the frozen turn does not know."""


@dataclass(frozen=True)
class FrozenResult:
    """The attributes of ``hybrid.PointPathResult`` the turn code reads outside the replaced functions."""

    query: str
    query_language: str


@dataclass
class FrozenStore:
    """Stands where the turn code has its database engine."""

    blocks: list[Any]
    synth: Any
    query_language: str
    persisted: dict[str, Any] = field(default_factory=dict)

    def begin(self) -> FrozenConn:
        return FrozenConn()

    connect = begin


class FrozenConn:
    """A "connection" the replaced functions recognise; any statement on it is a defect."""

    def __enter__(self) -> FrozenConn:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        raise NoStore(f"the conversation turn used the store ({name}) in a place kmeval does not know")


# ----------------------------------------------------------------------------------------- the switches


def _number(_conn: Any, _cid: Any, _tid: Any, blocks: Any, _selected: Any, **_kw: Any) -> dict[Any, int]:
    return {ident: n for n, ident in enumerate(dict.fromkeys(blocks), start=1)}


def _persist(store: FrozenStore, _start: Any, **kw: Any) -> dict[str, Any]:
    store.persisted = kw
    return kw


def _trace(_cfg: Any, result: FrozenResult, **_kw: Any) -> Any:
    from km.retrieval.trace import TraceRecord

    return TraceRecord(
        user_id="kmeval",
        query=result.query,
        query_language=result.query_language,
        router={},
        stages={},
        selected=[],
    )


def _seams() -> list[tuple[Any, str, int | str, Callable[..., Any]]]:
    """``(module, function, which argument is the frozen thing, its frozen answer)``."""
    from km.common.degradations import retrieval as degrade
    from km.conversation import store, turn
    from km.retrieval import ask

    return [
        (turn, "_owner", 0, lambda *_a: "kmeval"),
        (turn, "_beat", 0, lambda *_a: None),
        (turn, "update_trace", 0, lambda *_a: None),
        (turn, "_persist", 0, _persist),
        (store, "lock_unfinished_turn", 0, lambda *_a: None),
        (store, "assign_numbers", 0, _number),
        (degrade, "record_warnings", "engine", lambda *_a, **_k: None),
        (ask, "point_retrieval", 0, lambda s, _c, _l, q, **_k: (FrozenResult(q, s.query_language), [])),
        (ask, "_route_decision", 0, lambda *_a: (None, None)),
        (ask, "point_blocks", 0, lambda s, _r: list(s.blocks)),
        (ask, "synthesis_context", 0, lambda s, *_a: s.synth),
        (ask, "trace_record", 1, _trace),
        (ask, "tier3_stage", 0, lambda _s, _c, _l, _r, blocks: (None, blocks, frozenset())),
        (ask, "_point_path_tensions", 0, lambda *_a: ()),
        (ask, "annotate_answer", 1, lambda _c, _r, _b, md, pc, lang, **_k: (md, lang, pc)),
    ]


_FROZEN = (FrozenStore, FrozenConn, FrozenResult)
_MARK = "_kmeval_switch"
_lock = threading.Lock()


def _switch(real: Callable[..., Any], where: int | str, frozen: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(real)
    def call(*args: Any, **kw: Any) -> Any:
        given = kw.get(where) if isinstance(where, str) else (args[where] if len(args) > where else None)
        return (frozen if isinstance(given, _FROZEN) else real)(*args, **kw)

    setattr(call, _MARK, real)
    return call


def install() -> None:
    """Put the switches in place, once a process. A function km no longer has is a refusal: kmeval is behind
    km."""
    with _lock:
        seams = _seams()
        if missing := [f"{m.__name__}.{n}" for m, n, _w, _f in seams if not callable(getattr(m, n, None))]:
            raise NoStore(f"kmeval is behind km: the conversation turn has no {missing}")
        for module, name, where, frozen in seams:
            real = getattr(module, name)
            if not hasattr(real, _MARK):
                setattr(module, name, _switch(real, where, frozen))


# --------------------------------------------------------------------------------------------- the turn


def first_turn(item: GenerateItem) -> Any:
    """The turn step 0 (``turn.begin_turn``) commits for the first question of a new conversation."""
    from km.conversation import turn

    own = item.question_language == item.target_language
    lang = turn._detect(item.question)  # noqa: SLF001 — step 0's own reading of the question's language
    return turn.TurnStart(
        conversation_id=uuid.uuid5(_NS, f"conversation|{item.item_id}"),
        trace_id=uuid.uuid5(_NS, f"turn|{item.item_id}"),
        turn_index=0,
        attempt=0,
        parent_trace_id=None,
        fixed_kind="initial",
        action="ask",
        user_text=item.question,
        query_language=lang,
        # a user picks a language only to get another one than his own; what the detector reads is
        # production's affair
        answer_language_choice=None if own else item.target_language,
        created=True,
    )


def run_first_turn(item: GenerateItem, blocks: list[Any], synth: Any, llm: Any, cfg: Any) -> dict[str, Any]:
    """The keyword arguments production persists the answer with (``turn._persist``)."""
    from km.conversation import turn
    from km.conversation.config import conversation_config

    install()
    conv = conversation_config(cfg)
    if not conv.enabled:
        raise NoStore(
            "[conversation].enabled is off in this km.toml: live answers are not conversation turns"
        )
    start = first_turn(item)
    store = FrozenStore(blocks, synth, start.query_language)
    turn._execute(  # noqa: SLF001 — execute_turn adds only the database's liveness thread and the error row
        store,
        cfg,
        llm,
        conv,
        start,
        # the route always passes these two (api/ask.py): with them the draft is streamed, as live
        stream_cb=lambda _delta: None,
        progress_cb=None,
        reasoning_cb=lambda _n: None,
        interpretation_cb=None,
    )
    return store.persisted


__all__ = ["FrozenConn", "FrozenResult", "FrozenStore", "NoStore", "first_turn", "install", "run_first_turn"]
