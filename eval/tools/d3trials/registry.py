"""The trials this package builds, in the plan's reading order (F-T0, F-T1, F-T2; plan section 4 F, "Readings are
serial on the single engine ... in this order"), then F-T3 (session 143 lane s143-d3kit; R-143-3 moves it before the
Wave 10 reset). Trials 4 and 5 are not built here."""

from __future__ import annotations

from d3trials import t0, t1, t2, t3
from d3trials.spec import TrialSpec

SPECS: dict[str, TrialSpec] = {s.trial: s for s in (t0.SPEC, t1.SPEC, t2.SPEC, t3.SPEC)}


def get_spec(name: str) -> TrialSpec:
    if name not in SPECS:
        raise ValueError(f"no harness for trial {name!r}: built are {sorted(SPECS)}")
    return SPECS[name]
