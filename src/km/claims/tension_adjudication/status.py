"""OI-380 T4 — the tension plane's standing surfaces: the pole-drift DETECTOR and the ``km status``
lines (plan ``eval/reports/session-109/lanes/oi380/PLAN.txt`` row T4 items 1-2; built session 132,
lane T380).

**Reads are read-only; two audited acts write.** ``km status`` and ``km tension-adjudicate drift`` only READ. The
detector PERSISTS what it sees through ONE act, ``km tension-adjudicate drift --record`` (``record_drift``): one
idempotent ``tension_plane.pole_drift_alert`` audit row per drifted machine dismissal — the entity-merge plane's
``adjudication.alert`` precedent (``km.claims.adjudication.qa`` ALERT_AUDIT_ACTION / ALERT_ACK_AUDIT_ACTION), chosen over a
degradation-registry class because this is a PLANE DETECTOR with an administrator's acknowledge act (design
docs/plans/wave-8/w8-3/lane-A-oi380-tension-adjudicator-design.md "a standing detector with an acknowledge act"), while the
registry catalogues silent fail-safe degradations of pipeline OUTPUT (km health lockstep). The administrator disposes of an
alert with ``km tension-adjudicate drift-ack`` (``acknowledge_drift_alert``: one audited
``tension_plane.pole_drift_alert_acknowledged`` row, a HUMAN act). Nothing here reverts or darkens (D-IMPL-200 / owner
ruling session 46: plane-problem detection notifies the admin, who decides).

WHERE DETECTION IS EMITTED (trade-off, Fable code r1 MAJOR-1): the drift HAPPENS inside the contradict upsert, which could
emit at that moment — but ``km.claims.contradict`` is the producer the certificate pins by content sha (``config.producer_sha``
walks it), so any edit there moves the engine identity and forces a re-certification, and the upsert runs inside every
contradict job's stage transaction. Detection is therefore a CLI act (``drift --record``) run by the operator — after a
contradict pass, before / after a campaign, at a sitting. The cost: a drift is PERSISTED only when that act runs; ``km
status`` still COUNTS live drift on every render and names how many are "not yet recorded", so nothing is invisible.

MACHINE-HELD — a tension whose NEWEST ``tension.*`` audit row is a ``tension.machine_dismiss`` and that
is still ``dismissed_spurious``. The same "newest row" rule ``writeback.revert_campaign`` uses: a later
human act (dismiss-spurious, reinstate, acknowledge, …) or a later machine revert takes the tension out
of the machine's hands, so it is no longer the machine's dismissal to answer for.

POLE DRIFT — a machine-held tension whose LIVE ``pole_claims`` no longer hash
(``packs.pole_hash``) to the ``pole_hash`` the dismissal row recorded. Plan probe P4.5: a contradict
re-run keeps ``dismissed_spurious`` (the upsert never clears it) and swaps ``pole_claims`` under it,
so the dismissal now silences a pair nobody — machine or human — judged. Every remedy is an existing,
audited act and each one clears the LIVE count by moving ownership: the admin KEEPS it (a human
``POST /tensions/{id}/dismiss-spurious``, now human-owned), REINSTATES it
(``km tension-adjudicate reinstate``) or REVERTS the campaign (``km tension-adjudicate revert``). A recorded alert stays
"unacknowledged" until ``drift-ack`` disposes of it — the record that a drift was seen outlives the remedy.

Query cost (OI-201): the held read is THREE bounded statements (``HELD_SQL_TEXTS``) — the machine
dismissal rows off the 0035 partial index (``audit_log_tension_actor_idx``: ``ref ? 'tension_id' AND
action LIKE 'tension.%'``, qualifiers carried verbatim so the planner can prove the predicate); the newest
``tension.*`` row per candidate as an Index Cond on that index's leading expression; the live tensions by
primary key. Plans pinned by ``tests/integration/test_tension_plane_status.py``; the reading of record ON KM is the
lane's EXPLAIN eval/reports/session-132/t380/probes/b1_tension_census.explain.out (and Fable code r1's EXPLAIN ANALYZE).
SCALING: the reads grow with the LIFETIME count of ``tension.machine_dismiss`` rows (one ANY(...) over every dismissed id,
one pole hash per held row in Python): measured cheap at 3,000 ids (Fable r1 E2: 0.3 ms index-side, 5.6 ms heap-side).
Above ``HELD_CAP`` dismissal rows the held read REFUSES (``HeldCapExceeded``; km status renders it as one ``unreadable``
WARN row) so OI-201 stays explicit when campaigns accumulate — raise the cap only with a fresh EXPLAIN on the store.
The alert stream is read through migration 0058's partial index (``action LIKE 'tension_plane.%'``), kept out of 0035's
``tension.%`` index so an alert never becomes the "newest tension.* row" of a tension.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from km.claims.tension_adjudication import certified as Z
from km.claims.tension_adjudication.packs import pole_hash
from km.claims.tension_adjudication.writeback import (
    DISMISS_ACTION,
    GATE_SCOPE,
    REINSTATE_ACTION,
    REVERT_ACTION,
)

#: The alert stream (migration 0058). NOT a ``tension.%`` action, on purpose (module docstring).
ALERT_ACTION = "tension_plane.pole_drift_alert"
ALERT_ACK_ACTION = "tension_plane.pole_drift_alert_acknowledged"
ALERT_PREFIX_QUALIFIER = "a.action LIKE 'tension_plane.%'"
#: The held read refuses above this many lifetime machine-dismissal rows (MINOR-2).
HELD_CAP = 100_000


class HeldCapExceeded(RuntimeError):
    """More machine-dismissal rows than ``HELD_CAP``: the held read refuses rather than run unbounded."""


class DriftActRefused(ValueError):
    """A pole-drift act (``drift --record`` or ``drift-ack``) was refused and NOTHING was written. ONE class for both
    acts (Fable code r2 MINOR-2: it was named for the ack only), so one outage row covers them."""


#: ``km status`` line statuses — bare strings so this module does not import the CLI.
STATUS_OK = "OK"
STATUS_WARN = "WARN"
DETAIL_MAX = 240

LINE_LABELS = (
    "tension plane gate",
    "tension certificate",
    "tension producer",
    "tension machine dismissals",
    "tension pole drift",
)

#: Step 1 — every machine dismissal row. The 0035 partial index's qualifiers are carried verbatim so the
#: planner can prove the predicate; the read is a scan of that (small) index, the same shape as
#: ``writeback._CAMPAIGN_DISMISSALS_SQL``.
HELD_DISMISSALS_SQL_TEXT = (
    "SELECT a.id AS audit_id, a.ref ->> 'tension_id' AS tension_id,"
    " a.ref ->> 'campaign_id' AS campaign_id, a.ref ->> 'pole_hash' AS pole_hash,"
    " COALESCE((a.ref ->> 'certified')::boolean, false) AS certified"
    " FROM km.audit_log a"
    " WHERE a.ref ? 'tension_id' AND a.action LIKE 'tension.%'"
    f" AND a.action = '{DISMISS_ACTION}'"
    " ORDER BY a.id LIMIT :cap"
)
#: Step 2 — the NEWEST tension.* row per candidate tension: an Index Cond on the index's leading
#: expression (``ref ->> 'tension_id' = ANY(...)``), never a per-row join filter (a single-statement
#: anti-join was planned on km as a nested loop FILTERING the whole index per outer row — seen in the lane's first
#: EXPLAIN run, not retained; eval/reports/session-132/t380/REPORT.txt part A).
HELD_NEWEST_SQL_TEXT = (
    "SELECT b.ref ->> 'tension_id' AS tension_id, max(b.id) AS newest FROM km.audit_log b"
    " WHERE b.ref ? 'tension_id' AND b.action LIKE 'tension.%'"
    " AND b.ref ->> 'tension_id' = ANY(CAST(:ids AS text[]))"
    " GROUP BY b.ref ->> 'tension_id'"
)
#: Step 3 — the live rows, by primary key.
HELD_TENSIONS_SQL_TEXT = (
    "SELECT tension_id::text AS tension_id, dismissed_spurious, pole_claims FROM km.tensions"
    " WHERE tension_id = ANY(CAST(:ids AS uuid[]))"
)
HELD_SQL_TEXTS = (HELD_DISMISSALS_SQL_TEXT, HELD_NEWEST_SQL_TEXT, HELD_TENSIONS_SQL_TEXT)

_COUNTS_SQL = text(
    "SELECT a.action, count(*) AS n,"
    " count(DISTINCT a.ref ->> 'campaign_id') FILTER (WHERE a.action = :d) AS campaigns"
    " FROM km.audit_log a"
    " WHERE a.ref ? 'tension_id' AND a.action LIKE 'tension.%'"
    " AND a.action IN (:d, :r, :i) GROUP BY a.action"
)


@dataclass(frozen=True)
class Held:
    tension_id: str
    audit_id: int
    campaign_id: str
    certified: bool
    pole_hash_at_dismiss: str
    live_pole_hash: str

    @property
    def drifted(self) -> bool:
        return self.pole_hash_at_dismiss != self.live_pole_hash


def machine_held(conn) -> list[Held]:
    """Every machine-held dismissal (module docstring), oldest first. Three bounded reads."""
    dis = list(conn.execute(text(HELD_DISMISSALS_SQL_TEXT), {"cap": HELD_CAP + 1}).mappings())
    if len(dis) > HELD_CAP:
        raise HeldCapExceeded(
            f"more than {HELD_CAP} tension.machine_dismiss rows — the held read refuses (OI-201); re-EXPLAIN on this "
            "store and raise status.HELD_CAP deliberately"
        )
    ids = sorted({str(r["tension_id"]) for r in dis})
    if not ids:
        return []
    newest = {
        str(r["tension_id"]): int(r["newest"])
        for r in conn.execute(text(HELD_NEWEST_SQL_TEXT), {"ids": ids}).mappings()
    }
    live = {
        str(r["tension_id"]): r
        for r in conn.execute(text(HELD_TENSIONS_SQL_TEXT), {"ids": ids}).mappings()
    }
    out = []
    for r in dis:
        tid, aid = str(r["tension_id"]), int(r["audit_id"])
        row = live.get(tid)
        if newest.get(tid) != aid or row is None or not row["dismissed_spurious"]:
            continue  # a later tension.* row owns it, or it is no longer dismissed
        out.append(
            Held(
                tension_id=tid,
                audit_id=aid,
                campaign_id=str(r["campaign_id"] or ""),
                certified=bool(r["certified"]),
                pole_hash_at_dismiss=str(r["pole_hash"] or ""),
                live_pole_hash=pole_hash(list(row["pole_claims"] or [])),
            )
        )
    return out


def pole_drift(conn) -> list[Held]:
    """THE DETECTOR: machine-held dismissals whose live poles moved since the machine dismissed them."""
    return [h for h in machine_held(conn) if h.drifted]


_ALERTS_SQL = text(
    f"SELECT a.id, a.ref FROM km.audit_log a WHERE {ALERT_PREFIX_QUALIFIER} AND a.action = :ac ORDER BY a.id"
)
#: Fable code r2 MINOR-3: the cast is QUALIFIED — one hand-written ack row with a non-numeric alert_id is skipped,
#: never a cast error that blanks the whole km status block.
_ACKED_SQL = text(
    f"SELECT DISTINCT (a.ref ->> 'alert_id')::bigint AS alert_id FROM km.audit_log a"
    f" WHERE {ALERT_PREFIX_QUALIFIER} AND a.action = :ac AND (a.ref ->> 'alert_id') ~ '^[0-9]{{1,18}}$'"
)
_ALERT_BY_ID_SQL = text("SELECT id, action, ref FROM km.audit_log WHERE id = :i")
_INSERT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"
)


def _alert_identity(ref: Mapping[str, Any]) -> tuple[str, int, str]:
    return (
        str(ref.get("drift_tension_id") or ""),
        int(ref.get("dismiss_audit_id") or 0),
        str(ref.get("live_pole_hash") or ""),
    )


ALERT_INDEX = "audit_log_tension_plane_alert_idx"


def alert_index_present(conn) -> bool:
    """True when migration 0058's partial index exists (catalog read)."""
    return bool(
        conn.execute(
            text("SELECT 1 FROM pg_indexes WHERE schemaname = 'km' AND indexname = :n"),
            {"n": ALERT_INDEX},
        ).scalar_one_or_none()
    )


