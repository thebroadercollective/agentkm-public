"""Built-in adapters for two common shapes; the kit's own verdict function is still imported (spec ``rule =
"path.py:function"``, SENS.12). A kit whose worlds need more (its own plants from real outputs, readers, guards that read
other inputs) writes its own adapter (``sensproof.engine`` module doc).

rate_binomial (RATE; SIZING ONLY: a binomial model has no exemplars, so its line never reads PROVEN)
    One reading scores ``n_units`` units, each wrong with the world's rate (``[worlds.params] rate``, default the
    world's nominal). Optional clustering: ``params.cluster_size`` units per cluster, each cluster's rate drawn from a
    Beta with mean = the rate and intra-cluster correlation ``params.rho`` (the design effect the population really
    has, SENS.02 RATE). The kit's function is called as ``rule(k_wrong, n_units) -> word``. ACCEPTS_N_UNITS (n_grid).

paired_bootstrap (COMPARISON / ONE-DIRECTION)
    ``[exemplars] primary`` is a JSON-lines file, one record per unit of the INDEPENDENT null run (SENS.07): its paired
    difference ``d`` (incumbent run 2 minus run 1, in the decision's own quantity) and an optional ``cluster``. One
    draw resamples whole clusters with replacement (the reading's seat and clusters, SENS.01), adds the world's planted
    shift (gain: +size, loss: -size, null: none) and calls ``rule(list_of_d) -> word``. Variants: ``spread`` (every
    unit moves by the size) and ``concentrated`` (a seeded share ``params.concentrated_share``, default 0.25, of the
    units moves by size / share). The realised size is the mean planted shift over the full sample. No scale bounds:
    a reading on a bounded scale (headroom, SENS.06) needs its own adapter.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from collections.abc import Callable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from km.common.jsonl import jsonl_lines
from sensproof.spec import SpecError, WorldSpec


# ------------------------------------------------------------------------------------------------- rate_binomial
def _rb_setup(
    params: Mapping[str, Any],
    exemplars: Mapping[str, Path],
    effect: Mapping[str, Any],
    rule_fn: Callable[..., Any],
) -> dict[str, Any]:
    n = params.get("n_units")
    if not isinstance(n, int) or n < 1:
        raise SpecError("rate_binomial needs n_units (spec n_units or params.n_units)")
    cs = params.get("cluster_size")
    rho = float(params.get("rho", 0.0))
    if cs is not None and (not isinstance(cs, int) or cs < 1):
        raise SpecError("params.cluster_size must be a positive integer")
    if cs is not None and not (0.0 < rho < 1.0):
        raise SpecError("params.rho must be in (0, 1) with cluster_size")
    return {"n": n, "cs": cs, "rho": rho, "rule": rule_fn}


def _rb_draw(
    ctx: Mapping[str, Any], rng: random.Random, world: WorldSpec, variant: str
) -> tuple[str, float | None]:
    rate = float(world.params.get("rate", world.nominal if world.nominal is not None else 0.0))
    n, cs = ctx["n"], ctx["cs"]
    k = 0
    if cs is None:
        for _ in range(n):
            if rng.random() < rate:
                k += 1
    else:
        rho = ctx["rho"]
        left = n
        while left > 0:
            m = min(cs, left)
            if 0.0 < rate < 1.0:
                a, b = rate * (1 - rho) / rho, (1 - rate) * (1 - rho) / rho
                pc = rng.betavariate(a, b)
            else:
                pc = rate
            for _ in range(m):
                if rng.random() < pc:
                    k += 1
            left -= m
    return str(ctx["rule"](k, n)), rate


rate_binomial = SimpleNamespace(setup=_rb_setup, draw=_rb_draw, ACCEPTS_N_UNITS=True)


# ------------------------------------------------------------------------------------------------- paired_bootstrap
def _pb_setup(
    params: Mapping[str, Any],
    exemplars: Mapping[str, Path],
    effect: Mapping[str, Any],
    rule_fn: Callable[..., Any],
) -> dict[str, Any]:
    p = exemplars.get("primary")
    if p is None:
        raise SpecError(
            "paired_bootstrap needs [exemplars] primary (the null run's per-unit paired differences)"
        )
    units: list[tuple[str, float]] = []
    for i, ln in enumerate(jsonl_lines(Path(p).read_text(encoding="utf-8"))):
        if not ln.strip():
            continue
        r = json.loads(ln)
        d = r.get("d")
        if isinstance(d, bool) or not isinstance(d, int | float) or not math.isfinite(float(d)):
            raise SpecError(f"{p} line {i + 1}: 'd' must be a finite number")
        units.append((str(r.get("cluster", f"u{i}")), float(d)))
    if len(units) < 2:
        raise SpecError(f"{p}: at least two units")
    clusters: dict[str, list[int]] = {}
    for idx, (c, _d) in enumerate(units):
        clusters.setdefault(c, []).append(idx)
    share = float(params.get("concentrated_share", 0.25))
    if not 0.0 < share <= 1.0:
        raise SpecError("params.concentrated_share must be in (0, 1]")
    return {
        "d": [d for _c, d in units],
        "clusters": list(clusters.values()),
        "share": share,
        "rule": rule_fn,
        "digest": hashlib.sha256(Path(p).read_bytes()).hexdigest(),
    }


def _pb_plant(ctx: Mapping[str, Any], world: WorldSpec, variant: str) -> tuple[list[float], float]:
    """The planted vector over the full sample (deterministic per world and variant) and its realised mean shift."""
    d: list[float] = ctx["d"]
    n = len(d)
    if world.kind == "null" or world.nominal is None:
        return list(d), 0.0
    size = abs(world.nominal) * (1.0 if world.kind in ("gain", "good") else -1.0)
    if variant == "spread":
        shift = [size] * n
    elif variant == "concentrated":
        m = max(1, int(round(ctx["share"] * n)))
        order = sorted(
            range(n), key=lambda i: hashlib.sha256(f"{world.key}|{i}".encode()).hexdigest()
        )
        chosen = set(order[:m])
        shift = [size * n / m if i in chosen else 0.0 for i in range(n)]
    else:
        raise SpecError(f"paired_bootstrap variant {variant!r} (spread | concentrated)")
    return [x + s for x, s in zip(d, shift, strict=True)], sum(shift) / n


def _pb_draw(
    ctx: dict[str, Any], rng: random.Random, world: WorldSpec, variant: str
) -> tuple[str, float | None]:
    key = (world.name, variant)
    cache = ctx.setdefault("_plant", {})
    if key not in cache:
        cache[key] = _pb_plant(ctx, world, variant)
    vec, realised = cache[key]
    cl = ctx["clusters"]
    draw: list[float] = []
    for _ in range(len(cl)):
        draw.extend(vec[i] for i in cl[rng.randrange(len(cl))])
    word = str(ctx["rule"](draw))
    return word, (abs(realised) if world.kind != "null" else None)


def _pb_digest(ctx: Mapping[str, Any]) -> str:
    return str(ctx["digest"])


def _pb_n_units(ctx: Mapping[str, Any]) -> int:
    return len(ctx["d"])


paired_bootstrap = SimpleNamespace(
    setup=_pb_setup, draw=_pb_draw, exemplar_digest=_pb_digest, n_units=_pb_n_units
)


def get(name: str) -> Any:
    if name == "rate_binomial":
        return rate_binomial
    if name == "paired_bootstrap":
        return paired_bootstrap
    raise SpecError(f"no built-in adapter {name!r}")
