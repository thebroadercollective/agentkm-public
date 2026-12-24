"""Conversational Ask — the shared types (session 141 plan Rev 2.1 §2 P0.4; R-141-1 / R-141-2).

This module is the SEAM the P1/P2 lanes build against (``docs/plans/session-141/conv-ask/API-CONTRACT.md`` §4,
``DESIGN.md`` §5-§7). It holds frozen dataclasses and type aliases ONLY — no behaviour, no I/O, no imports beyond
the standard library — so that every lane can add its own module (``store``, ``interpret``, ``history``,
``consolidate``, ``turn``) without editing a shared file. A change here after P1 starts is a contract revision.

Everything conversational is DARK behind ``[conversation].enabled`` (default false; :mod:`km.conversation.config`).
With the lever off nothing in this package is reached and single-shot ``/ask`` is byte for byte today's.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, NamedTuple
from uuid import UUID

if TYPE_CHECKING:  # annotation-only: keeps this module import-light and free of cycles
    from km.conversation.config import ConversationConfig

__all__ = [
    "CarriedSource",
    "ConsolidationMode",
    "ConsolidationResult",
    "HistoryDecision",
    "HistoryPlan",
    "HistoryTreatment",
    "Interpretation",
    "InterpretationKind",
    "SourceIdentity",
    "SourceKind",
    "TurnAction",
    "TurnContext",
    "TurnKind",
    "TurnOutcome",
    "TurnView",
]

#: ``km.conversation_sources.kind`` (DESIGN §5.3).
SourceKind = Literal["chunk", "page", "claim_row"]

#: ``km.retrieval_traces.turn_kind`` (DESIGN §6.3): ``initial`` is turn 0; ``consolidated`` comes from the
#: Consolidate action; the other three are the interpreter's readings of a follow-up.
TurnKind = Literal["initial", "drilldown", "new_aspect", "reshape", "consolidated"]

#: What the interpreter may answer (DESIGN §6.2) — a subset of :data:`TurnKind`.
InterpretationKind = Literal["drilldown", "new_aspect", "reshape"]

#: ``POST /ask`` ``action`` (API-CONTRACT §2): ``None`` on the wire is ``"ask"``.
TurnAction = Literal["ask", "consolidate"]

#: How one earlier turn entered the composer's ``<conversation>`` block (DESIGN §6.5).
HistoryTreatment = Literal["verbatim", "focus", "question_only", "dropped"]

#: Consolidate's two paths (DESIGN §6.8): one call, or an outline then parallel section calls.
ConsolidationMode = Literal["single", "outline"]


class SourceIdentity(NamedTuple):
    """The identity of one citable source inside a conversation (DESIGN §5.3; API-CONTRACT §4).

    A tuple on purpose (``(kind, ref_id, rev)``): it is the dict key ``store.assign_numbers`` returns numbers under.

    * ``chunk`` — ``ref_id`` = chunk_id, ``rev`` = None. A tier-3 digest of a chunk takes the CHUNK's identity.
    * ``page`` — ``ref_id`` = page_id, ``rev`` = the page revision delivered (a new revision is a new identity).
    * ``claim_row`` — ``ref_id`` = claim_id, ``rev`` = None.

    ``ref_id`` is a :class:`uuid.UUID` for chunk/page (as ``CiteBlockV2.ref_id`` is), never its text form — a str/UUID
    mix would make two equal identities hash apart; for a claim row it is the claim_id TEXT (``km.claims.claim_id`` is a
    span hash, not a uuid; contract v1.1, lane SCHEMA C2).
    """

    kind: SourceKind
    ref_id: UUID | str
    rev: int | None = None


@dataclass(frozen=True)
class TurnView:
    """One VISIBLE turn as the interpreter, the history allocator and Consolidate read it (API-CONTRACT §4).

    ``answer_markdown`` is the delivered markdown (``[n]`` = global numbers) or None when the turn has no answer;
    ``cited_numbers`` the global numbers that answer cites, ascending.
    """

    turn_index: int
    kind: TurnKind
    user_text: str
    standalone_query: str | None
    answer_markdown: str | None
    cited_numbers: tuple[int, ...] = ()
    #: the answer cited a source that is no longer available: it is withheld, the turn is its question (R-147-193)
    source_gone: bool = False


@dataclass(frozen=True)
class Interpretation:
    """The interpreter's reading of a follow-up (DESIGN §6.2; API-CONTRACT §4; SSE ``interpretation``).

    ``focus_cites`` is already ``named_cites ∪ model focus_cites``, validated against the conversation's source table.
    ``degraded`` is True only on the parse/validation fallback (``conversation.interpreter_failed``); a client
    exception propagates and never yields an Interpretation. ``record`` is the persisted
    ``turn_context.interpretation`` detail (prompt stamp, raw-reply hash, dropped numbers, …) — counts and
    coordinates, never corpus text.
    """

    kind: InterpretationKind
    standalone_query: str
    focus_cites: tuple[int, ...]
    focus_turn: int | None
    correction: bool
    reshape_instruction: str | None
    degraded: bool
    record: Mapping[str, Any] = field(default_factory=dict, hash=False)
    #: R-141-21 (API-CONTRACT 1.4 §8): the follow-up is about a subject UNRELATED to the conversation so far (not a
    #: new aspect of the same subject). Only a ``new_aspect`` without ``correction`` can carry True; a missing field,
    #: the fallback and every other kind read False. True makes the turn emit the ``topic_switch`` notice.
    topic_switch: bool = False


@dataclass(frozen=True)
class HistoryDecision:
    """One earlier turn's treatment in the history block, with its estimated token cost (DESIGN §6.5, §10)."""

    turn_index: int
    treatment: HistoryTreatment
    est_tokens: int


