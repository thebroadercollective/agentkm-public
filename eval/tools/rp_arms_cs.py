"""Codesplit Row 4 (session 130, lane CSBUILD) — the capture arm ``CS``, registered through the rp_capture seam (SEAM.txt
contract: this plugin NEVER imports its host). REPORT-ONLY instrument arm; no lever of its own.

The Row 4 legs differ only in the CHUNK STORE swapped into the clone (eval/tools/cs3_arms.py); every leg captures the SAME
retrieval configuration — the one that ships — so a contrast reads the store, never the retrieval stack. CS therefore PINS
EVERY [retrieval.redesign] lever km.toml ships (CLAUDE.md: "rp_capture arms pin every redesign lever they depend on"; an
instrument never inherits a production lever), with the keyword slot = the FROZEN LLMKX terms (PLAN-r5 M-1, 4d) through
rp_arms_kw's ``kw_llmkx`` slot (the production ``run_keyword_llm_arm`` path, its fail-open and statement timeout) at the
shipped ``keyword_llm_top_k``. The bare [retrieval] keys stay km.toml's: rp_capture's config_parity refuses a km.config /
km.toml divergence on them before the first call.

``shipped_mismatch(toml)`` names every redesign key km.toml ships that CS does not pin, or pins to another value: the capture
driver (cs3_capture) REFUSES a leg on a non-empty list, so a lever flipped between PREREG-A and a leg cannot pass silently.
The PIN is the PREREG-A record of the configuration; it changes only by a reviewed commit (and a new PREREG).
Not built without ``--arm-input kwterms=…`` (the kw hook then returns {} and the slot returns None).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

ARM = "CS"
#: the shipped [retrieval.redesign] subtree at the build (km.toml, session 130), pinned literally
SHIPPED_PIN: dict[str, Any] = {
    "pool_mode": "union_quotas",
    "keyword_mode": "llm_terms",
    "keyword_llm_top_k": 5,
    # R-137-12 (session 137): production flipped the proximity rule ON (5).
    "keyword_proximity_window": 5,
    "keyword_llm_translate": True,
    "keyword_languages": ["en", "ru", "zh", "es"],
    "coverage_line": True,
    "claim_table_mode": "rows",
    # session 133 (owner R-133-3, OI-687): the keyword budget became a shipped key; the codesplit Row 4 legs (closed, PASS)
    # captured at the then code default 10000 ms — this pin is added so a future CS capture keeps matching the shipped config
    "keyword_llm_budget_ms": 30000,
    # session 136 (owner R-136-99, OI-744): tier 3 ON, the card's PASS-branch flip mechanics (the key and this pin in ONE
    # commit). rp_capture captures pools and never composes, so tier 3 cannot move a CS capture; the pin keeps
    # shipped_mismatch naming only real drift. (claim_table_mode "rows" above predates R-136-54's rows -> off and is NOT
    # moved here: CS is a closed PREREG-A record, and a new CS capture refuses on it until a reviewed re-pin.)
    "tier3_mode": "map_reduce",
}
SLOT = "kw_llmkx"


def shipped_mismatch(toml: Mapping[str, Any]) -> list[str]:
    """Every shipped redesign key CS does not pin, or pins to a different value (empty = CS is the shipped config)."""
    shipped = dict((toml.get("retrieval") or {}).get("redesign") or {})
    out = []
    for k in sorted(shipped):
        if k not in SHIPPED_PIN:
            out.append(f"{k}: shipped but not pinned by CS")
        elif shipped[k] != SHIPPED_PIN[k]:
            out.append(f"{k}: pinned {SHIPPED_PIN[k]!r}, km.toml ships {shipped[k]!r}")
    return out


def register_arms(reg: Any) -> None:
    reg.register_arm(
        ARM, dict(SHIPPED_PIN), SLOT, params={"n": int(SHIPPED_PIN["keyword_llm_top_k"])}
    )
