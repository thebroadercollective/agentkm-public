"""Shared fixtures for the API contract tests: a temp DB seeded through the REAL scoring core (fake suite
scorer), the trivial packs installed in a temp KMEVAL_PACKS, and a logged-in TestClient."""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import bcrypt
import pytest
from fastapi.testclient import TestClient

from kmeval import db
from kmeval.api.app import create_app
from kmeval.api.deps import Settings
from kmeval.packs import Pack
from kmeval.scoring import score_run
from tests.test_scoring_core_driver import FAST, PACKS, FakeScorer, make_run

PASSWORD = "correct horse"
SUITES3 = ("extract", "generate", "adjudication")


@dataclass
class Env:
    settings: Settings
    client: TestClient
    tmp: Path

    def conn(self) -> sqlite3.Connection:
        assert self.settings.db_path is not None
        return db.connect(self.settings.db_path)


def install_packs(dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for s in SUITES3:
        shutil.copytree(PACKS / f"{s}-trivial", dst / f"{s}-trivial")


def fake_factory(suite: str, pack: Pack | None) -> FakeScorer:
    del pack
    return FakeScorer(suite, f"fake-{suite}", prompt_sha=suite[0] * 64)


def seed_scored(
    conn: sqlite3.Connection, run_id: str, suites: tuple[str, ...] = ("extract",), **kw: Any
) -> str:
    make_run(conn, run_id, suites=suites, **kw)
    sid: str | None = None
    for s in suites:
        sid = score_run(
            conn, run_id, s, Pack(PACKS / f"{s}-trivial"), fake_factory(s, None), scoring_id=sid, **FAST
        )
    assert sid is not None
    return sid


def build_env(tmp: Path, login: bool = True, **settings_kw: Any) -> Env:
    install_packs(tmp / "packs")
    settings = Settings(
        db_path=tmp / "k.db",
        packs_dir=tmp / "packs",
        keys_dir=tmp / "keys",
        admin_password_hash=bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(4)).decode(),
        session_secret="s" * 32,
        **settings_kw,
    )
    db.connect(tmp / "k.db").close()
    client = TestClient(create_app(settings, scorer_factory=fake_factory))
    if login:
        r = client.post("/api/login", json={"password": PASSWORD})
        assert r.status_code == 200, r.text
    return Env(settings, client, tmp)


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[Env]:
    e = build_env(tmp_path)
    yield e
    e.client.close()


RUN_BODY: dict[str, Any] = {
    "model_name": "Qwen-X",
    "quantization": "fp8",
    "endpoint_url": "http://cand:8000/v1",
    "candidate_model": "qwen-x",
    "suites": ["extract"],
}
