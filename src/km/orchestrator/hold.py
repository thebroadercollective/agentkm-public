"""The operator HOLD / RELEASE of a document (plan OUTAGE Row 2 (H); owner ruling R-122-32).

R-122-32: a job that alone keeps failing an otherwise idle engine retries FREE (no automatic charge — detection notifies
the admin, who acts); the admin's act is NEW, audited and reversible: hold the document (its jobs are not claimed) and
release it (they resume with NO penalty — hold and release never touch ``attempts`` or ``outage_requeues``).

WHERE THE HOLD LIVES: ``km.job_holds`` (migration 0054), one row per held document — the ONE carrier. A row present =
held. Document-keyed on purpose: a held document's running job that completes enqueues its successor fresh, and the
successor is born held too (a per-job mark would let it escape; a 'held' job status would redden progress()'s exact
histogram pin and could not re-status a running job).

THE FROZEN SHAPE (plan r6 NIT-5 — the watch lanes fork on it; a change is a cross-lane change the controller sequences):

* :data:`HELD_SQL` — the ONE held predicate, written against the UNALIASED ``km.jobs``; every reader composes it
  (``"AND NOT " + HELD_SQL`` for claimable, ``"AND " + HELD_SQL`` for held) and never re-spells it. A reader whose
  query aliases ``km.jobs`` composes :func:`held_sql` with its alias (r6-ctl NIT 2). Pinned by
  ``tests/unit/orchestrator/test_exhaustion_lockstep.py`` (a substring of every Python reader's SQL; the table's name
  appears nowhere in ``src/km`` or ``scripts/ops`` outside this module and ``migrations/``).
* ``progress(conn)["held"]`` = :func:`held_view` = ``{"documents": int, "jobs_by_stage": {stage: int}}`` — documents =
  rows of the hold table; jobs_by_stage = QUEUED jobs whose document is held, per stage.
* audit actions ``jobs.hold`` / ``jobs.release``.

THE INSTRUMENT (requeue.py's shape): :func:`plan_hold` / :func:`plan_release` are READ-ONLY (the dry run: run them
through :func:`dry_run_hold` / :func:`dry_run_release`, which open a ``READ ONLY`` transaction); refusals raise
:class:`HoldRefused` and write nothing; :func:`apply_hold` / :func:`apply_release` run on the CALLER's one transaction
(the hold row or its DELETE, ONE ``km.audit_log`` row and the post-state asserts land or roll back together). The
``km jobs hold`` / ``km jobs release`` click commands over this module live in ``src/km/cli/jobs.py`` (plan watch
lane C's commit 5).

A RUNNING job at hold time continues; the hold takes effect at its NEXT claim (at most one further cycle). A doc-less
job (doc_id NULL) can never be held (the stated gap: a ``--doc-id`` hold cannot reach it).
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection, Engine

#: THE held predicate (frozen shape). TRUE when the ``km.jobs`` row's document is held.
HELD_SQL = "EXISTS (SELECT 1 FROM km.job_holds h WHERE h.doc_id = km.jobs.doc_id)"

#: The open holds' count (r6-ctl NIT 1: core.py and the lever helper import this, never spell the table).
HELD_DOCS_SQL = "SELECT count(*) FROM km.job_holds"

#: The hold table's primary key (a racing second hold of one document raises on it; the CLI names it).
HOLD_PK_CONSTRAINT = "job_holds_pkey"
#: The hold table's bare name, for code that classifies tables (PUS km.pus.classification) without
#: re-spelling it (tests/unit/orchestrator/test_exhaustion_lockstep.py pins one spelling, here).
HOLD_TABLE = "job_holds"

HOLD_ACTION = "jobs.hold"
RELEASE_ACTION = "jobs.release"

#: The note every hold's ref carries (a running job's current claim is never cancelled).
RUNNING_NOTE = "running jobs continue; their next claim is held"


def held_sql(jobs_ref: str = "km.jobs") -> str:
    """:data:`HELD_SQL` for a query that refers to ``km.jobs`` as ``jobs_ref`` (an alias such as ``j``)."""
    if jobs_ref == "km.jobs":
        return HELD_SQL
    if not jobs_ref.isidentifier():
        raise ValueError(f"held_sql: {jobs_ref!r} is not an SQL alias")
    return HELD_SQL.replace("km.jobs.doc_id", f"{jobs_ref}.doc_id")


#: QUEUED jobs whose document is held, per stage (progress()'s ``held.jobs_by_stage``).
HELD_JOBS_BY_STAGE_SQL = (
    "SELECT stage, count(*) FROM km.jobs WHERE status = 'queued' AND "
    + HELD_SQL
    + " GROUP BY stage"
)


def held_documents(conn: Connection) -> int:
    return int(conn.execute(text(HELD_DOCS_SQL)).scalar_one())


def held_view(conn: Connection) -> dict[str, Any]:
    """``{"documents": int, "jobs_by_stage": {stage: int}}`` — the frozen ``progress()["held"]`` shape."""
    by_stage = {str(s): int(n) for s, n in conn.execute(text(HELD_JOBS_BY_STAGE_SQL))}
    return {"documents": held_documents(conn), "jobs_by_stage": by_stage}


_HOLD_ROW_SQL = text(
    "SELECT doc_id, held_at, actor, reason, audit_id FROM km.job_holds WHERE doc_id = :d"
)


def hold_of(conn: Connection, doc_id: uuid.UUID | str) -> dict[str, Any] | None:
    """The document's open hold ``{held_at, actor, reason, audit_id}`` or None (a PK read)."""
    row = conn.execute(_HOLD_ROW_SQL, {"d": str(doc_id)}).mappings().one_or_none()
    if row is None:
        return None
    return {
        "held_at": row["held_at"],
        "actor": row["actor"],
        "reason": row["reason"],
        "audit_id": int(row["audit_id"]),
    }


