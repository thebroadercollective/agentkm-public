"""The proof arithmetic: the Wilson bound, per-variant and per-world results, and THE PROVEN RULE on in-memory figures
(SENS.01, SENS.04, SENS.05, SENS.07; FIX-PROPOSAL-r1.1 C.3 and the build-lane items n4 (ii), n4 (iii), n7).

``decide`` is the engine's verdict; ``line.recheck`` re-derives the same rule from the printed line (the lint's view).
The two are kept in step by tests/unit/eval_tools/sensproof/test_engine.py::test_decide_and_the_line_recheck_agree (a PROVEN decision re-checks clean, every
NOT-PROVEN one does not).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from sensproof.line import (
    N_OUTER_MIN,
    NULL_FORMS,
    P_MIN,
    SIZING_ONLY_ADAPTERS,
    WorldToken,
    bar_problem,
    floor4,
    plant_problem,
    right_share,
    size_problem,
    word_problems,
)

_HEX16 = re.compile(r"^[0-9a-f]{16}$")
#: one-sided 95 % (the prototype's z, sensproof_r1.Z1).
Z1 = 1.6448536269514722


def wilson_lo(k: int, n: int, z: float = Z1) -> float:
    """One-sided Wilson lower bound of k successes in n draws."""
    if n <= 0:
        return 0.0
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    r = z * math.sqrt(max(0.0, p * (1 - p) / n + z * z / (4 * n * n)))
    return max(0.0, (c - r) / d)


def wilson_hi(k: int, n: int, z: float = Z1) -> float:
    if n <= 0:
        return 1.0
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    r = z * math.sqrt(max(0.0, p * (1 - p) / n + z * z / (4 * n * n)))
    return min(1.0, (c + r) / d)


@dataclass
class VariantResult:
    """One (world, variant) cell: the verdict words the WHOLE rule printed over ``n`` seeded draws."""

    world: str
    variant: str
    expected: str
    nominal: float | None
    counts: dict[str, int] = field(default_factory=dict)
    realised: float | None = None
    n_planned: int = 0
    kind: str = ""
    right: bool = False  # a RATE stated as a right share (line.right_share; D-1829)

    @property
    def n(self) -> int:
        return sum(self.counts.values())

    @property
    def k(self) -> int:
        return self.counts.get(self.expected, 0)

    @property
    def p(self) -> float:
        return self.k / self.n if self.n else 0.0

    @property
    def p_lo(self) -> float:
        return wilson_lo(self.k, self.n)

    @property
    def plant(self) -> tuple[str, str] | None:
        """SENS.05's plant problem for this variant (``line.plant_problem``; needs ``kind``)."""
        return plant_problem(self.world, self.kind or None, self.nominal, self.realised, self.right)

    @property
    def ok(self) -> bool:
        return self.plant is None and floor4(self.p_lo) >= P_MIN and self.n == self.n_planned

    def describe(self, case: str) -> str:
        counts = " ".join(f"{w}={c}" for w, c in sorted(self.counts.items()))
        size = "" if self.nominal is None else f" nominal={self.nominal:g}"
        real = "" if self.realised is None else f" realised={self.realised:.4g}"
        if self.plant is not None:
            real += f" PLANT:{self.plant[0]}"
        return (
            f"SENSPROOF-VARIANT case={case} world={self.world} variant={self.variant} expected={self.expected}"
            f"{size}{real} n={self.n} k={self.k} P={self.p:.4f} P_lo95={self.p_lo:.4f} "
            f"-> {'ok' if self.ok else 'FAILS'} | {counts}"
        )


@dataclass
class WorldResult:
    name: str
    kind: str
    expected: str
    nominal: float | None
    owed: bool
    variants: list[VariantResult] = field(default_factory=list)

    @property
    def worst(self) -> VariantResult:
        """The governing variant: a failing one first, then the lowest P_lo (sens_w17's rule)."""
        return min(self.variants, key=lambda v: (v.ok, v.p_lo))

    @property
    def ok(self) -> bool:
        return bool(self.variants) and all(v.ok for v in self.variants)

    def token(self) -> WorldToken:
        w = self.worst
        return WorldToken(
            name=self.name,
            word=self.expected,
            p=w.p,
            p_lo=w.p_lo,
            realised=w.realised,
            variant=w.variant if len(self.variants) > 1 else None,
            info=not self.owed,
        )


