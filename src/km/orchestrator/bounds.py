"""The longest legitimate UN-BEATEN window per model stage, by ONE arithmetic (plan TIMEOUT row 3b).

PURE: reads a toml dict, no I/O. Two existing bounds act on a SILENT worker (one that stopped
refreshing ``km.jobs.claimed_at``): the orchestrator's reaper ``[orchestrator].stale_running_timeout_s``
and ``km health``'s per-stage ``[health.jobs_stuck_age_s_by_stage]``. Neither is a per-item timeout
(R-122-21 has none) and neither is a watch alarm — each must simply COVER the longest window a
healthy worker can legitimately go without a heartbeat.

Since plan TIMEOUT row 3a the client beats before EVERY attempt, so that window is ONE attempt:

    window(stage) = poll_s                (an ADMITTED acquire; an unadmitted poll already beats)
                  + per-attempt ceiling    (generating stages: max(gateway + 100, the stage's fixed
                                            read timeout) — a derived T never exceeds the client
                                            ceiling; embed: its fixed read timeout, nothing derives)
                  + max(retry backoff)     (the sleep before the next attempt's beat; OI-1323: the caller passes
                                            the job-bound transient ladder's longest jittered step too)
                  + heartbeat_interval_s   (make_heartbeat's throttle)

The gateway value is read from its ONE mirror, ``[extraction].gateway_timeout_s``, so a mirror raise
moves every window and the lockstep test (tests/unit/orchestrator/test_unbeaten_window_lockstep.py)
reddens any bound the raise forgot. The client's retry ladder is passed IN (``retry_backoff_s``)
rather than imported, so this module stays outside the model-plane driver population.
"""

from __future__ import annotations

from dataclasses import dataclass

from km.common.deadline import load_deadline_params

#: stage -> (km.toml section carrying its fixed read timeout, key). The figure stage's VLM call
#: uses the [ocr] budget.
STAGE_TIMEOUT: dict[str, tuple[str, str]] = {
    "extract": ("extraction", "llm_read_timeout_s"),
    "ocr": ("ocr", "llm_read_timeout_s"),
    "figure": ("ocr", "llm_read_timeout_s"),
    "embed": ("embed", "llm_read_timeout_s"),
}
#: Generating stages: their per-attempt read timeout may be DERIVED up to the client ceiling.
GENERATING_STAGES = frozenset({"extract", "ocr", "figure"})
MODEL_STAGES = tuple(sorted(STAGE_TIMEOUT))


def _orch(toml: dict, key: str) -> float:
    from km.orchestrator.core import _ORCH_DEFAULTS

    return float((toml.get("orchestrator") or {}).get(key, _ORCH_DEFAULTS[key]))


def fixed_read_timeout_s(stage: str, toml: dict) -> float:
    sec, key = STAGE_TIMEOUT[stage]
    return float(toml[sec][key])


def per_attempt_ceiling_s(stage: str, toml: dict) -> float:
    """The longest any ONE attempt of ``stage`` can wait on a read."""
    fixed = fixed_read_timeout_s(stage, toml)
    if stage in GENERATING_STAGES:
        return max(load_deadline_params(toml).client_ceiling_s, fixed)
    return fixed


def unbeaten_window_s(stage: str, toml: dict, *, retry_backoff_s: tuple[float, ...]) -> float:
    """The longest legitimate un-beaten window of ``stage`` under row 3a (see the module doc)."""
    poll_s = float((toml.get("dispatch") or {}).get("poll_s", 30))
    return (
        poll_s
        + per_attempt_ceiling_s(stage, toml)
        + max(retry_backoff_s, default=0.0)
        + _orch(toml, "heartbeat_interval_s")
    )


@dataclass(frozen=True)
class Violation:
    stage: str
    bound: str
    bound_s: float
    window_s: float


def violations(windows: dict[str, float], toml: dict) -> list[Violation]:
    """Every bound that fails to COVER a stage's window.

    The reaper must be strictly ABOVE every window (at equality it reclaims a live job); a
    configured per-stage stuck bound must be at least the window (below it, a healthy call
    reads stuck — a false WARN). A stage with no per-stage row falls back to the global bound
    and is not judged here.
    """
    reaper = _orch(toml, "stale_running_timeout_s")
    stuck = (toml.get("health") or {}).get("jobs_stuck_age_s_by_stage") or {}
    out: list[Violation] = []
    for stage, window in sorted(windows.items()):
        if not reaper > window:
            out.append(Violation(stage, "orchestrator.stale_running_timeout_s", reaper, window))
        if stage in stuck and not float(stuck[stage]) >= window:
            out.append(
                Violation(stage, "health.jobs_stuck_age_s_by_stage", float(stuck[stage]), window)
            )
    return out


def mirror_relations(toml: dict, *, near_timeout_ms: float, forward_timeout_s: float) -> list[str]:
    """The three gateway-mirror relations (plan TIMEOUT row 3d); returns the ones that FAIL.

    * the dispatcher's forward timeout == gateway + 100 (it must be >= every client timeout,
      and the client ceiling IS gateway + 100);
    * ``[extraction].llm_read_timeout_s`` > gateway (a gateway 408 must beat a client ReadTimeout,
      which the fixed path re-sends x3);
    * the ledger's near-timeout line == 0.9 x gateway x 1000 ms.
    """
    p = load_deadline_params(toml)
    gw = p.gateway_s
    bad: list[str] = []
    if forward_timeout_s != p.client_ceiling_s:
        bad.append(f"forward_timeout_s {forward_timeout_s} != gateway {gw} + 100")
    if not fixed_read_timeout_s("extract", toml) > gw:
        bad.append(f"[extraction].llm_read_timeout_s <= gateway {gw}")
    if abs(near_timeout_ms - 0.9 * gw * 1000.0) > 1e-6:
        bad.append(f"NEAR_TIMEOUT_MS {near_timeout_ms} != 0.9 x gateway {gw} x 1000")
    return bad
