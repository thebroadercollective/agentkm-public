"""`km users` — local user administration (Wave 3b Task 4; FR-A2/M9).

`km users create <display> [--role user|admin] [--can-adjudicate]`
`km users passwd <display>`
`km users list`
`km users delete <display> --confirm "<N documents, X MB>" --note <why>`  (PUS-T4.5)

user_id is minted as `lower(display)` (plan pin); login is by display,
case-insensitive (`users_display_uniq` on `lower(display)`, migration 0003).
Passwords come from an interactive hidden prompt or `--password-stdin`.
Every mutation is audited with actor `cli:<os-user>` in the SAME transaction.
"""

from __future__ import annotations

import getpass
import sys

import click
from sqlalchemy import text

from km.api.auth import _BCRYPT_MAX_BYTES, hash_password
from km.api.deps import audit
from km.common.config import cfg_value, load_config
from km.common.db import make_engine

ROLES = ("user", "admin")


def mint_user_id(display: str) -> str:
    """user_id = lower(display), whitespace-stripped; empty display is invalid.

    A user_id becomes ``km.audit_log.actor`` on every decision that person makes, and the
    machine-actor vocabulary (``km.claims.adjudication.actors``: any ``system:`` prefix, or a
    named machine actor) is what the plane's human-touched screen AND ``deploy/reset-dev.sh``
    guard 3 classify on (D-IMPL-203). A human minted into that namespace would have every
    adjudication silently read as machine — so the namespace is refused here, at the mint.
    """
    from km.claims.adjudication import actors as _actors

    uid = display.strip().lower()
    if not uid:
        raise ValueError("display name must be non-empty")
    if _actors.is_machine_actor(uid):
        raise ValueError(
            f"display {display!r} would mint user_id {uid!r}, which is in the MACHINE actor "
            "namespace ('system:' prefix or a named machine actor) — a human there would be "
            "classified as a machine writer by the adjudication screens and the reset guard"
        )
    return uid


def _bcrypt_rounds() -> int:
    return int(cfg_value(load_config().toml, "auth.bcrypt_rounds", default=12))


def _cli_actor() -> str:
    return f"cli:{getpass.getuser()}"


def create_user(
    conn,
    *,
    display: str,
    password: str,
    role: str,
    can_adjudicate: bool,
    rounds: int,
    actor: str,
) -> str:
    """INSERT km.users + audit row on the caller's transaction; returns user_id."""
    user_id = mint_user_id(display)
    conn.execute(
        text(
            "INSERT INTO km.users (user_id, display, role, can_adjudicate, pw_hash)"
            " VALUES (:u, :d, :r, :adj, :h)"
        ),
        {
            "u": user_id,
            "d": display.strip(),
            "r": role,
            "adj": can_adjudicate,
            "h": hash_password(password, rounds=rounds),
        },
    )
    audit(
        conn,
        actor=actor,
        action="users.create",
        ref={"user_id": user_id, "role": role, "can_adjudicate": can_adjudicate},
    )
    return user_id


def set_password(conn, *, display: str, password: str, rounds: int, actor: str) -> str:
    """UPDATE pw_hash by case-insensitive display + audit row; returns user_id."""
    row = conn.execute(
        text("UPDATE km.users SET pw_hash = :h WHERE lower(display) = lower(:d) RETURNING user_id"),
        {"h": hash_password(password, rounds=rounds), "d": display.strip()},
    ).one_or_none()
    if row is None:
        raise click.ClickException(f"no user with display {display!r}")
    audit(conn, actor=actor, action="users.passwd", ref={"user_id": row.user_id})
    return row.user_id


def list_users(conn) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            text("SELECT user_id, display, role, can_adjudicate FROM km.users ORDER BY user_id")
        ).mappings()
    ]


def _read_password(password_stdin: bool, *, confirm: bool) -> str:
    if password_stdin:
        pw = sys.stdin.readline().rstrip("\n")
    else:
        pw = click.prompt("Password", hide_input=True, confirmation_prompt=confirm)
    if not pw:
        raise click.ClickException("password must be non-empty")
    if len(pw.encode("utf-8")) > _BCRYPT_MAX_BYTES:
        # T4-DA-3: reject here so hash_password's ValueError never surfaces
        # as a raw traceback from the CLI.
        raise click.ClickException(
            f"password exceeds bcrypt's {_BCRYPT_MAX_BYTES}-byte limit (UTF-8 bytes, not characters)"
        )
    return pw


