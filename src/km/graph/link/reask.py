"""OPEN PAIRS ARE ASKED AGAIN BY THE INGEST ITSELF (OI-1364, owner R-147-279): `link` jobs without a document.

THE READ. Every document's link commit asks for ONE read (:func:`arm`). It waits until no document is on its way to or in
link (a held one does not count), then takes the pairs with a side the documents linked since the last read touched (every
stored pair the first time, after a gate act, when a cell has come to apply since, or when the scoring sha, the stated
model or [graph.link].year is another), and keeps the OPEN ones (:mod:`km.graph.link.open_pairs`, the one census)
of the cells where the stage would apply an answer now (:func:`km.graph.link.cells.refused_now`): no lit gate, no question.
It queues them in batches.

THE SWITCH: [graph.link].reask (D-3706). Off, no read is asked for, and one in the queue asks nothing.

A BATCH THAT IS STOPPED (a restart, an outage, a crash) goes on where it was: :class:`Kept`, OI-1368.

A BATCH is the stage itself over stored pairs: one plan (:func:`km.graph.link.run._work`), one commit in the job's own
transaction, the same vetoes, gates, locks and records. Batches run side by side over the link workers, each as wide as the
engines take. They queue below every document's job. Pairs that hang together are never in two batches: a join, or the hold
of a name with two editions (OI-1362), is one plan's to see.

IT ENDS. A pair is asked at most once a round; a batch that joined something, or whose rows moved under it, asks for one more
read, at most :data:`ROUNDS` a pass; a pass begins only with a document's link commit. An answer given on the evidence as it
stands is never asked again, but for one that was not heard. A pair answered :data:`ANSWERS_MAX` times, whatever its evidence
was, and still open is left alone here, and so is one called SAME :data:`HELD_MAX` times that a rule keeps unjoined: a
document that names it and `recheck-open` still ask. One that the short first question set aside ([graph.link].short) is
no open pair: only a document that proposes it asks it again (:meth:`km.graph.link.plan._Run.leave_aside`).

A RESTART loses nothing: reads and batches are km.jobs rows (leases, retries and outages are the orchestrator's); what a
batch has not committed is open when the next read looks, and what it was told so far is written down (:class:`Kept`).

WHAT IT DOES NOT SEE until a document touches the pair, or the whole store is read: a pair that a person's act or a removal
opened (an unmerge, a detach, a passage gone). `recheck-open` asks it at once. Ids and counts only."""

from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from sqlalchemy import Connection, text

from km.graph.contract.levers import graph_levers
from km.graph.contract.link import CandidateBatch, LinkPair
from km.graph.contract.rows import CandidateRow, Touched, evidence_hash
from km.graph.contract.vocab import STAGE_LINK
from km.graph.link import ledger
from km.graph.link.apply import ACTOR
from km.graph.link.cells import Switches, read_gates, refusal, refused_now, stated, switches
from km.graph.link.decide import Serve, configure
from km.graph.link.open_pairs import Pair, open_steps
from km.graph.link.plan import Step
from km.graph.link.run import Linked, LinkWork, Parts, _work, commit_work
from km.graph.subjects.listed import reconcile_touched
from km.orchestrator.hold import HELD_SQL

__all__ = [
    "Read",
    "arm",
    "arm_after",
    "cells_asked",
    "commit_read",
    "is_open_job",
    "pairs_of",
    "plan_batch",
    "read_open",
    "status",
]

#: the payload's key: {"round", "after"} a read, {"round", "pass", "pairs"} a batch
KEY: Final = "open"
#: ... and beside a batch's pairs once it has committed: it put no question and joined nothing (a name that waits for an
#: edition the model is not heard on, OI-1362), so the next read does not go through its pairs again for it
IDLE: Final = "idle"
#: km.jobs claims by priority then id, and a document may be submitted at any priority: the column's last value
PRIORITY: Final = 2**31 - 1
#: a read that must wait is looked at again this much later, each time twice as late, up to the second; the last document's
#: commit wakes it at once
WAIT_S: Final = 300
WAIT_MAX_S: Final = 1800
#: pairs a batch, one plan and one commit; pairs that hang together stay in one batch however many they are
BATCH: Final = 400
#: pairs of one slice of the census: it bounds the read's memory
SLICE: Final = 10_000
#: reads a pass: what the first round joined or found moved is looked at twice more
ROUNDS: Final = 3
#: answers a pair gets, over all evidence, before this path leaves it alone: each mention a popular name gains re-opens
#: all of its undecided pairs, and an answer that was UNSURE this often is the less likely to change the next time
ANSWERS_MAX: Final = 5
#: ... and answers SAME that nothing stood against and that made no join: a rule holds such a pair, not a missing answer
HELD_MAX: Final = 2

