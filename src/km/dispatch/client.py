"""Worker side of the OI-102 dispatcher: acquire a slot, carry a ticket, give it back.

The dispatcher (``km.dispatch.server``) owns every vLLM engine's concurrency cap. A worker
that wants to make ONE model call asks for a slot (``POST /acquire``), presents the ticket it
gets back on the forward request (``X-KM-Ticket``), and the dispatcher frees the slot when the
forward finishes — success, error, timeout or disconnect alike. Nothing here holds a slot for
longer than one HTTP attempt.

Three properties are load-bearing and are the reason this is a module and not four lines
inlined in :mod:`km.common.llm`:

1. **The wid is kept.** ``/acquire`` is a LONG POLL: an unadmitted call returns after
   ``poll_s`` with the waiter id the dispatcher enqueued. Re-sending that ``wid`` is what keeps
   the worker's place in the queue; a client that dropped it would go to the back of the line
   on every poll and starve under load.
2. **The heartbeat is owner-thread-only** (H3). A waiting worker must keep its job row's lease
   alive, and ``on_wait`` does that with a DB write — but extraction fans batches out to worker
   THREADS sharing one client, and a fan-out thread has no session of its own (``run_fanout``
   beats for the whole fan-out via ``on_tick``). So ``on_wait`` fires only on the thread that
   built the context.
3. **A failure after enqueue releases the wid.** Otherwise the dispatcher carries a ghost
   waiter — counted in the queue, ahead of real work — until the ghost sweeper reaps it.

``dispatch_url`` is the OpenAI-compatible route base (``http://host:4100/v1``); the control
plane (``/acquire``, ``/release``) lives at the ROOT, so both are derived here rather than
configured twice.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx

from km.orchestrator import stop as _stop

logger = logging.getLogger(__name__)

#: The observe-mode sentinel the dispatcher answers with when it is not admitting: it holds no
#: slot, so releasing it would be a pointless round trip against a ticket the scheduler has
#: never heard of.
OBSERVE_TICKET = "observe"

_DEFAULT_POLL_S = 30.0
_DEFAULT_HOLD_S = 900.0
_DEFAULT_BACKOFF_S: tuple[float, ...] = (3.0, 10.0, 30.0)


class DispatcherUnavailable(RuntimeError):
    """The dispatcher itself did not answer (transport failure, 5xx, a foreign body) for
    ``hold_s`` of CONTINUOUS failure on this waiter's own clock (plan OUTAGE Row 4).

    Structured fields (attributes, never parsed from the text — plan OUTAGE Row 3 (d)'s alert
    body reads them): ``url``, ``model``, ``waited_s``, ``attempts``.
    """

    def __init__(
        self,
        message: str,
        *,
        url: str | None = None,
        model: str | None = None,
        waited_s: float | None = None,
        attempts: int | None = None,
    ) -> None:
        super().__init__(message)
        self.url = url
        self.model = model
        self.waited_s = waited_s
        self.attempts = attempts


class DispatchGroupDown(RuntimeError):
    """THIS waiter has itself been in the all-engines-down state for ``hold_s`` (plan OUTAGE
    Row 4: its OWN clock, started at the first answer carrying ``all_down_for_s``, reset by any
    answer without it — never the group's down clock, which made every claim after the first
    ``hold_s`` of an outage fail on its first poll).

    Not an item fault (R-122-8/9): the orchestrator re-queues the job (plan OUTAGE Row 2) and the
    next claim holds again — ``hold_s`` is the re-queue cadence, never a fail point.

    Structured fields: ``model``, ``engines`` (the last poll's engine map), ``waited_s`` (this
    waiter's own all-down time) and ``group_down_for_s`` (the dispatcher's group clock).
    """

    def __init__(
        self,
        message: str,
        *,
        model: str | None = None,
        engines: dict | None = None,
        waited_s: float | None = None,
        group_down_for_s: float | None = None,
    ) -> None:
        super().__init__(message)
        self.model = model
        self.engines = engines
        self.waited_s = waited_s
        self.group_down_for_s = group_down_for_s


class EngineNotServed(RuntimeError):
    """409: the requested model is not served in the dispatcher's current phase."""


