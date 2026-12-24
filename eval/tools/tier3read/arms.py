"""OI-744 step B — the ARM TABLE (PLAN-oi744-r4 section 3 step B / section 5; lane G3SB, session 136).

Every arm is a FULL, written-out pin set — never an overlay on km.toml (the claimvalue.arms pattern, imported where it applies):

* :data:`BASE_REDESIGN` is production's ``[retrieval.redesign]`` TODAY written key by key (claim rows OFF, R-136-54; pages ON,
  R-136-58 — pages are not a redesign key; KG status quo R-136-55 = pool_quota_kg 0; selection_mode ABSENT = rerank_head,
  R-136-70) plus the pool quotas at their code defaults AND every tier-3 key (``tier3_mode`` "off" + the three bounds at their
  code defaults, km.retrieval.tier3) — an absent km.toml tier-3 key equals the pinned code default, a PRESENT one must equal it.
* :data:`COMPOSER_PINS` / :data:`RETRIEVAL_PINS` are INHERITED from the A1 driver (claimvalue.arms; r05 "R05-VERDICT": equal to
  production) and :data:`RERANK_BY_MODEL_PINS` pins the per-root tau / query mode (tau 0.5 on the served Qwen3 reranker).
* :func:`refuse_unpinned` refuses (exit 4 at the driver) when km.toml carries a ``[retrieval.redesign]`` key the table does not
  pin (a tier-3 key included), when production moved under BASE (any pinned key, any tier-3 key, a composer pin, keep_top, the
  rerank table), or when BASE pins a key km.toml stopped carrying.
* ARMS: OFF / OFF' (``OFF2``, the identical-setup repeat — churn) / ON (tier3_mode map_reduce) and the two DRIVEN known-worse arms
  ON-IRR (seam ``irr``) and ON-DROP (seam ``drop``). ON-MISMATCH is a GRADING VIEW of the ON arm (:data:`VIEWS`), never driven:
  :func:`arm_toml` refuses it (REPORT section 2 gives the reasoning: the answer stays production-shaped and zero extra
  km-generate calls are spent).
"""

from __future__ import annotations

import copy
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from claimvalue.arms import COMPOSER_PINS, RETRIEVAL_PINS  # noqa: E402

from km.retrieval import tier3 as T3  # noqa: E402

#: production [retrieval.redesign] today (km.toml at d43ef9a30) + code-default pool quotas + the tier-3 keys
BASE_REDESIGN: dict[str, Any] = {
    "coverage_line": True,
    "keyword_mode": "llm_terms",
    "keyword_llm_top_k": 5,
    # R-137-12 (session 137): production flipped the proximity rule ON (5); session-136 drives ran without the key (= 0).
    "keyword_proximity_window": 5,
    "keyword_languages": ["en", "ru", "zh", "es"],
    "keyword_llm_translate": True,
    "keyword_llm_budget_ms": 30000,
    "pool_mode": "union_quotas",
    "pool_quota_dense_text": 75,
    "pool_quota_fts": 20,
    "pool_quota_dense_visual": 10,
    "pool_quota_kg": 0,
    "claim_table_mode": "off",
    "tier3_mode": T3.MODE_OFF,
    "tier3_map_batch_passages": T3.DEFAULT_BATCH_PASSAGES,
    "tier3_max_map_calls": T3.DEFAULT_MAX_MAP_CALLS,
    "tier3_map_max_tokens": T3.DEFAULT_MAP_MAX_TOKENS,
}
TIER3_KEYS = frozenset(
    {"tier3_mode", "tier3_map_batch_passages", "tier3_max_map_calls", "tier3_map_max_tokens"}
)
#: keys whose km.toml ABSENCE equals the code default written here
CODE_DEFAULT_PINS = (
    frozenset(
        {"pool_quota_dense_text", "pool_quota_fts", "pool_quota_dense_visual", "pool_quota_kg"}
    )
    | TIER3_KEYS
)
#: [retrieval.rerank_by_model] as production carries it (tau 0.5 / query mode "original" on the served Qwen3 reranker)
RERANK_BY_MODEL_PINS: dict[str, dict[str, Any]] = {
    "BAAI/bge-reranker-v2-m3": {"tau": 0.1, "query_mode": "per_passage_language"},
    "Qwen/Qwen3-Reranker-4B": {"tau": 0.5, "query_mode": "original"},
}
#: the claim_table_mode the verdict rule t3-v3a is handed (claim rows OFF, R-136-54)
CLAIM_TABLE_MODE = BASE_REDESIGN["claim_table_mode"]

