#!/usr/bin/env python3
"""Live /ask monitor — a REPORT-ONLY reader of production asks (session 116, lane MON).

Serves two owed readings, and nothing else:

* **OI-538** — the live cost / downside of the fact table (``[retrieval.redesign] claim_table_mode = "rows"``, owner
  ruling R-115-4): generation time per ask FROM THE GATEWAY LEDGER, rows shipped / truncated, composer budget drops,
  point -> synthesis switches the rows caused, flagged answers by class — per window, the pre-flip baseline beside
  the post-flip window.
* **the keyword-leg fall-open census** (session-115 handoff §4 (e), OI-510): asks whose LLM-keyword call fell open,
  by cause, with the ask count as denominator, and the keyword wall-time distribution against the leg's budget.

REPORT-ONLY BY CONSTRUCTION: no bar, no threshold, no verdict, no gate row, no lever. It imports no model client
and calls no model; its only database access is a ``BEGIN READ ONLY`` transaction with ``SET LOCAL
statement_timeout`` over index-backed, LIMIT-bounded reads (OI-201). No question, answer, keyword or sentence text is
ever selected: the pairing key is a truncated sha256 of the question computed INSIDE Postgres.

ATTRIBUTION (the population problem). The gateway ledger (``km.common.gateway_ledger``) is per host and per process
and also holds eval drivers that run ``run_ask`` in-process (session-115 lane L-CT, on a clone). A record is counted
as PRODUCTION only when BOTH hold:

1. ``purpose == "ask"`` — set only by km-api's module client (``src/km/api/ask.py`` ``request_llm``);
2. its ``pid`` is a km-api process and its ``ts`` falls inside that process's life — the brackets come from the
   km-api journal's ``Started server process [PID]`` lines (start = that line, end = the next km-api start).

Everything else is an OTHER process and is used only as load context. A trace in ``km`` is joined to its process by
its own timestamp (the bracket containing it); its generation records are the production records of that pid in
``(previous ask's answer time, trace.ts]`` (pre-composition: keyword + translation calls) and ``(trace.ts, answer
time + slack]`` (composition: the draft and any regeneration — ``km.retrieval.ask`` persists the trace BEFORE
composition and the answer after it). Each ask is CHECKED: the composition records' latency sum must match the
trace's own ``answer_timings.completion_ms`` within a tolerance, else the ask is marked unattributable and left out
of the ledger sums (it is still counted, and still read from ``answer_timings``).

WHAT IT CANNOT SEE (printed in every report): km-api's ledger buffer is flushed every 32 records or on the next
record after 30 s, so a process's last records can be lost at restart (such asks read ``no_ledger``); the ledger
carries no ask id, so concurrent asks in one process are unattributable; the ENGINE-REPORTED weights root per call
(the ledger's upstream headers carry LiteLLM's DEPLOYMENT identity — ``x-litellm-model-id`` / ``x-litellm-model-api-base``,
reported per window as a serve-stability line — which does not name the weights an engine loaded; the composer's
engine-reported root comes from the answer's ``post_check.prompt`` stamp); ``km.degradations`` rows are throttled.

Usage (production, read only):
    python eval/tools/live_ask_monitor.py --since 2026-09-27T00:00:00Z --out <run-root>
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]

#: The km-api restart that loaded ``claim_table_mode = "rows"`` (eval/reports/session-115/runlines/deploy-90-facts/).
DEFAULT_FLIP_UTC = "2026-09-30T05:22:09Z"
DEFAULT_LEDGER_ROOT = "/srv/km/derived/gateway-ledger"
KM_API_UNIT = "km-api.service"
PURPOSE_ASK = "ask"
GENERATE_MODEL = "km-generate"
#: Aliases whose OTHER-process attempts overlapping an ask are shown as load context (this host's ledger only).
LOAD_MODELS = ("km-generate", "km-rerank")
#: Seconds after ``answers.created_at`` a composition record may still carry (the record is stamped after the
#: response ends; the answer row is written after the post-checks — both on this host's clock).
COMPOSE_SLACK_S = 2.0
#: The composition cross-check: |ledger sum - completion_ms| <= max(ABS, REL * completion_ms).
RESIDUAL_ABS_MS = 250.0
RESIDUAL_REL = 0.05
TRACE_LIMIT = 5000
DEGRADATION_LIMIT = 5000
KEYWORD_CLASS = "retrieval.keyword_llm_failed"
FALLBACK_EMPTY = "empty"

_JOURNAL_RE = re.compile(r"^(\S+)\s.*Started server process \[(\d+)\]")


# ------------------------------------------------------------------------------------------------ small helpers


def parse_ts(value: str | dt.datetime) -> dt.datetime:
    """An aware UTC datetime from an ISO string (``Z`` accepted) or a datetime."""
    if isinstance(value, dt.datetime):
        out = value
    else:
        out = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if out.tzinfo is None:
        out = out.replace(tzinfo=dt.UTC)
    return out.astimezone(dt.UTC)


def dist(values: Iterable[float | int | None]) -> dict[str, Any]:
    """n / min / p50 / p90 / max / mean over the non-null values (nearest-rank; descriptive only)."""
    vals = sorted(float(v) for v in values if v is not None)
    if not vals:
        return {"n": 0}
    n = len(vals)

    def rank(q: float) -> float:
        return vals[min(n - 1, max(0, int(round(q * n + 0.5)) - 1))]

    return {
        "n": n,
        "min": round(vals[0], 1),
        "p50": round(rank(0.5), 1),
        "p90": round(rank(0.9), 1),
        "max": round(vals[-1], 1),
        "mean": round(sum(vals) / n, 1),
    }


# ------------------------------------------------------------------------------------------------ km-api processes


@dataclass(frozen=True)
class Proc:
    pid: int
    start: dt.datetime
    end: (
        dt.datetime | None
    )  # the next km-api start; None = still the live process (or the journal's last)


def parse_journal(lines: Iterable[str]) -> list[Proc]:
    """km-api process brackets from ``journalctl -u km-api.service -o short-iso`` lines."""
    starts: list[tuple[dt.datetime, int]] = []
    for line in lines:
        m = _JOURNAL_RE.match(line.strip())
        if m:
            starts.append((parse_ts(m.group(1)), int(m.group(2))))
    starts.sort()
    procs: list[Proc] = []
    for i, (ts, pid) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else None
        procs.append(Proc(pid=pid, start=ts, end=end))
    return procs


def proc_for(procs: Sequence[Proc], ts: dt.datetime, pid: int | None = None) -> Proc | None:
    """The km-api process alive at ``ts`` (and, when ``pid`` is given, only if it is that pid)."""
    for p in procs:
        if p.start <= ts and (p.end is None or ts < p.end):
            if pid is None or p.pid == pid:
                return p
            return None
    return None


def record_class(rec: dict, procs: Sequence[Proc]) -> str:
    """``production`` (purpose ask + a km-api pid in its bracket) or one of the other cells, kept apart so the report
    can show the cross-product: ``ask_foreign_pid``, ``kmapi_pid_other_purpose``, ``other``."""
    ts = parse_ts(rec["ts"])
    pid = rec.get("pid")
    in_bracket = isinstance(pid, int) and proc_for(procs, ts, pid) is not None
    is_ask = rec.get("purpose") == PURPOSE_ASK
    if is_ask and in_bracket:
        return "production"
    if is_ask:
        return "ask_foreign_pid"
    if in_bracket:
        return "kmapi_pid_other_purpose"
    return "other"


# ------------------------------------------------------------------------------------------------ the DB layer


# A number from jsonb only when it IS a number (a stray string never aborts the read).
def _num(path: str) -> str:
    return f"CASE WHEN jsonb_typeof({path}) = 'number' THEN ({path})::text::float8 END"


def _len(path: str) -> str:
    return f"CASE WHEN jsonb_typeof({path}) = 'array' THEN jsonb_array_length({path}) END"


#: Per-ask fields. NO text column is selected: never query / normalized_query / rerank_query / markdown / sentences /
#: keyword terms / router signals. The pairing key is hashed IN SQL. The four flagged predicates + verdict_ok are
#: copied from ``km.common.degradations.probes._FLAGGED_ANSWERS_SQL`` (pinned equal by the integration test).
TRACES_SQL = f"""
SELECT t.trace_id::text AS trace_id,
       t.ts AS trace_ts,
       t.user_id AS user_id,
       a.created_at AS answer_ts,
       a.answer_id IS NOT NULL AS answered,
       left(encode(sha256(convert_to(COALESCE(t.router->>'normalized_query', ''), 'UTF8')), 'hex'), 12) AS qkey,
       t.router->>'path' AS path,
       t.router->>'classified_mode' AS classified_mode,
       (SELECT count(*) FROM jsonb_array_elements(
            CASE WHEN jsonb_typeof(t.selected) = 'array' THEN t.selected ELSE '[]'::jsonb END) e
         WHERE e->>'kind' IN ('page', 'tension')) AS n_page_tension,
       (SELECT COALESCE(jsonb_agg(e->>'kind'), '[]'::jsonb) FROM jsonb_array_elements(
            CASE WHEN jsonb_typeof(t.router->'degraded') = 'array' THEN t.router->'degraded' ELSE '[]'::jsonb END) e
       ) AS degraded_kinds,
       t.stages ? 'claim_table' AS ct_present,
       {_len("t.stages->'claim_table'->'rows'")} AS ct_rows,
       {_num("t.stages->'claim_table'->'truncated'")} AS ct_truncated,
       {_num("t.stages->'claim_table'->'candidates'")} AS ct_candidates,
       {_len("a.post_check->'claim_table'->'shipped'")} AS ct_shipped,
       {_num("a.post_check->'claim_table'->'dropped_by_budget'")} AS ct_dropped_by_budget,
       t.stages ? 'keyword_llm' AS kw_present,
       t.stages->'keyword_llm'->>'fallback' AS kw_fallback,
       {_num("t.stages->'keyword_llm'->'llm_ms'")} AS kw_llm_ms,
       t.stages->'keyword_llm'->>'translate_failure' AS kw_translate_failure,
       {_num("t.stages->'answer_timings'->'completion_ms'")} AS completion_ms,
       {_num("t.stages->'answer_timings'->'first_token_ms'")} AS first_token_ms,
       a.post_check->'prompt'->>'model_root' AS composer_root,
       a.post_check->'prompt'->>'id' AS composer_prompt_id,
       t.stages->'fusion_params'->>'pool_mode' AS pool_mode,
       jsonb_array_length(COALESCE(a.post_check -> 'unresolved_refs', '[]'::jsonb)) > 0 AS f_unresolved,
       COALESCE((a.post_check ->> 'zero_assertion')::boolean, false) AS f_zero_assertion,
       jsonb_array_length(COALESCE(a.post_check -> 'uncited_sentences', '[]'::jsonb)) > 0 AS f_uncited,
       jsonb_array_length(COALESCE(a.post_check -> 'dialect_markers', '[]'::jsonb)) > 0 AS f_dialect,
       COALESCE((a.post_check ->> 'citation_ok')::boolean, (a.post_check ->> 'ok')::boolean, true) AS verdict_ok
  FROM km.retrieval_traces t
  LEFT JOIN km.answers a ON a.answer_id = t.answer_id
 WHERE t.ts >= %(since)s AND t.ts < %(until)s
 ORDER BY t.ts
 LIMIT %(lim)s
