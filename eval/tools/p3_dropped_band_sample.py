#!/usr/bin/env python3
"""Package 3 V2 — the DROPPED-BAND human sample, drawn BEFORE the flip.

Plan: ``docs/plans/session-39/package-3-implementation-plan.md`` §7.2 (+ §9 AM-5c).

WHY THIS SAMPLE EXISTS (review A-2)
-----------------------------------
The session-38 40-item sample spanned the WHOLE middle band, and the accepts it found were
translit-capped pairs that this predicate KEEPS. The band the predicate actually DROPS — plain
ANN, score < 0.78, left claim_count < 10, 9,744 items on the census window — has never been
sampled as its own population. Until it is, the floor is a plausible number, not a measured
one. This draws **50** of them (the plan's 40-60 band, top end) for adjudication.

PRE-REGISTERED BOUND (plan §7.2): **> 2/50 true merges** (point estimate > 4%, Wilson 95% lower
bound ~= 1.1%) => the floor/impact values are RE-DERIVED before the flip and the evidence goes
back to the owner; the flag stays off meanwhile. <= 2/50 => proceed to the flip.

RESET-SURVIVABLE, CONTENT-KEYED (contract §1.4): every row carries the document sha256, both
entities' canonical names and their aliases, the surfaces, and the candidate scores — NOT bare
UUIDs. The DB content is a testing artifact and will be discarded; this verdict sheet must
survive that, because it doubles as D10's baseline and as P5 seed gold. UUIDs are kept
alongside purely for traceability while this DB still exists.

ADJUDICATION (orchestrator ruling OQ-4): agent-drafted verdicts, owner confirmation of the
sheet. This is a MEASUREMENT sample, not adjudication — the review items stay OPEN either way,
so invariant 3 is untouched.

OI-201 POSTURE: one read-only transaction, ``SET LOCAL statement_timeout`` + conservative
``work_mem``, read-only proven not asserted, every query LIMIT-bounded, no vector column
selected/grouped/ordered anywhere.

Usage::

    KM_DATABASE_URL=postgresql://.../km python eval/tools/p3_dropped_band_sample.py \\
        --out eval/gold/resolution/p3/dropped-band-sample.jsonl
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from sqlalchemy import create_engine, text

from km.claims.filing import FILING_FLOOR_DEFAULT, FILING_IMPACT_FLOOR_DEFAULT
from km.common.db import _to_sqlalchemy_url

WINDOW_START = "2026-08-18 02:31:00+00"
WINDOW_END = "2026-08-18 13:18:00+00"

#: Fixed salt: the draw must be REPRODUCIBLE — anyone can re-run this and get the same 50.
SEED = "p3-dropped-band-v1"

_SESSION_GUARDS = (
    "SET LOCAL statement_timeout = '120s'",
    "SET LOCAL work_mem = '32MB'",
    "SET LOCAL idle_in_transaction_session_timeout = '180s'",
)

#: AM-5(c): the draw CTE selects ``item_id`` — it is both the md5 sort key and the traceability
#: handle, and the plan body's version omitted it from the SELECT list.
_SQL_DRAW = text(
    """
    WITH w AS (
      SELECT item_id, ref, impact,
             (ref->>'score')::float AS score,
             ref->>'via'            AS via
        FROM km.review_items
       WHERE kind = 'entity_merge'
         AND created_at >= :start AND created_at < :end
         AND ref->>'producer' IN ('resolve','relate')
    )
    SELECT item_id, ref, impact, score, via
      FROM w
     WHERE NOT (score >= :floor
                OR via IN ('trgm','translit','hard_id','ann_cross_script')
                OR impact >= :impact)
     ORDER BY md5(item_id::text || :seed)
     LIMIT :n
    """
)

#: Content keys for one side of a pair. Aliases are capped so a pathological entity cannot make
#: the sheet unreadable.
_SQL_ENTITY = text(
    """
    SELECT e.canonical_name, e.status, e.entity_type, e.claim_count,
           coalesce(length(e.description), 0) AS desc_len,
           (SELECT array_agg(a.alias ORDER BY a.alias)
              FROM (SELECT alias FROM km.entity_aliases
                     WHERE entity_id = e.entity_id ORDER BY alias LIMIT 10) a) AS aliases
      FROM km.entities e
     WHERE e.entity_id = CAST(:e AS uuid)
    """
)

_SQL_DOC = text(
    "SELECT sha256, filename, source_type, language FROM km.documents "
    " WHERE doc_id = CAST(:d AS uuid)"
)


def _entity(conn, eid):
    if not eid:
        return None
    row = conn.execute(_SQL_ENTITY, {"e": eid}).mappings().first()
    if row is None:
        return {"entity_id": eid, "missing": True}
    return {
        "entity_id": eid,
        "canonical_name": row["canonical_name"],
        "status": row["status"],
        "entity_type": row["entity_type"],
        "claim_count": row["claim_count"],
        "desc_len": row["desc_len"],
        "aliases": list(row["aliases"] or []),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", required=True, help="JSONL verdict-sheet path")
    ap.add_argument("--n", type=int, default=50)
    ap.add_argument("--seed", default=SEED)
    args = ap.parse_args()

    dsn = os.environ.get("KM_DATABASE_URL")
    if not dsn:
        print("KM_DATABASE_URL is required", file=sys.stderr)
        return 2

    engine = create_engine(_to_sqlalchemy_url(dsn))
    records: list[dict] = []
    with engine.connect() as conn, conn.begin():
        for g in _SESSION_GUARDS:
            conn.execute(text(g))
        conn.execute(text("SET TRANSACTION READ ONLY"))
        if conn.execute(text("SHOW transaction_read_only")).scalar_one() != "on":
            print("refusing to run: transaction is not read-only", file=sys.stderr)
            return 2

        rows = (
            conn.execute(
                _SQL_DRAW,
                {
                    "start": WINDOW_START,
                    "end": WINDOW_END,
                    "floor": FILING_FLOOR_DEFAULT,
                    "impact": FILING_IMPACT_FLOOR_DEFAULT,
                    "seed": args.seed,
                    "n": args.n,
                },
            )
            .mappings()
            .all()
        )

        for r in rows:
            ref = r["ref"]
            doc = None
            if ref.get("doc_id"):
                d = conn.execute(_SQL_DOC, {"d": ref["doc_id"]}).mappings().first()
                if d is not None:
                    doc = dict(d)
            records.append(
                {
                    # --- content keys (reset-survivable) ---
                    "surface": ref.get("surface"),
                    "language": ref.get("language"),
                    "doc": doc,  # sha256 + filename + source_type + language
                    "left": _entity(conn, ref.get("left_entity_id")),
                    "right": _entity(conn, ref.get("right_entity_id")),
                    # --- why the predicate dropped it ---
                    "score": r["score"],
                    "via": r["via"],
                    "impact": float(r["impact"] or 0),
                    "decision_path": ref.get("decision_path"),
                    "ann_cosine": ref.get("ann_cosine"),
                    "trgm_score": ref.get("trgm_score"),
                    "candidates": ref.get("candidates"),
                    # --- adjudication slots (agent drafts, owner confirms) ---
                    "verdict": None,  # "true_merge" | "not_a_merge" | "cant_tell"
                    "verdict_by": None,
                    "verdict_note": None,
                    # --- traceability while this DB exists ---
                    "item_id": str(r["item_id"]),
                }
            )

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(
            json.dumps(
                {
                    "_meta": {
                        "purpose": "Package 3 V2 dropped-band sample (plan §7.2)",
                        "window": [WINDOW_START, WINDOW_END],
                        "predicate": {
                            "floor": FILING_FLOOR_DEFAULT,
                            "impact_floor": FILING_IMPACT_FLOOR_DEFAULT,
                            "corroborated_vias": [
                                "trgm",
                                "translit",
                                "hard_id",
                                "ann_cross_script",
                            ],
                        },
                        "seed": args.seed,
                        "n": len(records),
                        "pre_registered_bound": (
                            ">2/50 true merges => re-derive floor/impact BEFORE the flip "
                            "(flag stays off, evidence back to the owner); <=2/50 => proceed"
                        ),
                        "adjudication": (
                            "agent-drafted verdicts, owner confirms the sheet (ruling OQ-4). "
                            "MEASUREMENT only — the review items stay OPEN, invariant 3 "
                            "untouched."
                        ),
                    }
                },
                sort_keys=True,
            )
            + "\n"
        )
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True, default=str) + "\n")

    print(f"wrote {args.out}: {len(records)} dropped-band items (seed {args.seed!r})")
    scores = [r["score"] for r in records if r["score"] is not None]
    if scores:
        print(f"  score range {min(scores):.4f} .. {max(scores):.4f}")
    print(f"  vias: {sorted({r['via'] for r in records})}")
    print(f"  paths: {sorted({r['decision_path'] for r in records})}")
    print(f"  impact max: {max(r['impact'] for r in records)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
