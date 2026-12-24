"""kmeval.scoring.core: the suite-agnostic driver, against a FAKE suite scorer."""

from __future__ import annotations

import json
import shutil
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from kmeval import db
from kmeval.issues import DetectorContext, Hit
from kmeval.issues import engine as eng
from kmeval.judge import judge_canary_accuracy
from kmeval.packs import Manifest, Pack
from kmeval.scoring import (
    META_CANARY_UNANSWERED,
    JudgeInfo,
    UnitResult,
    calibration_of,
    current_scoring,
    rescore,
    score_run,
    scoring_header,
    suite_results,
)
from kmeval.stats import aggregate_by_language, mean_or_none

PACKS = Path(__file__).parent / "packs"
N_UNITS = 20  # units per pack item
JUDGE = "km-verify=anthropic/claude-opus-5-5"
FAST: dict[str, Any] = {"n_resamples": 1000, "ci_resamples": 100}

HEADLINE = {"extract": "extraction_quality", "generate": "answer_quality", "adjudication": "utility"}
RECALL = {"extract": "keyfact_recall", "generate": "completeness", "adjudication": "merge_recall"}


class FakeScorer:
    """Per item: output ``{"scores": [...N_UNITS], "bad": [unit idx]}``; a failed item scores 0."""

    def __init__(
        self,
        suite: str = "extract",
        version: str = "fake-1",
        judge_id: str | None = JUDGE,
        canary: Sequence[bool] | None = (True,) * 40,
        prompt_sha: str = "j" * 64,
        extra_metric: str | None = None,
        headline_bias: float = 0.0,
        duplicate: bool = False,
        scale: float = 1.0,
        unanswered: dict[str, tuple[int, int]] | None = None,
        unjudged: Sequence[str] = (),
    ) -> None:
        self.unjudged = frozenset(unjudged)  # unit ids the judge gave no judgement on (score None)
        self.scale = scale  # 100.0 = score100 display units (API-CONTRACT v1.1 C2)
        self.suite = suite
        self.scorer_version = version
        self._ji = JudgeInfo(judge_id, prompt_sha, canary, canary_unanswered=unanswered)
        self.extra_metric = extra_metric
        self.headline_bias = headline_bias
        self.duplicate = duplicate

    def units(
        self, pack: Pack, item_outputs: Mapping[str, Any], calls: Sequence[Mapping[str, Any]]
    ) -> list[UnitResult]:
        out: list[UnitResult] = []
        for it in pack.items:
            o = item_outputs.get(it.item_id)
            scores = o["scores"] if o else [0.0] * N_UNITS
            bad = set(o.get("bad", [])) if o else set()
            for k, s in enumerate(scores):
                uid = f"{it.item_id}#{0 if self.duplicate else k:02d}"
                out.append(
                    UnitResult(
                        unit_id=uid,
                        item_id=it.item_id,
                        language=it.language,
                        topic=getattr(it, "topic", None),
                        family=getattr(it, "family", None),
                        metrics={
                            "recall": s,
                            RECALL[self.suite]: s,
                            "trunc": 1.0 if s == 0 else 0.0,
                            "bad": int(k in bad),
                        },
                        judge={"label": "S" if s > 0.5 else "U"},
                        score=None if uid in self.unjudged else s * self.scale,
                    )
                )
        return out

    def aggregate(self, units: Sequence[UnitResult]) -> dict[str, dict[str, float | None]]:
        def lang(u: UnitResult) -> str:
            return u.language

        def mean_of(key: str):
            return lambda us: mean_or_none(u.metrics[key] for u in us)

        out = {
            HEADLINE[self.suite]: aggregate_by_language(
                units,
                lang,
                lambda us: mean_or_none(u.score + self.headline_bias for u in us if u.score is not None),
            ),
            RECALL[self.suite]: aggregate_by_language(units, lang, mean_of("recall")),
        }
        if self.suite == "extract":
            out["truncation_rate"] = aggregate_by_language(units, lang, mean_of("trunc"))
        if self.extra_metric:
            out[self.extra_metric] = aggregate_by_language(units, lang, mean_of("recall"))
        return out

    def judge_info(self) -> JudgeInfo:
        return self._ji


