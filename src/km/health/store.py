"""E7 / OI-238 — the health engine's persistence: snapshots and derived alert state.

**APPEND-ONLY (design §5 delta 7).** ``km.audit_log`` is never UPDATEd. "Is this alert open?"
is DERIVED: take the newest ``health.alert`` / ``health.clear`` row per key and look at which
one it is. That is the only mechanism here, so an alert's history is its rows and nothing can
rewrite what a run saw.

**Index-predicate parity (design §5 delta 2).** Migration 0038 (T2's track) adds narrow
partial indexes ``(id) WHERE action='health.snapshot'`` and ``(id) WHERE action='health.alert'``
in the 0034/0035 precedent. Every read in this module therefore filters on ``action = <literal>``
and orders by ``id`` — never by ``ts``, never by a ``ref`` key, either of which would drop
straight to a sequential scan of the audit log (OI-201: cost IS the safety property here).

**Detect, record, notify — act never** (D-IMPL-200 r5). Nothing in this module mutates any
plane; the only writes are the three audit actions.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from km.health.types import FAIL, OK, UNKNOWN, WARN, CheckResult, HealthSnapshot, OutlierFinding

__all__ = [
    "ACTOR",
    "ALERT_ACTION",
    "CLASS_ALERT_KIND",
    "CLEAR_ACTION",
    "ITEM_ALERTS_KEY",
    "ITEM_ALERT_KIND",
    "SNAPSHOT_ACTION",
    "class_alert_key",
    "newest_snapshot",
    "open_alerts",
    "outlier_key",
    "reconcile_alerts",
    "recent_alerts",
    "write_alert",
    "write_clear",
    "write_snapshot",
]

SNAPSHOT_ACTION = "health.snapshot"
ALERT_ACTION = "health.alert"
CLEAR_ACTION = "health.clear"
# Pinned: _ALERT_STREAM_SQL below inlines these as literals for the 0038 partial indexes.
assert ALERT_ACTION == "health.alert" and CLEAR_ACTION == "health.clear"

#: One actor for everything this engine writes, so `km status`'s audit surfaces can name it.
ACTOR = "system:health"

#: How many alert/clear rows to walk back when deriving open state. The engine writes at most
#: one row per key per crossing, so this covers a long history — and it is a HARD fence, not an
#: estimate: the read must stay bounded no matter how the log grows.
_ALERT_SCAN_LIMIT = 2000

_INSERT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref)"
    " VALUES (:actor, :action, CAST(:ref AS jsonb)) RETURNING id"
)

_NEWEST_SNAPSHOT_SQL = text(
    "SELECT id, ts, ref FROM km.audit_log WHERE action = :a ORDER BY id DESC LIMIT 1"
)

# Both actions in ONE read: the derivation needs their INTERLEAVING (which came last per key),
# and two separately-limited reads can disagree about that at the window edge. The OR of the
# two literal action predicates matches each partial index — Postgres BitmapOrs the two.
# The action names are INLINE LITERALS, not bound parameters, on purpose: migration 0038's
# partial indexes are predicated on `action = 'health.alert'` / `'health.clear'`, and a
# parameterized IN-list makes the planner fall back to a backwards pkey scan (measured,
# session 57 — the OI-201 cost class on a ~510k-row audit_log). The literals are asserted
# against the constants below so they cannot drift.
_ALERT_STREAM_SQL = text(
    "SELECT id, ts, action, ref FROM km.audit_log"
    " WHERE action = 'health.alert' OR action = 'health.clear'"
    " ORDER BY id DESC LIMIT :lim"
)

#: Statuses that constitute a crossing. UNKNOWN is on NEITHER list, deliberately: "we could
#: not measure this" must not raise an alert (it would fire on every unreachable probe), and it
#: must not clear one either (a standing WARN does not become fine because the next run could
#: not look).
_ALERTING = (WARN, FAIL)
_CLEARING = (OK,)

_SEVERITY_RANK = {OK: 0, UNKNOWN: 1, WARN: 2, FAIL: 3}


def outlier_key(doc_id: str) -> str:
    """The alert key for a per-document outlier. Namespaced so it cannot collide with a
    ``check_id`` (no check id contains a colon)."""
    return f"ingest.outlier:{doc_id}"


#: The alert ``kind`` of a degradation class that alerts THROUGH a check (OI-792).
CLASS_ALERT_KIND = "degradation_class"

#: A class's measured level -> alert severity. ``ok`` is the recovery; anything else is ignored.
_LEVEL_SEVERITY = {"warn": WARN, "fail": FAIL}


#: OI-1330 — the ``measured`` key under which a check carries PER-ITEM alerts (one failed job, one
#: quarantined document + code). Shape::
#:
#:     {"prefixes": [<key prefix>, ...],   # the namespace this check owns (each contains a colon)
#:      "present": [<key>, ...],           # every item that still stands (keeps an open key open)
#:      "complete": bool,                  # False = ``present`` was capped: clear nothing this run
#:      "items": {<key>: {level, detail, value, undo_hint}}}   # the items to RAISE this run
#:
#: An item key crosses like any other key (one row when it opens, one more on escalation), so a NEW
#: item always writes its own row even while the carrying check's key is already open — the masking
#: OI-1330 names. An open key under one of the prefixes that is no longer PRESENT is cleared (the
#: failure was acknowledged, requeued or lifted); a check that did not run carries no entry, so
#: nothing is cleared ("we could not look" neither raises nor clears).
ITEM_ALERTS_KEY = "item_alerts"
ITEM_ALERT_KIND = "item"


def class_alert_key(check_id: str, class_id: str) -> str:
    """The alert key of a degradation class carried by a check's ``measured.class_alerts``
    (OI-792: ``degradations.catalog:ops.disk_space_low``). Namespaced with a colon for the same
    reason :func:`outlier_key` is — it cannot collide with a ``check_id``."""
    return f"{check_id}:{class_id}"


def _ref(value: dict[str, Any]) -> str:
    return json.dumps(value, default=str)


def write_snapshot(conn: Any, snapshot: HealthSnapshot) -> int:
    """Write EXACTLY ONE ``health.snapshot`` row and return its id."""
    payload = snapshot.model_dump(mode="json")
    payload["summary"] = snapshot.summary()
    payload["status"] = snapshot.status
    return int(
        conn.execute(
            _INSERT_SQL, {"actor": ACTOR, "action": SNAPSHOT_ACTION, "ref": _ref(payload)}
        ).scalar_one()
    )


def newest_snapshot(conn: Any) -> dict[str, Any] | None:
    """``{id, ts, payload}`` for the newest persisted snapshot, or ``None``.

    This is the ONLY thing `km status` and ``GET /api/health`` read (design §5 delta 3: no
    writing GET) — checks execute solely from ``km health`` and the timer.
    """
    row = conn.execute(_NEWEST_SNAPSHOT_SQL, {"a": SNAPSHOT_ACTION}).mappings().first()
    if row is None:
        return None
    return {"id": int(row["id"]), "ts": row["ts"], "payload": dict(row["ref"] or {})}


def write_alert(
    conn: Any, *, key: str, kind: str, severity: str, ref: dict[str, Any] | None = None
) -> int:
    body = {"key": key, "kind": kind, "severity": severity, **(ref or {})}
    return int(
        conn.execute(
            _INSERT_SQL, {"actor": ACTOR, "action": ALERT_ACTION, "ref": _ref(body)}
        ).scalar_one()
    )


def write_clear(conn: Any, *, key: str, ref: dict[str, Any] | None = None) -> int:
    body = {"key": key, **(ref or {})}
    return int(
        conn.execute(
            _INSERT_SQL, {"actor": ACTOR, "action": CLEAR_ACTION, "ref": _ref(body)}
        ).scalar_one()
    )


def recent_alerts(conn: Any, limit: int = _ALERT_SCAN_LIMIT) -> list[dict[str, Any]]:
    """The alert/clear stream, newest first. Bounded; matches the 0038 index predicates."""
    rows = conn.execute(
        _ALERT_STREAM_SQL,
        {"lim": max(1, min(int(limit), _ALERT_SCAN_LIMIT))},
    ).mappings()
    return [
        {"id": int(r["id"]), "ts": r["ts"], "action": r["action"], "ref": dict(r["ref"] or {})}
        for r in rows
    ]


def open_alerts(conn: Any) -> dict[str, dict[str, Any]]:
    """Currently-open alerts, keyed by alert key. DERIVED — newest row per key wins."""
    seen: dict[str, dict[str, Any]] = {}
    for row in recent_alerts(conn):  # newest first
        key = str(row["ref"].get("key") or "")
        if not key or key in seen:
            continue
        seen[key] = row
    return {
        key: {
            "id": row["id"],
            "ts": row["ts"],
            "kind": row["ref"].get("kind", "check"),
            "severity": row["ref"].get("severity", WARN),
            "ref": row["ref"],
        }
        for key, row in seen.items()
        if row["action"] == ALERT_ACTION
    }


def _measured_int(body: dict[str, Any], field: str) -> int | None:
    v = (body.get("measured") or {}).get(field) if isinstance(body, dict) else None
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _threshold_step(body: dict[str, Any]) -> int | None:
    """A budget alert's step (``measured.threshold_step``), or None for every other alert body."""
    return _measured_int(body, "threshold_step")


