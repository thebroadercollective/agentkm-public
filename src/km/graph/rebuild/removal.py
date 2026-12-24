"""THE REMOVAL RULE OF km.graph_replay_log and its read (lane L9b; PLAN-K3 r1 7.1: "the document's rows deleted; emptied
after the switch"; DESIGN-KG r1.6 1.9 and 2.1 MG-10; km.graph.contract.removal K3_RULES, P-1 .. P-8).

WHEN THE TABLE IS EMPTIED (REVIEW-L9b-code m-3, the controller's ruling): ON THE SWITCH COPY, at the end of 1.11 step (6)
(after the partition digest and the guards, before the swap (7)), by ``scripts/k3/rebuild.py empty-log --expect-db
km_switch_<stamp> --apply``; so the database that becomes km after the swap holds no log row, and no rebuild tool ever
writes on km (the verb refuses km by name).

WHAT GOES, under every act (a removal, a re-ingest in place, a directed version): every row of every run that DERIVES FROM
or NAMES a document of the scope: its ``doc_id`` is one of them, or its address names one of the scope's passages or
documents (a guard outcome or a G-VEC list of another document whose candidate was minted from a removed passage holds
that passage's surface: it goes too). The log is text-bearing (surfaces, vectors of document text); a removal leaves none
of the document behind. A replay of a run recorded before the removal then misses on what went, and a miss STOPS the
switch (1.11 step (4)): the run is recorded again.

PHASE BEFORE (P-4): it reads the scope, never a missing row, so it can run before the passages go. Deterministic and
idempotent (P-6). Writes only its own table (P-5); no audit row (the core writes the removal's).

PERSONAL: the table is GLOBAL_EMPTY there and holds no grant (CONTRACT-K3 2.2): nothing is asked."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from sqlalchemy import Connection, text

from km.graph.contract.removal import RemovalPolicy, RemovalScope, RuleResult

__all__ = ["TABLE", "empty_log", "replay_log_read", "replay_log_rule"]

TABLE: Final = "graph_replay_log"

_NAMES = (
    "(doc_id = ANY(CAST(:docs AS uuid[]))"
    " OR (address -> 'docs') ?| CAST(:doc_texts AS text[])"
    " OR (address -> 'chunks') ?| CAST(:chunk_texts AS text[]))"
)
_DELETE_SQL = text(f"DELETE FROM km.graph_replay_log WHERE {_NAMES}")
_READ_SQL = text(
    "SELECT count(*) FILTER (WHERE doc_id = ANY(CAST(:docs AS uuid[]))) AS by_document,"
    f" count(*) FILTER (WHERE {_NAMES}) AS naming FROM km.graph_replay_log"
)


def _params(scope: RemovalScope) -> dict[str, list[str]]:
    docs = [str(d) for d in scope.doc_ids]
    return {"docs": docs, "doc_texts": docs, "chunk_texts": [str(c) for c in scope.chunk_ids]}


def replay_log_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    """km.graph.contract.removal.RemovalRule for km.graph_replay_log. Counts: the rows deleted."""
    if scope.policy is RemovalPolicy.PERSONAL:
        return RuleResult(TABLE)
    deleted = conn.execute(_DELETE_SQL, _params(scope)).rowcount
    return RuleResult(TABLE, {TABLE: deleted})


def replay_log_read(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    """km.graph.contract.removal.RuleRead: the rows that still derive from, or name, a document of the scope. Every count
    is 0 after the rule. Reads only."""
    if scope.policy is RemovalPolicy.PERSONAL:
        return {}
    row = conn.execute(_READ_SQL, _params(scope)).one()
    return {TABLE: int(row.by_document), f"{TABLE}.naming": int(row.naming)}


def empty_log(conn: Connection, *, run_id: str | None = None) -> int:
    """THE EMPTYING OF THE TEST SWITCH (MG-10; the runbook's step, lane L9a), on the switch copy at the end of step (6)
    (never on km): every row (``run_id`` None) or one run's. In the caller's transaction. Returns the rows deleted."""
    if run_id is None:
        return conn.execute(text("DELETE FROM km.graph_replay_log")).rowcount
    return conn.execute(
        text("DELETE FROM km.graph_replay_log WHERE run_id = :run"), {"run": run_id}
    ).rowcount
