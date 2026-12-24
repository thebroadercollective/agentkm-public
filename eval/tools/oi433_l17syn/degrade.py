"""OI-433 L17 synthetic re-test (R-145-36): the SCAN DEGRADER — parameterised, seeded, numpy + Pillow only.

``degrade(image, tier, seed)`` turns a drawn page (mode ``L``) into what a scan of its print-out looks like and
returns the RGB page the capture reads, with the parameters it drew. Effects, in order: skew (a small rotation),
resolution loss (down- then up-sampling), ink spread or thinning (a 3x3 rank filter), optical blur, paper and ink
tone (the page is no longer pure white on pure black), uneven illumination (a linear gradient plus a vignette),
sensor noise with a few pepper specks, binarisation (a share of pages: a bitonal scan) and JPEG compression
(a share of pages; not after binarisation). Faded, broken and missing table rules are made earlier, at draw time
(``draw.py``: they need the rule geometry).

TIERS. ``clean`` is the drawn page untouched (the control stratum). ``light``, ``medium`` and ``heavy`` are the
scanned strata: each parameter is drawn uniformly from the tier's range in ``TIERS``. The ranges were CHOSEN, before
any engine output existed, against label-free image statistics of the store's scanned table pages (``imgstats.py``;
``transfer.py envelope`` prints the comparison): the store's real scans sit at the clean end (no skew, no sensor
noise), its corpus-made simulated scans inside the light tier's noise and tone; ``medium`` and ``heavy`` go beyond
what the store holds on purpose (skew, heavier noise, lower resolution, bitonal pages) — the stress strata, whose
realism this corpus cannot confirm.

WHY NOT augraphy. The repository's scan simulator (eval/tools/render_scan_sim.py) uses augraphy from the corpus-prep
environment; its medium and severe tiers are not seed-reproducible (numba-side generators) and it adds stains and
streaks, which a layout reader may box as a ``Picture`` and so take the page off the route under test. cv2 and scipy
are not installed in the project environment and nothing is installed for this kit (TST.20): every effect here is a
few lines of numpy or a Pillow filter. The store's own simulated scans ARE augraphy renders, and the transfer check
reads them as a second, independent degradation family.

Deterministic for a given numpy / Pillow / libjpeg build: one ``numpy.random.default_rng(seed)`` and one
``random.Random(seed)`` per page. The pack registers the bytes it built (``pack.py``), so a host that renders
differently is refused rather than silently different.
"""

from __future__ import annotations

import io
import random
from typing import Any

TIER_NAMES = ("clean", "light", "medium", "heavy")
SCANNED_TIERS = ("light", "medium", "heavy")
#: per tier: parameter -> (low, high) of a uniform draw, or a probability for the two switches
TIERS: dict[str, dict[str, tuple[float, float]]] = {
    "light": {
        "skew_deg": (0.0, 0.4),
        "rescale": (0.85, 1.0),
        "blur_px": (0.3, 0.8),
        "paper": (240.0, 253.0),
        "ink": (0.0, 40.0),
        "gradient": (0.0, 4.0),
        "noise": (0.5, 2.5),
        "pepper": (0.0, 0.00005),
        "jpeg_quality": (75.0, 92.0),
        "p_jpeg": (0.6, 0.6),
        "p_binarise": (0.1, 0.1),
        "p_morph": (0.15, 0.15),
    },
    "medium": {
        "skew_deg": (0.2, 1.2),
        "rescale": (0.6, 0.9),
        "blur_px": (0.6, 1.4),
        "paper": (226.0, 248.0),
        "ink": (20.0, 80.0),
        "gradient": (3.0, 12.0),
        "noise": (2.0, 6.0),
        "pepper": (0.00003, 0.0003),
        "jpeg_quality": (45.0, 75.0),
        "p_jpeg": (0.8, 0.8),
        "p_binarise": (0.25, 0.25),
        "p_morph": (0.4, 0.4),
    },
    "heavy": {
        "skew_deg": (0.8, 2.5),
        "rescale": (0.55, 0.8),
        "blur_px": (0.8, 1.8),
        "paper": (205.0, 240.0),
        "ink": (40.0, 110.0),
        "gradient": (8.0, 25.0),
        "noise": (5.0, 12.0),
        "pepper": (0.0002, 0.001),
        "jpeg_quality": (22.0, 50.0),
        "p_jpeg": (0.9, 0.9),
        "p_binarise": (0.3, 0.3),
        "p_morph": (0.5, 0.5),
    },
}


