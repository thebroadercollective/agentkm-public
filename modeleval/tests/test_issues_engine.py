"""kmeval.issues: registry coverage, the suite-agnostic detectors, counting and thresholds."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest

from kmeval.issues import (
    DetectorContext,
    Hit,
    detector,
    disqualifiers,
    registered,
    run_detectors,
    thresholds_from,
    unimplemented,
)
from kmeval.issues import engine as eng
from kmeval.packs import Manifest
from kmeval.registry import SUITES
from kmeval.scoring import UnitResult

COMMON_IMPLEMENTED = {"X-THINK", "G-BUDGET", "S-FEATURE", "X-LANGGAP"}


def _override(issue: str, fn: Any) -> None:
    """Install a test detector OVER the registered one (every detector registers at import, so the public
    ``@detector`` refuses); always used with the ``restore_registry`` fixture."""
    eng._REGISTRY[issue] = eng.DetectorDef(issue, fn, True, eng.suites_for_issue(issue))


def _units(per_lang: int = 4) -> list[UnitResult]:
    out = []
    for lang in ("en", "ru", "zh"):
        for k in range(per_lang):
            out.append(
                UnitResult(unit_id=f"{lang}-u{k}", item_id=f"{lang}-item{k // 2}", language=lang, score=0.5)
            )
    return out


def _manifest(suite: str, calibration: dict[str, Any] | None = None) -> Manifest:
    return Manifest(
        pack_id=f"p-{suite}",
        suite=suite,  # type: ignore[arg-type]
        version=1,
        km_sha="x",
        items_sha256="0" * 64,
        budget_output_tokens=1,
        calibration=calibration or {},
    )


def _call(item: str, step: str, content: str = "{}", rt: int | None = 0, **kw: Any) -> dict[str, Any]:
    msg: dict[str, Any] = {"content": content}
    msg.update(kw.pop("msg", {}))
    return {
        "item_id": item,
        "step": step,
        "reasoning_tokens": rt,
        "finish_reason": kw.pop("finish", "stop"),
        "superseded": kw.pop("superseded", 0),
        "response": json.dumps({"choices": [{"message": msg}]}),
    }


@pytest.fixture()
def restore_registry() -> Iterator[None]:
    saved = dict(eng._REGISTRY)
    yield
    eng._REGISTRY.clear()
    eng._REGISTRY.update(saved)


def test_every_registry_issue_has_a_detector() -> None:
    """Importing kmeval.issues registers EVERY detector (common + the three suite modules): no order
    dependence on which scorer was built first, no stub left."""
    reg = registered()
    all_ids = {i.id for s in SUITES.values() for i in s.issues}
    assert set(reg) == all_ids
    impl = {k for k, d in reg.items() if d.implemented}
    assert impl == all_ids and impl >= COMMON_IMPLEMENTED
    assert unimplemented() == []
    # on a context with no calls and plain units, nothing fires
    for s in SUITES:
        ctx = DetectorContext(suite=s, units=_units())
        for r in run_detectors(ctx):
            assert r.count == 0 and not r.fired


def test_x_think() -> None:
    calls = [
        _call("en-item0", "extract", rt=12),  # reasoning tokens with the key absent
        _call("ru-item0", "support-judge", content="<think>hm</think>[]"),
        _call("zh-item0", "adj-merge", msg={"reasoning_content": "thinking..."}),
        _call("en-item1", "compose-point", rt=500),  # composer: thinking expected
        _call("en-item1", "keywords", rt=0),
        _call("en-item0", "router", rt=9, superseded=1),  # superseded: ignored
        {"item_id": "ru-item1", "step": "translate", "reasoning_tokens": None,
         "response": json.dumps({"choices": [{"message": {"content": "x"}}],
                                 "usage": {"completion_tokens_details": {"reasoning_tokens": 3}}})},
    ]  # fmt: skip
    ctx = DetectorContext(suite="extract", units=_units(), calls=calls)
    r = next(x for x in run_detectors(ctx) if x.issue_id == "X-THINK")
    assert r.count == 4
    assert r.rates == {"en": 0.25, "ru": 0.5, "zh": 0.25, "all": 4 / 12}
    assert r.examples == ["en-u0", "ru-u0", "ru-u2", "zh-u0"]
    assert r.severity == "major" and r.fired and not r.disqualifying


def test_x_think_counts_items_not_calls() -> None:
    """Review finding 14: a rate is per scored unit, so one hit per ITEM (never > 1.0)."""
    calls = [_call("en-item0", "extract", rt=5) for _ in range(9)]
    ctx = DetectorContext(suite="extract", units=_units(1), calls=calls)
    r = next(x for x in run_detectors(ctx) if x.issue_id == "X-THINK")
    assert r.count == 1 and r.rates["en"] == 1.0 and r.rates["all"] <= 1.0


def test_canary_units_are_not_in_rate_denominators(restore_registry: None) -> None:
    _override("A-WREJ", lambda ctx: [Hit(unit_id="en-u0")])
    units = _units(2) + [
        UnitResult(unit_id=f"canary-{k}", item_id="c", language="en", metrics={"canary": True})
        for k in range(6)
    ]
    r = next(
        x for x in run_detectors(DetectorContext(suite="adjudication", units=units)) if x.issue_id == "A-WREJ"
    )
    assert r.rates["en"] == 0.5 and r.rates["all"] == 1 / 6


def test_g_budget() -> None:
    calls = [
        _call("en-item0", "compose-synthesis", finish="length"),
        _call("ru-item0", "regen", content="  ", rt=2048),
        _call("zh-item0", "compose-point", content="ok", rt=2048),
        _call("zh-item0", "keywords", finish="length"),
    ]
    ctx = DetectorContext(suite="generate", units=_units(), calls=calls)
    r = next(x for x in run_detectors(ctx) if x.issue_id == "G-BUDGET")
    assert r.count == 2 and r.examples == ["en-u0", "ru-u0"]


def test_s_feature_from_preflight() -> None:
    pf = {
        "checks": [
            {"id": "json_schema", "status": "fail", "blocks": ["extract"]},
            {"id": "rep", "status": "fail", "blocks": ["generate"]},
            {"id": "x", "status": "warn", "blocks": []},
            {"id": "y", "status": "fail", "blocks": []},
        ]
    }
    ctx = DetectorContext(suite="extract", units=_units(), preflight=pf)
    r = next(x for x in run_detectors(ctx) if x.issue_id == "S-FEATURE")
    assert r.count == 2 and r.examples == []
    assert r.rates["en"] == 0.0 and r.rates["all"] == 2 / 12


def test_x_langgap() -> None:
    ctx = DetectorContext(
        suite="generate", units=_units(), headlines={"en": 0.8, "ru": 0.5, "zh": 0.3, "all": 0.5}
    )
    r = next(x for x in run_detectors(ctx) if x.issue_id == "X-LANGGAP")
    assert r.count == 1 and r.rates["zh"] == 0.25 and r.rates["ru"] == 0.0
    # negative / zero best: no ratio rule; one language: nothing to compare
    for h in ({"en": -0.2, "ru": -0.9}, {"en": 0.9}):
        ctx = DetectorContext(suite="adjudication", units=_units(), headlines=h)
        assert next(x for x in run_detectors(ctx) if x.issue_id == "X-LANGGAP").count == 0


def test_thresholds_severity_and_disqualifiers(restore_registry: None) -> None:
    def fm(ctx: DetectorContext) -> list[Hit]:
        return [Hit(unit_id=u.unit_id) for u in ctx.units[:2]]

    def wrej(ctx: DetectorContext) -> list[Hit]:
        return [Hit(unit_id=u.unit_id, n=2) for u in ctx.units]

    _override("A-FM", fm)
    _override("A-WREJ", wrej)

    units = _units()
    ctx = DetectorContext(suite="adjudication", units=units, manifest=_manifest("adjudication"))
    res = {r.issue_id: r for r in run_detectors(ctx)}
    # one false merge where a name contains the other is shown for a look, and disqualifies nothing by itself
    assert res["A-FM"].fired and not res["A-FM"].disqualifying and res["A-FM"].implemented
    assert res["A-WREJ"].count == 24 and not res["A-WREJ"].disqualifying
    assert disqualifiers(list(res.values())) == {}
    cal = {"issue_thresholds": {"A-FM": 2, "A-WREJ": {"rate": 1.5, "severity": "critical"}}}
    ctx = DetectorContext(suite="adjudication", units=units, manifest=_manifest("adjudication", cal))
    res = {r.issue_id: r for r in run_detectors(ctx)}
    assert not res["A-FM"].fired and res["A-FM"].count == 2  # count 2 is not > 2
    assert res["A-WREJ"].severity == "critical" and res["A-WREJ"].fired  # rate 2.0 > 1.5
    assert disqualifiers(list(res.values())) == {"A-WREJ": 24}


def test_examples_capped_sorted_distinct(restore_registry: None) -> None:
    def xj(ctx: DetectorContext) -> list[Hit]:
        return [Hit(unit_id=u.unit_id) for u in reversed(ctx.units)] * 2

    _override("X-TRUNC", xj)  # major: examples capped
    _override("X-JSON", xj)  # critical: every unit kept (review p6r2 MINOR-R2-1)

    units = [UnitResult(unit_id=f"u{k:02d}", item_id="i", language="en") for k in range(30)]
    res = {x.issue_id: x for x in run_detectors(DetectorContext(suite="extract", units=units))}
    r = res["X-TRUNC"]
    assert r.examples == [f"u{k:02d}" for k in range(20)]
    assert r.count == 60 and r.rates["en"] == 2.0 and r.rates["ru"] == 0.0
    assert res["X-JSON"].examples == [f"u{k:02d}" for k in range(30)]


def test_registration_rules(restore_registry: None) -> None:
    with pytest.raises(ValueError, match="not a registry issue"):
        detector("NOPE")
    with pytest.raises(ValueError, match="already has an implemented"):
        detector("X-THINK")(lambda ctx: [])
    with pytest.raises(ValueError, match="already has an implemented"):
        detector("G-FAB")(lambda ctx: [])
    # a stub may be replaced by a later registration
    eng._REGISTRY["G-FAB"] = eng.DetectorDef("G-FAB", lambda ctx: [], False, ("generate",))
    assert "G-FAB" in unimplemented()

    @detector("G-FAB")
    def gfab(ctx: DetectorContext) -> list[Hit]:
        return []

    assert "G-FAB" not in unimplemented()
    assert registered()["G-FAB"].suites == ("generate",)
    assert registered()["X-THINK"].suites == ("extract", "generate", "adjudication")


def test_bad_thresholds() -> None:
    for bad in ({"A-FM": True}, {"A-FM": "x"}, {"A-FM": {"limit": 1}}, {"A-FM": {"severity": "huge"}}):
        with pytest.raises(ValueError):
            thresholds_from(_manifest("adjudication", {"issue_thresholds": bad}))
    with pytest.raises(ValueError):
        thresholds_from(_manifest("adjudication", {"issue_thresholds": [1]}))
    assert thresholds_from(None) == {}
