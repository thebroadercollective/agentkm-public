"""E7 / OI-238 — the per-run context every check receives.

Three jobs, all of them about cost and honesty:

* **Cost bound (OI-201).** ``bound()`` sets ``SET LOCAL statement_timeout`` from the toml. On
  this box read-only is NOT a safety property — query COST is: a read-only ``GROUP BY`` over a
  ``vector(1024)`` column once took the whole cluster down for nine minutes. Every check calls
  it, and no check aggregates a vector column.
* **One degradation read.** ``degradation_report()`` memoizes
  :func:`km.common.degradations.report.build_report`, so the wrap consumes the EXISTING
  closed-vocabulary registry once per run rather than re-implementing (or re-querying) any
  degradation class — design §5 delta 1.
* **The previous snapshot.** Drift checks (advisory share, quarantine census) and the outlier
  detector's "since the last snapshot" window read it here and nowhere else.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from km.common.config import Config
from km.health.config import HealthThresholds

__all__ = ["HealthContext"]


@dataclass
class HealthContext:
    conn: Any
    cfg: Config
    thresholds: HealthThresholds
    now: _dt.datetime
    #: The previous ``health.snapshot`` row's payload, or ``None`` on the very first run.
    previous: dict[str, Any] | None = None
    _degradations: dict[str, Any] | None = field(default=None, init=False, repr=False)
    _degradations_error: str = field(default="", init=False, repr=False)

    # ------------------------------------------------------------------ cost bound
    def bound(self) -> None:
        """Apply the per-check statement timeout. Safe to call repeatedly.

        ``SET LOCAL`` takes no bind parameters, so the value is interpolated — which is
        exactly why :class:`~km.health.config.HealthThresholds` refuses anything that is not
        a bare Postgres interval literal at LOAD time.
        """
        self.conn.execute(
            text(f"SET LOCAL statement_timeout = '{self.thresholds.statement_timeout}'")
        )

    # ------------------------------------------------------------------ carried state
    @property
    def previous_generated_at(self) -> _dt.datetime | None:
        raw = (self.previous or {}).get("generated_at")
        if not raw:
            return None
        if isinstance(raw, _dt.datetime):
            return raw
        try:
            return _dt.datetime.fromisoformat(str(raw))
        except ValueError:
            return None

    def carried(self, key: str, default: Any = None) -> Any:
        """A figure the previous snapshot stored for the next run to diff against."""
        return ((self.previous or {}).get("carried") or {}).get(key, default)

    # ------------------------------------------------------------------ degradations wrap
    def degradation_report(self) -> dict[str, Any]:
        """The OI-29 catalog, built ONCE per run. ``{}`` (with the reason in
        :attr:`degradation_error`) if it could not be built — never a raise, because a
        reporting surface that crashes reports nothing."""
        if self._degradations is None:
            from km.common.degradations.report import build_report

            try:
                # OI-721: the catalog runs in the SNAPSHOT ENVELOPE — `km health`'s own per-check
                # bound — not under the `km status` cost budgets, so a probe that outgrew its
                # status budget still READS here (and is reported as over it, R-121-10).
                self._degradations = build_report(
                    self.conn,
                    int(self.thresholds.degradations_window_h),
                    snapshot_timeout_ms=self.thresholds.statement_timeout_ms,
                )
            except Exception as exc:  # noqa: BLE001 — the failure IS a reported state
                self._degradations = {}
                self._degradations_error = str(exc).splitlines()[0][:200]
        return self._degradations

    @property
    def degradation_error(self) -> str:
        return self._degradations_error
