"""E7 / OI-238 — ``GET /api/health``: the admin UI's read of the self-health engine.

ONE ROUTE, admin-only, and **READ-ONLY IN THE STRONGEST SENSE** (design §5 delta 3): it returns
the newest PERSISTED ``health.snapshot`` and the derived open-alert set, and it never executes a
check. Checks run from ``km health`` and its installed-disabled timer, and nowhere else. A GET
that ran them would write a snapshot row and possibly an alert row on every page refresh — an
observation surface manufacturing the notifications it exists to display, plus the OI-201 cost
class on a button an operator leans on.

It also never ACTS (D-IMPL-200 ruling 5). The levers it renders are documented commands
resolved from :mod:`km.health.levers`; nothing here executes one, and nothing here may grow the
ability to.

═══════════════════════════════════════════════════════════════════════════════════════════
WHAT THIS MODULE ADDS TO THE PERSISTED PAYLOAD, AND WHY EACH ADDITION IS A MAPPING
═══════════════════════════════════════════════════════════════════════════════════════════
Everything below is a RENDERING of rows the engine already wrote. Nothing is measured here.

1. **The ``adjudication.rule_1c`` row is DERIVED.** ``Health.tsx`` renders ruling 3's
   two-questions panel by matching ``check.check_id.includes("rule_1c")`` against
   ``alert.kind.includes("one_strike")`` — "is the rate inside the bound?" beside "did the
   expensive error happen at all?". The health registry has no ``rule_1c`` check id: its
   adjudication wrap carries the RECORDED rule-1c state inside
   ``adjudication.alerts_open``'s ``measured``. So the route lifts that field into a check row
   of its own rather than the registry being renamed (T1's surface is closed; and the recorded
   state genuinely is a second question about the same snapshot, not a second measurement).
   It is emitted ONLY when the source check is present — a derived row with nothing behind it
   would be a fabricated measurement, which is the whole failure class this epic is about.
2. **Alert kinds are CLASSED, not renamed.** ``km.health.store`` writes every check-derived
   alert as kind ``"check"``; the one-strike class is legible only from the wrapped
   ``measured.alert_kind`` (``"detector"`` | ``"breach"`` —
   :class:`km.claims.adjudication.qa.QaStatus`). Both are rule 1a's instrument, so both map to
   ``one_strike_<kind>``. Everything else keeps the kind the store wrote.
3. **``first_seen`` / ``last_seen`` are DERIVED from the append-only stream** (§5 delta 7):
   ``last_seen`` is the newest alert row for the key, ``first_seen`` the oldest one in the
   CURRENT episode — the walk stops at the last ``health.clear``, so a re-opened alert does not
   claim to have been open since a previous, cleared episode.
"""

from __future__ import annotations

import datetime as _dt
from typing import Annotated, Any

from fastapi import APIRouter, Depends

from km.api.auth import UserCtx
from km.api.deps import request_engine, require_admin
from km.health import levers, store

router = APIRouter(prefix="/api/health")

#: The check id the frontend's rule-1c matcher looks for. Derived (see module docstring) —
#: it is NOT in :func:`km.health.registry.declared_check_ids`, deliberately: the registry
#: declares what the engine MEASURES, and this row is a re-reading of a measured field.
RULE_1C_CHECK_ID = "adjudication.rule_1c"

#: The persisted check whose ``measured`` carries the recorded rule-1c state and the
#: adjudication alert kind.
_ADJUDICATION_SOURCE_CHECK = "adjudication.alerts_open"

#: Recorded rule-1c state → check status. ``SHORT`` is NOT a verdict (it is "not enough
#: evidence yet"), so it renders UNKNOWN rather than green — the §5 rule-3 lie in miniature.
_RULE_1C_STATUS = {"PASS": "OK", "FAIL": "FAIL"}

#: L12 TP-6: the derived rule-1c row's schema marker (the row carries record_root / counts_for_certified_root).
CERT_BIND_SCHEMA = 1

#: Adjudication alert kinds that are the ONE-STRIKE (rule 1a) instrument. Prefixed rather
#: than replaced so the underlying vocabulary stays readable in the payload.
_ONE_STRIKE_PREFIX = "one_strike_"


def _iso(value: Any) -> str | None:
    """ISO-8601 for a timestamp; pass-through for the already-serialized payload strings.

    Both shapes really do arrive: ``recent_alerts`` hands back live ``timestamptz`` values,
    while ``generated_at`` inside a persisted snapshot ``ref`` came back out of jsonb as text.
    """
    if value is None:
        return None
    if isinstance(value, _dt.datetime | _dt.date):
        return value.isoformat()
    return str(value)


def _lever_rows(undo_hint: Any) -> list[dict[str, str]]:
    return [
        {"id": lv.id, "title": lv.title, "command": lv.command, "undo": lv.undo}
        for lv in levers.for_hint(str(undo_hint) if undo_hint else None)
    ]


def _check_row(raw: dict[str, Any]) -> dict[str, Any]:
    """One persisted check, narrowed to the fields the UI's ``HealthCheck`` declares.

    ``undo_hint`` is coerced to ``""`` rather than passed through as ``None``: the frontend
    types it as ``string`` and would render a null as the word "null" beside a lever list.
    """
    return {
        "check_id": str(raw.get("check_id") or ""),
        "plane": str(raw.get("plane") or ""),
        "status": str(raw.get("status") or "UNKNOWN"),
        "measured": raw.get("measured") or {},
        "evidence": str(raw.get("evidence") or ""),
        "undo_hint": str(raw.get("undo_hint") or ""),
    }


