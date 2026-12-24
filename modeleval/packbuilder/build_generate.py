"""The km-generate pack builder (plan Rev 2 §4.4 page probe, §5 waves W-G1 / W-C / W-G2; DESIGN §5.2).

Stages (each a CLI subcommand; every text-bearing file goes under ``local-only/``, every committed file is
counts-only):

* ``probe``      — the evidence pools per (language, topic) of WHOLE documents, the pages whose cited claims
                   fall in pool documents, and the PAGE PROBE (counts) -> ``lanes/L3b/page-probe.json``.
* ``render-g1``  — draws the authoring SEEDS (point / synthesis / unanswerable / cross-lingual, with the ~30 %
                   over-draw) and renders byte-budgeted W-G1 shards: one render + one prompt file per shard
                   (``kmeval-author-opus``), outputs expected under ``local-only/L3b/out/G1/``.
* ``validate-g1``— checks every authored record by code (schema, verbatim + unique anchors, checklist bounds,
                   family rule, question language) and writes the G1 items (``g1-items.jsonl``) + counts.
* ``contexts``   — the W-C live leg (R-139-5): question embeddings + one km-rerank call per item via the
gateway,
                   ``contexts.build_context`` per item, pages for synthesis items -> ``contexts.jsonl`` +
                   counts.
* ``render-g2``  — the W-G2 audit shards (``kmeval-reconcile-fable``): question + checklist + frozen context.
* ``finalize``   — applies keep / fix / drop, re-validates, fills the per-language quotas and writes the
                   ``GenerateItem`` list + the counts-only C2 report.

Determinism: every ordering is a sort by ``sha256(seed | key)``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import tomllib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from packbuilder.contexts import (
    PoolChunk,
    Reranker,
    RetrievalPool,
    RetrievalSettings,
    block_records,
    build_context,
)
from packbuilder.select import (
    ELIGIBLE_KINDS,
    LANGUAGES,
    TOPIC_ORDER,
    _on_ocr_page,  # pyright: ignore[reportPrivateUsage]
    boilerplate_score,
    largest_remainder,
)
from packbuilder.validate_gold import Report, check_anchor, check_completeness, read_jsonl

MODELEVAL = Path(__file__).resolve().parents[1]
REPO = MODELEVAL.parent
MAIN = Path("/home/user/source/agentkm")
LOCAL_ROOT = MAIN / "modeleval/packs/local-only"
DEFAULT_BUNDLE = LOCAL_ROOT / "source-bundle-83bb3a2e"
DEFAULT_EMBEDDINGS = LOCAL_ROOT / "source-staging/clone/embeddings"
DEFAULT_LOCAL = LOCAL_ROOT / "L3b"
DEFAULT_CANDIDATES = REPO / "eval/reports/session-139/model-eval/lanes/L2-corpus/corpus-candidates.json"
REPORT_DIR = REPO / "eval/reports/session-139/model-eval/lanes/L3b"
PROMPTS = Path(__file__).resolve().parent / "prompts"
G1_RULES = PROMPTS / "generate_questions_v1.md"
G2_RULES = PROMPTS / "generate_audit_v1.md"

SEED = "kmeval-generate-v1"
FAMILIES = ("point", "synthesis", "unanswerable", "cross")
QUOTAS: dict[str, int] = {"point": 10, "synthesis": 10, "unanswerable": 6, "cross": 4}
OVERDRAW = 0.30
SPLIT = {"hydro": 0.35, "seismo": 0.20, "software": 0.45}
#: Checklist size per family. synthesis = the claimvalue rule (3-8, facts from >= 3 families); a point /
#: cross-lingual item is a one-document exact answer, so its checklist is 2-5 facts and the family rule is
#: moot.
CHECKLIST_BOUNDS: dict[str, tuple[int, int]] = {"point": (2, 5), "cross": (2, 5), "synthesis": (3, 8)}
MIN_FAMILIES: dict[str, int] = {"point": 1, "cross": 1, "synthesis": 3}
LIVE_STATUSES = frozenset({"active", "degraded"})  # hybrid._ELIGIBLE: d.status IN ('active', 'degraded')
MIN_EVIDENCE_TOKENS = 60
MIN_QUOTE_CHARS = 4
MAX_QUESTION_CHARS = 400
MAX_PAGES = 5
MAX_PAGE_CHARS = 20_000  # page markdown p95 is ~2.8k chars; the few >20k pages would crowd the window
SHARD_BYTE_BUDGET = 580_000  # gradekit shard_budget.BYTE_BUDGET (lines + prompt)
SHARD_MAX_UNITS_G1 = 12
SHARD_MAX_UNITS_G2 = 10
UNANSWERABLE_CLASSES = (
    "value-not-stated",
    "entity-not-covered",
    "time-or-version-not-covered",
    "comparison-not-supported",
    "cause-or-mechanism-not-stated",
)
REFUSAL_CLASSES = (
    "no_question_possible",
    "not_one_subject",
    "copies_only",
    "insufficient_facts",
    "boilerplate",
)
AUDIT_DECISIONS = ("keep", "fix", "drop")
AUDIT_REASONS = {
    "keep": ("ok",),
    "fix": ("question-unnatural", "statement-inaccurate", "fact-unfair", "fact-redundant"),
    "drop": (
        "answerable-from-context",
        "checklist-unanchored",
        "checklist-unfair",
        "question-unnatural",
        "question-leaks-answer",
        "question-wrong-language",
        "evidence-insufficient",
        "other",
    ),
}
EMBED_ALIAS = "km-embed-text-retrieval"
RERANK_ALIAS = "km-rerank"
MAX_EMBED_TEXTS = 570  # R-139-5 remainder (~2,000 approved; 1,427 used by the dedup screen)
MAX_RERANK_CALLS = 100  # R-139-5
FANOUT = 8

#: Pack-level deviations this builder adds to DESIGN §4.4 (ids are referenced from items' ``deviations``).
CONTEXT_DEVIATIONS: dict[str, str] = {
    "D4": "gold evidence chunks forced into the frozen context (bypassing tau and rerank_keep_top)",
    "D6": "unanswerable items are topic-adjacent only; a context with < 3 organic tau-passing chunks "
    "gets its seed passages forced in (recorded d6-short)",
    "D-ctx-corpus": "retrieval runs over the eval corpus pool (item language; + question language for "
    "cross-lingual items), never the whole store",
    "D-ctx-fts-bm25": "the FTS arm is BM25 over the pool (english/russian word stems + Han bigrams), "
    "standing in for Postgres websearch_to_tsquery and for the live LLM-keyword leg (keyword_mode llm_terms)",
    "D-ctx-novisual": "the dense visual arm is empty (embedding_v not exported)",
    "D-ctx-pages-by-citation": "synthesis pages = published pages citing the item's evidence documents "
    "ranked by question BM25 over title + markdown, pages > 20k chars excluded (production matches "
    "pages by page-embedding ANN + entity matches)",
    "D-chunks-only": "synthesis item with no eligible page: chunks-only synthesis",
}


def _h(seed: str, *parts: object) -> str:
    return hashlib.sha256("|".join([seed, *map(str, parts)]).encode()).hexdigest()


def _jsonl(path: Path) -> Iterator[dict[str, Any]]:
    with Path(path).open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


def _write_jsonl(path: Path, rows: Iterable[Mapping[str, Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
            n += 1
    return n


def _local_only(p: Path) -> Path:
    if "local-only" not in Path(p).resolve().parts:
        raise ValueError(f"{p}: text-bearing output must be under a local-only/ directory")
    return p


def _write_counts(path: Path, obj: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


# ============================================================================================ the corpus


@dataclass
class Corpus:
    docs: dict[str, dict[str, Any]]  # doc_sha256 -> merged candidate + bundle doc row (+ "family")
    chunks: dict[str, list[dict[str, Any]]]  # doc_sha256 -> chunks in seq order
    pages: list[dict[str, Any]] = field(default_factory=list)
    titles: dict[str, str] = field(default_factory=dict)  # doc_id -> composer doc_title

    def title(self, sha: str) -> str:
        d = self.docs[sha]
        return self.titles.get(d["doc_id"]) or str(d.get("filename") or d.get("name") or "")


def load_corpus(
    bundle: Path,
    candidates: Path,
    *,
    load_pages: bool = True,
    titles: Path | None = None,
) -> Corpus:
    """The generate eval corpus: pack-topic (hydro / seismo / software) corpus CANDIDATES in en/ru/zh (each
    the
    kept member of its exclusion group), joined to the bundle's docs; every chunk of those docs; the pages
    citing at least one of them."""
    cand = json.loads(Path(candidates).read_text(encoding="utf-8"))["docs"]
    keep = {
        d["doc_sha256"]: d
        for d in cand
        if d.get("candidate") and d.get("topic") in TOPIC_ORDER and d.get("language") in LANGUAGES
    }
    clone = Path(bundle) / "clone"
    docs: dict[str, dict[str, Any]] = {}
    for b in _jsonl(clone / "docs.jsonl"):
        s = b["sha256"]
        if s in keep:
            c = keep[s]
            docs[s] = {
                **b,
                "doc_sha256": s,
                "topic": c["topic"],
                "language": c["language"],
                "group": c.get("group"),
                "flags": c.get("flags") or {},
                "candidate": True,
                "name": c.get("name"),
                "family": f"fam:{c['group']}" if c.get("group") else f"fam:{s[:12]}",
            }
    chunks: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in _jsonl(clone / "chunks.jsonl"):
        if c["doc_sha256"] in docs:
            chunks[c["doc_sha256"]].append(c)
    for v in chunks.values():
        v.sort(key=lambda c: c["seq"])
    pages: list[dict[str, Any]] = []
    if load_pages:
        for p in _jsonl(clone / "pages.jsonl"):
            cited = p["cited_doc_sha256s"]
            if any(s in docs for s in cited):
                pages.append(p)
    tmap: dict[str, str] = {}
    tp = titles if titles is not None else DEFAULT_EMBEDDINGS / "doc_titles.json"
    if tp.is_file():
        tmap = json.loads(tp.read_text(encoding="utf-8"))
    return Corpus(docs=docs, chunks=dict(chunks), pages=pages, titles=tmap)


def doc_live(d: Mapping[str, Any]) -> bool:
    return d.get("status") in LIVE_STATUSES


def universe_chunks(corpus: Corpus, languages: Iterable[str] = LANGUAGES) -> list[dict[str, Any]]:
    """Every chunk production's retrieval could return from the eval corpus (``hybrid._ELIGIBLE``:
    ``c.retrievable AND d.status IN ('active','degraded')``), any kind, in the given doc languages."""
    langs = set(languages)
    out: list[dict[str, Any]] = []
    for s in sorted(corpus.chunks):
        d = corpus.docs[s]
        if d["language"] in langs and doc_live(d):
            out.extend(c for c in corpus.chunks[s] if c["retrievable"])
    return out


def evidence_ok(c: Mapping[str, Any], d: Mapping[str, Any]) -> bool:
    """A chunk an author may quote: text/table, retrievable, not quoted, the doc's own language, not on an
    OCR-routed page, >= 60 tokens, not boilerplate-like (select.boilerplate_score < 0.5)."""
    return (
        doc_live(d)
        and c["kind"] in ELIGIBLE_KINDS
        and c["retrievable"]
        and not c["quoted"]
        and c["language"] == d["language"]
        and not _on_ocr_page(c, d)
        and int(c["token_count"] or 0) >= MIN_EVIDENCE_TOKENS
        and boilerplate_score(str(c["text"])) < 0.5
    )


def evidence_pools(corpus: Corpus, *, seed: str = SEED, min_chunks: int = 3) -> dict[str, list[str]]:
    """``"<lang>/<topic>"`` -> doc shas (seeded order) with >= ``min_chunks`` evidence chunks."""
    out: dict[str, list[str]] = {}
    for lg in LANGUAGES:
        for t in TOPIC_ORDER:
            members = [
                s
                for s, d in corpus.docs.items()
                if d["language"] == lg
                and d["topic"] == t
                and sum(1 for c in corpus.chunks.get(s, []) if evidence_ok(c, d)) >= min_chunks
            ]
            out[f"{lg}/{t}"] = sorted(members, key=lambda s: _h(seed, "pool", lg, t, s))
    return out


# ============================================================================================ pages


def page_index(corpus: Corpus) -> dict[str, list[dict[str, Any]]]:
    """doc sha -> the pages citing it, each tagged ``strict`` (every cited doc is in the eval corpus)."""
    idx: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for p in corpus.pages:
        cited = p["cited_doc_sha256s"]
        strict = all(s in corpus.docs for s in cited)
        for s in cited:
            if s in corpus.docs:
                idx[s].append({**p, "strict": strict})
    return dict(idx)


def pages_for_docs(
    idx: Mapping[str, list[dict[str, Any]]],
    doc_shas: Sequence[str],
    *,
    question: str | None = None,
    max_pages: int = MAX_PAGES,
    max_chars: int = MAX_PAGE_CHARS,
) -> list[dict[str, Any]]:
    """The frozen pages of a synthesis item (deviation D-ctx-pages-by-citation). Candidates: published pages
    citing at least one of the item's evidence docs, markdown <= ``max_chars``. Ranking stands in for the
    router's page-embedding ANN: BM25 of the question over the page title (twice) + markdown, then strict
    pages (every cited doc in the eval corpus), then evidence docs covered, then their contributing claims.
    With ``question=None`` (the probe) the lexical term is omitted. Top ``max_pages``; a page with no lexical
    match to the question is never attached when another page has one."""
    from packbuilder.contexts import BM25

    agg: dict[str, dict[str, Any]] = {}
    for s in doc_shas:
        for p in idx.get(s, []):
            if len(p["markdown"]) > max_chars:
                continue
            a = agg.setdefault(p["page_id"], {"page": p, "claims": 0, "docs": 0, "lex": 0.0})
            a["claims"] += int(p["cited_doc_sha256s"].get(s, 0))
            a["docs"] += 1
    cands = sorted(agg.values(), key=lambda a: a["page"]["page_id"])
    if question and cands:
        bm = BM25(
            [
                (a["page"]["page_id"], f"{a['page']['title']} {a['page']['title']} {a['page']['markdown']}")
                for a in cands
            ]
        )
        for a, sc in zip(cands, bm.scores(question), strict=True):
            a["lex"] = sc
        if any(a["lex"] > 0 for a in cands):
            cands = [a for a in cands if a["lex"] > 0]
    ranked = sorted(
        cands,
        key=lambda a: (-a["lex"], not a["page"]["strict"], -a["docs"], -a["claims"], a["page"]["page_id"]),
    )
    return [
        {
            "page_id": a["page"]["page_id"],
            "kind": a["page"]["kind"],
            "title": a["page"]["title"],
            "markdown": a["page"]["markdown"],
        }
        for a in ranked[:max_pages]
    ]


def page_probe(corpus: Corpus, *, seed: str = SEED, seeds: Sequence[Seed] | None = None) -> dict[str, Any]:
    """Counts only. Per language: pools, synthesis-eligible pools (>= 3 evidence docs), pools / docs with at
    least one page (any = cites a pool doc; strict = every cited doc is in the eval corpus); page size stats;
    and, given the drawn seeds, the synthesis seeds with >= 1 page."""
    pools = evidence_pools(corpus, seed=seed)
    idx = page_index(corpus)
    per: dict[str, Any] = {}
    for lg in LANGUAGES:
        cells: dict[str, Any] = {}
        for t in TOPIC_ORDER:
            members = pools[f"{lg}/{t}"]
            any_p = [s for s in members if idx.get(s)]
            strict_p = [s for s in members if any(p["strict"] for p in idx.get(s, []))]
            cells[t] = {
                "pool_docs": len(members),
                "synthesis_eligible": len(members) >= 3,
                "docs_with_page_any": len(any_p),
                "docs_with_page_strict": len(strict_p),
                "pages_any": len({p["page_id"] for s in members for p in idx.get(s, [])}),
                "pages_strict": len({p["page_id"] for s in members for p in idx.get(s, []) if p["strict"]}),
            }
        elig = [t for t in TOPIC_ORDER if cells[t]["synthesis_eligible"]]
        per[lg] = {
            "pools": len(TOPIC_ORDER),
            "synthesis_eligible_pools": len(elig),
            "synthesis_eligible_pools_with_page_any": sum(1 for t in elig if cells[t]["docs_with_page_any"]),
            "synthesis_eligible_pools_with_page_strict": sum(
                1 for t in elig if cells[t]["docs_with_page_strict"]
            ),
            "cells": cells,
        }
    sizes = sorted(len(p["markdown"]) for p in corpus.pages)
    out: dict[str, Any] = {
        "seed": seed,
        "definition": "pool = (language, topic) of whole corpus-candidate docs with >= 3 evidence chunks; "
        "page_any = a published page citing >= 1 pool doc; "
        "page_strict = every doc it cites is in the eval corpus",
        "per_language": per,
        "pages_loaded": len(corpus.pages),
        "page_markdown_chars": {
            "min": sizes[0] if sizes else 0,
            "median": sizes[len(sizes) // 2] if sizes else 0,
            "p95": sizes[int(len(sizes) * 0.95)] if sizes else 0,
            "max": sizes[-1] if sizes else 0,
        },
    }
    if seeds is not None:
        syn = [s for s in seeds if s.family == "synthesis"]
        by = Counter()
        for s in syn:
            got = pages_for_docs(idx, s.doc_shas)
            by[f"{s.language}/total"] += 1
            by[f"{s.language}/with_page"] += int(bool(got))
            by[f"{s.language}/with_strict_page"] += int(
                any(p["strict"] for d in s.doc_shas for p in idx.get(d, []))
            )
        out["synthesis_seeds"] = dict(sorted(by.items()))
        out["chunks_only_fallback_needed"] = any(
            by[f"{lg}/with_page"] < by[f"{lg}/total"] for lg in LANGUAGES
        )
    return out


# ============================================================================================ seeds


@dataclass
class Seed:
    seed_id: str
    family: str  # point | synthesis | unanswerable | cross
    language: str  # evidence language (the balance unit)
    question_language: str
    topic: str
    chunk_ids: list[str]
    doc_shas: list[str]
    rank: int  # 0-based draw order within (language, family): rank < quota = primary, else over-draw
    wave: str = "G1"  # the authoring wave (G1 = the first draw; G1T = the top-up); outputs under out/<wave>/

    def to_json(self) -> dict[str, Any]:
        return self.__dict__.copy()


def overdrawn(n: int, overdraw: float = OVERDRAW) -> int:
    return math.ceil(n * (1 + overdraw) - 1e-9)


class _Picker:
    """Seeded chunk picking with global no-reuse, over one language's evidence chunks (``chunk_ok`` narrows
    the evidence further, e.g. to prose chunks for the top-up)."""

    def __init__(
        self,
        corpus: Corpus,
        vectors: Mapping[str, np.ndarray],
        seed: str,
        *,
        used: Iterable[str] = (),
        chunk_ok: Callable[[Mapping[str, Any]], bool] | None = None,
    ) -> None:
        self.corpus, self.vectors, self.seed = corpus, vectors, seed
        self.used: set[str] = set(used)
        self.ev: dict[str, list[dict[str, Any]]] = {
            s: [
                c for c in corpus.chunks.get(s, []) if evidence_ok(c, d) and (chunk_ok is None or chunk_ok(c))
            ]
            for s, d in corpus.docs.items()
        }

    def free(self, sha: str) -> list[dict[str, Any]]:
        return sorted(
            (c for c in self.ev.get(sha, []) if c["chunk_id"] not in self.used),
            key=lambda c: _h(self.seed, "chunk", c["chunk_id"]),
        )

    def take(self, c: Mapping[str, Any]) -> str:
        self.used.add(str(c["chunk_id"]))
        return str(c["chunk_id"])

    def neighbour(self, sha: str, chunk_id: str) -> dict[str, Any] | None:
        """The next-seq evidence chunk of the doc, if free (point seeds may carry 2 consecutive chunks)."""
        seqs = {c["chunk_id"]: c["seq"] for c in self.ev.get(sha, [])}
        s0 = seqs[chunk_id]
        for c in self.ev.get(sha, []):
            if c["seq"] == s0 + 1 and c["chunk_id"] not in self.used:
                return c
        return None

    def nearest(self, anchor: str, sha: str) -> tuple[dict[str, Any] | None, float]:
        """The free evidence chunk of doc ``sha`` closest to ``anchor`` by stored embedding (seeded order when
        vectors are missing; score -1)."""
        free = self.free(sha)
        if not free:
            return None, -2.0
        av = self.vectors.get(anchor)
        if av is None:
            return free[0], -1.0
        best, bs = free[0], -1.0
        for c in free:
            v = self.vectors.get(c["chunk_id"])
            if v is None:
                continue
            sc = float(av @ v)
            if sc > bs:
                best, bs = c, sc
        return best, bs


def draw_seeds(
    corpus: Corpus,
    *,
    vectors: Mapping[str, np.ndarray] | None = None,
    seed: str = SEED,
    quotas: Mapping[str, int] = QUOTAS,
    overdraw: float = OVERDRAW,
) -> list[Seed]:
    """The W-G1 seeds, per evidence language: ``ceil(quota x 1.3)`` per family, topics split 35/20/45 (largest
    remainder). point / cross: one doc, 1-2 consecutive chunks. synthesis: 3 docs of one topic x language
    (docs
    with pages first), the anchor chunk + the nearest free chunk (stored embeddings) of each other doc, plus a
    second chunk per doc when free -> 3-6 chunks. unanswerable: an anchor chunk + its nearest chunks in 1-2
    other docs (2-3 passages, topic-adjacent). cross: evidence en -> question ru / zh alternating; evidence
    ru / zh -> question en. No chunk is used twice."""
    vecs = {k: v / (np.linalg.norm(v) or 1.0) for k, v in (vectors or {}).items()}
    pools = evidence_pools(corpus, seed=seed)
    idx = page_index(corpus)
    pk = _Picker(corpus, vecs, seed)
    seeds: list[Seed] = []
    for lg in LANGUAGES:
        for fam in ("synthesis", "point", "cross", "unanswerable"):
            n = overdrawn(int(quotas[fam]), overdraw)
            per_topic = largest_remainder(n, SPLIT)
            fam_seeds: list[Seed] = []
            for t in TOPIC_ORDER:
                docs = pools[f"{lg}/{t}"]
                if fam == "synthesis":
                    docs = sorted(
                        docs, key=lambda s: (not any(p["strict"] for p in idx.get(s, [])), docs.index(s))
                    )
                for k in range(per_topic[t]):
                    s = _draw_one(pk, fam, lg, t, docs, k, seed)
                    if s is not None:
                        fam_seeds.append(s)
            # rank interleaves topics so the primary quota (rank < quota) keeps the topic split
            order = _interleave(fam_seeds, largest_remainder(int(quotas[fam]), SPLIT))
            for r, s in enumerate(order):
                s.rank = r
                if fam == "cross":
                    s.question_language = "en" if lg != "en" else ("ru", "zh")[r % 2]
            seeds.extend(order)
    return seeds


def _interleave(seeds: list[Seed], primary: Mapping[str, int]) -> list[Seed]:
    by_t: dict[str, list[Seed]] = defaultdict(list)
    for s in seeds:
        by_t[s.topic].append(s)
    first = [s for t in TOPIC_ORDER for s in by_t[t][: primary.get(t, 0)]]
    rest = [s for t in TOPIC_ORDER for s in by_t[t][primary.get(t, 0) :]]
    return first + rest


def _draw_one(
    pk: _Picker, fam: str, lg: str, t: str, docs: list[str], k: int, seed: str, prefix: str = "g1-"
) -> Seed | None:
    if not docs:
        return None
    n = len(docs)
    sid = prefix + _h(seed, "seed", lg, fam, t, k)[:12]
    if fam in ("point", "cross"):
        for j in range(n):
            sha = docs[(k + j + (7 if fam == "cross" else 0)) % n]
            free = pk.free(sha)
            if not free:
                continue
            c0 = free[0]
            ids = [pk.take(c0)]
            if int(c0["token_count"] or 0) < 250:
                nb = pk.neighbour(sha, c0["chunk_id"])
                if nb is not None:
                    ids.append(pk.take(nb))
            return Seed(sid, fam, lg, lg, t, ids, [sha], 0)
        return None
    if fam == "synthesis":
        if n < 3:
            return None
        a_sha = docs[(3 * k) % n]
        free = pk.free(a_sha)
        if not free:
            return None
        anchor = free[0]
        aid = pk.take(anchor)
        others = [s for s in docs if s != a_sha]
        scored = []
        for s in others:
            c, sc = pk.nearest(aid, s)
            if c is not None:
                scored.append((sc, _h(seed, "o", s), s, c))
        scored.sort(key=lambda x: (-x[0], x[1]))
        picked = scored[:2]
        if len(picked) < 2:
            pk.used.discard(aid)
            return None
        ids = [aid] + [pk.take(c) for _sc, _hh, _s, c in picked]
        shas = [a_sha] + [s for _sc, _hh, s, _c in picked]
        for s, first in zip(shas, list(ids), strict=True):  # a second chunk per doc when free -> up to 6
            c2, _ = pk.nearest(first, s)
            if c2 is not None:
                ids.append(pk.take(c2))
        return Seed(sid, fam, lg, lg, t, ids, shas, 0)
    # unanswerable
    a_sha = docs[(5 * k + 1) % n]
    free = pk.free(a_sha)
    if not free:
        return None
    aid = pk.take(free[0])
    scored = []
    for s in docs:
        if s == a_sha:
            continue
        c, sc = pk.nearest(aid, s)
        if c is not None:
            scored.append((sc, _h(seed, "u", s), s, c))
    scored.sort(key=lambda x: (-x[0], x[1]))
    picked = scored[:2]
    ids = [aid] + [pk.take(c) for *_x, c in picked]
    shas = [a_sha] + [s for _sc, _hh, s, _c in picked]
    return Seed(sid, fam, lg, lg, t, ids, shas, 0)


# ====================================================================================== W-G1 top-up seeds
#
# The top-up (wave G1T) re-draws seeds for the (language, family) cells whose authored count fell short of
# quota + RESERVE (the W-G2 audit will still drop some). Every chunk any earlier seed used is excluded. The
# draw prefers PROSE chunks (every family), and synthesis seeds follow a one-subject COHERENCE rule: three
# documents whose chosen chunks share salient TF-IDF terms (title + section + text), pages preferred.

TOPUP_WAVE = "G1T"
RESERVE = 2
PROSE_MIN_SENTENCES = 3
PROSE_MAX_CODE_SHARE = 0.10
PROSE_MAX_MARKUP_SHARE = 0.25
PROSE_MAX_BOILERPLATE = 0.30
SALIENT_TERMS = 12  # a chunk's salient terms = its top-12 TF-IDF terms
MIN_SHARED_TERMS = 2  # two chunks "share a subject" when >= 2 salient terms are common
MIN_COHERENCE = 0.08  # mean pairwise TF-IDF cosine of a synthesis triple (G1 refusals sat at 0.01-0.08)
MAX_PAIR_COS = 0.85  # a pair closer than this is one text repeated (refusal class copies_only)
PAGE_BONUS = 0.02  # per triple document with >= 1 page (strict pages count double)

_MARKUP_LINE = re.compile(r"^\s*(?:[-*+•·▪]\s|\d{1,3}[.)]\s|#{1,6}\s|>|```|\||<[A-Za-z/!])")
_SENT_END = re.compile(r"[.!?…](?=\s|$)|[。！？]")
_DIGIT = re.compile(r"\d")


def markup_share(text: str) -> float:
    """Share of non-blank lines that look like list items, headings, quotes, code fences, table rows or HTML
    (a table row = a line with >= 2 ``|``)."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return 1.0
    return sum(1 for ln in lines if _MARKUP_LINE.match(ln) or ln.count("|") >= 2) / len(lines)


