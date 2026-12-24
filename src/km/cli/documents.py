"""``km documents`` — the removal routine's command (W11-DEL lane DEL-6, OI-1145; PLAN-W11DEL r1 X-2: reached through lane
L1's stub in km.cli.main, which passes every argument on; CONTRACT-K3 5).

For controller runlines and an admin at a terminal. Every ACT is a DRY RUN unless ``--apply`` (ING.13), names its
``--actor`` (audited by the act itself) and asks back, with ``--expect-*``, the counts its dry run printed:

* ``list``                  the shared store's documents, each newer version that waits for a person marked; no file
                            name or title unless ``--names`` (a runline's output enters a transcript);
* ``preview <id>...``       what a removal of these documents would remove, and the two values to expect;
* ``remove <id>...``        the removal (ACT-R) through km.removal.core: one transaction a document, one result each;
* ``direct <id>``           a person's direction of a newer version (``--replace`` | ``--keep-beside`` | ``--discard``)
                            through km.removal.versions; OFF while ``[removal].enabled`` is off, keep-beside included
                            (REVIEW-DEL5 m-2), as the route;
* ``file-steps``            the pending file steps of earlier removals and whether maintenance may go ahead (exit 0 only
                            then); ``--finish`` runs them again first;
* ``abandon-file-step <n>`` a person abandons a file step that is REFUSED here, after reading every file it leaves
                            (km.removal.health; REVIEW-DEL5 m-3, m-8);
* ``renew-intake-memory``   a person's act after the read-only watcher refused to start (km.ingest.intake).

THE DATABASE is the one KM_DATABASE_URL names (a corpus one: a personal database, or the personal plane, is refused). THE
FILE ROOTS: ``--raw``, ``--derived`` and ``--intake`` together, or none; none means km.toml's ``[paths]``, accepted in the
production database only (every clone gets roots of its own, D-2213).

Exit codes: 0 done (or a dry run that would run); 1 done in part (a document refused alone, a file step still pending);
2 a usage error; 3 refused as a whole, nothing changed. Output: ids, counts, classes, times and store paths only.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import click
from sqlalchemy import Connection, Engine, text

if TYPE_CHECKING:
    from km.removal.census import PlannedRule
    from km.removal.files import FileRoots

__all__ = ["documents"]

EXIT_PARTIAL: Final = 1
EXIT_REFUSED: Final = 3

#: A file step that needs nothing more (km.api.admin.file_step_state).
_SETTLED: Final = frozenset({"done", "resubmitted", "abandoned"})

_PERSONAL_SCHEMA_SQL: Final = (
    "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'km'"
    " AND table_name = 'documents' AND column_name = 'store_id')"
)


def _toml() -> Mapping[str, Any]:
    """The km.toml mapping the acts read (``[removal]``, ``[paths]``, ``[graph.pages]``). A seam for tests."""
    from km.common.config import load_config

    return load_config().toml


def _rules() -> Sequence[PlannedRule] | None:
    """None = the registry's SHARED plan (refused while a table's rule is not merged). A seam for tests."""
    return None


def _engine() -> Engine:
    """A corpus engine for KM_DATABASE_URL (refused on the personal plane). A seam for tests."""
    from km.common.db import make_engine

    return make_engine()


def refused(message: str) -> SystemExit:
    """Refused as a whole, nothing changed: says why on stderr and returns the exit (3) to raise. No exception class of
    its own (TST.08)."""
    click.echo(f"Error: REFUSED — {message}", err=True)
    return SystemExit(EXIT_REFUSED)


def _out(payload: Mapping[str, Any], lines: Sequence[str], as_json: bool) -> None:
    if as_json:
        click.echo(json.dumps(payload, sort_keys=True, default=str))
        return
    for line in lines:
        click.echo(line)


def _note(message: str, as_json: bool) -> None:
    """A line for the person, never on the JSON stream."""
    click.echo(message, err=as_json)


def _open(fn: Callable[[Engine], int | None]) -> None:
    """Run ``fn`` on a corpus engine; refuse a database with the personal schema; an unexpected failure prints its class
    only (never a message: one can quote data)."""
    from km.common.db import process_plane

    if process_plane() == "personal":
        raise refused(
            "the shared store's documents are the corpus plane's (a personal store: its owner's routes)"
        )
    engine = _engine()
    try:
        with engine.connect() as conn:
            personal = bool(conn.execute(text(_PERSONAL_SCHEMA_SQL)).scalar_one())
            conn.rollback()
        if personal:
            raise refused("this database carries the personal schema (km.documents.store_id)")
        code = fn(engine)
    except click.ClickException:
        raise
    except Exception as exc:  # noqa: BLE001 — classes only: a message can quote data
        raise click.ClickException(f"FAILED — {type(exc).__name__}") from None
    finally:
        engine.dispose()
    if code:
        raise SystemExit(code)


#: The reads' statement budget (MIG.06).
READ_TIMEOUT_MS: Final = 60000


def _read_only(engine: Engine) -> Connection:
    """A READ ONLY transaction under a statement budget (MIG.06, MIG.12); the caller closes it."""
    conn = engine.connect()
    conn.begin()
    conn.execute(text("SET TRANSACTION READ ONLY"))
    conn.execute(text(f"SET LOCAL statement_timeout = {int(READ_TIMEOUT_MS)}"))
    return conn


# ---------------------------------------------------------------------------------------------------------------------
# the file roots
# ---------------------------------------------------------------------------------------------------------------------


def roots_options(fn: Callable[..., Any]) -> Callable[..., Any]:
    for name, what in (
        ("--intake", "the intake directory the file step never touches"),
        ("--derived", "the derived tree"),
        ("--raw", "the raw tree (the system's own copies)"),
    ):
        fn = click.option(
            name,
            type=click.Path(path_type=Path),
            default=None,
            help=f"File roots, all three or none: {what}. None = km.toml [paths], in the production database only.",
        )(fn)
    return fn


def given_roots(raw: Path | None, derived: Path | None, intake: Path | None) -> FileRoots | None:
    """The roots given on the command line (checked by the guard), or None when none is given."""
    from km.removal import files

    if raw is None and derived is None and intake is None:
        return None
    if raw is None or derived is None or intake is None:
        raise click.UsageError("--raw, --derived and --intake go together")
    try:
        return files.FileRoots.checked(raw, derived, intake)
    except ValueError as exc:
        raise refused(f"the file roots: {exc}") from None


def resolve_roots(conn: Connection, toml: Mapping[str, Any], given: FileRoots | None) -> FileRoots:
    """The roots a read or a person's act uses: the given ones, or km.toml's in the production database only; roots of
    production's trees are refused off production (N-1, D-2213)."""
    from km.common.config import PRODUCTION_DB
    from km.removal import core, files

    production = core.database_identity(conn)["name"] == PRODUCTION_DB
    if given is None:
        if not production:
            raise refused(
                "off production give the file roots this database's removals ran with: --raw --derived --intake"
            )
        try:
            return files.FileRoots.from_toml(toml)
        except ValueError as exc:
            raise refused(f"km.toml [paths]: {exc}") from None
    if given.production and not production:
        raise refused("these are production's file roots, and this database is not production's")
    return given


