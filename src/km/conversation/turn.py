"""One conversation turn (session 141 lane TURN; DESIGN.md Rev 2.3 §6, §8; API-CONTRACT v1.1 §2, §4).

DARK: reached only from ``POST /ask`` with ``[conversation].enabled = true`` (:func:`begin_turn` refuses otherwise).
Single-shot ``/ask``, eval and scripts keep calling :func:`km.retrieval.ask.run_ask` unchanged.

A turn is ONE trace (principle 4). Its life:

1. **Step 0 — begin** (:func:`begin_turn`, one short transaction): load or create the conversation, refuse while a
   turn of it holds the heartbeat lease (:class:`ConversationBusy` → 409), fix the turn position (a new turn, or the
   next attempt of the last turn on a retry) and write the turn's trace row and its link at ONCE. The row is written at
   the START (not after retrieval as a single-shot trace is) so the lease covers the interpreter and the retrieval
   too; :func:`km.retrieval.trace.update_trace` completes it once retrieval has run (still before composition).
2. **Run** (:func:`execute_turn`) under a :class:`km.conversation.store.TurnLiveness` thread (its own autocommit
   connection; DESIGN §6.1): interpret a follow-up (§6.2) → the evidence for its kind (§6.3: carried sources RE-READ
   from the store, a missing one dropped and flagged; fresh retrieval on the standalone query through run_ask's own
   seams — point path, router, synthesis context, tier 3) → the per-turn budget split and the history block (§6.5,
   §7.1; COMPOSE's allocator) → the numbering transaction (§6.3 [R1-F1, R2-N1]; ``store.assign_numbers`` with the
   blocks' payloads, contract v1.1) → compose with the conversation prompts and renderer (§6.4) → today's post-checks
   on THIS turn's delivered set, plus "cited ⊆ carried" on reshape / consolidated (§6.7) → persist the answer, the
   turn record (``turn_context``), the conversation's ``updated_at`` + kb_marker and ``finished_at``, in one
   transaction.

``finished_at`` is set on EVERY exit path: the persist transaction on success, :func:`execute_turn`'s handler on any
exception (``turn_error`` = the exception TYPE name — never its text). No transaction is held across a model call:
every write on the trace row (update, turn context, numbering) commits before the next generating call, so the
liveness thread's beat never waits out a row lock (lane SCHEMA rule, ``TurnLiveness`` docstring).

Consolidate (§6.8) runs through ``km.conversation.consolidate.run_consolidate`` (lane CONSOL; API-CONTRACT §4 seam).
"""

from __future__ import annotations

import dataclasses
import logging
import math
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import UUID

from sqlalchemy import text

from km.common.config import generate_model
from km.common.degradations import retrieval as degrade
from km.common.prompts import SOURCE_IDENTITY_AMBIGUOUS, SOURCE_IDENTITY_UNREAD, ResolvedPrompt
from km.conversation import (
    CarriedSource,
    Interpretation,
    SourceIdentity,
    TurnAction,
    TurnContext,
    TurnKind,
    TurnOutcome,
    TurnView,
    store,
)
from km.conversation.access import ConversationNotFound, require_conversation
from km.conversation.config import ConversationConfig, conversation_config
from km.conversation.history import (
    HistoryAllocation,
    allocate_history_detailed,
    composer_chars_per_token,
    split_turn_budget,
)
from km.conversation.store import TurnCancelled
from km.retrieval import ask as A
from km.retrieval.citations import cite_payload
from km.retrieval.composer import (
    _MAX_TENSIONS,
    CiteBlock,
    CiteBlockV2,
    _budget_for_system_prompt,
    _drop_tension_callouts,
    _generate_kwargs,
    _reasoning_kwargs,
    build_blocks,
    build_blocks_v2,
    composer_version_stamp,
    conversation_block_tokens,
    conversation_fixed_tokens,
    render_conversation_user_message,
    resolved_prompt_for,
    unresolved_version_stamp,
)
from km.retrieval.hybrid import personal_request
from km.retrieval.post_checks import (
    append_tension_callouts,
    citation_check,
    cited_ids,
    fa_fold_inputs,
    flag_zero_assertion,
    fold_citation_digits,
    fold_persian_letters,
    is_zero_assertion_answer,
    page_only_answer,
    strip_and_flag,
    tension_coverage_check,
)
from km.retrieval.trace import TraceRecord, persist_answer, persist_trace, update_trace
from km.synth.render import est_tokens
from km.synth.types import plain_words

if TYPE_CHECKING:
    from km.common.llm import LLMClient

__all__ = [
    "ROLE_CONV",
    "ROLE_CONV_POINT",
    "ROLE_CONV_RESHAPE",
    "STAGE_INTERPRETING",
    "PAUSE_AUDIT_ACTION",
    "TOPIC_SWITCH_CHOICES",
    "TopicSwitchChoice",
    "CANCEL_POLL_S",
    "ConversationBusy",
    "TurnCancelled",
    "TurnRequestError",
    "TurnStart",
    "begin_turn",
    "execute_turn",
    "run_turn",
]

log = logging.getLogger(__name__)

#: The prompt roles (scaffold rows in km.common.prompts; files filled by lane COMPOSE).
ROLE_CONV_POINT = "conv_point"
ROLE_CONV = "conv"
ROLE_CONV_RESHAPE = "conv_reshape"

#: API-CONTRACT §2 ``progress`` stages this module adds (``retrieving`` / ``composing`` / ``checking`` / ``revising``
#: are run_ask's own; ``outlining`` / ``writing_section`` come from Consolidate's progress callback).
STAGE_INTERPRETING = "interpreting"

#: The trace's ``query`` of a consolidated turn whose request carried no text (``query`` NOT NULL).
CONSOLIDATE_QUERY = "Consolidate the conversation"

#: ``router.path`` of the turns that run no retrieval (single-shot rows only ever say point / point+synthesis).
PATH_RESHAPE = "reshape"
PATH_CONSOLIDATED = "consolidated"

ProgressCb = Callable[[str, Mapping[str, Any]], None]

#: R-141-25 (API-CONTRACT 1.5 §9): the one choice a request carries after a topic-switch pause.
TopicSwitchChoice = Literal["continue"]
TOPIC_SWITCH_CHOICES: frozenset[str] = frozenset({"continue"})


class ConversationBusy(RuntimeError):
    """A turn of this conversation still holds the heartbeat lease (DESIGN §6.1; API-CONTRACT §2's 409).
    ``trace_id`` names the running turn."""

    def __init__(self, trace_id: UUID) -> None:
        super().__init__(f"a turn of this conversation is still running: {trace_id}")
        self.trace_id = trace_id


class TurnRequestError(ValueError):
    """A turn request the conversation cannot take (the API's 422): the lever is off, an empty query without
    ``action: "consolidate"``, a consolidate with fewer than two answered turns, a retry of anything but the last
    turn's visible attempt."""


@dataclass(frozen=True)
class TurnStart:
    """What :func:`begin_turn` committed: the turn's trace row, linked to its conversation at its position."""

    conversation_id: UUID
    trace_id: UUID
    turn_index: int
    attempt: int
    parent_trace_id: UUID | None
    #: initial (turn 0) / consolidated (the action, or a retry of one) / None = a follow-up, read by the interpreter.
    fixed_kind: TurnKind | None
    action: TurnAction
    user_text: str
    query_language: str
    #: the explicit answer-language choice for THIS turn (None = auto): the request's, else the conversation's.
    answer_language_choice: str | None
    created: bool
    #: the conversation as loaded in step 0 (None for a new one) and the visible turns BEFORE this turn.
    state: store.ConversationState | None = field(default=None, compare=False)
    prior: tuple[store.TurnRow, ...] = field(default=(), compare=False)
    #: ``prior`` and the conversation's sources as this turn's prompts may use them (store.after_removals, R-147-193).
    views: tuple[TurnView, ...] = field(default=(), compare=False)
    usable: Mapping[int, store.SourceRow] = field(default_factory=dict, compare=False)
    #: R-141-25: ``"continue"`` = the user chose to continue this thread after a topic-switch pause (the gate is
    #: bypassed for this request); None = the gate applies.
    topic_switch_choice: TopicSwitchChoice | None = None
    #: OI-807: the conversation had no visible turn (its only turns were cancelled), so this turn is its first
    #: question again: step 0 reset the title to this question's default, and the API's title job runs as on a new one.
    retitled: bool = False


# --------------------------------------------------------------------------------------------- step 0


def _detect(user_text: str) -> str:
    from km.retrieval.qlang import detect_query_language

    return detect_query_language(user_text)


#: PUS-P4-H5 (lane E-API-2): is the conversation of the request store? Overlay 0002 gives every row of a personal
#: conversation ``store_id = km.current_store()`` at its creation, so the comparison is the transaction's own scope.
_IN_REQUEST_STORE_SQL = (
    "SELECT store_id = km.current_store() FROM km.conversations WHERE conversation_id = :c"
)


def require_conversation_in_request_store(conn: Any, conversation_id: UUID) -> None:
    """A personal turn continues only a conversation of the request's own store (CONTRACTS.md section 3.6: "the
    scope is fixed at the conversation's creation"). Row-level security already hides another store's row; this is
    the same rule in code, so a policy regression alone opens nothing. Any other answer is the missing-id 404
    (``ConversationNotFound``), the same body as an id that does not exist. Personal requests only: the corpus
    database has no ``km.current_store()``."""
    same = conn.execute(text(_IN_REQUEST_STORE_SQL), {"c": conversation_id}).scalar_one_or_none()
    if same is not True:
        raise ConversationNotFound("conversation", conversation_id)


