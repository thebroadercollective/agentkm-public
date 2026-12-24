"""kmeval.stats: bootstrap, paired delta, noise floor, MDD, verdicts, utility, Wilson."""

from __future__ import annotations

import math
import random

import pytest

from kmeval.judge import judge_canary_accuracy
from kmeval.stats import (
    NoiseFloor,
    UnitSetMismatch,
    aggregate_by_language,
    bootstrap_mean,
    disqualifier_tokens,
    mdd,
    mean_or_none,
    noise_floor,
    paired_bootstrap_delta,
    paired_sd,
    sentence,
    utility,
    verdict,
    wilson,
)


def _scores(n: int, seed: int, shift: float = 0.0) -> dict[str, float]:
    rnd = random.Random(seed)
    return {f"u{k:03d}": min(1.0, max(0.0, rnd.random() * 0.8 + shift)) for k in range(n)}


def test_bootstrap_mean_basic_and_deterministic() -> None:
    xs = _scores(80, 1)
    m, lo, hi = bootstrap_mean(xs, n=2000, seed=7)
    assert m == pytest.approx(sum(xs.values()) / len(xs))
    assert lo < m < hi
    assert bootstrap_mean(xs, n=2000, seed=7) == (m, lo, hi)
    # dict insertion order never matters
    rev = dict(reversed(list(xs.items())))
    assert bootstrap_mean(rev, n=2000, seed=7) == (m, lo, hi)
    assert bootstrap_mean(xs, n=2000, seed=8) != (m, lo, hi)
    assert bootstrap_mean([0.5] * 10, n=100) == (0.5, 0.5, 0.5)
    with pytest.raises(ValueError):
        bootstrap_mean([])
    with pytest.raises(ValueError):
        bootstrap_mean([1.0, math.nan])


def test_bootstrap_chunking_is_seed_stable() -> None:
    # n spanning several fixed-size chunks gives byte-identical output across calls
    xs = _scores(30, 2)
    a = bootstrap_mean(xs, n=3_500, seed=1)
    b = bootstrap_mean(xs, n=3_500, seed=1)
    assert repr(a) == repr(b)


def test_paired_identical_is_zero_and_no_difference() -> None:
    a = _scores(100, 3)
    pd = paired_bootstrap_delta(a, dict(a))
    assert (pd.delta, pd.lo, pd.hi, pd.n) == (0.0, 0.0, 0.0, 100)
    assert verdict(pd.delta, pd.lo, pd.hi, 0.02, 0.05) == "no_difference"
    assert verdict(pd.delta, pd.lo, pd.hi, None, None) == "no_difference"


@pytest.mark.parametrize("seed", [0, 1, 2, 3, 4])
def test_property_identical_inputs_random(seed: int) -> None:
    rnd = random.Random(seed)
    n = rnd.randint(1, 60)
    a = {f"x{k}": rnd.uniform(-10, 1) for k in range(n)}
    pd = paired_bootstrap_delta(a, a, n=500, seed=seed)
    assert pd.delta == 0.0 and pd.lo == 0.0 and pd.hi == 0.0
    assert verdict(pd.delta, pd.lo, pd.hi, None, None) == "no_difference"


def test_paired_detects_shift_and_is_deterministic() -> None:
    b = _scores(120, 4)
    a = {k: v + 0.1 for k, v in b.items()}
    pd = paired_bootstrap_delta(a, b, n=2000, seed=5)
    assert pd.delta == pytest.approx(0.1)
    assert pd.lo > 0
    assert verdict(pd.delta, pd.lo, pd.hi, 0.02, 0.05) == "better"
    assert verdict(-pd.delta, -pd.hi, -pd.lo, 0.02, 0.05) == "worse"
    assert verdict(pd.delta, pd.lo, pd.hi, 0.2, 0.05) == "no_difference"  # below the noise floor
    assert repr(paired_bootstrap_delta(a, b, n=2000, seed=5)) == repr(pd)


def test_paired_unit_mismatch_refused_with_report() -> None:
    a = {"u1": 1.0, "u2": 0.0, "u3": 1.0}
    b = {"u1": 1.0, "u2": 0.0, "u4": 1.0}
    with pytest.raises(UnitSetMismatch) as e:
        paired_bootstrap_delta(a, b)
    assert e.value.only_a == ("u3",) and e.value.only_b == ("u4",)
    assert e.value.fraction == pytest.approx(0.5)
    pd = paired_bootstrap_delta(a, b, n=100, tolerance=0.5)
    assert pd.n == 2 and pd.only_a == ("u3",)
    with pytest.raises(UnitSetMismatch):
        paired_bootstrap_delta({"a": 1.0}, {"b": 1.0}, tolerance=1.0)  # nothing shared


