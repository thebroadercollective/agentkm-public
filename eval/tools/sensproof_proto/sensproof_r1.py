"""sensproof r1 -- PROTOTYPE library for the two-direction sensitivity proof (owner R-147-13), folding REVIEW-EVALFIX
MAJOR-2 (verdict map, plant-against-bar, canary rule), MAJOR-3 (the null from a run that set nothing in the rule) and
m9 (seed, resample count and a Monte-Carlo lower bound on the line). Zero model calls, no database, read-only on the
repo. The r0 prototype (proto/sensproof_proto.py) is unchanged.

WHAT A PROOF IS (FIX-PROPOSAL-r1 C.3)
  For each WORLD the reading's form owes (gain / null / loss for a comparison; one side and the null for a one-direction
  test; good / bad for a rate), the card DECLARES, before the proof, the verdict the rule must print, IN THE RULE'S OWN
  WORDS (a PASS / FAIL rule's correct null verdict may be FAIL; a non-inferiority rule's may be PASS). NO READING is never
  an expected verdict. P(world) = the share of draws on which the WHOLE rule prints the expected word. The world passes
  when the one-sided 95 % Wilson LOWER bound of that share, over n_outer draws, is at least 0.95 (m9 (ii)): a share of
  0.951 over 300 draws is a coin flip, not a proof.
  A world whose plant realises less than 0.98 of its nominal size is SHORT and proves nothing.
  The NULL world must come from an incumbent run that set nothing in the rule (no floor, band, bar or sd was taken from
  it): null_source=independent-run. A null that also fed the floor (in-sample) or that was CONSTRUCTED from the
  candidate's own differences prints as such and the line cannot read PROVEN (MAJOR-3).
  A SIZING-stage line (assumed inputs, or a canary extrapolated to the planned size) never reads PROVEN: it prints
  verdict=SIZING-ONLY. Only a PROOF-stage line (incumbent-side runs at the planned size, or inside the scorer on the
  reading's own outputs before any verdict prints) can read PROVEN.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from pathlib import Path

P_MIN = 0.95
REALISED_MIN = 0.98
Z1 = 1.6448536269514722  # one-sided 95 %


def wilson_lo(k: int, n: int, z: float = Z1) -> float:
    if n == 0:
        return 0.0
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    r = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (c - r) / d)


def wilson_hi(k: int, n: int, z: float = Z1) -> float:
    if n == 0:
        return 1.0
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    r = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return min(1.0, (c + r) / d)


def sha16(path: Path | str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]


def sha16_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()[:16]


@dataclass
class World:
    name: str  # e.g. gain@0.05, null, loss@27
    kind: str  # gain | null | loss | good | bad
    expected: str  # the rule's own word the card declares for this world
    nominal: float | None  # the planted size (None for the null)
    realised: float | None  # the plant's realised size on the full sample (None for the null)
    counts: dict[str, int] = field(default_factory=dict)
    owed: bool = True  # False = printed for information (the form does not owe it)

    @property
    def n(self) -> int:
        return sum(self.counts.values())

    @property
    def p(self) -> float:
        return self.counts.get(self.expected, 0) / max(1, self.n)

    @property
    def p_lo(self) -> float:
        return wilson_lo(self.counts.get(self.expected, 0), self.n)

    @property
    def short(self) -> bool:
        if self.nominal is None or self.realised is None:
            return False
        return abs(self.realised) < REALISED_MIN * abs(self.nominal) - 1e-12

    @property
    def ok(self) -> bool:
        return (not self.short) and self.p_lo >= P_MIN

    def describe(self) -> str:
        shares = " ".join(f"{k}={v / max(1, self.n):.4f}" for k, v in sorted(self.counts.items()))
        size = "" if self.nominal is None else f" nominal={self.nominal:g} realised={self.realised:.4g}{' SHORT' if self.short else ''}"
        return (f"WORLD {self.name} kind={self.kind}{size} expected={self.expected} P={self.p:.4f} "
                f"P_lo95={self.p_lo:.4f} owed={'yes' if self.owed else 'no(info)'} -> {'ok' if self.ok else 'FAILS'} | {shares}")


def proof_line(*, case: str, form: str, stage: str, n_basis: str, n_units: int, rule_sha: str, exemplars_sha: str,
               worlds: list[World], null_source: str, floor_runs: str, null_run: str, seed: int, n_outer: int,
               shape: str, retrospective: bool, extra: str = "") -> tuple[str, str]:
    """The one line the plan cites and the lint parses (FIX-PROPOSAL-r1 C.3). Returns (line, verdict)."""
    owed = [w for w in worlds if w.owed]
    reasons = []
    if stage != "proof":
        reasons.append("stage-not-proof")
    for w in owed:
        if w.short:
            reasons.append(f"{w.name}-short")
        elif w.p_lo < P_MIN:
            reasons.append(f"{w.name}-P_lo<{P_MIN}")
    needs_null = form in ("COMPARISON", "ONE-DIRECTION-GAIN", "ONE-DIRECTION-LOSS")
    if needs_null and null_source != "independent-run":
        reasons.append(f"null-{null_source}")
    if stage != "proof":
        verdict = "SIZING-ONLY"
    else:
        verdict = "PROVEN" if not reasons else "NOT-PROVEN"
    wtxt = " ".join(
        f"{w.name}:{w.expected}:{w.p:.3f}/{w.p_lo:.3f}{'' if w.nominal is None else f'@{w.realised:.4g}'}{'' if w.owed else '(info)'}"
        for w in worlds)
    line = (f"SENSPROOF case={case} form={form} stage={stage} n_basis={n_basis} n_units={n_units} rule={rule_sha} "
            f"exemplars={exemplars_sha} shape={shape} floor_runs={floor_runs} null_run={null_run} "
            f"null_source={null_source} seed={seed} n_outer={n_outer} worlds=[{wtxt}] "
            f"retrospective={'yes' if retrospective else 'no'}{(' ' + extra) if extra else ''} verdict={verdict}"
            + (f" why={','.join(reasons)}" if reasons and verdict != 'PROVEN' else ""))
    return line, verdict


def world_lines(case: str, worlds: list[World]) -> list[str]:
    """INTERIM (SENS.12): one keyed line per world, so a format-1 card's two P_SAME sub-labels can each cite THEIR OWN
    line (today's test_card_lint.py refuses one path#key shared by P_SAME_KNOWN_BETTER and P_SAME_KNOWN_WORSE, and checks
    that the sub-label's number stands on its key line; proto/r1/lintprobe/today-lint.out)."""
    return [f"SENSPROOF-WORLD case={case} world={w.name} expected={w.expected} P={w.p:.4f} P_lo={w.p_lo:.4f}"
            + ("" if w.nominal is None else f" realised={w.realised:.4g}") for w in worlds]
