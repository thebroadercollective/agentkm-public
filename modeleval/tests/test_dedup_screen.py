"""packbuilder.dedup: passages, statistics, calibration, fan-out, the run (synthetic data, stub embedder)."""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

import numpy as np
import pytest

from packbuilder import dedup


def _para(word: str, n: int) -> str:
    """Letters-only filler prose (no digits, so the letter-share filter keeps it)."""
    return " ".join(f"{word}{chr(97 + i % 26)}{chr(97 + i // 26 % 26)}." for i in range(n))


def test_passages_deterministic_evenly_spaced_and_skip_numeric() -> None:
    paras = [_para("w" + chr(97 + j % 26), 60) for j in range(40)]
    paras.insert(5, " ".join(["123 456 789 | 10.5"] * 80))  # numeric table: mostly non-letters
    text = "\n\n".join(paras)
    a = dedup.passages(text, "en", k=6)
    assert a == dedup.passages(text, "en", k=6)
    assert len(a) == 6 and all(s < e for s, e in a) and a == sorted(a)
    assert all(sum(ch.isalpha() for ch in text[s:e]) / (e - s) >= 0.5 for s, e in a)
    assert a[0][0] < len(text) / 4 and a[-1][1] > len(text) * 3 / 4  # spread through the doc
    assert all(e - s <= 2 * dedup.TARGET_CHARS["en"] for s, e in a)


def test_passages_short_doc_and_zh_target() -> None:
    assert dedup.passages("tiny", "en") == []
    zh = "\n\n".join("水库调度" * 80 for _ in range(10))
    w = dedup.passages(zh, "zh", k=3)
    assert len(w) == 3 and all(e - s <= 2 * dedup.TARGET_CHARS["zh"] for s, e in w)


def _unit(*v: float) -> np.ndarray:
    a = np.asarray(v, dtype=np.float32)
    return a / np.linalg.norm(a)


def test_coverage_resists_one_shared_passage_max_does_not() -> None:
    shared = _unit(1, 0, 0, 0)
    a = np.stack([shared, _unit(0, 1, 0, 0), _unit(0, 0, 1, 0)])
    b = np.stack([shared, _unit(0, -1, 0, 0), _unit(0, 0, -1, 0)])
    assert dedup.pair_score(a, b) == pytest.approx(1.0)
    assert dedup.coverage_score(a, b) == pytest.approx(1 / 3)
    assert dedup.coverage_score(a, a) == pytest.approx(1.0)
    assert np.isnan(dedup.pair_score(a, np.zeros((0, 4), dtype=np.float32)))


def test_calibrate_operating_point() -> None:
    pos = [0.9, 0.8, 0.7, 0.6] * 5  # 20 positives
    neg = [0.1, 0.65, 0.2, 0.3]
    c = dedup.calibrate(pos, neg)
    # ceil(0.95 * 20) = 19th highest = 0.6 -> recall 1.0; 1 negative >= 0.6
    assert c["threshold"] == pytest.approx(0.6) and c["recall"] == 1.0
    assert c["false_positives"] == 1 and c["fp_rate"] == 0.25
    with pytest.raises(ValueError):
        dedup.calibrate([], neg)


def _fake_embed(calls: list[int]):
    lock = threading.Lock()

    def f(texts: list[str]) -> list[list[float]]:
        with lock:
            calls.append(len(texts))
        out = []
        for t in texts:
            seed = int(hashlib.sha256(t.encode()).hexdigest()[:8], 16)
            out.append(np.random.default_rng(seed).normal(size=16).tolist())
        return out

    return f


def test_embed_fanout_preserves_order_and_counts_requests() -> None:
    calls: list[int] = []
    texts = [f"t{i}" for i in range(21)]
    m, n = dedup.embed_fanout(texts, _fake_embed(calls), batch=8, workers=4)
    assert n == 3 and sorted(calls) == [5, 8, 8]
    single, _ = dedup.embed_fanout(["t7"], _fake_embed([]), batch=8)
    assert np.allclose(m[7], single[0])
    assert np.allclose(np.linalg.norm(m, axis=1), 1.0)


def test_probe_is_checkable() -> None:
    def emb(texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0], [0.99, 0.1], [0.0, 1.0]]

    pr = dedup.probe(emb)
    assert pr["ok"] and pr["dims"] == 2 and pr["cos_near"] > pr["cos_far"]
    assert not dedup.probe(lambda t: [[1.0, 0.0], [0.0, 1.0], [1.0, 0.0]])["ok"]


