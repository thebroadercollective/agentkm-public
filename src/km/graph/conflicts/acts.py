"""THE ACT LEDGER, THE WRITER'S RULES AND THE REVERT (DESIGN-KG 1.8.2; KG-REQ R4-G1; P-1 TEXT-B signed, R-147-82).

WHAT THE MACHINE WRITES ON A TENSION: machine_state, machine_class, machine_act_id; dismissed_spurious for M-1; the
engine's tombstone retracted_at / retracted_reason; needs_reeval. On a claim: superseded_by, for M-4, while it is NULL.
NEVER status, visibility, resolved_by, resolution_*, ttype, engine_rationale, and it never deletes a row.

``tensions.machine_act_id`` IS THE OWNERSHIP TOKEN: the act whose writing stands. Every person's route clears it
(km.api.tensions), so a machine write that finds the token gone finds a person's row.

A PERSON'S ACT IS NEVER OVERWRITTEN. :func:`lock_tension` takes the row lock in ONE statement and reads the person test
in the NEXT: a single statement would read the audit log as it was before it waited for the lock, and miss the person
who held it. Person-touched = status not open, visibility 'user', any ``tension.*`` audit row by a non-``system:`` actor, or
a dismissal the plane did not write. A revert by a person writes such a row: the machine does not act on that pair again.

THE POINTERS OF A ROW (:func:`standing_pointers`, the one reader of them: the writer, the reverts, the retraction and the
removal rule all go through it). Two documents may state the replaced value: one cluster, two facts, each superseded by its
own M-4 act as it becomes the primary. A row may so own several pointers. A new act takes off the pointer of the fact it
judges; the pointer of ANOTHER fact of the same value rests on its own act and stays, until the row is retracted or a
person undoes the pair: then every one of them goes.

EVERY ACT IS ONE ROW of km.conflict_acts with the BEFORE-IMAGE of every column it changed (ids, enumerated values, flags,
one timestamp; never text) and one ``tension.*`` audit row. :func:`revert_act` puts the before-image back exactly.

The caller owns the transaction and, where it writes, holds the entity locks (M31) before the first write."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, text

from km.claims.adjudication.actors import is_machine_actor
from km.graph.conflicts import classes as K
from km.graph.conflicts import decided
from km.graph.conflicts.plane import GATE_LOCK, OUTLIVED, Gates, entity_cells, showing
from km.graph.contract.ids import ID_TOKEN_RE
from km.graph.contract.vocab import CONFLICT_ACTS, MACHINE_STATES, VERIFIER_VERDICTS, require
from km.graph.errors import ContractViolation

__all__ = [
    "ACT_ACTION",
    "MACHINE",
    "RERUN_ACTOR",
    "REVERT_ACTION",
    "Act",
    "Pointer",
    "TensionRow",
    "cell_of_row",
    "ever_acted",
    "judge_again",
    "lock_entities",
    "lock_free",
    "lock_gates",
    "lock_tension",
    "person_touched_sql",
    "recorded_statements",
    "release_to_person",
    "retract",
    "revert_act",
    "revert_run",
    "standing_pointers",
    "subjects_of",
    "undo_pointers",
    "unshow_cell",
    "unshow_outlived",
    "write_act",
]

MACHINE = "machine"
#: The audit actor of a machine act (``km.reports.precision`` reads the ``system:`` prefix: a machine's dismissal is no
#: adjudication).
ACTOR = "system:conflict-plane"
#: The actor prefix of a revert that leaves its pairs OPEN to the machine (``km conflicts revert --rejudge``).
RERUN_ACTOR = "system:conflict-plane-revert:"
ACT_ACTION = "tension.conflict_act"
REVERT_ACTION = "tension.conflict_revert"

_COLUMNS = (
    "dismissed_spurious",
    "machine_state",
    "machine_class",
    "machine_act_id",
    "needs_reeval",
    "retracted_at",
    "retracted_reason",
)


def person_touched_sql(alias: str = "t") -> str:
    """A person has acted on the tension (module docstring). The ``ref ? 'tension_id'`` and ``LIKE 'tension.%'``
    qualifiers are the partial index's own (migration 0035): without them the planner reads the whole audit log."""
    a = alias
    return (
        f"({a}.status <> 'open' OR {a}.visibility = 'user'"
        f" OR ({a}.dismissed_spurious AND {a}.machine_state IS DISTINCT FROM 'set_aside')"
        " OR EXISTS (SELECT 1 FROM km.audit_log pa WHERE pa.ref ? 'tension_id'"
        f" AND pa.ref ->> 'tension_id' = {a}.tension_id::text AND pa.action LIKE 'tension.%'"
        " AND (pa.actor IS NULL OR pa.actor NOT LIKE 'system:%')))"
    )


