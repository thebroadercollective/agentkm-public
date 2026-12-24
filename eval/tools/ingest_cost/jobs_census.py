"""Census B — per-document, per-stage cost from a BRACKETED read of live ``km.jobs``.

The frozen scorecard (census A) is an aggregate; the charter asks lane P for "per-document,
per-stage wall time + queue wait + attempts", which only the table itself can give. Live ``km``
has moved on since E-final (sessions 79–92 wrote to it), so this census is a **bracketed
reconstruction of the E-final window**, never a frozen artefact — and it carries a
RECONCILIATION pin against the drain-end row so a silent delta becomes a finding.

Four data semantics decide whether the numbers mean anything, and all four were wrong or absent
in the lane plan's first draft:

1. **``attempts`` increments AT CLAIM** (``km.orchestrator.core`` ``_CLAIM_SQL``), so a
   never-retried done job has ``attempts = 1`` and a retried one ``> 1``. ``attempts = 0``
   selects nothing. ⚠ The gateway ledger's own ``attempt`` field is 0-BASED; the two conventions
   differ and both are carried by this package's fixture.
2. **E-final was not retry-free.** Its run log records attempt-2/3 jobs and four ``requeue_stale``
   firings, and audit row ``id 55422`` (``e-final.requeue_failed``) re-queued twelve job ids with
   ``attempts 0, run_after now`` ON THE SAME ROWS. Those twelve re-claimed to ``attempts = 1`` and
   LOOK first-run, their duration spans the failure and the re-queue, and their
   ``started_at - run_after`` is NEGATIVE. They are excluded BY ID and reported as their own
   bucket.
3. **``status = 'done'`` must be stated explicitly**: migration 0015 gives terminally FAILED jobs
   a ``finished_at`` too, so "has a finish time" is not "succeeded".
4. **There is no enqueue column.** ``run_after`` is ``DEFAULT now()`` at insert but is MOVED by
   the ``_FAIL_SQL`` backoff (``requeue_stale`` does not move it). So the queue proxy is
   ``started_at - run_after`` restricted to ``attempts = 1`` rows outside the exclusion, and it is
   named ``queue_wait_proxy_ms`` in the output so no reader mistakes it for a measured queue wait.

Bracketing: the E-final reset restarted the sequence, so ``min(job_id) = 1`` and the window is
``job_id <= J_end``. ``km.jobs`` has NO index on ``started_at``/``finished_at`` (pkey,
``jobs_pick_idx`` partial-on-queued, ``jobs_running_idx``, the dedupe index and the regen-target
index are all of them), so ``J_end`` is found by BINARY SEARCH on the pkey over ``run_after`` —
about twenty single-row reads instead of a 378k-row sequential scan.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

#: Every statement this module issues, keyed by the name it is frozen under in the run root's
#: `sql/` directory. They are module constants so a test can assert they are SELECT-only.
SQL_BRACKET_PROBE = """
SELECT job_id, run_after, stage, status
  FROM km.jobs
 WHERE job_id = :job_id
"""

SQL_MIN_MAX_JOB_ID = """
SELECT min(job_id) AS min_id, max(job_id) AS max_id FROM km.jobs
"""

SQL_REQUEUE_AUDIT = """
SELECT id, ts, action, ref
  FROM km.audit_log
 WHERE id = :audit_id
