"""The OI-380 certification scorer (PLAN rev 1.1 row 1 bars; row 2e) — pure over files, no DB, no model.

Inputs: ``gold`` ``{tension_id: g|s|u}`` (``u`` never counts), machine ``actions`` ``{tension_id:
keep|dismiss|abstain}``, the ``frame`` (``{tension_id: record}`` with ttype / pair_script / same_document)
and ``population`` = the W3 whole-population counts ``{"cell|action|sub": N}`` (``population_counts``).

Bars (every number is a PREREG parameter; until the PREREG is pinned every bar is REPORT-ONLY):

* B1 — ``hard`` cells: false dismissals (FD: machine dismiss, gold ``g``) = 0 among judged dismissals.
* B2 — per cell: ≥ ``min_n_cell`` judged dismissals (else OUT OF SCOPE — abstains, never FAIL) and the
  FD Wilson upper bound ≤ ``w``.
* B3 — pooled over the cells B2 keeps in scope: ≥ ``min_n_pooled`` judged dismissals (else ATTEMPT
  CONSUMED — a cannot-draw landing) and the pooled FD Wilson upper ≤ ``w``.
* B4 — keep-sensitivity S = 1 − fd·N_d / (fd·N_d + gk·N_k), fd and gk STRATUM-WEIGHTED (Horvitz-Thompson)
  over the same-doc / cross-doc sub-strata by the POPULATION counts (fold MAJOR-2); the lower bound is the
  2.5th percentile of seeded JEFFREYS posterior draws per sub-stratum (r2 MINOR-D); PASS iff lower ≥ ``y``. A sub-stratum
  with population > 0 and no judged item makes B4 UNREADABLE for the cell (out of scope, never imputed).
* B5 — coverage (confident share) per cell: REPORT-ONLY by construction.

Known-worse arms (``arm_actions``): ALL-DISMISS, ALL-KEEP, SEEDED-RANDOM at a dismiss rate — separation
is read at SCORECARD level (MINOR-2): an arm must not reach a certifiable outcome.
"""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from km.claims.adjudication.qa import wilson_upper  # the RS-2 instrument, imported not copied
from tension_cert.draw import cell_key, cell_of, in_scope, substratum

SUBS = ("same", "cross")


@dataclass(frozen=True)
class Params:
    w: float = 0.05
    y: float = 0.90
    min_n_cell: int = 30
    min_n_pooled: int = 150
    boot_reps: int = 2000
    seed: int = 380
    #: hard cells in which the PILOT found no genuine conflict: B1 is report-only there.
    b1_report_only_cells: tuple[str, ...] = ()


def population_counts(
    frame: Mapping[str, Mapping[str, Any]], actions: Mapping[str, str]
) -> dict[str, int]:
    out: dict[str, int] = defaultdict(int)
    for tid, act in actions.items():
        r = frame[tid]
        if not in_scope(r):
            continue
        out[f"{cell_key(cell_of(r))}|{act}|{substratum(r)}"] += 1
    return dict(out)


def _ht(
    judged: Mapping[str, tuple[int, int]], pops: Mapping[str, int]
) -> tuple[float | None, bool]:
    """HT share over sub-strata. ``judged[h] = (genuine, n)``; returns (share, readable)."""
    total = sum(pops.values())
    if total == 0:
        return 0.0, True
    share = 0.0
    for h, n_pop in pops.items():
        if n_pop == 0:
            continue
        g, n = judged.get(h, (0, 0))
        if n == 0:
            return None, False
        share += (n_pop / total) * (g / n)
    return share, True


def _s(fd: float, gk: float, n_d: int, n_k: int) -> float:
    if n_d == 0:
        return 1.0
    num = fd * n_d
    den = num + gk * n_k
    return 1.0 if den == 0 else 1.0 - num / den


def b4(
    judged_d: Mapping[str, tuple[int, int]],
    judged_k: Mapping[str, tuple[int, int]],
    pop_d: Mapping[str, int],
    pop_k: Mapping[str, int],
    params: Params,
    tag: str = "",
) -> dict[str, Any]:
    fd, ok_d = _ht(judged_d, pop_d)
    gk, ok_k = _ht(judged_k, pop_k)
    n_d, n_k = sum(pop_d.values()), sum(pop_k.values())
    if not (ok_d and ok_k) or fd is None or gk is None:
        return {"readable": False, "S": None, "S_lower": None, "pass": None}
    s_point = _s(fd, gk, n_d, n_k)
    rng = random.Random(f"{params.seed}|{tag}")
    vals = []
    for _ in range(params.boot_reps):
        f2 = _ht_draw(rng, judged_d, pop_d)
        g2 = _ht_draw(rng, judged_k, pop_k)
        vals.append(_s(f2, g2, n_d, n_k))
    vals.sort()
    lo = vals[int(0.025 * len(vals))] if vals else s_point
    return {
        "readable": True,
        "S": round(s_point, 4),
        "S_lower": round(lo, 4),
        "pass": lo >= params.y,
    }


def _ht_draw(
    rng: random.Random, judged: Mapping[str, tuple[int, int]], pops: Mapping[str, int]
) -> float:
    """One posterior draw of the HT share: each sub-stratum's rate from its JEFFREYS posterior
    Beta(g + 1/2, n - g + 1/2) (Fable r2 MINOR-D, pre-registered): a parametric bootstrap at p-hat = 0
    has ZERO width, so 0 observed false dismissals would read S_lower = 1 on any n — the Jeffreys draw
    keeps the uncertainty of a small judged sample in the lower bound."""
    total = sum(pops.values())
    if total == 0:
        return 0.0
    out = 0.0
    for h, n_pop in pops.items():
        if n_pop == 0:
            continue
        g, n = judged.get(h, (0, 0))
        out += (n_pop / total) * rng.betavariate(g + 0.5, n - g + 0.5)
    return out


