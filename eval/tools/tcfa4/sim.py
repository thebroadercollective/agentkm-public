"""C4: the whole verdict rule on SYNTHESIZED prediction files (R-139-13), scored by the real scorer. No model.

A simulated reading builds, for every gold item of every gated leg, four prediction files (control runs 1-2,
treatment runs 1-2) from a LATENT state shared by the arms, and scores them through ``score.tally`` (the suite scorer
for en/ru/zh, the anchor cover rule for fa) and ``verdict.decide`` (the bootstrap, the stop rule, the leg and whole
rules) — the same code a real reading runs. Nothing here re-implements the scorer or the rule.

**The latent model.** Per gold claim (fact): found ``z ~ Bern(p)``, its modality (polarity) correct ``y ~ Bern(q)``,
and a spurious companion claim ``w ~ Bern(s)``. Each RUN observes each indicator flipped independently with
probability ``eps``, where ``2·eps·(1 - eps) = d`` (so two runs of one arm disagree on a share ``d`` of the found
indicators: the card's discordance). A found claim is echoed from gold (same key, same span) with the gold modality
or, when ``y`` reads wrong, another one; a spurious claim is a gold-span copy with a key no gold claim has.

* **Known-neutral** (P_SAME_KNOWN_BETTER; this card decides "not worse"): the treatment shares the control's latent.
  Target verdict PASS.
* **Known-worse** on ONE leg and ONE metric (P_SAME_KNOWN_WORSE): the treatment's latent drops found claims (or turns
  correct modalities wrong) — EXACTLY that share of the leg's latent ones, so every simulated sitting carries the same
  planted size — at the rate whose EXPECTED regression is ``M + 0.31 × sqrt(0.10 / n)`` (card section 2:
  at exactly M one test fails with 0.95). Target verdict FAIL. Every (leg, metric) case is simulated; the card cites the minimum.

The fa leg is simulated on a STRUCTURE-ONLY stand-in of the real pack: the committed counts of facts and negations
per unit (``fa_counts.json``, sorted, no ids, no text, no anchor), with synthetic anchors. The real pack itself is not
read before the PREREG tag (EVAL.14).
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np

from km.evalx.adapters import ExtractionPrediction
from km.evalx.goldset import ExtractionPassage, GoldClaim, GoldSpan
from tcfa4.legs import GATED_LEGS, FaFact, Unit
from tcfa4.score import Tally, tally
from tcfa4.verdict import LegRuns, decide, margin_for, se_for

__all__ = [
    "FA_COUNTS_PATH",
    "LegParams",
    "eps_for",
    "fa_standin_units",
    "simulate",
    "worse_rate",
]

FA_COUNTS_PATH = Path(__file__).with_name("fa_counts.json")
_MODALITIES = (
    "requirement",
    "specification",
    "observation",
    "decision",
    "projection",
    "principle",
    "finding",
)
Polarity = Literal["affirms", "negates"]
#: The known-worse regression above the margin, in planning-SE units (card section 2: ``M + 0.31 × sqrt(0.10 / n)``).
WORSE_EXTRA_SE = 0.31


@dataclass(frozen=True)
class LegParams:
    """The latent model of one leg: found rate p, second-metric correct rate q, spurious rate s, discordance d."""

    p: float
    q: float
    s: float
    d: float


def eps_for(d: float) -> float:
    """The per-run flip probability whose two-run disagreement is d (2·eps·(1-eps) = d)."""
    if not 0.0 <= d < 0.5:
        raise ValueError(f"d must be in [0, 0.5), got {d}")
    return (1.0 - math.sqrt(1.0 - 2.0 * d)) / 2.0


def fa_standin_units(path: Path = FA_COUNTS_PATH) -> tuple[Unit, ...]:
    """Synthetic fa units with the real pack's facts-per-unit and negations-per-unit counts (no text, no ids)."""
    rows = json.loads(Path(path).read_text(encoding="utf-8"))["facts_negates_per_unit"]
    units: list[Unit] = []
    for k, (n_facts, n_neg) in enumerate(rows):
        width = 12
        text = "x" * (width * (n_facts + 1) + 4)
        facts = tuple(
            FaFact(
                index=i,
                anchor_start=width * i,
                anchor_end=width * i + 8,
                polarity="negates" if i < n_neg else "affirms",
            )
            for i in range(int(n_facts))
        )
        uid = f"fa-standin-{k:03d}"
        passage = ExtractionPassage(
            id=uid,
            text=text,
            doc="",
            doc_char_start=0,
            source_type="techdoc",
            language="fa",
            entities=[],
            relations=[],
            claims=[],
        )
        units.append(Unit(leg="fa", item_id=uid, passage=passage, facts=facts))
    return tuple(units)


