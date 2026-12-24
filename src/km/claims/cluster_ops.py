"""Corroboration-cluster upsert + recompute (Task 7; reused by Tasks 10/11).

A *cluster* groups the claims that make the same assertion about one
``(entity_id, attribute_id)`` at the same ``norm_key`` (value bucket × modality ×
polarity — km.claims.identity.norm_key). Text-valued claims never cluster
(``norm_key`` returns ``None``); they use the semantic-advisory path instead (#3).

Two operations, both issued on the caller's connection inside the caller's single stage
transaction (D-IMPL-5):

* :func:`attach_to_cluster` — called once per ACTUALLY-inserted claim (resolve's
  ``ON CONFLICT (claim_id) DO NOTHING RETURNING`` guard guarantees this, so the
  ``member_count`` bump is exactly-once per claim, AC-5 idempotent).
* :func:`recompute_cluster` — M30 repair: recompute ``member_count`` + re-select the
  primary from the live claim set; an emptied cluster keeps its row as a tombstone
  (``member_count = 0``, ``primary_claim_id = NULL``) so its ``cluster_id`` stays stable
  for tension dedupe. THE ONE RECOMPUTE ENTRY (K3 AL-4.1; km.graph.contract.frozen): the removal
  core, the re-extract, the entity merge, the repair stage and the hide all call it.

VISIBLE FACTS ONLY (DESIGN-KG 1.7, lane L4): both counts and the primary are over the members the graph shows
(``hide_predicate``). A cluster whose members are all hidden reads like an emptied one, and is not shown; its members
still name it, so showing them again restores it. No fact is hidden until a hide list is on, and then the result is
what it always was. :func:`attach_to_cluster` writes a fact before anything can hide it, so the hide step recomputes
the cluster after it; a relink of a hidden fact is followed by its caller's recompute.

Primary ordering is pinned everywhere: ``authority_tier ASC, asserted_at ASC NULLS LAST,
claim_id ASC``.
"""

from __future__ import annotations

from datetime import date
from uuid import UUID

from sqlalchemy import text

from km.claims.identity import norm_key
from km.graph.contract.fragments import hide_predicate


def _primary_sort_key(authority_tier: int, asserted_at: date | None, claim_id: str) -> tuple:
    """Python realization of ``authority_tier ASC, asserted_at ASC NULLS LAST, claim_id ASC``.

    A NULL ``asserted_at`` sorts LAST: ``(True, date.max)`` compares greater than any
    ``(False, real_date)``.
    """
    return (
        int(authority_tier),
        (asserted_at is None, asserted_at or date.max),
        claim_id,
    )