@dataclass(frozen=True)
class TensionRow:
    tension_id: uuid.UUID
    entity_ids: tuple[uuid.UUID, ...]
    pole_claims: tuple[str, ...]
    person: bool
    values: Mapping[str, Any]

    @property
    def act_id(self) -> int | None:
        return self.values["machine_act_id"]

    @property
    def state(self) -> str | None:
        return self.values["machine_state"]


_LOCK_SQL = text(
    "SELECT tension_id FROM km.tensions WHERE tension_id = CAST(:t AS uuid) FOR UPDATE"
)
_READ_SQL = text(
    "SELECT t.tension_id, t.entity_ids, t.pole_claims,"
    f" {person_touched_sql('t')} AS person, {', '.join('t.' + c for c in _COLUMNS)}"
    " FROM km.tensions t WHERE t.tension_id = CAST(:t AS uuid)"
)


def lock_tension(conn: Connection, tension_id: uuid.UUID | str) -> TensionRow | None:
    """Lock, THEN read (module docstring). ``None`` = no such row."""
    if conn.execute(_LOCK_SQL, {"t": str(tension_id)}).first() is None:
        return None
    return lock_free(conn, tension_id)


def lock_free(conn: Connection, tension_id: uuid.UUID | str) -> TensionRow | None:
    """The row as it reads now, without a lock: to learn which subjects to lock first. Nothing is written on it."""
    r = conn.execute(_READ_SQL, {"t": str(tension_id)}).mappings().one_or_none()
    if r is None:
        return None
    return TensionRow(
        r["tension_id"],
        tuple(r["entity_ids"]),
        tuple(r["pole_claims"]),
        bool(r["person"]),
        {c: r[c] for c in _COLUMNS},
    )


def release_to_person(conn: Connection, tension_id: uuid.UUID | str) -> None:
    """A person's act takes the row: the plane's three columns are cleared. No row matches where the plane never acted."""
    conn.execute(
        text(
            "UPDATE km.tensions SET machine_state = NULL, machine_class = NULL, machine_act_id = NULL"
            " WHERE tension_id = CAST(:t AS uuid) AND machine_act_id IS NOT NULL"
        ),
        {"t": str(tension_id)},
    )


def lock_gates(conn: Connection, *, exclusive: bool = False) -> None:
    fn = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    conn.execute(text(f"SELECT {fn}(hashtext(:k))"), {"k": GATE_LOCK})


def lock_entities(conn: Connection, entity_ids: Iterable[uuid.UUID]) -> None:
    for e in sorted({str(x) for x in entity_ids}):
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:e))"), {"e": e})


