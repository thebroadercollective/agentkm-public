"""CaptureTransport: alias rewrite, candidate auth, recording, passthrough, error path (plan §3.1)."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import httpx
import pytest

from kmeval import db
from kmeval.capture.transport import CaptureTransport


def _conn(tmp_path: Path):
    conn = db.connect(tmp_path / "k.db")
    conn.execute(
        "INSERT INTO runs (id, created_at, status, model_name, quantization, endpoint_url, candidate_model,"
        " suites,"
        " pack_ids, km_sha) VALUES ('r','0','queued','m','q','u','cand','[]','{}','s')"
    )
    return conn


def _chat_response(req: httpx.Request) -> httpx.Response:
    body = json.loads(req.content)
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": f"echo {body['model']}"},
                    "provider_specific_fields": {
                        "native_finish_reason": "repetition",
                        "stop_reason": "repetition_detected",
                    },
                }
            ],
            "usage": {
                "prompt_tokens": 3,
                "completion_tokens": 9,
                "completion_tokens_details": {"reasoning_tokens": 4},
            },
        },
    )


def _transport(conn, inner, **kw) -> CaptureTransport:
    args = {
        "run_id": "r",
        "suite": "generate",
        "item_id": "i1",
        "conn": conn,
        "candidate_base_url": "http://cand.example:9/v1/",
        "candidate_model": "cand-served",
        "api_key": "sk-cand",
        "semaphore": threading.Semaphore(2),
        "inner": inner,
        "classify_table": {},
    }
    args.update(kw)
    return CaptureTransport(**args)


def test_rewrites_forwards_and_records(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return _chat_response(req)

    t = _transport(conn, httpx.MockTransport(handler))
    client = httpx.Client(transport=t)
    body = {"model": "km-generate", "messages": [{"role": "user", "content": "q"}], "max_tokens": 5}
    r = client.post(
        "http://127.0.0.1:1/v1/chat/completions", json=body, headers={"Authorization": "Bearer km-key"}
    )
    assert r.json()["choices"][0]["message"]["content"] == "echo cand-served"
    (fwd,) = seen
    assert str(fwd.url) == "http://cand.example:9/v1/chat/completions"
    assert fwd.headers["authorization"] == "Bearer sk-cand"
    assert json.loads(fwd.content)["model"] == "cand-served"
    (row,) = conn.execute("SELECT * FROM calls").fetchall()
    assert row["alias"] == "km-generate"
    assert json.loads(row["request"]) == body  # as km built it, alias kept
    assert (row["prompt_tokens"], row["completion_tokens"], row["reasoning_tokens"]) == (3, 9, 4)
    assert row["finish_reason"] == "stop"
    assert json.loads(row["native_finish"]) == {
        "native_finish_reason": "repetition",
        "stop_reason": "repetition_detected",
    }
    assert row["step"] == "unknown" and row["seq"] == 0 and row["status_code"] == 200
    assert row["ended_at"] >= row["started_at"]


def test_non_chat_passes_through_unrecorded(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    t = _transport(conn, httpx.MockTransport(lambda req: httpx.Response(200, json={"path": req.url.path})))
    r = httpx.Client(transport=t).get("http://127.0.0.1:1/model/info")
    assert r.json() == {"path": "/model/info"}
    assert conn.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 0


def test_transport_error_is_recorded_and_reraised(tmp_path: Path) -> None:
    conn = _conn(tmp_path)

    def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=req)

    t = _transport(conn, httpx.MockTransport(boom))
    with pytest.raises(httpx.ReadTimeout):
        httpx.Client(transport=t).post("http://h/v1/chat/completions", json={"model": "km-generate"})
    (row,) = conn.execute("SELECT * FROM calls").fetchall()
    assert row["error"].startswith("ReadTimeout") and row["response"] is None


def test_http_error_status_and_non_json_body(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    t = _transport(conn, httpx.MockTransport(lambda req: httpx.Response(503, text="upstream down")))
    r = httpx.Client(transport=t).post("http://h/v1/chat/completions", json={"model": "km-extract-1"})
    assert r.status_code == 503
    (row,) = conn.execute("SELECT * FROM calls").fetchall()
    assert row["status_code"] == 503 and row["error"] == "HTTP 503"
    assert json.loads(row["response"]) == {"_raw": "upstream down"}


def test_seq_continues_after_existing_rows(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    inner = httpx.MockTransport(_chat_response)
    for _ in range(2):
        t = _transport(conn, inner)
        httpx.Client(transport=t).post("http://h/v1/chat/completions", json={"model": "km-generate"})
    assert [r[0] for r in conn.execute("SELECT seq FROM calls ORDER BY id")] == [0, 1]


def test_semaphore_bounds_concurrency(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    active, peak, lock = [0], [0], threading.Lock()
    gate = threading.Event()

    def slow(req: httpx.Request) -> httpx.Response:
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        gate.wait(0.2)
        with lock:
            active[0] -= 1
        return _chat_response(req)

    t = _transport(conn, httpx.MockTransport(slow), semaphore=threading.Semaphore(2))
    client = httpx.Client(transport=t)
    threads = [
        threading.Thread(
            target=lambda: client.post("http://h/v1/chat/completions", json={"model": "km-generate"})
        )
        for _ in range(6)
    ]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert peak[0] == 2
    assert sorted(r[0] for r in conn.execute("SELECT seq FROM calls")) == list(range(6))


def test_truncate_system_corrupts_forwarded_body_only(tmp_path: Path) -> None:
    """T-CORRUPT (calibration C3): the candidate gets a quarter of each system prompt; km's body is kept."""
    conn = _conn(tmp_path)
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return _chat_response(req)

    t = _transport(conn, httpx.MockTransport(handler), corrupt="truncate-system")
    sysmsg = "S" * 40
    body = {
        "model": "km-extract",
        "messages": [{"role": "system", "content": sysmsg}, {"role": "user", "content": "u"}],
    }
    httpx.Client(transport=t).post("http://127.0.0.1:1/v1/chat/completions", json=body)
    fwd = json.loads(seen[0].content)
    assert fwd["messages"] == [{"role": "system", "content": "S" * 10}, {"role": "user", "content": "u"}]
    (row,) = conn.execute("SELECT request FROM calls").fetchall()
    assert json.loads(row["request"]) == body


