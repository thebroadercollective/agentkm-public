"""The dispatcher's policy — one tally per engine (design Rev 4 §0a), round-robin across
documents, floors by lane, head aging, placement. Pure: the clock is injected and there is
no I/O, so the starvation bound is a unit test, not a belief.

PUS (DESIGN §2.7, R-141b-8): every waiter has an OWNER (``corpus`` or ``u:<id>``). The pick is
lane floors (global) -> owner round-robin -> inside the chosen owner, that owner's aged heads,
else that owner's per-document rotation. With only ``corpus`` present the owner rotation has one
member and the order is the pre-PUS order exactly (tests/unit/dispatch/test_policy_owner.py).
"""

from __future__ import annotations

import re
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field

from km.dispatch.config import DispatchConfig, EngineSpec

PSEUDO_DOC = "_"
#: The team corpus's owner; a personal store's owner is ``u:<id>`` (DESIGN §2.7).
CORPUS_OWNER = "corpus"
#: The longest ``<id>`` in ``u:<id>`` the dispatcher admits (a bound on the owner-rotation key, not a user rule).
OWNER_ID_MAX = 256
#: Control characters (C0, DEL, C1) — never part of a minted user id.
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def parse_owner(raw: object) -> str | None:
    """The ``/acquire`` body's ``owner``: absent or null -> ``corpus`` (a worker that predates PUS); ``corpus`` or
    ``u:<id>`` -> itself; anything else -> None (the server refuses it, 400 — a malformed owner would open its own
    turn in the owner rotation).

    ``<id>`` is validated by SHAPE, not by charset (REVIEW-r1): a real user id is ``display.strip().lower()``
    (``km.cli.users.mint_user_id``), so spaces inside, non-ASCII (RU) names and email-style ids are all legal. It
    must be non-empty, at most :data:`OWNER_ID_MAX` characters, carry no control character and no leading or
    trailing whitespace (the domain ``mint_user_id`` produces)."""
    if raw is None:
        return CORPUS_OWNER
    if not isinstance(raw, str):
        return None
    if raw == CORPUS_OWNER:
        return raw
    if not raw.startswith("u:"):
        return None
    uid = raw[2:]
    if not uid or len(uid) > OWNER_ID_MAX or uid != uid.strip() or _CONTROL_RE.search(uid):
        return None
    return raw


@dataclass
class Waiter:
    wid: int
    capability: str
    lane: str
    stage: str | None
    job_id: int | None
    doc_id: str | None
    priority: int
    enqueued_at: float
    engines: frozenset[str] = frozenset()
    last_poll_at: float = 0.0
    owner: str = CORPUS_OWNER

    @property
    def doc(self) -> str:
        return self.doc_id or PSEUDO_DOC


@dataclass(frozen=True)
class Admission:
    wid: int
    ticket: str
    endpoint: str
    exempt: bool


@dataclass
class _Ticket:
    adm: Admission
    waiter: Waiter
    issued_at: float
    presented: bool = False


@dataclass
class _EngineState:
    spec: EngineSpec
    down_since: float | None = None
    last_admit_at: float | None = None
    #: PUS: the owner rotation, and one per-document rotation PER OWNER (a single shared document rotation would be
    #: pruned to the chosen owner's documents on every pick and lose the other owners' places).
    owners: OrderedDict[str, None] = field(default_factory=OrderedDict)
    doc_cycles: dict[str, OrderedDict[str, None]] = field(default_factory=dict)


