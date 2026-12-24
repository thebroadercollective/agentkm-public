"""QA evaluation + the pre-registered darken rule (Package 4 §9.4, Lane B).

**The sampler and the gate are NOT re-implemented here.** They live under Package 2's
pinned names in ``km.review.qa_sampler`` / ``km.review.qa_gate`` (interface doc §6); this
module re-exports them so the plan's ``adjudication.qa`` / ``adjudication.gate`` names
resolve, and a second implementation would mean a second definition of "already sampled",
quietly breaking the without-replacement guarantee.

What IS owned here is the EVALUATION, because the darken rule is Package 4's to state and
2c/P3 only supply verdicts into the same stream.

**Why the rule is pooled and pre-registered.** Per-week any-disagreement rules are banned:
at n=100/week and a 2% true error rate they fire on noise constantly and detect nothing.
The pooled rule has stated operating characteristics — binomial n=400: at the 2% target,
mean 8, P(≥14) ≈ 2-3% per evaluation (the false-alarm rate); at 4.5%, mean 18, P(≥14) ≈
85% (detection). Those numbers are the reason the thresholds are what they are, and they
assume the arms actually filled, which is why the sampler reports shortfalls.

The one-strike rule is separate and immediate: a single human-confirmed FALSE MERGE on a
claim-bearing merge trips the rule, no window, no arithmetic. That is the error class
invariant 4 tunes to ≈ 0, and averaging it against 399 correct closes would be a category
mistake.

⚠ **Since session-46 W2 (ruling 5) the evaluation is a DETECTOR: it NOTIFIES.** It writes an
``adjudication.alert`` row and ``km status`` renders a WARN; it never writes a gate row. In
a customer deployment no developer is present to interpret a self-acting kill switch, so the
administrator darkens the plane with ``km adjudicate gate --dark --reason``.
"""

from __future__ import annotations

import datetime as _dt
import enum
import json
import math
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from sqlalchemy import text

from km.claims.adjudication import actors as _actors  # noqa: F401  (re-export convenience)
from km.claims.adjudication.writeback import DECISION_AUDIT_ACTION, GATE_SCOPE
from km.common.jsonl import jsonl_lines
from km.review import qa_gate as gate
from km.review import qa_sampler as sampler
from km.review.qa_gate import (
    DRAWN_AUDIT_ACTION,
    EFFECT_REFUSED_HUMAN,
    QaVerdict,
    RecordResult,
    record_verdicts,
)
from km.review.qa_sampler import Arm, Sample, draw

# ``DRAWN_AUDIT_ACTION`` is RE-EXPORTED here (see ``__all__``), NOT re-declared (SF-5): the
# string lives in ``km.review.qa_gate`` beside ``QA_VERDICT_AUDIT_ACTION``, because that is
# where the sampler reading both of them lives. A second copy in this module would be a
# second place for the drawn ledger's action to drift from the 0034 partial index.
__all__ = [
    "ALERT_ACK_AUDIT_ACTION",
    "ALERT_AUDIT_ACTION",
    "AlertAckRefused",
    "acknowledge_alert",
    "acknowledged_alert_watermark",
    "CARRY_FORWARD_RULING",
    "CarryForwardRefused",
    "CarriedRule1cGuard",
    "carried_rule_1c_guard",
    "RULE_1C_CARRY_SOURCES",
    "carry_forward_rule_1c",
    "rule_1c_record",
    "RULE_1C_AUDIT_ACTION",
    "RULE_1C_SCRIPT_AUDIT_ACTION",
    "RULE_1C_SEED",
    "RULE_1C_SEED_FREE",
    "WILSON_Z",
    "Arm",
    "DEFAULT_POOL_TARGET",
    "DEFAULT_REJECT_RATIO",
    "DRAWN_AUDIT_ACTION",
    "DarkenDecision",
    "QA_MANIFEST_DIR_DEFAULT",
    "QaStatus",
    "QaVerdict",
    "RecordResult",
    "Rule1cResult",
    "Sample",
    "campaign_arms",
    "campaign_population_sql",
    "draw",
    "draw_for_campaign",
    "evaluate_rule_1c",
    "evaluate_window",
    "gate",
    "in_certified_scope",
    "in_live_scope",
    "light_gate",
    "mark_drawn",
    "qa_manifest_dir",
    "read_qa_status",
    "read_sitting_manifest",
    "record_verdicts",
    "relight_epoch",
    "rule_1c_passed",
    "rule_1c_script_state",
    "rule_1c_state",
    "sampler",
    "scope_label",
    "unacknowledged_breaches",
    "UnclassifiedMergesInTopUp",
    "unclassified_merge_count",
    "undrawn_merge_count",
    "wilson_upper",
    "write_sitting_manifest",
]

#: Defaults mirror ``km.toml [adjudication]``; the CLI passes the loaded values.
DEFAULT_WINDOW_N = 400
DEFAULT_DARKEN_DISAGREEMENTS = 14
#: Ruling 11 / D-IMPL-195: the pooled nonsignal-merge sample rule 1c is stated over.
DEFAULT_POOL_TARGET = 150
#: Ruling 11: the Wilson upper bound a PASS must sit at or below.
DEFAULT_WILSON_MAX = 0.05

#: Package 4's own population: its machine closes, carrying ``decision`` so the arms can
#: key on the close REASON and on the merge's loser claim count without a join.
P4_POPULATION_SQL = """
SELECT ri.item_id, ri.kind::text AS kind, ri.ref, ri.decided_by, ri.decided_at, ri.decision
  FROM km.review_items ri
 WHERE ri.decided_by LIKE 'system:llm-adjudication%'
"""

#: The alert stream the corrected §9.4 detector writes (design §3.5, ruling 5). The detector
#: NOTIFIES; it never darkens.
ALERT_AUDIT_ACTION = "adjudication.alert"

#: The administrator's DISPOSAL of a detector alert (owner ruling R-D1, session 81; OI-238's
#: R-11 residual). Before it, a tripped alert had no close short of a new gate epoch: the
#: `km status` WARN stood for as long as nobody darkened and re-lit the plane, so a "no
#: darken" ruling had nothing to record itself against and the next real alert would have
#: arrived into a line that was already red.
#:
#: ⚠ It disposes of a `detector` alert ONLY. A rule-1a BREACH keeps its own acknowledgement,
#: which is bound to the relight act (`light_gate`, ruling 7) precisely so that nobody can
#: clear the one finding that says the plane must stop without re-lighting it.
ALERT_ACK_AUDIT_ACTION = "adjudication.alert_acknowledged"


def mark_drawn(
    conn,
    items,
    *,
    scope: str = GATE_SCOPE,
    arm: str = "",
    campaign_id: str = "",
    manifest: str = "",
    seed: str = "",
) -> int:
    """Write the drawn-ledger row for each of ``items``. Returns how many rows were WRITTEN.

    **Idempotent.** An item that already has a drawn row is skipped, so the return value is
    the number of NEW rows, not ``len(items)``. A draw is retryable — it can die between
    marking its items and writing its manifest, and it can hand the same id to two arms —
    and the ledger is not only screened with ``NOT EXISTS`` but READ: the sitting expects
    exactly ONE drawn row per item, and a duplicate would both break that read and inflate
    any count over the stream, which is the rule-1c pool. The guard is a ``NOT EXISTS`` on
    the same ``(ref->>'item_id') WHERE action = 'adjudication_qa.drawn'`` partial index
    (0034) the sampler screens through, with the action as a LITERAL for the same reason.
    Re-marking never overwrites: the FIRST draw's provenance stands.

    Belt and braces: a status counter over this stream should still say
    ``COUNT(DISTINCT ref->>'item_id')``. The guard holds within a transaction, but two
    concurrent draws that read before either commits can each insert (Postgres gives no
    cross-transaction uniqueness without a constraint), and no counter should depend on
    there having been only one QA draw in flight.

    Runs on the CALLER's connection, so these rows commit with whatever else that
    transaction commits. It can NOT promise anything about a manifest FILE on disk — that
    ordering is the draw's job, and :func:`draw_for_campaign` documents what it actually
    does: rows first, file last, both inside the caller's transaction (the file has to be
    readable before the commit), with the CLI unlinking the manifest if that transaction
    rolls back. A file whose rows are missing is the failure to avoid, and the sitting
    refuses one as its second pre-flight check.

    ``items`` accepts :class:`~km.review.qa_sampler.SampleItem` objects or bare ids, because
    the caller has the former and every other reader of this stream has the latter.
    """
    written = 0
    for it in items:
        item_id = getattr(it, "item_id", it)
        res = conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref)"
                " SELECT 'system:qa-draw', :action, CAST(:ref AS jsonb)"
                " WHERE NOT EXISTS (SELECT 1 FROM km.audit_log ad WHERE ad.action ="
                f" '{DRAWN_AUDIT_ACTION}' AND ad.ref->>'item_id' = :iid)"
            ),
            {
                "action": DRAWN_AUDIT_ACTION,
                "iid": str(item_id),
                "ref": json.dumps(
                    {
                        "item_id": str(item_id),
                        "scope": scope,
                        "arm": getattr(it, "arm", "") or arm,
                        "campaign_id": campaign_id,
                        "manifest": manifest,
                        "seed": seed,
                    }
                ),
            },
        )
        written += res.rowcount or 0
    return written


def weekly_arms(weekly_n: int = 100) -> list[Arm]:
    """The §9.2 arms: reject-closes 55%, keep-split residue 20%, merges 25% of ``weekly_n``.

    The merges arm OVERSAMPLES claim-carrying merges (MF-6). A bare flag could not say
    WHICH rows to take first, and taking them first is the whole point: a uniform draw
    sees 2-3 a week of the one error class that costs anything, which is not a QA arm, it
    is a rounding error.
    """
    return [
        Arm(
            name="reject_closes",
            n=round(weekly_n * 0.55),
            predicate_sql="decision->>'reason' = 'machine_reject'",
        ),
        Arm(
            name="residue",
            n=round(weekly_n * 0.20),
            predicate_sql="decision->>'reason' = 'residue_keep_split'",
        ),
        Arm(
            name="merges",
            n=round(weekly_n * 0.25),
            predicate_sql="decision->>'reason' = 'machine_merge'",
            oversample_sql="COALESCE((decision->>'loser_claims')::int, 0) >= 1",
        ),
    ]


@dataclass
class DarkenDecision:
    """The outcome of one evaluation. Every input to the rule is carried.

    ⚠ Named for the rule it implements; it no longer DARKENS anything (ruling 5).
    ``tripped`` replaced ``darken`` and ``alert_id`` replaced ``gate_id``; both old names
    are kept as a COMPATIBILITY surface (MF-2) so a reader of the old vocabulary is not
    silently wrong, and ``gate_id`` is permanently ``None`` because this function no longer
    writes gates.
    """

    window_n: int = 0
    disagreements: int = 0
    threshold: int = DEFAULT_DARKEN_DISAGREEMENTS
    epoch: int = 0
    false_merge_item_ids: list[str] = field(default_factory=list)
    breach_item_ids: list[str] = field(default_factory=list)
    tripped: bool = False
    breach: bool = False
    reason: str = ""
    alert_id: int | None = None
    #: MF-2 compatibility. NEVER assigned: this function does not write gate rows any more
    #: (ruling 5). A caller finding ``None`` here is reading a correct fact, not a skipped
    #: write — ``alert_id`` is where the notification's id lives.
    gate_id: int | None = None

    @property
    def darken(self) -> bool:
        """MF-2 compatibility for the pre-W2 vocabulary. The detector NOTIFIES; it does not
        darken (ruling 5), so this is ``tripped`` under its old name and nothing acts on
        it."""
        return self.tripped

    def evidence(self) -> dict:
        return {
            "window_n": self.window_n,
            "disagreements": self.disagreements,
            "threshold": self.threshold,
            "epoch": self.epoch,
            "tripped": self.tripped,
            "breach": self.breach,
            "false_merges": self.false_merge_item_ids[:20],
            "breaches": self.breach_item_ids[:20],
            "alert_id": self.alert_id,
            "rule": "pooled window (§9.4 rule 2) + one-strike claim-carrying false merge "
            "(rule 1), evaluated since the relight epoch over DECIDED verdicts; "
            "claim-bearing = combined_claims > 0 (D-IMPL-195). DETECTOR: it notifies "
            "(adjudication.alert), it never darkens (ruling 5)",
        }

    def status_lines(self) -> list[str]:
        """What the operator reads. The administrator, not this tool, darkens the plane."""
        head = (
            f"Detector: window {self.window_n} decided verdicts since epoch {self.epoch}, "
            f"{self.disagreements} disagreements (threshold {self.threshold}), "
            f"{len(self.false_merge_item_ids)} confirmed claim-bearing false merges."
        )
        if self.breach:
            return [
                head,
                f"  1a BREACH: {len(self.breach_item_ids)} SIGNAL-class claim-bearing false "
                "merge(s) — relight requires --acknowledge-breach.",
                '  administrator decision required; km adjudicate gate --dark --reason "…"',
            ]
        if self.tripped:
            return [
                head,
                "  detector tripped — administrator decision required; "
                'km adjudicate gate --dark --reason "…"',
            ]
        return [head, "  no alert raised."]


# ---------------------------------------------------------------------------
# Package 3's erosion arm (AM-1(a); contract §7 P3 OQ-3 — the TIMER is Lane B's)
# ---------------------------------------------------------------------------
#: The weekly erosion sample size. n=12/week ⇒ n≈150/quarter, which is what P3's
#: pre-registered trip-wire (≥2 / ≥4 confirmed true merges per rolling quarter) is powered
#: against. Changing it changes the trip-wire's stated operating characteristics.
EROSION_WEEKLY_N = 12


def erosion_draw_fn(conn, n: int, seed: str) -> list:
    """Draw ``n`` unfiled-ledger rows, FILE them as review items, and claim them — one txn.

    This is the ``Arm(draw_fn=...)`` shape AM-1(a) exists for: Package 3's candidates are
    not review items yet, so the arm has to create them. All four steps run on the caller's
    connection so they share ONE transaction — a crash between the INSERT and
    ``mark_sampled`` would either file an item the ledger still shows as never drawn, or
    burn a ledger row that was never filed.

    D10 bounds erosion at ≤1% of entities/quarter, and the dropped band is invisible to
    twin_sweep by construction, so without this sample the bound is unfalsifiable (P3 MF-4).
    """
    import json as _json

    from km.claims.filing import draw_unfiled_sample, mark_sampled, sample_review_item

    rows = draw_unfiled_sample(conn, n=n, since=None, seed=seed)
    item_ids: list = []
    for row in rows:
        item = sample_review_item(row)
        item_id = conn.execute(
            text(
                "INSERT INTO km.review_items (kind, ref, impact, status)"
                " VALUES (CAST(:k AS km.review_kind), CAST(:r AS jsonb), :im, 'open')"
                " RETURNING item_id"
            ),
            {"k": item["kind"], "r": _json.dumps(item["ref"]), "im": item["impact"]},
        ).scalar_one()
        item_ids.append(item_id)
    mark_sampled(conn, [r.unfiled_id for r in rows], batch=seed)
    return item_ids


def erosion_arm(n: int = EROSION_WEEKLY_N) -> Arm:
    """P3's arm: its own population, its own producer tag, the same verdict stream."""
    return Arm(name="erosion_unfiled", n=n, draw_fn=erosion_draw_fn)


#: ``km status`` line statuses. Kept as bare strings so this module does not import the CLI.
STATUS_OK = "OK"
STATUS_WARN = "WARN"


def status_lines(
    gates,
    *,
    enabled: bool,
    config_sha: str = "",
    certified: bool | None = None,
    config_error: str = "",
    qa: QaStatus | None = None,
) -> list[tuple[str, str, str]]:
    """``(status, label, detail)`` rows for ``km status``'s ``Adjudication:`` block.

    Pure, so the rendering is testable without a database. A DARK scope renders WARN, per
    the OI-29 silent-degradation ethos: a plane that has quietly stopped closing must be
    visible in the one command that answers "what is true right now", not only to whoever
    reads the gate table.

    ``config_sha``/``certified`` are the RS-5 §1 configuration verdict and are OPTIONAL:
    omit them and the block renders exactly as it did before. All three are keyword-only
    and defaulted so W2 can extend this signature again without touching the call site.

    ``config_error`` is the reason the configuration would not LOAD at all. It renders
    instead of the sha, because there is no sha to render — and because packing the
    message into ``config_sha`` (which is truncated to 16 characters here) rendered
    "sha unloadable: [adj…", i.e. the one line that says what is broken saying nothing.

    ``qa`` is W2's ONE addition (RS-5 §3.8) and carries no config field: W1 owns the config
    verdict, and two lines answering "is the running config the certified one?" is two
    places for the answer to differ. Omit it and the block renders exactly as W1 left it.
    """
    rows: list[tuple[str, str, str]] = [
        (
            STATUS_OK if enabled else STATUS_WARN,
            "[adjudication].enabled",
            "standing stage armed" if enabled else "false — the standing stage is dark",
        )
    ]
    if config_error:
        # A configuration that will not load is the finding itself; the fix is in the
        # message, so the message is what the line carries.
        rows.append((STATUS_WARN, "config", f"UNLOADABLE — {config_error}"[:200]))
    elif certified is not None:
        # Ruling 4: a config-sha mismatch IS the "a relevant change was made" signal, and
        # the owed action is a QA sitting — not a silent difference nobody reads.
        rows.append(
            (
                STATUS_OK if certified else STATUS_WARN,
                "config",
                (
                    f"certified ({config_sha[:16]}…)"
                    if certified
                    else f"DIFFERS from certified (sha {config_sha[:16]}…) — a QA sitting "
                    "is owed before applies resume"
                ),
            )
        )
    # ⚠ BEFORE the empty-``gates`` early return below. A fresh post-reset database has no
    # gate rows, and that is precisely the state the operator runs ``km status`` in before
    # lighting the plane — exactly when "Rule 1c: SHORT n=44/150" and "QA sitting: no
    # sitting owed" are the lines they need. Appended after it, W2's rows would be
    # invisible on the databases they matter most on.
    if qa is not None:
        rows.extend(qa.status_rows())
    if not gates:
        rows.append(
            (
                STATUS_WARN,
                "gates",
                "no km.adjudication_gates rows — every scope reads DARK (nothing certified yet)",
            )
        )
        return rows
    for g in gates:
        rows.append(
            (
                STATUS_WARN if g.dark else STATUS_OK,
                f"gate {g.scope}",
                f"{g.status.upper()} — {g.reason}"[:160],
            )
        )
    return rows


_NEWEST_LIT_SQL = (
    "SELECT evidence FROM km.adjudication_gates WHERE scope = :s AND status = 'lit'"
    " ORDER BY gate_id DESC LIMIT 1"
)


def relight_epoch(conn, scope: str = GATE_SCOPE) -> int:
    """``evidence.epoch_audit_id`` from the newest **LIT** gate row for ``scope``; 0 if none.

    Gates live in ``km.adjudication_gates`` and verdicts in ``km.audit_log``, so "since the
    last relight" cannot be a timestamp comparison — it is an ``audit_log.id`` boundary the
    lighting act captures (§3.5(1), Task 8's ``light_gate``).

    ⚠ Deliberately the newest LIT row, **not** the newest EFFECTIVE row. If the
    administrator has darkened the plane in response to the very alert this detector raised,
    the effective row is DARK — and reading 0 there would silently widen the window back to
    the beginning of time on the next evaluation, re-counting verdicts from before the
    relight and re-raising an alert about a different epoch. The epoch belongs to the
    LIGHTING, and it survives a darkening.

    No lit row at all = 0 = everything, which is the correct pre-relight posture.
    """
    ev = conn.execute(text(_NEWEST_LIT_SQL), {"s": scope}).scalar_one_or_none()
    return int((ev or {}).get("epoch_audit_id") or 0)


#: The acknowledgement watermark: the highest breach-alert id any LIT row for this scope has
#: cited. Read off the GATE rows and not off a flag, because the acknowledgement has to be
#: attached to the act that consumed it — see ``light_gate``.
_BREACH_ACK_SQL = (
    "SELECT COALESCE(max((evidence->>'breach_acknowledged_alert_id')::bigint), 0)"
    " FROM km.adjudication_gates WHERE scope = :s AND status = 'lit'"
)

#: The action is interpolated as a LITERAL for the same reason as ``_WINDOW_SQL``: it is a
#: module constant, never caller input, and a bound parameter would leave the predicate
#: unprovable to the planner.
_OPEN_BREACH_SQL = (
    f"SELECT id FROM km.audit_log WHERE action = '{ALERT_AUDIT_ACTION}'"
    " AND ref->>'kind' = 'breach' AND id > :ack ORDER BY id"
)


def unacknowledged_breaches(conn, scope: str = GATE_SCOPE) -> list[int]:
    """Breach alert ids not covered by any LIT gate row's acknowledgement (ruling 7).

    "Unacknowledged" is an id boundary, not a boolean: acknowledging alert N covers N and
    everything before it, and leaves alert N+1 — a DIFFERENT confirmed false merge — still
    standing. A boolean "a breach was acknowledged once" would silently absorb every later
    breach, which is the one thing invariant 4 tunes to zero.

    ``kind='detector'`` alerts are NOT breaches and never block: the detector notifies
    (ruling 5); only a human-confirmed claim-bearing false merge on a signal-class pair is
    a rule-1a breach.

    ⚠ ``scope`` selects the ACKNOWLEDGEMENT watermark, not the alerts: a rule-1a breach is a
    fact about the adjudication plane, so every scope must acknowledge it on its own relight.
    Deliberately the over-refusing direction — the alternative silently lights a second scope
    on a plane whose false-merge rate has already been confirmed non-zero.
    """
    ack = int(conn.execute(text(_BREACH_ACK_SQL), {"s": scope}).scalar_one())
    return [int(r[0]) for r in conn.execute(text(_OPEN_BREACH_SQL), {"ack": ack})]


