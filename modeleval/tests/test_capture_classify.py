"""Every step type is classified from bodies built by km's OWN builders (plan §12 risk row 2)."""

from __future__ import annotations

import copy
import uuid
from pathlib import Path

import pytest

from kmeval.capture import classify as C


@pytest.fixture(scope="module")
def tbl() -> dict[str, str]:
    return C.build_table()


#: the ways km.toml [graph.link] has the link stage ask: the reply as JSON, or as short lines
REPLY = ("json", "compact")


def _body(system: str | None, user: str = "u", extra: int = 0, **kw: object) -> dict:
    msgs = ([{"role": "system", "content": system}] if system is not None else []) + [
        {"role": "user", "content": user}
    ]
    for i in range(extra):
        msgs.append({"role": "assistant" if i % 2 == 0 else "user", "content": "x"})
    return {"model": "m", "messages": msgs, **kw}


def test_extract_and_repair(tbl: dict[str, str]) -> None:
    from km.claims.prompt import render_extractor_call

    chunk = {"id": str(uuid.uuid4()), "language": "en", "section": "s", "text": "Pump P-101 flows 120 m3/h."}
    msgs = render_extractor_call([chunk], known_attributes=[], known_concepts=None, reference_plane=False)
    body = {"model": "km-extract-1", "messages": msgs}
    assert C.classify("km-extract-1", body, tbl) == "extract"
    rep = {
        **body,
        "messages": [*msgs, {"role": "assistant", "content": "{"}, {"role": "user", "content": "fix"}],
    }
    assert C.classify("km-extract-1", rep, tbl) == "extract-repair"


def test_unit_indexed_prompts_and_the_tagged_repair(tbl: dict[str, str]) -> None:
    """Production's extraction: claims pass, relation step, and a repair only km's own tag names."""
    from km.claims import unit_extract_xp1 as xp1
    from km.common import gateway_ledger
    from km.common.config import load_config

    toml = load_config(env_file=Path("/nonexistent")).toml
    variant = toml["extraction"]["unit_indexed"]["prompt_variant"]
    unit = _body(xp1.render_unit_prompt(toml, variant))
    assert C.classify("km-extract-1", unit, tbl) == "extract"
    assert C.classify("km-extract-1", _body(xp1.render_relation_step_prompt(toml, variant)), tbl) == (
        "extract-relations"
    )
    with gateway_ledger.request_unit("extract:p1:b0:n1:repair:s3"):
        assert C.classify("km-extract-1", unit, tbl, C.request_unit()) == "extract-repair"
    with gateway_ledger.request_unit("extract:p1:b0:n1:requery:s3"):
        assert C.classify("km-extract-1", unit, tbl, C.request_unit()) == "extract"


def test_extract_body_shape_fallback(tbl: dict[str, str]) -> None:
    body = _body(
        "some other system text",
        response_format={"type": "json_schema", "json_schema": {"name": "km_extractor_output"}},
    )
    assert C.classify("km-extract-1", body, tbl) == "extract"


def test_support_judge(tbl: dict[str, str]) -> None:
    from km.claims import support_judge

    assert C.classify("km-extract-1", _body(support_judge._prompt_text()), tbl) == "support-judge"


def test_relation_check(tbl: dict[str, str]) -> None:
    from km.claims import relation_check

    assert C.classify("km-extract-1", _body(relation_check.prompt_text()), tbl) == "relation-check"


@pytest.mark.parametrize("reply", REPLY)
def test_link_questions_and_probe(reply: str) -> None:
    """The graph link stage's three questions are known in the form km.toml has them asked; the former
    campaign's own are not (OI-1361)."""
    from km.claims.adjudication import packs
    from km.common.config import REPO_ROOT, load_config
    from km.graph.link.asking import compact_reply
    from km.graph.link.packs import LINK_PROMPT, for_link

    toml = copy.deepcopy(load_config(env_file=Path("/nonexistent")).toml)
    toml["graph"]["link"]["reply"] = reply
    tbl = C.build_table(toml)
    sent = compact_reply if reply == "compact" else str

    v = (REPO_ROOT / "prompts/adjudication/verifier-v2.md").read_text(encoding="utf-8")
    h = (REPO_ROOT / "prompts/adjudication/verifier-hypernym-v2.md").read_text(encoding="utf-8")
    assert C.classify("km-adjudication", _body(sent(LINK_PROMPT)), tbl) == "adj-pass1"
    assert C.classify("km-adjudication", _body(sent(for_link(v))), tbl) == "adj-verifier"
    assert C.classify("km-adjudication", _body(sent(for_link(h))), tbl) == "adj-hypernym"
    for former in (packs.MERGE_SYSTEM_PROMPT, v, h):
        assert C.classify("km-adjudication", _body(former), tbl) == "unknown"
    probe = {"model": "km-adjudication", "messages": [{"role": "user", "content": "ok"}], "max_tokens": 1}
    assert C.classify("km-adjudication", probe, tbl) == "unknown"  # the link stage sends none


@pytest.mark.parametrize(
    ("role", "pid", "step"),
    [
        ("conv_point", "conv-point-v1", "compose-point"),
        ("conv", "conv-v1", "compose-synth"),
        ("conv_title", "title-v1", "title"),
        # the single-question composer: no live answer is written with it (OI-1165)
        ("composer_point", "v1", "unknown"),
        ("composer", "v5-lite", "unknown"),
        ("composer_map", "map-v1", "map"),
        ("retrieval_keywords", "keywords-v2", "keywords"),
        ("retrieval_keyword_translate", "keywords-translate-v1", "translate"),
    ],
)
def test_prompt_roles(tbl: dict[str, str], role: str, pid: str, step: str) -> None:
    from km.common import prompts

    text, _ = prompts.read_prompt_file(str(prompts.prompt_path(role, pid)))
    assert C.classify("km-generate", _body(text), tbl) == step


def test_compose_regen(tbl: dict[str, str]) -> None:
    from km.common import prompts

    text, _ = prompts.read_prompt_file(str(prompts.prompt_path("conv", "conv-v1")))
    assert C.classify("km-generate", _body(text, extra=1), tbl) == "compose-regen"
    p1, _ = prompts.read_prompt_file(str(prompts.prompt_path("conv_point", "conv-point-v1")))
    assert C.classify("km-generate", _body(p1, extra=1), tbl) == "compose-regen"


def test_router(tbl: dict[str, str]) -> None:
    from km.retrieval import router

    assert C.classify("km-generate", _body(router._system_prompt()), tbl) == "router"


def test_unknown(tbl: dict[str, str]) -> None:
    assert C.classify("km-generate", _body("You are a pirate."), tbl) == "unknown"
    assert C.classify("km-generate", {"model": "x", "messages": []}, tbl) == "unknown"


def test_lazy_table_and_reset() -> None:
    C.reset()
    assert C.table() is C.table()
    C.reset()
