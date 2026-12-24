"""What the removal routine leaves to be seen, and the one act that closes a file step nothing can finish (W11-DEL DEL-5;
D-2208 (1), D-2213 m-3 .. m-5; PLAN-W11DEL r1 X-3; N-15).

THE HEALTH CHECKS (each ``fn(ctx) -> list[CheckResult]`` with exactly one id; read-only; ids, counts and paths of the
system's own two trees, never a file name of a source document):

* ``removal.held_versions`` (:func:`check_held_versions`): the newer versions that wait for a person. Reached through
  ``km.health.checks.graph.check_held_versions``, which gates it on ``[intake].version_hold``.
* ``removal.file_steps`` (:func:`check_file_steps`): removals whose file step is not finished. One that is refused here
  needs a person: the files of a removed document stay on disk until then.
* ``removal.set_aside_files`` (:func:`check_set_aside`): entries a file step set aside (``.<sha>.removing-<token>.…``)
  whose document has no pending step: nothing will ever pick them up (D-2213 m-3).
* ``removal.stored_copies`` (:func:`check_stored_copies`): documents in the store whose stored copy is missing (D-2213
  m-4: a file step that met a re-submitted file says so once, and then no step is pending any more).

All four are REGISTERED (K3 lane L1b, controller D-2502: amendment PD-15 of the W8-5 class ``w11-store``,
km.health.registry); the last three are gated by no lever: a step stays owed after ``[removal].enabled`` is turned off.

A READ OF FILES NEEDS THE DATABASE'S OWN TREES. km.toml's ``[paths]`` are production's whatever database is asked
(N-1), so in any other database they are refused and the check reads UNKNOWN, never a false loss.

BEFORE A SERVER UPGRADE, A PORT OR NAME CHANGE, OR A MIGRATION THAT REWRITES ``km.audit_log``
(:func:`maintenance_reading`; D-2213 m-5): each of them makes every pending step refused for ever, so they are finished
first (``km.removal.core.finish_file_steps``) and the reading must say ``ready``.

THE ACT (:func:`abandon_file_step`). A step that is REFUSED here (after a restore, a dump, a moved root) can never run.
A person may mark it ABANDONED: one audit row (``document.remove.files``, state ``abandoned``) that names him, the
refusal and EVERY file of the removed document that stays on disk. It deletes nothing, and the files stay listed in that
row: whether a removed document's text may stay there is his decision (R-147-73). A step that CAN run is never
abandoned: it is finished.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from km.common.config import PRODUCTION_DB
from km.graph.contract.levers import removal_levers
from km.health.context import HealthContext
from km.health.types import FAIL, OK, UNKNOWN, WARN, CheckResult
from km.removal import core, files
from km.removal.contract import AUDIT_ACTION_FILES, FileStepStatus, StepRefusal
from km.removal.versions import names_a_person, waiting_versions

PLANE: Final = "removal"
HELD_VERSIONS_ID: Final = "removal.held_versions"
FILE_STEPS_ID: Final = "removal.file_steps"
SET_ASIDE_ID: Final = "removal.set_aside_files"
STORED_COPIES_ID: Final = "removal.stored_copies"

#: How many items a reading names; its counts are whole.
NAMED: Final = 20


def _roots(conn: Connection, toml: Mapping[str, object]) -> files.FileRoots | str:
    """The database's own file roots from km.toml's ``[paths]``, or why they cannot be read here."""
    try:
        roots = files.FileRoots.from_toml(toml)
    except ValueError:
        return "roots_refused"
    return _own(conn, roots)


def _own(conn: Connection, roots: files.FileRoots) -> files.FileRoots | str:
    if roots.production and core.database_identity(conn)["name"] != PRODUCTION_DB:
        return "production_roots_off_production"
    return roots


def _result(check_id: str, status: str, measured: dict, evidence: str, detail: str) -> CheckResult:
    return CheckResult.model_validate(
        {
            "check_id": check_id,
            "plane": PLANE,
            "status": status,
            "measured": measured,
            "evidence": evidence,
            "detail": detail,
        }
    )


def _no_roots(check_id: str, why: str) -> list[CheckResult]:
    return [
        _result(
            check_id,
            UNKNOWN,
            {"roots": why},
            "km.toml [paths] (km.removal.files.FileRoots)",
            f"not measured: {why}",
        )
    ]


# =====================================================================================================================
# the checks
# =====================================================================================================================

_USED_SQL = text(
    "SELECT count(*) FROM unnest(CAST(:d AS uuid[])) AS h(doc_id) WHERE"
    " EXISTS (SELECT 1 FROM km.jobs j WHERE j.doc_id = h.doc_id AND j.status IN ('queued', 'running'))"
    " OR EXISTS (SELECT 1 FROM km.chunks c WHERE c.doc_id = h.doc_id)"
)


def check_held_versions(ctx: HealthContext) -> list[CheckResult]:
    """WARN while a newer version waits for a person; FAIL when a held one has a job or a passage (a stage that does
    not know the hold has worked on it: R-147-74)."""
    ctx.bound()
    waiting = waiting_versions(ctx.conn)
    held = [v for v in waiting if v.held]
    used = int(ctx.conn.execute(_USED_SQL, {"d": [v.doc_id for v in held]}).scalar_one())
    oldest = max((ctx.now - v.arrived).total_seconds() for v in waiting) if waiting else 0.0
    measured = {
        "version_hold": True,
        "held": len(held),
        "processed": len(waiting) - len(held),
        "held_without_an_open_item": sum(v.item_id is None for v in held),
        "held_but_used": used,
        "oldest_s": int(max(0.0, oldest)),
        "doc_ids": [str(v.doc_id) for v in waiting[:NAMED]],
    }
    return [
        _result(
            HELD_VERSIONS_ID,
            FAIL if used else WARN if waiting else OK,
            measured,
            "km.documents.meta 'held_version' and the open 'supersession' items (km.removal.versions.waiting_versions)",
            f"{used} held version(s) have a job or a passage: no person directed them"
            if used
            else f"{len(waiting)} newer version(s) wait for an admin: replace, keep beside or discard"
            if waiting
            else "no newer version waits",
        )
    ]


def check_file_steps(ctx: HealthContext) -> list[CheckResult]:
    """WARN while a removal's file step waits; FAIL when one is refused here or has failed: it needs a person."""
    ctx.bound()
    roots = _roots(ctx.conn, ctx.cfg.toml)
    if isinstance(roots, str):
        n = len(core.pending_file_steps(ctx.conn))
        if n == 0:
            steps: tuple[FileStepStatus, ...] = ()
        else:
            return _no_roots(FILE_STEPS_ID, f"{roots}, {n} step(s) wait")
    else:
        steps = core.file_step_report(ctx.conn, roots)
    refused = [s for s in steps if s.refusal is not None]
    failed = [s for s in steps if s.refusal is None and s.last_error is not None]
    return [
        _result(
            FILE_STEPS_ID,
            FAIL if refused or failed else WARN if steps else OK,
            {
                "pending": len(steps),
                "refused": len(refused),
                "failed": len(failed),
                "oldest_s": max((s.waiting_s for s in steps), default=0),
                "steps": [
                    {
                        "remove_audit_id": s.pending.remove_audit_id,
                        "doc_id": str(s.pending.doc_id),
                        "waiting_s": s.waiting_s,
                        "refusal": s.refusal.value if s.refusal else None,
                        "differs": list(s.differs),
                        "last_error": s.last_error,
                        "files": [p.path for p in s.problems],
                        "files_count": s.problem_count,
                    }
                    for s in (*refused, *failed, *(s for s in steps if s not in refused + failed))[
                        :NAMED
                    ]
                ],
            },
            "km.audit_log 'document.remove' without a finished 'document.remove.files' (km.removal.core.file_step_report)",
            f"{len(steps)} removed document(s) whose files may still be on disk: {len(refused)} refused here,"
            f" {len(failed)} failed"
            if steps
            else "every removed document's files are dealt with",
        )
    ]


