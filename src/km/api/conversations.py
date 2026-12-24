"""Conversation routes (session 141 lane TURN row 2; DESIGN.md §4.4, §5.5, §8; API-CONTRACT v1.1 §3).

DARK: every route answers **404 ``{"detail": "conversations are not enabled"}``** while ``[conversation].enabled`` is
false — the SPA reads the lever from ``GET /ask/languages`` and never calls these then (API-CONTRACT §1).

* ``GET /conversations`` — the caller's conversations newest first (``mine=false``: every user's, admin only, 403
  otherwise), over ``km.conversation_list_v`` (pre-0063 single traces are ``materialised: false`` rows).
* ``GET /conversations/{id}`` — the conversation, its global source table (with ``available``), its visible turns
  (each with today's stored-answer block) and ``kb_changed`` (DESIGN §6.6). Re-render, never re-run (principle 5).
* ``PATCH /conversations/{id}`` — title / starred / archived / answer_language; owner only.
* ``GET /conversations/{id}/export.md`` — Markdown of every visible turn (or ``?turn=`` one) with a Sources list;
  ``export.html`` / ``export.pdf`` the same content as a self-contained web page / a PDF (OI-805,
  ``km.conversation.export``).
* ``POST /conversations/{id}/turns/{trace_id}/cancel`` — a user cancel (OI-807, R-142-147): the turn stops at its next
  step and is kept only as a cancelled attempt that history, Consolidate and every export skip.

Access (DESIGN §5.5, mirrors the trace rule): owner or admin may read, only the owner writes, anyone else gets 404
(never 403 — an id oracle); an admin's read of another user's conversation writes the ``conversation.read_other``
audit row, committed with the read (``km.conversation.access.require_conversation``).
"""

from __future__ import annotations

import re
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, field_validator

from km.api.auth import UserCtx
from km.api.deps import request_engine, require_scope_user
from km.api.trace_access import answer_block
from km.conversation import store
from km.conversation.config import conversation_config
from km.retrieval.answer_language import AUTO, supported_answer_languages
from km.retrieval.post_checks import cited_ids
from km.retrieval.trace import load_trace
from km.titles import overlay

__all__ = ["router", "conversation_detail", "export_markdown"]

router = APIRouter()

#: GET /conversations default page size (API-CONTRACT §3: ``limit=1..100``).
LIST_LIMIT_DEFAULT = 50
DISABLED_DETAIL = "conversations are not enabled"


def _load_config() -> Any:
    from km.api import app as app_module  # call time, so test monkeypatches of load_config apply

    return app_module.load_config()


def _conv_cfg(cfg: Any = None):
    """The validated ``[conversation]`` section of ``cfg`` (default: read now); 404 while the lever is off."""
    conv = conversation_config(cfg if cfg is not None else _load_config())
    if not conv.enabled:
        raise HTTPException(status_code=404, detail=DISABLED_DETAIL)
    return conv


@router.get("/conversations")
def list_conversations_route(
    user: Annotated[UserCtx, Depends(require_scope_user)],
    archived: Annotated[int, Query(ge=0, le=1)] = 0,
    starred: Annotated[int | None, Query(ge=0, le=1)] = None,
    limit: Annotated[int, Query(ge=1, le=store.LIST_LIMIT_MAX)] = LIST_LIMIT_DEFAULT,
    mine: bool = True,
) -> list[dict]:
    _conv_cfg()
    with request_engine().connect() as conn:
        return store.list_conversations(
            conn,
            user=user,
            archived=bool(archived),
            starred=None if starred is None else bool(starred),
            limit=limit,
            mine=mine,
        )


def conversation_detail(
    conn: Any,
    conversation_id: UUID,
    user: UserCtx,
    *,
    lease_s: int,
    pictures: bool = True,
    cfg: Any = None,
) -> dict:
    """API-CONTRACT §3 ``GET /conversations/{id}`` on ``conn`` (the caller commits the audit row). ``pictures`` and
    ``cfg`` go to every turn's :func:`km.api.trace_access.answer_block` (review L-4 (b), (c): the exports show no
    pictures; the route's configuration is read once, not once per turn)."""
    state = store.load_conversation(conn, conversation_id, user=user, write=False)
    available = store.source_availability(conn, state.sources.values())
    sources = [
        {
            "cite_n": n,
            "kind": row.identity.kind,
            "ref_id": str(row.identity.ref_id),
            "rev": row.identity.rev,
            "first_trace_id": row.first_trace_id,
            "available": bool(available.get(n, False)),
            "payload": dict(row.payload),
        }
        for n, row in sorted(state.sources.items())
    ]
    turns = []
    for t in state.turns:
        trace = load_trace(conn, t.trace_id) or {}
        turns.append(
            {
                "trace_id": t.trace_id,
                "turn_index": t.turn_index,
                "attempt": t.attempt,
                "turn_kind": t.turn_kind,
                "user_text": t.user_text,
                "standalone_query": t.standalone_query,
                "interpretation": dict(t.interpretation) if t.interpretation is not None else None,
                "finished_at": t.finished_at,
                "turn_error": t.turn_error,
                "interrupted": t.is_interrupted(lease_s),
                "answer": (
                    answer_block(conn, trace, pictures=pictures, cfg=cfg) if trace else None
                ),
                "attempts": t.attempts,
            }
        )
    return {
        "conversation": state.conversation_object(),
        "kb_changed": store.kb_changed(state.kb_marker, store.kb_marker(conn)),
        "sources": sources,
        "turns": turns,
    }


