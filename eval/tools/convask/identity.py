"""Engine identity for a convask leg (CLAUDE.md recurring mistake 5; R-136-88).

The serving arrangement is READ, never assumed: every alias the leg touches gets its engine-reported serve identity
(``km.common.serving.engine_serve_identity``: gateway route -> the engine's ``/v1/models`` + ``/version`` +
``vllm:cache_config_info``) at the leg's START, at its END and at every interval check in between. A compared field
that moves, or an alias that becomes unreadable after it was read at the start, VOIDS the leg and stops it
(``gpu_memory_utilization`` is not a compared field — report-only).

The reader is injectable; tests pass fakes. The live reader goes through the gateway only (never host-direct).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

#: The aliases a conversational turn can reach on the retrieval plane (embeds, keyword/router/compose/interpret on
#: km-generate, rerank) plus the judge alias. The leg names its own list; this is the default.
DEFAULT_ALIASES: tuple[str, ...] = (
    "km-generate",
    "km-embed-text-retrieval",
    "km-embed-visual-retrieval",
    "km-rerank",
)

Reader = Callable[[str], "dict[str, Any] | None"]


def live_reader(base_url: str | None, api_key: str | None) -> Reader:  # pragma: no cover - live
    from km.common.serving import engine_serve_identity

    def read(alias: str) -> dict[str, Any] | None:
        return engine_serve_identity(alias, base_url=base_url, api_key=api_key)

    return read


def read_all(aliases: Sequence[str], reader: Reader) -> dict[str, dict[str, Any] | None]:
    return {a: reader(a) for a in aliases}


def compare(start: Mapping[str, Any], now: Mapping[str, Any]) -> dict[str, Any]:
    """``{"changed": {alias: {field: [start, now]}}, "unreadable": [alias...]}`` over the compared fields.

    An alias read at the start and unreadable now is ``unreadable`` (a void: the leg can no longer show the serve
    is the one it started on). An alias unreadable at the START is refused before the leg runs (:func:`refuse_start`).
    """
    from km.common.serving import compare_serve_identity

    changed: dict[str, Any] = {}
    unreadable: list[str] = []
    for alias, rec0 in start.items():
        rec1 = now.get(alias)
        if rec0 is None:
            continue
        if rec1 is None:
            unreadable.append(alias)
            continue
        diff, _unread = compare_serve_identity(rec0, rec1)
        if diff:
            changed[alias] = diff
    return {"changed": changed, "unreadable": sorted(unreadable)}


def refuse_start(start: Mapping[str, Any]) -> list[str]:
    """Aliases whose identity could not be read at the start (or reads with no root): the leg must not run."""
    return sorted(a for a, r in start.items() if r is None or not r.get("root"))


@dataclass
class IdentityWatch:
    """Start / interval / end identity reads with void-on-change. ``void`` once set never clears."""

    aliases: tuple[str, ...]
    reader: Reader
    start: dict[str, Any] = field(default_factory=dict)
    checks: list[dict[str, Any]] = field(default_factory=list)
    void: dict[str, Any] | None = None

    def begin(self) -> list[str]:
        self.start = read_all(self.aliases, self.reader)
        return refuse_start(self.start)

    def check(self, label: str) -> bool:
        """Re-read and compare; returns True while the leg is still valid."""
        now = read_all(self.aliases, self.reader)
        diff = compare(self.start, now)
        rec = {"label": label, **diff}
        self.checks.append(rec)
        if (diff["changed"] or diff["unreadable"]) and self.void is None:
            self.void = rec
        return self.void is None

    def record(self) -> dict[str, Any]:
        """Manifest block: per alias the start identity's compared fields + every check's verdict."""
        keep = (
            "served_id",
            "root",
            "max_model_len",
            "vllm_version",
            "cache_dtype",
            "block_size",
            "enable_prefix_caching",
            "engine",
            "read_at",
        )
        return {
            "aliases": list(self.aliases),
            "start": {
                a: (None if r is None else {k: r.get(k) for k in keep})
                for a, r in self.start.items()
            },
            "checks": self.checks,
            "void": self.void,
        }


# ------------------------------------------------------------------ prefix-cache counters (report-only)
#
# R2-N4 / R1-F11: whether vLLM prefix caching saves anything on conversation turns is a HYPOTHESIS. The composer's
# streamed call carries no usage block (km.common.llm's stream path parses none), so per-call cached-token counts are
# not available; the engine's own counters are read instead at the leg's start and end. They are ENGINE-wide (any
# other traffic on the engine is in them): a report-only reading, never a gate.

PREFIX_CACHE_PREFIX = "vllm:prefix_cache_"


def parse_prefix_cache(metrics_text: str | None) -> dict[str, float]:
    """Sum every ``vllm:prefix_cache_*`` sample by metric name (labels dropped; ``_created`` samples skipped)."""
    out: dict[str, float] = {}
    for line in (metrics_text or "").splitlines():
        if not line.startswith(PREFIX_CACHE_PREFIX):
            continue
        name = line.split("{", 1)[0].split(" ", 1)[0]
        if name.endswith("_created"):
            continue
        try:
            value = float(line.rsplit(" ", 1)[-1])
        except ValueError:
            continue
        out[name] = out.get(name, 0.0) + value
    return out


def counter_delta(
    start: dict[str, float] | None, end: dict[str, float] | None
) -> dict[str, float] | None:
    if not start or not end:
        return None
    return {k: end[k] - start[k] for k in sorted(set(start) & set(end))}


def live_prefix_cache_reader(
    alias: str, base_url: str | None, api_key: str | None
) -> Callable[[], dict[str, float] | None]:  # pragma: no cover - live
    from km.common.serving import gateway_alias_routes, http_get_text

    def read() -> dict[str, float] | None:
        route = gateway_alias_routes(base_url, api_key, timeout_s=8.0).get(alias)
        if route is None:
            return None
        root = str(route.api_base).rstrip("/").removesuffix("/v1")
        return parse_prefix_cache(http_get_text(root + "/metrics", timeout_s=8.0)) or None

    return read
