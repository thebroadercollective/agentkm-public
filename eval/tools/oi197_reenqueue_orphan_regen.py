"""OI-197 — re-enqueue the failed orphan-page regen backfill with CORRECT payloads.

Session 30 (2026-08-16) discovery: the session-29 runbook §6.6 backfill enqueued its
1,926 ``regen_pages`` jobs with an ad-hoc payload ``{"pages": [<page_id>], "reason":
"oi197-orphan-backfill-2026-08-09"}`` — but the ``regen_pages`` handler contract is one
TARGET per job: ``{"kind": ..., "entity_id" | "topic_slug": ...}``. Every job crashed
within 5 s of drain (``KeyError: 'kind'``), so the 1,926 OI-197 orphan pages (entity
pages whose entity is merged away) are STILL published and STILL embedded.

This tool:
1. maps each failed job's page_id -> its page's (kind, entity_id), verifying the
   expected shape (kind='entity', entity status='merged', not yet retired);
2. enqueues one correctly-shaped ``regen_pages`` job per page — the payload the
   handler's ``prepare`` will resolve to ``PageInputMissing`` (entity merged), so
   ``commit`` retires the page (``embedding = NULL, current_rev = 0``) with ZERO model
   cost. Deliberately NO topic fan-out (unlike ``enqueue_regen_pages``): this is a
   retirement backfill, not a claim-change batch, and topic jobs could re-render
   (model cost) mid-campaign;
3. deletes the 1,926 malformed FAILED rows (they are operational noise from a bad
   ad-hoc enqueue that never touched data — kept out of the regen reason-code census;
   the discovery is recorded in CURRENT-STATE and this tool's header).

Idempotent: coalesces against already-queued (kind, target) pairs exactly like
``enqueue_regen_pages``; a re-run after a successful apply is a no-op. All writes in
ONE transaction. Read-only unless ``--apply`` is passed.
"""

from __future__ import annotations

import argparse

from sqlalchemy import text

from km.common.db import get_engine
from km.orchestrator.core import enqueue
from km.synth.regen_pages import _QUEUED_TARGETS_SQL, _REGEN_PRIORITY

MALFORMED_REASON = "oi197-orphan-backfill-2026-08-09"

_FAILED_TARGETS_SQL = text(
    "SELECT j.job_id, p.page_id, p.kind, p.entity_id::text AS entity_id,"
    "       e.status AS entity_status,"
    "       (p.current_rev = 0 AND p.embedding IS NULL) AS already_retired"
    " FROM km.jobs j"
    " JOIN km.pages p ON p.page_id = (j.payload -> 'pages' ->> 0)::uuid"
    " LEFT JOIN km.entities e ON e.entity_id = p.entity_id"
    " WHERE j.stage = 'regen_pages' AND j.status = 'failed'"
    "   AND j.payload ? 'pages' AND j.payload ->> 'reason' = :reason"
    " ORDER BY p.page_id"
)

_NEXT_NONCE_SQL = text("SELECT nextval('km.regen_rerun_seq')")

# Delete by the CENSUSED job ids (review F1): the census inner-joins km.pages, so a
# malformed row whose page no longer joins would be invisible to the guard — deleting by
# the raw predicate could then remove rows nobody examined. By-id, the delete is exactly
# the censused set, asserted below.
_DELETE_CENSUSED_SQL = text("DELETE FROM km.jobs WHERE job_id = ANY(CAST(:ids AS bigint[]))")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", action="store_true", help="write; default is dry-run")
    args = ap.parse_args()

    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    with engine.begin() as conn:
        rows = conn.execute(_FAILED_TARGETS_SQL, {"reason": MALFORMED_REASON}).mappings().all()

        def _is_expected(r) -> bool:
            return (
                r["kind"] == "entity"
                and r["entity_id"] is not None
                and r["entity_status"] == "merged"
            )

        unexpected = [r for r in rows if not _is_expected(r)]
        retired = [r for r in rows if _is_expected(r) and r["already_retired"]]
        targets = sorted(
            {r["entity_id"] for r in rows if _is_expected(r) and not r["already_retired"]}
        )

        print(f"malformed failed jobs: {len(rows)}")
        print(
            f"  unexpected shape (NOT re-enqueued, NOT deleted -> investigate): {len(unexpected)}"
        )
        for r in unexpected[:10]:
            print(f"    page {r['page_id']} kind={r['kind']} entity_status={r['entity_status']}")
        print(f"  already retired (delete failed row only): {len(retired)}")
        print(f"  distinct merged-entity targets to re-enqueue: {len(targets)}")

        already: set[tuple[str, str]] = set()
        if targets:
            for row in conn.execute(_QUEUED_TARGETS_SQL, {"targets": targets}).mappings():
                already.add((row["kind"], row["target"]))
        to_insert = [t for t in targets if ("entity", t) not in already]
        print(f"  already queued (coalesced): {len(targets) - len(to_insert)}")
        print(f"  jobs to insert: {len(to_insert)}")

        if not args.apply:
            print("DRY RUN — no writes. Re-run with --apply.")
            return 0
        if unexpected:
            print("REFUSING --apply: unexpected-shape rows present (see above).")
            return 1

        nonce = conn.execute(_NEXT_NONCE_SQL).scalar_one()
        inserted = 0
        for eid in to_insert:
            if enqueue(
                conn,
                "regen_pages",
                doc_id=None,
                payload={"kind": "entity", "entity_id": eid, "rerun": nonce},
                priority=_REGEN_PRIORITY,
            ):
                inserted += 1
        censused_ids = [int(r["job_id"]) for r in rows]
        deleted = conn.execute(_DELETE_CENSUSED_SQL, {"ids": censused_ids}).rowcount
        if deleted != len(rows):
            raise RuntimeError(
                f"delete count {deleted} != censused {len(rows)} — rolling back (txn aborts)"
            )
        print(
            f"APPLIED: inserted {inserted} regen_pages jobs (rerun nonce {nonce}); "
            f"deleted {deleted} censused malformed failed rows — one transaction."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
