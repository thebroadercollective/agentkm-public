"""Draw the TARGET set of the H-VERSION D2 comparison: chunks where the bare-negation class occurred (OI-303).

    python eval/tools/hversion_d2/draw_target.py --run-root <abs dir> [--max-chunks 200] [--seed 303]

READ ONLY (MIG.12: one ``BEGIN READ ONLY`` transaction, ``statement_timeout`` 120 s, a LIMIT; MIG.06). The database
is ``KM_DATABASE_URL`` (the runline exports it: the store the P-ING sitting reads). The candidate rows are the live
``negates`` claims with a short ``value_raw``; the class itself is decided in Python by the SAME function OI-303 counts
with (``km.claims.polarity_norm.normalize`` -> ``empty_result``), plus the token-only form the D2 sentence names. The
chunks are de-duplicated, sorted by id and sampled with a fixed seed (byte-deterministic for one store).

Output: ``<run-root>/local-only/target.jsonl`` (``{"id", "text", "language", "source_type"}``; corpus text, so
local-only, LANE.09) and ``<run-root>/target-counts.json`` (COUNTS ONLY: candidate rows, class rows, chunks, drawn).
It writes nothing else and never prints text.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from km.claims import polarity_norm

#: The tokens the D2 sentence names (the scorer's own set).
D2_TOKENS = frozenset({"no", "not", "не", "нет"})
CANDIDATES_SQL = """
SELECT c.claim_id, c.chunk_id::text AS chunk_id, c.value_type, c.polarity, c.value_raw, c.language,
       ch.language AS chunk_language, c.source_type::text AS source_type
FROM km.claims c
JOIN km.chunks ch ON ch.chunk_id = c.chunk_id
WHERE c.polarity = 'negates' AND char_length(c.value_raw) <= 12 AND c.superseded_by IS NULL
ORDER BY c.claim_id
LIMIT %(limit)s
"""
#: Review m7: text is fetched for the DRAWN chunks only (<= --max-chunks), never for every candidate row.
TEXT_SQL = (
    "SELECT chunk_id::text AS chunk_id, text FROM km.chunks WHERE chunk_id = ANY(%(ids)s::uuid[])"
)


class LimitBound(Exception):
    """The candidate query returned exactly --limit rows: the draw would be of a truncated population."""


def is_class(row: Mapping[str, Any]) -> bool:
    d = polarity_norm.normalize(
        row["value_type"], row["polarity"], row["value_raw"], language=row.get("language")
    )
    token_only = " ".join(str(row["value_raw"]).split()).casefold() in D2_TOKENS
    return d.reason == "empty_result" or token_only


def draw(
    rows: Iterable[Mapping[str, Any]], *, max_chunks: int, seed: int, limit: int | None = None
) -> tuple[list[dict], dict[str, int]]:
    """The drawn chunks' ids, languages and source types (NO text) and the counts. Raises :class:`LimitBound` when
    the candidate rows reached ``limit`` (review m7: a LIMIT-truncated population is refused, never drawn from)."""
    cand = cls = 0
    chunks: dict[str, dict] = {}
    for r in rows:
        cand += 1
        if not is_class(r):
            continue
        cls += 1
        lang = (
            r["chunk_language"]
            if r["chunk_language"] in ("en", "ru", "zh", "fa", "mixed")
            else "mixed"
        )
        chunks.setdefault(
            str(r["chunk_id"]),
            {"id": str(r["chunk_id"]), "language": lang, "source_type": r["source_type"]},
        )
    if limit is not None and cand >= limit:
        raise LimitBound(f"candidate_rows={cand} reached --limit {limit}: raise --limit and re-run")
    ids = sorted(chunks)
    drawn = sorted(random.Random(seed).sample(ids, min(max_chunks, len(ids))))
    counts = {
        "candidate_rows": cand,
        "class_rows": cls,
        "class_chunks": len(ids),
        "drawn": len(drawn),
    }
    return [chunks[i] for i in drawn], counts


def _connect(dsn: str):  # noqa: ANN202
    import psycopg
    from psycopg.rows import dict_row

    return psycopg.connect(dsn, row_factory=dict_row)


def fetch(dsn: str, limit: int) -> list[dict[str, Any]]:
    with _connect(dsn) as conn:
        conn.execute("BEGIN READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '120s'")
        rows = conn.execute(CANDIDATES_SQL, {"limit": limit}).fetchall()
        conn.execute("ROLLBACK")
    return [dict(r) for r in rows]


def fetch_texts(dsn: str, ids: list[str]) -> dict[str, str]:
    if not ids:
        return {}
    with _connect(dsn) as conn:
        conn.execute("BEGIN READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '120s'")
        rows = conn.execute(TEXT_SQL, {"ids": ids}).fetchall()
        conn.execute("ROLLBACK")
    return {str(r["chunk_id"]): str(r["text"]) for r in rows}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Draw the D2 comparison's TARGET chunks (read only).")
    ap.add_argument("--run-root", type=Path, required=True)
    ap.add_argument("--max-chunks", type=int, default=200)
    ap.add_argument("--seed", type=int, default=303)
    ap.add_argument("--limit", type=int, default=200_000)
    a = ap.parse_args(argv)
    if not a.run_root.is_absolute():
        print("REFUSE: --run-root must be absolute", file=sys.stderr)
        return 2
    dsn = os.environ.get("KM_DATABASE_URL")
    if not dsn:
        print("REFUSE: KM_DATABASE_URL is not set (the runline exports it)", file=sys.stderr)
        return 2
    try:
        target, counts = draw(
            fetch(dsn, a.limit), max_chunks=a.max_chunks, seed=a.seed, limit=a.limit
        )
    except LimitBound as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 3
    texts = fetch_texts(dsn, [t["id"] for t in target])
    missing = [t["id"] for t in target if t["id"] not in texts]
    if missing:
        print(
            f"REFUSE: {len(missing)} drawn chunk(s) have no text row (the store moved?)",
            file=sys.stderr,
        )
        return 3
    target = [{**t, "text": texts[t["id"]]} for t in target]
    (a.run_root / "local-only").mkdir(parents=True, exist_ok=True)
    with (a.run_root / "local-only" / "target.jsonl").open("w", encoding="utf-8") as fh:
        for t in target:
            fh.write(json.dumps(t, ensure_ascii=False, sort_keys=True) + "\n")
    (a.run_root / "target-counts.json").write_text(
        json.dumps(counts, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(" ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
