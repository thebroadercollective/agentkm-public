"""The conversation history block and the per-turn budget split (session 141 lane COMPOSE; DESIGN.md §6.5, §7.1).

DARK: nothing outside :mod:`km.conversation` imports this module, and the conversation pipeline runs only with
``[conversation].enabled = true`` — with the lever off single-shot ``/ask`` never reaches it.

Two pure functions (no I/O, no model, no clock):

* :func:`allocate_history` (API-CONTRACT §4) renders the composer's ``<conversation>`` block from the VISIBLE earlier
  turns and returns a :class:`~km.conversation.HistoryPlan`. :func:`allocate_history_detailed` is the same call with
  the trim record and the degradation warnings the turn persists (counts only, never turn text).
* :func:`split_turn_budget` applies DESIGN §7.1's order to one turn's input budget: the reserved floor (question +
  history floor) → carried sources (≤ ``carry_max``) → fresh blocks (``fresh_floor`` guaranteed before carried trims)
  → the rest of history (≤ ``history_max_tokens`` − floor). TURN calls it with token estimates it measured, then
  calls :func:`allocate_history` with the ``history_tokens`` the split granted.

History policy (DESIGN §6.5; ``history_verbatim_turns`` is owner-ruled, R-141-5 S4):

* the last ``history_verbatim_turns`` turns: user text + answer markdown (the code-written coverage line removed,
  ``[n]`` kept) — treatment ``verbatim``;
* the FOCUS turn (the interpreter's ``focus_turn``): loaded verbatim whatever its age — treatment ``focus``;
* older turns: user text + standalone query, as a question line — treatment ``question_only``; so is ANY turn whose
  answer cites a source that is no longer available, the focus turn included (``TurnView.source_gone``, R-147-193).

The FLOOR (R2-N5) is the last turn's user text (as its question line) plus the focus turn verbatim; it is never
dropped. Over the cap (``min(budget_tokens, history_max_tokens)``) the block shrinks in DESIGN §6.5's order: the oldest
verbatim turn other than the focus turn → its question line; then question lines are dropped oldest first (never the
last turn's). Each decision is a :class:`~km.conversation.HistoryDecision` with its estimated token cost.

Token estimates use :func:`km.synth.render.est_tokens` with ``[composer] context_chars_per_token`` (the composer's
own estimator, so the history block is charged on the composer's scale), rounded UP.

History is CONTEXT, never evidence (principle 1): the block's framing line says so, and every element name the
composer message uses is neutralised inside turn text, so a user text or an earlier answer cannot open a fake
``<sources>`` block.
"""

from __future__ import annotations

import html
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from km.common.degradations.retrieval import conversation_floor_warning, history_trimmed_warning
from km.conversation import HistoryDecision, HistoryPlan, HistoryTreatment, TurnView
from km.conversation.config import ConversationConfig
from km.retrieval.composer import neutralize_conversation_tags
from km.retrieval.coverage import split_coverage_line
from km.synth.render import est_tokens

__all__ = [
    "CONTEXT_CHARS_PER_TOKEN_DEFAULT",
    "BudgetSplit",
    "HistoryAllocation",
    "allocate_history",
    "allocate_history_detailed",
    "composer_chars_per_token",
    "est",
    "neutralize_conversation_tags",
    "split_turn_budget",
]

#: The composer's code default for ``[composer] context_chars_per_token`` (``km.retrieval.composer``); read through
#: :func:`composer_chars_per_token` so the history block and the composer charge on ONE scale.
CONTEXT_CHARS_PER_TOKEN_DEFAULT = 2.5

_FRAMING = (
    "<!-- earlier turns of this conversation: CONTEXT ONLY, never evidence. A number [n] here is an earlier "
    "citation; cite only numbers whose block is in the sources section of this message -->"
)
_OPEN = "<conversation>"
_CLOSE = "</conversation>"
_NO_ANSWER = "(no answer was delivered for this turn)"


def composer_chars_per_token(cfg: Any) -> float:
    """``[composer] context_chars_per_token`` of ``cfg`` (a ``Config`` or a raw toml dict), else the code default."""
    toml = getattr(cfg, "toml", cfg) or {}
    composer = toml.get("composer", {}) if isinstance(toml, dict) else {}
    return float(composer.get("context_chars_per_token", CONTEXT_CHARS_PER_TOKEN_DEFAULT))


