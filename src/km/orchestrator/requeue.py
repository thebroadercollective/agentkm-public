"""OI-481 (a) — the audited, dry-run-default re-queue INSTRUMENT behind `km jobs requeue` (PREEF P4).

Re-queues FAILED jobs that share one diagnosed mechanism — e.g. a `DispatchGroupDown` outage, which
the W8-5 drain act A3 cannot select (its TRANSIENT set, scripts/w8-5/drain/acts/a3_requeue_failed.py)
— with the A3 transition (queued, attempts 0, run_after now(), claim + model_width cleared, and —
R-122-15 — started_at / finished_at / reason_code cleared: a new start; and — plan OUTAGE, migration
0054 — outage_requeues 0, since 0054's CHECK outage_requeues <= attempts makes an attempts-only reset
fail loudly) and ONE `km.audit_log` row carrying every job id, its prior reason_code, prior
started_at, prior attempts and prior outage_requeues.

A HELD document's selected failed jobs (the hold table of km.orchestrator.hold; R-122-32) are
LISTED by the dry run, never refused: after the transition they sit queued and are not claimed until
`km jobs release`.

WHO may run `--apply` is unchanged: A3 is the OWNER's act (R-118-17). This module is the instrument,
never a delegation.

Nothing here commits: the caller owns the ONE transaction (the CLI's `engine.begin()`), so the
update, the audit row and the post-state assert land or roll back together.

Refusals (any one blocks an apply; a dry run prints them and exits non-zero too):
  * the selection is empty;
  * a selected row has a RUNNING job of its stage on the same doc_id — or, for a NULL-doc row
    (regen_pages), on the same regen target (OI-589, `_RACE_PREDICATE`) — so a re-queue would
    race it; or a job named by `--job-id` is not `failed`;
  * the dispatcher's /status is unreadable, reports a phase other than the system phase, has NO
    engine of the stage's capability, or reports any such engine DOWN or stalled. A stage with no
    model capability (identify, parse, …) skips the engine check and says so.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from km.dispatch.config import _CLAIM_PLANE_STAGES as _DISPATCH_CLAIM_PLANE_STAGES
from km.orchestrator.hold import HELD_SQL

AUDIT_ACTION = "jobs.requeue"

#: The claim-plane stages — the DISPATCHER's own set, imported, never re-declared (Fable r1
#: MINOR-3): their model is the extraction endpoint in `ingestion` and km-generate in `retrieval`
#: (switch 2, CLAUDE.md). The private name is imported on purpose — it is the single source of
#: truth `DispatchConfig.lane_for` reads; tests/unit/test_requeue_stage_lockstep.py pins it.
_CLAIM_PLANE_STAGES = _DISPATCH_CLAIM_PLANE_STAGES

#: Stage -> dispatcher capabilities whose engines the stage's jobs call. `ocr` includes `ocr_dots`
#: (the hybrid layout path, D-IMPL-305); `figure` is the km-ocr VLM call; `embed` both families.
#: Hand-kept (the dispatcher owns no stage->capability map): a model stage MISSING here would skip
#: the engine check (fail-OPEN), so tests/unit/test_requeue_stage_lockstep.py pins that every
#: stage `DispatchConfig.lane_for` admits outside `bench` has a non-empty capability set.
_STAGE_CAPABILITIES: dict[str, tuple[str, ...]] = {
    "extract": ("extract",),
    "ocr": ("ocr", "ocr_dots"),
    "figure": ("ocr",),
    "embed": ("embed_text", "embed_visual"),
}


#: Session 147 K3 CF-1 (lane L1a; review of PLAN-K3 r0 MAJOR-1, D-2137): the new graph's model stage whose engine is
#: PHASE-resolved like the claim plane's but is NOT the claim-plane endpoint. `link` decides candidates on the
#: adjudication plane's endpoint (DESIGN-KG r1.5 1.5.5 "the plane's verdict call on the phase-resolved endpoint it
#: uses today"): the extraction engine in `ingestion`, km-adjudication (capability `adjudicate`) in `retrieval`
#: ([adjudication].retrieval_endpoint). `admit` is NOT listed: its default arm is code-only (D-1816 (a)); its km-decide
#: arm logs in shadow and must never block a requeue of a code-only job. Both stages are admitted in lane `bench` by
#: the dispatcher (km.dispatch.config.DispatchConfig.lane_for), as the standing adjudication's calls are today; a lane
#: of their own is a contract change through lane L1 (CONTRACT-K3 section 5).
_PHASED_STAGE_CAPABILITIES: dict[str, dict[str, tuple[str, ...]]] = {
    "link": {"ingestion": ("extract",), "retrieval": ("adjudicate",)},
}


class RequeueRefused(RuntimeError):
    """A refusal holds; nothing was written."""


class RequeueError(RuntimeError):
    """The transition did not land as planned; the caller's transaction must roll back."""


