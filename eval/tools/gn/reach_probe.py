"""T0, THE REACH PROBE of DESIGN-GN-r2 (section 3.2 "T0" and section 6 row T0; lane s145-gn). Read-only, report-only.

It answers one question: on S1's 40 subject-style questions, do enough documents pass the check (DESIGN 1.6)?

Per question, in this order (DESIGN 3.2 "Method"):
  1. a live READ-ONLY capture through the production point path (``km.retrieval.ask.point_retrieval``, in process,
     through the gateway; the d3cap.live wiring: a READ ONLY engine, the cache-busting client, the app's effective
     config). The capture is taken ONCE and every reading, C3 and line (h) reuse it (the keyword leg is an LLM draw,
     so a re-capture would move the pool);
  2. the name match: ``km.retrieval.kg_match.match_entities`` CALLED with the normalised question as the only query,
     no question vector, the fuzzy leg off, the ANN route off, both statuses, NO bridge argument (DESIGN 1.3);
  3. the two gather reads (DESIGN 1.4): leg T, the name as ONE quoted phrase in the keyword index's legs (english,
     russian, the Han leg, the two Farsi fold legs, chosen as ``build_fts_sql`` chooses them); leg C, the live claims of
     the name group's rows. Both under the arms' eligibility predicate, the graphic-dropped exclusion, kinds text/table;
  4. the anchor rule (E1, E2 = A1 / A2, nesting, names tried, the main anchor, F3) and the candidate order with the
     duplicate collapse (DESIGN 1.3, 1.4);
  5. the check (DESIGN 1.6): ONE run of ``km.retrieval.hybrid._rerank_stage`` per question over the candidates' first
     check_passages_per_doc matching passages NOT in the parent's rerank pool, with the parent's query string and
     the parent's floor. No scope call: the reach read here is PRE-SCOPE (an upper bound of the reach after F4).

No generating call is made BY THIS SCRIPT. The capture's own keyword leg ([retrieval.redesign] keyword_mode =
"llm_terms") is production code that calls km-generate; it is part of the capture T0 specifies (T0-NOTES.txt).
The rerank is not a generating call: no enable_thinking applies to it (PLANE.16 governs generation calls).

Outputs: text-bearing rows under ``<run-root>/local-only/`` (LANE.09); ``<run-root>/t0-counts.json`` and
``<run-root>/T0-COUNTS.txt`` hold counts and opaque ids only.

    PYTHONPATH=$PWD/src:$PWD/eval/tools python -m gn.reach_probe run --run-root <dir> --expect-db km \\
        --pack <pack-planned.jsonl> --seed-registry <seed-registry.json> --seeds <seeds.jsonl>
"""

from __future__ import annotations

import argparse
import collections
import dataclasses
import hashlib
import json
import os
import statistics
import sys
import threading
import time
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

TOOL_VERSION = "gn-t0-v1"
SEED = "s145-gn-t0"
BAR = 16  # DESIGN 3.2: pre-scope reach at least 16 of 40 (G-B's own bar)
N_EXPECTED = 40
DOC_LIKE_TYPES = frozenset(
    {
        "document",
        "article",
        "publication",
        "paper",
        "report",
        "news_article",
        "article_title",
        "title",
    }
)
ANCHOR_MAX_DOCS_RANGE = (75, 150, 300)  # DESIGN 1.7 registered range
READ_TIMEOUT_MS = 1500  # DESIGN 1.7 defaults, used here for REPORT lines only
READ_BUDGET_MS = 4000
TEMPLATE_H = "What does this document say about {name}?"  # DESIGN 3.2 line (h), English


# ============================================================================= pure parts


@dataclasses.dataclass(frozen=True)
class Params:
    """The levers T0 reads (DESIGN 1.7 defaults)."""

    thin_docs: int = 5
    anchor_max_docs: int = 150
    anchor_order: str = "rarest"
    anchor_pool_min_chunks: int = 3
    anchor_pool_min_docs: int = 2
    max_names: int = 6
    check_candidates: int = 8
    check_passages_per_doc: int = 6
    min_facets: int = 2
    max_facets: int = 5


DEFAULTS = Params()

#: DESIGN 1.7: the defaults first; then ONE reach lever moved to its NEAREST LOOSER registered value at a time, in the
#: lever order (thin_docs, anchor_max_docs, anchor_pool_min_chunks, min_facets). anchor_order is a G-A move only.
READINGS: tuple[tuple[str, Params], ...] = (
    ("defaults", DEFAULTS),
    ("thin_docs=8", dataclasses.replace(DEFAULTS, thin_docs=8)),
    ("anchor_max_docs=300", dataclasses.replace(DEFAULTS, anchor_max_docs=300)),
    ("anchor_pool_min_chunks=2", dataclasses.replace(DEFAULTS, anchor_pool_min_chunks=2)),
    ("min_facets=1", dataclasses.replace(DEFAULTS, min_facets=1)),
)
#: the gather is read in full only for a name whose leg-T document count is within the widest registered cap
GATHER_CAP = max(ANCHOR_MAX_DOCS_RANGE)


def name_key(s: str) -> str:
    """DESIGN 1.3: NFKC, casefold, collapsed whitespace."""
    return " ".join(unicodedata.normalize("NFKC", s).casefold().split())


def phrase_of(alias: str) -> str:
    """DESIGN 1.4: the name inside ONE pair of double quotes, its own quote marks removed."""
    return '"' + alias.replace('"', "") + '"'


def group_names(matches: Iterable[Any]) -> dict[str, dict[str, Any]]:
    """{key: {aliases, group}} from EntityMatch rows: a NAME is one matched stored alias by key; its NAME GROUP is
    every returned row carrying the key, whatever its type, status or verdict (DESIGN 1.3)."""
    out: dict[str, dict[str, Any]] = {}
    for m in matches:
        for al in m.aliases:
            k = name_key(al)
            if not k:
                continue
            g = out.setdefault(k, {"aliases": set(), "group": {}})
            g["aliases"].add(al)
            g["group"][str(m.entity_id)] = {
                "status": m.status,
                "entity_type": m.entity_type,
                "reason": m.reason,
            }
    return out


def _contains(longer: Sequence[str], shorter: Sequence[str]) -> bool:
    n = len(shorter)
    return any(list(longer[i : i + n]) == list(shorter) for i in range(len(longer) - n + 1))


def drop_nested(keys: Iterable[str]) -> tuple[list[str], list[str]]:
    """DESIGN 1.3 NESTED NAMES: a name whose tokens are a contiguous part of a longer matched name is dropped."""
    ks = sorted(set(keys))
    toks = {k: k.split(" ") for k in ks}
    kept, dropped = [], []
    for k in ks:
        if any(len(toks[o]) > len(toks[k]) and _contains(toks[o], toks[k]) for o in ks if o != k):
            dropped.append(k)
        else:
            kept.append(k)
    return kept, dropped


def order_names(keys: Iterable[str]) -> list[str]:
    """DESIGN 1.3 NAMES TRIED: most words first, then the longest, then the key's string order."""
    return sorted(keys, key=lambda k: (-len(k.split(" ")), -len(k), k))