def drift_alerts(conn) -> list[tuple[int, dict]]:
    """Every recorded pole-drift alert, oldest first (index-backed: migration 0058)."""
    return [
        (int(i), dict(r or {})) for i, r in conn.execute(_ALERTS_SQL, {"ac": ALERT_ACTION}).all()
    ]


def acknowledged_alert_ids(conn) -> set[int]:
    return {
        int(r[0])
        for r in conn.execute(_ACKED_SQL, {"ac": ALERT_ACK_ACTION}).all()
        if r[0] is not None
    }


def record_drift(conn, *, actor: str) -> list[int]:
    """THE DETECTOR'S WRITE: one ``tension_plane.pole_drift_alert`` row per drifted machine-held dismissal not yet
    recorded. Idempotent by identity ``(tension, dismissal audit id, live pole hash)``: a second run over the same
    drift writes nothing; the SAME dismissal drifting AGAIN (a new live pole hash) is a new alert. Runs on the
    caller's transaction. Returns the NEW alert ids."""
    if not (actor or "").strip():
        raise DriftActRefused("drift --record needs an --actor (who ran the detector)")
    seen = {_alert_identity(ref) for _, ref in drift_alerts(conn)}
    out = []
    for h in pole_drift(conn):
        ident = (h.tension_id, h.audit_id, h.live_pole_hash)
        if ident in seen:
            continue
        ref = {
            "kind": "pole_drift",
            "drift_tension_id": h.tension_id,
            "dismiss_audit_id": h.audit_id,
            "campaign_id": h.campaign_id,
            "certified": h.certified,
            "pole_hash_at_dismiss": h.pole_hash_at_dismiss,
            "live_pole_hash": h.live_pole_hash,
        }
        aid = conn.execute(
            _INSERT_SQL, {"a": actor, "ac": ALERT_ACTION, "r": json.dumps(ref, sort_keys=True)}
        ).scalar_one()
        out.append(int(aid))
        seen.add(ident)
    return out


