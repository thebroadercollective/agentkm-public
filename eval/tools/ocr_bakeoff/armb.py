"""OI-11 / W8-4 step 3 row 3 — the ARM-B figure-localisation diagnostic, REPORT-ONLY.

    python -m ocr_bakeoff.armb score   [--population <jsonl>] --run <run_dir> \
        [--normalisation canvas|file|both] [--out <json>]
    python -m ocr_bakeoff.armb confirm --run <run_dir> --page-id <id> [--out <json>]
    python -m ocr_bakeoff.armb population --out <jsonl>

Task plan §2.6, pre-registered before any number exists:

* **Population** — the rows of ``eval/packs/ocr-bakeoff/arm-b-reference.jsonl`` whose page is
  within the scan half's ``pages_emitted`` AND whose scan-half page image exists under
  ``/srv/km/derived/pages/<scan sha>/NNNN.png``: **56** pages, 97 reference boxes, 16
  documents. The other 406 reference rows are unreachable because the scan render was capped at
  20 pages, so the population is BIASED toward the first pages of long documents. ``--population``
  takes the committed ``arm-b`` page-set jsonl (row 1's) instead, so the reading runs over the
  set the leg actually transcribed.
* **Coordinate mapping** — both sides become page FRACTIONS over DIFFERENT denominators: the
  reference box (digital PDF points) ÷ the digital page's declared ``page_geometry``; the dots
  box ÷ the ``smart_resize`` CANVAS computed from the SENT FILE's pixel dims with the
  pre-registered, ATTESTED processor parameters (factor 28, min_pixels 3136, max_pixels
  11289600). Dividing by the file dims instead shrinks a candidate box by ~2.2-2.4x per axis on
  this population. ``--normalisation both`` emits the reading under BOTH, each labelled — the
  §2.6 fallback if the C0 confirmation does not hold.
* **Matching** — IoU >= 0.5, greedy one-to-one in descending IoU; precision, recall and the
  FULL IoU distribution; boxes outside [0, 1] after normalisation are COUNTED and reported,
  never clipped. Captions are excluded on both sides. The ``Picture``-flag page classifier is
  scored SEPARATELY. Both bias directions are printed beside every number.

The ``confirm`` reading is §2.6's C0 coordinate-space confirmation: a page's max box extent
against BOTH spaces and the two-sided predicate (inside the canvas AND >= 0.85 of it on one
axis) emitted AS DATA — no verdict word, here or anywhere else in this file: a diagnostic is
not a gate (D-IMPL-278 decision 1), and this instrument carries no bound, no threshold and no
``km.strata_gates`` row. A unit test greps for it.

Arm B runs on the CANDIDATE only — the incumbent emits no block structure, so its absence is
not an omission.
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import statistics
import sys
from pathlib import Path
from typing import Any

from ocr_bakeoff import collapse_by_unit

REPO_ROOT = Path(__file__).resolve().parents[3]
ARM_B_REFERENCE = REPO_ROOT / "eval" / "packs" / "ocr-bakeoff" / "arm-b-reference.jsonl"
PAIRS_JSON = REPO_ROOT / "eval" / "real" / "gold" / "ocr-differential" / "pairs.json"
PAGES_ROOT = Path("/srv/km/derived/pages")

#: The dots.ocr processor defaults — an ATTESTED ASSUMPTION (§2.6), not a measured value: the
#: vLLM engine does not expose its processor config over the OpenAI-compatible surface. The
#: SAME function as the committed demonstration
#: ``eval/reports/session-98/w8-4/step3/probes/smart_resize_probe.py``.
FACTOR = 28
MIN_PIXELS = 3136
MAX_PIXELS = 11289600
MAX_RATIO = 200

IOU_THRESHOLD = 0.5
#: The lower side of §2.6's two-sided C0 predicate.
CANVAS_FILL_MIN = 0.85
#: Candidate boxes are the dots ``Picture`` elements; ``Caption`` is excluded on both sides,
#: the convention the reference header declares.
CANDIDATE_CATEGORY = "Picture"
EXCLUDED_CATEGORIES = ("Caption",)

BIASES = {
    "vector_drawings": (
        "vector-drawn figures are NOT in the reference (embedded raster/vector image placements "
        "only), so a correct `Picture` on one scores as a false positive — precision is biased "
        "DOWN. Not corrected for."
    ),
    "geometric_degradation": (
        "augraphy's geometric degradation at the medium/heavy/severe tiers displaces content "
        "relative to the digital page, so a correctly found figure can fall below IoU 0.5 — "
        "recall is biased DOWN. The full IoU distribution is emitted so a threshold artefact is "
        "visible as a cluster just below 0.5 rather than read as a loss."
    ),
    "page_cap": (
        "the scan renders were capped at 20 pages, so 406 of the 462 reference rows are "
        "unreachable and the population is biased toward the FIRST pages of long documents."
    ),
    "furniture": (
        "furniture is FILTERED OUT of the reference, so a dots `Picture` box on a running logo "
        "scores as a false positive rather than biasing recall down."
    ),
}
ARM_NOTE = "candidate only — the incumbent emits no block structure (§2.6)"


# --------------------------------------------------------------------------- geometry


def smart_resize(
    height: int,
    width: int,
    factor: int = FACTOR,
    min_pixels: int = MIN_PIXELS,
    max_pixels: int = MAX_PIXELS,
) -> tuple[int, int]:
    """Qwen2-VL / dots.ocr image resize. Returns ``(h_bar, w_bar)``, both multiples of
    ``factor`` — byte-for-byte the behaviour of the committed probe."""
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


def iou(a: list[float], b: list[float]) -> float:
    """Intersection over union of two ``[x0, y0, x1, y1]`` boxes."""
    ax0, ay0, ax1, ay1 = (float(v) for v in a)
    bx0, by0, bx1, by1 = (float(v) for v in b)
    ax0, ax1 = min(ax0, ax1), max(ax0, ax1)
    ay0, ay1 = min(ay0, ay1), max(ay0, ay1)
    bx0, bx1 = min(bx0, bx1), max(bx0, bx1)
    by0, by1 = min(by0, by1), max(by0, by1)
    iw = max(0.0, min(ax1, bx1) - max(ax0, bx0))
    ih = max(0.0, min(ay1, by1) - max(ay0, by0))
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    union = (ax1 - ax0) * (ay1 - ay0) + (bx1 - bx0) * (by1 - by0) - inter
    return inter / union if union > 0 else 0.0


def greedy_match(
    reference: list[list[float]],
    candidate: list[list[float]],
    threshold: float = IOU_THRESHOLD,
) -> tuple[list[tuple[int, int, float]], list[dict]]:
    """Greedy ONE-TO-ONE matching in descending IoU.

    Returns ``(matches at or above threshold, every greedy pair taken)`` — the pairs are the
    distribution, so a pair just below the threshold stays visible.
    """
    pairs = sorted(
        (
            {"ref": i, "cand": j, "iou": iou(r, c)}
            for i, r in enumerate(reference)
            for j, c in enumerate(candidate)
        ),
        key=lambda p: (-p["iou"], p["ref"], p["cand"]),
    )
    used_ref: set[int] = set()
    used_cand: set[int] = set()
    taken: list[dict] = []
    matches: list[tuple[int, int, float]] = []
    for pair in pairs:
        if pair["iou"] <= 0.0:
            continue
        if pair["ref"] in used_ref or pair["cand"] in used_cand:
            continue
        used_ref.add(int(pair["ref"]))
        used_cand.add(int(pair["cand"]))
        taken.append(pair)
        if pair["iou"] >= threshold:
            matches.append((int(pair["ref"]), int(pair["cand"]), float(pair["iou"])))
    return matches, taken


# ------------------------------------------------------------------------- population


def _slug_language(pair: dict) -> str:
    """§2.1's TOTAL language rule — 17 of the 56 pairs declare no ``language``."""
    declared = pair.get("language")
    if declared:
        return str(declared)
    return "ru" if "_ru_" in str(pair.get("slug") or "") else "en"