#: km.jobs.reason_code of a read that is done: only the first moves the mark the next read starts from
READ: Final = "LINK_OPEN_READ"
WAITED: Final = "LINK_OPEN_WAITED"
DARK: Final = "LINK_OPEN_NO_CELL"

_NIL = "'00000000-0000-0000-0000-000000000000'::uuid"
#: the link jobs without a document, by jobs_dedupe_uniq's own expression
_MINE = f"stage = '{STAGE_LINK}' AND COALESCE(doc_id, {_NIL}) = {_NIL} AND payload ? '{KEY}'"
_BATCH = f"payload -> '{KEY}' ? 'pairs'"


def is_open_job(payload: Mapping[str, Any]) -> bool:
    return isinstance(payload.get(KEY), Mapping)


def pairs_of(payload: Mapping[str, Any]) -> list[Pair] | None:
    """A batch's pairs; ``None``: the job is a read."""
    raw = payload[KEY].get("pairs")
    return None if raw is None else [frozenset(map(uuid.UUID, p)) for p in raw]


# ------------------------------------------------------------------------------------------------------- when it runs

#: one arm a status, so that each has its partial index (jobs_pick_idx, jobs_running_idx)
_BUSY_SQL = text(
    "SELECT "
    + " OR ".join(
        f"EXISTS (SELECT 1 FROM km.jobs WHERE status = '{s}' AND stage = ANY(CAST(:stages AS text[]))"
        f" AND doc_id IS NOT NULL AND job_id <> :me AND NOT {HELD_SQL})"
        for s in ("queued", "running")
    )
    + f" OR EXISTS (SELECT 1 FROM km.jobs WHERE status = 'queued' AND {_MINE} AND {_BATCH} AND job_id <> :me)"
    + f" OR EXISTS (SELECT 1 FROM km.jobs WHERE status = 'running' AND {_MINE} AND job_id <> :me)"
)
_WAKE_SQL = text(
    "UPDATE km.jobs SET run_after = CASE WHEN :wait = 0 THEN now()"
    " ELSE GREATEST(run_after, now() + make_interval(secs => :wait)) END WHERE status = 'queued'"
    f" AND {_MINE} AND NOT {_BATCH} AND CAST(payload -> '{KEY}' ->> 'round' AS int) <= :round"
)
_AFTER_SQL = text(
    f"SELECT COALESCE(max(job_id), 0) FROM km.jobs WHERE {_MINE} AND NOT {_BATCH} AND status <> 'queued'"
)


def busy(conn: Connection, me: int) -> bool:
    """Is a document on its way to or in link, or is another job of this path at work? ``me``: the job that asks."""
    from km.orchestrator.stages import ALL_STAGES

    upto = list(ALL_STAGES[: ALL_STAGES.index(STAGE_LINK) + 1])
    return bool(conn.execute(_BUSY_SQL, {"stages": upto, "me": me}).scalar_one())


def arm(conn: Connection, me: int, round_: int = 1, *, waited: int = 0) -> None:
    """One read stands in the queue: at once when nothing else is on its way, else in :data:`WAIT_S`, put off again by each
    later commit. THE LAST STATEMENT of the caller's writes: two commits meet on one row. Two last commits that each see
    the other running leave a read that comes :data:`WAIT_S` later, never none. ``waited``: how often this read has been
    looked at in vain: twice as late each time (a document that stands for days costs a row every half hour)."""
    from km.orchestrator.core import enqueue

    wait = min(WAIT_S * 2**waited, WAIT_MAX_S) if busy(conn, me) else 0
    if conn.execute(_WAKE_SQL, {"wait": wait, "round": round_}).rowcount:
        return
    # `after`, the last read that left the queue: equal for commits side by side (the dedupe leaves one), new after it
    said: dict[str, Any] = {"round": round_, "after": conn.execute(_AFTER_SQL).scalar_one()}
    payload = {KEY: said | ({"waited": waited} if waited else {})}
    if enqueue(conn, STAGE_LINK, payload=payload, priority=PRIORITY) and wait:
        conn.execute(_WAKE_SQL, {"wait": wait, "round": round_})