class ClientAborted(RuntimeError):
    """The client was aborted (``LLMClient.abort_inflight``) — no new slot may be acquired.

    ``abort_inflight`` is called when a job's lease is gone or its attempt has failed, and it
    hands the in-flight tickets back. But ``run_fanout`` shuts its pool down with
    ``wait=False``, so a straggler thread can still be BETWEEN batches: without this gate it
    would long-poll ``/acquire`` and hold a slot for a job nobody is waiting on any more.
    Raising here is the fast, visible failure — the straggler's result is discarded anyway by
    the exception already propagating out of the stage.
    """


@dataclass
class DispatchContext:
    """Who is asking, and how they stay alive while they wait.

    Set on the per-job :class:`km.common.llm.LLMClient` by ``run_job`` (task 8) — an attribute,
    deliberately NOT a ContextVar: one client serves one job, and a ContextVar would leak the
    wrong job's identity into fan-out threads that inherit no context.
    """

    stage: str | None = None
    job_id: int | None = None
    doc_id: str | None = None
    priority: int = 0
    #: PUS (DESIGN §2.7): whose work this is — ``corpus`` or ``u:<id>`` for a personal store. The dispatcher's owner
    #: round-robin reads it; a corpus worker never sets it.
    owner: str = "corpus"
    #: Lease heartbeat, called between long polls. May touch the DB, so see ``owner_thread``.
    on_wait: Callable[[], None] | None = None
    owner_thread: int = field(default_factory=threading.get_ident)
    #: Plan OUTAGE Row 3 (d): the start-of-outage notification for an outage the dispatcher
    #: cannot see itself (it is the thing that is down, or the OCR door's gateway read failed).
    #: ``on_outage(kind, facts)`` with kind ``"dispatcher"`` | ``"gateway"``; called once per
    #: wait, when the wait passes the point where the pre-Row-4 code raised. ``None`` (the default
    #: until ``run_job`` wires the orchestrator's writer) makes the call a no-op.
    on_outage: Callable[[str, dict], None] | None = None
    #: Owner ruling R-131-1: ``on_config_ok(fault)`` — a door pass READ the configuration a
    #: ``config_fault`` alert is about and found it sound (today: the gateway route table, no
    #: conflict for the dots alias), so the orchestrator may CLOSE that alert. ``None`` = no-op.
    on_config_ok: Callable[[str], None] | None = None

    def payload(self) -> dict:
        return {
            "stage": self.stage,
            "job_id": self.job_id,
            "doc_id": self.doc_id,
            "priority": self.priority,
            "owner": self.owner,
        }

    def beat(self) -> None:
        """Heartbeat — ONLY on the owning thread (H3), and never fatal to the acquire loop."""
        if self.on_wait is None or threading.get_ident() != self.owner_thread:
            return
        try:
            self.on_wait()
        except Exception as exc:  # noqa: BLE001 — a failed beat must not fail the model call
            logger.warning("dispatch: on_wait heartbeat failed (swallowed): %s", exc)

    def outage(self, kind: str, facts: dict) -> None:
        """Start-of-outage notification — the SAME guard as :meth:`beat`: owner thread only (it
        may touch the DB), and never fatal to the hold (any exception is logged and swallowed)."""
        if self.on_outage is None or threading.get_ident() != self.owner_thread:
            return
        try:
            self.on_outage(kind, facts)
        except Exception as exc:  # noqa: BLE001 — a failed notification must not end the hold
            logger.warning("dispatch: on_outage(%s) failed (swallowed): %s", kind, exc)

    def config_ok(self, fault: str) -> None:
        """R-131-1's all-clear for a configuration fault — the SAME guard as :meth:`outage`: owner
        thread only (it may touch the DB), never fatal (any exception is logged and swallowed)."""
        if self.on_config_ok is None or threading.get_ident() != self.owner_thread:
            return
        try:
            self.on_config_ok(fault)
        except Exception as exc:  # noqa: BLE001 — a failed all-clear must not fail the door
            logger.warning("dispatch: on_config_ok(%s) failed (swallowed): %s", fault, exc)