@dataclasses.dataclass
class Gather:
    """One name's gather (DESIGN 1.4). ``t``: chunk -> (doc, seq, rank score); ``c``: chunk -> (doc, seq, claims).
    ``t_docs_capped`` is leg T's document count read up to GATHER_CAP + 1; above GATHER_CAP the passages are not read
    (the name is over every registered cap)."""

    key: str
    t_docs_capped: int
    t: dict[str, tuple[str, int, float]]
    c: dict[str, tuple[str, int, int]]

    @property
    def over_read_cap(self) -> bool:
        return self.t_docs_capped > GATHER_CAP

    def passages(self) -> set[str]:
        return set(self.t) | set(self.c)

    def doc_of(self, cid: str) -> str:
        return self.t[cid][0] if cid in self.t else self.c[cid][0]

    def docs(self) -> dict[str, int]:
        """doc -> number of matching passages (leg T or C)."""
        n: collections.Counter[str] = collections.Counter()
        for cid in self.passages():
            n[self.doc_of(cid)] += 1
        return dict(n)

    def n_docs(self) -> int:
        return GATHER_CAP + 1 if self.over_read_cap else len(self.docs())

    def leg_split(self) -> dict[str, int]:
        dt = {v[0] for v in self.t.values()}
        dc = {v[0] for v in self.c.values()}
        return {"t_only": len(dt - dc), "c_only": len(dc - dt), "both": len(dt & dc)}

    def passage_order(self, doc: str) -> list[str]:
        """DESIGN 1.4 PASSAGE ORDER: leg-T passages by the index's rank for the phrase, then leg-C-only passages by
        claim count, then position in the document (chunk seq), then chunk id."""
        t = [(0, -v[2], v[1], cid) for cid, v in self.t.items() if v[0] == doc]
        c = [
            (1, -v[2], v[1], cid) for cid, v in self.c.items() if v[0] == doc and cid not in self.t
        ]
        return [x[3] for x in sorted(t + c)]


@dataclasses.dataclass(frozen=True)
class DocMeta:
    canon_sha256: str | None
    label: str
    has_title: bool
    has_date: bool
    language: str | None
    source_type: str | None


def candidates(g: Gather, meta: Mapping[str, DocMeta], limit: int | None) -> tuple[list[str], int]:
    """DESIGN 1.4 CANDIDATE ORDER (most matching passages, then doc id) and DUPLICATES (same non-null canon sha256 or
    the same label after NFKC / casefold / whitespace collapse: collapse into the first by order). Returns (the first
    ``limit`` documents after the collapse, the number dropped over the WHOLE gather)."""
    docs = g.docs()
    order = sorted(docs, key=lambda d: (-docs[d], d))
    seen_sha: set[str] = set()
    seen_label: set[str] = set()
    kept: list[str] = []
    dropped = 0
    for d in order:
        m = meta.get(d)
        sha = m.canon_sha256 if m else None
        lab = name_key(m.label) if m and m.label else None
        if (sha is not None and sha in seen_sha) or (lab is not None and lab in seen_label):
            dropped += 1
            continue
        if sha is not None:
            seen_sha.add(sha)
        if lab is not None:
            seen_label.add(lab)
        kept.append(d)
    return (kept if limit is None else kept[:limit]), dropped


@dataclasses.dataclass(frozen=True)
class Capture:
    """What the probe keeps of one PointPathResult (ids and scores; the text stays in the result rows)."""

    qid: str
    nq: str
    qlang: str
    tau: float | None
    root: str | None
    selected: tuple[str, ...]
    pool: tuple[str, ...]  # the rerank pool (the parent reranker scored these)
    pool_scores: Mapping[str, float]
    dense_pool: frozenset[str]  # pool members whose FusedCandidate.arm_ranks carries dense_text
    chunk_doc: Mapping[str, str] | None  # pool_docs (None = the shape is unreadable, DESIGN F2)

    def above(self) -> list[str]:
        return [c for c in self.pool if self.tau is not None and self.pool_scores[c] >= self.tau]

    def docs_above(self) -> int | None:
        if self.chunk_doc is None:
            return None
        return len({self.chunk_doc[c] for c in self.above() if c in self.chunk_doc})

    def cap_cut(self) -> bool:
        """Line (d): the passage cap cut a pooled passage above the floor."""
        return len(self.above()) > len(self.selected)


def shape(cap: Capture, p: Params) -> str:
    """DESIGN F2 without the router: 'empty' (no passage above the floor; EMPTY and page-only are not told apart here,
    the router is not run), 'thin', 'none', or 'unread'."""
    n = cap.docs_above()
    if n is None:
        return "unread"
    if n == 0:
        return "empty"
    return "thin" if n < p.thin_docs else "none"


def eligibility(g: Gather, cap: Capture, p: Params) -> dict[str, Any]:
    """E1 and E2 (A1 / A2) of DESIGN 1.3 for one tried name."""
    n_docs = g.n_docs()
    e1 = n_docs <= p.anchor_max_docs
    psg = g.passages()
    a1 = sum(1 for c in cap.selected if c in psg)
    a2_chunks = a2_docs = 0
    if not cap.selected and p.anchor_pool_min_chunks > 0:
        hits = [c for c in cap.pool if c in cap.dense_pool and c in psg]
        a2_chunks = len(hits)
        a2_docs = len({g.doc_of(c) for c in hits})
    a2 = (
        not cap.selected
        and p.anchor_pool_min_chunks > 0
        and a2_chunks >= p.anchor_pool_min_chunks
        and a2_docs >= p.anchor_pool_min_docs
    )
    via = "a1" if a1 > 0 else ("a2" if a2 else None)
    return {
        "key": g.key,
        "n_docs": n_docs,
        "e1": e1,
        "a1": a1,
        "a2_chunks": a2_chunks,
        "a2_docs": a2_docs,
        "eligible": bool(e1 and via),
        "via": via,
        "words": len(g.key.split(" ")),
    }


def main_anchor(
    elig: Sequence[Mapping[str, Any]], order: str = "rarest"
) -> Mapping[str, Any] | None:
    """DESIGN 1.3 MAIN ANCHOR: the fewest gathered documents, then more words, then more A1 passages, then the key's
    order ('rarest'); the registered other order 'most_selected' puts the most A1 passages first."""
    ok = [e for e in elig if e["eligible"]]
    if not ok:
        return None
    if order == "rarest":
        return min(ok, key=lambda e: (e["n_docs"], -e["words"], -e["a1"], e["key"]))
    if order == "most_selected":
        return min(ok, key=lambda e: (-e["a1"], e["n_docs"], -e["words"], e["key"]))
    raise ValueError(f"anchor_order {order!r}")


def check_pool(
    g: Gather, cands: Sequence[str], parent_pool: Iterable[str], per_doc: int
) -> dict[str, list[str]]:
    """DESIGN 1.6 POOL: per candidate, its first ``per_doc`` matching passages NOT in the parent's rerank pool."""
    parent = set(parent_pool)
    return {d: [c for c in g.passage_order(d) if c not in parent][:per_doc] for d in cands}


def listable(
    pool: Mapping[str, Sequence[str]], scores: Mapping[str, float], tau: float
) -> list[str]:
    """DESIGN 1.6: a candidate is LISTABLE when one of its checked passages scores at or above the floor."""
    return [d for d, cs in pool.items() if any(scores[c] >= tau for c in cs)]