def page_image_path(scan_sha256: str, page: int, pages_root: Path = PAGES_ROOT) -> Path:
    return Path(pages_root) / str(scan_sha256) / f"{int(page):04d}.png"


def _image_exists(image: Path) -> bool:
    """Whether a page raster is on THIS host (under ``pages_root``).

    A named seam (the OI-329 class): the rasters are host state that a dev reset clears
    (``/srv/km/derived/pages``), so the unit tests replace this predicate and pin the
    population from the committed reference + pairs alone; only a host-gated test reads the
    real answer.
    """
    return Path(image).exists()


def build_population(
    reference_path: Path | None = None,
    pairs_path: Path | None = None,
    pages_root: Path = PAGES_ROOT,
) -> tuple[list[dict], dict]:
    """§2.6's population: the reference rows within ``pages_emitted`` whose page image exists."""
    reference_path = Path(reference_path or ARM_B_REFERENCE)
    pairs_path = Path(pairs_path or PAIRS_JSON)
    pairs = {
        str(p["pair_id"]): p for p in json.loads(pairs_path.read_text(encoding="utf-8"))["pairs"]
    }
    rows: list[dict] = []
    census = {
        "rows_total": 0,
        "pair_unknown": 0,
        "beyond_pages_emitted": 0,
        "image_missing": 0,
        "kept": 0,
    }
    for line in reference_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("_header"):
            continue
        census["rows_total"] += 1
        pair = pairs.get(str(row.get("pair_id")))
        if pair is None:
            census["pair_unknown"] += 1
            continue
        page = int(row["page"])
        if page > int(pair["scan"]["pages_emitted"]):
            census["beyond_pages_emitted"] += 1
            continue
        scan_sha = str(pair["scan"]["sha256"])
        image = page_image_path(scan_sha, page, pages_root)
        if not _image_exists(image):
            census["image_missing"] += 1
            continue
        census["kept"] += 1
        rows.append(
            {
                "page_id": f"{scan_sha[:12]}-{page:04d}",
                "pair_id": str(row["pair_id"]),
                "slug": str(pair.get("slug") or ""),
                "scan_sha256": scan_sha,
                "digital_sha256": str(row.get("digital_sha256") or ""),
                "page": page,
                "page_geometry": row["page_geometry"],
                "boxes": row.get("boxes") or [],
                "boxes_n": int(row.get("boxes_n") or 0),
                "degradation_tier": str(pair.get("degradation_tier") or ""),
                "language": _slug_language(pair),
                "image_path": str(image),
            }
        )
    return rows, census


