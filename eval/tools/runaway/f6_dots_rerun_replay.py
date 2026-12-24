"""R2-C (c) (plan probe p08): in a frozen ledger window, how many km-ocr-dots calls ran INSIDE an F6 retry of a page
whose attempt-1 result came from km-ocr (picture_reroute / dots_fallback)? Under R2 such a retry re-runs ONLY km-ocr,
so these dots calls (and their tokens / busy time) vanish. Mechanism read from the ledger: a km-ocr FINAL call ending
finish length|repetition or stop_reason repetition_detected opens a pending F6 retry in its (pid, job_id) sequence; the
km-ocr-dots rows before the next km-ocr row are the dots re-run. Limits as the plan states (a route change on a job's
LAST page is invisible -> a lower-bound reading). Counts only.

    python eval/tools/runaway/f6_dots_rerun_replay.py [--t0 2026-10-03T23:25:29 --t1 2026-10-04T17:08:40]
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter, defaultdict
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runaway._common import DEFAULT_LEDGER, ledger_rows


def untrust(r: dict) -> bool:
    return r.get("outcome") == "ok" and (
        r.get("finish_reason") in ("length", "repetition")
        or r.get("stop_reason") == "repetition_detected"
    )


def replay(rows: list[dict]) -> tuple[Counter, float, int, list[str]]:
    seq: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        seq[(r.get("pid"), r.get("job_id"))].append(r)
    c: Counter = Counter()
    busy = 0.0
    toks = 0
    docs: set[str] = set()
    for rs in seq.values():
        rs.sort(key=lambda r: r["epoch"])
        pending = False
        buf: list[dict] = []
        for r in rs:
            if r.get("model") == "km-ocr-dots":
                if pending:
                    buf.append(r)
                continue
            if r.get("model") != "km-ocr" or r.get("final") is False:
                continue
            if pending:
                c["f6_retries_seen"] += 1
                pattern = ">".join(
                    f"{b.get('finish_reason') or b.get('outcome')}@{b.get('completion_tokens')}"
                    for b in buf
                )
                c["buf_pattern:" + pattern] += 1
                if buf:
                    c["f6_retries_with_dots_rerun"] += 1
                    for b in buf:
                        c[f"dots_rows_skipped:{b.get('outcome')}:{b.get('finish_reason')}"] += 1
                        busy += (b.get("busy_ms") or 0) / 1000
                        toks += b.get("completion_tokens") or 0
                        docs.add((b.get("doc_id") or "")[:8])
                pending = False
                buf = []
                continue
            if untrust(r):
                pending = True
                buf = []
    return c, busy, toks, sorted(docs)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ledger-root", default=DEFAULT_LEDGER)
    ap.add_argument("--day-glob", default="2026-10-0[34]")
    ap.add_argument("--t0", default="2026-10-03T23:25:29")
    ap.add_argument("--t1", default="2026-10-04T17:08:40")
    args = ap.parse_args(argv)
    rows = [
        r
        for r in ledger_rows(args.ledger_root, args.day_glob)
        if args.t0 <= r["ts"][:19] <= args.t1
    ]
    c, busy, toks, docs = replay(rows)
    for k, v in sorted(c.items()):
        print(k, v)
    print("skipped dots completion_tokens", toks, f"busy_s {busy:.1f}", "docs", docs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
