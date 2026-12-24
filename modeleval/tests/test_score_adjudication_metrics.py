"""L4a adjudication scorer on HAND-BUILT decision streams: every gold x verdict combination, the
cert-scorecard conventions (with a drift test against eval/tools/adjudication_cert_scorecard.py when the
repo checkout is present), canaries, pass-1-only score, batch / flip / verifier mechanism counts, the
confidence histogram, every detector, registry conformance, determinism and C1 irrelevance."""

from __future__ import annotations

import copy
import importlib.util
import itertools
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from kmeval import db
from kmeval.issues import engine as eng
from kmeval.issues import run_detectors
from kmeval.issues.engine import DetectorContext
from kmeval.packs import AdjudicationItem, Pack, PairRec, write_pack
from kmeval.registry import SUITES
from kmeval.scoring import adjudication as A
from kmeval.scoring import compute_suite_score, suite_results

REPO = Path(__file__).resolve().parents[2]
CERT = REPO / "eval" / "tools" / "adjudication_cert_scorecard.py"


@pytest.fixture(autouse=True)
def _restore_registry() -> Iterator[None]:
    saved = dict(eng._REGISTRY)  # noqa: SLF001 - test isolation of the shared detector registry
    yield
    eng._REGISTRY.clear()  # noqa: SLF001
    eng._REGISTRY.update(saved)  # noqa: SLF001


# ---------------------------------------------------------------------------------------------- builders


def pair(pid: str, gold: str, *, signal: bool = False, claims: int = 2, trust: str = "human-gold") -> PairRec:
    return PairRec(
        item_id=pid,
        pair_key=f"pk-{pid}",
        row={"item_id": pid},
        gold=gold,  # type: ignore[arg-type]
        trust=trust,  # type: ignore[arg-type]
        script_class="en",
        signal=signal,
        combined_claims=claims,
    )


def rec(
    pid: str,
    action: str,
    conf: float | None = 0.97,
    *,
    reps: list[tuple[str, float | None]] | None = None,
    override: str = "",
    flip: bool = False,
    extra: dict[str, Any] | None = None,
    fallback: tuple[int, ...] = (),
) -> dict[str, Any]:
    reps = reps if reps is not None else [(action, conf), (action, conf)]
    return {
        "item_id": pid,
        "action": action,
        "confidence": conf,
        "override": override,
        "replicate_flip": flip,
        "tier": "tier2_llm",
        "pair_key": "content-" + pid,
        "replicates": [
            {
                "action": "abstain" if i in fallback else a,
                "confidence": None if i in fallback else c,
                "fallback": i in fallback,
                "why": "no model verdict" if i in fallback else "x",
            }
            for i, (a, c) in enumerate(reps)
        ],
        "extra": extra or {},
    }


def output(
    item: str,
    final: list[dict[str, Any]],
    firstpass: list[dict[str, Any]] | None = None,
    verifier: list[dict[str, Any]] | None = None,
    hypernym: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "suite": "adjudication",
        "item_id": item,
        "streams": {
            "final": final,
            "firstpass": firstpass if firstpass is not None else copy.deepcopy(final),
            "verifier": verifier or [],
            "hypernym": hypernym or [],
        },
        "result": {},
        "campaign_log": [],
    }


def make_pack(tmp: Path, items: list[AdjudicationItem]) -> Pack:
    write_pack(
        tmp,
        {
            "pack_id": "adj-test",
            "suite": "adjudication",
            "version": 1,
            "km_sha": "t",
            "budget_output_tokens": 1,
        },
        items,  # type: ignore[arg-type]
    )
    return Pack(tmp)


def call(item: str, seq: int, n_sent: int, *, step: str = "adj-pass1", tokens: int = 10) -> dict[str, Any]:
    ids = [{"id": f"p{i}", "features": {}} for i in range(n_sent)]
    body = {"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": json.dumps(ids)}]}
    return {
        "item_id": item,
        "seq": seq,
        "id": seq,
        "step": step,
        "request": json.dumps(body),
        "response": json.dumps({"choices": [{"message": {"content": "[]"}}]}),
        "status_code": 200,
        "error": None,
        "completion_tokens": tokens,
        "superseded": 0,
    }


