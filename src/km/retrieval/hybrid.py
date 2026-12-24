"""Hybrid retrieval arms + point-path assembly (Wave 3b Tasks 2/6; Design §7).

Arm functions run inside ONE read transaction with `set_retrieval_session` applied
first (`SET LOCAL` — callers must be in a txn). Eligibility predicate is pinned:
a chunk is retrievable iff ``chunks.retrievable AND documents.status IN
('active','degraded')``. ``run_point_path`` assembles the full point path:
normalize/detect → dual query embed → arms in one read txn (candidate-count
invariant, addendum major #8) → RRF → rerank → τ/keep-top cutoff.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import text

from km.common import db as _db
from km.common.config import ConfigError, cfg_value, embed_visual_model
from km.common.fa_fold import ARABIC_BLOCKS
from km.common.lang import Script, script_shares
from km.common.rerank_profiles import (
    PASSAGE_TRANSLATED,
    QUERY_MODE_PER_PASSAGE_LANGUAGE,
    QUERY_MODE_TRANSLATE_RU_REPLACE,
    passage_query_class,
    rerank_settings,
)
from km.common.search_header import HEADER_VERSION, read_levers
from km.ingest.embed import vector_literal, visual_dim
from km.pus.scope import bind_request_scope, current_store_id
from km.retrieval.fuse import rrf_fuse
from km.retrieval.graph import (
    SOURCE_REQUEST,
    GraphArms,
    GraphRecord,
    arms_from_levers,
    resolve_graph_arms,
)
from km.retrieval.kg_arm import KgArmResult, run_kg_arm
from km.retrieval.kg_bridge import MODE_TRANSLIT, MODE_TRANSLIT_EN, TranslitBridge
from km.retrieval.kg_match import DEFAULT_PARAMS as KG_DEFAULT_PARAMS
from km.retrieval.pool import build_rerank_pool
from km.retrieval.qlang import detect_query_language, normalize_query
from km.retrieval.rerank_translate import rerank_query_for, translation_language_for
from km.retrieval.selection import (
    MODE_DOCUMENT_FIRST,
    SelectionInfo,
    kg_reservations,
    resolve_row4_levers,
    select_document_first,
)
from km.retrieval.types import (
    ARM_DENSE_TEXT,
    ARM_DENSE_VISUAL,
    ARM_FTS,
    ARM_KG,
    ArmCandidate,
    PointPathResult,
    RerankedCandidate,
    RetrievalInvariantError,
)
from km.titles.search_header import with_search_headers

if TYPE_CHECKING:
    from km.common.llm import RerankCut

# Pinned eligibility predicate (Global constraint 4).
_ELIGIBLE = "c.retrievable AND d.status IN ('active', 'degraded')"


# hnsw.iterative_scan values pgvector accepts; anything else is a config typo that
# must fail loud, not reach set_config (session-32 Block-3, OI-16).
_ITERATIVE_SCAN_VALUES = frozenset({"off", "relaxed_order", "strict_order"})
#: ``retrieval.hnsw_iterative_scan`` absent (OI-1212): set_retrieval_session leaves the session GUC untouched.
_KEY_ABSENT = object()

#: The rerank alias the point path scores with (a LiteLLM stable name).
RERANK_MODEL = "km-rerank"


# --------------------------------------------------------------- personal search (PUS-P4-H3)
# Lane E-API-2 (session 142; docs/plans/session-142/pus/IMPLEMENTATION-PLAN.md section 8, CONTRACTS.md C-B section
# 2.3): under a PERSONAL request (scope ``mine``: the request store of ``km.pus.scope`` is set) every arm runs the
# functions of overlays 0003 / 0004 BY NAME with bind parameters. Each function puts ``km.current_store()``'s literal
# into its own statement, so the planner can use the store's per-store index; nothing here builds a store literal.
# The corpus statements above are untouched: with no request store every arm builds exactly the statement it built
# before (tests/unit/retrieval/test_personal_search_sql.py pins them byte for byte).


@dataclass(frozen=True)
class PersonalSearch:
    """How a personal request searches: ``indexes_ready`` is the store's mirror flag, read inside the point path's
    read transaction. False (the store's four per-store indexes are not built yet, or the mirror has no row) takes
    the EXACT dense route: recall 1.0 by construction, never a starved filtered scan of a shared index."""

    indexes_ready: bool


#: The mirror flag of the caller's own store (``km.stores_mirror`` has no row-level security; the store is the
#: transaction's ``km.store`` setting, never a value from Python).
PERSONAL_READY_SQL = (
    "SELECT indexes_ready FROM km.stores_mirror WHERE store_id = km.current_store()"
)
#: dense column -> its per-store-index function (overlay 0003 section 8).
PERSONAL_DENSE_FN = {
    "embedding": "km.personal_dense_text",
    "embedding_v": "km.personal_dense_visual",
}


def personal_request() -> bool:
    """True when this request is on a personal store; decided ONCE per entry point.

    REFUSES (``PlaneRoutingError``) the personal plane without a request store: such a thread reaches km_personal
    unscoped, and the corpus statements must never be its fallback."""
    if current_store_id() is not None:
        return True
    if _db.current_plane() == "personal":
        raise _db.PlaneRoutingError(
            "personal plane without a request store: the search refuses (no corpus fallback)"
        )
    return False


def read_personal_search(conn) -> PersonalSearch:
    """The store's search mode, read on ``conn`` (the point path's read transaction; never cached: the DDL worker
    sets the flag when the indexes become valid and the purge clears it)."""
    ready = conn.execute(text(PERSONAL_READY_SQL)).scalar_one_or_none()
    return PersonalSearch(indexes_ready=bool(ready))


def personal_dense_sql(column: str, personal: PersonalSearch) -> str:
    """The personal dense statement: the store's per-store-index function once its indexes are ready, else the
    exact route. Binds ``:qvec`` and ``:k`` as the corpus statement does (and ``:col`` on the exact route)."""
    if column not in PERSONAL_DENSE_FN:
        raise ValueError("not a dense column")
    src = (
        f"{PERSONAL_DENSE_FN[column]}(CAST(:qvec AS vector), :k)"
        if personal.indexes_ready
        else "km.personal_dense_exact(:col, CAST(:qvec AS vector), :k)"
    )
    return f"SELECT chunk_id, score FROM {src} ORDER BY score DESC, chunk_id"


#: The personal full-text statement: the definer of overlay 0004 with the corpus builder's two leg switches.
PERSONAL_FTS_SQL = (
    "SELECT chunk_id, score FROM km.personal_fts(:q, :k, :han, :fa) ORDER BY score DESC, chunk_id"
)


def set_retrieval_session(conn, cfg) -> int:
    """SET LOCAL hnsw.ef_search covering the dense top-ks (major #8); returns the ef used.

    Also applies ``retrieval.hnsw_iterative_scan`` whenever the key is present, ``"off"`` included; with no key
    the session GUC is left untouched, at the server default (OI-1212: pgvector 1.0.0, installed 2026-12-11, moved
    that default from ``off`` to ``strict_order``, so a configured ``off`` must be written, never skipped).
    Why the setting exists: eligibility post-filtering over a real HNSW scan can leave an arm below
    min(top_k, universe) and trip the major-#8 invariant — measured live in
    session 32 (88 < 100 at ef=120, universe=12196; 1,067 embedded-but-ineligible
    chunks share the index). Iterative scan keeps scanning until enough tuples
    survive the filter — BOUNDED by ``hnsw.max_scan_tuples`` (default 20,000, never
    set in ``km.toml``), so the guarantee is exhaustive only while the index is
    smaller than that bound (13,263 rows at fix time). "strict_order" preserves
    exact distance ordering so RRF rank semantics are unchanged.

    **Session 136 (lanes HNSWV / HNSWFIX / HNSWFIX2, migrations 0060 + 0061): the vector columns
    are indexed ONLY by partial HNSW indexes ``WHERE retrievable`` (chunks_embedding_hnsw_retr,
    chunks_embedding_v_hnsw_retr); the full indexes are dropped.** The session-133 reading below
    ("the bound does NOT bind", 54 ineligible rows) was taken against the FULL indexes and is
    SUPERSEDED: on STORE-W the full indexes held 238,650 text / 37,224 visual ineligible vectors,
    which trapped the filtered scan (0-row visual arm) and starved it (silent recall loss), and
    no setting here reached that. With only the partial indexes, every graph entry is
    retrievable-flagged, so the scan filters only on document status / graphic_dropped. The
    partial indexes serve the dense arms only while ``_ELIGIBLE`` keeps the bare
    ``c.retrievable`` conjunct (pinned by tests/integration/retrieval/test_partial_hnsw_plan.py).
    Re-check the ``hnsw.max_scan_tuples`` bound against the ``_retr`` index sizes at the next
    re-ingest (R-131-4): today 34,773 text rows (over the 20,000 bound) and 4,588 visual (under).

    Historical (session 133, lane HNS, OI-371, read against the FULL indexes): the size trigger
    fired at session 80 (R-18: the text index passed 20,000 rows). On the store the probe read
    (``eval/reports/session-133/hns/probes/hns_probe.out``) the text index held 35,151 rows,
    54 of them embedded-but-ineligible (visual 4,596 / 0). pgvector 0.8.6's text-index scan EMITTED
    at least 20,755 tuples before the 20,000 bound stopped it (minimum over 5 queries; even at
    ``hnsw.max_scan_tuples = 1`` its first pass emitted at least 750 text / 472 visual), so an arm
    could fall short only when more than ``emitted - top_k`` of them were ineligible. 454
    stored-vector queries through this function and the dense arms at the production top-k / ef:
    0 short reads on that store. A shortfall is LOUD, never silent:
    :func:`run_point_path` raises ``RetrievalInvariantError`` on any arm below
    ``min(top_k, universe)``. A known-worse case shows it: a starving 1/300 filter at the default
    bound reads 67 < 100 and raises, and the surge driver records it as an error row
    (``hns_probe_g.out``). Re-check at the post-Wave-9 re-ingest (R-131-4). **No value is
    changed by this comment.**
    """
    ef = max(
        int(cfg_value(cfg, "retrieval.hnsw_ef_search")),
        int(cfg_value(cfg, "retrieval.dense_top_k_text")),
        int(cfg_value(cfg, "retrieval.dense_top_k_visual")),
    )
    # set_config(..., is_local=true) == SET LOCAL, but parameterizable.
    conn.execute(text("SELECT set_config('hnsw.ef_search', :ef, true)"), {"ef": str(ef)})
    raw = cfg_value(cfg, "retrieval.hnsw_iterative_scan", default=_KEY_ABSENT)
    if raw is _KEY_ABSENT:
        return ef  # no key: the session keeps the server default (untouched)
    iterative = str(raw)
    if iterative not in _ITERATIVE_SCAN_VALUES:
        raise ValueError(
            f"retrieval.hnsw_iterative_scan={iterative!r} — must be one of "
            f"{sorted(_ITERATIVE_SCAN_VALUES)}"
        )
    # km.toml is authoritative: the configured value is written whatever it is, "off" included (OI-1212)
    conn.execute(text("SELECT set_config('hnsw.iterative_scan', :v, true)"), {"v": iterative})
    return ef


def _dense_arm(
    conn,
    column: str,
    query_vec: list[float],
    top_k: int,
    *,
    personal: PersonalSearch | None = None,
) -> list[ArmCandidate]:
    if personal is not None:
        binds: dict[str, Any] = {"qvec": vector_literal(query_vec), "k": top_k}
        if not personal.indexes_ready:
            binds["col"] = column
        rows = conn.execute(text(personal_dense_sql(column, personal)), binds).all()
    else:
        rows = conn.execute(
            text(
                f"SELECT c.chunk_id, 1 - (c.{column} <=> CAST(:qvec AS vector)) AS score"
                "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
                f" WHERE {_ELIGIBLE} AND c.{column} IS NOT NULL"
                f" ORDER BY c.{column} <=> CAST(:qvec AS vector)"
                " LIMIT :k"
            ),
            {"qvec": vector_literal(query_vec), "k": top_k},
        ).all()
    return [
        ArmCandidate(chunk_id=r.chunk_id, score=float(r.score), rank=i + 1)
        for i, r in enumerate(rows)
    ]


def dense_text_arm(
    conn, cfg, query_vec: list[float], *, personal: PersonalSearch | None = None
) -> list[ArmCandidate]:
    """BGE-M3 text arm over chunks.embedding (cosine; partial HNSW chunks_embedding_hnsw_retr, migrations 0060/0061).
    ``personal``: the store's function instead (PUS-P4-H3)."""
    return _dense_arm(
        conn,
        "embedding",
        query_vec,
        int(cfg_value(cfg, "retrieval.dense_top_k_text")),
        personal=personal,
    )


def dense_visual_arm(
    conn, cfg, query_vec: list[float], *, personal: PersonalSearch | None = None
) -> list[ArmCandidate]:
    """Visual arm over chunks.embedding_v (B1/D-IMPL-28; partial HNSW chunks_embedding_v_hnsw_retr, 0060/0061).
    ``personal``: the store's function instead (PUS-P4-H3)."""
    return _dense_arm(
        conn,
        "embedding_v",
        query_vec,
        int(cfg_value(cfg, "retrieval.dense_top_k_visual")),
        personal=personal,
    )


#: E9 B1: the FTS arm's third leg — overlapping Han bigrams through 'simple', built by the SAME
#: SQL function the trigger used at index time (migration 0040), so write/read segmentation
#: symmetry is structural. Appended ONLY when the normalized query carries Han: with a Han-free
#: query the assembled statement is BYTE-IDENTICAL to the pre-B1 one (T-1,
#: tests/unit/retrieval/test_fts_sql_identity.py). Keyed on Han PRESENCE, not on qlang == "zh",
#: so a mixed zh/en query is served too and there is ONE definition of "is this Chinese" — the
#: registry. Known precision cost (R-8): an unquoted zh query is an AND of bigrams (a bag).
ZH_LEG_SQL = (
    "  UNION ALL"
    "  SELECT c.chunk_id, ts_rank_cd(c.tsv, q) AS score"
    "    FROM km.chunks c JOIN km.documents d USING (doc_id),"
    "         websearch_to_tsquery('simple', km.han_bigrams(:q)) q"
    f"  WHERE numnode(q) > 0 AND c.tsv @@ q AND {_ELIGIBLE}"
)

#: Session 142 lane fa-search (Farsi inventory FA-06; Farsi DESIGN §2.3 "Query side"): the FTS arm's Farsi legs. The
#: index folds an fa chunk (and an und / mixed chunk carrying an Arabic-block code point) through
#: ``km.fa_fold(km.strip_bidi(t))`` and ``km.fa_fold_solid(km.strip_bidi(t))`` into 'simple' (migration 0065); these two
#: legs apply the SAME SQL functions to the query, so a Persian question written with Arabic yeh / kaf, Arabic-Indic or
#: Persian digits, or the half-space as a space, deleted or kept, meets the folded index. Two legs, as the index holds
#: two spellings: the split one (ZWNJ -> space) and the solid one (ZWNJ deleted). Appended ONLY when the query carries an
#: Arabic-block code point (:func:`query_carries_arabic`): for every other query the statement is BYTE-IDENTICAL to the
#: one before this lane (tests/unit/retrieval/test_fa_query_leg_sql.py). Like the Han leg, an unquoted query is an AND
#: of its folded words, and ``max(score)`` across legs is the known E9 R-7 issue (RRF reads ranks only).
FA_LEG_SQL = (
    "  UNION ALL"
    "  SELECT c.chunk_id, ts_rank_cd(c.tsv, q) AS score"
    "    FROM km.chunks c JOIN km.documents d USING (doc_id),"
    "         websearch_to_tsquery('simple', km.fa_fold(km.strip_bidi(:q))) q"
    f"  WHERE numnode(q) > 0 AND c.tsv @@ q AND {_ELIGIBLE}"
    "  UNION ALL"
    "  SELECT c.chunk_id, ts_rank_cd(c.tsv, q) AS score"
    "    FROM km.chunks c JOIN km.documents d USING (doc_id),"
    "         websearch_to_tsquery('simple', km.fa_fold_solid(km.strip_bidi(:q))) q"
    f"  WHERE numnode(q) > 0 AND c.tsv @@ q AND {_ELIGIBLE}"
)

_FTS_HEAD = (
    "WITH hits AS ("
    "  SELECT c.chunk_id, ts_rank_cd(c.tsv, q) AS score"
    "    FROM km.chunks c JOIN km.documents d USING (doc_id),"
    "         websearch_to_tsquery('english', :q) q"
    f"  WHERE numnode(q) > 0 AND c.tsv @@ q AND {_ELIGIBLE}"
    "  UNION ALL"
    "  SELECT c.chunk_id, ts_rank_cd(c.tsv, q) AS score"
    "    FROM km.chunks c JOIN km.documents d USING (doc_id),"
    "         websearch_to_tsquery('russian', :q) q"
    f"  WHERE numnode(q) > 0 AND c.tsv @@ q AND {_ELIGIBLE}"
)
_FTS_TAIL = (
    ") SELECT chunk_id, max(score) AS score FROM hits"
    "  GROUP BY chunk_id ORDER BY score DESC, chunk_id LIMIT :k"
)


def query_carries_han(query: str) -> bool:
    """Registry-decided: any Han letter share > 0 in the (normalized) query."""
    return script_shares(query).get(Script.HAN, 0.0) > 0.0


def query_carries_arabic(query: str) -> bool:
    """Any code point in the five Arabic blocks of ``km.common.fa_fold.ARABIC_BLOCKS`` — the SAME test the index's
    ELSE branch applies to a chunk's text (migration 0065), so the query side and the index side agree on "carries
    Arabic script". Code points, not letters: a Persian-digit-only query takes the fa legs (the fold maps its digits to
    ASCII, as it does in the index)."""
    return any(lo <= ord(ch) <= hi for ch in query for lo, hi in ARABIC_BLOCKS)


def build_fts_sql(query: str) -> str:
    """The exact statement `fts_arm` executes for `query` — pure, so T-1 can assert identity."""
    return (
        _FTS_HEAD
        + (ZH_LEG_SQL if query_carries_han(query) else "")
        + (FA_LEG_SQL if query_carries_arabic(query) else "")
        + _FTS_TAIL
    )


def fts_arm(
    conn,
    cfg,
    query: str,
    *,
    qlang: str | None = None,
    personal: PersonalSearch | None = None,
) -> list[ArmCandidate]:
    """FTS arm: websearch_to_tsquery in BOTH configs (+ the Han-bigram leg when the query
    carries Han — E9 B1; + the two Farsi fold legs when it carries an Arabic-block code point — FA-06), union deduped
    keeping max score.

    Empty / stopword-only tsqueries (numnode = 0) contribute nothing → empty arm. `qlang` is
    threaded for the trace/probe record only; the zh leg keys on Han presence (module note).
    ⚠ R-7 / OI-267: `max(score)` mixes ts_rank_cd on 'simple'-bigram vs stemmer scales on
    mixed queries — measured in B7, not here.

    ``personal`` (PUS-P4-H3): the store's definer ``km.personal_fts`` with the SAME two leg switches, decided by the
    same two functions as the corpus statement (overlay 0004 carries the Farsi legs).
    """
    k = int(cfg_value(cfg, "retrieval.fts_top_k"))
    if personal is not None:
        rows = conn.execute(
            text(PERSONAL_FTS_SQL),
            {
                "q": query,
                "k": k,
                "han": query_carries_han(query),
                "fa": query_carries_arabic(query),
            },
        ).all()
    else:
        rows = conn.execute(text(build_fts_sql(query)), {"q": query, "k": k}).all()
    return [
        ArmCandidate(chunk_id=r.chunk_id, score=float(r.score), rank=i + 1)
        for i, r in enumerate(rows)
    ]


def retrievable_universe(conn) -> dict[str, int]:
    """PER-ARM eligible universes (the candidate-count invariant asserts per arm).

    dense_text: eligible ∧ embedding IS NOT NULL;
    dense_visual: eligible ∧ embedding_v IS NOT NULL (legitimately tiny or zero).

    Under a personal request the same statement runs as the app role under row-level security: the universe is the
    store's OWN eligible chunk count (tests/integration/test_pus_personal_search.py).
    """
    row = conn.execute(
        text(
            "SELECT count(*) FILTER (WHERE c.embedding IS NOT NULL) AS dense_text,"
            "       count(*) FILTER (WHERE c.embedding_v IS NOT NULL) AS dense_visual"
            "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
            f" WHERE {_ELIGIBLE}"
        )
    ).one()
    return {"dense_text": int(row.dense_text), "dense_visual": int(row.dense_visual)}


# --------------------------------------------------------------- point path (Task 6)

#: dense arm name -> (arm function attr, top-k config key). The invariant asserts
#: each dense arm against ITS OWN universe (the visual universe is legitimately tiny).
_DENSE_ARM_TOP_K = {
    ARM_DENSE_TEXT: "retrieval.dense_top_k_text",
    ARM_DENSE_VISUAL: "retrieval.dense_top_k_visual",
}


def _chunk_texts(conn, chunk_ids: list[UUID]) -> dict[UUID, str]:
    """Chunk texts for the rerank stage, keyed by chunk_id."""
    if not chunk_ids:
        return {}
    rows = conn.execute(
        text("SELECT chunk_id, text FROM km.chunks WHERE chunk_id = ANY(:ids)"),
        {"ids": chunk_ids},
    ).all()
    return {r.chunk_id: r.text for r in rows}


def _chunk_languages(conn, chunk_ids: list[UUID]) -> dict[UUID, str]:
    """``chunks.language`` (NOT NULL, migration 0001) for the rerank pool, keyed by chunk_id.

    Session 111 lane ppl: read unconditionally inside the point path's ONE read txn (the rerank
    mode is resolved after the txn closes); PK-bounded, at most the pool's size.
    """
    if not chunk_ids:
        return {}
    rows = conn.execute(
        text("SELECT chunk_id, language FROM km.chunks WHERE chunk_id = ANY(:ids)"),
        {"ids": chunk_ids},
    ).all()
    return {r.chunk_id: r.language for r in rows}


@dataclass
class _RerankStage:
    """What the rerank stage hands back to ``run_point_path`` (and to the ppl criterion)."""

    reranked: list[RerankedCandidate]
    rerank_query: str
    rerank_query_language: str | None
    rerank_translate_failed: dict[str, str] | None
    tau: float | None
    rerank_model: dict | None


def _rerank_call(llm, identity, query: str, docs: list[str], idx: list[int]):
    """One km-rerank call over the pool positions ``idx``: (scores by position, cuts by position)."""
    cuts: list[RerankCut] = []
    scores = llm.rerank(
        query, [docs[i] for i in idx], model=RERANK_MODEL, identity=identity, cuts=cuts
    )
    if len(scores) != len(idx):
        raise RetrievalInvariantError(f"rerank returned {len(scores)} scores for {len(idx)} docs")
    return list(zip(idx, (float(x) for x in scores), strict=True)), [
        (idx[c.index], c) for c in cuts
    ]


def _rerank_stage(
    llm,
    cfg,
    nq: str,
    qlang: str,
    rerank_pool: list,
    texts_by_id: dict[UUID, str],
    langs_by_id: dict[UUID, str],
) -> _RerankStage:
    """The rerank stage of the point path — the SEAM the lane-ppl criterion drives offline.

    Session 111 lane rr (RR PLAN rows 1-2, R-110-14): the reranker is identified ONCE by its
    ENGINE-REPORTED weights root (LLMClient.rerank_identity — refuses an unread/ambiguous/
    unregistered root), and that ONE resolution selects the client template (identity=), the
    cutoff tau and the query mode from the km.toml-only [retrieval.rerank_by_model."<root>"]
    table, carried on the result for the trace. An EMPTY pool reranks nothing: no identity read,
    tau/rerank_model None.

    Query modes: ``original`` — one call with ``nq``. ``translate_ru_replace`` (OI-217 lever B ==
    the retired rerank_translate_query = "ru") — a RUSSIAN question is translated for the rerank
    call ONLY, fail-open; every other language byte-untouched. ``per_passage_language`` (session
    111 lane ppl, R-110-1/-14 — the bge fallback's mode): passages in the OTHER of {en, ru} are
    scored against the lever-B translation, every other passage (the question's language, und,
    mixed, a THIRD language) against ``nq``; the original-class call starts at once and runs in
    PARALLEL with translate→translated-class call; scores are merged back by POOL position. No
    translation is requested when the pool holds no other-language passage; on fail-open the
    target passages are scored with ``nq`` too (``rerank_translate_failed`` set as today).
    ``stages.rerank_query`` is then the translation iff it scored passages, and
    ``rerank_model.passage_query`` carries the coordinates (no text).

    Lane rrt (R-110-11 B): an over-window pair is scored on the part that FITS; every cut is
    carried under rerank_model.truncated (chunk id + token counts), mapped from each call's own
    document index to the POOL position, ordered by pool position.
    """
    if not rerank_pool:
        return _RerankStage([], nq, None, None, None, None)
    identity = llm.rerank_identity(RERANK_MODEL)
    settings = rerank_settings(cfg, identity.root)
    tau, query_mode = settings.tau, settings.query_mode
    stamp: dict[str, Any] = {**identity.stamp(), "tau": tau, "query_mode": query_mode}
    rq, rq_lang, rq_failed = nq, None, None
    docs = [texts_by_id[f.chunk_id] for f in rerank_pool]
    everything = list(range(len(rerank_pool)))
    if query_mode == QUERY_MODE_PER_PASSAGE_LANGUAGE:
        target = translation_language_for(qlang)
        tgt_idx = [
            i
            for i, f in enumerate(rerank_pool)
            if passage_query_class(langs_by_id.get(f.chunk_id), target) == PASSAGE_TRANSLATED
        ]
        tgt_set = set(tgt_idx)
        orig_idx = [i for i in everything if i not in tgt_set]
        if not tgt_idx:
            scored, cuts = _rerank_call(llm, identity, nq, docs, everything)
            calls, translated_lang = 1, None
        else:
            outcome_box: list = []

            def translated_leg():
                outcome = rerank_query_for(llm, cfg, nq, qlang)
                outcome_box.append(outcome)
                return _rerank_call(llm, identity, outcome.query, docs, tgt_idx)

            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="km-rerank-ppl") as ex:
                # PUS-P4-H1: a pool thread starts in an empty context; both legs carry the request plane and store
                futs = [ex.submit(bind_request_scope(lambda _none: translated_leg()), None)]
                if orig_idx:
                    futs.insert(
                        0,
                        ex.submit(
                            bind_request_scope(
                                lambda _none: _rerank_call(llm, identity, nq, docs, orig_idx)
                            ),
                            None,
                        ),
                    )
                # Read EVERY future (the with-block joins both); the first exception in list
                # order (original leg first) propagates, exactly as a single call's would.
                errors = [f.exception() for f in futs]
                first = next((e for e in errors if e is not None), None)
                if first is not None:
                    raise first
                parts = [f.result() for f in futs]
            outcome = outcome_box[0]
            rq_failed = outcome.fail_detail
            translated_lang = outcome.language  # None on fail-open (scored with nq)
            if translated_lang is not None:
                rq, rq_lang = outcome.query, translated_lang
            scored = [p for part in parts for p in part[0]]
            cuts = [c for part in parts for c in part[1]]
            calls = len(futs)
        n_translated = len(tgt_idx) if translated_lang is not None else 0
        stamp["passage_query"] = {
            "translated_language": translated_lang,
            "n_original": len(rerank_pool) - n_translated,
            "n_translated": n_translated,
            "calls": calls,
        }
    else:
        if query_mode == QUERY_MODE_TRANSLATE_RU_REPLACE and qlang == "ru":
            outcome = rerank_query_for(llm, cfg, nq, qlang)
            rq, rq_lang, rq_failed = outcome.query, outcome.language, outcome.fail_detail
        scored, cuts = _rerank_call(llm, identity, rq, docs, everything)
    by_pos = dict(scored)
    # Every pool position exactly once: a MISS (sorted keys) and a DUPLICATE (the dict would
    # silently collapse it — Fable r1 finding 3) both refuse.
    if len(scored) != len(everything) or sorted(by_pos) != everything:
        raise RetrievalInvariantError("rerank merge did not cover every pool position exactly once")
    stamp["truncated"] = [
        {"chunk_id": str(rerank_pool[pos].chunk_id), **c.as_record()}
        for pos, c in sorted(cuts, key=lambda pc: pc[0])
    ]
    reranked = sorted(
        (
            RerankedCandidate(chunk_id=f.chunk_id, rerank_score=by_pos[i])
            for i, f in enumerate(rerank_pool)
        ),
        key=lambda r: (-r.rerank_score, r.chunk_id.hex),
    )
    return _RerankStage(reranked, rq, rq_lang, rq_failed, tau, stamp)


