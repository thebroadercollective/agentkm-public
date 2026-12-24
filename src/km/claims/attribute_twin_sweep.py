"""Nightly ATTRIBUTE twin-sweep (OI-130) — the attribute-registry sibling of `twin_sweep.py`.

`attribute_twin_sweep(conn, cfg)` turns the two OI-72 discovery arms into `attribute_merge`
review items so a human adjudicates duplicate attributes through the audited
`/admin/review` decide path instead of an operator reading a report and typing
`km attributes merge`. Nothing is merged here: the sweep only FILES candidates
(invariant 3 — humans adjudicate; the accepted merge is audited and reversible via
`km attributes unmerge --audit-id`).

Two arms, both from `km.claims.attribute_merge`:

  * **trigram** (`find_attribute_twins`) — same-`value_type` pairs at pg_trgm
    `similarity >= min_similarity` that ALREADY share ≥ `shared_entities` entity through
    non-superseded, non-advisory claims. Its winner side is `attribute_id`-ordered, i.e.
    ARBITRARY (`direction='arbitrary_id_order'`) — the reviewer inverts it with
    `swap_winner` when the other name should survive.
  * **translation** (`find_attribute_twins_by_translation`, config-gated) — the
    cross-lingual arm keyed by the shipped RU/EN dictionary, because trigram similarity
    across scripts is structurally 0. Its winner is always the English row (language policy,
    `direction='language_policy_en_winner'`).

**The OI-172 screen is a FILING GATE here, not an annotation.** Raw discovery output puts
FALSE MERGES AT THE TOP: `объём стока за 30 дней (вероятность 0,1%)` vs `… (вероятность
1,0%)` scores **1.000** because surface similarity is blind to the one token carrying the
semantics. Both finders are called with `screen=True` and a `vetoed` row is NEVER filed —
a queue seeded with digit-swap pairs at similarity 1.000 trains a reviewer to accept, which
is precisely the false-merge mode invariant 4 says to tune to zero. `REVIEW-CAREFULLY` rows
ARE filed (they are the judgement calls the queue exists for) and carry their flags in the
ref. Skipped vetoes are counted in the audit row, never dropped silently (OI-29).

Dedupe is by PAIR in EITHER ordering across items of ANY status — the `twin_sweep`
`_EXISTING_ITEM_SQL` precedent and its W4-3 rationale: matching only `status='open'` would
re-file every REJECTED pair on every nightly run, so a human rejection would never stick.
The consequence is the same **slot burn** the entity sweep carries and the systemd README
warns about: a pair filed on partial data permanently occupies its slot and is never
re-filed with better data. That is why the timer ships DISABLED with an ENABLE-AT-EXIT note
and the first run is a manual `km attribute-twin-sweep` after the queue drains.

Every run writes one `attribute_twin_sweep.run` audit row with `pairs_examined`,
`vetoed_skipped`, `items_created`, `capped` and the thresholds it used. Returns the count
created. `impact` = the screened similarity (the queue orders `impact DESC`).
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

from sqlalchemy import text

from km.claims.attribute_merge import (
    find_attribute_twins,
    find_attribute_twins_by_translation,
)
from km.claims.review_refs import (
    DIRECTION_ARBITRARY,
    DIRECTION_EN_WINNER,
    build_attribute_merge_ref,
)
from km.common.config import cfg_value

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

log = logging.getLogger(__name__)

#: An `attribute_merge` review item of ANY status already covering this pair, in EITHER
#: ordering (the winner side is a proposal, and a human may have accepted the inverse).
#: ANY status, not just 'open': W4-3 — a rejected pair stays decided, and an already-merged
#: pair must not be re-offered. Humans can still merge manually via `km attributes merge`.
#:
#: FORWARD HOOK (session-39 Package 2, 2d site 4 — PINNED as-is by
#: `tests/unit/claims/test_dedupe_site_pins.py`): the any-status match is correct only while
#: every close on `attribute_merge` is a HUMAN one. The moment a machine-close plane reaches
#: this kind, this site and `resolve._EXISTING_ATTR_MERGE_ITEM_SQL` (site 3) need the SAME
#: treatment site 1 got — machine closes exempt, under a cooldown + evidence-moved refile
#: condition (`km.claims.twin_sweep._EXISTING_ITEM_SQL`). Not built now, deliberately.
_EXISTING_ITEM_SQL = text(
    """
    SELECT 1 FROM km.review_items
    WHERE kind = 'attribute_merge'
      AND (
        (ref->>'winner_attribute_id' = :a AND ref->>'loser_attribute_id' = :b)
        OR (ref->>'winner_attribute_id' = :b AND ref->>'loser_attribute_id' = :a)
      )
    LIMIT 1
    """
)

_INSERT_ITEM_SQL = text(
    "INSERT INTO km.review_items (kind, ref, impact) "
    "VALUES ('attribute_merge', CAST(:r AS jsonb), :imp)"
)


def _candidate_rows(conn: Connection, cfg: dict) -> tuple[list[dict], bool]:
    """Both arms' SCREENED rows, trigram first, plus whether the translation arm ran."""
    min_similarity = float(cfg_value(cfg, "resolution.attribute_twin_sweep_min_similarity", 0.9))
    shared = int(cfg_value(cfg, "resolution.attribute_twin_sweep_shared_entities", 1))
    candidate_limit = int(cfg_value(cfg, "resolution.attribute_twin_sweep_candidate_limit", 500))
    cross_lingual = bool(cfg_value(cfg, "resolution.attribute_twin_sweep_cross_lingual", True))

    rows: list[dict] = [
        {**r, "arm": "trigram", "direction": DIRECTION_ARBITRARY}
        for r in find_attribute_twins(
            conn,
            min_similarity=min_similarity,
            shared_entities=shared,
            limit=candidate_limit,
            screen=True,
        )
    ]
    if cross_lingual:
        rows += [
            {**r, "arm": "translation", "direction": DIRECTION_EN_WINNER}
            for r in find_attribute_twins_by_translation(
                conn,
                shared_entities=shared,
                limit=candidate_limit,
                screen=True,
            )
        ]
    return rows, cross_lingual


