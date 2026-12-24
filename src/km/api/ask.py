"""Ask/trace/chunk-view routes (Wave 3b Task 10; addendum M29, Design §8).

`POST /ask` runs `km.retrieval.ask.run_ask` in a worker thread and streams the
pinned SSE sequence (`meta {trace_id}` → `token {delta}`* → `final {...}`;
`error {detail}` on failure). Thread-safety per the pinned plan note: the route
captures the running loop FIRST and the worker bridges every event through
`loop.call_soon_threadsafe(queue.put_nowait, item)` into an `asyncio.Queue`
(asyncio.Queue must never be called directly from another thread). A `: ping`
heartbeat comment goes out every 15 s while composing.

OI-404 (session 106): with ``[composer].reasoning`` on, the serve streams NOTHING on the answer
channel until its reasoning trace ends (frozen reading, D-IMPL-283: run 3 TTFT p50 8.65 s against
run 2's 2.87 s), so the only thing the user saw for ~9 s was a spinner and a comment frame the
browser never surfaces. While the trace streams the route now emits
``progress {stage: "reasoning", reasoning_chars: N}`` — N is a running COUNT of trace characters,
never the trace — at most once per :data:`REASONING_PROGRESS_MIN_INTERVAL_S` (the first one at
once). Before a non-streamed regeneration it emits ``progress {stage: "revising"}``. Both are
ordinary ``progress`` frames, so the pinned sequence and every client that ignores ``progress``
are unchanged. Whether the gateway forwards the streamed trace delta at all is NOT yet read on the
live stack (``km.common.llm._consume_sse``); without it the route simply emits no ``reasoning``
frame and behaves exactly as before.

`POST /ask` is admission-controlled (OI-30 / M32): `km.retrieval.admission`
bounds concurrent compositions per process (default 2) and an over-limit ask
gets a plain **429 + `Retry-After`** before the stream opens — see that module
for why reject beats queue and how to switch. The `final` frame additionally
carries `warnings[]`, the OI-122-residual silent-degradation labels
(`km.common.degradations.retrieval`) for that answer.

`GET /derived/pages/{sha256}/{page}.png` is path-contained (Global constraint
11 / Wave-3a W-1 class): strict sha256 regex, then resolved-path containment
under `<derived>/pages/` — traversal, malformed sha and symlink escapes all 404.

`GET /documents?q=` escapes ILIKE wildcards (`\\`, `%`, `_`) with `ESCAPE '\\'`.

`GET /chunks/{chunk_id}/view` returns the citation-viewer payload; per the
pinned T5-F2 frame contract its `char_start`/`char_end` are offsets INTO the
returned excerpt (canonical slice ±400 chars), NOT canonical offsets.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, ValidationInfo, field_validator
from pydantic_core import PydanticCustomError
from sqlalchemy import text

from km.api.auth import UserCtx
from km.api.cited_pictures import (
    FIGURE_FACT_COLUMNS,
    PICTURES_KEY,
    image_scope,
    image_url,
    row_picture,
    served_pictures,
)
from km.api.deps import corpus_engine, request_engine, require_scope_user, require_user
from km.api.page_images import figure_crop_filename, resolve_page_image
from km.api.trace_access import answer_block, load_accessible_trace
from km.common import gateway_ledger
from km.common.config import Config, effective_config, generate_model
from km.common.db import current_plane
from km.common.degradations import retrieval as degrade
from km.common.llm import LLMClient, LLMError, RerankIdentityError
from km.common.spanmap import canon_paths, read_canon_file
from km.conversation.config import ConversationConfigError, conversation_config
from km.pus import scope as pus_scope
from km.retrieval.admission import ASK_ADMISSION, ask_limits
from km.retrieval.answer_language import AUTO, answer_languages_payload, supported_answer_languages
from km.retrieval.ask import run_ask
from km.retrieval.citations import cite_payload
from km.titles import overlay

router = APIRouter()
log = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 15.0
#: OI-404: the floor between two ``reasoning`` progress frames. A trace streams one delta per
#: token (hundreds per second), and the frame is a liveness signal, not a meter — one a second
#: keeps the UI visibly moving at a bounded wire cost (~9 frames on the p50 trace).
REASONING_PROGRESS_MIN_INTERVAL_S = 1.0
STAGE_REASONING = "reasoning"
EXCERPT_CONTEXT_CHARS = 400  # pinned: canonical excerpt = chunk span ± 400 chars


#: Module-level LLM client (one httpx pool per process). `request_llm` is the
#: FastAPI dependency seam — integration tests override it with a fake.
_LLM: LLMClient | None = None


def request_llm() -> LLMClient:
    """The API's long-lived LiteLLM client (dependency; tests override)."""
    global _LLM
    if _LLM is None:
        _LLM = LLMClient(_load_config(), purpose=gateway_ledger.PURPOSE_ASK)  # OI-363
    return _LLM


def _load_config() -> Config:
    # Resolved at call time through km.api.app so test monkeypatches apply
    # (same pattern as km.api.deps.request_engine).
    from km.api import app as app_module

    return app_module.load_config()