def attach_to_cluster(
    conn,
    *,
    claim_row: dict,
    tolerance: dict,
    fold: bool = False,
    intervals: bool = False,
    canon: bool = False,
) -> UUID | None:
    """Upsert the claim's cluster and return its ``cluster_id`` (``None`` for text claims).

    ``claim_row`` must carry ``entity_id``, ``attribute_id``, ``value_type``, ``value_raw``,
    ``value_norm``, ``modality``, ``polarity``, ``authority_tier``, ``asserted_at``
    (date|None) and ``claim_id``. ``value_raw`` is REQUIRED (Part A / M3: ``norm_key`` recomputes
    the pass-stable quantity/date key from it); a caller omitting it fails loud (``KeyError``)
    rather than silently declustering. ``member_count`` is bumped by one (the caller only
    invokes this for a freshly-inserted claim); the primary is re-selected when the new claim
    dominates the current primary under the pinned ordering.

    ``fold`` (session 27): threads ``[resolution].polarity_fold_enabled`` into ``norm_key``
    — the eff_polarity identity fold, default off (byte-identical keys).

    ``intervals`` (OI-147): threads ``[contradiction] interval_compare_enabled`` into
    ``norm_key`` — the range/interval key part, default off (byte-identical keys). Threaded
    for the OI-204 reason: an unthreaded identity flag fragments clusters across vintages.

    ``canon`` (OI-487 lane Q2): threads ``[claims].value_canon_enabled`` — identifier keys by
    their standard; default off (byte-identical keys). Threaded wherever ``intervals`` is.

    ``claim_row["language"]`` (FA-27, lane H-VERSION; REQUIRED, ``None`` allowed): the claim's language, read by
    ``norm_key``'s date arm only (a Farsi Jalali date keys on :mod:`km.claims.jalali`); ``None`` or not ``fa`` =
    byte-identical keys. A missing key raises ``KeyError`` (a forgotten language would silently key on the model).
    """
    nk = norm_key(
        claim_row["value_type"],
        claim_row["value_norm"],
        tolerance,
        claim_row["modality"],
        claim_row["polarity"],
        value_raw=claim_row["value_raw"],
        fold=fold,
        intervals=intervals,
        canon=canon,
        # FA-27 wiring (lane H-VERSION): the claim's language keys a Farsi Jalali date on the converter. REQUIRED
        # (review m1): a caller that forgets it fails loud (KeyError), as value_raw does (M3); an explicit None keys
        # exactly as before. Callers: resolve's insert, merge's relink.
        language=claim_row["language"],
    )
    if nk is None:
        return None

    row = conn.execute(
        text(
            "INSERT INTO km.clusters "
            "  (entity_id, attribute_id, norm_key, primary_claim_id, member_count) "
            "VALUES (:e, :a, :nk, :cid, 1) "
            "ON CONFLICT (entity_id, attribute_id, norm_key) DO UPDATE "
            "  SET member_count = km.clusters.member_count + 1 "
            "RETURNING cluster_id, primary_claim_id, (xmax = 0) AS inserted"
        ),
        {
            "e": claim_row["entity_id"],
            "a": claim_row["attribute_id"],
            "nk": nk,
            "cid": claim_row["claim_id"],
        },
    ).one()
    cluster_id = row.cluster_id
    if row.inserted:
        # Fresh cluster: the new claim IS the primary (set in VALUES above).
        return cluster_id

    new_key = _primary_sort_key(
        claim_row["authority_tier"], claim_row["asserted_at"], claim_row["claim_id"]
    )
    cur_key: tuple | None = None
    if row.primary_claim_id is not None:
        p = conn.execute(
            text("SELECT authority_tier, asserted_at, claim_id FROM km.claims WHERE claim_id = :c"),
            {"c": row.primary_claim_id},
        ).first()
        if p is not None:
            cur_key = _primary_sort_key(p.authority_tier, p.asserted_at, p.claim_id)

    if cur_key is None or new_key < cur_key:
        conn.execute(
            text("UPDATE km.clusters SET primary_claim_id = :c WHERE cluster_id = :cid"),
            {"c": claim_row["claim_id"], "cid": cluster_id},
        )
    return cluster_id


def recompute_cluster(conn, cluster_id: UUID) -> None:
    """M30: recompute ``member_count`` + primary from the live, visible claim set (tombstone-safe)."""
    visible = hide_predicate("c")
    member_count = conn.execute(
        text(f"SELECT count(*) FROM km.claims c WHERE c.cluster_id = :c AND {visible}"),
        {"c": cluster_id},
    ).scalar_one()
    primary = conn.execute(
        text(
            f"SELECT c.claim_id FROM km.claims c WHERE c.cluster_id = :c AND {visible} "
            "ORDER BY c.authority_tier ASC, c.asserted_at ASC NULLS LAST, c.claim_id ASC LIMIT 1"
        ),
        {"c": cluster_id},
    ).scalar()
    conn.execute(
        text(
            "UPDATE km.clusters SET member_count = :m, primary_claim_id = :p WHERE cluster_id = :c"
        ),
        {"m": member_count, "p": primary, "c": cluster_id},
    )
