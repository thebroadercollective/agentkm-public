"""packbuilder.contexts: tokeniser, BM25, the production-shaped selection, D4 / D6, BlockRec fields
(synthetic)."""

from __future__ import annotations

import inspect
import tomllib
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from kmeval.packs import BlockRec
from packbuilder import contexts as cx

REPO = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------------------------- tokeniser


def test_han_bigrams_match_migration_0040() -> None:
    assert cx.han_bigrams("地") == ["地"]
    assert cx.han_bigrams("地震波") == ["地震", "震波"]
    # Han runs and non-Han runs split exactly like km.han_bigrams; 々 is not Han, so it is its own run
    assert cx.tokenize("佐々木") == ["佐", "々", "木"]
    toks = cx.tokenize("断层ABC地震")
    assert toks == ["断层", "abc", "地震"]


def test_han_range_literals_agree_with_the_registry() -> None:
    import unicodedata

    from km.common.lang import SCRIPT_RANGES, Script

    ranges = SCRIPT_RANGES[Script.HAN]
    for lo, hi in ranges:
        for ch in (chr(lo), chr(hi)):  # NFC may map a compatibility ideograph to its unified twin (both Han)
            assert cx.tokenize(ch) == [unicodedata.normalize("NFC", ch)]


def test_latin_and_cyrillic_words_stemmed_and_stopworded() -> None:
    assert cx.tokenize("The pumps are pumping") == ["pump", "pump"]
    assert cx.tokenize("Плотины и плотина") == ["плотин", "плотин"]
    assert cx.tokenize("") == []


def test_bm25_ranks_matching_chunks_and_drops_zero_scores() -> None:
    bm = cx.BM25(
        [("a", "the river gauge at the dam"), ("b", "a socket parser"), ("c", "river river river flow")]
    )
    top = bm.top("river flow", 10)
    assert [c for c, _ in top] == ["c", "a"]
    assert all(s > 0 for _, s in top)
    assert bm.top("unknownterm", 5) == []


# ---------------------------------------------------------------------------------------------- selection


def _pool(n: int = 30, *, visual_at: int | None = None) -> cx.RetrievalPool:
    rng = np.random.default_rng(3)
    chunks, vecs = [], {}
    for i in range(n):
        cid = f"00000000-0000-0000-0000-{i:012d}"
        kind = "visual" if i == visual_at else "text"
        chunks.append(
            cx.PoolChunk(
                chunk_id=cid,
                doc_id=f"10000000-0000-0000-0000-{i // 5:012d}",
                doc_sha256=f"{i // 5}".ljust(64, "0"),
                text=f"chunk {i} " + ("river flow " * (i % 4)) + f"tok{i}",
                doc_title=f"Doc {i // 5}",
                source_type="techdoc",
                language="en",
                kind=kind,
                page=3 if kind == "visual" else None,
                char_start=10 * i,
                char_end=10 * i + 5,
            )
        )
        v = rng.normal(size=8)
        vecs[cid] = (v / np.linalg.norm(v)).astype(np.float32)
    return cx.RetrievalPool(chunks=chunks, vectors=vecs)


def _settings(*, tau: float = 0.5, keep_top: int = 5, dense: int = 10, fts: int = 10) -> cx.RetrievalSettings:
    toml: dict[str, Any] = {
        "retrieval": {
            "dense_top_k_text": dense,
            "dense_top_k_visual": 10,
            "fts_top_k": fts,
            "fused_top_k": 50,
            "rrf_k": 60,
            "rerank_keep_top": keep_top,
            "arm_weight_dense_text": 1.0,
            "arm_weight_dense_visual": 1.0,
            "arm_weight_fts": 1.0,
            "redesign": {
                "pool_mode": "union_quotas",
                "pool_quota_dense_text": 6,
                "pool_quota_fts": 4,
                "pool_quota_dense_visual": 0,
            },
        }
    }
    return cx.RetrievalSettings.from_toml(toml, tau=tau)


