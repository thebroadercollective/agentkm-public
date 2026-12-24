"""kmeval.compare: the API-CONTRACT compare JSON from current scorings (fake suite scorer)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from kmeval import db
from kmeval.compare import compare, run_summary
from kmeval.scoring import score_run
from tests.test_scoring_core_driver import (
    FAST,
    N_UNITS,
    FakeScorer,
    make_run,
    pack,
    register_bad_detector,
)
from tests.test_scoring_core_driver import restore_registry as restore_registry

CMP: dict[str, Any] = {"n_resamples": 1000, "sig_resamples": 300}
CAL = {"noise_floor": 2.0, "mdd": 5.0}  # score100 units (C2: 0..100, no scaling)


@pytest.fixture()
def conn(tmp_path: Path) -> sqlite3.Connection:
    return db.connect(tmp_path / "k.db")


def _scored(
    conn: sqlite3.Connection,
    run_id: str,
    tmp: Path,
    cal: dict[str, Any] | None = CAL,
    scorer: Any = None,
    **kw: Any,
) -> str:
    make_run(conn, run_id, **kw)
    return score_run(conn, run_id, "extract", pack(calibration=cal, tmp=tmp) if cal else pack(),
                     scorer or FakeScorer(scale=100.0), **FAST)  # fmt: skip


def test_better_verdict_and_contract_shape(conn: sqlite3.Connection, tmp_path: Path) -> None:
    _scored(conn, "ref", tmp_path, name="Incumbent")
    _scored(conn, "cand", tmp_path, shift=0.1, name="Candidate", think_on=["x-en"])
    out = compare(conn, ["cand", "ref"], "ref", **CMP)
    assert "refused" not in out
    assert set(out) == {"reference", "runs", "suites"} and out["reference"] == "ref"
    assert [r["id"] for r in out["runs"]] == ["cand", "ref"]
    assert set(out["runs"][0]) == {
        "id", "created_at", "status", "model_name", "quantization", "candidate_model", "suites", "pack_ids",
        "km_sha", "saved", "name", "description", "headline",
    }  # fmt: skip
    assert set(out["runs"][0]["headline"]["extract"]) == {"value", "ci_lo", "ci_hi", "disqualified"}
    s = out["suites"]["extract"]
    assert set(s) == {"verdicts", "metrics", "issues_diff", "items"}
    [v] = s["verdicts"]
    assert set(v) == {
        "run", "vs", "verdict", "delta", "ci_lo", "ci_hi", "noise_floor", "mdd", "sentence", "by_language",
        "calibrated", "judged", "units",
    }  # fmt: skip
    assert set(v["by_language"]) == {"en", "ru", "zh"}
    ru = v["by_language"]["ru"]
    assert set(ru) == {
        "verdict", "delta", "ci_lo", "ci_hi", "noise_floor", "mdd", "sentence", "calibrated",
        "judged", "units",
    }  # fmt: skip
    assert ru["sentence"].endswith(f"Judged {N_UNITS} of {N_UNITS} units.")
    assert (v["judged"], v["units"]) == (3 * N_UNITS, 3 * N_UNITS)
    assert ru["sentence"].startswith("Candidate is better for km-extract in Russian: +")
    assert ru["noise_floor"] is None  # CAL is overall-only: per-language lines say "not calibrated"
    assert v["run"] == "cand" and v["vs"] == "ref" and v["verdict"] == "better"
    assert 5.0 < v["delta"] <= 10.0 and v["ci_lo"] > 0
    assert v["noise_floor"] == 2.0 and v["mdd"] == 5.0
    assert v["sentence"].startswith("Candidate is better for km-extract: +")
    assert v["sentence"].endswith("Extraction Quality; noise floor 2.0; MDD 5.0. Judged 60 of 60 units.")
    eq = s["metrics"]["extraction_quality"]
    assert set(eq) == {"en", "ru", "zh", "all"}
    cells = {c["run"]: c for c in eq["all"]}
    assert set(cells["cand"]) == {"run", "value", "ci_lo", "ci_hi", "best", "sig_vs_ref"}
    assert cells["cand"]["best"] and not cells["ref"]["best"]
    assert cells["cand"]["sig_vs_ref"] and not cells["ref"]["sig_vs_ref"]
    # truncation_rate is lower-is-better; it has no per-unit value under that id -> no paired claim
    tr = {c["run"]: c for c in s["metrics"]["truncation_rate"]["all"]}
    assert tr["cand"]["best"] == (tr["cand"]["value"] <= tr["ref"]["value"])
    assert tr["cand"]["sig_vs_ref"] is False
    # keyfact_recall carries a per-unit value under its own id -> a paired claim is made
    kr = {c["run"]: c for c in s["metrics"]["keyfact_recall"]["all"]}
    assert kr["cand"]["sig_vs_ref"] is True and kr["ref"]["sig_vs_ref"] is False
    [think] = [d for d in s["issues_diff"] if d["issue_id"] == "X-THINK"]
    assert think["change"] == "new" and think["severity"] == "major"
    assert [p["run"] for p in think["per_run"]] == ["cand", "ref"] and think["per_run"][0]["count"] == 1
    assert set(think["per_run"][0]) == {"run", "count", "rate"}
    items = s["items"]
    assert len(items) == 50 <= 3 * N_UNITS
    spreads = [i["spread"] for i in items]
    assert spreads == sorted(spreads, reverse=True)
    assert set(items[0]) == {"unit_id", "language", "per_run", "spread"}
    json.dumps(out)  # JSON-serialisable


def test_identical_runs_no_difference(conn: sqlite3.Connection, tmp_path: Path) -> None:
    _scored(conn, "a", tmp_path)
    _scored(conn, "b", tmp_path)
    out = compare(conn, ["a", "b"], "a", **CMP)
    [v] = out["suites"]["extract"]["verdicts"]
    assert v["verdict"] == "no_difference" and v["delta"] == 0.0
    assert v["sentence"] == (
        "No difference detected between model-b and model-a for km-extract: "
        "+0.0 [0.0, 0.0] Extraction Quality; noise floor 2.0; this pack can detect >= 5.0 (MDD)."
        " Judged 60 of 60 units."
    )
    assert all(not c["sig_vs_ref"] for c in out["suites"]["extract"]["metrics"]["extraction_quality"]["all"])
    assert all(c["best"] for c in out["suites"]["extract"]["metrics"]["extraction_quality"]["all"])  # ties
    assert out["suites"]["extract"]["issues_diff"] == [
        d for d in out["suites"]["extract"]["issues_diff"] if d["change"] == "same"
    ]


def test_uncalibrated_sentence(conn: sqlite3.Connection, tmp_path: Path) -> None:
    _scored(conn, "a", tmp_path, cal=None)
    _scored(conn, "b", tmp_path, cal=None, shift=-0.2)
    [v] = compare(conn, ["b", "a"], "a", **CMP)["suites"]["extract"]["verdicts"]
    assert v["verdict"] == "worse" and v["noise_floor"] is None and v["mdd"] is None
    assert v["sentence"].endswith("noise floor not calibrated; MDD not calibrated. Judged 60 of 60 units.")


@pytest.mark.usefixtures("restore_registry")
def test_disqualified_and_gone(conn: sqlite3.Connection, tmp_path: Path) -> None:
    register_bad_detector()
    _scored(conn, "ref", tmp_path, bad={"x-ru": [0, 3]})
    _scored(conn, "cand", tmp_path, shift=0.1)
    out = compare(conn, ["ref", "cand"], "ref", **CMP)
    [v] = out["suites"]["extract"]["verdicts"]
    assert v["verdict"] == "disqualified"
    assert v["sentence"] == "model-ref is disqualified for km-extract: X-JSON ×2. Judged 60 of 60 units."
    assert out["runs"][0]["headline"]["extract"]["disqualified"] is True
    [xj] = [d for d in out["suites"]["extract"]["issues_diff"] if d["issue_id"] == "X-JSON"]
    assert xj["change"] == "gone" and xj["severity"] == "critical"


def test_three_runs(conn: sqlite3.Connection, tmp_path: Path) -> None:
    for rid, sh in (("a", 0.0), ("b", 0.1), ("c", -0.1)):
        _scored(conn, rid, tmp_path, shift=sh)
    out = compare(conn, ["a", "b", "c"], "a", **CMP)
    vs = {v["run"]: v["verdict"] for v in out["suites"]["extract"]["verdicts"]}
    assert vs == {"b": "better", "c": "worse"}
    cells = out["suites"]["extract"]["metrics"]["extraction_quality"]["all"]
    assert [c["best"] for c in cells] == [False, True, False]


@pytest.mark.parametrize(
    ("kw_b", "scorer_b", "reason"),
    [
        ({"km_sha": "k2"}, None, "different versions of AgentKM"),
        ({"pack_ids": {"extract": "other-pack"}}, None, "different pack ids"),
        ({}, FakeScorer(version="fake-2", scale=100.0), "mismatched scorer versions"),
        ({}, FakeScorer(judge_id="km-verify=other", scale=100.0), "different judges"),
        ({}, FakeScorer(prompt_sha="z" * 64, scale=100.0), "different judge prompts"),
        ({}, FakeScorer(canary=[True] * 30 + [False] * 10, scale=100.0), "judge unreliable for model-b"),
        ({}, FakeScorer(canary=None, scale=100.0), "judge canaries not measured for model-b"),
        (
            {},
            FakeScorer(canary=[True] * 23, unanswered={"a": (9, 20), "b": (8, 20)}, scale=100.0),
            "judge unreliable for model-b (17 of 40 canaries unanswered)",
        ),
        (
            {},
            FakeScorer(
                canary=[True] * 36,
                unanswered={"gone": (4, 4), **{f"k{i}": (0, 4) for i in range(9)}},
                scale=100.0,
            ),
            "judge unreliable for model-b (4 of 40 canaries unanswered, mostly unanswered: gone)",
        ),
        ({}, FakeScorer(judge_id=None, scale=100.0), "judge's identity was not read for model-b"),
        ({}, FakeScorer(unjudged=["x-en#03"], scale=100.0), "unit sets differ"),
        ({"n_units": N_UNITS - 2}, None, "unit sets differ"),
    ],
)
def test_refusals(
    conn: sqlite3.Connection, tmp_path: Path, kw_b: dict[str, Any], scorer_b: Any, reason: str
) -> None:
    _scored(conn, "a", tmp_path)
    _scored(conn, "b", tmp_path, scorer=scorer_b, **kw_b)
    out = compare(conn, ["a", "b"], "a", **CMP)
    assert reason in out["refused"]["reason"]
    assert out["suites"] == {}


def test_unscored_and_bad_args(conn: sqlite3.Connection, tmp_path: Path) -> None:
    _scored(conn, "a", tmp_path)
    make_run(conn, "b")
    assert run_summary(conn, "b")["headline"] is None
    out = compare(conn, ["a", "b"], "a", **CMP)
    assert out["refused"]["reason"] == "no current scoring for model-b"
    with pytest.raises(ValueError):
        compare(conn, ["a"], "a")
    with pytest.raises(ValueError):
        compare(conn, ["a", "b"], "c")
    with pytest.raises(KeyError):
        compare(conn, ["a", "zz"], "a")


def test_compare_is_deterministic(conn: sqlite3.Connection, tmp_path: Path) -> None:
    _scored(conn, "a", tmp_path)
    _scored(conn, "b", tmp_path, shift=0.03)
    assert json.dumps(compare(conn, ["a", "b"], "a", **CMP)) == json.dumps(
        compare(conn, ["a", "b"], "a", **CMP)
    )


def test_language_local_regression_gets_its_own_verdict(conn: sqlite3.Connection, tmp_path: Path) -> None:
    """DESIGN §8.4 / review finding 10: a regression confined to one language is visible per language."""
    _scored(conn, "ref", tmp_path)
    make_run(conn, "cand", lang_shift={"ru": -0.4})
    score_run(conn, "cand", "extract", pack(calibration=CAL, tmp=tmp_path), FakeScorer(scale=100.0), **FAST)
    [v] = compare(conn, ["cand", "ref"], "ref", **CMP)["suites"]["extract"]["verdicts"]
    assert v["by_language"]["ru"]["verdict"] == "worse"
    assert v["by_language"]["en"]["verdict"] == "no_difference"
    assert v["by_language"]["zh"]["verdict"] == "no_difference"


def test_refuses_mixed_calibrations(conn: sqlite3.Connection, tmp_path: Path) -> None:
    """Review p6 MAJOR-6: a scoring made under another pack calibration is refused until re-scored."""
    _scored(conn, "a", tmp_path / "a", cal=CAL)
    _scored(conn, "b", tmp_path / "b", cal={"noise_floor": 3.0})
    out = compare(conn, ["a", "b"], "a", **CMP)
    assert "different pack calibrations" in out["refused"]["reason"]


def test_refuses_test_only_corruption_arm(conn: sqlite3.Connection, tmp_path: Path) -> None:
    """Review p6 MINOR-5: a T-CORRUPT calibration arm is never compared like a candidate."""
    _scored(conn, "a", tmp_path)
    _scored(conn, "b", tmp_path)
    conn.execute("UPDATE runs SET deviations=? WHERE id='b'", (json.dumps([{"id": "T-CORRUPT"}]),))
    out = compare(conn, ["a", "b"], "a", **CMP)
    assert "TEST-ONLY calibration arm" in out["refused"]["reason"]


def _dev(id_: str, key: str, kmeval: str) -> dict[str, Any]:
    return {"id": id_, "title": "t", "key": key, "production": None, "kmeval": kmeval, "reason": "r"}


def _set_devs(conn: sqlite3.Connection, run_id: str, devs: list[dict[str, Any]]) -> None:
    conn.execute("UPDATE runs SET deviations=? WHERE id=?", (json.dumps(devs), run_id))


def test_refuses_runs_measured_under_different_settings(conn: sqlite3.Connection, tmp_path: Path) -> None:
    """R-139-11: a 2-pass extract run is never compared with a 3-pass one."""
    _scored(conn, "a", tmp_path)
    _scored(conn, "b", tmp_path)
    _set_devs(conn, "a", [_dev("D2", "extraction.passes_min", "2"), _dev("D2", "extraction.passes_max", "2")])
    _set_devs(conn, "b", [_dev("D2", "extraction.passes_min", "3"), _dev("D2", "extraction.passes_max", "3")])
    out = compare(conn, ["a", "b"], "a", **CMP)
    reason = out["refused"]["reason"]
    assert "extract: runs measured under different settings" in reason
    assert "extraction.passes_max: 2 vs 3" in reason and "extraction.passes_min: 2 vs 3" in reason
    assert "not comparable" in reason
    assert out["suites"] == {}


def test_settings_check_ignores_candidate_and_unrelated_rows(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    """Per-candidate rows (D3 prompts.*, D9 window), RUN-ANYWAY and other suites' keys never refuse."""
    _scored(conn, "a", tmp_path)
    _scored(conn, "b", tmp_path)
    same = [_dev("D2", "extraction.passes_max", "3"), _dev("D1", "extraction.temperature", "0.0")]
    _set_devs(conn, "a", [*same, _dev("D3", "prompts.extractor.by_model.root-a", '"v1"'),
                          _dev("D1", "composer.temperature", "0.0")])  # fmt: skip
    _set_devs(conn, "b", [*same, _dev("D3", "prompts.extractor.by_model.root-b", '"v1"'),
                          _dev("D9", "extraction.context_window_tokens", "32768"),
                          _dev("X", "composer.rerank_keep_top", "38"),
                          {"id": "RUN-ANYWAY", "suite": "extract"}])  # fmt: skip
    out = compare(conn, ["a", "b"], "a", **CMP)
    assert "refused" not in out
    assert "extract" in out["suites"]