#: Session 111 redesign row 3: the ONE key that switches the knowledge-graph arm on (lane r1's union-pool quota for the
#: kg source; km.toml-only by the `retrieval.redesign.` prefix). 0 (the code default) = the arm is never computed.
KG_QUOTA_KEY = "retrieval.redesign.pool_quota_kg"
KG_WEIGHT_KEY = "retrieval.redesign.arm_weight_kg"
POOL_MODE_KEY = "retrieval.redesign.pool_mode"


def kg_pool_quota(cfg) -> int:
    """The KG arm's quota; 0 = OFF. REFUSES (ConfigError) a non-integer / negative value, and a positive quota while the
    pool is not lane r1's ``union_quotas`` — under today's ``rrf_truncate`` a fourth RRF arm would reorder the fused list
    and move the truncation, which is not the design (RD A.2 / C). Called at km-api start-up and per ask (cheap)."""
    raw = cfg_value(cfg, KG_QUOTA_KEY, 0)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise ConfigError(f"{KG_QUOTA_KEY}={raw!r} — must be a non-negative integer")
    if raw > 0:
        mode = cfg_value(cfg, POOL_MODE_KEY, "rrf_truncate")
        if mode != "union_quotas":
            raise ConfigError(
                f"{KG_QUOTA_KEY}={raw} needs {POOL_MODE_KEY} = 'union_quotas' (got {mode!r}): the knowledge-graph "
                "arm is a union-pool source, never a fourth RRF-truncated arm"
            )
    return raw


