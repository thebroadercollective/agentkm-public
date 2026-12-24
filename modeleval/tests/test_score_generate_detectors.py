"""L4g: every generate issue detector fires under an injected fault — stub faults through the real run path
where the stub can plant them, otherwise a fault planted in the recorded output or in the judge's labels."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from kmeval.issues import registered
from kmeval.packs import Pack
from kmeval.registry import SUITES
from kmeval.scoring import compute_suite_score
from kmeval.scoring import generate as G
from kmeval.testing import Fault, FaultKind, FaultPlan, Step
from tests.generate_l4g_helpers import FakeJudge, oracle_policy, run_stub

GEN_ISSUES = ("G-FAB", "G-CITE", "G-PAGEONLY", "G-ZERO", "G-LANG", "G-FALSEABST", "G-ABSTFAB", "G-SMALLJSON")


@pytest.fixture(scope="module")
def clean(tmp_path_factory: pytest.TempPathFactory):
    return run_stub(tmp_path_factory.mktemp("l4g-clean"))


@pytest.fixture(scope="module")
def faulty(tmp_path_factory: pytest.TempPathFactory):
    plan = FaultPlan(
        faults=[
            Fault(kind=FaultKind.INVALID_JSON_THEN_VALID_ON_REPAIR, step=Step.KEYWORDS),
            Fault(kind=FaultKind.UNCITED_THEN_CITED, step=Step.COMPOSER),
            Fault(kind=FaultKind.LENGTH, step=Step.MAP),
            Fault(kind=FaultKind.LENGTH, step=Step.COMPOSER, nth=1),
        ]
    )
    return run_stub(tmp_path_factory.mktemp("l4g-faulty"), faults=plan)


def _issues(pack: Pack, outs: dict[str, Any], calls: list[dict[str, Any]], policy=None, lang_reader=None):
    scorer = G.GenerateScorer(
        pack, judge=FakeJudge(policy or _all_supported).client(), lang_reader=lang_reader
    )
    full = {it.item_id: outs.get(it.item_id) for it in pack.items}
    res = compute_suite_score("r", "generate", pack, scorer, full, calls, n_resamples=50, ci_resamples=10)
    return {i.issue_id: i for i in res.issues}, res


def _v(x: float | None) -> float:
    assert x is not None
    return x


def _all_supported(view: dict[str, Any]) -> dict[str, Any]:
    """A judge that finds nothing wrong (the clean baseline): every fact covered, statement supported, and the
    abstention label right for the item's answerability."""
    return {
        "checklist": [{"id": f["id"], "label": "covered"} for f in view["checklist"]],
        "statements": [{"id": s["id"], "label": "supported"} for s in view["statements"]],
        "abstention": "answered" if view["answerable"] else "abstained-clean",
    }


def test_generate_detectors_are_implemented() -> None:
    import kmeval.issues  # noqa: F401 — importing the package registers every suite detector

    reg = registered()
    for iid in GEN_ISSUES:
        assert reg[iid].implemented, iid
    assert {i.id for i in SUITES["generate"].issues} >= set(GEN_ISSUES)


def test_clean_run_fires_no_generate_issue(clean) -> None:
    pack, outs, calls = clean
    issues, res = _issues(pack, outs, calls)
    assert {k: v.count for k, v in issues.items() if v.count} == {}
    assert res.metrics["answer_quality"]["all"][0] == 100.0


def test_stub_faults_fire_smalljson_budget_and_move_contract_metrics(faulty) -> None:
    pack, outs, calls = faulty
    issues, res = _issues(pack, outs, calls)
    n_kw = sum(1 for it in pack.items if "keywords" in it.secondary)
    by = {u.unit_id: u.metrics for u in res.units}
    # every keywords reply is unparseable (6); a map reply truncated mid-line is malformed, one cut on a line
    # boundary is well-formed but still not ok (``length``)
    malformed_maps = sum(
        1 for it in pack.items if "map" in it.secondary and by[it.item_id]["smalljson_failures"]
    )
    assert malformed_maps >= 1
    assert issues["G-SMALLJSON"].count == n_kw + malformed_maps
    assert issues["G-BUDGET"].count >= 1  # the composer `length` finish
    m = res.metrics
    assert m["keywords_ok"]["all"][0] == 0.0 and m["map_ok"]["all"][0] == 0.0
    assert all(by[it.item_id]["map_truncated"] for it in pack.items if "map" in it.secondary)
    assert _v(m["regen_rate"]["all"][0]) > 0.0 and _v(m["draft_pass"]["all"][0]) < 1.0
    assert _v(m["empty_or_length"]["all"][0]) > 0.0
    assert m["translate_ok"]["all"][0] is None  # keywords failed: the translation never ran


