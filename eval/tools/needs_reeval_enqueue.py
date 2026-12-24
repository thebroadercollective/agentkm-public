"""Session-36 Task G5 — census + ready-to-run drain of the ``needs_reeval`` tension backlog.

WHAT ``needs_reeval`` MEANS
--------------------------
``km.tensions.needs_reeval`` is raised by every path that mutates a tension's evidence out
from under it: span-scoped replace / re-extraction (``claims/reextract.py:321,553``), the
attribute-merge fold (``claims/attribute_merge.py:133``), the advisory sweep's eligibility
flips (``claims/advisory_sweep.py:91``) and region quarantine (``ingest/quarantine.py:185``).
The flag says "this tension's poles moved; the contradiction engine has not looked at it
since" — it does NOT say the tension is wrong. Clearing it means re-running ``contradict``
over the affected entity sets.

CORRECTED MECHANISM FACTS (state these before anyone drains — session 36 plan, Task G5)
---------------------------------------------------------------------------------------
(a) **Re-running does NOT re-write rationale for existing tensions.** ``_make_rationale`` is
    called ONLY for a NEW ``(ttype, dedupe_key)`` (``claims/contradict.py:1068-1070``,
    ``is_new`` guard), and the tension upsert's ``ON CONFLICT ... DO UPDATE`` deliberately
    never touches ``engine_rationale`` (``contradict.py:34-35`` contract note, SQL at
    ``contradict.py:530``). So every already-existing flagged tension keeps its
    ``engine_rationale`` **verbatim**, on any stack, whether or not km-generate is served.
    Draining on the retrieval stack would therefore NOT "restore" rationale — that premise
    was wrong. The honest reasons to prefer an INGESTION-stack window are:
      (i)  any tension the re-run MINTS is new, so it takes the km-generate rationale path —
           with the generation plane down it lands with the fallback label, permanently
           (nothing ever back-fills rationale for an existing dedupe key); and
      (ii) ``contradict`` fans out page regeneration at the end of every job
           (``contradict.py:1448`` → ``enqueue_regen_pages``); those page jobs need the
           extraction/generation plane, and with km-extract-1 down they simply fail.
    Recommendation: drain at the next ingestion-stack window, bundled with the OI-190 stack
    swap and the G1d republish follow-up.
(b) **The drain will leave a residue, by construction.** The upsert clears ``needs_reeval``
    only for tensions the re-run REPRODUCES (``needs_reeval = false`` lives inside the
    ``ON CONFLICT DO UPDATE`` at ``contradict.py:530``). A flagged tension whose triggering
    condition dissolved — the pole claim was deleted by re-extraction, the attribute was
    superseded by a fold, the source region was quarantined — is never re-emitted, so **no
    code path ever un-flags it**. Expect a nonzero residue after the drain. Its disposition
    is human: review, and where the tension is no longer real, set
    ``dismissed_spurious = true`` (M30 / contract row 14). **Never delete a tension row.**

WHY A DETERMINISTIC NONCE
-------------------------
``km.jobs_dedupe_uniq`` (``migrations/0007``) is a NON-partial unique index on
``(stage, doc_id, md5(payload::text))`` across ALL jobs, historical ones included. Two
consequences:
  * with NO ``rerun`` member the payload ``{"entity_ids": [...]}`` collides with long-completed
    contradict jobs and the enqueue silently inserts NOTHING;
  * with a per-run FRESH nonce (timestamp/uuid/sequence) every invocation inserts a full new
    batch set — not idempotent, and a double-run doubles the drain.
This tool derives the nonce from the flagged set itself:
``needs-reeval-drain-<sha256(sorted tension_ids joined by ',')[:12]>``. Re-running against an
UNCHANGED flagged set is a genuine no-op (every payload collides with the jobs this tool
already inserted); if the flagged set changes, the nonce changes and the whole batch set is
re-enqueued under the new key.
⚠ The flip side of that determinism: if the IDENTICAL flagged set ever needs a SECOND drain
after a completed one (the same tensions' poles moved again), the nonce is the same, every
payload collides with the now-``done`` rows, and the enqueue inserts **0 jobs** while looking
successful — in that case the operator must add a generation salt (e.g. append a run counter
to the nonce) so the second drain gets its own dedupe key.

MECHANISM
---------
Enqueue goes through ``km.orchestrator.core.enqueue_contradict_for_entities``
(``core.py:363``, referenced in the plan as "enqueue_contradict_batched"), never raw
``enqueue``: it sorts + de-duplicates the entity ids and splits them into
``DEDUPE_BATCH_CAP`` (=40) -sized batches so no single payload overflows the
``jobs_dedupe_uniq`` btree item cap and aborts the enclosing transaction (OI-32). Payload
shape per job: ``{"entity_ids": <=40 sorted uuid strings, "rerun": <nonce>}``.

USAGE
-----
    set -a; . /etc/km/env; set +a
    .venv/bin/python eval/tools/needs_reeval_enqueue.py              # census + dry run
    .venv/bin/python eval/tools/needs_reeval_enqueue.py --apply      # enqueue (ingestion window)

Dry run is read-only by construction: the only writes live behind ``--apply``.
"""

