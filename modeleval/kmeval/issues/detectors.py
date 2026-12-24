"""Suite-agnostic detectors (X-THINK, X-LANGGAP, S-FEATURE, G-BUDGET) + stubs for the rest.

Step names are the runner's call classification (plan Rev 2 §2 P1b.1): ``extract``,
``support-judge``, ``adj-*`` (merge / swap / hypernym …), ``keywords``, ``translate``, ``router``,
``map``, and composer steps starting with ``compose`` or ``regen``. If the runner lane names them
differently, only the constants below change.
"""

from __future__ import annotations

from kmeval.issues.engine import (
    DetectorContext,
    Hit,
    call_content,
    call_message,
    call_reasoning_tokens,
    detector,
)
from kmeval.registry import LANGUAGES, SUITES

#: Steps where production states ``enable_thinking: false`` (extract too since OI-798; it sent no key before).
NO_THINK_STEPS = frozenset(
    {
        "extract",
        "extract-repair",
        "extract-relations",
        "relation-check",
        "support-judge",
        "keywords",
        "translate",
        "router",
        "map",
        "title",
    }
)
NO_THINK_PREFIXES = ("adj-",)
#: Composer steps (thinking on, budgeted): G-BUDGET's population.
COMPOSER_PREFIXES = ("compose", "regen")
#: X-LANGGAP: a language's headline below this share of the best language's headline.
LANGGAP_RATIO = 0.6


def expects_no_thinking(step: str) -> bool:
    return step in NO_THINK_STEPS or step.startswith(NO_THINK_PREFIXES)


def _live(ctx: DetectorContext):
    """The context's non-superseded call rows."""
    return [c for c in ctx.calls if not c.get("superseded")]


@detector("X-THINK")
def x_think(ctx: DetectorContext) -> list[Hit]:
    """A call on a no-thinking step that thought: reasoning tokens > 0, a non-empty
    ``reasoning_content`` / ``reasoning``, or ``<think>`` in the content. One hit per ITEM with such a call
    (rates are per scored unit, so a per-call count could exceed 1.0; review finding 14)."""
    items: set[str] = set()
    for c in _live(ctx):
        if not expects_no_thinking(str(c.get("step") or "")):
            continue
        msg = call_message(c)
        reasoning = msg.get("reasoning_content") or msg.get("reasoning")
        if call_reasoning_tokens(c) > 0 or bool(reasoning) or "<think>" in call_content(c):
            items.add(str(c.get("item_id")))
    return [Hit(item_id=i) for i in sorted(items)]


@detector("G-BUDGET")
def g_budget(ctx: DetectorContext) -> list[Hit]:
    """An item with a composer call that ended on ``length``, or returned empty content after reasoning
    (one hit per item, as X-THINK)."""
    items: set[str] = set()
    for c in _live(ctx):
        if not str(c.get("step") or "").startswith(COMPOSER_PREFIXES):
            continue
        empty_after_thinking = not call_content(c).strip() and call_reasoning_tokens(c) > 0
        if c.get("finish_reason") == "length" or empty_after_thinking:
            items.add(str(c.get("item_id")))
    return [Hit(item_id=i) for i in sorted(items)]


@detector("S-FEATURE")
def s_feature(ctx: DetectorContext) -> list[Hit]:
    """A preflight check with status ``fail`` that blocks this suite (or names no suite)."""
    checks = (ctx.preflight or {}).get("checks") or []
    hits: list[Hit] = []
    for ch in checks:
        if not isinstance(ch, dict) or ch.get("status") != "fail":
            continue
        blocks = ch.get("blocks") or []
        if not blocks or ctx.suite in blocks:
            hits.append(Hit())
    return hits


@detector("X-LANGGAP")
def x_langgap(ctx: DetectorContext) -> list[Hit]:
    """A language whose headline is below 0.6 × the best language's (only when the best is > 0)."""
    vals = {lang: ctx.headlines.get(lang) for lang in LANGUAGES}
    present = [v for v in vals.values() if v is not None]
    if len(present) < 2:
        return []
    best = max(present)
    if best <= 0:
        return []
    return [Hit(language=lang) for lang, v in vals.items() if v is not None and v < LANGGAP_RATIO * best]


_IMPLEMENTED_HERE = {"X-THINK", "G-BUDGET", "S-FEATURE", "X-LANGGAP"}


def _stub(ctx: DetectorContext) -> list[Hit]:
    """A suite-specific detector a later lane implements: no hit yet."""
    return []


for _sid in sorted({i.id for s in SUITES.values() for i in s.issues} - _IMPLEMENTED_HERE):
    detector(_sid, implemented=False)(_stub)
