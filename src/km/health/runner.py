"""E7 / OI-238 — the runner: execute every check, persist one snapshot, reconcile alerts.

**The r5 contract, in code:** detect, record, notify — act never. The only writes this module
performs are the three audit actions in :mod:`km.health.store`. Nothing here quarantines a
document, darkens a gate, restarts a worker or touches a plane; the remedies are DOCUMENTED in
:mod:`km.health.levers` and executed by a human in a terminal.

**Two connections, deliberately.** Checks run on a read connection under
``SET LOCAL statement_timeout``; the snapshot and alert rows are written in a separate
transaction that COMMITS. Mixing them would either hold a write transaction open for the whole
(sampling, projection-rebuilding) check pass, or lose the snapshot when a check's timeout
aborted the transaction.
"""

from __future__ import annotations

import datetime as _dt
import time
from typing import Any

from km.common.config import Config
from km.health import registry, store
from km.health.config import load_thresholds
from km.health.context import HealthContext
from km.health.outlier import check_ingest_outlier
from km.health.types import UNKNOWN, CheckResult, HealthSnapshot, OutlierFinding

__all__ = ["persist", "run_checks", "run_health"]


def _unknown_for(producer: registry.Producer, exc: BaseException) -> list[CheckResult]:
    """A producer that raised still reports — as UNKNOWN, with the exception as evidence.

    Never OK, and never absent: an omitted check is a surface lying by silence, which is the
    failure mode the whole degradation epic exists to remove.
    """
    reason = f"{type(exc).__name__}: {str(exc).splitlines()[0]}"[:300]
    return [
        CheckResult(
            check_id=check_id,
            plane=producer.plane,
            status=UNKNOWN,
            measured={"error": reason},
            evidence=f"km.health producer {producer.name!r} RAISED — the check did not run",
            detail=f"check did not run: {reason}",
        )
        for check_id in producer.check_ids
    ]


def run_checks(ctx: HealthContext) -> tuple[list[CheckResult], list[OutlierFinding], list[str]]:
    """Execute every registered producer plus the outlier detector. Read-only.

    Each producer runs inside its own SAVEPOINT. That is not decoration: a statement timeout
    leaves the transaction ABORTED, and without the savepoint every later check would fail with
    "current transaction is aborted" — one slow query silently taking the whole run down with
    it (`km status` learned this the hard way; see its ``_abort_recover``). A savepoint rather
    than a bare ``rollback()`` because this connection may belong to an enclosing transaction
    the runner does not own.
    """
    results: list[CheckResult] = []
    for producer in registry.PRODUCERS:
        try:
            with ctx.conn.begin_nested():
                results.extend(producer.fn(ctx))
        except Exception as exc:  # noqa: BLE001 — a failed check is a REPORTED state
            results.extend(_unknown_for(producer, exc))

    try:
        with ctx.conn.begin_nested():
            outlier_result, findings, scored = check_ingest_outlier(ctx)
    except Exception as exc:  # noqa: BLE001
        outlier_result = CheckResult(
            check_id=registry.OUTLIER_CHECK_ID,
            plane="pipeline",
            status=UNKNOWN,
            measured={"error": f"{type(exc).__name__}: {str(exc).splitlines()[0]}"[:300]},
            evidence="km.health.outlier RAISED — the detector did not run",
            detail="outlier detector did not run",
        )
        findings, scored = [], []
    results.append(outlier_result)
    return results, findings, scored


def _carried(results: list[CheckResult]) -> dict[str, Any]:
    """The figures the NEXT run diffs against. Read off this run's own measurements, so a
    check and the drift it feeds can never disagree about what the number was."""
    by_id = {r.check_id: r for r in results}
    carried: dict[str, Any] = {}
    advisory = by_id.get("advisory.rate_drift")
    if advisory is not None and "share" in advisory.measured:
        carried["advisory_share"] = advisory.measured["share"]
    # OI-117 (b) / F7: the WATCHED share rides its own key, so a snapshot written by the
    # total-share code is never diffed against a fail-safe share.
    if advisory is not None and "fail_safe_share" in advisory.measured:
        carried["advisory_fail_safe_share"] = advisory.measured["fail_safe_share"]
        carried["advisory_seen_once_share"] = advisory.measured.get("seen_once_share")
    quarantine = by_id.get("quarantine.census")
    if quarantine is not None and "docs" in quarantine.measured:
        carried["quarantined_docs"] = quarantine.measured["docs"]
        carried["quarantined_regions"] = quarantine.measured.get("regions_total", 0)
        # OI-720: the live-scoped figure rides its OWN key, so a snapshot written before the
        # census excluded rejected documents is never diffed against a live figure.
        if quarantine.measured.get("census_scope") == "live_documents":
            carried["quarantined_regions_live"] = quarantine.measured.get("regions_total", 0)
    # L2 / A6 (OI-170): the census figures the NEXT run diffs against. Carried rather than
    # re-queried for the same reason the two above are: a check and the drift it feeds must
    # never disagree about what the number was.
    coverage = by_id.get("resolution.bind_guard_coverage")
    if coverage is not None and "post_epoch_binds" in coverage.measured:
        carried["false_merge_census_binds"] = coverage.measured["post_epoch_binds"]
        carried["false_merge_census_version"] = coverage.measured.get("census_version")
    residual = by_id.get("resolution.guard_residual")
    if residual is not None and "hits" in residual.measured:
        carried["false_merge_census_residual"] = residual.measured["hits"]
        # R-130-14: the WARN's input rides beside the (unchanged) total; None on a payload that
        # predates the outside-the-repair-rule split.
        carried["false_merge_census_residual_within_rule"] = residual.measured.get(
            "within_rule_hits"
        )
        carried["false_merge_census_collisions"] = (
            residual.measured.get("form_collisions") or {}
        ).get("hits")
    return carried


def run_health(
    read_conn: Any,
    cfg: Config,
    *,
    now: _dt.datetime | None = None,
) -> tuple[HealthSnapshot, list[OutlierFinding], list[str]]:
    """Run the whole suite READ-ONLY and return the snapshot (unpersisted).

    Separating this from :func:`persist` is what lets a caller run the checks against a
    connection it controls — and what keeps ``GET /api/health`` and the `km status` block
    structurally unable to execute them (design §5 delta 3).
    """
    started = time.monotonic()
    ctx = HealthContext(
        conn=read_conn,
        cfg=cfg,
        thresholds=load_thresholds(cfg.toml),
        now=now or _dt.datetime.now(_dt.UTC),
        previous=(store.newest_snapshot(read_conn) or {}).get("payload"),
    )
    results, findings, scored = run_checks(ctx)
    snapshot = HealthSnapshot(
        generated_at=ctx.now,
        checks=results,
        outliers=findings,
        baselines=(
            next(
                (
                    r.measured.get("baselines", {})
                    for r in results
                    if r.check_id == "ingest.outlier"
                ),
                {},
            )
        ),
        carried=_carried(results),
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return snapshot, findings, scored


def persist(
    write_conn: Any,
    snapshot: HealthSnapshot,
    findings: list[OutlierFinding],
    scored_doc_ids: list[str],
) -> dict[str, Any]:
    """Write EXACTLY ONE ``health.snapshot`` row, then the alert/clear rows the run implies."""
    snapshot_id = store.write_snapshot(write_conn, snapshot)
    actions = store.reconcile_alerts(
        write_conn, snapshot.checks, findings, scored_doc_ids=scored_doc_ids
    )
    return {
        "snapshot_id": snapshot_id,
        "alerts_written": [a for a in actions if a["action"] == "alert"],
        "clears_written": [a for a in actions if a["action"] == "clear"],
    }
