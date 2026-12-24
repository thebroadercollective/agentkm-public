"""The margins, the stop rule and the verdict rule of TC-FA-4 (Rev 0.4) and of its A0 card, which reuses them.

Registered on the card (TEST-CARD-TC-FA-4.md sections 2-3); a change here is a card change.

**Why Rev 0.4 changed the rule.** Rev 0.2-0.3 fixed each margin at ``4.3713 × sqrt(0.10 / n)`` and asked every bar to
hold on each of the two runs separately. Its own C4 simulation (``sim``, through the real scorer) read a known-neutral
arm PASS only 0.93 / 0.78 / 0.36 of the time (a development run, not kept) at a true discordance of 0.04 / 0.06 / 0.08 (most of the rest NO READING
by run disagreement), and a known-worse arm FAIL 0.87-0.95: claim f1 also moves with the spurious claims, and modality
accuracy's denominator is the MATCHED claims (about half of n), so ``sqrt(d / n)`` understates both SEs.

**The Rev 0.4 rule.**

* Per gated leg and metric, ONE bar test on the two runs of each arm POOLED (counts summed per item): the lower
  one-sided 95% bound (paired item bootstrap, ``score.bootstrap``) of metric(B) − metric(A) is above −M, with M the
  PLANNED margin of the leg (fa 0.059, en 0.095, ru 0.106, zh 0.151; card section 2, p15_tc_fa_4_bars.out). A true
  regression of exactly M fails one test with probability 0.95 WHATEVER the noise (the bound is centred on the
  estimate), so the worse-side promise does not rest on the unmeasured discordance; the noise only decides how often
  a neutral arm passes, which the noise stop below protects.
* Noise stop, read on the CONTROL runs before the treatment is scored: the paired item-bootstrap SE of
  metric(A run 2) − metric(A run 1), divided by sqrt(2) (under no effect the pooled B − A difference has half that
  variance), is the measured SE of the test. When it exceeds ``M / 3.29`` (where a neutral arm would pass one test
  with less than 0.95), the leg reads NO READING: the plane is noisier than the sitting was planned for, and the card
  is re-sized and re-reviewed before the leg runs again. The measured SE and its ratio to M are printed before B.
* Stop rule (each a NO READING for the leg, nothing scored): a recorded void of the leg in any of its runs (identity
  moved inside it, the run stopped, the canary failed); more than 2% of the leg's items errored in any run; a metric
  undefined (no matched claim).
* A leg PASSES when both its bar tests pass and FAILS when either fails. The whole verdict: FAIL when any gated leg
  FAILS; else NO READING when any gated leg reads NO READING; else PASS. Report-only legs (fa_slice, mixed) and link
  precision are scored and printed, never gated. d_AA (the share of gold claims whose matched status differs between
  the two A runs) and d_BA are reported beside each leg.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from tcfa4.legs import GATED_LEGS
from tcfa4.score import Tally, bootstrap, discordance, leg_metrics, metric_names

__all__ = [
    "N_CARD",
    "PLANNED_MARGINS",
    "STOP_ERROR_SHARE",
    "FA_FLOOR_COVER",
    "NEG_ACC_MIN",
    "NEG_MIN",
    "NOISE_Z",
    "REPORT_ONLY_TESTS",
    "SE_GATED_FAIL",
    "headroom",
    "TESTS",
    "LegRuns",
    "decide",
    "decide_leg",
    "se_card",
    "MODALITY_MARGINS",
    "N_MATCHED",
    "margin_for",
    "se_for",
    "d2_gate_verdict",
    "D2_GATE_LEGS",
]

#: Gold claims (facts) per gated leg, as sized on the card.
N_CARD: dict[str, int] = {"fa": 561, "en": 215, "ru": 171, "zh": 84}
#: The planned margins of Rev 0.2-0.3 (``4.3713 × sqrt(0.10 / n)``, rounded up): the CEILING of a measured margin.
PLANNED_MARGINS: dict[str, float] = {"fa": 0.059, "en": 0.095, "ru": 0.106, "zh": 0.151}
#: D-200 option A (controller; the margins are lane/controller-set, not owner-ruled): modality accuracy is a share of
#: MATCHED claims, so en / ru modality margins are sized on the matched count of the frozen v1.3 emissions (p04: 112 en,
#: 107 ru) with the same ``4.3713 x sqrt(0.10 / n)`` rounded up. Cost: an en modality regression of 0.095-0.131 and a ru
#: one of 0.106-0.134 is no longer seen. fa (cover recall / polarity) and zh (report-only) keep PLANNED_MARGINS.
N_MATCHED: dict[str, int] = {"en": 112, "ru": 107}
MODALITY_MARGINS: dict[str, float] = {"en": 0.131, "ru": 0.134}
#: Bar tests in the whole rule (4 gated legs × 2 metrics).
TESTS = 8
#: Noise stop: the measured SE of a test may be at most M / NOISE_Z (1.645 + 1.645: a neutral arm then passes the test
#: with at least 0.95).
NOISE_Z = 3.29
#: fa headroom stop (i): the control's pooled cover recall below 2M = 0.118, registered as 0.12 (Fable review M1).
FA_FLOOR_COVER = 0.12
#: fa headroom stop (ii): polarity is gated only when each A run covers >= NEG_MIN negated facts, >= NEG_ACC_MIN right.
NEG_MIN = 15
NEG_ACC_MIN = 0.80
#: Fable review M2: the SE-gated FAIL arm. NOT ADOPTED: under the between-prompt neutral it did not lift P(PASS) (0.957
#: either way at d 0.04) and it turned the metric known-worse cases into NO READING (P(FAIL) 0.003-0.04 for modality /
#: polarity; b3/probes/p02_c4_sim-gate1-*.out). Kept as a switch for the record; the card registers False.
SE_GATED_FAIL = False
#: Fable review M2, the named alternative (adopted): zh modality accuracy is REPORT-ONLY (84 claims, ~40 matched: its
#: between-prompt swaps alone fail a neutral B; the gate-0 neutral's zh FAILs were all on this test).
REPORT_ONLY_TESTS: frozenset[tuple[str, int]] = frozenset({("zh", 1)})
#: A leg stops (NO READING) when more than this share of its items errored in any run.
STOP_ERROR_SHARE = 0.02

PASS, FAIL, NO_READING = "PASS", "FAIL", "NO READING"


def se_card(leg: str, d: float = 0.10) -> float:
    """The planning SE of Rev 0.2 (``sqrt(d / n)``); kept for the record and the simulation's planted regressions."""
    return math.sqrt(d / N_CARD[leg])


