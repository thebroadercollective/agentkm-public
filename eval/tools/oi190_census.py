"""OI-190 incremental-ingestion census tool (plan §3).

Emits a JSON census of production ``km`` for the steady-state test report:
document/chunk/claim/entity/tension counts, jobs histogram, review-queue counts,
and (post-mode) the batch-attributed breakdown for a submission window.

Read-only. Every query is index-backed or small-table, wrapped in a transaction
with ``statement_timeout`` per the OI-201 rule; no vector columns are touched.

Usage:
    python eval/tools/oi190_census.py pre  > census-pre.json
    python eval/tools/oi190_census.py post --start 2026-08-18T03:00:00Z \
        --end 2026-08-18T03:20:00Z > census-post.json

``--start``/``--end`` (post mode) bound the submission window: batch documents
are attributed by ``documents.ingested_at`` inside [start, end + slack), per the
plan's F6 timestamp-attribution rule (slack covers intake commits that land
moments after the last submit call returns).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys

import sqlalchemy as sa

CENSUS_SQL = {
    "documents": "SELECT count(*) FROM km.documents",
    "documents_active": ("SELECT count(*) FROM km.documents WHERE status IN ('active','degraded')"),
    "chunks": "SELECT count(*) FROM km.chunks",
    "claims": "SELECT count(*) FROM km.claims",
    "claims_live_nonadvisory": (
        "SELECT count(*) FROM km.claims WHERE superseded_by IS NULL AND NOT advisory"
    ),
    "claims_advisory": "SELECT count(*) FROM km.claims WHERE advisory",
    "entities": "SELECT count(*) FROM km.entities",
    "tensions": "SELECT count(*) FROM km.tensions",
    "tensions_needs_reeval": ("SELECT count(*) FROM km.tensions WHERE needs_reeval"),
    "review_items_open": ("SELECT count(*) FROM km.review_items WHERE status = 'open'"),
    "review_items_open_entity_merge": (
        "SELECT count(*) FROM km.review_items WHERE status = 'open' AND kind = 'entity_merge'"
    ),
    "jobs_nonterminal": (
        "SELECT count(*) FROM km.jobs "
        "WHERE status NOT IN ('done','failed','skipped_unchanged','cancelled')"
    ),
    "jobs_failed": "SELECT count(*) FROM km.jobs WHERE status = 'failed'",
}

JOBS_HISTOGRAM_SQL = (
    "SELECT stage::text, status::text, count(*) FROM km.jobs GROUP BY 1, 2 ORDER BY 1, 2"
)

REVIEW_KIND_SQL = (
    "SELECT kind::text, status, count(*) FROM km.review_items GROUP BY 1, 2 ORDER BY 1, 2"
)

# Batch attribution (post mode): documents whose ingest landed inside the
# submission window. ingested_at defaults to now() at the intake INSERT, so the
# window bounds it exactly; duplicates never INSERT a documents row and are
# checked separately via doc_links.
BATCH_DOCS_SQL = """
SELECT doc_id, sha256, filename, source_type::text, language, status::text
FROM km.documents
WHERE ingested_at >= :start AND ingested_at < :end
ORDER BY ingested_at
"""

# Doc-attributed stages (jobs.doc_id is a first-class column; contradict and
# regen_pages fan-out jobs are mostly doc-less and covered by BATCH_FANOUT_SQL).
BATCH_JOBS_SQL = """
SELECT j.stage, j.status, count(*),
       min(j.started_at) AS first_started, max(j.finished_at) AS last_finished
FROM km.jobs j
WHERE j.doc_id = ANY(CAST(:doc_ids AS uuid[]))
GROUP BY 1, 2 ORDER BY 1, 2
"""

# Fan-out view: every job created at/after the submission start. Valid because
# the pre-batch gate requires an idle queue (0 non-terminal jobs), so post-start
# job creation is batch-triggered up to timer noise (advisory_sweep etc. — kept
# visible in the stage breakdown rather than filtered, so the reader can judge).
BATCH_FANOUT_SQL = """
SELECT j.stage, j.status, count(*),
       min(j.run_after) AS first_run_after, max(j.finished_at) AS last_finished