#: The acknowledgement watermark for DETECTOR alerts: the highest alert id any
#: ``adjudication.alert_acknowledged`` row for this scope has disposed of. An id boundary
#: and not a boolean, for exactly the reason ``unacknowledged_breaches`` gives — a later
#: alert is a DIFFERENT finding, and a boolean would silently absorb it.
#:
#: The action is a LITERAL (module constant, never caller input) so the predicate is
#: provable; the scan is over the acknowledgement rows, which are few by construction.
_ALERT_ACK_SQL = (
    f"SELECT COALESCE(max((ref->>'alert_id')::bigint), 0) FROM km.audit_log"
    f" WHERE action = '{ALERT_ACK_AUDIT_ACTION}' AND COALESCE(ref->>'scope', '') = :s"
)

_ALERT_BY_ID_SQL = "SELECT id, action, ref FROM km.audit_log WHERE id = :i"


def acknowledged_alert_watermark(conn, scope: str = GATE_SCOPE) -> int:
    """Highest DETECTOR alert id disposed of for ``scope``; 0 when none has been."""
    return int(conn.execute(text(_ALERT_ACK_SQL), {"s": scope or ""}).scalar_one())


class AlertAckRefused(ValueError):
    """The acknowledgement was refused and NOTHING was written."""


def acknowledge_alert(
    conn,
    *,
    alert_id: int,
    reason: str,
    actor: str,
    scope: str = GATE_SCOPE,
    apply: bool = False,
) -> dict:
    """Dispose of ONE detector alert (owner ruling R-D1). Dry-run unless ``apply``.

    The alert row is READ first and every refusal happens before the write, so a refused
    acknowledgement leaves the stream exactly as it found it:

    * an id that is not an ``adjudication.alert`` row — an acknowledgement pointing at
      something else is a record nobody can check;
    * a ``breach`` alert — ruling 7 owns that acknowledgement and binds it to the relight
      (``light_gate``). Clearing a confirmed claim-bearing false merge on a signal-class
      pair from here would let the plane keep merging under a finding the owner has not
      disposed of, with no act attached;
    * an empty ``reason`` — the reason IS the record; a disposal without one is
      unreviewable, which is the state this command exists to end.

    Re-acknowledging an alert already covered by the watermark writes nothing and says so:
    the act is idempotent, and a second row would make ``km status`` look like two
    decisions were taken.

    ⚠ The detector's pooled WINDOW is untouched. This disposes of the notification, never
    of the evidence: the verdicts stay in the window, ``evaluate_window`` still counts
    them, and a genuinely NEW false merge writes a NEW alert whose id is above the
    watermark and is open again.
    """
    if not reason.strip():
        raise AlertAckRefused(
            "--reason is required: an acknowledgement without one is unreviewable"
        )
    row = conn.execute(text(_ALERT_BY_ID_SQL), {"i": int(alert_id)}).mappings().one_or_none()
    if row is None:
        raise AlertAckRefused(f"audit id {alert_id} does not exist")
    if row["action"] != ALERT_AUDIT_ACTION:
        raise AlertAckRefused(
            f"audit id {alert_id} is a {row['action']!r} row, not an {ALERT_AUDIT_ACTION!r} "
            "alert — an acknowledgement pointing at something else records nothing checkable"
        )
    ref = dict(row["ref"] or {})
    # ⚠ The alert's OWN scope governs, not the caller's. The watermark is keyed on scope, so
    # acknowledging alert N "on" the wrong one writes a row, reports success, and leaves
    # `read_qa_status(<the real scope>)` looking at an untouched watermark — the operator is
    # told the act happened and the WARN stays. A mismatch is refused, never silently
    # corrected: the caller believed something about this alert that is not true.
    row_scope = str(ref.get("scope") or "")
    if row_scope and scope and row_scope != scope:
        raise AlertAckRefused(
            f"alert {alert_id} was raised on scope {row_scope!r}, not {scope!r} — "
            "acknowledging it under another scope would write a row the status line for "
            f"{row_scope!r} never reads. Re-run with --scope {row_scope}."
        )
    scope = row_scope or scope
    kind = str(ref.get("kind") or "detector")
    if kind == "breach":
        raise AlertAckRefused(
            f"alert {alert_id} is a rule-1a BREACH, not a detector alert. A breach is "
            "acknowledged by the RELIGHT that consumes it (ruling 7): "
            "km adjudicate gate --lit --reason '…' --acknowledge-breach '<D-IMPL ref>'"
        )
    already = acknowledged_alert_watermark(conn, scope)
    out = {
        "alert_id": int(alert_id),
        "scope": scope,
        "kind": kind,
        "alert_rule": str(ref.get("rule") or ""),
        "alert_epoch": int(ref.get("epoch") or 0),
        "reason": reason.strip(),
        "actor": actor,
        "already_acknowledged": int(alert_id) <= already,
        "watermark_before": already,
        "applied": False,
        "audit_id": None,
    }
    if out["already_acknowledged"] or not apply:
        return out
    out["audit_id"] = int(
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref)"
                " VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"
            ),
            {
                "a": actor,
                "ac": ALERT_ACK_AUDIT_ACTION,
                "r": json.dumps(
                    {
                        k: out[k]
                        for k in (
                            "alert_id",
                            "scope",
                            "kind",
                            "alert_rule",
                            "alert_epoch",
                            "reason",
                        )
                    }
                    | {
                        "ruling": "owner ruling R-D1 (session 81): NO DARKEN on alert "
                        "267963; a ruled alert is closed by an audited acknowledgement, "
                        "not by a new gate epoch. The detector's window is unchanged.",
                    },
                    ensure_ascii=False,
                    default=str,
                ),
            },
        ).scalar_one()
    )
    out["applied"] = True
    return out


def light_gate(
    conn,
    *,
    reason: str,
    actor: str,
    scope: str = GATE_SCOPE,
    acknowledge_breach: str = "",
) -> int:
    """Light ``scope``, capturing the relight epoch; refuse on an unacknowledged 1a breach.

    The epoch (``max(audit_log.id)`` now) is what makes the detector's window mean "since
    this relight" (§3.5(1)). It is captured in the SAME transaction as the gate INSERT, so
    no verdict can slip in between and be attributed to the wrong epoch.

    Ruling 7: a confirmed claim-bearing false merge on a SIGNAL-class pair is a rule-1a
    breach, and re-lighting requires citing an acknowledging record. The acknowledgement
    and the relight are the SAME audited act — you cannot acknowledge without relighting, or
    relight without the reference being visible on the row.

    ⚠ This function, not the CLI, is where both rules live. A screen implemented in
    ``gate_cmd`` alone is a rule that is bypassed by calling ``qa_gate.write`` one layer
    lower — the same reasoning ``writeback.require_lit`` records at ``writeback.py:11-15``.
    Darkening deliberately has no equivalent: it is the safe direction and is never blocked.
    """
    open_breaches = unacknowledged_breaches(conn, scope)
    if open_breaches and not acknowledge_breach.strip():
        raise SystemExit(
            f"REFUSING to light {scope!r}: {len(open_breaches)} unacknowledged rule-1a "
            f"BREACH alert(s) stand (audit ids {open_breaches[:5]}).\n"
            "A 1a breach is a human-confirmed claim-bearing FALSE MERGE on a signal-class "
            "pair — the error class invariant 4 tunes to zero (ruling 7).\n"
            "Re-light with: km adjudicate gate --lit --reason '...' "
            "--acknowledge-breach '<D-IMPL ref>'"
        )
    evidence: dict = {
        "epoch_audit_id": int(
            conn.execute(text("SELECT COALESCE(max(id), 0) FROM km.audit_log")).scalar_one()
        )
    }
    if open_breaches:
        evidence["breach_acknowledged_alert_id"] = max(open_breaches)
        evidence["breach_acknowledgement_ref"] = acknowledge_breach.strip()
    return gate.write(conn, scope, gate.STATUS_LIT, reason=reason, actor=actor, evidence=evidence)


#: The DECIDED verdicts written since the relight epoch, newest first.
#:
#: ``unsure`` is excluded (ruling 5(b)): it decided nothing, and the pooled threshold's
#: operating characteristics are stated over decided verdicts.
#:
#: The action is interpolated as a LITERAL (a module constant, never caller input) so the
#: planner can prove 0033's partial-index predicate and read the index at all. ⚠ It buys a
#: whole-INDEX scan, not a lookup: 0033 is keyed on ``ref->>'item_id'`` and this query has no
#: item_id to seek on. The keyed use of a partial index is ``_CLAIM_CARRYING_SQL`` below
#: (0034), which does.
#: ⚠ ``effect <> 'refused:human_decided'`` is the OWNER RULING of 2026-08-23 (session 48),
#: reversing controller ruling I1 (D-IMPL-202 §9.4 item 9): a disagree on an item a HUMAN had
#: already re-decided AND STILL UPHELD is a human-vs-human disagreement and says nothing about
#: the machine plane. Only that direction is excluded — the same owner refined the rule the
#: same day: if the prior human had already UN-MERGED the pair they agree with the sitter, the
#: row carries ``confirmed:already_unmerged`` instead and COUNTS (it is a machine false merge a
#: human confirmed). The predicate is therefore on the ONE excluded value, never on "the key is
#: present". It is excluded HERE — in the window's own SQL, beside ``unsure`` — rather than in
#: the Python loop, and that is a deliberate reading of the "pooled window" rule: the pooled
#: disagreement count and the ``window_n`` it is measured against are BOTH defined over the
#: machine's verdicts, so leaving the row in the denominator would silently dilute the rate
#: it is supposed to measure. Filtering in Python could not do it either — ``LIMIT :n`` would
#: then return fewer than ``n`` eligible rows. Rows written before the marker existed carry
#: no ``effect`` key, read as ``''`` and are unaffected: no relight sitting has recorded a
#: refusal, so there is nothing to backfill. Handling of these disagreements is OI-241.
_WINDOW_SQL = f"""
SELECT id, ref FROM km.audit_log
 WHERE action = '{gate.QA_VERDICT_AUDIT_ACTION}'
   AND (:scope = '' OR ref->>'scope' = :scope)
   AND id > :epoch
   AND COALESCE(ref->>'verdict', '') <> 'unsure'
   AND COALESCE(ref->>'effect', '') <> '{EFFECT_REFUSED_HUMAN}'
   AND ((:unscripted AND COALESCE(ref->>'pair_script', '') = '')
        OR COALESCE(ref->>'pair_script', '') = ANY(CAST(:scripts AS text[])))
 ORDER BY id DESC LIMIT :n
"""

#: The action is a LITERAL for the same reason, and here it earns the keyed lookup: 0034's
#: ``audit_log_decision_item_idx`` is ``(ref->>'item_id') WHERE action = '<decision>'`` and
#: names this function as a consumer — a bound parameter leaves that predicate unprovable
#: under a generic plan, and the index unusable.
_CLAIM_CARRYING_SQL = (
    f"SELECT ref FROM km.audit_log WHERE action = '{DECISION_AUDIT_ACTION}'"
    " AND ref->>'item_id' = :i AND ref->>'action' = 'merge' ORDER BY id DESC LIMIT 1"
)


def merge_decision_ref(conn, item_id: str) -> dict | None:
    """The newest ``adjudication.decision`` MERGE ref for ``item_id``, or ``None``.

    ONE keyed read (0034's ``audit_log_decision_item_idx``) answering every question the
    verdict row cannot: what the merge FOLDED (``prior_state.loser_claim_count``, OI-366)
    and which TIER minted it (OI-367). Both are supplementary REPORT-ONLY readings, so the
    read happens only when a caller asks for them.
    """
    row = conn.execute(text(_CLAIM_CARRYING_SQL), {"i": str(item_id)}).mappings().one_or_none()
    return dict(row["ref"] or {}) if row is not None else None


def _claim_carrying_merge(conn, item_id: str) -> bool:
    """Did this item's machine close actually FOLD a claim-bearing loser?

    ⚠ **Fallback only.** The certified definition (D-IMPL-195) is ``combined_claims > 0`` on
    the VERDICT ref — did EITHER side carry claims — and this reading asks only about the
    loser. It is kept for verdict rows written before W2, which carry no ``combined_claims``
    key at all; ``evaluate_window`` reaches it explicitly, never silently.

    Read from the decision audit row's ``prior_state``, not from live claim counts: the
    live counts moved when the merge happened, and the question is what the merge did.
    """
    ref = merge_decision_ref(conn, item_id)
    if ref is None:
        return False
    prior = ref.get("prior_state") or {}
    return int(prior.get("loser_claim_count") or 0) >= 1


def _detector_reason(dec: DarkenDecision) -> str:
    if dec.breach_item_ids:
        return (
            f"rule 1a BREACH (ruling 7): {len(dec.breach_item_ids)} human-confirmed FALSE "
            "MERGE(s) on SIGNAL-class claim-bearing pairs"
        )
    if dec.false_merge_item_ids:
        return (
            f"one-strike rule (§9.4 rule 1): {len(dec.false_merge_item_ids)} human-confirmed "
            "FALSE MERGE(s) on claim-bearing merges"
        )
    if dec.disagreements >= dec.threshold:
        return (
            f"pooled rule (§9.4 rule 2): {dec.disagreements} disagreements in the last "
            f"{dec.window_n} decided QA verdicts (threshold {dec.threshold})"
        )
    return (
        f"{dec.disagreements} disagreements in the last {dec.window_n} decided QA verdicts "
        f"(below the pre-registered threshold {dec.threshold}); no claim-bearing false merges"
    )


def evaluate_window(
    conn,
    *,
    scope: str = GATE_SCOPE,
    window_n: int = DEFAULT_WINDOW_N,
    threshold: int = DEFAULT_DARKEN_DISAGREEMENTS,
    actor: str = "system:qa-evaluate",
    scripts: tuple[str, ...] | None = None,
) -> DarkenDecision:
    """The corrected §9.4 rule as a DETECTOR (§3.5(1), ruling 5).

    ``scripts`` (W8-5 lane Z, R-104-5; Fable r2 m3) selects the window BY ``pair_script``, in
    the window's own SQL (a Python post-filter would break ``LIMIT :n``). ``None`` — every
    ordinary caller — reads the ADJUDICATION-READY scripts plus rows with no ``pair_script``
    (pre-lane-Z verdicts), so a lifted Han sitting's verdicts never enter the en/ru window.
    A lifted reading passes its scripts (``("han",)``) and sees only those. A BREACH found in
    either window writes the same plane-wide ``kind='breach'`` alert, so a Han rule-1a breach
    still blocks every apply (``unacknowledged_breaches`` reads alerts, not windows).

    **It does not darken.** In a customer deployment no developer is present to interpret a
    self-acting kill switch; the administrator disables and re-enables the plane and needs
    tools to undo damage. So a trip writes an ``adjudication.alert`` audit row and
    ``km status`` renders a WARN line. ``km adjudicate gate --dark/--lit`` remains the
    switch.

    Three corrections from the session-39 implementation: the window starts at the RELIGHT
    EPOCH (not "the last 400 rows ever"); ``unsure`` rows — and, since the owner ruling of
    2026-08-23, ``refused:human_decided`` rows (that one direction only) — do not count toward
    ``window_n``;
    claim-bearing is ``combined_claims > 0`` on the verdict ref (D-IMPL-195), with the old
    ``loser_claim_count`` read kept as an explicit fallback for pre-W2 verdict rows.

    A disagree on an item a HUMAN had already re-decided and UPHELD is excluded from ALL of
    it — the pooled count included (``_WINDOW_SQL``): it is a human-vs-human disagreement, not
    evidence about the machine plane (owner ruling 2026-08-23, reversing ruling I1). A
    disagree on a pair that human had already UN-MERGED is the opposite and counts everywhere:
    they confirmed the machine's merge was wrong before the sitter did.

    The false-merge and breach findings are gated on the ARM (``arm == "merges"`` for W2
    rows, the decision row's ``action = 'merge'`` for pre-W2 ones): a disagree on a reject
    close counts toward the pooled rule and nothing else.

    Idempotent: re-running it on an unchanged window reaches the same conclusion AND writes
    no second alert (``_alert_once``).
    """
    epoch = relight_epoch(conn, scope)
    if scripts is None:
        from km.claims.adjudication.certified import script_ready_for_adjudication
        from km.common.lang import Script

        window_scripts = [s.value for s in Script if script_ready_for_adjudication(s)]
        unscripted = True
    else:
        window_scripts, unscripted = list(scripts), False
    rows = (
        conn.execute(
            text(_WINDOW_SQL),
            {
                "scope": scope or "",
                "n": window_n,
                "epoch": epoch,
                "scripts": window_scripts,
                "unscripted": unscripted,
            },
        )
        .mappings()
        .all()
    )
    dec = DarkenDecision(window_n=len(rows), threshold=threshold, epoch=epoch)
    for r in rows:
        ref = r["ref"] or {}
        if ref.get("verdict") != "disagree":
            continue
        dec.disagreements += 1
        item_id = str(ref.get("item_id") or "")
        if not item_id:
            continue
        # ⚠ The one-strike rule and the 1a breach both judge THE MACHINE'S MERGE. A
        # disagree on a REJECT-arm close is a real disagreement — it counts toward the
        # pooled rule above — but nothing was merged, so it can never be a false merge.
        # The sitting stamps `combined_claims`/`signal_class` on EVERY verdict it records
        # (they describe the PAIR, not the close), so reading them without the arm made a
        # signal-class reject-arm disagree write a `kind='breach'` alert.
        arm = ref.get("arm") or ""
        if arm:
            if arm != "merges":
                continue
            claim_bearing = (
                int(ref.get("combined_claims") or 0) > 0
                if "combined_claims" in ref
                else _claim_carrying_merge(conn, item_id)
            )
        else:
            # Pre-W2 verdict rows carry neither key. `_claim_carrying_merge` answers BOTH
            # questions at once: its lookup is keyed on `ref->>'action' = 'merge'`, so a
            # reject close reads False. Explicit fallback, not silence.
            claim_bearing = _claim_carrying_merge(conn, item_id)
        if not claim_bearing:
            continue
        if ref.get("signal_class") == "signal":
            dec.breach_item_ids.append(item_id)  # ruling 7 — a rule 1a BREACH
        else:
            dec.false_merge_item_ids.append(item_id)

    dec.breach = bool(dec.breach_item_ids)
    dec.tripped = bool(dec.false_merge_item_ids) or dec.breach or dec.disagreements >= threshold
    dec.reason = _detector_reason(dec)
    if dec.tripped:
        ref = {
            "kind": "breach" if dec.breach else "detector",
            "rule": dec.reason,
            "scope": scope,
            "window_n": dec.window_n,
            "disagreements": dec.disagreements,
            "threshold": threshold,
            "epoch": epoch,
            "false_merge_item_ids": dec.false_merge_item_ids[:50],
            "breach_item_ids": dec.breach_item_ids[:50],
            # W8-5 lane Z: which window tripped (None = the ordinary adjudication-ready one).
            "scripts": list(scripts) if scripts is not None else None,
        }
        dec.alert_id = _alert_once(conn, ref, epoch=epoch, scope=scope, actor=actor)
    return dec


#: The identity of an alert: re-running the evaluation on an unchanged window must not
#: manufacture a second notification. ``window_n`` is deliberately NOT part of it — one more
#: agreeing verdict changes the window size without changing what the detector saw.
_ALERT_IDENTITY = ("kind", "false_merge_item_ids", "breach_item_ids", "disagreements")

_NEWEST_ALERT_SQL = (
    f"SELECT id, ref FROM km.audit_log WHERE action = '{ALERT_AUDIT_ACTION}'"
    " AND COALESCE((ref->>'epoch')::bigint, 0) = :e"
    " AND COALESCE(ref->>'scope', '') = :s ORDER BY id DESC LIMIT 1"
)


def _alert_once(conn, ref: dict, *, epoch: int, scope: str, actor: str) -> int:
    """Write the alert unless the newest one since the epoch is already saying this.

    The sitting calls the evaluation at its end, ``km status`` reads it, and the operator
    will re-run ``qa-evaluate`` — three callers over one unchanged window. An append-only
    stream that grows a row per read turns the administrator's ONE notification into a pile,
    and ``km status`` would render the newest of N identical WARNs as if something new had
    happened. Idempotent by CONTENT, within the epoch: a genuinely new false merge changes
    ``false_merge_item_ids`` and does write a new row.
    """
    newest = (
        conn.execute(text(_NEWEST_ALERT_SQL), {"e": epoch, "s": scope or ""})
        .mappings()
        .one_or_none()
    )
    if newest and all((newest["ref"] or {}).get(k) == ref.get(k) for k in _ALERT_IDENTITY):
        return int(newest["id"])
    # ``RETURNING id``, not ``km.api.deps.audit`` + ``SELECT max(id)``: ``audit`` does not
    # return the id, and the max answers a different question ("the newest alert row",
    # which under concurrency is not necessarily the row we just wrote) at the cost of a
    # second scan. Same reasoning as ``evaluate_rule_1c``'s record write.
    return int(
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref)"
                " VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"
            ),
            {
                "a": actor,
                "ac": ALERT_AUDIT_ACTION,
                "r": json.dumps(ref, ensure_ascii=False, default=str),
            },
        ).scalar_one()
    )


# ---------------------------------------------------------------------------
# rule 1c — W1 READS it, W2 WRITES it
# ---------------------------------------------------------------------------
#: W2's rule-1c verdict record (RS-5 §3.5 item 2). W1 only READS it: the standing stage
#: must know whether the certificate's stage-2 half exists before it applies anything.
RULE_1C_AUDIT_ACTION = "adjudication.rule_1c"