#: Session 112 lane r3b (OI-513, R-110-16): the question-time cross-script bridge inside the KG arm (km.toml-only by the
#: prefix). "off" (the code default) = run_kg_arm is called exactly as lane r3 calls it (no bridge keyword).
KG_BRIDGE_KEY = "retrieval.redesign.kg_bridge"
KG_BRIDGE_MODES = ("off", "translit", "translit_en")  # translit_en: session 113 lane L-BR row 1


def kg_bridge_mode(cfg, *, link: bool | None = None) -> str:
    """The bridge mode; REFUSES (ConfigError) an unknown value, and a non-"off" mode while neither the KG arm
    (pool_quota_kg > 0) nor THE LINK ([graph.retrieval].link, K3 lane L7: the bridge is F-2 inside it) is on — a bridge
    that can never run would be a silent no-op. Called at km-api start-up and per ask; ``link`` is the ask's own arms'
    (None: the [graph.retrieval] lever, read only when the bridge is configured with the KG arm off)."""
    raw = cfg_value(cfg, KG_BRIDGE_KEY, "off")
    if not isinstance(raw, str) or raw not in KG_BRIDGE_MODES:
        raise ConfigError(f"{KG_BRIDGE_KEY}={raw!r} — must be one of {KG_BRIDGE_MODES}")
    if raw != "off" and kg_pool_quota(cfg) == 0:
        if not (link if link is not None else arms_from_levers(cfg).link):
            raise ConfigError(
                f"{KG_BRIDGE_KEY}={raw!r} needs the knowledge-graph arm on ({KG_QUOTA_KEY} > 0) or the graph's "
                "link ([graph.retrieval].link): the bridge runs only inside one of them"
            )
    return raw


