"""The new knowledge graph's exception classes (PLAN-K3 r0 L1; TST.08).

Every class here has an explicit row in tests/unit/orchestrator/test_outage_classify.py (a new class with no row
fails there). All but one are CHARGED: each describes a defect or a refusal of THIS system's own state, never a dead
plane, so an attempt that raises one counts toward max_attempts like any content failure. The one OUTAGE is
:class:`ServeRootUnreadable` (the serve's identity could not be read: a dead or unreadable plane, D-2306).

A Wave B lane that needs a new class hands lane L1 a fragment (the class and its row) instead of defining one in its
own package (PLAN-K3 r0 section 3.0; PLAN-W11DEL r1 X-15).
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterable

__all__ = [
    "ContractViolation",
    "GraphError",
    "GraphStageNotBuilt",
    "MergeRefusedByPerson",
    "RemovalRuleError",
    "ReplayMiss",
    "ServeRootUnreadable",
]


class GraphError(Exception):
    """Base of every graph error. Never raised bare."""


class ContractViolation(GraphError):
    """A value outside a closed contract vocabulary, or a row that breaks the contract's shape, handed to a
    contract-level writer (km.graph.contract). A code defect of the caller: never retried into success."""


class GraphStageNotBuilt(GraphError):
    """A job of `admit` or `link` reached the CF-1 stub (D-2169 m-17). Nothing in the code queues one, so the job was
    put there by hand, or a lane's re-route landed before the next stage's body (the chain's interim rule, CONTRACT-K3
    section 4). The stub RAISES instead of completing the job: the job ends 'failed', visibly and re-queueable for
    the real body, never 'done'."""

    def __init__(self, stage: str, lane: str) -> None:
        super().__init__(
            f"stage {stage!r} is registered but not built: K3 lane {lane} lands its handler (CONTRACT-K3 section 4)"
        )
        self.stage = stage
        self.lane = lane


class ReplayMiss(GraphError):
    """REPLAY MODE asked the replay source for an input the recorded log does not hold (a description vector, a
    guard outcome, a G-VEC list, a decision or an address that resolves to no row, two rows or another survivor).

    DESIGN-KG 1.11 step (4): a miss is counted and listed and STOPS the switch: a defect to explain, never a decision
    taken again in silence.

    THE LOOKUP KEY IS TEXT-BEARING for the kinds that name a mention (its surface is in the key; LANE.09), and an
    exception's message is what a failed job and its log keep. So the MESSAGE carries the kind and the key's sha256
    only; the key itself stays on the ``lookup_key`` attribute for the replay's own local-only miss list."""

    def __init__(self, kind: str, lookup_key: str) -> None:
        digest = hashlib.sha256(lookup_key.encode("utf-8")).hexdigest()
        super().__init__(f"replay miss: kind={kind} key_sha256={digest}")
        self.kind = kind
        self.lookup_key = lookup_key


class MergeRefusedByPerson(GraphError, ValueError):
    """A merge BY THE MACHINE (km.claims.merge:merge_entities with ``by`` = 'machine', the ledger read: [graph].enabled on,
    the corpus plane) of two rows that carry the two sides of a STANDING person's record (FRAGMENT-P-ANCHOR r1.1 R1, the
    carrier block; CONTRACT-K3 3.7; INV.03: a machine never overwrites a person's act). Raised under both rows' locks and
    BEFORE ANY WRITE: nothing of the merge is done. A ValueError as the merge's other refusals are, so that a caller that
    catches those catches it too; every machine caller catches it PER PAIR and counts it (a run of merges goes on with the
    next pair). CHARGED: a correct caller never lets it escape; one that does carries out a merge a person ruled out.

    The message names the two row ids and the record ids only (no text)."""

    def __init__(self, winner: uuid.UUID, loser: uuid.UUID, decision_ids: Iterable[int]) -> None:
        self.winner = winner
        self.loser = loser
        self.decision_ids = tuple(sorted(decision_ids))
        super().__init__(
            f"merge of {winner} and {loser} refused: they carry the two sides of a person's record "
            f"{', '.join(str(d) for d in self.decision_ids)} (a machine never joins what a person took apart)"
        )


class RemovalRuleError(GraphError):
    """A removal rule (the protocol of km.graph.contract.removal) refused its scope or found the store in a state it
    cannot apply its ruled behaviour to. PLAN-W11DEL r1 P-6: it fails that document alone (one transaction a
    document; the batch reports it)."""


class ServeRootUnreadable(GraphError):
    """THE ONE OUTAGE CLASS HERE (K3 lane L3a, choice 17 as ruled, D-2306). The link stage's door
    (km.graph.link.decide.Serve.screened, the plane's own campaign.screen_serve) found no STATED weights root for
    ``endpoints`` (lane s147-stated, R-147-264: the endpoint -> model record has no entry; before it, the engine-reported
    root could not be read). That is "could not ask": nothing is decided and nothing is written (INV.03b's
    refusal has no bypass, dev_mode included), and it says nothing about the job, so km.orchestrator.outage classifies
    it OUTAGE: the job is queued again without a charge and the orchestrator's gateway key opens. A KNOWN different
    root refused without dev_mode stays the door's ValueError (the configuration's, CHARGED).

    The message is the door's own (endpoint names, roots, phase: no corpus text)."""

    def __init__(self, endpoints: tuple[str, ...], detail: str) -> None:
        super().__init__(detail)
        self.endpoints = endpoints
