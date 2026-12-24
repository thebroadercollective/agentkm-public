"""export_han_dump: verdict join, production-snapshot render, gold mapping, restore/drop runlines."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from packbuilder import export_han_dump as H


def _side(name: str, sha: str) -> dict[str, Any]:
    return {
        "canonical_name": name,
        "entity_class": "instance",
        "aliases": [{"alias": name, "language": ""}],
        "claims": [
            {"doc_sha256": sha, "filename": "f", "quote": "q", "attribute_surface": "a", "value_raw": "v"}
        ],
    }


def _key(left: dict, right: dict) -> str:
    from km.claims.adjudication.pair_key import pair_key_from_sides

    return pair_key_from_sides(left, right)


def _write_sitting(qa: Path, name: str, rows: list[dict], verdicts: list[dict]) -> None:
    (qa / name).write_text(
        json.dumps({"campaign_id": "c"}) + "\n" + "".join(json.dumps(r) + "\n" for r in rows),
        encoding="utf-8",
    )
    (qa / f"{name}.verdicts.jsonl").write_text(
        "".join(json.dumps(v) + "\n" for v in verdicts), encoding="utf-8"
    )


def test_load_owner_verdicts_joins_and_checks_keys(tmp_path: Path) -> None:
    row = {"item_id": "i1", "pair_key": "k1", "decision_audit_id": 7, "machine_verdict": "merge"}
    v = {
        "item_id": "i1",
        "pair_key": "k1",
        "verdict": "agree",
        "note": "",
        "decided_at": "t",
        "actor": "o",
        "effect": "none",
    }
    _write_sitting(tmp_path, "s.jsonl", [row], [v])
    got = H.load_owner_verdicts(tmp_path, ["s.jsonl"])
    assert (
        got[0]["decision_audit_id"] == 7 and got[0]["verdict"] == "agree" and got[0]["sitting"] == "s.jsonl"
    )
    _write_sitting(tmp_path, "bad.jsonl", [row], [{**v, "pair_key": "other"}])
    with pytest.raises(ValueError, match="pair_key differs"):
        H.load_owner_verdicts(tmp_path, ["bad.jsonl"])


class _NoRows:
    def mappings(self) -> _NoRows:
        return self

    def one_or_none(self) -> None:
        return None


class _FakeConn:
    def execute(self, *_a: Any, **_k: Any) -> _NoRows:
        return _NoRows()


@pytest.mark.parametrize(
    ("verdict", "gold"), [("agree", "accept"), ("disagree", "reject"), ("skip", "unsure")]
)
def test_render_uses_the_decision_snapshot(monkeypatch: pytest.MonkeyPatch, verdict: str, gold: str) -> None:
    from km.claims.adjudication import qa_sitting

    left, right = _side("甲", "a" * 64), _side("乙", "b" * 64)
    snap = {"left": left, "right": right}
    monkeypatch.setattr(qa_sitting, "decision_ref", lambda conn, row: {"evidence_snapshot": snap, "tier": 2})
    v = {
        "item_id": "i1",
        "pair_key": _key(left, right),
        "verdict": verdict,
        "machine_verdict": "merge",
        "combined_claims": 3,
        "signal_class": "nonsignal",
        "pair_script": "han",
    }
    row, st = H.render_owner_pair(_FakeConn(), v)  # type: ignore[arg-type]
    assert st == "ok" and row is not None
    assert row["gold"] == gold and row["trust"] == "human-gold" and row["tier"] == 2
    assert row["left"] == left and row["right"] == right


def test_render_counts_missing_and_mismatched(monkeypatch: pytest.MonkeyPatch) -> None:
    from km.claims.adjudication import qa_sitting

    left, right = _side("甲", "a" * 64), _side("乙", "b" * 64)
    v = {"item_id": "i1", "pair_key": "not-the-key", "verdict": "agree"}
    monkeypatch.setattr(qa_sitting, "decision_ref", lambda conn, row: {})
    assert H.render_owner_pair(_FakeConn(), v) == (None, "no_snapshot")  # type: ignore[arg-type]
    monkeypatch.setattr(
        qa_sitting, "decision_ref", lambda conn, row: {"evidence_snapshot": {"left": left, "right": right}}
    )
    assert H.render_owner_pair(_FakeConn(), v) == (None, "pair_key_mismatch")  # type: ignore[arg-type]


def test_runlines_follow_restore_md_and_refuse_km() -> None:
    lines = H.restore_runline()
    joined = "\n".join(lines)
    assert "TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C.UTF-8' LC_CTYPE 'C.UTF-8'" in joined
    assert "OWNER km" in joined and "--no-comments" in joined and "-j 2" in joined
    assert H.DUMP_SHA256 in joined and "CREATE EXTENSION IF NOT EXISTS vector" in joined
    assert "DROP DATABASE km_kmeval_han" in "\n".join(H.drop_runline())
    with pytest.raises(ValueError):
        H.restore_runline("km")
    with pytest.raises(ValueError):
        H.drop_runline("km")


@pytest.mark.skipif(not H.QA_DIR.is_dir(), reason="session-131 QA archive not on this host")
def test_real_archive_has_164_han_verdicts() -> None:
    got = H.load_owner_verdicts()
    assert len(got) == H.EXPECTED_OWNER_PAIRS
    assert {g["pair_script"] for g in got} == {"han"}
