"""THE GRAPH ON THE ASK PATH: GraphArms, its two sources and the per-ask seam (DESIGN-KG r1.6 1.10.4; K3 lane L7).

ONE typed value decides, per ask, what the knowledge graph may add to an answer: :class:`GraphArms`. It has TWO sources
and never mixes them:

  * PRODUCTION (``source = "levers"``): today's ask, plus whatever [graph.retrieval] lever is on (km.toml-only, read
    ONLY through :func:`km.graph.contract.levers.graph_levers`). With every lever off it IS today's ask, byte for byte
    (tests/integration/retrieval/test_graph_lever_off_pin.py, the A0 pin recorded on main before this lane).
  * AN EVALUATION'S REQUEST (``source = "request"``): one rung of 1.10.4, set by the driver around the ask with
    :func:`graph_arms_request`. Under a request NO graph lever is read (EVAL.28: an instrument never inherits a
    production lever it measures), not even for the tension block, whose visibility the request states itself.

THE RUNGS (1.10.4; cumulative):
  A0  GRAPH-OFF: no link, no entity or page probe, no map arm, no F-5, no page, no tension block, no H-NAMES. The route
      is the question-shape patterns and the router's model fallback alone (so A0 may make a router call the graph
      would not have: reported, as 1.10.4 says).
  A1  the link (F-1, with its description probe F-4 and the bridge F-2 where configured), H-MAP, H-NAMES; no pages.
  A2  A1 + pages: by the link, the page probe and F-5 (which hands over pages only).
  A3  A2 + conflict handling (the tension block, machine-settled rows by the certified ':show' gate).
  SV-2 (``keyword_terms_from_link``) rides in NO rung: it is its own lever and its own rung (1.10.4); a request sets it
  explicitly.

NO MODEL CALL is added by any rung (1.10's rule): each one is index lookups whose results compete INSIDE today's context
budget (composer.fit_context_v2). SV-2 REMOVES a call.

THE TRACE records, only when the ask is not today's, ``stages.graph``: the arms, each graph step's milliseconds
(``ms.<step>``) and its counts, beside the rerank stage's own time (``timings_ms.rerank``), so a reading takes the rerank
time per rung from the trace (1.10.5).
"""

from __future__ import annotations

import contextvars
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from km.common.config import ConfigError, cfg_value
from km.graph.contract.levers import graph_levers

__all__ = [
    "RUNGS",
    "SOURCE_LEVERS",
    "SOURCE_REQUEST",
    "GraphArms",
    "GraphRecord",
    "arms_for_rung",
    "arms_from_levers",
    "current_request",
    "graph_arms_request",
    "resolve_graph_arms",
    "validate_graph_arms",
]

SOURCE_LEVERS = "levers"
SOURCE_REQUEST = "request"
RUNGS: tuple[str, ...] = ("A0", "A1", "A2", "A3")
#: the bridge's modes (km.retrieval.hybrid.KG_BRIDGE_MODES, the same three)
BRIDGE_MODES: tuple[str, ...] = ("off", "translit", "translit_en")

#: the evaluation rungs' own values where the design leaves a number to the reading (1.10.2: "the page count per answer
#: ... levers set from the trial's reads"); a driver states its own with :func:`arms_for_rung`'s keywords.
RUNG_MAP_QUOTA = 20
RUNG_PAGES_MAX = 3


