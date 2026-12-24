"""Frozen generate-suite contexts (plan Rev 2 §5 wave W-C; DESIGN §5.2 "Frozen contexts", D4, D6).

Per question, the context is built the way production's point path builds it
(``km.retrieval.hybrid.run_point_path``), but over the EVAL CORPUS only (the item's language pool,
plus the question language's pool for a cross-lingual item):

1. **Arms.**
   * dense text: cosine of the question's bge-m3 embedding (``km-embed-text-retrieval`` via the gateway, the
     same call production makes) against the STORED production chunk embeddings exported read-only from the
     clone (``export_embeddings``), top ``[retrieval].dense_top_k_text``;
   * FTS: a faithful STAND-IN for Postgres FTS. Production runs ``websearch_to_tsquery`` in the english AND
     russian configs (+ the Han-bigram leg when the query carries Han) over ``chunks.tsv``; here it is BM25
     over
     the pool chunks with the same per-script tokenisation shape (Latin/Cyrillic words with a light stemmer;
     zh
     by overlapping Han bigrams exactly as ``km.han_bigrams``), top ``[retrieval].fts_top_k``. Deviation
     ``D-ctx-fts-bm25`` (production's live FTS slot is also the LLM-keyword leg, ``keyword_mode = llm_terms``,
     which needs a km-generate call kmeval's build does not make);
   * dense visual: EMPTY (``D-ctx-novisual``: the visual-embedding column is not exported; visual chunks still
     compete in the text arms when they carry a text embedding).
2. **Fuse + pool**: production's own ``km.retrieval.fuse.rrf_fuse`` (``rrf_k``, arm weights) and
   ``km.retrieval.pool.build_rerank_pool`` (``pool_mode`` + quotas) on the real km.toml.
3. **Rerank**: one km-rerank call per question through the gateway over the pool (+ the gold chunks, so their
   score is known; a cross-encoder scores each pair independently, so adding them changes no other score).
4. **Cut**: production's rule, ``score >= tau`` then ``[:rerank_keep_top]`` (tau from
   ``[retrieval.rerank_by_model."<engine root>"]``).
5. **D4**: every gold evidence chunk is forced in (``gold_evidence=True``), placed at its rerank-score
position.
6. **D6**: an unanswerable item's context must hold at least ``min_adjacent`` organically selected chunks
(they
   passed tau) -- a context with fewer is recorded ``d6_short`` (the seed passages are then forced in, so the
   question still meets topic-adjacent text) and the W-G2 audit sees it.

Everything here is pure (no DB, no network): the embedder and reranker are injected callables, so the unit
tests run on synthetic data with fakes, and the live leg is ``build_generate contexts``.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import numpy as np

# ------------------------------------------------------------------------------------------ tokeniser

#: Han ranges = km.common.lang.SCRIPT_RANGES[Script.HAN] = migration 0040's literals.
_HAN = "㐀-䶿一-鿿豈-﫿\U00020000-\U0002fa1f"
_RUN = re.compile(f"([{_HAN}]+)|([^{_HAN}]+)")
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_CYR = re.compile("[Ѐ-ӿ]")

#: Small stopword sets (Postgres 'english' / 'russian' drop stopwords; these are the commonest of each list).
_STOP_EN = frozenset(
    (
        "a an and are as at be been but by can could did do does for from had has have how i if in into "
        "is it its may more most no not of on or our should so such than that the their them then there "
        "these they this to was we were what when where which while who why will with would you your"
    ).split()
)
_STOP_RU = frozenset(
    (
        "и в во не что он на я с со как а то все она так его но да ты к у же вы за бы по только ее мне "
        "было вот от меня еще нет о из ему теперь когда даже ну вдруг ли если уже или ни быть был него до "
        "вас нибудь опять уж вам ведь там потом себя ничего ей может они тут где есть надо ней для мы "
        "тебя их чем была сам чтобы без будто чего раз тоже себе под будет ж тогда кто этот того потому "
        "этого какой совсем ним здесь этом один почти мой тем чтоб нее сейчас были куда зачем всех "
        "никогда можно при наконец два об другой хоть после над больше тот через эти нас про всего них "
        "какая много разве три эту моя впрочем хорошо свою этой перед иногда лучше чуть том нельзя такой "
        "им более всегда конечно всю между каков какие каких"
    ).split()
)
_SUFFIX_EN = ("ations", "ation", "ingly", "ings", "ing", "edly", "ies", "ied", "ed", "es", "ly", "s")
_SUFFIX_RU = (
    "ениями",
    "ением",
    "ениях",
    "ения",
    "ение",
    "ости",
    "ость",
    "ами",
    "ями",
    "ого",
    "его",
    "ому",
    "ему",
    "ыми",
    "ими",
    "ая",
    "яя",
    "ой",
    "ей",
    "ий",
    "ый",
    "ое",
    "ее",
    "ые",
    "ие",
    "ов",
    "ев",
    "ах",
    "ях",
    "ам",
    "ям",
    "ом",
    "ем",
    "ую",
    "юю",
    "а",
    "я",
    "ы",
    "и",
    "у",
    "ю",
    "е",
    "о",
)


def _stem(w: str) -> str:
    """A light suffix stripper standing in for the Snowball stemmers (english / russian) of Postgres FTS."""
    suffixes = _SUFFIX_RU if _CYR.search(w) else _SUFFIX_EN
    for s in suffixes:
        if len(w) - len(s) >= 3 and w.endswith(s):
            return w[: -len(s)]
    return w


def han_bigrams(run: str) -> list[str]:
    """``km.han_bigrams`` on ONE maximal Han run: a lone ideograph indexes as itself, else overlapping
    bigrams."""
    return [run] if len(run) == 1 else [run[i : i + 2] for i in range(len(run) - 1)]


def tokenize(text: str) -> list[str]:
    """FTS terms of ``text``: Han runs -> overlapping bigrams (migration 0040); every other run -> lower-cased
    words, stopwords dropped, lightly stemmed (the english+russian configs production unions). One function
    for
    documents AND queries, so write/read segmentation is symmetric as in production."""
    out: list[str] = []
    for han, other in _RUN.findall(unicodedata.normalize("NFC", text)):
        if han:
            out.extend(han_bigrams(han))
            continue
        for w in _WORD.findall(other.lower()):
            if w in _STOP_EN or w in _STOP_RU:
                continue
            out.append(_stem(w))
    return out


# ------------------------------------------------------------------------------------------ BM25


class BM25:
    """Okapi BM25 (k1 1.2, b 0.75) over a fixed chunk list; ``top(query, k)`` -> [(chunk_id, score)]."""

    def __init__(self, docs: Sequence[tuple[str, str]], *, k1: float = 1.2, b: float = 0.75) -> None:
        self.ids = [d[0] for d in docs]
        self.k1, self.b = k1, b
        self.tf: list[Counter[str]] = [Counter(tokenize(t)) for _, t in docs]
        self.len = [sum(c.values()) for c in self.tf]
        self.avg = (sum(self.len) / len(self.len)) if self.len else 0.0
        self.postings: dict[str, list[tuple[int, int]]] = {}
        for i, c in enumerate(self.tf):
            for t, f in c.items():
                self.postings.setdefault(t, []).append((i, f))
        n = len(docs)
        self.idf = {t: math.log(1 + (n - len(p) + 0.5) / (len(p) + 0.5)) for t, p in self.postings.items()}

    def scores(self, query: str) -> list[float]:
        out = [0.0] * len(self.ids)
        for t in dict.fromkeys(tokenize(query)):
            idf = self.idf.get(t)
            if idf is None:
                continue
            for i, f in self.postings[t]:
                norm = self.k1 * (1 - self.b + self.b * self.len[i] / self.avg)
                out[i] += idf * f * (self.k1 + 1) / (f + norm)
        return out

    def top(self, query: str, k: int) -> list[tuple[str, float]]:
        sc = self.scores(query)
        order = sorted((i for i, s in enumerate(sc) if s > 0), key=lambda i: (-sc[i], self.ids[i]))
        return [(self.ids[i], sc[i]) for i in order[:k]]


# ------------------------------------------------------------------------------------------ the pool


@dataclass
class PoolChunk:
    """One retrievable chunk of the eval corpus, with the BlockRec fields."""

    chunk_id: str
    doc_id: str
    doc_sha256: str
    text: str
    doc_title: str
    source_type: str
    language: str
    kind: str
    page: int | None
    char_start: int
    char_end: int


@dataclass
class RetrievalPool:
    """The eval corpus of one retrieval universe: its chunks, their stored embeddings (L2-normalised rows; a
    chunk without a stored embedding is FTS-only, as in production) and its BM25 index."""

    chunks: list[PoolChunk]
    vectors: dict[str, np.ndarray]
    _bm25: BM25 | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.by_id = {c.chunk_id: c for c in self.chunks}
        self.dense_ids = [c.chunk_id for c in self.chunks if c.chunk_id in self.vectors]
        self.mat = (
            np.stack([self.vectors[i] for i in self.dense_ids]).astype(np.float32)
            if self.dense_ids
            else np.zeros((0, 1), dtype=np.float32)
        )

    @property
    def bm25(self) -> BM25:
        if self._bm25 is None:
            self._bm25 = BM25([(c.chunk_id, c.text) for c in self.chunks])
        return self._bm25

    def dense_top(self, qvec: Sequence[float], k: int) -> list[tuple[str, float]]:
        if not self.dense_ids:
            return []
        q = np.asarray(qvec, dtype=np.float32)
        q = q / (np.linalg.norm(q) or 1.0)
        sc = self.mat @ q
        order = sorted(range(len(self.dense_ids)), key=lambda i: (-float(sc[i]), self.dense_ids[i]))[:k]
        return [(self.dense_ids[i], float(sc[i])) for i in order]


# ------------------------------------------------------------------------------------------ settings


@dataclass(frozen=True)
class RetrievalSettings:
    dense_top_k_text: int
    fts_top_k: int
    rrf_k: int
    keep_top: int
    tau: float
    weights: dict[str, float]
    cfg: dict[str, Any]  # the raw km.toml dict (production's pool helpers read it)

    @classmethod
    def from_toml(cls, toml: Mapping[str, Any], *, tau: float) -> RetrievalSettings:
        r = toml["retrieval"]
        from km.retrieval.types import ARM_DENSE_TEXT, ARM_DENSE_VISUAL, ARM_FTS

        return cls(
            dense_top_k_text=int(r["dense_top_k_text"]),
            fts_top_k=int(r["fts_top_k"]),
            rrf_k=int(r["rrf_k"]),
            keep_top=int(r["rerank_keep_top"]),
            tau=float(tau),
            weights={
                ARM_DENSE_TEXT: float(r["arm_weight_dense_text"]),
                ARM_DENSE_VISUAL: float(r["arm_weight_dense_visual"]),
                ARM_FTS: float(r["arm_weight_fts"]),
            },
            cfg=dict(toml),
        )


Reranker = Callable[[str, list[str]], list[float]]


@dataclass
class ContextResult:
    selected: list[tuple[str, float, bool]]  # (chunk_id, rerank score, gold_evidence) in context order
    pool_size: int
    organic: int  # chunks that passed tau (and keep_top) on their own
    forced: int  # gold chunks forced in (D4) or seed chunks forced in (D6 shortfall)
    gold_in_pool: int
    gold_passing_tau: int
    d6_short: bool = False
    arm_sizes: dict[str, int] = field(default_factory=dict)


def build_context(
    question: str,
    qvec: Sequence[float],
    pool: RetrievalPool,
    settings: RetrievalSettings,
    rerank: Reranker,
    *,
    gold: Sequence[str] = (),
    answerable: bool = True,
    seed_chunks: Sequence[str] = (),
    min_adjacent: int = 3,
) -> ContextResult:
    """Production's point-path selection over ``pool`` (module docstring), then D4 / D6."""
    from km.retrieval.fuse import rrf_fuse
    from km.retrieval.pool import build_rerank_pool
    from km.retrieval.qlang import normalize_query
    from km.retrieval.types import ARM_DENSE_TEXT, ARM_DENSE_VISUAL, ARM_FTS, ArmCandidate

    nq = normalize_query(question)
    dense = pool.dense_top(qvec, settings.dense_top_k_text)
    fts = pool.bm25.top(nq, settings.fts_top_k)
    arms = {
        ARM_DENSE_TEXT: [ArmCandidate(UUID(c), s, i + 1) for i, (c, s) in enumerate(dense)],
        ARM_DENSE_VISUAL: [],
        ARM_FTS: [ArmCandidate(UUID(c), s, i + 1) for i, (c, s) in enumerate(fts)],
    }
    fused = rrf_fuse(arms, k=settings.rrf_k, weights=settings.weights)
    rpool = [str(f.chunk_id) for f in build_rerank_pool(fused, arms, settings.cfg)]
    missing = [g for g in gold if g not in pool.by_id]
    if missing:
        raise ValueError(f"gold chunk(s) not in the retrieval pool: {len(missing)}")
    extra = [g for g in dict.fromkeys([*gold, *seed_chunks]) if g not in set(rpool)]
    docs_ids = rpool + extra
    scores = rerank(nq, [pool.by_id[c].text for c in docs_ids]) if docs_ids else []
    if len(scores) != len(docs_ids):
        raise ValueError(f"rerank returned {len(scores)} scores for {len(docs_ids)} docs")
    score = dict(zip(docs_ids, (float(s) for s in scores), strict=True))
    reranked = sorted(rpool, key=lambda c: (-score[c], UUID(c).hex))
    organic = [c for c in reranked if score[c] >= settings.tau][: settings.keep_top]
    forced_ids: list[str] = []
    d6_short = False
    if answerable:
        forced_ids = [g for g in dict.fromkeys(gold) if g not in organic]
    elif len(organic) < min_adjacent:
        d6_short = True
        forced_ids = [s for s in dict.fromkeys(seed_chunks) if s not in organic]
    keep = set(organic) | set(forced_ids)
    order = sorted(keep, key=lambda c: (-score[c], UUID(c).hex))
    # gold_evidence marks every GOLD chunk (forced or organic); an unanswerable item has no gold, so its
    # D6-forced seed chunks are never marked
    gold_set = set(gold) if answerable else set()
    return ContextResult(
        selected=[(c, score[c], c in gold_set) for c in order],
        pool_size=len(rpool),
        organic=len(organic),
        forced=len(forced_ids),
        gold_in_pool=sum(1 for g in set(gold) if g in set(rpool)),
        gold_passing_tau=sum(1 for g in set(gold) if g in set(organic)),
        d6_short=d6_short,
        arm_sizes={"dense_text": len(dense), "fts": len(fts), "dense_visual": 0},
    )


def block_records(result: ContextResult, pool: RetrievalPool) -> list[dict[str, Any]]:
    """``packs.BlockRec`` dicts in context order (cite ids are assigned by km at compose time). ``page`` is
    carried for visual chunks only, as production's ``build_blocks`` does."""
    out: list[dict[str, Any]] = []
    for cid, _s, gold in result.selected:
        c = pool.by_id[cid]
        visual = c.kind == "visual"
        out.append(
            {
                "chunk_id": c.chunk_id,
                "doc_id": c.doc_id,
                "text": c.text,
                "doc_title": c.doc_title,
                "source_type": c.source_type,
                "language": c.language,
                "page": c.page if visual else None,
                "char_start": c.char_start,
                "char_end": c.char_end,
                "visual": visual,
                "gold_evidence": bool(gold),
            }
        )
    return out