def kg_arm_weight(cfg) -> float:
    raw = cfg_value(cfg, KG_WEIGHT_KEY, 1.0)
    if isinstance(raw, bool) or not isinstance(raw, int | float) or raw < 0:
        raise ConfigError(f"{KG_WEIGHT_KEY}={raw!r} — must be a non-negative number")
    return float(raw)


def _pool_docs(conn, chunk_ids: list[UUID]) -> dict[UUID, tuple[UUID, str]]:
    """chunk_id -> (doc_id, document title) for the rerank pool — session 111 lane r4 (redesign row 4, DARK). Issued
    ONLY when selection_mode = "document_first", coverage_line = true or tier3_mode != "off" (session 136), inside the point path's read txn; keyed by the
    pool's own ids (which already exclude drop markers)."""
    if not chunk_ids:
        return {}
    rows = conn.execute(
        text(
            "SELECT c.chunk_id, c.doc_id,"
            " COALESCE(d.title, d.filename) AS title"
            " FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id"
            " WHERE c.chunk_id = ANY(:ids)"
        ),
        {"ids": chunk_ids},
    ).all()
    return {r.chunk_id: (r.doc_id, r.title) for r in rows}


def run_point_path(engine, cfg, llm, query: str) -> PointPathResult:
    """Full point path per Design §7 / wave-3b pinned flow; returns the pinned result.

    Raises :class:`RetrievalInvariantError` when a dense arm returns fewer than
    ``min(its top_k, its own arm universe)`` candidates (addendum major #8 — the
    ef_search session setting is supposed to make HNSW exhaustive to top-k).
    """
    timings: dict[str, float] = {}
    # PUS-P4-H3: decided ONCE, before any model call (a personal plane with no request store refuses here)
    is_personal = personal_request()
    nq = normalize_query(query)
    qlang = detect_query_language(query)
    kg_quota = kg_pool_quota(cfg)
    kg_result: KgArmResult | None = None
    # K3 lane L7 (DESIGN-KG 1.10.4): the ask's GRAPH ARMS, decided ONCE here (an evaluation's request, else the
    # [graph.retrieval] levers, validated); a personal request keeps today's ask (the graph's rungs are corpus-plane
    # reads). Every lever off = GraphArms() = today's: no rung below runs and nothing is recorded. An evaluation's
    # request inherits neither the dark KG arm nor the bridge lever (EVAL.28): its arms state the bridge.
    graph = GraphArms() if is_personal else resolve_graph_arms(cfg)
    grec = None if graph.today else GraphRecord(graph)
    if graph.source == SOURCE_REQUEST:
        kg_quota = 0
    kg_bridge = (
        graph.bridge
        if graph.source == SOURCE_REQUEST
        else kg_bridge_mode(cfg, **({"link": True} if graph.link else {}))
    )
    # Session 111 lane r4 (redesign row 4, DARK): every row-4 lever resolves up front (a typo fails the ask loudly).
    row4 = resolve_row4_levers(cfg)
    header_levers = read_levers(cfg)
    document_first = row4["selection_mode"] == MODE_DOCUMENT_FIRST
    pool_docs: dict[UUID, tuple[UUID, str]] | None = None

    # The keyword-arm plan resolves up front (a typo fails the ask loudly). Absent keys == today's arm and no model
    # call is made. Session 113 (R-113-3, DARK): "llm_terms" launches the LLM keyword draw NOW so it overlaps the query
    # embeds, and joins it before the read transaction opens (never across it). (OR-legs was removed, session 113.)
    from km.retrieval.keyword_langs import resolve_keyword_plan

    kw_plan = resolve_keyword_plan(cfg)
    kw_job = None
    # K3 lane L7 SV-2 (DESIGN-KG 1.10.5; R-147-78 (1), DARK): when the link makes an exact, specific name hit, its name
    # forms ARE the keyword concepts and the keyword model call is not made. One short read before the draw would start.
    sv2_names: list[list[tuple[str, str]]] | None = None
    if kw_plan.llm_terms and graph.keyword_terms_from_link and grec is not None:
        with grec.step("sv2_link"):
            sv2_names = _sv2_name_concepts(engine, nq, kw_plan) or None
        grec.count("sv2_concepts", len(sv2_names or ()))
    if kw_plan.llm_terms and sv2_names is None:
        from km.retrieval.keyword_llm import start_keyword_llm

        kw_job = start_keyword_llm(llm, cfg, nq, qlang, kw_plan)

    # Dual query embedding: BGE-M3 text arm (phase-resolved text endpoint, no model arg)
    # + the phase-resolved visual endpoint in TEXT/query mode with the pinned MRL dim
    # (D-IMPL-12/28; docs/model-mapping.md). One timing bucket covers both calls.
    t0 = time.perf_counter()
    try:
        qvec_text = llm.embed_texts([nq])[0]
        qvec_visual = llm.embed_texts(
            [nq], model=embed_visual_model(cfg), dimensions=visual_dim(cfg)
        )[0]
    except BaseException:
        # an embed failure must not leave the keyword executor behind — release it (no wait) and re-raise
        if kw_job is not None:
            kw_job.cancel()
        raise
    timings["embed"] = (time.perf_counter() - t0) * 1000.0
    kw_draw = None
    if kw_job is not None:
        t0 = time.perf_counter()
        kw_draw = kw_job.collect()
        timings["keyword_llm_wait"] = (time.perf_counter() - t0) * 1000.0
    elif sv2_names is not None:
        from km.retrieval.keyword_llm import KeywordDraw

        kw_draw = KeywordDraw()  # SV-2: no model's draw; the concepts are the link's names

    # ONE read txn: SET LOCAL session settings, three arms, per-arm universes, and
    # the rerank text fetch (Global constraint 6; the model call happens after).
    # REPEATABLE READ is load-bearing, not an optimization: it pins ONE snapshot for
    # the whole txn. Under the engine-default READ COMMITTED each statement sees its
    # own snapshot, so a concurrent chunk activation/quarantine landing between the
    # arm queries and retrievable_universe() makes the major-#8 candidate-count
    # invariant below fail spuriously (and _chunk_texts could miss a row → KeyError).
    with (
        engine.connect() as conn,
        conn.execution_options(isolation_level="REPEATABLE READ").begin(),
    ):
        set_retrieval_session(conn, cfg)
        # PUS-P4-H3: the arms take the store's search mode as a keyword only on a personal request, so a corpus
        # request calls every arm exactly as before
        pkw: dict[str, Any] = {"personal": read_personal_search(conn)} if is_personal else {}

        arms: dict[str, list[ArmCandidate]] = {}
        t0 = time.perf_counter()
        arms[ARM_DENSE_TEXT] = dense_text_arm(conn, cfg, qvec_text, **pkw)
        timings["dense_text"] = (time.perf_counter() - t0) * 1000.0
        t0 = time.perf_counter()
        arms[ARM_DENSE_VISUAL] = dense_visual_arm(conn, cfg, qvec_visual, **pkw)
        timings["dense_visual"] = (time.perf_counter() - t0) * 1000.0

        # Session 111 redesign row 3 (DARK): the knowledge-graph arm — the ORIGINAL question only (lane r2's translations
        # and lane r3b's bridge plug into run_kg_arm's seams). Same snapshot as the other arms.
        # K3 lane L7: THE LINK (F-1) and H-MAP are this arm re-based (KgParams.link): admission by standing and mentions,
        # the map arm at [graph.retrieval].map_quota (0 = the link's entities only, no passage). The ONE run_kg_arm call,
        # here in this function's own body, so the name is read as hybrid's global at call time (the instruments patch
        # hybrid.run_kg_arm: claimvalue's kg_ew seam, kg_useful's arm overlays, the B1 capture kit's GraphOffBreach). It
        # runs BEFORE the keyword slot: the link because H-NAMES reads what it found, the dark arm with it, since it reads
        # nothing the keyword arm makes; its candidates and its timing still join after the keyword arm's, as today.
        kg_ms = 0.0
        if graph.link or kg_quota > 0:
            t0 = time.perf_counter()
            kg_params = (
                replace(KG_DEFAULT_PARAMS, link=True, quota=graph.map_quota)
                if graph.link
                else replace(KG_DEFAULT_PARAMS, quota=kg_quota)
            )
            # Session 112 lane r3b (DARK): the cross-script bridge rides the seam only when its lever is on; "off" keeps
            # lane r3's call byte for byte (no bridge keyword).
            kg_kw = (
                {"bridge": TranslitBridge(nq, kg_params, qvec_text)}
                if kg_bridge == MODE_TRANSLIT
                else {
                    "bridge": TranslitBridge(nq, replace(kg_params, bridge_english=True), qvec_text)
                }
                if kg_bridge == MODE_TRANSLIT_EN
                else {}
            )
            with grec.step("link") if (graph.link and grec is not None) else nullcontext():
                kg_result = run_kg_arm(conn, [nq], qvec_text, kg_params, **kg_kw)
            kg_ms = (time.perf_counter() - t0) * 1000.0
            if graph.link:
                assert grec is not None
                grec.ms["link_match"] = round(kg_result.timings_ms.get("kg_match", 0.0), 3)
                grec.ms["map_expand"] = round(kg_result.timings_ms.get("kg_expand", 0.0), 3)
                grec.count("linked", len(kg_result.admitted))
                grec.count("map_candidates", len(kg_result.candidates))
        names: list[list[tuple[str, str]]] = []
        if graph.names and kg_result is not None and kw_draw is not None and sv2_names is None:
            assert grec is not None
            with grec.step("names"):
                names = _names_concepts(conn, kg_result, kw_plan, nq, qlang, kw_draw)
            grec.count("name_concepts", len(names))
        t0 = time.perf_counter()
        kw_record = None
        if kw_draw is not None:
            from km.retrieval.keyword_llm import run_keyword_llm_arm

            arms[ARM_FTS], kw_record = run_keyword_llm_arm(
                conn,
                kw_draw,
                qlang,
                kw_plan,
                lambda: fts_arm(conn, cfg, nq, qlang=qlang, **pkw),
                **({"personal": True} if is_personal else {}),
                **({"name_concepts": names} if names else {}),
                **({"name_concepts": sv2_names, "from_link": True} if sv2_names else {}),
            )
        else:
            arms[ARM_FTS] = fts_arm(conn, cfg, nq, qlang=qlang, **pkw)
        timings["fts"] = (time.perf_counter() - t0) * 1000.0
        if kg_result is not None and (kg_quota > 0 or graph.map_quota > 0):
            arms[ARM_KG] = kg_result.candidates
        if kg_result is not None:
            timings["kg"] = kg_ms

        universe = retrievable_universe(conn)
        for arm_name, top_k_key in _DENSE_ARM_TOP_K.items():
            expected = min(int(cfg_value(cfg, top_k_key)), universe[arm_name])
            got = len(arms[arm_name])
            if got != expected:
                raise RetrievalInvariantError(
                    f"{arm_name} arm returned {got} candidates, expected "
                    f"min(top_k, universe) = {expected} "
                    f"(universe={universe[arm_name]}) — check hnsw.ef_search (major #8)"
                )

        t0 = time.perf_counter()
        weights = {
            ARM_DENSE_TEXT: float(cfg_value(cfg, "retrieval.arm_weight_dense_text")),
            ARM_DENSE_VISUAL: float(cfg_value(cfg, "retrieval.arm_weight_dense_visual")),
            ARM_FTS: float(cfg_value(cfg, "retrieval.arm_weight_fts")),
        }
        if ARM_KG in arms:
            weights[ARM_KG] = kg_arm_weight(cfg)
        fused = rrf_fuse(arms, k=int(cfg_value(cfg, "retrieval.rrf_k")), weights=weights)
        timings["fuse"] = (time.perf_counter() - t0) * 1000.0

        # K3 lane L7 H-MAP: the map arm takes the KG slot it supersedes, at [graph.retrieval].map_quota
        rerank_pool = build_rerank_pool(
            fused,
            arms,
            cfg,
            **(
                {"quota_override": map_quota_override(graph)}
                if graph.map_quota > 0 or graph.source == SOURCE_REQUEST
                else {}
            ),
        )
        if grec is not None and graph.map_quota > 0:
            grec.count("map_pool_added", _map_pool_added(rerank_pool, arms))
        texts_by_id = _chunk_texts(conn, [f.chunk_id for f in rerank_pool])
        if header_levers.rerank:
            texts_by_id = with_search_headers(conn, texts_by_id, max_width=header_levers.max_width)
        langs_by_id = _chunk_languages(conn, [f.chunk_id for f in rerank_pool])
        # session 136 lane g3: tier 3 (R-110-12) plans its remainder over the pool's documents too
        if document_first or row4["coverage_line"] or row4["tier3_mode"] != "off":
            pool_docs = _pool_docs(conn, [f.chunk_id for f in rerank_pool])

    # Rerank OUTSIDE the read txn — never hold a DB transaction across a model call.
    t0 = time.perf_counter()
    stage = _rerank_stage(llm, cfg, nq, qlang, rerank_pool, texts_by_id, langs_by_id)
    reranked, tau = stage.reranked, stage.tau
    if header_levers.rerank and stage.rerank_model is not None:
        stage.rerank_model["search_header"] = {
            "version": HEADER_VERSION,
            "max_width": header_levers.max_width,
        }
    timings["rerank"] = (time.perf_counter() - t0) * 1000.0

    # Cutoff (Design §7): keep score >= τ, cap at rerank_keep_top — whichever smaller.
    keep_top = int(cfg_value(cfg, "retrieval.rerank_keep_top"))
    selection: SelectionInfo | None = None
    if not document_first:
        selected = [r for r in reranked if tau is not None and r.rerank_score >= tau][:keep_top]
    elif tau is None or pool_docs is None:
        selected = []  # an empty pool reranked nothing: nothing is eligible
    else:
        # Session 111 lane r4 (DARK): document-first, entity-aware selection under the budget-driven ceiling.
        ceiling = int(row4["selection_max_passages"])
        selected, admission = select_document_first(
            reranked,
            tau=tau,
            ceiling=ceiling,
            doc_of={c: d for c, (d, _t) in pool_docs.items()},
            reservations=kg_reservations(kg_result),
            max_reserved=int(row4["entity_reservations_max"]),
        )
        selection = SelectionInfo(mode=MODE_DOCUMENT_FIRST, ceiling=ceiling, admission=admission)

    return PointPathResult(
        query=query,
        normalized_query=nq,
        query_language=qlang,
        arms=arms,
        fused=fused,
        reranked=reranked,
        selected=selected,
        timings_ms=timings,
        rerank_query=stage.rerank_query,
        rerank_query_language=stage.rerank_query_language,
        rerank_translate_failed=stage.rerank_translate_failed,
        keyword_llm=kw_record,
        kg=kg_result,
        tau=tau,
        rerank_model=stage.rerank_model,
        selection=selection,
        pool_docs=pool_docs,
        graph=grec,
    )


