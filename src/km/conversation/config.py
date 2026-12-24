"""``[conversation]`` — the conversational-Ask lever and its limits (session 141 plan Rev 2.1 §2 P0.4; DESIGN.md §7.3).

⚠ **km.toml-ONLY.** ``conversation.`` is in ``km.common.config.ADMIN_EDITABLE_EXCLUDE_PREFIXES``: the lever decides
whether ``/ask`` runs today's single-shot path or the conversation pipeline, and the limits shape every follow-up's
context, so an admin PUT must never move them with no commit, no review and no restart. This loader therefore reads
``cfg.toml`` (or a raw toml dict) and never ``effective_config``.

The shipped values are owner-ruled (R-141-4 S2, R-141-5 S3-S8; ``docs/plans/session-141/conv-ask/SLATE.txt``);
``interpreter_max_tokens`` is DESIGN §6.2/§7.3's 512 (not a slate item). The dataclass defaults equal them, so an absent
section is the dark, ruled state. The loader validates at km-api boot (``km.api.app._composer_lever_boot_check``). Tests pin the SHAPE — types,
ranges, refusals — never the values (CLAUDE.md rule 7).

A malformed section REFUSES (:class:`ConversationConfigError`, naming the key): an unknown key or a mistyped value
that silently kept its default is how a "ruled" limit turns out never to have been applied.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any

__all__ = ["ConversationConfig", "ConversationConfigError", "conversation_config"]


class ConversationConfigError(ValueError):
    """A ``[conversation]`` key is unknown, ill-typed or out of range. The message names the key first."""


@dataclass(frozen=True)
class ConversationConfig:
    """The validated ``[conversation]`` section. Defaults = the owner-ruled values (R-141-3..5; lever dark)."""

    #: The lever (R-141-1). False = single-shot ``/ask`` byte for byte; any conversation field on ``POST /ask`` → 422.
    enabled: bool = False
    #: The last N visible turns enter history word for word; older ones as question lines (DESIGN §6.5; slate S4).
    history_verbatim_turns: int = 4
    #: Hard cap on the ``<conversation>`` block, estimated tokens (DESIGN §6.5 / §7.1; slate S3).
    history_max_tokens: int = 24000
    #: At most N carried (re-read) sources on a drill-down (DESIGN §6.3; slate S5).
    carry_max: int = 12
    #: Fresh passages always kept on a drill-down / new aspect under budget pressure (DESIGN §7.1; slate S6).
    fresh_floor: int = 8
    #: Consolidate's outline path: at most N parallel section calls (DESIGN §6.8; slate S7).
    consolidate_max_sections: int = 8
    #: Consolidate's own output budget, thinking + answer (slate S2; ``[composer] reasoning_max_tokens`` unchanged).
    consolidate_reasoning_max_tokens: int = 18432
    #: The liveness thread touches ``heartbeat_at`` every N s while the turn's worker runs (DESIGN Rev 2.3 §6.1; S8).
    turn_heartbeat_s: int = 60
    #: A running turn holds its conversation for N s after its last heartbeat (API-CONTRACT §2 409; slate S8).
    turn_lease_s: int = 300
    #: The interpreter call's output cap, thinking off (DESIGN §6.2 / §7.3; not a slate item).
    interpreter_max_tokens: int = 512


#: key -> (minimum, why). Every non-lever key is an int >= its minimum; there is no maximum in code — a bigger value
#: is an owner ruling, and the budget fit (``composer`` window arithmetic) is what refuses an impossible one.
_INT_MINIMA: dict[str, tuple[int, str]] = {
    "history_verbatim_turns": (0, "0 = every earlier turn as a question line only"),
    "history_max_tokens": (1, "a hard token cap"),
    "carry_max": (0, "0 = a drill-down re-reads nothing"),
    "fresh_floor": (0, "0 = no fresh-passage floor"),
    "consolidate_max_sections": (1, "the outline path writes at least one section"),
    "consolidate_reasoning_max_tokens": (1, "an output budget"),
    "turn_heartbeat_s": (1, "a heartbeat period in seconds"),
    "turn_lease_s": (1, "a lease in seconds"),
    "interpreter_max_tokens": (1, "an output budget"),
}

_KEYS = tuple(f.name for f in fields(ConversationConfig))


def conversation_config(cfg: Any) -> ConversationConfig:
    """The validated ``[conversation]`` section of ``cfg`` (a ``Config`` or a raw toml dict).

    Absent section → every default (the lever OFF). Refuses, naming ``conversation.<key>``: a non-table section, an
    unknown key, a non-bool ``enabled``, a non-int (or bool) limit, a limit below its minimum, or a lease that does not
    exceed the heartbeat period (DESIGN Rev 2.3 §6.1).
    """
    toml = getattr(cfg, "toml", cfg) or {}
    if not isinstance(toml, dict):
        raise ConversationConfigError(f"config is not a toml table: {type(toml).__name__}")
    section = toml.get("conversation", {})
    if not isinstance(section, dict):
        raise ConversationConfigError(
            f"conversation is not a table: {section!r} (config key conversation)"
        )
    unknown = sorted(set(section) - set(_KEYS))
    if unknown:
        raise ConversationConfigError(
            f"conversation.{unknown[0]} is not a [conversation] key (unknown: {unknown}; known: {list(_KEYS)}). "
            "A key nobody reads would look like configuration and do nothing"
        )
    values: dict[str, Any] = {}
    if "enabled" in section:
        enabled = section["enabled"]
        if not isinstance(enabled, bool):
            raise ConversationConfigError(
                f"conversation.enabled is not a boolean: {enabled!r}. Write true or false, never a string or a number"
            )
        values["enabled"] = enabled
    for key, (minimum, why) in _INT_MINIMA.items():
        if key not in section:
            continue
        value = section[key]
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConversationConfigError(f"conversation.{key} is not an integer: {value!r}")
        if value < minimum:
            raise ConversationConfigError(
                f"conversation.{key} = {value} is below its minimum {minimum} ({why})"
            )
        values[key] = value
    conv = ConversationConfig(**values)
    if conv.turn_lease_s <= conv.turn_heartbeat_s:
        raise ConversationConfigError(
            f"conversation.turn_lease_s = {conv.turn_lease_s} must exceed conversation.turn_heartbeat_s = "
            f"{conv.turn_heartbeat_s}: a lease no longer than one heartbeat period would pre-empt a live turn"
        )
    return conv
