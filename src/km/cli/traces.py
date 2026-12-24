"""`km traces prune` — the operator command for ``km.retrieval_traces`` retention (OI-50).

Owner ruling R-136-78 (OI-50 1 of 2): an operator command, DRY RUN by default (counts by
class), deleting only with ``--apply``, ONE audit row per applied run (actor / reason / counts),
the master switch ``[retention].traces_enabled`` staying OFF until the owner turns it on, the
ruled 90 days (D-IMPL-212 item 9) read from km.toml, no timer.

R-136-79 (OI-50 2 of 2): as built — every ANSWERED trace is kept (``protect='answered'``;
cited traces are provenance-permanent, D-IMPL-170). The 90-day "non-cited" wording is a future
target and is NOT built here.

All logic is the existing machinery in :mod:`km.common.trace_retention`; this module only reads
the policy, prints, and refuses.
"""

from __future__ import annotations

import dataclasses
import json

import click

from km.common.trace_retention import (
    TraceRetentionConfigError,
    load_trace_retention_policy,
    prune_retrieval_traces_engine,
    record_census,
    trace_census,
)


def _load_toml() -> dict:
    """The raw km.toml mapping (``retention.`` is km.toml-only). A seam for tests."""
    from km.common.config import load_config

    return load_config().toml


@click.group()
def traces() -> None:
    """Retrieval-trace housekeeping (OI-50)."""


@traces.command("prune")
@click.option("--apply", "do_apply", is_flag=True, help="Actually delete. Default is a dry run.")
@click.option("--actor", default=None, help="Who runs the prune (audited; required with --apply).")
@click.option("--reason", default=None, help="Why (audited; required with --apply).")
@click.option("--json", "as_json", is_flag=True, help="Print the counts as JSON.")
def traces_prune(do_apply: bool, actor: str | None, reason: str | None, as_json: bool) -> None:
    """Prune old UNANSWERED retrieval traces past the [retention] horizon. DRY RUN unless --apply.

    The horizon comes from km.toml ([retention].traces_max_age_days / traces_max_rows) — there
    is no --keep-days flag. Every ANSWERED trace is kept (R-136-79; D-IMPL-170). The dry run
    prints counts by class, works with the master switch OFF (a growth reading) and writes ONE
    retrieval_traces.census audit row (counts; --actor/--reason recorded if given); --apply
    REFUSES unless [retention].traces_enabled is true, and writes ONE retrieval_traces.prune
    audit row (actor, reason, counts) in the same transaction as the deletes (R-136-78).
    """
    from km.common.db import get_engine

    try:
        policy = load_trace_retention_policy(_load_toml())
    except TraceRetentionConfigError as e:
        raise click.ClickException(f"[retention] policy is malformed: {e}") from e

    if do_apply:
        if not policy.enabled:
            raise click.ClickException(
                "[retention].traces_enabled is false — refusing to delete. The master switch is "
                "the owner's (R-136-78); the dry run (no --apply) reports what would go."
            )
        if not (actor or "").strip() or not (reason or "").strip():
            raise click.ClickException("--apply needs --actor and --reason (the run is audited)")
        if not policy.bounded:
            raise click.ClickException(
                "policy enabled but UNBOUNDED (no traces_max_age_days / traces_max_rows) — "
                "nothing to prune; refusing rather than writing an empty audit row"
            )
        rep = prune_retrieval_traces_engine(
            get_engine(), policy, dry_run=False, actor=actor, reason=reason
        )
        out = {
            "dry_run": False,
            "switch_on": policy.enabled,
            "bounded": policy.bounded,
            "cutoff": rep.cutoff,
            "deleted": rep.deleted,
            "answered_kept_past_bound": rep.protected,
            "answers_deleted": rep.answers_deleted,
            "policy": rep.policy,
        }
        if as_json:
            click.echo(json.dumps(out, indent=2))
        else:
            click.echo(_header(policy))
            click.echo(f"  deleted (unanswered, past the bound): {rep.deleted}")
            click.echo(f"  kept (answered, past the bound):      {rep.protected}")
            click.echo("  one retrieval_traces.prune audit row written")
        return

    # One short transaction: the read-only census and its one audit row commit together.
    with get_engine().begin() as conn:
        census = trace_census(conn, policy)
        record_census(conn, census, policy, actor=actor, reason=reason)
    out = {
        "dry_run": True,
        "switch_on": policy.enabled,
        "bounded": policy.bounded,
        **{
            k: (v.isoformat() if k == "cutoff" and v is not None else v)
            for k, v in dataclasses.asdict(census).items()
        },
        "policy": {
            "max_age_days": policy.max_age_days,
            "max_rows": policy.max_rows,
            "protect": policy.protect,
        },
    }
    if as_json:
        click.echo(json.dumps(out, indent=2))
        return
    click.echo(_header(policy))
    click.echo(f"  traces total:                              {census.total}")
    click.echo(f"  answered (kept forever, R-136-79):         {census.answered}")
    click.echo(f"    of which past the bound:                 {census.answered_past_bound}")
    click.echo(f"  unanswered within the bound (kept, derived): {census.unanswered_within_bound}")
    click.echo(f"  unanswered past the bound (eligible):      {census.eligible}")
    if census.capped:
        click.echo(
            "  CAPPED — a count hit the 1,000,000 cap: counts are lower bounds, derived is unreliable"
        )
    if not policy.bounded:
        click.echo("  policy UNBOUNDED — no bound set, so nothing is eligible")
    state = "ON" if policy.enabled else "OFF (--apply refuses until the owner turns it on)"
    click.echo(f"  DRY RUN — nothing deleted; one census audit row written; master switch {state}")


def _header(policy) -> str:
    return (
        f"Trace prune — traces_enabled={str(policy.enabled).lower()},"
        f" age {policy.max_age_days or '-'} d, rows {policy.max_rows or '-'},"
        f" protect={policy.protect}"
    )