def plan_question(
    cap: Capture,
    gathers: Mapping[str, Gather],
    tried: Sequence[str],
    meta: Mapping[str, DocMeta],
    p: Params,
) -> dict[str, Any]:
    """F2, F3 and the check's pool for one question under one reading (no scores needed yet)."""
    sh = shape(cap, p)
    out: dict[str, Any] = {"qid": cap.qid, "shape": sh}
    if sh in ("none", "unread"):
        out["stop"] = "shape_" + sh
        return out
    elig = [
        {**eligibility(gathers[k], cap, p), "key": k, "words": len(k.split(" "))} for k in tried
    ]
    out["names_tried"] = len(tried)
    out["names_common"] = sum(1 for e in elig if not e["e1"])
    out["names_eligible"] = sum(1 for e in elig if e["eligible"])
    anc = main_anchor(elig, p.anchor_order)
    if anc is None:
        out["stop"] = "no_name" if not tried else "no_anchor"
        return out
    g = gathers[anc["key"]]
    cands, dropped = candidates(g, meta, None)
    out.update(
        anchor=anc["key"],
        anchor_via=anc["via"],
        anchor_n_docs=anc["n_docs"],
        dropped_duplicate=dropped,
        n_candidates_total=len(cands),
    )
    # gap 9 (T0-NOTES): would another eligible name have passed F3 where the main anchor fails it?
    others_f3 = [
        e["key"]
        for e in elig
        if e["eligible"]
        and e["key"] != anc["key"]
        and len(candidates(gathers[e["key"]], meta, None)[0]) >= p.min_facets
    ]
    if len(cands) < p.min_facets:
        out["stop"] = "docs_lt_min"
        out["other_name_passes_f3"] = bool(others_f3)
        return out
    cands = cands[: p.check_candidates]
    out["candidates"] = cands
    out["check_pool"] = check_pool(g, cands, cap.pool, p.check_passages_per_doc)
    return out


def finish_question(
    plan: dict[str, Any], scores: Mapping[str, float], tau: float | None, p: Params
) -> dict:
    out = dict(plan)
    if "check_pool" not in out:
        out["reach"] = False
        return out
    if tau is None:
        out["stop"] = "check_failed"
        out["reach"] = False
        return out
    lst = listable(out["check_pool"], scores, tau)
    out["listable"] = lst
    out["passages_checked"] = sum(len(v) for v in out["check_pool"].values())
    out["reach"] = len(lst) >= p.min_facets
    if not out["reach"]:
        out["stop"] = "check_lt_min"
    return out


def derangement(qids: Sequence[str], keys: Mapping[str, str], seed: str = SEED) -> dict[str, str]:
    """C3 known-worse pairing: a seeded order; each question takes the NEXT question's anchor, skipping a donor whose
    anchor key equals its own. {recipient: donor}; a question with no usable donor is left out."""
    order = sorted(qids, key=lambda q: hashlib.sha256(f"{seed}|{q}".encode()).hexdigest())
    n = len(order)
    out: dict[str, str] = {}
    for i, q in enumerate(order):
        for j in range(1, n):
            d = order[(i + j) % n]
            if keys[d] != keys[q]:
                out[q] = d
                break
    return out


def c0_verdict(
    readings: Sequence[Mapping[str, Any]], c3_separated: bool, guards_ok: bool
) -> dict[str, Any]:
    """DESIGN 3.2 C0: PASS (the first registered reading at or over the bar), FAIL (none of them), NO READING (an
    identity / engine guard failed, or C3 did not separate)."""
    if not guards_ok or not c3_separated:
        return {"verdict": "NO READING", "taken": None}
    for r in readings:
        if r["reach"] >= BAR:
            return {"verdict": "PASS", "taken": r["name"]}
    return {"verdict": "FAIL", "taken": None}


def dist(xs: Sequence[int]) -> dict[str, Any]:
    if not xs:
        return {"n": 0}
    return {
        "n": len(xs),
        "min": min(xs),
        "median": statistics.median(xs),
        "max": max(xs),
        "sum": sum(xs),
    }


def cgroup_memory_peak() -> dict[str, Any]:
    """The peak memory of this process's cgroup (the systemd unit), read before the unit is collected."""
    try:
        rel = Path("/proc/self/cgroup").read_text().strip().splitlines()[-1].split("::", 1)[1]
        base = Path("/sys/fs/cgroup") / rel.lstrip("/")
        return {
            "cgroup": rel,
            "memory_peak_bytes": int((base / "memory.peak").read_text().strip()),
            "memory_max": (base / "memory.max").read_text().strip(),
        }
    except Exception as exc:  # noqa: BLE001 - report-only
        return {"unread": type(exc).__name__}


# ============================================================================= live parts

_FILTER = (
    "c.retrievable AND d.status IN ('active', 'degraded') AND NOT c.graphic_dropped"
    " AND c.kind IN ('text', 'table')"
)


def _t_hits_sql(phrase: str) -> str:
    """Leg T's union of legs: the keyword arm's configurations and query-side folds (``build_fts_sql``'s english and
    russian legs; the Han leg when the phrase carries Han; the two Farsi fold legs when it carries an Arabic-block
    code point), the arms' eligibility predicate, graphic-dropped excluded, kinds text and table."""
    from km.retrieval.hybrid import query_carries_arabic, query_carries_han

    exprs = ["websearch_to_tsquery('english', :q)", "websearch_to_tsquery('russian', :q)"]
    if query_carries_han(phrase):
        exprs.append("websearch_to_tsquery('simple', km.han_bigrams(:q))")
    if query_carries_arabic(phrase):
        exprs.append("websearch_to_tsquery('simple', km.fa_fold(km.strip_bidi(:q)))")
        exprs.append("websearch_to_tsquery('simple', km.fa_fold_solid(km.strip_bidi(:q)))")
    legs = [
        "SELECT c.chunk_id, c.doc_id, c.seq, ts_rank_cd(c.tsv, q) AS score"
        "  FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id, " + e + " q"
        f" WHERE numnode(q) > 0 AND c.tsv @@ q AND {_FILTER}"
        for e in exprs
    ]
    return "WITH hits AS (" + " UNION ALL ".join(legs) + ")"


def t_count_sql(phrase: str) -> str:
    return (
        _t_hits_sql(phrase)
        + " SELECT count(*) FROM (SELECT DISTINCT doc_id FROM hits LIMIT :cap1) x"
    )


def t_passages_sql(phrase: str) -> str:
    return (
        _t_hits_sql(phrase)
        + " SELECT chunk_id, doc_id, seq, max(score) AS score FROM hits GROUP BY chunk_id, doc_id, seq"
    )


C_PASSAGES_SQL = (
    "SELECT cl.chunk_id, c.doc_id, c.seq, count(*) AS n_claims"
    "  FROM km.claims cl JOIN km.chunks c ON c.chunk_id = cl.chunk_id"
    "  JOIN km.documents d ON d.doc_id = c.doc_id"
    " WHERE cl.entity_id = ANY(CAST(:ids AS uuid[])) AND cl.superseded_by IS NULL"
    f"   AND {_FILTER}"
    " GROUP BY cl.chunk_id, c.doc_id, c.seq"
)
DOC_META_SQL = (
    "SELECT doc_id, canon_sha256, COALESCE(title, filename) AS label, title IS NOT NULL AS has_title,"
    "       doc_date IS NOT NULL AS has_date, language, source_type::text AS source_type"
    "  FROM km.documents WHERE doc_id = ANY(CAST(:ids AS uuid[]))"
)
STORE_META_SQL = (
    "SELECT count(*) FILTER (WHERE status = 'active') AS active,"
    "       count(*) FILTER (WHERE status = 'active' AND title IS NOT NULL) AS active_title,"
    "       count(*) FILTER (WHERE status = 'active' AND doc_date IS NOT NULL) AS active_date,"
    "       count(*) FILTER (WHERE status IN ('active', 'degraded')) AS eligible,"
    "       count(*) FILTER (WHERE status IN ('active', 'degraded') AND title IS NOT NULL) AS eligible_title,"
    "       count(*) FILTER (WHERE status IN ('active', 'degraded') AND doc_date IS NOT NULL) AS eligible_date"
    "  FROM km.documents"
)
TEXTS_SQL = (
    "SELECT chunk_id, text, language FROM km.chunks WHERE chunk_id = ANY(CAST(:ids AS uuid[]))"
)
SEED_ROWS_SQL = (
    "SELECT e.entity_id, e.status, e.entity_type, e.merged_into IS NOT NULL AS merged,"
    "       (SELECT count(DISTINCT c.doc_id) FROM km.claims c"
    "         WHERE c.entity_id = e.entity_id AND c.superseded_by IS NULL) AS n_docs"
    "  FROM km.entities e WHERE e.entity_id = ANY(CAST(:ids AS uuid[]))"
)


