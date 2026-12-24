"""L2-T0 — deterministic stratified sampler + chunk exporter for E5 leg 2.

Draws the **real-corpus** (non-T4) document sample that the Fable labeling lanes
read, and exports the exact chunk records they see. Spec: `D-IMPL-226` leg 2 and
`docs/plans/evolution-2/e5-legs23-plan.md` task **L2-T0**, under the plan's
BINDING review deltas:

* **F1** — the strata table is recomputed AFTER joining the manifest's `bucket`
  column, so the 23 synthetic **T4** documents are excluded and the population is
  the **131 real documents**. The census total is asserted (`--expect-total`,
  default 131) and the tool fails loudly on any mismatch: a silently shifted
  population would silently reshape the silver. `techdoc`/`ru` (0 members) and
  `spreadsheet` (0 members) are named coverage gaps in the sample manifest; their
  allocation slots moved to `html`/`ru` (+1) and `techdoc`/`en` (+1).
* **F8** — only `text` and `table` chunks are exported. The 734 `visual` chunks
  are EXCLUDED so the OI-252 image-invisibility gap cannot entangle the leg-2
  extraction comparison; the exclusion is recorded in the manifest.

Determinism: every draw is `random.Random(f"{seed}|…")`-seeded over an
sha256/seq-sorted list, so the same seed reproduces the same documents and the
same chunks regardless of DB row order. The seed is pinned in the manifest.

DB posture (OI-201): two bounded `READ ONLY` transactions with
`SET LOCAL statement_timeout='10s'` and a conservative `work_mem`; the chunk read
is index-backed by `doc_id` and batched. **No embedding column is ever selected,
grouped or ordered by.**

Usage::

    python eval/tools/fable_silver_sample.py                    # seed 60, live `km`
    python eval/tools/fable_silver_sample.py --seed 60 \\
        --out-dir eval/silver/fable-real --dsn "$KM_DATABASE_URL"

Outputs (default `eval/silver/fable-real/`):

* ``sample-chunks.jsonl`` — one record per exported chunk
* ``sample-manifest.json`` — seed, date, strata table, allocation, per-doc chunk
  counts, coverage gaps, trust label

Exit codes: 0 ok, 2 census/assertion failure, 3 DB failure.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]

#: D-IMPL-226 verbatim (plan review delta F12).
TRUST_LABEL = "Fable-silver (machine, real-corpus)"

DEFAULT_MANIFEST = Path("eval/real/corpus/manifest.json")
DEFAULT_OUT_DIR = Path("eval/silver/fable-real")
DEFAULT_SEED = 60
DEFAULT_EXPECTED_TOTAL = 131
DEFAULT_CHUNK_CAP = 10

#: Manifest bucket whose documents are synthetic and therefore out of population.
EXCLUDED_BUCKET = "T4"

#: F8 — the chunk kinds leg 2 reads. `visual` is deliberately absent.
INCLUDED_CHUNK_KINDS = ("table", "text")

#: F1 allocation (21 documents). Strata smaller than their allocation take all
#: members; strata with no members contribute nothing.
ALLOCATION: dict[tuple[str, str], int] = {
    ("standard", "en"): 2,
    ("standard", "ru"): 2,
    ("techdoc", "en"): 3,
    ("textbook", "en"): 1,
    ("paper", "en"): 1,
    ("other", "en"): 1,
    ("html", "en"): 4,
    ("html", "ru"): 5,
    ("html", "mixed"): 1,
    ("html", "foreign"): 1,
}

#: Named, report-visible coverage gaps (F1) — strata with zero real members.
COVERAGE_GAPS = (
    "techdoc/ru — 0 real documents in corpus A (the 2 techdoc-ru manifest rows are "
    "not ingested); its allocation slot moved to techdoc/en.",
    "spreadsheet/* — 0 real documents in corpus A; its allocation slot moved to html/ru.",
)


class CensusMismatch(RuntimeError):
    """The post-T4-join document census did not match the pinned population."""


# ---------------------------------------------------------------------------
# manifest / census
# ---------------------------------------------------------------------------


def load_excluded_shas(manifest_path: Path, bucket: str = EXCLUDED_BUCKET) -> set[str]:
    """sha256 set of the manifest rows in ``bucket`` (the T4 synthetic corpus)."""
    data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    return {
        str(row["sha256"])
        for row in data.get("files", [])
        if row.get("bucket") == bucket and row.get("sha256")
    }


def real_documents(docs: list[dict[str, Any]], excluded_shas: set[str]) -> list[dict[str, Any]]:
    """The population: every document whose sha256 is not in ``excluded_shas``."""
    return [d for d in docs if str(d.get("sha256")) not in excluded_shas]


def census(docs: list[dict[str, Any]], excluded_shas: set[str]) -> dict[tuple[str, str], int]:
    """`source_type × language` counts over the real (non-excluded) population."""
    return dict(
        Counter(
            (str(d.get("source_type")), str(d.get("language")))
            for d in real_documents(docs, excluded_shas)
        )
    )


def assert_census_total(
    strata: dict[tuple[str, str], int], expected: int = DEFAULT_EXPECTED_TOTAL
) -> None:
    """Fail loudly when the population is not the pinned size (F1)."""
    total = sum(strata.values())
    if total != expected:
        raise CensusMismatch(
            f"real-document census is {total}, expected {expected}. "
            "The population moved: re-verify the T4 manifest join and the corpus "
            "before sampling (a shifted population silently reshapes the silver)."
        )


def format_strata_table(strata: dict[tuple[str, str], int]) -> str:
    lines = ["source_type      language   documents", "-" * 40]
    for (st, lang), n in sorted(strata.items()):
        lines.append(f"{st:<16} {lang:<10} {n:>9}")
    lines.append("-" * 40)
    lines.append(f"{'TOTAL':<16} {'':<10} {sum(strata.values()):>9}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# selection
# ---------------------------------------------------------------------------


def _rng(seed: int, *parts: str) -> random.Random:
    return random.Random("|".join([str(seed), *parts]))


def select_documents(
    docs: list[dict[str, Any]],
    allocation: dict[tuple[str, str], int],
    seed: int,
) -> list[dict[str, Any]]:
    """Seeded per-stratum draw; strata smaller than their allocation take all.

    Deterministic regardless of input row order: members are sorted by sha256
    before the seeded shuffle. The returned list is sorted
    `(source_type, language, sha256)` for stable downstream output.
    """
    by_stratum: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for doc in docs:
        key = (str(doc.get("source_type")), str(doc.get("language")))
        by_stratum.setdefault(key, []).append(doc)

    picked: list[dict[str, Any]] = []
    for key in sorted(allocation):
        members = sorted(by_stratum.get(key, []), key=lambda d: str(d["sha256"]))
        want = allocation[key]
        if len(members) <= want:
            picked.extend(members)
            continue
        rng = _rng(seed, *key)
        picked.extend(rng.sample(members, want))
    picked.sort(key=lambda d: (str(d["source_type"]), str(d["language"]), str(d["sha256"])))
    return picked


def select_chunks(
    chunks: list[dict[str, Any]],
    seed: int,
    cap: int = DEFAULT_CHUNK_CAP,
) -> list[dict[str, Any]]:
    """≤``cap`` seeded-random `text`/`table` chunks for ONE document (F8).

    Blank-text chunks are dropped (a lane cannot label an empty chunk, and a
    silent empty record is indistinguishable from a crash). Output is ordered by
    ``seq`` so shard files read in document order.
    """
    eligible = [
        c
        for c in chunks
        if str(c.get("kind")) in INCLUDED_CHUNK_KINDS and (c.get("text") or "").strip()
    ]
    eligible.sort(
        key=lambda c: (c.get("seq") if c.get("seq") is not None else 0, str(c["chunk_id"]))
    )
    if len(eligible) > cap:
        doc_id = str(eligible[0].get("doc_id", ""))
        rng = _rng(seed, doc_id)
        eligible = rng.sample(eligible, cap)
        eligible.sort(
            key=lambda c: (c.get("seq") if c.get("seq") is not None else 0, str(c["chunk_id"]))
        )
    return eligible


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------


def chunk_record(doc: dict[str, Any], chunk: dict[str, Any]) -> dict[str, Any]:
    return {
        "chunk_id": str(chunk["chunk_id"]),
        "doc_id": str(chunk.get("doc_id", doc.get("doc_id"))),
        "sha256": str(doc.get("sha256")),
        "filename": doc.get("filename"),
        "source_type": doc.get("source_type"),
        "language": chunk.get("language") or doc.get("language"),
        "section_path": chunk.get("section_path"),
        "chunk_kind": chunk.get("kind"),
        "text": chunk.get("text"),
    }


def write_chunk_jsonl(
    path: Path,
    selected: list[dict[str, Any]],
    chunks_by_doc: dict[str, list[dict[str, Any]]],
) -> int:
    """Write one JSONL record per exported chunk; returns the record count."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for doc in selected:
            for chunk in chunks_by_doc.get(str(doc["doc_id"]), []):
                fh.write(json.dumps(chunk_record(doc, chunk), ensure_ascii=False) + "\n")
                written += 1
    tmp.replace(path)
    return written


