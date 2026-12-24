"""THE LEVER VIEW: one typed reader of the new graph's km.toml levers (DESIGN-KG r1.5 A-5, 5.4 THE LEVERS) and of the
removal routine's (PLAN-W11DEL r1 LEVERS; r0 2.2).

ALL km.toml-ONLY and ALL OFF AT LANDING (A-5; the [adjudication] pattern): no key sits under an admin-editable prefix
and "graph." / "removal." are excluded from admin editing outright (src/km/common/config.py
ADMIN_EDITABLE_EXCLUDE_PREFIXES), so no admin-editable km.config row can ever shadow one (the seed writes each key's
row with admin_editable = false, which the overlay never reads); a flip is a km.toml VALUE change (a code
review, no gate: DEP.02, DEP.03) and takes effect at the full worker restart (DEP.07).

A Wave B reader reads a lever ONLY through :func:`graph_levers` / :func:`removal_levers` / :func:`intake_levers`.
WHICH DICT: the ``Config.toml`` the caller holds. In a stage handler ``ctx.config.toml`` is the worker's EFFECTIVE view
(km.toml with the admin-editable km.config rows laid over it); in a process with no overlay it is the raw file. The two
are EQUAL for every key read here, because none can have an admin-editable row (pinned by
tests/unit/graph/contract/test_levers.py); only a row flagged admin_editable by hand in SQL could part them. A reader
therefore builds no second view and calls load_config() for none. Each reader is STRICT: an unknown key
or a value of the wrong type or outside its closed set raises ContractViolation naming the key (never the value), so
a typo can never read as "off".

At CF-1 NO production code path calls these readers (the "unread at L1a" probe of PLAN-K3 r0 L1 TESTS), except the
two health producers of km.health.checks.graph, which read their lever FIRST and return before any query while it is
off (DEP.05: main is a latent deploy).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from km.graph.contract.vocab import (
    ADMIT_CELLS,
    MERGE_CELLS,
    MERGE_MODES,
    PAGE_STANDING_MODES,
    RESIDUE_MODES,
    TERM_TREATMENTS,
    is_map_method,
    require,
)
from km.graph.errors import ContractViolation

__all__ = [
    "GRAPH_LEVER_DEFAULTS",
    "INTAKE_LEVER_DEFAULTS",
    "INTAKE_SOURCE_MODES",
    "REMOVAL_LEVER_DEFAULTS",
    "GraphLevers",
    "IntakeLevers",
    "MergeCell",
    "RemovalLevers",
    "graph_levers",
    "intake_levers",
    "removal_levers",
]

#: [intake].source_mode (PLAN-W11DEL r0 2.2): "drop" = today's watcher (the dropped file is removed once ingested);
#: "readonly" = the watched directory holds source originals: never delete, never die (R-147-72; OI-1213).
INTAKE_SOURCE_MODES: tuple[str, ...] = ("drop", "readonly")


@dataclass(frozen=True)
class MergeCell:
    """[graph.merge.cells.<cell>]: the cell's mode and whether J-K runs there (K2-S2 (a), R-147-69)."""

    mode: str = "off"
    key_join: bool = False


def _off_cells() -> Mapping[str, MergeCell]:
    return MappingProxyType({c: MergeCell() for c in MERGE_CELLS})


def _rules_cells() -> Mapping[str, str]:
    return MappingProxyType(dict.fromkeys(ADMIT_CELLS, "rules"))


