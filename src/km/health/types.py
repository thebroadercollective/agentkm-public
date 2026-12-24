"""E7 / OI-238 — the health engine's boundary shapes.

One typed payload for every check, so the CLI, the `km status` block and the admin API
render the SAME thing (the OI-29 lesson: a class visible in one surface and invisible in
another is how thirty-five degradation classes ended up with six status lines).
"""

from __future__ import annotations

import datetime as _dt
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "FAIL",
    "OK",
    "STATUS_ORDER",
    "UNKNOWN",
    "WARN",
    "AxisReading",
    "CheckResult",
    "HealthSnapshot",
    "OutlierFinding",
    "Status",
    "worst",
]

OK = "OK"
WARN = "WARN"
FAIL = "FAIL"
UNKNOWN = "UNKNOWN"

Status = Literal["OK", "WARN", "FAIL", "UNKNOWN"]

#: Severity order, worst last. UNKNOWN sits ABOVE OK and BELOW FAIL deliberately: "we did not
#: measure this" must not render green (the §5.2 rule-3 lie), but it is a weaker statement than
#: a measured failure, so a run with one FAIL and one UNKNOWN reads FAIL.
STATUS_ORDER: tuple[str, ...] = (OK, UNKNOWN, WARN, FAIL)


def worst(statuses: list[str]) -> str:
    """The worst status in ``statuses``; ``UNKNOWN`` for an empty list (nothing measured)."""
    if not statuses:
        return UNKNOWN
    return max(statuses, key=lambda s: STATUS_ORDER.index(s) if s in STATUS_ORDER else 0)


class CheckResult(BaseModel):
    """One check's verdict. ``evidence`` names the QUERY OR PROBE the number came from — the
    operator's "if I do not trust this line, what do I go look at?" field, carried as data so
    every surface shows it rather than only whoever reads the source."""

    model_config = ConfigDict(extra="forbid")

    check_id: str
    plane: str
    status: Status
    measured: dict[str, Any] = Field(default_factory=dict)
    evidence: str
    #: Key into :mod:`km.health.levers`. NOT a button: r5 keeps acting in the terminal.
    undo_hint: str | None = None
    #: One human-readable line for `km health` / the UI. Never the sole carrier of a number —
    #: everything a consumer might compute on lives in ``measured``.
    detail: str = ""


class AxisReading(BaseModel):
    """One outlier axis for one document, with the robust baseline it was judged against."""

    model_config = ConfigDict(extra="forbid")

    axis: str
    value: float
    median: float
    mad: float
    lo: float
    hi: float
    beyond: bool


class OutlierFinding(BaseModel):
    """A document the plane is struggling on — the owner's focus scenario, made visible."""

    model_config = ConfigDict(extra="forbid")

    doc_id: str
    filename: str
    source_type: str = ""
    axes: list[AxisReading] = Field(default_factory=list)

    @property
    def beyond_axes(self) -> list[str]:
        return [a.axis for a in self.axes if a.beyond]


class HealthSnapshot(BaseModel):
    """The whole run. Persisted verbatim as the ``health.snapshot`` audit row's ``ref``."""

    model_config = ConfigDict(extra="forbid")

    generated_at: _dt.datetime
    checks: list[CheckResult] = Field(default_factory=list)
    outliers: list[OutlierFinding] = Field(default_factory=list)
    #: Robust (median/MAD) per-axis baselines, stored WITH the snapshot so the next run can
    #: say what moved and a reader can re-derive the verdict without re-querying the corpus.
    baselines: dict[str, Any] = Field(default_factory=dict)
    #: Carried figures the next run diffs against (advisory share, quarantine census, ...).
    carried: dict[str, Any] = Field(default_factory=dict)
    duration_ms: int = 0

    @property
    def status(self) -> str:
        return worst([c.status for c in self.checks])

    def summary(self) -> dict[str, int]:
        counts = {s: 0 for s in STATUS_ORDER}
        for c in self.checks:
            counts[c.status] = counts.get(c.status, 0) + 1
        return {
            "checks": len(self.checks),
            "ok": counts[OK],
            "warn": counts[WARN],
            "fail": counts[FAIL],
            "unknown": counts[UNKNOWN],
            "outliers": len(self.outliers),
        }
