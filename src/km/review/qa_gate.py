"""Persisted darken gate + human-QA verdict recorder (session-39 Package 4 §9.3 / §9.2).

Interface authority: ``docs/plans/session-39/qa-gate-interface.md``.
Storage: ``km.adjudication_gates`` (migration 0033), append-only, newest row per scope wins.

**No row = DARK.** A scope that has never been lit has never been certified, and a machine
close is precisely the write that must not happen by default. Lighting a scope is an
explicit audited write and part of each consumer's enablement runbook.

**What DARK stops (plan §14 AD-C).** Machine close/apply writes, and nothing else. QA
remediation (reopening an item, reversing a merge a human rejected) and further
``write()`` calls stay permitted while dark — otherwise darkening the plane would also
disable the mechanism that cleans up after it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from km.claims.adjudication import actors as _actors
from km.graph.contract.vocab import ADMIT_CELLS, CONFLICT_GATE_KINDS, MERGE_CELLS

#: Scopes in use at authoring time. The column is deliberately free text — a new consumer
#: needs no migration — but a caller passing an unlisted scope is almost always a typo,
#: and a typo silently creates a second, permanently-dark scope. Hence the check.
SCOPE_ENTITY_MERGE_PLANE = "entity_merge_plane"
SCOPE_PAGE_DIFF_AUTOCLOSE = "page_diff_autoclose"
SCOPE_FILING_PREDICATE = "filing_predicate"
#: OI-380 (session 109, lane oi380 fold F1): the machine TENSION adjudicator's gate. Registered
#: deliberately — without it every WRITE (``qa.light_gate``, the canary-halt darken) refuses while
#: the READ side (``is_dark``) silently reads the scope dark. Dark until an owner lights it, and a
#: machine dismissal additionally needs the pinned certificate
#: (``km.claims.tension_adjudication.certified``).
SCOPE_TENSION_PLANE = "tension_plane"
KNOWN_SCOPES: frozenset[str] = frozenset(
    {
        SCOPE_ENTITY_MERGE_PLANE,
        SCOPE_PAGE_DIFF_AUTOCLOSE,
        SCOPE_FILING_PREDICATE,
        SCOPE_TENSION_PLANE,
        # K3 lane L5 (DESIGN-KG 1.8.4): conflict:<cell>:act | show | supersede (km.graph.conflicts.gates)
        *(f"conflict:{c}:{k}" for c in ADMIT_CELLS for k in CONFLICT_GATE_KINDS),
        # the link stage's cells, one scope each (DESIGN-KG 1.5.6; km.graph.link.cells:gate_scope)
        *(f"merge:{cell}" for cell in MERGE_CELLS),
    }
)

STATUS_LIT = "lit"
STATUS_DARK = "dark"

#: The audit action every human QA verdict writes (plan §9.2). The 0033 partial index on
#: ``ref->>'item_id'`` is keyed on this literal — keep them in step.
QA_VERDICT_AUDIT_ACTION = "adjudication_qa.verdict"

#: THE declaration of the drawn-ledger action (session-46 W2 §3.2) — declared here, beside
#: the verdict action, because the sampler's without-replacement screen now reads BOTH and
#: ``km.review`` must not import the adjudication plane. The 0034 partial index on
#: ``ref->>'item_id'`` is keyed on this literal — keep them in step. Never re-declare it:
#: two copies of a string drift while every test passes, and the drift shows up only as an
#: item silently re-drawn into a second sitting.
DRAWN_AUDIT_ACTION = "adjudication_qa.drawn"

#: The one ``effect`` value the RECORDER knows at write time, and the only one the machine-
#: plane evaluators screen on: this disagree landed on an item a HUMAN had already
#: re-decided, so nothing was reversed. Spelled ONCE, here beside the verdict action, so
#: ``km.claims.adjudication.qa_sitting`` (whose log carries the fuller effect vocabulary)
#: and the SQL predicates in ``km.claims.adjudication.qa`` cannot drift apart.
#:
#: **Owner ruling, 2026-08-23 (session 48), reversing controller ruling I1 (D-IMPL-202 §9.4
#: item 9):** a disagree on a human-re-decided item is a HUMAN-vs-HUMAN disagreement, not
#: evidence about the machine adjudication plane, so it is excluded from every machine-plane
#: count (rule 1c's fm AND n, the one-strike false merge, the 1a breach, the pooled
#: disagreement window, and the sitting's live counters). The verdict row itself is still
#: recorded and the item is still not re-offered. Handling human-vs-human disagreements is
#: deferred to the admin-UI work (OI-241).
#:
#: **Refined by the owner on 2026-08-23 (same day, D-IMPL-208 item 2):** the exclusion holds
#: only when the prior human UPHELD the merge. See :data:`EFFECT_CONFIRMED_ALREADY_UNMERGED`.
EFFECT_REFUSED_HUMAN = "refused:human_decided"

#: The OTHER direction, and it is the opposite of a refusal: the prior human had already
#: UN-MERGED the pair, i.e. they reached the QA sitter's conclusion first. The machine's
#: merge was wrong and a human confirmed it, so this row IS a confirmed machine false merge —
#: it counts in rule 1c's ``fm`` and ``n``, in the detector's window, and in the one-strike /
#: 1a-breach findings. Nothing is reversed (it is already undone) and the item is not
#: reopened, which is why it needs a marker of its own rather than either of the others: the
#: audit row, the export and every evaluator must be able to tell "no reversal because a
#: human disagrees with the sitter" from "no reversal because a human already did it".
EFFECT_CONFIRMED_ALREADY_UNMERGED = "confirmed:already_unmerged"


@dataclass(frozen=True)
class Gate:
    gate_id: int
    scope: str
    status: str
    reason: str
    evidence: dict[str, Any]
    written_by: str
    written_at: Any

    @property
    def dark(self) -> bool:
        return self.status != STATUS_LIT


def _row_to_gate(row: Any) -> Gate:
    return Gate(
        gate_id=row["gate_id"],
        scope=row["scope"],
        status=row["status"],
        reason=row["reason"],
        evidence=row["evidence"] or {},
        written_by=row["written_by"],
        written_at=row["written_at"],
    )


_SELECT = (
    "SELECT gate_id, scope, status, reason, evidence, written_by, written_at"
    " FROM km.adjudication_gates"
)


def effective(conn, scope: str) -> Gate | None:
    """The newest gate row for ``scope``, or ``None`` when the scope has never been written."""
    row = (
        conn.execute(
            text(f"{_SELECT} WHERE scope = :s ORDER BY gate_id DESC LIMIT 1"), {"s": scope}
        )
        .mappings()
        .one_or_none()
    )
    return _row_to_gate(row) if row else None


def is_dark(conn, scope: str | None = None, *, gate: str | None = None) -> bool:
    """True when machine closes are NOT permitted for this scope.

    ``gate=`` is an accepted alias for ``scope`` so Package 2c's pinned call shape
    (``is_dark(conn, gate='page_diff_autoclose')``) works verbatim.
    """
    name = scope or gate
    if not name:
        raise ValueError("is_dark needs a scope (positional) or gate= (keyword)")
    row = effective(conn, name)
    return True if row is None else row.dark


def all_effective(conn) -> list[Gate]:
    """The effective gate for every scope that has a row — the ``km status`` block's input."""
    rows = (
        conn.execute(
            text(
                f"{_SELECT} WHERE (scope, gate_id) IN (SELECT scope, max(gate_id) FROM"
                " km.adjudication_gates GROUP BY scope) ORDER BY scope"
            )
        )
        .mappings()
        .all()
    )
    return [_row_to_gate(r) for r in rows]