def _scope_label() -> str:
    """``"en/ru"`` — the LANGUAGE scope the certified (global) rule-1c record licenses
    (``certified.ADJUDICATION_SCOPE_LABEL``, R-143-104); written as the record's ``scope``."""
    from km.claims.adjudication.certified import ADJUDICATION_SCOPE_LABEL

    return ADJUDICATION_SCOPE_LABEL


#: W8-5 lane Z (R-104-5): the PER-SCRIPT rule-1c record (the Han-script sample of a NAMED,
#: lifted campaign). A SEPARATE action on purpose: :func:`rule_1c_passed` /
#: :func:`rule_1c_state` read the newest ``adjudication.rule_1c`` row with NO sha filter, so a
#: Han SHORT or FAIL written under the global action would put the en/ru standing stage back
#: to "pending" or halt it. Nothing that reads the global record reads this one.
RULE_1C_SCRIPT_AUDIT_ACTION = "adjudication.rule_1c_script"

#: The newest PER-SCRIPT record for ``(script, sha)`` — the action a LITERAL (r1 m10; the 0076 index).
_RULE_1C_SCRIPT_NEWEST_SQL = f"""
SELECT id, ref FROM km.audit_log
 WHERE action = '{RULE_1C_SCRIPT_AUDIT_ACTION}'
   AND ref->>'script' = :script
   AND ref->>'config_sha' = :sha
 ORDER BY id DESC
 LIMIT 1
"""

#: The newest GLOBAL record — the one every reader acts on (newest-wins). The action is a LITERAL (L12 r1 m10: the
#: house rule of 0034; a bound parameter leaves a partial-index predicate unprovable under a generic plan).
_RULE_1C_NEWEST_SQL = f"""
SELECT id, ref FROM km.audit_log
 WHERE action = '{RULE_1C_AUDIT_ACTION}'
 ORDER BY id DESC
 LIMIT 1
"""


@dataclass(frozen=True)
class RelyingAct:
    """WHO relies on a recorded rule-1c PASS (L12 TP-3): the roots its serve door READ, and whether the door LIFTED a
    known different root (a PERMITTED development run, R-146-24). Built in ONE place,
    :func:`relying_act_from_config`, from the POST-DOOR configuration."""

    roots: tuple[str, ...]
    permitted_uncertified: bool

    @property
    def root(self) -> str | None:
        """The ONE distinct readable root the act read, or ``None`` (zero roots, several, or unreadable)."""
        vals = set(self.roots)
        if len(vals) != 1:
            return None
        (v,) = tuple(vals)
        return v if v and v != _SERVE_ROOT_UNREADABLE else None


def relying_act_from_config(cfg) -> RelyingAct:
    """TP-4 exactly: the relying act of a POST-DOOR configuration (``campaign.screen_serve``'s result). Pure.

    PERMITTED = ``certified_root`` non-empty AND the door's reading present (``serve_roots``) AND NOT
    ``serve_certified`` AND the uncertified marker set — the DOOR'S RESULT, never the permission
    (``--allow-uncertified-endpoint`` / ``dev_mode`` on a serve the door CERTIFIED lifts nothing: T-R24c).
    ``CampaignConfig.load`` sets a NAME-based marker before any door (campaign.py:478): a marker on a config that
    passed no door is NOT a permitted run. No door at all (``certified_root`` empty, or no reading): asked, with no
    root — no PASS counts.
    """
    certified_root = str(getattr(cfg, "certified_root", "") or "")
    serve_roots: list[tuple[str, str]] = list(getattr(cfg, "serve_roots", None) or [])
    if not certified_root or not serve_roots:
        return RelyingAct(roots=(), permitted_uncertified=False)
    roots = tuple(str(pair[1]) for pair in serve_roots)
    permitted = not bool(getattr(cfg, "serve_certified", False)) and bool(
        getattr(cfg, "uncertified_endpoint", "")
    )
    return RelyingAct(roots=roots, permitted_uncertified=permitted)


@dataclass(frozen=True)
class Rule1cStanding:
    """What a relying act reads from the recorded rule-1c state (L12 TP-3).

    ``effective_state`` is what the gating readers return: the newest record's state, except that a recorded PASS
    which does not count for the act's root reads ``None`` ("pending" — the value run_cmd already treats as "no
    certificate yet"; no new state word enters any caller).
    """

    recorded_state: str | None
    effective_state: str | None
    counts: bool
    record_audit_id: int | None
    record_root: str | None
    record_root_less: bool
    binding: LegacyBinding
    reason: str

    @property
    def binding_audit_id(self) -> int | None:
        return self.binding.audit_id if self.binding.bound else None


def rule_1c_standing(
    conn, *, relying: RelyingAct, script: str = "", config_sha: str = ""
) -> Rule1cStanding:
    """THE one implementation behind :func:`rule_1c_passed` / :func:`rule_1c_state` / :func:`rule_1c_script_state`
    (L12 TP-3; design 2.3 (ii)). No engine read.

    1. take the NEWEST record of the action, WHATEVER root it carries (newest-wins FIRST — a filter by root before
       this would let an older PASS outvote a newer FAIL or SHORT on another root);
    2. not PASS: that state, unchanged;
    3. PASS and a PERMITTED development run: PASS (R-146-24: the model is not asked, as today);
    4. PASS otherwise: it COUNTS only when the record's root (its ``root`` key; for a ROOT-LESS record the one legacy
       binding's R at or below its N; else none) and the act's one root both exist and are equal;
    5. a PASS that does not count reads ``None``.
    """
    if script:
        row = conn.execute(
            text(_RULE_1C_SCRIPT_NEWEST_SQL), {"script": script, "sha": config_sha}
        ).one_or_none()
        rec = (int(row[0]), dict(row[1] or {})) if row is not None else None
    else:
        rec = rule_1c_record(conn)
    none = LegacyBinding(kind="none")
    if rec is None:
        return Rule1cStanding(None, None, False, None, None, False, none, "no rule-1c record")
    aid, ref = rec
    state = str(ref.get("state") or "").upper() or None
    root_less = is_root_less(ref)
    if state != "PASS":
        return Rule1cStanding(
            state, state, False, aid, None, root_less, none, f"record {aid} is {state}"
        )
    if relying.permitted_uncertified:
        return Rule1cStanding(
            state,
            "PASS",
            True,
            aid,
            None,
            root_less,
            none,
            "model not asked (permitted development run)",
        )
    binding = read_legacy_binding(conn)
    rroot = record_root(ref, aid, binding)
    act_root = relying.root
    counts = rroot is not None and act_root is not None and rroot == act_root
    if counts:
        how = f"bound to it by binding {binding.audit_id}" if root_less else "earned on it"
        reason = f"the recorded PASS {aid} counts for {act_root} ({how})"
    elif rroot is None:
        why = (
            "it carries root null"
            if not root_less
            else (
                "no legacy binding"
                if binding.kind == "none"
                else f"the legacy binding is {binding.kind} ({list(binding.ids)})"
                if binding.kind != "one"
                else f"it is above the binding's N {binding.through_audit_id}"
            )
        )
        reason = f"the recorded PASS {aid} was earned on no model ({why})"
    elif act_root is None:
        reason = (
            f"the recorded PASS {aid} counts for {rroot}; this act holds no single readable root "
            f"({list(relying.roots) or 'no door reading'})"
        )
    else:
        reason = f"the recorded PASS {aid} was earned on another model ({rroot}) than this act's ({act_root})"
    return Rule1cStanding(
        state, "PASS" if counts else None, counts, aid, rroot, root_less, binding, reason
    )


def rule_1c_script_state(conn, *, script: str, config_sha: str, relying: RelyingAct) -> str | None:
    """The newest PER-SCRIPT rule-1c state for ``(script, config_sha)`` as ``relying`` reads it, or ``None``.

    Keyed on BOTH: a Han reading under one lifted configuration says nothing about another. L12 (TP-3, TP-9): a PASS
    counts only for the model it was earned on (:func:`rule_1c_standing`).
    """
    return rule_1c_standing(
        conn, relying=relying, script=script, config_sha=config_sha
    ).effective_state


def rule_1c_passed(conn, *, relying: RelyingAct) -> bool:
    """True only when the NEWEST ``adjudication.rule_1c`` record reads ``PASS`` AND counts for ``relying`` (L12).

    ⚠ The verdict lives in ``ref['state']``, not ``ref['verdict']``: W2's
    ``Rule1cResult`` reports a three-valued STATE (``SHORT`` | ``PASS`` | ``FAIL``), and
    ``verdict`` is already this plane's word for a model's merge/reject/abstain answer.
    Reusing it for a rule outcome is how two different things end up sharing one key.

    No record at all = pending (ruling 10: the standing stage applies nothing). ``SHORT``
    is pending too — it means "not enough evidence yet", which is the state the hold
    exists for. Newest-wins because 1c can be re-evaluated after a top-up draw, and a
    later FAIL must not be outvoted by an earlier PASS. L12 (R-146-23): a PASS earned on another model, or on none,
    is pending too (:func:`rule_1c_standing`).

    ⚠ **W2 must NOT re-declare** ``RULE_1C_AUDIT_ACTION`` or this function. W1 owns both
    because ruling 10's hold needs them before W2 exists; W2 WRITES the rows this reads.
    """
    return rule_1c_standing(conn, relying=relying).effective_state == "PASS"


def rule_1c_state(conn, *, relying: RelyingAct) -> str | None:
    """The NEWEST ``adjudication.rule_1c`` record's state as ``relying`` reads it, or ``None`` when there is none.

    ``rule_1c_passed`` collapses three states to a boolean, which is exactly right for
    ruling 10's hold — ``SHORT`` and ``FAIL`` are both "not certified" there. But they are
    NOT the same posture for ``--apply``: ``SHORT`` means keep going (top up), and ``FAIL``
    means STOP (D-IMPL-200 ruling 2: halt + reset, nothing is reverted automatically). A
    FAIL read as a plain "not passed" would re-open a full 110-merge budget and owe the
    owner another ~350-item sitting on a plane the rule has already failed.

    Newest-wins for the same reason ``rule_1c_passed`` says so: 1c is re-evaluated after a
    top-up, and a later FAIL must not be outvoted by an earlier PASS. L12: a recorded PASS that does not count for
    ``relying``'s root reads ``None`` (pending), never a new state word.
    """
    return rule_1c_standing(conn, relying=relying).effective_state


# ---------------------------------------------------------------------------
# rule 1c CERT-BIND (owner rulings R-146-23 / R-146-24; lane L12; OI-1161)
# ---------------------------------------------------------------------------
#: THE FROZEN LEGACY BINDING (design 2.3 (iv)). ONE row, written ONCE by ``km adjudicate cert-bind --apply``: a
#: rule-1c record written before this lane carries no ``root`` key (ROOT-LESS); this row ties every ROOT-LESS record
#: with audit id <= ``through_audit_id`` to the ONE root ``root`` its pool was earned on, read from the applying runs'
#: own serve attestations — never from ``[adjudication].certified_root`` or a code constant. No row: a ROOT-LESS record
#: counts for NO model. Two rows (only a merge of stores can make them): none counts. The action is a LITERAL in every
#: read (the partial-index house rule; migration 0076); ``km models check`` (L1) reads the same literal.
LEGACY_ROOT_BINDING_AUDIT_ACTION = "adjudication.legacy_root_binding"

#: The binding read: the OLDEST three rows are enough to tell none / one / several apart.
_LEGACY_BINDING_SQL = f"SELECT id, ref FROM km.audit_log WHERE action = '{LEGACY_ROOT_BINDING_AUDIT_ACTION}' ORDER BY id LIMIT 3"


@dataclass(frozen=True)
class LegacyBinding:
    """What the store's legacy binding says. ``kind``: ``none`` | ``one`` | ``many`` | ``invalid``.

    Only ``one`` binds anything; ``many`` and ``invalid`` bind NOTHING (fail-closed) and render WARN.
    """

    kind: str
    through_audit_id: int | None = None
    root: str | None = None
    audit_id: int | None = None
    ids: tuple[int, ...] = ()

    @property
    def bound(self) -> bool:
        return self.kind == "one"


def parse_legacy_binding(rows) -> LegacyBinding:
    """``rows`` = ``(audit id, ref)`` of the binding rows, oldest first. Pure."""
    rows = [(int(i), dict(r or {})) for i, r in rows]
    if not rows:
        return LegacyBinding(kind="none")
    ids = tuple(i for i, _ in rows)
    if len(rows) > 1:
        return LegacyBinding(kind="many", ids=ids)
    aid, ref = rows[0]
    root, through = ref.get("root"), ref.get("through_audit_id")
    if (
        not isinstance(root, str)
        or not root
        or not isinstance(through, int)
        or isinstance(through, bool)
    ):
        return LegacyBinding(kind="invalid", ids=ids)
    return LegacyBinding(kind="one", through_audit_id=through, root=root, audit_id=aid, ids=ids)


def read_legacy_binding(conn) -> LegacyBinding:
    """The store's legacy binding (one bounded read; no engine read)."""
    rows = conn.execute(text(_LEGACY_BINDING_SQL)).all()
    return parse_legacy_binding([(r[0], r[1]) for r in rows])


def is_root_less(ref: dict) -> bool:
    """ROOT-LESS = the ``root`` key is ABSENT (a record written before L12). A present ``null`` is a record for NO
    model, never ROOT-LESS."""
    return "root" not in (ref or {})


def record_root(ref: dict, audit_id: int, binding: LegacyBinding) -> str | None:
    """The root a rule-1c record counts for (design 2.3 (ii)/(iv)), or ``None`` (no model). Pure.

    Key present: that value (a string, or ``None`` = no model). Key absent (ROOT-LESS): the binding's ``R`` when
    EXACTLY ONE binding row exists and ``audit_id <= N``; otherwise ``None``.
    """
    ref = ref or {}
    if not is_root_less(ref):
        root = ref.get("root")
        return root if isinstance(root, str) and root else None
    if (
        binding.bound
        and binding.through_audit_id is not None
        and audit_id <= binding.through_audit_id
    ):
        return binding.root
    return None


#: RS-2's ratified instrument, and the certification scorecard's own
#: (``eval/tools/adjudication_cert_scorecard.py``). Production and the certificate must
#: compute the same bound, or the relight certifies itself against a different bar.
WILSON_Z = 1.96


