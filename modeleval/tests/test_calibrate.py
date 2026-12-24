"""kmeval.calibrate: replicate noise floor / MDD, judge repeatability, known-bad arm (C3 / C4)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from kmeval import db
from kmeval.calibrate import arm, judge_repeat, replicates


def _seed(conn, run: str, sid: str, scores: dict[str, float], judge=None, suite="generate") -> None:
    conn.execute(
        "INSERT INTO runs (id, created_at, status, model_name, quantization, endpoint_url, candidate_model,"
        " suites, pack_ids, km_sha) VALUES (?,0,'complete','m','q','u','c','[]','{}','s')",
        (run,),
    )
    conn.execute(
        "INSERT INTO scorings (id, run_id, scorer_version, created_at, current) VALUES (?,?,'v',0,1)",
        (sid, run),
    )
    for u, v in scores.items():
        lang = ("en", "ru", "zh")[int(u[1:]) % 3]
        conn.execute(
            "INSERT INTO item_results (scoring_id, suite, item_id, unit_id, language, metrics, judge, score)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (sid, suite, u, u, lang, "{}", json.dumps((judge or {}).get(u)) if judge else None, v),
        )


def _units(base: np.ndarray) -> dict[str, float]:
    return {f"u{i}": float(x) for i, x in enumerate(base)}


def test_replicates_and_known_bad_arm(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "k.sqlite")
    rng = np.random.default_rng(0)
    base = rng.uniform(60, 100, size=90)
    _seed(conn, "A", "sa", _units(base + rng.normal(0, 2, 90)))
    _seed(conn, "B", "sb", _units(base + rng.normal(0, 2, 90)))
    _seed(conn, "T", "st", _units(base - 30 + rng.normal(0, 2, 90)))
    rep = replicates(conn, "A", "B", "generate")
    allv = rep["by_language"]["all"]
    assert allv["n_units"] == 90 and allv["verdict_a_vs_b"] == "no_difference"
    assert 0 < allv["noise_floor"] < 2 and allv["mdd"] > 0
    assert set(rep["by_language"]) == {"en", "ru", "zh", "all"}
    res = arm(conn, "T", "A", "B", "generate", rep)
    a = res["by_language"]["all"]
    assert a["test_vs_a"]["verdict"] == "worse" and a["b_vs_test"]["verdict"] == "better"
    assert a["rerun_same_verdict"] and a["p_same_known_worse"] == 1.0 and a["p_same_known_better"] == 1.0


def test_judge_repeat_ignores_free_text(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "k.sqlite")
    j1 = {"u0": {"facts": [{"id": "F1", "found": True, "reason": "x"}]}, "u1": {"facts": [{"found": True}]}}
    j2 = {"u0": {"facts": [{"id": "F1", "found": True, "reason": "y"}]}, "u1": {"facts": [{"found": False}]}}
    _seed(conn, "A", "s1", {"u0": 1.0, "u1": 1.0}, j1)
    conn.execute(
        "INSERT INTO scorings (id, run_id, scorer_version, created_at, current) VALUES ('s2','A','v',0,0)"
    )
    for u, v in (("u0", 1.0), ("u1", 0.0)):
        conn.execute(
            "INSERT INTO item_results (scoring_id, suite, item_id, unit_id, language, metrics, judge, score)"
            " VALUES ('s2','generate',?,?,'en','{}',?,?)",
            (u, u, json.dumps(j2[u]), v),
        )
    r = judge_repeat(conn, "s1", "s2", "generate")
    assert r["by_language"]["all"]["label_agreement"] == 0.5
    assert r["by_language"]["all"]["same_unit_score_share"] == 0.5
    assert r["disagreeing_units_sample"] == ["u1"]


def test_perturb_is_rendering_only() -> None:
    from kmeval.calibrate import perturb

    o = {"a": 1, "markdown": "x [1]\n\ny", "nested": [{"p": "q", "r": "s"}]}
    p = perturb(o)
    assert list(p) == ["nested", "markdown", "a"] and list(p["nested"][0]) == ["r", "p"]
    assert p["markdown"] != o["markdown"]
    assert [ln.strip() for ln in p["markdown"].split("\n") if ln.strip()] == ["x [1]", "y"]
    assert {k: v for k, v in p.items() if k != "markdown"} == {k: v for k, v in o.items() if k != "markdown"}


def test_calibration_block_scales_language_floors() -> None:
    from kmeval.calibrate import calibration_block

    rep = {
        "by_language": {
            "all": {"n_units": 90, "noise_floor": 4.0, "mdd": 3.0},
            "en": {"n_units": 30, "noise_floor": 8.0, "mdd": 7.0},
            "zh": {"n_units": 30, "noise_floor": 0.3, "mdd": 0.2},
        }
    }
    b = calibration_block(rep, [({"G-FAB": 14, "G-ABSTFAB": 0}, 90), ({"G-FAB": 13}, 90)], 90, "test")
    assert b["noise_floor"]["en"] == 8.0
    assert abs(b["noise_floor"]["zh"] - 4.0 * 3**0.5) < 1e-3
    assert b["noise_floor"]["all"] == 4.0
    assert "mdd" not in b  # MAJOR-5: never a replicate MDD
    # MAJOR-2: the 97.5% predictive quantile of Binomial(90, 27/180) — an equal candidate fires <= 2.5%
    assert b["issue_thresholds"] == {"G-FAB": {"count": 20}}  # fires at >= 21 of 90


def test_binom_quantile_and_firing() -> None:
    from kmeval.calibrate import _fired, binom_quantile

    assert binom_quantile(90, 0.15) == 20
    assert binom_quantile(10, 0.0) == 0
    assert _fired(22, 90, {"count": 21}) and not _fired(21, 90, {"count": 21})
    assert _fired(1, 90, None) and not _fired(0, 90, None)
    assert not _fired(5, 10, {"count": 0, "rate": 0.6})


def test_arm_whole_rule_counts_disqualifiers(tmp_path: Path) -> None:
    """Review p6 MAJOR-1: with thresholds, the arm applies the whole rule (disqualification included)."""
    conn = db.connect(tmp_path / "k.sqlite")
    rng = np.random.default_rng(1)
    base = rng.uniform(60, 100, size=60)
    _seed(conn, "A", "sa", _units(base))
    _seed(conn, "B", "sb", _units(base))
    _seed(conn, "T", "st", _units(base - 1.0))
    hit = [f"u{i}" for i in range(0, 60, 3)]  # 20 of 60 units fabricate
    conn.execute(
        "INSERT INTO issues (scoring_id, suite, issue_id, severity, count, rates, examples)"
        " VALUES ('st','generate','G-FAB','critical',?,'{}',?)",
        (len(hit), json.dumps(hit)),
    )
    rep = replicates(conn, "A", "B", "generate")
    headline = arm(conn, "T", "A", "B", "generate", rep)["by_language"]["all"]
    whole = arm(conn, "T", "A", "B", "generate", rep, {"G-FAB": {"count": 5}})["by_language"]["all"]
    assert headline["disqualified"]["test"] == []
    assert whole["disqualified"]["test"] == ["G-FAB"]
    assert whole["test_vs_a"]["verdict"] == "disqualified"
    assert whole["p_detected_known_worse"] == 1.0 and whole["p_same_known_worse"] == 1.0


def test_thresholds_at_rederives_for_a_subset() -> None:
    from kmeval.calibrate import binom_quantile, thresholds_at

    block = {
        "issue_thresholds": {"G-FAB": {"count": 20}},
        "threshold_basis": {"G-FAB": {"hits": 27, "n": 180}},
    }
    assert thresholds_at(block, 90) == {"G-FAB": {"count": 20}}
    assert thresholds_at(block, 30) == {"G-FAB": {"count": binom_quantile(30, 0.15)}}
    assert thresholds_at({"issue_thresholds": {"X": {"count": 0}}}, 30) == {"X": {"count": 0}}
