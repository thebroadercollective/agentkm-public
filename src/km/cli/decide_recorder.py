"""``km decide-recorder`` — the d3 recorders' drainer and its drain-end export (session 143, lane s143-d3rec).

``km decide-recorder run [--once]`` is what deploy/systemd/km-decide-recorder.service starts (shipped DISABLED;
enabling, starting and stopping it is a controller act, owner R-143-37). ``km decide-recorder export --out <path>`` is the NAMED
drain-end act (DESIGN r1 §3, review m13): the terminal rows' allow-listed, text-free columns to a JSONL file
under a ``local-only/`` directory, plus a ``.done`` marker with the counts. ``km decide-recorder pin-check`` is the
pin split's deploy DOOR (EVAL.34; review m3 of DESIGN-DPOL): a READ ONLY read of every distinct stored pin digest
against the closed legacy table and the configured model digest.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import click


@click.group("decide-recorder")
def decide_recorder() -> None:
    """The d3 RECORD-ONLY recorders' drainer (R-143-11; d3 decides nothing)."""


@decide_recorder.command("run")
@click.option("--once", is_flag=True, help="Drain what is claimable now, sweep once, and exit.")
def run_cmd(once: bool) -> None:
    """Run the drainer (a singleton: a second instance exits 0)."""
    from km.decide import drainer

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    raise SystemExit(drainer.main(once=once))


@decide_recorder.command("export")
@click.option("--out", "out", type=click.Path(dir_okay=False, path_type=Path), required=True)
def export_cmd(out: Path) -> None:
    """Export every terminal row (allow-listed columns) to --out, which must sit under local-only/."""
    from km.common.db import get_engine
    from km.decide import status

    with get_engine().connect() as conn:
        counts = status.export(conn, out)
    click.echo(json.dumps({"out": str(out), "counts": counts}, sort_keys=True))


@decide_recorder.command("pin-check")
def pin_check_cmd() -> None:
    """READ ONLY door: every stored pin_digest is a legacy key or the configured model digest (exit 0); else exit 1
    naming the uncovered digests; exit 2 refused (no pin configured, table absent, not read only, a database error).
    Digests and counts only."""
    from sqlalchemy import text

    from km.common.config import ConfigError, decide_pin, decide_pin_digest, load_config
    from km.common.db import get_engine
    from km.decide import status

    try:
        model = decide_pin_digest(decide_pin(load_config()))
    except ConfigError as exc:
        click.echo(f"PIN-DOOR REFUSED: no [decide.pin] to compare with ({exc})")
        raise SystemExit(status.PIN_DOOR_REFUSED) from exc
    try:
        with get_engine().connect() as conn:
            db = conn.execute(text("SELECT current_database()")).scalar()
            conn.rollback()
            counts = status.read_pin_digests(conn)
    except Exception as exc:  # noqa: BLE001 — a refused or failed read is a refusal, never a pass
        # our own refusals carry their reason; a driver error is named by its type only (its text can carry a DSN)
        why = f": {exc}" if isinstance(exc, RuntimeError) else ""
        click.echo(f"PIN-DOOR REFUSED: {type(exc).__name__}{why}")
        raise SystemExit(status.PIN_DOOR_REFUSED) from exc
    rc, lines = status.pin_door(counts, model)
    click.echo(f"PIN-DOOR database={db}")
    for line in lines:
        click.echo(line)
    raise SystemExit(rc)
