"""The fidelity check's own check: a request that is not production's is reported, whatever the difference."""

from __future__ import annotations

from typing import Any

from packbuilder.fidelity import ALLOWED, differences


def _call(text: str, step: str = "compose-point", **more: Any) -> tuple[str, dict[str, Any]]:
    return step, {"model": "km-generate", "messages": [{"role": "user", "content": text}], **more}


def test_equal_calls_have_no_difference() -> None:
    a = [_call("one", stream=True), _call("two")]
    assert list(differences(a, list(reversed(a)))) == []


def test_every_kind_of_difference_is_named() -> None:
    ours = [_call("one", max_tokens=10), _call("two"), _call("two"), _call("only ours", "title")]
    theirs = [_call("one", max_tokens=11, stream=True), _call("two"), _call("only theirs")]
    got = list(differences(ours, theirs))
    assert got == [
        ("compose-point", "max_tokens"),
        ("compose-point", "stream"),
        ("compose-point", "messages (kmeval only)"),  # a call sent twice where production sends it once
        ("title", "messages (kmeval only)"),
        ("compose-point", "messages (production only)"),
    ]
    assert not set(got) & set(ALLOWED)


def test_only_the_declared_differences_are_allowed() -> None:
    assert {f for _s, f in ALLOWED} == {"temperature", "model"}
    drafts = {"compose-point", "compose-synth", "compose-regen"}
    assert {s for s, f in ALLOWED if f == "temperature"} == drafts
    assert all(s.startswith("adj-") for s, f in ALLOWED if f == "model")
