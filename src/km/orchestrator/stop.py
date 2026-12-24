"""Worker stop during an admission HOLD — free, never a death (plan OUTAGE Row 4; R-122-21).

systemd stops ``km-workers@`` with SIGTERM (then SIGKILL after 90 s). Before this module the only
SIGTERM handler in a worker was the gateway ledger's flush-and-die (OI-322): it flushes, restores
SIG_DFL and re-kills, so a job that was merely WAITING for an engine (at ``/acquire`` or at the OCR
job-start door) died with it, sat ``running`` until the stale reaper took it, and that claim was
CHARGED. The realistic end of an engine outage is a ``[hosts]`` edit plus the 45-worker restart
(R-122-1), so that charge is exactly the penalty R-122-21 forbids.

The process registry kept here has two counters under ONE lock:

* ``holding`` — threads parked at an admission point (the ``/acquire`` long poll and its ladder,
  the OCR door's retry). Registered with :func:`holding`; every hold sleep is :func:`hold_wait`,
  an ``Event.wait`` on :data:`HOLD_ABORT`, never ``time.sleep``.
* ``in_forward`` — tickets granted by ``/acquire`` whose forward has not been given back yet
  (:func:`forward_begin` at the grant, :func:`forward_end` when the ticket leaves the client's
  in-flight registry or is released). Token-keyed, so a double end is harmless.

On SIGTERM the handler (main thread) ONLY sets the stop flag; a decider THREAD takes the lock and
decides BEFORE ANY HOLDER WAKES (probe p31 r0: one Event for "stop" and "wake" let a woken holder
decrement ``holding`` before the decider read it, and the hold case died -15):

* ``in_forward == 0 and holding > 0`` -> set :data:`HOLD_ABORT`; every holder wakes and raises
  :class:`WorkerStopping` (no ticket presented) -> the orchestrator's outage arm re-queues the job
  FREE (``km.orchestrator.outage`` classifies it OUTAGE, plan Rows 1-2) -> ``worker_loop`` sees :func:`stop_requested` and returns -> exit 0 (a normal
  exit runs the ledger's atexit flush). Exit 0 and death by SIGTERM are the same to systemd here:
  ``Restart=on-failure`` restarts after neither, so ``systemctl restart`` behaves as before;
* otherwise (a forward in flight, or nothing holding) -> before OI-1345, the ledger's flush-and-die
  on the main thread (the job left ``running`` for the reaper, charged); now GRACEFUL too (below).

A grant that races the decision is closed by :func:`forward_begin`: it takes the same lock and
raises :class:`WorkerStopping` once :data:`HOLD_ABORT` is set, so the caller releases the ticket
instead of forwarding. Two properties the handler must keep: it NEVER takes the registry lock (the
main thread may be inside ``with _lock`` at the signal instant — a non-reentrant lock would
deadlock), and the die path runs on the MAIN thread (``signal.signal`` refuses anywhere else). A
decider that cannot decide within :data:`DECIDE_TIMEOUT_S` means die — today's outcome, never worse.

OI-1345 / OI-1340 (session 147, the clean hand-off): a stop is no longer a death whenever a forward is
in flight or nothing holds. The decider's verdict is now GRACEFUL in every case it decides (the die
delegate is left only for a decider that cannot decide within :data:`DECIDE_TIMEOUT_S`):

* :data:`HOLD_ABORT` is set as before (every hold wakes with :class:`WorkerStopping`; no later grant
  forwards), and every job registered with :func:`job_begin` has its ``cancel`` callback run on a
  separate thread (``LLMClient.abort_inflight``: its tickets go back to the dispatcher, which ends
  their forwards, and its in-flight sockets are shut down, so a blocked call wakes at once instead of
  at its read timeout). The job then fails, and ``km.orchestrator.core._fail_or_retry`` re-queues any
  failure that ends after a stop request FREE and at once (``outage_requeues + 1``, ``run_after`` now);
* a job that is doing no model work (a commit, a page build) runs on, but it is still REFUSED its commit
  (``km.orchestrator.core._refuse_if_cancelled``, after prepare and just before the done UPDATE) and
  re-queued FREE — every job running at a stop is handed back unless it already passed the before-done
  check; ``worker_loop`` then exits, never claiming again;
* the decider is also the stop's WATCHDOG: if a registered job is still running :data:`STOP_GRACE_S`
  after the signal, it runs that job's ``requeue`` callback (the same fenced FREE re-queue; the job's
  own later transition is then fenced out), flushes the gateway ledger and exits 0 — and it exits so
  at the grace in any case, so the worker is gone before the unit's ``TimeoutStopSec`` (90 s,
  ``deploy/systemd/km-workers@.service``) sends SIGKILL.

Why a forward in flight no longer dies charged: the charge (P-2) exists for a job that kills its
worker. A SIGTERM is a person's or systemd's stop, never the job's doing; a job that does kill its
worker still dies by SIGKILL / OOM / a crash, which no handler sees, and the reaper still charges it.

This module is a LEAF (stdlib only; the ledger is imported lazily on the die path): it is imported
by ``km.dispatch.client``, which ``km.orchestrator.core`` already imports. The handler installs
ONLY in ``km worker`` (never under km-api, whose uvicorn owns SIGTERM); because it installs FIRST,
``gateway_ledger.install_sigterm_flush`` (which refuses unless the disposition is SIG_DFL) never
installs in a worker, and its flush is reached by DELEGATION.
"""