#: a bitonal page keeps its text legible (see ``draw_params``); its rules are drawn no fainter than this grey, so the
#: threshold breaks a faint rule instead of deleting every rule of the table (``pack.py`` applies it at draw time)
BITONAL_RESCALE_MIN = 0.75
BITONAL_BLUR_MAX = 0.7
BITONAL_NOISE_MAX = 4.0
BITONAL_RULE_GREY_MAX = 110


def draw_params(tier: str, seed: int) -> dict[str, Any]:
    """The page's degradation parameters (JSON-able; recorded in the pack manifest)."""
    if tier not in TIER_NAMES:
        raise ValueError(f"unknown tier {tier!r}")
    if tier == "clean":
        return {"tier": "clean"}
    rng = random.Random(f"degrade:{seed}")
    t = TIERS[tier]

    def u(name: str) -> float:
        lo, hi = t[name]
        return round(rng.uniform(lo, hi), 5)

    binarise = rng.random() < t["p_binarise"][0]
    p = {
        "tier": tier,
        "skew_deg": round(u("skew_deg") * rng.choice((-1, 1)), 3),
        "rescale": u("rescale"),
        "morph": rng.choice(("thicken", "thin")) if rng.random() < t["p_morph"][0] else "none",
        "blur_px": u("blur_px"),
        "paper": u("paper"),
        "ink": u("ink"),
        "gradient": u("gradient"),
        "gradient_angle": round(rng.uniform(0.0, 6.28318), 4),
        "vignette": round(rng.uniform(0.0, 1.0), 3),
        "noise": u("noise"),
        "pepper": u("pepper"),
        "binarise": binarise,
        "binarise_at": round(rng.uniform(0.5, 0.62), 3),
        "jpeg_quality": int(u("jpeg_quality"))
        if (not binarise and rng.random() < t["p_jpeg"][0])
        else 0,
    }
    if binarise:  # a bitonal scan stays legible: the threshold is taken on a sharper, quieter image, no rank filter
        p["morph"] = "none"
        p["rescale"] = max(p["rescale"], BITONAL_RESCALE_MIN)
        p["blur_px"] = min(p["blur_px"], BITONAL_BLUR_MAX)
        p["noise"] = min(p["noise"], BITONAL_NOISE_MAX)
    return p


def degrade(image: Any, tier: str, seed: int) -> tuple[Any, dict[str, Any]]:
    """(the RGB page, its parameters). ``image`` is the drawn page, mode ``L``."""
    import numpy as np
    from PIL import Image, ImageFilter

    p = draw_params(tier, seed)
    if tier == "clean":
        return image.convert("RGB"), p
    img = image.convert("L")
    w, h = img.size
    if p["skew_deg"]:
        img = img.rotate(p["skew_deg"], resample=Image.Resampling.BICUBIC, fillcolor=255)
    if p["rescale"] < 0.999:
        small = img.resize(
            (max(1, round(w * p["rescale"])), max(1, round(h * p["rescale"]))),
            Image.Resampling.BILINEAR,
        )
        img = small.resize((w, h), Image.Resampling.BICUBIC)
    if p["morph"] == "thicken":
        img = img.filter(ImageFilter.MinFilter(3))
    elif p["morph"] == "thin":
        img = img.filter(ImageFilter.MaxFilter(3))
    img = img.filter(ImageFilter.GaussianBlur(p["blur_px"]))
    a = np.asarray(img, dtype=np.float32) / 255.0
    a = p["ink"] + (p["paper"] - p["ink"]) * a  # paper and ink tone
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    u = (xx / max(1, w - 1) - 0.5) * np.cos(p["gradient_angle"]) + (
        yy / max(1, h - 1) - 0.5
    ) * np.sin(p["gradient_angle"])
    r2 = (xx / max(1, w - 1) - 0.5) ** 2 + (yy / max(1, h - 1) - 0.5) ** 2
    a = a + p["gradient"] * 2.0 * u - p["gradient"] * p["vignette"] * 2.0 * r2
    rng = np.random.default_rng(seed)
    a = a + rng.normal(0.0, p["noise"], size=a.shape).astype(np.float32)
    if p["pepper"]:
        a[rng.random(a.shape) < p["pepper"]] = p["ink"]
    if p["binarise"]:
        cut = p["ink"] + (p["paper"] - p["ink"]) * p["binarise_at"]
        a = np.where(a < cut, 0.0, 255.0)
    out = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
    if p["jpeg_quality"]:
        buf = io.BytesIO()
        out.save(buf, format="JPEG", quality=p["jpeg_quality"], subsampling=0)
        buf.seek(0)
        out = Image.open(buf)
        out.load()
    return out.convert("RGB"), p
