"""Runs routes: create (key handling, pack choice), list, detail, progress, control, save, delete, rescore."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from kmeval.api.app import create_app
from kmeval.packs import Manifest, SuiteFingerprint
from tests.test_api_common import RUN_BODY, Env, build_env, seed_scored

SECRET = "sk-THIS-IS-THE-SECRET-KEY-0123456789"
SUMMARY_KEYS = {
    "id", "created_at", "status", "model_name", "quantization", "candidate_model", "suites", "pack_ids",
    "km_sha", "saved", "name", "description", "headline",
}  # fmt: skip


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[Env]:
    e = build_env(tmp_path)
    yield e
    e.client.close()


def _create(env: Env, **kw: Any) -> str:
    r = env.client.post("/api/runs", json={**RUN_BODY, "api_key": SECRET, **kw})
    assert r.status_code == 201, r.text
    assert set(r.json()) == {"id"}
    return r.json()["id"]


def _db_dump(env: Env) -> str:
    conn = env.conn()
    out = []
    for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        out += [json.dumps([str(v) for v in tuple(r)]) for r in conn.execute(f"SELECT * FROM {t}")]
    return "\n".join(out)


def test_create_writes_key_file_and_never_echoes_it(env: Env) -> None:
    rid = _create(env, suites=["extract", "adjudication"], concurrency=4)
    row = env.conn().execute("SELECT * FROM runs WHERE id = ?", (rid,)).fetchone()
    assert row["status"] == "queued" and row["key_ref"] == f"{rid}.key" and row["concurrency"] == 4
    assert json.loads(row["pack_ids"]) == {
        "extract": "kmeval-extract-trivial",
        "adjudication": "kmeval-adjudication-trivial",
    }
    assert row["km_sha"] == "trivial"
    kf = env.tmp / "keys" / f"{rid}.key"
    assert kf.read_text() == SECRET
    assert stat.S_IMODE(os.stat(kf).st_mode) == 0o600
    assert SECRET not in _db_dump(env)
    for url in ("/api/runs", f"/api/runs/{rid}", f"/api/runs/{rid}/progress"):
        r = env.client.get(url)
        assert r.status_code == 200 and SECRET not in r.text, url
    # a validation failure must not echo the body (FastAPI's default 422 does)
    bad = env.client.post("/api/runs", json={**RUN_BODY, "api_key": SECRET, "suites": "extract"})
    assert bad.status_code == 422 and SECRET not in bad.text
    bad2 = env.client.post("/api/runs", json={**RUN_BODY, "api_key": SECRET, "suites": ["nope"]})
    assert bad2.status_code == 422 and SECRET not in bad2.text
    bad3 = env.client.post("/api/runs", json={**RUN_BODY, "api_key": SECRET, "surprise": 1})
    assert bad3.status_code == 422 and SECRET not in bad3.text
    assert sorted(p.name for p in (env.tmp / "keys").iterdir()) == [f"{rid}.key"]  # no stray key files


def test_create_validation(env: Env) -> None:
    c = env.client
    assert c.post("/api/runs", json={**RUN_BODY, "suites": []}).status_code == 422
    assert c.post("/api/runs", json={**RUN_BODY, "suites": ["bogus"]}).status_code == 422
    r = c.post("/api/runs", json={**RUN_BODY, "pack_ids": {"extract": "missing"}})
    assert r.status_code == 422 and "not installed" in r.json()["detail"]
    r = c.post("/api/runs", json={**RUN_BODY, "pack_ids": {"extract": "kmeval-generate-trivial"}})
    assert r.status_code == 422 and "not extract" in r.json()["detail"]
    r = c.post("/api/runs", json={**RUN_BODY, "pack_ids": {"generate": "kmeval-generate-trivial"}})
    assert r.status_code == 422
    rid = _create(env, api_key="")  # no key -> no key file
    assert env.conn().execute("SELECT key_ref FROM runs WHERE id = ?", (rid,)).fetchone()[0] is None


def test_create_picks_newest_pack_and_refuses_mixed_km_sha(env: Env) -> None:
    import shutil

    src = env.tmp / "packs" / "extract-trivial"
    dst = env.tmp / "packs" / "extract-v2"
    shutil.copytree(src, dst)
    m = Manifest.model_validate_json((dst / "MANIFEST.json").read_text())
    m = m.model_copy(update={"pack_id": "kmeval-extract-v2", "version": 2, "km_sha": "other"})
    (dst / "MANIFEST.json").write_text(m.model_dump_json())
    rid = _create(env)
    row = env.conn().execute("SELECT pack_ids, km_sha FROM runs WHERE id = ?", (rid,)).fetchone()
    assert json.loads(row["pack_ids"]) == {"extract": "kmeval-extract-v2"} and row["km_sha"] == "other"
    r = env.client.post("/api/runs", json={**RUN_BODY, "suites": ["extract", "generate"]})
    said = r.json()["detail"]
    # the suite without a pack of today is named, not the one that has one
    assert r.status_code == 422 and said.startswith("km-generate has no pack for the AgentKM on this server")
    assert "km-extract" not in said and "Untick km-generate" in said
    rid2 = _create(env, pack_ids={"extract": "kmeval-extract-trivial"})
    assert json.loads(
        env.conn().execute("SELECT pack_ids FROM runs WHERE id = ?", (rid2,)).fetchone()[0]
    ) == {"extract": "kmeval-extract-trivial"}


def test_create_records_preflight_deviations(env: Env) -> None:
    d9 = {"id": "D9", "title": "Context-window override", "key": "[extraction].context_window_tokens",
          "production": "65535", "kmeval": "32768", "reason": "small window"}  # fmt: skip
    pf = {"root": "x", "max_model_len": 32768, "checks": [], "proposed_deviations": [d9]}
    rid = _create(env, preflight=pf)
    d = env.client.get(f"/api/runs/{rid}").json()
    # stored as THE canonical preflight record; the PROPOSED D9 is not copied into the run's deviations (the
    # daemon writes the APPLIED per-run rows when it prepares the run: one D9 record, review finding 8)
    assert d["preflight"] == pf and d["deviations"] == []
    with_width = {**pf, "item_width": 2, "ui_only": "dropped"}
    rid_w = _create(env, preflight=with_width)
    got = env.client.get(f"/api/runs/{rid_w}").json()["preflight"]
    assert got == {**pf, "item_width": 2}
    assert (
        env.client.post("/api/runs", json={**RUN_BODY, "preflight": {**pf, "item_width": 3}}).status_code
        == 422
    )
    bad = {**pf, "proposed_deviations": [{"id": "D9"}]}
    assert env.client.post("/api/runs", json={**RUN_BODY, "preflight": bad}).status_code == 422


def test_create_run_anyway(env: Env) -> None:
    rid = _create(env, suites=["extract", "generate"], run_anyway=["generate", "extract"])
    d = env.client.get(f"/api/runs/{rid}").json()
    assert [(x["id"], x["suite"]) for x in d["deviations"]] == [
        ("RUN-ANYWAY", "extract"),
        ("RUN-ANYWAY", "generate"),
    ]
    # v1.3 (UI review B1): a readable title and reason, never a bare id
    assert d["deviations"][0]["title"] == "Ran km-extract although the preflight blocked it"
    assert "anyway" in d["deviations"][0]["reason"] and "failed:" not in d["deviations"][0]["reason"]
    fail = {"id": "json_schema", "label": "Strict json_schema honoured", "status": "fail", "detail": "no",
            "blocks": ["extract"]}  # fmt: skip
    pf = {"root": "x", "max_model_len": 65535, "checks": [fail], "proposed_deviations": []}
    rid2 = _create(env, suites=["extract"], run_anyway=["extract"], preflight=pf)
    [dev] = env.client.get(f"/api/runs/{rid2}").json()["deviations"]
    assert "(failed: Strict json_schema honoured)" in dev["reason"]
    r = env.client.post("/api/runs", json={**RUN_BODY, "run_anyway": ["generate"]})
    assert r.status_code == 422 and "not requested" in r.json()["detail"]


def test_list_detail_search(env: Env) -> None:
    conn = env.conn()
    sid = seed_scored(conn, "r1", name="Alpha")
    seed_scored(conn, "r2")
    conn.execute("UPDATE runs SET saved = 1, created_at = 5 WHERE id = 'r1'")
    rows = env.client.get("/api/runs").json()
    assert [r["id"] for r in rows] == ["r1", "r2"]
    assert set(rows[0]) == SUMMARY_KEYS
    h = rows[0]["headline"]["extract"]
    assert set(h) == {"value", "ci_lo", "ci_hi", "disqualified"} and h["ci_lo"] <= h["value"] <= h["ci_hi"]
    assert [r["id"] for r in env.client.get("/api/runs?saved=1").json()] == ["r1"]
    assert [r["id"] for r in env.client.get("/api/runs?saved=0").json()] == ["r2"]
    assert [r["id"] for r in env.client.get("/api/runs?q=alph").json()] == ["r1"]
    assert [r["id"] for r in env.client.get("/api/runs?q=model-r2").json()] == ["r2"]
    assert env.client.get("/api/runs?q=%25").json() == []  # LIKE wildcards are escaped
    assert env.client.get("/api/runs?saved=2").status_code == 422
    d = env.client.get("/api/runs/r1").json()
    assert set(d) == SUMMARY_KEYS | {"preflight", "error", "deviations", "scorings"}
    assert d["error"] is None
    assert d["scorings"] == [
        {"id": sid, "judge_id": d["scorings"][0]["judge_id"], "scorer_version": "extract=fake-extract",
         "created_at": d["scorings"][0]["created_at"], "current": True}
    ]  # fmt: skip
    assert env.client.get("/api/runs/nope").status_code == 404


def test_progress(env: Env) -> None:
    rid = _create(env, suites=["extract", "generate"])
    p = env.client.get(f"/api/runs/{rid}/progress").json()
    assert set(p) == {"status", "error", "queued_behind", "suites", "elapsed_s", "log_tail"}
    assert p["status"] == "queued" and p["elapsed_s"] == 0.0 and p["log_tail"] == [] and p["error"] is None
    assert p["queued_behind"] is None  # nothing else holds its host:port + model (v1.5)
    assert p["suites"]["extract"] == {
        "status": "pending", "stage": "preflight", "done": 0, "total": 3, "out_tokens": 0,
        "plan_tokens": 1000, "issues": {}, "eta_s": None,
    }  # fmt: skip
    conn = env.conn()
    prog = {
        "extract": {
            "status": "running",
            "stage": "generate",
            "done": 2,
            "total": 3,
            "out_tokens": 400,
            "plan_tokens": 1000,
            "issues": {"X-TRUNC": 1},
            "last_error": "HTTP 500",
        }
    }
    conn.execute(
        "UPDATE runs SET status = 'running', progress = ?, started_at = 100 WHERE id = ?",
        (json.dumps(prog), rid),
    )
    for i in range(25):
        conn.execute(
            "INSERT INTO calls (run_id, suite, item_id, step, seq, alias, request, status_code, error,"
            " finish_reason, started_at)"
            " VALUES (?, 'extract', 'x-en', 'extract', ?, 'km-extract', '{}', ?, ?, ?, 1)",
            (rid, i, 500 if i % 2 else 200, "boom" if i % 2 else None, None if i % 2 else "length"),
        )
    conn.execute(
        "INSERT INTO calls (run_id, suite, item_id, step, seq, alias, request, status_code, finish_reason,"
        " started_at) VALUES (?, 'extract', 'x-en', 'extract', 99, 'km-extract', '{}', 200, 'stop', 1)",
        (rid,),
    )
    p = env.client.get(f"/api/runs/{rid}/progress").json()
    got = dict(p["suites"]["extract"])
    live = {k: got.pop(k) for k in ("calls_done", "calls_running", "oldest_running_s", "eta_s")}
    assert got.pop("calls_uncounted") == 0  # answered calls whose serve gave no token count
    assert got == prog["extract"] and p["elapsed_s"] > 0
    # live per-call counters: no call has ended; 12 errored, 14 still in flight; no ETA without a start mark
    assert live["calls_done"] == 0 and live["calls_running"] == 14 and live["oldest_running_s"] > 0
    assert live["eta_s"] is None
    assert len(p["log_tail"]) == 20 and p["log_tail"][-1].startswith(
        "extract x-en extract#24: finish_reason=length"
    )
    assert p["log_tail"][-2] == "extract x-en extract#23: error HTTP 500: boom"
    assert not any("#99" in x for x in p["log_tail"])  # a clean stop is not an anomaly
    # review finding 7: native_finish is compact JSON (transport.py) -> matched inside it; the adjudication
    # 1-token probe always ends on "length" by design -> never a log line
    conn.execute("DELETE FROM calls WHERE run_id = ?", (rid,))
    conn.execute(
        "INSERT INTO calls (run_id, suite, item_id, step, seq, alias, request, status_code, finish_reason,"
        " native_finish, started_at) VALUES (?, 'extract', 'x-en', 'extract', 1, 'km-extract-1', '{}', 200,"
        " 'stop', ?, 1)",
        (rid, json.dumps({"stop_reason": "repetition_detected"}, separators=(",", ":"))),
    )
    for k in range(5):
        conn.execute(
            "INSERT INTO calls (run_id, suite, item_id, step, seq, alias, request, status_code,"
            " finish_reason, started_at)"
            " VALUES (?, 'adjudication', 'b', 'adj-probe', ?, 'km-adjudication', '{}', 200, 'length', 1)",
            (rid, k),
        )
    tail = env.client.get(f"/api/runs/{rid}/progress").json()["log_tail"]
    assert len(tail) == 1 and tail[0].startswith("extract x-en extract#1: finish_reason=stop (native")
    # v1.3 (UI review M3): the runner-written run error is exposed on progress and detail
    conn.execute("UPDATE runs SET status = 'failed', error = 'prepare: boom' WHERE id = ?", (rid,))
    assert env.client.get(f"/api/runs/{rid}/progress").json()["error"] == "prepare: boom"
    assert env.client.get(f"/api/runs/{rid}").json()["error"] == "prepare: boom"


def test_control_transitions(env: Env) -> None:
    c = env.client
    rid = _create(env)

    def st() -> str:
        return env.conn().execute("SELECT status FROM runs WHERE id = ?", (rid,)).fetchone()[0]

    assert c.post(f"/api/runs/{rid}/resume").status_code == 409
    assert c.post(f"/api/runs/{rid}/pause").json() == {"id": rid, "status": "paused"} and st() == "paused"
    assert c.post(f"/api/runs/{rid}/pause").status_code == 409
    assert c.post(f"/api/runs/{rid}/resume").status_code == 200 and st() == "queued"
    env.conn().execute("UPDATE runs SET status = 'running' WHERE id = ?", (rid,))
    assert c.post(f"/api/runs/{rid}/pause").status_code == 200 and st() == "paused"
    assert c.post(f"/api/runs/{rid}/cancel").status_code == 200 and st() == "cancelled"
    assert env.conn().execute("SELECT finished_at FROM runs WHERE id = ?", (rid,)).fetchone()[0] is not None
    for verb in ("pause", "resume", "cancel"):
        r = c.post(f"/api/runs/{rid}/{verb}")
        assert r.status_code == 409 and "cancelled" in r.json()["detail"]
        assert c.post(f"/api/runs/nope/{verb}").status_code == 404


def test_save_word_limit(env: Env) -> None:
    seed_scored(env.conn(), "r1")
    c = env.client
    r = c.post("/api/runs/r1/save", json={"name": "Best", "description": " ".join(["w"] * 101)})
    assert r.status_code == 422 and r.json() == {"detail": "description is limited to 100 words"}
    assert c.post("/api/runs/r1/save", json={"name": "  ", "description": ""}).status_code == 422
    r = c.post("/api/runs/r1/save", json={"name": "Best", "description": " ".join(["w"] * 100)})
    assert r.status_code == 200 and r.json()["saved"] is True and r.json()["name"] == "Best"
    assert c.post("/api/runs/nope/save", json={"name": "x"}).status_code == 404


def test_delete_refused_while_a_runner_process_lives_and_removes_the_run_dir(tmp_path: Path) -> None:
    """Review finding 6: a paused run's worker can still be mid-item; delete waits for it, then removes the
    run directory (item scratch, logs, gateway ledger) as well as the rows and the key."""
    import subprocess
    import sys

    env = build_env(tmp_path, runs_dir=tmp_path / "runs")
    rid = _create(env)
    conn = env.conn()
    conn.execute("UPDATE runs SET status = 'paused' WHERE id = ?", (rid,))
    rdir = tmp_path / "runs" / rid
    (rdir / "items").mkdir(parents=True)
    (rdir / "items" / "scratch.jsonl").write_text("x")
    # a live process whose cmdline names kmeval.runner (the worker's pid file)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "kmeval.runner.worker"])
    try:
        (rdir / "extract.pid").write_text(f"{child.pid}\n")
        r = env.client.delete(f"/api/runs/{rid}")
        assert r.status_code == 409 and "still working" in r.json()["detail"]
        assert rdir.exists() and conn.execute("SELECT 1 FROM runs WHERE id = ?", (rid,)).fetchone()
    finally:
        child.kill()  # the PID we started
        child.wait()
    # a stale pid file (the process is gone) does not block
    assert env.client.delete(f"/api/runs/{rid}").json() == {"id": rid, "deleted": True}
    assert not rdir.exists()
    assert conn.execute("SELECT 1 FROM runs WHERE id = ?", (rid,)).fetchone() is None


def test_delete_cascades_and_removes_key(env: Env) -> None:
    rid = _create(env)
    conn = env.conn()
    conn.execute("UPDATE runs SET status = 'running' WHERE id = ?", (rid,))
    assert env.client.delete(f"/api/runs/{rid}").status_code == 409
    conn.execute("UPDATE runs SET status = 'cancelled' WHERE id = ?", (rid,))
    assert env.client.delete(f"/api/runs/{rid}").json() == {"id": rid, "deleted": True}
    assert not (env.tmp / "keys" / f"{rid}.key").exists()
    seed_scored(conn, "r1")
    assert env.client.delete("/api/runs/r1").status_code == 200
    for t in ("runs", "calls", "item_status", "scorings", "item_results", "run_metrics", "issues"):
        assert conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] == 0, t
    assert env.client.delete("/api/runs/r1").status_code == 404


def test_rescore(env: Env) -> None:
    conn = env.conn()
    s1 = seed_scored(conn, "r1", suites=("extract", "generate"))
    r = env.client.post("/api/runs/r1/rescore")
    assert r.status_code == 200, r.text
    s2 = r.json()["scoring_id"]
    assert s2 != s1
    cur = dict(conn.execute("SELECT id, current FROM scorings WHERE run_id = 'r1'").fetchall())
    assert cur == {s1: 0, s2: 1}
    assert conn.execute("SELECT scorer_version FROM scorings WHERE id = ?", (s2,)).fetchone()[0] == (
        "extract=fake-extract;generate=fake-generate"
    )
    conn.execute("UPDATE runs SET status = 'running' WHERE id = 'r1'")
    assert env.client.post("/api/runs/r1/rescore").status_code == 409


def test_rescore_with_an_unconfigured_judge_is_501(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default factory resolves kmeval.scoring.<suite>.make_scorer; extract needs the judge, so with no
    KMEVAL_JUDGE_BASE_URL its scorer is unavailable and the route answers 501 naming the hook."""
    monkeypatch.delenv("KMEVAL_JUDGE_BASE_URL", raising=False)
    from fastapi.testclient import TestClient

    from tests.test_api_common import PASSWORD

    seed_scored(env.conn(), "r1")
    c = TestClient(create_app(env.settings))  # the default factory: kmeval.scoring.<suite>.make_scorer
    assert c.post("/api/login", json={"password": PASSWORD}).status_code == 200
    r = c.post("/api/runs/r1/rescore")
    assert r.status_code == 501 and "kmeval.scoring.extract.make_scorer" in r.json()["detail"]


