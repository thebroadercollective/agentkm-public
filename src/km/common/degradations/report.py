"""OI-29 — the ONE rendered payload behind every non-``km status`` surface.

WHY THIS MODULE EXISTS AT ALL. The epic's failure mode is a class being visible in one place
and invisible in another; that is how thirty-five degradation classes ended up with six status
lines between them. ``km status`` renders the catalog through :mod:`.probes`; the admin API,
the ``km degradations`` CLI and the frontend panel render it through THIS module — one builder,
one shape, so ``--json`` and the UI cannot disagree about what is degrading (design §6.1: *"the
CLI and the UI cannot diverge"*).

WHAT IT ADDS OVER ``run_section``. Two things, both consequences of the same rule — *never omit
a class, because omission is how a discoverability surface lies* (design §6.2):

* **Every registered class appears**, not only the probed ones. A class with no probe renders
  posture ``unsurfaced`` and carries its ``persists`` prose, so "we know about this and it is
  not yet surfaced" is legible instead of absent. Fourteen of the inventory's twenty unsurfaced
  classes were fully persisted and read by nothing; the catalog is what stops that recurring.
* **Last-fired**, for every event-shaped class, from one bounded ledger read — including the
  classes whose ``km status`` line is shared, and including the ones whose writer has not landed
  yet (they read zero, which is the honest answer, rather than being hidden).

The payload is JSON-serialisable except for timestamps, which are left as ``datetime`` for the
caller's serializer (FastAPI and ``click``'s ``--json`` both handle them, and stringifying here
would throw away the timezone).
"""

from __future__ import annotations

import datetime as _dt
from typing import Any

from sqlalchemy import text

from km.common.degradations import probes, record, registry
from km.common.degradations.probes import DEFAULT_WINDOW_HOURS

__all__ = [
    "DEFAULT_WINDOW_HOURS",
    "UNSURFACED",
    "build_report",
    "class_detail",
    "detail_url",
    "ledger_tail",
]

#: The posture of a class that HAS no probe. Deliberately not ``ok``: a class nobody measures is
#: not a class that is fine, and rendering it green would be the §5.2 rule-3 lie.
UNSURFACED = "unsurfaced"

#: Hard cap on a drill-down's row count. The ledger is throttled and small, but a surface that
#: can be asked for a million rows is a surface that can take the box down (OI-201).
MAX_DETAIL_ROWS = 200

_TAIL_SQL = text(
    "SELECT id, ts, class, plane, severity, subject_type, subject_id, oi, detail,"
    "       dropped_since_last"
    "  FROM km.degradations"
    # CAST is load-bearing, not decoration: psycopg cannot infer a bare `:cls IS NULL`
    # parameter's type and raises AmbiguousParameter. Found by running the command, which is the
    # only place a fake-connection unit test could not have found it.
    " WHERE (CAST(:cls AS text) IS NULL OR class = CAST(:cls AS text))"
    "   AND ts > now() - make_interval(hours => :h)"
    " ORDER BY ts DESC, id DESC"
    " LIMIT :lim"
)


def detail_url(cls_id: str) -> str:
    """The admin drill-down path for a class. One definition, used by the API and the UI."""
    return f"/admin/degradations/{cls_id}"


def _class_payload(cls: registry.DegradationClass) -> dict[str, Any]:
    """The static half of a class row — everything that comes from the catalog, not the DB."""
    return {
        "id": cls.id,
        "plane": cls.plane,
        "shape": cls.shape,
        "title": cls.title,
        "tier": cls.tier,
        "oi": cls.oi,
        "label": cls.label,
        "throttled": cls.throttled,
        # The operator's "if I do not trust this line, what do I go look at?" field.
        "persists": cls.persists,
        "surfaced_by": cls.surfaced_by,
        "covers": list(cls.covers),
        "covered_by": cls.covered_by,
        "note": cls.note,
        # The ACCEPTED tier's end condition, carried as DATA so a lapsed sign-off is visible in
        # every surface rather than only to whoever reads the registry (design §5.3).
        "dimpl": cls.dimpl,
        "expires": cls.expires.isoformat() if cls.expires else None,
        "sign_off_expired": registry.sign_off_expired(cls),
        "reversal_triggers": list(cls.reversal_triggers),
        "evidence": cls.evidence,
        "detail_url": detail_url(cls.id),
    }


