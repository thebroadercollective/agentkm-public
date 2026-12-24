#!/usr/bin/env python3
"""Export the stratum docs' chunk text for ``scope_ab_score.py --chunk-texts``.

Authority: ``docs/plans/session-28/2026-08-06-scope-polarity-factorial-ab-plan.md`` §2 D3 +
``docs/progress/wave-7-session-28-handoff.md`` "Step 2 — assemble scorer inputs".

    session28_export_chunk_texts.py \
        --campaign-manifest eval/reports/session-28/ab/runs/a0-r1/campaign-manifest.json \
        --out eval/reports/session-28/ab/score/chunk-texts.jsonl

WHAT THE SCORER ACTUALLY WANTS:

* ``--chunk-texts`` is read by ``_load_chunk_texts`` (``scope_ab_score.py:1208-1219``): a
  **JSONL** file of ``{"chunk_id": ..., "text": ..., "section_path": ...}``. The loader
  collapses each row to ONE haystack string — ``text`` and, when non-empty, ``section_path``
  joined with ``" \\n "`` — into ``{str(chunk_id): haystack}``. Any other field is ignored;
  a missing ``text`` degrades silently to ``""``, so an incomplete export weakens the gate
  rather than failing it.
* Supplying it is what turns OFF the ``degraded_basis`` quote-union fallback in
  ``gate_s2`` (``scope_ab_score.py:724-739``); ``attestation_dissonance`` then checks every
  canonical scope VALUE for literal (whitespace-collapsed, casefolded) presence in that
  haystack (``:672-703``) — which is why ``section_path`` must ride along: the design's
  rule-4 derivability accepts a section-path attestation.
* Only slices **H and C** are consumed (``gate_s2`` builds its attestation population from
  ``slice_docs["H"] + slice_docs["C"]``, ``scope_ab_score.py:717``); slice W feeds the gold
  precision row instead. Hence the default ``--slices H C``. Exporting W too is harmless.

POSTURE: strictly READ-ONLY (``postgresql_readonly=True`` + an explicit read-only
transaction), OI-201-safe — the lookup is an indexed ``doc_id = ANY(...)`` over
``km.chunks_doc_idx``, NO vector column is selected, referenced or ordered by, and
``statement_timeout``/``work_mem`` are pinned for the transaction.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from scope_ab_score import load_campaign_manifest  # noqa: E402
from sqlalchemy import text  # noqa: E402

from km.common.db import get_engine  # noqa: E402

DEFAULT_MANIFEST = "eval/reports/session-28/ab/runs/a0-r1/campaign-manifest.json"

#: Indexed by ``chunks_doc_idx (doc_id)``; ORDER BY rides ``UNIQUE (doc_id, seq)``. The
#: SELECT list is deliberately narrow — ``embedding``/``embedding_v``/``tsv`` are never
#: named, so nothing here can repeat the OI-201 vector-aggregation OOM.
_CHUNK_TEXTS_SQL = """
    SELECT c.chunk_id, c.doc_id, c.seq, c.section_path, c.text
    FROM km.chunks c
    WHERE c.doc_id = ANY(CAST(:docs AS uuid[]))
    ORDER BY c.doc_id, c.seq
"""


def fetch_chunk_texts(doc_ids: list[str], *, statement_timeout: str = "60s") -> list[dict]:
    """READ-ONLY indexed fetch of ``{chunk_id, doc_id, seq, section_path, text}`` rows."""
    if not doc_ids:
        return []
    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    with engine.connect().execution_options(postgresql_readonly=True) as conn:
        trans = conn.begin()
        try:
            # set_config == SET LOCAL but parameterizable — psycopg3's server-side binding
            # rejects parameters in utility statements (same rule as retrieval/hybrid.py).
            conn.execute(
                text("SELECT set_config('statement_timeout', :t, true)"),
                {"t": statement_timeout},
            )
            conn.execute(text("SET LOCAL work_mem = '16MB'"))
            rows = conn.execute(text(_CHUNK_TEXTS_SQL), {"docs": doc_ids}).mappings().all()
        finally:
            trans.rollback()
    return [dict(r) for r in rows]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__ and __doc__.splitlines()[0])
    ap.add_argument("--campaign-manifest", default=DEFAULT_MANIFEST)
    ap.add_argument(
        "--slices",
        nargs="+",
        default=["H", "C"],
        choices=["H", "W", "C"],
        help="which manifest slices to export (gate_s2 attestation consumes H+C only)",
    )
    ap.add_argument("--out", required=True, help="output JSONL {chunk_id, text, section_path}")
    ap.add_argument("--statement-timeout", default="60s")
    ap.add_argument("--dry-run", action="store_true", help="resolve the doc set, touch no DB")
    args = ap.parse_args(argv)

    manifest = load_campaign_manifest(args.campaign_manifest)
    doc_ids: list[str] = []
    for sl in args.slices:
        for d in manifest["slice_docs"].get(sl, []):
            if d not in doc_ids:
                doc_ids.append(d)
    print(f"slices {','.join(args.slices)}: {len(doc_ids)} docs", file=sys.stderr)
    if args.dry_run:
        return 0

    rows = fetch_chunk_texts(doc_ids, statement_timeout=args.statement_timeout)
    docs_seen = {str(r["doc_id"]) for r in rows}
    missing = [d for d in doc_ids if d not in docs_seen]
    if missing:
        print(
            f"WARNING: {len(missing)} requested docs returned no chunks — attestation would "
            f"silently read empty for them. First 5: {missing[:5]}",
            file=sys.stderr,
        )

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(
                json.dumps(
                    {
                        "chunk_id": str(r["chunk_id"]),
                        "text": r["text"] or "",
                        "section_path": r["section_path"] or "",
                        "doc_id": str(r["doc_id"]),
                        "seq": r["seq"],
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    print(f"wrote {len(rows)} chunks ({len(docs_seen)} docs) -> {out_path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
