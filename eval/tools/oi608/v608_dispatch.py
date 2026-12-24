"""OI-608 V608 — the figpilot-style JUDGEMENT DISPATCH LOG (an ADDITIONAL record only: the meter of record reads the
items-checked log, eval/tools/oi608/v608_items.py, lane V2's contract) and its ITEMS-CHECKED count (plan eval/reports/session-128/v608/PLAN.txt r1 s3
METER OF RECORD; owner R-128-2: an agent judgement counts ONE call per ITEM CHECKED). The pattern is figpilot's
(eval/tools/figpilot/batches.py ``append_dispatch`` + its meter's M4 ``dispatch_items``).

THE CONTRACT WITH THE LEG'S METER (lane V2; the controller reconciles):
  path     eval/reports/session-128/v608/runs/dispatch-log.tsv  (gitignored with V2's runs dir, LANE-RULES 11)
  columns  utc  role  model  batch_id  items_checked  api_requests  meter_total_before   (figpilot.common.DISPATCH_COLUMNS,
           byte-identical header, tab-separated, one header line)
  rows     one per dispatched agent run, appended BEFORE the dispatch (and only after the meter admitted ``items_checked``);
           ``items_checked`` = the rows of the batch file the run rates (a review run = ONE); ``api_requests`` is
           ``pending`` until filled from the finished run (INFORMATION only — never the counted unit)
  M4       sum(items_checked) over every row (``items_total``; figpilot.meter.dispatch_items reads the same file to the
           same number — a test pins it). A malformed row RAISES, never skipped.
ROLES: rater-A / rater-B / rater-C (claude-opus-5-5, agent type oi608-rater), adjudicator (claude-fable-5-1, agent type
oi608-adjudicator), review (claude-fable-5-1, one item per run), and ``rehearsal:<role>`` for the C5 rehearsal batches.

    python eval/tools/oi608/v608_dispatch.py log --role rater-A --batch-id A-001 --batch-file <blind>/batch-001.json \
        --meter-total-before <T>
    python eval/tools/oi608/v608_dispatch.py log-reviews --count 3 --ids plan-r1,v1-r1,v2-r1 --meter-total-before <T>
    python eval/tools/oi608/v608_dispatch.py record --batch-id A-001 --api-requests 4
    python eval/tools/oi608/v608_dispatch.py total
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

if (
    str(Path(__file__).resolve().parents[1]) not in sys.path
):  # run as a script: eval/tools on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from oi608 import v608_common as vc  # noqa: E402

DISPATCH_LOG = vc.REPO / "eval" / "reports" / "session-128" / "v608" / "runs" / "dispatch-log.tsv"
#: figpilot.common.DISPATCH_COLUMNS, spelled here so this module imports nothing from figpilot (a test pins them equal)
DISPATCH_COLUMNS = (
    "utc",
    "role",
    "model",
    "batch_id",
    "items_checked",
    "api_requests",
    "meter_total_before",
)
OPUS = "claude-opus-5-5"
FABLE = "claude-fable-5-1"
ROLE_MODEL = {
    "rater-A": OPUS,
    "rater-B": OPUS,
    "rater-C": OPUS,
    "adjudicator": FABLE,
    "review": FABLE,
}
ROLE_AGENT = {
    "rater-A": "oi608-rater",
    "rater-B": "oi608-rater",
    "rater-C": "oi608-rater",
    "adjudicator": "oi608-adjudicator",
}
REHEARSAL_PREFIX = "rehearsal:"


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_rows(log: Path = DISPATCH_LOG) -> list[dict[str, str]]:
    if not log.exists():
        return []
    with open(log, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter="\t"))
    for i, r in enumerate(rows, start=2):
        if tuple(r.keys()) != DISPATCH_COLUMNS:
            raise ValueError(f"{log}: header is not {DISPATCH_COLUMNS}")
        if None in r.values():
            raise ValueError(f"{log}:{i}: short row")
    return rows


def _write(rows: list[dict[str, str]], log: Path) -> None:
    log.parent.mkdir(parents=True, exist_ok=True)
    tmp = log.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(
            fh, fieldnames=list(DISPATCH_COLUMNS), delimiter="\t", lineterminator="\n"
        )
        w.writeheader()
        w.writerows(rows)
    tmp.replace(log)


def batch_rows(batch_file: Path) -> int:
    """The items a run checks = the rows of the batch file it rates."""
    return len(json.loads(Path(batch_file).read_text(encoding="utf-8"))["rows"])


def append(
    role: str,
    batch_id: str,
    items_checked: int,
    meter_total_before: float,
    log: Path = DISPATCH_LOG,
    utc: str | None = None,
) -> dict[str, str]:
    base = role[len(REHEARSAL_PREFIX) :] if role.startswith(REHEARSAL_PREFIX) else role
    if base not in ROLE_MODEL:
        raise ValueError(f"unknown role {role!r}")
    if items_checked < 1:
        raise ValueError("items_checked must be >= 1 (a review run is ONE item)")
    if base == "review" and items_checked != 1:
        raise ValueError("a review run counts ONE item checked (R-128-2)")
    if base != "review" and items_checked > vc.BATCH_SIZE:
        raise ValueError(f"a judgement batch holds at most {vc.BATCH_SIZE} items")
    rows = read_rows(log)
    if any(r["batch_id"] == batch_id for r in rows):
        raise ValueError(
            f"batch {batch_id} is already logged (a re-dispatch takes a NEW batch id and is counted again)"
        )
    row = {
        "utc": utc or utc_now(),
        "role": role,
        "model": ROLE_MODEL[base],
        "batch_id": batch_id,
        "items_checked": str(items_checked),
        "api_requests": "pending",
        "meter_total_before": f"{meter_total_before:.0f}",
    }
    _write(rows + [row], log)
    return row


def log_reviews(
    count: int, ids: list[str], meter_total_before: float, log: Path = DISPATCH_LOG
) -> list[dict[str, str]]:
    if count < 0 or (ids and len(ids) != count):
        raise ValueError(f"--count {count} does not match {len(ids)} ids")
    names = ids or [f"review-pre-{i}" for i in range(1, count + 1)]
    have = {r["batch_id"] for r in read_rows(log)}
    dup = [n for n in names if n in have]
    if dup:
        raise ValueError(f"already logged: {dup}")
    return [append("review", n, 1, meter_total_before, log) for n in names]


def record_requests(batch_id: str, api_requests: int, log: Path = DISPATCH_LOG) -> None:
    rows = read_rows(log)
    hit = [r for r in rows if r["batch_id"] == batch_id]
    if len(hit) != 1:
        raise ValueError(f"batch {batch_id}: {len(hit)} rows in the dispatch log")
    if api_requests < 0:
        raise ValueError("api_requests must be >= 0")
    hit[0]["api_requests"] = str(api_requests)
    _write(rows, log)


def items_total(log: Path = DISPATCH_LOG) -> dict[str, int]:
    """M4: {items_checked, api_requests, rows} — the judgement calls of record (R-128-2). A malformed row RAISES."""
    items = reqs = 0
    rows = read_rows(log)
    for i, r in enumerate(rows, start=2):
        try:
            it = int(r["items_checked"])
            rq = int(r["api_requests"]) if r["api_requests"] not in ("", "pending") else 0
        except ValueError as e:
            raise ValueError(f"{log}:{i}: {e}") from e
        if it < 0 or rq < 0:
            raise ValueError(f"{log}:{i}: negative count")
        items, reqs = items + it, reqs + rq
    return {"items_checked": items, "api_requests": reqs, "rows": len(rows)}


def by_role(log: Path = DISPATCH_LOG) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in read_rows(log):
        out[r["role"]] = out.get(r["role"], 0) + int(r["items_checked"])
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi608-v608-dispatch", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    lg = sub.add_parser("log", help="append ONE dispatch row (after the meter admitted its items)")
    lg.add_argument("--role", required=True)
    lg.add_argument("--batch-id", required=True)
    g = lg.add_mutually_exclusive_group(required=True)
    g.add_argument("--items", type=int)
    g.add_argument("--batch-file", help="count the items as the batch file's rows")
    lg.add_argument("--meter-total-before", type=float, required=True)
    lr = sub.add_parser("log-reviews")
    lr.add_argument("--count", type=int, required=True)
    lr.add_argument("--ids", default="")
    lr.add_argument("--meter-total-before", type=float, required=True)
    rq = sub.add_parser("record")
    rq.add_argument("--batch-id", required=True)
    rq.add_argument("--api-requests", type=int, required=True)
    tot = sub.add_parser("total")
    for sp in (lg, lr, rq, tot):
        sp.add_argument("--log", default=str(DISPATCH_LOG))
    a = ap.parse_args(argv)
    log = Path(a.log)
    try:
        if a.cmd == "log":
            n = a.items if a.items is not None else batch_rows(Path(a.batch_file))
            print(
                f"[v608-dispatch] appended {json.dumps(append(a.role, a.batch_id, n, a.meter_total_before, log))}"
            )
        elif a.cmd == "log-reviews":
            rows = log_reviews(
                a.count, [x for x in a.ids.split(",") if x], a.meter_total_before, log
            )
            print(f"[v608-dispatch] log-reviews appended={len(rows)} items_checked={len(rows)}")
        elif a.cmd == "record":
            record_requests(a.batch_id, a.api_requests, log)
            print(f"[v608-dispatch] {a.batch_id} api_requests={a.api_requests}")
        else:
            print(json.dumps({**items_total(log), "by_role": by_role(log)}, sort_keys=True))
    except ValueError as e:
        print(f"[v608-dispatch] REFUSED: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
