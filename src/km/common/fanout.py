"""Within-document model fan-out: a bounded, ordered thread pool (OI-63 embed / OI-102
extract).

One building block, defaulting to *today's behaviour* at ``k=1`` (serial):

- :func:`run_fanout` runs a pure per-unit function over a sequence on up to ``k``
  worker threads and returns results in INPUT order. At ``k<=1`` it is a plain
  serial loop on the calling thread — byte-identical to the code it replaces. The
  ``on_tick`` callback fires ON THE CALLING THREAD (serial: after each unit; parallel:
  on every completion and at least every ``tick_s``) and is where heartbeats/logging
  belong. Worker threads MUST NOT open DB connections or call the orchestrator
  heartbeat — the worker process holds a 2/0 QueuePool (km.toml) and racing it from K
  threads would exhaust it (see tests/unit/test_db_pool.py, load-bearing for the
  connection budget).

**Width is CONSTANT now (OI-102, session 51).** Everything that used to compute a live
width client-side — ``StreamBudget``, ``EndpointBudget``, ``SlotPool``/``Slot``, the
declared-attribution claimant census, the loan gate — is DELETED: admission is the
dispatcher's job (``km.dispatch``), one ticket per request against a per-engine tally,
and a second admission authority on the client would only fight it. What survives here
is the plain bounded map: keep ``k`` units in flight, collect in submission order.

Why not job-splitting, asyncio, or overloading ``[orchestrator].mode``: see D-IMPL in
docs/KM-Addendum-Implementation-Decisions.md §9 and docs/plans/session-12/OI-63.md.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import TypeVar

from km.common.db import bind_request_plane

log = logging.getLogger(__name__)

T = TypeVar("T")
R = TypeVar("R")


class FanOutStalled(RuntimeError):
    """Work remains, nothing is in flight, and no unit is admissible — unserviceable.

    Structurally unreachable from :func:`run_fanout` (the width is a constant ``>= 2`` on
    the parallel path), and kept as an assertion rather than a spin: with ``pending``
    empty no ``fn`` is running, so nothing can ever complete and the loop would burn a
    core with ``on_tick`` unreachable (it sits after ``wait(pending)``, which
    ``pending == set()`` never reaches).

    Raising IS the clean failure: it leaves prepare() inside run_stage's try, which routes
    to _fail_or_retry, whose UPDATE is itself fenced on claimed_by — so a dispossessed
    worker cannot clobber the claimant that displaced it.
    """


def _run_fanout_impl(
    items: Sequence[T],
    fn: Callable[[T], R],
    *,
    width: int,
    on_tick: Callable[[], None] | None = None,
    tick_s: float = 30.0,
    thread_name_prefix: str = "km-fanout",
    more: Callable[[R], Sequence[T]] | None = None,
) -> list[R]:
    """The constant-width dispatch loop. ``run_fanout`` is the wrapper over it.

    Keeps up to ``width`` units in flight, calls ``on_tick`` on the CALLING thread on every
    completion and at least every ``tick_s``, returns results in SUBMISSION order, and lets
    the first in-order exception propagate.
    """
    width = max(1, int(width))
    # PUS (Fable r1 MAJOR): the request plane is a ContextVar, which does not reach a pool thread
    # on its own — without this a personal request's legs would look their engine up on the CORPUS.
    # Only the plane is carried (not a full copy_context(): that would also move the gateway
    # ledger's purpose/unit/doc_job tags into every leg, a measurement change outside PUS).
    fn = bind_request_plane(fn)
    pool = ThreadPoolExecutor(max_workers=width, thread_name_prefix=thread_name_prefix)
    try:
        futures: list = []
        pending: set = set()
        queue = list(items)
        while queue or pending:
            while queue and len(pending) < width:
                fut = pool.submit(fn, queue.pop(0))
                futures.append(fut)
                pending.add(fut)
            if queue and not pending:  # pragma: no cover — width >= 1 makes this unreachable
                raise FanOutStalled(
                    f"no unit admissible with {len(queue)} units of work remaining "
                    "and nothing in flight"
                )
            if not pending:  # pragma: no cover — the loop condition already excludes this
                continue
            # FIRST_COMPLETED, *not* FIRST_EXCEPTION. Per the stdlib contract,
            # FIRST_EXCEPTION with no exception behaves as ALL_COMPLETED — the loop would
            # refill only after EVERY in-window future finished, turning this into
            # barrier-synchronised windows and IDLING up to width-1 slots on mixed-duration
            # batches (bisection makes some sub-minute and some 10+ min). That would be a
            # throughput REGRESSION versus today's submit-everything-up-front code, in the
            # change whose whole purpose is throughput.
            done, pending = wait(pending, timeout=tick_s, return_when=FIRST_COMPLETED)
            if on_tick is not None:
                on_tick()
            fresh: list[T] = []
            if more is not None:
                # told of every one that ended well, also beside one that failed: its caller may write it down
                ended = [f for f in futures if f in done and f.exception() is None]
                fresh = [it for f in ended for it in more(f.result())]
            if any(f.exception() is not None for f in done):
                # Stop feeding; collect in submission order so the FIRST in-order
                # exception surfaces (unchanged contract).
                break
            # before the rest of the queue: what is begun is ended first
            queue[:0] = fresh
        return [f.result() for f in futures]
    finally:
        # wait=False is DELIBERATE and stays (task 11): a straggler thread can sit in a
        # 1900 s read, and joining it here would stall the whole worker process on a job
        # that has already failed (or lost its fence). cancel_futures reclaims only the
        # units that never started. Containment for the stragglers that DID start lives
        # outside this loop, in LLMClient.abort_inflight(), and covers each state a straggler
        # can be in: already forwarding -> its ticket is released, which cancels the forward
        # dispatcher-side; inside acquire()'s long poll -> the post-acquire re-check releases
        # the grant it is about to receive; not yet at /acquire -> the aborted flag refuses it.
        # The last two raise ClientAborted (see km/common/llm.py, km/dispatch/client.py).
        pool.shutdown(wait=False, cancel_futures=True)


def run_fanout(
    items: Sequence[T],
    fn: Callable[[T], R],
    *,
    k: int,
    on_tick: Callable[[], None] | None = None,
    tick_s: float = 30.0,
    thread_name_prefix: str = "km-fanout",
    more: Callable[[R], Sequence[T]] | None = None,
) -> list[R]:
    """Map ``fn`` over ``items`` on up to ``k`` threads; return results in input order.

    ``fn`` runs on worker threads (parallel path) and MUST be pure model/CPU I/O — it
    MUST NOT open a DB connection or call the orchestrator heartbeat. ``on_tick`` runs on
    the CALLING thread and is where heartbeat/logging belongs.

    ``k<=1`` degrades to a serial loop calling ``on_tick()`` after each item — exactly the
    shape of the loops this replaces. ``k>1`` feeds items to a :class:`ThreadPoolExecutor`,
    keeping up to ``k`` in flight, calls ``on_tick()`` on every completion and at least
    every ``tick_s`` (so a wave of long requests still heartbeats), then collects results in
    SUBMISSION order. The first exception in submission order propagates; still-queued units
    are cancelled (``cancel_futures``) — an already-running request cannot be recalled.

    ``k`` is a FLAT ceiling: the client no longer narrows it from live conditions (OI-102 —
    the dispatcher admits, the client asks). Issuing more than the plane can serve is not a
    client-side concern any more; it is a queue at ``/acquire``.

    ``more`` (on the CALLING thread): the further items a finished one gives rise to. They are fed before the items still
    waiting, and their results stand where they were submitted.
    """
    units = list(items)
    if k <= 1:
        results: list[R] = []
        while units:
            results.append(fn(units.pop(0)))
            if more is not None:
                units[:0] = more(results[-1])
            if on_tick is not None:
                on_tick()
        return results

    return _run_fanout_impl(
        units,
        fn,
        width=k,
        on_tick=on_tick,
        tick_s=tick_s,
        thread_name_prefix=thread_name_prefix,
        more=more,
    )