def cells_asked(conn: Connection, toml: Mapping[str, Any]) -> set[str]:
    """The cells whose open pairs this path asks: where the stage would apply an answer now."""
    return _taking(conn, switches(toml), configure(toml))


def arm_after(conn: Connection, me: int, toml: Mapping[str, Any]) -> None:
    """A document's link commit: a read is owed where the stage would apply an answer in some cell."""
    if cells_asked(conn, toml):
        arm(conn, me)


# ----------------------------------------------------------------------------------------------------------- the read


@dataclass
class Read:
    #: a job's reason code: what this read came to
    outcome: str
    round: int
    #: how often it has waited, this time included
    waited: int = 0
    batches: list[list[Pair]] = field(default_factory=list)
    counts: dict[str, Any] = field(default_factory=dict)
    #: what the next read compares itself with (the scoring sha, the stated models, the cells), kept in the job's payload
    under: dict[str, list[str]] = field(default_factory=dict)


_MARK_SQL = text(
    f"SELECT job_id, started_at, payload -> '{KEY}' -> 'under' AS under FROM km.jobs WHERE {_MINE} AND status = 'done' AND reason_code = '{READ}'"
    " ORDER BY job_id DESC LIMIT 1"
)
_GATE_ACT_SQL = text(
    "SELECT EXISTS (SELECT 1 FROM km.adjudication_gates WHERE scope LIKE 'merge:%' AND written_at > :since)"
)
_LINKED_SQL = text(
    f"SELECT DISTINCT doc_id FROM km.jobs WHERE stage = '{STAGE_LINK}' AND doc_id IS NOT NULL AND status = 'done'"
    " AND finished_at >= :since"
)
#: the rows of these documents; the list is handed over, so that the planner knows how few they are
_ROWS_OF_SQL = text(
    "SELECT entity_id AS id FROM km.entity_mentions WHERE doc_id = ANY(CAST(:d AS uuid[])) AND entity_id IS NOT NULL"
    " UNION SELECT entity_id FROM km.claims WHERE doc_id = ANY(CAST(:d AS uuid[])) AND entity_id IS NOT NULL"
    " UNION SELECT subj_id FROM km.relations WHERE doc_id = ANY(CAST(:d AS uuid[]))"
    " UNION SELECT obj_id FROM km.relations WHERE doc_id = ANY(CAST(:d AS uuid[]))"
)
_BATCHED_SQL = text(
    f"SELECT DISTINCT CAST(e.id AS uuid) FROM km.jobs CROSS JOIN LATERAL"
    f" jsonb_array_elements(payload -> '{KEY}' -> 'pairs') AS p(pair)"
    f" CROSS JOIN LATERAL jsonb_array_elements_text(p.pair) AS e(id) WHERE {_MINE} AND {_BATCH} AND job_id > :mark"
    f" AND NOT payload -> '{KEY}' ? '{IDLE}'"
)


#: The rows of each SAME that waits for an edition (:data:`ledger.WAITS`) where the model has said something of one of them
#: since: a document may have named the edition alone. One pass over the log.
_WAITED_FOR_SQL = text(
    "WITH d AS MATERIALIZED (SELECT entity_a AS a, entity_b AS b,"
    f" (replicates ->> '{ledger.WAITS}') IS NOT NULL AS waits, decided_at >= :since AS new FROM km.link_decisions"
    f" WHERE veto IS NULL AND {ledger.COMMITTED_SQL.format('')}"
    f" AND (decided_at >= :since OR (replicates ->> '{ledger.WAITS}') IS NOT NULL))"
    " SELECT unnest(ARRAY[w.a, w.b]) FROM d w WHERE w.waits AND EXISTS (SELECT 1 FROM d n WHERE n.new AND NOT n.waits"
    " AND (n.a IN (w.a, w.b) OR n.b IN (w.a, w.b)))"
)