def decide(
    *,
    form: str,
    stage: str,
    worlds: Sequence[WorldResult],
    null_source: str,
    null_run: str,
    floor_runs: str,
    scorer: str,
    scorer_canary: str,
    params_assumed: Sequence[str],
    bar: float | None,
    sizes: Mapping[str, float | None],
    n_outer_min: int,
    rule_sha: str,
    exemplars_sha: str,
    adapter: str = "",
) -> tuple[str, list[str]]:
    """THE PROVEN RULE on in-memory figures (module doc of ``sensproof.line``). Returns (verdict, reasons)."""
    reasons: list[str] = []
    if stage != "proof":
        reasons.append("stage-not-proof")
    if params_assumed:
        reasons.append("assumed:" + "+".join(sorted(params_assumed)))
    if n_outer_min < N_OUTER_MIN:
        reasons.append(f"n_outer<{N_OUTER_MIN}")
    if adapter in SIZING_ONLY_ADAPTERS:
        reasons.append(f"adapter-{adapter.split(':')[-1]}-is-sizing-only")
    owed = [w for w in worlds if w.owed]
    for p in word_problems(form, [(w.kind, w.expected) for w in owed]):
        reasons.append(_slug(p))
    for w in owed:
        for v in w.variants:
            if v.n != v.n_planned:
                reasons.append(f"{w.name}~{v.variant}-draws{v.n}!={v.n_planned}")
            pp = plant_problem(w.name, w.kind, w.nominal, v.realised, right_share(form, sizes))
            if pp:
                reasons.append(f"{w.name}~{v.variant}-{pp[0]}")
            elif floor4(v.p_lo) < P_MIN:
                reasons.append(f"{w.name}~{v.variant}-P_lo<{P_MIN}")
    if form in NULL_FORMS:
        floors = [x for x in floor_runs.replace(",", "+").split("+") if x]
        if null_source != "independent-run":
            reasons.append(f"null-{null_source}")
        if (
            not null_run
            or null_run.lower() in ("none", "n/a", "-")
            or null_run.startswith("n/a")
            or null_run in floors
        ):
            reasons.append("null_run-missing-or-a-floor-run")
    if scorer in ("model", "reader") and scorer_canary != "yes":
        reasons.append(f"scorer-{scorer}-without-canary")
    if scorer == "owner":
        reasons.append("scorer-owner-SENS.11")
    for k, v in sizes.items():
        if v is None:
            reasons.append(f"{k}-not-numeric")
    bp = bar_problem(form, bar, sizes)
    if bp:
        reasons.append(
            "bar-not-below-smallest-effect" if form != "RATE" else "bar-not-between-good-and-bad"
        )
    for w in owed:
        sp = size_problem(w.name, w.kind, w.nominal, sizes)
        if sp:
            reasons.append(_slug(sp))
    for key, val in (("rule", rule_sha), ("exemplars", exemplars_sha)):
        if not _HEX16.match(val):
            reasons.append(f"no-{key}-hash")
    if stage != "proof":
        return "SIZING-ONLY", reasons
    return ("PROVEN" if not reasons else "NOT-PROVEN"), reasons


def _slug(text: str) -> str:
    """A reason as one token for the ``why=`` list (no spaces, no commas)."""
    head = text.split(" (")[0]
    return "".join(c if (c.isalnum() or c in "@.:+<>=!_-") else "-" for c in head).strip("-")


def world_lines(case: str, verdict: str, worlds: Sequence[WorldResult]) -> list[str]:
    """INTERIM (SENS.12): one keyed line per world for a format-1 card's two P_SAME sub-labels, printed ONLY for a
    PROVEN proof (FIX-PROPOSAL-r1.1 ledger n4 (ii): figures never carried from a sizing run or an unproven line)."""
    if verdict != "PROVEN":
        return []
    out = []
    for w in worlds:
        v = w.worst
        out.append(
            f"SENSPROOF-WORLD case={case} world={w.name} expected={w.expected} P={v.p:.4f} P_lo={floor4(v.p_lo):.4f}"
            + ("" if v.realised is None else f" realised={v.realised:.4g}")
            + (f" worst_variant={v.variant}" if len(w.variants) > 1 else "")
        )
    return out