def begin_turn(
    engine: Any,
    cfg: Any,
    *,
    user: Any,
    conversation_id: UUID | None,
    user_text: str,
    action: TurnAction = "ask",
    retry_of: UUID | None = None,
    answer_language_choice: str | None = None,
    topic_switch_choice: str | None = None,
) -> TurnStart:
    """Step 0 (DESIGN §6.1) in ONE short transaction. Raises :class:`TurnRequestError` (422),
    ``store.ConversationNotFound`` (404: absent, or not the caller's to write) or :class:`ConversationBusy` (409)."""
    from km.retrieval.answer_language import AUTO, resolve_answer_language_target

    conv = conversation_config(cfg)
    if not conv.enabled:
        raise TurnRequestError("conversations are not enabled")
    if action not in ("ask", "consolidate"):
        raise TurnRequestError(f"unknown action {action!r}")
    text_in = user_text or ""
    if not text_in.strip() and action != "consolidate":
        raise TurnRequestError(
            "query must not be empty (an empty query is allowed only with action consolidate)"
        )
    if action == "consolidate" and conversation_id is None and retry_of is None:
        raise TurnRequestError("consolidate needs a conversation_id")
    # R-141-25 (Fable r1 m1): "continue" on a NEW conversation is accepted and has no effect (turn 0 is never gated),
    # so a client that sends it there gets today's answer, not a refusal; any other value is a 422.
    if topic_switch_choice is not None and topic_switch_choice not in TOPIC_SWITCH_CHOICES:
        raise TurnRequestError(f"unknown topic_switch_choice {topic_switch_choice!r}")
    explicit = answer_language_choice if answer_language_choice not in (None, AUTO) else None
    if explicit is not None:
        resolve_answer_language_target(explicit, "en")  # AnswerLanguageError before any write

    with engine.begin() as conn:
        cid = conversation_id
        if cid is None and retry_of is not None:
            cid = conn.execute(
                text("SELECT conversation_id FROM km.retrieval_traces WHERE trace_id = :t"),
                {"t": retry_of},
            ).scalar_one_or_none()
            if (
                cid is None
            ):  # a pre-0063 single trace: its first write materialises it (DESIGN §5.4)
                cid = store.materialise_trace(conn, retry_of, user=user)
        created = cid is None
        retitled = False
        state: store.ConversationState | None = None
        if cid is None:
            cid = store.create_conversation(
                conn,
                user_id=user.user_id,
                title=store.default_title(text_in),
                answer_language=explicit,
            )
            position = store.TurnPosition(0, 0, None)
            prior: tuple[store.TurnRow, ...] = ()
        else:
            # Lock FIRST (review F2): the step-0 snapshot (turns, sources) and the position must come from the same
            # locked view, or a turn committing between the two reads leaves this turn's history a turn short.
            require_conversation(conn, cid, user, write=True, lock=True)
            if personal_request():
                require_conversation_in_request_store(conn, cid)
            state = store.load_conversation(conn, cid, user=user, write=True)
            try:
                position = store.next_turn_position(
                    conn, cid, retry_of=retry_of
                )  # re-locks (no-op)
            except store.ConversationStoreError as exc:
                raise TurnRequestError(str(exc)) from exc
            running = store.running_turn(conn, cid, lease_s=conv.turn_lease_s)
            if running is not None:
                raise ConversationBusy(running)
            prior = tuple(t for t in state.turns if t.turn_index < position.turn_index)
            if not state.turns and position.turn_index == 0 and text_in.strip():
                # OI-807: every earlier turn was cancelled — the title (the default, or the generated one) came
                # from a cancelled question; this question names the conversation now. A late title of the
                # cancelled turn loses (apply_title only replaces the default it expected).
                store.set_title(conn, cid, store.default_title(text_in))
                retitled = True
        retried = next((t for t in (state.turns if state else ()) if t.trace_id == retry_of), None)
        views, usable = store.after_removals(conn, prior, state.sources if state else {})
        fixed: TurnKind | None
        if action == "consolidate" or (retried is not None and retried.turn_kind == "consolidated"):
            fixed, action = "consolidated", "consolidate"
            answered = [v for v in views if v.kind != "consolidated" and v.answer_markdown]
            if len(answered) < 2:
                raise TurnRequestError("consolidate needs at least two answered turns")
        elif position.turn_index == 0:
            fixed = "initial"
        else:
            fixed = None
        if not text_in.strip():
            text_in = retried.user_text if retried is not None else ""
        query_language = (
            _detect(text_in) if text_in.strip() else (prior[-1].query_language if prior else "en")
        )
        choice = explicit
        if choice is None and answer_language_choice is None and state is not None:
            choice = state.answer_language  # the conversation default (DESIGN §4.5)
        rec = TraceRecord(
            user_id=user.user_id,
            query=text_in if text_in.strip() else CONSOLIDATE_QUERY,
            query_language=query_language,
            router={"path": "pending", "query_language": query_language},
            stages={},
            selected=[],
        )
        trace_id = persist_trace(conn, rec)
        store.link_turn(
            conn,
            trace_id=trace_id,
            conversation_id=cid,
            position=position,
            # a follow-up's kind is the interpreter's; until it answers the row says new_aspect (rewritten after)
            turn_kind=fixed or "new_aspect",
            user_text=text_in,
        )
    return TurnStart(
        conversation_id=cid,
        trace_id=trace_id,
        turn_index=position.turn_index,
        attempt=position.attempt,
        parent_trace_id=position.parent_trace_id,
        fixed_kind=fixed,
        action=action,
        user_text=text_in,
        query_language=query_language,
        answer_language_choice=choice,
        created=created,
        state=state,
        prior=prior,
        views=views,
        usable=usable,
        topic_switch_choice=cast("TopicSwitchChoice | None", topic_switch_choice),
        retitled=retitled,
    )


# --------------------------------------------------------------------------------------------- helpers


#: OI-807: the shortest gap between two cancel reads made from INSIDE a streaming compose call (a token or a reasoning
#: tick); the stage boundaries read at once.
CANCEL_POLL_S = 2.0


class _CancelWatch:
    """OI-807 (R-142-147): one running turn's view of a user cancel. The cancel route writes the cancel to the trace row
    (``store.cancel_turn``); the worker reads it at its check points and stops with :class:`TurnCancelled`.

    The flag is STICKY: once any check point (any thread — a consolidation section, the stream callback) has seen the
    cancel, every later :meth:`check` raises, so a broad ``except`` in a stage that swallowed the first raise cannot
    let the turn run on. The persist and numbering transactions re-check under the row lock
    (``store.lock_unfinished_turn``), which is the invariant: a cancelled turn never gains an answer."""

    def __init__(self, engine: Any, trace_id: UUID) -> None:
        self._engine = engine
        self._trace_id = trace_id
        self._flag = threading.Event()
        self._lock = threading.Lock()
        self._last = -math.inf

    def mark(self) -> None:
        self._flag.set()

    def check(self) -> None:
        """Raise :class:`TurnCancelled` once a cancel has been seen (no database read)."""
        if self._flag.is_set():
            raise TurnCancelled(f"turn {self._trace_id} was cancelled")

    def poll(self, *, force: bool = False) -> None:
        """Read the cancel (one primary-key read), at most every :data:`CANCEL_POLL_S` unless ``force``; raise when it
        is there. A failed read is logged and ignored (the next check point, and the persist lock, still hold)."""
        self.check()
        if (
            not force
        ):  # the throttle paces the in-call reads only; a forced stage read leaves it alone
            now = time.monotonic()
            with self._lock:
                if now - self._last < CANCEL_POLL_S:
                    return
                self._last = now
        try:
            with self._engine.connect() as conn:
                hit = store.turn_cancelled(conn, self._trace_id)
        except Exception:  # noqa: BLE001 — a missed read costs one check point; persist re-checks under the lock
            log.warning("turn %s: cancel check failed", self._trace_id, exc_info=True)
            return
        if hit:
            self.mark()
            self.check()


#: The running turns of THIS process by trace id (OI-807): ``_beat`` and ``_persist`` find a turn's watch here.
_WATCHES: dict[UUID, _CancelWatch] = {}
_WATCHES_LOCK = threading.Lock()


def _watch(trace_id: UUID) -> _CancelWatch | None:
    with _WATCHES_LOCK:
        return _WATCHES.get(trace_id)


def _polled[T](watch: _CancelWatch, cb: Callable[[T], None] | None) -> Callable[[T], None] | None:
    """OI-807: wrap a stream / reasoning callback so each call is a (throttled) cancel check point; None stays None."""
    if cb is None:
        return None
    inner = cb

    def wrapped(value: T) -> None:
        watch.poll()
        inner(value)

    return wrapped


