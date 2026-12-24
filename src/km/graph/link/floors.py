"""The link-only M3, bound to a particular shown pack (not a pair of name strings).

The shared floor seam gets features and two names, not a pack. Two namesakes in one
batch can have identical features but different passages. Reconcile the already heard
replicates with the exact item's floor before either re-ask; never call the model again
here, nor change the shared plane, batch composition, thresholds or floor order.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from km.claims.adjudication import campaign, verdict
from km.claims.hardid import harvest_binding_identifiers
from km.claims.translit import name_forms
from km.graph.link.packs import LinkPack, LinkSidePack

_M3 = "M3_zero_claim_side_no_identity"


def _carried(side: Any) -> set[str]:
    """Only a binding identifier in the name itself, not one cited in a quote."""
    return {
        f"{kind}:{token.casefold()}"
        for form in (*name_forms(side.facts.canonical_name), *side.facts.aliases)
        for kind, values in harvest_binding_identifiers(form).items()
        for token in values
    }


def _shown(side: Any) -> bool:
    return bool(side.facts.claim_count or (isinstance(side, LinkSidePack) and side.own))


def reconcile(
    pack: LinkPack,
    first: verdict.DecisionRecord,
    cfg: campaign.CampaignConfig,
    kwargs: Mapping[str, Any],
) -> verdict.DecisionRecord:
    if pack.extra.get("link_rules", {}).get("m3") != "own_passage" or _M3 not in cfg.merge_floors:
        return first

    def m3(features: Any, _left: str, _right: str) -> str | None:
        # one spelling on both sides: M3 as ported lets it pass, and no passage can name one side and not the other
        if features.name_equal or pack.extra["code_evidence"].get("statement"):
            return None
        if set(features.identifier_identity) & _carried(pack.left) & _carried(pack.right):
            return None
        if _shown(pack.left) and _shown(pack.right):
            return None
        return "M3_missing_own_passage"

    floors = [
        m3 if name == _M3 else old
        for name, old in zip(cfg.merge_floors, kwargs["merge_floors"], strict=True)
    ]
    result = verdict.decide(
        pack,
        pack.features,
        first.replicates,
        **{**kwargs, "merge_floors": floors},
        merge_threshold=cfg.merge_threshold,
        reject_threshold=cfg.reject_threshold,
        residue_max_combined_claims=cfg.residue_max_combined_claims,
    )
    return replace(
        first,
        action=result.action,
        confidence=result.confidence,
        tier=result.tier,
        override=result.override,
        replicate_flip=result.replicate_flip,
        orientation=result.orientation,
        why=result.why,
    )
