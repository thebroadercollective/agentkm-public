"""OI-182 — the strata-gate MARGIN GUARD, as an explicit declaration.

Three cells of the 500-doc run cleared their bar by less than 0.01 and 62,870 claims rode
those margins: ``chat/ru`` f1 **0.7527 >= 0.75**, ``standard/en`` modality **0.8599 >= 0.85**,
``techdoc/en`` modality **0.8581 >= 0.85**. OI-182's complaint is that *"a cell that lights
within noise is indistinguishable from one that failed"*.

**Owner ruling (session 67, 2026-09-04; D-IMPL-240 row A3):** build a margin guard, margin
**0.01**, and a cell inside it is recorded ``lit-marginal`` and counts as failing in its language's verdict.

This module is the declaration half of that guard: the constant, the metric allow-list, the
Python twin of the SQL rule and the rendered vocabulary all live in ONE place so no string is
invented twice.

Where the guard actually BITES is a STORED GENERATED column ``km.strata_gates.marginal``
(``migrations/0041_strata_gates_margin_trust.sql``) plus one ``OR marginal`` in
:data:`km.claims.strata._CENSUS_SQL`. That shape is deliberate and is the
D-IMPL-191 "name a NON-MODEL mechanism" answer:

* a generated column cannot be bypassed by a writer that forgets it — Postgres computes it
  from the same row's ``measured``/``threshold``;
* ``deploy/schema-snapshot.sh`` renders ``pg_attrdef`` expressions, so the **0.01 constant is
  inside ``migrations/expected-schema.txt``** and an out-of-band widening of the margin shows
  up as a schema-drift alarm in ``km status``;
* a ``km.toml [gates]`` key would have been admin-editable the moment it was seeded into
  ``km.config`` (``effective_config`` overlays it), i.e. a guard an admin can move after
  seeing the numbers — the opposite of what OI-182 asks for.

**Precision (review [F3]).** ``measured`` and ``threshold`` are ``real`` (float4). The SQL
casts to ``float8`` AFTER float4 rounding, so the Python twin must round-trip BOTH operands
through float32 before subtracting or the two halves disagree at the boundary: ``0.76`` vs
``0.75`` is ``0.010000000000000009`` in naive float64 (not marginal) and
``0.009999990463256836`` from the stored float4s (marginal). ``measured`` is deliberately NOT
widened to ``float8``: the storage type is what the guard has to reason about.

**Honest limit — this is a CONVENTION, not a measured noise floor** (construct validity (d),
D-IMPL-246). The run-to-run movement of these very cells is ~0.10 (the same ``chat/ru`` cell
read 0.7527 under one extractor and 0.6559 under the next) and the binomial sampling error at
n~100 is ~0.04 — four times the guard. So a cell that SURVIVES the guard is not thereby shown
solid, and nobody may cite "lit, not marginal" as evidence. CLAUDE.md invariant 5's "a lit cell
is not evidence…" sentence still governs. :func:`se_distance` is the criterion that would
actually track the measured thing; it is rendered REPORT-ONLY beside the flat margin and is
never gated on without a ruling.
"""

from __future__ import annotations

import importlib
import struct

__all__ = [
    "MARGIN",
    "MARGIN_EXEMPT_METRICS",
    "MARGIN_F32_ABOVE",
    "MARGIN_F32_BELOW",
    "MARGIN_GUARDED_METRICS",
    "MARGIN_OI",
    "STATUS_FAIL",
    "STATUS_LIT",
    "STATUS_MARGINAL",
    "float32",
    "gate_status",
    "is_marginal",
    "margin_distance",
    "se_distance",
    "writer_metrics",
]

#: The pre-registered margin (owner, D-IMPL-240 A3). NOT a measured noise floor — see the
#: module docstring. Widening it is a migration + a fingerprint rebuild + an addendum row;
#: three tests and the schema fingerprint make a silent widening loud.
MARGIN: float = 0.01

#: The open item that owns the guard.
MARGIN_OI = "OI-182"

#: The stage whose rows drive the claim plane. ``km.claims.strata``'s ``degrading`` reads
#: ``stage='extraction'`` only, so a hairline resolution/contradiction row is a reporting
#: fact and not a claim-plane one — the DDL carries the same predicate.
MARGIN_STAGE = "extraction"