@dataclass(frozen=True)
class Ticket:
    ticket: str
    endpoint: str
    exempt: bool = False
    #: Plan TIMEOUT row 1d: the placed engine's full-load decode rate read at the grant
    #: (``{rate_tps, n, source, age_s}``), or None — an older dispatcher (no key) and observe
    #: mode both read None, i.e. cold, i.e. today's fixed timeout.
    #: Excluded from hash/eq: a dict is unhashable, and the ticket id is the identity.
    rate: dict | None = field(default=None, compare=False, hash=False)
    #: Plan OUTAGE Row 4: the in-flight token ``km.orchestrator.stop.forward_begin`` issued at the
    #: grant (None for a Ticket built anywhere else). Ended — idempotently — when the ticket leaves
    #: the client's InflightRegistry or is released, so a worker stop knows whether a forward is in
    #: flight. Not part of the identity.
    fwd: int | None = field(default=None, compare=False, hash=False, repr=False)

    @property
    def holds_slot(self) -> bool:
        return self.ticket != OBSERVE_TICKET


class InflightRegistry:
    """Every ticket currently presented on a forward request, for ``abort_inflight``.

    Thread-safe because extraction fans out across threads on ONE client: the abort comes from
    the owner thread (fence loss, task 8) while the fan-out threads are mid-request.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tickets: dict[str, Ticket] = {}

    def add(self, t: Ticket) -> None:
        with self._lock:
            self._tickets[t.ticket] = t

    def remove(self, t: Ticket) -> None:
        with self._lock:
            self._tickets.pop(t.ticket, None)
        _stop.forward_end(t.fwd)  # the forward is over (plan OUTAGE Row 4); idempotent

    def drain(self) -> list[Ticket]:
        with self._lock:
            out = list(self._tickets.values())
            self._tickets.clear()
        for t in out:
            _stop.forward_end(t.fwd)
        return out


@dataclass(frozen=True)
class DispatchParams:
    """The three worker-side knobs from ``km.toml [dispatch]``."""

    poll_s: float = _DEFAULT_POLL_S
    backoff_s: tuple[float, ...] = _DEFAULT_BACKOFF_S
    hold_s: float = _DEFAULT_HOLD_S


def load_params(toml: dict | None) -> DispatchParams:
    d = (toml or {}).get("dispatch", {}) or {}
    return DispatchParams(
        poll_s=float(d.get("poll_s", _DEFAULT_POLL_S)),
        backoff_s=tuple(float(x) for x in d.get("retry_backoff_s", _DEFAULT_BACKOFF_S)),
        hold_s=float(d.get("hold_s", _DEFAULT_HOLD_S)),
    )


def control_root(dispatch_url: str) -> str:
    """``http://d:4100/v1`` -> ``http://d:4100`` — /acquire and /release are off the route base."""
    base = dispatch_url.rstrip("/")
    return base[: -len("/v1")] if base.endswith("/v1") else base


def _now() -> float:
    """The hold clock (a seam: the tests drive a fake one). Monotonic, CLIENT-side."""
    return time.monotonic()


def _hold_wait(step_s: float) -> None:
    """Every hold sleep (a seam). An ``Event.wait`` on the worker-stop abort, never
    ``time.sleep``: a free stop wakes it at once and it raises WorkerStopping."""
    _stop.hold_wait(step_s, "acquire")


def job_bound(ctx: object) -> bool:
    """THE job binding of an admission wait (plan OUTAGE Row 4; branch review MAJOR-1).

    A ``DispatchContext`` exists only because ``run_job`` built one for a CLAIMED job
    (``src/km/orchestrator/core.py`` is its sole constructor in ``src/km`` — pinned by
    ``tests/unit/dispatch/test_client.py``), so ``ctx is not None`` is the predicate. A job-bound
    wait HOLDS up to ``hold_s`` (R-122-8/9/21 speak of jobs and items); an unbound caller (km-api's
    ``/ask``, every eval / surge / km-eval driver) keeps the pre-Row-4 bounds byte-for-byte.
    Read at BOTH admission points: :func:`acquire` and ``km.ingest.ocr_hybrid.resolve_hybrid``.
    """
    return ctx is not None


