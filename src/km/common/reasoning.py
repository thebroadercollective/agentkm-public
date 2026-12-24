"""The ONE place that says, per model name, how a request turns the serve's reasoning off and on (OI-799).

Owner R-142-144 (card C02-17): "the one-place reasoning profile per model name", built as a no-behaviour-change refactor
(byte-identical requests, pinned by ``tests/unit/common/test_reasoning_wire_sites.py``).

**How it works.** A call site states its INTENT with :func:`km.common.llm.thinking_kwargs` (``True`` / ``False``), as
PLANE.16 and the census in ``tests/unit/test_thinking_default_pin.py`` require. That fragment is the canonical intent
``{"chat_template_kwargs": {"enable_thinking": <bool>}}``. The model client's two chat transports
(``LLMClient._chat`` / ``LLMClient._stream_chat``) are the only places that know both the request's model and the
client's configuration, and they hand the assembled body to :func:`render`, which

* looks the model up in the profile table (:func:`profile_for`) — an unnamed model gets :data:`DEFAULT_PROFILE`;
* when the body carries the canonical intent and the model's profile is not the canonical one, REPLACES the intent with
  that profile's ``off`` / ``on`` fields (a model whose serve reads another key, a ``reasoning_effort``, or nothing at
  all);
* fills the profile's per-model budget field (``thinking_token_budget`` for km-generate, R-137-3) unless the caller set
  it;
* NEVER adds a reasoning field to a body that stated no intent: the recorded ``unflagged`` / ``extract-serve`` / OCR
  sites stay absent, exactly as before.

So a model change is a one-place reasoning change: give the new model name a profile here (code default) or in km.toml
``[llm.reasoning]`` (read once per client, km.toml-only, absent = the code default; :func:`load_reasoning_table`).

**The code default is today's wire, byte for byte.** Every model renders the Qwen chat-template switch the call sites
always sent; km-generate additionally carries the R-137-3 budget field, exactly where ``_apply_km_generate_budget``
put it (last, caller wins). ``tests/unit/common/test_reasoning_profile.py`` pins the table and the two-profile case.

**Out of scope here, stated:** raw-transport instruments that build their own ``httpx`` payload
(``eval/tools/surge/grade_local.py`` and the census docstring's list) do not pass through the client and so not
through this table. kmeval (``modeleval/``) reads this same table through ``kmeval.reasoning``: its preflight
renders every thinking switch it sends from it, and a run records (and refuses without) the profile per alias.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

#: The canonical intent key pair :func:`km.common.llm.thinking_kwargs` writes.
INTENT_TABLE = "chat_template_kwargs"
INTENT_KEY = "enable_thinking"


def intent_fragment(enabled: bool) -> dict[str, Any]:
    """The canonical intent fragment (a fresh dict every call; merged into ``extra_body`` by call sites)."""
    return {INTENT_TABLE: {INTENT_KEY: bool(enabled)}}


@dataclass(frozen=True)
class ReasoningProfile:
    """How one serve family is told to reason or not.

    ``off`` / ``on`` are the TOP-LEVEL request fields sent for each intent (merged one level deep into an existing
    table of the same name). ``can_disable`` says whether the serve can turn reasoning off at all (informational: a
    preflight reads it; rendering sends ``off`` either way). ``budget_field`` names a top-level field filled from the
    client's thinking budget (R-137-3) when the caller did not set it; ``None`` = no budget field.
    """

    name: str
    off: Mapping[str, Any]
    on: Mapping[str, Any]
    can_disable: bool = True
    budget_field: str | None = None

    def fields(self, enabled: bool) -> dict[str, Any]:
        return copy.deepcopy(dict(self.on if enabled else self.off))

    @property
    def canonical(self) -> bool:
        """True when the profile's wire fields ARE the canonical intent (render leaves the intent as stated)."""
        return dict(self.off) == intent_fragment(False) and dict(self.on) == intent_fragment(True)


#: The Qwen3 chat-template switch every current serve reads (vLLM ``--reasoning-parser qwen3``; OI-407 probe
#: ``eval/reports/session-86/e6-w2/default-thinking-probe.json``).
QWEN_CHAT_TEMPLATE = ReasoningProfile(
    name="qwen-chat-template", off=intent_fragment(False), on=intent_fragment(True)
)
#: The same switch plus vLLM's ``thinking_token_budget`` (owner R-137-3, OI-752: km-generate only).
QWEN_CHAT_TEMPLATE_BUDGETED = ReasoningProfile(
    name="qwen-chat-template-budgeted",
    off=intent_fragment(False),
    on=intent_fragment(True),
    budget_field="thinking_token_budget",
)

#: Built-in profiles by name.
BUILTIN_PROFILES: dict[str, ReasoningProfile] = {
    p.name: p for p in (QWEN_CHAT_TEMPLATE, QWEN_CHAT_TEMPLATE_BUDGETED)
}

#: THE TABLE: model name (a gateway alias) -> profile name. A model not listed gets :data:`DEFAULT_PROFILE`.
BUILTIN_MODEL_PROFILES: dict[str, str] = {
    "km-generate": QWEN_CHAT_TEMPLATE_BUDGETED.name,
}

DEFAULT_PROFILE = QWEN_CHAT_TEMPLATE.name