def _scoped_target(fn: Callable[[], None]) -> Callable[[], None]:
    """``fn`` as a thread target that runs under the CALLER's request plane and store (PUS-P4-H1).

    A bare ``threading.Thread`` starts in an empty context: under a personal request its ``get_engine()`` would
    return the CORPUS engine. Bound here, when the thread is created (in the request's own context)."""
    bound = pus_scope.bind_request_scope(lambda _none: fn())
    return lambda: bound(None)


def _effective_cfg(engine) -> Config:
    """App Config with the toml replaced by the config-table-merged effective view
    (retrieval.* is admin-editable — Task 12 tunes through the config table)."""
    cfg = _load_config()
    if current_plane() == "personal":
        # PUS-P4-H2: km.config is a corpus-global table (km_personal carries it EMPTY), so under a personal request
        # the merge reads the CORPUS engine, never the request's: one lever governs both planes.
        engine = corpus_engine()
    with engine.connect() as conn:
        eff = effective_config(conn, cfg.toml)
    return dataclasses.replace(cfg, toml=eff)


# --------------------------------------------------------------------- /ask


class AskRequest(BaseModel):
    #: Session 141 lane TURN (API-CONTRACT §2; DARK): ``"consolidate"`` = a consolidated turn. Declared BEFORE
    #: ``query`` so ``query``'s validator can see it (pydantic validates fields in declaration order).
    action: Literal["consolidate"] | None = None
    #: ``""`` only with ``action: "consolidate"``; any other empty query fails with today's 422 error, byte for byte
    #: (the ``string_too_short`` error ``min_length=1`` produced — pinned against the pre-lane model).
    query: str = Field(max_length=4000)
    #: Session 138 lane L-B (B4 / OI-780): ``None`` / ``"auto"`` = the query's language (today's path byte for byte);
    #: otherwise a code from GET /ask/languages — anything else is a 422 before the stream opens.
    answer_language: str | None = Field(default=None, max_length=16)
    #: Session 141 lane TURN (API-CONTRACT §2; DARK): absent + lever on = a new conversation (turn 0, initial).
    conversation_id: UUID | None = None
    #: A new attempt of that (last) turn.
    retry_of_trace_id: UUID | None = None
    #: R-141-25 (API-CONTRACT 1.5 §9): ``"continue"`` = the user chose "Continue in this thread" after a
    #: ``topic_switch_choice`` pause; the same question is then answered in this conversation.
    topic_switch_choice: Literal["continue"] | None = None

    @field_validator("query")
    @classmethod
    def _query_not_empty(cls, v: str, info: ValidationInfo) -> str:
        if len(v) < 1 and info.data.get("action") != "consolidate":
            raise PydanticCustomError(
                "string_too_short",
                "String should have at least {min_length} character",
                {"min_length": 1},
            )
        return v

    @field_validator("answer_language")
    @classmethod
    def _supported_answer_language(cls, v: str | None) -> str | None:
        if v is not None and v != AUTO and v not in supported_answer_languages():
            raise ValueError(
                f"answer_language must be 'auto' or one of {list(supported_answer_languages())}"
            )
        return v


def _conversations_enabled(cfg: Config) -> bool:
    """``[conversation].enabled`` for the single-shot routes (review F4): a malformed ``[conversation]`` section is
    logged as an error and read as lever OFF, so a typo there never takes down today's /ask, /ask/languages or
    /traces. The conversation routes themselves still refuse loudly (they call ``conversation_config`` directly)."""
    try:
        return conversation_config(cfg).enabled
    except ConversationConfigError as exc:
        log.error("[conversation] config refused; conversations treated as OFF: %s", exc)
        return False


@router.get("/ask/languages")
def ask_languages_route(user: Annotated[UserCtx, Depends(require_user)]) -> dict:
    """B4: "auto" + the supported answer languages, DERIVED in code (km.retrieval.answer_language).
    Session 141 (API-CONTRACT v1.3 §7): + ``"conversations": true`` ONLY when ``[conversation].enabled``; with the
    lever off the key is absent, so the body is today's byte for byte (the SPA reads absent as off)."""
    return answer_languages_payload(
        conversations=True if _conversations_enabled(_load_config()) else None
    )


