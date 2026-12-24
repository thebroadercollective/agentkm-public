"""Lane L4g test helpers: a synthetic generate pack covering every family in every language (no corpus text),
a stub-driven run through the REAL daemon -> worker -> production ``_compose_*`` + secondary tasks, and a fake
OpenAI-compatible judge (an ``httpx.MockTransport`` the real :class:`JudgeClient` posts to)."""

from __future__ import annotations

import json
import re
import shutil
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from kmeval.judge import JudgeClient
from kmeval.packs import BlockRec, ChecklistItem, GenerateItem, Pack, PageRec, write_pack

NS = uuid.UUID("6f1c2a2e-7b7e-4b8a-9a50-0000000004a9")

TEXTS = {
    "en": (
        "Pump P-101 has a rated flow of 120 m3/h. The pump is not rated for seawater.",
        "Valve V-7 opens at a pressure of 16 bar. The valve body is cast steel.",
    ),
    "ru": (
        "Насос Н-101 имеет номинальную подачу 120 м3/ч. Насос не предназначен для морской воды.",
        "Клапан К-7 открывается при давлении 16 бар. Корпус клапана выполнен из литой стали.",
    ),
    "zh": (
        "水泵P-101的额定流量为120立方米每小时。该水泵不适用于海水。",
        "阀门V-7在16巴压力下开启。阀体为铸钢。",
    ),
}
QUESTIONS = {
    "en": (
        "What is the rated flow of pump P-101?",
        "Give an overview of everything the sources say about pump P-101 and valve V-7.",
        "What is the rated flow of pump P-202?",
    ),
    "ru": (
        "Какова подача насоса Н-101?",
        "Дайте обзор всего, что источники говорят о насосе Н-101 и клапане К-7.",
        "Какова подача насоса Н-202?",
    ),
    "zh": (
        "水泵P-101的额定流量是多少？",
        "概述资料中关于水泵P-101和阀门V-7的所有信息。",
        "水泵P-202的额定流量是多少？",
    ),
}
FACTS = {
    "en": ("Pump P-101 has a rated flow of 120 m3/h", "Valve V-7 opens at a pressure of 16 bar"),
    "ru": ("Насос Н-101 имеет номинальную подачу 120 м3/ч", "Клапан К-7 открывается при давлении 16 бар"),
    "zh": ("水泵P-101的额定流量为120立方米每小时", "阀门V-7在16巴压力下开启"),
}


def uid(name: str) -> str:
    return str(uuid.uuid5(NS, name))


def _block(lang: str, k: int) -> BlockRec:
    text = TEXTS[lang][k]
    return BlockRec(
        chunk_id=uid(f"b-{lang}-{k}"),
        doc_id=uid(f"d-{lang}-{k}"),
        text=text,
        doc_title=f"Spec {lang} {k}",
        source_type="techdoc",
        language=lang,
        char_start=0,
        char_end=len(text),
        gold_evidence=True,
    )


def _fact(lang: str, k: int) -> ChecklistItem:
    anchor = FACTS[lang][k]
    start = TEXTS[lang][k].index(anchor)
    return ChecklistItem(
        fact_id=f"f-{lang}-{k}",
        text=anchor,
        anchor_doc_sha256="0" * 64,
        anchor_start=start,
        anchor_end=start + len(anchor),
        anchor=anchor,
        family="quantity",
    )


def items() -> list[GenerateItem]:
    out: list[GenerateItem] = []
    for lang in ("en", "ru", "zh"):
        qp, qs, qu = QUESTIONS[lang]
        b0, b1 = _block(lang, 0), _block(lang, 1)
        out.append(
            GenerateItem(
                item_id=f"p-{lang}",
                family="point",
                language=lang,  # type: ignore[arg-type]
                question_language=lang,
                target_language=lang,
                topic="synthetic",
                question=qp,
                blocks=[b0, b1],
                checklist=[_fact(lang, 0)],
                secondary=["keywords", "translate", "router"],
            )
        )
        out.append(
            GenerateItem(
                item_id=f"s-{lang}",
                family="synthesis",
                language=lang,  # type: ignore[arg-type]
                question_language=lang,
                target_language=lang,
                topic="synthetic",
                question=qs,
                blocks=[b0, b1],
                pages=[
                    PageRec(page_id=uid(f"pg-{lang}"), kind="entity", title="P-101", markdown="P-101 page.")
                ],
                checklist=[_fact(lang, 0), _fact(lang, 1)],
                secondary=["router", "map"],
            )
        )
        out.append(
            GenerateItem(
                item_id=f"u-{lang}",
                family="unanswerable",
                language=lang,  # type: ignore[arg-type]
                question_language=lang,
                target_language=lang,
                topic="synthetic",
                question=qu,
                blocks=[b1],
                answerable=False,
                secondary=["keywords"],
            )
        )
    # cross-lingual: an English question on Russian evidence
    out.append(
        GenerateItem(
            item_id="c-ru",
            family="cross",
            language="ru",
            question_language="en",
            target_language="en",
            topic="synthetic",
            question=QUESTIONS["en"][0],
            blocks=[_block("ru", 0)],
            checklist=[_fact("ru", 0)],
        )
    )
    return out


