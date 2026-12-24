"""The job-bound transient retry ladder (OI-1323, DESIGN-OI1323-r1 section 4 (a); owner R-147-279 / R-147-280).

PURE: reads a raw toml dict, no I/O. ``[llm.transient_retry]`` (km.toml-only BY MECHANISM: ``llm.`` is not an
admin-editable prefix and no reader goes through ``effective_config``):

* ``enabled``      strict bool. CODE DEFAULT FALSE (a test config or a bare dict keeps today's ``(1, 2)``); km.toml
                   ships it ON.
* ``backoff_s``    the pauses between attempts of ONE logical call of a JOB-BOUND client
                   (``km.dispatch.client.job_bound``); ``len + 1`` attempts. THE LENGTH IS THE OWNER'S, RULED
                   (R-147-301; OI-1323 "the backoff budget is put to the owner"): km.toml ships L2
                   ``[2, 5, 10, 20, 40, 60]`` (~2.3 min of pauses). One line to change.
* ``jitter_frac``  each pause is drawn uniformly in ``[b (1 - j), b (1 + j)]`` (a per-client RNG; tests seed it).
* ``late_s``       a failure after at least this much ENGINE time (grant -> end) may have paid a generation: that
                   call keeps today's bound, at most :data:`LATE_MAX_RESENDS` re-sends in total (design a2 / m5).

Validated at load while ``enabled``: ``sum(backoff_s) <= [dispatch].hold_s`` (the admission hold that bounds every other wait of a
job-bound call).

:func:`route_transient_window_s` is the dispatcher's ``W_t`` (design c2): the trailing window in which one recovery
keeps an engine ROUTE-TRANSIENT. It is derived from the SAME table, so a ladder change moves it in one place:
``W_t = (1 + j) x sum(backoff_s) + attempts x late_s``, rounded UP to the next 10 s (420 s under L2). It is sized to
the ladder's pauses and late bound, NOT a guarantee that covers every ladder's wall time: the queue wait before each
retry is left out (review n5). That is harmless, because the free test is the RECENCY of any recovery on the engine,
not this call's own span.
"""

from __future__ import annotations

import logging
import math
import random
from dataclasses import dataclass, replace

log = logging.getLogger(__name__)

#: The most re-sends a call whose failure came LATE (engine time >= ``late_s``) gets in total: today's bound.
LATE_MAX_RESENDS = 2

_KEYS = ("enabled", "backoff_s", "jitter_frac", "late_s")


@dataclass(frozen=True)
class TransientRetry:
    enabled: bool = False
    backoff_s: tuple[float, ...] = (2.0, 5.0, 10.0, 20.0, 40.0, 60.0)
    jitter_frac: float = 0.5
    late_s: float = 30.0

    @property
    def attempts(self) -> int:
        return len(self.backoff_s) + 1

    def max_wait_s(self) -> float:
        """The longest single pause the ladder can draw (its last-largest step at full jitter)."""
        return max(self.backoff_s, default=0.0) * (1.0 + self.jitter_frac)

    def draw(self, i: int, rng: random.Random) -> float:
        """The pause before attempt ``i + 1`` (uniform in the jitter band; never negative)."""
        b = float(self.backoff_s[i])
        j = self.jitter_frac
        if j <= 0 or b <= 0:
            return max(0.0, b)
        return max(0.0, rng.uniform(b * (1.0 - j), b * (1.0 + j)))


def _number(key: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"[llm.transient_retry].{key} must be a number, got {value!r}")
    out = float(value)
    if not math.isfinite(out) or out < 0:
        raise ValueError(f"[llm.transient_retry].{key} must be finite and >= 0, got {value!r}")
    return out


def load_transient_retry(toml: dict | None, *, strict: bool = True) -> TransientRetry:
    """Read ``[llm.transient_retry]`` from a RAW toml dict; refuse anything malformed, loudly (a typo'd key, a
    non-bool ``enabled``, a negative pause, a jitter outside [0, 1), a ladder longer than ``[dispatch].hold_s``).

    ``strict=False`` (the per-client read, km.common.llm.LLMClient): a ladder longer than the configuration's
    ``hold_s`` — a DERIVED configuration with a shortened hold (a rehearsal, a test) — is logged and the long ladder
    switched OFF for that client (today's (1, 2)), instead of failing every client built from it. The shipped km.toml
    is held to the strict bound by tests/unit/common/test_transient_retry_oi1323.py."""
    if not isinstance(toml, dict):
        toml = {}
    llm = toml.get("llm") or {}
    sec = llm.get("transient_retry") if isinstance(llm, dict) else None
    sec = sec or {}
    if not isinstance(sec, dict):
        raise ValueError(f"[llm.transient_retry] must be a table, got {sec!r}")
    unknown = sorted(set(sec) - set(_KEYS))
    if unknown:
        raise ValueError(f"[llm.transient_retry] unknown key(s) {unknown}; known: {list(_KEYS)}")
    d = TransientRetry()
    enabled = sec.get("enabled", d.enabled)
    if not isinstance(enabled, bool):
        raise ValueError(f"[llm.transient_retry].enabled must be a bool, got {enabled!r}")
    raw = sec.get("backoff_s", list(d.backoff_s))
    if not isinstance(raw, list | tuple):
        raise ValueError(f"[llm.transient_retry].backoff_s must be a list, got {raw!r}")
    backoff = tuple(_number("backoff_s", x) for x in raw)
    jitter = _number("jitter_frac", sec.get("jitter_frac", d.jitter_frac))
    if not jitter < 1.0:
        raise ValueError(f"[llm.transient_retry].jitter_frac must be in [0, 1), got {jitter}")
    late_s = _number("late_s", sec.get("late_s", d.late_s))
    hold_s = float((toml.get("dispatch") or {}).get("hold_s", 900))
    out = TransientRetry(enabled=enabled, backoff_s=backoff, jitter_frac=jitter, late_s=late_s)
    if enabled and sum(backoff) > hold_s:
        msg = f"[llm.transient_retry].backoff_s sums to {sum(backoff):g} s > [dispatch].hold_s {hold_s:g}"
        if strict:
            raise ValueError(msg)
        log.warning("%s: the long transient ladder is OFF for this client", msg)
        return replace(out, enabled=False)
    return out


def route_transient_window_s(params: TransientRetry) -> float:
    """``W_t`` (design c2): ``(1 + j) x sum(backoff_s) + attempts x late_s``, rounded up to the next 10 s."""
    raw = (1.0 + params.jitter_frac) * sum(params.backoff_s) + params.attempts * params.late_s
    return float(math.ceil(raw / 10.0) * 10)