#: Metrics the 0.01 is COMMENSURATE with — accuracy-scale extraction metrics on [0,1] whose
#: bars sit at 0.75/0.85. Adding a member is a NEW migration (the DDL carries the same list)
#: plus a fingerprint rebuild; ``test_strata_margin.py`` pins the two together.
#:
#: * ``f1`` / ``modality_accuracy`` — the two metrics the owner pre-registered 0.01 against.
#:
#: ⚠ A4's ``silver_recall_floor`` / ``silver_precision`` were guarded here from 0041 until
#: **migration 0044**, while the promotion rule was unpinned (binding A4-1). They are now
#: EXEMPT: the owner pinned ``silver-matched-control-v1`` (D-IMPL-273 / ruling O4), a matched
#: control whose own delta IS its margin — see :data:`MARGIN_EXEMPT_METRICS`.
MARGIN_GUARDED_METRICS: frozenset[str] = frozenset({"f1", "modality_accuracy"})

#: Every other metric a writer can put in ``km.strata_gates``, and WHY the flat 0.01 does not
#: apply to it. This set is not decoration: :func:`writer_metrics` + a test assert that
#: GUARDED | EXEMPT covers everything the writers emit, which is the closure of the
#: allow-list's fail-open (a new metric would otherwise be silently unguarded).
#:
#: * ``spot_check_recall_floor`` / ``spot_check_precision`` — **[F1]/[F5], the load-bearing
#:   exemption.** D-IMPL-235's demotion rule R-2 is a BOTH-metrics, powered-cells,
#:   ``threshold = control - delta (0.10)`` rule that a single ROW cannot see. A per-row 0.01
#:   guard would let ONE metric — or an under-powered cell's deliberately-passing rows —
#:   degrade a language-cell, which R-2 forbids; that instrument's delta already IS its
#:   margin. ``spot_state`` (the language-wide demotion) is unchanged by the guard, and
#:   needs a FAILING row, so no marginal row can reach it either.
#: * ``citation_fail_rate_parity`` (bar 0.1412) and ``false_merge``/``false_split``
#:   (``[gates].false_merge_max`` = 0.005) are small lower-is-better RATES: an absolute 0.01
#:   is comparable to — or larger than — the bar itself, so the guard would be nonsense there.
#: * ``silver_recall_floor`` / ``silver_precision`` — **A4's promotion metrics, moved here by
#:   migration 0044** (owner ruling O4, D-IMPL-273). PREREG §5 pre-committed to the move: the
#:   pinned rule ``silver-matched-control-v1`` is a matched control, ``threshold =
#:   control - 0.10``, so its delta already IS its margin — the same argument the
#:   ``spot_check_%`` entry above carries. A flat 0.01 pre-registered against ABSOLUTE bars at
#:   0.75/0.85 is not commensurate with a RELATIVE bar, and double-counting two unrelated
#:   margins makes the verdict more sensitive to the implementation than to the thing measured
#:   (D-IMPL-246). From 0044 on, δ = 0.10 is the ONLY margin behind a silver row — a
#:   TRANSFERRED convention, not a measured floor, so D-IMPL-253's warning about 0.01 applies
#:   to 0.10 with equal force.
#:
#:   ⚠ **Corrected 2026-09-11 (session 80, evaluation finding E-53).** *Previously:* "Verified
#:   against the frozen E5 pack: the move changes no verdict (the smallest ruled-branch margin
#:   is 0.0168)." That is E5-PACK text, time-scoped to a pack this rule was never registered
#:   against. On the pack the owner DID register ``silver-matched-control-v1`` against
#:   (``eval/silver/strata-efinal/``, sha ``51a06730…``, E-final §G.6, 2026-09-10, D-IMPL-275)
#:   two written rows clear their matched-control bar by LESS than 0.01 — ``html/ru``
#:   ``silver_recall_floor`` by **+0.0097** and ``standard/ru`` ``silver_precision`` by
#:   **+0.0033** — so on the REGISTERED pack the exemption does change a reading: under the old
#:   guard both rows would have been ``lit-marginal`` (``html/ru``'s claims advisory;
#:   ``standard/ru`` is degraded regardless by its FAILED ``T1-transferred`` ``f1`` row,
#:   OI-339). Owner ruling O4 stands anyway because its warrant is pack-INDEPENDENT — the
#:   PREREG §5 pre-commitment, 0.01 being incommensurate with a RELATIVE bar, and the
#:   no-stacked-margins argument above — never the E5 verification. The residual (two hairline
#:   silver rows carrying no margin but δ) is carried under OI-192; re-admitting ``silver_*``
#:   to the guard would be a NEW migration plus a D-IMPL-191 review and is the owner's call,
#:   not a housekeeping fold.
#:
#:   The same stale sentence stands in the header of
#:   ``migrations/0044_strata_gates_margin_silver_exempt.sql`` (line 29) and is deliberately
#:   NOT edited: that migration is APPLIED, and an applied migration file is a historical
#:   record under the migration-hygiene rule (OI-115). It is corrected BY CITATION from here —
#:   the same read-only-baseline pattern the addendum uses for Design §3.
#: * ``walk_provisional_trust`` rows carry no measurement at all (NULL/NULL posture rows).
#: * ``link_precision`` and ``type_accuracy`` are suite-level rows on the ``'*'`` sentinel
#:   cell; they never enter ``degrading``.
MARGIN_EXEMPT_METRICS: frozenset[str] = frozenset(
    {
        "spot_check_recall_floor",
        "spot_check_precision",
        "silver_recall_floor",
        "silver_precision",
        "citation_fail_rate_parity",
        "walk_provisional_trust",
        "link_precision",
        "false_merge",
        "false_split",
        "type_accuracy",
    }
)