_ABANDONED_SQL = text(
    "SELECT DISTINCT ref ->> 'sha256' FROM km.audit_log WHERE action = :a AND ref ->> 'state' = 'abandoned'"
)


def check_set_aside(ctx: HealthContext) -> list[CheckResult]:
    """FAIL when an entry is set aside and no pending step owns it. An abandoned step's are counted apart: a person has
    that list."""
    ctx.bound()
    roots = _roots(ctx.conn, ctx.cfg.toml)
    if isinstance(roots, str):
        return _no_roots(SET_ASIDE_ID, roots)
    # the steps are read on both sides of the listing: a removal that commits or finishes meanwhile is no finding
    owned = {p.sha256 for p in core.pending_file_steps(ctx.conn)}
    aside = files.set_aside_entries(roots, files.derived_census(roots))
    owned |= {p.sha256 for p in core.pending_file_steps(ctx.conn)}
    known = set(ctx.conn.execute(_ABANDONED_SQL, {"a": AUDIT_ACTION_FILES}).scalars())
    left = {sha: [e for e in es if e.exists() or e.is_symlink()] for sha, es in aside.items()}
    loose = [
        files.store_path(roots, e)
        for sha, es in sorted(left.items())
        if sha not in owned and sha not in known
        for e in es
    ]
    return [
        _result(
            SET_ASIDE_ID,
            FAIL if loose else OK,
            {
                "unowned": len(loose),
                "of_a_pending_step": sum(len(es) for sha, es in left.items() if sha in owned),
                "of_an_abandoned_step": sum(
                    len(es) for sha, es in left.items() if sha in known - owned
                ),
                "files": loose[:NAMED],
            },
            "'.<sha>.removing-*' under [paths].raw and the per-document derived trees, against the pending file steps",
            f"{len(loose)} set-aside file(s) no file step owns" if loose else "none left over",
        )
    ]