def pack(suite: str = "extract", calibration: dict[str, Any] | None = None, tmp: Path | None = None) -> Pack:
    src = PACKS / f"{suite}-trivial"
    if calibration is None:
        return Pack(src)
    assert tmp is not None
    dst = tmp / f"{suite}-cal"
    if not dst.exists():
        shutil.copytree(src, dst)
    m = Manifest.model_validate_json((dst / "MANIFEST.json").read_text())
    m = m.model_copy(update={"calibration": calibration})
    (dst / "MANIFEST.json").write_text(m.model_dump_json(indent=2))
    return Pack(dst)


def scores_for(item: str, shift: float = 0.0, seed: int = 0) -> list[float]:
    base = [((k * 37 + len(item) * 11 + seed * 7) % 100) / 125.0 for k in range(N_UNITS)]
    return [min(1.0, max(0.0, b + shift)) for b in base]


def make_run(
    conn: sqlite3.Connection,
    run_id: str,
    *,
    suites: Sequence[str] = ("extract",),
    shift: float = 0.0,
    km_sha: str = "k1",
    pack_ids: dict[str, str] | None = None,
    failed: Sequence[str] = (),
    bad: Mapping[str, list[int]] | None = None,
    think_on: Sequence[str] = (),
    preflight: dict[str, Any] | None = None,
    name: str | None = None,
    n_units: int = N_UNITS,
    lang_shift: Mapping[str, float] | None = None,
) -> None:
    pids = pack_ids or {s: Pack(PACKS / f"{s}-trivial").manifest.pack_id for s in suites}
    conn.execute(
        "INSERT INTO runs (id, created_at, status, model_name, quantization, endpoint_url, candidate_model,"
        " suites, pack_ids, km_sha, preflight, name) VALUES (?, ?, 'complete', ?, 'fp8', 'http://c', 'cand',"
        " ?, ?, ?, ?, ?)",
        (run_id, 1.0, f"model-{run_id}", json.dumps(list(suites)), json.dumps(pids), km_sha,
         json.dumps(preflight) if preflight else None, name),
    )  # fmt: skip
    for s in suites:
        for it in Pack(PACKS / f"{s}-trivial").items:
            if it.item_id in failed:
                conn.execute(
                    "INSERT INTO item_status VALUES (?, ?, ?, 'failed', NULL, 'boom', 1.0)",
                    (run_id, s, it.item_id),
                )
                continue
            sh = shift + (lang_shift or {}).get(it.language, 0.0)
            out = {"scores": scores_for(it.item_id, sh)[:n_units], "bad": (bad or {}).get(it.item_id, [])}
            conn.execute(
                "INSERT INTO item_status VALUES (?, ?, ?, 'done', ?, NULL, 1.0)",
                (run_id, s, it.item_id, json.dumps(out)),
            )
            step = {"extract": "extract", "generate": "keywords", "adjudication": "adj-merge"}[s]
            rt = 50 if it.item_id in think_on else 0
            conn.execute(
                "INSERT INTO calls (run_id, suite, item_id, step, seq, alias, request, response,"
                " reasoning_tokens, finish_reason, started_at)"
                " VALUES (?, ?, ?, ?, 0, 'a', '{}', ?, ?, 'stop', 1.0)",
                (run_id, s, it.item_id, step, json.dumps({"choices": [{"message": {"content": "{}"}}]}), rt),
            )


@pytest.fixture()
def conn(tmp_path: Path) -> sqlite3.Connection:
    return db.connect(tmp_path / "k.db")


@pytest.fixture()
def restore_registry() -> Iterator[None]:
    saved = dict(eng._REGISTRY)
    yield
    eng._REGISTRY.clear()
    eng._REGISTRY.update(saved)


def register_bad_detector(issue: str = "X-JSON") -> None:
    """Install a test detector for ``issue`` OVER whatever is registered (suite detectors register at
    import, so ``@detector`` would refuse); use with the ``restore_registry`` fixture."""

    def _bad(ctx: DetectorContext) -> list[Hit]:
        return [Hit(unit_id=u.unit_id) for u in ctx.units if u.metrics.get("bad")]

    eng._REGISTRY[issue] = eng.DetectorDef(issue, _bad, True, eng.suites_for_issue(issue))