"""

DEGRADATIONS_SQL = """
SELECT id, ts, detail->>'fallback' AS fallback, detail->>'translate_failure' AS translate_failure,
       detail->>'trace_id' AS trace_id, dropped_since_last
  FROM km.degradations
 WHERE class = %(cls)s AND ts >= %(since)s AND ts < %(until)s
 ORDER BY ts
 LIMIT %(lim)s
"""


def fetch_read_only(
    dsn: str, since: dt.datetime, until: dt.datetime
) -> tuple[list[dict], list[dict], dict]:
    """Traces + keyword degradation rows, in ONE read-only transaction opened IN THE SQL (PGOPTIONS is not a guard on
    this codebase). Returns (asks, degradations, meta)."""
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        conn.execute("BEGIN READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '30s'")
        meta_row = conn.execute(
            "SELECT current_database() AS db, current_setting('transaction_read_only') AS read_only"
        ).fetchone()
        asks = conn.execute(
            TRACES_SQL, {"since": since, "until": until, "lim": TRACE_LIMIT}
        ).fetchall()
        degs = conn.execute(
            DEGRADATIONS_SQL,
            {"cls": KEYWORD_CLASS, "since": since, "until": until, "lim": DEGRADATION_LIMIT},
        ).fetchall()
        conn.execute("COMMIT")
    meta = dict(meta_row or {})
    meta["trace_limit_hit"] = len(asks) >= TRACE_LIMIT
    meta["degradation_limit_hit"] = len(degs) >= DEGRADATION_LIMIT
    return [dict(r) for r in asks], [dict(r) for r in degs], meta


# ------------------------------------------------------------------------------------------------ ask attribution


@dataclass
class Ask:
    row: dict
    proc: Proc | None = None
    status: str = "unassigned"  # ok | no_answer | no_kmapi_process | overlap | no_ledger | residual
    pre: list[dict] = field(default_factory=list)  # production km-generate records before the trace
    comp: list[dict] = field(
        default_factory=list
    )  # production km-generate records during composition
    residual_ms: float | None = None
    load_other_inflight: dict[str, int] | None = None


def _start(rec: dict) -> dt.datetime:
    return parse_ts(rec["ts"]) - dt.timedelta(milliseconds=float(rec.get("latency_ms") or 0.0))


def assign(
    asks: list[Ask], production: Sequence[dict], others: Sequence[dict], procs: Sequence[Proc]
) -> None:
    """Attach each ask's km-generate ledger records (see the module docstring) and its status, in place."""
    gen = [r for r in production if r.get("model") == GENERATE_MODEL]
    by_pid: dict[int, list[dict]] = {}
    for r in gen:
        by_pid.setdefault(int(r["pid"]), []).append(r)
    for recs in by_pid.values():
        recs.sort(key=lambda r: r["ts"])
    other_by_model: dict[str, list[dict]] = {}
    for r in others:
        if r.get("model") in LOAD_MODELS:
            other_by_model.setdefault(str(r["model"]), []).append(r)

    for a in asks:
        a.proc = proc_for(procs, parse_ts(a.row["trace_ts"]))
    per_proc: dict[int, list[Ask]] = {}
    for a in asks:
        if a.proc is None:
            a.status = "no_kmapi_process"
            continue
        per_proc.setdefault(a.proc.pid, []).append(a)

    for pid, group in per_proc.items():
        group.sort(key=lambda x: parse_ts(x.row["trace_ts"]))
        recs = by_pid.get(pid, [])
        prev_end: dt.datetime | None = None
        overlap_ids: set[int] = set()
        for i, a in enumerate(group):
            tts = parse_ts(a.row["trace_ts"])
            if i and prev_end is not None and tts < prev_end:
                overlap_ids.update({id(group[i - 1]), id(a)})
            if a.row.get("answer_ts") is not None:
                end = parse_ts(a.row["answer_ts"])
                prev_end = end if prev_end is None else max(prev_end, end)
        lower: dt.datetime = (
            group[0].proc.start if group[0].proc else parse_ts(group[0].row["trace_ts"])
        )
        for a in group:
            tts = parse_ts(a.row["trace_ts"])
            ats = parse_ts(a.row["answer_ts"]) if a.row.get("answer_ts") is not None else None
            a.pre = [r for r in recs if lower < parse_ts(r["ts"]) <= tts]
            if ats is not None:
                upper = ats + dt.timedelta(seconds=COMPOSE_SLACK_S)
                # STARTED before the answer row was written: the next ask's first calls can END inside the slack.
                a.comp = [r for r in recs if tts < parse_ts(r["ts"]) <= upper and _start(r) <= ats]
                lower = ats
            else:
                lower = tts
            span_start = min([_start(r) for r in a.pre] + [tts])
            span_end = ats or tts
            a.load_other_inflight = {
                m: sum(
                    1
                    for r in other_by_model.get(m, [])
                    if _start(r) < span_end and parse_ts(r["ts"]) > span_start
                )
                for m in LOAD_MODELS
            }
            if id(a) in overlap_ids:
                a.status = "overlap"
            elif ats is None:
                a.status = "no_answer"
            elif not a.comp:
                a.status = "no_ledger"
            else:
                comp_ms = sum(float(r.get("latency_ms") or 0.0) for r in a.comp)
                done = a.row.get("completion_ms")
                if done is None:
                    a.status = "residual"
                else:
                    a.residual_ms = round(comp_ms - float(done), 1)
                    tol = max(RESIDUAL_ABS_MS, RESIDUAL_REL * float(done))
                    a.status = "ok" if abs(a.residual_ms) <= tol else "residual"