# ---------------------------------------------------------------------------------------------------------------------
# the group
# ---------------------------------------------------------------------------------------------------------------------


@click.group()
def documents() -> None:
    """The shared store's documents (W11-DEL): list, preview, remove, direct a newer version, the file steps."""


def _state_lines(state: Mapping[str, Any]) -> list[str]:
    pending = state["pending_rules"]
    return [
        f"removal: enabled={str(state['enabled']).lower()} max_batch={state['max_batch']}"
        f" pending_rules={len(pending)}" + (f" ({', '.join(pending)})" if pending else "")
    ]


def _act_refusal(state: Mapping[str, Any], n_ids: int) -> str | None:
    """Why a removal or a direction would be refused as a whole by the lever, a pending rule or the list cap."""
    if not state["enabled"]:
        return "removal_disabled: [removal].enabled is off"
    if state["pending_rules"]:
        return "pending_rules: " + ", ".join(state["pending_rules"])
    if n_ids > state["max_batch"]:
        return f"over_batch_cap: at most {state['max_batch']} documents a request ([removal].max_batch)"
    return None


# ---------------------------------------------------------------------------------------------------------------------
# list, preview
# ---------------------------------------------------------------------------------------------------------------------


@documents.command("list")
@click.option(
    "--q", "q", default="", help="Match the file name or the title (with --names only it is shown)."
)
@click.option(
    "--status",
    type=click.Choice(
        ["intake", "processing", "quarantined", "active", "degraded", "rejected", "superseded"]
    ),
    default=None,
)
@click.option("--held", is_flag=True, help="Only the newer versions that wait for a person.")
@click.option("--offset", type=int, default=0)
@click.option("--limit", type=int, default=100, help="At most 500.")
@click.option(
    "--names",
    is_flag=True,
    help="Print file names and titles too (a person at a terminal; never in a runline whose output is kept).",
)
@click.option("--json", "as_json", is_flag=True)
def list_documents(
    q: str, status: str | None, held: bool, offset: int, limit: int, names: bool, as_json: bool
) -> None:
    """The shared store's documents, newest first, each newer version that waits for a person marked. Read-only."""
    from km.api.admin import read_documents, removal_state

    def run(engine: Engine) -> None:
        conn = _read_only(engine)
        try:
            page = read_documents(conn, q=q, status=status, held=held, offset=offset, limit=limit)
        finally:
            conn.close()
        state = removal_state(_toml(), _rules())
        docs = page["documents"]
        if not names:
            for d in docs:
                d.pop("filename")
                d.pop("title")
        lines = [
            f"documents {len(docs)} of {page['total']} (offset {page['offset']})",
            *_state_lines(state),
        ]
        for d in docs:
            w = d["waiting"]
            mark = (
                f" WAITING old={w['old']} held={str(w['held']).lower()} overtaken={str(w['overtaken']).lower()}"
                if w
                else ""
            )
            name = f" {d['filename']!r}" if names else ""
            lines.append(
                f"{d['doc_id']} {d['status']} passages={d['passages']} ingested={d['ingested_at']}{mark}{name}"
            )
        _out({**page, "removal": state}, lines, as_json)

    _open(run)