@dataclass(frozen=True)
class Scope:
    stage: str
    reason_codes: tuple[str, ...]
    finished_from: datetime | None = None
    finished_to: datetime | None = None
    job_ids: tuple[int, ...] = ()

    def as_ref(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "reason_codes": list(self.reason_codes),
            "finished_from": self.finished_from.isoformat() if self.finished_from else None,
            "finished_to": self.finished_to.isoformat() if self.finished_to else None,
            "job_ids": list(self.job_ids),
        }


@dataclass(frozen=True)
class JobRow:
    job_id: int
    stage: str
    doc_id: str | None
    status: str
    reason_code: str | None
    attempts: int
    started_at: datetime | None
    finished_at: datetime | None
    #: free (outage) re-queues among `attempts` (migration 0054); the charged count is the difference
    outage_requeues: int = 0

    def as_ref(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "stage": self.stage,
            "doc_id": self.doc_id,
            "reason_code": self.reason_code,
            "prior_attempts": self.attempts,
            "prior_outage_requeues": self.outage_requeues,
            "prior_started_at": self.started_at.isoformat() if self.started_at else None,
            "prior_finished_at": self.finished_at.isoformat() if self.finished_at else None,
        }


@dataclass
class Plan:
    scope: Scope
    take: list[JobRow] = field(default_factory=list)
    leave: list[JobRow] = field(default_factory=list)
    running: list[JobRow] = field(default_factory=list)
    named_not_failed: list[JobRow] = field(default_factory=list)
    named_missing: list[int] = field(default_factory=list)
    #: TAKE rows' documents that are HELD (hold.HELD_SQL) — listed, never a refusal
    held_doc_ids: list[str] = field(default_factory=list)


_COLS = (
    "job_id, stage, doc_id::text AS doc_id, status, reason_code, attempts, started_at,"
    " finished_at, outage_requeues"
)

#: The held TAKE rows' documents — composed from hold.HELD_SQL (unaliased km.jobs), never re-spelled.
_HELD_TAKE_SQL = (
    "SELECT DISTINCT doc_id::text FROM km.jobs WHERE job_id = ANY(:take) AND "
    + HELD_SQL
    + " ORDER BY 1"
)

#: The A3 transition (OI-481 + R-122-15 + the 0054 outage_requeues reset) and its post-state.
_A3_UPDATE_SQL = (
    "UPDATE km.jobs SET status = 'queued', attempts = 0, outage_requeues = 0, run_after = now(),"
    " claimed_by = NULL, claimed_at = NULL, model_width = NULL,"
    " started_at = NULL, finished_at = NULL, reason_code = NULL"
    " WHERE job_id = ANY(:ids) AND status = 'failed' RETURNING job_id"
)
_A3_POST_SQL = (
    "SELECT count(*) FROM km.jobs WHERE job_id = ANY(:ids) AND status = 'queued'"
    " AND attempts = 0 AND outage_requeues = 0 AND claimed_by IS NULL AND model_width IS NULL"
    " AND started_at IS NULL AND finished_at IS NULL AND reason_code IS NULL"
)


#: OI-589 — when does a selected FAILED row `t` race a RUNNING row `j` of the same stage?
#:   * doc-scoped rows race on equal doc_id;
#:   * NULL-doc rows (regen_pages: entity / topic page jobs) race on the regen TARGET — payload
#:     kind + coalesce(entity_id, topic_slug), the expression the regen coalescing read uses
#:     (km.synth.regen_pages._QUEUED_TARGETS_SQL). Payload equality would never match: every batch
#:     carries its own `rerun` nonce. Two NULL-doc rows with NO recognisable target (kind and
#:     target both NULL, e.g. a contradict batch) are NOT DISTINCT and so race (fail-safe refuse).
#: The retired predicate `t.doc_id IS NOT DISTINCT FROM j.doc_id` made every running regen job
#: race every failed one, so `km jobs requeue --stage regen_pages` refused while any ran.
_RACE_PREDICATE = (
    "((t.doc_id IS NOT NULL AND t.doc_id = j.doc_id)"
    " OR (t.doc_id IS NULL AND j.doc_id IS NULL"
    " AND (t.payload ->> 'kind') IS NOT DISTINCT FROM (j.payload ->> 'kind')"
    " AND COALESCE(t.payload ->> 'entity_id', t.payload ->> 'topic_slug')"
    " IS NOT DISTINCT FROM COALESCE(j.payload ->> 'entity_id', j.payload ->> 'topic_slug')))"
)


