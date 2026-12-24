"""The served-path seam (DESIGN-OI1165 r1 section 4.1): the ONLY place the convask kit calls the turn code.

POST /ask with ``[conversation].enabled`` on runs ``km.api.ask._conversation_ask``: the config is the toml merged with
the ``km.config`` table (``_effective_cfg``), step 0 (``begin_turn``) runs before the stream opens, then the worker
calls ``execute_turn`` with FIVE non-None callbacks (stream, progress, reasoning, interpretation, notice). A non-None
stream callback changes the wire request (``_conv_generate`` streams; ``run_turn`` bare sends the plain request,
F4 / F19). This module reproduces that call shape, with no HTTP layer:

  served_cfg(engine, cfg)  the route's config: ``effective_config`` over the clone's ``km.config`` rows, corpus plane
                           only (DV-4); returns the merged Config and a record (rows merged, the merged dict's sha256,
                           the un-merged client config's sha256). The model CLIENT is built from the UN-merged config,
                           as the route's ``request_llm`` does (F2, r1 m4); only the turn receives the merged one.
  served_turn(...)         begin_turn then execute_turn with the route's keyword set (pinned against the route's source
                           by a test: ROUTE_BEGIN_KEYWORDS / ROUTE_EXECUTE_KEYWORDS), every callback a counting sink
                           (the stream sink keeps the draft). The pause disposition (4.2, EVAL.33): a paused follow-up
                           is re-sent ONCE with ``topic_switch_choice="continue"`` (the branch a user who stays in the
                           thread gets); a second pause, or a pause on a first turn, raises :class:`ServedPause`.
  served_title(...)        the route's parallel title call, made AFTER the turn with the same client; never applied
                           (the conversation row is not retitled). Conversation leg only (single-question mode makes
                           no title call, 7.2).

Stated deviations from the route (4.3; on every run.json): DV-1 no admission slot (the driver bounds itself at the
tightest engine cap); DV-2 no SSE framing, no HTTP auth (a fixed evaluation user owns the clone's conversations); DV-3
the title runs after its turn, not beside it; DV-4 corpus plane only; DV-5 the gateway cache is busted on every call
(EVAL.18); DV-6 the phase is set to retrieval for the leg's process only.
"""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from convask.calls import canonical_sha
from km.conversation.turn import begin_turn, execute_turn

SEAM_VERSION = "convask-served-v1"

#: The keyword arguments ``_conversation_ask`` passes to ``begin_turn`` (after engine, cfg) and to ``execute_turn``
#: (after engine, cfg, llm, start); the pin test reads both the route's source and this module's and fails when the
#: sets differ (DESIGN-OI1165 4.4 r1 m4: a new route input the script leaves at its default changes no recorded call).
ROUTE_BEGIN_KEYWORDS: frozenset[str] = frozenset(
    {
        "user",
        "conversation_id",
        "user_text",
        "action",
        "retry_of",
        "answer_language_choice",
        "topic_switch_choice",
    }
)
ROUTE_EXECUTE_KEYWORDS: frozenset[str] = frozenset(
    {"stream_cb", "progress_cb", "reasoning_cb", "interpretation_cb", "notice_cb"}
)

DEVIATIONS: dict[str, str] = {
    "DV-1": "no admission slot: the driver bounds itself at the tightest engine cap (PLANE.06, PLANE.13)",
    "DV-2": "no SSE framing, no HTTP auth: a fixed evaluation user owns the clone's conversations",
    "DV-3": "the title call runs after its turn, not beside it (conversation leg only)",
    "DV-4": "corpus plane only (no personal store)",
    "DV-5": "the gateway response cache is busted on every call (EVAL.18)",
    "DV-6": "the phase is retrieval for the leg's process only (KM_SYSTEM_PHASE); production's key is untouched",
}


class ServedPause(RuntimeError):
    """A turn paused twice, or a pause on a first turn: an error row, never an answer."""


class ServedPlaneError(RuntimeError):
    """The seam runs on the corpus plane only (DV-4)."""


