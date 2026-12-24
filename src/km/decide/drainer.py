"""``km decide-recorder`` — the d3 recorders' drainer (DESIGN r1 §8; review r1 B1, m2-m5, n1).

ONE process, a singleton, outside every production path. It claims pending ``km.decide_records`` rows, builds
each row's d3 input (:mod:`km.decide.state`), asks d3 ONLY through ``LLMClient.decide_or_fallback`` at the
engine's cap (``decide_width``; every request self-admits at km-dispatch under the ``decide`` capability, so d3
concurrency never borrows the extractor's — PLANE.06 / PLANE.13), and writes the answer onto the same row by a
FENCED update. It never re-queues a row after a row-level result; a PLANE-level cause (d3 or the dispatcher
unreachable, the identity unread) returns the row to pending and PAUSES claiming (review m3), up to
``max_plane_attempts`` per row (review r1 m5).

THE SINGLETON (review r1 B1, required). A session advisory lock in its OWN namespace — the TWO-int4 form
``pg_try_advisory_lock(hashtext('km.decide'), hashtext('recorder'))``, a lock tag distinct from every one-key
``pg_advisory_xact_lock(hashtext(...))`` production takes — taken with ``pg_try_`` (never waits), held on a
DEDICATED autocommit connection for the process lifetime (outside the pool; no transaction is ever open on it, so
idle_in_transaction_session_timeout cannot drop it), probed every loop; on its loss the process exits non-zero
(systemd restarts it and re-takes the lock). A second instance exits 0 saying so.

CONNECTIONS (DEP.14): the lock connection (1) + the drainer pool (:data:`POOL_SIZE` = 6 / 0: the main loop's claim
and its single writer, the sweeper thread, up to ``width`` (4) state reads) + up to ``width`` private connections
the fallback's degradation writer may open (one per fallback in flight). Total at the default width 4: 1 + 6 + 4 =
11.

ONE CALL'S WORST CASE (review r1 n1): admission is bounded by the drainer client's own DispatchParams
(``hold_s = call_deadline_s``); after admission the client keeps its three attempts, each up to
``read_timeout_s``, with 1 s + 2 s between them: worst ≈ call_deadline_s + 3 × read_timeout_s + 3 s
(150 + 3 s at the defaults) — but a BUSY engine (every slot held by other callers) admits after an unbounded wait;
the reaper's ``lost`` threshold (2 × the worst case) and the fenced write make that harmless (late results are
discarded and counted).
"""

from __future__ import annotations

import concurrent.futures as cf
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from km.decide import sites as S
from km.decide import state as ST

log = logging.getLogger(__name__)

#: The singleton lock: the TWO-int4 form, its own namespace (B1). Pinned by a test; km status reads the same tag.
LOCK_SQL = "SELECT pg_try_advisory_lock(hashtext('km.decide'), hashtext('recorder'))"
#: The pg_locks reading of the same tag (classid, objid, objsubid = 2 for the two-key form).
LOCK_HELD_SQL = (
    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND objsubid = 2 "
    "AND classid = (hashtext('km.decide')::bigint & 4294967295)::oid "
    "AND objid = (hashtext('recorder')::bigint & 4294967295)::oid AND granted "
    # code review m3: pg_locks is cluster-wide and the singleton is per database
    "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
)
POOL_SIZE = 6
SWEEP_INTERVAL_S = 30.0
IDLE_SLEEP_S = 5.0
BACKOFF_FIRST_S = 10.0
BACKOFF_MAX_S = 60.0
#: The degradation EVENT class (shared with the hooks).
EVENT_CLASS = "llm.decide_recorder_event"
#: The site name decide_or_fallback stamps on its own ledger rows.
LEDGER_SITE_PREFIX = "recorder."
#: The gateway-ledger purpose of the drainer's client.
PURPOSE = "decide-recorder"


def worst_call_s(levers: S.RecordLevers) -> float:
    return levers.call_deadline_s + 3 * levers.read_timeout_s + 3.0