def _rows(conn: Connection, sql: str, params: Mapping[str, Any]) -> list[JobRow]:
    return [
        JobRow(
            job_id=int(r.job_id),
            stage=r.stage,
            doc_id=r.doc_id,
            status=r.status,
            reason_code=r.reason_code,
            attempts=int(r.attempts),
            started_at=r.started_at,
            finished_at=r.finished_at,
            outage_requeues=int(r.outage_requeues),
        )
        for r in conn.execute(text(sql), dict(params)).all()
    ]


def capabilities_for_stage(stage: str, phase: str) -> tuple[str, ...]:
    if stage in _CLAIM_PLANE_STAGES:
        return ("extract",) if phase == "ingestion" else ("generate",)
    if stage in _PHASED_STAGE_CAPABILITIES:
        return _PHASED_STAGE_CAPABILITIES[stage].get(phase, ())
    return _STAGE_CAPABILITIES.get(stage, ())


def plan_requeue(conn: Connection, scope: Scope, *, lock: bool = False) -> Plan:
    """Select the rows in scope (TAKE), every other failed row it LEAVES, and the conflicts.

    `lock=True` (the apply path only) takes `FOR UPDATE` on the TAKE rows; the dry run never
    locks, so it can run inside a READ ONLY transaction.
    """
    if not scope.reason_codes:
        raise ValueError("at least one reason_code is required")
    windowed = scope.finished_from is not None or scope.finished_to is not None
    win_sql = ""
    params: dict[str, Any] = {
        "stage": scope.stage,
        "rcs": list(scope.reason_codes),
        "ids": list(scope.job_ids),
        "wf": scope.finished_from,
        "wt": scope.finished_to,
    }
    if scope.finished_from is not None:
        win_sql += " AND finished_at >= :wf"
    if scope.finished_to is not None:
        win_sql += " AND finished_at <= :wt"
    ids_sql = " AND job_id = ANY(:ids)" if scope.job_ids else ""
    take = _rows(
        conn,
        f"SELECT {_COLS} FROM km.jobs WHERE status = 'failed' AND stage = :stage"
        f" AND reason_code = ANY(:rcs){win_sql}{ids_sql} ORDER BY job_id"
        + (" FOR UPDATE" if lock else ""),
        params,
    )
    take_ids = [r.job_id for r in take]
    params["take"] = take_ids
    leave_scope = win_sql if windowed else " AND stage = :stage"
    leave = _rows(
        conn,
        f"SELECT {_COLS} FROM km.jobs WHERE status = 'failed'{leave_scope}"
        " AND NOT (job_id = ANY(:take)) ORDER BY job_id",
        params,
    )
    running: list[JobRow] = []
    if take:
        running = _rows(
            conn,
            f"SELECT {_COLS} FROM km.jobs j WHERE j.status = 'running' AND j.stage = :stage"
            " AND EXISTS (SELECT 1 FROM km.jobs t WHERE t.job_id = ANY(:take)"
            f" AND {_RACE_PREDICATE}) ORDER BY j.job_id",
            params,
        )
    held_doc_ids: list[str] = []
    if take:
        held_doc_ids = [str(r[0]) for r in conn.execute(text(_HELD_TAKE_SQL), params).all()]
    named_not_failed: list[JobRow] = []
    named_missing: list[int] = []
    if scope.job_ids:
        named = _rows(
            conn, f"SELECT {_COLS} FROM km.jobs WHERE job_id = ANY(:ids) ORDER BY job_id", params
        )
        named_not_failed = [r for r in named if r.status != "failed"]
        seen = {r.job_id for r in named}
        named_missing = [j for j in scope.job_ids if j not in seen]
    return Plan(
        scope=scope,
        take=take,
        leave=leave,
        running=running,
        named_not_failed=named_not_failed,
        named_missing=named_missing,
        held_doc_ids=held_doc_ids,
    )


def held_lines(plan: Plan) -> list[str]:
    """The dry run's held-documents lines (display only — a hold is never a requeue refusal)."""
    if not plan.held_doc_ids:
        return []
    out = [
        f"held documents: {len(plan.held_doc_ids)} — their selected job(s) land queued but are"
        " NOT claimed until released (km jobs release --doc-id <uuid> --reason ...)"
    ]
    for d in plan.held_doc_ids:
        jobs = ", ".join(str(r.job_id) for r in plan.take if r.doc_id == d)
        out.append(f"  held  doc {d}: job(s) {jobs}")
    return out


def plan_refusals(plan: Plan) -> list[str]:
    out: list[str] = []
    if not plan.take:
        out.append("empty: no failed job matches the scope — nothing to re-queue")
    for r in plan.running:
        on = f"doc {r.doc_id}" if r.doc_id is not None else "a NULL-doc target (OI-589)"
        out.append(
            f"running: job {r.job_id} ({r.stage}) is running on {on}, which a"
            " selected row shares — a re-queue would race it"
        )
    for r in plan.named_not_failed:
        out.append(f"named job {r.job_id} ({r.stage}) is {r.status}, not failed")
    for j in plan.named_missing:
        out.append(f"named job {j} does not exist")
    return out


