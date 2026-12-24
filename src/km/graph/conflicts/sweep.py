"""W-1 .. W-7 AND B-1 OF DESIGN-CONTRADICT-RETURN r1.2 (owner R-147-283 D1; lane s147-p1b): THE SWEEP.

A sweep compares every subject in scope again by queuing ordinary contradict jobs for it, in one fixed order, below
the chain's jobs and the continuations (:data:`PRIORITY`; E-1: an ingest's own conflicts go first). It decides nothing
itself: each job is the stage's own (W-1: prepare stays read-only, verdicts land per small job, K binds each, W-2), and
a capped subject is finished by its continuation (C-2). The sweep's own row (``km.conflict_sweeps``, migration 0098)
holds its sha, its reason, its cursor and its counts (W-5); ``--resume`` continues after the cursor.

W-3 ONE GENERATION: a subject retires its standing rows only against the union of one generation's jobs, when complete
(``coverage``). W-4 SCOPE: every subject with an eligible fact AND every subject of a standing row of the plane (through
its poles' current entities), with zero or one fact left included: cleanup needs no surviving pair. W-6: a change of the
plane's identity ends a running sweep as 'superseded' at its next step. W-7: no saved-answer table.

DONE is a READING, never a row: every job of the sweep has run and the coverage reads owed 0 AND partial 0 (C-1).
Refuses while the plane's acts are off (nothing would compare). Ids, counts, shas and closed words only."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from sqlalchemy import Connection, text

from km.graph.conflicts import plane
from km.graph.contract.fragments import hide_predicate

__all__ = ["BATCH", "PRIORITY", "STATES", "resume", "scope_count", "start", "status", "step"]

#: The closed states of a sweep row (km.conflict_sweeps.state; A-4).
RUNNING, QUEUED, SUPERSEDED = "running", "queued", "superseded"
STATES = (RUNNING, QUEUED, SUPERSEDED)
#: km.jobs claims by priority then id: a chain job is 5, a continuation 7, a sweep's job 8 (E-1; W: >= 7)
PRIORITY = 8
#: subjects a job (the dedupe batch cap of every contradict enqueue)
BATCH = 40
#: jobs queued in one transaction: a step commits its jobs and the cursor together
STEP_JOBS = 200

#: W-4: the eligible facts' subjects (the candidate predicate, the hold applied) and the standing rows' subjects.
_SCOPE = (
    "SELECT e FROM ("
    " SELECT c.entity_id AS e FROM km.claims c"
    " JOIN km.attributes a ON a.attribute_id = c.attribute_id AND a.status = 'canonical'"
    " JOIN km.documents d ON d.doc_id = c.doc_id AND d.status IN ('active', 'degraded')"
    " WHERE c.superseded_by IS NULL AND NOT c.advisory AND c.value_type <> 'text' AND c.cluster_id IS NOT NULL"
    f" AND {hide_predicate('c')}"
    " AND NOT (c.source_type::text = ANY(CAST(:hold_kinds AS text[]))"
    " AND (c.language = ANY(CAST(:hold_langs AS text[]))"
    " OR (c.source_type::text || '/' || c.language) = ANY(CAST(:hold_cells AS text[]))))"
    " UNION SELECT u.e FROM km.tensions t CROSS JOIN LATERAL (SELECT unnest(t.entity_ids) AS e UNION"
    " SELECT x.entity_id FROM km.claims x WHERE x.claim_id = ANY(t.pole_claims)) u"
    " WHERE t.retracted_at IS NULL AND (t.machine_state IS NOT NULL"
    " OR EXISTS (SELECT 1 FROM km.conflict_acts y WHERE y.tension_id = t.tension_id))"
    ") s"
)
_PARTIAL = "SELECT entity_id AS e FROM km.conflict_coverage WHERE state = 'partial'"
_ROW = (
    "SELECT sweep_id, config_sha, reason, partial_only, state, cursor, counts, actor, created_at, updated_at"
    " FROM km.conflict_sweeps"
)


def _scope(partial_only: bool) -> str:
    return _PARTIAL if partial_only else _SCOPE


def _hold(conn: Connection) -> dict[str, list[str]]:
    from km.claims.strata import contradiction_hold

    return contradiction_hold(conn).params()


def scope_count(conn: Connection, *, partial_only: bool = False) -> int:
    """How many subjects the sweep would queue (the dry run's reading)."""
    q = f"SELECT count(*) FROM ({_scope(partial_only)}) n"
    return int(conn.execute(text(q), _hold(conn)).scalar_one())


def _next(conn: Connection, cursor: str | None, n: int, partial_only: bool) -> list[str]:
    """The next ``n`` subjects after ``cursor`` in the fixed order (W-5)."""
    q = (
        f"SELECT t FROM (SELECT DISTINCT e::text AS t FROM ({_scope(partial_only)}) n) q"
        ' WHERE (CAST(:cur AS text) IS NULL OR t COLLATE "C" > CAST(:cur AS text) COLLATE "C")'
        ' ORDER BY t COLLATE "C" LIMIT :n'
    )
    return list(conn.execute(text(q), {**_hold(conn), "cur": cursor, "n": n}).scalars())


def _refuse_off() -> None:
    if not plane.acts_on():
        raise ValueError(
            "the conflict plane's acts are off ([graph.conflict].acts, the producer, the shared store): a sweep would"
            " compare nothing"
        )


def start(conn: Connection, *, reason: str, actor: str, partial_only: bool = False) -> int:
    """A new sweep row under the plane's identity now; its id. One running sweep a sha: resume that one instead."""
    _refuse_off()
    if not reason.strip():
        raise ValueError("a sweep needs a reason")
    sha = plane.config_sha(conn)
    running = conn.execute(
        text(f"{_ROW} WHERE state = :s AND config_sha = :sha ORDER BY sweep_id DESC LIMIT 1"),
        {"s": RUNNING, "sha": sha},
    ).first()
    if running is not None:
        raise ValueError(f"sweep {running.sweep_id} is running under this identity: --resume it")
    total = scope_count(conn, partial_only=partial_only)
    return int(
        conn.execute(
            text(
                "INSERT INTO km.conflict_sweeps (config_sha, reason, partial_only, state, counts, actor)"
                " VALUES (:sha, :r, :p, :s, CAST(:c AS jsonb), :a) RETURNING sweep_id"
            ),
            {
                "sha": sha,
                "r": reason.strip(),
                "p": partial_only,
                "s": RUNNING,
                "c": json.dumps({"scope": total, "subjects": 0, "jobs": 0}),
                "a": actor,
            },
        ).scalar_one()
    )


def step(conn: Connection, sweep_id: int, *, jobs: int = STEP_JOBS) -> dict[str, Any]:
    """Queue the sweep's next ``jobs`` jobs (``BATCH`` subjects each) and move its cursor, in the caller's transaction.
    W-6: under another identity the sweep ends 'superseded' and queues nothing."""
    from km.orchestrator.core import enqueue

    _refuse_off()
    row = conn.execute(text(f"{_ROW} WHERE sweep_id = :i FOR UPDATE"), {"i": sweep_id}).first()
    if row is None:
        raise ValueError(f"no sweep {sweep_id}")
    if row.state != RUNNING:
        return {"sweep": sweep_id, "state": row.state, "queued": 0}
    if row.config_sha != plane.config_sha(conn):
        _set(conn, sweep_id, SUPERSEDED, row.cursor, dict(row.counts))
        return {"sweep": sweep_id, "state": SUPERSEDED, "queued": 0}
    ids = _next(conn, row.cursor, BATCH * jobs, row.partial_only)
    counts = dict(row.counts)
    queued = 0
    for k in range(0, len(ids), BATCH):
        batch = ids[k : k + BATCH]
        payload = {
            "entity_ids": batch,
            "rerun": f"conflict-sweep-{sweep_id}-{batch[0]}",
            "sweep": sweep_id,
        }
        if enqueue(conn, "contradict", payload=payload, priority=PRIORITY):
            queued += 1
    counts["subjects"] = int(counts.get("subjects", 0)) + len(ids)
    counts["jobs"] = int(counts.get("jobs", 0)) + queued
    state = RUNNING if len(ids) == BATCH * jobs else QUEUED
    _set(conn, sweep_id, state, ids[-1] if ids else row.cursor, counts)
    return {"sweep": sweep_id, "state": state, "queued": queued, "subjects": len(ids)}


def _set(
    conn: Connection, sweep_id: int, state: str, cursor: str | None, counts: dict[str, Any]
) -> None:
    conn.execute(
        text(
            "UPDATE km.conflict_sweeps SET state = :s, cursor = :c, counts = CAST(:n AS jsonb), updated_at = now()"
            " WHERE sweep_id = :i"
        ),
        {"s": state, "c": cursor, "n": json.dumps(counts, sort_keys=True), "i": sweep_id},
    )


def run(
    begin: Callable[[], Any],
    sweep_id: int,
    *,
    jobs: int = STEP_JOBS,
    beat: Callable[[dict], None] | None = None,
) -> dict[str, Any]:
    """Step the sweep until every subject in scope is queued, one committed transaction a step (``begin()`` yields a
    connection in a new transaction), so an interruption resumes from the last committed cursor."""
    out: dict[str, Any] = {}
    while True:
        with begin() as conn:
            out = step(conn, sweep_id, jobs=jobs)
        if beat is not None:
            beat(out)
        if out["state"] != RUNNING:
            return out


def resume(conn: Connection) -> int:
    """The sweep ``--resume`` continues: the newest running one under the plane's identity now."""
    _refuse_off()
    got = conn.execute(
        text(f"{_ROW} WHERE state = :s AND config_sha = :sha ORDER BY sweep_id DESC LIMIT 1"),
        {"s": RUNNING, "sha": plane.config_sha(conn)},
    ).first()
    if got is None:
        raise ValueError("no running sweep under the plane's identity now: start one")
    return int(got.sweep_id)


_LEFT_SQL = text(
    "SELECT count(*) FROM km.jobs WHERE stage = 'contradict' AND status IN ('queued', 'running')"
    " AND payload ? 'sweep' AND (payload ->> 'sweep')::bigint = :i"
)


def status(
    conn: Connection, toml: Any, *, limit: int = 5, reading: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The newest sweeps, each with the state it READS now: a row of another identity reads 'superseded'; a queued one
    reads 'queued' while any contradict job is queued or running (its own, a continuation, a chain job), else 'done'
    when the coverage reads owed 0 AND partial 0 (C-1), else STALE: the queue is empty and subjects are still owed or
    partial after a sweep visit (OI-29's rule)."""
    from km.graph.conflicts import coverage

    sha = plane.config_sha(conn)
    rows = conn.execute(text(f"{_ROW} ORDER BY sweep_id DESC LIMIT :n"), {"n": limit}).all()
    out = []
    for r in rows:
        state = r.state
        left = int(conn.execute(_LEFT_SQL, {"i": r.sweep_id}).scalar_one())
        if r.config_sha != sha:
            state = SUPERSEDED
        elif state == QUEUED and left == 0:
            if reading is None:
                reading = coverage.overview(conn, toml)
            if reading["owed_by_a_queued_job"]:
                state = QUEUED  # the plane is still at work (a continuation, a chain job): not yet a reading
            elif reading["owed"] == 0 and reading["partial"] == 0:
                state = "done"
            else:
                state = "stale"
        out.append(
            {
                "sweep": int(r.sweep_id),
                "reason": r.reason,
                "partial_only": r.partial_only,
                "state": state,
                "jobs_left": left,
                "counts": dict(r.counts),
                "cursor": r.cursor,
                "config_sha": r.config_sha,
                "started": r.created_at,
                "updated": r.updated_at,
            }
        )
    return {"config_sha": sha, "sweeps": out}
