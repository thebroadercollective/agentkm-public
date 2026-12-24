"""Targeted-probe route (Wave 3b Task 11, FR-R7/AC-4).

``POST /probe {trace_id, doc_id}`` → :class:`km.retrieval.probe.ProbeResult` as
JSON (pinned API contract). Requires an authenticated user; unknown trace or
document → 404 (``probe_document`` raises ValueError, mapped here).

The probe deliberately works on quarantined/rejected documents — explaining why
an ineligible document did not appear is the AC-4 point.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from km.api.ask import _effective_cfg, request_llm  # shared seams (T11-DA-5)
from km.api.auth import UserCtx
from km.api.deps import request_engine, require_scope_user
from km.api.trace_access import require_accessible_trace
from km.common.llm import LLMClient
from km.retrieval.probe import probe_document

router = APIRouter()


class ProbeRequest(BaseModel):
    trace_id: UUID
    doc_id: UUID


@router.post("/probe")
def probe_route(
    body: ProbeRequest,
    user: Annotated[UserCtx, Depends(require_scope_user)],
    llm: Annotated[LLMClient, Depends(request_llm)],
) -> dict:
    engine = request_engine()
    # Session 138 lane L-B (D-IMPL-394): the trace access rule — own user or admin, 404 for a foreign trace — binds the
    # probe too (it replays a trace's query and scores, the same data GET /traces/{id} guards).
    with engine.connect() as conn:
        require_accessible_trace(conn, body.trace_id, user)
    # Effective config through the same seam /ask uses (module-level client,
    # km.api.app.load_config monkeypatch point): T11-DA-5 unification.
    # probe_document takes the merged toml view (cfg_value-navigable dict).
    cfg = _effective_cfg(
        engine
    ).toml  # reads the corpus engine under a personal request (PUS-P4-H2)
    try:
        res = probe_document(engine, cfg, llm, trace_id=body.trace_id, doc_id=body.doc_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "doc_id": str(res.doc_id),
        "trace_id": str(res.trace_id),
        "best_chunk_id": str(res.best_chunk_id) if res.best_chunk_id is not None else None,
        "arm_scores": res.arm_scores,
        "rerank_score": res.rerank_score,
        "would_be_rank": res.would_be_rank,
        "doc_status": res.doc_status,
        "retrievable_chunks": res.retrievable_chunks,
        "explanation": res.explanation,
    }
