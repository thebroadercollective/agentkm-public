"""Conversation access (session 141 lane SCHEMA row 3; DESIGN Rev 2.3 §5.5; API-CONTRACT v1 §3).

The rule mirrors :mod:`km.api.trace_access` (R-138-12 / OI-783): a conversation is READABLE by the user who owns it or
by an admin, and WRITABLE (a new turn, Consolidate, rename, star, archive, language) by its owner only. Every other
caller gets **404, never 403** — a 403 would tell a non-owner the id exists (an id oracle). An admin who reads another
user's conversation leaves an audit row ``conversation.read_other`` ``{conversation_id}`` on the caller's connection:
the caller commits it (a GET that reads through ``engine.connect()`` and never commits loses the row — use
``engine.begin()``).

The one 403 in this feature is the LIST with ``mine=false`` (API-CONTRACT §3): that names no id, so it cannot leak one.

``user`` is anything with ``user_id`` and ``role`` (``km.api.auth.UserCtx``); this module reads nothing else from it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text

if TYPE_CHECKING:
    from km.api.auth import UserCtx

__all__ = [
    "READ_OTHER_ACTION",
    "ConversationForbidden",
    "ConversationNotFound",
    "can_read_conversation",
    "can_write_conversation",
    "require_conversation",
]

#: The audit action an admin's read of another user's conversation writes (API-CONTRACT §3).
READ_OTHER_ACTION = "conversation.read_other"


class ConversationNotFound(HTTPException):
    """404: the conversation (or the trace being materialised) does not exist, OR the caller may not read / write it.

    An :class:`fastapi.HTTPException`, so a route that lets it escape answers 404 with no mapping code; non-API
    callers (``turn.run_turn``) catch the class itself."""

    def __init__(self, what: str = "conversation", ident: object = "") -> None:
        super().__init__(status_code=404, detail=f"{what} {ident} not found")


class ConversationForbidden(HTTPException):
    """403: ``GET /conversations?mine=false`` by a non-admin (API-CONTRACT §3) — the only 403 of the feature."""

    def __init__(
        self, detail: str = "listing other users' conversations requires the admin role"
    ) -> None:
        super().__init__(status_code=403, detail=detail)


def can_read_conversation(user: UserCtx, owner_user_id: str) -> bool:
    """Owner or admin (DESIGN §5.5)."""
    return user.role == "admin" or owner_user_id == user.user_id


def can_write_conversation(user: UserCtx, owner_user_id: str) -> bool:
    """Owner only — an admin may read another user's conversation but never add to or change it (DESIGN §5.5)."""
    return owner_user_id == user.user_id


def require_conversation(
    conn: Any, conversation_id: UUID, user: UserCtx, *, write: bool, lock: bool = False
) -> dict:
    """The ``km.conversations`` row as a dict, or :class:`ConversationNotFound` (404) when it is absent or the caller
    may not read it (``write=False``) / write it (``write=True``).

    ``lock=True`` takes ``FOR UPDATE`` on the row (the turn-position and numbering paths serialise on it). An admin's
    READ of another user's conversation writes one ``conversation.read_other`` audit row on ``conn``.
    """
    sql = (
        "SELECT conversation_id, user_id, title, answer_language, starred_at, archived_at,"
        "       created_at, updated_at, kb_marker"
        "  FROM km.conversations WHERE conversation_id = :c"
    )
    if lock:
        sql += " FOR UPDATE"
    row = conn.execute(text(sql), {"c": conversation_id}).mappings().one_or_none()
    if row is None:
        raise ConversationNotFound("conversation", conversation_id)
    owner = str(row["user_id"])
    allowed = can_write_conversation(user, owner) if write else can_read_conversation(user, owner)
    if not allowed:
        raise ConversationNotFound("conversation", conversation_id)
    if not write and owner != user.user_id:
        from km.api.deps import audit  # lazy: keeps km.conversation import-light

        audit(
            conn,
            actor=user.user_id,
            action=READ_OTHER_ACTION,
            ref={"conversation_id": str(conversation_id)},
        )
    return dict(row)
