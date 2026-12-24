#!/usr/bin/env python
"""G.7 pack merge + ONE claim refetch — the re-anchored G.6a half and the top-up half as ONE scorable pack.

Session 131 lane D1B; D1 PLAN-r7 §3 step A1 (iii) (Fable r1 NIT-2 of the plan) and PREREG-g7-w9 §3.7 (the only
scoring path). Built against PLAN-r3 (commit e35de3b59); its A1 (iii) text is unchanged in r7, whose A3 and PREREG §3.7 / §5 add the extra shortfall half.

WHAT IT DOES
  1. ANCHORED HALF (the ``silver_reanchor.py anchor`` output dir, ``--labels-file silver-final.jsonl``): a chunk enters
     the merged pack iff its anchor class is ``canon_identical`` or ``text_found`` AND its boundaries are ``same`` (one
     new chunk with the IDENTICAL span, so the labelled text is exactly the new chunk's text). Its row is rewritten to
     the NEW chunk id and document (``chunk_id_efinal`` keeps the old id). Its labels enter iff their fact class is
     ``chunk_anchored`` (their ``chunk_id`` already carries the new id — asserted). Everything else is EXCLUDED and
     counted by class: ``re_cut`` spans (the new chunk is not the labelled text, so its claims would be read against
     labels for a different passage), un-anchored chunks, and ``quote_anchored`` / ``quote_ambiguous`` / ``unanchored``
     / ``no_quote`` labels — the runbook's own rule: the HEADLINE score is on ``chunk_anchored`` facts and
     ``quote_anchored`` facts are never pooled into it (docs/runbooks/wave-9-opening-act.md, W9-8). ``cell_drift``
     chunks are KEPT under the pack's recorded cell (silver_reanchor's convention) and counted.
  2. TOP-UP HALVES (``--topup``, REPEATABLE: the A2 round is ``topup-1``, a registered shortfall draw ``topup-2`` …,
     PLAN-r7 A3 / PREREG-g7-w9 §5 and §3.7; each a ``fable_silver_strata_sample.py`` pack labelled to
     ``silver-final.jsonl``): taken as they stand. Every half is PAIRWISE disjoint from every other.
  3. CLAIMS — WHICH CLAIMS THE MERGE USES (NIT-2): NEITHER half's own ``pipeline-claims.jsonl``. The re-anchor's
     pipeline-claims (drawn by ``silver_reanchor`` through the sampler's ``fetch_claims`` at anchor time) and the top-up's
     draw-time claims are both DISCARDED (counted). The claims of BOTH halves come from ONE refetch in ONE database
     transaction, ``REPEATABLE READ, READ ONLY`` (one snapshot for every statement — READ COMMITTED would give each
     statement its own), selecting ``fable_silver_strata_sample.CLAIMS_SQL`` (the same row shape), keyed by the merged
     pack's NEW chunk ids. Run it after the LAST re-extract; the snapshot id is recorded in the manifest.
     What carries "one store state" is the isolation level itself. ``pg_current_snapshot()`` is read at the first and
     the last statement and a difference refuses, but under a WORKING repeatable read the two are equal by definition:
     the check detects a LOST isolation level (an AUTOCOMMIT engine, a SET TRANSACTION that did not bind), never store
     movement — and a matching pair says nothing about what happened BETWEEN two separate runs of this tool.
  4. CHECKS (any failure refuses, exit 2, nothing written): ``current_database()`` equals ``--db``; chunk ids unique
     within each half and DISJOINT across halves; verbatim chunk TEXTS disjoint across halves (the sampler's door should
     already guarantee it); silver ids unique across the merge; every kept label's chunk is in the merged pack; every
     merged chunk exists in ``km.chunks`` with the record's document sha256 (and, for the anchored half, the anchor's
     offsets); and every chunk's text EQUALS its canonical slice ``canon[char_start:char_end]`` read through
     ``km.common.spanmap.read_canon_text`` (verbatim bytes — never ``Path.read_text``, F-s128-3) at the store's offsets.

OUTPUT (``--out``, must not exist): ``sample-chunks.jsonl`` (``half`` = anchored | topup-N), ``silver-final.jsonl``,
``pipeline-claims.jsonl`` — a pack ``silver_strata_score.score_pack`` and ``g7_reading.py --pack`` read — plus
``merge-manifest.json`` (input file sha256s, db, snapshot, counts) and ``merge-report.json`` (COUNTS ONLY, per cell and
half). The pack is TEXT-BEARING: write it under a ``local-only/`` run root; commit only the report.

Usage::

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/g7_pack_merge.py \\
        --anchored <run>/local-only/g6a-reanchored --topup eval/silver/strata-w9-g7topup \\
        [--topup <the shortfall pack>] \\
        --db km --out <run>/local-only/g7-merged

Exit codes: 0 ok · 2 refusal · 3 DB / socket / IO failure.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fable_silver_strata_sample as sample  # noqa: E402

from km.common.spanmap import read_canon_text  # noqa: E402

TOOL = "eval/tools/g7_pack_merge.py"
CHUNKS = "sample-chunks.jsonl"
SILVER = "silver-final.jsonl"
CLAIMS = "pipeline-claims.jsonl"
DERIVED_DEFAULT = Path("/srv/km/derived")
ANCHORED_CHUNK_CLASSES = frozenset({"canon_identical", "text_found"})
STATEMENT_TIMEOUT = "30s"


class Refusal(Exception):
    """A named refusal (exit 2); nothing is written."""


# ------------------------------------------------------------------------------------------- io
def read_jsonl(path: Path) -> list[dict[str, Any]]:
    with Path(path).open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def write_jsonl(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in rows),
        encoding="utf-8",
    )


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _file_sha(p: Path) -> str | None:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None


# ------------------------------------------------------------------------------------------- the store
@dataclass
class Snapshot:
    """Everything the merge reads from the database, taken in ONE transaction."""

    database: str
    snapshot_start: str
    snapshot_end: str
    #: chunk_id -> {doc_id, sha256, char_start, char_end}
    chunks: dict[str, dict[str, Any]]
    claims: list[dict[str, Any]] = field(default_factory=list)


class Store(Protocol):
    def snapshot(self, chunk_ids: list[str]) -> Snapshot: ...


Q_CHUNKS = (
    "SELECT c.chunk_id::text AS chunk_id, c.doc_id::text AS doc_id, c.char_start, c.char_end, d.sha256"
    "  FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id"
    " WHERE c.chunk_id IN :ids"
)


class SqlStore:
    """ONE ``REPEATABLE READ, READ ONLY`` transaction for every read (index-backed: chunks_pkey, documents_pkey,
    claims_chunk_idx; bounded batches; statement_timeout 30 s; no vector column selected)."""

    def __init__(self, engine: Any) -> None:
        self._engine = engine

    def snapshot(self, chunk_ids: list[str]) -> Snapshot:
        from sqlalchemy import bindparam, text

        q_chunks = text(Q_CHUNKS).bindparams(bindparam("ids", expanding=True))
        q_claims = text(sample.CLAIMS_SQL).bindparams(bindparam("ids", expanding=True))
        with self._engine.connect() as conn:
            conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            conn.execute(text(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"))
            conn.execute(text("SET LOCAL work_mem = '32MB'"))
            db = str(conn.execute(text("SELECT current_database()")).scalar_one())
            snap_start = str(conn.execute(text("SELECT pg_current_snapshot()::text")).scalar_one())
            chunks: dict[str, dict[str, Any]] = {}
            for i in range(0, len(chunk_ids), 200):
                for r in conn.execute(q_chunks, {"ids": chunk_ids[i : i + 200]}).mappings():
                    chunks[str(r["chunk_id"])] = dict(r)
            claims: list[dict[str, Any]] = []
            for i in range(0, len(chunk_ids), 100):
                for r in conn.execute(q_claims, {"ids": chunk_ids[i : i + 100]}).mappings():
                    row = dict(r)
                    row["doc_id"] = str(row["doc_id"])
                    row["chunk_id"] = str(row["chunk_id"])
                    claims.append(row)
            snap_end = str(conn.execute(text("SELECT pg_current_snapshot()::text")).scalar_one())
            conn.rollback()
        return Snapshot(db, snap_start, snap_end, chunks, claims)


# ------------------------------------------------------------------------------------------- the halves
def select_anchored(
    chunks: list[dict[str, Any]], labels: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Counter[str]]:
    """The anchored half's chunks (re-keyed to the new ids) and labels, and the exclusion counts (pure)."""
    counts: Counter[str] = Counter()
    kept: list[dict[str, Any]] = []
    new_of: dict[str, str] = {}
    for c in chunks:
        a = c.get("anchor")
        if not isinstance(a, dict):
            raise Refusal(
                f"anchored chunk {c.get('chunk_id')}: no anchor block — not a silver_reanchor output"
            )
        cls = a.get("anchor_class")
        if cls not in ANCHORED_CHUNK_CLASSES:
            counts[f"chunk_excluded:{cls}"] += 1
            continue
        if a.get("boundaries") != "same" or len(a.get("chunk_ids_new") or []) != 1:
            counts[f"chunk_excluded:boundaries={a.get('boundaries')}"] += 1
            continue
        new_id = str(a["chunk_ids_new"][0])
        if a.get("cell_drift"):
            counts["chunk_kept:cell_drift"] += 1
        row = {k: v for k, v in c.items() if k != "anchor"}
        row.update(
            chunk_id=new_id,
            chunk_id_efinal=c["chunk_id"],
            doc_id=a["doc_id"],
            anchor_char_start=a["char_start"],
            anchor_char_end=a["char_end"],
            anchor_cell_drift=bool(a.get("cell_drift")),
            half="anchored",
        )
        kept.append(row)
        new_of[str(c["chunk_id"])] = new_id
        counts["chunk_kept"] += 1
    facts: list[dict[str, Any]] = []
    for lab in labels:
        a = lab.get("anchor") or {}
        fc = a.get("fact_class")
        old = str(lab.get("chunk_id_efinal") or "")
        if fc != "chunk_anchored" or old not in new_of:
            counts[f"label_excluded:{fc if fc != 'chunk_anchored' else 'chunk_not_kept'}"] += 1
            continue
        if str(lab.get("chunk_id")) != new_of[old]:
            raise Refusal(f"label {lab.get('id')}: chunk_id is not its anchored chunk's new id")
        facts.append(dict(lab, half="anchored"))
        counts["label_kept"] += 1
    return kept, facts, counts


