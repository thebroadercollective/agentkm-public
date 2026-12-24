"""L4g: the secondary production calls run inside the generate worker (daemon -> worker -> run_item ->
run_secondary) against the stub: the right calls are made per item, classified, captured, and a failing
secondary call never fails the item."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from kmeval.testing import Fault, FaultKind, FaultPlan, Step
from tests.generate_l4g_helpers import run_stub


@pytest.fixture(scope="module")
def run(tmp_path_factory: pytest.TempPathFactory):
    return run_stub(tmp_path_factory.mktemp("l4g-sec"))


def test_secondary_calls_follow_the_item_task_lists(run) -> None:
    pack, outs, calls = run
    steps = Counter((c["item_id"], c["step"]) for c in calls)
    for it in pack.items:
        sec = outs[it.item_id].get("secondary")
        if not it.secondary:
            assert sec is None
            continue
        assert set(sec) == set(it.secondary)
        assert steps[(it.item_id, "keywords")] == (1 if {"keywords", "translate"} & set(it.secondary) else 0)
        assert steps[(it.item_id, "translate")] == (1 if "translate" in it.secondary else 0)
        assert steps[(it.item_id, "router")] == (1 if "router" in it.secondary else 0)
        assert steps[(it.item_id, "map")] == (1 if "map" in it.secondary else 0)
    assert "unknown" not in {c["step"] for c in calls}


def test_secondary_calls_are_production_shaped(run) -> None:
    _pack, outs, calls = run
    for c in calls:
        if c["step"] not in ("keywords", "translate", "router", "map"):
            continue
        body = json.loads(c["request"])
        assert body["chat_template_kwargs"] == {"enable_thinking": False}  # thinking off, as production
        assert body["temperature"] == 0.0
        assert c["alias"] == "km-generate"
    kw = outs["p-en"]["secondary"]["keywords"]
    assert kw["failure"] is None and 1 <= len(kw["keywords"]) <= 3
    assert kw["prompt"]["id"] == "keywords-v2"
    tr = outs["p-en"]["secondary"]["translate"]
    assert tr["ran"] and tr["prompt"]["id"].startswith("keywords-translate")
    # an English question is translated into every other keyword language of the km.toml under test
    from km.common.config import load_config

    langs = load_config(env_file=Path("/nonexistent")).toml["retrieval"]["redesign"]["keyword_languages"]
    assert {"ru", "zh", "es"} <= set(langs) and set(tr["targets"]) == set(langs) - {"en"}
    assert outs["s-en"]["secondary"]["router"]["verdict"] == "synthesis"
    assert outs["p-en"]["secondary"]["router"]["verdict"] == "point"
    mp = outs["s-en"]["secondary"]["map"]
    assert mp["failure"] is None and mp["notes_kept"] == 2 and mp["prompt"]["id"] == "map-v1"


def test_a_failing_secondary_call_never_fails_the_item(tmp_path) -> None:
    plan = FaultPlan(faults=[Fault(kind=FaultKind.HTTP_500, step=Step.ROUTER)])
    pack, outs, _calls = run_stub(tmp_path, faults=plan)
    assert set(outs) == {it.item_id for it in pack.items}  # every item still done
    for it in pack.items:
        if "router" in it.secondary:
            rec = outs[it.item_id]["secondary"]["router"]
            assert rec["verdict"] is None and rec["failure"]
