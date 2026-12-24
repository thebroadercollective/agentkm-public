"""The dispatcher's observability surface: audit mirror, alerts, and the `km status` rows.

WHY an audit mirror (design §2.7): the dispatcher's tally lives in one process's memory, so
the only durable record of what it was doing is what it writes down. Every 60 s the
housekeeper persists one `dispatch.snapshot` row; transitions (an engine going stalled or
down, two extract engines serving different weights) additionally persist a `dispatch.alert`
row. That is the OI-29 rule applied here — a degradation nobody can read after the fact is a
silent one.

WHY a 1/0 pool (`dispatch_engine`): the dispatcher is ONE process doing ONE write a minute
from a single task. A worker-role 2/0 engine would hold a second idle connection against the
connection budget for nothing (this engine's ONE connection is itself a budget term since
OI-852: 117/120). The engine is built LAZILY on first use and never at start-up
(design §2.7): the admission plane must come up and start arbitrating even when Postgres is
down — losing the audit mirror is a degradation, losing admission is an outage.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from typing import Literal

import httpx
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from km.common.config import Config
from km.common.db import make_engine, make_personal_engine

log = logging.getLogger(__name__)

#: Same three marks `km status` renders with (km.cli.main.OK/WARN/FAIL). Defined here rather
#: than imported so this module stays free of the click-heavy CLI import;
#: `test_marks_match_the_cli_status_vocabulary` pins them together.
OK = "OK  "
WARN = "WARN"
FAIL = "FAIL"

ACTOR = "system:dispatch"
ACTION_SNAPSHOT = "dispatch.snapshot"
ACTION_ALERT = "dispatch.alert"
#: OI-590: one row per APPLIED hot reload (POST /reload) — ref {"applied": {engine: {field: [old, new]}}, "phase"}.
ACTION_RELOAD = "dispatch.reload"

SNAPSHOT_EVERY_S = 60.0

_ENGINE: Engine | None = None


def dispatch_engine(cfg: Config) -> Engine:
    """The dispatcher's own 1/0 SQLAlchemy engine, built on first use and cached.

    Never call this at start-up (see the module docstring): the first call happens inside the
    housekeeper, one snapshot interval after the process began serving.
    """
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = make_engine(replace(cfg, pool_size=1, pool_max_overflow=0))
    return _ENGINE


# ---- PUS T3.2 (DESIGN §2.1, F10): which database a suspect's status/hold reads go to ----------------------------

#: S4: ``km_personal``'s ``jobs_job_id_seq`` starts here, so a job id at or above it is a personal job. Ids stay
#: globally unique for the dispatcher's waiter map without a database tag on the wire.
PERSONAL_JOB_ID_BASE = 10**12

_PERSONAL_ENGINE: Engine | None = None


class NoPersonalDatabase(RuntimeError):
    """No ``KM_PERSONAL_DATABASE_URL``: the personal plane is not deployed (an expected state, not a read fault)."""


#: Set once the missing-personal-DSN warning has been logged (REVIEW-r1: once per process, not a traceback per
#: suspect per 60 s mirror cycle).
_WARNED_NO_PERSONAL_DSN = False


def read_plane(job_id: int | None) -> Literal["corpus", "personal"]:
    """The database a job's rows live in, by its id range (S4). No job id -> corpus (the hold read of a job-less
    suspect, as before PUS)."""
    return "personal" if job_id is not None and job_id >= PERSONAL_JOB_ID_BASE else "corpus"


def personal_status_engine(cfg: Config) -> Engine:
    """The dispatcher's ``km_personal`` engine for the suspect reads: pool 1/0 (DESIGN §1.6's "+1"; NOT yet a term
    of ``km status``'s ``_BUDGET_FIXED_CONNS`` fence, which counts only the km-side dispatcher engine — it is a
    further +1 to add when the personal plane deploys, OD-6), built LAZILY on
    the first personal suspect read and cached. ``make_personal_engine`` refuses a missing personal DSN and one that
    names the corpus database — it never falls back to ``km``."""
    global _PERSONAL_ENGINE
    if _PERSONAL_ENGINE is None:
        if not cfg.personal_database_url:
            raise NoPersonalDatabase(
                "KM_PERSONAL_DATABASE_URL is not set; it never falls back to km"
            )
        _PERSONAL_ENGINE = make_personal_engine(
            replace(cfg, personal_pool_size=1, personal_pool_max_overflow=0)
        )
    return _PERSONAL_ENGINE


@contextmanager
def suspect_read_conn(
    cfg: Config, corpus_conn: Connection, job_id: int | None
) -> Iterator[Connection]:
    """THE routing seam for a suspect's two PK reads, and the only one (a switch to S1′ — one database — makes this
    yield ``corpus_conn`` always). A corpus job reads on the mirror's own transaction (``corpus_conn``, unchanged); a
    personal job reads on a short transaction of :func:`personal_status_engine`, outside the mirror's."""
    if read_plane(job_id) == "corpus":
        yield corpus_conn
        return
    with personal_status_engine(cfg).begin() as conn:
        yield conn


