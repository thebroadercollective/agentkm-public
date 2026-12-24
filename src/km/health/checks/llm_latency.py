"""E7 / OI-363 (W8-3 lane L) — the gateway latency reading, partitioned by CALLER. REPORT-ONLY.

WHAT WENT WRONG, AND WHY THIS CHECK CANNOT BE A GATE
====================================================
E-final's §F I8 arm read ``extract_p50_ms`` per MODEL, with no caller partition and no minimum n.
A legitimately fast workload sharing an alias therefore read as a cache-replay STOP: 226
adjudication records at p50 337 ms on ``km-extract-2`` against 787 extract records at p50 342 ms on
``km-extract-1``, the latter masked by the drain's 143,529 samples. Nothing was acted on, but the
arm was recorded as workload-blind.

**This check is REPORT-ONLY, and the reason is a construct-validity one, not a scheduling one**
(D-IMPL-278 decision 1; the lane plan §2.10 states it in the same terms):

* (a) what it is MEANT to move on: cache replay versus real extraction;
* (b) what ELSE moves it: workload mix, prompt length, the serve, batch size, and
  alias-versus-engine attribution — which is precisely the finding that invalidated the original;
* (c) its ceiling/floor under the arms' REAL emissions: **NOT COMPUTED**;
* (d) evidence that it separates a known-better from a known-worse case: **NONE**.

With (c) and (d) absent it carries no bar and no verdict. It emits ``OK`` or ``UNKNOWN`` and
nothing else — never WARN, never FAIL — it attaches to no ``km.strata_gates`` row, and it registers
no trust-ladder instrument. A diagnostic is not a gate.

COST
====
This check reads FILES, not the database, so it sits outside `statement_timeout` and outside the
OI-201 query-cost argument entirely. It is bounded instead by :data:`WINDOW_DAYS` — the ledger's
day directories are its own coarse index — and by the fact that it parses records rather than
holding them. On a campaign-scale tree (~460 B/record) a 2-day window is the difference between
tens of MB and the whole tree.

THE PARTITION RULE
==================
``stage`` comes from ``KM_WORKER_INSTANCE`` (``gateway_ledger._instance_fields``), which only the
45 systemd workers set. CLI probes, ``km-eval`` drivers and campaign runs therefore carry
``stage = None`` and land in the ``unknown`` bucket, where the min-n floor keeps them from being
read as a stage's population. That is the intended behaviour, not a gap: tagging those callers with
``purpose()`` was OI-363's remaining half; since session 106 (lane dispobs) the in-tree ones carry
``LLMClient(purpose=...)`` and census under ``purpose:<tag>``, still outside every worker stage.
"""

from __future__ import annotations

import datetime as _dt
from typing import Any

from km.common import gateway_ledger
from km.health.context import HealthContext
from km.health.types import OK, UNKNOWN, CheckResult

PLANE = "llm"
CHECK_IDS = ("llm.request_latency",)

#: Below this many samples a (model, stage) cell reads UNKNOWN rather than a number. The original
#: arm had NO minimum at all, which is how 226 records became a STOP.
MIN_N = 50

#: Days of ledger read. Bounded because the tree is ~460 B/record and campaign-scale.
WINDOW_DAYS = 2

#: The stages whose latency I8 is actually about. Others are reported but never headline.
EXTRACTION_STAGES = ("extract", "ocr")


def check_llm_latency(ctx: HealthContext) -> list[CheckResult]:
    """One report-only reading of (model, stage) p50 over the recent gateway ledger."""
    root = gateway_ledger.ledger_dir()
    today = _dt.datetime.now(tz=_dt.UTC).date()
    since = (today - _dt.timedelta(days=WINDOW_DAYS - 1)).isoformat()
    evidence = (
        f"km.common.gateway_ledger.census over {root} (days {since}..{today.isoformat()}); "
        f"report-only, min_n={MIN_N}"
    )

    if not root.exists():
        return [
            CheckResult(
                check_id="llm.request_latency",
                plane=PLANE,
                status=UNKNOWN,
                measured={"reason": "no ledger tree on this host", "root": str(root)},
                evidence=evidence,
                detail=(
                    "report-only diagnostic; not a gate — no gateway-ledger tree on this host "
                    "(the ledger is per-host and per-process)"
                ),
            )
        ]

    census = gateway_ledger.census(gateway_ledger.read(root, since=since, until=today.isoformat()))
    partitioned = census.get("latency_by_model_stage") or {}

    cells: dict[str, dict[str, Any]] = {}
    for model, stages in partitioned.items():
        for stage, stats in stages.items():
            key = f"{model}/{stage}"
            cells[key] = {
                "n": stats["n"],
                "p50_ms": stats["p50_ms"] if stats["n"] >= MIN_N else None,
                "under_min_n": stats["n"] < MIN_N,
            }

    powered = {k: v for k, v in cells.items() if not v["under_min_n"]}
    headline = {k: v for k, v in powered.items() if k.rsplit("/", 1)[-1] in EXTRACTION_STAGES}

    measured = {
        "cells": cells,
        "n_cells": len(cells),
        "n_powered": len(powered),
        "extraction_cells": headline,
        "min_n": MIN_N,
        "window_days": WINDOW_DAYS,
        "complete": census.get("complete", True),
        "report_only": True,
    }

    if not headline:
        return [
            CheckResult(
                check_id="llm.request_latency",
                plane=PLANE,
                status=UNKNOWN,
                measured=measured,
                evidence=evidence,
                detail=(
                    "report-only diagnostic; not a gate — no extraction-stage cell reached "
                    f"min_n={MIN_N} in the last {WINDOW_DAYS} day(s)"
                ),
            )
        ]

    parts = ", ".join(
        f"{k} p50 {v['p50_ms']:,.0f} ms (n={v['n']})" for k, v in sorted(headline.items())
    )
    detail = f"report-only diagnostic; not a gate — {parts}"
    if not census.get("complete", True):
        detail += "; ⚠ the ledger dropped records, so every n is a LOWER BOUND"
    return [
        CheckResult(
            check_id="llm.request_latency",
            plane=PLANE,
            status=OK,
            measured=measured,
            evidence=evidence,
            detail=detail,
        )
    ]
