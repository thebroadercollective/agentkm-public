"""Nightly entity twin-sweep (Wave 4 Task 11; FR-K3).

`twin_sweep(conn, cfg)` finds probable duplicate entities that the online resolver missed
because they never share a surface — the classic RU/EN cross-script twin (`Задвижка` vs
`Gate valve`, one description-embedding apart, zero shared aliases). It is an ANN self-join
over `entities.description_embedding`, filtered to pairs that are:

  * cosine ≥ `resolution.twin_sweep_cosine` (kept at 0.86 — NOT tunable downward, OI-71);
  * zero alias overlap — no shared casefold alias, `alias_translit` (GOST) or
    `alias_translit_en` (BGN/PCGN);
  * **different SCRIPT** — one side has a Cyrillic alias and the other does not.

OI-71 correction: the old predicate compared majority *language* (the per-entity mode of
`entity_aliases.language`), but alias `language` is the DOCUMENT language, so two entities
from the same RU document both read `ru` and the RU-alias/EN-alias twin (`plagin Shockwave`
vs `Shockwave`, both `ru`) was silently filtered out. A SCRIPT-difference predicate
(`bool_or(alias ~ '[А-Яа-яЁё]')` differs) is what the design's own Risk-3 "cross-script
twin" wording meant. The sweep also now includes `provisional` entities (the middle band
mints exactly the likeliest twins) and excludes empty-description entities (their embeddings
collapse to cos≈1.0 against unrelated entities), gated on `twin_sweep_require_description`.

Each surviving pair becomes an `entity_merge` review item (`source='twin_sweep'`,
`score=cos`) UNLESS an entity_merge item of ANY status already covers the pair (either
ordering) — so re-running the sweep is idempotent and a rejected pair stays rejected.
`twin_sweep_max_items_per_run` caps creation. Returns the count of items created. The `km
twin-sweep` CLI (systemd `km-twin-sweep.timer`) calls this directly; every run is audited
`twin_sweep.run` with `pairs_examined`, `items_created`, `excluded_empty_description` and
`capped`.

OI-482 (session 117): the LATERAL's distance-ordered `LIMIT 5` is served by the approximate
`entities_desc_hnsw` index. Two starvation classes are closed here: (1) FILTERED or dead DISTINCT
neighbours (merged entities, deleted rows) filling the ef window — the sweep runs under
`hnsw.iterative_scan = strict_order` (a code constant: correctness, ranking-preserving); (2) dead
SAME-VECTOR versions (non-HOT `claim_count` updates) — no scan setting rescues these, only
VACUUM does, so the CLI runs :func:`vacuum_entities_before_sweep` on an AUTOCOMMIT connection
BEFORE the sweep's transaction and the outcome is recorded in the `twin_sweep.run` audit ref.
"""

from __future__ import annotations

import json
import logging
import time
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from km.claims.fa_key import ARABIC_LETTER_CLASS
from km.common.config import cfg_value
from km.graph.contract.fragments import standing_predicate

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

log = logging.getLogger(__name__)