def _touched(conn: Connection, mark: Any, *, editions: bool) -> set[uuid.UUID]:
    """What the documents linked since the last read hold, and what the batches since then were about; ``editions`` (the year
    rule of OI-1362 is on): the names whose held SAME may be settled now."""
    docs = list(conn.execute(_LINKED_SQL, {"since": mark.started_at}).scalars())
    rows = conn.execute(_ROWS_OF_SQL, {"d": docs}).scalars().all()
    ids = {*rows, *conn.execute(_BATCHED_SQL, {"mark": mark.job_id}).scalars()}
    if editions:
        ids |= set(conn.execute(_WAITED_FOR_SQL, {"since": mark.started_at}).scalars())
    return set(ledger.standing(conn, ids).values())


_UNDER_SQL = text(
    f"UPDATE km.jobs SET payload = jsonb_set(payload, '{{{KEY},under}}', CAST(:u AS jsonb)) WHERE job_id = :me"
)


def _under(on: Switches, serve: Serve, taking: set[str]) -> dict[str, list[str]]:
    models = sorted(f"{e}={r}" for e, r in stated(serve).roots.items())
    # the year rule says which pairs reach the model (OI-1362): under another one other pairs are open
    asks = [serve.scoring_sha, f"year={on.levers.link_year}", *models]
    return {"serve": asks, "cells": sorted(taking)}


def _covers(was: Mapping[str, Any] | None, now: Mapping[str, list[str]]) -> bool:
    """Did the last read look at every cell of today's, on today's scoring sha, year rule and models? Else it left pairs unread that
    no document has touched since."""
    return (
        was is not None and was["serve"] == now["serve"] and set(now["cells"]) <= set(was["cells"])
    )


def _taking(conn: Connection, on: Switches, serve: Serve) -> set[str]:
    """The cells where the stage would apply an answer now; none while [graph.link].reask is off."""
    if not on.levers.link_reask:
        return set()
    now, gates = stated(serve), read_gates(conn)
    return {c for c in gates if refused_now(c, gates[c], on, serve.scoring_sha, now) is None}


def read_open(
    conn: Connection,
    me: int,
    payload: Mapping[str, Any],
    *,
    toml: Mapping[str, Any],
    parts: Parts,
    release: Callable[[], None],
    heartbeat: Callable[[], None],
) -> Read:
    """No write and no model call."""
    round_ = int(payload[KEY]["round"])
    if busy(conn, me):
        return Read(WAITED, round_, int(payload[KEY].get("waited", 0)) + 1)
    on, serve = switches(toml), configure(toml)
    taking = _taking(conn, on, serve)
    if not taking:
        return Read(DARK, round_)
    mark = conn.execute(_MARK_SQL).first()
    ids: set[uuid.UUID] | None = None
    under = _under(on, serve, taking)
    if (
        mark is not None
        and _covers(mark.under, under)
        and not conn.execute(_GATE_ACT_SQL, {"since": mark.started_at}).scalar()
    ):
        ids = _touched(conn, mark, editions=on.levers.link_year == "both")
    pairs = sorted(ledger.pairs_near(conn, ids), key=lambda p: sorted(map(str, p)))
    counts: Counter[str] = Counter()
    left: list[Pair] = []
    for start in range(0, len(pairs), SLICE):
        steps, aside = open_steps(
            conn, on, parts, serve, taking, only=set(pairs[start : start + SLICE])
        )
        if aside:
            counts["set_aside"] += len(aside)
        answers = ledger.answers_so_far(conn, [_ids(s) for s in steps], serve.scoring_sha)
        for s, got in zip(steps, answers, strict=True):
            if got.same_unjoined >= HELD_MAX:
                counts["held"] += 1
            elif got.times >= ANSWERS_MAX:
                counts["left_alone"] += 1
            else:
                counts[f"open.{s.cell}"] += 1
                left.append(_ids(s))
        release()
        heartbeat()
    batches = batched(left)
    said = {"looked_at": len(pairs), "whole_store": ids is None, "batches": len(batches), **counts}
    return Read(READ, round_, batches=batches, counts=said, under=under)


def _ids(s: Step) -> Pair:
    return s.a.ids | s.b.ids