def wilson_upper(k: int, n: int, z: float = WILSON_Z) -> float:
    """Wilson score interval, UPPER bound. Copied from the certification scorecard.

    Pins: 0/44 -> 0.0803 (the attempt-2 seed), 2/150 -> 0.0473 (PASSES the 5% bar),
    3/150 -> 0.0571 (FAILS it) — which is exactly why the sitting's counters say "zero
    margin" at 2 and "FAIL certain" at 3.
    """
    if n <= 0:
        return 0.0
    p = k / n
    d = 1 + z * z / n
    return (p + z * z / (2 * n) + z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / d


#: The carried-in pool from the attempt-2 certificate (D-IMPL-198). ASSERTED against the
#: scorecard file by test — a seed typed by hand can drift from the certificate it claims.
RULE_1C_SEED: dict = {
    "config": "f8-attempt2",
    "n": 44,
    "fm": 0,
    "wilson_upper": 0.0803,
    "source": "eval/reports/session-45/cert-attempt-2/scorecard.json",
}


# ---------------------------------------------------------------------------
# rule 1c CARRY-FORWARD (owner ruling R-136-12, session 136)
# ---------------------------------------------------------------------------
#: The ruling that admits a carried record. Written on every carried row.
CARRY_FORWARD_RULING = "R-136-12"

#: CODE-REGISTERED sources only: a carried PASS names a recorded verdict that was SAT on another store of the SAME
#: documents under the SAME certified configuration — never a number typed at the prompt. The evidence paths are the
#: committed/kept records of that verdict. en/ru (``adjudication.rule_1c``) only: the Han per-script record is never
#: carried (R-136-12).
RULE_1C_CARRY_SOURCES: dict[str, dict] = {
    "store-d-s131": {
        "store": "STORE-D (the W9-D / E-final store; destroyed by the session-134 reset)",
        "state": "PASS",
        "n": 150,
        "fm": 0,
        "wilson_upper": 0.0250,
        "config_sha": "99732e68ddefd9ea97dd33ad8a8d7eb0b013acfccfdce866a9b6496d3ba597fe",
        "recorded": "session 131, 2026-10-16: `km adjudicate qa-evaluate --final` after the G.9 en/ru sitting",
        "evidence": [
            "eval/reports/session-134/w9-reingest/pre-reset/km-status-pre-reset.txt:22",
            "eval/reports/session-131/e1r/run/07/verdict.out",
        ],
        # L12 TP-8 (D-1295 (a); R-146-23 "a reset carry keeps its recorded model"): the engine root the source's
        # PASS was EARNED on — a certificate's identity, read from the committed door reading of that relight's run
        # (its own resolved endpoints' engine-root lines), never from [adjudication].certified_root or a code
        # constant. A test parses the evidence file and asserts equality.
        "root": "Qwen/Qwen3.6-35B-A3B-FP8",
        "root_evidence": "eval/reports/session-131/e1r/run/06/identity-door-end.out",
    },
}

_CARRY_DEV_CORPUS = (
    "development corpus only (D-IMPL-131 is production-only, D-IMPL-277; invariant 3): the source store held the same "
    "documents (both without the 332 rejected by R-135-4) under the same certified configuration and weights. In "
    "production the 1c sitting is never replaced by a carried record."
)


class CarryForwardRefused(ValueError):
    """The carry-forward was refused and NOTHING was written."""


class CarriedRule1cGuard(ValueError):
    """A writer of the GLOBAL rule-1c record was refused over a CARRIED PASS and NOTHING was written."""


def carried_rule_1c_guard(conn, *, supersede_carry: str | None) -> dict | None:
    """Refuse a NEW global ``adjudication.rule_1c`` row while the newest one is a CARRIED PASS (controller, session 136).

    Newest-wins: a final evaluation over STORE-W's seed-only live pool would record SHORT n=44 over the carried PASS
    and silently re-impose the standing stage's hold and the 110-merge budget. ``supersede_carry`` is the explicit,
    audited bypass: a non-empty reason, recorded on the row the caller then writes. Returns that record (``None``
    when there is no carried PASS to supersede).
    """
    rec = rule_1c_record(conn)
    if rec is None:
        return None
    aid, ref = rec
    if not (ref.get("carried") and str(ref.get("state") or "").upper() == "PASS"):
        return None
    if supersede_carry is None:
        raise CarriedRule1cGuard(
            f"the newest rule-1c record ({aid}) is a PASS CARRIED from "
            f"{(ref.get('carried_from') or {}).get('source_id', '?')} ({ref.get('ruling')}); a new record would "
            "supersede it (newest-wins) and re-impose the hold and the merge budget. Refused, nothing written. Pass "
            '--supersede-carry --reason "<why>" to replace it deliberately.'
        )
    if not supersede_carry.strip():
        raise CarriedRule1cGuard(
            "--supersede-carry needs a non-empty --reason — it is the record of the bypass"
        )
    return {"audit_id": aid, "reason": supersede_carry}


def rule_1c_record(conn) -> tuple[int, dict] | None:
    """``(audit id, ref)`` of the NEWEST ``adjudication.rule_1c`` row — the one every reader acts on — or ``None``."""
    row = conn.execute(text(_RULE_1C_NEWEST_SQL)).one_or_none()
    if row is None:
        return None
    return int(row[0]), dict(row[1] or {})


def carry_forward_rule_1c(
    conn,
    *,
    source: str,
    actor: str,
    reason: str,
    live_config_sha: str,
    pool_target: int = DEFAULT_POOL_TARGET,
    wilson_max: float = DEFAULT_WILSON_MAX,
    supersede: bool = False,
    apply: bool = False,
) -> dict:
    """Carry a registered rule-1c PASS onto THIS store as ONE audited ``adjudication.rule_1c`` row (R-136-12).

    Dry-run unless ``apply``. Every refusal happens BEFORE the write and raises :class:`CarryForwardRefused`:

    * an unknown ``source`` (only :data:`RULE_1C_CARRY_SOURCES`), an empty ``actor`` or ``reason``;
    * ``live_config_sha`` is not the source's sha, or not ``CERTIFIED_CONFIG_SHA`` — a carried certificate is about
      ONE configuration, and a moved sha is a different plane;
    * the source does not PASS under THIS store's bar: the bound is RECOMPUTED by :func:`wilson_upper` from the
      source's n/fm and must equal the recorded bound, with ``n >= pool_target`` and ``upper <= wilson_max``;
    * a rule-1c record already exists (newest-wins: writing over it is a decision) unless ``supersede`` — and a
      recorded FAIL is NEVER superseded (D-IMPL-200 ruling 2: halt + reset);
    * an unacknowledged rule-1a breach stands (ruling 7: the one finding that says the plane must stop).

    What it does NOT do: light the gate, lift any refusal on the apply path other than the merge budget that the
    missing record imposed, touch the Han per-script record, or change the pool a later ``qa-evaluate --final``
    reads (a later --final writes a NEWER row, which then governs — the carry is a record, not a lock).
    """
    from km.claims.adjudication.certified import CERTIFIED_CONFIG_SHA

    src = RULE_1C_CARRY_SOURCES.get(source)
    if src is None:
        raise CarryForwardRefused(
            f"unknown carry-forward source {source!r} — registered: {sorted(RULE_1C_CARRY_SOURCES)}"
        )
    src_root = src.get("root")
    if not isinstance(src_root, str) or not src_root:
        # L12 TP-8 (R-146-23): a carried PASS counts only for the model it was earned on — a source that names none
        # would carry a certificate for no model, so it is not carried at all.
        raise CarryForwardRefused(
            f"carry-forward source {source!r} names no `root` (the engine root its PASS was earned on) — "
            "refused, nothing written (L12 TP-8)"
        )
    if not actor.strip():
        raise CarryForwardRefused("actor is required — the row asserts who took the decision")
    if not reason.strip():
        raise CarryForwardRefused(
            "reason is required — it is THE record of why the store carries a PASS it did not sit"
        )
    if live_config_sha != src["config_sha"] or live_config_sha != CERTIFIED_CONFIG_SHA:
        raise CarryForwardRefused(
            f"the live config_sha {live_config_sha[:16]}… is not the source's {src['config_sha'][:16]}… and the "
            f"certified {CERTIFIED_CONFIG_SHA[:16]}… — a carried certificate covers ONE configuration"
        )
    n, fm = int(src["n"]), int(src["fm"])
    upper = round(wilson_upper(fm, n), 4)
    if upper != round(float(src["wilson_upper"]), 4) or n < pool_target or upper > wilson_max:
        raise CarryForwardRefused(
            f"the source does not PASS under this store's bar: n={n} fm={fm} recomputed upper={upper} "
            f"(recorded {src['wilson_upper']}) vs pool_target {pool_target}, wilson_max {wilson_max}"
        )
    existing = rule_1c_record(conn)
    if existing is not None:
        ex_id, ex_ref = existing
        ex_state = str(ex_ref.get("state") or "").upper()
        if ex_state == "FAIL":
            raise CarryForwardRefused(
                f"the newest rule-1c record ({ex_id}) is a FAIL — D-IMPL-200 ruling 2 (halt + reset); a "
                "carry-forward never supersedes it"
            )
        if not supersede:
            raise CarryForwardRefused(
                f"this store already holds a rule-1c record ({ex_id}, state {ex_state or '?'}) — pass --supersede "
                "to write a newer carried row over it"
            )
    breaches = unacknowledged_breaches(conn)
    if breaches:
        raise CarryForwardRefused(
            f"an unacknowledged rule-1a breach stands (audit ids {breaches[:5]}) — no certificate is carried onto "
            "a plane with an open breach"
        )
    ref = {
        "state": "PASS",
        "n": n,
        "fm": fm,
        "wilson_upper": upper,
        "wilson_z": WILSON_Z,
        "wilson_max": wilson_max,
        "pool_target": pool_target,
        "config_sha": live_config_sha,
        "scope": _scope_label(),
        "carried": True,
        "carried_from": {"source_id": source, **src},
        # L12 TP-8: the carried record counts for the model the source's PASS was earned on, and for no other.
        "root": src_root,
        "root_choice": "carried",
        "root_basis": {"carry_source": source, "root_evidence": src.get("root_evidence")},
        "ruling": CARRY_FORWARD_RULING,
        "actor": actor,
        "reason": reason,
        "dev_corpus": _CARRY_DEV_CORPUS,
        "supersedes_audit_id": existing[0] if existing else None,
        "rule": "D-IMPL-195 rule 1c, CARRIED (R-136-12): the source's sat verdict, re-checked against this store's bar",
    }
    out = {"applied": False, "audit_id": None, "ref": ref}
    if apply:
        out["audit_id"] = int(
            conn.execute(
                text(
                    "INSERT INTO km.audit_log (actor, action, ref)"
                    " VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"
                ),
                {
                    "a": actor,
                    "ac": RULE_1C_AUDIT_ACTION,
                    "r": json.dumps(ref, ensure_ascii=False, default=str),
                },
            ).scalar_one()
        )
        out["applied"] = True
    return out


#: The 1c pool: this configuration's DECIDED nonsignal merge verdicts. ``signal`` rows are
#: rule 1a's population, not 1c's; a foreign ``config_sha`` is a different plane's stream;
#: ``unsure`` decided nothing. The action is a LITERAL so 0033's partial-index predicate is
#: provable and the index is readable as a whole — a scan of the verdict rows, not a keyed
#: lookup (the pool has no item_id to seek on).
#:
#: ``effect <> 'refused:human_decided'`` — the owner ruling of 2026-08-23 (see
#: ``_WINDOW_SQL``). It leaves the pool ENTIRELY, n as well as fm: rule 1c is a rate over
#: merges a human judged THE MACHINE on, and a human-vs-human disagreement is not one of
#: those in either direction. Counting it in n only (as a free pass) would make the plane
#: look better for a row that carries no information about it. A
#: ``confirmed:already_unmerged`` row is the opposite case and stays in the pool, counted in
#: fm AND n: a human had already un-merged the pair, which is a confirmed machine false merge.
_RULE_1C_BASE_POOL_SQL = f"""
SELECT al.id, al.ref FROM km.audit_log al
 WHERE al.action = '{gate.QA_VERDICT_AUDIT_ACTION}'
   AND al.ref->>'arm' = 'merges'
   AND al.ref->>'signal_class' = 'nonsignal'
   AND al.ref->>'config_sha' = :sha
   AND COALESCE(al.ref->>'verdict', '') <> 'unsure'
   AND COALESCE(al.ref->>'effect', '') <> '{EFFECT_REFUSED_HUMAN}'
 ORDER BY al.id
"""


#: W8-5 lane Z (R-104-5; Fable r1 M1): the PER-SCRIPT pool — the same predicate, AND the
#: verdict's ``pair_script``. Script AND sha: the lifted sha alone would admit an en/ru merge a
#: mixed manifest stamped with it.
def _derive_script_pool_sql(pool_sql: str) -> str:
    """Add the ``pair_script`` predicate beside the sha predicate — or REFUSE (code review r1 m3).

    Derived rather than copied so the two pools can never drift apart; a replace that matched
    nothing would silently read the whole lifted-sha pool, en/ru rows included.
    """
    needle = "   AND al.ref->>'config_sha' = :sha\n"
    if needle not in pool_sql:
        raise RuntimeError(
            "cannot derive the per-script (pair_script) rule-1c pool: the config_sha predicate "
            "is not in the certified pool SQL"
        )
    return pool_sql.replace(needle, needle + "   AND al.ref->>'pair_script' = :script\n")


#: Derived from the BASE pool, never from :data:`_RULE_1C_POOL_SQL`: the en/ru language
#: predicate below would zero a Han pool (its verdicts are ``pair_language = zh``).
_RULE_1C_SCRIPT_POOL_SQL = _derive_script_pool_sql(_RULE_1C_BASE_POOL_SQL)


def _derive_language_pool_sql(pool_sql: str) -> str:
    """The CERTIFIED (en/ru) pool (R-143-104): the base pool AND the verdict's
    ``pair_language`` in ``certified.ADJUDICATION_LANGUAGES``. A verdict with no stamp is OUT.

    The codes are a code constant (never input), rendered as SQL literals beside the sha
    predicate — or REFUSE, as :func:`_derive_script_pool_sql` does, so a no-op replace can never
    silently widen the pool back to every language.
    """
    from km.claims.adjudication.certified import ADJUDICATION_LANGUAGES

    codes = sorted(ADJUDICATION_LANGUAGES)
    if not codes or not all(re.fullmatch(r"[a-z]{2,3}", c) for c in codes):
        raise RuntimeError(f"ADJUDICATION_LANGUAGES {codes!r} is not a set of language codes")
    needle = "   AND al.ref->>'config_sha' = :sha\n"
    if needle not in pool_sql:
        raise RuntimeError(
            "cannot derive the en/ru (pair_language) rule-1c pool: the config_sha predicate "
            "is not in the base pool SQL"
        )
    in_list = ", ".join(f"'{c}'" for c in codes)
    return pool_sql.replace(needle, needle + f"   AND al.ref->>'pair_language' IN ({in_list})\n")


#: THE CERTIFIED rule-1c pool: the base pool scoped to en/ru by ``pair_language`` (R-143-104).
_RULE_1C_POOL_SQL = _derive_language_pool_sql(_RULE_1C_BASE_POOL_SQL)

#: A per-script reading carries NO seed: the S45 seed (44/0) is en/ru evidence.
RULE_1C_SEED_FREE: dict = {
    "config": None,
    "n": 0,
    "fm": 0,
    "wilson_upper": 0.0,
    "source": "seed-free — a per-script (Han) rule 1c carries no en/ru seed (R-104-5)",
}

#: L12 TP-7 (D-1295 (b)): the S45 seed names no model, so a GLOBAL evaluation for a root counts it ONLY when exactly
#: one legacy binding exists and the root is the binding's R. Any other root reads seed-free, and says so.
RULE_1C_SEED_UNBOUND: dict = {
    "config": None,
    "n": 0,
    "fm": 0,
    "wilson_upper": 0.0,
    "source": "seed-free — the S45 seed counts only for the legacy binding's root (L12 TP-7, D-1295 (b))",
}


# ---------------------------------------------------------------------------
# rule 1c's POOL takes the ROOT (L12 TP-1 / TP-2; R-146-23)
# ---------------------------------------------------------------------------
class RootChoice(enum.Enum):
    """Which root an evaluation is for, when the caller does not hand it one root string (TP-2)."""

    #: The root of the NEWEST serve attestation under the evaluation's sha (one readable root, else none). The ONLY
    #: choice ``final=True`` accepts: the record writers make no engine read.
    NEWEST_ATTESTED = "newest_attested"
    #: Today's model-less reading (today's SQL, the seed included). ONLY a PERMITTED development run (R-146-24, TP-4)
    #: passes it, and ``final=True`` refuses it. A grep test pins its one src call site outside this module.
    NOT_ASKED = "not_asked"


ROOT_NEWEST_ATTESTED = RootChoice.NEWEST_ATTESTED
ROOT_NOT_ASKED = RootChoice.NOT_ASKED

#: The serve-attestation action and the unreadable reading, as LITERALS in this module (a partial-index predicate must
#: be provable, and qa.py imports nothing from campaign.py); a test pins both equal to campaign's constants.
_SERVE_SCREENED_ACTION = "adjudication.serve_screened"
_SERVE_ROOT_UNREADABLE = "<unreadable>"

#: The pool-row classes (TP-1). A row of an UNATTRIBUTED class has no known model, so its false merge is CHARGED to
#: every root (L12-M1, D-1305 (1)); an OTHER_ROOT row is another model's and is excluded and recorded.
CLASS_OWN = "own"
CLASS_OTHER_ROOT = "other_root"
CLASS_NO_DECISION = "no_decision"
CLASS_NO_ATTESTATION = "no_attestation"
CLASS_ATTESTATION_SHA_MISMATCH = "attestation_sha_mismatch"
CLASS_MULTI_ROOT = "multi_root"
CLASS_DECISION_SHA_MISMATCH = "decision_sha_mismatch"
UNATTRIBUTED_CLASSES: tuple[str, ...] = (
    CLASS_NO_DECISION,
    CLASS_NO_ATTESTATION,
    CLASS_ATTESTATION_SHA_MISMATCH,
    CLASS_MULTI_ROOT,
)

#: The head every rule-1c pool SQL starts with; the join replaces it (refusing a no-op, as the other derives do).
_POOL_HEAD = "SELECT al.id, al.ref FROM km.audit_log al\n"
#: TP-1 rules 1-2 as ONE statement: per pool verdict, the NEWEST merge decision of its item BELOW it (0034's
#: decision-item index), then the NEWEST serve attestation of that decision's campaign BELOW the decision (0076).
#: Both lookups are bounded above by an audit id on an append-only table: the join is deterministic for ever.
_POOL_JOINED_HEAD = f"""SELECT al.id, al.ref,
       d.id AS d_id, d.ref->>'config_sha' AS d_sha,
       a.id AS a_id, a.ref->>'config_sha' AS a_sha, a.ref->'roots' AS a_roots,
       a.ref->>'campaign_id' AS a_campaign
  FROM km.audit_log al
  LEFT JOIN LATERAL (
        SELECT x.id, x.ref FROM km.audit_log x
         WHERE x.action = '{DECISION_AUDIT_ACTION}'
           AND x.ref->>'item_id' = al.ref->>'item_id'
           AND x.ref->>'action' = 'merge'
           AND x.id < al.id
         ORDER BY x.id DESC LIMIT 1) d ON true
  LEFT JOIN LATERAL (
        SELECT y.id, y.ref FROM km.audit_log y
         WHERE y.action = '{_SERVE_SCREENED_ACTION}'
           AND y.ref->>'campaign_id' = d.ref->>'campaign_id'
           AND y.id < d.id
         ORDER BY y.id DESC LIMIT 1) a ON true
"""


def _derive_joined_pool_sql(pool_sql: str) -> str:
    """The pool SQL with TP-1's join — or REFUSE: a replace that matched nothing would read an unjoined pool, and
    every row would then be charged as unattributed (fail-closed, but silently wrong)."""
    if pool_sql.count(_POOL_HEAD) != 1:
        raise RuntimeError(
            "cannot derive the joined rule-1c pool: the pool SQL head is not found exactly once"
        )
    return pool_sql.replace(_POOL_HEAD, _POOL_JOINED_HEAD)


#: The certified (en/ru) pool and the per-script pool, each with the join.
_RULE_1C_JOINED_POOL_SQL = _derive_joined_pool_sql(_RULE_1C_POOL_SQL)
_RULE_1C_JOINED_SCRIPT_POOL_SQL = _derive_joined_pool_sql(_RULE_1C_SCRIPT_POOL_SQL)

#: TP-2: the NEWEST attestation under a sha (literal action; 0076).
_NEWEST_ATTESTATION_SQL = (
    f"SELECT id, ref FROM km.audit_log WHERE action = '{_SERVE_SCREENED_ACTION}'"
    " AND ref->>'config_sha' = :sha ORDER BY id DESC LIMIT 1"
)


def one_readable_root(roots) -> str | None:
    """TP-1 rule 4: the ONE distinct value of an attestation's ``roots`` when every endpoint's value is a readable root
    (non-empty, not the unreadable reading); else ``None``. Pure."""
    if not isinstance(roots, dict) or not roots:
        return None
    vals = {v if isinstance(v, str) else "" for v in roots.values()}
    if len(vals) != 1:
        return None
    (v,) = tuple(vals)
    return v if v and v != _SERVE_ROOT_UNREADABLE else None


def classify_pool_row(row, eval_sha: str) -> tuple[str, str | None]:
    """``(class, root)`` of one JOINED pool row by TP-1 rules 1-5. Pure.

    ``root`` is what rules 1-4 give (``None`` when they give none). Rule 5 is applied LAST and OVERRIDES the class
    whatever rules 2-4 gave: a merge whose decision sha is not the evaluation's is ``decision_sha_mismatch`` — never
    toward any root's n; its root (possibly ``None``) only says whom its false merge is charged to.
    """
    if row["d_id"] is None:
        return CLASS_NO_DECISION, None
    if row["a_id"] is None:
        cls, root = CLASS_NO_ATTESTATION, None
    elif (row["a_sha"] or "") != (row["d_sha"] or ""):
        cls, root = CLASS_ATTESTATION_SHA_MISMATCH, None
    else:
        root = one_readable_root(row["a_roots"])
        cls = "joined" if root is not None else CLASS_MULTI_ROOT
    if (row["d_sha"] or "") != eval_sha:
        return CLASS_DECISION_SHA_MISMATCH, root
    return cls, root


def _is_false_merge(ref: dict) -> bool:
    """The pool's existing false-merge test (D-IMPL-195): disagree on a claim-bearing pair."""
    return ref.get("verdict") == "disagree" and int(ref.get("combined_claims") or 0) > 0


@dataclass
class PoolAttribution:
    """One pool read split for ONE root X (TP-1 classes; L12-M1 arithmetic inputs)."""

    own: list = field(default_factory=list)
    charged: list = field(default_factory=list)
    excluded: dict[str, int] = field(default_factory=dict)
    excluded_fm: dict[str, int] = field(default_factory=dict)
    unattributed_fm_charged: dict[str, dict] = field(default_factory=dict)


def attribute_pool(rows, *, eval_sha: str, root: str | None) -> PoolAttribution:
    """Split joined pool rows for an evaluation FOR ``root`` (``None`` = for no model). Pure.

    OWN: rules 1-5 pass and the row's root is X. OTHER_ROOT (excluded, its false merges recorded): rules 1-5 pass and
    the root is another, or a decision-sha mismatch whose rules 1-4 give another root. CHARGED TO X: every
    UNATTRIBUTED row (no decision / no attestation / attestation-sha mismatch / multi-root, and a decision-sha
    mismatch with no root — charged to EVERY root, D-1308), plus a decision-sha mismatch whose rules 1-4 give X.
    """
    out = PoolAttribution()
    for r in rows:
        cls, row_root = classify_pool_row(r, eval_sha)
        if cls == "joined" and root is not None and row_root == root:
            out.own.append(r)
            continue
        label = CLASS_OTHER_ROOT if cls == "joined" else cls
        out.excluded[label] = out.excluded.get(label, 0) + 1
        fm = _is_false_merge(r["ref"] or {})
        charged = cls in UNATTRIBUTED_CLASSES or (
            cls == CLASS_DECISION_SHA_MISMATCH and (row_root is None or row_root == root)
        )
        if charged:
            out.charged.append(r)
            if fm:
                slot = out.unattributed_fm_charged.setdefault(label, {"fm": 0, "verdict_ids": []})
                slot["fm"] += 1
                if len(slot["verdict_ids"]) < 20:
                    slot["verdict_ids"].append(int(r["id"]))
        elif fm:
            out.excluded_fm[CLASS_OTHER_ROOT] = out.excluded_fm.get(CLASS_OTHER_ROOT, 0) + 1
    return out


def attested_root_for_evaluation(conn, config_sha: str) -> tuple[str | None, dict | None]:
    """TP-2 ``ROOT_NEWEST_ATTESTED``: ``(root, basis)`` of the newest serve attestation under ``config_sha``.

    ``root`` is ``None`` when there is no attestation, or when it does not name ONE readable root (rule 4); ``basis``
    names the attestation read (``None`` when there is none). No engine read.
    """
    row = conn.execute(text(_NEWEST_ATTESTATION_SQL), {"sha": config_sha}).one_or_none()
    if row is None:
        return None, None
    ref = dict(row[1] or {})
    basis = {"attestation_audit_id": int(row[0]), "campaign_id": ref.get("campaign_id")}
    return one_readable_root(ref.get("roots")), basis


# ------------------------------------------------------------------ L12 TP-5: THE BINDING ACT (cert-bind)
#: The ROOT-LESS records of the two record actions (``root`` key ABSENT), oldest first. Literal actions (0076).
_ROOTLESS_RECORDS_SQL = f"""
SELECT id, action, ref FROM km.audit_log
 WHERE action IN ('{RULE_1C_AUDIT_ACTION}', '{RULE_1C_SCRIPT_AUDIT_ACTION}')
   AND NOT (ref ? 'root')
 ORDER BY id
"""

#: Every serve attestation, newest first, capped — INFORMATION for the dry-run only (never an input to R: a permitted
#: run's attestation names another root and must not block the binding, TP-5 "WHY NOT").
_ATTESTATIONS_LISTED = 50
_ALL_ATTESTATIONS_SQL = (
    f"SELECT id, ref FROM km.audit_log WHERE action = '{_SERVE_SCREENED_ACTION}'"
    f" ORDER BY id DESC LIMIT {_ATTESTATIONS_LISTED + 1}"
)

#: One binding act at a time (the plan is re-computed under it, then the one INSERT).
_LEGACY_BINDING_LOCK_SQL = (
    f"SELECT pg_advisory_xact_lock(hashtext('{LEGACY_ROOT_BINDING_AUDIT_ACTION}'))"
)


class LegacyBindingRefused(RuntimeError):
    """The binding act writes nothing: a refusal of TP-5 (i)-(iv), an existing binding, or a missing actor/reason."""


@dataclass(frozen=True)
class BindingSource:
    """One ROOT-LESS record as TP-5 reads it."""

    record_id: int
    action: str
    state: str
    kind: str  # "sat" | "carried" | "not_pass"
    root: str | None = None
    reread: int | None = None
    expected: int | None = None
    seed_n: int = 0
    n: int | None = None
    attestation_ids: tuple[int, ...] = ()
    unjoined_ids: tuple[int, ...] = ()
    carry_source: str | None = None
    failures: tuple[str, ...] = ()


@dataclass(frozen=True)
class BindingPlan:
    """TP-5's computation. ``outcome``: ``bind`` | ``refused`` | ``nothing_to_bind`` | ``already_bound``."""

    outcome: str
    through_audit_id: int | None = None
    root: str | None = None
    rootless_ids: tuple[int, ...] = ()
    sources: tuple[BindingSource, ...] = ()
    failures: tuple[str, ...] = ()
    attestations: tuple[tuple[int, str | None], ...] = ()
    attestations_more: bool = False
    existing: LegacyBinding = field(default_factory=lambda: LegacyBinding(kind="none"))
    why_nothing: str = ""

    @property
    def bound_record_ids(self) -> tuple[int, ...]:
        """Every ROOT-LESS record at or below N — what the binding makes count for R (TP-2's reader rule)."""
        return tuple(
            i for i in self.rootless_ids if self.through_audit_id and i <= self.through_audit_id
        )

    @property
    def attestation_ids(self) -> tuple[int, ...]:
        return tuple(sorted({a for s in self.sources for a in s.attestation_ids}))

    def as_dict(self) -> dict:
        return {
            "outcome": self.outcome,
            "through_audit_id": self.through_audit_id,
            "root": self.root,
            "rootless_ids": list(self.rootless_ids),
            "bound_record_ids": list(self.bound_record_ids),
            "attestation_ids": list(self.attestation_ids),
            "sources": [asdict(s) for s in self.sources],
            "failures": list(self.failures),
            "attestations_listed": [{"id": i, "root": r} for i, r in self.attestations],
            "attestations_more": self.attestations_more,
            "existing_binding": {"kind": self.existing.kind, "ids": list(self.existing.ids)},
            "why_nothing": self.why_nothing,
        }

    def lines(self) -> list[str]:
        out: list[str] = []
        if self.existing.kind != "none":
            out.append(
                f"a legacy binding already exists ({self.existing.kind}, ids {list(self.existing.ids)}): a second "
                "binding is never written (D-1305 (5))"
            )
        if not self.rootless_ids:
            out.append("no ROOT-LESS rule-1c record: nothing to bind")
            return out
        out.append(f"ROOT-LESS records: {list(self.rootless_ids)}; N = {self.through_audit_id}")
        for s in self.sources:
            if s.kind == "not_pass":
                out.append(
                    f"  record {s.record_id}: state {s.state} — adds no source, does not block"
                )
            elif s.kind == "carried":
                out.append(
                    f"  record {s.record_id}: CARRIED PASS from {s.carry_source} — bound by its registered source's "
                    f"root alone (iv): {s.root or 'NONE'}"
                )
            else:
                out.append(
                    f"  record {s.record_id}: PASS n={s.n} seed {s.seed_n} -> re-read {s.reread} (want {s.expected}); "
                    f"root {s.root or 'NONE'}; attestations {list(s.attestation_ids)}; unjoined verdict ids (first "
                    f"20) {list(s.unjoined_ids[:20])}"
                )
        out.append(f"attestations read: {list(self.attestation_ids)}")
        listed = ", ".join(f"{i}={r or 'unreadable/multi'}" for i, r in self.attestations)
        out.append(
            f"every attestation (information, newest first{'; more not listed' if self.attestations_more else ''}): "
            f"{listed or 'none'}"
        )
        if self.outcome == "nothing_to_bind":
            out.append(f"nothing to bind — {self.why_nothing}")
        elif self.failures:
            out.append("REFUSED — " + "; ".join(self.failures))
        if self.root and not self.failures:
            out.append(f"N = {self.through_audit_id}, R = {self.root}")
        return out


def _binding_source(conn, rid: int, action: str, ref: dict) -> BindingSource:
    """TP-5 for ONE ROOT-LESS record. Reads attestations and pool rows only — never certified_root or a constant."""
    state = str(ref.get("state") or "").upper()
    if state != "PASS":
        return BindingSource(record_id=rid, action=action, state=state, kind="not_pass")
    if ref.get("carried"):
        sid = str((ref.get("carried_from") or {}).get("source_id") or "")
        src = RULE_1C_CARRY_SOURCES.get(sid) or {}
        root = src.get("root")
        ok = isinstance(root, str) and bool(root)
        return BindingSource(
            record_id=rid,
            action=action,
            state=state,
            kind="carried",
            root=root if ok else None,
            carry_source=sid or None,
            failures=()
            if ok
            else (f"{rid}: (iv) the carried PASS names source {sid!r}, which registers no root",),
        )
    sha = str(ref.get("config_sha") or "")
    script = str(ref.get("script") or "") if action == RULE_1C_SCRIPT_AUDIT_ACTION else ""
    seed = ref.get("seed")
    seed_n = int(seed.get("n") or 0) if isinstance(seed, dict) else 0
    n = int(ref.get("n") or 0)
    fails: list[str] = []
    if not sha:
        fails.append(f"{rid}: the record names no config_sha — its pool cannot be re-read")
        return BindingSource(
            record_id=rid,
            action=action,
            state=state,
            kind="sat",
            n=n,
            seed_n=seed_n,
            failures=tuple(fails),
        )
    base = _RULE_1C_JOINED_SCRIPT_POOL_SQL if script else _RULE_1C_JOINED_POOL_SQL
    sql = f"SELECT * FROM ({base}) p WHERE p.id < :below ORDER BY p.id"
    params: dict = {"sha": sha, "below": rid}
    if script:
        params["script"] = script
    rows = conn.execute(text(sql), params).mappings().all()
    roots: set[str] = set()
    bad: list[int] = []
    atts: set[int] = set()
    for r in rows:
        cls, root = classify_pool_row(r, sha)
        if cls == "joined" and root:
            roots.add(root)
            atts.add(int(r["a_id"]))
        else:
            bad.append(int(r["id"]))
    want = n - seed_n
    if bad:
        fails.append(f"{rid}: (i) {len(bad)} counted row(s) have no root (verdict ids {bad[:20]})")
    if len(roots) > 1:
        fails.append(f"{rid}: (ii) {len(roots)} roots")
    if len(rows) != want:
        fails.append(f"{rid}: (iii) re-read {len(rows)} != n - seed {want}")
    return BindingSource(
        record_id=rid,
        action=action,
        state=state,
        kind="sat",
        root=next(iter(roots)) if len(roots) == 1 else None,
        reread=len(rows),
        expected=want,
        seed_n=seed_n,
        n=n,
        attestation_ids=tuple(sorted(atts)),
        unjoined_ids=tuple(bad),
        failures=tuple(fails),
    )


def plan_legacy_binding(conn) -> BindingPlan:
    """TP-5: ``(N, R)`` of the one-time legacy binding, or why there is none. READ-ONLY; no engine read; R comes from
    ATTESTATIONS (sat PASS records) and registered carry sources (carried PASS records) ONLY — never from
    ``[adjudication].certified_root``, ``campaign.DEFAULT_CERTIFIED_ROOT`` or ``canary.CERTIFIED_CANARY_BASELINE``
    (T-M2d)."""
    existing = read_legacy_binding(conn)
    rec_rows = conn.execute(text(_ROOTLESS_RECORDS_SQL)).all()
    att_rows = conn.execute(text(_ALL_ATTESTATIONS_SQL)).all()
    listed = tuple(
        (int(i), one_readable_root(dict(r or {}).get("roots")))
        for i, r in att_rows[:_ATTESTATIONS_LISTED]
    )
    more = len(att_rows) > _ATTESTATIONS_LISTED
    rootless = tuple(int(r[0]) for r in rec_rows)
    common = {"existing": existing, "attestations": listed, "attestations_more": more}
    if not rootless:
        return BindingPlan(outcome="nothing_to_bind", why_nothing="no ROOT-LESS record", **common)
    n_through = max(rootless)
    sources = tuple(_binding_source(conn, int(i), str(a), dict(r or {})) for i, a, r in rec_rows)
    failures = [f for s in sources for f in s.failures]
    passes = [s for s in sources if s.kind != "not_pass"]
    roots = {s.root for s in passes if s.root}
    if len(roots) > 1:
        by_root = {r: [s.record_id for s in passes if s.root == r] for r in sorted(roots)}
        failures.append(f"records disagree: {len(roots)} roots, record ids by root {by_root}")
    kw = {"through_audit_id": n_through, "rootless_ids": rootless, "sources": sources, **common}
    if not passes:
        return BindingPlan(
            outcome="nothing_to_bind",
            why_nothing="no ROOT-LESS PASS (a record that is not a PASS needs no model)",
            **kw,
        )
    root = next(iter(roots)) if len(roots) == 1 and not failures else None
    if existing.kind != "none":
        return BindingPlan(outcome="already_bound", root=root, failures=tuple(failures), **kw)
    if failures or root is None:
        return BindingPlan(outcome="refused", failures=tuple(failures or ["no root"]), **kw)
    return BindingPlan(outcome="bind", root=root, **kw)


def write_legacy_binding(conn, *, actor: str, reason: str) -> tuple[BindingPlan, int | None]:
    """THE binding act (TP-5): in the CALLER's transaction, under an advisory transaction lock, the plan re-computed,
    ONE INSERT, the row read back. ``(plan, audit id)``; ``(plan, None)`` when there is nothing to bind. Raises
    :class:`LegacyBindingRefused` (nothing written) on a refusal or an existing binding."""
    if not (actor or "").strip() or not (reason or "").strip():
        raise LegacyBindingRefused("the binding act needs an actor and a reason")
    conn.execute(text(_LEGACY_BINDING_LOCK_SQL))
    plan = plan_legacy_binding(conn)
    if plan.outcome == "nothing_to_bind":
        return plan, None
    if plan.outcome == "already_bound":
        raise LegacyBindingRefused(
            f"a legacy binding already exists (ids {list(plan.existing.ids)}): a second binding is never written"
        )
    if plan.outcome != "bind" or not plan.root or plan.through_audit_id is None:
        raise LegacyBindingRefused("REFUSED — " + "; ".join(plan.failures))
    ref = {
        "through_audit_id": plan.through_audit_id,
        "root": plan.root,
        "bound_record_ids": list(plan.bound_record_ids),
        "attestation_ids": list(plan.attestation_ids),
        "reread_counts": {str(s.record_id): s.reread for s in plan.sources if s.kind == "sat"},
        "carry_sources": {
            str(s.record_id): s.carry_source for s in plan.sources if s.kind == "carried"
        },
        "actor": actor,
        "reason": reason,
        "ruling": "R-146-23",
    }
    new_id = int(
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"
            ),
            {"a": actor, "ac": LEGACY_ROOT_BINDING_AUDIT_ACTION, "r": json.dumps(ref)},
        ).scalar_one()
    )
    back = read_legacy_binding(conn)
    if not (
        back.kind == "one"
        and back.audit_id == new_id
        and back.root == plan.root
        and back.through_audit_id == plan.through_audit_id
    ):
        raise RuntimeError(f"the binding row {new_id} did not read back as the one binding: {back}")
    for i, a, r in conn.execute(text(_ROOTLESS_RECORDS_SQL)).all():
        if (
            int(i) <= plan.through_audit_id
            and record_root(dict(r or {}), int(i), back) != plan.root
        ):
            raise RuntimeError(f"record {i} ({a}) does not count for {plan.root} after the binding")
    return plan, new_id