def test_score_run_writes_everything(conn: sqlite3.Connection) -> None:
    make_run(conn, "r1", think_on=["x-ru"], failed=["x-zh"])
    sid = score_run(conn, "r1", "extract", pack(), FakeScorer(), **FAST)
    row = conn.execute("SELECT * FROM scorings WHERE id = ?", (sid,)).fetchone()
    assert row["current"] == 1 and row["judge_id"] == JUDGE
    assert row["scorer_version"] == "extract=fake-1" and row["judge_prompt_sha"] == "extract=" + "j" * 64
    n = conn.execute("SELECT count(*) FROM item_results WHERE scoring_id = ?", (sid,)).fetchone()[0]
    assert n == 3 * N_UNITS
    zh = conn.execute(
        "SELECT max(score) FROM item_results WHERE scoring_id = ? AND language = 'zh'", (sid,)
    ).fetchone()[0]
    assert zh == 0.0  # the failed item still has its units, scored 0
    res = suite_results(conn, sid, "extract")
    assert set(res) == {"headline", "disqualifiers", "metrics", "issues", "units"}
    assert res["units"]["ru"] == {"judged": N_UNITS, "total": N_UNITS}
    assert res["units"]["all"] == {"judged": 3 * N_UNITS, "total": 3 * N_UNITS}
    h = res["metrics"]["extraction_quality"]
    assert set(h) == {"en", "ru", "zh", "all"}
    for lang in ("en", "ru", "all"):
        c = h[lang]
        assert c["ci_lo"] <= c["value"] <= c["ci_hi"]
        assert c["n"] == (N_UNITS if lang != "all" else 3 * N_UNITS)
    assert res["headline"]["value"] == h["all"]["value"] and "mdd" not in res["headline"]
    tr = res["metrics"]["truncation_rate"]["zh"]
    assert tr["value"] == 1.0 and tr["ci_lo"] == 1.0
    assert [i["issue_id"] for i in res["issues"]] == ["X-THINK", "X-LANGGAP"]  # zh collapsed (failed)
    assert res["issues"][1]["rates"]["zh"] == 1 / N_UNITS and res["issues"][1]["examples"] == []
    assert res["issues"][0]["examples"] == ["x-ru#00"] and res["issues"][0]["severity"] == "major"
    assert res["disqualifiers"] == []
    hdr = scoring_header(conn, sid)
    assert hdr["judge_canary"]["extract"]["reliable"] is True and hdr["judge_canary"]["extract"]["n"] == 40


def test_rescoring_keeps_old_and_is_deterministic(conn: sqlite3.Connection) -> None:
    make_run(conn, "r1", think_on=["x-en"])
    s1 = score_run(conn, "r1", "extract", pack(), FakeScorer(), **FAST)
    s2 = score_run(conn, "r1", "extract", pack(), FakeScorer(), **FAST)
    assert s1 != s2 and current_scoring(conn, "r1") == s2
    cur = dict(conn.execute("SELECT id, current FROM scorings").fetchall())
    assert cur == {s1: 0, s2: 1}

    def dump(sid: str) -> list[tuple[Any, ...]]:
        rows = []
        for t, cols in (
            ("item_results", "suite, unit_id, item_id, language, topic, family, metrics, judge, score"),
            ("run_metrics", "suite, language, metric, value, ci_lo, ci_hi, n"),
            ("issues", "suite, issue_id, severity, count, rates, examples"),
        ):
            rows += [
                tuple(r)
                for r in conn.execute(f"SELECT {cols} FROM {t} WHERE scoring_id = ? ORDER BY 1, 2, 3", (sid,))
            ]
        return rows

    assert dump(s1) == dump(s2) and dump(s1)


