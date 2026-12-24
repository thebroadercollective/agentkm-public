"""THE TWO STATEMENT ACTS of an endpoint's serve, one function each (OI-1346; owner R-147-264, R-147-283 D5): the model
(:func:`state_model`) and the parallel requests (:func:`state_cap`). ``km models state`` / ``km serve-arrangement set``
and the web app's admin page (``km.api.endpoints``) call the SAME two functions, so a statement made in either place has
the same refusals, the same record and the same one audit row (``serve.model_map`` / ``serve.arrangement``).

Neither function reads an engine host or the gateway (R-147-263): the model is what the administrator says it is. The
CLI's optional host check is the CLI's own (``before_write``); the web app passes none.

Every refusal and failure is a :class:`km.common.modelmap.ModelMapError` whose ``reason`` says which it was: one of
:data:`REFUSALS` (decided here, before anything is opened for writing) or the writer's own (``lock_held``,
``record_malformed``, ``write_refused``, ``write_failed``, ``commit_failed_*``). Nothing is written on any of them,
except where the writer's message says the file was replaced and could not be put back.
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from km.common import modelmap as mm
from km.common.config import Config
from km.dispatch import arrangement as darr

__all__ = [
    "CAP_AUDIT_ACTION",
    "CHANGED_SINCE_SEEN",
    "REFUSALS",
    "REFUSED_INPUT",
    "UNKNOWN_ENDPOINT",
    "CapStatement",
    "ModelStatement",
    "arrangement_audit",
    "cap_capabilities",
    "restate_caps",
    "stated_identity_or_reason",
    "state_cap",
    "state_model",
]

CAP_AUDIT_ACTION = "serve.arrangement"

#: The endpoint is not one km.toml maps.
UNKNOWN_ENDPOINT = "unknown_endpoint"
#: A value the act does not accept (an empty source, a number out of range, ...).
REFUSED_INPUT = "refused_input"
#: Somebody else stated this endpoint after the caller read it.
CHANGED_SINCE_SEEN = "changed_since_seen"
REFUSALS = frozenset({UNKNOWN_ENDPOINT, REFUSED_INPUT, CHANGED_SINCE_SEEN})

#: ``seen`` left out: the caller makes no claim about what it saw (the CLI).
NOT_CHECKED: Any = object()

#: The optional settings of a model statement: what a new statement leaves out is no longer stated.
_OPTIONAL_SETTINGS = ("max_model_len", "prefix_caching", "reasoning_default")


def _refuse(reason: str, message: str) -> mm.ModelMapError:
    return mm.ModelMapError(message, reason=reason)


def _check_seen(endpoint: str, what: str, seen: Any, now: str | None) -> None:
    if seen is not NOT_CHECKED and seen != now:
        raise _refuse(
            CHANGED_SINCE_SEEN,
            f"the {what} of {endpoint} was stated again at {now or '-'} after you opened it (you saw "
            f"{seen or 'no statement'})",
        )


def _refuse_default_path_elsewhere(path: Path, default: Path, env: str) -> None:
    """Production's record path is written only by an act on the working database, so a lane or a test server never
    changes the live record. Asked BEFORE the lock, so such an act does not even create the lock file there (the model
    record's writer asks the same again inside its own transaction)."""
    if os.path.realpath(str(path)) != os.path.realpath(str(default)):
        return
    try:
        with mm.audit_transaction() as probe:
            database = probe.database()
    except Exception as exc:  # noqa: BLE001 — an unreadable database refuses the default path
        raise _refuse(
            mm.WRITE_REFUSED,
            f"{path} is production's record path and this act's database could not be read "
            f"({type(exc).__name__}) — nothing written",
        ) from exc
    if database != mm.PRODUCTION_DATABASE:
        raise _refuse(
            mm.WRITE_REFUSED,
            f"{path} is production's record path and this act's database is {database!r}, not "
            f"{mm.PRODUCTION_DATABASE!r} — a lane, clone or test writes only where {env} points (nothing written)",
        )


# ---------------------------------------------------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ModelStatement:
    """What :func:`state_model` wrote. ``dropped``: settings the previous entry stated and this one leaves out;
    ``restate_caps``: endpoints whose parallel requests were stated for another model."""

    result: mm.WriteResult
    dropped: Mapping[str, tuple[str, ...]]
    restate_caps: tuple[str, ...]


def restate_caps(cfg: Config, written: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Endpoints whose CAP record root (the serve the caps were stated for) differs from the new map entry."""
    try:
        arr = darr.load_arrangement(darr.arrangement_path(cfg.toml))
    except Exception:  # noqa: BLE001 — a malformed cap record is km serve-arrangement's to report
        return []
    out = []
    for e, doc in sorted(written.items()):
        entry = arr.entry(e) if arr is not None else None
        root = (entry.identity or {}).get("root") if entry is not None and entry.identity else None
        if root and root != doc.get("model"):
            out.append(e)
    return out


def _served(given: str | None, entry: mm.Entry | None) -> str | None:
    return (given or "").strip() or (entry.served_name if entry else None)


def state_model(
    cfg: Config,
    endpoints: Iterable[str],
    *,
    model: str,
    source: str,
    actor: str,
    served_name: str | None = None,
    max_model_len: int | None = None,
    prefix_caching: bool | None = None,
    reasoning_default: bool | None = None,
    seen: Any = NOT_CHECKED,
    before_write: Callable[[str, str | None], None] | None = None,
    lock_timeout_s: float | None = None,
) -> ModelStatement:
    """Record the administrator's statement of the model behind ``endpoints`` (the record's ONLY model writer).

    ``served_name`` left out keeps the recorded one; every other optional setting left out is no longer stated.
    ``seen`` = the ``at`` of the entry the caller showed (None = it showed no entry): a different entry now refuses.
    ``before_write(endpoint, served_name)`` runs once per endpoint after the refusals (the CLI's host diagnostic)."""
    path = mm.record_path(cfg.toml)
    names = sorted(set(endpoints))
    known = mm.endpoint_set(cfg)
    unknown = sorted(set(names) - set(known))
    if unknown or not names:
        raise _refuse(
            UNKNOWN_ENDPOINT, f"{unknown} is not an endpoint of either phase ({list(known)})"
        )
    if not source.strip():
        raise _refuse(REFUSED_INPUT, "the source must be non-empty")
    model = model.strip()
    if any(ch.isspace() for ch in model):
        raise _refuse(REFUSED_INPUT, f"a model id has no spaces in it (got {model!r})")
    state = mm.load_record(path, emit=True)
    if state.state == mm.RECORD_MALFORMED:
        raise _refuse(
            mm.ModelMapMalformed.reason,
            f"the record is malformed ({state.fault}); move it aside — nothing written",
        )
    if before_write is not None:
        for e in names:
            before_write(e, _served(served_name, state.entry(e)))
    _refuse_default_path_elsewhere(path, mm.DEFAULT_PATH, mm.ENV_PATH)
    updates: dict[str, dict[str, Any]] = {}
    dropped: dict[str, tuple[str, ...]] = {}
    # The entry is read again, compared with what the caller saw and replaced under ONE hold of the lock: of two people
    # who state the same endpoint at once, the second is told.
    with mm.record_lock(
        path, timeout_s=mm.LOCK_TIMEOUT_S if lock_timeout_s is None else lock_timeout_s
    ):
        state = mm.load_record(path)
        for e in names:
            entry = state.entry(e)
            _check_seen(e, "model", seen, entry.at if entry else None)
            try:
                updates[e] = mm.entry_dict(
                    model=model,
                    served_name=_served(served_name, entry),
                    max_model_len=max_model_len,
                    prefix_caching=prefix_caching,
                    reasoning_default=reasoning_default,
                    basis=mm.BASIS_STATED,
                    verify=mm.endpoint_family(cfg, e)
                    if mm.host_reads_allowed(cfg, e)
                    else mm.VERIFY_NONE,
                    source=source,
                    written_by=actor,
                )
            except mm.ModelMapMalformed as exc:
                raise _refuse(REFUSED_INPUT, str(exc)) from exc
            gone = tuple(
                k
                for k in _OPTIONAL_SETTINGS
                if entry is not None and getattr(entry, k) is not None and updates[e].get(k) is None
            )
            if gone:
                dropped[e] = gone
        res = mm.write_entries(
            updates,
            path=path,
            act="state",
            actor=actor,
            ref={"source": source},
            lock_held=True,
        )
    return ModelStatement(res, dropped, tuple(restate_caps(cfg, updates)))


# ---------------------------------------------------------------------------------------------------------------------
# The parallel requests (the serve-arrangement record)
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CapStatement:
    """What :func:`state_cap` wrote."""

    path: str
    archived: str | None
    audit_id: int
    database: str
    old: Mapping[str, int | None]
    max_num_seqs: int
    #: alias -> capability, for every engine km.toml maps.
    capabilities: Mapping[str, str]
    #: alias -> why no model could be recorded with the cap (None = one was).
    unread: Mapping[str, str | None] = field(default_factory=dict)
    #: alias -> what the recorded identity lacks.
    incomplete: Mapping[str, str | None] = field(default_factory=dict)
    #: "extract caps unequal: ..." or None.
    notice: str | None = None


@contextlib.contextmanager
def arrangement_audit(ref: Mapping[str, Any], *, actor: str):
    """ONE ``km.audit_log`` row for the act, in a transaction the file write sits INSIDE (a raise rolls it back)."""
    from sqlalchemy import text

    from km.common.db import get_engine

    with get_engine().begin() as conn:
        row = conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref) "
                "VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id, current_database() AS db"
            ),
            {
                "a": actor,
                "ac": CAP_AUDIT_ACTION,
                "r": json.dumps(dict(ref), ensure_ascii=False, default=str),
            },
        ).one()
        yield {"audit_id": int(row.id), "database": str(row.db)}