@dataclass
class Rule1cResult:
    """One reading of rule 1c. ``SHORT`` is NOT a verdict — it is "not enough evidence yet"."""

    state: str = "SHORT"  # SHORT | PASS | FAIL
    n: int = 0
    fm: int = 0
    upper: float = 0.0
    seed: dict = field(default_factory=lambda: dict(RULE_1C_SEED))
    top_up_needed: int = 0
    final_rate: float | None = None
    pool_target: int = DEFAULT_POOL_TARGET
    wilson_max: float = DEFAULT_WILSON_MAX
    config_sha: str = ""
    audit_id: int | None = None
    false_merge_item_ids: list[str] = field(default_factory=list)
    #: The REPORT-ONLY companions to the gating verdict (owner ruling R-D5, session 81;
    #: OI-365/366/367). Empty unless ``evaluate_rule_1c(detail=True)`` computed them —
    #: absent means "not computed", never "zero".
    readings: dict = field(default_factory=dict)
    #: W8-5 lane Z: the script of a PER-SCRIPT reading (``"han"``), or ``""`` for the
    #: certified en/ru reading.
    script: str = ""
    # -- L12 CERT-BIND (TP-1 / TP-2; R-146-23) ------------------------------------------------------
    #: The root this reading is FOR (``None`` = for no model). Meaningless when ``root_asked`` is False.
    root: str | None = None
    #: False only for ``ROOT_NOT_ASKED`` (a permitted development run, R-146-24): today's model-less arithmetic.
    root_asked: bool = True
    #: How the root was chosen: ``"given"`` | ``"newest_attested"`` | ``"not_asked"``.
    root_choice: str = "given"
    #: For ``newest_attested``: the attestation read (audit id, campaign id), or ``None``.
    root_basis: dict | None = None
    #: Pool rows NOT counted for this root, by class (TP-1); ``excluded_fm`` = the OTHER_ROOT false merges (recorded
    #: and printed, never counted); ``unattributed_fm_charged`` = the false merges of unknown model CHARGED to this
    #: root, by class, with their verdict audit ids (at most 20 per class) — L12-M1.
    excluded: dict = field(default_factory=dict)
    excluded_fm: dict = field(default_factory=dict)
    unattributed_fm_charged: dict = field(default_factory=dict)
    #: The Wilson denominator: ``n`` plus every CHARGED false merge (each enters numerator AND denominator, so
    #: k <= n always). Equals ``n`` when nothing is charged. ``None`` = not computed (a hand-built result).
    wilson_n: int | None = None
    #: Set when rule (c) decided FAIL: today's model-less arithmetic over own + charged rows.
    today_arithmetic: dict | None = None
    #: ``final=True`` only: the record this one outvotes, ``{"audit_id", "state"}``, or ``None`` (no earlier record).
    supersedes: dict | None = None

    @property
    def label(self) -> str:
        return f"Rule 1c [{self.script}]" if self.script else "Rule 1c"

    @property
    def charged_fm(self) -> int:
        return sum(int(v.get("fm") or 0) for v in (self.unattributed_fm_charged or {}).values())

    def root_choice_arg(self):
        """The ``root`` argument that reproduces this reading's choice (the post-run draw re-passes it)."""
        if not self.root_asked:
            return ROOT_NOT_ASKED
        return self.root

    def root_phrase(self) -> str:
        """``evaluated for <root>`` / ``evaluated for NO model`` / ``model not asked``."""
        if not self.root_asked:
            return "model not asked (permitted development run, R-146-24)"
        return f"evaluated for {self.root}" if self.root else "evaluated for NO model"

    def cert_bind_lines(self) -> list[str]:
        """The L12 lines printed after the verdict (TP-2): the root, what was excluded and what was charged."""
        if not self.root_asked:
            return [
                f"  {self.root_phrase()} — today's model-less arithmetic, nothing excluded or charged"
            ]
        exc = ", ".join(f"{k} {v}" for k, v in sorted(self.excluded.items())) or "none"
        chg = (
            ", ".join(
                f"{k} {v.get('fm')} (verdict ids {v.get('verdict_ids')})"
                for k, v in sorted(self.unattributed_fm_charged.items())
            )
            or "none"
        )
        ofm = int(self.excluded_fm.get(CLASS_OTHER_ROOT) or 0)
        lines = [
            f"  {self.root_phrase()}; excluded: {exc}; other-root false merges (recorded, not counted): {ofm}; "
            f"charged false merges of unknown model: {chg}",
        ]
        if self.root:
            lines.append("  this reading counts for that model only (R-146-23)")
        if self.today_arithmetic:
            ta = self.today_arithmetic
            lines.append(
                f"  FAIL by today's model-less arithmetic over own + charged rows: n={ta['n']} fm={ta['fm']} "
                f"upper={ta['wilson_upper']:.4f} > {self.wilson_max} (L12-M1 (c))"
            )
        return lines

    # -- OI-718: the seed is never rendered as measured evidence ---------------------------------
    @property
    def seed_n(self) -> int:
        return int(self.seed.get("n") or 0)

    @property
    def measured_n(self) -> int:
        """Verdict rows read from THIS store's pool — ``n`` minus the carried-in seed (rendering only)."""
        return max(0, self.n - self.seed_n)

    def seed_origin(self) -> str:
        """``f8-attempt2, session 45`` — the seed's config and the session its scorecard path names."""
        m = re.search(r"session-(\d+)", str(self.seed.get("source") or ""))
        return f"{self.seed.get('config') or '?'}" + (f", session {m.group(1)}" if m else "")

    def seed_is_foreign(self) -> bool:
        """The seed pools with the CERTIFIED configuration (D-IMPL-199(b)); a live sha that is not it reads a seed
        from a different configuration. Rendering only — the pool arithmetic is unchanged."""
        from km.claims.adjudication.certified import CERTIFIED_CONFIG_SHA

        return bool(self.seed_n and self.config_sha and self.config_sha != CERTIFIED_CONFIG_SHA)

    def _foreign_seed_note(self) -> str:
        return (
            " ⚠ the seed was certified under a different configuration than the live sha — it is not "
            "evidence for it"
            if self.seed_is_foreign()
            else ""
        )

    def short_status_detail(self) -> str:
        """The ``km status`` SHORT detail (OI-718): measured and seed counted SEPARATELY; an empty pool names no
        campaign (there is none to top up)."""
        seed = f"+{self.seed_n} seed from {self.seed_origin()}" if self.seed_n else "seed-free"
        if not self.measured_n:
            return (
                f"SHORT n=0 measured ({seed}) of {self.pool_target}, fm={self.fm} — NOT a verdict; no QA "
                "verdict is recorded under this configuration"
                + (" (the seed alone is not a measured pool)" if self.seed_n else "")
                + " — nothing to top up; a pool starts at a campaign's first QA draw"
                + self._foreign_seed_note()
            )
        split = (
            f"{self.measured_n} measured + {self.seed_n} seed from {self.seed_origin()}"
            if self.seed_n
            else f"{self.measured_n} measured, seed-free"
        )
        return (
            f"SHORT n={self.n}/{self.pool_target} ({split}) fm={self.fm} — NOT a verdict; top up with "
            f"km adjudicate qa-draw --campaign <id> --top-up ({self.top_up_needed} more merges)"
            + self._foreign_seed_note()
        )

    def live_pool_phrase(self) -> str:
        """``n=0 measured (+44 seed)`` / ``n=60 (16 measured + 44 seed) fm=0`` — the live pool as the CARRIED row
        names it (OI-718 fold, controller-approved MINOR-1): the seed is never shown as the live pool."""
        if not self.seed_n:
            return f"n={self.n} fm={self.fm}"
        if not self.measured_n:
            return f"n=0 measured (+{self.seed_n} seed)"
        return f"n={self.n} ({self.measured_n} measured + {self.seed_n} seed) fm={self.fm}"

    def evidence(self) -> dict:
        return (
            {
                # ``state``, NOT ``verdict``. W1's ``rule_1c_passed`` reads this key, and
                # ``verdict`` is already this plane's word for a model's merge/reject/abstain
                # answer — every ``adjudication_qa.verdict`` ref uses it that way. Emitting a
                # ``verdict`` twin "so either spelling works" is exactly the collision
                # ``rule_1c_passed``'s docstring exists to prevent.
                "state": self.state,
                "n": self.n,
                "fm": self.fm,
                "wilson_upper": round(self.upper, 4),
                "wilson_z": WILSON_Z,
                "wilson_max": self.wilson_max,
                "pool_target": self.pool_target,
                "seed": dict(self.seed),
                "config_sha": self.config_sha,
                "final_rate": self.final_rate,
                "false_merges": self.false_merge_item_ids[:20],
                "rule": "D-IMPL-195 rule 1c: Wilson(z=1.96) upper <= 5% at n >= 150 pooled "
                "nonsignal confident merges",
                # L12 (TP-2; R-146-23): `root` is ALWAYS present on a new record (a string, or null = this record
                # counts for NO model). ROOT-LESS means the key is ABSENT — only records written before L12.
                "root": self.root if self.root_asked else None,
                "root_choice": self.root_choice,
                "root_basis": self.root_basis,
                "excluded": dict(self.excluded),
                "excluded_fm": dict(self.excluded_fm),
                "unattributed_fm_charged": dict(self.unattributed_fm_charged),
                "wilson_n": self.wilson_n if self.wilson_n is not None else self.n,
                "cert_bind": "L12 TP-1: pooled for ONE root; unattributed false merges charged (L12-M1)",
            }
            | ({"today_arithmetic": self.today_arithmetic} if self.today_arithmetic else {})
            | ({"readings": self.readings} if self.readings else {})
            | ({"script": self.script} if self.script else {"scope": _scope_label()})
        )

    def reading_lines(self) -> list[str]:
        """The three REPORT-ONLY companions, rendered beside the verdict (R-D5).

        Every one of them answers a question the pooled number does not, and none of them
        moves a bar:

        * **loser-claim-bearing** (OI-366) — the certified reading counts a false merge when
          EITHER side carried claims (``combined_claims > 0``). Both E-final FMs folded a
          loser with ZERO claims (empty-provisional-shell absorption, 96/110 of the merge
          arm), so under the retired ``loser_claim_count >= 1`` reading the rate is 0. Which
          of the two a reader means is not obvious from a single number, so both are stated.
        * **seed-free** (OI-365) — the certificate POOLS the 44-item S45 seed with this
          substrate's rows (D-IMPL-199(b)). The E-final-only rate is the honest answer to
          "what did this corpus show", and it is materially different (2/106 → 0.0662).
        * **per tier** (OI-367) — live rows only; the seed carries no tier field.
        """
        r = self.readings
        if not r:
            return []
        lc, sf, tiers = r["loser_claim_bearing"], r["seed_free"], r["per_tier"]["tiers"]
        per_tier = " / ".join(f"{v['n']} {t} (fm {v['fm']})" for t, v in sorted(tiers.items()))
        return [
            "  REPORT-ONLY companions (never gating):",
            f"    loser-claim-bearing fm={lc['fm']}/{lc['n']} upper {lc['wilson_upper']:.4f} "
            "(OI-366: the loser folded claims, not merely either side)",
            f"    seed-free           fm={sf['fm']}/{sf['n']} upper {sf['wilson_upper']:.4f} "
            f"(OI-365: this substrate alone, the {self.seed['fm']}/{self.seed['n']} seed removed)",
            f"    per tier            {per_tier or '(no live rows)'} "
            "(OI-367: live rows only — the seed carries no tier)",
        ]

    def status_lines(self) -> list[str]:
        """What the operator reads. §3.5 item 4 requires the FAIL next-step VERBATIM.

        The verdict comes FIRST and unchanged; the R-D5 companions follow it, and only when
        a caller asked for them. Putting them above the verdict — or letting one of them
        alter its wording — is exactly how a report-only number starts being read as a bar.
        """
        if self.state == "SHORT" and not self.measured_n:
            # OI-718: the seed alone is not a measured pool, and there is no campaign to top up.
            seed = f"+{self.seed_n} seed from {self.seed_origin()}" if self.seed_n else "seed-free"
            lines = [
                f"{self.label}: SHORT n=0 measured ({seed}) of {self.pool_target} fm={self.fm} "
                f"— NOT a verdict.{self._foreign_seed_note()}",
                "  no QA verdict is recorded under this configuration"
                + (" (the seed alone is not a measured pool)" if self.seed_n else "")
                + " — nothing to top up; a pool starts at a campaign's first QA draw",
            ]
        elif self.state == "SHORT":
            split = (
                f"{self.measured_n} measured + seed {self.seed['fm']}/{self.seed_n} "
                f"from {self.seed_origin()}"
                if self.seed_n
                else f"{self.measured_n} measured, seed-free"
            )
            lines = [
                f"{self.label}: SHORT n={self.n}/{self.pool_target} fm={self.fm} ({split}) "
                f"— NOT a verdict.{self._foreign_seed_note()}",
                "  top up with: km adjudicate qa-draw --campaign <id> --top-up  "
                f"({self.top_up_needed} more merges)",
            ]
        elif self.state == "PASS":
            lines = [
                f"{self.label}: PASS n={self.n} fm={self.fm} Wilson upper "
                f"{self.upper:.4f} <= {self.wilson_max} — this is the stage-2 certificate.",
                "  the standing stage's rule-1c hold is lifted (ruling 10); enabling any "
                "timer remains the owner's act",
            ]
        else:
            # L12-M1: a CHARGED false merge enters the Wilson denominator too, so the rate is over that n.
            wn = self.wilson_n if self.wilson_n is not None else self.n
            lines = [
                f"{self.label}: FAIL n={self.n} fm={self.fm} Wilson upper {self.upper:.4f} > "
                f"{self.wilson_max}; final rate {self.fm}/{wn}.",
                '  NEXT STEP: halt = `km adjudicate gate --dark --reason "rule 1c FAIL"`;',
                "  development substrate => `deploy/reset-dev.sh`; investigate with the final rate.",  # noqa: E501
                "  NOTHING is reverted automatically (ruling 2). Production posture: the manual",
                "  `km adjudicate revert --campaign <id>`.",
            ]
        if self.wilson_n is not None:
            # L12 (TP-2): computed by evaluate_rule_1c — say which model the reading is for, what it excluded
            # and what it charged. A hand-built result (wilson_n None) renders exactly as before.
            lines = lines + self.cert_bind_lines()
        return lines + self.reading_lines()


