"""Per-alias WIRE INVARIANTS asserted on the recorded bodies (plan Rev 2 §3.1, p1-m18).

They replace a "diff against production" check: each names a property production's request builder guarantees
for a step, so a body that violates one means kmeval did not run production's request path (or the classifier
mislabelled it). ``unknown`` steps always fail.

**Reasoning fields (OI-799).** The thinking rules read the switch through the run's reasoning profile table
(``km.common.reasoning``; pass ``table``). Under a canonical profile (every serve today, and ``table=None``)
the switch IS ``chat_template_kwargs.enable_thinking`` and the rules are the pre-OI-799 ones byte for byte.
Under another profile "thinking on / off" means the body carries that profile's ``on`` / ``off`` fields, "no
switch" means it carries neither (nor the canonical key), and the composer budget is the profile's
``budget_field`` (no rule when it names none). Stated limit: a profile whose ``off`` is empty cannot be told
apart from "no switch", so its thinking-off rules report a violation.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kmeval.capture.classify import STEPS

if TYPE_CHECKING:
    from km.common.reasoning import ReasoningTable

#: The pinned figures (R-137-3: km-generate thinking budget 2048 + max_tokens 2048+8192; campaign score_batch
#: 4096).
COMPOSER_THINKING_BUDGET = 2048
COMPOSER_MAX_TOKENS = 10240
ADJUDICATION_MAX_TOKENS = 4096

_COMPOSE = ("compose-point", "compose-synth", "compose-regen")
_EXTRACT = ("extract", "extract-repair", "extract-relations")
_ADJ = ("adj-pass1", "adj-verifier", "adj-hypernym")
#: The small generate-suite calls (keywords / translation / router / tier-3 map / conversation title):
#: production states ``enable_thinking: false`` on each (OI-407; keyword_llm, router._classify,
#: tier3._map_one).
_SMALL = ("keywords", "translate", "router", "map", "title")


@dataclass(frozen=True)
class Violation:
    call_id: Any
    step: str
    alias: str
    rule: str


def _canonical_thinking(body: Mapping[str, Any]) -> Any:
    ctk = body.get("chat_template_kwargs")
    return ctk.get("enable_thinking") if isinstance(ctk, Mapping) else None


def _carries(body: Mapping[str, Any], fields: Mapping[str, Any]) -> bool:
    """True when every field of ``fields`` is in ``body`` (a table field: its keys a subset of the body's
    table)."""
    if not fields:
        return False
    for k, v in fields.items():
        if isinstance(v, Mapping):
            got = body.get(k)
            if not isinstance(got, Mapping) or any(got.get(kk, object()) != vv for kk, vv in v.items()):
                return False
        elif k not in body or body[k] != v:
            return False
    return True


def check_body(
    step: str, alias: str, body: Mapping[str, Any], table: ReasoningTable | None = None
) -> list[str]:
    """The rule names ``body`` breaks (empty = clean). ``table`` = the run's reasoning profile table (None =
    the canonical switch, as every serve has today)."""
    profile = table.profile_for(alias) if table is not None else None

    def _thinking(b: Mapping[str, Any]) -> Any:
        if profile is None or profile.canonical:
            return _canonical_thinking(b)
        on, off = profile.fields(True), profile.fields(False)
        if on != off and _carries(b, on):
            return True
        if _carries(b, off):
            return False
        return None

    budget_field = "thinking_token_budget" if profile is None else profile.budget_field
    bad: list[str] = []
    if step == "unknown" or step not in STEPS:
        return ["step-unknown"]  # the classifier's closed step set (API-CONTRACT "Call steps")
    if step in _COMPOSE:
        if alias != "km-generate":
            bad.append("composer-alias-km-generate")
        if _thinking(body) is not True:
            bad.append("composer-thinking-true")
        if budget_field is not None and body.get(budget_field) != COMPOSER_THINKING_BUDGET:
            bad.append("composer-thinking-budget-2048")
        if body.get("max_tokens") != COMPOSER_MAX_TOKENS:
            bad.append("composer-max-tokens-10240")
        if body.get("temperature") != 0:
            bad.append("composer-temperature-0")  # D1 is a km.toml edit: assert it reached the wire
    elif step in _EXTRACT:
        if not alias.startswith("km-extract-"):
            bad.append("extract-alias")
        if _thinking(body) is not False:  # OI-798: production STATES thinking off (it sent no key before)
            bad.append("extract-thinking-false")
        rf = body.get("response_format")
        js = rf.get("json_schema") if isinstance(rf, Mapping) else None
        if not (
            isinstance(rf, Mapping)
            and rf.get("type") == "json_schema"
            and isinstance(js, Mapping)
            and js.get("strict") is True
        ):
            bad.append("extract-strict-response-format")
        if not body.get("repetition_detection"):
            bad.append("extract-repetition-detection")
    elif step in ("support-judge", "relation-check"):
        if not alias.startswith("km-extract-"):
            bad.append(f"{step}-alias")  # production asks [extraction].endpoint (extract.py)
        if _thinking(body) is not False:
            bad.append(f"{step}-thinking-false")
    elif step in _SMALL:
        if alias != "km-generate":
            bad.append("small-call-alias-km-generate")
        if _thinking(body) is not False:
            bad.append("small-call-thinking-false")
    elif step in _ADJ:
        if alias != "km-adjudication":
            bad.append("adjudication-alias")
        if _thinking(body) is not False:
            bad.append("adjudication-thinking-false")
        if body.get("max_tokens") != ADJUDICATION_MAX_TOKENS:
            bad.append("adjudication-max-tokens-4096")
    elif step == "adj-probe":
        if _thinking(body) is not False:
            bad.append("probe-thinking-false")
    return bad


def check_calls(rows: Iterable[Mapping[str, Any]], table: ReasoningTable | None = None) -> list[Violation]:
    """``rows``: mappings with ``id``, ``step``, ``alias`` and ``request`` (dict or JSON text); ``table`` as
    in :func:`check_body`."""
    import json

    out: list[Violation] = []
    for row in rows:
        r = dict(row)  # sqlite3.Row has no .get
        body = r["request"]
        if isinstance(body, str):
            body = json.loads(body)
        for rule in check_body(str(r["step"]), str(r["alias"]), body, table):
            out.append(Violation(r.get("id"), str(r["step"]), str(r["alias"]), rule))
    return out