def doc_is_held(conn: Connection, doc_id: uuid.UUID | str) -> bool:
    """The PK read the dispatcher mirror uses for an open suspect episode (plan Row 3 (e), lane OUT-B)."""
    return hold_of(conn, doc_id) is not None


def held_doc_ids(conn: Connection, limit: int = 50) -> list[str]:
    """The held documents' ids (bounded), oldest hold first — for the release hints readers print."""
    rows = conn.execute(
        text("SELECT doc_id FROM km.job_holds ORDER BY held_at, doc_id LIMIT :n"), {"n": limit}
    )
    return [str(r[0]) for r in rows]


# ---------------------------------------------------------------------------------------------------------------------
# the instrument
# ---------------------------------------------------------------------------------------------------------------------


class HoldRefused(RuntimeError):
    """A hold / release that must not happen (nothing was written)."""


@dataclass
class HoldPlan:
    act: str  # "hold" | "release"
    doc_id: str
    reason: str
    actor: str
    via: str
    system_phase: str | None
    document: dict[str, Any]
    jobs: dict[str, dict[str, list[dict[str, int]]]]
    #: release only: the open hold being released
    hold: dict[str, Any] | None = None
    #: release only: the hold's recorded phase differs from now (display only — the release stays the admin's act)
    phase_warning: str | None = None
    suspect_alerts: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        """The dry run's printout (the CLI prints these; nothing else reads them)."""
        out = [
            f"{self.act} document {self.doc_id} ({self.document.get('filename')}, status "
            f"{self.document.get('status')}) — reason: {self.reason!r}, actor {self.actor}",
        ]
        for status in ("queued", "running", "failed"):
            for stage, jobs in sorted(self.jobs.get(status, {}).items()):
                ids = ", ".join(
                    f"{j['job_id']} (attempts {j['attempts']}, free {j['outage_requeues']})"
                    for j in jobs
                )
                out.append(f"  {status:7s} {stage}: {ids}")
        if self.act == "hold":
            out.append(f"  note: {RUNNING_NOTE}")
        if self.suspect_alerts:
            out.append(f"  open alerts naming this document as suspect: {self.suspect_alerts}")
        if self.phase_warning:
            out.append(f"  WARNING: {self.phase_warning}")
        return out


_DOC_SQL = text("SELECT filename, status::text AS status FROM km.documents WHERE doc_id = :d")
_JOBS_SQL = text(
    "SELECT job_id, stage, status, attempts, outage_requeues FROM km.jobs"
    " WHERE doc_id = :d AND status IN ('queued', 'running', 'failed') ORDER BY job_id"
)


def _jobs_snapshot(conn: Connection, doc_id: str) -> dict[str, dict[str, list[dict[str, int]]]]:
    snap: dict[str, dict[str, list[dict[str, int]]]] = {"queued": {}, "running": {}, "failed": {}}
    for r in conn.execute(_JOBS_SQL, {"d": doc_id}).mappings():
        snap[str(r["status"])].setdefault(str(r["stage"]), []).append(
            {
                "job_id": int(r["job_id"]),
                "attempts": int(r["attempts"]),
                "outage_requeues": int(r["outage_requeues"]),
            }
        )
    return snap


def _counters(snap: dict[str, dict[str, list[dict[str, int]]]]) -> dict[int, tuple[int, int]]:
    return {
        j["job_id"]: (j["attempts"], j["outage_requeues"])
        for by_stage in snap.values()
        for jobs in by_stage.values()
        for j in jobs
    }


