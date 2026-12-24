"""Lane L4x: every km-extract detector fires under an injected fault (DESIGN §6) and stays quiet without."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest

from kmeval.issues import DetectorContext, Hit, registered, run_detectors
from kmeval.issues import extract_detectors as xd
from kmeval.issues.engine import call_content
from kmeval.kmpin import EXTRACT_PASSES
from kmeval.packs import Manifest
from kmeval.scoring import UnitResult, compute_suite_score
from kmeval.scoring.extract import ExtractScorer, make_scorer
from tests.score_extract_support import FakeJudge, registry_guard, stub_run

FAST: dict[str, Any] = {"n_resamples": 200, "ci_resamples": 20}


@pytest.fixture(autouse=True)
def _registry() -> Iterator[None]:
    yield from registry_guard()


def _issues(kinds: list[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    run = stub_run(kinds)
    scorer = ExtractScorer(judge=FakeJudge().client())
    res = compute_suite_score("r", "extract", run.pack, scorer, run.outputs, run.calls, **FAST)
    return {i.issue_id: i for i in res.issues}, {k: v["all"][0] for k, v in res.metrics.items()}


def test_length_fault_fires_x_trunc() -> None:
    iss, m = _issues(["length"])
    assert iss["X-TRUNC"].count == 1 and iss["X-TRUNC"].rates["en"] == 1.0 and iss["X-TRUNC"].fired
    n = 3 * EXTRACT_PASSES + 1  # stub run: 3 items x passes + the faulted call sent again
    # the rate is over every generation: the claims passes and each item's one relation-step call
    assert m["truncation_rate"] == pytest.approx(1 / (n + 3)) and m["schema_valid_first"] == pytest.approx(
        (n - 1) / n
    )
    assert iss["X-LOOP"].count == 0 and iss["X-JSON"].count == 0


def test_repetition_fault_fires_x_loop_critical() -> None:
    iss, m = _issues(["repetition"])
    assert iss["X-LOOP"].count == 1 and iss["X-LOOP"].disqualifying
    assert m["repetition_rate"] == pytest.approx(1 / (3 * EXTRACT_PASSES + 1 + 3))


def test_invalid_first_answer_is_repaired_no_x_json() -> None:
    iss, m = _issues(["invalid_json_then_valid_on_repair"])
    assert m["schema_valid_first"] < 1.0 and iss["X-JSON"].count == 0


def test_an_invalid_repair_of_a_unit_indexed_call_fires_x_json() -> None:
    """The repair is the original request again, so its step comes from km's own request tag; its answer is
    judged in the unit-indexed shape (production's translation, then its validator)."""
    run = stub_run(["invalid_json_then_valid_on_repair"])
    (rep,) = [c for c in run.calls if c["step"] == "extract-repair"]
    assert xd.extract_call_valid(rep)
    assert not xd.extract_output_valid(call_content(rep))  # read as the old envelope it would count as broken
    bad = {**rep, "response": json.dumps({"choices": [{"message": {"content": '{"chunks": {"x": 1'}}]})}
    assert _run([bad])["X-JSON"].count == 1 and _run([rep])["X-JSON"].count == 0
    dropped = json.loads(call_content(rep))
    for ch in dropped["chunks"].values():
        ch["entities"] = [{k: v for k, v in e.items() if k != "kind"} for e in ch["entities"]]
    bad = {**rep, "response": json.dumps({"choices": [{"message": {"content": json.dumps(dropped)}}]})}
    assert not xd.extract_call_valid(bad)  # a missing required field is refused as production refuses it


def test_baseline_stub_run_is_quiet_on_call_detectors() -> None:
    iss, _ = _issues([])
    assert all(iss[i].count == 0 for i in ("X-JSON", "X-TRUNC", "X-LOOP"))
    for c in stub_run().calls:
        assert not xd.tail_loop(call_content(c))


# ------------------------------------------------------------------------------------------ synthetic rows


def _call(step: str, content: str, **kw: Any) -> dict[str, Any]:
    return {
        "item_id": kw.pop("item_id", "x-en"),
        "step": step,
        "superseded": kw.pop("superseded", 0),
        "request": json.dumps(kw.pop("request", {})),
        "response": json.dumps({"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}),
        "finish_reason": kw.pop("finish_reason", "stop"),
        "native_finish": kw.pop("native_finish", None),
        "status_code": 200,
        "error": None,
    }


UNITS = [UnitResult(unit_id="x-en:c1", item_id="x-en", language="en")]


def _run(calls: list[dict[str, Any]], units: list[UnitResult] = UNITS, cal: dict[str, Any] | None = None):
    xd.ensure_registered()
    man = None
    if cal is not None:
        man = Manifest(
            pack_id="p", suite="extract", version=1, km_sha="k", items_sha256="0", budget_output_tokens=1,
            calibration=cal,
        )  # fmt: skip
    return {
        r.issue_id: r
        for r in run_detectors(DetectorContext(suite="extract", units=units, calls=calls, manifest=man))
    }


def test_x_json_fires_on_an_invalid_repair_only() -> None:
    good = json.dumps({"chunks": {}})
    calls = [
        _call("extract", "{broken"),
        _call("extract-repair", "{still broken"),
        _call("extract", "{x"),
        _call("extract-repair", good),
        _call("extract-repair", "{nope", superseded=1),
    ]
    r = _run(calls)
    assert r["X-JSON"].count == 1 and r["X-JSON"].disqualifying and r["X-JSON"].examples == ["x-en:c1"]


def test_x_loop_ngram_and_detector_params() -> None:
    loop = '{"chunks": {"a": {"claims": [' + '{"entity_surface": "Pump"},' * 60
    native = _call("extract", "{}", native_finish=json.dumps({"stop_reason": "repetition_detected"}))
    r = _run([_call("extract", loop, finish_reason="length"), native])
    assert r["X-LOOP"].count == 2 and r["X-TRUNC"].count == 1
    r2 = _run([_call("extract", loop)], cal={"detector_params": {"X-LOOP": {"min_repeats": 500}}})
    assert r2["X-LOOP"].count == 0
    with pytest.raises(ValueError, match="unknown key"):
        _run([_call("extract", loop)], cal={"detector_params": {"X-LOOP": {"bogus": 1}}})
    assert xd.tail_loop("ab" * 400, min_period=2) and not xd.tail_loop("ab" * 100, min_period=2)
    varied = json.dumps(
        {"chunks": {f"c{i}": {"claims": [{"value_raw": f"{i * 37} kW"}]} for i in range(200)}}
    )
    assert not xd.tail_loop(varied)


def test_unit_metric_detectors_fire_on_their_counts() -> None:
    units = [
        UnitResult(
            unit_id="x-en:c1", item_id="x-en", language="en",
            metrics={"judge_U": 2, "translated_n": 1, "pol_double_n": 3, "P_scope": 1, "empty_flag": 1,
                     "item_v2_dropped": 4, "item_xattr": 2},
        ),
        UnitResult(unit_id="x-ru:c2", item_id="x-ru", language="ru", metrics={"empty_flag": 0, "judge_U": 0}),
    ]  # fmt: skip
    r = _run([], units)
    want = {"X-UNSUP": 6, "X-TRANSL": 1, "X-POL": 3, "X-SCOPE": 1, "X-EMPTY": 1, "X-XATTR": 2}
    assert {k: r[k].count for k in want} == want
    assert all(r[k].examples == ["x-en:c1"] and r[k].rates["ru"] == 0.0 for k in want)
    assert r["X-EMPTY"].severity == "major" and not r["X-POL"].disqualifying
    th = _run([], units, cal={"issue_thresholds": {"X-UNSUP": {"rate": 5.0}}})
    assert not th["X-UNSUP"].fired and th["X-UNSUP"].count == 6


def test_support_judge_validity() -> None:
    schema = {
        "properties": {
            "answers": {"minItems": 2, "maxItems": 2, "items": {"properties": {"line": {"maximum": 3}}}}
        }
    }
    req = {"response_format": {"json_schema": {"schema": schema}}}
    two = {"answers": [{"claim": k, "verdict": "SUPPORTED", "missing": [], "line": 0} for k in range(2)]}
    assert xd.support_judge_valid(_call("support-judge", json.dumps(two), request=req))
    one = {"answers": two["answers"][:1]}
    assert not xd.support_judge_valid(_call("support-judge", json.dumps(one), request=req))
    assert not xd.support_judge_valid(
        _call("support-judge", json.dumps(two), request=req, finish_reason="length")
    )
    assert not xd.support_judge_valid(_call("support-judge", json.dumps(two), request={}))


def test_ensure_registered_is_idempotent_and_respects_other_detectors() -> None:
    from kmeval.issues import engine as eng

    def mine(ctx: DetectorContext) -> list[Hit]:
        return [Hit(language="en", n=7)]

    eng._REGISTRY["X-POL"] = eng.DetectorDef("X-POL", mine, True, ("extract",))  # noqa: SLF001
    xd.ensure_registered()
    xd.ensure_registered()
    reg = registered()
    assert reg["X-POL"].fn is mine
    assert all(reg[i].implemented for i in xd.DETECTORS)
    assert reg["X-JSON"].fn is xd.x_json


def test_make_scorer_registers_the_detectors() -> None:
    from kmeval.issues import unimplemented

    # importing kmeval.issues already registered them (no order dependence); building a scorer is harmless
    assert not set(xd.DETECTORS) & set(unimplemented())
    make_scorer(stub_run().pack, judge=FakeJudge().client())
    assert not set(xd.DETECTORS) & set(unimplemented())


def test_support_judge_rows_from_a_real_run_are_valid() -> None:
    from tests.score_extract_support import fakellm_run

    run = fakellm_run()
    assert {c["step"] for c in run.calls} >= {"extract", "support-judge"}
    scorer = ExtractScorer(judge=FakeJudge().client())
    res = compute_suite_score("r", "extract", run.pack, scorer, run.outputs, run.calls, **FAST)
    m = {k: v["all"][0] for k, v in res.metrics.items()}
    assert m["support_judge_valid"] == 1.0 and m["schema_valid_first"] == 1.0
    assert m["production_survival"] is not None and 0.0 <= m["production_survival"] <= 1.0