def test_append_suite_and_rescore(conn: sqlite3.Connection) -> None:
    make_run(conn, "r1", suites=("extract", "generate"))
    sid = score_run(conn, "r1", "extract", pack(), FakeScorer(), **FAST)
    score_run(conn, "r1", "generate", pack("generate"), FakeScorer("generate", "fake-g", prompt_sha="g" * 64),
              scoring_id=sid, **FAST)  # fmt: skip
    row = conn.execute("SELECT * FROM scorings WHERE id = ?", (sid,)).fetchone()
    assert row["scorer_version"] == "extract=fake-1;generate=fake-g"
    assert row["judge_prompt_sha"] == f"extract={'j' * 64};generate={'g' * 64}"
    with pytest.raises(ValueError, match="already holds"):
        score_run(conn, "r1", "generate", pack("generate"), FakeScorer("generate"), scoring_id=sid, **FAST)
    with pytest.raises(ValueError, match="judge id"):
        make_run(conn, "r2", suites=("extract", "generate"))
        s = score_run(conn, "r2", "extract", pack(), FakeScorer(), **FAST)
        score_run(conn, "r2", "generate", pack("generate"), FakeScorer("generate", judge_id="other"),
                  scoring_id=s, **FAST)  # fmt: skip
    with pytest.raises(ValueError, match="not a scoring of run"):
        score_run(conn, "r2", "generate", pack("generate"), FakeScorer("generate"), scoring_id=sid, **FAST)
    new = rescore(
        conn,
        "r1",
        {
            "generate": (pack("generate"), FakeScorer("generate", "fake-g2")),
            "extract": (pack(), FakeScorer()),
        },
        **FAST,
    )
    assert current_scoring(conn, "r1") == new
    row = conn.execute("SELECT * FROM scorings WHERE id = ?", (new,)).fetchone()
    assert row["scorer_version"] == "extract=fake-1;generate=fake-g2"
    assert conn.execute("SELECT count(*) FROM scorings WHERE run_id = 'r1'").fetchone()[0] == 2


@pytest.mark.parametrize(
    ("scorer", "match"),
    [
        (FakeScorer(extra_metric="not_a_metric"), "not in the registry"),
        (FakeScorer(headline_bias=0.01), "headline"),
        (FakeScorer(duplicate=True), "duplicate unit"),
        (FakeScorer("generate"), "suite mismatch"),
    ],
)
def test_scorer_bugs_refused_and_nothing_written(
    conn: sqlite3.Connection, scorer: FakeScorer, match: str
) -> None:
    make_run(conn, "r1")
    with pytest.raises(ValueError, match=match):
        score_run(conn, "r1", "extract", pack(), scorer, **FAST)
    for t in ("scorings", "item_results", "run_metrics", "issues"):
        assert conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] == 0


def test_calibration_and_disqualifiers_persisted(
    conn: sqlite3.Connection, tmp_path: Path, restore_registry: None
) -> None:
    register_bad_detector()
    cal = {"noise_floor": {"all": 0.02, "en": {"value": 0.03, "lo": 0.01, "hi": 0.05}}, "mdd": 0.05}
    make_run(conn, "r1", bad={"x-en": [1, 2]})
    sid = score_run(conn, "r1", "extract", pack(calibration=cal, tmp=tmp_path), FakeScorer(), **FAST)
    res = suite_results(conn, sid, "extract")
    assert res["disqualifiers"] == ["X-JSON"]
    assert res["headline"]["noise_floor"] == 0.02 and res["headline"]["mdd"] == 0.05
    assert calibration_of(conn, sid, "extract") == {
        "noise_floor": {"all": 0.02, "en": 0.03},
        "mdd": {"all": 0.05},
    }
    xj = next(i for i in res["issues"] if i["issue_id"] == "X-JSON")
    assert xj["count"] == 2 and xj["severity"] == "critical" and xj["examples"] == ["x-en#01", "x-en#02"]
    assert all(not m.startswith("_") for m in res["metrics"])


def test_headline_marks_a_provisional_noise_floor(
    conn: sqlite3.Connection, tmp_path: Path, restore_registry: None
) -> None:
    register_bad_detector()
    for run, extra in (("r1", {}), ("r2", {"noise_floor_provisional": True})):
        make_run(conn, run)
        cal = {"noise_floor": {"all": 0.02}, **extra}
        sid = score_run(conn, run, "extract", pack(calibration=cal, tmp=tmp_path / run), FakeScorer(), **FAST)
        headline = suite_results(conn, sid, "extract")["headline"]
        assert headline.get("noise_floor_provisional") is (True if extra else None)