def _pk_reads(
    conn: Connection, engine: str, job_id: int | None, doc_id: str | None
) -> tuple[str, int | None, str | None, bool]:
    from km.orchestrator import hold

    with conn.begin_nested():
        h = hold.hold_of(conn, doc_id) if doc_id else None
        status = None
        found = False
        if job_id is not None:
            row = conn.execute(
                text("SELECT status::text FROM km.jobs WHERE job_id = :j"), {"j": job_id}
            ).first()
            found = row is not None
            status = str(row[0]) if row is not None else None
    return engine, (h or {}).get("audit_id"), status, found


def suspect_reads(
    cfg: Config, corpus_conn: Connection, engine: str, job_id: int | None, doc_id: str | None
) -> tuple[str, int | None, str | None, bool]:
    """Plan OUTAGE Row 3 (e): the two PK reads for one open suspect episode — the document's hold (the hold table is
    spelled only in km.orchestrator.hold) and the job's status — on the database the job lives in
    (:func:`suspect_read_conn`). Inside a SAVEPOINT: a failed read (or no personal database to read) keeps the episode
    open (found=True, status running), never fails the mirror. The plane-not-deployed case (no personal DSN) is
    logged once at WARNING, without a traceback; a genuine read failure keeps its full ``log.exception``."""
    global _WARNED_NO_PERSONAL_DSN
    try:
        with suspect_read_conn(cfg, corpus_conn, job_id) as conn:
            return _pk_reads(conn, engine, job_id, doc_id)
    except NoPersonalDatabase:
        if not _WARNED_NO_PERSONAL_DSN:
            _WARNED_NO_PERSONAL_DSN = True
            log.warning(
                "dispatch: personal-range suspect job %s on %s but KM_PERSONAL_DATABASE_URL is not set; "
                "personal suspect episodes are kept open (logged once)",
                job_id,
                engine,
            )
        return engine, None, "running", True
    except Exception:  # noqa: BLE001 — best-effort, like the mirror
        log.exception(
            "dispatch: suspect reads for %s (%s plane) failed; episode kept open",
            engine,
            read_plane(job_id),
        )
        return engine, None, "running", True


def _insert(conn: Connection, action: str, ref: dict) -> None:
    conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref) "
            "VALUES (:actor, :action, CAST(:ref AS jsonb))"
        ),
        {"actor": ACTOR, "action": action, "ref": json.dumps(ref, default=str)},
    )


def write_snapshot(conn: Connection, snap: dict) -> None:
    """Persist one `dispatch.snapshot` audit row (the whole `Scheduler.snapshot()` dict)."""
    _insert(conn, ACTION_SNAPSHOT, snap)


def write_alert(conn: Connection, kind: str, ref: dict) -> None:
    """Persist one `dispatch.alert` audit row. `kind` is one of DISPATCH_STALLED /
    DISPATCH_ENGINE_DOWN / DISPATCH_ENGINE_MISMATCH / DISPATCH_ENGINE_UNIDENTIFIED (OI-244
    residual i: a down engine answering `/v1/models` with no identifiable weights, once per down
    episode) and is echoed into `ref.kind` so the row is greppable by `ref->>'kind'` without
    joining anything."""
    _insert(conn, ACTION_ALERT, {"kind": kind, **ref})


def write_row(conn: Connection, action: str, ref: dict) -> None:
    """Persist one row of plan OUTAGE Row 3's tracker (``km.dispatch.episodes``): a ``health.alert`` /
    ``health.clear`` on the admin alert stream (``km status``, ``km health`` and ``GET /api/health`` render it,
    whatever the actor), or a ``dispatch.alert`` whose ``ref`` already carries its ``kind``."""
    _insert(conn, action, ref)


#: Row 3 (d)'s clear of the orchestrator keys takes the SAME lock as their writer
#: (``km.orchestrator.outage.write_outage_alert``), so an open and a clear of one key never interleave.
_ADVISORY_SQL = text("SELECT pg_advisory_xact_lock(hashtext(:k))")


def lock_key(conn: Connection, key: str) -> None:
    conn.execute(_ADVISORY_SQL, {"k": key})