def _apply_line(
    row: dict[str, Any],
    res: Any,
    readings: dict[str, probes.ClassReading] | None,
    cls_id: str,
) -> None:
    """Write one line's reading onto one of its classes' rows (catalog and drill-down alike).

    OI-956 / OI-1079 (R-142-295): a SPLIT event line (:func:`probes.class_postures`) gives each
    class its OWN posture and detail — one event counts once, on the class that fired — and keeps
    the shared reading whole under ``line``. Any other line is one measurement and every class it
    covers shares the OWNING class's posture and detail, as before: splitting a line with no
    per-class evidence would invent postures the probe never computed.
    """
    own = cls_id == res.cls.id
    row["rendered_by"] = res.cls.id
    row["label"] = res.label if own else row["label"]
    if readings is None:
        row["posture_scope"] = "line"
        row["detail"] = res.detail
        row["posture"] = res.posture
        row["value"] = res.value if own else {}
        return
    reading = readings[cls_id]
    row["posture_scope"] = "class"
    row["posture"] = reading.posture
    row["detail"] = reading.detail
    # the owner keeps the whole line's value (its existing readers); a covered class carries its own
    row["value"] = res.value if own else reading.value
    row["line"] = {"label": res.label, "posture": res.posture, "detail": res.detail}


def ledger_tail(
    conn: Any, *, cls_id: str | None = None, hours: int = DEFAULT_WINDOW_HOURS, limit: int = 50
) -> list[dict[str, Any]]:
    """The most recent ledger rows, newest first. Bounded by ``limit`` and the time window."""
    rows = conn.execute(
        _TAIL_SQL,
        {"cls": cls_id, "h": int(hours), "lim": max(1, min(int(limit), MAX_DETAIL_ROWS))},
    ).mappings()
    return [dict(r) for r in rows]


