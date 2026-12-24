"""L4g: the km-generate scorer on REAL run_item outputs (stub-driven run through the daemon -> worker ->
production ``_compose_*``) with a fake judge: registry conformance, the per-item score, C1 irrelevance,
scoring determinism, and the DB write path."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from kmeval import db
from kmeval.judge.client import THINKING_TOKENS, JudgeResult
from kmeval.packs import Pack
from kmeval.registry import SUITES
from kmeval.scoring import compute_suite_score
from kmeval.scoring import generate as G
from kmeval.scoring.core import UnitResult, score_run, scoring_header, suite_results
from tests.generate_l4g_helpers import FakeJudge, run_stub

REG = {m.id for m in SUITES["generate"].metrics}


@pytest.fixture(scope="module")
def stub_run(tmp_path_factory: pytest.TempPathFactory) -> tuple[Pack, dict[str, Any], list[dict[str, Any]]]:
    return run_stub(tmp_path_factory.mktemp("l4g-run"))


def _score(pack: Pack, outs: dict[str, Any], calls: list[dict[str, Any]], judge: FakeJudge | None = None):
    scorer = G.GenerateScorer(pack, judge=(judge or FakeJudge()).client())
    full = {it.item_id: outs.get(it.item_id) for it in pack.items}
    return scorer, compute_suite_score(
        "r", "generate", pack, scorer, full, calls, n_resamples=200, ci_resamples=50
    )


def test_every_item_delivered_and_scored(stub_run) -> None:
    pack, outs, calls = stub_run
    assert set(outs) == {it.item_id for it in pack.items}
    scorer, res = _score(pack, outs, calls)
    assert len(res.units) == len(pack.items)
    assert all(u.score is not None and 0.0 <= u.score <= 100.0 for u in res.units)
    assert all(u.metrics["judge_ok"] for u in res.units)
    # one judge call per answer + the canaries (bypass)
    assert scorer.judge_info().canary_results is not None
    assert len(scorer.judge_info().canary_results or []) >= 40


def test_registry_conformance(stub_run) -> None:
    pack, outs, calls = stub_run
    _scorer, res = _score(pack, outs, calls)
    assert set(res.metrics) == REG  # every registry metric is written, and nothing else
    assert {i.issue_id for i in res.issues} == {i.id for i in SUITES["generate"].issues}
    for by_lang in res.metrics.values():
        assert set(by_lang) == {"en", "ru", "zh", "all"}


def test_deterministic_metrics_read_production_record(stub_run) -> None:
    pack, outs, calls = stub_run
    _scorer, res = _score(pack, outs, calls)
    by = {u.unit_id: u.metrics for u in res.units}
    for iid, out in outs.items():
        m = by[iid]
        pc = out["post_check"]
        assert m["draft_pass"] == (not pc["attempt_details"][0]["regenerated"])
        assert m["regen"] == (pc["attempts"] == 2)
        assert m["flagged"] == (out["status"] == "flagged")
        assert m["output_tokens"] == sum(
            int(c["completion_tokens"] or 0) for c in calls if c["item_id"] == iid
        )
        assert (m["page_only"] is None) == (out["path"] != "synthesis")
    assert res.metrics["draft_pass"]["all"][0] == 1.0
    assert res.metrics["empty_or_length"]["all"][0] == 0.0


def test_judge_view_is_blind_and_cites_only_cited_blocks(stub_run) -> None:
    pack, outs, calls = stub_run
    fj = FakeJudge()
    _score(pack, outs, calls, fj)
    item_posts = [json.loads(p["messages"][1]["content"]) for p in fj.posts]
    assert all(p["messages"][0]["content"] == G.rubric_text() for p in fj.posts)
    assert all("temperature" not in p for p in fj.posts)  # Claude rejects any sampling parameter
    assert all(p["max_tokens"] == G.JUDGE_MAX_TOKENS + THINKING_TOKENS for p in fj.posts)
    for view in item_posts:
        assert set(view) == {
            "question",
            "question_language",
            "target_language",
            "answerable",
            "checklist",
            "sources",
            "unresolved",
            "answer",
            "statements",
        }
        from km.retrieval.post_checks import cited_ids

        cited = set(cited_ids(view["answer"]))
        assert {s["cite"] for s in view["sources"]} == cited - set(view["unresolved"])
        assert {c for s in view["statements"] for c in s["cites"]} <= cited
        raw = json.dumps(view)
        assert "stub" not in raw.casefold() and "cand" not in raw.casefold()  # no model identity
    # the synthesis view resolves [1] to the page, [2]/[3] to the chunks (pages first, then chunks)
    s_en = next(v for v in item_posts if v["question"].startswith("Give an overview"))
    kinds = {s["cite"]: s["kind"] for s in s_en["sources"]}
    assert kinds == {1: "page", 2: "chunk", 3: "chunk"}


def test_unanswerable_point_cite_resolution(stub_run) -> None:
    pack, outs, _calls = stub_run
    it = pack.by_id("p-en")
    cmap = G.cite_map(it, outs["p-en"])
    assert sorted(cmap) == [1, 2] and all(k == "chunk" for k, _t, _x in cmap.values())
    assert cmap[2][2] == it.blocks[1].text
    # an unknown or trimmed source is no source: only what the turn delivered under [n] counts
    assert sorted(G.cite_map(it, {**outs["p-en"], "cites": outs["p-en"]["cites"][1:]})) == [2]
    # a run made before the conversation path: the pack-order ids of the admitted blocks
    former = {k: v for k, v in outs["p-en"].items() if k != "cites"}
    trimmed = {**former, "admitted_chunk_ids": [it.blocks[1].chunk_id]}
    assert sorted(G.cite_map(it, trimmed)) == [2]


def _perturb_md(md: str) -> str:
    out = md.replace(" ", "  ").replace("\n", "  \r\n")
    out = out.replace(" [", "[").replace("][", "] [")
    return "\n\n" + out + "   \n\n\n"


def _perturb(outs: dict[str, Any]) -> dict[str, Any]:
    new: dict[str, Any] = {}
    for k in reversed(list(outs)):
        o = copy.deepcopy(outs[k])
        o["markdown"] = _perturb_md(o["markdown"])
        new[k] = dict(reversed(list(o.items())))  # key order
    return new


def _fingerprint(units: list[UnitResult]) -> str:
    return json.dumps(
        [(u.unit_id, u.score, u.metrics, (u.judge or {}).get("verdict")) for u in units],
        sort_keys=True,
        default=str,
    )


def test_c1_rendering_only_perturbations_leave_scores_byte_identical(stub_run) -> None:
    pack, outs, calls = stub_run
    a, b = FakeJudge(), FakeJudge()
    _s1, r1 = _score(pack, outs, calls, a)
    _s2, r2 = _score(pack, _perturb(outs), calls, b)
    assert _fingerprint(r1.units) == _fingerprint(r2.units)
    assert json.dumps(r1.metrics, sort_keys=True) == json.dumps(r2.metrics, sort_keys=True)
    assert [p["messages"] for p in a.posts] == [p["messages"] for p in b.posts]  # same judge input


def test_scoring_is_deterministic(stub_run) -> None:
    pack, outs, calls = stub_run
    _s1, r1 = _score(pack, outs, calls)
    _s2, r2 = _score(pack, outs, calls)
    assert _fingerprint(r1.units) == _fingerprint(r2.units)
    assert json.dumps(r1.metrics, sort_keys=True) == json.dumps(r2.metrics, sort_keys=True)
    assert [(i.issue_id, i.count, i.rates) for i in r1.issues] == [
        (i.issue_id, i.count, i.rates) for i in r2.issues
    ]


def test_failed_item_scores_zero_without_a_judge_call(stub_run) -> None:
    pack, outs, calls = stub_run
    fj = FakeJudge()
    missing = {k: v for k, v in outs.items() if k != "p-en"}
    _s, res = _score(pack, missing, calls, fj)
    u = next(u for u in res.units if u.unit_id == "p-en")
    assert u.score == 0.0 and u.judge is None and u.metrics["delivered"] is False
    n_canaries = len(G.make_canaries(list(pack.items)))
    assert len(fj.posts) == len(pack.items) - 1 + n_canaries


def test_a_canary_without_a_judgement_is_neither_right_nor_wrong(stub_run, monkeypatch, caplog) -> None:
    pack, _outs, _calls = stub_run
    scorer = G.GenerateScorer(pack, judge=FakeJudge().client())
    n = len(scorer.canaries)
    kinds = ["refused", "cut_off", "schema_enforcement_failed", "unknown_stop", "invalid_json", "transport"]

    def judged(reqs, schema):
        return [JudgeResult("x", False, None, "j", error="e", error_kind=k) for k in kinds] + [
            JudgeResult("x", False, None, "j", error="e", error_kind="refused") for _ in reqs[len(kinds) :]
        ]

    monkeypatch.setattr(scorer.judge, "judge_many", judged)
    scorer._judge_canaries()  # noqa: SLF001
    assert n > len(kinds)
    # only the wrong answer (invalid_json) and the failed call (transport, as before) count, both as wrong
    assert scorer.judge_info().canary_results == [False, False]
    count = scorer.judge_info().canary_unanswered
    assert count is not None and set(count) == {c.defect for c in scorer.canaries}
    assert (sum(m for m, _ in count.values()), sum(t for _, t in count.values())) == (n - 2, n)
    assert f"{n - 2} of {n} gave no judgement" in caplog.text  # and it is said


def test_no_judge_leaves_judge_metrics_unscored(stub_run) -> None:
    pack, outs, calls = stub_run
    scorer = G.GenerateScorer(pack, judge=None)
    full = {it.item_id: outs.get(it.item_id) for it in pack.items}
    res = compute_suite_score("r", "generate", pack, scorer, full, calls, n_resamples=50, ci_resamples=20)
    assert res.metrics["answer_quality"]["all"][0] is None
    assert res.metrics["draft_pass"]["all"][0] == 1.0
    assert res.canary is None and scorer.judge_info().judge_id is None


def test_score_run_writes_a_scoring(stub_run, tmp_path: Path) -> None:
    pack, outs, calls = stub_run
    conn = db.connect(tmp_path / "k.db")
    with db.tx(conn):
        conn.execute(
            "INSERT INTO runs (id, created_at, status, model_name, quantization, endpoint_url,"
            " candidate_model, key_ref, suites, pack_ids, km_sha, concurrency)"
            " VALUES ('r1', 0, 'complete', 'm', 'q', 'u', 'c', 'k', '[]', '{}', 's', 1)"
        )
        for it in pack.items:
            conn.execute(
                "INSERT INTO item_status (run_id, suite, item_id, status, output, updated_at)"
                " VALUES ('r1', 'generate', ?, 'done', ?, 0)",
                (it.item_id, json.dumps(outs[it.item_id])),
            )
        for c in calls:
            row = {k: c[k] for k in c if k not in ("id", "run_id")}
            cols = ",".join(row)
            conn.execute(
                f"INSERT INTO calls (run_id, {cols}) VALUES ('r1', {','.join('?' * len(row))})",
                list(row.values()),
            )
    fj = FakeJudge()
    sid = score_run(
        conn, "r1", "generate", pack, G.GenerateScorer(pack, judge=fj.client(conn)), n_resamples=100
    )
    row = conn.execute("SELECT * FROM scorings WHERE id=?", (sid,)).fetchone()
    assert row["scorer_version"] == "generate=" + G.SCORER_VERSION
    assert row["judge_prompt_sha"] == "generate=" + G.rubric_sha()
    assert row["judge_id"] == "km-verify=claude-opus-5-5"
    n = conn.execute("SELECT count(*) FROM item_results WHERE scoring_id=?", (sid,)).fetchone()[0]
    assert n == len(pack.items)
    canary = conn.execute(
        "SELECT value, n FROM run_metrics WHERE scoring_id=? AND metric='_judge_canary'", (sid,)
    ).fetchone()
    assert canary["value"] == 1.0 and canary["n"] >= 40
    # the real scorer's own count and kinds, as stored: everything was judged
    head = scoring_header(conn, sid)["judge_canary"]["generate"]
    assert (head["unanswered"], head["asked"], head["reliable"]) == (0, canary["n"], True)
    assert suite_results(conn, sid, "generate")["units"]["all"] == {"judged": n, "total": n}
    # re-scoring hits the judgement cache for answers; canaries always bypass it
    before = len(fj.posts)
    score_run(conn, "r1", "generate", pack, G.GenerateScorer(pack, judge=fj.client(conn)), n_resamples=100)
    assert len(fj.posts) - before == len(G.make_canaries(list(pack.items)))


def test_make_scorer_reads_the_judge_from_the_environment(monkeypatch: pytest.MonkeyPatch, stub_run) -> None:
    pack, _o, _c = stub_run
    monkeypatch.delenv("KMEVAL_JUDGE_BASE_URL", raising=False)
    assert G.make_scorer(pack).judge is None
    monkeypatch.setenv("KMEVAL_JUDGE_BASE_URL", "http://judge.invalid/v1")
    monkeypatch.setenv("KMEVAL_JUDGE_API_KEY", "k")
    monkeypatch.delenv("KMEVAL_DB", raising=False)
    s = G.make_scorer(pack)
    assert s.judge is not None and s.judge.alias == "km-verify"