def _other_modality(m: str) -> str:
    return (
        _MODALITIES[(_MODALITIES.index(m) + 1) % len(_MODALITIES)]
        if m in _MODALITIES
        else _MODALITIES[0]
    )


def _suite_pred(
    unit: Unit, found: np.ndarray, correct: np.ndarray, spurious: np.ndarray
) -> ExtractionPrediction:
    claims: list[GoldClaim] = []
    for i, g in enumerate(unit.passage.claims):
        if found[i]:
            claims.append(
                g if correct[i] else g.model_copy(update={"modality": _other_modality(g.modality)})
            )
        if spurious[i]:
            claims.append(
                g.model_copy(update={"entity_surface": f"spurious-{i}-{g.entity_surface}"})
            )
    return ExtractionPrediction(entities=[], relations=[], claims=claims)


def _fa_pred(
    unit: Unit, found: np.ndarray, correct: np.ndarray, spurious: np.ndarray
) -> ExtractionPrediction:
    tail = len(unit.passage.text) - 3
    claims: list[GoldClaim] = []
    for f in unit.facts:
        i = f.index
        if found[i]:
            flipped: Polarity = "affirms" if f.polarity == "negates" else "negates"
            kept: Polarity = "negates" if f.polarity == "negates" else "affirms"
            claims.append(_fa_claim(f.anchor_start, f.anchor_end, kept if correct[i] else flipped))
        if spurious[i]:
            claims.append(_fa_claim(tail, tail + 2, "affirms"))
    return ExtractionPrediction(entities=[], relations=[], claims=claims)


def _fa_claim(s: int, e: int, polarity: Polarity) -> GoldClaim:
    return GoldClaim(
        entity_surface="e",
        attribute_surface="a",
        value_type="text",
        value_raw="v",
        value_norm=None,
        modality="specification",
        polarity=polarity,
        span=GoldSpan(char_start=s, char_end=e, quote="x" * (e - s)),
    )


def _expected(
    params: LegParams, x_found: float = 0.0, x_correct: float = 0.0
) -> tuple[float, float, float]:
    """Expected (found share, spurious share, correct share among found) per gold claim after a latent drop."""
    eps = eps_for(params.d)
    p = params.p * (1.0 - x_found)
    q = params.q * (1.0 - x_correct)
    found = p * (1 - eps) + (1 - p) * eps
    spur = params.s * (1 - eps) + (1 - params.s) * eps
    corr = q * (1 - eps) + (1 - q) * eps
    return found, spur, corr


def _primary(leg: str, found: float, spur: float) -> float:
    return found if leg == "fa" else 2 * found / (found + spur + 1.0)


