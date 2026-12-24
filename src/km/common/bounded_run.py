"""The OI-390 bounded fan-out primitive — ONE implementation, two consumers.

Promoted VERBATIM from ``eval/tools/surge/driver.py`` (W8-1's instrument, plan §4.1) in W8-3 lane A
so that ``src/km`` can use it: the adjudication campaign driver lives in ``src/km`` and a worker
process's ``sys.path`` does not carry ``eval/tools`` (only ``pyrightconfig.json``'s ``extraPaths``
does). ``eval/tools/surge/driver.py`` now re-exports these names, so there is exactly one primitive
and one behaviour — pinned by ``tests/unit/common/test_bounded_run_promotion.py``, which asserts that
both import paths produce an IDENTICAL submission-order log for the same inputs.

⚠ Deliberately DB-free and dependency-free beyond the standard library AT IMPORT (``default_width``
imports ``km.dispatch.status`` lazily, to READ a cap), and NOT the place for
admission logic: ``k`` bounds the DRIVER, while every model call self-admits at ``km-dispatch
/acquire`` through ``km.common.llm``. See ``km.common.fanout.run_fanout`` for the simpler
in-document bounded map, which has no resume cursor, no journal and no halt predicate.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any

LOG = logging.getLogger("km.common.bounded_run")

__all__ = [
    "DEFAULT_DISPATCH_URL",
    "FALLBACK_WIDTH",
    "TICK_SECONDS",
    "RunStats",
    "WidthReading",
    "bounded_run",
    "default_width",
]

#: ``on_tick`` fires at least this often while a window is in flight (plan §4.1).
TICK_SECONDS = 30.0

#: The width used ONLY when the running dispatcher cannot supply the target engine's cap (it does
#: not answer ``/status``, or none of the target aliases is an engine it serves in its phase).
#: Owner ruling R-109-13 (OI-419): the DEFAULT width is DERIVED from the dispatcher at run time
#: (:func:`default_width`); this is its safe floor, never the default. 8 is the smallest per-engine
#: cap any engine carries (``[hosts.ceilings]``; 16 on the TP2 ``km-extract-1``), so the fallback
#: can only UNDER-load an engine, never ask for more than any engine admits — and it is not an
#: admission authority either way: every model call self-admits at ``km-dispatch /acquire``.
FALLBACK_WIDTH = 8

#: Where ``km-dispatch`` answers when ``KM_DISPATCH_URL`` is unset (its socket-activated address).
DEFAULT_DISPATCH_URL = "http://127.0.0.1:4100"


@dataclass(frozen=True)
class WidthReading:
    """The width a driver runs at, and WHERE it came from — stamped into the run header."""

    k: int
    #: ``explicit`` (the operator's ``--k``/``--width``), ``dispatch`` (the running dispatcher's
    #: per-engine cap) or ``fallback`` (:data:`FALLBACK_WIDTH`; ``note`` says why).
    source: str
    aliases: tuple[str, ...] = ()
    #: ``{alias: cap}`` for every target alias the dispatcher reported.
    caps: Mapping[str, int] = field(default_factory=dict)
    dispatch_url: str = ""
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "k": self.k,
            "source": self.source,
            "aliases": list(self.aliases),
            "caps": dict(self.caps),
            "dispatch_url": self.dispatch_url,
            "note": self.note,
        }


def _fetch_dispatch_status(root: str) -> dict | None:
    # Lazy: this module stays standard-library-only at IMPORT (the promotion pin), and
    # ``fetch_status`` never raises — a dead dispatcher reads as None.
    from km.dispatch.status import fetch_status

    return fetch_status(root)


def default_width(
    aliases: Sequence[str],
    *,
    requested: int | None = None,
    dispatch_url: str | None = None,
    fetch: Callable[[str], dict | None] | None = None,
    fallback: int = FALLBACK_WIDTH,
) -> WidthReading:
    """The driver width for a run against ``aliases`` (owner ruling R-109-13, OI-419).

    * ``requested`` (an explicit ``--k`` / ``--width``) WINS, as given and UNCHECKED — unlike the
      evalx live adapters' ``resolve_fanout_width``, which REFUSES a width above the min cap. No
      network read is made for it; admission still happens per call at ``/acquire``.
    * Otherwise the RUNNING dispatcher's ``GET <root>/status`` is read and ``k`` is the MIN of the
      per-engine ``cap`` over the target aliases it serves (the evalx live adapters' rule: a leg
      that crosses several engines is bounded by its tightest one). 16 on ``km-extract-1``, 8 on
      the others today — read, never typed. An engine the snapshot flags ``down`` contributes NO
      cap (it is named in the note); when every served target is down the fallback applies.
    * Not to be confused with ``model_validator.common.default_width`` (the E6 validator's
      SUM-of-caps self-load width for an engine SET) — a different rule for a different question.
    * When the dispatcher does not answer, or serves none of ``aliases`` (the other phase's set, or
      an endpoint it does not arbitrate such as a self-hosted grader), ``k`` = ``fallback`` and the
      reading says why. The dispatcher URL is ``dispatch_url`` → ``KM_DISPATCH_URL`` →
      :data:`DEFAULT_DISPATCH_URL`, reduced to its control root (``/v1`` stripped).
    """
    aliases = tuple(a for a in aliases if a)
    if requested is not None:
        return WidthReading(
            k=int(requested),
            source="explicit",
            aliases=aliases,
            note="explicit width given by the operator",
        )
    url = (dispatch_url or os.environ.get("KM_DISPATCH_URL") or DEFAULT_DISPATCH_URL).rstrip("/")
    root = url[: -len("/v1")] if url.endswith("/v1") else url
    snap = (fetch or _fetch_dispatch_status)(root)
    if not isinstance(snap, dict):
        return WidthReading(
            k=int(fallback),
            source="fallback",
            aliases=aliases,
            dispatch_url=root,
            note=f"km-dispatch did not answer GET {root}/status — fallback width {fallback}",
        )
    engines = snap.get("engines") or {}
    caps: dict[str, int] = {}
    down: list[str] = []
    for alias in aliases:
        eng = engines.get(alias) if isinstance(engines, dict) else None
        cap = eng.get("cap") if isinstance(eng, dict) else None
        if isinstance(cap, int) and not isinstance(cap, bool) and cap > 0:
            if isinstance(eng, dict) and eng.get("down") is True:
                down.append(alias)
            else:
                caps[alias] = cap
    if down and not caps:
        return WidthReading(
            k=int(fallback),
            source="fallback",
            aliases=aliases,
            dispatch_url=root,
            note=f"every served target engine is flagged DOWN by km-dispatch: {down} — fallback"
            f" width {fallback}",
        )
    if not caps:
        return WidthReading(
            k=int(fallback),
            source="fallback",
            aliases=aliases,
            dispatch_url=root,
            note=(
                f"none of {list(aliases)} is an engine km-dispatch serves in phase "
                f"{snap.get('phase')!r} (engines: {sorted(engines) if isinstance(engines, dict) else []})"
                f" — fallback width {fallback}"
            ),
        )
    missing = [a for a in aliases if a not in caps and a not in down]
    return WidthReading(
        k=min(caps.values()),
        source="dispatch",
        aliases=aliases,
        caps=caps,
        dispatch_url=root,
        note="min per-engine cap read from km-dispatch /status"
        + (f"; not served (ignored): {missing}" if missing else "")
        + (f"; DOWN (ignored): {down}" if down else ""),
    )


def _default_unit_id(unit: Any) -> str:
    for attr in ("unit_id", "id"):
        value = getattr(unit, attr, None)
        if value is not None:
            return str(value)
    if isinstance(unit, dict):
        for key in ("unit_id", "id"):
            if key in unit:
                return str(unit[key])
    return str(unit)


@dataclass
class RunStats:
    """What ``on_tick`` renders and ``bounded_run`` returns."""

    submitted: int = 0
    done: int = 0
    errors: int = 0
    in_flight: int = 0
    skipped: int = 0
    halted: bool = False
    #: The highest occupancy any unit saw AT SUBMISSION, sampled on the calling thread in
    #: ``submit_one`` — the OI-390 "show your in-flight concurrency in the run log" reading.
    #: Sampled at submit rather than at worker start, so it reports the width the DRIVER
    #: achieved rather than the width a worker happened to observe once it got scheduled.
    max_in_flight_at_submit: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "in_flight": self.in_flight,
            "submitted": self.submitted,
            "done": self.done,
            "errors": self.errors,
            "skipped": self.skipped,
            "halted": self.halted,
            "max_in_flight_at_submit": self.max_in_flight_at_submit,
        }


def _error_row(unit_id: str, exc: BaseException) -> dict[str, Any]:
    return {
        "unit_id": unit_id,
        "error": {"class": type(exc).__name__, "detail": str(exc)},
    }


def bounded_run(
    units: Iterable[Any],
    fn: Callable[[Any], dict[str, Any]],
    *,
    k: int,
    log_append: Callable[[dict[str, Any]], None],
    decided_ids: Callable[[], set[str]],
    should_halt: Callable[[], bool] | None = None,
    on_tick: Callable[[dict[str, Any]], None] | None = None,
    db_on_workers: bool = False,
    unit_id: Callable[[Any], str] = _default_unit_id,
    tick_s: float = TICK_SECONDS,
) -> RunStats:
    """Run ``fn`` over ``units`` at width ``k``, appending one row per unit in SUBMISSION order.

    ``decided_ids()`` is the resume cursor and **decided means a NON-error row** (the E6
    ``RawLog.done`` semantics, r2 finding N-7): a unit whose only row is an error row is
    retried, and ``model_validator.common.unresolved_units`` heals.

    ``log_append`` runs on the CALLING thread, in submission order, once per unit — so a caller
    may do its own bounded DB read there even when ``db_on_workers`` is False.

    Every appended row is stamped with ``in_flight_at_submit``: the driver's occupancy, including
    the unit's own slot, sampled on the CALLING thread at the moment of submission. A value
    already present on the row (a replayed record carrying the occupancy of the run it was
    recorded in) is left alone. ``RunStats.max_in_flight_at_submit`` is the run's high-water mark
    — the width the driver actually achieved, which is the OI-390 reading.

    ``db_on_workers`` is a DECLARATION carried into the run header, not an enforcement: it says
    whether ``fn`` opens database connections on worker threads. The surge grading leg passes
    True (``run_ask`` opens transactions on the worker thread and the leg therefore asserts an
    api-role pool of at least ``k + 2``); the W8-3 campaign passes False and keeps
    ``km.common.fanout``'s no-DB contract.

    Submission is ROLLING, not windowed (review finding 3): at most ``k`` futures are outstanding
    and a finished slot is refilled IMMEDIATELY, so occupancy never falls below
    ``min(k, units remaining)`` while work remains. A window barrier would drain to its slowest
    item with the other ``k-1`` slots idle, which is what the OI-390 owner rule forbids — the
    plan's "before each window of `k`" wording is the weaker reading and is superseded here by
    citation. Completed rows are BUFFERED and emitted in submission order as soon as every earlier
    unit is done, so a slow early unit delays appends but never submissions.

    A halt DRAINS: ``should_halt()`` is consulted before each submission, work already in flight is
    finished and appended, and nothing further is submitted. Nothing is appended that was not
    fully handled.

    ``k <= 1`` builds no pool at all — it is a plain serial loop, byte-identical in the rows it
    appends and in their order.
    """
    stats = RunStats()
    already = set(decided_ids())
    pending = [u for u in units if unit_id(u) not in already]
    stats.skipped = len(already)

    def tick() -> None:
        if on_tick is not None:
            on_tick(stats.as_dict())

    #: unit id -> the driver's occupancy when that unit was SUBMITTED (calling thread).
    at_submit: dict[str, int] = {}

    def handle(uid: str, row: dict[str, Any]) -> None:
        row = dict(row)
        row["unit_id"] = uid
        if uid in at_submit and row.get("in_flight_at_submit") is None:
            # absent or explicitly None -> fill it. A REPLAYED record already carries the
            # occupancy of the run it was recorded in, and that reading must survive untouched.
            row["in_flight_at_submit"] = at_submit[uid]
        if row.get("error"):
            stats.errors += 1
        stats.done += 1
        log_append(row)

    if not pending:
        tick()
        return stats

    if k <= 1:
        for unit in pending:
            if should_halt is not None and should_halt():
                stats.halted = True
                break
            uid = unit_id(unit)
            stats.submitted += 1
            stats.in_flight = 1
            stats.max_in_flight_at_submit = 1
            at_submit[uid] = 1
            try:
                row = fn(unit)
            except Exception as exc:  # noqa: BLE001 — an error ROW beats a dead run
                LOG.warning("%s FAILED: %s: %s", uid, type(exc).__name__, exc)
                row = _error_row(uid, exc)
            stats.in_flight = 0
            handle(uid, row)
            tick()
        return stats

    lock = threading.Lock()

    def work(unit: Any) -> dict[str, Any]:
        uid = unit_id(unit)
        with lock:
            stats.in_flight += 1
        try:
            return fn(unit)
        except Exception as exc:  # noqa: BLE001 — an error ROW beats a dead run
            LOG.warning("%s FAILED: %s: %s", uid, type(exc).__name__, exc)
            return _error_row(uid, exc)
        finally:
            with lock:
                stats.in_flight -= 1

    # Rolling pool: `next_index` is the next unit to submit, `ready` the completed-but-unemitted
    # rows keyed by submission index, and `emit_index` the next index owed to `log_append`.
    futures: dict[Future[dict[str, Any]], tuple[int, str]] = {}
    ready: dict[int, tuple[str, dict[str, Any]]] = {}
    next_index = 0
    emit_index = 0

    def drain_ready() -> None:
        nonlocal emit_index
        while emit_index in ready:
            uid, row = ready.pop(emit_index)
            handle(uid, row)
            emit_index += 1

    def submit_one(pool: ThreadPoolExecutor) -> bool:
        nonlocal next_index
        if next_index >= len(pending):
            return False
        if should_halt is not None and should_halt():
            stats.halted = True
            return False
        unit = pending[next_index]
        uid = unit_id(unit)
        # Occupancy INCLUDING this unit's own slot, read on the calling thread at the moment of
        # submission. `stats.in_flight` counts workers currently inside `fn`, so a unit entering
        # a pool that already has three running is the fourth.
        occupancy = min(k, stats.in_flight + 1)
        at_submit[uid] = occupancy
        stats.max_in_flight_at_submit = max(stats.max_in_flight_at_submit, occupancy)
        futures[pool.submit(work, unit)] = (next_index, uid)
        stats.submitted += 1
        next_index += 1
        return True

    with ThreadPoolExecutor(max_workers=k, thread_name_prefix="surge") as pool:
        while len(futures) < k and submit_one(pool):
            pass
        tick()
        while futures:
            done, _pending_futures = wait(set(futures), timeout=tick_s, return_when=FIRST_COMPLETED)
            for fut in done:
                index, uid = futures.pop(fut)
                ready[index] = (uid, fut.result())
                # refill the freed slot IMMEDIATELY, before any appending
                submit_one(pool)
            drain_ready()
            tick()
    drain_ready()
    return stats