# ------------------------------------------------------------------------------------------------ readings

FLAG_CLASSES = (
    ("uncited_stripped", "f_uncited"),
    ("unresolved_refs", "f_unresolved"),
    ("zero_assertion", "f_zero_assertion"),
    ("dialect_markers", "f_dialect"),
)


def is_flagged(row: dict) -> bool:
    """The probe's total predicate: any class OR NOT verdict_ok (answered rows only)."""
    return bool(
        row.get("answered")
        and (any(row.get(col) for _, col in FLAG_CLASSES) or not row.get("verdict_ok", True))
    )


def rows_caused_synthesis(row: dict) -> bool:
    """A point -> synthesis switch the fact table caused: synthesis ran with ZERO page / tension selections and at
    least one claim row (``km.retrieval.ask`` enters synthesis when pages, tensions, scaffold pages OR claim rows
    exist; scaffold pages are traced as pages)."""
    return bool(
        row.get("path") == "point+synthesis"
        and int(row.get("n_page_tension") or 0) == 0
        and int(row.get("ct_rows") or 0) > 0
    )


def keyword_cause(row: dict) -> str | None:
    """None (no fallback), ``Timeout``, ``empty`` or the failure's type name, from ``stages.keyword_llm.fallback``."""
    if not row.get("kw_present"):
        return None
    return row.get("kw_fallback")


