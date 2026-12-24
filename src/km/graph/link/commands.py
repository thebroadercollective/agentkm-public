"""`km adjudicate link ...`: the link stage's operator surface (DESIGN-KG r1.6 1.5.6). Ids, counts and labels only: no name.

status    each cell: its mode, its gate, why the stage would not apply there now, its merges in force, its rows by kind
pins      the scoring sha and, with --read-root, the root the engines report now: what a gate row names
light     light one cell's gate (a controller's act with its D-row; the levers are km.toml's, not this command's);
          refused where its scoring sha or model is not the stage's of today
dark      darken it: the kill switch
reverse   darken one cell and take back every merge of it in force
detach    take back ONE join by equal spelling: one document's part of a thing under one name, or chosen passages of it
apply-log apply a cell's logged decisions; a pair whose evidence changed since is left open
recheck-open ask only for decisions still missing in one cell; dry unless --apply
run       the whole store through the stage, in the fixed order
fresh     a scratch copy forgets every machine decision (refused by name on any other database: E-13)"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import click
from sqlalchemy import text

from km.graph.contract.vocab import GATE_BASES, MERGE_CELLS
from km.graph.link.ledger import (
    COMMITTED_SQL,
    REFUSED_ROW_SQL,
    REPLACED_ROW_SQL,
    SET_ASIDE_ROW_SQL,
    UNHEARD_ROW_SQL,
)

__all__ = ["link"]

_CELL = click.option("--cell", type=click.Choice(MERGE_CELLS), required=True)
_WHO = click.option("--actor", required=True, help="Who acts: it stands in the audit trail.")
_WHY = click.option("--reason", required=True, help="Why: the only durable record of it.")
_APPLY = click.option("--apply", "apply_", is_flag=True, help="write (default: say what stands)")


def _engine() -> Any:
    from km.common.db import make_engine

    return make_engine()


def _toml() -> dict[str, Any]:
    """The effective view the workers read, so that a command and the stage see one set of levers."""
    from km.common.config import effective_config, load_config

    with _engine().connect() as conn:
        return effective_config(conn, load_config().toml)


def _echo(value: Any) -> None:
    click.echo(json.dumps(value, indent=1, ensure_ascii=False, default=str))


@click.group("link")
def link() -> None:
    """The link stage's cells: which merge by machine, on what, and taking it back."""


_DONE = COMMITTED_SQL.format("d.")
_IN_FORCE_SQL = text(
    "SELECT cell, count(*) FILTER (WHERE merge_audit_id IS NOT NULL AND reverted_audit_id IS NULL) AS merged,"
    " count(*) FILTER (WHERE merge_audit_id IS NOT NULL AND reverted_audit_id IS NOT NULL) AS taken_back,"
    # D-3155 (REVIEW-unheard m3, m-a): a marked split and an answer the commit only logged are no decided answers;
    # the seven kinds are disjoint and together every row of the plane; REVIEW prescreen m1: a marked split is open work
    # only while it is the newest row of its key
    f" count(*) FILTER (WHERE veto IS NULL AND NOT {UNHEARD_ROW_SQL} AND NOT {REFUSED_ROW_SQL}"
    f" AND NOT {SET_ASIDE_ROW_SQL} AND {_DONE}) AS decided,"
    f" count(*) FILTER (WHERE veto IS NULL AND {SET_ASIDE_ROW_SQL} AND NOT {UNHEARD_ROW_SQL}"
    f" AND NOT {REFUSED_ROW_SQL} AND {_DONE}) AS set_aside,"
    f" count(*) FILTER (WHERE veto IS NULL AND {UNHEARD_ROW_SQL} AND NOT {REPLACED_ROW_SQL} AND {_DONE}) AS unheard,"
    f" count(*) FILTER (WHERE veto IS NULL AND {UNHEARD_ROW_SQL} AND {REPLACED_ROW_SQL} AND {_DONE}) AS unheard_replaced,"
    f" count(*) FILTER (WHERE veto IS NULL AND {REFUSED_ROW_SQL}) AS refused_at_commit,"
    f" count(*) FILTER (WHERE NOT ({_DONE})) AS not_committed,"
    " count(*) FILTER (WHERE veto IS NOT NULL) AS vetoed"
    # a person's record (OI-1278) is no decision of the plane
    " FROM km.link_decisions d WHERE mode <> 'person' GROUP BY cell"
)

