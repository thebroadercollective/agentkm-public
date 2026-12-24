"""A0, the graph-off arm, on the served conversation path at the pin (CARD-B1-EXT E-2 (i)-(iii), D-1904 OD-1;
DESIGN-KG r1.3 1.10.4; KG-REQUIREMENTS 6.2 B-2 (a)).

A0 = no entity or page probe, no entity / map arm, no page, no claim row, no tension block, and the route decided with
no entity or page hit (by the question-shape patterns and the router's model fallback alone). It is made by WRAPPERS IN
THE CAPTURE PROCESS ONLY: module attributes the turn code looks up at call time are replaced by wrappers that are inert
on a thread with no A0 context (the ON arm is production unchanged) and act only inside ``with graph_off():``. Nothing
under src/ changes (the leg runs the pin, m-A), and no production lever is read or flipped to make the arm (EVAL.28):
each surface is forced off whatever km.toml or km.config say.

THE SURFACES AT THE PIN, one wrapper each (the bind of each is shown by the parity tests; the turn reaches them through
``km.retrieval.ask.<name>`` / module globals, never by an import the wrapper cannot reach):
  route_match   km.retrieval.router._alias_matches and _ann_matches -> [] (the alias trigram probe, the entity ANN and
                the page ANN: every hit that opens synthesis). The router still embeds the question (its vector feeds
                only those probes) and still applies the patterns and the model fallback, so A0 may make a router
                call graph-on does not (DESIGN-KG 1.10.4: reported as such).
  entity_arm    km.retrieval.hybrid.kg_pool_quota -> 0 and kg_bridge_mode -> "off" (the knowledge-graph arm, a
                union-pool source; at the pin the pool has four sources and kg is the only graph one, so "the entity
                arm" and "the map arm" are ONE surface here); km.retrieval.pool.resolved_quotas -> the kg quota 0 (the
                pool and the trace then read the lever-off arm, as production does with the quota at 0);
                km.retrieval.hybrid.run_kg_arm raises GraphOffBreach if it is ever reached under A0.
  pages         km.retrieval.ask.select_synthesis -> pages = () and scaffold_topic_pages = () (the turn concatenates
                both).
  claim_rows    km.retrieval.synth_select.build_claim_rows -> rows = () (claim_table_mode is "off" at the pin; forced).
  tensions      km.retrieval.ask._user_visible_tensions (the point path) and km.retrieval.synth_select.
                _user_visible_tensions (the synthesis path) -> ().
CONSEQUENCE, stated on every run.json: with no page, claim row or tension the synthesis context is empty, so
``synthesis_context`` returns None and EVERY A0 unit is composed by the point composer (conv_point), whatever the router
classified; the router's classification and the executed path are recorded apart.

A thread-local context that silently missed would produce ON answers labelled OFF, so every OFF unit is checked after
the turn (:func:`off_postcondition`); a violation is a tool fault (NO READING), never a unit outcome.
"""

from __future__ import annotations

import dataclasses
import functools
import importlib
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

ARM_ON = "on"
ARM_OFF = "off"
ARMS: tuple[str, ...] = (ARM_ON, ARM_OFF)
GRAPHOFF_VERSION = "convask-graphoff-v1"

#: surface -> the module attributes its wrappers replace
SURFACES: dict[str, tuple[tuple[str, str], ...]] = {
    "route_match": (
        ("km.retrieval.router", "_alias_matches"),
        ("km.retrieval.router", "_ann_matches"),
    ),
    "entity_arm": (
        ("km.retrieval.hybrid", "kg_pool_quota"),
        ("km.retrieval.hybrid", "kg_bridge_mode"),
        ("km.retrieval.hybrid", "run_kg_arm"),
        ("km.retrieval.pool", "resolved_quotas"),
    ),
    "pages": (("km.retrieval.ask", "select_synthesis"),),
    "claim_rows": (("km.retrieval.synth_select", "build_claim_rows"),),
    "tensions": (
        ("km.retrieval.ask", "_user_visible_tensions"),
        ("km.retrieval.synth_select", "_user_visible_tensions"),
    ),
}
TARGETS: tuple[tuple[str, str], ...] = tuple(t for ts in SURFACES.values() for t in ts)

