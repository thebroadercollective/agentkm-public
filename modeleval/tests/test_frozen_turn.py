"""OI-1165: an item's answer is a first turn of production's conversation, and nothing it asks the store is
guessed."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kmeval.packs import GenerateItem, Pack
from kmeval.suites import run_item_for
from kmeval.suites.base import SuiteContext
from kmeval.suites.generate import frozen_turn as F
from kmeval.testing import Fault, FaultKind, FaultPlan, Step, StubServer
from kmeval.testing.stub_llm import km_client_for

PACK = Path(__file__).resolve().parent / "packs" / "generate-trivial"


def _item(iid: str) -> GenerateItem:
    return Pack(PACK).by_id(iid).model_copy(update={"secondary": []})


def _run(
    item: GenerateItem, monkeypatch: pytest.MonkeyPatch, tmp: Path, *faults: Fault
) -> tuple[Any, list[dict]]:
    monkeypatch.setenv("KM_SYSTEM_PHASE", "retrieval")
    with StubServer(FaultPlan(faults=list(faults))) as s:
        llm, cfg = km_client_for(s.base_url + "/v1", monkeypatch)
        try:
            out = run_item_for("generate")(item, SuiteContext(cfg=cfg, llm=llm, item_dir=tmp, run_id="r"))
        finally:
            llm.close()
        return out, s.requests


def test_point_and_synthesis_turns(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from km.common import prompts

    for iid, role, pid in (("g-point-ru", "conv_point", "conv-point-v1"), ("g-synth-ru", "conv", "conv-v1")):
        item = _item(iid)
        out, (body,) = _run(item, monkeypatch, tmp_path)
        text, _sha = prompts.read_prompt_file(str(prompts.prompt_path(role, pid)))
        assert body["messages"][0]["content"] == text and body["stream"] is True
        user = body["messages"][1]["content"]
        assert item.question in user and "<conversation>" not in user  # a first turn has no history
        assert out["turn_kind"] == "initial" and out["prompts"][0]["id"] == pid
        want = [("page", p.page_id) for p in item.pages] + [("chunk", b.chunk_id) for b in item.blocks]
        assert [(c["kind"], c["id"]) for c in out["cites"]] == want
        assert [c["n"] for c in out["cites"]] == list(range(1, len(want) + 1))
        assert out["status"] == "confirmed" and out["post_check"]["attempts"] == 1


def test_an_uncited_draft_is_written_again(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fault = Fault(kind=FaultKind.UNCITED_THEN_CITED, step=Step.COMPOSER)
    out, bodies = _run(_item("g-point-en"), monkeypatch, tmp_path, fault)
    assert len(bodies) == 2 and "<correction>" in bodies[1]["messages"][-1]["content"]
    assert "stream" not in bodies[1]  # as live: only the draft is streamed
    assert out["status"] == "replaced" and out["post_check"]["attempts"] == 2


def test_an_unknown_store_access_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A turn that starts to read something new must stop, never pass on a made-up answer."""
    from km.conversation import turn

    real = turn._compose_turn

    def reads_more(engine: Any, *a: Any, **k: Any) -> Any:
        with engine.begin() as conn:
            conn.execute("SELECT 1")
        return real(engine, *a, **k)

    monkeypatch.setattr(turn, "_compose_turn", reads_more)
    with pytest.raises(F.NoStore, match="does not know"):
        _run(_item("g-point-en"), monkeypatch, tmp_path)


def test_a_function_km_no_longer_has_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    from km.retrieval import ask

    monkeypatch.delattr(ask, "tier3_stage")
    with pytest.raises(F.NoStore, match="behind km.*tier3_stage"):
        F.install()


def test_a_real_engine_reaches_the_real_function() -> None:
    """The switches are transparent to anything that is not the frozen store."""
    from km.conversation import store, turn

    F.install()
    F.install()  # once a process, however often it is called
    seen: list[str] = []

    class Conn:
        def execute(self, sql: Any, _params: Any = None) -> Any:
            seen.append(str(sql))
            raise RuntimeError("real")

    with pytest.raises(RuntimeError, match="real"):
        store.lock_unfinished_turn(Conn(), F.first_turn(_item("g-point-en")).trace_id)
    assert len(seen) == 1 and not hasattr(getattr(turn._beat, F._MARK), F._MARK)


def test_the_title_call(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    item = _item("g-point-en").model_copy(update={"secondary": ["title"]})
    out, bodies = _run(item, monkeypatch, tmp_path)
    assert out["secondary"]["title"] == {"title": "Stub conversation title", "failure": None}
    assert json.loads(json.dumps(bodies[1]))["max_tokens"] == 48
