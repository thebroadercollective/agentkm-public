#!/usr/bin/env python3
"""TC-FA-5 — the accept band the DEPLOYED resolver runs (lane fa-cards fold r1, review finding 11). READ ONLY.

``resolution.accept_band`` is a seeded, admin-editable ``km.config`` row (deploy/seed-config.sql), and
``km.common.config.effective_config`` overlays admin-editable rows on km.toml. The TC-FA-5 instrument reads km.toml; a
band ruling that lands on one path only would let the instrument read PASS while production binds at the old value.
This tool reads the ONE row, so the reading can require the two values equal and write both down.

COST: one row by primary key from a table of a few dozen rows. READ ONLY transaction, ``statement_timeout = '5s'``.

Usage (gate G-3 of the reading: database km, the controller's act — owner-runlines/tc-fa-5-accept-band.sh):
    python accept_band_read.py --out <json>
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from sqlalchemy import create_engine, text

KEY = "resolution.accept_band"
BAND_SQL = """
SELECT value, admin_editable
  FROM km.config
 WHERE key = 'resolution.accept_band'
"""


def record(database: str, row: tuple[float, bool] | None) -> dict:
    """PURE: what governs the deployed band. No row, or a row that is not admin-editable, leaves km.toml governing."""
    value = float(row[0]) if row is not None else None
    editable = bool(row[1]) if row is not None else False
    return {
        "database": database,
        "key": KEY,
        "value": value,
        "admin_editable": editable,
        "governs": "km.config" if row is not None and editable else "km.toml",
    }


def _dsn() -> str:
    dsn = os.environ.get("KM_DATABASE_URL", "")
    if not dsn:
        sys.exit("KM_DATABASE_URL unset")
    return dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="TC-FA-5: km.config resolution.accept_band (READ ONLY)"
    )
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    with create_engine(_dsn()).connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '5s'"))
        database = str(conn.execute(text("SELECT current_database()")).scalar())
        row = conn.execute(text(BAND_SQL)).first()
        conn.rollback()
    rec = record(
        database, (float(row.value), bool(row.admin_editable)) if row is not None else None
    )
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(rec, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"ACCEPT-BAND database {rec['database']}: km.config {KEY} = {rec['value']} "
        f"(admin_editable {rec['admin_editable']}); governs: {rec['governs']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
