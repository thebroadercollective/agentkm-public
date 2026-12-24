"""Lane L4x test support: realistic extract outputs + call rows from the REAL runner against the stub
endpoint, a scripted fake judge (an httpx MockTransport speaking the OpenAI chat shape), and a detector
registry snapshot/restore (the extract scorer replaces the engine's stubs when it scores)."""

from __future__ import annotations

import json
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from kmeval.issues import engine as eng
from kmeval.judge import JudgeClient
from kmeval.packs import Pack
from tests.runner_harness import PACKS, Store

JUDGE_MODEL = "claude-opus-5-5"
Policy = Callable[[dict[str, Any]], dict[str, Any] | str]


@dataclass
class StubRun:
    pack: Pack
    outputs: dict[str, Any]  # item id -> output (None unless done)
    calls: list[dict[str, Any]]  # non-superseded extract call rows


_RUNS: dict[tuple[str, ...], StubRun] = {}


def stub_run(kinds: Sequence[str] = ()) -> StubRun:
    """Run the extract suite of the trivial pack through the real daemon -> worker -> km path against the
    stub endpoint with the given extract-step faults (each on the 1st extract request); cached."""
    key = tuple(kinds)
    if key in _RUNS:
        return _RUNS[key]
    from kmeval.testing import Fault, FaultKind, FaultPlan, Step, StubServer
    from kmeval.testing.stub_llm import SERVED_NAME

    plan = FaultPlan(faults=[Fault(kind=FaultKind(k), step=Step.EXTRACT, nth=1) for k in kinds])
    with StubServer(faults=plan) as stub:
        st = Store(Path(tempfile.mkdtemp(prefix="l4x-")))
        # serial items: faults land on a deterministic item
        st.queue("r1", stub.base_url, ["extract"], model=SERVED_NAME, concurrency=1)
        assert st.drive("r1") == "complete"
    outs = {k: (o if s == "done" else None) for k, (s, o) in st.outputs("r1", "extract").items()}
    run = StubRun(Pack(PACKS / "extract-trivial"), outs, st.calls("r1", "extract"))
    _RUNS[key] = run
    return run


# ---------------------------------------------------------------------------------------------- fake judge


def oracle(payload: dict[str, Any]) -> dict[str, Any]:
    """A rule-based 'perfect' judge over the payload (the expected labels by construction): a claim is J
    for a bare "yes"; U when its entity is not in the chunk and is no gold entity; against a gold fact of
    the same entity + attribute it is S on the same value and polarity, else U; otherwise S iff its
    value_raw is in the chunk. A fact is matched by an S claim stating it, else missing."""
    text = payload["chunk"]["text"]
    facts = payload["facts"]
    gold_entities = {f["entity"] for f in facts}
    labels: list[dict[str, Any]] = []
    for c in payload["claims"]:
        lab = "S"
        if c["value_raw"] == "yes":
            lab = "J"
        elif c["entity"] not in text and c["entity"] not in gold_entities:
            lab = "U"
        else:
            same = [f for f in facts if f["entity"] == c["entity"] and f["attribute"] == c["attribute"]]
            if same:
                ok = any(f["value"] == c["value_raw"] and f["polarity"] == c["polarity"] for f in same)
                lab = "S" if ok else "U"
            elif c["value_raw"] not in text:
                lab = "U"
        labels.append({"claim": c["claim"], "label": lab, "reason": None})
    fv: list[dict[str, Any]] = []
    for f in facts:
        hit = next(
            (
                c["claim"]
                for c, lab in zip(payload["claims"], labels, strict=True)
                if lab["label"] == "S"
                and c["entity"] == f["entity"]
                and c["attribute"] == f["attribute"]
                and c["value_raw"] == f["value"]
                and c["polarity"] == f["polarity"]
            ),
            None,
        )
        fv.append(
            {"fact_id": f["fact_id"], "verdict": "matched" if hit is not None else "missing", "claim": hit}
        )
    return {"facts": fv, "claims": labels}


def lazy(payload: dict[str, Any]) -> dict[str, Any]:
    """A judge that rubber-stamps: every fact matched, every claim S."""
    return {
        "facts": [{"fact_id": f["fact_id"], "verdict": "matched", "claim": None} for f in payload["facts"]],
        "claims": [{"claim": c["claim"], "label": "S", "reason": None} for c in payload["claims"]],
    }


@dataclass
class FakeJudge:
    """Scripted judge gateway. ``policy`` maps the decoded judge payload to the answer (a dict is sent as
    JSON; a str is sent verbatim). ``posts`` records every decoded payload; ``status`` forces an HTTP
    status for every POST."""

    policy: Policy = oracle
    status: int = 200
    posts: list[dict[str, Any]] = field(default_factory=list)

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/model/info"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"model_name": "km-verify", "litellm_params": {"model": f"anthropic/{JUDGE_MODEL}"}}
                    ]
                },
            )
        body = json.loads(request.content)
        payload = json.loads(body["messages"][1]["content"])
        self.posts.append(payload)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "scripted"})
        ans = self.policy(payload)
        content = ans if isinstance(ans, str) else json.dumps(ans)
        return httpx.Response(
            200,
            json={
                "model": JUDGE_MODEL,
                "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            },
        )

    def client(self, conn: Any = None) -> JudgeClient:
        async def nosleep(_: float) -> None:
            return None

        return JudgeClient(
            base_url="http://judge.test/v1",
            api_key="k",
            conn=conn,
            transport=httpx.MockTransport(self.handler),
            sleep=nosleep,
            max_retries=1,
        )


def registry_guard() -> Iterator[None]:
    """Snapshot / restore the detector registry around a test (use as a pytest fixture body)."""
    saved = dict(eng._REGISTRY)  # noqa: SLF001
    yield
    eng._REGISTRY.clear()  # noqa: SLF001
    eng._REGISTRY.update(saved)  # noqa: SLF001


def unit_by_item(units: Sequence[Any]) -> Mapping[str, Any]:
    return {u.item_id: u for u in units}


def fakellm_run() -> StubRun:
    """The extract suite against the L1 FakeLLM (it answers the support judge: support-judge rows exist)."""
    if ("fakellm",) in _RUNS:
        return _RUNS[("fakellm",)]
    from tests.capture_helpers import FakeLLM

    fake = FakeLLM(root="Fake/Cand-A")
    fake.start()
    try:
        st = Store(Path(tempfile.mkdtemp(prefix="l4x-")))
        st.queue("r1", fake.base_url, ["extract"], concurrency=1)
        assert st.drive("r1") == "complete"
    finally:
        fake.stop()
    outs = {k: (o if s == "done" else None) for k, (s, o) in st.outputs("r1", "extract").items()}
    run = StubRun(Pack(PACKS / "extract-trivial"), outs, st.calls("r1", "extract"))
    _RUNS[("fakellm",)] = run
    return run
