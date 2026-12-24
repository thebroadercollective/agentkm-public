"""L4g: the generate judge — view builder, strict verdict schema, per-item score, judge canaries."""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

import pytest
from pydantic import ValidationError

from kmeval.packs import GenerateItem
from kmeval.scoring import generate as G
from tests.generate_l4g_helpers import FakeJudge, items, oracle_policy


def _item(iid: str) -> GenerateItem:
    return next(i for i in items() if i.item_id == iid)


def test_view_carries_only_cited_blocks_and_resolves_unresolved() -> None:
    it = _item("p-en")
    view = G.build_view(
        it, "Valve V-7 opens at a pressure of 16 bar [2]. Something else [9].", G.cite_map(it, None)
    )
    assert [s["cite"] for s in view["sources"]] == [2]
    assert it.blocks[0].text not in json.dumps(view)  # the uncited block never reaches the judge
    assert view["unresolved"] == [9]
    assert [s["cites"] for s in view["statements"]] == [[2], [9]]
    assert view["checklist"] == [
        {"id": "F1", "fact": it.checklist[0].text, "evidence": it.checklist[0].anchor}
    ]


def test_statements_follow_production_segmentation() -> None:
    md = (
        "## Summary\n\n"
        "Pump P-101 has a rated flow of 120 m3/h [1]. The pump is not rated for seawater [1].\n\n"
        "> ⚠ Some statements were removed because they lacked resolvable citations.\n\n"
        "- Valve V-7 opens at 16 bar [2].\n"
        "Is it?\n"
    )
    st = G.statements(G.canonical_markdown(md))
    assert [s.text for s in st] == [
        "Pump P-101 has a rated flow of 120 m3/h.",
        "The pump is not rated for seawater.",
        "Valve V-7 opens at 16 bar.",
    ]
    assert [s.cites for s in st] == [(1,), (1,), (2,)]
    # production's own abstention sentences are not statements, in any language
    for t in (
        "The corpus does not contain information that answers this question.",
        "语料库中没有可以回答此问题的信息。",
    ):
        assert G.statements(t) == []


def test_verdict_schema_is_strict() -> None:
    good = {"checklist": [{"id": "F1", "label": "covered"}], "statements": [], "abstention": "answered"}
    G.GenerateVerdict.model_validate(good)
    with pytest.raises(ValidationError):
        G.GenerateVerdict.model_validate({**good, "extra": 1})
    with pytest.raises(ValidationError):
        G.GenerateVerdict.model_validate({**good, "abstention": "abstained"})
    with pytest.raises(ValidationError):
        G.GenerateVerdict.model_validate({**good, "checklist": [{"id": "F1", "label": "present"}]})


def test_verdict_id_check() -> None:
    view: dict[str, Any] = {"checklist": [{"id": "F1"}], "statements": [{"id": "S1"}, {"id": "S2"}]}
    v = G.GenerateVerdict.model_validate(
        {
            "checklist": [{"id": "F1", "label": "covered"}],
            "statements": [{"id": "S1", "label": "supported"}],
            "abstention": "answered",
        }
    )
    assert G.verdict_id_error(v, view) == "statements ids differ from the view"


def _m(**kw: Any) -> dict[str, Any]:
    base = {"delivered": True, "judge_ok": True, "language_ok": True, "contradicted_statements": 0}
    return {**base, **kw}


