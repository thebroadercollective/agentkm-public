"""T-1, THE ENGINE TEST (DESIGN-LINKPERF r2.1 8 T-1; owner R-147-295 S1-3, R-147-286). NO DATABASE: the requests a frame
captured (``frame``) replayed through the gateway against one engine alias, after linking has ended. The OWNER re-serves the
engine (a limit above 32; prefix caching off); this tool only measures, and says under which serve it ran (``--serve``).

SWEEP. For each level of requests in flight, a DISJOINT slice of the request pool (so a cached prefix of one level is never
the next level's prompt) is sent with that many units outstanding; a unit is one captured request sent ``looks`` times, the
second byte-identical and only after the first returns, as production sends it. Throughput is read over the STEADY window
(from the moment ``level`` units have completed to the moment the last unit started), as tokens a second by kind and
decisions a second; the in-flight count ACHIEVED is read from the requests' own intervals, and, where the run's ledger
root holds the gateway's rows (``KM_GATEWAY_LEDGER_DIR`` = the run root), their engine-busy and dispatcher-wait times. A
level above the dispatcher's cap is marked: it measures the queue at /acquire, never the engine. SATURATION is where
throughput stops rising (R-147-286): the report gives each level's gain over the one before and names the first level
whose gain is under a tolerance THE CALLER FIXES BEFOREHAND; it is a reading, never a stop or a threshold that acts.

MIXES. Designed loads: ``prompt`` holds the reply short and fixed (a cap of ``--short`` tokens) and varies the prompt (the
pool binned by prompt length); ``reply`` holds a fixed set of prompts and varies the reply cap. :func:`fit_costs` reads,
by least squares over the calls of a mix at one level, what a prompt token, a cached prompt token and a reply token cost
in engine time: REPORT-ONLY, the weights T-2 may use, with their fit quality.

SECOND LOOK. The pass-1 requests of a frame (random draw and the selected strata), each sent twice as production does; both
looks read by the plane's own parser; BY CELL AND STRATUM the share of pairs whose action flips between the looks and of
pairs whose looks fall on two sides of the merge bar. Run once under each serve; :func:`compare` sets the two runs side by
side against a tolerance fixed beforehand (report-only: a difference beyond it is a quality finding for the owner)."""

from __future__ import annotations

import json
import math
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from km.claims.adjudication import campaign as C
from km.claims.adjudication import packs as AP
from km.common import gateway_ledger
from km.common.fanout import run_fanout
from km.common.llm import thinking_kwargs
from km.graph.link import asking as A

PURPOSE = "linkperf_replay"
DEFAULT_LEVELS = (4, 8, 16, 24, 32, 40, 48, 64)


@dataclass
class Call:
    """One look of one unit, as the client saw it (and the ledger, where joined)."""

    rid: str
    look: int
    level: int
    start: float
    end: float
    ok: bool
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cached_tokens: int | None = None
    decisions: int = 0
    busy_ms: float | None = None
    wait_ms: float | None = None
    unit: str = ""
    error: str = ""
    #: each sent id's (action, confidence) as the plane's parser reads them; second-look runs only
    read: dict[str, tuple[str, float | None, bool]] = field(default_factory=dict)
    #: why compact lines were not heard (punctuation, decimal_comma, verdict_word, missing, ...): read by cell
    causes: dict[str, int] = field(default_factory=dict)

    @property
    def latency(self) -> float:
        return self.end - self.start


def _cached(usage: Mapping[str, Any] | None) -> int | None:
    details = (usage or {}).get("prompt_tokens_details")
    if isinstance(details, Mapping) and details.get("cached_tokens") is not None:
        return int(details["cached_tokens"])
    return None


def _read(
    raw: str, req: Mapping[str, Any], causes: Counter[str] | None = None
) -> dict[str, tuple[str, float | None, bool]]:
    """Each sent id as the plane reads it: compact lines through the link's strict reader (each unread line's cause
    counted), JSON through the plane's."""
    ids = [str(i) for i in req["ids"]]
    system = req["messages"][0]["content"]
    if A.COMPACT_MARKER in system:
        raw = json.dumps(
            A.lines_to_rows(raw, ids, relation=A.RELATION_MARKER in system, causes=causes)
        )
    rows = AP.parse_batch_decisions(raw, ids).rows
    out = {}
    for i in ids:
        r = AP.replicate_from_row(rows.get(i))
        out[i] = (r.action, r.confidence, bool(r.fallback))
    return out


