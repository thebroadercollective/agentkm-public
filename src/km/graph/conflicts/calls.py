"""THE MODEL CALLS OF ONE DETECTION RUN, counted, and on request made WITHOUT the gateway's response cache (EVAL.18;
controller D-2235). Every model call of contradict's stage goes through this client while the conflict plane's acts are on:
the verifier's, which is never cached, and the rationale's, which production may take from the cache. The run's record
(``contradict.run``'s ``model_calls``) says how many calls went out and how many of them bypassed the cache, as counted
here on the request itself, never as intended.

``bypass``: a measurement's run. Every request carries the no-cache body, whatever its call site says; any other road to
the model than ``generate`` is refused, so that no call can go out uncounted. Asked for by
``contradict.run_contradictions(..., bypass_cache=True)`` or, for a queued job, by ``"no_cache": true`` in its payload. It
changes no answer's meaning and no default."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from typing import Any

from km.graph.errors import ContractViolation

__all__ = ["ModelCalls", "bypasses_cache"]


def bypasses_cache(extra_body: Mapping[str, Any] | None) -> bool:
    cache = (extra_body or {}).get("cache")
    return isinstance(cache, Mapping) and cache.get("no-cache") is True


class ModelCalls:
    """The stage's client, counted (module docstring). Thread-safe: the fan-outs call it."""

    def __init__(self, llm: Any, *, bypass: bool = False) -> None:
        self._llm, self._bypass = llm, bypass
        self._lock = threading.Lock()
        self._made = self._uncached = 0

    def generate(self, messages: list[dict], **kw: Any) -> str:
        from km.claims.adjudication.campaign import NO_CACHE

        if self._bypass:
            kw["extra_body"] = {**(kw.get("extra_body") or {}), **NO_CACHE}
        with self._lock:
            self._made += 1
            self._uncached += bypasses_cache(kw.get("extra_body"))
        return self._llm.generate(messages, **kw)

    def __getattr__(self, name: str) -> Any:
        if self._bypass:
            raise ContractViolation(
                "a run without the response cache reaches the model by generate alone"
            )
        return getattr(self._llm, name)

    def record(self) -> dict[str, Any]:
        return {
            "bypass_asked": self._bypass,
            "made": self._made,
            "uncached": self._uncached,
            "cache_bypassed": self._made == self._uncached,
        }
