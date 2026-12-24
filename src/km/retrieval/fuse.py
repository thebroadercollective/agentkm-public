"""Reciprocal-rank fusion of retrieval arms (Wave 3b Task 2; Design §7).

Pure function, pinned by the wave plan:
``rrf_score = Σ_arm weights[arm] / (k + rank_in_arm)``, ties broken by
``chunk_id.hex`` ascending for determinism.
"""

from __future__ import annotations

from uuid import UUID

from km.retrieval.types import ArmCandidate, FusedCandidate


def rrf_fuse(
    arms: dict[str, list[ArmCandidate]], *, k: int, weights: dict[str, float]
) -> list[FusedCandidate]:
    """Fuse per-arm ranked candidate lists into one descending-rrf_score ranking."""
    scores: dict[UUID, float] = {}
    arm_ranks: dict[UUID, dict[str, int]] = {}
    for arm, candidates in arms.items():
        w = float(weights[arm])  # fail-loud per the pinned formula (weights[arm])
        for c in candidates:
            scores[c.chunk_id] = scores.get(c.chunk_id, 0.0) + w / (k + c.rank)
            arm_ranks.setdefault(c.chunk_id, {})[arm] = c.rank
    return [
        FusedCandidate(chunk_id=cid, rrf_score=scores[cid], arm_ranks=arm_ranks[cid])
        for cid in sorted(scores, key=lambda cid: (-scores[cid], cid.hex))
    ]