def _rule_1c_row(checks: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The derived rule-1c row, or ``None`` when the snapshot carries no source check."""
    source = next((c for c in checks if str(c.get("check_id")) == _ADJUDICATION_SOURCE_CHECK), None)
    if source is None:
        return None
    measured = source.get("measured") or {}
    recorded = measured.get("recorded_rule_1c_state")
    state = str(recorded).upper() if recorded else ""
    # R-136-12 (Fable g9 r1 MINOR-1): a CARRIED PASS is named as such on this row too — never a plain sat PASS.
    carried_from = measured.get("recorded_rule_1c_carried_from") or None
    carried = (
        f" CARRIED from {carried_from} (R-136-12; not sat on this store)." if carried_from else ""
    )
    # L12 TP-6 (R-146-23): a recorded PASS is OK only when the snapshot says it COUNTS for the written
    # certified_root. False -> WARN; the key ABSENT (a snapshot written before L12's `km health`) -> UNKNOWN: it was
    # never asked, so it is never rendered OK.
    record_root = measured.get("recorded_rule_1c_root")
    counts = measured.get("recorded_rule_1c_counts_for_certified_root")
    if state == "PASS":
        status = "OK" if counts is True else ("WARN" if counts is False else "UNKNOWN")
    else:
        status = _RULE_1C_STATUS.get(state, "UNKNOWN")
    counts_text = (
        " It counts for the written certified_root."
        if counts is True
        else " It does NOT count for the written certified_root (R-146-23)."
        if counts is False
        else (
            " Whether it counts for the written certified_root is not in this snapshot (written before "
            "cert-bind; re-run `km health`)."
            if state == "PASS"
            else ""
        )
    )
    return {
        "check_id": RULE_1C_CHECK_ID,
        "plane": str(source.get("plane") or "adjudication"),
        "status": status,
        "measured": {
            "recorded_state": recorded,
            "carried_from": carried_from,
            "record_root": record_root,
            "counts_for_certified_root": counts,
            "legacy_binding_audit_id": measured.get("legacy_binding_audit_id"),
            # Set by THIS route's code whatever the snapshot's age: the key an install reads to show the restarted
            # km-api runs L12's code (TASKPLAN-L12 B4 (b)).
            "cert_bind_schema": CERT_BIND_SCHEMA,
            "derived_from": _ADJUDICATION_SOURCE_CHECK,
        },
        "evidence": (
            "km.claims.adjudication.qa.rule_1c_state — the RECORDED verdict carried in the "
            f"persisted {_ADJUDICATION_SOURCE_CHECK} check's measured block (not re-evaluated "
            "here). It answers 'is the false-merge rate inside the certified bound?', which is "
            "a different question from the one-strike detector's 'did it happen at all?'."
            + carried
            + counts_text
        ),
        "undo_hint": "",
    }


def _alert_kind(ref: dict[str, Any]) -> str:
    kind = str(ref.get("kind") or "check")
    alert_kind = str((ref.get("measured") or {}).get("alert_kind") or "")
    if alert_kind:
        return f"{_ONE_STRIKE_PREFIX}{alert_kind}"
    return kind


def _open_alerts(stream: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Open alerts with their episode bounds, derived from the newest-first alert stream."""
    newest: dict[str, dict[str, Any]] = {}
    first_seen: dict[str, Any] = {}
    closed: set[str] = set()
    for row in stream:  # newest first
        key = str((row.get("ref") or {}).get("key") or "")
        if not key or key in closed:
            continue
        if row["action"] == store.CLEAR_ACTION:
            # Everything older than this belongs to a PREVIOUS episode of the same key.
            closed.add(key)
            continue
        newest.setdefault(key, row)
        first_seen[key] = row["ts"]

    out: list[dict[str, Any]] = []
    for key, row in newest.items():
        ref = dict(row.get("ref") or {})
        out.append(
            {
                "check_id": key,
                "kind": _alert_kind(ref),
                "first_seen": _iso(first_seen[key]),
                "last_seen": _iso(row["ts"]),
                "detail": ref,
                "levers": _lever_rows(ref.get("undo_hint")),
            }
        )
    out.sort(key=lambda a: str(a["check_id"]))
    return out


@router.get("")
def health_snapshot(user: Annotated[UserCtx, Depends(require_admin)]) -> dict:
    """The newest persisted snapshot + the derived open alerts. Executes nothing."""
    with request_engine().connect() as conn:
        snapshot = store.newest_snapshot(conn)
        stream = store.recent_alerts(conn)

    payload = (snapshot or {}).get("payload") or {}
    raw_checks = [c for c in (payload.get("checks") or []) if isinstance(c, dict)]
    checks = [_check_row(c) for c in raw_checks]
    derived = _rule_1c_row(raw_checks)
    if derived is not None:
        checks.append(derived)

    return {
        "snapshot_ts": (
            _iso(payload.get("generated_at") or (snapshot or {}).get("ts")) if snapshot else None
        ),
        "checks": checks,
        "alerts_open": _open_alerts(stream),
    }
