"""OI-45 residual (1) — km-ocr-dots box geometry: canvas space -> page-render pixels. Pure, no I/O.

dots returns its layout boxes in the image processor's RESIZED canvas (Qwen2-VL ``smart_resize``),
not in the pixels of the render it was sent (the LLM client's ``_image_data_uri`` sends the file's
bytes verbatim). On the E-final store half the picture pages depart from that canvas by more than
20% on an axis, so a crop cut in raw dots coordinates would be wrong on half the population
(session-107 OI-45 plan F5; arm B read 66/97 boxes under the canvas normalisation, 0 under the
file one).

The three processor parameters are a PINNED SERVING REQUIREMENT (owner ruling R-109-6,
``docs/model-mapping.md`` note 7): the engine does not report them, so every dots re-serve runs
the coordinate probe (``scripts/oi45/dots_coord_probe.py``) before the crop lever may be on. The
per-page predicate below is the in-code guard for the OTHER direction: a served budget that GREW
puts boxes OUTSIDE the assumed canvas, and the page is refused; a budget that SHRANK puts them
inside at a fraction of it, which only the probe can catch (the predicate records it as
``under_fill``).

``smart_resize`` is pinned equal to the frozen instrument's ``eval/tools/ocr_bakeoff/armb.py``
copy by ``tests/unit/ingest/test_dots_geometry.py`` (that file is a frozen instrument and is never
edited, so the src copy lives here).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

#: The dots.ocr processor defaults — PINNED (R-109-6). Changing one is a serve-requirement change.
FACTOR = 28
MIN_PIXELS = 3136
MAX_PIXELS = 11289600
MAX_RATIO = 200
PARAMS_LABEL = f"f{FACTOR}/min{MIN_PIXELS}/max{MAX_PIXELS}"

#: dots emits extents a hair past the canvas edge (3822 vs 3808, 1653 vs 1652 — session-107 p06),
#: so the upper-side refusal tolerates 1%.
CANVAS_TOLERANCE = 0.01
#: The lower side: every element's extent under this fraction of the canvas on BOTH axes reads
#: ``under_fill`` — recorded, never a refusal (as a refusal it costs 11 of 115 correct pages).
CANVAS_FILL_MIN = 0.85

PREDICATES = ("holds", "under_fill", "outside")


def smart_resize(
    height: int,
    width: int,
    factor: int = FACTOR,
    min_pixels: int = MIN_PIXELS,
    max_pixels: int = MAX_PIXELS,
) -> tuple[int, int]:
    """Qwen2-VL / dots.ocr image resize -> ``(h_bar, w_bar)``, both multiples of ``factor``."""
    if max(height, width) / min(height, width) > MAX_RATIO:
        raise ValueError(
            f"aspect ratio must be < {MAX_RATIO}, got {max(height, width) / min(height, width)}"
        )
    h_bar = round(height / factor) * factor
    w_bar = round(width / factor) * factor
    if h_bar * w_bar > max_pixels:
        beta = math.sqrt((height * width) / max_pixels)
        h_bar = math.floor(height / beta / factor) * factor
        w_bar = math.floor(width / beta / factor) * factor
    elif h_bar * w_bar < min_pixels:
        beta = math.sqrt(min_pixels / (height * width))
        h_bar = math.ceil(height * beta / factor) * factor
        w_bar = math.ceil(width * beta / factor) * factor
    return h_bar, w_bar


def is_bbox(value: Any) -> bool:
    """A usable dots bbox: a list of four real numbers (bools excluded)."""
    return (
        isinstance(value, list)
        and len(value) == 4
        and all(isinstance(v, int | float) and not isinstance(v, bool) for v in value)
    )


def max_extent(boxes: list[Any]) -> tuple[float, float] | None:
    """The largest x and y any usable box reaches (over EVERY layout element, not only Pictures)."""
    good = [b for b in boxes if is_bbox(b)]
    if not good:
        return None
    return (max(max(b[0], b[2]) for b in good), max(max(b[1], b[3]) for b in good))


@dataclass(frozen=True)
class Canvas:
    render_w: int
    render_h: int
    canvas_w: int
    canvas_h: int

    @classmethod
    def for_render(cls, render_w: int, render_h: int) -> Canvas:
        h, w = smart_resize(render_h, render_w)
        return cls(render_w=render_w, render_h=render_h, canvas_w=w, canvas_h=h)

    def predicate(self, extent: tuple[float, float] | None) -> str:
        """``outside`` (refuse the page) / ``under_fill`` (record) / ``holds``."""
        if extent is None:
            return "holds"
        mx, my = extent
        if mx > self.canvas_w * (1 + CANVAS_TOLERANCE) or my > self.canvas_h * (
            1 + CANVAS_TOLERANCE
        ):
            return "outside"
        if mx < self.canvas_w * CANVAS_FILL_MIN and my < self.canvas_h * CANVAS_FILL_MIN:
            return "under_fill"
        return "holds"

    def to_render_rect(self, bbox: list[float]) -> tuple[int, int, int, int] | None:
        """Canvas bbox -> render-pixel rectangle: corner-normalised, scaled per axis, rounded
        OUTWARD (floor the origin, ceil the far corner), clamped to the render. ``None`` when the
        clamped rectangle is empty (a degenerate box)."""
        x0, x1 = sorted((float(bbox[0]), float(bbox[2])))
        y0, y1 = sorted((float(bbox[1]), float(bbox[3])))
        sx = self.render_w / self.canvas_w
        sy = self.render_h / self.canvas_h
        rx0 = max(0, math.floor(x0 * sx))
        ry0 = max(0, math.floor(y0 * sy))
        rx1 = min(self.render_w, math.ceil(x1 * sx))
        ry1 = min(self.render_h, math.ceil(y1 * sy))
        if rx1 <= rx0 or ry1 <= ry0:
            return None
        return (rx0, ry0, rx1, ry1)


def reading_order(boxes: list[Any], direction: Literal["ltr", "rtl"] = "ltr") -> list[int]:
    """Indices of ``boxes`` in reading order: usable boxes by (top, left) — by (top, RIGHT edge
    descending) when ``direction == "rtl"`` (Farsi DESIGN §2.1.3; the caller decides the page's
    direction, default ``ltr`` = the pre-FA order) — then the unusable ones in emitted order
    (they still get a record and an outcome)."""
    good = [i for i, b in enumerate(boxes) if is_bbox(b)]
    bad = [i for i, b in enumerate(boxes) if not is_bbox(b)]
    if direction == "rtl":
        good.sort(key=lambda i: (min(boxes[i][1], boxes[i][3]), -max(boxes[i][0], boxes[i][2])))
    else:
        good.sort(key=lambda i: (min(boxes[i][1], boxes[i][3]), min(boxes[i][0], boxes[i][2])))
    return good + bad
