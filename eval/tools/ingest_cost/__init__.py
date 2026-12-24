"""W8-3 lane P — the ingestion cost model's instruments (OI-393, OI-117, OI-68, OI-136).

Five read-only censuses over E-final's FROZEN data, plus the OI-68 repetition census:

``scorecard``
    census A — the frozen ``f-scorecard.json`` per-stage tables (no DB, no plane).
``jobs_census``
    census B — per-document, per-stage wall time / attempts / queue proxy from a BRACKETED read
    of live ``km.jobs``.
``ledger_census``
    census C — the per-stage, per-ENGINE model-request census, built on
    :func:`km.common.gateway_ledger.read` (imported, never forked — that module is lane L's
    under the W8-3 charter §6).
``tails``
    census D — the two tails the wave plan names: ``contradict`` (regressed on the PERSISTED
    ``contradict.run`` audit-ref covariates, never on claims squared) and ``regen_pages`` (a
    PLANE stage, so its ceiling is bounded by engine headroom, not by ``pool = 4``).
``repetition``
    OI-68 — how close legitimately repetitive text comes to
    ``repetition_detection.min_count = 120``, on BOTH the OCR and the extract populations.

**These are instruments, not runlines**: W8-4 step 4 re-runs them against the instrumented
measurement, so every reading is a pure function of frozen inputs wherever it can be, and every
DB read is bracketed, ``EXPLAIN``-ed and frozen into the lane's run root.

**Nothing here is a gate.** A cost model is a diagnostic (D-IMPL-278 decision 1): no verdict, no
threshold that acts, no ``km.strata_gates`` row. The one ranking rule ("recommend DOWN below 3 %
of drain wall") is a PRE-REGISTERED CONVENTION, not a measured floor.

Run as ``PYTHONPATH=$PWD/src:$PWD/eval/tools python -m ingest_cost.cli <subcommand>``.
"""

from __future__ import annotations

# No ``__all__`` here on purpose: the submodules are imported by name (``from ingest_cost import
# jobs_census``), and naming them in ``__all__`` without importing them is the
# ``reportUnsupportedDunderAll`` diagnostic — five warnings bought for nothing.