def load_population(path: Path) -> list[dict]:
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("_header"):
            continue
        rows.append(row)
    return rows


# ------------------------------------------------------------------------ run reading


def load_run(run_dir: Path) -> list[dict]:
    path = Path(run_dir) / "raw.jsonl"
    rows = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    pages = [r for r in rows if r.get("kind") is None and r.get("page_id")]
    latest, _superseded = collapse_by_unit(pages)
    return latest


def _index_runs(run_dirs: list[Path]) -> dict[tuple[str, int], dict]:
    index: dict[tuple[str, int], dict] = {}
    for run_dir in run_dirs:
        for row in load_run(Path(run_dir)):
            key = (str(row.get("sha256") or ""), int(row.get("page") or 0))
            index.setdefault(key, row)
            index.setdefault((str(row.get("page_id")), -1), row)
    return index


def _parse_layout(raw: Any) -> list[dict] | None:
    if not raw or not isinstance(raw, str):
        return None
    from km.ingest.ocr import _strip_json_fence as strip

    try:
        elements = json.loads(strip(raw))
    except Exception:  # noqa: BLE001 - an unparsable body is a counted shape, not a crash
        return None
    if not isinstance(elements, list):
        return None
    return [el for el in elements if isinstance(el, dict)]


def candidate_boxes(elements: list[dict]) -> list[list[float]]:
    """The dots ``Picture`` boxes; ``Caption`` elements are excluded (both sides)."""
    out = []
    for el in elements:
        category = el.get("category")
        if category in EXCLUDED_CATEGORIES or category != CANDIDATE_CATEGORY:
            continue
        box = el.get("bbox")
        if isinstance(box, list) and len(box) == 4:
            out.append([float(v) for v in box])
    return out


def _image_dims(row: dict) -> tuple[int, int] | None:
    """``(width, height)`` of the SENT file — from the population row, else from disk."""
    w, h = row.get("image_width"), row.get("image_height")
    if w and h:
        return int(w), int(h)
    path = row.get("image_path") or str(
        page_image_path(str(population_field(row, "scan_sha256")), int(row["page"]))
    )
    if not Path(path).exists():
        return None
    from PIL import Image

    with Image.open(path) as im:
        return int(im.size[0]), int(im.size[1])