def _supplementary_readings(conn, rows, res: Rule1cResult) -> dict:
    """The three R-D5 companions, computed from the pool rows the verdict already read.

    **Denominators are stated, not assumed.** The loser-claim-bearing reading keeps the
    POOLED denominator and re-counts fm only — OI-366's worked number is ``0/150``, i.e.
    the same 150 — because the question it answers is "of the merges rule 1c judged, how
    many folded a claim-bearing loser?", not "how many such merges were there". The
    seed-free reading drops the seed from n AND fm. The tier split covers live rows only:
    the S45 seed has no tier field, and inventing one for it would be a fabricated
    measurement.
    """
    seed_n, seed_fm = int(res.seed["n"]), int(res.seed["fm"])
    fm_ids = set(res.false_merge_item_ids)
    loser_fm = seed_fm
    tiers: dict[str, dict[str, int]] = {}
    for r in rows:
        ref = r["ref"] or {}
        item_id = str(ref.get("item_id") or "")
        # ONE keyed read per row, answering both remaining questions at once.
        decision = merge_decision_ref(conn, item_id) if item_id else None
        tier = str((decision or {}).get("tier") or "unknown")
        bucket = tiers.setdefault(tier, {"n": 0, "fm": 0})
        bucket["n"] += 1
        if item_id in fm_ids:
            bucket["fm"] += 1
            prior = (decision or {}).get("prior_state") or {}
            if int(prior.get("loser_claim_count") or 0) >= 1:
                loser_fm += 1
    # L12 (TP-1): ``rows`` are the reading's OWN rows. A charged false merge of unknown model (L12-M1) is in
    # ``res.fm`` but in none of ``rows``, so the seed-free count is taken from the rows themselves.
    live_n = len(rows)
    live_fm = sum(1 for r in rows if _is_false_merge(r["ref"] or {}))
    return {
        "pooled_claim_bearing": {
            "n": res.n,
            "fm": res.fm,
            "wilson_upper": round(res.upper, 4),
            "wilson_n": res.wilson_n if res.wilson_n is not None else res.n,
            "charged_fm": res.charged_fm,
            "gating": True,
            "definition": "combined_claims > 0 on the QA verdict ref — EITHER side carried "
            "claims (D-IMPL-195, the certified reading)",
        },
        "loser_claim_bearing": {
            "n": res.n,
            "fm": loser_fm,
            "wilson_upper": round(wilson_upper(loser_fm, res.n), 4),
            "gating": False,
            "definition": "prior_state.loser_claim_count >= 1 on the merge's decision row "
            "(OI-366) — the merge FOLDED claims. Same denominator; fm re-counted. The seed's "
            "fm is carried unchanged (the S45 scorecard records no loser counts).",
        },
        "seed_free": {
            "n": live_n,
            "fm": live_fm,
            "wilson_upper": round(wilson_upper(live_fm, live_n), 4),
            "gating": False,
            "definition": f"this config_sha's rows alone, the {seed_fm}/{seed_n} S45 seed "
            "removed from n AND fm (OI-365). The pooled verdict above is the ruled one "
            "(D-IMPL-199(b)); this says what THIS substrate showed.",
        },
        "per_tier": {
            "tiers": tiers,
            "gating": False,
            "scope": "live rows only — the S45 seed carries no tier field (OI-367). "
            "D-IMPL-195 pre-registers rule 1c as tier-agnostic; this is disclosure, not a bar.",
        },
    }


def evaluate_rule_1c(
    conn,
    *,
    final: bool,
    root: str | RootChoice | None,
    pool_target: int = DEFAULT_POOL_TARGET,
    wilson_max: float = DEFAULT_WILSON_MAX,
    config_sha: str = "",
    actor: str = "system:qa-evaluate",
    detail: bool = False,
    script: str = "",
    supersede_carry: str | None = None,
) -> Rule1cResult:
    """Rule 1c over the seed + this configuration's nonsignal merge verdicts (§3.5 item 2), FOR ONE ROOT (L12).

    ``root`` (L12 TP-2; REQUIRED, keyword-only, no default — a forgotten call site is a type error, never a silent
    model-less count):

    * a root string, or ``None`` (= for no model) — ``final=False`` only: the relying act, ``cert-bind --verify``, the
      display;
    * :data:`ROOT_NEWEST_ATTESTED` — the root of the newest serve attestation under this sha (one readable root, else
      none); the ONLY choice ``final=True`` accepts (the writers make no engine read);
    * :data:`ROOT_NOT_ASKED` — today's model-less reading, for a PERMITTED development run only (R-146-24);
      ``final=True`` refuses it.

    For a root X the pool is TP-1's JOIN: a verdict counts toward X's ``n`` only when its merge's own applying run
    attested X (rules 1-5). Other roots' rows are excluded and counted; a row of UNKNOWN model is CHARGED (L12-M1,
    D-1305 (1)): it never helps reach the target, its false merge enters fm and the Wilson denominator, and the state
    is also FAIL whenever today's model-less arithmetic over own + charged rows fails. The S45 seed counts only for
    the legacy binding's R (TP-7). A reading for no model can never PASS.

    ``final=True`` on the GLOBAL record (no ``script``) REFUSES while the newest record is a CARRIED PASS
    (:func:`carried_rule_1c_guard`, R-136-12 follow-up) unless ``supersede_carry`` names a reason, which is then
    written on the new row as ``supersedes_carry``. Reads and per-script records are never guarded.

    ``script`` (W8-5 lane Z, R-104-5) takes a PER-SCRIPT reading instead: SEED-FREE, over the
    verdicts carrying BOTH ``config_sha`` and ``pair_script = script``, recorded under
    :data:`RULE_1C_SCRIPT_AUDIT_ACTION` — never under the global action the en/ru standing
    stage reads. It REQUIRES an explicit ``config_sha`` (the lifted campaign's): defaulting to
    the certified sha would read a pool no lifted row can be in.

    ``final=False`` is READ-ONLY and is what ``km status`` and ``--top-up`` call.
    ``final=True`` is the ONE evaluation of the sitting (ruling 11) and writes the record.

    ``detail=True`` additionally computes the three REPORT-ONLY companions (owner ruling
    R-D5; OI-365/366/367) — see :meth:`Rule1cResult.reading_lines`, over the reading's OWN rows.
    It costs ONE keyed ``adjudication.decision`` read per own row, which is why it is opt-in and why
    ``km status`` / ``km health`` / the budget reader do not ask for it: they run on every
    invocation and the companions change no decision any of them takes. ``qa-evaluate``
    asks for them, and ``--final`` writes them onto the record under ``readings``.

    ⚠ The GATING arithmetic is untouched by ``detail``. The companions are computed after
    the verdict, from the same rows, and cannot move ``state``, ``n``, ``fm`` or ``upper``.
    """
    if final and root is not ROOT_NEWEST_ATTESTED:
        # FIRST: a refused final writes nothing. The writers have no engine in hand (TP-2, D12-4): the record is
        # for the root its newest applying run attested, never a root a caller names, never "not asked".
        raise ValueError(
            "evaluate_rule_1c(final=True) takes root=ROOT_NEWEST_ATTESTED only (L12 TP-2); "
            f"got {root!r}"
        )
    if root is not None and not isinstance(root, str | RootChoice):
        raise TypeError(
            f"root must be a root string, None or a RootChoice, got {type(root).__name__}"
        )
    # FIRST, before any read: a refused final writes nothing and costs nothing.
    superseded = (
        carried_rule_1c_guard(conn, supersede_carry=supersede_carry)
        if final and not script
        else None
    )
    if script and not config_sha:
        raise ValueError(
            "a per-script rule-1c reading needs its campaign's config_sha — the lifted sha; "
            "the certified default would read a pool no lifted row can be in (R-104-5)"
        )
    if not config_sha:
        from km.claims.adjudication.certified import CERTIFIED_CONFIG_SHA

        config_sha = CERTIFIED_CONFIG_SHA
    if root is ROOT_NOT_ASKED:
        res, own_rows = _evaluate_not_asked(
            conn,
            pool_target=pool_target,
            wilson_max=wilson_max,
            config_sha=config_sha,
            script=script,
        )
    else:
        res, own_rows = _evaluate_for_root(
            conn,
            root=root,
            pool_target=pool_target,
            wilson_max=wilson_max,
            config_sha=config_sha,
            script=script,
        )
    if detail:
        # AFTER the verdict, deliberately: a companion that could reach `state` would stop
        # being report-only the first time someone reordered these two blocks.
        res.readings = _supplementary_readings(conn, own_rows, res)
    if final:
        prior = _newest_record(conn, script=script, config_sha=config_sha)
        res.supersedes = (
            {"audit_id": prior[0], "state": str(prior[1].get("state") or "").upper() or None}
            if prior
            else None
        )
        # RETURNING, not ``SELECT max(id)``: the max is a different question (it answers
        # "the newest rule_1c row", which under concurrency is not necessarily the row we
        # just wrote), and it costs a second scan. ``km.api.deps.audit`` does not return the
        # id, so this path INSERTs directly.
        res.audit_id = int(
            conn.execute(
                text(
                    "INSERT INTO km.audit_log (actor, action, ref)"
                    " VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"
                ),
                {
                    "a": actor,
                    "ac": RULE_1C_SCRIPT_AUDIT_ACTION if script else RULE_1C_AUDIT_ACTION,
                    "r": json.dumps(
                        {
                            **res.evidence(),
                            **({"supersedes_carry": superseded} if superseded else {}),
                        },
                        ensure_ascii=False,
                        default=str,
                    ),
                },
            ).scalar_one()
        )
    return res


def _newest_record(conn, *, script: str, config_sha: str) -> tuple[int, dict] | None:
    """``(audit id, ref)`` of the record a NEW record of this kind outvotes (newest-wins), or ``None``."""
    if script:
        row = conn.execute(
            text(_RULE_1C_SCRIPT_NEWEST_SQL), {"script": script, "sha": config_sha}
        ).one_or_none()
        return (int(row[0]), dict(row[1] or {})) if row is not None else None
    return rule_1c_record(conn)


def _evaluate_not_asked(
    conn, *, pool_target: int, wilson_max: float, config_sha: str, script: str
) -> tuple[Rule1cResult, list]:
    """TODAY's model-less arithmetic, byte for byte (L12 TP-2 ``ROOT_NOT_ASKED``; R-146-24): today's SQL, the seed
    included on the global pool, nothing excluded or charged. A permitted development run's reading only."""
    if script:
        seed = dict(RULE_1C_SEED_FREE)
        rows = (
            conn.execute(text(_RULE_1C_SCRIPT_POOL_SQL), {"sha": config_sha, "script": script})
            .mappings()
            .all()
        )
    else:
        seed = dict(RULE_1C_SEED)
        rows = conn.execute(text(_RULE_1C_POOL_SQL), {"sha": config_sha}).mappings().all()
    res = Rule1cResult(
        n=int(seed["n"]) + len(rows),
        fm=int(seed["fm"]),
        pool_target=pool_target,
        wilson_max=wilson_max,
        config_sha=config_sha,
        seed=seed,
        script=script,
        root=None,
        root_asked=False,
        root_choice=ROOT_NOT_ASKED.value,
    )
    for r in rows:
        ref = r["ref"] or {}
        if _is_false_merge(ref):
            res.fm += 1
            res.false_merge_item_ids.append(str(ref.get("item_id") or ""))
    res.upper = wilson_upper(res.fm, res.n)
    res.wilson_n = res.n
    if res.n < pool_target:
        res.state = "SHORT"
        res.top_up_needed = pool_target - res.n
    elif res.upper <= wilson_max:
        res.state = "PASS"
    else:
        res.state = "FAIL"
        res.final_rate = res.fm / res.n if res.n else None
    return res, list(rows)


def _evaluate_for_root(
    conn,
    *,
    root: str | RootChoice | None,
    pool_target: int,
    wilson_max: float,
    config_sha: str,
    script: str,
) -> tuple[Rule1cResult, list]:
    """The reading FOR ONE ROOT (L12 TP-1 / TP-2 / TP-7 / TP-9; L12-M1 arithmetic (a)-(f)). Returns (result, own rows)."""
    basis: dict | None = None
    if root is ROOT_NEWEST_ATTESTED:
        resolved, basis = attested_root_for_evaluation(conn, config_sha)
        choice = ROOT_NEWEST_ATTESTED.value
    else:
        resolved = root if isinstance(root, str) and root else None
        choice = "given"
    if script:
        seed = dict(RULE_1C_SEED_FREE)
        rows = (
            conn.execute(
                text(_RULE_1C_JOINED_SCRIPT_POOL_SQL), {"sha": config_sha, "script": script}
            )
            .mappings()
            .all()
        )
    else:
        # TP-7 (D-1295 (b)): the seed counts only for the legacy binding's R, with exactly one binding row.
        binding = read_legacy_binding(conn)
        seed = (
            dict(RULE_1C_SEED)
            if resolved is not None and binding.bound and binding.root == resolved
            else dict(RULE_1C_SEED_UNBOUND)
        )
        rows = conn.execute(text(_RULE_1C_JOINED_POOL_SQL), {"sha": config_sha}).mappings().all()
    att = attribute_pool(rows, eval_sha=config_sha, root=resolved)
    res = Rule1cResult(
        pool_target=pool_target,
        wilson_max=wilson_max,
        config_sha=config_sha,
        seed=seed,
        script=script,
        root=resolved,
        root_asked=True,
        root_choice=choice,
        root_basis=basis,
        excluded=dict(att.excluded),
        excluded_fm=dict(att.excluded_fm),
        unattributed_fm_charged=att.unattributed_fm_charged,
    )
    own_fm = int(seed["fm"])
    for r in att.own:
        ref = r["ref"] or {}
        if _is_false_merge(ref):
            own_fm += 1
            res.false_merge_item_ids.append(str(ref.get("item_id") or ""))
    own_n = int(seed["n"]) + len(att.own)
    c_fm = res.charged_fm
    # (a) n FOR THE POOL TARGET = own n only. (b) fm = own fm + charged fm, the Wilson bound over (own fm + c_fm,
    # own n + c_fm): each charged false merge enters numerator AND denominator, so k <= n always.
    res.n = own_n
    res.fm = own_fm + c_fm
    res.wilson_n = own_n + c_fm
    res.upper = wilson_upper(res.fm, res.wilson_n)
    if own_n < pool_target:
        res.state = "SHORT"
        res.top_up_needed = pool_target - own_n
    elif res.upper <= wilson_max:
        res.state = "PASS"
    else:
        res.state = "FAIL"
    # (c) ALSO FAIL whenever TODAY's model-less arithmetic over own + charged rows fails — for every X, none included.
    t_n, t_fm = own_n + len(att.charged), res.fm
    t_upper = wilson_upper(t_fm, t_n)
    if t_n >= pool_target and t_upper > wilson_max and res.state != "FAIL":
        res.state = "FAIL"
        res.top_up_needed = 0
        res.today_arithmetic = {"n": t_n, "fm": t_fm, "wilson_upper": round(t_upper, 4)}
    if resolved is None and res.state == "PASS":
        # A reading for NO model is never a certificate (TP-2, review A.3): its own pool is empty by construction;
        # this guard holds even for a pool_target of 0.
        res.state = "SHORT"
        res.top_up_needed = max(0, pool_target - own_n)
    if res.state == "FAIL":
        res.final_rate = res.fm / res.wilson_n if res.wilson_n else None
    return res, att.own


# ---------------------------------------------------------------------------
# The 1c sitting draw (session-46 W2 §3.3, rulings 1/6/11)
# ---------------------------------------------------------------------------
#: Fallback only, for a caller with no ``CampaignConfig`` in hand. There is **no
#: ``qa_manifest_dir`` km.toml key** (M2): the real path is DERIVED as
#: ``qa_manifest_dir(cfg) = Path(cfg.manifest_dir) / "qa"``, and ``out_dir=`` overrides it
#: per call (tests pass ``tmp_path``). This constant only has to agree with the default of
#: W1's ``manifest_dir`` — pinned by ``test_the_default_qa_dir_tracks_w1s_manifest_dir``.
QA_MANIFEST_DIR_DEFAULT = "/srv/km/adjudication/qa"

#: Ruling 1: the ratified 55:25 proportion = 2.2 confident rejects sat per confident merge.
DEFAULT_REJECT_RATIO = 2.2


def qa_manifest_dir(cfg) -> Path:
    """``<manifest_dir>/qa`` — a SIBLING of the campaign directories, never one of them.

    Derived rather than configured for two reasons. (1) W1 owns ``manifest_dir`` and adding
    a second key here would be a tomllib duplicate-key failure that takes down every config
    read in the process, not just this one. (2) A QA manifest under
    ``<manifest_dir>/<campaign_id>/`` would be scanned by W1's ``non_terminal_manifest_items``
    as if it were a campaign population, and a sitting manifest has no ``state.json``, so
    every campaign W2 drew for would read NON-TERMINAL forever and the standing draw would
    permanently exclude its items.
    """
    return Path(cfg.manifest_dir) / "qa"


def campaign_population_sql(campaign_id: str) -> tuple[str, dict]:
    """The 1c population: ONLY this campaign's closes.

    Not ``P4_POPULATION_SQL``: that matches every campaign that ever ran, including
    pre-reset dev campaigns whose merges the reset dissolved and whose config is not the
    certified one. Rule 1c's pool is per-config (``config_sha == CERTIFIED_CONFIG_SHA``), so
    a wider population puts items in the manifest that the rule then silently drops — a
    sitting the owner pays for and the rule does not count. Scoping to
    ``decided_by = campaign_actor(cid)`` makes the manifest and the pool the same set by
    construction.

    ``decision`` is in the projection because every arm predicate reads
    ``decision->>'reason'``; the default population does not carry it.
    """
    return (
        "SELECT ri.item_id, ri.kind::text AS kind, ri.ref, ri.decided_by, ri.decided_at,"
        " ri.decision FROM km.review_items ri WHERE ri.decided_by = :pop_actor",
        {"pop_actor": _actors.campaign_actor(campaign_id)},
    )


#: Undrawn = no drawn row AND no verdict row — the sampler's own screen (§3.2), so the
#: count and the draw cannot disagree. Both actions are LITERALS so 0033/0034's partial
#: indexes apply (a bound parameter matches a partial-index predicate only under a custom
#: plan, and a generic plan would seq-scan a 263 MB audit_log).
_UNDRAWN_MERGES_SQL = f"""
SELECT count(*) FROM km.review_items ri
 WHERE ri.decided_by = :a
   AND ri.decision->>'reason' = 'machine_merge'
   AND NOT EXISTS (SELECT 1 FROM km.audit_log ad WHERE ad.action = '{DRAWN_AUDIT_ACTION}'
                    AND ad.ref->>'item_id' = ri.item_id::text)
   AND NOT EXISTS (SELECT 1 FROM km.audit_log al WHERE al.action
                    = '{gate.QA_VERDICT_AUDIT_ACTION}'
                    AND al.ref->>'item_id' = ri.item_id::text)
"""

#: The NEWEST decision row's ``signal_class`` for one item, as a scalar. ``ORDER BY id DESC
#: LIMIT 1`` and not an ``EXISTS`` over all rows: a re-decided item's OLDER row names a
#: classification the plane no longer holds, and :func:`_manifest_row` already writes the
#: newest row into the manifest — an arm that selected on an older one would draw items the
#: manifest then contradicts. ``{col}`` is the candidate's item_id column.
_NEWEST_SIGNAL_CLASS_SQL = (
    "(SELECT ald.ref->>'signal_class' FROM km.audit_log ald"
    f" WHERE ald.action = '{DECISION_AUDIT_ACTION}' AND ald.ref->>'item_id' = {{col}}::text"
    " ORDER BY ald.id DESC LIMIT 1)"
)

#: The same population, restricted to merges whose NEWEST decision row classifies nothing —
#: no ``signal_class`` at all, or no decision row (the subquery is NULL either way).
#: ``signal_class`` is OPTIONAL (Task 4: absent when the decision was applied without a
#: pack), and an unclassifiable merge cannot be SHOWN to be in rule 1c's nonsignal pool.
_UNCLASSIFIED_MERGES_SQL = (
    _UNDRAWN_MERGES_SQL.rstrip()
    + "\n   AND "
    + _NEWEST_SIGNAL_CLASS_SQL.format(col="ri.item_id")
    + " IS NULL\n"
)


