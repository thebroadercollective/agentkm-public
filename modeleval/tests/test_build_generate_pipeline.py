"""packbuilder.build_generate end to end on a synthetic bundle: corpus + page probe, seeds, W-G1 render, the
authored-record validator, W-C contexts (fake embedder / reranker), the live-leg guards, W-G2 render,
finalize."""

from __future__ import annotations

import json
import tomllib
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from kmeval.packs import GenerateItem
from packbuilder import build_generate as bg
from packbuilder.contexts import RetrievalSettings
from tests.test_build_generate_fixture import N_DOCS, make_bundle

REPO = Path(__file__).resolve().parents[2]


def test_qlang_ok_accepts_native_script_mixed_only_for_ru_zh() -> None:
    assert bg.qlang_ok("Как установить numpy?", "mixed", "ru")
    assert bg.qlang_ok("如何安装numpy？", "mixed", "zh")
    assert not bg.qlang_ok("How is Росгидромет funded?", "mixed", "en")
    assert not bg.qlang_ok("numpy install", "mixed", "ru")
    assert not bg.qlang_ok("Как установить numpy?", "en", "ru")


@pytest.fixture
def fx(tmp_path: Path) -> dict[str, Any]:
    f = make_bundle(tmp_path)
    f["corpus"] = bg.load_corpus(f["bundle"], f["candidates"], titles=tmp_path / "none.json")
    return f


def lang_of(q: str) -> str:
    """Fake detector: Han -> zh, Cyrillic -> ru, else en."""
    if any("一" <= ch <= "鿿" for ch in q):
        return "zh"
    if any("Ѐ" <= ch <= "ӿ" for ch in q):
        return "ru"
    return "en"


QUESTION = {
    "en": "How many units did the stations measure?",
    "ru": "Сколько единиц показали станции?",
    "zh": "观测站记录了多少单位？",
}


# ---------------------------------------------------------------------------------------------- corpus +
# probe


def test_corpus_keeps_candidates_and_live_docs_only(fx: dict[str, Any]) -> None:
    c: bg.Corpus = fx["corpus"]
    assert len(c.docs) == 3 * 3 * N_DOCS + 1  # + the rejected candidate (kept in docs, never retrievable)
    assert not any(d["name"] == "x-excluded" for d in c.docs.values())
    rejected = [s for s, d in c.docs.items() if d["status"] == "rejected"]
    assert rejected and not any(ch["doc_sha256"] in rejected for ch in bg.universe_chunks(c))
    pools = bg.evidence_pools(c)
    assert all(len(v) == N_DOCS for v in pools.values()), "a rejected doc is never a pool member"


def test_page_index_strictness_and_probe_counts(fx: dict[str, Any]) -> None:
    c: bg.Corpus = fx["corpus"]
    idx = bg.page_index(c)
    flags = Counter(p["strict"] for v in idx.values() for p in v)
    assert flags[True] and flags[False], "a page citing a non-corpus doc is loose, not strict"
    probe = bg.page_probe(c)
    for lg in ("en", "ru", "zh"):
        pl = probe["per_language"][lg]
        assert pl["synthesis_eligible_pools"] == 3
        assert pl["synthesis_eligible_pools_with_page_strict"] == 3
        assert pl["cells"]["hydro"]["docs_with_page_strict"] == 2
        assert pl["cells"]["hydro"]["docs_with_page_any"] == 3
    assert "markdown" not in json.dumps(probe["per_language"]), "the probe is counts-only"


def test_pages_for_docs_question_ranking_and_size_cap(fx: dict[str, Any]) -> None:
    c: bg.Corpus = fx["corpus"]
    idx = bg.page_index(c)
    docs = [s for s, d in c.docs.items() if d["language"] == "en" and d["topic"] == "hydro"]
    got = bg.pages_for_docs(idx, docs, question="hydro station network")
    assert got and got[0]["title"] == "hydro station"
    assert set(got[0]) == {"page_id", "kind", "title", "markdown"}
    assert bg.pages_for_docs(idx, docs, max_chars=5) == []


# ---------------------------------------------------------------------------------------------- seeds


