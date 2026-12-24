"""End to end through the REAL daemon -> fresh worker subprocess -> production km functions ->
CaptureTransport ->
a fake candidate. Wire invariants, call accounting, identity isolation across two candidates, pause/cancel."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from kmeval.capture import invariants
from tests.capture_helpers import FakeLLM
from tests.runner_harness import Store

ALL = ["extract", "generate", "adjudication"]


@pytest.fixture
def fake():
    f = FakeLLM(root="Fake/Cand-A")
    f.start()
    yield f
    f.stop()


def test_all_suites_end_to_end(tmp_path: Path, fake: FakeLLM) -> None:
    began = time.time()
    st = Store(tmp_path)
    st.queue("r1", fake.base_url, ALL)
    assert st.drive("r1") == "complete"
    calls = st.calls("r1", superseded=None)
    # every call km made reached the candidate exactly once, and nothing else did
    assert len(calls) == len(fake.requests)
    assert {r["auth"] for r in fake.requests} == {"Bearer sk-cand-test"}
    assert {r["body"]["model"] for r in fake.requests} == {"cand"}

    def forwarded(request: str) -> dict:
        body = {**json.loads(request), "model": "cand"}
        # the one field kmeval adds: an engine counts a streamed answer's tokens only when asked
        return {**body, "stream_options": {"include_usage": True}} if body.get("stream") else body

    assert sorted(json.dumps(forwarded(c["request"]), sort_keys=True) for c in calls) == sorted(
        json.dumps(r["body"], sort_keys=True) for r in fake.requests
    )
    assert invariants.check_calls(calls) == []
    steps = {c["step"] for c in calls}
    assert steps >= {
        "extract",
        "extract-relations",
        "support-judge",
        "compose-point",
        "compose-synth",
        "compose-regen",
        "title",
        "adj-pass1",
        "adj-verifier",
        "adj-hypernym",
    }
    for suite in ALL:
        outs = st.outputs("r1", suite)
        assert len(outs) == 3 if suite != "generate" else len(outs) == 6
        assert {s for s, _ in outs.values()} == {"done"}, outs
    run = st.conn.execute("SELECT progress, deviations, status FROM runs WHERE id='r1'").fetchone()
    prog = json.loads(run["progress"])
    for suite in ALL:
        assert (
            prog[suite]["generated"] is True
            and prog[suite]["stage"] == "score"
            and prog[suite]["bypass"] == 0
        )
        assert prog[suite]["done"] == prog[suite]["total"]
    assert prog["generate"]["out_tokens"] > 0
    devs = json.loads(run["deviations"])
    assert {d["id"] for d in devs} >= {"D3"}
    # the gateway ledger lands in the run dir, never in production's /srv/km/derived/gateway-ledger
    assert list((st.runs / "r1" / "gateway-ledger").rglob("*.jsonl"))
    prod = Path("/srv/km/derived/gateway-ledger")
    for suite in ALL:
        same_pid = prod.glob(f"*/*-{prog[suite]['pid']}.jsonl")  # process numbers come round again
        assert not [f for f in same_pid if f.stat().st_mtime >= began], suite


def _keyword_prompts(gen: dict, field: str) -> set:
    """How the one prompt that a stated model may still pick was picked."""
    return {
        o["secondary"]["keywords"]["prompt"][field] for _, o in gen.values() if "keywords" in o["secondary"]
    }


def _run_roots(st: Store, run_id: str) -> tuple[set, set]:
    gen = st.outputs(run_id, "generate")
    prompt_roots = {
        x["prompt"]["model_root"] for _, o in gen.values() if (x := o["secondary"].get("keywords"))
    }
    adj = st.outputs(run_id, "adjudication")
    serve_roots = {p["engine_root"] for _, o in adj.values() for p in o["pairs"]}
    return prompt_roots, serve_roots


def test_two_candidates_do_not_share_identity(tmp_path: Path) -> None:
    st = Store(tmp_path)
    a, b = FakeLLM(root="Fake/Cand-A"), FakeLLM(root="Other/Cand-B", served="candb")
    a.start()
    b.start()
    try:
        st.queue("ra", a.base_url, ["generate", "adjudication"])
        st.queue("rb", b.base_url, ["generate", "adjudication"], model="candb")
        assert st.drive("ra") == "complete"
        assert st.drive("rb") == "complete"
    finally:
        a.stop()
        b.stop()
    assert _run_roots(st, "ra") == ({"Fake/Cand-A"}, {"Fake/Cand-A"})
    assert _run_roots(st, "rb") == ({"Other/Cand-B"}, {"Other/Cand-B"})
    gen_b = st.outputs("rb", "generate")
    assert _keyword_prompts(gen_b, "source") == {"by_model"}
    # the conversation's prompts have no row per model: every candidate writes answers with the same two
    assert {p["id"] for _, o in gen_b.values() for p in o["prompts"]} == {"conv-point-v1", "conv-v1"}
    toml_b = (st.runs / "rb" / "km.toml").read_text()
    assert '"Other/Cand-B" = "v5-lite"' in toml_b and "Fake/Cand-A" not in toml_b
    assert {r["body"]["model"] for r in b.requests} == {"candb"}


def test_pause_and_cancel_flags(tmp_path: Path, fake: FakeLLM) -> None:
    st = Store(tmp_path)
    st.queue("rp", fake.base_url, ["generate"])
    st.conn.execute("UPDATE runs SET status='paused' WHERE id='rp'")
    from kmeval.runner import daemon

    st.conn.execute("UPDATE runs SET status='queued' WHERE id='rp'")
    # pause lands between items: the worker sees it before the first item and exits EXIT_PAUSED
    import os

    old = dict(os.environ)
    os.environ.update(st.env())
    try:
        row = st.conn.execute("SELECT * FROM runs WHERE id='rp'").fetchone()
        spec = daemon.prepare_run(st.conn, row)
        st.conn.execute("UPDATE runs SET status='paused' WHERE id='rp'")
        child = daemon.spawn_worker(spec, "generate")
        assert child.wait(timeout=120) == 3
        assert {s for s, _ in st.outputs("rp", "generate").values()} == {"pending"}
        # resume = back to queued; everything runs
        st.conn.execute("UPDATE runs SET status='queued' WHERE id='rp'")
        assert daemon.drive_run(st.conn, "rp", poll_s=0.1) == "complete"
        assert {s for s, _ in st.outputs("rp", "generate").values()} == {"done"}
        # cancel before start
        st.queue("rc", fake.base_url, ["generate"])
        row = st.conn.execute("SELECT * FROM runs WHERE id='rc'").fetchone()
        spec = daemon.prepare_run(st.conn, row)
        st.conn.execute("UPDATE runs SET status='cancelled' WHERE id='rc'")
        assert daemon.spawn_worker(spec, "generate").wait(timeout=120) == 4
    finally:
        os.environ.clear()
        os.environ.update(old)


def test_extract_repair_path_is_captured(tmp_path: Path) -> None:
    fake = FakeLLM(root="Fake/Cand-A", faults=frozenset({"extract_invalid_first"}))
    fake.start()
    try:
        st = Store(tmp_path)
        st.queue("rr", fake.base_url, ["extract"])
        assert st.drive("rr") == "complete"
    finally:
        fake.stop()
    calls = st.calls("rr", "extract")
    steps = [c["step"] for c in calls]
    assert steps.count("extract-repair") == steps.count("extract") > 0
    assert invariants.check_calls(calls) == []
    assert {status for status, _ in st.outputs("rr", "extract").values()} == {"done"}


def test_parallel_items_give_the_same_outputs_as_serial(tmp_path: Path, fake: FakeLLM) -> None:
    """Items now run up to the run's concurrency at once (owner report: a 4-slot endpoint saw one request).
    The production code must be safe to run concurrently: concurrency 1 and 4 deliver identical outputs."""
    st = Store(tmp_path)
    st.queue("serial", fake.base_url, ["extract", "adjudication"], concurrency=1)
    st.queue("parallel", fake.base_url, ["extract", "adjudication"], concurrency=4)
    assert st.drive("serial") == "complete" and st.drive("parallel") == "complete"
    for suite in ("extract", "adjudication"):
        a, b = st.outputs("serial", suite), st.outputs("parallel", suite)
        assert {k: s for k, (s, _) in a.items()} == {k: s for k, (s, _) in b.items()}
        strip = lambda o: json.loads(  # noqa: E731
            json.dumps(o, sort_keys=True).replace("serial", "RUN").replace("parallel", "RUN")
        )
        assert {k: strip(o) for k, (_, o) in a.items()} == {k: strip(o) for k, (_, o) in b.items()}, suite
