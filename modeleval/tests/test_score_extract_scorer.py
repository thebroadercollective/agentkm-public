"""Lane L4x: the km-extract suite scorer (DESIGN §5.1) — real run outputs from the stub endpoint, a fake
judge, hand-built outputs for the score formulas, C1 irrelevance, determinism, cache, registry conformance."""

from __future__ import annotations

import copy
import json
import random
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from kmeval import db
from kmeval.judge import judge_canary_accuracy
from kmeval.kmpin import EXTRACT_PASSES
from kmeval.packs import ChunkRec, ExtractItem, KeyFact, Pack, write_pack
from kmeval.registry import SUITES
from kmeval.scoring import compute_suite_score, score_run, suite_results
from kmeval.scoring.extract import (
    AGGREGATES,
    ExtractJudgement,
    ExtractScorer,
    has_negation_cue,
    judge_from_env,
    make_scorer,
    polarity_double,
    rubric_sha,
    script_matches,
)
from tests.score_extract_support import FakeJudge, lazy, registry_guard, stub_run, unit_by_item

FAST: dict[str, Any] = {"n_resamples": 300, "ci_resamples": 30}


@pytest.fixture(autouse=True)
def _registry() -> Iterator[None]:
    yield from registry_guard()


# ---------------------------------------------------------------------------------------------- real outputs


def test_stub_run_scores_every_chunk_with_registry_metrics() -> None:
    run = stub_run()
    fj = FakeJudge()
    scorer = make_scorer(run.pack, judge=fj.client())
    res = compute_suite_score("r", "extract", run.pack, scorer, run.outputs, run.calls, **FAST)
    units = unit_by_item(res.units)
    assert sorted(units) == ["x-en", "x-ru", "x-zh"]
    for item, u in units.items():
        assert u.cluster_id == item and u.unit_id.startswith(item + ":")
        assert u.score is not None and 0.0 <= u.score <= 100.0
        assert u.metrics["delivered"] and u.metrics["item_first_calls"] == EXTRACT_PASSES  # lead unit
    # the stub's zh answer stores nothing: one gold fact missing, no judge call, X-EMPTY
    assert units["x-zh"].metrics["n_stored"] == 0 and units["x-zh"].metrics["missing"] == 1
    assert units["x-zh"].judge is None and units["x-zh"].score == 0.0
    # en / ru store claims that the oracle supports but that state no gold fact: recall 0 -> F1 0
    assert units["x-en"].metrics["judge_S"] == 2 and units["x-en"].metrics["missing"] == 1
    n_canary = len(scorer.canaries)
    assert len(fj.posts) == 2 + n_canary and n_canary >= 40
    m = {k: v["all"][0] for k, v in res.metrics.items()}
    assert set(m) == {x.id for x in SUITES["extract"].metrics} == set(AGGREGATES)
    assert m["chunks_delivered"] == 1.0 and m["schema_valid_first"] == 1.0
    assert m["production_survival"] == 1.0 and m["pass_jaccard"] == 1.0 and m["pass2_only_share"] == 0.0
    assert m["surface_verbatim"] == 1.0 and m["truncation_rate"] == 0.0 and m["hint_off_enum"] == 0.0
    assert m["output_tokens"] == pytest.approx(sum(c["completion_tokens"] or 0 for c in run.calls))
    assert m["keyfact_recall"] == 0.0 and m["claim_precision"] == 1.0
    assert res.canary is not None and res.canary[0] == 1.0  # the oracle answers every canary right
    issues = {i.issue_id: i for i in res.issues}
    assert issues["X-EMPTY"].count == 1 and issues["X-EMPTY"].examples == [units["x-zh"].unit_id]
    for iid in ("X-JSON", "X-TRUNC", "X-LOOP", "X-UNSUP", "X-POL", "X-SCOPE", "X-XATTR", "X-TRANSL"):
        assert issues[iid].count == 0 and issues[iid].implemented, iid
    ji = scorer.judge_info()
    assert ji.prompt_sha == rubric_sha() and ji.judge_id == "km-verify=anthropic/claude-opus-5-5"


