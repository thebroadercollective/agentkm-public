"""Admin API (Wave 3b Task 8): quarantine dashboard + job monitor.

All routes require ``role='admin'`` (``require_admin`` → 401/403). Mutating
actions are audited within the same transaction as the mutation (pinned).

- ``GET  /admin/quarantine``: quarantined/rejected docs PLUS region-scoped
  quarantines on otherwise-active docs (``doc_regions`` rows exist without a
  doc-level quarantine — don't hide three bad chapters just because the
  textbook is active), PLUS extract-gate-flagged docs (see below).

  **Degraded regions (OI-143).** ``doc_regions.status`` spans the whole
  ``km.doc_status`` enum, and two producers write ``'degraded'``: the residual
  truncated-chunk recorder (``EXTRACT_TRUNCATED``) and the OCR force-accept path
  (``OCR_NO_TEXT`` / ``OCR_RUNAWAY``). This route used to filter
  ``status = 'quarantined'`` in BOTH the region subquery and the row-selection
  ``EXISTS``, so a degraded-only doc appeared nowhere at all — invisible-but-kept,
  the OI-29 class. Both now read ``status IN ('quarantined','degraded')`` (they must
  widen together: widening one alone yields either a row with empty ``regions`` or a
  populated ``regions`` array nobody can reach), and every region object carries
  ``region_status`` so page LOSS and kept-but-degraded stay distinguishable. This is a
  deliberate semantics change: force-accepted docs re-enter the quarantine dashboard
  as ``region_status='degraded'`` rows on ``status='active'`` documents.
  ``quarantined_at`` is derived from the audit log
  (``apply_quarantine``/``reject`` audit rows) — the documents table
  deliberately has no such column; NULL for rows quarantined outside the
  audited paths (e.g. hand-seeded fixtures).

  **Extract-gate flags (session-4 D-1/D-10; OI-99 added ``threshold``).** The extract
  stage flags a doc by writing ``documents.meta.extract_gate`` = ``{"code",
  "citation_fail_rate", "grounding_failures", "raw_claims", "threshold"}`` INSTEAD of
  quarantining it, and KEEPS its claims — so the doc stays ``status='active'``. Since
  R-122-13 / R-122-25 this holds at EVERY citation-fail rate, 100 % included: the D-4 hard
  ceiling that once quarantined above 0.50 is retired, so a CITATION_FAIL row here is always a
  flag. (A document quarantined CITATION_FAIL before the retirement keeps that code until an
  identify re-run releases it.)
  ``threshold`` (OI-99) is the effective ``gate_citation_fail_max`` the doc was judged
  against; pre-OI-99 rows have no such key, so the two config generations are
  distinguishable forever in the DB. Nothing else in this codebase reads
  an arbitrary ``meta`` key (the title is read via documents.title), so a flag
  no query surfaces would be a silent degradation — the exact class OI-29 records.
  This is the query that makes it visible; it is load-bearing, not garnish.

  Three deliberate NON-conflations, because a flag is not a quarantine:
  1. ``quarantine_code`` stays NULL for flagged docs — it is not synthesized from
     the gate ``code``. The gate payload rides its own ``extract_gate`` key.
  2. ``extract_gate_advisory`` is a NEW audit action and is grouped SEPARATELY from
     ``quarantine``/``reject``: it drives ``flagged_at``, never ``quarantined_at``.
     A doc whose claims were kept must never carry a quarantine timestamp.
  3. Ordering falls back to ``flagged_at`` so flagged docs sort by recency with the
     rest rather than sinking to the NULL tail.

  Returning ``status='active'`` rows is NOT new here — the ``doc_regions`` branch
  above has always done so (``test_region_scoped_quarantine_on_active_doc_appears``).
- ``POST /admin/quarantine/{doc_id}/rerun``: the FR-I13 remedy path —
  delegates to ``km.ingest.quarantine.rerun(conn, doc_id, 'identify', actor)``
  which owns the ``{"rerun": n}`` nonce + stage-validity rules (do NOT
  reimplement); additionally audited as ``admin.quarantine.rerun`` with the
  acting admin, in the SAME transaction as the enqueue.
- ``GET  /admin/jobs``: per-(stage, status) counts (reuses
  ``orchestrator.core.progress``), oldest queued ``run_after``/age per stage,
  and the last 20 failures. The jobs table has no ``error``/``updated_at``
  columns — the pinned response keys map to ``reason_code`` (the failure
  handler writes the exception summary there) and ``claimed_at`` (last claim
  before the terminal failure).

THE SHARED STORE'S DOCUMENTS (W11-DEL lane DEL-6, OI-1145; W11-DEL r1 A45.2, A45.5; R-147-70 .. R-147-74):

- ``GET  /admin/documents``: the documents, paged and filtered, each newer version that waits for a person
  marked (``waiting``: the stored version it would replace now, held or not, overtaken or not), with the
  removal's own state (``removal``: on or off, its list cap, the tables whose rule is not merged). Read-only.
- ``POST /admin/documents/preview``: what removing SEVERAL documents would remove (the attachment children
  that go with each, passages, facts, relations, pages touched, entities touched, running and queued jobs) and
  the confirmation values the removal asks back: the two counts and (OI-1260) ``confirm_digest``, the id-set
  digest of the documents that go. Read-only.
- ``POST /admin/documents/remove``: the removal (ACT-R) of SEVERAL documents through ``km.removal.core``: one
  transaction a document, a per-document result inside one response (A45.2), the file step after each commit.
  The request MUST carry the two counts the admin saw and MAY carry ``confirm_digest`` (an old client sends none:
  the counts alone are compared); when they no longer hold, nothing is removed (409 ``stale_confirmation`` with
  the values as they stand now). A document whose unit, read again under its locks, holds a document that was not
  confirmed (or one whose passages moved) is refused alone: outcome ``changed_since_confirmed`` (OI-1260).
- ``POST /admin/documents/{doc_id}/direct``: a person's direction of one newer version (replace, the default;
  keep beside; discard) through ``km.removal.versions``. REPLACE of a stored version and DISCARD ask the
  confirmation values of the document that goes (``confirm_digest`` optional, as for a removal).

These two acts are OFF while ``[removal].enabled`` is off, the version direction included (REVIEW-DEL5 m-2: its
keep-beside writes a link and lets a version in, and with no lever of its own it would be live the day this route
merged): 409 ``removal_disabled``, nothing changed. With the lever on the core refuses as the registry says (a
table whose rule is not merged: 409 ``pending_rules``). The two reads stay available: they change nothing.
Admin-only, corpus only (no scope: the route-census tests). A destructive route is a POST with a JSON body (the
session cookie is SameSite=Lax with no CSRF token). Ids, counts, classes and store paths only in every response.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import Connection, Engine, text

from km.api.auth import UserCtx
from km.api.deps import audit, request_engine, require_admin
from km.common.config import load_config
from km.graph.contract.levers import removal_levers
from km.ingest.intake import HELD_META_KEY
from km.ingest.quarantine import RERUN_REFUSALS
from km.ingest.quarantine import rerun as quarantine_rerun
from km.orchestrator import hold as _hold
from km.orchestrator.core import progress
from km.removal import census as _census
from km.removal import core as _rm_core
from km.removal import files as _rm_files
from km.removal import preview as _rm_preview
from km.removal import versions as _rm_versions
from km.removal.census import PlannedRule
from km.removal.contract import (
    BatchRefusal,
    BatchResult,
    DocumentResult,
    FileStep,
    FinishedFileStep,
    Policy,
)
from km.titles import overlay

router = APIRouter(prefix="/admin")

#: The dashboard's per-document region rollup, as a NAMED fragment so a test can assert what an
#: operator actually sees without pasting a second copy of this SQL (S75 seam round-1 fold m2 —
#: a duplicated query pins nothing). It reads ``d.doc_id`` from the enclosing query and returns
#: the `regions` array of every quarantined or degraded region row: the alertable record that
#: the S75 decision-10 `retrievable` scoping deliberately leaves untouched.
REGIONS_ROLLUP_SQL = """COALESCE((SELECT jsonb_agg(jsonb_build_object(
                                     'page_start', r.page_start,
                                     'page_end', r.page_end,
                                     'reason', r.quarantine_code,
                                     'region_status', r.status::text)
                                     ORDER BY r.page_start NULLS FIRST, r.page_end)
                                   FROM km.doc_regions r
                                  WHERE r.doc_id = d.doc_id
                                    AND r.status IN ('quarantined', 'degraded')),
                                '[]'::jsonb)"""


@router.get("/quarantine")
def quarantine_dashboard(user: Annotated[UserCtx, Depends(require_admin)]) -> list[dict]:
    shown = overlay.shown_sources()
    with request_engine().connect() as conn:
        rows = conn.execute(
            # f-string ONLY to splice the named REGIONS_ROLLUP_SQL fragment (fold m2) — a
            # module constant, never request data; every value below is still bound.
            text(
                f"""
                WITH quarantine_audit AS (
                    -- ONE grouped scan of audit_log, joined once below — a
                    -- correlated per-doc subquery would rescan the (unindexed)
                    -- audit_log for every dashboard row (T8-DA-3). The
                    -- extract_gate_advisory action rides the SAME scan (keeping
                    -- T8-DA-3's one-scan property) but is split back out by the
                    -- FILTERs below: an advisory flag is not a quarantine.
                    SELECT a.ref->>'doc_id' AS doc_id,
                           max(a.ts) FILTER (
                               WHERE a.action IN ('quarantine', 'reject')
                           ) AS quarantined_at,
                           max(a.ts) FILTER (
                               WHERE a.action = 'extract_gate_advisory'
                           ) AS flagged_at
                      FROM km.audit_log a
                     WHERE a.action IN ('quarantine', 'reject', 'extract_gate_advisory')
                     GROUP BY 1
                )
                SELECT d.doc_id, d.filename, d.status, d.quarantine_code,
                       qa.quarantined_at, qa.flagged_at,
                       d.meta->'extract_gate' AS extract_gate,
                       (SELECT count(*) FROM km.chunks c
                         WHERE c.doc_id = d.doc_id
                           AND NOT c.graphic_dropped) AS chunk_count,
                       {REGIONS_ROLLUP_SQL} AS regions, {overlay.COLUMNS}
                  FROM km.documents d
                  LEFT JOIN quarantine_audit qa ON qa.doc_id = d.doc_id::text
                 WHERE d.status IN ('quarantined', 'rejected')
                    OR EXISTS (SELECT 1 FROM km.doc_regions r
                                WHERE r.doc_id = d.doc_id
                                  AND r.status IN ('quarantined', 'degraded'))
                    OR d.meta ? 'extract_gate'
                 ORDER BY COALESCE(qa.quarantined_at, qa.flagged_at) DESC NULLS LAST,
                          d.ingested_at DESC
                """
            )
        ).mappings()
        return [
            {
                "doc_id": str(row["doc_id"]),
                "filename": row["filename"],
                "status": row["status"],
                "quarantine_code": row["quarantine_code"],
                "quarantined_at": row["quarantined_at"],
                # D-1: the advisory flag + its own timestamp, kept distinct from the
                # quarantine fields above. NULL for every non-flagged row.
                "extract_gate": row["extract_gate"],
                "flagged_at": row["flagged_at"],
                "regions": row["regions"],
                "chunk_count": row["chunk_count"],
                **overlay.field(row, shown),
            }
            for row in rows
        ]


@router.post("/quarantine/{doc_id}/rerun")
def quarantine_rerun_route(
    doc_id: uuid.UUID, user: Annotated[UserCtx, Depends(require_admin)]
) -> dict:
    with request_engine().begin() as conn:  # enqueue + both audit rows: ONE transaction
        row = conn.execute(
            text("SELECT status FROM km.documents WHERE doc_id = :d"), {"d": doc_id}
        ).first()
        if row is None:
            raise HTTPException(status_code=404, detail=f"unknown doc_id {doc_id}")
        # OI-992: identify skips a rejected or superseded document, so this route said "queued" for nothing
        if row.status in RERUN_REFUSALS:
            raise HTTPException(status_code=409, detail=RERUN_REFUSALS[row.status])
        # W11-DEL DEL-6 (DEL-5's fragment): a HELD newer version gets no job until a person directs it (OI-1214); a
        # rerun would queue one that identify skips, and this route would say "queued"
        held = conn.execute(
            text("SELECT 1 FROM km.documents WHERE doc_id = :d AND meta ? :k"),
            {"d": doc_id, "k": HELD_META_KEY},
        ).first()
        if held is not None:
            raise HTTPException(
                status_code=409,
                detail="held: this is a newer version that waits for a person; direct it first"
                " (POST /admin/documents/{doc_id}/direct)",
            )
        quarantine_rerun(conn, doc_id, "identify", user.user_id)
        audit(
            conn,
            actor=user.user_id,
            action="admin.quarantine.rerun",
            ref={"doc_id": str(doc_id), "stage": "identify"},
        )
    return {"doc_id": str(doc_id), "stage": "identify", "status": "queued"}


@router.get("/timeline/{doc_id}")
def document_timeline(
    doc_id: uuid.UUID,
    user: Annotated[UserCtx, Depends(require_admin)],
    limit: int = 200,
) -> dict:
    """OI-392 — what happened to this document, as one record.

    Admin-only, read-only, and BOUNDED (OI-201): every query is doc-scoped and index-backed or
    LIMIT-capped, ``limit`` is clamped server-side so a caller cannot ask for an unbounded read,
    and a statement_timeout wraps the lot. Nothing here touches an embedding column.

    ⚠ This GET writes NO audit row, deliberately. ``deps.audit`` is called explicitly by MUTATING
    endpoints (see the quarantine rerun above); auditing a READ would grow ``km.audit_log`` by one
    row per page refresh, on the very table whose unindexed growth this lane had to work around.

    The response carries ``disclosures`` and ``complete`` verbatim from the projection: a client
    that renders the counts without them is rendering lower bounds as measurements.
    """
    from km.common import timeline as _tl

    limit = max(1, min(int(limit), 500))
    with request_engine().connect() as conn:
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        try:
            tl = _tl.build_timeline(conn, str(doc_id), limit=limit)
        except LookupError:
            raise HTTPException(status_code=404, detail=f"unknown doc_id {doc_id}") from None
        hold = _hold.hold_of(conn, str(doc_id))

    doc = tl["document"]
    return {
        "document": {
            "doc_id": str(doc["doc_id"]),
            "sha256": doc["sha256"],
            "filename": doc["filename"],
            "source_type": doc["source_type"],
            "language": doc["language"],
            "status": doc["status"],
        },
        "artefacts": tl["artefacts"],
        "jobs": [
            {
                "job_id": j["job_id"],
                "stage": j["stage"],
                "status": j["status"],
                "attempts": j["attempts"],
                # plan OUTAGE Row 2: the free (outage / timeout) claims among `attempts` — display only
                "outage_requeues": j.get("outage_requeues", 0),
                "reason_code": j["reason_code"],
                "started_at": j["started_at"],
                "finished_at": j["finished_at"],
            }
            for j in tl["jobs"]
        ],
        "usage": tl["usage"],
        # plan OUTAGE Row 2 (H) (R-122-32): the document's open operator hold, or null (API only)
        "hold": hold,
        "regions": tl["regions"],
        "degradations": tl["degradations"],
        "audit": tl["audit"],
        "audit_window": tl["audit_window"],
        "disclosures": tl["disclosures"],
        "complete": tl["complete"],
        "limit": limit,
    }


#: The admin jobs view's OWN oldest-queued read (a second copy beside km health's jobs.queue_age).
#: Plan OUTAGE Row 2 (H): a held document's jobs are EXCLUDED (the claim's anti-join, composed from
#: hold.HELD_SQL) and counted in the response's ``held`` field instead. A module constant so the
#: lockstep pin (tests/unit/orchestrator/test_exhaustion_lockstep.py) can read it.
OLDEST_QUEUED_SQL = (
    "SELECT stage, min(run_after),"
    " EXTRACT(EPOCH FROM (now() - min(run_after)))::float"
    " FROM km.jobs WHERE status = 'queued' AND NOT " + _hold.HELD_SQL + " GROUP BY stage"
)


@router.get("/jobs")
def jobs_monitor(user: Annotated[UserCtx, Depends(require_admin)]) -> dict:
    with request_engine().connect() as conn:
        prog = progress(conn)
        jobs = prog["jobs"]  # per-(stage, status) counts (NFR-8 helper)
        oldest_queued = {
            stage: {"run_after": run_after, "age_seconds": age_seconds}
            for stage, run_after, age_seconds in conn.execute(text(OLDEST_QUEUED_SQL))
        }
        failures = [
            {
                "job_id": job_id,
                "stage": stage,
                "doc_id": str(doc_id) if doc_id is not None else None,
                "error": error,
                "attempts": attempts,
                "outage_requeues": outage_requeues,  # plan OUTAGE Row 2: display only
                "updated_at": updated_at,
            }
            for job_id, stage, doc_id, error, attempts, outage_requeues, updated_at in conn.execute(
                text(
                    "SELECT job_id, stage, doc_id, reason_code, attempts, outage_requeues,"
                    " claimed_at FROM km.jobs WHERE status = 'failed'"
                    " ORDER BY claimed_at DESC NULLS LAST, job_id DESC LIMIT 20"
                )
            )
        ]
    return {
        "jobs": jobs,
        "oldest_queued": oldest_queued,
        "failures": failures,
        "held": prog["held"],  # {documents, jobs_by_stage} (plan OUTAGE Row 2 (H), display only)
    }


# =====================================================================================================================
# THE SHARED STORE'S DOCUMENTS (W11-DEL lane DEL-6; the module docstring)
# =====================================================================================================================

#: The documents list's page size bounds (OI-201: no unbounded read).
DOCUMENTS_LIMIT_MAX: Final = 500
DOCUMENTS_LIMIT_DEFAULT: Final = 100
#: The list's statement budget.
DOCUMENTS_TIMEOUT_MS: Final = 30000
#: The preview's statement budget (its page count overlaps arrays per document; MIG.06).
PREVIEW_TIMEOUT_MS: Final = 120000
#: km.doc_status (migration 0001).
DocStatus = Literal[
    "intake", "processing", "quarantined", "active", "degraded", "rejected", "superseded"
]


def _corpus_only(request: Request) -> None:
    """The shared store's documents only: a request that names the personal scope (``X-KM-Scope``, CONTRACTS C-C 3.1)
    meant its owner's own store, which these routes never reach; it is refused rather than run on the shared store."""
    from km.pus.scope import SCOPE_HEADER

    if request.headers.get(SCOPE_HEADER, "corpus") != "corpus":
        raise HTTPException(
            status_code=409,
            detail="corpus_only: these routes act on the shared store; a personal store's documents are its"
            " owner's (/me/store)",
        )


def _removal_toml() -> Mapping[str, Any]:
    """The km.toml the removal reads (``[removal]``, ``[paths]``, ``[graph.pages]``). A test points it elsewhere."""
    return load_config().toml


def _removal_roots() -> _rm_files.FileRoots | None:
    """The file roots: None = km.toml [paths], which the core accepts in the production database only (D-2213). A test
    gives its own."""
    return None


def _removal_rules() -> Sequence[PlannedRule] | None:
    """The rules: None = the registry's SHARED plan (refused while a table's rule is not merged, P-2). A test gives its
    own plan, as the core's tests do."""
    return None


def removal_state(
    toml: Mapping[str, Any], rules: Sequence[PlannedRule] | None = None
) -> dict[str, Any]:
    """The removal's own state, as the list, the preview and the command show it: the lever, the list cap and the tables
    whose rule is not merged (of ``rules``, the plan the removal will run; None = the registry's SHARED plan)."""
    levers = removal_levers(toml)
    pending = (
        _census.pending(Policy.SHARED) if rules is None else [r.table for r in rules if r.pending]
    )
    return {
        "enabled": levers.enabled,
        "max_batch": levers.max_batch,
        "pending_rules": sorted(pending),
    }


_DOCUMENTS_WHERE: Final = (
    " WHERE (CAST(:q AS text) IS NULL OR d.filename ILIKE :q ESCAPE '\\'"
    " OR COALESCE(d.title, '') ILIKE :q ESCAPE '\\'" + overlay.SEARCH.replace(":p", ":q") + ")"
    " AND (CAST(:status AS text) IS NULL OR d.status = CAST(:status AS km.doc_status))"
    " AND (NOT CAST(:only_waiting AS boolean) OR d.doc_id = ANY(CAST(:waiting AS uuid[])))"
)
_DOCUMENTS_SQL: Final = (
    "SELECT d.doc_id, d.filename, d.title, d.status::text AS status, d.source_type, d.language,"
    f" d.ingested_at, d.supersedes, d.version_kept_of, {overlay.COLUMNS},"
    " (SELECT count(*) FROM km.chunks c WHERE c.doc_id = d.doc_id AND NOT c.graphic_dropped) AS passages"
    " FROM km.documents d" + _DOCUMENTS_WHERE + " ORDER BY d.ingested_at DESC, d.doc_id"
    " LIMIT :lim OFFSET :off"
)
_DOCUMENTS_COUNT_SQL: Final = "SELECT count(*) FROM km.documents d" + _DOCUMENTS_WHERE


def _escape_like(q: str) -> str:
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def waiting_json(w: _rm_versions.WaitingVersion) -> dict[str, Any]:
    """A version that waits for a person, as the list and the command show it (ids and times only)."""
    return {
        "old": str(w.old) if w.old is not None else None,
        "held": w.held,
        "item_id": str(w.item_id) if w.item_id is not None else None,
        "overtaken": w.overtaken,
        "arrived": w.arrived.isoformat(),
    }


def read_documents(
    conn: Connection,
    *,
    q: str = "",
    status: str | None = None,
    held: bool = False,
    offset: int = 0,
    limit: int = DOCUMENTS_LIMIT_DEFAULT,
    shown: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """One page of the shared store's documents, newest first, on the caller's (read-only) connection: the route's and
    the command's. ``limit`` is clamped to 1 .. 500. ``shown``: the title sources the route shows and searches
    (km.titles.overlay); the command passes none and names documents by their file name."""
    limit = max(1, min(int(limit), DOCUMENTS_LIMIT_MAX))
    offset = max(0, int(offset))
    waiting = {w.doc_id: w for w in _rm_versions.waiting_versions(conn)}
    p = {
        "q": f"%{_escape_like(q)}%" if q else None,
        "status": status,
        "only_waiting": held,
        "waiting": [str(d) for d in waiting],
        "lim": limit,
        "off": offset,
        "shown": sorted(shown),
    }
    total = int(conn.execute(text(_DOCUMENTS_COUNT_SQL), p).scalar_one())
    rows = conn.execute(text(_DOCUMENTS_SQL), p).mappings().all()
    return {
        "documents": [
            {
                "doc_id": str(r["doc_id"]),
                "filename": r["filename"],
                "title": r["title"],
                "status": r["status"],
                "source_type": r["source_type"],
                "language": r["language"],
                "ingested_at": r["ingested_at"],
                "passages": int(r["passages"]),
                "supersedes": str(r["supersedes"]) if r["supersedes"] else None,
                "version_kept_of": str(r["version_kept_of"]) if r["version_kept_of"] else None,
                "waiting": waiting_json(waiting[r["doc_id"]]) if r["doc_id"] in waiting else None,
                **overlay.field(r, shown),
            }
            for r in rows
        ],
        "total": total,
        "offset": offset,
        "limit": limit,
    }


@router.get("/documents")
def documents_list(
    request: Request,
    user: Annotated[UserCtx, Depends(require_admin)],
    q: str = "",
    status: DocStatus | None = None,
    held: bool = False,
    offset: int = 0,
    limit: int = DOCUMENTS_LIMIT_DEFAULT,
) -> dict:
    """The shared store's documents (A45.5), newest first, ``limit`` clamped to 1 .. 500. ``q`` matches the file name or
    the title; ``held=true`` lists only the newer versions that wait for a person (R-147-70). Read-only."""
    _corpus_only(request)
    toml = _removal_toml()
    shown = overlay.shown_sources()
    with request_engine().connect() as conn, conn.begin():
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text(f"SET LOCAL statement_timeout = {int(DOCUMENTS_TIMEOUT_MS)}"))
        page = read_documents(
            conn, q=q, status=status, held=held, offset=offset, limit=limit, shown=shown
        )
    return {**page, "removal": removal_state(toml, _removal_rules())}


class DocumentIds(BaseModel):
    doc_ids: list[uuid.UUID] = Field(min_length=1)


#: OI-1260 (F-2): a confirmation digest as km.removal.preview.confirm_digest writes it (64 lowercase hex).
CONFIRM_DIGEST_PATTERN: Final = r"^[0-9a-f]{64}$"


class RemoveBody(DocumentIds):
    #: the two values the preview showed (A45.2): every document that goes, children included, and their passages
    confirm_documents: int = Field(ge=0)
    confirm_passages: int = Field(ge=0)
    #: OI-1260 (F-2): the preview's ``confirm_digest``, OPTIONAL: without it the counts alone are compared
    confirm_digest: str | None = Field(default=None, pattern=CONFIRM_DIGEST_PATTERN)


def _distinct(ids: Sequence[uuid.UUID]) -> list[uuid.UUID]:
    return list(dict.fromkeys(ids))


def _refuse_over_cap(ids: Sequence[uuid.UUID], toml: Mapping[str, Any]) -> None:
    cap = removal_levers(toml).max_batch
    if len(_distinct(ids)) > cap:
        raise HTTPException(
            status_code=422,
            detail=f"over_batch_cap: at most {cap} documents a request ([removal].max_batch)",
        )


def preview_json(seen: _rm_preview.Preview) -> dict[str, Any]:
    return {
        "documents": [
            {
                "doc_id": str(d.doc_id),
                "exists": d.exists,
                "unit": [str(u) for u in d.unit],
                "passages": d.passages,
                "facts": d.facts,
                "relations": d.relations,
                "pages_touched": d.pages_touched,
                "entities_touched": d.entities_touched,
                "running_jobs": d.running_jobs,
                "queued_jobs": d.queued_jobs,
            }
            for d in seen.documents
        ],
        "confirm_documents": seen.total_documents,
        "confirm_passages": seen.total_passages,
        "confirm_digest": seen.digest,
    }


@router.post("/documents/preview")
def documents_preview(
    request: Request, body: DocumentIds, user: Annotated[UserCtx, Depends(require_admin)]
) -> dict:
    """What removing ``doc_ids`` would remove, and the confirmation values to send back with the removal (read-only;
    the list cap of the removal applies)."""
    _corpus_only(request)
    toml = _removal_toml()
    _refuse_over_cap(body.doc_ids, toml)
    with request_engine().connect() as conn, conn.begin():
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text(f"SET LOCAL statement_timeout = {int(PREVIEW_TIMEOUT_MS)}"))
        seen = _rm_preview.preview(conn, body.doc_ids)
    return {**preview_json(seen), "removal": removal_state(toml, _removal_rules())}


