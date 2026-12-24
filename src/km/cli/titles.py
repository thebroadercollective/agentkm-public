"""``km titles`` — document display titles (W11-5; owner R-147-10 option A; DESIGN-TITLES r3.1 section 6).

``km titles repick``: re-run the display-title pick over STORED inputs. DRY RUN by default (one read-only
transaction, counts only); ``--apply`` writes at the LOADED lever behind its guards and one audit row. All logic is in
:mod:`km.titles.repick`; this module reads the config, prints and refuses.

Output carries counts, source names and exception TYPE names only: no title, no file name, no traceback (the walk's
leak class, R1: a controller-run command must not put corpus text into a transcript).
"""

from __future__ import annotations

import json

import click

__all__ = ["titles"]


def _load_toml() -> dict:
    """The raw km.toml mapping (``[titles]`` is km.toml-only). A seam for tests."""
    from km.common.config import load_config

    return load_config().toml


@click.group()
def titles() -> None:
    """Document display titles (W11-5): the re-pick over stored inputs."""


@titles.command("repick")
@click.option(
    "--order",
    "order_items",
    multiple=True,
    help="Dry run only: evaluate a CANDIDATE order for one format, e.g. --order pdf=pdf_title,heading "
    "(repeat per format). Refused with --apply (apply uses the loaded lever).",
)
@click.option("--apply", "do_apply", is_flag=True, help="Write the re-pick (default: dry run).")
@click.option(
    "--expect",
    type=int,
    default=None,
    help="The dry run's rows_that_would_change; --apply refuses otherwise.",
)
@click.option(
    "--go", default=None, help="The GO id this --apply rests on (audited; required with --apply)."
)
@click.option(
    "--actor", default=None, help="Who runs the --apply (audited; required with --apply)."
)
@click.option("--json", "as_json", is_flag=True, help="Print the counts as JSON.")
def titles_repick(
    order_items: tuple[str, ...],
    do_apply: bool,
    expect: int | None,
    go: str | None,
    actor: str | None,
    as_json: bool,
) -> None:
    """Re-run the display-title pick over stored inputs (corpus plane). DRY RUN unless --apply.

    Right after an ingest, at the shipped lever, rows_that_would_change must read 0 (the determinism check). --apply
    needs the lever commit and the DEP.07 restart BEFORE it, no job of a stage up to chunk queued or running, --expect
    equal to the dry run's count, --go and --actor; it writes one km.audit_log row (titles.repick) and, while the search
    header is on, queues the text vectors of each document whose title changed. Refused on the
    personal plane and on a database with the personal schema. On live km the act is the owner's GO (charter D7)."""
    try:
        _run(order_items, do_apply, expect, go, actor, as_json)
    except click.ClickException:
        raise
    except Exception as exc:  # noqa: BLE001 — counts-only output: never a traceback that could carry a title
        raise click.ClickException(f"FAILED — {type(exc).__name__}") from None


def _run(
    order_items: tuple[str, ...],
    do_apply: bool,
    expect: int | None,
    go: str | None,
    actor: str | None,
    as_json: bool,
) -> None:
    from sqlalchemy import text

    from km.common.config import ConfigError
    from km.common.db import make_engine, process_plane
    from km.titles import repick as rp

    if process_plane() == "personal":
        raise click.ClickException(
            "REFUSED — the re-pick is corpus-plane only in this part (the personal per-store re-pick is Part 2's)"
        )
    try:
        overrides = rp.parse_order_overrides(order_items)
    except ValueError as exc:
        raise click.ClickException(f"REFUSED — {exc}") from None
    if do_apply and overrides:
        raise click.ClickException(
            "REFUSED — --order is a dry-run candidate; --apply uses the loaded lever"
        )
    toml = _load_toml()
    engine = make_engine()
    try:
        with engine.connect() as conn:
            personal = rp.personal_schema(conn)
            conn.rollback()
        if personal:
            # REVIEW-TITLES-code M6: a corpus-plane shell whose DSN names a personal database is refused too (the
            # per-store re-pick, one audit row per store, is Part 2's)
            raise click.ClickException(
                "REFUSED — this database carries the personal schema (km.documents.store_id); the per-store"
                " re-pick is Part 2's"
            )
        if not do_apply:
            with engine.connect().execution_options(postgresql_readonly=True) as conn:
                conn.execute(text("SET LOCAL statement_timeout = '300s'"))
                plan = rp.plan(conn, toml, overrides)
                conn.rollback()
            _echo(rp.render(plan), plan, as_json)
            click.echo(
                f"DRY RUN — nothing written. To apply at the loaded lever: --apply --expect {plan.would_change} "
                "--go <id> --actor <who>",
                err=as_json,  # --json keeps stdout one JSON line (review n5)
            )
            return
        if expect is None or not actor:
            raise click.ClickException(
                "REFUSED — --apply needs --expect <n>, --go <id> and --actor <who>"
            )
        result = rp.apply(engine, toml, expect=expect, go=go or "", actor=actor)
    except ConfigError as exc:
        raise click.ClickException(f"REFUSED — {exc}") from None
    finally:
        engine.dispose()
    if result.refused is not None:
        raise click.ClickException(f"REFUSED — {result.refused}")
    assert result.plan is not None
    _echo(rp.render(result.plan), result.plan, as_json)
    click.echo(
        f"APPLIED — {result.written} document(s) re-picked; one {rp.AUDIT_ACTION} audit row written;"
        f" {result.reembed} embed job(s) queued for a changed search header.",
        err=as_json,
    )


def _echo(rendered: str, plan: object, as_json: bool) -> None:
    if not as_json:
        click.echo(rendered)
        return
    from km.titles.repick import RepickPlan

    assert isinstance(plan, RepickPlan)
    click.echo(
        json.dumps(
            {
                "database": plan.database,
                "rule": plan.rule,
                "order": plan.order,
                "documents": plan.documents,
                "now": dict(plan.before),
                "after": dict(plan.after),
                "rows_that_would_change": plan.would_change,
                "would_degrade": plan.would_degrade,
                "degraded_now": plan.degraded_now,
            },
            sort_keys=True,
        )
    )