def _gold_output(run_outputs: dict[str, Any], pack: Pack) -> dict[str, Any]:
    """The stub outputs with each chunk's claims replaced by claims stating the gold facts exactly."""
    outs = copy.deepcopy(run_outputs)
    for it in pack.items:
        for cid, p in outs[it.item_id]["payloads"].items():
            facts = [f for f in it.gold if f.chunk_id == cid]
            p["claims"] = [
                {
                    "claim_id": f"g{k}",
                    "entity_surface": f.entity,
                    "attribute_surface": f.attribute,
                    "value_raw": f.value,
                    "value_norm": None,
                    "polarity": f.polarity,
                    "scope": {},
                    "modality": "specification",
                    "sighting_passes": [1, 2],
                    "char_start": 0,
                    "char_end": 10,
                }
                for k, f in enumerate(facts)
            ]
    return outs


def test_perfect_claims_score_100() -> None:
    run = stub_run()
    outs = _gold_output(run.outputs, run.pack)
    scorer = ExtractScorer(judge=FakeJudge().client())
    units = scorer.units(run.pack, outs, run.calls)
    assert [u.score for u in units] == [100.0, 100.0, 100.0]
    agg = scorer.aggregate(units)
    assert agg["extraction_quality"]["all"] == 100.0 and agg["keyfact_recall"]["zh"] == 1.0


def test_failed_item_scores_zero_and_keeps_its_units() -> None:
    run = stub_run()
    outs = dict(run.outputs)
    outs["x-ru"] = None
    scorer = ExtractScorer(judge=FakeJudge().client())
    units = unit_by_item(scorer.units(run.pack, outs, run.calls))
    u = units["x-ru"]
    assert u.score == 0.0 and not u.metrics["delivered"] and u.metrics["missing"] == 1 and u.judge is None
    assert (
        "item_emitted" not in u.metrics and u.metrics["item_first_calls"] == EXTRACT_PASSES
    )  # calls still count
    agg = scorer.aggregate(list(units.values()))
    assert agg["chunks_delivered"]["ru"] == 0.0 and agg["chunks_delivered"]["all"] == pytest.approx(2 / 3)


# ---------------------------------------------------------------------------------------------- formulas


def _chunk(cid: str, text: str, seq: int) -> ChunkRec:
    return ChunkRec(
        chunk_id=cid, seq=seq, kind="text", language="en", section="S", text=text,
        char_start=100 * seq, char_end=100 * seq + len(text), token_count=10,
    )  # fmt: skip


def _fact(fid: str, cid: str, text: str, entity: str, attribute: str, value: str) -> KeyFact:
    a = text.index(value)
    return KeyFact(
        fact_id=fid, chunk_id=cid, entity=entity, attribute=attribute, value=value,
        anchor=value, anchor_start=a, anchor_end=a + len(value),
    )  # fmt: skip


C1, C2, C3, C4, C5 = (f"00000000-0000-4000-8000-00000000000{k}" for k in range(1, 6))
T1 = "Alpha has 3 pumps rated 50 kW in 2020."
T2 = "Contents. Page 1 of 9."
T3 = "Beta weighs 7 t."
T4 = "Copyright notice."
T5 = "Gamma runs at 9 rpm."


def _formula_pack(tmp: Path) -> Pack:
    a = ExtractItem(
        item_id="a", doc_id="00000000-0000-4000-8000-0000000000a1", doc_sha256="0" * 64,
        source_type="techdoc", language="en", topic="software", canon_text="x" * 500,
        chunks=[_chunk(C1, T1, 0), _chunk(C2, T2, 1), _chunk(C3, T3, 2), _chunk(C4, T4, 3)],
        scored_chunk_ids=[C1, C2, C3, C4], empty_expected=[C2, C4],
        gold=[
            _fact("f1", C1, T1, "Alpha", "pump count", "3"),
            _fact("f2", C1, T1, "Alpha", "pump rating", "50 kW"),
            _fact("f3", C3, T3, "Beta", "mass", "7 t"),
        ],
    )  # fmt: skip
    b = ExtractItem(
        item_id="b", doc_id="00000000-0000-4000-8000-0000000000b1", doc_sha256="1" * 64,
        source_type="techdoc", language="ru", topic="hydro", canon_text="y" * 500,
        chunks=[_chunk(C5, T5, 0)], scored_chunk_ids=[C5],
        gold=[_fact("f5", C5, T5, "Gamma", "speed", "9 rpm")],
    )  # fmt: skip
    root = tmp / "formula-pack"
    write_pack(
        root,
        {"pack_id": "kmeval-extract-formula", "suite": "extract", "version": 1, "km_sha": "t",
         "budget_output_tokens": 1},
        [a, b],
    )  # fmt: skip
    return Pack(root)