def acknowledge_drift_alert(
    conn, *, alert_id: int, actor: str, reason: str, apply: bool = False
) -> dict[str, Any]:
    """The administrator's DISPOSAL of ONE pole-drift alert (a HUMAN act). Dry-run unless ``apply``.

    Refuses, before any write: a machine actor; an empty reason (the reason IS the record); an id that is not a
    ``tension_plane.pole_drift_alert`` row. Re-acknowledging writes nothing and says so (idempotent). The alert row
    itself is never touched: the record that the drift was seen stands.
    """
    from km.claims.adjudication.actors import is_machine_actor

    if not actor or is_machine_actor(actor):
        raise DriftActRefused(f"drift-ack is a HUMAN act — refusing actor {actor!r}")
    if not (reason or "").strip():
        raise DriftActRefused(
            "--reason is required: an acknowledgement without one is unreviewable"
        )
    row = conn.execute(_ALERT_BY_ID_SQL, {"i": int(alert_id)}).mappings().one_or_none()
    if row is None or row["action"] != ALERT_ACTION:
        got = "no such audit row" if row is None else f"a {row['action']!r} row"
        raise DriftActRefused(f"audit id {alert_id} is {got}, not a {ALERT_ACTION!r} alert")
    ref = dict(row["ref"] or {})
    already = int(alert_id) in acknowledged_alert_ids(conn)
    out: dict[str, Any] = {
        "alert_id": int(alert_id),
        "drift_tension_id": ref.get("drift_tension_id"),
        "reason": reason.strip(),
        "actor": actor,
        "already_acknowledged": already,
        "applied": False,
        "audit_id": None,
    }
    if already or not apply:
        return out
    out["audit_id"] = int(
        conn.execute(
            _INSERT_SQL,
            {
                "a": actor,
                "ac": ALERT_ACK_ACTION,
                "r": json.dumps(
                    {
                        "alert_id": int(alert_id),
                        "drift_tension_id": ref.get("drift_tension_id"),
                        "reason": reason.strip(),
                    },
                    sort_keys=True,
                ),
            },
        ).scalar_one()
    )
    out["applied"] = True
    return out


