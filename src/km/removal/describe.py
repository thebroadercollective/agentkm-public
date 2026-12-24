"""The description of a thing that outlives a removed document (R-147-193).

``km.entities.description`` is the quote the thing was minted from, and ``description_embedding`` is made of it; both are
read when a question is answered. The mint's own audit row names the document (``ref.doc_id``), and a detach copies the
text to the row it makes. In the removal's transaction (:func:`describe_again`, called by the page rule, after the
document's rows are gone; both planes) both columns are cleared on every row one of these documents gave a description,
merged and retired rows included, and a row that stands takes the quote of a remaining fact, else of a remaining relation,
cut as a mint cuts it. Its audit row names the new document, so that document's own removal finds it.

No path filled a missing vector: the page stage, which the removal queues, does it for these rows only."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Sequence

from sqlalchemy import Connection, text

from km.claims.entity_lint import clean_surface
from km.graph.contract.fragments import hide_predicate, standing_predicate

DESCRIBED = (
    "entity.describe_again"  # the audit action of a description taken from a remaining document
)
#: The audit actions that name the document a description came from ('concepts.seed': relate's, an admin's has no doc_id).
_ORIGINS = (
    "resolver.mint",
    "resolver.mint_provisional",
    "relate.mint",
    "relate.mint_provisional",
    "concepts.seed",
    DESCRIBED,
)
_LIVE = f"e.status <> 'merged' AND e.merged_into IS NULL AND {standing_predicate('e')}"

_DESCRIBED_BY_SQL = text(
    "WITH RECURSIVE a AS MATERIALIZED (SELECT action, ref FROM km.audit_log"
    " WHERE action = 'entity.detach' OR (action = ANY(:origins) AND ref ->> 'doc_id' = ANY(CAST(:docs AS text[])))),"
    " got AS (SELECT ref ->> 'entity_id' AS id FROM a WHERE action <> 'entity.detach'"
    " UNION SELECT a.ref ->> 'new_entity_id' FROM a JOIN got ON a.ref ->> 'entity_id' = got.id"
    " WHERE a.action = 'entity.detach')"
    " SELECT e.entity_id FROM km.entities e JOIN got ON got.id = e.entity_id::text"
    " WHERE e.description <> '' OR e.description_embedding IS NOT NULL ORDER BY e.entity_id"
)
_CLEAR_SQL = text(
    "UPDATE km.entities SET description = '', description_embedding = NULL WHERE entity_id = ANY(:ids)"
)
_REMAINING_SQL = text(
    "SELECT DISTINCT ON (e.entity_id) e.entity_id, q.doc_id, q.chunk_id, q.quote FROM km.entities e"
    " JOIN (SELECT k.entity_id, 0 AS kind, k.superseded_by IS NOT NULL AS later, k.claim_id AS id, k.doc_id,"
    f" k.chunk_id, k.quote FROM km.claims k WHERE k.entity_id = ANY(:ids) AND {hide_predicate('k')}"
    " UNION ALL SELECT x.e, 1, false, r.relation_id::text, r.doc_id, r.chunk_id, r.quote FROM km.relations r"
    " CROSS JOIN LATERAL (VALUES (r.subj_id), (r.obj_id)) AS x(e) WHERE x.e = ANY(:ids)"
    " AND (r.subj_id = ANY(:ids) OR r.obj_id = ANY(:ids))) q"
    " ON q.entity_id = e.entity_id AND btrim(q.quote) <> ''"
    " JOIN km.documents d ON d.doc_id = q.doc_id AND d.status IN ('active', 'degraded')"
    f" WHERE {_LIVE} ORDER BY e.entity_id, q.kind, q.later, q.id"
)
_DESCRIBE_SQL = text("UPDATE km.entities SET description = :t WHERE entity_id = :e")
_AUDIT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :x, CAST(:r AS jsonb))"
)


def described_by(conn: Connection, doc_ids: Iterable[uuid.UUID]) -> list[uuid.UUID]:
    """The rows one of these documents gave a description: by a mint, by a detach's copy, by an earlier removal."""
    p = {"origins": list(_ORIGINS), "docs": sorted(str(d) for d in doc_ids)}
    return list(conn.execute(_DESCRIBED_BY_SQL, p).scalars())


def describe_again(
    conn: Connection, doc_ids: Iterable[uuid.UUID], *, actor: str
) -> list[uuid.UUID]:
    """Clear and copy (module text). The rows cleared: a page written from the old text has to go too."""
    ids = described_by(conn, doc_ids)
    if not ids:
        return []
    for e in ids:  # the page lock: a page job that commits now waits, then sees the new description
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:e))"), {"e": str(e)})
    conn.execute(_CLEAR_SQL, {"ids": ids})
    for r in conn.execute(_REMAINING_SQL, {"ids": ids}).all():
        conn.execute(_DESCRIBE_SQL, {"e": r.entity_id, "t": clean_surface(r.quote)[:2000]})
        ref = {
            "entity_id": str(r.entity_id),
            "doc_id": str(r.doc_id),
            "chunk_id": str(r.chunk_id),
        }
        conn.execute(_AUDIT_SQL, {"a": actor, "x": DESCRIBED, "r": json.dumps(ref, sort_keys=True)})
    return ids


_WITHOUT_VECTOR_SQL = text(
    "SELECT e.canonical_name, e.description FROM km.entities e WHERE e.entity_id = :e AND e.description <> ''"
    f" AND e.description_embedding IS NULL AND {_LIVE} AND EXISTS (SELECT 1 FROM km.audit_log a"
    f" WHERE a.action = '{DESCRIBED}' AND a.ref ->> 'entity_id' = e.entity_id::text)"
)
_SET_VECTOR_SQL = text(
    "UPDATE km.entities SET description_embedding = CAST(:v AS vector)"
    " WHERE entity_id = :e AND description_embedding IS NULL AND description = :t"
)


def without_vector(conn: Connection, entity_id: uuid.UUID) -> tuple[str, str] | None:
    """(name, description) of a row a removal described again and whose vector is not made yet."""
    row = conn.execute(_WITHOUT_VECTOR_SQL, {"e": entity_id}).first()
    return (row[0], row[1]) if row is not None else None


def set_vector(
    conn: Connection, entity_id: uuid.UUID, description: str, vector: Sequence[float]
) -> None:
    v = "[" + ",".join(repr(float(x)) for x in vector) + "]"
    conn.execute(_SET_VECTOR_SQL, {"e": entity_id, "t": description, "v": v})