def test_seeds_meet_overdrawn_quotas_without_reuse(fx: dict[str, Any]) -> None:
    seeds = bg.draw_seeds(fx["corpus"], vectors=fx["vectors"])
    by = Counter((s.language, s.family) for s in seeds)
    for lg in ("en", "ru", "zh"):
        for fam, q in bg.QUOTAS.items():
            assert by[(lg, fam)] == bg.overdrawn(q), (lg, fam)
    ids = [c for s in seeds for c in s.chunk_ids]
    assert len(ids) == len(set(ids)), "no chunk is used by two seeds"
    for s in seeds:
        if s.family == "synthesis":
            assert len(set(s.doc_shas)) == 3 and 3 <= len(s.chunk_ids) <= 6
        elif s.family in ("point", "cross"):
            assert len(s.doc_shas) == 1 and 1 <= len(s.chunk_ids) <= 2
        else:
            assert 2 <= len(s.chunk_ids) <= 3
    cross = Counter(f"{s.language}->{s.question_language}" for s in seeds if s.family == "cross")
    assert cross["en->ru"] + cross["en->zh"] == bg.overdrawn(4) and cross["en->ru"] and cross["en->zh"]
    assert cross["ru->en"] == cross["zh->en"] == bg.overdrawn(4)


def test_seeds_are_deterministic_and_primary_ranks_keep_the_topic_split(fx: dict[str, Any]) -> None:
    a = [s.to_json() for s in bg.draw_seeds(fx["corpus"], vectors=fx["vectors"])]
    b = [s.to_json() for s in bg.draw_seeds(fx["corpus"], vectors=fx["vectors"])]
    assert a == b
    other = [s.to_json() for s in bg.draw_seeds(fx["corpus"], vectors=fx["vectors"], seed="other")]
    assert a != other
    prim = Counter((s["language"], s["family"], s["topic"]) for s in a if s["rank"] < bg.QUOTAS[s["family"]])
    assert prim[("en", "point", "hydro")] == 4 and prim[("en", "point", "seismo")] == 2


# ---------------------------------------------------------------------------------------------- W-G1 render


def test_render_g1_is_opaque_byte_budgeted_and_local_only(fx: dict[str, Any]) -> None:
    c: bg.Corpus = fx["corpus"]
    seeds = bg.draw_seeds(c, vectors=fx["vectors"])
    res = bg.render_g1(c, seeds, fx["local"])
    assert sum(s["units"] for s in res["shards"]) == len(seeds)
    for sh in res["shards"]:
        assert sh["bytes"] <= bg.SHARD_BYTE_BUDGET and sh["units"] <= bg.SHARD_MAX_UNITS_G1
        prompt = Path(sh["prompt"]).read_text(encoding="utf-8")
        assert "{RENDER_PATH}" not in prompt and sh["output"] in prompt
        render = Path(sh["prompt"].replace("/prompts/", "/renders/").replace(".md", ".jsonl")).read_text(
            "utf-8"
        )
        for s in seeds:
            for cid in s.chunk_ids:
                assert cid not in render, "renders never carry chunk ids"
            for d in s.doc_shas:
                assert d not in render, "renders never carry doc shas"
    assert (fx["local"] / "seeds.jsonl").is_file()
    with pytest.raises(ValueError, match="local-only"):
        bg.render_g1(c, seeds, fx["local"].parents[1] / "elsewhere")


def test_pack_shards_respects_budget_and_cap() -> None:
    bins = bg.pack_shards([("a", 40), ("b", 40), ("c", 40), ("d", 10)], budget=100, fixed=10, max_units=2)
    assert bins == [["a", "b"], ["c", "d"]]
    with pytest.raises(ValueError, match="per-shard room"):
        bg.pack_shards([("x", 200)], budget=100, fixed=10, max_units=5)


# ---------------------------------------------------------------------------------------------- validator


def _seed(fx: dict[str, Any], family: str, lg: str = "en") -> bg.Seed:
    return next(
        s
        for s in bg.draw_seeds(fx["corpus"], vectors=fx["vectors"])
        if s.family == family and s.language == lg
    )


def _text(fx: dict[str, Any], cid: str) -> str:
    return bg._chunk_index(fx["corpus"])[cid][0]["text"]  # pyright: ignore[reportPrivateUsage]


def _sentences(fx: dict[str, Any], cid: str) -> list[str]:
    t = _text(fx, cid)
    lg = bg._chunk_index(fx["corpus"])[cid][0]["language"]  # pyright: ignore[reportPrivateUsage]
    return (
        [x + "。" for x in t.split("。") if x]
        if lg == "zh"
        else [x.strip() + "." for x in t.split(".") if x.strip()]
    )


