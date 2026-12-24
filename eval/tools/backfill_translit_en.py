#!/usr/bin/env python3
"""OI-71 one-shot backfill: populate km.entity_aliases.alias_translit_en for existing Cyrillic
aliases (the BGN/PCGN romanization the resolver now writes at mint time, migration 0019).

The romanizer is Python (BGN/PCGN convention), so the backfill cannot be pure SQL. This reads
every Cyrillic alias, computes bgn_pcgn(alias), and UPDATEs the row. Idempotent — rows already
populated are recomputed to the same value. Latin aliases are left NULL.

Run against km ONLY (KM_DATABASE_URL). km_test/km_e2e receive the DDL (migration 0019) but NOT
this backfill — their alias rows are test fixtures.

    KM_DATABASE_URL=postgresql://.../km python eval/tools/backfill_translit_en.py [--dry-run]

Prints the number of rows updated. Runs in one transaction.
"""

from __future__ import annotations

import argparse
import sys

from sqlalchemy import text

from km.claims.translit import bgn_pcgn, has_cyrillic
from km.common.db import get_engine


def backfill(dry_run: bool = False) -> int:
    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    updated = 0
    with engine.begin() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT entity_id, alias FROM km.entity_aliases "
                    "WHERE alias ~ '[А-Яа-яЁёІіЇїЄєҐґ]'"
                )
            )
            .mappings()
            .all()
        )
        for r in rows:
            if not has_cyrillic(r["alias"]):
                continue
            en = bgn_pcgn(r["alias"])
            if dry_run:
                updated += 1
                continue
            conn.execute(
                text(
                    "UPDATE km.entity_aliases SET alias_translit_en = :en "
                    "WHERE entity_id = :e AND alias = :a"
                ),
                {"en": en, "e": r["entity_id"], "a": r["alias"]},
            )
            updated += 1
        if dry_run:
            conn.rollback()
    return updated


def main() -> int:
    ap = argparse.ArgumentParser(description="Backfill alias_translit_en (OI-71).")
    ap.add_argument("--dry-run", action="store_true", help="Count rows without writing.")
    args = ap.parse_args()
    n = backfill(dry_run=args.dry_run)
    verb = "would update" if args.dry_run else "updated"
    print(f"backfill_translit_en: {verb} {n} Cyrillic alias row(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
