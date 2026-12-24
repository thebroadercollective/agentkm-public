"""The dispatcher's per-engine FULL-LOAD decode-rate book (plan TIMEOUT row 1; OCR-2 row 2).

PURE: no I/O, the clock is passed in. The dispatcher holds every non-stream response body at
forward end, so it is the one place that sees, per ENGINE, how many tokens a call decoded and
how long the forward took — under the load it was actually admitted at.

A sample is (end, completion_tokens / forward_seconds, load_frac), where load_frac is the MEAN of
running/cap read at the forward START (just after the ticket is presented) and at the forward END
(before the slot is released). Only LONG calls (completion_tokens >= long_tokens) on non-exempt
engines are sampled, and only FULL-LOAD samples (load_frac >= full_load_frac) are kept: the owner's
sentence says "full-load generation rate", and the rate spread across load bands is 1.5-6x
(probes/fullload_rates.out), so a lightly-loaded sample would read the engine fast.

``quantile(engine, now)`` -> ``{rate_tps, n, source, age_s}``:
  * ``full_load``      — p_q over the full-load samples inside ``window_s`` (n >= min_samples);
  * ``last_full_load`` — else p_q over the engine's most recent ``min_samples`` full-load samples,
                         with the newest one's age;
  * ``cold``           — else no rate (the client keeps its fixed timeout).

The book is telemetry: it is fed and the grant carries its answer whatever ``[llm.deadline].enabled``
says; only the CLIENT's derivation is gated by the lever. It is NOT the dead-engine detector
(R-122-29: that is token-progress liveness) — ``last_ok_at`` is only an input it offers.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from km.common.deadline import DeadlineParams


@dataclass(frozen=True)
class RateSample:
    end: float
    rate_tps: float
    load_frac: float


def load_frac_mean(start: tuple[int, int], end: tuple[int, int]) -> float:
    """Mean of running/cap at the forward's start and end — ``((8, 8), (2, 8))`` -> 0.625."""
    (rs, cs), (re_, ce) = start, end
    return ((rs / cs if cs else 0.0) + (re_ / ce if ce else 0.0)) / 2.0


def p_quantile(xs: list[float], q: float) -> float:
    """The replay's convention (probes/fl_replay.py): ``sorted(xs)[int(q * (n - 1))]``."""
    ordered = sorted(xs)
    return ordered[int(q * (len(ordered) - 1))]


class RateBook:
    def __init__(self, params: DeadlineParams, *, exempt: frozenset[str] = frozenset()) -> None:
        self.params = params
        self.exempt = exempt
        self._full: dict[str, deque[RateSample]] = {}
        self._last_ok: dict[str, float] = {}

    # ---- inputs ----------------------------------------------------------------
    def add(
        self,
        engine: str,
        *,
        end: float,
        completion_tokens: int,
        forward_s: float,
        load_frac: float,
    ) -> bool:
        """Book one completed forward. Returns whether it became a sample."""
        p = self.params
        if engine in self.exempt or completion_tokens < p.long_tokens or forward_s <= 0:
            return False
        if load_frac < p.full_load_frac:
            return False
        dq = self._full.setdefault(engine, deque())
        dq.append(RateSample(end=end, rate_tps=completion_tokens / forward_s, load_frac=load_frac))
        # Keep everything inside the window, and never fewer than min_samples (the
        # last_full_load fallback needs the engine's most recent min_samples, however old).
        horizon = end - p.window_s
        while len(dq) > p.min_samples and dq[0].end < horizon:
            dq.popleft()
        return True

    def stamp_ok(self, engine: str, at: float) -> None:
        """An admit-mode forward to ``engine`` answered 200 (offered to plan outage)."""
        self._last_ok[engine] = at

    # ---- readings ----------------------------------------------------------------
    def last_ok_age(self, engine: str, now: float) -> float | None:
        at = self._last_ok.get(engine)
        return None if at is None else round(max(0.0, now - at), 3)

    def quantile(self, engine: str, now: float) -> dict:
        p = self.params
        dq = self._full.get(engine) or deque()
        inside = [s for s in dq if s.end >= now - p.window_s]
        if len(inside) >= p.min_samples:
            return {
                "rate_tps": round(p_quantile([s.rate_tps for s in inside], p.q), 4),
                "n": len(inside),
                "source": "full_load",
                "age_s": round(max(0.0, now - inside[-1].end), 3),
            }
        if len(dq) >= p.min_samples:
            recent = list(dq)[-p.min_samples :]
            return {
                "rate_tps": round(p_quantile([s.rate_tps for s in recent], p.q), 4),
                "n": len(recent),
                "source": "last_full_load",
                "age_s": round(max(0.0, now - recent[-1].end), 3),
            }
        return {"rate_tps": None, "n": len(inside), "source": "cold", "age_s": None}
