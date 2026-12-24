"""Plan probe p05: over the whole gateway ledger on disk, what did the F6 escalated retry of an untrustworthy km-ocr
call yield? A km-ocr OCR-stage call (ok) ending finish length|repetition or stop_reason repetition_detected opens a
PENDING retry; the next km-ocr FINAL call in the same (pid, job_id) sequence is its retry. Known alignment limit: a first
call untrustworthy ONLY by the text arms (finish stop) is invisible. Counts only.

    python eval/tools/runaway/kmocr_f6_pairs.py
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter, defaultdict
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runaway._common import DEFAULT_LEDGER, ledger_rows


def cls(r: dict) -> str:
    if r.get("outcome") != "ok":
        return f"not_ok:{r.get('outcome')}"
    if r.get("stop_reason") == "repetition_detected" or r.get("finish_reason") == "repetition":
        return "sched_abort"
    if r.get("finish_reason") == "length":
        return f"length@{r.get('completion_tokens')}"
    return "stop"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ledger-root", default=DEFAULT_LEDGER)
    args = ap.parse_args(argv)
    seq: dict[tuple, list[dict]] = defaultdict(list)
    for r in ledger_rows(args.ledger_root):
        seq[(r.get("pid"), r.get("job_id"))].append(r)
    pairs: Counter = Counter()
    first_cls: Counter = Counter()
    days: set[str] = set()
    for rs in seq.values():
        rs.sort(key=lambda r: r["epoch"])
        pending = None
        for r in rs:
            if r.get("model") != "km-ocr" or r.get("final") is False:
                continue
            c = cls(r)
            if pending is not None:
                pairs[(pending, c)] += 1
                days.add(r["_day"][:7])
                pending = None
                continue
            if c == "sched_abort" or c.startswith("length@"):
                pending = "sched_abort" if c == "sched_abort" else "length"
                first_cls[pending] += 1
    print("first untrustworthy km-ocr calls:", dict(first_cls))
    print("(first, retry) pairs:")
    for (a, b), v in sorted(pairs.items(), key=lambda kv: (kv[0][0], -kv[1])):
        print("  ", a, "->", b, v)
    print("months covered:", sorted(days))
    return 0


if __name__ == "__main__":
    sys.exit(main())
