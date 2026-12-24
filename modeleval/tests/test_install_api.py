"""Install artefacts: api unit shape, install.sh guards, healthz app.

The deploy scripts are asserted structurally here; the LXC install is evidenced in the FIX1 lane report.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from kmeval.api.app import app

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"


def test_healthz() -> None:
    r = TestClient(app).get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_api_unit_shape() -> None:
    u = (DEPLOY / "kmeval-api.service").read_text()
    assert "ExecStart=__KM_TREE__/.venv/bin/python -m kmeval.api" in u
    assert "PYTHONPATH=/opt/kmeval/app" in u
    assert "EnvironmentFile=/etc/kmeval/env" in u
    assert "User=kmeval" in u and "Restart=on-failure" in u
    assert "KM_DATABASE_URL" not in u and "KM_DISPATCH_URL" not in u and "/etc/km/env" not in u


def test_runner_unit_names_module() -> None:
    assert "-m kmeval.runner" in (DEPLOY / "kmeval-runner.service").read_text()


def test_env_example_has_no_production_keys() -> None:
    e = (DEPLOY / "env.example").read_text()
    for k in (
        "KMEVAL_DB",
        "KMEVAL_PACKS",
        "KMEVAL_KEYS",
        "KMEVAL_KM_TREE",
        "KMEVAL_ADMIN_PASSWORD_HASH",
        "KMEVAL_PORT=8090",
    ):
        assert k in e
    assert "\nKM_" not in "\n" + e


def test_scripts_parse_and_guard() -> None:
    for s in ("install.sh", "publish.sh", "rollback.sh"):
        assert subprocess.run(["bash", "-n", str(DEPLOY / s)]).returncode == 0
    t = (DEPLOY / "install.sh").read_text()
    assert "/etc/km/env exists" in t and "HEALTHZ OK" in t and "chmod 600 /etc/kmeval/env" in t
    assert "install -d -m 700" in t


def test_deploy_produces_a_runnable_runner() -> None:
    """Review finding 5: the kmpin runtime subset (not a full git archive) + pin marker, models/ in the tree,
    the frozen snapshot generated, all of kmeval/ + the built UI shipped, the session secret, the runner's
    paths and the judge variables in the env, the admin password set from stdin."""
    pub = (DEPLOY / "publish.sh").read_text()
    assert "kmeval.kmpin archive" in pub and "git archive" not in pub.replace("full git archive", "")
    assert "frontend/dist" in pub and '"$mev/kmeval"' in pub
    inst = (DEPLOY / "install.sh").read_text()
    assert "kmeval.kmpin install" in inst and ".kmeval-pin.json" in inst
    assert "kmeval.kmpin snapshot" in inst and "^# km_root: $tree " in inst
    assert '"$tree/models/"' in inst and "SPA OK" in inst and "kmeval-runner" in inst
    assert "set-password" in inst and "secrets.token_hex" in inst
    env = (DEPLOY / "env.example").read_text()
    for k in (
        "KMEVAL_SESSION_SECRET=",
        "KMEVAL_SNAPSHOT=/srv/kmeval/km.toml",
        "KMEVAL_RUNS=/srv/kmeval/runs",
        "KMEVAL_UI_DIST=",
        "KMEVAL_JUDGE_BASE_URL=",
        "KMEVAL_JUDGE_KEY_FILE=",
        "KMEVAL_JUDGE_ALIAS=km-verify",
        "KMEVAL_JUDGE_CONCURRENCY=",
    ):
        assert k in env, k
    assert "KMEVAL_JUDGE_API_KEY" not in env  # the key lives in the key file, never in the env template


def test_install_requires_args() -> None:
    p = subprocess.run(["bash", str(DEPLOY / "install.sh")], capture_output=True, text=True)
    assert p.returncode != 0


def test_publish_refuses_a_km_sha_without_the_reasoning_profile(tmp_path: Path) -> None:
    """OI-799 (review D1 b): a km pin without src/km/common/reasoning.py refuses before anything is staged; a
    pin with it passes the guard (and here stops at the models check: an empty models dir, so nothing is
    shipped)."""
    pub = DEPLOY / "publish.sh"
    repo = DEPLOY.parents[1]
    first_add = subprocess.run(
        ["git", "-C", str(repo), "log", "--diff-filter=A", "--format=%H", "--", "src/km/common/reasoning.py"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()[-1]
    pre = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", f"{first_add}~1"], capture_output=True, text=True, check=True
    ).stdout.strip()
    env = {**os.environ, "KMEVAL_MODELS_DIR": str(tmp_path), "TMPDIR": str(tmp_path)}
    r = subprocess.run(["bash", str(pub), pre, "nohost.invalid"], capture_output=True, text=True, env=env)
    assert r.returncode == 1 and "has no src/km/common/reasoning.py" in r.stdout
    r = subprocess.run(["bash", str(pub), "HEAD", "nohost.invalid"], capture_output=True, text=True, env=env)
    assert r.returncode == 1 and "reasoning.py" not in r.stdout and "lid.176.bin missing" in r.stdout
    assert not any(tmp_path.glob("kmeval-publish.*"))  # nothing staged on either path


def _head(repo: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()


def test_publish_refuses_packs_of_another_pin_and_can_stage_only(tmp_path: Path) -> None:
    """The rehearsal builds the very stage a publish ships and stops before the host is contacted."""
    pub, repo = DEPLOY / "publish.sh", DEPLOY.parents[1]
    head = _head(repo)
    models, packs, stage = tmp_path / "models", tmp_path / "packs", tmp_path / "stage"
    models.mkdir()
    for f in ("lid.176.bin", "bge-m3-tokenizer.json", "qwen3-reranker-tokenizer.json"):
        (models / f).write_text("x")
    (packs / "p").mkdir(parents=True)
    dist = DEPLOY.parent / "frontend" / "dist"
    env = {
        **os.environ,
        "KMEVAL_MODELS_DIR": str(models),
        "KMEVAL_PUBLISH_PACKS": str(packs),
        "KMEVAL_SKIP_UI_BUILD": "1",
        "KMEVAL_STAGE_ONLY": str(stage),
    }

    def publish() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(pub), "HEAD", "nohost.invalid"], capture_output=True, text=True, env=env
        )

    (packs / "p" / "MANIFEST.json").write_text(json.dumps({"km_sha": "0" * 12}))
    r = publish()
    assert r.returncode == 1 and "not built for" in r.stderr and not stage.exists()
    # a pack kept for this pin counts as one of its own
    (packs / "p" / "MANIFEST.json").write_text(json.dumps({"km_sha": "0" * 12, "also_km_shas": [head[:12]]}))
    r = publish()
    if not (dist / "index.html").is_file():  # the UI is built on the dev box's main checkout only
        assert r.returncode == 1 and "frontend/dist missing" in r.stdout
        return
    assert r.returncode == 0 and "nothing was sent" in r.stdout, r.stderr
    for want in (
        "km.tar",
        "app/kmeval/deploycheck.py",
        "app/deploy/install.sh",
        "ui/index.html",
        "packs/p/MANIFEST.json",
    ):
        assert (stage / want).exists(), want
    assert publish().returncode != 0  # an existing stage directory is never reused


def test_rollback_puts_back_what_a_publish_replaced(tmp_path: Path) -> None:
    root = tmp_path / "root"
    rb = (DEPLOY / "rollback.sh").read_bytes()

    def run(*args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            ["bash", "-s", "--", *args],
            input=rb,
            capture_output=True,
            env={**os.environ, "KMEVAL_ROLLBACK_ROOT": str(root)},
        )

    files = {
        "opt/kmeval/app/kmeval/x.py": "old app",
        "srv/kmeval/km.toml": "old toml",
        "srv/kmeval/km.record.json": "{}",
        "etc/kmeval/env": "KMEVAL_KM_TREE=/opt/kmeval/km-old\n",
        "usr/local/bin/kmeval": "old cli",
        "etc/systemd/system/kmeval-api.service": "old unit",
        "etc/systemd/system/kmeval-runner.service": "old unit",
        "srv/kmeval/packs/pack-v1/MANIFEST.json": "v1",
        "opt/kmeval/km-old/.venv/bin/python": "",
    }
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    (root / "opt/kmeval/km-old/.venv/bin/python").chmod(0o755)
    (root / "srv/kmeval/db").mkdir()
    db = sqlite3.connect(root / "srv/kmeval/db/kmeval.sqlite")
    db.execute("CREATE TABLE runs (id TEXT, status TEXT)")
    db.execute("INSERT INTO runs VALUES ('r1', 'scoring')")
    db.commit()
    r = run("save", "t1")
    assert r.returncode == 1 and b"runs are active" in r.stdout and not (root / "srv/kmeval/backup").exists()
    db.execute("UPDATE runs SET status='complete'")
    db.commit()
    r = run("save", "t1")
    assert r.returncode == 0 and b"SAVED" in r.stdout, r.stderr
    assert run("save", "t1").returncode == 1  # a save is never overwritten
    # a publish: other files, a removed one, a new pack, a new run
    (root / "opt/kmeval/app/kmeval/x.py").unlink()
    (root / "opt/kmeval/app/kmeval/new.py").write_text("new app")
    (root / "etc/kmeval/env").write_text("KMEVAL_KM_TREE=/opt/kmeval/km-new\n")
    (root / "srv/kmeval/km.toml").write_text("new toml")
    (root / "srv/kmeval/packs/pack-v2").mkdir()
    db.execute("INSERT INTO runs VALUES ('r2', 'complete')")
    db.commit()
    r = run("restore", "t1")
    assert r.returncode == 0 and b"packs moved out: pack-v2" in r.stdout, r.stderr
    for rel, text in files.items():
        assert (root / rel).read_text() == text, rel
    assert not (root / "opt/kmeval/app/kmeval/new.py").exists()
    assert not (root / "srv/kmeval/packs/pack-v2").exists()
    assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 2  # runs made since the publish stay
    assert run("restore", "nope").returncode == 1


def test_install_refuses_a_pack_id_installed_for_another_pin(tmp_path: Path) -> None:
    """The guard's own code, run on two pack roots (install.sh itself needs root)."""
    guard = (DEPLOY / "install.sh").read_text().split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    for side, sha in (("new", "b" * 12), ("old", "a" * 12)):
        (tmp_path / side / "p").mkdir(parents=True)
        (tmp_path / side / "p" / "MANIFEST.json").write_text(json.dumps({"pack_id": "p-v1", "km_sha": sha}))

    def check() -> subprocess.CompletedProcess[str]:
        cmd = ["python3", "-c", guard, str(tmp_path / "new"), str(tmp_path / "old")]
        return subprocess.run(cmd, capture_output=True, text=True)

    r = check()
    assert r.returncode == 1 and "installed as another pack" in r.stderr
    (tmp_path / "new" / "p" / "MANIFEST.json").write_text(json.dumps({"pack_id": "p-v2", "km_sha": "b" * 12}))
    assert check().returncode == 0