from __future__ import annotations

import itertools
import logging
import os
import signal
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from km.common.logsafe import exc_shape

logger = logging.getLogger(__name__)

#: How long the main-thread handler waits for the decider's verdict before falling back to the
#: ledger's flush-and-die (p31's bound). Decided in microseconds unless the lock is wedged.
DECIDE_TIMEOUT_S = 2.0

#: OI-1345: how long a stopping worker's registered job may run on after the SIGTERM before the
#: decider re-queues it FREE itself and the process exits 0. It must sit well inside the unit's
#: ``TimeoutStopSec`` (90 s, set explicitly in ``deploy/systemd/km-workers@.service``; pinned by
#: tests/unit/orchestrator/test_stop_handoff.py), leaving room for the re-queue and the ledger flush.
STOP_GRACE_S = 60.0

#: OI-1345: the bound on the watchdog's own re-queue (a DB write) before the process exits anyway.
REQUEUE_JOIN_S = 15.0

#: Set by the decider when the stop is FREE: every hold wakes and raises WorkerStopping, and every
#: later grant / hold refuses. Never cleared in a live process (the worker is exiting).
HOLD_ABORT = threading.Event()

_lock = threading.Lock()
_holding = 0
_forwards: set[int] = set()
_tokens = itertools.count(1)
_stop_requested = threading.Event()
_decided = threading.Event()
_verdict: dict = {}
_installed = False
_grace_s = STOP_GRACE_S
#: OI-1345: the jobs this process is running, token -> (cancel, requeue). Under ``_lock``.
_jobs: dict[int, tuple[Callable[[], object], Callable[[], object] | None]] = {}
_jobs_empty = threading.Event()
_jobs_empty.set()


class WorkerStopping(RuntimeError):
    """The worker is stopping while this job only HELD at an admission point.

    No forward was in flight, so nothing was sent to an engine on this attempt: plan OUTAGE Row 1
    classifies the class OUTAGE (``km.orchestrator.outage``; ``outage`` is True) and Row 2's arm
    re-queues the job with its attempts unchanged.
    """

    outage = True

    def __init__(self, message: str, *, where: str = "acquire") -> None:
        super().__init__(message)
        self.where = where


def stop_requested() -> bool:
    """True once a SIGTERM reached this worker (whatever the verdict)."""
    return _stop_requested.is_set()


def stop_wait(timeout_s: float) -> bool:
    """The worker loop's idle sleep (OI-1345): returns at once when a stop is requested (True), else
    after ``timeout_s`` (False). A bare ``time.sleep`` resumes after the handler returns (PEP 475)."""
    return _stop_requested.wait(max(0.0, float(timeout_s)))


