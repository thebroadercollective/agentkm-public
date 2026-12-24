#!/usr/bin/env python3
"""2c backlog leg — REPORT-ONLY (session-39 Package 2 §4.4). Writes NOTHING to the database.

The owner's directive on the pre-existing ``page_diff`` backlog is explicit: no
backlog-magnitude close policy, zero closes. The auto-close pass enforces that structurally
(its population requires a persisted ``claim_delta``, which only post-§4.2 items carry). This
tool is the other half: it MEASURES the backlog so the pre-registered delta<=0 rule can be
judged on data, and it draws the 50-item human sample the validation leg needs.

What it can and cannot recompute:

* ``claim_delta`` — RECOMPUTABLE. Migration 0006 persists each revision's true
  ``contributing_claim_ids``; the delta is the symmetric difference between the page's current
  PUBLISHED revision's set and the FLAGGED revision's set at the item's ``claim_set_hash``.
* ``cosine`` — NOT recomputable. The prior embedding at file time is gone (``pages.embedding``
  has moved on). It is reported as absent, never guessed.

Reads are index-backed and per-page bounded (page_id lookups on ``page_revisions``), per the
OI-201 rule for ad-hoc measurement against a live database.

Usage:

    source .venv/bin/activate
    set -a; . /etc/km/env; set +a
    python eval/tools/page_diff_backlog_report.py                       # markdown to stdout
    python eval/tools/page_diff_backlog_report.py --max-claim-delta 0 \
        --sample 50 --seed 39 --out eval/reports/session-39/package-2/page-diff-backlog.md
"""

from __future__ import annotations

import argparse
import random
import sys
from collections import Counter
from pathlib import Path

from sqlalchemy import text

from km.common.db import get_engine

#: The backlog = OPEN diff_gate items with NO persisted metrics (i.e. filed before §4.2).
_BACKLOG_SQL = text(
    """
    SELECT item_id, ref->>'page_id' AS page_id, ref->>'claim_set_hash' AS claim_set_hash,
           ref->>'generator_version' AS generator_version, created_at
      FROM km.review_items
     WHERE kind = 'page_diff'
       AND status = 'open'
       AND ref->>'basis' = 'diff_gate'
       AND jsonb_typeof(ref->'claim_delta') IS DISTINCT FROM 'number'
     ORDER BY created_at, item_id
    """
)

#: The page's CURRENT published revision's contributing set, and the flagged revision's set at
#: the item's hash. Two index-backed reads per page (page_revisions PK is (page_id, rev)).
_PUBLISHED_SET_SQL = text(
    """
    SELECT r.contributing_claim_ids
      FROM km.pages p JOIN km.page_revisions r
        ON r.page_id = p.page_id AND r.rev = p.current_rev
     WHERE p.page_id = CAST(:pid AS uuid)
    """
)

_FLAGGED_SET_SQL = text(
    """
    SELECT contributing_claim_ids
      FROM km.page_revisions
     WHERE page_id = CAST(:pid AS uuid) AND claim_set_hash = :hash
     ORDER BY rev DESC LIMIT 1
    """
)


def recompute_claim_delta(conn, page_id: str, claim_set_hash: str) -> int | None:
    """Symmetric difference of the published and flagged contributing sets, or None when
    either revision is missing (nothing to compare — reported, never guessed)."""
    published = conn.execute(_PUBLISHED_SET_SQL, {"pid": page_id}).scalar_one_or_none()
    flagged = conn.execute(
        _FLAGGED_SET_SQL, {"pid": page_id, "hash": claim_set_hash}
    ).scalar_one_or_none()
    if published is None or flagged is None:
        return None
    return len(set(published) ^ set(flagged))


def build_report(conn, *, max_claim_delta: int, sample: int, seed: int) -> str:
    rows = conn.execute(_BACKLOG_SQL).mappings().all()
    hist: Counter[str] = Counter()
    would_close: list[str] = []
    for row in rows:
        delta = recompute_claim_delta(conn, row["page_id"], row["claim_set_hash"])
        hist["unrecomputable" if delta is None else str(delta)] += 1
        if delta is not None and delta <= max_claim_delta:
            would_close.append(str(row["item_id"]))

    rng = random.Random(seed)
    drawn = sorted(rng.sample(would_close, min(sample, len(would_close))))

    out = [
        "# page_diff backlog report (2c §4.4 — REPORT ONLY, zero closes)",
        "",
        f"- open `diff_gate` items WITHOUT persisted metrics (the backlog): **{len(rows)}**",
        f"- pre-registered rule: `claim_delta <= {max_claim_delta}`",
        f"- WOULD-close under that rule: **{len(would_close)}**",
        "- `cosine` is NOT recomputable for these items (the file-time prior embedding is gone)"
        " and is reported as absent, never guessed.",
        "",
        "## recomputed claim_delta distribution",
        "",
        "| claim_delta | items |",
        "|---|---|",
    ]
    for key in sorted(hist, key=lambda k: (k == "unrecomputable", k.zfill(6))):
        out.append(f"| {key} | {hist[key]} |")
    out += [
        "",
        f"## human sample ({len(drawn)} of {len(would_close)}, seeded RNG seed={seed})",
        "",
        "Pre-registered bound: >=48/50 (96%) agreement with keep-prior-close. Below that, the",
        "delta-0 rule is wrong for this corpus, autoclose stays dark, and the policy returns to",
        "review.",
        "",
    ]
    out += [f"- {item_id}" for item_id in drawn]
    out.append("")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--max-claim-delta", type=int, default=0)
    ap.add_argument("--sample", type=int, default=50)
    ap.add_argument("--seed", type=int, default=39)
    ap.add_argument("--out", type=Path, default=None, help="write the markdown here too")
    args = ap.parse_args(argv)

    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    with get_engine().connect() as conn:
        report = build_report(
            conn, max_claim_delta=args.max_claim_delta, sample=args.sample, seed=args.seed
        )
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report, encoding="utf-8")
        print(f"wrote {args.out}", file=sys.stderr)
    print(report)
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    sys.exit(main())