def _preview_lines(seen: Mapping[str, Any]) -> list[str]:
    lines = []
    for d in seen["documents"]:
        if not d["exists"]:
            lines.append(f"{d['doc_id']} not found")
            continue
        lines.append(
            f"{d['doc_id']} goes with {len(d['unit']) - 1} attachment child(ren): passages={d['passages']}"
            f" facts={d['facts']} relations={d['relations']} pages_touched={d['pages_touched']}"
            f" entities_touched={d['entities_touched']} running_jobs={d['running_jobs']}"
            f" queued_jobs={d['queued_jobs']}"
        )
    digest = seen.get("confirm_digest")
    lines.append(
        f"confirm: --expect-documents {seen['confirm_documents']} --expect-passages {seen['confirm_passages']}"
        + (f" --expect-digest {digest}" if digest else "")
    )
    return lines


def _preview(engine: Engine, ids: Sequence[uuid.UUID]) -> dict[str, Any]:
    from km.api.admin import preview_json
    from km.removal.preview import preview

    conn = _read_only(engine)
    try:
        return preview_json(preview(conn, ids))
    finally:
        conn.close()


@documents.command("preview")
@click.argument("doc_ids", nargs=-1, required=True, type=click.UUID)
@click.option("--json", "as_json", is_flag=True)
def preview_documents(doc_ids: tuple[uuid.UUID, ...], as_json: bool) -> None:
    """What removing these documents would remove (with the attachment children that go with them), and the two values
    a removal asks back. Read-only."""
    from km.api.admin import removal_state

    def run(engine: Engine) -> None:
        seen = _preview(engine, doc_ids)
        state = removal_state(_toml(), _rules())
        _out({**seen, "removal": state}, [*_preview_lines(seen), *_state_lines(state)], as_json)

    _open(run)


# ---------------------------------------------------------------------------------------------------------------------
# remove
# ---------------------------------------------------------------------------------------------------------------------


