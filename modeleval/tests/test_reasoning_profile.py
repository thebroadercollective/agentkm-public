"""OI-799, the kmeval half: kmeval reads km's ONE-place reasoning profile (``km.common.reasoning``), its
preflight sends only switches rendered from it, a run refuses without it, and a run records it (name + digest
per alias).

* the record and its digest (every profile field moves the digest);
* the refusals (no module in the km tree, an unreadable / malformed km.toml, an unknown profile);
* the preflight, byte-identical to the pre-OI-799 preflight under the code-default table (a golden captured
  from the UNCHANGED code, ``tests/data/preflight_wire_golden.json``), and following a ONE-place table change
  (two profiles; a split table);
* a source pin: no kmeval module writes a reasoning key itself;
* the daemon: a run refuses (nothing spawned, nothing sent) on an unresolvable profile or a preflight that
  verified other digests; a run records the profile in run.json; resume refuses a changed profile; and a
  two-profile run end to end, whose recorded km-generate bodies carry the profile's fields.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import sys
import threading
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from km.common import reasoning as kmr

from kmeval import kmpin
from kmeval import reasoning as R
from kmeval.capture import invariants
from kmeval.capture.identity import ALIASES
from kmeval.preflight import run_preflight
from kmeval.runner import common, daemon
from tests.capture_helpers import FakeLLM
from tests.runner_harness import REPO, Store
from tests.test_preflight_checks import Features, _make_handler

MODELEVAL = Path(__file__).resolve().parents[1]
GOLDEN = Path(__file__).resolve().parent / "data" / "preflight_wire_golden.json"
KM_TOML = (REPO / "km.toml").read_text(encoding="utf-8")

#: every alias on a serve that reads reasoning_effort (with the R-137-3 budget field kept)
EFFORT_ALL = """
[llm.reasoning]
default = "effort"
[llm.reasoning.models]
"km-generate" = "effort"
[llm.reasoning.profiles.effort]
off = { reasoning_effort = "none" }
on = { reasoning_effort = "high" }
budget_field = "thinking_token_budget"
"""
#: only km-generate moves; the extract / adjudication aliases keep the Qwen switch
EFFORT_GENERATE = """
[llm.reasoning.models]
"km-generate" = "effort"
[llm.reasoning.profiles.effort]
off = { reasoning_effort = "none" }
on = { reasoning_effort = "high" }
budget_field = "thinking_token_budget"
"""


# ------------------------------------------------------------------------------------------- record and
# digest


def test_code_default_record_names_every_alias_and_km_generate_is_budgeted() -> None:
    rec = R.resolve(None)
    assert rec["source"] == "km.common.reasoning"
    assert set(rec["aliases"]) == set(ALIASES)
    assert rec["aliases"]["km-generate"]["profile"] == "qwen-chat-template-budgeted"
    for a in ("km-extract-1", "km-extract-2", "km-adjudication"):
        assert rec["aliases"][a]["profile"] == "qwen-chat-template"
    # km.toml today carries no [llm.reasoning]: the snapshot's table IS the code default
    assert R.resolve(KM_TOML) == rec
    budgeted = rec["profiles"]["qwen-chat-template-budgeted"]
    assert budgeted["digest"] == R.profile_digest(kmr.QWEN_CHAT_TEMPLATE_BUDGETED)
    assert budgeted["fields"] == {
        "name": "qwen-chat-template-budgeted",
        "off": {"chat_template_kwargs": {"enable_thinking": False}},
        "on": {"chat_template_kwargs": {"enable_thinking": True}},
        "can_disable": True,
        "budget_field": "thinking_token_budget",
    }
    json.dumps(rec)  # plain JSON (run.json / the preflight record)


@pytest.mark.parametrize(
    "change",
    [
        {"name": "other"},
        {"off": {"chat_template_kwargs": {"enable_thinking": None}}},
        {"on": {"reasoning_effort": "high"}},
        {"can_disable": False},
        {"budget_field": None},
    ],
)
def test_every_profile_field_moves_the_digest(change: dict[str, Any]) -> None:
    base = kmr.QWEN_CHAT_TEMPLATE_BUDGETED
    assert {f.name for f in dataclasses.fields(base)} == set(R.profile_fields(base))
    assert R.profile_digest(dataclasses.replace(base, **change)) != R.profile_digest(base)


def test_render_fields_is_kms_render_of_kms_intent() -> None:
    t = R.load_table(None)
    assert R.render_fields(t, "km-extract-1", False) == {"chat_template_kwargs": {"enable_thinking": False}}
    assert R.render_fields(t, "km-generate", True, budget=32) == {
        "chat_template_kwargs": {"enable_thinking": True},
        "thinking_token_budget": 32,
    }
    assert R.render_fields(t, "km-extract-1", True, budget=32) == {
        "chat_template_kwargs": {"enable_thinking": True}
    }
    e = R.load_table(KM_TOML + EFFORT_ALL)
    assert R.render_fields(e, "km-adjudication", False) == {"reasoning_effort": "none"}


# ------------------------------------------------------------------------------------------------- refusals


@pytest.mark.parametrize(
    ("km_toml", "why"),
    [
        ("[llm\n", "cannot be read"),
        ('[llm.reasoning]\ndefault = "nope"\n', "unknown profile"),
        ('[llm.reasoning.models]\n"km-generate" = "nope"\n', "unknown profile"),
        ("[llm.reasoning]\nshape = 1\n", "unknown keys"),
        ("[llm.reasoning.profiles.x]\noff = 1\non = {}\n", "needs 'off' and 'on'"),
    ],
)
def test_unresolvable_tables_refuse(km_toml: str, why: str) -> None:
    with pytest.raises(R.ReasoningUnresolved, match=why):
        R.resolve(km_toml)


def test_unreadable_path_refuses(tmp_path: Path) -> None:
    with pytest.raises(R.ReasoningUnresolved, match="cannot be read"):
        R.resolve(tmp_path / "absent.toml")


def test_a_km_tree_without_the_module_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    """A pinned km tree older than OI-799 has no km.common.reasoning: a refusal, never a traceback."""
    monkeypatch.setitem(sys.modules, "km.common.reasoning", None)
    with pytest.raises(R.ReasoningUnresolved, match="has no km.common.reasoning"):
        R.resolve(None)


# ------------------------------------------------------------------------------------------------ preflight


@pytest.fixture
def serve() -> Iterator[Any]:
    servers: list[ThreadingHTTPServer] = []

    def start(**kw: Any) -> tuple[str, Features]:
        f = Features(**kw)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(f))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return f"http://127.0.0.1:{srv.server_address[1]}/v1", f

    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


def test_golden_was_captured_from_the_unchanged_preflight() -> None:
    g = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert g["captured_from"].endswith(":modeleval/kmeval/preflight/core.py")
    assert len(g["mixes"]) == 6 and all(len(v) == 7 for v in g["mixes"].values())


@pytest.mark.parametrize("table_source", ["code-default", "km.toml"])
@pytest.mark.parametrize("mix", list(json.loads(GOLDEN.read_text(encoding="utf-8"))["mixes"]))
def test_preflight_bodies_are_byte_identical_to_the_pre_oi799_preflight(
    serve: Any, mix: str, table_source: str
) -> None:
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))["mixes"][mix]
    base, f = serve(**json.loads(mix))
    run_preflight(base, "cand", "k", timeout=10, km_toml=None if table_source == "code-default" else KM_TOML)
    assert [json.dumps(b, ensure_ascii=False) for b in f.seen] == golden


def test_preflight_follows_a_one_place_profile_change(serve: Any) -> None:
    base, f = serve()
    rep = run_preflight(base, "cand", "k", timeout=10, km_toml=KM_TOML + EFFORT_ALL)
    assert rep.check("reasoning_profile").status == "ok"
    assert rep.reasoning is not None
    assert {v["profile"] for v in rep.reasoning["aliases"].values()} == {"effort"}
    # no body carries the Qwen key; the legs that state an intent carry the profile's fields
    assert not any("chat_template_kwargs" in b for b in f.seen)
    efforts = [b.get("reasoning_effort") for b in f.seen]
    assert efforts == ["none", "none", None, "none", "high", "high", "none"]
    budget_body = f.seen[5]
    assert budget_body["thinking_token_budget"] == 32 and list(budget_body)[-1] == "thinking_token_budget"
    ids = [c.id for c in rep.checks]
    assert "thinking_false" in ids and "thinking_true" in ids  # one wire pair -> unsuffixed ids
    assert rep.check("thinking_false").status == "ok"
    assert 'reasoning_effort="none"' not in rep.check("thinking_false").detail  # ok legs carry no remedy text


def test_preflight_fails_a_serve_that_ignores_the_profiles_off_switch(serve: Any) -> None:
    base, _ = serve(effort_ignored=True)
    rep = run_preflight(base, "cand", "k", timeout=10, km_toml=KM_TOML + EFFORT_ALL)
    c = rep.check("thinking_false")
    # extract states the same switch on every call (OI-798); this serve answers it with empty content
    assert c.status == "fail" and set(c.blocks) == {"adjudication", "generate", "extract"}
    assert 'reasoning_effort="none"' in c.detail


def test_a_split_table_runs_one_leg_pair_per_switch_with_its_own_blocks(serve: Any) -> None:
    base, f = serve(effort_ignored=True)
    rep = run_preflight(base, "cand", "k", timeout=10, km_toml=KM_TOML + EFFORT_GENERATE)
    by_id = {c.id: c for c in rep.checks}
    qwen, effort = by_id["thinking_false@qwen-chat-template"], by_id["thinking_false@effort"]
    assert qwen.status == "ok"  # the Qwen switch is honoured by this serve
    assert effort.status == "fail" and effort.blocks == [
        "generate"
    ]  # only km-generate reads reasoning_effort
    assert "thinking_false" not in by_id
    # the budget check runs under km-generate's (effort) profile
    [budget_body] = [b for b in f.seen if "thinking_token_budget" in b]
    assert budget_body["reasoning_effort"] == "high" and "chat_template_kwargs" not in budget_body
    assert rep.reasoning is not None
    assert rep.reasoning["aliases"]["km-generate"]["profile"] == "effort"
    assert rep.reasoning["aliases"]["km-extract-1"]["profile"] == "qwen-chat-template"


def test_preflight_with_an_unresolvable_profile_blocks_everything_and_sends_no_switch(serve: Any) -> None:
    base, f = serve()
    rep = run_preflight(base, "cand", "k", timeout=10, km_toml='[llm.reasoning]\ndefault = "nope"\n')
    c = rep.check("reasoning_profile")
    assert c.status == "fail" and sorted(c.blocks) == sorted(["extract", "generate", "adjudication"])
    assert rep.reasoning is None
    assert [b.get("chat_template_kwargs") for b in f.seen] == [None]  # only the key-absent leg was sent
    for cid in (
        "json_schema",
        "thinking_false",
        "thinking_true",
        "thinking_token_budget",
        "native_finish_reason",
    ):
        assert rep.check(cid).status == "unknown" and "not sent" in rep.check(cid).detail


# ----------------------------------------------------------------------------------------------- source pin

_KEYS = {"chat_template_kwargs", "enable_thinking", "thinking_token_budget", "reasoning_effort"}
#: Stated exemptions (path, key): the UI label table keys checks by their ids, and one check id is the budget
#: field's name — a display string, never a request field.
_EXEMPT = {("kmeval/api/routes_misc.py", "thinking_token_budget")}


def test_no_kmeval_module_writes_a_reasoning_key_itself() -> None:
    """Every reasoning field kmeval sends comes from km's table (kmeval.reasoning.render_fields). Reading a
    recorded body's key (invariants, detectors) is not writing one; the test stubs (kmeval/testing) answer,
    never send."""
    hits: list[str] = []
    for py in sorted((MODELEVAL / "kmeval").rglob("*.py")):
        if "testing" in py.relative_to(MODELEVAL / "kmeval").parts:
            continue
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                for k in node.keys:
                    rel = str(py.relative_to(MODELEVAL))
                    if isinstance(k, ast.Constant) and k.value in _KEYS and (rel, k.value) not in _EXEMPT:
                        hits.append(f"{py.relative_to(MODELEVAL)}:{k.lineno} dict key {k.value!r}")
            elif isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg in _KEYS:
                        hits.append(f"{py.relative_to(MODELEVAL)}:{node.lineno} keyword {kw.arg!r}")
            elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
                if isinstance(node.slice, ast.Constant) and node.slice.value in _KEYS:
                    hits.append(f"{py.relative_to(MODELEVAL)}:{node.lineno} assigns {node.slice.value!r}")
    assert hits == []


# ------------------------------------------------------------------------------------------------ invariants


def test_invariants_read_the_switch_through_the_profile() -> None:
    e = R.load_table(KM_TOML + EFFORT_GENERATE)
    body = {"reasoning_effort": "none", "max_tokens": 64}
    assert invariants.check_body("keywords", "km-generate", body, e) == []
    assert invariants.check_body("keywords", "km-generate", body) == ["small-call-thinking-false"]
    compose = {
        "reasoning_effort": "high",
        "thinking_token_budget": 2048,
        "max_tokens": 10240,
        "temperature": 0,
    }
    assert invariants.check_body("compose-point", "km-generate", compose, e) == []
    assert "composer-thinking-true" in invariants.check_body(
        "compose-point", "km-generate", {**compose, "reasoning_effort": "none"}, e
    )
    # the extract-serve sites state thinking off (OI-798), here under the canonical profile they keep
    extract = {
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {"type": "json_schema", "json_schema": {"strict": True}},
        "repetition_detection": {"min_count": 20},
    }
    assert invariants.check_body("extract", "km-extract-1", extract, e) == []
    assert "extract-thinking-false" in invariants.check_body(
        "extract", "km-extract-1", {**extract, "chat_template_kwargs": {"enable_thinking": True}}, e
    )


# ---------------------------------------------------------------------------------------------------- daemon


def _snapshot(st: Store, extra: str) -> None:
    snap = kmpin.snapshot_toml(KM_TOML + extra, km_root=REPO, store_root=str(st.tmp / "store"))
    st.snapshot.write_text(snap.text, encoding="utf-8")


@pytest.fixture
def fake() -> Iterator[FakeLLM]:
    f = FakeLLM(root="Fake/Cand-R")
    f.start()
    yield f
    f.stop()


def test_snapshot_round_trips_a_reasoning_table(tmp_path: Path) -> None:
    snap = kmpin.snapshot_toml(KM_TOML + EFFORT_GENERATE, km_root=REPO, store_root=str(tmp_path))
    per = kmpin.per_run_toml(snap.text, "Fake/Cand-R")
    assert R.resolve(per.text) == R.resolve(KM_TOML + EFFORT_GENERATE)
    assert R.resolve(per.text)["aliases"]["km-generate"]["profile"] == "effort"


def test_a_run_with_an_unresolvable_profile_fails_before_anything_is_spawned(
    tmp_path: Path, fake: FakeLLM
) -> None:
    st = Store(tmp_path)
    _snapshot(st, '\n[llm.reasoning]\ndefault = "nope"\n')
    st.queue("rbad", fake.base_url, ["generate"], preflight={"root": "Fake/Cand-R", "max_model_len": 131072})
    assert st.drive("rbad") == "failed"
    err = st.conn.execute("SELECT error FROM runs WHERE id='rbad'").fetchone()["error"]
    assert err.startswith("prepare: reasoning profile:") and "unknown profile" in err
    assert fake.requests == [] and st.calls("rbad", superseded=None) == []
    assert not (st.runs / "rbad").exists()  # refused before the run dir is made (review N1)


def test_an_unresolvable_profile_refuses_before_any_candidate_identity_read(
    tmp_path: Path, fake: FakeLLM, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No preflight record = the daemon would read the identity live; the profile refusal comes first."""
    st = Store(tmp_path)
    _snapshot(st, '\n[llm.reasoning]\ndefault = "nope"\n')

    def no_read(row: Any) -> Any:
        raise AssertionError("the candidate identity was read before the profile refusal")

    monkeypatch.setattr(daemon, "live_identity", no_read)
    st.queue("rnopre", fake.base_url, ["generate"])
    assert st.drive("rnopre") == "failed"
    err = st.conn.execute("SELECT error FROM runs WHERE id='rnopre'").fetchone()["error"]
    assert err.startswith("prepare: reasoning profile:") and not (st.runs / "rnopre").exists()


