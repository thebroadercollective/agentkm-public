"""Synthesis page browse + topic advisory-promotion API (Wave 5 Task 14; Design §8).

Read surface over the projected claim store (invariant 2 — pages are projections,
never hand-edited; there is NO write path here that edits page text):

* ``GET /pages/{id}``            — the current published revision's markdown + metadata.
* ``GET /pages/{id}/revisions``  — the revision list (rev, hash, generator, diff_flagged).
* ``GET /pages/{id}/sources?marker=`` — (session 138 lane L-B, B6 / OI-776) the raw spans behind one marker.
* ``GET /pages/{id}/diff?from=&to=`` — a structured line diff between two revisions,
  built with ``difflib.SequenceMatcher`` (stdlib — no new heavy dep).

"SOURCE REMOVED" (W11-DEL D-04; R-147-72, R-147-73: old page revisions and past answers are KEPT and say so; lane
DEL-6): each revision of the list carries ``sources_gone``, the facts and relations it cites that are no longer in the
store (a document was removed, replaced by a newer version, or processed again in place: a fact id names its passage,
so the three cannot be told apart once the row is gone); the two marker-sources reads say ``gone`` when the marker's
fact or cluster is no longer in the store.

Plus the one page-side *human* action this wave ships:

* ``POST /pages/topic/{slug}/touch`` — advisory-promotion on first human touch
  (baseline §6.3). REVIEWER-GRANTABLE (``require_reviewer``: ``role='admin' OR
  can_adjudicate``) as of the **M9 amendment** (Wave 6b Task 1H, addendum
  D-IMPL-66) — supersedes this route's prior admin-only fence (D-IMPL-60/C2).
  Wave-6a plan constraint 11 originally grouped topic-touch with page_diff
  publish/keep under one reviewer-grantable surface; D-IMPL-60 reverted both to
  admin-only together (M9/FR-A2 scoped ``can_adjudicate`` to tensions only at
  the time), so the M9 amendment un-reverts both together too — topic-touch
  moves with page_diff publish/keep, the four claim-layer queues stay
  admin-only. It delegates to
  ``km.synth.project.promote_topic_advisory`` (which writes its own audit row) inside
  ONE transaction. No orchestrator stage ever calls it (Global constraint 4).
"""

from __future__ import annotations

import difflib
import re
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import text

from km.api.auth import UserCtx
from km.api.deps import request_engine, require_scope_reviewer, require_scope_user
from km.api.trace_access import load_accessible_trace
from km.synth.relation_span import locate_relation_span
from km.synth.types import plain_words
from km.titles import overlay

router = APIRouter(tags=["pages"])


# ---------------------------------------------------------------------------
# response models (pydantic at the boundary)
# ---------------------------------------------------------------------------
class PageView(BaseModel):
    page_id: str
    kind: str
    entity_id: str | None
    topic_slug: str | None
    title: str
    current_rev: int
    markdown: str | None  # None when the page has no published revision yet
    generator_version: str | None
    created_at: object | None


class RevisionMeta(BaseModel):
    rev: int
    claim_set_hash: str
    generator_version: str
    diff_flagged: bool
    is_current: bool
    created_at: object | None
    #: W11-DEL D-04: the facts and relations this revision cites that are no longer in the store ("source removed")
    sources_gone: int = 0


class DiffHunk(BaseModel):
    tag: str  # 'equal'|'insert'|'delete'|'replace'
    a_start: int
    b_start: int
    a: list[str]
    b: list[str]


class DiffView(BaseModel):
    page_id: str
    from_rev: int
    to_rev: int
    hunks: list[DiffHunk]