def hold_step(ladder: tuple[float, ...], failures: int) -> float:
    """The hold ladder's step after ``failures`` failed reads (>= 1): the last step repeats, and a
    MISSING or NON-POSITIVE step sleeps ``_UNPACED_POLL_SLEEP_S`` (one rule; branch review
    MINOR-1 — a zero step would otherwise re-read a refusing dispatcher at 100 % CPU for the whole
    hold). Used by both admission points' job-bound holds."""
    if not ladder:
        return _UNPACED_POLL_SLEEP_S
    step = ladder[min(failures - 1, len(ladder) - 1)]
    return step if step > 0 else _UNPACED_POLL_SLEEP_S


def acquire(
    http: httpx.Client,
    dispatch_url: str,
    *,
    model: str,
    api_key: str,
    ctx: DispatchContext | None,
    poll_s: float,
    backoff_s: tuple[float, ...],
    hold_s: float,
) -> Ticket:
    """Block until the dispatcher admits this request, and return its ticket.

    A JOB-bound wait (:func:`job_bound`) holds on its own clock — :func:`_acquire_held`; an unbound
    caller keeps today's bounds — :func:`_acquire_unbound`.
    """
    impl = _acquire_held if job_bound(ctx) else _acquire_unbound
    return impl(
        http,
        dispatch_url,
        model=model,
        api_key=api_key,
        ctx=ctx,
        poll_s=poll_s,
        backoff_s=backoff_s,
        hold_s=hold_s,
    )


