"""Results / items / item-detail routes against a DB scored by the real scoring core."""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from kmeval.packs import Deviation, JudgeSpec, Manifest
from kmeval.registry import SUITES
from kmeval.scoring import META_CANARY
from tests.test_api_common import Env, build_env, seed_scored
from tests.test_scoring_core_driver import N_UNITS

D1 = Deviation(id="D1", title="Temperature 0", production="0.2", kmeval="0", reason="determinism")
JUDGE = JudgeSpec(model="claude-opus-5-5", prompt_sha256="p" * 64, rubric_sha256="r" * 64,
                  locality="external API — owner exception R-139-2")  # fmt: skip


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[Env]:
    e = build_env(tmp_path)
    yield e
    e.client.close()


def _patch_manifest(env: Env, suite: str, **upd: object) -> None:
    p = env.tmp / "packs" / f"{suite}-trivial" / "MANIFEST.json"
    m = Manifest.model_validate_json(p.read_text())
    p.write_text(m.model_copy(update=upd).model_dump_json())


def test_results_contract_shape(env: Env) -> None:
    _patch_manifest(env, "extract", deviations=[D1], judge=JUDGE)
    conn = env.conn()
    sid = seed_scored(conn, "r1", suites=("extract", "generate", "adjudication"), think_on=["x-en"])
    d9 = {"id": "D9", "title": "Window", "key": None, "production": "65535", "kmeval": "32768", "reason": "r"}
    ra = {"id": "RUN-ANYWAY", "suite": "generate"}
    conn.execute("UPDATE runs SET deviations = ? WHERE id = 'r1'", (json.dumps([d9, ra]),))
    # a reserved _disq row (as score_run writes for a fired critical) must surface in disqualifiers only
    conn.execute(
        "INSERT INTO run_metrics VALUES (?, 'extract', 'all', '_disq:X-JSON', 2, NULL, NULL, 2)", (sid,)
    )
    r = env.client.get("/api/runs/r1/results")
    assert r.status_code == 200, r.text
    out = r.json()
    assert set(out) == {"scoring", "suites"}
    sc = out["scoring"]
    assert set(sc) == {"id", "judge_id", "judge_locality", "scorer_version", "judge_canary", "judge_drift"}
    assert sc["id"] == sid and sc["judge_locality"] == JUDGE.locality
    assert (
        sc["scorer_version"] == "extract=fake-extract;generate=fake-generate;adjudication=fake-adjudication"
    )
    assert set(sc["judge_canary"]["extract"]) == {
        "acc", "lo", "hi", "n", "reliable", "unanswered", "asked", "short_kinds",
    }  # fmt: skip
    assert set(out["suites"]) == {"extract", "generate", "adjudication"}
    ex = out["suites"]["extract"]
    assert set(ex) == {"headline", "disqualifiers", "metrics", "issues", "trust", "deviations", "units"}
    assert ex["units"]["all"] == {"judged": 3 * N_UNITS, "total": 3 * N_UNITS}
    assert out["suites"]["adjudication"]["units"] is None  # no judge
    assert set(ex["headline"]) >= {"value", "ci_lo", "ci_hi"}
    assert ex["disqualifiers"] == ["X-JSON"]
    assert not any(k.startswith("_") for k in ex["metrics"]) and META_CANARY not in ex["metrics"]
    assert set(ex["metrics"]) <= {m.id for m in SUITES["extract"].metrics}
    cell = ex["metrics"]["extraction_quality"]["all"]
    assert set(cell) == {"value", "ci_lo", "ci_hi", "n"} and cell["n"] == 3 * N_UNITS
    [think] = [i for i in ex["issues"] if i["issue_id"] == "X-THINK"]
    assert set(think) == {"issue_id", "severity", "count", "rates", "examples"}
    assert ex["trust"] == {"en": "synthetic", "ru": "synthetic", "zh": "synthetic"}
    assert ex["deviations"] == [D1.model_dump(mode="json"), d9]
    assert out["suites"]["generate"]["deviations"] == [d9, ra]
    adj = out["suites"]["adjudication"]["trust"]
    assert set(adj) <= {"en", "ru", "zh"} and adj  # from PairRec.trust of the non-canary pairs
    assert env.client.get(f"/api/runs/r1/results?scoring={sid}").json() == out
    assert env.client.get("/api/runs/r1/results?scoring=nope").status_code == 404
    seed_scored(conn, "r2")
    other = conn.execute("SELECT id FROM scorings WHERE run_id = 'r2'").fetchone()[0]
    assert env.client.get(f"/api/runs/r1/results?scoring={other}").status_code == 404  # not r1's


def test_results_unscored_404(env: Env) -> None:
    from tests.test_scoring_core_driver import make_run

    make_run(env.conn(), "u1")
    assert env.client.get("/api/runs/u1/results").status_code == 404
    assert env.client.get("/api/runs/none/results").status_code == 404