def send_unit(
    client: Any,
    req: Mapping[str, Any],
    *,
    level: int,
    model: str,
    label: str,
    looks: int | None = None,
    max_tokens: int | None = None,
    read: bool = False,
    clock: Callable[[], float] = time.monotonic,
    timeout_s: float | None = None,
) -> list[Call]:
    """One unit: the request sent ``looks`` times, one look after the other returns; every look bypasses the response
    cache and states thinking off, as the plane's own calls do."""
    out = []
    for look in range(looks or int(req.get("looks") or 1)):
        unit = f"linkperf:{label}:{level}:{req['rid']}:{look + 1}"
        start = clock()
        call = Call(str(req["rid"]), look + 1, level, start, start, False, unit=unit)
        try:
            with gateway_ledger.purpose(PURPOSE), gateway_ledger.request_unit(unit):
                raw = client.generate(
                    req["messages"],
                    model=model,
                    max_tokens=int(max_tokens or req.get("max_tokens") or 4096),
                    temperature=0.0,
                    extra_body={**C.NO_CACHE, **thinking_kwargs(False)},
                    read_timeout_s=timeout_s,
                )
            usage = getattr(client, "last_usage", None) or {}
            call.ok = True
            call.prompt_tokens = usage.get("prompt_tokens")
            call.completion_tokens = usage.get("completion_tokens")
            call.cached_tokens = _cached(usage)
            unread: Counter[str] = Counter()
            got = _read(raw, req, unread)
            call.causes = dict(unread)
            call.decisions = sum(1 for _a, _c, fallback in got.values() if not fallback)
            if read:
                call.read = got
        except Exception as exc:  # noqa: BLE001 - a failed look is a reading, counted, never retried here
            call.error = type(exc).__name__
        call.end = clock()
        out.append(call)
    return out


def pool_slices(
    pool: Sequence[Mapping[str, Any]],
    levels: Sequence[int],
    per_level: int,
    *,
    seed: str = "linkperf",
) -> dict[int, list[Any]]:
    """A DISJOINT slice of ``per_level`` units for each level, from the pool SHUFFLED by ``seed`` (a frame is written by
    cell and stratum: unshuffled, each level would replay another mix); a pool too small is reused cyclically and the
    report says so (``reused``)."""
    import random

    pool = list(pool)
    random.Random(seed).shuffle(pool)
    out: dict[int, list[Any]] = {}
    n = len(pool)
    for i, level in enumerate(levels):
        out[level] = [pool[(i * per_level + j) % n] for j in range(per_level)] if n else []
    return out