def _expect(
    documents: int | None, passages: int | None, what: str, digest: str | None = None
) -> Any:
    """The values --apply asks back: the two counts (required) and, OI-1260, the id-set digest (optional: without it
    the counts alone are compared)."""
    from km.removal.preview import Confirmation

    if documents is None or passages is None:
        raise click.UsageError(
            f"--apply {what} needs --expect-documents and --expect-passages (the values its dry run printed)"
        )
    if digest is not None and not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise click.UsageError(
            "--expect-digest: the 64 lowercase hex characters its dry run printed"
        )
    return Confirmation(documents=documents, passages=passages, digest=digest)


def _result_lines(body: Mapping[str, Any]) -> list[str]:
    lines = []
    for f in body["earlier_file_steps"]:
        lines.append(
            f"earlier file step {f['remove_audit_id']} of {f['doc_id']}: {f['files']['state']}"
            + (f" ({f['files']['error']})" if f["files"]["error"] else "")
        )
    for d in body["documents"]:
        files = d["files"]
        tail = ""
        if files is not None:
            tail = f" files={files['state']}" + (f" ({files['error']})" if files["error"] else "")
        reason = f" reason={d['reason']}" if d["reason"] else ""
        parent = f" with={d['parent']}" if d["parent"] else ""
        audit = f" audit={d['audit_id']}" if d["audit_id"] is not None else ""
        lines.append(f"{d['doc_id']} {d['outcome']}{parent}{reason}{audit}{tail}")
    lines.append("by outcome: " + json.dumps(body["by_outcome"], sort_keys=True))
    return lines


def _batch_code(body: Mapping[str, Any]) -> int:
    """1 when a document was refused alone or a file step is still pending; else 0."""
    alone = {"busy", "lock_timeout", "failed", "changed_since_confirmed"}
    steps = [d["files"] for d in body["documents"] if d["files"] is not None]
    steps += [f["files"] for f in body["earlier_file_steps"]]
    if any(d["outcome"] in alone for d in body["documents"]) or any(
        s["state"] not in _SETTLED for s in steps
    ):
        return EXIT_PARTIAL
    return 0


@documents.command("remove")
@click.argument("doc_ids", nargs=-1, required=True, type=click.UUID)
@click.option("--actor", required=True, help="Who removes (audited on every removed document).")
@click.option("--apply", "do_apply", is_flag=True, help="Remove (default: dry run).")
@click.option(
    "--expect-documents", type=int, default=None, help="--apply: the dry run's document count."
)
@click.option(
    "--expect-passages", type=int, default=None, help="--apply: the dry run's passage count."
)
@click.option(
    "--expect-digest",
    default=None,
    help="--apply: the dry run's id-set digest (optional; OI-1260: refuses a different set with equal counts).",
)
@roots_options
@click.option("--json", "as_json", is_flag=True)
def remove_documents(
    doc_ids: tuple[uuid.UUID, ...],
    actor: str,
    do_apply: bool,
    expect_documents: int | None,
    expect_passages: int | None,
    expect_digest: str | None,
    raw: Path | None,
    derived: Path | None,
    intake: Path | None,
    as_json: bool,
) -> None:
    """Remove documents from the shared store (ACT-R): one transaction a document, the attachment children that no other
    document links go with it, the files after each commit. DRY RUN unless --apply."""
    from km.api.admin import batch_json, earlier_json, removal_state
    from km.removal import core

    if not actor.strip():
        raise click.UsageError("--actor names who removes")
    roots = given_roots(raw, derived, intake)
    confirm = (
        _expect(expect_documents, expect_passages, "remove", expect_digest) if do_apply else None
    )

    def run(engine: Engine) -> int:
        toml = _toml()
        state = removal_state(toml, _rules())
        if not do_apply:
            seen = _preview(engine, doc_ids)
            why = _act_refusal(state, len(dict.fromkeys(doc_ids)))
            _out(
                {**seen, "removal": state, "would_refuse": why},
                [*_preview_lines(seen), *_state_lines(state)],
                as_json,
            )
            if why:
                _note(f"DRY RUN — nothing removed; --apply would be REFUSED — {why}", as_json)
                return EXIT_REFUSED
            _note(
                "DRY RUN — nothing removed. To remove: --apply with the two --expect values above",
                as_json,
            )
            return 0
        res = core.remove_documents(
            engine,
            list(doc_ids),
            actor=actor,
            toml=toml,
            roots=roots,
            confirm=confirm,
            rules=_rules(),
        )
        if res.refused is not None:
            payload = {
                "refused": res.refused.value,
                "refused_detail": list(res.refused_detail),
                "earlier_file_steps": [earlier_json(f) for f in res.earlier_file_steps],
            }
            _out(payload, [], as_json)
            raise refused(
                res.refused.value
                + (f": {', '.join(res.refused_detail)}" if res.refused_detail else "")
            )
        body = batch_json(res)
        _out(body, _result_lines(body), as_json)
        return _batch_code(body)

    _open(run)


