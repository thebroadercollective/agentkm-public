"""Read-only export of the STORED production bge-m3 chunk embeddings (+ composer doc titles) from ``km_ui``
(R-139-4 via the lane-L3b brief; plan §5 W-C; DESIGN §4.5: the embeddings used for contexts live in the
bundle).

What it exports, into ``<staging>/clone/embeddings/`` (a later ``bundle.build_bundle`` rebuild picks it up):

* ``chunk_embeddings.npz`` — ``ids`` (chunk UUID strings) + ``mat`` (float32, n x 1024):
``km.chunks.embedding``
  for every RETRIEVABLE chunk of the generate eval corpus (``build_generate.universe_chunks``: the pack-topic
  corpus candidates, production's ``_ELIGIBLE`` = ``c.retrievable AND d.status IN ('active','degraded')``).
  Selected BY CHUNK ID in batches; the vector column is read row by row as text, never aggregated.
  A chunk with a NULL embedding is simply absent (production's dense arm skips it too).
* ``doc_titles.json`` — doc_id -> ``COALESCE(NULLIF(d.meta->>'title', ''), d.filename)``, the composer's
  ``build_blocks`` doc_title expression byte for byte.
* ``embeddings_meta.json`` — counts, dims, the file shas, the predicate (no text).

Database discipline is ``export_clone``'s: the DSN is built for ``km_ui`` (``km`` refused before connecting),
every transaction is ``READ ONLY`` with the statement timeout, and ``current_database()`` is asserted.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import sqlalchemy as sa
from sqlalchemy.engine import Connection

from packbuilder import export_clone as ec

DIMS = 1024
_BATCH = 500
_EMB_SQL = (
    "SELECT chunk_id::text AS chunk_id, embedding::text AS v FROM km.chunks"
    " WHERE chunk_id = ANY(CAST(:ids AS uuid[])) AND embedding IS NOT NULL"
)
#: composer.py _BLOCKS_SQL's doc_title expression, verbatim (drift-tested).
TITLE_EXPR = "COALESCE(d.title, d.filename)"
_TITLE_SQL = (
    f"SELECT d.doc_id::text AS doc_id, {TITLE_EXPR} AS doc_title FROM km.documents d"
    " WHERE d.doc_id = ANY(CAST(:ids AS uuid[]))"
)
DEFAULT_OUT = Path("/home/user/source/agentkm/modeleval/packs/local-only/source-staging/clone/embeddings")


def parse_vector(text: str) -> np.ndarray:
    """pgvector's text form ``[x,y,...]`` -> float32 array."""
    s = text.strip()
    if not (s.startswith("[") and s.endswith("]")):
        raise ValueError("not a pgvector text literal")
    return np.asarray([float(x) for x in s[1:-1].split(",")], dtype=np.float32)


def read_embeddings(conn: Connection, chunk_ids: Sequence[str]) -> dict[str, np.ndarray]:
    out: dict[str, np.ndarray] = {}
    ids = sorted(set(chunk_ids))
    for i in range(0, len(ids), _BATCH):
        for r in conn.execute(sa.text(_EMB_SQL), {"ids": ids[i : i + _BATCH]}).mappings():
            v = parse_vector(r["v"])
            if v.shape != (DIMS,):
                raise ValueError(f"chunk {r['chunk_id']}: embedding dims {v.shape} != ({DIMS},)")
            out[str(r["chunk_id"])] = v
    return out


def read_titles(conn: Connection, doc_ids: Iterable[str]) -> dict[str, str]:
    ids = sorted(set(doc_ids))
    out: dict[str, str] = {}
    for i in range(0, len(ids), _BATCH):
        for r in conn.execute(sa.text(_TITLE_SQL), {"ids": ids[i : i + _BATCH]}).mappings():
            out[str(r["doc_id"])] = str(r["doc_title"] or "")
    return out


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def write_export(
    out: Path, vecs: dict[str, np.ndarray], titles: dict[str, str], *, requested: int, docs: int, db: str
) -> dict[str, Any]:
    if "local-only" not in Path(out).resolve().parts:
        raise ValueError(f"{out}: refusing to write outside a local-only/ directory")
    out.mkdir(parents=True, exist_ok=True)
    ids = sorted(vecs)
    mat = np.stack([vecs[i] for i in ids]) if ids else np.zeros((0, DIMS), dtype=np.float32)
    np.savez_compressed(out / "chunk_embeddings.npz", ids=np.asarray(ids), mat=mat.astype(np.float32))
    (out / "doc_titles.json").write_text(
        json.dumps(titles, ensure_ascii=False, sort_keys=True) + "\n", "utf-8"
    )
    meta = {
        "database": db,
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "predicate": "generate eval corpus (build_generate.universe_chunks): pack-topic corpus candidates, "
        "c.retrievable AND d.status IN ('active','degraded'); embedding IS NOT NULL",
        "chunks_requested": requested,
        "chunks_with_embedding": len(ids),
        "chunks_without_embedding": requested - len(ids),
        "dims": DIMS,
        "docs": docs,
        "titles": len(titles),
        "files": {n: _sha(out / n) for n in ("chunk_embeddings.npz", "doc_titles.json")},
    }
    (out / "embeddings_meta.json").write_text(json.dumps(meta, indent=1, sort_keys=True) + "\n", "utf-8")
    return meta


def export(
    *, database: str, bundle: Path, candidates: Path, out: Path, engine: sa.Engine | None = None
) -> dict[str, Any]:
    from packbuilder.build_generate import load_corpus, universe_chunks

    eng = engine or ec.ro_engine(ec.dsn_for(database))  # refuses ``km`` before anything is read
    corpus = load_corpus(bundle, candidates, load_pages=False)
    chunks = universe_chunks(corpus)
    ids = [c["chunk_id"] for c in chunks]
    doc_ids = sorted({d["doc_id"] for d in corpus.docs.values()})
    with ec.ro_connection(eng) as (conn, db):
        vecs = read_embeddings(conn, ids)
        titles = read_titles(conn, doc_ids)
    return write_export(out, vecs, titles, requested=len(ids), docs=len(doc_ids), db=db)


def main(argv: list[str] | None = None) -> int:
    from packbuilder.build_generate import DEFAULT_BUNDLE, DEFAULT_CANDIDATES

    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--database", default=ec.DEFAULT_CLONE_DB)
    ap.add_argument("--bundle", type=Path, default=DEFAULT_BUNDLE)
    ap.add_argument("--candidates", type=Path, default=DEFAULT_CANDIDATES)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    a = ap.parse_args(argv)
    meta = export(database=a.database, bundle=a.bundle, candidates=a.candidates, out=a.out)
    json.dump(meta, sys.stdout, indent=1, sort_keys=True)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