#: what the status's counts are, printed with them (D-3155)
COUNTS_SAY = (
    "decided: the plane's answers the commit took (no veto), a split marked unheard and an answer the commit only logged"
    " and a pair set aside left out; set_aside: pairs only the vectors proposed that the short first question ended"
    " ([graph.link].short), recorded as unsure and not open: a document that proposes one asks it afresh; unheard: splits marked unheard that are still the newest row of their key (the row the cache reads for"
    " the same evidence, cell, names, scoring plane and root), open work that recheck-open and the ingest's own read of"
    " its open pairs (km.graph.link.reask) ask again (D-3076); the"
    " open count itself is the census's (km status --open-pairs, recheck-open), which reads each pair's evidence as it stands now;"
    " unheard_replaced: splits marked unheard that a later row of their key replaced (recheck-open's answer, or a split"
    " marked again: n rechecks leave n rows), no open work; refused_at_commit: fresh answers the commit did not act on"
    " (a veto at the commit, a join not made, a person's act, a row gone, moved or keyless), logged so that a replay"
    " finds them (D-3075); a later commit that takes one from the log and acts on it makes a decided answer of the row"
    " itself, or, where that row cannot stand for the pair (imported, its sides not today's two rows, a merge already"
    " on it), of the copy it writes (ledger.local_row): the original keeps its note, so that key counts once refused"
    " and once decided; rows logged before that note (D-3155) count as decided; not_committed:"
    " answers a re-ask batch wrote down between its rounds and has not committed (it runs, was stopped, or failed): nothing"
    " is done on them, and the next batch that asks the same question takes them (OI-1368); one whose question does not"
    " come again (its passage was removed, the pair was joined or settled by code meanwhile, its cell went dark or its"
    " model changed) keeps the mark, means nothing, and is deleted by the"
    " first read of the open pairs that finds none to ask; vetoed: code's"
    " refusals. Every row of the plane is in one of the seven."
)


@link.command("status")
def status_cmd() -> None:
    """Read only. `refused`: why the stage would not apply a decision it made now, with today's scoring sha on the model
    STATED now (OI-1363); `serve`: why it would not even ask (no model is stated for an endpoint, or its door refuses)."""
    from km.graph.link.cells import read_gates, refused_now, stated, switches
    from km.graph.link.decide import configure

    toml = _toml()
    on, serve = switches(toml), configure(toml)
    now = stated(serve)
    from km.graph.subjects.listed import OWED_COUNT

    with _engine().connect() as conn:
        gates = read_gates(conn)
        counts = {r.cell: r for r in conn.execute(_IN_FORCE_SQL)}
        owed = conn.execute(OWED_COUNT).scalar_one()
    out = []
    for cell in MERGE_CELLS:
        g, n = gates.get(cell), counts.get(cell)
        out.append(
            {
                "cell": cell,
                "mode": on.levers.merge_cells[cell].mode,
                "gate": "dark" if g is None else f"lit:{g.basis}",
                "refused": refused_now(cell, g, on, serve.scoring_sha, now),
                "decided": 0 if n is None else n.decided,
                "set_aside": 0 if n is None else n.set_aside,
                "unheard": 0 if n is None else n.unheard,
                "unheard_replaced": 0 if n is None else n.unheard_replaced,
                "refused_at_commit": 0 if n is None else n.refused_at_commit,
                "not_committed": 0 if n is None else n.not_committed,
                "vetoed": 0 if n is None else n.vetoed,
                "merges_in_force": 0 if n is None else n.merged,
                "merges_taken_back": 0 if n is None else n.taken_back,
            }
        )
    _echo(
        {
            "graph_enabled": on.levers.enabled,
            "scoring_sha": serve.scoring_sha,
            "stated_models": dict(now.roots),
            "serve": now.problem,
            "counts_say": COUNTS_SAY,
            "cells": out,
            # OI-1299: documents whose link commit left listed-only work (a busy holder) to `km graph attach-listed`
            "listed_sweep_owed_documents": owed,
        }
    )


@link.command("pins")
@click.option(
    "--read-root", is_flag=True, help="ask the engines which root they serve (INV.03b's door)"
)
def pins_cmd(read_root: bool) -> None:
    """What a gate row names. With --read-root an unreadable or unpermitted root refuses, as the stage does."""
    from km.graph.errors import ServeRootUnreadable
    from km.graph.link.decide import configure

    serve = configure(_toml())
    try:
        roots = dict(serve.screened().roots) if read_root else None
    except (ValueError, ServeRootUnreadable) as exc:
        raise click.ClickException(str(exc)) from exc
    _echo(
        {"scoring_sha": serve.scoring_sha, "endpoints": list(serve.cfg.endpoints), "roots": roots}
    )


