"""``km graph properties``: the property categories and the reversible hide (DESIGN-KG 1.7; K3 lane L4). Every write names
who asks and is dry unless ``--apply``. Output: ids, counts and closed words, never a wording or a value of the corpus."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import click

_ACTOR = click.option("--actor", required=True, help="Who asks; on the audit row.")
_APPLY = click.option(
    "--apply", is_flag=True, help="Without it: what would change, and nothing is written."
)


def _config() -> Any:
    from km.common.config import load_config

    return load_config()


def _engine() -> Any:
    from km.common.db import current_plane, make_engine

    if current_plane() != "corpus":
        raise click.ClickException("these commands act on the shared store")
    return make_engine()


def _echo(obj: Any) -> None:
    click.echo(json.dumps(obj, indent=2, sort_keys=True, default=str))


def _run(work: Any) -> None:
    from km.graph.errors import ContractViolation

    try:
        _echo(work())
    except ContractViolation as exc:
        raise click.ClickException(str(exc)) from exc


@click.group("properties")
def properties() -> None:
    """Property categories: the wording table, the confirmed lists, and the hide."""


@properties.command("status")
def status_cmd() -> None:
    """The method, the wordings by tier, the confirmed lists, what is hidden, and what is owed. Writes nothing."""
    from sqlalchemy import text

    from km.graph.properties import status

    with _engine().connect() as conn, conn.begin() as txn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '60s'"))
        out = status.overview(conn, _config())
        txn.rollback()
    _echo(out)


@properties.command("categories")
@_ACTOR
@_APPLY
def categories_cmd(actor: str, apply: bool) -> None:
    """Write the category list as this code holds it."""
    from km.graph.properties import categories, wordmap

    with _engine().connect() as conn, conn.begin() as txn:
        out = {
            "applied": apply,
            "changed": categories.fill_categories(conn),
            "categories": len(categories.CATEGORY_IDS),
            "version": categories.LIST_VERSION,
            "options_sha256": categories.OPTIONS_SHA256,
        }
        if apply:
            wordmap.audit(conn, actor=actor, action="property.categories", ref=out)
        else:
            txn.rollback()
    _echo(out)


@properties.command("map")
@_ACTOR
@click.option("--remap", is_flag=True, help="Decide every machine row again by today's method.")
@_APPLY
def map_cmd(actor: str, remap: bool, apply: bool) -> None:
    """Map every wording in use that has no row, by [graph.property].method, then recompute. Model calls only with
    --apply; they never use the response cache."""
    from km.graph.properties import fill, step

    cfg = _config()

    def progress(done: dict[str, int]) -> None:
        click.echo(json.dumps(done, sort_keys=True), err=True)

    def work() -> dict[str, Any]:
        llm = None
        if apply and step.method_of(cfg).mapper is not None:
            from km.common.gateway_ledger import PURPOSE_PROPERTY_MAP
            from km.common.llm import LLMClient

            llm = LLMClient(cfg, purpose=PURPOSE_PROPERTY_MAP)
        try:
            return fill.map_store(
                _engine(), cfg, actor=actor, apply=apply, remap=remap, llm=llm, progress=progress
            )
        finally:
            if llm is not None:
                llm.close()

    _run(work)


@properties.command("recompute")
@_ACTOR
@_APPLY
def recompute_cmd(actor: str, apply: bool) -> None:
    """Bring every fact's category and hide reasons to what the wording table and [graph.hide] say. No model call."""
    from km.graph.properties import fill

    _run(lambda: fill.recompute(_engine(), _config(), actor=actor, apply=apply))


@properties.command("confirm")
@click.option(
    "--lists",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="The check's LISTS file.",
)
@click.option(
    "--record",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Its SCORE record.",
)
@click.option(
    "--cell",
    "cells",
    multiple=True,
    help="<kind>-<language>; repeatable. Default: every licensed cell.",
)
@click.option("--withdraw", is_flag=True, help="Take the named cells' lists back instead.")
@_ACTOR
@click.option("--reason", required=True)
@_APPLY
def confirm_cmd(
    lists: Path | None,
    record: Path | None,
    cells: tuple[str, ...],
    withdraw: bool,
    actor: str,
    reason: str,
    apply: bool,
) -> None:
    """Put in place, or take back, the wordings the labelled check confirmed for a kind; then recompute. Hides nothing
    until the kind is on [graph.hide].categories."""
    from km.graph.properties import fill, labels

    if withdraw == bool(lists or record) or (withdraw and not cells) or bool(lists) != bool(record):
        raise click.UsageError("give --lists and --record, or --withdraw with --cell")

    def work() -> dict[str, Any]:
        if withdraw:
            new = labels.ConfirmedList({labels.checked_cell(c): () for c in cells}, "withdrawn")
        else:
            assert lists is not None and record is not None
            new = labels.read_lists(lists, record, cells or None)
        engine = _engine()
        with engine.connect() as conn, conn.begin() as txn:
            out: dict[str, Any] = {
                "applied": apply,
                **labels.put(conn, new, actor=actor, reason=reason),
            }
            if not apply:
                txn.rollback()
        if apply:
            out["recompute"] = fill.recompute(engine, _config(), actor=actor, apply=True)
        return out

    _run(work)


@properties.command("forget")
@_ACTOR
@_APPLY
def forget_cmd(actor: str, apply: bool) -> None:
    """On a scratch copy: drop the machine's mappings, so that a run made again replays no earlier decision."""
    from km.graph.properties import fill

    _run(lambda: fill.forget(_engine(), _config(), actor=actor, apply=apply))


if __name__ == "__main__":
    properties()