# ---------------------------------------------------------------------------------------------------------------------
# direct
# ---------------------------------------------------------------------------------------------------------------------


def _seen_old(value: str | None) -> uuid.UUID | None:
    if value is None:
        raise click.UsageError(
            "--apply needs --seen-old: the stored version the dry run printed (or 'none')"
        )
    if value.lower() == "none":
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        raise click.UsageError("--seen-old: a document id or 'none'") from None


@documents.command("direct")
@click.argument("doc_id", type=click.UUID)
@click.option(
    "--replace",
    "direction",
    flag_value="replace",
    help="Remove the stored version (R-147-70's default).",
)
@click.option("--keep-beside", "direction", flag_value="keep_beside", help="Keep both; link them.")
@click.option(
    "--discard", "direction", flag_value="discard", help="Remove the newer version itself."
)
@click.option("--actor", required=True, help="The person who directs (audited).")
@click.option(
    "--seen-old", default=None, help="--apply: the stored version the dry run printed, or 'none'."
)
@click.option("--apply", "do_apply", is_flag=True, help="Direct it (default: dry run).")
@click.option("--expect-documents", type=int, default=None)
@click.option("--expect-passages", type=int, default=None)
@click.option(
    "--expect-digest", default=None, help="Optional: the dry run's id-set digest (OI-1260)."
)
@roots_options
@click.option("--json", "as_json", is_flag=True)
def direct_version(
    doc_id: uuid.UUID,
    direction: str | None,
    actor: str,
    seen_old: str | None,
    do_apply: bool,
    expect_documents: int | None,
    expect_passages: int | None,
    expect_digest: str | None,
    raw: Path | None,
    derived: Path | None,
    intake: Path | None,
    as_json: bool,
) -> None:
    """A person's direction of the newer version DOC_ID (R-147-70, R-147-74): --replace the stored version, --keep-beside
    it, or --discard the newer one. REFUSED while [removal].enabled is off, every direction (REVIEW-DEL5 m-2). DRY RUN
    unless --apply; a direction that removes a document asks its two values back."""
    from km.api.admin import direction_json, direction_needs_confirm, removal_state, waiting_json
    from km.removal import versions

    if direction is None:
        raise click.UsageError("name the direction: --replace, --keep-beside or --discard")
    how = versions.Direction(direction)
    if not versions.names_a_person(actor):
        raise click.UsageError("--actor: a version is directed by a person (R-147-74)")
    roots = given_roots(raw, derived, intake)

    def run(engine: Engine) -> int:
        toml = _toml()
        state = removal_state(toml, _rules())
        with engine.connect() as conn:
            now = {w.doc_id: w for w in versions.waiting_versions(conn)}.get(doc_id)
            conn.rollback()
        if not do_apply:
            if now is None:
                _out(
                    {"doc_id": str(doc_id), "waiting": None},
                    [f"{doc_id} does not wait for a person"],
                    as_json,
                )
                return EXIT_REFUSED
            goes = doc_id if how is versions.Direction.DISCARD else now.old
            seen = (
                _preview(engine, [goes])
                if goes is not None and how is not versions.Direction.KEEP_BESIDE
                else None
            )
            lines = [
                f"{doc_id} waits: old={now.old} held={str(now.held).lower()} overtaken={str(now.overtaken).lower()}"
                f" item={now.item_id}",
                *(_preview_lines(seen) if seen else ["nothing is removed"]),
                *_state_lines(state),
            ]
            why = _act_refusal(state, 1)
            if why and state["enabled"] and (goes is None or how is versions.Direction.KEEP_BESIDE):
                # nothing is removed (keep-beside, or a replace whose stored version is gone): only the lever refuses
                # it, as --apply then takes the core's no-removal path
                why = None
            if (how is versions.Direction.KEEP_BESIDE and now.old is None) or (
                how is versions.Direction.DISCARD and not now.held
            ):
                why = why or (
                    "not_possible: keep-beside needs a stored version; discard, a held one"
                    " (an ordinary removal instead)"
                )
            _out(
                {
                    "doc_id": str(doc_id),
                    "waiting": waiting_json(now),
                    "preview": seen,
                    "would_refuse": why,
                },
                lines,
                as_json,
            )
            if why:
                _note(f"DRY RUN — nothing changed; --apply would be REFUSED — {why}", as_json)
                return EXIT_REFUSED
            _note(
                f"DRY RUN — nothing changed. To direct: --apply --seen-old {now.old or 'none'}",
                as_json,
            )
            return 0
        if not state["enabled"]:
            raise refused(
                "removal_disabled: [removal].enabled is off (every direction, REVIEW-DEL5 m-2)"
            )
        old = _seen_old(seen_old)
        confirm = (
            _expect(expect_documents, expect_passages, direction, expect_digest)
            if direction_needs_confirm(how, old)
            else None
        )
        try:
            res = versions.direct_version(
                engine,
                doc_id,
                how,
                actor=actor,
                toml=toml,
                seen_old=old,
                roots=roots,
                confirm=confirm,
                rules=_rules(),
            )
        except ValueError as exc:  # a fixed text of the module, no data
            raise refused(str(exc)) from None
        body = direction_json(res)
        lines = [
            f"{doc_id} {how.value}: {res.outcome.value} old={body['old']} audit={body['audit_id']}"
        ]
        if body["removal"] is not None:
            lines += _result_lines(body["removal"])
        _out(body, lines, as_json)
        if res.outcome is not versions.DirectionOutcome.DONE:
            raise refused(res.outcome.value)
        return _batch_code(body["removal"]) if body["removal"] is not None else 0

    _open(run)


