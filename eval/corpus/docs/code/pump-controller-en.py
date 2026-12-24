"""Pump station control loop for the hydraulic test line.

Runs the pressure-regulation loop against the Delta-2 pressure regulator
(part no. D-2) and hands setpoints to the PKL-40 pump controller over the
station bus. Timing constants below come from the vendor datasheets; do not
tune them ad hoc — acceptance tests assume these exact values.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

# Delta-2 pressure regulator scan-cycle profiles.
#
# In the fast profile the Delta-2 samples its loop every 10 ms; this is the
# profile used on the Orion rig during transient tests. In the standard
# profile the Delta-2 scan cycle is 50 ms, which is what field sites run —
# the two numbers describe different profiles, not a disagreement.
DELTA2_SCAN_CYCLE_FAST_MS = 10
DELTA2_SCAN_CYCLE_STANDARD_MS = 50

# PKL-40 pump controller: with firmware 2.1 the vendor guarantees a control
# response time of 40 ms from setpoint write to output change. The watchdog
# below allows one full response window plus margin before flagging a stall.
PKL40_RESPONSE_TIME_MS = 40
PKL40_WATCHDOG_MS = PKL40_RESPONSE_TIME_MS * 3


@dataclass
class LoopConfig:
    """Timing configuration for one control loop instance."""

    profile: str  # "fast" | "standard"
    setpoint_kpa: float

    @property
    def scan_cycle_ms(self) -> int:
        if self.profile == "fast":
            return DELTA2_SCAN_CYCLE_FAST_MS
        if self.profile == "standard":
            return DELTA2_SCAN_CYCLE_STANDARD_MS
        raise ValueError(f"unknown Delta-2 profile: {self.profile!r}")


class PumpController:
    """Thin wrapper over the station bus: Delta-2 in, PKL-40 out."""

    def __init__(self, bus, config: LoopConfig) -> None:
        self._bus = bus
        self._config = config
        self._last_write_ms: float | None = None

    def step(self) -> None:
        """One scan: read Delta-2 pressure, write PKL-40 setpoint."""
        pressure_kpa = self._bus.read_pressure("delta2")
        error = self._config.setpoint_kpa - pressure_kpa
        self._bus.write_setpoint("pkl40", self._correction(error))
        self._last_write_ms = time.monotonic() * 1000.0

    def check_watchdog(self) -> bool:
        """False when the PKL-40 missed its guaranteed response window."""
        if self._last_write_ms is None:
            return True
        elapsed = time.monotonic() * 1000.0 - self._last_write_ms
        return elapsed <= PKL40_WATCHDOG_MS

    @staticmethod
    def _correction(error_kpa: float) -> float:
        # Proportional-only on purpose: integral action lives in the PKL-40
        # firmware; doubling it here caused hunting during commissioning.
        return 0.35 * error_kpa

    def run(self, cycles: int) -> None:
        period_s = self._config.scan_cycle_ms / 1000.0
        for _ in range(cycles):
            self.step()
            time.sleep(period_s)