def lost_after_s(levers: S.RecordLevers) -> float:
    return 2.0 * worst_call_s(levers)


# ------------------------------------------------------------------------------------------- SQL

_CLAIM_SQL = text(
    "UPDATE km.decide_records SET outcome = 'running', claimed_at = clock_timestamp() "
    "WHERE record_id IN (SELECT record_id FROM km.decide_records "
    "WHERE site = :site AND outcome = 'pending' ORDER BY record_id LIMIT :n FOR UPDATE SKIP LOCKED) "
    "RETURNING record_id, site, claimed_at, attempts, question_id, option_count, state_sha256, subject_ids, state"
)
#: Every result write is FENCED on (id, running, the claim's own claimed_at) — m2 (iii).
_FENCE = "WHERE record_id = :id AND outcome = 'running' AND claimed_at = :claimed_at"
_RECORDED_SQL = text(
    "UPDATE km.decide_records SET outcome = 'recorded', cause = NULL, p = :p, answer = :answer, label_mass = :lm, "
    "argmax_is_label = :al, wall_s = :wall, pin_digest = :pin, pin_checked_at = :pca, content_sha256 = :csha, "
    "engine_build = :build, state = NULL, drained_at = clock_timestamp() " + _FENCE
)
_TERMINAL_SQL = text(
    "UPDATE km.decide_records SET outcome = :outcome, cause = :cause, content_sha256 = :csha, "
    "attempts = attempts + :inc, state = NULL, drained_at = clock_timestamp() " + _FENCE
)
_RETURN_SQL = text(
    "UPDATE km.decide_records SET outcome = 'pending', claimed_at = NULL, cause = :cause, "
    "attempts = attempts + 1 " + _FENCE
)
_STALE_SQL = text(
    "UPDATE km.decide_records SET outcome = 'dropped_stale', state = NULL, drained_at = clock_timestamp() "
    "WHERE site = :site AND outcome = 'pending' AND enqueued_at < clock_timestamp() - make_interval(secs => :age)"
)
_LOST_SQL = text(
    "UPDATE km.decide_records SET outcome = 'lost', state = NULL, drained_at = clock_timestamp() "
    "WHERE site = :site AND outcome = 'running' AND claimed_at < clock_timestamp() - make_interval(secs => :age)"
)
_PENDING_KEYS_SQL = text(
    "SELECT record_id, subject_key FROM km.decide_records WHERE site = :site AND outcome = 'pending' "
    "ORDER BY record_id LIMIT :lim"
)
_THIN_SQL = text(
    "UPDATE km.decide_records SET outcome = 'dropped_thinned', state = NULL, drained_at = clock_timestamp() "
    "WHERE record_id = ANY(:ids) AND outcome = 'pending'"
)
_VOID_SQL = text(
    "UPDATE km.decide_records SET void = true WHERE outcome = 'recorded' AND pin_checked_at = :pca"
)


# ------------------------------------------------------------------------------------------- the process


@dataclass
class Stats:
    recorded: int = 0
    returned: int = 0
    terminal: dict[str, int] = field(default_factory=dict)
    late_result: int = 0
    stale: int = 0
    thinned: int = 0
    lost: int = 0

    def bump(self, outcome: str) -> None:
        self.terminal[outcome] = self.terminal.get(outcome, 0) + 1


class SingletonHeld(Exception):
    """Another drainer holds the singleton lock."""


class LockLost(Exception):
    """The dedicated lock connection is gone: the process must exit (systemd restarts it)."""