@dataclass(frozen=True)
class GraphLevers:
    """Every [graph.*] lever of DESIGN-KG 5.4, with its landing (OFF) value as the default."""

    enabled: bool = False
    terms: str = "entity"
    admit_residue: Mapping[str, str] = field(default_factory=_rules_cells)
    merge_test_switch: bool = False
    merge_cells: Mapping[str, MergeCell] = field(default_factory=_off_cells)
    pages_standing: str = "off"
    pages_withdraw_on_nonpublish: bool = False
    pages_off_floor_min_facts: int = 3
    pages_off_floor_min_passages: int = 1
    property_method: str = "off"
    hide_categories: tuple[str, ...] = ()
    hide_unresolved_reference: bool = False
    conflict_acts: bool = False
    retrieval_link: bool = False
    retrieval_map_quota: int = 0
    retrieval_f5: bool = False
    retrieval_names: bool = False
    retrieval_pages_max: int = 0
    retrieval_keyword_terms_from_link: bool = False
    link_stated: str = "off"
    link_m3: str = "ported"
    link_year: str = "either"
    #: OI-1364, D-3706: an ingest asks its open pairs again by itself. ON where nothing is said: an off switch of that path
    link_reask: bool = True
    merge_strict_json: bool = False
    #: LINKPERF stage 1 (R-147-295 S1-4; DESIGN-LINKPERF r2.1 3 B): the new ways of asking the link decider, each its own
    #: switch, all OFF at landing. ON moves the link scoring sha (:meth:`asking`), so a lit cell needs its own certificate.
    link_reply: str = "json"
    link_sides: str = "each"
    link_group: bool = False
    link_pack: str = "full"
    #: R-147-343: "located" = no listing as evidence (OI-1366), the passage cut where the name stands, the start of its document
    link_evidence: str = "plain"
    #: R-147-341: the first pass is asked twice; "unsure" = the second time only for the pairs whose first answer was not sure,
    #: named in a line of their own; "repeat" = the same request word for word, sent only where a pair was not sure
    link_second_look: str = "all"
    #: R-147-341: the merge cells in which a SAME that every look gave at 0.97 or more is not asked again with its sides
    #: swapped (the containment question stays). By cell: what that look stops differs by cell (DESIGN-LINKPERF r2.1 C1)
    link_swap_spared: tuple[str, ...] = ()
    #: R-147-341: a pair that only the vectors proposed is asked a short question first ("vectors"): names, type, a sentence, a
    #: passage; a sure "different" sets it aside, all else goes to the full question (km.graph.link.asking, SHORT_*)
    link_short: str = "off"
    #: R-147-341: the merge cells in which both looks of the first pass are asked without the two sides' claims (their names,
    #: passages and the count of the claims stay); a merge's re-asks show them all, so no join is made without them. BY CELL
    #: (R-147-155), and a cell is named here on evidence only: of the seven read, Persian lost right joins without them
    link_first_without_claims: tuple[str, ...] = ()
    #: R-147-341: of the pairs of ONE two names, "each" is asked at once, or "one_first": a DIFFERENT on two names keeps all
    #: their holders apart (V-DIFF), so the others are asked only if the first is none. It says when a pair is asked: no sha
    link_names: str = "each"
    #: R-147-341: a merge's re-asks "in_turn" in their batch's thread, or "beside" the other calls. The requests are the same,
    #: so it is no way of asking and moves no sha
    link_recheck: str = "in_turn"

    def asking(self) -> dict[str, str]:
        """The new ways of asking that are ON, by name (B7 compact reply, B6 sides shown once, B5 group confirmation, B3
        compact pack). Empty while all are off: the scoring sha is then today's byte for byte."""
        out: dict[str, str] = {}
        if self.link_reply != "json":
            out["reply"] = self.link_reply
        if self.link_sides != "each":
            out["sides"] = self.link_sides
        if self.link_group:
            out["group"] = "confirm"
        if self.link_pack != "full":
            out["pack"] = self.link_pack
        if self.link_evidence != "plain":
            out["evidence"] = self.link_evidence
        if self.link_short != "off":
            out["short"] = self.link_short
        if self.link_first_without_claims:
            out["first_without_claims"] = ",".join(self.link_first_without_claims)
        if self.link_second_look != "all":
            out["second_look"] = self.link_second_look
        if self.link_swap_spared:
            out["swap_spared"] = ",".join(self.link_swap_spared)
        return out

    def link_rules(self) -> dict[str, str]:
        """Only changes to what the model sees or what can pass a floor re-key the plane (``link_year`` and
        ``link_reask`` are neither: they say which pairs reach the model, and when)."""
        rules: dict[str, str] = {}
        if self.link_stated == "evidence":
            rules["stated"] = self.link_stated
        if self.link_m3 == "own_passage":
            rules["m3"] = self.link_m3
        return rules


