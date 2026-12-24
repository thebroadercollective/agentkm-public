"""E7 / OI-238 — human rendering for `km health` and the `km status` Health block.

Pure: every function takes data and returns lines, so the formatting is unit-testable without a
database. Kept out of ``cli/main.py`` for that reason, and so the admin API can render the same
strings if it ever wants them.
"""

from __future__ import annotations

import datetime as _dt
from typing import Any

from km.health import levers
from km.health.store import _SEVERITY_RANK
from km.health.types import FAIL, OK, UNKNOWN, WARN, HealthSnapshot

__all__ = ["MARKS", "fmt_age", "render_run", "status_health_lines"]

#: Same visual vocabulary as `km status`, so an operator reads one alphabet across both.
MARKS = {OK: "[✓]", WARN: "[!]", FAIL: "[✗]", UNKNOWN: "[?]"}


def fmt_age(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    if seconds < 90:
        return f"{seconds:.0f}s"
    if seconds < 5400:
        return f"{seconds / 60:.0f}m"
    if seconds < 172_800:
        return f"{seconds / 3600:.1f}h"
    return f"{seconds / 86_400:.1f}d"


def _mark(status: str) -> str:
    return MARKS.get(status, "[?]")


def render_run(
    snapshot: HealthSnapshot,
    persisted: dict[str, Any],
    open_alerts: dict[str, dict[str, Any]],
) -> list[str]:
    """The `km health` human report: every check, then the alerts, then the levers."""
    lines = [
        f"KM health — {snapshot.generated_at.isoformat(timespec='seconds')} "
        f"({snapshot.duration_ms} ms)"
    ]
    # Group by plane rather than printing a header on every change of plane: the outlier
    # detector runs last but belongs to `pipeline`, and a naive "header when it changes" loop
    # prints `pipeline:` twice with unrelated sections between them. Planes keep their
    # first-appearance order, so the registry still decides the reading order.
    order: list[str] = []
    grouped: dict[str, list[Any]] = {}
    for check in snapshot.checks:
        if check.plane not in grouped:
            order.append(check.plane)
            grouped[check.plane] = []
        grouped[check.plane].append(check)
    for plane in order:
        lines.append(f"{plane}:")
        for check in grouped[plane]:
            lines.append(f"  {_mark(check.status)} {check.check_id:<32} {check.detail}")

    summary = snapshot.summary()
    lines.append(
        f"Summary: {summary['checks']} checks — {summary['ok']} ok / {summary['warn']} warn / "
        f"{summary['fail']} fail / {summary['unknown']} unknown; "
        f"{summary['outliers']} document outlier(s)"
    )

    if snapshot.outliers:
        lines.append("Document outliers (the plane is struggling on THESE inputs):")
        for finding in snapshot.outliers[:20]:
            lines.append(
                f"  [!] {finding.filename} ({finding.doc_id}) — "
                f"beyond bounds on: {', '.join(finding.beyond_axes)}"
            )

    if open_alerts:
        lines.append(f"Open alerts ({len(open_alerts)}):")
        for key, alert in sorted(open_alerts.items()):
            lines.append(f"  {_mark(str(alert['severity']))} {key} — since {alert['ts']}")

    # r5's second half: the alert is only half the obligation; the admin needs the levers.
    hints = {c.undo_hint for c in snapshot.checks if c.status in (WARN, FAIL) and c.undo_hint}
    if snapshot.outliers:
        hints.add("quarantine_rerun")
    resolved = [lever for hint in sorted(hints) for lever in levers.for_hint(hint)]
    if resolved:
        lines.append("Undo levers for what is flagged above (RUN THESE YOURSELF — nothing here")
        lines.append("acts on a plane; the administrator decides):")
        seen: set[str] = set()
        for lever in resolved:
            if lever.id in seen:
                continue
            seen.add(lever.id)
            lines.append(f"  {lever.title}")
            for command_line in lever.command.splitlines():
                lines.append(f"      {command_line}")
            lines.append(f"      undo: {lever.undo}")

    lines.append(
        f"Recorded: health.snapshot id={persisted.get('snapshot_id')} "
        f"(+{len(persisted.get('alerts_written') or [])} alert / "
        f"{len(persisted.get('clears_written') or [])} clear rows)"
    )
    return lines


#: How many open alert ids the `km status` line names before "+N more" (unchanged: five).
_ALERTS_NAMED_CAP = 5


def status_health_lines(
    newest: dict[str, Any] | None,
    open_alerts: dict[str, dict[str, Any]],
    now: _dt.datetime,
) -> list[tuple[str, str, str]]:
    """``(status, label, detail)`` rows for `km status`'s Health block.

    READS THE NEWEST PERSISTED SNAPSHOT ONLY — it never executes a check (design §5 delta 3:
    no writing GET, and `km status` must stay cheap). A missing snapshot renders UNKNOWN with
    the command that would produce one, never a green line: an engine that has never run has
    not found the system healthy.
    """
    if not newest:
        return [
            (
                UNKNOWN,
                "health",
                "no health.snapshot has ever been written — run `km health` "
                "(km-health.timer writes one at its next run where it is enabled)",
            )
        ]

    payload = newest.get("payload") or {}
    ts = newest.get("ts")
    age = (now - ts).total_seconds() if isinstance(ts, _dt.datetime) else None
    summary = payload.get("summary") or {}
    overall = str(payload.get("status") or UNKNOWN)
    rows = [
        (
            overall,
            "health",
            f"snapshot {fmt_age(age)} old — {summary.get('ok', 0)} ok / "
            f"{summary.get('warn', 0)} warn / {summary.get('fail', 0)} fail / "
            f"{summary.get('unknown', 0)} unknown",
        )
    ]

    # S120 ALERTTAB row E1 (R-120-4 Q2 E1): ONE severity ordering — the store's
    # `_SEVERITY_RANK` — for both the worst glyph and the order the ids are NAMED in (severity
    # DESC, then id), so the alert that sets the glyph is always on the line; the cap of five
    # stays and a truncated list says "+N more".
    def _rank(sev: Any) -> int:
        return _SEVERITY_RANK.get(str(sev), 0)

    worst = max((str(a["severity"]) for a in open_alerts.values()), key=_rank, default=OK)
    # OI-1330: within a severity the per-ITEM keys (kind "item": `jobs.failed:job:<id>`,
    # `quarantine.census:doc:<id>:<CODE>`) are named after every other key, so a burst of item alerts
    # never pushes a different alert into "+N more"; the items are named by their own check's line.
    named = sorted(
        open_alerts,
        key=lambda k: (-_rank(open_alerts[k]["severity"]), open_alerts[k].get("kind") == "item", k),
    )
    shown = ", ".join(named[:_ALERTS_NAMED_CAP])
    if len(named) > _ALERTS_NAMED_CAP:
        shown += f", +{len(named) - _ALERTS_NAMED_CAP} more"
    rows.append(
        (
            worst if open_alerts else OK,
            "health alerts",
            ("none open" if not open_alerts else f"{len(open_alerts)} open: {shown}"),
        )
    )
    return rows
