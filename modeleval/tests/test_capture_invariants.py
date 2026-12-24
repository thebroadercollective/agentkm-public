"""Wire invariants catch each production request property being broken (plan §3.1)."""

from __future__ import annotations

import json

from kmeval.capture import invariants as W

GOOD = {
    "compose-synth": (
        "km-generate",
        {
            "chat_template_kwargs": {"enable_thinking": True},
            "thinking_token_budget": 2048,
            "max_tokens": 10240,
            "temperature": 0.0,
        },
    ),
    "extract": (
        "km-extract-1",
        {
            "chat_template_kwargs": {"enable_thinking": False},
            "response_format": {"type": "json_schema", "json_schema": {"strict": True, "schema": {}}},
            "repetition_detection": {"min_count": 120},
        },
    ),
    "support-judge": ("km-extract-1", {"chat_template_kwargs": {"enable_thinking": False}}),
    "adj-pass1": (
        "km-adjudication",
        {"chat_template_kwargs": {"enable_thinking": False}, "max_tokens": 4096},
    ),
    "adj-probe": ("km-adjudication", {"chat_template_kwargs": {"enable_thinking": False}, "max_tokens": 1}),
    "keywords": ("km-generate", {"chat_template_kwargs": {"enable_thinking": False}, "temperature": 0.0}),
    "translate": ("km-generate", {"chat_template_kwargs": {"enable_thinking": False}}),
    "router": ("km-generate", {"chat_template_kwargs": {"enable_thinking": False}}),
    "map": ("km-generate", {"chat_template_kwargs": {"enable_thinking": False}}),
}


def test_good_bodies_pass() -> None:
    for step, (alias, body) in GOOD.items():
        assert W.check_body(step, alias, body) == [], step


def test_each_break_is_named() -> None:
    a, b = GOOD["compose-synth"]
    assert W.check_body("compose-regen", a, {**b, "thinking_token_budget": None}) == [
        "composer-thinking-budget-2048"
    ]
    assert "composer-thinking-true" in W.check_body("compose-point", a, {**b, "chat_template_kwargs": {}})
    assert "composer-max-tokens-10240" in W.check_body("compose-point", a, {**b, "max_tokens": 2048})
    a, b = GOOD["extract"]
    # OI-798: production states thinking off on every extract call (it sent no key before)
    for step in ("extract", "extract-repair", "extract-relations"):
        assert W.check_body(step, a, b) == [], step
        for ctk in ({}, {"enable_thinking": True}):
            assert W.check_body(step, a, {**b, "chat_template_kwargs": ctk}) == ["extract-thinking-false"], (
                step
            )
    assert "extract-strict-response-format" in W.check_body(
        "extract", a, {**b, "response_format": {"type": "json_object"}}
    )
    assert "extract-repetition-detection" in W.check_body(
        "extract-repair", a, {k: v for k, v in b.items() if k != "repetition_detection"}
    )
    assert W.check_body("support-judge", "km-extract-1", {}) == ["support-judge-thinking-false"]
    a, b = GOOD["support-judge"]
    assert W.check_body("support-judge", "km-verify", b) == ["support-judge-alias"]
    assert W.check_body("relation-check", a, b) == []
    assert W.check_body("relation-check", "km-verify", {}) == [
        "relation-check-alias",
        "relation-check-thinking-false",
    ]
    a, b = GOOD["compose-synth"]
    assert W.check_body("compose-point", a, {**b, "temperature": 0.2}) == ["composer-temperature-0"]
    assert W.check_body("compose-point", a, {k: v for k, v in b.items() if k != "temperature"}) == [
        "composer-temperature-0"
    ]
    for step in ("keywords", "translate", "router", "map"):
        a, b = GOOD[step]
        assert W.check_body(step, a, {}) == ["small-call-thinking-false"], step
        assert W.check_body(step, a, {"chat_template_kwargs": {"enable_thinking": True}}) == [
            "small-call-thinking-false"
        ], step
        assert W.check_body(step, "km-extract-1", b) == ["small-call-alias-km-generate"], step
    a, b = GOOD["adj-pass1"]
    assert W.check_body("adj-verifier", a, {**b, "max_tokens": 8192}) == ["adjudication-max-tokens-4096"]
    assert W.check_body("unknown", "x", {}) == ["step-unknown"]


def test_check_calls_reads_rows() -> None:
    rows = [{"id": 1, "step": "unknown", "alias": "x", "request": json.dumps({})}]
    (v,) = W.check_calls(rows)
    assert (v.call_id, v.rule) == (1, "step-unknown")