def _out_of_range(box: list[float]) -> bool:
    return any(v < 0.0 or v > 1.0 for v in box)


def _inverted(box: list[float]) -> bool:
    """A malformed emission: ``x1 < x0`` or ``y1 < y0`` (round-1 NOTE 6).

    ``iou`` re-orients such a box so one bad corner order cannot silently read as IoU 0; the
    re-orientation is COUNTED and reported rather than left invisible.
    """
    return box[2] < box[0] or box[3] < box[1]


#: The committed ``eval/packs/ocr-bakeoff/pilot/arm-b.jsonl`` (row 1) is the PRIMARY population
#: input and names the scan sha / tier / document by the pilot-manifest schema (``sha256``,
#: ``tier``, ``filename``); the reference-derived fallback this module can build itself names
#: them ``scan_sha256`` / ``degradation_tier`` / ``slug``. ONE accessor reads both spellings
#: (round-1 MINOR 2) so the per-tier breakdown reads the real tiers on the set the leg runs.
FIELD_SPELLINGS = {
    "scan_sha256": ("scan_sha256", "sha256"),
    "degradation_tier": ("degradation_tier", "tier"),
    "slug": ("slug", "filename"),
}


def population_field(row: dict, field: str) -> Any:
    """``row``'s value for ``field`` under either committed spelling."""
    for key in FIELD_SPELLINGS.get(field, (field,)):
        value = row.get(key)
        if value not in (None, ""):
            return value
    return None


# ---------------------------------------------------------------------------- scoring


