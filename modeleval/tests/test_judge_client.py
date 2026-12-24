"""JudgeClient against a local fake OpenAI-compatible server (no model calls)."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from kmeval import db
from kmeval.judge import (
    JudgeClient,
    JudgeRequest,
    cache_key,
    extract_json_text,
    served_model_from_model_info,
)
from kmeval.judge import client as J

THINKING_TOKENS = J.THINKING_TOKENS
GOOD = json.dumps({"label": "S", "score": 1})


class Verdict(BaseModel):
    label: str
    score: int


class Fake:
    """Scripted server state: a queue of (status, content, headers) per POST; default = GOOD."""

    def __init__(self) -> None:
        self.script: list[tuple[int, str | None, dict[str, str]]] = []
        #: one dict per POST merged into the choice (a key "message" merges into the message); default none
        self.choice: list[dict[str, Any]] = []
        self.posts: list[dict[str, Any]] = []
        self.model_info: tuple[int, Any] = (
            200,
            {"data": [{"model_name": "km-verify", "litellm_params": {"model": "anthropic/claude-opus-5-5"}}]},
        )
        self.resp_model = "claude-opus-5-5"
        self.in_flight = 0
        self.max_in_flight = 0
        self.delay = 0.0
        self.lock = threading.Lock()


@pytest.fixture()
def fake() -> Iterator[tuple[Fake, str]]:
    state = Fake()

    class H(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

        def _send(self, code: int, body: Any, headers: dict[str, str] | None = None) -> None:
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(raw)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/model/info":
                code, body = state.model_info
                self._send(code, body)
            else:
                self._send(404, {"error": "no"})

        def do_POST(self) -> None:
            n = int(self.headers.get("content-length", 0))
            req = json.loads(self.rfile.read(n))
            with state.lock:
                state.posts.append(
                    {"path": self.path, "auth": self.headers.get("authorization"), "body": req}
                )
                state.in_flight += 1
                state.max_in_flight = max(state.max_in_flight, state.in_flight)
                step = state.script.pop(0) if state.script else (200, GOOD, {})
                extra = dict(state.choice.pop(0)) if state.choice else {}
            try:
                if state.delay:
                    time.sleep(state.delay)
                code, content, headers = step
                if code != 200:
                    self._send(code, {"error": "scripted"}, headers)
                    return
                message = {"content": content, **extra.pop("message", {})}
                self._send(
                    200,
                    {
                        "model": state.resp_model,
                        "choices": [{"index": 0, "finish_reason": "stop", "message": message, **extra}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 3},
                    },
                )
            finally:
                with state.lock:
                    state.in_flight -= 1

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield state, f"http://127.0.0.1:{srv.server_address[1]}/v1"
    finally:
        srv.shutdown()
        srv.server_close()


async def _nosleep(_s: float) -> None:
    return None


def _client(base: str, conn: Any = None, **kw: Any) -> JudgeClient:
    return JudgeClient(base_url=base, api_key="k", conn=conn, sleep=_nosleep, **kw)


def _req(item: str = "i1", out: Any = None, **kw: Any) -> JudgeRequest:
    return JudgeRequest(
        item_id=item,
        prompt_sha="p" * 64,
        messages=[{"role": "system", "content": "rubric"}, {"role": "user", "content": "judge this"}],
        candidate_output=out if out is not None else {"claims": [1, 2]},
        **kw,
    )


def test_request_shape_identity_and_parse(fake: tuple[Fake, str]) -> None:
    state, base = fake
    c = _client(base)
    [r] = c.judge_many([_req()], Verdict)
    assert r.ok and r.verdict == Verdict(label="S", score=1)
    assert c.judge_id == "km-verify=anthropic/claude-opus-5-5"
    assert c.identity_source == "model_info"
    assert r.judge_id == c.judge_id and r.served_model == "claude-opus-5-5"
    p = state.posts[0]
    assert p["path"] == "/v1/chat/completions"
    assert p["auth"] == "Bearer k"
    body = p["body"]
    assert body["model"] == "km-verify"
    assert not {"temperature", "top_p", "top_k"} & set(body)  # Claude rejects any sampling parameter
    assert body["max_tokens"] == 4096 + THINKING_TOKENS
    assert body["cache"] == {"no-cache": True}
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["strict"] is True
    assert r.usage == {"prompt_tokens": 10, "completion_tokens": 3}


def test_identity_falls_back_to_response_model(fake: tuple[Fake, str]) -> None:
    state, base = fake
    state.model_info = (404, {"error": "no"})
    c = _client(base)
    res = c.judge_many([_req("a"), _req("b"), _req("c")], Verdict)
    assert all(r.ok for r in res)
    assert c.judge_id == "km-verify=claude-opus-5-5"
    assert c.identity_source == "response"


def test_identity_drift_recorded(fake: tuple[Fake, str]) -> None:
    state, base = fake
    state.resp_model = "claude-other"
    c = _client(base)
    c.judge_many([_req()], Verdict)
    assert c.served_model == "anthropic/claude-opus-5-5"
    assert c.identity_drift == ["claude-other"]


def test_alias_echo_is_not_drift(fake: tuple[Fake, str]) -> None:
    """LiteLLM echoes the requested alias in ``model`` (observed live, session 139): not a drift."""
    state, base = fake
    state.resp_model = "km-verify"
    c = _client(base)
    res = c.judge_many([_req("a"), _req("b")], Verdict)
    assert all(r.ok for r in res)
    assert c.judge_id == "km-verify=anthropic/claude-opus-5-5"
    assert c.identity_drift == []


def test_engine_swap_behind_echoed_alias_is_a_drift(fake: tuple[Fake, str]) -> None:
    """Review p6 MINOR-3: the end-of-batch /model/info re-read catches an engine change behind the alias."""
    state, base = fake
    state.resp_model = "km-verify"
    c = _client(base)
    c.judge_many([_req("a")], Verdict)
    assert c.identity_drift == []
    state.model_info = (
        200,
        {"data": [{"model_name": "km-verify", "litellm_params": {"model": "anthropic/claude-other"}}]},
    )
    c.judge_many([_req("b")], Verdict)
    assert c.identity_drift == ["anthropic/claude-other"]
    assert c.judge_id == "km-verify=anthropic/claude-opus-5-5"


def test_repair_turn_then_valid(fake: tuple[Fake, str]) -> None:
    state, base = fake
    state.script = [(200, "not json at all", {}), (200, "```json\n" + GOOD + "\n```", {})]
    [r] = _client(base).judge_many([_req()], Verdict)
    assert r.ok and r.repaired and r.attempts == 2
    msgs = state.posts[1]["body"]["messages"]
    assert msgs[-2] == {"role": "assistant", "content": "not json at all"}
    assert "corrected JSON" in msgs[-1]["content"]
    assert r.usage == {"prompt_tokens": 20, "completion_tokens": 6}


def test_invalid_twice_fails_without_cache(fake: tuple[Fake, str], tmp_path: Path) -> None:
    state, base = fake
    conn = db.connect(tmp_path / "k.db")
    state.script = [(200, '{"label": 3}', {}), (200, '{"label": "S"}', {})]
    [r] = _client(base, conn).judge_many([_req()], Verdict)
    assert not r.ok and r.verdict is None and r.error and "invalid judge JSON" in r.error
    assert len(state.posts) == 2
    assert conn.execute("SELECT count(*) FROM judgements").fetchone()[0] == 0


def test_retries_429_and_5xx(fake: tuple[Fake, str]) -> None:
    state, base = fake
    state.script = [(429, None, {"retry-after": "1"}), (503, None, {}), (200, GOOD, {})]
    slept: list[float] = []

    async def rec(s: float) -> None:
        slept.append(s)

    c = JudgeClient(base_url=base, api_key="k", sleep=rec, backoff_s=0.5)
    [r] = c.judge_many([_req()], Verdict)
    assert r.ok and r.attempts == 3
    assert slept == [1.0, 1.0]  # Retry-After 1 s beats the 0.5 s backoff; then 0.5 * 2


def test_gives_up_after_retries(fake: tuple[Fake, str]) -> None:
    state, base = fake
    state.script = [(500, None, {})] * 10
    [r] = _client(base, max_retries=2).judge_many([_req()], Verdict)
    assert not r.ok and r.error and "gave up after 3" in r.error
    assert len(state.posts) == 3 and r.attempts == 3


def test_4xx_not_retried(fake: tuple[Fake, str]) -> None:
    state, base = fake
    state.script = [(400, None, {})]
    [r] = _client(base).judge_many([_req()], Verdict)
    assert not r.ok and r.error and "not retried" in r.error
    assert len(state.posts) == 1


def test_cache_hit_and_key(fake: tuple[Fake, str], tmp_path: Path) -> None:
    state, base = fake
    conn = db.connect(tmp_path / "k.db")
    c = _client(base, conn)
    [a] = c.judge_many([_req(out={"b": 1, "a": [1, "й"]})], Verdict)
    assert a.ok and not a.cached
    # same content, different key order: canonical JSON -> same key -> hit, no HTTP
    [b] = c.judge_many([_req(out={"a": [1, "й"], "b": 1})], Verdict)
    assert b.cached and b.verdict == a.verdict and b.attempts == 0
    assert len(state.posts) == 1
    key = cache_key(c.judge_id or "", "p" * 64, "i1", {"a": [1, "й"], "b": 1})
    row = conn.execute(
        "SELECT judge_id, prompt_sha, verdict FROM judgements WHERE cache_key = ?", (key,)
    ).fetchone()
    assert row["judge_id"] == "km-verify=anthropic/claude-opus-5-5"
    assert json.loads(row["verdict"]) == {"label": "S", "score": 1}
    # a different output, item or prompt sha misses
    c.judge_many([_req(out={"a": 2})], Verdict)
    c.judge_many([_req("i2", out={"a": [1, "й"], "b": 1})], Verdict)
    assert len(state.posts) == 3


def test_canary_bypasses_cache(fake: tuple[Fake, str], tmp_path: Path) -> None:
    state, base = fake
    conn = db.connect(tmp_path / "k.db")
    c = _client(base, conn)
    c.judge_many([_req()], Verdict)  # a cached ordinary judgement with the same key
    res = c.judge_many([_req(bypass_cache=True), _req(bypass_cache=True)], Verdict)
    assert all(r.ok and not r.cached for r in res)
    assert len(state.posts) == 3
    assert conn.execute("SELECT count(*) FROM judgements").fetchone()[0] == 1
    # a canary never writes: a fresh key judged only as a canary is not in the cache
    c.judge_many([_req("canary-x", bypass_cache=True)], Verdict)
    assert conn.execute("SELECT count(*) FROM judgements").fetchone()[0] == 1


def test_concurrency_bounded_and_order_kept(fake: tuple[Fake, str]) -> None:
    state, base = fake
    state.delay = 0.05
    reqs = [_req(f"i{k}") for k in range(12)]
    res = _client(base, concurrency=3).judge_many(reqs, Verdict)
    assert [r.item_id for r in res] == [f"i{k}" for k in range(12)]
    assert 1 < state.max_in_flight <= 3


def test_pure_helpers() -> None:
    assert extract_json_text('noise {"a": 1} tail') == '{"a": 1}'
    assert extract_json_text('```\n{"a": 1}\n```') == '{"a": 1}'
    body = {
        "data": [
            {"model_name": "km-verify", "litellm_params": {"model": "a/x"}},
            {"model_name": "km-verify", "litellm_params": {"model": "a/y"}},
        ]
    }
    assert served_model_from_model_info(body, "km-verify") is None  # ambiguous
    assert served_model_from_model_info({"data": body["data"][:1]}, "km-verify") == "a/x"
    assert served_model_from_model_info({"data": []}, "km-verify") is None
    assert served_model_from_model_info("junk", "km-verify") is None
    with pytest.raises(ValueError):
        JudgeClient(base_url="http://x", api_key=None, concurrency=0)


# ---------------------------------------------------------------------- stop reasons, limits, sampling

CUT = '{"label": "S", "sco'  # JSON that breaks off


def _nrows(conn: Any) -> int:
    return conn.execute("SELECT count(*) FROM judgements").fetchone()[0]


@pytest.mark.parametrize(
    ("choice", "kind"),
    [
        # what LiteLLM v1.108.31 sends for an Anthropic refusal: mapped reason + the raw one on the message
        (
            {
                "finish_reason": "content_filter",
                "message": {"provider_specific_fields": {"stop_reason": "refusal"}},
            },
            J.REFUSED,
        ),
        # its tool-emulated JSON path overwrites finish_reason with "stop"; only the message names the refusal
        ({"message": {"provider_specific_fields": {"stop_reason": "refusal"}}}, J.REFUSED),
        ({"finish_reason": "refusal"}, J.REFUSED),
        ({"finish_reason": "length"}, J.CUT_OFF),
        ({"provider_specific_fields": {"native_finish_reason": "max_tokens"}}, J.CUT_OFF),
        ({"native_finish_reason": "model_context_window_exceeded"}, J.CUT_OFF),
        ({"finish_reason": "pause_turn"}, J.UNKNOWN_STOP),
        ({"provider_specific_fields": {"stop_reason": "repetition_detected"}}, J.UNKNOWN_STOP),
    ],
)
def test_a_stopped_reply_is_no_verdict_even_when_it_parses(
    fake: tuple[Fake, str], tmp_path: Path, choice: dict[str, Any], kind: str
) -> None:
    """The content is a VALID verdict: only the stop reason says it must not be read. One call, no repair
    turn, nothing cached, its own error."""
    state, base = fake
    conn = db.connect(tmp_path / "k.db")
    state.choice = [choice]
    [r] = _client(base, conn).judge_many([_req()], Verdict)
    assert (r.ok, r.verdict, r.error_kind, r.not_judged) == (False, None, kind, True)
    assert r.error and "invalid judge JSON" not in r.error
    assert len(state.posts) == 1 and r.attempts == 1 and not r.repaired
    assert r.usage == {"prompt_tokens": 10, "completion_tokens": 3}  # it was billed: still counted
    assert _nrows(conn) == 0


def test_the_stop_errors_are_distinct(fake: tuple[Fake, str]) -> None:
    state, base = fake
    schema = {"finish_reason": "schema_enforcement_failed"}
    state.choice = [{"finish_reason": x} for x in ("refusal", "length", "odd")] + [schema, schema]
    res = [_client(base).judge_many([_req()], Verdict)[0] for _ in range(4)]
    assert len({r.error for r in res}) == 4
    assert "token limit" in (res[1].error or "") and "[odd]" in (res[2].error or "")


@pytest.mark.parametrize(
    "choice",
    [
        {},
        {"finish_reason": None},
        {"finish_reason": "end_turn"},
        {"provider_specific_fields": {"native_finish_reason": "stop_sequence", "stop_reason": None}},
        {"stop_reason": 151645},  # vLLM's stop-token id
        {"message": {"provider_specific_fields": None}},
    ],
)
def test_a_normal_or_unstated_stop_is_a_verdict(fake: tuple[Fake, str], choice: dict[str, Any]) -> None:
    state, base = fake
    state.choice = [choice]
    [r] = _client(base).judge_many([_req()], Verdict)
    assert r.ok and r.error is None and r.error_kind is None and not r.not_judged


@pytest.mark.parametrize(
    ("content", "choice"),
    [
        (CUT, {"finish_reason": "schema_enforcement_failed"}),
        (GOOD, {"provider_specific_fields": {"native_finish_reason": "schema_enforcement_failed"}}),
        (
            CUT,
            {},
        ),  # LiteLLM v1.108.31 maps the reason it does not know to "stop": the broken JSON is all there is
        ("", {}),
        (None, {}),
    ],
)
def test_schema_failure_resends_the_original_request_once(
    fake: tuple[Fake, str], tmp_path: Path, content: str | None, choice: dict[str, Any]
) -> None:
    state, base = fake
    conn = db.connect(tmp_path / "k.db")
    state.script = [(200, content, {})]
    state.choice = [choice]
    [r] = _client(base, conn).judge_many([_req()], Verdict)
    assert r.ok and not r.repaired and r.attempts == 2
    assert state.posts[0]["body"] == state.posts[1]["body"]  # the ORIGINAL request, never the broken text
    assert r.usage == {"prompt_tokens": 20, "completion_tokens": 6}
    assert _nrows(conn) == 1


def test_schema_failure_twice_is_its_own_error(fake: tuple[Fake, str], tmp_path: Path) -> None:
    state, base = fake
    conn = db.connect(tmp_path / "k.db")
    state.script = [(200, CUT, {}), (200, CUT, {})]
    [r] = _client(base, conn).judge_many([_req()], Verdict)
    assert (r.ok, r.error_kind, r.not_judged) == (False, J.SCHEMA_FAILED, True)
    assert "schema_enforcement_failed" in (r.error or "")
    assert len(state.posts) == 2 and _nrows(conn) == 0


def test_a_judgement_never_takes_more_than_two_turns(fake: tuple[Fake, str]) -> None:
    state, base = fake
    state.script = [(200, "not json at all", {}), (200, CUT, {})]
    [r] = _client(base).judge_many([_req()], Verdict)
    assert r.repaired and r.error_kind == J.SCHEMA_FAILED and len(state.posts) == 2
    state.script = [(200, CUT, {}), (200, "not json at all", {})]
    [r] = _client(base).judge_many([_req()], Verdict)
    assert not r.repaired and r.error_kind == J.INVALID_JSON and len(state.posts) == 4
    assert not r.not_judged  # an answer that does not parse is a wrong answer, as before


def test_transport_failure_kind(fake: tuple[Fake, str]) -> None:
    state, base = fake
    state.script = [(400, None, {})]
    [r] = _client(base).judge_many([_req()], Verdict)
    assert r.error_kind == J.TRANSPORT and not r.not_judged


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("", True),
        ("{", True),
        ('{"a": [1, ', True),
        ('```json\n{"a": "x', True),
        ('{"a": 1}', False),
        ('{"a": 1} and more', False),
        ('{"a": 1,}', False),  # malformed, not unfinished: the repair turn
        ("no json", False),
    ],
)
def test_cut_short(text: str, want: bool) -> None:
    assert J.cut_short(text) is want


def test_limits_and_sampling_can_be_stated(fake: tuple[Fake, str]) -> None:
    state, base = fake
    c = _client(base, temperature=0.0, thinking_tokens=0)
    c.judge_many([_req(max_tokens=300)], Verdict)
    assert state.posts[-1]["body"]["temperature"] == 0 and state.posts[-1]["body"]["max_tokens"] == 300
    _client(base).judge_many([_req(max_tokens=127_000)], Verdict)
    assert state.posts[-1]["body"]["max_tokens"] == 128_000  # never over the model's own limit
    with pytest.raises(ValueError):
        _client(base, thinking_tokens=-1)


def test_the_environment_wiring() -> None:
    env = {"KMEVAL_JUDGE_BASE_URL": "http://x/v1"}
    c = J.judge_from_env(env)
    assert c is not None and c.temperature is None and c.thinking_tokens == J.THINKING_TOKENS
    c = J.judge_from_env({**env, "KMEVAL_JUDGE_TEMPERATURE": "0", "KMEVAL_JUDGE_THINKING_TOKENS": "0"})
    assert c is not None and c.temperature == 0.0 and c.thinking_tokens == 0


def test_the_timeout_covers_the_largest_request() -> None:
    """The Anthropic SDK allows 3,600 s for 128,000 output tokens; the largest judge request must fit."""
    from kmeval.scoring.extract import JUDGE_MAX_TOKENS_CAP

    c = JudgeClient(base_url="http://x", api_key=None)
    assert c.timeout_s > 3600 * (JUDGE_MAX_TOKENS_CAP + J.THINKING_TOKENS) / J.MODEL_MAX_OUTPUT_TOKENS
    t = c._client().timeout  # noqa: SLF001
    assert (t.read, t.connect) == (J.TIMEOUT_S, J.CONNECT_TIMEOUT_S)


# ------------------------------------------------------------------------- sends that may have been billed

BROKEN = '{"label":'
#: one step = (what happens, seconds it takes): an httpx error name, an HTTP status, or a reply text
Step = tuple[str | int, float]
QUICK, SLOW = 0.2, J.SLOW_FAILURE_S


def _sends(*steps: Step, **kw: Any) -> tuple[int, Any]:
    """Judge one request against scripted sends (the last step repeats); returns (sends, result)."""
    now = 0.0
    sends = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal now, sends
        if req.method == "GET":
            info = {"model_name": "km-verify", "litellm_params": {"model": "anthropic/claude-opus-5-6"}}
            return httpx.Response(200, json={"data": [info]})
        what, took = steps[min(sends, len(steps) - 1)]
        sends += 1
        now += took
        if isinstance(what, int):
            return httpx.Response(what, json={})
        if what == "not json":
            return httpx.Response(200, text="<html>")
        if hasattr(httpx, what):
            raise getattr(httpx, what)("x", request=req)
        choice = {"index": 0, "finish_reason": "stop", "message": {"content": what}}
        return httpx.Response(200, json={"model": "km-verify", "choices": [choice]})

    c = _client("http://judge.test/v1", transport=httpx.MockTransport(handler), clock=lambda: now, **kw)
    [r] = c.judge_many([_req()], Verdict)
    return sends, r


@pytest.mark.parametrize(
    "step",
    [
        ("ReadTimeout", 690.0),
        ("ReadTimeout", QUICK),
        (408, QUICK),
        (504, QUICK),
        (500, SLOW),
        (503, SLOW),
        ("RemoteProtocolError", SLOW),
        ("ReadError", SLOW),
        ("not json", QUICK),
    ],
)
def test_a_send_that_may_have_been_billed_is_sent_again_once(step: Step) -> None:
    sends, r = _sends(step)
    assert (sends, r.ok, r.error_kind, r.attempts) == (2, False, "transport", 2)
    assert "may have been billed" in r.error
    sends, r = _sends(step, (GOOD, QUICK))  # and the one re-send is used when it helps
    assert (sends, r.ok) == (2, True)


@pytest.mark.parametrize(
    "step",
    [
        ("ConnectError", QUICK),
        ("ConnectTimeout", SLOW),
        ("PoolTimeout", SLOW),
        ("RemoteProtocolError", QUICK),
        (429, SLOW),
        (529, SLOW),
        (500, QUICK),
        (503, QUICK),
    ],
)
def test_a_send_that_was_not_generated_keeps_its_five_retries(step: Step) -> None:
    sends, r = _sends(step)
    assert (sends, r.ok, r.error_kind) == (6, False, "transport")
    assert _sends(*[step] * 5, (GOOD, QUICK))[1].ok


@pytest.mark.parametrize(
    "steps",
    [
        [("ReadTimeout", 690.0), (BROKEN, QUICK), ("ReadTimeout", 690.0)],
        [(504, QUICK), ('{"a": 1}', QUICK), (408, QUICK)],
        [(BROKEN, QUICK), ("ReadTimeout", 690.0), ("ReadTimeout", 690.0)],
        [("ReadTimeout", 690.0), (BROKEN, QUICK), (GOOD, QUICK)],
    ],
)
def test_both_turns_share_the_one_resend(steps: list[Step]) -> None:
    """The review's worst case (5 timeouts, broken, 5 timeouts, ok) made 12 sends; 3 is now the most."""
    sends, r = _sends(*steps)
    assert sends == 3 and r.attempts == 3
    assert r.ok is (steps[-1][0] == GOOD)


def test_the_raw_stop_reasons_are_reported(fake: tuple[Fake, str]) -> None:
    state, base = fake
    state.choice = [
        {"finish_reason": "stop"},
        {
            "finish_reason": "content_filter",
            "message": {"provider_specific_fields": {"stop_reason": "refusal"}},
        },
    ]
    c = _client(base)
    assert c.judge_many([_req()], Verdict)[0].stop_reasons == ("stop",)
    r = c.judge_many([_req()], Verdict)[0]
    assert r.not_judged and set(r.stop_reasons) == {"content_filter", "refusal"}
