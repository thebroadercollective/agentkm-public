"""A streamed call (the conversation composer's draft): km gets the frames, the record one whole
completion."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from kmeval import db
from kmeval.capture.transport import stream_payload
from kmeval.scoring.core import output_tokens, sum_reported
from tests.test_capture_transport import _conn, _transport

FRAMES = [
    {"id": "x", "choices": [{"index": 0, "delta": {"role": "assistant", "reasoning_content": "hm"}}]},
    {"choices": [{"index": 0, "delta": {"content": "Насос "}}]},
    {"choices": [{"index": 0, "delta": {"content": "[1]."}}]},
    {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop", "stop_reason": None}]},
    {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 9}},
]
SSE = ": ping\n\n" + "".join(f"data: {json.dumps(f)}\n\n" for f in FRAMES) + "data: [DONE]\n\n"


def _post(tmp_path: Path, text: str) -> tuple[bytes, dict, list[dict]]:
    sent: list[dict] = []

    def inner(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=text.encode())

    conn = _conn(tmp_path)
    client = httpx.Client(transport=_transport(conn, httpx.MockTransport(inner)))
    body = {"model": "km-generate", "messages": [], "stream": True}
    with client.stream("POST", "http://gw/v1/chat/completions", json=body) as r:
        got = r.read()
    return got, dict(conn.execute("SELECT * FROM calls").fetchone()), sent


def test_a_stream_is_recorded_whole_and_passed_through(tmp_path: Path) -> None:
    assert stream_payload("data: {not json\n\n") is None
    got, row, sent = _post(tmp_path, SSE)
    assert got == SSE.encode()
    msg = json.loads(row["response"])["choices"][0]["message"]
    assert msg["content"] == "Насос [1]." and msg["reasoning_content"] == "hm"
    assert (row["finish_reason"], row["completion_tokens"]) == ("stop", 9)
    # the recorded body is km's; the usage frame is asked for on the forwarded one only
    assert "stream_options" not in json.loads(row["request"])
    assert sent[0]["stream_options"] == {"include_usage": True} and sent[0]["stream"] is True


def _sse(*frames: Any, done: bool = True) -> str:
    return "".join(f"data: {json.dumps(f)}\n\n" for f in frames) + ("data: [DONE]\n\n" if done else "")


TEXT = {"choices": [{"index": 0, "delta": {"content": "The pump runs"}}]}
END = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("data: {not json\n\n", "could not be read"),
        (_sse(TEXT, done=False), "without a finish reason"),
        (_sse(TEXT), "without a finish reason"),
        (_sse(TEXT, {"error": {"message": "boom"}}), "error inside the stream"),
        (_sse(TEXT, {"error": {"message": "boom"}}, END), "error inside the stream"),
    ],
)
def test_a_cut_or_failed_stream_is_a_call_error(tmp_path: Path, text: str, why: str) -> None:
    """Never a whole answer: km sees a dropped connection, and the call says why."""
    with pytest.raises(httpx.RemoteProtocolError, match=why):
        _post(tmp_path, text)
    row = dict(db.connect(tmp_path / "k.db").execute("SELECT * FROM calls").fetchone())
    assert why in row["error"] and row["status_code"] == 200 and row["response"]


def test_an_answer_that_mentions_an_error_is_whole(tmp_path: Path) -> None:
    said = {"choices": [{"index": 0, "delta": {"content": 'the "error" field'}}]}
    _got, row, _sent = _post(tmp_path, _sse(said, END, done=False))
    assert row["error"] is None and row["finish_reason"] == "stop"


def test_a_serve_without_stream_options_is_asked_as_production_asks(tmp_path: Path) -> None:
    sent: list[dict] = []

    def inner(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        if "stream_options" in sent[-1]:
            return httpx.Response(400, json={"error": {"message": "Unrecognized argument: stream_options"}})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=_sse(TEXT, END))

    conn = _conn(tmp_path)
    url = f"http://old-serve-{tmp_path.name}/v1"
    client = httpx.Client(transport=_transport(conn, httpx.MockTransport(inner), candidate_base_url=url))
    body = {"model": "km-generate", "messages": [], "stream": True}
    for _ in range(2):
        assert client.post("http://gw/v1/chat/completions", json=body).status_code == 200
    # refused once, then sent as km built it; the serve is not asked for a count again
    assert ["stream_options" in b for b in sent] == [True, False, False]
    rows = [dict(r) for r in conn.execute("SELECT * FROM calls ORDER BY id")]
    assert [(r["status_code"], r["error"], r["completion_tokens"]) for r in rows] == [(200, None, None)] * 2


def test_another_refusal_is_passed_on(tmp_path: Path) -> None:
    def inner(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "context too long"}})

    client = httpx.Client(transport=_transport(_conn(tmp_path), httpx.MockTransport(inner)))
    r = client.post("http://gw/v1/chat/completions", json={"model": "m", "messages": [], "stream": True})
    assert r.status_code == 400


def test_tokens_that_were_not_reported_are_no_figure() -> None:
    ok = {"status_code": 200, "error": None, "completion_tokens": 5}
    silent = {**ok, "completion_tokens": None}
    failed = {"status_code": 500, "error": "HTTP 500", "completion_tokens": None}
    assert output_tokens([ok, ok, failed]) == 10 and output_tokens([]) == 0
    assert output_tokens([ok, silent]) is None
    assert sum_reported([1, 2.5]) == 3.5 and sum_reported([1, None]) is None
