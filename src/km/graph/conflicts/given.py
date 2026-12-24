"""D-4 FROM A GIVEN READING (controller D-2220): the act step for ONE named raised pair, its typing and verifying outcomes
handed in instead of read. No model is called here and none can be: nothing in this module takes a client.

Only D-2's and D-3's ANSWER is given. Every condition of the act stays the code's own, through the one road production
takes (``detect.Commit`` -> ``settle`` -> ``choose`` -> ``acts.write_act``): the store's gate rows and their certificate,
the document evidence (found here, never given), the authority tiers, a person's word on the row or on the supersession,
and that both statements still stand. So a caller cannot ask for an act, only show a reading and see which act is due.

For a scratch copy: put the gate rows to be tried in ITS km.adjudication_gates, call :func:`act_on`, and put the pair
back with :func:`restore`. The plane's switch must be on in ``cfg``, and, like every act, this refuses a personal
store; no database is told from another by its name (DESIGN-KG 1.11a). The caller owns the transaction.

NOT DONE HERE: no property link is written (the reading of two wordings is D-1's, not the act's), no supply is
counted and no comparison is queued. The gate rows must name ``plane.config_sha(conn)`` of the copy itself."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any, cast

from sqlalchemy import Connection, text

from km.common.config import Config
from km.graph.conflicts import acts, detect, evidence, mask, plane
from km.graph.conflicts import classes as K

__all__ = ["Outcome", "Taken", "act_on", "restore"]


@dataclass(frozen=True)
class Outcome:
    """What was read of the pair. Exactly one of: a code class (``machine_class`` alone, D-2); a verdict (D-3, with the
    ``engine_root`` it was given on; "not" names its class, "genuine" was said of ONE property); a reason there is
    no verdict (``held_reason``)."""

    machine_class: str | None = None
    verdict: str | None = None
    engine_root: str | None = None
    held_reason: str | None = None

    def __post_init__(self) -> None:
        if self.held_reason is not None:
            good = (
                self.held_reason in K.HELD_REASONS
                and self.machine_class is None
                and self.verdict is None
            )
        elif self.verdict is None:
            good = self.machine_class in K.CODE_CLASSES
        elif self.verdict == "not":
            good = self.machine_class in K.CLASS_TEXT and bool(self.engine_root)
        else:
            good = (
                self.verdict in ("genuine", "cannot_tell")
                and self.machine_class is None
                and bool(self.engine_root)
            )
        if not good:
            raise ValueError("not an outcome of the typing or the verifying step")


@dataclass(frozen=True)
class Taken:
    """``outcome``: the act and the state it set ("M-2.disclosed"), or why there is none ("unchanged",
    "left_to_the_person", "decided_by_a_person": he decided these two statements under another row). ``act_id``: the act
    written by this call."""

    outcome: str
    act_id: int | None


_PAIR_SQL = text(
    "SELECT c.claim_id, c.entity_id, c.doc_id, c.chunk_id, c.language, c.value_type, c.value_norm, c.value_raw,"
    " c.quote, c.scope, c.authority_tier, c.attribute_surface FROM km.claims c WHERE c.claim_id = ANY(CAST(:p AS text[]))"
)


def act_on(
    conn: Connection,
    tension_id: uuid.UUID,
    given: Outcome,
    *,
    cfg: Config | Mapping[str, Any],
    run_id: str | None = None,
    today: date | None = None,
) -> Taken:
    """Take the act that is due on the raised pair ``tension_id`` (a km.tensions row), and no other."""
    if not plane.acts_on(cfg):
        raise ValueError(
            "the conflict plane is off ([graph.conflict].acts, the producer, the shared store)"
        )
    t = conn.execute(
        text("SELECT entity_ids, pole_claims FROM km.tensions WHERE tension_id = :t"),
        {"t": tension_id},
    ).one_or_none()
    if t is None:
        raise ValueError("no such raised pair")
    acts.lock_entities(conn, t.entity_ids)
    found = {r.claim_id: r for r in conn.execute(_PAIR_SQL, {"p": list(t.pole_claims)})}
    if len(t.pole_claims) != 2 or set(found) != set(t.pole_claims):
        raise ValueError("the pair does not name two statements of the store")
    a, b = (cast(Any, found[p]) for p in t.pole_claims)
    cell = plane.pair_cell(
        plane.entity_cells(conn, [a.entity_id]).get(a.entity_id), a.language, b.language
    )
    docs = detect.read_docs(conn, {a.doc_id, b.doc_id})
    run = detect.Run(run_id=run_id or str(uuid.uuid4()))
    commit = detect.Commit(
        conn, run, entity_ids=[*t.entity_ids, a.entity_id], pairs=[("hard", "", t.pole_claims)]
    )
    held, root = given.held_reason, given.engine_root
    if given.verdict is not None and root != commit.gates.engine_root(cell):
        held = (
            K.HELD_SERVE
        )  # read on another engine than the cell's certificate names: no verdict (P-1)
    judgement = detect.Judgement(
        cell=cell,
        poles=(a.claim_id, b.claim_id),
        tiers=(a.authority_tier, b.authority_tier),
        chunks=tuple({c for c in (a.chunk_id, b.chunk_id) if c is not None}),
        docs=tuple({a.doc_id, b.doc_id}),
        machine_class=None if held else given.machine_class,
        verdict=None if held else given.verdict,
        held_reason=held,
        engine_root=root,
        replacement=evidence.find_replacement(
            detect.evidence_side(a, docs, a.attribute_surface),
            detect.evidence_side(b, docs, b.attribute_surface),
            today=today or date.today(),
        ),
        entity_id=a.entity_id,
        mask_key=mask.key(a.value_type, a.language, b.language),
    )
    if not commit.gates.is_lit(cell, "act"):
        return Taken(
            "act_gate_dark", None
        )  # an uncertified cell takes no act at all (detect's module text)
    before = acts.lock_tension(conn, tension_id)
    outcome = detect.settle(conn, tension_id, judgement, commit.gates, run, commit.decisions)
    after = acts.lock_tension(conn, tension_id)
    new = after is not None and before is not None and after.act_id != before.act_id
    return Taken(outcome, after.act_id if new and after is not None else None)


def restore(conn: Connection, act_id: int, *, reason: str) -> str:
    """Put the pair back as the act found it (its before-image), open to another reading. ``acts.revert_act``'s word."""
    return acts.revert_act(
        conn, act_id, actor=acts.RERUN_ACTOR + "given", reason=reason, queue=False
    )
