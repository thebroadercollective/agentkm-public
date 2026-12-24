"""Pool map -> systemd instance-name planning (Wave 6b Task 1D).

`km.toml [orchestrator.pools]` is the ONE declarative place that says how many
worker PROCESSES a stage should run (dev profile today; the prod profile wants
`extract`=16 worker processes — documents in flight, each fanning its batches out at
EXTRACT_FANOUT_K; since R-118-1 (session 118) over TWO extract engines again, km-extract-1 and
km-extract-2 at 16 each, as before OI-434's single tensor-parallel engine of 2026-09-20). This module is the
only place that expands
that pool map into `km-workers@<instance>` names, so operators never
hand-enumerate replica instances per campaign.

The (now pool-aware) `km-workers@.service` ExecStart splits its instance name
on '-' before passing `--stage` (a hyphen, not the ':' floated in the wave
plan's "e.g." — a colon in a unit *filename* trips up `systemd-analyze
verify`'s alias resolution, reproducible even for a trivial unit; no
`ALL_STAGES` name contains a hyphen, so the split is unambiguous), so a bare
stage name (pool=1) and a `<stage>-<n>` replica-qualified name (pool>1) both
resolve to the same `km worker --stage <stage>` invocation — N independent
processes on one stage cooperate safely via `SELECT ... FOR UPDATE SKIP
LOCKED` (`src/km/orchestrator/core.py`).
"""

from __future__ import annotations

import logging
import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from km.common.config import Config

log = logging.getLogger(__name__)

#: ``[orchestrator.slots].<stage> = "engine_cap"``: the pool's workers together run as many jobs side by side as the
#: stage's generating engine takes requests (OI-1339, R-147-275).
ENGINE_CAP = "engine_cap"
#: the most jobs one worker process runs side by side, whatever is stated
MAX_SLOTS = 32


def job_slots(cfg: Config, stage: str) -> int:
    """How many jobs ONE worker process of ``stage`` runs side by side: ``[orchestrator.slots].<stage>``, a number or
    :data:`ENGINE_CAP` (the STATED cap of ``generate_model``'s engine, shared out over the pool); absent = 1.

    Only a stage whose jobs hold no connection while the model works may have more than one (the pool stays 2/0:
    km.common.db). Always 1 in the retrieval phase: the dispatcher only observes there (PLANE.06) and the engine is
    the answers'. A cap that cannot be read is 1, with a warning. Read once, at the worker's start."""
    from km.common.config import generate_model, system_phase

    orch = cfg.toml.get("orchestrator") or {}
    want = (orch.get("slots") or {}).get(stage, 1)
    if want == 1 or system_phase(cfg) != "ingestion":
        return 1
    if want == ENGINE_CAP:
        from km.dispatch.config import load_dispatch

        workers = max(1, int((orch.get("pools") or {}).get(stage, 1)))
        try:
            want = math.ceil(load_dispatch(cfg).engines[generate_model(cfg)].cap / workers)
        except (KeyError, ValueError) as exc:
            log.warning(
                "job slots of %s: no stated cap (%s); one job at a time", stage, type(exc).__name__
            )
            return 1
    if isinstance(want, bool) or not isinstance(want, int) or want < 1:
        raise ValueError(f"[orchestrator.slots].{stage} must be a number >= 1 or {ENGINE_CAP!r}")
    return min(want, MAX_SLOTS)


def stage_instances(stage: str, count: int) -> list[str]:
    """Instance names for one stage's pool.

    count == 1 -> `[stage]` (bare name, matches the pre-existing
    `km-workers@<stage>` usage other docs/scripts already depend on).
    count > 1  -> `["<stage>-1", ..., "<stage>-<count>"]`.
    """
    if count < 1:
        raise ValueError(f"pool count for stage {stage!r} must be >= 1, got {count}")
    if count == 1:
        return [stage]
    return [f"{stage}-{i}" for i in range(1, count + 1)]


def endpoint_for_instance(instance: str, endpoints: list[str]) -> str | None:
    """Round-robin map a systemd instance name onto one of `endpoints` (OI-62).

    ATTRIBUTION ONLY since the OI-102 cut-over (task 11/14). It no longer STEERS anything:
    `km.claims.extract` used to call this (via `_ext_cfg`) so that a 16-process extract pool
    split evenly across `km.toml [extraction].endpoints` with no per-instance drop-in files,
    but under the dispatcher the ENGINE is chosen per REQUEST by admission control
    (`km.dispatch`), not per PROCESS by the worker's replica index. A worker's instance name
    now says who claimed a job, not which GPU served its tokens.

    What survives is the reverse reading, and only for pre-cut-over rows: `jobs.claimed_by`
    carries the instance name (core.py's `worker_loop` suffixes it with `KM_WORKER_INSTANCE`),
    so for work done BEFORE the dispatcher the endpoint that produced a document's claims is
    still reconstructable from the DB by replaying this same mapping. For work done under the
    dispatcher, engine attribution comes from the dispatcher's own records — never from here.

    Mapping (unchanged, and pinned by tests): the instance is `<stage>-<n>` (1-indexed replica,
    `km worker-plan`) or a bare `<stage>` name (pool size 1). Replica `n` ->
    `endpoints[(n - 1) % len(endpoints)]`; the bare name and any malformed/non-numeric suffix
    default to replica 1 (`endpoints[0]`). Returns None only when `endpoints` is empty.

    PURE and TOTAL: no I/O, and it MUST NEVER raise — historical forensics runs it over whatever
    strings a `claimed_by` column happens to hold.
    """
    if not endpoints:
        return None
    replica = 1
    _, _, suffix = instance.rpartition("-")
    if suffix.isdecimal():  # never isdigit: int('²') raises, and this must never raise (D-581)
        replica = int(suffix)
    return endpoints[(replica - 1) % len(endpoints)]


def plan_instances(pools: dict[str, int], stages: tuple[str, ...]) -> list[str]:
    """Full `km-workers@` instance list for `stages`, in `stages` order.

    A stage absent from `pools` defaults to a pool of 1 (matches today's
    single-process-per-stage behavior for any stage the profile doesn't tune).
    An EXPLICIT 0 means NO worker for the stage (session 147 D-2160 (1): `admit` and `link` until
    their handlers are built); a negative count still refuses in :func:`stage_instances`.
    """
    out: list[str] = []
    for stage in stages:
        count = int(pools.get(stage, 1))
        if count == 0:
            continue
        out.extend(stage_instances(stage, count))
    return out