def margin_for(leg: str, which: int) -> float:
    """The registered margin of test (leg, metric ``which``): 0 = f1 / cover recall, 1 = modality / polarity."""
    if which == 1 and leg in MODALITY_MARGINS:
        return MODALITY_MARGINS[leg]
    return PLANNED_MARGINS[leg]


def se_for(leg: str, which: int, d: float = 0.10) -> float:
    """The planning SE of test (leg, which): on matched claims for en / ru modality (D-200), else ``se_card``."""
    if which == 1 and leg in N_MATCHED:
        return math.sqrt(d / N_MATCHED[leg])
    return se_card(leg, d)


@dataclass
class LegRuns:
    """One leg's four runs (control twice, treatment twice) as item tallies, plus the leg's voids and errors."""

    leg: str
    control: tuple[Sequence[Tally], Sequence[Tally]]
    treatment: tuple[Sequence[Tally], Sequence[Tally]] | None
    items: int
    voids: list[str] = field(default_factory=list)
    #: errored items per run, in the order control 1, control 2, treatment 1, treatment 2
    errors: tuple[int, ...] = (0, 0, 0, 0)


def measured_noise(
    lr: LegRuns, which: int, *, name: str, n_boot: int | None = None
) -> dict[str, Any]:
    """The test's measured SE for one metric, from the two CONTROL runs only (read before the treatment is scored)."""
    kw: dict[str, Any] = {} if n_boot is None else {"n_boot": n_boot}
    aa = bootstrap(
        lr.leg, which, [lr.control[0]], [lr.control[1]], name=f"{name}/{lr.leg}/AA/{which}", **kw
    )
    se = None if aa["se"] is None else float(aa["se"]) / math.sqrt(2.0)
    margin = margin_for(lr.leg, which)
    return {
        "metric": aa["metric"],
        "se_AA": aa["se"],
        "delta_AA": aa["delta"],
        "se_test": se,
        "margin": margin,
        "noise_ceiling": margin / NOISE_Z,
    }


