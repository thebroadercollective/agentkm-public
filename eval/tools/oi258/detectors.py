"""Non-model drop-detector candidates (mint-time-computable inputs ONLY: the page's OCR markdown and its raster; NEVER the
reference). Parameters pinned by PREREG-oi258 §5.

D1 ORDINAL-GAP — inside each numbered list block of the OCR markdown, the leading ordinals must step by +1; a block of
   >= D1_MIN_BLOCK numbered entries with a gap or a non-monotone step flags the page. A '1' after a higher number opens a new
   block (a restart). Blind to unnumbered lists by construction.
D2 LINE-BAND DEFICIT — r = OCR non-blank characters / text-line band count of the raster; a page flags when r is at or below
   the D2_Q quantile (method "lower") of r over the same document's OCR'd pages; documents with < D2_MIN_PAGES OCR'd pages,
   or a page with 0 bands, abstain.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

import numpy as np
from PIL import Image

D1_MIN_BLOCK = 4
D1_MAX_GAP_LINES = 2
D2_Q = 0.10
D2_MIN_PAGES = 4
#: raster band extraction
ROW_INK_MIN = 0.01  # floor: a text row has >= 1 % ink
#: a pixel row is a text row when its ink fraction >= p10 + ROW_INK_REL x (p90 - p10) of the page's row profile (and >= the
#: floor). Chosen on NON-FROZEN pages only (probes/p10_band_calibration.json) — a TRADE-OFF, not a dominance (r3 MINOR-4): it is
#: best of four on heavy (0.277) and severe (0.398) within +-30 % of the printed line count, and 0.011 / 0.070 below the fixed 1 %
#: floor on light (0.739 vs 0.750) / medium (0.554 vs 0.624) — the fixed floor collapses to ONE band on speckled scans (heavy 0.071,
#: severe 0.020). D2 stays WEAK on heavy/severe — read by tier, light/medium first.
ROW_INK_REL = 0.3
BAND_MIN_REL = 0.35  # a run shorter than 0.35 x the page's median run height is noise, not a line

_ORD = re.compile(r"^\s{0,3}(?:[-*+]\s+)?(?:\[(\d{1,3})\]|\((\d{1,3})\)|(\d{1,3})[.)])\s*\S")


def ordinal(line: str) -> int | None:
    m = _ORD.match(line)
    if not m:
        return None
    return int(next(g for g in m.groups() if g is not None))


def d1_ordinal_gap(markdown: str) -> dict:
    """Return {"flag": bool, "blocks": n_blocks_ge_min, "faults": n_faulty_steps}."""
    blocks: list[list[int]] = []
    cur: list[int] = []
    gap = 0
    for ln in markdown.splitlines():
        if not ln.strip():
            continue
        n = ordinal(ln)
        if n is None:
            gap += 1
            if gap > D1_MAX_GAP_LINES and cur:
                blocks.append(cur)
                cur = []
            continue
        gap = 0
        if cur and n == 1:
            blocks.append(cur)
            cur = []
        cur.append(n)
    if cur:
        blocks.append(cur)
    big = [b for b in blocks if len(b) >= D1_MIN_BLOCK]
    faults = sum(1 for b in big for a, c in zip(b, b[1:], strict=False) if c != a + 1)
    return {"flag": faults > 0, "blocks": len(big), "faults": faults}


def otsu(gray: np.ndarray) -> float:
    hist = np.bincount(gray.ravel(), minlength=256).astype(float)
    p = hist / hist.sum()
    omega = np.cumsum(p)
    mu = np.cumsum(p * np.arange(256))
    mu_t = mu[-1]
    with np.errstate(divide="ignore", invalid="ignore"):
        sigma = (mu_t * omega - mu) ** 2 / (omega * (1 - omega))
    sigma = np.nan_to_num(sigma)
    return float(np.argmax(sigma))


def band_count_array(gray: np.ndarray) -> int:
    """Horizontal projection profile: runs of text rows, noise runs dropped relative to the median run height."""
    ink = (gray <= otsu(gray)).mean(axis=1)
    lo, hi = float(np.percentile(ink, 10)), float(np.percentile(ink, 90))
    rows = ink >= max(ROW_INK_MIN, lo + ROW_INK_REL * (hi - lo))
    runs: list[int] = []
    n = 0
    for r in rows:
        if r:
            n += 1
        elif n:
            runs.append(n)
            n = 0
    if n:
        runs.append(n)
    if not runs:
        return 0
    med = float(np.median(runs))
    return sum(1 for r in runs if r >= BAND_MIN_REL * med)


def band_count(png: Path) -> int:
    with Image.open(png) as im:
        gray = np.asarray(im.convert("L"), dtype=np.uint8)
    return band_count_array(gray)


def ocr_chars(markdown: str) -> int:
    return sum(len(ln.strip()) for ln in markdown.splitlines() if ln.strip())


def d2_flags(doc_pages: Mapping[int, tuple[int, int]]) -> dict[int, bool | None]:
    """doc_pages: {page: (ocr_chars, bands)} for EVERY OCR'd page of one document. None = abstain."""
    ratios = {p: c / b for p, (c, b) in doc_pages.items() if b > 0}
    if len(ratios) < D2_MIN_PAGES:
        return {p: None for p in doc_pages}
    cut = float(np.quantile(np.array(list(ratios.values())), D2_Q, method="lower"))
    return {p: (ratios[p] <= cut if p in ratios else None) for p in doc_pages}
