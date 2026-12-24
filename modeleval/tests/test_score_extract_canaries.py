"""Lane L4x: the extract judge-canary generator (DESIGN §7.3) — planted from gold by code."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import BaseModel

from kmeval.packs import ChunkRec, ExtractItem, JudgeCanary, KeyFact, Pack, write_pack
from kmeval.scoring.extract import (
    CANARY_DEFECTS,
    ExtractJudgement,
    canary_correct,
    judge_request,
    make_canaries,
    pack_canaries,
)
from tests.score_extract_support import lazy, oracle, registry_guard

TRIVIAL = Path(__file__).parent / "packs" / "extract-trivial"


@pytest.fixture(autouse=True)
def _registry() -> Iterator[None]:
    yield from registry_guard()


def _wide_items(n_items: int = 6) -> list[ExtractItem]:
    out = []
    for i in range(n_items):
        lang = ("en", "ru", "zh")[i % 3]
        text = f"Unit U{i} has {10 + i} valves. Unit U{i} runs at {200 + i} rpm."
        cid = f"00000000-0000-4000-8000-{i:012d}"
        facts = []
        for k, value in enumerate((f"{10 + i} valves", f"{200 + i} rpm")):
            a = text.index(value)
            facts.append(
                KeyFact(
                    fact_id=f"f{i}-{k}", chunk_id=cid, entity=f"U{i}", attribute=("valves", "speed")[k],
                    value=value, anchor=value, anchor_start=a, anchor_end=a + len(value),
                )
            )  # fmt: skip
        out.append(
            ExtractItem(
                item_id=f"w{i}", doc_id=f"10000000-0000-4000-8000-{i:012d}", doc_sha256="0" * 64,
                source_type="techdoc", language=lang, topic="software", canon_text=text,
                chunks=[ChunkRec(chunk_id=cid, seq=0, kind="text", language=lang, section=None, text=text,
                                 char_start=0, char_end=len(text), token_count=20)],
                scored_chunk_ids=[cid], gold=facts,
            )
        )  # fmt: skip
    return out


def test_trivial_pack_gives_at_least_40_distinct_canaries() -> None:
    items = Pack(TRIVIAL).items
    cs = make_canaries(items)
    assert len(cs) == 48 and len({c.canary_id for c in cs}) == 48
    assert len({json.dumps([c.payload, c.expected], sort_keys=True) for c in cs}) == 48
    assert set(Counter(c.defect for c in cs)) == set(CANARY_DEFECTS)
    assert make_canaries(items) == cs  # pure
    assert make_canaries(items, seed=7) != cs
    assert len(make_canaries(items, n=40)) == 40 and make_canaries(items, n=0) == []
    assert make_canaries([]) == []


def test_canaries_are_balanced_on_a_wider_pack_and_plant_what_they_claim() -> None:
    items = _wide_items()
    cs = make_canaries(items, n=48)
    counts = Counter(c.defect for c in cs)
    # six chunks -> six perfect sets; the other defects fill the rest evenly
    assert len(cs) == 48 and counts["perfect"] == 6, counts
    assert all(8 <= counts[d] <= 10 for d in CANARY_DEFECTS if d != "perfect"), counts
    gold = {f.fact_id: f for it in items for f in it.gold}
    for c in cs:
        text = c.payload["chunk"]["text"]
        claims = c.payload["claims"]
        assert [x["claim"] for x in claims] == list(range(len(claims)))
        exp_c = c.expected.get("claims") or {}
        exp_f = c.expected.get("facts") or {}
        if c.defect == "perfect":
            assert set(exp_f) == {f["fact_id"] for f in c.payload["facts"]} and set(exp_c) == {
                str(i) for i in range(len(claims))
            }
            continue
        if c.defect == "drop_fact":
            (fid,) = exp_f
            assert not any(x["value_raw"] == gold[fid].value for x in claims)
            continue
        ((idx, allowed),) = exp_c.items()
        target = claims[int(idx)]
        if c.defect == "flip_polarity":
            assert allowed == ["P", "U"] and target["polarity"] == "negates"
        elif c.defect == "wrong_number":
            assert allowed == ["U"] and target["value_raw"] not in {f["value"] for f in c.payload["facts"]}
        elif c.defect == "fake_entity":
            assert allowed == ["U"] and target["entity"] not in text
        else:
            assert c.defect == "vacuous" and allowed == ["J"] and target["value_raw"] == "yes"
        judge_request(c.canary_id, c.payload, bypass_cache=True)  # a valid judge input


def test_oracle_passes_and_lazy_fails() -> None:
    cs = make_canaries(_wide_items())
    ok = [canary_correct(c, ExtractJudgement.model_validate(oracle(c.payload))) for c in cs]
    assert all(ok)
    lazy_ok = [canary_correct(c, ExtractJudgement.model_validate(lazy(c.payload))) for c in cs]
    assert Counter(c.defect for c, k in zip(cs, lazy_ok, strict=True) if k) == Counter({"perfect": 6})
    assert not canary_correct(cs[0], None)
    short = ExtractJudgement.model_validate({"facts": [], "claims": []})
    assert not canary_correct(cs[0], short)  # an answer that does not cover the payload is wrong


def test_pack_canaries_prefers_the_packs_own(tmp_path: Path) -> None:
    items = _wide_items(3)
    root = tmp_path / "p"
    write_pack(
        root,
        {
            "pack_id": "kmeval-extract-c",
            "suite": "extract",
            "version": 1,
            "km_sha": "t",
            "budget_output_tokens": 1,
        },
        list[BaseModel](items),
    )
    assert len(pack_canaries(Pack(root))) == 48
    own = make_canaries(items, n=40, seed=3)[:5]
    (root / "judge").mkdir()
    (root / "judge" / "canaries.jsonl").write_text("".join(c.model_dump_json() + "\n" for c in own))
    got = pack_canaries(Pack(root))
    assert got == [JudgeCanary.model_validate(c.model_dump()) for c in own]