"""

# NOTE: there is deliberately NO by-`ts` audit bracket here. `km.audit_log` carries no `ts`
# index, so a `WHERE ts BETWEEN` min/max would be an unbounded scan of a wide jsonb table — the
# OI-201 shape. The audit window is the JOB window reused, PINNED by one pkey point read
# (`cli.SQL_AUDIT_WINDOW_EDGE`), and census D joins by timestamp rather than trusting it.

#: B1 — one row per stage. The CHARGED count `attempts - outage_requeues = 1` is first-run (see the
#: module docstring; plan OUTAGE Row 2, migration 0054): a job re-queued FREE through an outage was
#: not retried. The queue proxies keep `attempts = 1` — the TRUE first claim — because a free
#: re-queue moves run_after, so only a never-re-queued row has an honest started_at - run_after.
SQL_B1 = """
SELECT stage,
       count(*)                                             AS n_rows,
       count(*) FILTER (WHERE attempts - outage_requeues = 1) AS attempts_eq1,
       count(*) FILTER (WHERE attempts - outage_requeues > 1) AS attempts_gt1,
       round(avg(EXTRACT(epoch FROM (finished_at - started_at)) * 1000))              AS dur_avg_ms,
       round(percentile_cont(0.5) WITHIN GROUP (
             ORDER BY EXTRACT(epoch FROM (finished_at - started_at)) * 1000))         AS dur_p50_ms,
       round(percentile_cont(0.9) WITHIN GROUP (
             ORDER BY EXTRACT(epoch FROM (finished_at - started_at)) * 1000))         AS dur_p90_ms,
       round(percentile_cont(0.99) WITHIN GROUP (
             ORDER BY EXTRACT(epoch FROM (finished_at - started_at)) * 1000))         AS dur_p99_ms,
       round(max(EXTRACT(epoch FROM (finished_at - started_at)) * 1000))              AS dur_max_ms,
       round(avg(EXTRACT(epoch FROM (started_at - run_after)) * 1000)
             FILTER (WHERE attempts = 1))                                             AS queue_avg_ms,
       round(percentile_cont(0.9) WITHIN GROUP (
             ORDER BY EXTRACT(epoch FROM (started_at - run_after)) * 1000)
             FILTER (WHERE attempts = 1))                                             AS queue_p90_ms,
       round(min(EXTRACT(epoch FROM (started_at - run_after)) * 1000)
             FILTER (WHERE attempts = 1))                                             AS queue_min_ms,
       round(max(EXTRACT(epoch FROM (started_at - run_after)) * 1000)
             FILTER (WHERE attempts = 1))                                             AS queue_max_ms,
       round(sum(EXTRACT(epoch FROM (finished_at - started_at)) * 1000))              AS dur_sum_ms,
       round(sum(EXTRACT(epoch FROM (started_at - run_after)) * 1000)
             FILTER (WHERE attempts = 1))                                             AS queue_sum_ms,
       min(started_at)                                                                AS first_start,
       max(finished_at)                                                               AS last_finish
  FROM km.jobs
 WHERE job_id <= :j_end
   AND status = 'done'
   AND started_at IS NOT NULL AND finished_at IS NOT NULL
   AND NOT (job_id = ANY(:excluded_ids))
 GROUP BY stage
 ORDER BY stage
"""

#: B1b — the excluded twelve, as their own bucket. Never averaged into anything.
SQL_B1_EXCLUDED = """
SELECT job_id, stage, status, attempts,
       round(EXTRACT(epoch FROM (finished_at - started_at)) * 1000) AS dur_ms,
       round(EXTRACT(epoch FROM (started_at - run_after)) * 1000)   AS queue_proxy_ms
  FROM km.jobs
 WHERE job_id = ANY(:excluded_ids)
 ORDER BY job_id
"""

#: B2 — per (doc_id, stage), aggregated IN SQL. `regen_pages` carries a NULL doc_id (the 0001
#: COALESCE dedupe / 0017 entity-or-topic keying), so it is absent here BY CONSTRUCTION.
SQL_B2 = """
SELECT j.doc_id,
       d.sha256,
       d.source_type::text AS source_type,
       j.stage,
       count(*)                                                          AS n_jobs,
       round(sum(EXTRACT(epoch FROM (j.finished_at - j.started_at)) * 1000)) AS dur_ms,
       round(sum(EXTRACT(epoch FROM (j.started_at - j.run_after)) * 1000)
             FILTER (WHERE j.attempts = 1))                              AS queue_proxy_ms,
       max(j.attempts)                                                   AS max_attempts
  FROM km.jobs j
  JOIN km.documents d ON d.doc_id = j.doc_id
 WHERE j.job_id <= :j_end
   AND j.status = 'done'
   AND j.started_at IS NOT NULL AND j.finished_at IS NOT NULL
   AND NOT (j.job_id = ANY(:excluded_ids))
 GROUP BY j.doc_id, d.sha256, d.source_type, j.stage
"""

#: The reconciliation pin: per-stage done counts inside the bracket, to be compared with the
#: drain-end row of the run log. A MISMATCH IS A FINDING, not a silent delta.
SQL_RECONCILE = """
SELECT stage, count(*) AS n_done
  FROM km.jobs
 WHERE job_id <= :j_end AND status = 'done'
 GROUP BY stage
 ORDER BY stage
