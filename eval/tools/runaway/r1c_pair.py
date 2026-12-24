"""R1-C precision/recall pair (plan probe p24), read BY KEY from a cut_check_demo.py output file.

Three screens scored on the same frozen arms:
  today      : no screen (blocks nothing)
  rule       : detect_degenerate on partial_dots_text (R1 as built, R-123-1)  -> flag iff dd != None
  worse_drift: detect_degenerate OR incrementing_drift as a blocker (ruled out) -> flag iff dd or dr != None
Healthy arms (false blocks): A good(esc->stop), B prefix, C prefix.  Runaway arm (caught): A runaway-shaped(*).
R1-C PASS iff false_blocks == 0 AND caught > caught(today). REPORT-ONLY reading; the verdict words are the plan's.

    python eval/tools/runaway/r1c_pair.py cut_check_demo.out
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Callable
from pathlib import Path


def load(path: str) -> list[tuple[tuple, int]]:
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        m = re.match(r"^(\(.*\)) (\d+)$", line.strip())
        if m:
            rows.append((ast.literal_eval(m.group(1)), int(m.group(2))))
    return rows


def flags(tag: str) -> tuple[bool, bool]:
    dd = re.search(r"dd=([^|]+)", tag)
    dr = re.search(r"dr=(\S+)", tag)
    assert dd and dr, tag
    return dd.group(1) != "None", dr.group(1) != "None"


def score(
    rows: list[tuple[tuple, int]], screen: Callable[[bool, bool], bool]
) -> tuple[int, int, int, int]:
    fb = caught = healthy_n = runaway_n = 0
    for key, n in rows:
        arm = key[0]
        if arm == "A" and len(key) == 3:
            hit = screen(*flags(key[2]))
            if key[1].startswith("good"):
                healthy_n += n
                fb += n if hit else 0
            elif key[1].startswith("runaway-shaped"):
                runaway_n += n
                caught += n if hit else 0
        elif arm in ("B", "C") and len(key) == 3 and key[1] == "prefix":
            healthy_n += n
            fb += n if screen(*flags(key[2])) else 0
    return fb, healthy_n, caught, runaway_n


SCREENS: dict[str, Callable[[bool, bool], bool]] = {
    "today": lambda dd, dr: False,
    "rule": lambda dd, dr: dd,
    "worse_drift": lambda dd, dr: dd or dr,
}


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    rows = load(argv[0])
    res = {k: score(rows, f) for k, f in SCREENS.items()}
    base_caught = res["today"][2]
    for k, (fb, hn, c, rn) in res.items():
        verdict = "PASS" if fb == 0 and c > base_caught else "FAIL"
        print(
            f"{k}: false_blocks {fb} of {hn} healthy; caught {c} of {rn} runaway-shaped; R1-C {verdict}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