def _sse_frame(event: str, payload: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


class ReasoningProgress:
    """Turn the composer's per-delta reasoning COUNT into throttled ``progress`` frames.

    The first call emits at once (that is the whole point: the user learns within about one
    prefill that the model is working), later calls emit only when ``min_interval_s`` has passed
    since the last emitted frame. ``clock`` is injectable so the throttle is testable without
    sleeping. Called from the worker thread only; ``emit`` is the thread-safe bridge.
    """

    def __init__(
        self,
        emit: Callable[[str, dict], None],
        *,
        min_interval_s: float = REASONING_PROGRESS_MIN_INTERVAL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._emit = emit
        self._min_interval_s = min_interval_s
        self._clock = clock
        self._last: float | None = None
        self.frames = 0

    def __call__(self, reasoning_chars: int) -> None:
        now = self._clock()
        if self._last is not None and now - self._last < self._min_interval_s:
            return
        self._last = now
        self.frames += 1
        self._emit("progress", {"stage": STAGE_REASONING, "reasoning_chars": int(reasoning_chars)})


#: Session 141 lane TURN: the POST /ask fields that exist only for conversations (API-CONTRACT §2).
#: R-141-26: how long a SUCCESSFUL turn's stream waits, after the turn, for the parallel title call so the `title` frame
#: can still reach the client. The call started with the turn (measured 0.17-0.20 s on a quiet engine,
#: eval/reports/session-141/conv-ask/walkfix/probes/title_probe.json), so it is normally done long before. This bounds
#: only the WAIT, never the call: a later title is still written to the conversation (the list shows it on its next
#: refresh). A failed turn does not wait at all — a dead plane (e.g. the dispatcher's own retries, ~43 s) must not
#: hold the error frame's stream open.
TITLE_FRAME_WAIT_S = 30.0

CONVERSATION_FIELDS = frozenset(
    {"conversation_id", "retry_of_trace_id", "action", "topic_switch_choice"}
)


#: The delivered-citation serializer moved to ``km.retrieval.citations.cite_payload`` (session 138 lane L-B, B1) so the
#: ``final`` frame and the persisted ``km.answers.citations`` share ONE function; this name stays for its callers.
_cite_payload = cite_payload


@router.post("/ask")
async def ask_route(
    req: AskRequest,
    user: Annotated[UserCtx, Depends(require_scope_user)],
    llm: Annotated[LLMClient, Depends(request_llm)],
) -> Response:
    engine = request_engine()
    # Blocking DB round trip (config-table merge) — off the event loop, or it
    # stalls every in-flight SSE stream and heartbeat (T10-DA-2).
    cfg = await asyncio.to_thread(_effective_cfg, engine)
    # Session 141 lane TURN (DESIGN §8; API-CONTRACT §2): the conversation fields are DARK — with the lever off any of
    # them is a 422 and everything below is today's single-shot route byte for byte; with it on, the turn pipeline.
    # A malformed [conversation] section (review F4): a request that needs conversations is a 503 naming the key;
    # a plain single-shot ask is served as before the lane (the error is logged).
    try:
        enabled = conversation_config(cfg).enabled
    except ConversationConfigError as exc:
        if req.model_fields_set & CONVERSATION_FIELDS:
            raise HTTPException(
                status_code=503, detail=f"conversation config refused: {exc}"
            ) from exc
        log.error("[conversation] config refused; conversations treated as OFF: %s", exc)
        enabled = False
    if not enabled:
        if req.model_fields_set & CONVERSATION_FIELDS:
            raise HTTPException(status_code=422, detail="conversations are not enabled")
    else:
        return await _conversation_ask(req, user, llm, engine, cfg)

    # OI-30 / M32 admission control. The slot is taken HERE (before any work) and given
    # back in the worker's `finally`. Rejection is a plain 429 + Retry-After BEFORE the SSE
    # stream opens — deliberately not an `error` frame on an already-200 stream, so an
    # ordinary HTTP client sees the back-pressure without parsing SSE.
    limit, admission_timeout_s, retry_after_s = ask_limits(cfg)
    if admission_timeout_s > 0:
        # Queueing mode is opt-in (see km.retrieval.admission); the wait MUST go off the
        # event loop or one queued ask stalls every other stream's heartbeat.
        admitted = await asyncio.to_thread(
            ASK_ADMISSION.acquire, limit, timeout_s=admission_timeout_s
        )
    else:
        admitted = ASK_ADMISSION.acquire(limit, timeout_s=0.0)
    if not admitted:
        log.warning(
            "ask rejected: %d concurrent compositions already in flight (limit %d, user=%s)",
            ASK_ADMISSION.in_flight,
            limit,
            user.user_id,
        )
        raise HTTPException(
            status_code=429,
            detail=(
                f"too many concurrent answers in flight (limit {limit}); retry in {retry_after_s}s"
            ),
            headers={"Retry-After": str(retry_after_s)},
        )

    loop = asyncio.get_running_loop()  # captured BEFORE the worker starts (pinned)
    queue: asyncio.Queue[tuple[str, dict] | None] = asyncio.Queue()

    def emit(event: str, payload: dict) -> None:
        # The ONLY safe cross-thread bridge into an asyncio.Queue.
        try:
            loop.call_soon_threadsafe(queue.put_nowait, (event, payload))
        except RuntimeError:  # loop already closed (client gone) — drop the event
            pass

    def worker() -> None:
        try:
            outcome = run_ask(
                engine,
                cfg,
                llm,
                query=req.query,
                user_id=user.user_id,
                stream_cb=lambda delta: emit("token", {"delta": delta}),
                trace_cb=lambda tid: emit("meta", {"trace_id": str(tid)}),
                progress_cb=lambda stage: emit("progress", {"stage": stage}),
                reasoning_cb=ReasoningProgress(emit),
                answer_language_choice=req.answer_language,
            )
            citations = [_cite_payload(b) for b in outcome.citations]
            emit(
                "final",
                {
                    "answer_id": str(outcome.answer_id),
                    "status": outcome.status,
                    "markdown": outcome.markdown,
                    "composer_version": outcome.composer_version,
                    "tensions_rendered": [str(t) for t in outcome.tensions_rendered],
                    "citations": citations,
                    "query_language": outcome.query_language,
                    # OI-122 residual: structured silent-degradation warnings for THIS
                    # answer (phase/endpoint mismatch, router degrade, synthesis-context
                    # degrade). Safe on the wire — exception TYPE names only, never text
                    # (T10-DA-1). Empty list on a healthy retrieval-phase ask.
                    "warnings": outcome.warnings,
                    # R-147-23 (lane s147-inlinepics): the pictures the CITED sources point at, for the answer
                    # screen to show under the citing sentence (km.api.cited_pictures; never raises).
                    PICTURES_KEY: served_pictures(engine, outcome.markdown, citations, cfg=cfg),
                    # R-147-197: the cited documents' titles, a separate key (absent without one; never raises).
                    **overlay.served_answer_titles(engine, citations, toml=cfg.toml),
                },
            )
        except Exception as exc:  # noqa: BLE001 — the stream must always terminate
            # Full traceback to the server log ONLY; the wire gets a generic
            # detail — raw exception text can carry DSNs/internal state (T10-DA-1).
            # error_class is derived from the exception TYPE only (never its text), so it
            # is a safe wire discriminator: model-plane failures (LLMError — a gateway 404
            # surfaces as httpx.HTTPStatusError, and both km-generate and km-rerank are DOWN
            # during ingestion, OI-122) vs an internal bug. NOTE the deliberate coarseness:
            # LLMEmptyAnswer/truncation subclass LLMError, so a model-RESPONDED-but-empty
            # failure is also 'model_unavailable' — do NOT "fix" that into leaking detail.
            error_class = (
                "model_unavailable" if isinstance(exc, LLMError | httpx.HTTPError) else "internal"
            )
            # Name the resolved generation alias in the LOG (not the wire) so an operator
            # sees WHICH endpoint the failing generation targeted (OI-122).
            log.exception(
                "ask failed (user=%s, generate_model=%s)", user.user_id, generate_model(cfg)
            )
            if isinstance(exc, RerankIdentityError):
                # Session 111 lane rr: a rerank identity REFUSAL is 'model_unavailable' on the
                # wire like a dead endpoint; the durable ledger row is what tells them apart.
                # record_warnings never raises.
                degrade.record_warnings(
                    [degrade.rerank_identity_warning(exc)], user_id=user.user_id, engine=engine
                )
            emit(
                "error",
                {
                    "detail": "internal error while answering; see server log",
                    "error_class": error_class,
                },
            )
        finally:
            # Give the admission slot back FIRST: a leaked slot is permanent capacity loss
            # for the life of the process, while a dropped terminator only ends one stream.
            ASK_ADMISSION.release()
            try:
                loop.call_soon_threadsafe(queue.put_nowait, None)
            except RuntimeError:
                pass

    # Started HERE, not inside event_stream (OI-30): the admission slot is already held, and
    # Starlette does not run a StreamingResponse's body iterator when the client disconnects
    # during response start — the worker would then never run, never hit its `finally`, and
    # the slot would leak. Starting the thread at admission time makes acquire/release
    # unconditionally paired; the except-release below covers the one remaining gap
    # (Thread creation/start itself failing, e.g. thread-limit exhaustion).
    try:
        threading.Thread(target=_scoped_target(worker), name="km-ask", daemon=True).start()
    except Exception:
        ASK_ADMISSION.release()
        raise

    async def event_stream():
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
            except TimeoutError:
                yield ": ping\n\n"  # heartbeat while composing (pinned)
                continue
            if item is None:
                return
            event, payload = item
            yield _sse_frame(event, payload)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _conversation_ask(
    req: AskRequest, user: UserCtx, llm: LLMClient, engine: Any, cfg: Config
) -> StreamingResponse | JSONResponse:
    """POST /ask with ``[conversation].enabled`` on (DESIGN §6, §8; API-CONTRACT §2): one conversation turn.

    The admission slot is taken exactly as on the single-shot route (one slot per turn; a consolidation's section
    fan-out runs inside it). Step 0 (:func:`km.conversation.turn.begin_turn`) runs BEFORE the stream opens, so its
    refusals are HTTP statuses: 404 (no such conversation, or not the caller's), 409 + the running turn's
    ``trace_id`` (the heartbeat lease, DESIGN §6.1), 422 (an unacceptable turn request). Then the worker thread runs
    the turn and streams ``meta`` (+ conversation keys) → ``progress`` / ``interpretation`` / ``token`` → ``final``
    (+ ``conversation_id, turn_index, attempt, turn_kind, sources_added``) or ``error``, as today. A topic switch
    (R-141-21) adds a ``notice`` frame right after ``interpretation`` and a ``notice`` key on ``final``."""
    from km.conversation.turn import (
        ConversationBusy,
        TurnCancelled,
        TurnRequestError,
        begin_turn,
        execute_turn,
    )
    from km.retrieval.answer_language import AnswerLanguageError

    limit, admission_timeout_s, retry_after_s = ask_limits(cfg)
    if admission_timeout_s > 0:
        admitted = await asyncio.to_thread(
            ASK_ADMISSION.acquire, limit, timeout_s=admission_timeout_s
        )
    else:
        admitted = ASK_ADMISSION.acquire(limit, timeout_s=0.0)
    if not admitted:
        log.warning(
            "ask rejected: %d concurrent compositions already in flight (limit %d, user=%s)",
            ASK_ADMISSION.in_flight,
            limit,
            user.user_id,
        )
        raise HTTPException(
            status_code=429,
            detail=(
                f"too many concurrent answers in flight (limit {limit}); retry in {retry_after_s}s"
            ),
            headers={"Retry-After": str(retry_after_s)},
        )
    try:
        start = await asyncio.to_thread(
            begin_turn,
            engine,
            cfg,
            user=user,
            conversation_id=req.conversation_id,
            user_text=req.query,
            action="consolidate" if req.action == "consolidate" else "ask",
            retry_of=req.retry_of_trace_id,
            answer_language_choice=req.answer_language,
            topic_switch_choice=req.topic_switch_choice,
        )
    except ConversationBusy as exc:
        ASK_ADMISSION.release()
        return JSONResponse(
            status_code=409,
            content={
                "detail": "a turn of this conversation is still running",
                "trace_id": str(exc.trace_id),
            },
        )
    except (TurnRequestError, AnswerLanguageError) as exc:
        ASK_ADMISSION.release()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except BaseException:
        ASK_ADMISSION.release()
        raise

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, dict] | None] = asyncio.Queue()

    def emit(event: str, payload: dict) -> None:
        try:
            loop.call_soon_threadsafe(queue.put_nowait, (event, payload))
        except RuntimeError:  # loop already closed (client gone) — drop the event
            pass

    conversation_keys = {
        "conversation_id": str(start.conversation_id),
        "turn_index": start.turn_index,
        "attempt": start.attempt,
    }

    def title_job() -> None:
        """R-141-26: the conversation's title, generated IN PARALLEL with turn 0 (no added wait). Written only while
        the title is still the default; any failure keeps the default (logged, no frame)."""
        from km.conversation.store import default_title
        from km.conversation.title import apply_title, generate_title

        try:
            title = generate_title(
                llm, cfg, question=start.user_text, language=start.query_language
            )
            if title and apply_title(
                engine,
                start.conversation_id,
                expected=default_title(start.user_text),
                title=title,
            ):
                emit("title", {"conversation_id": str(start.conversation_id), "title": title})
        except Exception:  # noqa: BLE001 — a title is a convenience; the default stays
            log.warning(
                "conversation %s: title generation failed; the default title stays",
                start.conversation_id,
                exc_info=True,
            )

    def worker() -> None:
        title_thread: threading.Thread | None = None
        answered = False
        try:
            emit("meta", {"trace_id": str(start.trace_id), **conversation_keys})
            if (start.created or start.retitled) and start.fixed_kind == "initial":
                # started AFTER `meta` (Fable r1 info), so a `title` frame never precedes it
                title_thread = threading.Thread(
                    target=_scoped_target(title_job), name="km-ask-title", daemon=True
                )
                title_thread.start()
            outcome = execute_turn(
                engine,
                cfg,
                llm,
                start,
                stream_cb=lambda delta: emit("token", {"delta": delta}),
                progress_cb=lambda stage, extra: emit("progress", {"stage": stage, **extra}),
                reasoning_cb=ReasoningProgress(emit),
                interpretation_cb=lambda wire: emit("interpretation", wire),
                notice_cb=lambda notice: emit("notice", notice),
            )
            if outcome.awaiting_choice:
                # R-141-25 (API-CONTRACT 1.5 §9): nothing ran past the interpreter and execute_turn deleted the step-0
                # row (had the delete failed, execute_turn would have RAISED: the turn then stays as a FAILED turn and
                # this stream ends with `error`, below). The stream ends with the choice instead of `final`; a retry
                # carries its `retry_of_trace_id` so "continue" lands in the failed turn's slot (Fable r1 m3).
                emit(
                    "topic_switch_choice",
                    {
                        "conversation_id": str(start.conversation_id),
                        "turn_index": start.turn_index,
                        "query": start.user_text,
                        "notice": dict(outcome.notice or {}),
                        "choices": ["continue", "new_chat"],
                        "retry_of_trace_id": (
                            str(req.retry_of_trace_id) if req.retry_of_trace_id else None
                        ),
                    },
                )
                return
            answer = outcome.answer
            # R-141-21 (API-CONTRACT 1.4 §8): the notice rides on `final` too; absent (not null) without one.
            notice = {"notice": dict(outcome.notice)} if outcome.notice is not None else {}
            citations = [_cite_payload(b) for b in answer.citations]
            emit(
                "final",
                {
                    "answer_id": str(answer.answer_id),
                    "status": answer.status,
                    "markdown": answer.markdown,
                    "composer_version": answer.composer_version,
                    "tensions_rendered": [str(t) for t in answer.tensions_rendered],
                    "citations": citations,
                    "query_language": answer.query_language,
                    "warnings": answer.warnings,
                    # R-147-23: the cited pictures, in this turn's (conversation-global) numbering, the same numbering
                    # as its markdown's [n] and its citations (km.api.cited_pictures; never raises).
                    PICTURES_KEY: served_pictures(engine, answer.markdown, citations, cfg=cfg),
                    # R-147-197: the cited documents' titles, as on the single-shot route above. The announced sources are
                    # looked up too: a retry announces a source it does not cite, and "no title" there would read as
                    # "switched off".
                    **overlay.served_answer_titles(
                        engine, [*citations, *outcome.sources_added], toml=cfg.toml
                    ),
                    **conversation_keys,
                    "turn_kind": outcome.turn_kind,
                    "sources_added": [dict(s) for s in outcome.sources_added],
                    **notice,
                },
            )
            answered = True
        except TurnCancelled:
            # OI-807 (R-142-147): the user cancelled (POST /conversations/{id}/turns/{trace_id}/cancel); the turn
            # stopped at its next step and is kept only as a cancelled attempt. An expected exit: no traceback.
            log.info(
                "conversation turn %s cancelled by the user (user=%s)", start.trace_id, user.user_id
            )
            emit(
                "error",
                {"detail": "the turn was cancelled", "error_class": "cancelled"},
            )
        except Exception as exc:  # noqa: BLE001 — the stream must always terminate (as the single-shot worker)
            error_class = (
                "model_unavailable" if isinstance(exc, LLMError | httpx.HTTPError) else "internal"
            )
            log.exception(
                "conversation turn failed (user=%s, trace=%s, generate_model=%s)",
                user.user_id,
                start.trace_id,
                generate_model(cfg),
            )
            if isinstance(exc, RerankIdentityError):
                degrade.record_warnings(
                    [degrade.rerank_identity_warning(exc)], user_id=user.user_id, engine=engine
                )
            emit(
                "error",
                {
                    "detail": "internal error while answering; see server log",
                    "error_class": error_class,
                },
            )
        finally:
            ASK_ADMISSION.release()
            if title_thread is not None and answered:
                # its `title` frame may land after `final` (bounded wait; see TITLE_FRAME_WAIT_S)
                title_thread.join(TITLE_FRAME_WAIT_S)
            try:
                loop.call_soon_threadsafe(queue.put_nowait, None)
            except RuntimeError:
                pass

    try:
        threading.Thread(target=_scoped_target(worker), name="km-ask-turn", daemon=True).start()
    except Exception:
        ASK_ADMISSION.release()
        _abandon_turn(engine, start.trace_id)
        raise

    async def event_stream():
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
            except TimeoutError:
                yield ": ping\n\n"
                continue
            if item is None:
                return
            event, payload = item
            yield _sse_frame(event, payload)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _abandon_turn(engine: Any, trace_id: UUID) -> None:
    """``finished_at`` on a started turn whose worker could not even start (DESIGN §5.2: every exit path)."""
    from km.conversation import store

    try:
        with engine.begin() as conn:
            store.finish_turn(conn, trace_id, error="WorkerStartFailed")
    except Exception:  # noqa: BLE001 — the start failure is the error that propagates
        log.exception("turn %s: could not record finished_at", trace_id)


