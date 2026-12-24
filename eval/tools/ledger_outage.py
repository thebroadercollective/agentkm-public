"""OI-650 (1): the gateway-LEDGER outage reader — a REPORT-ONLY leg-end line, never a verdict.

WHY: the serve-identity guard (``scripts/w9/serve_guard_canon.py`` via ``scripts/s123/rehearsal_common.identity_verdict``
and ``oi433_arms.identity_moved``) compares the engine-reported serve record at a leg's START and END. An engine that is
restarted INSIDE the leg on the same weights reads identical at both ends, so the guard cannot see it (session 129,
OI-631 leg V2-r1: km-extract-2 returned six HTTP 500s at 05:24:44Z and served nothing until 05:41:10Z, the identity
verdict read ``void []``, and the job-level "failed 0" was correct because the client's retries absorbed the 500s). The
attempt-level outcomes are only in the gateway ledger (``km.common.gateway_ledger``: one JSON record per ATTEMPT under
``<root>/<YYYY-MM-DD>/<host>-<pid>.jsonl``). This module reads it.

WHAT IT READS, per ENGINE (the dispatcher's placement: the record's ``upstream["x-km-endpoint"]``, else its ``engine``
field, else ``unattributed:<model>``; the record's ``model`` is the client's PRE-PLACEMENT name, OI-580 — never the engine):
  * attempts, OK attempts, non-OK attempts by class (``status:<code>`` / ``timeout`` / ``transport`` / ``refused``) and
    how many of the non-OK were FINAL (a call that failed after its retries) — every attempt counted, retried ones too;
  * the first and last OK response, and the LONGEST gap with no OK response, the window's edges included (a gap is the
    span between consecutive anchors: the window start, every OK response, the window end);
  * OUTAGE lines (below).

THE OUTAGE RULE (documented thresholds; module constants, never a verdict input):
  * ``burst``: at least :data:`BURST_N` non-OK attempts on ONE engine inside any :data:`BURST_WINDOW_S`-second span;
  * ``gap``: a no-OK gap on one engine longer than :data:`GAP_S` seconds during which EITHER that engine recorded at least
    one non-OK attempt, OR a SIBLING engine (one that served the same requested ``model`` alias somewhere in the window —
    the dispatcher could have placed the work on either) answered at least :data:`SIBLING_OK_MIN` OK responses. The
    sibling clause is what separates an outage from an idle engine: an idle gap has no demand anywhere, an outage gap has
    demand served elsewhere.
  CALIBRATION, and what it does NOT show (Fable branch review r1 MINOR-2):
  * TWO-ENGINE shape (committed probe ``eval/reports/session-130/tools/probe_oi631_gaps.out``): over the six OI-631 effect
    legs the natural longest no-OK gap per extract engine is 47-86 s with at most 8 sibling OK responses inside it, except
    V2-r1's km-extract-2 (987 s, 100 sibling OK, 6 non-OK) — the outage. Here ``GAP_S`` 300 is 3.5x the natural maximum.
  * SINGLE-ENGINE shape (``probe_v608_chunks.out``, the nine V608 km-ocr chunk roots at width 1): the natural longest no-OK
    gap is 72-346 s — two quiet chunks carry 319 s and 346 s, ABOVE ``GAP_S``. They print no OUTAGE line ONLY because the
    DEMAND clause has nothing to fire on (no non-OK, no sibling), never because ``GAP_S`` clears a single-engine idle gap.
    A single-engine gap therefore reads as an outage only through a non-OK attempt inside it.
  * ``BURST_N`` 3 has NO observed natural background: every one of the 13 quiet legs above carries ZERO non-OK attempts, so
    its separation rests on 0 (quiet) vs 6 / 10 (the two outages) only. 3 equals ONE call's full retry exhaustion
    (``attempts_total`` 3): a single call that fails all its attempts inside 60 s prints an OUTAGE burst line.
  Report-only, so these constants stay as stated; a reader must not take either as a measured noise floor.

  A TRUNCATED ledger (Fable r1 MINOR-1): the writer stamps ``dropped_since_last`` on the first record it keeps after a buffer
  overflow, "so a reader can never mistake a truncated ledger for a clean one" (``km.common.gateway_ledger``). The reader
  sums it over the window (``dropped``), prints it on the header and an ``INCOMPLETE`` line, and then never prints the quiet
  line. A pid-filtered read that finds NO record prints ``unobserved`` (MINOR-4), never the quiet line either.

REPORT-ONLY (OI-650: "report-only first"; CLAUDE.md "a diagnostic is not a gate"): the reader returns counts and prints
lines; no exit code, void, STOP or verdict reads it, and it never prints a pass/fail word. Read-only: it opens ledger files
for reading and nothing else (no database, no network, no model plane).

    python eval/tools/ledger_outage.py --ledger <root> [--since ISO] [--until ISO] [--pid N ...] [--json OUT]
Exit codes: 0 read (whatever it found), 2 usage / an unreadable root.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

#: a no-OK gap longer than this many seconds is an OUTAGE when it carries demand (see the module docstring)
GAP_S = 300.0
#: sibling OK responses inside a gap that show demand existed while this engine served nothing
SIBLING_OK_MIN = 10
#: non-OK attempts on one engine ...
BURST_N = 3
#: ... inside this many seconds
BURST_WINDOW_S = 60.0

#: the ledger stamps ``epoch`` rounded to the millisecond (``round(now, 3)``), so a window bound is widened by this much:
#: an attempt made within half a millisecond of the bound must not be dropped by the rounding
EPOCH_RESOLUTION_S = 0.001

THRESHOLDS = {
    "gap_s": GAP_S,
    "sibling_ok_min": SIBLING_OK_MIN,
    "burst_n": BURST_N,
    "burst_window_s": BURST_WINDOW_S,
}


def parse_utc(text: str) -> float:
    """An ISO-8601 instant -> epoch seconds; a value without an offset is UTC (``Z`` accepted)."""
    s = text.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    t = dt.datetime.fromisoformat(s)
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.UTC)
    return t.timestamp()


def iso(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    return (
        dt.datetime.fromtimestamp(epoch, tz=dt.UTC)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def engine_of(rec: Mapping[str, Any]) -> str:
    """The ENGINE an attempt was placed on: ``x-km-endpoint`` (the dispatcher's stamp), else the record's ``engine``
    field, else ``unattributed:<model>`` (a transport failure carries no response headers)."""
    up = rec.get("upstream")
    if isinstance(up, Mapping) and up.get("x-km-endpoint"):
        return str(up["x-km-endpoint"])
    if rec.get("engine"):
        return str(rec["engine"])
    return f"unattributed:{rec.get('model')}"


def outcome_class(rec: Mapping[str, Any]) -> str:
    """``ok`` or the non-OK class: ``status:<code>`` / ``timeout`` / ``transport`` / ``refused`` (the ledger's closed
    OUTCOMES vocabulary; an unknown outcome is reported under its own name, never folded into ok)."""
    out = str(rec.get("outcome"))
    if out == "status":
        return f"status:{rec.get('status')}"
    return out


def read_records(
    ledger_root: Path,
    *,
    since: float | None = None,
    until: float | None = None,
    pids: Sequence[int] | None = None,
) -> list[dict[str, Any]]:
    """The ledger records under ``ledger_root`` with ``since <= epoch <= until`` (and ``pid`` in ``pids`` when given),
    oldest first, both bounds widened by :data:`EPOCH_RESOLUTION_S`. Day directories BEFORE the widened start are skipped
    by name; no day directory after the window is skipped, because a record's directory is its FLUSH date (never earlier
    than its epoch, possibly later — Fable r1 NIT-2): the epoch filter alone bounds the end."""
    from km.common import gateway_ledger

    def day(e: float) -> str:
        return dt.datetime.fromtimestamp(e, tz=dt.UTC).strftime("%Y-%m-%d")

    want = set(int(p) for p in pids) if pids else None
    out: list[dict[str, Any]] = []
    for rec in gateway_ledger.read(
        ledger_root,
        since=day(since - EPOCH_RESOLUTION_S) if since is not None else None,
    ):
        try:
            e = float(rec["epoch"])
        except (KeyError, TypeError, ValueError):
            continue
        if since is not None and e < since - EPOCH_RESOLUTION_S:
            continue
        if until is not None and e > until + EPOCH_RESOLUTION_S:
            continue
        if want is not None and rec.get("pid") not in want:
            continue
        if rec.get("outcome") == "replayed":
            continue  # OI-1323 (b): a replayed answer sent nothing to any engine — no evidence of an outage either way
        out.append(rec)
    out.sort(key=lambda r: float(r["epoch"]))
    return out


def _gaps(anchors: list[float]) -> list[tuple[float, float]]:
    return [(anchors[i], anchors[i + 1]) for i in range(len(anchors) - 1)]


def _max_in_window(times: list[float], width: float) -> tuple[int, float | None]:
    """The most events inside any span of ``width`` seconds, and the span's first event."""
    best, start, j = 0, None, 0
    for i in range(len(times)):
        while times[i] - times[j] > width:
            j += 1
        if i - j + 1 > best:
            best, start = i - j + 1, times[j]
    return best, start


