"""OI-29 — the unified silent-degradation surface.

THE OWNER'S STANDING VALUE, which this package exists to satisfy: *silent fail-safe
degradations (provenance strip, advisory, fallbacks) must be discoverable and alertable — read
PERSISTED STATE, not just metrics.*

Two mechanisms behind one façade (design §1), because degradations have two shapes and only one
of them needs a ledger:

* :mod:`.registry` — the declarative catalog of EVERY class, event- and state-shaped alike. One
  catalog is what makes this a *surface* rather than another pile of status lines: ``km status``,
  the admin API and the frontend all render the same data, so a class added once appears in all
  three.
* :mod:`.record` — the ledger writer/reader for EVENT-shaped classes, which are the ones that
  leave no durable state today. State-shaped classes deliberately do NOT write here; mirroring
  ``claims.advisory``'s 156,691 rows into a ledger would create a second source of truth that
  drifts from the first, which is the one failure mode a discoverability system may not have.
* :mod:`.probes` — the bounded read-only probes and the runner that renders the section.
* :mod:`.retrieval` — the OI-122 retrieval producers, absorbed from ``km/retrieval/degrade.py``
  (design §4): the first instance of this mechanism, not a parallel one.
"""

from __future__ import annotations

from km.common.degradations.probes import (
    DEFAULT_WINDOW_HOURS,
    SECTION_HEADER,
    ProbeResult,
    run_probe,
    run_section,
)

# ⚠ The writer FUNCTION `record()` is deliberately NOT re-exported here: it would shadow the
# `record` SUBMODULE, so `from km.common.degradations import record` would silently hand a
# caller the function where it expected the module. Import it explicitly:
#     from km.common.degradations.record import record
from km.common.degradations.record import (
    MARKER_MIN_INTERVAL_S,
    exception_detail,
    recent,
    reset_marker_throttle,
)
from km.common.degradations.registry import CATALOG, DegradationClass, get, probed_classes

__all__ = [
    "CATALOG",
    "DEFAULT_WINDOW_HOURS",
    "DegradationClass",
    "MARKER_MIN_INTERVAL_S",
    "ProbeResult",
    "SECTION_HEADER",
    "exception_detail",
    "get",
    "probed_classes",
    "recent",
    "reset_marker_throttle",
    "run_probe",
    "run_section",
]
