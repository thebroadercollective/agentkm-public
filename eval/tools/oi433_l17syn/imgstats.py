"""OI-433 L17 synthetic re-test (R-145-36): LABEL-FREE page-image statistics (numpy + Pillow only).

Seven numbers per page image, none of them text: they place a page on the axes the degrader moves (skew, blur, noise,
paper tone, binarisation, speckle), so the synthetic tiers can be FITTED to real scanned pages before any engine output
exists and a real page can be read as inside or outside the synthetic envelope (``transfer.py envelope``).

* ``bg``       paper level: the 95th percentile of the grey image (0-255).
* ``ink``      ink level: the 0.2nd percentile of the FULL-size image (a sparse page still has that much ink; at
               the working size thin strokes average into paper).
* ``mid``      share of pixels in the middle half of the ink..paper range (near 0 on a binarised or a crisp page).
* ``noise``    robust sigma (1.4826 x MAD) of the residual against a 3x3 box mean, over paper pixels.
* ``sharp``    the 99th percentile of the horizontal one-pixel grey step, as a share of the ink..paper range
               (near 1 on a crisp render, lower on a blurred scan).
* ``skew``     the rotation (degrees, -3..3 by 0.1) that maximises the variance of the row-darkness profile.
* ``speckle``  isolated dark pixels (no dark 4-neighbour) per 10,000 pixels at the working size.

Deterministic; no model, no network, no database. ``stats(path)`` reads one image; the working copy is the page scaled
to ``WORK_WIDTH`` pixels wide (``sharp`` and ``ink`` read the full-size image).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

STAT_KEYS = ("bg", "ink", "mid", "noise", "sharp", "skew", "speckle")
WORK_WIDTH = 827  # an A4 page at 100 dpi
SKEW_WIDTH = 414
SKEW_RANGE = 3.0
SKEW_STEP = 0.1


def _np() -> Any:
    import numpy

    return numpy


def stats_of_image(img: Any) -> dict[str, float]:
    """The seven statistics of one PIL image (any mode)."""
    from PIL import Image

    np = _np()
    grey = img.convert("L")
    full = np.asarray(grey, dtype=np.float32)
    h = max(1, round(grey.height * WORK_WIDTH / grey.width))
    work = np.asarray(grey.resize((WORK_WIDTH, h), Image.Resampling.BOX), dtype=np.float32)
    bg = float(np.percentile(work, 95))
    ink = float(np.percentile(full[:: max(1, full.shape[0] // 2000), :], 0.2))
    span = max(bg - ink, 1.0)
    lo, hi = ink + 0.25 * span, ink + 0.75 * span
    mid = float(((work > lo) & (work < hi)).mean())
    # noise: residual against the 3x3 box mean, over paper pixels away from ink
    pad = np.pad(work, 1, mode="edge")
    box = (
        sum(
            pad[1 + dy : 1 + dy + work.shape[0], 1 + dx : 1 + dx + work.shape[1]]
            for dy in (-1, 0, 1)
            for dx in (-1, 0, 1)
        )
        / 9.0
    )
    paper = box > (ink + 0.85 * span)
    resid = (work - box)[paper]
    if resid.size:
        med = float(np.median(resid))
        noise = float(1.4826 * np.median(np.abs(resid - med)))
    else:
        noise = 0.0
    step = np.abs(np.diff(full, axis=1))
    sharp = float(np.percentile(step, 99.5)) / span if step.size else 0.0
    # speckle: isolated dark pixels at the working size
    dark = work < (ink + 0.5 * span)
    dp = np.pad(dark, 1, mode="constant")
    neigh = dp[:-2, 1:-1] | dp[2:, 1:-1] | dp[1:-1, :-2] | dp[1:-1, 2:]
    speckle = float((dark & ~neigh).sum()) * 10000.0 / dark.size
    return {
        "bg": round(bg, 2),
        "ink": round(ink, 2),
        "mid": round(mid, 5),
        "noise": round(noise, 3),
        "sharp": round(min(sharp, 1.0), 4),
        "skew": round(skew_of(grey), 2) + 0.0,
        "speckle": round(speckle, 3),
    }


def skew_of(grey: Any) -> float:
    """The projection-profile skew estimate (degrees; positive = the page content is rotated counter-clockwise)."""
    from PIL import Image

    np = _np()
    h = max(1, round(grey.height * SKEW_WIDTH / grey.width))
    small = grey.resize((SKEW_WIDTH, h), Image.Resampling.BOX)
    arr = np.asarray(small, dtype=np.float32)
    thr = (float(np.percentile(arr, 95)) + float(np.percentile(arr, 1))) / 2.0
    ink = Image.fromarray(((arr < thr) * 255).astype("uint8"))
    best, best_angle = -1.0, 0.0
    n = int(round(SKEW_RANGE / SKEW_STEP))
    for k in range(-n, n + 1):
        angle = k * SKEW_STEP
        rot = np.asarray(
            ink.rotate(angle, resample=Image.Resampling.BILINEAR, fillcolor=0), dtype=np.float32
        )
        prof = rot.sum(axis=1)
        score = float(((prof[1:] - prof[:-1]) ** 2).sum())
        if score > best + 1e-9 or (abs(score - best) <= 1e-9 and abs(angle) < abs(best_angle)):
            best, best_angle = score, angle
    return 0.0 - best_angle


def stats(path: Path) -> dict[str, float]:
    from PIL import Image

    cap = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = (
        None  # a 600-dpi A3 page render is a large image, not a decompression bomb
    )
    try:
        with Image.open(path) as im:
            im.load()
            return stats_of_image(im)
    finally:
        Image.MAX_IMAGE_PIXELS = cap


def quantiles(
    values: list[float], qs: tuple[float, ...] = (0.0, 0.05, 0.5, 0.95, 1.0)
) -> list[float]:
    """Plain order-statistic quantiles (nearest rank), rounded like the statistics themselves."""
    if not values:
        return []
    s = sorted(values)
    return [round(s[min(len(s) - 1, max(0, round(q * (len(s) - 1))))], 4) for q in qs]