def file_step_state(step: FileStep) -> str:
    """One word for a file step: done | resubmitted (the sha-keyed files stay with the document that holds the same
    bytes again) | abandoned (a person abandoned it meanwhile: not a failure, REVIEW-DEL5 m-4) | refused (it may not run
    here: the class says why) | pending (it failed and runs again first thing next time)."""
    if step.error is None:
        return "resubmitted" if step.resubmitted else "done"
    if step.error == _rm_core.ABANDONED:
        return "abandoned"
    if step.refusal is not None:
        return "refused"
    return "pending"


def file_step_json(step: FileStep) -> dict[str, Any]:
    return {
        "state": file_step_state(step),
        "removed": dict(step.removed),
        "error": step.error,
        "problems": [x.ref() for x in step.problems],
        "problem_count": step.problem_count,
        "resubmitted": step.resubmitted,
        "raw_missing": step.raw_missing,
        "audit_id": step.audit_id,
    }


def document_result_json(d: DocumentResult) -> dict[str, Any]:
    return {
        "doc_id": str(d.doc_id),
        "outcome": d.outcome.value,
        "sha256": d.sha256,
        "counts": dict(d.counts),
        "ids": {k: list(v) for k, v in d.ids.items()},
        "parent": str(d.parent) if d.parent is not None else None,
        "files": file_step_json(d.files) if d.files is not None else None,
        "audit_id": d.audit_id,
        "reason": d.reason,
    }