def headroom(lr: LegRuns) -> dict[str, Any]:
    """The fa leg's headroom stops (Fable review M1), read on the CONTROL runs before the treatment is scored.

    (i) Pooled cover recall of A below ``FA_FLOOR_COVER`` (2M): the fa leg reads NO READING, "control at the floor";
    it is not re-run and goes to the owner. (ii) Polarity is gated only when A covers at least ``NEG_MIN`` negated facts
    per run and gets at least ``NEG_ACC_MIN`` of them right; otherwise the polarity bar is report-only for this sitting
    and the fa leg is decided on cover recall, stated on the verdict line."""
    if lr.leg != "fa":
        return {"floor": False, "polarity_gated": True}
    pooled_a = [t for run in lr.control for t in run]
    m = sum(t.matched for t in pooled_a)
    g = sum(t.n_gold for t in pooled_a)
    cover = (m / g) if g else 0.0
    per_run = [(sum(t.neg_matched for t in run), sum(t.neg_ok for t in run)) for run in lr.control]
    gated = all(nm >= NEG_MIN and (no / nm if nm else 0.0) >= NEG_ACC_MIN for nm, no in per_run)
    return {
        "floor": cover < FA_FLOOR_COVER,
        "control_cover_recall": cover,
        "control_negated_covered": [nm for nm, _ in per_run],
        "control_negated_right": [no for _, no in per_run],
        "polarity_gated": gated,
    }


def _test_outcome(lb: float | None, se: float | None, margin: float) -> str | None:
    """PASS / FAIL / NO READING of one bar test. With ``SE_GATED_FAIL`` a test FAILS when LB95 <= -M and the bootstrap
    SE of B - A is at most M/3.29; with a larger SE it reads NO READING (Fable review M2, adopted on the C4 reading)."""
    if lb is None:
        return None
    if lb > -margin:
        return PASS
    if SE_GATED_FAIL and (se is None or se > margin / NOISE_Z):
        return NO_READING
    return FAIL