@dataclass(frozen=True)
class RemovalLevers:
    """[removal] (PLAN-W11DEL r1 LEVERS). max_batch and lock_timeout_s are set from rehearsal R-1's measured worst case
    before [removal].enabled goes on; their landing values are the conservative ones."""

    enabled: bool = False
    max_batch: int = 1
    lock_timeout_s: int = 30
    retire_unevidenced: bool = False


@dataclass(frozen=True)
class IntakeLevers:
    """The two [intake] keys W11-DEL adds (the section's other keys are intake's own, not read here)."""

    source_mode: str = "drop"
    version_hold: bool = False


#: The landing values, as km.toml carries them (pinned against km.toml by tests/unit/graph/contract/test_levers.py).
GRAPH_LEVER_DEFAULTS = GraphLevers()
REMOVAL_LEVER_DEFAULTS = RemovalLevers()
INTAKE_LEVER_DEFAULTS = IntakeLevers()


def _table(node: object, where: str) -> Mapping[str, Any]:
    if node is None:
        return {}
    if not isinstance(node, Mapping):
        raise ContractViolation(f"[{where}] must be a table")
    return node


def _bool(t: Mapping[str, Any], key: str, default: bool, where: str) -> bool:
    v = t.get(key, default)
    if not isinstance(v, bool):
        raise ContractViolation(f"[{where}].{key} must be a boolean")
    return v


def _int(t: Mapping[str, Any], key: str, default: int, where: str, *, minimum: int = 0) -> int:
    v = t.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int) or v < minimum:
        raise ContractViolation(f"[{where}].{key} must be an integer >= {minimum}")
    return v


def _str(t: Mapping[str, Any], key: str, default: str, where: str) -> str:
    v = t.get(key, default)
    if not isinstance(v, str):
        raise ContractViolation(f"[{where}].{key} must be a string")
    return v


def _only(t: Mapping[str, Any], allowed: set[str], where: str) -> None:
    extra = sorted(set(t) - allowed)
    if extra:
        raise ContractViolation(f"[{where}] has keys outside the contract: {', '.join(extra)}")