def select_topup(
    chunks: list[dict[str, Any]], labels: list[dict[str, Any]], half: str = "topup-1"
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Counter[str]]:
    ids = {str(c["chunk_id"]) for c in chunks}
    stray = [lab.get("id") for lab in labels if str(lab.get("chunk_id")) not in ids]
    if stray:
        raise Refusal(
            f"{half}: {len(stray)} label(s) reference a chunk the top-up pack does not hold"
        )
    counts: Counter[str] = Counter({"chunk_kept": len(chunks), "label_kept": len(labels)})
    return (
        [dict(c, half=half) for c in chunks],
        [dict(lab, half=half) for lab in labels],
        counts,
    )


def check_disjoint(halves: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]]) -> None:
    seen_chunk: dict[str, str] = {}
    seen_text: dict[str, str] = {}
    seen_label: dict[str, str] = {}
    for half, (chunks, labels) in halves.items():
        for c in chunks:
            cid = str(c["chunk_id"])
            if cid in seen_chunk:
                raise Refusal(f"chunk id {cid} appears in {seen_chunk[cid]} and {half}")
            seen_chunk[cid] = half
            ts = sha256_text(c.get("text") or "")
            if ts in seen_text and seen_text[ts] != half:
                raise Refusal(f"a verbatim chunk text appears in both {seen_text[ts]} and {half}")
            seen_text.setdefault(ts, half)
        for lab in labels:
            lid = str(lab.get("id"))
            if lid in seen_label:
                raise Refusal(f"silver id {lid} appears in {seen_label[lid]} and {half}")
            seen_label[lid] = half