def batched(pairs: Iterable[Pair]) -> list[list[Pair]]:
    """Pairs that share a thing, directly or through others, are ONE batch's: side by side, a join in one would move a row
    of another's, and neither would see that a name is called one with two editions (OI-1362)."""
    parent: dict[uuid.UUID, uuid.UUID] = {}

    def find(e: uuid.UUID) -> uuid.UUID:
        while parent.setdefault(e, e) != e:
            parent[e] = parent[parent[e]]
            e = parent[e]
        return e

    pairs = list(pairs)
    for x, y in pairs:
        parent[find(x)] = find(y)
    groups: dict[uuid.UUID, list[Pair]] = {}
    for p in pairs:
        groups.setdefault(find(next(iter(p))), []).append(p)
    out: list[list[Pair]] = [[]]
    for group in sorted(groups.values(), key=len, reverse=True):
        if out[-1] and len(out[-1]) + len(group) > BATCH:
            out.append([])
        out[-1].extend(group)
    return [b for b in out if b]


def _refuse_stale(conn: Connection, work: LinkWork) -> int:
    """After the plan's commit, under its locks: the mode of each is read as the commit reads it."""
    if not work.plan.stale_before:
        return 0
    on, gates = switches(work.toml), read_gates(conn)
    modes: dict[str, list[int]] = {}
    for s in work.plan.stale_before:
        sha, root = s.scored.scoring_sha, s.scored.engine_root
        why = refusal(s.cell, gates.get(s.cell), on, scoring_sha=sha, engine_root=root)
        modes.setdefault("shadow" if why else "apply", []).append(s.decision_id)
    return sum(ledger.refuse_saved(conn, ids, "stale", mode=m) for m, ids in modes.items())


def _open(read: Read) -> dict[str, int]:
    return {k.removeprefix("open."): n for k, n in read.counts.items() if k.startswith("open.")}


def commit_read(conn: Connection, me: int, read: Read) -> None:
    from km.orchestrator.core import enqueue

    if read.outcome == WAITED:
        arm(conn, me, read.round, waited=read.waited)
        return
    for batch in read.batches:
        pairs = [sorted(map(str, p)) for p in batch]
        payload = {KEY: {"round": read.round, "pass": me, "pairs": pairs}}
        enqueue(conn, STAGE_LINK, payload=payload, priority=PRIORITY)
    if read.outcome == READ:
        conn.execute(_UNDER_SQL, {"me": me, "u": json.dumps(read.under | {"open": _open(read)})})
        # no batch runs or waits (:func:`busy`) and none is owed: no answer that was written down is asked for again
        gone = 0 if read.batches else ledger.drop_marks(conn, me)
        said = {"act": "read", "job_id": me, "round": read.round, "marks_deleted": gone}
        _audit(conn, said | read.counts)


# ---------------------------------------------------------------------------------------------------------- the batch


def plan_batch(
    conn: Connection,
    me: int,
    pairs: Sequence[Pair],
    *,
    toml: Mapping[str, Any],
    llm: Any,
    parts: Parts,
    release: Callable[[], None],
    heartbeat: Callable[[], None],
) -> LinkWork:
    """The pairs that are still open, as they stand now, through the stage's own plan, which writes its answers down as they
    come (:class:`Kept`): the only writes before the commit."""
    on, serve = switches(toml), configure(toml)
    now = ledger.standing(conn, {e for p in pairs for e in p})
    today = {frozenset(now[e] for e in p if e in now) for p in pairs}
    steps, _ = open_steps(
        conn, on, parts, serve, _taking(conn, on, serve), only={p for p in today if len(p) == 2}
    )
    rows = tuple(_row(s) for s in steps)
    ids = tuple(sorted({e for s in steps for e in _ids(s)}, key=str))
    kept = Kept(conn, me, ledger.saved_answers(conn, serve.scoring_sha), release)
    work = _work(
        conn, CandidateBatch(rows), ids, toml, llm, parts, release, heartbeat, None,
        stored_only=True, ask_unheard=True, progress=kept,
    )  # fmt: skip
    # a round that was cut short says nothing of the rounds that would have followed
    if not work.plan.counts["serve_moved"]:
        work.plan.stale_before = kept.stale(work.plan.steps)
    work.plan.candidates = ()  # the rows are the table's own: nothing is proposed here
    return work


