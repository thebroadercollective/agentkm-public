"""Plan probe p04c: counts-only census of the stored figure answers on the documents whose figure calls were cut at the
cap in E-final (``inputs/fig_cut_docs.tsv`` doc -> ledger cut calls; ``inputs/fig_cut_shas.tsv`` doc -> sha). The ledger
has no figure path, so a figure is a CUT CANDIDATE when its reconstructed raw output tokenises to >= 1900 Qwen3 tokens
(an APPROXIMATION, stated). Per candidate: parsed? in canon? detect_degenerate / ocr_drift verdicts. NO TEXT is printed.

    python eval/tools/runaway/fig_cut_census.py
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

from runaway._common import DEFAULT_DERIVED, DEFAULT_TOKENIZER, INPUTS, read_tsv, tokenizer


def main(argv: list[str] | None = None) -> int:
    from km.ingest.figure_stage import FENCE_INFO
    from km.ingest.normalize import detect_degenerate
    from km.ingest.ocr_drift import detect as drift

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--derived-root", default=DEFAULT_DERIVED)
    ap.add_argument("--cuts", default=str(INPUTS / "fig_cut_docs.tsv"))
    ap.add_argument("--shas", default=str(INPUTS / "fig_cut_shas.tsv"))
    ap.add_argument("--tokenizer", default=DEFAULT_TOKENIZER)
    args = ap.parse_args(argv)
    tok = tokenizer(args.tokenizer)
    cuts = {row[0]: row[1] for row in read_tsv(args.cuts)}
    shas = {row[0]: row[1] for row in read_tsv(args.shas)}
    tot: Counter = Counter()
    hist: Counter = Counter()
    per_doc = []
    for doc, n_cut in sorted(cuts.items()):
        sha = shas[doc]
        cand = figs = 0
        for p in sorted(glob.glob(f"{args.derived_root}/pagetext/{sha}/*.json")):
            pt = json.load(open(p, encoding="utf-8"))
            for _path, ft in (pt.get("figure_text") or {}).items():
                figs += 1
                raw = (
                    "<<<DESCRIPTION>>>\n"
                    + ft.get("description", "")
                    + "\n<<<TRANSCRIPTION>>>\n"
                    + ft.get("transcription", "")
                )
                nt = len(tok.encode(raw).ids)
                hist[min(nt // 250 * 250, 2250)] += 1
                if nt < 1900:
                    continue
                cand += 1
                tr = ft.get("transcription", "")
                md = pt.get("markdown") or ""
                in_canon = bool(tr) and ("```" + FENCE_INFO) in md and tr[:200] in md
                dg = detect_degenerate(tr) if tr else None
                dr = drift(tr) if tr else None
                tot[
                    (
                        "parsed" if ft.get("parsed") else "refused",
                        "in_canon" if in_canon else "not_in_canon",
                        f"degenerate={dg}",
                        "drift=" + (dr.reason if dr else "None"),
                    )
                ] += 1
        per_doc.append((doc[:8], int(n_cut), cand, figs))
    print("figures on the docs by approx-token bucket (250):", dict(sorted(hist.items())))
    print(
        "cut candidates (>=1900 tok):",
        sum(c for _, _, c, _ in per_doc),
        " ledger cut calls:",
        sum(n for _, n, _, _ in per_doc),
    )
    for k, v in tot.most_common():
        print("  ", k, v)
    print("per doc (doc, ledger_cut_calls, candidates, stored_figures):")
    for row in per_doc:
        print("  ", row)
    return 0


if __name__ == "__main__":
    sys.exit(main())