def _suspect_alerts(conn: Connection, doc_id: str) -> list[str]:
    """Open alerts whose ref names this document as the suspect (plan Row 3 (e) keys). Bounded, never raises."""
    try:
        from km.health import store

        out = []
        for key, alert in store.open_alerts(conn).items():
            suspect = (alert.get("ref") or {}).get("suspect")
            if isinstance(suspect, dict) and str(suspect.get("doc_id")) == doc_id:
                out.append(key)
        return sorted(out)
    except Exception:  # noqa: BLE001 — a display field never blocks the act
        return []


def _base(conn: Connection, doc_id: uuid.UUID | str, reason: str) -> tuple[str, dict[str, Any]]:
    if not str(reason or "").strip():
        raise HoldRefused("--reason is empty: every hold and release records why")
    try:
        d = str(uuid.UUID(str(doc_id)))
    except ValueError as exc:
        raise HoldRefused(f"--doc-id {doc_id!r} is not a uuid") from exc
    doc = conn.execute(_DOC_SQL, {"d": d}).mappings().one_or_none()
    if doc is None:
        raise HoldRefused(f"document {d} does not exist")
    return d, {"filename": doc["filename"], "status": doc["status"]}


def plan_hold(
    conn: Connection,
    doc_id: uuid.UUID | str,
    *,
    reason: str,
    actor: str,
    system_phase: str | None,
    via: str = "cli",
) -> HoldPlan:
    """READ-ONLY. Refuses (HoldRefused) an empty reason, an unknown document, a document already held."""
    d, document = _base(conn, doc_id, reason)
    if hold_of(conn, d) is not None:
        raise HoldRefused(
            f'document {d} is already held (km jobs release --doc-id {d} --reason "<why>")'
        )
    return HoldPlan(
        act="hold",
        doc_id=d,
        reason=reason,
        actor=actor,
        via=via,
        system_phase=system_phase,
        document=document,
        jobs=_jobs_snapshot(conn, d),
        suspect_alerts=_suspect_alerts(conn, d),
    )


def plan_release(
    conn: Connection,
    doc_id: uuid.UUID | str,
    *,
    reason: str,
    actor: str,
    system_phase: str | None,
    via: str = "cli",
) -> HoldPlan:
    """READ-ONLY. Refuses an empty reason, an unknown document, a document that is not held. WARNS (display only) when
    the hold's recorded ``system_phase`` differs from now: a held job released in the other phase runs on that phase's
    engines (the retrieval dispatcher only observes) — release only after the phase returns."""
    d, document = _base(conn, doc_id, reason)
    hold = hold_of(conn, d)
    if hold is None:
        raise HoldRefused(f"document {d} is not held")
    held_phase = _hold_phase(conn, hold["audit_id"])
    warning = None
    if held_phase is not None and system_phase is not None and held_phase != system_phase:
        warning = (
            f"the hold was taken in [system].phase = {held_phase!r}, the phase is now "
            f"{system_phase!r}: its jobs would run on the {system_phase} engines — release only after "
            f"[system].phase returns to {held_phase!r}"
        )
    return HoldPlan(
        act="release",
        doc_id=d,
        reason=reason,
        actor=actor,
        via=via,
        system_phase=system_phase,
        document=document,
        jobs=_jobs_snapshot(conn, d),
        hold=hold,
        phase_warning=warning,
        suspect_alerts=_suspect_alerts(conn, d),
    )


def _hold_phase(conn: Connection, audit_id: int) -> str | None:
    ref = conn.execute(
        text("SELECT ref FROM km.audit_log WHERE id = :i AND action = :a"),
        {"i": audit_id, "a": HOLD_ACTION},
    ).scalar_one_or_none()
    if not isinstance(ref, dict):
        return None
    phase = ref.get("system_phase")
    return str(phase) if phase is not None else None


def _dry_run(engine: Engine, fn: Any, doc_id: uuid.UUID | str, kw: dict[str, Any]) -> HoldPlan:
    """``fn`` (a plan function) inside a ``READ ONLY`` transaction that is always rolled back."""
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            return fn(conn, doc_id, **kw)
        finally:
            trans.rollback()


def dry_run_hold(engine: Engine, doc_id: uuid.UUID | str, **kw: Any) -> HoldPlan:
    """:func:`plan_hold` inside a READ ONLY transaction (rolled back): the dry run writes nothing."""
    return _dry_run(engine, plan_hold, doc_id, kw)


def dry_run_release(engine: Engine, doc_id: uuid.UUID | str, **kw: Any) -> HoldPlan:
    """:func:`plan_release` inside a READ ONLY transaction (rolled back)."""
    return _dry_run(engine, plan_release, doc_id, kw)


