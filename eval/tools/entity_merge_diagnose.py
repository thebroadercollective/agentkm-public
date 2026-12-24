#!/usr/bin/env python3
"""Read-only triage of the EXISTING entity_merge review queue (OI-110 Part D).

The 873 entity_merge items minted before OI-110 landed carry a thin ref that (a) lies about
its producer (``source: "resolver"`` on every row, though relate produced 787 of them) and
(b) omits the fields that explain why the item exists. Re-minting backfills the corrected ref
for NEW items, but the pre-existing queue keeps its thin refs forever. This tool makes today's
queue triageable WITHOUT a re-run by recomputing the discriminators live:

  * producer   — ``ref.source`` first: 'twin_sweep' rows are their own cohort; only for
                 'resolver'-source rows is the ``evidence is null`` heuristic applied
                 (resolve writes evidence=null, relate writes evidence=use.context). New rows
                 carry ``ref.producer`` explicitly and are used as-is.
  * exact_alias — the left entity has an alias exactly equal to ref.surface (a true pg_trgm hit,
                 non-discriminating on its own).
  * cos_lr     — 1 - (left.desc_emb <=> right.desc_emb): the description-cosine of the two sides.
  * collapsed  — cos_lr > 0.999 AND similarity(names) < 0.3: the §8 embedding-collapse signature.
  * identical_name — lower(left.canonical_name) == lower(right.canonical_name).

NO writes to km, NO row deletion (review/tension rows are never deleted — invariant). Prints a
cohort table and optionally writes a CSV.
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter

from sqlalchemy import text

# Recompute the discriminators server-side in ONE read. LEFT JOINs so a dangling id still lists.
_DIAGNOSE_SQL = text(
    """
    SELECT ri.item_id,
           ri.ref->>'producer'   AS ref_producer,
           ri.ref->>'source'     AS ref_source,
           ri.ref->>'surface'    AS surface,
           (ri.ref->>'evidence' IS NULL) AS evidence_null,
           ri.impact,
           l.entity_id           AS left_id,
           l.canonical_name      AS left_name,
           r.canonical_name      AS right_name,
           EXISTS (
               SELECT 1 FROM km.entity_aliases a
                WHERE a.entity_id = (ri.ref->>'left_entity_id')::uuid
                  AND lower(a.alias) = lower(ri.ref->>'surface')
           )                     AS exact_alias,
           CASE
             WHEN l.description_embedding IS NOT NULL AND r.description_embedding IS NOT NULL
             THEN 1 - (l.description_embedding <=> r.description_embedding)
             ELSE NULL
           END                   AS cos_lr,
           CASE
             WHEN l.canonical_name IS NOT NULL AND r.canonical_name IS NOT NULL
             THEN similarity(l.canonical_name, r.canonical_name)
             ELSE NULL
           END                   AS name_sim
      FROM km.review_items ri
      LEFT JOIN km.entities l ON l.entity_id = (ri.ref->>'left_entity_id')::uuid
      LEFT JOIN km.entities r ON r.entity_id = (ri.ref->>'right_entity_id')::uuid
     WHERE ri.kind = 'entity_merge' AND ri.status = 'open'
    """
)


def _producer(row) -> str:
    """New rows carry ref.producer. Legacy rows: twin_sweep source is its own cohort; only for
    'resolver'-source rows is the evidence-null heuristic (null → resolve, else relate) valid."""
    if row.ref_producer:
        return row.ref_producer
    if row.ref_source == "twin_sweep":
        return "twin_sweep"
    if row.ref_source == "resolver":
        return "resolve" if row.evidence_null else "relate"
    return f"unknown({row.ref_source})"


def _cohort(row) -> str:
    cos = row.cos_lr
    name_sim = row.name_sim
    if row.left_name is not None and row.right_name is not None:
        if row.left_name.lower() == row.right_name.lower():
            base = "identical_name"
        else:
            base = "distinct_name"
    else:
        base = "dangling_side"
    if cos is not None and name_sim is not None and cos > 0.999 and name_sim < 0.3:
        return "embedding_collapse"
    if row.exact_alias:
        return f"{base}/exact_alias"
    return f"{base}/ann_or_partial"


def diagnose(engine, csv_path: str | None = None) -> dict:
    with engine.connect() as conn:
        rows = conn.execute(_DIAGNOSE_SQL).all()

    by_producer: Counter = Counter()
    by_cohort: Counter = Counter()
    by_source: Counter = Counter()
    collapse = 0
    for row in rows:
        by_producer[_producer(row)] += 1
        by_cohort[_cohort(row)] += 1
        by_source[row.ref_source or "(none)"] += 1
        if _cohort(row) == "embedding_collapse":
            collapse += 1

    print(f"open entity_merge items: {len(rows)}")
    print("\nby ref.source:")
    for k, v in sorted(by_source.items(), key=lambda kv: -kv[1]):
        print(f"  {k:<24} {v}")
    print("\nby producer (recomputed):")
    for k, v in sorted(by_producer.items(), key=lambda kv: -kv[1]):
        print(f"  {k:<24} {v}")
    print("\nby cohort:")
    for k, v in sorted(by_cohort.items(), key=lambda kv: -kv[1]):
        print(f"  {k:<28} {v}")
    print(f"\nembedding_collapse (invariant-4 hazard): {collapse}")

    if csv_path:
        with open(csv_path, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(
                [
                    "item_id",
                    "producer",
                    "cohort",
                    "surface",
                    "left_name",
                    "right_name",
                    "exact_alias",
                    "cos_lr",
                    "name_sim",
                    "impact",
                ]
            )
            for row in rows:
                w.writerow(
                    [
                        row.item_id,
                        _producer(row),
                        _cohort(row),
                        row.surface,
                        row.left_name,
                        row.right_name,
                        row.exact_alias,
                        row.cos_lr,
                        row.name_sim,
                        row.impact,
                    ]
                )
        print(f"\nwrote {csv_path}")

    return {
        "total": len(rows),
        "by_producer": dict(by_producer),
        "by_cohort": dict(by_cohort),
        "embedding_collapse": collapse,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Read-only triage of the open entity_merge queue (OI-110)."
    )
    p.add_argument("--csv", help="write per-item classification to this CSV path")
    args = p.parse_args(argv)

    from km.common.config import driver_dsn
    from km.common.db import get_engine

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    diagnose(get_engine(), args.csv)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
