"""OI-744 step B — the STUB WORLD for the zero-cost dry run (no DB, no model). It exercises the driver's loop, the SEAMS (patched on
the real km.retrieval.ask bindings), the REAL km.retrieval.tier3.run_tier3 planner / map parser / digest builder, the recording,
the grading fork, the pilot separation rule and the r07 gate — through every arm and seam.

Per question (deterministic from the qid): 60 rerank-pool chunks over 30 documents, scores descending, tau 0.5 (48 eligible);
tier 1 = the top 12 eligible chunks (12 distinct documents); the remainder = the eligible chunks of the other documents. Each chunk's
raw text carries a token ``SRC-<8 hex>``. The stub map LLM writes one note per passage citing it; the stub composer cites every
tier-1 block and every digest, one sentence each, carrying the cited chunk's token. :func:`stub_grade` labels ``supported`` iff a
cited text carries the statement's token — so the ON-MISMATCH view (another question's passage) reads unsupported for real.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from km.common.jsonl import jsonl_lines
from km.retrieval import ask as ask_mod
from km.retrieval import keyword_llm as kl
from km.retrieval.composer import CiteBlock
from km.retrieval.types import PointPathResult, RerankedCandidate

NS = uuid.UUID("6b0a8f50-3c1e-4d2b-9a77-1f0e2d3c4b5a")
N_POOL, N_DOCS, N_ELIGIBLE, N_TIER1 = 60, 30, 48, 12
TOKEN = re.compile(r"SRC-[0-9a-f]{8}")


def _u(*parts: object) -> uuid.UUID:
    return uuid.uuid5(NS, "|".join(map(str, parts)))


def tok(chunk: uuid.UUID | str) -> str:
    return "SRC-" + hashlib.sha256(str(chunk).encode()).hexdigest()[:8]


def stub_draw(qid: str) -> Any:
    return kl.KeywordDraw(keywords=["stub"], wall_ms=0.0)


@dataclass
class World:
    qids: list[str]
    seed: str = "g3sb-stub"
    chunks: dict[uuid.UUID, dict[str, Any]] = field(default_factory=dict)
    results: dict[str, PointPathResult] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for q in self.qids:
            pool, docs = [], {}
            for i in range(N_POOL):
                c = _u(self.seed, q, "chunk", i)
                d = _u(self.seed, q, "doc", i % N_DOCS)
                score = 0.99 - i * (0.49 / N_ELIGIBLE) if i < N_ELIGIBLE else 0.45 - i * 0.001
                pool.append(RerankedCandidate(chunk_id=c, rerank_score=round(score, 6)))
                docs[c] = (d, f"Doc {i % N_DOCS}")
                self.chunks[c] = {
                    "doc": d,
                    "title": f"Stub document {i % N_DOCS}",
                    "text": f"Passage {tok(c)} reports that stub item {i} of question set has value {i * 7} units in the record.",
                }
            self.results[q] = PointPathResult(
                query=f"stub question {q}",
                normalized_query=f"stub question {q}",
                query_language="en",
                arms={},
                fused=[],
                reranked=pool,
                selected=pool[:N_TIER1],
                timings_ms={},
                tau=0.5,
                pool_docs=docs,
            )

    def build_blocks(self, conn: Any, chunk_ids: Any) -> list[CiteBlock]:
        out = []
        for i, c in enumerate(chunk_ids, start=1):
            m = self.chunks[c]
            out.append(
                CiteBlock(
                    cite_id=i,
                    chunk_id=c,
                    doc_id=m["doc"],
                    text=m["text"],
                    doc_title=m["title"],
                    source_type="pdf",
                    language="en",
                    page=None,
                    char_start=0,
                    char_end=len(m["text"]),
                    visual=False,
                )
            )
        return out

    def ask(self, cfg: Any, llm: Any, qid: str) -> Any:
        """The run_ask shape at the bindings the seams patch: keyword draw -> tier 1 build_blocks -> run_tier3 -> compose."""
        result = self.results[qid]
        kl.start_keyword_llm(llm, cfg.toml, result.normalized_query, "en", None).collect()
        blocks = ask_mod.build_blocks(None, [s.chunk_id for s in result.selected])
        tier3 = ask_mod.run_tier3(
            llm=llm,
            cfg=cfg,
            result=result,
            tier1_blocks=blocks,
            read_blocks=lambda ids: ask_mod.build_blocks(None, list(ids)),
            resolve_prompt=lambda: SimpleNamespace(
                text="stub map prompt", as_stamp=lambda: {"id": "stub"}
            ),
        )
        allb = [*blocks, *(tier3.blocks if tier3 is not None else ())]
        lines = [f"Item {tok(b.chunk_id)} is reported by the source [{b.cite_id}]." for b in allb]
        post = {"tier3": tier3.record} if tier3 is not None else {}
        return SimpleNamespace(
            trace_id=_u(self.seed, qid, "trace"),
            answer_id=_u(self.seed, qid, "answer"),
            markdown="\n".join(lines),
            status="confirmed",
            citations=allb,
            composer_version="stub",
            post_check=post,
            warnings=[],
        )


class StubLLM:
    """The map call: one note per passage, citing it (counts every call — the stub ledger)."""

    def __init__(self) -> None:
        self.calls = 0

    def generate(self, messages: Any, **kw: Any) -> str:
        self.calls += 1
        n = messages[-1]["content"].count("<chunk ")
        return "\n".join(f"- The source notes a stub value [{i}]" for i in range(1, n + 1))


def stub_grade(shard: Path, out: Path) -> int:
    """Label every unit of a staged shard as a token-matching grader would (zero model cost)."""
    rows = [json.loads(x) for x in jsonl_lines(shard.read_text(encoding="utf-8")) if x.strip()]
    with out.open("w", encoding="utf-8") as f:
        for r in rows:
            toks = set(TOKEN.findall(r["statement"]))
            ok = bool(toks) and any(t in c["text"] for c in r["cited"] for t in toks)
            f.write(
                json.dumps(
                    {"grading_id": r["grading_id"], "label": "supported" if ok else "unsupported"}
                )
                + "\n"
            )
    return len(rows)


def stub_l1_root(root: Path, qids: list[str], seed: str = "g3sb-stub") -> None:
    """A stub L1 run root (pool-l1.jsonl + l1-labels.jsonl): every second remainder passage of the world labelled relevant."""
    w = World(qids, seed)
    lo = root / "local-only"
    lo.mkdir(parents=True, exist_ok=True)
    pool, labels = [], []
    for q in qids:
        pool.append({"qid": q, "query": f"stub question {q}", "language": "en", "candidates": []})
        res = w.results[q]
        docs = res.pool_docs or {}
        rep = {docs[s.chunk_id][0] for s in res.selected}
        rem = [
            r.chunk_id
            for r in res.reranked
            if r.rerank_score >= 0.5 and docs[r.chunk_id][0] not in rep
        ]
        for j, c in enumerate(rem):
            labels.append(
                {
                    "qid": q,
                    "chunk_id": str(c),
                    "doc_id": str(w.chunks[c]["doc"]),
                    "p1": True,
                    "grade": 2 if j % 2 == 0 else 0,
                    "relevant": j % 2 == 0,
                }
            )
    (lo / "pool-l1.jsonl").write_text("".join(json.dumps(p) + "\n" for p in pool))
    lab = "".join(json.dumps(x) + "\n" for x in labels)
    (lo / "l1-labels.jsonl").write_text(lab)
    # the root's fold record, as l1_kit / l1t_kit write it (the several-root pack cross-checks labels sha + stratum against it)
    rec = root / "records"
    rec.mkdir(parents=True, exist_ok=True)
    fold = {
        "labelled_p1_stratum": len({x["qid"] for x in labels if x["relevant"] and x["p1"]}),
        "labels_sha256": hashlib.sha256(lab.encode()).hexdigest(),
    }
    (rec / "L1-fold.txt").write_text("L1-FOLD " + json.dumps(fold, sort_keys=True) + "\n")


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - CLI for the dry-run runline
    import argparse

    p = argparse.ArgumentParser(prog="tier3read.stub")
    sub = p.add_subparsers(dest="cmd", required=True)
    a1 = sub.add_parser("l1-root")
    a1.add_argument("--root", required=True)
    a1.add_argument("--n", type=int, default=12)
    a1.add_argument(
        "--start", type=int, default=0
    )  # a second stub root takes disjoint qids (the several-root L4 pack)
    g = sub.add_parser("grade")
    g.add_argument("--grade-dir", required=True)
    a = p.parse_args(argv)
    if a.cmd == "l1-root":
        stub_l1_root(Path(a.root), [f"stubq{i:02d}" for i in range(a.start, a.start + a.n)])
        print(f"STUB-L1-ROOT questions={a.n}")
        return 0
    n = 0
    for sh in sorted(Path(a.grade_dir).glob("shard-*.jsonl")):
        n += stub_grade(sh, sh.with_name(sh.name.replace("shard-", "grades-")))
    print(f"STUB-GRADED units={n}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
