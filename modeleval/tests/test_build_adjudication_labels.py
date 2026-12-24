"""build_adjudication W-A1 / W-A2 label kit: blind renders, byte shards, controls first, finalize."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from packbuilder import build_adjudication as B
from tests.test_build_adjudication_select import row


def _queue(n: int) -> list[dict[str, Any]]:
    return [
        row(
            i,
            f"水泵{i}",
            f"水泵{i} 系统" if i % 3 == 0 else f"阀门{i}",
            path="two_high_llm",
            pair_script="han",
        )
        for i in range(n)
    ]


def _controls() -> list[B.Control]:
    return [
        B.Control(r["pair_key"], r, "same" if i % 2 else "different", "owner-han")
        for i, r in enumerate(row(900 + j, f"泵{j}", f"泵{j}机") for j in range(5))
    ]


def _out(tmp_path: Path) -> Path:
    return tmp_path / "local-only" / "L3c"


def _write_outputs(shards: list[dict[str, Any]], label_of: Any) -> None:
    for sh in shards:
        Path(sh["output"]).write_text(
            "".join(
                json.dumps({"unit_id": u, "label": label_of(u), "basis": "other", "note": "n"}) + "\n"
                for u in sh["unit_ids"]
            ),
            "utf-8",
        )


def test_refuses_outside_local_only(tmp_path: Path) -> None:
    with pytest.raises(B.BuildError, match="local-only"):
        B.stage_labels(_queue(3), [], tmp_path / "out")


def test_stage_labels_shards_are_blind_byte_budgeted_controls_first(tmp_path: Path) -> None:
    q = _queue(60)
    rep = B.stage_labels(q, _controls(), _out(tmp_path), seed="s", budget=10_000)
    assert rep["units"] == 60 and rep["shards"]["a"] >= 2
    key = json.loads((_out(tmp_path) / "key" / "a1-key.json").read_text("utf-8"))
    for ps in ("a", "b"):
        seen: list[str] = []
        for sh in key["passes"][ps]:
            lines = Path(sh["render"]).read_text("utf-8").splitlines()
            units = [json.loads(x) for x in lines]
            assert [u["unit_id"] for u in units] == sh["unit_ids"]
            assert sh["unit_ids"][: len(sh["controls"])] == sh["controls"]
            assert len(sh["controls"]) == B.CONTROLS_PER_SHARD
            prompt = Path(sh["prompt"]).read_text("utf-8")
            assert sh["render"] in prompt and sh["output"] in prompt and "{{" not in prompt
            assert len(prompt.encode()) + sum(len(x.encode()) + 1 for x in lines) <= 10_000
            for u in units:
                B.assert_blind(u)
                assert set(u) == {"unit_id", "left", "right"}
                assert set(u["left"]) <= {
                    "name",
                    "aliases",
                    "type",
                    "class",
                    "description",
                    "claims",
                    "identifiers",
                }
            blob = "\n".join(lines)
            for forbidden in ("two_high_llm", "middle_band", "resolver", "0.9", "pair_key", "e-水泵"):
                assert forbidden not in blob
            seen += [u for u in sh["unit_ids"] if u not in sh["controls"]]
        assert sorted(seen) == sorted(key["units"])  # each unit exactly once per pass
    order_a = [u for sh in key["passes"]["a"] for u in sh["unit_ids"] if u in key["units"]]
    order_b = [u for sh in key["passes"]["b"] for u in sh["unit_ids"] if u in key["units"]]
    assert order_a != order_b  # pass-seeded order
    ctl_ids = [c for ps in ("a", "b") for sh in key["passes"][ps] for c in sh["controls"]]
    assert len(ctl_ids) == len(set(ctl_ids))  # one opaque id per control instance


def test_assert_blind_catches_a_leak() -> None:
    with pytest.raises(B.BuildError):
        B.assert_blind({"left": {"claims": [{"score": 1}]}})


def test_full_label_round_trip(tmp_path: Path) -> None:
    q = _queue(24)
    out = _out(tmp_path)
    B.stage_labels(q, _controls(), out, seed="s")
    key = json.loads((out / "key" / "a1-key.json").read_text("utf-8"))
    units = key["units"]
    uids = sorted(units)
    # pass a: same for all; pass b: disagree on the first 6 units, unsure on the next 2
    _write_outputs(
        key["passes"]["a"], lambda u: key["controls"][u]["expected"] if u in key["controls"] else "same"
    )
    lab_b = {u: ("different" if k < 6 else "unsure" if k < 8 else "same") for k, u in enumerate(uids)}
    _write_outputs(key["passes"]["b"], lambda u: "unsure" if u in key["controls"] else lab_b[u])
    with pytest.raises(B.BuildError, match="a2-key"):
        B.finalize(out, {r["pair_key"]: r for r in q})  # A2 not staged yet
    rep = B.stage_reconcile(out, seed="s")
    assert rep == {"units": 24, "agree": 16, "disagree": 8, "shards": 1}
    k2 = json.loads((out / "key" / "a2-key.json").read_text("utf-8"))
    rend = [json.loads(x) for x in Path(k2["shards"][0]["render"]).read_text("utf-8").splitlines()]
    assert {u["unit_id"] for u in rend} == set(uids[:8])
    assert all({"labeller_x", "labeller_y"} <= set(u) for u in rend)
    B.assert_blind([{k: v for k, v in u.items()} for u in rend])
    # A2: the 6 different/same disagreements -> different; the 2 same/unsure -> unsure (dropped)
    _write_outputs(k2["shards"], lambda u: "different" if uids.index(u) < 6 else "unsure")
    kept, stats = B.finalize(out, {r["pair_key"]: r for r in q})
    assert stats["kept"] == 22 and stats["dropped_unsure"] == 2
    assert sorted(p.gold for p in kept).count("reject") == 6
    assert {p.trust for p in kept} == {"silver"} and {p.script_class for p in kept} == {"zh"}
    assert stats["controls"]["a"]["correct"] == stats["controls"]["a"]["shown"]
    assert stats["controls"]["b"]["unsure"] == stats["controls"]["b"]["shown"]
    assert stats["a1_agreement_rate"] == round(16 / 24, 4)


def test_finalize_refuses_incomplete_or_invalid_outputs(tmp_path: Path) -> None:
    q = _queue(10)
    out = _out(tmp_path)
    B.stage_labels(q, [], out, seed="s")
    key = json.loads((out / "key" / "a1-key.json").read_text("utf-8"))
    with pytest.raises(B.BuildError, match="missing"):
        B.finalize(out, {r["pair_key"]: r for r in q})
    _write_outputs(key["passes"]["a"], lambda u: "same")
    sh = key["passes"]["b"][0]
    Path(sh["output"]).write_text(
        json.dumps({"unit_id": sh["unit_ids"][0], "label": "maybe", "basis": "other", "note": ""}) + "\n",
        "utf-8",
    )
    with pytest.raises(B.BuildError, match="invalid"):
        B.finalize(out, {r["pair_key"]: r for r in q})
    Path(sh["output"]).write_text(
        "".join(
            json.dumps({"unit_id": u, "label": "same", "basis": "other", "note": "", "extra": 1}) + "\n"
            for u in sh["unit_ids"]
        ),
        "utf-8",
    )
    with pytest.raises(B.BuildError, match="invalid"):
        B.finalize(out, {r["pair_key"]: r for r in q})
    _write_outputs(key["passes"]["b"], lambda u: "same")
    lines = Path(sh["output"]).read_text("utf-8").splitlines()
    Path(sh["output"]).write_text("\n".join(lines[:-1]) + "\n", "utf-8")
    with pytest.raises(B.BuildError, match="missing"):
        B.finalize(out, {r["pair_key"]: r for r in q})
    _write_outputs(key["passes"]["b"], lambda u: "same")
    kept, stats = B.finalize(out, {r["pair_key"]: r for r in q})
    assert len(kept) == 10 and stats["a2_adjudicated"] == 0


def test_prompts_carry_the_sitting_rule_and_closed_schema() -> None:
    for p in (B.LABEL_PROMPT, B.ADJUDICATE_PROMPT):
        t = p.read_text("utf-8")
        assert "the two entities are the SAME referent" in t and "they are DIFFERENT referents" in t
        assert "SUBSET RULE" in t and "NAME-VARIANT GUARD" in t
        for b in B.BASIS:
            assert f"`{b}`" in t
        for ph in ("{{SHARD_ID}}", "{{N_UNITS}}", "{{RENDER_PATH}}", "{{OUTPUT_PATH}}"):
            assert ph in t
        assert "COUNTS ONLY" in t
    lit = B.LabelRecord.model_fields["basis"].annotation
    assert set(lit.__args__) == set(B.BASIS)  # type: ignore[union-attr]