@dataclass(frozen=True)
class Act:
    """One act to write. ``evidence``: ids, hashes, cue ids and offsets, never text."""

    act: str
    state: str | None
    cell: str
    machine_class: str | None = None
    verdict: str | None = None
    config_sha: str | None = None
    engine_root: str | None = None
    evidence: Mapping[str, Any] = field(default_factory=dict)
    #: M-4: ``(loser, winner)``
    supersede: tuple[str, str] | None = None
    #: the property link whose verdict this act rests on
    link_id: int | None = None
    #: the link was first written as the ground of THIS act
    new_link: bool = False
    needs_reeval: bool = False
    retracted_reason: str | None = None
    actor: str = MACHINE

    def __post_init__(self) -> None:
        require(self.act, CONFLICT_ACTS, "conflict_acts.act")
        if self.state is not None:
            require(self.state, MACHINE_STATES, "tensions.machine_state")
        if self.verdict is not None:
            require(self.verdict, VERIFIER_VERDICTS, "conflict_acts.verdict")
        if self.machine_class is not None:
            require(self.machine_class, K.CLASS_TEXT, "tensions.machine_class")
        if self.retracted_reason is not None:
            require(self.retracted_reason, K.RETRACT_REASONS, "tensions.retracted_reason")
        _ids_only(self.evidence)

    def signature(self, poles: Iterable[str]) -> str:
        """What the act SAYS about its pair. A later run whose act would say the same writes nothing (M-6 only where
        something changed)."""
        ev = self.evidence
        said = [
            sorted(poles),
            self.state,
            self.machine_class,
            self.verdict,
            self.config_sha,
            self.engine_root,
            self.supersede,
            self.link_id,
            self.retracted_reason,
            self.needs_reeval,
            ev.get("held_reason"),
            ev.get("preferred"),
            ev.get("replaceable"),
        ]
        return hashlib.sha256(json.dumps(said).encode()).hexdigest()


def _ids_only(v: Any) -> None:
    """Evidence holds ids, hashes, counts and closed words: a string that is not shaped like an id is refused, and the
    refusal never shows it (LANE.09)."""
    if isinstance(v, str):
        if ID_TOKEN_RE.fullmatch(v) is None:
            raise ContractViolation("conflict_acts.evidence: a value that is not an id token")
    elif isinstance(v, Mapping):
        for k, x in v.items():
            _ids_only(str(k))
            _ids_only(x)
    elif isinstance(v, list | tuple):
        for x in v:
            _ids_only(x)
    elif v is not None and not isinstance(v, int | float | bool | uuid.UUID):
        raise ContractViolation("conflict_acts.evidence: not an id, a number or a flag")


_INSERT_ACT_SQL = text(
    "INSERT INTO km.conflict_acts (tension_id, act, machine_class, verdict, config_sha, engine_root, evidence,"
    " before_image, link_id, cell, actor) VALUES (CAST(:t AS uuid), :act, :cls, :verdict, :cfg, :root,"
    " CAST(:ev AS jsonb), CAST(:bi AS jsonb), :link, :cell, :actor) RETURNING act_id"
)
_AUDIT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb))"
)
_SET_SQL = text(
    "UPDATE km.tensions SET "
    + ", ".join(f"{c} = :{c}" for c in _COLUMNS)
    + " WHERE tension_id = CAST(:t AS uuid)"
)


def _json(v: Any) -> str:
    return json.dumps(
        v, sort_keys=True, default=lambda x: x.isoformat() if isinstance(x, datetime) else str(x)
    )


def _audit(conn: Connection, actor: str, action: str, ref: Mapping[str, Any]) -> None:
    conn.execute(_AUDIT_SQL, {"a": actor, "ac": action, "r": _json(ref)})


def _point(conn: Connection, claim: str, *, old: str | None, new: str | None) -> bool:
    """Compare-and-set one supersession pointer. A pointer is set only at a fact that exists."""
    if new is not None:
        if (
            conn.execute(text("SELECT 1 FROM km.claims WHERE claim_id = :c"), {"c": new}).first()
            is None
        ):
            return False
    return (
        conn.execute(
            text(
                "UPDATE km.claims SET superseded_by = :new WHERE claim_id = :c"
                " AND superseded_by IS NOT DISTINCT FROM :old"
            ),
            {"c": claim, "new": new, "old": old},
        ).rowcount
        == 1
    )