def history(conn, scope: str, *, limit: int = 50) -> list[Gate]:
    """Transitions for ``scope``, newest first."""
    rows = (
        conn.execute(
            text(f"{_SELECT} WHERE scope = :s ORDER BY gate_id DESC LIMIT :n"),
            {"s": scope, "n": limit},
        )
        .mappings()
        .all()
    )
    return [_row_to_gate(r) for r in rows]


def write(
    conn,
    scope: str,
    status: str,
    *,
    reason: str,
    actor: str,
    evidence: dict[str, Any] | None = None,
) -> int:
    """Append one gate transition. Returns the new ``gate_id``. Caller owns the transaction.

    A reason is mandatory: a gate row without one is unreviewable six weeks later, which is
    exactly when it gets read.
    """
    if status not in (STATUS_LIT, STATUS_DARK):
        raise ValueError(f"status must be {STATUS_LIT!r} or {STATUS_DARK!r} (got {status!r})")
    if not (reason or "").strip():
        raise ValueError("a gate transition needs a reason — it is the only durable why")
    if scope not in KNOWN_SCOPES:
        raise ValueError(
            f"unknown gate scope {scope!r}; known: {sorted(KNOWN_SCOPES)}. A typo here creates "
            "a second, permanently-dark scope that nothing ever lights — add the scope to "
            "KNOWN_SCOPES deliberately."
        )
    return conn.execute(
        text(
            "INSERT INTO km.adjudication_gates (scope, status, reason, evidence, written_by)"
            " VALUES (:s, :st, :r, CAST(:e AS jsonb), :by) RETURNING gate_id"
        ),
        {
            "s": scope,
            "st": status,
            "r": reason.strip(),
            "e": json.dumps(evidence or {}, ensure_ascii=False),
            "by": actor,
        },
    ).scalar_one()