def test_no_canary_and_s_feature(conn: sqlite3.Connection) -> None:
    make_run(conn, "r1", preflight={"checks": [{"id": "schema", "status": "fail", "blocks": ["extract"]}]})
    sid = score_run(conn, "r1", "extract", pack(), FakeScorer(canary=None, judge_id=None), **FAST)
    assert scoring_header(conn, sid)["judge_canary"] == {}
    res = suite_results(conn, sid, "extract")
    assert [i["issue_id"] for i in res["issues"]] == ["S-FEATURE"]


# ---------------------------------------------------------------------- canaries without a judgement


def _canary_row(conn: sqlite3.Connection, right: int, unanswered: Any) -> dict[str, Any]:
    make_run(conn, "r1")
    sc = FakeScorer(canary=[True] * right, unanswered=unanswered)
    sid = score_run(conn, "r1", "extract", pack(), sc, **FAST)
    return scoring_header(conn, sid)["judge_canary"]["extract"]


@pytest.mark.parametrize(
    ("unanswered", "reliable", "short"),
    [
        ({"a": (9, 20), "b": (8, 20)}, False, []),  # 17 of 40 refused: the review's M1
        ({"a": (1, 20), "b": (0, 20)}, True, []),  # 1 of 40
        ({"a": (4, 20), "b": (0, 20)}, True, []),  # exactly 90 % judged
        ({"a": (5, 20), "b": (0, 20)}, False, []),
        # 36 of 40 judged: only the per-kind rule sees that one kind was never answered
        ({"gone": (4, 4), **{f"k{i}": (0, 4) for i in range(9)}}, False, ["gone"]),
        ({"half": (2, 4), **{f"k{i}": (0, 4) for i in range(9)}}, True, []),
        ({"a": (0, 40)}, True, []),
    ],
)
def test_unanswered_canaries_decide_reliability(
    conn: sqlite3.Connection,
    unanswered: dict[str, tuple[int, int]],
    reliable: bool,
    short: list[str],
) -> None:
    """Every JUDGED canary is right, and the Wilson bound passes in every case: only the share decides."""
    missing = sum(m for m, _ in unanswered.values())
    c = _canary_row(conn, 40 - missing, unanswered)
    assert c["lo"] >= 0.85 and c["acc"] == 1.0
    assert (c["reliable"], c["unanswered"], c["asked"], c["short_kinds"]) == (reliable, missing, 40, short)
    # the pure result a fresh scoring returns says the same as the stored rows
    assert judge_canary_accuracy([True] * (40 - missing), unanswered)[-1] is reliable


@pytest.mark.parametrize(("right", "wrong", "reliable"), [(40, 0, True), (23, 17, False), (23, 0, True)])
def test_a_scoring_without_the_count_reads_as_before(
    conn: sqlite3.Connection, right: int, wrong: int, reliable: bool
) -> None:
    """Stored before the count existed: no row, the accuracy alone decides (unanswered = wrong then)."""
    make_run(conn, "r1")
    sc = FakeScorer(canary=[True] * right + [False] * wrong)
    sid = score_run(conn, "r1", "extract", pack(), sc, **FAST)
    rows = conn.execute("SELECT metric FROM run_metrics WHERE scoring_id = ?", (sid,)).fetchall()
    assert not [r for r in rows if r["metric"].startswith(META_CANARY_UNANSWERED)]
    c = scoring_header(conn, sid)["judge_canary"]["extract"]
    assert (c["reliable"], c["unanswered"], c["asked"], c["short_kinds"]) == (reliable, None, None, [])


def test_a_scorer_cannot_write_the_canary_count_rows(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_run(conn, "r1")
    row = ("all", f"{META_CANARY_UNANSWERED}:x", 0.0, None, None, 4)
    monkeypatch.setattr(FakeScorer, "reserved_rows", lambda self, *a, **k: [row], raising=False)
    with pytest.raises(ValueError, match="driver's own"):
        score_run(conn, "r1", "extract", pack(), FakeScorer(), **FAST)