@dataclass(frozen=True)
class Pointer:
    """One supersession pointer a machine act set and that still stands as its act."""

    act_id: int
    loser: str
    winner: str

    @property
    def pair(self) -> tuple[str, str]:
        return self.loser, self.winner


#: An M-4 act stands while it is not reverted and no later act took its pointer off (the later act's before-image names the
#: fact). ``n``: that later act; a revert's own row names the fact it put back, and is none.
POINTER_STANDS = (
    "a.act = 'M-4' AND a.reverted_by IS NULL AND NOT EXISTS (SELECT 1 FROM km.conflict_acts n"
    " WHERE n.tension_id = a.tension_id AND n.act_id > a.act_id AND n.reverted_by IS NULL"
    " AND NOT n.evidence ? 'reverts' AND n.before_image -> 'claims' ? (a.evidence -> 'supersede' ->> 0))"
)
_POINTERS_SQL = text(
    "SELECT a.act_id, c.claim_id, c.superseded_by FROM km.conflict_acts a JOIN km.claims c"
    " ON c.claim_id = a.evidence -> 'supersede' ->> 0 AND c.superseded_by = a.evidence -> 'supersede' ->> 1"
    f" WHERE a.tension_id = CAST(:t AS uuid) AND {POINTER_STANDS} ORDER BY a.act_id DESC"
)


def standing_pointers(conn: Connection, tension_id: uuid.UUID | str) -> list[Pointer]:
    """Every pointer of the tension that a machine act set and that still stands, newest first (module docstring)."""
    return [
        Pointer(int(r.act_id), r.claim_id, r.superseded_by)
        for r in conn.execute(_POINTERS_SQL, {"t": str(tension_id)})
    ]


def ever_acted(conn: Connection, tension_id: uuid.UUID | str) -> bool:
    """Has the plane ever acted on the tension? Never asked on a personal store (no grant)."""
    return (
        conn.execute(
            text("SELECT 1 FROM km.conflict_acts WHERE tension_id = CAST(:t AS uuid) LIMIT 1"),
            {"t": str(tension_id)},
        ).first()
        is not None
    )


def subjects_of(conn: Connection, row: TensionRow) -> set[uuid.UUID]:
    """The subjects the row names and the ones its facts stand on NOW (a merge moves the facts, never the row)."""
    return {*row.entity_ids, *_subjects_now(conn, row.pole_claims)}


def _subjects_now(conn: Connection, claims: Iterable[str]) -> set[uuid.UUID]:
    return set(
        conn.execute(
            text(
                "SELECT DISTINCT entity_id FROM km.claims WHERE claim_id = ANY(CAST(:c AS text[]))"
            ),
            {"c": list(claims)},
        ).scalars()
    )


def recorded_statements(conn: Connection, row: TensionRow) -> list[dict[str, str]]:
    """What stays the same of the two statements when their facts are read again (``decided``): as the facts that stand say,
    or, for one that is gone, as the last act that saw it recorded."""
    now = {c: s.record() for c, s in decided.statements(conn, row.pole_claims).items()}
    gone = [p for p in row.pole_claims if p not in now]
    if gone:
        for (was,) in conn.execute(
            text(
                "SELECT evidence -> 'facts' FROM km.conflict_acts WHERE tension_id = CAST(:t AS uuid)"
                " AND evidence ? 'facts' ORDER BY act_id"
            ),
            {"t": str(row.tension_id)},
        ):
            now.update({x["claim"]: x for x in was if x.get("claim") in gone})
    return [now[p] for p in sorted(now)]