def undrawn_merge_count(conn, campaign_id: str) -> int:
    """How many of this campaign's confident merges are still undrawn and unjudged."""
    return int(
        conn.execute(
            text(_UNDRAWN_MERGES_SQL), {"a": _actors.campaign_actor(campaign_id)}
        ).scalar_one()
    )


class UnclassifiedMergesInTopUp(RuntimeError):
    """A TOP-UP draw was asked for on a campaign carrying pack-less merges.

    **Owner ruling 2026-08-23 (session 48, W2 final-review item 4, option B).** A merge whose
    newest decision row carries no ``signal_class`` was applied without a pack, and nothing
    can show it belongs to rule 1c's nonsignal pool. The old behaviour drew AROUND those
    merges and reported the count in the manifest header — so the top-up produced a sitting
    that could not reach 150, and the owner learned it after sitting it. The top-up now
    refuses: no manifest, no drawn-ledger rows, and a message that names the count and the
    remedy. The CLI maps this to exit 1.

    ⚠ The remedy is NOT "re-run the merges with packs" on its own. Those merges are already
    APPLIED and closed, and ``signal_class`` is written once, at apply time, only when a pack
    was passed (``writeback.py:338``) — nothing later fills it in, so every subsequent
    ``--top-up`` on this campaign halts identically until the campaign is reverted and re-run.
    The message names that path.

    A typed error rather than a ``SystemExit`` or a printed warning: the library must be able
    to say WHICH condition it refused on (``count`` is on the exception), and the caller that
    owns the transaction is the one that decides what a refusal looks like.
    """

    def __init__(self, campaign_id: str, count: int) -> None:
        self.campaign_id = campaign_id
        self.count = int(count)
        super().__init__(
            f"{self.count} pack-less (unclassified) merge(s) in campaign {campaign_id} "
            "cannot enter the 1c pool.\n"
            "  Nothing was drawn: no manifest was written and no drawn-ledger rows were "
            "recorded, so every pair stays available to a later draw.\n"
            "  Those merges were APPLIED without an evidence pack, so their decision rows "
            "carry no signal_class and no snapshot the sitting could render. signal_class is "
            "written once, at apply time — nothing fills it in later, so EVERY later "
            f"--top-up on {campaign_id} halts here until the campaign is re-run.\n"
            "  The remedy is to revert the campaign and run it again WITH packs:\n"
            f"    km adjudicate revert --campaign {campaign_id} --apply   "
            "(unmerges newest-first, reopens the items, writes the marker)\n"
            f"    km adjudicate verify-clean --campaign {campaign_id}     (0 == fully "
            "reverted)\n"
            "    km adjudicate run --campaign <id> --manifest <m> --decisions <d> --apply "
            "--offline-packs   (where the manifest carries snapshots)"
        )


def unclassified_merge_count(conn, campaign_id: str) -> int:
    """Undrawn confident merges carrying no ``signal_class`` on any decision row.

    Reported in the sitting-manifest header, never silently dropped. Since the owner ruling
    of 2026-08-23 a nonzero count HALTS a ``--top-up`` outright
    (:class:`UnclassifiedMergesInTopUp`) rather than drawing around it: those merges cannot be
    shown to belong to rule 1c's nonsignal pool, and an exclusion the operator only discovers
    after sitting a short manifest is a shortfall with no name. On a FIRST draw the count is
    still just reported — that manifest is drawn anyway, and the number is the advance warning
    that the top-up will refuse.
    """
    return int(
        conn.execute(
            text(_UNCLASSIFIED_MERGES_SQL), {"a": _actors.campaign_actor(campaign_id)}
        ).scalar_one()
    )


def campaign_arms(
    conn, campaign_id: str, *, reject_ratio: float = DEFAULT_REJECT_RATIO
) -> list[Arm]:
    """The two 1c arms (ruling 6: no residue arm).

    ``merges`` is not a SAMPLE — it is ALL of them. The 1c pool is the reason the batch
    exists, and §3.6's 110-merge budget is what makes "all of them" a bounded, one-sitting
    number. ``reject_closes`` follows at the ratified 2.2 per merge (ruling 1); the reject
    side is information, not a bar.
    """
    n_merges = undrawn_merge_count(conn, campaign_id)
    return [
        Arm(
            name="merges",
            n=n_merges,
            predicate_sql="decision->>'reason' = 'machine_merge'",
        ),
        Arm(
            name="reject_closes",
            n=round(reject_ratio * n_merges),
            predicate_sql="decision->>'reason' = 'machine_reject'",
        ),
    ]


#: NEWEST decision row per item (0034's index): a re-decided item's older row would name a
#: verdict the plane no longer holds.
_MANIFEST_ROW_SQL = f"""
SELECT al.id AS decision_audit_id, al.ref
  FROM km.audit_log al
 WHERE al.action = '{DECISION_AUDIT_ACTION}' AND al.ref->>'item_id' = :i
 ORDER BY al.id DESC LIMIT 1
"""


def _manifest_row(conn, item) -> dict:
    """One sitting-manifest row, read off the item's newest decision audit row.

    A drawn item whose decision row is missing or carries no snapshot is written with the
    fields it has and ``renderable: false`` — LOUD, not dropped: an item silently missing
    from the manifest is an item the 1c denominator quietly loses.
    """
    row = conn.execute(text(_MANIFEST_ROW_SQL), {"i": str(item.item_id)}).mappings().one_or_none()
    ref = (row["ref"] or {}) if row else {}
    return {
        "item_id": str(item.item_id),
        "arm": item.arm,
        "pair_key": ref.get("pair_key") or "",
        "machine_verdict": ref.get("action") or "",
        "confidence": ref.get("confidence"),
        "signal_class": ref.get("signal_class") or "",
        "combined_claims": int(ref.get("combined_claims") or 0),
        "decision_audit_id": int(row["decision_audit_id"]) if row else 0,
        "renderable": bool(ref.get("evidence_snapshot")),
        # W8-5 lane Z (R-104-5): the decision's SCRIPT and CONFIGURATION, so a lifted draw can
        # refuse a mismatch and every verdict can carry ``pair_script``.
        "pair_script": ref.get("pair_script") or "",
        # R-143-104: the language code the run-time screen admitted the pair under. The
        # unlifted draw refuses a row without an en/ru stamp; every verdict copies it.
        "pair_language": ref.get("pair_language") or "",
        "decision_config_sha": ref.get("config_sha") or "",
    }


