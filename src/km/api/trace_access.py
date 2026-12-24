"""Trace access rule + the stored-answer block (session 138 lane L-B, B1; plan PLAN-UI-r1 §6 B1 + r2 folds B-1, M-7;
addendum D-IMPL-394).

ACCESS (owner GO R-138-12 / OI-783, recorded in D-IMPL-394): a trace — and everything hung off it (its answer, saved
names, second opinions) — is readable by the user who asked it or by an admin. Any other caller gets **404, never
403**: a 403 would tell a non-owner that the id exists (an id oracle). Before this lane GET /traces/{id} had no
ownership check at all (require_user only).

The answer block is what the Ask view needs to re-render an answer exactly as delivered: the persisted markdown, the
derived terminal status, the delivered citation list (persisted from migration 0062 on; rebuilt for older answers only
where provable, else ``citations: null`` + ``citations_reason: "not_reconstructible"``), the structured coverage
record and the post-check record. Lane s147-inlinepics (R-147-23) adds ``pictures``: the pictures its cited sources
point at (``km.api.cited_pictures``), derived when served.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text

from km.api.auth import UserCtx
from km.api.cited_pictures import PICTURES_KEY, answer_pictures
from km.common.db import Plane, current_plane
from km.retrieval.citations import (
    CITATIONS_PERSISTED,
    answer_status,
    reconstruct_citations,
)
from km.retrieval.trace import load_trace

__all__ = ["can_read_trace", "load_accessible_trace", "require_accessible_trace", "answer_block"]


def can_read_trace(user: UserCtx, trace_user_id: str, plane: Plane | None = None) -> bool:
    """Corpus: own user or admin. Personal plane: OWN USER ONLY — the admin role grants nothing there (R-141b-3;
    CONTRACTS 3.7). ``plane`` defaults to the plane of the current request.

    Row-level security already hides another store's trace; this is the same rule in code, so that it does not
    rest on one layer (tests/integration/api/test_pus_trace_layers.py shows each layer holding alone)."""
    if (plane or current_plane()) == "personal":
        return trace_user_id == user.user_id
    return user.role == "admin" or trace_user_id == user.user_id


def load_accessible_trace(conn: Any, trace_id: UUID, user: UserCtx) -> dict:
    """The full trace row, or HTTP 404 when it does not exist OR the caller may not read it."""
    row = load_trace(conn, trace_id)
    if row is None or not can_read_trace(user, str(row["user_id"])):
        raise HTTPException(status_code=404, detail=f"trace {trace_id} not found")
    return row


def require_accessible_trace(conn: Any, trace_id: UUID, user: UserCtx) -> str:
    """The trace's user_id when the caller may read it (a cheap existence + owner read), else HTTP 404."""
    owner = conn.execute(
        text("SELECT user_id FROM km.retrieval_traces WHERE trace_id = :t"), {"t": trace_id}
    ).scalar_one_or_none()
    if owner is None or not can_read_trace(user, str(owner)):
        raise HTTPException(status_code=404, detail=f"trace {trace_id} not found")
    return str(owner)


def _requested_language(trace_router: dict) -> str:
    """ "auto" unless the ask named an answer language (B4 records it on the trace router only when explicit)."""
    chosen = (trace_router or {}).get("answer_language_target")
    if isinstance(chosen, str) and chosen:
        return chosen
    return "auto"


def answer_block(conn: Any, trace: dict, *, pictures: bool = True, cfg: Any = None) -> dict | None:
    """The trace's delivered answer, or None when it has no answer row.

    ``pictures`` (review L-4 (c)): False for a reader that never shows them (verify, the conversation exports); the
    block then has no ``pictures`` key and no picture is looked up. ``cfg`` is the route's own configuration, so the
    pictures' image scope reads km.toml once per request, not once per answer (review L-4 (b))."""
    answer_id = trace.get("answer_id")
    if answer_id is None:
        return None
    row = (
        conn.execute(
            text(
                "SELECT answer_id, markdown, composer_version, post_check, answer_language,"
                "       tensions_rendered, created_at, citations"
                "  FROM km.answers WHERE answer_id = :a"
            ),
            {"a": answer_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    post_check = row["post_check"] if isinstance(row["post_check"], dict) else None
    if row["citations"] is not None:
        citations, reason = row["citations"], CITATIONS_PERSISTED
    else:
        citations, reason = reconstruct_citations(
            conn,
            router=trace.get("router") or {},
            selected=trace.get("selected") or [],
            post_check=post_check,
        )
    coverage = (post_check or {}).get("coverage")
    block = {
        "answer_id": row["answer_id"],
        "markdown": row["markdown"],
        "status": answer_status(post_check),
        "answer_language": row["answer_language"],
        "answer_language_requested": _requested_language(trace.get("router") or {}),
        "created_at": row["created_at"],
        "composer_version": row["composer_version"],
        "coverage": coverage if isinstance(coverage, dict) else None,
        "citations": citations,
        "citations_reason": reason,
        "tensions_rendered": [str(t) for t in (row["tensions_rendered"] or [])],
        "post_check": post_check,
    }
    if pictures:
        # R-147-23 (lane s147-inlinepics): the pictures the CITED sources point at, derived now on this request's own
        # plane (never persisted, so an older answer has them too); km.api.cited_pictures, never raises.
        block[PICTURES_KEY] = answer_pictures(conn, row["markdown"], citations, cfg=cfg)
    return block