def check_store(
    chunks: list[dict[str, Any]], snap: Snapshot, *, db: str, derived: Path
) -> Counter[str]:
    """current_database, presence, document identity, anchor offsets and the canon-slice equality of every chunk."""
    if snap.database != db:
        raise Refusal(f"current_database() is {snap.database!r}, not the named --db {db!r}")
    if snap.snapshot_start != snap.snapshot_end:
        raise Refusal("the transaction's snapshot moved between the first and last read")
    counts: Counter[str] = Counter()
    canon: dict[str, str] = {}
    for c in chunks:
        cid = str(c["chunk_id"])
        live = snap.chunks.get(cid)
        if live is None:
            raise Refusal(f"chunk {cid} ({c['half']}) is not in km.chunks")
        if str(live["sha256"]) != str(c["sha256"]):
            raise Refusal(f"chunk {cid} ({c['half']}): its document sha256 differs from the pack's")
        if str(live["doc_id"]) != str(c["doc_id"]):
            raise Refusal(f"chunk {cid} ({c['half']}): its doc_id differs from the pack's")
        cs, ce = int(live["char_start"]), int(live["char_end"])
        if c["half"] == "anchored" and (cs, ce) != (
            int(c["anchor_char_start"]),
            int(c["anchor_char_end"]),
        ):
            raise Refusal(f"chunk {cid}: the store's offsets are not the anchor's")
        sha = str(c["sha256"])
        if sha not in canon:
            try:
                canon[sha] = read_canon_text(derived, sha)
            except FileNotFoundError as exc:
                raise Refusal(f"chunk {cid}: no canonical text for its document") from exc
        if canon[sha][cs:ce] != (c.get("text") or ""):
            raise Refusal(f"chunk {cid} ({c['half']}): its text is not canon[{cs}:{ce}]")
        counts[f"canon_slice_equal:{c['half']}"] += 1
    return counts


