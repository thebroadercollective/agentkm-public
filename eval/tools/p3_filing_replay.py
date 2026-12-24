#!/usr/bin/env python3
"""Package 3 V1 — the OFFLINE filing-predicate replay (the PRIMARY acceptance instrument).

Plan: ``docs/plans/session-39/package-3-implementation-plan.md`` §7.1 (+ §9 AM-3, AM-5b).

WHY OFFLINE IS PRIMARY (review A-5)
-----------------------------------
"Re-ingest and diff the filed items" is a NOISY acceptance gate on this system: GDN
linear-attention + FP8 make extraction non-batch-invariant, and re-computed embeddings move
every cosine. So the acceptance evidence for the predicate is the predicate itself, evaluated
over the ALREADY-PERSISTED refs of the census window — no model in the loop, reproducible in
seconds, and directly comparable to the numbers the owner ruled on.

WHAT IT DOES
------------
1. **SQL leg** — the pre-registered §7.1 query, verbatim: the three clauses expressed in SQL
   over ``km.review_items`` ``entity_merge`` refs in the census window, grouped by
   ``decision_path``.
2. **PYTHON leg** — the SAME rows fed through the DEPLOYED predicate
   (``km.claims.filing.should_file_entity_merge``) with a synthesized ``Candidate``/``Decision``,
   asserting **row-for-row agreement** with the SQL leg. This is what certifies the shipped code
   against the pre-registered counts, rather than certifying a SQL restatement of it.
3. **PRECONDITION (AM-3)** — reports post-flip inflow FROM THE RESOLVE/RELATE PRODUCERS. The
   earlier claim "0 post-flip entity_merge items exist" was wrong: 263 producer-less items (the
   OI-190 manual twin-sweep leg) DO exist after 2026-08-18 14:45Z. The true, checkable claim is
   that no post-flip *producer* inflow exists, so the census window is a clean PRE-flip
   substrate and MJ-3's re-derivation belongs to V3's inflow with path-level bounds.

PRE-REGISTERED ACCEPTANCE (plan §0 / §7.1): total **19,602 = 9,858 filed / 9,744 dropped**;
per path: middle_band 13,939 (4,195/9,744) · two_high_llm 2,403 (all filed) · homonym_divert
1,743 (all filed) · ann_uncorroborated 1,361 (all filed) · llm_new 110 · year_veto 29 ·
designator_veto 17.

AM-5(b) VACUITY CAVEAT: a persisted ref carries no ``homonym_divert`` boolean, so the Python
leg synthesizes it from ``decision_path in ('homonym_divert','llm_accept_veto')``. On this
substrate that carve-in is VACUOUS for the counts — every homonym_divert row already files on
the corroboration clause (trgm 1.0) — so agreement between the two legs does NOT exercise the
carve-in. The carve-in is covered by the unit test T-U4 and the integration test T-I3 instead;
this script only certifies the three threshold clauses against the pre-registered numbers.

OI-201 POSTURE: production ``km`` is read in ONE transaction with ``SET LOCAL
statement_timeout`` and a conservative ``SET LOCAL work_mem``; the read-only posture is PROVEN
(``SHOW transaction_read_only``) rather than asserted; no vector column is selected, grouped or
ordered anywhere. The window scan is ~13 s cold — deliberately NOT indexed for a one-shot
replay.

Usage::

    KM_DATABASE_URL=postgresql://.../km python eval/tools/p3_filing_replay.py
    ... --json eval/reports/session-39/p3-v1-replay.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from dataclasses import dataclass

from sqlalchemy import create_engine, text

from km.claims.filing import (
    CORROBORATED_VIAS_DEFAULT,
    FILING_FLOOR_DEFAULT,
    FILING_IMPACT_FLOOR_DEFAULT,
    should_file_entity_merge,
)
from km.common.db import _to_sqlalchemy_url

#: The census window all P3 numbers are derived from (session 38, PRE the OI-151 flip).
WINDOW_START = "2026-08-18 02:31:00+00"
WINDOW_END = "2026-08-18 13:18:00+00"

#: The OI-151 salted-tiebreak flip (D-IMPL-183 item 4).
FLIP_TS = "2026-08-18 14:45:00+00"

#: plan §0 — the numbers the owner ruled on. (n, filed, dropped) per decision_path.
PRE_REGISTERED: dict[str, tuple[int, int, int]] = {
    "middle_band": (13939, 4195, 9744),
    "two_high_llm": (2403, 2403, 0),
    "homonym_divert": (1743, 1743, 0),
    "ann_uncorroborated": (1361, 1361, 0),
    "llm_new": (110, 110, 0),
    "year_veto": (29, 29, 0),
    "designator_veto": (17, 17, 0),
}
PRE_REGISTERED_TOTAL = (19602, 9858, 9744)

#: Paths whose decisions set ``Decision.homonym_divert=True`` (AM-5b synthesis).
DIVERT_PATHS = ("homonym_divert", "llm_accept_veto")

_SESSION_GUARDS = (
    "SET LOCAL statement_timeout = '120s'",
    "SET LOCAL work_mem = '32MB'",
    "SET LOCAL idle_in_transaction_session_timeout = '180s'",
)

# The §7.1 pre-registered SQL, verbatim in its clause structure.
_SQL_LEG = text(
    """
    WITH w AS (
      SELECT ref->>'decision_path' AS path,
             (ref->>'score')::float AS score,
             ref->>'via'            AS via,
             impact
        FROM km.review_items
       WHERE kind = 'entity_merge'
         AND created_at >= :start AND created_at < :end
         AND ref->>'producer' IN ('resolve','relate')
    )
    SELECT COALESCE(path, '<null>') AS path,
           count(*) AS n,
           count(*) FILTER (WHERE score >= :floor
                               OR via IN ('trgm','translit','hard_id','ann_cross_script')
                               OR impact >= :impact) AS filed,
           count(*) FILTER (WHERE NOT (score >= :floor
                               OR via IN ('trgm','translit','hard_id','ann_cross_script')
                               OR impact >= :impact)) AS dropped
      FROM w
     GROUP BY 1
     ORDER BY n DESC
    """
)

# The same population, row by row, for the Python leg.
_SQL_ROWS = text(
    """
    SELECT item_id,
           ref->>'decision_path' AS path,
           (ref->>'score')::float AS score,
           ref->>'via'            AS via,
           impact
      FROM km.review_items
     WHERE kind = 'entity_merge'
       AND created_at >= :start AND created_at < :end
       AND ref->>'producer' IN ('resolve','relate')
    """
)

# AM-3: post-flip inflow, split by whether it came from a stage PRODUCER at all.
_SQL_POSTFLIP = text(
    """
    SELECT count(*) FILTER (WHERE ref->>'producer' IN ('resolve','relate')) AS producer_items,
           count(*) FILTER (WHERE ref->>'producer' IS NULL
                               OR ref->>'producer' NOT IN ('resolve','relate')) AS other_items
      FROM km.review_items
     WHERE kind = 'entity_merge' AND created_at >= :flip
    """
)

# Null-input census: the §7.1 note that clause semantics are unambiguous on this substrate.
_SQL_NULLS = text(
    """
    SELECT count(*) FILTER (WHERE ref->>'score' IS NULL) AS null_score,
           count(*) FILTER (WHERE ref->>'via' IS NULL)   AS null_via,
           count(*) FILTER (WHERE impact IS NULL)        AS null_impact
      FROM km.review_items
     WHERE kind = 'entity_merge'
       AND created_at >= :start AND created_at < :end
       AND ref->>'producer' IN ('resolve','relate')
    """
)


@dataclass(frozen=True)
class _Cand:
    """The two fields the predicate reads off a candidate. A persisted ref carries exactly
    these, so no fidelity is lost by not rebuilding a real ``blocking.Candidate``."""

    score: float | None
    via: str | None
    entity_id: uuid.UUID = uuid.UUID(int=0)


@dataclass(frozen=True)
class _Dec:
    homonym_divert: bool
    path: str


def _cfg() -> dict:
    """The predicate config under test — the shipped module defaults, flag ON."""
    return {
        "resolution": {
            "entity_merge_file_on_evidence": True,
            "entity_merge_filing_floor": FILING_FLOOR_DEFAULT,
            "entity_merge_filing_impact_floor": FILING_IMPACT_FLOOR_DEFAULT,
            "entity_merge_filing_corroborated_vias": list(CORROBORATED_VIAS_DEFAULT),
        }
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", help="write the full result as JSON to this path")
    ap.add_argument("--start", default=WINDOW_START)
    ap.add_argument("--end", default=WINDOW_END)
    args = ap.parse_args()

    dsn = os.environ.get("KM_DATABASE_URL")
    if not dsn:
        print("KM_DATABASE_URL is required", file=sys.stderr)
        return 2

    cfg = _cfg()
    engine = create_engine(_to_sqlalchemy_url(dsn))
    with engine.connect() as conn:
        with conn.begin():
            for g in _SESSION_GUARDS:
                conn.execute(text(g))
            conn.execute(text("SET TRANSACTION READ ONLY"))
            ro = conn.execute(text("SHOW transaction_read_only")).scalar_one()
            if ro != "on":
                print(f"refusing to run: transaction_read_only={ro!r}", file=sys.stderr)
                return 2

            window = {
                "start": args.start,
                "end": args.end,
                "floor": FILING_FLOOR_DEFAULT,
                "impact": FILING_IMPACT_FLOOR_DEFAULT,
            }
            sql_rows = conn.execute(_SQL_LEG, window).mappings().all()
            nulls = (
                conn.execute(_SQL_NULLS, {"start": args.start, "end": args.end}).mappings().one()
            )
            postflip = conn.execute(_SQL_POSTFLIP, {"flip": FLIP_TS}).mappings().one()
            rows = conn.execute(_SQL_ROWS, {"start": args.start, "end": args.end}).all()

    # --- Python leg: the DEPLOYED predicate over the same rows ------------------
    py: dict[str, list[int]] = {}
    disagreements: list[dict] = []
    for r in rows:
        path = r.path or "<null>"
        verdict = should_file_entity_merge(
            _Dec(homonym_divert=path in DIVERT_PATHS, path=path),
            _Cand(score=r.score, via=r.via),
            int(r.impact or 0),
            cfg,
        )
        sql_file = bool(
            (r.score is not None and r.score >= FILING_FLOOR_DEFAULT)
            or (r.via in CORROBORATED_VIAS_DEFAULT)
            or ((r.impact or 0) >= FILING_IMPACT_FLOOR_DEFAULT)
        )
        if verdict.file != sql_file and len(disagreements) < 20:
            disagreements.append(
                {
                    "item_id": str(r.item_id),
                    "path": path,
                    "score": r.score,
                    "via": r.via,
                    "impact": float(r.impact or 0),
                    "sql": sql_file,
                    "python": verdict.file,
                    "reasons": list(verdict.reasons),
                }
            )
        slot = py.setdefault(path, [0, 0, 0])
        slot[0] += 1
        slot[1 if verdict.file else 2] += 1

    sql = {r["path"]: (r["n"], r["filed"], r["dropped"]) for r in sql_rows}
    totals_sql = tuple(sum(v[i] for v in sql.values()) for i in range(3))
    totals_py = tuple(sum(v[i] for v in py.values()) for i in range(3))

    # --- report ---------------------------------------------------------------
    print("Package 3 — V1 offline filing-predicate replay")
    print(f"  window   : {args.start} .. {args.end} (producers resolve|relate)")
    print(
        f"  predicate: floor={FILING_FLOOR_DEFAULT} impact_floor={FILING_IMPACT_FLOOR_DEFAULT} "
        f"vias={list(CORROBORATED_VIAS_DEFAULT)}"
    )
    print()
    print(f"  {'decision_path':<22}{'n':>8}{'filed':>9}{'dropped':>9}   pre-registered")
    for path, (n, f, d) in sorted(sql.items(), key=lambda kv: -kv[1][0]):
        pre = PRE_REGISTERED.get(path)
        mark = "OK " if pre == (n, f, d) else ("!! " if pre else "?? ")
        print(f"  {path:<22}{n:>8}{f:>9}{d:>9}   {mark}{pre if pre else '(unregistered path)'}")
    print(f"  {'TOTAL':<22}{totals_sql[0]:>8}{totals_sql[1]:>9}{totals_sql[2]:>9}")
    print()
    print(f"  python leg totals : {totals_py}")
    print(f"  SQL leg totals    : {totals_sql}")
    print(
        f"  null score/via/impact in window: {nulls['null_score']}/{nulls['null_via']}/"
        f"{nulls['null_impact']}"
    )
    print(
        f"  AM-3 post-flip (>= {FLIP_TS}): producer items = {postflip['producer_items']}, "
        f"non-producer items = {postflip['other_items']}"
    )

    agree = (
        not disagreements and totals_py == totals_sql and py == {k: list(v) for k, v in sql.items()}
    )
    matches_pre = (
        tuple(totals_sql) == PRE_REGISTERED_TOTAL
        and {k: tuple(v) for k, v in sql.items()} == PRE_REGISTERED
    )
    print()
    print(f"  SQL/Python agreement          : {'PASS' if agree else 'FAIL'}")
    print(f"  matches pre-registered counts : {'PASS' if matches_pre else 'FAIL'}")
    if disagreements:
        print("  disagreements (first 20):")
        for d in disagreements:
            print(f"    {d}")
    print()
    print(
        "  AM-5b caveat: the ref carries no homonym_divert boolean; the Python leg synthesizes\n"
        "  it from decision_path. On this substrate the carve-in is VACUOUS for the counts\n"
        "  (every divert already files on the corroboration clause), so agreement here does NOT\n"
        "  exercise it — T-U4 and T-I3 do."
    )

    if args.json:
        out = {
            "window": {"start": args.start, "end": args.end},
            "predicate": {
                "floor": FILING_FLOOR_DEFAULT,
                "impact_floor": FILING_IMPACT_FLOOR_DEFAULT,
                "corroborated_vias": list(CORROBORATED_VIAS_DEFAULT),
            },
            "sql": {k: list(v) for k, v in sql.items()},
            "python": py,
            "totals": {"sql": list(totals_sql), "python": list(totals_py)},
            "pre_registered": {k: list(v) for k, v in PRE_REGISTERED.items()},
            "nulls": dict(nulls),
            "post_flip": dict(postflip),
            "agreement": agree,
            "matches_pre_registered": matches_pre,
            "disagreements": disagreements,
        }
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(out, fh, indent=2, sort_keys=True, default=str)
        print(f"  wrote {args.json}")

    return 0 if (agree and matches_pre) else 1


if __name__ == "__main__":
    raise SystemExit(main())
