"""Synthetic bundle + candidate table for the build_generate / contexts tests (no corpus text, no DB, no
network).

``make_bundle(tmp)`` writes ``bundle/clone/{docs,chunks,pages}.jsonl`` + ``bundle/canon/<sha>.txt`` +
``candidates.json`` and returns their paths. Per (language, topic): 5 documents x 16 chunks; every chunk's
text is a
handful of distinct sentences (unique tokens per chunk, so verbatim quotes are unique), its offsets index the
doc's canonical text; vectors cluster by topic (seeded)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from uuid import UUID

import numpy as np

LANGS = ("en", "ru", "zh")
TOPICS = ("hydro", "seismo", "software")
N_DOCS = 5
N_CHUNKS = 16
_EN = [
    "river",
    "dam",
    "flow",
    "gauge",
    "basin",
    "fault",
    "quake",
    "wave",
    "library",
    "module",
    "parser",
    "socket",
]
_RU = ["река", "плотина", "расход", "створ", "бассейн", "разлом", "толчок", "волна", "библиотека", "модуль"]
_ZH = ["河流", "大坝", "流量", "水位", "流域", "断层", "地震", "波速", "函数", "模块", "接口", "协议"]


def uid(*parts: object) -> str:
    return str(UUID(hashlib.md5("|".join(map(str, parts)).encode()).hexdigest()))


def sha(*parts: object) -> str:
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()


def sentence(lg: str, t: str, d: int, c: int, k: int) -> str:
    n = f"{d}{c}{k}"
    if lg == "en":
        w = _EN[(d + c + k) % len(_EN)]
        return f"The {t} {w} number {n} measured {100 + 7 * k + c} units at station S{n}."
    if lg == "ru":
        w = _RU[(d + c + k) % len(_RU)]
        return f"Объект {w} номер {n} показал {100 + 7 * k + c} единиц на станции С{n}."
    w = _ZH[(d + c + k) % len(_ZH)]
    return f"{w}观测站{n}记录了{100 + 7 * k + c}个单位的数值。"


def chunk_text(lg: str, t: str, d: int, c: int) -> str:
    return " ".join(sentence(lg, t, d, c, k) for k in range(5))


def make_bundle(tmp: Path, *, with_pages: bool = True) -> dict[str, Any]:
    root = tmp / "local-only" / "bundle"
    (root / "clone").mkdir(parents=True)
    (root / "canon").mkdir()
    docs, chunks, cands, pages = [], [], [], []
    vectors: dict[str, np.ndarray] = {}
    rng = np.random.default_rng(7)
    centre = {t: rng.normal(size=16) for t in TOPICS}
    for lg in LANGS:
        for t in TOPICS:
            for d in range(N_DOCS):
                s = sha(lg, t, d)
                doc_id = uid("doc", lg, t, d)
                texts = [chunk_text(lg, t, d, c) for c in range(N_CHUNKS)]
                canon = ""
                for c, tx in enumerate(texts):
                    start = len(canon)
                    canon += tx
                    chunks.append(
                        {
                            "chunk_id": uid("chunk", lg, t, d, c),
                            "doc_id": doc_id,
                            "doc_sha256": s,
                            "seq": c,
                            "kind": "text",
                            "section": None,
                            "language": lg,
                            "text": tx,
                            "char_start": start,
                            "char_end": start + len(tx),
                            "token_count": 120,
                            "page": None,
                            "kind_eligible": True,
                            "quoted": False,
                            "extract_eligible": True,
                            "retrievable": True,
                            "graphic_dropped": False,
                            "code_share": 0.0,
                            "production_extract_eligible": True,
                        }
                    )
                    v = centre[t] + 0.3 * rng.normal(size=16)
                    vectors[uid("chunk", lg, t, d, c)] = (v / np.linalg.norm(v)).astype(np.float32)
                    canon += "\n\n"
                (root / "canon" / f"{s}.txt").write_text(canon, encoding="utf-8")
                docs.append(
                    {
                        "doc_id": doc_id,
                        "sha256": s,
                        "canon_sha256": None,
                        "source_type": "techdoc",
                        "status": "active",
                        "language": lg,
                        "filename": f"{lg}-{t}-{d}.html",
                        "ext": "html",
                    }
                )
                cands.append(
                    {
                        "doc_sha256": s,
                        "name": f"{lg}-{t}-{d}.html",
                        "language": lg,
                        "topic": t,
                        "flags": {},
                        "group": None,
                        "candidate": True,
                    }
                )
            if with_pages:
                shas = [sha(lg, t, d) for d in range(N_DOCS)]
                pages.append(
                    {
                        "page_id": uid("page", lg, t, "strict"),
                        "kind": "entity",
                        "title": f"{t} station",
                        "markdown": f"# {t} station\n\nA page about the {t} station network.",
                        "rev": 1,
                        "entity_id": uid("ent", lg, t),
                        "topic_slug": None,
                        "cited_doc_sha256s": {shas[0]: 3, shas[1]: 1},
                        "n_contributing_claims": 4,
                    }
                )
                pages.append(
                    {
                        "page_id": uid("page", lg, t, "loose"),
                        "kind": "topic",
                        "title": f"{t} overview",
                        "markdown": "Overview.",
                        "rev": 1,
                        "entity_id": None,
                        "topic_slug": t,
                        "cited_doc_sha256s": {shas[2]: 2, "f" * 64: 5},
                        "n_contributing_claims": 7,
                    }
                )
    # one doc that is NOT a candidate and one rejected doc: both must stay out of the corpus / universe
    for name, status, cand in (("x-excluded", "active", False), ("x-rejected", "rejected", True)):
        s = sha(name)
        docs.append(
            {
                "doc_id": uid("doc", name),
                "sha256": s,
                "canon_sha256": None,
                "source_type": "paper",
                "status": status,
                "language": "en",
                "filename": f"{name}.pdf",
                "ext": "pdf",
            }
        )
        cands.append(
            {
                "doc_sha256": s,
                "name": name,
                "language": "en",
                "topic": "hydro",
                "flags": {},
                "group": None,
                "candidate": cand,
            }
        )
        tx = chunk_text("en", "hydro", 9, 9)
        chunks.append(
            {
                "chunk_id": uid("chunk", name),
                "doc_id": uid("doc", name),
                "doc_sha256": s,
                "seq": 0,
                "kind": "text",
                "section": None,
                "language": "en",
                "text": tx,
                "char_start": 0,
                "char_end": len(tx),
                "token_count": 120,
                "page": None,
                "kind_eligible": True,
                "quoted": False,
                "extract_eligible": True,
                "retrievable": True,
                "graphic_dropped": False,
                "code_share": 0.0,
                "production_extract_eligible": True,
            }
        )
        (root / "canon" / f"{s}.txt").write_text(tx, encoding="utf-8")
    for name, rows in (("docs", docs), ("chunks", chunks), ("pages", pages)):
        (root / "clone" / f"{name}.jsonl").write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
        )
    cand_path = tmp / "candidates.json"
    cand_path.write_text(json.dumps({"version": 1, "summary": {}, "docs": cands}), encoding="utf-8")
    return {"bundle": root, "candidates": cand_path, "vectors": vectors, "local": tmp / "local-only" / "L3b"}


def test_fixture_is_consistent(tmp_path: Path) -> None:
    fx = make_bundle(tmp_path)
    canon_dir = fx["bundle"] / "canon"
    for line in (fx["bundle"] / "clone" / "chunks.jsonl").read_text(encoding="utf-8").splitlines():
        c = json.loads(line)
        canon = (canon_dir / f"{c['doc_sha256']}.txt").read_text(encoding="utf-8")
        assert canon[c["char_start"] : c["char_end"]] == c["text"]
