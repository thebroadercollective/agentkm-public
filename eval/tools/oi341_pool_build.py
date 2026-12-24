"""OI-341 §2.4 — the POOL BUILDER: the frozen candidate set the labelling lanes grade.

Per query the pool is the UNION of

===========================  =====  =========================================
source                       depth  why
===========================  =====  =========================================
``dense_text``                 100  the arm under test
``dense_visual``                50  the arm under test
``fts`` AND (today's arm)      100  the arm under test
``fts`` OR-RELAXED (OI-364)    100  ⚠ load-bearing: without it the pool is
                                    blind to exactly what OI-364 proposes and
                                    the A/B would be rigged against arm B
subject seed                     1  guarantees >= 1 anchor per query
random negatives, same doc      10  calibrates graders; detects "everything in
                                    this document looks relevant" drift
random negatives, corpus-wide   10  the same, across documents
===========================  =====  =========================================

**Pool predicate = the stack's own**: ``km.retrieval.hybrid._ELIGIBLE`` imported VERBATIM plus
``NOT c.graphic_dropped`` (belt-and-braces — marker chunks already carry ``retrievable = false``,
but OI-323 / D-IMPL-272 makes the explicit predicate mandatory on every tally). **No ``kind``
filter and no ``extract_eligible`` filter**: the ``dense_visual`` arm returns ``kind = 'visual'``
chunks (the only rows carrying ``embedding_v``) and the D-IMPL-269 figure-recovery chunks are
``retrievable = true, extract_eligible = false`` — filtering either out would discard ungraded
exactly what the arms under test return, and the visual pair would score the text arm only.

**The pooling bias, stated here because every recall number in this leg inherits it.** A pool
built from the arms under test can only contain relevant chunks SOME arm surfaced, so recall
against it is POOLED recall: biased upward, not comparable to a recall number from a different
pool, and unusable for a future arm without re-pooling. The mitigation this tool writes is the
per-arm UNIQUE-CONTRIBUTION table: a high single-source fraction means the pool is thin and the
estimate is fragile.

**Cache busting is asserted, not assumed** (OI-57 has invalidated measurements twice): the LLM
client is wrapped in ``_NoCacheLLM`` and the wrapper type is ASSERTED before any gateway call.

Order presented to the lanes is a seeded shuffle, so neither rank nor arm leaks to a grader.

Usage (read-only on ``km``; requires the RETRIEVAL model set served)::

    PYTHONPATH=$PWD/src python eval/tools/oi341_pool_build.py \\
        --queries eval/reports/session-53/redemo/queries-s53.jsonl \\
        --out-dir eval/silver/retrieval-oi341/pool-smoke --seed 81

Exit codes: 0 ok · 2 assertion failure (marker chunk in the pool / no-cache wrapper missing) ·
3 DB or model plane unavailable.

**OI-502 / PREREG-oi341x source slots (session 111 lane PK; PK PLAN rev 3 row 1 item 6 + row 3;
RD REDESIGN-PLAN section E asks 1-3).** Every slot is OFF unless its flag is given, so a default
run is unchanged (same sources, same manifest keys):

===============  =====  ==================================================================
slot             depth  what
===============  =====  ==================================================================
``s_lang``           5  per-LANGUAGE dense top-k on the query's text embedding, restricted to
                        ``chunks.language = L`` for every L in :data:`S_LANG_LANGUAGES`, under
                        pgvector's ``hnsw.iterative_scan = strict_order`` scoped to those
                        statements only; each list must reach ``min(depth, eligible chunks of
                        L)`` or the build refuses. Equalises pool depth across languages (F6).
``s_rr``            10  the RERANKED top-10 of the POINT PATH itself (``run_point_path`` — the
                        production rerank, whatever query mode / template / pool mode the
                        deployed code runs), so the after-rerank reading has a labelled pool.
``s_rr_kw``         10  PILOT ONLY — the known-worse translate-and-REPLACE rerank (R-110-1
                        non-compliant; PK row 4 (d)(ii)): the question translated into the
                        pair's answering-document language, the point path's own rerank pool
                        re-scored against that translation alone.
``s_tr``         5/leg  the redesign's KEYWORD legs on translated questions ONLY (R-110-2; RD
                        ask 3 — no dense-on-translation arm is built). Supplied as a file
                        ``{qid, language, chunk_ids}`` by the arm that produces them (lane r2);
                        a leg in the question's own language or outside the first-class set
                        refuses.
``s_kg``             5  the KG arm's top-k (RD ask 1), supplied as ``{qid, chunk_ids}`` by the
                        arm (lane r3) — a pool blind to an arm biases every reading of it.
===============  =====  ==================================================================

Supplied ids (``s_tr`` / ``s_kg``) are validated against the pool predicate at freeze; an
ineligible id REFUSES (a candidate file from another substrate). The model-plane slots
(``s_rr``, ``s_rr_kw``) run in a phase BEFORE the frozen read, fanned out to
``resolve_fanout_width`` over the aliases they touch (OI-390; the retrieval-phase dispatcher is
observe-only), with k and the peak in-flight concurrency printed and written to the manifest.
``--grading-units need-groups.json`` also writes ``grading-units.jsonl``: one union pool per
paired-seed NEED unit (graded once against the need, PK row 2).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import bindparam, create_engine, text

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oi341x_draw as _x  # noqa: E402  (ONE pinned keyword-language list — Fable r1 finding 4)
from oi341_fts_ab import arm_b_sql, relax_tsquery  # noqa: E402

#: Pool sources, in the order the manifest reports them.
#:
#: ``fused_a`` / ``fused_b`` (review M7 (iii)) are TWO fused sources, not one: PREREG rule 6 scores
#: the OI-364 A/B on **fused-before-rerank** recall@10 with arm B substituted into the arms dict, so
#: a pool carrying only fused-A's top-10 would be blind to fused-B's top-10 and would bias the
#: verdict against arm B by construction.
ARMS = (
    "dense_text",
    "dense_visual",
    "fts_and",
    "fts_or_relaxed",
    "fused_a",
    "fused_b",
    "subject_seed",
    "negatives_same_doc",
    "negatives_corpus",
)

#: The sources a depth TRUNCATES. ``subject_seed`` (always 1) and the two negative sources
#: (``--negatives-*``) are sized elsewhere and are deliberately absent (re-review NEW-5).
TRUNCATED_SOURCES = (
    "dense_text",
    "dense_visual",
    "fts_and",
    "fts_or_relaxed",
    "fused_a",
    "fused_b",
)

#: Controller ruling (session 81): per-arm depth 10 + two fused top-10s + 5 + 5 negatives.
#: ⚠ Depth is a TRUNCATION, not a `LIMIT`: each arm is retrieved at the stack's own top_k under
#: the run's `ef_search` and the first N rows are kept. Retrieving at `LIMIT 10` under HNSW
#: post-filtering is NOT the same list (review M7 (i)).
DEFAULT_DEPTH = 10
DEFAULT_NEGATIVES_SAME_DOC = 5
DEFAULT_NEGATIVES_CORPUS = 5

#: The pooling-bias statement that ACCOMPANIES the depth ruling, verbatim from the r1 review and
#: pasted into ``PREREG-oi341.md`` §2. It is written into every pool manifest so no reading of
#: this pack can be quoted without it.
POOLING_BIAS_STATEMENT = (
    "The pool is the union of each arm's top-10, the two fused top-10s (arm A and arm B), the "
    "subject seed and 5 random negatives. Pooled recall@10 is therefore measured against a "
    'denominator that is, by construction, "relevant chunks some arm or fusion ranked in its '
    'first 10" — a relevant chunk at any arm rank 11-100 is invisible and can never count as a '
    "miss. Compared with the 100/50/100 pool, this biases every recall number further UPWARD, "
    "collapses the unique-contribution table into a statement about top-10s only (it can no "
    "longer show pool thinness), makes recall@10 close to an arm-vs-arm agreement statistic "
    "rather than a coverage estimate, and leaves 5 negatives per query as the only calibration "
    "of grader drift. It is a re-pre-registration of the pool depth (plan §2.4, §10 fallback), "
    "recorded before any shard is cut; no number from this pool is comparable to one from a "
    "deeper pool, and no future arm can be scored on it without re-pooling."
)


#: OI-502 source slots (all OFF by default; see the module docstring).
EXTRA_SOURCES = ("s_lang", "s_rr", "s_rr_kw", "s_tr", "s_kg")
S_LANG_DEPTH = 5
S_RR_DEPTH = 10
S_TR_DEPTH = 5
S_KG_DEPTH = 5
#: Keyword languages (R-110-4) + the de control + ``und`` — DERIVED from ``oi341x_draw``'s ONE
#: pinned list (never re-spelled; pinned by test).
S_LANG_LANGUAGES = (*_x.PINNED_KEYWORD_LANGUAGES, *_x.CONTROL_LANGUAGES, "und")
#: The model aliases the plane slots touch: the point path's rerank (and its lever-B / query-mode
#: translation on km-generate), the known-worse arm's translation + rerank.
PLANE_ALIASES = ("km-rerank", "km-generate")
_LANG_NAME = {"en": "English", "ru": "Russian", "zh": "Chinese", "es": "Spanish", "de": "German"}


def _rng(seed: int, *parts: str) -> random.Random:
    return random.Random("|".join([str(seed), *parts]))


def _engine(dsn: str):
    url = dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    return create_engine(url, pool_pre_ping=True, future=True)


def pool_predicate() -> str:
    """``hybrid._ELIGIBLE`` imported verbatim + the mandatory marker predicate."""
    from km.retrieval.hybrid import _ELIGIBLE

    return f"{_ELIGIBLE} AND NOT c.graphic_dropped"


def _marker_guard(sql: str) -> str:
    """Add ``NOT c.graphic_dropped`` to an imported FTS statement's own predicate."""
    marked = sql.replace(" AND c.tsv @@ q", " AND NOT c.graphic_dropped AND c.tsv @@ q")
    if marked == sql:
        raise AssertionError(
            "could not attach the marker predicate to the imported FTS statement — "
            "km.retrieval.hybrid.build_fts_sql has changed shape"
        )
    return marked


