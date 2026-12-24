"""THE REMOVAL RULES OF km.link_decisions AND km.entity_distinct, and their reads (DESIGN-KG r1.6 1.9; PLAN-W11DEL r1 section 3,
P-1 to P-9, REM-1; km.graph.contract.removal.K3_RULES; lane L3a). PHASE AFTER: the passages of the scope are gone or going.

BOTH TABLES ARE RECORDS: no row is deleted. Of a decision that rests on a removed passage:
  the verbatim surface goes: each mention key of a removed passage is reduced to its chunk id; the name keys, the verdict and
  the evidence hash it was decided on stay;
  with NO passage left it is EVIDENCE-LOST: no longer a cached answer;
  the merge it applied is then taken back by its own reversal record, with any later merge of the link stage on top of it, and
  the two rows are queued for the link stage again where each still has a mention: they are decided on what is left. Where
  somebody else's merge is on top (a person's), it stands, and is counted. A row so given back with no fact and no relation
  is RETIRED here (OI-1315): the standing rule ran before this one, on a row that was still part of its survivor.
Of a machine's DIFFERENT that came from such a passage alone: evidence-lost, it blocks no more. With some of its evidence
left it goes on blocking (the split side, INV.04). A PERSON's row is not touched (INV.03), nor is a PERSON's record in the
decision ledger (mode 'person', P-ANCHOR's: FRAGMENT-P-ANCHOR r1.1 section 6) ever evidence-lost; its surface goes as any.

THE RULE READS THE PASSAGES, NOT THE ORDER OF THE RULES: a passage is gone when the scope names it or km.chunks has it no
more. A second run changes nothing (P-6). PERSONAL: no row and no grant (GLOBAL_EMPTY): nothing is asked."""

from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import Mapping
from typing import Any, Final

from sqlalchemy import Connection, text

from km.graph.contract.chain import chain_payload
from km.graph.contract.ids import id_tokens
from km.graph.contract.removal import RemovalPolicy, RemovalScope, RuleResult
from km.graph.contract.rows import Touched
from km.graph.contract.vocab import STAGE_LINK
from km.graph.link.apply import IdentityFlags
from km.graph.link.reverse import _LINE_SQL, Reversed, take_back

__all__ = ["decisions_read", "decisions_rule", "distinct_read", "distinct_rule"]

DECISIONS: Final = "link_decisions"
DISTINCT: Final = "entity_distinct"
#: A removal is nobody's decision about the pair: a rule's.
ACTOR: Final = "system:graph-link-removal"

#: A passage that is left: in the store and not in the scope.
_LEFT = (
    "EXISTS (SELECT 1 FROM unnest({0}.evidence_chunk_ids) AS u(id) JOIN km.chunks c ON c.chunk_id = u.id"
    " WHERE c.chunk_id <> ALL(CAST(:chunks AS uuid[])))"
)
_TOUCHED = "{0}.evidence_chunk_ids && CAST(:chunks AS uuid[])"
#: ... and a mention key of a removed passage still in it.
_WITH_SURFACE = (
    "EXISTS (SELECT 1 FROM jsonb_array_elements(d.evidence -> 'mention_keys') AS k(key)"
    " WHERE k.key ->> 0 = ANY(CAST(:chunks AS text[])))"
)
_LOCK_SQL = text(
    f"SELECT d.decision_id, d.evidence FROM km.link_decisions d WHERE {_TOUCHED.format('d')} AND {_WITH_SURFACE}"
    " ORDER BY d.decision_id FOR UPDATE"
)
_REDUCE_SQL = text(
    "UPDATE km.link_decisions SET evidence = CAST(:e AS jsonb) WHERE decision_id = :d"
)
_LOSE_SQL = text(
    f"UPDATE km.link_decisions d SET evidence_lost_at = now() WHERE {_TOUCHED.format('d')}"
    f" AND d.evidence_lost_at IS NULL AND d.mode <> 'person' AND NOT {_LEFT.format('d')}"
    " RETURNING d.decision_id, d.merge_audit_id, d.reverted_audit_id"
)
_LOSE_DISTINCT_SQL = text(
    f"UPDATE km.entity_distinct x SET evidence_lost_at = now() WHERE {_TOUCHED.format('x')}"
    f" AND x.source IN ('decision', 'veto') AND x.evidence_lost_at IS NULL AND NOT {_LEFT.format('x')}"
)
_DOCUMENT_SQL = text(
    "SELECT m.entity_id, min(m.doc_id::text) AS doc_id FROM km.entity_mentions m JOIN km.entities e USING (entity_id)"
    " WHERE m.entity_id = ANY(CAST(:ids AS uuid[])) AND e.merged_into IS NULL"
    " AND (e.standing IS NULL OR e.standing IN ('entity', 'term')) AND m.chunk_id <> ALL(CAST(:chunks AS uuid[]))"
    " GROUP BY m.entity_id"
)
_ENDS_SQL = text(
    "SELECT ref ->> 'winner' AS w, ref ->> 'loser' AS l FROM km.audit_log WHERE id = :m"
)