def _claim(cid: str, entity: str, attr: str, value: str, start: int, **kw: Any) -> dict[str, Any]:
    return {
        "claim_id": cid, "entity_surface": entity, "attribute_surface": attr, "value_raw": value,
        "value_norm": None, "polarity": kw.get("polarity", "affirms"), "scope": kw.get("scope", {}),
        "modality": "observation", "char_start": start, "char_end": start + 5,
        "sighting_passes": kw.get("passes", [1, 2]),
    }  # fmt: skip


def _formula_outputs() -> dict[str, Any]:
    return {
        "a": {
            "payloads": {
                C1: {"claims": [
                    _claim("k1", "Alpha", "pump count", "3", 0),
                    _claim("k2", "Alpha", "pump rating", "50 kW", 5, passes=[2]),
                    _claim("k3", "Альфа", "colour", "red", 9, passes=[1]),
                ]},
                C2: {"claims": [
                    _claim("k4", "Contents", "page", "1", 0),
                    _claim("k5", "Page", "status", "yes", 3),
                ]},
                C4: {"claims": []},
            },
            "doc_counters": {"raw_claims": 10, "grounding_failures": 2, "support_drop.UNSUPPORTED": 2,
                             "sibling_reattributed": 1, "attribute_hint_coerced": 1},
            "pass_records": [
                {"valid_pass_no": 1, "invalid_pass": False},
                {"valid_pass_no": 2, "invalid_pass": False},
            ],
            "per_chunk_valid_passes": {C1: [1, 2], C2: [1, 2], C4: [1, 2]},
        },
        "b": None,
    }  # fmt: skip


SCRIPT: dict[str, dict[str, Any]] = {
    C1: {
        "facts": [
            {"fact_id": "f1", "verdict": "matched", "claim": 0},
            {"fact_id": "f2", "verdict": "partial", "claim": 1},
        ],
        "claims": [
            {"claim": 0, "label": "S", "reason": None},
            {"claim": 1, "label": "P", "reason": "scope"},
            {"claim": 2, "label": "U", "reason": None},
        ],
    },
    C2: {
        "facts": [],
        "claims": [
            {"claim": 0, "label": "S", "reason": None},
            {"claim": 1, "label": "J", "reason": None},
        ],
    },
}  # fmt: skip


def scripted(payload: dict[str, Any]) -> dict[str, Any]:
    return SCRIPT[payload["chunk"]["chunk_id"]]


