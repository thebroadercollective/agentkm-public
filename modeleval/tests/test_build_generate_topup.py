"""packbuilder.build_generate W-G1 top-up (wave G1T, lane L3d) on the synthetic bundle: the prose and
coherence rules, needs + topic plan, fresh seeds (no chunk reuse), the G1T render, validate-g1 over G1 u G1T,
the position-based context order, and the validate_gold core swap."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from packbuilder import build_generate as bg
from tests.test_build_generate_fixture import make_bundle
from tests.test_build_generate_pipeline import (  # pyright: ignore[reportPrivateUsage]
    QUESTION,
    _authored,
    lang_of,
)


@pytest.fixture
def fx(tmp_path: Path) -> dict[str, Any]:
    f = make_bundle(tmp_path)
    f["corpus"] = bg.load_corpus(f["bundle"], f["candidates"], titles=tmp_path / "none.json")
    return f


# ---------------------------------------------------------------------------------------------- prose rule


def test_prose_rule_rejects_lists_code_tables_and_short_text() -> None:
    prose = "The river rose. The dam held firm. Engineers measured the flow twice a day."
    base = {"kind": "text", "code_share": 0.0}
    assert bg.prose_ok({**base, "text": prose})
    assert not bg.prose_ok({**base, "text": "The river rose. The dam held."}), "< 3 sentences"
    assert not bg.prose_ok({**base, "kind": "table", "text": prose})
    assert not bg.prose_ok({**base, "code_share": 0.4, "text": prose})
    listy = "\n".join(f"- item {k} is here. And more. And more." for k in range(5))
    assert bg.markup_share(listy) == 1.0 and not bg.prose_ok({**base, "text": listy})
    table = "| a | b |\n| 1 | 2 |\n" + prose
    assert bg.markup_share(table) == pytest.approx(2 / 3)
    assert bg.sentence_count("一句。两句！三句？") == 3
    assert bg.sentence_count("v1.2 and 3.5 are versions") == 0, "a dot inside a number ends no sentence"
    two = "The river rose sharply during the spring flood season. The dam held without any reported damage."
    assert not bg.prose_ok({**base, "text": two}) and bg.relaxed_prose_ok({**base, "text": two})
    assert not bg.relaxed_prose_ok({**base, "code_share": 0.4, "text": prose})


def test_tfidf_shared_terms_and_cosine() -> None:
    tf = bg.TfIdf(
        {
            "a": "reservoir sediment flushing reservoir sediment turbine",
            "b": "reservoir sediment flushing gates opened",
            "c": "python parser module socket",
            "d": "python parser tokenizer",
        }
    )
    assert tf.cos("a", "b") > 0.3 and tf.cos("a", "c") == 0.0
    assert tf.shared("a", "b") >= 2 and tf.shared("a", "c") == 0
    assert "turbine" not in tf.vocab, "a term one chunk carries can never be shared"
    assert not any(
        ch.isdigit() for w in bg.TfIdf({"x": "12 345 gauge", "y": "12 345 gauge"}).vocab for ch in w
    )


# ---------------------------------------------------------------------------------------------- needs


def test_needs_parse_and_topic_plan() -> None:
    items = [{"language": "ru", "family": "synthesis", "topic": "hydro"}] * 4 + [
        {"language": "en", "family": "point", "topic": "hydro"}
    ] * 15
    needs = bg.topup_needs(items)
    assert needs["ru/synthesis"] == 8 and needs["en/point"] == 0 and needs["zh/cross"] == 6
    assert len(needs) == 12
    assert bg.parse_needs(["ru/synthesis=3", "zh/point=0"]) == {"ru/synthesis": 3, "zh/point": 0}
    for bad in ("xx/point=1", "ru/other=1", "ru/point=-1", "ru/point"):
        with pytest.raises(ValueError):
            bg.parse_needs([bad])
    want = bg.largest_remainder(12, bg.SPLIT)  # the 35/20/45 split of quota + 2
    plan = bg.topic_plan(8, 12, {"hydro": want["hydro"]})  # hydro full -> only seismo / software
    assert Counter(plan) == {"seismo": want["seismo"], "software": want["software"]}
    assert plan[0] == "software", "the largest deficit first"
    assert len(bg.topic_plan(3, 12, {"hydro": 9, "seismo": 9, "software": 9})) == 3


# ---------------------------------------------------------------------------------------------- draw


def _g1(fx: dict[str, Any]) -> list[bg.Seed]:
    return bg.draw_seeds(fx["corpus"], vectors=fx["vectors"])


def test_topup_seeds_are_fresh_and_continue_ranks(fx: dict[str, Any]) -> None:
    prior = _g1(fx)
    needs = {"ru/synthesis": 4, "en/point": 2, "zh/unanswerable": 2, "en/cross": 2, "ru/cross": 1}
    seeds, diag = bg.draw_topup_seeds(fx["corpus"], needs, prior, [], vectors=fx["vectors"])
    by = Counter(f"{s.language}/{s.family}" for s in seeds)
    assert dict(by) == needs and diag["seeds"] == sum(needs.values())
    used = {c for s in prior for c in s.chunk_ids}
    assert not used & {c for s in seeds for c in s.chunk_ids}, "no chunk of any G1 seed is re-used"
    assert all(s.wave == "G1T" and s.seed_id.startswith("g1t-") for s in seeds)
    assert not {s.seed_id for s in seeds} & {s.seed_id for s in prior}
    for cell in needs:
        lg, fam = cell.split("/")
        base = max(s.rank for s in prior if s.language == lg and s.family == fam) + 1
        assert sorted(s.rank for s in seeds if s.language == lg and s.family == fam) == list(
            range(base, base + needs[cell])
        )
    for s in seeds:
        if s.family == "synthesis":
            fams = {fx["corpus"].docs[d]["family"] for d in s.doc_shas}
            assert len(fams) == 3 and 3 <= len(s.chunk_ids) <= 6
    assert diag["cells"]["ru/synthesis"]["coherence_min"] >= bg.MIN_COHERENCE
    ql = Counter(s.question_language for s in seeds if s.family == "cross" and s.language == "en")
    assert ql == {"ru": 1, "zh": 1}, "en cross alternates ru / zh"
    assert [s.question_language for s in seeds if s.family == "cross" and s.language == "ru"] == ["en"]
    again, _ = bg.draw_topup_seeds(fx["corpus"], needs, prior, [], vectors=fx["vectors"])
    assert [s.to_json() for s in again] == [s.to_json() for s in seeds], "deterministic"


def test_topup_topics_follow_the_cell_deficit(fx: dict[str, Any]) -> None:
    prior = _g1(fx)
    have = [{"language": "en", "family": "point", "topic": "hydro", "question_language": "en"}] * 4
    seeds, _ = bg.draw_topup_seeds(fx["corpus"], {"en/point": 3}, prior, have, vectors=fx["vectors"])
    want = bg.largest_remainder(12, bg.SPLIT)
    assert "hydro" not in {s.topic for s in seeds}, "the full topic gets no top-up seed"
    assert (
        Counter(s.topic for s in seeds) == Counter(bg.topic_plan(3, 12, {"hydro": 4})) and want["hydro"] == 4
    )


def _mini_corpus(texts_by_doc: list[list[str]]) -> bg.Corpus:
    docs, chunks = {}, {}
    for d, texts in enumerate(texts_by_doc):
        sha = f"{d:064d}"
        docs[sha] = {
            "doc_sha256": sha,
            "doc_id": f"doc{d}",
            "status": "active",
            "language": "en",
            "topic": "hydro",
            "family": f"fam:{d}",
            "flags": {},
            "filename": f"d{d}.html",
        }
        chunks[sha] = [
            {
                "chunk_id": f"c{d}-{k}",
                "doc_sha256": sha,
                "doc_id": f"doc{d}",
                "seq": k,
                "kind": "text",
                "language": "en",
                "text": t,
                "retrievable": True,
                "quoted": False,
                "token_count": 120,
                "page": None,
                "code_share": 0.0,
                "char_start": 0,
                "char_end": len(t),
            }
            for k, t in enumerate(texts)
        ]
    return bg.Corpus(docs=docs, chunks=chunks)


def _prose(words: str, n: int = 4) -> str:
    return " ".join(f"The {words} item {k} was recorded in the survey log." for k in range(n))


def test_coherence_rule_refuses_unrelated_docs_and_copies() -> None:
    # three docs with disjoint vocabularies: no shared subject (filler words appear in every chunk and so
    # weigh little, but the subject terms never meet)
    unrelated = _mini_corpus(
        [
            [_prose("reservoir sediment"), _prose("reservoir turbine")],
            [_prose("python parser"), _prose("python socket")],
            [_prose("fault rupture"), _prose("fault aftershock")],
        ]
    )
    pk = bg._Picker(unrelated, {}, "s", chunk_ok=bg.prose_ok)  # pyright: ignore[reportPrivateUsage]
    docs = sorted(unrelated.docs)
    seed, d = bg._draw_synthesis_coherent(pk, "en", "hydro", docs, 0, "s", "g1t-", {})  # pyright: ignore[reportPrivateUsage]
    assert seed is None and d["reason"] in ("no-shared-subject", "below-min-coherence")
    copies = _mini_corpus([[_prose("reservoir sediment flushing")]] * 3)
    pk = bg._Picker(copies, {}, "s", chunk_ok=bg.prose_ok)  # pyright: ignore[reportPrivateUsage]
    seed, d = bg._draw_synthesis_coherent(pk, "en", "hydro", sorted(copies.docs), 0, "s", "g1t-", {})  # pyright: ignore[reportPrivateUsage]
    assert seed is None, "three copies of one text are not three sources"
    shared = _mini_corpus(
        [
            [_prose("reservoir sediment flushing turbine"), _prose("python parser socket")],
            [_prose("reservoir sediment spillway gates"), _prose("fault rupture aftershock")],
            [_prose("sediment flushing spillway turbine"), _prose("socket module library")],
            [_prose("aftershock tremor rupture"), _prose("library tokenizer parser")],
        ]
    )
    pk = bg._Picker(shared, {}, "s", chunk_ok=bg.prose_ok)  # pyright: ignore[reportPrivateUsage]
    seed, d = bg._draw_synthesis_coherent(pk, "en", "hydro", sorted(shared.docs), 0, "s", "g1t-", {})  # pyright: ignore[reportPrivateUsage]
    assert seed is not None and d["coherence"] >= bg.MIN_COHERENCE
    assert {c.split("-")[0] for c in seed.chunk_ids} == {"c0", "c1", "c2"}, "the one-subject docs win"
    assert all(c.endswith("-0") for c in seed.chunk_ids), "the off-subject chunks never join"


def test_pages_raise_a_triple_score() -> None:
    off = ("python parser socket", "socket module parser", "python module socket", "parser python module")
    corpus = _mini_corpus(
        [
            [_prose("reservoir sediment flushing turbine"), _prose(off[0])],
            [_prose("reservoir sediment spillway turbine"), _prose(off[1])],
            [_prose("sediment flushing spillway reservoir"), _prose(off[2])],
            [_prose("reservoir flushing spillway turbine"), _prose(off[3])],
        ]
    )
    docs = sorted(corpus.docs)
    idx = {docs[3]: [{"strict": True}], docs[0]: [{"strict": True}], docs[1]: [{"strict": False}]}
    pk = bg._Picker(corpus, {}, "s", chunk_ok=bg.prose_ok)  # pyright: ignore[reportPrivateUsage]
    seed, d = bg._draw_synthesis_coherent(pk, "en", "hydro", docs, 0, "s", "g1t-", idx)  # pyright: ignore[reportPrivateUsage]
    assert seed is not None and d["docs_with_page"] == 3 and docs[2] not in seed.doc_shas


# ------------------------------------------------------------------------------------- render + validate


def _write_g1_outputs(fx: dict[str, Any], seeds: list[bg.Seed], local: Path, refuse: set[str]) -> None:
    out = local / "out/G1"
    out.mkdir(parents=True, exist_ok=True)
    lines = []
    for s in seeds:
        if s.seed_id in refuse:
            lines.append({"unit_id": s.seed_id, "refused": "not_one_subject"})
        elif s.family == "unanswerable":
            lines.append(
                {
                    "unit_id": s.seed_id,
                    "question": QUESTION[s.question_language],
                    "question_language": s.question_language,
                    "unanswerable": True,
                    "reason_class": "value-not-stated",
                    "reason": "missing",
                }
            )
        else:
            lines.append(_authored(fx, s, 6 if s.family == "synthesis" else 3))
    (out / "G1-all.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), "utf-8")


def test_render_topup_end_to_end_and_validate_reads_both_waves(fx: dict[str, Any], tmp_path: Path) -> None:
    c: bg.Corpus = fx["corpus"]
    local: Path = fx["local"]
    g1 = _g1(fx)
    bg.render_g1(c, g1, local)
    ru_syn = [s for s in g1 if s.language == "ru" and s.family == "synthesis"]
    refuse = {s.seed_id for s in ru_syn[:9]}  # ru synthesis: 13 drawn, 4 authored
    _write_g1_outputs(fx, g1, local, refuse)
    res = bg.render_topup(c, local, vectors=fx["vectors"], detect=lang_of)
    assert res["authored_before"]["ru/synthesis"] == 4
    assert res["needs_used"] == {"ru/synthesis": 8}, "every other cell holds >= quota + 2"
    assert res["wave"] == "G1T" and res["seeds"] == 8
    assert (local / "seeds-G1T.jsonl").is_file() and (local / "seeds.jsonl").is_file()
    for sh in res["shards"]:
        assert sh["shard"].startswith("G1T-") and "/out/G1T/" in sh["output"]
        assert "/prompts/G1T/" in sh["prompt"] and sh["output"] in Path(sh["prompt"]).read_text("utf-8")
        render = (local / "renders/G1T" / f"{sh['shard']}.jsonl").read_text("utf-8")
        assert not any(cid in render for s in bg._load_seeds(local) for cid in s.chunk_ids)  # pyright: ignore[reportPrivateUsage]
    assert "text" not in json.dumps(res["draw"]), "the draw diagnostics are counts-only"
    # refuses to re-render over authored G1T records; --force overrides
    seeds_all = bg._load_seeds(local)  # pyright: ignore[reportPrivateUsage]
    topup = [s for s in seeds_all if s.wave == "G1T"]
    assert len(seeds_all) == len(g1) + 8 and len(topup) == 8
    out_t = local / "out/G1T"
    out_t.mkdir(parents=True, exist_ok=True)
    (out_t / "G1T-ru-01.jsonl").write_text(
        "".join(json.dumps(_authored(fx, s, 6)) + "\n" for s in topup), "utf-8"
    )
    with pytest.raises(SystemExit, match="already holds"):
        bg.render_topup(c, local, vectors=fx["vectors"], detect=lang_of)
    items, counts = bg.validate_g1(c, seeds_all, bg.wave_out_dirs(local, seeds_all), detect=lang_of)
    assert counts["items_by_language_family"]["ru/synthesis"] == 12
    assert counts["waves"] == {"G1": len(g1), "G1T": 8}
    # the context order now spends the cap on the top-up items that fill the ru synthesis quota
    chosen = bg.context_order(items, 90)
    ru = [i for i in chosen if i["language"] == "ru" and i["family"] == "synthesis"]
    assert len(ru) == bg.QUOTAS["synthesis"] and sum(i["unit_id"].startswith("g1t-") for i in ru) == 6
    forced = bg.render_topup(c, local, vectors=fx["vectors"], detect=lang_of, force=True)
    assert forced["needs_used"] == {"ru/synthesis": 8}, "a re-render ignores its own wave's outputs"


def test_explicit_needs_replace_the_computed_ones(fx: dict[str, Any]) -> None:
    c: bg.Corpus = fx["corpus"]
    local: Path = fx["local"]
    g1 = _g1(fx)
    bg.render_g1(c, g1, local)
    _write_g1_outputs(fx, g1, local, set())
    res = bg.render_topup(c, local, vectors=fx["vectors"], detect=lang_of, needs={"zh/point": 2})
    assert res["needs_used"] == {"zh/point": 2} and res["seeds_by_language_family"] == {"zh/point": 2}
    assert res["needs_source"] == "--need"


def test_load_seeds_back_compat_and_unique_ids(fx: dict[str, Any]) -> None:
    local: Path = fx["local"]
    local.mkdir(parents=True)
    s = _g1(fx)[0].to_json()
    legacy = {k: v for k, v in s.items() if k != "wave"}  # G1 seeds were written before the wave field
    (local / "seeds.jsonl").write_text(json.dumps(legacy) + "\n", "utf-8")
    got = bg._load_seeds(local)  # pyright: ignore[reportPrivateUsage]
    assert len(got) == 1 and got[0].wave == "G1"
    (local / "seeds-G1T.jsonl").write_text(json.dumps({**s, "wave": "G1T"}) + "\n", "utf-8")
    with pytest.raises(ValueError, match="share a unit id"):
        bg._load_seeds(local)  # pyright: ignore[reportPrivateUsage]
    assert len(bg._load_seeds(local, exclude_wave="G1T")) == 1  # pyright: ignore[reportPrivateUsage]


def test_render_topup_refuses_without_prior_seeds(fx: dict[str, Any]) -> None:
    with pytest.raises(SystemExit, match="no prior seeds"):
        bg.render_topup(fx["corpus"], fx["local"], vectors={}, detect=lang_of)
    with pytest.raises(ValueError, match="local-only"):
        bg.render_topup(fx["corpus"], Path("/tmp/elsewhere"), vectors={}, detect=lang_of)


# ------------------------------------------------------------------------------------ validate_gold core


def test_validator_counts_overlapping_quotes_as_not_unique(fx: dict[str, Any]) -> None:
    c: bg.Corpus = fx["corpus"]
    s = next(x for x in _g1(fx) if x.family == "point" and x.language == "en")
    cidx = bg._chunk_index(c)  # pyright: ignore[reportPrivateUsage]
    ch = cidx[s.chunk_ids[0]][0]
    ch["text"] = "Gauge reads aaaaa. " + ch["text"]  # "aaaa": once by str.count, twice overlapping
    rec = _authored(fx, s, 3)
    rec["facts"].append(
        {"fact_id": "f9", "statement": "x.", "sources": [{"passage_id": "p1", "quote": "s aaaa"}]}
    )
    ok = bg.validate_g1_record(rec, s, c, cidx, detect=lang_of)
    assert ok.status == "authored" and len(ok.item["checklist"]) == 4 if ok.item else False
    rec["facts"][-1]["sources"][0]["quote"] = "aaaa"
    res = bg.validate_g1_record(rec, s, c, cidx, detect=lang_of)
    assert res.anchor_drops == {"not_unique": 1} and res.facts_dropped == 1
    rec["facts"][-1]["sources"][0]["quote"] = "zzzz"
    assert bg.validate_g1_record(rec, s, c, cidx, detect=lang_of).anchor_drops == {"not_found": 1}
    rec["facts"][-1]["sources"][0]["quote"] = "Gau"
    assert bg.validate_g1_record(rec, s, c, cidx, detect=lang_of).anchor_drops == {"too_short": 1}


def test_vectors_are_optional_for_the_topup(fx: dict[str, Any]) -> None:
    prior = _g1(fx)
    seeds, _ = bg.draw_topup_seeds(fx["corpus"], {"en/unanswerable": 2}, prior, [], vectors=None)
    assert len(seeds) == 2 and all(len(s.chunk_ids) >= 2 for s in seeds)
    v = {k: np.zeros(16, dtype=np.float32) for k in fx["vectors"]}
    seeds, _ = bg.draw_topup_seeds(fx["corpus"], {"en/unanswerable": 1}, prior, [], vectors=v)
    assert len(seeds) == 1, "zero vectors never divide by zero"
