"""L4g: the secondary reliability tasks — deterministic scoring rules (keywords, translation, router, map)."""

from __future__ import annotations

from typing import Any

from kmeval.scoring import generate as G
from kmeval.scoring.core import UnitResult
from tests.generate_l4g_helpers import items

IT = {i.item_id: i for i in items()}


def _kw(words: list[str], truncated_from: int | None = None, failure: str | None = None) -> dict[str, Any]:
    return {"keywords": {"keywords": words, "truncated_from": truncated_from, "failure": failure}}


def test_keywords_valid_verbatim_and_at_most_three() -> None:
    p = IT["p-en"]  # "What is the rated flow of pump P-101?"
    assert G.secondary_metrics(p, _kw(["rated flow", "P-101"]))["keywords_ok"] is True
    assert G.secondary_metrics(p, _kw(["rated flow rate"]))["keywords_ok"] is False  # not verbatim
    assert G.secondary_metrics(p, _kw(["Rated flow"]))["keywords_ok"] is False  # same spelling required
    assert G.secondary_metrics(p, _kw(["rated", "flow", "pump"], truncated_from=4))["keywords_ok"] is False
    assert G.secondary_metrics(p, _kw([]))["keywords_ok"] is False
    m = G.secondary_metrics(p, _kw([], failure="Unparseable"))
    assert m["keywords_ok"] is False and m["smalljson_failures"] == 1
    m = G.secondary_metrics(p, _kw([], failure="ReadTimeout"))
    assert (
        m["keywords_ok"] is False and m["smalljson_failures"] == 0
    )  # a transport failure is not a format one
    assert G.secondary_metrics(p, {"keywords": {"failure": "setup:ConfigError"}})["keywords_ok"] is None
    assert G.secondary_metrics(p, {})["keywords_ok"] is None


def _tr(
    trans: dict[str, dict[str, str]] | None, *, failure: str | None = None, ran: bool = True
) -> dict[str, Any]:
    return {
        "translate": {
            "ran": ran,
            "keywords": ["rated flow", "P-101"],
            "targets": ["ru", "zh", "es"],
            "translations": trans,
            "failure": failure,
        }
    }


def test_translation_all_targets_and_target_script() -> None:
    p = IT["p-en"]
    good = {
        "0": {"ru": "номинальная подача", "zh": "额定流量", "es": "caudal nominal"},
        "1": {"ru": "P-101", "zh": "P-101", "es": "P-101"},  # identifiers stay Latin: allowed
    }
    assert G.secondary_metrics(p, _tr(good))["translate_ok"] is True
    missing = {**good, "1": {"ru": "P-101", "zh": "P-101"}}
    assert G.secondary_metrics(p, _tr(missing))["translate_ok"] is False
    wrong_script = {**good, "0": {"ru": "номинальная подача", "zh": "номинальная подача", "es": "caudal"}}
    assert G.secondary_metrics(p, _tr(wrong_script))["translate_ok"] is False
    untranslated_ru = {**good, "0": {"ru": "rated flow", "zh": "额定流量", "es": "caudal"}}
    assert G.secondary_metrics(p, _tr(untranslated_ru))["translate_ok"] is True  # Latin passthrough tolerated
    digits_only = {**good, "0": {"ru": "120", "zh": "额定流量", "es": "caudal"}}
    assert G.secondary_metrics(p, _tr(digits_only))["translate_ok"] is False  # no letters at all
    m = G.secondary_metrics(p, _tr(None, failure="Unparseable"))
    assert m["translate_ok"] is False and m["smalljson_failures"] == 1
    assert G.secondary_metrics(p, _tr(good, ran=False))["translate_ok"] is None


def _units(rows: list[tuple[str, str | None]]) -> list[UnitResult]:
    out = []
    for i, (fam, verdict) in enumerate(rows):
        it = IT["p-en"] if fam == "point" else IT["s-en"]
        m = G.secondary_metrics(
            it, {"router": {"verdict": verdict, "failure": None if verdict else "LLMEmptyAnswer"}}
        )
        out.append(UnitResult(unit_id=f"u{i}", item_id=f"u{i}", language="en", metrics=m))
    return out


def test_router_balanced_recall_and_failures() -> None:
    us = _units([("point", "point"), ("point", "synthesis"), ("synthesis", "synthesis"), ("synthesis", None)])
    agg = G.aggregate_units(us)
    assert agg["router_ok"]["en"] == 0.5  # mean of point recall 1/2 and synthesis recall 1/2
    assert [u.metrics["router_failed"] for u in us] == [False, False, False, True]
    # only point / synthesis items are router-scored
    assert G.secondary_metrics(IT["u-en"], {"router": {"verdict": "point"}})["router_ok"] is None
    assert G.aggregate_units(_units([("synthesis", "synthesis")]))["router_ok"]["all"] == 1.0


def _map(reply: str | None, n: int = 2, failure: str | None = None) -> dict[str, Any]:
    return {"map": {"reply": reply, "n_passages": n, "failure": failure}}


def test_map_format_citations_in_range_and_none() -> None:
    s = IT["s-en"]
    assert (
        G.secondary_metrics(s, _map("- Pump flow is 120 m3/h [1]\n- Valve opens at 16 bar [2][1]"))["map_ok"]
        is True
    )
    assert G.secondary_metrics(s, _map("NONE"))["map_ok"] is True
    assert G.secondary_metrics(s, _map("none."))["map_ok"] is True
    m = G.secondary_metrics(s, _map("- Pump flow is 120 m3/h [3]"))
    assert m["map_ok"] is False and m["smalljson_failures"] == 0  # well-formed, cite out of range
    m = G.secondary_metrics(s, _map("Pump flow is 120 m3/h [1]"))
    assert m["map_ok"] is False and m["smalljson_failures"] == 1  # not a `- note [n]` line
    assert G.secondary_metrics(s, _map("- a note without a marker"))["map_ok"] is False
    assert G.secondary_metrics(s, _map(""))["map_ok"] is False
    assert G.secondary_metrics(s, _map(None, failure="LLMTruncated"))["map_ok"] is False
    assert G.secondary_metrics(s, {"map": {"reply": None, "failure": "setup:ConfigError"}})["map_ok"] is None


def test_secondary_metrics_are_registry_ids() -> None:
    from kmeval.registry import SUITES

    reg = {m.id for m in SUITES["generate"].metrics}
    assert set(G.SECONDARY_METRICS) <= reg