@dataclass(frozen=True)
class ReasoningTable:
    """The resolved table one client uses (built-ins, overlaid by km.toml ``[llm.reasoning]`` when present)."""

    profiles: Mapping[str, ReasoningProfile] = field(default_factory=lambda: dict(BUILTIN_PROFILES))
    models: Mapping[str, str] = field(default_factory=lambda: dict(BUILTIN_MODEL_PROFILES))
    default: str = DEFAULT_PROFILE

    def profile_for(self, model: str) -> ReasoningProfile:
        return self.profiles[self.models.get(model, self.default)]


#: The code-default table (no km.toml override).
BUILTIN_TABLE = ReasoningTable()


def profile_for(model: str, table: ReasoningTable = BUILTIN_TABLE) -> ReasoningProfile:
    """The reasoning profile ``model`` gets under ``table`` (an unnamed model gets the table's default)."""
    return table.profile_for(model)


def load_reasoning_table(toml: Mapping[str, Any] | None) -> ReasoningTable:
    """``[llm.reasoning]`` over the built-ins (km.toml-only; absent = :data:`BUILTIN_TABLE`). Raises ``ValueError``
    at client build on a malformed table, loudly, like the other ``[llm.*]`` readers.

    Shape::

        [llm.reasoning]
        default = "qwen-chat-template"             # optional; the profile an unnamed model gets
        [llm.reasoning.models]
        "km-generate" = "qwen-chat-template-budgeted"
        [llm.reasoning.profiles.<name>]            # optional; adds or replaces a profile
        off = { chat_template_kwargs = { enable_thinking = false } }
        on = { chat_template_kwargs = { enable_thinking = true } }
        can_disable = true
        budget_field = "thinking_token_budget"     # optional
    """
    section = ((toml or {}).get("llm") or {}).get("reasoning")
    if section is None:
        return BUILTIN_TABLE
    if not isinstance(section, Mapping):
        raise ValueError(f"[llm.reasoning] must be a table, got {section!r}")
    unknown = set(section) - {"default", "models", "profiles"}
    if unknown:
        raise ValueError(f"[llm.reasoning]: unknown keys {sorted(unknown)}")
    profiles = dict(BUILTIN_PROFILES)
    for name, raw in (section.get("profiles") or {}).items():
        if (
            not isinstance(raw, Mapping)
            or not isinstance(raw.get("off"), Mapping)
            or not isinstance(raw.get("on"), Mapping)
        ):
            raise ValueError(f"[llm.reasoning.profiles.{name}] needs 'off' and 'on' tables")
        extra = set(raw) - {"off", "on", "can_disable", "budget_field"}
        if extra:
            raise ValueError(f"[llm.reasoning.profiles.{name}]: unknown keys {sorted(extra)}")
        can_disable = raw.get("can_disable", True)
        budget_field = raw.get("budget_field")
        if not isinstance(can_disable, bool) or (
            budget_field is not None and not isinstance(budget_field, str)
        ):
            raise ValueError(
                f"[llm.reasoning.profiles.{name}]: can_disable is a bool, budget_field a string"
            )
        profiles[name] = ReasoningProfile(
            name=name,
            off=copy.deepcopy(dict(raw["off"])),
            on=copy.deepcopy(dict(raw["on"])),
            can_disable=can_disable,
            budget_field=budget_field,
        )
    models = dict(BUILTIN_MODEL_PROFILES)
    raw_models = section.get("models") or {}
    if not isinstance(raw_models, Mapping):
        raise ValueError("[llm.reasoning.models] must be a table of model name -> profile name")
    models.update(raw_models)
    default = section.get("default", DEFAULT_PROFILE)
    for who, name in [*models.items(), ("default", default)]:
        if not isinstance(name, str) or name not in profiles:
            raise ValueError(f"[llm.reasoning]: {who!r} names an unknown profile {name!r}")
    return ReasoningTable(profiles=profiles, models=models, default=default)


def stated_intent(body: Mapping[str, Any]) -> bool | None:
    """The canonical intent the body states (``True`` / ``False``), or ``None`` when it states none."""
    table = body.get(INTENT_TABLE)
    if isinstance(table, Mapping) and isinstance(table.get(INTENT_KEY), bool):
        return bool(table[INTENT_KEY])
    return None


def render(
    body: dict[str, Any], model: str, *, budget: int | None, table: ReasoningTable = BUILTIN_TABLE
) -> None:
    """Turn the body's stated reasoning INTENT into the wire fields ``model``'s profile names, in place.

    Under a canonical profile the intent is already the wire form and the body is left exactly as built (byte-identical
    to the pre-OI-799 client). Under another profile the canonical key is removed (and its table, if that empties it)
    and the profile's fields are merged in. A body stating no intent gets no reasoning field. Then the profile's
    ``budget_field`` is filled from ``budget`` unless the caller set it (R-137-3; last key, as before).
    """
    profile = table.profile_for(model)
    intent = stated_intent(body)
    if intent is not None and not profile.canonical:
        tmpl = dict(body[INTENT_TABLE])
        del tmpl[INTENT_KEY]
        if tmpl:
            body[INTENT_TABLE] = tmpl
        else:
            del body[INTENT_TABLE]
        for key, value in profile.fields(intent).items():
            if isinstance(value, Mapping) and isinstance(body.get(key), Mapping):
                body[key] = {**body[key], **value}
            else:
                body[key] = value
    if budget is not None and profile.budget_field and profile.budget_field not in body:
        body[profile.budget_field] = budget