def attribute_twin_sweep(conn: Connection, cfg: dict) -> int:
    """File `attribute_merge` review items for screened duplicate-attribute candidates.

    Runs entirely in the CALLER's transaction (the `km attribute-twin-sweep` CLI opens one),
    so the items and the audit row commit together or not at all.
    """
    max_items = int(cfg_value(cfg, "resolution.attribute_twin_sweep_max_items_per_run", 200))

    rows, cross_lingual = _candidate_rows(conn, cfg)

    # Highest similarity first across BOTH arms, so the per-run cap keeps the strongest
    # candidates rather than whichever arm happened to run first.
    rows.sort(key=lambda r: (-float(r.get("sim") or 0.0), str(r.get("name1") or "")))

    created = 0
    vetoed_skipped = 0
    capped = False
    for row in rows:
        # FILING GATE (OI-172), applied before the cap so a run of vetoes can never
        # consume the budget: a vetoed pair is not a candidate at all.
        if row.get("vetoed"):
            vetoed_skipped += 1
            continue
        if created >= max_items:
            capped = True
            break
        winner, loser = str(row["a1"]), str(row["a2"])
        if conn.execute(_EXISTING_ITEM_SQL, {"a": winner, "b": loser}).first() is not None:
            continue
        similarity = float(row["sim"]) if row.get("sim") is not None else None
        ref = build_attribute_merge_ref(
            producer="attribute_twin_sweep",
            winner_attribute_id=winner,
            loser_attribute_id=loser,
            winner_name=row["name1"],
            loser_name=row["name2"],
            arm=row["arm"],
            direction=row["direction"],
            similarity=similarity,
            shared_entities=row.get("shared_entities"),
            value_type=row.get("value_type"),
            value_type_loser=row.get("value_type_loser"),
            tier=row.get("tier"),
            veto_reasons=row.get("veto_reasons") or [],
            review_flags=row.get("review_flags") or [],
            screen_detail=row.get("screen_detail"),
            evidence=(
                {"seed_ru": row["seed_ru"], "seed_en": row["seed_en"]}
                if row.get("seed_en") is not None
                else None
            ),
        )
        conn.execute(
            _INSERT_ITEM_SQL,
            {"r": json.dumps(ref, allow_nan=False), "imp": ref["similarity"] or 0.0},
        )
        created += 1

    conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref) "
            "VALUES ('attribute_twin_sweep', 'attribute_twin_sweep.run', CAST(:ref AS jsonb))"
        ),
        {
            "ref": json.dumps(
                {
                    "pairs_examined": len(rows),
                    "vetoed_skipped": vetoed_skipped,
                    "items_created": created,
                    "capped": capped,
                    "cross_lingual": cross_lingual,
                    "min_similarity": float(
                        cfg_value(cfg, "resolution.attribute_twin_sweep_min_similarity", 0.9)
                    ),
                    "shared_entities": int(
                        cfg_value(cfg, "resolution.attribute_twin_sweep_shared_entities", 1)
                    ),
                    "max_items_per_run": max_items,
                }
            )
        },
    )
    return created