def earlier_json(f: FinishedFileStep) -> dict[str, Any]:
    return {
        "remove_audit_id": f.pending.remove_audit_id,
        "doc_id": str(f.pending.doc_id),
        "sha256": f.pending.sha256,
        "files": file_step_json(f.step),
    }


def batch_json(res: BatchResult) -> dict[str, Any]:
    return {
        "documents": [document_result_json(d) for d in res.documents],
        "by_outcome": dict(res.by_outcome()),
        "earlier_file_steps": [earlier_json(f) for f in res.earlier_file_steps],
    }


#: A whole request refused before any document was touched: its status code (409: the store or the configuration
#: refuses it as it stands; 422: the request itself).
_REFUSAL_STATUS: Final[Mapping[BatchRefusal, int]] = {
    BatchRefusal.DISABLED: 409,
    BatchRefusal.PENDING_RULES: 409,
    BatchRefusal.FLIP_ORDER: 409,
    BatchRefusal.STALE_CONFIRMATION: 409,
    BatchRefusal.FILE_ROOTS: 409,
    BatchRefusal.DERIVED_TREE_UNCLASSIFIED: 409,
    BatchRefusal.OVER_BATCH_CAP: 422,
    BatchRefusal.EMPTY: 422,
}


def _refused(res: BatchResult, engine: Engine, ids: Sequence[uuid.UUID]) -> JSONResponse:
    assert res.refused is not None
    content: dict[str, Any] = {
        "detail": res.refused.value,
        "refused_detail": list(res.refused_detail),
        "earlier_file_steps": [earlier_json(f) for f in res.earlier_file_steps],
    }
    if res.refused is BatchRefusal.STALE_CONFIRMATION:
        # the values as they stand now (the form of POST /admin/users/{user_id}/delete's stale_confirm)
        with engine.connect() as conn, conn.begin():
            conn.execute(text("SET TRANSACTION READ ONLY"))
            now = _rm_preview.confirmation_now(conn, ids)
        content |= {
            "confirm_documents": now.documents,
            "confirm_passages": now.passages,
            "confirm_digest": now.digest,
        }
    return JSONResponse(status_code=_REFUSAL_STATUS[res.refused], content=content)


