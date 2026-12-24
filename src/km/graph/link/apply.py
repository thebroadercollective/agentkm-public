"""THE COMMIT OF A PLAN (DESIGN-KG r1.6 1.5.4, 1.5.6, 1.5.7; CONTRACT-K3 3.8): in the caller's one transaction, the candidate
rows, the decisions, the recorded DIFFERENTs and the merges, each merge by :func:`km.claims.merge.merge_entities` with its
reversal record.

WHAT IS ASKED AGAIN, UNDER THE LOCKS, BEFORE ANYTHING IS WRITTEN: that both rows are what the plan read (a row that moved
since is STALE: no join about it is applied, and the pair is OPEN again; a DIFFERENT is recorded all the same, as it would
stand had this commit come before the act that moved the row, OI-1364: :meth:`_Commit._holds`); the code vetoes, on the
sides as they stand; the cell's gate, the levers' word, the decision's scoring sha and root (:func:`km.graph.link.cells.refusal`);
that no person took the two apart.

LOCK ORDER: the gates (shared), then every row of the plan, sorted: the M31 locks of every other writer, in their order. So
a person's unmerge, a removal and another document's commit wait, or are seen.

NO CALL AND NO CONFIGURATION READ HAPPENS HERE BUT THE CALLER'S: the levers are the job's own view."""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final

from sqlalchemy import Connection, text

from km.claims.merge import _lock_entities, merge_entities
from km.graph.contract.levers import GraphLevers, graph_levers
from km.graph.contract.link import EVIDENCE_VETOES, LinkPair, VetoRun
from km.graph.contract.rows import Evidence
from km.graph.contract.vocab import NO_KEYED_ALIAS
from km.graph.errors import MergeRefusedByPerson
from km.graph.link import ledger
from km.graph.link.cells import (
    NO_DISTINCT_ROWS,
    CellGate,
    Switches,
    lock_gates,
    read_gates,
    refusal,
)
from km.graph.link.distinct import record_machine_different, stands
from km.graph.link.plan import Plan, Step, dated, other_year
from km.graph.link.sides import Row, Whole, read_rows, survivor
from km.graph.link.without_facts import look_again

__all__ = [
    "ACTOR",
    "NO_DISTINCT_ROWS",
    "Applied",
    "IdentityFlags",
    "commit_plan",
    "pairs_owed",
    "survivors",
]

#: The link stage's actor: a machine's (km.claims.adjudication.actors.is_machine_actor), and not a filed-item campaign's.
ACTOR: Final = "system:graph-link"
#: The plane of the filed items merged no pair whose smaller side had more facts than this (writeback.py, P-6 (b)). Lifted
#: under a cell's gate; the merges above it are counted apart (R1-G1's named stratum).
OLD_FACT_CAP: Final = 2


@dataclass(frozen=True)
class IdentityFlags:
    """What every merge and unmerge is handed: the three flags as resolve reads them (OI-204, OI-147, OI-487), and the
    caller's [graph] levers (D-2268)."""

    fold: bool = False
    intervals: bool = False
    canon: bool = False
    graph: GraphLevers | None = None

    @classmethod
    def read(cls, toml: Mapping[str, Any]) -> IdentityFlags:
        from km.claims.compare import interval_compare_enabled
        from km.claims.resolve import _polarity_fold_enabled
        from km.claims.value_canon import value_canon_enabled

        t = dict(toml)
        return cls(
            _polarity_fold_enabled(t),
            interval_compare_enabled(t),
            value_canon_enabled(t),
            graph_levers(t),
        )

    def kw(self) -> dict[str, bool]:
        return {"fold": self.fold, "intervals": self.intervals, "canon": self.canon}


@dataclass
class Applied:
    """The merges made, as {the row merged away: the row it is part of now}."""

    merged: dict[uuid.UUID, uuid.UUID] = field(default_factory=dict)
    counts: Counter[str] = field(default_factory=Counter)

    def now(self, e: uuid.UUID) -> uuid.UUID:
        while e in self.merged:
            e = self.merged[e]
        return e


def pairs_owed(conn: Connection, pair: LinkPair) -> tuple[LinkPair, ...]:
    """THE SEAT OF A LATER RULE (D-2262; FRAGMENT-P-ANCHOR R-5): the pairs that must be decided before this SAME may be
    applied. None today. A pair that is owed another one is not merged; it is counted."""
    return ()


