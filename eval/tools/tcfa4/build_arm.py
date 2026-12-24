"""Build arm A's prompt file on the candidate tree (Fable review m1): today's prompt + the D2 sentence, with the offset
registered.

On the candidate (pre-store-p), ``prompts/extractor/v1.md`` is the shipped bump (Farsi + D2) and
the v1.3 prompt file (``v1.3.md`` in ``prompts/extractor``) is today's prompt (A0). Arm A — the candidate WITHOUT the Farsi change — is v1.3.md with
the D2 sentence added: ``prompts/extractor/D2-BARE-NEGATION.diff`` is written against v1.md, so its one hunk applies to
v1.3.md at a line offset (registered: -7, ``EXPECTED_OFFSET``). This applies the hunk by exact context match, refuses
any other offset or a hunk that does not match, and writes the result (never into a tracked path: the caller names a
run-root path). The rendered sha of the output is pinned in the arm file (``arms.load_arms``).

    python -m tcfa4.build_arm --base <the v1.3 prompt file> --diff prompts/extractor/D2-BARE-NEGATION.diff --out <path>
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from pathlib import Path

__all__ = ["EXPECTED_OFFSET", "apply_one_hunk"]

#: The registered line offset of the D2 hunk on v1.3.md (the hunk is written against v1.md, 7 lines longer above it).
EXPECTED_OFFSET = -7

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def apply_one_hunk(base: str, diff: str) -> tuple[str, int]:
    """Apply the diff's single hunk to ``base`` by exact context; return (new text, offset found)."""
    lines = diff.splitlines()
    starts = [i for i, ln in enumerate(lines) if _HUNK.match(ln)]
    if len(starts) != 1:
        raise ValueError(f"expected exactly one hunk, found {len(starts)}")
    m = _HUNK.match(lines[starts[0]])
    assert m is not None
    old_start = int(m.group(1))
    body = lines[starts[0] + 1 :]
    old = [ln[1:] for ln in body if ln.startswith((" ", "-"))]
    new = [ln[1:] for ln in body if ln.startswith((" ", "+"))]
    blines = base.split("\n")
    hits = [i for i in range(len(blines) - len(old) + 1) if blines[i : i + len(old)] == old]
    if len(hits) != 1:
        raise ValueError(
            f"the hunk's context matches {len(hits)} places in the base (need exactly 1)"
        )
    at = hits[0]
    offset = (at + 1) - old_start
    out = blines[:at] + new + blines[at + len(old) :]
    return "\n".join(out), offset


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--diff", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--expect-offset", type=int, default=EXPECTED_OFFSET)
    a = ap.parse_args(argv)
    text, offset = apply_one_hunk(
        Path(a.base).read_text(encoding="utf-8"), Path(a.diff).read_text(encoding="utf-8")
    )
    if offset != a.expect_offset:
        print(
            f"REFUSED: the hunk applies at offset {offset}, registered {a.expect_offset}",
            file=sys.stderr,
        )
        return 2
    out = Path(a.out)
    if out.exists():
        print(f"REFUSED: {out} exists", file=sys.stderr)
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(
        f"BUILD_ARM_A offset={offset} base_sha256={hashlib.sha256(Path(a.base).read_bytes()).hexdigest()} "
        f"diff_sha256={hashlib.sha256(Path(a.diff).read_bytes()).hexdigest()} "
        f"out_file_sha256={hashlib.sha256(out.read_bytes()).hexdigest()}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