def job_begin(cancel: Callable[[], object], requeue: Callable[[], object] | None = None) -> int:
    """Register a running job (OI-1340 / OI-1345); returns its token for :func:`job_end`.

    ``cancel`` ends the job's model calls (``LLMClient.abort_inflight``); ``requeue`` re-queues the job
    FREE under its fence (the watchdog's last resort). Both run on stop threads, never on the signal
    handler, and any exception they raise is logged and swallowed. A job that begins after a stop was
    decided is cancelled at once (its calls are refused anyway)."""
    with _lock:
        token = next(_tokens)
        _jobs[token] = (cancel, requeue)
        _jobs_empty.clear()
        # HOLD_ABORT is set under this lock in the same step that captures the jobs to cancel, so a
        # job registers either before that capture (and is cancelled with it) or sees the flag here.
        late = HOLD_ABORT.is_set()
    if late:
        _safe_call(cancel, "cancel")
    return token


def job_end(token: int | None) -> None:
    """The job of ``token`` is over (any outcome). Idempotent; ``None`` is a no-op."""
    if token is None:
        return
    with _lock:
        _jobs.pop(token, None)
        if not _jobs:
            _jobs_empty.set()


def running_jobs() -> int:
    """How many jobs are registered (diagnostics and tests)."""
    with _lock:
        return len(_jobs)


def _safe_call(fn: Callable[[], object], what: str) -> None:
    try:
        fn()
    except Exception as exc:  # noqa: BLE001 — a stop step must never raise out of a stop thread
        logger.error("stop: job %s failed (swallowed): %s", what, exc_shape(exc))


def counts() -> tuple[int, int]:
    """``(holding, in_forward)`` — a snapshot under the registry lock (diagnostics and tests)."""
    with _lock:
        return _holding, len(_forwards)


def _stopping(where: str) -> WorkerStopping:
    return WorkerStopping(
        f"worker stopping (SIGTERM) while this job held at {where}; no forward in flight, so the "
        "job is re-queued without penalty (R-122-21)",
        where=where,
    )


def check_abort(where: str) -> None:
    """Raise :class:`WorkerStopping` if a free stop has been decided."""
    if HOLD_ABORT.is_set():
        raise _stopping(where)


@contextmanager
def holding(where: str) -> Iterator[None]:
    """Register the calling thread as HOLDING for the block (refuses once a stop is decided)."""
    global _holding
    with _lock:
        if HOLD_ABORT.is_set():
            raise _stopping(where)
        _holding += 1
    try:
        yield
    finally:
        with _lock:
            _holding -= 1


def hold_wait(step_s: float, where: str) -> None:
    """One hold sleep: ``Event.wait`` on :data:`HOLD_ABORT`; raises :class:`WorkerStopping` when
    the wait was ended by a free stop rather than by its timeout."""
    if HOLD_ABORT.wait(max(0.0, float(step_s))):
        raise _stopping(where)


def forward_begin(where: str = "acquire") -> int:
    """Count one forward as IN FLIGHT and return its token — or raise :class:`WorkerStopping`
    if a free stop was already decided (the admit-during-decision race: release, never send)."""
    with _lock:
        if HOLD_ABORT.is_set():
            raise _stopping(where)
        token = next(_tokens)
        _forwards.add(token)
        return token


def forward_end(token: int | None) -> None:
    """The forward of ``token`` is over (or never happened). Idempotent; ``None`` is a no-op."""
    if token is None:
        return
    with _lock:
        _forwards.discard(token)


def _decide() -> None:
    """The decider thread: wait for the stop flag, decide under the lock BEFORE waking, then cancel the
    registered jobs' calls and watch the grace (OI-1345)."""
    _stop_requested.wait()
    with _lock:
        free = not _forwards and _holding > 0
        _verdict.update(
            free=free,
            graceful=True,
            holding=_holding,
            in_forward=len(_forwards),
            jobs=len(_jobs),
        )
        HOLD_ABORT.set()
        cancels = [c for c, _ in _jobs.values()]
    _decided.set()
    if cancels:
        # On its own thread: a /release to a wedged dispatcher must not delay the watchdog below.
        threading.Thread(
            target=lambda: [_safe_call(c, "cancel") for c in cancels],
            name="km-stop-cancel",
            daemon=True,
        ).start()
    _watch_grace()


