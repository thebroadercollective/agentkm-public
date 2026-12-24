"""`km status` readers for the ingestion-session records nothing else surfaces (OI-743, OI-677).

Session 142, plan step D-PRE: both must exist before the first `km ingest session-open` (OI-605).

* **ingest session metrics** (OI-743). OI-605's writers never fail a stage: a failed telemetry write
  is rolled back to its savepoint and leaves ONE ``metrics_write_failed`` row
  (:mod:`km.orchestrator.session_metrics`). Until this reader only `km ingest session-show` read
  those rows, so a session whose totals are incomplete looked exactly like a complete one. The line
  reads the OPEN session, else the newest, and WARNs on any failure row.
* **partial-run extract verdicts** (OI-677). Since OI-643 a partial extract run writes its verdict
  to per-run maps on ``documents.meta`` (never the full run's keys), and the OI-643 marking act
  marks documents whose doc-level verdict a pre-fix partial run wrote. A ``region_accept``-tagged
  run (OI-624 ROW 4) is the same class: page-scoped, written to its own map. None of the three is
  read by any other status line or triage view. REPORT-ONLY: INFO on a reading, never WARN.

Conventions (the F3 convention of `km status`): every reader catches its own query failure, rolls
the shared status connection back, and returns WARN ``query FAILED`` — never a crash and never a
green line for a failed instrument. Neither line ever enters the exit code.

Cost: the session read is one aggregate over the session's own rows (the primary key's leading
column; constant in the store's size); the partial read is one scan of ``km.documents`` (the
`_extract_gate_counts` precedent in :mod:`km.cli.main`).
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from km.common.degradations import census_scope
from km.orchestrator.session_metrics import WRITE_FAILED_FAMILY, session_row

#: `km status` vocabulary — the values of :data:`km.cli.main.OK` / ``WARN`` / ``INFO`` (pinned by
#: test; importing them would make this module import the whole CLI).
OK = "OK  "
WARN = "WARN"
INFO = "INFO"

SESSION_LABEL = "ingest session metrics"
PARTIAL_LABEL = "partial-run extract verdicts"

#: The ``documents.meta`` keys read below — the extract writers' constants
#: (``km.claims.extract.PARTIAL_OVERWRITE_META_KEY`` / ``PARTIAL_GATE_META_KEY`` /
#: ``REGION_GATE_META_KEY``), lockstep-pinned by test: importing extract here would load the claim
#: plane on every `km status`.
PARTIAL_OVERWRITE_KEY = "extract_partial_overwrite"
PARTIAL_GATE_KEY = "extract_gate_partial"
REGION_GATE_KEY = "extract_gate_region_accept"
#: The audit actions that carry the per-run records (named on the line: no triage view lists them).
_PARTIAL_AUDIT_ACTION = "extract_gate_advisory_partial"
_REGION_AUDIT_ACTION = "extract_gate_advisory_region"


@contextmanager
def _bounded_read(conn: Any) -> Generator[None, None, None]:
    """Each status row re-arms its bound: a failed earlier row rolled back SET LOCAL.

    On failure the caller rolls back instead of issuing SQL in an aborted transaction.
    """
    conn.execute(text("SET LOCAL statement_timeout = '5s'"))
    yield
    conn.execute(text("SET LOCAL statement_timeout = DEFAULT"))


def _recover(conn: Any) -> None:
    """Roll back the shared `km status` connection after a swallowed query error (else every later
    status query dies in the aborted transaction — `km.cli.main._abort_recover`)."""
    try:
        conn.rollback()
    except Exception:  # noqa: BLE001 — a dead connection is reported by the caller's own line
        pass


def _first_line(exc: BaseException) -> str:
    return (str(exc).splitlines() or [type(exc).__name__])[0]


def _stamp(ts: datetime | None) -> str:
    if ts is None:
        return "?"
    if ts.tzinfo is not None:
        ts = ts.astimezone(UTC)
    return ts.strftime("%Y-%m-%dT%H:%MZ")


# ===============================================================================================
# OI-743 — metrics_write_failed of the open (else newest) session
# ===============================================================================================


@dataclass(frozen=True)
class SessionWriteHealth:
    session_id: int
    started_at: datetime | None
    ended_at: datetime | None
    #: SUM of the session's ``metrics_write_failed`` counters (one per failed write or hook).
    failed: int
    #: Documents with at least one failure row.
    failed_docs: int
    failed_by_stage: dict[str, int]
    #: Documents with ANY metric row in the session (the denominator an operator reads K against).
    docs_recorded: int

    @property
    def is_open(self) -> bool:
        return self.ended_at is None


#: ROLLUP gives the per-stage rows and the session total (``stage IS NULL``) in ONE statement; the
#: distinct-document counts must come from the total row (a document can fail on two stages).
_WRITE_HEALTH_SQL = text(
    "SELECT stage,"
    "       COALESCE(sum(value) FILTER (WHERE metric = :m), 0)::bigint AS failed,"
    "       count(DISTINCT doc_id) FILTER (WHERE metric = :m) AS failed_docs,"
    "       count(DISTINCT doc_id) AS docs"
    "  FROM km.ingest_session_metrics WHERE session_id = :s"
    " GROUP BY ROLLUP (stage)"
)


def read_session_write_health(conn: Any) -> SessionWriteHealth | None:
    """The open session's write health, else the newest session's, else None (no session ever).
    Raises on a query failure — :func:`session_metrics_line` is the swallowing caller."""
    row = session_row(conn)
    if row is None:
        return None
    sid = int(row["session_id"])
    failed = failed_docs = docs = 0
    by_stage: dict[str, int] = {}
    for r in conn.execute(_WRITE_HEALTH_SQL, {"s": sid, "m": WRITE_FAILED_FAMILY}).mappings():
        if r["stage"] is None:
            failed, failed_docs, docs = int(r["failed"]), int(r["failed_docs"]), int(r["docs"])
        elif int(r["failed"]):
            by_stage[str(r["stage"])] = int(r["failed"])
    return SessionWriteHealth(
        session_id=sid,
        started_at=row.get("started_at"),
        ended_at=row.get("ended_at"),
        failed=failed,
        failed_docs=failed_docs,
        failed_by_stage=by_stage,
        docs_recorded=docs,
    )


def session_metrics_detail(h: SessionWriteHealth | None) -> tuple[str, str]:
    """Pure formatter. WARN when the session carries any failure row — open OR closed: closing a
    session must not turn the line green. With none open and no failure the line is INFO (a neutral
    statement that nothing is being recorded), and OK only for an open session with zero failures."""
    if h is None:
        return INFO, (
            "none opened — stages record NO session metrics until `km ingest session-open` (OI-605)"
        )
    if h.is_open:
        head = f"session {h.session_id} OPEN since {_stamp(h.started_at)}"
        tail = ""
    else:
        head = f"session {h.session_id} closed {_stamp(h.ended_at)}"
        tail = " · no session is OPEN: stages record NO session metrics now"
    if not h.failed:
        body = f"metrics_write_failed = 0 (docs 0); {h.docs_recorded} doc(s) recorded"
        return (OK if h.is_open else INFO), f"{head}: {body}{tail}"
    stages = ", ".join(f"{st}={n}" for st, n in sorted(h.failed_by_stage.items()))
    by = f"; {stages}" if stages else ""
    body = (
        f"metrics_write_failed = {h.failed} (docs {h.failed_docs}{by}) of {h.docs_recorded} doc(s)"
        " recorded — the session's totals are INCOMPLETE: read the workers' `session_metrics:` log"
        " lines and `km ingest session-show` (OI-743)"
    )
    return WARN, f"{head}: {body}{tail}"


def session_metrics_line(conn: Any) -> tuple[str, str]:
    """(status, detail) for the ``ingest session metrics`` line. A database migration 0059 has not
    reached reads OK/"—" (the migrations line already FAILs on the ledger; the 0021 truncation-line
    convention); any other failure reads WARN ``query FAILED``. Always rolled back on failure."""
    from psycopg.errors import UndefinedTable

    try:
        with _bounded_read(conn):
            health = read_session_write_health(conn)
    except Exception as exc:  # noqa: BLE001 — status must never crash
        _recover(conn)
        if isinstance(getattr(exc, "orig", exc), UndefinedTable):
            return OK, "— (migration 0059 not applied)"
        return WARN, f"query FAILED: {_first_line(exc)}"
    return session_metrics_detail(health)


# ===============================================================================================
# OI-677 — extract verdicts that are not a full run's
# ===============================================================================================


@dataclass(frozen=True)
class PartialRunCounts:
    #: LIVE documents carrying the OI-643 mark (doc-level verdict written by a pre-fix partial run).
    marked: int
    #: LIVE documents with at least one entry in the partial-run gate map (soft or hard).
    partial_signal: int
    #: … of which at least one entry carries a hard code (with no page to hold, its only record).
    partial_hard: int
    #: LIVE documents with at least one entry in the region-accept run gate map.
    region_signal: int
    #: Rejected / superseded documents carrying any of the three — named, never counted (OI-720).
    retired: int


_RETIRED_IN = "(" + ", ".join(f"'{s}'" for s in census_scope.EXCLUDED_DOC_STATUSES) + ")"
_RETIRED_WORDS = "/".join(census_scope.EXCLUDED_DOC_STATUSES)


def _nonempty_map(key: str) -> str:
    return f"(jsonb_typeof(meta->'{key}') = 'object' AND meta->'{key}' <> '{{}}'::jsonb)"


#: One scan of km.documents. A grounding record alone (``extract_grounding_partial``) is NOT a
#: signal — every partial run writes one — so it is not read. The CASE keeps ``jsonb_each`` off a
#: non-object value (it would raise and fail the whole line).
_PARTIAL_SQL = text(
    "WITH d AS ("
    f"  SELECT status::text IN {_RETIRED_IN} AS retired,"
    f"         meta ? '{PARTIAL_OVERWRITE_KEY}' AS marked,"
    f"         {_nonempty_map(PARTIAL_GATE_KEY)} AS psig,"
    f"         {_nonempty_map(REGION_GATE_KEY)} AS rsig,"
    f"         CASE WHEN {_nonempty_map(PARTIAL_GATE_KEY)} THEN EXISTS ("
    f"           SELECT 1 FROM jsonb_each(meta->'{PARTIAL_GATE_KEY}') e"
    "            WHERE jsonb_typeof(e.value->'hard_codes') = 'array'"
    "              AND jsonb_array_length(e.value->'hard_codes') > 0)"
    "         ELSE false END AS phard"
    "    FROM km.documents"
    f"   WHERE meta ?| ARRAY['{PARTIAL_OVERWRITE_KEY}', '{PARTIAL_GATE_KEY}', '{REGION_GATE_KEY}'])"
    " SELECT count(*) FILTER (WHERE marked AND NOT retired) AS marked,"
    "        count(*) FILTER (WHERE psig AND NOT retired) AS partial_signal,"
    "        count(*) FILTER (WHERE phard AND NOT retired) AS partial_hard,"
    "        count(*) FILTER (WHERE rsig AND NOT retired) AS region_signal,"
    "        count(*) FILTER (WHERE retired AND (marked OR psig OR rsig)) AS retired"
    "   FROM d"
)


def read_partial_run_counts(conn: Any) -> PartialRunCounts:
    r = conn.execute(_PARTIAL_SQL).mappings().one()
    return PartialRunCounts(
        marked=int(r["marked"]),
        partial_signal=int(r["partial_signal"]),
        partial_hard=int(r["partial_hard"]),
        region_signal=int(r["region_signal"]),
        retired=int(r["retired"]),
    )


def partial_run_detail(c: PartialRunCounts) -> tuple[str, str]:
    """Pure formatter. REPORT-ONLY: INFO whenever a live document carries a record, OK "0" when none
    does; retired documents are named after the count and never move the status (OI-720)."""
    retired = (
        f" · +{c.retired} doc(s) on {_RETIRED_WORDS} docs EXCLUDED (OI-720)" if c.retired else ""
    )
    if not (c.marked or c.partial_signal or c.region_signal):
        return OK, "0" + retired
    hard = f" ({c.partial_hard} carrying a hard code)" if c.partial_hard else ""
    return INFO, (
        f"{c.marked} marked; {c.partial_signal} with a partial-run gate signal{hard}; "
        f"{c.region_signal} with a region-accept run gate signal — report-only: these verdicts are"
        " NOT a full run's (marked = the doc-level verdict was written by a partial run, OI-643);"
        f" records in documents.meta and the audit log ({_PARTIAL_AUDIT_ACTION} /"
        f" {_REGION_AUDIT_ACTION}); a full `km reextract --doc` clears the partial ones{retired}"
    )


def partial_run_line(conn: Any) -> tuple[str, str]:
    try:
        with _bounded_read(conn):
            counts = read_partial_run_counts(conn)
    except Exception as exc:  # noqa: BLE001 — status must never crash
        _recover(conn)
        return WARN, f"query FAILED: {_first_line(exc)}"
    return partial_run_detail(counts)


def _link_rows(conn: Any, *, census: bool = False) -> list[tuple[str, str, str]]:
    """Link work left by ingestion, across sessions. Never start a model or probe an endpoint. ``census``: the OPEN pairs
    of each cell as they stand now, a read of every stored pair of the store: only where it was asked for (D-3706)."""
    try:
        from km.common.config import effective_config, load_config
        from km.common.db import current_plane
        from km.graph.conflicts.plane import levers_of

        toml = load_config().toml
        if current_plane() != "corpus" or not levers_of(toml).enabled:
            return []
        from km.graph.link import reask
        from km.graph.link.open_pairs import summary

        with _bounded_read(conn):
            view = effective_config(conn, toml)
            counts = summary(conn, view) if census else {}
            wrong, said = reask.status(conn, view)
            asked = reask.cells_asked(conn, view) if census else set()
        more = "" if census else "; the open pairs as they stand now: km status --open-pairs"
        return [
            (WARN if wrong else OK, "link asked again", said + more),
            *(
                (
                    OK if not n else WARN if cell in asked else INFO,
                    f"link OPEN {cell}",
                    (f"{n} {'pair' if n == 1 else 'pairs'}; oldest {age}s" if n else "0 pairs")
                    + ("" if not n or cell in asked else "; not asked again by an ingest")
                    + (f"; {aside} set aside by the short question, not open" if aside else ""),
                )
                for cell, (n, age, aside) in counts.items()
            ),
        ]
    except Exception as exc:  # noqa: BLE001 — never print SQL or evidence in a status row
        _recover(conn)
        return [
            (
                WARN,
                "link OPEN" if census else "link asked again",
                f"query FAILED: {type(exc).__name__}",
            )
        ]


def status_rows(conn: Any, *, open_pairs: bool = False) -> list[tuple[str, str, str]]:
    """``[(status, label, detail)]`` in rendering order, for `km status`'s Pipeline block. Never
    raises; each row swallowed its own failure."""
    p_status, p_detail = partial_run_line(conn)
    s_status, s_detail = session_metrics_line(conn)
    return [
        (p_status, PARTIAL_LABEL, p_detail),
        (s_status, SESSION_LABEL, s_detail),
        *_link_rows(conn, census=open_pairs),
    ]
