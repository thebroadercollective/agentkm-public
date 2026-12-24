"""One-time bucketed sweep of the OPEN ``page_diff`` review backlog (OI-112).

Nothing closed a ``page_diff`` on publish until OI-112's forward fix (``commit_regen`` /
``regen_pages.commit`` — see ``km.synth.revision``). So by the end of the crawl the review queue
held 3,124 open ``page_diff`` items of which 2,301 (73.7%) were provably unactionable — the first
human to open the human-adjudication surface (invariant 3) would have seen mostly noise. This
module backfills that pre-existing backlog; the forward fix keeps it from re-accumulating.

The 3,124 partition into FIVE mutually-exclusive buckets (live census 2026-07-21). The sweep
closes ONLY A and C; B, D and E are left OPEN by design:

  A — lint/overview_degraded, exact hash published NON-flagged at rev <= current_rev  | 2195 CLOSE
  B — lint, page published but THIS hash has no revision at all                       |  176 leave
  C — item on a page whose entity is ``merged`` (unhealable)                          |  106 CLOSE
  D — ``diff_gate`` with a live flagged rev AHEAD of current_rev                      |   34 leave
  E — lint on an unpublished, non-merged page (a real, still-pending failure)         |  613 leave

Why the backfill rule is STRICTER than ``commit_regen``'s close-all-on-publish rule: publish
holds the M31 per-entity advisory lock and writes ``next_rev = latest_rev + 1``, so it KNOWS
every open item is superseded. The backfill has no such lock and no rev-ordering guarantee, so it
closes only items it can PROVE stale: bucket A (the exact ``claim_set_hash`` already published
non-flagged at or before ``current_rev``) and bucket C (the entity no longer exists, so the page
can never regen — ``prepare_regen`` raises ``PageInputMissing`` forever).

The two traps this module exists to avoid:
  * The naive "hash is currently published => phantom" rule closes 30 of the 34 live ``diff_gate``
    decisions: the session-11 generator bump re-rendered the same projection, so 30 of them have an
    EARLIER published revision at the SAME ``claim_set_hash`` while their flagged rev is still
    AHEAD of ``current_rev`` — a genuinely pending human choice. Bucket A is therefore restricted
    to ``basis IN ('lint','overview_degraded')``; the ``basis`` filter is load-bearing.
  * Bucket B (176 items) carries a ``claim_set_hash`` with NO revision at all — most likely a
    CURRENT projection failing lint while an OLDER projection stays published, i.e. a LIVE failure.
    Distinguishing stale from live needs recomputing ``projection_hash(build_entity_page_input)``
    per page, which the sweep does not do. Left open (the conservative direction); the forward fix
    retires them whenever the page next publishes.

Bucket C also excludes ``basis='diff_gate'`` (review amendment): a flagged revision on a
merged-entity page remains human-publishable via ``publish_page_diff`` (which operates on
``page_revisions`` directly and needs no projectability), so a ``diff_gate`` item there is NOT
unactionable. Verified n=0 such rows today, so the guard changes no live count.

The sweep is a Python function, NOT a migration: an 11k-row governance-adjacent data mutation must
be dry-runnable, inspectable, re-runnable and testable — none of which a SQL migration that runs
silently on every DB the runner touches can offer. Exposed as ``km review-hygiene``.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from sqlalchemy import text

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.engine import Connection, Engine

#: The five census buckets, in the order the CASE evaluates (mutually exclusive, sums to the
#: total open page_diff count). Keys are stable — the CLI and the audit ref reference them.
BUCKETS = (
    "A_exact_hash_published",
    "B_other_hash_page_published",
    "C_merged_entity_unhealable",
    "D_live_diff_gate",
    "E_live_failure_unpublished",
)

_CENSUS_SQL = text(
    """
    WITH ri AS (
        SELECT (ref->>'page_id')::uuid AS pid,
               ref->>'basis'           AS basis,
               ref->>'claim_set_hash'  AS h
        FROM km.review_items
        WHERE kind = 'page_diff' AND status = 'open' AND ref ? 'page_id'
    )
    SELECT
        CASE
            WHEN ri.basis = 'diff_gate' THEN 'D_live_diff_gate'
            WHEN EXISTS (
                SELECT 1 FROM km.page_revisions r JOIN km.pages p ON p.page_id = r.page_id
                WHERE r.page_id = ri.pid AND r.claim_set_hash = ri.h
                  AND r.diff_flagged = false AND p.current_rev > 0 AND p.current_rev >= r.rev
            ) THEN 'A_exact_hash_published'
            WHEN EXISTS (
                SELECT 1 FROM km.pages p JOIN km.entities e ON e.entity_id = p.entity_id
                WHERE p.page_id = ri.pid AND e.status = 'merged'
            ) THEN 'C_merged_entity_unhealable'
            WHEN EXISTS (
                SELECT 1 FROM km.pages p WHERE p.page_id = ri.pid AND p.current_rev > 0
            ) THEN 'B_other_hash_page_published'
            ELSE 'E_live_failure_unpublished'
        END AS bucket,
        count(*) AS n
    FROM ri
    GROUP BY 1
    """
)

#: Bucket A close. ``basis IN ('lint','overview_degraded')`` is load-bearing (keeps the 34
#: diff_gate items out — see the module docstring's first trap).
_CLOSE_A_SQL = text(
    """
    UPDATE km.review_items ri SET status = 'auto_resolved',
        decided_by = 'system:review-hygiene', decided_at = now(),
        decision = jsonb_build_object(
            'action', 'auto_resolved', 'reason', 'exact_hash_published', 'swept_by', 'OI-112')
    WHERE ri.kind = 'page_diff' AND ri.status = 'open' AND ri.ref ? 'page_id'
      AND ri.ref->>'basis' IN ('lint', 'overview_degraded')
      AND EXISTS (
          SELECT 1 FROM km.page_revisions r JOIN km.pages p ON p.page_id = r.page_id
          WHERE r.page_id = (ri.ref->>'page_id')::uuid
            AND r.claim_set_hash = ri.ref->>'claim_set_hash'
            AND r.diff_flagged = false AND p.current_rev > 0 AND p.current_rev >= r.rev
      )
    RETURNING item_id
    """
)

#: Bucket C close. ``basis <> 'diff_gate'`` (review amendment): a flagged revision on a
#: merged-entity page is still human-publishable, so it is NOT unactionable.
_CLOSE_C_SQL = text(
    """
    UPDATE km.review_items ri SET status = 'auto_resolved',
        decided_by = 'system:review-hygiene', decided_at = now(),
        decision = jsonb_build_object(
            'action', 'auto_resolved', 'reason', 'entity_merged', 'swept_by', 'OI-112')
    WHERE ri.kind = 'page_diff' AND ri.status = 'open' AND ri.ref ? 'page_id'
      AND ri.ref->>'basis' <> 'diff_gate'
      AND EXISTS (
          SELECT 1 FROM km.pages p JOIN km.entities e ON e.entity_id = p.entity_id
          WHERE p.page_id = (ri.ref->>'page_id')::uuid AND e.status = 'merged'
      )
    RETURNING item_id
    """
)


def census(conn: Connection) -> dict[str, int]:
    """The five-bucket census of the OPEN ``page_diff`` backlog. Read-only."""
    counts: dict[str, int] = dict.fromkeys(BUCKETS, 0)
    for row in conn.execute(_CENSUS_SQL).mappings():
        counts[row["bucket"]] = row["n"]
    return counts


def _sweep(conn: Connection, *, dry_run: bool) -> dict[str, int]:
    """Sweep on an existing connection (testable against the rolled-back fixture).

    Returns the census plus ``closed_A`` / ``closed_C`` / ``closed_total``. On ``dry_run`` it
    writes nothing and both close counts are 0. On apply it runs the two closes then writes ONE
    ``page_diff.sweep`` audit row IFF anything closed (so a re-run — which closes 0 — is a true
    no-op that adds no second audit row).
    """
    result: dict[str, int] = census(conn)
    result["closed_A"] = 0
    result["closed_C"] = 0
    result["closed_total"] = 0
    if dry_run:
        return result

    closed_a = [r[0] for r in conn.execute(_CLOSE_A_SQL).fetchall()]
    closed_c = [r[0] for r in conn.execute(_CLOSE_C_SQL).fetchall()]
    result["closed_A"] = len(closed_a)
    result["closed_C"] = len(closed_c)
    result["closed_total"] = len(closed_a) + len(closed_c)

    if result["closed_total"] > 0:
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref)"
                " VALUES ('system:review-hygiene', 'page_diff.sweep', CAST(:r AS jsonb))"
            ),
            {
                "r": json.dumps(
                    {
                        "swept_by": "OI-112",
                        "census": {b: result[b] for b in BUCKETS},
                        "closed_A": result["closed_A"],
                        "closed_C": result["closed_C"],
                        "closed_total": result["closed_total"],
                        "item_ids_A": [str(i) for i in closed_a[:500]],
                        "item_ids_C": [str(i) for i in closed_c[:500]],
                    }
                )
            },
        )
    return result


def sweep_stale_page_diffs(engine: Engine, *, dry_run: bool = True) -> dict[str, int]:
    """Backfill-close buckets A + C of the open ``page_diff`` backlog. ONE transaction.

    ``dry_run=True`` (the default) only computes + returns the census. ``dry_run=False`` applies
    the two closes and writes a single audited ``page_diff.sweep`` row carrying per-bucket counts
    and the closed item ids (so a revert — e.g. an OI-107 entity-merge rollback — can reopen the
    C-bucket items with one statement). Idempotent: a second apply closes 0 and audits nothing.
    """
    with engine.begin() as conn:
        return _sweep(conn, dry_run=dry_run)


# ---------------------------------------------------------------------------
# OI-133 — bucket B: lint items whose claim_set_hash has NO revision at all
# ---------------------------------------------------------------------------
#: Bucket-B candidates: open ``lint``-basis page_diff items on a PUBLISHED page (``current_rev
#: > 0``) whose ``claim_set_hash`` matches NO ``page_revisions`` row. Ordered by ``item_id`` so a
#: ``--limit`` run is deterministic and resumable; the projection recompute is per page, so the
#: caller bounds the batch rather than the SQL bounding the scan.
_BUCKET_B_SQL = text(
    """
    SELECT ri.item_id,
           ri.ref->>'claim_set_hash' AS h,
           p.page_id, p.kind, p.entity_id, p.topic_slug
    FROM km.review_items ri
    JOIN km.pages p ON p.page_id = (ri.ref->>'page_id')::uuid
    WHERE ri.kind = 'page_diff' AND ri.status = 'open' AND ri.ref ? 'page_id'
      AND ri.ref->>'basis' = 'lint'
      AND p.current_rev > 0
      AND NOT EXISTS (
          SELECT 1 FROM km.page_revisions r
          WHERE r.page_id = p.page_id AND r.claim_set_hash = ri.ref->>'claim_set_hash'
      )
    ORDER BY ri.item_id
    LIMIT :lim
    """
)

_CLOSE_B_SQL = text(
    """
    UPDATE km.review_items SET status = 'auto_resolved',
        decided_by = 'system:review-hygiene', decided_at = now(),
        decision = jsonb_build_object(
            'action', 'auto_resolved', 'reason', 'stale_projection_hash', 'swept_by', 'OI-133',
            'current_projection_hash', CAST(:cur AS text))
    WHERE item_id = ANY(:ids) AND status = 'open'
    RETURNING item_id
    """
)

#: Default batch bound for :func:`resolve_no_revision_lint_items`. Each item costs one full
#: model-free projection (5 entity-keyed queries), so the batch is bounded by default rather
#: than draining an unknown backlog in one transaction (OI-201 discipline).
BUCKET_B_DEFAULT_LIMIT = 500


def _live_keys(conn: Connection, cfg, row) -> tuple[str, ...] | None:
    """Every key shape under which an item on this page's CURRENT projection reads LIVE, the current key first; None
    when the page no longer projects. Model-free: ``build_{entity,topic}_page_input`` is pure reads (NO LLM, NO
    writes), which is why the stale/live question OI-133 called undecidable is decidable.

    OI-1090 (session 145): this used to read ``claim_set_hash(contributing_claim_ids)`` alone, while every
    ``page_diff`` item's ``ref.claim_set_hash`` is ``projection_hash`` (claim ids + relation tokens since OI-226, +
    advisory-row tokens since OI-1090): a LIVE lint item on a page with a relation edge read "stale" and was
    machine-closed. Review m1 (REVIEW-PAGES-opus): an item filed before OI-1090 carries the
    pre-OI-1090 key (claim ids + relation tokens), and one filed before OI-226 the pure claim-id hash. A match on ANY of
    the three reads live, so the resolver closes a SUBSET of what the pre-OI-1090 resolver (pure claim-id hash only)
    closed: it can only close fewer.

    OI-1246: under [synth].overview_excludes_advisory the key also carries the overview's ``ovx:`` tokens, so an item
    filed while the lever was off carries the key WITHOUT them; that shape (the projection with the lever off) is
    accepted too, after the others. Lever off: it equals the current key, and the tuple is the three shapes above."""
    import dataclasses

    from km.synth.project import build_entity_page_input, build_topic_page_input, projection_hash
    from km.synth.types import (
        advisory_tokens,
        claim_set_hash,
        denial_tokens,
        overview_advisory_tokens,
        overview_quote_tokens,
        relation_tokens,
    )

    page_input = (
        build_entity_page_input(conn, row["entity_id"], cfg)
        if row["kind"] == "entity"
        else build_topic_page_input(conn, row["topic_slug"], cfg)
    )
    if page_input is None:
        return None
    ids = page_input.contributing_claim_ids
    shapes = (
        projection_hash(page_input),
        claim_set_hash([*ids, *relation_tokens(page_input.relations)]),
        claim_set_hash(ids),
    )
    # OI-1318: an open item may predate the tokens of the source text left out: the key without them reads live too.
    if overview_quote_tokens(page_input):
        old = [
            *ids,
            *relation_tokens(page_input.relations),
            *advisory_tokens(page_input.clusters),
            *denial_tokens(page_input),
            *overview_advisory_tokens(page_input),
        ]
        if (key := claim_set_hash(old)) not in shapes:
            shapes = (*shapes, key)
    if not page_input.overview_excludes_advisory:
        return shapes
    lever_off = projection_hash(dataclasses.replace(page_input, overview_excludes_advisory=False))
    return shapes if lever_off in shapes else (*shapes, lever_off)


def resolve_no_revision_lint_items(
    conn: Connection,
    cfg,
    *,
    dry_run: bool = True,
    limit: int = BUCKET_B_DEFAULT_LIMIT,
) -> dict[str, int]:
    """OI-133: decide bucket B by RECOMPUTING the projection hash, and close only the stale ones.

    Bucket B is the population the OI-112 sweep deliberately left open: a ``lint`` page_diff on a
    published page whose ``claim_set_hash`` matches no revision. That shape is not an anomaly —
    it is what the lint path always produces, because ``commit_regen`` inserts NO revision on a
    lint failure. So "no revision at all" carries no information about staleness at all, which is
    why the SQL-only sweep could not classify it and assumed the conservative reading ("most
    likely a LIVE failure").

    The discriminator is whether the item's hash is still the CURRENT projection's hash:

    * hash differs  -> the claim store has moved on. That render can never recur, the item names
      a failure of a projection that no longer exists, and it is noise in the human queue.
      CLOSE it (``reason='stale_projection_hash'``, ``status='auto_resolved'``,
      ``decided_by='system:review-hygiene'`` — a machine close, never ``'decided'``, invariant 3).
    * hash matches  -> the CURRENT projection is the one that failed lint. A genuinely live,
      human-actionable failure. LEAVE IT OPEN.
    * page no longer projects -> bucket C's question (merged/gone entity), not this one. LEAVE
      IT OPEN so exactly one rule owns each item.

    Measured on live ``km`` (2026-08-07, read-only, n=120 of an 816-item population): **115 stale
    / 5 live**, i.e. ~96% of the queue entries here are noise — the opposite of what OI-112
    assumed, and the reason this resolver is worth having. It is still self-healing in principle
    (a publish closes everything on the page), but at run scale the pages that stay unpublished
    are precisely the ones that keep failing lint, so the backlog does NOT drain on its own.

    ``dry_run=True`` (default) classifies and returns counts without writing. Bounded by
    ``limit`` items per call — each item costs a full model-free projection. Returns
    ``{examined, stale, live, not_projectable, closed}``.
    """
    rows = conn.execute(_BUCKET_B_SQL, {"lim": limit}).mappings().all()
    stale_ids: list = []
    live = 0
    not_projectable = 0
    stale_hashes: dict = {}
    for row in rows:
        keys = _live_keys(conn, cfg, row)
        if keys is None:
            not_projectable += 1
        elif row["h"] in keys:
            live += 1
        else:
            stale_ids.append(row["item_id"])
            stale_hashes[row["item_id"]] = keys[0]

    result = {
        "examined": len(rows),
        "stale": len(stale_ids),
        "live": live,
        "not_projectable": not_projectable,
        "closed": 0,
    }
    if dry_run or not stale_ids:
        return result

    # Group by the recomputed hash so the audited decision records WHAT the page projects now —
    # a reviewer re-opening a machine close can see the evidence without re-running anything.
    closed = 0
    by_hash: dict[str, list] = {}
    for item_id in stale_ids:
        by_hash.setdefault(stale_hashes[item_id], []).append(item_id)
    for cur, ids in by_hash.items():
        closed += len(conn.execute(_CLOSE_B_SQL, {"ids": ids, "cur": cur}).fetchall())
    result["closed"] = closed

    if closed:
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref)"
                " VALUES ('system:review-hygiene', 'page_diff.sweep', CAST(:r AS jsonb))"
            ),
            {
                "r": json.dumps(
                    {
                        "swept_by": "OI-133",
                        "bucket": "B_other_hash_page_published",
                        "examined": result["examined"],
                        "stale_closed": closed,
                        "left_open_live": live,
                        "left_open_not_projectable": not_projectable,
                        "item_ids": [str(i) for i in stale_ids[:500]],
                    }
                )
            },
        )
    return result


def resolve_no_revision_lint_items_engine(
    engine: Engine, cfg, *, dry_run: bool = True, limit: int = BUCKET_B_DEFAULT_LIMIT
) -> dict[str, int]:
    """:func:`resolve_no_revision_lint_items` in ONE transaction on its own connection."""
    with engine.begin() as conn:
        return resolve_no_revision_lint_items(conn, cfg, dry_run=dry_run, limit=limit)