def test_trust_mixed_and_human_gold(tmp_path: Path) -> None:
    e = build_env(tmp_path)
    p = e.tmp / "packs" / "adjudication-trivial"
    lines = (p / "items.jsonl").read_text().splitlines()
    recs = [json.loads(x) for x in lines]
    for rec in recs:
        for k, pair in enumerate(rec["pairs"]):
            pair["trust"] = (
                "human-gold" if rec["language"] == "en" else ("silver" if k == 0 else "human-gold")
            )
    raw = ("\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in recs) + "\n").encode()
    import hashlib

    (p / "items.jsonl").write_bytes(raw)
    _patch = Manifest.model_validate_json((p / "MANIFEST.json").read_text())
    (p / "MANIFEST.json").write_text(
        _patch.model_copy(update={"items_sha256": hashlib.sha256(raw).hexdigest()}).model_dump_json()
    )
    from kmeval.api.routes_results import trust_of
    from kmeval.packs import Pack

    t = trust_of("adjudication", Pack(p))
    assert t["en"] == "human-gold"
    multi = {r["language"] for r in recs if len(r["pairs"]) > 1 and not r.get("canary")}
    for lang in multi - {"en"}:
        assert t[lang] == "mixed"
    assert trust_of("extract", None) == {}
    # the MANIFEST's trust map wins over the derived tiers (review finding 15)
    _patch2 = Manifest.model_validate_json((p / "MANIFEST.json").read_text())
    (p / "MANIFEST.json").write_text(_patch2.model_copy(update={"trust": {"en": "silver"}}).model_dump_json())
    assert trust_of("adjudication", Pack(p))["en"] == "silver"
    gen = e.tmp / "packs" / "generate-trivial"
    assert set(trust_of("generate", Pack(gen)).values()) == {"synthetic"}  # synthetic-topic items


def test_items_list_and_filters(env: Env) -> None:
    seed_scored(env.conn(), "r1", think_on=["x-ru"])
    c = env.client

    def get(q: str) -> dict:
        r = c.get(f"/api/runs/r1/items?suite=extract{q}")
        assert r.status_code == 200, r.text
        return r.json()

    p1 = get("")
    assert set(p1) == {"items", "total", "page", "page_size"}
    assert (p1["total"], p1["page"], p1["page_size"], len(p1["items"])) == (3 * N_UNITS, 1, 25, 25)
    rows = p1["items"]
    assert set(rows[0]) == {"unit_id", "item_id", "language", "topic", "family", "score", "issues"}
    assert [r["unit_id"] for r in rows] == sorted(r["unit_id"] for r in rows)
    big = get("&page_size=50&page=2")
    assert len(big["items"]) == 3 * N_UNITS - 50 and big["page"] == 2 and big["page_size"] == 50
    assert get("&page=3")["items"] == get("&page=1&page_size=200")["items"][50:75]
    assert get("&page=9")["items"] == [] and get("&page=9")["total"] == 3 * N_UNITS
    ru = get("&language=ru&page_size=200")
    assert ru["total"] == N_UNITS and {r["language"] for r in ru["items"]} == {"ru"}
    th = get("&issue=X-THINK")
    assert [r["unit_id"] for r in th["items"]] == ["x-ru#00"] and th["items"][0]["issues"] == ["X-THINK"]
    assert th["total"] == 1
    assert get("&topic=nope") == {"items": [], "total": 0, "page": 1, "page_size": 25}
    assert c.get("/api/runs/r1/items?suite=extract&page_size=201").status_code == 422
    assert c.get("/api/runs/r1/items?suite=extract&page_size=0").status_code == 422
    assert c.get("/api/runs/r1/items").status_code == 422  # suite is required
    assert c.get("/api/runs/r1/items?suite=extract&page=0").status_code == 422


def test_item_detail(env: Env) -> None:
    conn = env.conn()
    seed_scored(conn, "r1")
    conn.execute(
        "INSERT INTO calls (run_id, suite, item_id, step, seq, alias, request, response, prompt_tokens,"
        " completion_tokens, finish_reason, started_at, superseded)"
        " VALUES ('r1', 'extract', 'x-en', 'extract-repair', 1, 'km-extract', '{\"m\": 1}', NULL, 5, 6,"
        " 'stop', 2, 0),"
        " ('r1', 'extract', 'x-en', 'extract', 0, 'km-extract', '{}', NULL, 1, 1, 'stop', 0, 1)"
    )
    r = env.client.get("/api/runs/r1/items/extract/x-en%2303")
    assert r.status_code == 200, r.text
    d = r.json()
    assert set(d) == {"input", "calls", "delivered", "judge", "metrics", "score"}
    assert d["input"]["item_id"] == "x-en" and d["input"]["chunks"]
    assert [(x["step"], x["seq"]) for x in d["calls"]] == [
        ("extract", 0),
        ("extract-repair", 1),
    ]  # no superseded
    assert set(d["calls"][0]) == {"step", "seq", "request", "response", "usage", "finish_reason"}
    assert d["calls"][1]["request"] == {"m": 1} and d["calls"][1]["usage"]["completion_tokens"] == 6
    assert set(d["delivered"]) == {"scores", "bad"} and d["judge"] in ({"label": "S"}, {"label": "U"})
    assert "recall" in d["metrics"] and isinstance(d["score"], float)
    assert env.client.get("/api/runs/r1/items/extract/nope").status_code == 404


def test_item_detail_pack_uninstalled(env: Env) -> None:
    seed_scored(env.conn(), "r1")
    shutil.rmtree(env.tmp / "packs" / "extract-trivial")
    d = env.client.get("/api/runs/r1/items/extract/x-en%2300").json()
    assert d["input"] == {}
    res = env.client.get("/api/runs/r1/results").json()
    assert res["suites"]["extract"]["trust"] == {} and res["scoring"]["judge_locality"] is None
