"""OI-340: invert the QA sitting's REJECT arm from its own verdict log (owner ruling (a)).

**Why this exists.** ``qa_sitting.render_item`` rendered the shared pack, whose closing
checklist asks the WORLD question ("Same real-world referent?"), while the keys mean
agree/disagree WITH THE MACHINE. On the merge arm the two questions coincide; on the
``reject_closes`` arm they invert. At the E-final relight sitting (2026-09-11,
``relight-2026-09-11-001``) the owner answered the referent question on every row, so the
whole reject arm is recorded upside down: 172 ``disagree`` rows are in truth CONFIRMATIONS
of the machine's reject (and were REOPENED by ``record_verdicts``), and the 9 ``agree``
rows are in truth MISSED MERGES that should have been reopened for a human.

This module re-states that arm as a re-sit under a fixed renderer would have left it:

* ``disagree`` (recorded ``effect='reopened'``) → the machine's reject is RE-CLOSED;
* ``agree`` (recorded ``effect='none'``) → the item is REOPENED, exactly as a disagree on
  a reject does, via :func:`km.review.qa_gate.record_verdicts`;
* ``unsure`` → untouched.

It is **not** an adjudication campaign: nothing is judged, no model is called, no merge is
applied. It restores machine decisions a human CONFIRMED, so D-IMPL-131 is untouched.

**Where the restored close comes from (the durable source, chosen deliberately).** The
reopen set ``status='open', decided_by=NULL, decided_at=NULL, decision=NULL`` and nothing
snapshots the row it overwrote. Two audit rows written inside the SAME close transaction
survive it (``writeback._close``):

* ``adjudication.decision`` — its ``actor`` column IS the ``decided_by`` the close wrote
  (``writeback`` passes one actor to both ``audit`` and ``_finalize``), its ``ts`` is
  within the same transaction as ``decided_at = now()``, and its ``ref`` carries every
  field of the decision jsonb except ``replicates`` (a count that was never audited);
* ``review.decide`` — carries the close's ``note`` (and a second reading of the same ts).

Both are verifiable in ``km_test`` because the test fixtures seed a REAL
``apply_decision_on`` close. The restored ``decision`` jsonb therefore carries a
``restored`` key naming this OI and the audit id it was rebuilt from: it is a restoration,
not a byte-identical resurrection, and the record says so.

**Records.** Each corrected item gets ONE ``adjudication_qa.correction`` audit row and ONE
APPENDED line in the verdict log carrying ``correction_of`` (the original row's
``decided_at``). The originals — log lines and ``adjudication_qa.verdict`` audit rows — are
never modified: the log is append-only and the audit log is immutable. The reopen's verdict
row is a HUMAN verdict under a MACHINE actor (``system:qa-correct:<actor>``): the judgement
is the owner's, taken at the sitting; this process only re-states it under the right key.

**The commit-then-crash gap, and how the next run closes it.** The audit rows commit and the
log lines are appended afterwards, so a crash in that gap leaves items corrected in the
database and absent from the log. The audit row is the authority, so the correction is NOT
redone — instead EVERY run (dry or applying) first BACK-FILLS the missing log lines from the
plan, which is a file-only, idempotent write. Without that, the gap would be permanent: the
durable reader would forever say "already corrected" and the log would forever disagree.

⚠ **What this does to the detector** (``qa.evaluate_window``). The re-close writes NO
``adjudication_qa.verdict`` row at all, and ``_WINDOW_SQL`` (``qa.py:557-565``) counts
VERDICT ROWS — every non-``unsure``, non-``refused:human_decided`` one — so the 172 inverted
disagreements stay in the window and the 9 reopens ADD rows to it: the pooled window reads
174 + 9 = 183 disagreements against a threshold of 14, not "9 extra". Alert row 267963 stays
tripped until the window rolls past epoch + 400 verdicts. That is accepted, not repaired:
writing 172 ``agree`` rows to move the number would be fabricating verdicts nobody gave. The
correction rows carry ``oi = 'OI-340'`` so a future last-verdict-per-item reader can exclude
or supersede them. **Rule 1c is untouched** — ``_RULE_1C_POOL_SQL`` (``qa.py:859-867``) is
``arm = 'merges'`` only.

**Refusals (nothing is written).** A manifest whose ``config_sha`` is not the live one; a
target item whose live state is not the state the plan expects — including an open item that
carries a ``decision`` (a human ``defer`` note, ``api.review._finalize``'s defer branch, the
same shape ``writeback`` screens as ``SKIPPED_HUMAN_TOUCHED``) and a reopen target closed by
anyone but THIS campaign's actor; a log with no rows for the arm; a re-close target with no
restorable close. A second ``--apply`` is not a refusal: it finds every item already
corrected and writes nothing (bar the log back-fill above).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import text

from km.claims.adjudication import actors as _actors
from km.claims.adjudication.writeback import DECISION_AUDIT_ACTION, GATE_SCOPE, REASON_REJECT
from km.common.jsonl import append_jsonl_lines, jsonl_lines
from km.review.qa_gate import QaVerdict, record_verdicts

#: The one audit action this module writes. One row per corrected item, and the durable
#: idempotency reader: the log append happens AFTER the commit, so a crash in that gap must
#: not make a second run re-correct an item.
CORRECTION_AUDIT_ACTION = "adjudication_qa.correction"

#: The open item this correction cites, in every audit row and every appended log line.
OI = "OI-340"

#: The ONLY arm this tool inverts. The merge arm is NOT affected by the renderer defect
#: (agree ≡ same referent there), so inverting it would corrupt a correct record — hence a
#: refusal rather than a flag.
SUPPORTED_ARMS: frozenset[str] = frozenset({"reject_closes"})

ACTION_RECLOSE = "re_close"
ACTION_REOPEN = "reopen"
ACTION_SKIP = "skip"

#: The status a machine close leaves behind (``api.review._CLOSE_STATUSES``).
MACHINE_CLOSE_STATUS = "auto_resolved"

#: How many audit ids past the ``adjudication.decision`` row the paired ``review.decide``
#: row may sit. `_close` writes them back to back in one transaction; the bracket exists so
#: the lookup is a PK range scan instead of a seq scan over the whole ledger (OI-201).
_DECIDE_WINDOW = 500


class CorrectionRefused(RuntimeError):
    """A precondition failed. Nothing has been written when this is raised."""


@dataclass(frozen=True)
class PlanItem:
    """One log row's disposition. ``action`` is what the corrector would DO."""

    item_id: str
    action: str
    original_verdict: str
    original_effect: str
    corrected_verdict: str = ""
    corrected_effect: str = ""
    reason: str = ""
    pair_key: str = ""
    signal_class: str = ""
    combined_claims: int = 0
    #: W8-5 lane Z (code review r1 m4): carried forward so the rewritten verdict stays in the
    #: detector window and pool its original was in.
    pair_script: str = ""
    note: str = ""
    #: The original row's ``decided_at`` — the appended line's ``correction_of``.
    original_decided_at: str = ""