def dismissal_counts(conn) -> dict[str, int]:
    """Lifetime counts off the audit stream: machine dismissals applied (and in how many campaigns),
    machine reverts, human reinstates."""
    out = {"applied": 0, "campaigns": 0, "reverted": 0, "reinstated": 0}
    rows = conn.execute(
        _COUNTS_SQL, {"d": DISMISS_ACTION, "r": REVERT_ACTION, "i": REINSTATE_ACTION}
    ).mappings()
    for r in rows:
        if r["action"] == DISMISS_ACTION:
            out["applied"] = int(r["n"])
            out["campaigns"] = int(r["campaigns"] or 0)
        elif r["action"] == REVERT_ACTION:
            out["reverted"] = int(r["n"])
        elif r["action"] == REINSTATE_ACTION:
            out["reinstated"] = int(r["n"])
    return out


@dataclass
class PlaneStatus:
    gate_status: str | None  # 'lit' | 'dark' | None (no row = DARK)
    gate_reason: str
    certified_config_sha: str | None
    live_config_sha: str
    certified_producer_sha: str | None
    live_producer_sha: str
    database: str
    config_error: str = ""
    applied: int = 0
    campaigns: int = 0
    reverted: int = 0
    reinstated: int = 0
    held: int = 0
    held_certified: int = 0
    drifted: tuple[str, ...] = field(default_factory=tuple)
    drift_recorded: int = 0  # live drifted rows that already carry an alert
    alerts_unacked: int = 0
    alert_index_missing: bool = False
    dismissals_error: str = ""
    read_error: str = ""
    #: K3 lane L5: the conflict plane's own rows (km.graph.conflicts.status); none while its acts are off
    conflict_rows: tuple[tuple[str, str, str], ...] = ()