# --------------------------------------------------------------------------------------- run (tmp)


def _setup(tmp: Path, n_extra: int = 0):
    canon = tmp / "canon"
    canon.mkdir()
    body = {
        "en-h": "\n\n".join(_para("dam", 60) for _ in range(8)),
        "zh-h": "\n\n".join(_para("dam", 60) for _ in range(8)),  # identical text: a "translation"
        "ru-s": "\n\n".join(_para("quake", 60) for _ in range(8)),
        "zh-w": "\n\n".join(_para("code", 60) for _ in range(8)),
        "en-w": "\n\n".join(_para("code", 60) for _ in range(8)),  # dup of zh-w, NOT grouped
    }
    docs = []
    topic = {"h": "hydro", "s": "seismo", "w": "software"}
    for i, (k, t) in enumerate(body.items()):
        sha = f"{i:064d}"
        canon.joinpath(f"{sha}.txt").write_text(t, encoding="utf-8")
        docs.append(
            {
                "doc_sha256": sha,
                "language": k[:2],
                "topic": topic[k[-1]],
                "candidate": k != "zh-h",
                "exclusion_reasons": [] if k != "zh-h" else ["group-not-kept"],
                "name": k,
            }
        )
    cand = tmp / "c.json"
    cand.write_text(json.dumps({"docs": docs}), encoding="utf-8")
    ex = tmp / "e.json"
    ex.write_text(
        json.dumps(
            {
                "groups": [
                    {
                        "group_id": "fam:x",
                        "kinds": ["translation-family"],
                        "members": [{"sha256": docs[0]["doc_sha256"]}, {"sha256": docs[1]["doc_sha256"]}],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return cand, ex, canon, docs


def test_run_flags_ungrouped_duplicate_and_merges(tmp_path: Path) -> None:
    cand, ex, canon, docs = _setup(tmp_path)
    calls: list[int] = []
    rep = dedup.run(
        cand,
        ex,
        canon,
        tmp_path / "out",
        tmp_path / "local-only",
        embed=_fake_embed(calls),
        k=4,
        n_neg=50,
        write_exclusions=True,
    )
    cov = rep["stats"]["coverage"]
    assert (
        cov["calibration"]["positives"] == 1
        and cov["positives_by_kind"]["translation-family"]["recall_at_t"] == 1.0
    )
    pairs = {(f["a"], f["b"]) for f in rep["flagged"]}
    assert pairs == {tuple(sorted((docs[3]["doc_sha256"], docs[4]["doc_sha256"])))}
    assert rep["calls"]["texts"] == sum(calls) > 0
    merged = json.loads(ex.read_text())["dedup_screen"]
    assert [p[:2] for p in merged["pairs"]] == [list(next(iter(pairs)))]
    # committed report holds ids + numbers only
    blob = (tmp_path / "out" / "dedup-report.json").read_text()
    assert "dam0" not in blob and "code0" not in blob
    # re-score from the saved embeddings: no calls, same calibration, flags kept by the union merge
    calls.clear()
    rep2 = dedup.run(
        cand,
        ex,
        canon,
        tmp_path / "out",
        tmp_path / "local-only",
        embed=_fake_embed(calls),
        k=4,
        n_neg=50,
        reuse=True,
        write_exclusions=True,
    )
    assert calls == [] and rep2["stats"]["coverage"]["calibration"] == cov["calibration"]
    assert len(json.loads(ex.read_text())["dedup_screen"]["pairs"]) == 1


def test_run_refuses_outside_local_only_and_over_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cand, ex, canon, _ = _setup(tmp_path)
    with pytest.raises(SystemExit, match="local-only"):
        dedup.run(cand, ex, canon, tmp_path / "out", tmp_path / "loc", embed=_fake_embed([]))
    monkeypatch.setattr(dedup, "MAX_TEXTS", 10)
    with pytest.raises(SystemExit, match="budget"):
        dedup.run(cand, ex, canon, tmp_path / "out", tmp_path / "local-only", embed=_fake_embed([]), k=4)


def test_run_refuses_wrong_phase(tmp_path: Path) -> None:
    cand, ex, canon, _ = _setup(tmp_path)
    toml = tmp_path / "km.toml"
    toml.write_text('[system]\nphase = "ingestion"\n', encoding="utf-8")
    with pytest.raises(SystemExit, match="phase"):
        dedup.run(cand, ex, canon, tmp_path / "out", tmp_path / "local-only", embed=None, k=4, km_toml=toml)