def _beat(engine: Any, trace_id: UUID) -> None:
    """A stage-boundary heartbeat (DESIGN §6.1): its own committed transaction. Never raises on a failed beat; raises
    :class:`TurnCancelled` when the beat finds the turn cancelled (OI-807: a stage boundary is a stop point)."""
    cancelled = False
    try:
        with engine.begin() as conn:
            store.touch_heartbeat(conn, trace_id)
            cancelled = store.turn_cancelled(conn, trace_id)
    except Exception:  # noqa: BLE001 — the liveness thread is the guarantee; a missed boundary beat costs nothing
        log.warning("turn %s: stage heartbeat failed", trace_id, exc_info=True)
    if cancelled:
        w = _watch(trace_id)
        if w is not None:
            w.mark()
        raise TurnCancelled(f"turn {trace_id} was cancelled")


def identity_of(block: CiteBlockV2) -> SourceIdentity:
    """The §5.3 identity of a composer block: a chunk (a tier-3 digest included) by chunk_id, a page by
    ``(page_id, rev)``, a claim row by claim_id."""
    if block.kind == "page":
        return SourceIdentity("page", block.ref_id, block.rev)
    if block.kind == "claim_row":
        return SourceIdentity("claim_row", str(block.claim_id), None)
    return SourceIdentity("chunk", block.ref_id, None)


def _title(payload: Mapping[str, Any]) -> str:
    t = payload.get("title") or payload.get("doc_title")
    return str(t) if t else str(payload.get("kind") or "chunk")


def read_carried(
    engine: Any, sources: Mapping[int, store.SourceRow], numbers: Sequence[int]
) -> tuple[list[CarriedSource], list[CiteBlockV2], list[int]]:
    """Re-read carried sources FROM THE STORE (DESIGN §6.3 — never from an earlier prompt): a chunk by chunk_id, a
    page at its stored revision, a claim row by claim_id. Returns ``(carried, blocks, missing)``: ``blocks`` are the
    available ones as composer blocks with ``cite_id`` = their conversation number, in ``numbers`` order;
    ``missing`` the numbers that no longer resolve (or are not in the table)."""
    want = list(dict.fromkeys(int(n) for n in numbers))
    rows = [sources[n] for n in want if n in sources]
    if not rows:
        return [], [], want
    with engine.connect() as conn:
        avail = store.source_availability(conn, rows)
        chunk_ids = [
            cast(UUID, r.identity.ref_id)
            for r in rows
            if r.identity.kind == "chunk" and avail.get(r.cite_n)
        ]
        chunks = {b.chunk_id: b for b in build_blocks(conn, chunk_ids)} if chunk_ids else {}
        pages: dict[tuple[str, int | None], tuple[str, str]] = {}
        page_rows = [r for r in rows if r.identity.kind == "page" and avail.get(r.cite_n)]
        if page_rows:
            for r in page_rows:
                if r.identity.rev is not None:
                    got = conn.execute(
                        text(
                            "SELECT pr.markdown, p.kind FROM km.page_revisions pr"
                            " JOIN km.pages p ON p.page_id = pr.page_id"
                            " WHERE pr.page_id = :p AND pr.rev = :r"
                        ),
                        {"p": r.identity.ref_id, "r": r.identity.rev},
                    ).one_or_none()
                else:  # a rev-less page (a reconstructed pre-L-FIX answer): its current revision
                    got = conn.execute(
                        text(
                            "SELECT pr.markdown, p.kind FROM km.pages p"
                            " JOIN km.page_revisions pr ON pr.page_id = p.page_id AND pr.rev = p.current_rev"
                            " WHERE p.page_id = :p"
                        ),
                        {"p": r.identity.ref_id},
                    ).one_or_none()
                if got is not None:
                    pages[(str(r.identity.ref_id), r.identity.rev)] = (
                        plain_words(got[0]),
                        got[1],
                    )
        claim_ids = [
            str(r.identity.ref_id)
            for r in rows
            if r.identity.kind == "claim_row" and avail.get(r.cite_n)
        ]
        claims: dict[str, Mapping[str, Any]] = {}
        if claim_ids:
            claims = {
                str(m["claim_id"]): m
                for m in conn.execute(
                    text(
                        "SELECT claim_id, chunk_id, doc_id, char_start, char_end, quote"
                        "  FROM km.claims WHERE claim_id = ANY(:ids)"
                    ),
                    {"ids": claim_ids},
                ).mappings()
            }
    carried: list[CarriedSource] = []
    blocks: list[CiteBlockV2] = []
    missing = [n for n in want if n not in sources]
    for r in rows:
        ident, pay = r.identity, r.payload
        block: CiteBlockV2 | None = None
        if ident.kind == "chunk":
            cb = chunks.get(cast(UUID, ident.ref_id))
            if cb is not None:
                block = CiteBlockV2(
                    cite_id=r.cite_n,
                    kind="chunk",
                    ref_id=cb.chunk_id,
                    title=cb.doc_title,
                    text=cb.text,
                    source_type=cb.source_type,
                    language=cb.language,
                    page=cb.page,
                    visual=cb.visual,
                )
        elif ident.kind == "page":
            got = pages.get((str(ident.ref_id), ident.rev))
            if got is not None:
                block = CiteBlockV2(
                    cite_id=r.cite_n,
                    kind="page",
                    ref_id=cast(UUID, ident.ref_id),
                    title=_title(pay),
                    text=got[0],
                    page_kind=got[1],
                    rev=ident.rev,
                )
        else:
            c = claims.get(str(ident.ref_id))
            if c is not None:
                block = CiteBlockV2(
                    cite_id=r.cite_n,
                    kind="claim_row",
                    ref_id=c["chunk_id"],
                    title=_title(pay),
                    text=c["quote"],
                    claim_id=str(c["claim_id"]),
                    doc_id=c["doc_id"],
                    char_start=c["char_start"],
                    char_end=c["char_end"],
                    advisory=pay.get("advisory"),
                    supporting_documents=pay.get("supporting_documents"),
                    entity=pay.get("entity"),
                    attribute=pay.get("attribute"),
                    value=pay.get("value"),
                )
        if block is None:
            missing.append(r.cite_n)
        else:
            blocks.append(block)
        carried.append(
            CarriedSource(
                cite_n=r.cite_n,
                identity=ident,
                title=block.title if block is not None else _title(pay),
                text=block.text if block is not None else None,
                available=block is not None,
                payload=pay,
            )
        )
    return carried, blocks, sorted(set(missing))


def _interpretation_wire(interp: Interpretation) -> dict[str, Any]:
    """API-CONTRACT §2 ``interpretation`` event payload."""
    return {
        "kind": interp.kind,
        "standalone_query": interp.standalone_query,
        "focus_cites": list(interp.focus_cites),
        "focus_turn": interp.focus_turn,
        "correction": interp.correction,
        "degraded": interp.degraded,
    }


def _document_signal(
    engine: Any,
    start: TurnStart,
    interp: Interpretation,
    kind: TurnKind,
    sources: Mapping[int, store.SourceRow],
    delivered_fresh: Sequence[CiteBlockV2],
    record: dict[str, Any],
    notice_cb: Callable[[dict], None] | None,
) -> None:
    """Lane TOPICSW §R1: the marker-independent topic-switch rule (km.conversation.notice.topic_switch_signal) over the
    DISTINCT documents of this turn's FRESH delivered sources vs every source the conversation NUMBERED before this
    turn (its source table as loaded at step 0 — offered to a composer, delivered or not — minus numbers an earlier
    failed attempt of THIS turn reserved). Recorded
    on every follow-up as ``turn_context.topic_switch_signal``; when it decides a switch the interpreter did not flag,
    the same notice is stored and sent now (after composing, still before ``final``)."""
    from km.conversation.notice import doc_key, fresh_doc_share, topic_switch_notice
    from km.conversation.notice import topic_switch_signal as decide
    from km.retrieval.answer_language import resolve_answer_language_target

    with engine.connect() as conn:
        mine = _turn_trace_ids(conn, start.conversation_id, start.turn_index)
    earlier = [
        doc_key(r.identity.kind, r.identity.ref_id, r.payload.get("title"))
        for r in sources.values()
        if r.first_trace_id is None or r.first_trace_id not in mine
    ]
    share = fresh_doc_share([doc_key(b.kind, b.ref_id, b.title) for b in delivered_fresh], earlier)
    sig = decide(
        interpreter=interp.topic_switch, kind=kind, correction=interp.correction, share=share
    )
    record["topic_switch_signal"] = sig
    if sig["effective"] and not interp.topic_switch:
        notice = topic_switch_notice(
            resolve_answer_language_target(start.answer_language_choice, start.query_language)
        )
        record["interpretation"]["notice"] = notice
        if notice_cb is not None:
            notice_cb(dict(notice))


def _set_turn_kind(conn: Any, trace_id: UUID, kind: TurnKind) -> None:
    conn.execute(
        text("UPDATE km.retrieval_traces SET turn_kind = :k WHERE trace_id = :t"),
        {"k": kind, "t": trace_id},
    )


def _no_retrieval_trace(
    start: TurnStart, *, query: str, path: str, warns: Sequence[dict], user_id: str
) -> TraceRecord:
    """The trace record of a reshape / consolidated turn: no retrieval ran, so no stages and no selected rows; the
    router names the path that ran (the carried set is on ``turn_context.carried``)."""
    router: dict[str, Any] = {
        "normalized_query": query,
        "query_language": start.query_language,
        "path": path,
    }
    if warns:
        router["degraded"] = [dict(w) for w in warns]
    if start.answer_language_choice is not None:
        router["answer_language_target"] = start.answer_language_choice
    return TraceRecord(
        user_id=user_id,
        query=query,
        query_language=start.query_language,
        router=router,
        stages={},
        selected=[],
    )