def _acquire_held(
    http: httpx.Client,
    dispatch_url: str,
    *,
    model: str,
    api_key: str,
    ctx: DispatchContext | None,
    poll_s: float,
    backoff_s: tuple[float, ...],
    hold_s: float,
) -> Ticket:
    """Block until the dispatcher admits this request, and return its ticket.

    Loops indefinitely on ``admitted: false`` — a busy engine is not an error, and the caller's
    lease is kept alive by ``ctx.on_wait`` between polls. Plan OUTAGE Row 4 (R-122-8/9/21): every
    admission wait HOLDS up to ``hold_s`` on THIS waiter's OWN clock and is admitted the moment an
    engine returns. The loop ends only on:

    * admission;
    * :class:`DispatchGroupDown` — this waiter has itself seen ``all_down_for_s`` (non-None) on
      every answer for ``hold_s`` (its clock starts at the first such answer and resets on any
      answer without it; the dispatcher's group clock is only logged);
    * :class:`DispatcherUnavailable` — ``hold_s`` of CONTINUOUS dispatcher failure (transport,
      HTTP >= 400 other than 409, a foreign body), sleeping the ladder ``backoff_s`` (its last step
      repeating; an EMPTY ladder sleeps ``_UNPACED_POLL_SLEEP_S`` steps) with the sleep clamped to
      the time left, so the read AT ``hold_s`` is the last one;
    * 409 :class:`EngineNotServed` (wrong phase — a configuration fact, immediate);
    * :class:`km.orchestrator.stop.WorkerStopping` — the worker is stopping and no forward is in
      flight (the hold is free; the job is re-queued without penalty).

    ``ctx.beat()`` runs before every sleep and after every unadmitted poll (the lease is kept);
    ``ctx.outage("dispatcher", facts)`` runs ONCE per wait when ``len(backoff_s) + 1`` reads have
    failed in a row — the point the pre-Row-4 code raised (plan OUTAGE Row 3 (d)). The whole wait
    is registered as HOLDING in ``km.orchestrator.stop``; the grant converts it into one IN-FLIGHT
    forward under the same lock, which refuses (ticket released, WorkerStopping) once a free stop
    has been decided.

    "Unreachable" includes a 200 whose body is not the dispatcher's ``/acquire`` schema
    (OI-276) — a misrouted ``KM_DISPATCH_URL`` answered by some other server. Such a body has
    nothing to wait on, so treating it as a poll spun the worker at 100% CPU with no sleep;
    it takes the same backoff as a 5xx. An unadmitted answer that DOES carry ``admitted`` but
    neither a ``wid`` nor ``all_down_for_s`` is schema-valid yet equally unpaced (the real
    dispatcher long-polls server-side for ``poll_s``), so that branch sleeps a floor before the
    next poll rather than trusting a peer to pace us (S66 review minor 1).

    Timeouts are bounded on every leg (M7): an unbounded read here would hang a worker forever
    against a wedged dispatcher, which is precisely the failure mode admission control is
    supposed to remove.
    """
    url = control_root(dispatch_url) + "/acquire"
    headers = {"Authorization": f"Bearer {api_key}"}
    timeout = httpx.Timeout(connect=5.0, read=poll_s + 15.0, write=10.0, pool=5.0)
    base: dict = {"model": model}
    base.update(ctx.payload() if ctx is not None else {"priority": 0})
    wid: str | None = None
    failures = 0
    fail_since: float | None = None
    down_since: float | None = None
    outage_noted = False

    def backoff_or_fail(
        detail: str, *, suffix: str = "", from_exc: BaseException | None = None
    ) -> None:
        """The ONE retry path — transport and non-transport alike: hold the ladder on this
        waiter's own clock, or give up loudly once ``hold_s`` of continuous failure has passed.
        ``from_exc`` chains the transport case's cause and ``suffix`` carries its ``repr``."""
        nonlocal failures, fail_since, outage_noted
        now = _now()
        if fail_since is None:
            fail_since = now
        failures += 1
        waited = now - fail_since
        if not outage_noted and failures >= len(backoff_s) + 1:
            outage_noted = True
            if ctx is not None:
                ctx.outage(
                    "dispatcher",
                    {"url": url, "model": model, "waited_s": waited, "attempts": failures},
                )
        if waited >= hold_s:
            raise DispatcherUnavailable(
                f"dispatcher {url} {detail} after {failures} attempts over {waited:.0f}s "
                f"(hold_s {hold_s:.0f}s){suffix}",
                url=url,
                model=model,
                waited_s=waited,
                attempts=failures,
            ) from from_exc
        step = hold_step(backoff_s, failures)
        if ctx is not None:
            ctx.beat()
        _hold_wait(min(step, hold_s - waited))

    try:
        with _stop.holding("acquire"):
            while True:
                _stop.check_abort("acquire")
                body = dict(base)
                if wid is not None:
                    body["wid"] = wid
                try:
                    resp = http.post(url, json=body, headers=headers, timeout=timeout)
                except httpx.TransportError as exc:
                    backoff_or_fail("unreachable", suffix=f": {exc!r}", from_exc=exc)
                    continue
                if resp.status_code == 409:
                    phase = _json(resp).get("phase")
                    raise EngineNotServed(f"{model} is not served in phase {phase!r} (409)")
                if resp.status_code >= 400:
                    # Not a transport failure, but from the caller's side indistinguishable: the
                    # dispatcher is not answering the question. Backoff applies (a 502 from a
                    # restarting uvicorn is exactly as transient as a refused connection).
                    backoff_or_fail(f"answered HTTP {resp.status_code}")
                    continue
                data = _json(resp)
                if not _is_acquire_response(data):
                    # OI-276: a 200 that is not the dispatcher's answer (a misrouted
                    # KM_DISPATCH_URL landing on some other server, a captive portal, a proxy's
                    # own page). It carries no admission, no wid and no outage clock, so the poll
                    # branch below would loop with nothing to wait on and spin the worker at
                    # 100% CPU. Same class as a 5xx: the dispatcher is not answering the question.
                    backoff_or_fail("answered a 200 that is not the dispatcher's /acquire schema")
                    continue
                failures = 0
                fail_since = None
                if data.get("admitted"):
                    rate = data.get("rate")
                    ticket = Ticket(
                        ticket=str(data.get("ticket")),
                        endpoint=str(data.get("endpoint") or model),
                        exempt=bool(data.get("exempt", False)),
                        rate=rate if isinstance(rate, dict) else None,
                    )
                    wid = None  # consumed by the grant: nothing left to release as a waiter
                    try:
                        token = _stop.forward_begin("acquire")
                    except _stop.WorkerStopping:
                        # Admitted while a free stop was being decided: never forward — give the
                        # slot straight back (best effort) and stop free.
                        release(http, dispatch_url, api_key=api_key, ticket=ticket)
                        raise
                    return Ticket(
                        ticket=ticket.ticket,
                        endpoint=ticket.endpoint,
                        exempt=ticket.exempt,
                        rate=ticket.rate,
                        fwd=token,
                    )
                paced = "wid" in data or "all_down_for_s" in data
                wid = str(data["wid"]) if data.get("wid") else wid
                down_for = data.get("all_down_for_s")
                if down_for is None:
                    down_since = None
                else:
                    now = _now()
                    if down_since is None:
                        down_since = now
                    held = now - down_since
                    if held >= hold_s:
                        raise DispatchGroupDown(
                            f"every engine able to serve {model} is down: this waiter held "
                            f"{held:.0f}s (>= hold_s {hold_s:.0f}s; the group has been down "
                            f"{float(down_for):.0f}s)",
                            model=model,
                            engines=data.get("engines")
                            if isinstance(data.get("engines"), dict)
                            else None,
                            waited_s=held,
                            group_down_for_s=float(down_for),
                        )
                if ctx is not None:
                    ctx.beat()
                if not paced:
                    # OI-276 (S66 review minor 1): key presence is not PACING. The real
                    # dispatcher holds an unadmitted poll open for `poll_s` server-side and
                    # always answers with a `wid`; a foreign (or degraded) server that answers
                    # `{"admitted": false}` instantly, with neither a wid nor an outage clock,
                    # passes the schema check and would spin this loop at 100% CPU. Sleep the
                    # first backoff step — the schedule this client already treats as "the
                    # dispatcher is not answering properly".
                    _hold_wait(hold_step(backoff_s, 1))
    except BaseException:
        # A wid that outlives its waiter is a ghost in the dispatcher's queue: counted, ordered
        # ahead of live work, and only reaped by the sweeper two poll intervals later.
        if wid is not None:
            release(http, dispatch_url, api_key=api_key, wid=wid)
        raise


