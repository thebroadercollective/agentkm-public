"""L1-stub: determinism, thread safety, streaming, lifecycle."""

from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from km.claims.prompt import load_extractor_output_schema, render_extractor_call
from km.retrieval import composer as C
from km.retrieval import router
from km.retrieval.post_checks import citation_check

from kmeval.testing import Fault, FaultKind, FaultPlan, Step, StubServer, km_client_for, post_chat

PROMPTS = Path(__file__).resolve().parents[2] / "prompts"


def _bodies() -> list[dict]:
    """A mixed, multi-step request sequence (extract, router, composer, an unknown probe)."""
    chunks = [
        {
            "id": f"c{i}",
            "language": "en",
            "section": "S",
            "text": f"Pump P-{i} has a rated flow of {i}0 m3/h.",
        }
        for i in range(1, 5)
    ]
    extract = {
        "model": "km-extract-1",
        "messages": render_extractor_call(
            chunks, known_attributes=[], known_concepts=None, reference_plane=False
        ),
        "max_tokens": 8192,
        "temperature": 0.0,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "km_extractor_output",
                "schema": load_extractor_output_schema(),
                "strict": True,
            },
        },
    }
    blocks = [
        C.CiteBlock(
            cite_id=1,
            chunk_id=uuid.UUID(int=1),
            doc_id=uuid.UUID(int=2),
            text="P-1 is a pump.",
            doc_title="D",
            source_type="pdf",
            language="en",
            page=None,
            char_start=0,
            char_end=14,
            visual=False,
        )
    ]
    composer = {
        "model": "km-generate",
        "max_tokens": 10240,
        "temperature": 0.0,
        "messages": [
            {"role": "system", "content": (PROMPTS / "composer" / "v1.md").read_text(encoding="utf-8")},
            {"role": "user", "content": C._render_user_message("What is P-1?", "en", blocks)},
        ],
    }
    out = [extract, composer]
    for i in range(14):
        out.append(
            {
                "model": "km-generate",
                "messages": router.classify_messages(f"Question {i} about pumps?"),
                "max_tokens": 16,
                "temperature": 0.0,
            }
        )
    return out


def _run(plan: FaultPlan | None) -> list[bytes]:
    with StubServer(plan) as s:
        return [post_chat(s.base_url, b)[1] for b in _bodies()]


def test_determinism_two_runs_byte_identical() -> None:
    plan = FaultPlan(faults=[Fault(kind=FaultKind.REPLICATE_DISAGREE), Fault(kind=FaultKind.LENGTH, nth=3)])
    a, b = _run(plan), _run(plan)
    assert a == b
    assert _run(None) == _run(None)
    assert len(set(a)) == len(a)  # distinct requests => distinct bodies (ids are content-derived)


def test_sixteen_concurrent_requests() -> None:
    bodies = _bodies()
    assert len(bodies) == 16
    serial = _run(None)
    with StubServer() as s:
        with ThreadPoolExecutor(max_workers=16) as pool:
            got = list(pool.map(lambda b: post_chat(s.base_url, b), bodies))
        assert all(status == 200 for status, _ in got)
        assert [raw for _, raw in got] == serial
        reqs = s.requests
        assert len(reqs) == 16 and len(s.steps) == 16
        assert sorted(json.dumps(r, sort_keys=True) for r in reqs) == sorted(
            json.dumps(b, sort_keys=True) for b in bodies
        )
        assert s.steps.count(Step.ROUTER) == 14


def test_streaming_through_km_generate_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    with StubServer() as s:
        llm, cfg = km_client_for(s.base_url, monkeypatch)
        blocks = [
            C.CiteBlock(
                cite_id=1,
                chunk_id=uuid.uuid4(),
                doc_id=uuid.uuid4(),
                text="P-1 is a centrifugal pump.",
                doc_title="D",
                source_type="pdf",
                language="en",
                page=None,
                char_start=0,
                char_end=26,
                visual=False,
            )
        ]
        deltas: list[str] = []
        out = C.compose_answer(
            llm, cfg, query="What is P-1?", query_language="en", blocks=blocks, stream_cb=deltas.append
        )
        assert out == "".join(deltas) and len(deltas) > 1
        assert citation_check(out, blocks).ok
        assert s.requests[0]["stream"] is True


def test_streaming_reasoning_is_not_content(monkeypatch: pytest.MonkeyPatch) -> None:
    with StubServer() as s:
        llm, _ = km_client_for(s.base_url, monkeypatch)
        seen: list[int] = []
        out = llm.generate_stream(
            router.classify_messages("x?"),
            max_tokens=64,
            temperature=0.0,
            on_delta=lambda _f: None,
            on_reasoning=seen.append,
            extra_body={"chat_template_kwargs": {"enable_thinking": True}},
        )
        assert out == "point" and seen and seen[-1] > 0


def test_lifecycle_and_unknown_paths() -> None:
    s = StubServer()
    url = s.start()
    try:
        assert url.startswith("http://127.0.0.1:")
        assert httpx.get(url + "/nope").status_code == 404
        assert httpx.post(url + "/v1/embeddings", json={}).status_code == 404
        assert httpx.post(url + "/v1/chat/completions", content=b"{not json").status_code == 400
        status, raw = post_chat(url, {"model": "m", "messages": [{"role": "user", "content": "hi"}]})
        assert status == 200 and json.loads(raw)["choices"][0]["message"]["content"] == "OK"
    finally:
        s.stop()
    with pytest.raises(httpx.ConnectError):
        httpx.get(url + "/v1/models", timeout=1.0)
