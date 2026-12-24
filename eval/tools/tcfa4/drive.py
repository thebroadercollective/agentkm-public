"""One arm-run over the legs, on the fan-out, under the stop rule. The only module that reaches the model plane.

**Call shape** (registered on the card): one gold item = one passage = one pseudo-chunk through
``LiveExtractionClaimAdapter.extract`` — the live adapter the extraction gate readings use (``km-eval run --adapter
live``): ``km.claims.extract.extract_chunks`` with the production request body (guided JSON, the configured output cap
and temperature, repair once), ONE pass, ``known_attributes=[]``, no reference plane. It is the gate's shape, not the
ingest's (no 4-chunk batch, no saturation passes): the risk this card answers is that the bump stales the GATE
readings (risk R-F8). Every call goes through ``km.common.llm.LLMClient`` (self-admitted at km-dispatch), wrapped so
the gateway response cache is busted on every call (``_NoCacheLLM``, EVAL.18) and recorded
(``passrecall.capture.RecordingLLM``: thinking setting, call ceiling).

**Width.** Units of a leg run on ``km.common.fanout.run_fanout`` at ``passrecall.drive.resolve_extract_width`` — the
sum of the dispatcher's own caps for ``[extraction].endpoints`` (PLANE.13); outside the ingestion phase the width
cannot be resolved and the run is refused before any call.

**Stop rule** (each recorded; the leg's verdict is then NO READING, never a low score):

1. *Arm.* The process must BE the arm (``arms.check_process_arm``): refused before any call.
2. *Identity.* Every extract alias reports the expected weights root at the start and the end of EVERY leg; a
   change voids that leg (PLANE.24).
3. *Canary.* The item with the most gold claims of the first leg run (ties: the lowest id) runs alone first; it must
   return without an error and with at least one claim (content, not parse), else no other item starts.
4. *Thinking / ceiling.* The ledger refuses a call whose thinking setting is not the declared one, and every call past
   the registered call ceiling; the run stops.
5. *Cache.* A call that went out without the cache bust voids the run.
6. *Errors.* An item that raises is an error row (never a score); the verdict stops a leg above 2% errored items.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from passrecall import capture
from passrecall.drive import resolve_extract_width

from tcfa4.arms import Arm
from tcfa4.legs import LEGS, LegSet, Unit

__all__ = ["ArmRun", "RunSpec", "run_arm"]


@dataclass(frozen=True)
class RunSpec:
    expect_root: str
    expect_thinking_extract: str
    max_calls: int
    requested_width: int | None = None

    def __post_init__(self) -> None:
        if not self.expect_root:
            raise ValueError("the expected weights root must be stated")
        if self.expect_thinking_extract not in capture.THINKING_STATES:
            raise ValueError(f"thinking must be one of {capture.THINKING_STATES}")
        if self.max_calls < 1:
            raise ValueError("max_calls must be at least 1")


@dataclass
class ArmRun:
    arm: str
    run: int
    width: int = 0
    aliases: tuple[str, ...] = ()
    legs: dict[str, dict[str, Any]] = field(default_factory=dict)
    voids: list[str] = field(default_factory=list)
    ledger: dict[str, Any] = field(default_factory=dict)
    canary: dict[str, Any] = field(default_factory=dict)


def _predict(unit: Unit, arm: Arm, toml: Mapping[str, Any], llm: Any) -> dict[str, Any]:
    from km.evalx.adapters_live_claims import LiveExtractionClaimAdapter

    adapter = LiveExtractionClaimAdapter(cfg=dict(toml), llm=llm)
    adapter.set_extractor_prompt_path(arm.prompt)
    pred = adapter.extract(unit.passage)
    return pred.model_dump(mode="json")


def run_arm(
    legs: LegSet,
    arm: Arm,
    run: int,
    toml: Mapping[str, Any],
    llm_factory: Callable[[], Any],
    identity_reader: Callable[[str], list[str]],
    spec: RunSpec,
    *,
    leg_names: Sequence[str] = LEGS,
    on_item: Callable[[str, str, dict[str, Any]], None] | None = None,
    plan_phase: str | None = None,
) -> ArmRun:
    """Run every item of the selected legs once under ``arm``. ``on_item(leg, item_id, row)`` receives the
    TEXT-BEARING row (``prediction`` or ``error_class``) — the caller writes it under ``local-only/``.
    ``plan_phase="ingestion"`` computes the width from a configuration that states another phase: the zero-cost
    stub rehearsal only (a live run passes None and is refused outside the ingestion phase)."""
    from km.common.fanout import run_fanout
    from km.evalx.adapters_live_claims import _NoCacheLLM

    plan = resolve_extract_width(dict(toml), spec.requested_width, phase=plan_phase)
    out = ArmRun(arm=arm.name, run=run, width=plan.k, aliases=plan.aliases)
    ledger = capture.CallLedger(
        expect_thinking={"extract": spec.expect_thinking_extract, "support_judge": "false"},
        max_calls=spec.max_calls,
    )

    def identity() -> dict[str, list[str]]:
        return {a: [str(r) for r in identity_reader(a)] for a in plan.aliases}

    #: calls are labelled by the item's ORDINAL in its leg (never its id: an fa unit id is a label id and the ledger's
    #: stop reason reaches the text-free run record); the ordinal -> id map is in the local-only rows (``on_item``)
    ordinal = {
        (u.leg, u.item_id): i for leg in leg_names for i, u in enumerate(legs.units.get(leg, ()))
    }

    def one(unit: Unit) -> dict[str, Any]:
        label = f"{arm.name}{run}:{unit.leg}:#{ordinal[(unit.leg, unit.item_id)]}"
        try:
            llm = _NoCacheLLM(capture.RecordingLLM(llm_factory(), ledger, label))
            row: dict[str, Any] = {
                "prediction": _predict(unit, arm, toml, llm),
                "error_class": None,
            }
        except Exception as exc:  # noqa: BLE001 — a failed item is a recorded error row, never a score
            row = {"prediction": None, "error_class": type(exc).__name__}
        row["ordinal"] = ordinal[(unit.leg, unit.item_id)]
        if on_item is not None:
            on_item(unit.leg, unit.item_id, row)
        return row

    first_leg = True
    for leg in leg_names:
        units = list(legs.units.get(leg, ()))
        if not units:
            continue
        rec: dict[str, Any] = {"items": len(units), "voids": []}
        start = identity()
        rec["identity_start"] = start
        bad = {a: r for a, r in start.items() if r != [spec.expect_root]}
        if bad:
            rec["voids"].append(
                f"identity at the start of leg {leg}: {bad}, expected [{spec.expect_root!r}]"
            )
            out.legs[leg] = rec
            continue
        rows: list[dict[str, Any]] = []
        if first_leg:
            first_leg = False
            first = sorted(units, key=lambda u: (-u.n_gold, u.item_id))[0]
            c = one(first)
            ok = c["error_class"] is None and bool((c["prediction"] or {}).get("claims"))
            out.canary = {"leg": leg, "passed": ok, "error_class": c["error_class"]}
            if not ok:
                out.voids.append(
                    f"canary failed on leg {leg} (error {c['error_class']}, or no claim)"
                )
                rec["voids"].append("canary failed")
                out.legs[leg] = rec
                break
            rows.append(c)
            units = [u for u in units if u is not first]
        if units and ledger.stopped is None:
            rows.extend(
                run_fanout(units, one, k=min(plan.k, len(units)), thread_name_prefix="tcfa4")
            )
        rec["errors"] = sum(1 for r in rows if r["error_class"])
        prefix = f"{arm.name}{run}:{leg}:#"
        leg_calls = [c for c in ledger.snapshot() if str(c.get("unit", "")).startswith(prefix)]
        # m3: truncated / repetition-stopped extract answers of this leg (the H-VERSION kit's 2% plane-fault rule)
        rec["truncated"] = sum(
            1 for c in leg_calls if c.get("truncated") and c.get("kind") != "support_judge"
        )
        end = identity()
        rec["identity_end"] = end
        if end != start:
            rec["voids"].append(f"identity moved inside leg {leg}: start {start}, end {end}")
        out.legs[leg] = rec
        if ledger.stopped is not None:
            rec["voids"].append(f"run stopped: {ledger.stopped}")
            break
    calls = ledger.snapshot()
    if any(not c.get("cache_bust") for c in calls):
        out.voids.append("a call went out without the cache bust (EVAL.18)")
    out.ledger = ledger.summary()
    return out