def graph_levers(toml: Mapping[str, Any]) -> GraphLevers:
    """The [graph] levers of a ``Config.toml`` dict (the module's WHICH DICT). A missing section or key reads its OFF value."""
    g = _table(toml.get("graph"), "graph")
    _only(
        g,
        {
            "enabled",
            "terms",
            "admit",
            "link",
            "merge",
            "pages",
            "property",
            "hide",
            "conflict",
            "retrieval",
        },
        "graph",
    )
    d = GRAPH_LEVER_DEFAULTS

    admit = _table(g.get("admit"), "graph.admit")
    _only(admit, {"cells"}, "graph.admit")
    acells = _table(admit.get("cells"), "graph.admit.cells")
    _only(acells, set(ADMIT_CELLS), "graph.admit.cells")
    residue: dict[str, str] = {}
    for cell in ADMIT_CELLS:
        where = f"graph.admit.cells.{cell}"
        t = _table(acells.get(cell), where)
        _only(t, {"residue"}, where)
        residue[cell] = require(
            _str(t, "residue", "rules", where), RESIDUE_MODES, f"[{where}].residue"
        )

    link = _table(g.get("link"), "graph.link")
    asks = {
        "reply",
        "sides",
        "group",
        "pack",
        "evidence",
        "second_look",
        "swap_spared",
        "short",
        "first_without_claims",
    }
    _only(link, {"stated", "m3", "year", "reask", "recheck", "names"} | asks, "graph.link")
    spared = link.get("swap_spared", [])
    if not isinstance(spared, list) or not set(map(str, spared)) <= set(MERGE_CELLS):
        raise ContractViolation("[graph.link].swap_spared must be a list of merge cells")
    bare = link.get("first_without_claims", [])
    if not isinstance(bare, list) or not set(map(str, bare)) <= set(MERGE_CELLS):
        raise ContractViolation("[graph.link].first_without_claims must be a list of merge cells")
    merge = _table(g.get("merge"), "graph.merge")
    _only(merge, {"test_switch", "cells", "strict_json"}, "graph.merge")
    mcells = _table(merge.get("cells"), "graph.merge.cells")
    _only(mcells, set(MERGE_CELLS), "graph.merge.cells")
    cells: dict[str, MergeCell] = {}
    for cell in MERGE_CELLS:
        where = f"graph.merge.cells.{cell}"
        t = _table(mcells.get(cell), where)
        _only(t, {"mode", "key_join"}, where)
        cells[cell] = MergeCell(
            mode=require(_str(t, "mode", "off", where), MERGE_MODES, f"[{where}].mode"),
            key_join=_bool(t, "key_join", False, where),
        )

    pages = _table(g.get("pages"), "graph.pages")
    _only(
        pages,
        {"standing", "withdraw_on_nonpublish", "off_floor_min_facts", "off_floor_min_passages"},
        "graph.pages",
    )
    prop = _table(g.get("property"), "graph.property")
    _only(prop, {"method"}, "graph.property")
    method = _str(prop, "method", d.property_method, "graph.property")
    if not is_map_method(method):
        raise ContractViolation("[graph.property].method is not a contract method")
    hide = _table(g.get("hide"), "graph.hide")
    _only(hide, {"categories", "unresolved_reference"}, "graph.hide")
    cats = hide.get("categories", [])
    if not isinstance(cats, list) or not all(isinstance(c, str) and c for c in cats):
        raise ContractViolation("[graph.hide].categories must be a list of category ids")
    conflict = _table(g.get("conflict"), "graph.conflict")
    _only(conflict, {"acts"}, "graph.conflict")
    r = _table(g.get("retrieval"), "graph.retrieval")
    _only(
        r,
        {"link", "map_quota", "f5", "names", "pages_max", "keyword_terms_from_link"},
        "graph.retrieval",
    )
    return GraphLevers(
        enabled=_bool(g, "enabled", d.enabled, "graph"),
        terms=require(_str(g, "terms", d.terms, "graph"), TERM_TREATMENTS, "[graph].terms"),
        admit_residue=MappingProxyType(residue),
        link_stated=require(
            _str(link, "stated", d.link_stated, "graph.link"),
            ("off", "propose", "evidence"),
            "[graph.link].stated",
        ),
        link_m3=require(
            _str(link, "m3", d.link_m3, "graph.link"), ("ported", "own_passage"), "[graph.link].m3"
        ),
        link_year=require(
            _str(link, "year", d.link_year, "graph.link"), ("either", "both"), "[graph.link].year"
        ),
        link_reask=_bool(link, "reask", d.link_reask, "graph.link"),
        link_reply=require(
            _str(link, "reply", d.link_reply, "graph.link"),
            ("json", "compact"),
            "[graph.link].reply",
        ),
        link_sides=require(
            _str(link, "sides", d.link_sides, "graph.link"), ("each", "once"), "[graph.link].sides"
        ),
        link_group=_bool(link, "group", d.link_group, "graph.link"),
        link_pack=require(
            _str(link, "pack", d.link_pack, "graph.link"), ("full", "compact"), "[graph.link].pack"
        ),
        link_evidence=require(
            _str(link, "evidence", d.link_evidence, "graph.link"),
            ("plain", "located"),
            "[graph.link].evidence",
        ),
        link_second_look=require(
            _str(link, "second_look", d.link_second_look, "graph.link"),
            ("all", "unsure", "repeat"),
            "[graph.link].second_look",
        ),
        link_swap_spared=tuple(sorted(set(spared))),
        link_short=require(
            _str(link, "short", d.link_short, "graph.link"),
            ("off", "vectors"),
            "[graph.link].short",
        ),
        link_first_without_claims=tuple(sorted(set(bare))),
        link_names=require(
            _str(link, "names", d.link_names, "graph.link"),
            ("each", "one_first"),
            "[graph.link].names",
        ),
        link_recheck=require(
            _str(link, "recheck", d.link_recheck, "graph.link"),
            ("in_turn", "beside"),
            "[graph.link].recheck",
        ),
        merge_test_switch=_bool(merge, "test_switch", d.merge_test_switch, "graph.merge"),
        merge_strict_json=_bool(merge, "strict_json", d.merge_strict_json, "graph.merge"),
        merge_cells=MappingProxyType(cells),
        pages_standing=require(
            _str(pages, "standing", d.pages_standing, "graph.pages"),
            PAGE_STANDING_MODES,
            "[graph.pages].standing",
        ),
        pages_withdraw_on_nonpublish=_bool(
            pages, "withdraw_on_nonpublish", d.pages_withdraw_on_nonpublish, "graph.pages"
        ),
        pages_off_floor_min_facts=_int(
            pages, "off_floor_min_facts", d.pages_off_floor_min_facts, "graph.pages", minimum=1
        ),
        pages_off_floor_min_passages=_int(
            pages,
            "off_floor_min_passages",
            d.pages_off_floor_min_passages,
            "graph.pages",
            minimum=1,
        ),
        property_method=method,
        hide_categories=tuple(cats),
        hide_unresolved_reference=_bool(
            hide, "unresolved_reference", d.hide_unresolved_reference, "graph.hide"
        ),
        conflict_acts=_bool(conflict, "acts", d.conflict_acts, "graph.conflict"),
        retrieval_link=_bool(r, "link", d.retrieval_link, "graph.retrieval"),
        retrieval_map_quota=_int(r, "map_quota", d.retrieval_map_quota, "graph.retrieval"),
        retrieval_f5=_bool(r, "f5", d.retrieval_f5, "graph.retrieval"),
        retrieval_names=_bool(r, "names", d.retrieval_names, "graph.retrieval"),
        retrieval_pages_max=_int(r, "pages_max", d.retrieval_pages_max, "graph.retrieval"),
        retrieval_keyword_terms_from_link=_bool(
            r, "keyword_terms_from_link", d.retrieval_keyword_terms_from_link, "graph.retrieval"
        ),
    )


