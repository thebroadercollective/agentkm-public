"""OI-1323 (c2) / (c3): ROUTE-TRANSIENT and the ``dispatch.route_failing:<engine>`` alert (DESIGN-OI1323-r1 4 (c)).

Pure, like :mod:`km.dispatch.episodes` (the clock is injected; no I/O). km-dispatch feeds every forward outcome of an
engine with the client's LOGICAL call id (``X-KM-Call``, one per call, constant across its retries); a forward with no
id (a worker not yet restarted at DEP.07, a recovery trial, a non-km client) counts as its own call, which can vote and
fail but never recover (review n3).

ROUTE-TRANSIENT (c2). An engine is route-transient while at least one RECOVERY — a call that failed and later answered
2xx on a retry — lies in the trailing ``W_t`` (``km.common.transient_retry.route_transient_window_s``, 420 s under L2).
Every forwarded response then carries ``x-km-route-transient: open`` and the orchestrator's classifier treats a final
5xx as OUTAGE (free, R-122-8) instead of CHARGED. A request-specific 5xx re-sends the same body and never recovers, so
it cannot open the state by itself, and two bad jobs cannot keep each other free. Accepted residuals, stated: a bad
request whose final lands inside ``W_t`` of an UNRELATED real recovery is re-queued free (charged on a later attempt
outside any window; under a never-ending partial failure it re-queues free for as long as that alerted outage lasts,
like today's DOWN path); a failure tied to a CLASS of request (say only large bodies fail on a route) never recovers,
so those jobs are CHARGED and fail at max_attempts with the alert below open (review n4).

THE ALERT (c3), ``dispatch.route_failing:<engine>`` ("episode" already names the DOWN-opened outage): OPENS when at
least :data:`OPEN_MIN_CALLS` DISTINCT logical calls failed in the trailing :data:`VOTE_WINDOW_S` (one vote per call: its
first failure), job-bound or job-less, whatever the job count — so one job alone on a partly failing engine is seen.
One isolated failure retried ok opens nothing; a lone slow caller with fewer than 3 failing calls a minute opens
nothing while its retries absorb the failures (accepted: nothing is lost, review n6). HEAVY: the same key gets one more
row marked ``heavy`` when the failing share of the forwards ISSUED in the trailing minute is >= :data:`HEAVY_SHARE` over
>= :data:`HEAVY_MIN_OUTCOMES` outcomes; the engine stays in rotation (work-conserving: the ladder paces each call
without holding a slot and no job fails on the free verdict) and the admin decides. CLOSES quietly after ``W_t`` with no
counted failure: one clear row per opening; a later failure burst re-opens it as a new row. Severity WARN throughout.

OBSERVE MODE (OI-1353, the retrieval phase): the same alert, from the forwards km-dispatch only passes through
(``observed``: they hold no slot, carry no job and get no route-transient header, so its text promises neither a free
verdict nor a DOWN mark).
"""

from __future__ import annotations

import itertools
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

ROUTE_FAILING_KEY_PREFIX = "dispatch.route_failing:"
#: The response header km-dispatch sets on every forward to a route-transient engine (km.orchestrator.outage reads it).
ROUTE_TRANSIENT_HEADER = "x-km-route-transient"
#: The client's call headers (km.common.llm.CALL_ID_HEADER / CALL_ATTEMPT_HEADER; httpx headers are case-blind).
CALL_HEADER = "x-km-call"
ATTEMPT_HEADER = "x-km-attempt"
#: The outcome kinds that count as a failure here — the tracker's COUNTED set (km.dispatch.episodes).
FAIL_KINDS = frozenset({"5xx", "error", "client_timeout", "408"})
OK_KIND = "ok"
VOTE_WINDOW_S = 60.0
OPEN_MIN_CALLS = 3
HEAVY_SHARE = 0.5
HEAVY_MIN_OUTCOMES = 10
#: Busy-time bands of the failure signature (design section 0): S0 instant, S5 the tunnel's ~5 s, late (may have paid
#: a generation, >= the client's late_s), other.
S0_MAX_S = 1.0
S5_MIN_S, S5_MAX_S = 3.75, 11.0
LATE_MIN_S = 30.0


def signature(forward_s: float | None) -> str:
    if forward_s is None:
        return "unknown"
    if forward_s < S0_MAX_S:
        return "S0"
    if S5_MIN_S <= forward_s < S5_MAX_S:
        return "S5"
    if forward_s >= LATE_MIN_S:
        return "late"
    return "other"