FROM km.jobs j
WHERE j.job_id >= COALESCE((SELECT min(job_id) FROM km.jobs
                            WHERE run_after >= :start), 9223372036854775807)
GROUP BY 1, 2 ORDER BY 1, 2
"""

DUP_LINKS_SQL = """
SELECT d.sha256, count(*) AS self_dup_links
FROM km.doc_links l
JOIN km.documents d ON d.doc_id = l.parent_doc_id
WHERE l.link_kind = 'duplicate' AND l.parent_doc_id = l.child_doc_id
  AND d.sha256 = ANY(:shas)
GROUP BY 1
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["pre", "post"])
    ap.add_argument("--start", help="submission window start (ISO8601, post mode)")
    ap.add_argument("--end", help="submission window end (ISO8601, post mode)")
    ap.add_argument(
        "--slack-minutes",
        type=int,
        default=5,
        help="window slack after --end for intake commits (default 5)",
    )
    ap.add_argument(
        "--dup-shas",
        help="comma-separated sha256 list for the duplicate check (post mode)",
    )
    args = ap.parse_args()

    dsn = os.environ["KM_DATABASE_URL"]
    if "/km_test" in dsn or "/km_e2e" in dsn:
        print("refusing: OI-190 census runs against production km", file=sys.stderr)
        return 2
    engine = sa.create_engine(
        dsn.replace("postgresql://", "postgresql+psycopg://", 1) if "+psycopg" not in dsn else dsn
    )

    out: dict = {
        "mode": args.mode,
        "captured_at": dt.datetime.now(dt.UTC).isoformat(),
    }
    with engine.connect() as conn:
        conn.execute(sa.text("SET statement_timeout = '60s'"))
        conn.execute(sa.text("SET work_mem = '64MB'"))
        for key, sql in CENSUS_SQL.items():
            out[key] = conn.execute(sa.text(sql)).scalar_one()
        out["jobs_histogram"] = [
            {"stage": r[0], "status": r[1], "count": r[2]}
            for r in conn.execute(sa.text(JOBS_HISTOGRAM_SQL))
        ]
        out["review_items_by_kind_status"] = [
            {"kind": r[0], "status": r[1], "count": r[2]}
            for r in conn.execute(sa.text(REVIEW_KIND_SQL))
        ]

        if args.mode == "post":
            if not (args.start and args.end):
                print("post mode requires --start and --end", file=sys.stderr)
                return 2
            start = dt.datetime.fromisoformat(args.start.replace("Z", "+00:00"))
            end = dt.datetime.fromisoformat(args.end.replace("Z", "+00:00"))
            end = end + dt.timedelta(minutes=args.slack_minutes)
            docs = [
                dict(r._mapping)
                for r in conn.execute(sa.text(BATCH_DOCS_SQL), {"start": start, "end": end})
            ]
            for d in docs:
                d["doc_id"] = str(d["doc_id"])
            out["batch_documents"] = docs
            out["batch_document_count"] = len(docs)
            doc_ids = [d["doc_id"] for d in docs]
            if doc_ids:
                out["batch_jobs"] = [
                    {
                        "stage": r[0],
                        "status": r[1],
                        "count": r[2],
                        "first_started": r[3].isoformat() if r[3] else None,
                        "last_finished": r[4].isoformat() if r[4] else None,
                    }
                    for r in conn.execute(sa.text(BATCH_JOBS_SQL), {"doc_ids": doc_ids})
                ]
            out["fanout_jobs_since_start"] = [
                {
                    "stage": r[0],
                    "status": r[1],
                    "count": r[2],
                    "first_run_after": r[3].isoformat() if r[3] else None,
                    "last_finished": r[4].isoformat() if r[4] else None,
                }
                for r in conn.execute(sa.text(BATCH_FANOUT_SQL), {"start": start})
            ]
            if args.dup_shas:
                shas = [s.strip() for s in args.dup_shas.split(",") if s.strip()]
                out["duplicate_self_links"] = [
                    {"sha256": r[0], "self_dup_links": r[1]}
                    for r in conn.execute(sa.text(DUP_LINKS_SQL), {"shas": shas})
                ]
                out["duplicate_shas_checked"] = len(shas)

    json.dump(out, sys.stdout, indent=2, default=str)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