@router.post("/documents/remove", response_model=None)
def documents_remove(
    request: Request, body: RemoveBody, user: Annotated[UserCtx, Depends(require_admin)]
) -> dict | JSONResponse:
    """Remove ``doc_ids`` (ACT-R; A45.2 - A45.4): refused as a whole (409 / 422, nothing removed) or one result a
    document and a child removed with it (200, ``by_outcome`` counts them). Called outside any transaction: the core
    opens one a document."""
    _corpus_only(request)
    engine = request_engine()
    res = _rm_core.remove_documents(
        engine,
        body.doc_ids,
        actor=user.user_id,
        toml=_removal_toml(),
        roots=_removal_roots(),
        confirm=_rm_preview.Confirmation(
            documents=body.confirm_documents,
            passages=body.confirm_passages,
            digest=body.confirm_digest,
        ),
        rules=_removal_rules(),
    )
    if res.refused is not None:
        return _refused(res, engine, body.doc_ids)
    return batch_json(res)


class DirectBody(BaseModel):
    direction: Literal["replace", "keep_beside", "discard"]
    #: the stored version the admin was shown (the list's ``waiting.old``; null: it was gone)
    seen_old: uuid.UUID | None
    #: REPLACE of a stored version and DISCARD: the preview's two values of the document that goes
    confirm_documents: int | None = Field(default=None, ge=0)
    confirm_passages: int | None = Field(default=None, ge=0)
    #: OI-1260 (F-2): that preview's ``confirm_digest``, OPTIONAL (without it the counts alone are compared)
    confirm_digest: str | None = Field(default=None, pattern=CONFIRM_DIGEST_PATTERN)