def dispatch_refusals(
    snap: Mapping[str, Any] | None,
    *,
    stage: str,
    phase: str,
    engine_capabilities: Mapping[str, str],
) -> tuple[list[str], dict[str, Any]]:
    """Refusals from the dispatcher's /status snapshot for the stage's capability engines.

    `engine_capabilities` maps engine name -> capability (from km.toml via `load_dispatch`; the
    snapshot itself does not carry it). Returns (refusals, evidence-for-the-audit-row).
    """
    caps = capabilities_for_stage(stage, phase)
    ev: dict[str, Any] = {"phase": phase, "capabilities": list(caps)}
    if not caps:
        ev["engine_check"] = "skipped: stage has no model capability"
        return [], ev
    if snap is None:
        ev["engine_check"] = "refused"
        return ["dispatcher /status unreadable — cannot verify the stage's engines are up"], ev
    out: list[str] = []
    snap_phase = snap.get("phase")
    ev["dispatcher_phase"] = snap_phase
    if snap_phase != phase:
        out.append(f"dispatcher phase {snap_phase!r} != system phase {phase!r} (wrong engine set)")
    engines = snap.get("engines") or {}
    stalled = set(snap.get("stalled") or [])
    checked = sorted(e for e in engines if engine_capabilities.get(e) in caps)
    ev["engines_checked"] = checked
    ev["engines"] = {
        e: {"down": bool((engines[e] or {}).get("down")), "stalled": e in stalled} for e in checked
    }
    if not checked:
        out.append(f"no engine of capability {list(caps)} in the dispatcher snapshot")
    for e in checked:
        if (engines[e] or {}).get("down"):
            out.append(f"engine {e} is DOWN per dispatcher /status")
        if e in stalled:
            out.append(f"engine {e} is stalled per dispatcher /status")
    ev["engine_check"] = "refused" if out else "clear"
    return out, ev


def summarise(rows: Sequence[JobRow]) -> dict[str, int]:
    c = Counter(f"{r.stage}|{r.reason_code}" for r in rows)
    return dict(sorted(c.items()))


def _write_audit(conn: Connection, *, actor: str, ref: dict[str, Any]) -> int:
    return int(
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref)"
                " VALUES (:actor, :action, CAST(:ref AS jsonb)) RETURNING id"
            ),
            {"actor": actor, "action": AUDIT_ACTION, "ref": json.dumps(ref)},
        ).scalar_one()
    )


def apply_requeue(
    conn: Connection,
    plan: Plan,
    *,
    actor: str,
    reason: str,
    dispatch_evidence: Mapping[str, Any],
) -> int:
    """The A3 transition + ONE audit row + the post-state assert, on the caller's transaction.

    R-122-15 (owner "A"): the A3 requeue is a NEW start — it also clears started_at, finished_at
    and reason_code (the audit ref keeps each job's priors). This departs, for this owner act
    only, from migration 0015's "started_at is the FIRST claim and includes the requeue wait",
    which was written for RETRIES; retries (core._CLAIM_SQL's COALESCE) are unchanged. It also
    resets outage_requeues (migration 0054): 0054's CHECK outage_requeues <= attempts refuses an
    attempts-only reset of an outage-cycled job, and the ref keeps prior_outage_requeues.

    Raises RequeueRefused (a refusal holds) or RequeueError (the rows moved under us / the
    post-state does not hold); either way the caller's transaction must roll back.
    """
    refusals = plan_refusals(plan)
    if refusals:
        raise RequeueRefused("; ".join(refusals))
    ids = [r.job_id for r in plan.take]
    moved = conn.execute(text(_A3_UPDATE_SQL), {"ids": ids}).all()
    if len(moved) != len(ids):
        raise RequeueError(f"updated {len(moved)} of {len(ids)} planned rows — rows moved")
    ref = {
        "act": AUDIT_ACTION,
        "owner_act": "A3 (R-118-17): the owner's act; this command is the instrument",
        "reason": reason,
        "via": "cli",
        "scope": plan.scope.as_ref(),
        "jobs": [r.as_ref() for r in plan.take],
        "left": {"count": len(plan.leave), "by_stage_reason": summarise(plan.leave)},
        "left_job_ids": [r.job_id for r in plan.leave],
        "dispatch": dict(dispatch_evidence),
    }
    audit_id = _write_audit(conn, actor=actor, ref=ref)
    post = conn.execute(text(_A3_POST_SQL), {"ids": ids}).scalar_one()
    if int(post) != len(ids):
        raise RequeueError(f"post-state: {post} of {len(ids)} rows queued")
    return audit_id