def _chunks(scope: RemovalScope) -> dict[str, list[uuid.UUID]]:
    return {"chunks": list(scope.chunk_ids)}


def _reduced(evidence: Mapping[str, Any], gone: frozenset[str]) -> dict[str, Any]:
    keys = [list(k) for k in evidence.get("mention_keys") or ()]
    left = [k for k in keys if k[0] not in gone]
    chunks = {*map(str, evidence.get("chunk_ids") or ()), *(k[0] for k in keys if k[0] in gone)}
    return {**evidence, "mention_keys": left, "chunk_ids": sorted(chunks)}


def decisions_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    if scope.policy is RemovalPolicy.PERSONAL or not scope.chunk_ids:
        return RuleResult(DECISIONS)
    p = _chunks(scope)
    gone = frozenset(map(str, scope.chunk_ids))
    counts: Counter[str] = Counter()
    for r in conn.execute(_LOCK_SQL, p).all():
        e = json.dumps(_reduced(r.evidence, gone), sort_keys=True, ensure_ascii=False)
        conn.execute(_REDUCE_SQL, {"d": r.decision_id, "e": e})
        counts["link_decisions.reduced"] += 1
    lost = conn.execute(_LOSE_SQL, p).all()
    counts["link_decisions.evidence_lost"] = len(lost)
    merges = [r.merge_audit_id for r in lost if r.merge_audit_id and not r.reverted_audit_id]
    undone, retired = (
        _unmerge(conn, sorted(merges, reverse=True), p, counts, scope.touched, actor=scope.actor)
        if merges
        else ([], RuleResult("entities"))
    )
    return RuleResult(
        DECISIONS,
        {**counts, **retired.counts},
        {
            "link_decisions.evidence_lost": id_tokens([r.decision_id for r in lost], DECISIONS),
            "link_decisions.unmerged": id_tokens(undone, DECISIONS),
            **retired.ids,
        },
    )


def _unmerge(
    conn: Connection,
    merges: list[int],
    p: Mapping[str, Any],
    counts: Counter[str],
    touched: Touched | None,
    *,
    actor: str,
) -> tuple[list[int], RuleResult]:
    """The merges out of force, and what :func:`~km.graph.subjects.retire.retire_unheld` did with the rows they gave back.
    Every merge first, then the retirement, then the questions: a later one of them may still empty or fill a row, and a
    retired row is no side of a pair. No lever is read, as in the standing rule: the core refuses a removal while
    [removal].retire_unevidenced is off."""
    from km.common.config import load_config
    from km.graph.subjects.listed import reconcile_touched
    from km.graph.subjects.retire import retire_unheld
    from km.orchestrator.core import enqueue

    flags = IdentityFlags.read(load_config().toml)
    out, done = Reversed(), []
    names = Touched() if touched is None else touched
    back: set[uuid.UUID] = set()
    for m in merges:
        line = conn.execute(_LINE_SQL, {"m": m}).scalars().all()
        if take_back(conn, m, actor=ACTOR, by="machine", flags=flags, out=out, touched=names):
            done.append(m)
            back.update(line)
    for label, n in out.counts.items():
        counts[f"link_decisions.{label}"] += n
    retired = retire_unheld(conn, back, actor=actor, reason="removal.link_unmerged", touched=names)
    for m in done:
        ends = conn.execute(_ENDS_SQL, {"m": m}).one()
        left = conn.execute(_DOCUMENT_SQL, {**p, "ids": [ends.w, ends.l]}).all()
        payload = chain_payload([r.entity_id for r in left]) if len(left) == 2 else None
        if payload is not None:
            enqueue(
                conn,
                STAGE_LINK,
                doc_id=uuid.UUID(min(r.doc_id for r in left)),
                payload={**payload, "rerun": f"removal-{m}"},
            )
            counts["link_decisions.asked_again"] += 1
    if touched is None:  # the rule run alone; a removal reconciles after its last rule (OI-1349)
        reconcile_touched(conn, names, levers=flags.graph, actor=ACTOR)
    return done, retired