# --------------------------------------------------------------------------------------------- composition


def _conv_generate(
    llm: LLMClient,
    cfg: Any,
    messages: list[dict],
    *,
    stream_cb: Callable[[str], None] | None,
    reasoning_cb: Callable[[int], None] | None,
) -> str:
    """One conversation compose call. The output budget and the thinking flag come from the composer's own lever
    helper (``_generate_kwargs``: ``enable_thinking`` stated on every call, the reasoning budget when the lever is on)
    — the same wire body as today's composer calls. Streams when ``stream_cb`` is given (the draft only)."""
    composer_cfg = cfg.toml.get("composer", {})
    max_tokens = int(composer_cfg.get("max_tokens", 2048))
    temperature = float(composer_cfg.get("temperature", 0.2))
    model = generate_model(cfg)
    if stream_cb is not None:
        return llm.generate_stream(
            messages,
            model=model,
            temperature=temperature,
            on_delta=stream_cb,
            **_generate_kwargs(cfg, max_tokens, streaming=True),
            **_reasoning_kwargs(cfg, reasoning_cb),
        )
    return llm.generate(
        messages,
        model=model,
        temperature=temperature,
        **_generate_kwargs(cfg, max_tokens, streaming=False),
    )


@dataclass
class _Fit:
    """One budget fit of a turn's message: the kept carried / fresh blocks (prefixes) and the history block."""

    carried: list[CiteBlockV2]
    fresh: list[CiteBlockV2]
    history: HistoryAllocation | None
    split: Any


def _fit_turn(
    *,
    budget: int,
    views: Sequence[TurnView],
    focus_turn: int | None,
    carried: list[CiteBlockV2],
    fresh: list[CiteBlockV2],
    question_tokens: int,
    conv: ConversationConfig,
    cpt: float,
) -> _Fit:
    """DESIGN §7.1 over ``budget``: COMPOSE's split, charged as its docstring says (fixed question/scaffolding, each
    block's render, the history floor/full sizes +1 for the joining blank line), then the history block at the
    granted size (−1 for that same blank line)."""
    facts = any(b.kind == "claim_row" for b in (*carried, *fresh))
    floor = full = 0
    if views:
        at_cap = allocate_history_detailed(
            views,
            focus_turn=focus_turn,
            budget_tokens=conv.history_max_tokens,
            cfg=conv,
            chars_per_token=cpt,
        )
        floor, full = at_cap.floor_tokens + 1, at_cap.full_tokens + 1
    split = split_turn_budget(
        input_budget=budget,
        question_tokens=question_tokens,
        history_floor_tokens=floor,
        history_full_tokens=full,
        carried_tokens=[
            conversation_block_tokens(b, facts=facts, chars_per_token=cpt) for b in carried
        ],
        fresh_tokens=[
            conversation_block_tokens(b, facts=facts, chars_per_token=cpt) for b in fresh
        ],
        cfg=conv,
    )
    history = (
        allocate_history_detailed(
            views,
            focus_turn=focus_turn,
            budget_tokens=max(0, split.history_tokens - 1),
            cfg=conv,
            chars_per_token=cpt,
        )
        if views
        else None
    )
    return _Fit(carried[: split.carried_kept], fresh[: split.fresh_kept], history, split)


@dataclass
class _Composed:
    markdown: str
    status: str
    post_check: dict
    timings: dict
    tensions_rendered: list[UUID]
    delivered: list[CiteBlockV2]
    prompt: ResolvedPrompt | None
    fits: list[_Fit]


def _compose_turn(
    engine: Any,
    cfg: Any,
    llm: Any,
    conv: ConversationConfig,
    *,
    start: TurnStart,
    path: Literal["point", "synthesis", "reshape"],
    views: Sequence[TurnView],
    focus_turn: int | None,
    carried: list[CiteBlockV2],
    fresh: list[CiteBlockV2],
    tensions: Sequence[Any] | None,
    standalone: str | None,
    reshape_instruction: str | None,
    target: str,
    number: Callable[[list[CiteBlockV2], list[CiteBlockV2]], list[CiteBlockV2]],
    stream_cb: Callable[[str], None] | None,
    stage: Callable[[str], None],
    reasoning_cb: Callable[[int], None] | None,
) -> _Composed:
    """Fit → number → compose → post-check → regenerate once → strip-and-flag / append, mirroring run_ask's
    ``_compose_point`` / ``_compose_synthesis`` discipline on the conversation message (DESIGN §6.4, §6.7).

    ``number(carried, fresh)`` runs the numbering transaction over the FINAL block list and returns it with global
    cite ids; it is called once before the draft and again only when the regeneration admits fewer blocks."""
    role = {"point": ROLE_CONV_POINT, "synthesis": ROLE_CONV, "reshape": ROLE_CONV_RESHAPE}[path]
    prompt = resolved_prompt_for(cfg, role)
    cpt = composer_chars_per_token(cfg)
    composer_cfg = cfg.toml.get("composer", {})
    max_tensions = int(composer_cfg.get("max_tensions", _MAX_TENSIONS))
    all_tensions = list(tensions or ())
    shown_tensions = all_tensions[:max_tensions] if max_tensions > 0 else []
    render_tensions = shown_tensions if path == "synthesis" else None
    q_tokens = conversation_fixed_tokens(
        user_text=start.user_text,
        standalone_query=standalone,
        query_language=target,
        tensions=render_tensions,
        reshape_instruction=reshape_instruction,
        chars_per_token=cpt,
    )
    budget = _budget_for_system_prompt(cfg, prompt.text)
    fit = _fit_turn(
        budget=budget,
        views=views,
        focus_turn=focus_turn,
        carried=carried,
        fresh=fresh,
        question_tokens=q_tokens,
        conv=conv,
        cpt=cpt,
    )
    fits = [fit]
    delivered = number(fit.carried, fit.fresh)

    def messages_for(f: _Fit, blocks: list[CiteBlockV2], correction: str | None) -> list[dict]:
        user_msg = render_conversation_user_message(
            history=f.history.plan.rendered if f.history is not None else "",
            blocks=blocks,
            user_text=start.user_text,
            standalone_query=standalone,
            query_language=target,
            tensions=render_tensions,
            reshape_instruction=reshape_instruction,
        )
        msgs = [{"role": "system", "content": prompt.text}, {"role": "user", "content": user_msg}]
        if correction is not None:
            msgs.append({"role": "user", "content": correction})
        return msgs

    first_token: dict[str, float] = {}
    started = time.perf_counter()
    _beat(engine, start.trace_id)
    draft = _conv_generate(
        llm,
        cfg,
        messages_for(fit, delivered, None),
        stream_cb=A._timed_stream(stream_cb, first_token),
        reasoning_cb=reasoning_cb,
    )
    # OI-216(b), as composer-v2 does with no tension supplied: no conflict callout can be legitimate on a reshape
    # (its prompt forbids them) or on a synthesis turn shown no tension. The point path keeps composer-v1's behaviour.
    drop_callouts = path == "reshape" or (path == "synthesis" and not shown_tensions)
    if drop_callouts:
        draft = _drop_tension_callouts(draft)
    stage(A.STAGE_CHECKING)
    cc = citation_check(draft, delivered)
    za = is_zero_assertion_answer(draft)
    page_only: bool | None = None
    fires_page_only = False
    tc_seen = None
    if path == "synthesis":
        page_only = page_only_answer(draft, delivered).page_only
        fires_page_only = page_only and A.page_only_regen_enabled(cfg)
        tc_seen = tension_coverage_check(draft, shown_tensions)
    ok = cc.ok and not za and not fires_page_only and (tc_seen is None or tc_seen.ok)
    details = [
        A._attempt_record(
            1, cc, tc_seen, regenerated=not ok, zero_assertion=za, page_only=page_only
        )
    ]
    attempts = 1
    markdown = draft
    if not ok:
        feedback = A._compose_feedback(cc, tc_seen, zero_assertion=za, page_only=fires_page_only)
        correction = f"<correction>\n{feedback}\n</correction>"
        stage(A.STAGE_REVISING)
        # The correction turn is charged against the same window, so the regeneration may admit fewer blocks
        # (prefixes of the draft's — the split trims tail-first); their numbers are already fixed.
        regen_fit = _fit_turn(
            budget=budget - math.ceil(est_tokens(correction, cpt)),
            views=views,
            focus_turn=focus_turn,
            carried=carried,
            fresh=fresh,
            question_tokens=q_tokens,
            conv=conv,
            cpt=cpt,
        )
        fits.append(regen_fit)
        if (len(regen_fit.carried), len(regen_fit.fresh)) != (len(fit.carried), len(fit.fresh)):
            delivered = number(regen_fit.carried, regen_fit.fresh)
        _beat(engine, start.trace_id)
        markdown = _conv_generate(
            llm,
            cfg,
            messages_for(regen_fit, delivered, correction),
            stream_cb=None,
            reasoning_cb=None,
        )
        if drop_callouts:
            markdown = _drop_tension_callouts(markdown)
        cc = citation_check(markdown, delivered)
        za = is_zero_assertion_answer(markdown)
        if path == "synthesis":
            page_only = page_only_answer(markdown, delivered).page_only
        attempts = 2
        details.append(
            A._attempt_record(
                2,
                cc,
                tension_coverage_check(markdown, shown_tensions) if path == "synthesis" else None,
                regenerated=False,
                zero_assertion=za,
                page_only=page_only,
            )
        )
    if not cc.ok:
        markdown = strip_and_flag(markdown, cc)
    elif za:
        markdown = flag_zero_assertion(markdown)
    # Farsi DESIGN §2.7 + OI-926 / R-142-114 (code review r1 MAJOR-1): the served SPA path ships the same guarantees
    # as run_ask — ASCII citation markers, and Persian ک / ی in a Persian answer's own prose — before the callouts.
    markdown = fold_citation_digits(markdown)
    fa_passages, fa_titles = fa_fold_inputs(delivered)
    markdown, fa_folded = fold_persian_letters(
        markdown, passages=fa_passages, titles=fa_titles, answer_language=target
    )

    tensions_rendered: list[UUID] = []
    tension_appended = False
    if path == "synthesis":
        tc = tension_coverage_check(markdown, all_tensions)
        missing_ids = set(tc.missing_tension_ids)
        if missing_ids:
            markdown = append_tension_callouts(
                markdown, [t for t in all_tensions if t.tension_id in missing_ids]
            )
            tension_appended = True
        tensions_rendered = [t.tension_id for t in all_tensions]
    elif path == "point" and all_tensions:
        # FR-R5 on the point path exactly as _compose_point: the open user-visible tensions touching the cited
        # chunks' entities are appended mechanically (conv-point is never shown tensions).
        capped = all_tensions[:max_tensions] if max_tensions > 0 else []
        tc = tension_coverage_check(markdown, capped)
        missing_ids = set(tc.missing_tension_ids)
        if missing_ids:
            markdown = append_tension_callouts(
                markdown, [t for t in capped if t.tension_id in missing_ids]
            )
            tension_appended = True
        tensions_rendered = [t.tension_id for t in capped]

    failed = not cc.ok or za
    if failed:
        status = A.STATUS_FLAGGED
    elif tension_appended:
        status = A.STATUS_APPENDED
    elif attempts == 2:
        status = A.STATUS_REPLACED
    else:
        status = A.STATUS_CONFIRMED
    post_check: dict[str, Any]
    if path == "synthesis":
        post_check = {
            "empty_selection": False,
            "synthesis": True,
            "citation_ok": cc.ok,
            "zero_assertion": za,
            "page_only": bool(page_only),
            "unresolved_refs": list(cc.unresolved_refs),
            "uncited_sentences": list(cc.uncited_sentences),
            "dialect_markers": list(cc.dialect_markers),
            "tension_ok": not tension_appended,
            "missing_tension_ids": [
                str(t) for t in tension_coverage_check(markdown, all_tensions).missing_tension_ids
            ],
            "attempts": attempts,
            "attempt_details": details,
        }
    else:
        post_check = {
            "empty_selection": False,
            "ok": cc.ok and not za,
            "zero_assertion": za,
            "unresolved_refs": list(cc.unresolved_refs),
            "uncited_sentences": list(cc.uncited_sentences),
            "dialect_markers": list(cc.dialect_markers),
            "tension_ok": not tension_appended,
            "attempts": attempts,
            "attempt_details": details,
        }
    if path == "reshape":
        post_check["reshape"] = True
    if target == "fa":
        post_check["fa_letter_fold"] = {
            "folded": fa_folded
        }  # OI-926: the composer's slip rate stays visible
    return _Composed(
        markdown=markdown,
        status=status,
        post_check=post_check,
        timings=A._timings(started, first_token),
        tensions_rendered=tensions_rendered,
        delivered=delivered,
        prompt=prompt,
        fits=fits,
    )


