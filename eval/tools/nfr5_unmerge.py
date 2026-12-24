#!/usr/bin/env python3
"""Reverse ONE entity merge by its ``entity.merge`` audit id (NFR-5 drill vehicle).

WHY THIS EXISTS
---------------
``km.claims.merge.unmerge_entities`` (``src/km/claims/merge.py:389-504``) has **no
production caller** — no CLI, no API route. The only callers are
``eval/tools/dev_adjudicate.py --revert-merges`` and the unit tests. That makes the
NFR-5 requirement ("entity merges are reversible") un-drillable by a human without dev
tooling, so this script is that vehicle: the minimum operator surface needed to run the
merge-reversal drill.

It is deliberately NOT a ``km entities merge`` counterpart. **Entity merges are created
ONLY by a human accepting an ``entity_merge`` review item** (``src/km/api/review.py:124-141``,
admin-gated) — invariant 3. The asymmetry is the design: adjudication creates merges,
operators reverse mistakes. A ``km entities unmerge`` CLI carrying this exact logic may be
added later on an owner ruling (R17 treats new operator surface as needing one); this
script is the CLI-less form of the same call.

WHAT IT DOES
------------
One transaction:

1. loads ``km.audit_log`` row ``--audit-id``;
2. refuses (exit 1) if the row is absent or its ``action`` is not ``entity.merge``;
3. calls ``unmerge_entities(conn, audit_ref=<the row's ref>, actor=<--actor>, fold=…)``.

``unmerge_entities`` is itself idempotent-by-rejection: it refuses unless the loser is
still ``status='merged'`` **and** ``merged_into = winner`` (``merge.py:400-413``), so a
double-run raises rather than double-subtracting ``claim_count``. That ``ValueError`` is
caught here and printed in the same ``refusing: …`` style as the checks above (exit 1, no
traceback) — a re-run is an operator mistake, not a program crash — and the transaction
rolls back untouched.

⚠ **The polarity-fold flag is load-bearing** (OI-204, and the codebase's own warning at
``eval/tools/dev_adjudicate.py:214-220``): "thread the polarity-fold state, or a post-flip
unmerge re-attaches claims on UNfolded cluster keys". The flag is read here EXACTLY the way
the review-accept route reads it — ``_polarity_fold_enabled(load_config().toml)``, the same
read resolve uses. ``km.toml`` is the flag's only home.

CONSEQUENCES the operator must expect (all in ``merge.py``):

* aliases the merge ADDED to the winner are removed (``merge.py:453-457``); ``seen_count``
  sums on PRE-EXISTING winner aliases are **not** un-summed (``merge.py:451-452``);
* ``member_count=0`` cluster tombstones the merge created stay (M30);
* contradict is requeued for both entities and page regen is enqueued for BOTH pages
  (``merge.py:497-503``) — republish needs the claim-plane LLM (``km-extract-1``, the
  ingestion stack); with it down the regen jobs fail after ``max_attempts``.

USAGE
-----
    set -a; . /etc/km/env; set +a
    .venv/bin/python eval/tools/nfr5_unmerge.py --audit-id <id> --actor owner

Both flags are REQUIRED. ``--actor`` must be a real human — the audit trail is the
invariant-3 record, never a machine name.
"""

from __future__ import annotations

import argparse
import sys