def no_cache_llm():
    """The gateway client, wrapped and ASSERTED (OI-57)."""
    from km.common.llm import LLMClient
    from km.evalx.adapters_live_claims import _NoCacheLLM

    llm = _NoCacheLLM(LLMClient())
    if type(llm).__name__ != "_NoCacheLLM":  # pragma: no cover - defensive
        raise AssertionError("pool build refuses to call the gateway without cache busting")
    return llm


# ---------------------------------------------------------------------------
# arms
# ---------------------------------------------------------------------------


def dense_arm(conn, column: str, query_vec: list[float], top_k: int) -> list[str]:
    """``hybrid._dense_arm``'s statement with the pool predicate. No vector is selected."""
    from km.ingest.embed import vector_literal

    rows = conn.execute(
        text(
            "SELECT c.chunk_id"
            "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
            f" WHERE {pool_predicate()} AND c.{column} IS NOT NULL"
            f" ORDER BY c.{column} <=> CAST(:qvec AS vector)"
            " LIMIT :k"
        ),
        {"qvec": vector_literal(query_vec), "k": top_k},
    ).all()
    return [str(r.chunk_id) for r in rows]


def fts_arms(conn, query: str, k: int) -> tuple[list[str], list[str], dict[str, int]]:
    """(arm A ids, arm B ids, negations stripped PER LEG) — both statements imported/mirrored.

    ⚠ Per leg, never summed (review m4): the EN and RU legs both strip the same negated term, so
    a sum reports one negated term as 2 — and that count is the per-query attribution of arm B's
    precision cost.
    """
    from km.retrieval.hybrid import build_fts_sql, query_carries_han

    rows_a = conn.execute(text(_marker_guard(build_fts_sql(query))), {"q": query, "k": k}).all()
    forms = conn.execute(
        text(
            "SELECT websearch_to_tsquery('english', :q)::text AS en,"
            "       websearch_to_tsquery('russian', :q)::text AS ru"
        ),
        {"q": query},
    ).one()
    tq_en, n_en = relax_tsquery(forms.en)
    tq_ru, n_ru = relax_tsquery(forms.ru)
    params: dict[str, Any] = {"q": query, "k": k, "tq_en": tq_en, "tq_ru": tq_ru}
    stripped = {"english": n_en, "russian": n_ru}
    if query_carries_han(query):
        han = conn.execute(
            text("SELECT websearch_to_tsquery('simple', km.han_bigrams(:q))::text AS z"),
            {"q": query},
        ).one()
        params["tq_zh"], stripped["simple"] = relax_tsquery(han.z)
    rows_b = conn.execute(text(_marker_guard(arm_b_sql(query))), params).all()
    return [str(r.chunk_id) for r in rows_a], [str(r.chunk_id) for r in rows_b], stripped


def eligible_chunk_ids(conn, limit: int = 200_000) -> list[str]:
    """Every pool-eligible chunk id, ordered — the corpus-wide negative universe.

    Bounded and index-friendly: one column, no vector, an explicit LIMIT, and the seeded
    sampling happens in Python so DB row order never reaches the sample.
    """
    rows = conn.execute(
        text(
            "SELECT c.chunk_id FROM km.chunks c JOIN km.documents d USING (doc_id)"
            f" WHERE {pool_predicate()} ORDER BY c.chunk_id LIMIT :lim"
        ),
        {"lim": limit},
    ).all()
    return [str(r.chunk_id) for r in rows]


