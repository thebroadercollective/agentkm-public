"""Codesplit Row 3/4 (session 130, lane CSBUILD): SYNTHETIC fixtures for the zero-call dry runs and the unit tests.

No corpus text, no database, no model: a fixture is a pack (score_row3's schema: id, pair, class, work, q_prose, kw0_movable,
judgments with doc / doc_id / span / grade / need_group / need_kind) and, per ROLE, an rp_capture-shaped JSONL whose reranked
head-12 hits the gold for exactly the qids the caller names. Every id is a deterministic uuid5, so two builds are byte-identical.

    build(root, hits={"AA": {...}, "AA_CAP": {...}, ...}, n=(p1, p2, p3), movable_share=0.4) -> {"pack": path, role: path}

Chunk geometry per question (one document per question, ``docs/q<i>.md``):
  gold unit    [100, 200)  grade 3, need_group g1, need_kind code (movable P1 questions) or prose
  chunk G      [100, 200)  overlaps the gold (fraction 1.0)
  chunk T      [190, 600)  overlaps the gold by 10 of 100 chars (fraction 0.10: hits under any-overlap, misses under
               the strict >= 0.5 secondary scorer) — used when ``thin`` names the qid for that role
  chunk O      [1000, 1100) never overlaps
A HIT puts G (or T) at rerank score 0.9 and O at 0.8; a MISS puts O at 0.9 and G at 0.1 (below tau 0.50: not in head-12).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

NS = uuid.UUID("6f1c3a52-9a7e-4d3b-8e0e-2c5b1d7a9f30")
PAIRS = {0: "en-en", 1: "zh-zh", 2: "zh-en"}
CLASSES = ("P1", "P2", "P3")
GOLD = (100, 200)
THIN = (190, 600)
OTHER = (1000, 1100)


def _u(*parts: object) -> str:
    return str(uuid.uuid5(NS, "|".join(str(p) for p in parts)))


def qids(n: tuple[int, int, int]) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    for k, cnt in enumerate(n):
        out += [(f"q{k}{i:04d}", k) for i in range(cnt)]
    return out


def pack_rows(n: tuple[int, int, int], movable_share: float = 0.4) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    p1 = [q for q, k in qids(n) if k == 0]
    n_mov = int(round(movable_share * len(p1)))
    movable = set(p1[:n_mov])
    for i, (q, k) in enumerate(qids(n)):
        doc = f"docs/{q}.md"
        mov = q in movable
        rows.append(
            {
                "id": q,
                "pair": PAIRS[k],
                "class": CLASSES[k],
                "work": f"w{i // 8}",
                "q_prose": i % 4 == 0,
                "kw0_movable": mov,
                "judgments": [
                    {
                        "doc": doc,
                        "doc_id": _u("doc", q),
                        "char_start": GOLD[0],
                        "char_end": GOLD[1],
                        "grade": 3,
                        "need_group": "g1",
                        "need_kind": "code" if mov else "prose",
                    }
                ],
            }
        )
    return rows


def chunk_ids(q: str) -> dict[str, str]:
    return {"G": _u("chunk", q, "G"), "T": _u("chunk", q, "T"), "O": _u("chunk", q, "O")}


def capture_rows(
    qs: Iterable[str],
    hit: set[str],
    *,
    arm: str = "CS",
    thin: set[str] | None = None,
    tau: float = 0.5,
) -> list[dict[str, Any]]:
    thin = thin or set()
    rows = []
    for q in qs:
        ids = chunk_ids(q)
        doc = f"docs/{q}.md"
        did = _u("doc", q)
        chunks = {
            ids[name]: {
                "doc": doc,
                "doc_id": did,
                "char_start": span[0],
                "char_end": span[1],
                "language": "en",
                "kind": "text",
            }
            for name, span in (("G", GOLD), ("T", THIN), ("O", OTHER))
        }
        g = ids["T"] if q in thin else ids["G"]
        if q in hit:
            reranked = [[g, 0.9], [ids["O"], 0.8]]
        else:
            reranked = [[ids["O"], 0.9], [g, 0.1]]
        rows.append(
            {
                "qid": q,
                "pair": None,
                "chunks": chunks,
                "arms": {
                    arm: {
                        "wire": [c for c, _ in reranked],
                        "reranked": reranked,
                        "tau": tau,
                        "identity": {"model_root": "fixture"},
                    }
                },
            }
        )
    return rows


def write_jsonl(path: Path, rows: Iterable[Mapping[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8")
    return path


def build(
    root: Path,
    hits: Mapping[str, set[str]],
    *,
    n: tuple[int, int, int] = (40, 20, 10),
    movable_share: float = 0.4,
    thin: Mapping[str, set[str]] | None = None,
    arm: str = "CS",
) -> dict[str, Path]:
    """Write pack.jsonl + one capture per role under ``root``; returns {"pack": ..., role: ...}."""
    pack = pack_rows(n, movable_share)
    out = {"pack": write_jsonl(root / "pack.jsonl", pack)}
    qs = [r["id"] for r in pack]
    for role, h in hits.items():
        out[role] = write_jsonl(
            root / f"capture-{role}.jsonl",
            capture_rows(qs, set(h), arm=arm, thin=set((thin or {}).get(role, set()))),
        )
    return out


def complete_labels(
    rows: list[dict[str, Any]], *, skip: set[str] | None = None
) -> list[dict[str, Any]]:
    """Add the POOL labels a complete option-B labelling would: an exact-span grade-0 judgment for chunks T and O of every
    question (G's span is the authored gold unit itself), except the qids in ``skip`` (an incomplete-gold fixture)."""
    out = []
    for r in rows:
        r = json.loads(json.dumps(r))
        r.setdefault(
            "needs",
            [{"need_group": "g1", "need_kind": r["judgments"][0]["need_kind"], "need": "fixture"}],
        )
        if r["id"] not in (skip or set()):
            j0 = r["judgments"][0]
            for span in (THIN, OTHER):
                r["judgments"].append(
                    {"doc": j0["doc"], "doc_id": j0["doc_id"], "char_start": span[0], "char_end": span[1],
                     "grade": 0, "need_group": "g1", "need_kind": j0["need_kind"], "source": "pool"}
                )  # fmt: skip
        out.append(r)
    return out


def all_qids(n: tuple[int, int, int] = (40, 20, 10)) -> list[str]:
    return [q for q, _k in qids(n)]


def movable_qids(n: tuple[int, int, int] = (40, 20, 10), movable_share: float = 0.4) -> list[str]:
    return [r["id"] for r in pack_rows(n, movable_share) if r["kw0_movable"]]