def topup_half(i: int) -> str:
    """The name of the i-th (1-based) top-up half: ``topup-1`` is the A2 round, ``topup-2`` … any registered
    shortfall draw (PREREG-g7-w9 §5 / §3.7)."""
    return f"topup-{i}"


def merge(
    anchored: Path,
    topups: Sequence[Path],
    store: Store,
    *,
    db: str,
    derived: Path,
    out: Path,
) -> dict[str, Any]:
    if out.exists():
        raise Refusal(f"{out} exists — a merged pack is never overwritten")
    topups = [Path(t) for t in topups]
    if not topups:
        raise Refusal("at least one --topup pack is required")
    resolved = [t.resolve() for t in topups]
    if len(set(resolved)) != len(resolved) or anchored.resolve() in resolved:
        raise Refusal("the same pack directory is named twice")
    srcs: dict[str, Path] = {"anchored": anchored}
    srcs.update({topup_half(i): t for i, t in enumerate(topups, start=1)})
    for d in srcs.values():
        for f in (CHUNKS, SILVER):
            if not (d / f).is_file():
                raise Refusal(f"{d / f} is absent")
    a_chunks, a_labels, a_counts = select_anchored(
        read_jsonl(anchored / CHUNKS), read_jsonl(anchored / SILVER)
    )
    halves: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {
        "anchored": (a_chunks, a_labels)
    }
    half_counts: dict[str, Counter[str]] = {"anchored": a_counts}
    for i, t in enumerate(topups, start=1):
        h = topup_half(i)
        t_chunks, t_labels, t_counts = select_topup(
            read_jsonl(t / CHUNKS), read_jsonl(t / SILVER), h
        )
        halves[h] = (t_chunks, t_labels)
        half_counts[h] = t_counts
    check_disjoint(halves)  # PAIRWISE across every half: chunk id, verbatim text, silver id
    chunks = [c for cs, _ in halves.values() for c in cs]
    labels = [lab for _, ls in halves.values() for lab in ls]
    ids = [str(c["chunk_id"]) for c in chunks]
    snap = store.snapshot(ids)
    store_counts = check_store(chunks, snap, db=db, derived=derived)
    claims = snap.claims
    known = set(ids)
    if any(str(c["chunk_id"]) not in known for c in claims):
        raise Refusal("the refetch returned a claim on a chunk outside the merged pack")

    discarded = {
        h: len(read_jsonl(d / CLAIMS)) if (d / CLAIMS).is_file() else 0 for h, d in srcs.items()
    }
    per_cell: dict[str, Counter[str]] = defaultdict(Counter)
    cell_of = {str(c["chunk_id"]): f"{c['source_type']}/{c['language']}" for c in chunks}
    half_of = {str(c["chunk_id"]): c["half"] for c in chunks}
    for c in chunks:
        per_cell[cell_of[str(c["chunk_id"])]][f"chunks:{c['half']}"] += 1
        if c.get("anchor_cell_drift"):
            # kept under its RECORDED cell; the store now labels it otherwise (A3's per-cell power check reads this)
            per_cell[cell_of[str(c["chunk_id"])]]["chunks:anchored:cell_drift"] += 1
    for lab in labels:
        if lab.get("kind") == "fact":
            per_cell[cell_of[str(lab["chunk_id"])]][f"facts:{lab['half']}"] += 1
    for cl in claims:
        per_cell[cell_of[cl["chunk_id"]]][f"claim_rows:{half_of[cl['chunk_id']]}"] += 1
    report = {
        "tool": TOOL,
        "kind": "g7-merge-report",
        "note": "COUNTS ONLY. claims = ONE REPEATABLE READ, READ ONLY refetch of every half; the halves' own "
        "pipeline-claims are discarded (counted under discarded_claim_rows).",
        "halves": list(halves),
        **{h: dict(sorted(c.items())) for h, c in half_counts.items()},
        "store_checks": dict(sorted(store_counts.items())),
        "claim_rows_refetched": len(claims),
        "discarded_claim_rows": discarded,
        "per_cell": {k: dict(sorted(v.items())) for k, v in sorted(per_cell.items())},
    }
    manifest = {
        "tool": TOOL,
        "kind": "g7-merged-pack",
        "created_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "db": snap.database,
        "snapshot": snap.snapshot_start,
        "isolation": "REPEATABLE READ, READ ONLY (one transaction)",
        "inputs": {
            h: {f: _file_sha(d / f) for f in (CHUNKS, SILVER, CLAIMS)} for h, d in srcs.items()
        },
        "inputs_dirs": {h: str(d) for h, d in srcs.items()},
        "totals": {"chunks": len(chunks), "labels": len(labels), "claim_rows": len(claims)},
    }
    tmp = out.parent / f".{out.name}.partial"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    write_jsonl(tmp / CHUNKS, chunks)
    write_jsonl(tmp / SILVER, labels)
    write_jsonl(tmp / CLAIMS, claims)
    manifest["outputs"] = {f: _file_sha(tmp / f) for f in (CHUNKS, SILVER, CLAIMS)}
    (tmp / "merge-manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    (tmp / "merge-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    tmp.rename(out)
    return report


# ------------------------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument(
        "--anchored", type=Path, required=True, help="silver_reanchor.py anchor --out dir"
    )
    ap.add_argument(
        "--topup",
        type=Path,
        action="append",
        required=True,
        help="a labelled top-up pack dir; REPEAT for a registered shortfall draw (halves topup-1, topup-2, ...)",
    )
    ap.add_argument("--db", required=True, help="the database the refetch must read (asserted)")
    ap.add_argument(
        "--derived-dir", type=Path, default=DERIVED_DEFAULT, help="holds canon/<sha256>.txt"
    )
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    dsn = os.environ.get("KM_DATABASE_URL")
    try:
        if not dsn:
            raise Refusal("KM_DATABASE_URL is not set")
        store = SqlStore(sample._engine(dsn))
        report = merge(
            args.anchored, args.topup, store, db=args.db, derived=args.derived_dir, out=args.out
        )
    except Refusal as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 — a DB/driver or socket/IO failure is exit 3
        if type(exc).__module__.startswith(("sqlalchemy", "psycopg")) or isinstance(exc, OSError):
            print(f"DB/IO ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 3
        raise
    print(
        json.dumps(
            {k: report[k] for k in (*report["halves"], "store_checks", "claim_rows_refetched")}
        )
    )
    print(f"merged -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
