"""`km budget-ack` — the administrator's acknowledgement of a budget's warning (DESIGN-ATTRIBUTES r1 P0; owner R-147-283
D2). The ONE writer of ``budget.acknowledged`` audit rows (:func:`km.common.budgets.acknowledge`). Dry-run by default;
``--apply`` writes exactly one row. The actor is REQUIRED, never defaulted (the ``health-defer`` / ``alert-ack`` shape:
the row asserts that this person took the decision). It quiets ``km health``'s notification until the next step (70 %,
90 %, over) or a change of the limit; ``km status`` keeps showing the line."""

from __future__ import annotations

import json

import click


@click.command("budget-ack")
@click.option(
    "--budget",
    "budget_id",
    required=True,
    help="the budget (its key), e.g. extraction.known_attributes_registry_read_max",
)
@click.option("--reason", required=True, help="why the current step is acceptable (THE record)")
@click.option(
    "--actor",
    required=True,
    help="who is taking the decision. REQUIRED, never defaulted: the audit row asserts this person took it.",
)
@click.option("--apply", "apply_", is_flag=True, help="WRITE the row (default: dry-run)")
def budget_ack_cmd(budget_id: str, reason: str, actor: str, apply_: bool) -> None:
    """Acknowledge a budget's CURRENT step under its CURRENT limit (writes one budget.acknowledged row)."""
    from km.common import budgets
    from km.common.config import load_config
    from km.common.db import make_engine

    try:
        budget = budgets.get(budget_id)
    except KeyError as exc:
        raise click.ClickException(str(exc)) from exc
    cfg = load_config()
    eng = make_engine(cfg)
    try:
        with eng.begin() as conn:
            res = budgets.acknowledge(
                conn, budget, actor=actor, reason=reason, apply=apply_, toml=cfg.toml
            )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    finally:
        eng.dispose()
    if res["already_acknowledged"]:
        click.echo("ALREADY ACKNOWLEDGED at this step and limit: nothing written.")
    elif apply_:
        click.echo(f"WROTE budget.acknowledged audit row {res['audit_id']}")
    else:
        click.echo("DRY-RUN: would write this budget.acknowledged row. Re-run with --apply.")
    click.echo(json.dumps(res, indent=2, sort_keys=True, default=str))