def stated_identity_or_reason(cfg: Config, alias: str) -> tuple[dict[str, Any] | None, str | None]:
    """``(identity, None)`` or ``(None, why)`` — the identity the cap is stated for: the OWNER'S STATEMENT of the model
    behind ``alias`` (OI-1320; R-147-263 / R-147-264), the endpoint -> model record's entry (``km.common.modelmap
    .stated``; ``basis`` stated only — an engine-read entry is not a statement). NO engine host and no gateway is read.
    No statement is recorded as unread WITH its reason (OI-964): ``cap_stale`` then reads unread until the model is
    stated and the cap restated."""
    b = mm.stated(alias, config=cfg)
    if not b.model:
        return None, (
            f"no stated model for {alias} ({b.reason or b.status}): state it with `km models state --alias {alias} "
            "--model <root> ...` and restate the cap"
        )
    return {
        "engine": None,
        "served_id": b.served_name or alias,
        "root": b.model,
        "max_model_len": b.max_model_len,
        "read_source": darr.STATED_IDENTITY_SOURCE,
        "stated_at": b.at,
    }, None


def cap_capabilities(cfg: Config) -> dict[str, tuple[str, int]]:
    """``{alias: (capability, the km.toml cap)}`` of every engine km.toml maps in either phase (no record is read)."""
    from km.common.config import SYSTEM_PHASES
    from km.dispatch.config import load_dispatch

    out: dict[str, tuple[str, int]] = {}
    for phase in SYSTEM_PHASES:
        for n, spec in load_dispatch(cfg, phase=phase, arrangement=None).engines.items():
            out[n] = (spec.capability, spec.cap)
    return out


