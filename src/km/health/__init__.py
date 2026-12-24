"""E7 / OI-238 — the automatic self-health engine.

WHAT THIS IS. A read-only, no-human, no-LLM check suite that runs the same code three ways:
``km health`` (CLI), ``km-health.timer`` (systemd; shipped disabled, enabled by the owner,
R-138-1 — ``systemctl is-enabled`` says what a host does), and ``GET /api/health`` (the admin UI's read).
D-IMPL-200 ruling 4's "automatic" means no *human cadence* is required, not that a recurring
process gets enabled behind the owner's back.

THE CONTRACT IT LIVES UNDER (D-IMPL-200 ruling 5): **detect, record, notify — act never.** No
check mutates any plane. The only writes are one ``health.snapshot`` audit row per run, and
``health.alert`` / ``health.clear`` rows on crossings. Remedies are DOCUMENTED COMMANDS in
:mod:`km.health.levers` that a human runs in a terminal; r5's second half — "the admin must
have the information and the tools to undo damage done before the decision" — is why that table
ships with the engine rather than living in a runbook nobody opens mid-incident.

═══════════════════════════════════════════════════════════════════════════════════════════
THE REUSE BOUNDARY (design §5 delta 1, BINDING — the F1 finding)
═══════════════════════════════════════════════════════════════════════════════════════════
``km.health`` **does not re-implement any degradation class.** For every overlapping surface it
CONSUMES :func:`km.common.degradations.report.build_report`, the existing closed-vocabulary
catalog whose non-drift property is non-negotiable — advisory share, OCR runaway, OCR
near-blank and the quarantine-adjacent force-accept path are read from there, under their own
class ids, and are never re-counted here. Two systems counting the same condition is how a
class ends up green in one surface and red in another, which is the exact failure OI-29 exists
to remove.

What this engine ADDS, because nothing else measures it:

* **jobs** — failed / stuck / queue-age (reusing ``km ingest progress``'s query shape);
* **provenance.spot** — invariant 1, sampled and re-verified with the write path's own
  :func:`km.claims.grounding.ground_claim`;
* **pages.lint_spot** — published revisions re-linted against a FRESHLY computed resolvable
  pool (``km.synth``'s importable ``citation_lint``/``resolvable_ids``);
* **ingest.outlier** — the owner's focus scenario: "this document is different and the plane is
  struggling on it", on five robust axes;
* the **adjudication** and **serving/infra** wraps, which READ the persisted results the
  existing timers and ``km status`` machinery already write, and never re-probe.

COST IS THE SAFETY PROPERTY (OI-201). On this box a read-only query took the cluster down for
nine minutes. Every check is index-backed, LIMIT- or sample-bounded, and runs under
``SET LOCAL statement_timeout``; nothing aggregates a ``vector(1024)`` column.
"""

from __future__ import annotations

from km.health.config import HealthThresholds, load_thresholds
from km.health.types import (
    FAIL,
    OK,
    UNKNOWN,
    WARN,
    AxisReading,
    CheckResult,
    HealthSnapshot,
    OutlierFinding,
    worst,
)

__all__ = [
    "FAIL",
    "OK",
    "UNKNOWN",
    "WARN",
    "AxisReading",
    "CheckResult",
    "HealthSnapshot",
    "HealthThresholds",
    "OutlierFinding",
    "load_thresholds",
    "worst",
]