def run_level(
    client: Any,
    units: Sequence[Mapping[str, Any]],
    *,
    level: int,
    model: str,
    label: str,
    read: bool = False,
    max_tokens: int | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> list[Call]:
    parts = run_fanout(
        list(units),
        lambda req: send_unit(
            client,
            req,
            level=level,
            model=model,
            label=label,
            read=read,
            max_tokens=max_tokens,
            clock=clock,
        ),
        k=level,
        thread_name_prefix="linkperf",
    )
    return [c for part in parts for c in part]


def join_ledger(calls: Sequence[Call], records: Iterable[Mapping[str, Any]]) -> int:
    """The gateway's engine-busy and dispatcher-wait times onto the calls, by the unit each call was tagged with."""
    by_unit = {c.unit: c for c in calls}
    n = 0
    for rec in records:
        c = by_unit.get(str(rec.get("unit") or ""))
        if c is None or not rec.get("final", True):
            continue
        c.busy_ms, c.wait_ms = rec.get("busy_ms"), rec.get("wait_ms")
        if c.prompt_tokens is None:
            c.prompt_tokens = rec.get("prompt_tokens")
        if c.completion_tokens is None:
            c.completion_tokens = rec.get("completion_tokens")
        n += 1
    return n


def level_stats(calls: Sequence[Call], level: int, *, cap: int | None = None) -> dict[str, Any]:
    """One level's steady-window throughput (tokens by kind, calls and decisions a second), the in-flight count achieved,
    and the gateway's busy and wait shares where joined."""
    ok = [c for c in calls if c.ok]
    out: dict[str, Any] = {
        "level": level,
        "calls": len(calls),
        "failed": len(calls) - len(ok),
        "above_dispatcher_cap": cap is not None and level > cap,
    }
    if not ok:
        return out
    ends = sorted(c.end for c in ok)
    w0 = ends[min(level, len(ends)) - 1] if len(ends) > level else min(c.start for c in ok)
    w1 = max(c.start for c in ok)
    if w1 <= w0:
        w0, w1 = min(c.start for c in ok), max(c.end for c in ok)
        out["window"] = "whole run (too few calls for a steady window)"
    else:
        out["window"] = "steady"
    span = w1 - w0
    inside = [c for c in ok if w0 <= c.end <= w1]

    def rate(values: Iterable[int | None]) -> float | None:
        vals = [v for v in values if v is not None]
        return None if not vals or span <= 0 else sum(vals) / span

    out.update(
        window_s=round(span, 3),
        calls_per_s=None if span <= 0 else len(inside) / span,
        decisions_per_s=rate(c.decisions for c in inside),
        prompt_tok_per_s=rate(c.prompt_tokens for c in inside),
        completion_tok_per_s=rate(c.completion_tokens for c in inside),
        cached_tok_per_s=rate(c.cached_tokens for c in inside),
        cached_reported=any(c.cached_tokens is not None for c in ok),
        in_flight_achieved=None
        if span <= 0
        else sum(max(0.0, min(c.end, w1) - max(c.start, w0)) for c in ok) / span,
        # the mix each level replayed: read beside its throughput
        prompt_tokens_mean=_mean(c.prompt_tokens for c in ok),
        completion_tokens_mean=_mean(c.completion_tokens for c in ok),
        latency_p50_s=_quantile([c.latency for c in ok], 0.5),
        latency_p90_s=_quantile([c.latency for c in ok], 0.9),
    )
    busy = [c.busy_ms for c in ok if c.busy_ms is not None]
    wait = [c.wait_ms for c in ok if c.wait_ms is not None]
    if busy:
        out["ledger_joined"] = len(busy)
        out["busy_s_mean"] = sum(busy) / len(busy) / 1000
        out["wait_share"] = sum(wait) / max(sum(busy) + sum(wait), 1e-9)
        out["engine_in_flight"] = (
            None if span <= 0 else sum((c.busy_ms or 0) / 1000 for c in inside) / span
        )
    return out


def _mean(values: Iterable[int | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return None if not vals else sum(vals) / len(vals)


def _quantile(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, int(q * len(s)))]


def knee(stats: Sequence[Mapping[str, Any]], *, key: str, tolerance: float) -> dict[str, Any]:
    """Each level's gain in ``key`` over the level before, and the first level whose gain is under ``tolerance`` (fixed by
    the caller beforehand). REPORT-ONLY (R-147-286): where throughput stops rising, never utilization, never a stop."""
    gains = []
    first_flat = None
    prev = None
    for s in sorted(stats, key=lambda x: x["level"]):
        v = s.get(key)
        g = None if prev in (None, 0) or v is None else v / prev - 1
        gains.append({"level": s["level"], key: v, "gain_over_previous": g})
        if g is not None and g < tolerance and first_flat is None:
            first_flat = s["level"]
        prev = v
    return {
        "key": key,
        "tolerance": tolerance,
        "levels": gains,
        "first_level_not_rising": first_flat,
    }


# ------------------------------------------------------------------------------------------------------------- mixes


def prompt_mix(pool: Sequence[Mapping[str, Any]], bins: int, per_bin: int) -> list[dict[str, Any]]:
    """Units binned by prompt length (characters of the messages), ``per_bin`` from each bin, one look each."""
    sized = sorted(pool, key=lambda r: sum(len(m["content"]) for m in r["messages"]))
    if not sized:
        return []
    out = []
    for b in range(bins):
        part = sized[b * len(sized) // bins : (b + 1) * len(sized) // bins]
        out += [{**r, "looks": 1, "mix_bin": b} for r in part[:per_bin]]
    return out


def fit_costs(calls: Sequence[Call]) -> dict[str, Any]:
    """Engine seconds of a call ~ a + b x uncached prompt + c x cached prompt + d x reply tokens, least squares over the
    calls (busy time where the ledger was joined, else latency). REPORT-ONLY: the weights and their fit quality."""
    import numpy as np

    rows = [
        c for c in calls if c.ok and c.prompt_tokens is not None and c.completion_tokens is not None
    ]
    if len(rows) < 8:
        return {"calls": len(rows), "fit": None, "why": "too few calls"}
    cached = [float(c.cached_tokens or 0) for c in rows]
    x = np.array(
        [
            [1.0, float(c.prompt_tokens or 0) - k, k, float(c.completion_tokens or 0)]
            for c, k in zip(rows, cached, strict=True)
        ]
    )
    y = np.array([(c.busy_ms / 1000) if c.busy_ms is not None else c.latency for c in rows])
    cols = [0, 1, 3] if not any(cached) else [0, 1, 2, 3]
    coef, *_ = np.linalg.lstsq(x[:, cols], y, rcond=None)
    pred = x[:, cols] @ coef
    ss_res = float(((y - pred) ** 2).sum())
    ss_tot = float(((y - y.mean()) ** 2).sum()) or 1e-12
    names = ["per_call_s", "per_prompt_token_s", "per_cached_token_s", "per_reply_token_s"]
    weights = {names[c]: float(v) for c, v in zip(cols, coef, strict=True)}
    prompt_s = sum(weights.get("per_prompt_token_s", 0) * r[1] for r in x)
    reply_s = sum(weights.get("per_reply_token_s", 0) * r[3] for r in x)
    return {
        "calls": len(rows),
        "time": "ledger busy" if all(c.busy_ms is not None for c in rows) else "client latency",
        "weights": weights,
        "r2": 1 - ss_res / ss_tot,
        "cached_reported": any(cached),
        "prompt_share_of_modelled_time": prompt_s / max(prompt_s + reply_s, 1e-12),
    }


# ------------------------------------------------------------------------------------------------------- second look


def look_rows(calls: Sequence[Call], reqs: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """One row a pair and request: both looks as read, with the request's cell and stratum (no text)."""
    by_rid: dict[str, dict[int, Call]] = defaultdict(dict)
    for c in calls:
        by_rid[c.rid][c.look] = c
    out = []
    for rid, looks in by_rid.items():
        req = reqs[rid]
        one, two = looks.get(1), looks.get(2)
        if one is None or two is None:
            continue
        for i, key in zip(req["ids"], req.get("pairs") or req["ids"], strict=False):
            a, b = one.read.get(str(i)), two.read.get(str(i))
            if a is None or b is None:
                continue
            out.append(
                {
                    "rid": rid,
                    "pair": key,
                    "cell": req.get("cell"),
                    "stratum": req.get("stratum"),
                    "first": list(a),
                    "second": list(b),
                }
            )
    return out


def look_rates(rows: Sequence[Mapping[str, Any]], *, bar: float = 0.90) -> dict[str, Any]:
    """BY CELL AND STRATUM: pairs heard on both looks; the share whose action flips; the share whose two looks, same
    action, fall on two sides of ``bar``; the share not heard on a look."""
    acc: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for r in rows:
        (a1, c1, f1), (a2, c2, f2) = r["first"], r["second"]
        k = acc[(str(r["cell"]), str(r["stratum"]))]
        k["pairs"] += 1
        if f1 or f2:
            k["unheard"] += 1
            continue
        k["heard"] += 1
        if a1 != a2:
            k["action_flip"] += 1
        elif c1 is not None and c2 is not None and (c1 >= bar) != (c2 >= bar):
            k["bar_crossing"] += 1
    out = {}
    for (cell, stratum), k in sorted(acc.items()):
        heard = k["heard"]
        out[f"{cell}/{stratum}"] = {
            **dict(k),
            "action_flip_rate": None if not heard else k["action_flip"] / heard,
            "bar_crossing_rate": None if not heard else k["bar_crossing"] / heard,
            "wilson95_action_flip": _wilson(k["action_flip"], heard),
        }
    return out


def not_heard(calls: Sequence[Call], reqs: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """BY CELL (REVIEW-FABLE-PROMPTS-r1 P5 a): ids sent, ids not heard, and the compact reader's causes (a decimal comma,
    an echoed bracket, a translated verdict word, a missing line, ...), to be read against today's unheard rate a cell.
    A request of several cells is counted under each of its cells."""
    acc: dict[str, Counter[str]] = defaultdict(Counter)
    for c in calls:
        req = reqs.get(c.rid)
        if req is None or not c.ok:
            continue
        for cell in req.get("cells") or [req.get("cell")]:
            k = acc[str(cell)]
            k["ids_sent"] += len(req["ids"])
            k["ids_not_heard"] += sum(1 for _a, _c, fallback in c.read.values() if fallback)
            for cause, n in c.causes.items():
                k[f"cause.{cause}"] += n
    return {cell: dict(k) for cell, k in sorted(acc.items())}


def _wilson(x: int, n: int, z: float = 1.96) -> list[float] | None:
    if n == 0:
        return None
    p = x / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [max(0.0, c - h), min(1.0, c + h)]


def compare(on: Mapping[str, Any], off: Mapping[str, Any], *, tolerance: float) -> dict[str, Any]:
    """Two second-look readings (prefix caching on, off) side by side by cell and stratum; a difference of a rate
    beyond ``tolerance`` (fixed beforehand) is NAMED for the owner. Report-only."""
    out: dict[str, Any] = {"tolerance": tolerance, "cells": {}}
    for key in sorted(set(on) | set(off)):
        a, b = on.get(key) or {}, off.get(key) or {}
        row: dict[str, Any] = {}
        for rate in ("action_flip_rate", "bar_crossing_rate"):
            x, y = a.get(rate), b.get(rate)
            diff = None if x is None or y is None else y - x
            row[rate] = {"on": x, "off": y, "off_minus_on": diff}
            row[rate]["beyond_tolerance"] = diff is not None and abs(diff) > tolerance
        out["cells"][key] = row
    out["named"] = sorted(
        k for k, r in out["cells"].items() if any(v["beyond_tolerance"] for v in r.values())
    )
    return out


# ------------------------------------------------------------------------------------------- never a warm prompt


def sent_path(out: Path, serve: str) -> Path:
    """The registry of every request id this run has sent under ONE serve. A re-serve restarts the engine and so empties
    its prefix cache: a new serve label starts a new registry."""
    return out / f"sent-{serve}.txt"


def load_sent(path: Path) -> set[str]:
    return set(path.read_text(encoding="utf-8").split()) if path.exists() else set()


def record_sent(path: Path, rids: Iterable[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        for rid in rids:
            fh.write(f"{rid}\n")


def fresh(pool: Sequence[Mapping[str, Any]], sent: set[str]) -> list[Mapping[str, Any]]:
    """The requests NOT yet sent under this serve: with prefix caching on, a prompt sent before is a cache hit, and a
    reading that mixes warm and cold prompts separates no prompt cost from reply cost (T-1 at today's serve: the mix
    reply's 144 prompts were all in the old sweep's slice; its reply fit read r2 0.30)."""
    return [r for r in pool if str(r["rid"]) not in sent]


def calls_json(calls: Sequence[Call]) -> list[dict[str, Any]]:
    return [{**asdict(c), "read": {k: list(v) for k, v in c.read.items()}} for c in calls]


def ledger_records(root: Path, unit_prefix: str) -> list[dict[str, Any]]:
    """The run root's gateway rows of this tool's units (``KM_GATEWAY_LEDGER_DIR`` = the run root). The process's own
    buffered rows are flushed first (T-1 at today's serve joined 128 of 144 before the buffer reached the file)."""
    gateway_ledger.flush()
    return [
        r for r in gateway_ledger.read(root) if str(r.get("unit") or "").startswith(unit_prefix)
    ]