def test_unknown_corruption_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        _transport(_conn(tmp_path), httpx.MockTransport(_chat_response), corrupt="bogus")


def test_drop_system_removes_system_messages(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return _chat_response(req)

    t = _transport(conn, httpx.MockTransport(handler), corrupt="drop-system")
    body = {
        "model": "km-generate",
        "messages": [{"role": "system", "content": "S"}, {"role": "user", "content": "u"}],
    }
    httpx.Client(transport=t).post("http://127.0.0.1:1/v1/chat/completions", json=body)
    assert json.loads(seen[0].content)["messages"] == [{"role": "user", "content": "u"}]


def test_rotate_chunks_swaps_texts_between_ids() -> None:
    from kmeval.capture.transport import rotate_chunks

    u = 'A\n<chunk id="1" language="en">one</chunk>\n<chunk id="2" language="en">two\nlines</chunk>\nZ'
    out = rotate_chunks(
        [{"role": "system", "content": "<chunk id='s'>x</chunk>"}, {"role": "user", "content": u}]
    )
    assert out[0]["content"] == "<chunk id='s'>x</chunk>"
    assert (
        out[1]["content"]
        == 'A\n<chunk id="1" language="en">two\nlines</chunk>\n<chunk id="2" language="en">one</chunk>\nZ'
    )
    single = [{"role": "user", "content": '<chunk id="1">only</chunk>'}]
    assert rotate_chunks(single) == single


def test_keyless_endpoint_gets_no_authorization_header(tmp_path: Path) -> None:
    """A candidate with no API key (a bare vLLM) gets no empty "Bearer " header (h11 rejects it)."""
    conn = _conn(tmp_path)
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return _chat_response(req)

    t = _transport(conn, httpx.MockTransport(handler), api_key="")
    httpx.Client(transport=t).post(
        "http://127.0.0.1:1/v1/chat/completions", json={"model": "km-generate", "messages": []}
    )
    assert "authorization" not in seen[0].headers
