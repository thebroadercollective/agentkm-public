"""Registry, packs, preflight (against the stub endpoint), compare, SPA serving."""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from kmeval.packs import Manifest
from kmeval.registry import SUITES
from kmeval.testing.stub_llm import SERVED_NAME, StubServer
from tests.runner_harness import REPO
from tests.test_api_common import Env, build_env, seed_scored

SECRET = "sk-preflight-secret-987654321"


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    # OI-799: the live preflight renders its thinking switches from the frozen snapshot's reasoning table
    snap = tmp_path / "snapshot-km.toml"
    snap.write_text((REPO / "km.toml").read_text(encoding="utf-8"), "utf-8")
    monkeypatch.setenv("KMEVAL_SNAPSHOT", str(snap))
    e = build_env(tmp_path)
    yield e
    e.client.close()


def test_registry(env: Env) -> None:
    out = env.client.get("/api/registry").json()
    assert out["languages"] == ["en", "ru", "zh"]
    assert set(out["suites"]) == set(SUITES)
    ex = out["suites"]["extract"]
    assert ex["headline"] == "extraction_quality" and ex["unit"] == "chunk"
    assert {"id", "label", "group", "direction", "fmt", "help", "judge"} == set(ex["metrics"][0])
    assert {"id", "label", "severity", "help"} == set(ex["issues"][0])


def test_packs(env: Env) -> None:
    (env.tmp / "packs" / "junk").mkdir()
    (env.tmp / "packs" / "junk" / "MANIFEST.json").write_text("{not json")
    rows = env.client.get("/api/packs").json()
    assert [r["pack_id"] for r in rows] == [
        "kmeval-adjudication-trivial", "kmeval-extract-trivial", "kmeval-generate-trivial",
    ]  # fmt: skip
    assert set(rows[0]) == {
        "pack_id", "suite", "version", "km_sha", "also_km_shas", "counts", "deviations",
        "budget_output_tokens",
        "calibration",
        "judge", "installed_at", "default",
    }  # fmt: skip
    assert all(r["default"] for r in rows)
    full = env.client.get("/api/packs/kmeval-extract-trivial").json()
    assert Manifest.model_validate(full).pack_id == "kmeval-extract-trivial"
    assert env.client.get("/api/packs/nope").status_code == 404


def test_preflight_against_stub(env: Env) -> None:
    with StubServer(max_model_len=32768) as stub:
        r = env.client.post(
            "/api/preflight",
            json={"endpoint_url": stub.base_url + "/v1", "candidate_model": SERVED_NAME, "api_key": SECRET},
        )
    assert r.status_code == 200, r.text
    out = r.json()
    assert SECRET not in r.text
    assert set(out) == {
        "root", "max_model_len", "checks", "proposed_deviations", "alias", "identity_source", "reasoning",
    }  # fmt: skip
    assert out["reasoning"]["source"] == "km.common.reasoning"
    assert out["reasoning"]["aliases"]["km-generate"]["profile"] == "qwen-chat-template-budgeted"
    assert out["root"] == "Stub/Model-1B" and out["max_model_len"] == 32768
    ids = [c["id"] for c in out["checks"]]
    assert ids[0] == "models" and ids[1] == "reasoning_profile" and "json_schema" in ids and len(ids) == 9
    for c in out["checks"]:
        assert set(c) == {"id", "label", "status", "detail", "blocks"}
        assert c["status"] in {"ok", "warn", "fail", "unknown"} and c["label"]
    models = out["checks"][0]
    assert models["status"] == "fail" and models["blocks"] == ["extract"]
    # OI-1117: one D9 per window key below its own production value (32768 is below all three)
    d9s = out["proposed_deviations"]
    assert {d["id"] for d in d9s} == {"D9"} and {d["kmeval"] for d in d9s} == {"32768"}
    assert {d["key"] for d in d9s} == {
        "[composer].context_window_tokens",
        "[extraction].context_window_tokens",
        "[synth].overview_context_window_tokens",
    }
    # the key was used for the call only: nothing stored
    assert not (env.tmp / "keys").exists() or not any((env.tmp / "keys").iterdir())
    assert env.conn().execute("SELECT count(*) FROM runs").fetchone()[0] == 0


def test_preflight_full_window_no_deviation(env: Env) -> None:
    with StubServer(max_model_len=131072) as stub:  # OI-1117: at every key's production window
        out = env.client.post(
            "/api/preflight", json={"endpoint_url": stub.base_url, "candidate_model": SERVED_NAME}
        ).json()
    assert out["max_model_len"] == 131072 and out["proposed_deviations"] == []
    assert out["checks"][0]["status"] == "ok" and out["checks"][0]["blocks"] == []


def test_preflight_dead_endpoint_is_unknown(env: Env) -> None:
    out = env.client.post(
        "/api/preflight", json={"endpoint_url": "http://127.0.0.1:9", "candidate_model": "m"}
    ).json()
    assert out["root"] is None
    assert {c["status"] for c in out["checks"] if c["id"] != "reasoning_profile"} <= {"unknown"}
    assert out["checks"][1]["id"] == "reasoning_profile" and out["checks"][1]["status"] == "ok"


