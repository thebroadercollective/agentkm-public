"""The OI-577 store trigger (PREREG P7; plan FIGREDESIGN r2 section 6, the q11 predicate): live claims held by the 'figure_text'
advisory reason ALONE. Checked at every start-of-session OI review; CL-4's deploy marker asserts it > 0 after the relabel act.

Run:  bash eval/tools/figcheck/trigger.sh        (production km; READ ONLY; prints the guard line, the EXPLAIN, the count, a word)
Exit: 0 = QUIET (count 0), 10 = FIRES (count > 0), 2 = guard refused (wrong database / not read-only), 1 = error.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from sqlalchemy import text

#: 'single_sighting' is appended after the mint (resolve's UPDATE ... || ARRAY['single_sighting']), so the mint order is
#: {figure_text, single_sighting}; the reverse order is included defensively. An equality on the whole array is an index
#: condition on claims_advisory_reason_idx (btree on advisory_reason WHERE advisory).
PREDICATE = (
    "advisory AND superseded_by IS NULL AND advisory_reason IN "
    "('{figure_text}'::text[], '{figure_text,single_sighting}'::text[], '{single_sighting,figure_text}'::text[])"
)
COUNT_SQL = f"SELECT count(*) FROM km.claims WHERE {PREDICATE}"
EXIT_QUIET, EXIT_FIRES, EXIT_GUARD = 0, 10, 2


def count_figure_text_alone(conn: Any) -> int:
    return int(conn.execute(text(COUNT_SQL)).scalar_one())


def explain(conn: Any) -> str:
    return "\n".join(str(r[0]) for r in conn.execute(text(f"EXPLAIN (COSTS OFF) {COUNT_SQL}")))


def status_word(n: int) -> str:
    return "FIRES" if n > 0 else "QUIET"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--expect-db",
        default="km",
        help="the database the DSN must resolve to (asserted by current_database())",
    )
    args = ap.parse_args(argv)
    from km.common.db import make_engine

    eng = make_engine()
    with eng.connect() as conn:
        conn.execute(text("BEGIN READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        conn.execute(text("SET LOCAL work_mem = '16MB'"))
        db, ro = conn.execute(
            text("SELECT current_database(), current_setting('transaction_read_only')")
        ).one()
        print(f"DB={db} RO={ro}")
        if db != args.expect_db or ro != "on":
            print(f"REFUSED: expected DB={args.expect_db} RO=on", file=sys.stderr)
            return EXIT_GUARD
        print(explain(conn))
        n = count_figure_text_alone(conn)
        conn.execute(text("COMMIT"))
    word = status_word(n)
    print(f"trigger_figure_text_alone {n}")
    print(
        f"OI-577 trigger {word}"
        + (
            " — the figure-text lever now binds; revive the figure check (re-run on the re-minted claims)"
            if n
            else ""
        )
    )
    return EXIT_FIRES if n else EXIT_QUIET


if __name__ == "__main__":
    sys.exit(main())
