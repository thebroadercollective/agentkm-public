"""`km health-defer` — the audited deferral of a health check's FAIL (R-142-104 (3), km-health H1).

The ONE writer of ``health.deferral`` audit rows (:mod:`km.health.deferral`). Dry-run by default;
``--apply`` writes exactly one row. The actor is REQUIRED, never defaulted (the ``force-accept`` /
``alert-ack`` shape: the row asserts that this person took the decision). The trigger figures are
the check's LIVE reading at write time, never typed by hand.
"""

from __future__ import annotations

import datetime as _dt
import json

import click


def _date(_ctx: click.Context, _param: click.Parameter, value: str | None) -> _dt.date | None:
    if value in (None, ""):
        return None
    try:
        return _dt.date.fromisoformat(str(value))
    except ValueError as exc:
        raise click.BadParameter(f"{value!r} is not a YYYY-MM-DD date") from exc


def _engine():
    from km.common.config import load_config
    from km.common.db import make_engine

    return make_engine(load_config())


@click.command("health-defer")
@click.option(
    "--check",
    "check_id",
    required=True,
    help="the health check to defer (deferrable: lang.spot_check_due)",
)
@click.option("--ruling", required=True, help="the owner ruling that defers it, e.g. R-142-95")
@click.option("--reason", required=True, help="why — THE record (name the OI and the trigger)")
@click.option(
    "--actor",
    required=True,
    help="who is taking the decision. REQUIRED, never defaulted: the audit row asserts this "
    "person took it, and a default would let a script or an agent assert it for them.",
)
@click.option(
    "--expires",
    callback=_date,
    default=None,
    help="optional last day (YYYY-MM-DD, UTC, inclusive) the deferral holds; without it the "
    "deferral holds until a language's chunk count grows past its recorded figure",
)
@click.option(
    "--language",
    "languages",
    multiple=True,
    help="defer only these due languages (repeatable; default: every language due right now). "
    "A newer row REPLACES the check's previous deferral (only the newest row is read), so name "
    "every language to defer in ONE row",
)
@click.option(
    "--revoke",
    is_flag=True,
    help="end the check's deferral (writes a revoking row, which replaces the previous one)",
)
@click.option("--apply", "apply_", is_flag=True, help="WRITE the row (default: dry-run)")
def health_defer_cmd(
    check_id: str,
    ruling: str,
    reason: str,
    actor: str,
    expires: _dt.date | None,
    languages: tuple[str, ...],
    revoke: bool,
    apply_: bool,
) -> None:
    """Record an owner-ruled DEFERRAL of a health check's FAIL (R-142-104 (3)).

    While the deferral holds, `km health` reads the check WARN ("DEFERRED by <ruling>") instead
    of FAIL, and still names every due language. It FAILs again on its own when the expiry date
    passes, when a deferred language's chunk count grows past the figure recorded here, for any
    language it does not name, for any STALE spot-check row, or after `--revoke`.

    Writes ONE `health.deferral` row to km.audit_log (append-only). DRY-RUN by default.
    """
    from km.claims.spot_check import due_languages
    from km.common.config import load_config
    from km.health import deferral as deferral_mod

    cfg = load_config()
    eng = _engine()
    try:
        with eng.begin() as conn:
            reading = due_languages(conn, cfg.toml)
            res = deferral_mod.write_deferral(
                conn,
                check_id=check_id,
                ruling=ruling,
                reason=reason,
                actor=actor,
                due=reading.due,
                expires=expires,
                languages=list(languages) or None,
                revoke=revoke,
                apply=apply_,
            )
    except deferral_mod.DeferralRefused as exc:
        raise click.ClickException(str(exc)) from exc
    if apply_:
        click.echo(f"WROTE health.deferral audit row {res['audit_id']}")
    else:
        click.echo("DRY-RUN: would write this health.deferral row. Re-run with --apply.")
    click.echo(json.dumps(res, indent=2, sort_keys=True, default=str))
