"""THE DIGESTS OF A REBUILD (DESIGN-KG r1.6 1.11 steps (1) and (5); T-0f (i) .. (iii)): hashes over STORE-INDEPENDENT
values only (fact ids, passage ids, name keys, standings, evidence hashes), so that two copies of one store rebuilt from
one input give one digest, and any difference names the part that moved. Reads only; ids, counts and hashes out.

THE PARTITION DIGEST (step (5)): "a hash over (fact id -> the name-key group and standing of its subject), the applied joins
and the hidden set". A subject is named by WHAT IT HOLDS, never by its random id: the sorted fact ids it carries, its
member name keys (km.graph.contract.fragments.MEMBER_KEYS_SQL's two sources: keyed alias rows and bound mentions) and its
standing. An applied join is named by its decision's two name keys, cell and evidence hash (the decision cache's key,
equal on every copy). The hidden set is (fact id, its hide reasons). A shadow decision is not a join (no merge was made).

THE INPUT DIGESTS (T-0f (i)): the stored payloads (km.chunk_extractions: chunk id, extractor version, payload, group
meta), the fact ids, and the advisory split (fact id, advisory, reasons)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import Connection, text

__all__ = ["advisory_digest", "fact_digest", "partition_digest", "payload_digest"]


def _sha(lines: Iterable[str]) -> tuple[int, str]:
    h = hashlib.sha256()
    n = 0
    for line in lines:
        h.update(line.encode("utf-8"))
        h.update(b"\n")
        n += 1
    return n, h.hexdigest()


def _j(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def payload_digest(conn: Connection) -> dict[str, Any]:
    """The rebuild's only input: every stored extraction payload. Equal before and after a rebuild (T-0f (i))."""
    rows = conn.execute(
        text(
            "SELECT chunk_id::text AS chunk, extractor_version AS version,"
            " encode(sha256(convert_to(payload::text, 'UTF8')), 'hex') AS payload_sha,"
            " encode(sha256(convert_to(COALESCE(group_meta::text, ''), 'UTF8')), 'hex') AS meta_sha"
            " FROM km.chunk_extractions ORDER BY chunk_id::text"
        )
    )
    n, digest = _sha(f"{r.chunk}|{r.version}|{r.payload_sha}|{r.meta_sha}" for r in rows)
    return {"rows": n, "sha256": digest}


def fact_digest(conn: Connection) -> dict[str, Any]:
    """The fact ids (content hashes: equal across a rebuild, 1.11)."""
    n, digest = _sha(
        conn.execute(text("SELECT claim_id FROM km.claims ORDER BY claim_id")).scalars()
    )
    return {"facts": n, "sha256": digest}


def advisory_digest(conn: Connection) -> dict[str, Any]:
    """The advisory split: which facts are advisory and why (T-0f (i): equal before and after; the C1 hazard of a replay
    without its run id shows here first)."""
    rows = conn.execute(
        text("SELECT claim_id, advisory, advisory_reason FROM km.claims ORDER BY claim_id")
    ).all()
    n, digest = _sha(
        f"{r.claim_id}|{int(r.advisory)}|{_j(sorted(r.advisory_reason or []))}" for r in rows
    )
    return {
        "facts": n,
        "advisory": sum(1 for r in rows if r.advisory),
        "sha256": digest,
    }


_SUBJECTS_SQL = text(
    "SELECT c.entity_id, array_agg(c.claim_id ORDER BY c.claim_id) AS facts, e.standing"
    " FROM km.claims c JOIN km.entities e USING (entity_id) GROUP BY c.entity_id, e.standing"
)
_KEYS_SQL = text(
    "SELECT entity_id, array_agg(DISTINCT language || '|' || name_key) AS member_keys FROM ("
    " SELECT a.entity_id, a.language, a.name_key FROM km.entity_aliases a WHERE a.name_key IS NOT NULL"
    " UNION SELECT m.entity_id, m.language, m.name_key FROM km.entity_mentions m WHERE m.entity_id IS NOT NULL"
    " AND m.listed_attach_id IS NULL"
    ") k GROUP BY entity_id"
)
_JOINS_SQL = text(
    "SELECT language_a, name_key_a, language_b, name_key_b, cell, evidence_hash, verdict FROM km.link_decisions"
    " WHERE merge_audit_id IS NOT NULL AND reverted_audit_id IS NULL"
)
_HIDDEN_SQL = text(
    "SELECT claim_id, hidden_by FROM km.claims WHERE hidden_by <> '{}'::text[] ORDER BY claim_id"
)


def _join_line(r: Any) -> str:
    a, b = sorted([(r.language_a, r.name_key_a), (r.language_b, r.name_key_b)])
    return _j([list(a), list(b), r.cell, r.evidence_hash, r.verdict])


def partition_digest(conn: Connection) -> dict[str, Any]:
    """1.11 step (5). Returns the counts, one digest per part and the whole one. Equal: the copy holds the graph that was
    read."""
    keys: Mapping[Any, list[str]] = {
        r.entity_id: sorted(r.member_keys) for r in conn.execute(_KEYS_SQL)
    }
    groups = sorted(
        _j([list(r.facts), keys.get(r.entity_id, []), r.standing])
        for r in conn.execute(_SUBJECTS_SQL)
    )
    joins = sorted(_join_line(r) for r in conn.execute(_JOINS_SQL))
    hidden = [_j([r.claim_id, sorted(r.hidden_by)]) for r in conn.execute(_HIDDEN_SQL)]
    n_groups, d_groups = _sha(groups)
    n_joins, d_joins = _sha(joins)
    n_hidden, d_hidden = _sha(hidden)
    whole = hashlib.sha256(f"{d_groups}|{d_joins}|{d_hidden}".encode()).hexdigest()
    return {
        "subjects": n_groups,
        "subjects_sha256": d_groups,
        "applied_joins": n_joins,
        "applied_joins_sha256": d_joins,
        "hidden": n_hidden,
        "hidden_sha256": d_hidden,
        "sha256": whole,
    }