def alert_ref(snap: dict, engine: str) -> dict:
    """The per-engine payload every engine-scoped alert carries.

    Carries `placement` and `waiting_by_lane` deliberately (Task-2 review carry-in): under
    `placement="affinity"` a waiter is counted against every engine it *could* run on, not
    the one it is pinned to, so `stalled` can name an engine that is not the one actually
    starving. The operator has to be able to read the lanes and the placement off the alert
    itself to tell the two situations apart.
    """
    e = (snap.get("engines") or {}).get(engine) or {}
    return {
        "engine": engine,
        "placement": snap.get("placement"),
        "phase": snap.get("phase"),
        "gpu": e.get("gpu"),
        "cap": e.get("cap"),
        "used": e.get("used"),
        "running": e.get("running"),
        "waiting": e.get("waiting"),
        "waiting_by_lane": e.get("waiting_by_lane") or {},
        "oldest_wait_s": e.get("oldest_wait_s"),
    }


def fetch_status(url: str, *, timeout_s: float = 2.0) -> dict | None:
    """GET `<url>/status`, or None when the dispatcher does not answer with a JSON body.

    Never raises: `km status` must render a row for a dead dispatcher, not crash on it.
    """
    try:
        r = httpx.get(url.rstrip("/") + "/status", timeout=timeout_s)
        if r.status_code != 200:
            return None
        body = r.json()
    except Exception as exc:  # noqa: BLE001 — status must never crash
        log.debug("dispatch status probe failed: %s", exc)
        return None
    return body if isinstance(body, dict) else None


def _lanes(waiting_by_lane: dict) -> str:
    return ", ".join(f"{lane} {n}" for lane, n in sorted(waiting_by_lane.items()))


def _engine_detail(e: dict) -> str:
    if e.get("exempt"):
        detail = f"running {e.get('running', 0)} (exempt)"
    else:
        detail = f"running {e.get('used', 0)}/{e.get('cap', 0)}"
    waiting = int(e.get("waiting", 0) or 0)
    if waiting:
        detail += f" waiting {waiting}"
        lanes = _lanes(e.get("waiting_by_lane") or {})
        if lanes:
            detail += f" ({lanes})"
        detail += f" oldest {int(e.get('oldest_wait_s', 0) or 0)} s"
    return detail


def status_lines(
    snap: dict | None, *, url: str | None, phase: str
) -> tuple[int, list[tuple[str, str, str]]]:
    """`(problems, rows)` for `km status`, where each row is `(mark, label, detail)`.

    A dispatcher that does not answer is a FAIL in `ingestion` — admission IS the ingestion
    plane, so nothing is running — and only a WARN in `retrieval`, where the dispatcher runs
    in observe mode and holds no slots (except the always-admitted d3 engine's, which are
    ticketed and counted in observe mode too: lane dispatch-d3). A snapshot whose `phase` disagrees with the system
    phase is a FAIL in either direction (M3): the process was not restarted after a phase
    switch, so it is arbitrating the wrong engine set and its numbers mean nothing.
    """
    if snap is None:
        if not url:
            return 0, [(WARN, "dispatcher", "not configured (KM_DISPATCH_URL unset)")]
        mark = FAIL if phase == "ingestion" else WARN
        detail = f"DOWN — no /status from {url}"
        if mark == FAIL:
            detail += " (nothing is being admitted)"
        return (1 if mark == FAIL else 0), [(mark, "dispatcher", detail)]

    snap_phase = snap.get("phase")
    if snap_phase != phase:
        return 1, [
            (
                FAIL,
                "dispatcher",
                f"phase mismatch: dispatcher {snap_phase!r} vs system {phase!r} — "
                "restart km-dispatch",
            )
        ]

    stalled = set(snap.get("stalled") or [])
    unidentified = set(snap.get("unidentified") or [])
    placement = snap.get("placement")
    problems = 0
    rows: list[tuple[str, str, str]] = []
    for name in sorted(snap.get("engines") or {}):
        e = snap["engines"][name]
        detail = _engine_detail(e)
        if e.get("down"):
            mark = FAIL
            detail = "DOWN — " + detail
            if name in unidentified:
                detail += " (answers /v1/models with no identifiable weights — kept down)"
            problems += 1
        elif name in stalled:
            mark = WARN
            detail = f"STALLED — {detail} [placement {placement}]"
        else:
            mark = OK
        rows.append((mark, name, detail))
    pin = placement_row(snap)
    if pin is not None:
        rows.append(pin)
    rows.extend(cap_rows(snap))
    return problems, rows


