"""Bootstrap statistics for kmeval (DESIGN §8.4). Pure functions, numpy, FIXED seeds.

Determinism contract: every function here is a pure function of its inputs and its ``seed``. Inputs
keyed by unit id are ordered by sorted unit id before resampling, so a dict's insertion order never
changes a result (byte-determinism is tested). Resample indices are drawn in fixed-size chunks from
``numpy.random.default_rng(seed)``, so the same (inputs, n, seed) always gives the same floats.

Confidence intervals are 95% percentile intervals (2.5th / 97.5th percentile, numpy's default
"linear" method) of the resampled statistic.

Cluster bootstrap (DESIGN §4.4a): :func:`bootstrap_mean`, :func:`paired_bootstrap_delta` and
:func:`noise_floor` take an optional ``clusters`` mapping ``{unit_id: cluster_id}``. When given, the
resampling unit is the CLUSTER (sorted cluster id order): each resample draws as many clusters as
there are, with replacement, and the statistic is the mean over every unit of the drawn clusters
(sum of unit values / number of units: the ratio estimator of the unit mean). The point estimate is
unchanged (the plain unit mean). Every resampled unit must have a cluster. Units that are
correlated within a cluster (the chunks of one extract batch) are so not treated as independent.
With every unit in its own cluster the result equals the unit bootstrap up to float rounding.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from statistics import NormalDist
from typing import TypeVar

import numpy as np
from numpy.typing import NDArray

from kmeval.registry import AGG_LANGUAGES, LANGUAGES

DEFAULT_SEED = 1390
DEFAULT_RESAMPLES = 10_000
_CHUNK = 1_000  # resample rows drawn per rng call (fixed: part of the determinism contract)

T = TypeVar("T")


def _as_array(values: Sequence[float] | Mapping[str, float]) -> NDArray[np.float64]:
    if isinstance(values, Mapping):
        values = [float(values[k]) for k in sorted(values)]
    arr = np.asarray(list(values), dtype=np.float64)
    if arr.ndim != 1:
        raise ValueError("values must be one-dimensional")
    if not np.all(np.isfinite(arr)):
        raise ValueError("values must be finite")
    return arr


def resample_means(x: NDArray[np.float64], n: int, seed: int) -> NDArray[np.float64]:
    """``n`` bootstrap means of ``x`` (resampling with replacement, same size)."""
    m = len(x)
    if m == 0:
        raise ValueError("cannot bootstrap an empty sample")
    if n <= 0:
        raise ValueError("n must be positive")
    rng = np.random.default_rng(seed)
    out = np.empty(n, dtype=np.float64)
    for start in range(0, n, _CHUNK):
        k = min(_CHUNK, n - start)
        idx = rng.integers(0, m, size=(k, m))
        out[start : start + k] = x[idx].mean(axis=1)
    return out


def resample_cluster_means(
    sums: NDArray[np.float64], counts: NDArray[np.float64], n: int, seed: int
) -> NDArray[np.float64]:
    """``n`` cluster-bootstrap means: per resample, draw ``len(sums)`` clusters with replacement and
    return (sum of their unit sums) / (sum of their unit counts)."""
    g = len(sums)
    if g == 0:
        raise ValueError("cannot bootstrap an empty sample")
    if n <= 0:
        raise ValueError("n must be positive")
    rng = np.random.default_rng(seed)
    out = np.empty(n, dtype=np.float64)
    for start in range(0, n, _CHUNK):
        k = min(_CHUNK, n - start)
        idx = rng.integers(0, g, size=(k, g))
        out[start : start + k] = sums[idx].sum(axis=1) / counts[idx].sum(axis=1)
    return out


def cluster_arrays(
    unit_ids: Sequence[str], values: NDArray[np.float64], clusters: Mapping[str, str]
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Per-cluster (sum of values, number of units), in sorted cluster-id order. ``unit_ids[i]`` is
    the unit of ``values[i]``; a unit without a cluster raises ``ValueError``."""
    sums: dict[str, float] = {}
    counts: dict[str, int] = {}
    for u, v in zip(unit_ids, values, strict=True):
        c = clusters.get(u)
        if c is None:
            raise ValueError(f"unit {u!r} has no cluster")
        sums[c] = sums.get(c, 0.0) + float(v)
        counts[c] = counts.get(c, 0) + 1
    keys = sorted(sums)
    return (
        np.asarray([sums[k] for k in keys], dtype=np.float64),
        np.asarray([counts[k] for k in keys], dtype=np.float64),
    )


