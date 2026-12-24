"""Bundle build / load / independence (plan §4.6, §13 NEW-m1) on a tiny synthetic bundle (no corpus text)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from packbuilder import bundle as B

CANON = "Pump P-101 has a rated flow of 120 m3/h.\nThe pump is grey."


def _w(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def _side(name: str) -> dict:
    return {"canonical_name": name, "entity_class": "instance", "aliases": [], "claims": []}


def make_staging(tmp: Path) -> tuple[Path, Path]:
    sha = "a" * 64
    canon_dir = tmp / "canon-src"
    canon_dir.mkdir()
    (canon_dir / f"{sha}.txt").write_bytes(CANON.encode())
    st = tmp / "local-only" / "staging"
    (st / "clone").mkdir(parents=True)
    _w(
        st / "clone" / "docs.jsonl",
        [
            {
                "sha256": sha,
                "doc_id": "d1",
                "language": "en",
                "canon_sha256": hashlib.sha256(CANON.encode()).hexdigest(),
            }
        ],
    )
    chunk = {
        "chunk_id": "c1",
        "doc_id": "d1",
        "doc_sha256": sha,
        "seq": 0,
        "kind": "text",
        "section": None,
        "language": "en",
        "text": CANON[:40],
        "char_start": 0,
        "char_end": 40,
        "token_count": 10,
        "page": None,
        "kind_eligible": True,
        "quoted": False,
        "extract_eligible": True,
        "retrievable": True,
        "graphic_dropped": False,
        "code_share": 0.0,
        "production_extract_eligible": True,
    }
    _w(st / "clone" / "chunks.jsonl", [chunk])
    _w(
        st / "clone" / "known_attributes.jsonl",
        [
            {
                "doc_id": "d1",
                "doc_sha256": sha,
                "language": "en",
                "known_attributes": [
                    {"canonical_name": "rated flow", "value_type": "quantity", "unit": "m3/h", "aliases": []}
                ],
                "known_attributes_meta": {"selector": "relevance-v1"},
                "reason": None,
            }
        ],
    )
    _w(
        st / "clone" / "pages.jsonl",
        [
            {
                "page_id": "p1",
                "kind": "entity",
                "title": "Pump",
                "markdown": "# Pump",
                "cited_doc_sha256s": {sha: 1},
            }
        ],
    )
    row = {"item_id": "i1", "pair_key": "k", "stratum": "s:p", "signal_class": "nonsignal"}
    _w(
        st / "clone" / "han_queue.jsonl",
        [{"_header": True}, {**row, "left": _side("A"), "right": _side("B")}],
    )
    (st / "clone" / "export_meta.json").write_text("{}", encoding="utf-8")
    return st, canon_dir


def test_build_load_and_idempotent(tmp_path: Path) -> None:
    st, canon = make_staging(tmp_path)
    out = tmp_path / "out"
    sha = B.build_bundle(st, out, canon_dir=canon)
    root = out / f"source-bundle-{sha[:8]}"
    counts = B.load_bundle(root)
    assert counts["chunks"] == 1 and counts["chunks_text_equals_canon_slice"] == 1
    assert counts["clone/han_queue.jsonl"] == 1 and counts["pages"] == 1
    man = json.loads((root / "MANIFEST.json").read_text())
    assert man["counts"]["per_language"]["en"]["eligible_chunks"] == 1
    assert B.build_bundle(st, out, canon_dir=canon) == sha  # same content -> same sha, no second dir
    assert len([p for p in out.iterdir() if p.name.startswith("source-bundle-")]) == 1


def test_tamper_is_detected(tmp_path: Path) -> None:
    st, canon = make_staging(tmp_path)
    sha = B.build_bundle(st, tmp_path / "out", canon_dir=canon)
    root = tmp_path / "out" / f"source-bundle-{sha[:8]}"
    f = root / "clone" / "pages.jsonl"
    f.write_bytes(f.read_bytes().replace(b"Pump", b"Pomp"))
    with pytest.raises(B.BundleError, match="sha256"):
        B.load_bundle(root)


def test_canon_mismatch_refuses(tmp_path: Path) -> None:
    st, canon = make_staging(tmp_path)
    (canon / f"{'a' * 64}.txt").write_bytes(b"different")
    with pytest.raises(B.BundleError, match="canon"):
        B.build_bundle(st, tmp_path / "out", canon_dir=canon)


def test_independence_passes_on_bundle(tmp_path: Path) -> None:
    st, canon = make_staging(tmp_path)
    out = tmp_path / "out"
    sha = B.build_bundle(st, out, canon_dir=canon)
    res = B.independence_check(out / f"source-bundle-{sha[:8]}", out)
    assert res["ok"], res
    assert res["refused"] == []
    assert res["counts"]["bundle_sha256"] == sha


def _probe(tmp_path: Path, code: str) -> dict:
    return B.run_isolated(bundle=None, allow=B.default_allowlist(tmp_path / "b", tmp_path / "o"), probe=code)


def test_hook_refuses_km_env(tmp_path: Path) -> None:
    res = _probe(tmp_path, "open('/etc/km/env')")
    assert not res["ok"] and "open refused" in res["error"]
    assert res["refused"] == [["open", "/etc/km/env"]]


def test_hook_refuses_km_env_even_when_allowlisted(tmp_path: Path) -> None:
    res = B.run_isolated(bundle=None, allow=["/etc"], probe="open('/etc/km/env')")
    assert not res["ok"] and res["refused"][0][1] == "/etc/km/env"


def test_hook_refuses_open_outside_allowlist(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    res = _probe(tmp_path, f"open({str(outside)!r})")
    assert not res["ok"] and res["refused"] == [["open", str(outside)]]


def test_hook_allows_inside_allowlist(tmp_path: Path) -> None:
    inside = tmp_path / "o" / "f.txt"
    inside.parent.mkdir()
    inside.write_text("x")
    assert _probe(tmp_path, f"open({str(inside)!r}).read()")["ok"]


def test_hook_refuses_socket_connect(tmp_path: Path) -> None:
    res = _probe(tmp_path, "import socket; socket.create_connection(('127.0.0.1', 9), timeout=1)")
    assert not res["ok"]
    assert res["refused"] and res["refused"][0][0] == "socket.connect"


def test_child_has_no_km_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KM_DATABASE_URL", "postgresql://x@y/km")
    res = _probe(tmp_path, "import os; assert not [k for k in os.environ if k.startswith('KM_')]")
    assert res["ok"], res