@dataclass
class Plan:
    arm: str
    log_path: str
    items: list[PlanItem] = field(default_factory=list)
    #: item_ids that already carry a correction line IN THE LOG (the file-side reader).
    corrected_in_log: set[str] = field(default_factory=set)

    @property
    def targets(self) -> list[PlanItem]:
        return [i for i in self.items if i.action != ACTION_SKIP]


@dataclass
class CorrectionResult:
    applied: bool = False
    planned: int = 0
    already_corrected: int = 0
    re_closed: int = 0
    reopened: int = 0
    skipped: int = 0
    #: Log lines written for items the DATABASE already shows corrected — the crash-gap
    #: repair. File-only; it never implies a database write.
    log_backfilled: int = 0
    lines: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# the log (no database)
# ---------------------------------------------------------------------------
def read_log(path) -> tuple[list[dict], set[str]]:
    """``(original rows, item_ids already corrected)``.

    A correction line is any line carrying ``correction_of``; it is NEVER treated as an
    original (it would otherwise shadow the row it corrects — the log's read rule is
    last-line-wins per item). Originals are de-duplicated the way
    :func:`km.claims.adjudication.qa_sitting.load_log` does: the last one wins, because a
    resumed sitting can legitimately re-record an item.
    """
    p = Path(path)
    if not p.exists():
        raise CorrectionRefused(f"no verdict log at {p} — there is nothing to correct")
    originals: dict[str, dict] = {}
    corrected: set[str] = set()
    for line in jsonl_lines(p.read_text(encoding="utf-8")):
        if not line.strip():
            continue
        row = json.loads(line)
        iid = str(row.get("item_id") or "")
        # Key on the KEY's presence, not its truthiness: an original row whose `decided_at`
        # was empty produces a correction line with `correction_of: ""`, and a truthiness
        # test would read that correction back as an original — re-correcting a corrected
        # item forever.
        if "correction_of" in row or row.get("oi") == OI:
            corrected.add(iid)
            continue
        originals[iid] = row
    return list(originals.values()), corrected