def test_create_test_corruption_records_deviation(env: Env) -> None:
    rid = _create(env, test_corruption="truncate-system")
    d = env.client.get(f"/api/runs/{rid}").json()
    assert [x["id"] for x in d["deviations"]] == ["T-CORRUPT"]
    assert d["deviations"][0]["kmeval"] == "truncate-system"
    assert env.client.post("/api/runs", json={**RUN_BODY, "test_corruption": "x"}).status_code == 422


def test_progress_eta_only_with_enough_items() -> None:
    from kmeval.api.routes_runs import _eta

    sp = {
        "stage": "generate",
        "status": "running",
        "total": 18,
        "done": 1,
        "done_at_start": 0,
        "gen_started_at": 0.0,
    }
    assert _eta(sp, 600.0) is None  # one item is not enough data
    sp["done"] = 2  # 2 of 18 >= 10%: 2 items in 600 s -> 16 items left -> 4800 s
    assert _eta(sp, 600.0) == 4800.0
    assert _eta({**sp, "done_at_start": 1}, 600.0) is None  # a resumed worker counts only its own items
    assert _eta({**sp, "stage": "score"}, 600.0) is None


def test_a_pack_of_another_km_pin_is_readable_but_not_runnable(tmp_path: Path) -> None:
    """The run is recorded under its pack's km sha but runs the installed tree: they must be one pin."""
    tree = tmp_path / "km-tree"
    tree.mkdir()
    e = build_env(tmp_path, km_tree=tree)
    sha = e.client.get("/api/packs").json()[0]["km_sha"]
    marker = tree / ".kmeval-pin.json"
    marker.write_text(json.dumps({"sha": "f" * 40}))
    r = e.client.post("/api/runs", json=RUN_BODY)
    assert r.status_code == 422 and "An old pack can be read, not run again" in r.json()["detail"]
    assert e.conn().execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    assert e.client.get("/api/packs/kmeval-extract-trivial").status_code == 200
    # a pack kept for this pin runs, and the run is recorded under the installed AgentKM with its fingerprint
    path = tmp_path / "packs" / "extract-trivial" / "MANIFEST.json"
    m = Manifest.model_validate_json(path.read_text())
    fp = SuiteFingerprint.of(1, {"requests": "r"})
    path.write_text(
        m.model_copy(update={"also_km_shas": ["f" * 12], "suite_fingerprint": fp}).model_dump_json()
    )
    rid = e.client.post("/api/runs", json=RUN_BODY).json()["id"]
    row = e.conn().execute("SELECT km_sha, suite_fingerprints FROM runs WHERE id = ?", (rid,)).fetchone()
    assert row["km_sha"] == "f" * 12 and json.loads(row["suite_fingerprints"]) == {"extract": fp.sha}
    marker.write_text(json.dumps({"sha": sha}))
    assert e.client.post("/api/runs", json=RUN_BODY).status_code == 201
    e.client.close()