_ALONE_SQL = text(
    f"SELECT NOT EXISTS (SELECT 1 FROM km.jobs WHERE status = 'running' AND stage = '{STAGE_LINK}' AND job_id <> :me)"
    f" AND NOT EXISTS (SELECT 1 FROM km.jobs WHERE status = 'queued' AND stage = '{STAGE_LINK}' AND job_id <> :me"
    f" AND run_after <= now() AND NOT {HELD_SQL})"
)


@dataclass
class Kept:
    """A BATCH THAT WAS STOPPED GOES ON (OI-1368; :class:`km.graph.link.plan.Progress`). Each answer is a row of the log
    marked :data:`ledger.NOT_COMMITTED`, written in a short transaction of its own: open work for every reader but a batch's
    plan. The next try goes through the same rounds and asks only what is not there; so does the next pass's batch when
    this one failed for good. An answer is found by its evidence, its scoring sha and its model: a side that moved, or
    another model, asks again. The joins are the one commit's alone, and it asks everything again under the locks.

    WHAT IS LEFT: two tries at once (a job taken from a worker that still ran) each write their own rows, and one of them
    commits; a question may not come again. A read that finds no pair to ask deletes the marked rows older than itself."""

    conn: Connection
    me: int
    saved: dict[ledger.SavedKey, ledger.Saved]
    release: Callable[[], None]

    def find(self, s: Step, root: str) -> ledger.Saved | None:
        return self.saved.get(ledger.saved_key(_pair(s), s.cell, root))

    def keep(self, steps: Sequence[Step]) -> list[int]:
        from km.common.db import get_engine

        self.release()  # the plan's own connection stays checked out, in no transaction: this is the worker's second
        with get_engine().begin() as conn:
            return [
                ledger.save_answer(
                    conn,
                    _pair(s),
                    cell=s.cell,
                    verdict=str(s.verdict),
                    scored=s.scored,
                    job=self.me,
                )
                for s in steps
            ]

    def alone(self) -> bool:
        said = bool(self.conn.execute(_ALONE_SQL, {"me": self.me}).scalar_one())
        self.release()
        return said

    def stale(self, steps: Sequence[Step]) -> tuple[ledger.Saved, ...]:
        """The answers of an earlier try on pairs that this plan has an outcome for on OTHER evidence: a side moved while the
        batch was stopped. Any other answer that was not used (its cell is dark now, the model is another) stays as it is,
        marked: refused, it would settle a pair on which nothing was done."""
        asked: dict[Pair, set[str]] = {}
        for s in steps:
            asked.setdefault(_ends(s), set()).add(evidence_hash(s.evidence))
        return tuple(
            r
            for (ids, _names, _cell, on, _root), r in self.saved.items()
            if ids in asked and on not in asked[ids]
        )


def _ends(s: Step) -> Pair:
    return frozenset((s.a.head.entity_id, s.b.head.entity_id))


def _pair(s: Step) -> LinkPair:
    return LinkPair(s.a.side(), s.b.side(), s.generators, s.evidence)


def _row(s: Step) -> CandidateRow:
    a, b = s.a.head, s.b.head
    assert a.key is not None and b.key is not None  # the census leaves a side without one out
    return CandidateRow(
        generator=s.generators[0],
        entity_a=a.entity_id,
        entity_b=b.entity_id,
        name_key_a=a.key[1],
        name_key_b=b.key[1],
        language_a=a.language,
        language_b=b.language,
        cell=s.cell,
        evidence=s.evidence,
    )


_IDLE_SQL = text(
    f"UPDATE km.jobs SET payload = jsonb_set(payload, '{{{KEY},{IDLE}}}', 'true'::jsonb) WHERE job_id = :me"
)