def _budget_step_is_news(body: dict[str, Any], was_body: dict[str, Any]) -> int | None:
    """The open alert's step when ``body`` is a budget step it has not notified, else None.

    News is a RISE of the step under the same limit, or ANY step under a different limit (``measured.limit``): the
    steps are fractions of the limit, so a raised limit that lands the count at a lower step re-bases the open alert,
    and the new limit's later 90 % and over are each news again (review m2, lane s147-attr). Only a body that carries
    an integer ``threshold_step`` on both sides; a limit missing on either side counts as unchanged."""
    step, was = _threshold_step(body), _threshold_step(was_body)
    if step is None or was is None:
        return None
    lim, was_lim = _measured_int(body, "limit"), _measured_int(was_body, "limit")
    moved = lim is not None and was_lim is not None and lim != was_lim
    return was if (step > was or moved) else None


def _alert_body(result: CheckResult) -> dict[str, Any]:
    return {
        "check_id": result.check_id,
        "plane": result.plane,
        "status": result.status,
        "detail": result.detail,
        "evidence": result.evidence,
        "measured": result.measured,
        "undo_hint": result.undo_hint,
    }


def _class_alert_body(result: CheckResult, class_id: str, alert: dict[str, Any]) -> dict[str, Any]:
    """The alert row of a degradation class carried by ``result`` — the class's OWN level, detail,
    figures and lever, not the carrying check's."""
    return {
        "check_id": result.check_id,
        "class_id": class_id,
        "plane": result.plane,
        "status": _LEVEL_SEVERITY.get(str(alert.get("level") or ""), OK),
        "detail": str(alert.get("detail") or ""),
        "evidence": f"km.common.degradations catalog class {class_id}, read through "
        f"{result.check_id} (its MEASURED level, not the tier-capped posture)",
        "measured": alert.get("value") or {},
        "undo_hint": alert.get("undo_hint"),
    }