def test_a_run_whose_preflight_verified_other_digests_fails(tmp_path: Path, fake: FakeLLM) -> None:
    st = Store(tmp_path)
    verified = R.resolve(KM_TOML + EFFORT_ALL)
    pre = {"root": "Fake/Cand-R", "max_model_len": 131072, "identity_source": "v1", "reasoning": verified}
    st.queue("rmis", fake.base_url, ["generate"], preflight=pre)
    assert st.drive("rmis") == "failed"
    err = st.conn.execute("SELECT error FROM runs WHERE id='rmis'").fetchone()["error"]
    assert "the preflight verified" in err and "re-run the preflight" in err
    assert fake.requests == []


def test_a_run_records_its_profile_and_a_two_profile_run_sends_it(tmp_path: Path, fake: FakeLLM) -> None:
    """End to end through the REAL daemon -> worker subprocess -> km: km-generate on the effort profile, the
    rest on the Qwen switch; the preflight record verified the same digests."""
    st = Store(tmp_path)
    _snapshot(st, EFFORT_GENERATE)
    want = R.resolve(KM_TOML + EFFORT_GENERATE)
    pre = {"root": "Fake/Cand-R", "max_model_len": 131072, "identity_source": "v1", "reasoning": want}
    st.queue("r2p", fake.base_url, ["generate"], preflight=pre)
    assert st.drive("r2p") == "complete"
    spec = common.RunSpec.read(st.runs / "r2p")
    assert spec.reasoning == want
    assert spec.reasoning is not None and spec.reasoning["aliases"]["km-generate"]["profile"] == "effort"
    calls = st.calls("r2p", superseded=None)
    gen = [json.loads(c["request"]) for c in calls if c["alias"] == "km-generate"]
    assert gen and not any("chat_template_kwargs" in b for b in gen)
    efforts = {b.get("reasoning_effort") for b in gen}
    assert efforts <= {"none", "high"} and "high" in efforts
    composer = [
        json.loads(c["request"])
        for c in calls
        if c["step"].startswith("compose") and c["alias"] == "km-generate"
    ]
    assert composer and all(b["thinking_token_budget"] == 2048 for b in composer)
    table = R.load_table(Path(spec.km_toml))
    assert invariants.check_calls(calls, table) == []
    assert invariants.check_calls(calls) != []  # the canonical reading sees the remapped switch (sensitivity)