@click.group()
def users() -> None:
    """User administration (auth is cookie-session, Wave 3b)."""


@users.command("create")
@click.argument("display")
@click.option("--role", type=click.Choice(ROLES), default="user", show_default=True)
@click.option("--can-adjudicate", is_flag=True, help="Grant tension adjudication (FR-A2/M9).")
@click.option("--password-stdin", is_flag=True, help="Read the password from stdin (one line).")
def users_create(display: str, role: str, can_adjudicate: bool, password_stdin: bool) -> None:
    """Create a user; user_id is minted as lower(DISPLAY)."""
    pw = _read_password(password_stdin, confirm=True)
    engine = make_engine()
    with engine.begin() as conn:
        user_id = create_user(
            conn,
            display=display,
            password=pw,
            role=role,
            can_adjudicate=can_adjudicate,
            rounds=_bcrypt_rounds(),
            actor=_cli_actor(),
        )
    click.echo(user_id)


@users.command("passwd")
@click.argument("display")
@click.option("--password-stdin", is_flag=True, help="Read the password from stdin (one line).")
def users_passwd(display: str, password_stdin: bool) -> None:
    """Set a user's password (matched by display, case-insensitive)."""
    pw = _read_password(password_stdin, confirm=True)
    engine = make_engine()
    with engine.begin() as conn:
        user_id = set_password(
            conn, display=display, password=pw, rounds=_bcrypt_rounds(), actor=_cli_actor()
        )
    click.echo(f"password updated for {user_id}")


def _engines():
    """(the corpus engine, the personal engine or None). The personal engine is the APP role's, unscoped: the
    delete reads the store's two numbers and writes its mirror row and purge job (km.api.users)."""
    from km.api import users as users_api

    personal = None
    if load_config().personal_database_url:
        personal = users_api.personal_admin_engine(role="worker")
    return make_engine(), personal


@users.command("delete")
@click.argument("display")
@click.option(
    "--confirm",
    "confirm",
    required=True,
    help='Echo of the live values, exactly: "<N documents, X MB>" (shown when it does not match).',
)
@click.option("--note", required=True, help="Why the user is deleted (audited).")
def users_delete(display: str, confirm: str, note: str) -> None:
    """Delete a user (matched by display, case-insensitive). With a personal store: freeze it and request
    its purge; run the command again once the purge has finished to remove the user row.

    Calls the function of ``POST /admin/users/{user_id}/delete`` (km.api.users.delete_user)."""
    from km.api import users as users_api
    from km.pus import scope as pus_scope

    if not note.strip():
        raise click.ClickException("--note must be non-empty")
    corpus, personal = _engines()
    with corpus.connect() as conn:
        row = conn.execute(
            text("SELECT user_id FROM km.users WHERE lower(display) = lower(:d)"),
            {"d": display.strip()},
        ).one_or_none()
        if row is None:
            raise click.ClickException(f"no user with display {display!r}")
        store = pus_scope.read_store(conn, row.user_id)
    try:
        if store is not None and store.purge_requested and store.purged_at is None:
            values = users_api.LiveValues(0, 0)  # the purge is running: the echo is not re-read
        else:
            values = users_api.live_values(personal, store)
            echo = users_api.confirm_echo(values)
            if confirm.strip() != echo:
                raise click.ClickException(
                    f'--confirm does not match the live values; pass --confirm "{echo}"'
                )
        status = users_api.delete_user(
            corpus,
            personal,
            user_id=row.user_id,
            confirm_user_id=row.user_id,
            confirm_doc_count=values.doc_count,
            confirm_bytes=values.bytes_used,
            note=note.strip(),
            actor=_cli_actor(),
            actor_user_id=None,
        )
    except users_api.PersonalPlaneMissing:
        raise click.ClickException(
            "the user has a personal store but KM_PERSONAL_DATABASE_URL is not set"
        ) from None
    except users_api.StaleConfirm as e:
        raise click.ClickException(
            f'the store changed; pass --confirm "{users_api.confirm_echo(e.values)}"'
        ) from None
    click.echo(f"{row.user_id}: {status}")


@users.command("list")
def users_list() -> None:
    """List users (user_id, display, role, can_adjudicate)."""
    engine = make_engine()
    with engine.begin() as conn:
        rows = list_users(conn)
    if not rows:
        click.echo("(no users)")
        return
    for r in rows:
        adj = " can_adjudicate" if r["can_adjudicate"] else ""
        click.echo(f"{r['user_id']:<24} {r['display'] or '-':<24} {r['role']}{adj}")
