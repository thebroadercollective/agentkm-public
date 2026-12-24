"""OI-29 — the bounded read-only probes behind the catalog, and the runner that executes them.

A probe answers ONE question: *what is the posture of this degradation class right now?* For
state-shaped classes it reads the class's existing home table; for event-shaped ones it reads
``km.degradations``. Either way it is read-only, bounded, and returns ``(posture, detail,
value)`` — never a partial number.

THE COST BUDGET IS THE DESIGN (§3.4). ``km status`` is an operator command, not a dashboard: a
status command that takes seconds stops being run, and a status surface nobody runs is a silent
degradation with extra steps. So every probe declares ``budget_ms`` on its registry entry, the
runner enforces the class's stated ``timeout_ms`` (default 2 × ``budget_ms``) per probe as a
``SET LOCAL statement_timeout``, and a registration-time test
holds the sum of the section under 1,000 ms.

THREE RULES THE RUNNER ENFORCES, each learned the hard way:

1. **Each probe runs in its own SAVEPOINT.** ``SET LOCAL`` is transaction-scoped and is undone by
   a savepoint rollback, so the timeout and ``work_mem`` cannot leak into the caller's session;
   and a probe that errors aborts only its own subtransaction. The alternative — the F3
   ``_abort_recover`` habit of rolling the WHOLE connection back — worked, but one failed query
   there silently truncated the rest of the report.
2. **A probe that could not run renders WARN/unknown, never OK, and never a partial number**
   (§2.8 ``meta.probe_failed``). A discoverability surface that reports OK for something it
   failed to measure is itself the silent degradation it exists to catch.

   ⚠ OI-437 REFINES THIS, it does not relax it. A partial number is still forbidden; a NAMED
   LOWER BOUND is not a partial number — "≥20,000 advisory claims in a bounded read of 20,000
   index rows" is a complete statement about a bounded population, and it is strictly more
   useful than UNKNOWN to an operator reading ``km status`` every 45 minutes during a drain.
   The two probes that timed out on live ``km`` (``claims.advisory``,
   ``synth.projection_truncated``) therefore spend their STATED ``timeout_ms`` on an exact read
   first and a bounded one second, and the payload of a bounded reading OMITS the keys an exact
   one carries so nothing downstream can read it as a census.
3. **OI-201 shapes, always.** Bounded, index-backed or small-table, ``EXPLAIN``-checked at
   registration, and NEVER ``GROUP BY``/``ORDER BY``/``DISTINCT`` over a ``vector(1024)`` column
   — a read-only query of exactly that shape took the whole cluster down for ~9 minutes on
   2026-08-04 and nothing alerted.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import TextClause, text

from km.claims import judge_rescue as judge_rescue_mod
from km.claims import strata as strata_mod
from km.claims import strata_margin
from km.claims.strata_trust import Trust
from km.common.degradations import arrangement_identity as arrangement_identity_mod
from km.common.degradations import census_scope, record, registry
from km.common.degradations import disk as disk_mod
from km.common.degradations.labels import (
    OI487_SUSPECT,
    OI487_SUSPECT_TAG,
    SINGLE_SIGHTING_LABEL,
    SINGLE_SIGHTING_LABEL_SHORT,
    SINGLE_SIGHTING_REASON,
    T1_SUSPECT_EVIDENCE_KEY,
    t1_suspect_tag,
)
from km.common.degradations.registry import DegradationClass
from km.ingest import ocr_conf_census as ocr_conf_census_mod

logger = logging.getLogger(__name__)

__all__ = [
    "OK",
    "WARN",
    "FAIL",
    "SECTION_HEADER",
    "DEFAULT_WINDOW_HOURS",
    "SECTION_BUDGET_MS",
    "PROBE_WORK_MEM",
    "CLASS_POSTURE_RULES",
    "ClassReading",
    "ProbeResult",
    "class_postures",
    "explain_specs",
    "is_statement_timeout",
    "run_probe",
    "run_section",
    "clip_detail",
    "single_sighting_clause",
    "T1_SUSPECT_SQL_PREDICATE",
    "T1_SUSPECT_TAIL",
]

OK = "ok"
WARN = "warn"
FAIL = "fail"

DEFAULT_WINDOW_HOURS = 24

#: Total wall-clock the whole section may cost (design §3.4). Held by a registration-time test.
#:
#: ⚠ RAISED 1000 → 1050 when the OI-52 strata-exemption class was registered (session 29 wave 3).
#: The design's 1,000 ms had been consumed EXACTLY by the ten session-A probes, which froze the
#: catalog: no further class could be registered without a budget edit, and a catalog that cannot
#: grow is one whose next class gets left out — the invisible-degradation failure this whole epic
#: exists to end. The number is a worst-case sum of per-probe HARD STOPS, not observed cost, and
#: the added class declares 20 ms against a sub-millisecond measurement on a 29-row table.
#:
#: The standing rule survives intact and is the reason this note exists: **a budget is never
#: raised to make a SLOW probe fit.** The way to add a class is to measure it and declare what it
#: costs; if that does not fit, the section is full and something has to earn its place.
#:
#: ⚠ RAISED 1050 → 1100 in session B, once, for the ``instrumented_events`` line. Session B adds
#: FIVE newly-instrumented event classes (sentinel-unreadable, sibling-drop, reference-plane
#: recover, fingerprint-lost, cluster restart) and they share ONE 50 ms line instead of taking
#: five: the query is a single grouped read of the indexed ledger, and five separate lines would
#: have cost 5× the budget to render five zeros. The alternative — leaving them off ``km status``
#: because the section was full — is the exact failure this epic exists to end.
#:
#: ⚠ RAISED 1100 → 1150 in session 74 (lane L4) for ``claims.si_write_norm`` (A14 / B-ii). The
#: standing rule was FOLLOWED, not bent: the probe was measured before its budget was declared.
#: ``EXPLAIN ANALYZE`` on live ``km`` (2026-09-07) put its WORST case — the backwards
#: ``audit_log_pkey`` walk that matches nothing and so reads all 132,889 rows — at **48.4 ms**,
#: and the identically-shaped ``contradict_guards`` at 2.6 ms with rows present. It declares 50,
#: which is what it costs. The section was again sitting EXACTLY on its ceiling (1,100 of 1,100),
#: which is the state the first note warns about: a catalog that cannot grow is one whose next
#: class gets left out.
#: ⚠ RAISED 1150 → 1200 in session 75 (lane L3) for ``claims.polarity_write_norm`` (OI-123 /
#: OI-169, D-IMPL-258 decision 3b). The standing rule was FOLLOWED again: the probe is the same
#: shape as ``si_write_norm`` — an ``ORDER BY id DESC LIMIT 1`` backwards walk of
#: ``audit_log_pkey`` — and it was MEASURED before its budget was declared. ``EXPLAIN (ANALYZE,
#: BUFFERS)`` on live ``km`` (2026-09-07) put its worst case, the walk that matches nothing and
#: therefore reads all 134,285 rows, at **36.1 ms** (all buffers shared-hit). It declares 50,
#: the same as its sibling, which leaves the 1.4x headroom a cold buffer pool needs; over
#: budget the row renders WARN/UNKNOWN, the fail-safe direction. Once the stage is live the
#: newest row sits at the head of the pkey and the walk stops within a few rows.
#:
#: ⚠ RAISED 1150 → 1180 in session 75 (lane L2) for ``ingest.figure_text_unparsed`` (A8 / L2).
#: The rule was followed: the probe's query is ``record.recent`` over ONE class name — the same
#: statement, the same params shape and the same declared 30 ms as ``chunk_oversized`` — and
#: ``EXPLAIN (ANALYZE, BUFFERS)`` on the lane DB (2026-09-07) produced the byte-identical plan
#: (Index Scan on ``degradations_ts_idx``, 3 shared buffer hits, 0.019 ms). It declares 30, which
#: is what its twin costs. The section was again sitting EXACTLY on its ceiling (1,150 of 1,150).
#:
#: ⚠ RAISED 1180 → 1210 in session 75 (lane L2, the owner's CHART GUARD ruling) for
#: ``ingest.figure_text_scaffold_only``. Same rule, same evidence: the probe is ``record.recent``
#: over ONE class name — statement-identical to ``figure_text_unparsed`` and ``chunk_oversized``,
#: differing only in the class literal — and ``EXPLAIN (ANALYZE, BUFFERS)`` on the lane DB
#: (2026-09-07) produced the same plan (Index Scan on ``degradations_ts_idx``). It declares the
#: same 30 ms those two declare. The section was AGAIN sitting exactly on its ceiling.
#: Controller at the L3×L2 merge (session 75): the two lanes raised the same ceiling independently
#: (1150 → 1200 for L3, 1150 → 1180 → 1210 for L2); the merged declaration is the SUM of the three
#: increments, 1150 + 50 + 30 + 30 = 1260, so every declared probe budget still fits under it.
#: ⚠ RAISED 1260 → 1290 in session 76 (lane F, the owner's SEARCHABLE-ONLY ruling — catalogue
#: row 9, the OI-45 residual) for ``ingest.figure_text_searchable_only``. The rule was followed
#: for the third time in a row: the probe is ``record.recent`` over ONE class name, statement-
#: identical to ``figure_text_unparsed`` / ``figure_text_scaffold_only`` and differing only in
#: the class literal, and ``EXPLAIN (ANALYZE, BUFFERS)`` on the lane DB (2026-09-08) produced
#: the same plan (Index Scan on ``degradations_class_ts_idx``). It declares the same 30 ms its
#: two twins declare. The section was AGAIN sitting exactly on its ceiling (1,260 of 1,260).
#: ⚠ RAISED 1290 → 1320 in session 81 (lane H, the owner's FURNITURE ruling RC on OI-337) for
#: ``ingest.figure_text_furniture_only``. The rule was followed for the fourth time in a row: the
#: probe is ``record.recent`` over ONE class name, statement-identical to its three twins and
#: differing only in the class literal, so it inherits their measured plan (Index Scan on
#: ``degradations_class_ts_idx``) and declares the same 30 ms. The section was AGAIN sitting
#: exactly on its ceiling (1,290 of 1,290).
#: ⚠ RAISED 1320 → 1350 in session 100 (lane G, OI-438) for ``ingest.hybrid_dots_absent``.
#: The rule was followed for the fifth time in a row: the probe is ``record.recent`` over ONE
#: class name, statement-identical to its four ``figure_text_*`` twins and differing only in the
#: class literal, and declares the same 30 ms. MEASURED, never inherited — the reading is at
#: ``eval/reports/session-100/oi438/lane-g/probes.out`` (P6/P7, 2026-09-20): on the LIVE ``km``
#: (146 ledger rows) ``EXPLAIN`` plans an **Index Scan using degradations_ts_idx** (cost 1.40,
#: the ``ts`` predicate driving it and the one-element class list applied as a Filter). ⚠ That
#: index is ``degradations_ts_idx``; the twins' notes name ``degradations_class_ts_idx`` for the
#: identical statement, which is the planner's choice at a given table size, not a property of
#: the SQL — so this note records what was read rather than repeating theirs. And on the 9-row
#: lane DB ``EXPLAIN (ANALYZE, BUFFERS)`` correctly takes a 1-buffer Seq Scan at
#: 0.053 ms. Either way the read is bounded and nowhere near 30 ms. The section was AGAIN
#: sitting exactly on its ceiling (1,320 of 1,320).
#: ⚠ RAISED 1350 → 1380 in session 101 (lane F, OI-430 / D-IMPL-300) for
#: ``claims.value_type_constraint`` — a class RETIRED in session 136 (owner ruling R-136-97, lane
#: VTRETIRE), whose 30 ms left the sum then (see the 1340 -> 1310 note at the constant). HISTORY,
#: kept for the reasoning only: its probe was the first in this catalogue measured BEFORE its budget
#: was declared, and the sibling shape (``si_write_norm``'s unbounded backwards ``audit_log_pkey``
#: walk) proved too expensive, so its statement was WINDOWED. The figures behind that call live in
#: ``eval/reports/session-101/step5/oi430/probe-explain.txt`` and ``explain.txt``; no test pins them
#: any more (their test went with the class), so read them from those files, never from here.
#: ⚠ FINDING from the same session-101 measurement (``km.audit_log`` at 358,063 rows, up from ~133k):
#: ``claims.si_write_norm`` and ``claims.polarity_write_norm`` had OUTGROWN their declared 50 ms; the
#: remedy was a PARTIAL index per action (the ``audit_log_host_probe_idx`` shape of migration 0047),
#: which migration 0050 landed in session 104 (the LOWERED 1410 -> 1260 note below).
#:
#: ⚠ MERGE (session 101, controller): lanes F (OI-430) and M (OI-313 row 1) EACH raised 1,350 -> 1,380
#: for their own 30 ms probe on separate branches; the true sum after both merges is 1,410 (1,350 + 30 + 30).
#:
#: 1,350 -> 1,380 on its branch, 1,380 -> 1,410 after the merge (OI-313 row 1, session 101): the cut-free OCR-confidence census joins the
#: section at 30 ms, the same envelope its nearest twin `hybrid_dots_absent` carries. MEASURED
#: rather than assumed, on the lane DB with EXPLAIN (ANALYZE, BUFFERS) and committed at
#: `eval/reports/session-101/lane-m/row1/dry_run_ocr_conf_census.out`: its two statements
#: execute WELL UNDER 0.1 ms together — the ledger read is an Index Scan on
#: `degradations_class_ts_idx`, the carrier read a 3-buffer Seq Scan of `documents` under a
#: LIMIT — against the 30 ms declared. ⚠ The exact Execution Times move in the hundredths from
#: run to run, so the budget rests on the ORDER and the .out is the artefact to quote, never a
#: digit copied into a comment. The section was again sitting exactly on its ceiling (1,350).
#: ⚠ LOWERED 1410 -> 1260 in session 104 (W8-5 lane M row M2, OI-441; Fable r1 M-1). Migration 0050
#: gives the three newest-row ``km.audit_log`` probes a PARTIAL index each, and their budgets are
#: re-declared against the before/after reading on the REAL 384,536 rows inside a rolled-back
#: transaction (``eval/reports/session-104/lane-m/build-log/oi441-scratch-demo.json``):
#: ``claims.si_write_norm`` 50 -> 10, ``claims.polarity_write_norm`` 50 -> 10,
#: ``claims.contradict_run`` 100 -> 30 (rule: max(10, 10 x worst warm post-index reading), rounded
#: up to 10 ms; the 2x hard stop carries a cold read). Old sum 1410 -> new sum 1410 - 40 - 40 - 70 =
#: 1260. The ceiling is LOWERED to the exact sum on purpose: a ceiling left at 1410 would leave 150 ms
#: of silent slack that the next slow probe could fill without anyone raising the constant, and the
#: "sits exactly on its ceiling" convention is what makes a raise visible in review.
#: ``tests/unit/common/degradations/test_oi441_budgets.py`` pins ``sum == SECTION_BUDGET_MS``.
#: ⚠ RAISED 1260 -> 1290 in session 108 (lane D, OI-487 W13): ``claims.class_example_hold`` joins
#: at 30 ms — the value-type constraint's declaration for the IDENTICAL windowed statement shape,
#: read on live ``km`` at 7.458 / 5.902 ms warm with no row present (the worst case;
#: ``eval/reports/session-108/lanes/d/d3/probe_explain.out.txt``). Raised to the exact new sum.
#: ⚠ RAISED 1290 -> 1320 in session 130 (lane W5, owner ruling R-123-3, OI-608 W5):
#: ``ingest.figure_text_analyzer_withheld`` joins at 30 ms — statement-identical to its
#: ``figure_text_*`` twins (``record.recent`` over ONE class), MEASURED on live ``km`` with
#: EXPLAIN (ANALYZE, BUFFERS) inside READ ONLY: an Index Scan using ``degradations_class_ts_idx``,
#: ``shared hit=2``, under 0.1 ms execution, the furniture twin read beside it
#: (``eval/reports/session-130/w5/probes/p02_probe_explain.out``). Raised to the exact new sum.
#: ⚠ RAISED 1320 -> 1340 in session 131 (lane O3L4, owner ruling R-131-18, OI-603): ``claims.support_judge``
#: joins at 20 ms — two reads, each on its OWN partial index (migration 0057: ``claims_judge_rescue_idx`` holds only
#: the rescued claims, ``audit_log_judge_rescue_idx`` the newest-row read of the 0050 shape), MEASURED with
#: EXPLAIN (ANALYZE, BUFFERS) on the lane clone with the migration applied
#: (``eval/reports/session-131/o3l4/l4build/judge_rescue_probe_explain.out``). Raised to the exact new sum. ⚠ (review r1
#: NIT-4) that reading is on an EMPTY km.claims (the planner rightly seq-scans 0 rows; the index path is shown under
#: enable_seqscan = off): it is not a measurement AT SCALE — the budget rests on the STRUCTURE (a partial index holding
#: only the rescued rows), not on a timing of a large table.
#: ⚠ LOWERED 1340 -> 1310 in session 136 (lane VTRETIRE, owner ruling R-136-97): the mint-time value-type
#: constraint (``claims.value_type_constraint``, OI-430) was RETIRED with its 30 ms probe. Lowered to the exact new
#: sum, the session-104 convention above.
#: ⚠ RAISED 1310 -> 1330 in session 142 (lane ops, OI-792; review r1 finding 3): ``ops.disk_space_low`` joins at
#: 20 ms. It runs NO SQL (``statvfs``, one per device), so the ``statement_timeout`` the runner sets has nothing to
#: cancel and the hard stop (2 x 20 = 40 ms) only decides whether the snapshot envelope REPORTS the class as
#: ``over_status_budget``. The declaration rests on the COLD call — one probe call in a fresh process, which is
#: what every ``km status`` and ``km health`` call is: it parses km.toml once, and that parse is the whole cost.
#: MEASURED on this host through ``run_probe`` on the lane database in the snapshot envelope, one call per fresh
#: interpreter: ``eval/reports/session-142/lanes/ops/probes/p09a_probe_timing_cold_budget10.out`` (before the
#: re-declaration) and ``p09b_probe_timing_cold.out`` (after); the reviewer's six cold readings and the lane's
#: pre-cache reading (``p03a_probe_timing_precache.out``) are of the same order, the worst of them above the
#: 10 ms this class first declared. Quote the files, never a digit from here. ⚠ ``p03_probe_timing.out`` (worst
#: well under 1 ms over 2,000 calls) is the WARM figure: it holds only for a long-lived process (km-api), where
#: the configured-path cache answers every call after the first. On a loaded host the cold call can still pass
#: the hard stop; that is reported, never refused (R-121-10), and no posture moves. Raised to the exact new sum.
#: ⚠ RAISED 1330 -> 1350 in session 143 (lane s143-ops, OI-975, owner R-142-297): ``ops.arrangement_identity_unread``
#: joins at 20 ms. Like ``ops.disk_space_low`` it runs NO SQL: one km.toml parse per fresh process (cached on the
#: file's mtime and size after that) and one read of the small serve-arrangement JSON. MEASURED cold, one
#: ``run_probe`` per fresh interpreter on the lane database: ``eval/reports/session-143/lanes/s143-ops/probes/
#: p05_oi975_probe_timing.out`` (quote the file, never a digit from here). Raised to the exact new sum.
#: ⚠ RAISED 1350 -> 1380 (after lane s143-ops's 1330 -> 1350 at the merge) in session 143 (lane s143-d3rec, R-143-11): ``llm.decide_recorder`` joins at 30 ms. Its cost
#: with every lever off is one km.toml read (no SQL); with every buildable site on it adds three index-backed reads a
#: site on km.decide_records plus one pg_locks read. MEASURED in a km status-like process on the lane database:
#: ``eval/reports/session-143/lanes/s143-d3rec/probes/p08_probe_timing.out``. Raised to the exact new sum.
#: ⚠ RAISED 1380 -> 1420 in session 143 (lane s143-failmark, controller D-584): ``claims.claim_stage_failed`` joins at
#: 40 ms. ONE statement, a seq scan of km.documents filtered to the live statuses whose ``meta ? key`` test detoasts
#: each live row's meta, so its cost grows with the live documents' meta bytes, not with the marks. MEASURED with
#: EXPLAIN (ANALYZE, BUFFERS) inside READ ONLY on the live store: ``eval/reports/session-143/lanes/s143-failmark/
#: probes/p01_claim_stage_failed_explain.out`` (quote the file, never a digit from here). At several times today's
#: live count it reaches its 2 x 40 ms hard stop and reads "probe TIMEOUT" (WARN, never silent); a partial index on
#: the key is the remedy then (a migration, not built here). Raised to the exact new sum.
#: ⚠ RAISED 1420 -> 1440 in session 145 (lane s145-oi980, OI-980, owner R-145-35): ``ingest.extract_truncated_region``
#: gains its probe at 20 ms. TWO statements: the per-side counts (km.doc_regions filtered to one code, joined to
#: km.documents by its primary key) and the bounded live-document listing with one lateral read per document on
#: ``degradations_class_ts_idx``. MEASURED with EXPLAIN (ANALYZE, BUFFERS) inside READ ONLY on the live store, beside a
#: run_probe timing: ``eval/reports/session-145/lanes/s145-oi980/probes/p02_live_reading.out.txt`` (quote the file,
#: never a digit from here). km.doc_regions is small and not in the cost gate's hot set. Raised to the exact new sum.
#: ⚠ RAISED 1440 -> 1450 in session 147 (lane s147-oi1230, OI-1230, owner R-147-125): ``ingest.digit_map_region`` joins
#: at 10 ms: the OI-980 per-side counts statement under its own code, and a bounded id listing only when a region stands.
#: MEASURED: eval/reports/session-147/lanes/s147-oi1230/kit/probe-timing.out. Raised to the exact new sum.
#: ⚠ RAISED 1450 -> 1510 in session 147 (lane s147-oi1231, OI-1231, owner R-147-136): ``claims.support_anchor_displaced``
#: joins at 60 ms for five classes on one line. TWO statements: the per-document anchor counters and rule stamp (a seq
#: scan of km.documents that detoasts meta, the ``claims.claim_stage_failed`` shape; it grows with the documents) and the
#: claim count of the documents an OLDER rule decided (an index-only scan of ``claims_doc_idx``; none once every document
#: is re-read). MEASURED with EXPLAIN (ANALYZE, BUFFERS) inside READ ONLY on the live store with EVERY document stale, its
#: worst case: ``eval/reports/session-147/lanes/s147-oi1231/kit/probe-explain.out`` (quote the file, never a digit from
#: here). Raised to the exact new sum.
#: ⚠ RAISED 1510 -> 1540 in session 147 (lane s147-w17, W1-7 / OI-1132, owner R-147-149): ``claims.fa_script_boundary``
#: gains its own probe at 30 ms. TWO statements: the window's ledger rows of the class (degradations_class_ts_idx) and
#: THE CONTRACT over the newest 15 recovering documents (their ledger rows, then their facts through claims_doc_idx,
#: filtered to the ones carrying the boundary key; it grows with those documents' facts, capped by the 15). MEASURED with
#: EXPLAIN (ANALYZE, BUFFERS) and a run_probe timing on a lane database with the 14 Farsi PDFs of the capture list
#: staged by the real extract commit (rolled back), at the landing head: the lane run root's (/home/user/km-runs/s147/
#: w17-build) kit-v212/counts/A7-probe-explain.out; at the cap, on synthetic rows: the W1-7 review's
#: rev/out/PROBE-BUDGET-SCALE.out (REVIEW-W17-code m-4; quote the files, never a digit from here); the live store was
#: not read (the lane's brief allows no read of km). Raised to the exact new sum.
#: ⚠ RAISED 1540 -> 1560 in session 147 (lane s147-attr, DESIGN-ATTRIBUTES r1 P0, owner R-147-283 D2):
#: ``claims.attribute_registry_budget`` joins at 20 ms. THREE statements, each bounded by construction: the km.config
#: row by its primary key, the newest RATE_WINDOW + 1 ``budget.reading`` rows of the budget and its newest
#: ``budget.acknowledged`` row, each on its own partial index of migration 0097 ((ref ->> 'budget'), id DESC) with a
#: LIMIT, so neither grows with the audit log; plus one km.toml parse per fresh process (cached on mtime and size).
#: It never counts the registry: the extract stage records the reading. MEASURED with EXPLAIN (ANALYZE, BUFFERS) and a
#: cold run_probe timing on the lane database: /home/user/km-runs/s147/lanes/attr/probe-timing.out (quote the file, never
#: a digit from here); the live store was not read (the indexes are not on km until 0097 is applied). Raised to the
#: exact new sum.
#: LOWERED 1560 -> 1540 in session 147 (OI-1378): the html/other exemption class went with its 20 ms.
SECTION_BUDGET_MS = 1540

#: Conservative per-probe ``work_mem``. OI-201 standing rule: a status probe must never be the
#: query that crosses the cgroup limit.
PROBE_WORK_MEM = "16MB"

#: PostgreSQL's SQLSTATE for "canceling statement due to statement timeout" / user cancel.
_SQLSTATE_QUERY_CANCELED = "57014"


def is_statement_timeout(exc: BaseException) -> bool:
    """True when ``exc`` is (or wraps) a cancelled statement — OI-437.

    Two discriminators, because only one of them is reliably present. SQLAlchemy WRAPS the
    driver error, so the DBAPI exception is reached through ``.orig``; psycopg carries the
    SQLSTATE, while a re-wrapped or stubbed error may only carry the class name. Accepting
    either keeps the discrimination working across the wrapping layers without importing
    psycopg into this leaf module.

    Why discriminate at all: "the database was busy" and "this probe is broken" are different
    operator actions, and before OI-437 both rendered the same ``posture UNKNOWN`` line.
    """
    seen: list[BaseException] = []
    cur: BaseException | None = exc
    while cur is not None and cur not in seen and len(seen) < 8:
        seen.append(cur)
        if getattr(cur, "sqlstate", None) == _SQLSTATE_QUERY_CANCELED:
            return True
        if type(cur).__name__ in ("QueryCanceled", "QueryCanceledError"):
            return True
        cur = getattr(cur, "orig", None)
    return False


#: OI-721 / OI-727 — the SNAPSHOT ENVELOPE (session 136, lane HEALTH).
#:
#: ``km status`` is an operator line run every 45 minutes during a drain, and its per-probe
#: ``timeout_ms`` is a COST BUDGET for that line (design §3.4). ``km health`` is a different
#: instrument: a one-shot, on-demand snapshot of record (the W9-H health snapshot, the §F HV
#: row) whose own per-check bound is ``[health].statement_timeout`` (OI-201's OOM / wall-clock
#: protection, outside R-121-10 by R-122-48). Before this, the catalog ``km health`` folds in was
#: read under the STATUS budgets, so on STORE-W (697k claims) three classes could not read at all
#: — ``claims.support_judge`` (40 ms; ~200 ms measured), ``ingest.ocr_conf_census`` (60 ms;
#: ~113 ms) and the ``claims.advisory`` exact census (200 ms) — and ``advisory.rate_drift`` read
#: UNKNOWN by construction (eval/reports/session-136/pir/probes/p27_probe_timing.out).
#:
#: So a caller may run the section in the snapshot envelope: every hard stop becomes
#: ``max(stated, envelope)`` (the advisory / projection EXACT reads included), and a probe that
#: ran past its STATUS budget is REPORTED (``ProbeResult.over_status_budget``), never refused —
#: R-121-10: a cost check reports, it never blocks. No status budget moves; ``km status`` is
#: byte-for-byte the same reading. Set only through ``run_probe`` / ``run_section``'s
#: ``snapshot_timeout_ms`` (a ContextVar, so the advisory and projection probes' INTERNAL
#: split reads see it without changing the probe-function signature every class shares).
_SNAPSHOT_TIMEOUT_MS: ContextVar[int | None] = ContextVar(
    "km_degradations_snapshot_timeout_ms", default=None
)


def effective_timeout_ms(stated: int) -> int:
    """A probe statement's hard stop: its STATED milliseconds, or the snapshot envelope if a
    caller set one and it is larger (OI-721). Never lower than the stated value."""
    envelope = _SNAPSHOT_TIMEOUT_MS.get()
    if envelope is None:
        return int(stated)
    return max(int(stated), int(envelope))


@contextmanager
def _statement_timeout(conn: Any, ms: int) -> Iterator[None]:
    """Run a block under its OWN ``statement_timeout``, in its own savepoint.

    The savepoint is what makes a cancelled statement RECOVERABLE: a cancel aborts the
    (sub)transaction, so without one the probe could not run its bounded fallback on the same
    connection at all — it would be back to UNKNOWN.

    ⚠ THE SAVEPOINT IS ROLLED BACK ON BOTH PATHS, not only on error. ``SET LOCAL`` is undone by a
    subtransaction ABORT and NOT by a ``RELEASE``, so committing the savepoint on success would
    leave this block's timeout in force for the rest of the probe — the leak this context manager
    exists to prevent. Rolling back costs nothing here: probes are read-only by contract (see the
    module docstring's rule 1, which is why ``run_probe`` rolls its own savepoint back too) and
    the rows have already been materialised into Python by the time the block exits.
    """
    sp = conn.begin_nested()
    try:
        conn.execute(text(f"SET LOCAL statement_timeout = {int(ms)}"))
        yield
    finally:
        sp.rollback()


#: The section header. The parenthetical is not decoration — it is design §3.5 rule 2: the
#: writer throttles per class, so counts are LOWER BOUNDS and the surface must say so rather than
#: let a reader treat "3 in 24 h" as exact.
SECTION_HEADER = (
    "Degradations:  ({h} h window; counts are lower bounds — writes are throttled per class)"
)


@dataclass
class ProbeResult:
    """One rendered row of the ``Degradations:`` section."""

    cls: DegradationClass
    label: str
    posture: str
    detail: str
    value: dict[str, Any] = field(default_factory=dict)
    #: False when the probe could not run. Rendered as WARN/unknown, NEVER omitted — omission is
    #: how a discoverability surface lies (design §6.2).
    probe_ok: bool = True
    #: OI-721 — WALL-CLOCK milliseconds the whole probe took, client time included (None when
    #: not measured, e.g. a canned result in a test). Report-only. ⚠ An UPPER bound on the
    #: database time the status ``statement_timeout`` limits (that one is per STATEMENT): a cold
    #: first call can spend tens of ms in Python (lane HEALTH probe p01, lane-DB dry run).
    elapsed_ms: float | None = None
    #: OI-721 — the class's STATUS hard stop (``registry.timeout_ms_for``), whatever envelope the
    #: probe actually ran under.
    status_timeout_ms: int | None = None
    #: OI-721 — the snapshot envelope the probe ran under (None = the status budget).
    envelope_ms: int | None = None

    @property
    def over_status_budget(self) -> bool:
        """OI-721 / R-121-10: in the snapshot envelope, the probe READ but its wall clock ran
        past the ``km status`` stop — i.e. it may not read on ``km status``.

        False outside the envelope: there a slow statement is CANCELLED and reported as a
        TIMEOUT, so "over" has no second meaning. Wall clock is an upper bound on statement
        time, so this can over-report, never under-report — the direction a report-only flag
        may err in. Reported so the cost is visible; it never blocks or changes the posture."""
        return (
            self.envelope_ms is not None
            and self.elapsed_ms is not None
            and self.status_timeout_ms is not None
            and self.elapsed_ms > self.status_timeout_ms
        )

    @property
    def classes(self) -> tuple[str, ...]:
        """Every class id this row reports on (a line may cover several classes)."""
        return (self.cls.id, *self.cls.covers)


def _fmt(n: int | float) -> str:
    return f"{int(n):,}"


def _excluded_note(summary: dict[str, Any]) -> str:
    """OI-720: the ledger occurrences on rejected / superseded documents ``record.recent`` left
    out of the count, named on the line (``""`` when there are none)."""
    return census_scope.excluded_clause(
        int(summary.get("n_on_excluded_docs") or 0), "occurrence(s)"
    )


def _cap_tier(cls: DegradationClass, posture: str) -> str:
    """Clamp a probe's posture to what the class's tier permits (design §5.1).

    A class registered ``info`` or ``accepted`` can never turn ``km status`` red, and a class
    registered ``warn`` can never FAIL. This is where design F-4 — *ship every new class at WARN
    and promote to FAIL only after one full campaign of observed behaviour* — is actually
    enforced, rather than left to each probe's discipline.

    ⚠ The ceiling is the MAXIMUM over the row's whole class set, not just the class that owns
    the probe. The "ask degradations" row is owned by ``retrieval.router_degraded`` (tier warn)
    but also reports ``retrieval.phase_mismatch`` (tier fail); taking only the owner's tier
    would silently clamp a measurement-invalidating phase mismatch down to a warning — a
    degradation surface quietly under-reporting a degradation.

    ⚠ AN EXPIRED SIGN-OFF LOSES ITS CEILING. ``accepted`` caps at WARN because the owner signed
    the risk off — but a sign-off with a lapsed :attr:`~.registry.DegradationClass.expires` is no
    longer a sign-off, so the ceiling lifts to FAIL on the day it runs out (design §5.2 rule 1;
    OI-52). Without this, the one tier that renders WARN-forever would also be the one tier whose
    end condition could not be enforced.
    """
    rank = {OK: 0, WARN: 1, FAIL: 2}
    tiers = {"info": 0, "accepted": 1, "warn": 1, "fail": 2}
    ceiling = max(tiers[cls.tier], *(tiers[registry.get(c).tier] for c in cls.covers or (cls.id,)))
    if cls.tier == "accepted" and registry.sign_off_expired(cls):
        ceiling = 2
    return {0: OK, 1: WARN, 2: FAIL}[min(rank.get(posture, 1), ceiling)]


# ========================================================================================
# Probes. Each takes (conn, hours) and returns (posture, detail, value).
# ========================================================================================
_RETRIEVAL_CLASSES = (
    "retrieval.router_degraded",
    "retrieval.synthesis_context_degraded",
    "retrieval.phase_mismatch",
    # Session-31: the composer-v2 context budget's two postures — it trimmed the selection to
    # fit the window, or it could not and the ask fell back to point-only.
    "retrieval.synthesis_context_trimmed",
    "retrieval.synthesis_context_overflow",
    # Session 136 lane g3 (OI-517, S117-Q023): the POINT path's budget trim, its own class (it rode the
    # synthesis class with path='point' until then).
    "retrieval.point_context_trimmed",
    # Session 136 lane g3 (Fable r1 MAJOR-1): R-110-12 tier 3's map phase fell open.
    "retrieval.tier3_map_failed",
    # Session-35 (OI-217 lever B): the query-translation-for-rerank call failed and the rerank
    # fell back to the ORIGINAL query — invisible everywhere else.
    "retrieval.rerank_translation_failed",
    # W8-2 session 90 lane R: the per-endpoint prompt registry could not identify the served
    # model, so the composer fell back to the role's DEFAULT prompt — and the identity is read
    # per PROCESS, so the state holds until km-api and the workers are restarted. This tuple is
    # what `km status`'s ask-degradations line filters the ledger by, so a class missing HERE is
    # written and never rendered; `test_retrieval_producers` pins the two sets together.
    "retrieval.prompt_identity_unread",
    # Session 113 lane L-KW: the LLM-keyword leg fell open (R-113-3).
    "retrieval.keyword_llm_failed",
    # Session 111 lane rr: the rerank identity read refused (unread / ambiguous / unregistered
    # weights behind km-rerank) and the ask failed as model_unavailable.
    "retrieval.rerank_identity_refused",
    # Session 111 lane rrt (R-110-11 B): an over-window rerank pair was scored on the part
    # that fits (the document cut by the profile's own tokenizer).
    "retrieval.rerank_input_truncated",
    # Session 141 P0.4 (R-141-1, conversational Ask; DARK): the conversation turn's four classes ride this line.
    # `conversation.history_trimmed` is REPORT-ONLY (tier info): counted here, never amber on its own (below).
    "conversation.interpreter_failed",
    "conversation.carried_source_missing",
    "conversation.history_trimmed",
    "conversation.floor_exceeded",
    # Session 141 integration I2 (lane CONSOL C2): Consolidate's outline fallback + over-budget section.
    "conversation.consolidate_outline_failed",
    "conversation.consolidate_section_over_budget",
    # Session 147 lane s147-titles2 (R-147-197): the display read of document titles failed open (km.titles.overlay).
    "retrieval.title_overlay_degraded",
)


def ask_degradations(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """`/ask` silent degradations in the window (OI-122), read from the ledger.

    ⚠ LABEL AND PHRASING ARE PINNED. The bring-up checklist (path-to-code-complete §3 step 2e)
    asserts that this line reads ``none in 24 h``; a rename silently stops that check from
    testing anything. See ``tests/unit/cli/test_status_degradations.py``.

    A phase mismatch renders FAIL rather than WARN (design §5.2 rule 1): it does not merely
    degrade an answer, it invalidates every answer-quality number taken while it holds.
    """
    summary = record.recent(conn, _RETRIEVAL_CLASSES, hours)
    if not summary["n_total"]:
        return OK, f"none in {hours} h", summary
    by = summary["by_class"]
    parts = ", ".join(f"{k.split('.', 1)[1]}={v['n']}" for k, v in sorted(by.items()))
    # Session 141 P0.4: a REPORT-ONLY (tier info) class is counted in the detail but never raises the posture on its
    # own — today that is only conversation.history_trimmed; every earlier class here is warn/fail, so their
    # posture is unchanged.
    alerting = [k for k in by if getattr(registry.CATALOG.get(k), "tier", "warn") != "info"]
    posture = FAIL if by.get("retrieval.phase_mismatch") else (WARN if alerting else OK)
    detail = f"≥{summary['n_total']} in {hours} h ({parts}); last {summary['last_ts']} — OI-122"
    if summary["dropped"]:
        detail += f"; ⚠ {summary['dropped']} ledger write(s) LOST — count is incomplete"
    return posture, detail, summary


#: The census groups by the STORED array and the ORDER-INSENSITIVE merge happens in Python
#: (below) — deliberately, and measured (OI-358).
#:
#: ``km.claims.advisory_reason`` is built with ``array_append``, so its order records which
#: stage stamped first: the E-final census rendered ``single_sighting,stratum_gate`` (24,009)
#: and ``stratum_gate,single_sighting`` (21,845) as two different degradations, and the
#: "+N more" tail counted permutations. Sorting inside the aggregate
#: (``GROUP BY ARRAY(SELECT unnest(advisory_reason) ORDER BY 1)``) fixes that but costs a
#: correlated sort PER ROW: measured on live `km` (307k advisory rows, 2026-09-11) it runs
#: 257–268 ms against 34–35 ms for this shape — over this class's declared ``budget_ms`` 150
#: and within a whisker of the hard stop (300 ms), i.e. a status line that would start failing
#: as the corpus grows. The groups are ~9 rows, so the canonicalisation is free in Python and
#: the SQL keeps its index-only plan.
#:
#: ⚠ OI-437 TIGHTENED THE MECHANISM THIS NOTE CITES. The 300 ms is now the class's STATED
#: ``timeout_ms``, not ``2 × budget_ms``, and the EXACT read gets only the first 200 ms of it —
#: so a sorted-aggregate variant at 257–268 ms would not merely be "close to the stop", it would
#: be cancelled and the line would render the bounded lower bound instead. The conclusion is
#: unchanged and stronger: do the canonicalisation in Python.
_ADVISORY_CENSUS_SQL = text(
    "SELECT advisory_reason AS reason, count(*) AS n"
    "  FROM km.claims"
    " WHERE advisory"
    " GROUP BY advisory_reason"
    " ORDER BY n DESC"
)

#: The denominator. `count(*) FROM km.claims` is itself a seq scan of a wide 282k-row table, and
#: a status line's DENOMINATOR does not get to cost that (design §3.4) — so the planner estimate
#: is used and the percentage is labelled approximate. Honest and free.
_CLAIMS_ESTIMATE_SQL = text(
    "SELECT GREATEST(reltuples, 0)::bigint AS est FROM pg_class WHERE oid = 'km.claims'::regclass"
)


#: OI-437 — the class's STATED 300 ms hard stop, SPLIT between the exact census and the bounded
#: fallback. Measured on live `km` 2026-09-20 (509,735 claims / 259,659 advisory rows):
#:
#: * exact census — 107.6 ms warm, 37,204 buffers, parallel index-only scan of
#:   ``claims_advisory_reason_idx`` with 132,965 HEAP FETCHES (the visibility map is not clean,
#:   so "index-only" still touches the heap). Warm it fits; cold — 290 MB of reads — it does
#:   not, and that is the session-99 timeout;
#: * bounded read — 16.7 ms, 4,286 buffers, the same index stopped at 20,000 entries.
#:
#: ⚠ COLD CACHE IS NOT THE ONLY WAY TO CROSS THE SPLIT (review round 1, F6). Re-measured WARM
#: (all shared hits) while other lanes were loading the box, the SAME exact census took
#: **249.8 ms** and the projection scan **970.2 ms**, while the bounded reads stayed at 12.4 ms
#: and 41.9 ms. So during a drain — the state OI-437 was filed for — the BOUNDED line is the
#: EXPECTED reading on many of the 45-minute `km status` calls, and `km health`'s
#: advisory.rate_drift is expected to render UNKNOWN for those snapshots. That is the designed
#: behaviour, not a new degradation: before this change the same load rendered posture UNKNOWN
#: with no number at all.
#:
#: Their SUM is the stated timeout, so the fallback is paid for out of the same envelope and the
#: section budget (``SECTION_BUDGET_MS``) does not move. The standing rule holds: no budget was
#: raised to make a slow probe fit.
_ADVISORY_PRIMARY_MS = 200
_ADVISORY_BOUNDED_MS = 100

#: The cap on how many index entries the bounded read walks. It proves ONE thing — that at least
#: this many advisory claims exist — and the line says exactly that and no more.
_ADVISORY_BOUNDED_N = 20_000

#: ⚠ THIS STATEMENT DELIBERATELY DOES NOT READ ``advisory_reason`` (review round 1, F1).
#:
#: A ``LIMIT`` over ``claims_advisory_reason_idx`` with no ``ORDER BY`` returns the index's
#: ORDER-BIASED PREFIX — the lexically smallest reason arrays — not a sample. Measured on live
#: `km` (2026-09-20, during the round-1 review): the 20,000-row prefix holds the whole
#: ``reference_plane*`` family (5,109 rows, exact) plus 14,891 ``{single_sighting}``, while
#: ``{stratum_gate}`` (32,472 in the exact census) and ``{stratum_gate,single_sighting}``
#: (19,616) are ENTIRELY ABSENT. An earlier version of this probe grouped that prefix and
#: rendered it as a per-reason breakdown, from which a drain operator would read "no
#: stratum_gate reason" — the one reason that tracks gate-state changes during a drain. Every
#: figure in it was a true lower bound and the REASON SET was a lie of omission.
#:
#: So the bounded read counts and nothing else, and the line SAYS a breakdown is withheld. A
#: statement that never selects the column cannot grow one back by accident; pinned by
#: ``test_the_bounded_read_does_not_even_SELECT_the_reason_column``.
_ADVISORY_BOUNDED_SQL = text(
    "SELECT count(*) AS n FROM (SELECT 1 FROM km.claims WHERE advisory LIMIT :lim) s"
)


def _reduce_advisory_rows(rows: list[Any]) -> tuple[dict[str, int], dict[str, int]]:
    """OI-358's canonicalisation. EXACT PATH ONLY — the bounded read never reaches here (F1).

    Canonicalise each group's reason array by SORTING it, then merge: the stored order is
    `array_append` order (which stage stamped first), not a distinction. Without this, one
    degradation reads as two groups and the "+N more" tail counts permutations.

    The second return is the TRUE per-reason total, each reason counted wherever it appears —
    derived from the same rows (no second scan). The combination groups ALONE understate every
    reason, and that understated number is the one that walked into the E-final record
    (single_sighting 177,041 vs the true 224,976).
    """
    by_reason: dict[str, int] = {}
    per_reason: dict[str, int] = {}
    for r in rows:
        reasons = sorted(r["reason"] or [])
        key = ",".join(reasons) or "(none)"
        by_reason[key] = by_reason.get(key, 0) + int(r["n"])
        # `set(...)`: a per-reason total is a count of CLAIMS. No writer can append a reason
        # twice (every one guards with `NOT (x = ANY(advisory_reason))`), but deriving the
        # property from the data rather than from that invariant costs nothing.
        for reason in set(reasons):
            per_reason[reason] = per_reason.get(reason, 0) + int(r["n"])
    by_reason = dict(sorted(by_reason.items(), key=lambda kv: -kv[1]))
    per_reason = dict(sorted(per_reason.items(), key=lambda kv: -kv[1]))
    return by_reason, per_reason


def _advisory_bounded(conn: Any) -> tuple[str, str, dict[str, Any]]:
    """The OI-437 degrade: a NAMED LOWER BOUND, never an UNKNOWN — and nothing more than a bound.

    ⚠ NO PER-REASON BREAKDOWN, BY DESIGN (review round 1, F1). See ``_ADVISORY_BOUNDED_SQL``:
    the bounded read is an index-order PREFIX, so any breakdown of it names the reasons that
    sort first and silently omits the rest. The line says the breakdown is withheld and why,
    because a reader who sees no breakdown asks; a reader who sees a biased one does not.

    ⚠ THE PAYLOAD ALSO OMITS ``advisory`` AND ``total_estimate``. `km health`'s
    ``advisory.rate_drift`` (``km.health.checks.pipeline.check_advisory_drift``) divides the
    first (less ``single_sighting.alone`` since OI-117 (b), R-117-2) by the second and diffs
    that share against the previous snapshot's carried figure.
    Arithmetic on the measured keys, with both advisory figures named because they differ: the
    planner's 259,659 of 509,735 claims is a share of 0.5094, the exact census taken the same
    day (260,476) is 0.5110, and a bounded 20,000 is 0.0392 — so writing the bound into that key
    renders a share COLLAPSE of **about 47 pp** (47.0 planner / 47.2 census) as measured drift:
    a fabricated FAIL manufactured by the fix. The denominator is itself ``pg_class.reltuples``,
    which is why the figure is stated as "about". With the keys absent the check renders
    UNKNOWN, which is the true state of that measurement.
    """
    primary_ms = effective_timeout_ms(_ADVISORY_PRIMARY_MS)
    with _statement_timeout(conn, _ADVISORY_BOUNDED_MS):
        seen = int(conn.execute(_ADVISORY_BOUNDED_SQL, {"lim": _ADVISORY_BOUNDED_N}).scalar() or 0)
    value: dict[str, Any] = {
        "bounded": True,
        "bound_n": _ADVISORY_BOUNDED_N,
        "advisory_lower_bound": seen,
        "probe_timeout_ms": primary_ms,
    }
    detail = (
        f"≥{_fmt(seen)} advisory claims — BOUNDED read, capped at {_fmt(_ADVISORY_BOUNDED_N)} "
        f"index rows (the exact census was cancelled at {primary_ms} ms; OI-437); "
        "no reason breakdown — a bounded read of this index is an order-biased PREFIX, not a "
        "sample, so a reason absent from it may still exist"
    )
    return WARN, detail, value


def advisory_claims(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """The advisory-claim census — the single biggest unread degradation in the system.

    Index-backed by ``claims_advisory_reason_idx`` (migration 0026). WITHOUT that index this is
    a full seq scan of a wide table on every ``km status`` and must not be registered.

    ⚠ INDEX-BACKED IS NOT THE SAME AS CHEAP (OI-437). The index-only scan still walks 259,659
    entries and takes 132,965 heap fetches on live `km`: 107.6 ms warm, and more than the
    300 ms hard stop cold. So the exact read gets 200 ms and, if it is cancelled, a bounded
    read of 20,000 index rows renders a NAMED LOWER BOUND in the remaining 100 ms. The line
    always says WHICH of the two it is.
    """
    # OI-721: the exact read's split is the STATUS 200 ms, or the snapshot envelope when
    # `km health` runs the section (`effective_timeout_ms`) — that is what lets the exact census
    # (and so advisory.rate_drift, OI-727) answer on a store past the status budget.
    primary_ms = effective_timeout_ms(_ADVISORY_PRIMARY_MS)
    try:
        with _statement_timeout(conn, primary_ms):
            rows = list(conn.execute(_ADVISORY_CENSUS_SQL).mappings())
            est = int(conn.execute(_CLAIMS_ESTIMATE_SQL).scalar() or 0)
    except Exception as exc:  # noqa: BLE001 — re-raised unless it is a cancel
        if not is_statement_timeout(exc):
            raise
        logger.warning("advisory census cancelled at %d ms — bounded read (OI-437)", primary_ms)
        return _advisory_bounded(conn)
    by_reason, ranked = _reduce_advisory_rows(rows)
    advisory = sum(by_reason.values())
    # OI-117 half (ii), owner ruling 25: `single_sighting` is an IDENTITY-BUCKET effect, not an
    # extraction trust signal. It is reported BESIDE the fail-safe list with the ruled label —
    # never inside it, and its singleton-only group never leads the line. ADDITIVE payload key:
    # `by_reason` / `by_single_reason` keep their arithmetic (a persisted snapshot renders the
    # count of the code that wrote it — alias, never rename).
    ss = SINGLE_SIGHTING_REASON
    # OI-487 owner ruling R-109-37 (B): the single_sighting tag renders while [claims].sighting_key is NOT
    # "semantic" — read once per census from the RAW toml, exactly as resolve reads it.
    suspect = single_sighting_suspect()
    single = {
        "n": ranked.get(ss, 0),
        "alone": by_reason.get(ss, 0),
        "label": SINGLE_SIGHTING_LABEL,
    }
    value = {
        "advisory": advisory,
        "total_estimate": est,
        "by_reason": by_reason,
        "by_single_reason": ranked,
        "single_sighting": single,
        # OI-487 / R-108-5: which rendered reasons carry the "suspect — under OI-487" tag. A
        # TOP-LEVEL additive key — never inside ``single_sighting``, whose dict is pinned by
        # exact equality and rides the persisted snapshot.
        # R-109-37: empty once the semantic key governs (the tag retires with the key's flip).
        "oi487_suspect": [ss] if (single["n"] and suspect) else [],
    }
    if not advisory:
        return OK, "0 advisory claims", value
    # The LEAD groups claims by their FAIL-SAFE reasons: `single_sighting` is struck from each
    # group key and the groups re-merged, so a {single_sighting, stratum_gate} claim leads as the
    # stratum_gate degradation it is, and a singleton-only claim (no fail-safe reason) leaves the
    # lead for the labelled clause below.
    lead: dict[str, int] = {}
    for key, n in by_reason.items():
        fs_key = ",".join(r for r in key.split(",") if r != ss)
        if fs_key:
            lead[fs_key] = lead.get(fs_key, 0) + n
    top = sorted(lead.items(), key=lambda kv: -kv[1])[:2]
    shown = ", ".join(f"{k} {_fmt(v)}" for k, v in top) or "(no fail-safe group)"
    more = len(lead) - len(top)
    pct = f" (≈{advisory * 100.0 / est:.1f}%)" if est else ""
    detail = f"{_fmt(advisory)} / ~{_fmt(est)}{pct} — {shown}"
    if more > 0:
        detail += f", +{more} more"
    if ranked:
        fail_safe = {k: v for k, v in ranked.items() if k != ss}
        detail += "; by reason: " + (
            ", ".join(f"{k} {_fmt(v)}" for k, v in fail_safe.items()) or "(no fail-safe reason)"
        )
    if single["n"]:
        detail += "; " + single_sighting_clause(single["n"], single["alone"], suspect=suspect)
    return WARN, detail, value


def single_sighting_suspect(toml: dict | None = None) -> bool:
    """OI-487 owner ruling R-109-37 (B): True while the single_sighting demotions are still computed by the
    exact-wording key — i.e. while ``[claims].sighting_key`` is NOT ``"semantic"``.

    Read from the RAW toml (``load_config().toml``, KM_TOML-aware), exactly as resolve reads the lever
    (``km.claims.resighting``); never the km.config overlay. The Wave 9 opening act flips the key AFTER the reset
    and BEFORE the re-ingest, so the tag retires exactly when the store becomes semantic-keyed; the key cannot flip
    early — resolve and ``km worker --stage resolve`` REFUSE "semantic" while the matcher's band is unpinned.
    Fail-SAFE: an unreadable config keeps the tag (a label that over-warns never hides a suspect demotion).
    """
    from km.claims.resighting import SIGHTING_KEY_DEFAULT, SIGHTING_KEY_KEY

    if toml is None:
        try:
            from km.common.config import load_config

            toml = load_config().toml
        except Exception:  # noqa: BLE001 — fail-safe: keep the tag
            logger.warning("single_sighting_suspect: config unreadable — keeping the OI-487 tag")
            return True
    node = toml.get("claims") if isinstance(toml, dict) else None
    val = (node if isinstance(node, dict) else {}).get(SIGHTING_KEY_KEY, SIGHTING_KEY_DEFAULT)
    return val != "semantic"


def single_sighting_clause(n: int, alone: int, *, suspect: bool | None = None) -> str:
    """The one rendering of `single_sighting` a status or health line carries (OI-117).

    ``n`` = claims carrying the reason at all; ``alone`` = claims advisory by it and by nothing
    else. Rendered on ``km status``'s advisory line; ``km health`` carries the same line through
    its wrapped ``claims.advisory`` check (see :func:`clip_detail`), so the two cannot drift.

    OI-487 / owner ruling R-108-5: the vote key behind this reason compares LLM wording, so the
    clause carries the "suspect — under OI-487" tag between its counts and the ruling-25 label
    (the label, its constant and its evalx re-export are untouched). Owner ruling R-109-37 (B): the tag
    renders while ``[claims].sighting_key`` is not ``"semantic"`` (:func:`single_sighting_suspect`; ``suspect``
    overrides the config read for callers that already decided it).
    """
    if suspect is None:
        suspect = single_sighting_suspect()
    tag = OI487_SUSPECT_TAG if suspect else ""
    return (
        f"{SINGLE_SIGHTING_REASON} {_fmt(n)} ({_fmt(alone)} alone){tag} — {SINGLE_SIGHTING_LABEL}"
    )


def clip_detail(detail: str, cap: int = 200) -> str:
    """Clip a probe detail to ``cap`` characters WITHOUT cutting the OI-117 label, and with the
    fail-safe ``by reason:`` totals kept BESIDE it (ruling 25: "reported beside the stratum
    verdicts").

    ``km health`` wraps each degradation class's probe detail into its check, capped at 200
    characters; ``km status`` renders the full line and is not touched by this function. For
    the advisory line (the only detail carrying the label), in order, stopping at the first
    that fits:

    1. the line as is;
    2. the clause's label shortened to :data:`SINGLE_SIGHTING_LABEL_SHORT` (the provenance
       parenthetical dropped — the only words removed);
    3. additionally the LEAD groups replaced by "…" — the counts, the ``by reason:`` totals and
       the clause stay whole;
    4. the head clipped before the clause (the last resort, as before).

    Any other detail is clipped exactly as ``[:cap]`` always did (byte-identical).

    OI-487 (R-108-5): a line whose clause carries the suspect tag takes :func:`_clip_tagged`
    instead — the tag makes the line longer, and the order above would then cut the fail-safe
    ``by reason:`` totals (measured: eval/reports/session-108/lanes/s/probes/p08, arm B). An
    UNTAGGED line never reaches it, so every pre-OI-487 clip is byte-identical.
    """
    if len(detail) <= cap or SINGLE_SIGHTING_LABEL not in detail:
        return detail[:cap]
    if (SINGLE_SIGHTING_REASON + " ") in detail and OI487_SUSPECT_TAG in detail:
        tagged = _clip_tagged(detail, cap)
        if tagged is not None:
            return tagged
    at = detail.rfind("; " + SINGLE_SIGHTING_REASON + " ")
    if at < 0:
        return detail[:cap]
    short = detail.replace(SINGLE_SIGHTING_LABEL, SINGLE_SIGHTING_LABEL_SHORT)
    if len(short) <= cap:
        return short
    head_end = short.find(" — ")
    by = short.find("; by reason: ")
    if 0 <= head_end < by:
        dropped = short[: head_end + 3] + "…" + short[by:]
        if len(dropped) <= cap:
            return dropped
    clause = short[short.rfind("; " + SINGLE_SIGHTING_REASON + " ") :]
    room = cap - len(clause) - 1
    if room <= 0:
        return clause[2:][:cap]
    return short[:room] + "…" + clause


def _clip_tagged(detail: str, cap: int) -> str | None:
    """The OI-487 clip order for an advisory line whose single_sighting clause carries the tag.

    Stopping at the first that fits: (1) as is; (2) the ruling-25 label shortened; (3) the LEAD
    groups replaced by "…"; (4) the head totals dropped — "by reason: …" and the clause kept whole
    (the payload keeps the totals); (5) last resort: the clause (tag + short label) whole and the
    by-reason list clipped before it, the cut named by "…". Returns None when the line is not
    in the expected shape, so the caller falls back to the ruling-25 order.
    """
    if len(detail) <= cap:
        return detail
    short = detail.replace(SINGLE_SIGHTING_LABEL, SINGLE_SIGHTING_LABEL_SHORT)
    if len(short) <= cap:
        return short
    at = short.rfind("; " + SINGLE_SIGHTING_REASON + " ")
    by = short.find("; by reason: ")
    if at < 0 or by < 0 or by > at:
        return None
    head_end = short.find(" — ")
    if 0 <= head_end < by:
        dropped = short[: head_end + 3] + "…" + short[by:]
        if len(dropped) <= cap:
            return dropped
    body = short[by + 2 :]  # "by reason: …; single_sighting …"
    if len(body) <= cap:
        return body
    clause = short[at:]
    room = cap - len(clause) - 1
    if room <= 0:
        return clause[2:][:cap]
    return body[:room] + "…" + clause


#: One scan of a ~30-row table, unchanged in cost by the OI-182/OI-192 additions (budget_ms 50).
#: `marginal` and `trust` are stored columns of the same rows.
#:
#: `passing` deliberately keeps counting the rows that PASSED — the honest statement of the
#: measurement — while `lit` counts the rows the claim plane actually treats as evidence
#: (`passing AND NOT marginal`). Rendering only one of the two would hide exactly the
#: green-here/degraded-there split OI-29 exists to prevent.
#: ⚠ OI-374 (session 92, W8-3 lane S). `cells` is a ROW tally and always was — 48 rows over 18
#: `(source_type, language)` cells today — so "N/M cells passing" was a row count wearing the
#: word "cell", on a line whose other half (the OI-339 retire census) is a genuine per-CELL
#: number. Two ADDITIVE fields fix the reading without moving the persisted key:
#:
#: * ``distinct_cells`` — the true cell count, rendered beside the row tally. The payload keeps
#:   ``cells`` with its ORIGINAL arithmetic on purpose: it rides into the persisted
#:   ``health.snapshot`` through the ``claims.stratum_gate`` wrap, and a persisted snapshot
#:   renders the count of the code that wrote it (CLAUDE.md), so renaming the key would make
#:   every historical row silently re-read. Alias, never rename.
#: * ``stale`` — rows of the two VERSIONED instruments (`silver_%`, `spot_check%`) whose
#:   ``eval_run_id`` does not carry the live ``EXTRACTOR_VERSION``. Without it this line keeps
#:   counting retired rows as passing/lit after a prompt flip while the claim plane ignores
#:   them (`km.claims.strata._STRATUM_STATE_SQL`, OI-375) — the green-here/degraded-there split
#:   OI-29 exists to prevent. Same single scan, one more FILTER, one bind.
#: OI-487 / R-108-5 — the SQL twin of :func:`km.common.degradations.labels.is_t1_suspect` (pinned
#: to agree row by row on the real table): an extraction-stage ``T1-transferred`` row whose
#: ``evidence`` lacks the rebuilt instrument's scorer key. ``evidence`` is NOT NULL DEFAULT '{}'.
#: The key is a code constant (no user input), so the f-string carries no injection surface.
T1_SUSPECT_SQL_PREDICATE = (
    "stage = 'extraction' AND trust = 'T1-transferred'"
    f" AND NOT (evidence ? '{T1_SUSPECT_EVIDENCE_KEY}')"
)

#: The explanation that ENDS the strata-gates line when suspect rows exist. It goes at the end,
#: not beside the short tag, so km health's plain [:200] clip keeps the degrading count
#: (criterion C-S1.3; the r0 long clause after the tally cut it — lane S p09 arm B).
T1_SUSPECT_TAIL = (
    f"; T1 rows {OI487_SUSPECT}: the extraction F1 scorer requires exact wording "
    "(still demoting, R-108-5)"
)

_STRATA_GATES_SQL = text(
    "SELECT count(*) AS cells,"
    "       count(*) FILTER (WHERE passing) AS passing,"
    "       count(*) FILTER (WHERE NOT passing) AS degrading,"
    "       count(*) FILTER (WHERE measured IS NULL) AS no_measurement,"
    "       count(*) FILTER (WHERE marginal) AS marginal,"
    "       count(*) FILTER (WHERE passing AND NOT marginal) AS lit,"
    "       count(DISTINCT (source_type, language)) AS distinct_cells,"
    # OI-342 (d): spot-check rows that PASSED while sitting UNDER their own threshold. R-2
    # writes ONE cell verdict to BOTH metric rows, so such a row is lit because the OTHER
    # metric held — not because this reading cleared its bar. Recorded rows carry
    # `evidence.conjunction_pass` (written since W8-3 lane S); older rows are covered by the
    # measured/threshold arm, so the count is right on both vintages.
    r"       count(*) FILTER (WHERE metric LIKE 'spot\_check%' AND passing"
    "                          AND (coalesce((evidence ->> 'conjunction_pass')::boolean,"
    "                                        measured < threshold))) AS lit_conjunction,"
    r"       count(*) FILTER (WHERE (metric LIKE 'silver\_%' OR metric LIKE 'spot\_check%')"
    "                          AND NOT (eval_run_id IS NOT NULL"
    "                                   AND eval_run_id LIKE '%:' || :extractor_version || ':%'))"
    "         AS stale,"
    "       count(DISTINCT (source_type, language))"
    "         FILTER (WHERE stage = 'extraction' AND marginal) AS marginal_cells,"
    # OI-487 / R-108-5: rows written by the exact-wording T1 extraction scorer — additive.
    f"       count(*) FILTER (WHERE {T1_SUSPECT_SQL_PREDICATE}) AS t1_suspect"
    "  FROM km.strata_gates"
)

#: The instrument census (OI-192 / D-IMPL-240 A4) — one grouped aggregate over the same ~30-row
#: table. Kept separate from the counts above only because it returns N rows; both together are
#: two ordered scans of a table two orders of magnitude smaller than any index it could use.
_STRATA_TRUST_SQL = text(
    "SELECT trust, count(*) AS n,"
    "       count(*) FILTER (WHERE passing AND NOT marginal) AS lit"
    "  FROM km.strata_gates GROUP BY trust ORDER BY trust"
)


#: What a language with no recorded row reads, in the operator's words (``km.claims.strata.default_decision``).
_NO_ROW_RULE = (
    "facts are confirmed in the languages trusted by ruling and in the supported ones, unconfirmed in the others "
    "and in text of no identified language, whatever the document type"
)


def _version_params() -> dict[str, Any]:
    """The LIVE extractor version (D-383: the unit-indexed mode's stamp when it is on), at call time. One dict for the
    probe and :func:`explain_specs`, so the cost gate can never fail on a missing bind."""
    from km.claims.prompt import live_extractor_version

    return {"extractor_version": live_extractor_version()}


def strata_gates(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """Invariant 5's posture in one line: the recorded gate rows and what an unrecorded language reads.

    ⚠ HONEST LIMIT, stated in the rendered line: the verdict is per LANGUAGE (R-147-198,
    ``km.claims.strata.stratum_decision``) while this table is keyed by type and language, and a
    language with NO ROW AT ALL reads its default, which no count of rows can show. The line
    reports what is measured and names the rule rather than implying the rows are the whole of it.

    ⚠ THIRD HONEST LIMIT (OI-192 trust column, D-IMPL-240 A4): the line names WHAT INSTRUMENT
    the rows came from, and says so explicitly when every lit row rests on transferred
    synthetic gold. That is the sentence CLAUDE.md invariant 5 has carried as prose since
    OI-182 was filed; ``by_trust`` is it as a number, and it rides into the persisted
    ``health.snapshot`` through the ``claims.stratum_gate`` wrap.

    ⚠ SECOND HONEST LIMIT (OI-182 margin guard, D-IMPL-240 A3): ``passing`` counts rows whose
    measurement cleared its bar; ``lit`` counts the rows the CLAIM PLANE treats as evidence
    (``passing AND NOT marginal``). A row inside the 0.01 margin is recorded, renders
    ``lit-marginal``, and its cell degrades. A cell with rows but no marginal ones is not
    thereby shown solid — 0.01 is a pre-registered convention, not a measured noise floor
    (:mod:`km.claims.strata_margin`).

    Posture is WARN, not FAIL, even with degrading cells. Design §5.2 rule 1 would argue FAIL,
    but the design's own rendered example (§6.1) shows this exact state as WARN and F-4 says
    ship every new class at WARN and promote only after a campaign of observed behaviour —
    otherwise ``km status`` is red for the whole of normal operation and stops meaning anything.
    A table whose rows ALL pass but where some are marginal is WARN too: OK there would be the
    surface rendering green a state the claim plane treats as degraded.
    """
    row = conn.execute(_STRATA_GATES_SQL, _version_params()).mappings().one()
    value: dict[str, Any] = {k: int(v) for k, v in row.items()}
    if not value["cells"]:
        ruling, ruling_note = _read_ruling(conn, value)
        value["by_trust"] = {}
        return (
            WARN,
            "no gate rows — " + _NO_ROW_RULE + ruling_note,
            value,
        )

    trust_rows = list(conn.execute(_STRATA_TRUST_SQL).mappings())
    by_trust = {str(t["trust"]): int(t["n"]) for t in trust_rows}
    value["by_trust"] = by_trust
    lit_by_trust = {str(t["trust"]): int(t["lit"]) for t in trust_rows}

    marginal = value["marginal"]
    guard = (
        f", {marginal} lit-marginal in {value['marginal_cells']} cell(s) "
        f"(<{strata_margin.MARGIN:g} from bar → advisory, {strata_margin.MARGIN_OI})"
        if marginal
        else ""
    )
    trust_note = (
        f" (trust: {', '.join(f'{n} {t}' for t, n in sorted(by_trust.items()))})"
        if by_trust
        else ""
    )
    # The honesty sentence the ruling asked for (OI-192): when EVERY lit row rests on
    # transferred synthetic gold, the line says so instead of leaving "N cells passing" to be
    # read as evidence. `T1-transferred` is the pre-A4 state of the whole table.
    only_t1 = sum(lit_by_trust.values()) > 0 and all(
        lit == 0 for trust, lit in lit_by_trust.items() if trust != Trust.T1.value
    )
    if only_t1:
        trust_note += " — every lit cell is synthetic-transfer evidence"
    # The PARITY sentence (D-IMPL-273 / §5(d) 3). Without it this readout gets QUIETER at the
    # moment a new instrument starts lighting cells: the first `fable-silver-real` lit row makes
    # `only_t1` False, which silently removes the honesty sentence above and adds nothing in its
    # place. The two sentences are independent and both render when both apply.
    if lit_by_trust.get(Trust.SILVER_REAL.value):
        trust_note += (
            " — a fable-silver-real lit cell asserts PARITY with a first-class cell of the "
            "same pack, not extraction quality"
        )

    # OI-339's CARRIER (session 81, review MINOR 2). `[strata].t1_retire_on_silver` decides which
    # recorded rows govern a cell's verdict, so it moves which claims are CANONICAL — a lever like
    # that with nothing on `km status` is a silent degradation by the owner's own rule. The census
    # is reduced by the SAME `governing_rows` the predicate uses (one extra scan of the same
    # 44-row table), so this number cannot drift from the behaviour it describes. It renders in
    # BOTH lever states: "OFF" is the fact worth carrying when the posture looks unexpectedly red.
    #
    # ⚠ OWNER RULING RD (session 81, review F1). The rule reads BOTH of a cell's control pools —
    # matched >= 2 OR median >= 3 — so the sentence may NOT say "the row's branch": on the live
    # table `paper/en` carries pool 1 on the MATCHED branch and is superseded by its cell's MEDIAN
    # pool of 5, and a line stating the superseded own-branch rule would name a rule that does not
    # produce the numbers printed beside it. Each moved cell therefore renders the pool that
    # CLEARED (`by_cell_pools`), which is the OI-352 lesson one level up: a bare pool number whose
    # population is unnamed is not readable.
    retire = strata_mod.superseded_census(conn)
    value["t1_retire"] = retire
    pools = retire.get("by_cell_pools", {})
    _ruling, ruling_note = _read_ruling(conn, value)  # the LAST read of this probe, on every path

    def _via(cell: str) -> str:
        entry = pools.get(cell) or {}
        sizes = entry.get("pools") or {}
        via = ", ".join(f"{kind} {sizes.get(kind)}" for kind in entry.get("cleared") or [])
        return f"{cell} ({via})" if via else cell

    moved = ", ".join(_via(cell) for cell in sorted(retire["by_cell"]))
    retire_note = (
        f"; T1 retire-on-silver {'ON' if retire['enabled'] else 'OFF'}"
        " (the CELL has a pool >= the instrument's own FAIL floor on EITHER branch:"
        " matched >= 2 OR median >= 3): "
        + (
            f"{retire['rows']} row(s) superseded in {retire['cells']} cell(s) — {moved}"
            if retire["by_cell"]
            else "no row superseded"
        )
    )

    # OI-374: the honest words. `passing`/`cells` are ROW tallies; `distinct_cells` is the cell
    # count. `stale_note` is OI-375's carrier (see `_STRATA_GATES_SQL`) and renders only when a
    # retired-extractor row is present, so a clean table gains no noise.
    rows_line = (
        f"{value['passing']}/{value['cells']} gate rows passing over "
        f"{value['distinct_cells']} cell(s)"
    )
    # OI-487 / R-108-5: SHORT tag right after the tally, explanation at the END of the line.
    # `.get(…, 0)`: a counts row from a caller that predates the key renders as before.
    t1_suspect = int(value.get("t1_suspect", 0) or 0)
    suspect_tail = ""
    if t1_suspect:
        rows_line += t1_suspect_tag(t1_suspect)
        suspect_tail = T1_SUSPECT_TAIL
    stale_note = (
        f"; {value['stale']} stale (retired extractor — the row no longer governs its cell, "
        "ruling R-3/OI-375)"
        if value.get("stale")
        else ""
    )
    conjunction_note = (
        f"; {value['lit_conjunction']} lit-conjunction (spot-check row(s) passing while UNDER "
        "their own bar — R-2's one-verdict-per-cell rule, OI-342)"
        if value.get("lit_conjunction")
        else ""
    )

    if not value["degrading"] and not marginal and not value.get("stale"):
        return (
            OK,
            f"{rows_line}{trust_note}{conjunction_note}{retire_note}{ruling_note}{suspect_tail}",
            value,
        )
    # ⚠ FOURTH HONEST LIMIT (OI-339 re-review, MINOR 2). `degrading` is a trust-blind ROW tally
    # (`count(*) FILTER (WHERE NOT passing)`), while `retire_note` counts rows that no longer
    # GOVERN. Without this clause the same line says "19 degrading" and "4 superseded" and an
    # operator adds them up, or reads the first as the claim plane's verdict. It is not: the
    # verdict is per CELL and is `km.claims.strata.cell_degrading`'s.
    #
    # ⚠ The number here is `degrading_rows`, NOT `rows` (re-review fix round 2, NEW-1). Retiring
    # is per INSTRUMENT: `governing_rows` retires a superseded cell's T1 rows whether they pass or
    # fail, so `rows` (4 live) counts one PASSING row that was never in the `degrading` tally to
    # begin with. Subtracting it would understate the governing-degrading count by one. A clause
    # written to stop a mis-addition must not itself be arithmetically wrong.
    superseded_note = (
        f" (row-level and rule-blind; {retire['degrading_rows']} of them no longer govern — "
        "see the retire note at the end of this line)"
        if retire["degrading_rows"]
        else ""
    )
    detail = (
        f"{rows_line}{guard}"
        f", {value['degrading']} degrading{superseded_note}{trust_note}"
        f"{stale_note}{conjunction_note}"
        f"; the verdict is per language, and with no row: {_NO_ROW_RULE}"
        f"{retire_note}{ruling_note}{suspect_tail}"
    )
    return WARN, detail, value


def _read_ruling(conn: Any, value: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """The strata line's read of the two ruling levers and the contradiction hold (R-143-76 / R-143-77 / R-143-81;
    lane s143-trustrule). A no-row default has no row to look at, so THIS line is where it is read (INV.05); it
    renders in every state of the table, the empty one included. Always the probe's LAST read."""
    ruling = strata_mod.ruling_census(conn)
    value["ruling"] = ruling
    return ruling, _ruling_note(ruling)


def _ruling_note(census: dict[str, Any]) -> str:
    """The strata line's sentences for trust by owner ruling and the contradiction hold
    (:func:`km.claims.strata.ruling_census`). Rendered in BOTH lever states: "none" is the fact worth carrying."""
    trusted = census["trusted"]
    note = (
        f"; trusted by owner ruling: {', '.join(trusted)}"
        + (" and the mixed rollup (R-147-198)" if census.get("mixed_by_ruling") else "")
        + " (canonical with no gate row; km.toml [strata].trusted_by_ruling; figures report-only)"
        if trusted
        else "; trusted by owner ruling: none"
    )
    held: list[str] = []
    if census["held_languages"]:
        held.append(
            f"{', '.join(census['held_languages'])} in the {len(census['kinds'])} claim-eligible kinds "
            "(until the owner releases the language, [strata].contradiction_release_by_ruling)"
        )
    if census["held_cells"]:
        held.append(
            f"{len(census['held_cells'])} T1-governed cell(s) with no modality bar "
            f"({', '.join(census['held_cells'])})"
        )
    if held:
        note += "; held out of contradiction detection: " + " + ".join(held)
    if census["released"]:
        note += (
            f"; released into contradiction detection by ruling: {', '.join(census['released'])}"
        )
    if census["live_rows"]:
        cells = ", ".join(census["live_rows_by_cell"])
        note += (
            f"; live extraction rows for a ruling-trusted language: {census['live_rows']} ({cells})"
            + (
                f" — ⚠ {census['live_rows_below_gold']} below human-gold are not read (written before "
                "the language joined the list)"
                if census["live_rows_below_gold"]
                else ""
            )
        )
    return note


_EXTRACTION_SQL = text(
    "SELECT count(*) AS passes,"
    "       COALESCE(SUM(budget_overflow), 0) AS budget_overflow,"
    "       COALESCE(AVG(citation_fail_rate), 0) AS citation_fail_rate,"
    "       count(*) FILTER (WHERE json_validity IS NOT NULL AND json_validity < 1) AS repaired"
    "  FROM km.extraction_passes"
    " WHERE created_at > now() - make_interval(hours => :h)"
)


def extraction_degrades(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """Grounding failures, JSON repair and budget overflow — one line, three classes.

    ⚠ DESIGN CORRECTION. The design names ``extraction_passes.grounding_failures`` /
    ``.overlap_dropped`` / ``.repair_retries`` columns. Those columns DO NOT EXIST: the
    per-chunk counters live in ``chunk_extractions.group_meta`` jsonb, and what
    ``extraction_passes`` persists is their pooled ratio, ``citation_fail_rate`` (literally
    ``grounding_failures / raw_claims``). Probing the ratio is both correct and cheap; probing
    the jsonb would be a scan of the largest table in the schema. The class identity —
    invariant 1's provenance guard dropping ungrounded claims — is unchanged.
    """
    row = conn.execute(_EXTRACTION_SQL, {"h": int(hours)}).mappings().one()
    value = {
        "passes": int(row["passes"]),
        "budget_overflow": int(row["budget_overflow"]),
        "citation_fail_rate": float(row["citation_fail_rate"]),
        "repaired_passes": int(row["repaired"]),
    }
    if not value["passes"]:
        return OK, f"— (no extraction passes in {hours} h)", value
    cfr = value["citation_fail_rate"]
    bits = [f"citation_fail_rate {cfr:.3f} over {_fmt(value['passes'])} passes"]
    if value["repaired_passes"]:
        bits.append(f"json repair {value['repaired_passes']}")
    if value["budget_overflow"]:
        bits.append(f"budget overflow {value['budget_overflow']}")
    # S119 ALERTS P2 (OI-576, W9-G C13): the citation_fail_rate is a per-claim drop BY DESIGN
    # (R-122-13 / R-122-25 — no document is quarantined for it), so a non-zero rate on its own
    # is REPORT-ONLY here; the per-stratum flag on the saturation store line is where a
    # stratum-level grounding problem turns amber. JSON repair and budget overflow still warn.
    if cfr and not value["repaired_passes"] and not value["budget_overflow"]:
        bits.append("report-only (per-stratum flag: the saturation store line)")
    posture = OK if (not value["repaired_passes"] and not value["budget_overflow"]) else WARN
    return posture, ", ".join(bits), value


#: Session 143 lane s143-failmark (D-584): the live documents carrying the terminal-failure mark the orchestrator
#: writes (km.orchestrator.core._MARK_CLAIM_STAGE_FAILED_SQL), grouped by stage and reason code. ⚠ The key literal
#: is core.CLAIM_STAGE_FAILED_KEY's; the status list is the one the writer guards on. A seq scan of km.documents
#: (not a hot table; the `meta ?` test detoasts each live row's meta — measured in the lane's probes/ record).
_CLAIM_STAGE_FAILED_SQL = text(
    "SELECT meta -> 'claim_stage_failed' ->> 'stage' AS stage,"
    "       meta -> 'claim_stage_failed' ->> 'reason_code' AS reason_code, count(*) AS n"
    "  FROM km.documents"
    " WHERE status IN ('active', 'degraded') AND meta ? 'claim_stage_failed'"
    " GROUP BY 1, 2 ORDER BY 1, 2"
)


def claim_stage_failed(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """Live documents whose claim stage failed terminally (D-584).

    The claim stages are km.orchestrator.stages.CLAIM_STAGES: extract, resolve, relate, contradict, cluster,
    advisory_sweep and regen_pages; only the first four carry a doc_id today, so only they can mark a document.

    STATE, not a window: the mark stays until that stage is DONE for the document, so ``hours`` is unused. WARN at
    one marked document: such a document is retrievable by chunk while its claim layer is missing or incomplete,
    which nothing else names per document (``jobs.failed`` counts jobs). It notifies only; nothing is stopped or
    re-run by it. The remedy is the owner's ``km jobs requeue`` of the failed job; a done re-run clears the mark.
    """
    del hours
    rows = conn.execute(_CLAIM_STAGE_FAILED_SQL).mappings().all()
    by_stage_reason = {f"{r['stage']}:{r['reason_code']}": int(r["n"]) for r in rows}
    total = sum(by_stage_reason.values())
    value: dict[str, Any] = {"documents": total, "by_stage_reason": by_stage_reason}
    if not total:
        return OK, "none (no live document carries a failed claim stage)", value
    parts = ", ".join(f"{k} {_fmt(n)}" for k, n in sorted(by_stage_reason.items()))
    return (
        WARN,
        f"{_fmt(total)} live document(s) retrievable with a failed claim stage — {parts}"
        " (claim layer incomplete; `km jobs requeue` the failed job, a done re-run clears the mark)",
        value,
    )


#: W1-7 / OI-1132 (session 147 lane s147-w17, owner R-147-149; DESIGN-W17-SAFE-r1 2.6, m12): the Farsi glued-number
#: SAFE FORM's line and its HARD CONTRACT. The literals are the writers' (km.claims.support.BOUNDARY_DEGRADATION_CLASS,
#: BOUNDARY_RULE, ADVISORY_REASON, BOUNDARY_ADVISORY_REASON), pinned equal by tests/unit/claims/test_support_fa_script_boundary.py
#: (importing km.claims here would pull the validator into every km status process).
FA_SCRIPT_BOUNDARY_CLASS = "claims.fa_script_boundary"
#: The safe form's own records: a denial with no word like "not" (support-v2.15) carries the same key and another rule.
FA_SCRIPT_BOUNDARY_RULE = "fa-script-boundary-safe-1"
FA_SCRIPT_BOUNDARY_REASONS = ("support_partial", "fa_script_boundary")
#: How many recovering documents (newest ledger row first) the contract reads. Bounded so the status section keeps its
#: budget whatever the store's size; at the cap ``documents_read`` < ``documents`` and ``documents_truncated`` is true.
#: 15, not 50 (REVIEW-W17-code m-4): the contract reads EVERY fact of the documents it reads (the key is filtered after
#: the join), so its time grows with their facts: ~23 ms at 50,000 facts, ~62 ms (past the 60 ms hard stop: a false WARN)
#: at 150,000 = 50 documents of the largest Farsi PDF's size (rev/out/PROBE-BUDGET-SCALE.out of the review).
FA_SCRIPT_BOUNDARY_DOC_CAP = 15
#: The window's runs and their counts (the writer's detail: recovered / overlap_dropped / judge_no), on
#: degradations_class_ts_idx.
_FA_SB_EVENTS_SQL = text(
    "SELECT count(*) AS runs, count(DISTINCT subject_id) AS documents,"
    "       COALESCE(SUM((detail ->> 'recovered')::bigint), 0) AS recovered,"
    "       COALESCE(SUM((detail ->> 'judge_no')::bigint), 0) AS judge_no"
    "  FROM km.degradations"
    " WHERE class = :cls AND ts > now() - make_interval(hours => :h)"
)
#: THE CONTRACT (all time, the newest :cap recovering documents): a fact whose support record carries the ``boundary``
#: key of the safe form's rule is advisory, carries both reasons, is PARTIAL and has no judge act; any other row is a DEFECT (a writer broke the
#: safe form: a recovered fact could then count as confirmed). The documents come from the class's ledger rows
#: (degradations_class_ts_idx), their facts through claims_doc_idx. Never ``support ? 'boundary'`` under NOT (m12:
#: NULL for a row with no support record).
_FA_SB_CONTRACT_SQL = text(
    "WITH all_d AS (SELECT subject_id, max(ts) AS last_ts FROM km.degradations"
    "               WHERE class = :cls AND subject_type = 'document' AND subject_id IS NOT NULL"
    "               GROUP BY subject_id),"
    "     d AS (SELECT subject_id FROM all_d ORDER BY last_ts DESC LIMIT :cap)"
    " SELECT (SELECT count(*) FROM all_d) AS documents, (SELECT count(*) FROM d) AS documents_read,"
    "        count(c.claim_id) AS recovered,"
    "        count(c.claim_id) FILTER (WHERE NOT c.advisory"
    "            OR NOT (COALESCE(c.advisory_reason, '{}') @> CAST(:reasons AS text[]))"
    "            OR c.support ->> 'verdict' IS DISTINCT FROM 'PARTIAL'"
    "            OR COALESCE(c.support #>> '{judge,acted}', 'false') = 'true') AS defects"
    "   FROM d LEFT JOIN km.claims c"
    "     ON c.doc_id = CAST(d.subject_id AS uuid) AND c.support #>> '{boundary,rule}' = :rule"
)


def fa_script_boundary(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """W1-7 / OI-1132: the Farsi safe form's line (the window's recovering runs and recovered facts) and its HARD
    CONTRACT on the store (DESIGN-W17-SAFE-r1 2.6): every fact it recovered is stored advisory with
    ``support_partial`` + ``fa_script_boundary``, PARTIAL, and with no judge act. Expected reading: zero defects.

    WARN at ONE defect (the class tier; ``km health`` raises the class's own alert,
    ``degradations.catalog:claims.fa_script_boundary``): it notifies only, nothing is stopped or undone by it. OK
    otherwise, with the counts (zero while ``[extraction].fa_script_boundary`` is off: no writer runs)."""
    ev = (
        conn.execute(_FA_SB_EVENTS_SQL, {"cls": FA_SCRIPT_BOUNDARY_CLASS, "h": int(hours)})
        .mappings()
        .one()
    )
    ct = (
        conn.execute(
            _FA_SB_CONTRACT_SQL,
            {
                "cls": FA_SCRIPT_BOUNDARY_CLASS,
                "cap": FA_SCRIPT_BOUNDARY_DOC_CAP,
                "rule": FA_SCRIPT_BOUNDARY_RULE,
                "reasons": list(FA_SCRIPT_BOUNDARY_REASONS),
            },
        )
        .mappings()
        .one()
    )
    value: dict[str, Any] = {
        "runs": int(ev["runs"]),
        "run_documents": int(ev["documents"]),
        "recovered_in_window": int(ev["recovered"]),
        "judge_no_in_window": int(ev["judge_no"]),
        "documents": int(ct["documents"]),
        "documents_read": int(ct["documents_read"]),
        "documents_truncated": int(ct["documents_read"]) < int(ct["documents"]),
        "recovered": int(ct["recovered"]),
        "defects": int(ct["defects"]),
    }
    window = (
        f"{_fmt(value['recovered_in_window'])} fact(s) recovered in {_fmt(value['runs'])} run(s) in {hours} h"
        + (
            f", {_fmt(value['judge_no_in_window'])} kept out by the judge's no"
            if value["judge_no_in_window"]
            else ""
        )
    )
    scope = (
        f"{_fmt(value['documents_read'])} of {_fmt(value['documents'])} recovering document(s) read"
    )
    if value["defects"]:
        return (
            WARN,
            f"⚠ {_fmt(value['defects'])} of {_fmt(value['recovered'])} recovered fact(s) BREAK the safe form (not"
            f" advisory, unmarked, not PARTIAL or a judge act; {scope}); {window}",
            value,
        )
    return (
        OK,
        f"{window}; contract holds: {_fmt(value['recovered'])} recovered fact(s) advisory PARTIAL ({scope})",
        value,
    )


#: OI-980 / owner R-145-35 (session 145, lane s145-oi980): the marked EXTRACTION-LOSS regions — km.doc_regions rows
#: (status 'degraded', code km.claims.extract.TRUNCATED_REGION_CODE) the extract commit writes for every paged chunk
#: that ended the claim passes with no converged payload. A FULL extract deletes and re-writes every row of the code
#: for the document; a partial or region-accept run deletes only the rows wholly inside the pages it fully covered. The
#: literals are pinned equal to the writer's constants by tests/integration/test_oi980_extract_loss_regions_db.py
#: (importing km.claims.extract here would pull the extractor into every km status process).
EXTRACT_LOSS_REGION_CODE = "EXTRACT_TRUNCATED"
EXTRACT_LOSS_LEDGER_CLASS = "claims.extract_chunk_lost"
#: How many live documents the probe's ``value`` lists by id (the counts are always exact). Bounded so one bad drain
#: cannot make every ``km status`` / ``km health`` call carry an unbounded payload; at the cap ``documents_listed``
#: is smaller than ``documents`` and ``documents_truncated`` is true.
EXTRACT_LOSS_DOC_CAP = 50
#: Counts per side (live / retired). km.doc_regions is small and not a hot table; the code filter keeps the join to
#: the regions of this one code (16 rows on 7 documents at authoring, eval/reports/session-145/lanes/s145-oi980/).
_EXTRACT_LOSS_COUNTS_SQL = text(
    "SELECT " + census_scope.excluded_doc_predicate("d") + " AS retired,"
    "       count(*) AS regions, count(DISTINCT r.doc_id) AS documents,"
    "       count(*) FILTER (WHERE r.page_start = 0 AND r.page_end = 0) AS unpaged"
    "  FROM km.doc_regions r JOIN km.documents d ON d.doc_id = r.doc_id"
    " WHERE r.status = 'degraded' AND r.quarantine_code = :code"
    " GROUP BY 1"
)
#: The ids of the LIVE documents carrying a region, bounded, each with its page ranges and the lost chunk seqs of its
#: LATEST claims.extract_chunk_lost ledger row (NULL when the document has none, e.g. a region written before that
#: class existed). The PAGE RANGES are authoritative; the seqs are a hint (review m1): after a partial run, an earlier
#: run's seqs on another standing region may be missing, and a seq a partial run recovered may still be listed. The
#: lateral read rides degradations_class_ts_idx (class, ts DESC); for a document with NO ledger row it walks every row
#: of the class (review n1): harmless at today's size, and past about 20,000 class rows it reads "probe TIMEOUT" at
#: warn, never ok — the remedy then is an index on km.degradations (class, subject_id) (a migration, not built here).
_EXTRACT_LOSS_DOCS_SQL = text(
    "SELECT x.doc_id::text AS doc_id, x.pages, l.seqs FROM ("
    "  SELECT r.doc_id, jsonb_agg(jsonb_build_array(r.page_start, r.page_end)"
    "                             ORDER BY r.page_start, r.page_end) AS pages"
    "    FROM km.doc_regions r JOIN km.documents d ON d.doc_id = r.doc_id"
    "   WHERE r.status = 'degraded' AND r.quarantine_code = :code"
    "     AND "
    + census_scope.live_doc_predicate("d")
    + "   GROUP BY r.doc_id ORDER BY r.doc_id LIMIT :lim"
    ") x LEFT JOIN LATERAL ("
    "  SELECT g.detail -> 'seqs' AS seqs FROM km.degradations g"
    "   WHERE g.class = :cls AND g.subject_id = x.doc_id::text ORDER BY g.ts DESC, g.id DESC LIMIT 1"
    ") l ON true ORDER BY x.doc_id"
)


def extract_loss_regions(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """OI-980 (owner R-145-35) — live documents carrying a marked extraction-loss region.

    STATE, not a window (``hours`` is unused): a region clears on a FULL extract of the document (``km reextract
    --doc``, or the next production extraction) or when the document is retired. A partial or single-chunk
    re-extract deletes only the rows lying wholly inside the pages its run fully covered, so a chunk it recovers on a
    shared page can leave its region standing (review M1; the writer is
    :func:`km.claims.extract._write_partial_truncated_regions`). WARN at ONE region on a live document; regions on
    rejected / superseded documents are named and never WARNed (OI-720). The rendered detail carries COUNTS ONLY;
    the document ids, their page ranges (authoritative) and the lost chunk seqs of each document's latest ledger row
    (a hint; a chunk is identified by its document id and seq) ride in ``value``, which ``km degradations --json``
    prints live and ``km health`` persists in the class's alert row as at the alert's opening (a standing key is
    never rewritten). It notifies only: nothing re-runs, hides or quarantines anything.
    """
    del hours
    counts = {
        bool(r["retired"]): r
        for r in conn.execute(_EXTRACT_LOSS_COUNTS_SQL, {"code": EXTRACT_LOSS_REGION_CODE})
        .mappings()
        .all()
    }
    live = counts.get(False)
    retired = counts.get(True)
    regions = int(live["regions"]) if live else 0
    documents = int(live["documents"]) if live else 0
    unpaged = int(live["unpaged"]) if live else 0
    retired_regions = int(retired["regions"]) if retired else 0
    excluded = census_scope.excluded_clause(retired_regions, "region(s)")
    value: dict[str, Any] = {
        "regions": regions,
        "documents": documents,
        "unpaged_regions": unpaged,
        census_scope.SCOPE_KEY: census_scope.SCOPE_LIVE,
        census_scope.EXCLUDED_KEY: {"regions": retired_regions},
        "docs": [],
        "documents_listed": 0,
        "documents_truncated": False,
        "lost_chunks_listed": 0,
    }
    if not regions:
        return OK, "none (no live document carries an extraction-loss region)" + excluded, value
    docs: list[dict[str, Any]] = []
    for r in conn.execute(
        _EXTRACT_LOSS_DOCS_SQL,
        {
            "code": EXTRACT_LOSS_REGION_CODE,
            "cls": EXTRACT_LOSS_LEDGER_CLASS,
            "lim": EXTRACT_LOSS_DOC_CAP,
        },
    ).mappings():
        seqs = r["seqs"]
        docs.append(
            {
                "doc_id": str(r["doc_id"]),
                "pages": [list(p) for p in (r["pages"] or [])],
                # None = no ledger row for this document (a region older than the class); never invented
                "lost_seqs": [int(s) for s in seqs] if isinstance(seqs, list) else None,
            }
        )
    value["docs"] = docs
    value["documents_listed"] = len(docs)
    value["documents_truncated"] = len(docs) < documents
    value["lost_chunks_listed"] = sum(len(d["lost_seqs"] or []) for d in docs)
    unpaged_note = (
        f", {_fmt(unpaged)} whole-document (page 0-0, an unpaged format)" if unpaged else ""
    )
    return (
        WARN,
        f"{_fmt(regions)} region(s) on {_fmt(documents)} live document(s){unpaged_note}: claim extraction stored "
        "nothing for a chunk there (text still retrievable, its claims missing); a full `km reextract --doc` clears "
        "a region; ids and pages in `km degradations --json`" + excluded,
        value,
    )


#: OI-1230: pages whose digits may be wrong because a faulty PDF digit map could not be repaired. The literal is pinned
#: equal to km.ingest.digit_region.REGION_CODE by tests/integration/test_digit_map_region_db.py.
DIGIT_MAP_REGION_CODE = "TEXT_LAYER_DIGIT_MAP"
_DIGIT_MAP_DOCS_SQL = text(
    "SELECT r.doc_id::text AS doc_id,"
    "       jsonb_agg(jsonb_build_array(r.page_start, r.page_end) ORDER BY r.page_start) AS pages"
    "  FROM km.doc_regions r JOIN km.documents d ON d.doc_id = r.doc_id"
    " WHERE r.status = 'degraded' AND r.quarantine_code = :code AND "
    + census_scope.live_doc_predicate("d")
    + " GROUP BY r.doc_id ORDER BY r.doc_id LIMIT :lim"
)


def digit_map_regions(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """OI-1230: live documents with a page whose digits may be wrong. STATE (``hours`` is unused); WARN at one region.
    The detail carries counts; ids and page ranges ride in ``value``. It notifies only."""
    del hours
    rows = {
        bool(r["retired"]): r
        for r in conn.execute(_EXTRACT_LOSS_COUNTS_SQL, {"code": DIGIT_MAP_REGION_CODE}).mappings()
    }
    live, retired = rows.get(False), rows.get(True)
    retired_regions = int(retired["regions"]) if retired else 0
    excluded = census_scope.excluded_clause(retired_regions, "region(s)")
    value: dict[str, Any] = {
        "regions": int(live["regions"]) if live else 0,
        "documents": int(live["documents"]) if live else 0,
        census_scope.SCOPE_KEY: census_scope.SCOPE_LIVE,
        census_scope.EXCLUDED_KEY: {"regions": retired_regions},
        "docs": [],
    }
    if not live:
        return OK, "none (no live document carries a digit-map region)" + excluded, value
    value["docs"] = [
        {"doc_id": str(r["doc_id"]), "pages": [list(p) for p in r["pages"]]}
        for r in conn.execute(
            _DIGIT_MAP_DOCS_SQL, {"code": DIGIT_MAP_REGION_CODE, "lim": EXTRACT_LOSS_DOC_CAP}
        ).mappings()
    ]
    return (
        WARN,
        f"{_fmt(value['regions'])} region(s) on {_fmt(value['documents'])} live document(s): a faulty PDF digit map "
        "was not repaired, digits there may be wrong, claims advisory; the guard is in documents.meta.digit_map, ids "
        "and pages in `km degradations --json`" + excluded,
        value,
    )


_CONTRADICT_RUN_SQL = text(
    "SELECT ts, ref FROM km.audit_log WHERE action = 'contradict.run' ORDER BY id DESC LIMIT 1"
)

#: The ten degradation counters `contradict.run` already writes and nothing consumed. Ordered by
#: how much a non-zero value should worry an operator.
_CONTRADICT_COUNTERS = (
    "groups_skipped",
    "entity_set_truncated",
    "semantic_disabled_groups",
    "same_span_artifact_suppressed",
    "candidate_row_guard_shrunk",
    "candidate_rows_over_cap",
)

#: S119 ALERTS row B1.1 (R-120-4 Q2 B): the counters that mean contradiction WORK WAS DROPPED OR
#: TRUNCATED — the only ones that turn the line amber.
_CONTRADICT_LOSS = (
    "groups_skipped",
    "entity_set_truncated",
    "candidate_row_guard_shrunk",
    "candidate_rows_over_cap",
)
#: ...and the two that are DESIGNED dispositions, disclosed on the line with their count but never
#: amber: the semantic producer is dark by design (OI-113), so its groups are "not evaluated";
#: a same-span artifact pair is suppressed on purpose. Every counter is in exactly one set
#: (pinned by `test_every_counter_is_classed_loss_or_designed`).
_CONTRADICT_DESIGNED = ("semantic_disabled_groups", "same_span_artifact_suppressed")


def contradict_guards(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """The contradiction run's guard counters, from its own audit row.

    REGISTRY CORRECTION (owed to the OI-29 row): the row claims these fields appear in ZERO of
    7,302 ``contradict.run`` audit rows. That is stale — the data IS written. What was missing
    was a consumer. This is it.

    ⚠ INDEXED since migration 0050 (session 104, OI-441): ``audit_log_contradict_run_idx``, a
    PARTIAL ``(id DESC)`` index on this literal action, answers ``ORDER BY id DESC LIMIT 1`` with
    one index tuple however far the newest row sits behind the head. Before it, the backward
    ``audit_log_pkey`` walk cost grew with that distance (89.962 ms on 384,536 rows with no match).
    Design §3.2 still declines a BROAD ``audit_log (action, ts)`` index; a partial index per
    literal is the measured exception (0038 / 0047 precedent).
    """
    row = conn.execute(_CONTRADICT_RUN_SQL).mappings().first()
    if row is None:
        return OK, "— (no contradiction run recorded)", {}
    ref = row["ref"] if isinstance(row["ref"], dict) else {}
    counters = {k: int(ref.get(k) or 0) for k in _CONTRADICT_COUNTERS}
    value = {"ts": row["ts"], **counters}
    hot = {k: v for k, v in counters.items() if v}
    if not hot:
        return OK, f"clean (last run {row['ts']})", value
    # S119 ALERTS row B1.1: WARN iff a LOSS counter is non-zero; the designed dispositions stay
    # on the line with their counts (and a fixed clause naming the dark producer), OK glyph.
    loss = [f"{k} {_fmt(v)}" for k, v in hot.items() if k in _CONTRADICT_LOSS]
    designed = []
    if hot.get("semantic_disabled_groups"):
        designed.append(
            f"semantic producer dark (OI-113): {_fmt(hot['semantic_disabled_groups'])} "
            "group(s) not evaluated"
        )
    if hot.get("same_span_artifact_suppressed"):
        designed.append(
            f"same_span_artifact_suppressed {_fmt(hot['same_span_artifact_suppressed'])} (designed)"
        )
    shown = "; ".join(p for p in (", ".join(loss), "; ".join(designed)) if p)
    return (WARN if loss else OK), f"{shown} (last run {row['ts']})", value


#: OI-576 P3 (session 142, lane psp-nv2; S119 ALERTS PLAN P3): the write-norm lines read the last K rows of their
#: own action — the same partial ``(id DESC)`` index, ``LIMIT :k`` instead of ``LIMIT 1`` — so the si line's arms read a
#: WINDOW, not the newest document. Cost (the OI-437 method, EXPLAIN (ANALYZE, BUFFERS) on the populated dev clone
#: km_ui, READ ONLY): Index Scan on the partial index both ways; LIMIT 50 7.555 ms cold / 0.242 ms warm (si),
#: 3.227 / 0.247 ms (polarity), inside the declared 10 ms
#: (eval/reports/session-142/lanes/psp-nv2/p4/p3_explain_write_norm_window.out).
WRITE_NORM_WINDOW = 50

_SI_WRITE_NORM_SQL = text(
    "SELECT ts, ref FROM km.audit_log WHERE action = 'claim.si_normalize' ORDER BY id DESC LIMIT :k"
)


def si_write_norm(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """A14 (OI-157) / B-ii (OI-249) — the write-time normaliser's last word, from its own row.

    **The marker is the ROW.** ``claim.si_normalize`` is written by ``resolve._commit`` in the
    same transaction as the claims it describes and on every document that HAD quantity claims —
    in every lever state, including dark — so the row cannot exist unless the worker that
    resolved that document imported the module ("workers execute the code they LOADED"). This
    probe renders the newest row's flags and counters. Two arms:

    * **a lever is dark.** WARN, naming which half. A switched-off fix abstains on nothing, so a
      counter-only reading of that row is all zeros and looks like a clean run; the ``flags``
      block is the only thing that separates them. (Fold round 2, Fable F1: this branch used to
      be unreachable, because the row itself was written only when something was DECIDED.)
    * **the fix ran and deliberately left something wrong.** Abstains keep the extractor's ``si``
      (marked, not deleted); multiplier candidates stay wrong by their factor BY RULING, pending
      the reviewed post-drain ON pass. Those are the WARN arms — a rate the operator disposes
      of, not a defect to chase.

    ⚠ What it CANNOT see, stated so the green line is not over-read (Fable F8): a stale worker
    after the first good row (the newest row is old, and ``hours`` is not consulted), and a
    system that has resolved nothing at all — which renders ``— (no resolve recorded)``, an OK
    line with nothing behind it, exactly like its ``contradict_guards`` precedent. Nothing here
    swallows an exception: the hook has no ``try``/``except``, so a raise fails the stage and
    the whole transaction rolls back, which is the one-transaction guarantee working.

    ⚠ INDEXED since migration 0050 (session 104, OI-441): ``audit_log_si_normalize_idx``, a
    PARTIAL ``(id DESC)`` index on this literal action, answers the newest-row read with one
    index tuple. The unindexed backward ``audit_log_pkey`` walk it replaces cost 94.600 / 90.099 ms
    warm on 384,536 rows with no match, and 175.463 ms on a first read — over its own 100 ms hard
    stop (``eval/reports/session-104/lane-m/plan-probes/08-oi441-explain.txt``).
    """
    rows = list(conn.execute(_SI_WRITE_NORM_SQL, {"k": WRITE_NORM_WINDOW}).mappings())
    if not rows:
        return OK, "— (no resolve recorded)", {}
    row = rows[0]  # the NEWEST row: the lever state (dark arm) and the line's text
    ref = row["ref"] if isinstance(row["ref"], dict) else {}
    raw_flags = ref.get("flags")
    flags: dict[str, Any] = raw_flags if isinstance(raw_flags, dict) else {}
    counts = {
        k: int(ref.get(k) or 0)
        for k in (
            "seen_quantity",
            "examined",
            "si_rewritten",
            "si_derived",
            "si_confirmed",
            "interval_minted",
            "abstain",
        )
    }
    candidates = int(ref.get("multiplier_candidates") or 0)
    # OI-299 (M3 + N1): the RANGE rows whose trailing scale word was found and NOT applied are
    # counted apart — a candidate says "this row IS wrong by that factor", while an unapplied
    # row may be right as it stands and no ruled instrument repairs it either way. The ref's
    # `by_unapplied_reason` splits `unit_prefix_carries` from `unit_prefix_ambiguous`; the line
    # reports the total, because the operator's question is "is anything unrepaired here".
    unapplied = int(ref.get("multiplier_unapplied_ambiguous") or 0)
    value = {
        "ts": row["ts"],
        "write_norm_version": ref.get("write_norm_version"),
        "flags": dict(flags),
        **counts,
        "multiplier_candidates": candidates,
        "multiplier_unapplied_ambiguous": unapplied,
    }

    # A dark lever is not a "clean run": it is (half) the fix switched off, and it must never
    # render as OK just because a switched-off pass had nothing to abstain on. EITHER lever
    # dark warns, and the line names which — `si` off alone is A14 not running, `intervals` off
    # alone is B-ii not running, and both are the identity lever reverted.
    dark = [name for name in ("si", "intervals") if not flags.get(name)]
    if dark:
        skipped = counts["seen_quantity"] or int(ref.get("skipped_dark") or 0)
        return (
            WARN,
            f"write-time normalisation is OFF ({'+'.join(dark)}) — "
            f"{_fmt(skipped)} quantity claim(s) passed through "
            f"(last resolve {row['ts']})",
            value,
        )

    hot = []
    if counts["abstain"]:
        hot.append(f"abstained {_fmt(counts['abstain'])}")
    if candidates:
        hot.append(f"multiplier candidates {_fmt(candidates)} (recovery off by ruling)")
    if unapplied:
        hot.append(
            f"range scale unapplied {_fmt(unapplied)} (label prefix may carry it, no repair path)"
        )
    tail = f"of {_fmt(counts['examined'])} examined (last resolve {row['ts']})"
    # OI-576 P3: the arms read the WINDOW — WARN while ANY of the last K resolves carried one — so the
    # posture is stable across health runs instead of following the newest document.
    win = _si_window(rows)
    value["window"] = win
    clause = (
        f" · window: last {win['rows']} resolve(s), {win['rows_with_arm']} with an"
        f" abstain/candidate/unapplied arm; abstained {_fmt(win['abstain'])} of"
        f" {_fmt(win['examined'])} examined ({win['abstain_rate'] * 100:.2f}%)"
    )
    head = f"{', '.join(hot)} {tail}" if hot else (
        f"{_fmt(counts['si_rewritten'])} rewritten, 0 abstained {tail}"
    )  # fmt: skip
    return (WARN if win["rows_with_arm"] else OK), head + clause, value


def _si_window(rows: list[Any]) -> dict[str, Any]:
    """OI-576 P3: the si line's sums over its K-row window (pure)."""
    keys = ("abstain", "examined", "multiplier_candidates", "multiplier_unapplied_ambiguous")
    sums = dict.fromkeys(keys, 0)
    with_arm = 0
    for r in rows:
        ref = r["ref"] if isinstance(r["ref"], dict) else {}
        got = {k: int(ref.get(k) or 0) for k in keys}
        for k in keys:
            sums[k] += got[k]
        if got["abstain"] or got["multiplier_candidates"] or got["multiplier_unapplied_ambiguous"]:
            with_arm += 1
    rate = round(sums["abstain"] / sums["examined"], 4) if sums["examined"] else 0.0
    return {"rows": len(rows), "rows_with_arm": with_arm, **sums, "abstain_rate": rate}


_POLARITY_WRITE_NORM_SQL = text(
    "SELECT ts, ref FROM km.audit_log WHERE action = 'claim.polarity_norm' ORDER BY id DESC LIMIT :k"
)


def polarity_write_norm(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """OI-123 / OI-169 (D-IMPL-258 decision 3b) — the ruled route's last word, from its own row.

    **The marker is the ROW.** ``claim.polarity_norm`` is written by ``resolve._commit`` in the
    same transaction as the claims it describes, on every document that carried ``negates``
    claims, in every lever state including dark — so the row cannot exist unless the worker
    that resolved that document imported the module ("workers execute the code they LOADED").

    The route has TWO halves and this line reports both: ``normalize`` is R1, the write-time
    ``value_raw`` strip (``[claims].write_time_polarity_normalize``); ``fold`` is the FLIP, the
    compare-time ``eff_polarity`` identity fold (``[resolution].polarity_fold_enabled``). EITHER
    dark is a WARN naming which — a half-route is not a clean run, and with R1 on and the fold
    off the corpus is cleaned while the split saturation vote OI-169 exists for stays split.

    ⚠ What it CANNOT see, so the green line is not over-read: a stale worker after the first
    good row (the newest row is old, and ``hours`` is not consulted), and a system that has
    resolved nothing — which renders ``— (no resolve recorded)``, an OK line with nothing behind
    it, exactly like its ``si_write_norm``/``contradict_guards`` precedents.

    ⚠ INDEXED since migration 0050 (session 104, OI-441): ``audit_log_polarity_norm_idx``, a
    PARTIAL ``(id DESC)`` index on this literal action (same precedent as its siblings).
    """
    rows = list(conn.execute(_POLARITY_WRITE_NORM_SQL, {"k": WRITE_NORM_WINDOW}).mappings())
    if not rows:
        return OK, "— (no resolve recorded)", {}
    row = rows[
        0
    ]  # the NEWEST row: the lever state and the line's text (OI-576 P3: the window adds sums)
    ref = row["ref"] if isinstance(row["ref"], dict) else {}
    raw_flags = ref.get("flags")
    flags: dict[str, Any] = raw_flags if isinstance(raw_flags, dict) else {}
    counts = {
        k: int(ref.get(k) or 0)
        for k in ("seen_negates", "stripped", "unchanged", "refused", "stamped", "unstamped")
    }
    reasons = ref.get("refused_by_reason")
    value = {
        "ts": row["ts"],
        "polarity_norm_version": ref.get("polarity_norm_version"),
        "flags": dict(flags),
        **counts,
        "refused_by_reason": dict(reasons) if isinstance(reasons, dict) else {},
    }

    dark = [name for name in ("normalize", "fold") if not flags.get(name)]
    if dark:
        return (
            WARN,
            f"write-time polarity normalisation is OFF ({'+'.join(dark)}) — "
            f"{_fmt(counts['seen_negates'])} negates claim(s) passed through, "
            f"{_fmt(counts['stripped'])} of them strippable "
            f"(last resolve {row['ts']})",
            value,
        )

    top = sorted(value["refused_by_reason"].items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    tail = f" ({', '.join(f'{k} {_fmt(v)}' for k, v in top)})" if top else ""
    win = {"rows": len(rows), "seen_negates": 0, "stripped": 0, "refused": 0}
    for r in rows:
        rref = r["ref"] if isinstance(r["ref"], dict) else {}
        for k in ("seen_negates", "stripped", "refused"):
            win[k] += int(rref.get(k) or 0)
    value["window"] = win
    return (
        OK,
        f"{_fmt(counts['stripped'])} stripped, {_fmt(counts['refused'])} refused{tail} "
        f"of {_fmt(counts['seen_negates'])} negates (last resolve {row['ts']})"
        f" · window: last {win['rows']} resolve(s): {_fmt(win['stripped'])} stripped,"
        f" {_fmt(win['refused'])} refused of {_fmt(win['seen_negates'])} negates",
        value,
    )


#: OI-487 W13 (session 108, lane D) — the class-example hold's census row. The (since retired,
#: R-136-97) value-type constraint's WINDOWED shape, one action string apart; measured on live `km` in
#: ``eval/reports/session-108/lanes/d/d3/probe_explain.out.txt`` (registry note).
_CEH_WINDOW = 20000

_CLASS_EXAMPLE_HOLD_SQL = text(
    "SELECT ts, ref FROM km.audit_log "
    "WHERE id > (SELECT max(id) FROM km.audit_log) - :win "
    "AND action = 'claim.class_example_hold' ORDER BY id DESC LIMIT 1"
)


def class_example_hold(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """OI-487 W13 — the class-example hold's last word, from its own row.

    * **no row in the window** — WARN (the class ships dark; "nothing seen" must not read OK).
    * **the lever is dark** — WARN, naming how many claims it WOULD have held.
    * **on** — OK, with the held count of the last resolved document (0 is the steady state:
      the class is rare, 1 in 7,800 sampled live claims).

    ⚠ It cannot see whether a hold was CORRECT, a stale worker after the first good row, or any
    row older than the window.
    """
    row = conn.execute(_CLASS_EXAMPLE_HOLD_SQL, {"win": _CEH_WINDOW}).mappings().first()
    if row is None:
        return (
            WARN,
            f"no claim.class_example_hold row in the last {_fmt(_CEH_WINDOW)} audit rows — "
            "the guard is DARK-and-unseen or nothing has resolved since it landed (OI-487 W13)",
            {"window_rows": _CEH_WINDOW},
        )
    ref = row["ref"] if isinstance(row["ref"], dict) else {}
    raw_flags = ref.get("flags")
    flags: dict[str, Any] = raw_flags if isinstance(raw_flags, dict) else {}
    counts = {k: int(ref.get(k) or 0) for k in ("seen", "would_hold", "held")}
    value = {
        "ts": row["ts"],
        "class_example_hold_version": ref.get("class_example_hold_version"),
        "lexicon_sha256": ref.get("lexicon_sha256"),
        "flags": dict(flags),
        **counts,
        "window_rows": _CEH_WINDOW,
    }
    if not flags.get("hold"):
        return (
            WARN,
            f"class-example hold is OFF (dark) — would have held {_fmt(counts['would_hold'])} "
            f"of {_fmt(counts['seen'])} claim(s) in the last resolved document "
            f"(last resolve {row['ts']})",
            value,
        )
    return (
        OK,
        f"{_fmt(counts['held'])} held of {_fmt(counts['seen'])} claim(s) in the last resolved "
        f"document (last resolve {row['ts']})",
        value,
    )


def advisory_gate_flips(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """FR-E2 gate flips from the ledger — the event the advisory_sweep queue depth cannot show.

    A flip retroactively degrades or RECOVERS whole strata of claims. Queue depth tells you a
    sweep is scheduled; only the flip tells you the claim plane changed underneath a measurement.
    """
    summary = record.recent(conn, ("claims.advisory_sweep_flip",), hours)
    if not summary["n_total"]:
        return OK, f"none in {hours} h", summary
    detail = f"{summary['n_total']} in {hours} h; last {summary['last_ts']}"
    return WARN, detail, summary


def chunk_oversized(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """Documents whose chunk commit packed a chunk above ``chunk.target_tokens_max``.

    Read from the ledger, index-backed by ``degradations_class_ts_idx``. WARN, never FAIL: the
    chunk is bounded by ``hard_cap_tokens`` and is perfectly usable — what is being surfaced is
    that the packer had no atom boundary to cut at, which is a chunk-QUALITY signal (no overlap
    with the neighbouring chunk, more content than the retrieval budget was tuned for), not an
    outage. A standing non-zero count on one language is the signal that that language has no
    sentence-terminator branch in the active split rule.
    """
    summary = record.recent(conn, ("ingest.chunk_oversized",), hours)
    if not summary["n_total"]:
        return OK, f"none in {hours} h" + _excluded_note(summary), summary
    detail = f"≥{summary['n_total']} in {hours} h; last {summary['last_ts']}"
    if summary["dropped"]:
        detail += f"; ⚠ {summary['dropped']} ledger write(s) LOST — count is incomplete"
    return WARN, detail + _excluded_note(summary), summary


def _figure_line(conn: Any, cls: str, hours: int) -> tuple[str, str, dict[str, Any]]:
    """The shared body of the figure-text lines (session 119 ALERTS row A2.2, R-120-4).

    Posture is the WORST OCCURRENCE SEVERITY in the window — the pattern
    :func:`instrumented_events` already uses — never the bare count: ``info`` ⇒ OK (every row in
    the window is a DESIGNED guard outcome, and the detail says ``(designed)``), ``warn`` ⇒ WARN,
    and an unknown severity ⇒ WARN as before. A ``fail`` row still reads WARN: these lines are
    "WARN, never FAIL". The COUNT and the lost-write disclosure stay on the line whatever the
    posture. Which writers record ``info`` is the writer's decision, not this reader's:
    furniture-only and searchable-only do; unparsed and scaffold-only STAY ``warn`` until a
    window-rate reading exists (ALERTS P6) — so those two lines read exactly as before; the
    analyzer-withheld writer (lane W5, R-123-3) records ``warn`` for the same reason.
    """
    summary = record.recent(conn, (cls,), hours)
    if not summary["n_total"]:
        return OK, f"none in {hours} h" + _excluded_note(summary), summary
    designed = summary.get("worst_severity") == "info"
    detail = f"≥{summary['n_total']} in {hours} h; last {summary['last_ts']}"
    if designed:
        detail += " (designed)"
    if summary["dropped"]:
        detail += f"; ⚠ {summary['dropped']} ledger write(s) LOST — count is incomplete"
    return (OK if designed else WARN), detail + _excluded_note(summary), summary


def figure_text_unparsed(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """Documents where the ``figure`` stage REFUSED the model's figure output (A8 / L2 §6.1).

    Read from the ledger, index-backed by ``degradations_class_ts_idx``. WARN, never FAIL: a
    refusal leaves exactly the pre-A8 behaviour (caption only, extraction-ineligible), so it is
    not an outage — it is figure recovery not happening, which must be visible before any recall
    number is read against it.
    """
    return _figure_line(conn, "ingest.figure_text_unparsed", hours)


def figure_text_scaffold_only(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """Documents where the CHART GUARD withheld figure text (A8 / L2, owner ruling session 75).

    Same shape, same index (``degradations_class_ts_idx``) and same reading discipline as
    :func:`figure_text_unparsed`, but a SEPARATE line because it is a separate cause: there the
    model would not label a split, here it did and the labelled text was an axis ladder. WARN,
    never FAIL — the guard firing is the mechanism working; the rate is what D2 condition 5 has
    to be read against.
    """
    return _figure_line(conn, "ingest.figure_text_scaffold_only", hours)


def figure_text_furniture_only(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """Documents where the FURNITURE guard withheld figure text (OI-337, ruling RC, session 81).

    Same shape, same index (``degradations_class_ts_idx``) and same reading discipline as
    :func:`figure_text_scaffold_only`, and a SEPARATE line for the same reason that one is
    separate from :func:`figure_text_unparsed`: a different cause. There the transcription was
    an axis ladder; here it is a page number off a near-blank page. Posture follows
    :func:`_figure_line` (S119 ALERTS A2.2): this writer records ``info`` (the guard firing is the
    mechanism working), so a window of only such rows reads OK " (designed)"; a ``warn`` or
    unknown-severity row reads WARN; never FAIL. The count is always printed.
    """
    return _figure_line(conn, "ingest.figure_text_furniture_only", hours)


def figure_text_analyzer_withheld(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """Documents where the R-123-3 ANALYZER WITHHOLD withheld figure text (OI-608 W5, lane W5).

    Same shape, same statement (``record.recent`` over ONE class, Index Scan on
    ``degradations_class_ts_idx`` — eval/reports/session-130/w5/probes/p02_probe_explain.out) and
    same reading discipline as :func:`figure_text_furniture_only`, a SEPARATE line because it is a
    separate cause: every guard passed the transcription, the first answer was cut at the figure cap
    and the VALIDATED OI-608 analyzer blocked it (lever ``[ocr].figure_cut_withhold``). The writer
    records ``warn`` (no window-rate reading exists yet), so a window carrying a row reads WARN;
    never FAIL. The count is always printed; the census is
    ``documents.meta.figure_analyzer_withheld_n``.
    """
    return _figure_line(conn, "ingest.figure_text_analyzer_withheld", hours)


def hybrid_dots_absent(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """Documents whose OCR ran INCUMBENT-ONLY because `auto` found no certified dots engine.

    OI-438. Same statement, same index-backed bounded read and same reading discipline as the
    four ``figure_text_*`` lines (``record.recent`` over ONE class name; the plan measured on
    live ``km`` 2026-09-20 is an Index Scan on ``degradations_ts_idx``), and a SEPARATE line from
    ``ingest.ocr_hybrid_fallback`` for the reason those four are separate from each other: a
    different cause. There the dots engine answered and its layout was unusable; here it was
    never asked, because the dispatcher does not serve it in this phase or the engine behind
    the alias reports weights that are not the certified ones.

    WARN, never FAIL: the document WAS transcribed, by the certified incumbent. What the line
    makes visible is that the corpus is now a MIX of two OCR routings — the fact every reading
    taken over it has to state. One ledger row per DOCUMENT, so the count is documents, not
    pages; and it is a LOWER BOUND, because the writer throttles per class.
    """
    summary = record.recent(conn, ("ingest.hybrid_dots_absent",), hours)
    if not summary["n_total"]:
        return OK, f"none in {hours} h" + _excluded_note(summary), summary
    detail = f"≥{summary['n_total']} document(s) in {hours} h; last {summary['last_ts']}"
    if summary["dropped"]:
        detail += f"; ⚠ {summary['dropped']} ledger write(s) LOST — count is incomplete"
    return WARN, detail + _excluded_note(summary), summary


#: OI-313 row 1. The corpus-level carrier read: every document that carries a census, BOUNDED.
#: ⚠ It is bounded by the ``LIMIT``, NOT by an index — there is no index on ``documents.meta``
#: and the measured plan on the lane DB is a 3-buffer Seq Scan of ``documents`` with a Sort and
#: the Limit on top, executing well under 0.1 ms (the exact figure moves in the hundredths from
#: run to run; the committed EXPLAIN (ANALYZE, BUFFERS) output is
#: ``eval/reports/session-101/lane-m/row1/dry_run_ocr_conf_census.out``). That is the correct
#: plan at this table's size, ``documents`` is not one of the cost gate's hot tables, and the
#: LIMIT is what makes the worst case bounded rather than corpus-shaped (OI-201's standing rule:
#: read-only is not a safety property, query COST is). The ``ORDER BY`` is there to make the
#: sample DETERMINISTIC — a cap over an unordered scan would report a different population every
#: run. The cap is disclosed on the line whenever it bites, because a capped reading is a SAMPLE
#: and a surface presenting it as the corpus would be the instrument lying about its own support.
#: OI-720 / OI-721 (session 136): LIVE documents only (``census_scope.live_doc_predicate``).
#: The status predicate is evaluated before the ``meta ?`` test touches a row's meta, so the
#: rejected documents' large metas (121 KB average on STORE-W,
#: eval/reports/session-136/pir/probes/p25_figmeta.out) are no longer detoasted — the cost OI-721
#: measured — and their census no longer lands in the corpus-to-date figure. What was left out is
#: named, by document count only (``_OCR_CONF_EXCLUDED_SQL``, ``documents_status_idx``).
_OCR_CONF_CENSUS_SQL = text(
    "SELECT meta -> 'ocr_conf_census' AS census FROM km.documents"
    " WHERE " + census_scope.live_doc_predicate() + " AND meta ? 'ocr_conf_census'"
    " ORDER BY doc_id LIMIT :lim"
)

_OCR_CONF_EXCLUDED_SQL = text(
    "SELECT count(*) FROM km.documents WHERE " + census_scope.excluded_doc_predicate()
)

#: How many documents the carrier read pools. 2,000 is ~2–4× the project's stated steady-state
#: corpus (500–1,000 documents, ~100/week), so on this system it never bites; it exists so the
#: probe's cost is bounded by construction rather than by the corpus happening to be small.
_OCR_CONF_CENSUS_DOC_CAP = 2000


def ocr_conf_census(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """The CUT-FREE OCR-confidence census, pooled per ``(route, source_type)`` (OI-313 row 1).

    **This line carries no threshold and takes no verdict.** The owner pinned NO cut
    (D-IMPL-307 D1) — nine positives cannot fit one — and the ``OCR_CONF`` gate ships OFF on
    every route (D2). What the line does is make the distribution the W8-4 step-3 silent class
    lives in a thing an operator can read, per route and per source type, which is what did not
    exist before.

    Two reads, and the postures they produce are pre-registered and closed (plan §2.2):

    * the LEDGER (``record.recent``, the same index-backed read its five ingest twins take) —
      any row means the census was UNCOMPUTABLE for at least one OCR page of some document, so
      the posture is **WARN**. That is a gap in the INSTRUMENT, never a bad page, and the detail
      says so in those words.
    * the CARRIER (``documents.meta.ocr_conf_census``, LIMIT-bounded, see the SQL's own
      note for what "bounded" does and does not claim) — pooled by
      :func:`km.ingest.ocr_conf_census.aggregate`, the SAME reducer the writer uses, so the two
      surfaces cannot drift. Quantiles are computed HERE and never per document: a p05 over a
      four-page document is not a quantile.

    **There is no FAIL branch at any count**, and that is enforced by the class's ``warn`` tier
    through :func:`_cap_tier` rather than by this function's discipline. **OK asserts MEASURED,
    never HEALTHY** — the detail says ``measured`` for exactly that reason.
    """
    summary = record.recent(conn, ("ingest.ocr_conf_census",), hours)
    rows = conn.execute(_OCR_CONF_CENSUS_SQL, {"lim": _OCR_CONF_CENSUS_DOC_CAP}).all()
    excluded_docs = int(conn.execute(_OCR_CONF_EXCLUDED_SQL).scalar() or 0)
    pooled = ocr_conf_census_mod.aggregate(r[0] for r in rows if r[0])
    capped = len(rows) >= _OCR_CONF_CENSUS_DOC_CAP
    value: dict[str, Any] = {
        **pooled,
        "documents_read": len(rows),
        "document_cap": _OCR_CONF_CENSUS_DOC_CAP,
        "capped": capped,
        "uncomputable_documents": summary["n_total"],
        "ledger": summary,
        # OI-720: the census reads live documents; the excluded ones are NOT READ (their meta is
        # the cost), so what is carried for them is their document count, not a census.
        census_scope.SCOPE_KEY: census_scope.SCOPE_LIVE,
        census_scope.EXCLUDED_KEY: {"documents_not_read": excluded_docs},
    }
    excluded_note = census_scope.excluded_clause(excluded_docs, "document(s) not read")
    if not pooled["cells"]:
        # Honest zero: nothing has been OCR'd (or nothing since the census landed). OK, and the
        # text says what was measured rather than implying a clean bill of health.
        detail = f"measured 0 OCR page(s) corpus-to-date; none in {hours} h" + excluded_note
        return (WARN if summary["n_total"] else OK), detail, value

    # Worst-first by p05: the cell whose fifth-percentile confidence is lowest is the one an
    # operator would look at first. NOT a verdict and NOT a ranking of quality — the cells are
    # different engines on different substrates and their confidences are not comparable
    # across routes (the whole reason the step-3 reading had to be route-pure).
    cells = sorted(pooled["cells"], key=lambda c: (c["p05"] if c["p05"] is not None else 1.0))
    head = "; ".join(
        f"{c['cell']} n={_fmt(c['n'])} p05={c['p05']:.3f} p50={c['p50']:.3f}"
        for c in cells[:3]
        if c["p05"] is not None and c["p50"] is not None
    )
    # ⚠ TWO DIFFERENT POPULATIONS on one line, and the words say which is which: the census
    # is a CORPUS-TO-DATE reading off `documents.meta` (every document that carries one), while
    # the uncomputable count below is the ledger's `hours`-window reading. A line that let a
    # reader take the first for the second would be this instrument misreporting its own scope.
    detail = (
        f"measured {_fmt(pooled['n_pages'])} OCR page(s) over {_fmt(pooled['n_documents'])} "
        f"document(s) corpus-to-date, in {len(cells)} cell(s); {head}"
    )
    if capped:
        detail += f"; ⚠ SAMPLE — capped at {_fmt(_OCR_CONF_CENSUS_DOC_CAP)} documents"
    if any(c["truncated"] for c in cells):
        detail += "; ⚠ a contributing document truncated its stored confidences"
    # ⚠ The EXACT figure first, the throttled one second (round-1 finding 7). The carrier gives
    # an un-throttled corpus-to-date count of uncomputable PAGES; the ledger gives a count of
    # DOCUMENTS in the window that is a LOWER BOUND, because `record` throttles per class
    # (MARKER_MIN_INTERVAL_S) and two workers hitting this within the interval leave one row.
    # A line that showed only the throttled number while the instrument held the exact one
    # would be under-reporting by construction.
    if pooled["n_uncomputable_pages"]:
        detail += (
            f"; ⚠ {_fmt(pooled['n_uncomputable_pages'])} UNCOMPUTABLE page(s) corpus-to-date "
            "(an instrument gap, not a bad page)"
        )
    if summary["n_total"]:
        detail += (
            f"; ledger: ≥{summary['n_total']} document(s) in {hours} h (THROTTLED, a lower bound)"
        )
        if summary["dropped"]:
            detail += f"; {summary['dropped']} ledger write(s) LOST — count is incomplete"
    # ⚠ THE POSTURE FOLLOWS THE LEDGER WINDOW, NOT THE CORPUS-TO-DATE COUNT (round-2 MINOR).
    # The corpus-to-date figure NEVER clears: an OCR page that came back without logprobs keeps
    # its mark in `documents.meta` until that document is re-OCR'd, which may never happen. A
    # posture driven by it would be WARN forever, unclearable by any act an operator can take —
    # the shape that makes a line stop being read, and the same "no end condition" objection the
    # registry refuses for the `accepted` tier. So the posture behaves like its five ingest
    # siblings and follows the window, while the exact count is PRINTED unconditionally above and
    # is never hidden. Pinned by `test_the_posture_follows_the_ledger_window_not_the_sticky_count`.
    return (WARN if summary["n_total"] else OK), detail + excluded_note, value


def figure_text_searchable_only(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """Documents where a kept figure recovery landed SEARCHABLE ONLY (S76 catalogue row 9).

    Same shape, same index (``degradations_class_ts_idx``) and same reading discipline as
    :func:`figure_text_unparsed` and :func:`figure_text_scaffold_only`, and a SEPARATE line for
    the same reason they are separate from each other: a third cause. There the model refused
    or the chart guard withheld; here the transcription exists, is retrievable, and is simply
    not believed — because the page it sits on has a failed-transcription region. Posture
    follows :func:`_figure_line` (S119 ALERTS A2.2): this writer records ``info`` (the flip is the
    ruling working), so a window of only such rows reads OK " (designed)"; a ``warn`` or
    unknown-severity row reads WARN; never FAIL. What it costs (claims, not retrieval) stays
    countable: the count is always printed.
    """
    return _figure_line(conn, "ingest.figure_text_searchable_only", hours)


#: The session-B classes that had no persistence at all until their writers landed. They share
#: ONE line because the honest expected reading for all five is zero, and five status lines
#: rendering zero is how a section stops being read. Order = the order an operator should care.
_INSTRUMENTED_EVENT_CLASSES = (
    "embed.sentinel_unreadable",
    "ops.cluster_oom",
    "claims.sibling_reattribution_drop",
    "llm.served_model_fingerprint_lost",
    # OI-750 (session 136): the retrieval-phase timeout-configuration alert. Expected reading zero.
    "llm.timeout_config",
    # Session 142 lane d3-plumb: the d3 fallback notice (written by the model client). Expected reading zero.
    "llm.decide_unavailable",
    # Session 143 lane s143-d3rec: the d3 recorders' event notices (config_invalid, enqueue_failed, pin_disabled,
    # retrieval_drops). Expected reading zero while every recorder lever is off.
    "llm.decide_recorder_event",
    "claims.reference_plane_recover",
    "claims.spot_check_due",
    # W8-3 lane L: OI-222's cap degrade, and meta.marker_write_failed — registered FAIL-tier
    # since OI-29 and rendered by nothing until now.
    "claims.attribute_registry_capped",
    "meta.marker_write_failed",
    # A8 / OI-252 (session 75, lane L1). Unlike its five neighbours the honest expected
    # reading here is NOT zero: a remote html <img> is a drop BY DESIGN (never fetched,
    # NFR-1 / OI-47), so this class's job on the line is to make a CHANGE in the drop
    # rate visible, not to stay at nought.
    "ingest.graphics_dropped",
    # OI-332 (session 81). Expected reading IS zero: measured on the frozen E-final pair replay
    # the default cap (500) drops nothing, so any row here is a hub bigger than anything the
    # corpus has shown — and the pair cap is the one OI-332 guard that can lose a genuine
    # cross-document tension.
    "claims.contradict_pair_cap",
    # OI-1154 D5b (session 146, R-146-49): a document whose staged relations relate rejected in number (unknown
    # predicate, one key at both ends, both ends on one entity; >= 5 AND >= 5.0 %). Expected reading near zero.
    "claims.relation_rejects",
    # OI-1304 R-CITE (session 147 lane s147-refcite): claims inside a run of reference entries not minted (info; inert
    # unless [claims].reference_entry_drop is on).
    "claims.reference_entry_drop",
    # Session 147 K3 CF-1 (lane L1a): the conflict plane's small-supply state (lane L5 writes it; zero today).
    "claims.conflict_supply_too_small",
    # Session 147 lane s147-contra (C-6): a lit conflict gate reads dark under a moved identity (zero today).
    "claims.conflict_gates_darkened",
    # W8-4 lane C fold F2. Expected reading is NOT zero while the hybrid OCR path is on: an
    # unusable dots layout is transcribed by the certified incumbent, which is the owner's
    # ruling working. What this line makes visible is a CHANGE in that rate — a dots serve gone
    # bad reads as a fallback wave here and nowhere else.
    "ingest.ocr_hybrid_fallback",
    # R-143-60 (session 143). An OCR page that KEPT a km-ocr read on which the frozen TC-FA-7 letter-order
    # check records a reading (Arabic script). Expected reading IS zero outside Arabic-script scans. Its writer
    # records `warn` only when a reversed page is live in canon or HELD (OI-1089), `info` otherwise (reversed evidence the frozen
    # check does not act on, or a page already quarantined OCR_RUNAWAY), so an info-only window adds no amber.
    "ingest.ocr_letter_order",
    # OI-615 / R-136-56 (session 136). Expected reading IS zero: a row is a figure crop over the
    # visual embedder's window — shrunk once (info) or its image vector skipped while the document
    # still activated (warn).
    "ingest.visual_embed_too_long",
    # OI-917 / controller D-514 (session 143 lane s143-email): an e-mail body READ as possible
    # mojibake while the shape heuristic ships OFF — flagged, never acted on. Its writer records
    # `info`, so it shows as "(info)" and adds no amber; the per-document counts are in
    # documents.meta.mojibake_shape (kept out of /admin/quarantine: review r3 m1).
    "ingest.eml_mojibake_suspect",
    # OI-1190 (session 147 lane s147-emlorder): an e-mail reply's normalize stopped waiting for its In-Reply-To
    # ancestor's canonical text at its bound, so the verbatim pass could not mark the quote. Expected reading IS zero.
    # Its writer records `info` (unthrottled, one row per document); the per-document record is
    # documents.meta.ancestor_wait.
    "ingest.eml_ancestor_wait_expired",
    # OI-1226 (session 147 lane s147-oi1226, owner R-147-122): a passage printed as collapsed numbered table rows landed
    # SEARCH-ONLY (km.ingest.collapsed_rows). Its writer records `info` (the rule working), unthrottled, one row per
    # flipping chunk-stage run of a document; zero while [chunk].collapsed_rows_searchable_only is off. The
    # per-document record is documents.meta.collapsed_rows_searchable_only.
    "ingest.collapsed_rows_searchable_only",
    # OI-1230 (session 147 lane s147-oi1230, owner R-147-125; D-2207): the PDF digit-map check itself failed, so the
    # document keeps unchecked digits with no region (warn, expected reading zero); and every document whose digits it
    # repaired (info). Both unthrottled, one row per parse; zero while [pdf_text].digit_map is off.
    "ingest.digit_map_check_failed",
    "ingest.digit_map_repaired",
    # OI-1284 (session 147 lane s147-fontmap): PDF pages kept with letters their font does not name (warn); another
    # format's count of foreign letters inside words (info).
    "ingest.letter_damage_kept",
    # D-3012 (session 147 lane s147-ingpdf): a line-numbered PDF kept number runs that do not count its lines (info).
    "ingest.margin_numbers_kept",
    # OI-1303 (session 147 lane s147-valueonly, D-3204): a resolve whose label-less values the lever ON did not mint. Its
    # writer records `info` (the rule working), unthrottled; zero while [claims].label_less_value_drop is off. The
    # per-document census is km.audit_log action='claim.label_less_value'.
    "claims.label_less_value_drop",
    # Session 147 lane s147-titles (W11-5, owner R-147-10 A; DESIGN-TITLES r3.1 T2): a document display title degraded
    # (a title reader, pick or write failed; the document got no title and was never failed). Expected reading zero.
    "ingest.title_degraded",
    # S119 ALERTS row C3 (R-120-4 Q2 C). Rendered NOWHERE until now (ALERTS probes/05). Its
    # writer records `info` — the EN filler fallback is the deliberate fail-safe — so it joins
    # the line VISIBLY (tagged "(info)") without a standing amber on every de/it/pt document.
    # The covering row's `covers` (registry, ops.cluster_oom) carries it too: the two lists are
    # pinned equal.
    "claims.attribute_filler_language_fallback",
    # D-383 m4 (session 142): the unit-indexed relation step stored nothing for a chunk. Expected reading zero.
    "claims.relation_step_failed",
    # OI-1394: relations the check of the stored relations could not read. Expected reading near zero.
    "claims.relation_check_unread",
    # OI-980 (session 142): a chunk every claim pass failed stored nothing (one unthrottled row per extract commit).
    # Expected reading near zero.
    "claims.extract_chunk_lost",
    # ADOPT-XP2A (session 146, R-146-47; DESIGN-ADOPT-XP2A 7.3 (c), RV-ADOPT m5): the prompt variant's per-document
    # dangling-subject drops over an arm, and its "first entry wins" id conflicts. Expected near zero / zero.
    "claims.subject_id_dangling",
    "claims.entity_id_conflict",
)


def _instrumented_part(cls: str, row: dict[str, Any]) -> str:
    """One member's ``name=N`` on the instrumented-events line (S119 ALERTS row C1, R-120-4).

    Honest labels, posture untouched: a member whose window is info-only carries an ``(info)``
    tag, and ``ops.cluster_oom``'s info-only window holds the boot check's first-ever BASELINE row
    or a restart with the host (``km.common.degradations.boot``: both are info, an unexplained
    restart is fail), so it renders ``cluster_oom_baseline=N or host reboot`` — "cluster_oom=1" told the reader
    to hunt the journal for an OOM that never happened.
    """
    name = cls.split(".", 1)[1]
    if row.get("worst_severity") != "info":
        return f"{name}={row['n']}"
    if cls == "ops.cluster_oom":
        return f"{name}_baseline={row['n']} or host reboot"
    return f"{name}={row['n']} (info)"


def instrumented_events(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """The session-B newly-instrumented event classes, from the ledger, in one bounded read.

    Each of these was ``shape='N'`` — *inventoried, understood, and persisting nothing* — until
    its writer landed. Two of them are FAIL-tier and both describe a system lying about its own
    health: an unreadable sentinel pin makes the embedding integrity checker a no-op while the
    canary line stays green, and an unexplained postmaster restart is the 2026-08-04 incident
    that nobody was told about for nine minutes.

    Posture is the WORST EVENT SEVERITY in the window, not a count threshold and not the class
    tier: one sentinel-unreadable is not a rate, it is a broken guard — while the boot check's
    first-ever baseline row is severity ``info`` on a FAIL-tier class and must not paint the
    section red on the day the check is installed. ``_cap_tier`` then clamps to the ceiling of
    the whole covered set.
    """
    summary = record.recent(conn, _INSTRUMENTED_EVENT_CLASSES, hours)
    if not summary["n_total"]:
        return OK, f"none in {hours} h" + _excluded_note(summary), summary
    by = summary["by_class"]
    parts = ", ".join(_instrumented_part(c, by[c]) for c in _INSTRUMENTED_EVENT_CLASSES if c in by)
    worst = {"fail": FAIL, "warn": WARN, "info": OK, None: WARN}[summary.get("worst_severity")]
    detail = f"≥{summary['n_total']} in {hours} h ({parts}); last {summary['last_ts']}"
    if summary["dropped"]:
        detail += f"; ⚠ {summary['dropped']} ledger write(s) LOST — count is incomplete"
    return worst, detail + _excluded_note(summary), summary


_REVIEW_ITEMS_SQL = text(
    "SELECT count(*) FILTER (WHERE status = 'auto_resolved') AS auto_resolved,"
    "       count(*) FILTER (WHERE status = 'decided') AS decided,"
    "       count(*) FILTER (WHERE status = 'auto_resolved' AND decided_by IS NOT NULL"
    "                          AND decided_by NOT LIKE 'system:%') AS masquerading"
    "  FROM km.review_items"
)


def review_auto_closures(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """The invariant-3 monitor: machine closes vs human decisions in the review queue.

    Invariant 3 says humans adjudicate. Machine auto-closure of page-diff items is legitimate
    (a revision superseded the diff, or the target is gone) but it must never MASQUERADE as a
    human decision — every machine close carries ``decided_by='system:*'``. Until this probe
    nothing checked that it does, and there was no review-queue line on ``km status`` at all.

    ``masquerading > 0`` is the one genuine FAIL in this section: it is an invariant breach, not
    a rate.
    """
    row = conn.execute(_REVIEW_ITEMS_SQL).mappings().one()
    value = {k: int(v) for k, v in row.items()}
    if value["masquerading"]:
        return (
            FAIL,
            f"{_fmt(value['masquerading'])} machine close(s) on items carrying a HUMAN "
            "decided_by — invariant-3 breach",
            value,
        )
    if not value["auto_resolved"]:
        return OK, f"0 auto_resolved vs {_fmt(value['decided'])} decided", value
    detail = (
        f"{_fmt(value['auto_resolved'])} auto_resolved vs {_fmt(value['decided'])} decided"
        " — invariant-3 monitor"
    )
    return WARN, detail, value


#: The footer `km.synth.render.render_provenance_footer` writes when a projection hit the row
#: cap. The artefact declaring its own degradation is the strongest pattern in the codebase; this
#: probe is what makes the FLEET as honest as the individual page.
TRUNCATION_FOOTER_MARKER = "· TRUNCATED: this page"

#: ⚠ THE MARKER IS INLINED INTO THE SQL, NOT BOUND (OI-437, migration 0048). Postgres matches a
#: partial index's predicate against the query's WHERE clause AT PLAN TIME. MEASURED both ways
#: on 2026-09-20 (``eval/reports/session-100/oi437/lane-d/04-bind-vs-literal-generic-plan.txt``):
#: a BOUND marker reaches ``page_revisions_truncated_footer_idx`` in a CUSTOM plan, because
#: custom planning folds the known parameter to a Const first — and LOSES it under a GENERIC
#: plan, where the Param is not folded and the implication cannot be proven. psycopg3 prepares a
#: statement of its own accord once it has run ``prepare_threshold`` times on a connection, so a
#: bound marker is an index that works until it silently stops, leaving the 95,243-row
#: sequential DETOAST that timed out at the session-99 open (269.4 ms warm, 70,015 buffers, live
#: `km`). One constant, quoted once, pinned against the migration's predicate by
#: ``tests/integration/test_oi437_status_probes.py``.
_MARKER_LITERAL = "'" + TRUNCATION_FOOTER_MARKER.replace("'", "''") + "'"

_PROJECTION_TRUNCATION_SQL = text(
    "SELECT count(*) AS pages"
    "  FROM km.pages p"
    "  JOIN km.page_revisions r ON r.page_id = p.page_id AND r.rev = p.current_rev"
    f" WHERE strpos(r.markdown, {_MARKER_LITERAL}) > 0"
)

#: OI-437 — the stated 300 ms hard stop, SPLIT. With 0048 applied the exact read is an index
#: scan of the matching rows; without it (a database the migration has not reached, or an index
#: dropped by hand) it is the sequential detoast, and the bounded read of the 2,000 lowest
#: ``page_id`` current revisions renders a NAMED LOWER BOUND instead of an UNKNOWN. Measured on
#: live `km` 2026-09-20: bounded 27.3 ms over 5,801 buffers.
_PROJECTION_PRIMARY_MS = 200
_PROJECTION_BOUNDED_MS = 100
_PROJECTION_BOUNDED_PAGES = 2_000

_PROJECTION_BOUNDED_SQL = text(
    f"SELECT count(*) FILTER (WHERE strpos(s.markdown, {_MARKER_LITERAL}) > 0) AS hits,"
    "       count(*) AS scanned"
    "  FROM (SELECT r.markdown"
    "          FROM km.pages p"
    "          JOIN km.page_revisions r ON r.page_id = p.page_id AND r.rev = p.current_rev"
    "         ORDER BY p.page_id"
    "         LIMIT :lim) s"
)


def _projection_bounded(conn: Any) -> tuple[str, str, dict[str, Any]]:
    """The OI-437 degrade: hits within a NAMED slice, never an UNKNOWN.

    ⚠ ZERO HITS IN THE SLICE IS A WARN, NOT AN OK. The slice says nothing about the pages
    outside it, and design §5.2 rule 3 is that a class you could not measure never renders OK.
    The payload omits ``pages`` for the same reason the advisory one omits ``advisory``: a
    bounded count must not be readable as the fleet count by anything downstream.
    """
    primary_ms = effective_timeout_ms(_PROJECTION_PRIMARY_MS)
    with _statement_timeout(conn, _PROJECTION_BOUNDED_MS):
        row = (
            conn.execute(_PROJECTION_BOUNDED_SQL, {"lim": _PROJECTION_BOUNDED_PAGES})
            .mappings()
            .one()
        )
    hits, scanned = int(row["hits"]), int(row["scanned"])
    value = {
        "bounded": True,
        "pages_lower_bound": hits,
        "scanned": scanned,
        "probe_timeout_ms": primary_ms,
    }
    detail = (
        f"≥{_fmt(hits)} pages publishing a TRUNCATED footer in a bounded slice of "
        f"{_fmt(scanned)} current revisions (the exact scan was cancelled at "
        f"{primary_ms} ms; OI-437)"
    )
    return WARN, detail, value


def projection_truncation(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """Pages whose LATEST published revision carries a TRUNCATED claim-set footer.

    The join is on ``page_revisions``' primary key ``(page_id, rev)``, so only the current
    revision of each page is COUNTED.

    ⚠ COUNTED, not read. That distinction is OI-437: without an index the planner applies the
    ``strpos`` filter while sequentially scanning ALL 95,243 revisions and joins afterwards, so
    the docstring's old "not the whole revision history" was true of the RESULT and false of
    the COST — 269.4 ms warm on live `km`, over this class's own 150 ms budget, and cancelled
    on a cold buffer pool. Migration 0048's partial index on the same marker literal is what
    makes the claim true of the cost as well; the bounded fallback is what keeps the line
    readable if the index is not there.
    """
    primary_ms = effective_timeout_ms(_PROJECTION_PRIMARY_MS)  # OI-721 snapshot envelope
    try:
        with _statement_timeout(conn, primary_ms):
            n = int(conn.execute(_PROJECTION_TRUNCATION_SQL).scalar() or 0)
    except Exception as exc:  # noqa: BLE001 — re-raised unless it is a cancel
        if not is_statement_timeout(exc):
            raise
        logger.warning(
            "projection-truncation scan cancelled at %d ms — bounded read (OI-437)",
            primary_ms,
        )
        return _projection_bounded(conn)
    value = {"pages": n}
    detail = f"{_fmt(n)} pages publishing a TRUNCATED footer"
    return (OK if not n else WARN), detail, value


#: OI-576 P4 (session 142, lane psp-nv2; S119 ALERTS PLAN P4): WINDOWED to the section's ``hours`` on
#: ``finished_at`` — the section header always said "24 h window" and the read was all-time, so a held page from
#: last month kept the line amber for ever. Cost (the OI-437 method, EXPLAIN (ANALYZE, BUFFERS) on the populated
#: dev clone km_ui, 142,616 jobs, READ ONLY): the SAME plan class as the unwindowed read (a Parallel Seq Scan on
#: km.jobs), 18.4 / 19.0 ms windowed vs 67.6 cold / 22.3 warm ms unwindowed
#: (eval/reports/session-142/lanes/psp-nv2/p4/p4_explain_regen_skips.out); no index is earned.
#: ⚠ What the window counts is SKIP EVENTS (regen outcomes finished in the window), not the held STATE of the pages:
#: a page still held from before the window reads nowhere here — the standing holds are on the `pages (lint posture)`
#: line and, for a missing input, on `synth.page_input_missing`'s own line (Opus review MINOR-4).
_REGEN_SKIP_SQL = text(
    "SELECT reason_code, count(*) AS n"
    "  FROM km.jobs"
    " WHERE stage = 'regen_pages' AND reason_code IS NOT NULL"
    "   AND finished_at > now() - make_interval(hours => :h)"
    " GROUP BY reason_code"
    " ORDER BY n DESC, reason_code"
)

#: S119 ALERTS row B1.2 (R-120-4 Q2 B). `published` is the success outcome — never a skip. The
#: ROUTINE outcomes are render-free/write-free dispositions of a page that has nothing to change
#: (`km.synth.revision`): rendered as one OK tail. Every OTHER code warns — the named holds
#: (lint_failed, diff_flagged, overview_degraded, skipped_open_page_diff*, skipped_stale_prepare,
#: skipped_generator_requeue, page_input_missing, retired_no_citable_content), the failed-job
#: STALE_MAX_ATTEMPTS, and any code added later: the closed-world direction is fail-safe.
_REGEN_PUBLISHED = "published"
_REGEN_ROUTINE = (
    "skipped_unchanged",
    "below_provisional_claim_floor",
    # the graph's floor endings (OI-1379, R-147-354; page standing): a ruled outcome, not a held page
    "below_off_floor",
    "no_page_standing",
    "withdrawn_below_off_floor",  # the same outcome where a page stood
    "no_citable_content",
    # OI-1338: the page is published; the prose's lead was put in form, or a sentence without a source left out
    "published_lead_reformatted",
    "published_overview_trimmed",
)


def regen_skips(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """Labelled page-regeneration skips, by ``reason_code``.

    ⚠ HONEST LIMIT. The design asks for the legacy NULL-``reason_code`` rows to become "a named,
    closeable cohort". They cannot be, from this table: ``reason_code`` is NULL for every
    ordinary successful regen too, so a pre-labelling swallow is indistinguishable from a
    success. This probe therefore reports the LABELLED skips — which is the signal that was
    missing (the queue-depth line showed neither) — and does not invent a legacy count.

    S119 ALERTS row B1.2 (R-120-4): the read has NO ``LIMIT`` — the reason vocabulary is 14
    codes, and a rare loss reason must not fall off behind ten busier routine ones. The cost
    class is unchanged (the LIMIT applied after the HashAggregate in both plans, ALERTS
    probes/18). Posture: WARN iff any reason outside ROUTINE and ``published``; the routine
    outcomes render as one tail and ``published`` as a count — every count stays on the line.
    The old premise "every labelled code is a skip" was false: ``published`` is the success
    outcome, which is why the line could never read OK.
    """
    rows = list(conn.execute(_REGEN_SKIP_SQL, {"h": int(hours)}).mappings())
    by_reason = {str(r["reason_code"]): int(r["n"]) for r in rows}
    value = {"by_reason": by_reason, "total": sum(by_reason.values())}
    if not by_reason:
        return OK, "no labelled skips", value
    held = {k: v for k, v in by_reason.items() if k != _REGEN_PUBLISHED and k not in _REGEN_ROUTINE}
    routine = {k: v for k, v in by_reason.items() if k in _REGEN_ROUTINE}
    parts = [", ".join(f"{k} {_fmt(v)}" for k, v in held.items())] if held else []
    if routine:
        inner = ", ".join(f"{k} {_fmt(v)}" for k, v in routine.items())
        parts.append(f"routine {_fmt(sum(routine.values()))} ({inner})")
    if by_reason.get(_REGEN_PUBLISHED):
        parts.append(f"{_REGEN_PUBLISHED} {_fmt(by_reason[_REGEN_PUBLISHED])}")
    if not held:
        parts.insert(0, "no held skips" if routine else "no labelled skips")
    return (WARN if held else OK), "; ".join(parts), value


#: OI-369 — the FOUR durable shapes a flagged answer leaves in ``km.answers.post_check``,
#: counted as FILTERs over ONE pass of the window (no second scan, no schema change). The keys
#: are read off the writers (``km.retrieval.ask``'s three post_check literals), not guessed:
#:   * ``unresolved_refs``  — a citation the composer invented; its sentence is deleted.
#:   * ``zero_assertion``   — OI-280: the answer asserts nothing; NOTHING is stripped.
#:   * ``uncited_sentences``— the strip class: sentences REMOVED + the pinned ⚠ note. This is
#:     the class OI-369 found missing: 7 of 31 E-final `/ask` answers shipped stripped while
#:     the line read "0 of 31", because those seven carried an EMPTY ``unresolved_refs``.
#:   * ``dialect_markers``  — OI-216(a) residual ``[[…]]``; also makes ``strip_and_flag`` fire.
#: The total additionally ORs the persisted citation verdict (``citation_ok`` on the synthesis
#: path, ``ok`` on the point path) so a flagged answer no class names is still counted rather
#: than rendered green — the fail-safe direction for a discoverability probe.
_FLAGGED_ANSWERS_SQL = text(
    "SELECT count(*) AS answers,"
    "       count(*) FILTER (WHERE unresolved) AS n_unresolved,"
    "       count(*) FILTER (WHERE zero_assertion) AS n_zero_assertion,"
    "       count(*) FILTER (WHERE uncited) AS n_uncited,"
    "       count(*) FILTER (WHERE dialect) AS n_dialect,"
    "       count(*) FILTER (WHERE unresolved OR zero_assertion OR uncited OR dialect"
    "                              OR NOT verdict_ok) AS flagged"
    "  FROM ("
    "    SELECT jsonb_array_length("
    "             COALESCE(post_check -> 'unresolved_refs', '[]'::jsonb)) > 0 AS unresolved,"
    "           COALESCE((post_check ->> 'zero_assertion')::boolean, false) AS zero_assertion,"
    "           jsonb_array_length("
    "             COALESCE(post_check -> 'uncited_sentences', '[]'::jsonb)) > 0 AS uncited,"
    "           jsonb_array_length("
    "             COALESCE(post_check -> 'dialect_markers', '[]'::jsonb)) > 0 AS dialect,"
    "           COALESCE((post_check ->> 'citation_ok')::boolean,"
    "                    (post_check ->> 'ok')::boolean, true) AS verdict_ok"
    "      FROM km.answers"
    "     WHERE created_at > now() - make_interval(hours => :h)"
    "  ) a"
)

#: Rendered label per class key, in the order the line names them.
_FLAGGED_CLASS_LABELS = (
    ("uncited_stripped", "uncited-stripped"),
    ("unresolved_refs", "unresolved-refs"),
    ("zero_assertion", "zero-assertion"),
    ("dialect_markers", "dialect-markers"),
)


def flagged_answers(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """Answers served flagged, SPLIT BY CLASS (OI-29 / OI-280 / OI-369).

    A flagged answer is one the citation post-check refused: sentences are deleted and the
    pinned ⚠ note appended, or (OI-280) the answer asserts nothing at all — a deliberate
    floor, but one that nothing read back, so the system could serve a rising share of them
    under a green status.

    ⚠ THE CLASSES ARE NOT INTERCHANGEABLE, and counting one of them is not counting the
    line (OI-369). Until the fix session this probe counted ``unresolved_refs`` and
    ``zero_assertion`` only, so the STRIP class — ``citation_ok=false`` with a non-empty
    ``uncited_sentences`` and an EMPTY ``unresolved_refs`` — was invisible: 7 of 31 E-final
    `/ask` answers shipped with sentences removed while this line read "0 of 31", and that
    green line was then cited as evidence of clean answers. An answer can carry several
    classes, so the split need not sum to the total; the total counts DISTINCT flagged answers.

    ⚠ DESIGN CORRECTION. The design cites ``km.answers.status='flagged'``. There is no
    ``status`` column on ``km.answers`` — the status is returned on the ``AskOutcome`` and only
    the ``post_check`` jsonb is persisted, so the durable discriminators are the post_check
    keys named in ``_FLAGGED_ANSWERS_SQL``.

    NOT a fifth invisible class: the empty-selection path persists ``{"empty_selection": true}``
    alone, so the verdict COALESCEs to true and the row is not counted. Nothing was composed
    there, so nothing was flagged — that answer's degradation is ``retrieval``-plane, not this
    line's business.
    """
    row = conn.execute(_FLAGGED_ANSWERS_SQL, {"h": int(hours)}).mappings().one()
    by_class = {
        "uncited_stripped": int(row["n_uncited"]),
        "unresolved_refs": int(row["n_unresolved"]),
        "zero_assertion": int(row["n_zero_assertion"]),
        "dialect_markers": int(row["n_dialect"]),
    }
    value = {
        "answers": int(row["answers"]),
        # `stripped` keeps its name: it is the key the persisted snapshot history carries.
        "stripped": int(row["flagged"]),
        "by_class": by_class,
    }
    if not value["answers"]:
        return OK, f"— (no answers in {hours} h)", value
    if not value["stripped"]:
        return OK, f"0 of {_fmt(value['answers'])} answers in {hours} h", value
    split = ", ".join(
        f"{label} {_fmt(by_class[key])}" for key, label in _FLAGGED_CLASS_LABELS if by_class[key]
    )
    # No class named => the citation verdict alone failed. Say so rather than rendering an
    # empty parenthesis: an unclassified flagged answer is a post_check shape nobody has read.
    split = split or "citation verdict false, no class named"
    return (
        WARN,
        f"{_fmt(value['stripped'])} of {_fmt(value['answers'])} answers in {hours} h "
        f"were flagged ({split})",
        value,
    )


# ========================================================================================
# EXPLAIN registration data (design §3.4) + the runner
# ========================================================================================


# ------------------------------------------------------------------ OI-603 / R-131-18 the support judge
#: The LIVE judge-rescued claims (the durable tag, km.claims.judge_rescue.RESCUE_PREDICATE_SQL byte for byte), served by
#: the partial index ``claims_judge_rescue_idx`` (migration 0057): its rows ARE the rescues, so the count reads the
#: rescues and nothing else.
#: Built from the judge_rescue constants (review r1 NIT-1), so the reason and the predicate cannot drift from the writer.
_JUDGE_RESCUE_LIVE_SQL = text(
    "SELECT count(*) AS live, count(DISTINCT doc_id) AS docs,"
    f" count(*) FILTER (WHERE '{judge_rescue_mod.ADVISORY_REASON}' = ANY(advisory_reason)) AS reverted"
    f" FROM km.claims WHERE {judge_rescue_mod.RESCUE_PREDICATE_SQL}"
)
#: The newest per-document rescue row (resolve._commit), by ``audit_log_judge_rescue_idx`` (migration 0057).
_JUDGE_RESCUE_LAST_SQL = text(
    f"SELECT ts FROM km.audit_log WHERE action = '{judge_rescue_mod.AUDIT_ACTION}' ORDER BY id DESC LIMIT 1"
)


def support_judge_levers(toml: dict | None = None) -> tuple[str | None, str | None, str | None]:
    """``(support_judge, override, error)`` from the RAW toml (the stage reads km.toml, never the km.config overlay).
    An unreadable config or an invalid override is returned as ``error`` (the line then WARNs naming it)."""
    try:
        if toml is None:
            from km.common.config import load_config

            toml = load_config().toml
        ext = toml.get("extraction") if isinstance(toml, dict) else None
        ext = ext if isinstance(ext, dict) else {}
        # review r1 NIT-3: the judge module's own strict reader, not the whole extract stage
        from km.claims.support_judge import OWNER_OVERRIDE_KEY, owner_override

        return (
            str(ext.get("support_judge", "off")),
            owner_override(ext.get(OWNER_OVERRIDE_KEY)),
            None,
        )
    except Exception as exc:  # noqa: BLE001 — a status line names the problem, never raises
        return None, None, f"{type(exc).__name__}: {exc}"


def support_judge(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """OI-603 / owner ruling R-131-18 — the residual judge's standing and its rescues, on one line.

    The judge runs ON only under an OWNER OVERRIDE of its card refusal (its own TEST CARD did not pass:
    ``km.claims.support_judge.CARD_PASSED`` is False); that is exactly the state an operator must never have to
    discover, so it renders WARN, naming the ruling, whenever a judge mode other than off runs under it. Rescued claims
    are fully trusted by the ruling and are counted LIVE from their durable tag (``km.claims.support`` judge.acted),
    with the ones the audited revert already stamped advisory. A judge that is off with rescues still in the store
    WARNs too (the revert command is named). OK = off and nothing rescued, or a card-passed judge."""
    mode, override, err = support_judge_levers()
    row = conn.execute(_JUDGE_RESCUE_LIVE_SQL).mappings().one()
    live, docs, reverted = int(row["live"] or 0), int(row["docs"] or 0), int(row["reverted"] or 0)
    last = conn.execute(_JUDGE_RESCUE_LAST_SQL).scalar()
    value = {
        "mode": mode,
        "override": override,
        "rescued_live": live,
        "documents": docs,
        "reverted_advisory": reverted,
        "last_rescue": last,
        "config_error": err,
    }
    tail = (
        f"{_fmt(live)} rescued claim(s) live in {_fmt(docs)} document(s)"
        + (f", {_fmt(reverted)} reverted to advisory" if reverted else "")
        + (f" (last rescue {last})" if last is not None else "")
    )
    if err is not None:
        return WARN, f"judge levers unreadable ({err}); {tail}", value
    if mode is not None and mode != "off" and override is not None:
        return (
            WARN,
            f"{mode.upper()} under OWNER OVERRIDE {override} (its own card did NOT pass); {tail}",
            value,
        )
    if mode == "off" and live and reverted >= live:
        # review r1 MINOR-2: every rescue already carries the advisory revert — the act the line asks for is DONE
        return OK, f"off; every rescue reverted to advisory ({tail})", value
    if mode == "off" and live:
        return WARN, f"off; {tail} — revert with `km claims revert-judge-rescues`", value
    if mode == "off":
        return OK, "off (no rescued claims)", value
    return OK, f"{mode} (card passed); {tail}", value


# ------------------------------------------------------------------ OI-1231 the origin of a fact's cited line
#: Per LIVE document whose last whole-document extraction left a grounding record: the validator that decided it and its
#: ``support_anchor.*`` counters (``km.claims.extract.support_anchor_keys``; absent before support-v2.10).
_SUPPORT_ANCHOR_DOCS_SQL = text(
    "SELECT doc_id::text AS doc_id, left(sha256, 8) AS sha8,"
    " meta->'extract_grounding'->>'validator' AS validator,"
    " meta->'extract_grounding'->'support_anchor' AS anchors,"
    " meta->'extract_grounding'->'support_denial' AS denials"
    " FROM km.documents WHERE "
    + census_scope.live_doc_predicate()
    + " AND meta ? 'extract_grounding'"
    " ORDER BY doc_id"
)
#: The stored claims of the named documents, by ``claims_doc_idx`` (index only).
_SUPPORT_STALE_CLAIMS_SQL = text(
    "SELECT doc_id::text AS doc_id, count(*) AS n FROM km.claims"
    " WHERE doc_id = ANY(CAST(:ids AS uuid[])) GROUP BY doc_id"
)
#: The stale documents listed in ``value`` (the count is always exact).
SUPPORT_STALE_DOC_CAP = 500


def support_anchor(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """OI-1231 (owner R-147-136; F5) — where the stored facts' cited lines come from, and the documents the current rule
    has not reached. STATE (``hours`` is unused), six classes on one line:

    * ``displaced``: a filed line carries the claim and the anchor stands elsewhere for no reason the rule knows. ZERO by
      construction; WARN at one (a defect of the validator, or a rollback of it);
    * the shares of the kept claim records: off the filed line, the chunk's verdict on a line that lacks context, the
      judge off a filed line that carries the claim. Report-only: no threshold, no posture (R-146-46);
    * support-v2.15 (OI-1255): the denials with no word like "not" those runs kept as unconfirmed. Report-only;
    * the documents whose last whole-document extraction was decided by an OLDER validator (``rule_minor``, never a
      string compare), with their stored claims: they keep that rule's citations until they are removed and re-ingested.
      ``value["docs"]`` lists them. It is the population the rule has not reached, NOT the claims the rule would change.

    The counters are per extraction PASS record (three passes a document), of the last whole-document run; a partial or
    region re-extract's record is not read. It notifies only."""
    del hours
    from km.claims.support import VALIDATOR_VERSION, rule_minor

    deployed = rule_minor(VALIDATOR_VERSION) or 0
    pooled: dict[str, int] = {}
    read = newer = denials = 0
    stale: list[dict[str, Any]] = []
    for r in conn.execute(_SUPPORT_ANCHOR_DOCS_SQL).mappings():
        if isinstance(r["anchors"], dict) and r["anchors"]:
            read += 1
            for k, n in r["anchors"].items():
                pooled[str(k)] = pooled.get(str(k), 0) + int(n)
        kept_denials = r.get("denials")
        if isinstance(kept_denials, dict):
            denials += int(kept_denials.get("recovered") or 0)
        minor = rule_minor(r["validator"])
        if minor is None or minor < deployed:
            stale.append({"doc_id": r["doc_id"], "sha8": r["sha8"], "rule": r["validator"]})
        elif minor > deployed:
            newer += 1
    counts = {}
    if stale:
        ids = [d["doc_id"] for d in stale]
        counts = {
            r["doc_id"]: int(r["n"])
            for r in conn.execute(_SUPPORT_STALE_CLAIMS_SQL, {"ids": ids}).mappings()
        }
    for d in stale:
        d["claims"] = counts.get(d["doc_id"], 0)
    stale.sort(key=lambda d: (-d["claims"], d["doc_id"]))
    stale_claims = sum(d["claims"] for d in stale)
    kept = sum(
        pooled.get(k, 0)
        for k in ("filed", "search_off_filed", "judge_line", "sibling", "no_filed_unit")
    )
    displaced = pooled.get("displaced", 0)
    value: dict[str, Any] = {
        "validator": VALIDATOR_VERSION,
        "documents_read": read,
        "kept_records": kept,
        "anchors": dict(sorted(pooled.items())),
        "displaced": displaced,
        "unworded_denials": denials,
        "stale_documents": len(stale),
        "stale_claims": stale_claims,
        "newer_documents": newer,
        "docs": stale[:SUPPORT_STALE_DOC_CAP],
        "documents_truncated": len(stale) > SUPPORT_STALE_DOC_CAP,
        census_scope.SCOPE_KEY: census_scope.SCOPE_LIVE,
    }

    def share(key: str) -> str:
        return f"{_fmt(pooled.get(key, 0))} ({100 * pooled.get(key, 0) / kept:.2f} %)"

    if kept:
        head = (
            f"{_fmt(displaced)} displaced of {_fmt(kept)} kept records in {_fmt(read)} document(s); off the filed line "
            f"{share('search_off_filed')}, verdict of the passage {share('filed_chunk_verdict')}, judge off a filed line "
            f"that carries the fact {share('judge_off_filed')}"
            + (f", denials with no word like 'not' {_fmt(denials)}" if denials else "")
        )
    else:
        head = f"no document extracted under support-v2.{deployed} yet"
    tail = (
        f"; {_fmt(len(stale))} document(s), {_fmt(stale_claims)} claim(s), keep an OLDER rule's citations (listed in "
        "`km degradations --json`)"
        if stale
        else "; no document is on an older rule"
    )
    if newer:
        tail += f"; {_fmt(newer)} document(s) carry a NEWER rule than the one deployed (a rollback)"
    return (WARN if displaced else OK), head + tail, value


def disk_space(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """OI-792 — free disk space against a WARN and a FAIL threshold ABOVE the ``km status`` floor.

    State-shaped, and its home is the filesystem: one ``statvfs`` per device behind ``/``, the raw
    and derived trees, the backup staging directory, the Postgres data root and the directory the
    checkout and its worktrees sit in (:mod:`km.common.degradations.disk`). NO SQL
    — ``conn`` and ``hours`` are unused, the probe works with no database at all, and
    ``explain_specs`` declares an empty statement list for it.

    The posture returned here is the MEASURED level. The class is registered at tier ``warn``
    (design F-4), so ``_cap_tier`` clamps a FAIL to WARN on the rendered row: ``km status`` counts
    FAIL rows into its exit code, and that command's red line for disk stays the 30 GB floor.
    ``value["level"]`` keeps the measured level, which is what ``km health``'s roll-up reads
    (``km.health.checks.wraps.ROLLUP_ALERT_CLASSES``) — so the class's own alert row carries
    FAIL below the FAIL threshold.

    When NOTHING can be read the reading raises and the runner renders "probe FAILED — posture
    UNKNOWN" (never OK). Detect, record, notify — act never: nothing here frees space.
    """
    reading = disk_mod.read_disk()
    posture = {disk_mod.LEVEL_OK: OK, disk_mod.LEVEL_WARN: WARN, disk_mod.LEVEL_FAIL: FAIL}
    return posture[reading.level], reading.detail(), reading.value()


def decide_recorder(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """Session 143 lane s143-d3rec — the d3 recorders' queue, read from ``km.decide_records`` (DESIGN r1 §10).

    OFF (every recorder lever off): OK "off", NO query. ON: per site the open rows against the stated bound, the
    oldest pending age and the terminal counts; WARN when a site is not draining (oldest pending > 2 x max_age_s)
    or not recording (rows pending, none recorded over max_age_s: a paused or latched drainer). The body lives in
    :mod:`km.decide.status` (one owner of the reading); the statements are declared below."""
    from km.decide import status as decide_status

    return decide_status.probe(conn, hours)


def arrangement_identity(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """OI-975 — seq-capped aliases whose serve-arrangement entry has NO identity baseline (unread / incomplete).

    State-shaped; the home is the record file (:mod:`km.common.degradations.arrangement_identity`). NO SQL — ``conn``
    and ``hours`` are unused and ``explain_specs`` declares an empty statement list. WARN while any such alias exists
    (the dispatcher's cap staleness check is blind for it), OK otherwise (no record is OK and says so: the km.toml
    fallback has its own caps row and alert). A malformed or unreadable record raises: probe FAILED, posture
    UNKNOWN, never OK. Notifies only; it never restates, refuses or stops anything.
    """
    reading = arrangement_identity_mod.read_identities()
    return (WARN if reading.unread else OK), reading.detail(), reading.value()


def attribute_registry_budget(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """DESIGN-ATTRIBUTES r1 P0 (owner R-147-283 D2) — the attribute registry read BUDGET (:mod:`km.common.budgets`).

    State-shaped: the governing limit (the admin-editable km.config row, else km.toml), the newest ``budget.reading``
    rows the extract stage writes (one a document) and the administrator's newest acknowledgement. ``hours`` is
    unused (a budget has no window). WARN from 70 % of the limit; ``value["level"]`` is the MEASURED alert level
    ``km health``'s roll-up reads (warn at an unacknowledged step, ok otherwise; absent while nothing is measured),
    ``value["threshold_step"]`` the step it re-alerts on. Reads only; it never counts the registry."""
    from km.common import budgets

    posture, detail, value = budgets.probe(conn)
    return {"ok": OK, "warn": WARN}[posture], detail, value


def explain_specs(hours: int = DEFAULT_WINDOW_HOURS) -> dict[str, list[tuple[TextClause, dict]]]:
    """Every probe's SQL with representative params, keyed by probe function name.

    Consumed by the registration-time test that asserts (a) every probe-carrying class has an
    entry here, and (b) no probe plans a ``Seq Scan`` over the hot tables. Hand-maintained on
    purpose: the test fails the moment a probe grows a query this table does not know about.
    """
    h = {"h": int(hours)}
    return {
        "ask_degradations": [(record._RECENT_SQL, {"classes": list(_RETRIEVAL_CLASSES), **h})],
        # OI-437: the bounded fallback joins the cost gate for the same reason.
        "advisory_claims": [
            (_ADVISORY_CENSUS_SQL, {}),
            (_CLAIMS_ESTIMATE_SQL, {}),
            (_ADVISORY_BOUNDED_SQL, {"lim": _ADVISORY_BOUNDED_N}),
        ],
        # Two statements since OI-182/OI-192: the counts row and the instrument census. Both
        # are declared so the cost gate cannot be slipped past by adding a query to a probe.
        "strata_gates": [
            # The counts row now carries OI-375's `stale` FILTER, so it needs the
            # `extractor_version` bind — declared with the SAME dict the probe passes, or the
            # cost gate fails on a missing bind (the review-M2 rule, one field over).
            (_STRATA_GATES_SQL, _version_params()),
            (_STRATA_TRUST_SQL, {}),
            # OI-339's carrier read — the same 44-row table, filtered, never aggregated in SQL
            # (the reduction is `km.claims.strata.governing_rows`, so there is one rule).
            (strata_mod._CENSUS_SQL, _version_params()),
            # R-143-76 (lane s143-trustrule): the ruling census' row read — the same table, one
            # language filter, grouped over tens of rows.
            (strata_mod._RULING_ROWS_SQL, {"langs": []}),
        ],
        "extraction_degrades": [(_EXTRACTION_SQL, h)],
        "claim_stage_failed": [(_CLAIM_STAGE_FAILED_SQL, {})],
        # W1-7 / OI-1132: both statements, with the binds the probe passes.
        "fa_script_boundary": [
            (_FA_SB_EVENTS_SQL, {"cls": FA_SCRIPT_BOUNDARY_CLASS, **h}),
            (
                _FA_SB_CONTRACT_SQL,
                {
                    "cls": FA_SCRIPT_BOUNDARY_CLASS,
                    "cap": FA_SCRIPT_BOUNDARY_DOC_CAP,
                    "rule": FA_SCRIPT_BOUNDARY_RULE,
                    "reasons": list(FA_SCRIPT_BOUNDARY_REASONS),
                },
            ),
        ],
        # OI-980 (R-145-35): both statements — the per-side counts and the bounded live-document listing.
        "extract_loss_regions": [
            (_EXTRACT_LOSS_COUNTS_SQL, {"code": EXTRACT_LOSS_REGION_CODE}),
            (
                _EXTRACT_LOSS_DOCS_SQL,
                {
                    "code": EXTRACT_LOSS_REGION_CODE,
                    "cls": EXTRACT_LOSS_LEDGER_CLASS,
                    "lim": EXTRACT_LOSS_DOC_CAP,
                },
            ),
        ],
        # OI-1230: the shared per-side counts under its own code, and the bounded id listing.
        "digit_map_regions": [
            (_EXTRACT_LOSS_COUNTS_SQL, {"code": DIGIT_MAP_REGION_CODE}),
            (_DIGIT_MAP_DOCS_SQL, {"code": DIGIT_MAP_REGION_CODE, "lim": EXTRACT_LOSS_DOC_CAP}),
        ],
        "contradict_guards": [(_CONTRADICT_RUN_SQL, {})],
        "si_write_norm": [(_SI_WRITE_NORM_SQL, {"k": WRITE_NORM_WINDOW})],
        # R-131-18: both statements read their own partial index (migration 0057).
        "support_judge": [(_JUDGE_RESCUE_LIVE_SQL, {}), (_JUDGE_RESCUE_LAST_SQL, {})],
        "support_anchor": [
            (_SUPPORT_ANCHOR_DOCS_SQL, {}),
            (
                _SUPPORT_STALE_CLAIMS_SQL,
                {"ids": ["00000000-0000-0000-0000-000000000000"]},
            ),
        ],
        "polarity_write_norm": [(_POLARITY_WRITE_NORM_SQL, {"k": WRITE_NORM_WINDOW})],
        "class_example_hold": [(_CLASS_EXAMPLE_HOLD_SQL, {"win": _CEH_WINDOW})],
        "advisory_gate_flips": [
            (record._RECENT_SQL, {"classes": ["claims.advisory_sweep_flip"], **h})
        ],
        "chunk_oversized": [(record._RECENT_SQL, {"classes": ["ingest.chunk_oversized"], **h})],
        "figure_text_unparsed": [
            (record._RECENT_SQL, {"classes": ["ingest.figure_text_unparsed"], **h})
        ],
        "figure_text_scaffold_only": [
            (record._RECENT_SQL, {"classes": ["ingest.figure_text_scaffold_only"], **h})
        ],
        "figure_text_searchable_only": [
            (record._RECENT_SQL, {"classes": ["ingest.figure_text_searchable_only"], **h})
        ],
        "figure_text_furniture_only": [
            (record._RECENT_SQL, {"classes": ["ingest.figure_text_furniture_only"], **h})
        ],
        "figure_text_analyzer_withheld": [
            (record._RECENT_SQL, {"classes": ["ingest.figure_text_analyzer_withheld"], **h})
        ],
        "hybrid_dots_absent": [
            (record._RECENT_SQL, {"classes": ["ingest.hybrid_dots_absent"], **h})
        ],
        # OI-313 row 1: BOTH statements are declared — the ledger read and the bounded carrier
        # read — or the cost gate goes blind to half of what the probe runs.
        "ocr_conf_census": [
            (record._RECENT_SQL, {"classes": ["ingest.ocr_conf_census"], **h}),
            (_OCR_CONF_CENSUS_SQL, {"lim": _OCR_CONF_CENSUS_DOC_CAP}),
            (_OCR_CONF_EXCLUDED_SQL, {}),
        ],
        "instrumented_events": [
            (record._RECENT_SQL, {"classes": list(_INSTRUMENTED_EVENT_CLASSES), **h})
        ],
        "review_auto_closures": [(_REVIEW_ITEMS_SQL, {})],
        # OI-437: BOTH statements are declared — the exact read and the bounded fallback — or
        # the cost gate goes blind to the query the probe actually runs when the first is
        # cancelled. The marker is inlined, so neither takes a bind.
        "projection_truncation": [
            (_PROJECTION_TRUNCATION_SQL, {}),
            (_PROJECTION_BOUNDED_SQL, {"lim": _PROJECTION_BOUNDED_PAGES}),
        ],
        "regen_skips": [(_REGEN_SKIP_SQL, h)],
        "flagged_answers": [(_FLAGGED_ANSWERS_SQL, h)],
        # OI-792: declared, and EMPTY on purpose — the probe reads the filesystem (statvfs) and
        # runs no statement, so there is nothing to plan. Named here so the coverage test still
        # proves every probe was looked at.
        "disk_space": [],
        # Session 143 lane s143-d3rec: every statement of the d3 recorders' probe (index-backed; migration 0074).
        "decide_recorder": _decide_recorder_specs(),
        # OI-975: declared EMPTY on purpose, like disk_space — the probe reads the serve-arrangement record file.
        "arrangement_identity": [],
        # DESIGN-ATTRIBUTES r1 P0: the budget's three reads (a primary key, two partial indexes of migration 0097).
        "attribute_registry_budget": _attribute_registry_budget_specs(),
    }


def _attribute_registry_budget_specs() -> list[tuple[TextClause, dict]]:
    from km.common import budgets

    b = {"b": budgets.REGISTRY_READ.id}
    return [
        (budgets._LIMIT_ROW_SQL, {"k": budgets.REGISTRY_READ.id}),
        (budgets._READINGS_SQL, {**b, "n": budgets.RATE_WINDOW + 1}),
        (budgets._ACK_SQL, b),
    ]


def run_probe(
    conn: Any,
    cls: DegradationClass,
    hours: int = DEFAULT_WINDOW_HOURS,
    *,
    snapshot_timeout_ms: int | None = None,
) -> ProbeResult:
    """Run one probe inside its own savepoint, under its own timeout. Never raises.

    The savepoint is doing three jobs at once: it scopes ``SET LOCAL`` so the timeout and
    ``work_mem`` cannot leak into the caller's session, it isolates a probe failure so the rest
    of the section still renders, and it guarantees the probe leaves no trace even if a future
    probe is written carelessly enough to attempt a write.

    ``snapshot_timeout_ms`` (OI-721): run under the SNAPSHOT ENVELOPE — every hard stop is
    ``max(stated, envelope)`` and a read past the status budget is reported
    (``over_status_budget``), never refused. ``None`` (``km status``) is the status reading.
    """
    # A non-positive envelope (Postgres reads statement_timeout 0 as "no limit") is NOT an
    # unbounded probe: it falls back to the status budgets — the conservative direction, and
    # this function never raises.
    if snapshot_timeout_ms is not None and int(snapshot_timeout_ms) > 0:
        token = _SNAPSHOT_TIMEOUT_MS.set(int(snapshot_timeout_ms))
        try:
            return _run_probe(conn, cls, hours)
        finally:
            _SNAPSHOT_TIMEOUT_MS.reset(token)
    return _run_probe(conn, cls, hours)


def _run_probe(conn: Any, cls: DegradationClass, hours: int) -> ProbeResult:
    label = cls.label or cls.id
    status_timeout = registry.timeout_ms_for(cls)
    timeout = effective_timeout_ms(status_timeout)
    sp = None
    started = time.monotonic()

    def _elapsed() -> float:
        return round((time.monotonic() - started) * 1000.0, 3)

    try:
        fn = registry.probe_fn(cls)
        sp = conn.begin_nested()
        # Bound BOTH dimensions of the OI-201 hazard: wall clock and memory. The hard stop is
        # the class's STATED `timeout_ms` (OI-437), defaulting to 2× the declared budget — a
        # probe at 2× its budget is broken, not slow.
        conn.execute(text(f"SET LOCAL statement_timeout = {int(timeout)}"))
        conn.execute(text(f"SET LOCAL work_mem = '{PROBE_WORK_MEM}'"))
        posture, detail, value = fn(conn, hours)
        return ProbeResult(
            cls,
            label,
            _cap_tier(cls, posture),
            detail,
            value,
            probe_ok=True,
            elapsed_ms=_elapsed(),
            status_timeout_ms=status_timeout,
            envelope_ms=_SNAPSHOT_TIMEOUT_MS.get(),
        )
    except Exception as exc:  # noqa: BLE001 — status must never crash
        # §5.2 rule 3 / §2.8 meta.probe_failed: unknown posture is WARN and says so. NEVER OK.
        #
        # OI-437: a CANCELLED statement is named as such. "probe FAILED — posture UNKNOWN:
        # (psycopg.errors.QueryCanceled)" reads as "this probe is broken" for an event that is
        # "the database was busy and this probe has no bounded reading left to give", and the
        # two take different operator actions. A probe that HAS a bounded reading never reaches
        # here — it returns a named lower bound instead.
        if is_statement_timeout(exc):
            logger.warning(
                "degradation probe %s TIMED OUT after %d ms (swallowed): %s", cls.id, timeout, exc
            )
            return ProbeResult(
                cls,
                label,
                WARN,
                f"probe TIMEOUT after {timeout / 1000:.2f} s (lower bound unavailable) — OI-437",
                {"probe_timeout_ms": timeout},
                probe_ok=False,
                elapsed_ms=_elapsed(),
                status_timeout_ms=status_timeout,
                envelope_ms=_SNAPSHOT_TIMEOUT_MS.get(),
            )
        logger.warning("degradation probe %s failed (swallowed): %s", cls.id, exc)
        return ProbeResult(
            cls,
            label,
            WARN,
            f"probe FAILED — posture UNKNOWN: {str(exc).splitlines()[0]}",
            {},
            probe_ok=False,
            elapsed_ms=_elapsed(),
            status_timeout_ms=status_timeout,
            envelope_ms=_SNAPSHOT_TIMEOUT_MS.get(),
        )
    finally:
        if sp is not None:
            try:
                sp.rollback()
            except Exception:  # noqa: BLE001 — a dead savepoint is already reported above
                pass


def run_section(
    conn: Any, hours: int = DEFAULT_WINDOW_HOURS, *, snapshot_timeout_ms: int | None = None
) -> list[ProbeResult]:
    """Run every probe in the catalog, in catalog order. Never raises.

    ``snapshot_timeout_ms``: see :func:`run_probe` (OI-721) — ``km health`` passes its own
    ``[health].statement_timeout``; ``km status`` passes nothing and reads under its budgets."""
    return [
        run_probe(conn, cls, hours, snapshot_timeout_ms=snapshot_timeout_ms)
        for cls in registry.probed_classes()
    ]


# ========================================================================================
# OI-956 / OI-1079 (R-142-295, session 145 lane s145-healthdisp): a SHARED EVENT LINE read per
# class. Display and alert keying only — the line's own posture (km status, its exit code) is
# never changed here.
# ========================================================================================


@dataclass(frozen=True)
class ClassReading:
    """One class's OWN reading on a shared event line: its posture, detail and ledger summary."""

    posture: str
    detail: str
    value: dict[str, Any]


def _instrumented_class_posture(cls_id: str, row: dict[str, Any]) -> str:
    """The instrumented-events line's rule (:func:`instrumented_events`), applied to ONE class's rows."""
    del cls_id  # the rule is the worst occurrence severity, whoever wrote it
    return {"fail": FAIL, "warn": WARN, "info": OK}.get(str(row.get("worst_severity")), WARN)


def _ask_class_posture(cls_id: str, row: dict[str, Any]) -> str:
    """The ask-degradations line's rule (:func:`ask_degradations`), applied to ONE class that fired."""
    del row  # presence in `by_class` is the rule's whole input ("fired on a live subject")
    if cls_id == "retrieval.phase_mismatch":
        return FAIL
    return OK if getattr(registry.CATALOG.get(cls_id), "tier", "warn") == "info" else WARN


#: Probe name -> the per-class form of THAT probe's posture rule. Only EVENT lines whose value is
#: :func:`record.recent`'s summary (per-class ``by_class``) are here: a state-shaped shared line
#: has no per-class evidence, and splitting it would invent postures the probe never computed.
#: ⚠ A rule here MUST mirror its probe's line rule; `class_postures`' conservation guard refuses a
#: split whose worst class disagrees with the line, so a drifted rule degrades to the shared reading
#: (logged and carried), never to a quieter one.
CLASS_POSTURE_RULES: dict[str, Callable[[str, dict[str, Any]], str]] = {
    "instrumented_events": _instrumented_class_posture,
    "ask_degradations": _ask_class_posture,
}

_POSTURE_RANK = {OK: 0, WARN: 1, FAIL: 2}


def _class_detail_text(
    cls_id: str,
    row: dict[str, Any] | None,
    hours: int,
    *,
    line_dropped: int,
    excluded: int,
    severity_tags: bool,
) -> str:
    """One class's own detail on a split line (the line's detail stays whole on the row's ``line``)."""
    if not row:
        detail = f"none in {hours} h"
        if line_dropped:
            # The line's window lost writes: "none" is a lower bound for every member, this one too.
            detail += f"; ⚠ {line_dropped} ledger write(s) LOST on this line — count is incomplete"
        return detail + census_scope.excluded_clause(excluded, "occurrence(s)")
    detail = f"≥{int(row.get('n') or 0)} in {hours} h; last {row.get('last_ts')}"
    if severity_tags and row.get("worst_severity") == "info":
        # only where the line's rule reads severity (instrumented events); the instrumented line's own label for the boot check's info row (_instrumented_part)
        detail += " (baseline or host reboot)" if cls_id == "ops.cluster_oom" else " (info)"
    if int(row.get("dropped") or 0):
        detail += f"; ⚠ {int(row['dropped'])} ledger write(s) LOST — count is incomplete"
    return detail + census_scope.excluded_clause(excluded, "occurrence(s)")


def class_postures(
    res: ProbeResult, hours: int
) -> tuple[dict[str, ClassReading] | None, str | None]:
    """Split one shared EVENT line into per-class readings (OI-956 / OI-1079, R-142-295).

    Returns ``(readings, None)`` when the line is split; ``(None, None)`` when the line is not
    splittable (no rule for its probe, or the probe did not run — a failed probe stays ONE warn
    reading for the whole line, as before); ``(None, reason)`` when a rule exists but the split was
    REFUSED. The refusal is the conservation guard: the split is used only when the worst per-class
    posture EQUALS the line's posture, so the classes of a line never read better (or worse), taken
    together, than the line does on ``km status``. On a refusal the caller keeps the shared posture
    and must carry the reason (it is logged here too) — a silent fallback would hide the mislabel
    this function exists to remove.

    A class's posture is its OWN rows' reading under the line's rule, clamped by the LINE's tier
    ceiling (:func:`_cap_tier` on the owning class — exactly the clamp the line got); a class with
    no live row in the window reads ok. ⚠ So a class's posture can EXCEED its own registered tier
    (an info-tier member with a warn row reads warn; a warn-tier member with a fail row reads fail):
    that is required for no-weakening — it is what the shared line already showed — and it means
    ``tier`` is a member's own ceiling only when it is not on a split line (review m2).

    The guard is an AGGREGATE check: it cannot see a rule that under-reads one member while another
    carries the line's worst. That property rests on the rules mirroring their probes, pinned by
    ``test_oi956_line_split.py`` (every member alone in the window at every severity, review m1).
    """
    rule = CLASS_POSTURE_RULES.get(res.cls.probe or "")
    if rule is None or not res.probe_ok:
        return None, None
    value = res.value or {}
    by = value.get("by_class")
    if not isinstance(by, dict):
        reason = "the probe value carries no per-class by_class"
        logger.warning("degradation line %s not split: %s", res.cls.id, reason)
        return None, reason
    members = res.classes
    stray = sorted(set(by) - set(members))
    if stray:
        reason = f"ledger rows for classes not on the line: {', '.join(stray)}"
        logger.warning("degradation line %s not split: %s", res.cls.id, reason)
        return None, reason
    line_dropped = int(value.get("dropped") or 0)
    excluded_by = value.get("excluded_by_class") or {}
    readings: dict[str, ClassReading] = {}
    for cid in members:
        row = by.get(cid)
        readings[cid] = ClassReading(
            _cap_tier(res.cls, rule(cid, row)) if row else OK,
            _class_detail_text(
                cid,
                row,
                hours,
                line_dropped=line_dropped,
                excluded=int(excluded_by.get(cid) or 0),
                severity_tags=res.cls.probe == "instrumented_events",
            ),
            dict(row) if row else {},
        )
    worst = max((r.posture for r in readings.values()), key=lambda p: _POSTURE_RANK.get(p, 1))
    if worst != res.posture:
        reason = f"worst per-class posture {worst} != line posture {res.posture}"
        logger.warning("degradation line %s not split: %s", res.cls.id, reason)
        return None, reason
    return readings, None


def _decide_recorder_specs() -> list[tuple[TextClause, dict]]:
    from km.decide import status as decide_status

    return list(decide_status.EXPLAIN_SPECS)