def _acquire_unbound(
    http: httpx.Client,
    dispatch_url: str,
    *,
    model: str,
    api_key: str,
    ctx: DispatchContext | None,
    poll_s: float,
    backoff_s: tuple[float, ...],
    hold_s: float,
) -> Ticket:
    """TODAY's bounds, byte-for-byte, for a caller that is NOT bound to a job (plan OUTAGE Row 4,
    branch review MAJOR-1): km-api's ``/ask`` and every eval / surge / km-eval driver build an
    LLMClient with no DispatchContext, and must not park for ``hold_s`` — this is the pre-Row-4
    ``acquire`` verbatim (its own sleeps, no stop-registry registration).

    Block until the dispatcher admits this request, and return its ticket.

    Loops indefinitely on ``admitted: false`` — a busy engine is not an error, and the caller's
    lease is kept alive by ``ctx.on_wait`` between polls. The loop ends only on admission, on
    ``all_down_for_s > hold_s`` (the whole candidate group is gone), on 409 (wrong phase), or
    on the dispatcher itself being unreachable for ``len(backoff_s) + 1`` attempts.

    "Unreachable" includes a 200 whose body is not the dispatcher's ``/acquire`` schema
    (OI-276) — a misrouted ``KM_DISPATCH_URL`` answered by some other server. Such a body has
    nothing to wait on, so treating it as a poll spun the worker at 100% CPU with no sleep;
    it takes the same backoff as a 5xx. An unadmitted answer that DOES carry ``admitted`` but
    neither a ``wid`` nor ``all_down_for_s`` is schema-valid yet equally unpaced (the real
    dispatcher long-polls server-side for ``poll_s``), so that branch sleeps a floor before the
    next poll rather than trusting a peer to pace us (S66 review minor 1).

    Timeouts are bounded on every leg (M7): an unbounded read here would hang a worker forever
    against a wedged dispatcher, which is precisely the failure mode admission control is
    supposed to remove.
    """
    url = control_root(dispatch_url) + "/acquire"
    headers = {"Authorization": f"Bearer {api_key}"}
    timeout = httpx.Timeout(connect=5.0, read=poll_s + 15.0, write=10.0, pool=5.0)
    base: dict = {"model": model}
    base.update(ctx.payload() if ctx is not None else {"priority": 0})
    wid: str | None = None
    failures = 0

    def backoff_or_fail(
        detail: str, *, suffix: str = "", from_exc: BaseException | None = None
    ) -> None:
        """The ONE retry path — transport and non-transport alike: sleep the next backoff, or
        give up loudly. ``from_exc`` chains the transport case's cause and ``suffix`` carries its
        ``repr`` (S66 review minor 2: the two copies of this logic were identical apart from the
        message tail and the chain; both messages are preserved byte-for-byte)."""
        nonlocal failures
        if failures >= len(backoff_s):
            raise DispatcherUnavailable(
                f"dispatcher {url} {detail} after {failures + 1} attempts{suffix}"
            ) from from_exc
        time.sleep(backoff_s[failures])
        failures += 1

    try:
        while True:
            body = dict(base)
            if wid is not None:
                body["wid"] = wid
            try:
                resp = http.post(url, json=body, headers=headers, timeout=timeout)
            except httpx.TransportError as exc:
                backoff_or_fail("unreachable", suffix=f": {exc!r}", from_exc=exc)
                continue
            if resp.status_code == 409:
                phase = _json(resp).get("phase")
                raise EngineNotServed(f"{model} is not served in phase {phase!r} (409)")
            if resp.status_code >= 400:
                # Not a transport failure, but from the caller's side indistinguishable: the
                # dispatcher is not answering the question. Backoff applies (a 502 from a
                # restarting uvicorn is exactly as transient as a refused connection).
                backoff_or_fail(f"answered HTTP {resp.status_code}")
                continue
            data = _json(resp)
            if not _is_acquire_response(data):
                # OI-276: a 200 that is not the dispatcher's answer (a misrouted
                # KM_DISPATCH_URL landing on some other server, a captive portal, a proxy's
                # own page). It carries no admission, no wid and no outage clock, so the poll
                # branch below would loop with nothing to wait on and spin the worker at
                # 100% CPU. Same class as a 5xx: the dispatcher is not answering the question.
                backoff_or_fail("answered a 200 that is not the dispatcher's /acquire schema")
                continue
            failures = 0
            if data.get("admitted"):
                rate = data.get("rate")
                return Ticket(
                    ticket=str(data.get("ticket")),
                    endpoint=str(data.get("endpoint") or model),
                    exempt=bool(data.get("exempt", False)),
                    rate=rate if isinstance(rate, dict) else None,
                )
            paced = "wid" in data or "all_down_for_s" in data
            wid = str(data["wid"]) if data.get("wid") else wid
            down_for = data.get("all_down_for_s")
            if down_for is not None and float(down_for) > hold_s:
                raise DispatchGroupDown(
                    f"every engine able to serve {model} has been down for "
                    f"{float(down_for):.0f}s (> hold_s {hold_s:.0f}s)"
                )
            if ctx is not None:
                ctx.beat()
            if not paced:
                # OI-276 (S66 review minor 1): key presence is not PACING. The real dispatcher
                # holds an unadmitted poll open for `poll_s` server-side and always answers with
                # a `wid`; a foreign (or degraded) server that answers `{"admitted": false}`
                # instantly, with neither a wid nor an outage clock, passes the schema check and
                # would spin this loop at 100% CPU. Sleep the first backoff step — the schedule
                # this client already treats as "the dispatcher is not answering properly".
                time.sleep(backoff_s[0] if backoff_s else _UNPACED_POLL_SLEEP_S)
    except BaseException:
        # A wid that outlives its waiter is a ghost in the dispatcher's queue: counted, ordered
        # ahead of live work, and only reaped by the sweeper two poll intervals later.
        if wid is not None:
            release(http, dispatch_url, api_key=api_key, wid=wid)
        raise