def carried_only_check(markdown: str, carried_numbers: Sequence[int]) -> dict[str, Any]:
    """DESIGN §6.7: on a reshape / consolidated turn every cited number must be a CARRIED number. By construction the
    carried set IS the delivered set, so ``citation_check`` already strips anything else; this records the
    assertion on the final answer (``ok`` False would be a defect, never a model fault)."""
    outside = sorted(set(cited_ids(markdown)) - {int(n) for n in carried_numbers})
    return {"ok": not outside, "outside": outside}


# --------------------------------------------------------------------------------------------- the turn


def execute_turn(
    engine: Any,
    cfg: Any,
    llm: Any,
    start: TurnStart,
    *,
    stream_cb: Callable[[str], None] | None = None,
    progress_cb: ProgressCb | None = None,
    reasoning_cb: Callable[[int], None] | None = None,
    interpretation_cb: Callable[[dict], None] | None = None,
    notice_cb: Callable[[dict], None] | None = None,
) -> TurnOutcome:
    """Run the turn :func:`begin_turn` started. ``finished_at`` is written on every exit path: by the persist
    transaction on success, here on any exception (``turn_error`` = the exception's type name); the exception
    then propagates (the API turns it into an ``error`` frame)."""
    conv = conversation_config(cfg)
    watch = _CancelWatch(engine, start.trace_id)
    with _WATCHES_LOCK:
        _WATCHES[start.trace_id] = watch
    # OI-807: the stream and reasoning callbacks are check points inside the one long generating call (throttled);
    # a raise there aborts the httpx stream, so the engine stops decoding for a cancelled turn.
    s_cb = _polled(watch, stream_cb)
    r_cb = _polled(watch, reasoning_cb)
    liveness = store.TurnLiveness(engine, start.trace_id, heartbeat_s=conv.turn_heartbeat_s)
    liveness.start()
    try:
        outcome = _execute(
            engine,
            cfg,
            llm,
            conv,
            start,
            stream_cb=s_cb,
            progress_cb=progress_cb,
            reasoning_cb=r_cb,
            interpretation_cb=interpretation_cb,
            notice_cb=notice_cb,
            watch=watch,
        )
        if outcome.awaiting_choice:
            # OI-807: a cancel that landed during the interpreter wins over the pause — the row stays as the
            # cancelled attempt (kept), never deleted as a pause.
            watch.poll(force=True)
            # R-141-25: a paused turn is not a turn of the thread. Stop beating FIRST (the beat writes the row), then
            # delete the step-0 row: nothing else references it yet (no answer, no numbering, no source row). The
            # pause leaves a server-side record (Fable r1 m2): this log line and one audit row in the delete's
            # transaction — ids and the position only, never the question text.
            liveness.stop(timeout=5.0)
            log.info(
                "turn %s: topic switch paused (conversation %s, turn %d, attempt %d); step-0 row deleted",
                start.trace_id,
                start.conversation_id,
                start.turn_index,
                start.attempt,
            )
            try:
                with engine.begin() as conn:
                    # OI-807 (review m1): a cancel committed after the read above keeps the row (the cancelled
                    # attempt is the debugging record) — the lock raises TurnCancelled and nothing is deleted.
                    store.lock_unfinished_turn(conn, start.trace_id)
                    store.discard_paused_turn(conn, start.trace_id)
                    _audit_pause(conn, start)
            except TurnCancelled:
                raise  # an expected exit, not the "could not be deleted" failure below
            except Exception:
                # Fable r1 m4: the row then stays and the handler below records it as a FAILED turn (an `error`
                # frame, never the choice) — loud, because a paused question was meant to leave no turn.
                log.error(
                    "turn %s: the paused turn could not be deleted; it stays as a FAILED turn of conversation %s",
                    start.trace_id,
                    start.conversation_id,
                    exc_info=True,
                )
                raise
        return outcome
    except BaseException as exc:
        try:
            with engine.begin() as conn:
                store.finish_turn(conn, start.trace_id, error=type(exc).__name__)
        except Exception:  # noqa: BLE001 — the original exception is the one to report
            log.exception(
                "turn %s: could not record finished_at after %s", start.trace_id, type(exc).__name__
            )
        raise
    finally:
        liveness.stop(timeout=5.0)
        with _WATCHES_LOCK:
            _WATCHES.pop(start.trace_id, None)


#: The interpreter's title of a source that is no longer available (R-147-193): its number stays, its words do not.
_SOURCE_GONE = "(source no longer available)"
#: The audit action a topic-switch pause writes (R-141-25, Fable r1 m2): ref = ids and the position, no text.
PAUSE_AUDIT_ACTION = "conversation.topic_switch_paused"


def _audit_pause(conn: Any, start: TurnStart) -> None:
    from km.api.deps import (
        audit,  # lazy, as km.conversation.access does: keeps this module import-light
    )

    actor = (
        start.state.user_id if start.state is not None else _owner_conn(conn, start.conversation_id)
    )
    audit(
        conn,
        actor=actor,
        action=PAUSE_AUDIT_ACTION,
        ref={
            "conversation_id": str(start.conversation_id),
            "trace_id": str(start.trace_id),
            "turn_index": start.turn_index,
            "attempt": start.attempt,
        },
    )


def _owner_conn(conn: Any, conversation_id: UUID) -> str:
    return str(
        conn.execute(
            text("SELECT user_id FROM km.conversations WHERE conversation_id = :c"),
            {"c": conversation_id},
        ).scalar_one()
    )


