"""The tension plane's ONLY writes: dismiss, revert-by-campaign, human reinstate (PLAN row T1.4).

Contract (CLAUDE.md invariant 3 / contract row 14 / the human route's own docstring,
``km.api.tensions``):

* the machine writes ``dismissed_spurious = true`` + ``updated_at`` and ONE audit row, nothing else —
  never ``status``, ``visibility``, ``ttype``, ``engine_rationale``, never a claim column;
* nothing here DELETEs (a grep pin in the tests walks this package);
* every write and its audit row commit in ONE transaction, under ``SELECT … FOR UPDATE``;
* a machine dismissal SKIPS a tension the halt predicate matches — the SAME BYTES as the OI-147 /
  OI-332 sweeps (``km.claims.renorm.HALT_PREDICATE_SQL``: user visibility, an existing dismissal, an
  adjudicated status, or ANY non-``system:`` ``tension.*`` audit row) — so a human touch anywhere on a
  tension ends the machine's say over it for good;
* a machine dismissal SKIPS a tension whose live poles no longer hash to the scored snapshot
  (``packs.pole_hash``; plan probe P4.5: a contradict re-run swaps poles under a kept dismissal);
* the machine's audit action is ``tension.machine_dismiss`` under a ``system:`` actor, so the burn-in
  precision reader counts it as a MACHINE dismissal and flips it to human-owned the moment a human
  ``tension.*`` row lands (``km.reports.precision._MACHINE_DISMISSAL_SQL``), and the audit row rides
  the ``audit_log_tension_actor_idx`` partial index.

Reversal: ``revert_campaign`` (machine, by campaign) and ``reinstate`` (HUMAN, one tension — r1 fold
F-M1: invariant 3's "audited and reversible" at the granularity a reviewer works at).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from km.claims.adjudication.actors import is_machine_actor
from km.claims.renorm import HALT_PREDICATE_SQL
from km.claims.tension_adjudication import verdicts as V
from km.claims.tension_adjudication.packs import pole_hash
from km.review.qa_gate import SCOPE_TENSION_PLANE

GATE_SCOPE = SCOPE_TENSION_PLANE
ACTOR_PREFIX = "system:llm-tension-adjudication:"
REVERT_ACTOR_PREFIX = "system:llm-tension-adjudication-revert:"
DISMISS_ACTION = "tension.machine_dismiss"
REVERT_ACTION = "tension.machine_revert"
REINSTATE_ACTION = "tension.reinstate"

DISMISSED = "dismissed"
SKIP_NOT_DISMISS = "skipped_not_dismiss"
SKIP_UNKNOWN = "skipped_unknown_tension"
SKIP_HALT = "skipped_halt_predicate"
SKIP_POLE_DRIFT = "skipped_pole_drift"
SKIP_OUT_OF_SCOPE = "skipped_out_of_certified_scope"
#: r2 MAJOR-1: the record was SCORED on a serve whose engine root is not the one required (a certified
#: apply requires the certificate's own root) — a decision made on foreign weights never applies.
SKIP_UNCERTIFIED_SERVE = "skipped_scored_on_uncertified_serve"


def campaign_actor(campaign_id: str) -> str:
    if not campaign_id or not campaign_id.replace("-", "").replace("_", "").isalnum():
        raise ValueError(f"campaign id must be [A-Za-z0-9_-]+ (got {campaign_id!r})")
    return ACTOR_PREFIX + campaign_id


def darken(conn, *, reason: str, actor: str, evidence: dict | None = None) -> int:
    """Write the ``tension_plane`` gate DARK (the canary-halt path). Never blocked."""
    from km.review import qa_gate

    return qa_gate.write(conn, GATE_SCOPE, "dark", reason=reason, actor=actor, evidence=evidence)


def require_lit(conn) -> None:
    from km.claims.adjudication.writeback import require_lit as _require_lit

    _require_lit(conn, scope=GATE_SCOPE)


_LOCK_SQL = text(
    "SELECT t.tension_id::text AS tension_id, t.pole_claims, t.dismissed_spurious,"
    f" {HALT_PREDICATE_SQL} AS halted, t.machine_state"
    " FROM km.tensions t WHERE t.tension_id = CAST(:t AS uuid) FOR UPDATE OF t"
)
_DISMISS_SQL = text(
    "UPDATE km.tensions SET dismissed_spurious = true, updated_at = now()"
    " WHERE tension_id = CAST(:t AS uuid) AND dismissed_spurious = false"
)
_UNDISMISS_SQL = text(
    "UPDATE km.tensions SET dismissed_spurious = false, updated_at = now()"
    " WHERE tension_id = CAST(:t AS uuid) AND dismissed_spurious = true"
)
_AUDIT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"
)
#: The newest ``tension.*`` audit row on one tension — keyed so the 0035 partial index serves it.
_NEWEST_TENSION_AUDIT_SQL = text(
    "SELECT id, actor, action, ref FROM km.audit_log a"
    " WHERE a.ref ? 'tension_id' AND a.ref ->> 'tension_id' = :t AND a.action LIKE 'tension.%'"
    " ORDER BY id DESC LIMIT 1"
)
#: The campaign's machine dismissals — the predicate carries the partial index's own qualifiers so
#: the read is a scan of the (small) tension-audit index, never of ``km.audit_log`` (OI-201).
_CAMPAIGN_DISMISSALS_SQL = text(
    "SELECT id, ref ->> 'tension_id' AS tension_id FROM km.audit_log a"
    " WHERE a.ref ? 'tension_id' AND a.action LIKE 'tension.%'"
    " AND a.action = :ac AND a.ref ->> 'campaign_id' = :c ORDER BY id"
)


def _audit(conn, actor: str, action: str, ref: dict[str, Any]) -> int:
    return int(
        conn.execute(
            _AUDIT_SQL, {"a": actor, "ac": action, "r": json.dumps(ref, ensure_ascii=False)}
        ).scalar_one()
    )


@dataclass
class ApplyStats:
    counts: dict[str, int] = field(default_factory=dict)
    dismissed_ids: list[str] = field(default_factory=list)

    def add(self, outcome: str) -> None:
        self.counts[outcome] = self.counts.get(outcome, 0) + 1


def apply_record(  # noqa: PLR0913 - every argument is a term of the audit record
    conn,
    rec: dict[str, Any],
    *,
    campaign_id: str,
    marker: str,
    config_sha: str,
    producer_sha: str,
    live_root: str,
    in_scope: bool = True,
    require_scored_root: str | None = None,
) -> str:
    """Apply ONE decision record inside the caller's transaction. Returns the outcome.

    ``rec`` is a decision-log row (``campaign.score``): ``tension_id``, ``pole_hash``, ``action``,
    ``verdicts``, ``reasons``, ``ttype``, ``pair_script``. The caller has already passed the
    certificate check (``certified.assert_apply_permitted``) and holds the gate lit.

    ``require_scored_root`` (r2 MAJOR-1) — a CERTIFIED apply passes ``TENSION_CERTIFIED_ROOT``: a record
    whose stamped scoring root differs (scored under a lifted door) is SKIPPED, never applied as certified.
    """
    if rec.get("action") != V.ACTION_DISMISS:
        return SKIP_NOT_DISMISS
    if require_scored_root is not None:
        from km.claims.tension_adjudication.certified import record_serve_root

        if record_serve_root(rec) != require_scored_root:
            return SKIP_UNCERTIFIED_SERVE
    if not in_scope:
        return SKIP_OUT_OF_SCOPE
    row = conn.execute(_LOCK_SQL, {"t": rec["tension_id"]}).mappings().one_or_none()
    if row is None:
        return SKIP_UNKNOWN
    if (
        row["halted"] or row["machine_state"] is not None
    ):  # K3 lane L5: the conflict plane has settled it
        return SKIP_HALT
    if pole_hash(row["pole_claims"]) != rec.get("pole_hash"):
        return SKIP_POLE_DRIFT
    n = conn.execute(_DISMISS_SQL, {"t": rec["tension_id"]}).rowcount
    if n != 1:  # the lock makes this unreachable; refuse loudly rather than audit a no-op
        raise RuntimeError(f"tension {rec['tension_id']}: dismiss touched {n} rows")
    _audit(
        conn,
        campaign_actor(campaign_id),
        DISMISS_ACTION,
        {
            "tension_id": rec["tension_id"],
            "campaign_id": campaign_id,
            "certified": marker == "certified",
            "marker": marker,
            "config_sha": config_sha,
            "producer_sha": producer_sha,
            "serve_root": live_root,
            "pole_hash": rec["pole_hash"],
            "pole_claims": list(row["pole_claims"]),
            "ttype": rec.get("ttype"),
            "pair_script": rec.get("pair_script"),
            "verdicts": rec.get("verdicts"),
            "reasons": rec.get("reasons"),
        },
    )
    return DISMISSED


@dataclass
class RevertResult:
    reverted: list[str] = field(default_factory=list)
    skipped_human_or_later: list[str] = field(default_factory=list)
    skipped_not_dismissed: list[str] = field(default_factory=list)


def revert_campaign(conn, campaign_id: str, *, apply: bool = False) -> RevertResult:
    """Un-dismiss every tension this campaign dismissed, unless something touched it LATER.

    A tension is reverted only when the campaign's ``tension.machine_dismiss`` row is still the
    NEWEST ``tension.*`` row on it (a later human act owns it; a later campaign reverts its own) and
    it is still dismissed. Dry-run unless ``apply``; the caller owns the transaction.
    """
    res = RevertResult()
    rows = conn.execute(_CAMPAIGN_DISMISSALS_SQL, {"ac": DISMISS_ACTION, "c": campaign_id}).all()
    for audit_id, tid in rows:
        newest = conn.execute(_NEWEST_TENSION_AUDIT_SQL, {"t": tid}).mappings().one()
        if newest["id"] != audit_id:
            res.skipped_human_or_later.append(tid)
            continue
        cur = conn.execute(
            text(
                "SELECT dismissed_spurious FROM km.tensions WHERE tension_id = CAST(:t AS uuid)"
                " FOR UPDATE"
            ),
            {"t": tid},
        ).scalar_one_or_none()
        if not cur:
            res.skipped_not_dismissed.append(tid)
            continue
        if apply:
            conn.execute(_UNDISMISS_SQL, {"t": tid})
            _audit(
                conn,
                REVERT_ACTOR_PREFIX + campaign_id,
                REVERT_ACTION,
                {"tension_id": tid, "campaign_id": campaign_id, "reverts_audit_id": audit_id},
            )
        res.reverted.append(tid)
    return res


class ReinstateRefused(ValueError):
    pass


def reinstate(conn, tension_id: str, *, actor: str, reason: str) -> int:
    """HUMAN reinstate of ONE dismissed tension (fold F-M1). Returns the audit id.

    Refuses a machine actor (this is the human route) and a tension that is not dismissed. Its
    ``tension.reinstate`` row is a non-``system:`` ``tension.*`` row, so the halt predicate then
    excludes the tension from every later machine touch (the human owns it).
    """
    if not actor or is_machine_actor(actor):
        raise ReinstateRefused(f"reinstate is a HUMAN act — refusing actor {actor!r}")
    if not (reason or "").strip():
        raise ReinstateRefused("a reinstate needs a reason — it is the only durable why")
    cur = conn.execute(
        text(
            "SELECT dismissed_spurious FROM km.tensions WHERE tension_id = CAST(:t AS uuid)"
            " FOR UPDATE"
        ),
        {"t": str(tension_id)},
    ).scalar_one_or_none()
    if cur is None:
        raise ReinstateRefused(f"unknown tension {tension_id}")
    if not cur:
        raise ReinstateRefused(f"tension {tension_id} is not dismissed — nothing to reinstate")
    conn.execute(_UNDISMISS_SQL, {"t": str(tension_id)})
    from km.graph.conflicts.acts import release_to_person

    release_to_person(
        conn, tension_id
    )  # K3 lane L5: the person takes the row from the conflict plane too
    return _audit(
        conn, actor, REINSTATE_ACTION, {"tension_id": str(tension_id), "reason": reason.strip()}
    )


def verify_clean(conn, campaign_id: str) -> list[str]:
    """Tensions this campaign dismissed that are STILL dismissed by it (newest row = its dismiss).

    Empty after a full ``revert_campaign(apply=True)`` — the proof step of the rehearsal leg.
    """
    out = []
    rows = conn.execute(_CAMPAIGN_DISMISSALS_SQL, {"ac": DISMISS_ACTION, "c": campaign_id}).all()
    for audit_id, tid in rows:
        newest = conn.execute(_NEWEST_TENSION_AUDIT_SQL, {"t": tid}).mappings().one()
        dismissed = conn.execute(
            text("SELECT dismissed_spurious FROM km.tensions WHERE tension_id = CAST(:t AS uuid)"),
            {"t": tid},
        ).scalar_one_or_none()
        if newest["id"] == audit_id and dismissed:
            out.append(tid)
    return out