def _put_back(path: Path, before: bytes | None) -> bool:
    """The cap record as it was before a failed act (one that may have replaced it already). True when it is so."""
    try:
        now = path.read_bytes() if path.exists() else None
        if now == before:
            return True
        if before is None:
            path.unlink()
            return True
        tmp = path.with_name(f".{path.name}.{os.getpid()}.back")
        tmp.write_bytes(before)
        if now is not None:
            os.chmod(tmp, path.stat().st_mode & 0o777)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def state_cap(
    cfg: Config,
    aliases: Iterable[str],
    *,
    max_num_seqs: int,
    source: str,
    reason: str,
    actor: str,
    owner_ruling: str | None = None,
    sitting: Mapping[str, Any] | None = None,
    gpu: str | None = None,
    host: str | None = None,
    seen: Any = NOT_CHECKED,
    seen_model: Any = NOT_CHECKED,
    identity_of: Callable[[Config, str], tuple[dict[str, Any] | None, str | None]] | None = None,
    audit: Callable[[Mapping[str, Any]], AbstractContextManager[Mapping[str, Any]]] | None = None,
    lock_timeout_s: float | None = None,
) -> CapStatement:
    """Record the stated ``--max-num-seqs`` of one or more engines (audited; the old record archived). The dispatcher
    follows it only after ``km dispatch reload`` or a restart. ``seen`` as in :func:`state_model` (the cap entry's
    ``stated_at``); ``seen_model`` = the ``at`` of the model statement the caller showed, because the number is recorded
    for the model stated NOW. ``identity_of`` / ``audit`` are the CLI's test seams."""
    names = list(dict.fromkeys(aliases))
    identity_of = identity_of or stated_identity_or_reason
    try:
        darr.validate_max_num_seqs(max_num_seqs, owner_ruling=owner_ruling)
        if not source.strip() or not reason.strip():
            raise darr.ArrangementError("--source and --reason must be non-empty")
        path = darr.arrangement_path(cfg.toml)
        darr.load_arrangement(path)  # an unusable record refuses before anything is opened
    except darr.ArrangementError as exc:
        raise _refuse(REFUSED_INPUT, str(exc)) from exc
    known = {n: cap for n, (cap, _) in cap_capabilities(cfg).items()}
    unknown = sorted(a for a in names if a not in known)
    if unknown or not names:
        raise _refuse(
            UNKNOWN_ENDPOINT,
            f"{unknown} is not an engine km.toml maps in either phase ({sorted(known)})",
        )
    _refuse_default_path_elsewhere(path, darr.DEFAULT_PATH, darr.ENV_PATH)
    entries: dict[str, dict[str, Any]] = {}
    unread: dict[str, str | None] = {}
    incomplete: dict[str, str | None] = {}
    # Both records are read again UNDER their one flock and the cap is replaced there: two statements made at the same
    # moment (a page and a terminal) never lose one another's entry, and the number goes with the model it is stated for.
    with mm.record_lock(
        path, timeout_s=mm.LOCK_TIMEOUT_S if lock_timeout_s is None else lock_timeout_s
    ):
        models = mm.load_record(toml=cfg.toml)
        for a in names:
            model = models.entry(a)
            _check_seen(a, "model", seen_model, model.at if model else None)
        for alias in names:
            ident, why = identity_of(cfg, alias)
            unread[alias] = why
            if ident is not None:
                status, note = darr.identity_status_of(ident)
                incomplete[alias] = note if status != "read" else None
            entries[alias] = darr.entry_dict(
                max_num_seqs=max_num_seqs,
                source=source,
                written_by=actor,
                reason=reason,
                sitting=sitting,
                identity=ident,
                identity_unread=why,
                gpu=gpu,
                host=host,
            )
        try:
            old = darr.load_arrangement(path)
            old_entries = {a: (old.entry(a) if old is not None else None) for a in names}
            for a, prev in old_entries.items():
                _check_seen(
                    a, "parallel requests", seen, prev.stated_at if prev is not None else None
                )
            doc = darr.updated_doc(old, entries)
        except darr.ArrangementError as exc:
            raise _refuse(REFUSED_INPUT, str(exc)) from exc
        was = {a: (e.max_num_seqs if e is not None else None) for a, e in old_entries.items()}
        ref = {
            "path": str(path),
            "aliases": names,
            "old": was,
            "new": dict.fromkeys(names, max_num_seqs),
            "source": source,
            "reason": reason,
            "sitting": (sitting or {}).get("sitting_id"),
            "identity": {a: entries[a]["identity"] for a in names},
            "identity_unread": dict(unread),
            "owner_confirmed_out_of_range": owner_ruling,
        }
        try:
            before = path.read_bytes() if path.exists() else None
        except OSError as exc:
            raise _refuse(
                mm.WRITE_FAILED,
                f"{path} cannot be read ({type(exc).__name__}) (nothing was recorded)",
            ) from exc
        try:
            with audit(ref) if audit is not None else arrangement_audit(ref, actor=actor) as row:
                archived = darr.write_arrangement(path, doc)  # a raise rolls the audit row back
        except BaseException as exc:  # the file, its read-back and the audit row: all or nothing
            why = type(exc).__name__
            if isinstance(exc, OSError | darr.ArrangementError):  # never a database error's text
                why = f"{why}: {exc}"
            back = _put_back(path, before)
            if not isinstance(exc, Exception):
                raise  # an interrupt or an exit stays one, with the old record back
            if not back:
                raise _refuse(
                    mm.COMMIT_FAILED_UNRESTORED,
                    f"{path}: the act failed after the record was replaced ({why}) and the previous record could not be "
                    "put back — the file holds a statement with NO audit row; restore it from the archive beside it",
                ) from exc
            raise _refuse(
                mm.WRITE_FAILED,
                f"cannot write {path} ({why}) — the record directory must exist and be writable by this user, and the "
                "database reachable (nothing was recorded)",
            ) from exc
    new = darr.load_arrangement(path)
    extract = {
        a: e.max_num_seqs
        for a, e in (new.engines.items() if new else [])
        if known.get(a) == "extract"
    }
    return CapStatement(
        path=str(path),
        archived=str(archived) if archived is not None else None,
        audit_id=int(row["audit_id"]),
        database=str(row["database"]),
        old=was,
        max_num_seqs=max_num_seqs,
        capabilities=known,
        unread=unread,
        incomplete=incomplete,
        notice=darr.unequal_extract_notice(extract),
    )