# ------------------------------------------------------------------ /traces


#: B2 (review M-7 / m-8): the Recent list's bound.
RECENT_TRACES_MAX = 100


@router.get("/traces")
def recent_traces_route(
    user: Annotated[UserCtx, Depends(require_scope_user)],
    mine: bool = True,
    limit: Annotated[int, Query(ge=1, le=RECENT_TRACES_MAX)] = 20,
) -> list[dict]:
    """Session 138 lane L-B (B2): the caller's recent questions, newest first, with ``has_answer`` (a trace whose
    answer row is missing — a crash between the two writes — is greyed out by the UI). ``mine=false`` (every user's
    traces) is admin-only. Served by the 0062 index retrieval_traces(user_id, ts DESC)."""
    personal = current_plane() == "personal"
    if not mine and not personal and user.role != "admin":
        raise HTTPException(status_code=403, detail="admin role required for mine=false")
    # In scope `mine` the list is ALWAYS the caller's own (the admin role grants nothing there; CONTRACTS 3.7).
    where = "WHERE user_id = :u " if mine or personal else ""
    with request_engine().connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT trace_id, ts, query, (answer_id IS NOT NULL) AS has_answer"
                    f"  FROM km.retrieval_traces {where}"
                    " ORDER BY ts DESC LIMIT :n"
                ),
                {"u": user.user_id, "n": limit},
            )
            .mappings()
            .all()
        )
    return [dict(r) for r in rows]