def test_score_formulas_and_pooled_metrics(tmp_path: Path) -> None:
    pack = _formula_pack(tmp_path)
    fj = FakeJudge(policy=scripted)
    scorer = ExtractScorer(judge=fj.client())
    res = compute_suite_score("r", "extract", pack, scorer, _formula_outputs(), [], **FAST)
    by = {u.unit_id.split(":")[1]: u for u in res.units}
    # C1: r = (1 + 1/2)/2 = .75, p = (1 + 1/2)/3 = .5 -> F1 .6; C2 empty-expected: p = (1 + 0)/2 -> .5;
    # C3 not delivered -> 0; C4 empty-expected, nothing stored -> 100; item b failed -> 0
    assert by[C1].score == pytest.approx(60.0) and by[C2].score == pytest.approx(50.0)
    assert by[C3].score == 0.0 and by[C4].score == 100.0 and by[C5].score == 0.0
    assert len(fj.posts) == 2  # only the claim-bearing chunks are judged (no canaries on this scorer)
    m = {k: v["all"][0] for k, v in res.metrics.items()}
    assert m["extraction_quality"] == pytest.approx(42.0)
    assert m["keyfact_recall"] == pytest.approx(1.5 / 4) and m["claim_precision"] == pytest.approx(2.5 / 5)
    assert m["production_survival"] == pytest.approx(0.8) and m["hint_off_enum"] == pytest.approx(0.1)
    assert m["chunks_delivered"] == pytest.approx(3 / 5)
    # pass sets over C1 + C2 (C4 empty): both = k1 + k4 + k5, union = 5, pass-2-only = k2
    assert m["pass_jaccard"] == pytest.approx(3 / 5) and m["pass2_only_share"] == pytest.approx(1 / 5)
    assert m["surface_verbatim"] == pytest.approx(4 / 5)  # k3's Cyrillic surface is not in the en chunk
    j1 = by[C1].judge
    assert j1 is not None
    assert j1["claims"][1] == {
        "claim_id": "k2",
        "label": "P",
        "reason": "scope",
    }
    assert by[C1].metrics["keyfact_recall"] == 0.75 and by[C1].metrics["claim_precision"] == 0.5
    iss = {i.issue_id: i for i in res.issues}
    assert iss["X-SCOPE"].count == 1 and iss["X-UNSUP"].count == 1 + 2 and iss["X-XATTR"].count == 1
    assert iss["X-EMPTY"].count == 1 and iss["X-EMPTY"].examples == [f"a:{C2}"]
    assert iss["X-TRANSL"].count == 1 and iss["X-POL"].count == 0
    assert m["extraction_quality"] == pytest.approx(sum(u.score or 0 for u in res.units) / 5)


def _rescue(c: dict[str, Any]) -> dict[str, Any]:
    """Mark a claim as kept only by the candidate's own support judge (production's v2 support record)."""
    return {**c, "support": {"tier": "judge:sentence", "judge": {"acted": True, "answer": "SUPPORTED"}}}


def test_self_judge_reliance_and_rescue_accuracy(tmp_path: Path) -> None:
    """Judge reliance (claims production had to send to the candidate's own support judge), the share of
    stored claims kept only by it, and how many of those the independent judge confirms (X-RESCUE)."""
    pack = _formula_pack(tmp_path)
    outs = _formula_outputs()
    a = outs["a"]
    c1, c2 = a["payloads"][C1]["claims"], a["payloads"][C2]["claims"]
    c1[1], c1[2], c2[1] = _rescue(c1[1]), _rescue(c1[2]), _rescue(c2[1])  # judged P, U and J
    c2[0] = {**c2[0], "support": {"tier": "sentence", "judge": {"acted": False}}}  # asked, not acted
    res = compute_suite_score("r", "extract", pack, ExtractScorer(judge=FakeJudge(policy=scripted).client()),
                              outs, [], **FAST)  # fmt: skip
    m = {k: v["all"][0] for k, v in res.metrics.items()}
    assert m["judge_reliance"] == pytest.approx(4 / 5)  # k2, k3, k5 rescued + k4 asked: 4 of 5 stored
    assert m["judge_rescued_share"] == pytest.approx(3 / 5)
    assert m["judge_rescue_precision"] == pytest.approx(0.5 / 3)  # P counts half; U and J count 0
    iss = {i.issue_id: i for i in res.issues}
    assert iss["X-RESCUE"].count == 2 and iss["X-RESCUE"].fired and iss["X-RESCUE"].severity == "major"
    by = {u.unit_id.split(":")[1]: u for u in res.units}
    # C1: 2 of 3 stored judged -> g = 2/3; r = .75, p' = 1.5 / (3 + 1 bad) = .375 -> F1 .5 -> 33.3
    # C2: both judged -> g = .5; empty-expected p' = 1 / (2 + 1 bad) -> 16.7; C4 nothing stored -> g 1 -> 100
    assert by[C1].score == pytest.approx(100 * (1 - 0.5 * 2 / 3) * 0.5)
    assert by[C2].score == pytest.approx(100 * 0.5 / 3)
    assert by[C4].score == pytest.approx(100.0) and by[C3].score == 0.0
    assert m["claim_precision"] == pytest.approx(2.5 / 5)  # the plain metric is not adjusted
    # the unchanged formula outputs need no judge: reliance 0, nothing rescued, no rescue precision
    base = compute_suite_score("r", "extract", pack, ExtractScorer(judge=FakeJudge(policy=scripted).client()),
                               _formula_outputs(), [], **FAST)  # fmt: skip
    mb = {k: v["all"][0] for k, v in base.metrics.items()}
    assert mb["judge_reliance"] == 0.0 and mb["judge_rescued_share"] == 0.0
    assert mb["judge_rescue_precision"] is None
    assert {i.issue_id: i for i in base.issues}["X-RESCUE"].count == 0