def _resample(
    unit_ids: Sequence[str],
    x: NDArray[np.float64],
    n: int,
    seed: int,
    clusters: Mapping[str, str] | None,
) -> NDArray[np.float64]:
    if clusters is None:
        return resample_means(x, n, seed)
    sums, counts = cluster_arrays(unit_ids, x, clusters)
    return resample_cluster_means(sums, counts, n, seed)


def _ci(dist: NDArray[np.float64]) -> tuple[float, float]:
    lo, hi = np.percentile(dist, [2.5, 97.5])
    return float(lo), float(hi)


def bootstrap_mean(
    values: Sequence[float] | Mapping[str, float],
    n: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
    clusters: Mapping[str, str] | None = None,
) -> tuple[float, float, float]:
    """``(mean, lo, hi)``: the sample mean and its 95% percentile-bootstrap interval.

    ``values`` is a sequence (resampled in the given order) or a ``{unit_id: value}`` mapping
    (resampled in sorted-unit-id order). Raises ``ValueError`` on an empty or non-finite sample.
    ``clusters`` (``{unit_id: cluster_id}``, mapping ``values`` only) switches to the cluster
    bootstrap (module doc).
    """
    x = _as_array(values)
    if clusters is not None:
        if not isinstance(values, Mapping):
            raise ValueError("clusters need values keyed by unit id")
        dist = _resample(sorted(values), x, n, seed, clusters)
    else:
        dist = resample_means(x, n, seed)
    lo, hi = _ci(dist)
    return float(x.mean()), lo, hi


class UnitSetMismatch(ValueError):
    """Two runs' unit sets differ by more than the allowed tolerance (the comparison is refused)."""

    def __init__(self, only_a: Sequence[str], only_b: Sequence[str], fraction: float, tolerance: float):
        self.only_a = tuple(only_a)
        self.only_b = tuple(only_b)
        self.fraction = fraction
        self.tolerance = tolerance
        super().__init__(
            f"unit sets differ: {len(self.only_a)} only in A, {len(self.only_b)} only in B "
            f"({fraction:.3f} of the union > tolerance {tolerance:.3f})"
        )


@dataclass(frozen=True)
class PairedDelta:
    """Mean of per-unit (A - B) over the shared units, with its 95% paired-bootstrap interval."""

    delta: float
    lo: float
    hi: float
    n: int
    only_a: tuple[str, ...] = field(default_factory=tuple)
    only_b: tuple[str, ...] = field(default_factory=tuple)


def _paired_diffs_ids(
    a_by_unit: Mapping[str, float], b_by_unit: Mapping[str, float], tolerance: float
) -> tuple[NDArray[np.float64], tuple[str, ...], tuple[str, ...], list[str]]:
    d, only_a, only_b = _paired_diffs(a_by_unit, b_by_unit, tolerance)
    return d, only_a, only_b, sorted(set(a_by_unit) & set(b_by_unit))


def _paired_diffs(
    a_by_unit: Mapping[str, float], b_by_unit: Mapping[str, float], tolerance: float
) -> tuple[NDArray[np.float64], tuple[str, ...], tuple[str, ...]]:
    ka, kb = set(a_by_unit), set(b_by_unit)
    shared = sorted(ka & kb)
    only_a = tuple(sorted(ka - kb))
    only_b = tuple(sorted(kb - ka))
    union = len(ka | kb)
    fraction = (len(only_a) + len(only_b)) / union if union else 0.0
    if not shared or fraction > tolerance:
        raise UnitSetMismatch(only_a, only_b, fraction if shared else 1.0, tolerance)
    d = np.asarray([float(a_by_unit[u]) - float(b_by_unit[u]) for u in shared], dtype=np.float64)
    if not np.all(np.isfinite(d)):
        raise ValueError("per-unit scores must be finite")
    return d, only_a, only_b


def paired_bootstrap_delta(
    a_by_unit: Mapping[str, float],
    b_by_unit: Mapping[str, float],
    n: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
    tolerance: float = 0.0,
    clusters: Mapping[str, str] | None = None,
) -> PairedDelta:
    """Paired bootstrap of mean(A - B) over the INTERSECTION of unit ids.

    ``tolerance`` is the largest allowed share of the unit union that is present on one side only;
    beyond it (or with no shared unit) :class:`UnitSetMismatch` is raised and carries the report.
    ``clusters`` (``{unit_id: cluster_id}``) resamples clusters of shared units instead of units.
    """
    d, only_a, only_b, shared = _paired_diffs_ids(a_by_unit, b_by_unit, tolerance)
    dist = _resample(shared, d, n, seed, clusters)
    lo, hi = _ci(dist)
    return PairedDelta(float(d.mean()), lo, hi, len(d), only_a, only_b)