# ---------------------------------------------------------------------------------------------------------------------
# the file steps
# ---------------------------------------------------------------------------------------------------------------------


@documents.command("file-steps")
@click.option(
    "--finish", is_flag=True, help="Run every pending file step again first (needs --actor)."
)
@click.option("--actor", default=None, help="--finish: who runs them (audited).")
@roots_options
@click.option("--json", "as_json", is_flag=True)
def file_steps(
    finish: bool,
    actor: str | None,
    raw: Path | None,
    derived: Path | None,
    intake: Path | None,
    as_json: bool,
) -> None:
    """The pending file steps of earlier removals, and whether a server upgrade, a port or name change or a rewrite of
    km.audit_log may go ahead: exit 0 only when none is pending. A step REFUSED here is a person's to abandon
    (abandon-file-step)."""
    from km.api.admin import earlier_json
    from km.removal import core, health

    if finish and not (actor or "").strip():
        raise click.UsageError("--finish needs --actor")
    given = given_roots(raw, derived, intake)

    def run(engine: Engine) -> int:
        toml = _toml()
        finished: list[dict[str, Any]] = []
        if finish:
            res = core.finish_file_steps(engine, given, toml, actor=actor or core.FINISHER)
            if res.refused is not None:
                raise refused(
                    res.refused.value
                    + (f": {', '.join(res.refused_detail)}" if res.refused_detail else "")
                )
            finished = [earlier_json(f) for f in res.earlier_file_steps]
        conn = _read_only(engine)
        try:
            roots = resolve_roots(conn, toml, given)
            steps = core.file_step_report(conn, roots)
            reading = health.maintenance_reading(conn, roots)
        finally:
            conn.close()
        rows = [
            {
                "remove_audit_id": s.pending.remove_audit_id,
                "doc_id": str(s.pending.doc_id),
                "sha256": s.pending.sha256,
                "waiting_s": s.waiting_s,
                "state": "refused" if s.refusal is not None else "pending",
                "refusal": s.refusal.value if s.refusal is not None else None,
                "differs": list(s.differs),
                "last_error": s.last_error,
                "problem_count": s.problem_count,
            }
            for s in steps
        ]
        # a step a person abandoned meanwhile reads 'abandoned' by name, never as a failure (REVIEW-DEL5 m-4)
        lines = [
            f"finished now: {f['remove_audit_id']} {f['doc_id']} {f['files']['state']}"
            for f in finished
        ]
        for r in rows:
            why = (
                f" refusal={r['refusal']} differs={','.join(r['differs'])}" if r["refusal"] else ""
            )
            err = f" last_error={r['last_error']}" if r["last_error"] else ""
            lines.append(
                f"{r['remove_audit_id']} {r['doc_id']} {r['state']} waiting={r['waiting_s']}s{why}{err}"
            )
        lines.append(
            f"maintenance: {'READY' if reading.ready else 'NOT READY'} pending={reading.pending}"
            f" refused={reading.refused}"
        )
        _out(
            {
                "finished": finished,
                "pending": rows,
                "ready": reading.ready,
                "pending_count": reading.pending,
                "refused_count": reading.refused,
            },
            lines,
            as_json,
        )
        return 0 if reading.ready else EXIT_PARTIAL

    _open(run)