def write_act(conn: Connection, row: TensionRow, act: Act) -> int | None:
    """Write ``act`` on the row :func:`lock_tension` returned. The earlier act of the plane on it, if one stands, is
    undone by the same writing: its state by the new one, its pointers explicitly (module docstring); the before-image
    holds both, so a revert of this act brings the earlier one back. ``None`` = nothing written: the row is a person's, or
    the loser's pointer is not free (a person's supersession)."""
    if row.person:
        return None
    claims: dict[str, str | None] = {}
    standing = standing_pointers(conn, row.tension_id)
    for p in standing:
        if p.pair == act.supersede:
            continue
        if act.state is None or p.loser in row.pole_claims:
            _point(conn, p.loser, old=p.winner, new=None)
            claims[p.loser] = p.winner
    if act.supersede is not None and act.supersede not in {p.pair for p in standing}:
        loser, winner = act.supersede
        if not _point(conn, loser, old=None, new=winner):
            for c, was in claims.items():  # put back what this call took off
                _point(conn, c, old=None, new=was)
            return None
        claims.setdefault(loser, None)
    evidence = {
        **act.evidence,
        "poles": sorted(row.pole_claims),
        "facts": recorded_statements(conn, row),
        "signature": act.signature(row.pole_claims),
    }
    if act.supersede is not None:
        evidence["supersede"] = list(act.supersede)
    if row.act_id is not None:
        evidence["replaces"] = row.act_id
    if act.link_id is not None:
        evidence["link_id"] = act.link_id  # the id outlives the link row (DESIGN-KG 1.9)
    before: dict[str, Any] = {"tension": dict(row.values)}
    if claims:
        before["claims"] = claims
    if act.new_link:
        before["link_absent"] = act.link_id
    act_id = int(
        conn.execute(
            _INSERT_ACT_SQL,
            {
                "t": str(row.tension_id),
                "act": act.act,
                "cls": act.machine_class,
                "verdict": act.verdict,
                "cfg": act.config_sha,
                "root": act.engine_root,
                "ev": _json(evidence),
                "bi": _json(before),
                "link": act.link_id,
                "cell": act.cell,
                "actor": act.actor,
            },
        ).scalar_one()
    )
    conn.execute(
        _SET_SQL,
        {
            "t": str(row.tension_id),
            "dismissed_spurious": act.state == "set_aside",
            "machine_state": act.state,
            "machine_class": act.machine_class,
            "machine_act_id": act_id,
            "needs_reeval": act.needs_reeval,
            # the caller's clock is the transaction's: a retraction and its audit row carry one time
            "retracted_at": None
            if act.retracted_reason is None
            else conn.execute(text("SELECT now()")).scalar_one(),
            "retracted_reason": act.retracted_reason,
        },
    )
    if act.new_link:
        conn.execute(
            text("UPDATE km.property_links SET act_id = :a WHERE link_id = :l"),
            {"a": act_id, "l": act.link_id},
        )
    _audit(
        conn,
        ACTOR,
        ACT_ACTION,
        {
            "tension_id": str(row.tension_id),
            "act_id": act_id,
            "act": act.act,
            "state": act.state,
            "class": act.machine_class,
            "cell": act.cell,
        },
    )
    return act_id


def cell_of_row(conn: Connection, row: TensionRow) -> str:
    """The cell the row's act was taken in (its standing act, else its newest: a revert leaves none standing); for a row no
    act names, its subject's, else 'other' (uncertified)."""
    got = conn.execute(
        text(
            "SELECT cell FROM km.conflict_acts WHERE tension_id = CAST(:t AS uuid)"
            " ORDER BY (act_id IS NOT DISTINCT FROM CAST(:a AS bigint)) DESC, act_id DESC LIMIT 1"
        ),
        {"t": str(row.tension_id), "a": row.act_id},
    ).scalar_one_or_none()
    if got:
        return str(got)
    known = entity_cells(conn, row.entity_ids)
    return known.get(row.entity_ids[0], "other") if row.entity_ids else "other"