@router.get("/traces/{trace_id}")
def trace_route(trace_id: UUID, user: Annotated[UserCtx, Depends(require_scope_user)]) -> dict:
    """The trace + its delivered ``answer`` block (B1). Own user or admin; 404 for a foreign trace (D-IMPL-394)."""
    with request_engine().connect() as conn:
        row = load_accessible_trace(conn, trace_id, user)
        # Once per request: the answer's picture scope and the lever below (review L-4 (b)).
        cfg = _load_config()
        row["answer"] = answer_block(conn, row, cfg=cfg)
        # Session 141 lane TURN (API-CONTRACT §3; DARK): the turn position, so the SPA redirects /ask/<trace_id> to its
        # conversation. Lever off: the row is today's, byte for byte.
        if _conversations_enabled(cfg):
            pos = (
                conn.execute(
                    text(
                        "SELECT conversation_id, turn_index, turn_kind, user_text, attempt, turn_context"
                        "  FROM km.retrieval_traces WHERE trace_id = :t"
                    ),
                    {"t": trace_id},
                )
                .mappings()
                .one()
            )
            row["conversation_id"] = pos["conversation_id"]
            row["turn_index"] = pos["turn_index"]
            # API-CONTRACT v1.2 (integration I6, UIWIRE F6): a conversation turn also carries what the Inspector's
            # turn rows read; the caller is already the trace's owner or an admin (load_accessible_trace's 404 rule).
            if pos["conversation_id"] is not None:
                row["turn_kind"] = pos["turn_kind"]
                row["user_text"] = pos["user_text"]
                row["attempt"] = pos["attempt"]
                row["turn_context"] = pos["turn_context"]
    # R-147-197: the sources' document titles, read after the trace's own transaction, on a connection of their own.
    if row["answer"] is not None:
        row["answer"] |= overlay.answer_titles(
            request_engine(), row["answer"]["citations"], toml=cfg.toml
        )
    return row  # FastAPI's encoder handles UUID/datetime; jsonb fields pass through