def build_report(
    conn: Any, hours: int = DEFAULT_WINDOW_HOURS, *, snapshot_timeout_ms: int | None = None
) -> dict[str, Any]:
    """The whole catalog, rendered. Never raises on a probe failure — that IS a reported state.

    A probe that could not run comes back ``probe_ok: false`` with posture ``warn`` and its
    error in ``detail``; it is never dropped from the list and never rendered ``ok``
    (design §5.2 rule 3 / §6.2).

    ``snapshot_timeout_ms`` (OI-721): run the probes in the SNAPSHOT ENVELOPE
    (:func:`km.common.degradations.probes.run_probe`); ``km health`` passes its
    ``[health].statement_timeout``. The admin API / CLI / UI pass nothing and read under the
    status budgets. Either way every probed row carries ``elapsed_ms`` and
    ``over_status_budget``, and the payload lists the ``over_status_budget`` class ids —
    REPORTED, never blocking (R-121-10).
    """
    hours = int(hours)
    by_id: dict[str, dict[str, Any]] = {
        cls_id: _class_payload(cls) for cls_id, cls in registry.CATALOG.items()
    }
    for row in by_id.values():
        row.update({"posture": UNSURFACED, "probe_ok": None, "detail": "", "value": {}})

    # 1. the probed rows — the same runner km status uses, so the two cannot disagree
    over_budget: list[str] = []
    # The status call keeps its two-argument form (every existing caller / seam is unchanged);
    # only the snapshot caller passes the envelope.
    section = (
        probes.run_section(conn, hours)
        if snapshot_timeout_ms is None
        else probes.run_section(conn, hours, snapshot_timeout_ms=snapshot_timeout_ms)
    )
    split_refused: dict[str, str] = {}
    for res in section:
        # getattr: a result-shaped object without the OI-721 timing fields reads "not measured".
        over = bool(getattr(res, "over_status_budget", False))
        if over:
            over_budget.append(res.cls.id)
        readings, refused = probes.class_postures(res, hours)
        if refused:
            split_refused[res.cls.id] = refused
        for cls_id in res.classes:
            row = by_id[cls_id]
            row["probe_ok"] = res.probe_ok
            # OI-721 — report-only cost fields, on the OWNING class only (a covered class
            # shares the owner's line, not its timing).
            if cls_id == res.cls.id:
                row["elapsed_ms"] = getattr(res, "elapsed_ms", None)
                row["status_timeout_ms"] = getattr(res, "status_timeout_ms", None)
                row["over_status_budget"] = over
            _apply_line(row, res, readings, cls_id)

    # 2. last-fired for every event-shaped class, from ONE bounded ledger read. Classes whose
    #    writer has not landed yet read zero — the honest answer, and it flips to a real count
    #    the moment the writer lands, with no change here.
    event_ids = [c.id for c in registry.CATALOG.values() if c.shape in ("E", "N")]
    try:
        summary = record.recent(conn, event_ids, hours)
    except Exception:  # noqa: BLE001 — a reader failure must not empty the catalog
        summary = {"by_class": {}, "dropped": 0, "n_total": 0}
    for cls_id, seen in summary["by_class"].items():
        # `event_summary`, NOT `events`: the per-class drill-down uses `events` for the actual
        # ledger ROWS, and one name meaning "a count" in one payload and "a list" in the other
        # is how a client ends up rendering a number as a list. Two shapes, two names.
        by_id[cls_id]["event_summary"] = {
            "n": seen["n"],
            "last_ts": seen["last_ts"],
            "worst_severity": seen.get("worst_severity"),
            "dropped_since_last": seen["dropped"],
        }
    # OI-720: occurrences on rejected / superseded documents are out of `n` and named here —
    # only when there are any, so a clean class's event_summary keeps its exact shape.
    for cls_id, n_excl in (summary.get("excluded_by_class") or {}).items():
        if cls_id not in by_id or not n_excl:
            continue
        es = by_id[cls_id].setdefault(
            "event_summary",
            {"n": 0, "last_ts": None, "worst_severity": None, "dropped_since_last": 0},
        )
        es["n_on_excluded_docs"] = int(n_excl)

    classes = list(by_id.values())
    postures = [c["posture"] for c in classes]
    return {
        "window_hours": hours,
        "generated_at": _dt.datetime.now(_dt.UTC),
        # Design §3.5 rule 2, carried as a FLAG rather than as prose in one renderer: the writer
        # throttles per class, so every count in this payload is a lower bound and no consumer
        # may present one as exact.
        "counts_are_lower_bounds": True,
        # OI-721: the envelope the probes ran under (None = the km status budgets) and the
        # classes that READ but took longer than km status allows. Outside `summary` on
        # purpose: summary is a dict of integer counts its consumers coerce with int().
        "snapshot_timeout_ms": snapshot_timeout_ms,
        "over_status_budget": over_budget,
        # OI-956 / OI-1079: shared event lines whose per-class split was REFUSED by the
        # conservation guard (owning class id -> reason); their classes kept the shared posture.
        # Carried, never absorbed: an unseen fallback would be the mislabel returning silently.
        "split_refused": split_refused,
        "summary": {
            "classes": len(classes),
            "fail": postures.count(probes.FAIL),
            "warn": postures.count(probes.WARN),
            "ok": postures.count(probes.OK),
            "unsurfaced": postures.count(UNSURFACED),
            "probes_failed": sum(1 for c in classes if c["probe_ok"] is False),
            # >0 means the ledger is INCOMPLETE for this window and every count below it is
            # under-reported (§3.5 rule 1). Rendered, never silently absorbed.
            "ledger_writes_lost": summary.get("dropped", 0),
        },
        "classes": classes,
    }


def class_detail(
    conn: Any, cls_id: str, *, hours: int = DEFAULT_WINDOW_HOURS, limit: int = 50
) -> dict[str, Any]:
    """One class, with its recent ledger rows. ``KeyError`` for an unregistered id.

    State-shaped classes have no ledger rows by construction (their home is their own table),
    so ``events`` is empty for them and ``value`` carries the probe's breakdown instead — the
    two shapes answer the same question from different places, which is the design's §1 split.
    """
    cls = registry.get(cls_id)
    out = _class_payload(cls)
    out.update({"posture": UNSURFACED, "probe_ok": None, "detail": "", "value": {}})
    # A COVERED class is measured by the line that owns it, so the drill-down runs the owner's
    # probe rather than reporting `unsurfaced`. Without this a class would read one posture in
    # the catalog and a different one on its own page — the same surface disagreeing with itself,
    # one level down from the disagreement this design exists to remove.
    probed = cls if cls.probe else (registry.get(cls.covered_by) if cls.covered_by else None)
    if probed is not None and probed.probe:
        res = probes.run_probe(conn, probed, hours)
        out["probe_ok"] = res.probe_ok
        # the SAME split as the catalog (OI-956), so a class never reads one posture there and
        # another on its own page
        readings, refused = probes.class_postures(res, hours)
        _apply_line(out, res, readings, cls.id)
        if refused:
            out["split_refused"] = refused
    out["window_hours"] = hours
    out["events"] = (
        [] if cls.shape == "S" else ledger_tail(conn, cls_id=cls_id, hours=hours, limit=limit)
    )
    return out
