"""OI-1361: a frozen pair is asked by the graph link stage's own code, and refused when km packs pairs
otherwise."""

from __future__ import annotations

import copy
import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from kmeval.capture import classify
from kmeval.packs import AdjudicationItem, Pack
from kmeval.scoring.adjudication import AdjudicationScorer
from kmeval.suites import check_pack_for, run_item_for
from kmeval.suites.adjudication import linkpack
from kmeval.suites.base import SuiteContext
from kmeval.testing import StubServer
from kmeval.testing.stub_llm import adjudication_reply, detect_step, km_client_for
from tests.packs.make_trivial import link_of

PACK = Path(__file__).resolve().parent / "packs" / "adjudication-trivial"
#: The ways km.toml [graph.link] may have the stage ask. Each must be heard and scored.
OLD = {"reply": "json", "second_look": "all", "recheck": "in_turn", "names": "each"}
NEW = {"reply": "compact", "second_look": "repeat", "recheck": "beside", "names": "one_first"}
WAYS: dict[str, dict[str, Any]] = {
    "old": {**OLD, "first_without_claims": []},
    "new": {**NEW, "first_without_claims": []},
    "bare": {**NEW, "first_without_claims": ["en"]},
}


@pytest.fixture
def km(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    from kmeval.capture import identity

    record = identity.write_model_map(tmp_path / "map.json", "Cand/Under-Test", 131072)
    monkeypatch.setenv(identity.MODEL_MAP_ENV, str(record))
    monkeypatch.setenv("KM_SYSTEM_PHASE", "retrieval")
    with StubServer() as s:
        llm, cfg = km_client_for(s.base_url + "/v1", monkeypatch)
        yield s, SuiteContext(cfg=cfg, llm=llm, item_dir=tmp_path, run_id="r")
        llm.close()


@pytest.fixture(params=list(WAYS))
def asked(km: Any, request: pytest.FixtureRequest) -> Any:
    """``km``, asked in each of the ways."""
    stub, ctx = km
    toml = copy.deepcopy(ctx.cfg.toml)
    toml["graph"]["link"].update(WAYS[request.param])
    cfg = dataclasses.replace(ctx.cfg, toml=toml)
    return stub, dataclasses.replace(ctx, cfg=cfg), request.param


def _item(**names: tuple[str, str]) -> AdjudicationItem:
    base = Pack(PACK).by_id("a-batch-en")
    pairs = [
        base.pairs[0].model_copy(update={"item_id": k, "link": link_of(a, b, "en")})
        for k, (a, b) in names.items()
    ]
    return base.model_copy(update={"pairs": pairs})


def test_freeze_and_thaw_give_the_same_pack() -> None:
    frozen = link_of("Pump P-101", "P-101 pump", "en")["pack"]
    # the pack goes through files whose keys are sorted; the request must not change by it
    again = linkpack.thaw(json.loads(json.dumps({"pack": frozen}, sort_keys=True))["pack"], "p3")
    assert again.item_id == "p3" and linkpack.freeze(again) == frozen
    shown = again.as_model_json()
    assert list(shown["left"]["passages"][0]) == ["name", "language", "doc", "text"]
    assert shown["left"]["passages"][0]["name"] == "Pump P-101" and shown["code_evidence"]["found_by"] == [
        "g_trgm"
    ]


def test_the_stage_asks_its_three_questions(asked: Any) -> None:
    stub, ctx, _way = asked
    # the stub says SAME to one name on both sides, DIFFERENT else; the third question goes to a name inside
    # a name
    out = run_item_for("adjudication")(
        _item(same=("Pump P-101", "Pump P-101"), other=("Valve V-7", "Tank T-3")), ctx
    )
    assert {p["item_id"]: p["verdict"] for p in out["pairs"]} == {"same": "same", "other": "different"}
    first, swapped, _third = linkpack.sent_prompts(ctx.cfg.toml)
    sent = [(b["messages"][0]["content"], json.loads(b["messages"][1]["content"])) for b in stub.requests]
    assert [s for s, _ in sent] == [first, first, swapped, swapped]
    assert [i["id"] for i in sent[0][1]] == ["p0", "p1"] and sent[0][1][0]["left"]["passages"]
    assert sent[2][1][0]["left"]["name"] == sent[0][1][0]["right"]["name"]  # the sides exchanged
    assert {b["model"] for b in stub.requests} == {"km-adjudication"}
    assert out["pairs"][0]["engine_root"] == "Cand/Under-Test"
    assert out["pairs"][0]["config_sha"] != out["pairs"][0]["scoring_sha"]  # an uncertified serve says so
    final = {r["item_id"]: r for r in out["streams"]["final"]}
    assert (final["same"]["action"], final["other"]["action"]) == ("merge", "reject")
    assert final["same"]["confidence"] >= 0.9


def test_the_first_question_leaves_the_facts_out_where_km_does(asked: Any) -> None:
    """[graph.link].first_without_claims: a frozen pair is asked as the stage would ask it, by the cell it
    carries: without its facts first and with them in the re-asks; with them all along where they agree, or
    where its cell is not listed."""
    stub, ctx, way = asked
    item = _item(agree=("Pump P-101", "Pump P-101"), apart=("Pump P-7", "Pump P-7"), far=("Fan", "Fan"))
    for p, cell in zip(item.pairs, ("en", "en", "es"), strict=True):
        assert p.link is not None
        frozen = json.loads(p.link["pack"])
        assert "cells" not in frozen["extra"]
        if p.item_id != "agree":
            frozen["right"]["claims"][0].update(quote="It is blue.", value_raw="blue")
        p.link.update(pack=json.dumps(frozen, ensure_ascii=False), cell=cell)
    run_item_for("adjudication")(item, ctx)
    first, swapped, _third = linkpack.sent_prompts(ctx.cfg.toml)
    shown: dict[tuple[bool, str], set[tuple[bool, bool]]] = {}
    for b in stub.requests:
        system, user = (m["content"] for m in b["messages"][:2])
        if system in (first, swapped):
            for i in json.loads(user):
                facts = (bool(i["left"]["claims"]), bool(i["right"]["claims"]))
                shown.setdefault((system == first, i["id"]), set()).add(facts)
    out = {(True, "p1"): {(False, False)}} if way == "bare" else {}
    assert shown == {(f, i): {(True, True)} for f in (True, False) for i in ("p0", "p1", "p2")} | out


class Sure:
    """The stub's answers, each at a confidence no second look is asked for in the new way."""

    def __init__(self) -> None:
        self.sent: list[list[dict[str, Any]]] = []

    def generate(self, messages: list[dict[str, Any]], **_kw: Any) -> str:
        self.sent.append(messages)
        body = {"messages": messages}
        return adjudication_reply(body, detect_step(body)).replace("0.9", "0.98")


def test_a_look_that_was_not_needed_is_no_missing_answer(asked: Any) -> None:
    """[graph.link].second_look = "repeat": a batch in which every pair is sure is asked once. Every pair is
    there, scored as in the old way, and nothing counts as a short reply, a retry or two looks that differ."""
    _stub, ctx, way = asked
    llm = Sure()
    item = _item(same=("Pump P-101", "Pump P-101"), other=("Valve V-7", "Tank T-3"))
    out = run_item_for("adjudication")(item, dataclasses.replace(ctx, llm=llm))
    table = classify.build_table(ctx.cfg.toml)
    calls = [
        {
            "seq": n,
            "step": classify.classify("km-adjudication", {"messages": m}, table),
            "request": {"messages": m},
        }
        for n, m in enumerate(llm.sent)
    ]
    looks = 2 if way == "old" else 1
    assert [c["step"] for c in calls] == ["adj-pass1"] * looks + ["adj-verifier"] * 2
    assert out["calls"]["made"] == len(calls) and out["counts"] == {"asked": 2}
    units = AdjudicationScorer().item_units(item, out, calls)
    assert [u.metrics["action"] for u in units] == ["merge", "reject"]
    for m in (u.metrics for u in units):
        assert m["delivered"] and m["pass1"]["action"] == m["action"] and m["confidence"] == 0.98
        assert (m["batch_calls"], m["replicates"]) == (looks, looks)
        assert (m["short_batches"], m["singleton_retries"], m["fallback_replicates"]) == (0, 0, 0)
        assert not m["replicate_flip"]


def test_a_pair_packed_otherwise_is_refused(km: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from km.graph.link import packs

    stub, ctx = km
    pack = Pack(PACK)
    check_pack_for("adjudication", pack, ctx.cfg)
    check_pack_for("generate", pack, ctx.cfg)  # nothing to compare there
    monkeypatch.setattr(packs, "PACK_VERSION", "link-pack-next")
    with pytest.raises(ValueError, match="link-pack-next.*rebuild"):
        check_pack_for("adjudication", pack, ctx.cfg)
    with pytest.raises(ValueError, match="rebuild"):
        run_item_for("adjudication")(pack.items[0], ctx)
    assert stub.requests == []


def test_a_link_rule_change_is_a_different_pack(km: Any) -> None:
    toml = copy.deepcopy(km[1].cfg.toml)
    toml["graph"]["link"]["m3"] = "own_passage"
    built = Pack(PACK).items[0].pairs[0].link["built"]
    assert linkpack.why_stale(built, km[1].cfg.toml) is None
    assert "own_passage" in str(linkpack.why_stale(built, toml))


def test_a_former_pack_can_only_be_read(km: Any) -> None:
    pack = Pack(PACK)
    pairs = [pack.items[0].pairs[0].model_copy(update={"link": None})]
    pack.items = [pack.items[0].model_copy(update={"pairs": pairs})]
    with pytest.raises(ValueError, match="former merge question"):
        check_pack_for("adjudication", pack, km[1].cfg)