def test_judge_failures_leave_the_chunk_unscored(tmp_path: Path) -> None:
    pack = _formula_pack(tmp_path)

    def short(payload: dict[str, Any]) -> dict[str, Any]:
        ans = copy.deepcopy(scripted(payload))
        if payload["chunk"]["chunk_id"] == C1:
            ans["claims"] = ans["claims"][:2]  # one claim left unlabelled
        return ans

    units = {u.unit_id.split(":")[1]: u for u in ExtractScorer(judge=FakeJudge(policy=short).client()).units(
        pack, _formula_outputs(), [])}  # fmt: skip
    j1 = units[C1].judge
    assert units[C1].score is None and j1 is not None and "exactly once" in j1["error"]
    assert units[C2].score == pytest.approx(50.0)
    down = ExtractScorer(judge=FakeJudge(status=500).client())
    units2 = {u.unit_id.split(":")[1]: u for u in down.units(pack, _formula_outputs(), [])}
    assert units2[C1].score is None and units2[C2].score is None and units2[C4].score == 100.0
    bad_json = ExtractScorer(judge=FakeJudge(policy=lambda p: "not json").client())
    assert all(u.score is None for u in bad_json.units(pack, _formula_outputs(), []) if u.metrics["n_stored"])


# ------------------------------------------------------------------------------- C1, determinism, cache


def _reorder(obj: Any, rnd: random.Random) -> Any:
    """Same JSON value, different key order (and claim order inside payloads)."""
    if isinstance(obj, dict):
        keys = list(obj)
        rnd.shuffle(keys)
        out = {k: _reorder(obj[k], rnd) for k in keys}
        if isinstance(out.get("claims"), list):
            rnd.shuffle(out["claims"])
        return out
    if isinstance(obj, list):
        return [_reorder(x, rnd) for x in obj]
    return obj


def _rerender_calls(calls: list[dict[str, Any]], rnd: random.Random) -> list[dict[str, Any]]:
    out = []
    for c in calls:
        c2 = dict(c)
        for k in ("request", "response"):
            if c2.get(k):
                c2[k] = json.dumps(
                    _reorder(json.loads(c2[k]), rnd), indent=3, ensure_ascii=bool(rnd.random() < 0.5)
                )
        out.append(c2)
    return out


def _fingerprint(units: list[Any]) -> str:
    return json.dumps(
        [[u.unit_id, u.score, u.metrics, u.judge and {**u.judge, "cached": None}] for u in units],
        sort_keys=True,
    )


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_c1_rendering_perturbations_leave_scores_identical(seed: int) -> None:
    run = stub_run(["length"])
    rnd = random.Random(seed)
    fj_a, fj_b = FakeJudge(), FakeJudge()
    a = ExtractScorer(judge=fj_a.client()).units(run.pack, run.outputs, run.calls)
    pert_out = json.loads(json.dumps(_reorder(copy.deepcopy(run.outputs), rnd), indent=2))
    b = ExtractScorer(judge=fj_b.client()).units(run.pack, pert_out, _rerender_calls(run.calls, rnd))
    assert _fingerprint(a) == _fingerprint(b)
    assert json.dumps(fj_a.posts, sort_keys=True) == json.dumps(fj_b.posts, sort_keys=True)