def score(
    gold: Mapping[str, str],
    actions: Mapping[str, str],
    frame: Mapping[str, Mapping[str, Any]],
    population: Mapping[str, int],
    params: Params | None = None,
) -> dict[str, Any]:
    params = params or Params()
    judged: dict[str, dict[str, dict[str, list[int]]]] = defaultdict(
        lambda: {a: {h: [0, 0] for h in SUBS} for a in ("dismiss", "keep")}
    )
    for tid, lab in gold.items():
        if lab not in ("g", "s"):
            continue
        r = frame[tid]
        act = actions.get(tid)
        if not in_scope(r) or act not in ("dismiss", "keep"):
            continue
        cell = judged[cell_key(cell_of(r))][act][substratum(r)]
        cell[0] += lab == "g"
        cell[1] += 1
    cells: dict[str, dict[str, Any]] = {}
    pooled_k = pooled_n = 0
    all_cells = sorted({k.split("|")[0] for k in population} | set(judged))
    for ck in all_cells:
        jd = {h: tuple(v) for h, v in judged[ck]["dismiss"].items()}
        jk = {h: tuple(v) for h, v in judged[ck]["keep"].items()}
        fd_k = sum(v[0] for v in jd.values())
        fd_n = sum(v[1] for v in jd.values())
        pop_d = {h: population.get(f"{ck}|dismiss|{h}", 0) for h in SUBS}
        pop_k = {h: population.get(f"{ck}|keep|{h}", 0) for h in SUBS}
        pop_a = sum(population.get(f"{ck}|abstain|{h}", 0) for h in SUBS)
        pop_all = sum(pop_d.values()) + sum(pop_k.values()) + pop_a
        row: dict[str, Any] = {
            "judged_dismissals": fd_n,
            "false_dismissals": fd_k,
            "fd_wilson_upper": round(wilson_upper(fd_k, fd_n), 4) if fd_n else None,
            "coverage_B5": round((pop_all - pop_a) / pop_all, 4) if pop_all else None,
        }
        is_hard = ck.startswith("hard/")
        row["B1"] = (
            None
            if not is_hard
            else ("report-only" if ck in params.b1_report_only_cells else fd_k == 0)
        )
        if fd_n < params.min_n_cell:
            row["B2"] = "out_of_scope"
        else:
            row["B2"] = wilson_upper(fd_k, fd_n) <= params.w
        row["B4"] = b4(jd, jk, pop_d, pop_k, params, tag=ck)
        outcome = "out_of_scope"
        if row["B2"] != "out_of_scope" and row["B4"]["readable"]:
            ok = (
                row["B2"] is True
                and row["B4"]["pass"] is True
                and row["B1"] in (None, True, "report-only")
            )
            outcome = "certifiable" if ok else "fail"
            pooled_k += fd_k
            pooled_n += fd_n
        row["outcome"] = outcome
        cells[ck] = row
    if pooled_n < params.min_n_pooled:
        b3: Any = "attempt_consumed"
    else:
        b3 = wilson_upper(pooled_k, pooled_n) <= params.w
    certified = (
        sorted(c for c, r in cells.items() if r["outcome"] == "certifiable") if b3 is True else []
    )
    return {
        "params": params.__dict__,
        "cells": cells,
        "B3": {
            "pooled_n": pooled_n,
            "pooled_fd": pooled_k,
            "pass": b3,
            "wilson_upper": round(wilson_upper(pooled_k, pooled_n), 4) if pooled_n else None,
        },
        "certified_cells": certified,
        "certifiable": bool(certified),
    }


def arm_actions(
    kind: str, ids: Sequence[str], *, rate: float = 0.5, seed: int = 380
) -> dict[str, str]:
    """The model-free known-worse arms."""
    if kind == "all-dismiss":
        return dict.fromkeys(ids, "dismiss")
    if kind == "all-keep":
        return dict.fromkeys(ids, "keep")
    if kind == "seeded-random":
        rng = random.Random(f"{seed}|random|{rate}")
        return {t: ("dismiss" if rng.random() < rate else "keep") for t in sorted(ids)}
    raise ValueError(f"unknown arm {kind!r}")


def separation(
    gold: Mapping[str, str],
    machine: Mapping[str, str],
    frame: Mapping[str, Mapping[str, Any]],
    params: Params,
    *,
    random_rate: float,
) -> dict[str, Any]:
    """Scorecard-level separation (MINOR-2) on one labelled set: the machine's scorecard beside each
    model-free arm's, each arm's population counts computed from ITS OWN actions over the frame."""
    ids = sorted(frame)
    arms = {
        "machine": machine,
        "all-dismiss": arm_actions("all-dismiss", ids),
        "all-keep": arm_actions("all-keep", ids),
        "seeded-random": arm_actions("seeded-random", ids, rate=random_rate, seed=params.seed),
    }
    out = {}
    for name, acts in arms.items():
        sc = score(gold, acts, frame, population_counts(frame, acts), params)
        out[name] = {
            "certifiable": sc["certifiable"],
            "certified_cells": sc["certified_cells"],
            "B3": sc["B3"]["pass"],
        }
    out["separated"] = {
        a: not out[a]["certifiable"] for a in ("all-dismiss", "all-keep", "seeded-random")
    }
    return out