def worse_rate(leg: str, which: int, params: LegParams, regression: float) -> float:
    """The latent drop rate whose EXPECTED metric regression is ``regression`` (bisection on the expectation)."""
    f0, s0, c0 = _expected(params)
    base = _primary(leg, f0, s0) if which == 0 else c0
    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        f, s, c = _expected(
            params, x_found=mid if which == 0 else 0.0, x_correct=mid if which == 1 else 0.0
        )
        val = _primary(leg, f, s) if which == 0 else c
        if base - val < regression:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def _exact_drop(
    flags: list[np.ndarray], share: float, rng: np.random.Generator
) -> list[np.ndarray]:
    """Turn EXACTLY round(share x set flags) of the leg's set flags off (chosen at random): the planted regression is
    the same size in every simulated sitting, so a known-worse arm IS worse by its stated amount (not a draw)."""
    if share <= 0.0:
        return flags
    sizes = [len(f) for f in flags]
    allf = np.concatenate(flags) if flags else np.zeros(0, dtype=bool)
    on = np.flatnonzero(allf)
    k = int(round(share * on.size))
    out = allf.copy()
    if k:
        out[rng.choice(on, size=k, replace=False)] = False
    cuts = np.cumsum(sizes)[:-1]
    return list(np.split(out, cuts))


def _swap(
    flags: list[np.ndarray], k: int, rng: np.random.Generator, among: list[np.ndarray] | None = None
) -> list[np.ndarray]:
    """A NO-NET-EFFECT move: turn exactly ``k`` set flags off and ``k`` unset flags on (inside ``among`` when given)."""
    if k <= 0:
        return flags
    sizes = [len(f) for f in flags]
    allf = np.concatenate(flags) if flags else np.zeros(0, dtype=bool)
    pool = np.concatenate(among) if among is not None else np.ones(allf.size, dtype=bool)
    on = np.flatnonzero(allf & pool)
    off = np.flatnonzero(~allf & pool)
    k = min(k, on.size, off.size)
    out = allf.copy()
    if k:
        out[rng.choice(on, size=k, replace=False)] = False
        out[rng.choice(off, size=k, replace=False)] = True
    return list(np.split(out, np.cumsum(sizes)[:-1]))


#: Worse modes: (0) found claims dropped, (1) correct modalities turned wrong, at the planted size; (2) fa: every
#: negated fact affirmed; (3) fa: B extracts nothing.
WORSE_MODES = (0, 1, 2, 3)


def _runs(
    units: Sequence[Unit],
    params: LegParams,
    rng: np.random.Generator,
    *,
    x_found: float,
    x_correct: float,
    between: tuple[float, float] = (0.0, 0.0),
    mode: int | None = None,
    exact: bool = True,
) -> tuple[list[list[Tally]], list[list[Tally]]]:
    """Two control and two treatment runs. ``between = (d, s)``: the treatment's latent differs from the control's by a
    NO-NET swap of d x gold found states and s x found modality states (the between-prompt neutral, p04). ``exact``:
    the planted regression is exactly its share (False: each claim drawn at that rate, the rate-level reading)."""
    eps = eps_for(params.d)
    ctl: list[list[Tally]] = [[], []]
    trt: list[list[Tally]] = [[], []]
    zs = [rng.random(u.n_gold) < params.p for u in units]
    ys = [rng.random(u.n_gold) < params.q for u in units]
    ws = [rng.random(u.n_gold) < params.s for u in units]
    gold = sum(u.n_gold for u in units)
    zb = _swap(zs, int(round(between[0] * gold / 2)), rng)
    found_b = int(sum(int(z.sum()) for z in zb))
    yb = _swap(ys, int(round(between[1] * found_b / 2)), rng, among=zb)
    if exact:
        zts = _exact_drop(zb, x_found, rng)
    else:
        zts = [z & ~(rng.random(z.size) < x_found) for z in zb]
    if x_correct:
        if exact:
            dropped = _exact_drop([y & z for y, z in zip(yb, zts, strict=True)], x_correct, rng)
        else:
            dropped = [
                y & z & ~(rng.random(z.size) < x_correct) for y, z in zip(yb, zts, strict=True)
            ]
        yts = [np.where(z, d, y) for y, z, d in zip(yb, zts, dropped, strict=True)]
    else:
        yts = yb
    if mode == 2:  # every negated fact affirmed: its polarity flag reads wrong
        yts = [
            np.where(np.array([f.polarity == "negates" for f in u.facts], dtype=bool), False, y)
            for u, y in zip(units, yts, strict=True)
        ]
    if mode == 3:  # B extracts nothing
        zts = [np.zeros(z.size, dtype=bool) for z in zts]
    for u, z, y, w, z_t, y_t in zip(units, zs, ys, ws, zts, yts, strict=True):
        n = u.n_gold
        make = _fa_pred if u.leg == "fa" else _suite_pred
        w_t = w if mode != 3 else np.zeros(n, dtype=bool)
        for arm, (zz, yy, ww) in ((ctl, (z, y, w)), (trt, (z_t, y_t, w_t))):
            for r in (0, 1):
                fz = zz ^ (rng.random(n) < eps)
                fy = yy ^ (rng.random(n) < eps)
                fw = ww ^ (rng.random(n) < eps)
                if arm is trt and mode == 3:
                    fz = np.zeros(n, dtype=bool)
                    fw = np.zeros(n, dtype=bool)
                arm[r].append(tally(u, make(u, fz, fy, fw)))
    return ctl, trt