def _refused_step_json(step: Any) -> dict[str, Any]:
    return {
        "remove_audit_id": step.remove_audit_id,
        "doc_id": str(step.doc_id),
        "sha256": step.sha256,
        "refusal": step.refusal.value,
        "differs": list(step.differs),
        "leaves": list(step.leaves),
        "unread": list(step.unread),
        "resubmitted": step.resubmitted,
    }


def _refused_step_lines(step: Any) -> list[str]:
    from km.removal.contract import StepRefusal

    lines = [
        f"file step {step.remove_audit_id} of {step.doc_id} (sha256 {step.sha256}): REFUSED here —"
        f" {step.refusal.value}"
        + (f" (differs: {', '.join(step.differs)})" if step.differs else ""),
        f"it leaves {len(step.leaves)} file(s) and directories, every one listed:",
        *(f"  {p}" for p in step.leaves),
    ]
    if step.unread:
        lines += ["what may hold more and cannot be told:", *(f"  {p}" for p in step.unread)]
    if step.resubmitted:
        lines.append(
            "the same file was submitted again: its hash-named entries are that document's and not listed"
        )
    if step.refusal is StepRefusal.OTHER_ROOTS:
        # REVIEW-DEL5 m-3: the list covers only the roots given; wrong roots make a runnable step look refused
        lines.append(
            "OtherRoots: give the roots the removal ran with (--raw --derived --intake); the list above covers only"
            " the roots given, and with those the step may simply run (file-steps --finish)"
        )
    return lines


