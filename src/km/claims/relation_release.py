"""BRING HELD RELATIONS BACK (OI-1394, owner R-147-359): ``km claims release-relations``, a person's act.

Under ``[extraction].relation_check = "hold"`` a relation the check did not confirm stays in the staged extraction and out of
km.relations. This act lets the chosen ones through (all, or by kind, by answer, for one document): in one transaction a
document it writes :data:`km.claims.relation_check.RELEASED` beside each one's answer (which stays), one audit row, and
queues ``relate`` for the document, which stores them. No model reads anything again.

Dry run by default. A document with a job queued or running is refused. The act serves with the lever at "record" or out
as well: nothing is held then, but what "hold" kept out before is only stored when the document is related again.

A new extraction asks again and holds again: the release is of THESE answers, not of a kind for good.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from km.claims import relation_check as rc
from km.claims.relate import VALID_PREDICATES
from km.common.degradations.census_scope import EXCLUDED_DOC_STATUSES
from km.orchestrator.core import enqueue

ACTION = "relation.check_release"
#: what may be released: every answer that holds
HELD_ANSWERS = (*(a for a in rc.ANSWERS if a != rc.YES), rc.UNREAD)

_ROWS = """
SELECT x.doc_id::text AS doc_id, x.chunk_id::text AS chunk_id, r.ord - 1 AS at, r.rel ->> 'predicate' AS kind, r.rel ->> 'check' AS answer
  FROM km.chunk_extractions x JOIN km.documents d USING (doc_id)
 CROSS JOIN LATERAL jsonb_array_elements(x.payload -> 'relations') WITH ORDINALITY r(rel, ord)
 WHERE NOT (d.status::text = ANY(CAST(:retired AS text[])))
   AND (CAST(:doc AS uuid) IS NULL OR x.doc_id = CAST(:doc AS uuid))
   AND r.rel ->> 'check' = ANY(CAST(:answers AS text[]))
   AND r.rel ->> 'predicate' = ANY(CAST(:kinds AS text[]))
   AND NOT jsonb_exists(r.rel, 'check_released')
 ORDER BY x.doc_id, x.chunk_id, r.ord
"""
_JOBS = text(
    "SELECT stage FROM km.jobs WHERE doc_id = CAST(:d AS uuid) AND status::text IN ('queued', 'running') ORDER BY stage"
)


@dataclass
class Report:
    #: (kind, answer) -> how many are chosen
    chosen: Counter[tuple[str, str]] = field(default_factory=Counter)
    documents: int = 0
    released: int = 0
    documents_done: int = 0
    refused: list[str] = field(default_factory=list)


def _chosen(conn: Connection, *, kinds: Collection[str], answers: Collection[str], doc_id: str | None):  # fmt: skip
    params = {"retired": list(EXCLUDED_DOC_STATUSES), "doc": doc_id, "answers": list(answers), "kinds": list(kinds)}  # fmt: skip
    return conn.execute(text(_ROWS), params).all()


def release(
    engine: Engine,
    *,
    kinds: Collection[str] = (),
    answers: Collection[str] = (),
    doc_id: str | None = None,
    apply: bool = False,
    actor: str,
    reason: str = "",
    statement_timeout: str = "120s",
) -> Report:
    """Count the held relations chosen and, with ``apply``, let them through. No kind = all kinds, no answer = every
    answer that holds."""
    kinds, answers = tuple(kinds) or tuple(sorted(VALID_PREDICATES)), tuple(answers) or HELD_ANSWERS
    if bad := set(kinds) - set(VALID_PREDICATES) or set(answers) - set(HELD_ANSWERS):
        raise ValueError(f"not a kind or an answer that holds: {sorted(bad)}")
    if apply and not reason.strip():
        raise ValueError("--apply needs --reason (it stands in the audit row)")
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SELECT set_config('statement_timeout', :t, true)"), {"t": statement_timeout})  # fmt: skip
        rows = _chosen(conn, kinds=kinds, answers=answers, doc_id=doc_id)
        conn.rollback()
    rep = Report(chosen=Counter((r.kind, r.answer) for r in rows))
    docs = sorted({r.doc_id for r in rows})
    rep.documents = len(docs)
    if not apply:
        return rep
    for doc in docs:
        with engine.begin() as conn:
            conn.execute(text("SELECT set_config('statement_timeout', :t, true)"), {"t": statement_timeout})  # fmt: skip
            n = release_document(conn, doc, kinds=kinds, answers=answers, actor=actor, reason=reason)  # fmt: skip
        if n is None:
            rep.refused.append(doc)
            continue
        rep.released += n
        rep.documents_done += bool(n)
    return rep


def release_document(conn: Connection, doc_id: str, *, kinds: Collection[str], answers: Collection[str], actor: str, reason: str) -> int | None:  # fmt: skip
    """One document in the caller's transaction: its staged rows are locked, then read. None = refused, a job of it waits
    or runs."""
    staged = dict(
        conn.execute(
            text(
                "SELECT chunk_id::text, payload FROM km.chunk_extractions WHERE doc_id = CAST(:d AS uuid)"
                " ORDER BY chunk_id FOR UPDATE"
            ),
            {"d": doc_id},
        )
        .tuples()
        .all()
    )
    if conn.execute(_JOBS, {"d": doc_id}).first() is not None:
        return None
    rows = _chosen(conn, kinds=kinds, answers=answers, doc_id=doc_id)
    if not rows:
        return 0
    ref = {
        "doc_id": doc_id,
        "reason": reason,
        "relations": [[r.chunk_id, r.at, r.kind, r.answer] for r in rows],
    }
    audit = conn.execute(
        text("INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"),
        {"a": actor, "ac": ACTION, "r": json.dumps(ref)},
    ).scalar_one()  # fmt: skip
    for r in rows:
        staged[r.chunk_id]["relations"][r.at][rc.RELEASED] = audit
    for cid in sorted({r.chunk_id for r in rows}):
        conn.execute(
            text("UPDATE km.chunk_extractions SET payload = CAST(:p AS jsonb) WHERE chunk_id = CAST(:c AS uuid)"),
            {"p": json.dumps(staged[cid], ensure_ascii=False), "c": cid},
        )  # fmt: skip
    # a finished relate job of the document would swallow one with the same payload: the audit id makes it another
    enqueue(conn, "relate", doc_id=conn.execute(text("SELECT CAST(:d AS uuid)"), {"d": doc_id}).scalar_one(), payload={"released": audit})  # fmt: skip
    return len(rows)
