"""THE PLAN OF ONE LINK JOB: which pairs of wholes are one thing (DESIGN-KG r1.6 1.5.3 to 1.5.6). Reads and model calls; NOTHING
IS WRITTEN. :mod:`km.graph.link.apply` writes it, and asks everything here again under the locks.

THE ORDER OF A PAIR. Its evidence is the union over every candidate row known of it (this document's, and those stored).
Then: the code vetoes; a pair a person took apart is left alone; the log (a decision already given on this evidence); only
then the model.

NO MERGE BY CLOSURE. Decisions are taken in rounds over WHOLES. The pairs that may be joined are joined in a fixed order, each
whole at most once a round; whatever stood against one of two joined rows now stands against the joined one, which is a new
whole and needs a decision of its own in the next round. A recorded or a fresh DIFFERENT against one part is against the
whole. Each join leaves one whole fewer, so the rounds end.

NOTHING HERE ORDERS BY AN ENTITY'S ID (1.11): ids are random per store. The order is by name keys and first mentions, so one
store gives one plan on any copy of it.

NO OPEN TRANSACTION ACROSS A CALL: ``release`` ends the read transaction before the engines are asked."""

from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final, Protocol

from sqlalchemy import Connection

from km.common import gateway_ledger
from km.common.bounded_run import default_width
from km.common.fanout import run_fanout
from km.graph.contract.link import CandidateBatch, LinkPair, VetoHit, VetoRun
from km.graph.contract.rows import CandidateRow, Evidence, NameKey, evidence_hash
from km.graph.contract.vocab import NO_KEYED_ALIAS
from km.graph.errors import ReplayMiss
from km.graph.link import ledger
from km.graph.link.asking import GROUP_MAX
from km.graph.link.cells import NO_DISTINCT_ROWS, CellGate, Switches, read_gates, refusal
from km.graph.link.decide import (
    MAX_WIDTH,
    Answer,
    GroupAnswer,
    Serve,
    ask,
    ask_group,
    ask_short,
    group_guard,
)
from km.graph.link.packs import build_pack, side_pack
from km.graph.link.sides import Row, Whole, joined, read_rows
from km.graph.link.without_facts import MARK, look_again
from km.graph.link.witnesses import Witnesses, select_witnesses, select_witnesses_many

__all__ = [
    "CENSUS_BATCH",
    "Plan",
    "Progress",
    "Step",
    "VetoMany",
    "pair_evidence",
    "plan_pairs",
    "stored_round",
]

#: More rounds than this have never a reason: a thing would have that many rows joined one after another. What is left open
#: is counted and proposed again with the next document that names it.
MAX_ROUNDS: Final = 24

#: The OPEN census reads this many pairs a statement (D-IMPL-443): a fixed number of statements a batch, never one a pair.
CENSUS_BATCH: Final = 5000

#: Where the plan keeps its progress (OI-1368), so many answers are written down together, while the round's other requests
#: go on: a stop loses fewer than these and the requests in flight. A write is a tenth of a millisecond an answer.
KEEP_EVERY: Final = 100


class VetoMany(Protocol):
    """:class:`VetoRun` for many pairs at once, the same answers in order (``km.graph.link.vetoes:run_vetoes_many``)."""

    def __call__(
        self, conn: Connection, pairs: Sequence[LinkPair], levers: Any
    ) -> list[VetoHit | None]: ...


class Progress(Protocol):
    """What a plan of many pairs keeps of itself while it runs (OI-1368; km.graph.link.reask): a plan that was stopped finds
    its answers again. A document's plan, a replay and the acts on a cell have none."""

    def find(self, s: Step, root: str) -> ledger.Saved | None:
        """An answer on exactly this question that no commit has acted on."""
        ...

    def keep(self, steps: Sequence[Step]) -> list[int]:
        """Write these answers down, in a transaction of its own; their rows."""
        ...

    def alone(self) -> bool:
        """Does no other link job want the engines now?"""
        ...


@dataclass(frozen=True)
class Step:
    """One pair of wholes the plan has an outcome for."""

    a: Whole
    b: Whole
    evidence: Evidence
    generators: tuple[str, ...]
    cell: str
    #: the steps whose joins made these wholes: without them this step is about nothing
    needs: frozenset[int]
    veto: str | None = None
    hit: ledger.Cached | None = None
    answer: Answer | None = None
    #: the log's row of this answer where a batch wrote it down before its commit (OI-1368)
    saved: int | None = None
    config_sha: str | None = None
    scoring_sha: str | None = None
    #: the plan takes the two as one from here on; the commit may refuse it
    join: bool = False
    #: SAME, but one side was called one with two things of two years: neither is joined (OI-1362)
    held: bool = False
    #: ... held by no other SAME, only by a question the model was not heard on: the pair stays open for it (D-3735)
    waits: bool = False
    #: the undated name of this join and those called one with it, where the year rule let it join a dated thing (OI-1362):
    #: the commit asks the store about them again
    names: frozenset[uuid.UUID] = frozenset()
    witnesses: Witnesses | None = None

    @property
    def verdict(self) -> str | None:
        if self.veto is not None:
            return "different"
        if self.hit is not None:
            return self.hit.verdict
        return None if self.answer is None else self.answer.verdict

    @property
    def scored(self) -> ledger.Scored:
        if self.hit is not None:
            return self.hit.scored
        assert self.answer is not None
        return ledger.Scored(
            self.answer.replicates, self.config_sha, self.scoring_sha, self.answer.engine_root
        )


@dataclass
class Plan:
    candidates: tuple[CandidateRow, ...] = ()
    steps: list[Step] = field(default_factory=list)
    #: what each row was when it was read
    states: dict[uuid.UUID, str] = field(default_factory=dict)
    counts: Counter[str] = field(default_factory=Counter)
    #: {endpoint: root} as the engines reported them; empty where no call was needed
    roots: Mapping[str, str] = field(default_factory=dict)
    #: the answers a stopped try of this plan wrote down, whose pair is answered here on other evidence (OI-1368)
    stale_before: tuple[ledger.Saved, ...] = ()
    #: what the store said of :attr:`Step.names` when the plan read it: (the row, the other thing, called SAME)
    may_be: set[tuple[uuid.UUID, uuid.UUID, bool]] = field(default_factory=set)
    #: the rows it has been asked about: a later round's read must not hide from the commit what is new since a join
    names_read: set[uuid.UUID] = field(default_factory=set)