@dataclass
class Sinks:
    """The five route callbacks as counting sinks (the stream sink keeps the draft and the first-delta time)."""

    clock: Callable[[], float] = time.perf_counter
    draft: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(
        default_factory=lambda: {
            "stream": 0,
            "progress": 0,
            "reasoning": 0,
            "interpretation": 0,
            "notice": 0,
        }
    )
    stages: list[str] = field(default_factory=list)
    reasoning_chars: int = 0
    first_delta_at: float | None = None

    def stream(self, delta: str) -> None:
        if self.first_delta_at is None:
            self.first_delta_at = self.clock()
        self.counts["stream"] += 1
        self.draft.append(delta)

    def progress(self, stage: str, extra: dict[str, Any]) -> None:
        self.counts["progress"] += 1
        self.stages.append(str(stage))

    def reasoning(self, chars: int) -> None:
        self.counts["reasoning"] += 1
        self.reasoning_chars = max(self.reasoning_chars, int(chars))

    def interpretation(self, wire: dict[str, Any]) -> None:
        self.counts["interpretation"] += 1

    def notice(self, notice: dict[str, Any]) -> None:
        self.counts["notice"] += 1


@dataclass
class ServedTurn:
    """One answered turn through the seam, plus the seam's record (no text in ``record``)."""

    outcome: Any
    start: Any
    draft: str
    record: dict[str, Any]


def _require_corpus_plane() -> None:
    from km.common.db import current_plane

    plane = current_plane()
    if plane != "corpus":
        raise ServedPlaneError(
            f"the served seam runs on the corpus plane only (DV-4); plane={plane!r}"
        )


def served_cfg(engine: Any, cfg: Any) -> tuple[Any, dict[str, Any]]:
    """The route's config (``km.api.ask._effective_cfg``) on ``engine``: the toml merged with the admin-editable
    ``km.config`` rows. Returns ``(merged Config, record)``."""
    from sqlalchemy import text

    from km.common.config import effective_config

    _require_corpus_plane()
    with engine.connect() as conn:
        rows = int(
            conn.execute(text("SELECT count(*) FROM km.config WHERE admin_editable")).scalar_one()
        )
        eff = effective_config(conn, cfg.toml)
    merged = dataclasses.replace(cfg, toml=eff)
    return merged, {
        "km_config_rows_merged": rows,
        "effective_config_sha256": canonical_sha(eff),
        "client_config_sha256": canonical_sha(cfg.toml),
    }


def _begin(
    engine: Any,
    cfg: Any,
    *,
    user: Any,
    conversation_id: UUID | None,
    user_text: str,
    action: str,
    retry_of: UUID | None,
    answer_language_choice: str | None,
    topic_switch_choice: str | None,
) -> Any:
    return begin_turn(
        engine,
        cfg,
        user=user,
        conversation_id=conversation_id,
        user_text=user_text,
        action=action,
        retry_of=retry_of,
        answer_language_choice=answer_language_choice,
        topic_switch_choice=topic_switch_choice,
    )


def _execute(engine: Any, cfg: Any, llm: Any, start: Any, sinks: Sinks) -> Any:
    return execute_turn(
        engine,
        cfg,
        llm,
        start,
        stream_cb=sinks.stream,
        progress_cb=sinks.progress,
        reasoning_cb=sinks.reasoning,
        interpretation_cb=sinks.interpretation,
        notice_cb=sinks.notice,
    )


def _once(engine: Any, cfg: Any, llm: Any, sinks: Sinks, **begin_kw: Any) -> tuple[Any, Any]:
    start = _begin(engine, cfg, **begin_kw)
    return start, _execute(engine, cfg, llm, start, sinks)