# ---------------------------------------------------------------------------
# human QA verdicts (plan §9.2; tri-state per session-46 W2 §3.4 / D-IMPL-200 ruling 11)
# ---------------------------------------------------------------------------
#: The verdict vocabulary. `unsure` is FIRST-CLASS and is NOT a weak agree: rule 1c
#: EXCLUDES it from its denominator (a pool of 150 means 150 decided items), and the
#: detector window excludes it too. Folding it into `agree` would inflate exactly the
#: denominator the rule is stated over.
VERDICT_AGREE = "agree"
VERDICT_DISAGREE = "disagree"
VERDICT_UNSURE = "unsure"
VERDICTS: frozenset[str] = frozenset({VERDICT_AGREE, VERDICT_DISAGREE, VERDICT_UNSURE})


@dataclass
class QaVerdict:
    """One human verdict on one machine-closed item.

    ``verdict`` is tri-state (session-46 W2 §3.4). ``agree`` is kept as a CONSTRUCTOR
    KEYWORD and a read-only property so Package 2c's and session-39's call shape
    (``QaVerdict(item_id=..., agree=True)``) works verbatim — one field, one truth, no
    pair of booleans to drift apart.

    ``extra`` is merged into the audit ref UNDER the fixed keys. The 1c pool (§3.5) is
    computed entirely from ``signal_class`` / ``combined_claims`` / ``config_sha`` carried
    here, so a verdict recorded without them is invisible to the rule — the sitting always
    stamps them.
    """

    item_id: str
    verdict: str = VERDICT_AGREE
    arm: str = ""
    note: str = ""
    campaign_id: str = ""
    #: ``ref.producer``. Left blank, it is read off the item — Package 3's trip-wire counts
    #: key on ``producer='unfiled_sampler'`` straight from this stream (plan §14 AM-1(b)).
    producer: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def __init__(
        self,
        item_id: str,
        verdict: str | None = None,
        arm: str = "",
        note: str = "",
        campaign_id: str = "",
        producer: str = "",
        extra: dict[str, Any] | None = None,
        *,
        agree: bool | None = None,
    ) -> None:
        if verdict is None:
            verdict = (
                VERDICT_AGREE if agree is None else (VERDICT_AGREE if agree else VERDICT_DISAGREE)
            )
        elif agree is not None:
            raise ValueError("pass verdict= or agree=, never both — they can disagree")
        if verdict not in VERDICTS:
            raise ValueError(
                f"verdict must be one of {sorted(VERDICTS)} (got {verdict!r}); a typo here "
                "becomes a fourth class that rule 1c silently never counts"
            )
        self.item_id = item_id
        self.verdict = verdict
        self.arm = arm
        self.note = note
        self.campaign_id = campaign_id
        self.producer = producer
        self.extra = dict(extra or {})

    @property
    def agree(self) -> bool:
        """Compatibility: True only for an explicit agreement (an unsure is NOT one)."""
        return self.verdict == VERDICT_AGREE


@dataclass
class RecordResult:
    recorded: int = 0
    agreed: int = 0
    disagreed: int = 0
    #: Recorded, decided nothing. Excluded from rule 1c's n and from the detector window.
    unsure: int = 0
    reopened: int = 0
    remediated: int = 0
    #: disagreements per ``ref.producer`` — Package 3 reads its trip-wire straight off this.
    disagreements_by_producer: dict[str, int] = field(default_factory=dict)
    #: items skipped because a human had already decided them (never silently reopened).
    #: Both directions of the owner's 2026-08-23 ruling are here — the field means "a human
    #: owns this item", which is true either way.
    skipped_human_decided: list[str] = field(default_factory=list)
    #: The SUBSET of those whose merge the prior human had ALREADY UNDONE — confirmed machine
    #: false merges, not human-vs-human disagreements. Callers read this FIRST when they need
    #: the effect marker; it is a subset, never an alternative, to the list above.
    confirmed_already_unmerged: list[str] = field(default_factory=list)