def map_quota_override(graph: GraphArms) -> dict[str, int]:
    """The pool quota the map arm takes (H-MAP; the KG slot, which it supersedes). Under an evaluation's request it is
    always set (0 with no map places): the dark KG arm's production quota is not inherited (EVAL.28)."""
    return {ARM_KG: graph.map_quota}


def _map_pool_added(pool: list[Any], arms: dict[str, list[ArmCandidate]]) -> int:
    """How many pool members ONLY the map arm brought (the rerank load the map arm adds, DESIGN-KG 1.10.5)."""
    mine = {c.chunk_id for c in arms.get(ARM_KG, ())}
    others = {c.chunk_id for a, cs in arms.items() if a != ARM_KG for c in cs}
    return sum(1 for f in pool if f.chunk_id in mine and f.chunk_id not in others)


def _sv2_name_concepts(engine: Any, nq: str, plan: Any) -> list[list[tuple[str, str]]]:
    """SV-2: the link's EXACT name route alone (no fuzzy leg, no description probe, no bridge) in one short read; when it
    admits an entity, that entity's name forms in every enabled keyword language are the keyword concepts. [] = no
    exact, specific hit (the model's draw runs as today)."""
    from km.retrieval.graph_reads import name_concepts
    from km.retrieval.kg_match import ROUTE_ALIAS, match_entities

    params = replace(KG_DEFAULT_PARAMS, link=True, fuzzy=False, route_ann=False)
    with engine.connect() as conn, conn.begin():
        hits = [
            m.entity_id
            for m in match_entities(conn, [nq], None, params)
            if m.admitted and ROUTE_ALIAS in m.routes and m.match >= 1.0
        ]
        return name_concepts(conn, hits, plan.enabled) if hits else []


def _names_concepts(conn: Any, kg: KgArmResult, plan: Any, nq: str, qlang: str, draw: Any) -> list:
    """H-NAMES: the admitted linked entities' name forms in the OTHER enabled keyword languages (the LLMK+x targets of
    this question), one concept each, none that repeats a keyword or a translation already in the draw."""
    from km.retrieval.graph_reads import name_concepts
    from km.retrieval.keyword_llm import translation_targets

    langs = translation_targets(plan.enabled, nq, qlang)
    if not langs:
        return []
    skip = [*draw.keywords, *(t for by in (draw.translations or {}).values() for t in by.values())]
    return name_concepts(conn, [m.entity_id for m in kg.admitted], langs, skip=skip)
