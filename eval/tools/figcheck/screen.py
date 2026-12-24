"""Acquisition screen for the figure check's gap documents (session 128 Part 2; owner R-128-7 (4)). 0 model-plane calls, no DB.

A candidate PDF is screened with B1 itself: every page the production text-layer probe would parse NATIVELY (`page_needs_ocr`
false) is replayed through `figcheck.b1.page_candidates` (the production export order). Each candidate gets the B1 class (the
mapping is VALID by construction here: the candidate IS what production would export) and a CHART-GUARD PROXY: the production
`is_axis_scaffolding` applied to the clip's text-layer lines (the guard reads the model's output, which is not available
before ingest — the proxy is the clip's own print in reading order). A SURVIVOR = BACKED and not guard-predicted: a figure
expected to reach canon as figure text whose print the check can read. The per-document caps of the vector route are applied.
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, cast

import fitz

from figcheck import b1 as B
from km.common.mupdf import page_text
from km.ingest.figure_stage import is_axis_scaffolding
from km.ingest.figures import figure_config
from km.ingest.parse import _XrefDigestCache, page_needs_ocr

Rect4 = tuple[float, float, float, float]


@dataclass
class ScreenResult:
    pages: int = 0
    pages_native: int = 0
    candidates: int = 0
    by_class: dict[str, int] = field(default_factory=dict)
    by_kind_class: dict[str, int] = field(default_factory=dict)
    guard_predicted: int = 0
    survivors: int = 0
    survivor_digit_words: int = 0
    survivor_pages: int = 0
    survivors_by_kind: dict[str, int] = field(default_factory=dict)


def clip_lines(words: list[tuple[Any, ...]], clip: Rect4) -> list[str]:
    """The clip's text-layer words grouped by (block, line), lines ordered top to bottom then left to right."""
    x0, y0, x1, y1 = clip
    lines: dict[tuple[int, int], list[tuple[float, float, str]]] = {}
    for w in words:
        cx, cy = (float(w[0]) + float(w[2])) / 2.0, (float(w[1]) + float(w[3])) / 2.0
        if not (x0 <= cx <= x1 and y0 <= cy <= y1):
            continue
        lines.setdefault((int(w[5]), int(w[6])), []).append((float(w[1]), float(w[0]), str(w[4])))
    ordered = sorted(
        lines.values(), key=lambda ws: (min(t for t, _x, _s in ws), min(x for _t, x, _s in ws))
    )
    return [" ".join(s for _t, _x, s in sorted(ws, key=lambda q: q[1])) for ws in ordered]


def screen_pdf(path: Path, cfg: dict, max_pages: int | None = None) -> ScreenResult:
    res = ScreenResult()
    settings = figure_config(cfg)
    doc_cap = int(settings["max_figures_per_doc"])
    page_cap = int(settings["max_figures_per_page"])
    capped_total = 0
    by_class: Counter[str] = Counter()
    by_kc: Counter[str] = Counter()
    surv_kind: Counter[str] = Counter()
    with fitz.open(str(path)) as pdf:
        xc = _XrefDigestCache(pdf)
        res.pages = pdf.page_count
        for i in range(pdf.page_count if max_pages is None else min(pdf.page_count, max_pages)):
            page = pdf[i]
            if page_needs_ocr(page_text(page), cfg):
                continue
            res.pages_native += 1
            cands = B.page_candidates(pdf, page, cfg, xc)
            words = cast(Any, page).get_text("words")
            pr = page.rect
            parea = abs(pr.x1 - pr.x0) * abs(pr.y1 - pr.y0)
            page_vec = 0
            page_surv = 0
            for c in cands:
                if c.kind == "pdf-vector":
                    if capped_total >= doc_cap or page_vec >= page_cap:
                        continue
                    capped_total += 1
                    page_vec += 1
                res.candidates += 1
                clip = fitz.Rect(c.clip) & pr
                frac = (clip.width * clip.height / parea) if parea > 0 else 0.0
                n, d, _t = B.clip_counts(words, c.clip)
                cls = B.classify(c.kind, n, d, frac, True)
                by_class[cls] += 1
                by_kc[f"{c.kind}:{cls}"] += 1
                if cls != "BACKED":
                    continue
                if is_axis_scaffolding("\n".join(clip_lines(words, c.clip))):
                    res.guard_predicted += 1
                    continue
                res.survivors += 1
                surv_kind[c.kind] += 1
                res.survivor_digit_words += d
                page_surv += 1
            res.survivor_pages += int(page_surv > 0)
    res.by_class = dict(by_class)
    res.by_kind_class = dict(by_kc)
    res.survivors_by_kind = dict(surv_kind)
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("pdfs", nargs="+")
    ap.add_argument("--toml", default=str(Path(__file__).resolve().parents[3] / "km.toml"))
    ap.add_argument("--max-pages", type=int, default=None)
    a = ap.parse_args(argv)
    cfg = tomllib.loads(Path(a.toml).read_text(encoding="utf-8"))
    for p in a.pdfs:
        try:
            r = screen_pdf(Path(p), cfg, a.max_pages)
            print(json.dumps({"file": Path(p).name, **asdict(r)}, sort_keys=True))
        except (
            Exception
        ) as e:  # a broken candidate is reported and skipped, never fatal to the batch
            print(json.dumps({"file": Path(p).name, "error": f"{type(e).__name__}: {e}"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
