"""The proof engine: seeded Monte-Carlo of the WHOLE verdict rule in every declared world (SENS.01), through the kit's
own ADAPTER (SENS.12: the real verdict function imported, never re-implemented). Zero model calls; no database; reads
only the spec, the rule file, the adapter and the exemplars it names.

THE ADAPTER (a module loaded by path, its sha256 pinned in the spec; or a built-in, ``sensproof.builtin``):
    setup(params: dict, exemplars: dict[str, Path], effect: dict) -> ctx      once per process
    draw(ctx, rng: random.Random, world: WorldSpec, variant: str) -> (word, realised | None)
        ONE draw of ``world`` under ``variant`` (a plant shape, a twin model): build the world from the reading's own
        exemplars, run the kit's whole rule, return the word it printed and the plant's realised size (or None)
  optional:
    seed_for(world, variant, chunk: int, seed: int) -> int    the kit's own seed stream (to reproduce a kit exactly)
    n_units(ctx) -> int                                        the units one reading scores (n_basis)
    exemplar_digest(ctx) -> str                                sha256 hex of the proof-stage exemplar set (else the
                                                               primary exemplar file's bytes are hashed)
    ACCEPTS_N_UNITS = True                                     setup reads params["n_units"] (the n_grid sweep)

SEEDS: one ``random.Random`` per (world, variant, chunk); chunks merge in order, so the counts do not depend on the
worker count. Explicit per-variant seeds (spec) run one chunk; otherwise the adapter's ``seed_for``; otherwise
``sha256("sensproof|<case>|<seed>|<world key>|<variant>|<chunk>")[:12]``.
Heavy runs go in a capped scope (``systemd-run --user --scope -p MemoryMax=...``), at most 8 workers.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import random
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from multiprocessing import Pool
from pathlib import Path
from types import ModuleType
from typing import Any

from sensproof import builtin
from sensproof.core import VariantResult, WorldResult, decide, wilson_hi, wilson_lo, world_lines
from sensproof.line import SIZING_ONLY_ADAPTERS, fmt_list, format_line, right_share
from sensproof.spec import MAX_WORKERS, Spec, SpecError, WorldSpec

TOOL_FILES = ("builtin.py", "core.py", "engine.py", "line.py", "spec.py")
HERE = Path(__file__).resolve().parent


def sha16_file(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()[:16]


def _tool_sha16() -> str:
    h = hashlib.sha256()
    for name in TOOL_FILES:
        h.update(name.encode() + b"\0" + (HERE / name).read_bytes() + b"\0")
    return h.hexdigest()[:16]


#: The tool's own bytes AS IMPORTED (an edit after import does not move the hash a running proof prints).
TOOL_SHA16 = _tool_sha16()


def tool_sha16() -> str:
    return TOOL_SHA16


def load_rule_function(path: Path, name: str) -> Callable[..., Any]:
    mod = _load_module(path, f"sensproof_rule_{sha16_file(path)}")
    fn = getattr(mod, name, None)
    if not callable(fn):
        raise SpecError(f"{path} has no function {name!r}")
    return fn


def _load_module(path: Path, modname: str) -> ModuleType:
    if modname in sys.modules:
        return sys.modules[modname]
    spec = importlib.util.spec_from_file_location(modname, path)
    if spec is None or spec.loader is None:
        raise SpecError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    spec.loader.exec_module(mod)
    return mod


@dataclass
class Bound:
    """A spec bound to its adapter and context (one per process)."""

    spec: Spec
    adapter: Any
    ctx: Any
    n_units_override: int | None = None


def bind(spec: Spec, n_units_override: int | None = None) -> Bound:
    params = spec.param_values()
    if n_units_override is not None:
        params["n_units"] = n_units_override
    elif spec.n_units is not None:
        params.setdefault("n_units", spec.n_units)
    if spec.builtin is not None:
        assert spec.rule_function is not None
        rule_fn = load_rule_function(spec.rule, spec.rule_function)
        adapter: Any = builtin.get(spec.builtin)
        ctx = adapter.setup(params, spec.exemplars, spec.effect, rule_fn=rule_fn)
    else:
        assert spec.adapter_path is not None and spec.adapter_sha256 is not None
        got = hashlib.sha256(spec.adapter_path.read_bytes()).hexdigest()
        if got != spec.adapter_sha256:
            raise SpecError(
                f"REFUSED: the adapter's sha256 moved ({got[:16]} != pinned {spec.adapter_sha256[:16]})"
            )
        adapter = _load_module(spec.adapter_path, f"sensproof_adapter_{got[:16]}")
        for fn in ("setup", "draw"):
            if not callable(getattr(adapter, fn, None)):
                raise SpecError(f"the adapter has no {fn}()")
        ctx = adapter.setup(params, spec.exemplars, spec.effect)
    if n_units_override is not None and not getattr(adapter, "ACCEPTS_N_UNITS", False):
        raise SpecError("n_grid needs an adapter with ACCEPTS_N_UNITS = True")
    return Bound(spec, adapter, ctx, n_units_override)


def seed_of(b: Bound, world: WorldSpec, variant: str, chunk: int) -> int:
    if world.seeds:
        return int(world.seeds[variant])
    fn = getattr(b.adapter, "seed_for", None)
    if callable(fn):
        return int(fn(world, variant, chunk, b.spec.seed))
    key = f"sensproof|{b.spec.case}|{b.spec.seed}|{world.key}|{variant}|{chunk}"
    return int(hashlib.sha256(key.encode()).hexdigest()[:12], 16)


def seed_scheme(spec: Spec, adapter: Any) -> str:
    if any(w.seeds for w in spec.worlds):
        return "explicit"
    return "adapter" if callable(getattr(adapter, "seed_for", None)) else "derived"


# ------------------------------------------------------------------------------------------------- the draw loop

_WORKER: Bound | None = None


def _init_worker(spec_path: str, n_units_override: int | None) -> None:
    global _WORKER
    from sensproof.spec import load

    _WORKER = bind(load(spec_path), n_units_override)


Job = tuple[int, str, int, int]  # (world index or -1 for the stop world, variant, chunk, draws)


def _stop_world(spec: Spec) -> WorldSpec:
    st = spec.stop or {}
    return WorldSpec(
        name="stop",
        kind="stop",
        expected="STOP",
        nominal=None,
        key=str(st.get("key", "stop")),
        owed=False,
        variants=(str(st.get("variant", "main")),),
        params=dict(st.get("params") or {}),
        seeds={},
    )


def _run_job(b: Bound, job: Job) -> tuple[dict[str, int], float, int]:
    wi, variant, chunk, n = job
    world = _stop_world(b.spec) if wi < 0 else b.spec.worlds[wi]
    rng = random.Random(seed_of(b, world, variant, chunk))
    counts: dict[str, int] = {}
    rsum, rn = 0.0, 0
    for _ in range(n):
        word, realised = b.adapter.draw(b.ctx, rng, world, variant)
        word = str(word)
        counts[word] = counts.get(word, 0) + 1
        if realised is not None:
            rsum += float(realised)
            rn += 1
    return counts, rsum, rn


def _worker_job(job: Job) -> tuple[dict[str, int], float, int]:
    assert _WORKER is not None
    return _run_job(_WORKER, job)


def _jobs(spec: Spec, include_stop: bool) -> list[Job]:
    out: list[Job] = []
    targets: list[tuple[int, WorldSpec]] = list(enumerate(spec.worlds))
    if include_stop and spec.stop is not None:
        targets.append((-1, _stop_world(spec)))
    for wi, w in targets:
        for v in w.variants:
            n = (
                int((spec.stop or {}).get("n_outer", spec.n_outer))
                if wi < 0
                else spec.n_outer_for(v)
            )
            size = spec.chunk or n
            left, c = n, 0
            while left > 0:
                k = min(size, left)
                out.append((wi, v, c, k))
                left -= k
                c += 1
    return out


def _execute(
    b: Bound, jobs: Sequence[Job], workers: int
) -> list[tuple[dict[str, int], float, int]]:
    if workers < 1 or workers > MAX_WORKERS:
        raise SpecError(f"workers {workers}: the pool is 1..{MAX_WORKERS} (heavy-compute rule)")
    if workers == 1 or len(jobs) == 1:
        return [_run_job(b, j) for j in jobs]
    with Pool(
        workers, initializer=_init_worker, initargs=(str(b.spec.path), b.n_units_override)
    ) as pool:
        return list(pool.imap(_worker_job, jobs))  # imap keeps job order: deterministic merge


def simulate(
    b: Bound, workers: int, include_stop: bool = True
) -> tuple[list[WorldResult], VariantResult | None]:
    spec = b.spec
    jobs = _jobs(spec, include_stop)
    results = _execute(b, jobs, workers)
    cells: dict[tuple[int, str], list[tuple[dict[str, int], float, int]]] = {}
    for job, res in zip(jobs, results, strict=True):
        cells.setdefault((job[0], job[1]), []).append(res)
    worlds: list[WorldResult] = []
    for wi, w in enumerate(spec.worlds):
        wr = WorldResult(w.name, w.kind, w.expected, w.nominal, w.owed)
        for v in w.variants:
            vr = _merge(w.name, v, w.expected, w.nominal, cells[(wi, v)], spec.n_outer_for(v))
            vr.kind = w.kind
            vr.right = right_share(spec.form, spec.sizes())
            wr.variants.append(vr)
        worlds.append(wr)
    stop = None
    if include_stop and spec.stop is not None:
        sw = _stop_world(spec)
        v = sw.variants[0]
        stop = _merge(
            "stop", v, "STOP", None, cells[(-1, v)], int(spec.stop.get("n_outer", spec.n_outer))
        )
    return worlds, stop


def _merge(
    name: str,
    variant: str,
    expected: str,
    nominal: float | None,
    parts: Sequence[tuple[dict[str, int], float, int]],
    planned: int,
) -> VariantResult:
    counts: dict[str, int] = {}
    rsum, rn = 0.0, 0
    for c, s, n in parts:
        for k, v in c.items():
            counts[k] = counts.get(k, 0) + v
        rsum += s
        rn += n
    vr = VariantResult(name, variant, expected, nominal, counts, n_planned=planned)
    vr.realised = (rsum / rn) if rn and rn == vr.n else None
    return vr


# ------------------------------------------------------------------------------------------------- the run


@dataclass
class RunResult:
    lines: list[str]
    proof_line: str
    verdict: str
    reasons: list[str]
    record: dict[str, Any] = field(default_factory=dict)


def _exemplars_sha(b: Bound) -> str:
    fn = getattr(b.adapter, "exemplar_digest", None)
    if callable(fn):
        d = str(fn(b.ctx)).lower()
        return d[:16]
    p = b.spec.exemplars.get("primary")
    if p is not None and p.is_file():
        return sha16_file(p)
    return "none"


def _n_units(b: Bound) -> int:
    if b.n_units_override is not None:
        return b.n_units_override
    if b.spec.n_units is not None:
        return b.spec.n_units
    fn = getattr(b.adapter, "n_units", None)
    if callable(fn):
        return int(fn(b.ctx))
    raise SpecError("n_units: give it in the spec or let the adapter report it (n_units(ctx))")


def run(spec: Spec, workers: int | None = None) -> RunResult:
    """Run one proof spec end to end; the proof line and every supporting line."""
    w = int(workers if workers is not None else spec.workers)
    b = bind(spec)
    worlds, stop = simulate(b, w)
    split = spec.split()
    sizes = spec.sizes()
    ex_sha = _exemplars_sha(b)
    rule_sha = sha16_file(spec.rule)
    n_outer_min = min(spec.n_outer_for(v) for wd in spec.worlds for v in wd.variants)
    adapter_id = f"builtin:{spec.builtin}" if spec.builtin else (spec.adapter_sha256 or "")[:16]
    # SENS.03: assumed inputs make a sizing run, whatever the spec calls it; so does a sizing-only model
    # (builtin:rate_binomial assumes independent units and resamples none of the reading's exemplars; REVIEW MAJOR-1).
    forced = []
    if spec.stage == "proof" and split["assumed"]:
        forced.append("stage-forced-sizing-by-assumed-params")
    if spec.stage == "proof" and adapter_id in SIZING_ONLY_ADAPTERS:
        forced.append(f"stage-forced-sizing-by-{adapter_id.split(':')[-1]}")
    stage = "sizing" if forced else spec.stage
    verdict, reasons = decide(
        form=spec.form,
        stage=stage,
        worlds=worlds,
        null_source=spec.null_source,
        null_run=spec.null_run,
        floor_runs=spec.floor_runs,
        scorer=spec.scorer,
        scorer_canary=spec.scorer_canary,
        params_assumed=split["assumed"],
        bar=spec.bar(),
        sizes=sizes,
        n_outer_min=n_outer_min,
        rule_sha=rule_sha,
        exemplars_sha=ex_sha,
        adapter=adapter_id,
    )
    reasons[:0] = forced
    n_floor = "n/a(no-n_grid)"
    lines: list[str] = []
    for wr in worlds:
        for vr in wr.variants:
            lines.append(vr.describe(spec.case))
    if spec.n_grid:
        n_floor, grid_lines = _n_grid(spec, w)
        lines.extend(grid_lines)
    lines.append(
        f"SENSPROOF-PARAMS case={spec.case} "
        + " ".join(f"{k}={_val(p.value)}({p.source})" for k, p in sorted(spec.params.items()))
    )
    lines.append(
        f"SENSPROOF-INPUTS case={spec.case} spec={spec.path.name}:{spec.sha256[:16]} rule={spec.rule.name}:{rule_sha} "
        + " ".join(
            f"{k}={p.name}:{sha16_file(p) if p.is_file() else 'dir'}"
            for k, p in sorted(spec.exemplars.items())
        )
    )
    extra = dict(spec.extra)
    if spec.code:
        h = hashlib.sha256()
        for c in spec.code:
            h.update(c.name.encode() + b"\0" + hashlib.sha256(c.read_bytes()).digest())
        extra["code"] = h.hexdigest()[:16]
        lines.append(
            f"SENSPROOF-CODE case={spec.case} "
            + " ".join(f"{c.name}:{sha16_file(c)}" for c in spec.code)
            + f" code={extra['code']}"
        )
    if stop is not None:
        extra["stop_chance"] = f"{stop.p:.4f}"
        extra["stop_chance_hi95"] = f"{wilson_hi(stop.k, stop.n):.4f}"
        lines.append(
            f"SENSPROOF-STOP case={spec.case} variant={stop.variant} n={stop.n} stops={stop.k} P(stop)={stop.p:.4f} "
            f"lo95={wilson_lo(stop.k, stop.n):.4f} hi95={wilson_hi(stop.k, stop.n):.4f}"
        )
    fields = {
        "case": spec.case,
        "form": spec.form,
        "stage": stage,
        "method": "simulated",
        "n_basis": f"{spec.n_basis}={_n_units(b)}",
        "n_units": str(_n_units(b)),
        "rule": rule_sha,
        "exemplars": ex_sha,
        "spec": spec.sha256[:16],
        "adapter": adapter_id,
        "tool": tool_sha16(),
        "shape": spec.shape,
        "floor_runs": spec.floor_runs,
        "null_run": spec.null_run,
        "null_source": spec.null_source,
        "role_release": spec.role_release,
        "seed": str(spec.seed),
        "seed_scheme": seed_scheme(spec, b.adapter),
        "n_outer": str(n_outer_min),
        "bar": spec.bar_text(),
        "setby": spec.setby,
        "scorer": spec.scorer,
        "scorer_canary": spec.scorer_canary,
        "params_measured": fmt_list(split["measured"]),
        "params_assumed": fmt_list(split["assumed"]),
        "params_fixed": fmt_list(split["fixed"]),
        "n_floor": n_floor,
        "retrospective": "yes" if spec.retrospective else "no",
        "verdict": verdict,
    }
    for k, v in sizes.items():
        fields[k] = "n/a" if v is None else f"{v:g}"
    if reasons and verdict != "PROVEN":
        fields["why"] = ",".join(dict.fromkeys(reasons))
    line = format_line(fields, [wr.token() for wr in worlds], extra)
    lines.extend(world_lines(spec.case, verdict, worlds))
    lines.append(line)
    record = {
        "case": spec.case,
        "spec_sha256": spec.sha256,
        "verdict": verdict,
        "reasons": reasons,
        "worlds": [
            {
                "name": wr.name,
                "kind": wr.kind,
                "expected": wr.expected,
                "owed": wr.owed,
                "variants": [
                    {
                        "variant": v.variant,
                        "counts": v.counts,
                        "n": v.n,
                        "k": v.k,
                        "p": v.p,
                        "p_lo": v.p_lo,
                        "realised": v.realised,
                    }
                    for v in wr.variants
                ],
            }
            for wr in worlds
        ],
        "proof_line": line,
    }
    return RunResult(lines, line, verdict, reasons, record)


def _val(v: Any) -> str:
    s = json.dumps(v) if not isinstance(v, str) else v
    return "".join("_" if c.isspace() else c for c in s)


def _n_grid(spec: Spec, workers: int) -> tuple[str, list[str]]:
    """The n floor: the smallest n of the grid from which every larger grid n proves every owed world (P_lo >= 0.95
    and no short plant; the other PROVEN conditions do not depend on n)."""
    lines: list[str] = []
    ok_by_n: dict[int, bool] = {}
    for n in spec.n_grid:
        bn = bind(replace(spec), n_units_override=n)
        worlds, _ = simulate(bn, workers, include_stop=False)
        ok = all(wr.ok for wr in worlds if wr.owed)
        ok_by_n[n] = ok
        lines.append(
            f"SENSPROOF-NGRID case={spec.case} n={n} "
            + " ".join(
                f"{wr.name}:{wr.worst.p:.4f}/{wr.worst.p_lo:.4f}" for wr in worlds if wr.owed
            )
            + f" all_owed_ok={'yes' if ok else 'no'}"
        )
    floor = None
    for n in sorted(ok_by_n, reverse=True):
        if not ok_by_n[n]:
            break
        floor = n
    return (str(floor) if floor is not None else f">{max(spec.n_grid)}(grid)"), lines