@link.command("light")
@_CELL
@click.option("--basis", type=click.Choice(GATE_BASES), required=True)
@click.option("--scoring-sha", required=True, help="the scoring sha the cell's reading ran under")
@click.option("--engine-root", required=True, help="the root it ran on")
@click.option("--reading", "readings", multiple=True, required=True, help="a reading's id; repeat")
@click.option("--d-row", required=True, help="the D-row that records this act")
@click.option(
    "--allow-other-serve",
    "other_serve",
    is_flag=True,
    help="light it although the scoring sha or the model is not today's: the stage then only logs",
)
@_WHO
@_WHY
def light_cmd(  # noqa: PLR0913 - every option is one term of the gate row
    cell: str,
    basis: str,
    scoring_sha: str,
    engine_root: str,
    readings: tuple[str, ...],
    d_row: str,
    other_serve: bool,
    actor: str,
    reason: str,
) -> None:
    """Light one cell's gate. It applies nothing by itself: the cell's mode and the owner's switches are km.toml's.

    REFUSED (OI-1363) where the stage would not take the gate: its scoring sha is not today's, or its engine root is not
    the model stated for the stage's endpoints. --allow-other-serve lights it all the same, and the reason says so. With no
    model stated nothing is lit, flag or not. `refused` in the answer is what the stage says of the cell now."""
    from km.graph.errors import ContractViolation
    from km.graph.link.cells import (
        CellGate,
        gate_mismatch,
        light,
        read_gates,
        refused_now,
        stated,
        switches,
    )
    from km.graph.link.decide import configure

    toml = _toml()
    serve = configure(toml)
    now = stated(serve)
    if now.problem == "model_not_stated":
        raise click.ClickException(f"{cell}: no model is stated for the stage's serve: {now.says}")
    try:
        with _engine().begin() as conn, conn.begin_nested():
            if other_serve:
                asked = CellGate(cell, 0, basis, scoring_sha, engine_root, readings)
                why = gate_mismatch(cell, asked, serve.scoring_sha, now)
                reason = f"{reason} [--allow-other-serve: {why or 'no mismatch'}]"
            gate = light(
                conn,
                cell,
                basis=basis,
                scoring_sha=scoring_sha,
                engine_root=engine_root,
                reading_ids=readings,
                d_row=d_row,
                actor=actor,
                reason=reason,
            )
            lit = read_gates(conn).get(cell)
            why = gate_mismatch(cell, lit, serve.scoring_sha, now)
            if why is not None and not other_serve:
                raise ContractViolation(  # rolls the row back
                    f"{cell}: the link stage would not take this gate ({why}). Today's scoring sha is"
                    f" {serve.scoring_sha}; stated: {dict(now.roots) or now.says}. Nothing is lit"
                    " (--allow-other-serve lights it all the same)"
                )
            refused = refused_now(cell, lit, switches(toml), serve.scoring_sha, now)
    except ContractViolation as exc:
        raise click.ClickException(str(exc)) from exc
    _echo({"cell": cell, "gate_id": gate, "status": "lit", "basis": basis, "refused": refused})


@link.command("dark")
@_CELL
@_WHO
@_WHY
def dark_cmd(cell: str, actor: str, reason: str) -> None:
    """The kill switch of one cell: it waits for the merges under way and stops every later one."""
    from km.graph.link.cells import darken

    with _engine().begin() as conn:
        gate = darken(conn, cell, actor=actor, reason=reason)
    _echo({"cell": cell, "gate_id": gate, "status": "dark"})


@link.command("reverse")
@_CELL
@_WHO
@_WHY
@_APPLY
def reverse_cmd(cell: str, actor: str, reason: str, apply_: bool) -> None:
    """Darken one cell and undo its merges in force, newest first; run again, it goes on where it stopped."""
    from km.graph.link.reverse import reverse_cell

    if not apply_:
        with _engine().connect() as conn:
            n = next((r.merged for r in conn.execute(_IN_FORCE_SQL) if r.cell == cell), 0)
        _echo({"cell": cell, "dry_run": True, "merges_in_force": n})
        return
    out = reverse_cell(_engine(), cell, actor=actor, reason=reason, toml=_toml())
    _echo({"cell": cell, "counts": dict(out.counts), "left_decision_ids": out.left})


#: the names under which the document's mentions are bound to the thing
_NAMES_SQL = text(
    "SELECT DISTINCT language, name_key FROM km.entity_mentions WHERE entity_id = :e AND doc_id = :d AND name_key <> ''"
)

_ASKED_SQL = text(
    "SELECT EXISTS (SELECT 1 FROM km.entities WHERE entity_id = :e) AS thing,"
    " EXISTS (SELECT 1 FROM km.documents WHERE doc_id = :d) AS doc"
)
_FACTS_SQL = text("SELECT count(*) FROM km.claims WHERE entity_id = :e")