def plan_from_log(log_path, arm: str) -> Plan:
    """The whole plan, computed from the LOG ALONE — no database, no config.

    This is what ``--plan-only`` prints. It is deliberately the same function the applying
    path uses, so the plan the operator reads is the plan that would run.
    """
    if arm not in SUPPORTED_ARMS:
        raise CorrectionRefused(
            f"unsupported arm {arm!r}; this tool inverts only {sorted(SUPPORTED_ARMS)} "
            "(the merge arm is not affected by the OI-340 renderer defect)"
        )
    rows, corrected = read_log(log_path)
    arm_rows = [r for r in rows if str(r.get("arm") or "") == arm]
    if not arm_rows:
        raise CorrectionRefused(
            f"{log_path}: no {arm!r} rows in this verdict log (it carries "
            f"{sorted({str(r.get('arm') or '?') for r in rows})}) — nothing to correct"
        )
    items = [_plan_item(r) for r in arm_rows]
    return Plan(arm=arm, log_path=str(log_path), items=items, corrected_in_log=corrected)


def _plan_item(row: dict) -> PlanItem:
    verdict = str(row.get("verdict") or "")
    effect = str(row.get("effect") or "")
    common = {
        "item_id": str(row.get("item_id") or ""),
        "original_verdict": verdict,
        "original_effect": effect,
        "pair_key": str(row.get("pair_key") or ""),
        "signal_class": str(row.get("signal_class") or ""),
        "combined_claims": int(row.get("combined_claims") or 0),
        "pair_script": str(row.get("pair_script") or ""),
        "note": str(row.get("note") or ""),
        "original_decided_at": str(row.get("decided_at") or ""),
    }
    if verdict == "disagree" and effect == "reopened":
        return PlanItem(
            action=ACTION_RECLOSE, corrected_verdict="agree", corrected_effect="none", **common
        )
    if verdict == "agree":
        return PlanItem(
            action=ACTION_REOPEN,
            corrected_verdict="disagree",
            corrected_effect="reopened",
            **common,
        )
    if verdict == "unsure":
        return PlanItem(action=ACTION_SKIP, reason="unsure decides nothing — untouched", **common)
    return PlanItem(
        action=ACTION_SKIP,
        reason=(
            f"verdict {verdict!r} with effect {effect!r} was not an inverted reopen — "
            "nothing was reversed, so there is nothing to restore"
        ),
        **common,
    )


