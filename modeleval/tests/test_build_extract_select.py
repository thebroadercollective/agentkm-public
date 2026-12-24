"""select.select_extract_batches (DESIGN §4.4a batch items), on a synthetic chunk table + the km planner."""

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
    "en": "The weir lifted the pond level by three metres. Staff logged the inflow every day. ",
    "ru": "Запруда подняла уровень пруда на три метра. Сотрудники ежедневно записывали приток. ",
    "zh": "堰使池塘水位上升了三米。工作人员每天记录入流量。",
}
NAV = "Contents\nHome\nNext\nPrevious\nSee also\nReferences\nhttp://a\nhttp://b\nhttp://c\nCopyright"


def table(
    n_docs: int = 5,
    n_chunks: int = 10,
    nav_at: tuple[int, ...] = (5,),
    table_at: tuple[int, ...] = (2,),
    source_type: str = "html",
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    chunks: list[dict[str, Any]] = []
    docs: dict[str, dict[str, Any]] = {}
    for lg in select.LANGUAGES:
        for t in select.TOPIC_ORDER:
            for d in range(n_docs):
                sha = f"{lg}-{t}-{d}".ljust(64, "0")
                docs[sha] = {
                    "doc_sha256": sha,
                    "doc_id": f"uuid-{sha[:12]}",
                    "language": lg,
                    "topic": t,
                    "candidate": True,
                    "group": None,
                    "source_type": source_type,
                    "status": "active",
                    "doc_extract_eligible": True,
                    "flags": {"ocr_pages": []},
                    "exclusion_reasons": [],
                }
                for s in range(n_chunks):
                    nav = s in nav_at
                    chunks.append(
                        {
                            "chunk_id": f"{sha[:16]}-{s:03d}",
                            "doc_id": f"uuid-{sha[:12]}",
                            "doc_sha256": sha,
                            "seq": s,
                            "language": lg,
                            "kind": "table" if s in table_at else "text",
                            "quoted": False,
                            "extract_eligible": True,
                            "retrievable": True,
                            "token_count": 30 if nav else 200,
                            "text": NAV if nav else PROSE[lg] * 6,
                            "page": s // 4 + 1,
                        }
                    )
    return chunks, docs


def run(chunks: list[dict[str, Any]], docs: dict[str, dict[str, Any]], **kw: Any) -> select.BatchSelection:
    return select.select_extract_batches(chunks, docs, seed=kw.pop("seed", "s"), ext=EXT, **kw)


def test_quotas_distinct_docs_and_exact_24_per_language() -> None:
    sel = run(*table())
    assert not sel.shortfall
    c = sel.counts()
    for lg in select.LANGUAGES:
        assert c[lg]["batches"] == 6 and c[lg]["chunks"] == 24
        assert c[f"{lg}/hydro"]["batches"] == 2
        assert c[f"{lg}/seismo"]["batches"] == 1
        assert c[f"{lg}/software"]["batches"] == 3
    assert len({p["doc_sha256"] for p in sel.picks}) == len(sel.picks) == 18
    assert all(p["size"] == 4 for p in sel.picks)


def test_batches_are_the_production_pass0_plan() -> None:
    chunks, docs = table()
    sel = run(chunks, docs)
    for p in sel.picks:
        doc = [c for c in chunks if c["doc_sha256"] == p["doc_sha256"]]
        plan = select.pass0_batches(doc, EXT, head_len=0)
        assert p["chunk_ids"] == plan[p["batch_index"]]
        assert p["seqs"] == sorted(p["seqs"])


def test_one_empty_slot_and_one_table_batch_per_language() -> None:
    sel = run(*table())
    for lg in select.LANGUAGES:
        mine = [p for p in sel.picks if p["language"] == lg]
        assert sum(p["empty_slot"] for p in mine) == 1
        assert all(p["empty_candidates"] for p in mine if p["empty_slot"])
        assert any(p["table_chunks"] for p in mine)
        # normal slots prefer batches without empty candidates
        assert all(not p["empty_candidates"] for p in mine if not p["empty_slot"])


def test_no_empty_candidates_records_shortfall() -> None:
    sel = run(*table(nav_at=()))
    assert sel.shortfall == {f"{lg}/empty_batch": 1 for lg in select.LANGUAGES}
    assert sum(p["size"] for p in sel.picks) == 72


def test_ocr_page_language_and_ineligible_batches_rejected() -> None:
    chunks, docs = table(n_docs=2, n_chunks=4)
    sha = next(s for s in docs if s.startswith("en-hydro-0"))
    docs[sha]["flags"]["ocr_pages"] = [1]  # page 1 = seq 0..3 -> its only batch
    sha2 = next(s for s in docs if s.startswith("en-hydro-1"))
    for c in chunks:
        if c["doc_sha256"] == sha2 and c["seq"] == 1:
            c["language"] = "ru"
    sel = run(chunks, docs)
    assert sel.census["batch_ocr_page"] == 1 and sel.census["batch_language"] == 1
    assert sel.shortfall.get("en/hydro") == 2
    assert not any(p["doc_sha256"] in (sha, sha2) for p in sel.picks)


def test_quoted_chunk_is_not_planned_so_the_batch_skips_it() -> None:
    chunks, docs = table(n_docs=1, n_chunks=5, nav_at=())
    sha = next(s for s in docs if s.startswith("zh-seismo-0"))
    for c in chunks:
        if c["doc_sha256"] == sha and c["seq"] == 1:
            c["quoted"] = True
    sel = run(chunks, docs)
    p = next(p for p in sel.picks if p["doc_sha256"] == sha)
    assert p["seqs"] == [0, 2, 3, 4]  # consecutive ELIGIBLE chunks, as production plans them


def test_size_bounds_and_short_docs() -> None:
    sel = run(*table(n_chunks=3, nav_at=()))
    assert all(p["size"] == 3 for p in sel.picks)
    sel1 = run(*table(n_chunks=1, nav_at=()))
    assert not sel1.picks and sel1.census["batch_size"] == 45


def test_doc_gates_and_reference_plane() -> None:
    chunks, docs = table(source_type="paper")
    sel = run(chunks, docs)
    assert not sel.picks and sel.census["doc_reference_plane_skipped"] == 45
    assert len(run(chunks, docs, allow_reference_plane=True).picks) == 18
    chunks, docs = table()
    for d in docs.values():
        d["status"] = "rejected"
    assert not run(chunks, docs).picks
    chunks, docs = table(source_type="spreadsheet")
    assert not run(chunks, docs).picks


def test_deterministic_order_invariant_seed_sensitive() -> None:
    chunks, docs = table(n_docs=8)
    a = run(chunks, docs)
    b = run(list(reversed(chunks)), dict(reversed(list(docs.items()))))
    assert a.picks == b.picks
    seeds = {tuple(p["item_id"] for p in run(chunks, docs, seed=f"seed-{i}").picks) for i in range(5)}
    assert len(seeds) > 1


def test_head_len_reaches_the_planner() -> None:
    chunks, docs = table(n_docs=1, n_chunks=4, nav_at=())
    for c in chunks:
        c["token_count"] = 12000
    # 4 x 12000 + 8192 reserve fits 57343 only without a big head; a 40k-char head (10k tokens) splits it
    small = run(chunks, docs)
    big = run(chunks, docs, head_len_of=lambda _s: 40000)
    assert {p["size"] for p in small.picks} == {4}
    assert {p["size"] for p in big.picks} == {3}


def test_shared_group_raises() -> None:
    chunks, docs = table(n_docs=1)
    for d in docs.values():
        if d["language"] == "en":
            d["group"] = "g-1"
    with pytest.raises(ValueError, match="share exclusion group"):
        run(chunks, docs)


def test_reserve_never_overlaps_picks() -> None:
    sel = run(*table(n_docs=6))
    picked = {p["doc_sha256"] for p in sel.picks}
    assert sel.reserve and not picked & {r["doc_sha256"] for r in sel.reserve}
    assert Counter(f"{r['language']}/{r['topic']}" for r in sel.reserve).most_common(1)[0][1] <= 2
