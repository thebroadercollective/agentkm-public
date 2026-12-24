"""E7 / OI-238 — `[health]` thresholds.

⚠ **TOML-ONLY, BY CONTRACT (design §5 delta 9 — the 0037 lesson).** These keys are NEVER
seeded into ``km.config``: once a key exists there, ``effective_config`` overlays it and
editing ``km.toml`` does nothing, silently. So the loader takes the RAW toml dict and there
is deliberately no ``effective_config`` path into this module. The same sentence is repeated
as a comment at the ``[health]`` block in ``km.toml``.

``extra="forbid"`` is load-bearing too: a typo in the toml that silently kept the default is
how a "tuned" threshold turns out never to have been applied.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

__all__ = ["HealthThresholds", "load_thresholds"]

#: A Postgres interval literal we are willing to interpolate into ``SET LOCAL`` (which takes
#: no bind parameters). Anything else is refused at LOAD time rather than at query time.
_TIMEOUT_RE = re.compile(r"^\d{1,7}(ms|s|min)?$")


class HealthThresholds(BaseModel):
    """v1 thresholds. Dev-tuned constants (design §4 "honest limits"): they move with
    measurement, and the pre-registered outlier bounds get their D-IMPL-191 demonstration on
    the first real drain that runs under them."""

    model_config = ConfigDict(extra="forbid")

    # --- cost bounds (OI-201: every check is index-backed AND time-boxed) ---
    statement_timeout: str = "30s"

    # --- jobs ---
    jobs_failed_warn: int = 1
    jobs_failed_fail: int = 50
    jobs_stuck_age_s: float = 3600.0
    #: OI-238 residual 3 (W8-3 lane H) — PER-STAGE stuck bounds, falling back to the global one
    #: for any stage not named. Construct (a), re-founded after round 1 got it wrong: the measured
    #: thing is ``now() - claimed_at`` and ``make_heartbeat`` refreshes that every
    #: ``heartbeat_interval_s`` on a healthy job, so the bound is NOT a stage's wall clock (extract
    #: legitimately runs 40 min average / 7.5 h worst) — it is the heartbeat interval plus the
    #: LONGEST LEGITIMATE UN-BEATEN window, i.e. one model call including its in-client attempts.
    #: Computed from committed constants by ``scripts/w8-3-laneH/stuck_bound_derivation.py``:
    #: the ONE-attempt un-beaten window (``km.orchestrator.bounds.unbeaten_window_s``). Since the
    #: R-124-3 gateway-mirror commit (gateway 3700 s) extract / ocr / figure carry that window
    #: (poll_s 30 + gateway 3700 + 100 + the longest pause + 60 s; OI-1323: the pause is the job-bound transient
    #: ladder's last step x (1 + jitter), 90 s under L2 -> 3980 s; 4100 s covers every ladder put to the owner —
    #: report-only WARN); embed keeps 963 s (its one-attempt window is 480 s with the ladder's longest pause; a
    #: job-bound embed CHAIN on the OI-1323 ladder can exceed 963 s in total, harmless under the per-attempt beat). These defaults
    #: equal the shipped km.toml rows (the toml block's own contract).
    #:
    #: ⚠ For EXTRACT the operative mechanism is the REAPER, not this check: the orchestrator
    #: requeues a running job at ``stale_running_timeout_s`` (7200 s, above the 4100 s bound),
    #: and ``km health`` runs on demand with no timer (D-IMPL-200). Extract's bound earns its place by removing a FALSE WARN
    #: (a healthy call reads stuck under the global 3600 s), not by catching a hung job. For
    #: embed, ocr and figure it both tightens and catches.
    jobs_stuck_age_s_by_stage: dict[str, float] = Field(
        default_factory=lambda: {
            "extract": 4100.0,
            "ocr": 4100.0,
            "figure": 4100.0,
            "embed": 963.0,
        }
    )
    jobs_queue_age_warn_s: float = 86_400.0
    jobs_queue_age_fail_s: float = 604_800.0

    # --- quarantine ---
    quarantine_delta_warn: int = 1

    # --- sampled invariant probes ---
    #: How many recent documents to descend into (documents is the only small, safe entry
    #: point — never scan claims/page_revisions by created_at, which has no index).
    doc_sample_n: int = 25
    #: OI-238 residual 1 (W8-3 lane H): what fraction of the document sample stays anchored on the
    #: NEWEST documents. `provenance.spot` sampled the newest N deterministically, so the one
    #: invariant whose breach is silent was never checked against an OLD document — a re-extraction
    #: or a canon rebuild could ungroundedly rewrite history and the probe would never look. The
    #: rest of the sample is drawn at RANDOM across the corpus. Not 0: a regression usually arrives
    #: with new ingestion, and a purely random sample would notice it later than today's does.
    provenance_sample_newest_fraction: float = 0.4
    provenance_sample_n: int = 25
    lint_sample_n: int = 10

    # --- advisory drift ---
    advisory_drift_warn_pp: float = 5.0
    advisory_drift_fail_pp: float = 15.0

    # --- infra staleness (hours) ---
    embed_canary_window_h: float = 24.0
    embed_canary_stale_h: float = 26.0
    host_probe_stale_h: float = 2.0
    backup_stale_h: float = 30.0
    degradations_window_h: float = 24.0

    # --- A6 / OI-170: the standing bind-ledger false-merge census ---
    #: WARN above this guard-residual RATE (hits / post-epoch `resolver.bind` rows).
    #: **PROVISIONAL** and recorded as such (build plan A6-7): it replaces the deployed
    #: `DESIGNATOR_CENSUS_WARN_MAX = 4`, an ABSOLUTE count taken on a 27,670-bind corpus that
    #: transfers to no other one. 0.0002 is 4/27,670 re-expressed as a rate so the WARN keeps
    #: the same meaning on today's ledger; E-final's post-drain reading is the baseline that
    #: SETS it. The residual never gates anything (construct validity: the deployed guard
    #: removes its own numerator), so a wrong value here costs an operator line, not a run.
    guard_residual_warn_rate: float = 0.0002
    #: Row/group cap on every census read (OI-201). Hitting it is reported as truncation, never
    #: silently: corpus A carried 16,645 bind rows and 42,375 aliases, so this is ~2x headroom
    #: at today's scale and the reading degrades to an explicit LOWER BOUND beyond it.
    census_limit: int = 200_000

    # --- ingest.outlier (the "different document" detector) ---
    outlier_mad_k: float = 3.5
    outlier_min_axes: int = 2
    #: Fewer scored documents than this and the median/MAD baseline is not a baseline.
    outlier_min_docs: int = 8
    #: Hard LIMIT on the per-document loop. The corpus is 131 docs today; this is the fence
    #: that keeps the check bounded when it is not.
    outlier_max_docs: int = 200

    @property
    def statement_timeout_ms(self) -> int:
        """``statement_timeout`` in milliseconds, read the way Postgres reads it (a bare number
        is milliseconds). OI-721: the SNAPSHOT ENVELOPE the degradation catalog runs under in
        ``km health`` — the same per-check bound every other check already has."""
        m = _TIMEOUT_RE.match(self.statement_timeout)
        if m is None:  # unreachable: the validator refused it at load
            raise ValueError(f"statement_timeout {self.statement_timeout!r} is not a literal")
        n = int(self.statement_timeout[: m.start(1)] if m.group(1) else self.statement_timeout)
        return n * {None: 1, "ms": 1, "s": 1000, "min": 60_000}[m.group(1)]

    @field_validator("statement_timeout")
    @classmethod
    def _timeout_is_a_literal(cls, v: str) -> str:
        if not _TIMEOUT_RE.match(v):
            raise ValueError(
                f"statement_timeout {v!r} is not a bare Postgres interval literal "
                "(e.g. '30s', '500ms', '2min')"
            )
        return v


def load_thresholds(toml: dict[str, Any] | None) -> HealthThresholds:
    """Build the thresholds from a raw ``km.toml`` dict. ``{}`` / missing block = defaults."""
    block = (toml or {}).get("health") or {}
    return HealthThresholds.model_validate(block)


#: Keys the `[health]` block may carry — exported so a doc/test can assert the toml and the
#: model have not drifted apart.
HEALTH_TOML_KEYS: frozenset[str] = frozenset(HealthThresholds.model_fields)