def score(
    population: list[dict],
    run_dirs: list[Path],
    normalisation: str = "canvas",
) -> dict:
    """The arm-B localisation reading under ONE normalisation."""
    if normalisation not in ("canvas", "file"):
        raise ValueError("normalisation must be 'canvas' or 'file'")
    index = _index_runs([Path(r) for r in run_dirs])

    pages_missing: list[str] = []
    pages_no_image: list[str] = []
    pages_no_layout: list[str] = []
    per_page: list[dict] = []
    all_pairs: list[float] = []
    ref_best: list[float] = []
    out_of_range_detail: list[dict] = []
    n_ref = n_cand = n_matched = 0
    ref_oor = cand_oor = 0
    ref_inverted = cand_inverted = 0
    inverted_detail: list[dict] = []
    tp = fp = fn = tn = 0

    for row in population:
        page_id = str(row.get("page_id") or "")
        key = (str(population_field(row, "scan_sha256") or ""), int(row.get("page") or 0))
        dots = index.get(key) or index.get((page_id, -1))
        if dots is None:
            pages_missing.append(page_id)
            continue
        dims = _image_dims(row)
        if dims is None:
            pages_no_image.append(page_id)
            continue
        file_w, file_h = dims
        canvas_h, canvas_w = smart_resize(file_h, file_w)
        den_w, den_h = (canvas_w, canvas_h) if normalisation == "canvas" else (file_w, file_h)

        geom = row["page_geometry"]
        ref_norm = []
        for box in row.get("boxes") or []:
            bbox = [float(v) for v in box["bbox"]]
            nb = [
                bbox[0] / float(geom["width"]),
                bbox[1] / float(geom["height"]),
                bbox[2] / float(geom["width"]),
                bbox[3] / float(geom["height"]),
            ]
            if _out_of_range(nb):
                ref_oor += 1
                out_of_range_detail.append({"page_id": page_id, "side": "reference", "box": nb})
            if _inverted(nb):
                ref_inverted += 1
                inverted_detail.append({"page_id": page_id, "side": "reference", "box": nb})
            ref_norm.append(nb)

        elements = _parse_layout(dots.get("dots_layout_json"))
        if elements is None:
            pages_no_layout.append(page_id)
            elements = []
        cand_norm = []
        for bbox in candidate_boxes(elements):
            nb = [bbox[0] / den_w, bbox[1] / den_h, bbox[2] / den_w, bbox[3] / den_h]
            if _out_of_range(nb):
                cand_oor += 1
                out_of_range_detail.append({"page_id": page_id, "side": "candidate", "box": nb})
            if _inverted(nb):
                cand_inverted += 1
                inverted_detail.append({"page_id": page_id, "side": "candidate", "box": nb})
            cand_norm.append(nb)

        matches, pairs = greedy_match(ref_norm, cand_norm, IOU_THRESHOLD)
        n_ref += len(ref_norm)
        n_cand += len(cand_norm)
        n_matched += len(matches)
        all_pairs.extend(float(p["iou"]) for p in pairs)
        for ref_box in ref_norm:
            ref_best.append(max((iou(ref_box, c) for c in cand_norm), default=0.0))

        predicted = bool(dots.get("picture_flagged"))
        actual = bool(ref_norm)
        tp += int(predicted and actual)
        fp += int(predicted and not actual)
        fn += int(actual and not predicted)
        tn += int(not predicted and not actual)

        per_page.append(
            {
                "page_id": page_id,
                "slug": population_field(row, "slug"),
                "degradation_tier": population_field(row, "degradation_tier"),
                "language": row.get("language"),
                "file_dims": {"width": file_w, "height": file_h},
                "canvas": {"width": canvas_w, "height": canvas_h},
                "reference_boxes": len(ref_norm),
                "candidate_boxes": len(cand_norm),
                "matched": len(matches),
                "ious": [round(float(p["iou"]), 6) for p in pairs],
                "picture_flagged": predicted,
            }
        )

    negatives = fp + tn
    classifier = {
        "true_positives": tp,
        "false_positives": fp,
        "false_negatives": fn,
        "true_negatives": tn,
        "positives": tp + fn,
        "negatives": negatives,
        "recall": (tp / (tp + fn)) if (tp + fn) else None,
        "precision": (tp / (tp + fp)) if (tp + fp) else None,
        "note": (
            "the `Picture`-flag PAGE classifier, scored SEPARATELY from localisation — the "
            "D-IMPL-18 claim most likely to survive."
        ),
    }
    if negatives == 0:
        classifier["precision"] = None
        classifier["precision_note"] = (
            "there is no negative page in this population — every row carries at least one reference "
            "box, which is true of the whole arm-B reference — so classifier precision is NOT "
            "computable here; only recall is. Reported rather than rendered as a trivial 1.0."
        )

    return {
        "reading": "arm-b",
        "report_only": True,
        "arm": ARM_NOTE,
        "normalisation": normalisation,
        "normalisation_note": (
            "candidate boxes ÷ the smart_resize CANVAS (factor 28, min_pixels 3136, max_pixels "
            "11289600 — an ATTESTED ASSUMPTION, §2.6), reference boxes ÷ the digital page's "
            "declared page_geometry"
            if normalisation == "canvas"
            else "candidate boxes ÷ the SENT FILE's pixel dims — the §2.6 fallback reading, "
            "which shrinks a candidate box by ~2.2-2.4x per axis on the >= 54 MP pages"
        ),
        "iou_threshold": IOU_THRESHOLD,
        "matching": "greedy one-to-one in descending IoU",
        "caption_convention": "caption-excluded on both sides",
        "pages_in_population": len(population),
        "pages_scored": len(per_page),
        "pages_missing": pages_missing,
        "pages_without_an_image": pages_no_image,
        "pages_without_a_parsed_layout": pages_no_layout,
        "reference_boxes": n_ref,
        "candidate_boxes": n_cand,
        "matched": n_matched,
        "precision": (n_matched / n_cand) if n_cand else None,
        "recall": (n_matched / n_ref) if n_ref else None,
        "reference_boxes_out_of_range": ref_oor,
        "candidate_boxes_out_of_range": cand_oor,
        "out_of_range_detail": out_of_range_detail,
        "out_of_range_note": "counted and reported as emitted — never clipped",
        "reference_boxes_inverted": ref_inverted,
        "candidate_boxes_inverted": cand_inverted,
        "inverted_detail": inverted_detail,
        "inverted_note": (
            "a box emitted with x1 < x0 or y1 < y0 is RE-ORIENTED by the IoU scorer (so one bad "
            "corner order does not read as IoU 0) and the re-orientation is counted here — an "
            "undisclosed normalisation of a malformed emission would otherwise be invisible "
            "(round-1 NOTE 6)."
        ),
        "iou_distribution": _distribution(all_pairs),
        "iou_best_per_reference_box": _distribution(ref_best),
        "picture_flag_classifier": classifier,
        "by_tier": _by_key(per_page, "degradation_tier"),
        "per_page": per_page,
        "biases": BIASES,
    }


