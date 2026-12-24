"""The computed cost of the OI-793 reading, from stated inputs (no model call, no network).

Every figure is arithmetic over (a) the pack's own counts, (b) the deployed ``[extraction]`` settings and the
dispatcher's caps in km.toml, and (c) three inputs the caller must state with their source: the output tokens of one
extract call, the support-judge calls made per extract call, and the per-stream decode rate. Nothing is assumed
silently: an input that is not stated is refused.

"Typical maximum" means every unit runs the full ``passes_max`` valid passes at the stated average call size.
"Bound" means every pass execution a unit can make (valid passes plus the invalid-pass retries) at the full output
budget. The reading can cost less than the typical maximum (units stop early at saturation), never more than the
call ceiling and the token ceiling the run registers.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from passrecall.drive import resolve_extract_width

__all__ = ["plan_cost", "render"]

#: The ceilings are this multiple of the typical maximum (a runaway guard, not an estimate).
CEILING_MULTIPLE = 2


def plan_cost(
    audit: Mapping[str, Any],
    toml: dict[str, Any],
    *,
    replicates: int,
    tokens_per_extract_call: float,
    judge_calls_per_extract_call: float,
    tps: float | None = None,
    n_items: int | None = None,
) -> dict[str, Any]:
    """The plan of one reading over ``n_items`` items (default: every item of the audited pack)."""
    if tokens_per_extract_call <= 0:
        raise ValueError("tokens_per_extract_call must be stated (> 0), with its source")
    if judge_calls_per_extract_call < 0:
        raise ValueError("judge_calls_per_extract_call must be stated (>= 0), with its source")
    if replicates < 1:
        raise ValueError(f"replicates must be at least 1, got {replicates}")
    ext = dict(toml.get("extraction") or {})
    passes_max = int(ext["passes_max"])
    retry_max = int(ext["invalid_pass_retry_max"])
    # R-144-15: no fixed output cap — the per-call bound is the window-alone ceiling (window - margin)
    max_output_tokens = int(ext["context_window_tokens"]) - int(ext["context_margin_tokens"])
    rate = float(tps if tps is not None else ext["min_decode_tps"])
    if rate <= 0:
        raise ValueError(f"the decode rate must be positive, got {rate}")
    width = resolve_extract_width(toml, None, phase="ingestion")
    items = int(n_items if n_items is not None else audit["items"])
    units = items * replicates
    after_canary = max(0, units - 1)
    waves = math.ceil(after_canary / width.k) if after_canary else 0
    executions_max = passes_max + retry_max
    extract_typical = units * passes_max
    calls_typical = math.ceil(extract_typical * (1.0 + judge_calls_per_extract_call))
    tokens_typical = round(extract_typical * tokens_per_extract_call)
    per_call = tokens_per_extract_call / rate
    per_call_bound = max_output_tokens / rate
    return {
        "pack_sha256": audit.get("pack_sha256"),
        "items": items,
        "replicates": replicates,
        "units": units,
        "phase_assumed": "ingestion",
        "aliases": list(width.aliases),
        "caps": dict(width.caps),
        "width": width.k,
        "dispatch_mode": width.mode,
        "units_in_flight_max": min(after_canary, width.k),
        "fan_out_waves_after_canary": waves,
        "passes_min": int(ext["passes_min"]),
        "passes_max": passes_max,
        "invalid_pass_retry_max": retry_max,
        "pass_executions_max_per_unit": executions_max,
        "max_output_tokens_per_call": max_output_tokens,
        "inputs": {
            "tokens_per_extract_call": tokens_per_extract_call,
            "judge_calls_per_extract_call": judge_calls_per_extract_call,
            "decode_tokens_per_second_per_stream": rate,
        },
        "extract_calls_max_typical": extract_typical,
        "calls_max_typical": calls_typical,
        "call_ceiling": CEILING_MULTIPLE * calls_typical,
        "output_tokens_max_typical": tokens_typical,
        "output_token_ceiling": CEILING_MULTIPLE * tokens_typical,
        "seconds_per_extract_call_typical": per_call,
        "wall_seconds_max_typical": (1 + waves) * passes_max * per_call,
        "wall_seconds_bound": (1 + waves) * executions_max * per_call_bound,
    }


def render(plan: Mapping[str, Any]) -> str:
    """Key lines (one figure per line, quotable by key)."""
    inp = plan["inputs"]
    caps = " + ".join(f"{a} {c}" for a, c in plan["caps"].items())
    lines = [
        f"passrecall plan pack: {plan['pack_sha256']}",
        f"passrecall plan units: {plan['units']} ({plan['items']} items x {plan['replicates']} replicates)",
        f"passrecall plan width: {plan['width']} ({caps}; phase {plan['phase_assumed']}, mode {plan['dispatch_mode']})",
        f"passrecall plan units in flight after the canary: {plan['units_in_flight_max']} "
        f"in {plan['fan_out_waves_after_canary']} wave(s)",
        f"passrecall plan passes: min {plan['passes_min']} max {plan['passes_max']}, "
        f"at most {plan['pass_executions_max_per_unit']} pass executions per unit",
        f"passrecall plan input tokens per extract call: {inp['tokens_per_extract_call']}",
        f"passrecall plan input judge calls per extract call: {inp['judge_calls_per_extract_call']}",
        f"passrecall plan input decode rate: {inp['decode_tokens_per_second_per_stream']} tokens/s per stream",
        f"passrecall plan extract calls (typical maximum): {plan['extract_calls_max_typical']}",
        f"passrecall plan calls with the support judge (typical maximum): {plan['calls_max_typical']}",
        f"passrecall plan call ceiling: {plan['call_ceiling']}",
        f"passrecall plan output tokens (typical maximum): {plan['output_tokens_max_typical']}",
        f"passrecall plan output-token ceiling: {plan['output_token_ceiling']}",
        f"passrecall plan wall time (typical maximum): {plan['wall_seconds_max_typical'] / 60:.1f} minutes",
        f"passrecall plan wall time (bound): {plan['wall_seconds_bound'] / 60:.1f} minutes",
    ]
    return "\n".join(lines) + "\n"