def window_reading(asks: Sequence[Ask], degs: Sequence[dict], budget_ms: int) -> dict[str, Any]:
    rows = [a.row for a in asks]
    answered = [r for r in rows if r.get("answered")]
    ok = [a for a in asks if a.status == "ok"]
    ms = lambda recs: sum(float(r.get("latency_ms") or 0.0) for r in recs)  # noqa: E731
    drafts = [r for a in ok for r in a.comp if r.get("stream")]
    non_ok = Counter(
        f"{r.get('outcome')}:{r.get('error') or r.get('status')}"
        for a in asks
        for r in (*a.pre, *a.comp)
        if r.get("outcome") != "ok"
    )
    ct = [r for r in rows if r.get("ct_present")]
    kw = [r for r in rows if r.get("kw_present")]
    causes = Counter(keyword_cause(r) or "none" for r in kw)
    flagged = {name: sum(1 for r in answered if r.get(col)) for name, col in FLAG_CLASSES}
    trace_ids = {r["trace_id"] for r in rows}
    in_window_degs = [d for d in degs if d.get("trace_id") in trace_ids]
    return {
        "asks": {
            "traces": len(rows),
            "answered": len(answered),
            "attribution_status": dict(Counter(a.status for a in asks)),
            "first_trace_utc": min(
                (parse_ts(r["trace_ts"]).isoformat() for r in rows), default=None
            ),
            "last_trace_utc": max(
                (parse_ts(r["trace_ts"]).isoformat() for r in rows), default=None
            ),
            "kmapi_pids": sorted({a.proc.pid for a in asks if a.proc is not None}),
            "composer_roots": dict(Counter(str(r.get("composer_root")) for r in answered)),
            "pool_modes": dict(Counter(str(r.get("pool_mode")) for r in rows)),
            "user_ids": dict(Counter(str(r.get("user_id")) for r in rows)),
        },
        "serve_deployment": {
            "population": "production km-generate attempts attached to this window's asks (LiteLLM deployment "
            "identity, not the engine-reported root)",
            "km_generate_model_id_api_base": dict(
                Counter(
                    f"{(x.get('upstream') or {}).get('x-litellm-model-id', 'none')[:16]}@"
                    f"{(x.get('upstream') or {}).get('x-litellm-model-api-base', 'none')}"
                    for a in asks
                    for x in (*a.pre, *a.comp)
                )
            ),
        },
        "generation_ledger": {
            "population": "asks with status ok (composition ledger sum matched answer_timings.completion_ms)",
            "km_generate_ms_per_ask_total": dist(ms(a.pre) + ms(a.comp) for a in ok),
            "km_generate_ms_per_ask_pre_composition": dist(ms(a.pre) for a in ok),
            "km_generate_ms_per_ask_composition": dist(ms(a.comp) for a in ok),
            "km_generate_calls_per_ask": dist(len(a.pre) + len(a.comp) for a in ok),
            "draft_req_bytes": dist(r.get("req_bytes") for r in drafts),
            "draft_ttft_ms": dist(r.get("ttft_ms") for r in drafts),
            "composition_residual_ms": dist(
                a.residual_ms for a in asks if a.residual_ms is not None
            ),
            "non_ok_attempts": dict(non_ok),
        },
        "generation_trace_crosscheck": {
            "population": "answered asks (answer_timings; no ledger join)",
            "completion_ms": dist(r.get("completion_ms") for r in answered),
            "first_token_ms": dist(r.get("first_token_ms") for r in answered),
        },
        "fact_table": {
            "asks_with_stage": len(ct),
            "rows_per_ask": dist(r.get("ct_rows") for r in ct),
            "rows_shipped_per_ask": dist(r.get("ct_shipped") for r in ct if r.get("answered")),
            "asks_truncated": sum(1 for r in ct if (r.get("ct_truncated") or 0) > 0),
            "truncated_rows_total": int(sum(r.get("ct_truncated") or 0 for r in ct)),
            "asks_with_budget_drops": sum(
                1 for r in ct if (r.get("ct_dropped_by_budget") or 0) > 0
            ),
            "rows_dropped_by_budget_total": int(
                sum(r.get("ct_dropped_by_budget") or 0 for r in ct)
            ),
        },
        "paths": {
            "by_classified_and_path": dict(
                Counter(f"{r.get('classified_mode')}->{r.get('path')}" for r in rows)
            ),
            "synthesis_caused_by_rows": sum(1 for r in rows if rows_caused_synthesis(r)),
        },
        "flagged_answers": {
            "answers": len(answered),
            "flagged": sum(1 for r in answered if is_flagged(r)),
            "by_class": flagged,
        },
        "keyword_leg": {
            "asks_with_stage": len(kw),
            "fallback_by_cause": dict(causes),
            "fell_open_failure": sum(
                1 for r in kw if keyword_cause(r) not in (None, FALLBACK_EMPTY)
            ),
            "fell_open_empty": causes.get(FALLBACK_EMPTY, 0),
            "translate_failure_by_type": dict(
                Counter(r["kw_translate_failure"] for r in kw if r.get("kw_translate_failure"))
            ),
            "budget_ms": budget_ms,
            "llm_ms": dist(r.get("kw_llm_ms") for r in kw),
            "llm_ms_at_or_over_budget": sum(
                1 for r in kw if (r.get("kw_llm_ms") or 0) >= budget_ms
            ),
            "pre_composition_ledger_ms_minus_llm_ms": dist(
                sum(float(x.get("latency_ms") or 0.0) for x in a.pre) - float(a.row["kw_llm_ms"])
                for a in asks
                if a.status == "ok" and a.row.get("kw_llm_ms") is not None
            ),
            "ledger_pre_composition_attempt_ms": dist(
                r.get("latency_ms") for a in asks if a.status == "ok" for r in a.pre
            ),
            "degradation_rows_lower_bound": len(in_window_degs),
            "degradation_rows_by_fallback": dict(
                Counter(str(d.get("fallback")) for d in in_window_degs)
            ),
        },
        "load_context": {
            "population": "OTHER-process attempts in THIS host's ledger overlapping each ask's span",
            **{
                f"other_process_{m}_attempts_overlapping_ask": dist(
                    a.load_other_inflight.get(m) for a in asks if a.load_other_inflight is not None
                )
                for m in LOAD_MODELS
            },
        },
    }