_SURFACE_READ_SQL = text(
    f"SELECT count(*) FROM km.link_decisions d WHERE {_TOUCHED.format('d')} AND {_WITH_SURFACE}"
)
_UNGROUNDED_READ_SQL = text(
    f"SELECT count(*) FROM km.link_decisions d WHERE {_TOUCHED.format('d')} AND d.evidence_lost_at IS NULL"
    f" AND d.mode <> 'person' AND NOT {_LEFT.format('d')}"
)
_IN_FORCE_READ_SQL = text(
    "SELECT count(*) FROM km.link_decisions d JOIN km.audit_log a ON a.id = d.merge_audit_id"
    " JOIN km.entities e ON e.entity_id = CAST(a.ref ->> 'loser' AS uuid)"
    " AND e.merged_into = CAST(a.ref ->> 'winner' AS uuid)"
    # a merge with a retired row anywhere up its line is not in force (km.graph.link.moves.refuse_retired, the same
    # line): the rule leaves it, counted, and so does this read
    " AND NOT EXISTS (WITH RECURSIVE up AS (SELECT x.entity_id, x.merged_into, x.standing FROM km.entities x"
    " WHERE x.entity_id = e.entity_id UNION SELECT y.entity_id, y.merged_into, y.standing FROM km.entities y"
    " JOIN up ON y.entity_id = up.merged_into) SELECT 1 FROM up WHERE up.standing = 'retired')"
    f" WHERE {_TOUCHED.format('d')} AND d.reverted_audit_id IS NULL AND NOT {_LEFT.format('d')}"
)
_DISTINCT_READ_SQL = text(
    f"SELECT count(*) FROM km.entity_distinct x WHERE {_TOUCHED.format('x')} AND x.source IN ('decision', 'veto')"
    f" AND x.evidence_lost_at IS NULL AND NOT {_LEFT.format('x')}"
)


def decisions_read(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    """0, 0 and 0 once the rule ran, but for a merge left under somebody else's (the rule's own count says how many)."""
    if scope.policy is RemovalPolicy.PERSONAL:
        return {}
    p = _chunks(scope)
    return {
        "link_decisions.with_a_removed_surface": conn.execute(_SURFACE_READ_SQL, p).scalar_one(),
        "link_decisions.live_without_evidence": conn.execute(_UNGROUNDED_READ_SQL, p).scalar_one(),
        "link_decisions.merged_without_evidence": conn.execute(_IN_FORCE_READ_SQL, p).scalar_one(),
    }


def distinct_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    if scope.policy is RemovalPolicy.PERSONAL or not scope.chunk_ids:
        return RuleResult(DISTINCT)
    n = conn.execute(_LOSE_DISTINCT_SQL, _chunks(scope)).rowcount
    return RuleResult(DISTINCT, {"entity_distinct.evidence_lost": n})


def distinct_read(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    """0 once the rule ran."""
    if scope.policy is RemovalPolicy.PERSONAL:
        return {}
    n = conn.execute(_DISTINCT_READ_SQL, _chunks(scope)).scalar_one()
    return {"entity_distinct.live_without_evidence": n}