_PASSAGES_SQL = text("SELECT count(*) FROM km.chunks WHERE chunk_id = ANY(CAST(:c AS uuid[]))")


def commit_plan(
    conn: Connection,
    plan: Plan,
    *,
    on: Switches,
    vetoes: VetoRun,
    flags: IdentityFlags,
    also_lock: Iterable[uuid.UUID] = (),
) -> Applied:
    """``also_lock``: rows the caller writes later in this transaction (the listed-only attach targets of the stage,
    OI-1299), M31-locked in the same one sorted pass as the plan's rows."""
    out = Applied()
    if not plan.candidates and not plan.steps:
        _lock_entities(conn, list(also_lock))  # nothing else is held yet: waiting here is safe
        return out
    lock_gates(conn)
    # OI-1362: the names of one series too, so that a job that is telling the store of an edition of one is waited for
    names = {e for s in plan.steps if s.join for e in s.names}
    _lock_entities(conn, sorted({*plan.states, *also_lock, *names}, key=str))
    gates = read_gates(conn)
    today = read_rows(conn, plan.states)
    stale = {e for e, was in plan.states.items() if e not in today or today[e].state != was}
    since = _said_since(conn, plan, names)  # before this commit writes its own
    candidate_ids = ledger.write_candidates(conn, plan.candidates)
    _Commit(conn, plan, on, vetoes, flags, gates, stale, candidate_ids, out, since).run()
    return out


def _said_since(
    conn: Connection, plan: Plan, names: set[uuid.UUID]
) -> list[tuple[uuid.UUID, Whole, bool]]:
    """Nothing is read where the plan let no undated name join a dated thing: always so under [graph.link].year = "either"."""
    if not names:
        return []
    new = [
        p
        for p in ledger.may_be_one(conn, names)
        if (p.asked, p.other, p.called_same) not in plan.may_be and p.cell not in NO_DISTINCT_ROWS
    ]
    rows = read_rows(conn, {p.other for p in new})
    return [(p.asked, Whole.of(rows[p.other]), p.called_same) for p in new if p.other in rows]