def render_plan(plan: Plan, *, already: set[str] | None = None) -> str:
    """The dry-run transcript: one line per item, then the totals."""
    already = already or set()
    done = already | plan.corrected_in_log
    out = [f"arm {plan.arm} · log {plan.log_path} · {len(plan.items)} rows"]
    for it in plan.items:
        if it.item_id in done:
            out.append(f"  = {it.item_id}  ALREADY CORRECTED (skipped)")
        elif it.action == ACTION_SKIP:
            out.append(f"  · {it.item_id}  {it.original_verdict:<8} → untouched ({it.reason})")
        else:
            out.append(
                f"  → {it.item_id}  {it.original_verdict}/{it.original_effect or 'none'}"
                f" → {it.corrected_verdict}/{it.corrected_effect} [{it.action}]"
            )
    todo = [i for i in plan.targets if i.item_id not in done]
    out.append(
        f"  {len(todo)} to correct "
        f"({sum(1 for i in todo if i.action == ACTION_RECLOSE)} re-close, "
        f"{sum(1 for i in todo if i.action == ACTION_REOPEN)} reopen) · "
        f"{sum(1 for i in plan.items if i.action == ACTION_SKIP)} untouched · "
        f"{sum(1 for i in plan.items if i.item_id in done)} already corrected"
    )
    return "\n".join(out)


# ---------------------------------------------------------------------------
# the database side
# ---------------------------------------------------------------------------
def already_corrected(conn, item_ids: list[str]) -> set[str]:
    """Items that already carry a correction audit row — the DURABLE idempotency reader."""
    if not item_ids:
        return set()
    return {
        str(r[0])
        for r in conn.execute(
            text(
                "SELECT ref->>'item_id' FROM km.audit_log"
                f" WHERE action = '{CORRECTION_AUDIT_ACTION}' AND ref->>'item_id' = ANY(:i)"
            ),
            {"i": item_ids},
        )
    }


@dataclass(frozen=True)
class _Ready:
    """A target whose live state has been checked and whose restore fields are resolved."""

    item: PlanItem
    decided_by: str = ""
    decided_at: object = None
    decision: dict = field(default_factory=dict)


def _restore_source(conn, item_id: str) -> tuple[str, object, dict]:
    """``(decided_by, decided_at, decision)`` rebuilt from the close's own audit rows."""
    dec = (
        conn.execute(
            text(
                "SELECT id, ts, actor, ref FROM km.audit_log"
                f" WHERE action = '{DECISION_AUDIT_ACTION}' AND ref->>'item_id' = :i"
                f" AND ref->>'reason' = '{REASON_REJECT}' ORDER BY id DESC LIMIT 1"
            ),
            {"i": item_id},
        )
        .mappings()
        .one_or_none()
    )
    if dec is None:
        raise CorrectionRefused(
            f"item {item_id}: no '{DECISION_AUDIT_ACTION}' row with reason "
            f"'{REASON_REJECT}' — the close this correction would restore is not "
            "recoverable, so nothing is written for the whole run"
        )
    ref = dict(dec["ref"] or {})
    # ⚠ PK-BRACKETED, like `api/disagreements.py`'s `_ANCHOR_WINDOW`. There is no index on
    # `ref->>'item_id'` for `review.decide`, so the unbracketed form is a full seq scan
    # (~37 ms / 24,544 buffers) — ×172 inside ONE `FOR UPDATE` transaction. `_close` writes
    # its `review.decide` row immediately after the decision row in the SAME transaction
    # (ids 266924/266925 on the E-final corpus), so the next few ids are where it is; if it
    # is not there the note is simply empty, which is a cosmetic loss, never a wrong write.
    decide = (
        conn.execute(
            text(
                "SELECT ts, ref FROM km.audit_log WHERE id > CAST(:d AS bigint)"
                " AND id < CAST(:d AS bigint) + CAST(:w AS bigint)"
                " AND action = 'review.decide' AND ref->>'item_id' = :i"
                " AND ref->>'action' = 'reject' ORDER BY id LIMIT 1"
            ),
            {"i": item_id, "d": int(dec["id"]), "w": _DECIDE_WINDOW},
        )
        .mappings()
        .one_or_none()
    )
    note = str((dict(decide["ref"] or {}) if decide else {}).get("note") or "")
    decision = {
        "campaign_id": ref.get("campaign_id"),
        "reason": REASON_REJECT,
        "verdict": ref.get("action"),
        "confidence": ref.get("confidence"),
        "tier": ref.get("tier"),
        "override": ref.get("override"),
        "replicate_flip": ref.get("replicate_flip"),
        "action": "reject",
        "note": note,
        # Honest about what this row is. ``replicates`` (a count) was never audited and is
        # therefore absent rather than guessed.
        "restored": {"by": "qa-correct", "oi": OI, "from_audit_id": int(dec["id"])},
    }
    return str(dec["actor"] or ""), (decide["ts"] if decide else dec["ts"]), decision