# -------------------------------------------------------------- /documents


def _escape_ilike(q: str) -> str:
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.get("/documents")
def documents_route(
    user: Annotated[UserCtx, Depends(require_scope_user)], q: str = ""
) -> list[dict]:
    pattern = f"%{_escape_ilike(q)}%"
    shown = overlay.shown_sources()
    with request_engine().connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT d.doc_id, d.filename, d.title,"
                    f"       d.status::text AS status, {overlay.COLUMNS}"
                    "  FROM km.documents d"
                    " WHERE d.filename ILIKE :p ESCAPE '\\'"
                    "    OR COALESCE(d.title, '') ILIKE :p ESCAPE '\\'"
                    + overlay.SEARCH
                    + " ORDER BY d.filename LIMIT 20"
                ),
                {"p": pattern, "shown": sorted(shown)},
            )
            .mappings()
            .all()
        )
    return [
        {k: r[k] for k in ("doc_id", "filename", "title", "status")} | overlay.field(r, shown)
        for r in rows
    ]


# ------------------------------------------------------- /chunks/{id}/view


#: W11-DEL D-04 (R-147-72, R-147-73; DESIGN-KG 1.9 KEEPS; DEL-6): a cited passage that is no longer in the SHARED store, as
#: its document tells it: the document row is gone (an admin removed it, or a newer version replaced it) or it stays and
#: the passage went (the document was processed again in place, ACT-I).
SOURCE_REMOVED = "removed"
SOURCE_UPDATED = "updated"