def served_turn(
    engine: Any,
    cfg: Any,
    llm: Any,
    *,
    user: Any,
    conversation_id: UUID | None,
    user_text: str,
    action: str = "ask",
    retry_of: UUID | None = None,
    answer_language_choice: str | None = None,
    clock: Callable[[], float] = time.perf_counter,
) -> ServedTurn:
    """One turn as the route runs it (begin_turn, then execute_turn with five non-None callbacks), with the pause
    disposition of 4.2. ``cfg`` is the MERGED config (:func:`served_cfg`); ``llm`` the client built from the
    un-merged one. Raises :class:`ServedPause` on a second pause or a pause on a first turn; any other exception of
    the turn propagates (the caller records an error row)."""
    _require_corpus_plane()
    action = "consolidate" if action == "consolidate" else "ask"
    paused = False
    choice: str | None = None
    t0 = clock()
    for attempt in (1, 2):
        sinks = Sinks(clock=clock)
        start, outcome = _once(
            engine,
            cfg,
            llm,
            sinks,
            user=user,
            conversation_id=conversation_id,
            user_text=user_text,
            action=action,
            retry_of=retry_of,
            answer_language_choice=answer_language_choice,
            topic_switch_choice=choice,
        )
        if not getattr(outcome, "awaiting_choice", False):
            if getattr(outcome, "answer", None) is None:
                raise ServedPause("the turn returned neither an answer nor a pause")
            t1 = clock()
            return ServedTurn(
                outcome=outcome,
                start=start,
                draft="".join(sinks.draft),
                record={
                    "seam": SEAM_VERSION,
                    "streamed": True,
                    "paused": paused,
                    "continued": choice == "continue",
                    "sends": attempt,
                    "callbacks": dict(sinks.counts),
                    "stages": list(sinks.stages),
                    "reasoning_chars": sinks.reasoning_chars,
                    "first_delta_ms": (
                        None
                        if sinks.first_delta_at is None
                        else round((sinks.first_delta_at - t0) * 1000.0, 1)
                    ),
                    "wall_ms": round((t1 - t0) * 1000.0, 1),
                },
            )
        if (
            attempt == 2
            or getattr(start, "fixed_kind", None) == "initial"
            or conversation_id is None
        ):
            raise ServedPause(
                "a second topic-switch pause"
                if attempt == 2
                else "a topic-switch pause on a first turn"
            )
        paused = True
        choice = "continue"
    raise AssertionError("unreachable")  # pragma: no cover


def served_title(llm: Any, cfg: Any, start: Any) -> dict[str, Any] | None:
    """The route's title call for a turn it would title (a new conversation's first turn): ONE generate_title with the
    same client, after the turn; the result is NOT applied. Returns ``{ok, length}`` or None when the route makes no
    title call for this turn."""
    if not ((start.created or getattr(start, "retitled", False)) and start.fixed_kind == "initial"):
        return None
    from km.conversation.title import generate_title

    try:
        title = generate_title(llm, cfg, question=start.user_text, language=start.query_language)
    except Exception as exc:  # noqa: BLE001 — a title is a convenience; the route keeps the default too
        return {"ok": False, "length": 0, "error_class": type(exc).__name__}
    return {"ok": bool(title), "length": len(title or "")}


def served_prepass(
    engine: Any,
    cfg: Any,
    llm: Any,
    *,
    user: Any,
    user_text: str,
    answer_language_choice: str | None = None,
) -> tuple[Any, bool]:
    """The exposure prepass's turn (CARD-B1-EXT 2.2, 4.2): the first turn of a new conversation exactly as
    :func:`served_turn` sends it, with a client that raises :class:`convask.calls.PrepassStop` at the answer writer's
    call (after recording the request). Numbering commits before that call, so the delivered sources are on the
    conversation's source rows. Returns ``(TurnStart, reached_writer)``: a turn with nothing to compose (an empty
    selection, a tension-only answer) answers without a writer call and returns ``reached_writer`` False. A stopped turn
    ends as a failed turn (turn_error PrepassStop), a registered write of the copy."""
    from convask.calls import PrepassStop

    _require_corpus_plane()
    start = _begin(
        engine,
        cfg,
        user=user,
        conversation_id=None,
        user_text=user_text,
        action="ask",
        retry_of=None,
        answer_language_choice=answer_language_choice,
        topic_switch_choice=None,
    )
    try:
        _execute(engine, cfg, llm, start, Sinks())
    except PrepassStop:
        return start, True
    return start, False