@link.command("detach")
@click.option("--entity", type=click.UUID, required=True, help="the thing the name was joined to")
@click.option("--doc", type=click.UUID, required=True, help="the document whose part leaves it")
@click.option("--name", help="the name, where the document has several for the thing")
@click.option("--language", help="its language code, where one name stands in two")
@click.option(
    "--passage",
    "passages",
    type=click.UUID,
    multiple=True,
    metavar="CHUNK_ID",
    help="only what this passage says; may be repeated (default: the whole document)",
)
@_WHO
@_WHY
@_APPLY
def detach_cmd(
    entity: UUID,
    doc: UUID,
    name: str | None,
    language: str | None,
    passages: tuple[UUID, ...],
    actor: str,
    reason: str,
    apply_: bool,
) -> None:
    """Take back ONE join by equal spelling: what one document says of the thing under one name moves to a new thing.
    The reason is kept as it is typed: ids and grounds, no text of the corpus.

    The person's "these two differ" is recorded with it, so that no machine joins them again. Without --apply the act is
    made and rolled back, and what would move is told, with the passages of the document that hold the name for the thing:
    their ids, their places in it and how much each holds.

    --passage takes out some of them and leaves the others, for a document that uses one name for two things. Uses of the name
    in ONE passage stay together: a passage goes whole. A passage that only lists the name can be chosen too (the dry run
    shows `facts: 0` for it): a thing made of such passages alone has no fact.

    THE CHOICE DOES NOT OUTLIVE A LATER READING of the document (a re-ingest, or a resolve or relate after a new extraction,
    be it of one passage): every use of one spelling then goes to ONE thing, a new one or one of the two, with the facts that
    are read again. One spelling means: after cleaning, upper and lower case alike. If the whole document was read again all its
    facts are there too, and a second detach makes the split again. If only a part was, the other facts stay where they were,
    and the things have to be merged by a person first.

    Where the document's uses of the name are on BOTH things after the act, the record reads WIDE: it cannot say which use is
    whose, so the machine joins NO two things by that name, in any document, until the record is lifted. Where the choice
    took all of the document's uses, or the whole document left, the record keeps only the two apart.

    There is NO command that undoes a detach: `km graph distinct revoke` lifts the record, so that the machine MAY join the
    two again; it moves nothing back. Refused: a part that is all the thing has; a document with a job running; with --passage
    also a document with a job queued up to and including relate, which would undo the choice. A relation whose passage names
    the thing by another name too stays with the thing. A person's detach stands against a rebuild of the store, as his other
    acts do."""
    from km.claims.adjudication.actors import is_human_actor
    from km.common.db import current_plane
    from km.graph.contract.name_key import name_key
    from km.graph.errors import ContractViolation
    from km.graph.link.apply import IdentityFlags
    from km.graph.rebuild.driver import unfinished_runs
    from km.graph.subjects.detach import detach, passages_of, refuse_while_read

    if current_plane() != "corpus":
        raise click.ClickException("a detach acts on the shared store only")
    if not is_human_actor(actor) or not reason.strip():
        raise click.ClickException("a detach is a person's act, with his reason")
    flags = IdentityFlags.read(_toml())
    if flags.graph is None or not flags.graph.enabled:
        raise click.ClickException("[graph].enabled is off")
    engine = _engine()
    with engine.begin() if apply_ else engine.connect() as conn:
        asked = conn.execute(_ASKED_SQL, {"e": entity, "d": doc}).one()
        if not asked.thing:
            raise click.ClickException("no such thing (--entity)")
        if not asked.doc:
            raise click.ClickException("no such document (--doc)")
        if unfinished_runs(conn):
            raise click.ClickException("a rebuild of this store has not finished")
        try:  # at once; detach() asks again once it holds the thing
            refuse_while_read(conn, doc, chosen=bool(passages))
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        keys = [
            (r.language, r.name_key)
            for r in conn.execute(_NAMES_SQL, {"e": entity, "d": doc})
            if (name is None or r.name_key == name_key(name)) and language in (None, r.language)
        ]
        if len(keys) != 1:
            raise click.ClickException(
                f"{len(keys)} names of the document on this thing fit: --name and --language say which one"
            )
        choice = {} if apply_ else {"passages": passages_of(conn, entity, doc, keys[0])}
        act = conn.begin_nested()
        try:
            got = detach(
                conn,
                entity,
                doc,
                keys[0],
                actor=actor,
                by="person",
                graph=flags.graph,
                reason=reason,
                passages=passages or None,
                **flags.kw(),
            )
            if got.new_id is None:
                raise ValueError("nothing moved: the names were taken elsewhere meanwhile")
            left = conn.execute(_FACTS_SQL, {"e": entity}).scalar_one()
        except (ContractViolation, ValueError) as exc:
            act.rollback()
            if choice:  # the whole is refused where a part may go: he still has to see what there is to choose
                _echo({"applied": False, "entity_id": entity, "doc_id": doc} | choice)
            raise click.ClickException(str(exc)) from exc
        act.commit() if apply_ else act.rollback()
    out = {
        "applied": apply_,
        "entity_id": entity,
        "doc_id": doc,
        "mentions": got.mentions,
        "claim_ids": got.claim_ids,
        "relation_ids": got.relation_ids,
        "claims_left": left,
        **choice,
    }
    _echo(out | ({"new_entity_id": got.new_id, "audit_id": got.audit_id} if apply_ else {}))


