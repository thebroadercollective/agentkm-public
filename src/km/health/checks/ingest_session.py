"""OI-743 / OI-677 (session 142, lane psp-nv2; handoff H01) — the `km health` half of the ingest-session readers.

`km status` has rendered both since the D-PRE step (``km.cli.ingest_session_status``); the persisted
``health.snapshot`` did not, so a snapshot-rendering surface showed neither (the OI-29 silent-degradation class).
These two checks read the SAME readers and formatters — one reader, one detail text — and add no query of their own:

* ``ingest.session_metrics`` (OI-743): OI-605's writers never fail a stage; a failed telemetry write leaves ONE
  ``metrics_write_failed`` row. WARN exactly when the open (else newest) session carries one — open or closed —
  and OK otherwise, including "no session ever" (``km status`` says INFO there; a health status has no INFO, and
  nothing is wrong). Never FAIL: telemetry loss is not a store fault (H01 1.).
* ``extract.partial_run_verdicts`` (OI-677): documents whose extract verdict is a PARTIAL run's (the OI-643 mark,
  the partial-run gate map, the region-accept run map), live documents only, the retired ones named apart (OI-720).
  REPORT-ONLY: OK with the counts whatever they are (H01 2.).

Each is its own producer, so a failed read UNKNOWNs only its own id (the runner's savepoint + ``_unknown_for``).
A new check id moves the W8-5 §F scorer's HV vector: both are pre-registered by the W9-SP-1 revision (amendment
PD-12, class w9-storep, scripts/w8-5/AMENDMENTS-score_f_w8.txt).
"""

from __future__ import annotations

from km.cli import ingest_session_status as iss
from km.cli.ingest_session_status import read_partial_run_counts, read_session_write_health
from km.common.degradations import census_scope
from km.health.context import HealthContext
from km.health.types import OK, WARN, CheckResult

__all__ = [
    "CHECK_IDS",
    "PLANE",
    "check_partial_run_verdicts",
    "check_session_metrics",
    "read_partial_run_counts",
    "read_session_write_health",
]

PLANE = "pipeline"
CHECK_IDS: tuple[str, ...] = ("ingest.session_metrics", "extract.partial_run_verdicts")

_SESSION_EVIDENCE = (
    "km.ingest_session_metrics metrics_write_failed rows of the open (else newest) session"
    " (km.cli.ingest_session_status.read_session_write_health — the `km status` reader)"
)
_PARTIAL_EVIDENCE = (
    "km.documents.meta extract_partial_overwrite / extract_gate_partial / extract_gate_region_accept"
    " (km.cli.ingest_session_status.read_partial_run_counts — the `km status` reader)"
)


def check_session_metrics(ctx: HealthContext) -> list[CheckResult]:
    ctx.bound()
    h = read_session_write_health(ctx.conn)
    line_status, detail = iss.session_metrics_detail(h)
    status = WARN if line_status == iss.WARN else OK
    if h is None:
        measured: dict[str, object] = {"session_id": None}
    else:
        measured = {
            "session_id": h.session_id,
            "open": h.is_open,
            "metrics_write_failed": h.failed,
            "failed_docs": h.failed_docs,
            "failed_by_stage": dict(h.failed_by_stage),
            "docs_recorded": h.docs_recorded,
        }
    return [
        CheckResult(
            check_id="ingest.session_metrics",
            plane=PLANE,
            status=status,
            measured=measured,
            evidence=_SESSION_EVIDENCE,
            detail=detail,
        )
    ]


def check_partial_run_verdicts(ctx: HealthContext) -> list[CheckResult]:
    ctx.bound()
    c = read_partial_run_counts(ctx.conn)
    _line_status, detail = iss.partial_run_detail(c)
    return [
        CheckResult(
            check_id="extract.partial_run_verdicts",
            plane=PLANE,
            status=OK,  # REPORT-ONLY (H01 2.): a reading never moves the status
            measured={
                "marked": c.marked,
                "partial_signal": c.partial_signal,
                "partial_hard": c.partial_hard,
                "region_signal": c.region_signal,
                "retired_excluded": c.retired,
                census_scope.SCOPE_KEY: census_scope.SCOPE_LIVE,
            },
            evidence=_PARTIAL_EVIDENCE,
            detail=detail,
        )
    ]