def removal_levers(toml: Mapping[str, Any]) -> RemovalLevers:
    """The [removal] levers of a ``Config.toml`` dict."""
    t = _table(toml.get("removal"), "removal")
    _only(t, {"enabled", "max_batch", "lock_timeout_s", "retire_unevidenced"}, "removal")
    d = REMOVAL_LEVER_DEFAULTS
    return RemovalLevers(
        enabled=_bool(t, "enabled", d.enabled, "removal"),
        max_batch=_int(t, "max_batch", d.max_batch, "removal", minimum=1),
        lock_timeout_s=_int(t, "lock_timeout_s", d.lock_timeout_s, "removal", minimum=1),
        retire_unevidenced=_bool(t, "retire_unevidenced", d.retire_unevidenced, "removal"),
    )


def intake_levers(toml: Mapping[str, Any]) -> IntakeLevers:
    """The two W11-DEL keys of [intake] (other [intake] keys are intake's own and are not checked here)."""
    t = _table(toml.get("intake"), "intake")
    d = INTAKE_LEVER_DEFAULTS
    return IntakeLevers(
        source_mode=require(
            _str(t, "source_mode", d.source_mode, "intake"),
            INTAKE_SOURCE_MODES,
            "[intake].source_mode",
        ),
        version_hold=_bool(t, "version_hold", d.version_hold, "intake"),
    )