_AUDIT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:actor, :action, CAST(:ref AS jsonb))"
    " RETURNING id"
)


def _audit(conn: Connection, actor: str, action: str, ref: dict[str, Any]) -> int:
    return int(
        conn.execute(
            _AUDIT_SQL, {"actor": actor, "action": action, "ref": json.dumps(ref, default=str)}
        ).scalar_one()
    )


def _assert_counters_unmoved(
    before: dict[int, tuple[int, int]], after: dict[int, tuple[int, int]], act: str
) -> None:
    moved = {
        j: (before[j], after[j]) for j in before.keys() & after.keys() if before[j] != after[j]
    }
    if moved:
        raise HoldRefused(
            f"post-state: the {act} moved attempts / outage_requeues of jobs {moved} — rolled back"
        )


def apply_hold(conn: Connection, plan: HoldPlan) -> int:
    """Write the hold row + ONE ``jobs.hold`` audit row on the CALLER's transaction; return the audit id.

    Re-plans inside the transaction (a hold taken since the dry run refuses; the ref's job snapshot is the one at
    apply time). Post-state ASSERTED, never printed: exactly one hold row naming this audit row, and no job's
    attempts / outage_requeues moved by the act. Any failure raises — the caller's transaction rolls back whole."""
    fresh = plan_hold(
        conn,
        plan.doc_id,
        reason=plan.reason,
        actor=plan.actor,
        system_phase=plan.system_phase,
        via=plan.via,
    )
    ref = {
        "act": "hold",
        "reason": fresh.reason,
        "via": fresh.via,
        "doc_id": fresh.doc_id,
        "document": fresh.document,
        "jobs": fresh.jobs,
        "system_phase": fresh.system_phase,
        "suspect_alerts": fresh.suspect_alerts,
        "note": RUNNING_NOTE,
    }
    audit_id = _audit(conn, fresh.actor, HOLD_ACTION, ref)
    conn.execute(
        text(
            "INSERT INTO km.job_holds (doc_id, actor, reason, audit_id)"
            " VALUES (:d, :actor, :reason, :aid)"
        ),
        {"d": fresh.doc_id, "actor": fresh.actor, "reason": fresh.reason, "aid": audit_id},
    )
    held = hold_of(conn, fresh.doc_id)
    if held is None or held["audit_id"] != audit_id:
        raise HoldRefused(f"post-state: no hold row for {fresh.doc_id} naming audit {audit_id}")
    _assert_counters_unmoved(
        _counters(fresh.jobs), _counters(_jobs_snapshot(conn, fresh.doc_id)), "hold"
    )
    plan.jobs = fresh.jobs
    return audit_id


def apply_release(conn: Connection, plan: HoldPlan) -> int:
    """DELETE the hold + ONE ``jobs.release`` audit row (ref names the hold's audit id and held_for_s) on the CALLER's
    transaction; return the audit id. Post-state ASSERTED: the hold row is gone, and the release moved no job's
    attempts / outage_requeues. The ref carries the job snapshot NOW beside the hold's (deltas readable by key)."""
    fresh = plan_release(
        conn,
        plan.doc_id,
        reason=plan.reason,
        actor=plan.actor,
        system_phase=plan.system_phase,
        via=plan.via,
    )
    hold = fresh.hold or {}
    held_at = hold.get("held_at")
    held_for_s = (
        round((datetime.now(tz=UTC) - held_at).total_seconds(), 3)
        if isinstance(held_at, datetime)
        else None
    )
    ref = {
        "act": "release",
        "reason": fresh.reason,
        "via": fresh.via,
        "doc_id": fresh.doc_id,
        "hold_audit_id": hold.get("audit_id"),
        "held_for_s": held_for_s,
        "jobs": fresh.jobs,
        "system_phase": fresh.system_phase,
        "phase_warning": fresh.phase_warning,
    }
    audit_id = _audit(conn, fresh.actor, RELEASE_ACTION, ref)
    deleted = conn.execute(
        text("DELETE FROM km.job_holds WHERE doc_id = :d"), {"d": fresh.doc_id}
    ).rowcount
    if deleted != 1 or hold_of(conn, fresh.doc_id) is not None:
        raise HoldRefused(
            f"post-state: the hold of {fresh.doc_id} was not removed ({deleted} rows)"
        )
    _assert_counters_unmoved(
        _counters(fresh.jobs), _counters(_jobs_snapshot(conn, fresh.doc_id)), "release"
    )
    plan.jobs = fresh.jobs
    plan.hold = fresh.hold
    return audit_id
