#!/usr/bin/env python3
"""OI-629 Row 4 — the drive's METER: model-call ATTEMPTS charged to the added S129Z documents (PLAN.txt r3 Row 4). READ ONLY.

Counts every gateway FILE-ledger row (/srv/km/derived/gateway-ledger/<day>/*.jsonl — one row per ATTEMPT, retries included) whose
doc_id is one of the S129Z documents in km (resolved by sha from the committed staging TSVs) and whose ts >= T0. Corpus-wide steps
that carry no doc_id (cluster, contradict, page regeneration) are NOT counted (stated in PLAN Row 4 and Q1). Pause line: 600 while
only the pilot is in (phase "pilot"), 2,200 in all (phase "test"). Exit 20 = the line is crossed: the runline then HOLDS every
added document with an open job (`km jobs hold --apply`, R-122-32 — a pause at each document's next claim; running calls finish;
no failure, no attempt charge).

Modes:  t0 [--phase pilot]   record T0 (UTC) in the state file (refuses to overwrite)
        phase test           mark the test submit (the line moves to 2,200)
        line <N> --reason R  an OWNER-ruled raise of the line in force for the current phase (after a released pause), recorded
                             with its reason and UTC in the state file; raise only; the pinned 600 / 2,200 stay the defaults
        poll [--loop]        one reading (or every --interval s for at most --max-s, returning at the first crossing)
        open                 print "<doc_id> <stage>:<status>" for every added document with a queued / running / blocked job
State: <run dir>/meter-state.json (gitignored). Exit 0 under the line, 20 over it, 2 refused, 50 DB guard.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from oi629 import common as C  # noqa: E402

STATE = C.RUN_DIR / "meter-state.json"


def staged_shas(stage_dir: Path = C.STAGE_DIR) -> dict[str, str]:
    """sha256 -> id ("<stem>:<arm>") over every committed staging TSV (both splits)."""
    out: dict[str, str] = {}
    for split in C.SPLITS:
        p = stage_dir / f"staging-files-{split}.tsv"
        if p.is_file():
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    f = line.split("\t")
                    out[f[1]] = f[3]
    return out


def count_attempts(
    doc_ids: set[str], since: datetime, ledger_root: Path = C.LEDGER_ROOT
) -> dict[str, int]:
    """{"attempts": every row, "final": rows with final true} for these doc ids since T0 (pure over the files; tests pin it)."""
    out = {"attempts": 0, "final": 0}
    if not doc_ids:
        return out
    day0 = since.strftime("%Y-%m-%d")
    for d in sorted(p for p in ledger_root.glob("*") if p.is_dir() and p.name >= day0):
        for f in sorted(d.glob("*.jsonl")):
            with f.open(encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if '"doc_id": "' not in line or not any(i in line for i in doc_ids):
                        continue
                    r = json.loads(line)
                    if r.get("doc_id") not in doc_ids:
                        continue
                    ts = datetime.fromisoformat(str(r.get("ts")))
                    if ts < since:
                        continue
                    out["attempts"] += 1
                    out["final"] += bool(r.get("final", True))
    return out


def pinned_line(state: dict[str, Any]) -> int:
    return C.PAUSE_TOTAL if state.get("phase") == "test" else C.PAUSE_PILOT


def line_for(state: dict[str, Any]) -> int:
    """The line in force: the pinned 600 / 2,200, or an OWNER-ruled override recorded for the CURRENT phase (`meter line`)."""
    ov = state.get("line_override") or {}
    if ov and ov.get("phase") == state.get("phase", "pilot"):
        return int(ov["value"])
    return pinned_line(state)


def crossed(attempts: int, state: dict[str, Any]) -> bool:
    return attempts >= line_for(state)


def load(state_path: Path) -> dict[str, Any]:
    return json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}


def save(state_path: Path, st: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(st, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def _docs(expect_db: str) -> tuple[dict[str, str], list[tuple[str, str, str]]]:
    from figpilot.meter import open_ro
    from sqlalchemy import text

    shas = staged_shas()
    conn = open_ro(os.environ["KM_DATABASE_URL"], expect_db)
    try:
        rows = conn.execute(
            text("SELECT sha256, doc_id::text FROM km.documents WHERE sha256 = ANY(:s) LIMIT 100"),
            {"s": list(shas)},
        ).all()
        ids = {r[0]: r[1] for r in rows}
        open_jobs = [
            (str(a), str(b), str(c))
            for a, b, c in conn.execute(
                text(
                    "SELECT doc_id::text, stage, status FROM km.jobs WHERE doc_id = ANY(CAST(:d AS uuid[])) "
                    "AND status IN ('queued', 'running', 'blocked') LIMIT 500"
                ),
                {"d": list(ids.values())},
            ).all()
        ]
    finally:
        conn.rollback()
        conn.close()
    return ids, open_jobs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("mode", choices=("t0", "phase", "line", "poll", "open"))
    ap.add_argument("arg", nargs="?", default=None)
    ap.add_argument(
        "--reason", default=None, help="line: the owner ruling that raises the line (required)"
    )
    ap.add_argument("--state", type=Path, default=STATE)
    ap.add_argument("--expect-db", default="km")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--interval", type=int, default=30)
    ap.add_argument(
        "--max-s",
        type=int,
        default=540,
        help="the harness's 9-minute foreground bound (NOT a deadline)",
    )
    a = ap.parse_args(argv)
    st = load(a.state)
    if a.mode == "t0":
        if st.get("t0"):
            print(f"REFUSED: T0 already recorded ({st['t0']})", file=sys.stderr)
            return 2
        st = {"t0": datetime.now(UTC).isoformat(), "phase": "pilot"}
        save(a.state, st)
        print(f"[meter] T0 {st['t0']} phase pilot line {line_for(st)}")
        return 0
    if a.mode == "phase":
        if a.arg != "test" or not st.get("t0"):
            print("REFUSED: `phase test` after T0 only", file=sys.stderr)
            return 2
        st["phase"] = "test"
        st["test_at"] = datetime.now(UTC).isoformat()
        save(a.state, st)
        print(f"[meter] phase test at {st['test_at']} line {line_for(st)}")
        return 0
    if a.mode == "line":
        # branch review r1 MAJOR-2: after a fired pause the OWNER may release and raise the line; recorded here (audited
        # state-file fact: value, reason, utc, the line it replaced), so a later `watch --apply` does not re-hold the released
        # documents at the pinned line. Raise only; a reason is required; the override lasts for the current phase.
        if not st.get("t0"):
            print("REFUSED: `line` after T0 only", file=sys.stderr)
            return 2
        if not (a.reason or "").strip():
            print('REFUSED: `line <N>` needs --reason "<the owner ruling>"', file=sys.stderr)
            return 2
        try:
            value = int(str(a.arg))
        except ValueError:
            print("REFUSED: `line <N>` needs an integer N", file=sys.stderr)
            return 2
        prior = line_for(st)
        if value <= prior:
            print(f"REFUSED: {value} is not above the line in force ({prior})", file=sys.stderr)
            return 2
        st["line_override"] = {
            "value": value,
            "phase": st.get("phase", "pilot"),
            "reason": a.reason.strip(),
            "prior_line": prior,
            "utc": datetime.now(UTC).isoformat(),
        }
        st.setdefault("line_history", []).append(st["line_override"])
        save(a.state, st)
        print(
            f"[meter] line raised {prior} -> {value} for phase {st['line_override']['phase']}: {a.reason.strip()}"
        )
        return 0
    if a.mode == "open":  # needs no T0: the drive's t0 precondition reads it
        try:
            _ids, open_jobs = _docs(a.expect_db)
        except Exception as e:  # noqa: BLE001 — a guard failure is reported, never swallowed
            print(f"DB GUARD: {e}", file=sys.stderr)
            return 50
        for d, stage, status in sorted(open_jobs):
            print(f"{d} {stage}:{status}")
        return 0
    if not st.get("t0"):
        print("REFUSED: no T0 — run `meter t0` first", file=sys.stderr)
        return 2
    since = datetime.fromisoformat(st["t0"])
    t_end = time.monotonic() + a.max_s
    while True:
        try:
            ids, open_jobs = _docs(a.expect_db)
        except Exception as e:  # noqa: BLE001 — a guard failure is reported, never swallowed
            print(f"DB GUARD: {e}", file=sys.stderr)
            return 50
        c = count_attempts(set(ids.values()), since)
        line = line_for(st)
        print(
            f"[meter] {datetime.now(UTC).strftime('%H:%M:%SZ')} phase {st['phase']} docs_in_km {len(ids)} "
            f"attempts {c['attempts']} final {c['final']} line {line} open_jobs {len(open_jobs)} "
            f"window_closed {len(open_jobs) == 0 and len(ids) > 0}",
            flush=True,
        )
        ov = st.get("line_override") or {}
        if ov and ov.get("phase") == st.get("phase"):
            print(
                f"[meter] line raised by owner ruling: {ov['prior_line']} -> {ov['value']} ({ov['reason']}; {ov['utc']})"
            )
        if crossed(c["attempts"], st):
            print(
                f"[meter] PAUSE LINE CROSSED: {c['attempts']} >= {line} — hold every added document with an open job"
            )
            return 20
        if not a.loop or time.monotonic() >= t_end or (len(open_jobs) == 0 and len(ids) > 0):
            return 0
        time.sleep(a.interval)


if __name__ == "__main__":
    raise SystemExit(main())
