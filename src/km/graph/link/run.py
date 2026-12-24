"""ONE DOCUMENT, A WHOLE STORE, OR ONE CELL'S LOG THROUGH THE LINK STAGE: the one code path (:mod:`km.graph.link.plan`, then
:mod:`km.graph.link.apply`) behind the stage handler, the rebuild driver (lane L9b) and the named acts on a cell.

REPEATING A STORE (PLAN-K3 5.2; controller D-2235). :func:`start_fresh` makes a scratch copy forget every MACHINE decision of
earlier runs: none is read from the log again and no machine DIFFERENT of theirs blocks. It refuses by name every database
that is not a scratch copy (:func:`fresh_refusals`: the working database, a personal store, the switch family). Every model
call of this stage bypasses the gateway's response cache, always; each record says how many calls went out and how many did
(``calls``), so that a run that says it was asked afresh was."""

from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy import Connection, Engine, text

from km.graph.contract.link import CandidateBatch, CandidateRun, VetoRun
from km.graph.contract.replay import ReplaySource
from km.graph.contract.rows import CandidateRow
from km.graph.contract.vocab import MERGE_CELLS, STAGE_LINK, require
from km.graph.errors import ContractViolation, GraphStageNotBuilt
from km.graph.link import ledger
from km.graph.link.apply import Applied, IdentityFlags, commit_plan, survivors
from km.graph.link.cells import switches
from km.graph.link.decide import Calls, configure
from km.graph.link.plan import Plan, Progress, VetoMany, plan_pairs

__all__ = [
    "GvecRecorder",
    "Linked",
    "LinkWork",
    "Parts",
    "Replaying",
    "apply_cell_from_log",
    "built_parts",
    "commit_work",
    "link_store",
    "plan_document",
    "fresh_refusals",
    "start_fresh",
]


class GvecRecorder(Protocol):
    """Lane L9b's recorder of G-VEC's lists in a --record run (its calls are L3b's GvecCall)."""

    def __call__(self, calls: tuple[Any, ...]) -> None: ...


@dataclass(frozen=True)
class Parts:
    """Lane L3b's two calls (interface I-f), and the recorded form of the first where a run records."""

    propose: CandidateRun
    vetoes: VetoRun
    propose_recorded: Callable[..., tuple[CandidateBatch, tuple[Any, ...]]] | None = None
    #: ``vetoes`` for many pairs by a fixed number of statements, read by the OPEN census only (D-IMPL-443)
    vetoes_many: VetoMany | None = None


def built_parts() -> Parts:
    """Lane L3b's modules. Imported by the stage only where [graph].enabled is on; a tree without them refuses visibly."""
    try:
        from km.graph.link import generators, vetoes
    except ImportError as exc:  # pragma: no cover - the interim tree alone
        raise GraphStageNotBuilt(STAGE_LINK, "L3b") from exc
    propose = getattr(generators, "propose_candidates", None)
    run = getattr(vetoes, "run_vetoes", None)
    if propose is None or run is None:
        raise GraphStageNotBuilt(STAGE_LINK, "L3b")
    return Parts(
        propose,
        run,
        getattr(generators, "propose_recorded", None),
        getattr(vetoes, "run_vetoes_many", None),
    )


@dataclass(frozen=True)
class Replaying:
    """REPLAY MODE (1.11 (4)): G-VEC's lists come from ``source``, every decision from the log; no call is made and no live
    root is read: the apply path compares each decision's RECORDED root and sha with its cell's gate row, as it always
    does. A pair the log does not know raises ReplayMiss."""

    source: ReplaySource


@dataclass
class LinkWork:
    """What prepare hands to commit."""

    entity_ids: tuple[uuid.UUID, ...]
    plan: Plan
    toml: Mapping[str, Any]
    parts: Parts
    calls: Mapping[str, Any] = field(default_factory=dict)
    #: the `link` stage's listed-only attach targets (km.graph.subjects.listed.document_targets, OI-1299): locked with
    #: the plan's rows; empty in a whole-store run (link_store), which attaches nothing
    listed_targets: tuple[uuid.UUID, ...] = ()


