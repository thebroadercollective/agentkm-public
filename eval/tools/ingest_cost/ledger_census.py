"""Census C — the per-stage, per-ENGINE model-request census from the gateway ledger.

Built on :func:`km.common.gateway_ledger.read` and :func:`~km.common.gateway_ledger.census`,
which are **imported, never forked** — ``src/km/common/gateway_ledger.py`` is lane L's file under
the W8-3 charter §6, and a second implementation of the reader would be free to drift from the
numbers ``km gateway-census`` prints.

What lane P adds on top is the reading the cost model needs and the OI-179 census does not carry:
a ``(stage × upstream["x-km-endpoint"])`` table. It matters because E-final's two extract engines
were **asymmetrically loaded** — ``regen_pages`` and ``contradict`` both call the LLM under the
single ``[extraction].endpoint`` (``synth/entity_page.py``, ``topic_page.py``, ``revision.py``,
``contradict._make_rationale``) rather than through the dispatcher's free placement, so gpu-a's
engine carried extract **plus** all page rendering **plus** all rationales while gpu-b carried
extract only. Every ceiling in ``CANDIDATES.md`` therefore states its per-engine share, and the
imbalance itself is a priced candidate (C8).

Three construct facts are printed with the census, because they bound every number in it:

* the summed ``dropped_since_last`` comes FIRST — a ledger that dropped records yields LOWER
  BOUNDS, never measurements (the reader's obligation, design §3.5 / OI-29);
* records with no ``stage`` land in an explicit ``(unattributed)`` bucket and are never
  redistributed;
* the source is the LIVE rolling directory shared with later sessions, so the lane freezes this
  DERIVED census plus a sha'd file list, never the raw JSONL.

⚠ The ledger's ``attempt`` is **0-based** (``attempt: 0, attempts_total: 3``) while
``km.jobs.attempts`` is 1-based. Both conventions are stated wherever a retry count appears.

⚠⚠ **``latency_ms`` starts BEFORE ``/acquire``** — ``km.common.llm._post`` takes
``started = time.monotonic()`` on the line above ``self._acquire_slot(model)`` — so it carries the
DISPATCHER ADMISSION WAIT as well as transit and decode. Two consequences this module prints in
its own output rather than letting a reader assume otherwise:

* ``request_seconds`` is **client-outstanding** seconds: an UPPER BOUND on engine occupancy, never
  a measurement of it;
* the interval-overlap concurrency is **client-outstanding requests per engine**, which is why it
  reads far above the per-engine admission cap (8 during E-final; the 12 now in ``km.toml`` was set
  by S89-R1 and loads at the next dispatcher restart). A reading above the cap is NOT evidence that
  admission failed.
"""

from __future__ import annotations

import datetime as _dt
from collections import defaultdict
from collections.abc import Iterable, Iterator
from typing import Any

UNATTRIBUTED = "(unattributed)"


def stage_of(rec: dict[str, Any]) -> str:
    """The record's stage, with ``purpose`` as the documented fallback and no guessing."""
    stage = rec.get("stage") or rec.get("purpose")
    return str(stage) if stage else UNATTRIBUTED


def engine_of(rec: dict[str, Any]) -> str:
    """The ENGINE the gateway actually used, from ``x-km-endpoint``; never the alias we asked for."""
    up = rec.get("upstream") or {}
    return str(up.get("x-km-endpoint") or rec.get("model") or "unknown")


def _percentiles(values: list[float]) -> dict[str, float]:
    if not values:
        return {"n": 0, "p50_ms": 0.0, "p90_ms": 0.0, "p99_ms": 0.0, "max_ms": 0.0}
    values.sort()

    def at(q: float) -> float:
        return values[min(len(values) - 1, int(len(values) * q))]

    return {
        "n": len(values),
        "p50_ms": at(0.5),
        "p90_ms": at(0.9),
        "p99_ms": at(0.99),
        "max_ms": values[-1],
    }