def doc_chunk_ids(conn, doc_id: str) -> list[str]:
    rows = conn.execute(
        text(
            "SELECT c.chunk_id FROM km.chunks c JOIN km.documents d USING (doc_id)"
            f" WHERE c.doc_id = CAST(:doc AS uuid) AND {pool_predicate()}"
            " ORDER BY c.seq, c.chunk_id"
        ),
        {"doc": doc_id},
    ).all()
    return [str(r.chunk_id) for r in rows]


def chunk_records(conn, chunk_ids: list[str], batch: int = 100) -> dict[str, dict[str, Any]]:
    """The chunk facts a grader sees — never the arm, never the rank, never the DB."""
    out: dict[str, dict[str, Any]] = {}
    stmt = text(
        "SELECT c.chunk_id, c.doc_id, c.seq, c.kind, c.language, c.section_path,"
        "       c.char_start, c.char_end, c.text, c.graphic_dropped,"
        "       d.sha256, d.filename, d.language AS doc_language"
        "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
        " WHERE c.chunk_id IN :ids"
    ).bindparams(bindparam("ids", expanding=True))
    for i in range(0, len(chunk_ids), batch):
        for r in conn.execute(stmt, {"ids": chunk_ids[i : i + batch]}).mappings():
            row = dict(r)
            row["chunk_id"] = str(row["chunk_id"])
            row["doc_id"] = str(row["doc_id"])
            out[row["chunk_id"]] = row
    return out


# ---------------------------------------------------------------------------
# pooling (pure)
# ---------------------------------------------------------------------------