#: What the route answers for a direction that was not done (km.removal.versions.DirectionOutcome).
_DIRECTION_REFUSALS: Final[Mapping[str, int]] = {
    "not_waiting": 409,
    "stale": 409,
    "not_possible": 409,
    "removal_refused": 409,
    "lock_timeout": 503,
}


def direction_json(r: _rm_versions.DirectionResult) -> dict[str, Any]:
    out: dict[str, Any] = {
        "doc_id": str(r.doc_id),
        "direction": r.direction.value,
        "outcome": r.outcome.value,
        "old": str(r.old) if r.old is not None else None,
        "audit_id": r.audit_id,
        "removal": None,
    }
    if r.removal is not None:
        out["removal"] = {
            "refused": r.removal.refused.value if r.removal.refused is not None else None,
            "refused_detail": list(r.removal.refused_detail),
            **batch_json(r.removal),
        }
    return out


def direction_needs_confirm(direction: _rm_versions.Direction, seen_old: uuid.UUID | None) -> bool:
    """REPLACE removes the stored version (when there is one), DISCARD the held one: both are removals and ask the
    counts back; KEEP_BESIDE removes nothing."""
    return direction is _rm_versions.Direction.DISCARD or (
        direction is _rm_versions.Direction.REPLACE and seen_old is not None
    )


