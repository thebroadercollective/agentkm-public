"""THE ACTIVE REBUILD of this process (DESIGN-KG r1.6 1.11 steps (0) and (4)): how a stage's own code learns, while the rebuild
driver runs it, that it is in a recorded run or in a replay, and where to write or read.

The driver is the ONLY writer of the copy from D0 to the swap and runs the stages itself, one job at a time, in this
process (1.11 (0)); so the session is a PROCESS-WIDE value set by the driver for the run's length (a stage may embed from
a worker thread: a context variable would not reach it). Outside a rebuild :func:`current` is ``None`` and every stage
runs as it does today.

FOR LANE L2 (the replay-mode reads and the guard's record, PLAN-K3 r1 L2; CONTRACT-K3 3.6): ``current()`` is read inside
the lever's branch, never at module level (CONTRACT-K3 3.7). In a RECORD session, the namesake guard's outcome is written
through ``session.recorder.guard(...)`` in the stage's own transaction; in a REPLAY session, ``session.source`` is the
ReplaySource (vectors, guard outcomes, addresses) and no embed call is made. The vectors themselves are logged and served
at the client seam by the driver (km.graph.rebuild.jobs), whatever code path asks: lane L2 needs no vector hook."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Final

from km.graph.contract.replay import ReplaySource
from km.graph.errors import ContractViolation
from km.graph.rebuild.log import Recorder

__all__ = ["MODE_RECORD", "MODE_REPLAY", "RebuildSession", "activate", "current"]

MODE_RECORD: Final = "record"
MODE_REPLAY: Final = "replay"


@dataclass(frozen=True)
class RebuildSession:
    """One run: its id and mode; ``recorder`` in a record session, ``source`` in a replay session."""

    run_id: str
    mode: str
    recorder: Recorder | None = None
    source: ReplaySource | None = None

    def __post_init__(self) -> None:
        if self.mode == MODE_RECORD and (self.recorder is None or self.source is not None):
            raise ContractViolation("a record session carries a recorder and no source")
        if self.mode == MODE_REPLAY and (self.source is None or self.recorder is not None):
            raise ContractViolation("a replay session carries a source and no recorder")
        if self.mode not in (MODE_RECORD, MODE_REPLAY):
            raise ContractViolation("rebuild session mode: record or replay")


_LOCK = threading.Lock()
_ACTIVE: RebuildSession | None = None


def current() -> RebuildSession | None:
    """The process's active rebuild, or ``None`` (today's behaviour)."""
    return _ACTIVE


@contextmanager
def activate(session: RebuildSession) -> Iterator[RebuildSession]:
    """Make ``session`` the process's active rebuild for the block. One at a time: a second refuses."""
    global _ACTIVE
    with _LOCK:
        if _ACTIVE is not None:
            raise ContractViolation("a rebuild session is already active in this process")
        _ACTIVE = session
    try:
        yield session
    finally:
        with _LOCK:
            _ACTIVE = None