def _outlier_body(finding: OutlierFinding) -> dict[str, Any]:
    return {
        "doc_id": finding.doc_id,
        "filename": finding.filename,
        "source_type": finding.source_type,
        "axes": [a.model_dump(mode="json") for a in finding.axes],
        "beyond": finding.beyond_axes,
        "undo_hint": "quarantine_rerun",
    }


def reconcile_alerts(
    conn: Any,
    results: list[CheckResult],
    findings: list[OutlierFinding],
    *,
    scored_doc_ids: list[str] | tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """Write the alert/clear rows this run's verdicts imply. Returns what it wrote.

    Rules, all consequences of append-only + "notify, never spam":

    * a key that is NOT open and is now WARN/FAIL → one ``health.alert``;
    * a key that IS open and has ESCALATED (WARN → FAIL) → one further ``health.alert``
      (an escalation is news; the standing row cannot be updated to carry it); likewise a key
      whose body carries a ``measured.threshold_step`` that ROSE at the same severity (a budget's
      70 % -> 90 % -> over, DESIGN-ATTRIBUTES r1 P0), or that stands under a different
      ``measured.limit`` (a moved limit re-bases the open alert);
    * a key that is open and is now OK → one ``health.clear``;
    * anything else (still open at the same or lower severity, still clear, UNKNOWN) → nothing.

    A check may also carry ``measured.class_alerts`` — ``{class_id: {level, detail, undo_hint,
    value}}`` (OI-792; today the roll-up's ``ops.disk_space_low``). Each entry follows the SAME
    four rules under its own key (:func:`class_alert_key`): ``warn`` / ``fail`` cross, ``ok``
    recovers, and a class that is ABSENT (its probe did not run, or the check is UNKNOWN and has
    no ``measured``) does nothing — "we could not look" neither raises nor clears.

    ``scored_doc_ids`` is what makes outlier clears honest. The detector only scores documents
    ingested since the last snapshot, so a standing outlier alert whose document was not looked
    at this run stays open — "absent from the findings" is not "recovered".
    """
    opened = open_alerts(conn)
    actions: list[dict[str, Any]] = []

    def _crossing(key: str, kind: str, severity: str, body: dict[str, Any]) -> None:
        current = opened.get(key)
        if current is None:
            actions.append(
                {
                    "action": "alert",
                    "key": key,
                    "id": write_alert(conn, key=key, kind=kind, severity=severity, ref=body),
                }
            )
        elif _SEVERITY_RANK.get(severity, 0) > _SEVERITY_RANK.get(str(current["severity"]), 0):
            actions.append(
                {
                    "action": "alert",
                    "key": key,
                    "escalated_from": current["severity"],
                    "id": write_alert(conn, key=key, kind=kind, severity=severity, ref=body),
                }
            )
        elif (
            severity == current["severity"]
            and (was := _budget_step_is_news(body, current.get("ref") or {})) is not None
        ):
            # DESIGN-ATTRIBUTES r1 P0: a budget's next step (70 % -> 90 % -> over) at the same severity is news too
            # (one notification a step), compared as (limit, step): a new limit re-arms the stream. Only a body that
            # carries an integer threshold_step on both sides; every other alert keeps the four rules above unchanged.
            actions.append(
                {
                    "action": "alert",
                    "key": key,
                    "stepped_from": was,
                    "id": write_alert(conn, key=key, kind=kind, severity=severity, ref=body),
                }
            )

    def _recovery(key: str, body: dict[str, Any]) -> None:
        if key in opened:
            actions.append(
                {"action": "clear", "key": key, "id": write_clear(conn, key=key, ref=body)}
            )

    for res in results:
        if res.status in _ALERTING:
            _crossing(res.check_id, "check", res.status, _alert_body(res))
        elif res.status in _CLEARING:
            _recovery(res.check_id, _alert_body(res))
        class_alerts = (res.measured or {}).get("class_alerts")
        for class_id, alert in (class_alerts if isinstance(class_alerts, dict) else {}).items():
            if not isinstance(alert, dict):
                continue
            key = class_alert_key(res.check_id, str(class_id))
            level = str(alert.get("level") or "")
            body = _class_alert_body(res, str(class_id), alert)
            if level in _LEVEL_SEVERITY:
                _crossing(key, CLASS_ALERT_KIND, _LEVEL_SEVERITY[level], body)
            elif level == "ok":
                _recovery(key, body)

        _reconcile_items(res, opened, _crossing, _recovery)

    flagged: set[str] = set()
    for finding in findings:
        key = outlier_key(finding.doc_id)
        flagged.add(key)
        _crossing(key, "document_outlier", WARN, _outlier_body(finding))

    for doc_id in scored_doc_ids:
        key = outlier_key(str(doc_id))
        if key not in flagged:
            _recovery(key, {"doc_id": str(doc_id), "why": "re-scored, inside bounds"})

    return actions


def _reconcile_items(
    res: CheckResult, opened: dict[str, Any], crossing: Any, recovery: Any
) -> None:
    """Apply a check's ``measured[ITEM_ALERTS_KEY]`` (OI-1330). Malformed entries are ignored."""
    spec = (res.measured or {}).get(ITEM_ALERTS_KEY)
    if not isinstance(spec, dict) or res.status == UNKNOWN:
        return
    prefixes = [str(p) for p in (spec.get("prefixes") or []) if ":" in str(p)]
    raw_items = spec.get("items")
    items: dict[str, Any] = raw_items if isinstance(raw_items, dict) else {}
    for key, item in items.items():
        key = str(key)
        if not isinstance(item, dict) or not any(key.startswith(p) for p in prefixes):
            continue
        level = str(item.get("level") or "")
        if level not in _LEVEL_SEVERITY:
            continue
        crossing(
            key,
            ITEM_ALERT_KIND,
            _LEVEL_SEVERITY[level],
            {
                "check_id": res.check_id,
                "plane": res.plane,
                "status": _LEVEL_SEVERITY[level],
                "detail": str(item.get("detail") or ""),
                "evidence": f"an item of {res.check_id} (OI-1330 per-item alert)",
                "measured": item.get("value") or {},
                "undo_hint": item.get("undo_hint"),
            },
        )
    if not spec.get("complete", False):
        return
    present = {str(k) for k in (spec.get("present") or [])} | {str(k) for k in items}
    for key in list(opened):
        if any(key.startswith(p) for p in prefixes) and key not in present:
            recovery(
                key,
                {
                    "check_id": res.check_id,
                    "why": "no longer an unacknowledged item (acknowledged, requeued or lifted)",
                },
            )


#: Re-exported so the alert-severity vocabulary has ONE definition callers can assert on.
ALERT_STATUSES: tuple[str, ...] = _ALERTING