@router.get("/conversations/{conversation_id}")
def conversation_route(
    conversation_id: UUID, user: Annotated[UserCtx, Depends(require_scope_user)]
) -> dict:
    # Once per request: the lever and every turn's picture scope (review L-4 (b)).
    cfg = _load_config()
    conv = _conv_cfg(cfg)
    engine = request_engine()
    with engine.begin() as conn:  # begin: an admin's read_other audit row commits with the read
        detail = conversation_detail(
            conn, conversation_id, user, lease_s=conv.turn_lease_s, cfg=cfg
        )
    # R-147-197: the sources' document titles, beside the stored payloads, never in them. This route only: the exports
    # read conversation_detail and keep the names the answers were delivered with. Every turn's cites are sources.
    return detail | overlay.answer_titles(
        engine, [s["payload"] for s in detail["sources"]], toml=cfg.toml
    )


class ConversationPatch(BaseModel):
    """API-CONTRACT §3 PATCH body; every field optional, an absent field is left as it is."""

    title: str | None = Field(default=None, max_length=400)
    starred: bool | None = None
    archived: bool | None = None
    #: ``None`` / ``"auto"`` = auto (stored NULL); else a supported code (as POST /ask's answer_language).
    answer_language: str | None = Field(default=None, max_length=16)

    @field_validator("answer_language")
    @classmethod
    def _supported(cls, v: str | None) -> str | None:
        if v is not None and v != AUTO and v not in supported_answer_languages():
            raise ValueError(
                f"answer_language must be 'auto' or one of {list(supported_answer_languages())}"
            )
        return v


@router.patch("/conversations/{conversation_id}")
def patch_conversation_route(
    conversation_id: UUID,
    body: ConversationPatch,
    user: Annotated[UserCtx, Depends(require_scope_user)],
) -> dict:
    _conv_cfg()
    kw: dict[str, Any] = {}
    sent = body.model_fields_set
    if "title" in sent:
        if body.title is None:
            raise HTTPException(status_code=422, detail="title must be a string")
        kw["title"] = body.title
    if "starred" in sent and body.starred is not None:
        kw["starred"] = body.starred
    if "archived" in sent and body.archived is not None:
        kw["archived"] = body.archived
    if "answer_language" in sent:
        kw["answer_language"] = (
            None if body.answer_language in (None, AUTO) else body.answer_language
        )
    try:
        with request_engine().begin() as conn:
            return store.patch_conversation(conn, conversation_id, user=user, **kw)
    except store.ConversationStoreError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


#: OI-807: the audit action of a user cancel (ids and the position only, never text).
CANCEL_AUDIT_ACTION = "conversation.turn_cancelled"


@router.post("/conversations/{conversation_id}/turns/{trace_id}/cancel")
def cancel_turn_route(
    conversation_id: UUID,
    trace_id: UUID,
    user: Annotated[UserCtx, Depends(require_scope_user)],
) -> JSONResponse:
    """OI-807 (R-142-147, "Stop and hide it"): the user cancelled a running turn. The turn is marked cancelled at once
    (its lease is free: the user may ask again without a 409); its worker stops at its next step and persists
    nothing more; the turn is kept only as a cancelled attempt that history, Consolidate and export skip.

    Owner only (404 otherwise, as every conversation write). 200 ``{"cancelled": true}`` (idempotent); 409
    ``{"cancelled": false, "detail": ...}`` when the turn finished first (it stays as it is: reload it); 404 when the
    conversation or the turn does not exist (a topic-switch pause deletes its row)."""
    from km.api.deps import audit
    from km.conversation.access import require_conversation
    from km.conversation.turn import require_conversation_in_request_store
    from km.retrieval.hybrid import personal_request

    _conv_cfg()
    with request_engine().begin() as conn:
        require_conversation(conn, conversation_id, user, write=True)
        if personal_request():
            require_conversation_in_request_store(conn, conversation_id)
        outcome = store.cancel_turn(conn, conversation_id, trace_id)
        if outcome == "missing":
            raise HTTPException(status_code=404, detail=f"turn {trace_id} not found")
        if outcome == "finished":
            return JSONResponse(
                status_code=409,
                content={"cancelled": False, "detail": "the turn already finished"},
            )
        if outcome == "cancelled":  # a repeated cancel changes nothing and writes no second row
            audit(
                conn,
                actor=user.user_id,
                action=CANCEL_AUDIT_ACTION,
                ref={"conversation_id": str(conversation_id), "trace_id": str(trace_id)},
            )
    return JSONResponse(status_code=200, content={"cancelled": True})