def decide_leg(lr: LegRuns, *, name: str, n_boot: int | None = None) -> dict[str, Any]:
    leg = lr.leg
    out: dict[str, Any] = {"leg": leg, "verdict": NO_READING, "reasons": [], "tests": []}
    if lr.voids:
        out["reasons"].extend(lr.voids)
        return out
    worst = max(lr.errors) if lr.errors else 0
    if lr.items and worst / lr.items > STOP_ERROR_SHARE:
        out["reasons"].append(
            f"{worst} of {lr.items} items errored in a run (> {STOP_ERROR_SHARE:.0%}): the leg stops, nothing scored"
        )
        return out
    out["d_AA"] = discordance(lr.control[0], lr.control[1])
    room = headroom(lr)
    out["headroom"] = room
    if room["floor"]:
        out["reasons"].append(
            f"control at the floor: pooled cover recall of A {room['control_cover_recall']:.4f} < {FA_FLOOR_COVER} (2M); "
            "not re-run, to the owner"
        )
        return out
    gated = (
        (leg, 0) not in REPORT_ONLY_TESTS,
        bool(room["polarity_gated"]) and (leg, 1) not in REPORT_ONLY_TESTS,
    )
    margins = [measured_noise(lr, w, name=name, n_boot=n_boot) for w in (0, 1)]
    out["margins"] = margins
    for w, m in zip((0, 1), margins, strict=True):
        if not gated[w]:
            continue
        if m["se_test"] is None:
            out["reasons"].append(
                f"{m['metric']}: no reading in the control runs (no matched claim)"
            )
        elif m["se_test"] > m["noise_ceiling"]:
            out["reasons"].append(
                f"{m['metric']}: measured test SE {m['se_test']:.4f} > M/{NOISE_Z} = {m['noise_ceiling']:.4f}: "
                "noise above plan, re-size"
            )
    if out["reasons"]:
        return out
    if lr.treatment is None:
        out["reasons"].append("the treatment runs are missing")
        return out
    kw: dict[str, Any] = {} if n_boot is None else {"n_boot": n_boot}
    for which, m in zip((0, 1), margins, strict=True):
        bs = bootstrap(
            leg, which, list(lr.control), list(lr.treatment), name=f"{name}/{leg}/BA/{which}", **kw
        )
        bs["margin"] = m["margin"]
        # D-187 minor: the control's own run-to-run movement against the margin, printed beside each test
        bs["abs_delta_AA_over_M"] = (
            abs(float(m["delta_AA"])) / float(m["margin"]) if m["delta_AA"] is not None else None
        )
        bs["gated"] = gated[which]
        bs["outcome"] = _test_outcome(bs["lb95"], bs["se"], float(m["margin"]))
        bs["passes"] = None if bs["outcome"] is None else bs["outcome"] == PASS
        out["tests"].append(bs)
    out["d_BA"] = [discordance(lr.control[r], lr.treatment[r]) for r in (0, 1)]
    if not gated[1]:
        out["note"] = (
            "polarity is report-only this sitting (headroom stop (ii)): the fa leg is decided on cover recall"
        )
    live = [t for t in out["tests"] if t["gated"]]
    outcomes = [t["outcome"] for t in live]
    # a failed bar decides, even when the other metric has nothing to read (B extracts nothing)
    if FAIL in outcomes:
        out["verdict"] = FAIL
    elif any(o is None for o in outcomes):
        out["reasons"].append("a metric is undefined on the treatment runs")
    elif NO_READING in outcomes:
        out["verdict"] = NO_READING
        out["reasons"].append(
            "a test's lower bound is below -M with its SE above M/3.29 (SE-gated FAIL)"
        )
    else:
        out["verdict"] = PASS
    return out


def decide(legs: Mapping[str, LegRuns], *, name: str, n_boot: int | None = None) -> dict[str, Any]:
    """The whole verdict over the gated legs; report-only legs get their metrics only."""
    per_leg: dict[str, Any] = {}
    for leg in GATED_LEGS:
        if leg not in legs:
            per_leg[leg] = {"leg": leg, "verdict": NO_READING, "reasons": ["the leg was not run"]}
        else:
            per_leg[leg] = decide_leg(legs[leg], name=name, n_boot=n_boot)
    report_only: dict[str, Any] = {}
    for leg, lr in legs.items():
        if leg in GATED_LEGS:
            continue
        first, second = metric_names(leg)
        report_only[leg] = {
            "control": [leg_metrics(leg, t) for t in lr.control],
            "treatment": [leg_metrics(leg, t) for t in lr.treatment] if lr.treatment else None,
            "metrics": [first, second],
        }
    verdicts = [per_leg[leg]["verdict"] for leg in GATED_LEGS]
    if FAIL in verdicts:
        whole = FAIL
    elif NO_READING in verdicts:
        whole = NO_READING
    else:
        whole = PASS
    return {"verdict": whole, "legs": per_leg, "report_only": report_only}


#: D-206: as the D2 gate (the D-200 zero-call fallback), a0a is read on the kit's bar legs only; fa is report-only there
D2_GATE_LEGS = ("en", "ru", "zh")


def d2_gate_verdict(legs: Mapping[str, Mapping[str, Any]]) -> str:
    """FAIL when one of en / ru / zh FAILs, else NO READING when one reads NO READING (or is absent), else PASS."""
    vs = [str((legs.get(leg) or {}).get("verdict", NO_READING)) for leg in D2_GATE_LEGS]
    if FAIL in vs:
        return FAIL
    if NO_READING in vs:
        return NO_READING
    return PASS