def commit_batch(conn: Connection, me: int, payload: Mapping[str, Any], work: LinkWork) -> Linked:
    done = commit_work(conn, work)
    got = done.applied.counts
    before = _refuse_stale(conn, work)
    # OI-1349: a merge can leave a name one live holder; the survivors are locked by the commit, and no entity lock follows
    survivors = {done.applied.now(w) for w in done.applied.merged.values()}
    listed = reconcile_touched(
        conn, Touched(rows=survivors), actor=ACTOR, levers=graph_levers(work.toml)
    )
    _audit(
        conn,
        {
            "act": "batch",
            "job_id": me,
            "round": payload[KEY]["round"],
            "pass": payload[KEY]["pass"],
            **done.record,
            "listed": listed,
            "stale_before_a_stop": before,
        },
    )
    # every pair of it was looked at and only waits: a round that was dropped, or a cell that takes nothing now, is no such batch
    steps = work.plan.steps
    if len(steps) >= len(payload[KEY]["pairs"]) and all(s.hit and s.waits for s in steps):
        conn.execute(_IDLE_SQL, {"me": me})
    if done.applied.merged or got["stale"] + got["not_live"] > got["different_kept"]:
        round_ = int(payload[KEY]["round"]) + 1
        if round_ <= ROUNDS:
            arm(conn, me, round_)
            return done
    # nothing of its own is owed; a read that another batch asked for need not wait on once this one was the last
    conn.execute(_WAKE_SQL, {"wait": WAIT_S if busy(conn, me) else 0, "round": ROUNDS})
    return done


def _audit(conn: Connection, ref: Mapping[str, Any]) -> None:
    conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, 'graph.link.open', CAST(:r AS jsonb))"
        ),
        {"a": ACTOR, "r": json.dumps(ref, sort_keys=True)},
    )


# --------------------------------------------------------------------------------------------------------- km status

_STATUS_SQL = text(
    f"WITH mine AS (SELECT job_id, status, reason_code, run_after, finished_at, payload -> '{KEY}' AS o FROM km.jobs"
    f" WHERE {_MINE}), last AS (SELECT * FROM mine WHERE NOT o ? 'pairs' AND status = 'done' AND reason_code = '{READ}'"
    " ORDER BY job_id DESC LIMIT 1)"
    " SELECT (SELECT job_id FROM last) AS read_id, (SELECT finished_at FROM last) AS read_at,"
    " (SELECT CAST(o ->> 'round' AS int) FROM last) AS round, (SELECT o -> 'under' -> 'open' FROM last) AS open,"
    " count(*) FILTER (WHERE NOT o ? 'pairs' AND status = 'queued') AS waiting,"
    " count(*) FILTER (WHERE NOT o ? 'pairs' AND status = 'running') AS reading,"
    " count(*) FILTER (WHERE NOT o ? 'pairs' AND status = 'failed' AND job_id > COALESCE((SELECT job_id FROM last), 0))"
    "   AS reads_failed,"
    " count(*) FILTER (WHERE o ->> 'pass' = (SELECT job_id::text FROM last)) AS batches,"
    " count(*) FILTER (WHERE o ->> 'pass' = (SELECT job_id::text FROM last) AND status = 'done') AS batches_done,"
    " count(*) FILTER (WHERE o ->> 'pass' = (SELECT job_id::text FROM last) AND status = 'failed') AS batches_failed"
    " FROM mine"
)


def status(conn: Connection, toml: Mapping[str, Any]) -> tuple[bool, str]:
    """``(is something wrong, one line)`` for `km status`: the queue and what the last read found, one read of km.jobs. The
    open pairs as they stand now are the census's (`km status --open-pairs`)."""
    r = conn.execute(_STATUS_SQL).one()
    parts = [] if graph_levers(toml).link_reask else ["OFF ([graph.link].reask = false)"]
    if r.read_id is not None:
        found = r.open or {}
        cells = ", ".join(f"{c} {n}" for c, n in sorted(found.items()))
        parts.append(
            f"last read {r.read_at:%Y-%m-%d %H:%M}Z (round {r.round}): {sum(found.values())} pairs to ask"
            + (f" ({cells})" if cells else "")
            + f"; {r.batches_done} of {r.batches} batches done"
        )
        if r.batches_failed:
            parts.append(
                f"{r.batches_failed} batches FAILED (their pairs stay open for the next read)"
            )
    if r.reads_failed:
        parts.append(f"{r.reads_failed} reads FAILED")
    if r.reading:
        parts.append("reading now")
    if r.waiting:
        parts.append("a read is queued (it waits for the documents still on their way to link)")
    return bool(r.batches_failed or r.reads_failed), "; ".join(
        parts
    ) or "no document linked since this was built"