@link.command("apply-log")
@_CELL
def apply_log_cmd(cell: str) -> None:
    """Apply a cell's logged decisions (a shadow cell that read MET), while [graph].enabled is on. No model is asked."""
    from km.graph.contract.levers import graph_levers
    from km.graph.link.run import apply_cell_from_log

    toml = _toml()
    # the stage and `run` ask it too: no command merges behind the lever
    if not graph_levers(toml).enabled:
        raise click.ClickException("[graph].enabled is off")
    _echo(apply_cell_from_log(_engine(), cell, toml=toml))


@link.command("recheck-open")
@_CELL
@click.option(
    "--limit", type=click.IntRange(min=1), help="At most this many OPEN pairs, oldest first."
)
@_APPLY
def recheck_open_cmd(cell: str, limit: int | None, apply_: bool) -> None:
    """Dry by default: count only. --apply requires --limit to bound one gated commit.

    Age is since the oldest proposal. still_open counts the whole cell, including unselected pairs.
    """
    from km.graph.contract.levers import graph_levers
    from km.graph.errors import ServeRootUnreadable
    from km.graph.link.open_pairs import recheck_open

    if apply_ and limit is None:
        raise click.UsageError("--apply requires --limit to bound the gate lock's scope")
    toml = _toml()
    if not graph_levers(toml).enabled:
        raise click.ClickException("[graph].enabled is off")
    client = None
    if apply_:
        from km.common import gateway_ledger
        from km.common.llm import LLMClient

        client = LLMClient(purpose=gateway_ledger.PURPOSE_GRAPH_LINK)
    try:
        result = recheck_open(_engine(), cell, toml=toml, llm=client, limit=limit)
        _echo(result)
        if result.get("refused"):
            raise click.exceptions.Exit(1)
    except (ValueError, ServeRootUnreadable) as exc:
        raise click.ClickException(str(exc)) from exc


@link.command("run")
def run_cmd() -> None:
    """Every document through the stage, in the fixed order (ingested_at, doc_id), while [graph].enabled is on."""
    from km.common import gateway_ledger
    from km.common.llm import LLMClient
    from km.graph.contract.levers import graph_levers
    from km.graph.link.run import link_store

    toml = _toml()
    if not graph_levers(toml).enabled:
        raise click.ClickException("[graph].enabled is off")
    _echo(
        link_store(
            _engine(),
            toml=toml,
            llm=LLMClient(purpose=gateway_ledger.PURPOSE_GRAPH_LINK),
            log=lambda m: click.echo(m, err=True),
        )
    )


@link.command("fresh")
@_WHO
@_WHY
def fresh_cmd(actor: str, reason: str) -> None:
    """A scratch copy forgets every machine decision, so that a rebuild of it asks everything again. REFUSED BEFORE ANY
    CONNECTION (E-13; the K3 tools' guard): an unset KM_DATABASE_URL (never the /etc/km/env fallback, whose DSN is
    production km: km.common.config.driver_dsn) and a database name km.graph.link.run.fresh_refusals refuses; then
    start_fresh reads current_database() and refuses again by the same rule."""
    from km.common.config import DsnRefused, driver_dsn, dsn_database
    from km.graph.errors import ContractViolation
    from km.graph.link.run import fresh_refusals, start_fresh

    try:
        name = dsn_database(driver_dsn()) or ""
    except DsnRefused as exc:
        raise click.ClickException(f"REFUSED: {exc}") from exc
    refused = fresh_refusals(name)
    if refused:
        raise click.ClickException(f"REFUSED: a fresh start on {name!r}: {', '.join(refused)}")
    try:
        with _engine().begin() as conn:
            _echo(start_fresh(conn, actor=actor, reason=reason))
    except ContractViolation as exc:
        raise click.ClickException(str(exc)) from exc