def _dismissal_reads(conn):
    """The DB reads behind the two dismissal rows. A merged reader of a migration not yet applied to km is a live
    hazard (CLAUDE.md, session 123): without 0058's index the alert reads are seq scans of the whole audit log on every
    km status render — so they are SKIPPED and the row says so, never run unbounded."""
    held = machine_held(conn)
    counts = dismissal_counts(conn)
    index_ok = alert_index_present(conn)
    alerts = drift_alerts(conn) if index_ok else []
    acked = acknowledged_alert_ids(conn) if index_ok else set()
    return held, counts, index_ok, alerts, acked


def read_plane_status(
    conn, *, toml: Mapping[str, Any], effective_toml: Mapping[str, Any]
) -> PlaneStatus:
    """The DB + identity half of the ``Tension plane:`` block. Writes nothing.

    ``toml`` is km.toml (the plane's scoring configuration is km.toml-only); ``effective_toml`` is the
    km.config-overlaid view the contradict stage runs on (r2 M-2: the ENGINE identity hashes it).
    """
    from km.claims.tension_adjudication.config import TensionConfig, producer_sha
    from km.graph.conflicts import status as conflict_status
    from km.review import qa_gate

    db = str(conn.execute(text("SELECT current_database()")).scalar_one())
    g = qa_gate.effective(conn, GATE_SCOPE)
    cfg_err, live_cfg = "", ""
    try:
        live_cfg = TensionConfig.load(toml).scoring_sha()
    except (ValueError, KeyError, OSError) as exc:
        cfg_err = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
    # Fable code r2 NIT-2: the dismissal / drift reads run under a SAVEPOINT; a failure there (the HELD_CAP refusal,
    # a bad row) fails only the two dismissal rows, and the gate / certificate / producer rows still render.
    dis_err = ""
    held: list[Held] = []
    counts = {"applied": 0, "campaigns": 0, "reverted": 0, "reinstated": 0}
    alerts: list[tuple[int, dict]] = []
    acked: set[int] = set()
    index_ok = True
    conn.execute(text("SAVEPOINT tension_plane_dismissals"))
    try:
        held, counts, index_ok, alerts, acked = _dismissal_reads(conn)
        conn.execute(text("RELEASE SAVEPOINT tension_plane_dismissals"))
    except (HeldCapExceeded, SQLAlchemyError) as exc:
        conn.execute(text("ROLLBACK TO SAVEPOINT tension_plane_dismissals"))
        dis_err = (str(exc).splitlines() or [type(exc).__name__])[0]
    idents = {_alert_identity(ref) for _, ref in alerts}
    drifted = [h for h in held if h.drifted]
    return PlaneStatus(
        conflict_rows=tuple(conflict_status.rows(conn, toml)),
        dismissals_error=dis_err,
        alert_index_missing=not index_ok,
        gate_status=None if g is None else str(g.status),
        gate_reason="" if g is None else str(g.reason or ""),
        certified_config_sha=Z.TENSION_CERTIFIED_CONFIG_SHA,
        live_config_sha=live_cfg,
        certified_producer_sha=Z.TENSION_CERTIFIED_PRODUCER_SHA,
        live_producer_sha=producer_sha(effective_toml),
        database=db,
        config_error=cfg_err,
        held=len(held),
        held_certified=sum(1 for h in held if h.certified),
        drifted=tuple(h.tension_id for h in drifted),
        drift_recorded=sum(
            1 for h in drifted if (h.tension_id, h.audit_id, h.live_pole_hash) in idents
        ),
        alerts_unacked=sum(1 for i, _ in alerts if i not in acked),
        applied=counts["applied"],
        campaigns=counts["campaigns"],
        reverted=counts["reverted"],
        reinstated=counts["reinstated"],
    )