# ANN self-join with the alias-overlap + SCRIPT-difference filters applied in SQL (OI-71).
# Farsi FA-B4 (session 141b): the script test is Arabic-aware — a pair differs in script when it
# differs on the Cyrillic OR the Arabic flag (`{arabic_class}` is generated from
# km.common.fa_fold's letter set; literal characters, a UTF8 database). With no Arabic-script alias
# in the store every `ara` is false and the predicate is the old `sl.cyr <> sr.cyr` exactly.
# The LATERAL keeps each entity's top-5 nearest neighbours in EITHER direction (the old
# `b.entity_id > a.entity_id` predicate was an HNSW index-scan POST-filter that silently
# truncated the neighbour set); the symmetric pair is deduped afterwards with least()/greatest()
# + max(cos) in the GROUP BY. `{desc_filter_a}` / `{desc_filter_b}` inject the description<>''
# guard only when `twin_sweep_require_description` is true.
_SWEEP_SQL_TMPL = (
    """
    WITH script AS (
      SELECT entity_id, bool_or(alias ~ '[А-Яа-яЁё]') AS cyr,
             bool_or(alias ~ '[{arabic_class}]') AS ara
      FROM km.entity_aliases GROUP BY entity_id
    ),
    pairs AS (
      SELECT least(a.entity_id, t.entity_id) AS left_id,
             greatest(a.entity_id, t.entity_id) AS right_id,
             max(t.cos) AS cos
      FROM km.entities a,
      LATERAL (
        SELECT b.entity_id,
               1 - (a.description_embedding <=> b.description_embedding) AS cos
        FROM km.entities b
        WHERE b.entity_id <> a.entity_id AND b.status IN ('active', 'provisional')
          AND b.description_embedding IS NOT NULL AND """
    + standing_predicate("b")
    + """
          {desc_filter_b}
        ORDER BY a.description_embedding <=> b.description_embedding
        LIMIT 5
      ) t
      WHERE a.status IN ('active', 'provisional') AND a.description_embedding IS NOT NULL
        AND """
    + standing_predicate("a")
    + """
        {desc_filter_a}
        AND t.cos >= :twin_cosine
      GROUP BY least(a.entity_id, t.entity_id), greatest(a.entity_id, t.entity_id)
    )
    SELECT p.left_id, p.right_id, p.cos
    FROM pairs p
    JOIN script sl ON sl.entity_id = p.left_id
    JOIN script sr ON sr.entity_id = p.right_id
    WHERE (sl.cyr <> sr.cyr OR sl.ara <> sr.ara)
      AND NOT EXISTS (
        SELECT 1 FROM km.entity_aliases xa
        JOIN km.entity_aliases xb
          ON lower(xa.alias) = lower(xb.alias)
          OR (xa.alias_translit IS NOT NULL AND xb.alias_translit IS NOT NULL
              AND lower(xa.alias_translit) = lower(xb.alias_translit))
          -- cross alias<->translit (T11-DA-5): translit exists precisely to bridge scripts,
          -- so a shared romanized surface (RU alias 'Задвижка'/translit 'Zadvizhka' vs an
          -- EN Latin alias 'Zadvizhka') IS an overlap and must not read as a twin.
          OR (xa.alias_translit IS NOT NULL AND lower(xa.alias_translit) = lower(xb.alias))
          OR (xb.alias_translit IS NOT NULL AND lower(xa.alias) = lower(xb.alias_translit))
          -- OI-71: the BGN/PCGN romanization column is a bridge too, so a shared alias_translit_en
          -- (or alias_translit_en<->alias) is likewise an overlap, not a twin (extends T11-DA-5).
          OR (xa.alias_translit_en IS NOT NULL AND xb.alias_translit_en IS NOT NULL
              AND lower(xa.alias_translit_en) = lower(xb.alias_translit_en))
          OR (xa.alias_translit_en IS NOT NULL AND lower(xa.alias_translit_en) = lower(xb.alias))
          OR (xb.alias_translit_en IS NOT NULL AND lower(xa.alias) = lower(xb.alias_translit_en))
          -- Farsi FA-B4 (migration 0070): the Persian romanisation is a bridge too.
          OR (xa.alias_translit_fa IS NOT NULL AND lower(xa.alias_translit_fa) = lower(xb.alias))
          OR (xb.alias_translit_fa IS NOT NULL AND lower(xa.alias) = lower(xb.alias_translit_fa))
        WHERE xa.entity_id = p.left_id AND xb.entity_id = p.right_id
      )
    ORDER BY p.cos DESC, p.left_id, p.right_id
"""
)


def _sweep_sql(require_description: bool):
    frag_a = "AND a.description <> ''" if require_description else ""
    frag_b = "AND b.description <> ''" if require_description else ""
    return text(
        _SWEEP_SQL_TMPL.format(
            desc_filter_a=frag_a, desc_filter_b=frag_b, arabic_class=ARABIC_LETTER_CLASS
        )
    )


