"""One upstream forward beside a disconnect watch (+ an explicit cancel).

WHY the watch: Starlette never notifies a handler awaiting a non-streaming upstream call
(`Request.is_disconnected()` is a non-blocking poll, requests.py:302-314); without a concurrent
poll a dead client would hold its slot until the upstream finished. PoC leg 0b measured 0.9 s
from SIGKILL to the engine freeing with this shape. WHY the cancel event: `/release` must end
the forward too — PoC leg 0c showed the worker side cannot abort a blocked request itself, and a
released-but-running forward would over-admit the engine.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

import httpx


@dataclass(frozen=True)
class Forwarded:
    status: int
    headers: dict[str, str]
    body: bytes
    reason: str
    #: The httpx exception type when the DISPATCHER's own forward failed (its 502, reason ``"error"``), else None —
    #: rendered as ``X-KM-Forward-Error`` on the response (plan OUTAGE Row 3 (c)) so the client's classifier can tell
    #: "the dispatcher could not reach the gateway" from an upstream 5xx without parsing the body.
    error: str | None = None


#: The disconnect-poll granularity of :func:`_watch` (PoC leg 0b). Plan OUTAGE Row 3 (b) reads it: a 499 'disconnect'
#: whose duration + WATCH_S reaches the read timeout the client DECLARED is that client's own timeout.
WATCH_S = 1.0

#: OI-1340: a cancelled forward whose upstream teardown takes longer than this is logged.
SLOW_CANCEL_S = 5.0

log = logging.getLogger(__name__)


def _timeout(timeout_s: float) -> httpx.Timeout:
    return httpx.Timeout(connect=10.0, read=timeout_s, write=30.0, pool=10.0)


async def _watch(
    task: asyncio.Task, *, is_disconnected, watch_s: float, cancel: asyncio.Event | None
) -> str | None:
    """Wait for `task`; return None when it finished, else the reason it was cancelled."""
    while True:
        done, _ = await asyncio.wait({task}, timeout=watch_s)
        if task in done:
            return None
        reason = None
        if cancel is not None and cancel.is_set():
            reason = "cancelled"
        elif await is_disconnected():
            reason = "disconnect"
        if reason:
            task.cancel()
            cut_at = time.monotonic()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                # NOTE: if the CALLER of _watch is itself cancelled during this brief
                # teardown await, that CancelledError is swallowed here too and _watch
                # returns `reason` instead of unwinding — accepted: the window is a single
                # already-cancelled await, not a stall (Fable review round 1).
                pass
            took = time.monotonic() - cut_at
            if took > SLOW_CANCEL_S:
                # OI-1340: the slot is held until this returns; a slow teardown is how a cancelled
                # call could outlive its job, so it is logged (seconds only, no request content).
                log.warning(
                    "dispatch: a %s forward took %.1fs to end after its cancel", reason, took
                )
            return reason


async def forward_with_watch(
    client: httpx.AsyncClient,
    *,
    method: str,
    url: str,
    headers: dict[str, str],
    content: bytes,
    is_disconnected: Callable[[], Awaitable[bool]],
    timeout_s: float,
    watch_s: float = WATCH_S,
    cancel: asyncio.Event | None = None,
) -> Forwarded:
    task = asyncio.create_task(
        client.request(method, url, headers=headers, content=content, timeout=_timeout(timeout_s))
    )
    try:
        reason = await _watch(task, is_disconnected=is_disconnected, watch_s=watch_s, cancel=cancel)
    except asyncio.CancelledError:
        # The coroutine running forward_with_watch was itself cancelled (e.g. the Starlette
        # request task is torn down) — without this, `task` (the live upstream client.request)
        # would be orphaned and keep the socket open. Cancel it and propagate (Fable review
        # round 1, finding 1).
        task.cancel()
        raise
    if reason:
        return Forwarded(499, {}, b"", reason)
    try:
        resp = task.result()
    except httpx.HTTPError as exc:
        body = json.dumps({"error": {"type": type(exc).__name__, "message": str(exc)}}).encode()
        return Forwarded(502, {}, body, "error", type(exc).__name__)
    return Forwarded(resp.status_code, dict(resp.headers), resp.content, "ok")


async def stream_with_watch(
    client: httpx.AsyncClient,
    *,
    url: str,
    headers: dict[str, str],
    content: bytes,
    is_disconnected: Callable[[], Awaitable[bool]],
    timeout_s: float,
    cancel: asyncio.Event | None = None,
) -> AsyncIterator[tuple[int, dict[str, str]] | bytes]:
    """SSE passthrough: first item is (status, headers), then raw chunks as they arrive.

    NOTE first-byte gap: the stream-open (headers) await just below is not watched — a
    disconnect or cancel is only observed once we start reading chunks. Accepted: SSE runs
    in observe mode (holds no dispatch slot) and the gateway's 1800 s read cap bounds the
    worst case (Fable review round 1, minor finding 2b). The one observe-mode forward that
    DOES hold a slot is the always-admitted d3 path route (lane dispatch-d3); d3 does not
    stream, and a `stream: true` body there would hold its slot across this gap.
    """
    async with client.stream(
        "POST", url, headers=headers, content=content, timeout=_timeout(timeout_s)
    ) as resp:
        yield (resp.status_code, dict(resp.headers))
        agen = resp.aiter_raw()

        async def _next() -> bytes:  # __anext__ is an Awaitable, not a coroutine (pyright)
            return await agen.__anext__()

        while True:
            nxt = asyncio.create_task(_next())
            try:
                reason = await _watch(
                    nxt, is_disconnected=is_disconnected, watch_s=WATCH_S, cancel=cancel
                )
            except asyncio.CancelledError:
                # Same orphan risk as forward_with_watch: if the consumer of this generator
                # is cancelled while we're awaiting the watch, `nxt` (the pending chunk read)
                # must not outlive the call (Fable review round 1, finding 1).
                nxt.cancel()
                raise
            if reason:
                return
            try:
                chunk = nxt.result()
            except StopAsyncIteration:
                return
            yield chunk