def check_stored_copies(ctx: HealthContext) -> list[CheckResult]:
    """FAIL when a document in the store has no stored copy under its own name. ``set_aside`` counts those whose bytes
    are still there under a set-aside name (D-2213 m-3): they can be given back."""
    ctx.bound()
    roots = _roots(ctx.conn, ctx.cfg.toml)
    if isinstance(roots, str):
        return _no_roots(STORED_COPIES_ID, roots)
    docs = _documents(ctx.conn)
    there: set[str] = set()
    for d in sorted(roots.raw.iterdir()):
        if re.fullmatch(r"[0-9a-f]{2}", d.name) and d.is_dir() and not d.is_symlink():
            there.update(e.name[:64] for e in d.iterdir() if e.name[:2] == d.name)
    missing = [s for s in docs if s not in there]
    if missing:  # a removal that went through meanwhile is no loss
        now = _documents(ctx.conn)
        missing = [s for s in missing if s in now]
    aside = {
        sha
        for sha, es in files.set_aside_entries(roots, files.derived_census(roots)).items()
        if any(e.is_relative_to(roots.raw) for e in es)
    }
    return [
        _result(
            STORED_COPIES_ID,
            FAIL if missing else OK,
            {
                "documents": len(docs),
                "missing": len(missing),
                "set_aside": sum(s in aside for s in missing),
                "doc_ids": [str(docs[s]) for s in missing[:NAMED]],
            },
            "km.documents.sha256 against [paths].raw/<sha[0:2]>/<sha>.*",
            f"{len(missing)} document(s) in the store without their stored copy"
            if missing
            else "every document has its stored copy",
        )
    ]


def _documents(conn: Connection) -> dict[str, uuid.UUID]:
    return {
        str(r[0]): r[1]
        for r in conn.execute(text("SELECT sha256, doc_id FROM km.documents ORDER BY sha256")).all()
    }


# =====================================================================================================================
# before maintenance
# =====================================================================================================================


@dataclass(frozen=True)
class MaintenanceReading:
    """Whether a server upgrade, a port or name change, or a rewrite of ``km.audit_log`` may go ahead."""

    pending: int
    #: of them, refused here already: finishing cannot help, a person decides (:func:`abandon_file_step`)
    refused: int

    @property
    def ready(self) -> bool:
        return self.pending == 0


def maintenance_reading(conn: Connection, roots: files.FileRoots) -> MaintenanceReading:
    """Read-only. Not ready: run ``km.removal.core.finish_file_steps``, then read again."""
    steps = core.file_step_report(conn, roots)
    return MaintenanceReading(len(steps), sum(s.refusal is not None for s in steps))


# =====================================================================================================================
# the act: a refused file step is abandoned
# =====================================================================================================================


class AbandonOutcome(StrEnum):
    ABANDONED = "abandoned"
    #: no pending file step under this id (finished, abandoned already, or never there)
    NOT_PENDING = "not_pending"
    #: the step can run here: finish it (``km.removal.core.finish_file_steps``)
    NOT_REFUSED = "not_refused"
    #: the refusal or the files are no longer what the person was shown; nothing was written
    STALE = "stale"
    #: the file roots given are production's, in a database that is not
    FILE_ROOTS = "file_roots_refused"
    #: the step's sha lock was not had within ``[removal].lock_timeout_s`` (a removal or an ingest of the same bytes
    #: holds it); nothing was written: try again
    LOCK_TIMEOUT = "lock_timeout"


@dataclass(frozen=True)
class RefusedStep:
    """A refused step as the person must see it before he abandons it."""

    remove_audit_id: int
    doc_id: uuid.UUID
    sha256: str
    refusal: StepRefusal
    differs: tuple[str, ...]
    #: every file and directory of the removed document that stays (``raw/…``, ``derived/…``), sorted
    leaves: tuple[str, ...]
    #: what may hold more of them and cannot be told: a capture that does not say whose it is, an unclassed subtree
    unread: tuple[str, ...]
    #: the same file was submitted again: the entries named by its hash belong to that document and are not listed
    resubmitted: bool


@dataclass(frozen=True)
class AbandonResult:
    outcome: AbandonOutcome
    step: RefusedStep | None = None
    audit_id: int | None = None