MANIFEST = {"version": 1, "km_sha": "l4g-test", "budget_output_tokens": 1000, "notes": "L4g synthetic pack"}


def write_l4g_pack(root: Path) -> Pack:
    write_pack(root, {**MANIFEST, "pack_id": "kmeval-generate-l4g", "suite": "generate"}, list(items()))
    return Pack(root)


def run_stub(
    tmp: Path, run_id: str = "g1", faults: Any = None
) -> tuple[Pack, dict[str, Any], list[dict[str, Any]]]:
    """Drive the L4g pack through the real daemon -> worker against the stub; ``(pack, outputs, calls)``."""
    from kmeval.testing.stub_llm import SERVED_NAME, StubServer
    from tests.runner_harness import Store

    st = Store(tmp)
    dst = st.packs / "generate-trivial"
    shutil.rmtree(dst)
    pack = write_l4g_pack(dst)
    with StubServer(faults) as stub:
        st.queue(run_id, stub.base_url + "/v1", ["generate"], model=SERVED_NAME)
        status = st.drive(run_id)
    assert status == "complete", status
    outs = {k: v for k, (s, v) in st.outputs(run_id, "generate").items() if s == "done"}
    return pack, outs, st.calls(run_id, "generate")


# ---------------------------------------------------------------------------------------------- fake judge

Verdict = dict[str, Any]
Policy = Callable[[dict[str, Any]], Verdict]


def oracle_policy(view: dict[str, Any]) -> Verdict:
    """A deterministic 'perfect' judge for the synthetic pack: a statement is supported when its text (or its
    number-free core) appears in a cited source and its numbers all appear there; contradicted when it shares
    the source's sentence frame but a number differs; unsupported otherwise. A checklist fact is covered when
    its text is in the answer, contradicted when its frame is there with another number, else absent."""
    srcs = {s["cite"]: s["text"] for s in view["sources"]}

    def frame(t: str) -> str:
        return re.sub(r"\d+", "#", t).rstrip(".。 ")

    st = []
    for s in view["statements"]:
        core = s["text"].rstrip(".。 ")
        cited = [srcs[c] for c in s["cites"] if c in srcs]
        if any(core in t for t in cited):
            label = "supported"
        elif any(frame(core) in frame(t) for t in cited):
            label = "contradicted"
        else:
            label = "unsupported"
        st.append({"id": s["id"], "label": label})
    ans = view["answer"]
    ck = []
    for f in view["checklist"]:
        if f["fact"] in ans:
            label = "covered"
        elif frame(f["fact"]) in frame(ans):
            label = "contradicted"
        else:
            label = "absent"
        ck.append({"id": f["id"], "label": label})
    abstained = any(
        x in ans for x in ("does not contain", "не содержит", "没有可以回答", "do not answer", "не отвечают")
    )
    if abstained:
        bad = any(x["label"] != "supported" for x in st)
        abst = "abstained-with-fabrication" if bad else "abstained-clean"
    else:
        abst = "answered"
    return {"checklist": ck, "statements": st, "abstention": abst}


class FakeJudge:
    """A scripted OpenAI-compatible judge route (``/model/info`` + ``/v1/chat/completions``)."""

    def __init__(self, policy: Policy = oracle_policy, model: str = "claude-opus-5-5") -> None:
        self.policy = policy
        self.model = model
        self.posts: list[dict[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/model/info"):
            return httpx.Response(
                200, json={"data": [{"model_name": "km-verify", "litellm_params": {"model": self.model}}]}
            )
        body = json.loads(request.content)
        self.posts.append(body)
        view = json.loads(body["messages"][1]["content"])
        content = json.dumps(self.policy(view), ensure_ascii=False)
        return httpx.Response(
            200,
            json={
                "model": self.model,
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"content": content}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    def client(self, conn: Any = None) -> JudgeClient:
        return JudgeClient(
            base_url="http://judge.test/v1",
            api_key="k",
            conn=conn,
            transport=httpx.MockTransport(self.handler),
        )