#: Two names, unordered.
type Names = frozenset[NameKey]


def _bound_names(s: Step) -> set[Names]:
    """The two UNEQUAL names a DIFFERENT on this pair is stored under: they bind every pair of their holders. A DIFFERENT on
    one shared name says nothing of another pair that shares it (1.5.4)."""
    pair = LinkPair(s.a.side(), s.b.side(), s.generators, s.evidence)
    return {k for k in map(frozenset, pair.distinct_keys("decision")) if len(k) == 2}


@dataclass(frozen=True)
class _Group:
    """A confirmed group (LINKPERF B5): every row of it, and the model's answer about all of them."""

    ids: frozenset[uuid.UUID]
    answer: GroupAnswer


@dataclass
class _Known:
    """The candidate rows of one pair of rows, one evidence a (pair of ids, generator)."""

    rows: dict[tuple[frozenset[uuid.UUID], str], Evidence] = field(default_factory=dict)


def pair_evidence(rows: Iterable[tuple[str, Evidence]], a: Whole, b: Whole) -> Evidence:
    """The evidence of a decision on two wholes (1.5.5): every id of its rows, what each generator says of it, and what the
    two ARE: how many mentions, which, and how many relations. So a new mention or relation on either side, or another row
    joined to one, is another evidence. Equal on every copy of the store."""
    rows = list(rows)
    # a row read back from the table and one built a moment ago give one text
    said = sorted(
        {
            json.dumps([g, dict(e.extra)], sort_keys=True, ensure_ascii=False)
            for g, e in rows
            if e.extra
        }
    )
    things = sorted([w.mentions, w.mention_sum, w.relations] for w in (a, b))
    return Evidence(
        chunk_ids=tuple(sorted({c for _g, e in rows for c in e.chunk_ids}, key=str)),
        claim_ids=tuple(sorted({c for _g, e in rows for c in e.claim_ids})),
        mention_keys=tuple(
            sorted({m for _g, e in rows for m in e.mention_keys}, key=lambda m: (str(m[0]), m[1]))
        ),
        extra={"said": [json.loads(x) for x in said], "things": things},
    )


def _known(stored: Iterable[ledger.StoredCandidate]) -> dict[frozenset[uuid.UUID], _Known]:
    known: dict[frozenset[uuid.UUID], _Known] = {}
    for s in stored:
        known.setdefault(frozenset((s.a, s.b)), _Known()).rows[(s.entities, s.generator)] = (
            s.evidence
        )
    return known


def stored_round(
    conn: Connection,
    stored: Sequence[ledger.StoredCandidate],
    *,
    on: Switches,
    vetoes: VetoRun,
    serve: Serve,
    vetoes_many: VetoMany | None = None,
) -> _Run:
    """One round on today's stored wholes. Never simulate or apply a cached join for an OPEN census."""
    ids = {e for r in stored for e in (r.a, r.b)}
    rows = read_rows(conn, ids, keys_at_once=True)
    live = {e for e, r in rows.items() if r.live and r.key is not None}
    known = {k: v for k, v in _known(stored).items() if k <= live}
    plan = Plan(states={e: rows[e].state for e in live})
    apart = ledger.taken_apart(conn, sorted(live, key=str)) if known else frozenset()
    gates = read_gates(conn)
    return _Run(
        plan, rows, known, set(known), apart, gates, on, vetoes, serve, vetoes_many=vetoes_many
    )


def _from_group(s: Step) -> bool:
    """A step answered by a group confirmation (fresh, or read back from the log): it seeds no new group."""
    replicates = (
        s.answer.replicates if s.answer is not None else s.hit.scored.replicates if s.hit else None
    )
    return isinstance(replicates, Mapping) and "group" in replicates


def _unheard(cached: ledger.Cached) -> bool:
    """D-3076: a split marked unheard (``replicates.unheard``) is work for the OPEN census only."""
    return cached.verdict == "unsure" and (cached.scored.replicates or {}).get("unheard") is True


def _thing(w: Whole) -> Any:
    from km.graph.link.vetoes.stored import Name, Thing

    names = {Name(k, language) for p in w.parts for language, k in p.member_keys}
    return Thing(None, w.head.language, tuple(sorted(names, key=lambda n: (n.text, n.language))))


def dated(w: Whole) -> bool:
    """Is a year in one of its names, as V-YEAR reads them under [graph.link].year = "both"?"""
    from km.graph.link.vetoes.rules import _SOLAR_YEAR, _years_of

    return any(map(any, _years_of(_thing(w).names, _SOLAR_YEAR)))


def other_year(mine: Whole, other: Whole, levers: Any) -> bool:
    """Does V-YEAR keep these two apart?"""
    from km.graph.link.vetoes.rules import RULES
    from km.graph.link.vetoes.stored import StoredPair

    return RULES["v_year"](StoredPair(_thing(mine), _thing(other)), levers) is not None


def _open_yet(cached: ledger.Cached) -> bool:
    """An answer that does not settle its pair for the OPEN census: a split marked unheard, or a SAME that waits for another
    edition's answer (its own is there, and a plan takes it from the log)."""
    return _unheard(cached) or ledger.WAITS in (cached.scored.replicates or {})


def _not_heard(s: Step) -> bool:
    """The marked split of a question that was put to the model and got no answer (D-IMPL-442)."""
    return s.verdict == "unsure" and (s.scored.replicates or {}).get("unheard") is True


