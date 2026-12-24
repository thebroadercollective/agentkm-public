"""`km health-ack` — the audited ACKNOWLEDGEMENT of standing failed jobs and quarantines (OI-1330).

The ONE writer of ``health.ack`` audit rows (:mod:`km.health.ack`). Dry-run by default; ``--apply``
writes exactly one row. The actor, the ruling and the reason are REQUIRED, never defaulted (the
``km health-defer`` shape: the row asserts that this person took the decision). The covered events
are read LIVE at write time (each with its fingerprint), never typed: an acknowledgement holds for a
failed job only until it is requeued and fails again, and for a quarantine only while its code is the
same. ``--revoke <audit id>`` ends an acknowledgement (its events alert again); no row is ever
updated or deleted.
"""

from __future__ import annotations

import json

import click


def _engine():
    from km.common.config import load_config
    from km.common.db import make_engine

    return make_engine(load_config())


@click.command("health-ack")
@click.option(
    "--kind",
    type=click.Choice(["failed_jobs", "quarantines"]),
    default=None,
    help="what to acknowledge: failed_jobs (km.jobs status 'failed') or quarantines (document and "
    "region quarantines on live documents). Not with --revoke.",
)
@click.option("--stage", "stages", multiple=True, help="failed_jobs: only this stage (repeatable)")
@click.option(
    "--job-id", "job_ids", multiple=True, type=int, help="failed_jobs: only this job (repeatable)"
)
@click.option(
    "--code", "codes", multiple=True, help="quarantines: only this quarantine code (repeatable)"
)
@click.option(
    "--doc-id", "doc_ids", multiple=True, help="quarantines: only this document (repeatable)"
)
@click.option(
    "--revoke",
    "revokes",
    type=int,
    default=None,
    help="end the acknowledgement written as this audit row id (its events alert again)",
)
@click.option(
    "--expect-count",
    type=int,
    default=None,
    help="REQUIRED with --apply --kind: the dry run's n_items; refuses unless the selection still holds "
    "exactly this many events, so a failure that landed after the dry run is never acknowledged unseen",
)
@click.option("--ruling", required=True, help="the ruling or decision row it rests on, e.g. D-3474")
@click.option("--reason", required=True, help="why — THE record (the disposition; name the OI)")
@click.option(
    "--actor",
    required=True,
    help="who is taking the decision. REQUIRED, never defaulted: the audit row asserts this "
    "person took it, and a default would let a script or an agent assert it for them.",
)
@click.option("--apply", "apply_", is_flag=True, help="WRITE the row (default: dry-run)")
def health_ack_cmd(
    kind: str | None,
    stages: tuple[str, ...],
    job_ids: tuple[int, ...],
    codes: tuple[str, ...],
    doc_ids: tuple[str, ...],
    revokes: int | None,
    expect_count: int | None,
    ruling: str,
    reason: str,
    actor: str,
    apply_: bool,
) -> None:
    """Acknowledge standing failed jobs or quarantines so only NEW ones alert (OI-1330).

    Until acknowledged, every failed job and every quarantine counts in `km health` (jobs.failed,
    quarantine.census, one alert per new failed job and per quarantined document + code) and in
    `km status`. An acknowledged one is still shown, with its audit row, but no longer alerts. A job
    that is requeued and fails again, or a quarantine whose code changes, is a NEW event.

    Writes ONE `health.ack` row to km.audit_log (append-only). DRY-RUN by default.
    """
    from km.health import ack

    if (kind is None) == (revokes is None):
        raise click.UsageError("give exactly one of --kind or --revoke")
    if revokes is not None and (stages or job_ids or codes or doc_ids or expect_count is not None):
        raise click.UsageError(
            "--revoke takes no --stage / --job-id / --code / --doc-id / --expect-count"
        )
    if revokes is None and apply_ and expect_count is None:
        # Review m5: a bare --apply would acknowledge a failure that landed after the dry run, unseen.
        raise click.UsageError(
            "--apply with --kind needs --expect-count <n_items of the dry run>: dry-run first"
        )
    eng = _engine()
    try:
        with eng.begin() as conn:
            if revokes is not None:
                res = ack.write_revoke(
                    conn, revokes=revokes, ruling=ruling, reason=reason, actor=actor, apply=apply_
                )
            else:
                assert kind is not None
                res = ack.write_ack(
                    conn,
                    kind=kind,
                    ruling=ruling,
                    reason=reason,
                    actor=actor,
                    stages=stages,
                    job_ids=job_ids,
                    codes=codes,
                    doc_ids=doc_ids,
                    expect_count=expect_count,
                    apply=apply_,
                )
    except ack.AckRefused as exc:
        raise click.ClickException(str(exc)) from exc
    if apply_:
        click.echo(f"WROTE health.ack audit row {res['audit_id']}")
    else:
        click.echo("DRY-RUN: would write this health.ack row. Re-run with --apply.")
    click.echo(json.dumps(res, indent=2, sort_keys=True, default=str))
