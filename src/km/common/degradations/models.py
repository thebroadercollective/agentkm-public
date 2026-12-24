"""The endpoint -> model map's ledger classes and their ONE emit helper (session 146 lane L1; owner R-146-14 /
R-146-16; PLAN-MODELMAP-BUILD 1.1 (c) and (d) — the shared contract).

The eight class ids below are registered ONCE in :mod:`km.common.degradations.registry` (planes ``model`` and
``extract``). Every lane that writes one calls :func:`emit` and edits neither the registry nor
:mod:`km.common.degradations.retrieval`.

THE THROTTLE IS "ONCE PER PROCESS PER KEY". The caller names the key (an endpoint, an (endpoint, role) pair, ...);
the first call for a (class, key) writes one row and every later call in the same process writes nothing and
returns False. The ledger's own per-(class, severity) interval is BYPASSED (``throttle=False``) on purpose: it would
drop the row of a SECOND endpoint of the same class inside its 300 s window. A standing condition is therefore one
row per process; the standing signal is the health row of the same name (a later lane), not a stream of rows.

WHERE A ROW GOES. A ``model.*`` row describes the installation's serve, which is corpus-global: on the personal plane
it is written through the CORPUS engine (never the caller's personal connection): its plane ``model`` is one of
``km.common.db.CORPUS_WRITE_DEGRADATION_PLANES``, so :func:`km.common.degradations.record.record` routes it as it routes
the ``llm`` / ``embed`` planes (RV-L1 m5). ``extract.*`` rows describe one document's extraction and stay on the plane
of the process that writes them.

A report command (``km status``, ``km models show``, ``km models check``) NEVER calls :func:`emit` (the house rule of
``qa.read_qa_status``): it prints the fault itself.

Never raises (the ledger writer's contract).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Hashable, Mapping
from typing import Any

logger = logging.getLogger(__name__)

__all__ = [
    "CLASS_IDS",
    "EXTRACT_MODEL_SPLIT",
    "HEALTH_CHECK_IDS",
    "MODEL_AMBIGUOUS",
    "MODEL_RECORD_MISMATCH",
    "MODEL_RECORD_MISSING",
    "MODEL_UNBOUND",
    "MODEL_UNPROFILED",
    "MODEL_UNREAD",
    "MODEL_UNREAD_ANSWERING",
    "emit",
    "reset_emitted",
]

#: The live read differs from the record's entry (status ``mismatch``).
MODEL_RECORD_MISMATCH = "model.record_mismatch"
#: The record is present but unusable (malformed), or has no entry for an endpoint whose read succeeded
#: (status ``observed``).
MODEL_RECORD_MISSING = "model.record_missing"
#: The live read names more than one model behind an endpoint (status ``ambiguous``).
MODEL_AMBIGUOUS = "model.ambiguous"
#: A K-TUNED choice ran on its named default: the mapped model has no row for a role that has rows.
MODEL_UNPROFILED = "model.unprofiled"
#: No entry and no positive read in this process (status ``unbound``).
MODEL_UNBOUND = "model.unbound"
#: An endpoint answered calls while its identity was unread (written by a later lane).
MODEL_UNREAD_ANSWERING = "model.unread_answering"
#: The live read failed now; the entry (or the last positive read) is followed (status ``unread``).
MODEL_UNREAD = "model.unread"
#: One extraction job's batches were answered by more than one model (written by the extraction lane).
EXTRACT_MODEL_SPLIT = "extract.model_split"

#: Every class id of the map, in the contract's order.
CLASS_IDS: tuple[str, ...] = (
    MODEL_RECORD_MISMATCH,
    MODEL_RECORD_MISSING,
    MODEL_AMBIGUOUS,
    MODEL_UNPROFILED,
    MODEL_UNBOUND,
    MODEL_UNREAD_ANSWERING,
    MODEL_UNREAD,
    EXTRACT_MODEL_SPLIT,
)

#: The standing ``km health`` check ids a later lane declares and writes — NAMES ONLY here (the contract fixes them so
#: no two lanes coin different ones). Nothing in this module or in lane L1 implements a check.
HEALTH_CHECK_IDS: tuple[str, ...] = (
    "model.mismatch",
    "model.ambiguous",
    "model.unprofiled",
    "model.unbound",
    "model.unread_answering",
)

_lock = threading.Lock()
_emitted: set[tuple[str, Hashable]] = set()


def reset_emitted() -> None:
    """Forget every (class, key) already written by this process (tests; a process start does it too)."""
    with _lock:
        _emitted.clear()


def emit(
    cls: str,
    *,
    key: Hashable,
    severity: str = "warn",
    detail: Mapping[str, Any] | None = None,
    subject_type: str | None = None,
    subject_id: Any = None,
) -> bool:
    """Write ONE ledger row for ``cls`` the first time this process sees ``(cls, key)``; False afterwards.

    ``cls`` must be one of :data:`CLASS_IDS` (any other id is refused and logged: the map's classes are written here and
    nowhere else, and every other class keeps its own writer). ``detail`` carries ids, names and counts only — never an
    exception's text (wire-safety, T10-DA-1). Returns True when a row was written. Never raises.
    """
    if cls not in CLASS_IDS:
        logger.error("degradations.models.emit refused a class outside the map's set: %s", cls)
        return False
    marker = (cls, key)
    with _lock:
        if marker in _emitted:
            return False
        _emitted.add(marker)
    try:
        from km.common.degradations.record import record

        # On the personal plane record() writes the model.* rows to km itself: the plane `model` is one of
        # km.common.db.CORPUS_WRITE_DEGRADATION_PLANES (RV-L1 m5) — no engine is chosen here.
        return record(
            cls,
            severity=severity,
            subject_type=subject_type,
            subject_id=subject_id,
            detail=dict(detail or {}),
            throttle=False,
        )
    except Exception as exc:  # noqa: BLE001 — the ledger writer never raises; this is a belt for its imports
        logger.error(
            "degradations.models.emit failed for %s (swallowed): %s", cls, type(exc).__name__
        )
        return False
