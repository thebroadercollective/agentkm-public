#!/usr/bin/env python
"""The DEDUPED claim CEILING of a `(source_type, language)` cell — the number a silver draw's power
condition is actually read against (OI-213, owner ruling RE, 2026-09-11).

**Why this exists.** The §G.4.1a cell-power ranking that D-IMPL-273 ruling 9 used to select tranche 2
counts **RAW claim rows**. The Fable-silver promotion power condition
(`km.claims.silver_promote.MIN_CELL_N`, PREREG §8.2) counts the **DEDUPED, pack-scoped** `n_claims` —
deduped on `(chunk_id, norm(entity_surface), norm(value_raw))`, the same key
`fable_silver_strata_sample.deduped_claim_count` uses for the draw's stopping rule. The two differ by
a lot: on the E-final corpus `contract/en` reads 204 raw and **76** deduped, against a bar of 150.

A cell whose deduped ceiling — computed over its ENTIRE eligible supply, not over one draw — is below
the bar can NEVER produce a gate row, at any labelling budget:
`silver_strata_score.assemble_promotion_rows` skips it as `under-powered` (writer refusal 1). That is
a fact about the corpus, knowable BEFORE a single label is paid for, and this tool is how you know it.

Owner ruling RE dropped four tranche-2 cells on this tool's output. The construct rule says a number
a ruling rests on is computed by a COMMITTED script; this is that script (review fix round 1,
MINOR-7).

OI-201 posture: one bounded `READ ONLY` transaction per cell, `SET LOCAL statement_timeout`,
conservative `work_mem`, joins keyed on `doc_id`/`chunk_id` indexes, no vector column selected, no
`GROUP BY`/`ORDER BY` over a large table. Read-only: this tool never writes.

The predicate matches the draw tool's exactly — `kind IN ('text','table') AND NOT graphic_dropped AND
extract_eligible AND chunks.language = <lang>` over documents `status IN ('active','degraded')` of the
cell's `source_type` — because a ceiling computed under a wider predicate than the draw would be a
ceiling for a pack nobody can draw.

Usage::

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/silver_cell_ceiling.py \\
        --cells techdoc/ru textbook/ru contract/en email/ru chat/en email/en \\
        --out eval/silver/strata-tranche2/cell-ceilings.json

Exit codes: 0 ok · 3 DB/argument error.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path
from typing import Any

from fable_silver_strata_sample import MIN_CELL_N, _norm, parse_cells
from sqlalchemy import create_engine, text

#: The draw tool's eligibility predicate, verbatim — see the module docstring on why it must match.
ELIGIBLE_SQL = (
    " FROM km.claims cl"
    " JOIN km.chunks ch ON ch.chunk_id = cl.chunk_id"
    " JOIN km.documents d ON d.doc_id = ch.doc_id"
    " WHERE d.source_type::text = :st AND ch.language = :lang"
    "   AND d.status IN ('active','degraded')"
    "   AND NOT ch.graphic_dropped AND ch.extract_eligible"
    "   AND ch.kind IN ('text','table')"
)


def _engine(dsn: str):
    url = dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    return create_engine(url, pool_pre_ping=True, future=True)


def deduped_ceiling(rows: list[tuple[Any, Any, Any]]) -> int:
    """The pack-scoped dedupe key, applied to a whole cell (pure)."""
    return len({(str(chunk_id), _norm(entity), _norm(value)) for chunk_id, entity, value in rows})


def measure_cell(engine, cell: tuple[str, str]) -> dict[str, Any]:
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '60s'"))
        conn.execute(text("SET LOCAL work_mem = '32MB'"))
        rows = conn.execute(
            text("SELECT cl.chunk_id, cl.entity_surface, cl.value_raw" + ELIGIBLE_SQL),
            {"st": cell[0], "lang": cell[1]},
        ).all()
        conn.rollback()
    ceiling = deduped_ceiling([(r[0], r[1], r[2]) for r in rows])
    return {
        "source_type": cell[0],
        "language": cell[1],
        "eligible_raw": len(rows),
        "deduped_ceiling": ceiling,
        "power_bar": MIN_CELL_N,
        "can_ever_be_powered": ceiling >= MIN_CELL_N,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--cells", nargs="+", required=True, help="source_type/language …")
    ap.add_argument("--out", type=Path, default=None, help="write the readings as JSON")
    ap.add_argument("--dsn", default=os.environ.get("KM_DATABASE_URL"))
    args = ap.parse_args(argv)
    if not args.dsn:
        print("no DSN", file=sys.stderr)
        return 3
    try:
        cells = parse_cells(args.cells)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 3

    engine = _engine(args.dsn)
    readings = [measure_cell(engine, cell) for cell in cells]
    for row in readings:
        verdict = "CAN be powered" if row["can_ever_be_powered"] else "can NEVER be powered"
        print(
            f"{row['source_type']}/{row['language']}: raw {row['eligible_raw']} "
            f"deduped {row['deduped_ceiling']} (bar {row['power_bar']}) — {verdict}"
        )
    payload = {
        "tool": "eval/tools/silver_cell_ceiling.py",
        "date": date.today().isoformat(),
        "power_bar": MIN_CELL_N,
        "dedupe_key": "(chunk_id, norm(entity_surface), norm(value_raw))",
        "predicate": "kind IN ('text','table') AND NOT graphic_dropped AND extract_eligible AND"
        " chunks.language = <lang> over documents status IN ('active','degraded') of <source_type>"
        " — the draw tool's predicate, verbatim",
        "cells": readings,
    }
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", "utf-8")
        print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
