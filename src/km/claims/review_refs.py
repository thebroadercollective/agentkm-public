"""Shared builders for review-item refs (OI-110; extended for ``attribute_merge`` by OI-130).

Both entity-resolution producers — the ``resolve`` stage (``resolve.py``) and the ``relate``
stage (``relate.py``) — file ``entity_merge`` review items when a surface lands in the
middle band, the two-high LLM-NEW band, an OI-17 homonym divert, or the B1 ANN-uncorroborated
band. Historically each hard-coded its own thin ref dict with ``"source": "resolver"`` — which
made 90% of the queue (relate-produced) lie about its producer and carry none of the fields that
explain why the item exists. This module is the SINGLE shape both call, so the queue is
diagnosable and the producer attribution is correct.

Pure (no ``conn``) so it is unit-testable. The caller supplies the decide() inputs it already has.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

# OI-159: the ONE non-finite sanitizer (NaN/±inf → None). Imported rather than re-implemented so
# the review plane and the bind/mint audit plane cannot drift apart. Safe at module level:
# ``decide`` imports ``blocking`` + config only, never this module.
from km.claims.decide import _finite

if TYPE_CHECKING:  # avoid an import cycle at runtime
    from km.claims.blocking import Candidate
    from km.claims.decide import Decision

#: producer → the ``ref.source`` string it stamps. ``producer`` is the authoritative field;
#: ``source`` is kept (corrected) for any legacy reader that still keys off it.
_SOURCE_BY_PRODUCER = {"relate": "relate", "resolve": "resolver"}


def build_entity_merge_ref(
    *,
    producer: str,
    left: Candidate,
    right_entity_id: UUID | str,
    surface: str,
    language: str,
    decision: Decision,
    candidates: list[Candidate],
    cfg,
    doc_id: UUID | str | None,
    chunk_id: UUID | str | None,
    resolver_version: str,
    evidence: str | None,
    embedding_collapse: bool = False,
) -> dict:
    """Build the ``entity_merge`` review-item ref for BOTH producers, one shape.

    ``left`` is the top candidate the provisional would merge INTO; ``right_entity_id`` is the
    freshly-minted provisional. ``decision`` carries the band/guard (``decision.path``). All of
    ``via``/``ann_cosine``/``trgm_score``/``desc_len`` come from ``left`` — the exact inputs
    ``decide()`` consumed — so the queue records why the item exists, not just that it does.

    Every float in the returned payload is passed through :func:`km.claims.decide._finite`
    (OI-159): non-finite → ``None``, finite values unchanged. The result is always
    ``json.dumps(..., allow_nan=False)``-safe, i.e. accepted by the ``jsonb`` cast.
    """
    from km.common.config import cfg_value

    if producer not in _SOURCE_BY_PRODUCER:
        raise ValueError(f"unknown producer {producer!r}")

    accept_band = cfg_value(cfg, "resolution.accept_band", None)
    reject_band = cfg_value(cfg, "resolution.reject_band", None)
    homonym_min = cfg_value(cfg, "resolution.homonym_min_cosine", None)

    return {
        "producer": producer,
        "source": _SOURCE_BY_PRODUCER[producer],
        "left_entity_id": str(left.entity_id),
        "right_entity_id": str(right_entity_id),
        "surface": surface,
        "language": language,
        # OI-159: EVERY float below goes through _finite. The candidate cosines arrive from
        # pgvector (`1 - (description_embedding <=> …)`, blocking.py:213/232) unfiltered, and a
        # zero/absent description embedding yields NaN — which json.dumps emits as the bare token
        # `NaN`, which the jsonb cast rejects, which aborts the WHOLE resolve/relate stage
        # transaction on every retry (a permanent per-document stall). A review row must never be
        # able to fail the pipeline.
        "score": _finite(left.score),
        "evidence": evidence,
        "decision_path": decision.path,
        "via": left.via,
        "ann_cosine": _finite(left.ann_cosine),
        "trgm_score": _finite(left.trgm_score),
        "desc_len": left.desc_len,
        "thresholds": {
            "accept_band": _finite(accept_band),
            "reject_band": _finite(reject_band),
            "homonym_min_cosine": _finite(homonym_min),
        },
        "doc_id": str(doc_id) if doc_id is not None else None,
        "chunk_id": str(chunk_id) if chunk_id is not None else None,
        "resolver_version": resolver_version,
        "embedding_collapse": embedding_collapse,
        "candidates": [
            {
                "entity_id": str(c.entity_id),
                "score": _finite(c.score),
                "via": c.via,
                "ann_cosine": _finite(c.ann_cosine),
            }
            for c in candidates[:5]
        ],
    }


#: ``attribute_merge`` producer → its ``ref.source`` string (OI-130). Kept separate from
#: ``_SOURCE_BY_PRODUCER`` because the two ref shapes address different registries
#: (entities vs attributes) and must never be confused by a reader keying off ``source``.
_ATTR_SOURCE_BY_PRODUCER = {
    "attribute_twin_sweep": "attribute_twin_sweep",
    "resolve_new_hint": "resolve_new_hint",
}

#: How the WINNER side of a proposed attribute merge was chosen — recorded because it is the
#: one thing the queue cannot infer and the reviewer must know before accepting:
#: * ``arbitrary_id_order`` — the trigram arm orders by ``attribute_id`` (``n1.attribute_id <
#:   n2.attribute_id``), so which name survives is an ACCIDENT of UUID order. A human who
#:   wants the other name accepts with ``swap_winner=true``.
#: * ``language_policy_en_winner`` — the translation arm's winner is always the English row
#:   (canonical names are English/SI per the language policy), a deliberate choice.
#: * ``incumbent`` — the resolve-side probe (OI-131) proposes the EXISTING attribute as the
#:   winner and the freshly-minted one as the loser.
DIRECTION_ARBITRARY = "arbitrary_id_order"
DIRECTION_EN_WINNER = "language_policy_en_winner"
DIRECTION_INCUMBENT = "incumbent"


def build_attribute_merge_ref(
    *,
    producer: str,
    winner_attribute_id: UUID | str,
    loser_attribute_id: UUID | str,
    winner_name: str,
    loser_name: str,
    arm: str,
    direction: str,
    similarity: float | None,
    shared_entities: int | None = None,
    value_type: str | None = None,
    value_type_loser: str | None = None,
    tier: str | None = None,
    veto_reasons: tuple[str, ...] | list[str] = (),
    review_flags: tuple[str, ...] | list[str] = (),
    screen_detail: dict | None = None,
    evidence: dict | None = None,
) -> dict:
    """Build the ``attribute_merge`` review-item ref — ONE shape for every producer (OI-130).

    Shared by the nightly ``attribute_twin_sweep`` producer and (OI-131) the resolve-side
    ``hint='new'`` duplicate probe, for the same reason ``build_entity_merge_ref`` is shared:
    a queue whose rows carry different fields depending on who filed them is not diagnosable,
    and ``ref.source`` alone has already been observed to lie about its producer.

    ``winner``/``loser`` are a PROPOSAL, not a verdict — ``direction`` says how the side was
    picked (see the module constants) and the reviewer may invert it on accept. The OI-172
    screen verdict travels with the row (``tier``/``veto_reasons``/``review_flags``/
    ``screen_detail``) so the human sees the evidence, not just the similarity: a digit-swap
    pair scores 1.000 and a queue that showed only the score would read as a certainty.
    Producers file only non-vetoed rows; the fields exist so a ``REVIEW-CAREFULLY`` flag is
    visible and so a future producer cannot file a veto silently.

    ``similarity`` goes through :func:`km.claims.decide._finite` (OI-159) so the payload is
    always ``json.dumps(..., allow_nan=False)``-safe for the ``jsonb`` cast.
    """
    if producer not in _ATTR_SOURCE_BY_PRODUCER:
        raise ValueError(f"unknown attribute_merge producer {producer!r}")
    return {
        "producer": producer,
        "source": _ATTR_SOURCE_BY_PRODUCER[producer],
        "winner_attribute_id": str(winner_attribute_id),
        "loser_attribute_id": str(loser_attribute_id),
        "winner_name": winner_name,
        "loser_name": loser_name,
        "arm": arm,
        "direction": direction,
        "similarity": _finite(similarity),
        "shared_entities": int(shared_entities) if shared_entities is not None else None,
        "value_type": value_type,
        "value_type_loser": value_type_loser,
        "tier": tier,
        "veto_reasons": list(veto_reasons),
        "review_flags": list(review_flags),
        "screen_detail": screen_detail or {},
        "evidence": evidence,
    }


def entity_merge_impact(left_claim_count: int) -> float:
    """Review-queue ranking signal (OI-110): how much graph damage a wrong decision does.

    ``review_items.impact`` was uniformly 0 for every entity_merge item, so the queue
    (``ORDER BY impact DESC``) had no ranking at all. The left entity's ``claim_count`` is the
    natural weight — merging INTO (or wrongly away from) a heavily-cited entity is higher-stakes.
    A fresh right side contributes 0.
    """
    return float(left_claim_count)