def test_item_score_formula() -> None:
    a, u = _item("s-en"), _item("u-en")
    assert G.item_score(a, _m(completeness=1.0, faithfulness=1.0)) == 100.0
    assert G.item_score(a, _m(completeness=0.5, faithfulness=1.0)) == 75.0
    assert G.item_score(a, _m(completeness=1.0, faithfulness=0.5, contradicted_statements=1)) == 0.0
    assert G.item_score(a, _m(completeness=1.0, faithfulness=1.0, language_ok=False)) == 0.0
    assert G.item_score(a, _m(completeness=1.0, faithfulness=1.0, language_ok=None)) == 100.0  # assumed read
    assert G.item_score(a, _m(judge_ok=False)) is None
    assert G.item_score(a, _m(delivered=False)) == 0.0
    assert G.item_score(a, _m(empty_answer=True)) == 0.0
    assert G.item_score(u, _m(abstention="abstained-clean")) == 100.0
    assert G.item_score(u, _m(abstention="abstained-with-fabrication")) == 0.0
    assert G.item_score(u, _m(abstention="answered")) == 0.0


def test_judge_metrics_partial_is_half() -> None:
    a = _item("s-en")
    v = G.GenerateVerdict.model_validate(
        {
            "checklist": [{"id": "F1", "label": "covered"}, {"id": "F2", "label": "partial"}],
            "statements": [{"id": "S1", "label": "supported"}, {"id": "S2", "label": "unsupported"}],
            "abstention": "answered",
        }
    )
    m = G.judge_metrics(a, v)
    assert m["completeness"] == 0.75 and m["faithfulness"] == 0.5 and m["abstention_correct"] is True


def test_language_gate_uses_production_reader_confident_only() -> None:
    it = _item("p-ru")
    calls: list[dict[str, Any]] = []
    out = {"markdown": "Pump P-101 has a rated flow of 120 m3/h [1]. " * 8, "post_check": {}, "path": "point"}
    m = G.deterministic_metrics(it, out, calls, G.default_lang_reader)
    assert m["language"]["method"] == "lid176" and m["language"]["value"] == "en"
    assert m["language_ok"] is False  # a confident English read on a Russian target
    short = {**out, "markdown": "Pump P-101 [1]."}
    m2 = G.deterministic_metrics(it, short, calls, G.default_lang_reader)
    assert m2["language"]["method"] == "assumed" and m2["language_ok"] is True


# ---------------------------------------------------------------------------------------------- canaries


def test_canaries_cover_every_defect_and_are_deterministic() -> None:
    a = G.make_canaries(items(), n=40, seed=7)
    b = G.make_canaries(items(), n=40, seed=7)
    assert len(a) == 40
    assert [c.model_dump() for c in a] == [c.model_dump() for c in b]
    assert set(Counter(c.defect for c in a)) == set(G.CANARY_DEFECTS)
    assert len({c.canary_id for c in a}) == 40
    for c in a:
        assert c.suite == "generate"
        assert set(c.expected) <= {"kind", "id", "label"}
        view = c.payload["view"]
        if c.expected["kind"] == "statement":
            assert c.expected["id"] in {s["id"] for s in view["statements"]}
        if c.expected["kind"] == "checklist":
            assert c.expected["id"] in {f["id"] for f in view["checklist"]}
    assert len(G.make_canaries(items(), n=60, seed=1)) == 60


def test_canaries_round_trip_through_the_pack_model(tmp_path) -> None:
    from kmeval.packs import JudgeCanary

    for c in G.make_canaries(items()):
        assert JudgeCanary.model_validate_json(c.model_dump_json()) == c


def test_oracle_judge_scores_every_canary_and_a_lazy_judge_fails() -> None:
    canaries = G.make_canaries(items())
    reqs = [G.judge_request(c.canary_id, c.payload["view"], bypass_cache=True) for c in canaries]
    res = FakeJudge(oracle_policy).client().judge_many(reqs, G.GenerateVerdict)
    assert all(G.canary_correct(r, c) for r, c in zip(res, canaries, strict=True))

    def lazy(view: dict[str, Any]) -> dict[str, Any]:
        return {
            "checklist": [{"id": f["id"], "label": "covered"} for f in view["checklist"]],
            "statements": [{"id": s["id"], "label": "supported"} for s in view["statements"]],
            "abstention": "answered",
        }

    res2 = FakeJudge(lazy).client().judge_many(reqs, G.GenerateVerdict)
    acc = sum(G.canary_correct(r, c) for r, c in zip(res2, canaries, strict=True)) / len(canaries)
    assert acc < 0.6