def test_a_default_run_records_the_code_default_profile(tmp_path: Path, fake: FakeLLM) -> None:
    st = Store(tmp_path)
    st.queue("rdef", fake.base_url, ["generate"])
    assert st.drive("rdef") == "complete"
    spec = common.RunSpec.read(st.runs / "rdef")
    assert spec.reasoning == R.resolve(None)


def test_resume_refuses_a_changed_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    toml = tmp_path / "km.toml"
    toml.write_text(KM_TOML, encoding="utf-8")
    rdir = tmp_path / "runs" / "rres"
    common.RunSpec(
        run_id="rres",
        candidate_base_url="http://127.0.0.1:9/v1",
        candidate_model="cand",
        candidate_root="Fake/Cand-R",
        max_model_len=131072,
        key_ref=None,
        concurrency=1,
        item_width=1,
        pack_ids={"generate": "generate-trivial"},
        km_toml=str(toml),
        reasoning=R.resolve(KM_TOML + EFFORT_ALL),
    ).write(rdir)
    monkeypatch.setenv("KMEVAL_RUNS", str(tmp_path / "runs"))
    # refused before the live identity read: nothing is sent to the (dead) candidate URL
    with pytest.raises(daemon.ReasoningRefused, match="changed since the run started"):
        daemon._resume_spec(None, {"id": "rres"})  # pyright: ignore[reportPrivateUsage]


def test_a_pre_oi799_run_json_still_loads(tmp_path: Path) -> None:
    raw = {
        "run_id": "old",
        "candidate_base_url": "u",
        "candidate_model": "m",
        "candidate_root": "r",
        "max_model_len": None,
        "key_ref": None,
        "concurrency": 1,
        "item_width": 1,
        "pack_ids": {},
        "km_toml": "x",
    }
    (tmp_path / "run.json").write_text(json.dumps(raw), encoding="utf-8")
    assert common.RunSpec.read(tmp_path).reasoning is None
