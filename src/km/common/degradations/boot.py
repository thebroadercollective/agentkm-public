"""OI-29 / OI-201 action (c) — the boot-time unexplained-restart check.

WHAT THIS EXISTS FOR. On 2026-08-04 a *read-only* query crossed this container's cgroup limit,
the OOM killer took the postmaster, and the whole cluster was down for about nine minutes.
Nothing alerted. It was discovered as 906 connection-refused errors in a test gate — i.e. the
system's own record of a nine-minute outage was an artefact of something else failing. On a
cgroup-v2 LXC where page cache is charged to the container, that is not a freak event; it is
the standing hazard the OI-201 query rules exist to bound, and a hazard nobody is told about is
one that gets re-run.

THE MECHANISM, and why it is not the design's literal one. Design §2.7 sketches *"if
``pg_postmaster_start_time()`` is newer than the newest ledger row, an unexplained restart
occurred"*. Taken literally that fires on every quiet system: the ledger's whole purpose is to
be empty when nothing is wrong, so "newer than the newest row" would report a restart forever
after the first idle day. Instead the check keeps its OWN marker — the last postmaster start
time it recorded, carried in the detail of the previous ``ops.cluster_oom`` row — and records
one event per DISTINCT postmaster start. That makes it idempotent (running it on every API boot
and from ``km degradations`` costs at most one row per actual restart) and precise.

⚠ IT DETECTS A RESTART, NOT ITS CAUSE, with one exception it can observe: a HOST REBOOT. The
restart is recorded ``info`` only when all of these hold: the host booted after the postmaster last
seen and no more than :data:`HOST_BOOT_WINDOW_S` before the new one; the OOM counter reads 0; and
PostgreSQL's statistics were not discarded since that postmaster was last recorded. The counter
covers only the time since the boot, so a kill BEFORE a reboot is invisible to it, and the unit does
not restart a killed postmaster by itself. PostgreSQL 17 discards its statistics in crash recovery
and keeps them over a clean stop, so ``stats_reset`` is the witness of that kill (a manual reset
reads ``fail`` too). Every other restart stays ``fail``, and so does anything unreadable: the class
is named for the cause that is most likely on this box, the detail says what was and was not
observed, and establishing the cause is the operator's job, from the journal.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text

from km.common.degradations.record import record

logger = logging.getLogger(__name__)

__all__ = ["CLASS_ID", "check_unexplained_restart"]

CLASS_ID = "ops.cluster_oom"

#: Index-backed by ``degradations_class_ts_idx (class, ts DESC)``: an equality predicate on the
#: leading key with ``ORDER BY ts DESC LIMIT 1`` reads one index entry, not the ledger.
_LAST_MARKER_SQL = text(
    "SELECT detail ->> 'postmaster_start_time' AS pst"
    "  FROM km.degradations"
    " WHERE class = :cls"
    " ORDER BY ts DESC"
    " LIMIT 1"
)

_START_TIME_SQL = text("SELECT pg_postmaster_start_time()::text AS pst")


#: How long after the host's boot a postmaster start still counts as part of that boot (36 s was
#: measured on the reboot of 2026-12-22).
HOST_BOOT_WINDOW_S = 300

#: ``btime`` is the HOST's boot (on 2026-12-22, 22 s before this container's PID 1 started).
_PROC_STAT = Path("/proc/stat")
#: The ROOT cgroup's counter: it covers every process since boot. The postgres unit's own file is
#: made anew when the unit restarts, so it could not witness the kill that restarted it.
_MEMORY_EVENTS = Path("/sys/fs/cgroup/memory.events")

_EPOCHS_SQL = text(
    "SELECT extract(epoch FROM pg_postmaster_start_time()) AS started,"
    " extract(epoch FROM CAST(:previous AS timestamptz)) AS previous,"
    " (SELECT extract(epoch FROM stats_reset) FROM pg_stat_bgwriter) AS stats_reset,"
    " (SELECT extract(epoch FROM max(ts)) FROM km.degradations WHERE class = :cls) AS seen"
)


def _counter(path: Path, key: str) -> int | None:
    """The integer after ``key`` in a ``key value`` file, or None where it cannot be read."""
    try:
        for line in path.read_text().splitlines():
            name, _, value = line.partition(" ")
            if name == key:
                return int(value.split()[0])
    except (OSError, ValueError, IndexError):
        pass
    return None


def _restart_reading(conn: Any, previous: str) -> tuple[str, dict[str, Any]]:
    """(severity, detail fields) for a restart: what the host's boot time and OOM counter show."""
    booted = _counter(_PROC_STAT, "btime")
    kills = _counter(_MEMORY_EVENTS, "oom_kill")
    seen = "not readable" if kills is None else str(kills)
    with_host = False
    if booted is not None:
        try:
            row = conn.execute(_EPOCHS_SQL, {"previous": previous, "cls": CLASS_ID}).one()
            started = float(row.started)
            # ``seen``, not ``previous``: crash recovery ends just AFTER the start it belongs to.
            if row.stats_reset is not None and row.seen is not None:
                with_host = (
                    float(row.stats_reset) <= float(row.seen)
                    and float(row.previous) < booted
                    and 0 <= started - booted <= HOST_BOOT_WINDOW_S
                )
        except Exception as exc:  # noqa: BLE001 — unexplained is the fail direction
            logger.warning("degradations boot check: boot-time read failed (swallowed): %s", exc)
    boot_time = None if booted is None else datetime.fromtimestamp(booted, UTC).isoformat()
    explained = with_host and kills == 0
    cause = (
        f"restarted with the host (booted {boot_time})"
        if explained
        else "unknown — restart detected, cause not observed (check the journal)"
    )
    return ("info" if explained else "fail"), {
        "cause": f"{cause}; OOM kills counted since boot (whole container, any process): {seen}",
        "host_boot_time": boot_time,
        "oom_kill_since_boot": kills,
    }