@dataclass
class _Route:
    #: call id -> when it last failed (pruned beyond W_t): a 2xx of one of these is a RECOVERY.
    failed: dict[str, float] = field(default_factory=dict)
    recoveries: deque[float] = field(default_factory=deque)
    #: (time, call, job_id, signature) — one vote per call, at its first failure.
    votes: deque[tuple[float, str, int | None, str]] = field(default_factory=deque)
    voted: dict[str, float] = field(default_factory=dict)
    #: (issued_at, failed) of every ok / failed forward, by ISSUE time (the heavy share).
    outcomes: deque[tuple[float, bool]] = field(default_factory=deque)
    last_fail: float | None = None
    open: bool = False
    heavy: bool = False
    opened_at: float | None = None
    calls_failed: int = 0
    calls_recovered: int = 0
    #: fed by observe-mode forwards (the alert's wording and one fact only)
    observed: bool = False


class RouteWatch:
    """Per-engine route-transient state and the route_failing alert. ``alert(key, kind, ref)`` / ``clear(key, ref)``
    are the tracker's queue writers (one writer for the admin stream)."""

    def __init__(
        self,
        *,
        window_s: float,
        clock: Callable[[], float],
        alert: Callable[[str, str, dict[str, Any]], None],
        clear: Callable[[str, dict[str, Any]], None],
    ) -> None:
        self.window_s = float(window_s)
        self.clock = clock
        self._alert = alert
        self._clear = clear
        self._r: dict[str, _Route] = {}
        self._anon = itertools.count(1)
        self.openings = 0

    def _route(self, engine: str) -> _Route:
        r = self._r.get(engine)
        if r is None:
            r = self._r[engine] = _Route()
        return r

    def _prune(self, r: _Route, now: float) -> None:
        horizon = now - self.window_s
        for call, at in list(r.failed.items()):
            if at < horizon:
                del r.failed[call]
        while r.recoveries and r.recoveries[0] < horizon:
            r.recoveries.popleft()
        vote_horizon = now - VOTE_WINDOW_S
        while r.votes and r.votes[0][0] < vote_horizon:
            r.votes.popleft()
        keep = now - max(self.window_s, VOTE_WINDOW_S)
        for call, at in list(r.voted.items()):
            if at < keep:
                del r.voted[call]
        while r.outcomes and r.outcomes[0][0] < vote_horizon:
            r.outcomes.popleft()

    def note(
        self,
        engine: str,
        kind: str,
        *,
        call: str | None,
        job_id: int | None,
        issued_at: float | None,
        forward_s: float | None,
        observed: bool = False,
    ) -> None:
        """Feed one forward outcome (the tracker's kind). Kinds other than ok / a counted failure are no evidence."""
        failed = kind in FAIL_KINDS
        if not failed and kind != OK_KIND:
            return
        now = self.clock()
        r = self._route(engine)
        r.observed = observed
        self._prune(r, now)
        cid = call or f"anon:{next(self._anon)}"
        r.outcomes.append((issued_at if issued_at is not None else now, failed))
        if failed:
            if cid not in r.failed and cid not in r.voted:
                r.calls_failed += 1
            r.failed[cid] = now
            r.last_fail = now
            if cid not in r.voted:
                r.voted[cid] = now
                r.votes.append((now, cid, job_id, signature(forward_s)))
        elif call is not None and cid in r.failed:
            del r.failed[cid]
            r.recoveries.append(now)
            r.calls_recovered += 1
        self._evaluate(engine, r, now)

    def force_open(self, engine: str, facts: dict[str, Any]) -> bool:
        """Review r1 m3: open the alert for a reason the vote rule cannot see — the tracker's QUIET RUN (>= 3
        consecutive failures, no answer for ``down_quiet_s``, no forward since, so no DOWN mark yet: a lone unbound
        caller on a dead engine). Alert only, never a mark. True when this opened it (an open key is left as it is)."""
        now = self.clock()
        r = self._route(engine)
        if r.open:
            return False
        r.open, r.heavy, r.opened_at = True, False, now
        if r.last_fail is None:
            r.last_fail = now
        self.openings += 1
        self._alert(
            ROUTE_FAILING_KEY_PREFIX + engine,
            "route_failing",
            {
                **self._facts(engine, r, now),
                **facts,
                "heavy": False,
                "quiet_run": True,
                "detail": (
                    "consecutive failed forwards on this engine and NO answer since: the engine may be dead. "
                    if r.observed
                    else "consecutive failed forwards on this engine and NO answer since, but no forward has come back "
                    "to take a DOWN mark (the caller is pausing or gone): the engine may be dead. A DOWN mark follows "
                    "at the next failed forward; the admin decides. "
                )
                + _detail(heavy=False, window_s=self.window_s, observed=r.observed),
                "undo_hint": None,
            },
        )
        return True

    def transient(self, engine: str) -> bool:
        """ROUTE-TRANSIENT: a recovery on ``engine`` within the trailing ``W_t``."""
        r = self._r.get(engine)
        if r is None:
            return False
        now = self.clock()
        return any(at >= now - self.window_s for at in r.recoveries)

    def is_open(self, engine: str) -> bool:
        r = self._r.get(engine)
        return bool(r is not None and r.open)

    def tick(self) -> None:
        """The housekeeper's cadence: the quiet close (and a heavy reading) without waiting for a forward."""
        now = self.clock()
        for engine, r in list(self._r.items()):
            self._prune(r, now)
            self._evaluate(engine, r, now)

    @staticmethod
    def _issued(r: _Route, now: float) -> list[tuple[float, bool]]:
        """The outcomes of forwards ISSUED in the trailing minute (the deque is in completion order, so a pruned head
        can leave an older-issued entry behind it: filtered here, at read)."""
        horizon = now - VOTE_WINDOW_S
        return [o for o in r.outcomes if o[0] >= horizon]

    def _facts(self, engine: str, r: _Route, now: float) -> dict[str, Any]:
        issued = self._issued(r, now)
        n_fail = sum(1 for _, f in issued if f)
        jobs = sorted({j for _, _, j, _ in r.votes if j is not None})
        sigs: dict[str, int] = {}
        for _, _, _, s in r.votes:
            sigs[s] = sigs.get(s, 0) + 1
        return {
            "engine": engine,
            "failing_share": round(n_fail / len(issued), 4) if issued else None,
            "outcomes_issued_60s": len(issued),
            "calls_failing_60s": len(r.votes),
            "calls_failed": r.calls_failed,
            "calls_recovered": r.calls_recovered,
            "jobs": jobs,
            "jobless_calls": sum(1 for _, _, j, _ in r.votes if j is None),
            "route_transient": any(at >= now - self.window_s for at in r.recoveries),
            "signature": sigs,
            **({"observed": True} if r.observed else {}),
        }

    def _evaluate(self, engine: str, r: _Route, now: float) -> None:
        key = ROUTE_FAILING_KEY_PREFIX + engine
        if not r.open:
            if len(r.votes) >= OPEN_MIN_CALLS:
                r.open, r.heavy, r.opened_at = True, False, now
                self.openings += 1
                self._alert(
                    key,
                    "route_failing",
                    {
                        **self._facts(engine, r, now),
                        "heavy": False,
                        "detail": _detail(heavy=False, window_s=self.window_s, observed=r.observed),
                        "undo_hint": None,
                    },
                )
            else:
                return
        if r.last_fail is not None and now - r.last_fail >= self.window_s:
            facts = self._facts(engine, r, now)
            self._clear(
                key,
                {
                    "engine": engine,
                    "why": f"no failed forward for {self.window_s:g} s (quiet close)",
                    "open_s": round(now - (r.opened_at or now), 3),
                    "heavy": r.heavy,
                    "calls_failed": facts["calls_failed"],
                    "calls_recovered": facts["calls_recovered"],
                },
            )
            r.open, r.heavy, r.opened_at = False, False, None
            r.calls_failed = r.calls_recovered = 0
            return
        if not r.heavy:
            # review r1 m8: by ISSUE time a failure (~5 s) lands long before a success (30-70 s) of the same minute, so
            # this share reads HIGH while successes are still in flight — an alert line only, nothing acts on it
            issued = self._issued(r, now)
            n_fail = sum(1 for _, f in issued if f)
            if len(issued) >= HEAVY_MIN_OUTCOMES and n_fail / len(issued) >= HEAVY_SHARE:
                r.heavy = True
                self._alert(
                    key,
                    "route_failing",
                    {
                        **self._facts(engine, r, now),
                        "heavy": True,
                        "detail": _detail(heavy=True, window_s=self.window_s, observed=r.observed),
                        "undo_hint": None,
                    },
                )


def _detail(*, heavy: bool, window_s: float, observed: bool = False) -> str:
    base = (
        "km-dispatch sees failing forwards on this engine in the retrieval phase, where it only observes: calls are "
        "passed through, never held or refused, and no engine is taken out of rotation. Look at the gateway route and "
        f"the engine behind it. Closes after {window_s:g} s with no failed forward."
        if observed
        else "km-dispatch sees failing forwards from at least 3 distinct calls in a minute on this engine (any job count, "
        "job-less included). The engine stays in rotation; each call rides the client's transient ladder holding no "
        "slot, a final 5xx is FREE while a failed call recovered on a retry in the last "
        f"{window_s:g} s (route-transient) and a job's finished calls are kept (OI-1323). Closes after {window_s:g} s "
        "with no failed forward."
    )
    if heavy:
        base = (
            "HEAVY: half or more of the forwards issued in the last minute that have ENDED failed (successes take longer "
            "than failures, so the share reads high while they are in flight). "
            + base
            + " The admin decides (km dispatch / the serve); nothing is taken out of rotation automatically."
        )
    return base
