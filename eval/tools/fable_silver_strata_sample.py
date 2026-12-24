"""E-final §G.6.1 — the CELL-STRATIFIED Fable-silver draw (D-IMPL-273 rulings 2/9, OI-298).

Draws, per target ``(source_type, language)`` cell, a seeded sample of marker-free ``text``/``table``
chunks from ``active``/``degraded`` documents, and exports (a) the chunk records the labelling lanes
read, (b) ``pipeline-claims.jsonl`` — every persisted claim on the drawn chunks, in the row shape
``fable_silver_leg2_pipeline.match_rows`` reads — and (c) a manifest that records the seed, the
per-cell supply, the pack-scoped DEDUPED claim count (one of the two power denominators) and the
marker assertion.

Pre-registered mechanics (``docs/plans/evolution-2/e-final-plan.md`` §G.6.1):

* the draw carries ``AND NOT ch.graphic_dropped`` in SQL **and** re-asserts zero marker rows on the
  drawn ids in a second read — a pack failing that assertion is not written;
* the cell list is the §G.4.1a ranking's output, passed in — nothing is hand-picked here;
* the stopping rule has two halves: ``n_claims`` (pack-scoped, deduped on
  ``(chunk_id, norm(entity_surface), norm(value_raw))``) is computable at draw time and is enforced
  here by drawing more chunks until it is reached or the cell's supply is exhausted; ``n_silver`` is
  known only after labelling and is topped up by re-running with a larger ``--chunks-per-cell`` —
  the seed makes the earlier draw a prefix of the later one, so labels already made stay valid;
* determinism: documents are sorted by sha256 and chunks by ``(seq, chunk_id)`` before any seeded
  shuffle, so DB row order never reaches the sample.

OI-201 posture: bounded ``READ ONLY`` transactions, ``SET LOCAL statement_timeout``, conservative
``work_mem``, every read keyed on ``doc_id``/``chunk_id`` indexes; no vector column is ever selected.

Usage::

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/fable_silver_strata_sample.py \
        --cells html/en html/ru techdoc/en standard/en standard/ru paper/en textbook/en paper/ru \
        --chunks-per-cell 32 --doc-cap 6 --seed 78 --out-dir eval/silver/strata-efinal

**The exclusion door** (``--exclude-packs DIR ...``, session 131 lane D1B — D1 PLAN-r3 step A1 (ii) / Fable r1 MINOR-2):
lane C1X's doors 1-2 (``fact_match_c1_export.collect_silver_exclusions``, reused, never copied) over every named
directory — door 1 every UUID-shaped token in every text file (chunk ids), door 2 the sha256 of every verbatim JSON
``text`` value — remove matching chunks from the SUPPLY before the seeded draw, and the drawn set is RE-CHECKED against
both doors after it (a leak refuses, exit 2, nothing written). A named directory that is missing or holds no scannable
file REFUSES (a typo would otherwise exclude nothing). Per cell the manifest records the excluded counts by door, the
supply after exclusion and ``drawable_at_doc_cap`` (the most this cell can yield at ``--doc-cap``). Point it at the
MAIN checkout's ``eval/silver``: some pass files there are gitignored, so a worktree's copy under-excludes. Doors 3-5
(near-duplicate, spent quote, spent span) are NOT applied — a re-chunked or edited copy of a labelled passage passes.
Without the flag the tool behaves exactly as before (the door is skipped entirely).

Exit codes: 0 ok · 2 assertion failure (marker rows in the pack; an exclusion leak; a bad exclusion directory) · 3 DB. A cell that exhausts its supply
below ``n_claims >= 150`` is written with ``n_claims_reaches_150: false`` — under-powered, filed as evidence (§G.6.1).
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import bindparam, create_engine, text

INCLUDED_CHUNK_KINDS = ("table", "text")
TRUST_LABEL = "Fable-silver (machine, real-corpus, cell-stratified — E-final §G.6.1)"
MIN_CELL_N = 150


def _norm(s: str | None) -> str:
    return re.sub(r"\s+", " ", s or "").strip().casefold()


def _rng(seed: int, *parts: str) -> random.Random:
    return random.Random("|".join([str(seed), *parts]))


def parse_cells(specs: list[str]) -> list[tuple[str, str]]:
    cells: list[tuple[str, str]] = []
    for spec in specs:
        st, _, lang = spec.partition("/")
        if not st or not lang:
            raise ValueError(f"cell must be source_type/language, got {spec!r}")
        cells.append((st, lang))
    return cells


def draw_cell(
    docs: list[dict[str, Any]],
    chunks_by_doc: dict[str, list[dict[str, Any]]],
    *,
    seed: int,
    cell: tuple[str, str],
    want: int,
    doc_cap: int,
) -> list[dict[str, Any]]:
    """Seeded round-robin draw of ``want`` chunks over the cell's documents (pure).

    Documents are visited in a seeded order; each visit takes the document's next eligible chunk
    (its own seeded order) until ``doc_cap`` per document or ``want`` overall. A cell whose supply is
    smaller than ``want`` returns everything it has. The draw for ``want=k`` is a PREFIX of the draw
    for ``want>k`` — that is what lets a labelled pack be topped up without relabelling.
    """
    ordered_docs = sorted(docs, key=lambda d: str(d["sha256"]))
    _rng(seed, *cell, "docs").shuffle(ordered_docs)
    queues: dict[str, list[dict[str, Any]]] = {}
    for d in ordered_docs:
        did = str(d["doc_id"])
        eligible = [
            c
            for c in chunks_by_doc.get(did, [])
            if str(c.get("kind")) in INCLUDED_CHUNK_KINDS and (c.get("text") or "").strip()
        ]
        eligible.sort(
            key=lambda c: (c.get("seq") if c.get("seq") is not None else 0, str(c["chunk_id"]))
        )
        _rng(seed, *cell, did).shuffle(eligible)
        queues[did] = eligible[:doc_cap]
    picked: list[dict[str, Any]] = []
    doc_by_id = {str(d["doc_id"]): d for d in ordered_docs}
    while len(picked) < want:
        progressed = False
        for d in ordered_docs:
            q = queues[str(d["doc_id"])]
            if q:
                picked.append({**q.pop(0), "_doc": doc_by_id[str(d["doc_id"])]})
                progressed = True
                if len(picked) >= want:
                    break
        if not progressed:
            break
    return picked


def chunk_record(chunk: dict[str, Any], cell: tuple[str, str]) -> dict[str, Any]:
    doc = chunk["_doc"]
    return {
        "chunk_id": str(chunk["chunk_id"]),
        "doc_id": str(doc["doc_id"]),
        "sha256": str(doc["sha256"]),
        "filename": doc.get("filename"),
        "source_type": cell[0],
        "language": cell[1],
        "section_path": chunk.get("section_path"),
        "chunk_kind": chunk.get("kind"),
        "text": chunk.get("text"),
    }


def cluster_summary(picked: list[dict[str, Any]]) -> dict[str, Any]:
    """The DOCUMENT-cluster geometry of one cell's draw (OI-346).

    The promotion power condition (``n_silver >= 150`` / ``n_claims >= 150``) counts LABELS, but
    labels drawn from the same document are not independent: the resampling unit for a bootstrap
    CI is the DOCUMENT. OI-346 measured per-reading SDs 2–4× the binomial SE the report-only ``se``
    column renders, precisely because of that. So every draw manifest states, per cell, the number
    of document clusters, the chunks-per-document histogram and whether cluster == chunk (the
    one-chunk-per-document case, where the cluster bootstrap degenerates to the naive one).

    Pure; the histogram keys are strings so the dict round-trips through JSON unchanged.
    """
    counts: Counter[str] = Counter(str(c["_doc"]["doc_id"]) for c in picked)
    histogram: Counter[int] = Counter(counts.values())
    return {
        "clusters_document_level": len(counts),
        "chunks_per_document_histogram": {str(k): histogram[k] for k in sorted(histogram)},
        "largest_document_cluster": max(counts.values(), default=0),
        "singleton_documents": histogram.get(1, 0),
        "cluster_equals_chunk": all(v == 1 for v in counts.values()),
    }


def deduped_claim_count(claims: list[dict[str, Any]]) -> int:
    seen = {
        (c["chunk_id"], _norm(c.get("entity_surface")), _norm(c.get("value_raw"))) for c in claims
    }
    return len(seen)


class ExclusionRefused(RuntimeError):
    """The exclusion door cannot be trusted (a missing / empty directory) or a drawn chunk leaked through it."""


def load_exclusions(dirs: list[Path]) -> tuple[set[str], set[str], dict[str, Any]]:
    """Doors 1-2 over every directory: (chunk-id tokens, verbatim-text sha256s, a counts-only record).

    Reuses lane C1X's ``collect_silver_exclusions`` (imported here, not at module scope: that module imports this one).
    """
    from fact_match_c1_export import collect_silver_exclusions

    ids: set[str] = set()
    shas: set[str] = set()
    dirs_record: list[dict[str, Any]] = []
    for d in dirs:
        if not Path(d).is_dir():
            raise ExclusionRefused(f"--exclude-packs {d}: not a directory")
        ex = collect_silver_exclusions(Path(d))
        if ex.files_scanned == 0:
            raise ExclusionRefused(f"--exclude-packs {d}: no scannable file under it")
        ids |= ex.ids
        shas |= ex.text_shas
        dirs_record.append(
            {
                "dir": str(d),
                "files_scanned": ex.files_scanned,
                "ids": len(ex.ids),
                "text_shas": len(ex.text_shas),
            }
        )
    record = {"dirs": dirs_record, "ids_total": len(ids), "text_shas_total": len(shas)}
    return ids, shas, record


def _text_sha(t: str | None) -> str:
    from fact_match_c1_export import text_sha

    return text_sha(t or "")


def exclude_supply(
    chunks_by_doc: dict[str, list[dict[str, Any]]], ids: set[str], shas: set[str]
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, int]]:
    """Doors 1-2 on ONE cell's supply, before the draw (pure). Door 1 is tested first, so a chunk matching both is
    counted once, under ``excluded_by_id``."""
    kept: dict[str, list[dict[str, Any]]] = {}
    stats = {"excluded_by_id": 0, "excluded_by_text": 0}
    for did, rows in chunks_by_doc.items():
        keep = []
        for c in rows:
            if str(c["chunk_id"]).lower() in ids:
                stats["excluded_by_id"] += 1
            elif _text_sha(c.get("text")) in shas:
                stats["excluded_by_text"] += 1
            else:
                keep.append(c)
        kept[did] = keep
    return kept, stats


def assert_not_excluded(picked: list[dict[str, Any]], ids: set[str], shas: set[str]) -> None:
    """The re-check AFTER the draw: any drawn chunk matching door 1 or door 2 refuses the pack."""
    leak_id = sum(1 for c in picked if str(c["chunk_id"]).lower() in ids)
    leak_text = sum(1 for c in picked if _text_sha(c.get("text")) in shas)
    if leak_id or leak_text:
        raise ExclusionRefused(
            f"{leak_id} excluded chunk id(s) and {leak_text} excluded text(s) in the draw"
        )


def drawable_at_cap(chunks_by_doc: dict[str, list[dict[str, Any]]], doc_cap: int) -> int:
    """The most ``draw_cell`` can yield from this supply at ``doc_cap`` (the same eligibility filter)."""
    total = 0
    for rows in chunks_by_doc.values():
        eligible = sum(
            1
            for c in rows
            if str(c.get("kind")) in INCLUDED_CHUNK_KINDS and (c.get("text") or "").strip()
        )
        total += min(doc_cap, eligible)
    return total


# ---------------------------------------------------------------------------
# database
# ---------------------------------------------------------------------------


def _engine(dsn: str):
    url = dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    return create_engine(url, pool_pre_ping=True, future=True)


def _read(engine, sql: str, params: dict[str, Any], expanding: tuple[str, ...] = ()):
    stmt = text(sql)
    for name in expanding:
        stmt = stmt.bindparams(bindparam(name, expanding=True))
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '60s'"))
        conn.execute(text("SET LOCAL work_mem = '32MB'"))
        rows = conn.execute(stmt, params).mappings().all()
        conn.rollback()
    return [dict(r) for r in rows]


def fetch_cell_docs(engine, cell: tuple[str, str]) -> list[dict[str, Any]]:
    return _read(
        engine,
        "SELECT DISTINCT d.doc_id, d.sha256, d.filename FROM km.documents d"
        " WHERE d.source_type::text = :st AND d.status IN ('active','degraded')"
        "   AND EXISTS (SELECT 1 FROM km.chunks c WHERE c.doc_id = d.doc_id AND c.language = :lang"
        "              AND NOT c.graphic_dropped AND c.extract_eligible AND c.kind IN ('text','table'))"
        " ORDER BY d.sha256",
        {"st": cell[0], "lang": cell[1]},
    )


def fetch_cell_chunks(engine, cell: tuple[str, str], doc_ids: list[str], batch: int = 25):
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for i in range(0, len(doc_ids), batch):
        window = doc_ids[i : i + batch]
        rows = _read(
            engine,
            "SELECT chunk_id, doc_id, seq, kind, language, section_path, text FROM km.chunks"
            " WHERE doc_id IN :doc_ids AND kind IN ('text','table') AND language = :lang"
            "   AND NOT graphic_dropped AND extract_eligible"
            " ORDER BY doc_id, seq",
            {"doc_ids": window, "lang": cell[1]},
            expanding=("doc_ids",),
        )
        for r in rows:
            out[str(r["doc_id"])].append(r)
    return out


def fetch_marker_flags(engine, chunk_ids: list[str]) -> int:
    rows = _read(
        engine,
        "SELECT count(*) AS n FROM km.chunks WHERE chunk_id IN :ids AND graphic_dropped",
        {"ids": chunk_ids},
        expanding=("ids",),
    )
    return int(rows[0]["n"]) if rows else 0


#: The pipeline-claims row shape every silver pack carries (``match_rows`` reads it). A module constant so a second
#: reader (``g7_pack_merge``'s one-transaction refetch) selects exactly these columns.
CLAIMS_SQL = (
    "SELECT claim_id, doc_id, chunk_id, entity_surface, attribute_surface, value_raw,"
    "       quote, modality, polarity, char_start, char_end, language"
    "  FROM km.claims WHERE chunk_id IN :ids ORDER BY chunk_id, claim_id"
)


def fetch_claims(engine, chunk_ids: list[str], batch: int = 100) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i in range(0, len(chunk_ids), batch):
        window = chunk_ids[i : i + batch]
        rows = _read(
            engine,
            CLAIMS_SQL,
            {"ids": window},
            expanding=("ids",),
        )
        for r in rows:
            r["doc_id"] = str(r["doc_id"])
            r["chunk_id"] = str(r["chunk_id"])
            out.append(r)
    return out


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--cells", nargs="+", required=True, help="source_type/language …")
    ap.add_argument("--chunks-per-cell", type=int, default=32)
    ap.add_argument("--doc-cap", type=int, default=6)
    ap.add_argument("--seed", type=int, default=78)
    ap.add_argument("--min-claims", type=int, default=MIN_CELL_N)
    ap.add_argument("--out-dir", type=Path, default=Path("eval/silver/strata-efinal"))
    ap.add_argument("--dsn", default=os.environ.get("KM_DATABASE_URL"))
    ap.add_argument(
        "--exclude-packs",
        nargs="+",
        type=Path,
        default=None,
        help="silver pack directories whose chunk ids / verbatim texts may not be drawn (C1X doors 1-2)",
    )
    args = ap.parse_args(argv)
    if not args.dsn:
        print("no DSN", file=sys.stderr)
        return 3
    cells = parse_cells(args.cells)
    excl_ids: set[str] = set()
    excl_shas: set[str] = set()
    excl_record: dict[str, Any] | None = None
    if args.exclude_packs:
        try:
            excl_ids, excl_shas, excl_record = load_exclusions(list(args.exclude_packs))
        except ExclusionRefused as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return 2
        print(
            f"exclusion door: {len(args.exclude_packs)} dir(s), {excl_record['ids_total']} id tokens, "
            f"{excl_record['text_shas_total']} text sha256s"
        )
    engine = _engine(args.dsn)

    records: list[dict[str, Any]] = []
    per_cell: list[dict[str, Any]] = []
    all_claims: list[dict[str, Any]] = []
    for cell in cells:
        docs = fetch_cell_docs(engine, cell)
        chunks_by_doc = fetch_cell_chunks(engine, cell, [str(d["doc_id"]) for d in docs])
        supply_before = sum(len(v) for v in chunks_by_doc.values())
        excl_stats: dict[str, int] = {}
        if excl_record is not None:
            chunks_by_doc, excl_stats = exclude_supply(chunks_by_doc, excl_ids, excl_shas)
        supply = sum(len(v) for v in chunks_by_doc.values())
        want = args.chunks_per_cell
        while True:
            picked = draw_cell(
                docs, chunks_by_doc, seed=args.seed, cell=cell, want=want, doc_cap=args.doc_cap
            )
            ids = [str(c["chunk_id"]) for c in picked]
            claims = fetch_claims(engine, ids)
            n_claims = deduped_claim_count(claims)
            if n_claims >= args.min_claims or len(picked) >= supply or len(picked) < want:
                break
            want += 8  # stopping-rule half (a): keep drawing until n_claims is reachable
        if excl_record is not None:
            try:
                assert_not_excluded(picked, excl_ids, excl_shas)
            except ExclusionRefused as exc:
                print(f"REFUSED: {cell[0]}/{cell[1]}: {exc}", file=sys.stderr)
                return 2
        markers = fetch_marker_flags(engine, ids) if ids else 0
        if markers:
            print(f"ASSERTION FAILED: {markers} graphic_dropped row(s) in {cell}", file=sys.stderr)
            return 2
        for c in picked:
            records.append(chunk_record(c, cell))
        all_claims.extend(claims)
        per_cell.append(
            {
                "source_type": cell[0],
                "language": cell[1],
                "documents_in_cell": len(docs),
                "chunk_supply_marker_free": supply,
                "chunks_drawn": len(picked),
                "documents_drawn": len({str(c["_doc"]["doc_id"]) for c in picked}),
                "table_chunks_drawn": sum(1 for c in picked if c.get("kind") == "table"),
                "claim_rows_raw": len(claims),
                "n_claims_deduped": n_claims,
                "n_claims_reaches_150": n_claims >= args.min_claims,
                "marker_rows_in_draw": markers,
                "chunks_requested": args.chunks_per_cell,
                "chunks_wanted_after_stopping_rule": want,
                "supply_exhausted": len(picked) < want,
                **cluster_summary(picked),
                **(
                    {
                        "chunk_supply_before_exclusion": supply_before,
                        **excl_stats,
                        "drawable_at_doc_cap": drawable_at_cap(chunks_by_doc, args.doc_cap),
                    }
                    if excl_record is not None
                    else {}
                ),
            }
        )
        print(
            f"{cell[0]}/{cell[1]}: docs {len(docs)} supply {supply} drawn {len(picked)} n_claims {n_claims} markers {markers}"
            + (
                f" excluded_by_id {excl_stats['excluded_by_id']}"
                f" excluded_by_text {excl_stats['excluded_by_text']}"
                f" drawable_at_doc_cap {drawable_at_cap(chunks_by_doc, args.doc_cap)}"
                if excl_record is not None
                else ""
            )
        )

    out = args.out_dir
    out.mkdir(parents=True, exist_ok=True)
    (out / "sample-chunks.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8"
    )
    (out / "pipeline-claims.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in all_claims),
        encoding="utf-8",
    )
    manifest = {
        "tool": "eval/tools/fable_silver_strata_sample.py",
        "trust_label": TRUST_LABEL,
        "date": date.today().isoformat(),
        "seed": args.seed,
        "chunks_per_cell_requested": args.chunks_per_cell,
        "doc_cap": args.doc_cap,
        "chunk_kinds_included": list(INCLUDED_CHUNK_KINDS),
        "marker_predicate": "NOT chunks.graphic_dropped AND extract_eligible (SQL) + re-asserted on the drawn ids",
        "stopping_rule": "n_claims (deduped, pack-scoped) >= 150 enforced at draw; n_silver >= 150 checked after labelling, topped up by re-running with a larger --chunks-per-cell (prefix property)",
        "cluster_note": "OI-346: the power condition counts LABELS, the resampling unit is the DOCUMENT — `clusters_document_level` + `chunks_per_document_histogram` per cell are what a cluster bootstrap needs",
        "cells": per_cell,
        "total_chunks": len(records),
        "total_claim_rows": len(all_claims),
    }
    if excl_record is not None:
        manifest["exclude_packs"] = excl_record
    (out / "sample-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"wrote {len(records)} chunks, {len(all_claims)} claim rows -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