def retract(
    conn: Connection,
    row: TensionRow,
    *,
    reason: str,
    trigger: str,
    cell: str | None = None,
    config_sha: str | None = None,
) -> int | None:
    """M-6: the pair no longer stands, so the engine's tombstone is set and whatever the plane had written is cleared
    (a shown pair is un-shown, a machine's dismissal lifted, every pointer of the row taken off). A row already retracted for
    this reason is left (idempotent); a person's row too."""
    if row.person or (
        row.values["retracted_at"] is not None and row.values["retracted_reason"] == reason
    ):
        return None
    return write_act(
        conn,
        row,
        Act(
            "M-6",
            None,
            cell or cell_of_row(conn, row),
            config_sha=config_sha,
            evidence={"trigger": trigger},
            retracted_reason=reason,
        ),
    )


def _refresh_pages(conn: Connection, entity_ids: Iterable[uuid.UUID]) -> None:
    from km.synth.regen_pages import enqueue_regen_pages

    enqueue_regen_pages(conn, list(entity_ids))


# --- the revert -------------------------------------------------------------------------------------------------------

REVERTED = "reverted"
#: a person has acted since: only what is the machine's alone (its pointer, its link) was put back
REVERTED_PARTLY = "reverted_partly"
ALREADY = "already_reverted"
UNKNOWN = "unknown_act"
NOT_LATEST = "a_later_act_stands"
NOT_AN_ACT = "is_a_revert"
SKIP_PERSON = "left_to_the_person"


def _restore_links(conn: Connection, link_id: int | None, by: int) -> None:
    """PL-3: a link whose every act is reverted is reverted; a person's link never is."""
    if link_id is None:
        return
    conn.execute(
        text(
            "UPDATE km.property_links l SET reverted_by = :by WHERE l.link_id = :l AND l.actor = 'machine'"
            " AND l.reverted_by IS NULL AND NOT EXISTS (SELECT 1 FROM km.conflict_acts a"
            " WHERE a.link_id = l.link_id AND a.reverted_by IS NULL)"
        ),
        {"by": by, "l": link_id},
    )


def revert_act(
    conn: Connection, act_id: int, *, actor: str, reason: str, queue: bool = True
) -> str:
    """Undo ONE act; returns an outcome word. ``actor``: a person's name makes the pair THEIRS (the machine never acts
    on it again); a ``system:`` actor leaves it open to the next run, and never touches a person's row.

    The tension's columns go back to the before-image exactly, while this act is the one that stands. A later act that
    stands is reverted first. Where a PERSON took the row over, their columns are left: a person's revert then puts back
    the pointer and the link alone.

    A PERSON'S WORD IS ON THE TWO STATEMENTS, not on one act: while a pointer of the row still stands after his revert
    (the value it replaced was stated twice), the acts under it are undone by him too.

    ``queue``: the subjects are compared again, so that a pair a machine's revert left open is judged (never left waiting
    for a person), and a person's word reaches whatever row the same two statements have since risen as."""
    if not actor.strip() or not reason.strip():
        raise ValueError("a revert names who and why")
    by_machine = is_machine_actor(actor)
    head = conn.execute(
        text(
            "SELECT a.tension_id, t.entity_ids, t.pole_claims FROM km.conflict_acts a"
            " JOIN km.tensions t USING (tension_id) WHERE a.act_id = :a"
        ),
        {"a": act_id},
    ).first()
    if head is None:
        return UNKNOWN
    subjects = {*head.entity_ids, *_subjects_now(conn, head.pole_claims)}
    lock_entities(conn, subjects)
    outcome = _revert_one(conn, act_id, head.tension_id, subjects, actor=actor, reason=reason)
    if outcome in (REVERTED, REVERTED_PARTLY):
        if not by_machine:
            undo_pointers(conn, head.tension_id, actor=actor, reason=reason)
        if queue:
            judge_again(conn, subjects)
    return outcome