def _watch_grace() -> None:
    """The stop's watchdog: wait up to the grace for the registered jobs to end; re-queue FREE any
    still running; then end the process at the grace whatever the main thread is doing (a normal exit
    before then wins — this is a daemon thread)."""
    deadline = time.monotonic() + _grace_s
    if not _jobs_empty.wait(_grace_s):
        with _lock:
            requeues = [r for _, r in _jobs.values() if r is not None]
        logger.warning(
            "stop: %d job(s) still running %.0fs after SIGTERM — re-queued FREE by the watchdog (OI-1345)",
            len(requeues),
            _grace_s,
        )
        if requeues:
            t = threading.Thread(
                target=lambda: [_safe_call(r, "requeue") for r in requeues],
                name="km-stop-requeue",
                daemon=True,
            )
            t.start()
            t.join(REQUEUE_JOIN_S)
        _exit_now(0)
        return
    left = deadline - time.monotonic()
    if left > 0:
        time.sleep(left)
    logger.warning("stop: the worker had not exited %.0fs after SIGTERM — exiting now", _grace_s)
    _exit_now(0)


def _exit_now(code: int) -> None:
    """Flush the gateway ledger (bounded), then end the process from this thread (a seam: tests)."""
    try:
        from km.common import gateway_ledger

        gateway_ledger.flush(lock_timeout_s=gateway_ledger.SIGTERM_LOCK_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 — exiting regardless
        logger.error("stop: ledger flush before exit failed (swallowed): %s", exc_shape(exc))
    os._exit(code)


def _delegate(signum: int, frame: object) -> None:
    """Today's path: the gateway ledger's flush, then death by SIGTERM (main thread only)."""
    try:
        from km.common import gateway_ledger

        gateway_ledger.sigterm_flush_and_die(signum, frame)
    except Exception as exc:  # noqa: BLE001 — a dying process must not raise out of a handler
        logger.error("stop: ledger flush-and-die failed (%s); dying by SIGTERM", exc_shape(exc))
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGTERM)


def _handler(signum: int, frame: object) -> None:
    """SIGTERM: set the flag ONLY (never the lock), wait for the verdict, die unless free.

    Logging from inside this handler is safe: it runs on the MAIN thread, and logging's module and
    handler locks are RLocks, so a signal that lands while the main thread is inside a log call
    re-enters the same thread's lock rather than deadlocking.
    """
    _stop_requested.set()
    _decided.wait(DECIDE_TIMEOUT_S)
    if _verdict.get("graceful"):
        logger.warning(
            "stop: SIGTERM with %d holder(s), %d forward(s) in flight and %d job(s) running — "
            "the calls are cancelled, the job is re-queued FREE and the worker exits 0 within "
            "%.0fs (plan OUTAGE Row 4; OI-1345)",
            _verdict.get("holding", 0),
            _verdict.get("in_forward", 0),
            _verdict.get("jobs", 0),
            _grace_s,
        )
        return
    _delegate(signum, frame)


def install_worker_sigterm() -> bool:
    """Install the worker's SIGTERM handler + decider. Main thread only; idempotent; True when
    installed by this call. Called by ``km worker`` BEFORE anything claims a job."""
    global _installed
    if _installed:
        return False
    if threading.current_thread() is not threading.main_thread():
        return False
    signal.signal(signal.SIGTERM, _handler)
    threading.Thread(target=_decide, name="km-stop-decider", daemon=True).start()
    _installed = True
    return True


def _reset_for_tests() -> None:
    """Restore the process-wide state (unit tests only; never in a live worker)."""
    global _holding, _installed, _grace_s
    with _lock:
        _holding = 0
        _forwards.clear()
        _jobs.clear()
    _jobs_empty.set()
    HOLD_ABORT.clear()
    _stop_requested.clear()
    _decided.clear()
    _verdict.clear()
    _installed = False
    _grace_s = STOP_GRACE_S
