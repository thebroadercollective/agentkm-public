"""API auth: every /api route except login needs the session cookie; cookie flags; logout; tampering."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.routing import APIRoute

from kmeval.api.app import create_app
from kmeval.api.auth import COOKIE, SessionSigner, check_password
from kmeval.api.deps import Settings
from tests.test_api_common import PASSWORD, Env, build_env

CONTRACT_ROUTES = {
    ("POST", "/api/logout"),
    ("GET", "/api/registry"),
    ("GET", "/api/packs"),
    ("GET", "/api/packs/{pack_id}"),
    ("POST", "/api/preflight"),
    ("POST", "/api/runs"),
    ("GET", "/api/runs"),
    ("GET", "/api/runs/{run_id}"),
    ("GET", "/api/runs/{run_id}/progress"),
    ("POST", "/api/runs/{run_id}/pause"),
    ("POST", "/api/runs/{run_id}/resume"),
    ("POST", "/api/runs/{run_id}/cancel"),
    ("POST", "/api/runs/{run_id}/save"),
    ("DELETE", "/api/runs/{run_id}"),
    ("POST", "/api/runs/{run_id}/rescore"),
    ("GET", "/api/runs/{run_id}/results"),
    ("GET", "/api/runs/{run_id}/items"),
    ("GET", "/api/runs/{run_id}/items/{suite}/{unit_id}"),
    ("GET", "/api/compare"),
}


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[Env]:
    e = build_env(tmp_path)
    yield e
    e.client.close()


def _api_routes() -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for r in create_app(Settings()).routes:
        if isinstance(r, APIRoute) and r.path.startswith("/api/") and r.include_in_schema:
            for m in r.methods:
                out.add((m, r.path))
    return out


def test_route_table_is_the_contract() -> None:
    assert _api_routes() == CONTRACT_ROUTES | {("POST", "/api/login")}


@pytest.mark.parametrize("method,path", sorted(CONTRACT_ROUTES))
def test_every_route_requires_auth(tmp_path: Path, method: str, path: str) -> None:
    e = build_env(tmp_path, login=False)
    url = re.sub(r"\{[^}]+\}", "x", path)
    r = e.client.request(method, url, json={})
    assert r.status_code == 401, (method, url, r.status_code, r.text)
    e.client.cookies.set(COOKIE, "1.abc.deadbeef")
    assert e.client.request(method, url, json={}).status_code == 401


def test_healthz_open(tmp_path: Path) -> None:
    e = build_env(tmp_path, login=False)
    assert e.client.get("/healthz").json() == {"status": "ok"}


def test_login_cookie_flags_and_logout(tmp_path: Path) -> None:
    e = build_env(tmp_path, login=False)
    assert e.client.post("/api/login", json={"password": "nope"}).status_code == 401
    assert e.client.post("/api/login", json={"password": ""}).status_code == 401
    r = e.client.post("/api/login", json={"password": PASSWORD})
    assert r.status_code == 200
    sc = r.headers["set-cookie"]
    assert sc.startswith(f"{COOKIE}=") and "HttpOnly" in sc and "samesite=lax" in sc.lower()
    assert e.client.get("/api/registry").status_code == 200
    token = e.client.cookies.get(COOKIE)
    assert e.client.post("/api/logout").status_code == 200
    e.client.cookies.set(COOKIE, token or "")  # replaying the revoked token fails
    assert e.client.get("/api/registry").status_code == 401


def test_no_hash_configured_refuses_login(tmp_path: Path) -> None:
    e = build_env(tmp_path, login=False, ui_dist=None)
    e.settings.admin_password_hash = None
    assert e.client.post("/api/login", json={"password": PASSWORD}).status_code == 401


def test_signer_tamper_and_expiry() -> None:
    s = SessionSigner("k" * 32, ttl_s=10)
    t = s.issue(now=1000.0)
    assert s.verify(t, now=1005.0) and not s.verify(t, now=1011.0)
    exp, nonce, sig = t.split(".")
    assert not s.verify(f"{int(exp) + 999}.{nonce}.{sig}", now=1005.0)
    assert not SessionSigner("other" * 8).verify(t, now=1005.0)
    for bad in (None, "", "a.b", "x.y.z", "1..", t + "0"):
        assert not s.verify(bad, now=1005.0)


def test_check_password_never_raises() -> None:
    assert not check_password("pw", "not-a-bcrypt-hash")
    assert not check_password("pw", None)
    assert not check_password("x" * 200, "$2b$04$" + "a" * 53)


def test_logged_in_env_works(env: Env) -> None:
    assert env.client.get("/api/registry").status_code == 200