def build_sample_manifest(
    seed: int,
    strata: dict[tuple[str, str], int],
    selected: list[dict[str, Any]],
    chunks_by_doc: dict[str, list[dict[str, Any]]],
    *,
    chunk_cap: int = DEFAULT_CHUNK_CAP,
    expected_total: int = DEFAULT_EXPECTED_TOTAL,
) -> dict[str, Any]:
    per_doc = [
        {
            "doc_id": str(d["doc_id"]),
            "sha256": str(d.get("sha256")),
            "filename": d.get("filename"),
            "source_type": d.get("source_type"),
            "language": d.get("language"),
            "chunks": len(chunks_by_doc.get(str(d["doc_id"]), [])),
        }
        for d in selected
    ]
    # The manifest fixture asserts the minimal shape; keep the keys stable.
    for row in per_doc:
        for key in ("filename", "source_type", "language"):
            if row[key] is None:
                row.pop(key)
    return {
        "tool": "eval/tools/fable_silver_sample.py",
        "trust_label": TRUST_LABEL,
        "date": date.today().isoformat(),
        "seed": seed,
        "expected_population": expected_total,
        "population": sum(strata.values()),
        "chunk_cap_per_doc": chunk_cap,
        "chunk_kinds_included": list(INCLUDED_CHUNK_KINDS),
        "chunk_kinds_excluded": ["visual"],
        "chunk_kind_exclusion_note": (
            "F8 — `visual` chunks are excluded from leg 2 so the OI-252 "
            "image-invisibility gap does not entangle the extraction comparison."
        ),
        "strata": [
            {"source_type": st, "language": lang, "documents": n}
            for (st, lang), n in sorted(strata.items())
        ],
        "allocation": [
            {"source_type": st, "language": lang, "documents": n}
            for (st, lang), n in sorted(ALLOCATION.items())
        ],
        "coverage_gaps": list(COVERAGE_GAPS),
        "documents_selected": len(selected),
        "per_doc_chunk_counts": per_doc,
        "total_chunks": sum(len(v) for v in chunks_by_doc.values()),
    }