"""

ALL_SQL = {
    "b_bracket_probe": SQL_BRACKET_PROBE,
    "b_min_max_job_id": SQL_MIN_MAX_JOB_ID,
    "b_requeue_audit": SQL_REQUEUE_AUDIT,
    "b1_per_stage": SQL_B1,
    "b1_excluded_bucket": SQL_B1_EXCLUDED,
    "b2_per_document": SQL_B2,
    "b_reconcile": SQL_RECONCILE,
}

#: A write verb appearing in any of the statements above is a defect, not a feature. Pinned by
#: `tests/unit/ingest_cost/test_jobs_census.py::test_every_statement_is_select_only`.
WRITE_VERBS = (
    "insert",
    "update",
    "delete",
    "truncate",
    "drop",
    "alter",
    "create",
    "grant",
    "revoke",
    "copy",
)

#: The OI-201 guards every census transaction sets. Not optional, and asserted by test.
#: ``TIME ZONE 'UTC'`` joins them so ``bisect_j_end``'s lexical ``run_after`` comparison is
#: unconditional rather than true-only-while-the-session-renders-+00:00.
GUARDS = (
    "SET LOCAL statement_timeout = '120s'",
    "SET LOCAL work_mem = '32MB'",
    "SET LOCAL TIME ZONE 'UTC'",
)


def statement_is_select_only(sql: str) -> bool:
    """True when ``sql`` contains no write verb as a WORD (so ``created_at`` does not trip)."""
    body = re.sub(r"--[^\n]*", " ", sql).lower()
    return not any(re.search(rf"\b{verb}\b", body) for verb in WRITE_VERBS)


@dataclass
class Bracket:
    """The E-final job-id window and everything excluded from it."""

    j_end: int
    min_job_id: int
    probes: list[dict[str, Any]] = field(default_factory=list)
    excluded_job_ids: list[int] = field(default_factory=list)
    marker_doc_id: str | None = None


def bisect_j_end(probe, *, lo: int, hi: int, until_iso: str) -> tuple[int, list[dict[str, Any]]]:
    """Largest ``job_id`` whose ``run_after`` is < ``until_iso``, by pkey binary search.

    ``probe(job_id)`` returns the row dict (or None for a hole in the sequence). Roughly
    ``log2(hi - lo)`` single-row reads — about twenty on a 380k-row table — instead of a
    sequential scan of a column that carries no index.

    ``run_after`` is INSERT time for a job that never took the ``_FAIL_SQL`` backoff path, which
    is what makes it usable as a bracketing key at all; the handful of rows whose ``run_after``
    was moved sit inside the window either way, so the bound stays conservative.
    """
    trace: list[dict[str, Any]] = []
    best = lo

    def nearest(mid: int, low: int, high: int) -> tuple[int, dict[str, Any]] | None:
        """The nearest EXISTING row to ``mid`` inside ``[low, high]``, searched outward.

        ``km.jobs.job_id`` is a dense bigserial, so this is a formality on the live table — but a
        deleted row must not strand the search, and stranding is exactly what a downward-only walk
        does when the hole sits at the bottom of the window.
        """
        for offset in range(0, (high - low) + 1):
            for candidate in {mid + offset, mid - offset}:
                if low <= candidate <= high:
                    found = probe(candidate)
                    if found is not None:
                        return candidate, found
        return None

    while lo <= hi:
        mid = (lo + hi) // 2
        hit = nearest(mid, lo, hi)
        if hit is None:
            break  # no rows anywhere in the remaining window
        at, row = hit
        step: dict[str, Any] = {"job_id": at, "found": True}
        if at != mid:
            step["probed_from"] = mid
        step["run_after"] = str(row.get("run_after"))
        step["before_until"] = step["run_after"] < until_iso
        trace.append(step)
        if step["before_until"]:
            best = at
            lo = at + 1
        else:
            hi = at - 1
    return best, trace


def reconcile(
    measured: dict[str, int], expected: dict[str, int], *, tolerated: dict[str, int] | None = None
) -> dict[str, Any]:
    """Compare per-stage done counts with the drain-end row. A mismatch is a FINDING.

    ``tolerated`` carries the differences the lane can explain up front — the marker document's
    jobs, which drained inside the bracket by construction. Anything else lands in ``findings``.
    """
    tolerated = tolerated or {}
    findings = []
    rows = []
    # Only the stages the drain-end row NAMES are reconciled; the rest are listed, because the
    # run log's closing line does not enumerate every stage and a missing expectation is not a
    # mismatch.
    for stage in sorted(expected):
        got, want = measured.get(stage, 0), expected.get(stage, 0)
        allowed = tolerated.get(stage, 0)
        delta = got - want
        ok = delta == allowed
        rows.append(
            {
                "stage": stage,
                "measured": got,
                "expected": want,
                "delta": delta,
                "explained_by": allowed,
                "reconciled": ok,
            }
        )
        if not ok:
            findings.append(
                f"{stage}: measured {got} vs drain-end {want} (delta {delta}, "
                f"explained {allowed}) — UNRECONCILED"
            )
    return {
        "rows": rows,
        "reconciled": not findings,
        "findings": findings,
        "stages_not_in_drain_end_row": sorted(set(measured) - set(expected)),
    }


def per_document_table(b2_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pivot B2's ``(doc_id, stage)`` rows into one row per document with a column per stage."""
    docs: dict[str, dict[str, Any]] = {}
    for r in b2_rows:
        doc = docs.setdefault(
            str(r["doc_id"]),
            {
                "doc_id": str(r["doc_id"]),
                "sha256": r.get("sha256"),
                "source_type": r.get("source_type"),
                "stages": {},
                "total_dur_ms": 0,
                "total_queue_proxy_ms": 0,
                "max_attempts": 0,
            },
        )
        dur = int(r["dur_ms"] or 0)
        queue = int(r["queue_proxy_ms"] or 0)
        doc["stages"][str(r["stage"])] = {
            "n_jobs": int(r["n_jobs"]),
            "dur_ms": dur,
            "queue_proxy_ms": queue,
        }
        doc["total_dur_ms"] += dur
        doc["total_queue_proxy_ms"] += queue
        doc["max_attempts"] = max(doc["max_attempts"], int(r.get("max_attempts") or 0))
    return sorted(docs.values(), key=lambda d: -d["total_dur_ms"])


