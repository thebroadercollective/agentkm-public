"""Exact binomial arithmetic of the kit (stdlib only): tails, Clopper-Pearson bounds and the written look-alike n of
KIT-PLAN r1 section 6. The proof of SENS.01 is eval/tools/sensproof's, never this module's; these are SIZING and the
printed intervals."""

from __future__ import annotations

from math import comb


def pmf(k: int, n: int, p: float) -> float:
    return comb(n, k) * p**k * (1.0 - p) ** (n - k)


def cdf(k: int, n: int, p: float) -> float:
    """P(X <= k), X ~ Binomial(n, p)."""
    if k < 0:
        return 0.0
    if k >= n:
        return 1.0
    return min(1.0, sum(pmf(i, n, p) for i in range(k + 1)))


def sf(k: int, n: int, p: float) -> float:
    """P(X >= k)."""
    return max(0.0, 1.0 - cdf(k - 1, n, p))


def _bisect(f, want: float, rising: bool) -> float:
    lo, hi = 0.0, 1.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if (f(mid) < want) == rising:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def cp_lower(k: int, n: int, alpha: float) -> float:
    """The Clopper-Pearson lower bound at one-sided level ``alpha``: the p with P(X >= k | p) = alpha."""
    if n <= 0 or k <= 0:
        return 0.0
    return _bisect(lambda p: sf(k, n, p), alpha, True)


def cp_upper(k: int, n: int, alpha: float) -> float:
    """The Clopper-Pearson upper bound at one-sided level ``alpha``: the p with P(X <= k | p) = alpha."""
    if n <= 0:
        return 1.0
    if k >= n:
        return 1.0
    return _bisect(lambda p: cdf(k, n, p), alpha, False)


def cp95(k: int, n: int) -> tuple[float, float]:
    """The exact two-sided 95 % interval (PREREG 5)."""
    if n <= 0:
        return (0.0, 1.0)
    return (cp_lower(k, n, 0.025), cp_upper(k, n, 0.025))


def written_n(e: float, floor: int, *, want: float = 0.95, n_max: int = 5_000) -> int | None:
    """KIT-PLAN 6: the smallest W with P(Binomial(W, e) >= floor) >= ``want``; None when ``e`` is 0 (no reached unit:
    the class is printed on its own line and put to the owner) or W would pass ``n_max``."""
    if e <= 0.0:
        return None
    w = floor
    while w <= n_max:
        if sf(floor, w, e) >= want:
            return w
        w += 1
    return None


def pct(k: int, n: int) -> str:
    """'k/n (lo-hi %)' with the exact 95 % interval, integers only (byte-stable)."""
    if not n:
        return "0/0"
    lo, hi = cp95(k, n)
    return f"{k}/{n} ({100 * lo:.1f}-{100 * hi:.1f} %)"