from sqlalchemy import text


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="nfr5_unmerge.py",
        description=(
            "Reverse ONE entity merge by its entity.merge audit id (NFR-5 drill). "
            "Entity merges themselves are review-queue-only (invariant 3) — this tool "
            "deliberately has no merge counterpart."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Example:\n"
            "  set -a; . /etc/km/env; set +a\n"
            "  .venv/bin/python eval/tools/nfr5_unmerge.py --audit-id 123456 --actor owner\n"
        ),
    )
    p.add_argument(
        "--audit-id",
        type=int,
        required=True,
        help="id of the km.audit_log row whose action is 'entity.merge'.",
    )
    p.add_argument(
        "--actor",
        required=True,
        help="Real human actor recorded on the entity.unmerge audit row (invariant 3).",
    )
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    actor = args.actor.strip()
    if not actor:
        print("refusing: --actor must be a non-empty human name (invariant 3)", file=sys.stderr)
        return 1

    # Same seams the other eval/tools scripts use in a non-API context:
    # engine from km.common.db.get_engine, config from km.common.config.load_config.
    from km.claims.compare import interval_compare_enabled
    from km.claims.merge import unmerge_entities
    from km.claims.resolve import _polarity_fold_enabled
    from km.common.config import load_config
    from km.common.db import get_engine
    from km.graph.contract.levers import graph_levers

    _toml = load_config().toml
    fold = _polarity_fold_enabled(_toml)
    # OI-147: the interval identity flag travels with the fold (see km.claims.merge).
    intervals = interval_compare_enabled(_toml)

    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    new_id: int | None = None
    # unmerge_entities enforces its own preconditions by raising ValueError (loser missing, or
    # no longer status='merged' into this winner — merge.py:399-413, idempotent-by-rejection).
    # That is an operator-visible refusal, not a crash: report it in this tool's `refusing:`
    # style and exit 1. The exception must escape the `engine.begin()` block to roll back, so
    # the try wraps the whole transaction rather than just the call.
    try:
        with engine.begin() as conn:
            row = (
                conn.execute(
                    text("SELECT id, ts, actor, action, ref FROM km.audit_log WHERE id = :i"),
                    {"i": args.audit_id},
                )
                .mappings()
                .first()
            )
            if row is None:
                print(f"refusing: no km.audit_log row with id {args.audit_id}", file=sys.stderr)
                return 1
            if row["action"] != "entity.merge":
                print(
                    f"refusing: audit row {args.audit_id} has action={row['action']!r}, "
                    "not 'entity.merge'",
                    file=sys.stderr,
                )
                return 1

            ref = dict(row["ref"] or {})
            winner = ref.get("winner")
            loser = ref.get("loser")
            if not winner or not loser:
                print(
                    f"refusing: audit row {args.audit_id} carries no winner/loser reversal record",
                    file=sys.stderr,
                )
                return 1

            print(f"reversing entity.merge audit id {args.audit_id}")
            print(f"  merged by   : {row['actor']!r} at {row['ts']}")
            print(f"  winner      : {winner}")
            print(f"  loser       : {loser}")
            print(
                f"  claims      : {len(ref.get('moved_claim_ids') or [])} to move back to the loser"
            )
            print(
                f"  relations   : {len(ref.get('moved_relation_ids') or [])} endpoints to restore, "
                f"{len(ref.get('dropped_relations') or [])} dropped rows to re-insert"
            )
            print(f"  aliases     : {len(ref.get('aliases_added') or [])} added-by-merge to remove")
            print(
                f"  identifiers : {sum(len(v) for v in (ref.get('identifiers_added') or {}).values())}"
                " added-by-merge to remove"
            )
            print(f"  loser status: restoring to {ref.get('loser_status', 'active')!r}")
            print(f"  polarity fold (OI-204): {fold}")

            unmerge_entities(
                conn,
                audit_ref=ref,
                actor=actor,
                by="person",  # ONE merge reversed at a named person's command (--actor), as `km entities unmerge`
                graph=graph_levers(load_config().toml),
                fold=fold,
                intervals=intervals,
            )

            # Visible inside our own still-open transaction.
            new_id = conn.execute(
                text(
                    "SELECT id FROM km.audit_log WHERE action = 'entity.unmerge' AND actor = :a "
                    "AND ref->>'winner' = :w AND ref->>'loser' = :l ORDER BY id DESC LIMIT 1"
                ),
                {"a": actor, "w": str(winner), "l": str(loser)},
            ).scalar_one_or_none()
    except ValueError as exc:
        print(f"refusing: {exc}", file=sys.stderr)
        return 1

    print(f"unmerged: entity.merge audit id {args.audit_id} reversed by actor {actor!r}")
    if new_id is not None:
        print(f"new entity.unmerge audit id: {new_id}")
    else:
        print("new entity.unmerge audit id: NOT RETRIEVABLE (query returned no row)")
    print(
        "expect: contradict requeued + page regen enqueued for BOTH entities; "
        "republish needs the claim-plane LLM (km-extract-1, ingestion stack)."
    )
    print(
        "documented deviations: aliases ADDED by the merge are removed; seen_count sums on "
        "PRE-EXISTING winner aliases are not un-summed; cluster tombstones stay (M30)."
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