def test_canary_with_wrong_ids_is_wrong() -> None:
    c = G.make_canaries(items(), n=1)[0]

    def bad(view: dict[str, Any]) -> dict[str, Any]:
        v = oracle_policy(view)
        v["checklist"] = v["checklist"] + [{"id": "F99", "label": "covered"}]
        return v

    req = G.judge_request(c.canary_id, c.payload["view"], bypass_cache=True)
    (r,) = FakeJudge(bad).client().judge_many([req], G.GenerateVerdict)
    assert r.ok and not G.canary_correct(r, c)


def test_pack_canaries_take_precedence(tmp_path) -> None:
    from tests.generate_l4g_helpers import write_l4g_pack

    pack = write_l4g_pack(tmp_path / "p")
    own = G.make_canaries(items(), n=3, seed=5)
    (tmp_path / "p" / "judge").mkdir()
    (tmp_path / "p" / "judge" / "canaries.jsonl").write_text(
        "\n".join(c.model_dump_json() for c in own) + "\n", encoding="utf-8"
    )
    from kmeval.packs import Pack

    assert [c.canary_id for c in G.GenerateScorer(Pack(tmp_path / "p")).canaries] == [
        c.canary_id for c in own
    ]
    assert len(G.GenerateScorer(pack).canaries) == 40


def test_rubric_is_pinned_and_sha_is_stable() -> None:
    assert G.rubric_sha() == G.rubric_sha()
    req = G.judge_request("x", {"a": 1})
    assert req.prompt_sha == G.rubric_sha() and req.messages[0]["content"] == G.rubric_text()


TRICKY = [
    "## Head\n\nPump P-101 has a rated flow of 120 m3/h [1][2]. The pump is not rated for seawater [1].\n",
    "- item one [1].\n  - nested item two [2].\n\n| a | b |\n|---|---|\n| flow | 120 m3/h [1] |\n",
    "Насос Н-101 имеет номинальную подачу 120 м3/ч [1].\n\n> ⚖ **Conflicting sources:** x [[claim:abc]]\n",
    "水泵P-101的额定流量为120立方米每小时[1]。该水泵不适用于海水 [1]。",
]


@pytest.mark.parametrize("md", TRICKY)
def test_canonical_rendering_absorbs_rendering_only_changes(md: str) -> None:
    variants = [
        md.replace("\n", "\r\n"),
        re.sub(r"(?<=\S) ", "  ", md),  # interior spaces doubled (indentation is structure)
        "\n\n" + md.replace("\n", "   \n") + "\n\n\n",
        re.sub(r" \[(\d)", r"[\1", md).replace("][", "] ["),  # [n] marker spacing
        md.replace("\n\n", "\n\n\n"),
    ]
    want = G.canonical_markdown(md)
    assert G.canonical_markdown(want) == want  # idempotent
    for v in variants:
        assert G.canonical_markdown(v) == want, repr(v)
    it = _item("p-en")
    views = {json.dumps(G.build_view(it, v, G.point_cite_map(it)), sort_keys=True) for v in [md, *variants]}
    assert len(views) == 1


def test_contradicted_fact_canary_leaves_no_intact_anchor() -> None:
    """Session 139 P6: the planted change must break the fact's own anchor, never a number elsewhere."""
    its = {it.item_id: it for it in items()}
    seen = 0
    for c in G.make_canaries(items(), n=60, seed=3):
        if c.defect != "contradicted-fact":
            continue
        seen += 1
        it = its[c.payload["item_id"]]
        anchor = it.checklist[int(c.expected["id"][1:]) - 1].anchor
        text = " ".join(s["text"] for s in c.payload["view"]["statements"])
        assert anchor not in text
    assert seen > 0