def write_sitting_manifest(path, header: dict, rows: list[dict]) -> Path:
    """Header line + one JSON line per item — the gold-draw manifest shape (AM-2)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(header, ensure_ascii=False, sort_keys=True, default=str) + "\n")
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True, default=str) + "\n")
    return p


def read_sitting_manifest(path) -> tuple[dict, list[dict]]:
    """Inverse of :func:`write_sitting_manifest`; the first line MUST be the header."""
    lines = [
        json.loads(x) for x in jsonl_lines(Path(path).read_text(encoding="utf-8")) if x.strip()
    ]
    if not lines or "campaign_id" not in lines[0]:
        raise ValueError(f"{path}: first line must be the sitting-manifest header")
    return lines[0], lines[1:]


def _git_sha() -> str:
    import subprocess

    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            # cwd = the repo root, NOT the process cwd: a draw run from /srv or from a
            # systemd unit would otherwise record "" and the manifest header would claim
            # provenance it does not have.
            cwd=Path(__file__).resolve().parents[4],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout.strip()
    except Exception:  # noqa: BLE001 - provenance, never a reason to fail a draw
        return ""


def _next_manifest_seq(conn, campaign_id: str) -> int:
    """1-based sequence per campaign, from the drawn ledger (a top-up is seq 2)."""
    n = conn.execute(
        text(
            "SELECT count(DISTINCT ref->>'manifest') FROM km.audit_log"
            f" WHERE action = '{DRAWN_AUDIT_ACTION}' AND ref->>'campaign_id' = :c"
        ),
        {"c": campaign_id},
    ).scalar_one()
    return int(n) + 1


def draw_for_campaign(
    conn,
    *,
    campaign_id: str,
    reject_ratio: float = DEFAULT_REJECT_RATIO,
    seed: str = "",
    top_up: bool = False,
    pool_target: int = DEFAULT_POOL_TARGET,
    out_dir=None,
    config_sha: str = "",
    lifted_script: str = "",
    root: str | RootChoice | None,
) -> Sample:
    """Draw ONE 1c sitting for ``campaign_id`` and write its manifest (design §3.3).

    ``lifted_script`` (W8-5 lane Z, R-104-5 / R-104-15): the sitting of a NAMED campaign that
    lifted the language-scope fence for that script. It draws EVERY undrawn applied merge —
    signal and nonsignal — and NO reject-closes (``reject_ratio`` must be 0, owner ruling
    R-104-15); a ``top_up`` is REFUSED (a nonsignal-shortfall sitting would leave that
    campaign's signal merges owed forever); ``config_sha`` must be the lifted sha; and every
    drawn row's decision must carry that sha AND ``pair_script == lifted_script`` — else the
    draw REFUSES before anything is marked drawn.

    Runs entirely on the CALLER's connection: the drawn-ledger rows commit with whatever
    else that transaction commits.

    ⚠ **The file write is NOT transactional.** It happens last — after the ledger rows —
    but still INSIDE the caller's transaction, because a caller (and every test) needs the
    manifest readable before it commits. So the reachable inconsistency is a manifest FILE
    whose drawn rows were rolled back: a commit failure after this returns leaves items that
    a later draw may hand out again, double-counting the pair in the 1c pool. Two things
    contain it. ``mark_drawn`` is idempotent and ``_next_manifest_seq`` counts committed
    manifests, so a re-draw re-marks the same items and OVERWRITES the same file rather than
    forking a second sitting. And a sitting must refuse a manifest whose items carry no
    drawn row — the check that turns this from a silent double-count into a loud re-draw,
    and it belongs to the sitting, which is the only reader that can make it.

    ``top_up=True`` (ruling 11) draws ONLY merges, only ``signal_class='nonsignal'`` ones,
    and only as many as rule 1c is still short of ``pool_target``. It reaches the sample; it
    never extends it. It **raises** :class:`UnclassifiedMergesInTopUp` — writing nothing at
    all — when the campaign still carries pack-less merges (owner ruling 2026-08-23).
    """
    if lifted_script:
        if top_up:
            raise ValueError(
                "REFUSING a lifted top-up draw: a lifted (Han) sitting draws EVERY undrawn "
                "applied merge (R-104-15); a nonsignal-shortfall draw would leave its signal "
                "merges owed forever"
            )
        if reject_ratio != 0:
            raise ValueError(
                f"REFUSING a lifted draw with reject_ratio={reject_ratio}: R-104-15 sits every "
                "applied Han merge and no reject-closes (reject_ratio must be 0)"
            )
        if not config_sha:
            raise ValueError("a lifted draw needs the lifted config_sha")
    if not config_sha:
        from km.claims.adjudication.certified import CERTIFIED_CONFIG_SHA

        config_sha = CERTIFIED_CONFIG_SHA
    seed = seed or f"{campaign_id}-qa"
    pop_sql, pop_params = campaign_population_sql(campaign_id)
    unclassified = unclassified_merge_count(conn, campaign_id)

    if top_up:
        # ⚠ BEFORE the draw, the ledger rows and the file (owner ruling 2026-08-23, option
        # B): a top-up over a campaign with pack-less merges cannot reach the pool target,
        # and drawing "as much as it can" hides that behind a manifest the owner sits first
        # and counts afterwards. Raising here leaves the caller's transaction with nothing of
        # this draw in it.
        if unclassified:
            raise UnclassifiedMergesInTopUp(campaign_id, unclassified)
        # L12 TP-2 [r1 m2]: the top-up is sized on the pool OF THE ROOT the caller's run read — sized on another
        # root's pool it would draw 0 items after a model change (a re-certification that never tops up).
        short = evaluate_rule_1c(
            conn, final=False, root=root, pool_target=pool_target, config_sha=config_sha
        ).top_up_needed
        arms = [
            Arm(
                name="merges",
                n=max(0, short),
                # NONSIGNAL only: rule 1c's pool is nonsignal merges, so a top-up drawn
                # over the population at large would hand the owner ~5 items per 1 that
                # counts and still finish SHORT. `signal_class` lives on the decision audit
                # row (§3.1), reached through 0034's decision index — a point lookup per
                # candidate row, which is why this is an EXISTS and not a join. A merge
                # with NO `signal_class` (Task 4: no pack) is not classifiable and would
                # be excluded here — but the guard above has already refused the whole draw
                # when any exists, so in a top-up that reaches this line the count is 0.
                predicate_sql=(
                    "decision->>'reason' = 'machine_merge' AND "
                    + _NEWEST_SIGNAL_CLASS_SQL.format(col="pop.item_id")
                    + " = 'nonsignal'"
                ),
            )
        ]
    else:
        arms = campaign_arms(conn, campaign_id, reject_ratio=reject_ratio)

    sample = draw(conn, arms=arms, population_sql=pop_sql, population_params=pop_params, seed=seed)
    if not sample.items:
        return sample

    seq = _next_manifest_seq(conn, campaign_id)
    out = Path(out_dir or QA_MANIFEST_DIR_DEFAULT) / f"{campaign_id}-{seq:03d}.jsonl"
    rows = [_manifest_row(conn, i) for i in sample.items]
    if lifted_script:
        # BEFORE mark_drawn: a refused draw marks nothing and writes no file.
        bad = [
            r
            for r in rows
            if r["decision_config_sha"] != config_sha or r["pair_script"] != lifted_script
        ]
        if bad:
            b = bad[0]
            raise ValueError(
                f"REFUSING the lifted draw for {campaign_id!r}: {len(bad)} drawn item(s) carry "
                f"a decision that is not ({lifted_script}, {config_sha[:16]}…) — e.g. "
                f"{b['item_id']} has pair_script={b['pair_script']!r}, "
                f"config_sha={b['decision_config_sha'][:16]!r}. A Han sitting must hold only "
                "Han decisions made under the lifted configuration (R-104-5)."
            )
    else:
        # R-143-104, BEFORE mark_drawn: an UNLIFTED sitting holds only en/ru decisions. The
        # run-time screen stamps ``pair_language`` on every decision it lets through, so a row
        # without an en/ru stamp is a decision made before the scope (or a bypass) — refuse
        # loudly rather than drop it: a silently dropped merge would stay owed forever.
        from km.claims.adjudication.certified import (
            ADJUDICATION_LANGUAGES,
            ADJUDICATION_SCOPE_LABEL,
        )

        bad = [r for r in rows if r["pair_language"] not in ADJUDICATION_LANGUAGES]
        if bad:
            b = bad[0]
            raise ValueError(
                f"REFUSING the QA draw for {campaign_id!r}: {len(bad)} drawn item(s) carry a "
                f"decision outside the {ADJUDICATION_SCOPE_LABEL} scope (R-143-104) — e.g. "
                f"{b['item_id']} has pair_language={b['pair_language']!r}. The certified "
                "sitting holds only English/Russian pairs; a decision with no language stamp "
                "predates the scope. Revert that campaign (`km adjudicate revert`) and re-run it."
            )
    for arm_name in {i.arm for i in sample.items}:
        mark_drawn(
            conn,
            [i for i in sample.items if i.arm == arm_name],
            arm=arm_name,
            campaign_id=campaign_id,
            manifest=str(out),
            seed=sample.seed,
        )
    header = {
        "campaign_id": campaign_id,
        "seq": seq,
        "seed": sample.seed,
        "config_sha": config_sha,
        "git_sha": _git_sha(),
        "drawn_at": _dt.datetime.now(_dt.UTC).isoformat(),
        "counts": dict(sample.by_arm),
        "shortfalls": dict(sample.shortfalls),
        "reject_ratio": reject_ratio,
        "pool_target": pool_target,
        "top_up": top_up,
        # Both are exclusions the operator must be able to see: an item whose evidence
        # cannot be rendered, and a merge whose newest decision row classifies nothing.
        #
        # ⚠ `unclassified_merges` = undrawn confident merges of this campaign that carry no
        # `signal_class`. Since the owner ruling of 2026-08-23 it can only ever be NONZERO on
        # a FIRST draw (`top_up=False`), where those merges are DRAWN anyway — the plain
        # merges arm takes all of them and the sitting judges them off the decision row — and
        # the number is a warning about the decision stream rather than about this manifest.
        # It is the warning that matters most: it is exactly the population that will make a
        # later `--top-up` HALT (`UnclassifiedMergesInTopUp`), so a nonzero count here is the
        # cue to re-run those merges WITH packs before the top-up is needed. In a `top_up`
        # manifest it is always 0, because a nonzero count refused the draw.
        "unrenderable": sum(1 for r in rows if not r["renderable"]),
        "unclassified_merges": unclassified,
    }
    if lifted_script:
        header["fence_lifted"] = [lifted_script]
    write_sitting_manifest(out, header, rows)
    sample.manifest_path = str(out)
    return sample


# ---------------------------------------------------------------------------
# The RS-5 §3.8 `km status` lines (session-46 W2 Task 9)
# ---------------------------------------------------------------------------
#: Drawn-without-verdict, per arm. ``COUNT(DISTINCT ref->>'item_id')`` and not ``count(*)``
#: on purpose (``mark_drawn``'s "belt and braces"): the ``NOT EXISTS`` guard holds inside a
#: transaction, but two concurrent draws that read before either commits can each insert,
#: and a status counter that reported one owed pair as two would send the owner looking for
#: a sitting item that does not exist. Both sides ride 0034/0033's partial indexes on
#: ``(ref->>'item_id')``, so this is an index scan over a few hundred QA rows, never the
#: 263 MB table (OI-201).
#:
#: OI-461: grouped by SCOPE as well as arm. The drawn row carries no script or sha, so each
#: item's scope is read off its NEWEST decision row — the row ``_manifest_row`` read when the
#: item was drawn — through 0034's ``audit_log_decision_item_idx`` (one point lookup per
#: drawn-without-verdict item). ``newest_id`` names each group's newest drawn row, so every
#: scope renders ITS OWN manifest rather than whichever sitting was drawn last plane-wide.
_QA_PENDING_SQL = f"""
SELECT COALESCE(d.ref->>'arm', '') AS arm,
       COALESCE(dec.ref->>'pair_script', '') AS pair_script,
       COALESCE(dec.ref->>'config_sha', '') AS config_sha,
       count(DISTINCT d.ref->>'item_id') AS n,
       max(d.id) AS newest_id
  FROM km.audit_log d
  LEFT JOIN LATERAL (
        SELECT x.ref FROM km.audit_log x
         WHERE x.action = '{DECISION_AUDIT_ACTION}'
           AND x.ref->>'item_id' = d.ref->>'item_id'
         ORDER BY x.id DESC LIMIT 1) dec ON true
 WHERE d.action = '{DRAWN_AUDIT_ACTION}'
   AND NOT EXISTS (
        SELECT 1 FROM km.audit_log v
         WHERE v.action = '{gate.QA_VERDICT_AUDIT_ACTION}'
           AND v.ref->>'item_id' = d.ref->>'item_id')
 GROUP BY 1, 2, 3
"""


def in_live_scope(pair_script: str, config_sha: str, live_sha: str) -> bool:
    """OI-461: is a drawn item's scope the one ``km status``'s headline sitting counts?

    ⚠ LIVE, not certified (Fable r1 MAJOR): the sha is compared against the CALLER's live
    configuration sha (``km status`` / ``km health`` pass ``CampaignConfig.scoring_sha()``),
    the same sha the rule-1c pool ``read_qa_status`` evaluates in the same call. When the live
    km.toml sha differs from ``CERTIFIED_CONFIG_SHA`` (dev mode), a sitting drawn under the
    certified sha is an OTHER scope here — named, never hidden. The disagreement listing asks
    the certified question instead (:func:`in_certified_scope`).

    Script: an ADJUDICATION-READY script, or none recorded — ``evaluate_window``'s default
    rule (pre-lane-Z decisions carry no ``pair_script`` and are the certified plane's history).
    Sha: ``live_sha``, or none recorded; with no ``live_sha`` to compare against (a caller
    that passed none) the sha does not split.
    """
    from km.claims.adjudication.certified import script_ready_for_adjudication
    from km.common.lang import Script

    if pair_script:
        try:
            script = Script(pair_script)
        except ValueError:
            return False
        if not script_ready_for_adjudication(script):
            return False
    return not (live_sha and config_sha and config_sha != live_sha)


def in_certified_scope(pair_script: str, config_sha: str) -> bool:
    """OI-461: the same script rule as :func:`in_live_scope`, against ``CERTIFIED_CONFIG_SHA``.

    The disagreement listing's reading: is this row the CERTIFIED plane's (an adjudication-ready
    or unrecorded script, under the certified sha or none recorded)? Independent of whatever
    km.toml is live, so in dev mode it can differ from ``km status``'s live-scope headline —
    by design, and each surface says which question it answers.
    """
    from km.claims.adjudication.certified import CERTIFIED_CONFIG_SHA

    return in_live_scope(pair_script, config_sha, CERTIFIED_CONFIG_SHA)


def scope_label(pair_script: str, config_sha: str) -> str:
    """``han@eae06ae2d6b5`` — the name an out-of-scope sitting renders under."""
    return f"{pair_script or '-'}@{config_sha[:12] or '-'}"


#: A scope's newest drawn row is ``_QA_PENDING_SQL``'s ``newest_id`` (OI-461 — it replaced the
#: plane-wide ``max(id)`` read, which named whichever scope drew last); its ref is then ONE
#: primary-key lookup.
_QA_REF_BY_ID_SQL = "SELECT ref FROM km.audit_log WHERE id = :i"

#: The newest alert at or after the relight epoch. ``id > :e`` is not redundant with the
#: epoch test: it is what keeps the backwards scan inside the current epoch's slice of the
#: table. An alert carrying epoch E was necessarily written after the relight that captured
#: E, so no qualifying row is excluded by it.
_QA_NEWEST_ALERT_SQL = (
    f"SELECT id, ref FROM km.audit_log WHERE action = '{ALERT_AUDIT_ACTION}'"
    " AND id > :e AND COALESCE((ref->>'epoch')::bigint, 0) >= :e"
    " ORDER BY id DESC LIMIT 1"
)


@dataclass
class QaStatus:
    """Everything W2's three ``km status`` lines need, read in ONE bounded pass.

    **No config field.** W1 owns the config verdict (M3) and its line is the one wired to
    ``assert_certified``; a second line answering the same question is a second place for
    the answer to differ.
    """

    #: Drawn-without-verdict per arm. ⚠ NOT filtered by GATE scope: there is exactly ONE QA
    #: gate scope today (the entity-merge plane), and every drawn row belongs to it. If a
    #: second gate scope ever draws, this line would sum both.
    #: OI-461: counts the LIVE scope only (``in_live_scope``) — an adjudication-ready script
    #: (or none recorded) under the caller's LIVE configuration sha (or none recorded).
    sitting_pending: dict[str, int] = field(default_factory=dict)
    sitting_manifest: str = ""
    #: OI-461: every OTHER ``(script, sha)`` scope with a sitting owed — a lifted Han sitting,
    #: or an en/ru one drawn under a foreign sha — keyed ``scope_label``, per arm, each with
    #: its own newest manifest. NAMED on the line, never folded into the headline counts.
    sitting_pending_other: dict[str, dict[str, int]] = field(default_factory=dict)
    sitting_manifest_other: dict[str, str] = field(default_factory=dict)
    #: The LIVE pool re-read (``evaluate_rule_1c(final=False)``) — what the evidence says now.
    rule_1c: Rule1cResult | None = None
    #: The RECORDED verdict (``rule_1c_state``) — what the standing stage's hold actually
    #: reads (ruling 10). The two are different questions and the line must not conflate
    #: them: a live pool that has just crossed the bar has NOT lifted the hold, and a
    #: recorded FAIL stands even if a later top-up would now compute a passing bound.
    recorded_state: str | None = None
    #: The RECORDED row's ref. R-136-12: a CARRIED PASS (``ref['carried']``) must say so on the line — it was sat on
    #: another store, and a status that read like a sitting on this one would misstate the evidence.
    recorded_ref: dict = field(default_factory=dict)
    alert_kind: str = ""  # "" | "detector" | "breach"
    alert_reason: str = ""
    #: ``km.audit_log.id`` of the alert the two fields above describe; 0 when there is none.
    alert_id: int = 0
    #: R-D1: the administrator has DISPOSED of that alert (``adjudication.alert_acknowledged``
    #: at or above its id). The row then renders OK — and still NAMES the alert. Hiding it
    #: would turn "a human ruled on this" into "nothing ever happened".
    alert_acknowledged: bool = False
    # -- L12 CERT-BIND (TP-6; R-146-23). NO engine read on this path (DEP.15): the root compared is the one WRITTEN in
    # ``[adjudication].certified_root`` (a display comparison only; read guarded, [r1 m14]).
    #: The written ``[adjudication].certified_root`` ("" when it could not be read; then ``certified_root_error``).
    certified_root: str = ""
    certified_root_error: str = ""
    #: The newest record's audit id, and the root it counts for (its ``root`` key; a ROOT-LESS record: the one legacy
    #: binding's R at or below N; else none).
    recorded_audit_id: int | None = None
    recorded_root: str | None = None
    #: How that root was established, rendered: "earned on <root>", "bound to <R> by binding <id>", "counts for no
    #: model (<why>)".
    recorded_root_basis: str = ""
    #: Does the recorded PASS count for the WRITTEN certified_root (``qa.rule_1c_standing`` for a certified act on
    #: it)? ``None`` when the newest record is not a PASS.
    counts_for_certified_root: bool | None = None
    #: The store's legacy binding (``none`` / ``one`` / ``many`` / ``invalid``) and the one binding's audit id.
    binding_kind: str = "none"
    binding_audit_id: int | None = None
    binding_ids: tuple[int, ...] = ()

    def status_rows(self) -> list[tuple[str, str, str]]:
        """The three ``(status, label, detail)`` rows, in the order the operator reads them.

        ⚠ A tripped detector alongside a 1c PASS is EXPECTED, not a contradiction: at 2
        confirmed claim-bearing false merges in 150 the one-strike half trips (it trips at
        one) while rule 1c passes (Wilson upper 0.0473 <= 0.05). The two rules answer
        different questions — "did the expensive error happen at all?" versus "is the rate
        within the certified bound?" — so they render as two independent lines rather than
        being reconciled into one misleading one.
        """
        return [self._sitting_row(), self._rule_1c_row(), self._alert_row()]

    # -- QA sitting ------------------------------------------------------------------
    def _sitting_row(self) -> tuple[str, str, str]:
        pending = {a: n for a, n in self.sitting_pending.items() if n > 0}
        # OI-461: every other (script, sha) scope is NAMED after the live-scope one — a lifted
        # Han sitting must never read as the en/ru sitting, and must never vanish either.
        others = "".join(
            f" | {label}: "
            + " / ".join(f"{n} {a}" for a, n in sorted(arms.items()))
            + f" pending -> {self.sitting_manifest_other.get(label) or '(no manifest recorded)'}"
            for label, arms in sorted(self.sitting_pending_other.items())
            if any(n > 0 for n in arms.values())
        )
        if not pending and not others:
            return (STATUS_OK, "QA sitting", "no sitting owed")
        if not pending:
            return (
                STATUS_WARN,
                "QA sitting",
                ("no sitting owed under the live configuration" + others)[:240],
            )
        merges = pending.pop("merges", 0)
        rejects = pending.pop("reject_closes", 0) + pending.pop("rejects", 0)
        # Any other arm is NAMED, never folded into the two headline numbers: an arm the
        # operator cannot see is a sitting item nobody knows is owed.
        rest = "".join(f" / {n} {a}" for a, n in sorted(pending.items()))
        where = self.sitting_manifest or "(no manifest recorded — see the drawn ledger)"
        cmd = f" — km adjudicate qa-sit {self.sitting_manifest}" if self.sitting_manifest else ""
        # Fable r1 NIT: the runline is LAST, so a copy-paste of it can never carry a ` | …`
        # tail into the shell as a pipe; and the 240 cap trims the other scopes, never the
        # command (the alert row's rule: an operator cannot run half a command).
        head = f"{merges} merges / {rejects} rejects{rest} pending -> {where}"
        return (
            STATUS_WARN,
            "QA sitting",
            (head + others)[: max(0, 240 - len(cmd))] + cmd,
        )

    # -- Rule 1c ---------------------------------------------------------------------
    def _rule_1c_row(self) -> tuple[str, str, str]:
        """The RECORD governs, the live pool informs.

        ⚠ The line the operator reads must answer the question the plane acts on. The
        standing stage's hold reads the RECORDED ``adjudication.rule_1c`` row
        (``rule_1c_passed`` / ``rule_1c_state``), not a fresh evaluation — so a live pool
        that has just crossed the bar must NOT render "the hold is lifted": nothing is
        lifted until ``qa-evaluate --final`` records the verdict (ruling 11). In the other
        direction a recorded FAIL stands over any live reading: D-IMPL-200 ruling 2 is halt
        + reset, and a top-up that recomputed a passing bound would otherwise quietly erase
        a verdict the plane has already taken.

        L12 (TP-6; R-146-23): a recorded PASS counts only for the model it was earned on. The row names the record's
        root and whether it counts for the root WRITTEN in ``[adjudication].certified_root``; a PASS that does not
        count renders WARN, never OK. The live pool is the one FOR the written root (what a certified act would read).
        """
        row = self._rule_1c_row_body()
        if self.binding_kind in ("many", "invalid"):
            # T-M2c: a second binding (only a merge of stores makes one) or an unreadable one binds NOTHING — loud.
            note = (
                f" | ⚠ {len(self.binding_ids)} legacy binding rows {list(self.binding_ids)}: every ROOT-LESS record "
                "counts for no model"
                if self.binding_kind == "many"
                else f" | ⚠ the legacy binding row {list(self.binding_ids)} is unreadable: it binds nothing"
            )
            return (STATUS_WARN, row[1], (row[2] + note)[:400])
        return row

    def _root_tail(self) -> str:
        """``; earned on R`` / ``; bound to R by binding <id>`` / ``; counts for no model (...)`` — L12 TP-6."""
        return f"; {self.recorded_root_basis}" if self.recorded_root_basis else ""

    def _live_for(self) -> str:
        return f"live pool for {self.certified_root or 'NO readable certified_root'}"

    def _rule_1c_row_body(self) -> tuple[str, str, str]:
        r = self.rule_1c
        rec = (self.recorded_state or "").upper()
        if self.certified_root_error:
            # [r1 m14]: the comparison cannot be made — never a crash of `km status`, never an OK.
            return (
                STATUS_WARN,
                "Rule 1c",
                f"certified_root unreadable — {self.certified_root_error}; recorded "
                f"{rec or 'none'}{self._root_tail()} cannot be compared with it (L12)"[:400],
            )
        if rec == "FAIL":
            live = f" ({self._live_for()} n={r.n} fm={r.fm} upper={r.upper:.4f})" if r else ""
            return (
                STATUS_WARN,
                "Rule 1c",
                f"FAIL — RECORDED{self._root_tail()}{live}; halt + reset per D-IMPL-200 ruling 2: "
                'km adjudicate gate --dark --reason "rule 1c FAIL", development substrate '
                "=> deploy/reset-dev.sh. NOTHING is reverted automatically",
            )
        if rec == "PASS" and self.counts_for_certified_root is False:
            # TP-6 / attack (4): a recorded PASS that does not count for the written root is NEVER OK.
            live = f"; {self._live_for()}: {r.state} n={r.n} fm={r.fm}" if r else ""
            return (
                STATUS_WARN,
                "Rule 1c",
                f"PASS RECORDED ({self.recorded_audit_id}){self._root_tail()} — it does NOT count for the written "
                f"certified_root {self.certified_root}: a certified act there reads 'pending' (the standing stage "
                f"applies nothing; a named --apply gets the merge budget) (R-146-23){live}"[:400],
            )
        if rec == "PASS" and self.counts_for_certified_root is None:
            # Fail-closed: a PASS whose standing for the written root was never read is not rendered OK (the
            # production reader always reads it; only a hand-built status lacks it).
            return (
                STATUS_WARN,
                "Rule 1c",
                f"PASS RECORDED{self._root_tail()} — whether it counts for the written certified_root was not read; "
                "not rendered OK (L12)",
            )
        if rec == "PASS" and self.recorded_ref.get("carried"):
            src = dict(self.recorded_ref.get("carried_from") or {})
            store = str(src.get("store") or src.get("source_id") or "?").split(" (")[0]
            ev = (
                f"n={self.recorded_ref.get('n')} fm={self.recorded_ref.get('fm')} "
                f"upper={float(self.recorded_ref.get('wilson_upper') or 0):.4f}"
            )
            live = f"; live pool here {r.live_pool_phrase()}" if r else ""
            drift = (
                " ⚠ the live pool now reads FAIL — re-evaluate" if r and r.state == "FAIL" else ""
            )
            return (
                STATUS_OK,
                "Rule 1c",
                f"PASS {ev} — CARRIED from {store} ({self.recorded_ref.get('ruling')}; not sat on this "
                f"store{live}){self._root_tail()}; the standing stage's rule-1c hold is lifted (ruling 10); "
                f"enabling any timer remains the owner's act{drift}",
            )
        if rec == "PASS":
            live = f" n={r.n} fm={r.fm} upper={r.upper:.4f}" if r else ""
            drift = (
                " ⚠ the live pool now reads FAIL — re-evaluate" if r and r.state == "FAIL" else ""
            )
            return (
                STATUS_OK,
                "Rule 1c",
                f"PASS{live} — RECORDED{self._root_tail()}; counts for the written certified_root; the standing "
                f"stage's rule-1c hold is lifted (ruling 10); enabling any timer remains the owner's act{drift}",
            )
        if r is None:
            return (STATUS_WARN, "Rule 1c", "no reading — the 1c pool could not be read")
        if r.state == "PASS":
            # Live PASS, no record: the bar is met and the hold is still ON.
            return (
                STATUS_WARN,
                "Rule 1c",
                f"PASS n={r.n} fm={r.fm} upper={r.upper:.4f} <= {r.wilson_max} — NOT yet "
                "recorded; the hold lifts on `km adjudicate qa-evaluate --final` (ruling 11)"
                f" ({self._live_for()}){self._recorded_suffix()}",
            )
        if r.state == "FAIL":
            return (
                STATUS_WARN,
                "Rule 1c",
                f"FAIL n={r.n} fm={r.fm} upper={r.upper:.4f} > {r.wilson_max} "
                f"rate={r.fm}/{r.n} — halt: km adjudicate gate --dark --reason "
                '"rule 1c FAIL"; development substrate => deploy/reset-dev.sh'
                f" ({self._live_for()}){self._recorded_suffix()}",
            )
        # OI-718: measured and seed counted separately; an empty pool names no campaign.
        return (
            STATUS_WARN,
            "Rule 1c",
            f"{r.short_status_detail()} ({self._live_for()}){self._recorded_suffix()}",
        )

    def _recorded_suffix(self) -> str:
        """For a live row under a non-PASS / non-FAIL record (e.g. a recorded SHORT): which model that record is
        for (L12 TP-6). Empty when there is no record."""
        rec = (self.recorded_state or "").upper()
        return f"; recorded {rec}{self._root_tail()}" if rec else ""

    # -- Alert -----------------------------------------------------------------------
    def _alert_row(self) -> tuple[str, str, str]:
        if self.alert_kind == "breach":
            return (
                STATUS_WARN,
                "Alert",
                f"1a BREACH — {self.alert_reason}; relight requires --acknowledge-breach"[:240],
            )
        if self.alert_kind and self.alert_acknowledged:
            # R-D1: the administrator's decision HAS been taken and is recorded. OK, and
            # the alert is still named — a disposal that hid the finding would read as
            # "nothing ever tripped", which is not what was ruled.
            return (
                STATUS_OK,
                "Alert",
                f"none open since the relight — 1 acknowledged ({self.alert_id}): "
                f"{self.alert_reason}"[:240],
            )
        if self.alert_kind:
            # Verbatim from design §3.5(1): the detector NOTIFIES, and the administrator —
            # not this tool — darkens the plane (ruling 5). The second lever is R-D1's
            # acknowledgement, for the case the administrator rules NO DARKEN.
            # ⚠ The REASON is what gets truncated, never the levers. The row is capped at
            # 240 chars and the detector's own sentence is ~90 of them, so appending the
            # second lever to the full text cut the command mid-word — an operator cannot
            # run half a command, and the id is the one thing `alert-ack` needs.
            return (
                STATUS_WARN,
                "Alert",
                f"detector tripped ({self.alert_id}): {self.alert_reason[:90]} — "
                'administrator decision required; km adjudicate gate --dark --reason "…"'
                f" | km adjudicate alert-ack --alert-id {self.alert_id}",
            )
        return (STATUS_OK, "Alert", "none since the relight")


def written_certified_root() -> tuple[str, str]:
    """``(root, error)``: ``[adjudication].certified_root`` as km.toml WRITES it (through ``CampaignConfig.load``, the
    one reader of the table), for the DISPLAY comparison of L12 TP-6. Never raises: an unloadable configuration is
    ``("", <first line of the error>)`` and renders WARN "certified_root unreadable" [r1 m14]. No engine read."""
    try:
        from km.claims.adjudication.campaign import CampaignConfig

        return str(CampaignConfig.load().certified_root or ""), ""
    except Exception as exc:  # noqa: BLE001 — a config that will not load is the finding, never a crash
        return "", (str(exc).splitlines() or ["unloadable"])[0][:200]


def _root_basis_phrase(ref: dict, audit_id: int, binding: LegacyBinding, root: str | None) -> str:
    """How a record's root was established, for the display (L12 TP-6)."""
    if not is_root_less(ref):
        if root:
            return f"carried; earned on {root}" if ref.get("carried") else f"earned on {root}"
        return "counts for no model (recorded with root null)"
    if root and binding.bound:
        return f"bound to {root} by binding {binding.audit_id}"
    if binding.kind == "none":
        return "counts for no model (no legacy binding)"
    if binding.kind == "many":
        return f"counts for no model ({len(binding.ids)} legacy bindings {list(binding.ids)})"
    if binding.kind == "invalid":
        return f"counts for no model (unreadable legacy binding {list(binding.ids)})"
    return f"counts for no model (written above the binding's N {binding.through_audit_id})"


def read_qa_status(
    conn,
    *,
    scope: str = GATE_SCOPE,
    pool_target: int = DEFAULT_POOL_TARGET,
    wilson_max: float = DEFAULT_WILSON_MAX,
    config_sha: str = "",
) -> QaStatus:
    """The DB half of the three RS-5 §3.8 lines. Every query is bounded (OI-201).

    **Read-only.** ``evaluate_rule_1c(final=False)`` writes nothing and ``evaluate_window``
    is deliberately NOT called: the detector's evaluation WRITES an alert row, and
    ``km status`` must never manufacture a notification as a side effect of being run. The
    alert is READ from the stream the evaluation already wrote.

    ``config_sha`` is the LIVE configuration's sha. A sha with no verdict rows behind it is
    "no pool", not an error: the result is the carried-in seed alone (SHORT), which is the
    honest reading of a plane that has judged nothing under this configuration.
    """
    st = QaStatus()

    # OI-461: split by (script, sha) scope. The LIVE scope keeps the headline counters;
    # every other scope is carried by name with its own newest manifest.
    pending = conn.execute(text(_QA_PENDING_SQL)).mappings().all()
    home_newest = 0
    other_newest: dict[str, int] = {}
    for r in pending:
        if not r["n"]:
            continue
        arm = str(r["arm"] or "unknown")
        script, sha = str(r["pair_script"] or ""), str(r["config_sha"] or "")
        if in_live_scope(script, sha, config_sha):
            st.sitting_pending[arm] = st.sitting_pending.get(arm, 0) + int(r["n"])
            home_newest = max(home_newest, int(r["newest_id"]))
        else:
            label = scope_label(script, sha)
            arms = st.sitting_pending_other.setdefault(label, {})
            arms[arm] = arms.get(arm, 0) + int(r["n"])
            other_newest[label] = max(other_newest.get(label, 0), int(r["newest_id"]))

    def _manifest_of(audit_id: int) -> str:
        ref = conn.execute(text(_QA_REF_BY_ID_SQL), {"i": audit_id}).scalar() or {}
        return str(ref.get("manifest") or "")

    if home_newest:
        st.sitting_manifest = _manifest_of(home_newest)
    st.sitting_manifest_other = {label: _manifest_of(i) for label, i in other_newest.items()}

    # L12 TP-6: the root WRITTEN in [adjudication].certified_root — a display comparison only, read guarded [r1 m14];
    # no engine read on this path (DEP.15).
    st.certified_root, st.certified_root_error = written_certified_root()
    written = st.certified_root or None
    st.rule_1c = evaluate_rule_1c(
        conn,
        final=False,
        root=written,  # the live pool a CERTIFIED act on the written root would read
        pool_target=pool_target,
        wilson_max=wilson_max,
        config_sha=config_sha,
    )
    # BOTH readings travel: the live pool is the evidence, the record is what the standing
    # stage's hold actually reads (ruling 10/11). Rendering the live one alone would tell the
    # operator the hold had lifted when it had not.
    rec = rule_1c_record(conn)
    st.recorded_ref = rec[1] if rec else {}
    st.recorded_state = (str(st.recorded_ref.get("state") or "").upper() or None) if rec else None
    binding = read_legacy_binding(conn)
    st.binding_kind, st.binding_audit_id, st.binding_ids = (
        binding.kind,
        binding.audit_id if binding.bound else None,
        binding.ids,
    )
    if rec is not None:
        st.recorded_audit_id = rec[0]
        st.recorded_root = record_root(rec[1], rec[0], binding)
        st.recorded_root_basis = _root_basis_phrase(rec[1], rec[0], binding, st.recorded_root)
    if st.recorded_state == "PASS":
        standing = rule_1c_standing(
            conn,
            relying=RelyingAct(roots=(written,) if written else (), permitted_uncertified=False),
        )
        st.counts_for_certified_root = bool(standing.counts)

    # A standing rule-1a breach OUTRANKS the newest alert: it is the fact that blocks the
    # next relight (ruling 7), and a later detector alert appearing on top of it must not
    # hide it. Read off the acknowledgement watermark, not off the alert's own kind.
    if unacknowledged_breaches(conn, scope):
        st.alert_kind = "breach"
        st.alert_reason = "a human-confirmed SIGNAL-class claim-bearing false merge stands"
        return st
    epoch = relight_epoch(conn, scope)
    row = conn.execute(text(_QA_NEWEST_ALERT_SQL), {"e": epoch}).mappings().one_or_none()
    if row:
        ref = dict(row["ref"] or {})
        st.alert_id = int(row["id"])
        st.alert_kind = str(ref.get("kind") or "detector")
        st.alert_reason = str(ref.get("rule") or "")
        # ⚠ ONE extra bounded read, and only when an alert exists: the watermark question
        # is meaningless without one, and `km status` runs this on every invocation.
        st.alert_acknowledged = st.alert_id <= acknowledged_alert_watermark(conn, scope)
    return st
