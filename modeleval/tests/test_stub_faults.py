"""L1-stub: every injectable fault has its wire shape; km's own client/parsers see it as in production."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import httpx
import pytest
from km.claims.adjudication.features import SideFacts
from km.claims.adjudication.packs import (
    Pack,
    PackSide,
    build_prompt,
    parse_batch_decisions,
    short_batch_diagnostic,
)
from km.common.llm import LLMError, thinking_kwargs
from km.retrieval import composer as C
from km.retrieval import router
from km.retrieval.post_checks import citation_check

from kmeval.testing import Fault, FaultKind, FaultPlan, Features, Step, StubServer, km_client_for, post_chat

PROMPTS = Path(__file__).resolve().parents[2] / "prompts"


def _router_body(q: str = "What is the rated flow of P-101?", extra: dict | None = None) -> dict:
    return {
        "model": "km-generate",
        "messages": router.classify_messages(q),
        "max_tokens": 64,
        "temperature": 0.0,
        **(extra or {}),
    }


def _one(stub: StubServer, body: dict) -> tuple[int, dict]:
    status, raw = post_chat(stub.base_url, body)
    return status, json.loads(raw)


def _plan(*faults: Fault, **features: object) -> FaultPlan:
    return FaultPlan(faults=list(faults), features=Features.model_validate(features))


def _blocks() -> list[C.CiteBlock]:
    texts = ["The pump P-101 has a rated flow of 120 m3/h.", "The housing of P-101 is cast iron."]
    return [
        C.CiteBlock(
            cite_id=i,
            chunk_id=uuid.uuid4(),
            doc_id=uuid.uuid4(),
            text=t,
            doc_title="Doc",
            source_type="pdf",
            language="en",
            page=None,
            char_start=0,
            char_end=len(t),
            visual=False,
        )
        for i, t in enumerate(texts, start=1)
    ]


def _chunk(text: str) -> dict:
    cid = uuid.uuid4()
    return {
        "id": str(cid),
        "chunk_id": cid,
        "language": "en",
        "section": "Spec",
        "text": text,
        "char_start": 0,
        "char_end": len(text),
        "kind": "text",
        "token_count": 20,
    }


# ------------------------------------------------------------------------------------- invalid JSON -> repair
def test_invalid_json_then_valid_on_repair(monkeypatch: pytest.MonkeyPatch) -> None:
    from km.claims.extract import extract_chunks

    with StubServer(_plan(Fault(kind=FaultKind.INVALID_JSON_THEN_VALID_ON_REPAIR, step=Step.EXTRACT))) as s:
        llm, cfg = km_client_for(s.base_url, monkeypatch)
        text = "The pump P-101 has a rated flow of 120 m3/h at 25 C."
        ch = _chunk(text)
        payloads, counters = extract_chunks(
            llm, cfg.toml, [ch], known_attributes=[], known_concepts=None, canon_text=text
        )
        assert counters["repair_retries"] == 1
        assert counters["json_validity"] == 1.0
        assert len(payloads[ch["chunk_id"]]["claims"]) == 1
        reqs = s.requests
        assert len(reqs) == 2
        # the unit-indexed mode's repair is the original request again (unit_extract.unit_request), no extra
        # turn
        assert reqs[1]["messages"] == reqs[0]["messages"]
        assert [m["role"] for m in reqs[1]["messages"]] == ["system", "user"]


# -------------------------------------------------------------------------------------- finish-reason faults
def test_length(monkeypatch: pytest.MonkeyPatch) -> None:
    with StubServer(_plan(Fault(kind=FaultKind.LENGTH))) as s:
        status, resp = _one(s, _router_body("Compare everything about the pumps"))
        assert status == 200
        choice = resp["choices"][0]
        assert choice["finish_reason"] == "length"
        assert choice["message"]["content"] == "synt"  # "synthesis" cut in half
        llm, _ = km_client_for(s.base_url, monkeypatch)
        text, finish, _stop = llm.generate_verbose(
            router.classify_messages("Compare everything"), max_tokens=64
        )
        assert finish == "length" and text


def test_repetition(monkeypatch: pytest.MonkeyPatch) -> None:
    with StubServer(_plan(Fault(kind=FaultKind.REPETITION))) as s:
        status, resp = _one(s, _router_body())
        choice = resp["choices"][0]
        assert choice["finish_reason"] == "stop"  # gateway-style
        assert choice["provider_specific_fields"] == {
            "native_finish_reason": "repetition",
            "stop_reason": "repetition_detected",
        }
        llm, _ = km_client_for(s.base_url, monkeypatch)
        _text, finish, stop = llm.generate_verbose(router.classify_messages("x?"), max_tokens=512)
        assert (finish, stop) == ("repetition", "repetition_detected")


def test_missing_finish_reason() -> None:
    with StubServer(_plan(Fault(kind=FaultKind.MISSING_FINISH_REASON))) as s:
        _, resp = _one(s, _router_body())
        assert "finish_reason" not in resp["choices"][0]
        assert resp["choices"][0]["message"]["content"] == "point"


def test_native_finish_reason_feature() -> None:
    with StubServer(_plan(native_finish_reason=True)) as s:
        _, resp = _one(s, _router_body())
        assert resp["choices"][0]["provider_specific_fields"] == {
            "native_finish_reason": "stop",
            "stop_reason": None,
        }
    with StubServer() as s:
        _, resp = _one(s, _router_body())
        assert "provider_specific_fields" not in resp["choices"][0]


# -------------------------------------------------------------------------------------- content faults
def test_think_leak() -> None:
    with StubServer(_plan(Fault(kind=FaultKind.THINK_LEAK))) as s:
        _, resp = _one(s, _router_body())
        content = resp["choices"][0]["message"]["content"]
        assert content.startswith("<think>") and "</think>" in content and content.endswith("point")
        assert router.parse_verdict(content, grammar=True) == "point"  # the closed-set parse refuses a leak


@pytest.mark.parametrize("ctk", [None, {"enable_thinking": False}])
def test_reasoning_when_disabled(ctk: dict | None) -> None:
    extra = {} if ctk is None else {"chat_template_kwargs": ctk}
    with StubServer(_plan(Fault(kind=FaultKind.REASONING_WHEN_DISABLED))) as s:
        _, resp = _one(s, _router_body(extra=extra))
        msg = resp["choices"][0]["message"]
        assert msg.get("reasoning_content")
        assert resp["usage"]["completion_tokens_details"]["reasoning_tokens"] > 0
    with StubServer() as s:  # control: no fault => no reasoning while thinking is off
        _, resp = _one(s, _router_body(extra=extra))
        assert "reasoning_content" not in resp["choices"][0]["message"]
        assert resp["usage"]["completion_tokens_details"]["reasoning_tokens"] == 0


def test_empty_content(monkeypatch: pytest.MonkeyPatch) -> None:
    with StubServer(_plan(Fault(kind=FaultKind.EMPTY_CONTENT))) as s:
        _, resp = _one(s, _router_body())
        assert resp["choices"][0]["message"]["content"] == ""
        llm, _ = km_client_for(s.base_url, monkeypatch)
        assert llm.generate(router.classify_messages("x?"), max_tokens=16) == ""


# -------------------------------------------------------------------------------------- transport faults
def test_http_429_then_ok_through_km_client(monkeypatch: pytest.MonkeyPatch) -> None:
    with StubServer(_plan(Fault(kind=FaultKind.HTTP_429, nth=1))) as s:
        status, _ = post_chat(s.base_url, _router_body())
        assert status == 429
        status, resp = _one(s, _router_body())
        assert status == 200 and resp["choices"][0]["message"]["content"] == "point"
    with StubServer(_plan(Fault(kind=FaultKind.HTTP_429, nth=1))) as s:
        llm, _ = km_client_for(s.base_url, monkeypatch)
        assert llm.generate(router.classify_messages("x?"), max_tokens=16) == "point"
        assert len(s.requests) == 2


def test_http_500_exhausts_km_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    with StubServer(_plan(Fault(kind=FaultKind.HTTP_500, nth=1, repeat=3))) as s:
        status, raw = post_chat(s.base_url, _router_body())
        assert status == 500 and b"error" in raw
    with StubServer(_plan(Fault(kind=FaultKind.HTTP_500))) as s:
        llm, _ = km_client_for(s.base_url, monkeypatch)
        with pytest.raises((LLMError, httpx.HTTPStatusError)):
            llm.generate(router.classify_messages("x?"), max_tokens=16)
        assert len(s.requests) == 3  # km's x3 ladder


def test_timeout() -> None:
    with StubServer(_plan(Fault(kind=FaultKind.TIMEOUT, nth=1, delay_s=1.5))) as s:
        with pytest.raises(httpx.ReadTimeout):
            httpx.post(f"{s.base_url}/v1/chat/completions", json=_router_body(), timeout=0.3)
        status, resp = _one(s, _router_body())  # nth=1 only: the next call is prompt
        assert status == 200


# -------------------------------------------------------------------------------------- composer regeneration
def test_uncited_then_cited(monkeypatch: pytest.MonkeyPatch) -> None:
    with StubServer(_plan(Fault(kind=FaultKind.UNCITED_THEN_CITED, step=Step.COMPOSER))) as s:
        llm, cfg = km_client_for(s.base_url, monkeypatch)
        blocks = _blocks()
        draft = C.compose_answer(llm, cfg, query="What is P-101?", query_language="en", blocks=blocks)
        first = citation_check(draft, blocks)
        assert not first.ok and len(first.uncited_sentences) == 1
        regen = C.compose_answer(
            llm,
            cfg,
            query="What is P-101?",
            query_language="en",
            blocks=blocks,
            feedback="Every sentence must end with a citation.",
        )
        assert citation_check(regen, blocks).ok
        assert "<correction>" in s.requests[1]["messages"][-1]["content"]


# -------------------------------------------------------------------------------------- adjudication faults
def _packs(n: int = 3) -> list[Pack]:
    def side(eid: str, name: str) -> PackSide:
        return PackSide(
            facts=SideFacts(
                entity_id=eid,
                canonical_name=name,
                entity_class="instance",
                entity_type="device",
                status="active",
            )
        )

    return [
        Pack(item_id=f"it-{i}", left=side(f"l{i}", f"Pump {i}"), right=side(f"r{i}", f"Valve {i}"))
        for i in range(n)
    ]


def _adj_body() -> dict:
    return {
        "model": "km-adjudication",
        "messages": build_prompt(_packs()),
        "max_tokens": 4096,
        "temperature": 0.0,
        **thinking_kwargs(False),
    }


def test_short_batch() -> None:
    with StubServer(_plan(Fault(kind=FaultKind.SHORT_BATCH, step=Step.MERGE))) as s:
        _, resp = _one(s, _adj_body())
        ids = [p.item_id for p in _packs()]
        bp = parse_batch_decisions(resp["choices"][0]["message"]["content"], ids)
        assert set(bp.rows) == set(ids[:-1])
        assert short_batch_diagnostic(0, sent=len(ids), parsed=bp.strict_matched) is not None


def test_replicate_disagree() -> None:
    plan = _plan(Fault(kind=FaultKind.REPLICATE_DISAGREE, target_id="it-1"))
    with StubServer(plan) as s:
        ids = [p.item_id for p in _packs()]
        runs = []
        for _ in range(3):
            _, resp = _one(s, _adj_body())
            runs.append(parse_batch_decisions(resp["choices"][0]["message"]["content"], ids).rows)
        verdicts = [r["it-1"]["verdict"] for r in runs]
        assert verdicts == ["merge", "reject", "merge"]
        assert all(r["it-0"] == runs[0]["it-0"] and r["it-2"] == runs[0]["it-2"] for r in runs)


# -------------------------------------------------------------------------------------- targeting
def test_nth_targets_only_the_matching_step() -> None:
    plan = _plan(Fault(kind=FaultKind.EMPTY_CONTENT, step=Step.ROUTER, nth=2))
    with StubServer(plan) as s:
        _, adj = _one(s, _adj_body())  # not a router call: neither fires nor counts
        assert adj["choices"][0]["message"]["content"]
        got = [_one(s, _router_body())[1]["choices"][0]["message"]["content"] for _ in range(3)]
        assert got == ["point", "", "point"]
        assert s.steps == [Step.MERGE, Step.ROUTER, Step.ROUTER, Step.ROUTER]


# -------------------------------------------------------------------------------------- features (preflight)
_ENUM_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["color"],
    "properties": {"color": {"type": "string", "enum": ["teal", "mauve"]}},
}


def _probe_body(**extra: object) -> dict:
    return {
        "model": "cand",
        "messages": [{"role": "user", "content": "Reply with the color red as JSON."}],
        "max_tokens": 64,
        "temperature": 0.0,
        **extra,
    }


def _strict_rf() -> dict:
    return {
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "probe", "schema": _ENUM_SCHEMA, "strict": True},
        }
    }


@pytest.mark.parametrize("mode", ["honor", "ignore", "reject"])
def test_feature_strict_response_format(mode: str) -> None:
    with StubServer(_plan(strict_response_format=mode)) as s:
        status, resp = _one(s, _probe_body(**_strict_rf()))
        if mode == "reject":
            assert status == 400
            return
        content = resp["choices"][0]["message"]["content"]
        if mode == "honor":
            assert json.loads(content) == {"color": "teal"}
        else:
            with pytest.raises(ValueError):
                json.loads(content)


@pytest.mark.parametrize("mode", ["honor", "ignore", "reject"])
def test_feature_repetition_detection(mode: str) -> None:
    rd = {"repetition_detection": {"max_pattern_size": 5, "min_pattern_size": 1, "min_count": 8}}
    body = {
        "model": "cand",
        "messages": [{"role": "user", "content": "Repeat the word 'ok' 40 times."}],
        "max_tokens": 256,
        "temperature": 0.0,
        **rd,
    }
    with StubServer(_plan(repetition_detection=mode)) as s:
        status, resp = _one(s, body)
        if mode == "reject":
            assert status == 400
            return
        choice = resp["choices"][0]
        words = choice["message"]["content"].split()
        if mode == "honor":
            assert len(words) == 8
            assert choice["provider_specific_fields"]["stop_reason"] == "repetition_detected"
        else:
            assert len(words) == 40 and "provider_specific_fields" not in choice


@pytest.mark.parametrize("mode", ["honor", "ignore", "reject"])
def test_feature_thinking_token_budget(mode: str) -> None:
    body = _probe_body(chat_template_kwargs={"enable_thinking": True}, thinking_token_budget=64)
    with StubServer(_plan(thinking_token_budget=mode)) as s:
        status, resp = _one(s, body)
        if mode == "reject":
            assert status == 400
            return
        rt = resp["usage"]["completion_tokens_details"]["reasoning_tokens"]
        assert rt == (64 if mode == "honor" else 512)
        assert resp["choices"][0]["message"]["reasoning_content"]


@pytest.mark.parametrize(
    ("default", "ctk", "thinks"),
    [
        (False, None, False),
        (True, None, True),
        (True, {"enable_thinking": False}, False),
        (False, {"enable_thinking": True}, True),
    ],
)
def test_feature_thinking_default(default: bool, ctk: dict | None, thinks: bool) -> None:
    extra = {} if ctk is None else {"chat_template_kwargs": ctk}
    with StubServer(_plan(thinking_default=default)) as s:
        _, resp = _one(s, _probe_body(**extra))
        assert ("reasoning_content" in resp["choices"][0]["message"]) is thinks
