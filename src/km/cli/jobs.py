"""`km jobs requeue` — OI-481 (a): the audited, dry-run-default re-queue command (PREEF P4);
`km jobs hold` / `km jobs release` — R-122-32 (plan OUTAGE Row 2 (H)): the audited, reversible,
dry-run-default operator hold of a document over km.orchestrator.hold.

DRY RUN BY DEFAULT, inside a READ ONLY transaction (Postgres refuses any write on that path).
`--apply` takes the A3 transition on the selected FAILED rows plus ONE `km.audit_log` row
(action `jobs.requeue`) in ONE transaction with an in-transaction post-state assert.

A3 remains the OWNER's act (R-118-17): this command is the instrument, never a delegation.

A HELD document's selected failed jobs are LISTED by the requeue dry run (never a refusal):
after the transition they sit queued and are not claimed until `km jobs release`.

`km jobs hold` / `km jobs release` (--doc-id --reason [--actor] [--apply]): DRY RUN by default
(a READ ONLY transaction; exit 0, nothing written); `--apply` writes the hold row (or its DELETE)
+ ONE `km.audit_log` row (`jobs.hold` / `jobs.release`) with hold.py's in-transaction post-state
asserts. Neither touches attempts or outage_requeues (no penalty). No dispatcher check: a hold is
safe in every engine state. `--actor` defaults to $USER.

Exit codes: 0 = dry run clear / applied; 2 = a refusal holds (requeue: empty selection, a running
conflict, the dispatcher unreadable / wrong phase / an engine of the stage's capability DOWN or
stalled; hold / release: unknown document, a double hold, the release of an unheld document, an
empty --reason, no actor) or the apply did not land — nothing written; click usage errors also
exit 2.
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import datetime
from typing import Any

import click
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from km.common.config import Config, load_config, system_phase
from km.common.db import make_engine
from km.dispatch.client import control_root
from km.dispatch.status import fetch_status
from km.orchestrator import hold
from km.orchestrator import requeue as rq


def _engine_capabilities(cfg: Config) -> dict[str, str]:
    """Engine name -> capability from km.toml (the /status snapshot does not carry it)."""
    from km.dispatch.config import load_dispatch

    dc = load_dispatch(cfg)
    return {name: spec.capability for name, spec in dc.engines.items()}


def _begin_read_only(conn: Connection) -> None:
    """First statements of the dry-run transaction: READ ONLY + a statement timeout (rule 39)."""
    conn.execute(text("SET TRANSACTION READ ONLY"))
    conn.execute(text("SET LOCAL statement_timeout = '30s'"))


def _ts(_ctx: Any, param: click.Parameter, value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError as exc:
        raise click.BadParameter(f"not ISO 8601: {value!r}") from exc
    if dt.tzinfo is None:
        raise click.BadParameter(f"{param.name}: a timezone is required (e.g. +00:00)")
    return dt


def _print_plan(plan: rq.Plan) -> None:
    click.echo(
        f"selected {len(plan.take)} failed job(s) in stage {plan.scope.stage!r}: "
        f"{json.dumps(rq.summarise(plan.take))}"
    )
    for r in plan.take:
        click.echo(
            f"  take  job {r.job_id} doc {r.doc_id} reason_code {r.reason_code!r}"
            f" attempts {r.attempts} outage_requeues {r.outage_requeues}"
            f" finished_at {r.finished_at}"
        )
    for line in rq.held_lines(plan):
        click.echo(line)
    click.echo(
        f"left {len(plan.leave)} failed job(s) for the owner: {json.dumps(rq.summarise(plan.leave))}"
    )
    for r in plan.leave:
        click.echo(
            f"  leave job {r.job_id} ({r.stage}) reason_code {r.reason_code!r}"
            f" attempts {r.attempts} outage_requeues {r.outage_requeues}"
        )


@click.group()
def jobs() -> None:
    """Job-queue operator acts (OI-481 requeue; R-122-32 hold / release)."""


@jobs.command("requeue")
@click.option("--stage", required=True, help="The stage whose failed jobs are re-queued.")
@click.option(
    "--reason-code",
    "reason_codes",
    multiple=True,
    required=True,
    help="Failed reason_code(s) to select (repeatable), e.g. DispatchGroupDown.",
)
@click.option("--finished-from", callback=_ts, help="Window start on finished_at (ISO 8601 + tz).")
@click.option("--finished-to", callback=_ts, help="Window end on finished_at (ISO 8601 + tz).")
@click.option("--job-id", "job_ids", multiple=True, type=int, help="Narrow to these job ids.")
@click.option("--actor", required=True, help="Human actor for the audit trail (invariant 3).")
@click.option("--reason", required=True, help="Why — the diagnosed, remediated mechanism.")
@click.option(
    "--dispatch-url",
    default=None,
    help=(
        "Dispatcher URL (default: KM_DISPATCH_URL); /status is read at its control root. Note:"
        " km-dispatch is socket-activated, so this GET — dry run included — STARTS a stopped"
        " km-dispatch.service."
    ),
)
@click.option("--apply", "apply_", is_flag=True, help="Write (default is a read-only dry run).")
def requeue_cmd(
    stage: str,
    reason_codes: tuple[str, ...],
    finished_from: datetime | None,
    finished_to: datetime | None,
    job_ids: tuple[int, ...],
    actor: str,
    reason: str,
    dispatch_url: str | None,
    apply_: bool,
) -> None:
    """Re-queue FAILED jobs of one stage that share a diagnosed mechanism (A3 is the owner's act,
    R-118-17). Dry run by default; `--apply` writes the transition + ONE audit row.

    For a stage with a model capability, the dry run too GETs the dispatcher's /status; km-dispatch
    is socket-activated, so with km-dispatch.service stopped that GET starts it."""
    cfg = load_config()
    phase = system_phase(cfg)
    scope = rq.Scope(
        stage=stage,
        reason_codes=tuple(reason_codes),
        finished_from=finished_from,
        finished_to=finished_to,
        job_ids=tuple(job_ids),
    )
    mode = "APPLY" if apply_ else "DRY RUN"
    click.echo(f"km jobs requeue — {mode} (A3 is the owner's act, R-118-17)")

    # Dispatcher first: it holds no DB lock.
    caps_needed = rq.capabilities_for_stage(stage, phase)
    url = dispatch_url or cfg.dispatch_url
    snap = None
    if caps_needed:
        if url:
            snap = fetch_status(control_root(url))
        engine_caps = _engine_capabilities(cfg)
    else:
        engine_caps = {}
    d_refusals, evidence = rq.dispatch_refusals(
        snap, stage=stage, phase=phase, engine_capabilities=engine_caps
    )
    evidence["dispatch_url"] = control_root(url) if url else None

    engine = make_engine(cfg)
    with engine.connect() as conn:
        with conn.begin() as txn:
            if apply_:
                conn.execute(text("SET LOCAL statement_timeout = '30s'"))
            else:
                _begin_read_only(conn)
            db = conn.execute(text("SELECT current_database()")).scalar_one()
            click.echo(f"database {db} · phase {phase} · dispatcher {evidence['engine_check']}")
            plan = rq.plan_requeue(conn, scope, lock=apply_)
            _print_plan(plan)
            refusals = rq.plan_refusals(plan) + d_refusals
            for msg in refusals:
                click.echo(f"REFUSE: {msg}")
            if refusals:
                txn.rollback()
                click.echo("nothing written")
                sys.exit(2)
            if not apply_:
                txn.rollback()
                click.echo("dry run — nothing written; re-run with --apply to write")
                return
            try:
                audit_id = rq.apply_requeue(
                    conn, plan, actor=actor, reason=reason, dispatch_evidence=evidence
                )
            except (rq.RequeueRefused, rq.RequeueError) as exc:
                txn.rollback()
                click.echo(f"REFUSE: {exc} — rolled back, nothing written")
                sys.exit(2)
    click.echo(f"applied: {len(plan.take)} job(s) re-queued in {db} (audit id {audit_id})")


# ---------------------------------------------------------------------------------------------
# km jobs hold / km jobs release — R-122-32 (plan OUTAGE Row 2 (H)) over km.orchestrator.hold
# ---------------------------------------------------------------------------------------------


def _hold_act(act: str, doc_id: uuid.UUID, reason: str, actor: str | None, apply_: bool) -> None:
    """The shared body: plan (refusals) -> print -> dry-run rollback | apply on ONE transaction."""
    who = actor if actor is not None else os.environ.get("USER", "")
    mode = "APPLY" if apply_ else "DRY RUN"
    click.echo(f"km jobs {act} — {mode} (R-122-32: an audited, reversible operator act)")
    if not str(who).strip():
        click.echo(
            "REFUSE: no actor: pass --actor (or set $USER) — every hold and release records who"
        )
        click.echo("nothing written")
        sys.exit(2)
    cfg = load_config()
    phase = system_phase(cfg)
    plan_fn = hold.plan_hold if act == "hold" else hold.plan_release
    apply_fn = hold.apply_hold if act == "hold" else hold.apply_release
    engine = make_engine(cfg)
    with engine.connect() as conn:
        with conn.begin() as txn:
            if apply_:
                conn.execute(text("SET LOCAL statement_timeout = '30s'"))
            else:
                _begin_read_only(conn)
            db = conn.execute(text("SELECT current_database()")).scalar_one()
            click.echo(f"database {db} · phase {phase}")
            try:
                plan = plan_fn(conn, doc_id, reason=reason, actor=who, system_phase=phase)
            except hold.HoldRefused as exc:
                txn.rollback()
                click.echo(f"REFUSE: {exc}")
                click.echo("nothing written")
                sys.exit(2)
            for line in plan.lines():
                click.echo(line)
            if plan.hold is not None:
                click.echo(
                    f"  open hold: audit id {plan.hold['audit_id']}, held_at {plan.hold['held_at']},"
                    f" actor {plan.hold['actor']}, reason {plan.hold['reason']!r}"
                )
            if not apply_:
                txn.rollback()
                click.echo("dry run — nothing written; re-run with --apply to write")
                return
            try:
                audit_id = apply_fn(conn, plan)
            except hold.HoldRefused as exc:
                txn.rollback()
                click.echo(f"REFUSE: {exc} — rolled back, nothing written")
                sys.exit(2)
            except IntegrityError as exc:
                # A racing hold of the same document: its row was uncommitted at our re-plan and
                # committed while our INSERT waited on the primary key (review MINOR-1). Any other
                # integrity failure is not ours to name — re-raised (the transaction rolls back).
                diag = getattr(exc.orig, "diag", None)
                if getattr(diag, "constraint_name", None) != hold.HOLD_PK_CONSTRAINT:
                    raise
                txn.rollback()
                click.echo(
                    f"REFUSE: document {plan.doc_id} was held by another act while this one ran"
                    " — rolled back, nothing written"
                )
                sys.exit(2)
    if act == "hold":
        click.echo(
            f"held: document {plan.doc_id} in {db} (audit id {audit_id}); its jobs are not claimed"
            f" until km jobs release --doc-id {plan.doc_id} --reason ..."
        )
    else:
        click.echo(
            f"released: document {plan.doc_id} in {db} (audit id {audit_id}); its jobs resume with"
            " attempts and outage_requeues unchanged"
        )


_DOC_ID_OPT = click.option(
    "--doc-id", "doc_id", type=click.UUID, required=True, help="The document (km.documents.doc_id)."
)
_ACTOR_OPT = click.option(
    "--actor", default=None, help="Human actor for the audit trail (default: $USER)."
)
_APPLY_OPT = click.option(
    "--apply", "apply_", is_flag=True, help="Write (default is a read-only dry run)."
)


@jobs.command("hold")
@_DOC_ID_OPT
@click.option("--reason", required=True, help="Why the document is held (recorded).")
@_ACTOR_OPT
@_APPLY_OPT
def hold_cmd(doc_id: uuid.UUID, reason: str, actor: str | None, apply_: bool) -> None:
    """HOLD a document: its jobs are not claimed while it is held (R-122-32). A running job's
    current claim continues; the hold takes effect at its next claim. Never touches attempts or
    outage_requeues. Dry run by default; `--apply` writes the hold + ONE `jobs.hold` audit row."""
    _hold_act("hold", doc_id, reason, actor, apply_)


@jobs.command("release")
@_DOC_ID_OPT
@click.option("--reason", required=True, help="Why the hold is released (recorded).")
@_ACTOR_OPT
@_APPLY_OPT
def release_cmd(doc_id: uuid.UUID, reason: str, actor: str | None, apply_: bool) -> None:
    """RELEASE a held document: its jobs resume with NO penalty (attempts and outage_requeues
    unchanged). The dry run WARNS when [system].phase differs from the hold's. Dry run by default;
    `--apply` deletes the hold + writes ONE `jobs.release` audit row."""
    _hold_act("release", doc_id, reason, actor, apply_)
