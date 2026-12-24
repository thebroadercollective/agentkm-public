"""THE REMOVAL RULE OF km.link_candidates and its read (lane L3b; DESIGN-KG r1.6 1.9; PLAN-W11DEL r1 section 3, P-1 .. P-8;
km.graph.contract.removal.K3_RULES). A candidate is a GRAPH ITEM, not a record: a row whose evidence is all gone is
DELETED, one with some evidence left is RE-HASHED over what is left. A mention key holds a verbatim surface, so the keys of
a removed passage leave the row with it.

EVERY GENERATOR'S ROWS, those that resolve and relate hand over (lane L2) included: the rule reads the contract's shape
(km.graph.contract.rows.Evidence), and scrubs from ``extra`` whatever names a removed passage or fact.

PHASE BEFORE: the passages may still be there, so nothing is inferred from a missing row; what goes is what the SCOPE
names. Deterministic, and a second run with one scope changes nothing (P-6). PERSONAL: no row and no grant
(GLOBAL_EMPTY): nothing is asked."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Mapping
from typing import Any, Final

from sqlalchemy import Connection, text

from km.graph.contract.removal import RemovalPolicy, RemovalScope, RuleResult
from km.graph.contract.rows import Evidence, evidence_hash

__all__ = ["TABLE", "candidates_read", "candidates_rule"]

TABLE: Final = "link_candidates"

#: A passage's id or a fact's id, wherever it stands in a text. A document has ten thousand facts, so the ids of a scope are
#: compared as a set (= ANY, hashed): never one pattern of all of them (PostgreSQL refuses it), never one by one.
_ID: Final = "[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|[0-9a-f]{64}"
_BY_FACT = (
    "EXISTS (SELECT 1 FROM jsonb_array_elements_text(c.evidence -> 'claim_ids') AS f(claim_id)"
    " WHERE f.claim_id = ANY(CAST(:claims AS text[])))"
)
#: The rows that rest on a removed passage (the removal key, evidence_chunk_ids) or on a removed fact of a passage that
#: stays (a re-resolve).
_TOUCHED = f"(c.evidence_chunk_ids && CAST(:chunks AS uuid[]) OR {_BY_FACT})"
_LOCK_SQL = text(
    "SELECT c.candidate_id, c.entity_a, c.entity_b, c.evidence, c.evidence_hash FROM km.link_candidates c"
    f" WHERE {_TOUCHED} ORDER BY c.candidate_id FOR UPDATE"
)
_DELETE_SQL = text(
    "DELETE FROM km.link_candidates WHERE candidate_id = ANY(CAST(:ids AS bigint[]))"
)
_REHASH_SQL = text(
    "UPDATE km.link_candidates SET evidence = CAST(:evidence AS jsonb),"
    " evidence_chunk_ids = CAST(:chunks AS uuid[]), evidence_hash = :hash, updated_at = now()"
    " WHERE candidate_id = :id"
)
#: What the generators count of the two things (km.graph.link.generators.sides ``support``), over what the scope leaves.
_SUPPORT_SQL = text(
    "SELECT (SELECT count(*) FROM km.entity_mentions m WHERE m.entity_id IN (:a, :b)"
    "   AND m.chunk_id <> ALL(CAST(:chunks AS uuid[]))) AS mentions,"
    " (SELECT count(*) FROM km.relations r CROSS JOIN LATERAL (VALUES (:a), (:b)) AS e(id)"
    "   WHERE (r.subj_id = e.id OR r.obj_id = e.id) AND (r.subj_id IN (:a, :b) OR r.obj_id IN (:a, :b))"
    "   AND r.chunk_id <> ALL(CAST(:chunks AS uuid[]))"
    "   AND r.relation_id <> ALL(CAST(:relations AS uuid[]))) AS relations"
)

_GONE: Final = object()
_IS_ID = re.compile(_ID)


def _is_id(value: Any) -> bool:
    return isinstance(value, str) and _IS_ID.fullmatch(value) is not None


def _names(value: Any, gone: frozenset[str]) -> bool:
    """The text is a removed id, or has one in it ("passage:<id>")."""
    return isinstance(value, str) and any(i in gone for i in _IS_ID.findall(value))


def _scrub(value: Any, gone: frozenset[str]) -> Any:
    """``value`` without whatever names a removed id: the id itself, a record (a list or an object) that holds it as one
    of its own members, and a list or object left empty by that."""
    if isinstance(value, str):
        return _GONE if _names(value, gone) else value
    if isinstance(value, Mapping):
        if any(_names(v, gone) for v in value.values()):
            return _GONE
        kept = {
            k: s
            for k, v in value.items()
            if not _names(k, gone) and (s := _scrub(v, gone)) is not _GONE
        }
        return kept if kept or not value else _GONE
    if isinstance(value, list):
        if any(_names(v, gone) for v in value) and not all(map(_is_id, value)):
            return _GONE  # a record about the removed id ([passage, start, end]), not a list of ids
        left = [s for v in value if (s := _scrub(v, gone)) is not _GONE]
        return left if left or not value else _GONE
    return value


def _left(evidence: Mapping[str, Any], gone: frozenset[str]) -> Evidence | None:
    """The evidence that is left, or ``None``: no passage, fact or mention is (``extra`` alone is no evidence)."""
    chunks = [c for c in evidence.get("chunk_ids", ()) if c not in gone]
    claims = [c for c in evidence.get("claim_ids", ()) if c not in gone]
    mentions = [(c, s) for c, s in evidence.get("mention_keys", ()) if c not in gone]
    if not (chunks or claims or mentions):
        return None
    extra = _scrub(dict(evidence.get("extra") or {}), gone)
    return Evidence(
        chunk_ids=tuple(uuid.UUID(c) for c in chunks),
        claim_ids=tuple(claims),
        mention_keys=tuple((uuid.UUID(c), s) for c, s in mentions),
        extra={} if extra is _GONE else extra,
    )


def candidates_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    """km.graph.contract.removal.RemovalRule for km.link_candidates. Counts: the rows deleted and the rows re-hashed."""
    if scope.policy is RemovalPolicy.PERSONAL or not (scope.chunk_ids or scope.claim_ids):
        return RuleResult(TABLE)
    chunks, claims = list(scope.chunk_ids), list(scope.claim_ids)
    gone = frozenset(map(str, chunks)) | frozenset(claims)
    deleted: list[int] = []
    rehashed = 0
    for row in conn.execute(_LOCK_SQL, {"chunks": chunks, "claims": claims}).all():
        left = _left(row.evidence, gone)
        if left is None:
            deleted.append(row.candidate_id)
            continue
        if "support" in left.extra:
            counts = conn.execute(
                _SUPPORT_SQL,
                {
                    "a": row.entity_a,
                    "b": row.entity_b,
                    "chunks": chunks,
                    "relations": [r for r, _s, _o in scope.relations],
                },
            ).one()
            support = {"mentions": counts.mentions, "relations": counts.relations}
            left = Evidence(
                left.chunk_ids,
                left.claim_ids,
                left.mention_keys,
                {**left.extra, "support": support},
            )
        new_hash = evidence_hash(left)
        conn.execute(
            _REHASH_SQL,
            {
                "id": row.candidate_id,
                "evidence": json.dumps(left.as_json(), sort_keys=True, ensure_ascii=False),
                "chunks": list(left.all_chunk_ids()),
                "hash": new_hash,
            },
        )
        rehashed += 1
    if deleted:
        conn.execute(_DELETE_SQL, {"ids": deleted})
    return RuleResult(TABLE, {TABLE: len(deleted), f"{TABLE}.rehashed": rehashed})


_READ_SQL = text(
    "SELECT count(*) FILTER (WHERE c.evidence_chunk_ids && CAST(:chunks AS uuid[])) AS by_passage,"
    f" count(*) FILTER (WHERE {_BY_FACT}) AS by_fact,"
    " count(*) FILTER (WHERE EXISTS (SELECT 1 FROM regexp_matches(c.evidence::text, :id, 'g') AS m(found)"
    "   WHERE m.found[1] = ANY(CAST(:ids AS text[])))) AS naming"
    " FROM km.link_candidates c"
)


def candidates_read(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    """km.graph.contract.removal.RuleRead: the rows that still rest on, or anywhere in their evidence still NAME, a
    removed passage or fact. Every count is 0 after the rule. Reads only."""
    if scope.policy is RemovalPolicy.PERSONAL:
        return {}
    row = conn.execute(
        _READ_SQL,
        {
            "chunks": list(scope.chunk_ids),
            "claims": list(scope.claim_ids),
            "id": f"({_ID})",
            "ids": [*map(str, scope.chunk_ids), *scope.claim_ids],
        },
    ).one()
    return {
        TABLE: row.by_passage,
        f"{TABLE}.by_fact": row.by_fact,
        f"{TABLE}.naming": row.naming,
    }
