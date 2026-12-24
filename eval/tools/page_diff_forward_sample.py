#!/usr/bin/env python3
"""OI-226 (c) — the 50-item FORWARD sample for the 2c auto-close predicate. REPORT ONLY.

Writes NOTHING to the database (asserted by test). The forward population is the OPEN
``diff_gate`` ``page_diff`` items that DO carry persisted metrics (``claim_delta`` + ``cosine``,
session-39 §4.2) — the only items ``km page-diff-autoclose`` can ever see. The backlog leg is a
separate report-only tool (``page_diff_backlog_report.py``) and stays frozen.

What is scored
--------------
Two predicates over the same population:

* **v1** (the defect): ``claim_delta <= max_claim_delta``. Relation-BLIND — relations carry no
  contributing claim, so an added/dropped/re-predicated edge leaves ``claim_delta`` at 0.
* **v2** (OI-226): ``claim_delta <= max_claim_delta`` AND ``relation_delta == 0`` AND
  ``cosine >= min_cosine``.

``relation_delta`` is RECOMPUTED here rather than read, because every live item predates the
fix. The recomputation is the same identity ``km.synth.diff_gate.relation_delta`` uses:
``page_revisions.claim_set_hash`` stores ``projection_hash`` = ``claim_set_hash(contributing ∪
relation tokens)``, so with an IDENTICAL contributing set the two revisions' stored hashes are
equal iff their edge sets are equal. When the claim sets differ the hash difference is not
attributable to edges — reported as UNKNOWN, which counts as "changed" (fail-safe), never as 0.

Reads are index-backed and bounded (``page_revisions`` PK is ``(page_id, rev)``), every
statement under a ``statement_timeout``, and no vector column is grouped/ordered — OI-201.

Usage:

    source .venv/bin/activate
    set -a; . /etc/km/env; set +a
    python eval/tools/page_diff_forward_sample.py --sample 50 --seed 226 \\
        --out-json eval/reports/session-49/oi226-forward-sample.json \\
        --out-md   eval/reports/session-49/oi226-forward-sample.md
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from pathlib import Path

from sqlalchemy import text

from km.common.db import get_engine
from km.synth.page_diff_autoclose import DEFAULT_MAX_RELATION_DELTA, DEFAULT_MIN_COSINE
from km.synth.types import claim_set_hash

#: The FORWARD population: open diff_gate items WITH persisted metrics. Bounded by :limit.
_FORWARD_SQL = text(
    """
    SELECT item_id, ref->>'page_id' AS page_id, ref->>'claim_set_hash' AS claim_set_hash,
           (ref->>'claim_delta')::int AS claim_delta,
           CASE WHEN jsonb_typeof(ref->'cosine') = 'number'
                THEN (ref->>'cosine')::float8 END AS cosine,
           CASE WHEN jsonb_typeof(ref->'relation_delta') = 'number'
                THEN (ref->>'relation_delta')::int END AS persisted_relation_delta,
           ref->>'generator_version' AS generator_version, created_at
      FROM km.review_items
     WHERE kind = 'page_diff'
       AND status = 'open'
       AND ref->>'basis' = 'diff_gate'
       AND jsonb_typeof(ref->'claim_delta') = 'number'
     ORDER BY created_at, item_id
     LIMIT :limit
    """
)

_PUBLISHED_SQL = text(
    """
    SELECT r.contributing_claim_ids AS ids, r.claim_set_hash AS hash, r.rev AS rev
      FROM km.pages p JOIN km.page_revisions r
        ON r.page_id = p.page_id AND r.rev = p.current_rev
     WHERE p.page_id = CAST(:pid AS uuid)
    """
)

_FLAGGED_SQL = text(
    """
    SELECT contributing_claim_ids AS ids, claim_set_hash AS hash, rev
      FROM km.page_revisions
     WHERE page_id = CAST(:pid AS uuid) AND claim_set_hash = :hash
     ORDER BY rev DESC LIMIT 1
    """
)


def recompute_relation_delta(published, flagged) -> tuple[int | None, str]:
    """``(relation_delta, why)`` from the two revisions' stored (ids, hash) pairs.

    ``None`` = not comparable at all (a revision is missing). ``1`` with reason
    ``claim_set_moved`` = the edge move is not separable from the claim move — fail-safe.
    """
    if published is None or flagged is None:
        return None, "revision_missing"
    pub_ids, flag_ids = set(published["ids"] or []), set(flagged["ids"] or [])
    if pub_ids != flag_ids:
        return 1, "claim_set_moved"
    if published["hash"] == flagged["hash"]:
        return 0, "edge_set_provably_unchanged"
    # Same claim ids, different projection hash -> the difference IS the relation tokens.
    # (Cross-check the identity: a hash that is not even the pure claim hash of its own ids
    # confirms tokens participate; recorded for the reader, not used as a condition.)
    pure = claim_set_hash(sorted(pub_ids))
    return 1, "edge_set_moved" + ("" if flagged["hash"] != pure else "_or_tokens_dropped")


def score(conn, *, limit: int, max_claim_delta: int, min_cosine: float) -> list[dict]:
    rows = conn.execute(_FORWARD_SQL, {"limit": limit}).mappings().all()
    out: list[dict] = []
    for r in rows:
        published = (
            conn.execute(_PUBLISHED_SQL, {"pid": r["page_id"]}).mappings().first()
            if r["page_id"]
            else None
        )
        flagged = (
            conn.execute(_FLAGGED_SQL, {"pid": r["page_id"], "hash": r["claim_set_hash"]})
            .mappings()
            .first()
            if r["page_id"]
            else None
        )
        rel, why = recompute_relation_delta(published, flagged)
        cos = r["cosine"]
        v1 = r["claim_delta"] is not None and r["claim_delta"] <= max_claim_delta
        v2 = (
            v1
            and rel is not None
            and rel <= DEFAULT_MAX_RELATION_DELTA
            and cos is not None
            and cos >= min_cosine
        )
        reasons = []
        if not v1:
            reasons.append("claim_delta_above_threshold")
        if rel is None:
            reasons.append("relation_delta_unknown")
        elif rel > DEFAULT_MAX_RELATION_DELTA:
            reasons.append(f"relation_delta_{why}")
        if cos is None:
            reasons.append("cosine_absent")
        elif cos < min_cosine:
            reasons.append("cosine_below_floor")
        out.append(
            {
                "item_id": str(r["item_id"]),
                "page_id": r["page_id"],
                "claim_set_hash": r["claim_set_hash"],
                "generator_version": r["generator_version"],
                "claim_delta": r["claim_delta"],
                "cosine": cos,
                "persisted_relation_delta": r["persisted_relation_delta"],
                "recomputed_relation_delta": rel,
                "relation_evidence": why,
                "published_rev": None if published is None else published["rev"],
                "flagged_rev": None if flagged is None else flagged["rev"],
                "v1_would_close": v1,
                "v2_would_close": v2,
                "verdict": "PASS" if v2 else "FAIL",
                "fail_reasons": reasons,
            }
        )
    return out


def build(
    scored: list[dict],
    *,
    sample: int,
    seed: int,
    max_claim_delta: int,
    min_cosine: float,
    notes: list[str] | None = None,
):
    v1_set = [s for s in scored if s["v1_would_close"]]
    rng = random.Random(seed)
    drawn = sorted(rng.sample(v1_set, min(sample, len(v1_set))), key=lambda s: s["item_id"])
    passed = [s for s in drawn if s["verdict"] == "PASS"]
    failed = [s for s in drawn if s["verdict"] == "FAIL"]
    reasons: Counter[str] = Counter()
    for s in failed:
        for why in s["fail_reasons"]:
            reasons[why] += 1
    return {
        "oi": "OI-226",
        "leg": "forward sample (c)",
        "population": "open page_diff, basis=diff_gate, WITH persisted metrics",
        "thresholds": {
            "max_claim_delta": max_claim_delta,
            "max_relation_delta": DEFAULT_MAX_RELATION_DELTA,
            "min_cosine": min_cosine,
        },
        "seed": seed,
        "counts": {
            "forward_population": len(scored),
            "v1_would_close": len(v1_set),
            "v2_would_close": sum(1 for s in scored if s["v2_would_close"]),
            "sample_size": len(drawn),
            "sample_pass": len(passed),
            "sample_fail": len(failed),
        },
        "fail_reasons": dict(reasons),
        "notes": list(notes or []),
        "sample": drawn,
    }


def markdown(report: dict) -> str:  # noqa: C901
    c = report["counts"]
    t = report["thresholds"]
    lines = [
        "# OI-226 forward sample — 2c auto-close predicate (REPORT ONLY, zero closes)",
        "",
        f"- forward population (open `diff_gate` WITH persisted metrics): **{c['forward_population']}**",
        f"- **v1** (`claim_delta <= {t['max_claim_delta']}`, relation-blind) would close:"
        f" **{c['v1_would_close']}**",
        f"- **v2** (OI-226: `claim_delta <= {t['max_claim_delta']}` AND `relation_delta <="
        f" {t['max_relation_delta']}` AND `cosine >= {t['min_cosine']}`) would close:"
        f" **{c['v2_would_close']}**",
        f"- sample: **{c['sample_size']}** drawn (seed {report['seed']}) from the v1 would-close"
        " set — the same construction as the session-39 sample that failed 14/50.",
        f"- **PASS {c['sample_pass']} / FAIL {c['sample_fail']}** — a FAIL is an item v1 would"
        " have machine-closed and v2 keeps human.",
        "",
        "`relation_delta` is RECOMPUTED (every live item predates the fix): with an identical"
        " contributing-claim set, the published and flagged revisions' stored `claim_set_hash`"
        " (= `projection_hash`, which folds the relation tokens in) are equal iff the edge sets"
        " are equal. A moved claim set makes the difference unattributable → counted as changed.",
        "",
        "## fail reasons",
        "",
        "| reason | items |",
        "|---|---|",
    ]
    for why, n in sorted(report["fail_reasons"].items(), key=lambda kv: -kv[1]):
        lines.append(f"| `{why}` | {n} |")
    lines += [
        "",
        "## sample",
        "",
        "| item_id | claim_delta | cosine | relation_delta | evidence | verdict |",
        "|---|---|---|---|---|---|",
    ]
    for s in report["sample"]:
        cos = "null" if s["cosine"] is None else f"{s['cosine']:.4f}"
        rel = "null" if s["recomputed_relation_delta"] is None else s["recomputed_relation_delta"]
        lines.append(
            f"| `{s['item_id']}` | {s['claim_delta']} | {cos} | {rel} |"
            f" `{s['relation_evidence']}` | {s['verdict']} |"
        )
    if report.get("notes"):
        lines += ["", "## notes", ""] + [f"- {n}" for n in report["notes"]]
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--max-claim-delta", type=int, default=0)
    ap.add_argument("--min-cosine", type=float, default=DEFAULT_MIN_COSINE)
    ap.add_argument("--sample", type=int, default=50)
    ap.add_argument("--seed", type=int, default=226)
    ap.add_argument("--limit", type=int, default=2000, help="hard bound on the population read")
    ap.add_argument("--out-json", type=Path, default=None)
    ap.add_argument("--out-md", type=Path, default=None)
    ap.add_argument(
        "--note", action="append", default=[], help="free-text note appended to the report"
    )
    args = ap.parse_args(argv)

    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    with get_engine().connect() as conn:
        conn.execute(text("SET statement_timeout = '30s'"))
        conn.execute(text("SET work_mem = '16MB'"))
        scored = score(
            conn,
            limit=args.limit,
            max_claim_delta=args.max_claim_delta,
            min_cosine=args.min_cosine,
        )
    report = build(
        scored,
        sample=args.sample,
        seed=args.seed,
        max_claim_delta=args.max_claim_delta,
        min_cosine=args.min_cosine,
        notes=args.note,
    )
    md = markdown(report)
    for path, payload in ((args.out_json, json.dumps(report, indent=2)), (args.out_md, md)):
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(payload + "\n", encoding="utf-8")
            print(f"wrote {path}", file=sys.stderr)
    print(md)
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    sys.exit(main())
