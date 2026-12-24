"""OI-1064 — ``retrieval.dense_self_reach``: a LOUD-CLASS reachability canary for the dense text arm, plus a small
report-only recall-vs-exact readout (session 143 lane s143-oi1064; reworked in session 145 lane s145-oi1064, D-854).

WHAT IT CAN DETECT (the verdict). pgvector's HNSW index keeps a byte-identical vector as one element with up to 10
heap TIDs; dead TIDs leave it only when a VACUUM runs its index pass. Two failure classes were reproduced on a lane
store (lane REPORT, eval/reports/session-145/lanes/s145-oi1064/REPORT.txt): hundreds of versions of the SAME vector
between index passes make that region of the graph unreachable, and an almost-all-dead index with stale statistics
starves the filtered scan into short reads. Both are LOUD: a chunk its own vector cannot reach even at
``hnsw.ef_search`` :data:`REQUERY_EF`, or a dense read shorter than ``min(top_k, universe)`` (the read /ask refuses
with ``RetrievalInvariantError``). The check FAILs on exactly those, so it finds the loud classes on a schedule even
when no /ask traffic exercises the index.

WHAT IT CANNOT DETECT. A SILENT recall loss: a moderate share of dead or filtered entries lowers recall for other
queries while every chunk still reaches itself (the s143 lane measured self-reach 100 % at a random-query recall of
0.62). Self-reach therefore says nothing about recall, and an OK MUST NOT be read or relayed as "no recall loss".
The readout below is the only recall figure here, and it is REPORT-ONLY: it never moves the status.

SELF-REACH. Up to :data:`SAMPLE_N` retrievable, embedded chunks of active/degraded documents, drawn by a page
sample sized on the eligible count and shuffled inside it (no physical-order bias), are queried by their OWN stored
embedding through the PRODUCT read path (:func:`km.retrieval.hybrid.set_retrieval_session` +
:func:`km.retrieval.hybrid.dense_text_arm`, the store's km.toml). A chunk the arm does not return is ``tie_crowded``
when the whole read is exact ties (another live chunk with the same vector may fill every slot); otherwise it is
re-queried at ef :data:`REQUERY_EF`: found there, it is an ordinary ANN budget miss (``ann_miss``, counted, OK);
still missing, it is ``unreachable`` (FAIL). ``hnsw_scans`` counts index scans of the partial HNSW index the sample
made (``pg_stat_get_xact_numscans``) and ``indexed_reads`` the self-reach reads it served (read around each one); on
a small store the planner may serve some or all reads without the index, and the detail says so.

RECALL READOUT (report-only). For up to :data:`RECALL_N` of the INDEX-SERVED sampled reads (within :data:`RECALL_BUDGET_S` of
wall time), the arm's HNSW top-k is compared with the EXACT top-k: the same statement with ``enable_indexscan`` off (sequential scan and sort on),
asserted index-free by the same scan counter (otherwise the readout reads ``not measured``, never 1.0). Recall@k
excludes the query's own row and counts an HNSW row tied with the exact k-th score as a hit. The queries are stored
CHUNK vectors, not user questions, so the figure is a store-level ANN baseline, not answer quality.

COST AND SESSION. One page sample (never a table scan or a vector aggregate), the eligible count
(:func:`km.retrieval.hybrid.retrievable_universe`), :data:`SAMPLE_N` index reads, a re-query per miss, and up to
:data:`RECALL_N` exact reads (a sequential scan of the eligible rows, about 0.15 s each at 34k rows), every
statement under the per-check ``statement_timeout``. Everything runs inside a SAVEPOINT that is ROLLED BACK, which
undoes every ``SET LOCAL`` it made (``hnsw.*``, ``enable_indexscan`` / ``enable_seqscan`` / ``enable_sort``) exactly, whether or not the setting existed in
the backend before.

IT IS A READ. It never VACUUMs (detectors notify, D-IMPL-200); the remedy for a FAIL is the operator's
(``VACUUM (INDEX_CLEANUP ON) km.chunks``, or ``REINDEX INDEX CONCURRENTLY km.chunks_embedding_hnsw_retr``).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Final

from sqlalchemy import text

from km.health.context import HealthContext
from km.health.types import FAIL, OK, UNKNOWN, CheckResult, Status

__all__ = [
    "CHECK_ID",
    "CHECK_IDS",
    "PLANE",
    "RECALL_BUDGET_S",
    "RECALL_N",
    "REQUERY_EF",
    "SAMPLE_N",
    "Counts",
    "check_dense_self_reach",
    "evaluate",
    "recall_at_k",
]

CHECK_ID: Final = "retrieval.dense_self_reach"
CHECK_IDS: Final = (CHECK_ID,)
PLANE: Final = "retrieval"
#: Chunks queried by their own vector per run. A code constant, not a ``[health]`` key (that block is pinned).
SAMPLE_N: Final = 50
#: ``hnsw.ef_search`` of the re-query that separates an ANN budget miss from an unreachable chunk.
REQUERY_EF: Final = 1000
#: Queries of the report-only recall readout, and its wall-clock budget (exact reads grow with the store).
RECALL_N: Final = 10
RECALL_BUDGET_S: Final = 3.0
#: A returned row at or above this cosine is an exact tie with the query vector.
TIE_SCORE: Final = 1.0 - 1e-6
#: Score slack for the recall readout's tie rule at the exact k-th score.
TIE_EPS: Final = 1e-6
_INDEX: Final = "km.chunks_embedding_hnsw_retr"

_DEAD_SQL = text(
    "SELECT n_dead_tup, n_live_tup, last_vacuum, last_autovacuum"
    " FROM pg_stat_user_tables WHERE relid = 'km.chunks'::regclass"
)
_SCANS_SQL = text(f"SELECT pg_stat_get_xact_numscans('{_INDEX}'::regclass)")
_EMBED_SQL = text("SELECT chunk_id, embedding::text AS v FROM km.chunks WHERE chunk_id = ANY(:ids)")


def _sample_sql(pct: float, eligible: str) -> Any:
    # SYSTEM sampling reads whole pages at random: bounded by the share, never a table scan. ORDER BY random() over the
    # sampled ids removes the physical-order bias a bare LIMIT keeps (review m2). Embeddings are fetched by id after.
    return text(
        "SELECT c.chunk_id FROM km.chunks c"
        f" TABLESAMPLE SYSTEM ({pct:.6f})"
        " JOIN km.documents d USING (doc_id)"
        f" WHERE {eligible} AND c.embedding IS NOT NULL"
        " ORDER BY random() LIMIT :n"
    )


def _sample_pct(eligible: int, n: int) -> float:
    """Page-sample share expected to yield about 4n eligible rows, sized on the ELIGIBLE count (review m2)."""
    if eligible <= 0:
        return 100.0
    return min(100.0, max(0.01, 100.0 * 4 * n / eligible))


def _as_floats(lit: str) -> list[float]:
    return [float(x) for x in lit.strip()[1:-1].split(",")]


def recall_at_k(
    hnsw: list[tuple[Any, float]], exact: list[tuple[Any, float]], self_id: Any
) -> tuple[int, int]:
    """(hits, k) of one query: the exact non-self rows, and the HNSW non-self rows that are in that set or tie the
    exact k-th score (within :data:`TIE_EPS`). Hits are capped at k."""
    ex = [(cid, s) for cid, s in exact if cid != self_id]
    if not ex:
        return 0, 0
    ids = {cid for cid, _ in ex}
    floor = min(s for _, s in ex) - TIE_EPS
    hits = sum(1 for cid, s in hnsw if cid != self_id and (cid in ids or s >= floor))
    return min(hits, len(ex)), len(ex)


@dataclass
class Counts:
    sampled: int = 0
    not_found: int = 0  # missed at the configured ef (before the re-query)
    ann_miss: int = 0  # found at REQUERY_EF
    unreachable: int = 0  # still missing at REQUERY_EF
    tie_crowded: int = 0
    short_reads: int = 0
    hnsw_scans: int = 0
    indexed_reads: int = (
        0  # self-reach reads the HNSW index served (the readout draws only from these)
    )
    top_k: int = 0
    universe: int = 0
    recall: dict[str, Any] = field(default_factory=dict)


def evaluate(c: Counts, dead: dict[str, Any]) -> CheckResult:
    """The verdict, a pure function of the counts (unit-tested without a database). The recall readout is carried
    in ``measured`` and the detail; it never moves the status."""
    measured: dict[str, Any] = {
        "sampled": c.sampled,
        "found": c.sampled - c.not_found - c.tie_crowded,
        "not_found": c.not_found,
        "ann_miss": c.ann_miss,
        "unreachable": c.unreachable,
        "tie_crowded": c.tie_crowded,
        "short_reads": c.short_reads,
        "hnsw_scans": c.hnsw_scans,
        "indexed_reads": c.indexed_reads,
        "top_k": c.top_k,
        "universe": c.universe,
        "requery_ef": REQUERY_EF,
        "recall": dict(c.recall),
        **dead,
    }
    evidence = (
        "km.health.checks.dense_reach: loud-class canary — sampled retrievable chunks queried by their own embedding"
        f" via set_retrieval_session + dense_text_arm (a miss re-queried at ef {REQUERY_EF}); report-only recall@k"
        f" of HNSW vs the exact read; index scans of {_INDEX} via pg_stat_get_xact_numscans"
    )

    def res(status: Status, detail: str) -> CheckResult:
        return CheckResult(
            check_id=CHECK_ID,
            plane=PLANE,
            status=status,
            measured=measured,
            evidence=evidence,
            detail=detail,
        )

    if c.sampled == 0:
        return res(UNKNOWN, "no retrievable embedded chunk to sample")
    rec = _recall_text(c.recall)
    if c.unreachable or c.short_reads:
        return res(
            FAIL,
            f"{c.unreachable} of {c.sampled} sampled chunks unreachable by their own vector even at ef_search"
            f" {REQUERY_EF}, {c.short_reads} short dense reads (< min(top_k {c.top_k}, universe {c.universe})):"
            " the OI-1064 loud class (dead same-vector HNSW entries or a starved scan); operator remedy"
            " VACUUM (INDEX_CLEANUP ON) km.chunks or REINDEX INDEX CONCURRENTLY, then re-run; "
            + rec,
        )
    if not c.indexed_reads:
        note = " (planner did not use the HNSW index: the graph was not exercised)"
    elif c.indexed_reads < c.sampled:
        note = f" (the planner served {c.sampled - c.indexed_reads} of {c.sampled} reads without the HNSW index)"
    else:
        note = ""
    return res(
        OK,
        f"{c.sampled - c.tie_crowded} of {c.sampled} sampled chunks reach their own vector ({c.ann_miss} only at"
        f" ef_search {REQUERY_EF}){note}; loud-class canary only, NOT a recall verdict; " + rec,
    )


def _recall_text(r: dict[str, Any]) -> str:
    if not r or r.get("status") != "measured":
        return f"recall readout not measured ({(r or {}).get('reason', 'not run')})"
    return (
        f"report-only recall@{r['k']} vs exact over {r['queries']} stored chunk vectors = {r['recall']:.4f}"
        f" (min {r['min_query_recall']:.4f}; chunk vectors, not user questions)"
    )


def _hnsw_read(conn, toml: Any, vec: list[float]) -> list[tuple[Any, float]]:
    from km.retrieval.hybrid import dense_text_arm

    return [(g.chunk_id, g.score) for g in dense_text_arm(conn, toml, vec)]


#: The exact side's statement prefix. A DIFFERENT statement text from the arm's on purpose: psycopg prepares a statement
#: after five executions and PostgreSQL does not re-plan a cached plan when enable_indexscan changes, so re-running
#: the arm's own text would reuse its HNSW plan (seen on the lane DB: "the exact read used the HNSW index").
#: tests/unit/health/test_dense_reach.py pins the rest of the text equal to the arm's statement.
EXACT_TAG: Final = "/* km.health dense_reach exact */ "


def _exact_sql() -> str:
    from km.retrieval.hybrid import _ELIGIBLE

    return (
        EXACT_TAG + "SELECT c.chunk_id, 1 - (c.embedding <=> CAST(:qvec AS vector)) AS score"
        "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
        f" WHERE {_ELIGIBLE} AND c.embedding IS NOT NULL"
        " ORDER BY c.embedding <=> CAST(:qvec AS vector)"
        " LIMIT :k"
    )


def _exact_read(conn, vec: list[float], top_k: int) -> list[tuple[Any, float]]:
    from km.ingest.embed import vector_literal

    rows = conn.execute(text(_exact_sql()), {"qvec": vector_literal(vec), "k": top_k}).all()
    return [(r.chunk_id, float(r.score)) for r in rows]


def _readout(
    conn, picks: list[tuple[Any, list[float], list[tuple[Any, float]]]], top_k: int
) -> dict[str, Any]:
    """The report-only recall readout over (chunk_id, vector, hnsw rows) picks. Runs inside the caller's savepoint."""
    if not picks:
        return {"status": "not_measured", "reason": "no sampled vector"}
    t0 = time.monotonic()
    scans0 = int(conn.execute(_SCANS_SQL).scalar_one())
    # the exact plan: no index scan (HNSW is an index scan), and a sequential scan + top-N sort allowed whatever the
    # caller set (the integration tests force enable_seqscan / enable_sort off for the HNSW side)
    for guc, val in (("enable_indexscan", "off"), ("enable_seqscan", "on"), ("enable_sort", "on")):
        conn.execute(text("SELECT set_config(:g, :v, true)"), {"g": guc, "v": val})
    hits = total = queries = 0
    worst = 1.0
    k = 0
    for cid, vec, hn in picks:
        if queries and time.monotonic() - t0 > RECALL_BUDGET_S:
            break
        exact = _exact_read(conn, vec, top_k)
        k = max(k, len(exact))
        h, n = recall_at_k(hn, exact, cid)
        queries += 1
        if n:
            hits += h
            total += n
            worst = min(worst, h / n)
    exact_scans = int(conn.execute(_SCANS_SQL).scalar_one()) - scans0
    ms = round((time.monotonic() - t0) * 1000)
    if exact_scans:
        return {
            "status": "not_measured",
            "reason": f"the exact read used the HNSW index ({exact_scans} scans)",
            "ms": ms,
        }
    if not total:
        return {"status": "not_measured", "reason": "no non-self exact row", "ms": ms}
    return {
        "status": "measured",
        "queries": queries,
        "k": k,
        "hits": hits,
        "rows": total,
        "recall": hits / total,
        "min_query_recall": worst,
        "ms": ms,
    }


