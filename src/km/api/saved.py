"""Saved answers (session 138 lane L-B, B3 / OI-784; plan PLAN-UI-r1 §6 B3; migration 0062 km.saved_answers).

A user names a question/answer pair for later re-review; the pair is keyed by (user, trace) and re-renders through
GET /traces/{id} (the B1 answer block). Every route acts on the CALLER's rows only. Saving needs read access to the
trace under the trace access rule (own user or admin — km.api.trace_access; 404 otherwise, never 403).

* ``GET    /saved``             — the caller's saved answers, newest first (bounded).
* ``POST   /saved``             — ``{trace_id, name}``; 409 when already saved (rename with PATCH).
* ``PATCH  /saved/{trace_id}``  — ``{name}``; 404 when the caller has not saved it.
* ``DELETE /saved/{trace_id}``  — 404 when the caller has not saved it.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from km.api.auth import UserCtx
from km.api.deps import request_engine, require_scope_user
from km.api.trace_access import require_accessible_trace

#: Postgres SQLSTATE for unique_violation.
UNIQUE_VIOLATION = "23505"

router = APIRouter(tags=["saved"])

#: The list read's bound (a user's saved set is small; this is a safety cap, not a page size).
SAVED_LIST_MAX = 500
NAME_MAX = 200

_SELECT = (
    "SELECT s.trace_id, s.name, s.created_at, t.query, t.ts, (t.answer_id IS NOT NULL) AS has_answer"
    "  FROM km.saved_answers s JOIN km.retrieval_traces t USING (trace_id)"
)


def _clean_name(v: str) -> str:
    v = " ".join(v.split())
    if not 1 <= len(v) <= NAME_MAX:
        raise ValueError(f"name must be 1..{NAME_MAX} characters after trimming")
    return v


class SaveBody(BaseModel):
    trace_id: UUID
    name: str = Field(max_length=4 * NAME_MAX)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _clean_name(v)


class RenameBody(BaseModel):
    name: str = Field(max_length=4 * NAME_MAX)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _clean_name(v)


def _one(conn, user_id: str, trace_id: UUID) -> dict | None:
    row = (
        conn.execute(
            text(_SELECT + " WHERE s.user_id = :u AND s.trace_id = :t"),
            {"u": user_id, "t": trace_id},
        )
        .mappings()
        .one_or_none()
    )
    return dict(row) if row is not None else None


@router.get("/saved")
def list_saved(user: Annotated[UserCtx, Depends(require_scope_user)]) -> list[dict]:
    with request_engine().connect() as conn:
        rows = (
            conn.execute(
                text(_SELECT + " WHERE s.user_id = :u ORDER BY s.created_at DESC LIMIT :n"),
                {"u": user.user_id, "n": SAVED_LIST_MAX},
            )
            .mappings()
            .all()
        )
    return [dict(r) for r in rows]


@router.post("/saved", status_code=201)
def save_answer(body: SaveBody, user: Annotated[UserCtx, Depends(require_scope_user)]) -> dict:
    engine = request_engine()
    try:
        with engine.begin() as conn:
            require_accessible_trace(conn, body.trace_id, user)
            conn.execute(
                text("INSERT INTO km.saved_answers (user_id, trace_id, name) VALUES (:u, :t, :n)"),
                {"u": user.user_id, "t": body.trace_id, "n": body.name},
            )
            row = _one(conn, user.user_id, body.trace_id)
    except IntegrityError as exc:
        # Session 138 lane L-FIX (backend review NIT-12): only a unique violation (the PK) is "already saved"; any
        # other constraint is a real error, never masked as a duplicate.
        if getattr(exc.orig, "sqlstate", None) != UNIQUE_VIOLATION:
            raise
        raise HTTPException(
            status_code=409, detail="this answer is already saved; rename it instead"
        ) from exc
    assert row is not None  # inserted in this transaction
    return row


@router.patch("/saved/{trace_id}")
def rename_saved(
    trace_id: UUID, body: RenameBody, user: Annotated[UserCtx, Depends(require_scope_user)]
) -> dict:
    with request_engine().begin() as conn:
        n = conn.execute(
            text("UPDATE km.saved_answers SET name = :n WHERE user_id = :u AND trace_id = :t"),
            {"n": body.name, "u": user.user_id, "t": trace_id},
        ).rowcount
        if n != 1:
            raise HTTPException(status_code=404, detail=f"no saved answer for trace {trace_id}")
        row = _one(conn, user.user_id, trace_id)
    assert row is not None
    return row


@router.delete("/saved/{trace_id}")
def delete_saved(trace_id: UUID, user: Annotated[UserCtx, Depends(require_scope_user)]) -> dict:
    with request_engine().begin() as conn:
        n = conn.execute(
            text("DELETE FROM km.saved_answers WHERE user_id = :u AND trace_id = :t"),
            {"u": user.user_id, "t": trace_id},
        ).rowcount
    if n != 1:
        raise HTTPException(status_code=404, detail=f"no saved answer for trace {trace_id}")
    return {"deleted": True}
