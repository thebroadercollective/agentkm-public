"""The label round as single judge calls: one pair a call, nothing sent unless asked, stopped after the first
ten."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from kmeval.judge.client import JudgeClient
from packbuilder import build_adjudication as BA
from packbuilder import build_link as BL
from packbuilder import label_calls as LC
from tests.test_build_link import _failed_round, _staged

pytestmark = pytest.mark.usefixtures("clear_canaries")


def _client(seen: list[dict[str, Any]], answer: Any = None, model: str = "claude-opus-5-6") -> JudgeClient:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/model/info"):
            data = [{"model_name": "km-verify", "litellm_params": {"model": model}}]
            return httpx.Response(200, json={"data": data})
        body = json.loads(req.content)
        seen.append(body)
        unit = json.loads(body["messages"][1]["content"])
        tank = any(unit[w]["name"].startswith("Tank") for w in ("left", "right"))
        label = "different" if tank else "same"
        out = answer if answer is not None else {"label": label, "basis": "other", "note": "n" * 400}
        msg = {"message": {"role": "assistant", "content": json.dumps(out)}, "finish_reason": "stop"}
        usage = {"prompt_tokens": 100, "completion_tokens": 10}
        return httpx.Response(200, json={"model": "km-verify", "choices": [msg], "usage": usage})

    return JudgeClient("http://j.test/v1", "k", max_retries=0, transport=httpx.MockTransport(handler))


def test_without_send_nothing_leaves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    out = _staged(tmp_path)
    capsys.readouterr()

    def never(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a client was made")

    monkeypatch.setattr(LC, "judge_from_env", never)
    monkeypatch.setattr(httpx.AsyncClient, "post", never)
    assert LC.main(["--out", str(out), "--wave", "a"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["sent"] == 0 and rep["note"] == "nothing was sent" and rep["units"] > 12
    assert not (out / "calls").exists()


def test_the_first_ten_then_the_rest(tmp_path: Path) -> None:
    out, seen = _staged(tmp_path), []
    first = LC.run(out, "a", client=_client(seen))
    assert first["sent"] == len(seen) == 10 and first["stopped"] == "--limit 10" and "written" not in first
    assert first["tokens"] == {"prompt_tokens": 1000, "completion_tokens": 100}
    assert first["tokens_for_the_rest"]["prompt_tokens"] == 100 * first["left"]
    assert not list((out / "out" / "A1-a").glob("*.labels.jsonl"))
    # one unit a call, without its id; the rubric without a file to read
    system, user = (m["content"] for m in seen[0]["messages"])
    assert set(json.loads(user)) == {"left", "right"}
    assert "The same name alone proves nothing" in system and "NAME-VARIANT GUARD" in system
    assert "{{" not in system and "RENDER" not in system and "`insufficient_evidence`" in system
    rest = LC.run(out, "a", client=_client(seen), limit=1000)
    assert rest["sent"] == first["left"] and rest["left"] == 0 and rest["stopped"] is None
    assert len(seen) == first["units"]  # the first ten are not paid for again
    key = json.loads((out / "key" / "a1-key.json").read_text())
    assert set(BA.read_pass(key["passes"]["a"])) >= set(key["units"])
    # the second reader answers for himself, and sees each pair the other way round
    a_units = {
        json.dumps([u["left"], u["right"]]) for u in (json.loads(b["messages"][1]["content"]) for b in seen)
    }
    n = len(seen)
    LC.run(out, "b", client=_client(seen), limit=1000)
    b_units = {
        json.dumps([u["right"], u["left"]])
        for u in (json.loads(b["messages"][1]["content"]) for b in seen[n:])
    }
    assert len(a_units & b_units) >= len(key["units"])
    assert len(seen) > 2 * len(key["units"])
    assert BL.check_controls(out)["b"]["false_same"] == 0
    assert BL.main(["reconcile", "--out", str(out)]) == 0


def test_failures_and_another_model_stop_the_run(tmp_path: Path) -> None:
    out, seen = _staged(tmp_path), []
    rep = LC.run(out, "a", client=_client(seen, answer={"label": "perhaps"}), limit=1000)
    assert "calls failed" in rep["stopped"] and rep["sent"] <= 4 and rep["labelled"] == 0


def test_the_adjudicator_sees_both_readers(tmp_path: Path) -> None:
    system = LC.system_prompt("A2")
    assert "disagreed" in system and "`labeller_x`" in system and "The same name alone" in system
    assert "RENDER" not in system and "{{" not in system


def _round_by_calls(tmp_path: Path, seen: list[dict[str, Any]]) -> Path:
    """Both passes asked through the client; reader a cannot tell on the known pairs."""
    out = _failed_round(tmp_path)
    for f in out.glob("out/A1-*/*.labels.jsonl"):
        f.unlink()
    LC.run(out, "a", client=_client(seen, {"label": "unsure", "basis": "other", "note": ""}), limit=1000)
    LC.run(out, "b", client=_client(seen), limit=1000)
    return out


def test_after_a_second_draw_only_the_new_controls_are_sent(tmp_path: Path) -> None:
    seen: list[dict[str, Any]] = []
    out = _round_by_calls(tmp_path, seen)
    before = {f: f.read_bytes() for f in out.glob("out/A1-*/shard-*.labels.jsonl")}
    BL.recontrol(BL.load_pairs(out / BL.CANARIES), out)
    assert LC.run(out, "a", client=None)["new_controls"] == 16
    for wave in "ab":
        n = len(seen)
        first = LC.run(out, wave, client=_client(seen))
        assert first["sent"] == 10 and first["left"] == 6
        rest = LC.run(out, wave, client=_client(seen), limit=16)
        assert rest["sent"] == 6 and rest["left"] == 0 and len(seen) == n + 16
    assert {f: f.read_bytes() for f in before} == before  # the main answers are the ones that were given
    controls = BL.check_controls(out)
    assert controls["a"]["right"] == 16 and controls["a"]["earlier_draws"][0]["right"] == 0


def test_another_reader_cannot_answer_the_new_controls(tmp_path: Path) -> None:
    seen: list[dict[str, Any]] = []
    out = _round_by_calls(tmp_path, seen)
    BL.recontrol(BL.load_pairs(out / BL.CANARIES), out)
    n = len(seen)
    with pytest.raises(BA.BuildError, match="nothing was sent"):
        LC.run(out, "a", client=_client(seen, model="claude-opus-6"), limit=1000)
    assert len(seen) == n