def test_preflight_unreadable_snapshot_fails_the_reasoning_check(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OI-799: no snapshot = no reasoning profile = no run can start; the check blocks every suite and the
    thinking legs are not sent."""
    monkeypatch.setenv("KMEVAL_SNAPSHOT", str(env.tmp / "absent-km.toml"))
    with StubServer() as stub:
        out = env.client.post(
            "/api/preflight", json={"endpoint_url": stub.base_url, "candidate_model": SERVED_NAME}
        ).json()
    by_id = {c["id"]: c for c in out["checks"]}
    assert by_id["reasoning_profile"]["status"] == "fail"
    assert sorted(by_id["reasoning_profile"]["blocks"]) == sorted(SUITES)
    assert "cannot be read" in by_id["reasoning_profile"]["detail"]
    assert by_id["thinking_false"]["status"] == "unknown" and "not sent" in by_id["thinking_false"]["detail"]
    assert "reasoning" not in out


def test_compare_delegates(env: Env) -> None:
    conn = env.conn()
    seed_scored(conn, "a")
    seed_scored(conn, "b", shift=0.1)
    r = env.client.get("/api/compare?runs=b,a&reference=a")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["reference"] == "a" and [x["id"] for x in out["runs"]] == ["b", "a"]
    assert "refused" not in out
    [v] = out["suites"]["extract"]["verdicts"]
    assert v["verdict"] == "better" and v["sentence"]
    assert env.client.get("/api/compare?runs=a&reference=a").status_code == 422
    assert env.client.get("/api/compare?runs=a,b&reference=zz").status_code == 422
    assert env.client.get("/api/compare?runs=a,zz").status_code == 404
    seed_scored(conn, "c", km_sha="k2")
    assert (
        "different versions of AgentKM"
        in env.client.get("/api/compare?runs=a,c&reference=a").json()["refused"]["reason"]
    )


def test_compare_marks_untested_cells_null(env: Env) -> None:
    """v1.3 (UI review M4): sig_vs_ref is null where no paired test was made, false only where it was made
    and the CI includes 0, true where it excludes 0; the reference row is never null."""
    conn = env.conn()
    seed_scored(conn, "a")
    seed_scored(conn, "b", shift=0.1)
    out = env.client.get("/api/compare?runs=a,b&reference=a").json()
    metrics = out["suites"]["extract"]["metrics"]
    seen: dict[str, set[object]] = {}
    for mid, by_lang in metrics.items():
        for rows in by_lang.values():
            for row in rows:
                if row["run"] == "a":
                    assert row["sig_vs_ref"] is False
                else:
                    seen.setdefault(mid, set()).add(row["sig_vs_ref"])
    assert seen[SUITES["extract"].headline] == {True}  # a per-unit basis: tested (shift 0.1 is significant)
    assert seen["truncation_rate"] == {None}  # a pooled rate, no per-unit value: untested, not "no diff"


def test_spa_serving(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>kmeval</title>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("outside")
    e = build_env(tmp_path, login=False, ui_dist=dist)
    c = e.client
    assert c.get("/").text.startswith("<!doctype html>")
    assert c.get("/runs/abc/results").text.startswith("<!doctype html>")  # client-side route
    assert c.get("/assets/app.js").text == "console.log(1)"
    assert "outside" not in c.get("/../secret.txt").text
    assert "outside" not in c.get("/assets/..%2F..%2Fsecret.txt").text
    r = c.get("/api/nope")
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/json")
    assert c.get("/api/runs").status_code == 401  # the SPA fallback never shadows /api auth
    assert c.get("/healthz").json() == {"status": "ok"}


def test_no_spa_without_dist(env: Env) -> None:
    assert env.client.get("/").status_code == 404


def test_the_default_pack_is_the_highest_version(env: Env) -> None:
    """After a re-pin the old pack stays installed; a new run and the New evaluation page use the new one."""
    src = env.tmp / "packs" / "extract-trivial"
    new = env.tmp / "packs" / "extract-v9"
    shutil.copytree(src, new)
    man = json.loads((src / "MANIFEST.json").read_text())
    (new / "MANIFEST.json").write_text(json.dumps({**man, "pack_id": "kmeval-extract-v9", "version": 9}))
    pilot = env.tmp / "packs" / "extract-pilot"
    shutil.copytree(src, pilot)
    (pilot / "MANIFEST.json").write_text(
        json.dumps(
            {**man, "pack_id": "kmeval-pilot", "version": 10, "calibration": {"subset_note": "subset"}}
        )
    )
    rows = {
        r["pack_id"]: r["default"] for r in env.client.get("/api/packs").json() if r["suite"] == "extract"
    }
    assert rows == {"kmeval-extract-trivial": False, "kmeval-extract-v9": True, "kmeval-pilot": False}