def test_scoring_is_deterministic_and_judge_cache_is_reused(tmp_path: Path) -> None:
    run = stub_run()
    conn = db.connect(tmp_path / "k.db")
    fj1, fj2 = FakeJudge(), FakeJudge()
    s1 = make_scorer(run.pack, judge=fj1.client(conn=conn))
    s2 = make_scorer(run.pack, judge=fj2.client(conn=conn))
    r1 = compute_suite_score("r", "extract", run.pack, s1, run.outputs, run.calls, **FAST)
    r2 = compute_suite_score("r", "extract", run.pack, s2, run.outputs, run.calls, **FAST)
    assert _fingerprint(r1.units) == _fingerprint(r2.units)
    assert r1.metrics == r2.metrics and r1.canary == r2.canary
    assert [(i.issue_id, i.count, i.rates) for i in r1.issues] == [
        (i.issue_id, i.count, i.rates) for i in r2.issues
    ]
    n_can = len(s1.canaries)
    assert len(fj1.posts) == 2 + n_can and len(fj2.posts) == n_can  # canaries bypass the cache
    assert all(u.judge is None or u.judge["cached"] for u in r2.units)


def test_score_run_persists_into_the_db(tmp_path: Path) -> None:
    run = stub_run()
    conn = db.connect(tmp_path / "k.db")
    _seed(conn, run)
    sid = score_run(
        conn, "r1", "extract", run.pack, make_scorer(run.pack, judge=FakeJudge().client()), **FAST
    )
    res = suite_results(conn, sid, "extract")
    assert res["headline"]["value"] == pytest.approx(0.0)
    assert {i["issue_id"] for i in res["issues"]} == {"X-EMPTY"}
    row = conn.execute(
        "SELECT judge_prompt_sha, scorer_version FROM scorings WHERE id = ?", (sid,)
    ).fetchone()
    assert (
        row["judge_prompt_sha"] == f"extract={rubric_sha()}" and row["scorer_version"] == "extract=extract-v1"
    )
    acc = conn.execute(
        "SELECT value, n FROM run_metrics WHERE scoring_id = ? AND metric = '_judge_canary'", (sid,)
    )
    assert tuple(acc.fetchone()) == (1.0, 48)


def _seed(conn: sqlite3.Connection, run: Any) -> None:
    conn.execute(
        "INSERT INTO runs (id, created_at, status, model_name, quantization, endpoint_url, candidate_model,"
        " suites, pack_ids, km_sha)"
        " VALUES ('r1', 1.0, 'complete', 'm', 'fp8', 'http://c', 'cand', ?, ?, 'k')",
        (json.dumps(["extract"]), json.dumps({"extract": run.pack.manifest.pack_id})),
    )
    for item, out in run.outputs.items():
        conn.execute(
            "INSERT INTO item_status VALUES ('r1', 'extract', ?, 'done', ?, NULL, 1.0)",
            (item, json.dumps(out)),
        )
    cols = [r[1] for r in conn.execute("PRAGMA table_info(calls)") if r[1] not in ("id", "run_id")]
    for c in run.calls:
        conn.execute(
            f"INSERT INTO calls (run_id, {', '.join(cols)}) VALUES ('r1', {', '.join('?' * len(cols))})",
            [c.get(k) for k in cols],
        )


# ---------------------------------------------------------------------------------------------- pieces


def test_judge_models_are_strict() -> None:
    sch = ExtractJudgement.model_json_schema()
    assert sch["additionalProperties"] is False and set(sch["required"]) == {"facts", "claims"}
    for d in sch["$defs"].values():
        assert d["additionalProperties"] is False and set(d["required"]) == set(d["properties"])
    with pytest.raises(ValueError):
        ExtractJudgement.model_validate({"facts": [], "claims": [], "extra": 1})
    with pytest.raises(ValueError):
        ExtractJudgement.model_validate({"facts": [], "claims": [{"claim": 0, "label": "X", "reason": None}]})