def check_unexplained_restart(conn: Any, *, engine: Any = None) -> dict[str, Any]:
    """Record one ledger event per distinct postmaster start. Never raises.

    Returns ``{"recorded": bool, "baseline": bool, "start_time": str|None,
    "previous": str|None}`` — enough for a caller (or a test) to assert on without reading the
    database, and never used to make the caller's boot conditional on telemetry.

    The write deliberately goes through the writer's OWN transaction (not ``conn=``): the
    question here is *"did a restart occur?"*, which is true whether or not the caller's
    transaction survives — and the caller here is an API startup hook or a CLI command whose
    connection is about to close.
    """
    out: dict[str, Any] = {
        "recorded": False,
        "baseline": False,
        "start_time": None,
        "previous": None,
    }
    try:
        start_time = conn.execute(_START_TIME_SQL).scalar()
        previous = conn.execute(_LAST_MARKER_SQL, {"cls": CLASS_ID}).scalar()
    except Exception as exc:  # noqa: BLE001 — a boot check must never break the boot
        logger.warning("degradations boot check failed (swallowed): %s", exc)
        return out
    if not start_time:
        return out
    out["start_time"], out["previous"] = (
        str(start_time),
        (None if previous is None else str(previous)),
    )
    if previous is not None and str(previous) == str(start_time):
        return out  # same postmaster we last saw — nothing happened, write nothing

    baseline = previous is None
    out["baseline"] = baseline
    # A baseline is INFO: on first install there is no restart to report, only a starting point,
    # and a FAIL on installation day teaches an operator that this line means nothing. A change
    # of postmaster identity after a baseline exists is the real thing, at FAIL, unless the host's
    # own reboot explains it.
    severity, reading = (
        ("info", {"cause": "none: the first postmaster start seen"})
        if previous is None
        else _restart_reading(conn, str(previous))
    )
    out["recorded"] = record(
        CLASS_ID,
        severity=severity,
        subject_type="cluster",
        subject_id="postgres",
        detail={
            "postmaster_start_time": str(start_time),
            "previous_start_time": None if previous is None else str(previous),
            "baseline": baseline,
            # Said plainly so a reader never mistakes the class name for a diagnosis. The
            # 2026-08-04 incident's cause was established from the journal, not from here.
            **reading,
        },
        engine=engine,
        throttle=False,  # rare and individually meaningful; throttling would lose a restart
    )
    return out
