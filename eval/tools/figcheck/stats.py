"""The estimand, the census verdict rule and the decisiveness simulation (PREREG P4/P5/P6).

Delta = miss_FIG - miss_TXT' (TXT re-weighted to the FIG arm's document mix); Delta_c = Delta / s. se_m = the census measurement
error (FIG binomial term, included for conservatism, + the re-weighted TXT per-document binomial terms) / s. The simulation is the
plan's q08 model with review r2 MINOR-1 folded (the TXT comparator is REGENERATED per replicate) and MINOR-2 (+0.14 world).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

SUP, AGAINST = 0.085, 0.10
LIFTS = (0.0, 0.02, 0.10, 0.14, 0.20)
K_DOCS = (1.0, 0.3)
VARIANTS = (("base", 0.0), ("s_minus_0.10", 0.10))
REPS = 2000
SEED = 20261011
P_CORRECT, P_WRONG = 0.80, 0.05
#: PREREG-v2 V7: 10,000 replicates and a pinned margin under the LANE-RULES 9b bars
V2_REPS = 10000
V2_P_CORRECT, V2_P_WRONG = 0.85, 0.04
#: PREREG-v2 V8 (c): the projection's seed
V2_PROJECTION_SEED = 20261012
#: PREREG-v3 V7-v3: 20,000 replicates; the LANE-RULES 9b bars moved inward by V3_MC_Z Monte-Carlo standard errors
V3_REPS = 20000
V3_MC_Z = 3.0


def verdict(delta_c: float, se: float) -> str:
    if delta_c + 1.96 * se <= SUP:
        return "SUPPORTS"
    if delta_c - 1.645 * se > AGAINST:
        return "AGAINST"
    return "INCONCLUSIVE"


def verdict_v3(delta_c: float, se_m: float, se_c: float) -> str:
    """PREREG-v3 V6-v3, ASYMMETRIC: SUPPORTS iff delta_c + 1.96 max(se_m, se_c) <= 0.085 (an undefined se_c never licenses
    SUPPORTS); AGAINST iff delta_c - 1.645 se_m > 0.10 (as v1/v2); else INCONCLUSIVE."""
    se_up = max(se_m, se_c) if math.isfinite(se_c) else math.inf
    if delta_c + 1.96 * se_up <= SUP:
        return "SUPPORTS"
    if delta_c - 1.645 * se_m > AGAINST:
        return "AGAINST"
    return "INCONCLUSIVE"


def mc_margin_bars(
    reps: int, p_correct: float = P_CORRECT, p_wrong: float = P_WRONG, z: float = V3_MC_Z
) -> tuple[float, float]:
    """PREREG-v3 V7-v3: the 9b bars moved inward by z Monte-Carlo standard errors at `reps` replicates."""
    return (
        p_correct + z * math.sqrt(p_correct * (1 - p_correct) / reps),
        p_wrong - z * math.sqrt(p_wrong * (1 - p_wrong) / reps),
    )


@dataclass(frozen=True)
class Estimate:
    n: int
    fig_rate: float
    txt_rw: float
    delta: float
    se_cluster: float
    se_m: float


def estimate(
    fig_doc: np.ndarray, miss: np.ndarray, txt_rate: np.ndarray, txt_n: np.ndarray, n_docs: int
) -> Estimate:
    n = np.bincount(fig_doc, minlength=n_docs).astype(float)
    m = np.bincount(fig_doc, weights=miss, minlength=n_docs)
    big_n = float(n.sum())
    pf = float(m.sum() / big_n)
    txt_rw = float((n * txt_rate).sum() / big_n)
    d = pf - txt_rw
    resid = (m - n * txt_rate) - d * n
    nd = int((n > 0).sum())
    se_c = float(np.sqrt(nd / (nd - 1) * (resid**2).sum()) / big_n) if nd > 1 else float("nan")
    w = n / big_n
    var_m = pf * (1 - pf) / big_n + float(
        (w**2 * txt_rate * (1 - txt_rate) / np.maximum(txt_n, 1)).sum()
    )
    return Estimate(int(big_n), pf, txt_rw, d, se_c, float(np.sqrt(var_m)))


def txt_rates(txt_n: np.ndarray, txt_m: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    """Per-document TXT rate; a document with no TXT claim takes the pooled rate."""
    pooled = float(txt_m.sum() / max(1.0, float(txt_n.sum())))
    rate = np.where(txt_n > 0, txt_m / np.maximum(txt_n, 1), pooled)
    return rate.astype(float), txt_n.astype(float), pooled


def regen_txt(rng: np.random.Generator, txt_n: np.ndarray, true_rate: np.ndarray) -> np.ndarray:
    """MINOR-1: one replicate's comparator — per document Binomial(n_d, r_d) / n_d; n_d = 0 takes the replicate's pooled rate."""
    m = rng.binomial(txt_n.astype(int), np.clip(true_rate, 0.0, 1.0)).astype(float)
    return txt_rates(txt_n, m)[0]


@dataclass(frozen=True)
class Population:
    fig_doc: np.ndarray  # FIG claim -> document index (0..D-1)
    fig_cl: np.ndarray  # FIG claim -> figure index
    txt_n: np.ndarray  # per document TXT claims
    txt_r: np.ndarray  # per document observed TXT rate (pooled where n = 0)
    s: float


@dataclass(frozen=True)
class SimRow:
    variant: str
    k_doc: float
    lift: float
    p_sup: float
    p_inc: float
    p_ag: float
    mean_m: float


def simulate(
    pop: Population,
    *,
    lifts: tuple[float, ...] = LIFTS,
    k_docs: tuple[float, ...] = K_DOCS,
    variants: tuple[tuple[str, float], ...] = VARIANTS,
    reps: int = REPS,
    seed: int = SEED,
    rule: str = "v2",
) -> list[SimRow]:
    """The census rule's verdict distribution over simulated worlds (no FIG-arm miss is read). `rule` "v2" = verdict on se_m
    (v1/v2, the default); "v3" = verdict_v3 on (se_m, se_c) — same random stream."""
    if rule not in ("v2", "v3"):
        raise ValueError(f"unknown rule {rule!r}")
    rng = np.random.default_rng(seed)
    d = int(pop.txt_n.shape[0])
    n_fig = int(pop.fig_doc.shape[0])
    n_cl = int(pop.fig_cl.max()) + 1 if n_fig else 0
    rows: list[SimRow] = []
    for name, s_drop in variants:
        for k_doc in k_docs:
            for lift in lifts:
                cnt = {"SUPPORTS": 0, "INCONCLUSIVE": 0, "AGAINST": 0}
                ms: list[float] = []
                for _ in range(reps):
                    u = rng.gamma(k_doc, 1.0 / k_doc, d)
                    v = rng.gamma(1.0, 1.0, n_cl)
                    w = u[pop.fig_doc] * v[pop.fig_cl]
                    w = w / w.mean()
                    p_mis = np.minimum(1.0, lift * w)
                    if lift > 0:
                        p_mis = np.minimum(1.0, p_mis * (lift / p_mis.mean()))
                    mis = rng.random(n_fig) < p_mis
                    ms.append(float(mis.mean()))
                    floor = rng.random(n_fig) < pop.txt_r[pop.fig_doc]
                    det = rng.random(n_fig) < (pop.s - s_drop)
                    miss = (floor | (mis & det)).astype(float)
                    txt_obs = regen_txt(rng, pop.txt_n, pop.txt_r)
                    est = estimate(pop.fig_doc, miss, txt_obs, pop.txt_n, d)
                    word = (
                        verdict(est.delta / pop.s, est.se_m / pop.s)
                        if rule == "v2"
                        else verdict_v3(est.delta / pop.s, est.se_m / pop.s, est.se_cluster / pop.s)
                    )
                    cnt[word] += 1
                rows.append(
                    SimRow(
                        name,
                        k_doc,
                        lift,
                        cnt["SUPPORTS"] / reps,
                        cnt["INCONCLUSIVE"] / reps,
                        cnt["AGAINST"] / reps,
                        float(np.mean(ms)),
                    )
                )
    return rows


def project_population(
    pop: Population,
    *,
    survivors: list[int],
    claims_per_survivor: float,
    qty_share: float,
    seed: int = V2_PROJECTION_SEED,
) -> Population:
    """PREREG-v2 V8 (c), a PLANNING instrument: the current population plus one document per entry of `survivors`, each with
    round(survivors x claims_per_survivor x qty_share) FIG claims spread uniformly over its survivor figures, and a TXT arm
    resampled from the current documents' (n, rate) pairs. s is kept."""
    rng = np.random.default_rng(seed)
    d0 = int(pop.txt_n.shape[0])
    n_cl0 = int(pop.fig_cl.max()) + 1 if pop.fig_cl.size else 0
    fig_doc = [pop.fig_doc]
    fig_cl = [pop.fig_cl]
    txt_n = list(pop.txt_n)
    txt_r = list(pop.txt_r)
    next_cl = n_cl0
    for sv in survivors:
        n = round(sv * claims_per_survivor * qty_share)
        if n <= 0 or sv <= 0:
            continue
        which = rng.integers(0, sv, n)
        _, dense = np.unique(which, return_inverse=True)
        fig_doc.append(np.full(n, len(txt_n), dtype=int))
        fig_cl.append(dense.astype(int) + next_cl)
        next_cl += int(dense.max()) + 1
        j = int(rng.integers(0, d0))
        txt_n.append(float(pop.txt_n[j]))
        txt_r.append(float(pop.txt_r[j]))
    return Population(
        fig_doc=np.concatenate(fig_doc),
        fig_cl=np.concatenate(fig_cl),
        txt_n=np.array(txt_n, float),
        txt_r=np.array(txt_r, float),
        s=pop.s,
    )