def test_negation_cues_and_scripts() -> None:
    for s in (
        "not rated",
        "no seawater",
        "cannot run",
        "isn't",
        "не предназначен",
        "нет данных",
        "不适用",
        "没有",
    ):
        assert has_negation_cue(s), s
    for s in ("notable", "nominal", "Nordic", "ненецкий", "номинальную", "120 m3/h", "流量"):
        assert not has_negation_cue(s), s
    assert polarity_double({"polarity": "negates", "value_raw": "not rated"})
    assert not polarity_double({"polarity": "affirms", "value_raw": "not rated"})
    assert not polarity_double({"polarity": "negates", "value_raw": "seawater"})
    assert script_matches("水泵", "zh") and not script_matches("pump", "zh")
    assert script_matches("Насос", "ru") and not script_matches("Pump", "ru")
    assert script_matches("P-101", "en") and not script_matches("Насос", "en")


def test_make_scorer_without_a_judge_is_unavailable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from kmeval.api.deps import ScorerUnavailable

    for k in ("KMEVAL_JUDGE_BASE_URL", "KMEVAL_JUDGE_API_KEY", "KMEVAL_JUDGE_KEY_FILE"):
        monkeypatch.delenv(k, raising=False)
    pack = Pack(Path(__file__).parent / "packs" / "extract-trivial")
    with pytest.raises(ScorerUnavailable, match=r"kmeval\.scoring\.extract\.make_scorer"):
        make_scorer(pack)
    kf = tmp_path / "judge.key"
    kf.write_text("sk-judge\n")
    j = judge_from_env(
        {
            "KMEVAL_JUDGE_BASE_URL": "http://gw:4000",
            "KMEVAL_JUDGE_KEY_FILE": str(kf),
            "KMEVAL_DB": str(tmp_path / "k.db"),
        }
    )
    assert j is not None and j.api_key == "sk-judge" and j.alias == "km-verify" and j.conn is not None
    assert judge_from_env({"KMEVAL_JUDGE_URL": "http://gw:4000"}) is None  # the old name is not read
    assert judge_from_env({}) is None
    with pytest.raises(ValueError, match="generate pack"):
        make_scorer(Pack(Path(__file__).parent / "packs" / "generate-trivial"), judge=FakeJudge().client())


def test_a_judge_that_breaks_off_judges_nothing(tmp_path: Path) -> None:
    """JSON broken off on every call (schema enforcement failed): no chunk is scored on it and no canary is
    counted, right or wrong; with n = 0 the judge reads NOT reliable."""
    broken = FakeJudge(policy=lambda _p: '{"facts": [')
    units = ExtractScorer(judge=broken.client()).units(_formula_pack(tmp_path), _formula_outputs(), [])
    asked = [u for u in units if u.unit_id.split(":")[1] in (C1, C2)]
    assert len(asked) == 2 and all(u.score is None and u.judge is not None for u in asked)
    assert all("schema_enforcement_failed" in str((u.judge or {})["error"]) for u in asked)
    run = stub_run()
    scorer = make_scorer(run.pack, judge=broken.client())
    scorer.units(run.pack, run.outputs, run.calls)
    assert len(scorer.canaries) >= 40
    canary_results = scorer.judge_info().canary_results
    assert canary_results is not None and len(canary_results) == 0
    assert judge_canary_accuracy(canary_results)[-1] is False
    count = scorer.judge_info().canary_unanswered
    assert count is not None and all(m == t for m, t in count.values())
    assert sum(t for _, t in count.values()) == len(scorer.canaries)


def test_lazy_judge_fails_the_canaries() -> None:
    run = stub_run()
    scorer = make_scorer(run.pack, judge=FakeJudge(policy=lazy).client())
    scorer.units(run.pack, run.outputs, run.calls)
    flags = scorer.judge_info().canary_results
    assert flags is not None and len(flags) == len(scorer.canaries)
    by_defect: dict[str, list[bool]] = {}
    for c, ok in zip(scorer.canaries, flags, strict=True):
        by_defect.setdefault(c.defect, []).append(ok)
    assert all(by_defect["perfect"]) and not any(by_defect["fake_entity"]) and not any(by_defect["drop_fact"])
    assert sum(flags) / len(flags) < 0.85