def aggregate(records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """The lane-P aggregation. Pure: it consumes an iterable of ledger records and returns dicts."""
    by_stage_engine: dict[tuple[str, str], dict[str, Any]] = {}
    by_stage: dict[str, dict[str, Any]] = {}
    by_route: dict[tuple[str, str, str], int] = defaultdict(int)
    latencies: dict[tuple[str, str], list[float]] = defaultdict(list)
    dropped = 0
    n = 0
    first_ts: str | None = None
    last_ts: str | None = None

    for rec in records:
        n += 1
        dropped += int(rec.get("dropped_since_last") or 0)
        ts = str(rec.get("ts") or "")
        if ts:
            first_ts = ts if first_ts is None or ts < first_ts else first_ts
            last_ts = ts if last_ts is None or ts > last_ts else last_ts
        stage, engine = stage_of(rec), engine_of(rec)
        key = (stage, engine)
        slot = by_stage_engine.setdefault(
            key,
            {
                "stage": stage,
                "engine": engine,
                "requests": 0,
                "final": 0,
                "retry_records": 0,
                "errors": 0,
                "req_bytes": 0,
                "resp_bytes": 0,
                "outcomes": defaultdict(int),
            },
        )
        if rec.get("outcome") == "replayed":
            # OI-1323 (b): a journaled answer replayed — SAVED work, no request: counted apart, never a request,
            # an error, bytes or latency
            slot["outcomes"]["replayed"] += 1
            continue
        slot["requests"] += 1
        slot["final"] += 1 if rec.get("final") else 0
        # NOTE the 0-based convention: `attempt > 0` is a RETRY record in the ledger.
        slot["retry_records"] += 1 if int(rec.get("attempt") or 0) > 0 else 0
        outcome = str(rec.get("outcome") or "unknown")
        status = rec.get("status")
        okey = f"status_{status}" if outcome == "status" and status is not None else outcome
        slot["outcomes"][okey] += 1
        if outcome not in ("ok",):
            slot["errors"] += 1
        slot["req_bytes"] += int(rec.get("req_bytes") or 0)
        slot["resp_bytes"] += int(rec.get("resp_bytes") or 0)
        by_route[(stage, engine, str(rec.get("route") or "?"))] += 1
        lat = rec.get("latency_ms")
        if isinstance(lat, int | float):
            latencies[key].append(float(lat))

    rows = []
    for key, slot in sorted(by_stage_engine.items()):
        row = {**slot, "outcomes": dict(slot["outcomes"]), "latency": _percentiles(latencies[key])}
        # CLIENT-OUTSTANDING seconds: latency_ms starts before /acquire, so this is an UPPER
        # bound on engine occupancy, and the C8 imbalance term inherits that caveat.
        row["request_seconds"] = round(sum(latencies[key]) / 1000.0, 3)
        rows.append(row)
        agg = by_stage.setdefault(
            slot["stage"],
            {"stage": slot["stage"], "requests": 0, "request_seconds": 0.0, "engines": {}},
        )
        agg["requests"] += slot["requests"]
        agg["request_seconds"] += row["request_seconds"]
        agg["engines"][slot["engine"]] = slot["requests"]

    engine_totals: dict[str, dict[str, float]] = defaultdict(
        lambda: {"requests": 0.0, "request_seconds": 0.0}
    )
    for row in rows:
        engine_totals[row["engine"]]["requests"] += row["requests"]
        engine_totals[row["engine"]]["request_seconds"] += row["request_seconds"]

    return {
        "n_records": n,
        "dropped_since_last_total": dropped,
        "complete": dropped == 0,
        "window": {"first_ts": first_ts, "last_ts": last_ts},
        "by_stage_engine": rows,
        "by_stage": sorted(by_stage.values(), key=lambda r: -r["request_seconds"]),
        "by_engine": {k: dict(v) for k, v in sorted(engine_totals.items())},
        "by_route": [
            {"stage": s, "engine": e, "route": r, "requests": c}
            for (s, e, r), c in sorted(by_route.items())
        ],
        "unattributed_records": sum(r["requests"] for r in rows if r["stage"] == UNATTRIBUTED),
        "metric_semantics": {
            "request_seconds": (
                "CLIENT-OUTSTANDING seconds (latency_ms starts BEFORE /acquire in "
                "km.common.llm._post): admission wait + transit + decode — an UPPER BOUND on "
                "engine occupancy, never a measurement of it"
            ),
            "retry_records": "ledger records with attempt > 0; the ledger's attempt is 0-BASED",
            "in_flight": (
                "client-outstanding requests per engine, NOT engine concurrency — a reading above "
                "the per-engine admission cap is not evidence that admission failed"
            ),
        },
    }


def _minute(ts: str) -> str:
    return ts[:16]


def concurrency_by_minute(records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """In-flight concurrency per engine per minute, by OVERLAPPING request intervals.

    The primary line counts overlaps of ``[ts - latency_ms, ts]``. A distinct-``pid`` count is
    given as a SECOND, labelled line because it undercounts extract by up to 16× — one extract
    worker process fans a document's batches over sixteen threads on one client.
    """
    spans: dict[str, list[tuple[float, float]]] = defaultdict(list)
    pids: dict[tuple[str, str], set[int]] = defaultdict(set)
    for rec in records:
        ts = str(rec.get("ts") or "")
        if not ts:
            continue
        engine = engine_of(rec)
        end = rec.get("epoch")
        if not isinstance(end, int | float):
            try:
                end = _dt.datetime.fromisoformat(ts).timestamp()
            except ValueError:
                continue
        lat = float(rec.get("latency_ms") or 0.0) / 1000.0
        spans[engine].append((float(end) - lat, float(end)))
        pid = rec.get("pid")
        if isinstance(pid, int):
            pids[(engine, _minute(ts))].add(pid)

    out: dict[str, Any] = {"by_engine": {}, "method": "interval-overlap on [ts-latency_ms, ts]"}
    for engine, items in sorted(spans.items()):
        events: list[tuple[float, int]] = []
        for start, end in items:
            events.append((start, 1))
            events.append((end, -1))
        events.sort()
        cur = peak = 0
        area = 0.0
        prev = events[0][0] if events else 0.0
        for at, delta in events:
            area += cur * (at - prev)
            prev = at
            cur += delta
            peak = max(peak, cur)
        span_s = (events[-1][0] - events[0][0]) if events else 0.0
        out["by_engine"][engine] = {
            "peak_in_flight": peak,
            "mean_in_flight": round(area / span_s, 3) if span_s else 0.0,
            "window_s": round(span_s, 1),
            "request_seconds": round(sum(e - s for s, e in items), 1),
            "distinct_pid_peak_per_minute": max(
                (len(v) for (eng, _m), v in pids.items() if eng == engine), default=0
            ),
        }
    return out


def imbalance(
    by_engine: dict[str, dict[str, float]],
    engines: tuple[str, str],
    *,
    by_stage_engine: list[dict[str, Any]] | None = None,
    engine_cap: int = 8,
    drain_wall_s: float = 0.0,
    balanced_stage: str = "extract",
) -> dict[str, Any]:
    """The C8 term, read TWO ways — because the pre-registered way measures the wrong thing.

    **Outstanding-seconds** (the pre-registered form) compares each engine's total
    client-outstanding time. ⚠ It is close to useless here and the output says so: extract has FREE
    PLACEMENT across both engines and its outstanding time is dominated by admission wait (mean
    in-flight ~51 against a cap of 8), so the dispatcher drives the two totals together **whatever
    else each engine is doing**. A 2.4 % gap is the signature of a balancing dispatcher, not
    evidence of balanced load.

    **Slot-seconds** is the reading. The non-`extract` classes on the loaded engine are SHORT (p90
    ≈ 4 s), so for them outstanding ≈ admitted and their request-seconds are engine slot-seconds.
    Divided by that engine's slot capacity (``cap × drain_wall_s``) they say what share of one
    engine's capacity the unbalanced traffic occupied — and perfect balancing moves half of it.
    """
    a, b = engines
    sa = float((by_engine.get(a) or {}).get("request_seconds") or 0.0)
    sb = float((by_engine.get(b) or {}).get("request_seconds") or 0.0)
    out: dict[str, Any] = {
        "engines": [a, b],
        "outstanding_seconds": {
            "reading": {a: sa, b: sb},
            "absolute_imbalance_s": round(abs(sa - sb), 1),
            "movable_s": round(abs(sa - sb) / 2.0, 1),
            "mean_s": round((sa + sb) / 2.0, 1),
            "share_of_mean": round(abs(sa - sb) / 2.0 / ((sa + sb) / 2.0), 6)
            if (sa + sb)
            else None,
            "caveat": (
                "the PRE-REGISTERED form, and the weaker one: extract's free placement plus an "
                "admission-wait-dominated latency drives the two totals together regardless of the "
                "non-extract load, so a small gap here is NOT evidence of balanced engines"
            ),
        },
        # kept for anyone reading the old key names
        "request_seconds": {a: sa, b: sb},
        "absolute_imbalance_s": round(abs(sa - sb), 1),
        "movable_s": round(abs(sa - sb) / 2.0, 1),
        "mean_s": round((sa + sb) / 2.0, 1),
    }
    if by_stage_engine is not None and drain_wall_s:
        capacity = float(engine_cap) * float(drain_wall_s)
        non_balanced: dict[str, float] = {a: 0.0, b: 0.0}
        per_stage: dict[str, dict[str, float]] = {}
        for row in by_stage_engine:
            eng, stage = str(row["engine"]), str(row["stage"])
            if eng not in non_balanced or stage == balanced_stage:
                continue
            secs = float(row.get("request_seconds") or 0.0)
            non_balanced[eng] += secs
            per_stage.setdefault(stage, {})[eng] = secs
        gap = abs(non_balanced[a] - non_balanced[b])
        out["slot_seconds"] = {
            "reading": "THE reading — see the module docstring",
            "engine_cap": engine_cap,
            "slot_capacity_s_per_engine": round(capacity, 1),
            "non_extract_seconds": {k: round(v, 1) for k, v in non_balanced.items()},
            "non_extract_share_of_capacity": {
                k: (round(v / capacity, 6) if capacity else None) for k, v in non_balanced.items()
            },
            "per_stage_seconds": {
                s: {k: round(v, 1) for k, v in e.items()} for s, e in sorted(per_stage.items())
            },
            "imbalance_s": round(gap, 1),
            "movable_s": round(gap / 2.0, 1),
            "movable_share_of_one_engine_capacity": round(gap / 2.0 / capacity, 6)
            if capacity
            else None,
            "movable_share_of_two_engine_capacity": round(gap / 2.0 / (2 * capacity), 6)
            if capacity
            else None,
            "justification": (
                "the non-extract classes here are SHORT (p90 ≈ 4 s), so outstanding ≈ admitted and "
                "their request-seconds are slot-seconds; extract is excluded because free "
                "placement already balances it"
            ),
        }
    return out


def render_md(agg: dict[str, Any], conc: dict[str, Any], *, source_note: str) -> str:
    lines = [
        "# Census C — the model-request census, per stage and per ENGINE",
        "",
        f"**Completeness FIRST:** `dropped_since_last` total = **{agg['dropped_since_last_total']}** "
        f"⇒ {'complete for this window' if agg['complete'] else 'every count below is a LOWER BOUND'}.",
        "",
        f"**Source:** {source_note}",
        "",
        "⚠⚠ **`request_seconds` is CLIENT-OUTSTANDING time.** `latency_ms` starts before "
        "`/acquire` (`km.common.llm._post`), so it includes the dispatcher admission wait: every "
        "occupancy figure below is an UPPER BOUND on what the engine was actually doing.",
        "",
        f"**Window:** {agg['window']['first_ts']} → {agg['window']['last_ts']}; "
        f"{agg['n_records']:,} records, of which {agg['unattributed_records']:,} carry no `stage` "
        "and sit in an explicit `(unattributed)` bucket (never redistributed).",
        "",
        "⚠ The ledger's `attempt` is **0-based**; `km.jobs.attempts` is 1-based. `retry_records` "
        "below counts ledger records with `attempt > 0`.",
        "",
        "## Stage × engine (the table C1, C4 and C8 read)",
        "",
        "| stage | engine | requests | request-seconds | retries | errors | p50 ms | p90 ms | max ms |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in sorted(agg["by_stage_engine"], key=lambda r: -r["request_seconds"]):
        lat = r["latency"]
        lines.append(
            f"| {r['stage']} | {r['engine']} | {r['requests']:,} | {r['request_seconds']:,.0f} "
            f"| {r['retry_records']:,} | {r['errors']:,} | {lat['p50_ms']:,.0f} "
            f"| {lat['p90_ms']:,.0f} | {lat['max_ms']:,.0f} |"
        )
    lines += [
        "",
        "## Engine totals",
        "",
        "| engine | requests | request-seconds |",
        "|---|---:|---:|",
    ]
    for engine, tot in agg["by_engine"].items():
        lines.append(f"| {engine} | {tot['requests']:,.0f} | {tot['request_seconds']:,.0f} |")
    imb = agg.get("imbalance_extract_engines") or {}
    if imb and imb.get("reading", "") is None:
        # OI-434: fewer than two extract engines in this window — the comparison has no second
        # side. The renderer prints the absence by name rather than a zero.
        lines += ["", "## The two extract engines — NO READING", "", str(imb.get("why") or ""), ""]
    elif imb:
        o = imb["outstanding_seconds"]
        lines += [
            "",
            "## The two extract engines — read TWO ways (the C8 term)",
            "",
            f"**Outstanding-seconds (the PRE-REGISTERED form): imbalance "
            f"{o['absolute_imbalance_s']:,.0f} s, movable {o['movable_s']:,.0f} s = "
            f"{(o['share_of_mean'] or 0) * 100:.1f} % of the mean.** ⚠ {o['caveat']}.",
            "",
        ]
        s = imb.get("slot_seconds")
        if s:
            shares = s["non_extract_share_of_capacity"]
            occupancy = " / ".join(
                f"{k} {v:,.0f} s = {(shares[k] or 0) * 100:.1f} % of its "
                f"{s['slot_capacity_s_per_engine']:,.0f} s capacity"
                for k, v in s["non_extract_seconds"].items()
            )
            lines += [
                f"**Slot-seconds (THE reading): the non-extract classes occupy {occupancy}. "
                f"Imbalance {s['imbalance_s']:,.0f} s, movable {s['movable_s']:,.0f} s = "
                f"{(s['movable_share_of_one_engine_capacity'] or 0) * 100:.1f} % of ONE engine's "
                f"capacity, {(s['movable_share_of_two_engine_capacity'] or 0) * 100:.1f} % of the "
                "two-engine extract capacity.**",
                "",
                f"Per stage (seconds): `{s['per_stage_seconds']}`. {s['justification']}.",
                "",
            ]
    lines += [
        "",
        "## In-flight concurrency",
        "",
        f"Method: {conc['method']}. These are **client-outstanding** requests, not engine "
        "concurrency — they include the admission wait, which is why they read far above the "
        "per-engine cap (8 during E-final). The distinct-`pid` column is a SECOND line and "
        "undercounts extract by up to 16× (one process, sixteen threads).",
        "",
        "| engine | peak in flight | mean in flight | request-seconds | distinct-pid peak/min |",
        "|---|---:|---:|---:|---:|",
    ]
    for engine, c in conc["by_engine"].items():
        lines.append(
            f"| {engine} | {c['peak_in_flight']} | {c['mean_in_flight']} "
            f"| {c['request_seconds']:,.0f} | {c['distinct_pid_peak_per_minute']} |"
        )
    lines.append("")
    return "\n".join(lines)


def read_window(root: str, since: str, until: str) -> Iterator[dict[str, Any]]:
    """Day-bounded read through the SHIPPED reader. Imported, never forked (charter §6)."""
    from km.common.gateway_ledger import read as _read

    return _read(root, since=since, until=until)


def clamp_to_drain(
    records: Iterable[dict[str, Any]], *, start_iso: str, end_iso: str
) -> Iterator[dict]:
    """Filter day-directory records down to the drain's exact timestamps."""
    for rec in records:
        ts = str(rec.get("ts") or "")
        if start_iso <= ts <= end_iso:
            yield rec


__all__ = [
    "UNATTRIBUTED",
    "aggregate",
    "clamp_to_drain",
    "concurrency_by_minute",
    "engine_of",
    "imbalance",
    "read_window",
    "render_md",
    "stage_of",
]