def simulate(
    legs: Mapping[str, Sequence[Unit]],
    params: Mapping[str, LegParams],
    *,
    reps: int,
    seed: int,
    worse: tuple[str, int] | None = None,
    n_boot: int = 400,
    between: Mapping[str, tuple[float, float]] | None = None,
    exact: bool = True,
) -> dict[str, Any]:
    """``reps`` simulated readings; the verdict distribution. ``worse=(leg, mode)`` plants the known-worse there (mode
    0/1 at M + 0.31 x sqrt(0.10/n); 2 and 3 are the fa negation and nothing cases). ``between[leg] = (d, s)`` makes the
    treatment a between-prompt neutral (p04_between_prompt.py) instead of A's twin."""
    rng = np.random.default_rng(seed)
    rates: dict[str, tuple[float, float]] = {}
    mode_of: dict[str, int] = {}
    if worse is not None:
        leg_w, which_w = worse
        mode_of[leg_w] = which_w
        if which_w in (0, 1):
            regression = margin_for(leg_w, which_w) + WORSE_EXTRA_SE * se_for(leg_w, which_w)
            x = worse_rate(leg_w, which_w, params[leg_w], regression)
            rates[leg_w] = (x, 0.0) if which_w == 0 else (0.0, x)
    counts: dict[str, int] = {"PASS": 0, "FAIL": 0, "NO READING": 0}
    reasons: dict[str, int] = {}
    for rep in range(reps):
        leg_runs: dict[str, LegRuns] = {}
        for leg in GATED_LEGS:
            xf, xc = rates.get(leg, (0.0, 0.0))
            ctl, trt = _runs(
                legs[leg],
                params[leg],
                rng,
                x_found=xf,
                x_correct=xc,
                between=(between or {}).get(leg, (0.0, 0.0)),
                mode=mode_of.get(leg),
                exact=exact,
            )
            leg_runs[leg] = LegRuns(
                leg=leg, control=(ctl[0], ctl[1]), treatment=(trt[0], trt[1]), items=len(legs[leg])
            )
        out = decide(leg_runs, name=f"sim/{seed}/{rep}", n_boot=n_boot)
        counts[out["verdict"]] += 1
        for leg, lo in out["legs"].items():
            if lo["verdict"] != "PASS":
                key = f"{leg}:{lo['verdict']}"
                reasons[key] = reasons.get(key, 0) + 1
    return {
        "reps": reps,
        "seed": seed,
        "worse": list(worse) if worse else None,
        "worse_rate": {k: list(v) for k, v in rates.items()},
        "verdicts": counts,
        "leg_non_pass": dict(sorted(reasons.items())),
        "params": {k: vars(v) for k, v in params.items()},
        "between": dict(between or {}),
        "exact": exact,
    }