def test_settings_check_refuses_a_key_set_on_one_side_only(conn: sqlite3.Connection, tmp_path: Path) -> None:
    _scored(conn, "a", tmp_path)
    _scored(conn, "b", tmp_path)
    _set_devs(conn, "b", [_dev("D2", "extraction.passes_max", "3")])
    out = compare(conn, ["a", "b"], "a", **CMP)
    assert "extraction.passes_max: <unset> vs 3" in out["refused"]["reason"]


def test_per_language_uncalibrated_and_resolution_caveats(conn: sqlite3.Connection, tmp_path: Path) -> None:
    """P6 round 3: by_language_calibrated=false marks per-language verdicts indicative; a no_difference
    overall verdict quotes the known-worse resolution."""
    cal = {**CAL, "by_language_calibrated": False, "detects_at": 6.5}
    _scored(conn, "a", tmp_path / "a", cal=cal)
    _scored(conn, "b", tmp_path / "b", cal=cal)
    [v] = compare(conn, ["b", "a"], "a", **CMP)["suites"]["extract"]["verdicts"]
    assert v["calibrated"] and v["verdict"] == "no_difference"
    assert "Calibration: a planted drop of about 6.5 is detected. Judged 60" in v["sentence"]
    ru = v["by_language"]["ru"]
    assert not ru["calibrated"] and "indicative only (not calibrated). Judged 20" in ru["sentence"]