def _distribution(values: list[float]) -> dict:
    values = sorted(float(v) for v in values)
    if not values:
        return {"n": 0, "values": []}
    return {
        "n": len(values),
        "min": values[0],
        "p50": statistics.median(values),
        "max": values[-1],
        "at_or_above_threshold": sum(1 for v in values if v >= IOU_THRESHOLD),
        "in_0_4_to_0_5": sum(1 for v in values if 0.4 <= v < IOU_THRESHOLD),
        "values": [round(v, 6) for v in values],
    }


def _by_key(per_page: list[dict], key: str) -> dict:
    out: dict[str, dict] = {}
    for page in per_page:
        bucket = out.setdefault(
            str(page.get(key)),
            {"pages": 0, "reference_boxes": 0, "candidate_boxes": 0, "matched": 0},
        )
        bucket["pages"] += 1
        bucket["reference_boxes"] += page["reference_boxes"]
        bucket["candidate_boxes"] += page["candidate_boxes"]
        bucket["matched"] += page["matched"]
    return out


def score_both(population: list[dict], run_dirs: list[Path]) -> dict:
    """§2.6's fallback: the reading under BOTH normalisations, each labelled."""
    return {
        "reading": "arm-b",
        "report_only": True,
        "arm": ARM_NOTE,
        "normalisation": "both",
        "normalisation_note": (
            "emitted under BOTH normalisations and LABELLED, the §2.6 fallback: the processor "
            "parameters are an attested assumption and the canvas reading is the pre-registered "
            "one only while the C0 confirmation holds."
        ),
        "by_normalisation": {
            "canvas": score(population, run_dirs, "canvas"),
            "file": score(population, run_dirs, "file"),
        },
        "biases": BIASES,
    }


# ------------------------------------------------------------- the C0 confirmation


def confirm(row: dict, file_width: int, file_height: int) -> dict:
    """§2.6's C0 reader: the max box extent against BOTH spaces, as DATA.

    The predicate is two-sided — the extent must lie INSIDE the computed canvas (upper side)
    AND reach >= 0.85 of it on at least one axis (lower side: a served ``max_pixels`` smaller
    than the assumed value would leave every box short by the linear ratio). It is emitted as a
    boolean beside its two halves, with no verdict word attached.
    """
    elements = _parse_layout(row.get("dots_layout_json")) or []
    boxes = [
        [float(v) for v in el["bbox"]]
        for el in elements
        if isinstance(el.get("bbox"), list) and len(el["bbox"]) == 4
    ]
    canvas_h, canvas_w = smart_resize(int(file_height), int(file_width))
    if not boxes:
        return {
            "reading": "arm-b-c0-confirmation",
            "report_only": True,
            "page_id": row.get("page_id"),
            "elements": len(elements),
            "boxes": 0,
            "file_dims": {"width": int(file_width), "height": int(file_height)},
            "canvas": {"width": canvas_w, "height": canvas_h},
            "max_box_extent": None,
            "predicate": "inside the canvas AND >= 0.85 of it on at least one axis",
            "inside_canvas": None,
            "reaches_0_85_on_one_axis": None,
            "two_sided_predicate": None,
        }
    max_x = max(max(b[0], b[2]) for b in boxes)
    max_y = max(max(b[1], b[3]) for b in boxes)
    cx, cy = max_x / canvas_w, max_y / canvas_h
    inside = max_x <= canvas_w and max_y <= canvas_h
    reaches = max(cx, cy) >= CANVAS_FILL_MIN
    return {
        "reading": "arm-b-c0-confirmation",
        "report_only": True,
        "page_id": row.get("page_id"),
        "elements": len(elements),
        "boxes": len(boxes),
        "file_dims": {"width": int(file_width), "height": int(file_height)},
        "canvas": {"width": canvas_w, "height": canvas_h},
        "smart_resize_parameters": {
            "factor": FACTOR,
            "min_pixels": MIN_PIXELS,
            "max_pixels": MAX_PIXELS,
            "status": "ATTESTED ASSUMPTION — the dots.ocr processor defaults (§2.6)",
        },
        "max_box_extent": {"x": max_x, "y": max_y},
        "canvas_fraction": {"x": cx, "y": cy},
        "file_fraction": {"x": max_x / float(file_width), "y": max_y / float(file_height)},
        "predicate": "inside the canvas AND >= 0.85 of it on at least one axis",
        "inside_canvas": inside,
        "reaches_0_85_on_one_axis": reaches,
        "two_sided_predicate": bool(inside and reaches),
        "predicate_note": (
            "emitted as DATA, not as a verdict: if either side does not hold, §2.6's fallback "
            "binds (both normalisations emitted, the arm-B reading labelled with which one it is "
            "under and that the processor parameters are unconfirmed). No parameter is re-fitted "
            "after the fact."
        ),
    }