def test_noise_floor() -> None:
    r1 = _scores(60, 5)
    nf = noise_floor(r1, dict(r1), n=500, n_outer=20, n_inner=100)
    assert nf == NoiseFloor(0.0, 0.0, 0.0, 60)
    rnd = random.Random(9)
    r2 = {k: v + rnd.uniform(-0.05, 0.05) for k, v in r1.items()}
    nf2 = noise_floor(r1, r2, n=2000, n_outer=40, n_inner=200)
    assert nf2.value > 0 and nf2.lo <= nf2.value * 1.5 and nf2.hi >= nf2.lo
    assert noise_floor(r1, r2, n=2000, n_outer=40, n_inner=200) == nf2


def test_mdd_normal() -> None:
    assert mdd(0.3, 100) == pytest.approx((1.959964 + 0.841621) * 0.03, rel=1e-5)
    assert mdd(0.0, 10) == 0.0
    with pytest.raises(ValueError):
        mdd(0.1, 0)
    r1 = _scores(200, 6)
    assert paired_sd(r1, r1) == 0.0


def test_wilson_and_canary() -> None:
    lo, hi = wilson(40, 40)
    assert lo == pytest.approx(0.9124, abs=1e-3) and hi == 1.0
    assert wilson(0, 0) == (0.0, 0.0)
    acc, lo, hi, n, ok = judge_canary_accuracy([True] * 40)
    assert (acc, n, ok) == (1.0, 40, True)
    acc, lo, hi, n, ok = judge_canary_accuracy([True] * 36 + [False] * 4)  # 0.9: lo ~ 0.77
    assert acc == 0.9 and lo < 0.85 and not ok
    assert judge_canary_accuracy([]) == (0.0, 0.0, 0.0, 0, False)


def test_utility_table() -> None:
    assert utility("merge", "accept") == 1.0
    assert utility("reject", "reject") == 1.0
    assert utility("abstain", "accept") == 0.0
    assert utility("reject", "accept") == -3.0
    assert utility("merge", "reject") == -10.0
    for d in ("merge", "reject", "abstain"):
        assert utility(d, "unsure") == 0.0


def test_verdict_direction_and_disqualified() -> None:
    assert verdict(0.1, 0.05, 0.15, None, None) == "better"
    assert verdict(0.1, 0.05, 0.15, None, None, direction="lower") == "worse"
    assert verdict(-0.1, -0.15, -0.05, None, None, direction="lower") == "better"
    assert verdict(0.1, 0.05, 0.15, None, None, disqualified_a=["A-FM ×2"]) == "disqualified"
    assert verdict(0.1, 0.05, 0.15, None, None, disqualified_b=["A-FM ×1"]) == "disqualified"


def test_sentence_contract_example() -> None:
    s = sentence("better", "Model A", "Model B", "km-generate", "Answer Quality", "score100",
                 7.4, 3.1, 11.8, 2.0, 5.5)  # fmt: skip
    assert (
        s == "Model A is better for km-generate: +7.4 [3.1, 11.8] Answer Quality; noise floor 2.0; MDD 5.5."
    )
    s = sentence(
        "no_difference", "A", "B", "generate", "Answer Quality", "score100", 0.4, -1.2, 2.0, None, None
    )
    assert s == (
        "No difference detected between A and B for km-generate: +0.4 [-1.2, 2.0] Answer Quality; "
        "noise floor not calibrated; MDD not calibrated."
    )
    s = sentence(
        "no_difference", "A", "B", "generate", "Answer Quality", "score100", 0.0, -1.0, 1.0, 2.0, 5.0
    )
    assert s.endswith("+0.0 [-1.0, 1.0] Answer Quality; noise floor 2.0; this pack can detect >= 5.0 (MDD).")
    s = sentence("worse", "A", "B", "generate", "Answer Quality", "score100", -6.0, -9.0, -3.0, 2.0, 5.0,
                 language="ru")  # fmt: skip
    assert (
        s == "A is worse for km-generate in Russian: -6.0 [-9.0, -3.0] Answer Quality; "
        "noise floor 2.0; MDD 5.0."
    )
    # pct values are 0..1 fractions: printed as percentage points
    assert "+5.0 [1.0, 9.0]" in sentence(
        "better", "A", "B", "extract", "X", "pct", 0.05, 0.01, 0.09, None, None
    )
    s = sentence(
        "worse", "A", "B", "adjudication", "Adjudication Utility", "utility", -0.1, -0.2, -0.03, 0.01, 0.04
    )
    assert (
        s == "A is worse for km-adjudication: -0.10 [-0.20, -0.03] Adjudication Utility; "
        "noise floor 0.01; MDD 0.04."
    )
    s = sentence("disqualified", "A", "B", "adjudication", "Adjudication Utility", "utility", 0.1, 0.0, 0.2,
                 None, None, disqualifier_tokens({"A-FM": 2}))  # fmt: skip
    assert s == "A is disqualified for km-adjudication: A-FM ×2."


def test_aggregate_helpers() -> None:
    items = [("en", 1.0), ("en", 0.0), ("ru", 0.5)]
    out = aggregate_by_language(items, lambda x: x[0], lambda xs: mean_or_none(v for _, v in xs))
    assert out == {"en": 0.5, "ru": 0.5, "zh": None, "all": 0.5}
    assert mean_or_none([None, None]) is None