#: The CPU-bound stages OI-46 (merged into OI-393) proposes to re-split, with their shipped pool
#: counts from `km.toml [orchestrator.pools]`. The pool count is READ here, never written.
CPU_BOUND_POOLS = {"parse": 2, "normalize": 2, "chunk": 2, "identify": 1, "langdetect": 1}


def summarise(
    b1_rows: list[dict[str, Any]],
    docs: list[dict[str, Any]],
    *,
    drain_wall_ms: int,
) -> dict[str, Any]:
    """The reading: the cost distribution, and the CPU-bound stages' OCCUPANCY (not their queues).

    ⚠ A **sum of per-job queue waits is not a share of wall clock** — 656 jobs each waiting an
    hour sum to 656 hours inside a 30-hour drain. The first draft of this function divided that
    sum by the drain wall and produced 324 %, which is the tell. So the queue sum is reported as
    a DESCRIPTIVE total (it says "jobs sat queued", which is true and uninteresting on a pipeline
    whose stages are enqueued long before their turn), and the number that can bound a pool
    change is the stage's **occupancy**: its total service time divided by its pool count, as a
    share of the drain wall. That is an UPPER bound on the wall clock the stage can be holding —
    a pool change cannot remove more than the stage occupies — and it is still only a bound,
    because a stage that is not on the critical path can occupy time that costs the drain nothing.
    """
    per_stage = {str(r["stage"]): r for r in b1_rows}
    totals = sorted(d["total_dur_ms"] for d in docs)
    occupancy = {}
    for stage, pool in CPU_BOUND_POOLS.items():
        row = per_stage.get(stage)
        if row is None:
            continue
        service_ms = int(row["dur_sum_ms"] or 0)
        occupancy[stage] = {
            "pool": pool,
            "service_ms": service_ms,
            "occupancy_ms": service_ms // pool,
            "occupancy_share_of_drain": (
                round((service_ms / pool) / drain_wall_ms, 6) if drain_wall_ms else None
            ),
            "queue_sum_ms_descriptive": int(row["queue_sum_ms"] or 0),
        }
    ceiling = sum(v["occupancy_ms"] for v in occupancy.values())
    return {
        "n_documents": len(docs),
        "doc_total_dur_ms": {
            "min": totals[0] if totals else 0,
            "p50": totals[len(totals) // 2] if totals else 0,
            "p90": totals[int(len(totals) * 0.9)] if totals else 0,
            "max": totals[-1] if totals else 0,
            "sum": sum(totals),
        },
        "cpu_bound_occupancy": occupancy,
        "cpu_bound_occupancy_total_ms": ceiling,
        "cpu_bound_occupancy_share_of_drain": (
            round(ceiling / drain_wall_ms, 6) if drain_wall_ms else None
        ),
        "top_documents": [
            {k: d.get(k) for k in ("doc_id", "sha256", "source_type", "total_dur_ms")}
            for d in docs[:15]
        ],
    }
