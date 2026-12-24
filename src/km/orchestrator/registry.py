"""Stage-handler registry. Handler modules register at import time;
km.orchestrator.stages (Task 14) imports every handler module so registration
side effects run. Pinned in docs/plans/wave-3a-spine-ingest.md.
"""

from __future__ import annotations

from km.orchestrator.core import StageHandler

HANDLERS: dict[str, StageHandler] = {}


def register(stage: str):
    """Class decorator: instantiate and register a StageHandler for `stage`."""

    def deco(cls):
        HANDLERS[stage] = cls()
        return cls

    return deco