class ProbeRefused(RuntimeError):
    """A guard of the probe failed; the run is NO READING."""


def _ro_txn(engine, expect_db: str, timeout_s: int = 60):  # pragma: no cover - live
    from contextlib import contextmanager

    from d3cap.common import assert_read_only
    from sqlalchemy import text

    @contextmanager
    def cm():
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            assert_read_only(conn, expect_db)
            conn.execute(text(f"SET LOCAL statement_timeout = '{int(timeout_s)}s'"))
            try:
                yield conn
            finally:
                conn.rollback()

    return cm()


def _timed(conn, sql: str, params: Mapping[str, Any], ms: list[float]):  # pragma: no cover - live
    from sqlalchemy import text

    t = time.perf_counter()
    rows = conn.execute(text(sql), dict(params)).all()
    ms.append((time.perf_counter() - t) * 1000.0)
    return rows


def read_gather(
    conn, key: str, phrase: str, ids: Sequence[str], ms: list[float]
) -> Gather:  # pragma: no cover
    n = int(_timed(conn, t_count_sql(phrase), {"q": phrase, "cap1": GATHER_CAP + 1}, ms)[0][0])
    t: dict[str, tuple[str, int, float]] = {}
    c: dict[str, tuple[str, int, int]] = {}
    if n <= GATHER_CAP:
        for r in _timed(conn, t_passages_sql(phrase), {"q": phrase}, ms):
            t[str(r.chunk_id)] = (str(r.doc_id), int(r.seq), float(r.score))
        if ids:
            for r in _timed(conn, C_PASSAGES_SQL, {"ids": list(ids)}, ms):
                c[str(r.chunk_id)] = (str(r.doc_id), int(r.seq), int(r.n_claims))
    return Gather(key=key, t_docs_capped=n, t=t, c=c)


def read_meta(conn, doc_ids: Iterable[str]) -> dict[str, DocMeta]:  # pragma: no cover - live
    from sqlalchemy import text

    ids = sorted(set(doc_ids))
    if not ids:
        return {}
    return {
        str(r.doc_id): DocMeta(
            r.canon_sha256,
            r.label or "",
            bool(r.has_title),
            bool(r.has_date),
            r.language,
            r.source_type,
        )
        for r in conn.execute(text(DOC_META_SQL), {"ids": ids}).all()
    }


def kg_params():  # pragma: no cover - live
    from km.retrieval.kg_match import DEFAULT_PARAMS

    # DESIGN 1.3: no question vector (route_ann off), the fuzzy leg off, both statuses; the bridge is off by NOT
    # passing its argument. Every other constant is the module default (its verdict is recorded, not used).
    return dataclasses.replace(
        DEFAULT_PARAMS, statuses=("active", "provisional"), route_ann=False, fuzzy=False
    )


class Scorer:  # pragma: no cover - live
    """The check's scoring step: ONE ``_rerank_stage`` run per (question, query) batch, cached per (query, chunk)."""

    def __init__(self, llm, toml, ro, expect_db: str, width: int, log: Callable[[str], None]):
        self.llm, self.toml, self.ro, self.expect_db, self.width, self.log = (
            llm,
            toml,
            ro,
            expect_db,
            width,
            log,
        )
        self.cache: dict[tuple[str, str], float] = {}
        self.calls = 0
        self.stamps: list[dict[str, Any]] = []
        self.lock = threading.Lock()

    def _one(self, query: str, qlang: str, cids: list[str]) -> None:
        from uuid import UUID

        from sqlalchemy import text

        from km.retrieval.hybrid import _rerank_stage
        from km.retrieval.types import FusedCandidate

        todo = [c for c in dict.fromkeys(cids) if (query, c) not in self.cache]
        if not todo:
            return
        with _ro_txn(self.ro, self.expect_db) as conn:  # closed before the model call
            rows = conn.execute(text(TEXTS_SQL), {"ids": todo}).all()
        texts = {r.chunk_id: r.text for r in rows}
        langs = {r.chunk_id: r.language for r in rows}
        pool = [FusedCandidate(chunk_id=UUID(c), rrf_score=0.0) for c in todo]
        st = _rerank_stage(self.llm, self.toml, query, qlang, pool, texts, langs)
        with self.lock:
            self.calls += 1
            self.stamps.append(
                {
                    "tau": st.tau,
                    "model_root": (st.rerank_model or {}).get("model_root"),
                    "query_mode": (st.rerank_model or {}).get("query_mode"),
                }
            )
            for r in st.reranked:
                self.cache[(query, str(r.chunk_id))] = float(r.rerank_score)

    def run(self, batches: Sequence[tuple[str, str, list[str]]]) -> None:
        batches = [b for b in batches if b[2]]
        with ThreadPoolExecutor(max_workers=max(1, self.width)) as ex:
            list(ex.map(lambda b: self._one(*b), batches))

    def scores(self, query: str) -> dict[str, float]:
        return {c: s for (q, c), s in self.cache.items() if q == query}


def _questions(pack: Path, registry: Path, seeds: Path) -> list[dict[str, Any]]:
    from km.common.jsonl import read_jsonl

    reg = json.loads(registry.read_text(encoding="utf-8"))["seeds"]
    sd = {r["seed_id"]: r for r in read_jsonl(seeds)}
    out = []
    for r in read_jsonl(pack):
        if r.get("stratum") != "SUBJ":
            continue
        sid = str(r["qid"]).split("-", 1)[1]
        out.append(
            {
                "qid": str(r["qid"]),
                "question": str(r["question"]),
                "language": r.get("language"),
                "seed_entity_id": reg[sid]["entity_id"],
                "seed_subject": sd[sid]["subject"],
            }
        )
    if len(out) != N_EXPECTED or len({q["qid"] for q in out}) != len(out):
        raise ProbeRefused(f"expected {N_EXPECTED} distinct SUBJ questions, got {len(out)}")
    return out


