"""L1-stub: every stub contract is accepted by km's OWN parsers, on requests built by km's OWN renderers."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from pathlib import Path

import jsonschema
import pytest
from km.claims.adjudication.features import SideFacts
from km.claims.adjudication.packs import (
    MERGE_SYSTEM_PROMPT,
    Pack,
    PackSide,
    build_prompt,
    parse_batch_decisions,
    replicate_from_row,
)
from km.claims.prompt import (
    load_extractor_output_schema,
    load_extractor_prompt,
    render_extractor_call,
    validate_extractor_output,
)
from km.claims.support import SupportResult, Verdict, build_view
from km.claims.support_judge import (
    JudgeItem,
    extra_body,
    parse_answers,
    render_messages,
    response_schema,
)
from km.common.llm import thinking_kwargs
from km.graph.link import asking
from km.graph.link.packs import LINK_PROMPT
from km.retrieval import composer as C
from km.retrieval import router, tier3
from km.retrieval.keyword_llm import parse_keywords, parse_translations
from km.retrieval.post_checks import citation_check

from kmeval.testing import Step, StubServer, detect_step, km_client_for, post_chat
from kmeval.testing.stub_llm import COMPACT_MARKER

REPO = Path(__file__).resolve().parents[2]
PROMPTS = REPO / "prompts"


def _prompt(rel: str) -> str:
    return (PROMPTS / rel).read_text(encoding="utf-8")


@pytest.fixture
def stub() -> Iterator[StubServer]:
    with StubServer() as s:
        yield s


@pytest.fixture
def km_llm(stub: StubServer, monkeypatch: pytest.MonkeyPatch):
    return km_client_for(stub.base_url, monkeypatch)


def _ask(stub: StubServer, body: dict) -> tuple[str, dict]:
    status, raw = post_chat(stub.base_url, body)
    assert status == 200, raw
    resp = json.loads(raw)
    choice = resp["choices"][0]
    assert {"prompt_tokens", "completion_tokens", "completion_tokens_details"} <= set(resp["usage"])
    return choice["message"]["content"], choice


# ------------------------------------------------------------------------------------------- extractor
CHUNKS = [
    {
        "id": "c-1",
        "language": "en",
        "section": "Spec > Pumps",
        "text": "The pump P-101 has a rated flow of 120 m3/h. It is installed at site B.\nShort.",
    },
    {
        "id": 'c"2&',
        "language": "ru",
        "section": "Раздел",
        "text": "Насос Н-5 работает при давлении 2,5 МПа. Текст с <chunk> тегом внутри документа.",
    },
    {"id": "c-3", "language": "zh", "section": "", "text": "离心泵的最大工作压力是两兆帕。"},
    {"id": "c-4", "language": "en", "section": "", "text": "   "},
]


def _extract_body(enum: tuple[str, ...] | None) -> dict:
    messages = render_extractor_call(
        CHUNKS,
        known_attributes=[{"canonical_name": "rated_flow", "value_type": "quantity", "unit": "m3/h"}],
        known_concepts=None,
        reference_plane=False,
    )
    body: dict = {
        "model": "km-extract-1",
        "messages": messages,
        "max_tokens": 16384,
        "temperature": 0.0,
        "repetition_detection": {"max_pattern_size": 5, "min_pattern_size": 1, "min_count": 120},
        "cache": {"no-cache": True},
    }
    body["response_format"] = {
        "type": "json_schema",
        "json_schema": {
            "name": "km_extractor_output",
            "schema": load_extractor_output_schema(attribute_hint_enum=enum),
            "strict": True,
        },
    }
    return body


@pytest.mark.parametrize("enum", [("rated_flow", "operating_pressure"), None])
def test_extractor_envelope_is_valid_and_anchored(stub: StubServer, enum: tuple[str, ...] | None) -> None:
    body = _extract_body(enum)
    assert detect_step(body) == Step.EXTRACT
    content, choice = _ask(stub, body)
    assert choice["finish_reason"] == "stop"
    parsed = validate_extractor_output(content)
    jsonschema.validate(parsed, body["response_format"]["json_schema"]["schema"])
    assert set(parsed["chunks"]) == {c["id"] for c in CHUNKS}
    allowed = set(enum or ()) | {"new"}
    n_claims = 0
    for c in CHUNKS:
        for claim in parsed["chunks"][c["id"]]["claims"]:
            span = claim["span"]
            assert c["text"][span["char_start"] : span["char_end"]] == span["quote"]
            assert claim["entity_surface"] in span["quote"]
            assert claim["attribute_hint"] in allowed
            n_claims += 1
    assert parsed["chunks"]["c-4"]["claims"] == []
    assert n_claims >= 4
    if enum:
        hints = {cl["attribute_hint"] for ch in parsed["chunks"].values() for cl in ch["claims"]}
        assert hints & set(enum)


def test_extractor_end_to_end_through_extract_chunks(stub: StubServer, km_llm) -> None:
    from km.claims.extract import extract_chunks

    llm, cfg = km_llm
    text = "The pump P-101 has a rated flow of 120 m3/h at 25 C. The pump is made of steel."
    cid = uuid.uuid4()
    chunk = {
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
    payloads, counters = extract_chunks(
        llm, cfg.toml, [chunk], known_attributes=[], known_concepts=None, canon_text=text
    )
    assert counters["json_validity"] == 1.0
    claims = payloads[cid]["claims"]
    assert len(claims) == 2
    assert stub.steps == [Step.EXTRACT]


# ------------------------------------------------------------------------------------------- support judge
def test_support_judge_answers_exactly_n(stub: StubServer) -> None:
    text = "Pump data\nThe pump P-101 has a rated flow of 120 m3/h.\nThe housing is cast iron."
    view = build_view(text, "Spec")
    dummy = SupportResult(
        verdict=Verdict.PARTIAL, reason="", missing=(), span=None, anchors=(), tier="", n_cand=0
    )
    items = [
        JudgeItem(
            key=0,
            fields={
                "entity_surface": "P-101",
                "attribute_surface": "flow",
                "value_raw": "120 m3/h",
                "value_type": "quantity",
            },
            result=dummy,
        ),
        JudgeItem(
            key=1,
            fields={
                "entity_surface": "housing",
                "attribute_surface": "material",
                "value_raw": "bronze",
                "value_type": "text",
            },
            result=dummy,
        ),
        JudgeItem(
            key=2,
            fields={
                "entity_surface": "housing",
                "attribute_surface": "material",
                "value_raw": "cast iron",
                "value_type": "text",
            },
            result=dummy,
        ),
    ]
    messages = render_messages(view, "Spec", items)
    n_lines = len([ln for ln in messages[1]["content"].split("\n") if ln.startswith("[")]) - len(items)
    body = {
        "model": "km-extract-1",
        "messages": messages,
        "max_tokens": 64 + 40 * len(items),
        "temperature": 0.0,
        **extra_body(len(items), n_lines),
        **thinking_kwargs(False),
    }
    assert detect_step(body) == Step.SUPPORT_JUDGE
    content, choice = _ask(stub, body)
    jsonschema.validate(json.loads(content), response_schema(len(items), n_lines))
    answers = parse_answers(content, choice["finish_reason"], len(items), n_lines)
    assert [a.no_answer for a in answers] == [None, None, None]
    assert [a.verdict for a in answers] == ["SUPPORTED", "UNSUPPORTED", "SUPPORTED"]


# ------------------------------------------------------------------------------------------- adjudication
def _side(eid: str, name: str, aliases: tuple[str, ...] = ()) -> PackSide:
    return PackSide(
        facts=SideFacts(
            entity_id=eid,
            canonical_name=name,
            entity_class="instance",
            entity_type="device",
            status="active",
            claim_count=3,
            aliases=aliases,
        ),
        description=f"{name} description",
    )


def _packs() -> list[Pack]:
    return [
        Pack(item_id="item-a", left=_side("e1", "Pump P-101"), right=_side("e2", "pump p-101")),
        Pack(item_id="item-b", left=_side("e3", "ISO 9001"), right=_side("e4", "ISO 14001")),
        Pack(item_id="item-c", left=_side("e5", "Газпром"), right=_side("e6", "Gazprom")),
    ]


@pytest.mark.parametrize(
    ("system", "step"),
    [
        (None, Step.MERGE),
        ("adjudication/verifier-v2.md", Step.VERIFIER),
        ("adjudication/verifier-hypernym-v2.md", Step.HYPERNYM),
    ],
)
def test_adjudication_arrays_cover_sent_ids(stub: StubServer, system: str | None, step: Step) -> None:
    packs = _packs()
    messages = build_prompt(packs, system_prompt=None if system is None else _prompt(system))
    body = {
        "model": "km-adjudication",
        "messages": messages,
        "max_tokens": 4096,
        "temperature": 0.0,
        **thinking_kwargs(False),
        "cache": {"no-cache": True},
    }
    assert detect_step(body) == step
    content, _ = _ask(stub, body)
    ids = [p.item_id for p in packs]
    bp = parse_batch_decisions(content, ids)
    assert set(bp.rows) == set(ids) and bp.foreign_ids == ()
    extra = ("relation",) if step == Step.HYPERNYM else ()
    for sid in ids:
        rv = replicate_from_row(bp.rows[sid], extra_fields=extra)
        assert not rv.fallback
        assert rv.action in ("merge", "reject", "abstain")
        assert rv.confidence is not None and 0.0 <= rv.confidence <= 1.0
        if step == Step.HYPERNYM:
            assert rv.extras["relation"] in ("same", "variant", "subset", "different")
    assert bp.rows["item-a"]["verdict"] == "merge"  # name_equal pair
    # the same request asking for short lines: heard by km's own reader of them, and the same answers
    messages[0]["content"] = asking.compact_reply(messages[0]["content"])
    assert COMPACT_MARKER == asking.COMPACT_MARKER and COMPACT_MARKER in messages[0]["content"]
    assert detect_step(body) == step
    content, _ = _ask(stub, body)
    rows = {r["id"]: r for r in asking.lines_to_rows(content, ids, relation=step == Step.HYPERNYM)}
    assert rows == {i: {k: v for k, v in bp.rows[i].items() if k != "why"} for i in ids}


# ------------------------------------------------------------------------------------------- composer
def _blocks() -> list[C.CiteBlock]:
    texts = [
        "The pump P-101 has a rated flow of 120 m3/h. Note: see [7].",
        "Насос Н-5 работает при давлении 2,5 МПа.",
        "离心泵的最大工作压力是两兆帕。",
    ]
    return [
        C.CiteBlock(
            cite_id=i,
            chunk_id=uuid.uuid4(),
            doc_id=uuid.uuid4(),
            text=t,
            doc_title=f"Doc {i}",
            source_type="pdf",
            language="en",
            page=None,
            char_start=0,
            char_end=len(t),
            visual=False,
        )
        for i, t in enumerate(texts, start=1)
    ]


@pytest.mark.parametrize("lang", ["en", "ru", "zh"])
def test_composer_v1_answer_passes_citation_check(stub: StubServer, lang: str) -> None:
    blocks = _blocks()
    user = C._render_user_message("What is the rated flow?", lang, blocks)
    body = {
        "model": "km-generate",
        "messages": [
            {"role": "system", "content": _prompt("composer/v1.md")},
            {"role": "user", "content": user},
        ],
        "max_tokens": 10240,
        "temperature": 0.0,
    }
    assert detect_step(body) == Step.COMPOSER
    content, _ = _ask(stub, body)
    res = citation_check(content, blocks)
    assert res.ok, res
    assert all(f"[{b.cite_id}]." in content for b in blocks)
    assert res.uncited_sentences == [] and res.unresolved_refs == []


def test_composer_v5_lite_answer_passes_citation_check(stub: StubServer) -> None:
    blocks = [
        C.CiteBlockV2(
            cite_id=1,
            kind="page",
            ref_id=uuid.uuid4(),
            title="Pump P-101",
            text="P-101 is a centrifugal pump. It moves water.",
            page_kind="entity",
        ),
        C.CiteBlockV2(
            cite_id=2,
            kind="chunk",
            ref_id=uuid.uuid4(),
            title="Spec sheet",
            text="The pump P-101 has a rated flow of 120 m3/h.",
            source_type="pdf",
            language="en",
        ),
    ]
    user = C._render_user_message_v2("What is P-101?", "en", blocks, [])
    body = {
        "model": "km-generate",
        "messages": [
            {"role": "system", "content": _prompt("composer/v5-lite.md")},
            {"role": "user", "content": user},
        ],
        "max_tokens": 10240,
        "temperature": 0.0,
    }
    assert detect_step(body) == Step.COMPOSER
    content, _ = _ask(stub, body)
    assert citation_check(content, blocks).ok


def test_composer_end_to_end_compose_answer(stub: StubServer, km_llm) -> None:
    llm, cfg = km_llm
    blocks = _blocks()
    out = C.compose_answer(llm, cfg, query="What is the rated flow?", query_language="en", blocks=blocks)
    assert citation_check(out, blocks).ok
    assert stub.steps == [Step.COMPOSER]


# ------------------------------------------------------------------------------------------- map (tier 3)
def test_map_notes_parse(stub: StubServer) -> None:
    blocks = _blocks()
    msg = tier3.render_map_message("What is the rated flow?", "en", blocks)
    body = {
        "model": "km-generate",
        "messages": [
            {"role": "system", "content": _prompt("composer/map-v1.md")},
            {"role": "user", "content": msg},
        ],
        "max_tokens": 1024,
        "temperature": 0.0,
        **thinking_kwargs(False),
    }
    assert detect_step(body) == Step.MAP
    content, _ = _ask(stub, body)
    notes, dropped = tier3.parse_map_notes(content, n_passages=len(blocks))
    assert dropped == 0 and len(notes) == len(blocks)
    empty = tier3.render_map_message("What?", "en", [])
    body["messages"][1]["content"] = empty
    content, _ = _ask(stub, body)
    assert content == "NONE"
    assert tier3.parse_map_notes(content, n_passages=0) == ([], 0)


# --------------------------------------------------------------------------------------- keywords / translate
@pytest.mark.parametrize(
    "question",
    [
        "What was the maximum operating pressure of the centrifugal pump at the Ust-Luga terminal?",
        "Какой объём добычи газа сообщил Газпром за 2019 год?",
        "离心泵的最大工作压力是多少？",
        "How?",
    ],
)
def test_keywords_parse_and_are_copied(stub: StubServer, question: str) -> None:
    body = {
        "model": "km-generate",
        "messages": [
            {"role": "system", "content": _prompt("retrieval/keywords-v2.md")},
            {"role": "user", "content": question},
        ],
        "max_tokens": 160,
        "temperature": 0.0,
        **thinking_kwargs(False),
    }
    assert detect_step(body) == Step.KEYWORDS
    content, _ = _ask(stub, body)
    kws = parse_keywords(content)
    assert kws is not None and len(kws) <= 3
    assert all(k in question for k in kws)


def test_translate_parses(stub: StubServer) -> None:
    kws = ["centrifugal pump", "16 bar"]
    targets = ("ru", "zh")
    user = json.dumps(
        {"source_language": "en", "targets": list(targets), "keywords": kws}, ensure_ascii=False
    )
    body = {
        "model": "km-generate",
        "messages": [
            {"role": "system", "content": _prompt("retrieval/keywords-translate-v1.md")},
            {"role": "user", "content": user},
        ],
        "max_tokens": 400,
        "temperature": 0.0,
        **thinking_kwargs(False),
    }
    assert detect_step(body) == Step.TRANSLATE
    content, _ = _ask(stub, body)
    tr = parse_translations(content, kws, targets)
    assert tr is not None and set(tr) == {0, 1}
    assert all(set(v) == set(targets) for v in tr.values())


# ------------------------------------------------------------------------------------------- router
@pytest.mark.parametrize(
    ("question", "want"),
    [("What is the rated flow of P-101?", "point"), ("Compare everything about the pumps", "synthesis")],
)
def test_router_one_word(stub: StubServer, question: str, want: str) -> None:
    body = {
        "model": "km-generate",
        "messages": router.classify_messages(question),
        "max_tokens": 16,
        "temperature": 0.0,
        **thinking_kwargs(False),
    }
    assert detect_step(body) == Step.ROUTER
    content, _ = _ask(stub, body)
    assert router.parse_verdict(content, grammar=True) == want
    assert content == want


# ----------------------------------------------------------------------------------------- markers + identity
def test_step_markers_are_in_the_production_prompts() -> None:
    from km.claims import unit_extract_xp1 as xp1
    from km.common.config import load_config

    from kmeval.testing.stub_llm import RELSTEP_SCHEMA_NAME, STEP_MARKERS, UNIT_SCHEMA_NAME

    toml = load_config(env_file=Path("/nonexistent")).toml
    variant = toml["extraction"]["unit_indexed"]["prompt_variant"]
    assert (UNIT_SCHEMA_NAME, RELSTEP_SCHEMA_NAME) == (xp1.UNIT_SCHEMA_NAME, xp1.RELSTEP_SCHEMA_NAME)
    sources = {
        Step.EXTRACT: [load_extractor_prompt(), xp1.render_unit_prompt(toml, variant)],
        Step.RELATIONS: [xp1.render_relation_step_prompt(toml, variant)],
        Step.SUPPORT_JUDGE: [_prompt("support_judge/v1.md")],
        Step.MERGE: [MERGE_SYSTEM_PROMPT, LINK_PROMPT],
        Step.VERIFIER: [_prompt("adjudication/verifier-v2.md")],
        Step.HYPERNYM: [_prompt("adjudication/verifier-hypernym-v2.md")],
        Step.COMPOSER: [
            _prompt(f"composer/{v}.md") for v in ("v1", "v4", "v5", "v5-lite", "conv-v1", "conv-point-v1")
        ],
        Step.MAP: [_prompt("composer/map-v1.md")],
        Step.KEYWORDS: [_prompt("retrieval/keywords-v2.md")],
        Step.TRANSLATE: [_prompt("retrieval/keywords-translate-v1.md")],
        Step.ROUTER: [router._system_prompt()],
        Step.TITLE: [_prompt("conversation/title-v1.md")],
    }
    markers = dict(STEP_MARKERS)
    assert set(markers) == set(sources)
    for step, texts in sources.items():
        for text in texts:
            assert markers[step] in text, step
            body = {"messages": [{"role": "system", "content": text}, {"role": "user", "content": "x"}]}
            assert detect_step(body) == step, step


def test_identity_endpoints() -> None:
    import httpx
    from km.common import serving

    with StubServer(root="Org/Cand-7B", max_model_len=32768) as s:
        for path in ("/v1/models", "/models"):
            row = httpx.get(s.base_url + path).json()["data"][0]
            assert row == {**row, "root": "Org/Cand-7B", "max_model_len": 32768}
        info = httpx.get(s.base_url + "/model/info").json()
        routes = serving.gateway_alias_routes(s.base_url, "k", get=lambda u: httpx.get(u).json())
        assert set(routes) == {"km-extract-1", "km-extract-2", "km-generate", "km-adjudication"}
        assert len(info["data"]) == 4
        for alias, route in routes.items():
            assert route.api_base == s.base_url + "/v1"
            roots = serving.engine_weights(
                route.api_base, alias, served_name=route.served_name, get=lambda u: httpx.get(u).json()
            )
            assert roots == ["Org/Cand-7B"]
            rows = serving.engine_model_rows(
                route.api_base, alias, served_name=route.served_name, get=lambda u: httpx.get(u).json()
            )
            assert rows == [{"root": "Org/Cand-7B", "max_model_len": 32768}]
