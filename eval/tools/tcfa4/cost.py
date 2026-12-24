"""The computed model-call cost of a TC-FA-4 sitting (arithmetic over stated inputs; no model, no network).

Per item-run the live adapter makes ONE extract call and, when the answer fails validation, ONE repair
(``extract_chunks``: validate -> repair once), and the support judge (``[extraction].support_judge = "accept"`` in
km.toml) makes one call per ``km.claims.support_judge.MAX_CLAIMS_PER_CALL`` (16) judge-eligible claims of the chunk
(``_run_support_judge``). A gold passage is at most 1,175 characters. Typical: 1 extract + 1 judge = 2 calls per
item-run (an upper-typical figure: the judge runs only when a claim is judge-eligible); bound: 2 extract + 2 judge = 4
(a repair, and up to 32 eligible claims). The call ceiling of a run is the bound. Runs: A twice,
B twice (the A/B card) and A0 twice (the A0 card). Wall time is calls / rate, at a calls-per-minute rate the caller
states with its source (no rate is assumed).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

__all__ = ["RUNS_PER_ARM", "plan_cost", "render"]

RUNS_PER_ARM = 2
CALLS_TYPICAL_PER_ITEM_RUN = 2
CALLS_BOUND_PER_ITEM_RUN = 4


def plan_cost(
    items_per_leg: Mapping[str, int], arms: tuple[str, ...], rates_per_min: Mapping[str, float]
) -> dict[str, Any]:
    items = sum(items_per_leg.values())
    item_runs = items * RUNS_PER_ARM * len(arms)
    typical = item_runs * CALLS_TYPICAL_PER_ITEM_RUN
    bound = item_runs * CALLS_BOUND_PER_ITEM_RUN
    wall = {
        name: {"typical_min": math.ceil(typical / r), "bound_min": math.ceil(bound / r)}
        for name, r in rates_per_min.items()
    }
    return {
        "items_per_leg": dict(items_per_leg),
        "items": items,
        "arms": list(arms),
        "runs_per_arm": RUNS_PER_ARM,
        "item_runs": item_runs,
        "calls_typical": typical,
        "calls_bound": bound,
        "call_ceiling": bound,
        "wall": wall,
    }


def render(plan: Mapping[str, Any]) -> str:
    lines = [
        f"COST arms={','.join(plan['arms'])} items={plan['items']} runs_per_arm={plan['runs_per_arm']} "
        f"item_runs={plan['item_runs']} calls_typical={plan['calls_typical']} calls_bound={plan['calls_bound']} "
        f"call_ceiling={plan['call_ceiling']}"
    ]
    for name, w in plan["wall"].items():
        lines.append(
            f"COST_WALL {name}: typical {w['typical_min']} min, bound {w['bound_min']} min"
        )
    return "\n".join(lines)