class TouchResult(BaseModel):
    topic_slug: str
    promoted: int


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _fetch_page(conn, page_id: uuid.UUID) -> dict:
    row = (
        conn.execute(
            text(
                "SELECT p.page_id, p.kind, p.entity_id, p.topic_slug, p.current_rev,"
                " e.canonical_name AS entity_name,"
                " e.status AS entity_status, e.merged_into"
                " FROM km.pages p LEFT JOIN km.entities e ON e.entity_id = p.entity_id"
                " WHERE p.page_id = :pid"
            ),
            {"pid": page_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"unknown page {page_id}")
    # OI-197: a page whose backing entity was merged away is not servable — it is a stale
    # projection of an entity that no longer exists (1,926 such pages in the run corpus, all
    # published and all directly fetchable). 410 Gone, not 404: the page DID exist and the
    # successor is knowable, so the client can follow the merge.
    if row["entity_id"] is not None and (
        row["entity_status"] == "merged" or row["merged_into"] is not None
    ):
        raise HTTPException(
            status_code=410,
            detail=(
                f"page {page_id} belongs to a merged entity"
                + (f" (merged into {row['merged_into']})" if row["merged_into"] else "")
            ),
        )
    return dict(row)


def _fetch_revision(conn, page_id: uuid.UUID, rev: int) -> dict | None:
    if rev <= 0:
        return None
    return (
        conn.execute(
            text(
                "SELECT rev, markdown, claim_set_hash, generator_version, diff_flagged, created_at"
                " FROM km.page_revisions WHERE page_id = :pid AND rev = :rev"
            ),
            {"pid": page_id, "rev": rev},
        )
        .mappings()
        .one_or_none()
    )


# ---------------------------------------------------------------------------
# GET /pages/{page_id}
# ---------------------------------------------------------------------------
@router.get("/pages/{page_id}")
def get_page(page_id: uuid.UUID, user: Annotated[UserCtx, Depends(require_scope_user)]) -> PageView:
    with request_engine().connect() as conn:
        page = _fetch_page(conn, page_id)
        current = _fetch_revision(conn, page_id, page["current_rev"])
    title = page["entity_name"] or page["topic_slug"] or str(page_id)
    return PageView(
        page_id=str(page["page_id"]),
        kind=page["kind"],
        entity_id=None if page["entity_id"] is None else str(page["entity_id"]),
        topic_slug=page["topic_slug"],
        title=title,
        current_rev=page["current_rev"],
        markdown=None if current is None else current["markdown"],
        generator_version=None if current is None else current["generator_version"],
        created_at=None if current is None else current["created_at"],
    )


# ---------------------------------------------------------------------------
# GET /pages/{page_id}/revisions
# ---------------------------------------------------------------------------
#: The page history's statement budget (the "source removed" count reads every cited id of every revision by its primary
#: key: bounded by the page's own revisions; recurring mistake 17).
REVISIONS_TIMEOUT_MS = 10000

#: W11-DEL D-04: per revision, its cited facts and relations whose rows are gone. A revision written before migration 0086
#: records no relation ids (NULL): its relations are not counted.
_REVISIONS_SQL = (
    "SELECT r.rev, r.claim_set_hash, r.generator_version, r.diff_flagged, r.created_at,"
    " (SELECT count(*) FROM unnest(r.contributing_claim_ids) AS c(id)"
    "   WHERE NOT EXISTS (SELECT 1 FROM km.claims k WHERE k.claim_id = c.id))"
    " + (SELECT count(*) FROM unnest(COALESCE(r.contributing_relation_ids, '{}'::uuid[])) AS x(id)"
    "   WHERE NOT EXISTS (SELECT 1 FROM km.relations rl WHERE rl.relation_id = x.id)) AS sources_gone"
    " FROM km.page_revisions r WHERE r.page_id = :pid ORDER BY r.rev DESC"
)


@router.get("/pages/{page_id}/revisions")
def list_revisions(
    page_id: uuid.UUID, user: Annotated[UserCtx, Depends(require_scope_user)]
) -> list[RevisionMeta]:
    with (
        request_engine().begin() as conn
    ):  # begin(): SET LOCAL needs a transaction; nothing is written
        conn.execute(text(f"SET LOCAL statement_timeout = {int(REVISIONS_TIMEOUT_MS)}"))
        page = _fetch_page(conn, page_id)
        rows = conn.execute(text(_REVISIONS_SQL), {"pid": page_id}).mappings().all()
    current = page["current_rev"]
    return [
        RevisionMeta(
            rev=r["rev"],
            claim_set_hash=r["claim_set_hash"],
            generator_version=r["generator_version"],
            diff_flagged=r["diff_flagged"],
            is_current=(r["rev"] == current),
            created_at=r["created_at"],
            sources_gone=int(r["sources_gone"]),
        )
        for r in rows
    ]


# ---------------------------------------------------------------------------
# GET /pages/{page_id}/diff?from=&to=
# ---------------------------------------------------------------------------
@router.get("/pages/{page_id}/diff")
def revision_diff(
    page_id: uuid.UUID,
    user: Annotated[UserCtx, Depends(require_scope_user)],
    from_rev: int = Query(..., alias="from", ge=1),
    to_rev: int = Query(..., alias="to", ge=1),
) -> DiffView:
    with request_engine().connect() as conn:
        _fetch_page(conn, page_id)  # 404 if the page is unknown
        a = _fetch_revision(conn, page_id, from_rev)
        b = _fetch_revision(conn, page_id, to_rev)
    if a is None:
        raise HTTPException(status_code=404, detail=f"page {page_id} has no revision {from_rev}")
    if b is None:
        raise HTTPException(status_code=404, detail=f"page {page_id} has no revision {to_rev}")
    # the words of the two: a page written again only gains the ids of its links, which is no difference (OI-1390)
    a_lines = plain_words(a["markdown"]).splitlines()
    b_lines = plain_words(b["markdown"]).splitlines()
    matcher = difflib.SequenceMatcher(a=a_lines, b=b_lines, autojunk=False)
    hunks = [
        DiffHunk(
            tag=tag,
            a_start=i1,
            b_start=j1,
            a=a_lines[i1:i2],
            b=b_lines[j1:j2],
        )
        for tag, i1, i2, j1, j2 in matcher.get_opcodes()
    ]
    return DiffView(page_id=str(page_id), from_rev=from_rev, to_rev=to_rev, hunks=hunks)


# ---------------------------------------------------------------------------
# POST /pages/topic/{slug}/touch  (advisory-promotion; reviewer-grantable per
# the M9 amendment — role='admin' OR can_adjudicate; D-IMPL-66)
# ---------------------------------------------------------------------------
@router.post("/pages/topic/{slug}/touch")
def touch_topic(
    slug: str, user: Annotated[UserCtx, Depends(require_scope_reviewer)]
) -> TouchResult:
    from km.synth.project import promote_topic_advisory

    with request_engine().begin() as conn:  # promotion + its audit row: ONE transaction
        promoted = promote_topic_advisory(conn, slug, actor_user_id=user.user_id)
    return TouchResult(topic_slug=slug, promoted=promoted)


# ---------------------------------------------------------------------------
# GET /pages/{page_id}/sources?marker=  (session 138 lane L-B, B6 / OI-776)
# ---------------------------------------------------------------------------
#: Row bound and the statement budget for the claim read (recurring mistake 17: bound every ad-hoc live query).
PAGE_SOURCES_LIMIT = 50
PAGE_SOURCES_TIMEOUT_MS = 5000
_CLUSTER_MARKER = re.compile(r"^c:([0-9a-fA-F-]{36})$")
_CLAIM_MARKER = re.compile(r"^claim:([^\s\[\]]{1,200})$")
_RELATION_MARKER = re.compile(r"^rel:([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$")

_SOURCES_SQL = (
    "SELECT cl.claim_id, cl.cluster_id,"
    "       (k.primary_claim_id IS NOT NULL AND cl.claim_id = k.primary_claim_id) AS is_primary,"
    "       cl.advisory, cl.doc_id,"
    f"       COALESCE(d.title, d.filename) AS doc_title, {overlay.COLUMNS},"
    "       cl.chunk_id, cl.char_start, cl.char_end, cl.quote, cl.language,"
    "       CASE WHEN ch.kind = 'visual' THEN ch.page END AS page"
    "  FROM km.claims cl"
    "  JOIN km.documents d ON d.doc_id = cl.doc_id"
    "  LEFT JOIN km.clusters k ON k.cluster_id = cl.cluster_id"
    "  LEFT JOIN km.chunks ch ON ch.chunk_id = cl.chunk_id"
    " WHERE {where} AND cl.superseded_by IS NULL"
    " ORDER BY is_primary DESC, cl.advisory ASC, cl.authority_tier ASC, cl.created_at ASC, cl.claim_id"
    " LIMIT :n"
)


@router.get("/pages/{page_id}/sources")
def page_sources(
    page_id: uuid.UUID,
    user: Annotated[UserCtx, Depends(require_scope_user)],
    marker: Annotated[str, Query(min_length=3, max_length=220)],
) -> dict:
    """The exact raw spans behind one assertion marker of a page (B6 / OI-776; plan PLAN-UI-r1 §6 B6 + r2 fold M-6).

    ``marker`` is the inside of a page's ``[[...]]`` marker: ``c:<cluster_id>`` (the cluster's member claims),
    ``claim:<claim_id>`` (that claim) or ``rel:<relation_id>`` (that relation, OI-1391). Read-only. Only a marker the page's CURRENT revision actually carries resolves
    (404 otherwise — this route is the page's sources pane, not a general claim reader). Rows: the cluster's PRIMARY
    claim first, then non-advisory before advisory (advisory rows are MARKED, never hidden), superseded claims
    EXCLUDED, the document title joined; at most ``PAGE_SOURCES_LIMIT`` rows (``truncated`` says more exist) under a
    ``statement_timeout``. Each row opens through GET /chunks/{chunk_id}/view?span_start=&span_end= (canonical span).
    """
    relation = _RELATION_MARKER.match(marker)
    where, params = ("", {}) if relation else _marker_where(marker)
    with (
        request_engine().begin() as conn
    ):  # begin(): SET LOCAL needs a transaction; nothing is written
        page = _fetch_page(conn, page_id)
        current = _fetch_revision(conn, page_id, page["current_rev"])
        if current is None or f"[[{marker}]]" not in (current["markdown"] or ""):
            raise HTTPException(
                status_code=404, detail=f"marker {marker!r} is not on page {page_id}"
            )
        if relation:
            sources, gone = _relation_source(conn, uuid.UUID(relation.group(1)))
            truncated = False
        else:
            rows = _marker_rows(conn, where, params)
            gone = not rows and _marker_gone(conn, marker)
            sources, truncated = _source_rows(rows), len(rows) > PAGE_SOURCES_LIMIT
    return {
        "page_id": str(page_id),
        "marker": marker,
        "sources": sources,
        "truncated": truncated,
        "gone": gone,
    }


def _marker_where(marker: str) -> tuple[str, dict]:
    """The claim filter for a ``c:<cluster_id>`` / ``claim:<claim_id>`` marker (422 for any other shape)."""
    m_cluster = _CLUSTER_MARKER.match(marker)
    m_claim = _CLAIM_MARKER.match(marker)
    if m_cluster is not None:
        return "cl.cluster_id = :key", {"key": uuid.UUID(m_cluster.group(1))}
    if m_claim is not None:
        return "cl.claim_id = :key", {"key": m_claim.group(1)}
    raise HTTPException(status_code=422, detail="marker must be c:<cluster_id> or claim:<claim_id>")


def _relation_source(conn, relation_id: uuid.UUID) -> tuple[list[dict], bool]:
    """The one source behind a ``rel:`` marker, as :func:`_source_rows`' rows, and whether the relation left the store.
    Its span is the one that let the page cite it (``km.synth.relation_span``: exact, once); none, no source."""
    r = (
        conn.execute(
            text(
                "SELECT r.quote, r.doc_id, r.chunk_id, ch.text, ch.char_start, ch.char_end, ch.language,"
                f"      ch.kind, COALESCE(d.title, d.filename) AS doc_title, {overlay.COLUMNS}"
                "  FROM km.relations r"
                "  JOIN km.chunks ch ON ch.chunk_id = r.chunk_id"
                "  JOIN km.documents d ON d.doc_id = r.doc_id"
                " WHERE r.relation_id = :r"
            ),
            {"r": relation_id},
        )
        .mappings()
        .one_or_none()
    )
    if r is None:
        return [], True
    span = (
        locate_relation_span(
            chunk_text=r["text"],
            chunk_char_start=r["char_start"],
            chunk_char_end=r["char_end"],
            quote=r["quote"],
        )
        if r["kind"] in ("text", "table")
        else None
    )
    if span is None:
        return [], False
    source = {
        "claim_id": None,
        "relation_id": str(relation_id),
        "cluster_id": None,
        "primary": False,
        "advisory": False,
        "doc_id": str(r["doc_id"]),
        "doc_title": r["doc_title"],
        "chunk_id": str(r["chunk_id"]),
        "span_start": span[0],
        "span_end": span[1],
        "excerpt": r["quote"],
        "language": r["language"],
        "page": None,
        **overlay.field(r, overlay.shown_sources()),
    }
    return [source], False


def _marker_gone(conn, marker: str) -> bool:
    """W11-DEL D-04: the marker's fact (``claim:``) or cluster (``c:``) is no longer in the store ("source removed"), as
    against one whose rows are all superseded. One primary-key read."""
    m_cluster = _CLUSTER_MARKER.match(marker)
    if m_cluster is not None:
        sql, key = "SELECT 1 FROM km.clusters WHERE cluster_id = :k", uuid.UUID(m_cluster.group(1))
    else:
        m_claim = _CLAIM_MARKER.match(marker)
        assert m_claim is not None  # _marker_where refused any other shape
        sql, key = "SELECT 1 FROM km.claims WHERE claim_id = :k", m_claim.group(1)
    return conn.execute(text(sql), {"k": key}).first() is None


def _marker_rows(conn, where: str, params: dict) -> list:
    """The bounded claim read behind one marker (caller's transaction; SET LOCAL statement_timeout)."""
    conn.execute(text(f"SET LOCAL statement_timeout = {int(PAGE_SOURCES_TIMEOUT_MS)}"))
    return list(
        conn.execute(
            text(_SOURCES_SQL.format(where=where)), {**params, "n": PAGE_SOURCES_LIMIT + 1}
        )
        .mappings()
        .all()
    )


def _source_rows(rows: list) -> list[dict]:
    shown = overlay.shown_sources()
    return [
        {
            "claim_id": r["claim_id"],
            "cluster_id": str(r["cluster_id"]) if r["cluster_id"] is not None else None,
            "primary": bool(r["is_primary"]),
            "advisory": bool(r["advisory"]),
            "doc_id": str(r["doc_id"]),
            "doc_title": r["doc_title"],
            "chunk_id": str(r["chunk_id"]) if r["chunk_id"] is not None else None,
            "span_start": r["char_start"],
            "span_end": r["char_end"],
            "excerpt": r["quote"],
            "language": r["language"],
            "page": r["page"],
            **overlay.field(r, shown),
        }
        for r in rows[:PAGE_SOURCES_LIMIT]
    ]


# ---------------------------------------------------------------------------
# GET /answers/{trace_id}/sources?marker=  (session 138 lane L-FIX, frontend review m9 / OI-776)
# ---------------------------------------------------------------------------
@router.get("/answers/{trace_id}/sources")
def answer_sources(
    trace_id: uuid.UUID,
    user: Annotated[UserCtx, Depends(require_scope_user)],
    marker: Annotated[str, Query(min_length=3, max_length=220)],
) -> dict:
    """The exact raw spans behind one ``[[claim:<id>]]`` / ``[[c:<cluster_id>]]`` marker of a DELIVERED ANSWER — a
    tension callout pole (FR-R5) — the answer counterpart of GET /pages/{id}/sources (same rows, order, bound and
    timeout). Trace access rule: own trace or admin, 404 otherwise (no id oracle). Only a marker the stored answer's
    markdown actually carries resolves (byte-exact ``[[marker]]`` containment of a code-written marker); 404
    otherwise — this is the answer's sources pane, not a general claim reader. Read-only."""
    where, params = _marker_where(marker)
    with (
        request_engine().begin() as conn
    ):  # begin(): SET LOCAL needs a transaction; nothing is written
        trace = load_accessible_trace(conn, trace_id, user)
        answer_id = trace.get("answer_id")
        markdown = (
            conn.execute(
                text("SELECT markdown FROM km.answers WHERE answer_id = :a"), {"a": answer_id}
            ).scalar_one_or_none()
            if answer_id is not None
            else None
        )
        if markdown is None or f"[[{marker}]]" not in markdown:
            raise HTTPException(
                status_code=404, detail=f"marker {marker!r} is not in the answer of {trace_id}"
            )
        rows = _marker_rows(conn, where, params)
        gone = not rows and _marker_gone(conn, marker)
    return {
        "trace_id": str(trace_id),
        "marker": marker,
        "sources": _source_rows(rows),
        "truncated": len(rows) > PAGE_SOURCES_LIMIT,
        "gone": gone,
    }
