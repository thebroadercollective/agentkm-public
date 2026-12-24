"""The fan-out driver of the OI-793 reading, with its stop rule.

**Width.** A unit is one pack item in one replicate: one production batch per pass, so one extract call in flight at
a time (plus that pass's support-judge calls). Units run on ``km.common.fanout.run_fanout`` at the width
``km.claims.adjudication.campaign.resolve_width`` returns for ``[extraction].endpoints`` — the SUM of the dispatcher's
own per-engine caps, read from the configuration the dispatcher reads. An operator width may LOWER it and is refused
above it. The engines are reached only through the gateway client the caller supplies (``km.common.llm.LLMClient``
in a live run), so every request self-admits at the dispatcher. Outside the ingestion phase the extract aliases are
not in the served set and the width cannot be resolved: the run is refused before any call.

**Stop rule** (registered on the test card; each line is a void — the verdict is NO READING, never a low recall):

1. *Identity at start.* Every extract alias must report exactly the expected weights root before any model call.
2. *Canary.* ONE unit runs alone first — the item with the most gold facts. The gate reads CONTENT, not parse: the
   unit must finish without an error, hold at least one valid pass, deliver at least one claim on a chunk that has
   gold facts, and no more than the registered share of its extract calls may come back truncated. If the gate
   fails, no other unit is started.
3. *Thinking setting.* Every call's setting must be the one declared for the run (the ledger refuses the first
   call that differs, before it is sent).
4. *Call ceiling.* The ledger refuses the first call past the registered call ceiling, and the first call admitted
   after the registered output-token ceiling was passed (when the gateway reports usage).
5. *Unit failure.* A unit that raises (a transport error, a timeout, an exhausted retry) is recorded and voids the
   reading. A timeout is never a document fault and never a low recall. There is no time-based abort.
6. *Identity at end.* Every extract alias must still report the expected root.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from passrecall import capture
from passrecall.pack import Pack, PackItem

if TYPE_CHECKING:
    from km.common.config import Config

__all__ = [
    "RunResult",
    "RunSpec",
    "WidthPlan",
    "canary_item",
    "resolve_extract_width",
    "run_reading",
]


@dataclass(frozen=True)
class RunSpec:
    """What the operator declares for a reading. Every field is recorded in the reading."""

    expect_root: str
    #: the thinking setting production's extract call is expected to state: ``absent`` | ``false`` | ``true``
    expect_thinking_extract: str
    replicates: int = 2
    max_calls: int = 0
    #: 0 = no output-token ceiling (the gateway may not report usage); else the ledger stops the run past it
    max_completion_tokens: int = 0
    #: canary gate: the largest share of the canary's extract calls that may be truncated
    max_truncated_share: float = 0.5
    requested_width: int | None = None

    def __post_init__(self) -> None:
        if self.expect_thinking_extract not in capture.THINKING_STATES:
            raise ValueError(
                f"the declared thinking setting must be one of {capture.THINKING_STATES}, "
                f"got {self.expect_thinking_extract!r}"
            )
        if not self.expect_root:
            raise ValueError("the expected weights root must be stated")
        if self.replicates < 1:
            raise ValueError(f"replicates must be at least 1, got {self.replicates}")
        if self.max_calls < 1:
            raise ValueError(
                f"max_calls (the call ceiling) must be at least 1, got {self.max_calls}"
            )
        if not (0.0 <= self.max_truncated_share <= 1.0):
            raise ValueError(
                f"max_truncated_share must be in [0, 1], got {self.max_truncated_share}"
            )


@dataclass(frozen=True)
class WidthPlan:
    k: int
    caps: dict[str, int]
    mode: str
    aliases: tuple[str, ...]


@dataclass
class RunResult:
    units: list[dict[str, Any]] = field(default_factory=list)
    voids: list[str] = field(default_factory=list)
    width: int = 0
    caps: dict[str, int] = field(default_factory=dict)
    mode: str = ""
    aliases: tuple[str, ...] = ()
    identity_start: dict[str, list[str]] = field(default_factory=dict)
    identity_end: dict[str, list[str]] = field(default_factory=dict)
    canary: dict[str, Any] = field(default_factory=dict)
    ledger: dict[str, Any] = field(default_factory=dict)
    calls: list[dict[str, Any]] = field(default_factory=list)


def resolve_extract_width(
    toml: dict[str, Any], requested: int | None, *, phase: str | None = None
) -> WidthPlan:
    """The fan-out width for the configured extract engine set: the sum of the dispatcher's own caps.

    ``phase=None`` reads the phase the configuration states (a live run); ``"ingestion"`` computes the plan from a
    configuration that currently states another phase (the zero-cost plan). Raises ``ValueError`` when an extract
    alias is not in the phase's served set, or when ``requested`` exceeds the ceiling."""
    from extract_engines import configured_extract_aliases

    from km.claims.adjudication.campaign import resolve_width

    aliases = configured_extract_aliases(toml)
    k, caps, mode = resolve_width(aliases, requested=requested, toml=toml, phase=phase)
    return WidthPlan(
        k=int(k), caps={a: int(c) for a, c in caps.items()}, mode=str(mode), aliases=aliases
    )


def canary_item(pack: Pack, item_ids: Sequence[str] | None = None) -> PackItem:
    """The item run alone first: the one with the most gold facts (ties: the lowest item id)."""
    items = [it for it in pack.items if item_ids is None or it.item_id in item_ids]
    if not items:
        raise ValueError("no pack item selected")
    return sorted(items, key=lambda it: (-len(it.facts), it.item_id))[0]