def _event(detail: dict[str, Any], *, severity: str = "warn", engine: Any = None) -> None:
    try:
        from km.common.degradations.record import record as record_degradation

        record_degradation(
            EVENT_CLASS,
            severity=severity,
            subject_type="decide_site",
            subject_id=str(detail.get("site") or "*"),
            detail=detail,
            engine=engine,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("decide recorder: notice failed (swallowed): %s", type(exc).__name__)


class Singleton:
    """The dedicated, autocommit, non-pooled lock connection (B1)."""

    def __init__(self, lock_engine: Engine):
        self._engine = lock_engine
        self._conn: Any = None

    def acquire(self) -> None:
        conn = self._engine.connect()
        got = bool(conn.execute(text(LOCK_SQL)).scalar())
        if not got:
            conn.close()
            raise SingletonHeld("another km decide-recorder holds the singleton lock")
        self._conn = conn

    def probe(self) -> None:
        try:
            self._conn.execute(text("SELECT 1")).scalar()
        except Exception as exc:  # noqa: BLE001
            raise LockLost(type(exc).__name__) from exc

    def release(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()  # closing the session releases the session lock
            except Exception:  # noqa: BLE001
                pass
            self._conn = None


@dataclass
class Claimed:
    record_id: int
    site: str
    claimed_at: Any
    attempts: int
    question_id: str
    option_count: int | None
    state_sha256: str
    subject_ids: Any
    state: Any

    def as_row(self) -> dict[str, Any]:
        return {
            "site": self.site,
            "state_sha256": self.state_sha256,
            "subject_ids": self.subject_ids,
            "state": self.state,
        }


@dataclass
class Outcome:
    claimed: Claimed
    kind: str  # recorded | plane | row | latch | mismatch | nobuilder
    cause: str | None = None
    answer: dict[str, Any] | None = None
    wall_s: float | None = None
    content_sha256: str | None = None


class Drainer:
    def __init__(
        self,
        config: Any,
        *,
        engine: Engine,
        lock_engine: Engine,
        client_factory: Callable[[], Any] | None = None,
        identity_check: Callable[[], Any] | None = None,
        pin_digest: Callable[[], str | None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        sweep_interval_s: float = SWEEP_INTERVAL_S,
    ):
        self.config = config
        self.levers = S.parse_levers(getattr(config, "toml", None))
        self.engine = engine
        self.singleton = Singleton(lock_engine)
        self._client_factory = client_factory or self._default_client
        self._identity_check = identity_check or self._default_identity_check
        self._pin_digest = pin_digest or self._default_pin_digest
        self._sleep = sleep
        self._sweep_interval_s = sweep_interval_s
        self.stats = Stats()
        self.latched = False
        self.backoff_s = 0.0
        self.last_good_check: datetime | None = None
        #: The engine BUILD the last good identity check READ (the live /version, never km.toml's pin), written as
        #: engine_build on every recorded row until the next check (migration 0077; EVAL.34: report-only, so a build
        #: move between checks neither latches nor voids). None when the check returned no identity. Stated limit: a
        #: re-serve inside one check window (DECIDE_IDENTITY_TTL_S) can name the previous build on that window's rows.
        self.live_build: str | None = None
        self._last_check_mono = -1e18
        self._stop = threading.Event()
        self._sweeper: threading.Thread | None = None
        #: Resolved at run() start, and only when a site is on (decide_width reads the running dispatcher).
        self._width: int | None = None

    # -- defaults (the real plane) ------------------------------------------------------------------------

    def _default_client(self) -> Any:
        from km.common.llm import LLMClient
        from km.dispatch.client import DispatchParams

        client = LLMClient(self.config, purpose=PURPOSE)
        base = client._dispatch  # noqa: SLF001 — the drainer's own admission bound (review r1 n1 / m2)
        client._dispatch = DispatchParams(  # noqa: SLF001
            poll_s=base.poll_s,
            backoff_s=tuple(b for b in base.backoff_s if b <= self.levers.call_deadline_s)[:2]
            or (3.0,),
            hold_s=min(base.hold_s, self.levers.call_deadline_s),
        )
        return client

    def _default_identity_check(self) -> Any:
        from km.common.llm import check_decide_identity

        return check_decide_identity(self.config)

    def _default_pin_digest(self) -> str | None:
        """The MODEL digest of the configured pin (root and settings; EVAL.34): every recorded row's pin_digest."""
        try:
            from km.common.config import decide_pin, decide_pin_digest

            return decide_pin_digest(decide_pin(self.config))
        except Exception:  # noqa: BLE001
            return None

    def _resolve_width(self) -> int:
        try:
            from km.common.llm import decide_width

            cap = decide_width(self.config).k
        except Exception:  # noqa: BLE001
            cap = 1
        return max(1, min(self.levers.width, cap))

    # -- the loop -------------------------------------------------------------------------------------------

    @property
    def width(self) -> int:
        return self._width or 1

    def sites_on(self) -> list[str]:
        return [
            s for s in S.CLAIM_PRIORITY if self.levers.site(s) is not None and s in ST.BUILDABLE
        ]

    def run(self, *, once: bool = False, max_loops: int | None = None) -> Stats:
        self.singleton.acquire()
        if self._width is None and self.sites_on():
            self._width = self._resolve_width()
        log.info(
            "km decide-recorder: width %d (decide_width cap, [decide.record].width %d); sites on: %s",
            self.width,
            self.levers.width,
            ", ".join(self.sites_on()) or "none",
        )
        if self.levers.invalid:
            _event(
                {"cause": "config_invalid", "rows": [list(x) for x in self.levers.invalid]},
                engine=self.engine,
            )
        try:
            if not once:
                self._start_sweeper()
            else:
                self._guarded_db(self.sweep)
            loops = 0
            with cf.ThreadPoolExecutor(max_workers=self.width, thread_name_prefix="d3rec") as pool:
                while not self._stop.is_set():
                    self.singleton.probe()
                    did = self._guarded_db(lambda: self.step(pool))
                    loops += 1
                    if once and not did:
                        break
                    if max_loops is not None and loops >= max_loops:
                        break
                    if not did:
                        self._sleep(self.backoff_s or IDLE_SLEEP_S)
            return self.stats
        finally:
            self._stop.set()
            if self._sweeper is not None:
                self._sweeper.join(timeout=5.0)
            self.singleton.release()

    def _guarded_db(self, fn: Callable[[], Any]) -> Any:
        """Code review m5: a DATABASE error in a claim, a write or a sweep pauses the drainer (back-off) instead of
        ending the process — systemd's start limit would otherwise park the unit after a short Postgres outage. Only
        the singleton's loss (LockLost, raised by probe()) ends the process."""
        from sqlalchemy.exc import SQLAlchemyError

        try:
            return fn()
        except SQLAlchemyError as exc:
            log.warning("km decide-recorder: database error (%s) — pausing", type(exc).__name__)
            self._pause("database")
            return False

    def stop(self) -> None:
        self._stop.set()

    def _start_sweeper(self) -> None:
        def loop() -> None:
            while not self._stop.wait(self._sweep_interval_s):
                try:
                    self.sweep()
                except Exception as exc:  # noqa: BLE001
                    log.warning("decide recorder: sweep failed (swallowed): %s", type(exc).__name__)

        self._sweeper = threading.Thread(target=loop, name="d3rec-sweep", daemon=True)
        self._sweeper.start()

    # -- the pin -------------------------------------------------------------------------------------------

    def check_pin(self, *, force: bool = False) -> str:
        """``ok`` / ``latched`` / ``unread``. A MISMATCH latches recording off for the process lifetime.

        A mismatch is a ROOT or SETTING move only (``check_decide_identity``'s gating fields): an engine-build move is
        report-only (EVAL.34, owner R-146-32) — the check passes and the build it read is kept in :attr:`live_build`."""
        from km.common.llm import DECIDE_IDENTITY_TTL_S, DecideIdentityError

        if self.latched:
            return "latched"
        now = time.monotonic()
        if (
            not force
            and now - self._last_check_mono < DECIDE_IDENTITY_TTL_S
            and self.last_good_check
        ):
            return "ok"
        self._last_check_mono = now
        try:
            ident = self._identity_check()
        except DecideIdentityError as exc:
            if exc.reason == "mismatch":
                self._latch(list(exc.fields))
                return "latched"
            return "unread"
        except Exception:  # noqa: BLE001
            return "unread"
        build = getattr(ident, "vllm_version", None)
        self.live_build = build if isinstance(build, str) and build else None
        self.last_good_check = datetime.now(tz=UTC)
        return "ok"

    def _latch(self, fields: list[str]) -> None:
        self.latched = True
        _event(
            {"cause": "pin_disabled", "fields": fields}, severity="fail", engine=self.engine
        )  # m8 (b): own pool
        if self.last_good_check is not None:
            # m14: the rows answered since the last good check may be a different serve's — void them.
            with self.engine.begin() as conn:
                conn.execute(_VOID_SQL, {"pca": self.last_good_check})
        log.warning(
            "km decide-recorder: the d3 serve is not the pinned serve — recording LATCHED off (%s)",
            fields,
        )

    # -- one step --------------------------------------------------------------------------------------------

    def claim(self, n: int) -> list[Claimed]:
        out: list[Claimed] = []
        sites = self.sites_on()
        if not sites:
            return out
        with self.engine.begin() as conn:  # the claim COMMITS before any call (m2 vi)
            for site in sites:
                if len(out) >= n:
                    break
                for r in conn.execute(_CLAIM_SQL, {"site": site, "n": n - len(out)}).mappings():
                    out.append(
                        Claimed(
                            record_id=int(r["record_id"]),
                            site=str(r["site"]),
                            claimed_at=r["claimed_at"],
                            attempts=int(r["attempts"]),
                            question_id=str(r["question_id"]),
                            option_count=r["option_count"],
                            state_sha256=str(r["state_sha256"]),
                            subject_ids=r["subject_ids"],
                            state=r["state"],
                        )
                    )
        return out

    def step(self, pool: cf.ThreadPoolExecutor) -> bool:
        """One claim-call-write round. False when nothing was done (idle, paused or latched)."""
        if not self.sites_on():
            return False  # nothing to drain: no identity read, no model-plane contact at all
        if self.latched:
            n = self._drain_latched()
            return n > 0
        status = self.check_pin()
        if status == "latched":
            return self._drain_latched() > 0
        if status == "unread":
            self._pause("identity_unread")
            return False
        claimed = self.claim(self.width)
        if not claimed:
            self.backoff_s = 0.0
            return False
        futures = [pool.submit(self._call, c) for c in claimed]
        results = [f.result() for f in futures]
        plane = False
        for res in results:
            plane |= self.write(res)
        if plane:
            # m3: a plane-level cause pauses claiming — the loop sleeps the back-off before the next claim (False
            # = "do not claim again at once"); the rows went back to pending and leave only by age or thinning.
            self._pause(next((r.cause for r in results if r.kind == "plane"), "plane"))
            return False
        self.backoff_s = 0.0
        return True

    def _pause(self, cause: str | None) -> None:
        self.backoff_s = (
            BACKOFF_FIRST_S if not self.backoff_s else min(BACKOFF_MAX_S, self.backoff_s * 2)
        )
        log.info("km decide-recorder: paused %.0f s (%s)", self.backoff_s, cause)

    def _drain_latched(self) -> int:
        claimed = self.claim(max(self.width, 32))
        for c in claimed:
            self.write(Outcome(claimed=c, kind="latch", cause="identity_mismatch"))
        return len(claimed)

    def _call(self, c: Claimed) -> Outcome:
        try:
            with self.engine.connect() as conn:
                built = ST.build(conn, c.as_row())
        except ST.StateMismatch as exc:
            return Outcome(claimed=c, kind="mismatch", cause=exc.reason)
        except ST.NoBuilder:
            return Outcome(claimed=c, kind="nobuilder")
        except Exception as exc:  # noqa: BLE001 — a store read that failed is the plane's problem, not the row's
            log.warning("decide recorder: state read failed: %s", type(exc).__name__)
            return Outcome(claimed=c, kind="plane", cause="state_read")
        q = S.question_for(c.site, option_count=c.option_count)
        causes: list[str] = []
        started = time.monotonic()
        try:
            client = self._client_factory()
            try:
                result = client.decide_or_fallback(
                    built.state,
                    {c.question_id: q},
                    site=LEDGER_SITE_PREFIX + c.site,
                    read_timeout_s=self.levers.read_timeout_s,
                    on_fallback=causes.append,
                )
            finally:
                close = getattr(client, "close", None)
                if callable(close):
                    try:
                        close()  # one client per call: its HTTP pool never outlives the call
                    except Exception:  # noqa: BLE001
                        pass
        except Exception as exc:  # noqa: BLE001 — a caller bug or a teardown: the row is retired, not retried
            log.warning("decide recorder: call raised %s", type(exc).__name__)
            return Outcome(
                claimed=c, kind="row", cause="client_error", content_sha256=built.content_sha256
            )
        wall = time.monotonic() - started
        if result is None:
            cause = causes[0] if causes else "transport"
            if cause == "identity_mismatch":
                return Outcome(
                    claimed=c, kind="latch", cause=cause, content_sha256=built.content_sha256
                )
            if cause in S.PLANE_CAUSES:
                return Outcome(
                    claimed=c, kind="plane", cause=cause, content_sha256=built.content_sha256
                )
            return Outcome(claimed=c, kind="row", cause=cause, content_sha256=built.content_sha256)
        try:
            answer = ST.read_answer(c.site, c.question_id, result)
        except Exception:  # noqa: BLE001
            return Outcome(
                claimed=c,
                kind="row",
                cause="response_contract",
                content_sha256=built.content_sha256,
            )
        return Outcome(
            claimed=c,
            kind="recorded",
            answer=answer,
            wall_s=wall,
            content_sha256=built.content_sha256,
        )

    def write(self, res: Outcome) -> bool:
        """The single writer: one fenced UPDATE per result. Returns True when the result was plane-level."""
        c = res.claimed
        fence = {"id": c.record_id, "claimed_at": c.claimed_at}
        plane = False
        with self.engine.begin() as conn:
            if res.kind == "recorded":
                a = res.answer or {}
                n = conn.execute(
                    _RECORDED_SQL,
                    {
                        **fence,
                        "p": a.get("p"),
                        "answer": a.get("answer"),
                        "lm": a.get("label_mass"),
                        "al": a.get("argmax_is_label"),
                        "wall": res.wall_s,
                        "pin": self._pin_digest(),
                        "pca": self.last_good_check,
                        "csha": res.content_sha256,
                        "build": self.live_build,
                    },
                ).rowcount
                if n:
                    self.stats.recorded += 1
            elif res.kind == "plane" or res.kind == "nobuilder":
                plane = res.kind == "plane"
                if (
                    c.attempts + 1 >= self.levers.max_plane_attempts
                    and self.last_good_check is not None
                ):
                    n = conn.execute(
                        _TERMINAL_SQL,
                        {
                            **fence,
                            "outcome": "plane_attempts",
                            "cause": res.cause,
                            "csha": res.content_sha256,
                            "inc": 1,
                        },
                    ).rowcount
                    if n:
                        self.stats.bump("plane_attempts")
                else:
                    n = conn.execute(_RETURN_SQL, {**fence, "cause": res.cause}).rowcount
                    if n:
                        self.stats.returned += 1
            else:
                outcome = {
                    "latch": "pin_disabled",
                    "mismatch": "state_mismatch",
                }.get(res.kind) or S.ROW_CAUSE_OUTCOME.get(res.cause or "", "rejected")
                n = conn.execute(
                    _TERMINAL_SQL,
                    {
                        **fence,
                        "outcome": outcome,
                        "cause": res.cause,
                        "csha": res.content_sha256,
                        "inc": 0,
                    },
                ).rowcount
                if n:
                    self.stats.bump(outcome)
                if res.kind == "latch" and not self.latched:
                    self._latch([])
            if not n:
                self.stats.late_result += 1
        return plane

    # -- the sweeps (their own timer thread; m2 iv) ---------------------------------------------------------

    def sweep(self) -> None:
        for site in S.SITES:
            lever = self.levers.sites.get(site) or S.SiteLever(site=site)
            with self.engine.begin() as conn:
                self.stats.stale += conn.execute(
                    _STALE_SQL, {"site": site, "age": lever.max_age_s}
                ).rowcount
                self.stats.lost += conn.execute(
                    _LOST_SQL, {"site": site, "age": lost_after_s(self.levers)}
                ).rowcount
                keys = conn.execute(
                    _PENDING_KEYS_SQL, {"site": site, "lim": lever.hard_max_pending + 10_000}
                ).all()
                excess = len(keys) - lever.soft_max_pending
                if excess > 0:
                    # m7: thin by a seeded hash of the subject, never drop-newest
                    ranked = sorted(
                        keys,
                        key=lambda k: S.unit_hash(self.levers.seed, "thin", str(k.subject_key)),
                        reverse=True,
                    )
                    ids = [int(k.record_id) for k in ranked[:excess]]
                    self.stats.thinned += conn.execute(_THIN_SQL, {"ids": ids}).rowcount


def build_engines(config: Any) -> tuple[Engine, Engine]:
    """The drainer's pool (:data:`POOL_SIZE` / 0) and the dedicated autocommit lock engine (NullPool)."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    from km.common import db as _db

    dsn = getattr(config, "database_url", None)
    if not dsn:
        raise RuntimeError("KM_DATABASE_URL is not set")
    url = _db._to_sqlalchemy_url(dsn)  # noqa: SLF001 — the one URL normaliser
    connect_args = dict(_db._CONNECT_ARGS)  # noqa: SLF001
    # OI-1188 G2: a failed statement names no bound value in a traceback (decide records carry claim / judge text)
    pool = create_engine(
        url,
        connect_args=connect_args,
        pool_pre_ping=True,
        pool_size=POOL_SIZE,
        max_overflow=0,
        hide_parameters=True,
    )
    lock = create_engine(
        url,
        connect_args=connect_args,
        poolclass=NullPool,
        isolation_level="AUTOCOMMIT",
        hide_parameters=True,
    )
    return pool, lock


def main(*, once: bool = False) -> int:
    """The CLI entry: 0 = done (or another instance holds the lock); 3 = the lock connection was lost."""
    from km.common.config import load_config
    from km.common.db import current_plane

    if current_plane() != "corpus":
        log.error("km decide-recorder runs on the corpus plane only")
        return 2
    config = load_config()
    pool, lock = build_engines(config)
    drainer = Drainer(config, engine=pool, lock_engine=lock)
    # code review m10: SIGTERM (a systemctl stop / restart) stops the claim loop; the round in flight finishes and
    # its results are written, so a deploy restart does not strand `running` rows until the reaper.
    import signal

    signal.signal(signal.SIGTERM, lambda signum, frame: drainer.stop())
    try:
        stats = drainer.run(once=once)
    except SingletonHeld as exc:
        log.info("km decide-recorder: %s — exiting", exc)
        print(json.dumps({"singleton": "held_elsewhere"}))
        return 0
    except LockLost as exc:
        log.error("km decide-recorder: the singleton lock connection was lost (%s) — exiting", exc)
        return 3
    print(
        json.dumps(
            {
                "recorded": stats.recorded,
                "returned": stats.returned,
                "terminal": stats.terminal,
                "late_result": stats.late_result,
                "stale": stats.stale,
                "thinned": stats.thinned,
                "lost": stats.lost,
                "latched": drainer.latched,
                "width": drainer.width,
            },
            sort_keys=True,
        )
    )
    return 0
