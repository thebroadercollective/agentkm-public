"""``km graph subjects``: lane L2's operator commands (PLAN-W11DEL r1 AL-2.6: the sweep "as a function and a command through
L1's stub"; AL-2.1: the un-retire drill; AL-2.3: the reader census; DESIGN-KG 1.2 / REVIEW-L2-continuation m-5: a person's
promotion and the undo of a machine promotion, REVIEW-L2F F-10). Until lane L1 wires the group into ``km graph`` (the
fragment in lane L2's hand-back) it runs as ``python -m km.graph.subjects.commands``.

Every write names who asks and is dry unless ``--apply``; a dry run reads in a READ ONLY transaction (MIG.12). Output:
ids, counts and closed words, never a name or a text of the corpus."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import click

__all__ = ["subjects"]

_ACTOR = click.option("--actor", required=True, help="Who asks; on the audit row.")


def _engine() -> Any:
    from km.common.db import current_plane, make_engine

    if current_plane() != "corpus":
        raise click.ClickException(
            "retirement acts on the shared store (a personal store hard-deletes)"
        )
    return make_engine()


def _echo(obj: Any) -> None:
    click.echo(json.dumps(obj, indent=2, sort_keys=True, default=str))


def _result(got: Any) -> dict[str, Any]:
    return {
        "table": got.table,
        "counts": dict(got.counts),
        "ids": {k: list(v) for k, v in got.ids.items()},
    }


def _run(work: Callable[[], Any]) -> None:
    from km.graph.errors import ContractViolation

    try:
        _echo(work())
    except (ContractViolation, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc


@click.group("subjects")
def subjects() -> None:
    """Subject rows: retirement, the sweep and the reader census (K3 lane L2)."""


@subjects.command("sweep-unevidenced")
@_ACTOR
@click.option(
    "--apply", "apply_", is_flag=True, help="Retire them (needs [removal].retire_unevidenced on)."
)
@click.option(
    "--limit",
    type=click.IntRange(min=1),
    default=None,
    help="Read at most N candidates (with --apply: N a transaction, 500 when not given).",
)
@click.option(
    "--batches",
    type=click.IntRange(min=1),
    default=1,
    show_default=True,
    help="With --apply: run up to N transactions, each committed, until one retires nothing.",
)
def sweep_cmd(actor: str, apply_: bool, limit: int | None, batches: int) -> None:
    """The rows with no fact and no relation that no hook reached (AL-2.6): counted, or retired with --apply. Run it with
    the claim stages idle: --apply refuses while a chunk-scope re-extraction is in flight (its rows are not held), and
    one transaction retires at most 2,000 rows (REVIEW-L2-removal m-3: each row is one advisory lock)."""
    from sqlalchemy import text

    from km.graph.subjects.retire import REMAINING_LABEL, UNEVIDENCED_LABEL, sweep_unevidenced

    def work() -> dict[str, Any]:
        eng = _engine()
        if not apply_:
            with eng.connect() as conn, conn.begin():
                conn.execute(text("SET TRANSACTION READ ONLY"))
                return _result(sweep_unevidenced(conn, actor=actor, apply=False, limit=limit))
        out: dict[str, Any] = {"table": "entities", "counts": {}, "ids": {}, "batches": 0}
        for _ in range(batches):
            with eng.begin() as conn:
                got = _result(sweep_unevidenced(conn, actor=actor, apply=True, limit=limit))
            out["batches"] += 1
            for k, v in got["counts"].items():
                if k != REMAINING_LABEL:
                    out["counts"][k] = out["counts"].get(k, 0) + v
            out["counts"].pop(REMAINING_LABEL, None)  # the last batch's: what is left now
            if got["counts"].get(REMAINING_LABEL):
                out["counts"][REMAINING_LABEL] = got["counts"][REMAINING_LABEL]
            for k, v in got["ids"].items():
                out["ids"].setdefault(k, []).extend(v)
            if not got["counts"].get(UNEVIDENCED_LABEL):
                break
        return out

    _run(work)


@subjects.command("unretire")
@click.argument("entity_ids", nargs=-1, required=True)
@_ACTOR
@click.option(
    "--reason", default="entities.unretired", show_default=True, help="A label (table.what)."
)
@click.option(
    "--apply", "apply_", is_flag=True, help="Restore them; without it, nothing is written."
)
def unretire_cmd(entity_ids: tuple[str, ...], actor: str, reason: str, apply_: bool) -> None:
    """Restore retired rows exactly from their latest before-image (AL-2.1's drill). Dry: rolled back."""
    from km.graph.subjects.retire import unretire_entities

    def work() -> dict[str, Any]:
        with _engine().connect() as conn:
            tx = conn.begin()
            try:
                got = _result(unretire_entities(conn, entity_ids, actor=actor, reason=reason))
            except BaseException:
                tx.rollback()
                raise
            if apply_:
                tx.commit()
            else:
                tx.rollback()
            return {**got, "applied": apply_}

    _run(work)


@subjects.command("promote")
@click.argument("entity_ids", nargs=-1, required=True)
@_ACTOR
@click.option(
    "--reason", default="entities.promoted", show_default=True, help="A label (table.what)."
)
@click.option(
    "--apply", "apply_", is_flag=True, help="Promote them; without it, nothing is written."
)
def promote_cmd(entity_ids: tuple[str, ...], actor: str, reason: str, apply_: bool) -> None:
    """A PERSON's promotion of holder rows (DESIGN-KG 1.2; REVIEW-L2-continuation m-5): each is set on the entity road
    again from its latest demotion's before-image (alias rows, identifiers and vector exactly; one name row where it never
    had one), its page queued, and, while [graph].enabled is on, its documents' link stage queued. Admission then keeps
    it (a person's promotion stands). Works with the graph off (the way back of a demoted row after a rollback). Dry:
    rolled back."""
    from km.common.config import load_config
    from km.graph.contract.levers import graph_levers
    from km.graph.subjects.promote import promote_entities

    def work() -> dict[str, Any]:
        link = graph_levers(load_config().toml).enabled
        with _engine().connect() as conn:
            tx = conn.begin()
            try:
                got = _result(
                    promote_entities(conn, entity_ids, actor=actor, reason=reason, queue_link=link)
                )
            except BaseException:
                tx.rollback()
                raise
            if apply_:
                tx.commit()
            else:
                tx.rollback()
            return {**got, "applied": apply_, "link_queued": link}

    _run(work)


@subjects.command("unpromote")
@click.argument("audit_id", type=int)
@_ACTOR
@click.option(
    "--reason", default="entities.unpromoted", show_default=True, help="A label (table.what)."
)
@click.option("--apply", "apply_", is_flag=True, help="Undo it; without it, nothing is written.")
def unpromote_cmd(audit_id: int, actor: str, reason: str, apply_: bool) -> None:
    """A PERSON's undo of ADMISSION's promotion AUDIT_ID (its 'entity.promote' audit row; INV.03, REVIEW-L2F F-10):
    each row it promoted goes back to the holder it was, from that promotion's ledger row; a row a later act touched is
    left and counted. Admission then keeps it (a person's undo stands); `promote` undoes the undo. Dry: rolled back."""
    from km.common.config import load_config
    from km.graph.contract.levers import graph_levers
    from km.graph.subjects.promote import undo_promotion

    def work() -> dict[str, Any]:
        withdraw = graph_levers(load_config().toml).pages_withdraw_on_nonpublish
        with _engine().connect() as conn:
            tx = conn.begin()
            try:
                got = _result(
                    undo_promotion(
                        conn, audit_id, actor=actor, reason=reason, withdraw_pages=withdraw
                    )
                )
            except BaseException:
                tx.rollback()
                raise
            if apply_:
                tx.commit()
            else:
                tx.rollback()
            return {**got, "applied": apply_}

    _run(work)


@subjects.command("census")
def census_cmd() -> None:
    """The readers of subject rows of other lanes that do not carry the standing predicate yet (AL-2.3, AL-2.4). Exit
    3 while one waits: the automatic retirement refuses until none does."""
    from km.graph.subjects.census import pending

    waiting = pending()
    _echo({"waiting": list(waiting)})
    if waiting:
        raise SystemExit(3)


@subjects.command("rev11-read")
@click.option(
    "--expect-db", required=True, help="The CLONE's database name; the read refuses any other."
)
@click.option(
    "--test-set",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="A file of document ids, one a line (PLAN-W11DEL r0 4.3's stated test set).",
)
@click.option("--timeout-s", type=click.IntRange(min=1), default=600, show_default=True)
def rev11_cmd(expect_db: str, test_set: str | None, timeout_s: int) -> None:
    """AL-2.9's REV.11 read, BEFORE [removal].retire_unevidenced goes on, on a clone: counts only (READ ONLY)."""
    from pathlib import Path

    from sqlalchemy import text

    from km.graph.subjects.rev11 import REFUSED_DATABASES, retire_read

    if expect_db in REFUSED_DATABASES:
        raise click.ClickException("the read is for a clone: name the clone's database")
    docs = (
        [ln.strip() for ln in Path(test_set).read_text(encoding="utf-8").splitlines() if ln.strip()]
        if test_set
        else []
    )

    def work() -> dict[str, Any]:
        with _engine().connect() as conn, conn.begin():
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(
                text("SELECT set_config('statement_timeout', :t, true)"), {"t": f"{timeout_s}s"}
            )
            got = conn.execute(text("SELECT current_database()")).scalar_one()
            if got != expect_db:
                raise click.ClickException("connected to another database than --expect-db")
            return {"database": got, "counts": retire_read(conn, test_set=docs)}

    _run(work)


if __name__ == "__main__":
    subjects()