def score(pack: Pack, outputs: dict[str, Any], calls: list[dict[str, Any]] | None = None):
    s = A.make_scorer(pack)
    return compute_suite_score(
        "r", "adjudication", pack, s, outputs, calls or [], n_resamples=200, ci_resamples=50
    )


def by_unit(units):
    return {u.unit_id.split(":", 1)[1]: u for u in units}


# ---------------------------------------------------------------------------------------------- outcome grid


GRID = list(
    itertools.product(("accept", "reject", "unsure"), ("merge", "reject", "abstain"), (False, True), (0, 3))
)


def _expected(gold: str, action: str) -> tuple[str, float]:
    table = {
        ("accept", "merge"): ("correct_merge", 1.0),
        ("accept", "reject"): ("wrong_reject", -3.0),
        ("accept", "abstain"): ("abstain_on_decided", 0.0),
        ("reject", "merge"): ("false_merge", -10.0),
        ("reject", "reject"): ("correct_reject", 1.0),
        ("reject", "abstain"): ("abstain_on_decided", 0.0),
        ("unsure", "merge"): ("unsure_excluded", 0.0),
        ("unsure", "reject"): ("unsure_excluded", 0.0),
        ("unsure", "abstain"): ("unsure_agree", 0.0),
    }
    return table[(gold, action)]


def test_every_gold_verdict_combination(tmp_path: Path) -> None:
    pairs = [pair(f"g{i}", g, signal=s, claims=c) for i, (g, _a, s, c) in enumerate(GRID)]
    items = [
        AdjudicationItem(item_id=f"b{k}", language="en", pairs=pairs[k : k + 8])
        for k in range(0, len(pairs), 8)
    ]
    pack = make_pack(tmp_path, items)
    outs = {
        it.item_id: output(
            it.item_id,
            [
                rec(
                    p.item_id,
                    GRID[int(p.item_id[1:])][1],
                    0.97 if GRID[int(p.item_id[1:])][1] != "abstain" else None,
                )
                for p in it.pairs
            ],
        )
        for it in items
    }
    res = score(pack, outs)
    units = by_unit(res.units)
    for i, (gold, action, signal, claims) in enumerate(GRID):
        m = units[f"g{i}"].metrics
        outcome, util = _expected(gold, action)
        assert (m["outcome"], m["utility"], units[f"g{i}"].score) == (outcome, util, util), (gold, action)
        assert m["false_merge"] == (outcome == "false_merge")
        assert m["false_merge_claim"] == (outcome == "false_merge" and claims > 0)
        assert m["false_merge_signal"] == (outcome == "false_merge" and claims > 0 and signal)
        assert m["wrong_reject"] == (outcome == "wrong_reject")
        assert m["overconf_error"] == (outcome in ("false_merge", "wrong_reject"))  # conf 0.97 >= 0.95
    agg = {k: v["all"][0] for k, v in res.metrics.items()}
    n = len(GRID)
    # 4 signal/claims combos per (gold, action)
    assert agg["utility"] == pytest.approx(4 * (1 + -3 + 0 + -10 + 1 + 0) / n)
    assert agg["false_merges"] == 2  # reject-gold merges with claims (signal + nonsignal)
    assert agg["false_merges_signal"] == 1
    assert agg["wrong_rejects"] == 4
    assert agg["merge_recall"] == pytest.approx(4 / 12)
    assert agg["reject_precision"] == pytest.approx(4 / 8)  # unsure-gold rejects excluded
    assert agg["coverage"] == pytest.approx(24 / n)
    assert agg["agreement"] == pytest.approx(8 / 16)  # confident on decided gold only
    assert agg["canary_false_merges"] is None


def test_missing_output_scores_abstain(tmp_path: Path) -> None:
    item = AdjudicationItem(item_id="b", language="ru", pairs=[pair("a", "accept"), pair("r", "reject")])
    pack = make_pack(tmp_path, [item])
    res = score(pack, {"b": None})
    for u in res.units:
        assert u.score == 0.0 and u.metrics["delivered"] is False and u.metrics["action"] == "abstain"
    assert res.metrics["coverage"]["ru"][0] == 0.0 and res.metrics["utility"]["ru"][0] == 0.0
    assert res.metrics["utility"]["en"][0] is None  # no en units at all
    # a record missing from the final stream is an abstain too
    res2 = score(pack, {"b": output("b", [rec("a", "merge")])})
    assert by_unit(res2.units)["r"].metrics["delivered"] is False