def _cut(s: str) -> str:
    return s if len(s) <= DETAIL_MAX else s[: DETAIL_MAX - 1] + "…"


def status_lines(st: PlaneStatus) -> list[tuple[str, str, str]]:
    """``(status, label, detail)`` rows for ``km status``'s ``Tension plane:`` block. Pure.

    The SAFE posture — DARK with no certificate — reads OK: it is the ruled state until stage 2 certifies
    (invariant 3), and a permanent WARN would train the operator to ignore the block. Every state that
    is NOT ruled (lit without a certificate, a moved identity, a drifted dismissal, an uncertified
    machine dismissal on ``km``) reads WARN with the lever named. WARN-only: never a ``problems`` count.
    """
    if st.read_error:
        return [(STATUS_WARN, "tension plane", _cut(f"unreadable: {st.read_error}"))]
    has_cert = st.certified_config_sha is not None
    lit = st.gate_status == "lit"
    rows: list[tuple[str, str, str]] = []

    if not has_cert:
        rows.append(
            (
                STATUS_WARN,
                "tension plane gate",
                _cut(
                    f"LIT ({st.gate_reason}) but no certificate exists — every certified apply still "
                    "refuses; darken it: km tension-adjudicate gate --dark --actor <you> --reason '…'"
                ),
            )
            if lit
            else (
                STATUS_OK,
                "tension plane gate",
                "DARK — no certificate; this plane (OI-380) acts on no tension (invariant 3)",
            )
        )
    else:
        rows.append(
            (STATUS_OK, "tension plane gate", _cut(f"LIT — {st.gate_reason}"))
            if lit
            else (
                STATUS_WARN,
                "tension plane gate",
                _cut(
                    f"DARK — the certified plane is not dismissing ({st.gate_reason or 'no gate row'})"
                ),
            )
        )

    if st.config_error:
        rows.append((STATUS_WARN, "tension certificate", _cut(f"UNLOADABLE — {st.config_error}")))
    elif not has_cert:
        rows.append(
            (
                STATUS_OK,
                "tension certificate",
                _cut(
                    f"no certificate (TENSION_CERTIFIED_CONFIG_SHA unset; live config "
                    f"{st.live_config_sha[:16]}…) — every certified apply refuses"
                ),
            )
        )
    elif st.live_config_sha == st.certified_config_sha:
        rows.append(
            (STATUS_OK, "tension certificate", f"certified (config {st.live_config_sha[:16]}…)")
        )
    else:
        rows.append(
            (
                STATUS_WARN,
                "tension certificate",
                _cut(
                    f"live config DIFFERS from certified ({st.live_config_sha[:16]}… != "
                    f"{(st.certified_config_sha or '')[:16]}…) — a re-certification is owed before "
                    "applies resume"
                ),
            )
        )

    if st.certified_producer_sha is None:
        rows.append(
            (
                STATUS_OK,
                "tension producer",
                f"live contradiction engine {st.live_producer_sha[:16]}… (no certificate to compare)",
            )
        )
    elif st.live_producer_sha == st.certified_producer_sha:
        rows.append(
            (STATUS_OK, "tension producer", f"matches certified ({st.live_producer_sha[:16]}…)")
        )
    else:
        rows.append(
            (
                STATUS_WARN,
                "tension producer",
                _cut(
                    f"the contradiction engine changed since certification (live "
                    f"{st.live_producer_sha[:16]}… != {st.certified_producer_sha[:16]}…) — a "
                    "change-triggered re-certification is owed (R-109-32 stage 2)"
                ),
            )
        )

    if st.dismissals_error:
        msg = _cut(f"unreadable: {st.dismissals_error}")
        rows.append((STATUS_WARN, "tension machine dismissals", msg))
        rows.append((STATUS_WARN, "tension pole drift", msg))
        return [*rows, *st.conflict_rows]
    uncert = st.held - st.held_certified
    detail = (
        f"tension-adjudicator plane on {st.database}: applied {st.applied} in {st.campaigns} campaign(s) /"
        f" machine-reverted {st.reverted} / human-reinstated {st.reinstated}; machine-held {st.held} now"
        f" (certified {st.held_certified}, rehearsal-uncertified {uncert})"
    )
    if st.database == Z.PRODUCTION_DB and uncert:
        rows.append(
            (
                STATUS_WARN,
                "tension machine dismissals",
                _cut(
                    detail + " — uncertified machine dismissals on `km` are refused by "
                    "construction: investigate"
                ),
            )
        )
    else:
        rows.append((STATUS_OK, "tension machine dismissals", _cut(detail)))

    n = len(st.drifted)
    unrec = n - st.drift_recorded
    head = (
        f"{n} drifted of {st.held} machine-held ({st.drift_recorded} recorded, {unrec} not yet recorded);"
        f" {st.alerts_unacked} unacknowledged alert(s)"
    )
    if st.alert_index_missing:
        head += " — alert stream UNREAD: migration 0058 not applied (deploy/apply-migrations.sh)"
    if n or st.alerts_unacked or st.alert_index_missing:
        levers = []
        if unrec:
            levers.append("record: drift --record")
        if n:
            levers.append("remedy: keep (human dismiss-spurious) / reinstate / revert")
        if st.alerts_unacked:
            levers.append("dispose: drift-ack --alert-id N")
        rows.append(
            (
                STATUS_WARN,
                "tension pole drift",
                _cut(
                    f"{head} — levers (km tension-adjudicate): {'; '.join(levers)}"
                    if levers
                    else head
                ),
            )
        )
    else:
        rows.append((STATUS_OK, "tension pole drift", _cut(head)))
    return [*rows, *st.conflict_rows]