@router.get("/chunks/{chunk_id}/view", response_model=None)
def chunk_view_route(
    chunk_id: UUID,
    user: Annotated[UserCtx, Depends(require_scope_user)],
    span_start: int | None = None,
    span_end: int | None = None,
    doc_id: UUID | None = None,
) -> dict | JSONResponse:
    """The citation viewer. ``span_start``/``span_end`` (session 112 lane L-FE, OI-509) are an OPTIONAL
    CANONICAL-frame sub-span of the chunk — a claim-row citation's primary-claim span — that moves the highlight
    off the whole chunk onto the claim. Both or neither; the span must be non-empty and lie inside the chunk's
    canonical ``[char_start, char_end]`` or the request is 422 (a span the chunk does not hold never renders).
    Absent, the response keeps every pre-lane key byte for byte, plus the four additive picture keys of lane
    s147-inlinepics (``page_image_kind``, ``picture_url``, ``page_render_url``, ``picture_label``; R-147-23).

    ``doc_id`` (W11-DEL D-04, OPTIONAL: the document the citation names, as every answer citation carries it) is read
    only when the passage is not found in the SHARED store: the 404 then also says ``source_state`` = ``removed`` (no
    such document row: removed, or replaced by a newer version) or ``updated`` (the document stays; its passages were
    made again). Absent, and in scope ``mine`` always, the 404 is the one it was (CONTRACTS C-C 3.1: a foreign id and a
    missing id answer alike)."""
    if (span_start is None) != (span_end is None):
        raise HTTPException(status_code=422, detail="span_start and span_end go together")
    state: str | None = None
    with request_engine().connect() as conn:
        row = (
            conn.execute(
                text(
                    "SELECT c.text, c.char_start, c.char_end, c.doc_id, c.page,"
                    "       c.language, (c.kind = 'visual') AS visual, c.kind, c.image_path, d.sha256,"
                    f"       COALESCE(d.title, d.filename) AS doc_title, {overlay.COLUMNS}, "
                    + FIGURE_FACT_COLUMNS
                    + "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
                    " WHERE c.chunk_id = :c"
                ),
                {"c": chunk_id},
            )
            .mappings()
            .one_or_none()
        )
        if row is None and doc_id is not None and current_plane() != "personal":
            stays = conn.execute(
                text("SELECT 1 FROM km.documents WHERE doc_id = :d"), {"d": doc_id}
            ).first()
            state = SOURCE_UPDATED if stays is not None else SOURCE_REMOVED
    if row is None:
        if state is None:
            raise HTTPException(status_code=404, detail=f"chunk {chunk_id} not found")
        return JSONResponse(
            status_code=404,
            content={"detail": f"chunk {chunk_id} not found", "source_state": state},
        )
    # The highlighted canonical span: the chunk's own, or the requested sub-span it contains.
    hl_start, hl_end = row["char_start"], row["char_end"]
    if span_start is not None and span_end is not None:
        if not (hl_start <= span_start < span_end <= hl_end):
            raise HTTPException(
                status_code=422, detail="span is not a non-empty sub-span of the chunk"
            )
        hl_start, hl_end = span_start, span_end

    # Excerpt = canonical-text slice with ±400 chars of context; the returned
    # char_start/char_end are EXCERPT-relative (pinned T5-F2 frame). When the
    # canon artifact is unavailable, fall back to the chunk's own text (excerpt
    # == span, offsets 0..len).
    # Scope `mine`: the canon artefact is the store's own (its tree mirrors the corpus layout), and the page
    # image is served by the always-personal route, never by /derived/pages (CONTRACTS 3.3; an image element
    # carries no scope header).
    cfg = _load_config()
    scope = image_scope(cfg.toml, cfg.paths["derived"])
    txt_path, _ = canon_paths(scope.derived_dir, row["sha256"])
    excerpt, cs, ce = row["text"], 0, len(row["text"])
    if span_start is not None:
        # The fallback frame is the chunk's own text: a sub-span is re-based on the chunk's canonical start.
        cs = max(0, min(hl_start - row["char_start"], len(excerpt)))
        ce = max(cs, min(hl_end - row["char_start"], len(excerpt)))
    if txt_path.is_file():
        canon = read_canon_file(txt_path)
        ex_start = max(0, row["char_start"] - EXCERPT_CONTEXT_CHARS)
        ex_end = min(len(canon), row["char_end"] + EXCERPT_CONTEXT_CHARS)
        excerpt = canon[ex_start:ex_end]
        cs = max(0, min(hl_start - ex_start, len(excerpt)))
        ce = max(cs, min(hl_end - ex_start, len(excerpt)))

    visual = bool(row["visual"])
    page = row["page"] if visual else None
    # OI-1193 (D-1745): a picture description's chunk points at its OWN figure crop (chunks.image_path, written by
    # figures.figure_rel_path); the full-page render exists only for an OCR'd page, so it is the fallback for a
    # visual chunk with no crop in the writer's exact form for this document. No filesystem read here: the image
    # routes answer for the file (and the rail falls back to the excerpt on a missing image).
    image_name = figure_crop_filename(row["image_path"], row["sha256"]) if visual else None
    image_kind = "figure" if image_name is not None else None
    if image_name is None and visual and page is not None:
        image_name, image_kind = f"{page:04d}.png", "page"
    page_image_url = image_url(scope, row["sha256"], image_name) if image_name else None
    # Lane s147-inlinepics (R-147-23; s147-small review L-1 .. L-3): the cited PICTURE, additively — a visual chunk's
    # own crop, or a picture DESCRIPTION's figure crop (km.api.cited_pictures: the figure found from the document's
    # meta, the crop resolved under this request's own pages root); the page render beside it when one exists; the
    # figure's own caption label when normalize linked one. ``page_image_url`` above keeps its meaning byte for byte.
    picture = row_picture(scope, row, (hl_start, hl_end))
    return {
        "text": excerpt,
        "char_start": cs,
        "char_end": ce,
        "doc_id": row["doc_id"],
        "doc_title": row["doc_title"],
        "page": page,
        "language": row["language"],
        "visual": visual,
        "page_image_url": page_image_url,
        "page_image_kind": image_kind,
        "picture_url": picture["url"] if picture else None,
        "page_render_url": picture["page_url"] if picture else None,
        "picture_label": picture["label"] if picture else None,
        **overlay.field(row, overlay.shown_sources(cfg.toml)),
    }


# ------------------------------------------------------- /derived/pages/...


@router.get("/derived/pages/{sha256}/{page}.png")
def page_image_route(
    sha256: str, page: str, user: Annotated[UserCtx, Depends(require_user)]
) -> FileResponse:
    """``page`` is the file stem: ``<page>`` (the full-page render) or ``<page>-f<fig>`` (a figure crop, OI-1193 /
    D-1745). ``km.api.page_images.resolve_page_image`` validates the sha and the stem strictly BEFORE any
    filesystem access (W-1 class), rebuilds the name in the writer's form, and checks containment on the RESOLVED
    path (a symlink escaping the sanctioned root 404s); anything else is the one missing-image 404."""
    candidate = resolve_page_image(Path(_load_config().paths["derived"]) / "pages", sha256, page)
    if candidate is None:
        raise HTTPException(status_code=404, detail="page image not found")
    return FileResponse(candidate, media_type="image/png")


# ------------------------------------------------------- /conversations (session 141 lane TURN; DARK)
# Mounted through THIS router (app.py includes it), so the conversation routes need no app.py change.
from km.api.conversations import router as _conversations_router  # noqa: E402

router.include_router(_conversations_router)
