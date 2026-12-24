"""The dispatcher's outage EPISODES, its timeout-CONFIGURATION detector and the R-122-32 SUSPECT (plan OUTAGE Row 3
(a), (b), (e); lane OUT-B).

Pure, like :mod:`km.dispatch.policy`: the clock is injected and there is no I/O. The server feeds it every forward
OUTCOME (by kind), every DOWN mark, every restore and every housekeeper tick; it queues the rows the admin alert stream
needs (``health.alert`` / ``health.clear``, the stream ``km status`` / ``km health`` / ``GET /api/health`` render) and
the ``dispatch.alert`` rows the frozen scorers read. The server's 60 s audit mirror writes them in its one transaction.

Owner rulings served (eval/reports/session-122/owner-rulings.txt): R-122-8 (an outage costs no attempt; the admin is
notified ONCE per outage), R-122-21 / 22 / 29 (a timeout is never a page or document fault: an engine that completed
work after our request gave up, or a DOWN reached by timeouts alone on an engine that then answers ``/v1/models``,
raises the timeout-CONFIGURATION alert), R-122-28 (a derived-timeout breach raises that alert, never a cap trim — this
module neither builds nor reads a cap-trim surface), R-122-32 (the outage alert NAMES the suspect when one job alone
keeps downing an idle engine; NO automatic charge — the admin decides; naming is a FACT, never a verdict).

Outcome kinds (:data:`COUNTED` count toward ``DOWN_AFTER_CONSECUTIVE`` like a 5xx did before):
  ``ok``             a 2xx — resets the run (and the suspect evidence);
  ``5xx``            the upstream answered >= 500;
  ``error``          the dispatcher's own transport 502 (it could not reach the gateway);
  ``client_timeout`` a 499 'disconnect' whose duration + the watch granularity reached the read timeout the client
                     DECLARED (``X-KM-Read-Timeout-S``) — the client gave up at its own deadline;
  ``408``            the gateway's own timeout;
  ``other``          any other status (a 4xx about THIS request) — resets the counter as before, not the suspect
                     evidence (it is not a 2xx).
A plain disconnect / ``/release`` cancel is no evidence either way and is never fed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from km.dispatch.route_watch import ROUTE_FAILING_KEY_PREFIX, RouteWatch
from km.health.types import WARN

OUTAGE_KEY_PREFIX = "dispatch.engine_outage:"
TIMEOUT_CONFIG_KEY_PREFIX = "dispatch.timeout_config:"
GATEWAY_MIRROR_KEY = TIMEOUT_CONFIG_KEY_PREFIX + "gateway_mirror"
#: The orchestrator-side keys (plan Row 3 (d), written by ``km.orchestrator.outage.write_outage_alert``) that ONLY
#: km-dispatch closes: the dispatcher key at its start-up, both on a mirror cycle that saw a 2xx forward (a 2xx proves
#: the dispatcher and the gateway answer). Spelled here, not imported, so this pure module stays import-light; the
#: lockstep is pinned by ``tests/unit/dispatch/test_episodes.py``.
ORCH_OUTAGE_KEYS = ("orchestrator.outage:dispatcher", "orchestrator.outage:gateway")
ORCH_CLIENT_POOL_KEY = "orchestrator.timeout_config:client_pool"
#: OI-618 NIT-2: a cached hold (``held_docs``) older than this is evicted by :meth:`Tracker.tick` — the cache serves the
#: held job's ONE further cycle (consumed by the mark that reads it); an entry that cycle never consumed (the job
#: finished cleanly) must not live for the process lifetime. The mirror re-caches it whenever it reads the hold again.
HELD_DOC_TTL_S = 3600.0

KIND_OK = "ok"
COUNTED = frozenset({"5xx", "error", "client_timeout", "408"})
TIMEOUT_KINDS = frozenset({"client_timeout", "408"})
#: The trigger-class names the episode ref carries (plan Row 3 (a)).
TRIGGER_CLASS = {
    "5xx": "5xx",
    "error": "transport_502",
    "client_timeout": "client_timeout",
    "408": "408",
}

ALERT = "health.alert"
CLEAR = "health.clear"
DISPATCH_ALERT = "dispatch.alert"
TIMEOUT_CONFIG_ALERT_KIND = "DISPATCH_TIMEOUT_CONFIG"

ACT_HINT = 'km jobs hold --doc-id <uuid> --reason "<why>" (dry run first; --apply writes)'
NO_DOC_NOTE = "no document: km jobs hold cannot hold this job"


@dataclass(frozen=True)
class Who:
    """The job a forward was admitted for (the ticket's waiter, built from the /acquire payload)."""

    job_id: int | None = None
    doc_id: str | None = None
    stage: str | None = None

    def ids(self) -> dict[str, Any]:
        return {"job_id": self.job_id, "doc_id": self.doc_id, "stage": self.stage}


@dataclass(frozen=True)
class Emit:
    """One row for the audit mirror. ``action`` is ``health.alert`` | ``health.clear`` | ``dispatch.alert``."""

    action: str
    ref: dict[str, Any]


@dataclass
class _Episode:
    engine: str
    opened_at: float
    restored_at: float | None = None
    #: A seeded episode (open in the stream at start-up) has no restore event: only a 2xx from a ticket issued after
    #: the seed closes it (never the quiet close — the engine's state before the restart is unknown).
    seeded_at: float | None = None
    suspect: dict[str, Any] | None = None
    corrected: bool = False
    cycles: int = 0


@dataclass
class _Engine:
    fail: int = 0
    run: list[tuple[str, Who | None]] = field(default_factory=list)
    #: The run that reached the mark, copied AT the mark (the restore resets the counter, so _restore cannot recompute
    #: it — plan Row 3 (b), Fable r1 MAJOR-1).
    down_run: list[tuple[str, Who | None]] = field(default_factory=list)
    last_restore: float | None = None
    #: OI-1323 (c1): when the current failure run began (None = no run). With ``down_quiet_s`` > 0 a 2xx (or any
    #: other resetting outcome) of a forward ISSUED BEFORE this instant resets neither the count nor this clock.
    first_fail_at: float | None = None
    #: review r1 m3: the current run's quiet clock ran out with no forward since, and the admin was told (once a run).
    quiet_alerted: bool = False
    #: R-122-32 evidence: the single job of the latest DOWN run (None = not single), and whether ANY 2xx landed on the
    #: engine since that mark. Both survive an episode's quiet close — that is what lets a re-DOWN re-open AND name.
    prev_single: Who | None = None
    ok_since_mark: bool = True
    pending_timeout: dict[str, Any] | None = None


def composition(run: list[tuple[str, Who | None]]) -> tuple[dict[str, int], Who | None]:
    """``(failures_by_job {job_id: n}, the single job or None)`` of a failure run. A failure with no job id makes the
    run NOT single (it cannot be attributed)."""
    by_job: dict[str, int] = {}
    ids: set[int] = set()
    anonymous = False
    last: Who | None = None
    for _kind, who in run:
        if who is None or who.job_id is None:
            anonymous = True
            by_job["null"] = by_job.get("null", 0) + 1
            continue
        ids.add(int(who.job_id))
        by_job[str(who.job_id)] = by_job.get(str(who.job_id), 0) + 1
        last = who
    single = last if (len(ids) == 1 and not anonymous) else None
    return by_job, single


class Tracker:
    """Per-engine failure runs, DOWN marks, outage episodes, the timeout-configuration detector and the suspect."""

    def __init__(
        self,
        *,
        down_after: int,
        quiet_close_s: float,
        clock: Callable[[], float],
        on_emit: Callable[[Emit], None] | None = None,
        max_pending: int = 200,
        down_quiet_s: float = 0.0,
        transient_window_s: float = 420.0,
    ) -> None:
        self.down_after = int(down_after)
        #: OI-1323 (c1): a DOWN also needs this long since the run's first failure with no 2xx from a forward issued
        #: after it (0 = today's rule: ``down_after`` consecutive counted failures alone).
        self.down_quiet_s = float(down_quiet_s)
        #: Called with every queued row (the server logs it at WARNING NOW — the mirror can be unavailable, and a row
        #: that exists only in a queue nobody can read is a silent degradation).
        self.on_emit = on_emit
        self.max_pending = int(max_pending)
        self.dropped = 0
        self.quiet_close_s = float(quiet_close_s)
        self.clock = clock
        self._eng: dict[str, _Engine] = {}
        #: engine -> consecutive counted failures (the server exposes this dict as ``app.state.engine_fail``).
        self.fail: dict[str, int] = {}
        #: engines this process has marked down (exposed as ``app.state.down``).
        self.down: set[str] = set()
        self.episodes: dict[str, _Episode] = {}
        #: timeout-configuration keys raised since this process loaded its configuration (once per key until reload).
        self.config_open: set[str] = set()
        #: doc_id -> the hold's audit id, cached from the mirror's PK reads (Row 3 (e): the held job's last DOWN).
        self.held_docs: dict[str, int] = {}
        #: doc_id -> when it was cached (OI-618 NIT-2: the TTL eviction in :meth:`tick`).
        self.held_at: dict[str, float] = {}
        self.saw_2xx = False
        self.pending: list[Emit] = []
        # Replay counters (the E-final restore-modelled pin reads them; report-only otherwise).
        self.marks = 0
        self.candidate_pairs = 0
        self.named = 0
        #: OI-1323 (c2)/(c3): route-transient and the route_failing alert, writing through this tracker's queue.
        self.routes = RouteWatch(
            window_s=transient_window_s, clock=clock, alert=self._alert, clear=self._clear
        )

    # ---- helpers -------------------------------------------------------------------------------------------------
    def _e(self, engine: str) -> _Engine:
        st = self._eng.get(engine)
        if st is None:
            st = self._eng[engine] = _Engine()
        return st

    def _emit(self, action: str, ref: dict[str, Any]) -> None:
        e = Emit(action, ref)
        if self.on_emit is not None:
            try:
                self.on_emit(e)
            except Exception:  # noqa: BLE001, S110 — a log hook never fails the tracker
                pass
        while len(self.pending) >= self.max_pending:
            self.pending.pop(
                0
            )  # bounded like the server's alert queue; every row was logged when raised
            self.dropped += 1
        self.pending.append(e)

    def _alert(self, key: str, kind: str, ref: dict[str, Any]) -> None:
        self._emit(ALERT, {"key": key, "kind": kind, "severity": WARN, **ref})

    def _clear(self, key: str, ref: dict[str, Any]) -> None:
        self._emit(CLEAR, {"key": key, **ref})

    def record(self, action: str, ref: dict[str, Any]) -> None:
        """Queue one plain audit row for the mirror (OI-590: ``dispatch.reload``) — logged when queued, like every row."""
        self._emit(action, ref)

    def drain(self) -> list[Emit]:
        out, self.pending = self.pending, []
        return out

    def requeue(self, emits: list[Emit]) -> None:
        """Put rows a failed mirror write did not persist back at the FRONT (best-effort, like the mirror)."""
        self.pending[:0] = emits

    # ---- (b) the timeout-configuration alert ---------------------------------------------------------------------
    def config_alert(self, suffix: str, trigger: str, facts: dict[str, Any]) -> bool:
        """Raise ``dispatch.timeout_config:<suffix>`` ONCE until the configuration reloads: one DISPATCH_TIMEOUT_CONFIG
        ``dispatch.alert`` row + one ``health.alert``. A notification only — no counter, no cap, no item is touched
        (R-122-28 / R-122-29). True when raised."""
        key = TIMEOUT_CONFIG_KEY_PREFIX + suffix
        if key in self.config_open:
            return False
        self.config_open.add(key)
        ref = {"engine": suffix, "trigger": trigger, **facts}
        self._emit(DISPATCH_ALERT, {"kind": TIMEOUT_CONFIG_ALERT_KIND, "key": key, **ref})
        self._alert(
            key,
            "timeout_config",
            {
                **ref,
                "detail": _config_detail(trigger),
                "undo_hint": None,
            },
        )
        return True

    def ceiling(self, engine: str, facts: dict[str, Any]) -> bool:
        """Plan Row 3 (b) r3: a forward carrying ``X-KM-Deadline-Ceiling-T-S`` (its budget cannot fit the gateway's
        timeout at the current rate) raises the alert BEFORE it is sent; the forward itself proceeds unchanged."""
        return self.config_alert(engine, "gateway_timeout_below_budget_at_rate", facts)

    def gateway_mirror(self, state: dict[str, Any]) -> bool:
        """Plan TIMEOUT row 4f's compare (start-up AND, since OI-618, every re-read): a ``disagree`` or ``unreadable``
        reading raises the alert under ``dispatch.timeout_config:gateway_mirror`` (once while open); an ``agree``
        reading CLOSES an open key with one ``health.clear`` (OI-618: a gateway briefly down at start-up left a
        standing WARN), after which a new disagreement raises again. ``not_compared`` does nothing. True = raised."""
        verdict = state.get("state")
        if verdict == "agree":
            if GATEWAY_MIRROR_KEY in self.config_open:
                self.config_open.discard(GATEWAY_MIRROR_KEY)
                self._clear(
                    GATEWAY_MIRROR_KEY,
                    {
                        "why": "gateway timeout setting agrees with the mirror (re-read, OI-618)",
                        "mirror": state.get("mirror"),
                        "served_by_alias": state.get("served_by_alias"),
                    },
                )
            return False
        if verdict not in ("disagree", "unreadable"):
            return False
        return self.config_alert(
            "gateway_mirror",
            f"gateway_mirror_{verdict}",
            {
                "mirror": state.get("mirror"),
                "served_by_alias": state.get("served_by_alias"),
                "agree": state.get("agree"),
            },
        )

    # ---- forward outcomes ----------------------------------------------------------------------------------------
    def note(
        self,
        engine: str,
        kind: str,
        who: Who | None = None,
        *,
        issued_at: float | None = None,
        facts: dict[str, Any] | None = None,
        call: str | None = None,
        forward_s: float | None = None,
    ) -> bool:
        """Feed one forward outcome. Returns True when this outcome takes the engine to the DOWN threshold (the caller
        then marks it down in the scheduler and calls :meth:`mark`).

        OI-1323: ``call`` is the client's logical call id (``X-KM-Call``) and ``forward_s`` the forward's duration —
        both feed :class:`~km.dispatch.route_watch.RouteWatch` only. With ``down_quiet_s`` > 0 an outcome of a forward
        issued BEFORE the run's first failure (a straggler still finishing on a route that is dead for new requests)
        resets neither the run's count nor its clock (review n2); every other effect of a 2xx is unchanged."""
        st = self._e(engine)
        now = self.clock()
        self.routes.note(
            engine,
            kind,
            call=call,
            job_id=who.job_id if who is not None else None,
            issued_at=issued_at,
            forward_s=forward_s,
        )
        straggler = (
            self.down_quiet_s > 0
            and st.first_fail_at is not None
            and issued_at is not None
            and issued_at < st.first_fail_at
        )
        if kind == KIND_OK:
            if not straggler:
                st.fail = 0
                st.run = []
                st.first_fail_at = None
                st.quiet_alerted = False
                self.fail[engine] = 0
            st.prev_single = None
            st.ok_since_mark = True
            self.saw_2xx = True
            pend = st.pending_timeout
            if pend is not None and engine not in self.down:
                st.pending_timeout = None
                self.config_alert(
                    engine,
                    "next_2xx",
                    {
                        **pend,
                        "completed_after_s": round(now - float(pend.get("at") or now), 3),
                        "completing": dict(facts or {}),
                    },
                )
            self._maybe_close_on_2xx(engine, issued_at)
            return False
        if kind not in COUNTED:
            if not straggler:
                st.fail = 0
                st.run = []
                st.first_fail_at = None
                st.quiet_alerted = False
                self.fail[engine] = 0
            return False
        if st.fail == 0 or st.first_fail_at is None:
            st.first_fail_at = now
        st.fail += 1
        st.run.append((kind, who))
        self.fail[engine] = st.fail
        if kind in TIMEOUT_KINDS and engine not in self.down:
            st.pending_timeout = {
                "timeout_kind": kind,
                **(facts or {}),
                **(who.ids() if who else {}),
                "at": now,
            }
        ep = self.episodes.get(engine)
        if (
            ep is not None
            and ep.suspect is not None
            and not ep.corrected
            and not ep.suspect.get("held")
            and (who is None or who.job_id != ep.suspect.get("job_id"))
        ):
            # Row 3 (e): a failure from a DIFFERENT job in a suspect episode — ONE correction row, never re-named.
            ep.corrected = True
            prev = ep.suspect
            ep.suspect = None
            self._alert(
                OUTAGE_KEY_PREFIX + engine,
                "engine_outage",
                {
                    "engine": engine,
                    "suspect": None,
                    "correction": (
                        f"failures from more than one job (job {prev.get('job_id')} and "
                        f"{who.job_id if who else None}) — no single suspect in this outage"
                    ),
                    "detail": "the earlier suspect naming is withdrawn for this episode",
                    "undo_hint": None,
                },
            )
        return self._down_due(engine, st, now)

    def observe(
        self,
        engine: str,
        kind: str,
        *,
        call: str | None,
        issued_at: float | None,
        forward_s: float | None,
    ) -> None:
        """OI-1353: one outcome of an OBSERVE-mode forward (retrieval phase; no ticket, no job). It feeds the
        route_failing alert only: the vote rule, and the run :meth:`tick`'s quiet-run rule reads (a lone caller on a dead
        engine never gives three failing calls in a minute). No DOWN count (``fail``), no mark, no episode."""
        self.routes.note(
            engine,
            kind,
            call=call,
            job_id=None,
            issued_at=issued_at,
            forward_s=forward_s,
            observed=True,
        )
        st = self._e(engine)
        if kind in COUNTED:
            if st.fail == 0:
                st.first_fail_at = self.clock()
            st.fail += 1
        else:
            st.fail, st.first_fail_at, st.quiet_alerted = 0, None, False

    def _down_due(self, engine: str, st: _Engine, now: float) -> bool:
        """The DOWN rule (OI-1323 c1): ``down_after`` consecutive counted failures AND, with ``down_quiet_s`` > 0, at
        least that long since the run's first failure (no 2xx from a forward issued after it, which would have reset
        the run). A dead route gives no post-failure 2xx at all, so the value only delays its mark. Evaluated at each
        forward's outcome only (a dead route keeps producing failures as its callers retry; marking between outcomes
        as well would have taken 3 more marks on 12-20, review-tools/m8.py + the lane's m8b.py)."""
        if st.fail < self.down_after or engine in self.down:
            return False
        if self.down_quiet_s <= 0:
            return True
        return st.first_fail_at is not None and now - st.first_fail_at >= self.down_quiet_s

    def route_transient(self, engine: str) -> bool:
        """OI-1323 (c2): the engine is ROUTE-TRANSIENT (a failed call recovered on a retry within ``W_t``)."""
        return self.routes.transient(engine)

    def mark(self, engine: str, base: dict[str, Any]) -> None:
        """The engine was taken out of rotation (``base`` = today's DISPATCH_ENGINE_DOWN ref). Opens the episode on
        the admin stream (once per outage), records the run's composition (failures_by_job / single_job — the
        first-DOWN FACT of R-122-32) and names a suspect at the SECOND consecutive single-job DOWN with no 2xx between."""
        st = self._e(engine)
        self.down.add(engine)
        self.marks += 1
        # a DOWN mark first -> nothing from the next-2xx rule (that is an outage)
        st.pending_timeout = None
        run = list(st.run)
        st.down_run = run
        st.run = []
        kinds = [k for k, _ in run]
        timeouts_only = bool(kinds) and all(k in TIMEOUT_KINDS for k in kinds)
        by_job, single = composition(run)
        is_cand = st.prev_single is not None and not st.ok_since_mark
        name = bool(
            is_cand
            and single is not None
            and st.prev_single is not None
            and single.job_id == st.prev_single.job_id
        )
        self.candidate_pairs += int(is_cand)
        st.prev_single = single
        st.ok_since_mark = False
        key = OUTAGE_KEY_PREFIX + engine
        trigger = TRIGGER_CLASS.get(kinds[-1], kinds[-1]) if kinds else None
        comp: dict[str, Any] = {
            "failures_by_job": by_job,
            "single_job": single is not None,
            "run_kinds": {k: kinds.count(k) for k in sorted(set(kinds))},
            "trigger": trigger,
        }
        if single is not None:
            comp.update({**single.ids(), "engine": engine})
        held_audit = (
            self.held_docs.get(str(single.doc_id))
            if single is not None and single.doc_id is not None
            else None
        )
        ep = self.episodes.get(engine)
        if ep is None:
            if timeouts_only and (TIMEOUT_CONFIG_KEY_PREFIX + engine) in self.config_open:
                # Row 3 (a): a timeouts-only DOWN while this engine's timeout_config alert is OPEN opens no new
                # episode — that alert is the open signal.
                return
            ep = _Episode(engine=engine, opened_at=self.clock())
            self.episodes[engine] = ep
            ref = {**base, **comp, "detail": _episode_detail(trigger), "undo_hint": None}
            if held_audit is not None and single is not None:
                ep.suspect = self._suspect_block(engine, single, by_job, run, held_audit=held_audit)
                ref["suspect"] = ep.suspect
                # OI-618 NIT-2: the held job's one further cycle has read it — consumed (the mirror re-caches it
                # if it reads the hold again for a later suspect episode).
                self.held_docs.pop(str(single.doc_id), None)
                self.held_at.pop(str(single.doc_id), None)
            elif name and single is not None:
                ep.suspect = self._suspect_block(engine, single, by_job, run)
                ref["suspect"] = ep.suspect
                ref["act_hint"] = _act_hint(single)
                self.named += 1
            self._alert(key, "engine_outage", ref)
            return
        ep.restored_at = None  # a re-DOWN inside the open episode
        if ep.suspect is not None:
            if name:
                ep.cycles += 1  # the suspect cycles: nothing written (the row budget, Row 3 (e))
            return
        if name and single is not None and not ep.corrected:
            ep.suspect = self._suspect_block(engine, single, by_job, run)
            self.named += 1
            self._alert(
                key,
                "engine_outage",
                {
                    **base,
                    **comp,
                    "suspect": ep.suspect,
                    "act_hint": _act_hint(single),
                    "detail": _episode_detail(trigger),
                    "undo_hint": None,
                },
            )
        # else: a re-DOWN while open writes nothing new.

    def _suspect_block(
        self,
        engine: str,
        who: Who,
        by_job: dict[str, int],
        run: list[tuple[str, Who | None]],
        *,
        held_audit: int | None = None,
    ) -> dict[str, Any]:
        n = by_job.get(str(who.job_id), 0)
        block: dict[str, Any] = {
            **who.ids(),
            "engine": engine,
            "failures_from_job": n,
            "failures_in_outage": len(run),
            "all_failures_from_this_job": n == len(run),
            "observed": (
                f"every failure in this outage came from job {who.job_id} — an observation, not a verdict "
                "(a genuine engine crash under a lone job looks the same; the admin decides)"
            ),
        }
        if who.doc_id is None:
            block["note"] = NO_DOC_NOTE
        if held_audit is not None:
            block["held"] = True
            block["held_audit_id"] = held_audit
        return block

    def restored(
        self, engine: str, *, answers_models: bool = True, answered_trial: bool = False
    ) -> None:
        """The engine is back in rotation. Bookkeeping only — this method contacts nothing. Since OI-1320 the one
        production caller (km-dispatch's recovery trial) passes ``answers_models=False, answered_trial=True``: a short
        generated request answered THROUGH THE GATEWAY; the ``answers_models`` form (the retired engine-host
        ``/v1/models`` probe, R-147-263) is kept for replayed history and the tests. A DOWN whose run held ONLY client
        timeouts / 408s on an engine that now answers raises the timeout-configuration alert BESIDE its episode (a
        stated HEURISTIC)."""
        st = self._e(engine)
        now = self.clock()
        self.down.discard(engine)
        st.fail = 0
        st.run = []
        st.first_fail_at = None
        st.quiet_alerted = False
        self.fail[engine] = 0
        st.last_restore = now
        kinds = [k for k, _ in st.down_run]
        if (answers_models or answered_trial) and kinds and all(k in TIMEOUT_KINDS for k in kinds):
            _, single = composition(st.down_run)
            self.config_alert(
                engine,
                "timeouts_only",
                {
                    "run_kinds": {k: kinds.count(k) for k in sorted(set(kinds))},
                    "answers_models": bool(answers_models),
                    "answered_trial": bool(answered_trial),
                    **(single.ids() if single else {}),
                    # OI-1320 / OI-1321 m5: a restore by a GENERATED gateway trial answer (no engine read) raises it too.
                    "heuristic": (
                        "the DOWN was reached by timeouts alone and the engine answered a short trial request through "
                        "the gateway: probably our timeout value (full-length requests run past it)"
                        if answered_trial and not answers_models
                        else "the DOWN was reached by timeouts alone and the engine answers /v1/models again: "
                        "probably our timeout value — or a hung engine core behind a live API frontend"
                    ),
                },
            )
        st.down_run = []
        ep = self.episodes.get(engine)
        if ep is not None:
            ep.restored_at = now

    def _close(self, engine: str, why: str, **extra: Any) -> None:
        ep = self.episodes.pop(engine, None)
        if ep is None:
            return
        self._clear(
            OUTAGE_KEY_PREFIX + engine,
            {
                "engine": engine,
                "why": why,
                "open_s": round(self.clock() - ep.opened_at, 3),
                "suspect_cycles": ep.cycles,
                "suspect": ep.suspect,
                **extra,
            },
        )

    def _maybe_close_on_2xx(self, engine: str, issued_at: float | None) -> None:
        ep = self.episodes.get(engine)
        if ep is None or engine in self.down or issued_at is None:
            return
        since = ep.restored_at if ep.restored_at is not None else ep.seeded_at
        if since is None or issued_at < since:
            # a completion of a forward admitted BEFORE the restore proves nothing (p10); a ticket issued AT the
            # restore instant (the same housekeeper tick's drain, after the restore in program order) does count
            return
        self._close(engine, "post-restore 2xx")

    def tick(self) -> None:
        """The quiet close (Row 3 (a), MINOR-5): restored and no re-DOWN for ``quiet_close_s`` -> one health.clear —
        suppressed once a suspect is named (the poison cycle's row budget, Row 3 (e))."""
        now = self.clock()
        self.routes.tick()  # OI-1323 (c3): the route_failing quiet close / heavy reading
        # Review r1 m3: a QUIET RUN — the DOWN rule is met (>= down_after failures, down_quiet_s since the first, no 2xx
        # issued after it) but no forward came back to take the mark (a lone unbound caller on a dead engine). The old
        # rule marked at the third failure; this one TELLS the admin at once (route_failing, alert only) and marks at the
        # next failed forward. No mark here: marking between forwards took 3 extra marks on 12-20 (m8b).
        for engine, st in sorted(self._eng.items()):
            # OI-1353: an OBSERVE-mode run (it records no ``run``) ends with the alert it raised, so that the same lone
            # caller's next failures are a new run and tell the admin again (elsewhere they mark the engine DOWN)
            if st.quiet_alerted and not st.run and not self.routes.is_open(engine):
                st.fail, st.first_fail_at, st.quiet_alerted = 0, None, False
            if not st.quiet_alerted and self._down_due(engine, st, now) and self.down_quiet_s > 0:
                st.quiet_alerted = True
                self.routes.force_open(
                    engine,
                    {
                        "consecutive_failures": st.fail,
                        "quiet_s": round(now - (st.first_fail_at or now), 3),
                    },
                )
        for doc, at in list(self.held_at.items()):  # OI-618 NIT-2: a bounded cache
            if now - at >= HELD_DOC_TTL_S:
                self.held_at.pop(doc, None)
                self.held_docs.pop(doc, None)
        for engine, ep in list(self.episodes.items()):
            if (
                ep.restored_at is not None
                and engine not in self.down
                and ep.suspect is None
                and now - ep.restored_at >= self.quiet_close_s
            ):
                self._close(engine, "restored, no re-DOWN within the quiet interval")

    # ---- (e) the suspect's document / job, read by the mirror ----------------------------------------------------
    def suspect_targets(self) -> list[tuple[str, int | None, str | None]]:
        """``[(engine, job_id, doc_id)]`` of every open episode with a named suspect — the mirror's two PK reads."""
        return [
            (engine, ep.suspect.get("job_id"), ep.suspect.get("doc_id"))
            for engine, ep in self.episodes.items()
            if ep.suspect is not None
        ]

    def suspect_read(
        self, engine: str, *, held_audit_id: int | None, job_status: str | None, job_found: bool
    ) -> None:
        """The mirror's reads for one suspect episode: the document HELD -> close ("suspect document held", the hold
        cached so the held job's one further cycle reads ``held: true``); the job no longer queued / running (released
        by any path) -> close."""
        ep = self.episodes.get(engine)
        if ep is None or ep.suspect is None:
            return
        doc = ep.suspect.get("doc_id")
        if held_audit_id is not None and doc is not None:
            self.held_docs[str(doc)] = int(held_audit_id)
            self.held_at[str(doc)] = self.clock()
            self._close(engine, "suspect document held", held_audit_id=int(held_audit_id))
            return
        if not job_found or job_status not in ("queued", "running"):
            self._close(engine, "suspect job released", job_status=job_status)

    # ---- start-up -----------------------------------------------------------------------------------------------
    def seed(self, open_alerts: dict[str, dict[str, Any]]) -> list[str]:
        """Seed the open-episode set from the stream at start-up (a restart neither re-alerts nor orphans) and CLEAR
        what a start-up reloads: every ``dispatch.timeout_config:*`` key, every ``dispatch.route_failing:*`` key (OI-1323: its
        state is per process; a route still failing re-opens it within a minute), ``orchestrator.timeout_config:client_pool``
        and ``orchestrator.outage:dispatcher`` (the dispatcher answers again). Returns the keys cleared."""
        now = self.clock()
        cleared: list[str] = []
        for key, alert in sorted(open_alerts.items()):
            if key.startswith(OUTAGE_KEY_PREFIX):
                engine = key[len(OUTAGE_KEY_PREFIX) :]
                ref = alert.get("ref") or {}
                suspect = ref.get("suspect")
                self.episodes[engine] = _Episode(
                    engine=engine,
                    opened_at=now,
                    seeded_at=now,
                    suspect=suspect if isinstance(suspect, dict) else None,
                )
            elif (
                key.startswith(TIMEOUT_CONFIG_KEY_PREFIX)
                or key.startswith(ROUTE_FAILING_KEY_PREFIX)
                or key == ORCH_CLIENT_POOL_KEY
                or key == ORCH_OUTAGE_KEYS[0]
            ):
                self._clear(
                    key,
                    {
                        "why": "km-dispatch start-up (configuration reloaded; the dispatcher answers)"
                    },
                )
                cleared.append(key)
        return cleared

    def take_saw_2xx(self) -> bool:
        saw, self.saw_2xx = self.saw_2xx, False
        return saw


def orchestrator_clears(open_keys: set[str] | dict[str, Any]) -> list[Emit]:
    """Row 3 (d): the ``health.clear`` rows for the orchestrator outage keys that are open, on a mirror cycle that saw
    a 2xx forward."""
    return [
        Emit(
            CLEAR,
            {"key": k, "why": "km-dispatch saw a 2xx forward (dispatcher and gateway answer)"},
        )
        for k in ORCH_OUTAGE_KEYS
        if k in open_keys
    ]


def _act_hint(who: Who) -> str | None:
    return ACT_HINT if who.doc_id is not None else None


def _episode_detail(trigger: str | None) -> str:
    base = (
        "km-dispatch took the engine out of rotation; jobs hold at /acquire and re-queue FREE (R-122-8). "
        "Closed by km-dispatch at the first 2xx admitted after the restore, or when the restored engine stays up."
    )
    if trigger in ("client_timeout", "408"):
        base += " Reached by TIMEOUTS: probably our timeout value, or a hung engine."
    return base


def _config_detail(trigger: str) -> str:
    return (
        f"timeout-configuration signal ({trigger}): a timeout on a LIVE engine — the item re-queues FREE and is never "
        "faulted (R-122-21/29); fix the timeout value. Raised once per key until km-dispatch reloads its configuration."
    )