def cap_rows(snap: dict) -> list[tuple[str, str, str]]:
    """Post-ING-1 (A), owner R-142-98: WARN rows (never counted as problems — admission still works) when a
    seq-capped engine runs on the km.toml FALLBACK (no stated serve), when a stated cap is STALE (the stated model
    moved since the statement), when a stated cap has no stated model to compare (OI-975), and when seq-capped
    aliases were not restated since the last phase switch. A snapshot
    from a dispatcher predating the change carries no ``cap_source`` and adds no row."""
    engines = snap.get("engines") or {}
    out: list[tuple[str, str, str]] = []
    fallback = sorted(
        n for n, e in engines.items() if e.get("seq_capped") and e.get("cap_source") == "km.toml"
    )
    if fallback:
        out.append(
            (
                WARN,
                "caps",
                f"km.toml fallback ({', '.join(fallback)}) — no stated serve: `km serve-arrangement set` "
                "+ `km dispatch reload`",
            )
        )
    stale = sorted(n for n, e in engines.items() if e.get("cap_stale") == "true")
    if stale:
        out.append(
            (
                WARN,
                "caps",
                f"STALE statement ({', '.join(stale)}) — the model stated now is not the one the cap was stated "
                "for; ask the owner to restate the cap (R-147-264)",
            )
        )
    # OI-975 / OI-1320 (lane s147-hostreads2): a stated cap the dispatcher cannot judge against the owner's MODEL
    # statement — ``not_stated`` (no model stated) or ``restate`` (the cap records no model and the model was stated
    # after it), :func:`km.dispatch.arrangement.stated_identity_verdict`. The note is the verdict's own (never the
    # retired engine read's stored text). A dispatcher predating that verdict reports ``unread`` / ``incomplete``: its
    # row says the running dispatcher predates the statement check (restart it) and quotes no stored note. An engine
    # the dispatcher merely could not read adds nothing here, and a snapshot predating the field adds no row.
    from km.dispatch.arrangement import VERDICTS_UNBASED

    def _arr_capped(e: dict) -> bool:
        return bool(e.get("seq_capped")) and e.get("cap_source") == "arrangement"

    unbased = sorted(
        n
        for n, e in engines.items()
        if _arr_capped(e)
        and e.get("cap_stale") == "unread"
        and e.get("identity_status") in VERDICTS_UNBASED
    )
    if unbased:
        parts = [
            f"{n}: {engines[n].get('identity_note')}" if engines[n].get("identity_note") else n
            for n in unbased
        ]
        out.append(
            (
                WARN,
                "caps",
                f"model NOT STATED for the cap ({'; '.join(parts)}) — the staleness check has no statement to compare",
            )
        )
    legacy = sorted(
        n
        for n, e in engines.items()
        if _arr_capped(e)
        and e.get("cap_stale") == "unread"
        and e.get("identity_status") in ("unread", "incomplete")
    )
    if legacy:
        out.append(
            (
                WARN,
                "caps",
                f"identity verdict from a dispatcher predating the statement check ({', '.join(legacy)}) — restart "
                "km-dispatch to judge the caps against the stated models (R-147-264)",
            )
        )
    notes = sorted(n for n, e in engines.items() if e.get("cap_note"))
    if notes:
        out.append(
            (WARN, "caps", f"engine value disagrees with the statement ({', '.join(notes)})")
        )
    arr = snap.get("arrangement") or {}
    if arr.get("state") == "malformed":
        out.append((WARN, "caps", f"serve-arrangement record MALFORMED: {arr.get('error')}"))
    unrestated = list(arr.get("unrestated") or [])
    if unrestated:
        out.append(
            (WARN, "caps", f"not restated since the last phase switch: {', '.join(unrestated)}")
        )
    return out


def placement_row(snap: dict) -> tuple[str, str, str] | None:
    """OI-244 residual (ii): a WARN row when the plane is PINNED, else None.

    Before this, `placement` appeared only inside a STALLED engine row, so a healthy-but-pinned
    plane rendered all-OK. WARN when the live placement differs from the placement the
    dispatcher was CONFIGURED with, or when this dispatcher process raised any
    DISPATCH_ENGINE_MISMATCH — the second clause is what catches a mismatch under a configured
    `affinity`, where the pin is a no-op and the placements agree. A WARN, like a stall, and
    never counted as a problem: admission still works under affinity.

    A snapshot with no `placement_configured` key comes from a dispatcher predating this change;
    nothing is compared and no row is added.
    """
    if "placement_configured" not in snap:
        return None
    placement = snap.get("placement")
    configured = snap.get("placement_configured")
    mm = snap.get("identity_mismatch") or None
    if placement == configured and not mm:
        return None
    parts = [f"{placement} (configured {configured})"]
    if mm:
        last = mm.get("last") or {}
        engine = last.get("engine") or "start-up cross-engine check"
        parts.append(
            f"identity mismatch ×{mm.get('n', 1)}, last: {engine} drift {last.get('drift')}"
        )
    parts.append("fix the model host, then restart km-dispatch (a pin never lifts on its own)")
    return (WARN, "placement", " — ".join(parts))