@dataclass(frozen=True)
class HistoryPlan:
    """``history.allocate_history``'s result (API-CONTRACT §4): the rendered ``<conversation>`` text, the per-turn
    decisions (recorded on the turn for the Inspector) and the estimated token total of ``rendered``."""

    rendered: str
    decisions: tuple[HistoryDecision, ...]
    est_tokens: int


@dataclass(frozen=True)
class CarriedSource:
    """A source re-read from the store for this turn (DESIGN §6.3) — never text from an earlier prompt.

    ``available`` False = it no longer resolves (``conversation.carried_source_missing``); ``text`` is then None and
    the number carries a "source no longer available" mark. ``payload`` is the stored ``cite_payload`` wire shape.
    """

    cite_n: int
    identity: SourceIdentity
    title: str
    text: str | None
    available: bool
    payload: Mapping[str, Any] = field(default_factory=dict, hash=False)


@dataclass(frozen=True)
class ConsolidationResult:
    """``consolidate.run_consolidate``'s result (DESIGN §6.8; API-CONTRACT §4).

    ``markdown`` cites global numbers; ``sections`` is 1 on the single-call path; ``record`` is the per-turn
    detail the trace keeps (budgets, per-section stamps, trims) — counts and coordinates only.
    """

    markdown: str
    mode: ConsolidationMode
    sections: int
    cited_numbers: tuple[int, ...]
    warnings: tuple[Mapping[str, Any], ...] = ()
    record: Mapping[str, Any] = field(default_factory=dict, hash=False)


@dataclass(frozen=True)
class TurnContext:
    """What one running turn knows about itself, handed to the turn's stages (API-CONTRACT §4).

    ``cfg`` is the process's ``km.common.config.Config`` (prompts, composer budgets); ``conv`` the validated
    ``[conversation]`` section. ``answer_language`` is the resolved target for this turn (None = auto).
    """

    conversation_id: UUID
    trace_id: UUID
    turn_index: int
    attempt: int
    turn_kind: TurnKind
    user_id: str
    user_text: str
    standalone_query: str | None
    query_language: str
    answer_language: str | None
    conv: ConversationConfig
    cfg: Any = field(hash=False, compare=False)


@dataclass(frozen=True)
class TurnOutcome:
    """``turn.run_turn``'s result — what the ``final`` SSE frame needs beyond today's ``AskOutcome`` (API-CONTRACT §2).

    ``answer`` is the turn's ``km.retrieval.ask.AskOutcome`` (typed ``Any`` here so this module stays import-light);
    ``sources_added`` the ``{cite_n, …cite_payload}`` objects first delivered by this turn.
    """

    conversation_id: UUID
    trace_id: UUID
    turn_index: int
    attempt: int
    turn_kind: TurnKind
    interpretation: Interpretation | None
    answer: Any = field(hash=False, compare=False)
    sources_added: tuple[Mapping[str, Any], ...] = ()
    warnings: tuple[Mapping[str, Any], ...] = ()
    #: R-141-21 (API-CONTRACT 1.4 §8): ``{"kind": "topic_switch", "message", "language"}`` when the interpreter read a
    #: topic switch, else None (the ``final`` frame then carries no ``notice`` key).
    notice: Mapping[str, Any] | None = None
    #: R-141-25 (API-CONTRACT 1.5 §9): the interpreter read a topic switch and the request carried no "continue" choice:
    #: the turn stopped before retrieval, ``answer`` is None and the step-0 row is gone (the turn is not of the thread).
    awaiting_choice: bool = False