def paired(baseline: Sequence[Ask], post: Sequence[Ask]) -> list[dict]:
    """Same-question pairs (qkey = sha256 of the question, 12 hex) across the two windows; per side the median of the
    ok asks, and a baseline side restricted to asks with NO other-process generate / rerank attempt overlapping them
    in this host's ledger. Descriptive only — small n; the question text never leaves Postgres."""

    def by_key(asks: Sequence[Ask]) -> dict[str, list[Ask]]:
        out: dict[str, list[Ask]] = {}
        for a in asks:
            if a.row.get("answered"):
                out.setdefault(str(a.row["qkey"]), []).append(a)
        return out

    def side(group: list[Ask]) -> dict[str, Any]:
        # every value, sorted — a p50 over n = 1..5 hides which ask it is (nearest rank picks the upper of two)
        def vals(xs: Iterable[float | int | None]) -> list[float]:
            return sorted(round(float(x), 1) for x in xs if x is not None)

        ok = [a for a in group if a.status == "ok"]
        return {
            "asks": len(group),
            "ledger_ok": len(ok),
            "km_generate_ms_total": vals(
                sum(float(r.get("latency_ms") or 0.0) for r in (*a.pre, *a.comp)) for a in ok
            ),
            "completion_ms": vals(a.row.get("completion_ms") for a in group),
            "draft_req_bytes": vals(
                r.get("req_bytes") for a in ok for r in a.comp if r.get("stream")
            ),
            "rows_shipped": vals(a.row.get("ct_shipped") for a in group),
        }

    def unloaded(group: list[Ask]) -> list[Ask]:
        return [
            a
            for a in group
            if a.load_other_inflight is not None and not any(a.load_other_inflight.values())
        ]

    b, p = by_key(baseline), by_key(post)
    return [
        {
            "qkey": k,
            "baseline": side(b[k]),
            "baseline_no_other_load": side(unloaded(b[k])),
            "post": side(p[k]),
        }
        for k in sorted(set(b) & set(p))
    ]


