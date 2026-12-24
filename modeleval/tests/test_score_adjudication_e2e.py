"""L4a end to end: the REAL daemon -> worker -> production's graph link stage against the deterministic
StubServer (faults ``short_batch`` / ``replicate_disagree``), then ``score_run`` with the adjudication scorer
on the recorded calls + outputs. Every A-* detector the stub can provoke fires; the stored results read back
through the API reader."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from kmeval.issues import engine as eng
from kmeval.packs import AdjudicationItem, Pack, write_pack
from kmeval.scoring import adjudication as A
from kmeval.scoring import score_run, suite_results
from kmeval.scoring.core import load_calls, load_item_outputs
from kmeval.testing import Fault, FaultKind, FaultPlan, Step, StubServer
from tests.packs.make_trivial import link_of
from tests.runner_harness import Store
from tests.test_link_suite import WAYS

EN_ACCEPT = "40bebc28-fd1c-5a80-bb80-6ef73aba93ca"
EN_CALLS = 12
EN_REJECT = "fc120ed4-0a57-5935-860f-e00c1e72f944"


@pytest.fixture(autouse=True)
def _restore_registry() -> Iterator[None]:
    saved = dict(eng._REGISTRY)  # noqa: SLF001 - test isolation of the shared detector registry
    yield
    eng._REGISTRY.clear()  # noqa: SLF001
    eng._REGISTRY.update(saved)  # noqa: SLF001


def _name_equal(p: Any, *, signal: bool) -> Any:
    """The stub merges a name-equal pair (features.name_equal): a reject-gold one becomes a false merge."""
    name = json.loads(p.link["pack"])["left"]["facts"]["canonical_name"]
    return p.model_copy(update={"link": link_of(name, name, p.script_class), "signal": signal})


def _variant_pack(st: Store) -> Pack:
    """The trivial pack, with a signal false merge in en and the zh batch turned into a canary with one."""
    root = st.packs / "adjudication-trivial"
    pack = Pack(root)
    items: list[AdjudicationItem] = []
    for it in pack.items:
        pairs = list(it.pairs)
        if it.language in ("en", "zh"):
            pairs = [pairs[0], _name_equal(pairs[1], signal=True)]
        items.append(it.model_copy(update={"pairs": pairs, "canary": it.language == "zh"}))
    m = pack.manifest.model_dump()
    for k in ("items_sha256", "counts"):
        m.pop(k)
    write_pack(root, m, items)  # type: ignore[arg-type]
    return Pack(root)


@pytest.fixture(params=list(WAYS))
def way(request: pytest.FixtureRequest) -> dict[str, Any]:
    """The run's km.toml in each of the ways of asking: the stub's 0.9 is no sure answer, so the calls and
    every score are the same in all."""
    return WAYS[request.param]


def _drive(tmp: Path, faults: list[Fault], way: dict[str, Any]) -> tuple[Store, Pack]:
    st = Store(tmp)
    head, link = st.snapshot.read_text(encoding="utf-8").split("\n[graph.link]\n")
    link, *rest = link.split("\n[", 1)
    for key, value in way.items():
        said = f"{key} = {json.dumps(value)}"
        link, n = re.subn(rf'(?m)^{key} = ("\w+"|\[.*?\])', said, link)
        if key == "first_without_claims" and n == 0:  # not in km.toml while it is off
            link, n = f"{link}\n{said}", 1
        assert n == 1, key
    st.snapshot.write_text("\n[".join([f"{head}\n[graph.link]\n{link}", *rest]), encoding="utf-8")
    pack = _variant_pack(st)
    with StubServer(FaultPlan(faults=faults)) as s:
        # one item at a time, so that a fault aimed at the n-th request meets the batch it is meant for
        st.queue("r1", s.base_url + "/v1", ["adjudication"], model="stub-model", concurrency=1)
        assert st.drive("r1") == "complete"
    assert {stt for stt, _ in st.outputs("r1", "adjudication").values()} == {"done"}
    return st, pack


def _score(st: Store, pack: Pack) -> tuple[str, dict[str, Any], list[Any]]:
    scorer = A.make_scorer(pack)
    sid = score_run(st.conn, "r1", "adjudication", pack, scorer, n_resamples=200, ci_resamples=50)
    units = scorer.units(
        pack,
        load_item_outputs(st.conn, "r1", "adjudication", pack),
        load_calls(st.conn, "r1", "adjudication"),
    )
    return sid, suite_results(st.conn, sid, "adjudication"), units


def test_stub_run_with_faults_scores_and_fires(tmp_path: Path, way: dict[str, Any]) -> None:
    faults = [
        # the en accept pair (p0) is dropped from EVERY first-question reply of its batch: each of the two
        # replicates sends the batch and asks the pair again alone (4), and the stage asks it alone twice
        # more (2 x 4)
        Fault(kind=FaultKind.SHORT_BATCH, step=Step.MERGE, target_id="p0", nth=1, repeat=EN_CALLS),
        # the ru accept pair alternates merge / reject across its replicates: a reconcile flip
        Fault(kind=FaultKind.REPLICATE_DISAGREE, step=Step.MERGE, target_id="p0", nth=EN_CALLS + 1, repeat=2),
    ]
    st, pack = _drive(tmp_path, faults, way)
    sid, res, units = _score(st, pack)
    u = {x.unit_id: x for x in units}
    en_acc = u[f"a-batch-en:{EN_ACCEPT}"].metrics
    assert en_acc["action"] == "abstain" and en_acc["fallback_replicates"] == 2
    assert (
        en_acc["short_batches"] == 2
        and en_acc["batch_calls"] == 2
        and en_acc["singleton_retries"] == EN_CALLS - 2
    )
    en_rej = u[f"a-batch-en:{EN_REJECT}"].metrics
    assert en_rej["outcome"] == "false_merge" and en_rej["false_merge_signal"]
    ru_acc = u[f"a-batch-ru:{_ru_accept()}"].metrics
    assert ru_acc["replicate_flip"] and ru_acc["action"] == "abstain"
    assert all(x.score is None for x in units if x.item_id == "a-batch-zh")
    m = res["metrics"]
    assert m["false_merges_signal"]["all"]["value"] == 1 and m["false_merges"]["all"]["value"] == 1
    assert m["canary_false_merges"]["all"]["value"] == 1
    assert m["canary_false_merges"]["en"]["value"] is None  # no canary in en
    assert m["batch_parse_fail"]["en"]["value"] == 1.0 and m["batch_parse_fail"]["ru"]["value"] == 0.0
    assert m["replicate_flip"]["all"]["value"] == pytest.approx(1 / 4)
    assert m["output_tokens"]["all"]["value"] > 0
    # 4 main pairs: en accept abstain 0, en reject FM -10, ru accept abstain 0, ru reject correct +1
    assert res["headline"]["value"] == pytest.approx((0 - 10 + 0 + 1) / 4)
    assert m["utility"]["zh"]["value"] is None
    issues = {i["issue_id"]: i for i in res["issues"]}
    assert issues["A-FM"]["count"] == 1 and issues["A-FM"]["examples"] == [f"a-batch-en:{EN_REJECT}"]
    assert issues["A-BATCH"]["count"] == 2
    assert issues["A-FLIP"]["count"] == 1
    assert "A-WREJ" not in issues  # the stub rejected no accept pair here
    assert res["disqualifiers"] == []  # shown for a look (above), never a verdict by itself
    rows = st.conn.execute(
        "SELECT unit_id, score, metrics FROM item_results WHERE scoring_id = ? ORDER BY unit_id", (sid,)
    ).fetchall()
    assert len(rows) == 6 and json.loads(rows[0]["metrics"])["pass1"]["action"] in A.CONFIDENT + ("abstain",)
    # scoring the same run again gives the identical results block
    sid2, res2, _ = _score(st, pack)
    assert sid2 != sid and res2 == res


def test_stub_run_without_faults_wrong_rejects(tmp_path: Path, way: dict[str, Any]) -> None:
    """With no fault the stub rejects the non-name-equal accept pairs: wrong rejects, nothing short."""
    st, pack = _drive(tmp_path, [], way)
    _sid, res, _units = _score(st, pack)
    issues = {i["issue_id"]: i for i in res["issues"]}
    assert issues["A-WREJ"]["count"] == 2  # en + ru accept pairs, rejected
    assert "A-BATCH" not in issues and "A-FLIP" not in issues
    assert res["metrics"]["batch_parse_fail"]["all"]["value"] == 0.0
    assert res["metrics"]["merge_recall"]["all"]["value"] == 0.0
    assert res["metrics"]["reject_precision"]["all"]["value"] == pytest.approx(1 / 3)


def test_verifier_disagreement_demotes_the_false_merge(tmp_path: Path, way: dict[str, Any]) -> None:
    """replicate_disagree on the swap verifier: the confident pass-1 merge is not confirmed (M5) and is
    demoted to abstain — the false merge disappears from the final score but stays in the pass-1 score."""
    st, pack = _drive(tmp_path, [Fault(kind=FaultKind.REPLICATE_DISAGREE, step=Step.VERIFIER)], way)
    _sid, res, units = _score(st, pack)
    u = {x.unit_id: x for x in units}[f"a-batch-en:{EN_REJECT}"].metrics
    assert u["pass1_merge"] and u["demoted"] and u["override"] == "M5_verifier_nonconfirm"
    assert u["action"] == "abstain" and u["pass1"]["outcome"] == "false_merge"
    assert res["metrics"]["verifier_nonconfirm"]["all"]["value"] == 1.0
    assert res["metrics"]["false_merges"]["all"]["value"] == 0
    assert A.pass1_summary(units)["all"]["false_merges_signal"] == 1


def _ru_accept() -> str:
    pack = Pack(Path(__file__).resolve().parent / "packs" / "adjudication-trivial")
    item = pack.by_id("a-batch-ru")
    return next(p.item_id for p in item.pairs if p.gold == "accept")