@dataclass(frozen=True)
class Linked:
    """What one commit did."""

    #: the document's rows as they stand now
    entity_ids: tuple[uuid.UUID, ...]
    applied: Applied
    record: Mapping[str, Any]


def plan_document(
    conn: Connection,
    doc_id: uuid.UUID,
    entity_ids: Iterable[uuid.UUID],
    *,
    toml: Mapping[str, Any],
    llm: Any | None,
    parts: Parts,
    release: Callable[[], None] = lambda: None,
    heartbeat: Callable[[], None] | None = None,
    replaying: Replaying | None = None,
    record: GvecRecorder | None = None,
    width: int | None = None,
) -> LinkWork:
    """The slow half, with no write: the document's candidate pairs and their outcomes."""
    ids = tuple(sorted(set(entity_ids), key=str))
    on = switches(toml)
    if record is not None:
        if parts.propose_recorded is None:
            raise GraphStageNotBuilt(STAGE_LINK, "L3b")
        batch, gvec = parts.propose_recorded(conn, doc_id, ids, on.levers)
        record(gvec)
    else:
        source = None if replaying is None else replaying.source
        batch = parts.propose(conn, doc_id, ids, on.levers, replay=source)
    return _work(
        conn,
        batch,
        ids,
        toml,
        llm,
        parts,
        release,
        heartbeat,
        width,
        replayed=replaying is not None,
    )


def _work(
    conn: Connection,
    batch: CandidateBatch,
    ids: tuple[uuid.UUID, ...],
    toml: Mapping[str, Any],
    llm: Any | None,
    parts: Parts,
    release: Callable[[], None],
    heartbeat: Callable[[], None] | None,
    width: int | None,
    *,
    replayed: bool = False,
    stored_only: bool = False,
    ask_unheard: bool = False,
    progress: Progress | None = None,
) -> LinkWork:
    calls = None if llm is None or replayed else Calls(llm)
    plan = plan_pairs(
        conn,
        batch,
        on=switches(toml),
        vetoes=parts.vetoes,
        serve=configure(toml),
        llm=calls,
        release=release,
        heartbeat=heartbeat,
        width=width,
        replayed=replayed,
        stored_only=stored_only,
        ask_unheard=ask_unheard,
        progress=progress,
    )
    said = {"made": 0, "uncached": 0, "cache_bypassed": True} if calls is None else calls.record()
    return LinkWork(ids, plan, toml, parts, said)


def commit_work(conn: Connection, work: LinkWork) -> Linked:
    """The quick half, in the caller's one transaction."""
    applied = commit_plan(
        conn,
        work.plan,
        on=switches(work.toml),
        vetoes=work.parts.vetoes,
        flags=IdentityFlags.read(work.toml),
        also_lock=work.listed_targets,
    )
    planned, done = dict(work.plan.counts), dict(applied.counts)
    return Linked(
        tuple(sorted(survivors(applied, work.entity_ids), key=str)),
        applied,
        {
            "pairs": len(work.plan.steps),
            "candidates": len(work.plan.candidates),
            "planned": dict(sorted(planned.items())),
            "committed": dict(sorted(done.items())),
            "calls": dict(work.calls),
            "roots": dict(work.plan.roots),
        },
    )


# ------------------------------------------------------------------------------------------------------- a whole store

_DOCUMENTS_SQL = text(
    "SELECT doc_id FROM km.documents WHERE status IN ('active', 'degraded') ORDER BY ingested_at, doc_id"
)
_DOCUMENT_ROWS_SQL = text(
    "SELECT entity_id FROM km.entity_mentions WHERE doc_id = :d AND entity_id IS NOT NULL"
    " UNION SELECT entity_id FROM km.claims WHERE doc_id = :d AND entity_id IS NOT NULL"
    " UNION SELECT subj_id FROM km.relations WHERE doc_id = :d"
    " UNION SELECT obj_id FROM km.relations WHERE doc_id = :d"
)


