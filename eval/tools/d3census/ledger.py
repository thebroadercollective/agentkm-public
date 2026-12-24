"""F-CENSUS read A1 — the gateway ledger (design: docs/plans/session-142/d3/CENSUS-DESIGN.md, section 2).

    python -m d3census.ledger --root <ledger root> --list-days
    python -m d3census.ledger --root <ledger root> --days 2026-10-23 2026-10-24 ... --out <file>

Bounded by construction: it reads only the day directories NAMED (there is no "all days" switch; a day is a date),
keeps counters only, and prints nothing but counts and code-shaped tokens — never a unit id, a document id or an
error text (the ledger holds no bodies). No network, no database, no model.

One record is one attempt. A record that cannot be read — a cut line, a line that is not an object, a field of the
wrong type — is COUNTED and skipped, never fatal; when any was skipped, or the writer itself dropped records, the
first output line says that every count is a lower bound.

Three kinds of seconds, summed over the calls that returned and named for what they are (review r2, finding 7):
``latency_s_with_queue_wait`` sums ``latency_ms``, which INCLUDES the dispatcher's queue wait;
``busy_s_engine_service`` sums ``busy_ms`` (grant to forward end: the engine's service time); ``wait_s_dispatcher_queue``
sums ``wait_ms`` (start to grant). The writer books busy and wait null when unknown and older records lack them: such
a call is left out of that sum, never counted as zero, and each sum prints the number of calls it covers.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from km.common.jsonl import jsonl_lines

from . import NON_CODE, code, whole

__all__ = ["NON_CODE", "Cell", "Scan", "list_days", "main", "render", "scan", "unit_head"]

#: a route is a generation route (a decision site's call) when it carries either mark
ROUTE_MARKS = ("chat", "completions")
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass
class Cell:
    calls: int = 0
    attempts: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latencies: list[float] = field(default_factory=list)
    busy: list[float] = field(default_factory=list)
    waits: list[float] = field(default_factory=list)
    outcomes: Counter[str] = field(default_factory=Counter)
    days: set[str] = field(default_factory=set)


@dataclass
class Scan:
    cells: dict[tuple[str, str, str, str], Cell] = field(default_factory=dict)
    by_day: dict[tuple[str, str, str], Cell] = field(default_factory=dict)
    files: int = 0
    lines: int = 0
    blank: int = 0
    malformed: Counter[str] = field(default_factory=Counter)
    dropped: int = 0
    missing_days: list[str] = field(default_factory=list)
    other_routes: Counter[str] = field(default_factory=Counter)


def unit_head(unit: object) -> str:
    """The stable head of a unit id: the part before the first ``:`` — nothing when the id has none (a bare document
    or item id would make one group per id and print it), and never a head that is not a code-shaped token."""
    if not isinstance(unit, str) or ":" not in unit:
        return ""
    return code(unit.split(":", 1)[0])


def list_days(root: Path) -> list[str]:
    """The day directories under ``root`` — names only."""
    return sorted(p.name for p in root.iterdir() if p.is_dir() and DAY.match(p.name))


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _add(
    cell: Cell,
    day: str,
    rec: dict[str, object],
    nums: tuple[int, int, float | None, float | None, float | None],
) -> None:
    cell.attempts += 1
    if not rec.get("final"):
        return
    cell.calls += 1
    cell.days.add(day)
    cell.outcomes[f"{code(rec.get('outcome'))}/{code(rec.get('finish_reason'))}"] += 1
    if rec.get("outcome") == "ok":
        cell.prompt_tokens += nums[0]
        cell.completion_tokens += nums[1]
        for value, into in zip(nums[2:], (cell.latencies, cell.busy, cell.waits), strict=True):
            if value is not None:
                into.append(value)


def scan(root: Path, days: Sequence[str]) -> Scan:
    s = Scan()
    for day in days:
        day_dir = root / day
        if not day_dir.is_dir():
            s.missing_days.append(day)
            continue
        for path in sorted(day_dir.glob("*.jsonl")):
            s.files += 1
            for line in jsonl_lines(path.read_text(encoding="utf-8", errors="replace")):
                s.lines += 1
                if not line.strip():
                    s.blank += 1
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    s.malformed["not_json"] += 1
                    continue
                if not isinstance(rec, dict):
                    s.malformed["not_object"] += 1
                    continue
                pt, ct = whole(rec.get("prompt_tokens")), whole(rec.get("completion_tokens"))
                dropped = whole(rec.get("dropped_since_last"))
                raw = [rec.get(k) for k in ("latency_ms", "busy_ms", "wait_ms")]
                lat, busy, wait = (None if v is None else _number(v) for v in raw)
                route = rec.get("route")
                if (
                    pt is None
                    or ct is None
                    or dropped is None
                    or any(
                        v is not None and n is None
                        for v, n in zip(raw, (lat, busy, wait), strict=True)
                    )
                    or not isinstance(route, str | None)
                ):
                    s.malformed["bad_field"] += 1
                    continue
                s.dropped += dropped
                if not any(mark in (route or "") for mark in ROUTE_MARKS):
                    s.other_routes[code(route)] += 1
                    continue
                model, purpose = code(rec.get("model")), code(rec.get("purpose"))
                key = (model, purpose, code(rec.get("stage")), unit_head(rec.get("unit")))
                nums = (pt, ct, lat, busy, wait)
                _add(s.cells.setdefault(key, Cell()), day, rec, nums)
                _add(s.by_day.setdefault((day, model, purpose), Cell()), day, rec, nums)
    return s


def _cell_text(c: Cell) -> str:
    lat = c.latencies
    median = statistics.median(lat) if lat else "n/a"
    return (
        f"calls {c.calls} attempts {c.attempts} prompt_tokens {c.prompt_tokens} completion_tokens "
        f"{c.completion_tokens} latency_s_with_queue_wait {sum(lat) / 1000:.1f} on {len(lat)} calls "
        f"busy_s_engine_service {sum(c.busy) / 1000:.1f} on {len(c.busy)} calls wait_s_dispatcher_queue "
        f"{sum(c.waits) / 1000:.1f} on {len(c.waits)} calls latency_ms_median {median} outcomes "
        f"{json.dumps(dict(sorted(c.outcomes.items())))}"
    )


def render(s: Scan) -> list[str]:
    malformed = sum(s.malformed.values())
    complete = malformed == 0 and s.dropped == 0 and not s.missing_days
    lines = [
        f"census-ledger scan | files {s.files} lines {s.lines} blank {s.blank} malformed records {malformed} "
        f"{json.dumps(dict(sorted(s.malformed.items())))} records the writer dropped {s.dropped} missing days "
        f"{len(s.missing_days)} complete {complete}"
        + ("" if complete else " (the counts below are LOWER BOUNDS)")
    ]
    lines.append(
        "census-ledger routes not counted | "
        + (json.dumps(dict(sorted(s.other_routes.items()))) if s.other_routes else "none")
        + " (records on a route that is not a generation route)"
    )
    for key in sorted(s.cells):
        c = s.cells[key]
        lines.append(
            f"census-ledger model={key[0]} purpose={key[1]} stage={key[2]} unit={key[3]} | {_cell_text(c)} "
            f"days {len(c.days)}"
        )
    for day, model, purpose in sorted(s.by_day):
        lines.append(
            f"census-ledger day {day} model={model} purpose={purpose} | "
            f"{_cell_text(s.by_day[(day, model, purpose)])}"
        )
    return lines


def _day(value: str) -> str:
    if not DAY.match(value):
        raise argparse.ArgumentTypeError(f"not a day directory name (YYYY-MM-DD): {value!r}")
    return value


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument(
        "--days", nargs="+", type=_day, help="the day directories to read (dates; never 'all')"
    )
    ap.add_argument(
        "--list-days", action="store_true", help="print the day directory names and stop"
    )
    ap.add_argument("--out", type=Path)
    ns = ap.parse_args(argv)
    if not ns.root.is_dir():
        ap.error(f"--root is not a directory: {ns.root}")
    if ns.list_days:
        print("\n".join(list_days(ns.root)))
        return 0
    if not ns.days or ns.out is None:
        ap.error("--days and --out are required for a read")
    out = ns.out.resolve()  # the output path is resolved before anything else
    result = scan(ns.root, ns.days)
    out.write_text("\n".join(render(result)) + "\n", encoding="utf-8")
    print(
        "CENSUS-LEDGER-DONE",
        len(result.cells),
        "groups",
        sum(result.malformed.values()),
        "malformed",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