from __future__ import annotations

import argparse
import hashlib

from sqlalchemy import text

from km.common.db import get_engine
from km.orchestrator.core import DEDUPE_BATCH_CAP, batched_list, enqueue_contradict_for_entities

NONCE_PREFIX = "needs-reeval-drain-"

# Bounded by construction: km.tensions is ~2k rows and the predicate is the small flagged
# subset. statement_timeout is set per-transaction anyway (OI-201: cost, not read-only-ness,
# is what protects this box).
_GUARD_SQL = text("SET LOCAL statement_timeout = '30s'")

_FLAGGED_SQL = text(
    "SELECT tension_id::text AS tension_id, ttype::text AS ttype, status::text AS status,"
    "       visibility, dismissed_spurious,"
    "       ARRAY(SELECT DISTINCT unnest(entity_ids)::text ORDER BY 1) AS entity_ids,"
    "       cardinality(entity_ids) AS n_entities"
    " FROM km.tensions WHERE needs_reeval ORDER BY tension_id"
)

_TOTAL_SQL = text("SELECT count(*) FROM km.tensions")


def compute_nonce(tension_ids: list[str]) -> str:
    """Deterministic ``rerun`` nonce for a flagged set: same set -> same nonce -> re-run is a
    no-op against ``jobs_dedupe_uniq``; changed set -> new nonce -> only the new batches land."""
    digest = hashlib.sha256(",".join(sorted(tension_ids)).encode("utf-8")).hexdigest()
    return f"{NONCE_PREFIX}{digest[:12]}"


def _census(conn):
    conn.execute(_GUARD_SQL)
    rows = conn.execute(_FLAGGED_SQL).mappings().all()
    total = conn.execute(_TOTAL_SQL).scalar_one()
    return rows, total


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument(
        "--apply",
        action="store_true",
        help="enqueue the contradict batches; default is a read-only dry run",
    )
    ap.add_argument(
        "--cap",
        type=int,
        default=DEDUPE_BATCH_CAP,
        help=f"entity ids per contradict job (default {DEDUPE_BATCH_CAP} = DEDUPE_BATCH_CAP)",
    )
    ap.add_argument(
        "--show-batches", action="store_true", help="print every batch's ids, not just a preview"
    )
    args = ap.parse_args()

    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    with engine.begin() as conn:
        rows, total = _census(conn)

        by_visibility: dict[str, int] = {}
        by_status: dict[str, int] = {}
        by_ttype: dict[str, int] = {}
        entities: set[str] = set()
        dismissed = 0
        for r in rows:
            by_visibility[r["visibility"]] = by_visibility.get(r["visibility"], 0) + 1
            by_status[r["status"]] = by_status.get(r["status"], 0) + 1
            by_ttype[r["ttype"]] = by_ttype.get(r["ttype"], 0) + 1
            entities.update(r["entity_ids"] or [])
            if r["dismissed_spurious"]:
                dismissed += 1

        ids = sorted(entities)
        batches = list(batched_list(ids, args.cap))
        nonce = compute_nonce([r["tension_id"] for r in rows])

        print("=== needs_reeval census (km.tensions) ===")
        print(f"tensions total:            {total}")
        print(f"flagged needs_reeval:      {len(rows)}")
        print(f"  by visibility:           {dict(sorted(by_visibility.items()))}")
        print(f"  by status:               {dict(sorted(by_status.items()))}")
        print(f"  by ttype:                {dict(sorted(by_ttype.items()))}")
        print(f"  dismissed_spurious=true: {dismissed}")
        print(f"distinct entities (union): {len(ids)}")
        print(f"batch cap:                 {args.cap}")
        print(f"contradict jobs predicted: {len(batches)}")
        print(f"deterministic rerun nonce: {nonce}")

        if not rows:
            print("nothing flagged — no drain needed.")
            return 0

        preview = batches if args.show_batches else batches[:2]
        for i, batch in enumerate(preview, start=1):
            print(
                f"  batch {i}/{len(batches)} ({len(batch)} ids): "
                f'{{"entity_ids": {batch}, "rerun": "{nonce}"}}'
            )
        if not args.show_batches and len(batches) > len(preview):
            print(f"  ... {len(batches) - len(preview)} more batches (--show-batches to print all)")

        if not args.apply:
            print(
                "DRY RUN — nothing written. Drain at an INGESTION-stack window "
                "(new tensions need km-generate for rationale; the contradict.py:1448 "
                "regen fan-out needs km-extract-1). Re-run with --apply there."
            )
            return 0

        inserted = enqueue_contradict_for_entities(conn, ids, nonce=nonce, cap=args.cap)
        print(
            f"APPLIED: {inserted} contradict jobs inserted of {len(batches)} batches "
            f"(nonce {nonce}; the difference is prior identical batches already queued — "
            "the deterministic nonce makes a re-run a no-op). "
            "EXPECT A RESIDUE: the upsert clears needs_reeval only for tensions the re-run "
            "reproduces; dissolved ones stay flagged until a human dismisses them "
            "(dismissed_spurious=true, M30 — never delete)."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