@dataclass
class _Commit:
    conn: Connection
    plan: Plan
    on: Switches
    vetoes: VetoRun
    flags: IdentityFlags
    gates: Mapping[str, CellGate]
    stale: set[uuid.UUID]
    candidate_ids: Mapping[tuple[frozenset[uuid.UUID], str], int]
    out: Applied
    #: what another commit has said of :attr:`Step.names` since the plan read the store: (the name, the other thing, SAME)
    since: Sequence[tuple[uuid.UUID, Whole, bool]] = ()
    joins: set[int] = field(default_factory=set)
    #: the steps whose shown witnesses are no longer what the plan read
    unseen: frozenset[int] = frozenset()
    #: the pairs of the plan's rows a person took apart, as they stood when this commit had its locks
    apart: frozenset[frozenset[uuid.UUID]] = frozenset()

    def run(self) -> None:
        # OI-1329: ONCE A COMMIT, over every row of the plan: the read passes every merge the store ever made, so a step
        # must not ask it. The rows are locked: no person's act on one of them lands before this commit ends.
        self.apart = ledger.taken_apart(self.conn, sorted(self.plan.states, key=str))
        # ALL OF THEM BEFORE THE FIRST WRITE, over the sides AS PLANNED: a join this commit makes itself changes the rows
        # (its names, identifiers and facts are one row's then), and is no change of what the model was shown.
        self.unseen = frozenset(i for i, s in enumerate(self.plan.steps) if self._unseen(s))
        for i, step in enumerate(self.plan.steps):
            if not step.needs <= self.joins:
                # a join that made one of its sides was refused: the thing it is about does not exist
                self.out.counts["about_a_join_not_made"] += 1
                self._log_answer(step, "about_a_join_not_made")
            else:
                self._step(i, step)

    def _unseen(self, s: Step) -> bool:
        """Read again under the locks, unbound neighbours and raw windows too."""
        if s.witnesses is None or self.stale & (s.a.ids | s.b.ids):
            return False
        from km.graph.link.witnesses import select_witnesses

        return select_witnesses(self.conn, s.a, s.b, self.on.levers) != s.witnesses

    def _step(self, i: int, s: Step) -> None:
        counts = self.out.counts
        ids = [self.out.now(w.head.entity_id) for w in (s.a, s.b)]
        rows = read_rows(self.conn, ids)
        a, b = (rows.get(e) for e in ids)
        if ids[0] == ids[1]:
            counts["one_row_now"] += 1
            self._log_answer(s, "one_row_now")
            return
        if a is None or b is None or a.merged or b.merged:
            counts["not_live"] += 1
            if not self._holds(s, a, b, "not_live"):
                self._log_answer(s, "not_live")
            return
        if a.key is None or b.key is None:
            counts[NO_KEYED_ALIAS] += 1
            self._log_answer(s, NO_KEYED_ALIAS)
            return
        pair = LinkPair(Whole.of(a).side(), Whole.of(b).side(), s.generators, s.evidence)
        # a decision is written as it was taken, under the names the log is asked by
        decided = LinkPair(s.a.side(), s.b.side(), s.generators, s.evidence)
        stale = i in self.unseen or bool(self.stale & (s.a.ids | s.b.ids))
        # a veto is code over the sides as they stand now, so a row that moved since does not matter to it
        hit = self.vetoes(self.conn, pair, self.on.levers)
        # an answer given without the facts gives way here as it did in the plan (km.graph.link.without_facts)
        hit, _ = look_again(self.conn, pair, self.on.levers, hit)
        if hit is not None:
            self._vetoed(pair, hit.veto, s)
            self._log_answer(s, hit.veto)
        elif s.veto is not None:
            counts["veto_gone"] += 1  # open again: the next document that names it asks
        elif stale:
            # the answer stands in the log for the evidence it was given on; no join is made on it
            counts["stale"] += 1
            if not self._holds(s, a, b, "stale"):
                self._log_answer(s, "stale")
        elif self._taken_apart(a.entity_id, b.entity_id):
            counts["a_person_took_it_apart"] += 1
            self._log_answer(s, "a_person_took_it_apart")
        else:
            self._decided(i, pair, decided, s, a, b)

    def _holds(self, s: Step, a: Row | None, b: Row | None, though: str) -> bool:
        """THE MODEL'S DIFFERENT GIVEN BEFORE A SIDE MOVED IS A DIFFERENT (1.5.4: one against a part is against the whole). Another
        act bound a mention to a side, or merged the side away, between the plan and these locks; in the other order this
        commit would have recorded it, and the act would have found it standing. Thrown away, the pair as it stands now
        has no answer and nothing asks it. NOT where the order would matter: the two are one thing now, or a side is gone;
        neither row is itself still a thing (both are parts of rows this commit has not locked, which may be joined
        meanwhile); a passage the answer was given on is gone; a side SHRANK (:meth:`_within`). A code veto is no answer:
        it is asked again of the rows as they stand. True: recorded, and the row says ``though`` which move."""
        if s.veto is not None or s.verdict != "different" or s.cell in NO_DISTINCT_ROWS:
            return False
        if a is None or b is None:
            return False
        if a.merged and b.merged:
            return False
        now = [stands(self.conn, r.entity_id, live=True) for r in (a, b)]
        if now[0] is None or now[1] is None or now[0] == now[1]:
            return False
        if not (self._within(s.a, now[0]) and self._within(s.b, now[1])):
            return False
        chunks = list(s.evidence.all_chunk_ids())
        if self.conn.execute(_PASSAGES_SQL, {"c": chunks}).scalar_one() != len(set(chunks)):
            return False
        self.out.counts["different_kept"] += 1
        decision = self._record_different(s, frozenset((now[0], now[1])))
        # the note is about this commit's own row, never one an earlier commit wrote
        if s.hit is None or decision != s.hit.decision_id:
            ledger.note_kept(self.conn, decision, though)
        return True

    def _within(self, was: Whole, root: uuid.UUID) -> bool:
        """Is all that the model saw on this side still in the row it is part of now: each planned row, each name, and no
        fewer mentions and facts? A part that was taken out again may be what the DIFFERENT rested on."""
        row = read_rows(self.conn, [root]).get(root)
        return (
            row is not None
            and all(stands(self.conn, e) == root for e in was.ids)
            and set(was.side().member_keys) <= set(row.member_keys)
            and was.mentions <= row.mentions
            and was.claims <= row.claims
        )

    def _record_different(self, s: Step, today: frozenset[uuid.UUID]) -> int:
        # a decision is written as it was taken, under the names the log is asked by
        decided = LinkPair(s.a.side(), s.b.side(), s.generators, s.evidence)
        self.out.counts["different"] += 1
        decision = self._logged(decided, s, today)
        self._different(decided, "decision", decision, s.cell)
        return decision

    def _logged(self, decided: LinkPair, s: Step, today: frozenset[uuid.UUID]) -> int:
        decision = self._decision(decided, s, today)
        if s.hit is not None and ledger.REFUSED_AT_COMMIT in (s.hit.scored.replicates or {}):
            # D-3155: an answer an earlier commit only logged is acted on now (the row itself, or local_row's copy of it)
            ledger.clear_refused(self.conn, decision)
        return decision

    def _taken_apart(self, a: uuid.UUID, b: uuid.UUID) -> bool:
        """Did a person take these two apart, or any row this commit has joined to one from any joined to the other?"""
        return any({self.out.now(x) for x in pair} == {a, b} for pair in self.apart)

    def _log_answer(self, s: Step, why: str) -> None:
        """REVIEW-unheard M1 (D-3075): a fresh answer the commit does not act on is still logged, as it was taken (the
        plan's sides, cell and evidence), so that a later plan or a replay finds it under the key it looks up and the
        commit then does the same again (the veto fires, the skip is counted). Only the answer row: no join, no DIFFERENT,
        a veto row and a person's act untouched. A hit is in the log already; a veto carries no answer. D-3155: noted as
        refused by ``why`` (the commit's counter, ledger.REFUSED_AT_COMMIT), so that no reader takes it for a decided answer."""
        if s.answer is not None:
            self._decision(
                LinkPair(s.a.side(), s.b.side(), s.generators, s.evidence),
                s,
                frozenset(),
                refused=why,
            )

    def _vetoed(self, pair: LinkPair, veto: str, s: Step) -> None:
        self.out.counts[veto] += 1
        if veto == "v_cell":
            return
        cell = pair.cell or s.cell
        decision = ledger.standing_veto(self.conn, pair, veto)
        if decision is None:
            decision = ledger.write_decision(
                self.conn,
                pair,
                cell=cell,
                verdict="different",
                veto=veto,
                mode=self._lever_mode(cell),
                candidate_id=self._candidate(s),
            )
        if veto in EVIDENCE_VETOES:
            self._different(pair, "veto", decision, cell)

    def _lever_mode(self, cell: str) -> str:
        return "apply" if self.on.levers.merge_cells[cell].mode == "apply" else "shadow"

    def _candidate(self, s: Step) -> int | None:
        found = [
            c
            for (ids, _g), c in self.candidate_ids.items()
            if any(frozenset((x, y)) == ids for x in s.a.ids for y in s.b.ids)
        ]
        return min(found, default=None)

    def _different(self, pair: LinkPair, source: str, decision: int, cell: str) -> None:
        if cell in NO_DISTINCT_ROWS:
            return
        self.out.counts["distinct_rows"] += record_machine_different(
            self.conn,
            pair,
            source=source,
            decision_id=decision,
            cell=cell,
            actor=ACTOR,
            chunk_ids=pair.evidence.all_chunk_ids(),
        )

    def _refusal(self, s: Step) -> str | None:
        return refusal(
            s.cell,
            self.gates.get(s.cell),
            self.on,
            scoring_sha=s.scored.scoring_sha,
            engine_root=s.scored.engine_root,
        )

    def _decision(
        self, pair: LinkPair, s: Step, today: frozenset[uuid.UUID], *, refused: str | None = None
    ) -> int:
        """The row of the plan's answer: new, or the log's own. ``mode`` is what the decision was made under: 'apply' only
        where nothing stood against applying it (a decision on another root is logged 'shadow', 1.5.6)."""
        if s.hit is not None:
            return ledger.local_row(self.conn, s.hit, pair, cell=s.cell, today=today)
        assert s.verdict is not None
        if s.answer is not None and s.answer.replicates.get("unheard") is True:
            # D-IMPL-442: the marked splits WRITTEN, one a fresh answer (a local_row copy is the same key again)
            self.out.counts["unheard"] += 1
        scored = s.scored
        if refused is not None:
            scored = replace(
                scored, replicates={**(scored.replicates or {}), ledger.REFUSED_AT_COMMIT: refused}
            )
        mode, candidate = "shadow" if self._refusal(s) else "apply", self._candidate(s)
        # OI-1368: the batch wrote this answer down already: one answer, one row
        if s.saved is not None:
            if ledger.commit_answer(self.conn, s.saved, scored, mode=mode, candidate_id=candidate):
                return s.saved
            ledger.refuse_saved(self.conn, [s.saved], "asked_again", mode=mode)
        return ledger.write_decision(
            self.conn,
            pair,
            cell=s.cell,
            verdict=s.verdict,
            mode=mode,
            scored=scored,
            candidate_id=candidate,
        )

    def _decided(self, i: int, pair: LinkPair, decided: LinkPair, s: Step, a: Row, b: Row) -> None:
        counts = self.out.counts
        why = self._refusal(s)
        today = frozenset((a.entity_id, b.entity_id))
        if s.verdict == "different":
            self._record_different(s, today)
            return
        counts[f"{s.verdict}"] += 1
        decision = self._logged(decided, s, today)
        if s.verdict != "same":
            return
        if why is not None:
            counts[f"not_applied.{why}"] += 1
        elif pair.cell != s.cell:
            counts["not_applied.cell_moved"] += 1
        elif s.held:
            counts["not_applied.two_years"] += 1
            self._waits(s, decision, s.waits)
        elif s.join and (since := self._edition_since(s, a, b)):
            counts["not_applied.two_years"] += 1
            self._waits(s, decision, since == "open")
        elif not s.join:
            counts["not_applied.decided_again_whole"] += 1
        elif pairs_owed(self.conn, pair):
            counts["not_applied.owed"] += 1
        else:
            self._merge(i, decision, a, b)
            self._waits(s, decision, False)

    def _edition_since(self, s: Step, a: Row, b: Row) -> str | None:
        """The year rule once more (OI-1362, :meth:`km.graph.link.plan._Run._two_years`), over what is new in the store: does it
        know now of a thing of another year that this undated name may be too? Two jobs side by side each knew one edition.
        Another undated name that was called one with it since holds it too: what that one is called is not read here."""
        new = [(o, same) for e, o, same in self.since if e in s.names]
        x, y = Whole.of(a), Whole.of(b)
        if not new or dated(x) == dated(y):
            return None
        hub, mine = (y, x) if dated(x) else (x, y)
        held = []
        for o, same in new:
            if not dated(o):
                held += [False] if same else []
            elif not o.ids & mine.ids and other_year(mine, o, self.on.levers):
                pair = LinkPair(hub.side(), o.side(), ("g_loose",), Evidence())
                if self.vetoes(self.conn, pair, self.on.levers) is None:
                    held.append(same)
        return ("same" if any(held) else "open") if held else None

    def _waits(self, s: Step, decision: int, waits: bool) -> None:
        had = s.hit is not None and ledger.WAITS in (s.hit.scored.replicates or {})
        if had != waits:
            ledger.note_waits(self.conn, decision, waits)

    def _merge(self, i: int, decision: int, a: Row, b: Row) -> None:
        stays, goes = survivor(Whole.of(a), Whole.of(b))
        w, gone = stays.head.entity_id, goes.head.entity_id
        try:
            ref = merge_entities(
                self.conn,
                winner=w,
                loser=gone,
                actor=ACTOR,
                by="machine",
                graph=self.flags.graph,
                **self.flags.kw(),
            )
        except MergeRefusedByPerson:  # the fence behind V-HUMAN; raised before any write
            self.out.counts["not_applied.a_person_keeps_apart"] += 1
            return
        ledger.mark_applied(self.conn, decision, ref.audit_id)
        self.out.merged[gone] = w
        self.joins.add(i)
        self.out.counts["merged"] += 1
        if min(a.claims, b.claims) > OLD_FACT_CAP:
            self.out.counts["merged.above_the_old_cap"] += 1
        self.out.counts["relations_dropped"] += len(ref["dropped_relations"])


def survivors(applied: Applied, ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """The rows a document's chain goes on with: each merged-away row replaced by the one it is part of (CONTRACT-K3 4)."""
    return {applied.now(e) for e in ids}