class Scheduler:
    def __init__(
        self,
        dc: DispatchConfig,
        *,
        clock: Callable[[], float],
        ticket_factory: Callable[[], str] | None = None,
    ) -> None:
        self.dc = dc
        self.clock = clock
        self._new_ticket = ticket_factory or (lambda: uuid.uuid4().hex)
        self._engines = {n: _EngineState(spec=s) for n, s in dc.engines.items()}
        now0 = clock()
        for st in self._engines.values():
            st.last_admit_at = now0
        self._waiters: OrderedDict[int, Waiter] = OrderedDict()
        self._tickets: dict[str, _Ticket] = {}
        self._affinity: dict[str, str] = {}
        self.total_admits = 0

    # ---- inputs ----------------------------------------------------------------
    def enqueue(self, w: Waiter) -> None:
        if not w.engines:
            w.engines = frozenset(e.name for e in self.dc.engines_for(w.capability))
        if not w.last_poll_at:
            w.last_poll_at = self.clock()
        self._waiters[w.wid] = w

    def apply_config(self, dc: DispatchConfig) -> None:
        """OI-590 / R-122-19: adopt a hot-reloaded configuration IN PLACE — same engine set, new specs.

        Every per-engine state survives (tickets, waiters, down marks, the round-robin cycle, affinity pins):
        only ``spec`` is swapped, and ``step`` / ``_pick`` read ``st.spec.cap`` / ``st.spec.floors`` on every
        call, so the new cap and floors are live at the next drain. A LOWERED cap preempts nothing — running
        tickets finish and release; no new admission is made while ``used >= cap``. Adding or removing an engine
        is a restart (the ruling), so a different engine set RAISES before anything is touched."""
        if set(dc.engines) != set(self._engines):
            raise ValueError(
                f"apply_config: engine set differs ({sorted(self._engines)} -> {sorted(dc.engines)}); "
                "adding or removing an engine needs a restart (R-122-19)"
            )
        self.dc = dc
        for name, spec in dc.engines.items():
            self._engines[name].spec = spec

    def repin_lane_to(self, lane: str, engine: str) -> int:
        """C8 (branch review MINOR-1): pin every QUEUED waiter of ``lane`` whose engine set contains
        ``engine`` to that engine alone. `_pin_to_affinity` calls it so a claim-plane chat waiter
        widened under the lever cannot be admitted on the other engine after a mid-flight flip to
        affinity — `_eligible` passes any engine in the set for a non-extract lane whatever the
        placement, so the SET is the only thing that pins. Returns how many were re-pinned."""
        n = 0
        for w in self._waiters.values():
            if w.lane == lane and engine in w.engines and w.engines != frozenset({engine}):
                w.engines = frozenset({engine})
                n += 1
        return n

    def touch(self, wid: int) -> None:
        w = self._waiters.get(wid)
        if w is not None:
            w.last_poll_at = self.clock()

    def cancel(self, wid: int) -> None:
        self._waiters.pop(wid, None)

    def ghosts(self, older_than_s: float) -> list[int]:
        now = self.clock()
        return [w.wid for w in self._waiters.values() if now - w.last_poll_at > older_than_s]

    def present(self, ticket: str) -> Admission | None:
        t = self._tickets.get(ticket)
        if t is None:
            return None
        t.presented = True
        return t.adm

    def has_ticket(self, ticket: str) -> bool:
        return ticket in self._tickets

    def ticket_info(self, ticket: str) -> tuple[Waiter, float] | None:
        """``(waiter, issued_at)`` of a LIVE ticket, or None (plan OUTAGE Row 3 (e)): the forward
        reads WHO it carries (the waiter's job_id / doc_id / stage) and WHEN it was admitted (an
        episode closes only on a 2xx from a ticket issued after the engine's last restore). Pure."""
        t = self._tickets.get(ticket)
        if t is None:
            return None
        return t.waiter, t.issued_at

    def waiters(self) -> list[dict]:
        """One entry per LIVE waiter (plan OUTAGE Row 3 (f), r6): ``{job_id, doc_id, stage, lane,
        engines (sorted), waited_s, owner}`` — the per-job identity of the jobs holding at /acquire.

        Read by the /status HANDLER only, never by :meth:`snapshot`: the snapshot is what the 60 s
        mirror persists as the ``dispatch.snapshot`` row, and per-job identity does not belong in
        a persisted 60 s row (that row's key set is pinned). A waiter swept as a ghost is gone."""
        now = self.clock()
        return [
            {
                "job_id": w.job_id,
                "doc_id": w.doc_id,
                "stage": w.stage,
                "lane": w.lane,
                "engines": sorted(w.engines),
                "waited_s": now - w.enqueued_at,
                "owner": w.owner,
            }
            for w in self._waiters.values()
        ]

    def release(self, ticket: str) -> bool:
        return self._tickets.pop(ticket, None) is not None

    def expire_tickets(self) -> list[str]:
        # A presented ticket is release-only by contract from here on: once a caller has
        # actually taken delivery (present() sets presented=True) it must release the ticket
        # itself (the server does this in a `finally`, Task 4) — expiry never reclaims it.
        now = self.clock()
        gone = [
            k
            for k, t in self._tickets.items()
            if not t.presented and now - t.issued_at > self.dc.ticket_ttl_s
        ]
        for k in gone:
            del self._tickets[k]
        return gone

    def mark_down(self, engine: str, down: bool) -> None:
        st = self._engines[engine]
        if down:
            if st.down_since is None:
                st.down_since = self.clock()
        else:
            st.down_since = None

    # ---- accounting ------------------------------------------------------------
    def _running(self, engine: str) -> list[_Ticket]:
        return [t for t in self._tickets.values() if t.adm.endpoint == engine]

    def _used(self, engine: str) -> int:
        return sum(1 for t in self._running(engine) if not t.adm.exempt)

    def _waiting_on(self, engine: str, lane: str | None = None) -> list[Waiter]:
        return [
            w
            for w in self._waiters.values()
            if engine in w.engines and (lane is None or w.lane == lane)
        ]

    # ---- placement -------------------------------------------------------------
    def _eligible(self, w: Waiter, engine: str) -> bool:
        if engine not in w.engines:
            return False
        if self.dc.placement == "free" or w.capability != "extract" or w.lane != "extract":
            return True
        home = self._affinity.get(w.doc)
        if home is None:
            home = min(w.engines, key=lambda e: (self._used(e), e))
            self._affinity[w.doc] = home
        elif self._engines[home].down_since is not None:
            # the pin is stale: re-pin to the least-loaded HEALTHY candidate so a down engine
            # can't strand a document forever (heads can't rescue it — they filter from
            # eligibility-filtered cands — and all_down_for/stalled_engines would otherwise
            # blame the wrong engine). If every candidate is down, keep the pin: all_down_for
            # and hold_s semantics still need a stable home to measure against.
            healthy = [e for e in w.engines if self._engines[e].down_since is None]
            if healthy:
                home = min(healthy, key=lambda e: (self._used(e), e))
                self._affinity[w.doc] = home
        return engine == home

    # ---- the pick --------------------------------------------------------------
    def _pick(self, engine: str, now: float) -> Waiter | None:
        st = self._engines[engine]
        cands = [
            w
            for w in self._waiters.values()
            if st.spec.capability == w.capability and self._eligible(w, engine)
        ]
        if not cands:
            return None
        for lane, minimum in st.spec.floors.items():
            running = sum(1 for t in self._running(engine) if t.waiter.lane == lane)
            lane_cands = [w for w in cands if w.lane == lane]
            if lane_cands and running < minimum:
                return min(lane_cands, key=lambda w: w.enqueued_at)
        owner = self._next_owner(st, cands)
        cands = [w for w in cands if w.owner == owner]
        st.owners.move_to_end(owner)  # one admission per owner per rotation
        heads = [w for w in cands if now - w.enqueued_at >= self.dc.age_head_s]
        if heads:
            return min(heads, key=lambda w: w.enqueued_at)
        cycle = st.doc_cycles.setdefault(owner, OrderedDict())
        present = {w.doc for w in cands}
        for d in list(cycle):
            if d not in present:
                cycle.pop(d, None)
        for d in sorted(
            present,
            key=lambda d: (
                min(w.priority for w in cands if w.doc == d),
                min(w.enqueued_at for w in cands if w.doc == d),
            ),
        ):
            cycle.setdefault(d, None)
        d = next(iter(cycle))
        cycle.move_to_end(d)  # one admission per document per rotation
        return min((w for w in cands if w.doc == d), key=lambda w: w.enqueued_at)

    @staticmethod
    def _next_owner(st: _EngineState, cands: list[Waiter]) -> str:
        """The owner whose turn it is on this engine (DESIGN §2.7). Owners with no candidate leave the rotation (and
        their document rotation is dropped); a newly present owner joins at the END, ordered among the newcomers like
        documents are (best priority, then oldest waiter). With one owner present this is that owner, always."""
        present = {w.owner for w in cands}
        for o in list(st.owners):
            if o not in present:
                st.owners.pop(o, None)
                st.doc_cycles.pop(o, None)
        for o in sorted(
            present,
            key=lambda o: (
                min(w.priority for w in cands if w.owner == o),
                min(w.enqueued_at for w in cands if w.owner == o),
                o,
            ),
        ):
            st.owners.setdefault(o, None)
        return next(iter(st.owners))

    def step(self) -> list[Admission]:
        now = self.clock()
        out: list[Admission] = []
        # WHY least-loaded first: under free placement the emptier extract engine must take the
        # next waiter, or one engine idles while the other queues (the OI-190 tail, design §1 G1).
        for engine in sorted(self._engines, key=lambda e: (self._used(e), e)):
            st = self._engines[engine]
            if st.down_since is not None:
                continue
            while True:
                if not st.spec.exempt and self._used(engine) >= st.spec.cap:
                    break
                w = self._pick(engine, now)
                if w is None:
                    break
                adm = Admission(
                    wid=w.wid, ticket=self._new_ticket(), endpoint=engine, exempt=st.spec.exempt
                )
                self._tickets[adm.ticket] = _Ticket(adm=adm, waiter=w, issued_at=now)
                del self._waiters[w.wid]
                st.last_admit_at = now
                self.total_admits += 1
                out.append(adm)
        return out

    # ---- observability -----------------------------------------------------------
    def stalled_engines(self) -> list[str]:
        now = self.clock()
        out = []
        for engine, st in self._engines.items():
            if st.down_since is not None or st.spec.exempt:
                continue
            if (
                self._waiting_on(engine)
                and self._used(engine) < st.spec.cap
                and now - (st.last_admit_at or 0.0) > self.dc.liveness_s
            ):
                out.append(engine)
        return out

    def all_down_for(self, wid: int) -> float | None:
        w = self._waiters.get(wid)
        if w is None:
            return None
        downs = [self._engines[e].down_since for e in w.engines]
        if not downs or any(d is None for d in downs):
            return None
        return self.clock() - max(d for d in downs if d is not None)

    def snapshot(self) -> dict:
        now = self.clock()
        return {
            "mode": self.dc.mode,
            "phase": self.dc.phase,
            "placement": self.dc.placement,
            "claim_plane_free_placement": self.dc.claim_plane_free_placement,
            "total_admits": self.total_admits,
            "engines": {
                e: {
                    "gpu": st.spec.gpu,
                    "cap": st.spec.cap,
                    "exempt": st.spec.exempt,
                    # R-120-4 (session 120): the resolved steering floors, so `/status` and the
                    # persisted `dispatch.snapshot` mirror show the LOADED layout (the W9-D
                    # lever-proof asserts it there, never by reading km.toml).
                    "floors": dict(st.spec.floors),
                    "used": self._used(e),
                    "running": len(self._running(e)),
                    "down": st.down_since is not None,
                    "waiting": len(self._waiting_on(e)),
                    "waiting_by_lane": {
                        lane: len(self._waiting_on(e, lane))
                        for lane in {w.lane for w in self._waiting_on(e)}
                    },
                    "oldest_wait_s": max(
                        (now - w.enqueued_at for w in self._waiting_on(e)), default=0.0
                    ),
                }
                for e, st in self._engines.items()
            },
            "tickets": {
                k: {
                    "endpoint": t.adm.endpoint,
                    "exempt": t.adm.exempt,
                    "lane": t.waiter.lane,
                    "stage": t.waiter.stage,
                    "doc_id": t.waiter.doc_id,
                    "job_id": t.waiter.job_id,
                    "presented": t.presented,
                    "age_s": now - t.issued_at,
                }
                for k, t in self._tickets.items()
            },
            "stalled": self.stalled_engines(),
        }