@dataclass(frozen=True)
class GraphArms:
    """What the graph may add to ONE ask. Production values are today's (the three ``*_probe`` / ``tensions`` flags on,
    every graph rung off); a request states every field."""

    source: str = SOURCE_LEVERS
    rung: str = SOURCE_LEVERS
    #: today's router probes: the alias trigram + the entity description ANN, and the page ANN (A0 turns both off)
    entity_probe: bool = True
    page_probe: bool = True
    #: the tension block (A0 .. A2: none). Production: today's [contradiction].user_visible decides, as before.
    tensions: bool = True
    #: F-1 THE LINK (kg_match re-based): admission by standing and mentions, the Farsi columns
    link: bool = False
    #: H-MAP: the map arm's places in the ONE rerank pool (0 = no arm)
    map_quota: int = 0
    #: H-NAMES: a linked entity's name forms in the other keyword languages, ONE concept each
    names: bool = False
    #: H-PAGE: the graph's pages per answer (the link's and F-5's), placed before the probe's; 0 = none
    pages_max: int = 0
    #: F-5: the pages of the entities the selected passages name (pages only)
    f5: bool = False
    #: SV-2: an exact, specific link hit's name forms ARE the keyword concepts; the keyword model call is skipped
    keyword_terms_from_link: bool = False
    #: REQUEST ONLY: whether a machine-settled conflict may show (A3). Production reads [graph.conflict].acts in
    #: km.graph.conflicts.plane.machine_show, never this field.
    conflict_acts: bool = False
    #: REQUEST ONLY: the cross-script bridge inside the link (F-2): "off" | "translit" | "translit_en". Production reads
    #: retrieval.redesign.kg_bridge (km.retrieval.hybrid.kg_bridge_mode), never this field.
    bridge: str = "off"

    @property
    def today(self) -> bool:
        """The production ask with no graph lever on: today's code path, call for call."""
        return self == GraphArms()

    @property
    def any_rung(self) -> bool:
        return (
            self.link
            or self.map_quota > 0
            or self.names
            or self.pages_max > 0
            or self.f5
            or self.keyword_terms_from_link
        )

    def as_record(self) -> dict[str, Any]:
        return asdict(self)


def arms_from_levers(toml: Mapping[str, Any]) -> GraphArms:
    """PRODUCTION: today's ask plus the [graph.retrieval] levers (strict reader: a typo refuses, it never reads off)."""
    g = graph_levers(toml)
    return GraphArms(
        link=g.retrieval_link,
        map_quota=g.retrieval_map_quota,
        names=g.retrieval_names,
        pages_max=g.retrieval_pages_max,
        f5=g.retrieval_f5,
        keyword_terms_from_link=g.retrieval_keyword_terms_from_link,
    )


def arms_for_rung(
    rung: str,
    *,
    map_quota: int = RUNG_MAP_QUOTA,
    pages_max: int = RUNG_PAGES_MAX,
    keyword_terms_from_link: bool = False,
    bridge: str = "off",
) -> GraphArms:
    """AN EVALUATION'S rung (1.10.4), every field stated: nothing of it comes from a production lever. Under a request
    the session-111 dark KG arm never runs (the link supersedes it) and the bridge is ``bridge`` (A1 and up)."""
    if rung not in RUNGS:
        raise ValueError(f"a graph rung is one of {RUNGS}")
    if bridge not in BRIDGE_MODES:
        raise ValueError(f"a request's bridge is one of {BRIDGE_MODES}")
    a0 = GraphArms(
        source=SOURCE_REQUEST,
        rung=rung,
        entity_probe=False,
        page_probe=False,
        tensions=False,
        keyword_terms_from_link=keyword_terms_from_link,
    )
    if rung == "A0":
        return a0
    a1 = replace(a0, link=True, map_quota=map_quota, names=True, bridge=bridge)
    if rung == "A1":
        return a1
    a2 = replace(a1, page_probe=True, pages_max=pages_max, f5=True)
    if rung == "A2":
        return a2
    return replace(a2, tensions=True, conflict_acts=True)


_REQUEST: contextvars.ContextVar[GraphArms | None] = contextvars.ContextVar(
    "km_graph_arms_request", default=None
)


@contextmanager
def graph_arms_request(arms: GraphArms) -> Iterator[GraphArms]:
    """THE PER-ASK SEAM of an evaluation driver: every ask run inside the block (on this thread) takes ``arms`` and reads
    no graph lever. Only a request-sourced value is accepted (:func:`arms_for_rung`)."""
    if arms.source != SOURCE_REQUEST:
        raise ValueError(
            "graph_arms_request takes a request's arms (arms_for_rung), never the levers'"
        )
    token = _REQUEST.set(arms)
    try:
        yield arms
    finally:
        _REQUEST.reset(token)


