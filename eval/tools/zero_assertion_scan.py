#!/usr/bin/env python
"""OI-280 demonstrated effect (D-IMPL-191): run the zero-assertion check over a recorded pack.

Reads a P-GENERATE ``raw.jsonl`` (E9 B2 sitting 2 shape: one row per query, fields
``zh_answer`` / ``en_control_answer``) and reports, per answer column, how many recorded
answers the NEW deterministic check (``km.retrieval.post_checks.content_sentence_count`` ==
0, i.e. ``is_zero_assertion_answer``) would flag — alongside what ``citation_check`` said about the same answer, which is the
finding: the pack's own ``*_ok`` columns are all True.

Frozen expectation (session 66, `eval/reports/session-66/e9-b2/p-generate/raw.jsonl`):
**1 / 30 zh answers trip it — query gen-099, the bare string ``[1]`` — and 0 / 30 EN controls.**
The check therefore separates exactly the observed collapse and touches nothing else in the pack.

Usage::

    python eval/tools/zero_assertion_scan.py [PATH_TO_raw.jsonl]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from km.retrieval.post_checks import content_sentence_count

DEFAULT_PACK = Path("eval/reports/session-66/e9-b2/p-generate/raw.jsonl")
COLUMNS = ("zh_answer", "en_control_answer")


def scan(path: Path) -> dict[str, list[str]]:
    """{column: [query_id, …]} for the answers with ZERO content (S66 review fold: CONTENT,
    not checkable assertions — the lenience tier of ``_exempt`` is a citability judgement and
    reusing it as an absence test flagged abstentions, short cited values, tables and lists)."""
    hits: dict[str, list[str]] = {c: [] for c in COLUMNS}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        for col in COLUMNS:
            answer = row.get(col)
            if answer is None:
                continue
            if content_sentence_count(answer) == 0:
                hits[col].append(str(row.get("query_id")))
    return hits


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else DEFAULT_PACK
    rows = sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
    hits = scan(path)
    print(f"pack: {path}  rows: {rows}")
    for col in COLUMNS:
        ids = hits[col]
        print(f"  {col}: {len(ids)}/{rows} zero-assertion" + (f"  -> {ids}" if ids else ""))
    return 0


if __name__ == "__main__":  # pragma: no cover — offline tool
    raise SystemExit(main(sys.argv))
