"""Lane FIX2: the candidate identity is the ENGINE root behind a gateway alias, never the alias.

A fake LiteLLM gateway (``/v1/models`` lists the alias with no root; ``/model/info`` routes it to an engine)
plus a fake vLLM engine (``/v1/models`` names the weights root and window), real HTTP on localhost.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from kmeval.preflight import PreflightRecord, resolve_identity, run_preflight
from kmeval.preflight import identity as ident_mod
from kmeval.runner import common, daemon
from tests.test_preflight_checks import Features, _make_handler

ALIAS = "km-generate"
ROOT = "Org/Weights-27B-FP8"


class _Srv:
    def __init__(self, get: Any) -> None:
        self.get = get  # path -> (status, body)
        self.auth: list[tuple[str, str | None]] = []
        outer = self
        chat = _make_handler(Features(default_thinks=False))

        class H(chat):  # type: ignore[valid-type, misc]
            def do_GET(self) -> None:
                outer.auth.append((self.path, self.headers.get("Authorization")))
                code, body = outer.get(self.path.split("?", 1)[0].rstrip("/"))
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def servers() -> Iterator[Any]:
    made: list[_Srv] = []

    def make(get: Any) -> _Srv:
        s = _Srv(get)
        made.append(s)
        return s

    yield make
    for s in made:
        s.close()


def _engine(root: str | None = ROOT, mml: int | None = 131072, served: str = ALIAS) -> Any:
    def get(path: str) -> tuple[int, Any]:
        if path == "/v1/models":
            row: dict[str, Any] = {"id": served, "object": "model"}
            if root:
                row["root"] = root
            if mml:
                row["max_model_len"] = mml
            return 200, {"object": "list", "data": [row]}
        return 404, {}

    return get


def _gateway(api_bases: list[str], model_info: dict[str, Any] | None = None, served: str = ALIAS) -> Any:
    def get(path: str) -> tuple[int, Any]:
        if path in ("/v1/models", "/models"):
            return 200, {"object": "list", "data": [{"id": ALIAS, "object": "model", "owned_by": "openai"}]}
        if path == "/model/info":
            rows = [
                {
                    "model_name": ALIAS,
                    "litellm_params": {"model": f"openai/{served}", "api_base": base},
                    "model_info": dict(model_info or {}),
                }
                for base in api_bases
            ]
            rows.append(
                {"model_name": "other", "litellm_params": {"model": "openai/x", "api_base": "http://x/v1"}}
            )
            return 200, {"data": rows}
        return 404, {}

    return get


_V1 = {"id": ALIAS, "object": "model"}
_DEAD = "http://127.0.0.1:9/v1"  # discard port: connection refused


def test_source_constant_is_km_production() -> None:
    from km.common import serving

    assert ident_mod.SOURCE_ENGINE == serving.SERVING_READ_SOURCE


def test_engine_branch_reads_engine_root_with_candidate_key_at_gateway(servers: Any) -> None:
    eng = servers(_engine())
    gw = servers(_gateway([eng.url + "/v1"]))
    r = resolve_identity(gw.url + "/v1", ALIAS, "cand-key", v1_entry=_V1, timeout_s=5)
    assert (r.root, r.max_model_len, r.source, r.status) == (ROOT, 131072, ident_mod.SOURCE_ENGINE, "ok")
    assert r.alias == ALIAS and r.engine == eng.url + "/v1"
    assert ("/model/info", "Bearer cand-key") in gw.auth
    assert eng.auth == [("/v1/models", None)]  # no engine key in this environment; never the candidate key


def test_engine_matched_on_served_name_not_alias(servers: Any) -> None:
    eng = servers(_engine(served="served-x"))
    gw = servers(_gateway([eng.url + "/v1"], served="served-x"))
    r = resolve_identity(gw.url, ALIAS, "k", v1_entry=_V1, timeout_s=5)
    assert r.root == ROOT and r.source == ident_mod.SOURCE_ENGINE


def test_engine_unreachable_falls_back_to_model_info_window(servers: Any) -> None:
    gw = servers(_gateway([_DEAD], model_info={"max_input_tokens": 65535, "key": "openai/km-generate"}))
    r = resolve_identity(gw.url + "/v1", ALIAS, "k", v1_entry=_V1, timeout_s=5)
    assert (r.root, r.max_model_len, r.source, r.status) == (ALIAS, 65535, "model_info", "warn")
    assert "unreadable" in r.detail and "ALIAS" in r.detail


def test_model_info_root_used_when_present(servers: Any) -> None:
    gw = servers(_gateway([_DEAD], model_info={"base_model": "Org/Base", "max_model_len": 40000}))
    r = resolve_identity(gw.url, ALIAS, "k", v1_entry=_V1, timeout_s=5)
    assert (r.root, r.max_model_len, r.source, r.status) == ("Org/Base", 40000, "model_info", "warn")


def test_gateway_without_model_info_falls_back_to_v1_warn(servers: Any) -> None:
    gw = servers(_gateway([_DEAD]))
    r = resolve_identity(gw.url, ALIAS, "k", v1_entry=_V1, timeout_s=5)
    assert (r.root, r.max_model_len, r.source, r.status) == (ALIAS, None, "v1/models", "warn")


def test_ambiguous_route_is_not_guessed(servers: Any) -> None:
    e1, e2 = servers(_engine(root="Org/A")), servers(_engine(root="Org/B"))
    gw = servers(_gateway([e1.url + "/v1", e2.url + "/v1"], model_info={"max_input_tokens": 65535}))
    r = resolve_identity(gw.url, ALIAS, "k", v1_entry=_V1, timeout_s=5)
    assert r.source == "model_info" and r.status == "warn" and "ambiguous" in r.detail
    assert r.root == ALIAS  # neither engine's root is picked


def test_plain_engine_endpoint_uses_v1_models(servers: Any) -> None:
    eng = servers(_engine())
    r = resolve_identity(eng.url + "/v1", ALIAS, "", v1_entry={"id": ALIAS, "root": ROOT, "max_model_len": 9})
    assert (r.root, r.max_model_len, r.source, r.status) == (ROOT, 9, "v1/models", "ok")


def test_unreadable_when_nothing_answers() -> None:
    r = resolve_identity(_DEAD, ALIAS, "k", timeout_s=2)
    assert (r.root, r.source, r.status) == (None, "unreadable", "warn")


def test_seams_and_never_raises() -> None:
    def boom(url: str) -> Any:
        raise RuntimeError("x")

    r = resolve_identity("http://gw", ALIAS, v1_entry=_V1, gateway_get=boom)
    assert (r.root, r.source, r.status) == (ALIAS, "v1/models", "warn")
    body = {
        "data": [
            {
                "model_name": ALIAS,
                "litellm_params": {"model": "openai/km-generate", "api_base": "http://e/v1"},
            }
        ]
    }
    r = resolve_identity(
        "http://gw",
        ALIAS,
        v1_entry=_V1,
        gateway_get=lambda u: body,
        engine_get=lambda u: {"data": [{"id": ALIAS, "root": ROOT, "max_model_len": 65535}]},
    )
    assert (r.root, r.max_model_len, r.source) == (ROOT, 65535, ident_mod.SOURCE_ENGINE)


def test_preflight_records_engine_root_not_alias(servers: Any) -> None:
    eng = servers(_engine())
    gw = servers(_gateway([eng.url + "/v1"]))
    rep = run_preflight(gw.url + "/v1", ALIAS, "k", timeout=10)
    c = rep.check("models")
    assert c.status == "ok", c.detail
    assert c.data["root"] == ROOT and c.data["max_model_len"] == 131072
    assert c.data["alias"] == ALIAS and c.data["identity_source"] == ident_mod.SOURCE_ENGINE
    assert rep.calls == 10  # /v1/models + /model/info + engine /v1/models + 7 chats
    rec = PreflightRecord(**PreflightRecord.identity_fields(rep))
    out = rec.to_json()
    assert (out["root"], out["alias"], out["identity_source"]) == (ROOT, ALIAS, ident_mod.SOURCE_ENGINE)
    assert "alias" not in PreflightRecord().to_json()


def test_preflight_engine_unreadable_warns(servers: Any) -> None:
    # a window at every production floor (OI-1117: per key), so the warn is the identity's alone
    gw = servers(_gateway([_DEAD], model_info={"max_input_tokens": 131072}))
    c = run_preflight(gw.url + "/v1", ALIAS, "k", timeout=10).check("models")
    assert (
        c.status == "warn" and c.data["identity_source"] == "model_info" and c.data["max_model_len"] == 131072
    )


# --------------------------------------------------------------------------------------------- the daemon


def _row(url: str, preflight: Any = None) -> dict[str, Any]:
    return {
        "id": "r1",
        "endpoint_url": url,
        "candidate_model": ALIAS,
        "key_ref": None,
        "preflight": json.dumps(preflight) if preflight is not None else None,
    }


def test_daemon_live_identity_is_engine_root(servers: Any) -> None:
    eng = servers(_engine())
    gw = servers(_gateway([eng.url + "/v1"]))
    assert daemon.live_identity(_row(gw.url + "/v1")) == (ROOT, 131072)


def test_daemon_rereads_legacy_alias_record(servers: Any) -> None:
    eng = servers(_engine())
    gw = servers(_gateway([eng.url + "/v1"]))
    legacy = {"root": ALIAS, "max_model_len": None, "checks": []}
    assert daemon.read_candidate_identity(_row(gw.url + "/v1", legacy)) == (ROOT, 131072)
    new = {"root": ROOT, "max_model_len": 5, "identity_source": "model_info", "checks": []}
    assert daemon.read_candidate_identity(_row("http://unused", new)) == (ROOT, 5)


def _spec(tmp: Path, root: str, mml: int | None) -> common.RunSpec:
    toml = tmp / "km.toml"
    toml.write_text("", encoding="utf-8")
    return common.RunSpec(
        run_id="r1",
        candidate_base_url="u",
        candidate_model=ALIAS,
        candidate_root=root,
        max_model_len=mml,
        key_ref=None,
        concurrency=1,
        item_width=1,
        pack_ids={},
        km_toml=str(toml),
    )


class _Conn:
    def __init__(self) -> None:
        self.sql: list[str] = []
        self.in_transaction = False

    def execute(self, sql: str, args: Any = ()) -> None:
        self.sql.append(sql)


def test_resume_accepts_legacy_alias_run_and_still_fails_a_real_change(
    servers: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    eng = servers(_engine())
    gw = servers(_gateway([eng.url + "/v1"]))
    monkeypatch.setattr(common, "run_dir", lambda _rid: tmp_path)
    monkeypatch.setattr(daemon.db, "tx", _NullTx)
    _spec(tmp_path, ALIAS, None).write(tmp_path)  # a run prepared before FIX2: identity = the alias
    assert daemon._resume_spec(_Conn(), _row(gw.url + "/v1")).candidate_root == ALIAS
    _spec(tmp_path, ROOT, 131072).write(tmp_path)  # a post-FIX2 run on the same serve
    assert daemon._resume_spec(_Conn(), _row(gw.url + "/v1")).candidate_root == ROOT
    _spec(tmp_path, "Org/Other", 131072).write(tmp_path)  # the engine was re-served
    with pytest.raises(daemon.IdentityChanged):
        daemon._resume_spec(_Conn(), _row(gw.url + "/v1"))


class _NullTx:
    def __init__(self, conn: Any) -> None:
        pass

    def __enter__(self) -> None:
        return None

    def __exit__(self, *a: Any) -> None:
        return None