_FILENAME_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def _source_line(n: int, payload: dict, available: bool) -> str:
    title = str(payload.get("title") or payload.get("doc_title") or "source")
    kind = payload.get("kind") or "chunk"
    extra = (
        f", revision {payload['rev']}" if kind == "page" and payload.get("rev") is not None else ""
    )
    gone = " — no longer available" if not available else ""
    return f"- [{n}] {title} ({kind}{extra}){gone}"


_ATX = re.compile(r"^(#{1,6})(\s)")
_FENCE = re.compile(r"^\s*(```|~~~)")


def _demote_headings(markdown: str) -> str:
    """Push every ATX heading of an answer one level down (``#`` → ``##`` … capped at ``######``), outside fenced code, so
    an answer's own ``## `` headings sit BELOW the export's ``## <question>`` turn heading (e2e lane F1)."""
    out, fenced = [], False
    for line in markdown.split("\n"):
        if _FENCE.match(line):
            fenced = not fenced
        elif not fenced:
            m = _ATX.match(line)
            if m:
                line = ("#" * min(6, len(m.group(1)) + 1)) + line[len(m.group(1)) :]
        out.append(line)
    return "\n".join(out)


def export_markdown(detail: dict, *, turn: int | None = None) -> str:
    """The Markdown export (API-CONTRACT §3): a title, each visible turn's question and answer (the machine-written
    coverage line kept — it is part of the answer as delivered), then the Sources list by global number: every
    number the exported text cites."""
    turns = [t for t in detail["turns"] if turn is None or t["turn_index"] == turn]
    lines = [f"# {detail['conversation']['title']}", ""]
    cited: set[int] = set()
    for t in turns:
        lines += [f"## {t['user_text'] or 'Consolidate'}", ""]
        answer = t.get("answer")
        if answer is None:
            lines += ["_(no answer was delivered for this turn)_", ""]
            continue
        lines += [_demote_headings((answer["markdown"] or "").rstrip()), ""]
        # The numbers the exported text CITES (a delivered-but-uncited source is not listed).
        cited.update(cited_ids(answer["markdown"] or ""))
    by_n = {s["cite_n"]: s for s in detail["sources"]}
    listed = sorted(n for n in cited if n in by_n)
    if listed:
        lines += ["## Sources", ""]
        lines += [_source_line(n, by_n[n]["payload"], by_n[n]["available"]) for n in listed]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _export_detail(conversation_id: UUID, user: UserCtx, turn: int | None) -> dict:
    """The conversation read every export format renders (same access, audit and 404 rules)."""
    conv = _conv_cfg()
    with request_engine().begin() as conn:
        # Review L-4 (c): no export format renders a picture, so none is looked up.
        detail = conversation_detail(
            conn, conversation_id, user, lease_s=conv.turn_lease_s, pictures=False
        )
    if turn is not None and not any(t["turn_index"] == turn for t in detail["turns"]):
        raise HTTPException(status_code=404, detail=f"turn {turn} not found")
    return detail


def _export_response(
    detail: dict, turn: int | None, *, content: str | bytes, ext: str, media: str
) -> Response:
    stem = (
        _FILENAME_UNSAFE.sub("-", str(detail["conversation"]["title"]))[:60].strip("-")
        or "conversation"
    )
    name = f"{stem}{'' if turn is None else f'-turn-{turn}'}.{ext}"
    return Response(
        content=content,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/conversations/{conversation_id}/export.md")
def export_route(
    conversation_id: UUID,
    user: Annotated[UserCtx, Depends(require_scope_user)],
    turn: Annotated[int | None, Query(ge=0)] = None,
) -> Response:
    detail = _export_detail(conversation_id, user, turn)
    return _export_response(
        detail,
        turn,
        content=export_markdown(detail, turn=turn),
        ext="md",
        media="text/markdown; charset=utf-8",
    )


@router.get("/conversations/{conversation_id}/export.html")
def export_html_route(
    conversation_id: UUID,
    user: Annotated[UserCtx, Depends(require_scope_user)],
    turn: Annotated[int | None, Query(ge=0)] = None,
) -> Response:
    """OI-805: the conversation (or ``?turn=`` one turn) as one self-contained HTML file."""
    from km.conversation.export import export_html

    detail = _export_detail(conversation_id, user, turn)
    return _export_response(
        detail,
        turn,
        content=export_html(detail, turn=turn),
        ext="html",
        media="text/html; charset=utf-8",
    )


@router.get("/conversations/{conversation_id}/export.pdf")
def export_pdf_route(
    conversation_id: UUID,
    user: Annotated[UserCtx, Depends(require_scope_user)],
    turn: Annotated[int | None, Query(ge=0)] = None,
) -> Response:
    """OI-805: the conversation (or ``?turn=`` one turn) as a PDF, rendered on the box (PyMuPDF)."""
    from km.conversation.export import export_pdf

    detail = _export_detail(conversation_id, user, turn)
    return _export_response(
        detail, turn, content=export_pdf(detail, turn=turn), ext="pdf", media="application/pdf"
    )