# A numeric-safe float extraction from a jsonb text value: a junk / empty / non-numeric
# payload degrades to NULL instead of raising a cast error mid-sweep (session-39 AM-4/A-1).
_NUMERIC_RE = r"^[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?$"


# An entity_merge review item already covering this pair (either ordering) blocks filing —
# EXCEPT a machine close whose refile condition is met.
#
# W4-3 (wave gate): matching only status='open' re-filed every REJECTED false twin on every
# nightly sweep — a HUMAN-DECIDED pair stays decided, permanently: this predicate blocks the
# sweep from ever re-filing it, and there is NO "entities admin surface" for merging a pair by
# hand (an earlier version of this comment claimed one; it does not exist). Merges are created
# ONLY by a human accepting an entity_merge review item, and the reversal path is the unmerge
# tooling — docs/runbooks/entity-merge.md.
#
# Session 39 / Package 2, 2d site 1 (MF-5): an any-status predicate ALSO let a MACHINE close
# (`status='auto_resolved'` + `decided_by LIKE 'system:%'`) burn the pair's sweep slot forever,
# which becomes the dominant failure mode once an adjudication plane closes at scale. Machine
# closes are therefore exempt — but only under an explicit REFILE CONDITION, never on a nightly
# cycle:
#   * cooldown elapsed  — decided_at older than `cooldown_days`. NULL-safe and fail-CLOSED in the
#     STRICT sense (orchestrator ruling at merge, tightening AM-4's COALESCE wording): a
#     system-closed row with no decided_at blocks INDEFINITELY — created_at is the item's FILE
#     time, which may long predate the close, so falling back to it could refile immediately.
#   * AND the evidence moved — |live cosine - baseline| >= `cos_delta`, where the baseline is the
#     close decision's evidence snapshot (`decision->'evidence'->>'cosine'`, the interface Package
#     4's closer writes), else the item's file-time `ref->>'score'`, else 0.0.
# The CONJUNCTION is what bounds the refile<->re-close cycle: a stable pair's description
# embeddings do not move, so |delta| = 0 and the closed row blocks INDEFINITELY. Named accepted
# limitation: new claims WITHOUT a description/embedding change do not re-trigger the sweep — the
# standing adjudication plane and campaign re-encounters are that recall channel.
_EXISTING_ITEM_SQL = text(
    f"""
    SELECT 1 FROM km.review_items
    WHERE kind = 'entity_merge'
      AND (
        (ref->>'left_entity_id' = :a AND ref->>'right_entity_id' = :b)
        OR (ref->>'left_entity_id' = :b AND ref->>'right_entity_id' = :a)
      )
      AND NOT (
        status = 'auto_resolved'
        AND decided_by LIKE 'system:%'
        AND decided_at IS NOT NULL
        AND decided_at
            < now() - make_interval(days => CAST(:cooldown_days AS int))
        AND abs(
              CAST(:cos AS float8)
              - COALESCE(
                  CASE WHEN decision->'evidence'->>'cosine' ~ '{_NUMERIC_RE}'
                       THEN (decision->'evidence'->>'cosine')::float8 END,
                  CASE WHEN ref->>'score' ~ '{_NUMERIC_RE}'
                       THEN (ref->>'score')::float8 END,
                  0.0)
            ) >= CAST(:cos_delta AS float8)
      )
    LIMIT 1
    """
)


#: A prior `system:%` machine close on this pair (either ordering) — telemetry only: it counts
#: how many of a run's CREATED items are refiles of a machine-closed pair.
_PRIOR_SYSTEM_CLOSE_SQL = text(
    """
    SELECT 1 FROM km.review_items
    WHERE kind = 'entity_merge'
      AND status = 'auto_resolved'
      AND decided_by LIKE 'system:%'
      AND (
        (ref->>'left_entity_id' = :a AND ref->>'right_entity_id' = :b)
        OR (ref->>'left_entity_id' = :b AND ref->>'right_entity_id' = :a)
      )
    LIMIT 1
    """
)