def _canary_voids(
    item: PackItem, unit: dict[str, Any], calls: list[dict[str, Any]], spec: RunSpec
) -> list[str]:
    label = f"canary {item.item_id}#1"
    if unit.get("error_class"):
        return [f"{label}: the unit failed ({unit['error_class']})"]
    out: list[str] = []
    if not unit.get("n_passes"):
        out.append(f"{label}: no valid pass")
    with_facts = {f.chunk_id for f in item.facts}
    claims = sum(
        len(c.get("claims") or [])
        for cid, c in (unit.get("chunks") or {}).items()
        if cid in with_facts
    )
    if claims == 0:
        out.append(
            f"{label}: no claim on any chunk that carries gold facts ({len(with_facts)} such chunks)"
        )
    extract_calls = [c for c in calls if c.get("kind") != "support_judge"]
    truncated = sum(1 for c in extract_calls if c.get("truncated"))
    if extract_calls and truncated / len(extract_calls) > spec.max_truncated_share:
        out.append(
            f"{label}: {truncated} of {len(extract_calls)} extract calls came back truncated "
            f"(more than the registered share {spec.max_truncated_share})"
        )
    return out


def run_reading(
    pack: Pack,
    cfg: Config,
    llm_factory: Callable[[], Any],
    identity_reader: Callable[[str], list[str]],
    spec: RunSpec,
    *,
    item_ids: Sequence[str] | None = None,
    raw_sink: Callable[[str, int, dict[str, Any]], None] | None = None,
    on_unit: Callable[[dict[str, Any]], None] | None = None,
) -> RunResult:
    """Run every selected item in ``spec.replicates`` replicates through the production path, under the stop rule.

    ``llm_factory`` builds the gateway client of one unit (a live run: one ``LLMClient`` per unit, so each unit's
    usage is its own). ``identity_reader(alias)`` returns the weights roots the engine behind ``alias`` reports.
    ``raw_sink(item_id, replicate, output)`` receives the TEXT-BEARING prepare output (write it under
    ``local-only/``). The result is text-free."""
    from km.common.fanout import run_fanout

    plan = resolve_extract_width(cfg.toml, spec.requested_width)
    result = RunResult(width=plan.k, caps=dict(plan.caps), mode=plan.mode, aliases=plan.aliases)
    ledger = capture.CallLedger(
        expect_thinking={"extract": spec.expect_thinking_extract, "support_judge": "false"},
        max_calls=spec.max_calls,
        max_completion_tokens=spec.max_completion_tokens,
    )

    def _finish() -> RunResult:
        result.ledger = ledger.summary()
        result.calls = ledger.snapshot()
        stopped = ledger.stopped
        if stopped is not None and not any(stopped in v for v in result.voids):
            result.voids.append(f"run stopped: {stopped}")
        return result

    def _identity(when: str) -> dict[str, list[str]]:
        seen = {a: [str(r) for r in identity_reader(a)] for a in plan.aliases}
        for alias, roots in seen.items():
            if roots != [spec.expect_root]:
                result.voids.append(
                    f"identity at {when}: {alias} reports {roots or 'no root'}, expected [{spec.expect_root!r}]"
                )
        return seen

    result.identity_start = _identity("start")
    if result.voids:
        return _finish()

    def _run_one(unit: tuple[PackItem, int]) -> dict[str, Any]:
        item, replicate = unit
        label = f"{item.item_id}#{replicate}"
        sink = (lambda rep, out: raw_sink(item.item_id, rep, out)) if raw_sink is not None else None
        try:
            llm = capture.RecordingLLM(llm_factory(), ledger, label)
            cap = capture.run_unit(item, replicate, cfg, llm, raw_sink=sink)
        except Exception as exc:  # noqa: BLE001 — every failure of a unit is a recorded void, never a recall
            cap = {
                "item_id": item.item_id,
                "replicate": replicate,
                "chunks": {},
                "n_passes": None,
                "error_class": type(exc).__name__,
            }
        if on_unit is not None:
            on_unit(cap)
        return cap

    first = canary_item(pack, item_ids)
    items = [it for it in pack.items if item_ids is None or it.item_id in item_ids]
    canary_unit = _run_one((first, 1))
    result.units.append(canary_unit)
    canary_calls = [c for c in ledger.snapshot() if c.get("unit") == f"{first.item_id}#1"]
    gate = _canary_voids(first, canary_unit, canary_calls, spec)
    result.canary = {
        "item_id": first.item_id,
        "replicate": 1,
        "passed": not gate,
        "calls": len(canary_calls),
    }
    if gate:
        result.voids.extend(gate)
        return _finish()

    rest = [
        (it, r)
        for r in range(1, spec.replicates + 1)
        for it in sorted(items, key=lambda it: it.item_id)
        if not (it.item_id == first.item_id and r == 1)
    ]
    if rest:
        result.units.extend(
            run_fanout(rest, _run_one, k=min(plan.k, len(rest)), thread_name_prefix="passrecall")
        )
    result.units.sort(key=lambda u: (str(u["item_id"]), int(u["replicate"])))
    for u in result.units:
        if u.get("error_class"):
            result.voids.append(f"unit {u['item_id']}#{u['replicate']} failed: {u['error_class']}")
    result.identity_end = _identity("end")
    return _finish()
