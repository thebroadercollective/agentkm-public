"""The conversation store (session 141 lane SCHEMA row 2; DESIGN Rev 2.3 §5, §6.1, §6.3, §6.6; API-CONTRACT v1 §4).

Everything persisted about a conversation goes through here: the ``km.conversations`` row, the turn columns on
``km.retrieval_traces`` (migration 0063), the conversation-global numbers in ``km.conversation_sources`` and the
list view ``km.conversation_list_v``. Every function runs on the CALLER's connection and transaction and never
commits — except :class:`TurnLiveness`, whose heartbeat writes on its OWN autocommit connection (DESIGN §6.1).

Transactions the caller owns (DESIGN §6.3, §6.7):

* **the numbering transaction** — :func:`assign_numbers` is called inside its own short ``engine.begin()`` block
  after tier 3 and the budget fit, immediately before the first composer call. It locks the conversation row
  (``FOR UPDATE``) so two turns can never take the same next number, inserts the new identities
  ``ON CONFLICT DO NOTHING``, reads every number back, and ``UPDATE km.retrieval_traces SET selected`` with the
  global numbers — all in that one transaction [R2-N1];
* **the materialising transaction** — :func:`materialise_trace` runs in the same transaction as the first follow-up
  on a pre-0063 trace (DESIGN §5.4).

The lease rule (DESIGN §6.1): a turn holds its conversation while ``finished_at IS NULL AND heartbeat_at >
now() - turn_lease_s`` (:func:`running_turn`). ``finished_at`` is written on EVERY exit path (:func:`finish_turn`,
idempotent: the first exit wins).

Nothing here reads the lever: with ``[conversation].enabled = false`` nothing calls this module.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, NamedTuple, cast
from uuid import UUID

from sqlalchemy import text

from km.conversation import SourceIdentity, SourceKind, TurnKind, TurnView
from km.conversation.access import (
    ConversationForbidden,
    ConversationNotFound,
    require_conversation,
)
from km.pus.scope import bind_request_scope, current_store_id
from km.synth.citations import Citations

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine

    from km.api.auth import UserCtx

__all__ = [
    "KB_MARKER_KEYS",
    "KB_MERGE_ACTIONS",
    "LIST_LIMIT_MAX",
    "ConversationState",
    "ConversationStoreError",
    "SourceRow",
    "CANCELLED_ERROR",
    "TurnCancelled",
    "TurnLiveness",
    "TurnPosition",
    "TurnRow",
    "assign_numbers",
    "cancel_turn",
    "conversation_object",
    "create_conversation",
    "default_title",
    "discard_paused_turn",
    "finish_turn",
    "identity_from_payload",
    "kb_changed",
    "kb_marker",
    "link_turn",
    "lock_unfinished_turn",
    "list_conversations",
    "load_conversation",
    "load_sources",
    "materialise_trace",
    "next_turn_position",
    "patch_conversation",
    "record_turn_context",
    "running_turn",
    "set_title",
    "after_removals",
    "source_availability",
    "touch_conversation",
    "touch_heartbeat",
    "turn_cancelled",
    "visible_turns",
]

log = logging.getLogger(__name__)

#: The audit actions whose newest row is the merge part of the kb_marker (DESIGN §6.6). ⚠ The SAME literals as the
#: partial index ``audit_log_entity_merge_idx`` (migration 0063) and as ``km.claims.merge``'s writes.
KB_MERGE_ACTIONS: tuple[str, ...] = ("entity.merge", "entity.unmerge")

#: The kb_marker's keys (DESIGN §6.6), in the order they are read.
KB_MARKER_KEYS: tuple[str, ...] = (
    "max_document_ingested_at",
    "max_entity_merge_audit_id",
    "max_page_revision_created_at",
)

#: ``GET /conversations?limit=`` upper bound (API-CONTRACT §3: ``limit=1..100``).
LIST_LIMIT_MAX = 100

#: DESIGN §5.1: the default title is the first question, first 80 characters; the column CHECK allows 1..200.
_DEFAULT_TITLE_CHARS = 80
_TITLE_MAX = 200
_UNTITLED = "Untitled conversation"

#: ``turn_context.materialised.sources`` states (DESIGN §5.4; migration 0064 writes the first three).
SOURCES_PERSISTED = "persisted"
SOURCES_PENDING = "pending"
SOURCES_NONE = "none"
SOURCES_RECONSTRUCTED = "reconstructed"
SOURCES_NOT_RECONSTRUCTIBLE = "not_reconstructible"

_SOURCE_KINDS: frozenset[str] = frozenset({"chunk", "page", "claim_row"})


class ConversationStoreError(ValueError):
    """A store call made with an impossible argument or against an impossible state — a title outside 1..200, a
    list limit outside 1..100, a retry of a turn that is not the last, a trace that is not in the conversation, a
    number that did not read back. A code/request fault, never an outage."""


#: OI-807 (R-142-147): the ``turn_error`` of a turn the user CANCELLED — the type name of :class:`TurnCancelled`, so the
#: worker's own exit (``turn_error`` = the exception TYPE name) and the cancel route write the same value. A cancelled
#: attempt is kept (the trace row stays for debugging) but is never a VISIBLE attempt: history, Consolidate, the
#: conversation read and every export skip it (:func:`visible_turns`).
CANCELLED_ERROR = "TurnCancelled"


class TurnCancelled(RuntimeError):
    """OI-807: the user cancelled this turn (``POST /conversations/{id}/turns/{trace_id}/cancel``); the worker stops at
    its next step and persists nothing more. Request state, never an outage."""


class _Unset:
    """Sentinel type: "argument not given" where ``None`` is a meaningful value (``answer_language`` NULL = auto)."""


_UNSET = _Unset()


# ---------------------------------------------------------------------------------------------------------------------
# identities
# ---------------------------------------------------------------------------------------------------------------------


def _ref_text(kind: str, ref: object) -> str:
    """The ``conversation_sources.ref_id`` text of a ref: canonical lowercase uuid text for chunk/page, the claim_id
    verbatim for a claim row (``km.claims.claim_id`` is text — a span hash, not a uuid)."""
    if kind == "claim_row":
        return str(ref)
    return str(ref if isinstance(ref, UUID) else UUID(str(ref)))


def _key(identity: SourceIdentity) -> tuple[str, str, int | None]:
    """The DB-side key of an identity: ``(kind, ref_id text, rev)`` — a page keeps its rev, every other kind None."""
    kind = identity.kind
    rev = identity.rev if kind == "page" else None
    return (kind, _ref_text(kind, identity.ref_id), rev)


def _identity(kind: str, ref_text: str, rev: int | None) -> SourceIdentity:
    """An identity from its stored columns. A claim row's ref stays the claim_id TEXT: ``SourceIdentity.ref_id`` is
    annotated ``UUID`` by the scaffold, which no claim_id is (lane SCHEMA REPORT: a scaffold type correction is
    requested) — the cast states that here, in one place, instead of minting a fake uuid."""
    if kind not in _SOURCE_KINDS:
        raise ConversationStoreError(f"unknown source kind {kind!r}")
    kind_ = cast(SourceKind, kind)
    if kind == "claim_row":
        return SourceIdentity(kind_, ref_text, None)
    try:
        ref = UUID(ref_text)
    except (
        ValueError,
        TypeError,
    ) as exc:  # review r1 F1: a malformed stored row is a store fault, never a bare 500
        raise ConversationStoreError(f"{kind} source ref is not a uuid: {ref_text!r}") from exc
    return SourceIdentity(kind_, ref, rev if kind == "page" else None)


#: Hyphenated uuid text, any case — the only chunk / page ref form a payload may carry (``cite_payload`` writes
#: ``str(UUID)``). Migration 0064 applies the same pattern to the lower-cased ref (review r1 F1).
_UUID_TEXT_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_INT4_MIN, _INT4_MAX = -(2**31), 2**31 - 1


def _json_int(value: Any) -> int | None:
    """``value`` when it is a JSON integer in int4 range (never a bool or a float), else None."""
    if isinstance(value, int) and not isinstance(value, bool) and _INT4_MIN <= value <= _INT4_MAX:
        return value
    return None


def delivered_number(payload: Any) -> int | None:
    """The delivered ``cite_id`` of one citation payload when it is usable as a conversation number (an integer
    1..2^31-1), else None. Migration 0064 applies the same rule in SQL."""
    if not isinstance(payload, Mapping):
        return None
    n = _json_int(payload.get("cite_id"))
    return n if n is not None and n >= 1 else None


def identity_from_payload(payload: Mapping[str, Any]) -> SourceIdentity | None:
    """The §5.3 identity of one delivered citation (a ``km.retrieval.citations.cite_payload`` object), or None when
    it carries no usable id.

    * no ``kind`` → a point-path chunk cite: ``chunk_id`` (a tier-3 digest is a chunk cite too — DESIGN §5.3);
    * ``chunk`` → ``ref_id``; ``page`` → ``(ref_id, rev)``; ``claim_row`` → ``claim_id`` (its ``ref_id`` is the CHUNK
      that holds the claim's span, not the row's identity).

    Strict on shape (review r1 F1 — the SAME rules migration 0064 spells in SQL, pinned element by element by
    tests/integration/conversation/test_saved_to_starred.py): ``kind`` absent / None / "" = chunk, any other non-kind
    = None; a chunk/page ref must be a uuid (or hyphenated uuid text, any case); a page takes ``ref_id`` only (never
    ``chunk_id``); a claim_id must be a non-empty string; ``rev`` counts only as a JSON integer in int4 range.
    """
    if not isinstance(payload, Mapping):
        return None
    kind = payload.get("kind")
    if kind is None or kind == "":
        kind = "chunk"
    if not isinstance(kind, str) or kind not in _SOURCE_KINDS:
        return None
    if kind == "claim_row":
        claim = payload.get("claim_id")
        if not isinstance(claim, str) or claim == "":
            return None
        return _identity(kind, claim, None)
    ref = payload.get("ref_id")
    if kind == "chunk" and (ref is None or ref == ""):
        ref = payload.get("chunk_id")
    if isinstance(ref, UUID):
        ref_text = str(ref)
    elif isinstance(ref, str) and _UUID_TEXT_RE.fullmatch(ref):
        ref_text = ref.lower()
    else:
        return None
    rev = _json_int(payload.get("rev")) if kind == "page" else None
    return _identity(kind, ref_text, rev)


# ---------------------------------------------------------------------------------------------------------------------
# rows
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SourceRow:
    """One ``km.conversation_sources`` row: the global number ``cite_n`` and what it means."""

    cite_n: int
    identity: SourceIdentity
    first_trace_id: UUID | None
    payload: Mapping[str, Any] = field(default_factory=dict, hash=False)
    #: when the turn attempt that first took it was asked (None: that trace was pruned)
    first_at: datetime | None = field(default=None, compare=False)


@dataclass(frozen=True)
class TurnRow:
    """One VISIBLE turn (the highest attempt of its ``turn_index``) with its answer, as stored.

    ``standalone_query`` is the trace's ``query`` (for a conversation turn the standalone retrieval query actually
    run, DESIGN §5.2). ``heartbeat_age_s`` is measured by the database clock at read time. ``citations`` is the
    turn's delivered list (``km.answers.citations``; None on an unanswered turn or a pre-0062 answer).
    """

    trace_id: UUID
    turn_index: int
    attempt: int
    attempts: int
    turn_kind: TurnKind
    user_text: str
    standalone_query: str
    query_language: str
    ts: datetime
    finished_at: datetime | None
    turn_error: str | None
    heartbeat_at: datetime | None
    heartbeat_age_s: float
    parent_trace_id: UUID | None
    answer_id: UUID | None
    answer_markdown: str | None
    turn_context: Mapping[str, Any] = field(default_factory=dict, hash=False)
    citations: Sequence[Mapping[str, Any]] | None = field(default=None, hash=False)
    post_check: Mapping[str, Any] | None = field(default=None, hash=False)

    @property
    def interpretation(self) -> Mapping[str, Any] | None:
        """``turn_context.interpretation`` (DESIGN §6.7), or None (turn 0, a consolidation, a materialised turn)."""
        value = (self.turn_context or {}).get("interpretation")
        return value if isinstance(value, Mapping) else None

    @property
    def delivered_numbers(self) -> frozenset[int]:
        """The global numbers this turn delivered (its ``answers.citations`` ``cite_id`` set)."""
        out: set[int] = set()
        for c in self.citations or ():
            n = c.get("cite_id") if isinstance(c, Mapping) else None
            if isinstance(n, int) and not isinstance(n, bool):
                out.add(n)
        return frozenset(out)

    @property
    def cited_numbers(self) -> tuple[int, ...]:
        """The numbers the answer CITES, ascending — ``post_checks.cited_ids`` of the markdown, restricted to the
        delivered set when the turn has one (an unresolved ``[n]`` was stripped and flagged, it cites nothing)."""
        if not self.answer_markdown:
            return ()
        from km.retrieval.post_checks import cited_ids  # lazy: post_checks is a heavy import

        cited = set(cited_ids(self.answer_markdown))
        if self.citations is not None:
            cited &= self.delivered_numbers
        return tuple(sorted(cited))

    def is_interrupted(self, lease_s: float) -> bool:
        """DESIGN §6.1: no ``finished_at`` and the lease has run out — "interrupted — retry"."""
        return self.finished_at is None and self.heartbeat_age_s > lease_s

    def as_view(self) -> TurnView:
        """The interpreter / history / Consolidate view of this turn (API-CONTRACT §4 ``TurnView``)."""
        return TurnView(
            turn_index=self.turn_index,
            kind=self.turn_kind,
            user_text=self.user_text,
            standalone_query=self.standalone_query,
            answer_markdown=self.answer_markdown,
            cited_numbers=self.cited_numbers,
        )


@dataclass(frozen=True)
class ConversationState:
    """``load_conversation``'s result: the conversation row, its visible turns (``turn_index`` ascending) and its
    source table (``cite_n`` → row)."""

    conversation_id: UUID
    user_id: str
    title: str
    answer_language: str | None
    starred_at: datetime | None
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime
    kb_marker: Mapping[str, Any] = field(default_factory=dict, hash=False)
    turns: tuple[TurnRow, ...] = field(default=(), hash=False)
    sources: Mapping[int, SourceRow] = field(default_factory=dict, hash=False)

    @property
    def last_turn(self) -> TurnRow | None:
        return self.turns[-1] if self.turns else None

    def number_of(self, identity: SourceIdentity) -> int | None:
        """The global number of an identity already in the conversation, or None."""
        want = _key(identity)
        for n, row in self.sources.items():
            if _key(row.identity) == want:
                return n
        return None

    def conversation_object(self) -> dict:
        """The API-CONTRACT §3 ``conversation`` object."""
        return conversation_object(
            {
                "conversation_id": self.conversation_id,
                "title": self.title,
                "answer_language": self.answer_language,
                "starred_at": self.starred_at,
                "archived_at": self.archived_at,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
            }
        )


class TurnPosition(NamedTuple):
    """Where a new turn (or a retry attempt) goes: ``(turn_index, attempt, parent_trace_id)``."""

    turn_index: int
    attempt: int
    parent_trace_id: UUID | None


def conversation_object(row: Mapping[str, Any]) -> dict:
    """API-CONTRACT §3's conversation object from a ``km.conversations`` row."""
    return {
        "conversation_id": row["conversation_id"],
        "title": row["title"],
        "answer_language": row["answer_language"],
        "starred": row["starred_at"] is not None,
        "archived": row["archived_at"] is not None,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _jsonb(value: Any) -> Any:
    """A jsonb column as Python (psycopg decodes jsonb already; text only if a driver hands it back raw)."""
    if isinstance(value, str):
        return json.loads(value)
    return value


# ---------------------------------------------------------------------------------------------------------------------
# conversations
# ---------------------------------------------------------------------------------------------------------------------


_WS_RE = re.compile(r"\s+")


def discard_paused_turn(conn: Any, trace_id: UUID) -> None:
    """R-141-25 (API-CONTRACT 1.5 §9): delete a turn paused at a topic switch — its step-0 trace row, the only row it
    wrote. Refuses (ConversationStoreError) unless exactly one unanswered conversation row matches, so it can never
    remove an answered turn or a single-shot trace."""
    n = conn.execute(
        text(
            "DELETE FROM km.retrieval_traces WHERE trace_id = :t"
            " AND answer_id IS NULL AND conversation_id IS NOT NULL"
        ),
        {"t": trace_id},
    ).rowcount
    if n != 1:
        raise ConversationStoreError(f"paused turn {trace_id} not found unanswered (deleted {n})")


def default_title(user_text: str) -> str:
    """DESIGN §5.1: the first question, whitespace collapsed, first 80 characters; never empty."""
    collapsed = _WS_RE.sub(" ", user_text or "").strip()
    return collapsed[:_DEFAULT_TITLE_CHARS].strip() or _UNTITLED


def _checked_title(title: str) -> str:
    """The title as stored: stripped, 1..200 characters (the column CHECK), else :class:`ConversationStoreError`."""
    if not isinstance(title, str):
        raise ConversationStoreError(f"title is not a string: {type(title).__name__}")
    stripped = title.strip()
    if not 1 <= len(stripped) <= _TITLE_MAX:
        raise ConversationStoreError(
            f"title must be 1..{_TITLE_MAX} characters after trimming (got {len(stripped)})"
        )
    return stripped


def create_conversation(
    conn: Any,
    *,
    user_id: str,
    title: str,
    answer_language: str | None,
    created_at: datetime | None = None,
) -> UUID:
    """INSERT a ``km.conversations`` row and return its id. ``created_at`` (default now) lets a materialised trace
    keep its own time. The kb_marker starts empty; :func:`touch_conversation` writes it at every turn."""
    return conn.execute(
        text(
            "INSERT INTO km.conversations (user_id, title, answer_language, created_at, updated_at)"
            " VALUES (:u, :t, :l, COALESCE(:c, now()), now())"
            " RETURNING conversation_id"
        ),
        {"u": user_id, "t": _checked_title(title), "l": answer_language, "c": created_at},
    ).scalar_one()


def set_title(conn: Any, conversation_id: UUID, title: str) -> None:
    """OI-807: replace the title of a conversation whose turns were all cancelled (see ``turn.begin_turn``)."""
    conn.execute(
        text("UPDATE km.conversations SET title = :t WHERE conversation_id = :c"),
        {"t": _checked_title(title), "c": conversation_id},
    )


def touch_conversation(
    conn: Any, conversation_id: UUID, *, kb_marker: Mapping[str, Any] | None = None
) -> None:
    """``updated_at = now`` (DESIGN §5.1: updated on every turn) and, when given, the turn's kb_marker (§6.6)."""
    conn.execute(
        text(
            "UPDATE km.conversations SET updated_at = clock_timestamp(),"
            " kb_marker = COALESCE(CAST(:m AS jsonb), kb_marker)"
            " WHERE conversation_id = :c"
        ),
        {
            "c": conversation_id,
            "m": None if kb_marker is None else json.dumps(dict(kb_marker), default=str),
        },
    )


def patch_conversation(
    conn: Any,
    conversation_id: UUID,
    *,
    user: UserCtx,
    title: str | _Unset = _UNSET,
    starred: bool | None = None,
    archived: bool | None = None,
    answer_language: str | None | _Unset = _UNSET,
) -> dict:
    """``PATCH /conversations/{id}`` (API-CONTRACT §3): owner only (else 404). Starring keeps the first star time;
    unstarring / unarchiving clears it. ``answer_language`` None = auto; its validity is the API's to check.
    Returns the updated conversation object.

    A PATCH does NOT move ``updated_at`` (a deliberate choice, review r1 F7a): DESIGN §5.1 defines it as "updated on
    every turn", and the list orders by it, so renaming, starring or archiving never re-orders the list — only a new
    turn does. Re-surfacing a conversation on star would be an owner ruling, not a store change."""
    require_conversation(conn, conversation_id, user, write=True, lock=True)
    sets: list[str] = []
    params: dict[str, Any] = {"c": conversation_id}
    if not isinstance(title, _Unset):
        sets.append("title = :title")
        params["title"] = _checked_title(title)
    if starred is not None:
        sets.append(
            "starred_at = CASE WHEN :starred THEN COALESCE(starred_at, clock_timestamp()) END"
        )
        params["starred"] = bool(starred)
    if archived is not None:
        sets.append(
            "archived_at = CASE WHEN :archived THEN COALESCE(archived_at, clock_timestamp()) END"
        )
        params["archived"] = bool(archived)
    if not isinstance(answer_language, _Unset):
        sets.append("answer_language = :lang")
        params["lang"] = answer_language
    if sets:
        conn.execute(
            text(f"UPDATE km.conversations SET {', '.join(sets)} WHERE conversation_id = :c"),
            params,
        )
    row = (
        conn.execute(
            text(
                "SELECT conversation_id, title, answer_language, starred_at, archived_at, created_at, updated_at"
                "  FROM km.conversations WHERE conversation_id = :c"
            ),
            {"c": conversation_id},
        )
        .mappings()
        .one()
    )
    return conversation_object(row)


# ---------------------------------------------------------------------------------------------------------------------
# turns
# ---------------------------------------------------------------------------------------------------------------------

_VISIBLE_SQL = """
SELECT DISTINCT ON (t.turn_index)
       t.trace_id, t.turn_index, t.attempt,
       count(*) OVER (PARTITION BY t.turn_index) AS attempts,
       t.turn_kind, t.user_text, t.query, t.query_language, t.turn_context, t.ts,
       t.finished_at, t.turn_error, t.heartbeat_at,
       EXTRACT(EPOCH FROM (clock_timestamp() - COALESCE(t.heartbeat_at, t.ts)))::float8 AS heartbeat_age_s,
       t.parent_trace_id, t.answer_id,
       a.markdown AS answer_markdown, a.citations, a.post_check
  FROM km.retrieval_traces t
  LEFT JOIN km.answers a ON a.answer_id = t.answer_id
 WHERE t.conversation_id = :c
   AND t.turn_error IS DISTINCT FROM :cancelled
 ORDER BY t.turn_index, t.attempt DESC
"""


def visible_turns(conn: Any, conversation_id: UUID) -> list[TurnRow]:
    """The conversation's visible turns — the highest ``attempt`` of each ``turn_index`` — ascending (DESIGN §5.2).
    ``attempts`` counts every attempt of the turn, the hidden ones included.

    OI-807 (R-142-147): a CANCELLED attempt (``turn_error`` = :data:`CANCELLED_ERROR`) is never visible and is not
    counted in ``attempts``: a cancelled retry shows the previous attempt again; an index whose attempts are all
    cancelled has no visible turn (the next new turn reuses that index, :func:`next_turn_position`)."""
    rows = (
        conn.execute(text(_VISIBLE_SQL), {"c": conversation_id, "cancelled": CANCELLED_ERROR})
        .mappings()
        .all()
    )
    out: list[TurnRow] = []
    for r in rows:
        pc = _jsonb(r["post_check"])
        cits = _jsonb(r["citations"])
        out.append(
            TurnRow(
                trace_id=r["trace_id"],
                turn_index=int(r["turn_index"]),
                attempt=int(r["attempt"]),
                attempts=int(r["attempts"]),
                turn_kind=r["turn_kind"],
                user_text=r["user_text"],
                standalone_query=r["query"],
                query_language=r["query_language"],
                ts=r["ts"],
                finished_at=r["finished_at"],
                turn_error=r["turn_error"],
                heartbeat_at=r["heartbeat_at"],
                heartbeat_age_s=float(r["heartbeat_age_s"]),
                parent_trace_id=r["parent_trace_id"],
                answer_id=r["answer_id"],
                answer_markdown=r["answer_markdown"],
                turn_context=_jsonb(r["turn_context"]) or {},
                citations=cits if isinstance(cits, list) else None,
                post_check=pc if isinstance(pc, dict) else None,
            )
        )
    return out


def running_turn(conn: Any, conversation_id: UUID, *, lease_s: int) -> UUID | None:
    """The trace id of a turn that still holds the conversation, or None (DESIGN §6.1; API-CONTRACT §2's 409).

    Held = ``finished_at IS NULL AND heartbeat_at > now() - lease_s``. A trace linked but not yet beaten falls back
    to its ``ts`` (it was written moments ago). ANY attempt counts, not only the visible one: a hidden attempt that
    were still running would race a new one (in practice the two coincide — a retry is refused while one runs)."""
    return conn.execute(
        text(
            "SELECT trace_id FROM km.retrieval_traces"
            " WHERE conversation_id = :c AND finished_at IS NULL"
            "   AND COALESCE(heartbeat_at, ts) > clock_timestamp() - make_interval(secs => :lease)"
            " ORDER BY turn_index DESC, attempt DESC LIMIT 1"
        ),
        {"c": conversation_id, "lease": float(lease_s)},
    ).scalar_one_or_none()


def _lock_conversation(conn: Any, conversation_id: UUID) -> str:
    """``FOR UPDATE`` on the conversation row (the serialisation point of turn positions and numbering); its owner."""
    owner = conn.execute(
        text("SELECT user_id FROM km.conversations WHERE conversation_id = :c FOR UPDATE"),
        {"c": conversation_id},
    ).scalar_one_or_none()
    if owner is None:
        raise ConversationNotFound("conversation", conversation_id)
    return str(owner)


def next_turn_position(
    conn: Any, conversation_id: UUID, *, retry_of: UUID | None = None
) -> TurnPosition:
    """Where the next turn goes. A new turn: the next ``turn_index``, attempt 0, parent = the last visible turn.
    A retry (``retry_of``): it must be the VISIBLE attempt of the LAST turn (v1 retries only the last turn, R-141-2);
    same index, the next attempt, the same parent. Locks the conversation row; the partial unique index
    ``retrieval_traces_turn_uq`` is the backstop."""
    _lock_conversation(conn, conversation_id)
    turns = visible_turns(conn, conversation_id)
    # OI-807: the highest attempt of every index over ALL rows, cancelled attempts included (they keep their slot).
    top = dict(
        conn.execute(
            text(
                "SELECT turn_index, max(attempt) FROM km.retrieval_traces"
                " WHERE conversation_id = :c GROUP BY turn_index"
            ),
            {"c": conversation_id},
        )
        .tuples()
        .all()
    )
    if retry_of is None:
        parent = turns[-1].trace_id if turns else None
        nxt = turns[-1].turn_index + 1 if turns else 0
        if top and max(top) >= nxt:
            # OI-807: the indices past the last visible turn hold only cancelled attempts; the new turn REUSES the
            # first of them as its next attempt, so turn_index stays contiguous for every reader.
            return TurnPosition(nxt, int(top.get(nxt, -1)) + 1, parent)
        return TurnPosition(nxt, 0, parent)
    if not turns or turns[-1].trace_id != retry_of:
        raise ConversationStoreError(
            f"trace {retry_of} is not the visible attempt of this conversation's last turn — only that may be retried"
        )
    last = turns[-1]
    # past any cancelled attempt of the same index (it keeps its (turn_index, attempt) slot)
    attempt = max(last.attempt, int(top.get(last.turn_index, last.attempt))) + 1
    return TurnPosition(last.turn_index, attempt, last.parent_trace_id)


def link_turn(
    conn: Any,
    *,
    trace_id: UUID,
    conversation_id: UUID,
    position: TurnPosition,
    turn_kind: TurnKind,
    user_text: str,
) -> None:
    """Make a just-persisted trace a turn of the conversation (DESIGN §5.2) and start its lease clock
    (``heartbeat_at``). Refuses a trace that is already in a conversation."""
    n = conn.execute(
        text(
            "UPDATE km.retrieval_traces SET conversation_id = :c, turn_index = :i, attempt = :a,"
            " parent_trace_id = :p, turn_kind = :k, user_text = :u, heartbeat_at = clock_timestamp()"
            " WHERE trace_id = :t AND conversation_id IS NULL"
        ),
        {
            "c": conversation_id,
            "i": position.turn_index,
            "a": position.attempt,
            "p": position.parent_trace_id,
            "k": turn_kind,
            "u": user_text,
            "t": trace_id,
        },
    ).rowcount
    if n != 1:
        raise ConversationStoreError(
            f"trace {trace_id} does not exist or is already a turn of a conversation"
        )


def touch_heartbeat(conn: Any, trace_id: UUID) -> None:
    """``heartbeat_at = now`` on an UNFINISHED turn (DESIGN §6.1). A finished turn is left alone, so a late beat
    from a liveness thread can never revive one. ``clock_timestamp()``, not ``now()``: inside a long transaction
    ``now()`` is the transaction's start."""
    conn.execute(
        text(
            "UPDATE km.retrieval_traces SET heartbeat_at = clock_timestamp()"
            " WHERE trace_id = :t AND finished_at IS NULL"
        ),
        {"t": trace_id},
    )


def record_turn_context(conn: Any, trace_id: UUID, context: Mapping[str, Any]) -> None:
    """Merge top-level keys into the trace's ``turn_context`` (DESIGN §6.7's turn record: interpretation, history
    decisions, carried numbers, budget split, degradations)."""
    conn.execute(
        text(
            "UPDATE km.retrieval_traces"
            " SET turn_context = COALESCE(turn_context, '{}'::jsonb) || CAST(:ctx AS jsonb)"
            " WHERE trace_id = :t"
        ),
        {"t": trace_id, "ctx": json.dumps(dict(context), ensure_ascii=False, default=str)},
    )


def finish_turn(conn: Any, trace_id: UUID, *, error: str | None) -> None:
    """``finished_at`` (+ ``turn_error``) on EVERY exit path of a turn (DESIGN §5.2, R1-F2). Idempotent: the FIRST
    exit wins — a second call (an error frame after a persisted answer, a finally block) changes nothing."""
    n = conn.execute(
        text(
            "UPDATE km.retrieval_traces"
            " SET turn_error = CASE WHEN finished_at IS NULL THEN :e ELSE turn_error END,"
            "     finished_at = COALESCE(finished_at, clock_timestamp())"
            " WHERE trace_id = :t"
        ),
        {"t": trace_id, "e": error},
    ).rowcount
    if n != 1:
        raise ConversationStoreError(f"trace {trace_id} does not exist")


def cancel_turn(conn: Any, conversation_id: UUID, trace_id: UUID) -> str:
    """OI-807 (R-142-147): mark a RUNNING turn cancelled — ``finished_at`` now, ``turn_error`` =
    :data:`CANCELLED_ERROR` — so the conversation's lease is free at once and the worker stops at its next step.

    Returns ``"cancelled"`` (this call cancelled it), ``"already_cancelled"`` (idempotent), ``"finished"`` (it
    finished first — answered or failed — and stays as it is) or ``"missing"`` (no such turn of this conversation,
    e.g. a topic-switch pause already deleted it). The UPDATE takes the trace row's lock, as the persist transaction's
    :func:`lock_unfinished_turn` does, so a cancel and a persist serialise: exactly one wins."""
    n = conn.execute(
        text(
            "UPDATE km.retrieval_traces"
            " SET finished_at = clock_timestamp(), turn_error = :e"
            " WHERE trace_id = :t AND conversation_id = :c AND finished_at IS NULL AND answer_id IS NULL"
        ),
        {"t": trace_id, "c": conversation_id, "e": CANCELLED_ERROR},
    ).rowcount
    if n == 1:
        return "cancelled"
    err = (
        conn.execute(
            text(
                "SELECT turn_error FROM km.retrieval_traces WHERE trace_id = :t AND conversation_id = :c"
            ),
            {"t": trace_id, "c": conversation_id},
        )
        .tuples()
        .one_or_none()
    )
    if err is None:
        return "missing"
    return "already_cancelled" if err[0] == CANCELLED_ERROR else "finished"


def turn_cancelled(conn: Any, trace_id: UUID) -> bool:
    """OI-807: has this turn been cancelled? (one primary-key read; the worker's check points call it)."""
    return (
        conn.execute(
            text("SELECT turn_error FROM km.retrieval_traces WHERE trace_id = :t"), {"t": trace_id}
        ).scalar_one_or_none()
        == CANCELLED_ERROR
    )


def lock_unfinished_turn(conn: Any, trace_id: UUID) -> None:
    """OI-807: ``FOR NO KEY UPDATE`` on the turn's trace row inside a writing transaction (the numbering, persist and
    pause-discard transactions); raises :class:`TurnCancelled` when the user cancelled it — the transaction then rolls
    back, so a cancelled turn never gets numbers or an answer after its cancel, and a paused-then-cancelled row is
    kept. The cancel route's UPDATE takes the same lock mode, so the two serialise. NOT ``FOR UPDATE``: that conflicts
    with the ``FOR KEY SHARE`` a new turn's ``parent_trace_id`` FK check takes on this row while the new turn holds
    the conversation row — a deadlock on the stale-lease path (review s145-conv m7). Only a CANCELLED row refuses; no
    other writer sets ``finished_at`` while the worker runs (the worker's own exits and ``ask._abandon_turn``)."""
    err = (
        conn.execute(
            text(
                "SELECT turn_error FROM km.retrieval_traces WHERE trace_id = :t FOR NO KEY UPDATE"
            ),
            {"t": trace_id},
        )
        .tuples()
        .one_or_none()
    )
    if err is not None and err[0] == CANCELLED_ERROR:
        raise TurnCancelled(f"turn {trace_id} was cancelled")


class TurnLiveness:
    """The liveness thread of one running turn (DESIGN Rev 2.3 §6.1).

    While the turn's WORKER thread is alive and the helper has not been stopped, a daemon thread touches the trace's
    ``heartbeat_at`` every ``heartbeat_s`` seconds — once immediately at start — on its OWN connection in
    AUTOCOMMIT mode, one connection checkout per beat (so it never holds a pool slot between beats and is never
    inside the turn's transaction). A long generating call therefore keeps the turn live; a dead process stops the
    beats and the turn stops blocking within ``turn_lease_s``.

    A beat that fails (the database is unreachable, or the trace row is locked by an uncommitted write for longer
    than ``lock_timeout_ms``) is logged and counted in ``failures``, never raised: a missed beat costs at most the
    lease, and the turn itself reports its own errors. ⚠ So the turn must not hold an uncommitted write on its trace
    row across a generating call — every beat would wait out the lock timeout.

    Usage (the worker thread)::

        with TurnLiveness(engine, trace_id, heartbeat_s=conv.turn_heartbeat_s):
            ... the turn's stages ...
    """

    def __init__(
        self,
        engine: Engine,
        trace_id: UUID,
        *,
        heartbeat_s: float,
        worker: threading.Thread | None = None,
        lock_timeout_ms: int | None = None,
    ) -> None:
        if heartbeat_s <= 0:
            raise ConversationStoreError(f"heartbeat_s must be positive (got {heartbeat_s})")
        self._engine = engine
        self._trace_id = trace_id
        self._period = float(heartbeat_s)
        self._worker = worker if worker is not None else threading.current_thread()
        self._lock_timeout_ms = (
            int(lock_timeout_ms)
            if lock_timeout_ms is not None
            else max(1000, int(self._period * 500))
        )
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.touches = 0
        self.failures = 0

    def _beat(self) -> None:
        try:
            if current_store_id() is not None:
                # A personal store (lane E-API-2): the engine's scope listener sets km.store TRANSACTION-locally, so
                # an autocommit beat would run its UPDATE unscoped (refused). One short transaction per beat instead:
                # the same single statement, committed at once, never inside the turn's transaction.
                with self._engine.begin() as c:
                    c.execute(text(f"SET LOCAL lock_timeout = {self._lock_timeout_ms}"))
                    touch_heartbeat(c, self._trace_id)
            else:
                with self._engine.connect() as raw:
                    c = raw.execution_options(isolation_level="AUTOCOMMIT")
                    c.execute(text(f"SET lock_timeout = {self._lock_timeout_ms}"))
                    try:
                        touch_heartbeat(c, self._trace_id)
                    finally:
                        c.execute(text("RESET lock_timeout"))
            self.touches += 1
        except Exception:  # noqa: BLE001 — a missed beat is logged and counted, never raised (class docstring)
            self.failures += 1
            log.warning("turn %s: heartbeat failed", self._trace_id, exc_info=True)

    def _run(self) -> None:
        self._beat()
        while not self._stop.wait(self._period):
            if not self._worker.is_alive():
                break
            self._beat()

    def start(self) -> TurnLiveness:
        if self._thread is not None:
            raise ConversationStoreError("liveness thread already started")
        # PUS-P4-H1 (the conversation half): the beat thread runs under the turn's request plane AND store; a bare
        # thread starts in an empty context and would reach the corpus engine, or km_personal unscoped
        bound = bind_request_scope(lambda _none: self._run())
        self._thread = threading.Thread(
            target=lambda: bound(None), name=f"turn-liveness-{self._trace_id}", daemon=True
        )
        self._thread.start()
        return self

    def stop(self, timeout: float | None = None) -> None:
        """Stop beating and wait for the thread (at most ``timeout`` s; default one period + 5 s)."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(self._period + 5.0 if timeout is None else timeout)

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def __enter__(self) -> TurnLiveness:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()


# ---------------------------------------------------------------------------------------------------------------------
# sources and the numbering transaction
# ---------------------------------------------------------------------------------------------------------------------


def load_sources(conn: Any, conversation_id: UUID) -> dict[int, SourceRow]:
    """The conversation's source table, ``cite_n`` → row (numbers of failed attempts included: they stay reserved)."""
    rows = conn.execute(
        text(
            "SELECT s.cite_n, s.kind, s.ref_id, s.rev, s.first_trace_id, s.payload, t.ts AS first_at"
            "  FROM km.conversation_sources s LEFT JOIN km.retrieval_traces t ON t.trace_id = s.first_trace_id"
            " WHERE s.conversation_id = :c ORDER BY s.cite_n"
        ),
        {"c": conversation_id},
    ).mappings()
    return {
        int(r["cite_n"]): SourceRow(
            cite_n=int(r["cite_n"]),
            identity=_identity(r["kind"], r["ref_id"], r["rev"]),
            first_trace_id=r["first_trace_id"],
            payload=_jsonb(r["payload"]) or {},
            first_at=r["first_at"],
        )
        for r in rows
    }


_INSERT_SOURCE_SQL = (
    "INSERT INTO km.conversation_sources"
    " (conversation_id, cite_n, kind, ref_id, rev, first_trace_id, payload)"
    " VALUES (:c, :n, :k, :r, :v, :t, CAST(:p AS jsonb))"
    " ON CONFLICT (conversation_id, kind, ref_id, (COALESCE(rev, -1))) DO NOTHING"
)


#: A materialised turn keeps its delivered numbers, so EITHER key may collide (a duplicate identity, or a duplicate
#: delivered cite_id): no conflict target — the first row in ``cite_id`` order wins.
_INSERT_DELIVERED_SQL = (
    "INSERT INTO km.conversation_sources"
    " (conversation_id, cite_n, kind, ref_id, rev, first_trace_id, payload)"
    " VALUES (:c, :n, :k, :r, :v, :t, CAST(:p AS jsonb))"
    " ON CONFLICT DO NOTHING"
)


def assign_numbers(
    conn: Any,
    conversation_id: UUID,
    trace_id: UUID,
    blocks: Sequence[SourceIdentity],
    selected: list[dict],
    *,
    payloads: Mapping[SourceIdentity, Mapping[str, Any]] | None = None,
) -> dict[SourceIdentity, int]:
    """THE numbering transaction's body (DESIGN §6.3 [R1-F1, R2-N1]); the caller wraps it in its own short
    ``engine.begin()``.

    1. lock the conversation row (``FOR UPDATE``): two turns numbering at once serialise, so the second reads the
       first's committed numbers and never computes the same "next" number;
    2. every identity in ``blocks`` not yet in the table takes the next number, in ``blocks`` order (= order of first
       delivery); INSERT ``ON CONFLICT DO NOTHING`` on the identity; then READ BACK every number;
    3. ``UPDATE km.retrieval_traces SET selected`` for ``trace_id``: each chunk row of ``selected`` gets
       ``cite_id`` = its chunk's global number, or None when that chunk was not delivered (trimmed by the fit).
       Page and tension rows are kept as they are.

    ``payloads`` (optional; an ADDITIVE keyword beyond API-CONTRACT §4 — see the lane REPORT) is each identity's
    ``cite_payload`` wire object; it is stored on FIRST delivery only, with its ``cite_id`` set to the global number.
    Identities are matched by §5.3 (a chunk by chunk_id — a tier-3 digest passes its chunk's identity; a page by
    ``(page_id, rev)``; a claim row by claim_id). Returns ``{identity: number}`` for every identity in ``blocks``.
    """
    _lock_conversation(conn, conversation_id)
    owner_conv = conn.execute(
        text("SELECT conversation_id FROM km.retrieval_traces WHERE trace_id = :t"),
        {"t": trace_id},
    ).scalar_one_or_none()
    if owner_conv != conversation_id:
        raise ConversationStoreError(
            f"trace {trace_id} is not a turn of conversation {conversation_id}"
        )
    existing = {_key(row.identity): n for n, row in load_sources(conn, conversation_id).items()}
    next_n = max(existing.values(), default=0) + 1
    pay_by_key = {_key(i): p for i, p in (payloads or {}).items()}
    seen: set[tuple[str, str, int | None]] = set()
    for ident in blocks:
        key = _key(ident)
        if key in existing or key in seen:
            continue
        seen.add(key)
        payload = dict(pay_by_key.get(key) or {})
        if payload:
            payload["cite_id"] = next_n
        conn.execute(
            text(_INSERT_SOURCE_SQL),
            {
                "c": conversation_id,
                "n": next_n,
                "k": key[0],
                "r": key[1],
                "v": key[2],
                "t": trace_id,
                "p": json.dumps(payload, ensure_ascii=False, default=str),
            },
        )
        next_n += 1
    numbers = {_key(row.identity): n for n, row in load_sources(conn, conversation_id).items()}
    out: dict[SourceIdentity, int] = {}
    for ident in blocks:
        n = numbers.get(_key(ident))
        if n is None:  # impossible under the row lock; never silently unnumbered
            raise ConversationStoreError(f"identity {ident} did not read back a number")
        out[ident] = n
    # Only THIS turn's delivered set: a chunk trimmed by the fit gets None even when an earlier turn numbered it
    # (review r1 F2) — ``selected`` is this attempt's delivery record, not a lookup into the conversation table.
    delivered = {_key(i): n for i, n in out.items()}
    new_selected: list[dict] = []
    for row in selected:
        entry = dict(row)
        if entry.get("kind") is None and "chunk_id" in entry:
            ident = identity_from_payload({"chunk_id": entry["chunk_id"]})
            entry["cite_id"] = None if ident is None else delivered.get(_key(ident))
        new_selected.append(entry)
    n_upd = conn.execute(
        text(
            "UPDATE km.retrieval_traces SET selected = CAST(:s AS jsonb)"
            " WHERE trace_id = :t AND conversation_id = :c"
        ),
        {
            "s": json.dumps(new_selected, ensure_ascii=False),
            "t": trace_id,
            "c": conversation_id,
        },
    ).rowcount
    if n_upd != 1:
        raise ConversationStoreError(f"trace {trace_id}: selected was not updated")
    return out


def _cite_order(c: Mapping[str, Any]) -> int:
    n = c.get("cite_id")
    return n if isinstance(n, int) and not isinstance(n, bool) else 0


def _number_delivered(
    conn: Any, conversation_id: UUID, trace_id: UUID, citations: Sequence[Mapping[str, Any]]
) -> int:
    """Number a materialised turn's sources from its delivered list, KEEPING each delivered ``cite_id`` as the
    conversation number (so the stored markdown's ``[n]`` still resolves — a point answer may have gaps after a
    trim, DESIGN §3). Lowest ``cite_id`` wins a duplicate identity. Returns the rows inserted."""
    inserted = 0
    ordered = sorted(
        (c for c in citations if isinstance(c, Mapping)),
        key=_cite_order,
    )
    for c in ordered:
        n = delivered_number(c)
        ident = identity_from_payload(c)
        if ident is None or n is None:
            continue
        kind, ref, rev = _key(ident)
        inserted += conn.execute(
            text(_INSERT_DELIVERED_SQL),
            {
                "c": conversation_id,
                "n": n,
                "k": kind,
                "r": ref,
                "v": rev,
                "t": trace_id,
                "p": json.dumps(dict(c), ensure_ascii=False, default=str),
            },
        ).rowcount
    return inserted


def _legacy_sources(conn: Any, trace: Mapping[str, Any]) -> tuple[list[dict] | None, str]:
    """A pre-0063 turn's delivered list: persisted ``answers.citations``, else :func:`reconstruct_citations`, else
    None + ``not_reconstructible``; ``([], none)`` for an unanswered trace."""
    if trace["answer_id"] is None:
        return [], SOURCES_NONE
    cits = _jsonb(trace["citations"])
    if isinstance(cits, list):
        return cits, SOURCES_PERSISTED
    from km.retrieval.citations import CITATIONS_RECONSTRUCTED, reconstruct_citations

    pc = _jsonb(trace["post_check"])
    rebuilt, reason = reconstruct_citations(
        conn,
        router=_jsonb(trace["router"]) or {},
        selected=_jsonb(trace["selected"]) or [],
        post_check=pc if isinstance(pc, dict) else None,
    )
    if rebuilt is None or reason != CITATIONS_RECONSTRUCTED:
        return None, SOURCES_NOT_RECONSTRUCTIBLE
    return rebuilt, SOURCES_RECONSTRUCTED


_TRACE_FOR_MATERIALISE_SQL = """
SELECT t.trace_id, t.user_id, t.ts, t.query, t.router, t.selected, t.answer_id,
       t.conversation_id, t.turn_index, t.turn_context,
       a.citations, a.post_check, a.created_at AS answered_at
  FROM km.retrieval_traces t
  LEFT JOIN km.answers a ON a.answer_id = t.answer_id
 WHERE t.trace_id = :t
   FOR UPDATE OF t
"""


def _complete_pending(conn: Any, trace: Mapping[str, Any]) -> None:
    """A turn 0 linked by migration 0064 whose sources are ``pending`` (a pre-0062 answer): number it now."""
    ctx = _jsonb(trace["turn_context"]) or {}
    mat = ctx.get("materialised") if isinstance(ctx, dict) else None
    if not isinstance(mat, dict) or mat.get("sources") != SOURCES_PENDING:
        return
    cits, state = _legacy_sources(conn, trace)
    if cits:
        _number_delivered(conn, trace["conversation_id"], trace["trace_id"], cits)
    record_turn_context(conn, trace["trace_id"], {"materialised": {**mat, "sources": state}})


def materialise_trace(conn: Any, trace_id: UUID, *, user: UserCtx) -> UUID:
    """The first follow-up on a pre-0063 trace (DESIGN §5.4), in the caller's turn transaction: create its
    conversation (title = the question, answer language = the trace's explicit choice, created = the trace's time),
    make the trace turn 0 (``initial``, ``user_text = query``, ``finished_at`` = its answer's time) and number its
    delivered sources — persisted ``answers.citations``, else ``reconstruct_citations``; when that says
    ``not_reconstructible`` the conversation carries no sources and ``turn_context.materialised.sources`` says so
    (the UI's "sources could not be rebuilt").

    Writing a follow-up is the owner's act: anyone else (an admin included) gets :class:`ConversationNotFound`.
    A trace already in a conversation returns that conversation (finishing a 0064 ``pending`` numbering first).
    """
    trace = conn.execute(text(_TRACE_FOR_MATERIALISE_SQL), {"t": trace_id}).mappings().one_or_none()
    if trace is None or str(trace["user_id"]) != user.user_id:
        raise ConversationNotFound("trace", trace_id)
    if trace["conversation_id"] is not None:
        _complete_pending(conn, trace)
        return trace["conversation_id"]
    router = _jsonb(trace["router"]) or {}
    lang = router.get("answer_language_target") if isinstance(router, dict) else None
    cid = create_conversation(
        conn,
        user_id=str(trace["user_id"]),
        title=default_title(trace["query"]),
        answer_language=lang if isinstance(lang, str) and lang else None,
        created_at=trace["ts"],
    )
    cits, state = _legacy_sources(conn, trace)
    conn.execute(
        text(
            "UPDATE km.retrieval_traces SET conversation_id = :c, turn_index = 0, attempt = 0,"
            " turn_kind = 'initial', user_text = query, finished_at = COALESCE(:fin, ts),"
            " turn_context = COALESCE(turn_context, '{}'::jsonb) || CAST(:ctx AS jsonb)"
            " WHERE trace_id = :t"
        ),
        {
            "c": cid,
            "t": trace_id,
            "fin": trace["answered_at"],
            "ctx": json.dumps({"materialised": {"via": "follow_up", "sources": state}}),
        },
    )
    if cits:
        _number_delivered(conn, cid, trace_id, cits)
    return cid


def load_conversation(
    conn: Any, conversation_id: UUID, *, user: UserCtx, write: bool
) -> ConversationState:
    """Step 0 (DESIGN §6.1): the conversation, its visible turns and its source table — or
    :class:`ConversationNotFound` (404) when absent / not readable (``write=False``: owner or admin; an admin
    reading another user's writes the ``conversation.read_other`` audit row on ``conn``) / not writable
    (``write=True``: owner only). With ``write=True`` a 0064 ``pending`` turn 0 is numbered first, in the caller's
    transaction. The lease check is :func:`running_turn`'s, not this function's."""
    row = require_conversation(conn, conversation_id, user, write=write)
    if write:
        first = conn.execute(
            text(
                "SELECT t.trace_id, t.user_id, t.ts, t.query, t.router, t.selected, t.answer_id,"
                "       t.conversation_id, t.turn_context, a.citations, a.post_check"
                "  FROM km.retrieval_traces t LEFT JOIN km.answers a ON a.answer_id = t.answer_id"
                " WHERE t.conversation_id = :c AND t.turn_index = 0"
                "   AND t.turn_context -> 'materialised' ->> 'sources' = :p"
                "   FOR UPDATE OF t"
            ),
            {"c": conversation_id, "p": SOURCES_PENDING},
        ).mappings()
        for trace in first:
            _complete_pending(conn, trace)
    return ConversationState(
        conversation_id=row["conversation_id"],
        user_id=str(row["user_id"]),
        title=row["title"],
        answer_language=row["answer_language"],
        starred_at=row["starred_at"],
        archived_at=row["archived_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        kb_marker=_jsonb(row["kb_marker"]) or {},
        turns=tuple(visible_turns(conn, conversation_id)),
        sources=load_sources(conn, conversation_id),
    )


#: The removals newer than ``:t``: when, and the pages, passages and facts that held its document's text. No index serves the
#: two actions, so the walk starts after a health snapshot from before ``:t`` (a partial index; a day for its clock).
_REMOVALS_SQL = text(
    "SELECT ts, COALESCE(ref #> '{ids,sources.gone}', '[]') AS gone FROM km.audit_log"
    " WHERE action IN ('document.remove', 'pus.document.delete') AND ts > :t AND id > COALESCE((SELECT s.id"
    " FROM km.audit_log s WHERE s.action = 'health.snapshot' AND s.ts < CAST(:t AS timestamptz) - interval '1 day'"
    " ORDER BY s.id DESC LIMIT 1), 0)"
)


def after_removals(
    conn: Any, turns: Sequence[TurnRow], sources: Mapping[int, SourceRow]
) -> tuple[tuple[TurnView, ...], dict[int, SourceRow]]:
    """The earlier turns and the sources as a new prompt may use them (R-147-193, D-2906, D-2911). A source of
    a turn is gone if and only if a removal newer than that turn names it: the passage, the fact, or the page in any
    revision. An answer that cites one is withheld: its turn is its question. What else the store has lost is not asked."""
    ordered = sorted(turns, key=lambda t: t.turn_index)
    # a hidden attempt of a turn may have taken a source before any visible turn: its number stays reserved
    asked = [t.ts for t in ordered] + [s.first_at for s in sources.values() if s.first_at]
    first = min(asked, default=datetime.now(UTC))
    removals = [(r.ts, frozenset(r.gone)) for r in conn.execute(_REMOVALS_SQL, {"t": first})]
    ids = {n: str(s.identity.ref_id) for n, s in sources.items()}

    def gone(cited: Iterable[str | None], at: datetime) -> bool:
        return any(ts > at and not names.isdisjoint(cited) for ts, names in removals)

    views = tuple(
        replace(t.as_view(), answer_markdown=None, source_gone=True)
        if gone(
            # a conflict callout cites its facts by id
            {
                *(ids.get(n) for n in t.cited_numbers),
                *Citations.of(markdown=t.answer_markdown or "").claim_ids,
            },
            t.ts,
        )
        else t.as_view()
        for t in ordered
    )
    shown = {n: t.ts for t in ordered for n in (*t.delivered_numbers, *t.cited_numbers)}
    return views, {
        n: s for n, s in sources.items() if not gone([ids[n]], shown.get(n, s.first_at or first))
    }


def source_availability(conn: Any, sources: Iterable[SourceRow]) -> dict[int, bool]:
    """``cite_n`` → whether the source still resolves (API-CONTRACT §3 ``available``; DESIGN §6.3 "source no longer
    available"): a chunk row by chunk_id, a page revision by ``(page_id, rev)`` (a page with no recorded rev: the page
    row), a claim by claim_id. At most four bounded primary-key reads."""
    rows = list(sources)
    chunk_ids = [r.identity.ref_id for r in rows if r.identity.kind == "chunk"]
    claim_ids = [str(r.identity.ref_id) for r in rows if r.identity.kind == "claim_row"]
    pages = [r for r in rows if r.identity.kind == "page"]
    have_chunks: set[str] = set()
    if chunk_ids:
        have_chunks = {
            str(x)
            for x in conn.execute(
                text("SELECT chunk_id FROM km.chunks WHERE chunk_id = ANY(:ids)"),
                {"ids": chunk_ids},
            ).scalars()
        }
    have_claims: set[str] = set()
    if claim_ids:
        have_claims = set(
            conn.execute(
                text("SELECT claim_id FROM km.claims WHERE claim_id = ANY(:ids)"),
                {"ids": claim_ids},
            ).scalars()
        )
    # A page with a recorded rev resolves by its (page_id, rev) primary key ONLY (review r1 F7b: never every revision
    # of the page); a rev-less page by its km.pages row.
    rev_pairs = sorted(
        {(str(p.identity.ref_id), int(p.identity.rev)) for p in pages if p.identity.rev is not None}
    )
    revless = sorted({str(p.identity.ref_id) for p in pages if p.identity.rev is None})
    have_revs: set[tuple[str, int]] = set()
    if rev_pairs:
        have_revs = {
            (str(pid), int(rev))
            for pid, rev in conn.execute(
                text(
                    "SELECT r.page_id, r.rev FROM km.page_revisions r"
                    " JOIN unnest(CAST(:pids AS uuid[]), CAST(:revs AS integer[])) AS w(page_id, rev)"
                    "   ON r.page_id = w.page_id AND r.rev = w.rev"
                ),
                {"pids": [p for p, _ in rev_pairs], "revs": [v for _, v in rev_pairs]},
            ).all()
        }
    have_pages: set[str] = set()
    if revless:
        have_pages = {
            str(x)
            for x in conn.execute(
                text("SELECT page_id FROM km.pages WHERE page_id = ANY(CAST(:ids AS uuid[]))"),
                {"ids": revless},
            ).scalars()
        }
    out: dict[int, bool] = {}
    for r in rows:
        ident = r.identity
        ref = str(ident.ref_id)
        if ident.kind == "chunk":
            out[r.cite_n] = ref in have_chunks
        elif ident.kind == "claim_row":
            out[r.cite_n] = ref in have_claims
        elif ident.rev is not None:
            out[r.cite_n] = (ref, ident.rev) in have_revs
        else:
            out[r.cite_n] = ref in have_pages
    return out


# ---------------------------------------------------------------------------------------------------------------------
# knowledge-base marker
# ---------------------------------------------------------------------------------------------------------------------

#: Three index-backed (or bounded) one-row reads (DESIGN §6.6 [R1-F3]): km.documents is small (unindexed max);
#: the merge read is answered by the partial ``audit_log_entity_merge_idx``; the revision read by
#: ``page_revisions_created_at_idx`` (both migration 0063).
KB_MARKER_SQL = (
    "SELECT (SELECT max(ingested_at) FROM km.documents) AS max_document_ingested_at,"
    " (SELECT id FROM km.audit_log WHERE action IN ('entity.merge', 'entity.unmerge')"
    "   ORDER BY id DESC LIMIT 1) AS max_entity_merge_audit_id,"
    " (SELECT created_at FROM km.page_revisions ORDER BY created_at DESC LIMIT 1)"
    "   AS max_page_revision_created_at"
)


def kb_marker(conn: Any) -> dict:
    """The knowledge-base marker now (DESIGN §6.6): ISO timestamps / an audit id, None where the store has none."""
    r = conn.execute(text(KB_MARKER_SQL)).mappings().one()
    doc, merge, rev = (
        r["max_document_ingested_at"],
        r["max_entity_merge_audit_id"],
        r["max_page_revision_created_at"],
    )
    return {
        "max_document_ingested_at": doc.isoformat() if doc is not None else None,
        "max_entity_merge_audit_id": int(merge) if merge is not None else None,
        "max_page_revision_created_at": rev.isoformat() if rev is not None else None,
    }


def _marker_value(key: str, value: Any) -> Any:
    if value is None:
        return None
    if key == "max_entity_merge_audit_id":
        return int(value)
    return value if isinstance(value, datetime) else datetime.fromisoformat(str(value))


def kb_changed(stored: Mapping[str, Any] | None, current: Mapping[str, Any]) -> bool:
    """True when any part of the knowledge base moved past the stored marker (the §4.4 notice). A stored marker that
    LACKS a part the current one has (a materialised pre-0063 conversation, ``{}``) reads changed: nothing proves it
    did not. A malformed stored value reads changed too — the notice is the safe side."""
    stored = stored or {}
    for key in KB_MARKER_KEYS:
        cur = current.get(key)
        if cur is None:
            continue
        try:
            old = _marker_value(key, stored.get(key))
            if old is None or _marker_value(key, cur) > old:
                return True
        except (TypeError, ValueError):
            return True
    return False


# ---------------------------------------------------------------------------------------------------------------------
# the list
# ---------------------------------------------------------------------------------------------------------------------


def list_conversations(
    conn: Any,
    *,
    user: UserCtx,
    archived: bool,
    starred: bool | None,
    limit: int,
    mine: bool,
) -> list[dict]:
    """``GET /conversations`` (API-CONTRACT §3) over ``km.conversation_list_v``, newest ``updated_at`` first.

    ``archived`` False = the live list, True = the Archived filter; ``starred`` True = starred only, False = unstarred
    only, None = no filter (the API maps its ``starred=0|1`` query); ``limit`` 1..100. ``mine=False`` (every user's
    conversations) is admin-only — :class:`ConversationForbidden` otherwise — and adds each row's ``user_id``.
    A ``materialised: false`` row is a pre-0063 single trace: ``conversation_id`` None and ``trace_id`` set.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= LIST_LIMIT_MAX:
        raise ConversationStoreError(
            f"limit must be an integer 1..{LIST_LIMIT_MAX} (got {limit!r})"
        )
    if not mine and user.role != "admin":
        raise ConversationForbidden()
    where = ["archived" if archived else "NOT archived"]
    params: dict[str, Any] = {"n": limit}
    if mine:
        where.append("user_id = :u")
        params["u"] = user.user_id
    if starred is not None:
        where.append("starred" if starred else "NOT starred")
    rows = conn.execute(
        text(
            "SELECT conversation_id, trace_id, user_id, title, created_at, updated_at, turns, starred, archived,"
            "       materialised"
            "  FROM km.conversation_list_v"
            f" WHERE {' AND '.join(where)}"
            " ORDER BY updated_at DESC, conversation_id, trace_id LIMIT :n"
        ),
        params,
    ).mappings()
    out: list[dict] = []
    for r in rows:
        item: dict[str, Any] = {
            "conversation_id": r["conversation_id"],
            "title": r["title"],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
            "turns": int(r["turns"]),
            "starred": bool(r["starred"]),
            "archived": bool(r["archived"]),
            "materialised": bool(r["materialised"]),
        }
        if not r["materialised"]:
            item["trace_id"] = r["trace_id"]
        if not mine:
            item["user_id"] = r["user_id"]
        out.append(item)
    return out
