"""R-133-10 (session 133, lane TOFF) — ``tension.levers``: say when the tension producer or tension
user-visibility is switched OFF (``km.common.tension_levers``).

A config read only — no DB, no model, never a write. OFF reads WARN with the lever named: a switched-off
producer and hidden callouts are a deliberate degradation of FR-E3 / FR-R5 by owner ruling and must be
visible, never silent (the OI-29 discoverability rule). An invalid lever value reads WARN naming it (the
workers and km-api refuse to start on one).

OI-696 (session 142, lane psp-nv2): held back by lane TOFF (9ef763aec) because a new check id moves the W8-5
§F scorer's pre-registered HV vector; re-added with that vector's revision — amendment PD-12 (class
w9-storep, scripts/w8-5/AMENDMENTS-score_f_w8.txt), whose HV table pre-registers it.
"""

from __future__ import annotations

from km.common import tension_levers
from km.health.context import HealthContext
from km.health.types import OK, WARN, CheckResult

__all__ = ["CHECK_IDS", "PLANE", "check_tension_levers"]

PLANE = "config"
CHECK_IDS: tuple[str, ...] = ("tension.levers",)


def check_tension_levers(ctx: HealthContext) -> list[CheckResult]:
    rows = tension_levers.status_rows(ctx.cfg.toml)
    try:
        producer, visible = tension_levers.validate(ctx.cfg.toml)
        measured: dict[str, object] = {"producer_enabled": producer, "user_visible": visible}
    except ValueError as exc:
        measured = {"error": str(exc)}
    status = WARN if any(r[0] != OK for r in rows) else OK
    return [
        CheckResult(
            check_id="tension.levers",
            plane=PLANE,
            status=status,
            measured=measured,
            evidence="km.toml [contradiction] producer_enabled / user_visible (km.common.tension_levers)",
            detail="; ".join(f"{label}: {detail}" for _st, label, detail in rows),
        )
    ]