#: The router's matched_by values a graph-off decision may carry (patterns and the model fallback only).
OFF_MATCHED_BY: frozenset[str] = frozenset({"pattern", "llm"})

CONSEQUENCE = (
    "A0 leaves the synthesis context empty, so every OFF unit is composed by the point composer (conv_point) "
    "whatever the router classified; the router's classification and the executed path are recorded apart"
)

_CTX = threading.local()


class GraphOffBreach(RuntimeError):
    """A graph surface ran under A0 (a wrapper that must make it unreachable was bypassed)."""


@dataclass
class OffRecord:
    """Per-unit record of the A0 wrappers: how often each surface was reached and how many items it removed."""

    reached: dict[str, int] = field(default_factory=dict)
    removed: dict[str, int] = field(default_factory=dict)

    def bump(self, surface: str, removed: int = 0) -> None:
        self.reached[surface] = self.reached.get(surface, 0) + 1
        self.removed[surface] = self.removed.get(surface, 0) + int(removed)

    def as_record(self) -> dict[str, Any]:
        return {
            "reached": dict(sorted(self.reached.items())),
            "removed": dict(sorted(self.removed.items())),
        }


class graph_off:  # noqa: N801 — a context manager named for the arm it makes
    """``with graph_off() as rec:`` runs the enclosed turn as A0 on THIS thread."""

    def __init__(self) -> None:
        self.rec = OffRecord()
        self._prev: OffRecord | None = None

    def __enter__(self) -> OffRecord:
        self._prev = getattr(_CTX, "rec", None)
        _CTX.rec = self.rec
        return self.rec

    def __exit__(self, *exc: object) -> None:
        _CTX.rec = self._prev


def active() -> OffRecord | None:
    return getattr(_CTX, "rec", None)


# ------------------------------------------------------------------------------------------ the wrappers


def _wrappers(
    orig: Mapping[tuple[str, str], Callable[..., Any]],
) -> dict[tuple[str, str], Callable[..., Any]]:
    def keep(key: tuple[str, str], fn: Callable[..., Any]) -> Callable[..., Any]:
        return functools.wraps(orig[key])(fn)

    out: dict[tuple[str, str], Callable[..., Any]] = {}

    for key in SURFACES["route_match"]:

        def probe(*a: Any, _key: tuple[str, str] = key, **kw: Any) -> Any:
            rec = active()
            if rec is None:
                return orig[_key](*a, **kw)
            rec.bump("route_match")
            return []

        out[key] = keep(key, probe)

    k_quota, k_bridge, k_arm, k_pool = SURFACES["entity_arm"]

    def kg_pool_quota(*a: Any, **kw: Any) -> Any:
        rec = active()
        if rec is None:
            return orig[k_quota](*a, **kw)
        rec.bump("entity_arm")
        return 0

    def kg_bridge_mode(*a: Any, **kw: Any) -> Any:
        if active() is None:
            return orig[k_bridge](*a, **kw)
        return "off"

    def run_kg_arm(*a: Any, **kw: Any) -> Any:
        if active() is not None:
            raise GraphOffBreach("the knowledge-graph arm ran under A0")
        return orig[k_arm](*a, **kw)

    def resolved_quotas(*a: Any, **kw: Any) -> Any:
        quotas = orig[k_pool](*a, **kw)
        if active() is None:
            return quotas
        return {**quotas, "kg": 0} if "kg" in quotas else quotas

    out[k_pool] = keep(k_pool, resolved_quotas)
    out[k_quota] = keep(k_quota, kg_pool_quota)
    out[k_bridge] = keep(k_bridge, kg_bridge_mode)
    out[k_arm] = keep(k_arm, run_kg_arm)

    (k_sel,) = SURFACES["pages"]

    def select_synthesis(*a: Any, **kw: Any) -> Any:
        ctx = orig[k_sel](*a, **kw)
        rec = active()
        if rec is None:
            return ctx
        rec.bump("pages", len(ctx.pages) + len(ctx.scaffold_topic_pages))
        return dataclasses.replace(ctx, pages=(), scaffold_topic_pages=())

    out[k_sel] = keep(k_sel, select_synthesis)

    (k_rows,) = SURFACES["claim_rows"]

    def build_claim_rows(*a: Any, **kw: Any) -> Any:
        table = orig[k_rows](*a, **kw)
        rec = active()
        if rec is None:
            return table
        rec.bump("claim_rows", len(table.rows))
        return dataclasses.replace(table, rows=())

    out[k_rows] = keep(k_rows, build_claim_rows)

    for key in SURFACES["tensions"]:

        def tensions(*a: Any, _key: tuple[str, str] = key, **kw: Any) -> Any:
            rec = active()
            if rec is None:
                return orig[_key](*a, **kw)
            rec.bump("tensions")
            return ()

        out[key] = keep(key, tensions)
    return out


