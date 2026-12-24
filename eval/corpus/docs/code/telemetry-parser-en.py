"""Telemetry frame parser for DF-7 and PKL-40 station streams.

The DF-7 electromagnetic flow sensor and the PKL-40 pump controller share
one RS-485 telemetry line. Frames are fixed-width, little-endian, CRC-16
tail. This module only parses; polling cadence lives in the scheduler.

Timing notes (from the vendor documentation, relied on by the scheduler):

- The DF-7 flow sensor settles within its rated response time of 5 ms, so a
  reading taken one frame after a flow change is already trustworthy.
- The PKL-40 publishes exactly one status frame per scan cycle of 20 ms;
  seeing two frames inside one window means a retransmission, keep the last.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

FRAME_LEN = 16
SYNC = b"\xaa\x55"

# Source ids on the shared line.
SRC_DF7_FLOW_SENSOR = 0x07  # DF-7 electromagnetic flow sensor
SRC_PKL40_CONTROLLER = 0x28  # PKL-40 pump controller

# One PKL-40 status frame per 20 ms scan cycle (see module docstring).
PKL40_FRAME_PERIOD_MS = 20
# DF-7 readings valid 5 ms after a step change (rated response time).
DF7_SETTLING_MS = 5


@dataclass(frozen=True)
class TelemetryFrame:
    source: int
    sequence: int
    value: float
    flags: int


class FrameError(ValueError):
    """Raised on sync loss, bad CRC or unknown source id."""


def _crc16(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def parse_frame(raw: bytes) -> TelemetryFrame:
    """Parse one 16-byte frame; raises FrameError on any violation."""
    if len(raw) != FRAME_LEN:
        raise FrameError(f"frame length {len(raw)}, expected {FRAME_LEN}")
    if raw[:2] != SYNC:
        raise FrameError("sync marker missing")
    source, sequence = raw[2], struct.unpack_from("<H", raw, 3)[0]
    if source not in (SRC_DF7_FLOW_SENSOR, SRC_PKL40_CONTROLLER):
        raise FrameError(f"unknown source id 0x{source:02x}")
    (crc_stored,) = struct.unpack_from("<H", raw, FRAME_LEN - 2)
    if _crc16(raw[: FRAME_LEN - 2]) != crc_stored:
        raise FrameError("CRC mismatch")
    (value,) = struct.unpack_from("<f", raw, 5)
    return TelemetryFrame(source=source, sequence=sequence, value=value, flags=raw[9])


def dedupe_pkl40(frames: list[TelemetryFrame]) -> list[TelemetryFrame]:
    """Drop PKL-40 retransmissions: keep the last frame per sequence number."""
    latest: dict[int, TelemetryFrame] = {}
    out: list[TelemetryFrame] = []
    for frame in frames:
        if frame.source != SRC_PKL40_CONTROLLER:
            out.append(frame)
            continue
        latest[frame.sequence] = frame
    out.extend(latest[seq] for seq in sorted(latest))
    return out