def release(
    http: httpx.Client,
    dispatch_url: str,
    *,
    api_key: str,
    ticket: Ticket | None = None,
    wid: str | None = None,
) -> None:
    """Give a slot (or a queue place) back. Best effort — NEVER raises.

    Every caller is on a failure path already (fence lost, acquire aborted, job abandoned);
    raising here would replace a recoverable error with an unrecoverable one, and the
    dispatcher expires unpresented tickets and sweeps ghost waiters on its own regardless.

    OI-1344: a fan-out straggler can reach here AFTER its job closed the shared client (``run_job``'s
    ``finally``) — 291 journal lines '/release failed (swallowed): client has been closed' in session
    147, each a queue place held until the ghost sweep. A closed ``http`` (or one closed while this
    post was being sent) no longer drops the release: it goes out once more on a short-lived client of
    its own. A release that still fails is COUNTED (:func:`release_failures`) and logged with the count.
    """
    if ticket is not None:
        _stop.forward_end(ticket.fwd)  # given back: no longer in flight (idempotent)
    if ticket is not None and not ticket.holds_slot:
        return
    if ticket is None and not wid:
        return
    body = {"ticket": ticket.ticket} if ticket is not None else {"wid": wid}
    url = control_root(dispatch_url) + "/release"
    headers = {"Authorization": f"Bearer {api_key}"}
    if not _closed(http):
        try:
            http.post(url, json=body, headers=headers, timeout=_RELEASE_TIMEOUT)
            return
        except Exception as exc:  # noqa: BLE001 — best effort by contract
            if not _closed(http):
                _release_failed(body, exc)
                return
    # The job's client is closed (before or during the post): send the release on a client of its
    # own (OI-1344).
    try:
        with _release_client() as own:
            own.post(url, json=body, headers=headers, timeout=_RELEASE_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 — best effort by contract
        _release_failed(body, exc)


#: The bounded timeouts of one /release.
_RELEASE_TIMEOUT = httpx.Timeout(connect=5.0, read=10.0, write=10.0, pool=5.0)

_release_lock = threading.Lock()
_release_failures = 0


def _closed(http: httpx.Client) -> bool:
    """``http.is_closed``, False for a stand-in that has no such attribute (test fakes)."""
    return bool(getattr(http, "is_closed", False))


def _release_client() -> httpx.Client:
    """A short-lived client for a release whose job client is closed (a seam: tests hand a transport)."""
    return httpx.Client(timeout=_RELEASE_TIMEOUT)


def _release_failed(body: dict, exc: BaseException) -> None:
    global _release_failures
    with _release_lock:
        _release_failures += 1
        n = _release_failures
    logger.warning(
        "dispatch: /release %s failed (swallowed; %d release failure(s) in this process): %s",
        body,
        n,
        exc,
    )


def release_failures() -> int:
    """How many /release posts failed in this process (OI-1344), for diagnostics and tests."""
    with _release_lock:
        return _release_failures


#: Keys that identify a body as the dispatcher's own ``/acquire`` answer. Every real answer
#: carries ``admitted`` (true with a ticket, false with a ``wid``); the waiting shape also
#: carries ``wid`` and ``all_down_for_s``. A 200 with none of them is somebody else's server
#: (OI-276) and is handled as a transport-class failure, never as an unadmitted poll.
_ACQUIRE_KEYS = ("admitted", "wid", "all_down_for_s")

#: Floor sleep for an unadmitted answer carrying NO wait signal (no ``wid``, no
#: ``all_down_for_s``), used when the caller passed an EMPTY backoff schedule. The real
#: dispatcher never sends that shape — it long-polls server-side — so this only paces a
#: misrouted or degraded peer (OI-276, S66 review minor 1).
_UNPACED_POLL_SLEEP_S = 0.5


def _is_acquire_response(data: dict) -> bool:
    return any(k in data for k in _ACQUIRE_KEYS)


def _json(resp: httpx.Response) -> dict:
    try:
        data = resp.json()
    except Exception:  # noqa: BLE001 — a non-JSON body is just an opaque dispatcher error
        return {}
    return data if isinstance(data, dict) else {}