def link_store(
    engine: Engine,
    *,
    toml: Mapping[str, Any],
    llm: Any | None,
    parts: Parts | None = None,
    replaying: Replaying | None = None,
    record: GvecRecorder | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Every document in the fixed order (ingested_at, doc_id; 1.11), each prepared on a read connection and committed in
    its own transaction, as the stage does. Returns the run's record: the sums and the distinct roots."""
    parts = parts or built_parts()
    total: dict[str, Counter[str]] = {
        "planned": Counter(),
        "committed": Counter(),
        "calls": Counter(),
    }
    roots: dict[str, str] = {}
    with engine.connect() as conn:
        documents = list(conn.execute(_DOCUMENTS_SQL).scalars())
    for doc in documents:
        with engine.connect() as conn:
            ids = list(conn.execute(_DOCUMENT_ROWS_SQL, {"d": doc}).scalars())
            if not ids:
                continue
            work = plan_document(
                conn,
                doc,
                ids,
                toml=toml,
                llm=llm,
                parts=parts,
                release=conn.rollback,
                replaying=replaying,
                record=record,
            )
        with engine.begin() as conn:
            done = commit_work(conn, work)
        for k in ("planned", "committed"):
            total[k].update(done.record[k])
        total["calls"].update(
            {k: int(v) for k, v in done.record["calls"].items() if k != "cache_bypassed"}
        )
        roots.update(done.record["roots"])
        if log is not None:
            log(f"link: document {doc} done ({len(done.applied.merged)} merged)")
    calls = dict(total["calls"])
    return {
        "documents": len(documents),
        "planned": dict(sorted(total["planned"].items())),
        "committed": dict(sorted(total["committed"].items())),
        "calls": {**calls, "cache_bypassed": calls.get("made", 0) == calls.get("uncached", 0)},
        "roots": roots,
        "replayed": replaying is not None,
    }


_FORGET = (
    "UPDATE km.link_decisions SET evidence_lost_at = now() WHERE evidence_lost_at IS NULL AND mode <> 'person'",
    "UPDATE km.entity_distinct SET evidence_lost_at = now() WHERE evidence_lost_at IS NULL"
    " AND source IN ('decision', 'veto')",
)


def fresh_refusals(database: str) -> list[str]:
    """THE NAMES A FRESH START TAKES (RUNBOOK-TEST-SWITCH r2 E-13; REVIEW-L3a-code m-9; REVIEW-L9a-r0 K-6): exactly the
    names a WRITING rebuild with --fresh takes, read by the driver's one allow-list (km.graph.rebuild.driver
    .name_refusals(name, fresh=True)), so that this act and the driver's --fresh can never disagree. TAKEN: a C-G / C-B6
    / C-P copy (km_clone_<x>), T-S13's and the rehearsals' scratch copies (km_scratch_<x>), a lane or test database
    (km_test<...>, its gate shards <db>__gs<i> among them). REFUSED, by code: the working database km, km_e2e, every
    personal store (km_personal, <x>_personal, <x>_pers) and the way back after a swap (km_preswitch_<stamp>,
    km_switch_failed_<stamp>): database.refused_name; any other name: database.not_a_copy; the switch copy in BOTH its
    forms (km_switch_<stamp>, the rehearsal's km_test_<x>__switch_<stamp>): fresh.on_switch_copy (a switch copy replays
    C-G's decisions; it never forgets them, and no line of the switch types `fresh`). INV.03a: on the working database
    the log is the cache and its history. Empty list: taken."""
    from km.graph.rebuild.driver import (
        name_refusals,
    )  # at call time: the driver imports this module at call time too

    return name_refusals(database, fresh=True)


def start_fresh(conn: Connection, *, actor: str, reason: str) -> dict[str, int]:
    """ONE STORE REBUILT AGAIN ON A SCRATCH COPY WITH NO EARLIER DECISION REPLAYED: every machine decision and every machine
    DIFFERENT is marked evidence-lost, so that neither the cache nor V-DIFF reads it; a person's rows stand. REFUSED, before
    any write, on every database :func:`fresh_refusals` refuses, read from the connection's own current_database()."""
    database = str(conn.execute(text("SELECT current_database()")).scalar_one())
    refused = fresh_refusals(database)
    if refused:
        raise ContractViolation(
            f"a fresh start is for a scratch copy, never for {database!r}: {', '.join(refused)}"
        )
    if not reason.strip():
        raise ContractViolation("a fresh start says why")
    lost, distinct = (conn.execute(text(s)).rowcount for s in _FORGET)
    counts = {"link_decisions": lost, "entity_distinct": distinct}
    conn.execute(
        text("INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :x, CAST(:r AS jsonb))"),
        {"a": actor, "x": "graph.link.fresh", "r": json.dumps({"reason": reason, **counts})},
    )
    return counts


# ----------------------------------------------------------------------------------------------- a shadow cell's log

_CELL_SQL = text(
    "WITH RECURSIVE up AS (SELECT c.candidate_id, s.side, s.entity_id FROM km.link_candidates c CROSS JOIN LATERAL"
    " (VALUES ('a', c.entity_a), ('b', c.entity_b)) AS s(side, entity_id) WHERE c.cell = :cell"
    " UNION SELECT up.candidate_id, up.side, e.merged_into FROM up JOIN km.entities e USING (entity_id)"
    " WHERE e.merged_into IS NOT NULL), now AS (SELECT up.* FROM up JOIN km.entities e USING (entity_id)"
    " WHERE e.merged_into IS NULL) SELECT c.*, a.entity_id AS now_a, b.entity_id AS now_b FROM km.link_candidates c"
    " JOIN now a ON a.candidate_id = c.candidate_id AND a.side = 'a'"
    " JOIN now b ON b.candidate_id = c.candidate_id AND b.side = 'b' WHERE a.entity_id <> b.entity_id"
    " ORDER BY c.candidate_id"
)


def _groups(rows: list[Any]) -> list[list[Any]]:
    """The candidate rows by the things they connect: pairs that share no row are committed apart."""
    parent: dict[uuid.UUID, uuid.UUID] = {}

    def find(e: uuid.UUID) -> uuid.UUID:
        while parent.setdefault(e, e) != e:
            e = parent[e]
        return e

    for r in rows:
        parent[find(r.now_a)] = find(r.now_b)
    out: dict[uuid.UUID, list[Any]] = {}
    for r in rows:
        out.setdefault(find(r.now_a), []).append(r)
    return sorted(out.values(), key=lambda g: min((r.name_key_a, r.name_key_b) for r in g))


def apply_cell_from_log(
    engine: Engine,
    cell: str,
    *,
    toml: Mapping[str, Any],
    llm: Any | None = None,
    parts: Parts | None = None,
) -> dict[str, Any]:
    """A SHADOW CELL THAT READS MET IS APPLIED FROM THE LOG (1.5.6): its stored candidate pairs through the one code path. A
    decision is found again by its evidence, so one whose evidence changed since is not applied: with ``llm`` it is decided
    again, without it the pair is left open and counted. The gate, the levers, the root, the vetoes: as in every commit."""
    require(cell, MERGE_CELLS, "merge cell")
    parts = parts or built_parts()
    total: Counter[str] = Counter()
    made = 0
    with engine.connect() as conn:
        groups = _groups(list(conn.execute(_CELL_SQL, {"cell": cell})))
    for group in groups:
        rows = tuple(
            CandidateRow(
                generator=r.generator,
                entity_a=r.now_a,
                entity_b=r.now_b,
                name_key_a=r.name_key_a,
                name_key_b=r.name_key_b,
                language_a=r.language_a,
                language_b=r.language_b,
                cell=r.cell,
                evidence=ledger.evidence_from_json(r.evidence),
                score=r.score,
            )
            for r in group
        )
        ids = tuple(sorted({e for r in rows for e in (r.entity_a, r.entity_b)}, key=str))
        with engine.connect() as conn:
            work = _work(
                conn,
                CandidateBatch(rows),
                ids,
                toml,
                llm,
                parts,
                conn.rollback,
                None,
                None,
                stored_only=True,
            )
        # the rows are the table's own: nothing is proposed here
        work.plan.candidates = ()
        with engine.begin() as conn:
            done = commit_work(conn, work)
        total.update(work.plan.counts)
        total.update(done.applied.counts)
        made += int(done.record["calls"]["made"])
    return {
        "cell": cell,
        "groups": len(groups),
        "counts": dict(sorted(total.items())),
        "calls": made,
    }
