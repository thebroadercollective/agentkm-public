"""packbuilder.select: quotas, extract selection, production batching + context, pools (synthetic table)."""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest

from packbuilder import select

EXT = {
    "batch_chunks_max": 4,
    "context_window_tokens": 65535,
    "context_margin_tokens": 8192,
    "max_tokens_per_batch": 8192,
    "max_output_tokens": 30720,
}
PROSE = {
    "en": "The dam raised the reservoir level by two metres. Engineers measured the seepage each week. ",
    "ru": "Плотина подняла уровень водохранилища на два метра. Инженеры измеряли фильтрацию еженедельно. ",
    "zh": "大坝使水库水位上升了两米。工程师每周测量渗流量。",
}
NAV = "Contents\nHome\nNext\nPrevious\nSee also\nReferences\nhttp://a\nhttp://b\nhttp://c\nCopyright"


def table(
    n_docs: int = 6, n_chunks: int = 12, nav_every: int = 5
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    chunks: list[dict[str, Any]] = []
    docs: dict[str, dict[str, Any]] = {}
    for lg in select.LANGUAGES:
        for t in select.TOPIC_ORDER:
            for d in range(n_docs):
                sha = f"{lg}-{t}-{d}".ljust(64, "0")
                docs[sha] = {
                    "doc_sha256": sha,
                    "language": lg,
                    "topic": t,
                    "candidate": True,
                    "group": None,
                    "source_type": "html",
                    "flags": {"ocr_pages": []},
                    "exclusion_reasons": [],
                }
                for s in range(n_chunks):
                    nav = s % nav_every == nav_every - 1
                    chunks.append(
                        {
                            "chunk_id": f"{sha[:16]}-{s:03d}",
                            "doc_id": f"uuid-{sha[:12]}",
                            "doc_sha256": sha,
                            "seq": s,
                            "language": lg,
                            "kind": "text",
                            "quoted": False,
                            "extract_eligible": True,
                            "retrievable": True,
                            "token_count": 30 if nav else 200,
                            "text": NAV if nav else PROSE[lg] * 6,
                            "page": s // 4 + 1,
                        }
                    )
    return chunks, docs


def test_largest_remainder() -> None:
    assert select.largest_remainder(24, select.DEFAULT_SPLIT) == {"hydro": 8, "seismo": 5, "software": 11}
    assert select.largest_remainder(2, select.DEFAULT_SPLIT) == {"hydro": 1, "seismo": 0, "software": 1}
    assert select.largest_remainder(30, select.DEFAULT_SPLIT) == {"hydro": 11, "seismo": 6, "software": 13}
    for n in range(0, 60):
        assert sum(select.largest_remainder(n, select.DEFAULT_SPLIT).values()) == n
    assert select.round_half_up(2.4) == 2 and select.round_half_up(2.5) == 3


def test_boilerplate_score_separates_nav_from_prose() -> None:
    for lg in select.LANGUAGES:
        assert select.boilerplate_score(PROSE[lg] * 6) < select.BOILERPLATE_THRESHOLD
    assert select.boilerplate_score(NAV) >= select.BOILERPLATE_THRESHOLD
    assert select.boilerplate_score("") == 1.0


def test_select_extract_quotas_caps_and_empty_expected() -> None:
    chunks, docs = table()
    sel = select.select_extract(chunks, docs, seed="s1", ext=EXT)
    assert not sel.shortfall
    for lg in select.LANGUAGES:
        mine = [p for p in sel.picks if p["language"] == lg]
        assert len(mine) == 24
        assert Counter(p["topic"] for p in mine) == {"hydro": 8, "seismo": 5, "software": 11}
        assert sum(p["empty_expected"] for p in mine) == 2
        assert Counter(p["topic"] for p in mine if p["empty_expected"]) == {"hydro": 1, "software": 1}
    per_doc = Counter(p["doc_sha256"] for p in sel.picks)
    assert max(per_doc.values()) <= 3
    # 6 docs per cell: hydro (8) uses all 6 docs, seismo (5) uses 5 distinct docs
    cell_docs = Counter((docs[s]["language"], docs[s]["topic"]) for s in per_doc)
    assert cell_docs[("en", "hydro")] == 6 and cell_docs[("en", "seismo")] == 5
    assert all(p["boilerplate_score"] >= 0.5 for p in sel.picks if p["empty_expected"])
    assert all(p["boilerplate_score"] < 0.5 for p in sel.picks if not p["empty_expected"])


def test_select_extract_is_deterministic_order_invariant_and_seeded() -> None:
    chunks, docs = table()
    a = select.select_extract(chunks, docs, seed="s1", ext=EXT)
    b = select.select_extract(list(reversed(chunks)), dict(reversed(list(docs.items()))), seed="s1", ext=EXT)
    assert a.picks == b.picks and a.docs == b.docs and a.reserve == b.reserve
    c = select.select_extract(chunks, docs, seed="s2", ext=EXT)
    assert {p["chunk_id"] for p in a.picks} != {p["chunk_id"] for p in c.picks}


def test_only_candidates_and_scorable_chunks_are_picked() -> None:
    chunks, docs = table(n_docs=4)
    bad_doc = "en-hydro-0".ljust(64, "0")
    docs[bad_doc] = dict(docs[bad_doc], candidate=False, exclusion_reasons=["group-not-kept"])
    ocr_doc = "en-hydro-1".ljust(64, "0")
    docs[ocr_doc] = dict(docs[ocr_doc], flags={"ocr_pages": [1, 2, 3]})  # every chunk is on an OCR page
    sheet = "en-hydro-2".ljust(64, "0")
    docs[sheet] = dict(docs[sheet], source_type="spreadsheet")
    for c in chunks:
        if c["doc_sha256"].startswith("en-hydro-3"):
            c["quoted"] = c["seq"] % 2 == 0
            c["language"] = "en" if c["seq"] % 3 else "und"
    sel = select.select_extract(chunks, docs, seed="s1", ext=EXT)
    hydro_en = [p for p in sel.picks if p["language"] == "en" and p["topic"] == "hydro"]
    assert {p["doc_sha256"] for p in hydro_en} == {"en-hydro-3".ljust(64, "0")}
    by_id = {c["chunk_id"]: c for c in chunks}
    for p in hydro_en:
        assert not by_id[p["chunk_id"]]["quoted"] and by_id[p["chunk_id"]]["language"] == "en"
    assert sel.shortfall  # one doc at <= 3 cannot fill 8


def test_shared_group_assertion() -> None:
    _, docs = table(n_docs=2)
    a, b = "en-hydro-0".ljust(64, "0"), "en-hydro-1".ljust(64, "0")
    docs[a]["group"] = docs[b]["group"] = "fam:x"
    with pytest.raises(ValueError, match="share exclusion group"):
        select.assert_no_shared_group([a, b], docs)
    select.assert_no_shared_group([a, a], docs)
    docs[a]["candidate"] = False
    with pytest.raises(ValueError, match="not a corpus candidate"):
        select.assert_no_shared_group([a], docs)


def test_production_batches_match_km_planner_and_rotation() -> None:
    chunks = [{"chunk_id": f"c{i}", "seq": i, "text": "x", "token_count": 100} for i in range(10)]
    p0, p1 = select.production_batches(list(reversed(chunks)), EXT)
    assert p0 == [["c0", "c1", "c2", "c3"], ["c4", "c5", "c6", "c7"], ["c8", "c9"]]
    assert p1 == [["c1", "c2", "c3", "c4"], ["c5", "c6", "c7", "c8"], ["c9", "c0"]]
    ctx, frozen = select.context_plan(["c4"], [p0, p1])
    assert frozen == [[["c4", "c5", "c6", "c7"]], [["c1", "c2", "c3", "c4"]]]
    assert ctx == ["c1", "c2", "c3", "c5", "c6", "c7"]
    big = [{"chunk_id": f"b{i}", "seq": i, "text": "x", "token_count": 20000} for i in range(3)]
    assert select.production_batches(big, EXT)[0] == [["b0", "b1"], ["b2"]]  # token budget binds


def test_select_extract_context_plans() -> None:
    chunks, docs = table()
    sel = select.select_extract(chunks, docs, seed="s1", ext=EXT)
    assert set(sel.docs) == {p["doc_sha256"] for p in sel.picks}
    for s, v in sel.docs.items():
        scored = set(v["scored_chunk_ids"])
        assert scored == {p["chunk_id"] for p in sel.picks if p["doc_sha256"] == s}
        assert not scored & set(v["context_chunk_ids"])
        members = {c for batches in v["frozen_batches"] for b in batches for c in b}
        assert members == scored | set(v["context_chunk_ids"])
        assert len(v["frozen_batches"]) == select.PASSES
        for batches in v["frozen_batches"]:
            assert all(len(b) <= EXT["batch_chunks_max"] for b in batches)
            assert scored <= {c for b in batches for c in b}


def test_generate_pools() -> None:
    chunks, docs = table(n_docs=3, n_chunks=4)
    thin = "zh-seismo-0".ljust(64, "0")
    chunks = [c for c in chunks if not (c["doc_sha256"] == thin and c["seq"] >= 2)]
    pools = select.select_generate_pools(chunks, docs, seed="s1")
    assert set(pools) == {f"{lg}/{t}" for lg in select.LANGUAGES for t in select.TOPIC_ORDER}
    assert thin not in {x["doc_sha256"] for x in pools["zh/seismo"]}  # 2 chunks < min 3
    assert len(pools["en/hydro"]) == 3 and pools == select.select_generate_pools(
        list(reversed(chunks)), docs, seed="s1"
    )


def test_feasibility_counts_only() -> None:
    chunks, docs = table()
    f = select.feasibility(chunks, docs, seed="s1")
    assert f["selection_shortfall"] == {}
    cell = f["cells"]["zh/hydro"]
    assert cell["extract_quota"] == 8 and cell["cap_ceiling"] == 18 and cell["extract_margin"] == 2.25
    blob = repr(f)
    assert "Engineers" not in blob and "Contents" not in blob