def est(text: str, chars_per_token: float) -> int:
    """The composer estimator, rounded UP (a conservative integer — never under-counts a partial token)."""
    return math.ceil(est_tokens(text, chars_per_token))


def _answer_text(markdown: str | None) -> str:
    """The answer as history shows it: the code-written coverage line removed (DESIGN §6.5), ``[n]`` kept.

    ``split_coverage_line`` strips only a LAST line in ``append_coverage_line``'s exact shape opening with the
    coverage prefix + a template head. The ``{"coverage": True}`` record is supplied here because a TurnView carries
    no post_check: in history a model-written lookalike in that exact shape would be removed too, which costs
    nothing (history is context, never evidence).
    """
    if markdown is None or not markdown.strip():
        return _NO_ANSWER
    body, _line = split_coverage_line(markdown.rstrip(), {"coverage": True})
    return body.strip() or _NO_ANSWER


def _attrs(turn: TurnView, shown: str) -> str:
    """The ``<turn>`` attributes. ``kind`` is a DB enum today, but a ``str`` at runtime: it is escaped (as the
    composer's ``_attr`` does) so no value can close the attribute and inject another."""
    kind = html.escape(str(turn.kind), quote=True)
    shown = html.escape(shown, quote=True)
    return f'turn="{turn.turn_index + 1}" kind="{kind}" shown="{shown}"'


def _question_line(turn: TurnView) -> str:
    lines = [
        f"<turn {_attrs(turn, 'question')}>",
        f"User: {neutralize_conversation_tags(turn.user_text)}",
    ]
    sq = turn.standalone_query
    if sq and sq.strip() and sq.strip() != turn.user_text.strip():
        lines.append(f"Searched for: {neutralize_conversation_tags(sq)}")
    lines.append("</turn>")
    return "\n".join(lines)


def _verbatim(turn: TurnView, shown: str) -> str:
    return "\n".join(
        (
            f"<turn {_attrs(turn, shown)}>",
            f"User: {neutralize_conversation_tags(turn.user_text)}",
            "Answer:",
            neutralize_conversation_tags(_answer_text(turn.answer_markdown)),
            "</turn>",
        )
    )


def _segment(turn: TurnView, treatment: HistoryTreatment) -> str:
    if treatment == "dropped":
        return ""
    if treatment == "question_only":
        return _question_line(turn)
    return _verbatim(turn, treatment)


def _render(segments: Sequence[str]) -> str:
    kept = [s for s in segments if s]
    if not kept:
        return ""
    return "\n".join((_OPEN, _FRAMING, *kept, _CLOSE))


def _rendered_len(seg_lens: Sequence[int]) -> int:
    """``len(_render(segments))`` computed from the segment lengths (pinned equal by test)."""
    kept = [n for n in seg_lens if n]
    if not kept:
        return 0
    parts = [len(_OPEN), len(_FRAMING), *kept, len(_CLOSE)]
    return sum(parts) + len(parts) - 1


@dataclass(frozen=True)
class HistoryAllocation:
    """:func:`allocate_history_detailed`'s result: the contract :class:`HistoryPlan` plus what the turn records.

    ``floor_tokens`` — the floor alone (last turn's question line + the focus turn verbatim); ``full_tokens`` — the
    untrimmed block (verbatim window + focus + question lines), before any cap; ``cap_tokens`` —
    ``min(budget_tokens, history_max_tokens)``. ``floor_exceeded`` — the floor alone is over the cap (it is rendered
    anyway: it is never dropped). ``record`` holds counts and turn indexes only; ``warnings`` the
    ``history_trimmed`` / ``floor_exceeded`` wire dicts (the scaffold's builders).
    """

    plan: HistoryPlan
    floor_tokens: int
    full_tokens: int
    cap_tokens: int
    floor_exceeded: bool
    record: Mapping[str, Any] = field(default_factory=dict, hash=False)
    warnings: tuple[Mapping[str, Any], ...] = ()

    @property
    def trimmed(self) -> bool:
        return bool(self.record.get("question_only") or self.record.get("dropped"))