def cmd_run(a: argparse.Namespace) -> int:  # pragma: no cover - live
    from d3cap.common import read_only_engine, require_local_only, sha256_file
    from d3cap.live import (
        _Adapter,
        _drive,
        _effective_cfg,
        _gateway_models,
        _llm,
        _rerank_stamp,
        _stat_delta,
        _table_counts,
    )

    from km.evalx.adapters_live_retrieval import sized_fanout_width
    from km.retrieval.ask import _toml, point_retrieval
    from km.retrieval.kg_match import match_entities, ngrams
    from km.retrieval.pool import pool_identity
    from km.retrieval.qlang import detect_query_language, normalize_query
    from km.retrieval.types import ARM_DENSE_TEXT

    t_start = time.perf_counter()
    run_root = Path(a.run_root).resolve()
    lo = require_local_only(run_root / "local-only" / "t0-rows.jsonl", "rows")
    if lo.exists():
        raise ProbeRefused(f"{lo} exists: a T0 leg is written once (pick a new --run-root)")
    lo.parent.mkdir(parents=True, exist_ok=True)
    ledger = os.environ.get("KM_GATEWAY_LEDGER_DIR", "")
    if "local-only" not in Path(ledger).parts:
        raise ProbeRefused(
            "KM_GATEWAY_LEDGER_DIR must point under a local-only/ directory of the lane"
        )
    log_f = (lo.parent / "t0.log").open("a", encoding="utf-8")
    lk = threading.Lock()

    def log(msg: str) -> None:
        with lk:
            log_f.write(f"{datetime.now(UTC).isoformat()} {msg}\n")
            log_f.flush()

    qs = _questions(Path(a.pack), Path(a.seed_registry), Path(a.seeds))
    llm = _llm()
    ro = read_only_engine()
    cfg = _effective_cfg(ro, a.expect_db)
    toml = _toml(cfg)
    if str(toml.get("system", {}).get("phase")) != "retrieval":
        raise ProbeRefused("[system].phase is not retrieval")
    k, caps, dmode = sized_fanout_width(_Adapter(llm), dict(toml), min(8, a.k))
    k = min(k, 8)
    id0 = {"rerank": _rerank_stamp(llm), "gateway_models": _gateway_models(llm)}
    before = _table_counts(ro, a.expect_db)
    log(f"start t0 n={len(qs)} k={k} caps={caps} dispatcher={dmode}")
    guards: list[str] = []

    # ---- 0. the seed screen (DESIGN 3.2 Set)
    with _ro_txn(ro, a.expect_db) as conn:
        from sqlalchemy import text

        srows = {
            str(r.entity_id): r
            for r in conn.execute(
                text(SEED_ROWS_SQL), {"ids": [q["seed_entity_id"] for q in qs]}
            ).all()
        }
        store = dict(conn.execute(text(STORE_META_SQL)).one()._mapping)
    screen = collections.Counter()
    for q in qs:
        r = srows.get(q["seed_entity_id"])
        if r is None or r.merged:
            screen["missing_or_merged"] += 1
        elif int(r.n_docs) <= 1:
            screen["single_document"] += 1
        elif r.entity_type in DOC_LIKE_TYPES:
            screen["document_like_type"] += 1
        else:
            screen["kept"] += 1
    if screen["kept"] != len(qs):
        guards.append(
            "seed_screen_would_replace"
        )  # T0-NOTES: replacement needs authoring; not done here

    # ---- 1. the capture, once
    def one(q: Mapping[str, Any]) -> dict:
        t = time.perf_counter()
        res, warns = point_retrieval(ro, cfg, llm, q["question"])
        return {
            "qid": q["qid"],
            "outcome": "ok",
            "res": res,
            "warnings": [w.get("kind") for w in warns],
            "wall_s": round(time.perf_counter() - t, 3),
        }

    rows, cap_total_s, peak = _drive(qs, k, one, log)
    caps_by: dict[str, Capture] = {}
    for row in rows:
        if row["outcome"] != "ok":
            guards.append(f"capture_error:{row.get('error_class')}")
            continue
        res = row["res"]
        pool_ids = [str(r.chunk_id) for r in res.reranked]
        fused = {str(f.chunk_id): f for f in res.fused}
        caps_by[row["qid"]] = Capture(
            qid=row["qid"],
            nq=res.normalized_query,
            qlang=res.query_language,
            tau=res.tau,
            root=(res.rerank_model or {}).get("model_root"),
            selected=tuple(str(s.chunk_id) for s in res.selected),
            pool=tuple(pool_ids),
            pool_scores={str(r.chunk_id): float(r.rerank_score) for r in res.reranked},
            dense_pool=frozenset(
                c for c in pool_ids if c in fused and ARM_DENSE_TEXT in fused[c].arm_ranks
            ),
            chunk_doc=(
                {str(c): str(d) for c, (d, _t) in res.pool_docs.items()}
                if res.pool_docs is not None
                else None
            ),
        )
        if res.rerank_query != res.normalized_query:
            guards.append("rerank_query_differs_from_normalized")

    # ---- 2.-3. the name match and the gather reads, per question (one READ ONLY transaction each)
    params = kg_params()
    per_q: dict[str, dict[str, Any]] = {}
    for q in qs:
        cap = caps_by.get(q["qid"])
        if cap is None:
            continue
        ms_match: list[float] = []
        ms_reads: list[float] = []
        with _ro_txn(ro, a.expect_db) as conn:
            t = time.perf_counter()
            matches = match_entities(conn, [cap.nq], None, params)
            ms_match.append((time.perf_counter() - t) * 1000.0)
            names = group_names(matches)
            kept, nested = drop_nested(names)
            ordered = order_names(kept)
            tried, untried = ordered[: DEFAULTS.max_names], ordered[DEFAULTS.max_names :]
            gathers = {
                kk: read_gather(
                    conn,
                    kk,
                    phrase_of(sorted(names[kk]["aliases"])[0]),
                    sorted(names[kk]["group"]),
                    ms_reads,
                )
                for kk in tried
            }
            docs = set()
            for g in gathers.values():
                docs |= set(g.docs())
            meta = read_meta(conn, docs)
            # line (e): the SEED's own stored name, gathered the same way
            skey = name_key(q["seed_subject"])
            smatch = group_names(match_entities(conn, [q["seed_subject"]], None, params))
            sgroup = sorted(smatch[skey]["group"]) if skey in smatch else [q["seed_entity_id"]]
            sg = read_gather(conn, skey, phrase_of(q["seed_subject"]), sgroup, [])
        qgrams = {name_key(x) for x in ngrams(cap.nq)}
        per_q[q["qid"]] = {
            "names": names,
            "nested": nested,
            "tried": tried,
            "untried": untried,
            "gathers": gathers,
            "meta": meta,
            "seed_key": skey,
            "seed_gather_docs": sg.n_docs(),
            "seed_group_found": skey in smatch,
            "names_not_in_question": sum(1 for kk in names if kk not in qgrams),
            "qgram_keys": qgrams,
            "ms_match": sum(ms_match),
            "ms_reads": ms_reads,
        }
        log(
            f"reads {q['qid']} names={len(names)} tried={len(tried)} ms={sum(ms_match) + sum(ms_reads):.0f}"
        )

    scorer = Scorer(llm, toml, ro, a.expect_db, k, log)

    def evaluate(
        p: Params, query_of: Callable[[str, Mapping[str, Any]], tuple[str, str]] | None = None
    ):
        plans = {
            qid: plan_question(caps_by[qid], d["gathers"], d["tried"], d["meta"], p)
            for qid, d in per_q.items()
        }
        batches = []
        for qid, pl in plans.items():
            if "check_pool" in pl:
                qq, ql = query_of(qid, pl) if query_of else (caps_by[qid].nq, caps_by[qid].qlang)
                pl["_query"] = (qq, ql)
                batches.append((qq, ql, [c for cs in pl["check_pool"].values() for c in cs]))
        scorer.run(batches)
        out = {}
        for qid, pl in plans.items():
            qq = pl.get("_query", (caps_by[qid].nq, ""))[0]
            out[qid] = finish_question(pl, scorer.scores(qq), caps_by[qid].tau, p)
            out[qid].pop("_query", None)
        return out

    def known_worse(p: Params, res: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
        anchored = [
            qid for qid, r in res.items() if r.get("anchor") and r["shape"] in ("empty", "thin")
        ]
        pairs = derangement(anchored, {qid: res[qid]["anchor"] for qid in anchored})
        batches, pools = [], {}
        for rq, dq in pairs.items():
            g = per_q[dq]["gathers"][res[dq]["anchor"]]
            cands = candidates(g, per_q[dq]["meta"], p.check_candidates)[0]
            pools[rq] = check_pool(g, cands, caps_by[rq].pool, p.check_passages_per_doc)
            batches.append(
                (caps_by[rq].nq, caps_by[rq].qlang, [c for cs in pools[rq].values() for c in cs])
            )
        scorer.run(batches)
        reach_kw = 0
        real_on_pairs = 0
        for rq in pairs:
            tau = caps_by[rq].tau
            n = (
                len(listable(pools[rq], scorer.scores(caps_by[rq].nq), tau))
                if tau is not None
                else 0
            )
            reach_kw += int(n >= p.min_facets)
            real_on_pairs += int(bool(res[rq].get("reach")))
        return {
            "pairs": len(pairs),
            "reach_known_worse": reach_kw,
            "reach_real_on_same_questions": real_on_pairs,
            "under_bar": reach_kw < BAR,
            "vacuous": len(pairs) < BAR,
        }

    # ---- 4.-5. the readings, in the registered order; stop at the first that passes (DESIGN 1.7)
    readings_out: list[dict[str, Any]] = []
    detail: dict[str, dict[str, Any]] = {}
    for name, p in READINGS:
        res = evaluate(p)
        detail[name] = res
        kw = known_worse(p, res)
        reach = sum(1 for r in res.values() if r.get("reach"))
        readings_out.append(
            {"name": name, "params": dataclasses.asdict(p), "reach": reach, "known_worse": kw}
        )
        log(f"reading {name} reach={reach} known_worse={kw}")
        if reach >= BAR:
            break

    # ---- C3 known-good (reading-independent): the documents of each question's own selected passages, with those
    # passages, the pooled-passage exclusion bypassed for this run only
    kg_batches, kg_pools = [], {}
    for qid, cap in caps_by.items():
        if not cap.selected or cap.chunk_doc is None:
            continue
        pools: dict[str, list[str]] = collections.defaultdict(list)
        for c in cap.selected:
            pools[cap.chunk_doc[c]].append(c)
        kg_pools[qid] = dict(pools)
        kg_batches.append((cap.nq, cap.qlang, list(cap.selected)))
    scorer.run(kg_batches)
    kg_docs = kg_list = 0
    kg_min_margin = None
    for qid, pools in kg_pools.items():
        cap = caps_by[qid]
        sc = scorer.scores(cap.nq)
        assert cap.tau is not None
        kg_docs += len(pools)
        kg_list += len(listable(pools, sc, cap.tau))
        m = min(max(sc[c] for c in cs) - cap.tau for cs in pools.values())
        kg_min_margin = m if kg_min_margin is None else min(kg_min_margin, m)
    known_good = {
        "questions": len(kg_pools),
        "documents": kg_docs,
        "listable": kg_list,
        "pass": kg_docs > 0 and kg_list == kg_docs,
        "min_best_minus_tau": None if kg_min_margin is None else round(kg_min_margin, 4),
        "bypass_marked": "C3 known-good: the rule that leaves out pooled passages is BYPASSED for this run only",
    }

    # ---- line (h), REPORT-ONLY (input to Q4): the defaults' line (c) with the check's query replaced by the template
    def h_query(qid: str, pl: Mapping[str, Any]) -> tuple[str, str]:
        label = sorted(per_q[qid]["names"][pl["anchor"]]["aliases"])[0]
        qq = normalize_query(TEMPLATE_H.format(name=label))
        return qq, detect_query_language(qq)

    res_h = evaluate(DEFAULTS, h_query)
    reach_h = sum(1 for r in res_h.values() if r.get("reach"))

    id1 = {"rerank": _rerank_stamp(llm), "gateway_models": _gateway_models(llm)}
    time.sleep(2.0)
    after = _table_counts(ro, a.expect_db)
    roots = {s["model_root"] for s in scorer.stamps} | {c.root for c in caps_by.values()}
    taus = {s["tau"] for s in scorer.stamps} | {
        c.tau for c in caps_by.values() if c.tau is not None
    }
    if id0 != id1:
        guards.append("identity_changed")
    if len(roots - {None}) != 1 or len(taus) != 1:
        guards.append("check_root_or_tau_differs_from_parent")
    if len(caps_by) != len(qs):
        guards.append("capture_incomplete")
    c3_sep = known_good["pass"] and all(r["known_worse"]["under_bar"] for r in readings_out)
    verdict = c0_verdict(readings_out, c3_sep, not guards)

    counts = build_counts(
        qs,
        caps_by,
        per_q,
        detail,
        readings_out,
        known_good,
        res_h,
        reach_h,
        screen,
        store,
        verdict,
        guards,
    )
    counts["run"] = {
        "tool": TOOL_VERSION,
        "at": datetime.now(UTC).isoformat(),
        "expect_db": a.expect_db,
        "pack_sha256": sha256_file(Path(a.pack)),
        "seed_registry_sha256": sha256_file(Path(a.seed_registry)),
        "seeds_sha256": sha256_file(Path(a.seeds)),
        "km_toml": pool_identity(dict(toml)),
        "width": {"k": k, "caps": caps, "dispatcher_mode": dmode, "capture_peak_in_flight": peak},
        "capture_wall_s": round(cap_total_s, 1),
        "rerank_runs": scorer.calls,
        "identity_start": id0,
        "identity_end": id1,
        "identity_changed": id0 != id1,
        "check_roots": sorted(r for r in roots if r),
        "check_taus": sorted(taus),
        "writes_report_only": _stat_delta(before, after),
        "wall_s": round(time.perf_counter() - t_start, 1),
        "memory": cgroup_memory_peak(),
    }
    # text-bearing rows: local-only
    local_rows = []
    for q in qs:
        qid = q["qid"]
        d = per_q.get(qid, {})
        local_rows.append(
            {
                "qid": qid,
                "question": q["question"],
                "seed_subject": q["seed_subject"],
                "names": {kk: sorted(v["aliases"]) for kk, v in d.get("names", {}).items()},
                "tried": d.get("tried"),
                "readings": {n: _jsonable(detail[n].get(qid, {})) for n in detail},
                "line_h": _jsonable(res_h.get(qid, {})),
                "labels": {doc: m.label for doc, m in d.get("meta", {}).items()},
            }
        )
    with lo.open("w", encoding="utf-8") as f:
        for r in local_rows:
            f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
    (run_root / "t0-counts.json").write_text(
        json.dumps(counts, indent=1, sort_keys=True, default=str) + "\n"
    )
    (run_root / "T0-COUNTS.txt").write_text(render(counts))
    print(
        json.dumps(
            {"verdict": verdict, "readings": [(r["name"], r["reach"]) for r in readings_out]}
        )
    )
    return 0 if verdict["verdict"] != "NO READING" else 3


def _jsonable(x: Any) -> Any:
    if isinstance(x, dict):
        return {str(k): _jsonable(v) for k, v in x.items()}
    if isinstance(x, list | tuple | set | frozenset):
        return [_jsonable(v) for v in x]
    return x


def build_counts(
    qs,
    caps_by,
    per_q,
    detail,
    readings_out,
    known_good,
    res_h,
    reach_h,
    screen,
    store,
    verdict,
    guards,
) -> dict[str, Any]:
    """Counts only (no text, no names, no labels)."""
    d0 = detail["defaults"]
    thin_empty = [qid for qid, r in d0.items() if r["shape"] in ("empty", "thin")]
    anchored = [qid for qid in thin_empty if d0[qid].get("anchor")]
    stops = collections.Counter(r.get("stop", "reach") for r in d0.values())
    # line (f): the main anchors' gathers
    gs = [per_q[qid]["gathers"][d0[qid]["anchor"]] for qid in anchored]
    legs = [g.leg_split() for g in gs]
    # line (g): metadata of the main anchors' gathers and of the listed documents
    lang: collections.Counter[str] = collections.Counter()
    srct: collections.Counter[str] = collections.Counter()
    langs_per, srct_per = [], []
    for qid, g in zip(anchored, gs, strict=True):
        meta = per_q[qid]["meta"]
        ds = list(g.docs())
        lang.update(str(meta[x].language) for x in ds if x in meta)
        srct.update(str(meta[x].source_type) for x in ds if x in meta)
        langs_per.append(len({meta[x].language for x in ds if x in meta}))
        srct_per.append(len({meta[x].source_type for x in ds if x in meta}))
    listed = [(qid, doc) for qid, r in d0.items() for doc in r.get("listable", [])]
    listed_title = sum(1 for qid, doc in listed if per_q[qid]["meta"][doc].has_title)
    listed_date = sum(1 for qid, doc in listed if per_q[qid]["meta"][doc].has_date)
    cand = [(qid, doc) for qid, r in d0.items() for doc in r.get("candidates", [])]
    cand_title = sum(1 for qid, doc in cand if per_q[qid]["meta"][doc].has_title)
    ms_tot = [d["ms_match"] + sum(d["ms_reads"]) for d in per_q.values()]
    ms_max_stmt = [max(d["ms_reads"], default=0.0) for d in per_q.values()]
    seeds_gather = [per_q[q["qid"]]["seed_gather_docs"] for q in qs if q["qid"] in per_q]
    return {
        "verdict": verdict,
        "guards_failed": guards,
        "bar": BAR,
        "n_questions": len(qs),
        "seed_screen": dict(screen),
        "seeds_replaced": 0,
        "readings": readings_out,
        "line_a_thin_or_empty": {
            "thin_or_empty": len(thin_empty),
            "empty": sum(1 for qid in thin_empty if d0[qid]["shape"] == "empty"),
            "thin": sum(1 for qid in thin_empty if d0[qid]["shape"] == "thin"),
            "none": sum(1 for r in d0.values() if r["shape"] == "none"),
            "unread": sum(1 for r in d0.values() if r["shape"] == "unread"),
        },
        "line_b_main_anchor": {
            "anchored": len(anchored),
            "via_a1": sum(1 for qid in anchored if d0[qid]["anchor_via"] == "a1"),
            "via_a2": sum(1 for qid in anchored if d0[qid]["anchor_via"] == "a2"),
        },
        "line_c_pre_scope_reach_defaults": sum(1 for r in d0.values() if r.get("reach")),
        "stop_reasons_defaults": dict(stops),
        "listable_per_checked_question": dist(
            [len(r["listable"]) for r in d0.values() if "listable" in r]
        ),
        "passages_checked_per_question": dist(
            [r["passages_checked"] for r in d0.values() if "passages_checked" in r]
        ),
        "candidates_per_checked_question": dist(
            [len(r["candidates"]) for r in d0.values() if "candidates" in r]
        ),
        "line_d_cap_cut_above_floor": sum(1 for c in caps_by.values() if c.cap_cut()),
        "line_e_seed_gather_over_cap": {
            str(v): sum(1 for x in seeds_gather if x > v) for v in ANCHOR_MAX_DOCS_RANGE
        },
        "line_e_seed_name_group_found_by_match": sum(
            1 for q in qs if q["qid"] in per_q and per_q[q["qid"]]["seed_group_found"]
        ),
        "line_e_seed_gather_docs": dist(seeds_gather),
        "line_f_main_anchor_gather": {
            "docs": dist([g.n_docs() for g in gs]),
            "docs_t_only": dist([x["t_only"] for x in legs]),
            "docs_c_only": dist([x["c_only"] for x in legs]),
            "docs_both": dist([x["both"] for x in legs]),
            "duplicates_collapsed": dist([d0[qid]["dropped_duplicate"] for qid in anchored]),
        },
        "line_g_metadata": {
            "store": store,
            "listed_documents_defaults": len(listed),
            "listed_with_title": listed_title,
            "listed_label_is_file_name": len(listed) - listed_title,
            "listed_with_date": listed_date,
            "checked_candidates_defaults": len(cand),
            "checked_candidates_with_title": cand_title,
            "gather_languages": dict(lang),
            "gather_source_types": dict(srct),
            "distinct_languages_per_gather": dist(langs_per),
            "distinct_source_types_per_gather": dist(srct_per),
            "gathers_above_max_facets": sum(1 for g in gs if g.n_docs() > DEFAULTS.max_facets),
        },
        "line_h_report_only_template_query_reach": reach_h,
        "c3_known_good": known_good,
        "report_names": {
            "names_matched_total": sum(len(d["names"]) for d in per_q.values()),
            "names_nested_dropped_total": sum(len(d["nested"]) for d in per_q.values()),
            "names_untried_total": sum(len(d["untried"]) for d in per_q.values()),
            "questions_with_a_name_not_in_question_ngrams": sum(
                1 for d in per_q.values() if d["names_not_in_question"]
            ),
            "names_not_in_question_ngrams_total": sum(
                d["names_not_in_question"] for d in per_q.values()
            ),
            "main_anchor_not_in_question_ngrams": sum(
                1 for qid in anchored if d0[qid]["anchor"] not in per_q[qid]["qgram_keys"]
            ),
            "main_anchor_equals_seed_name_report_only": sum(
                1 for qid in anchored if d0[qid]["anchor"] == per_q[qid]["seed_key"]
            ),
            "f3_failed_but_other_eligible_name_passes_f3": sum(
                1 for r in d0.values() if r.get("other_name_passes_f3")
            ),
        },
        "report_read_cost": {
            "per_question_total_ms": dist([round(x) for x in ms_tot]),
            "over_read_budget_ms": sum(1 for x in ms_tot if x > READ_BUDGET_MS),
            "max_statement_ms": dist([round(x) for x in ms_max_stmt]),
            "over_read_timeout_ms_any_statement": sum(
                1 for x in ms_max_stmt if x > READ_TIMEOUT_MS
            ),
        },
    }


def render(c: Mapping[str, Any]) -> str:
    """The committed counts, one line each (no text)."""
    L = [
        "T0 REACH PROBE — DESIGN-GN-r2 section 3.2 (lane s145-gn). COUNTS ONLY; report-only; read-only on km.",
        f"VERDICT (C0): {c['verdict']['verdict']}  reading taken: {c['verdict']['taken']}  bar: pre-scope reach >= "
        f"{c['bar']} of {c['n_questions']}",
        f"guards failed: {c['guards_failed'] or 'none'}",
        f"seed screen: {c['seed_screen']}  replaced: {c['seeds_replaced']}",
        "READINGS (DESIGN 1.7 order; stop at the first that passes):",
    ]
    for r in c["readings"]:
        kw = r["known_worse"]
        L.append(
            f"  {r['name']:<26} pre-scope reach {r['reach']:>2}/{c['n_questions']}  | C3 known-worse: pairs "
            f"{kw['pairs']}, reach {kw['reach_known_worse']} (real on the same questions "
            f"{kw['reach_real_on_same_questions']}), under bar {kw['under_bar']}, vacuous {kw['vacuous']}"
        )
    a = c["line_a_thin_or_empty"]
    b = c["line_b_main_anchor"]
    L += [
        "LINES AT THE DEFAULTS:",
        f"  (a) THIN or EMPTY {a['thin_or_empty']} (empty {a['empty']}, thin {a['thin']}); none {a['none']}; "
        f"unread {a['unread']}",
        f"  (b) of those, with a main anchor {b['anchored']} (A1 {b['via_a1']}, A2 {b['via_a2']})",
        f"  (c) of those, with >= min_facets listable documents: PRE-SCOPE REACH "
        f"{c['line_c_pre_scope_reach_defaults']}",
        f"      stop reasons: {c['stop_reasons_defaults']}",
        f"      listable per checked question: {c['listable_per_checked_question']}",
        f"      candidates per checked question: {c['candidates_per_checked_question']}",
        f"      passages checked per question: {c['passages_checked_per_question']}",
        f"  (d) passage cap cut a pooled passage above the floor: {c['line_d_cap_cut_above_floor']}",
        f"  (e) seeds whose own name's gather exceeds anchor_max_docs: {c['line_e_seed_gather_over_cap']}; "
        f"seed gather docs {c['line_e_seed_gather_docs']}; seed name group found by the match "
        f"{c['line_e_seed_name_group_found_by_match']}",
        f"  (f) main-anchor gathers: {c['line_f_main_anchor_gather']}",
        f"  (g) metadata: {c['line_g_metadata']}",
        f"  (h) REPORT-ONLY, input to Q4: pre-scope reach with the template query about the name: "
        f"{c['line_h_report_only_template_query_reach']}",
        f"C3 known-good: {c['c3_known_good']}",
        f"report, names: {c['report_names']}",
        f"report, read cost (DESIGN 1.4 guards NOT applied in T0; see T0-NOTES): {c['report_read_cost']}",
    ]
    if "run" in c:
        r = c["run"]
        L += [
            f"run: tool {r['tool']} at {r['at']} db {r['expect_db']} wall {r['wall_s']} s; capture {r['capture_wall_s']} s; "
            f"width {r['width']}; rerank runs {r['rerank_runs']}",
            f"identity: start {r['identity_start']['rerank']}; changed {r['identity_changed']}; check roots "
            f"{r['check_roots']}; taus {r['check_taus']}",
            f"inputs: pack {r['pack_sha256']} registry {r['seed_registry_sha256']} seeds {r['seeds_sha256']} "
            f"km.toml {r['km_toml']}",
            f"memory: {r['memory']}",
            f"writes (report-only, other sessions write too): {r['writes_report_only']}",
        ]
    return "\n".join(L) + "\n"


def leg_language_table(
    g: Gather, meta: Mapping[str, DocMeta], docs: Iterable[str] | None = None
) -> dict[str, dict[str, int]]:
    """Section 4 / limit L7: documents of a gather by leg (t_only / c_only / both) and document language."""
    dt = {v[0] for v in g.t.values()}
    dc = {v[0] for v in g.c.values()}
    keep = set(docs) if docs is not None else dt | dc
    out: dict[str, dict[str, int]] = {}
    for d in sorted(keep):
        leg = "both" if d in dt and d in dc else ("t_only" if d in dt else "c_only")
        lang = str(meta[d].language) if d in meta else "unread"
        row = out.setdefault(lang, {"t_only": 0, "c_only": 0, "both": 0})
        row[leg] += 1
    return out


def _sum_tables(tables: Iterable[Mapping[str, Mapping[str, int]]]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for t in tables:
        for lang, row in t.items():
            acc = out.setdefault(lang, {"t_only": 0, "c_only": 0, "both": 0})
            for k, v in row.items():
                acc[k] += v
    return dict(sorted(out.items()))


def cmd_legs(a: argparse.Namespace) -> int:  # pragma: no cover - live
    """ADDENDUM to a finished run (no capture, no model call): re-read the recorded main anchors' gathers at the
    defaults and print them by leg x document language, for the gathered and for the listed documents; guard that
    each re-read document count equals the run's; rider: the share of each seed's registry passage documents found
    in its seed-name gather."""
    from d3cap.common import read_only_engine

    from km.common.jsonl import read_jsonl
    from km.retrieval.kg_match import match_entities
    from km.retrieval.qlang import normalize_query

    run_root = Path(a.run_root).resolve()
    rows = list(read_jsonl(run_root / "local-only" / "t0-rows.jsonl"))
    reg = json.loads(Path(a.seed_registry).read_text(encoding="utf-8"))["seeds"]
    ro = read_only_engine()
    params = kg_params()
    gathered, listed = [], []
    mismatch = 0
    seed_share: list[tuple[int, int]] = []
    with _ro_txn(ro, a.expect_db) as conn:
        for r in rows:
            d0 = r["readings"]["defaults"]
            sid = r["qid"].split("-", 1)[1]
            skey = name_key(r["seed_subject"])
            sm = group_names(match_entities(conn, [r["seed_subject"]], None, params))
            sgroup = sorted(sm[skey]["group"]) if skey in sm else [reg[sid]["entity_id"]]
            sg = read_gather(conn, skey, phrase_of(r["seed_subject"]), sgroup, [])
            want = set(reg[sid]["passage_doc_ids"])
            seed_share.append((len(want & set(sg.docs())), len(want)))
            if not d0.get("anchor"):
                continue
            key = d0["anchor"]
            names = group_names(
                match_entities(conn, [normalize_query(r["question"])], None, params)
            )
            g = read_gather(
                conn,
                key,
                phrase_of(sorted(names[key]["aliases"])[0]),
                sorted(names[key]["group"]),
                [],
            )
            if g.n_docs() != d0["anchor_n_docs"]:
                mismatch += 1
            meta = read_meta(conn, g.docs())
            gathered.append(leg_language_table(g, meta))
            if d0.get("listable"):
                listed.append(leg_language_table(g, meta, d0["listable"]))
    out = {
        "addendum": "leg x document language (DESIGN section 4, limit L7); defaults; no capture, no model call",
        "anchors_reread": len(gathered),
        "doc_count_mismatch_vs_run": mismatch,
        "gathered_by_language_and_leg": _sum_tables(gathered),
        "listed_by_language_and_leg": _sum_tables(listed),
        "rider_seed_passage_docs_in_seed_gather": {
            "found": sum(f for f, _ in seed_share),
            "of": sum(n for _, n in seed_share),
            "seeds_with_all_found": sum(1 for f, n in seed_share if f == n),
            "seeds": len(seed_share),
        },
        "at": datetime.now(UTC).isoformat(),
    }
    (run_root / "t0-legs.json").write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")
    print(json.dumps(out, sort_keys=True))
    return 0 if mismatch == 0 else 3


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - live
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--run-root", required=True)
    r.add_argument("--expect-db", required=True)
    r.add_argument("--pack", required=True)
    r.add_argument("--seed-registry", required=True)
    r.add_argument("--seeds", required=True)
    r.add_argument("--k", type=int, default=8, help="width, at most 8 (D-1070)")
    lg = sub.add_parser(
        "legs", help="addendum: leg x language of the recorded main anchors (no model call)"
    )
    lg.add_argument("--run-root", required=True)
    lg.add_argument("--expect-db", required=True)
    lg.add_argument("--seed-registry", required=True)
    a = ap.parse_args(argv)
    try:
        return cmd_run(a) if a.cmd == "run" else cmd_legs(a)
    except ProbeRefused as exc:
        print(f"gn.reach_probe: REFUSED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
