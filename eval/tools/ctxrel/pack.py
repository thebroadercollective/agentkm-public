"""Input records: the retriever's kept lists and the OI-341 silver pack.

A KEPT LIST is one query's reranked, kept chunks in retriever rank order — the retriever's real OUTPUT, captured by
the calibration's pre-step (a retrieval run on the current store; not built here: it needs the model plane). It
carries corpus text, so a kept-list file lives under ``local-only/``. Row shape (JSONL)::

    {"qid": "...", "query": "...", "language": "en", "pair": "en-ru",
     "chunks": [{"chunk_id": "...", "doc": "...", "rank": 1, "text": "..."}, ...]}

``chunks`` may be empty (the retriever kept nothing: counted, and flagged as "no relevant chunk").

THE ``doc`` CONTRACT. A kept chunk's ``doc`` is the document's CORPUS-MANIFEST PATH — the same string space as the
``doc`` of the silver pack's judgments (``eval/real/gold/retrieval/queries.jsonl``) — never a document id or a
storage sha. The donor rule of the planted arm compares the two by :func:`doc_key` (the file stem), so a capture
that writes another key would make the anchor-document exclusion silently never match, and donors would then come
from the question's own documents. ``ctxrel.cli plan`` audits it: it counts the anchored queries with NO kept chunk
in an anchor document and refuses above a bar (``anchor_audit`` in ``plan.json``).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any

from km.common.jsonl import read_jsonl

REPO_ROOT = Path(__file__).resolve().parents[3]
SILVER_PACK = REPO_ROOT / "eval" / "real" / "gold" / "retrieval" / "queries.jsonl"
SILVER_MANIFEST = REPO_ROOT / "eval" / "real" / "gold" / "retrieval" / "manifest.json"


@dataclass(frozen=True)
class KeptChunk:
    chunk_id: str
    doc: str
    rank: int
    text: str


@dataclass(frozen=True)
class KeptList:
    qid: str
    query: str
    language: str
    pair: str
    chunks: tuple[KeptChunk, ...]

    def with_chunks(self, chunks: Sequence[KeptChunk]) -> KeptList:
        return replace(self, chunks=tuple(chunks))

    def ranked(self) -> tuple[KeptChunk, ...]:
        """The chunks in retriever rank order (the record's own order is never trusted)."""
        return tuple(sorted(self.chunks, key=lambda c: c.rank))


def doc_key(doc: str) -> str:
    """A document's name without directory or extension, lower-cased: a text file and its scan-converted twin share
    it (``…/documents/x.txt`` and ``…/scan-converted/x.pdf``), so a format twin is never "another document"."""
    return PurePosixPath(doc).stem.lower()


def kept_from_row(row: Mapping[str, Any]) -> KeptList:
    chunks = tuple(
        KeptChunk(str(c["chunk_id"]), str(c["doc"]), int(c["rank"]), str(c["text"]))
        for c in row["chunks"]
    )
    ranks = [c.rank for c in chunks]
    if len(set(ranks)) != len(ranks) or any(r < 1 for r in ranks):
        raise ValueError(f"{row['qid']}: every chunk needs its own rank >= 1, got {ranks}")
    ids = [c.chunk_id for c in chunks]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{row['qid']}: a chunk_id occurs twice in one kept list")
    return KeptList(
        qid=str(row["qid"]),
        query=str(row["query"]),
        language=str(row["language"]),
        pair=str(row.get("pair") or f"{row['language']}-{row['language']}"),
        chunks=chunks,
    )


def kept_to_row(lst: KeptList) -> dict[str, Any]:
    return {
        "qid": lst.qid,
        "query": lst.query,
        "language": lst.language,
        "pair": lst.pair,
        "chunks": [
            {"chunk_id": c.chunk_id, "doc": c.doc, "rank": c.rank, "text": c.text}
            for c in lst.chunks
        ],
    }


def load_kept(path: Path) -> list[KeptList]:
    out = [kept_from_row(row) for row in _rows(path)]
    qids = [x.qid for x in out]
    if len(set(qids)) != len(qids):
        raise ValueError(f"{path}: a qid occurs twice")
    return out


def dump_kept(path: Path, lists: Iterable[KeptList]) -> None:
    """Write kept lists (corpus text). Refuses a path that is not under a ``local-only`` directory."""
    require_local_only(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for lst in lists:
            fh.write(json.dumps(kept_to_row(lst), ensure_ascii=False, sort_keys=True) + "\n")


def require_local_only(path: Path) -> None:
    if "local-only" not in Path(path).parts:
        raise ValueError(f"text-bearing output must sit under a local-only/ directory: {path}")


def _rows(path: Path) -> list[Any]:
    """Every row of a JSONL file, split on "\\n" only (``km.common.jsonl``, OI-740): a passage may carry U+2028,
    U+2029 or U+0085, which ``str.splitlines()`` would cut a row at."""
    return read_jsonl(path)


# ------------------------------------------------------------------------------------------------ the silver pack


@dataclass(frozen=True)
class SilverJudgment:
    doc: str
    grade: int
    quote: str
    chunk_id: str | None
    char_start: int | None


@dataclass(frozen=True)
class SilverQuery:
    qid: str
    query: str
    language: str
    pair: str
    source_type: str
    judgments: tuple[SilverJudgment, ...]

    @property
    def anchor_docs(self) -> frozenset[str]:
        """The documents this query's silver judgments sit in ("the query's documents")."""
        return frozenset(j.doc for j in self.judgments)


def silver_from_row(row: Mapping[str, Any]) -> SilverQuery:
    return SilverQuery(
        qid=str(row["id"]),
        query=str(row["query"]),
        language=str(row["language"]),
        pair=str(row["pair"]),
        source_type=str((row.get("cell") or {}).get("source_type") or ""),
        judgments=tuple(
            SilverJudgment(
                doc=str(j["doc"]),
                grade=int(j["grade"]),
                quote=str(j.get("quote") or ""),
                chunk_id=(str(j["chunk_id"]) if j.get("chunk_id") else None),
                char_start=(int(j["char_start"]) if j.get("char_start") is not None else None),
            )
            for j in row["judgments"]
        ),
    )


def load_silver(path: Path = SILVER_PACK) -> list[SilverQuery]:
    return [silver_from_row(row) for row in _rows(path)]


def anchors(silver: Sequence[SilverQuery]) -> dict[str, frozenset[str]]:
    return {q.qid: q.anchor_docs for q in silver}
