"""`km retrieval keyword-languages propose|approve` — R-110-17 (b') onboarding (session 111, lane r2 row 4).

Change-triggered, never a timer (D-IMPL-200): run at onboarding and after a corpus-language change. ``propose`` only
reads (a READ ONLY transaction). ``approve`` is a DRY RUN by default; ``--apply`` writes ONE ``km.audit_log`` row and
prints the km.toml line the approver applies — the command never edits km.toml (decision D-r2-1 option (a)).
"""

from __future__ import annotations

import click
from sqlalchemy import text

from km.common.config import load_config
from km.common.db import make_engine


@click.group()
def retrieval() -> None:
    """Retrieval-plane administration."""


@retrieval.group("keyword-languages")
def keyword_languages() -> None:
    """The deployment's keyword-language set (R-110-17 (b'))."""


def _census_and_proposal():
    from km.retrieval.keyword_onboarding import latest_approval, propose, read_census

    cfg = load_config().toml
    engine = make_engine()
    with engine.connect() as conn, conn.begin():
        conn.execute(text("SET TRANSACTION READ ONLY"))
        census = read_census(conn)
        last = latest_approval(conn)
    return cfg, propose(cfg, census), last


def _echo_proposal(p, last) -> None:
    click.echo(f"threshold: >= {p.threshold} active-or-degraded documents")
    src = (
        "km.toml"
        if p.first_class_from_km_toml
        else "ABSENT in km.toml — R-110-4's ruled set used as the reference"
    )
    click.echo(f"first-class keyword_languages ({src}): {list(p.first_class)}")
    click.echo(f"keyword_languages_extra (km.toml): {list(p.current_extra)}")
    for code, n in p.census.items():
        row = p.table.get(code)
        tier = row["tier"] if row else "-"
        click.echo(f"  {code:6} docs {n['docs']:5}  chunks {n['chunks']:6}  capability tier {tier}")
    click.echo(f"PROPOSED extra: {list(p.proposed_extra)}")
    for code, flag in p.flags.items():
        click.echo(f"  FLAG {code}: {flag}")
    if p.development_work:
        click.echo(
            f"clears the threshold but NOT capable (development work): {list(p.development_work)}"
        )
    click.echo(f"census sha256 {p.census_sha256}  capability table sha256 {p.table_sha256}")
    if last is None:
        click.echo("latest approval: none")
    else:
        approved = list(last["ref"].get("approved_extra", []))
        drift = (
            ""
            if approved == list(p.current_extra)
            else "  DRIFT: km.toml differs from the latest approval"
        )
        click.echo(
            f"latest approval: audit id {last['id']} by {last['actor']} at {last['ts']}: {approved}{drift}"
        )


@keyword_languages.command("propose")
def kw_propose() -> None:
    """Read the corpus census and PROPOSE the deployment's extra keyword languages (writes nothing)."""
    _cfg, p, last = _census_and_proposal()
    _echo_proposal(p, last)


@keyword_languages.command("approve")
@click.option(
    "--codes", required=True, help="Comma-separated codes to approve as keyword_languages_extra."
)
@click.option("--actor", required=True, help="Human actor for the audit trail.")
@click.option("--reason", required=True, help="Durable why.")
@click.option(
    "--control-read",
    is_flag=True,
    default=False,
    help="Required to approve an untreated-control language (de): the control reading exists.",
)
@click.option("--apply", "apply_", is_flag=True, default=False, help="Write it (default: preview).")
def kw_approve(codes: str, actor: str, reason: str, control_read: bool, apply_: bool) -> None:
    """Record an admin's approval of the extra keyword-language set (dry run by default)."""
    from km.retrieval.keyword_onboarding import approval_refusal, km_toml_line, write_approval

    wanted = tuple(c.strip() for c in codes.split(",") if c.strip())
    _cfg, p, last = _census_and_proposal()
    _echo_proposal(p, last)
    refusal = approval_refusal(p, wanted, control_read=control_read)
    if refusal:
        raise click.ClickException(f"refusing: {refusal}")
    line = km_toml_line(wanted)
    if not apply_:
        click.echo(
            f"DRY RUN — nothing written. Would approve {list(wanted)}; km.toml [retrieval.redesign]: {line}"
        )
        return
    with make_engine().begin() as conn:
        audit_id = write_approval(
            conn, p, wanted, actor=actor, reason=reason, control_read=control_read
        )
    click.echo(f"approved {list(wanted)} — audit id {audit_id}.")
    click.echo(
        f"Owner step: set km.toml [retrieval.redesign] {line} (programmatic edit, assert the post-state),"
    )
    click.echo(
        "run the full gate, then restart km-api and the workers (the km-api boot check resolves it)."
    )