#: OI-482: the iterative-scan mode every twin-sweep ANN statement runs under. A code constant, not a lever: it changes
#: nothing on a graph with no filtered/dead rows in the ef window and preserves distance order (lane HNSW probe p01).
TWIN_SWEEP_ITERATIVE_SCAN = "strict_order"


def _vacuum_step(c: Any) -> dict[str, Any]:
    """Run the pre-sweep `VACUUM km.entities` on an AUTOCOMMIT connection `c`; return its outcome (never raises).

    A non-owner VACUUM is a server WARNING and a silent no-op, so privilege is PRE-CHECKED and a missing one is a
    named skip; a zero dead-tuple count skips the (index-pass) cost. Outcome keys: status (ok|skipped|failed), reason,
    n_dead_tup_before, n_dead_tup_after, ms.
    """
    out: dict[str, Any] = {
        "status": "skipped",
        "reason": None,
        "n_dead_tup_before": None,
        "n_dead_tup_after": None,
        "ms": None,
    }
    dead_sql = text(
        "SELECT n_dead_tup FROM pg_stat_user_tables WHERE relid = 'km.entities'::regclass"
    )
    try:
        allowed = bool(
            c.execute(text("SELECT has_table_privilege('km.entities', 'MAINTAIN')")).scalar_one()
        )
        if not allowed:
            out["reason"] = "no_privilege"
            return out
        before = int(c.execute(dead_sql).scalar_one())
        out["n_dead_tup_before"] = before
        if before == 0:
            out["reason"] = "no_dead_tuples"
            return out
        t0 = time.perf_counter()
        c.execute(text("VACUUM km.entities"))
        out["ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
        c.execute(text("SELECT pg_stat_clear_snapshot()"))
        out["n_dead_tup_after"] = int(c.execute(dead_sql).scalar_one())
        out["status"] = "ok"
    except Exception as e:  # noqa: BLE001 — the sweep must still run; the failure is recorded, not raised
        log.warning("twin-sweep pre-VACUUM failed: %s", e)
        out["status"] = "failed"
        out["reason"] = type(e).__name__
    return out


def vacuum_entities_before_sweep(engine: Any) -> dict[str, Any]:
    """OI-482: VACUUM km.entities on an AUTOCOMMIT connection (VACUUM refuses inside a transaction block).

    Repairs the dead same-vector HNSW entries that no scan setting can see past. Called by the `km twin-sweep` CLI
    BEFORE it opens the sweep's transaction; its outcome goes into the `twin_sweep.run` audit ref (key ``vacuum``).
    """
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
            return _vacuum_step(c)
    except Exception as e:  # noqa: BLE001 — connection-level failure: record it, let the sweep run
        log.warning("twin-sweep pre-VACUUM could not connect: %s", e)
        return {
            "status": "failed",
            "reason": type(e).__name__,
            "n_dead_tup_before": None,
            "n_dead_tup_after": None,
            "ms": None,
        }


def twin_sweep(conn: Connection, cfg: dict, *, vacuum: dict[str, Any] | None = None) -> int:
    """Create `entity_merge` review items for cross-script twins; return the count created.

    ``vacuum`` is the pre-sweep VACUUM outcome (:func:`vacuum_entities_before_sweep`), recorded verbatim in the
    `twin_sweep.run` audit ref; None (callers that did not run it) is recorded as null.
    """
    # OI-482: SET LOCAL for this transaction — the LATERAL ANN below must scan past filtered/dead entries.
    conn.execute(
        text("SELECT set_config('hnsw.iterative_scan', :v, true)"), {"v": TWIN_SWEEP_ITERATIVE_SCAN}
    )
    # twin_sweep_cosine STAYS 0.86 — do NOT parameterize it downward. Measured (OI-71): the false
    # pair `pravyj bereg`↔`Russian troops` scores 0.608, ABOVE the true pair
    # `Zelenskij`↔`Zelenskiy` at 0.566 — the embedding axis has NEGATIVE separability for RU↔EN
    # twins, so lowering the threshold buys noise faster than signal.
    twin_cosine = float(cfg_value(cfg, "resolution.twin_sweep_cosine"))
    require_description = bool(cfg_value(cfg, "resolution.twin_sweep_require_description", True))
    max_items = int(cfg_value(cfg, "resolution.twin_sweep_max_items_per_run", 500))
    # 2d site 1 refile condition (see _EXISTING_ITEM_SQL). Code defaults MUST match km.toml.
    refile_cooldown_days = int(cfg_value(cfg, "resolution.twin_sweep_refile_cooldown_days", 14))
    refile_cos_delta = float(cfg_value(cfg, "resolution.twin_sweep_refile_cos_delta", 0.02))

    pairs = (
        conn.execute(_sweep_sql(require_description), {"twin_cosine": twin_cosine}).mappings().all()
    )

    # telemetry: how many embeddable entities the description<>'' guard removes from candidacy.
    excluded_empty_description = 0
    if require_description:
        excluded_empty_description = int(
            conn.execute(
                text(
                    "SELECT count(*) FROM km.entities e "
                    "WHERE e.description = '' AND e.description_embedding IS NOT NULL "
                    f"AND e.status IN ('active', 'provisional') AND {standing_predicate('e')}"
                )
            ).scalar_one()
        )

    created = 0
    capped = False
    system_closed_refiled = 0
    for p in pairs:
        if created >= max_items:
            capped = True
            break
        left, right = str(p["left_id"]), str(p["right_id"])
        cos = float(p["cos"])
        exists = conn.execute(
            _EXISTING_ITEM_SQL,
            {
                "a": left,
                "b": right,
                "cos": cos,
                "cooldown_days": refile_cooldown_days,
                "cos_delta": refile_cos_delta,
            },
        ).first()
        if exists is not None:
            continue
        # One extra existence probe per CREATED item (<= max_items/run): telemetry separating
        # first-time files from refiles of a machine-closed pair.
        if conn.execute(_PRIOR_SYSTEM_CLOSE_SQL, {"a": left, "b": right}).first() is not None:
            system_closed_refiled += 1
        ref = {
            "source": "twin_sweep",
            "left_entity_id": left,
            "right_entity_id": right,
            "surface": None,
            "score": float(p["cos"]),
            "evidence": None,
        }
        conn.execute(
            text(
                "INSERT INTO km.review_items (kind, ref, impact) "
                "VALUES ('entity_merge', CAST(:r AS jsonb), :imp)"
            ),
            {"r": json.dumps(ref), "imp": float(p["cos"])},
        )
        created += 1

    conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref) "
            "VALUES ('twin_sweep', 'twin_sweep.run', CAST(:ref AS jsonb))"
        ),
        {
            "ref": json.dumps(
                {
                    "pairs_examined": len(pairs),
                    "items_created": created,
                    "excluded_empty_description": excluded_empty_description,
                    "require_description": require_description,
                    "max_items_per_run": max_items,
                    "capped": capped,
                    # 2d site 1 deploy marker — written UNCONDITIONALLY (even on a zero-pair
                    # run) so a post-restart `km twin-sweep` proves the new code is loaded.
                    "refile_policy": {
                        "cooldown_days": refile_cooldown_days,
                        "cos_delta": refile_cos_delta,
                    },
                    "system_closed_refiled": system_closed_refiled,
                    # OI-482: the pre-sweep VACUUM's outcome (null when the caller did not run it).
                    "vacuum": vacuum,
                }
            )
        },
    )
    return created