@router.post("/documents/{doc_id}/direct", response_model=None)
def documents_direct(
    request: Request,
    doc_id: uuid.UUID,
    body: DirectBody,
    user: Annotated[UserCtx, Depends(require_admin)],
) -> dict | JSONResponse:
    """A person's direction of the newer version ``doc_id`` (R-147-70, R-147-74; km.removal.versions.direct_version).
    OFF while [removal].enabled is off (REVIEW-DEL5 m-2), keep-beside included."""
    _corpus_only(request)
    toml = _removal_toml()
    if not removal_levers(toml).enabled:
        return JSONResponse(status_code=409, content={"detail": BatchRefusal.DISABLED.value})
    direction = _rm_versions.Direction(body.direction)
    confirm: _rm_preview.Confirmation | None = None
    if direction_needs_confirm(direction, body.seen_old):
        if body.confirm_documents is None or body.confirm_passages is None:
            raise HTTPException(
                status_code=422,
                detail="this direction removes a document: send confirm_documents and confirm_passages as"
                " POST /admin/documents/preview shows them for the document that goes",
            )
        confirm = _rm_preview.Confirmation(
            documents=body.confirm_documents,
            passages=body.confirm_passages,
            digest=body.confirm_digest,
        )
    try:
        res = _rm_versions.direct_version(
            request_engine(),
            doc_id,
            direction,
            actor=user.user_id,
            toml=toml,
            seen_old=body.seen_old,
            roots=_removal_roots(),
            confirm=confirm,
            rules=_removal_rules(),
        )
    except ValueError as exc:  # the actor names no person: a fixed text of the module, no data
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    out = direction_json(res)
    if res.outcome is _rm_versions.DirectionOutcome.DONE:
        return out
    if res.outcome is _rm_versions.DirectionOutcome.STALE:
        # what waits now, so the screen can show it again
        with request_engine().connect() as conn:
            now = {w.doc_id: w for w in _rm_versions.waiting_versions(conn)}.get(doc_id)
        out["waiting"] = waiting_json(now) if now is not None else None
    return JSONResponse(
        status_code=_DIRECTION_REFUSALS[res.outcome.value],
        content={"detail": res.outcome.value, **out},
    )