def ledger_census(
    records: Sequence[dict], procs: Sequence[Proc], flip: dt.datetime
) -> dict[str, Any]:
    cells: Counter[str] = Counter()
    dropped = 0
    for r in records:
        side = "post" if parse_ts(r["ts"]) >= flip else "pre"
        cells[f"{side}:{record_class(r, procs)}:{r.get('model')}"] += 1
        dropped += int(r.get("dropped_since_last") or 0)
    return {
        "attempts_by_side_class_model": dict(sorted(cells.items())),
        "dropped_since_last_total": dropped,
    }


def per_process_segments(asks: Sequence[Ask]) -> list[dict]:
    """Every km-api process in the span with its asks' attribution status and lever fingerprint."""
    out: dict[int, dict[str, Any]] = {}
    for a in asks:
        if a.proc is None:
            continue
        seg = out.setdefault(
            a.proc.pid,
            {
                "pid": a.proc.pid,
                "start_utc": a.proc.start.isoformat(),
                "end_utc": a.proc.end.isoformat() if a.proc.end else None,
                "traces": 0,
                "status": Counter(),
                "fingerprint": Counter(),
            },
        )
        seg["traces"] += 1
        seg["status"][a.status] += 1
        r = a.row
        seg["fingerprint"][
            f"pool={r.get('pool_mode')} kw={bool(r.get('kw_present'))} ct={bool(r.get('ct_present'))} "
            f"root={r.get('composer_root')}"
        ] += 1
    return [
        {**s, "status": dict(s["status"]), "fingerprint": dict(s["fingerprint"])}
        for s in sorted(out.values(), key=lambda s: s["start_utc"])
    ]


def ask_row(a: Ask) -> dict[str, Any]:
    """One ask as ids, counts and timings — no text (the qkey is a 12-hex sha256 prefix computed in SQL)."""
    r = a.row
    return {
        "trace_id": r["trace_id"],
        "trace_utc": parse_ts(r["trace_ts"]).isoformat(),
        "pid": a.proc.pid if a.proc else None,
        "qkey": r.get("qkey"),
        "status": a.status,
        "km_generate_ms_pre": round(sum(float(x.get("latency_ms") or 0.0) for x in a.pre), 1),
        "km_generate_ms_comp": round(sum(float(x.get("latency_ms") or 0.0) for x in a.comp), 1),
        "km_generate_calls": [len(a.pre), len(a.comp)],
        "draft_req_bytes": [x.get("req_bytes") for x in a.comp if x.get("stream")],
        "residual_ms": a.residual_ms,
        "completion_ms": r.get("completion_ms"),
        "path": r.get("path"),
        "n_page_tension": r.get("n_page_tension"),
        "ct_rows": r.get("ct_rows"),
        "ct_shipped": r.get("ct_shipped"),
        "ct_truncated": r.get("ct_truncated"),
        "ct_dropped_by_budget": r.get("ct_dropped_by_budget"),
        "kw_fallback": r.get("kw_fallback"),
        "kw_llm_ms": r.get("kw_llm_ms"),
        "flagged": is_flagged(r),
        "degraded_kinds": r.get("degraded_kinds"),
        "load_other": a.load_other_inflight,
    }


