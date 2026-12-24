"""Preflight tests against a tiny local fake endpoint.

TODO after merge: re-point at kmeval.testing.stub_llm.StubServer (lane L1-stub) with its `features` switch.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from kmeval.preflight import PreflightReport, run_preflight


class Features:
    def __init__(self, **kw: Any) -> None:
        self.window = 131072
        self.strict = "honour"  # honour | ignore | reject
        self.repetition = "honour"  # honour | ignore | reject
        self.budget = "honour"  # honour | ignore | reject
        self.default_thinks = True
        self.false_leg_empty = False
        self.native = True
        self.vllm_stop_reason = False  # a bare vLLM puts `stop_reason` (null on a length cut) on the choice
        self.effort_ignored = False  # a reasoning_effort serve that reasons even at "none"
        self.seen: list[dict[str, Any]] = []
        for k, v in kw.items():
            setattr(self, k, v)


def _make_handler(f: Features) -> type[BaseHTTPRequestHandler]:
    class H(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send(self, code: int, obj: dict[str, Any]) -> None:
            raw = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            self._send(200, {"data": [{"id": "cand", "root": "/w/cand", "max_model_len": f.window}]})

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            f.seen.append(body)
            if body.get("cache") != {"no-cache": True}:
                return self._send(400, {"error": "cache not busted"})
            if "response_format" in body and f.strict == "reject":
                return self._send(400, {"error": "response_format"})
            if "repetition_detection" in body and f.repetition == "reject":
                return self._send(400, {"error": "rd"})
            if "thinking_token_budget" in body and f.budget == "reject":
                return self._send(400, {"error": "ttb"})
            ctk = body.get("chat_template_kwargs")
            thinks = f.default_thinks if ctk is None else bool(ctk.get("enable_thinking"))
            if "reasoning_effort" in body:  # OI-799 two-profile tests: a serve that reads reasoning_effort
                thinks = body["reasoning_effort"] != "none" or f.effort_ignored
            content, reasoning, psf = "391", 0, {}
            finish = "stop"
            if "response_format" in body:
                content = json.dumps({"v": "alpha" if f.strict == "honour" else "omega"})
            elif "repetition_detection" in body:
                content = "ab" * 90
                if f.repetition == "honour":
                    psf["stop_reason"] = "repetition_detected"
            elif body["max_tokens"] == 5:
                content, finish = "one two", "length"
                if f.native:
                    psf["native_finish_reason"] = "length"
            if thinks and "response_format" not in body:
                reasoning = 200
                if "thinking_token_budget" in body and f.budget == "honour":
                    reasoning = int(body["thinking_token_budget"])
            if not thinks and f.false_leg_empty:
                content = ""
            if reasoning >= 200:
                content = ""
            self._send(
                200,
                {
                    "choices": [
                        {
                            "message": {"content": content},
                            "finish_reason": finish,
                            "provider_specific_fields": psf,
                            **({"stop_reason": None} if f.vllm_stop_reason else {}),
                        }
                    ],
                    "usage": {"completion_tokens_details": {"reasoning_tokens": reasoning}},
                },
            )

    return H


@pytest.fixture
def serve() -> Iterator[Any]:
    servers: list[ThreadingHTTPServer] = []

    def start(**kw: Any) -> tuple[str, Features]:
        f = Features(**kw)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(f))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return f"http://127.0.0.1:{srv.server_address[1]}/v1", f

    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


def _run(base: str) -> PreflightReport:
    return run_preflight(base, "cand", "k", timeout=10)


def test_all_features_on(serve: Any) -> None:
    base, f = serve(default_thinks=False)
    rep = _run(base)
    assert rep.calls == 9 and len(f.seen) == 7  # +1: the /model/info identity read (FIX2)
    assert all(c.status == "ok" for c in rep.checks), [(c.id, c.status, c.detail) for c in rep.checks]
    assert rep.blocked_suites == {} and rep.d9_override is None
    assert all(b.get("cache") == {"no-cache": True} for b in f.seen)


def test_window_small_proposes_override(serve: Any) -> None:
    base, _ = serve(window=32768)
    rep = _run(base)
    assert rep.check("models").status == "fail"
    assert rep.d9_override == 32768
    assert "extract" in rep.blocked_suites


@pytest.mark.parametrize("mode,klass", [("ignore", "ignored"), ("reject", "rejected")])
def test_strict_schema_classes(serve: Any, mode: str, klass: str) -> None:
    base, _ = serve(strict=mode)
    c = _run(base).check("json_schema")
    assert c.status == "fail" and c.data["class"] == klass and c.blocks == ["extract"]


def test_strict_honoured(serve: Any) -> None:
    base, _ = serve()
    assert _run(base).check("json_schema").data["class"] == "honoured"


@pytest.mark.parametrize(
    "mode,klass", [("ignore", "ignored"), ("reject", "rejected"), ("honour", "honoured")]
)
def test_repetition_classes(serve: Any, mode: str, klass: str) -> None:
    base, _ = serve(repetition=mode)
    assert _run(base).check("repetition_detection").data["class"] == klass


def test_thinking_default_on_warns_and_false_leg_ok(serve: Any) -> None:
    base, _ = serve(default_thinks=True)
    rep = _run(base)
    absent = rep.check("thinking_absent")  # informational since OI-798: no production call omits the switch
    assert absent.status == "ok" and "thinks by default" in absent.detail and not absent.blocks
    assert rep.check("thinking_false").status == "ok"
    assert rep.check("thinking_true").data["reasoning_tokens"] == 200


def test_thinking_false_empty_blocks_every_suite(serve: Any) -> None:
    base, _ = serve(false_leg_empty=True)
    rep = _run(base)
    c = rep.check("thinking_false")
    # extract sends the same thinking-off switch on every call (OI-798): an empty answer blocks it too
    assert c.status == "fail" and "support-judge calls" in c.detail
    assert set(rep.blocked_suites) == {"adjudication", "generate", "extract"}


@pytest.mark.parametrize(
    "mode,klass", [("ignore", "ignored"), ("reject", "rejected"), ("honour", "honoured")]
)
def test_budget_classes(serve: Any, mode: str, klass: str) -> None:
    base, _ = serve(budget=mode)
    assert _run(base).check("thinking_token_budget").data["class"] == klass


def test_native_finish_missing_warns(serve: Any) -> None:
    base, _ = serve(native=False)
    c = _run(base).check("native_finish_reason")
    assert c.status == "warn" and "finish_reason is reported" in c.detail


def test_bare_vllm_stop_reason_counts_as_exposed(serve: Any) -> None:
    """Owner report: a bare vLLM exposes repetition stops in its own `stop_reason` field."""
    base, _ = serve(native=False, vllm_stop_reason=True)
    c = _run(base).check("native_finish_reason")
    assert c.status == "ok" and "vLLM stop_reason" in c.detail


def test_dead_endpoint_is_unknown_not_raise() -> None:
    rep = run_preflight("http://127.0.0.1:1/v1", "cand", "k", timeout=2)
    # every NETWORK check is unknown; reasoning_profile is local (km's table, no call) and resolves
    assert all(c.status == "unknown" for c in rep.checks if c.id not in ("models", "reasoning_profile"))
    assert rep.check("reasoning_profile").status == "ok"
    assert rep.check("models").status == "unknown"


def test_window_between_the_extract_and_composer_floors_warns_without_blocking(serve: Any) -> None:
    """OI-1117: a window at the extraction floor but below the composer floor proposes D9 for the composer
    (warn, no suite blocked); per-key floors from kmpin.PRODUCTION_WINDOWS (no km.toml passed here)."""
    from kmeval import kmpin

    w = kmpin.PRODUCTION_WINDOWS[("extraction", "context_window_tokens")]
    base, _ = serve(window=w, default_thinks=False)
    rep = _run(base)
    c = rep.check("models")
    assert c.status == "warn" and c.blocks == []
    assert rep.d9_override == w and rep.d9_floors == {"composer.context_window_tokens": 131072}
    assert "extract" not in rep.blocked_suites
