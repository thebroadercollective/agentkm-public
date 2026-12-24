"""Pinned shared types for the Wave 3b retrieval spine.

These dataclasses are the fixed interfaces of docs/plans/wave-3b-retrieval-answers.md —
parallel task agents import them; do not change shapes without updating the plan.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import UUID

if TYPE_CHECKING:  # pragma: no cover
    from km.retrieval.claim_table import ClaimRow, ClaimTable
    from km.retrieval.graph import GraphRecord
    from km.retrieval.kg_arm import KgArmResult
    from km.retrieval.selection import SelectionInfo

ARM_DENSE_TEXT = "dense_text"
ARM_DENSE_VISUAL = "dense_visual"
ARM_FTS = "fts"
ALL_ARMS = (ARM_DENSE_TEXT, ARM_DENSE_VISUAL, ARM_FTS)
#: Session 111 (redesign row 1): the knowledge-graph arm's RESERVED name — a pool slot
#: (`km.retrieval.pool`, quota 0) until lane r3's arm exists. Deliberately NOT in ALL_ARMS:
#: fixed-list readers (probe replay, the live adapter's arm order, the s53 census pin) must not move
#: silently; r3 classifies them when the arm lands.
ARM_KG = "kg"


@dataclass(frozen=True)
class ArmCandidate:
    chunk_id: UUID
    score: float  # arm-native: cosine similarity (dense) / ts_rank_cd (fts)
    rank: int  # 1-based within the arm


@dataclass(frozen=True)
class FusedCandidate:
    chunk_id: UUID
    rrf_score: float
    arm_ranks: dict[str, int] = field(hash=False, default_factory=dict)


@dataclass(frozen=True)
class RerankedCandidate:
    chunk_id: UUID
    rerank_score: float


@dataclass(frozen=True)
class PointPathResult:
    query: str
    normalized_query: str  # NFC-normalized, whitespace-collapsed, stripped
    # 'ru' | 'en' | 'zh' | 'mixed' | 'und' (E9 B1 added 'zh'), PLUS any code named by
    # [languages].query_detect_extra (OI-394 / W8-1: de, es on the deployed toml). Plain
    # `str` on purpose — no consumer performs an exhaustive match, and the DB columns
    # (retrieval_traces.query_language, answers.answer_language) are plain text, no CHECK.
    query_language: str
    arms: dict[str, list[ArmCandidate]]
    fused: list[FusedCandidate]  # FULL fused ranking, descending rrf_score
    reranked: list[RerankedCandidate]  # the rerank pool (km.retrieval.pool) rescored, descending
    selected: list[RerankedCandidate]  # after τ/keep-top cutoff, order preserved
    timings_ms: dict[str, float]
    # OI-217 lever B (session 35): the string actually sent to llm.rerank, its language
    # when translated, and the fail-open detail when translation failed. rerank_query ==
    # normalized_query whenever the lever is off / no-op / failed. Under query_mode
    # "per_passage_language" (session 111 lane ppl) the rerank is PLURAL: rerank_query is the
    # translation iff it scored passages (those in rerank_model.passage_query.translated_language),
    # and every other passage was scored with normalized_query.
    rerank_query: str = ""
    rerank_query_language: str | None = None
    rerank_translate_failed: dict[str, str] | None = None
    # Session 113 lane L-KW (R-113-3, DARK): the LLM-keyword leg's record (``stages.keyword_llm``: prompt identity, terms
    # as SEARCH INPUT, rows, candidates, statement ms, the fallback reason). None == today's arm ran (the default), so
    # default results and traces are byte-identical.
    keyword_llm: dict | None = None
    # Session 111 lane r3: the knowledge-graph arm's matches + per-hit records (entity, STATUS, routes, df). None unless
    # retrieval.redesign.pool_quota_kg > 0 — so a lever-off result (and its trace) is unchanged.
    kg: KgArmResult | None = None
    # Session 111 lane rr: the cutoff tau ACTUALLY applied (per engine-reported root, from
    # [retrieval.rerank_by_model."<root>"]) and the reranker stamp the trace records as
    # stages.rerank_model ({model_root, profile, template_id, template_sha256, max_model_len,
    # tau, query_mode, truncated, and under per_passage_language passage_query =
    # {translated_language, n_original, n_translated, calls}). `truncated` (session 111 lane rrt, R-110-11 B) lists every
    # over-window passage the reranker scored on the part that fits: {chunk_id, original_tokens,
    # kept_tokens, pair_tokens, window, tokenizer}; [] when nothing was cut. Both None when the
    # pool was empty (nothing reranked).
    tau: float | None = None
    rerank_model: dict[str, Any] | None = None
    # Session 111 lane r4 (redesign row 4, DARK): what document-first selection did (None unless
    # [retrieval.redesign] selection_mode = "document_first"), and the rerank pool's chunk -> (doc_id, document
    # title) map (None unless selection_mode = "document_first", coverage_line = true or tier3_mode != "off" — one
    # keyed query).
    selection: SelectionInfo | None = None
    pool_docs: dict[UUID, tuple[UUID, str]] | None = None
    # K3 lane L7 (DESIGN-KG 1.10.4): the ask's graph arms and each graph step's time and counts (``stages.graph``). None
    # when the ask is today's (every [graph.retrieval] lever off, no evaluation request), so its trace keeps its shape.
    graph: GraphRecord | None = None


class RetrievalInvariantError(RuntimeError):
    """A dense arm returned fewer candidates than min(top_k, its arm universe) (major #8)."""


# ---------------------------------------------------------------------------
# Wave 5 synthesis-path types (fixed interfaces of docs/plans/wave-5-synthesis.md).
# Parallel Phase-C task agents import these; do not change shapes without the plan.
# ---------------------------------------------------------------------------

from km.synth.types import ClusterView, TensionView  # noqa: E402  (kept beside its consumers)


@dataclass(frozen=True)
class PageRef:
    """A matched/scaffold page handed to composer-v2 and attached to the trace (Task 9/10)."""

    page_id: UUID
    kind: str  # 'entity' | 'topic'
    title: str
    markdown: str  # the CURRENT PUBLISHED revision's markdown (current_rev >= 1)
    rev: int
    entity_id: UUID | None
    topic_slug: str | None


@dataclass(frozen=True)
class RouteDecision:
    """Router output (Task 9). mode always includes point; signals -> retrieval_traces.router (M1)."""

    mode: str  # 'point' | 'point+synthesis'  (point ALWAYS runs)
    entity_ids: tuple[UUID, ...]
    page_ids: tuple[UUID, ...]
    normalized_query: str  # FR-R6 "rewrite" == this (M1)
    signals: dict = field(hash=False, default_factory=dict)


@dataclass(frozen=True)
class SynthContext:
    """Synthesis-path selection (Task 10). tensions are user-visible+non-dismissed ONLY (Global 6)."""

    pages: tuple[PageRef, ...]
    clusters: tuple[ClusterView, ...]  # authority-capped
    tensions: tuple[TensionView, ...]
    scaffold_topic_pages: tuple[PageRef, ...]
    scaffold_advisory: bool  # True when link_precision_measured < link_precision_trust_min
    # Session 111 lane r4 (redesign row 4, DARK): the claim-table tier — grounded rows of the matched entities'
    # clusters (empty unless [retrieval.redesign] claim_table_mode = "rows") and the build record (None when off).
    claim_rows: tuple[ClaimRow, ...] = ()
    claim_table: ClaimTable | None = None


@dataclass(frozen=True)
class TensionCoverageResult:
    """Deterministic tension-coverage post-check (Task 12). NO model waiver (addendum #1)."""

    ok: bool
    missing_tension_ids: tuple[UUID, ...]  # supplied user-visible tensions with no callout
