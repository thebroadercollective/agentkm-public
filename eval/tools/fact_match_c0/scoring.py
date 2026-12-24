"""W1 C0 — how a pack pair is put through km.claims.fact_match (shared by fit, judge input and read).

One place decides, per pair: the policy (calib.scoring_unit), the source text (a pair's chunk text when its
policy requires the anchor — never for a cross-chunk pair, whose rows live in two passages), the embedder (the
FROZEN cosines), and the bands (fitted, in memory; policy.toml's bands stay unpinned until the owner's M4 pin).
"""

from __future__ import annotations

import dataclasses
from typing import Any

from fact_match_c0 import calib as c
from km.claims import fact_match as fm


def side(r: dict) -> fm.Side:
    return fm.Side(r["entity"], r["attribute"], r["value_raw"], quote=r.get("quote") or None)


def policies_with_bands(bands: dict[str, Any] | None) -> dict[str, fm.Policy]:
    """policy.toml's policies with the FITTED bands (fit_bands.py output) substituted in memory. A component
    with no band ("no_band") stays unpinned — it abstains (every cosine reads middle)."""
    pols = dict(fm.load_policies())
    for pid, comps in (bands or {}).items():
        if pid not in pols:
            raise c.CalibError(f"bands name an unknown policy {pid!r}")
        kw = {}
        for comp in ("attribute", "entity"):
            b = (comps or {}).get(comp) or {}
            if b.get("hi") is not None and b.get("lo") is not None:
                kw[f"{comp}_band"] = fm.Band(hi=float(b["hi"]), lo=float(b["lo"]))
        pols[pid] = dataclasses.replace(pols[pid], **kw)
    return pols


def refuse_no_cosines_with_a_band(pols: dict[str, fm.Policy], populations: set[str]) -> None:
    """The NO-COSINES mode (PREREG-w1-matcher revision 2; session-117 lane R1 PLAN R1.1 (c) TOOLING (1)): with no
    embedder every cosine is None and tier 2 reads "middle" — the SAME verdict an unpinned band gives for any cosine.
    That equivalence holds ONLY while no scored population consults a PINNED band, so a pinned band on a component
    a scored policy requires refuses (a fitted band would otherwise be silently read as an abstention)."""
    for pop in sorted(populations):
        pol = pols[pop]
        for comp, band in (("entity", pol.entity_band), ("attribute", pol.attribute_band)):
            if comp in pol.required and band.pinned:
                raise c.CalibError(
                    f"--no-cosines: policy {pop} has a pinned {comp} band (hi {band.hi}, lo {band.lo}); "
                    "its verdicts need the frozen cosines"
                )


def text_for(pair: dict, policy: fm.Policy, chunks: dict[str, str]) -> str | None:
    if "anchor" not in policy.required:
        return None
    if pair.get("chunk_id_b") and pair["chunk_id_b"] != pair["chunk_id"]:
        raise c.CalibError(
            f"pair {pair['pair_id']}: policy {policy.id} needs a source anchor but the pair spans two chunks "
            "(score the cross-chunk half under a policy without the anchor — [scoring].policy_by_half)"
        )
    t = chunks.get(pair["chunk_id"])
    if t is None:
        raise c.CalibError(
            f"pair {pair['pair_id']}: chunk {pair['chunk_id']} has no text in the pack"
        )
    return t


def verdict(
    pair: dict,
    policy: fm.Policy,
    chunks: dict[str, str],
    embedder: Any,
    row_b: dict | None = None,
) -> fm.PairVerdict:
    return fm.match_pair(
        side(pair["row_a"]),
        side(row_b if row_b is not None else pair["row_b"]),
        policy=policy,
        text=text_for(pair, policy, chunks),
        embedder=embedder,
    )


#: registered KNOWN-WORSE matcher variants for construct check (d): each drops ONE component a policy needs,
#: so a bar that cannot tell it from the real matcher is a bar that cannot fail on that component
#: PREREG-w1-matcher revision 2 adds "rev1_value_rule" (component None): the policy WITHOUT its revision-2
#: value_extent_min_ratio — the revision-1 matcher, the known-worse the r1 PLAN R1.1 (e) B1 (d) names — read beside the
#: matcher on C1, report-only like every variant; absent (None) for a policy that carries no extent key
KNOWN_WORSE: dict[str, str | None] = {
    "value_blind": "value",
    "entity_blind": "entity",
    "attribute_blind": "attribute",
    "anchor_blind": "anchor",
    "rev1_value_rule": None,
}


def known_worse(policy: fm.Policy, name: str) -> fm.Policy | None:
    comp = KNOWN_WORSE[name]
    if comp is None:
        if policy.value_extent_min_ratio is None:
            return None
        return dataclasses.replace(policy, value_extent_min_ratio=None, id=f"{policy.id}~{name}")
    if comp not in policy.required or len(policy.required) == 1:
        return None
    return dataclasses.replace(policy, required=policy.required - {comp}, id=f"{policy.id}~{name}")