def record_verdicts(
    conn,
    verdicts: list[QaVerdict],
    *,
    scope: str,
    actor: str,
    remediate_fn=None,
    merge_state_fn=None,
) -> RecordResult:
    """Record human QA verdicts; reopen (and optionally remediate) the disagreements.

    Runs entirely on the CALLER'S connection, so the caller decides the transaction
    boundary — §9.2 requires the reopen and the merge reversal for one disagreement to be
    ONE transaction, which a caller-owned ``engine.begin()`` per verdict gives.

    ``remediate_fn(conn, item, verdict)`` is the seam for effect reversal that this module
    must not own: reversing an entity merge needs ``unmerge_entities`` with the OI-204
    polarity fold threaded, which is the adjudication plane's business (Lane B supplies it).
    2c's page_diff verdicts pass no ``remediate_fn`` — a reopen is the whole remedy there.

    ``merge_state_fn(conn, item) -> "merged" | "unmerged" | "unknown"`` is the SECOND seam,
    for the same reason: deciding whether a machine merge still stands means reading the
    adjudication plane's decision refs and the entity registry, which this module must not
    own (``km.claims.adjudication.revert.merge_state`` is the implementation). It is consulted
    for exactly one case — a DISAGREE on an item a human had already decided — and it decides
    which effect marker the verdict row carries (owner ruling 2026-08-23; see
    :data:`EFFECT_CONFIRMED_ALREADY_UNMERGED`). A caller that passes none, or a reader that
    answers ``"unknown"``, gets the conservative direction: the human-vs-human marker, which
    counts toward nothing.

    Permitted while the gate is DARK (plan §14 AD-C): darkening the plane must not also
    disable the machinery that cleans up after it.
    """
    from km.api.deps import audit

    res = RecordResult()
    for v in verdicts:
        row = (
            conn.execute(
                text(
                    "SELECT item_id, kind::text AS kind, ref, status, decided_by"
                    " FROM km.review_items WHERE item_id = :i FOR UPDATE"
                ),
                {"i": v.item_id},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise ValueError(f"QA verdict names an unknown review item {v.item_id!r}")

        producer = v.producer or (row["ref"] or {}).get("producer") or ""
        # Decided BEFORE the audit row is written, because the row must carry the answer:
        # the machine-plane evaluators exclude a human-vs-human disagreement by PREDICATE on
        # this key (owner ruling, session 48), and a reader re-deriving it later from the
        # item's live `decided_by` would be reading a field that keeps moving.
        human_decided = v.verdict == VERDICT_DISAGREE and _actors.is_human_actor(row["decided_by"])
        # ⚠ Which of the two human-decided markers this is depends on WHAT that human did,
        # and the reader is consulted ONLY here — an item no human has touched, and every
        # agree/unsure, must not pay for the lookup (owner ruling 2026-08-23).
        already_unmerged = (
            human_decided
            and merge_state_fn is not None
            and merge_state_fn(conn, dict(row)) == "unmerged"
        )
        effect = ""
        if human_decided:
            effect = EFFECT_CONFIRMED_ALREADY_UNMERGED if already_unmerged else EFFECT_REFUSED_HUMAN
        audit(
            conn,
            actor=actor,
            action=QA_VERDICT_AUDIT_ACTION,
            ref={
                # `extra` first, so the fixed keys below always win. A caller cannot
                # accidentally shadow `verdict` or `item_id` and re-classify its own row.
                **dict(v.extra or {}),
                "item_id": str(row["item_id"]),
                "kind": row["kind"],
                "scope": scope,
                "arm": v.arm,
                "campaign_id": v.campaign_id,
                "producer": producer,
                "verdict": v.verdict,
                "note": v.note,
                "closed_by": row["decided_by"],
                # "" = this recorder claimed no special effect. The reversal effects a
                # CALLER performs (`unmerged` / `reopened`) are the sitting log's
                # vocabulary; the only effects this module can attest to are its own two
                # human-decided outcomes.
                "effect": effect,
            },
        )
        res.recorded += 1
        if v.verdict == VERDICT_AGREE:
            res.agreed += 1
            continue
        if v.verdict == VERDICT_UNSURE:
            # Recorded, decides nothing: no reopen, no remediation, no producer tally.
            res.unsure += 1
            continue

        res.disagreed += 1
        res.disagreements_by_producer[producer] = res.disagreements_by_producer.get(producer, 0) + 1

        # Never reopen on top of a human. If a person decided this item after the machine
        # did, THEIR decision is the current truth and reopening would silently discard it.
        if human_decided:
            res.skipped_human_decided.append(str(row["item_id"]))
            if already_unmerged:
                # Nothing to remediate — the pair is already apart — and still no reopen: the
                # human's decision is the current truth. The DIFFERENCE is what the row now
                # says about the MACHINE, which the marker above carries.
                res.confirmed_already_unmerged.append(str(row["item_id"]))
            continue

        if remediate_fn is not None:
            remediate_fn(conn, dict(row), v)
            res.remediated += 1
        conn.execute(
            text(
                "UPDATE km.review_items SET status = 'open', decided_by = NULL,"
                " decided_at = NULL, decision = NULL WHERE item_id = :i"
            ),
            {"i": row["item_id"]},
        )
        res.reopened += 1
    return res