def plan_pairs(
    conn: Connection,
    batch: CandidateBatch,
    *,
    on: Switches,
    vetoes: VetoRun,
    serve: Serve,
    llm: Any | None,
    release: Callable[[], None],
    heartbeat: Callable[[], None] | None = None,
    width: int | None = None,
    replayed: bool = False,
    stored_only: bool = False,
    ask_unheard: bool = False,
    progress: Progress | None = None,
) -> Plan:
    """The outcome of every pair in ``batch``. ``llm`` ``None``: nothing is asked; a pair with no decision in the log is left
    open and counted. ``replayed``: such a pair is a miss and stops the run (1.11 (4)). ``stored_only``: the batch names
    pairs of the table, whose evidence is the table's. ``ask_unheard``: a split marked unheard is asked again (D-3076: only
    the paths that ask OPEN pairs may). ``progress``: the answers are written down as they come (:class:`Progress`); after
    a stop each round is gone through again in the same order, with the answers it has, and only the rest is asked (in other
    packs than the first try's, so a model may word an answer another way than it would have)."""
    plan = Plan(candidates=batch.rows, counts=Counter(batch.dropped))
    if not batch.rows:
        return plan
    ids = {e for r in batch.rows for e in (r.entity_a, r.entity_b)}
    rows = read_rows(conn, ids)
    plan.states = {e: r.state for e, r in rows.items()}
    known = _known(ledger.stored_candidates(conn, ids))
    asked: set[frozenset[uuid.UUID]] = set()
    for r in batch.rows:
        pair = frozenset((r.entity_a, r.entity_b))
        a, b = (rows.get(e) for e in sorted(pair, key=str))
        if a is None or b is None or a.merged or b.merged:
            plan.counts["not_live"] += 1
        elif a.key is None or b.key is None:
            plan.counts[NO_KEYED_ALIAS] += 1
        else:
            asked.add(pair)
            if not stored_only:
                known.setdefault(pair, _Known()).rows[(pair, r.generator)] = r.evidence
    apart = ledger.taken_apart(conn, sorted(ids, key=str))
    gates = read_gates(conn)
    run = _Run(plan, rows, known, asked, apart, gates, on, vetoes, serve, ask_unheard=ask_unheard)
    for _ in range(MAX_ROUNDS):
        todo = run.open_pairs()
        if not todo:
            return plan
        left = run.by_code(
            conn, todo, release if llm is not None and not replayed else None, replayed=replayed
        )
        if left:
            if replayed:
                raise ReplayMiss("decision", evidence_hash(left[0].evidence))
            if llm is None:
                plan.counts["needs_a_decision"] += len(left)
                for step in left:
                    run.drop(step)
            elif progress is None:
                run.ask(conn, left, llm, release, heartbeat, width)
            else:
                run.ask_on(conn, left, llm, release, heartbeat, width, progress)
        if (
            getattr(serve, "asking", None)
            and serve.asking.group
            and llm is not None
            and not replayed
        ):
            run.confirm_groups(conn, llm, release, heartbeat, width)
        run.join_round(conn)
    plan.counts["rounds_over"] += len(run.open_pairs())
    return plan


def _all_slots(endpoints: Sequence[str]) -> int:
    """R-147-275: the stated caps of the endpoints together, for the one link job there is. No limit of its own: the
    dispatcher admits every call. Without its reading the ordinary width."""
    reading = default_width(endpoints)
    return sum(reading.caps.values()) or min(reading.k, MAX_WIDTH)