Seam = Literal["none", "irr", "drop"]


@dataclass(frozen=True)
class Arm:
    name: str
    redesign: Mapping[str, Any]
    seam: Seam = "none"
    known_worse_for: str | None = (
        None  # the gate this arm must FAIL at the pilot (PILOT SEPARATION RULE)
    )


def _r(**over: Any) -> dict[str, Any]:
    return {**BASE_REDESIGN, **over}


ARMS: dict[str, Arm] = {
    a.name: a
    for a in (
        Arm("OFF", _r()),
        Arm("OFF2", _r()),
        Arm("ON", _r(tier3_mode=T3.MODE_MAP_REDUCE)),
        Arm("ON-IRR", _r(tier3_mode=T3.MODE_MAP_REDUCE), "irr", "G-RECOVER"),
        Arm("ON-DROP", _r(tier3_mode=T3.MODE_MAP_REDUCE), "drop", "G-HARM"),
    )
}
#: grading views: (view name -> (the DRIVEN arm it reads, the gate it must FAIL at the pilot or None))
VIEWS: dict[str, tuple[str, str | None]] = {"ON": ("ON", None), "ON-MISMATCH": ("ON", "G-FAITH")}
PILOT_ARMS = ("OFF", "OFF2", "ON", "ON-IRR", "ON-DROP")
MAIN_ARMS = ("OFF", "OFF2", "ON")
RERUN_ARMS = ("ON",)
DISPLAY = {"OFF2": "OFF'"}


class Unpinned(RuntimeError):
    """km.toml carries a lever the table does not pin, or production moved under BASE (driver exit 4)."""


def refuse_unpinned(toml: Mapping[str, Any]) -> None:
    ret = dict(toml.get("retrieval", {}))
    live = dict(ret.get("redesign", {}))
    extra = sorted(set(live) - set(BASE_REDESIGN))
    if extra:
        raise Unpinned(f"km.toml [retrieval.redesign] keys the arm table does not pin: {extra}")
    moved = sorted(k for k, v in live.items() if BASE_REDESIGN[k] != v)
    if moved:
        raise Unpinned(
            f"production moved under BASE: {[(k, live[k], BASE_REDESIGN[k]) for k in moved]}"
        )
    missing = sorted(set(BASE_REDESIGN) - set(live) - CODE_DEFAULT_PINS)
    if missing:
        raise Unpinned(f"BASE pins keys km.toml no longer carries: {missing}")
    drift = sorted(k for k, v in RETRIEVAL_PINS.items() if ret.get(k) != v)
    if drift:
        raise Unpinned(f"production moved a pinned [retrieval] key: {drift}")
    comp = dict(toml.get("composer", {}))
    cdrift = sorted(k for k, v in COMPOSER_PINS.items() if comp.get(k) != v)
    if cdrift:
        raise Unpinned(f"production moved a pinned [composer] key: {cdrift}")
    if dict(ret.get("rerank_by_model", {})) != RERANK_BY_MODEL_PINS:
        raise Unpinned("production moved [retrieval.rerank_by_model] (tau / query mode per root)")


def arm_toml(toml: Mapping[str, Any], arm: str) -> dict[str, Any]:
    """km.toml deep-copied; [retrieval.redesign] REPLACED by the arm's pinned dict; composer + keep_top + rerank table pinned."""
    if arm not in ARMS:
        raise Unpinned(
            f"{arm!r} is not a DRIVEN arm (grading views {sorted(VIEWS)} read the ON arm's answers)"
        )
    t = copy.deepcopy(dict(toml))
    ret = t.setdefault("retrieval", {})
    ret["redesign"] = copy.deepcopy(dict(ARMS[arm].redesign))
    ret.update(RETRIEVAL_PINS)
    ret["rerank_by_model"] = copy.deepcopy(RERANK_BY_MODEL_PINS)
    t.setdefault("composer", {}).update(COMPOSER_PINS)
    return t


def bounds() -> dict[str, int]:
    """The pinned tier-3 bounds (the shadow planner of every arm uses the ON arm's bounds)."""
    lv = T3.tier3_levers({"retrieval": {"redesign": dict(ARMS["ON"].redesign)}})
    return {k: int(v) for k, v in lv.items() if k != "tier3_mode"}
