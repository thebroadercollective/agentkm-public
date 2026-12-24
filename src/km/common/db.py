"""Database access — SQLAlchemy Core (no ORM) over psycopg3, per design conventions.

All pipeline stage writes + their job-state transition happen in ONE transaction
(the orchestrator's core guarantee). Use `engine.begin()` for that.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache
from typing import Literal

from sqlalchemy import Connection, Engine, create_engine, make_url, text

from km.common.config import Config, load_config

# Connection-pool role (wave-6b phase 2 budget, see km.toml [database] and D-IMPL-69):
#   "worker" — a stage worker/CLI process: single-threaded, max 2 CONCURRENT connections
#              (proof below), so pool_size=2 / max_overflow=0 gives a deterministic
#              per-process footprint. The default — the conservative, most-common caller
#              (workers, CLI, evalx).
#   "api"    — the FastAPI process: threads per /ask request (anyio's ~40-thread sync-route
#              pool), so it needs a bigger, elastic pool.
#
# WHY 2, EXACTLY — and why `km worker` MUST use get_engine(), not make_engine().
#
# ONE ENGINE PER WORKER PROCESS. Every stage handler's prepare phase opens its own short read
# connection through get_engine() (claims/{extract,resolve,relate,contradict}, ingest/{identify,
# parse,normalize,langdetect,chunk,ocr,embed}, synth/regen_pages). If `km worker` built its
# loop engine with make_engine() instead, the process would hold TWO distinct Engines — two
# QueuePools of 2/0 — and the real worst case would be 50 x 4, not 50 x 2, blowing the
# D-IMPL-69 budget. get_engine() returns ONE @cache'd engine per (plane, role), so the loop
# and its handlers share ONE pool. cli/main.py's `worker` command depends on this;
# tests/unit/test_db_pool.py pins it.
#
# MAX CONCURRENT CHECKOUTS = 2, attained by exactly one code path:
#   * worker_loop's requeue_stale / claim_one / the stage-commit txn / _fail_or_retry each open
#     and RETURN one connection, strictly sequentially — never overlapping (orchestrator/core.py).
#   * No commit() calls ctx.heartbeat(), and no commit() opens a second connection: every
#     heartbeat call site and every get_engine() call site in src/km is prepare-side.
#   * Most prepare()s close their read connection BEFORE the LLM work that heartbeats
#     (_load_doc()/_load_sha256() return a value, not a connection) -> 1 at a time.
#   * relate holds the read CONNECTION across its LLM work but passes NO heartbeat -> 1 at a time.
#     (Connection only: contradict RELEASES the read TRANSACTION before model work — D-IMPL-205.)
#   * regen_pages gives the CONNECTION back before the render (OI-1339; OI-239 released only the
#     transaction). So its worker runs many pages side by side (core._run_slots, [orchestrator.slots])
#     on the same 2/0 pool: a page never holds one connection while it asks for another, and each is
#     held for milliseconds, so the slots take turns and none can wait on a slot that waits.
#     tests/integration/synth/test_page_slots.py pins both. A stage may have slots ONLY under that rule.
#   * claims/resolve.py::_prepare and claims/contradict.py::ContradictHandler.prepare are THE
#     binding cases: each holds its get_engine().connect() read connection open AND passes
#     heartbeat=ctx.heartbeat down (build_resolve_prep / _build_prep -> _evaluate), which beats
#     mid-loop on make_heartbeat's own separate engine.begin() -> 2 concurrent. (contradict
#     joined resolve here under OI-240; before that its 20-50 min rationale loop never beat at
#     all. It still opens no connection of its own: the beat IS the orchestrator's closure.)
#     A link re-ask batch is the third of this shape (OI-1368, km.graph.link.reask.Kept.keep): it holds its read
#     connection and writes its answers down on a second one, on the thread that beats, so never beside a beat.
#
# So 2 is provable, but it is TIGHT — max_overflow=0 means a 3rd concurrent checkout is not a
# slowdown, it is a QueuePool timeout, i.e. a worker failure. A new handler that opens a nested
# connection while heartbeating, or a commit() that heartbeats, would need this raised (and
# D-IMPL-69's budget recomputed). Do not add one without re-deriving both.
#
# Re-verified 2026-07-21 (OI-120) against the post-saturation extract prepare: the saturation
# store landed after this proof was written, but claims/extract.py's prepare opens NO transaction
# across a saturation pass and its lone get_engine().connect() is a scoped `with`, so it holds no
# connection during LLM work — resolve._prepare remained the SOLE 2-concurrent path until
# OI-240 made contradict's prepare the second (same shape, same bound). The proof holds
# unchanged; only the worker-count numeral moved (26 -> 34 -> 42; OI-62 extract 8->16).
#
# THE ONE PROCESS SIZED OTHERWISE (K3 lane L9b; REVIEW-L9b-FOLD-SCOPED N-M1, controller D-2395): the
# rebuild driver's command line (scripts/k3/rebuild.py --page-workers N, N > 1) runs N regen_pages
# jobs side by side in ONE process (km.graph.rebuild.driver.fan_out). It was sized when each render
# still HELD its read connection through the model work (until OI-1339); the room is kept. It
# calls :func:`size_worker_pool` BEFORE its first get_engine(), which builds THIS process's cached
# corpus worker engine with pool_size + max_overflow >= N + 2 (the driver's own two: its main
# thread, and a turn for the short own-transaction rows a render may write while it holds its
# read connection - an llm/embed degradation row (km.common.degradations.record), the
# dispatcher's outage / configuration notifiers - which wait for a free slot and are dropped
# after the pool's timeout when none comes). km.toml's [database] values are not edited and no
# other process reads the sizing; the driver runs on a copy, never km (1.11 (7)), with at most
# 64 + 2 connections (--page-workers 1 .. 64). Every other process: the proof above, unchanged.
#
# PUS T1.5 (docs/plans/session-141b/pus/DESIGN.md §1.6/§1.7): PLANE-BASED ROUTING. A process is on
# the corpus plane (``km``) unless it was started with ``KM_PLANE=personal`` (the
# ``km-workers@personal-<n>`` family), and the API may switch ONE request to the personal plane
# through the request ContextVar (:func:`request_plane`). get_engine() is a thin dispatcher
# OUTSIDE the cache: it reads the plane and returns one of two separately @cache'd engines,
# _corpus_engine(role) / _personal_engine(role). The cache key never depends on the ContextVar, so
# an engine held by a caller is never swapped mid-process, and in a corpus process every object is
# the one this module returned before PUS (the proof above is unchanged there).
# A personal worker holds ONE personal 2/0 pool (the proof above, applied to km_personal) plus ONE
# corpus 1/0 pool reachable ONLY through get_corpus_engine() for the §1.7 allowlist; nothing else
# can reach the corpus from a personal plane (get_engine never returns it, a bare make_engine()
# refuses).
Role = Literal["worker", "api"]
Plane = Literal["corpus", "personal"]
PLANES: tuple[Plane, ...] = ("corpus", "personal")

#: The environment variable naming a process's plane. Unset or empty = corpus.
PLANE_ENV = "KM_PLANE"

#: DESIGN §1.7 read side: the corpus-global tables a personal-plane caller reads from ``km`` (through
#: get_corpus_engine()). ``km_personal`` carries these tables EMPTY (global-empty, §7.1), so a mis-routed
#: read fails visibly instead of reading defaults. ``km.lang_regconfig`` is a function present in both
#: databases (no row). Widening this set is a design change.
#: Session 147 K3 CF-1 (REVIEW-L1a-code C-2, D-2169): + ``property_categories``, the new graph's category list
#: (migration 0084), whose design row is DESIGN-KG r1.5 2.1 MG-5 "table content shared read-only": one list for every
#: store, global-empty in ``km_personal``, read through :func:`allowlist_read` only (lane L4).
CORPUS_READ_ALLOWLIST: frozenset[str] = frozenset(
    {"config", "strata_gates", "users", "sessions", "stores", "property_categories"}
)

#: DESIGN §1.7 write side: plane outage and degradation rows a personal-plane process writes to ``km``
#: so corpus health sees a plane outage wherever it was detected. Each goes through its OWN short
#: corpus transaction, outside any personal stage transaction (r3 F9).
#: PUS-DEC-2 / CONTRACTS.md section 4.5 (Rev 1.1): the purge job's final mark is the one registry write a personal
#: worker makes (``stores``: ``purged_at`` only), with its id-only ``pus.*`` audit row.
CORPUS_WRITE_ALLOWLIST: dict[str, str] = {
    "degradations": (
        "classes of a model plane (CORPUS_WRITE_DEGRADATION_PLANES) and the classes of "
        "CORPUS_WRITE_DEGRADATION_CLASSES only"
    ),
    "audit_log": (
        "outage / configuration alert keys (health.alert / health.clear) and the id-only pus.* "
        "purge keys only"
    ),
    "embed_probe": "embedding-plane telemetry (global-empty in km_personal)",
    "stores": "the purge job's final mark (purged_at) only",
}

#: The degradation-registry planes whose classes are model-plane outages (write side). Classes of any
#: other plane (ingest, claims, synth, retrieval, meta, ops) are per-document or per-store events with
#: content-bearing ``detail`` and stay in ``km_personal`` (DESIGN §1.7, §5). Session 146 lane L1 (RV-L1 m5): + ``model``,
#: the endpoint -> model map's classes (which model answers behind an endpoint: endpoint names, model ids, read
#: reasons — no content), a fact about the shared engines wherever it was read.
CORPUS_WRITE_DEGRADATION_PLANES: frozenset[str] = frozenset({"llm", "embed", "model"})

#: PUS-DEC-2 (docs/plans/session-142/pus/CONTRACTS.md section 6): classes of OTHER planes that a personal-plane
#: process writes to ``km`` BY CLASS, never by plane (widening by plane would be fail-open). Today one class: the
#: job-usage telemetry writer's double failure, which runs inside every stage of every worker and whose detail is
#: ``{stage, attempt, source}`` (ids, a number, a fixed code). Pinned with its writer's detail keys by
#: tests/unit/test_db_plane_routing.py; a change here and that pin move together.
CORPUS_WRITE_DEGRADATION_CLASSES: frozenset[str] = frozenset({"meta.marker_write_failed"})

_CONNECT_ARGS = {"options": "-csearch_path=km,public"}

_REQUEST_PLANE: ContextVar[Plane | None] = ContextVar("km_request_plane", default=None)


class PlaneRoutingError(RuntimeError):
    """A plane-routing rule was broken: an unknown plane, a personal DSN naming the corpus database,
    or a corpus engine requested from the personal plane outside get_corpus_engine()."""


def bind_request_plane[T, R](fn: Callable[[T], R]) -> Callable[[T], R]:
    """Wrap ``fn`` so it runs under the CALLER's request plane on whatever thread executes it.

    A ContextVar does not reach a ``ThreadPoolExecutor`` thread, so every executor that runs
    DB-touching work under a personal request must bind it (``km.common.fanout`` does). The plane is
    captured NOW, on the submitting thread; the wrapper sets it for the call and resets it after, so
    a leg's own ``set()`` never outlives its unit or reaches another leg (each pool thread has its
    own context). With no request override the function is returned unchanged."""
    plane = _REQUEST_PLANE.get()
    if plane is None:
        return fn

    def bound(item: T) -> R:
        token = _REQUEST_PLANE.set(plane)
        try:
            return fn(item)
        finally:
            _REQUEST_PLANE.reset(token)

    return bound


def _check_plane(value: str) -> Plane:
    if value == "corpus":
        return "corpus"
    if value == "personal":
        return "personal"
    raise PlaneRoutingError(f"unknown plane {value!r}: expected one of {PLANES}")


def process_plane() -> Plane:
    """The plane this PROCESS was started on (``KM_PLANE``; unset or empty = corpus). Fail-closed:
    any other value raises rather than silently routing to the corpus."""
    raw = os.environ.get(PLANE_ENV, "")
    return "corpus" if raw == "" else _check_plane(raw)


def current_plane() -> Plane:
    """The plane of the current request (the API's ContextVar) or, outside one, the process plane.

    A personal PROCESS is personal whatever the ContextVar says: the request override exists for the
    corpus-plane API only, so no request dependency or fan-out leg can lower a personal process onto
    the corpus (Fable r1)."""
    proc = process_plane()
    if proc == "personal":
        return proc
    req = _REQUEST_PLANE.get()
    return req if req is not None else proc


def on_corpus_plane() -> bool:
    """True only when this process, and its request if any, runs on the CORPUS plane; False on a personal plane AND on
    an unreadable one (a ``KM_PLANE`` outside the vocabulary raises :class:`PlaneRoutingError` in
    :func:`current_plane`: read here as not-corpus, fail closed). Never raises.

    THE guard for every corpus-plane-only side effect that writes TEXT outside a personal store's tree (owner
    R-141b-3: only the owning user sees a store's contents; R-141b-10: user delete = purge, and the purge removes
    ``/srv/km/personal/<store>/`` only): the WA-5 runaway body copy (``write_runaway_capture``, src/km/common/llm.py;
    REVIEW-WA5 C-1), ``[extraction].claim_capture`` (``km.claims.claimcapture.write_capture``) and
    ``[timeline].capture_bodies`` (``km.common.timeline.JobUsage.note_body``) (controller D-1687, D-1688), and
    ``[ocr].capture_cut_bodies_dir`` (``km.ingest.cut_capture.capture_cut_body``; OI-1188 G1, D-1696). The class pin
    tests/unit/pus/test_plane_text_sinks.py lists every file writer under src/km with its class and fails on a new one,
    or on a guarded one whose guard no longer precedes its first write (OI-1188 G0).

    LIMIT (REVIEW-WA5-r1 r-6): the request plane is a context variable, so a BARE thread (``threading.Thread`` or a
    pool not started through :mod:`km.common.fanout`, which binds it) of a corpus process serving a personal request
    reads True here; only the process plane (``KM_PLANE``) holds on every thread. Today no persisted capture runs
    there (the guarded writers above run in worker stages, whose plane is the process plane); a new writer reached
    from a request must run its threads through :mod:`km.common.fanout`."""
    try:
        return current_plane() == "corpus"
    except Exception:  # noqa: BLE001 — an unreadable plane is never the corpus plane
        return False


@contextmanager
def request_plane(plane: Plane) -> Iterator[None]:
    """Run the body on ``plane`` for THIS context only (the API's require-scope dependency). The
    process plane and every cached engine are untouched; the previous value is restored on exit."""
    token = _REQUEST_PLANE.set(_check_plane(plane))
    try:
        yield
    finally:
        _REQUEST_PLANE.reset(token)


def _to_sqlalchemy_url(dsn: str) -> str:
    """Normalize a libpq/postgres URL to the psycopg3 SQLAlchemy driver."""
    if dsn.startswith("postgresql+"):
        return dsn
    if dsn.startswith("postgresql://"):
        return "postgresql+psycopg://" + dsn[len("postgresql://") :]
    if dsn.startswith("postgres://"):
        return "postgresql+psycopg://" + dsn[len("postgres://") :]
    return dsn


def _build_engine(dsn: str, pool_size: int, max_overflow: int) -> Engine:
    # search_path pinned to the km schema for every connection.
    # OI-1188 G2 (D-1696): hide_parameters on EVERY engine (corpus, personal, the allowlist engine): a failed
    # statement's text then names no bound value, so a traceback in the journal (outside any store, never purged)
    # carries no chunk / claim / page text on either plane. LIMIT: the server's own message (a constraint
    # violation's DETAIL, an invalid-input error) can still quote a value; hide_parameters does not reach it
    # (km.pus.scope.personal_engine says the same).
    return create_engine(
        _to_sqlalchemy_url(dsn),
        connect_args=dict(_CONNECT_ARGS),
        pool_pre_ping=True,
        pool_size=pool_size,
        max_overflow=max_overflow,
        future=True,
        hide_parameters=True,
    )


def _make_corpus_engine(config: Config | None, role: Role, *, room: int | None = None) -> Engine:
    """``room``: the connections the pool must hand out at once (pool_size raised to reach it; km.toml's values stand
    when they already give it, or when max_overflow is unbounded). Only :func:`size_worker_pool`'s process passes one."""
    config = config or load_config()
    if not config.database_url:
        raise RuntimeError(
            "KM_DATABASE_URL is not set (env or /etc/km/env). Cannot connect to PostgreSQL."
        )
    if role == "api":
        pool_size = config.api_pool_size
        max_overflow = config.api_pool_max_overflow
    else:
        pool_size = config.pool_size
        max_overflow = config.pool_max_overflow
    if room is not None and max_overflow >= 0 and pool_size + max_overflow < room:
        pool_size = room - max_overflow
    return _build_engine(config.database_url, pool_size, max_overflow)


def make_engine(config: Config | None = None, role: Role = "worker") -> Engine:
    """Build an engine pinned to the connection-pool budget for `role`.

    `role="worker"` (default) covers stage workers, the CLI, and the scheduler — a
    deterministic 2/0 pool. `role="api"` is the larger, elastic pool FastAPI needs because
    it threads per request. Callers that pass only `config` (positionally or by keyword)
    keep getting the worker pool unchanged — this is deliberate: it lets a caller opt into
    the API pool later (`make_engine(cfg, role="api")`) without a behavior change for
    everyone else.

    PUS: this always builds a CORPUS engine, so it REFUSES on the personal plane — a personal-plane
    caller reaches the corpus only through :func:`get_corpus_engine` (DESIGN §1.7).
    """
    if current_plane() == "personal":
        raise PlaneRoutingError(
            "make_engine() builds a corpus (km) engine and is refused on the personal plane: use "
            "get_engine() (km_personal) or get_corpus_engine() for the DESIGN §1.7 allowlist"
        )
    return _make_corpus_engine(config, role)


def _db_name(dsn: str) -> str | None:
    return make_url(_to_sqlalchemy_url(dsn)).database


def make_personal_engine(config: Config | None = None, role: Role = "worker") -> Engine:
    """Build a ``km_personal`` engine (DESIGN §1.6 pools: worker 2/0, api 3+2). Fail-closed: no
    personal DSN, or one naming the corpus database, raises; it never falls back to the corpus."""
    config = config or load_config()
    if not config.personal_database_url:
        if config.personal_database_url_ignored:
            # item pus2-t3 (r3 open point O-3): the value was found but is not the corpus database's personal twin
            raise RuntimeError(
                f"{config.personal_database_url_ignored}: the personal plane has no database here, and it never "
                "falls back to the corpus DSN."
            )
        raise RuntimeError(
            "KM_PERSONAL_DATABASE_URL is not set (env or /etc/km/env): the personal plane has no "
            "database, and it never falls back to the corpus DSN."
        )
    personal_db = _db_name(config.personal_database_url)
    if config.database_url and personal_db == _db_name(config.database_url):
        raise PlaneRoutingError(
            f"KM_PERSONAL_DATABASE_URL names the corpus database {personal_db!r}: refused"
        )
    if role == "api":
        pool_size = config.personal_api_pool_size
        max_overflow = config.personal_api_pool_max_overflow
    else:
        pool_size = config.personal_pool_size
        max_overflow = config.personal_pool_max_overflow
    return _build_engine(config.personal_database_url, pool_size, max_overflow)


#: every engine the three @cache'd builders below returned, so that clear_engine_caches() can CLOSE what it drops
#: (lane pus-pipe fold r2, V2: dropped engines kept their pooled connections open until the garbage collector ran)
_cached_engines: list[Engine] = []


def _remember(engine: Engine) -> Engine:
    _cached_engines.append(engine)
    return engine


#: The room :func:`size_worker_pool` asked for this process's corpus WORKER engine, read when that engine is built;
#: None: km.toml's [database] values (every process but the rebuild driver's command line).
_worker_room: int | None = None


@cache
def _corpus_engine(role: Role = "worker") -> Engine:
    room = _worker_room if role == "worker" else None
    return _remember(_make_corpus_engine(None, role, room=room))


def pool_room(engine: Engine) -> int | None:
    """The connections ``engine``'s pool hands out at once (pool_size + max_overflow); None when unbounded or unread."""
    pool = engine.pool
    size = getattr(pool, "size", None)
    over = getattr(pool, "_max_overflow", None)
    if not callable(size) or not isinstance(over, int) or over < 0:
        return None
    held = size()
    return held + over if isinstance(held, int) else None


def size_worker_pool(room: int) -> Engine:
    """THE REBUILD DRIVER'S POOL (the proof above, "THE ONE PROCESS SIZED OTHERWISE"): build THIS process's cached corpus
    worker engine, the one get_engine() returns to the driver and to every handler it runs, with at least ``room``
    connections (pool_size + max_overflow; pool_size raised, km.toml not edited). Returns that engine.

    Called BEFORE the process's first get_engine(): an engine already built with less room REFUSES (RuntimeError) - it
    is never swapped under a caller that holds it, and the process keeps ONE worker pool. The corpus plane only (the
    driver refuses the personal plane, R-147-80)."""
    global _worker_room
    if not isinstance(room, int) or isinstance(room, bool) or room < 1:
        raise ValueError("size_worker_pool: room is a positive int")
    if current_plane() != "corpus":
        raise PlaneRoutingError(
            "size_worker_pool() sizes the corpus worker engine: the corpus plane only"
        )
    _worker_room = max(room, _worker_room or 0)
    engine = _corpus_engine("worker")
    got = pool_room(engine)
    if got is not None and got < room:
        raise RuntimeError(
            f"size_worker_pool: this process's worker engine was built before its pool was sized (room {got} < {room})"
        )
    return engine


@cache
def _personal_engine(role: Role = "worker") -> Engine:
    return _remember(make_personal_engine(role=role))


@cache
def _corpus_allowlist_engine() -> Engine:
    """A personal WORKER process's corpus engine for the §1.7 allowlist: pool 1/0 (DESIGN §1.6)."""
    config = load_config()
    if not config.database_url:
        raise RuntimeError(
            "KM_DATABASE_URL is not set (env or /etc/km/env). Cannot connect to PostgreSQL."
        )
    return _remember(
        _build_engine(
            config.database_url,
            config.corpus_allowlist_pool_size,
            config.corpus_allowlist_pool_max_overflow,
        )
    )


def get_engine(role: Role = "worker") -> Engine:
    """The engine for the CURRENT plane: one per (plane, role) per process.

    Not itself cached (the plane check must run on every call); each plane's engine is @cache'd per
    `role`, so a caller can never be silently handed the wrong pool and the corpus plane keeps its
    one-engine-per-process premise."""
    if current_plane() == "personal":
        return _personal_engine(role)
    return _corpus_engine(role)


def get_corpus_engine(role: Role = "worker") -> Engine:
    """The corpus (``km``) engine for the DESIGN §1.7 allowlist — the ONLY way a personal-plane caller
    reaches the corpus. Keyed on the PROCESS plane (never the ContextVar): in a corpus process (the
    API included, even under a personal request) it is the process's own corpus engine; in a
    personal worker process it is the 1/0 allowlist engine, and ``role="api"`` there is REFUSED: a
    personal process has no corpus API pool (DESIGN §1.6 budget; Fable r1)."""
    if process_plane() == "personal":
        if role != "worker":
            raise PlaneRoutingError(
                f"get_corpus_engine(role={role!r}) in a personal process: the corpus allowlist "
                "there is the 1/0 worker engine only (DESIGN §1.6)"
            )
        return _corpus_allowlist_engine()
    return _corpus_engine(role)


def corpus_global_write_engine(engine: Engine | None = None) -> Engine:
    """The engine for a §1.7 WRITE-side row (plane outage / degradation / embed telemetry). On the
    corpus plane it is ``engine`` (or get_engine()) unchanged; on the personal plane it is the corpus
    engine. Callers write through their OWN short transaction on it, never the stage transaction."""
    if current_plane() == "personal":
        return get_corpus_engine()
    return engine if engine is not None else get_engine()


@contextmanager
def allowlist_read(conn: Connection) -> Iterator[Connection]:
    """PUS-P2-H1 (DESIGN section 1.7, read side): the connection a reader of a CORPUS-global table (``km.config``,
    ``km.strata_gates``, ``km.users``, ``km.sessions``, ``km.stores``, the new graph's ``property_categories``: the set
    is :data:`CORPUS_READ_ALLOWLIST`) must use when it was handed a connection.

    On the corpus plane it is ``conn`` itself, unchanged (the statement stays in the caller's transaction). On the
    personal plane the passed connection is a personal one, whose copy of those tables is global-empty, so the read
    takes its OWN short read on :func:`get_corpus_engine` instead (rolled back after; it writes nothing)."""
    if current_plane() != "personal":
        yield conn
        return
    with get_corpus_engine().connect() as corpus:
        try:
            yield corpus
        finally:
            corpus.rollback()


def clear_engine_caches() -> None:
    """Drop every cached engine and close its pooled connections (tests only; a live process never re-routes).

    A connection still checked out is not closed by ``dispose()``; it is closed when it is returned. A sizing asked by
    :func:`size_worker_pool` is dropped with them."""
    global _worker_room
    _worker_room = None
    dropped = list(_cached_engines)
    _cached_engines.clear()
    _corpus_engine.cache_clear()
    _personal_engine.cache_clear()
    _corpus_allowlist_engine.cache_clear()
    for engine in dropped:
        engine.dispose()


def ping(engine: Engine) -> str:
    """Return the server version string, raising on failure."""
    with engine.connect() as conn:
        return conn.execute(text("SHOW server_version")).scalar_one()