def allocate_history(
    turns: Sequence[TurnView],
    *,
    focus_turn: int | None,
    budget_tokens: int,
    cfg: ConversationConfig,
    chars_per_token: float = CONTEXT_CHARS_PER_TOKEN_DEFAULT,
) -> HistoryPlan:
    """The ``<conversation>`` block for this turn (API-CONTRACT §4). See :func:`allocate_history_detailed`."""
    return allocate_history_detailed(
        turns,
        focus_turn=focus_turn,
        budget_tokens=budget_tokens,
        cfg=cfg,
        chars_per_token=chars_per_token,
    ).plan


def allocate_history_detailed(
    turns: Sequence[TurnView],
    *,
    focus_turn: int | None,
    budget_tokens: int,
    cfg: ConversationConfig,
    chars_per_token: float = CONTEXT_CHARS_PER_TOKEN_DEFAULT,
) -> HistoryAllocation:
    """Render the VISIBLE earlier turns (any order; sorted by ``turn_index``) under ``min(budget_tokens,
    cfg.history_max_tokens)`` estimated tokens, in DESIGN §6.5's shrink order.

    ``focus_turn`` names a turn by ``turn_index``; one that is not among ``turns`` is ignored (recorded as
    ``focus_turn_unknown``). ``turns`` empty (a first question) → an empty block, no decisions.
    """
    if chars_per_token <= 0:
        raise ValueError(f"chars_per_token must be > 0, got {chars_per_token!r}")
    ordered = sorted(turns, key=lambda t: t.turn_index)
    if len({t.turn_index for t in ordered}) != len(ordered):
        raise ValueError(
            "allocate_history: two turns share a turn_index (pass the VISIBLE attempt of each turn)"
        )
    cap = max(0, min(int(budget_tokens), cfg.history_max_tokens))
    if not ordered:
        plan = HistoryPlan(rendered="", decisions=(), est_tokens=0)
        record = {
            "turns": 0,
            "cap": cap,
            "est_tokens_before": 0,
            "est_tokens_after": 0,
            "floor_tokens": 0,
        }
        return HistoryAllocation(plan, 0, 0, cap, False, record)

    indexes = {t.turn_index for t in ordered}
    focus_unknown = focus_turn is not None and focus_turn not in indexes
    focus = focus_turn if focus_turn in indexes else None
    last = ordered[-1].turn_index
    window = (
        {t.turn_index for t in ordered[max(0, len(ordered) - cfg.history_verbatim_turns) :]}
        if cfg.history_verbatim_turns
        else set()
    )

    treatment: dict[int, HistoryTreatment] = {}
    for t in ordered:
        if t.source_gone:
            treatment[t.turn_index] = "question_only"
        elif t.turn_index == focus:
            treatment[t.turn_index] = "focus"
        elif t.turn_index in window:
            treatment[t.turn_index] = "verbatim"
        else:
            treatment[t.turn_index] = "question_only"
    natural = dict(treatment)
    by_index = {t.turn_index: t for t in ordered}
    seg_cache: dict[tuple[int, str], str] = {}

    def seg(i: int, tr: HistoryTreatment) -> str:
        key = (i, tr)
        if key not in seg_cache:
            seg_cache[key] = _segment(by_index[i], tr)
        return seg_cache[key]

    def total_tokens() -> int:
        n = _rendered_len([len(seg(t.turn_index, treatment[t.turn_index])) for t in ordered])
        return math.ceil(n / chars_per_token)

    full = total_tokens()
    floor_tr: dict[int, HistoryTreatment] = {
        i: (treatment[i] if i == focus else ("question_only" if i == last else "dropped"))
        for i in indexes
    }
    floor_tokens = math.ceil(
        _rendered_len([len(seg(t.turn_index, floor_tr[t.turn_index])) for t in ordered])
        / chars_per_token
    )

    demoted: list[int] = []
    dropped: list[int] = []
    # §6.5 step 1: the oldest verbatim turn (never the focus turn) → its question line, one at a time.
    for t in ordered:
        if total_tokens() <= cap:
            break
        if treatment[t.turn_index] == "verbatim":
            treatment[t.turn_index] = "question_only"
            demoted.append(t.turn_index)
    # §6.5 step 2: question lines dropped oldest first — never the last turn's (its user text is the floor).
    for t in ordered:
        if total_tokens() <= cap:
            break
        if treatment[t.turn_index] == "question_only" and t.turn_index != last:
            treatment[t.turn_index] = "dropped"
            dropped.append(t.turn_index)

    segments = [seg(t.turn_index, treatment[t.turn_index]) for t in ordered]
    rendered = _render(segments)
    after = est(rendered, chars_per_token)
    decisions = tuple(
        HistoryDecision(
            turn_index=t.turn_index,
            treatment=treatment[t.turn_index],
            est_tokens=est(segments[k], chars_per_token) if segments[k] else 0,
        )
        for k, t in enumerate(ordered)
    )
    floor_exceeded = after > cap
    # Final-state counts (what the warning reports): a verbatim turn that was demoted and THEN dropped counts once,
    # as dropped. ``demoted_turns`` / ``dropped_turns`` keep the action log in order.
    n_question_only = sum(
        1 for i, tr in treatment.items() if tr == "question_only" and natural[i] != "question_only"
    )
    n_dropped = sum(1 for tr in treatment.values() if tr == "dropped")
    record: dict[str, Any] = {
        "turns": len(ordered),
        "cap": cap,
        "budget_tokens": int(budget_tokens),
        "history_max_tokens": cfg.history_max_tokens,
        "history_verbatim_turns": cfg.history_verbatim_turns,
        "focus_turn": focus,
        "focus_turn_unknown": focus_unknown,
        "est_tokens_before": full,
        "est_tokens_after": after,
        "floor_tokens": floor_tokens,
        "question_only": n_question_only,
        "dropped": n_dropped,
        "demoted_turns": demoted,
        "dropped_turns": dropped,
        "natural_question_only": sum(1 for v in natural.values() if v == "question_only"),
        "floor_exceeded": floor_exceeded,
    }
    warnings: list[Mapping[str, Any]] = []
    if demoted or dropped:
        warnings.append(
            history_trimmed_warning(
                {
                    "question_only": n_question_only,
                    "dropped": n_dropped,
                    "est_tokens_before": full,
                    "est_tokens_after": after,
                    "cap": cap,
                }
            )
        )
    if floor_exceeded:
        warnings.append(
            conversation_floor_warning(
                {
                    "where": "history",
                    "budget_tokens": cap,
                    "floor_tokens": floor_tokens,
                    "est_tokens": after,
                }
            )
        )
    return HistoryAllocation(
        plan=HistoryPlan(rendered=rendered, decisions=decisions, est_tokens=after),
        floor_tokens=floor_tokens,
        full_tokens=full,
        cap_tokens=cap,
        floor_exceeded=floor_exceeded,
        record=record,
        warnings=tuple(warnings),
    )


