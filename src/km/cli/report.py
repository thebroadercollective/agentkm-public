"""`km report weekly` — FR-A3 weekly-report generator trigger (Wave 6a Task B3; M21).

The systemd ``.timer`` is Wave 7; this manual CLI invokes the SAME generator
(``km.reports.weekly.write_weekly_report``) the ``POST /admin/reports/weekly/generate``
endpoint uses — writing one versioned ``km.reports`` row + an audit row in ONE txn
(invariant 6). Prints the new report_id.
"""

from __future__ import annotations

import getpass

import click

from km.api.deps import audit
from km.common.config import effective_config, load_config
from km.common.db import make_engine
from km.reports.weekly import write_weekly_report


@click.group()
def report() -> None:
    """Versioned in-app reports (FR-A3 weekly report; M21)."""


@report.command("weekly")
def report_weekly() -> None:
    """Generate one weekly report: docs processed, gate pass rates, queue depths,
    tension-precision sample (addendum #7)."""
    cfg = load_config()
    engine = make_engine(cfg)
    actor = f"cli:{getpass.getuser()}"
    with engine.begin() as conn:
        eff = effective_config(conn, cfg.toml)
        result = write_weekly_report(conn, eff, generated_by=actor)
        audit(
            conn,
            actor=actor,
            action="report.weekly.generate",
            ref={
                "report_id": result["report_id"],
                "generator_version": result["generator_version"],
                "note": "cli",
            },
        )
    click.echo(result["report_id"])