def sentence_count(text: str) -> int:
    return len(_SENT_END.findall(text))


def prose_ok(c: Mapping[str, Any]) -> bool:
    """A prose chunk: kind text, code share <= 10 %, markup lines <= 25 %, >= 3 sentences, boilerplate
    score < 0.30 (stricter than ``evidence_ok``'s 0.5)."""
    t = str(c["text"])
    return (
        c["kind"] == "text"
        and float(c.get("code_share") or 0.0) <= PROSE_MAX_CODE_SHARE
        and markup_share(t) <= PROSE_MAX_MARKUP_SHARE
        and sentence_count(t) >= PROSE_MIN_SENTENCES
        and boilerplate_score(t) < PROSE_MAX_BOILERPLATE
    )


def relaxed_prose_ok(c: Mapping[str, Any]) -> bool:
    """The synthesis fallback: code share <= 10 %, boilerplate score < 0.30 (no markup / sentence floor)."""
    return float(c.get("code_share") or 0.0) <= PROSE_MAX_CODE_SHARE and (
        boilerplate_score(str(c["text"])) < PROSE_MAX_BOILERPLATE
    )


class TfIdf:
    """Dense, L2-normalised TF-IDF over a fixed chunk set (``contexts.tokenize`` terms without digits; terms
    in >= 2 chunks only — a term one chunk carries can never be shared; idf = ln(N / df), so a term every
    chunk carries (template words, the site name) weighs nothing). ``cos`` / ``shared`` by key."""

    def __init__(self, texts: Mapping[str, str]) -> None:
        from packbuilder.contexts import tokenize

        self.keys = list(texts)
        toks = [[w for w in tokenize(texts[k]) if not _DIGIT.search(w)] for k in self.keys]
        df = Counter(w for ts in toks for w in set(ts))
        vocab = sorted(w for w, n in df.items() if n >= 2)
        col = {w: i for i, w in enumerate(vocab)}
        n = len(self.keys)
        m = np.zeros((n, max(1, len(vocab))), dtype=np.float32)
        for r, ts in enumerate(toks):
            for w, tf in Counter(ts).items():
                if w in col:
                    m[r, col[w]] = (1 + math.log(tf)) * math.log(n / df[w])
        norms = np.linalg.norm(m, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        self.m = m / norms
        self.row = {k: i for i, k in enumerate(self.keys)}
        self.vocab = vocab
        self._sal: dict[str, frozenset[int]] = {}

    def cos(self, a: str, b: str) -> float:
        return float(self.m[self.row[a]] @ self.m[self.row[b]])

    def salient(self, k: str) -> frozenset[int]:
        if k not in self._sal:
            v = self.m[self.row[k]]
            top = [int(i) for i in np.argsort(-v, kind="stable")[:SALIENT_TERMS] if v[i] > 0]
            self._sal[k] = frozenset(top)
        return self._sal[k]

    def shared(self, a: str, b: str) -> int:
        return len(self.salient(a) & self.salient(b))


def _page_weight(idx: Mapping[str, list[dict[str, Any]]], sha: str) -> int:
    ps = idx.get(sha, [])
    return 2 if any(p["strict"] for p in ps) else 1 if ps else 0


def _draw_synthesis_coherent(
    pk: _Picker,
    lg: str,
    t: str,
    docs: Sequence[str],
    k: int,
    seed: str,
    prefix: str,
    idx: Mapping[str, list[dict[str, Any]]],
) -> tuple[Seed | None, dict[str, Any]]:
    """One synthesis seed by the coherence rule. For every free (prose) anchor chunk, the best chunk of each
    other document by TF-IDF cosine that shares >= MIN_SHARED_TERMS salient terms with the anchor and is no
    copy of it (cosine <= MAX_PAIR_COS); the two
    best documents form the triple; triple score = mean pairwise cosine + PAGE_BONUS x page weight of its
    documents (1 any page, 2 a strict page). The best triple with coherence >= MIN_COHERENCE wins; then a
    second chunk per document joins when it sits as close to the triple (mean cosine >= half the
    coherence) and shares salient terms with its document's first chunk -> 3-6 chunks. Returns (seed or
    None, counts-only diagnostics)."""
    corpus = pk.corpus
    cands: dict[str, list[dict[str, Any]]] = {s: pk.free(s) for s in docs}
    cands = {s: v for s, v in cands.items() if v}
    if len({corpus.docs[s]["family"] for s in cands}) < 3:
        return None, {"reason": "fewer-than-3-docs"}
    texts = {
        c["chunk_id"]: f"{corpus.title(s)} {c.get('section') or ''} {c['text']}"
        for s, v in cands.items()
        for c in v
    }
    tf = TfIdf(texts)
    best: tuple[float, float, str, list[tuple[str, str]]] | None = None
    for a_sha in sorted(cands, key=lambda s: _h(seed, "anchor-doc", s)):
        for a in cands[a_sha]:
            aid = a["chunk_id"]
            per_doc = []
            for s, v in cands.items():
                if s == a_sha or corpus.docs[s]["family"] == corpus.docs[a_sha]["family"]:
                    continue
                ok = [(tf.cos(aid, c["chunk_id"]), c["chunk_id"]) for c in v]
                ok = [x for x in ok if x[0] <= MAX_PAIR_COS and tf.shared(aid, x[1]) >= MIN_SHARED_TERMS]
                if ok:
                    sc, cid = max(ok, key=lambda x: (x[0], _h(seed, "b", x[1])))
                    per_doc.append((sc, _h(seed, "o", s), s, cid))
            per_doc.sort(key=lambda x: (-x[0], x[1]))
            # the two other documents must come from two different families
            two: list[tuple[float, str, str, str]] = []
            for x in per_doc:
                if all(corpus.docs[x[2]]["family"] != corpus.docs[y[2]]["family"] for y in two):
                    two.append(x)
                if len(two) == 2:
                    break
            if len(two) < 2:
                continue
            b1, b2 = two[0][3], two[1][3]
            if tf.cos(b1, b2) > MAX_PAIR_COS:
                continue  # copies, not three sources
            coh = (two[0][0] + two[1][0] + tf.cos(b1, b2)) / 3
            shas = [a_sha, two[0][2], two[1][2]]
            score = coh + PAGE_BONUS * sum(_page_weight(idx, s) for s in shas)
            key = (score, coh, _h(seed, "triple", aid, b1, b2), [(a_sha, aid), (shas[1], b1), (shas[2], b2)])
            if best is None or (key[0], key[1]) > (best[0], best[1]):
                best = key
    if best is None:
        return None, {"reason": "no-shared-subject"}
    score, coh, _hh, picked = best
    if coh < MIN_COHERENCE:
        return None, {"reason": "below-min-coherence", "coherence": round(coh, 4)}
    ids = [pk.take({"chunk_id": cid}) for _s, cid in picked]
    shas = [s for s, _c in picked]
    for s, first in picked:
        rest = [c["chunk_id"] for c in cands[s] if c["chunk_id"] not in pk.used]
        scored = [(sum(tf.cos(r, x) for x in ids[:3]) / 3, r) for r in rest]
        scored = [
            x
            for x in scored
            if x[0] >= coh / 2
            and tf.shared(first, x[1]) >= MIN_SHARED_TERMS
            and max(tf.cos(x[1], y) for y in ids) <= MAX_PAIR_COS
        ]
        if scored:
            ids.append(pk.take({"chunk_id": max(scored, key=lambda x: (x[0], _h(seed, "c2", x[1])))[1]}))
    sid = prefix + _h(seed, "seed", lg, "synthesis", t, k)[:12]
    diag = {
        "coherence": round(coh, 4),
        "score": round(score, 4),
        "docs_with_page": sum(1 for s in shas if idx.get(s)),
        "chunks": len(ids),
    }
    return Seed(sid, "synthesis", lg, lg, t, ids, shas, 0), diag


def parse_needs(specs: Sequence[str]) -> dict[str, int]:
    """``["ru/synthesis=8", ...]`` -> ``{"ru/synthesis": 8}`` (refuses an unknown language / family)."""
    out: dict[str, int] = {}
    for sp in specs:
        cell, _, n = sp.partition("=")
        lg, _, fam = cell.partition("/")
        if lg not in LANGUAGES or fam not in FAMILIES or not n.strip().isdigit():
            raise ValueError(f"bad --need {sp!r}: want <en|ru|zh>/<{'|'.join(FAMILIES)}>=<n>")
        out[f"{lg}/{fam}"] = int(n)
    return out


def topup_needs(
    items: Sequence[Mapping[str, Any]], *, quotas: Mapping[str, int] = QUOTAS, reserve: int = RESERVE
) -> dict[str, int]:
    """Per cell ``max(0, quota + reserve - authored)``; authored = validated items of that cell."""
    have = Counter(f"{i['language']}/{i['family']}" for i in items)
    return {
        f"{lg}/{fam}": max(0, int(quotas[fam]) + reserve - have[f"{lg}/{fam}"])
        for lg in LANGUAGES
        for fam in FAMILIES
    }


def topic_plan(n: int, target_total: int, have: Mapping[str, int]) -> list[str]:
    """The topics of ``n`` new seeds: first the per-topic deficits against the 35/20/45 split of
    ``target_total`` (largest deficit first), then the rest by the split itself."""
    want = largest_remainder(target_total, SPLIT)
    deficit = {t: max(0, want[t] - int(have.get(t, 0))) for t in TOPIC_ORDER}
    plan: list[str] = []
    while len(plan) < n and any(deficit.values()):
        t = max(TOPIC_ORDER, key=lambda x: (deficit[x], -TOPIC_ORDER.index(x)))
        plan.append(t)
        deficit[t] -= 1
    if len(plan) < n:
        extra = largest_remainder(n - len(plan), SPLIT)
        plan.extend(t for t in TOPIC_ORDER for _ in range(extra[t]))
    return plan


def draw_topup_seeds(
    corpus: Corpus,
    needs: Mapping[str, int],
    prior_seeds: Sequence[Seed],
    prior_items: Sequence[Mapping[str, Any]],
    *,
    vectors: Mapping[str, np.ndarray] | None = None,
    seed: str = SEED,
    wave: str = TOPUP_WAVE,
    quotas: Mapping[str, int] = QUOTAS,
    reserve: int = RESERVE,
) -> tuple[list[Seed], dict[str, Any]]:
    """The top-up seeds: per cell ``needs[cell]`` FRESH seeds (no chunk of any prior seed), topics by
    :func:`topic_plan` against the cell's authored items (a topic that cannot yield a seed hands the draw to
    the next topic). Prose chunks first for every family (fallback: any evidence chunk, counted); synthesis
    always by the coherence rule (prose chunks first, then any evidence chunk with code share <= 10 % and
    boilerplate score < 0.30 (:func:`relaxed_prose_ok`), counted ``synthesis-relaxed-prose``; never an
    incoherent triple: that is what the top-up avoids). Ranks continue after the cell's prior ranks.
    Returns (seeds, counts-only diagnostics)."""
    vecs = {k: v / (np.linalg.norm(v) or 1.0) for k, v in (vectors or {}).items()}
    wseed = f"{seed}/{wave}"
    prefix = f"{wave.lower()}-"
    used = {c for s in prior_seeds for c in s.chunk_ids}
    pk = _Picker(corpus, vecs, wseed, used=used, chunk_ok=prose_ok)
    fb = _Picker(corpus, vecs, wseed)
    rx = _Picker(corpus, vecs, wseed, chunk_ok=relaxed_prose_ok)
    fb.used = rx.used = pk.used  # one no-reuse set across the pickers
    pools = evidence_pools(corpus, seed=seed)
    idx = page_index(corpus)
    seeds: list[Seed] = []
    diag: dict[str, Any] = {"cells": {}}
    for lg in LANGUAGES:
        for fam in FAMILIES:
            cell = f"{lg}/{fam}"
            n = int(needs.get(cell, 0))
            if n <= 0:
                continue
            cell_items = [i for i in prior_items if i["language"] == lg and i["family"] == fam]
            have = Counter(i["topic"] for i in cell_items)
            plan = topic_plan(n, int(quotas[fam]) + reserve, have)
            base = 1 + max((s.rank for s in prior_seeds if s.language == lg and s.family == fam), default=-1)
            qcount = Counter(i["question_language"] for i in cell_items)
            got: list[Seed] = []
            cd: Counter[str] = Counter()
            coh: list[float] = []
            dead: set[str] = set()
            k = 0
            for want_t in plan:
                order = [want_t, *[t for t in TOPIC_ORDER if t != want_t]]
                s_new: Seed | None = None
                for t in order:
                    if t in dead:
                        continue
                    docs = pools[f"{lg}/{t}"]
                    if fam == "synthesis":
                        s_new, d = _draw_synthesis_coherent(pk, lg, t, docs, k, wseed, prefix, idx)
                        if s_new is None:  # relaxed: any non-boilerplate evidence chunk, same coherence rule
                            cd[f"synthesis-miss-prose:{t}:{d['reason']}"] += 1
                            s_new, d = _draw_synthesis_coherent(rx, lg, t, docs, k, wseed, prefix, idx)
                            if s_new is not None:
                                cd["synthesis-relaxed-prose"] += 1
                        if s_new is None:
                            cd[f"synthesis-miss:{t}:{d['reason']}"] += 1
                        else:
                            coh.append(float(d["coherence"]))
                            cd[f"synthesis-docs-with-page:{d['docs_with_page']}"] += 1
                    else:
                        s_new = _draw_one(pk, fam, lg, t, docs, k, wseed, prefix)
                        if s_new is None:
                            s_new = _draw_one(fb, fam, lg, t, docs, k, wseed, prefix)
                            if s_new is not None:
                                cd["prose-fallback"] += 1
                    k += 1
                    if s_new is not None:
                        if t != want_t:
                            cd[f"topic-handed:{want_t}->{t}"] += 1
                        break
                    dead.add(t)
                if s_new is None:
                    cd["unfilled"] += 1
                    continue
                s_new.wave = wave
                s_new.rank = base + len(got)
                if fam == "cross":
                    if lg != "en":
                        s_new.question_language = "en"
                    else:
                        ql = min(("ru", "zh"), key=lambda x: (qcount[x], x))
                        s_new.question_language = ql
                        qcount[ql] += 1
                got.append(s_new)
            seeds.extend(got)
            diag["cells"][cell] = {
                "need": n,
                "drawn": len(got),
                "topics": dict(sorted(Counter(s.topic for s in got).items())),
                "chunks_per_seed": dict(sorted(Counter(len(s.chunk_ids) for s in got).items())),
                **(
                    {
                        "coherence_min": round(min(coh), 4),
                        "coherence_median": round(sorted(coh)[len(coh) // 2], 4),
                    }
                    if coh
                    else {}
                ),
                **({"notes": dict(sorted(cd.items()))} if cd else {}),
            }
    all_ids = [c for s in [*prior_seeds, *seeds] for c in s.chunk_ids]
    if len(all_ids) != len(set(all_ids)):
        raise AssertionError("a top-up seed reuses a chunk")
    diag["seeds"] = len(seeds)
    diag["excluded_prior_chunks"] = len(used)
    return seeds, diag


# ============================================================================================ W-G1 render


def _chunk_index(corpus: Corpus) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    return {c["chunk_id"]: (c, corpus.docs[s]) for s, cs in corpus.chunks.items() for c in cs}


def render_unit(
    seed: Seed, corpus: Corpus, cidx: Mapping[str, tuple[dict[str, Any], dict[str, Any]]]
) -> dict:
    """One opaque authoring unit (no chunk ids, no doc shas: passages are p1..pn, families f1..fk)."""
    fam_label: dict[str, str] = {}
    passages = []
    for i, cid in enumerate(seed.chunk_ids, 1):
        c, d = cidx[cid]
        f = fam_label.setdefault(d["family"], f"f{len(fam_label) + 1}")
        passages.append(
            {
                "passage_id": f"p{i}",
                "family": f,
                "language": c["language"],
                "title": corpus.title(d["doc_sha256"]),
                "text": c["text"],
            }
        )
    lo, hi = CHECKLIST_BOUNDS.get(seed.family, (0, 0))
    return {
        "unit_id": seed.seed_id,
        "task": seed.family,
        "question_language": seed.question_language,
        "evidence_language": seed.language,
        "topic": seed.topic,
        "facts_min": lo if seed.family != "unanswerable" else 0,
        "facts_max": hi if seed.family != "unanswerable" else 0,
        "min_families": MIN_FAMILIES.get(seed.family, 0),
        "passages": passages,
    }


def pack_shards(
    sizes: Sequence[tuple[str, int]], *, budget: int, fixed: int, max_units: int
) -> list[list[str]]:
    """Greedy, order-preserving packing by bytes (gradekit shard_budget rule (a): every shard's lines +
    prompt <= budget; a unit that cannot fit alone refuses)."""
    room = budget - fixed
    shards: list[list[str]] = []
    cur: list[str] = []
    tot = 0
    for key, b in sizes:
        if b > room:
            raise ValueError(f"unit {key} is {b} bytes > the per-shard room {room}")
        if cur and (tot + b > room or len(cur) >= max_units):
            shards.append(cur)
            cur, tot = [], 0
        cur.append(key)
        tot += b
    if cur:
        shards.append(cur)
    return shards


def _shard_prompt(rules: str, *, render: Path, output: Path, n: int) -> str:
    return (
        rules.replace("{RENDER_PATH}", str(render))
        .replace("{OUTPUT_PATH}", str(output))
        .replace("{N_UNITS}", str(n))
    )


def render_g1(corpus: Corpus, seeds: Sequence[Seed], local: Path) -> dict[str, Any]:
    """Writes ``seeds.jsonl`` (sidecar: chunk ids per unit), ``renders/G1/<shard>.jsonl`` and
    ``prompts/G1/<shard>.md``; returns counts + the prompt-file paths."""
    return render_wave(corpus, seeds, local, wave="G1")


def seeds_file(local: Path, wave: str) -> Path:
    """G1's seeds live in ``seeds.jsonl`` (as first rendered); every later wave in ``seeds-<wave>.jsonl``."""
    return local / ("seeds.jsonl" if wave == "G1" else f"seeds-{wave}.jsonl")


def render_wave(corpus: Corpus, seeds: Sequence[Seed], local: Path, *, wave: str) -> dict[str, Any]:
    """One authoring wave (``kmeval-author-opus``, rules ``generate_questions_v1.md``): the seeds sidecar,
    ``renders/<wave>/<shard>.jsonl`` and ``prompts/<wave>/<shard>.md``; outputs expected under
    ``out/<wave>/``. Shards group by evidence language, cross-lingual units apart."""
    local = _local_only(local)
    cidx = _chunk_index(corpus)
    _write_jsonl(seeds_file(local, wave), (s.to_json() for s in seeds))
    rules = G1_RULES.read_text(encoding="utf-8")
    rules_sha = hashlib.sha256(rules.encode()).hexdigest()
    groups: dict[str, list[Seed]] = defaultdict(list)
    for s in seeds:
        groups["cross" if s.family == "cross" else s.language].append(s)
    shards_out = []
    for g in ("en", "ru", "zh", "cross"):
        units = [render_unit(s, corpus, cidx) for s in groups.get(g, [])]
        lines = {u["unit_id"]: json.dumps(u, ensure_ascii=False) for u in units}
        fixed = len(rules.encode()) + 400
        bins = pack_shards(
            [(k, len(v.encode()) + 1) for k, v in lines.items()],
            budget=SHARD_BYTE_BUDGET,
            fixed=fixed,
            max_units=SHARD_MAX_UNITS_G1,
        )
        for i, b in enumerate(bins, 1):
            sid = f"{wave}-{g}-{i:02d}"
            rpath = local / "renders" / wave / f"{sid}.jsonl"
            opath = local / "out" / wave / f"{sid}.jsonl"
            ppath = local / "prompts" / wave / f"{sid}.md"
            for d in (rpath.parent, opath.parent, ppath.parent):
                d.mkdir(parents=True, exist_ok=True)
            rpath.write_text("".join(lines[k] + "\n" for k in b), encoding="utf-8")
            ppath.write_text(_shard_prompt(rules, render=rpath, output=opath, n=len(b)), encoding="utf-8")
            shards_out.append(
                {
                    "shard": sid,
                    "units": len(b),
                    "bytes": rpath.stat().st_size + ppath.stat().st_size,
                    "prompt": str(ppath),
                    "output": str(opath),
                }
            )
    by = Counter(f"{s.language}/{s.family}" for s in seeds)
    return {
        "wave": wave,
        "rules_sha256": rules_sha,
        "seeds": len(seeds),
        "seeds_by_language_family": dict(sorted(by.items())),
        "seeds_by_language_family_topic": dict(
            sorted(Counter(f"{s.language}/{s.family}/{s.topic}" for s in seeds).items())
        ),
        "cross_question_languages": dict(
            sorted(
                Counter(f"{s.language}->{s.question_language}" for s in seeds if s.family == "cross").items()
            )
        ),
        "chunks_per_seed": dict(sorted(Counter(f"{s.family}/{len(s.chunk_ids)}" for s in seeds).items())),
        "docs_per_synthesis_seed": dict(
            sorted(Counter(len(set(s.doc_shas)) for s in seeds if s.family == "synthesis").items())
        ),
        "shards": shards_out,
    }


# ============================================================================================ W-G1 validate

LangDetector = Callable[[str], str]


def production_qlang(q: str) -> str:
    from km.retrieval.qlang import detect_query_language

    return detect_query_language(q)


_ANSWER_KEYS = {"unit_id", "question", "question_language", "facts"}
_UNANS_KEYS = {"unit_id", "question", "question_language", "unanswerable", "reason_class", "reason"}
_REFUSE_KEYS = {"unit_id", "refused"}
_FACT_KEYS = {"fact_id", "statement", "sources"}
_SRC_KEYS = {"passage_id", "quote"}
_PASSAGE_REF = re.compile(r"\bp\d+\b|\bpassage\s*\d", re.IGNORECASE)


_SCRIPT = {"ru": re.compile("[\u0400-\u04ff]"), "zh": re.compile("[\u4e00-\u9fff\u3400-\u4dbf]")}


def qlang_ok(q: str, detected: str, want: str) -> bool:
    """The question reads as ``want``. Production's detector calls a ru / zh question carrying Latin product
    or code names (``Python``, ``ESP32``) ``mixed``; such a question is accepted when it carries the wanted
    script. An en question must read ``en`` (no Cyrillic / Han), as the authoring rules require."""
    if detected == want:
        return True
    return detected == "mixed" and want in _SCRIPT and bool(_SCRIPT[want].search(q))


@dataclass
class G1Result:
    status: str  # authored | refused | rejected
    item: dict[str, Any] | None = None
    problems: list[str] = field(default_factory=list)
    refusal: str | None = None
    facts_dropped: int = 0
    anchor_drops: Counter[str] = field(
        default_factory=Counter
    )  # source quotes refused, by check_anchor reason


def validate_g1_record(
    rec: Mapping[str, Any],
    seed: Seed,
    corpus: Corpus,
    cidx: Mapping[str, tuple[dict[str, Any], dict[str, Any]]],
    *,
    detect: LangDetector = production_qlang,
) -> G1Result:
    """One authored W-G1 / G1T record: closed schema; question language; every source quote through the shared
    ``validate_gold.check_anchor`` core (verbatim + UNIQUE in its chunk, overlapping matches counted;
    canonical offsets derived); facts with no valid source dropped; checklist bounds; family rule + "no
    passage carries > half the facts" (synthesis)."""
    p: list[str] = []
    keys = set(rec)
    if rec.get("unit_id") != seed.seed_id:
        return G1Result("rejected", problems=["unit-id"])
    if "refused" in rec:
        if keys != _REFUSE_KEYS or rec["refused"] not in REFUSAL_CLASSES:
            return G1Result("rejected", problems=["refusal-schema"])
        return G1Result("refused", refusal=str(rec["refused"]))
    unans = seed.family == "unanswerable"
    if keys != (_UNANS_KEYS if unans else _ANSWER_KEYS):
        return G1Result(
            "rejected", problems=[f"schema:{sorted(keys ^ (_UNANS_KEYS if unans else _ANSWER_KEYS))}"]
        )
    q = rec["question"]
    if not isinstance(q, str) or not q.strip() or len(q) > MAX_QUESTION_CHARS:
        p.append("question-empty-or-long")
    elif _PASSAGE_REF.search(q):
        p.append("question-names-a-passage")
    elif rec["question_language"] != seed.question_language:
        p.append("question-language-field")
    else:
        got = detect(q)
        if not qlang_ok(q, got, seed.question_language):
            p.append(f"question-language:{got}")
    passages = {f"p{i}": cid for i, cid in enumerate(seed.chunk_ids, 1)}
    base = {
        "unit_id": seed.seed_id,
        "family": seed.family,
        "language": seed.language,
        "question_language": seed.question_language,
        "target_language": seed.question_language,
        "topic": seed.topic,
        "question": q.strip() if isinstance(q, str) else q,
        "seed_chunk_ids": list(seed.chunk_ids),
        "rank": seed.rank,
        "qlang_detected": detect(q) if isinstance(q, str) and q.strip() else None,
    }
    if unans:
        if rec.get("unanswerable") is not True:
            p.append("unanswerable-flag")
        if rec.get("reason_class") not in UNANSWERABLE_CLASSES:
            p.append("reason-class")
        if not isinstance(rec.get("reason"), str) or not rec["reason"].strip() or "\n" in rec["reason"]:
            p.append("reason-line")
        if p:
            return G1Result("rejected", problems=p)
        return G1Result(
            "authored",
            item={
                **base,
                "answerable": False,
                "checklist": [],
                "gold_chunk_ids": [],
                "reason_class": rec["reason_class"],
            },
        )
    facts = rec["facts"]
    if not isinstance(facts, list):
        return G1Result("rejected", problems=[*p, "facts-type"])
    checklist: list[dict[str, Any]] = []
    gold: list[str] = []
    fam_of_fact: list[set[str]] = []
    passage_of_fact: list[set[str]] = []
    dropped = 0
    anchor_drops: Counter[str] = Counter()
    seen_ids: set[str] = set()
    for f in facts:
        if not isinstance(f, dict) or set(f) != _FACT_KEYS or not isinstance(f["sources"], list):
            dropped += 1
            continue
        if not isinstance(f["statement"], str) or not f["statement"].strip() or f["fact_id"] in seen_ids:
            dropped += 1
            continue
        good = []
        for src in f["sources"]:
            if not isinstance(src, dict) or set(src) != _SRC_KEYS or src.get("passage_id") not in passages:
                continue
            quote = src["quote"]
            cid = passages[src["passage_id"]]
            c, d = cidx[cid]
            if not isinstance(quote, str) or len(quote.strip()) < MIN_QUOTE_CHARS:
                anchor_drops["too_short"] += 1
                continue
            a = check_anchor(
                str(c["text"]), quote, None, None
            )  # validate_gold core: unique, overlaps counted
            if not a.ok:
                anchor_drops[str(a.reason)] += 1
                continue
            good.append((src["passage_id"], cid, c, d, quote, a.start))
        if not good:
            dropped += 1
            continue
        seen_ids.add(f["fact_id"])
        pid, cid, c, d, quote, off = good[0]
        checklist.append(
            {
                "fact_id": str(f["fact_id"]),
                "text": f["statement"].strip(),
                "anchor_doc_sha256": d["doc_sha256"],
                "anchor_start": int(c["char_start"]) + off,
                "anchor_end": int(c["char_start"]) + off + len(quote),
                "anchor": quote,
                "family": d["family"],
            }
        )
        for _pid, gcid, *_rest in good:
            if gcid not in gold:
                gold.append(gcid)
        fam_of_fact.append({g[3]["family"] for g in good})
        passage_of_fact.append({g[0] for g in good})
    lo, hi = CHECKLIST_BOUNDS[seed.family]
    if not lo <= len(checklist) <= hi:
        p.append(f"checklist-size:{len(checklist)}")
    fams = set().union(*fam_of_fact) if fam_of_fact else set()
    need = min(MIN_FAMILIES[seed.family], len({cidx[c][1]["family"] for c in seed.chunk_ids}))
    if len(fams) < need:
        p.append(f"families:{len(fams)}<{need}")
    if seed.family == "synthesis" and checklist:
        per_passage = Counter(x for s in passage_of_fact for x in s)
        if per_passage and max(per_passage.values()) > len(checklist) / 2:
            p.append("one-passage-carries-over-half")
    if p:
        return G1Result("rejected", problems=p, facts_dropped=dropped, anchor_drops=anchor_drops)
    return G1Result(
        "authored",
        item={**base, "answerable": True, "checklist": checklist, "gold_chunk_ids": gold},
        facts_dropped=dropped,
        anchor_drops=anchor_drops,
    )


def canon_check(item: Mapping[str, Any], canon: Callable[[str], str]) -> bool:
    """Every anchor equals ``canon[s:e]`` of its document (the chunk-local check is done at validation; this
    re-proves it on the canonical text)."""
    return all(
        canon(ck["anchor_doc_sha256"])[ck["anchor_start"] : ck["anchor_end"]] == ck["anchor"]
        for ck in item["checklist"]
    )


def validate_g1(
    corpus: Corpus,
    seeds: Sequence[Seed],
    out_dir: Path | Sequence[Path],
    *,
    detect: LangDetector = production_qlang,
    canon: Callable[[str], str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read every ``*.jsonl`` of the wave output dir(s) (G1 and G1T: ``out/G1``, ``out/G1T``) through the
    shared ``validate_gold`` core (``read_jsonl`` never echoes a line; ``check_completeness``: a unit
    answered twice is NOT answered, counted ``duplicate``; a unit with no record counts ``missing``);
    returns (items, counts)."""
    cidx = _chunk_index(corpus)
    by_id = {s.seed_id: s for s in seeds}
    if len(by_id) != len(seeds):
        raise ValueError("two seeds share a unit id")
    dirs = [Path(out_dir)] if isinstance(out_dir, str | Path) else [Path(d) for d in out_dir]
    rows: list[dict[str, Any]] = []
    bad_json = 0
    for d in dirs:
        for f in sorted(d.glob("*.jsonl")) if d.is_dir() else []:
            got, bad = read_jsonl(f)
            rows.extend(got)
            bad_json += bad
    rep = Report()
    ids = [str(r.get("unit_id")) for r in rows]
    once, _missing = check_completeness(by_id, ids, rep)
    dup_units = {u for u in by_id if ids.count(u) > 1}
    recs = {str(r["unit_id"]): r for r in rows if r.get("unit_id") in once}
    dup, unknown = rep.c["units_duplicate"], rep.c["units_unknown"]
    items: list[dict[str, Any]] = []
    status: Counter[str] = Counter()
    problems: Counter[str] = Counter()
    refusals: Counter[str] = Counter()
    anchor_drops: Counter[str] = Counter()
    facts_dropped = 0
    for s in seeds:
        r = recs.get(s.seed_id)
        if r is None:
            st = "duplicate" if s.seed_id in dup_units else "missing"
            status[f"{s.language}/{s.family}/{st}"] += 1
            continue
        res = validate_g1_record(r, s, corpus, cidx, detect=detect)
        facts_dropped += res.facts_dropped
        anchor_drops.update(res.anchor_drops)
        if (
            res.status == "authored"
            and res.item is not None
            and canon is not None
            and not canon_check(res.item, canon)
        ):
            res = G1Result("rejected", problems=["canon-mismatch"])
        status[f"{s.language}/{s.family}/{res.status}"] += 1
        for x in res.problems:
            problems[x.split(":")[0]] += 1
        if res.refusal:
            refusals[res.refusal] += 1
        if res.item is not None:
            items.append(res.item)
    counts = {
        "units": len(seeds),
        "records": len(recs),
        "bad_json_lines": bad_json,
        "unknown_unit_lines": unknown,
        "duplicate_lines": dup,
        "status": dict(sorted(status.items())),
        "problems": dict(sorted(problems.items())),
        "refusals": dict(sorted(refusals.items())),
        "facts_dropped": facts_dropped,
        "source_quotes_refused": dict(sorted(anchor_drops.items())),
        "items": len(items),
        "items_by_language_family": dict(
            sorted(Counter(f"{i['language']}/{i['family']}" for i in items).items())
        ),
        "waves": dict(sorted(Counter(s.wave for s in seeds).items())),
        "checklist_sizes": dict(
            sorted(Counter(len(i["checklist"]) for i in items if i["answerable"]).items())
        ),
        "validator": "build_generate.validate_g1_record on the validate_gold core "
        "(read_jsonl, check_completeness, check_anchor)",
    }
    return items, counts


# ============================================================================================ W-C contexts


def retrieval_pool(
    corpus: Corpus, languages: Iterable[str], vectors: Mapping[str, np.ndarray]
) -> RetrievalPool:
    chunks = [
        PoolChunk(
            chunk_id=c["chunk_id"],
            doc_id=c["doc_id"],
            doc_sha256=c["doc_sha256"],
            text=c["text"],
            doc_title=corpus.title(c["doc_sha256"]),
            source_type=str(corpus.docs[c["doc_sha256"]]["source_type"]),
            language=c["language"],
            kind=c["kind"],
            page=c["page"],
            char_start=int(c["char_start"]),
            char_end=int(c["char_end"]),
        )
        for c in universe_chunks(corpus, languages)
    ]
    return RetrievalPool(
        chunks=chunks, vectors={c.chunk_id: vectors[c.chunk_id] for c in chunks if c.chunk_id in vectors}
    )


def load_vectors(emb_dir: Path) -> dict[str, np.ndarray]:
    z = np.load(Path(emb_dir) / "chunk_embeddings.npz")
    mat = z["mat"].astype(np.float32)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    mat = mat / norms
    return {str(i): mat[k] for k, i in enumerate(z["ids"])}


def context_order(items: Sequence[Mapping[str, Any]], cap: int) -> list[Mapping[str, Any]]:
    """Which items get a context under the rerank-call cap. An item's POSITION is its place among its
    (language, family) cell's validated items in rank order (G1 and G1T together: a top-up item behind a
    refused G1 seed moves up). Tier 0 = position < quota, in (language, family, position) order; tier 1 =
    the reserve (position < quota + RESERVE); tier 2 = the rest; tiers 1-2 round-robin by position."""
    cells: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for i in items:
        cells[(str(i["language"]), str(i["family"]))].append(i)
    keyed = []
    for cell in cells.values():
        for pos, i in enumerate(sorted(cell, key=lambda x: (int(x["rank"]), str(x["unit_id"])))):
            q = QUOTAS[str(i["family"])]
            tier = 0 if pos < q else 1 if pos < q + RESERVE else 2
            fam = FAMILIES.index(str(i["family"]))
            keyed.append(((tier, pos, i["language"], fam) if tier else (0, i["language"], fam, pos), i))
    keyed.sort(key=lambda x: x[0])
    return [i for _k, i in keyed][:cap]


Embedder = Callable[[list[str]], list[list[float]]]


def build_contexts(
    corpus: Corpus,
    items: Sequence[Mapping[str, Any]],
    vectors: Mapping[str, np.ndarray],
    settings: RetrievalSettings,
    *,
    embed: Embedder,
    rerank: Reranker,
    max_items: int,
    workers: int = FANOUT,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Per item (capped at ``max_items`` rerank calls): one query embedding (batched 8, ``workers`` in
    flight),
    ``build_context`` over the item's retrieval pool, the BlockRec list, synthesis pages, deviations."""
    from km.retrieval.qlang import normalize_query

    chosen = context_order(items, max_items)
    qtexts = [normalize_query(str(i["question"])) for i in chosen]
    batches = [qtexts[k : k + 8] for k in range(0, len(qtexts), 8)]
    with ThreadPoolExecutor(max_workers=workers) as ex:
        parts = list(ex.map(embed, batches))
    qvecs = [v for part in parts for v in part]
    if len(qvecs) != len(chosen):
        raise RuntimeError(f"embedder returned {len(qvecs)} vectors for {len(chosen)} questions")
    pools: dict[tuple[str, ...], RetrievalPool] = {}

    def pool_for(i: Mapping[str, Any]) -> RetrievalPool:
        langs = tuple(sorted({i["language"], i["question_language"]} & set(LANGUAGES)))
        if langs not in pools:
            pools[langs] = retrieval_pool(corpus, langs, vectors)
        return pools[langs]

    for i in chosen:  # build the pools (and their BM25 indexes) before fanning out
        pool_for(i).bm25  # noqa: B018 - warm the lazy index
    idx = page_index(corpus)
    doc_of = {c["chunk_id"]: s for s, cs in corpus.chunks.items() for c in cs}

    def one(k: int) -> dict[str, Any]:
        i = chosen[k]
        pool = pool_for(i)
        res = build_context(
            str(i["question"]),
            qvecs[k],
            pool,
            settings,
            rerank,
            gold=list(i["gold_chunk_ids"]),
            answerable=bool(i["answerable"]),
            seed_chunks=list(i["seed_chunk_ids"]),
        )
        devs = ["D-ctx-corpus", "D-ctx-fts-bm25", "D-ctx-novisual"]
        if i["answerable"]:
            devs.append("D4")
        else:
            devs.append("D6")
        pages: list[dict[str, Any]] = []
        if i["family"] == "synthesis":
            gold_docs = list(dict.fromkeys(doc_of[c] for c in i["gold_chunk_ids"]))
            pages = pages_for_docs(idx, gold_docs, question=str(i["question"]))
            devs.append("D-ctx-pages-by-citation" if pages else "D-chunks-only")
        return {
            "unit_id": i["unit_id"],
            "blocks": block_records(res, pool),
            "pages": pages,
            "deviations": devs,
            "stats": {
                "pool_size": res.pool_size,
                "organic": res.organic,
                "forced": res.forced,
                "gold": len(set(i["gold_chunk_ids"])),
                "gold_in_pool": res.gold_in_pool,
                "gold_passing_tau": res.gold_passing_tau,
                "d6_short": res.d6_short,
                "arm_sizes": res.arm_sizes,
            },
        }

    with ThreadPoolExecutor(max_workers=workers) as ex:
        out = list(ex.map(one, range(len(chosen))))
    st = [o["stats"] for o in out]
    by_item = {i["unit_id"]: i for i in chosen}
    counts = {
        "items_in": len(items),
        "items_with_context": len(out),
        "items_without_context_budget": len(items) - len(out),
        "embed_texts": len(qtexts),
        "embed_requests": len(batches),
        "rerank_calls": len(out),
        "blocks_total": sum(len(o["blocks"]) for o in out),
        "blocks_per_item": dict(sorted(Counter(len(o["blocks"]) for o in out).items())),
        "gold_chunks": sum(s["gold"] for s in st),
        "gold_in_pool": sum(s["gold_in_pool"] for s in st),
        "gold_passing_tau": sum(s["gold_passing_tau"] for s in st),
        "forced_d4": sum(
            s["forced"] for o, s in zip(out, st, strict=True) if by_item[o["unit_id"]]["answerable"]
        ),
        "unanswerable_organic_min": min(
            (s["organic"] for o, s in zip(out, st, strict=True) if not by_item[o["unit_id"]]["answerable"]),
            default=None,
        ),
        "d6_short": sum(1 for s in st if s["d6_short"]),
        "synthesis_with_pages": sum(1 for o in out if o["pages"]),
        "synthesis_chunks_only": sum(1 for o in out if "D-chunks-only" in o["deviations"]),
        "tau": settings.tau,
        "keep_top": settings.keep_top,
        "rrf_k": settings.rrf_k,
    }
    return out, counts


# --------------------------------------------------------------------------- live clients (gateway, R-139-5)


class CallBudget:
    """Counts calls and refuses past the cap (thread-safe)."""

    def __init__(self, name: str, cap: int) -> None:
        import threading

        self.name, self.cap, self.used, self.requests = name, cap, 0, 0
        self._lock = threading.Lock()

    def spend(self, n: int) -> None:
        with self._lock:
            if self.used + n > self.cap:
                raise RuntimeError(
                    f"refusing: {self.name} budget {self.cap} would be exceeded ({self.used}+{n})"
                )
            self.used += n
            self.requests += 1


NO_CACHE = {"cache": {"no-cache": True}}


def gateway_clients() -> tuple[Embedder, Reranker, Callable[[], Any]]:
    """The production ``LLMClient`` on the LiteLLM gateway (one per thread), cache bypassed; the reranker is
    called with the engine-reported identity, exactly as ``hybrid._rerank_call`` does."""
    import threading

    from km.common.llm import LLMClient

    local = threading.local()
    ident: dict[str, Any] = {}

    def client() -> Any:
        if not hasattr(local, "c"):
            local.c = LLMClient(purpose="kmeval-contexts")
        return local.c

    def identity() -> Any:
        if "id" not in ident:
            ident["id"] = client().rerank_identity(RERANK_ALIAS)
        return ident["id"]

    def embed(texts: list[str]) -> list[list[float]]:
        return client().embed_texts(texts, model=EMBED_ALIAS, extra_body=NO_CACHE)

    def rerank(query: str, docs: list[str]) -> list[float]:
        return client().rerank(query, docs, model=RERANK_ALIAS, identity=identity(), extra_body=NO_CACHE)

    return embed, rerank, identity


EMBED_PROBE = (
    "The reservoir level rose by two metres after the spring flood.",
    "After the spring flood, the reservoir level rose by two metres.",
    "The function returns a list of strings sorted alphabetically.",
)
RERANK_PROBE = (
    "How much did the reservoir level rise after the spring flood?",
    [
        "After the spring flood, the reservoir level rose by two metres.",
        "The function returns a sorted list.",
    ],
)


def probe_embed(embed: Embedder) -> dict[str, Any]:
    m = np.asarray(embed(list(EMBED_PROBE)), dtype=np.float32)
    m = m / np.linalg.norm(m, axis=1, keepdims=True)
    near, far = float(m[0] @ m[1]), float(m[0] @ m[2])
    return {
        "dims": int(m.shape[1]),
        "cos_near": round(near, 4),
        "cos_far": round(far, 4),
        "ok": near > far and m.shape[1] == 1024,
    }


def probe_rerank(rerank: Reranker) -> dict[str, Any]:
    s = rerank(RERANK_PROBE[0], list(RERANK_PROBE[1]))
    return {
        "relevant": round(float(s[0]), 4),
        "irrelevant": round(float(s[1]), 4),
        "ok": float(s[0]) > float(s[1]),
    }


def read_toml(path: Path | None = None) -> dict[str, Any]:
    return tomllib.loads((path or REPO / "km.toml").read_text(encoding="utf-8"))


def run_contexts_live(
    corpus: Corpus,
    items: Sequence[Mapping[str, Any]],
    vectors: Mapping[str, np.ndarray],
    *,
    toml: Mapping[str, Any],
    max_embed: int = MAX_EMBED_TEXTS,
    max_rerank: int = MAX_RERANK_CALLS,
    clients: tuple[Embedder, Reranker, Callable[[], Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The W-C live leg: phase check, one checkable probe per alias, then ``build_contexts`` under the call
    budgets (``max_rerank`` includes the probe call; ``max_embed`` includes the 3 probe texts)."""
    from km.common.rerank_profiles import rerank_settings

    phase = toml["system"]["phase"]
    if phase != "retrieval":
        raise SystemExit(f"refusing: [system].phase is {phase!r}, not 'retrieval'")
    eb, rb = CallBudget("embed-texts", max_embed), CallBudget("rerank-calls", max_rerank)
    raw_embed, raw_rerank, identity = clients or gateway_clients()

    def embed(texts: list[str]) -> list[list[float]]:  # every call is counted, injected or live
        eb.spend(len(texts))
        return raw_embed(texts)

    def rerank(query: str, docs: list[str]) -> list[float]:
        rb.spend(1)
        return raw_rerank(query, docs)

    pe = probe_embed(embed)
    if not pe["ok"]:
        raise SystemExit(f"refusing: embed probe failed {pe}")
    ident = identity()
    rs = rerank_settings(dict(toml), ident.root)
    if rs.query_mode != "original":
        raise SystemExit(
            f"refusing: rerank query_mode {rs.query_mode!r} needs translation calls (not budgeted)"
        )
    pr = probe_rerank(rerank)
    if not pr["ok"]:
        raise SystemExit(f"refusing: rerank probe failed {pr}")
    settings = RetrievalSettings.from_toml(toml, tau=rs.tau)
    room = min(max_rerank - rb.used, max_embed - eb.used)
    out, counts = build_contexts(corpus, items, vectors, settings, embed=embed, rerank=rerank, max_items=room)
    counts.update(
        probe_embed=pe,
        probe_rerank=pr,
        rerank_root=str(ident.root),
        query_mode=rs.query_mode,
        calls={
            "embed_texts_total": eb.used,
            "embed_requests_total": eb.requests,
            "rerank_calls_total": rb.used,
            "embed_cap": max_embed,
            "rerank_cap": max_rerank,
        },
        cache="no-cache",
        fanout=FANOUT,
    )
    return out, counts


# ============================================================================================ W-G2 render


def audit_unit(item: Mapping[str, Any], ctx: Mapping[str, Any]) -> dict[str, Any]:
    """One audit unit. Answerable: the question, the checklist (each fact with its quote and the context block
    holding it) and the GOLD blocks in full. Unanswerable: the question and the WHOLE frozen context (the
    auditor
    checks it is truly unanswerable from it). Blocks are numbered [1..n] in context order."""
    blocks = ctx["blocks"]
    num = {b["chunk_id"]: k for k, b in enumerate(blocks, 1)}
    if item["answerable"]:
        shown = [(num[b["chunk_id"]], b) for b in blocks if b["gold_evidence"]]
    else:
        shown = list(enumerate(blocks, 1))
    chunk_of_anchor: dict[str, int | None] = {}
    for ck in item["checklist"]:
        chunk_of_anchor[ck["fact_id"]] = next(
            (
                num[b["chunk_id"]]
                for b in blocks
                if b["gold_evidence"]
                and ck["anchor"] in b["text"]
                and b["chunk_id"] in set(item["gold_chunk_ids"])
            ),
            None,
        )
    return {
        "unit_id": item["unit_id"],
        "task": item["family"],
        "answerable": item["answerable"],
        "question_language": item["question_language"],
        "evidence_language": item["language"],
        "question": item["question"],
        "checklist": [
            {
                "fact_id": ck["fact_id"],
                "statement": ck["text"],
                "quote": ck["anchor"],
                "block": chunk_of_anchor[ck["fact_id"]],
            }
            for ck in item["checklist"]
        ],
        "context_blocks": len(blocks),
        "blocks": [
            {
                "n": n,
                "title": b["doc_title"],
                "language": b["language"],
                "gold": b["gold_evidence"],
                "text": b["text"],
            }
            for n, b in shown
        ],
    }


def render_g2(
    items: Sequence[Mapping[str, Any]], contexts: Sequence[Mapping[str, Any]], local: Path
) -> dict[str, Any]:
    local = _local_only(local)
    ctx = {c["unit_id"]: c for c in contexts}
    rules = G2_RULES.read_text(encoding="utf-8")
    units = [audit_unit(i, ctx[i["unit_id"]]) for i in items if i["unit_id"] in ctx]
    lines = {u["unit_id"]: json.dumps(u, ensure_ascii=False) for u in units}
    bins = pack_shards(
        [(k, len(v.encode()) + 1) for k, v in lines.items()],
        budget=SHARD_BYTE_BUDGET,
        fixed=len(rules.encode()) + 400,
        max_units=SHARD_MAX_UNITS_G2,
    )
    shards = []
    for n, b in enumerate(bins, 1):
        sid = f"G2-{n:02d}"
        rpath, opath, ppath = (
            local / "renders/G2" / f"{sid}.jsonl",
            local / "out/G2" / f"{sid}.jsonl",
            local / "prompts/G2" / f"{sid}.md",
        )
        for d in (rpath.parent, opath.parent, ppath.parent):
            d.mkdir(parents=True, exist_ok=True)
        rpath.write_text("".join(lines[k] + "\n" for k in b), encoding="utf-8")
        ppath.write_text(_shard_prompt(rules, render=rpath, output=opath, n=len(b)), encoding="utf-8")
        shards.append(
            {
                "shard": sid,
                "units": len(b),
                "bytes": rpath.stat().st_size + ppath.stat().st_size,
                "prompt": str(ppath),
            }
        )
    return {
        "rules_sha256": hashlib.sha256(rules.encode()).hexdigest(),
        "units": len(units),
        "items_without_context": len(items) - len(units),
        "shards": shards,
    }


# ============================================================================================ finalize

_AUDIT_KEYS = {"unit_id", "decision", "reason_class"}
_AUDIT_OPT = {"question", "drop_fact_ids", "statements"}


def apply_audit(
    item: Mapping[str, Any], rec: Mapping[str, Any] | None, *, detect: LangDetector
) -> tuple[dict[str, Any] | None, str]:
    """(the audited item or None, outcome class). No record -> ``unaudited`` (dropped: every kept item passed
    the Fable audit)."""
    if rec is None:
        return None, "unaudited"
    keys = set(rec)
    if not _AUDIT_KEYS <= keys or keys - _AUDIT_KEYS - _AUDIT_OPT:
        return None, "audit-schema"
    dec, why = rec["decision"], rec["reason_class"]
    if dec not in AUDIT_DECISIONS or why not in AUDIT_REASONS[dec]:
        return None, "audit-schema"
    if dec == "drop":
        return None, f"drop:{why}"
    it = json.loads(json.dumps(item))
    if dec == "keep":
        if keys - _AUDIT_KEYS:
            return None, "audit-schema"
        return it, "keep"
    if "question" in rec:
        q = rec["question"]
        if not isinstance(q, str) or not q.strip() or len(q) > MAX_QUESTION_CHARS or _PASSAGE_REF.search(q):
            return None, "fix-invalid"
        got = detect(q)
        if not qlang_ok(q, got, it["question_language"]):
            return None, "fix-invalid"
        it["question"] = q.strip()
        it["qlang_detected"] = got
    drop = set(rec.get("drop_fact_ids") or [])
    stm = rec.get("statements") or {}
    if not isinstance(stm, dict) or not drop <= {c["fact_id"] for c in it["checklist"]}:
        return None, "fix-invalid"
    if it["answerable"]:
        cl = [c for c in it["checklist"] if c["fact_id"] not in drop]
        for c in cl:
            if c["fact_id"] in stm:
                s = stm[c["fact_id"]]
                if not isinstance(s, str) or not s.strip():
                    return None, "fix-invalid"
                c["text"] = s.strip()
        lo, hi = CHECKLIST_BOUNDS[it["family"]]
        need = MIN_FAMILIES[it["family"]]
        if not lo <= len(cl) <= hi or len({c["family"] for c in cl}) < min(
            need, len({c["family"] for c in it["checklist"]})
        ):
            return None, "fix-breaks-checklist-rules"
        it["checklist"] = cl
    elif drop or stm:
        return None, "fix-invalid"
    return it, f"fix:{why}"


def finalize(
    items: Sequence[Mapping[str, Any]],
    contexts: Sequence[Mapping[str, Any]],
    audit_dir: Path,
    *,
    detect: LangDetector = production_qlang,
    quotas: Mapping[str, int] = QUOTAS,
) -> tuple[list[Any], dict[str, Any]]:
    """Apply the W-G2 decisions, then fill each (language, family) quota in rank order, topic split 35/20/45
    by
    largest remainder with backfill from the other topics of the same cell when one runs short. Returns
    (``packs.GenerateItem`` list, counts-only C2 report)."""
    from kmeval.packs import GenerateItem

    ctx = {c["unit_id"]: c for c in contexts}
    recs: dict[str, dict[str, Any]] = {}
    for f in sorted(Path(audit_dir).glob("*.jsonl")) if Path(audit_dir).is_dir() else []:
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(r, dict) and r.get("unit_id") and r["unit_id"] not in recs:
                    recs[r["unit_id"]] = r
    outcome: Counter[str] = Counter()
    survivors: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for i in sorted(items, key=lambda i: (i["language"], i["family"], i["rank"])):
        if i["unit_id"] not in ctx:
            outcome["no-context"] += 1
            continue
        it, oc = apply_audit(i, recs.get(i["unit_id"]), detect=detect)
        outcome[oc.split(":")[0] if oc.startswith(("drop", "fix")) else oc] += 1
        outcome[f"detail/{oc}"] += 1
        if it is not None:
            survivors[(it["language"], it["family"])].append(it)
    final: list[Any] = []
    shortfall: dict[str, int] = {}
    backfill: Counter[str] = Counter()
    for lg in LANGUAGES:
        for fam in FAMILIES:
            pool = survivors.get((lg, fam), [])
            want = largest_remainder(int(quotas[fam]), SPLIT)
            chosen: list[dict[str, Any]] = []
            for t in TOPIC_ORDER:
                chosen.extend([x for x in pool if x["topic"] == t][: want[t]])
            if len(chosen) < quotas[fam]:
                spare = [x for x in pool if x not in chosen]
                extra = spare[: int(quotas[fam]) - len(chosen)]
                backfill[f"{lg}/{fam}"] += len(extra)
                chosen.extend(extra)
            if len(chosen) < quotas[fam]:
                shortfall[f"{lg}/{fam}"] = int(quotas[fam]) - len(chosen)
            for x in chosen:
                c = ctx[x["unit_id"]]
                final.append(
                    GenerateItem(
                        item_id=x["unit_id"],
                        family=fam,  # type: ignore[arg-type]
                        language=lg,  # type: ignore[arg-type]
                        question_language=x["question_language"],
                        target_language=x["target_language"],
                        topic=x["topic"],
                        question=x["question"],
                        blocks=c["blocks"],
                        pages=c["pages"],
                        checklist=x["checklist"],
                        answerable=x["answerable"],
                        deviations=list(c["deviations"]),
                        tags=[f"rank:{x['rank']}"]
                        + (
                            [f"qlang-detected:{x.get('qlang_detected')}"]
                            if x.get("qlang_detected") not in (None, x["question_language"])
                            else []
                        )
                        + ([f"unanswerable:{x['reason_class']}"] if not x["answerable"] else []),
                    )
                )
    report = c2_report(final, outcome, shortfall, dict(backfill))
    return final, report


def c2_report(
    final: Sequence[Any],
    outcome: Mapping[str, int],
    shortfall: Mapping[str, int],
    backfill: Mapping[str, int],
) -> dict[str, Any]:
    """Counts-only C2 ITEM AUDIT for the generate pack."""
    by = Counter(f"{i.language}/{i.family}/{i.topic}" for i in final)
    lf = Counter(f"{i.language}/{i.family}" for i in final)
    anchors = [ck for i in final for ck in i.checklist]
    return {
        "items": len(final),
        "by_language_family": dict(sorted(lf.items())),
        "by_language_family_topic": dict(sorted(by.items())),
        "quota_per_language": dict(QUOTAS),
        "shortfall": dict(sorted(shortfall.items())),
        "topic_backfill": dict(sorted(backfill.items())),
        "audit_outcomes": dict(sorted(outcome.items())),
        "checklist_facts": len(anchors),
        "checklist_sizes": dict(sorted(Counter(len(i.checklist) for i in final if i.answerable).items())),
        "synthesis_families_min": min(
            (len({c.family for c in i.checklist}) for i in final if i.family == "synthesis"), default=None
        ),
        "synthesis_with_pages": sum(1 for i in final if i.family == "synthesis" and i.pages),
        "synthesis_chunks_only": sum(1 for i in final if "D-chunks-only" in i.deviations),
        "blocks_gold": sum(1 for i in final for b in i.blocks if b.gold_evidence),
        "blocks_total": sum(len(i.blocks) for i in final),
        "cross_question_languages": dict(
            sorted(
                Counter(f"{i.language}->{i.question_language}" for i in final if i.family == "cross").items()
            )
        ),
        "deviations": dict(sorted(Counter(d for i in final for d in i.deviations).items())),
        "deviation_definitions": CONTEXT_DEVIATIONS,
    }


# ============================================================================================ CLI


def _load_seeds(local: Path, *, exclude_wave: str | None = None) -> list[Seed]:
    """Every wave's seeds: ``seeds.jsonl`` (G1) + ``seeds-<wave>.jsonl`` (G1T, ...), optionally without one
    wave (the one being re-rendered). Refuses a unit id two seeds share."""
    files = [local / "seeds.jsonl", *sorted(local.glob("seeds-*.jsonl"))]
    out = [Seed(**r) for f in files if f.is_file() for r in _jsonl(f)]
    out = [s for s in out if s.wave != exclude_wave]
    if len({s.seed_id for s in out}) != len(out):
        raise ValueError("two seeds share a unit id across the seed files")
    return out


def wave_out_dirs(local: Path, seeds: Sequence[Seed]) -> list[Path]:
    return [local / "out" / w for w in sorted({s.wave for s in seeds})]


def _canon_reader(bundle: Path) -> Callable[[str], str]:
    canon_dir = bundle / "canon"
    return lambda s: (canon_dir / f"{s}.txt").read_text(encoding="utf-8")


def render_topup(
    corpus: Corpus,
    local: Path,
    *,
    vectors: Mapping[str, np.ndarray],
    needs: Mapping[str, int] | None = None,
    seed: str = SEED,
    wave: str = TOPUP_WAVE,
    detect: LangDetector = production_qlang,
    canon: Callable[[str], str] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """The top-up step: validate every OTHER wave's outputs, compute (or take) the per-cell needs, draw
    fresh seeds (:func:`draw_topup_seeds`) and render them as wave ``wave``. Refuses when ``out/<wave>/``
    already holds records (they would be orphaned) unless ``force``."""
    local = _local_only(local)
    odir = local / "out" / wave
    if not force and odir.is_dir() and any(f.stat().st_size for f in odir.glob("*.jsonl")):
        raise SystemExit(f"refusing: {odir} already holds authored records (pass --force to re-render)")
    prior = _load_seeds(local, exclude_wave=wave)
    if not prior:
        raise SystemExit("refusing: no prior seeds (run render-g1 and W-G1 first)")
    items, vcounts = validate_g1(corpus, prior, wave_out_dirs(local, prior), detect=detect, canon=canon)
    auto = topup_needs(items)
    use = dict(needs) if needs is not None else auto
    seeds, diag = draw_topup_seeds(corpus, use, prior, items, vectors=vectors, seed=seed, wave=wave)
    res = render_wave(corpus, seeds, local, wave=wave)
    return {
        **res,
        "authored_before": vcounts["items_by_language_family"],
        "needs_computed": auto,
        "needs_used": {k: v for k, v in sorted(use.items()) if v},
        "needs_source": "computed max(0, quota + 2 - authored)" if needs is None else "--need",
        "draw": diag,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="packbuilder.build_generate")
    ap.add_argument(
        "cmd",
        choices=["probe", "render-g1", "render-topup", "validate-g1", "contexts", "render-g2", "finalize"],
    )
    ap.add_argument(
        "--need",
        action="append",
        default=None,
        help="render-topup: <lang>/<family>=<n> (repeatable; replaces the computed needs entirely)",
    )
    ap.add_argument("--wave", default=TOPUP_WAVE, help="render-topup: the wave id (default G1T)")
    ap.add_argument("--force", action="store_true", help="render-topup: re-render over authored records")
    ap.add_argument("--bundle", type=Path, default=DEFAULT_BUNDLE)
    ap.add_argument("--candidates", type=Path, default=DEFAULT_CANDIDATES)
    ap.add_argument("--embeddings", type=Path, default=DEFAULT_EMBEDDINGS)
    ap.add_argument("--local", type=Path, default=DEFAULT_LOCAL)
    ap.add_argument("--report-dir", type=Path, default=REPORT_DIR)
    ap.add_argument("--seed", default=SEED)
    ap.add_argument("--max-embed", type=int, default=MAX_EMBED_TEXTS)
    ap.add_argument("--max-rerank", type=int, default=MAX_RERANK_CALLS)
    a = ap.parse_args(argv)
    local = _local_only(a.local)
    corpus = load_corpus(a.bundle, a.candidates, titles=a.embeddings / "doc_titles.json")
    emb = a.embeddings / "chunk_embeddings.npz"
    vectors = load_vectors(a.embeddings) if emb.is_file() else {}
    res: dict[str, Any]
    if a.cmd == "probe":
        seeds = draw_seeds(corpus, vectors=vectors, seed=a.seed)
        res = page_probe(corpus, seed=a.seed, seeds=seeds)
        _write_counts(a.report_dir / "page-probe.json", res)
    elif a.cmd == "render-g1":
        seeds = draw_seeds(corpus, vectors=vectors, seed=a.seed)
        res = render_g1(corpus, seeds, local)
        res["vectors_loaded"] = len(vectors)
        _write_counts(
            a.report_dir / "g1-render.json",
            {k: v for k, v in res.items() if k != "shards"}
            | {
                "shards": [
                    {k: v for k, v in s.items() if k in ("shard", "units", "bytes")} for s in res["shards"]
                ]
            },
        )
    elif a.cmd == "render-topup":
        res = render_topup(
            corpus,
            local,
            vectors=vectors,
            needs=parse_needs(a.need) if a.need else None,
            seed=a.seed,
            wave=a.wave,
            canon=_canon_reader(a.bundle),
            force=a.force,
        )
        _write_counts(
            a.report_dir / f"{a.wave.lower()}-render.json",
            {k: v for k, v in res.items() if k != "shards"}
            | {
                "shards": [
                    {k: v for k, v in s.items() if k in ("shard", "units", "bytes")} for s in res["shards"]
                ]
            },
        )
    elif a.cmd == "validate-g1":
        seeds = _load_seeds(local)
        items, res = validate_g1(corpus, seeds, wave_out_dirs(local, seeds), canon=_canon_reader(a.bundle))
        _write_jsonl(local / "g1-items.jsonl", items)
        _write_counts(a.report_dir / "g1-validate.json", res)
    elif a.cmd == "contexts":
        items = list(_jsonl(local / "g1-items.jsonl"))
        out, res = run_contexts_live(
            corpus, items, vectors, toml=read_toml(), max_embed=a.max_embed, max_rerank=a.max_rerank
        )
        _write_jsonl(local / "contexts.jsonl", out)
        res["contexts_sha256"] = hashlib.sha256((local / "contexts.jsonl").read_bytes()).hexdigest()
        _write_counts(a.report_dir / "contexts.json", res)
    elif a.cmd == "render-g2":
        items = list(_jsonl(local / "g1-items.jsonl"))
        contexts = list(_jsonl(local / "contexts.jsonl"))
        res = render_g2(items, contexts, local)
        _write_counts(
            a.report_dir / "g2-render.json",
            {**res, "shards": [{k: v for k, v in s.items() if k != "prompt"} for s in res["shards"]]},
        )
    else:
        items = list(_jsonl(local / "g1-items.jsonl"))
        contexts = list(_jsonl(local / "contexts.jsonl"))
        final, res = finalize(items, contexts, local / "out/G2")
        _write_jsonl(local / "final/generate-items.jsonl", (i.model_dump(mode="json") for i in final))
        res["items_sha256"] = hashlib.sha256((local / "final/generate-items.jsonl").read_bytes()).hexdigest()
        _write_counts(a.report_dir / "c2-report.json", res)
    json.dump(res, sys.stdout, indent=1, sort_keys=True, ensure_ascii=False)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
