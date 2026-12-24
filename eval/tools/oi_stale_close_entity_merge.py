"""Stale-close entity_merge review items referencing an already-merged entity.

Owner-ratified 2026-08-18 (session 37, triage ruling leg 1 —
``eval/reports/session-37/entity-merge-triage-brief.md`` §2.1). Closes every OPEN
``entity_merge`` item where either pair side has ``entities.status='merged'``:

* such items are unadjudicatable as filed (the accept path's T11-DA-1 guard,
  ``merge.py:172-192``, raises when a side is merged);
* closing burns nothing re-proposable (three-part argument in the brief §1,
  Fable-verified: twin_sweep pairs only active/provisional; resolver/relate pair
  freshly-minted provisionals and their candidate retrieval excludes merged;
  ``entity_dedup.existing_divert_mint`` is inert for this slice specifically).

Machine-close convention (invariant 3): ``status='auto_resolved'``,
``decided_by='system:oi-stale-close'`` — never a human-style ``'decided'``.

**Reopen obligation (unmerge interaction):** ONE audit row carries every closed
``item_id`` in its ref. On unmerge of an entity, reopen ONLY that entity's items
(the ref is a flat list — scope by the surviving ``review_items.ref`` pair fields),
guarded so a replay can never clobber a later human decision::

    UPDATE km.review_items SET status='open', decided_by=NULL, decided_at=NULL,
        decision=NULL
    WHERE item_id = ANY(:item_ids) AND status='auto_resolved'
      AND decided_by='system:oi-stale-close'
      AND (ref->>'left_entity_id' = :eid OR ref->>'right_entity_id' = :eid);

Everything runs in ONE transaction. ``--dry-run`` (default) prints the census and
writes nothing; ``--execute`` performs the close.

Usage:
    python eval/tools/oi_stale_close_entity_merge.py            # dry run
    python eval/tools/oi_stale_close_entity_merge.py --execute
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import sqlalchemy as sa

SELECT_STALE = """
SELECT ri.item_id,
       (ri.ref->>'left_entity_id')::uuid  AS l,
       (ri.ref->>'right_entity_id')::uuid AS r,
       el.status AS left_status, er.status AS right_status
FROM km.review_items ri
JOIN km.entities el ON el.entity_id = (ri.ref->>'left_entity_id')::uuid
JOIN km.entities er ON er.entity_id = (ri.ref->>'right_entity_id')::uuid
WHERE ri.kind = 'entity_merge' AND ri.status = 'open'
  AND (el.status = 'merged' OR er.status = 'merged')
ORDER BY ri.item_id
"""

CLOSE_SQL = """
UPDATE km.review_items SET status = 'auto_resolved',
    decided_by = 'system:oi-stale-close', decided_at = now(),
    decision = jsonb_build_object(
        'action', 'auto_resolved', 'reason', 'pair_side_merged',
        'ruling', 'session-37 triage brief leg 1 (owner-ratified 2026-08-18)',
        'reopen', 'via the audit row oi_stale_close.entity_merge item_ids on unmerge')
WHERE item_id = ANY(CAST(:ids AS uuid[])) AND status = 'open'
RETURNING item_id
"""

AUDIT_SQL = """
INSERT INTO km.audit_log (actor, action, ref)
VALUES ('system:oi-stale-close', 'review.stale_close.entity_merge',
        CAST(:ref AS jsonb))
RETURNING id
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--execute", action="store_true", help="perform the close (default: dry run)")
    args = ap.parse_args()

    dsn = os.environ["KM_DATABASE_URL"]
    if "/km_test" in dsn or "/km_e2e" in dsn:
        print("refusing: this tool targets production km", file=sys.stderr)
        return 2
    engine = sa.create_engine(
        dsn.replace("postgresql://", "postgresql+psycopg://", 1) if "+psycopg" not in dsn else dsn
    )

    with engine.begin() as conn:
        conn.execute(sa.text("SET LOCAL statement_timeout = '120s'"))
        rows = conn.execute(sa.text(SELECT_STALE)).all()
        by_shape: dict[str, int] = {}
        for row in rows:
            key = f"{row.left_status}<->{row.right_status}"
            by_shape[key] = by_shape.get(key, 0) + 1
        print(f"stale open entity_merge items: {len(rows)}")
        print(f"by pair-status shape: {by_shape}")

        if not args.execute:
            print("dry-run: nothing written")
            return 0
        if not rows:
            print("nothing to close")
            return 0

        ids = [str(row.item_id) for row in rows]
        # ref.item_ids comes from RETURNING, never the pre-UPDATE select — the
        # audit row must list exactly what THIS run closed (review finding 6).
        closed_ids = [str(r.item_id) for r in conn.execute(sa.text(CLOSE_SQL), {"ids": ids})]
        closed = len(closed_ids)
        ref = {
            "item_ids": closed_ids,
            "count": closed,
            "reason": "pair_side_merged",
            "ruling": "session-37 triage brief leg 1 (owner-ratified 2026-08-18)",
            "reopen_contract": (
                "on unmerge of a listed entity, reopen ONLY its items, guarded: "
                "UPDATE km.review_items SET status='open', decided_by=NULL, "
                "decided_at=NULL, decision=NULL WHERE item_id = ANY(:item_ids) "
                "AND status='auto_resolved' AND decided_by='system:oi-stale-close' "
                "AND (ref->>'left_entity_id' = :eid OR ref->>'right_entity_id' = :eid)"
            ),
            "pair_status_shapes": by_shape,
        }
        audit_id = conn.execute(sa.text(AUDIT_SQL), {"ref": json.dumps(ref)}).scalar_one()
        print(f"closed {closed} items; audit row id {audit_id} carries all item_ids")
        if closed != len(rows):
            print(
                f"note: {len(rows) - closed} rows raced to a non-open status between "
                "select and update (skipped by the status='open' guard)",
                file=sys.stderr,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