def test_a_provisional_noise_floor_says_so(conn: sqlite3.Connection, tmp_path: Path) -> None:
    """A floor measured on an earlier pack's runs guards the verdict, and the overall sentence says so."""
    for r in ("a", "b"):
        _scored(conn, r, tmp_path / r, cal={**CAL, "noise_floor_provisional": True})
    [v] = compare(conn, ["b", "a"], "a", **CMP)["suites"]["extract"]["verdicts"]
    assert "The noise floor is provisional: it was measured on an earlier pack's runs." in v["sentence"]
    assert v["noise_floor"] is not None
    assert v["noise_floor_provisional"] is True
    ru = v["by_language"]["ru"]  # CAL is overall-only: no Russian floor, so nothing to call provisional
    assert "provisional" not in ru["sentence"] and "noise_floor_provisional" not in ru


def test_a_carried_per_language_floor_says_provisional(conn: sqlite3.Connection, tmp_path: Path) -> None:
    floors = {"all": 2.0, "en": 3.0, "ru": 4.0, "zh": 5.0}
    for r in ("a", "b"):
        _scored(conn, r, tmp_path / r, cal={**CAL, "noise_floor": floors, "noise_floor_provisional": True})
    [v] = compare(conn, ["b", "a"], "a", **CMP)["suites"]["extract"]["verdicts"]
    assert set(v["by_language"]) == {"en", "ru", "zh"}
    for lang, got in v["by_language"].items():
        assert got["noise_floor"] == floors[lang] and got["noise_floor_provisional"] is True
        assert "The noise floor is provisional" in got["sentence"]