def _prepare(
    conn, targets: list[PlanItem], *, campaign_actor: str, lock: bool = False
) -> list[_Ready]:
    """Check every target's LIVE state and resolve its restore fields, or refuse.

    Run whole-plan and BEFORE any write: a drifted item means a human has touched this
    arm since the sitting, and a partial correction is worse than none.

    ``lock`` takes ``FOR UPDATE`` on every target — always set on the WRITING path, so the
    state this checked is still the state when the update lands (``record_verdicts`` locks
    its own row the same way). The dry run reads without it.
    """
    ready: list[_Ready] = []
    suffix = " FOR UPDATE" if lock else ""
    for it in targets:
        row = (
            conn.execute(
                text(
                    "SELECT item_id, status, decided_by, decision FROM km.review_items"
                    f" WHERE item_id = :i{suffix}"
                ),
                {"i": it.item_id},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise CorrectionRefused(f"item {it.item_id}: no review item — nothing written")
        status, by = str(row["status"] or ""), row["decided_by"]
        if it.action == ACTION_RECLOSE:
            if status != "open" or by is not None:
                raise CorrectionRefused(
                    f"item {it.item_id}: expected the sitting's reopen "
                    f"(status='open', decided_by=NULL) but found status={status!r}, "
                    f"decided_by={by!r} — someone has decided it since. Nothing written."
                )
            if row["decision"] is not None:
                # ⚠ An OPEN item with a decision is a human DEFER note
                # (`api.review._finalize`'s defer branch, review.py:689-694 — it writes the
                # decision and leaves the row open, so the status/decided_by pair above
                # cannot see it). `writeback` screens exactly this shape as
                # SKIPPED_HUMAN_TOUCHED (writeback.py:222-224). Re-closing would overwrite
                # a person's note with a restored machine decision.
                raise CorrectionRefused(
                    f"item {it.item_id}: a human touched it since (decision is not NULL — "
                    "a defer note on an open item). Nothing written."
                )
            decided_by, decided_at, decision = _restore_source(conn, it.item_id)
            ready.append(
                _Ready(item=it, decided_by=decided_by, decided_at=decided_at, decision=decision)
            )
            continue
        # ACTION_REOPEN: the reject this sitting judged must still stand, and it must be
        # THIS CAMPAIGN'S — not merely "some machine actor". Reopening on top of a human is
        # the one thing `record_verdicts` refuses, and it refuses SILENTLY (a skip), which
        # would leave the log claiming a reopen that never happened; reopening a close some
        # OTHER campaign or system writer made would be undoing a decision this manifest
        # never put in front of the owner.
        if status != MACHINE_CLOSE_STATUS or str(by or "") != campaign_actor:
            raise CorrectionRefused(
                f"item {it.item_id}: expected this campaign's standing reject "
                f"(status={MACHINE_CLOSE_STATUS!r}, decided_by={campaign_actor!r}) but "
                f"found status={status!r}, decided_by={by!r} — nothing written."
            )
        ready.append(_Ready(item=it))
    return ready


def _append_log(log_path, item: PlanItem, *, actor: str) -> dict:
    """One appended line per corrected item. The originals are never rewritten."""
    row = {
        "item_id": item.item_id,
        "pair_key": item.pair_key,
        "arm": "reject_closes",
        "verdict": item.corrected_verdict,
        "note": item.note,
        "decided_at": datetime.now(UTC).isoformat(),
        "actor": actor,
        "signal_class": item.signal_class,
        "combined_claims": item.combined_claims,
        "pair_script": item.pair_script,
        "effect": item.corrected_effect,
        "correction_of": item.original_decided_at,
        "oi": OI,
    }
    # OI-1006: the OI-903 torn-tail guard (a torn last row stays one malformed line, never merged with this one).
    append_jsonl_lines(log_path, [json.dumps(row, ensure_ascii=False)])
    return row


def correct(  # noqa: PLR0913 - every argument is a term of the record this writes
    engine,
    *,
    manifest_path,
    log_path,
    arm: str,
    actor: str,
    reason: str,
    config_sha: str,
    header: dict,
    apply: bool = False,
) -> CorrectionResult:
    """Invert one arm of one sitting. DRY-RUN unless ``apply``; ONE transaction when it writes."""
    if not (reason or "").strip():
        raise CorrectionRefused("a correction needs a reason — it is the only durable why")
    plan = plan_from_log(log_path, arm)
    manifest_sha = str(header.get("config_sha") or "")
    if manifest_sha != config_sha:
        raise CorrectionRefused(
            f"REFUSING: this manifest was sat under config_sha {manifest_sha!r} but the "
            f"live configuration is {config_sha!r}. The verdicts being inverted were "
            "produced under a different configuration; restore it, or re-sit."
        )
    write_actor = f"system:qa-correct:{actor}"
    campaign_id = str(header.get("campaign_id") or "")
    campaign_actor = _actors.campaign_actor(campaign_id) if campaign_id else ""
    res = CorrectionResult(
        applied=apply,
        planned=len(plan.targets),
        skipped=sum(1 for i in plan.items if i.action == ACTION_SKIP),
    )
    with engine.connect() as probe:
        db_done = already_corrected(probe, [i.item_id for i in plan.targets])
        # The commit-then-crash gap (see the module docstring): corrected in the database,
        # absent from the log. File-only, idempotent, and done on EVERY run — the durable
        # reader would otherwise keep saying "already corrected" while the log never catches
        # up. Nothing here touches the database.
        missing = [
            i
            for i in plan.targets
            if i.item_id in db_done and i.item_id not in plan.corrected_in_log
        ]
        for it in missing:
            _append_log(log_path, it, actor=write_actor)
            plan.corrected_in_log.add(it.item_id)
        res.log_backfilled = len(missing)
        if missing:
            res.lines.append(
                f"{len(missing)} log lines back-filled for items already corrected in the "
                "database (a crash between the commit and the append). No database write."
            )
        done = db_done | plan.corrected_in_log
        todo = [i for i in plan.targets if i.item_id not in done]
        res.already_corrected = len(plan.targets) - len(todo)
        res.lines.append(render_plan(plan, already=done))
        if not todo:
            res.lines.append(
                f"nothing to do — all {len(plan.targets)} correctable {arm} items already "
                f"carry an '{CORRECTION_AUDIT_ACTION}' record. Nothing written."
            )
            return res
        if not apply:
            # raises on drift; this IS the dry run's check
            _prepare(probe, todo, campaign_actor=campaign_actor)
            res.lines.append(
                f"DRY RUN — nothing written to the database. Re-run with --apply to "
                f"correct {len(todo)} items."
            )
            return res

    corrected: list[PlanItem] = []
    with engine.begin() as conn:
        # Re-read INSIDE the writing transaction: the probe above ran on another connection.
        done2 = already_corrected(conn, [i.item_id for i in todo])
        todo = [i for i in todo if i.item_id not in done2]
        for r in _prepare(conn, todo, campaign_actor=campaign_actor, lock=True):
            _write_one(
                conn,
                r,
                actor=write_actor,
                reason=reason,
                manifest=str(manifest_path),
                campaign_id=campaign_id,
                config_sha=config_sha,
            )
            corrected.append(r.item)
            if r.item.action == ACTION_RECLOSE:
                res.re_closed += 1
            else:
                res.reopened += 1
    # After the commit, like the sitting's own append: the audit row is the authority on
    # what happened, the log is the record the operator reads.
    for it in corrected:
        _append_log(log_path, it, actor=write_actor)
    res.lines.append(
        f"APPLIED — {res.re_closed} re-closed, {res.reopened} reopened, "
        f"{res.skipped} untouched; {len(corrected)} audit rows and {len(corrected)} "
        f"appended log lines (actor {write_actor})."
    )
    return res


def _write_one(  # noqa: PLR0913 - the verdict row's identity fields are all contracts
    conn,
    ready: _Ready,
    *,
    actor: str,
    reason: str,
    manifest: str,
    campaign_id: str,
    config_sha: str,
) -> None:
    """The per-item write. Caller owns the transaction (it is ONE for the whole run)."""
    from km.api.deps import audit

    it = ready.item
    if it.action == ACTION_RECLOSE:
        conn.execute(
            text(
                "UPDATE km.review_items SET status = :st, decided_by = :by,"
                " decided_at = :at, decision = CAST(:d AS jsonb) WHERE item_id = :i"
            ),
            {
                "st": MACHINE_CLOSE_STATUS,
                "by": ready.decided_by,
                # ⚠ Not `now()`, and therefore not `api.review._finalize`: this restores a
                # close that happened at a known time, and stamping today's date would make
                # the machine plane look as if it had re-decided the item today.
                "at": ready.decided_at,
                "d": json.dumps(ready.decision, default=str),
                "i": it.item_id,
            },
        )
    else:
        # The reopen is `record_verdicts`' own, not a second writer's: same UPDATE, same
        # `adjudication_qa.verdict` row, same lock. `campaign_id` and `config_sha` are
        # stamped because the SITTING stamps them (real row 267761) — a verdict row missing
        # either is invisible to the readers that filter a pool by configuration or campaign.
        out = record_verdicts(
            conn,
            [
                QaVerdict(
                    item_id=it.item_id,
                    verdict="disagree",
                    arm="reject_closes",
                    note=it.note,
                    campaign_id=campaign_id,
                    extra={
                        "signal_class": it.signal_class,
                        "combined_claims": it.combined_claims,
                        "config_sha": config_sha,
                        "pair_script": it.pair_script,
                        "pair_key": it.pair_key,
                        "manifest": manifest,
                        "oi": OI,
                        "correction_of": it.original_decided_at,
                    },
                )
            ],
            scope=GATE_SCOPE,
            actor=actor,
        )
        if out.reopened != 1:
            # `record_verdicts` SKIPS silently when a human owns the item (it commits the
            # verdict row and declines the reopen), so the return value is the only
            # mechanism that can tell a reopen from a non-reopen. Raising here rolls the
            # WHOLE correction back rather than appending a log line claiming an effect
            # that did not happen.
            raise CorrectionRefused(
                f"item {it.item_id}: record_verdicts did not reopen it "
                f"(reopened={out.reopened}, skipped_human_decided="
                f"{out.skipped_human_decided}) — nothing written."
            )
    audit(
        conn,
        actor=actor,
        action=CORRECTION_AUDIT_ACTION,
        ref={
            "item_id": it.item_id,
            "original_verdict": it.original_verdict,
            "corrected_verdict": it.corrected_verdict,
            "original_effect": it.original_effect,
            "corrected_effect": it.corrected_effect,
            "manifest": manifest,
            "oi": OI,
            "reason": reason,
            "actor": actor,
            "pair_key": it.pair_key,
        },
    )


def plan_as_json(plan: Plan) -> str:
    return json.dumps([asdict(i) for i in plan.items], ensure_ascii=False, indent=2)
