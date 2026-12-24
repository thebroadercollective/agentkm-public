"""OI-157 residual (a) — the store-side ``value_norm.si`` backfill tool.

**SUPERSEDED AT WRITE TIME from ``write-norm-v1`` (A14 / B-ii, D-IMPL-256, session 74):** every
claim minted by ``resolve`` now carries a code-derived ``si`` (``km.claims.write_norm``), so a
freshly ingested corpus needs no backfill. Kept for LEGACY stores minted before that deploy.

**Status: BUILT, NOT EXECUTED.** This is the only tool in the tree that mass-writes
``km.claims``. Execution is deferred to the post-drain window by lane-C's brief: the session-29
A/B campaign reads ``km``, and a mid-campaign rewrite of 10^4 quantity claims would silently
change the substrate under a measurement in flight. Dry-run is therefore the DEFAULT and
``--apply`` is required, along with an explicit ``--yes-i-have-a-drained-database``.

**What it does.** For every ``value_type='quantity'`` claim it asks
:func:`km.claims.si_backfill.plan_backfill` for a decision (see that module for the three
refusals) and, on ``--apply``, writes the recomputed ``si`` plus ``si_extractor`` (the
extractor's original, preserved), ``si_source`` and ``si_dimension``.

**Reversibility.** Nothing is destroyed — the original ``si`` survives in ``si_extractor`` on
the same row — and ``--revert-out`` writes an idempotent SQL ledger that restores every touched
row byte-for-byte. Invariant 3 note: this is a MACHINE write to the claim store on the same
footing as ``eval/tools/dev_adjudicate.py``, so it inherits D-IMPL-131's rule — it must never
run on a corpus humans have begun adjudicating.

**Cost discipline (OI-201).** Every statement is keyed on the ``claim_id`` primary key or a
bounded ``LIMIT``-driven keyset walk; batches commit individually with a per-batch
``statement_timeout`` and a conservative ``work_mem``. Nothing aggregates, sorts or groups.

Usage::

    source .venv/bin/activate && set -a && . /etc/km/env && set +a
    python eval/tools/oi157_si_backfill.py                       # dry run, prints the census
    python eval/tools/oi157_si_backfill.py --expect-db km_clone  # refuse unless on that DB
    python eval/tools/oi157_si_backfill.py --json OUT.json
    python eval/tools/oi157_si_backfill.py --apply \\
        --yes-i-have-a-drained-database --revert-out revert.sql
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from sqlalchemy import Connection, text  # noqa: E402
from sqlalchemy.engine.base import RootTransaction  # noqa: E402

from km.claims.si_backfill import (  # noqa: E402
    MULTIPLIER_REASONS,
    BackfillCensus,
    multiplier_candidate,
    multiplier_unit_class,
    plan_backfill,
)
from km.common.db import get_engine  # noqa: E402

#: Keyset walk over the PRIMARY KEY — no OFFSET (quadratic) and no ORDER BY on a wide column.
_PAGE_SQL = text(
    """
    SELECT claim_id, value_norm, value_raw, language
    FROM km.claims
    WHERE value_type = 'quantity' AND claim_id > :after
    ORDER BY claim_id
    LIMIT :limit
    """
)

_UPDATE_SQL = text("UPDATE km.claims SET value_norm = :vn WHERE claim_id = :cid")


def begin_page_tx(
    conn: Connection, *, apply: bool, statement_timeout: str, work_mem: str
) -> RootTransaction:
    """Open one page transaction. A dry run is READ ONLY at the SERVER.

    ``SET TRANSACTION READ ONLY`` must be the FIRST statement of the transaction; the old
    ``SET LOCAL default_transaction_read_only = on`` only affected FUTURE transactions, so a
    dry run read ``transaction_read_only = off`` (W9EENTRY row 4B, EC-11).
    """
    tx = conn.begin()
    if not apply:
        conn.execute(text("SET TRANSACTION READ ONLY"))
    conn.execute(text(f"SET LOCAL statement_timeout = '{statement_timeout}'"))
    conn.execute(text(f"SET LOCAL work_mem = '{work_mem}'"))
    return tx


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true", help="WRITE. Without this it is a dry run.")
    ap.add_argument(
        "--yes-i-have-a-drained-database",
        action="store_true",
        help="required alongside --apply; the campaign-safety interlock",
    )
    ap.add_argument(
        "--recover-multipliers",
        action="store_true",
        help="OI-157 residual (b): apply a scale word found in value_raw but absent from "
        "mag AND unit. OFF by default — see km.claims.si_backfill.plan_backfill for the "
        "measured double-count counter-class this opt-in exists for.",
    )
    ap.add_argument("--batch", type=int, default=2000, help="rows per page / per transaction")
    ap.add_argument("--max-rows", type=int, default=0, help="stop after N rows (0 = all)")
    ap.add_argument("--json", type=Path, help="write the full decision census here")
    ap.add_argument("--revert-out", type=Path, help="write the revert ledger here (with --apply)")
    ap.add_argument(
        "--multiplier-out",
        type=Path,
        help="OI-338: write the multiplier population here — planned.json (every row the ON "
        "pass would write, by claim id + factor + unit class) and frozen-candidates.json (the "
        "rows themselves, so the dry run is reproducible offline by "
        "scripts/oi338/demonstrate.py --candidates).",
    )
    ap.add_argument(
        "--expect-db",
        metavar="NAME",
        help="refuse (exit 2) unless current_database() equals NAME — checked before any "
        "km.* read, so a clone dry run cannot read km by accident",
    )
    ap.add_argument("--statement-timeout", default="120s")
    ap.add_argument("--work-mem", default="16MB")
    ap.add_argument("--examples", type=int, default=6)
    ap.add_argument(
        "--top-units",
        type=int,
        default=40,
        help="OI-157 residual (c): how many of the most frequent UNRESOLVABLE unit labels "
        "to print and record — the attested population an OI-141 alias row may be added for.",
    )
    args = ap.parse_args()

    if args.apply and not args.yes_i_have_a_drained_database:
        print(
            "REFUSED: --apply needs --yes-i-have-a-drained-database. This tool mass-writes "
            "km.claims; running it while a campaign reads that database invalidates the "
            "campaign (lane-C brief, session 29).",
            file=sys.stderr,
        )
        return 2

    census = BackfillCensus(max_examples=args.examples)
    revert: list[str] = []
    planned: list[dict] = []
    frozen: list[dict] = []
    seen = 0
    written = 0

    engine = get_engine()
    with engine.connect() as c0:
        dbname = c0.execute(text("SELECT current_database()")).scalar_one()
        c0.rollback()
    if args.expect_db is not None and dbname != args.expect_db:
        print(
            f"REFUSED: --expect-db {args.expect_db!r} but the resolved database is {dbname!r}.",
            file=sys.stderr,
        )
        return 2
    print(f"database: {dbname}  mode: {'APPLY' if args.apply else 'DRY RUN'}", flush=True)
    after = ""
    while True:
        with (
            engine.connect() as conn,
            begin_page_tx(
                conn,
                apply=args.apply,
                statement_timeout=args.statement_timeout,
                work_mem=args.work_mem,
            ) as tx,
        ):
            limit = args.batch
            if args.max_rows:
                limit = min(limit, args.max_rows - seen)
                if limit <= 0:
                    tx.rollback()
                    break
            rows = conn.execute(_PAGE_SQL, {"after": after, "limit": limit}).mappings().all()
            if not rows:
                tx.rollback()
                break
            after = rows[-1]["claim_id"]
            seen += len(rows)
            for r in rows:
                d = plan_backfill(
                    r["value_norm"],
                    r["value_raw"],
                    recover_multipliers=args.recover_multipliers,
                )
                census.record(r, d)
                # OI-338: the multiplier population, enumerated rather than re-derived. A row
                # is in it when THIS planner named a multiplier verdict on it, so the frozen
                # extract and the census can never describe two different populations.
                if args.multiplier_out and (
                    d.reason in MULTIPLIER_REASONS or d.reason == "multiplier_recovered"
                ):
                    frozen.append(
                        {
                            "claim_id": r["claim_id"],
                            "value_raw": r["value_raw"],
                            "value_norm": r["value_norm"],
                            "language": r["language"],
                        }
                    )
                    if d.action == "update":
                        vn = r["value_norm"]
                        hit = multiplier_candidate(r["value_raw"], vn.get("mag"), vn.get("unit"))
                        planned.append(
                            {
                                "claim_id": r["claim_id"],
                                "unit": vn.get("unit"),
                                "unit_class": multiplier_unit_class(vn.get("unit")),
                                "factor": hit[0] if hit else None,
                                "token": hit[1] if hit else None,
                                "old_si": d.old_si,
                                "new_si": d.new_si,
                                "dimension": d.dimension,
                            }
                        )
                if d.action != "update":
                    continue
                if args.apply:
                    revert.append(
                        "UPDATE km.claims SET value_norm = "
                        + _sql_literal(json.dumps(r["value_norm"], ensure_ascii=False))
                        + "::jsonb WHERE claim_id = "
                        + _sql_literal(r["claim_id"])
                        + ";"
                    )
                    conn.execute(
                        _UPDATE_SQL,
                        {
                            "vn": json.dumps(d.apply(r["value_norm"]), ensure_ascii=False),
                            "cid": r["claim_id"],
                        },
                    )
                    written += 1
            if args.apply:
                tx.commit()
            else:
                tx.rollback()

    mode = "APPLIED" if args.apply else "DRY RUN (nothing written)"
    summary = census.summary(top_units=args.top_units)
    print(f"mode                     : {mode}")
    print(f"multiplier recovery      : {'ON' if args.recover_multipliers else 'OFF'}")
    print(f"quantity claims examined : {seen}")
    for action, n in census.by_action.most_common():
        pct = 100.0 * n / seen if seen else 0.0
        print(f"  {action:10s} {n:8d}  ({pct:5.1f}%)")
    print("\nby reason:")
    for reason, n in census.by_reason.most_common():
        print(f"  {n:8d}  {reason}")
    print("\nby language x action:")
    for key, n in sorted(census.by_language_action.items()):
        print(f"  {n:8d}  {key}")
    print("\nexamples of the UPDATE class:")
    for e in census.examples:
        print(
            f"  {e['claim_id'][:12]}  {e['value_raw']!r} [{e['unit']!r}]  "
            f"{e['old_si']} -> {e['new_si']} {e['dimension']}  ({e['reason']})"
        )
    print(
        f"\nunresolvable unit labels (residual (c) candidates; top {args.top_units} of "
        f"{summary['abstain_units_distinct']} distinct, case-preserved):"
    )
    for label, n in summary["abstain_units"]:
        print(f"  {n:8d}  {label!r}")
    print(
        "\nOI-338 multiplier population — unit labels found carrying a dropped scale word and "
        "NOT repaired (case-preserved):"
    )
    for label, n in summary["multiplier_skipped_units"]:
        print(f"  {n:8d}  {label!r}")
    if args.multiplier_out:
        args.multiplier_out.mkdir(parents=True, exist_ok=True)
        by_class: Counter[str] = Counter(str(p["unit_class"]) for p in planned)
        (args.multiplier_out / "planned.json").write_text(
            json.dumps(
                {
                    "mode": mode,
                    "recover_multipliers": args.recover_multipliers,
                    "planned_n": len(planned),
                    "planned_by_unit_class": dict(by_class),
                    "skipped_units": summary["multiplier_skipped_units"],
                    "planned": planned,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        (args.multiplier_out / "frozen-candidates.json").write_text(
            json.dumps(frozen, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"\nmultiplier population    : {len(frozen)} rows, {len(planned)} planned")
        print(f"  by unit class          : {dict(by_class)}")
        print(f"  wrote                  : {args.multiplier_out}/")
    if args.apply:
        print(f"\nrows written             : {written}")

    if args.revert_out and revert:
        args.revert_out.parent.mkdir(parents=True, exist_ok=True)
        args.revert_out.write_text(
            "-- OI-157 si backfill revert ledger. Idempotent; restores value_norm verbatim.\n"
            "BEGIN;\n" + "\n".join(revert) + "\nCOMMIT;\n",
            encoding="utf-8",
        )
        print(f"wrote revert ledger      : {args.revert_out} ({len(revert)} statements)")

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(
                {
                    "mode": mode,
                    "recover_multipliers": args.recover_multipliers,
                    **summary,
                    "written": written,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print(f"wrote census             : {args.json}")
    return 0


def _sql_literal(value: str) -> str:
    """Single-quoted SQL literal for the revert ledger (doubled quotes, E-string free)."""
    return "'" + value.replace("'", "''") + "'"


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