def test_refuses_two_unread_judge_identities(conn: sqlite3.Connection, tmp_path: Path) -> None:
    """None == None is not "the same judge"."""
    for r in ("a", "b"):
        _scored(conn, r, tmp_path, scorer=FakeScorer(judge_id=None, scale=100.0))
    out = compare(conn, ["a", "b"], "a", **CMP)
    assert "judge's identity was not read for model-a, model-b (re-score first)" in out["refused"]["reason"]
    assert out["suites"] == {}


def test_one_unanswered_canary_does_not_refuse(conn: sqlite3.Connection, tmp_path: Path) -> None:
    for r in ("a", "b"):
        sc = FakeScorer(canary=[True] * 39, unanswered={"x": (1, 20), "y": (0, 20)}, scale=100.0)
        _scored(conn, r, tmp_path, scorer=sc)
    assert "refused" not in compare(conn, ["a", "b"], "a", **CMP)


def test_the_same_units_unjudged_in_both_runs_are_said(conn: sqlite3.Connection, tmp_path: Path) -> None:
    gone = ["x-ru#01", "x-ru#02"]
    for r in ("a", "b"):
        _scored(conn, r, tmp_path, scorer=FakeScorer(unjudged=gone, scale=100.0))
    [v] = compare(conn, ["b", "a"], "a", **CMP)["suites"]["extract"]["verdicts"]
    assert (v["judged"], v["units"]) == (58, 60)
    assert v["sentence"].endswith(
        "Judged 58 of 60 units: the same 2 units have no judgement in both runs,"
        " so this says nothing about them."
    )
    assert "Judged 18 of 20 units: the same 2" in v["by_language"]["ru"]["sentence"]
    assert v["by_language"]["en"]["sentence"].endswith("Judged 20 of 20 units.")