CANNOT_SEE = (
    "km-api's ledger buffer (FLUSH_EVERY 32, or on the next record after 30 s) is lost at a restart: asks whose "
    "records never reached disk read status no_ledger and are NOT imputed",
    "the ledger carries no ask id: overlapping asks in one km-api process are unattributable (status overlap)",
    "per-call ENGINE-REPORTED weights root: the ledger's upstream headers carry LiteLLM's deployment identity "
    "(x-litellm-model-id / model-api-base, shown per window under serve_deployment), not the weights the engine loaded; "
    "the composer root comes from the answer's post_check.prompt stamp",
    "a re-serve behind an unchanged LiteLLM deployment (same model-id and api-base) is invisible in serve_deployment",
    "km.degradations rows are throttled per class (300 s): a lower bound; the trace's stages.keyword_llm.fallback is the "
    "per-ask count",
    "no grader: a wrong fact-table row value, and answer quality in general, are invisible here (OI-532 / OI-537)",
    "the keyword budget is read from the CURRENT km.toml, not from the process that served each ask",
    "km-api's /probe and /review routes share the ask client (purpose ask): a call from them inside an ask's "
    "pre-composition window would be counted there; the composition check cannot see it",
    "load from processes on OTHER hosts, or that write no ledger, is invisible in the load context",
)


def build_report(
    *,
    asks_rows: list[dict],
    degs: list[dict],
    records: list[dict],
    procs: list[Proc],
    flip: dt.datetime,
    budget_ms: int,
    baseline_pid: int | None = None,
) -> dict[str, Any]:
    production = [r for r in records if record_class(r, procs) == "production"]
    others = [r for r in records if record_class(r, procs) != "production"]
    asks = [Ask(row=r) for r in asks_rows]
    assign(asks, production, others, procs)
    post_procs = [p for p in procs if p.start >= flip]
    pre_procs = [p for p in procs if p.start < flip]
    if baseline_pid is None and pre_procs:
        baseline_pid = pre_procs[-1].pid
    post_pids = {p.pid for p in post_procs}
    post = [a for a in asks if a.proc is not None and a.proc.pid in post_pids]
    base = [a for a in asks if a.proc is not None and a.proc.pid == baseline_pid]
    pre_all = [a for a in asks if a.proc is not None and a.proc.pid not in post_pids]
    return {
        "report_only": True,
        "flip_utc": flip.isoformat(),
        "post_window": {
            "definition": "asks served by km-api processes started at/after the flip",
            "pids": sorted(post_pids),
        },
        "baseline_window": {
            "definition": "asks served by the last km-api process started before the flip (same levers but "
            "claim_table_mode)",
            "pid": baseline_pid,
        },
        "readings": {
            "baseline": window_reading(base, degs, budget_ms),
            "post": window_reading(post, degs, budget_ms),
            "pre_flip_all_processes": window_reading(pre_all, degs, budget_ms),
        },
        "paired_baseline_vs_post": paired(base, post),
        "km_api_process_segments": per_process_segments(asks),
        "per_ask": [ask_row(a) for a in asks],
        "ledger_census": ledger_census(records, procs, flip),
        "unattached_traces": sum(1 for a in asks if a.proc is None),
        "degradation_rows_total": len(degs),
        "cannot_see": list(CANNOT_SEE),
    }


# ------------------------------------------------------------------------------------------------ rendering