def _execute(
    engine: Any,
    cfg: Any,
    llm: Any,
    conv: ConversationConfig,
    start: TurnStart,
    *,
    stream_cb: Callable[[str], None] | None,
    progress_cb: ProgressCb | None,
    reasoning_cb: Callable[[int], None] | None,
    interpretation_cb: Callable[[dict], None] | None,
    notice_cb: Callable[[dict], None] | None = None,
    watch: _CancelWatch | None = None,
) -> TurnOutcome:
    from km.conversation.interpret import interpret
    from km.conversation.notice import topic_switch_notice
    from km.retrieval.answer_language import resolve_answer_language_target

    def stage(name: str, extra: Mapping[str, Any] | None = None) -> None:
        # OI-807: every stage change is a stop point (one primary-key read), and re-raises a cancel another thread saw
        if watch is not None:
            watch.poll(force=True)
        if progress_cb is not None:
            progress_cb(name, dict(extra or {}))

    user_id = (
        start.state.user_id if start.state is not None else _owner(engine, start.conversation_id)
    )
    state = start.state
    sources: Mapping[int, store.SourceRow] = state.sources if state is not None else {}
    prior = list(start.prior)
    views = start.views
    warns: list[dict] = []
    record: dict[str, Any] = {
        "action": start.action,
        "attempt": start.attempt,
        "query_language": start.query_language,
        "answer_language_choice": start.answer_language_choice,
    }

    # ---- step 1: interpret (follow-ups only, DESIGN §6.2)
    interp: Interpretation | None = None
    kind: TurnKind
    standalone = start.user_text
    reshape_instruction: str | None = None
    if start.fixed_kind is not None:
        kind = start.fixed_kind
    else:
        stage(STAGE_INTERPRETING)
        _beat(
            engine, start.trace_id
        )  # a stage boundary, before a generating call (DESIGN §6.1 [R2-N2])
        interp = interpret(
            llm,
            cfg,
            user_text=start.user_text,
            turns=views,
            sources={
                n: _title(r.payload) if n in start.usable else _SOURCE_GONE
                for n, r in sources.items()
            },
            query_language=start.query_language,
        )
        kind = interp.kind
        standalone = interp.standalone_query
        reshape_instruction = interp.reshape_instruction
        warns.extend(dict(w) for w in interp.record.get("warnings", ()))
        wire = _interpretation_wire(interp)
        record["interpretation"] = {
            **wire,
            "reshape_instruction": interp.reshape_instruction,
            # R-141-21 (API-CONTRACT 1.4 §8): stored on EVERY follow-up (false when no switch), so a reopened
            # conversation shows the banner; the SSE `interpretation` frame keeps its v1.0 shape.
            "topic_switch": interp.topic_switch,
            "record": dict(interp.record),
        }
        if start.topic_switch_choice is not None:
            record["interpretation"]["topic_switch_choice"] = start.topic_switch_choice
        notice: dict[str, Any] | None = None
        if interp.topic_switch:
            notice = topic_switch_notice(
                resolve_answer_language_target(start.answer_language_choice, start.query_language)
            )
            record["interpretation"]["notice"] = notice
        with engine.begin() as conn:
            _set_turn_kind(conn, start.trace_id, kind)
            store.record_turn_context(
                conn, start.trace_id, {"interpretation": record["interpretation"]}
            )
        if interpretation_cb is not None:
            interpretation_cb(wire)
        if notice is not None and notice_cb is not None:
            notice_cb(dict(notice))
        if interp.topic_switch and start.topic_switch_choice != "continue":
            # R-141-25 (API-CONTRACT 1.5 §9): the user chooses BEFORE anything runs — no retrieval, no compose.
            # execute_turn then deletes the step-0 row. Only the interpreter's pre-retrieval reading pauses; the
            # post-compose document rule stays an informational banner (R-141-29).
            return TurnOutcome(
                conversation_id=start.conversation_id,
                trace_id=start.trace_id,
                turn_index=start.turn_index,
                attempt=start.attempt,
                turn_kind=kind,
                interpretation=interp,
                answer=None,
                warnings=tuple(warns),
                notice=notice,
                awaiting_choice=True,
            )

    last_index = prior[-1].turn_index if prior else None
    focus_turn: int | None = None
    if interp is not None:
        focus_turn = (
            interp.focus_turn
            if interp.focus_turn is not None
            else (last_index if kind in ("drilldown", "reshape") else None)
        )
    by_index = {t.turn_index: t for t in prior}

    # ---- step 2: evidence (DESIGN §6.3)
    asked: list[int] = []
    if kind == "drilldown" and interp is not None:
        asked = list(interp.focus_cites)
        if not asked and focus_turn in by_index:
            asked = list(by_index[focus_turn].cited_numbers)
        asked = asked[: conv.carry_max]
    elif kind == "reshape":
        # DESIGN §6.3 (review F6): the reshaped turn defaults to the last; a focus_turn naming no existing turn falls
        # back to it too, so "as a table" stays a reshape (new_aspect only when the last answer has no sources).
        ref = by_index.get(focus_turn) if focus_turn is not None else None
        if ref is None and prior:
            if focus_turn is not None:
                record["reshape_focus_fallback"] = {
                    "asked": focus_turn,
                    "used": prior[-1].turn_index,
                }
            ref = prior[-1]
            focus_turn = ref.turn_index
        asked = list(ref.cited_numbers) if ref is not None else []
    elif kind == "consolidated":
        union: set[int] = set()
        for t in prior:
            if t.turn_kind != "consolidated":
                union.update(t.cited_numbers)
        asked = sorted(union)
    carried_sources, carried_blocks, missing = (
        read_carried(engine, start.usable, asked) if asked else ([], [], [])
    )
    if missing:
        warns.append(degrade.carried_source_missing_warning(missing))
    if kind == "reshape" and not carried_blocks:
        # Nothing to rework from (the reshaped answer cited nothing that still resolves): a reshape that adds no
        # fact would have no source at all, so the turn searches instead — recorded, and the kind says so.
        record["reshape_without_sources"] = True
        kind = "new_aspect"
        with engine.begin() as conn:
            _set_turn_kind(conn, start.trace_id, kind)
    record["carried"] = {
        "asked": asked,
        "delivered": [b.cite_id for b in carried_blocks],
        "missing": missing,
    }
    _beat(engine, start.trace_id)

    target = resolve_answer_language_target(start.answer_language_choice, start.query_language)
    explicit_target = start.answer_language_choice

    if kind == "consolidated":
        return _consolidate(
            engine,
            cfg,
            llm,
            conv,
            start,
            user_id=user_id,
            prior=prior,
            views=views,
            carried_sources=carried_sources,
            carried_blocks=carried_blocks,
            warns=warns,
            record=record,
            target=target,
            explicit_target=explicit_target,
            stage=stage,
        )

    result = None
    decision = None
    synth = None
    tier3 = None
    tier3_ids: frozenset[UUID] = frozenset()
    fresh_chunks: list[CiteBlock] = []
    if kind != "reshape":
        query = standalone if kind != "initial" else start.user_text
        result, pre = A.point_retrieval(engine, cfg, llm, query, progress_cb=lambda s: stage(s))
        warns.extend(pre)
        decision, router_warn = A._route_decision(engine, cfg, llm, result)
        if router_warn is not None:
            warns.append(router_warn)
        fresh_chunks = A.point_blocks(engine, result)
        synth = A.synthesis_context(engine, cfg, llm, decision, result, fresh_chunks, warns)
        rec = A.trace_record(
            cfg,
            result,
            user_id=user_id,
            decision=decision,
            synth=synth,
            warns=warns,
            explicit_target=explicit_target,
        )
        rec = dataclasses.replace(
            rec, query_language=start.query_language
        )  # §5.2: the user text's language
    else:
        rec = _no_retrieval_trace(
            start, query=standalone, path=PATH_RESHAPE, warns=warns, user_id=user_id
        )
    with engine.begin() as conn:
        update_trace(conn, start.trace_id, rec)
    degrade.record_warnings(warns, user_id=user_id, trace_id=start.trace_id, engine=engine)
    if result is not None:
        _beat(engine, start.trace_id)  # before tier 3's map calls
        tier3, fresh_chunks, tier3_ids = A.tier3_stage(engine, cfg, llm, result, fresh_chunks)
    _beat(engine, start.trace_id)

    post_warns: list[dict] = []
    tier3_warn = degrade.tier3_failure_warning(tier3.record) if tier3 is not None else None
    if tier3_warn is not None:
        post_warns.append(tier3_warn)

    # Fresh blocks as one pages → chunks → claim-rows list (dense ids for now; the numbering fixes them), without
    # any identity already carried (the carried copy keeps its seat — COMPOSE r1 F6).
    pages = [*synth.pages, *synth.scaffold_topic_pages] if synth is not None else []
    rows = list(getattr(synth, "claim_rows", ()) or ()) if synth is not None else []
    carried_ids = {identity_of(b) for b in carried_blocks}
    fresh_dense = [
        b for b in build_blocks_v2(pages, fresh_chunks, rows) if identity_of(b) not in carried_ids
    ]
    path: Literal["point", "synthesis", "reshape"] = (
        "reshape" if kind == "reshape" else ("synthesis" if synth is not None else "point")
    )
    tensions: Sequence[Any] = ()
    if path == "synthesis":
        tensions = tuple(synth.tensions) if synth is not None else ()
    elif path == "point":
        chunk_like = [b for b in (*carried_blocks, *fresh_dense) if b.kind == "chunk"]
        # _point_path_tensions reads only each block's chunk_id (the cited chunks' entities -> open tensions).
        tensions = A._point_path_tensions(engine, cast(Any, [_Cid(b.ref_id) for b in chunk_like]))

    numbering_record: dict[str, Any] = {}
    selected = rec.selected

    def number(kept_carried: list[CiteBlockV2], kept_fresh: list[CiteBlockV2]) -> list[CiteBlockV2]:
        idents = [identity_of(b) for b in (*kept_carried, *kept_fresh)]
        payloads = {identity_of(b): cite_payload(b) for b in (*kept_carried, *kept_fresh)}
        with engine.begin() as conn:
            store.lock_unfinished_turn(conn, start.trace_id)  # OI-807: no numbers after a cancel
            numbers = store.assign_numbers(
                conn, start.conversation_id, start.trace_id, idents, selected, payloads=payloads
            )
        kept = {identity_of(b) for b in kept_fresh}
        numbered_fresh = build_blocks_v2(
            [p for p in pages if SourceIdentity("page", p.page_id, p.rev) in kept],
            [c for c in fresh_chunks if SourceIdentity("chunk", c.chunk_id, None) in kept],
            [r for r in rows if SourceIdentity("claim_row", str(r.span.claim_id), None) in kept],
            numbering=lambda b: numbers[identity_of(b)],
        )
        numbering_record["numbers"] = {
            str(k.kind) + ":" + str(k.ref_id): v for k, v in numbers.items()
        }
        numbering_record["delivered"] = [numbers[i] for i in idents]
        return [*kept_carried, *numbered_fresh]

    composed: _Composed | None = None
    if not carried_blocks and not fresh_dense:
        if path == "synthesis" and tensions:
            # The tension-only synthesis branch of run_ask: no block to ground prose on; the callouts alone.
            markdown = append_tension_callouts("", list(tensions))
            status = A.STATUS_APPENDED
            post_check: dict[str, Any] = {
                "empty_selection": False,
                "synthesis": True,
                "citation_ok": True,
                "zero_assertion": False,
                "page_only": False,
                "unresolved_refs": [],
                "uncited_sentences": [],
                "dialect_markers": [],
                "tension_ok": True,
                "missing_tension_ids": [],
                "attempts": 0,
                "attempt_details": [],
            }
            tensions_rendered = [t.tension_id for t in tensions]
        else:
            lang = A.empty_answer_language(target)
            markdown = A.EMPTY_SELECTION_ANSWER[lang]
            status = A.STATUS_CONFIRMED
            post_check = {"empty_selection": True}
            tensions_rendered = []
        delivered: list[CiteBlockV2] = []
        timings: dict[str, Any] | None = None
        answer_language = (
            A.empty_answer_language(target) if post_check.get("empty_selection") else target
        )
    else:
        if path == "synthesis":
            stage(A.STAGE_COMPOSING)
        composed = _compose_turn(
            engine,
            cfg,
            llm,
            conv
            if path != "reshape"
            else dataclasses.replace(conv, carry_max=max(conv.carry_max, len(carried_blocks))),
            start=start,
            path=path,
            views=views,
            focus_turn=focus_turn,
            carried=carried_blocks,
            fresh=fresh_dense,
            tensions=tensions,
            standalone=standalone if kind != "initial" else None,
            reshape_instruction=reshape_instruction,
            target=target,
            number=number,
            stream_cb=stream_cb,
            stage=lambda s: stage(s),
            reasoning_cb=reasoning_cb,
        )
        markdown, status, post_check = composed.markdown, composed.status, composed.post_check
        tensions_rendered, delivered, timings = (
            composed.tensions_rendered,
            composed.delivered,
            composed.timings,
        )
        answer_language = target
        last_fit = composed.fits[-1]
        if last_fit.history is not None:
            post_warns.extend(dict(w) for w in last_fit.history.warnings)
            record["history"] = {
                "decisions": [dataclasses.asdict(d) for d in last_fit.history.plan.decisions],
                "est_tokens": last_fit.history.plan.est_tokens,
                "record": dict(last_fit.history.record),
            }
        post_warns.extend(dict(w) for w in last_fit.split.warnings)
        record["budget"] = dict(last_fit.split.record)
        if len(composed.fits) > 1:
            record["budget_draft"] = dict(composed.fits[0].split.record)
        if kind == "reshape":
            post_check["carried_only"] = carried_only_check(
                markdown, [b.cite_id for b in carried_blocks]
            )

    carried_numbers = {b.cite_id for b in carried_blocks}
    delivered_fresh = [b for b in delivered if b.cite_id not in carried_numbers]
    record["fresh"] = [b.cite_id for b in delivered_fresh]
    if interp is not None:
        _document_signal(
            engine, start, interp, interp.kind, sources, delivered_fresh, record, notice_cb
        )  # the interpreter's reading: a no-carry reshape rewritten to new_aspect is still no switch (review F2)
    record["delivered"] = [b.cite_id for b in delivered]
    # DESIGN §6.7 (review F3): what the composer actually saw — the budget fit trims carried blocks tail-first, so
    # "delivered" is read AFTER the fit; a carried number the fit dropped is recorded as trimmed.
    carried_delivered = [b.cite_id for b in delivered if b.cite_id in carried_numbers]
    record["carried"]["delivered"] = carried_delivered
    trimmed = [n for n in sorted(carried_numbers) if n not in set(carried_delivered)]
    if trimmed:
        record["carried"]["trimmed"] = trimmed
    if numbering_record:
        record["numbering"] = numbering_record

    used = composed.prompt if composed is not None else None
    if used is not None and not post_check.get("empty_selection"):
        post_check["prompt"] = used.as_stamp()
        composer_version = composer_version_stamp(A.COMPOSER_VERSION, cfg, resolved=used)
        if used.source in (SOURCE_IDENTITY_UNREAD, SOURCE_IDENTITY_AMBIGUOUS):
            post_warns.append(degrade.prompt_identity_warning(used.as_stamp()))
    else:
        composer_version = unresolved_version_stamp(
            A.COMPOSER_V4_VERSION if synth is not None else A.COMPOSER_VERSION, cfg
        )
    if result is not None:
        markdown, answer_language, post_check = A.annotate_answer(
            cfg,
            result,
            delivered_fresh,
            markdown,
            post_check,
            answer_language,
            synth=synth,
            fit=None,
            tier3=tier3,
            tier3_ids=tier3_ids,
            explicit_target=explicit_target,
            target=target,
        )
    elif not post_check.get("empty_selection"):
        answer_language, post_check["answer_language"] = A.delivered_answer_language(
            markdown, start.query_language, target=explicit_target
        )
    return _persist(
        engine,
        start,
        user_id=user_id,
        kind=kind,
        interp=interp,
        markdown=markdown,
        status=status,
        post_check=post_check,
        composer_version=composer_version,
        answer_language=answer_language,
        tensions_rendered=tensions_rendered,
        timings=timings,
        delivered=delivered,
        warns=warns,
        post_warns=post_warns,
        record=record,
    )