def _authored(fx: dict[str, Any], s: bg.Seed, n_facts: int) -> dict[str, Any]:
    facts = []
    for k in range(n_facts):
        p = k % len(s.chunk_ids)
        sent = _sentences(fx, s.chunk_ids[p])[k // len(s.chunk_ids)]
        facts.append(
            {
                "fact_id": f"f{k + 1}",
                "statement": f"Fact {k}.",
                "sources": [{"passage_id": f"p{p + 1}", "quote": sent}],
            }
        )
    return {
        "unit_id": s.seed_id,
        "question": QUESTION[s.question_language],
        "question_language": s.question_language,
        "facts": facts,
    }


def _check(fx: dict[str, Any], rec: dict[str, Any], s: bg.Seed) -> bg.G1Result:
    return bg.validate_g1_record(rec, s, fx["corpus"], bg._chunk_index(fx["corpus"]), detect=lang_of)  # pyright: ignore[reportPrivateUsage]


def test_valid_point_record_gets_canonical_anchors(fx: dict[str, Any]) -> None:
    s = _seed(fx, "point")
    res = _check(fx, _authored(fx, s, 3), s)
    assert res.status == "authored" and res.item is not None, res.problems
    canon_dir = fx["bundle"] / "canon"
    assert bg.canon_check(res.item, lambda sha: (canon_dir / f"{sha}.txt").read_text(encoding="utf-8"))
    assert res.item["gold_chunk_ids"] and set(res.item["gold_chunk_ids"]) <= set(s.chunk_ids)
    assert res.item["target_language"] == s.question_language


def test_non_verbatim_and_non_unique_quotes_are_rejected(fx: dict[str, Any]) -> None:
    s = _seed(fx, "point")
    rec = _authored(fx, s, 2)
    rec["facts"][0]["sources"][0]["quote"] = rec["facts"][0]["sources"][0]["quote"].upper()
    res = _check(fx, rec, s)
    assert res.status == "rejected" and res.facts_dropped == 1 and "checklist-size:1" in res.problems
    rec = _authored(fx, s, 2)
    rec["facts"][1]["sources"][0]["quote"] = "The"  # too short and repeated
    assert _check(fx, rec, s).status == "rejected"
    rec = _authored(fx, s, 2)
    rec["facts"][1]["sources"][0]["quote"] = " units at station"  # repeats inside the chunk
    assert _check(fx, rec, s).status == "rejected"


def test_question_rules(fx: dict[str, Any]) -> None:
    s = _seed(fx, "point")
    rec = _authored(fx, s, 3)
    rec["question"] = "What does passage p1 say?"
    assert "question-names-a-passage" in _check(fx, rec, s).problems
    rec = _authored(fx, s, 3)
    rec["question"] = QUESTION["ru"]
    assert any(p.startswith("question-language") for p in _check(fx, rec, s).problems)
    rec = _authored(fx, s, 3)
    rec["extra"] = 1
    assert _check(fx, rec, s).problems[0].startswith("schema")
    rec = _authored(fx, s, 3)
    rec["unit_id"] = "g1-other"
    assert _check(fx, rec, s).problems == ["unit-id"]


def test_synthesis_family_rule_and_half_rule(fx: dict[str, Any]) -> None:
    s = _seed(fx, "synthesis")
    ok = _authored(fx, s, 6)  # round-robin over 6 passages of 3 docs
    assert _check(fx, ok, s).status == "authored"
    # every fact from the first doc's passages only -> 1 family < 3
    first = [
        i
        for i, c in enumerate(s.chunk_ids)
        if bg._chunk_index(fx["corpus"])[c][1]["doc_sha256"] == s.doc_shas[0]
    ]  # pyright: ignore[reportPrivateUsage]
    facts = []
    for k in range(4):
        p = first[0]
        facts.append(
            {
                "fact_id": f"f{k}",
                "statement": "x",
                "sources": [{"passage_id": f"p{p + 1}", "quote": _sentences(fx, s.chunk_ids[p])[k]}],
            }
        )
    bad = {**ok, "facts": facts}
    probs = _check(fx, bad, s).problems
    assert any(p.startswith("families") for p in probs) and "one-passage-carries-over-half" in probs


def test_unanswerable_and_refusal_records(fx: dict[str, Any]) -> None:
    s = _seed(fx, "unanswerable")
    rec = {
        "unit_id": s.seed_id,
        "question": QUESTION["en"],
        "question_language": "en",
        "unanswerable": True,
        "reason_class": "value-not-stated",
        "reason": "The passages give no annual total.",
    }
    res = _check(fx, rec, s)
    assert res.status == "authored" and res.item is not None and not res.item["answerable"]
    assert _check(fx, {**rec, "reason_class": "made-up"}, s).problems == ["reason-class"]
    assert _check(fx, {"unit_id": s.seed_id, "refused": "boilerplate"}, s).status == "refused"
    assert _check(fx, {"unit_id": s.seed_id, "refused": "nope"}, s).status == "rejected"


def test_validate_g1_counts_missing_duplicate_and_bad_lines(fx: dict[str, Any], tmp_path: Path) -> None:
    seeds = [_seed(fx, "point"), _seed(fx, "unanswerable")]
    out = tmp_path / "out"
    out.mkdir()
    good = _authored(fx, seeds[0], 3)
    (out / "a.jsonl").write_text(
        json.dumps(good) + "\n" + json.dumps(good) + "\nnot json\n", encoding="utf-8"
    )
    items, counts = bg.validate_g1(fx["corpus"], seeds, out, detect=lang_of)
    # validate_gold core: a unit answered twice is NOT answered (two answers cannot be told apart)
    assert items == [] and counts["duplicate_lines"] == 1 and counts["bad_json_lines"] == 1
    assert counts["status"] == {"en/point/duplicate": 1, "en/unanswerable/missing": 1}
    (out / "a.jsonl").write_text(json.dumps(good) + "\n" + json.dumps({"unit_id": "g1-x"}) + "\n", "utf-8")
    items, counts = bg.validate_g1(fx["corpus"], seeds, out, detect=lang_of)
    assert len(items) == 1 and counts["unknown_unit_lines"] == 1
    assert counts["status"] == {"en/point/authored": 1, "en/unanswerable/missing": 1}
    assert counts["items_by_language_family"] == {"en/point": 1}


# ---------------------------------------------------------------------------------------------- W-C contexts


def _settings() -> RetrievalSettings:
    toml = tomllib.loads((REPO / "km.toml").read_text(encoding="utf-8"))
    return RetrievalSettings.from_toml(toml, tau=0.5)


def fake_embed(texts: list[str]) -> list[list[float]]:
    return [list(np.ones(16) / 4.0) for _ in texts]


def fake_rerank(q: str, docs: list[str]) -> list[float]:
    return [0.9 if ("units" in d or "单位" in d or "единиц" in d) else 0.1 for d in docs]


def _items(fx: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for s in bg.draw_seeds(fx["corpus"], vectors=fx["vectors"]):
        if s.family == "unanswerable":
            rec = {
                "unit_id": s.seed_id,
                "question": QUESTION[s.question_language],
                "question_language": s.question_language,
                "unanswerable": True,
                "reason_class": "value-not-stated",
                "reason": "missing",
            }
        else:
            rec = _authored(fx, s, 3 if s.family != "synthesis" else 6)
        res = _check(fx, rec, s)
        assert res.item is not None, (s.family, res.problems)
        out.append(res.item)
    return out


def test_build_contexts_end_to_end_yields_valid_generate_items(fx: dict[str, Any]) -> None:
    items = _items(fx)
    ctxs, counts = bg.build_contexts(
        fx["corpus"],
        items,
        fx["vectors"],
        _settings(),
        embed=fake_embed,
        rerank=fake_rerank,
        max_items=len(items),
    )
    assert counts["rerank_calls"] == len(items) and counts["embed_texts"] == len(items)
    assert counts["synthesis_with_pages"] == sum(1 for i in items if i["family"] == "synthesis")
    by = {c["unit_id"]: c for c in ctxs}
    for it in items:
        c = by[it["unit_id"]]
        gold = {b["chunk_id"] for b in c["blocks"] if b["gold_evidence"]}
        assert gold == set(it["gold_chunk_ids"]), "every gold chunk is in the context (D4)"
        g = GenerateItem(
            item_id=it["unit_id"],
            family=it["family"],
            language=it["language"],
            question_language=it["question_language"],
            target_language=it["target_language"],
            topic=it["topic"],
            question=it["question"],
            blocks=c["blocks"],
            pages=c["pages"],
            checklist=it["checklist"],
            answerable=it["answerable"],
            deviations=c["deviations"],
        )
        assert g.blocks
        if it["family"] == "cross":
            langs = {b["language"] for b in c["blocks"]}
            assert langs <= {it["language"], it["question_language"]}, (
                "cross pool = evidence + question language"
            )
        elif it["family"] != "cross":
            assert {b["language"] for b in c["blocks"]} == {it["language"]}


def test_context_order_caps_primary_first(fx: dict[str, Any]) -> None:
    items = _items(fx)
    chosen = bg.context_order(items, 90)
    assert all(i["rank"] < bg.QUOTAS[i["family"]] for i in chosen), "the cap is spent on primary items first"
    assert len(bg.context_order(items, 1000)) == len(items)


class _Ident:
    root = "Qwen/Qwen3-Reranker-4B"


def _toml(phase: str = "retrieval") -> dict[str, Any]:
    t = tomllib.loads((REPO / "km.toml").read_text(encoding="utf-8"))
    t["system"]["phase"] = phase
    return t


def test_live_leg_refuses_wrong_phase(fx: dict[str, Any]) -> None:
    with pytest.raises(SystemExit, match="phase"):
        bg.run_contexts_live(
            fx["corpus"],
            [],
            fx["vectors"],
            toml=_toml("ingestion"),
            clients=(fake_embed, fake_rerank, _Ident),
        )


def test_live_leg_probes_counts_and_budgets(fx: dict[str, Any]) -> None:
    seen = {"embed_texts": 0, "rerank": 0}

    def embed(texts: list[str]) -> list[list[float]]:
        seen["embed_texts"] += len(texts)
        if texts == list(bg.EMBED_PROBE):
            return [[1.0] * 1024, [0.99] + [1.0] * 1023, [-1.0] * 1024]
        return [[1.0] * 16 for _ in texts]

    def rerank(q: str, docs: list[str]) -> list[float]:
        seen["rerank"] += 1
        return [0.9, 0.1] if q == bg.RERANK_PROBE[0] else fake_rerank(q, docs)

    items = _items(fx)
    out, counts = bg.run_contexts_live(
        fx["corpus"],
        items,
        fx["vectors"],
        toml=_toml(),
        max_rerank=11,
        max_embed=10_000,
        clients=(embed, rerank, _Ident),
    )
    assert counts["probe_embed"]["ok"] and counts["probe_rerank"]["ok"]
    assert len(out) == 10, "the probe call counts against the rerank cap (11 - 1)"
    assert seen == {"embed_texts": 3 + 10, "rerank": 11}
    assert counts["calls"]["rerank_calls_total"] == 11 and counts["calls"]["embed_texts_total"] == 13


def test_live_leg_refuses_failed_probe_and_non_original_mode(fx: dict[str, Any]) -> None:
    def bad_embed(texts: list[str]) -> list[list[float]]:
        return [[1.0] * 8 for _ in texts]

    with pytest.raises(SystemExit, match="embed probe"):
        bg.run_contexts_live(
            fx["corpus"], [], fx["vectors"], toml=_toml(), clients=(bad_embed, fake_rerank, _Ident)
        )

    def good_embed(texts: list[str]) -> list[list[float]]:
        return [[1.0] * 1024, [0.99] + [1.0] * 1023, [-1.0] * 1024][: len(texts)]

    class _Bge:
        root = "BAAI/bge-reranker-v2-m3"

    with pytest.raises(SystemExit, match="query_mode"):
        bg.run_contexts_live(
            fx["corpus"], [], fx["vectors"], toml=_toml(), clients=(good_embed, fake_rerank, _Bge)
        )


def test_call_budget_refuses_past_cap() -> None:
    b = bg.CallBudget("x", 5)
    b.spend(5)
    with pytest.raises(RuntimeError, match="budget"):
        b.spend(1)


# ---------------------------------------------------------------------------------------------- W-G2 +
# finalize


def _pipeline(fx: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    items = _items(fx)
    ctxs, _ = bg.build_contexts(
        fx["corpus"],
        items,
        fx["vectors"],
        _settings(),
        embed=fake_embed,
        rerank=fake_rerank,
        max_items=len(items),
    )
    return items, ctxs


def test_render_g2_shows_gold_blocks_or_whole_context(fx: dict[str, Any]) -> None:
    items, ctxs = _pipeline(fx)
    res = bg.render_g2(items, ctxs, fx["local"])
    assert res["units"] == len(items)
    units = [
        json.loads(x)
        for sh in res["shards"]
        for x in Path(sh["prompt"].replace("/prompts/", "/renders/").replace(".md", ".jsonl"))
        .read_text("utf-8")
        .splitlines()
    ]
    by = {c["unit_id"]: c for c in ctxs}
    for u in units:
        if u["answerable"]:
            assert all(b["gold"] for b in u["blocks"]) and all(ck["block"] for ck in u["checklist"])
        else:
            assert len(u["blocks"]) == len(by[u["unit_id"]]["blocks"])


def test_finalize_applies_decisions_and_fills_quotas(fx: dict[str, Any], tmp_path: Path) -> None:
    items, ctxs = _pipeline(fx)
    audit = tmp_path / "G2"
    audit.mkdir()
    recs = []
    for k, it in enumerate(sorted(items, key=lambda i: i["unit_id"])):
        if k % 9 == 0:
            recs.append({"unit_id": it["unit_id"], "decision": "drop", "reason_class": "other"})
        elif k % 9 == 1 and it["answerable"] and len(it["checklist"]) > bg.CHECKLIST_BOUNDS[it["family"]][0]:
            recs.append(
                {
                    "unit_id": it["unit_id"],
                    "decision": "fix",
                    "reason_class": "fact-unfair",
                    "drop_fact_ids": [it["checklist"][-1]["fact_id"]],
                }
            )
        elif k % 9 == 2:
            recs.append(
                {
                    "unit_id": it["unit_id"],
                    "decision": "fix",
                    "reason_class": "question-unnatural",
                    "question": QUESTION[it["question_language"]] + " ?",
                }
            )
        elif k % 9 == 3:
            recs.append(
                {"unit_id": it["unit_id"], "decision": "keep", "reason_class": "made-up"}
            )  # schema error
        else:
            recs.append({"unit_id": it["unit_id"], "decision": "keep", "reason_class": "ok"})
    (audit / "a.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs), encoding="utf-8"
    )
    final, rep = bg.finalize(items, ctxs, audit, detect=lang_of)
    assert all(isinstance(x, GenerateItem) for x in final)
    for lg in ("en", "ru", "zh"):
        for fam, q in bg.QUOTAS.items():
            n = rep["by_language_family"].get(f"{lg}/{fam}", 0)
            assert n == q - rep["shortfall"].get(f"{lg}/{fam}", 0)
    assert (
        rep["audit_outcomes"]["drop"]
        and rep["audit_outcomes"]["audit-schema"]
        and rep["audit_outcomes"]["fix"]
    )
    text = json.dumps(rep, ensure_ascii=False)
    assert not any(it["question"] in text for it in items), "the C2 report is counts-only"
    assert len({x.item_id for x in final}) == len(final)


def test_apply_audit_rejects_bad_fixes(fx: dict[str, Any]) -> None:
    items, _ = _pipeline(fx)
    it = next(i for i in items if i["family"] == "point")
    keep, oc = bg.apply_audit(
        it,
        {
            "unit_id": it["unit_id"],
            "decision": "fix",
            "reason_class": "fact-unfair",
            "drop_fact_ids": [c["fact_id"] for c in it["checklist"]],
        },
        detect=lang_of,
    )
    assert keep is None and oc == "fix-breaks-checklist-rules"
    keep, oc = bg.apply_audit(
        it,
        {
            "unit_id": it["unit_id"],
            "decision": "fix",
            "reason_class": "question-unnatural",
            "question": QUESTION["zh"],
        },
        detect=lang_of,
    )
    assert keep is None and oc == "fix-invalid", "a fix may not change the question language"
    assert bg.apply_audit(it, None, detect=lang_of) == (None, "unaudited")
    keep, oc = bg.apply_audit(
        it,
        {
            "unit_id": it["unit_id"],
            "decision": "fix",
            "reason_class": "statement-inaccurate",
            "statements": {it["checklist"][0]["fact_id"]: "Corrected."},
        },
        detect=lang_of,
    )
    assert (
        keep is not None and keep["checklist"][0]["text"] == "Corrected." and oc == "fix:statement-inaccurate"
    )
    assert it["checklist"][0]["text"] != "Corrected.", "the input item is never mutated"