def current_request() -> GraphArms | None:
    """The evaluation's arms when a request is open on this thread, else None (production). A PERSONAL ask never takes
    one (C-4: the graph's rungs are corpus-plane reads, and run_point_path gives a personal ask GraphArms() before it
    reads the seam), so its synthesis context and its tension block stay today's under an open request too."""
    req = _REQUEST.get()
    if req is None or not _personal_ask():
        return req
    return None


def _personal_ask() -> bool:
    """km.retrieval.hybrid.personal_request's test without its refusal (that refusal is the point path's, which runs
    first): a request store is bound, or the plane is personal."""
    from km.common.db import current_plane
    from km.pus.scope import current_store_id

    return current_store_id() is not None or current_plane() == "personal"


def resolve_graph_arms(cfg: Any) -> GraphArms:
    """The ask's arms, decided ONCE at the point path's start: the open request's, else the levers' (validated)."""
    req = _REQUEST.get()
    arms = req if req is not None else arms_from_levers(_toml(cfg))
    validate_graph_arms(arms, cfg)
    return arms


def _toml(cfg: Any) -> dict[str, Any]:
    toml = getattr(cfg, "toml", cfg)
    return toml if isinstance(toml, dict) else {}


def validate_graph_arms(arms: GraphArms, cfg: Any) -> None:
    """REFUSES (ConfigError) a combination that could never act, or that would run two entity arms in one ask: a lever
    that can never act is a silent no-op (the kg_bridge_mode rule of hybrid.py)."""
    if arms.today:
        return
    toml = _toml(cfg)
    kg_quota = cfg_value(toml, "retrieval.redesign.pool_quota_kg", 0)
    request = arms.source == SOURCE_REQUEST
    # a request never runs the dark arm (run_point_path sets its quota to 0), so only production can hold both
    if not request and arms.link and isinstance(kg_quota, int) and kg_quota > 0:
        raise ConfigError(
            "the graph's link supersedes retrieval.redesign.pool_quota_kg (DESIGN-KG 5.4): set the old KG arm's "
            "quota to 0 before [graph.retrieval].link is on (one entity link per ask)"
        )
    if (arms.map_quota > 0 or arms.names or arms.keyword_terms_from_link) and not arms.link:
        raise ConfigError(
            "[graph.retrieval] map_quota / names / keyword_terms_from_link hand over what THE LINK found: they need "
            "[graph.retrieval].link on"
        )
    if arms.map_quota > 0:
        mode = cfg_value(toml, "retrieval.redesign.pool_mode", "rrf_truncate")
        if mode != "union_quotas":
            raise ConfigError(
                "[graph.retrieval].map_quota needs retrieval.redesign.pool_mode = 'union_quotas': the map arm is a "
                "union-pool source, never a fourth RRF-truncated arm (DESIGN-KG 1.10.2 H-MAP)"
            )
    if arms.names or arms.keyword_terms_from_link:
        mode = cfg_value(toml, "retrieval.redesign.keyword_mode", "off")
        if mode != "llm_terms":
            raise ConfigError(
                "[graph.retrieval] names / keyword_terms_from_link act on the concept-counting keyword leg: they need "
                "retrieval.redesign.keyword_mode = 'llm_terms'"
            )
    if arms.f5 and arms.pages_max == 0:
        raise ConfigError("[graph.retrieval].f5 hands over pages only: it needs pages_max > 0")
    if arms.pages_max > 0 and not (arms.link or arms.f5):
        raise ConfigError(
            "[graph.retrieval].pages_max > 0 has no source: turn on link (the linked entities' pages) or f5"
        )


@dataclass
class GraphRecord:
    """``stages.graph`` of one ask: the arms, each graph step's time and its counts (ids never; counts only)."""

    arms: GraphArms
    ms: dict[str, float] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        t0 = time.perf_counter()
        try:
            yield
        finally:
            self.ms[name] = round(self.ms.get(name, 0.0) + (time.perf_counter() - t0) * 1000.0, 3)

    def count(self, name: str, n: int) -> None:
        self.counts[name] = self.counts.get(name, 0) + int(n)

    def as_record(self) -> dict[str, Any]:
        return {"arms": self.arms.as_record(), "ms": dict(self.ms), "counts": dict(self.counts)}