#: The rendered vocabulary. One spelling, shared by ``km strata show``, the ``km status``
#: strata line and the D-IMPL text.
STATUS_LIT = "lit"
STATUS_MARGINAL = "lit-marginal"
STATUS_FAIL = "fail"


def float32(x: float) -> float:
    """Round ``x`` to the nearest float32 and return it as a Python float.

    This is what the ``real`` column does to a value on the way in. Both halves of the rule
    have to do it before subtracting or they disagree at the boundary ([F3]).
    """
    return struct.unpack("<f", struct.pack("<f", float(x)))[0]


def _next_float32_up(x: float) -> float:
    bits = struct.unpack("<I", struct.pack("<f", x))[0]
    return struct.unpack("<f", struct.pack("<I", bits + 1))[0]


#: The two adjacent float32 values that straddle :data:`MARGIN`. There is NO pair of float32
#: values whose difference is exactly the double ``0.01`` (float32 spacing near 0.85 is
#: ~6e-8 and 0.01 is not an integer multiple of it), so these are the tightest boundary
#: operands that exist and are what the strict-``<`` test uses in both halves.
MARGIN_F32_BELOW: float = float32(MARGIN)
MARGIN_F32_ABOVE: float = _next_float32_up(MARGIN_F32_BELOW)


def margin_distance(measured: float, threshold: float) -> float:
    """``abs(f32(measured) - f32(threshold))`` — the distance from the bar, in metric units.

    Direction-agnostic on purpose: guarded by ``passing``, a higher-is-better metric gives
    ``measured - threshold`` and a lower-is-better one gives ``threshold - measured``, and
    the guard is about the DISTANCE either way. Byte-identical to the DDL's
    ``abs(measured::float8 - threshold::float8)`` because the operands are already float4.
    """
    return abs(float32(measured) - float32(threshold))


def is_marginal(
    *,
    stage: str,
    metric: str,
    measured: float | None,
    threshold: float | None,
    passing: bool,
) -> bool:
    """The Python twin of ``km.strata_gates.marginal``'s generated expression.

    True iff the row PASSED, is a guarded extraction metric, carries both numbers, and
    clears its bar by strictly less than :data:`MARGIN`.

    ``measured``/``threshold`` are round-tripped through float32 first — they are stored in
    ``real`` columns and the SQL casts to ``float8`` AFTER that rounding, so a naive float64
    subtraction of the source literals disagrees with Postgres at the boundary ([F3]).

    ``tests/integration/test_migration_0041.py::test_the_sql_and_python_halves_of_the_rule_agree``
    is what keeps this function and the DDL from drifting; if you change one, change both.
    """
    if not passing:
        # `marginal` only ever qualifies a PASS. It removes trust and never grants any.
        return False
    if stage != MARGIN_STAGE or metric not in MARGIN_GUARDED_METRICS:
        return False
    if measured is None or threshold is None:
        return False
    return margin_distance(measured, threshold) < MARGIN