def test_install_takes_a_kept_pack_and_refuses_another_under_its_id(tmp_path: Path) -> None:
    """The check install.sh makes before anything changes, run as it stands there."""
    text = (DEPLOY / "install.sh").read_text()
    code = text.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    old: dict[str, Any] = {
        "pack_id": "p-v3",
        "km_sha": "a" * 12,
        "also_km_shas": ["b" * 12],
        "items_sha256": "i",
        "suite_fingerprint": {"sha": "f"},
        "calibration": {"noise_floor": 1.0},
    }

    def check(**staged: Any) -> subprocess.CompletedProcess[str]:
        for side, m in (("new", {**old, **staged}), ("old", old)):
            (tmp_path / side / "p").mkdir(parents=True, exist_ok=True)
            (tmp_path / side / "p" / "MANIFEST.json").write_text(json.dumps(m))
        args = [sys.executable, "-c", code, str(tmp_path / "new"), str(tmp_path / "old")]
        return subprocess.run(args, capture_output=True, text=True)

    assert check().returncode == 0
    assert check(also_km_shas=["b" * 12, "c" * 12]).returncode == 0  # one more pin
    assert check(pack_id="p-v4", km_sha="c" * 12).returncode == 0  # a new pack
    for bad in (
        {"km_sha": "c" * 12},
        {"items_sha256": "j"},
        {"suite_fingerprint": {"sha": "g"}},
        {"calibration": {}},
        {"also_km_shas": []},
    ):
        r = check(**bad)
        assert r.returncode == 1 and "installed as another pack" in r.stderr, bad