def refused_file_steps(
    conn: Connection, roots: files.FileRoots
) -> tuple[RefusedStep, ...] | AbandonOutcome:
    """Every pending file step that is refused here, with the files it leaves under ``roots`` (read-only). Under
    ``OtherRoots`` the document's files may lie under the roots its removal ran with: give those."""
    if isinstance(_own(conn, roots), str):
        return AbandonOutcome.FILE_ROOTS
    return tuple(
        _refused(conn, s, roots)
        for s in core.file_step_report(conn, roots)
        if s.refusal is not None
    )


def _refused(conn: Connection, s: FileStepStatus, roots: files.FileRoots) -> RefusedStep:
    assert s.refusal is not None
    tree_census = files.derived_census(roots)
    again = (
        conn.execute(
            text("SELECT 1 FROM km.documents WHERE sha256 = :s"), {"s": s.pending.sha256}
        ).first()
        is not None
    )
    captures, unknown = files.runaway_captures(roots, s.pending.doc_id)
    mine = list(captures)
    if not again:
        for es in files.document_entries(roots, s.pending.sha256, tree_census).values():
            mine.extend(es)
    return RefusedStep(
        remove_audit_id=s.pending.remove_audit_id,
        doc_id=s.pending.doc_id,
        sha256=s.pending.sha256,
        refusal=s.refusal,
        differs=s.differs,
        leaves=tuple(sorted(files.store_path(roots, e) for e in mine)),
        unread=tuple(
            sorted(
                [p.path for p in unknown]
                + [files.store_path(roots, roots.derived / t) for t in tree_census.unclassified]
            )
        ),
        resubmitted=again,
    )


def abandon_file_step(
    engine: Engine,
    seen: RefusedStep,
    roots: files.FileRoots,
    *,
    actor: str,
    toml: Mapping[str, object],
) -> AbandonResult:
    """A PERSON marks the refused step ``seen`` (as :func:`refused_file_steps` showed it to him) ABANDONED.

    Under the document's sha lock (a finisher of the same step waits, and then finds it closed) the step is read again:
    it must still be pending, still refused, and leave exactly the files he saw; otherwise nothing is written. Nothing
    is deleted, moved or opened for writing, now or later: the state leaves the pending list for good. The sha lock is
    waited for at most ``[removal].lock_timeout_s`` of ``toml`` (LOCK_TIMEOUT, nothing written; REVIEW-DEL5 m-8)."""
    if not names_a_person(actor):
        raise ValueError("actor: a file step is abandoned by a person (D-2208 (1))")
    lock_timeout_s = removal_levers(toml).lock_timeout_s
    try:
        return _abandon(engine, seen, roots, actor=actor, lock_timeout_s=lock_timeout_s)
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != core.LOCK_NOT_AVAILABLE:
            raise
        return AbandonResult(AbandonOutcome.LOCK_TIMEOUT)


def _abandon(
    engine: Engine, seen: RefusedStep, roots: files.FileRoots, *, actor: str, lock_timeout_s: int
) -> AbandonResult:
    with engine.begin() as conn:
        if isinstance(_own(conn, roots), str):
            return AbandonResult(AbandonOutcome.FILE_ROOTS)
        conn.execute(
            text("SELECT set_config('lock_timeout', :v, true)"), {"v": f"{lock_timeout_s * 1000}ms"}
        )
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:s))"), {"s": seen.sha256})
        steps = [
            s
            for s in core.file_step_report(conn, roots)
            if s.pending.remove_audit_id == seen.remove_audit_id
        ]
        if not steps:
            return AbandonResult(AbandonOutcome.NOT_PENDING)
        if steps[0].refusal is None:
            return AbandonResult(AbandonOutcome.NOT_REFUSED)
        now = _refused(conn, steps[0], roots)
        if now != seen:
            return AbandonResult(AbandonOutcome.STALE, step=now)
        ref = {
            "doc_id": str(now.doc_id),
            "sha256": now.sha256,
            "remove_audit_id": now.remove_audit_id,
            "state": "abandoned",
            "removed": {},
            "refusal": now.refusal.value,
            "differs": list(now.differs),
            "roots": roots.digest,
            "leaves": list(now.leaves),
            "unread": list(now.unread),
            "resubmitted": now.resubmitted,
        }
        audit_id = conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"
            ),
            {"a": actor, "ac": AUDIT_ACTION_FILES, "r": json.dumps(ref, sort_keys=True)},
        ).scalar_one()
        return AbandonResult(AbandonOutcome.ABANDONED, step=now, audit_id=int(audit_id))


__all__ = [
    "FILE_STEPS_ID",
    "HELD_VERSIONS_ID",
    "SET_ASIDE_ID",
    "STORED_COPIES_ID",
    "AbandonOutcome",
    "AbandonResult",
    "MaintenanceReading",
    "RefusedStep",
    "abandon_file_step",
    "check_file_steps",
    "check_held_versions",
    "check_set_aside",
    "check_stored_copies",
    "maintenance_reading",
    "refused_file_steps",
]