def render_text(report: dict[str, Any]) -> str:
    """A plain summary: counts and timings by key, no judgement words."""
    lines = [
        "live_ask_monitor — REPORT-ONLY (no bar, no gate, no verdict)",
        f"flip_utc {report['flip_utc']}  baseline pid {report['baseline_window']['pid']}  "
        f"post pids {report['post_window']['pids']}",
    ]
    for name in ("baseline", "post", "pre_flip_all_processes"):
        w = report["readings"][name]
        lines.append(f"\n== {name}")
        for section in (
            "asks",
            "serve_deployment",
            "generation_ledger",
            "generation_trace_crosscheck",
            "fact_table",
            "paths",
            "flagged_answers",
            "keyword_leg",
            "load_context",
        ):
            lines.append(f"  [{section}]")
            for k, v in w[section].items():
                lines.append(f"    {k}: {json.dumps(v, sort_keys=True, default=str)}")
    lines.append("\n== paired_baseline_vs_post (same question sha; descriptive)")
    for p in report["paired_baseline_vs_post"]:
        lines.append(f"  {p['qkey']} baseline {json.dumps(p['baseline'])}")
        lines.append(
            f"  {p['qkey']} baseline_no_other_load {json.dumps(p['baseline_no_other_load'])}"
        )
        lines.append(f"  {p['qkey']} post     {json.dumps(p['post'])}")
    lines.append("\n== km-api process segments")
    for s in report["km_api_process_segments"]:
        lines.append(f"  {json.dumps(s, sort_keys=True)}")
    lines.append("\n== ledger census (attempts by side:class:model)")
    for k, v in report["ledger_census"]["attempts_by_side_class_model"].items():
        lines.append(f"  {k}: {v}")
    lines.append(
        f"  dropped_since_last_total: {report['ledger_census']['dropped_since_last_total']}"
    )
    lines.append(f"  unattached_traces: {report['unattached_traces']}")
    lines.append("\n== what this reader cannot see")
    lines.extend(f"  - {c}" for c in report["cannot_see"])
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------------------------------------ CLI


def _journal_lines(since: dt.datetime) -> list[str]:
    out = subprocess.run(
        [
            "journalctl",
            "-u",
            KM_API_UNIT,
            "--since",
            since.strftime("%Y-%m-%d %H:%M:%S"),
            "--no-pager",
            "-o",
            "short-iso",
        ],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "TZ": "UTC"},
    ).stdout
    return [ln for ln in out.splitlines() if "Started server process" in ln]


def _budget_ms(toml_path: Path | None) -> int:
    from km.common.config import load_config
    from km.retrieval.keyword_langs import resolve_keyword_plan

    cfg = load_config(toml_path=toml_path) if toml_path else load_config()
    return int(resolve_keyword_plan(cfg.toml).llm_budget_ms)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--since", required=True, help="ISO UTC start of the span (traces, ledger, journal)"
    )
    ap.add_argument("--until", default=None, help="ISO UTC end (default: now)")
    ap.add_argument("--flip-utc", default=DEFAULT_FLIP_UTC)
    ap.add_argument("--baseline-pid", type=int, default=None)
    ap.add_argument("--ledger-root", default=DEFAULT_LEDGER_ROOT)
    ap.add_argument(
        "--journal-file", default=None, help="saved journal lines instead of calling journalctl"
    )
    ap.add_argument(
        "--toml",
        default=None,
        help="km.toml path for the keyword budget (default: the config loader's)",
    )
    ap.add_argument("--dsn", default=os.environ.get("KM_DATABASE_URL"))
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    if not args.dsn:
        print("no DSN (--dsn or KM_DATABASE_URL)", file=sys.stderr)
        return 2
    from km.common import gateway_ledger

    since = parse_ts(args.since)
    until = parse_ts(args.until) if args.until else dt.datetime.now(dt.UTC)
    flip = parse_ts(args.flip_utc)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    jlines = (
        Path(args.journal_file).read_text().splitlines()
        if args.journal_file
        else _journal_lines(since)
    )
    procs = parse_journal(jlines)
    (out / "kmapi-process-starts.txt").write_text(
        "".join(f"{p.start.isoformat()} {p.pid}\n" for p in procs)
    )
    records = [
        r
        for r in gateway_ledger.read(
            args.ledger_root, since=since.strftime("%Y-%m-%d"), until=until.strftime("%Y-%m-%d")
        )
        if isinstance(r.get("ts"), str) and since <= parse_ts(r["ts"]) < until
    ]
    asks_rows, degs, meta = fetch_read_only(args.dsn, since, until)
    budget = _budget_ms(Path(args.toml) if args.toml else None)
    report = build_report(
        asks_rows=asks_rows,
        degs=degs,
        records=records,
        procs=procs,
        flip=flip,
        budget_ms=budget,
        baseline_pid=args.baseline_pid,
    )
    toml_file = Path(args.toml) if args.toml else REPO / "km.toml"
    report["run"] = {
        "since_utc": since.isoformat(),
        "until_utc": until.isoformat(),
        "db": meta.get("db"),
        "transaction_read_only": meta.get("read_only"),
        "trace_limit_hit": meta.get("trace_limit_hit"),
        "degradation_limit_hit": meta.get("degradation_limit_hit"),
        "ledger_root": args.ledger_root,
        "ledger_records_in_span": len(records),
        "kmapi_processes_in_journal": len(procs),
        "km_toml_sha256": hashlib.sha256(toml_file.read_bytes()).hexdigest()
        if toml_file.is_file()
        else None,
    }
    (out / "monitor.json").write_text(
        json.dumps(report, indent=1, sort_keys=True, default=str) + "\n"
    )
    (out / "summary.txt").write_text(render_text(report))
    print(f"wrote {out / 'monitor.json'} and {out / 'summary.txt'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