@dataclass(frozen=True)
class NoiseFloor:
    """95th percentile of |Δ mean| between two replicates of one model, with a 95% interval."""

    value: float
    lo: float
    hi: float
    n: int


def noise_floor(
    rep1_by_unit: Mapping[str, float],
    rep2_by_unit: Mapping[str, float],
    n: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
    n_outer: int = 200,
    n_inner: int = 1_000,
    tolerance: float = 0.0,
    clusters: Mapping[str, str] | None = None,
) -> NoiseFloor:
    """The noise floor (DESIGN §8.4, r1-m18) from two replicate runs of the SAME model.

    ``value`` = the 95th percentile of |mean(rep1 - rep2)| over ``n`` paired bootstrap resamples of
    the shared units. Its interval comes from a nested bootstrap: ``n_outer`` outer resamples of the
    units, each giving the 95th percentile of ``n_inner`` inner resamples; ``lo``/``hi`` are the
    2.5th / 97.5th percentiles of those outer values.

    ``clusters`` (``{unit_id: cluster_id}``) makes both levels resample clusters of shared units.
    """
    d, _, _, shared = _paired_diffs_ids(rep1_by_unit, rep2_by_unit, tolerance)
    m = len(d)
    rng = np.random.default_rng(seed + 1)
    outer = np.empty(n_outer, dtype=np.float64)
    if clusters is None:
        value = float(np.percentile(np.abs(resample_means(d, n, seed)), 95))
        for i in range(n_outer):
            d_o = d[rng.integers(0, m, size=m)]
            outer[i] = np.percentile(np.abs(resample_means(d_o, n_inner, seed + 2 + i)), 95)
    else:
        sums, counts = cluster_arrays(shared, d, clusters)
        value = float(np.percentile(np.abs(resample_cluster_means(sums, counts, n, seed)), 95))
        g = len(sums)
        for i in range(n_outer):
            pick = rng.integers(0, g, size=g)
            outer[i] = np.percentile(
                np.abs(resample_cluster_means(sums[pick], counts[pick], n_inner, seed + 2 + i)), 95
            )
    lo, hi = _ci(outer)
    return NoiseFloor(value, lo, hi, m)


# ---------------------------------------------------------------------------------------------- MDD


def mdd(paired_sd: float, n: int, alpha: float = 0.05, power: float = 0.8) -> float:
    """Minimum detectable difference, normal approximation, two-sided test.

    MDD = (z_{1-alpha/2} + z_{power}) * paired_sd / sqrt(n), where ``paired_sd`` is the standard
    deviation of the per-unit paired differences and ``n`` the number of paired units. At alpha 0.05
    and power 0.8 the multiplier is 1.960 + 0.842 = 2.802.
    """
    if n <= 0:
        raise ValueError("n must be positive")
    if paired_sd < 0:
        raise ValueError("paired_sd must be >= 0")
    z = NormalDist()
    return (z.inv_cdf(1 - alpha / 2) + z.inv_cdf(power)) * paired_sd / math.sqrt(n)


def paired_sd(a_by_unit: Mapping[str, float], b_by_unit: Mapping[str, float]) -> float:
    """Sample SD (ddof 1) of per-unit (A - B) over the shared units (0.0 for fewer than 2 units)."""
    d, _, _ = _paired_diffs(a_by_unit, b_by_unit, 1.0)
    return float(np.std(d, ddof=1)) if len(d) > 1 else 0.0


# ---------------------------------------------------------------------------------------------- misc


def wilson(k: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    """Wilson score interval for k successes of n (95% by default). ``(0.0, 0.0)`` when n == 0."""
    if n <= 0:
        return 0.0, 0.0
    if not 0 <= k <= n:
        raise ValueError("need 0 <= k <= n")
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, centre - half), min(1.0, centre + half)


def aggregate_by_language(
    items: Iterable[T],
    language: Callable[[T], str],
    fn: Callable[[list[T]], float | None],
) -> dict[str, float | None]:
    """``{en, ru, zh, all: fn(items of that language)}``; a language with no item gets None.

    ``all`` is ``fn`` over every item (including any item outside en/ru/zh).
    """
    every = list(items)
    out: dict[str, float | None] = {}
    for lang in LANGUAGES:
        sub = [x for x in every if language(x) == lang]
        out[lang] = fn(sub) if sub else None
    out["all"] = fn(every) if every else None
    assert set(out) == set(AGG_LANGUAGES)
    return out


def mean_or_none(values: Iterable[float | None]) -> float | None:
    """Mean of the non-None values; None when there is none."""
    xs = [float(v) for v in values if v is not None]
    return sum(xs) / len(xs) if xs else None