def decisive(
    rows: list[SimRow], *, p_correct: float = P_CORRECT, p_wrong: float = P_WRONG
) -> tuple[bool, list[str]]:
    """PREREG P6 (defaults 0.80 / 0.05; PREREG-v2 V7 passes 0.85 / 0.04): lifts 0 / 0.02 SUPPORTS >= p_correct and AGAINST <=
    p_wrong; 0.20 AGAINST >= p_correct and SUPPORTS <= p_wrong; 0.10 / 0.14 SUPPORTS <= p_wrong — in every variant x k_doc cell.
    Returns (decisive, the failing cells)."""
    fails: list[str] = []
    seen: set[float] = set()
    for r in rows:
        seen.add(round(r.lift, 2))
        tag = f"{r.variant} k_doc={r.k_doc} lift={r.lift:.2f}"
        if r.lift <= 0.02 + 1e-9:
            if r.p_sup < p_correct or r.p_ag > p_wrong:
                fails.append(f"{tag}: known-better P(SUP)={r.p_sup:.4f} P(AG)={r.p_ag:.4f}")
        elif abs(r.lift - 0.20) < 1e-9:
            if r.p_ag < p_correct or r.p_sup > p_wrong:
                fails.append(f"{tag}: known-worse P(AG)={r.p_ag:.4f} P(SUP)={r.p_sup:.4f}")
        elif r.p_sup > p_wrong:
            fails.append(f"{tag}: wrong SUPPORTS P(SUP)={r.p_sup:.4f}")
    missing = {round(x, 2) for x in LIFTS} - seen
    if missing:
        fails.append(f"lifts not simulated: {sorted(missing)}")
    return (not fails), fails