def analyse(
    records: Iterable[Mapping[str, Any]],
    *,
    since: float | None = None,
    until: float | None = None,
    thresholds: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Per-engine counts, the longest no-OK gap and the OUTAGE findings (report-only). The window is
    [``since``, ``until``] when given, else the records' own extent."""
    th = {**THRESHOLDS, **(thresholds or {})}
    recs = sorted(records, key=lambda r: float(r["epoch"]))
    if not recs:
        return {
            "window": {"since": iso(since), "until": iso(until)},
            "thresholds": th,
            "records": 0,
            "dropped": 0,
            "engines": {},
            "outages": [],
        }
    first, last = float(recs[0]["epoch"]), float(recs[-1]["epoch"])
    lo = (
        min(since, first) if since is not None else first
    )  # a record inside the rounding margin widens the window
    hi = max(until, last) if until is not None else last
    by_engine: dict[str, list[Mapping[str, Any]]] = {}
    models: dict[str, set[str]] = {}
    for r in recs:
        e = engine_of(r)
        by_engine.setdefault(e, []).append(r)
        models.setdefault(e, set()).add(str(r.get("model")))
    ok_times = {
        e: [float(r["epoch"]) for r in rs if outcome_class(r) == "ok"]
        for e, rs in by_engine.items()
    }
    engines: dict[str, Any] = {}
    outages: list[dict[str, Any]] = []
    for e in sorted(by_engine):
        rs = by_engine[e]
        classes = Counter(outcome_class(r) for r in rs)
        nonok = [r for r in rs if outcome_class(r) != "ok"]
        nonok_t = [float(r["epoch"]) for r in nonok]
        siblings = sorted(x for x in by_engine if x != e and models[x] & models[e])
        sib_ok = sorted(t for x in siblings for t in ok_times[x])
        oks = ok_times[e]
        spans = _gaps([lo, *oks, hi])
        gaps = []
        for i, (a, b) in enumerate(spans):
            if not oks:
                edge = "whole-window"
            elif i == 0:
                edge = "leading"
            elif i == len(spans) - 1:
                edge = "trailing"
            else:
                edge = "interior"
            gaps.append(
                {
                    "start": a,
                    "end": b,
                    "seconds": round(b - a, 3),
                    "nonok_inside": sum(1 for t in nonok_t if a <= t <= b),
                    "sibling_ok_inside": sum(1 for t in sib_ok if a < t < b),
                    "edge": edge,
                }
            )
        longest = max(gaps, key=lambda g: g["seconds"])
        burst_n, burst_at = _max_in_window(nonok_t, float(th["burst_window_s"]))
        engines[e] = {
            "attempts": len(rs),
            "ok": classes.get("ok", 0),
            "nonok": len(nonok),
            "nonok_by_class": {k: v for k, v in sorted(classes.items()) if k != "ok"},
            "nonok_final": sum(1 for r in nonok if r.get("final")),
            "models": sorted(models[e]),
            "siblings": siblings,
            "first_ok": iso(oks[0]) if oks else None,
            "last_ok": iso(oks[-1]) if oks else None,
            "longest_gap": {**longest, "start": iso(longest["start"]), "end": iso(longest["end"])},
            "max_nonok_in_burst_window": burst_n,
        }
        if burst_n >= int(th["burst_n"]):
            outages.append(
                {
                    "engine": e,
                    "kind": "burst",
                    "nonok": burst_n,
                    "at": iso(burst_at),
                    "classes": engines[e]["nonok_by_class"],
                }
            )
        for g in gaps:
            demand = g["nonok_inside"] >= 1 or g["sibling_ok_inside"] >= int(th["sibling_ok_min"])
            if g["seconds"] > float(th["gap_s"]) and demand:
                outages.append(
                    {
                        "engine": e,
                        "kind": "gap",
                        "start": iso(g["start"]),
                        "end": iso(g["end"]),
                        "seconds": g["seconds"],
                        "edge": g["edge"],
                        "nonok_inside": g["nonok_inside"],
                        "sibling_ok_inside": g["sibling_ok_inside"],
                    }
                )
    return {
        "window": {"since": iso(lo), "until": iso(hi)},
        "thresholds": th,
        "records": len(recs),
        "dropped": sum(int(r.get("dropped_since_last") or 0) for r in recs),
        "engines": engines,
        "outages": outages,
    }


def render(res: Mapping[str, Any], label: str = "", pids: Sequence[int] | None = None) -> list[str]:
    """The report lines (``LEDGER ...``). REPORT-ONLY: counts and OUTAGE findings, never a pass/fail word. The quiet line
    is printed ONLY when the read saw records and the writer dropped none; ``pids`` (a pid-filtered read) turns a read
    with no record into ``unobserved``."""
    tag = f" {label}" if label else ""
    th = res["thresholds"]
    dropped = int(res.get("dropped") or 0)
    out = [
        f"LEDGER{tag} REPORT-ONLY window {res['window']['since']} .. {res['window']['until']} records "
        f"{res['records']} dropped {dropped} (OUTAGE = burst >= {th['burst_n']} non-OK in {th['burst_window_s']:g} s, or a no-OK gap "
        f"> {th['gap_s']:g} s carrying a non-OK or >= {th['sibling_ok_min']} sibling OK; never a verdict)"
    ]
    for e, x in res["engines"].items():
        g = x["longest_gap"]
        out.append(
            f"LEDGER{tag} engine {e}: attempts {x['attempts']} ok {x['ok']} non-OK {x['nonok']} "
            f"{json.dumps(x['nonok_by_class'], sort_keys=True)} (final {x['nonok_final']}); longest no-OK gap "
            f"{g['seconds']:.0f} s {g['start']} .. {g['end']} ({g['edge']}; non-OK inside {g['nonok_inside']}, "
            f"sibling OK inside {g['sibling_ok_inside']}); siblings {x['siblings']}"
        )
    for o in res["outages"]:
        if o["kind"] == "burst":
            out.append(
                f"LEDGER{tag} OUTAGE engine {o['engine']} burst: {o['nonok']} non-OK within "
                f"{th['burst_window_s']:g} s from {o['at']} {json.dumps(o['classes'], sort_keys=True)}"
            )
        else:
            out.append(
                f"LEDGER{tag} OUTAGE engine {o['engine']} gap: no OK response for {o['seconds']:.0f} s "
                f"{o['start']} .. {o['end']} ({o['edge']}; non-OK inside {o['nonok_inside']}, sibling OK inside "
                f"{o['sibling_ok_inside']})"
            )
    if dropped:
        out.append(
            f"LEDGER{tag} INCOMPLETE: {dropped} attempt(s) dropped by the writer (dropped_since_last) — the counts above "
            "are lower bounds and a missing OUTAGE line is not a quiet reading"
        )
    if pids and not res["records"]:
        out.append(
            f"LEDGER{tag} unobserved (0 records from this process, pid {','.join(str(p) for p in pids)}) — the leg's "
            "calls are not in this read; not a quiet reading"
        )
    elif not res["outages"] and not dropped:
        out.append(f"LEDGER{tag} no OUTAGE line (report-only)")
    return out


def leg_report(
    ledger_root: Path,
    *,
    since: float | None,
    until: float | None,
    pids: Sequence[int] | None = None,
) -> dict[str, Any]:
    """For a leg-end guard: the analysis + its rendered lines, NEVER raising (a reader error is reported as
    ``{"error": <type name>}`` — the guard it rides on must not change because the ledger could not be read)."""
    try:
        res = analyse(
            read_records(Path(ledger_root), since=since, until=until, pids=pids),
            since=since,
            until=until,
        )
        return {**res, "ledger": str(ledger_root), "lines": render(res, pids=pids)}
    except Exception as exc:  # noqa: BLE001 — a report-only line must never break the leg it reports on
        return {
            "ledger": str(ledger_root),
            "error": type(exc).__name__,
            "lines": [f"LEDGER REPORT-ONLY unreadable: {type(exc).__name__}"],
        }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ledger_outage", description=__doc__)
    ap.add_argument(
        "--ledger", required=True, help="the gateway ledger root (<root>/<YYYY-MM-DD>/*.jsonl)"
    )
    ap.add_argument("--since", default=None, help="window start, ISO-8601 (UTC if no offset)")
    ap.add_argument("--until", default=None, help="window end, ISO-8601 (UTC if no offset)")
    ap.add_argument("--pid", type=int, action="append", default=[], help="only these writer pids")
    ap.add_argument("--label", default="", help="a label printed on every line (e.g. the leg name)")
    ap.add_argument("--json", default=None, help="also write the analysis as JSON here")
    a = ap.parse_args(argv)
    root = Path(a.ledger)
    if not root.is_dir():
        print(f"ledger_outage: no ledger directory at {root}", file=sys.stderr)
        return 2
    try:
        since = parse_utc(a.since) if a.since else None
        until = parse_utc(a.until) if a.until else None
    except ValueError as exc:
        print(f"ledger_outage: {exc}", file=sys.stderr)
        return 2
    if since is not None and until is not None and until < since:
        print("ledger_outage: --until is before --since", file=sys.stderr)
        return 2
    res = analyse(
        read_records(root, since=since, until=until, pids=a.pid or None), since=since, until=until
    )
    for line in render(res, a.label, pids=a.pid or None):
        print(line)
    if a.json:
        Path(a.json).write_text(json.dumps(res, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
