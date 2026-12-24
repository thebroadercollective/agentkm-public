"""``km conflicts``: the conflict plane's operator surface (DESIGN-KG 1.8; K3 lane L5). Every write names who and why, and
is dry unless ``--apply``. Output: ids, counts and closed words, never a text of the corpus.

``revert`` by a PERSON makes the pairs theirs: the machine never acts on them again. ``--rejudge`` undoes the acts and
leaves the pairs to the next run (a bad configuration, a bad certificate)."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import click

from km.graph.contract.vocab import ADMIT_CELLS, CONFLICT_GATE_KINDS

CELL = click.Choice(list(ADMIT_CELLS))
KIND = click.Choice(list(CONFLICT_GATE_KINDS))


def _engine() -> Any:
    from km.common.db import current_plane, make_engine

    if current_plane() != "corpus":
        raise click.ClickException("the conflict plane acts on the shared store only (R-147-80)")
    return make_engine()


def _echo(obj: Any) -> None:
    click.echo(json.dumps(obj, indent=2, sort_keys=True, default=str))


def _run(apply: bool, work: Any) -> None:
    """Run ``work(conn)`` in one transaction, kept only with ``--apply``."""
    with _engine().connect() as conn, conn.begin() as txn:
        try:
            out = work(conn)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        if not apply:
            txn.rollback()
    _echo({"applied": apply, **out})


@click.group("conflicts")
def conflicts() -> None:
    """The conflict plane: its state, its gates, its supply count, and the undoing of its acts."""


@conflicts.command("status")
def status_cmd() -> None:
    """Gates, machine states and supply per cell. Writes nothing."""
    from sqlalchemy import text

    from km.graph.conflicts import plane, status

    with _engine().connect() as conn:
        conn.execute(text("BEGIN READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        out = {"acts_on": plane.acts_on(), **status.overview(conn)}
        conn.rollback()
    _echo(out)


@conflicts.command("coverage")
def coverage_cmd() -> None:
    """What the plane has checked (C-1): complete, partial (by cap), owed, not checked by rule (by reason), held by the
    show mask, and every cap with its partial subjects and its nearest reading (C-2). Writes nothing. The reading of
    R-147-279 is owed 0 AND partial 0, with not-checked stated by reason."""
    from sqlalchemy import text

    from km.common import tension_levers
    from km.graph.conflicts import coverage, plane

    with _engine().connect() as conn:
        conn.execute(text("BEGIN READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '120s'"))
        out = {
            "acts_on": plane.acts_on(),
            **coverage.overview(conn, tension_levers._process_toml()),  # noqa: SLF001 - the process's km.toml
        }
        conn.rollback()
    _echo(out)


@conflicts.command("revert")
@click.option("--act", "act_ids", type=int, multiple=True, help="One act id; repeatable.")
@click.option("--run", default=None, help="Every standing act of one detection run.")
@click.option("--cell", type=CELL, default=None, help="Every standing act of one cell.")
@click.option("--actor", required=True)
@click.option("--reason", required=True)
@click.option("--rejudge", is_flag=True, help="Leave the pairs to the machine's next run.")
@click.option("--apply", is_flag=True)
def revert_cmd(
    act_ids: tuple[int, ...],
    run: str | None,
    cell: str | None,
    actor: str,
    reason: str,
    rejudge: bool,
    apply: bool,
) -> None:
    """Undo acts, exactly, newest first."""
    from km.claims.adjudication.actors import is_machine_actor
    from km.graph.conflicts import acts

    if sum((bool(act_ids), run is not None, cell is not None)) != 1:
        raise click.UsageError("name one of --act, --run, --cell")
    if is_machine_actor(actor):
        raise click.UsageError(
            "--actor is the person who decides; use --rejudge for a machine's revert"
        )
    who = acts.RERUN_ACTOR + actor if rejudge else actor

    def work(conn: Any) -> dict[str, Any]:
        if act_ids:
            out: dict[str, int] = {}
            for a in sorted(set(act_ids), reverse=True):
                got = acts.revert_act(conn, a, actor=who, reason=reason)
                out[got] = out.get(got, 0) + 1
            return {"outcomes": out}
        return {"outcomes": acts.revert_run(conn, run=run, cell=cell, actor=who, reason=reason)}

    _run(apply, work)


@conflicts.command("supply")
@click.option("--cell", "cells", type=CELL, multiple=True, help="Default: every cell.")
@click.option(
    "--exclude-doc-sha-file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="One document sha256 a line: planted documents, never counted as natural.",
)
@click.option("--actor", default="operator")
@click.option("--record", "apply", is_flag=True, help="Write the count to the audit log.")
def supply_cmd(
    cells: tuple[str, ...], exclude_doc_sha_file: Path | None, actor: str, apply: bool
) -> None:
    """How many real conflicts and how many machine replacements each cell holds, and whether that can be read
    (R-147-89, R-147-135)."""
    from km.graph.conflicts import supply

    shas = (
        []
        if exclude_doc_sha_file is None
        else [x.strip().lower() for x in exclude_doc_sha_file.read_text().splitlines() if x.strip()]
    )
    if any(len(s) != 64 or set(s) - set("0123456789abcdef") for s in shas):
        raise click.UsageError("--exclude-doc-sha-file holds a line that is not a sha256")

    def work(conn: Any) -> dict[str, Any]:
        got = supply.record(
            conn,
            cells or ADMIT_CELLS,
            run_id=f"count-{uuid.uuid4()}",
            actor=actor,
            exclude_shas=shas,
        )
        return {
            "readable_from": {
                "raised": supply.MIN_RAISED,
                "replacements": supply.MIN_REPLACEMENTS,
            },
            "cells": [
                vars(s) | {"too_small": s.too_small, "supersede_waits": s.supersede_waits}
                for s in got
            ],
        }

    _run(apply, work)


@conflicts.command("recheck")
@click.option("--actor", required=True)
@click.option("--reason", required=True)
@click.option("--apply", is_flag=True)
def recheck_cmd(actor: str, reason: str, apply: bool) -> None:
    """Queue contradict for the subjects whose pairs are owed a re-run; take down what is shown without a certificate."""
    from km.graph.conflicts import recheck

    _run(apply, lambda conn: recheck.owed(conn, actor=actor, reason=reason))


@conflicts.command("sweep")
@click.option("--reason", default="", help="Why (e.g. backcheck: B-1 after the switch).")
@click.option("--actor", default="operator")
@click.option(
    "--partial-only", is_flag=True, help="Only the subjects whose coverage row is partial."
)
@click.option(
    "--resume",
    is_flag=True,
    help="Continue the running sweep of the plane's identity after its cursor.",
)
@click.option(
    "--status",
    "show",
    is_flag=True,
    help="The newest sweeps and the state each reads now. Writes nothing.",
)
@click.option("--jobs-per-step", type=click.IntRange(1, 10_000), default=200, show_default=True)
@click.option(
    "--apply",
    is_flag=True,
    help="Queue the jobs; without it the scope is counted and nothing is written.",
)
def sweep_cmd(
    reason: str,
    actor: str,
    partial_only: bool,
    resume: bool,
    show: bool,
    jobs_per_step: int,
    apply: bool,
) -> None:
    """W-1 .. W-7 / B-1 (DESIGN-CONTRADICT-RETURN r1.2): compare every subject in scope again, by queuing ordinary
    contradict jobs in one fixed order below the chain's jobs and the continuations; one committed step at a time, so
    --resume continues after the last cursor. Done = its jobs have run AND owed 0 AND partial 0 (--status)."""
    from sqlalchemy import text

    from km.common import tension_levers
    from km.graph.conflicts import sweep

    eng = _engine()
    if show:
        with eng.connect() as conn:
            conn.execute(text("BEGIN READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '120s'"))
            out = sweep.status(conn, tension_levers._process_toml())  # noqa: SLF001 - the process's km.toml
            conn.rollback()
        _echo(out)
        return
    if resume and (reason or partial_only):
        raise click.UsageError(
            "--resume continues a sweep as it was started: no --reason, no --partial-only"
        )
    if not apply:
        with eng.connect() as conn:
            conn.execute(text("BEGIN READ ONLY"))
            n = sweep.scope_count(conn, partial_only=partial_only)
            conn.rollback()
        _echo(
            {
                "applied": False,
                "subjects": n,
                "jobs": -(-n // sweep.BATCH),
                "priority": sweep.PRIORITY,
            }
        )
        return
    try:
        with eng.begin() as conn:
            sid = (
                sweep.resume(conn)
                if resume
                else sweep.start(conn, reason=reason, actor=actor, partial_only=partial_only)
            )
        out = sweep.run(
            eng.begin, sid, jobs=jobs_per_step, beat=lambda o: click.echo(json.dumps(o), err=True)
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    _echo({"applied": True, **out})


@conflicts.command("gate")
@click.argument("cell", type=CELL)
@click.argument("kind", type=KIND)
@click.option("--lit/--dark", "lit", default=None)
@click.option("--actor", required=True)
@click.option("--reason", required=True)
@click.option(
    "--engine-root", default="", help="--lit: the weights root the certificate was read on."
)
@click.option("--card", default="", help="--lit: the sha or name of the reading that certifies.")
@click.option("--property-links", is_flag=True, help="--lit act: the link stratum was read (P-9).")
@click.option(
    "--small-supply-ruling", default=None, help="The owner ruling that lifts the two counts."
)
@click.option(
    "--mask-key",
    "mask_keys",
    multiple=True,
    help="--lit: a kind x languages key the reading covered (C-5, e.g. number:en-en); repeatable. None = none read.",
)
@click.option("--apply", is_flag=True)
def gate_cmd(
    cell: str,
    kind: str,
    lit: bool | None,
    actor: str,
    reason: str,
    engine_root: str,
    card: str,
    property_links: bool,
    small_supply_ruling: str | None,
    mask_keys: tuple[str, ...],
    apply: bool,
) -> None:
    """Light or darken one gate of one cell. Darkening hides at once what the gate had allowed."""
    from km.graph.conflicts import gates

    if lit is None:
        raise click.UsageError("name --lit or --dark")
    if lit and not card:
        raise click.UsageError("--lit names its reading with --card")

    if lit:
        try:
            reads = gates.normal_keys(cell, kind, mask_keys)
        except ValueError as exc:
            raise click.UsageError(str(exc)) from exc
        # L4: say what the gate will read, the silent empty list included
        click.echo(
            json.dumps(
                {"mask_keys": reads}
                if reads
                else {
                    "mask_keys": [],
                    "note": "no key read: under this gate"
                    " nothing is shown and the model sets nothing aside",
                }
            ),
            err=True,
        )

    def work(conn: Any) -> dict[str, Any]:
        if lit:
            gid = gates.light(
                conn,
                cell,
                kind,
                actor=actor,
                reason=reason,
                engine_root=engine_root,
                evidence={"card": card},
                property_links=property_links,
                small_supply_ruling=small_supply_ruling,
                mask_keys=mask_keys,
            )
            return {"gate_id": gid, "status": "lit"}
        gid, hidden = gates.darken(conn, cell, kind, actor=actor, reason=reason)
        return {"gate_id": gid, "status": "dark", "unshown": hidden}

    _run(apply, work)


if __name__ == "__main__":
    conflicts()