class FakeRerank:
    """Score = a fixed per-chunk value parsed from its text (``chunk <i>``): i / 30."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []

    def __call__(self, q: str, docs: list[str]) -> list[float]:
        self.calls.append((q, docs))
        return [int(d.split()[1]) / 30 for d in docs]


def test_selection_is_productions_cut_with_gold_forced_in() -> None:
    pool = _pool()
    rr = FakeRerank()
    gold = ["00000000-0000-0000-0000-000000000001"]  # score 1/30, far below tau
    res = cx.build_context("river flow", [1.0] * 8, pool, _settings(), rr, gold=gold)
    assert len(rr.calls) == 1, "exactly one rerank call per question"
    ids = [c for c, _s, _g in res.selected]
    scores = [s for _c, s, _g in res.selected]
    assert scores == sorted(scores, reverse=True), "context is in rerank-score order"
    assert gold[0] in ids and res.forced == 1
    organic = [c for c, s, g in res.selected if not g]
    assert len(organic) == res.organic <= 5, "keep_top caps the organic selection"
    assert all(s >= 0.5 for c, s, g in res.selected if not g), "tau cuts the organic selection"
    assert [g for _c, _s, g in res.selected].count(True) == 1
    # the gold chunk was scored in the SAME call (appended), so the pool's own order is unchanged
    assert len(rr.calls[0][1]) == res.pool_size + (0 if res.gold_in_pool else 1)


def test_pool_follows_production_union_quotas() -> None:
    pool = _pool()
    rr = FakeRerank()
    res = cx.build_context("river flow", [1.0] * 8, pool, _settings(), rr)
    assert res.pool_size <= 6 + 4
    assert res.arm_sizes == {"dense_text": 10, "fts": res.arm_sizes["fts"], "dense_visual": 0}


def test_gold_already_selected_is_not_forced_twice() -> None:
    pool = _pool()
    rr = FakeRerank()
    first = cx.build_context("river flow", [1.0] * 8, pool, _settings(), rr)
    top = first.selected[0][0]
    res = cx.build_context("river flow", [1.0] * 8, pool, _settings(), FakeRerank(), gold=[top])
    assert res.forced == 0 and res.gold_passing_tau == 1
    assert [g for c, _s, g in res.selected if c == top] == [True]


def test_unknown_gold_refuses() -> None:
    with pytest.raises(ValueError, match="not in the retrieval pool"):
        cx.build_context("q", [1.0] * 8, _pool(), _settings(), FakeRerank(), gold=["nope"])


def test_unanswerable_short_context_forces_seed_chunks_unmarked() -> None:
    pool = _pool()
    seeds = ["00000000-0000-0000-0000-000000000002", "00000000-0000-0000-0000-000000000003"]
    res = cx.build_context(
        "river flow", [1.0] * 8, pool, _settings(tau=0.99), FakeRerank(), answerable=False, seed_chunks=seeds
    )
    assert res.d6_short and res.forced == 2
    assert not any(g for _c, _s, g in res.selected), "unanswerable items carry no gold evidence"
    res2 = cx.build_context(
        "river flow", [1.0] * 8, pool, _settings(tau=0.0), FakeRerank(), answerable=False, seed_chunks=seeds
    )
    assert not res2.d6_short and res2.forced == 0 and res2.organic >= 3


def test_block_records_are_blockrecs_with_production_page_rule() -> None:
    pool = _pool(visual_at=29)
    res = cx.build_context(
        "chunk",
        [1.0] * 8,
        pool,
        _settings(tau=0.0, keep_top=50),
        FakeRerank(),
        gold=[pool.chunks[29].chunk_id],
    )
    recs = cx.block_records(res, pool)
    for r in recs:
        BlockRec.model_validate(r)
    vis = [r for r in recs if r["visual"]]
    assert vis and vis[0]["page"] == 3
    assert all(r["page"] is None for r in recs if not r["visual"])
    assert [r["gold_evidence"] for r in recs].count(True) == 1


def test_settings_read_from_km_toml() -> None:
    toml = tomllib.loads((REPO / "km.toml").read_text(encoding="utf-8"))
    s = cx.RetrievalSettings.from_toml(toml, tau=0.5)
    r = toml["retrieval"]
    assert (s.rrf_k, s.keep_top, s.dense_top_k_text, s.fts_top_k) == (
        r["rrf_k"],
        r["rerank_keep_top"],
        r["dense_top_k_text"],
        r["fts_top_k"],
    )
    # production's pool helper accepts the real config (the quota bounds hold)
    from km.retrieval.pool import resolved_quotas

    assert resolved_quotas(s.cfg)


def test_cut_rule_mirrors_production_source() -> None:
    """Drift guard: production's rerank_head cut is ``score >= tau`` then ``[:keep_top]``."""
    from km.retrieval import hybrid

    src = inspect.getsource(hybrid.run_point_path)
    assert "r.rerank_score >= tau][:keep_top]" in src
    assert 'rrf_fuse(arms, k=int(cfg_value(cfg, "retrieval.rrf_k")), weights=weights)' in src
