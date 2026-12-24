"""The two post-publish checks (kmeval.deploycheck), and the pack publisher they are run on."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import httpx
import pytest

from kmeval import deploycheck
from kmeval.judge.client import JudgeClient
from kmeval.packs import Pack
from kmeval.scoring.core import _calibration_value  # pyright: ignore[reportPrivateUsage]
from kmeval.testing import stub_judge
from packbuilder import publish as P
from tests.runner_harness import PACKS, Store

CAL_FILE = Path(P.__file__).parent / "calibration" / "v3-provisional.json"


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Store:
    st = Store(tmp_path)
    for k in [*os.environ]:
        if k.startswith("KMEVAL_"):
            monkeypatch.delenv(k)
    for k, v in st.env().items():
        monkeypatch.setenv(k, v)
    for k in ("KMEVAL_JUDGE_BASE_URL", "KMEVAL_JUDGE_API_KEY"):
        monkeypatch.setenv(k, "unused")  # check_free sets them; monkeypatch puts them back
    return st


def test_free_check_passes_on_the_real_runner(store: Store, tmp_path: Path, capfd) -> None:
    assert deploycheck.check_free(store.packs, store.snapshot, tmp_path / "dc") == 0
    out = capfd.readouterr().out
    assert "PASS" in out and "'extract-relations': 3" in out


def test_free_check_fails_when_kmeval_does_not_know_a_request(
    store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd
) -> None:
    """What the server would have done on a new km pin with the old capture: here the run itself stops."""
    toml = store.snapshot.read_text().replace('prompt_variant = "xp2d"', 'prompt_variant = "xp2a"')
    assert 'prompt_variant = "xp2a"' in toml
    broken = tmp_path / "app"
    shutil.copytree(
        Path(deploycheck.__file__).parent, broken / "kmeval", ignore=shutil.ignore_patterns("__pycache__")
    )
    c = broken / "kmeval" / "capture" / "classify.py"
    text = c.read_text()
    assert text.count('(("unit", "extract"), ("relation_step", "extract-relations"))') == 1
    c.write_text(text.replace('(("unit", "extract"), ("relation_step", "extract-relations"))', "()"))
    monkeypatch.setenv("PYTHONPATH", f"{broken}{os.pathsep}{os.environ['PYTHONPATH'].split(os.pathsep)[1]}")
    assert deploycheck.check_free(store.packs, store.snapshot, tmp_path / "dc") == 1
    out = capfd.readouterr().out
    assert "run failed" in out and "'unknown'" in out and "step-unknown" in out


def _judge(monkeypatch: pytest.MonkeyPatch, model: str, wrong: bool = False) -> tuple[JudgeClient, list[int]]:
    posts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            row = {"model_name": "km-verify", "litellm_params": {"model": f"anthropic/{model}"}}
            return httpx.Response(200, json={"data": [row]})
        posts.append(1)
        body = json.loads(request.content)
        assert "temperature" not in body
        ans = stub_judge.answer(json.loads(body["messages"][1]["content"]))
        if wrong and "claims" in ans:
            ans["claims"][0]["label"] = "U"
        msg = {"message": {"role": "assistant", "content": json.dumps(ans)}, "finish_reason": "stop"}
        return httpx.Response(200, json={"model": model, "choices": [msg], "usage": {"prompt_tokens": 1}})

    return JudgeClient("http://j.test/v1", "k", transport=httpx.MockTransport(handler)), posts


def test_judge_check_is_two_sends_and_names_the_model(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    c, posts = _judge(monkeypatch, "claude-opus-5-6")
    assert deploycheck.check_judge("claude-opus-5-6", c) == 0 and len(posts) == 2
    assert deploycheck.check_judge("claude-opus-5-6", _judge(monkeypatch, "claude-opus-5-5")[0]) == 1
    assert (
        deploycheck.check_judge("claude-opus-5-6", _judge(monkeypatch, "claude-opus-5-6", wrong=True)[0]) == 1
    )
    capsys.readouterr()


def test_publish_restamps_the_same_items_under_a_new_version(tmp_path: Path) -> None:
    gold = tmp_path / "gold"
    (gold / "L3a").mkdir(parents=True)
    (gold / "L3b" / "final").mkdir(parents=True)
    shutil.copy(PACKS / "extract-trivial" / "items.jsonl", gold / "L3a" / "extract-final.jsonl")
    shutil.copy(PACKS / "generate-trivial" / "items.jsonl", gold / "L3b" / "final" / "generate-items.jsonl")
    (gold / "L3d").mkdir()
    items = gold / "L3d" / "link-items.jsonl"
    shutil.copy(PACKS / "adjudication-trivial" / "items.jsonl", items)
    report = {"source_bundle_sha": "s" * 64, "budget_output_tokens": 1000, "kept": {"n": 6}}
    (gold / "L3d" / "link-report.json").write_text(json.dumps(report))
    cal = json.loads(CAL_FILE.read_text())
    plain: dict = {"gold": gold, "fingerprint": False, "check_pairs": False}
    a = P.publish("a" * 12, tmp_path / "v1", version=1, **plain)
    b = P.publish("b" * 12, tmp_path / "v2", version=2, calibration=cal, **plain)
    for suite in ("extract", "generate", "adjudication"):
        ia, ib = a[suite]["pack_id"], b[suite]["pack_id"]
        assert ia != ib and ia.replace("-v1-", "-v2-") == ib
        pa, pb = Pack(tmp_path / "v1" / ia), Pack(tmp_path / "v2" / ib)
        assert pa.manifest.items_sha256 == pb.manifest.items_sha256
        assert (pb.manifest.km_sha, pb.manifest.version) == ("b" * 12, 2)
        assert "detects_at" not in pb.manifest.calibration  # no planted-drop figure on a provisional floor
        if suite == "adjudication":
            assert (
                "noise_floor" not in pb.manifest.calibration
            )  # another question: the old floor says nothing
            continue
        assert pb.manifest.calibration["noise_floor_provisional"] is True
        assert set(_calibration_value(pb.manifest.calibration, "noise_floor")) == {"all", "en", "ru", "zh"}
    adj = Pack(tmp_path / "v2" / b["adjudication"]["pack_id"]).manifest
    assert {d.id for d in adj.deviations} == {"D7", "D-link"} and set(adj.prompt_shas) == {
        "link_first",
        "link_swapped",
        "link_containment",
    }
    gen = Pack(tmp_path / "v2" / b["generate"]["pack_id"])
    ids = {d.id for d in gen.manifest.deviations}
    assert "D5" not in ids and "D-conv" in ids  # the draft is streamed as live; follow-ups are still missing
    assert all("title" in i.secondary for i in gen.items)
    with pytest.raises(SystemExit, match="unknown suites"):
        P.publish("b" * 12, tmp_path / "v3", version=3, calibration={"extrct": {}}, **plain)


def test_publish_leaves_out_unlabelled_pairs_and_refuses_stale_ones(tmp_path: Path) -> None:
    gold, src = tmp_path, tmp_path / "L3d"
    assert "no labels yet" in P._adjudication("a" * 12, tmp_path / "out", 3, gold, {})["left_out"]
    src.mkdir()
    rows = [json.loads(x) for x in (PACKS / "adjudication-trivial" / "items.jsonl").read_text().splitlines()]
    rows[0]["pairs"][0]["link"]["built"]["version"] = "link-pack-0"
    (src / "link-items.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (src / "link-report.json").write_text("{}")
    with pytest.raises(SystemExit, match="link-pack-0.*rebuild"):
        P._adjudication("a" * 12, tmp_path / "out", 3, gold, {})