def undo_pointers(
    conn: Connection, tension_id: uuid.UUID | str, *, actor: str, reason: str
) -> list[int]:
    """A PERSON's undoing of every machine supersession that stands on the tension, act by act, newest first; the acts
    undone. The caller holds the subjects' locks."""
    undone: list[int] = []
    while standing := standing_pointers(conn, tension_id):
        row = lock_tension(conn, tension_id)
        if row is None:
            break
        # the act that stands on the row goes first, so each before-image is put back on what it was taken from
        act_id = row.act_id if row.act_id is not None else standing[0].act_id
        got = _revert_one(
            conn, act_id, tension_id, subjects_of(conn, row), actor=actor, reason=reason
        )
        if got not in (REVERTED, REVERTED_PARTLY):
            break
        undone.append(act_id)
    return undone


def judge_again(conn: Connection, subjects: Iterable[uuid.UUID]) -> None:
    """Queue the subjects' comparison (``recheck.subjects``: nothing while the acts are off)."""
    from km.graph.conflicts import recheck

    recheck.subjects(conn, subjects)


def _revert_one(
    conn: Connection,
    act_id: int,
    tension_id: uuid.UUID | str,
    subjects: Iterable[uuid.UUID],
    *,
    actor: str,
    reason: str,
) -> str:
    by_machine = is_machine_actor(actor)
    row = lock_tension(conn, tension_id)
    if row is None:  # a tension row is never deleted on the shared store
        return UNKNOWN
    act = (
        conn.execute(
            text(
                "SELECT act, cell, before_image, evidence, link_id, reverted_by FROM km.conflict_acts"
                " WHERE act_id = :a FOR UPDATE"
            ),
            {"a": act_id},
        )
        .mappings()
        .one()
    )
    if act["reverted_by"] is not None:
        return ALREADY
    if act["evidence"].get("reverts") is not None:
        return NOT_AN_ACT
    stands = row.act_id == act_id
    if not stands and row.act_id is not None:
        return NOT_LATEST
    if by_machine and (row.person or not stands):
        return SKIP_PERSON
    before = act["before_image"]
    image: dict[str, Any] = {}
    claims = {}
    mine = {p.loser: p.winner for p in standing_pointers(conn, tension_id) if p.act_id == act_id}
    for claim, was in (before.get("claims") or {}).items():
        now = mine.get(claim)
        if _point(conn, claim, old=now, new=was):
            claims[claim] = now
    if claims:
        image["claims"] = claims
    if stands:
        image["tension"] = dict(row.values)
        conn.execute(_SET_SQL, {"t": str(row.tension_id), **before["tension"]})
    by = int(
        conn.execute(
            _INSERT_ACT_SQL,
            {
                "t": str(row.tension_id),
                "act": "M-6",
                "cls": None,
                "verdict": None,
                "cfg": None,
                "root": None,
                "ev": _json(
                    {
                        "reverts": act_id,
                        "poles": sorted(row.pole_claims),
                        "facts": recorded_statements(conn, row),
                    }
                ),
                "bi": _json(image),
                "link": None,
                "cell": act["cell"],
                "actor": actor,
            },
        ).scalar_one()
    )
    conn.execute(
        text("UPDATE km.conflict_acts SET reverted_by = :by WHERE act_id = :a"),
        {"by": by, "a": act_id},
    )
    _restore_links(conn, act["link_id"], by)
    outcome = REVERTED if stands else REVERTED_PARTLY
    _audit(
        conn,
        actor,
        REVERT_ACTION,
        {
            "tension_id": str(row.tension_id),
            "act_id": act_id,
            "revert_act_id": by,
            "outcome": outcome,
            "reason": reason.strip(),
        },
    )
    if claims or act["act"] in ("M-2", "M-3"):
        _refresh_pages(conn, subjects)
    return outcome