# ---------------------------------------------------------------------------
# database (OI-201 posture)
# ---------------------------------------------------------------------------


def _engine(dsn: str):
    import sqlalchemy as sa

    url = dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    return sa.create_engine(url)


def _bounded(engine, sql: str, params: dict[str, Any], expanding: tuple[str, ...] = ()):
    import sqlalchemy as sa

    stmt = sa.text(sql)
    for key in expanding:
        stmt = stmt.bindparams(sa.bindparam(key, expanding=True))
    with engine.connect() as conn, conn.begin():
        conn.execute(sa.text("SET TRANSACTION READ ONLY"))
        conn.execute(sa.text("SET LOCAL statement_timeout = '10s'"))
        conn.execute(sa.text("SET LOCAL work_mem = '32MB'"))
        return [dict(row) for row in conn.execute(stmt, params).mappings()]


def fetch_documents(engine) -> list[dict[str, Any]]:
    """Every document's identity columns. No vector column is touched."""
    return _bounded(
        engine,
        "SELECT doc_id, sha256, filename, ext, source_type, language, status"
        "  FROM km.documents ORDER BY sha256",
        {},
    )


def fetch_chunks(engine, doc_ids: list[str], batch: int = 20) -> dict[str, list[dict[str, Any]]]:
    """Index-backed by ``doc_id``, batched, kind-filtered in SQL (F8).

    Never selects ``embedding``/``embedding_v``.
    """
    out: dict[str, list[dict[str, Any]]] = {str(d): [] for d in doc_ids}
    for i in range(0, len(doc_ids), batch):
        window = doc_ids[i : i + batch]
        rows = _bounded(
            engine,
            "SELECT chunk_id, doc_id, seq, kind, language, section_path, text"
            "  FROM km.chunks"
            " WHERE doc_id IN :doc_ids AND kind IN :kinds"
            " ORDER BY doc_id, seq",
            {"doc_ids": window, "kinds": list(INCLUDED_CHUNK_KINDS)},
            expanding=("doc_ids", "kinds"),
        )
        for row in rows:
            out.setdefault(str(row["doc_id"]), []).append(row)
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--manifest", type=Path, default=REPO_ROOT / DEFAULT_MANIFEST)
    ap.add_argument("--out-dir", type=Path, default=REPO_ROOT / DEFAULT_OUT_DIR)
    ap.add_argument("--chunk-cap", type=int, default=DEFAULT_CHUNK_CAP)
    ap.add_argument("--expect-total", type=int, default=DEFAULT_EXPECTED_TOTAL)
    ap.add_argument("--dsn", default=os.environ.get("KM_DATABASE_URL", ""))
    ap.add_argument(
        "--census-only", action="store_true", help="print the strata table, write nothing"
    )
    args = ap.parse_args(argv)

    if not args.dsn:
        print("no DSN: pass --dsn or set KM_DATABASE_URL", file=sys.stderr)
        return 3

    excluded = load_excluded_shas(args.manifest)
    print(f"manifest: {args.manifest} — {len(excluded)} {EXCLUDED_BUCKET} rows excluded")

    try:
        engine = _engine(args.dsn)
        docs = fetch_documents(engine)
    except Exception as exc:  # pragma: no cover - live-DB failure path
        print(f"DB read failed: {exc}", file=sys.stderr)
        return 3

    strata = census(docs, excluded)
    print(f"\nREAL strata (post-{EXCLUDED_BUCKET} join):\n{format_strata_table(strata)}\n")
    try:
        assert_census_total(strata, args.expect_total)
    except CensusMismatch as exc:
        print(f"CENSUS FAILURE: {exc}", file=sys.stderr)
        return 2

    if args.census_only:
        return 0

    selected = select_documents(real_documents(docs, excluded), ALLOCATION, args.seed)
    print(f"selected {len(selected)} documents (seed {args.seed}):")
    for doc in selected:
        print(f"  {doc['source_type']:<10} {doc['language']:<8} {doc['filename']}")

    try:
        raw = fetch_chunks(engine, [str(d["doc_id"]) for d in selected])
    except Exception as exc:  # pragma: no cover - live-DB failure path
        print(f"DB read failed: {exc}", file=sys.stderr)
        return 3

    chunks_by_doc = {
        doc_id: select_chunks(rows, args.seed, args.chunk_cap) for doc_id, rows in raw.items()
    }

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl = out_dir / "sample-chunks.jsonl"
    n = write_chunk_jsonl(jsonl, selected, chunks_by_doc)
    manifest = build_sample_manifest(
        args.seed,
        strata,
        selected,
        chunks_by_doc,
        chunk_cap=args.chunk_cap,
        expected_total=args.expect_total,
    )
    (out_dir / "sample-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"\nwrote {n} chunk records -> {jsonl}")
    print(f"wrote sample manifest -> {out_dir / 'sample-manifest.json'}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