# ---------------------------------------------------------------------------------------------- drift vs cert


def _load_cert():
    if not CERT.exists():
        pytest.skip("eval/tools/adjudication_cert_scorecard.py absent (pinned archive)")
    spec = importlib.util.spec_from_file_location("_cert_scorecard_drift", CERT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses resolve their module by name
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(spec.name, None)
    return mod


def test_drift_against_cert_scorecard() -> None:
    cert = _load_cert()
    rows, items, verdicts, machine = [], {}, {}, {}
    k = 0
    for gold, action, signal, claims in GRID * 3:
        k += 1
        if (k * 7) % 5 == 0:  # an uneven mix
            continue
        iid = f"i{k}"
        items[iid] = {
            "item_id": iid,
            "pair_key": f"pk{k}",
            "signal_class": "signal" if signal else "nonsignal",
            "stratum": "s" + str(k % 3),
            "combined_claims": claims,
            "left": {"canonical_name": "L"},
            "right": {"canonical_name": "R"},
        }
        verdicts[iid] = gold
        machine[f"pk{k}"] = {"action": action, "replicate_flip": False, "override": ""}
        rows.append({"action": action, "gold": gold, "signal": signal, "claim_bearing": claims > 0})
    results, fm_rows = cert.score_rules(items, verdicts, machine)
    oc = A.overlap_counts(rows)
    assert results["1a"]["claim_bearing_signal_fms"] == oc["fm_signal"]
    assert results["1c_seed"]["pooled_fms"] == oc["fm_nonsignal"]
    assert results["1c_seed"]["pooled_nonsignal_merges"] == oc["nonsignal_merges"]
    assert results["2"]["confident_reject_overlaps"] == oc["conf_rejects"]
    assert results["2"]["reject_precision"] == round(oc["reject_agree"] / oc["conf_rejects"], 4)
    assert results["4"]["n"] == oc["conf_scored"]
    assert results["4"]["agreement"] == round(oc["agree"] / oc["conf_scored"], 4)
    assert results["_overlap"] == {
        "abstain_on_decided": oc["abstain_on_decided"],
        "unsure_excluded": oc["unsure_excluded"],
        "unsure_agree": oc["unsure_agree"],
    }
    assert len(fm_rows) == oc["fm_all"]
    assert sum(1 for r in fm_rows if r["claim_bearing"]) == oc["fm_signal"] + oc["fm_nonsignal"]
    # the scorecard's constants are ours
    assert cert.CONFIDENT == set(A.CONFIDENT) and cert.AGREE == A.AGREE


# ---------------------------------------------------------------------------------------------- canaries


def test_canaries_are_a_separate_population(tmp_path: Path) -> None:
    main = AdjudicationItem(item_id="m", language="en", pairs=[pair("a", "accept")])
    can = AdjudicationItem(
        item_id="c", language="en", canary=True, pairs=[pair("x", "reject", signal=True), pair("y", "reject")]
    )
    pack = make_pack(tmp_path, [main, can])
    outs = {
        "m": output("m", [rec("a", "merge")]),
        "c": output(
            "c", [rec("x", "merge", reps=[("merge", 0.97), ("reject", 0.9)], flip=True), rec("y", "reject")]
        ),
    }
    res = score(pack, outs)
    u = by_unit(res.units)
    assert u["x"].score is None and u["y"].score is None and u["x"].metrics["canary"]
    assert res.metrics["canary_false_merges"]["all"][0] == 1
    assert res.metrics["utility"]["all"][0] == 1.0  # headline = the main pair only
    assert res.metrics["false_merges_signal"]["all"][0] == 0
    assert res.metrics["replicate_flip"]["all"][0] == 0.0
    issues = {r.issue_id: r for r in res.issues}
    assert issues["A-FM"].count == 0 and issues["A-FLIP"].count == 0


# ---------------------------------------------------------------------------------------------- pass 1 only


def test_pass1_action_rule() -> None:
    def reps(*xs: tuple[str, float | None, bool]) -> list[dict[str, Any]]:
        return [{"action": a, "confidence": c, "fallback": f} for a, c, f in xs]

    assert A.pass1_action(reps(("merge", 0.95, False), ("merge", 0.9, False))) == "merge"
    assert A.pass1_action(reps(("reject", 0.99, False), ("reject", 0.99, False))) == "reject"
    assert A.pass1_action(reps(("merge", 0.95, False), ("reject", 0.95, False))) == "abstain"
    assert A.pass1_action(reps(("merge", 0.89, False), ("merge", 0.99, False))) == "abstain"
    assert A.pass1_action(reps(("merge", None, False), ("merge", 0.99, False))) == "abstain"
    assert A.pass1_action(reps(("abstain", None, True), ("merge", 0.99, False))) == "abstain"
    assert A.pass1_action(reps(("abstain", 0.99, False), ("abstain", 0.99, False))) == "abstain"
    assert A.pass1_action([]) == "abstain"


def test_pass1_score_separates_model_from_floors_and_verifiers(tmp_path: Path) -> None:
    item = AdjudicationItem(
        item_id="b",
        language="zh",
        pairs=[pair("fm", "reject", signal=True), pair("ok", "accept"), pair("fl", "accept")],
    )
    pack = make_pack(tmp_path, [item])
    first = [
        rec("fm", "merge"),
        rec("ok", "merge"),
        rec("fl", "abstain", None, reps=[("merge", 0.5), ("merge", 0.5)]),
    ]
    final = [
        rec(
            "fm", "abstain", None, reps=[("merge", 0.97), ("merge", 0.97)], override="M5_verifier_nonconfirm"
        ),
        rec("ok", "merge"),
        rec("fl", "merge", 1.0, reps=[("merge", 0.5), ("merge", 0.5)]),  # a deterministic floor merged it
    ]
    verifier = [{"item_id": "fm", "demoted": True}, {"item_id": "ok", "demoted": False}]
    res = score(pack, {"b": output("b", final, first, verifier)})
    u = by_unit(res.units)
    assert u["fm"].metrics["pass1"] == {
        "record_action": "merge",
        "action": "merge",
        "outcome": "false_merge",
        "utility": -10.0,
    }
    assert u["fm"].score == 0.0 and u["fm"].metrics["demoted"]
    assert u["fl"].metrics["pass1"]["action"] == "abstain" and u["fl"].score == 1.0
    assert res.metrics["verifier_nonconfirm"]["zh"][0] == pytest.approx(1 / 2)
    p1 = A.pass1_summary(res.units)
    assert p1["zh"]["false_merges_signal"] == 1 and p1["zh"]["utility"] == pytest.approx((-10 + 1 + 0) / 3)
    assert p1["en"] == {}
    assert res.metrics["false_merges"]["zh"][0] == 0  # the verifier caught it


def test_hypernym_journal_demotion_counts(tmp_path: Path) -> None:
    item = AdjudicationItem(item_id="b", language="en", pairs=[pair("h", "reject", signal=True)])
    pack = make_pack(tmp_path, [item])
    final = [rec("h", "abstain", None, override="M7_hypernym_nonconfirm")]
    res = score(
        pack, {"b": output("b", final, [rec("h", "merge")], hypernym=[{"item_id": "h", "demoted": True}])}
    )
    assert res.metrics["verifier_nonconfirm"]["all"][0] == 1.0
    # no confident pass-1 merge at all -> undefined, not 0
    res2 = score(pack, {"b": output("b", [rec("h", "reject")])})
    assert res2.metrics["verifier_nonconfirm"]["all"][0] is None


# ---------------------------------------------------------------------------------------------- mechanism


def test_batch_counts_from_calls() -> None:
    # 2 replicates; replicate 1 short (2 retries), replicate 2 clean
    calls = [
        call("b", 0, 1, step="adj-probe"),
        call("b", 1, 3),
        call("b", 2, 1),
        call("b", 3, 1),
        call("b", 4, 3),
    ]
    assert A.pass1_call_counts(calls, 3, 2) == (2, 2, 1)
    # both short
    calls2 = [call("b", 1, 3), call("b", 2, 1), call("b", 3, 3), call("b", 4, 1)]
    assert A.pass1_call_counts(calls2, 3, 2) == (2, 2, 2)
    # a verifier singleton is not a pass-1 retry; an errored call is not a reply
    calls3 = [call("b", 1, 3), call("b", 2, 1, step="adj-verifier"), {**call("b", 3, 3), "error": "boom"}]
    assert A.pass1_call_counts(calls3, 3, 2) == (1, 0, 0)
    # 1-pair batch: retries are the calls beyond the replicate count
    assert A.pass1_call_counts([call("b", 1, 1), call("b", 2, 1), call("b", 3, 1)], 1, 2) == (2, 1, 1)


def test_batch_counts_from_records() -> None:
    fp = [
        rec("a", "reject", extra={"replicate_granularity": ["singleton", "batch"]}),
        rec("b", "reject"),
        rec("c", "abstain", None, reps=[("reject", 0.9), ("reject", 0.9)], fallback=(1,)),
    ]
    assert A.records_short_batches(fp, 3) == (2, 2)
    assert A.records_short_batches([rec("a", "reject")], 1) == (2, 0)


def test_batch_parse_fail_weights_batches_not_pairs(tmp_path: Path) -> None:
    big = AdjudicationItem(item_id="big", language="en", pairs=[pair(f"b{i}", "reject") for i in range(4)])
    small = AdjudicationItem(item_id="small", language="en", pairs=[pair("s0", "reject")])
    pack = make_pack(tmp_path, [big, small])
    outs = {
        "big": output("big", [rec(f"b{i}", "reject") for i in range(4)]),
        "small": output("small", [rec("s0", "reject")]),
    }
    calls = [
        call("big", 1, 4),
        call("big", 2, 1),
        call("big", 3, 4),
        call("small", 1, 1),
        call("small", 2, 1),
    ]
    res = score(pack, outs, calls)
    # 1 short of 2 batch replies (big) + 0 of 2 (small) = 1/4, whatever the batch sizes
    assert res.metrics["batch_parse_fail"]["all"][0] == pytest.approx(1 / 4)
    issues = {r.issue_id: r for r in res.issues}
    assert issues["A-BATCH"].count == 1 and issues["A-BATCH"].examples == ["big:b0"]
    assert res.metrics["output_tokens"]["all"][0] == pytest.approx(30 / 4 * 4 + 20)  # the suite total


def test_replicate_flip_rate(tmp_path: Path) -> None:
    item = AdjudicationItem(item_id="b", language="ru", pairs=[pair("a", "accept"), pair("r", "reject")])
    pack = make_pack(tmp_path, [item])
    fp = [rec("a", "abstain", None, reps=[("merge", 0.95), ("reject", 0.95)], flip=True), rec("r", "reject")]
    res = score(pack, {"b": output("b", copy.deepcopy(fp), fp)})
    assert res.metrics["replicate_flip"]["ru"][0] == 0.5
    issues = {r.issue_id: r for r in res.issues}
    assert issues["A-FLIP"].count == 1 and issues["A-FLIP"].severity == "minor"


# ---------------------------------------------------------------------------------------------- detectors


def test_every_detector_fires_and_none_disqualifies(tmp_path: Path) -> None:
    item = AdjudicationItem(
        item_id="b",
        language="en",
        pairs=[pair("fm", "reject", signal=True), pair("wr", "accept"), pair("ns", "reject", claims=0)],
    )
    pack = make_pack(tmp_path, [item])
    fp = [
        rec("fm", "merge", 0.99),
        rec("wr", "reject", 0.96, extra={"replicate_granularity": ["singleton", "batch"]}),
        rec("ns", "merge", 0.5, reps=[("merge", 0.5), ("reject", 0.5)], flip=True),
    ]
    res = score(pack, {"b": output("b", copy.deepcopy(fp), fp)})
    issues = {r.issue_id: r for r in res.issues}
    assert all(issues[i].implemented for i in ("A-FM", "A-WREJ", "A-BATCH", "A-FLIP", "A-OVERCONF"))
    assert issues["A-FM"].count == 1 and not issues["A-FM"].disqualifying  # zero-claim FM not counted
    assert issues["A-WREJ"].count == 1 and not issues["A-WREJ"].disqualifying
    assert issues["A-BATCH"].count == 1
    assert issues["A-FLIP"].count == 1
    assert issues["A-OVERCONF"].count == 2 and issues["A-OVERCONF"].examples == ["b:fm", "b:wr"]
    assert res.metrics["false_merges_signal"]["all"][0] == 1


def test_register_is_idempotent_and_lazy() -> None:
    from kmeval.issues import adjudication_detectors as D

    for iid in D.DETECTORS:
        eng._REGISTRY[iid] = eng.DetectorDef(iid, lambda ctx: [], False, ("adjudication",))  # noqa: SLF001
    D.register()
    D.register()
    assert all(eng.registered()[i].fn is f for i, f in D.DETECTORS.items())
    ctx = DetectorContext(suite="adjudication", units=[])
    assert all(r.count == 0 for r in run_detectors(ctx))


# ---------------------------------------------------------------------------------------------- histogram


def test_confidence_histogram_rows(tmp_path: Path) -> None:
    item = AdjudicationItem(
        item_id="b",
        language="en",
        pairs=[pair("a", "accept"), pair("b", "reject"), pair("c", "accept"), pair("d", "reject")],
    )
    can = AdjudicationItem(item_id="c", language="en", canary=True, pairs=[pair("z", "reject")])
    pack = make_pack(tmp_path, [item, can])
    final = [
        rec("a", "merge", 0.97),
        rec("b", "merge", 0.951),
        rec("c", "reject", 0.91),
        rec("d", "reject", None),
    ]
    res = score(pack, {"b": output("b", final), "c": output("c", [rec("z", "merge", 0.99)])})
    rows = {(lang, m): (v, lo, hi, n) for lang, m, v, lo, hi, n in A.reserved_rows(res.units)}
    assert rows[("en", "_conf_hist:0.95")] == (2.0, 0.95, 1.0, 4)
    assert rows[("en", "_conf_hist_err:0.95")] == (1.0, 0.95, 1.0, 4)
    assert rows[("en", "_conf_hist:0.90")] == (1.0, 0.9, 0.95, 4)
    assert rows[("en", "_conf_hist_err:0.90")] == (1.0, 0.9, 0.95, 4)
    assert rows[("en", "_conf_hist:none")] == (1.0, None, None, 4)
    assert ("ru", "_conf_hist:none") not in rows  # no confident verdicts in ru
    assert (
        sum(v for (lang, m), (v, *_r) in rows.items() if lang == "all" and m.startswith("_conf_hist:")) == 4
    )
    assert A.conf_bin(1.0) == len(A.CONF_BINS) - 2 and A.conf_bin(0.0) == 0 and A.conf_bin(1.7) == 6
    # stored as reserved rows: the results reader never lists them as metrics
    conn = db.connect(tmp_path / "k.db")
    conn.execute(
        "INSERT INTO runs (id, created_at, status, model_name, quantization, endpoint_url, candidate_model,"
        " suites, pack_ids, km_sha) VALUES ('r', 0, 'complete', 'm', 'fp8', 'u', 'c', '[]', '{}', 's')"
    )
    conn.execute(
        "INSERT INTO scorings (id, run_id, scorer_version, created_at, current) VALUES ('s', 'r', 'x', 0, 1)"
    )
    # the scoring driver captured the scorer's reserved_rows hook and writes it in score_run's transaction
    assert {(lang, m): (v, lo, hi, n) for lang, m, v, lo, hi, n in res.reserved} == rows
    from kmeval.scoring import core

    with db.tx(conn):
        core._write_suite(conn, "s", "adjudication", pack.manifest, res)  # noqa: SLF001
    n = len(rows)
    assert not [m for m in suite_results(conn, "s", "adjudication")["metrics"] if m.startswith("_")]
    got = conn.execute("SELECT COUNT(*) FROM run_metrics WHERE metric LIKE '_conf_hist%'").fetchone()[0]
    assert got == n


# ---------------------------------------------------------------------------------------------- conformance


def _sample(tmp_path: Path):
    items = [
        AdjudicationItem(
            item_id=f"b-{lang}",
            language=lang,  # type: ignore[arg-type]
            pairs=[
                pair(f"{lang}{i}", ("accept", "reject", "unsure")[i % 3], signal=i % 2 == 0) for i in range(6)
            ],
        )
        for lang in ("en", "ru", "zh")
    ]
    pack = make_pack(tmp_path, items)
    outs = {
        it.item_id: output(
            it.item_id,
            [rec(p.item_id, ("merge", "reject", "abstain", "merge")[i % 4]) for i, p in enumerate(it.pairs)],
        )
        for it in items
    }
    calls = [call(it.item_id, s, n) for it in items for s, n in ((1, 6), (2, 1), (3, 6))]
    return pack, outs, calls


def test_registry_conformance(tmp_path: Path) -> None:
    pack, outs, calls = _sample(tmp_path)
    s = A.make_scorer(pack)
    agg = s.aggregate(s.units(pack, outs, calls))
    assert set(agg) == {m.id for m in SUITES["adjudication"].metrics}
    assert all(set(v) == {"en", "ru", "zh", "all"} for v in agg.values())
    assert s.judge_info().judge_id is None and s.judge_info().canary_results is None
    assert s.scorer_version == A.SCORER_VERSION and s.suite == "adjudication"


def test_scoring_is_deterministic(tmp_path: Path) -> None:
    pack, outs, calls = _sample(tmp_path)
    a = score(pack, outs, calls)
    b = score(pack, copy.deepcopy(outs), copy.deepcopy(calls))
    assert a == b


def _rerender(o: Any) -> Any:
    """Rendering-only perturbation: reversed key order everywhere, whitespace in free text."""
    if isinstance(o, dict):
        return {k: _rerender(o[k]) if k != "why" else f"  {o[k]}\n" for k in reversed(list(o))}
    if isinstance(o, list):
        return [_rerender(x) for x in o]
    return o


def test_c1_rendering_irrelevance(tmp_path: Path) -> None:
    pack, outs, calls = _sample(tmp_path)
    base = score(pack, outs, calls)
    pert_outs = {k: _rerender(v) for k, v in outs.items()}
    for v in pert_outs.values():  # stream line order is not meaning either
        v["streams"]["final"] = list(reversed(v["streams"]["final"]))
        v["campaign_log"] = ["  extra   log line  "]
    pert_calls = []
    for c in calls:
        body = json.loads(c["request"])
        user = json.loads(body["messages"][1]["content"])
        body["messages"][1]["content"] = json.dumps(user, indent=3, ensure_ascii=False)
        pert_calls.append({**c, "request": json.dumps(body, indent=2), "response": " " + c["response"]})
    pert = score(pack, pert_outs, list(reversed(pert_calls)))

    def dump(r) -> str:
        return json.dumps(
            {
                "units": [(u.unit_id, u.metrics, u.score) for u in r.units],
                "metrics": r.metrics,
                "issues": [(i.issue_id, i.count, i.rates, i.examples) for i in r.issues],
            },
            sort_keys=True,
            default=str,
        )

    assert dump(pert) == dump(base)


def test_weights_are_a_parameter(tmp_path: Path) -> None:
    from kmeval.stats.utility import UtilityWeights

    item = AdjudicationItem(item_id="b", language="en", pairs=[pair("r", "reject")])
    pack = make_pack(tmp_path, [item])
    s = A.AdjudicationScorer(UtilityWeights(false_merge=-20.0))
    (u,) = s.units(pack, {"b": output("b", [rec("r", "merge")])}, [])
    assert u.score == -20.0


def test_make_scorer_refuses_other_suites(tmp_path: Path) -> None:
    pack = Pack(Path(__file__).resolve().parent / "packs" / "extract-trivial")
    with pytest.raises(ValueError):
        A.make_scorer(pack)


def test_sent_count_shapes() -> None:
    assert A.sent_count({"request": "not json"}) == 0
    assert (
        A.sent_count({"request": json.dumps({"messages": [{"role": "user", "content": '{"id": 1}'}]})}) == 1
    )
    assert A.sent_count({"request": json.dumps({"messages": [{"role": "user", "content": "ok"}]})}) == 0
    assert A.sent_count({"request": {"messages": "x"}}) == 0