@dataclass
class Installed:
    restore: dict[tuple[str, str], Callable[..., Any]]


_INSTALLED: list[Installed] = []
_LOCK = threading.Lock()


def install() -> Installed:
    """Install the A0 wrappers (process-wide, inert without a context). Refuses a second install."""
    with _LOCK:
        if _INSTALLED:
            raise RuntimeError("the graph-off wrappers are already installed in this process")
        orig = {(m, n): getattr(importlib.import_module(m), n) for m, n in TARGETS}
        for (m, n), fn in _wrappers(orig).items():
            setattr(importlib.import_module(m), n, fn)
        inst = Installed(restore=orig)
        _INSTALLED.append(inst)
        return inst


def uninstall(inst: Installed) -> None:
    with _LOCK:
        for (m, n), fn in inst.restore.items():
            setattr(importlib.import_module(m), n, fn)
        if inst in _INSTALLED:
            _INSTALLED.remove(inst)


def installed() -> bool:
    return bool(_INSTALLED)


# ------------------------------------------------------------------------------------------ the postcondition


def off_postcondition(
    *,
    router: Mapping[str, Any] | None,
    stages: Mapping[str, Any] | None,
    selected: Sequence[Mapping[str, Any]] | None,
    delivered_kinds: Sequence[str],
    tensions_rendered: Sequence[Any],
    rec: OffRecord,
) -> list[str]:
    """What every OFF unit must show after its turn (an empty list = held). Read from the stored trace row (router,
    stages, selected), the answer's delivered block kinds and rendered tensions, and the unit's wrapper record."""
    problems: list[str] = []
    r = dict(router or {})
    sig = r.get("signals") if isinstance(r.get("signals"), Mapping) else r
    hits = (sig or {}).get("probe_hits") or {}
    if hits and (int(hits.get("entities", 0)) or int(hits.get("pages", 0))):
        problems.append(f"route decided with probe hits {dict(hits)}")
    matched = set((sig or {}).get("matched_by") or ())
    if matched - OFF_MATCHED_BY:
        problems.append(f"router matched_by {sorted(matched - OFF_MATCHED_BY)}")
    if stages and "kg_arm" in stages:
        problems.append("the trace carries a knowledge-graph arm record")
    for s in selected or ():
        if s.get("kind") in ("page", "tension"):
            problems.append(f"the trace selected a {s.get('kind')}")
            break
    bad_kinds = sorted({k for k in delivered_kinds if k != "chunk"})
    if bad_kinds:
        problems.append(f"delivered block kinds {bad_kinds}")
    if tensions_rendered:
        problems.append(f"{len(tensions_rendered)} tension(s) rendered")
    if rec.reached.get("route_match", 0) == 0 and "signals" in r:
        # a router that raised leaves no signals (its warning is on router.degraded): nothing to have reached
        problems.append(
            "the route-match wrappers were never reached (the A0 context missed the router)"
        )
    if rec.reached.get("entity_arm", 0) == 0:
        problems.append(
            "the entity-arm wrapper was never reached (the A0 context missed the point path)"
        )
    return problems