@documents.command("abandon-file-step")
@click.argument("remove_audit_id", type=int)
@click.option("--actor", required=True, help="The person who abandons it (audited).")
@click.option(
    "--confirm-files", type=int, default=None, help="--apply: how many files the dry run listed."
)
@click.option(
    "--confirm-no-files",
    is_flag=True,
    help="--apply when the dry run listed NO file: a second confirmation (REVIEW-DEL5 m-3).",
)
@click.option("--apply", "do_apply", is_flag=True, help="Abandon it (default: dry run).")
@roots_options
@click.option("--json", "as_json", is_flag=True)
def abandon_file_step(
    remove_audit_id: int,
    actor: str,
    confirm_files: int | None,
    confirm_no_files: bool,
    do_apply: bool,
    raw: Path | None,
    derived: Path | None,
    intake: Path | None,
    as_json: bool,
) -> None:
    """A person abandons the file step of removal REMOVE_AUDIT_ID, which is REFUSED here (another database, other roots,
    a copied row). Nothing is deleted, now or later: the step leaves the pending list for good, and its audit row names
    every file it leaves. Read the dry run whole first. The act waits for the document's lock no longer than
    [removal].lock_timeout_s (REVIEW-DEL5 m-8)."""
    from km.removal import health, versions

    if not versions.names_a_person(actor):
        raise click.UsageError("--actor: a file step is abandoned by a person")
    given = given_roots(raw, derived, intake)

    def run(engine: Engine) -> int:
        toml = _toml()
        conn = _read_only(engine)
        try:
            roots = resolve_roots(conn, toml, given)
            listed = health.refused_file_steps(conn, roots)
            steps = (
                []
                if isinstance(listed, health.AbandonOutcome)
                else [s for s in listed if s.remove_audit_id == remove_audit_id]
            )
        finally:
            conn.close()
        if isinstance(listed, health.AbandonOutcome):
            raise refused(listed.value)
        if not steps:
            raise refused(
                f"no file step of removal {remove_audit_id} is pending and refused here (see file-steps)"
            )
        step = steps[0]
        lines = _refused_step_lines(step)
        _out(_refused_step_json(step), lines, as_json)
        if not do_apply:
            need = (
                f"--confirm-files {len(step.leaves)}"
                if step.leaves
                else "--confirm-files 0 --confirm-no-files (NO file is listed: check the roots first)"
            )
            _note(f"DRY RUN — nothing written. To abandon it: --apply {need}", as_json)
            return 0
        if confirm_files is None:
            raise click.UsageError(
                "--apply needs --confirm-files <n>: the number of files the dry run listed"
            )
        if confirm_files != len(step.leaves):
            raise refused(
                f"stale: the step now leaves {len(step.leaves)} file(s), not {confirm_files}; read it again"
            )
        if not step.leaves and not confirm_no_files:
            raise refused(
                "the step lists no file: with the wrong roots a runnable step looks refused and its audit row would"
                " list none of the files that stay; confirm a second time with --confirm-no-files"
            )
        res = health.abandon_file_step(engine, step, roots, actor=actor, toml=toml)
        if res.outcome is not health.AbandonOutcome.ABANDONED:
            if res.outcome is health.AbandonOutcome.LOCK_TIMEOUT:
                raise refused(
                    "lock_timeout: a removal or an ingest of the same bytes holds the document; try again"
                )
            raise refused(res.outcome.value)
        _note(
            f"ABANDONED — file step {remove_audit_id}; audit row {res.audit_id}; nothing was deleted",
            as_json,
        )
        return 0

    _open(run)


@documents.command("renew-intake-memory")
@click.option("--actor", required=True, help="The person who renews it (audited).")
@click.option(
    "--raw",
    type=click.Path(path_type=Path),
    default=None,
    help="The raw tree; none = km.toml [paths].raw, in production only.",
)
@click.option("--apply", "do_apply", is_flag=True, help="Renew it (default: dry run).")
def renew_intake_memory(actor: str, raw: Path | None, do_apply: bool) -> None:
    """A person's act after the read-only intake watcher refused to start: the memory of the files it has taken is set
    aside (never deleted) and a new, empty one is made and audited; the next scan looks at every file once more (a stored
    document's is recognised by its bytes, a removed document's is not taken again)."""
    from km.common.config import PRODUCTION_DB
    from km.ingest import intake
    from km.removal import core, versions

    if not versions.names_a_person(actor):
        raise click.UsageError("--actor: renewing the intake memory is a person's act")

    def run(engine: Engine) -> int:
        toml = _toml()
        with engine.connect() as conn:
            production = core.database_identity(conn)["name"] == PRODUCTION_DB
            conn.rollback()
        if raw is None and not production:
            raise refused("off production give this database's own raw tree: --raw (D-2213)")
        cfg: dict[str, Any] = {"paths": {"raw": str(raw)}} if raw is not None else dict(toml)
        if raw is not None and not production:
            from km.removal.files import PRODUCTION_TREES

            real = raw.resolve()
            if any(real == t or t in real.parents or real in t.parents for t in PRODUCTION_TREES):
                raise refused(
                    "this is production's raw tree, and this database is not production's"
                )
        if not do_apply:
            click.echo(
                "DRY RUN — nothing changed. --apply sets the intake memory aside (never deleted) and makes a new one"
            )
            return 0
        ident = intake.renew_memory(engine, cfg, actor=actor)
        click.echo(f"RENEWED — intake memory {ident}")
        return 0

    _open(run)