@dataclass(frozen=True)
class _Cid:
    """The ``chunk_id`` view of a v2 chunk block that ``ask._point_path_tensions`` reads."""

    chunk_id: UUID


def _owner(engine: Any, conversation_id: UUID) -> str:
    with engine.connect() as conn:
        return str(
            conn.execute(
                text("SELECT user_id FROM km.conversations WHERE conversation_id = :c"),
                {"c": conversation_id},
            ).scalar_one()
        )


#: Where a consolidated turn's full record lives (DESIGN §6.7 Rev 2.4 note; rehearsal F8).
CONSOLIDATION_RECORD_AT = "answers.post_check.consolidation"


def consolidation_pointer(mode: str, sections: int, rec: Mapping[str, Any]) -> dict[str, Any]:
    """The counts-only summary a consolidated turn's ``turn_context`` carries (it has no budget / history keys): the
    path, the section count, the model calls made (outline calls + every section/single attempt) and where the full
    record is. A record without those keys counts 0 calls — never guessed."""
    outline = rec.get("outline")
    outline_calls = len(outline.get("calls") or ()) if isinstance(outline, Mapping) else 0
    piece_calls = sum(
        int(p.get("attempts") or 0) for p in (rec.get("pieces") or ()) if isinstance(p, Mapping)
    )
    return {
        "path": mode,
        "sections": int(sections),
        "calls": outline_calls + piece_calls,
        "record": CONSOLIDATION_RECORD_AT,
    }


