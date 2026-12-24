"""OI-181 — re-enqueue the LINT-BLOCKED entity-page cohort for a synth-v5 re-render.

The remediation levers R2 (composer marker discipline) and R3 (generator bump to synth-v5) are
deployed, but the bump enqueues nothing by itself: a page only re-renders when something
enqueues a ``regen_pages`` job for its entity. The blocked pages are exactly the ones carrying
an OPEN ``page_diff`` with ``ref->>'basis' = 'lint'`` — they kept their prior (or no) revision,
so nothing in the claim store changes and no ordinary trigger fires for them. This tool is the
operator-facing surface that enqueues that cohort.

What it does NOT do (deliberately):

* it does not close, edit, or re-file any review item. A re-rendered page that PASSES closes its
  own diffs at publish (``auto_resolve_page_diffs``, ``actor='system:regen'``, OI-112); a page
  that still fails keeps them open, by design. The dominant lint-failure class (fabricated
  ``[[relation:…]]`` markers, 50.08% of the cohort) is untouched by R2/R3, so those pages are
  EXPECTED to re-fail — publish/unblock counts are measured after the campaign, never promised;
* it does not hand-craft a job payload. Session 30 found the OI-197 backfill's ad-hoc
  ``{"pages": [...]}`` shape crashed the ``regen_pages`` handler 1,926/1,926 times
  (``KeyError: 'kind'``), silently. Enqueueing goes through ``enqueue_regen_pages``, the same
  helper the resolve/contradict stages use: it builds the one-target-per-job payload
  (``{"kind": "entity", "entity_id": …, "rerun": …}``), allocates the ``km.regen_rerun_seq``
  nonce, and coalesces against already-queued targets — which is what makes re-runs idempotent.
  (It also fans a topic job out per REFERENCE-plane entity in the set, exactly as a normal
  claim-change batch would.)

Cost: one ``km-generate`` render (plus up to ``[synth].lint_regen_max`` retries) and one embed
per enqueued target, on the retrieval-plane model host. The full cohort is an owner-approved
campaign; ``--limit`` exists so a bounded smoke slice can be run first.

Usage::

    python eval/tools/oi181_reenqueue_lint_blocked.py                 # dry run (default)
    python eval/tools/oi181_reenqueue_lint_blocked.py --limit 25 --apply
    python eval/tools/oi181_reenqueue_lint_blocked.py --marker-kinds cluster,relation   # OI-487

``--marker-kinds`` (OI-487, owner ruling R-108-11) narrows the cohort to entities with at least one
open lint item whose stored ``ref.unknown_kind_markers`` carries a NUMERIC-bodied marker of one of
the named kinds — ``cluster,relation`` is the cohort the Q1.1 kind fold can heal (383 entity
targets on the E-final store). Without it the cohort is exactly the pre-existing one. The filter
reads the bounded lint detail the regen stage persists (at most 50 markers per item); a truncated
list can only UNDER-select, never add a target. Known re-selection: after the synth-v7 render an
UNSUPPLIED or out-of-range ``[[cluster:N]]`` / ``[[relation:N]]`` still fails the lint and is still
recorded under ``unknown_kind_markers`` (the lint's legal-kind set stays c|claim|rel by decision —
see ``km.synth.cite_ids.SHORT_CITE_MARKER_RE``), so such a page is re-selected at every window; the
R5 same-generator skip makes its re-render a no-op, so there is no loop and no model cost.

DB posture (OI-201): read-only census under ``SET LOCAL statement_timeout``, bounded by
``--limit``, served by ``review_items_open_idx`` (partial on ``status='open'``). No vector
column is selected, grouped, or ordered anywhere.
"""

from __future__ import annotations

import argparse
import re
import uuid
from typing import TYPE_CHECKING

from sqlalchemy import text

from km.common.db import get_engine
from km.synth.regen_pages import enqueue_regen_pages

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.engine import Connection

#: The lint-blocked cohort: distinct ENTITY targets of OPEN, basis='lint' page_diff items.
#: ``kind='page_diff' AND status='open'`` is served by ``review_items_open_idx`` (0001, partial
#: on status='open'); the ``ref`` predicates are heap filters over that bounded set. Ordered by
#: the first (lowest) review item so ``--limit`` takes a STABLE prefix — a smoke slice and the
#: full campaign then overlap instead of sampling two unrelated sets.
_COHORT_SQL = text(
    "SELECT ref->>'entity_id' AS entity_id, min(created_at) AS first_seen"
    " FROM km.review_items"
    " WHERE kind = 'page_diff' AND status = 'open'"
    "   AND ref->>'basis' = 'lint'"
    "   AND ref->>'kind' = 'entity'"
    "   AND ref->>'entity_id' IS NOT NULL"
    " GROUP BY 1 ORDER BY 2, 1"
)

#: Entities that can still project a page. A merged/absent entity's page CANNOT re-render — it
#: is OI-197 retirement work (``regen_pages`` retires it), not this campaign; enqueueing it here
#: would inflate the campaign denominator with jobs that can only ever report
#: ``page_input_missing``.
_LIVE_ENTITIES_SQL = text(
    "SELECT entity_id::text AS entity_id FROM km.entities"
    " WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
    "   AND status <> 'merged' AND merged_into IS NULL"
)

_STATEMENT_TIMEOUT = "30s"