def gate_status(*, passing: bool, marginal: bool) -> str:
    """``fail`` | ``lit-marginal`` | ``lit`` — the rendered three-state reading of a row."""
    if not passing:
        if marginal:
            raise ValueError(
                "a failing row cannot be marginal: km.strata_gates.marginal is generated "
                "under `passing AND ...`, so this combination is unreachable and naming it "
                "would invent a fourth state nothing writes"
            )
        return STATUS_FAIL
    return STATUS_MARGINAL if marginal else STATUS_LIT


def se_distance(*, measured: float, threshold: float, n: int | None) -> float | None:
    """Distance from the bar in BINOMIAL STANDARD-ERROR units — **report-only** (A3-10).

    ``(measured - threshold) / sqrt(p(1-p)/n)`` with ``p = measured``. This is the criterion
    that actually tracks the measured thing (construct validity (b)): the flat 0.01 is a
    convention, while an SE-scaled distance moves with the pack's power. It is rendered
    beside the flat margin in ``km strata show`` and is **never gated on** — doing so would
    be a new criterion and needs its own ruling.

    ``None`` when the row records no usable denominator (every row written before A4's
    ``evidence`` column existed) or when the SE is zero (a perfect or empty reading has no
    finite distance in SE units — say nothing rather than render an infinity).
    """
    if n is None or n <= 0:
        return None
    p = float(measured)
    var = p * (1.0 - p) / float(n)
    if var <= 0.0:
        return None
    return (float(measured) - float(threshold)) / (var**0.5)


def writer_metrics() -> frozenset[str]:
    """Every metric name that can reach ``km.strata_gates``, read from the WRITERS.

    Enumerated rather than restated, so a new metric fails
    ``test_every_metric_the_writers_can_emit_is_classified`` instead of quietly landing
    outside the allow-list. The three (post-A4, four) writers are:

    * ``km.evalx.report`` — the eval reporter, for the suites it actually writes
      (``_WRITE_SUITES``), through ``_METRIC_ALIAS``;
    * ``km.claims.spot_check`` — the language spot check (``SPOT_CHECK_METRICS``);
    * ``km.evalx.strata_seed`` — the OI-66 walk seed's two metrics;
    * ``km.claims.silver_promote`` — A4's promotion writer (``PROMOTION_METRICS``), imported
      lazily so this module stays importable before A4 lands.
    """
    from km.claims.spot_check import SPOT_CHECK_METRICS
    from km.evalx.report import _METRIC_ALIAS, _STRATUM_GATES, _SUITE_GATES, _WRITE_SUITES

    names: set[str] = set()
    for suite in _WRITE_SUITES:
        alias = _METRIC_ALIAS.get(suite, {})
        for table in (_STRATUM_GATES, _SUITE_GATES):
            for _gate, metric, _direction in table.get(suite, []):
                names.add(alias.get(metric, metric))
    names.update(SPOT_CHECK_METRICS)

    from km.evalx.strata_seed import SEED_METRICS

    names.update(SEED_METRICS)

    # A4's promotion writer, imported DYNAMICALLY: A3 lands (and must be mergeable) before A4,
    # and a static `from km.claims.silver_promote import ...` under a try/except is still a
    # resolution error for pyright while that module does not exist. The two metric names it
    # emits are already in MARGIN_GUARDED_METRICS above, so the closure test is honest either
    # way; this keeps the enumeration reading from the writer once the writer exists.
    try:
        promote = importlib.import_module("km.claims.silver_promote")
    except ModuleNotFoundError:  # pragma: no cover — A4 not landed yet
        pass
    else:
        names.update(promote.PROMOTION_METRICS)

    return frozenset(names)
