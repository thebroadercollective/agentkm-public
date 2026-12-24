"""FR-A3 weekly-report generator (Wave 6a Task B3; M21, NFR-7).

Rolls up the four FR-A3 items — docs processed, gate pass rates (``strata_gates``), queue
depths (``jobs`` + ``review_items``), and the tension-precision sample (via
``precision.measure_burnin`` — the SAME formula ``/admin/burnin`` uses) — and writes ONE
immutable, versioned ``km.reports`` row (``generator_version`` from ``[reports]``). The row
is a pure projection: the read UI renders ``payload`` without recomputation.

The ``km-report.timer`` / the ``km report weekly`` CLI / ``POST /admin/reports/weekly/generate``
all call ``write_weekly_report`` (km-scheduler was deleted per OI-51, 2026-08-16). The write happens on the
CALLER'S connection so a manual trigger can commit the row + its audit row in ONE txn
(invariant 6).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from km.common.config import cfg_value
from km.reports.precision import measure_burnin


def build_weekly_payload(conn, cfg: dict, period_start: datetime, period_end: datetime) -> dict:
    """Compute the four FR-A3 roll-ups over ``[period_start, period_end)``.

    Queue depths + gate pass rates are point-in-time (current) snapshots; docs-processed is
    windowed to the period. ``cfg`` is the effective config (M18)."""
    # 1. Docs processed in the period, by status.
    doc_rows = conn.execute(
        text(
            "SELECT status, count(*) AS n FROM km.documents"
            " WHERE ingested_at >= :ps AND ingested_at < :pe"
            " GROUP BY status"
        ),
        {"ps": period_start, "pe": period_end},
    ).all()
    by_status = {status: int(n) for status, n in doc_rows}
    docs_processed = {"total": sum(by_status.values()), "by_status": by_status}

    # 2. Gate pass rates over the strata (Design §11 standing gates; strata_gates).
    strata = (
        conn.execute(
            text(
                "SELECT source_type, language, stage, metric, measured, threshold, passing,"
                "       marginal, trust"
                " FROM km.strata_gates"
                " ORDER BY stage, metric, source_type, language"
            )
        )
        .mappings()
        .all()
    )
    passing = sum(1 for r in strata if r["passing"])
    # OI-182 (D-IMPL-240 A3): `passing` is what the measurement said; `lit` is what the claim
    # plane treats as evidence. A row inside the 0.01 margin passes and is NOT lit. Reporting
    # only the pass rate would make the weekly report the one surface that still calls a
    # hairline cell healthy. `by_trust` (OI-192 / A4) says WHAT INSTRUMENT produced the rows.
    marginal = sum(1 for r in strata if r["marginal"])
    lit = sum(1 for r in strata if r["passing"] and not r["marginal"])
    by_trust: dict[str, int] = {}
    for r in strata:
        by_trust[str(r["trust"])] = by_trust.get(str(r["trust"]), 0) + 1
    total = len(strata)
    gate_pass_rates = {
        "total": total,
        "passing": passing,
        "marginal": marginal,
        "lit": lit,
        "by_trust": by_trust,
        "pass_rate": (passing / total) if total else None,
        "lit_rate": (lit / total) if total else None,
        "strata": [
            {
                "source_type": r["source_type"],
                "language": r["language"],
                "stage": r["stage"],
                "metric": r["metric"],
                "measured": float(r["measured"]) if r["measured"] is not None else None,
                "threshold": float(r["threshold"]) if r["threshold"] is not None else None,
                "passing": bool(r["passing"]),
                "marginal": bool(r["marginal"]),
                "trust": str(r["trust"]),
            }
            for r in strata
        ],
    }

    # 3. Queue depths — current jobs + review-items by status.
    job_rows = conn.execute(text("SELECT status, count(*) AS n FROM km.jobs GROUP BY status")).all()
    review_rows = conn.execute(
        text("SELECT status, count(*) AS n FROM km.review_items GROUP BY status")
    ).all()
    queue_depths = {
        "jobs": {status: int(n) for status, n in job_rows},
        "review_items": {status: int(n) for status, n in review_rows},
    }

    # 4. Tension-precision sample — the addendum-#7 figure (single implementation).
    tension_precision = measure_burnin(conn, cfg).as_dict()

    # 5. Part A saturation observability (Task 8): the citation_fail_rate stratum rollup (Trap 3,
    # latest-run scoped + clean-anchor cross-check) and saturation health (OI-29). PROVISIONAL
    # thresholds — re-derived on clean canon (never on the dirty-canon DB). Best-effort: never
    # let a missing 0012 table (a DB the migration has not reached) fail the whole report.
    from km.claims.extract import _ext_cfg
    from km.evalx.saturation import citation_fail_rate_rollup, saturation_health

    ext = _ext_cfg(cfg)
    try:
        rollup = citation_fail_rate_rollup(conn, ext)
        health = saturation_health(conn, ext)
        saturation = {
            "citation_fail_rollup": [
                {
                    "source_type": r.source_type,
                    "language": r.language,
                    "mean_cfr": r.mean_cfr,
                    "n_passes": r.n_passes,
                    "n_docs": r.n_docs,
                    "is_anchor": r.is_anchor,
                    "flagged": r.flagged,
                    "flag_reason": r.flag_reason,
                }
                for r in rollup
            ],
            "flagged_strata": sum(1 for r in rollup if r.flagged),
            "saturation_health": {
                "n_docs": health.n_docs,
                "n_unsaturated": health.n_unsaturated,
                "n_invalid_storm": health.n_invalid_storm,  # F5: truncation-storm docs surfaced
                "unsaturated_frac": health.unsaturated_frac,
                "passing": health.gate.passing,
                "threshold": health.gate.threshold,
            },
            # F4: the uniform-depression cross-check is OFF until anchor_expected is measured on
            # clean canon (never derive it on dirty canon). Surface the OFF-state, not silently.
            "uniform_check_active": float(ext.get("citation_rollup_anchor_expected", 0.0) or 0.0)
            > 0.0,
            "thresholds_provisional": True,  # re-derived on clean canon (plan §10)
        }
    except Exception as exc:  # noqa: BLE001 — observability must not break the weekly report
        saturation = {"error": str(exc).splitlines()[0], "thresholds_provisional": True}

    return {
        "docs_processed": docs_processed,
        "gate_pass_rates": gate_pass_rates,
        "queue_depths": queue_depths,
        "tension_precision": tension_precision,
        "saturation": saturation,
    }


def write_weekly_report(
    conn,
    cfg: dict,
    *,
    generated_by: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Build + INSERT one versioned ``km.reports`` row on ``conn``; return the written row.

    ``generated_by`` is the actor for a manual trigger (NULL = scheduled)."""
    now = now or datetime.now(UTC)
    period_days = int(cfg_value(cfg, "reports.weekly_period_days"))
    generator_version = str(cfg_value(cfg, "reports.generator_version"))
    period_end = now
    period_start = now - timedelta(days=period_days)

    payload = build_weekly_payload(conn, cfg, period_start, period_end)
    row = (
        conn.execute(
            text(
                "INSERT INTO km.reports"
                " (report_type, period_start, period_end, payload, generator_version, generated_by)"
                " VALUES ('weekly', :ps, :pe, CAST(:payload AS jsonb), :gv, :by)"
                " RETURNING report_id, created_at"
            ),
            {
                "ps": period_start,
                "pe": period_end,
                "payload": json.dumps(payload),
                "gv": generator_version,
                "by": generated_by,
            },
        )
        .mappings()
        .one()
    )
    return {
        "report_id": str(row["report_id"]),
        "report_type": "weekly",
        "period_start": period_start.isoformat(),
        "period_end": period_end.isoformat(),
        "generator_version": generator_version,
        "generated_by": generated_by,
        "created_at": row["created_at"].isoformat(),
        "payload": payload,
    }
