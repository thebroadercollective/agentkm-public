"""Lane CV arm table (PLAN rev 1.2 §B.2-B.3): every arm is a FULL, written-out pin set — never an overlay on km.toml.

* :data:`BASE_REDESIGN` is production's [retrieval.redesign] written key by key (km.toml at 1f2eb84f7) plus the pool quotas
  at their code defaults (src/km/retrieval/pool.py) — BASE is "production today" (rows ON, pages ON, KG OFF).
* :func:`arm_toml` REPLACES the redesign table with the arm's pinned dict (an unpinned key cannot leak through) and pins the
  composer keys and retrieval.rerank_keep_top.
* :func:`refuse_unpinned` refuses when km.toml carries a [retrieval.redesign] key the table does not pin, when a pinned
  BASE value differs from km.toml's (production moved under the instrument — the session-115 inheritance trap, F6), or
  when a :data:`RETRIEVAL_PINS` key differs from (or is absent in) km.toml's [retrieval] (session 136, review A1-M3).
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

BASE_REDESIGN: dict[str, Any] = {
    "coverage_line": True,
    "keyword_mode": "llm_terms",
    "keyword_llm_top_k": 5,
    # R-137-12 (session 137): production flipped the proximity rule ON (5); session-136 drives ran without the key (= 0).
    "keyword_proximity_window": 5,
    "keyword_languages": ["en", "ru", "zh", "es"],
    "keyword_llm_translate": True,
    # the session-133 keyword-budget lever (owner R-113-3 leg) — pinned so it cannot leak
    # differently across arms; a production change to its value REFUSES (F6) until re-pinned
    "keyword_llm_budget_ms": 30000,
    "pool_mode": "union_quotas",
    "pool_quota_dense_text": 75,
    "pool_quota_fts": 20,
    "pool_quota_dense_visual": 10,
    "pool_quota_kg": 0,
    "claim_table_mode": "rows",
    # session 136 (owner R-136-99): tier 3 turned ON in production AFTER A1. A1 drove with tier3_mode ABSENT == "off"
    # (byte-identical: run_tier3 returns None, no record); it is written here so the A1 table pins the baseline it
    # measured instead of leaking production's map_reduce into a new drive — refuse_unpinned names the move.
    "tier3_mode": "off",
}
#: keys the table pins on top of km.toml's own (their km.toml ABSENCE = the code default written here)
CODE_DEFAULT_PINS = frozenset(
    {
        "pool_quota_dense_text",
        "pool_quota_fts",
        "pool_quota_dense_visual",
        "pool_quota_kg",
        "tier3_mode",
    }
)
COMPOSER_PINS: dict[str, Any] = {
    "reasoning": True,
    # R-137-3 (owner, session 137): production raised 8192 -> 10240 (2048 thinking + 8192 answer, OI-752). The A1 (OI-537)
    # and tier-3 (OI-744) drives of session 136 drove at 8192 — their records carry that; a NEW drive pins production.
    "reasoning_max_tokens": 10240,
    "max_tokens": 2048,
    "max_tensions": 12,
}
#: [retrieval] keys pinned OUTSIDE the redesign table. rerank_keep_top 38 = production since R-133-18 (session 133); the
#: session-134 re-pilot drove at a dead 12 (review A1-M3) — refuse_unpinned now refuses when km.toml moves any of these.
RETRIEVAL_PINS: dict[str, Any] = {"rerank_keep_top": 38}
KG_QUOTA = 20

Seam = Literal[
    "none",
    "rows_kw_a",
    "rows_kw_b",
    "pages_off",
    "pages_kw",
    "kg_kw",
    "kg_ew",
    "oracle",
    "best1",
    "tens_none",
    "tens_kw",
]


@dataclass(frozen=True)
class Arm:
    name: str
    clone: Literal["a", "t"]
    redesign: Mapping[str, Any]
    seam: Seam = "none"
    pilot_only: bool = False


def _r(**over: Any) -> dict[str, Any]:
    return {**BASE_REDESIGN, **over}


ARMS: dict[str, Arm] = {
    a.name: a
    for a in (
        Arm("BASE", "a", _r()),
        Arm("NOISE", "a", _r()),
        Arm("ROWS-OFF", "a", _r(claim_table_mode="off")),
        Arm("ROWS-KW-a", "a", _r(), "rows_kw_a"),
        Arm("ROWS-KW-b", "a", _r(), "rows_kw_b"),
        Arm("PAGES-OFF", "a", _r(), "pages_off"),
        Arm("PAGES-KW", "a", _r(), "pages_kw"),
        Arm("KG-ON", "a", _r(pool_quota_kg=KG_QUOTA)),
        # OI-499 (R-133-14): the EQUAL-WEIGHT comparison arm — w_provisional 1.0 beside the ruled 0.5
        Arm("KG-ON-EW", "a", _r(pool_quota_kg=KG_QUOTA), "kg_ew"),
        Arm("KG-KW", "a", _r(pool_quota_kg=KG_QUOTA), "kg_kw"),
        # Pilot-only arms add chunks the rerank pool never held; the coverage line's ledger refuses a shipped chunk
        # missing from the pool (src/km/retrieval/coverage.py, KeyError by design) — so these two arms pin the
        # footer line OFF (a disclosure footer, not answer content; stated in the report). Found live: pilot L1a.
        Arm("ORACLE", "a", _r(coverage_line=False), "oracle", pilot_only=True),
        Arm("BEST-1", "a", _r(coverage_line=False), "best1", pilot_only=True),
        Arm("BASE-T", "t", _r(), "tens_none"),
        Arm("TENS-ON", "t", _r()),
        Arm("TENS-KW", "t", _r(), "tens_kw"),
    )
}


class Unpinned(RuntimeError):
    """km.toml carries a lever the arm table does not pin, or production moved under BASE (exit 4)."""


def refuse_unpinned(toml: Mapping[str, Any]) -> None:
    live = dict(toml.get("retrieval", {}).get("redesign", {}))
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
    ret = toml.get("retrieval", {})
    drift = sorted(k for k, v in RETRIEVAL_PINS.items() if ret.get(k) != v)
    if drift:
        raise Unpinned(
            f"production moved a pinned [retrieval] key: {[(k, ret.get(k), RETRIEVAL_PINS[k]) for k in drift]}"
        )


def arm_toml(toml: Mapping[str, Any], arm: str) -> dict[str, Any]:
    """km.toml deep-copied; [retrieval.redesign] REPLACED by the arm's pinned dict; composer + keep_top pinned."""
    t = copy.deepcopy(dict(toml))
    ret = t.setdefault("retrieval", {})
    ret["redesign"] = copy.deepcopy(dict(ARMS[arm].redesign))
    ret.update(RETRIEVAL_PINS)
    t.setdefault("composer", {}).update(COMPOSER_PINS)
    return t