#: OI-487: the stored unknown-kind markers of every open lint ENTITY item (same partial index and
#: the same bounded row set as ``_COHORT_SQL``; no vector column).
_MARKERS_SQL = text(
    "SELECT ref->>'entity_id' AS entity_id, ref->'unknown_kind_markers' AS markers"
    " FROM km.review_items"
    " WHERE kind = 'page_diff' AND status = 'open'"
    "   AND ref->>'basis' = 'lint'"
    "   AND ref->>'kind' = 'entity'"
    "   AND ref->>'entity_id' IS NOT NULL"
)

#: A marker KIND word as the lint's unknown-kind reporter spells it (an ascii word).
_KIND_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}")


def parse_marker_kinds(raw: str) -> tuple[str, ...]:
    """``"cluster,relation"`` -> ``("cluster", "relation")``. Raises ``ValueError`` on anything
    that is not a comma-separated list of marker kind words (the value becomes a regex)."""
    kinds = tuple(k.strip() for k in raw.split(","))
    if not kinds or any(not _KIND_WORD_RE.fullmatch(k) for k in kinds):
        raise ValueError(f"--marker-kinds must be comma-separated kind words, got {raw!r}")
    return kinds


def carries_marker_kind(markers: object, kinds: tuple[str, ...]) -> bool:
    """Does a stored ``unknown_kind_markers`` list hold ``[[<kind>:<digits>]]`` for one of
    ``kinds``? Case-sensitive (the fold admits the lowercase tag names only); a predicate body
    (``[[relation:uses]]``) or a non-list value never matches."""
    if not isinstance(markers, list):
        return False
    rx = re.compile(r"\[\[(?:" + "|".join(map(re.escape, kinds)) + r"):[0-9]{1,9}\]\]")
    return any(isinstance(m, str) and rx.fullmatch(m) for m in markers)


def collect_cohort(
    conn: Connection, *, limit: int | None = None, marker_kinds: tuple[str, ...] | None = None
) -> list[str]:
    """Distinct live-entity targets of open ``basis='lint'`` page_diff items (bounded).

    ``marker_kinds`` (OI-487) keeps only entities with an open lint item carrying one of those
    marker kinds (:func:`carries_marker_kind`); ``limit`` applies AFTER that filter.

    The uuid cast is done in PYTHON, not SQL: a malformed ``ref->>'entity_id'`` cast inside the
    query would abort the caller's transaction, and this tool shares its transaction with the
    enqueue below.
    """
    candidates: list[str] = []
    for row in conn.execute(_COHORT_SQL).mappings():
        raw = row["entity_id"]
        try:
            candidates.append(str(uuid.UUID(str(raw))))
        except (ValueError, AttributeError, TypeError):
            continue  # a ref that never held a real entity id is not an enqueueable target
    if not candidates:
        return []
    live = {
        r["entity_id"] for r in conn.execute(_LIVE_ENTITIES_SQL, {"ids": candidates}).mappings()
    }
    cohort = [c for c in candidates if c in live]
    if marker_kinds is not None:
        keep = {
            str(r["entity_id"])
            for r in conn.execute(_MARKERS_SQL).mappings()
            if carries_marker_kind(r["markers"], marker_kinds)
        }
        cohort = [c for c in cohort if c in keep]
    return cohort[:limit] if limit is not None else cohort


def reenqueue(conn: Connection, entity_ids: list[str]) -> int:
    """Enqueue one ``regen_pages`` job per target through the shared helper. Returns inserts.

    ``enqueue_regen_pages`` is documented as being called INSIDE the caller's transaction; this
    tool's ``engine.begin()`` block (or the test's ``conn``) IS that transaction.
    """
    if not entity_ids:
        return 0
    return enqueue_regen_pages(conn, entity_ids)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--limit", type=int, default=None, help="cap the cohort (smoke slice)")
    ap.add_argument(
        "--marker-kinds",
        default=None,
        help="OI-487: only entities whose open lint item carries a numeric marker of these kinds"
        " (comma-separated, e.g. cluster,relation)",
    )
    ap.add_argument("--apply", action="store_true", help="write; default is a dry run")
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="explicit no-write (the default; refuses to combine with --apply)",
    )
    args = ap.parse_args(argv)
    if args.apply and args.dry_run:
        ap.error("--apply and --dry-run are mutually exclusive")
    if args.limit is not None and args.limit <= 0:
        ap.error("--limit must be positive")
    marker_kinds: tuple[str, ...] | None = None
    if args.marker_kinds is not None:
        try:
            marker_kinds = parse_marker_kinds(args.marker_kinds)
        except ValueError as exc:
            ap.error(str(exc))

    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(text(f"SET LOCAL statement_timeout = '{_STATEMENT_TIMEOUT}'"))
        cohort = collect_cohort(conn, limit=args.limit, marker_kinds=marker_kinds)
        scope = f", marker kinds {','.join(marker_kinds)}" if marker_kinds else ""
        print(
            f"lint-blocked cohort (open page_diff, basis='lint', live entity{scope}): {len(cohort)}"
        )
        for eid in cohort[:10]:
            print(f"  {eid}")
        if len(cohort) > 10:
            print(f"  … {len(cohort) - 10} more")

        if not args.apply:
            print("DRY RUN — no writes. Re-run with --apply.")
            return 0

        inserted = reenqueue(conn, cohort)
        print(
            f"APPLIED: {inserted} regen_pages job(s) inserted for {len(cohort)} entity "
            "target(s) — one transaction. The insert count is NOT the target count: it "
            "excludes targets coalesced against an already-queued job and INCLUDES the topic "
            "job fanned out per reference-plane entity."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