def revert_run(
    conn: Connection, *, run: str | None = None, cell: str | None = None, actor: str, reason: str
) -> dict[str, int]:
    """Undo every act that stands of one detection run, or of one cell, newest first. ``outcome -> count``. The subjects
    are queued once, at the end."""
    if (run is None) == (cell is None):
        raise ValueError("name one of: a run, a cell")
    found = conn.execute(
        text(
            "SELECT a.act_id, t.entity_ids, t.pole_claims FROM km.conflict_acts a JOIN km.tensions t"
            " USING (tension_id) WHERE a.reverted_by IS NULL AND a.actor = 'machine'"
            " AND (CAST(:run AS text) IS NULL OR a.evidence ->> 'run' = :run)"
            " AND (CAST(:cell AS text) IS NULL OR a.cell = :cell) ORDER BY a.act_id DESC"
        ),
        {"run": run, "cell": cell},
    ).all()
    subjects = {e for r in found for e in r.entity_ids}
    subjects |= _subjects_now(conn, {p for r in found for p in r.pole_claims})
    lock_entities(conn, subjects)  # all at once, in the one order (M31)
    out: dict[str, int] = {}
    for r in found:
        got = revert_act(conn, int(r.act_id), actor=actor, reason=reason, queue=False)
        out[got] = out.get(got, 0) + 1
    if out.get(REVERTED) or out.get(REVERTED_PARTLY):
        judge_again(conn, subjects)
    return out


_SHOWN = (
    "SELECT t.tension_id, a.cell, a.verdict, a.config_sha, a.engine_root, a.evidence, a.link_id FROM km.tensions t"
    " JOIN km.conflict_acts a ON a.act_id = t.machine_act_id"
    " WHERE t.machine_state IN ('disclosed', 'preferred') AND {which} ORDER BY t.tension_id"
)


def unshow_cell(conn: Connection, cell: str, *, trigger: str) -> int:
    """A ':show' gate went dark: every pair the plane shows in that cell goes back to HELD, its verdict kept (M-6).
    The caller holds :func:`lock_gates` exclusively and writes the gate in the same transaction."""
    rows = conn.execute(text(_SHOWN.format(which="a.cell = :c")), {"c": cell}).all()
    return _unshow(conn, rows, trigger=trigger, why=K.HELD_NOT_SHOWN)[0]


def unshow_outlived(conn: Connection, gates: Gates, *, trigger: str) -> int:
    """Every shown pair that its cell's lit certificate does not cover (``plane.OUTLIVED``), in ANY cell, goes back to
    HELD and is owed a re-run; its subjects are queued. Same locks as :func:`unshow_cell`."""
    rows = conn.execute(text(_SHOWN.format(which=OUTLIVED)), showing(gates)).all()
    n, touched = _unshow(conn, rows, trigger=trigger, why=K.HELD_OUTLIVED)
    judge_again(conn, touched)
    return n


def _unshow(
    conn: Connection, rows: Iterable[Any], *, trigger: str, why: str
) -> tuple[int, set[uuid.UUID]]:
    # no subject lock: contradict's commit takes its subjects' locks and THEN the gate lock held here, and it takes a
    # row lock only under the gate lock, so the row locks below wait for no one who waits for us
    n, touched = 0, set()
    for r in rows:
        row = lock_tension(conn, r.tension_id)
        if row is None or row.state not in ("disclosed", "preferred"):
            continue
        keep = {
            k: v
            for k, v in r.evidence.items()
            if k not in ("replaces", "poles", "preferred", "signature", "facts")
        }
        got = write_act(
            conn,
            row,
            Act(
                "M-6",
                "held",
                r.cell,
                verdict=r.verdict,
                config_sha=r.config_sha,
                engine_root=r.engine_root,
                evidence={**keep, "trigger": trigger, "held_reason": why},
                link_id=r.link_id,
                needs_reeval=why in K.HELD_FOR_RERUN,
            ),
        )
        if got is not None:
            n += 1
            touched |= subjects_of(conn, row)
    if touched:
        _refresh_pages(conn, touched)
    return n, touched