@dataclass
class _Run:
    plan: Plan
    rows: Mapping[uuid.UUID, Row]
    known: Mapping[frozenset[uuid.UUID], _Known]
    asked: set[frozenset[uuid.UUID]]
    apart: frozenset[frozenset[uuid.UUID]]
    gates: Mapping[str, CellGate]
    on: Switches
    vetoes: VetoRun
    serve: Serve
    wholes: dict[uuid.UUID, Whole] = field(default_factory=dict)
    made_by: dict[uuid.UUID, frozenset[int]] = field(default_factory=dict)
    #: the pairs of wholes that have an outcome, or will get none
    settled: set[frozenset[frozenset[uuid.UUID]]] = field(default_factory=set)
    #: the parts that are known to be different things
    different: list[tuple[frozenset[uuid.UUID], frozenset[uuid.UUID]]] = field(default_factory=list)
    round_from: int = 0
    #: LINKPERF B5: the groups confirmed in this plan; empty unless [graph.link].group is on
    groups: list[_Group] = field(default_factory=list)
    #: [graph.link].names = "one_first": the two names a pair was asked first for, in this round and in any; and those that a
    #: DIFFERENT of this plan stands under, as the commit will record it
    first_now: set[Names] = field(default_factory=set)
    first_ever: set[Names] = field(default_factory=set)
    names_apart: set[Names] = field(default_factory=set)
    #: the pairs that are asked with their facts whatever [graph.link].first_without_claims says (km.graph.link.without_facts):
    #: a DIFFERENT given without them gave way; and the names whose first pair's answer others of the round wait for
    with_facts: set[frozenset[uuid.UUID]] = field(default_factory=set)
    speaks: set[Names] = field(default_factory=set)
    #: of an OPEN census: the pairs the short question set aside, which are not open (:func:`km.graph.link.open_pairs._read`)
    aside: list[Step] = field(default_factory=list)
    #: the questions this plan put, or would have put, and has no word on
    dropped: list[Step] = field(default_factory=list)

    @property
    def located(self) -> bool:
        return self.on.levers.link_evidence == "located"

    @property
    def one_first(self) -> bool:
        return self.on.levers.link_names == "one_first"

    def whole(self, e: uuid.UUID) -> Whole:
        return self.wholes.get(e) or Whole.of(self.rows[e])

    def open_pairs(self) -> list[Step]:
        """The pairs of today's wholes without an outcome, in the fixed order, each with all its evidence."""
        self.round_from = len(self.plan.steps)
        pairs: dict[frozenset[frozenset[uuid.UUID]], list[tuple[str, Evidence]]] = {}
        sides: dict[frozenset[frozenset[uuid.UUID]], tuple[Whole, Whole]] = {}
        wanted: set[frozenset[frozenset[uuid.UUID]]] = set()
        for pair, known in self.known.items():
            x, y = pair
            a, b = self.whole(x), self.whole(y)
            if a.ids == b.ids or not all(p.key for p in (a.head, b.head)):
                continue
            k = frozenset((a.ids, b.ids))
            if k in self.settled:
                continue
            sides[k] = (a, b) if a.order <= b.order else (b, a)
            pairs.setdefault(k, []).extend((g, e) for (_ids, g), e in known.rows.items())
            if pair in self.asked:
                wanted.add(k)
        out: list[Step] = []
        for k in wanted:
            a, b = sides[k]
            found = pairs[k]
            pair = LinkPair(
                a.side(),
                b.side(),
                tuple(sorted({g for g, _e in found})),
                pair_evidence(found, a, b),
            )
            needs = self.made_by.get(a.head.entity_id, frozenset()) | self.made_by.get(
                b.head.entity_id, frozenset()
            )
            out.append(Step(a, b, pair.evidence, pair.generators, pair.cell or "", needs))
        return sorted(out, key=lambda s: (s.a.order, s.b.order))

    round_serve: Serve | None = None
    #: the batched form of ``vetoes`` where the parts have one (the OPEN census); ``None``: ``vetoes`` pair by pair
    vetoes_many: VetoMany | None = None
    ask_unheard: bool = False

    def census(self, conn: Connection, todo: Sequence[Step]) -> list[Step]:
        """The OPEN census (D-3076, D-IMPL-443): what ``by_code(..., census=True)`` leaves open, in its order and with its
        steps, by a fixed number of statements a :data:`CENSUS_BATCH` of pairs instead of several a pair. A pair a
        person took apart is settled; else the log's answer on the step's (witnessed) evidence under the cell's root
        settles it, unless it does not yet (:func:`_open_yet`); else a code veto settles it; else it is open."""
        steps = [s for s in todo if (s.a.ids | s.b.ids) not in self.apart]
        left: list[Step] = []
        for start in range(0, len(steps), CENSUS_BATCH):
            part = steps[start : start + CENSUS_BATCH]
            seen = select_witnesses_many(conn, [(s.a, s.b) for s in part], self.on.levers)
            looked = [
                s if w is None else replace(s, witnesses=w, evidence=w.evidence(s.evidence))
                for s, w in zip(part, seen, strict=True)
            ]
            hits = ledger.cached_many(
                conn,
                [
                    (s.a.side().key, s.b.side().key, s.cell, s.evidence, self._census_root(s))
                    for s in looked
                ],
                scoring_sha=self.serve.scoring_sha,
                batch=CENSUS_BATCH,
            )
            misses = [i for i, cached in enumerate(hits) if cached is None or _open_yet(cached)]
            vetoed = self._vetoes(conn, [part[i] for i in misses])
            left.extend(looked[i] for i, hit in zip(misses, vetoed, strict=True) if hit is None)
        return left

    def leave_aside(self, conn: Connection, left: Sequence[Step]) -> list[Step]:
        """[graph.link].short: what is OPEN of ``left`` (:meth:`census`). A pair that the short question set aside is not,
        though a side has grown since: a judged DIFFERENT keeps such a pair closed by its names (V-DIFF), a glance is
        recorded under none, and every mention a thing gains would open all its far pairs again. It is closed for as long
        as nothing but the vectors proposes it and no passage names both; a document that proposes it asks it afresh, by its
        own plan."""
        asking = getattr(self.serve, "asking", None)
        if asking is None or not asking.short:
            return list(left)
        far = [s for s in left if s.generators == ("g_vec",) and len(s.a.ids | s.b.ids) == 2]
        at = ledger.set_aside(
            conn, [(s.a.ids | s.b.ids, self._census_root(s)) for s in far], self.serve.scoring_sha
        )
        self.aside = [far[i] for i in sorted(at)]
        gone = {id(s) for s in self.aside}
        return [s for s in left if id(s) not in gone]

    def _census_root(self, s: Step) -> str | None:
        gate = self.gates.get(s.cell)
        if not gate and self.on.dev_mode:
            # A shadow cell may have no gate pin. A recorded dev root is
            # permitted; never probe (or forget a decision) to count it.
            return None
        return gate.engine_root if gate else self.serve.cfg.certified_root

    def _vetoes(self, conn: Connection, steps: Sequence[Step]) -> list[VetoHit | None]:
        """:meth:`_veto` of each step: a whole of one row each side by the batched call where there is one."""
        out: list[VetoHit | None] = [None] * len(steps)
        single = [
            i
            for i, s in enumerate(steps)
            if self.vetoes_many is not None and len(s.a.parts) == len(s.b.parts) == 1
        ]
        if single and self.vetoes_many is not None:
            pairs = [
                LinkPair(s.a.side(), s.b.side(), s.generators, s.evidence)
                for s in (steps[i] for i in single)
            ]
            for i, hit in zip(single, self.vetoes_many(conn, pairs, self.on.levers), strict=True):
                out[i] = hit
        for i in sorted(set(range(len(steps))) - set(single)):
            out[i] = self._veto(conn, steps[i])
        return out

    def by_code(
        self,
        conn: Connection,
        todo: Sequence[Step],
        release: Callable[[], None] | None,
        *,
        replayed: bool = False,
        census: bool = False,
    ) -> list[Step]:
        """Screen once per live round, only after all the ordinary blockers on the first open pair.

        Replay and log-only application never probe. A REPLAY takes each recorded answer under its own root: the
        bundle is one fresh run's log, a cell that only logs has no gate row to name the root, and the certified root
        is not the served one in dev_mode; :func:`refusal` still compares the recorded root with the gate's. Applying
        a cell from the log asks for the gate's root (without a lit gate nothing is applied). A mixed live serve has
        no single compatible cache root.

        A census only needs the misses on today's disjoint wholes. It has no joins or
        new proposals: no need to record settled steps, count distinct rows for the
        writer, or scan earlier negatives for membership in a hypothetical join.
        """
        self.round_serve = None
        self.first_now.clear()
        left: list[Step] = []
        for s in todo:
            if census:
                if (s.a.ids | s.b.ids) in self.apart:
                    continue
                gate = self.gates.get(s.cell)
                root = gate.engine_root if gate else self.serve.cfg.certified_root
                if not gate and self.on.dev_mode:
                    # A shadow cell may have no gate pin. A recorded dev root is
                    # permitted; never probe (or forget a decision) to count it.
                    root = None
                step, cached = self._lookup(conn, s, root)
                # D-3076: a marked split is settled for normal planning and replay.
                # Only this OPEN census (including explicit recheck) may revisit it.
                if (cached is None or _open_yet(cached)) and self._veto(conn, s) is None:
                    left.append(step)
                continue
            self.plan.counts["distinct_rows_read"] += ledger.distinct_rows(conn, s.a, s.b)
            hit = self._veto(conn, s, again=True)
            if hit is not None:
                self._settle(s, veto=hit.veto)
            elif any(frozenset((x, y)) in self.apart for x in s.a.ids for y in s.b.ids):
                self.plan.counts["a_person_took_it_apart"] += 1
                self.close(s)
                self.different.append((s.a.ids, s.b.ids))
            elif self._member_different(s):
                self.plan.counts["different_by_a_member"] += 1
                self.close(s)
            else:
                if release is not None:
                    if self.round_serve is None:
                        release()
                        self.round_serve = self.serve.screened()
                        self.plan.roots = self.round_serve.roots
                    roots = set(self.round_serve.roots.values())
                    root = next(iter(roots)) if len(roots) == 1 else ""
                elif replayed:
                    root = None
                else:
                    gate = self.gates.get(s.cell)
                    root = gate.engine_root if gate else self.serve.cfg.certified_root
                s, cached = self._lookup(conn, s, root)
                if (s.a.ids | s.b.ids) in self.with_facts:
                    if cached is not None and MARK in (cached.scored.replicates or {}):
                        cached = None  # the very answer that gave way
                    self.plan.counts["asked_again_with_its_facts"] += cached is None
                # D-3076: reuse even an exhausted split. Replay sees only the newest
                # row for this key, so ordinary planning must not ask it again.
                group = None if cached is not None else self._group_for(s, root)
                if group is not None and self.round_serve is not None:
                    # INV.04: the floors and the containment re-ask the plane would run on this whole run here too
                    pack = build_pack(
                        conn,
                        "p0",
                        s.a,
                        s.b,
                        s.evidence,
                        s.generators,
                        s.witnesses,
                        located=self.located,
                    )
                    guard = group_guard(pack, self.round_serve)
                    if guard is not None:
                        self.plan.counts[f"group_guard.{guard}"] += 1
                        group = None
                if group is not None:
                    # LINKPERF B5: inside a confirmed group, after every veto and recorded DIFFERENT was asked
                    assert self.round_serve is not None
                    self.plan.counts["from_group"] += 1
                    self._settle(
                        s,
                        answer=Answer("same", group.answer.engine_root, group.answer.record),
                        config_sha=self.round_serve.config_sha(s.cell, group.answer.engine_root),
                        scoring_sha=self.round_serve.scoring_sha,
                    )
                elif cached is not None:
                    self.plan.counts["from_the_log"] += 1
                    self._settle(s, hit=cached)
                else:
                    self._by_name(s, left)
        return left

    def _lookup(
        self, conn: Connection, s: Step, root: str | None
    ) -> tuple[Step, ledger.Cached | None]:
        witnesses = select_witnesses(conn, s.a, s.b, self.on.levers)
        if witnesses is not None:
            s = replace(s, witnesses=witnesses, evidence=witnesses.evidence(s.evidence))
        found = ledger.cached(
            conn,
            s.a.side().key,
            s.b.side().key,
            s.cell,
            s.evidence,
            scoring_sha=self.serve.scoring_sha,
            engine_root=root,
        )
        return s, None if self.ask_unheard and found is not None and _unheard(found) else found

    def _veto(self, conn: Connection, s: Step, *, again: bool = False) -> VetoHit | None:
        """The code vetoes on the two wholes; a whole the store has not yet is asked row by row as well. ``again``: a plan's
        read, before which a DIFFERENT given without the facts may give way (:func:`without_facts.look_again`)."""

        def ask(pair: LinkPair) -> VetoHit | None:
            hit = self.vetoes(conn, pair, self.on.levers)
            if again:
                hit, gave_way = look_again(conn, pair, self.on.levers, hit)
                if gave_way and hit is None:
                    self.with_facts.add(s.a.ids | s.b.ids)
            return hit

        whole = LinkPair(s.a.side(), s.b.side(), s.generators, s.evidence)
        hit = ask(whole)
        if hit is not None or len(s.a.parts) == len(s.b.parts) == 1:
            return hit
        for x in s.a.parts:
            for y in s.b.parts:
                if x.key is None or y.key is None:
                    continue
                part = LinkPair(Whole.of(x).side(), Whole.of(y).side(), s.generators, s.evidence)
                hit = ask(part)
                # the cell is the whole's; what a part without one hides is asked again at the commit, of the joined row
                if hit is not None and hit.veto != "v_cell":
                    return hit
        return None

    def _member_different(self, s: Step) -> bool:
        return any(
            (x <= s.a.ids and y <= s.b.ids) or (x <= s.b.ids and y <= s.a.ids)
            for x, y in self.different
        )

    def close(self, s: Step) -> None:
        self.settled.add(frozenset((s.a.ids, s.b.ids)))

    def drop(self, s: Step) -> None:
        self.close(s)
        self.dropped.append(s)

    def _settle(self, s: Step, **outcome: Any) -> None:
        done = replace(s, **outcome)
        self.plan.steps.append(done)
        self.close(s)
        if done.verdict == "different" and done.veto not in ("v_cell", "v_hold"):
            self.different.append((s.a.ids, s.b.ids))
            # the model's own DIFFERENT only: what code keeps apart speaks for its own pair here (a serial number, a part)
            if self.one_first and done.veto is None and s.cell not in NO_DISTINCT_ROWS:
                self.names_apart |= _bound_names(s)

    def _by_name(self, s: Step, left: list[Step]) -> None:
        """[graph.link].names = "one_first" (R-147-341): may this pair wait for another of the same two names? A DIFFERENT on
        two unequal names binds every pair of their holders (V-DIFF, 1.5.4), so the commit throws away what the model says
        of the others: 9,182 answers of the ingest of 20 December. Where one of this plan stands, the pair gets the veto the
        commit would find; where a pair of these names is being asked in this round, it waits; else it goes to ``left``.
        Where the first was no DIFFERENT all the others are asked together in the next round, so no pair waits twice. Equal
        names bind nobody else, and a cell that records no DIFFERENT neither."""
        if not self.one_first or s.cell in NO_DISTINCT_ROWS:
            left.append(s)
            return
        a, b = (w.side().member_keys for w in (s.a, s.b))
        names = {frozenset((x, y)) for x in a for y in b}
        if names & self.names_apart:
            self.plan.counts["different_by_its_names"] += 1
            self._settle(s, veto="v_diff")
            return
        if names & self.first_now:
            self.plan.counts["waits_for_its_names"] += 1
            self.speaks |= names & self.first_now
            return
        if not names & self.first_ever:
            self.first_now |= _bound_names(s)
            self.first_ever |= _bound_names(s)
        left.append(s)

    def ask(
        self,
        conn: Connection,
        left: Sequence[Step],
        llm: Any,
        release: Callable[[], None],
        heartbeat: Callable[[], None] | None,
        width: int | None,
    ) -> None:
        for s, answer in zip(
            left, self._answers(conn, left, llm, release, heartbeat, width), strict=False
        ):
            self._answered(s, answer)

    def ask_on(
        self,
        conn: Connection,
        left: Sequence[Step],
        llm: Any,
        release: Callable[[], None],
        heartbeat: Callable[[], None] | None,
        width: int | None,
        progress: Progress,
    ) -> None:
        """:meth:`ask` for a plan that keeps its progress: what an earlier try was told is not asked again, and what comes
        in is written down :data:`KEEP_EVERY` at a time while the other requests run; one that was not heard is not, any
        later try asks it. The steps stand in the order of ``left`` either way. A SAME that was found waits for the rest of
        its round: where the serve moved and the rest was dropped, it stays written down and open."""
        serve = self.round_serve
        assert serve is not None
        roots = set(serve.roots.values())
        root = next(iter(roots)) if len(roots) == 1 else ""  # as by_code: no one root, no cache
        found = [progress.find(s, root) if root else None for s in left]
        todo = [s for s, f in zip(left, found, strict=True) if f is None]
        rows: dict[int, int] = {}
        ready: dict[int, Answer] = {}

        def keep() -> None:
            at = sorted(ready)
            told = [self._told(todo[i], ready[i]) for i in at]
            rows.update(zip(at, progress.keep(told), strict=True))
            ready.clear()

        def come(start: int, answers: list[Answer]) -> None:
            # one that was not heard is asked again first
            ready.update((start + i, a) for i, a in enumerate(answers) if a.verdict is not None)
            # no answer is attributed to a moving serve, here as at the end of the round
            if len(ready) >= KEEP_EVERY and self.serve.screened().roots == serve.roots:
                keep()

        answers: list[Answer] = []
        if todo:
            if width is None and progress.alone():
                width = _all_slots(serve.cfg.endpoints)
            answers = self._answers(conn, todo, llm, release, heartbeat, width, come)
            ready = {i: a for i, a in enumerate(answers) if i not in rows and a.verdict is not None}
            if ready:
                keep()
        fresh = iter(enumerate(answers))
        for s, f in zip(left, found, strict=True):
            if f is not None and f.verdict == "same" and todo and not answers:
                self.drop(s)  # what was dropped may say why the two are not joined (OI-1362)
            elif f is not None:
                self._answered_before(s, f)
            elif answers:  # none: the serve moved, and the step is closed
                i, answer = next(fresh)
                self._answered(s, answer, saved=rows.get(i))

    def _answered_before(self, s: Step, f: ledger.Saved) -> None:
        self.plan.counts["answered_before_a_stop"] += 1
        said = f.scored
        self._settle(
            s,
            answer=Answer(f.verdict, str(said.engine_root), said.replicates or {}),
            config_sha=said.config_sha,
            scoring_sha=said.scoring_sha,
            saved=f.decision_id,
        )

    def _answers(
        self,
        conn: Connection,
        left: Sequence[Step],
        llm: Any,
        release: Callable[[], None],
        heartbeat: Callable[[], None] | None,
        width: int | None,
        on_answers: Callable[[int, list[Answer]], None] | None = None,
    ) -> list[Answer]:
        """One answer a step, in order; none at all, and every step closed, where the serve moved meanwhile."""
        packs = [
            build_pack(
                conn, f"p{i}", s.a, s.b, s.evidence, s.generators, s.witnesses, located=self.located
            )
            for i, s in enumerate(left)
        ]
        if self.on.levers.link_swap_spared:
            for pack, s in zip(packs, left, strict=True):
                pack.extra["cell"] = s.cell  # for the code that asks; the model is not shown it
        if self.on.levers.link_first_without_claims:
            for pack, s in zip(packs, left, strict=True):
                speaks = self.speaks and _bound_names(s) & self.speaks
                if speaks or (s.a.ids | s.b.ids) in self.with_facts:
                    pack.extra["with_facts"] = True
        release()
        # The same screened root used to query the cache, checked again after the calls.
        serve = self.round_serve
        assert serve is not None
        k = width or min(default_width(serve.cfg.endpoints).k, MAX_WIDTH)
        # a stand-in serve without the field asks as today
        aside: dict[int, Answer] = {}
        if getattr(serve, "asking", None) and serve.asking.short:
            aside = ask_short(llm, packs, serve, width=k, on_tick=heartbeat)
            self.plan.counts["set_aside_by_the_short_question"] += len(aside)
            if on_answers is not None:
                for i, a in sorted(aside.items()):
                    on_answers(i, [a])
        full = [i for i in range(len(packs)) if i not in aside]
        packs = [packs[i] for i in full]

        def told(start: int, got: list[Answer]) -> None:
            assert on_answers is not None
            for i, a in zip(full[start : start + len(got)], got, strict=True):
                on_answers(i, [a])

        tell = on_answers if not aside or on_answers is None else told
        answers = ask(llm, packs, serve, width=k, on_tick=heartbeat, on_answers=tell)
        # Bracket each pass. No answer (including a split) is attributed to a moving serve.
        recovered = 0
        for attempt in range(3):
            if self.serve.screened().roots != serve.roots:
                self.plan.counts["serve_moved"] += len(left)
                for s in left:
                    self.drop(s)
                return []
            missing = [i for i, answer in enumerate(answers) if answer.verdict is None]
            if not missing or attempt == 2:
                break
            self.plan.counts["asked_again"] += len(missing)
            retried = ask(llm, packs, serve, width=k, on_tick=heartbeat, retry_indices=missing)
            for i, answer in zip(missing, retried, strict=True):
                answers[i] = answer
                recovered += int(answer.verdict is not None)
        if recovered:
            self.plan.counts["heard_at_last"] += recovered
        self.plan.roots = serve.roots
        self.plan.counts["asked"] += len(left)
        if aside:
            aside.update(zip(full, answers, strict=True))
            return [aside[i] for i in range(len(left))]
        return answers

    def _told(self, s: Step, answer: Answer) -> Step:
        """The step with this answer; one that was not heard is the marked split (D-IMPL-442)."""
        serve = self.round_serve
        assert serve is not None
        if answer.verdict is None:
            answer = Answer("unsure", answer.engine_root, {**answer.replicates, "unheard": True})
        return replace(
            s,
            answer=answer,
            config_sha=serve.config_sha(s.cell, answer.engine_root),
            scoring_sha=serve.scoring_sha,
        )

    def _answered(self, s: Step, answer: Answer, *, saved: int | None = None) -> None:
        if answer.verdict is None:
            self.plan.counts["not_heard"] += 1
            self.plan.counts["unheard"] += 1
        self._settle(self._told(s, answer), saved=saved)

    def _may_join(self, s: Step) -> bool:
        return s.verdict == "same" and (
            refusal(
                s.cell,
                self.gates.get(s.cell),
                self.on,
                scoring_sha=s.scored.scoring_sha,
                engine_root=s.scored.engine_root,
            )
            is None
        )

    def _two_years(
        self, conn: Connection
    ) -> Callable[[Step], tuple[str | None, frozenset[uuid.UUID]]]:
        """[graph.link].year = "both" (OI-1362): may one side of this SAME be one with ANOTHER thing too, which V-YEAR keeps
        apart from the other side? An undated name that is the 2023 edition and the 2024 one is a series, or the model is
        wrong on one of them, and nothing says on which: a split (INV.04), never the first in the order.

        WHAT HOLDS A NAME (D-3735): every other thing the store knows it may be, unless the model was heard and did not say
        SAME, code keeps the two apart, or a person said so. ``"same"``: the model called it one with that thing, in this run
        or in the log, whatever became of that answer. ``"open"``: no word is there (not heard, dropped with its round, not
        put yet): the SAME waits (:data:`ledger.WAITS`). ANOTHER UNDATED NAME called one with it speaks for it: the two
        spellings of a series carry no edition each. A cell that is never applied (NO_DISTINCT_ROWS) holds nothing.

        THE COMMIT ASKS THE STORE AGAIN, under its locks, about the names given here beside the word
        (:meth:`km.graph.link.apply._Commit._edition_since`): another job may have committed an edition since. What is not
        caught is listed in D-IMPL-443."""
        free: tuple[str | None, frozenset[uuid.UUID]] = (None, frozenset())
        if self.on.levers.link_year != "both":
            return lambda _s: free
        fresh = [s for s in self.plan.steps[self.round_from :] if self._may_join(s)]
        hubs = [s.b if dated(s.a) else s.a for s in fresh if dated(s.a) != dated(s.b)]
        if not hubs:
            return lambda _s: free  # few documents have a dated and an undated thing to join
        partners: dict[uuid.UUID, list[tuple[Whole, bool]]] = {}
        for s, same in (
            *((s, s.verdict == "same") for s in self.plan.steps),
            *((s, False) for s in self.dropped),
        ):
            if s.cell not in NO_DISTINCT_ROWS and (same or s.verdict is None or _not_heard(s)):
                for side, other in ((s.a, s.b), (s.b, s.a)):
                    for e in side.ids:
                        partners.setdefault(e, []).append((other, same))
        # what this run has an answer on is read from the run, whatever the log said before
        here = {
            pair
            for s in self.plan.steps
            for x in s.a.ids
            for y in s.b.ids
            for pair in ((x, y), (y, x))
        }
        # the undated names called one with a hub, and those called one with them: what each may be, from the store too
        todo, read = {e: h for h in hubs for e in h.ids}, set()
        while todo:
            self._from_the_store(conn, todo, here, partners)
            read |= todo.keys()
            todo = {
                x: o
                for e in todo
                for o, same in partners.get(e, ())
                if same and not dated(o)
                for x in o.ids - read
            }

        def may_be(hub: Whole) -> tuple[list[tuple[Whole, bool]], set[uuid.UUID]]:
            """The dated things among them, and the undated names that led there."""
            found: list[tuple[Whole, bool]] = []
            seen, todo = set(hub.ids), list(hub.ids)
            while todo:
                for o, same in partners.get(todo.pop(), ()):
                    if dated(o):
                        found.append((o, same))
                    elif same and not o.ids <= seen:
                        todo += o.ids - seen
                        seen |= o.ids
            return found, seen

        def two(s: Step) -> tuple[str | None, frozenset[uuid.UUID]]:
            if dated(s.a) == dated(s.b):
                return free
            hub, mine = (s.b, s.a) if dated(s.a) else (s.a, s.b)
            others, names = may_be(hub)
            held = [
                same
                for o, same in others
                if not o.ids & mine.ids and other_year(mine, o, self.on.levers)
            ]
            return ("same" if any(held) else "open") if held else None, frozenset(names)

        return two

    def _from_the_store(
        self,
        conn: Connection,
        names: Mapping[uuid.UUID, Whole],
        here: set[tuple[uuid.UUID, uuid.UUID]],
        partners: dict[uuid.UUID, list[tuple[Whole, bool]]],
    ) -> None:
        """What each of these rows (with the thing it is part of) may be one with, by the store, into ``partners``."""
        said = ledger.may_be_one(conn, names)
        self.plan.may_be |= {
            (p.asked, p.other, p.called_same) for p in said if p.asked not in self.plan.names_read
        }
        self.plan.names_read |= names.keys()
        found = [
            p for p in said if (p.asked, p.other) not in here and p.cell not in NO_DISTINCT_ROWS
        ]
        rows = read_rows(conn, {p.other for p in found}, keys_at_once=True)
        for p in found:
            if p.other not in rows or not rows[p.other].live or rows[p.other].key is None:
                continue
            whole = self.wholes.get(p.other) or Whole.of(rows[p.other])
            pair = LinkPair(names[p.asked].side(), whole.side(), ("g_loose",), Evidence())
            # a veto of today, a person's word among them, says that they are two
            if self.vetoes(conn, pair, self.on.levers) is None:
                partners.setdefault(p.asked, []).append((whole, p.called_same))

    def _group_for(self, s: Step, root: str | None) -> _Group | None:
        """The confirmed group both wholes of ``s`` lie in, answered on this round's root; only on a live serve."""
        if not self.groups or self.round_serve is None or not root:
            return None
        both = s.a.ids | s.b.ids
        for g in self.groups:
            if g.answer.engine_root == root and both <= g.ids:
                return g
        return None

    def _apart(self, x: Whole, y: Whole) -> bool:
        """A person's record or a recorded DIFFERENT already stands between two wholes."""
        return any(frozenset((p, q)) in self.apart for p in x.ids for q in y.ids) or any(
            (d <= x.ids and e <= y.ids) or (d <= y.ids and e <= x.ids) for d, e in self.different
        )

    def confirm_groups(
        self,
        conn: Connection,
        llm: Any,
        release: Callable[[], None],
        heartbeat: Callable[[], None] | None,
        width: int | None,
    ) -> None:
        """LINKPERF B5: ONE GROUP CONFIRMATION IN PLACE OF ROUNDS, in the design's shape: AN ANCHOR AND ITS VERIFIED SAME
        PARTNERS (a star; DESIGN-LINKPERF r2.1 3 B5). This round's joinable SAMEs (a cell that may apply them on this sha
        and root: under a refusing sha nothing is joinable, so nothing is asked) give each whole its partners; an anchor
        with 2 to GROUP_MAX - 1 partners not in another group is asked :func:`~km.graph.link.decide.ask_group`, the
        anchors with the most partners first. NO GROUP is asked over two members a pair of this round left NOT SAME (a
        refused swap or containment re-ask, looks that flipped, a DIFFERENT, a veto), nor over two members a person's
        record or a recorded DIFFERENT holds apart. A confirmed group answers the later rounds' pairs inside it
        (:meth:`by_code`, after the vetoes and group_guard); an unconfirmed or unheard one is only counted: its pairs are
        asked as today."""
        this_round = self.plan.steps[self.round_from :]
        same = [s for s in this_round if self._may_join(s) and not _from_group(s)]
        # every NOT SAME of THIS PLAN, any round (REVIEW-FABLE-PROMPTS r2 L1): an UNSURE left between two rows in an
        # earlier round is not asked again once their wholes grow, so it is matched by membership below
        not_same = [(s.a.ids, s.b.ids) for s in self.plan.steps if s.verdict != "same"]
        wholes: dict[frozenset[uuid.UUID], Whole] = {}
        partners: dict[frozenset[uuid.UUID], dict[frozenset[uuid.UUID], set[uuid.UUID]]] = {}
        for s in same:
            wholes[s.a.ids], wholes[s.b.ids] = s.a, s.b
            for x, y in ((s.a.ids, s.b.ids), (s.b.ids, s.a.ids)):
                partners.setdefault(x, {}).setdefault(y, set()).update(s.evidence.all_chunk_ids())
        used: set[frozenset[uuid.UUID]] = {w for g in self.groups for w in wholes if w <= g.ids}
        anchors = sorted(
            (k for k, v in partners.items() if len(v) >= 2),
            key=lambda k: (-len(partners[k]), wholes[k].order),
        )
        asked: list[tuple[frozenset[uuid.UUID], list[Whole], list[uuid.UUID]]] = []
        for anchor in anchors:
            if anchor in used:
                continue
            free = sorted(
                (k for k in partners[anchor] if k not in used), key=lambda k: wholes[k].order
            )
            if len(free) < 2:
                continue
            if len(free) > GROUP_MAX - 1:
                self.plan.counts["group_too_large"] += 1
                continue
            members = [wholes[anchor], *(wholes[k] for k in free)]
            pairs = [(x, y) for i, x in enumerate(members) for y in members[i + 1 :]]
            if any(
                (a <= x.ids and b <= y.ids) or (a <= y.ids and b <= x.ids)
                for x, y in pairs
                for a, b in not_same
            ):
                self.plan.counts["group_refused_pair"] += 1
                continue
            if any(self._apart(x, y) for x, y in pairs):
                self.plan.counts["group_known_apart"] += 1
                continue
            used.update(w.ids for w in members)
            chunks = set().union(*(partners[anchor][k] for k in free))
            ids = frozenset().union(*(w.ids for w in members))
            asked.append((ids, members, sorted(chunks, key=str)))
        if not asked:
            return
        asked.sort(key=lambda g: g[1][0].order)
        sides = [
            [side_pack(conn, w, chunks, located=self.located) for w in members]
            for _i, members, chunks in asked
        ]
        release()
        if self.round_serve is None:
            self.round_serve = self.serve.screened()
            self.plan.roots = self.round_serve.roots
        serve = self.round_serve
        endpoints = list(serve.roots)
        k = width or min(default_width(serve.cfg.endpoints).k, MAX_WIDTH)

        def one(unit: tuple[int, list[Any]]) -> GroupAnswer:
            n, members = unit
            with gateway_ledger.purpose(gateway_ledger.PURPOSE_GRAPH_LINK):
                return ask_group(llm, members, serve, endpoints[n % len(endpoints)], shape="star")

        answers = run_fanout(
            list(enumerate(sides)), one, k=k, on_tick=heartbeat, thread_name_prefix="km-link"
        )
        if self.serve.screened().roots != serve.roots:
            self.plan.counts["serve_moved"] += len(asked)
            return
        for (ids, _members, _chunks), answer in zip(asked, answers, strict=True):
            self.plan.counts["group_asked"] += 1
            if answer.confirmed:
                self.plan.counts["group_confirmed"] += 1
                self.groups.append(_Group(ids, answer))
            elif answer.confirmed is None:
                self.plan.counts["group_unheard"] += 1
            else:
                self.plan.counts["group_fell_back"] += 1

    def join_round(self, conn: Connection) -> None:
        """Join what this round may join, each whole once, in the fixed order."""
        steps = self.plan.steps
        two_years = self._two_years(conn)
        order = sorted(
            range(self.round_from, len(steps)), key=lambda i: (steps[i].a.order, steps[i].b.order)
        )
        taken: set[uuid.UUID] = set()
        for i in order:
            s = steps[i]
            if (s.a.ids | s.b.ids) & taken or not self._may_join(s):
                continue
            why, names = two_years(s)
            if why:
                steps[i] = replace(s, held=True, waits=why == "open")
                continue
            steps[i] = Step(**{**s.__dict__, "join": True, "names": names})
            one = joined(s.a, s.b)
            taken |= one.ids
            for e in one.ids:
                self.wholes[e] = one
                self.made_by[e] = s.needs | {i}
