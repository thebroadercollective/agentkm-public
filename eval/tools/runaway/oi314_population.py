"""L-314 inputs (plan probes p26 + p29, R-122-42): the OCR-stage call population the OI-314 before/after arm can move,
and the cost of one arm leg — read from the frozen gateway ledger. R1/R2 act ONLY on an OCR-stage call that ended length
or repetition; a clean-stop first call takes the identical code path in both arms. Counts only.

``--emit-pages <tsv>`` additionally writes the arm's PAGE LIST (sha256, page, doc_id) — every OCR'd page (PageText
source == 'ocr') of the movable documents named in ``inputs/oi314_movable_docs.tsv`` (the plan's p27 doc->sha map, read
once READ ONLY by primary key) plus the OCR_RUNAWAY pages of ``inputs/ocr_runaway_pages.tsv`` outside those documents —
the L-314 page set (plan: 516 + 1 = 517 pages on the E-final store).

    python eval/tools/runaway/oi314_population.py [--emit-pages pages.tsv]
"""

from __future__ import annotations

import argparse
import glob
import json
import sys
from collections import Counter
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runaway._common import (
    DEFAULT_DERIVED,
    DEFAULT_LEDGER,
    INPUTS,
    is_chat_route,
    ledger_rows,
    read_tsv,
)


def arm_pages(
    derived_root: str, movable: list[list[str]], runaway: list[list[str]]
) -> list[tuple[str, int, str]]:
    pages: list[tuple[str, int, str]] = []
    seen: set[tuple[str, int]] = set()
    for doc_id, sha in movable:
        for p in sorted(glob.glob(f"{derived_root}/pagetext/{sha}/*.json")):
            d = json.load(open(p, encoding="utf-8"))
            if d.get("source") == "ocr":
                pages.append((sha, int(d["page"]), doc_id))
                seen.add((sha, int(d["page"])))
    for doc_id, sha, page in runaway:
        if (sha, int(page)) not in seen:
            pages.append((sha, int(page), doc_id))
    return pages


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ledger-root", default=DEFAULT_LEDGER)
    ap.add_argument("--derived-root", default=DEFAULT_DERIVED)
    ap.add_argument("--movable-docs", default=str(INPUTS / "oi314_movable_docs.tsv"))
    ap.add_argument("--runaway-pages", default=str(INPUTS / "ocr_runaway_pages.tsv"))
    ap.add_argument("--emit-pages", default=None)
    args = ap.parse_args(argv)
    rows: Counter = Counter()
    docs: dict[str, set] = {}
    october: list[dict] = []
    for r in ledger_rows(args.ledger_root):
        if not is_chat_route(r):
            continue
        fin, ct = r.get("finish_reason"), r.get("completion_tokens")
        rows[(r.get("model"), r.get("outcome"), fin, ct if fin == "length" else None)] += 1
        if fin in ("length", "repetition"):
            docs.setdefault(r.get("model"), set()).add(r.get("doc_id"))
        if r["_day"].startswith("2026-10-"):
            october.append(r)
    print("ocr_stage_chat_rows", sum(rows.values()))
    for k, v in sorted(rows.items(), key=lambda kv: (-kv[1], str(kv[0]))):
        print("row", k, v)
    print(
        "movable_rows(length|repetition)",
        sum(v for k, v in rows.items() if k[2] in ("length", "repetition")),
    )
    for m, s in sorted(docs.items(), key=lambda kv: str(kv[0])):
        print("movable_docs", m, len(s))
    mov = {r.get("doc_id") for r in october if r.get("finish_reason") in ("length", "repetition")}

    def agg(sel: list[dict]) -> tuple[int, float, int]:
        b = sum((r.get("busy_ms") or 0) for r in sel) / 1000
        return len(sel), round(b, 1), sum((r.get("completion_tokens") or 0) for r in sel)

    print(
        "all_docs rows/busy_s/completion_tokens",
        agg(october),
        "docs",
        len({r.get("doc_id") for r in october}),
    )
    print(
        "movable_docs rows/busy_s/completion_tokens",
        agg([r for r in october if r.get("doc_id") in mov]),
        "docs",
        len(mov),
    )
    if args.emit_pages:
        pages = arm_pages(
            args.derived_root, read_tsv(args.movable_docs), read_tsv(args.runaway_pages)
        )
        Path(args.emit_pages).write_text(
            "".join(f"{s}\t{p}\t{d}\n" for s, p, d in pages), encoding="utf-8"
        )
        print("arm_pages", len(pages), "->", args.emit_pages)
    return 0


if __name__ == "__main__":
    sys.exit(main())