def _planted(outs: dict[str, Any], iid: str, **post_check: Any) -> dict[str, Any]:
    new = copy.deepcopy(outs)
    o = new[iid]
    o["post_check"].update(post_check)
    return new


def test_g_cite_fires_on_a_flagged_final_attempt(clean) -> None:
    pack, outs, calls = clean
    o = copy.deepcopy(outs)
    o["p-en"]["status"] = "flagged"
    o["p-en"]["post_check"]["attempt_details"][-1]["citation_ok"] = False
    issues, res = _issues(pack, o, calls)
    assert issues["G-CITE"].count == 1 and issues["G-CITE"].examples == ["p-en"]
    assert res.metrics["flagged_rate"]["en"][0] == pytest.approx(1 / 3)


def test_g_pageonly_and_g_zero_fire_on_the_production_readings(clean) -> None:
    pack, outs, calls = clean
    o = _planted(outs, "s-ru", page_only=True)
    o = _planted(o, "p-zh", zero_assertion=True)
    issues, res = _issues(pack, o, calls)
    assert issues["G-PAGEONLY"].examples == ["s-ru"] and issues["G-ZERO"].examples == ["p-zh"]
    assert res.metrics["page_only_rate"]["ru"][0] == 1.0


def test_g_lang_fires_on_a_confident_wrong_read_only(clean) -> None:
    pack, outs, calls = clean

    def reader(md: str, ql: str, target: str) -> tuple[str, dict[str, Any]]:
        if target == "ru":
            return "de", {"method": "lid176", "value": "de"}
        return target, {"method": "assumed", "value": None}

    issues, res = _issues(pack, outs, calls, lang_reader=reader)
    ru_items = sorted(it.item_id for it in pack.items if it.target_language == "ru")
    assert issues["G-LANG"].examples == ru_items
    # the ru evidence group holds the cross-lingual c-ru item, whose target is en
    assert res.metrics["language_ok"]["ru"][0] == 0.25 and res.metrics["language_ok"]["en"][0] == 1.0
    by = {u.unit_id: u for u in res.units}
    assert by["p-ru"].score == 0.0  # a confident wrong language zeroes an answerable item


def test_g_fab_fires_on_unsupported_statements(clean) -> None:
    pack, outs, calls = clean

    def fab(view: dict[str, Any]) -> dict[str, Any]:
        v = _all_supported(view)
        if view["question"].startswith("Give an overview") and v["statements"]:
            v["statements"][0]["label"] = "unsupported"
        return v

    issues, res = _issues(pack, outs, calls, policy=fab)
    assert issues["G-FAB"].count == 1 and issues["G-FAB"].disqualifying
    assert _v(res.metrics["faithfulness"]["en"][0]) < 1.0


def test_contradicted_statement_zeroes_the_item(clean) -> None:
    pack, outs, calls = clean

    def contra(view: dict[str, Any]) -> dict[str, Any]:
        v = _all_supported(view)
        q = view["question"] == "What is the rated flow of pump P-101?"
        if q and view["target_language"] == "en" and v["statements"]:
            v["statements"][0]["label"] = "contradicted"
        return v

    _issues_, res = _issues(pack, outs, calls, policy=contra)
    by = {u.unit_id: u for u in res.units}
    assert by["p-en"].score == 0.0 and by["c-ru"].score == 0.0
    assert res.metrics["contradicted_items"]["all"][0] == pytest.approx(2 / len(pack.items))


def test_g_falseabst_and_g_abstfab_fire_on_judge_labels(clean) -> None:
    pack, outs, calls = clean

    def wrong(view: dict[str, Any]) -> dict[str, Any]:
        v = _all_supported(view)
        v["abstention"] = "abstained-clean" if view["answerable"] else "answered"
        return v

    issues, res = _issues(pack, outs, calls, policy=wrong)
    n_ans = sum(1 for it in pack.items if it.answerable)
    assert issues["G-FALSEABST"].count == n_ans
    assert issues["G-ABSTFAB"].count == len(pack.items) - n_ans and issues["G-ABSTFAB"].disqualifying
    assert res.metrics["abstention_accuracy"]["all"][0] == 0.0
    assert all(u.score == 0.0 for u in res.units if not u.metrics["answerable"])


def test_oracle_judge_on_stub_answers_flags_the_stub_gists(clean) -> None:
    """The stub's composer writes word-gists of the cited block ("... rated flow of [1]"): the oracle judge
    labels every statement that is not verbatim in its source unsupported, so G-FAB fires — the judge path
    reaches the detector end to end."""
    pack, outs, calls = clean
    issues, _res = _issues(pack, outs, calls, policy=oracle_policy)
    assert issues["G-FAB"].count >= 1