# -------------------------------------------------------------------------------- CLI


def _stamp() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")


def _emit(doc: dict, out: str | None) -> int:
    text = json.dumps(doc, ensure_ascii=False, indent=1)
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(text + "\n", encoding="utf-8")
        print(f"wrote {out}")
    else:
        print(text)
    return 0


def _resolve_population(args: argparse.Namespace) -> list[dict]:
    if args.population:
        return load_population(Path(args.population))
    rows, census = build_population()
    print(f"population built from the reference: {census}", file=sys.stderr)
    return rows


def _run_score(args: argparse.Namespace) -> int:
    population = _resolve_population(args)
    runs = [Path(r) for r in args.run]
    if args.normalisation == "both":
        doc = score_both(population, runs)
    else:
        doc = score(population, runs, args.normalisation)
    doc = {
        "kind": "ocr-bakeoff-armb",
        "generated_utc": _stamp(),
        "population_path": args.population,
        "runs": [str(r) for r in runs],
        **doc,
    }
    for line in (
        f"pages in population: {len(population)}",
        f"biases (reported, never corrected for): {', '.join(sorted(BIASES))}",
    ):
        print(line)
    return _emit(doc, args.out)


def _run_confirm(args: argparse.Namespace) -> int:
    row = None
    for run_dir in args.run:
        for candidate in load_run(Path(run_dir)):
            if str(candidate.get("page_id")) == str(args.page_id):
                row = candidate
                break
        if row is not None:
            break
    if row is None:
        print(f"page {args.page_id} is in none of the given run roots", file=sys.stderr)
        return 2
    if args.file_width and args.file_height:
        width, height = int(args.file_width), int(args.file_height)
    else:
        dims = _image_dims(
            {
                "image_path": args.image
                or str(page_image_path(str(row.get("sha256")), int(row.get("page") or 0))),
            }
        )
        if dims is None:
            print("the sent file's pixel dims are not readable", file=sys.stderr)
            return 2
        width, height = dims
    doc = {
        "kind": "ocr-bakeoff-armb",
        "generated_utc": _stamp(),
        "runs": [str(r) for r in args.run],
        **confirm(row, file_width=width, file_height=height),
    }
    return _emit(doc, args.out)


def _run_population(args: argparse.Namespace) -> int:
    rows, census = build_population()
    text = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text + "\n", encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        print(text)
    print(json.dumps(census))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ocr_bakeoff.armb", description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)

    sc = sub.add_parser("score", help="the arm-B localisation reading (§2.6)")
    sc.add_argument(
        "--population",
        default=None,
        help="a page-set jsonl (row 1's arm-b set); default: built from the reference",
    )
    sc.add_argument("--run", action="append", default=[], required=True)
    sc.add_argument("--normalisation", choices=("canvas", "file", "both"), default="canvas")
    sc.add_argument("--out", default=None)
    sc.set_defaults(func=_run_score)

    cf = sub.add_parser("confirm", help="§2.6's C0 coordinate-space confirmation reader")
    cf.add_argument("--run", action="append", default=[], required=True)
    cf.add_argument("--page-id", required=True)
    cf.add_argument("--image", default=None, help="the sent file, if not at the derived path")
    cf.add_argument("--file-width", type=int, default=0)
    cf.add_argument("--file-height", type=int, default=0)
    cf.add_argument("--out", default=None)
    cf.set_defaults(func=_run_confirm)

    pp = sub.add_parser("population", help="write §2.6's population as a jsonl")
    pp.add_argument("--out", default=None)
    pp.set_defaults(func=_run_population)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