# --------------------------------------------------------------------------- the per-turn budget split (§7.1)


@dataclass(frozen=True)
class BudgetSplit:
    """:func:`split_turn_budget`'s result. Counts are PREFIX lengths of the ranked inputs (tail-first trims).

    ``history_tokens`` is the budget to hand :func:`allocate_history` (the floor plus the rest the split granted).
    ``floor_exceeded`` — the irreducible floor (question, history floor and the fresh floor) did not fit even after
    history shrank to its floor and carried blocks were trimmed; the split then trimmed fresh below ``fresh_floor``
    (never below one evidence block) and the composer is sent the remainder anyway, as today's fit does.
    """

    input_budget: int
    reserved_tokens: int
    carried_kept: int
    fresh_kept: int
    history_tokens: int
    est_tokens: int
    floor_exceeded: bool
    record: Mapping[str, Any] = field(default_factory=dict, hash=False)
    warnings: tuple[Mapping[str, Any], ...] = ()


def split_turn_budget(
    *,
    input_budget: int,
    question_tokens: int,
    history_floor_tokens: int,
    history_full_tokens: int,
    carried_tokens: Sequence[int],
    fresh_tokens: Sequence[int],
    cfg: ConversationConfig,
) -> BudgetSplit:
    """DESIGN §7.1 over one turn's ``input_budget`` (= window − margin − output − est(system prompt), computed by the
    caller as the composer does). All arguments are estimated tokens; ``carried_tokens`` / ``fresh_tokens`` are per
    block in rank order (carried in the conversation's carry order, fresh in rerank order).

    To keep the rendered message inside ``input_budget`` the caller charges ``question_tokens`` =
    ``km.retrieval.composer.conversation_fixed_tokens(...)`` (question + section scaffolding + language line), each
    block as ``conversation_block_tokens(block)``, and the history floor / full sizes from
    :func:`allocate_history_detailed` plus 1 for the history block's joining blank line (the lane's shape tests
    pin that this sum bounds the rendered message).

    Order of admission: (1) reserved = question + history floor; (2) carried, at most ``carry_max``; (3) fresh;
    (4) the rest of history up to ``history_max_tokens`` − floor. Over budget the split gives back in DESIGN §7.1's
    order: history to its floor → fresh tail-first to ``fresh_floor`` → carried tail-first → ``floor_exceeded``
    (then fresh below its floor, keeping at least one evidence block). Every trim is in ``record``.
    """
    for name, v in (
        ("question_tokens", question_tokens),
        ("history_floor_tokens", history_floor_tokens),
        ("history_full_tokens", history_full_tokens),
    ):
        if v < 0:
            raise ValueError(f"split_turn_budget: {name} must be >= 0, got {v}")
    if any(t < 0 for t in (*carried_tokens, *fresh_tokens)):
        raise ValueError("split_turn_budget: a block estimate is negative")
    budget = int(input_budget)
    carried = list(carried_tokens[: cfg.carry_max])
    over_carry_max = len(carried_tokens) - len(carried)
    fresh = list(fresh_tokens)
    reserved = question_tokens + history_floor_tokens
    rest_want = max(0, min(history_full_tokens, cfg.history_max_tokens) - history_floor_tokens)

    def total(rest: int) -> int:
        return reserved + sum(carried) + sum(fresh) + rest

    rest = rest_want
    if total(rest) > budget:  # step 1: history shrinks to its floor
        rest = max(0, budget - total(0))
    fresh_trimmed = 0
    while (
        total(rest) > budget and len(fresh) > cfg.fresh_floor
    ):  # step 2: fresh tail-first to the floor
        fresh.pop()
        fresh_trimmed += 1
    carried_trimmed = 0
    min_carried = (
        0 if fresh else 1
    )  # with no fresh evidence the first carried block is the irreducible one
    while total(rest) > budget and len(carried) > min_carried:  # step 3: carried tail-first
        carried.pop()
        carried_trimmed += 1
    floor_exceeded = total(rest) > budget
    below_floor = 0
    if (
        floor_exceeded
    ):  # the composer's floor_exceeded case: below the fresh floor, never below one block
        while total(rest) > budget and len(fresh) > 1:
            fresh.pop()
            below_floor += 1
    # The rest of history is admitted LAST (§7.1 step 4): whatever slack the block trims left goes back to it.
    rest = max(0, min(rest_want, budget - total(0)))
    used = total(rest)
    record: dict[str, Any] = {
        "input_budget": budget,
        "question_tokens": question_tokens,
        "history_floor_tokens": history_floor_tokens,
        "history_rest_wanted": rest_want,
        "history_rest_granted": rest,
        "carried_offered": len(carried_tokens),
        "carried_over_carry_max": over_carry_max,
        "carried_kept": len(carried),
        "carried_trimmed": carried_trimmed,
        "fresh_offered": len(fresh_tokens),
        "fresh_kept": len(fresh),
        "fresh_trimmed": fresh_trimmed + below_floor,
        "fresh_below_floor": below_floor,
        "carried_est": sum(carried),
        "fresh_est": sum(fresh),
        "est_tokens": used,
        "floor_exceeded": floor_exceeded,
    }
    warnings: tuple[Mapping[str, Any], ...] = ()
    if floor_exceeded:
        warnings = (
            conversation_floor_warning(
                {
                    "where": "turn",
                    "budget_tokens": budget,
                    "reserved_tokens": reserved,
                    "est_tokens": used,
                    "kept_carried": len(carried),
                    "kept_fresh": len(fresh),
                }
            ),
        )
    return BudgetSplit(
        input_budget=budget,
        reserved_tokens=reserved,
        carried_kept=len(carried),
        fresh_kept=len(fresh),
        history_tokens=history_floor_tokens + rest,
        est_tokens=used,
        floor_exceeded=floor_exceeded,
        record=record,
        warnings=warnings,
    )
