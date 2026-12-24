"""OI-30 / M32 — the `/ask` concurrency semaphore (admission control).

M32 pins the client-side limits for every endpoint family and, for generation, names
**"client semaphores of 2 concurrent `/ask` compositions + 2 concurrent pipeline calls"**.
The pipeline half has always existed (the worker pools ARE the bound). The `/ask` half was
never built — verified absent in session 12 and again here — so an unbounded number of
simultaneous asks could each open a composition stream against a single generation endpoint
whose engine serves `max_num_seqs = 8`, on a host whose measured ceiling is ~8 concurrent
requests TOTAL (owner rule, 2026-07-24). Past that point timeouts dominate and every
in-flight answer degrades together, which is the worst available failure shape: nobody gets
an answer and nothing says why.

**REJECT, NOT QUEUE — and why.** M32 says "semaphore" and says nothing about what happens to
the (N+1)-th ask; the OI-30 row is equally silent, and the explicit "N simultaneous asks"
target is a deferred owner decision. Faced with that genuine ambiguity the choice recorded
here is **reject with HTTP 429 + `Retry-After`**, because:

* `/ask` is an interactive SSE stream. A queued request holds a connection, a worker thread
  and a `Retry-After`-less client for an unbounded time, and the user cannot tell "queued"
  from "hung" — the same undiscoverable-degradation class OI-29 exists to kill. A 429 is
  self-describing and immediately actionable.
* A 429 preserves the point-path floor's meaning: an answer that IS produced was produced
  under the concurrency the model plane was sized for. A queued answer produced 90 s late
  under contention is a quality claim nobody measured.

Queueing is nevertheless available and is one config key: ``ask_admission_timeout_s > 0``
makes admission wait that long for a slot before rejecting. The default is ``0.0`` (reject
immediately). Changing the default is an owner decision, not a code change.

**Limits are per PROCESS.** ``ASK_ADMISSION`` is a module-level singleton, so the bound is
per `km-api` worker process. `km-api` runs single-process today; if it is ever scaled to
multiple uvicorn workers, the effective bound multiplies and this docstring is the place the
next reader finds that out. A cross-process bound would need Postgres or Redis state and is
deliberately NOT built for a two-slot limit.

``limit <= 0`` disables admission control entirely (unbounded) — the escape hatch for a
measurement run that must not be shaped by the guard.
"""

from __future__ import annotations

import threading
import time
from typing import Any

__all__ = [
    "AskAdmission",
    "ASK_ADMISSION",
    "DEFAULT_ASK_MAX_CONCURRENT",
    "DEFAULT_ASK_ADMISSION_TIMEOUT_S",
    "DEFAULT_ASK_RETRY_AFTER_S",
    "ask_limits",
]

#: M32's number, verbatim: "2 concurrent /ask compositions".
DEFAULT_ASK_MAX_CONCURRENT = 2

#: Seconds an over-limit ask waits for a slot before being rejected. 0.0 = reject
#: immediately (the recorded default; see the module docstring).
DEFAULT_ASK_ADMISSION_TIMEOUT_S = 0.0

#: `Retry-After` seconds on the 429. Sized to a short composition, not a long one — a client
#: that retries too early gets another 429, which is cheap; one that retries too late has
#: idled the model plane.
DEFAULT_ASK_RETRY_AFTER_S = 5


class AskAdmission:
    """A resizable counting gate for in-flight `/ask` compositions.

    NOT a ``threading.Semaphore``: the limit is read from the ADMIN-EDITABLE config on every
    request (``retrieval.*`` is admin-editable and the `/ask` route already merges the config
    table per request), so the capacity must be a per-call argument rather than baked into
    the object at construction. A `Semaphore` would pin the limit to process start and an
    admin's edit would silently do nothing — an OI-29-class surprise.

    Thread-safe; ``acquire``/``release`` are called from the request thread and the SSE
    worker thread respectively.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._in_flight = 0
        self._rejected = 0

    @property
    def in_flight(self) -> int:
        with self._cond:
            return self._in_flight

    @property
    def rejected(self) -> int:
        """Total rejections since process start (observability; monotonic)."""
        with self._cond:
            return self._rejected

    def acquire(self, limit: int, *, timeout_s: float = 0.0) -> bool:
        """Take a slot. Returns False (and takes nothing) when the gate is full.

        ``timeout_s`` is the maximum wait for a slot; ``0.0`` never waits. ``limit <= 0``
        means unbounded and always admits.
        """
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        with self._cond:
            if limit <= 0:
                self._in_flight += 1
                return True
            while self._in_flight >= limit:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._rejected += 1
                    return False
                self._cond.wait(remaining)
            self._in_flight += 1
            return True

    def release(self) -> None:
        """Give a slot back. Idempotent-safe: never drives the counter below zero."""
        with self._cond:
            if self._in_flight > 0:
                self._in_flight -= 1
            self._cond.notify()

    def reset(self) -> None:
        """Drop all state (tests only)."""
        with self._cond:
            self._in_flight = 0
            self._rejected = 0
            self._cond.notify_all()


#: Process-wide gate. See the "Limits are per PROCESS" note above.
ASK_ADMISSION = AskAdmission()


def ask_limits(cfg: Any) -> tuple[int, float, int]:
    """Resolve ``(max_concurrent, admission_timeout_s, retry_after_s)`` from config.

    Reads ``[retrieval] ask_max_concurrent`` / ``ask_admission_timeout_s`` /
    ``ask_retry_after_s``, each defaulting to the module constant so the guard is live even
    on a deployment whose ``km.toml`` predates the keys. Accepts a ``Config`` or a plain
    (merged/effective) toml dict.

    A malformed value falls back to the default rather than 500-ing the ask: admission
    control must never be the reason an answer is denied.
    """
    from km.common.config import Config, cfg_value

    toml = cfg.toml if isinstance(cfg, Config) else cfg

    def _num(key: str, default, cast):
        try:
            return cast(cfg_value(toml, key, default))
        except Exception:  # noqa: BLE001 — a bad tuning value must not deny answers
            return default

    return (
        _num("retrieval.ask_max_concurrent", DEFAULT_ASK_MAX_CONCURRENT, int),
        max(0.0, _num("retrieval.ask_admission_timeout_s", DEFAULT_ASK_ADMISSION_TIMEOUT_S, float)),
        max(1, _num("retrieval.ask_retry_after_s", DEFAULT_ASK_RETRY_AFTER_S, int)),
    )
