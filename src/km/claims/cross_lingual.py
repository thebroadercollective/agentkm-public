"""Cross-lingual coverage telemetry (OI-71).

`cross_lingual_report(conn)` runs six read-only queries and persists ONE `cross_lingual.report`
audit row carrying the numbers that make the walk's silent cross-lingual zero a MEASURED value:

  * ``ru_en_entity_attribute_pairs``     — (entity, attribute) pairs with both an RU and an EN
    claim. This is the population the tension engine could fire a cross-lingual tension on; it was
    0 on the crawl DB and there was no metric anywhere that said so.
  * ``cross_doc_entity_attribute_pairs`` — (entity, attribute) pairs spanning >1 document
    (cross-document contradiction is structurally impossible while this is 0, regardless of
    language — the STRONGER statement, OI-71 §7).
  * ``entities_in_multiple_docs``        — claim-bearing entities appearing in >1 document.
  * ``duplicate_canonical_name_groups``  — casefold(canonical_name) groups covering >1 entity
    (the mono-lingual fragmentation that compounds ~11× at walk scale).
  * ``cross_script_merge_candidates_open`` — open `entity_merge` review items filed by twin_sweep.
  * ``twin_sweep_last_run_at``           — timestamp of the most recent `twin_sweep.run`, or None.

This is the OI-29 discoverability lever: a silent zero becomes a persisted, queryable, time-series
number. Run it immediately before the walk starts and immediately after it drains, then diff.
Model-free; read-only except the single audit INSERT. Idempotent re-run APPENDS a row (a time
series, never an upsert).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from sqlalchemy import text

from km.graph.contract.fragments import standing_predicate

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

# (entity, attribute) pairs whose live claims carry BOTH an 'ru' and an 'en' claim.
_RU_EN_PAIRS_SQL = text(
    """
    SELECT count(*) FROM (
      SELECT entity_id, attribute_id
      FROM km.claims
      WHERE superseded_by IS NULL AND entity_id IS NOT NULL AND attribute_id IS NOT NULL
      GROUP BY entity_id, attribute_id
      HAVING count(*) FILTER (WHERE language = 'ru') > 0
         AND count(*) FILTER (WHERE language = 'en') > 0
    ) x
    """
)

# (entity, attribute) pairs whose live claims span more than one document.
_CROSS_DOC_PAIRS_SQL = text(
    """
    SELECT count(*) FROM (
      SELECT entity_id, attribute_id
      FROM km.claims
      WHERE superseded_by IS NULL AND entity_id IS NOT NULL AND attribute_id IS NOT NULL
      GROUP BY entity_id, attribute_id
      HAVING count(DISTINCT doc_id) > 1
    ) x
    """
)

# claim-bearing entities that appear in more than one document.
_ENTITIES_MULTI_DOC_SQL = text(
    """
    SELECT count(*) FROM (
      SELECT entity_id
      FROM km.claims
      WHERE superseded_by IS NULL AND entity_id IS NOT NULL
      GROUP BY entity_id
      HAVING count(DISTINCT doc_id) > 1
    ) x
    """
)

# casefold(canonical_name) groups that cover more than one (non-merged) entity.
_DUP_NAME_GROUPS_SQL = text(
    f"""
    SELECT count(*) FROM (
      SELECT lower(e.canonical_name)
      FROM km.entities e
      WHERE e.status <> 'merged' AND {standing_predicate("e")}
      GROUP BY lower(e.canonical_name)
      HAVING count(*) > 1
    ) x
    """
)

# open entity_merge review items filed by the twin-sweep (the designed cross-script sink).
_TWIN_CANDIDATES_OPEN_SQL = text(
    """
    SELECT count(*) FROM km.review_items
    WHERE kind = 'entity_merge' AND status = 'open'
      AND ref->>'source' = 'twin_sweep'
    """
)

_TWIN_LAST_RUN_SQL = text("SELECT max(ts) FROM km.audit_log WHERE action = 'twin_sweep.run'")


def cross_lingual_report(conn: Connection) -> dict:
    """Compute the six coverage numbers, persist a `cross_lingual.report` audit row, and return
    the numbers as a dict. Runs on the caller's connection/transaction (one audit INSERT)."""
    last_run = conn.execute(_TWIN_LAST_RUN_SQL).scalar()
    report = {
        "ru_en_entity_attribute_pairs": int(conn.execute(_RU_EN_PAIRS_SQL).scalar_one()),
        "cross_doc_entity_attribute_pairs": int(conn.execute(_CROSS_DOC_PAIRS_SQL).scalar_one()),
        "entities_in_multiple_docs": int(conn.execute(_ENTITIES_MULTI_DOC_SQL).scalar_one()),
        "duplicate_canonical_name_groups": int(conn.execute(_DUP_NAME_GROUPS_SQL).scalar_one()),
        "cross_script_merge_candidates_open": int(
            conn.execute(_TWIN_CANDIDATES_OPEN_SQL).scalar_one()
        ),
        "twin_sweep_last_run_at": last_run.isoformat() if last_run is not None else None,
    }
    conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref) "
            "VALUES ('cross_lingual_report', 'cross_lingual.report', CAST(:ref AS jsonb))"
        ),
        {"ref": json.dumps(report)},
    )
    return report