def merge_pool(
    contributions: dict[str, list[str]],
    *,
    seed: int,
    qid: str,
    source_order: tuple[str, ...] = ARMS,
) -> tuple[list[str], dict[str, list[str]], dict[str, int]]:
    """Dedupe by ``chunk_id``; return (shuffled order, per-chunk sources, unique counts).

    ``unique`` counts the chunks a source contributed that NO other source did — the fragility
    statistic the pooling-bias mitigation rests on. ``source_order`` (OI-502) = ``ARMS`` plus the
    enabled slots; the default keeps a pre-OI-502 pool byte-identical.
    """
    sources: dict[str, list[str]] = defaultdict(list)
    for arm in source_order:
        for cid in contributions.get(arm, []):
            if arm not in sources[cid]:
                sources[cid].append(arm)
    unique: dict[str, int] = dict.fromkeys(source_order, 0)
    for arms in sources.values():
        if len(arms) == 1:
            unique[arms[0]] += 1
    order = sorted(sources)
    _rng(seed, "pool", qid).shuffle(order)
    return order, dict(sources), unique


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def index_seeds(seeds: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Index the draw's seeds under BOTH join keys (review M2).

    The draw mints ``qid``; question authoring copies it; a query may also name its seed by
    ``seed_chunk_id``. Indexing both means ONE identity scheme with a fallback, never a silent
    miss: before the fix ``seeds_by_qid[rec["qid"]]`` matched nothing at all (the seeds file had
    no ``qid``), so a frozen pool would have carried NO subject seed and NO same-document
    negative for any query, voiding plan §2.4's "≥ 1 anchor per query by construction".
    """
    index: dict[str, dict[str, Any]] = {}
    for rec in seeds:
        if rec.get("qid"):
            index[str(rec["qid"])] = rec
        if rec.get("chunk_id"):
            index.setdefault(str(rec["chunk_id"]), rec)
    return index


def resolve_seed(
    item: Mapping[str, Any], seeds: Mapping[str, dict[str, Any]]
) -> dict[str, Any] | None:
    """The authored query's subject seed, by ``qid`` then by ``seed_chunk_id``."""
    if not seeds:
        return None
    for key in (item.get("qid"), item.get("seed_chunk_id")):
        if key and str(key) in seeds:
            return seeds[str(key)]
    return None


def substrate_fingerprint(engine) -> dict[str, Any]:
    """Plan §11.3: assert the document/region state at freeze AND at run; a diff voids the run."""
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '60s'"))
        row = conn.execute(
            text(
                "SELECT (SELECT max(id) FROM km.audit_log) AS max_audit_id,"
                "       (SELECT count(*) FROM km.documents) AS documents,"
                "       (SELECT count(*) FROM km.doc_regions) AS doc_regions,"
                "       (SELECT count(*) FROM km.chunks c JOIN km.documents d USING (doc_id)"
                f"        WHERE {pool_predicate()}) AS eligible_chunks"
            )
        ).one()
        conn.rollback()
    return {
        "max_audit_id": int(row.max_audit_id or 0),
        "documents": int(row.documents),
        "doc_regions": int(row.doc_regions),
        "eligible_chunks": int(row.eligible_chunks),
    }


def serve_pin(cfg: dict) -> dict[str, Any]:
    """Which serve and which config SOURCE this pool was built against (review m2)."""
    from km.common.config import embed_text_model, embed_visual_model, system_phase

    return {
        "system_phase": system_phase(cfg),
        "embed_text_model": embed_text_model(cfg),
        "embed_visual_model": embed_visual_model(cfg),
        "config_source": (
            "load_config().toml — km.toml as read by the eval adapter. ⚠ NOT "
            "effective_config: km.config overlays retrieval.* for /ask, so a pool built here "
            "and an /ask answer can in principle read different top_k values."
        ),
    }


# ---------------------------------------------------------------------------
# OI-502 source slots
# ---------------------------------------------------------------------------


def eligible_by_language(conn, languages: tuple[str, ...]) -> dict[str, int]:
    """Pool-eligible chunks WITH a text embedding, per ``chunks.language`` (bounded: one count
    per language, no vector selected)."""
    out: dict[str, int] = {}
    for lang in languages:
        out[lang] = int(
            conn.execute(
                text(
                    "SELECT count(*) FROM km.chunks c JOIN km.documents d USING (doc_id)"
                    f" WHERE {pool_predicate()} AND c.embedding IS NOT NULL"
                    " AND c.language = :lang"
                ),
                {"lang": lang},
            ).scalar_one()
        )
    return out


def s_lang_arm(conn, query_vec: list[float], language: str, depth: int) -> list[str]:
    """Dense top-``depth`` restricted to one chunk language, exhaustive under the filter.

    HNSW post-filters, so a filtered top-5 can come back short; pgvector's iterative scan
    (``strict_order``) keeps scanning until the LIMIT is met. It is forced with ``set_config(...,
    is_local => true)`` around THIS statement and RESTORED to the value read before it — the
    session value ``set_retrieval_session`` applied from ``retrieval.hnsw_iterative_scan``
    (``strict_order`` in production, OI-16) — so the arms under test keep the stack's own
    setting. (A first version reset to a literal ``off`` and would have switched the arms of
    every LATER query off production's setting; caught by the integration test.)
    """
    from km.ingest.embed import vector_literal

    before = conn.execute(
        text("SELECT coalesce(current_setting('hnsw.iterative_scan', true), 'off')")
    ).scalar_one()
    conn.execute(text("SELECT set_config('hnsw.iterative_scan', 'strict_order', true)"))
    try:
        rows = conn.execute(
            text(
                "SELECT c.chunk_id"
                "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
                f" WHERE {pool_predicate()} AND c.embedding IS NOT NULL AND c.language = :lang"
                " ORDER BY c.embedding <=> CAST(:qvec AS vector)"
                " LIMIT :k"
            ),
            {"qvec": vector_literal(query_vec), "k": depth, "lang": language},
        ).all()
    finally:
        conn.execute(
            text("SELECT set_config('hnsw.iterative_scan', :v, true)"), {"v": before or "off"}
        )
    return [str(r.chunk_id) for r in rows]


def rr_kw_target(pair: str | None, query_language: str | None) -> str | None:
    """The known-worse arm's ONE translation language: the pair's answering-document language
    when it differs from the question's (en-zh -> zh, zh-en -> en); ``None`` = no arm (a
    same-language pair has no cross-language prediction to test)."""
    if not pair or "-" not in pair:
        return None
    doc_lang = pair.split("-", 1)[1]
    return doc_lang if doc_lang != query_language and doc_lang in _LANG_NAME else None


def translate_query(llm, cfg: dict, nq: str, target: str) -> str:
    """ONE translation for the known-worse arm (lever B's measured prompt shape, target named).

    Thinking stated false (OI-407), cache busted (the wrapper + the explicit buster, OI-57).
    Raises on an empty reply — the known-worse arm is a measurement, not a fail-open path.
    """
    from km.common.config import generate_model
    from km.common.llm import thinking_kwargs

    out = llm.generate(
        [
            {
                "role": "user",
                "content": (
                    f"Translate the following search query into {_LANG_NAME[target]}. "
                    "Reply with the translation ONLY — no quotes, no explanation, "
                    "no alternatives.\n\n" + nq
                ),
            }
        ],
        model=generate_model(cfg),
        max_tokens=192,
        temperature=0.0,
        extra_body={"cache": {"no-cache": True}, **thinking_kwargs(False)},
    )
    translated = (out or "").strip()
    if not translated:
        raise ValueError("empty translation")
    return translated


class _InFlight:
    """Thread-safe in-flight counter: the peak is the driver's OBSERVED concurrency (OI-390)."""

    def __init__(self) -> None:
        import threading

        self._lock = threading.Lock()
        self.now = 0
        self.peak = 0

    def __enter__(self) -> _InFlight:
        with self._lock:
            self.now += 1
            self.peak = max(self.peak, self.now)
        return self

    def __exit__(self, *exc: object) -> None:
        with self._lock:
            self.now -= 1


def plane_phase(  # noqa: PLR0913 - the slot switches are named
    engine,
    llm,
    cfg: dict,
    queries: list[dict[str, Any]],
    *,
    width: int,
    s_rr: bool,
    s_rr_kw: bool,
    point_path=None,
    chunk_texts=None,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """The model-plane slots, fanned out over ``width`` threads BEFORE the frozen read.

    Per query: ``s_rr`` = the point path's ``reranked[:S_RR_DEPTH]``; ``s_rr_kw`` = the same
    point path's rerank pool (``fused[:fused_top_k]``) re-scored against the question translated
    into :func:`rr_kw_target`, top ``S_RR_DEPTH``. ``point_path`` / ``chunk_texts`` are seams for
    the executed dry run (defaults: ``hybrid.run_point_path`` / ``hybrid._chunk_texts``).
    """
    from concurrent.futures import ThreadPoolExecutor

    from km.common.config import cfg_value
    from km.retrieval import hybrid
    from km.retrieval.qlang import detect_query_language, normalize_query

    point_path = point_path or hybrid.run_point_path
    fused_top_k = int(cfg_value(cfg, "retrieval.fused_top_k"))
    gauge = _InFlight()

    def _texts(ids: list[Any]) -> dict[Any, str]:
        if chunk_texts is not None:
            return chunk_texts(ids)
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '60s'"))
            got = hybrid._chunk_texts(conn, ids)
            conn.rollback()
        return got

    def _one(item: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        qid = str(item["qid"])
        query = str(item["query"])
        out: dict[str, Any] = {}
        with gauge:
            result = point_path(engine, cfg, llm, query)
        if s_rr:
            out["s_rr"] = [str(r.chunk_id) for r in result.reranked[:S_RR_DEPTH]]
            out["s_rr_query_language"] = result.query_language
            out["s_rr_rerank_query_language"] = result.rerank_query_language
        if s_rr_kw:
            qlang = detect_query_language(query)
            target = rr_kw_target(item.get("pair"), item.get("language") or qlang)
            out["s_rr_kw_target"] = target
            if target is None:
                out["s_rr_kw"] = []
            else:
                pool = result.fused[:fused_top_k]
                texts = _texts([f.chunk_id for f in pool])
                with gauge:
                    translated = translate_query(llm, cfg, normalize_query(query), target)
                with gauge:
                    scores = llm.rerank(translated, [texts[f.chunk_id] for f in pool])
                ranked = sorted(
                    zip(pool, scores, strict=True),
                    key=lambda fs: (-float(fs[1]), fs[0].chunk_id.hex),
                )
                out["s_rr_kw"] = [str(f.chunk_id) for f, _ in ranked[:S_RR_DEPTH]]
        return qid, out

    with ThreadPoolExecutor(max_workers=width) as pool_ex:
        results = dict(pool_ex.map(_one, queries))
    return results, {"fanout_k": width, "peak_in_flight": gauge.peak, "queries": len(queries)}


def load_supplied(
    path: Path, *, slot: str, depth: int, keyword_languages: tuple[str, ...] | None = None
) -> dict[str, dict[str, list[str]]]:
    """``qid -> {leg: [chunk ids][:depth]}`` from a supplied ``s_tr`` / ``s_kg`` file.

    ``s_tr`` rows carry ``language`` (one leg each); ``s_kg`` rows are one leg (``kg``).
    """
    out: dict[str, dict[str, list[str]]] = defaultdict(dict)
    for line in path.read_text(encoding="utf-8").split("\n"):
        if not line.strip():
            continue
        row = json.loads(line)
        leg = "kg"
        if slot == "s_tr":
            leg = str(row["language"])
            if keyword_languages is not None and leg not in keyword_languages:
                raise ValueError(f"s_tr leg {leg!r} outside the keyword languages")
        if leg in out[str(row["qid"])]:
            raise ValueError(f"{slot}: {row['qid']} carries leg {leg!r} twice")
        out[str(row["qid"])][leg] = [str(c) for c in row["chunk_ids"]][:depth]
    return dict(out)


def check_supplied_eligible(
    supplied: dict[str, dict[str, list[str]]], universe: set[str]
) -> list[str]:
    """Supplied ids outside the pool-eligible universe (the caller refuses on any)."""
    return sorted(
        {c for legs in supplied.values() for ids in legs.values() for c in ids} - universe
    )


def need_query_text(need: dict[str, Any] | None, members: list[dict[str, Any]]) -> str:
    """The ``query`` a pass-1 lane sees for a NEED unit (rubric-pass1-oi341x "need units"):
    the English need (gloss + property asked) and every question of the unit, tagged by
    language. It rides the existing ``query`` field, so the shard tool is unchanged."""
    head = ""
    if need:
        head = f"NEED: {need.get('subject_gloss', '')} — {need.get('property_asked', '')} | "
    questions = " | ".join(f"[{m.get('language')}] {m.get('query')}" for m in members)
    return f"{head}QUESTIONS: {questions}"


def grading_units(
    pools: list[dict[str, Any]],
    need_groups: dict[str, list[str]],
    *,
    seed: int,
    needs: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """One UNION pool per need unit (paired seeds are graded ONCE against the need)."""
    by_qid = {p["qid"]: p for p in pools}
    units: list[dict[str, Any]] = []
    for need_id in sorted(need_groups):
        members = [by_qid[q] for q in need_groups[need_id] if q in by_qid]
        if not members:
            continue
        seen: dict[str, dict[str, Any]] = {}
        for m in members:
            for cand in m["candidates"]:
                prev = seen.get(cand["chunk_id"])
                if prev is None:
                    seen[cand["chunk_id"]] = {**cand, "sources": list(cand["sources"])}
                else:
                    prev["sources"] = sorted(set(prev["sources"]) | set(cand["sources"]))
        order = sorted(seen)
        _rng(seed, "unit", need_id).shuffle(order)
        units.append(
            {
                "qid": need_id,
                "need_id": need_id,
                "member_qids": [m["qid"] for m in members],
                "member_queries": {m["qid"]: m["query"] for m in members},
                "query": need_query_text((needs or {}).get(need_id), members),
                "pair": members[0]["pair"],
                "language": members[0]["language"],
                "pool_size": len(order),
                "candidates": [seen[c] for c in order],
            }
        )
    return units


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def fused_top(
    cfg: dict,
    *,
    dense_text: list[str],
    dense_visual: list[str],
    fts: list[str],
    depth: int,
) -> list[str]:
    """``rrf_fuse`` (imported, deterministic) over the FULL-depth arms, truncated to ``depth``.

    The run's own ``rrf_k`` and ``arm_weight_*`` are used, so this is the fused-before-rerank
    ranking PREREG rule 6 defines — not an approximation of it.
    """
    from km.common.config import cfg_value
    from km.retrieval.fuse import rrf_fuse
    from km.retrieval.types import ARM_DENSE_TEXT, ARM_DENSE_VISUAL, ARM_FTS, ArmCandidate

    def _arm(ids: list[str]) -> list[ArmCandidate]:
        return [
            ArmCandidate(chunk_id=UUID(cid), score=0.0, rank=i + 1) for i, cid in enumerate(ids)
        ]

    fused = rrf_fuse(
        {
            ARM_DENSE_TEXT: _arm(dense_text),
            ARM_DENSE_VISUAL: _arm(dense_visual),
            ARM_FTS: _arm(fts),
        },
        k=int(cfg_value(cfg, "retrieval.rrf_k")),
        weights={
            ARM_DENSE_TEXT: float(cfg_value(cfg, "retrieval.arm_weight_dense_text")),
            ARM_DENSE_VISUAL: float(cfg_value(cfg, "retrieval.arm_weight_dense_visual")),
            ARM_FTS: float(cfg_value(cfg, "retrieval.arm_weight_fts")),
        },
    )
    return [str(f.chunk_id) for f in fused[:depth]]


def build(  # noqa: PLR0913 - the depths ARE the pool rule and are named explicitly
    engine,
    llm,
    queries: list[dict[str, Any]],
    *,
    seed: int,
    cfg: dict,
    seeds_by_qid: dict[str, dict[str, Any]],
    depths: dict[str, int] | None = None,
    n_same_doc: int = DEFAULT_NEGATIVES_SAME_DOC,
    n_corpus: int = DEFAULT_NEGATIVES_CORPUS,
    sha_to_manifest: dict[str, dict[str, Any]] | None = None,
    s_lang: bool = False,
    plane: dict[str, dict[str, Any]] | None = None,
    supplied: dict[str, dict[str, dict[str, list[str]]]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The frozen read. OI-502: ``s_lang`` runs the per-language slot inside the snapshot;
    ``plane`` carries the model-plane slots' per-query lists (:func:`plane_phase`, taken
    before this read); ``supplied`` carries ``{"s_tr": …, "s_kg": …}`` (:func:`load_supplied`).
    All absent = the pre-OI-502 pool, byte for byte."""
    from km.common.config import cfg_value, embed_visual_model
    from km.ingest.embed import visual_dim
    from km.retrieval.hybrid import retrievable_universe, set_retrieval_session
    from km.retrieval.qlang import normalize_query

    # NEW-5: only the SIX truncated sources have a depth; the pool manifest is the pack
    # identity's statement of the pool rule, so it must not claim `subject_seed: 10`.
    depths = {**dict.fromkeys(TRUNCATED_SOURCES, DEFAULT_DEPTH), **(depths or {})}
    dense_text_k = int(cfg_value(cfg, "retrieval.dense_top_k_text"))
    dense_visual_k = int(cfg_value(cfg, "retrieval.dense_top_k_visual"))
    fts_k = int(cfg_value(cfg, "retrieval.fts_top_k"))
    sha_to_manifest = sha_to_manifest or {}

    supplied = supplied or {}
    enabled = [
        slot
        for slot, on in (
            ("s_lang", s_lang),
            ("s_rr", bool(plane) and any("s_rr" in v for v in plane.values())),
            ("s_rr_kw", bool(plane) and any("s_rr_kw" in v for v in plane.values())),
            ("s_tr", "s_tr" in supplied),
            ("s_kg", "s_kg" in supplied),
        )
        if on
    ]
    source_order = (*ARMS, *enabled)
    pools: list[dict[str, Any]] = []
    totals: dict[str, int] = dict.fromkeys(source_order, 0)
    unique_totals: dict[str, int] = dict.fromkeys(source_order, 0)
    truncation: dict[str, int] = dict.fromkeys(ARMS, 0)
    s_lang_short: list[str] = []
    ineligible_supplied: list[str] = []
    marker_rows = 0
    unmapped = 0
    invariant_violations: list[str] = []
    seeds_missing: list[str] = []
    with engine.connect() as conn:
        # ONE READ ONLY transaction for the whole build: this IS the freeze, so a single
        # snapshot across every arm and every query is the point (review n2), not an oversight.
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '120s'"))
        conn.execute(text("SET LOCAL work_mem = '32MB'"))
        set_retrieval_session(conn, cfg)
        universe = eligible_chunk_ids(conn)
        arm_universe = retrievable_universe(conn)
        lang_eligible = eligible_by_language(conn, S_LANG_LANGUAGES) if s_lang else {}
        if supplied:
            universe_set = set(universe)
            for legs in supplied.values():
                ineligible_supplied += check_supplied_eligible(legs, universe_set)
        for item in queries:
            qid = str(item["qid"])
            query = str(item["query"])
            nq = normalize_query(query)
            # ONE dual embed per query, through the cache-busted client.
            qvec_text = llm.embed_texts([nq])[0]
            qvec_visual = llm.embed_texts(
                [nq], model=embed_visual_model(cfg), dimensions=visual_dim(cfg)
            )[0]
            # Retrieve at the STACK's own top_k (under the run's ef_search) …
            full_dense_text = dense_arm(conn, "embedding", qvec_text, dense_text_k)
            full_dense_visual = dense_arm(conn, "embedding_v", qvec_visual, dense_visual_k)
            arm_a, arm_b, stripped = fts_arms(conn, nq, fts_k)
            # … and assert the major-#8 candidate-count invariant before truncating: a silent
            # HNSW shortfall would thin the pool and nothing downstream could see it (review m3).
            for name, got, top_k in (
                ("dense_text", len(full_dense_text), dense_text_k),
                ("dense_visual", len(full_dense_visual), dense_visual_k),
            ):
                expected = min(top_k, arm_universe[name])
                if got != expected:
                    invariant_violations.append(
                        f"{qid}: {name} returned {got}, expected min(top_k, universe) = {expected}"
                    )
            full = {
                "dense_text": full_dense_text,
                "dense_visual": full_dense_visual,
                "fts_and": arm_a,
                "fts_or_relaxed": arm_b,
            }
            contributions: dict[str, list[str]] = {}
            for name, ids in full.items():
                contributions[name] = ids[: depths[name]]
                if len(ids) > depths[name]:
                    truncation[name] += 1
            # TWO fused sources (M7 (iii)): arm A and arm B substituted into the arms dict.
            contributions["fused_a"] = fused_top(
                cfg,
                dense_text=full_dense_text,
                dense_visual=full_dense_visual,
                fts=arm_a,
                depth=depths["fused_a"],
            )
            contributions["fused_b"] = fused_top(
                cfg,
                dense_text=full_dense_text,
                dense_visual=full_dense_visual,
                fts=arm_b,
                depth=depths["fused_b"],
            )
            subject = resolve_seed(item, seeds_by_qid)
            if subject is None and seeds_by_qid:
                seeds_missing.append(qid)
            contributions["subject_seed"] = [subject["chunk_id"]] if subject else []
            if subject:
                same_doc = [
                    c for c in doc_chunk_ids(conn, subject["doc_id"]) if c != subject["chunk_id"]
                ]
                _rng(seed, "neg-doc", qid).shuffle(same_doc)
                contributions["negatives_same_doc"] = same_doc[:n_same_doc]
            else:
                contributions["negatives_same_doc"] = []
            corpus_pool = list(universe)
            _rng(seed, "neg-corpus", qid).shuffle(corpus_pool)
            contributions["negatives_corpus"] = corpus_pool[:n_corpus]
            # OI-502 slots (each only when enabled).
            if s_lang:
                s_lang_ids: list[str] = []
                for lang in S_LANG_LANGUAGES:
                    got = s_lang_arm(conn, qvec_text, lang, S_LANG_DEPTH)
                    need = min(S_LANG_DEPTH, lang_eligible.get(lang, 0))
                    if len(got) != need:
                        s_lang_short.append(
                            f"{qid}: s_lang[{lang}] returned {len(got)}, need {need}"
                        )
                    s_lang_ids += got
                contributions["s_lang"] = s_lang_ids
            for slot in ("s_rr", "s_rr_kw"):
                if slot in enabled:
                    contributions[slot] = list((plane or {}).get(qid, {}).get(slot, []))
            for slot in ("s_tr", "s_kg"):
                if slot in enabled:
                    legs = supplied[slot].get(qid, {})
                    contributions[slot] = [c for leg in sorted(legs) for c in legs[leg]]

            order, sources, unique = merge_pool(
                contributions, seed=seed, qid=qid, source_order=source_order
            )
            records = chunk_records(conn, order)
            marker_rows += sum(1 for cid in order if records.get(cid, {}).get("graphic_dropped"))
            for arm in source_order:
                totals[arm] += len(contributions[arm])
                unique_totals[arm] += unique[arm]
            candidates = []
            for cid in order:
                record = records.get(cid)
                if record is None:
                    continue
                # m1: the manifest join happens HERE, so a shard carries the real `doc` and
                # `source_type` a lane (and the fold) needs. A candidate with no manifest row is
                # FLAGGED now rather than graded and then dropped at fold as no_manifest_row.
                entry = sha_to_manifest.get(str(record.get("sha256") or ""))
                if entry is None:
                    unmapped += 1
                candidates.append(
                    {
                        **record,
                        "doc": entry.get("path") if entry else None,
                        "source_type": entry.get("source_type") if entry else None,
                        "no_manifest_row": entry is None,
                        # sources are recorded for the MANIFEST and the A/B, and are stripped
                        # before a shard is handed to a labelling lane.
                        "sources": sources[cid],
                    }
                )
            pools.append(
                {
                    "qid": qid,
                    "query": query,
                    "language": item.get("language"),
                    "pair": item.get("pair"),
                    "intent": item.get("intent"),
                    "n_negations_stripped_by_leg": stripped,
                    "n_negations_stripped": max(stripped.values(), default=0),
                    "subject_seed_pooled": len(contributions["subject_seed"]),
                    "pool_size": len(candidates),
                    "candidates": candidates,
                    **(
                        {
                            "need_id": item.get("need_id"),
                            "plane_meta": {
                                k: v
                                for k, v in (plane or {}).get(qid, {}).items()
                                if k not in ("s_rr", "s_rr_kw")
                            },
                        }
                        if enabled
                        else {}
                    ),
                }
            )
        conn.rollback()
    summary = {
        "queries": len(pools),
        "pool_sizes": {
            "min": min((p["pool_size"] for p in pools), default=0),
            "max": max((p["pool_size"] for p in pools), default=0),
            "mean": (sum(p["pool_size"] for p in pools) / len(pools)) if pools else 0.0,
        },
        "arm_candidates_total": totals,
        "arm_unique_contributions": unique_totals,
        "arm_truncated_queries": truncation,
        "marker_rows_in_pool": marker_rows,
        "candidates_without_manifest_row": unmapped,
        "candidate_count_invariant_violations": invariant_violations,
        "queries_without_a_subject_seed": seeds_missing,
        "pool_depths": depths,
        "config_pin": {
            "dense_top_k_text": dense_text_k,
            "dense_top_k_visual": dense_visual_k,
            "fts_top_k": fts_k,
            "rrf_k": int(cfg_value(cfg, "retrieval.rrf_k")),
            "arm_weight_dense_text": float(cfg_value(cfg, "retrieval.arm_weight_dense_text")),
            "arm_weight_dense_visual": float(cfg_value(cfg, "retrieval.arm_weight_dense_visual")),
            "arm_weight_fts": float(cfg_value(cfg, "retrieval.arm_weight_fts")),
            "hnsw_ef_search": int(cfg_value(cfg, "retrieval.hnsw_ef_search")),
            "negatives_same_doc": n_same_doc,
            "negatives_corpus": n_corpus,
        },
    }
    if enabled:
        summary["oi502_slots"] = {
            "enabled": enabled,
            "depths": {
                "s_lang": S_LANG_DEPTH,
                "s_rr": S_RR_DEPTH,
                "s_rr_kw": S_RR_DEPTH,
                "s_tr": S_TR_DEPTH,
                "s_kg": S_KG_DEPTH,
            },
            "s_lang_languages": list(S_LANG_LANGUAGES) if s_lang else [],
            "s_lang_eligible_by_language": lang_eligible,
            "s_lang_short_lists": s_lang_short,
            "supplied_ineligible_ids": ineligible_supplied,
        }
    return pools, summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--queries", type=Path, required=True, help="JSONL of {qid, query, …}")
    ap.add_argument("--seeds", type=Path, help="subject-seeds.jsonl from the draw (optional)")
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--seed", type=int, default=81)
    ap.add_argument("--dsn", default=os.environ.get("KM_DATABASE_URL"))
    ap.add_argument("--manifest", type=Path, help="corpus manifest (sha256 -> path/source_type)")
    for arm in ("dense-text", "dense-visual", "fts-and", "fts-or", "fused"):
        ap.add_argument(f"--depth-{arm}", type=int, default=DEFAULT_DEPTH)
    ap.add_argument("--negatives-same-doc", type=int, default=DEFAULT_NEGATIVES_SAME_DOC)
    ap.add_argument("--negatives-corpus", type=int, default=DEFAULT_NEGATIVES_CORPUS)
    ap.add_argument(
        "--label",
        default="FROZEN POOL",
        help="what this artefact is (a smoke run must say it is NOT the frozen pool)",
    )
    # OI-502 / PREREG-oi341x slots — all OFF unless named.
    ap.add_argument("--s-lang", action="store_true", help="per-language dense top-5 slot")
    ap.add_argument("--s-rr", action="store_true", help="the point path's reranked top-10")
    ap.add_argument(
        "--s-rr-kw", action="store_true", help="PILOT ONLY: translate-and-replace rerank top-10"
    )
    ap.add_argument(
        "--s-tr", type=Path, help="supplied keyword-leg candidates {qid,language,chunk_ids}"
    )
    ap.add_argument("--s-kg", type=Path, help="supplied KG-arm candidates {qid,chunk_ids}")
    ap.add_argument(
        "--fanout-k",
        type=int,
        default=None,
        help="plane-slot width; default = resolve_fanout_width's k (may only LOWER it)",
    )
    ap.add_argument(
        "--grading-units",
        type=Path,
        help="need-groups.json from oi341x_draw: also write grading-units.jsonl (union per need)",
    )
    ap.add_argument(
        "--needs",
        type=Path,
        nargs="*",
        help="D-NEED lane outputs: the need text a grading unit shows the pass-1 lane",
    )
    args = ap.parse_args(argv)
    if not args.dsn:
        print("no DSN (set KM_DATABASE_URL or pass --dsn)", file=sys.stderr)
        return 3
    queries = [
        json.loads(line)
        for line in args.queries.read_text(encoding="utf-8").split("\n")
        if line.strip()
    ]
    seeds_by_qid: dict[str, dict[str, Any]] = {}
    if args.seeds:
        seeds_by_qid = index_seeds(
            [
                json.loads(line)
                for line in args.seeds.read_text(encoding="utf-8").split("\n")
                if line.strip()
            ]
        )
    sha_to_manifest: dict[str, dict[str, Any]] = {}
    if args.manifest:
        data = json.loads(args.manifest.read_text(encoding="utf-8"))
        entries = data.get("files") or data.get("documents") or data.get("entries") or []
        sha_to_manifest = {e["sha256"]: e for e in entries if e.get("sha256")}

    from km.common.config import load_config

    cfg = load_config().toml
    try:
        llm = no_cache_llm()
    except Exception as exc:  # noqa: BLE001 - the model plane is a precondition, not a crash
        print(f"model plane unavailable: {exc}", file=sys.stderr)
        return 3

    depths = {
        "dense_text": args.depth_dense_text,
        "dense_visual": args.depth_dense_visual,
        "fts_and": args.depth_fts_and,
        "fts_or_relaxed": args.depth_fts_or,
        "fused_a": args.depth_fused,
        "fused_b": args.depth_fused,
    }
    engine = _engine(args.dsn)
    supplied: dict[str, dict[str, dict[str, list[str]]]] = {}
    try:
        if args.s_tr:
            supplied["s_tr"] = load_supplied(
                args.s_tr,
                slot="s_tr",
                depth=S_TR_DEPTH,
                keyword_languages=_x.keyword_languages(cfg)[0],
            )
            own = {str(q["qid"]): q.get("language") for q in queries}
            same = [q for q, legs in supplied["s_tr"].items() if own.get(q) in legs]
            if same:
                raise ValueError(
                    f"s_tr carries a leg in the question's OWN language for {same[:5]} — the "
                    "slot is the TRANSLATED legs only (requirement 4: never X->X)"
                )
        if args.s_kg:
            supplied["s_kg"] = load_supplied(args.s_kg, slot="s_kg", depth=S_KG_DEPTH)
    except (OSError, ValueError, KeyError, json.JSONDecodeError, _x.DrawRefusal) as exc:
        print(f"REFUSED: supplied slot file: {exc}", file=sys.stderr)
        return 2
    plane: dict[str, dict[str, Any]] = {}
    plane_stats: dict[str, Any] | None = None
    if args.s_rr or args.s_rr_kw:
        from types import SimpleNamespace

        from km.common.llm import LLMError
        from km.evalx.adapters_live_retrieval import (
            FanoutNoCapError,
            rerank_fanout_sizing,
            resolve_fanout_width,
        )

        try:
            # Session 111 lane ppl (Fable r1 finding 2, OI-390): caps FIRST (a no-cap refusal needs
            # no network), then the rerank query-mode sizing — under the bge fallback's
            # per_passage_language one s_rr query holds TWO km-rerank calls, so km-rerank counts 2
            # slots per unit (cap 8 -> k 4). Config-only unless some row carries the mode.
            resolve_fanout_width(PLANE_ALIASES, cfg, None)
            slots, rr_root, rr_mode = rerank_fanout_sizing(SimpleNamespace(llm=llm), cfg)
            width, caps, mode = resolve_fanout_width(PLANE_ALIASES, cfg, args.fanout_k, slots)
        except (FanoutNoCapError, LLMError) as exc:  # LLMError: the rerank identity read refused
            print(f"model plane unavailable for the slots: {exc}", file=sys.stderr)
            return 3
        except ValueError as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return 2
        print(
            f"plane slots: fanout k={width} (caps {caps}, dispatcher mode {mode}, km-rerank sized "
            f"for root {rr_root!r} query_mode {rr_mode!r}: {slots.get('km-rerank', 1)} slot(s)/unit)"
        )
        plane, plane_stats = plane_phase(
            engine, llm, cfg, queries, width=width, s_rr=args.s_rr, s_rr_kw=args.s_rr_kw
        )
        plane_stats.update(
            {
                "caps": caps,
                "dispatcher_mode": mode,
                "rerank_sized_for": {"root": rr_root, "query_mode": rr_mode, "slots": slots},
            }
        )
        print(f"plane slots done: peak in-flight {plane_stats['peak_in_flight']} of k={width}")
    fingerprint = substrate_fingerprint(engine)
    pools, summary = build(
        engine,
        llm,
        queries,
        seed=args.seed,
        cfg=cfg,
        seeds_by_qid=seeds_by_qid,
        depths=depths,
        n_same_doc=args.negatives_same_doc,
        n_corpus=args.negatives_corpus,
        sha_to_manifest=sha_to_manifest,
        s_lang=args.s_lang,
        plane=plane,
        supplied=supplied,
    )
    slots = summary.get("oi502_slots", {})
    if slots.get("s_lang_short_lists"):
        print("REFUSED (s_lang): " + "; ".join(slots["s_lang_short_lists"][:5]), file=sys.stderr)
        return 2
    if slots.get("supplied_ineligible_ids"):
        print(
            f"REFUSED: {len(slots['supplied_ineligible_ids'])} supplied id(s) outside the "
            "pool-eligible universe (a candidate file from another substrate?)",
            file=sys.stderr,
        )
        return 2
    if plane_stats is not None:
        summary["plane_phase"] = plane_stats
    if summary["queries_without_a_subject_seed"]:
        print(
            "REFUSED: --seeds was given but these queries resolved no subject seed: "
            f"{summary['queries_without_a_subject_seed'][:10]} — the '>= 1 anchor per query by "
            "construction' guarantee (plan §2.4) would be void",
            file=sys.stderr,
        )
        return 2
    if summary["candidate_count_invariant_violations"]:
        print(
            "REFUSED (major #8): " + "; ".join(summary["candidate_count_invariant_violations"][:5]),
            file=sys.stderr,
        )
        return 2
    if summary["marker_rows_in_pool"]:
        print(
            f"ASSERTION FAILED: {summary['marker_rows_in_pool']} graphic_dropped row(s) in the pool",
            file=sys.stderr,
        )
        return 2
    out = args.out_dir
    out.mkdir(parents=True, exist_ok=True)
    pool_path = out / "pool.jsonl"
    pool_path.write_text(
        "".join(json.dumps(p, ensure_ascii=False) + "\n" for p in pools), encoding="utf-8"
    )
    manifest = {
        "tool": "eval/tools/oi341_pool_build.py",
        "label": args.label,
        "generated_utc": datetime.now(UTC).isoformat(),
        "seed": args.seed,
        "queries_file": str(args.queries),
        "seeds_file": str(args.seeds) if args.seeds else None,
        "pool_sha256": sha256_file(pool_path),
        "pool_predicate": (
            "km.retrieval.hybrid._ELIGIBLE (imported verbatim) + NOT chunks.graphic_dropped; "
            "NO kind filter and NO extract_eligible filter (plan §2.4)"
        ),
        "cache_busting": "_NoCacheLLM asserted before any gateway call (OI-57)",
        "substrate_fingerprint_at_freeze": fingerprint,
        "serve_pin": serve_pin(cfg),
        "pooling_bias": POOLING_BIAS_STATEMENT,
        **summary,
    }
    (out / "pool-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"{args.label}: {summary['queries']} queries, pool sizes "
        f"{summary['pool_sizes']['min']}–{summary['pool_sizes']['max']} "
        f"(mean {summary['pool_sizes']['mean']:.1f}), sha256 {manifest['pool_sha256'][:12]}…"
    )
    print(f"unique contributions: {summary['arm_unique_contributions']}")
    if args.grading_units:
        groups = json.loads(args.grading_units.read_text(encoding="utf-8"))
        need_records: dict[str, dict[str, Any]] = {}
        for path in args.needs or []:
            for line in path.read_text(encoding="utf-8").split("\n"):
                if line.strip():
                    row = json.loads(line)
                    need_records[str(row["need_id"])] = row
        units = grading_units(pools, groups, seed=args.seed, needs=need_records)
        units_path = out / "grading-units.jsonl"
        units_path.write_text(
            "".join(json.dumps(u, ensure_ascii=False) + "\n" for u in units), encoding="utf-8"
        )
        print(
            f"grading units: {len(units)} -> {units_path} (sha256 {sha256_file(units_path)[:12]}…)"
        )
        # The LABELLING pool: the need units + every query in no unit — what the shard tool cuts
        # and the fold folds (with `--need-groups` it copies a unit's judgments to its qids).
        in_units = {q for qs in groups.values() for q in qs}
        labelling = [*units, *(p for p in pools if p["qid"] not in in_units)]
        lab_path = out / "labelling-pool.jsonl"
        lab_path.write_text(
            "".join(json.dumps(u, ensure_ascii=False) + "\n" for u in labelling), encoding="utf-8"
        )
        print(
            f"labelling pool: {len(labelling)} rows -> {lab_path} ({sha256_file(lab_path)[:12]}…)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