def _consolidate(
    engine: Any,
    cfg: Any,
    llm: Any,
    conv: ConversationConfig,
    start: TurnStart,
    *,
    user_id: str,
    prior: Sequence[store.TurnRow],
    views: Sequence[TurnView],
    carried_sources: list[CarriedSource],
    carried_blocks: list[CiteBlockV2],
    warns: list[dict],
    record: dict[str, Any],
    target: str,
    explicit_target: str | None,
    stage: Callable[..., None],
) -> TurnOutcome:
    """A consolidated turn (DESIGN §6.8): no search; the union of the sources the answers cited, re-read, plus the
    answers themselves, through CONSOL's ``run_consolidate``; then today's citation check on THIS turn's delivered
    (= carried) set and the "cited ⊆ carried" record."""
    from km.conversation.consolidate import run_consolidate

    query = start.user_text if start.user_text.strip() else CONSOLIDATE_QUERY
    rec = _no_retrieval_trace(
        start, query=query, path=PATH_CONSOLIDATED, warns=warns, user_id=user_id
    )
    with engine.begin() as conn:
        update_trace(conn, start.trace_id, rec)
    degrade.record_warnings(warns, user_id=user_id, trace_id=start.trace_id, engine=engine)
    answers = [v for v in views if v.kind != "consolidated"]
    ctx = TurnContext(
        conversation_id=start.conversation_id,
        trace_id=start.trace_id,
        turn_index=start.turn_index,
        attempt=start.attempt,
        turn_kind="consolidated",
        user_id=user_id,
        user_text=start.user_text,
        standalone_query=None,
        query_language=start.query_language,
        answer_language=target,
        conv=conv,
        cfg=cfg,
    )
    # the turns whose interpretation read a correction (lane CONSOL C1): TurnView carries no flag, so the prompts'
    # correction="true" mark is only emitted when the indices are passed (run_consolidate's optional keyword)
    corrected = [
        t.turn_index
        for t in prior
        if t.turn_kind != "consolidated" and (t.interpretation or {}).get("correction") is True
    ]
    started = time.perf_counter()
    result = run_consolidate(
        ctx,
        [s for s in carried_sources if s.available],
        answers,
        llm,
        progress_cb=lambda s, extra: stage(s, extra),
        heartbeat=lambda: _beat(engine, start.trace_id),
        corrected_turns=corrected,
    )
    stage(A.STAGE_CHECKING)
    delivered = list(carried_blocks)
    cc = citation_check(result.markdown, delivered)
    za = is_zero_assertion_answer(result.markdown)
    markdown = result.markdown
    if not cc.ok:
        markdown = strip_and_flag(markdown, cc)
    elif za:
        markdown = flag_zero_assertion(markdown)
    # Farsi DESIGN §2.7 + OI-926 / R-142-114 (code review r1 MAJOR-1): the same folds as the turn compose
    markdown = fold_citation_digits(markdown)
    fa_passages, fa_titles = fa_fold_inputs(delivered)
    markdown, fa_folded = fold_persian_letters(
        markdown, passages=fa_passages, titles=fa_titles, answer_language=target
    )
    status = A.STATUS_FLAGGED if (not cc.ok or za) else A.STATUS_CONFIRMED
    rec_c = dict(result.record)
    # consolidate.run_consolidate keeps its attempt history under record["post_check"] (canary review r1 finding 2)
    inner = rec_c.get("post_check")
    inner_pc: Mapping[str, Any] = inner if isinstance(inner, Mapping) else {}
    post_check: dict[str, Any] = {
        "empty_selection": False,
        "consolidated": True,
        "ok": cc.ok and not za,
        "zero_assertion": za,
        "unresolved_refs": list(cc.unresolved_refs),
        "uncited_sentences": list(cc.uncited_sentences),
        "dialect_markers": list(cc.dialect_markers),
        "tension_ok": True,
        "attempts": inner_pc.get("attempts", 1) if inner_pc.get("attempts") in (1, 2) else 1,
        "attempt_details": [
            dict(d) for d in inner_pc.get("attempt_details") or () if isinstance(d, Mapping)
        ],
        "carried_only": carried_only_check(markdown, [b.cite_id for b in carried_blocks]),
        "consolidation": {"mode": result.mode, "sections": result.sections, "record": rec_c},
    }
    if target == "fa":
        post_check["fa_letter_fold"] = {"folded": fa_folded}  # OI-926
    answer_language, post_check["answer_language"] = A.delivered_answer_language(
        markdown, start.query_language, target=explicit_target
    )
    record["delivered"] = [b.cite_id for b in delivered]
    record["fresh"] = []
    record["consolidation"] = consolidation_pointer(result.mode, result.sections, rec_c)
    composer_version = str(
        rec_c.get("composer_version") or unresolved_version_stamp("consolidate-v1", cfg)
    )
    post_warns = [dict(w) for w in result.warnings]
    return _persist(
        engine,
        start,
        user_id=user_id,
        kind="consolidated",
        interp=None,
        markdown=markdown,
        status=status,
        post_check=post_check,
        composer_version=composer_version,
        answer_language=answer_language,
        tensions_rendered=[],
        timings={
            "first_token_ms": None,
            "completion_ms": round((time.perf_counter() - started) * 1000.0, 3),
        },
        delivered=delivered,
        warns=warns,
        post_warns=post_warns,
        record=record,
    )


def _turn_trace_ids(conn: Any, conversation_id: UUID, turn_index: int) -> frozenset[UUID]:
    """Every attempt's trace id of one turn position (the hidden failed attempts included)."""
    return frozenset(
        conn.execute(
            text(
                "SELECT trace_id FROM km.retrieval_traces"
                " WHERE conversation_id = :c AND turn_index = :i"
            ),
            {"c": conversation_id, "i": turn_index},
        ).scalars()
    )


def _persist(
    engine: Any,
    start: TurnStart,
    *,
    user_id: str,
    kind: TurnKind,
    interp: Interpretation | None,
    markdown: str,
    status: str,
    post_check: dict,
    composer_version: str,
    answer_language: str,
    tensions_rendered: list[UUID],
    timings: dict | None,
    delivered: list[CiteBlockV2],
    warns: list[dict],
    post_warns: list[dict],
    record: dict[str, Any],
) -> TurnOutcome:
    """Answer + trace link + turn record + conversation update + ``finished_at`` in ONE transaction (DESIGN §6.7).
    OI-807: refuses (:class:`TurnCancelled`, the transaction rolled back) a turn the user cancelled — checked under
    the trace row's lock, so a cancel and this persist serialise."""
    w = _watch(start.trace_id)
    if w is not None:
        w.check()
    degrade.record_warnings(post_warns, user_id=user_id, trace_id=start.trace_id, engine=engine)
    all_warns = [*warns, *post_warns]
    record["kind"] = kind
    record["warnings"] = [w.get("kind") for w in all_warns]
    citations = [cite_payload(b) for b in delivered]
    with engine.begin() as conn:
        store.lock_unfinished_turn(conn, start.trace_id)
        answer_id = persist_answer(
            conn,
            trace_id=start.trace_id,
            markdown=markdown,
            composer_version=composer_version,
            post_check=post_check,
            answer_language=answer_language,
            tensions_rendered=tensions_rendered,
            answer_timings=timings,
            citations=citations,
        )
        _set_turn_kind(conn, start.trace_id, kind)
        store.record_turn_context(conn, start.trace_id, record)
        # The numbers this turn first delivered (API-CONTRACT §2): the rows first reserved by ANY attempt of this
        # turn_index. A failed attempt keeps the numbers it reserved (next = max+1) but ended in an `error` frame, so
        # its payloads never reached a client: the retry is their first delivery and must announce them (review F1).
        mine = _turn_trace_ids(conn, start.conversation_id, start.turn_index)
        added = [
            {"cite_n": n, **dict(row.payload)}
            for n, row in sorted(store.load_sources(conn, start.conversation_id).items())
            if row.first_trace_id in mine
        ]
        store.touch_conversation(conn, start.conversation_id, kb_marker=store.kb_marker(conn))
        store.finish_turn(conn, start.trace_id, error=None)
    answer = A.AskOutcome(
        trace_id=start.trace_id,
        answer_id=answer_id,
        markdown=markdown,
        status=status,
        post_check=post_check,
        citations=list(delivered),
        query_language=start.query_language,
        composer_version=composer_version,
        tensions_rendered=tensions_rendered,
        warnings=all_warns,
    )
    return TurnOutcome(
        conversation_id=start.conversation_id,
        trace_id=start.trace_id,
        turn_index=start.turn_index,
        attempt=start.attempt,
        turn_kind=kind,
        interpretation=interp,
        answer=answer,
        sources_added=tuple(added),
        warnings=tuple(all_warns),
        notice=(record.get("interpretation") or {}).get("notice"),
    )


def run_turn(
    engine: Any,
    cfg: Any,
    llm: Any,
    *,
    user: Any,
    conversation_id: UUID | None,
    user_text: str,
    action: TurnAction = "ask",
    retry_of: UUID | None = None,
    answer_language_choice: str | None = None,
    topic_switch_choice: str | None = None,
    stream_cb: Callable[[str], None] | None = None,
    trace_cb: Callable[[UUID], None] | None = None,
    progress_cb: ProgressCb | None = None,
    reasoning_cb: Callable[[int], None] | None = None,
    interpretation_cb: Callable[[dict], None] | None = None,
    notice_cb: Callable[[dict], None] | None = None,
) -> TurnOutcome:
    """API-CONTRACT §4: one turn, begin to end. ``trace_cb`` fires once with the trace id right after step 0
    commits (before the interpreter). The API calls :func:`begin_turn` and :func:`execute_turn` separately so step 0's
    refusals become HTTP statuses before the stream opens."""
    start = begin_turn(
        engine,
        cfg,
        user=user,
        conversation_id=conversation_id,
        user_text=user_text,
        action=action,
        retry_of=retry_of,
        answer_language_choice=answer_language_choice,
        topic_switch_choice=topic_switch_choice,
    )
    if trace_cb is not None:
        trace_cb(start.trace_id)
    return execute_turn(
        engine,
        cfg,
        llm,
        start,
        stream_cb=stream_cb,
        progress_cb=progress_cb,
        reasoning_cb=reasoning_cb,
        interpretation_cb=interpretation_cb,
        notice_cb=notice_cb,
    )
