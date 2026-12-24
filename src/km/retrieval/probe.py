"""Targeted probe — "why didn't document X appear?" (Wave 3b Task 11; FR-R7 / AC-4).

``probe_document`` reruns the trace's query over ONE document's chunks (both dense
arms + FTS restricted to ``chunk.doc_id = :doc_id``, same session settings, and
deliberately WITHOUT the eligibility predicate — a quarantined document must still
be probeable, that is the point of the probe), picks the doc's best chunk by rerank
score, and computes an HONEST would-be fused rank against the trace's STORED
arm-native scores — no global re-query:

1. per arm, would-be arm rank = 1 + count of that arm's stored candidates whose
   score is strictly greater than the chunk's arm-native score; a score below the
   stored minimum of an arm that RETURNED ITS FULL TOP-K means the chunk is absent
   from that arm (rank > k — it contributes nothing; this is the "below arm top-k"
   explanation case);
2. RRF those would-be arm ranks with the trace's weights/k;
3. insertion index of that RRF score into the trace's stored ``stages.fusion``
   list; past the truncation → "below stored horizon" (rank ``None``).

A doc-restricted rank within the doc's own chunks must NEVER be fused as a global
arm rank — that would degenerate to rank ≈ 1 for every doc (pinned).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import text

from km.common.config import cfg_value, embed_visual_model
from km.common.rerank_profiles import (
    PASSAGE_TRANSLATED,
    QUERY_MODE_PER_PASSAGE_LANGUAGE,
    passage_query_class,
    rerank_settings,
)
from km.ingest.embed import vector_literal, visual_dim
from km.retrieval.hybrid import (
    RERANK_MODEL,
    query_carries_arabic,
    query_carries_han,
    set_retrieval_session,
)
from km.retrieval.trace import load_trace
from km.retrieval.types import ARM_DENSE_TEXT, ARM_DENSE_VISUAL, ARM_FTS, ARM_KG
from km.titles.search_header import with_search_headers

log = logging.getLogger(__name__)

__all__ = [
    "ProbeResult",
    "probe_document",
    "would_be_fused_rank",
    "build_explanation",
    "fusion_is_truncated",
]

_ELIGIBLE_STATUSES = ("active", "degraded")

#: arm name -> its top-k config key (used both to LIMIT the doc-restricted arm
#: queries and for the "did the stored arm fill its top-k" absence test).
_ARM_TOP_K_KEYS = {
    ARM_DENSE_TEXT: "retrieval.dense_top_k_text",
    ARM_DENSE_VISUAL: "retrieval.dense_top_k_visual",
    ARM_FTS: "retrieval.fts_top_k",
}


@dataclass(frozen=True)
class ProbeResult:
    doc_id: UUID
    trace_id: UUID
    best_chunk_id: UUID | None
    arm_scores: dict[str, float | None] = field(hash=False)
    rerank_score: float | None
    would_be_rank: int | None  # insertion rank in the trace's fused list
    doc_status: str
    retrievable_chunks: int
    explanation: str
    #: Session 111 lane rr: ``(trace root, current root)`` when the reranker serving now is not
    #: the one that scored the trace — ``rerank_score`` is then withheld (``None``): a score from
    #: another model is not comparable to the trace's cutoff or stored scores.
    reranker_changed: tuple[str, str] | None = None


# --------------------------------------------------------------------- pure core


def would_be_fused_rank(
    *,
    arm_scores: dict[str, float | None],
    stored_arms: dict[str, list[dict]],
    fusion: list[dict],
    weights: dict[str, float],
    rrf_k: int,
    arm_top_k: dict[str, int],
    fusion_truncated: bool,
    fixed_ranks: dict[str, int] | None = None,
) -> tuple[int | None, dict[str, int], float]:
    """The pinned honest would-be-rank algorithm (module docstring, steps 1-3).

    Returns ``(would_be_rank, would_arm_ranks, rrf_score)``. ``would_be_rank`` is
    ``None`` when the chunk enters no arm, or when its RRF score falls past a
    TRUNCATED stored fusion list (below the stored horizon — the true rank is
    unknowable from the trace). A complete (untruncated) fusion list yields the
    honest ``len + 1`` insertion rank instead.
    """
    would_arm_ranks: dict[str, int] = {}
    rrf = 0.0
    for arm, score in arm_scores.items():
        if score is None:
            continue
        stored = stored_arms.get(arm, [])
        stored_scores = [float(c["score"]) for c in stored]
        full = len(stored) >= arm_top_k[arm]
        if stored_scores and score < min(stored_scores) and full:
            # Absent from this arm: below the stored minimum of a full top-k list.
            continue
        rank = 1 + sum(1 for s in stored_scores if s > score)
        would_arm_ranks[arm] = rank
        rrf += weights[arm] / (rrf_k + rank)
    # Session 111 row 3: an arm the probe cannot recompute from a document (the KG arm) contributes its STORED rank
    # for the chunk, read off the trace; ``None`` (every lever-off trace) is exactly the pre-kg algorithm.
    for arm, rank in (fixed_ranks or {}).items():
        would_arm_ranks[arm] = rank
        rrf += weights[arm] / (rrf_k + rank)

    if not would_arm_ranks:
        return None, {}, 0.0

    insertion = 1 + sum(1 for f in fusion if float(f["rrf_score"]) > rrf)
    if insertion > len(fusion) and fusion_truncated:
        return None, would_arm_ranks, rrf  # below the stored horizon
    return insertion, would_arm_ranks, rrf


def fusion_is_truncated(*, kept: int | None, fusion_len: int, below_cutoff_top: int) -> bool:
    """Was the trace's stored fusion list (potentially) truncated by build_trace?

    build_trace caps ``stages.fusion`` at ``kept + below_cutoff_top`` entries: a list
    AT (or somehow past) that cap was potentially truncated; anything shorter is the
    complete fused ranking. An absent ``cutoff.kept`` makes the cap unknowable, so we
    conservatively treat the list as truncated (never over-claim a rank).
    """
    if kept is None:
        return True
    return fusion_len >= int(kept) + below_cutoff_top


def build_explanation(
    *,
    doc_status: str,
    retrievable_chunks: int,
    searchable_only_chunks: int = 0,
    best_chunk_id: UUID | None,
    arm_scores: dict[str, float | None],
    would_arm_ranks: dict[str, int],
    arm_top_k: dict[str, int],
    rrf_score: float,
    would_be_rank: int | None,
    fusion_len: int,
    stored_fused_rank: int | None,
    rerank_score: float | None,
    tau: float | None,
    fused_top_k: int,
    would_rerank_rank: int | None = None,
    keep_top: int | None = None,
    arm_none_reasons: dict[str, str] | None = None,
    reranker_changed: tuple[str, str] | None = None,
    pool_quotas: dict[str, int] | None = None,
    document_first_ceiling: int | None = None,
) -> str:
    """Deterministic AC-4 explanation (English is fine for the inspector).

    ``pool_quotas`` (session 111 lane r1): set when the TRACE was produced under
    ``[retrieval.redesign] pool_mode = "union_quotas"`` (``stages.fusion_params.pool_quotas``).
    Pool membership is then each arm's own top-quota by its own rank, NOT the fused rank against
    ``fused_top_k`` — so the rerank-pool sentence is decided by the would-be ARM ranks."""
    lines: list[str] = []
    if doc_status not in _ELIGIBLE_STATUSES:
        lines.append(
            f"Document status is '{doc_status}' — the eligibility predicate excludes it "
            "from every retrieval arm, so no chunk of this document could have appeared."
        )
    else:
        lines.append(f"Document status is '{doc_status}' (eligible for retrieval).")
    if retrievable_chunks == 0:
        lines.append("The document has no retrievable chunks.")
    if searchable_only_chunks:
        # OI-397 (a). A DESIGNED state, not a defect: figure-derived chunks recovered from an
        # OCR failure (D-IMPL-267 row 9 / D-IMPL-269) and OI-76 front matter are retrievable
        # but never claim-eligible. AC-4 is "why didn't document X appear" — and "it appeared,
        # but nothing it says can be cited" is an answer this probe used to be silent about.
        lines.append(
            f"{searchable_only_chunks} chunk(s) searchable-only (`extract_eligible = false`): "
            "they can be retrieved but no claim or page can cite them."
        )

    if best_chunk_id is None:
        lines.append(
            "No chunk of this document produced a score in any retrieval arm "
            "for this query (no dense-embedding similarity and no FTS match)."
        )
        return "\n".join(lines)

    lines.append(f"Best chunk for this query: {best_chunk_id}.")
    for arm in (ARM_DENSE_TEXT, ARM_DENSE_VISUAL, ARM_FTS):
        score = arm_scores.get(arm)
        if score is None:
            reason = (arm_none_reasons or {}).get(arm, "no score in this arm for this query")
            lines.append(f"- {arm}: no signal ({reason}).")
        elif arm in would_arm_ranks:
            lines.append(f"- {arm}: score {score:.4f} → would-be arm rank {would_arm_ranks[arm]}.")
        else:
            lines.append(
                f"- {arm}: score {score:.4f} is below the stored top-{arm_top_k[arm]} "
                "minimum — the chunk would not enter this arm's candidate list."
            )

    if stored_fused_rank is not None:
        lines.append(
            f"This chunk DID appear in the trace's fused ranking at rank {stored_fused_rank}."
        )
    if would_be_rank is None and rrf_score == 0.0:
        lines.append("The chunk enters no arm's candidate list, so it can never reach fusion.")
    elif would_be_rank is None:
        lines.append(
            f"Its would-be RRF score {rrf_score:.6f} falls below the trace's stored fusion "
            f"horizon (beyond the top {fusion_len} recorded candidates)."
        )
    else:
        lines.append(
            f"Would-be fused rank: {would_be_rank} of {fusion_len} stored candidates "
            f"(RRF score {rrf_score:.6f})."
        )
        if pool_quotas is None and would_be_rank > fused_top_k:
            lines.append(
                f"That is outside the rerank pool (fused_top_k={fused_top_k}), "
                "so the chunk would never have been reranked."
            )
    if pool_quotas is not None and rrf_score > 0.0:
        admitted = sorted(
            arm for arm, r in would_arm_ranks.items() if r <= int(pool_quotas.get(arm, 0))
        )
        if admitted:
            lines.append(
                "Under pool_mode=union_quotas it is inside the rerank pool via its own rank in "
                f"{', '.join(admitted)} (per-arm quotas {dict(sorted(pool_quotas.items()))})."
            )
        else:
            lines.append(
                "Under pool_mode=union_quotas every would-be arm rank is beyond that arm's pool "
                f"quota (per-arm quotas {dict(sorted(pool_quotas.items()))}), so the chunk would "
                "never have been reranked."
            )
    if reranker_changed is not None:
        # Session 111 lane rr: the replay would score with ANOTHER model — its score says
        # nothing about the trace's cutoff or its stored rerank order, so none is shown.
        lines.append(
            f"The reranker changed since this answer (trace: {reranker_changed[0]}, now: "
            f"{reranker_changed[1]}) — a replayed rerank score is not comparable to the "
            "trace's, so no rerank verdict is given."
        )
    elif rerank_score is not None and tau is not None:
        if rerank_score < tau:
            lines.append(
                f"Rerank score {rerank_score:.4g} is below the cutoff τ={tau:g} — "
                "the chunk would have been dropped by the answer cutoff."
            )
        else:
            line = f"Rerank score {rerank_score:.4g} is at or above the cutoff τ={tau:g}"
            if (
                keep_top is not None
                and would_rerank_rank is not None
                and would_rerank_rank > keep_top
            ):
                # The AC-4 keep-top absence class: above τ, but the cap cut it.
                line += (
                    f" — but its would-be rerank rank {would_rerank_rank} is beyond "
                    f"keep_top={keep_top}, so the chunk would have been cut by the "
                    "keep-top cap"
                )
            elif document_first_ceiling is not None:
                # Session 111 lane r4: under document-first selection the ceiling admits by ADMISSION order (one
                # passage per document first), not by rerank rank — so no rank-vs-ceiling verdict is given.
                line += (
                    f" — the trace used document-first selection (ceiling {document_first_ceiling}), which admits "
                    "one passage per document before any second, so a rank beyond the ceiling is not by itself a cut"
                )
            lines.append(line + ".")
    return "\n".join(lines)


# ------------------------------------------------------- doc-restricted arm SQL
# Deliberately NO eligibility predicate (no documents.status filter, no
# chunks.retrievable filter): quarantined/rejected docs must still be probeable.
#
# OI-323 / D-IMPL-272 is a DIFFERENT predicate and every leg carries it: an A8
# `[[GRAPHIC-DROPPED …]]` marker is not a candidate in ANY document state. Its `tsv` is
# populated like any row's (migration 0040), so without this the probe ranks marker
# vocabulary — `local`, `raster`, `remote`, `render`, `failed`, `size`, `html` — as a
# document's best FTS hits and then explains, confidently and wrongly, why "the document's
# best chunk" did not surface live (review MAJOR-1; the dense arm is safe only on FRESH
# mints, since the backfilled rows keep the vectors they were minted with).


def _doc_dense(conn, column: str, query_vec: list[float], doc_id: UUID, k: int):
    rows = conn.execute(
        text(
            f"SELECT chunk_id, 1 - ({column} <=> CAST(:qvec AS vector)) AS score"
            "  FROM km.chunks"
            f" WHERE doc_id = :d AND NOT graphic_dropped AND {column} IS NOT NULL"
            f" ORDER BY {column} <=> CAST(:qvec AS vector), chunk_id"
            " LIMIT :k"
        ),
        {"qvec": vector_literal(query_vec), "d": doc_id, "k": k},
    ).all()
    return [(r.chunk_id, float(r.score)) for r in rows]


_DOC_FTS_HEAD = (
    "WITH hits AS ("
    "  SELECT c.chunk_id, ts_rank_cd(c.tsv, q) AS score"
    "    FROM km.chunks c, websearch_to_tsquery('english', :q) q"
    "   WHERE c.doc_id = :d AND NOT c.graphic_dropped AND numnode(q) > 0 AND c.tsv @@ q"
    "  UNION ALL"
    "  SELECT c.chunk_id, ts_rank_cd(c.tsv, q) AS score"
    "    FROM km.chunks c, websearch_to_tsquery('russian', :q) q"
    "   WHERE c.doc_id = :d AND NOT c.graphic_dropped AND numnode(q) > 0 AND c.tsv @@ q"
)
#: E9 B1: the same Han-bigram leg the live arm gets (hybrid.ZH_LEG_SQL), doc-scoped. D2 §3
#: item 5: a probe whose FTS arm differs from the live one explains confidently and WRONGLY.
_DOC_ZH_LEG = (
    "  UNION ALL"
    "  SELECT c.chunk_id, ts_rank_cd(c.tsv, q) AS score"
    "    FROM km.chunks c, websearch_to_tsquery('simple', km.han_bigrams(:q)) q"
    "   WHERE c.doc_id = :d AND NOT c.graphic_dropped AND numnode(q) > 0 AND c.tsv @@ q"
)
#: Session 142 lane fa-search (FA-06): the same two Farsi fold legs the live arm gets (hybrid.FA_LEG_SQL), doc-scoped,
#: keyed by the same hybrid.query_carries_arabic (D2 §3 item 5 — the probe and the live arm move in lockstep).
_DOC_FA_LEG = (
    "  UNION ALL"
    "  SELECT c.chunk_id, ts_rank_cd(c.tsv, q) AS score"
    "    FROM km.chunks c, websearch_to_tsquery('simple', km.fa_fold(km.strip_bidi(:q))) q"
    "   WHERE c.doc_id = :d AND NOT c.graphic_dropped AND numnode(q) > 0 AND c.tsv @@ q"
    "  UNION ALL"
    "  SELECT c.chunk_id, ts_rank_cd(c.tsv, q) AS score"
    "    FROM km.chunks c, websearch_to_tsquery('simple', km.fa_fold_solid(km.strip_bidi(:q))) q"
    "   WHERE c.doc_id = :d AND NOT c.graphic_dropped AND numnode(q) > 0 AND c.tsv @@ q"
)
_DOC_FTS_TAIL = (
    ") SELECT chunk_id, max(score) AS score FROM hits"
    "  GROUP BY chunk_id ORDER BY score DESC, chunk_id LIMIT :k"
)


def build_doc_fts_sql(query: str) -> str:
    """The doc-scoped FTS statement for `query`. Han-keyed by `hybrid.query_carries_han` and Arabic-keyed by
    `hybrid.query_carries_arabic` — ONE definition of each, shared with the live arm."""
    return (
        _DOC_FTS_HEAD
        + (_DOC_ZH_LEG if query_carries_han(query) else "")
        + (_DOC_FA_LEG if query_carries_arabic(query) else "")
        + _DOC_FTS_TAIL
    )


def _doc_fts(conn, query: str, doc_id: UUID, k: int, *, qlang: str | None = None):
    """`qlang` is attribution labelling only; the zh leg keys on Han presence."""
    rows = conn.execute(
        text(build_doc_fts_sql(query)),
        {"q": query, "d": doc_id, "k": k},
    ).all()
    return [(r.chunk_id, float(r.score)) for r in rows]


# ------------------------------------------------------------------ entry point


def probe_document(engine, cfg, llm, *, trace_id: UUID, doc_id: UUID) -> ProbeResult:
    """Explain why ``doc_id`` did (not) appear for the query of ``trace_id``.

    Raises :class:`ValueError` when the trace or the document does not exist
    (the API route maps it to 404).
    """
    with engine.connect() as conn:
        trace = load_trace(conn, trace_id)
        if trace is None:
            raise ValueError(f"trace {trace_id} not found")
        doc = conn.execute(
            text("SELECT status FROM km.documents WHERE doc_id = :d"), {"d": doc_id}
        ).one_or_none()
        if doc is None:
            raise ValueError(f"document {doc_id} not found")
        doc_status = str(doc.status)
        counts = conn.execute(
            text(
                # OI-323: these three counts drive the arm decisions and the explanation
                # ("N retrievable chunks", "no visually-embedded chunk"), so they count what
                # could actually be a candidate — never a marker. How MANY markers a document
                # carries is the census script's question, not the probe's
                # (scripts/oi323/marker_census.sql).
                # OI-397 (a): `searchable_only` joins them — `retrievable AND NOT
                # extract_eligible` is a DESIGNED state (D-IMPL-267 row 9 / D-IMPL-269's
                # figure-recovery chunks, and OI-76 front matter), and AC-4's whole job is to
                # explain why a document did or did not appear. A chunk that CAN be retrieved
                # but can never be cited is exactly the kind of answer the probe was silent
                # about. Same doc_id-keyed read, same statement, no extra round trip.
                "SELECT count(*) FILTER (WHERE retrievable) AS retrievable,"
                "       count(*) FILTER (WHERE embedding IS NOT NULL) AS with_text,"
                "       count(*) FILTER (WHERE embedding_v IS NOT NULL) AS with_visual,"
                "       count(*) FILTER (WHERE retrievable AND NOT extract_eligible)"
                "         AS searchable_only"
                "  FROM km.chunks WHERE doc_id = :d AND NOT graphic_dropped"
            ),
            {"d": doc_id},
        ).one()

    nq = str(trace["router"]["normalized_query"])
    # Embed the trace's normalized query per arm — only for arms the doc can score in
    # (model-call frugality; an arm with zero embeddable chunks is None regardless).
    qvec_text = llm.embed_texts([nq])[0] if counts.with_text else None
    qvec_visual = (
        llm.embed_texts([nq], model=embed_visual_model(cfg), dimensions=visual_dim(cfg))[0]
        if counts.with_visual
        else None
    )

    arm_top_k = {arm: int(cfg_value(cfg, key)) for arm, key in _ARM_TOP_K_KEYS.items()}
    doc_arms: dict[str, list[tuple[UUID, float]]] = {}
    kw_replay_failure: str | None = (
        None  # the keyword_llm replay's failure reason (branch review r2 MINOR 1)
    )
    with engine.connect() as conn, conn.begin():
        set_retrieval_session(conn, cfg)  # same session settings as the live path
        if qvec_text is not None:
            doc_arms[ARM_DENSE_TEXT] = _doc_dense(
                conn, "embedding", qvec_text, doc_id, arm_top_k[ARM_DENSE_TEXT]
            )
        if qvec_visual is not None:
            doc_arms[ARM_DENSE_VISUAL] = _doc_dense(
                conn, "embedding_v", qvec_visual, doc_id, arm_top_k[ARM_DENSE_VISUAL]
            )
        # Session 113 lane L-KW: a trace written with the LLM-keyword leg carries its TERMS (stages.keyword_llm);
        # replay THOSE doc-scoped — never a re-draw of the model — or the probe would explain today's AND arm for an
        # answer the leg produced. A leg that fell back ran today's arm, so today's arm is replayed.
        kw = (trace.get("stages") or {}).get("keyword_llm")
        if kw is not None and kw.get("fallback") is None and kw.get("terms"):
            from km.retrieval.keyword_langs import resolve_keyword_plan
            from km.retrieval.keyword_llm import Term, rules_from_record, run_tiered_guarded

            terms = [
                Term(int(t["concept"]), str(t["form"]), str(t["surface"]), t.get("target"))
                for t in kw["terms"]
            ]
            # the live leg's guard (branch review r1 MINOR 2): a SAVEPOINT + the configured statement timeout, so a slow
            # replay never aborts the probe's transaction; a failed replay leaves the keyword arm unscored and the
            # explanation SAYS the replay failed (never "no full-text match")
            res, failure = run_tiered_guarded(
                conn,
                terms,
                int(kw.get("top_k") or arm_top_k[ARM_FTS]),
                resolve_keyword_plan(cfg).llm_statement_timeout_ms,
                doc_id=doc_id,
                # R-136-82 (lane PROXZH): replay under the rules the leg RAN with (its trace keys), never today's
                **rules_from_record(kw),
            )
            doc_arms[ARM_FTS] = (
                [] if res is None else [(r["chunk_id"], float(r["total"])) for r in res.rows]
            )
            if failure is not None:
                kw_replay_failure = failure
                log.warning(
                    "probe: the keyword_llm replay failed (%s); its arm is unscored", failure
                )
        else:
            doc_arms[ARM_FTS] = _doc_fts(
                conn,
                nq,
                doc_id,
                arm_top_k[ARM_FTS],
                qlang=str(trace["router"].get("query_language") or "") or None,
            )

        # The doc's top candidate per arm — the rerank pool for "best chunk".
        top_ids: list[UUID] = []
        for arm_list in doc_arms.values():
            if arm_list and arm_list[0][0] not in top_ids:
                top_ids.append(arm_list[0][0])
        texts_by_id: dict[UUID, str] = {}
        langs_by_id: dict[UUID, str] = {}
        if top_ids:
            rows = conn.execute(
                text("SELECT chunk_id, text, language FROM km.chunks WHERE chunk_id = ANY(:ids)"),
                {"ids": top_ids},
            ).all()
            texts_by_id = {r.chunk_id: r.text for r in rows}
            langs_by_id = {r.chunk_id: r.language for r in rows}
            # OI-1156: a trace scored WITH the search header is replayed with it (its stamp, never today's lever)
            hdr = ((trace.get("stages") or {}).get("rerank_model") or {}).get("search_header")
            if hdr:
                texts_by_id = with_search_headers(
                    conn, texts_by_id, max_width=int(hdr["max_width"])
                )

    # Rerank OUTSIDE the read txn (never hold a DB txn across a model call). OI-217
    # lever B: prefer the TRACE-time rerank query (stages.rerank_query, written by
    # build_trace) — run_point_path may have reranked with a translation of the
    # normalized query, and would_rerank_rank compares these scores against the
    # trace's, which is only valid when both ran with the SAME string. Fall back to
    # router.normalized_query for traces persisted before the amendment. Embeds and
    # FTS above keep using the normalized query — the lever never touched them.
    stages: dict[str, Any] = trace["stages"]
    rerank_q = str(stages.get("rerank_query") or trace["router"]["normalized_query"])
    # Session 111 lane rr: the root that scored the TRACE (stages.rerank_model, absent on
    # traces persisted before it) vs the root serving NOW (read once, refuses an unregistered
    # one); a mismatch withholds the replayed score rather than compare two models' scores.
    trace_root = str((stages.get("rerank_model") or {}).get("model_root") or "") or None
    current_root: str | None = None
    reranker_changed: tuple[str, str] | None = None
    best_chunk_id: UUID | None = None
    rerank_score: float | None = None
    if top_ids:
        identity = llm.rerank_identity(RERANK_MODEL)
        current_root = identity.root
        if trace_root is not None and trace_root != identity.root:
            reranker_changed = (trace_root, identity.root)
        # Session 111 lane ppl: a trace scored under query_mode "per_passage_language" scored
        # each passage against the query of ITS class (km.common.rerank_profiles.
        # passage_query_class): the translation (stages.rerank_query) for passages in
        # rerank_model.passage_query.translated_language, router.normalized_query for every
        # other. The replay applies the SAME rule to the doc's candidates (one call per
        # non-empty class, merged by position — at most 3 documents, a one-shot admin probe).
        rm = stages.get("rerank_model") or {}
        pq = rm.get("passage_query") or {}
        t_lang = pq.get("translated_language")
        if rm.get("query_mode") == QUERY_MODE_PER_PASSAGE_LANGUAGE and t_lang:
            nq_trace = str(trace["router"]["normalized_query"])
            by_pos: dict[int, float] = {}
            for cls, q in ((PASSAGE_TRANSLATED, rerank_q), (None, nq_trace)):
                idx = [
                    i
                    for i, cid in enumerate(top_ids)
                    if (passage_query_class(langs_by_id.get(cid), t_lang) == PASSAGE_TRANSLATED)
                    == (cls is not None)
                ]
                if idx:
                    got = llm.rerank(
                        q,
                        [texts_by_id[top_ids[i]] for i in idx],
                        model=RERANK_MODEL,
                        identity=identity,
                    )
                    by_pos.update(zip(idx, (float(x) for x in got), strict=True))
            scores = [by_pos[i] for i in range(len(top_ids))]
        else:
            scores = llm.rerank(
                rerank_q,
                [texts_by_id[cid] for cid in top_ids],
                model=RERANK_MODEL,
                identity=identity,
            )
        best_chunk_id, best_score = min(
            zip(top_ids, scores, strict=True), key=lambda p: (-p[1], p[0].hex)
        )
        rerank_score = None if reranker_changed is not None else float(best_score)

    arm_scores: dict[str, float | None] = {a: None for a in _ARM_TOP_K_KEYS}
    if best_chunk_id is not None:
        for arm, arm_list in doc_arms.items():
            for cid, score in arm_list:
                if cid == best_chunk_id:
                    arm_scores[arm] = score
                    break

    fusion: list[dict] = stages.get("fusion", [])
    cutoff: dict[str, Any] = stages.get("cutoff") or {}
    # T11-DA-2: prefer the TRACE-time fusion parameters (stages.fusion_params, written by
    # run_ask) so the probe replays the run that produced the stored fusion list; fall back
    # to current config only for traces persisted before the amendment.
    fparams: dict[str, Any] = stages.get("fusion_params") or {}
    stored_w: dict[str, Any] = fparams.get("weights") or {}
    weights = {
        ARM_DENSE_TEXT: float(
            stored_w.get(ARM_DENSE_TEXT, cfg_value(cfg, "retrieval.arm_weight_dense_text"))
        ),
        ARM_DENSE_VISUAL: float(
            stored_w.get(ARM_DENSE_VISUAL, cfg_value(cfg, "retrieval.arm_weight_dense_visual"))
        ),
        ARM_FTS: float(stored_w.get(ARM_FTS, cfg_value(cfg, "retrieval.arm_weight_fts"))),
    }
    rrf_k = int(fparams.get("rrf_k", cfg_value(cfg, "retrieval.rrf_k")))
    # Session 111 row 3: a trace whose point path ran the KG arm stores it under stages.arms["kg"]; the probe replays it
    # from the trace (it has no document-local recompute) with the TRACE-time weight. Absent on every lever-off trace.
    fixed_ranks: dict[str, int] = {}
    kg_stored = (stages.get("arms") or {}).get(ARM_KG)
    if kg_stored and best_chunk_id is not None:
        weights[ARM_KG] = float(stored_w.get(ARM_KG, 1.0))
        for c in kg_stored:
            if c.get("chunk_id") == str(best_chunk_id):
                fixed_ranks[ARM_KG] = int(c["rank"])
                break
    kept = cutoff.get("kept")
    below_cutoff_top = int(
        fparams.get("below_cutoff_top", cfg_value(cfg, "retrieval.trace_below_cutoff_top"))
    )
    fusion_truncated = fusion_is_truncated(
        kept=kept, fusion_len=len(fusion), below_cutoff_top=below_cutoff_top
    )

    would_be_rank, would_arm_ranks, rrf_score = would_be_fused_rank(
        arm_scores=arm_scores,
        stored_arms=stages.get("arms", {}),
        fusion=fusion,
        weights=weights,
        rrf_k=rrf_k,
        arm_top_k=arm_top_k,
        fusion_truncated=fusion_truncated,
        fixed_ranks=fixed_ranks or None,
    )

    stored_fused_rank: int | None = None
    if best_chunk_id is not None:
        for i, f in enumerate(fusion, start=1):
            if f.get("chunk_id") == str(best_chunk_id):
                stored_fused_rank = i
                break

    # The trace's recorded tau first; a legacy trace without one falls back to the per-root
    # table for the root that scored it (else the root serving now) — never the retired
    # model-blind retrieval.tau (session 111 lane rr).
    tau_raw = cutoff.get("tau")
    tau: float | None
    if tau_raw is not None:
        tau = float(tau_raw)
    else:
        root = trace_root or current_root
        tau = rerank_settings(cfg, root).tau if root is not None else None

    # Would-be rerank rank vs the trace's STORED rerank scores (T11-DA-1): every
    # stored score strictly above a probe score >= τ is itself >= τ, so this rank
    # IS the would-be selection rank — beyond keep_top means cut by the cap.
    keep_top_raw = cutoff.get("keep_top")
    would_rerank_rank: int | None = None
    if rerank_score is not None:
        stored_rerank: list[dict] = stages.get("rerank", [])
        would_rerank_rank = 1 + sum(1 for r in stored_rerank if float(r["score"]) > rerank_score)

    # Distinguish the "no signal" causes per arm (T11-DA-4): arm skipped for lack of
    # embeddings vs no FTS match vs best chunk missing from that arm's list.
    arm_none_reasons: dict[str, str] = {}
    if arm_scores[ARM_DENSE_TEXT] is None:
        arm_none_reasons[ARM_DENSE_TEXT] = (
            "the document has no text-embedded chunks"
            if not counts.with_text
            else "the best chunk has no text embedding or fell outside the doc-restricted top-k"
        )
    if arm_scores[ARM_DENSE_VISUAL] is None:
        arm_none_reasons[ARM_DENSE_VISUAL] = (
            "the document has no visually-embedded chunks"
            if not counts.with_visual
            else "the best chunk has no visual embedding or fell outside the doc-restricted top-k"
        )
    if arm_scores[ARM_FTS] is None:
        arm_none_reasons[ARM_FTS] = (
            f"the keyword_llm replay failed ({kw_replay_failure}); the keyword arm could not be re-scored"
            if kw_replay_failure is not None
            else "no full-text match for this query in the document's chunks"
            if not doc_arms.get(ARM_FTS)
            else "the best chunk has no full-text match for this query"
        )

    explanation = build_explanation(
        doc_status=doc_status,
        retrievable_chunks=int(counts.retrievable),
        searchable_only_chunks=int(counts.searchable_only),
        best_chunk_id=best_chunk_id,
        arm_scores=arm_scores,
        would_arm_ranks=would_arm_ranks,
        arm_top_k=arm_top_k,
        rrf_score=rrf_score,
        would_be_rank=would_be_rank,
        fusion_len=len(fusion),
        stored_fused_rank=stored_fused_rank,
        rerank_score=rerank_score,
        tau=tau,
        fused_top_k=int(cfg_value(cfg, "retrieval.fused_top_k")),
        would_rerank_rank=would_rerank_rank,
        keep_top=(
            int(keep_top_raw) if keep_top_raw is not None and not stages.get("selection") else None
        ),
        document_first_ceiling=(
            int(stages["selection"]["ceiling"]) if stages.get("selection") else None
        ),
        arm_none_reasons=arm_none_reasons,
        reranker_changed=reranker_changed,
        pool_quotas=(
            dict(fparams.get("pool_quotas") or {})
            if fparams.get("pool_mode") == "union_quotas"
            else None
        ),
    )
    return ProbeResult(
        doc_id=doc_id,
        trace_id=trace_id,
        best_chunk_id=best_chunk_id,
        arm_scores=arm_scores,
        rerank_score=rerank_score,
        would_be_rank=would_be_rank,
        doc_status=doc_status,
        retrievable_chunks=int(counts.retrievable),
        explanation=explanation,
        reranker_changed=reranker_changed,
    )
