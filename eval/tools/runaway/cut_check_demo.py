"""R1-C (c)/(d) demonstration (plan probe p07 + the p07b cut-point sweep): does the R1 screen — detect_degenerate over
``km.ingest.ocr.partial_dots_text`` (the SHIPPED helper) — separate healthy cut bodies from runaway ones BEFORE an
escalation? Counts only, no text printed. A CUT is SIMULATED by truncating a stored body to N tokens of the Qwen3
tokenizer (an APPROXIMATION of both engines' tokenizers, stated).

Arms:
 A  bake-off (session-98 W8-4, tracked raw.jsonl) dots pages whose FIRST call cut at length: body cut to N tokens,
    labelled by what the escalation yielded (stop = good, length/repetition = runaway-shaped); A' = the raw JSON.
 B  bake-off dots bodies that finished 'stop': every prefix at 1024-token steps (any flag is a FALSE positive); B' raw.
 C  persisted km-ocr-produced PageTexts (route None / picture_reroute / dots_fallback, not runaway) longer than 1024
    tokens: every prefix at 1024-token steps; plus the OCR_RUNAWAY bodies (whole) -> catch count.
 D  synthetic known-worse loops (a repeated element, an incrementing-counter block, a char run).
Each verdict is reported as 'dd=<detect_degenerate>|dr=<ocr_drift>' — the drift arm is a LABEL (R-123-1), reported so
the precision half of R1-C (r1c_pair.py) can score the drift-as-blocker known-worse variant.

    python eval/tools/runaway/cut_check_demo.py [--sweep] > cut_check_demo.out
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
    DEFAULT_TOKENIZER,
    INPUTS,
    REPO_ROOT,
    read_tsv,
    tokenizer,
)

BAKEOFF_GLOB = str(REPO_ROOT / "eval" / "reports" / "session-9[0-9]" / "w8-4" / "**" / "raw.jsonl")


def main(argv: list[str] | None = None) -> int:
    from km.ingest.normalize import detect_degenerate
    from km.ingest.ocr import partial_dots_text
    from km.ingest.ocr_drift import detect as drift_detect

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bakeoff-glob", default=BAKEOFF_GLOB)
    ap.add_argument("--derived-root", default=DEFAULT_DERIVED)
    ap.add_argument("--runaway-pages", default=str(INPUTS / "ocr_runaway_pages.tsv"))
    ap.add_argument("--tokenizer", default=DEFAULT_TOKENIZER)
    ap.add_argument(
        "--sweep",
        action="store_true",
        help="arm A only, at cut points 3072 / 4096 / 5120 (probe p07b)",
    )
    args = ap.parse_args(argv)
    tok = tokenizer(args.tokenizer)

    def drift(text: str) -> str | None:
        try:
            r = drift_detect(text)
        except Exception:  # noqa: BLE001 - a label may never fail the census
            return None
        return r.reason if r else None

    def cut_check(text: str) -> str:
        return f"dd={detect_degenerate(text)}|dr={drift(text)}"

    def prefix(text: str, n: int) -> str:
        enc = tok.encode(text)
        return text if len(enc.ids) <= n else text[: enc.offsets[n - 1][1]]

    def ntok(text: str) -> int:
        return len(tok.encode(text).ids)

    res: Counter = Counter()
    for f in sorted(glob.glob(args.bakeoff_glob, recursive=True)):
        for line in open(f, encoding="utf-8"):
            r = json.loads(line)
            body = r.get("dots_layout_json")
            if not isinstance(body, str) or not body:
                continue
            first, final = r.get("dots_raw_finish_first"), r.get("dots_raw_finish")
            if args.sweep:
                if first != "length":
                    continue
                label = "good" if final == "stop" else f"runaway-shaped({final})"
                res[(label, "body_tokens>=5120", ntok(body) >= 5120)] += 1
                for n in (3072, 4096, 5120):
                    res[
                        (label, n, f"dd={detect_degenerate(partial_dots_text(prefix(body, n)))}")
                    ] += 1
                continue
            if first == "length":
                cut = prefix(body, 4096)
                label = "good(esc->stop)" if final == "stop" else f"runaway-shaped(esc->{final})"
                res[("A", label, "text:" + cut_check(partial_dots_text(cut)))] += 1
                res[("A'", label, "raw_json:" + cut_check(cut))] += 1
            elif final == "stop" and first in ("stop", None):
                n = ntok(body)
                res[("B", "bodies")] += 1
                for k in range(1024, n, 1024):
                    p = prefix(body, k)
                    res[("B", "prefixes")] += 1
                    res[("B", "prefix", cut_check(partial_dots_text(p)))] += 1
                    res[("B'", "prefix_raw_json", cut_check(p))] += 1
                res[("B", "whole_body", cut_check(partial_dots_text(body)))] += 1
    if not args.sweep:
        runaway_pages = {(row[1], int(row[2])) for row in read_tsv(args.runaway_pages)}
        for p in glob.glob(f"{args.derived_root}/pagetext/*/*.json"):
            pt = json.load(open(p, encoding="utf-8"))
            if pt.get("source") != "ocr":
                continue
            sha, pg = Path(p).parent.name, pt.get("page")
            md = pt.get("markdown") or ""
            route = pt.get("hybrid_route")
            if (sha, pg) in runaway_pages:
                res[("C", "runaway_body", f"route={route}", "flag=" + cut_check(md))] += 1
                continue
            if pt.get("ocr_runaway") or route == "dots":
                continue  # dots-route text is checked in arm B on raw bodies
            res[("C", "pages")] += 1
            for k in range(1024, ntok(md), 1024):
                res[("C", "prefixes")] += 1
                res[("C", "prefix", cut_check(prefix(md, k)))] += 1
        el = '{"bbox": [%d, %d, %d, %d], "category": "Text", "text": "%s"}'
        same = "The quick brown fox jumps over the lazy dog again."
        loop_same = "[" + ", ".join(
            el % (10, 20 + i * 30, 900, 45 + i * 30, same) for i in range(400)
        )
        loop_ctr = "[" + ", ".join(
            el
            % (
                10,
                20 + i * 30,
                900,
                45 + i * 30,
                f"Section {i}.{i + 1} Requirements for item {i + 7} shall apply.",
            )
            for i in range(400)
        )
        loop_run = '[{"bbox": [1,2,3,4], "category": "Text", "text": "Contents ' + "." * 3000
        plain_ctr = "\n".join(f"Row {i}: value {i * 3} units, total {i * 7}" for i in range(300))
        for name, body in (
            ("json_repeated_element", loop_same),
            ("json_incrementing_block", loop_ctr),
            ("json_char_run", loop_run),
        ):
            res[("D", name, "text:" + cut_check(partial_dots_text(prefix(body, 4096))))] += 1
            res[("D'", name, "raw_json:" + cut_check(prefix(body, 4096)))] += 1
        res[("D", "plain_incrementing_rows", "flag=" + cut_check(prefix(plain_ctr, 4096)))] += 1
    for k, v in sorted(res.items(), key=lambda kv: str(kv[0])):
        print(k, v)
    return 0


if __name__ == "__main__":
    sys.exit(main())