def check_dense_self_reach(ctx: HealthContext) -> list[CheckResult]:
    from km.common.config import ConfigError, cfg_value
    from km.retrieval.hybrid import _ELIGIBLE, retrievable_universe, set_retrieval_session

    ctx.bound()
    conn = ctx.conn
    toml = ctx.cfg.toml
    try:
        top_k = int(cfg_value(toml, "retrieval.dense_top_k_text"))
    except ConfigError as e:
        return [
            CheckResult(
                check_id=CHECK_ID,
                plane=PLANE,
                status=UNKNOWN,
                measured={"sampled": 0, "config_error": str(e)},
                evidence="km.toml [retrieval]",
                detail="the dense arm's [retrieval] settings are missing: not measured",
            )
        ]
    row = conn.execute(_DEAD_SQL).mappings().first()
    dead = {
        "chunks_dead_tup": None if row is None else row["n_dead_tup"],
        "chunks_last_vacuum": None
        if row is None or row["last_vacuum"] is None
        else str(row["last_vacuum"]),
        "chunks_last_autovacuum": (
            None if row is None or row["last_autovacuum"] is None else str(row["last_autovacuum"])
        ),
    }
    universe = retrievable_universe(conn)["dense_text"]  # review m3: /ask's own universe
    c = Counts(top_k=top_k, universe=universe)
    if universe == 0:
        return [evaluate(c, dead)]
    ids = [
        r.chunk_id
        for r in conn.execute(
            _sample_sql(_sample_pct(universe, SAMPLE_N), _ELIGIBLE), {"n": SAMPLE_N}
        )
    ]
    if not ids:
        return [evaluate(c, dead)]
    vecs = {r.chunk_id: _as_floats(r.v) for r in conn.execute(_EMBED_SQL, {"ids": ids})}
    want = min(top_k, universe)
    picks: list[tuple[Any, list[float], list[tuple[Any, float]]]] = []
    sp = conn.begin_nested()  # rolled back below: undoes every SET LOCAL made here (review m4)
    try:
        ef = set_retrieval_session(conn, toml)
        scans0 = int(conn.execute(_SCANS_SQL).scalar_one())
        for cid in ids:
            vec = vecs.get(cid)
            if vec is None:  # vanished between the two reads
                continue
            c.sampled += 1
            before = int(conn.execute(_SCANS_SQL).scalar_one())
            got = _hnsw_read(conn, toml, vec)
            indexed = int(conn.execute(_SCANS_SQL).scalar_one()) > before
            c.indexed_reads += indexed
            if len(got) < want:
                c.short_reads += 1
            # the readout compares INDEX-SERVED reads only: a read the planner served without the index is exact
            # already, and comparing it would read a false 1.0 (seen on the 3,000-row rehearsal store)
            if indexed and len(picks) < RECALL_N:
                picks.append((cid, vec, got))
            if cid in {g for g, _ in got}:
                continue
            if got and len(got) == want and all(s >= TIE_SCORE for _, s in got):
                c.tie_crowded += 1
                continue
            c.not_found += 1
            conn.execute(
                text("SELECT set_config('hnsw.ef_search', :ef, true)"), {"ef": str(REQUERY_EF)}
            )
            again = _hnsw_read(conn, toml, vec)
            conn.execute(text("SELECT set_config('hnsw.ef_search', :ef, true)"), {"ef": str(ef)})
            if cid in {g for g, _ in again} or (
                again and len(again) == want and all(s >= TIE_SCORE for _, s in again)
            ):
                c.ann_miss += 1
            else:
                c.unreachable += 1
        c.hnsw_scans = int(conn.execute(_SCANS_SQL).scalar_one()) - scans0
        c.recall = (
            _readout(conn, picks, top_k)
            if picks
            else {"status": "not_measured", "reason": "no read was served by the HNSW index"}
        )
    finally:
        sp.rollback()
    return [evaluate(c, dead)]
