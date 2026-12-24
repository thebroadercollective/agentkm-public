#!/usr/bin/env python3
"""A8 / D1 — the caption-content probe (session 74, build plan §3 L5, binding A8-3).

**The question this tool answers, and the one it does not.** OI-252's figure-recovery
design (``docs/plans/evolution-2/a8-figure-recovery-design.md``) proposes an L2 seam that
turns VLM-minted figure text into canonical, extraction-eligible text. That seam is only
worth building if the *model* can read the fact off the raster at all. D1 measures the
MODEL half alone: mint the rasters/clips exactly as the proposed L1 routes would, hand each
to ``km-ocr`` under the FROZEN production caption prompt, and score whether the planted
fact values appear in the returned text. It says nothing about whether the pipeline would
then chunk and extract them — that is D2, next session, end to end.

Two subcommands, deliberately split so the pre-registration can pin the inputs by sha
BEFORE any model call is made (binding A8-3 / ``[F10]``):

    mint    — export the six rasters/clips. NO model call, no network, no DB.
    probe   — call ``km-ocr`` once per image through ``km.common.llm``, score, report.

Scoring is pre-registered in ``eval/reports/session-74/a8-figure-recovery/PREREG-d1.md``;
the code here IS the scorer that document pins (:func:`score_fact`, :func:`normalise`,
:data:`RELATION_CUES`). Nothing in this file may change after that document is committed
without a stated amendment in it.

Locality: every model call goes through ``km.common.llm.LLMClient`` → ``km-dispatch`` →
LiteLLM → ``km-ocr``. No external API, no direct vLLM call. ``LLMClient.ocr_page`` sets
``extra_body={"cache": {"no-cache": True}}`` itself (``llm.py:1418``), so every call is
cache-busted per OI-57; this tool relies on that rather than re-setting it.

Usage
-----
    set -a; . /etc/km/env; set +a
    PYTHONPATH=$PWD/src /home/user/source/agentkm/.venv/bin/python eval/tools/a8_caption_probe.py \
        mint --out-dir eval/reports/session-74/a8-figure-recovery
    PYTHONPATH=$PWD/src /home/user/source/agentkm/.venv/bin/python eval/tools/a8_caption_probe.py \
        probe --out-dir eval/reports/session-74/a8-figure-recovery --width 4
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import unicodedata
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import fitz

REPO = Path(__file__).resolve().parents[2]
CORPUS = REPO / "eval" / "synthetic-t4" / "corpus"
GOLD = REPO / "eval" / "synthetic-t4" / "gold" / "facts.jsonl"
CAPTION_PROMPT = REPO / "prompts" / "ocr" / "caption-v1.md"
#: A8 / L2 §6.1's two-section prompt. D1b re-runs the SAME six frozen images under it and is a
#: NEW pre-registration (`PREREG-d1b.md`) that inherits nothing from D1's (binding A8-B2).
FIGURE_PROMPT = REPO / "prompts" / "ocr" / "figure-v1.md"
PROMPTS: dict[str, Path] = {"caption-v1": CAPTION_PROMPT, "figure-v1": FIGURE_PROMPT}

#: The ``[ocr].caption_max_tokens`` value in km.toml at pin time. Pinned HERE (not read
#: from km.toml) so a later config edit cannot silently move a pre-registered probe input;
#: the PREREG records both this constant and the live km.toml value.
CAPTION_MAX_TOKENS = 512

#: Clip render DPI for the two PDF-vector routes. 200 = ``parse.py:904``, the ONLY
#: clip-render precedent in the pipeline (the oversized-table raster), so the probe renders
#: what the build would render.
VECTOR_CLIP_DPI = 200
#: Points of padding around a vector cluster's union bbox before clipping. Small on
#: purpose: labels that belong to a schematic node sit inside its box, and a large pad
#: would drag unrelated body text into the clip and inflate the reading.
VECTOR_CLIP_PAD_PT = 6.0
#: Two drawings join one cluster when their bboxes come within this many points. 12 pt is
#: just over one line height: it bridges an arrowhead to the box it points at without
#: bridging the schematic to the paragraph below it.
VECTOR_CLUSTER_GAP_PT = 12.0
#: A cluster must cover at least this fraction of the page and carry at least this many
#: paths to be a figure — the noise floor that keeps rules, underlines and page borders
#: out (design §L1; test 4 of the build's TDD list).
VECTOR_MIN_AREA_FRAC = 0.02
VECTOR_MIN_PATHS = 3


# --------------------------------------------------------------------------------------
# Fixture table — the six graphics, one per proposed L1 route
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FigureSpec:
    fig_id: str
    doc: str
    route: str  # the L1 route this graphic exercises
    channels: tuple[str, ...]  # gold channels whose facts live on this graphic
    gated: bool  # True = its facts count toward the pre-registered bar
    note: str


FIXTURES: tuple[FigureSpec, ...] = (
    FigureSpec(
        "c4-deck-p01-f01",
        "c4-nameplate-deck-en.pptx",
        "pptx-picture",
        ("image",),
        True,
        "the zero-chunk deck: ALL of its text lives inside this picture",
    ),
    FigureSpec(
        "c4-survey-p00-f01",
        "c4-nameplate-survey-en.docx",
        "docx-picture",
        ("image",),
        True,
        "the same nameplate raster carried by a DOCX relationship",
    ),
    FigureSpec(
        "c5-schematic-p00-f01",
        "c5-plant-schematic-en.pdf",
        "pdf-vector-clip",
        ("vector",),
        True,
        "13 stroked paths; the node LABELS are page text inside the clip",
    ),
    FigureSpec(
        "c6-airflow-pdf-p00-f01",
        "c6-airflow-report-en.pdf",
        "pdf-raster-existing",
        ("chart",),
        False,
        "THE ROUTING CONTROL: already routed into the figure path today, still 0/4",
    ),
    FigureSpec(
        "c6-airflow-docx-p00-f01",
        "c6-airflow-report-en.docx",
        "docx-picture",
        ("chart",),
        False,
        "the same chart raster carried by a DOCX relationship",
    ),
    FigureSpec(
        "c6-dp-chart-p00-f01",
        "c6-dp-chart-en.pdf",
        "pdf-vector-clip",
        ("chart",),
        False,
        "a chart drawn as 30 vector paths; the bar VALUES are geometry, not text",
    ),
)


# --------------------------------------------------------------------------------------
# Minting — no model call, no network, no DB
# --------------------------------------------------------------------------------------


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _png_dims(data: bytes) -> tuple[int, int]:
    """Width/height straight out of the PNG IHDR (no image library needed)."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return (0, 0)
    return (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"))


def _ooxml_media(doc: Path, prefix: str) -> bytes:
    """The single media part of an OOXML package.

    A deliberate simplification of the build's relationship walk (``a:blip/@r:embed`` →
    ``related_parts[rId].blob``): each of these three fixtures carries exactly ONE media
    part, so a zip read gets byte-identical bytes with no python-docx/pptx dependency in
    the probe. It is NOT the shape the build ships — the build must walk relationships to
    recover in-flow POSITION, which the probe does not need.
    """
    with zipfile.ZipFile(doc) as z:
        names = sorted(n for n in z.namelist() if f"{prefix}/media/" in n)
        if len(names) != 1:
            raise SystemExit(f"{doc.name}: expected exactly one media part, found {names}")
        return z.read(names[0])


def _pdf_raster(doc: Path) -> bytes:
    """The first embedded raster >= 100 px per side — ``parse.py:924-932`` in effect."""
    pdf = fitz.open(doc)
    try:
        page = pdf[0]
        for info in cast(Any, page).get_image_info(hashes=True):
            if info.get("width", 0) < 100 or info.get("height", 0) < 100:
                continue
            for item in cast(Any, page).get_images(full=True):
                pix = fitz.Pixmap(pdf, item[0])
                if pix.digest == info.get("digest"):
                    if pix.n - pix.alpha >= 4:  # CMYK -> RGB, as _png_safe_pixmap does
                        pix = fitz.Pixmap(fitz.csRGB, pix)
                    return cast(bytes, pix.tobytes("png"))
        raise SystemExit(f"{doc.name}: no raster >= 100 px found")
    finally:
        pdf.close()


def _cluster_drawings(page: fitz.Page) -> list[fitz.Rect]:
    """Union-find over drawing bboxes; returns the clusters that clear the noise floor.

    The proposed L1 PDF-vector route in one function, so the probe renders what the build
    would render rather than a hand-drawn box.
    """
    rects = [fitz.Rect(d["rect"]) for d in cast(Any, page).get_drawings()]
    if not rects:
        return []
    parent = list(range(len(rects)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def near(a: fitz.Rect, b: fitz.Rect) -> bool:
        """Within ``VECTOR_CLUSTER_GAP_PT`` on both axes.

        Written as an explicit interval test rather than ``(a & b).is_empty`` because a
        stroked LINE has a zero-height (or zero-width) bbox, and PyMuPDF calls every
        intersection with a degenerate rect empty — which silently orphaned all nine
        connector strokes of the c5 schematic on the first run of this probe.
        """
        gap = VECTOR_CLUSTER_GAP_PT
        return (
            a.x0 - gap <= b.x1 and b.x0 - gap <= a.x1 and a.y0 - gap <= b.y1 and b.y0 - gap <= a.y1
        )

    for i in range(len(rects)):
        for j in range(i + 1, len(rects)):
            if near(rects[i], rects[j]):
                parent[find(i)] = find(j)

    groups: dict[int, list[int]] = {}
    for i in range(len(rects)):
        groups.setdefault(find(i), []).append(i)

    # `page.rect` is already Any upstream, so no cast here (pyright flags a redundant one);
    # `box` below IS typed fitz.Rect, which is why that one keeps its cast.
    page_area = page.rect.get_area()
    out: list[fitz.Rect] = []
    for members in groups.values():
        if len(members) < VECTOR_MIN_PATHS:
            continue
        box = fitz.Rect(rects[members[0]])
        for i in members[1:]:
            box |= rects[i]
        if cast(Any, box).get_area() < VECTOR_MIN_AREA_FRAC * page_area:
            continue
        out.append(box)
    out.sort(key=lambda r: (round(r.y0, 1), r.x0))
    return out


def _pdf_vector_clip(doc: Path) -> tuple[bytes, dict[str, Any]]:
    pdf = fitz.open(doc)
    try:
        page = pdf[0]
        clusters = _cluster_drawings(page)
        if not clusters:
            raise SystemExit(f"{doc.name}: no vector cluster cleared the floor")
        box = fitz.Rect(clusters[0])
        box.x0 -= VECTOR_CLIP_PAD_PT
        box.y0 -= VECTOR_CLIP_PAD_PT
        box.x1 += VECTOR_CLIP_PAD_PT
        box.y1 += VECTOR_CLIP_PAD_PT
        box &= page.rect
        pix = cast(Any, page).get_pixmap(clip=box, dpi=VECTOR_CLIP_DPI)
        meta = {
            "clusters_found": len(clusters),
            "clip_pt": [round(v, 2) for v in (box.x0, box.y0, box.x1, box.y1)],
            "clip_dpi": VECTOR_CLIP_DPI,
            "n_paths_page": len(cast(Any, page).get_drawings()),
        }
        return cast(bytes, pix.tobytes("png")), meta
    finally:
        pdf.close()


def mint(out_dir: Path) -> dict[str, Any]:
    img_dir = out_dir / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []
    for spec in FIXTURES:
        src = CORPUS / spec.doc
        extra: dict[str, Any] = {}
        if spec.route == "pptx-picture":
            data = _ooxml_media(src, "ppt")
        elif spec.route == "docx-picture":
            data = _ooxml_media(src, "word")
        elif spec.route == "pdf-raster-existing":
            data = _pdf_raster(src)
        elif spec.route == "pdf-vector-clip":
            data, extra = _pdf_vector_clip(src)
        else:  # pragma: no cover - the table is closed
            raise SystemExit(f"unknown route {spec.route}")
        path = img_dir / f"{spec.fig_id}.png"
        path.write_bytes(data)
        width, height = _png_dims(data)
        records.append(
            {
                "fig_id": spec.fig_id,
                "doc": spec.doc,
                "doc_sha256": _sha256(src.read_bytes()),
                "route": spec.route,
                "channels": list(spec.channels),
                "gated": spec.gated,
                "note": spec.note,
                "png": f"images/{path.name}",
                "png_sha256": _sha256(data),
                "png_bytes": len(data),
                "px": [width, height],
                **extra,
            }
        )
    manifest = {
        "minted_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "model_calls": 0,
        "caption_prompt_path": str(CAPTION_PROMPT.relative_to(REPO)),
        "caption_prompt_sha256": _sha256(CAPTION_PROMPT.read_bytes()),
        "caption_max_tokens": CAPTION_MAX_TOKENS,
        "vector": {
            "clip_dpi": VECTOR_CLIP_DPI,
            "pad_pt": VECTOR_CLIP_PAD_PT,
            "cluster_gap_pt": VECTOR_CLUSTER_GAP_PT,
            "min_area_frac": VECTOR_MIN_AREA_FRAC,
            "min_paths": VECTOR_MIN_PATHS,
        },
        "images": records,
    }
    (out_dir / "mint.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


# --------------------------------------------------------------------------------------
# Scoring — pinned by PREREG-d1.md
# --------------------------------------------------------------------------------------

#: Space characters the model may legitimately vary; none of them may decide a hit.
_SPACE_CLASS = "            \t"


def normalise(text: str) -> str:
    """NFKC-fold, unify every space class to U+0020, unify dashes, lowercase, collapse.

    NFKC turns ``m³`` into ``m3``; the gold value and the model text go through the SAME
    function, so the comparison is symmetric.
    """
    out = unicodedata.normalize("NFKC", text)
    for ch in _SPACE_CLASS:
        out = out.replace(ch, " ")
    out = out.replace("−", "-").replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", out).strip().lower()


_NUM_UNIT = re.compile(r"^(?P<num>\d[\d\s.,]*?)\s*(?P<unit>[^\d\s].*)?$")

#: Relation words that let a schematic caption ASSERT a connection rather than merely name
#: two boxes. Pre-registered for the strict topology reading (PREREG §6b).
RELATION_CUES = (
    "->",
    "→",
    " to ",
    "downstream",
    "upstream",
    "feeds",
    "feeding",
    "connects",
    "connected",
    "leads",
    "flows",
    "bypass",
    "branch",
    "then",
    "followed by",
    "next",
)

#: How far after the number the unit may sit and still count as the same measurement.
#: 24 chars is long enough for "cubic metres per hour", short enough that a number on one
#: chart bar cannot borrow the unit of the next sentence.
UNIT_WINDOW_CHARS = 24

#: Unit spellings the model may substitute for the gold rendering. Closed list; a unit not
#: listed matches only itself.
UNIT_ALIASES: dict[str, tuple[str, ...]] = {
    "m3/h": ("m3/h", "m3/hr", "cubic metres per hour", "cubic meters per hour", "cmh"),
    "db": ("db", "db(a)", "dba", "decibel"),
    "pa": ("pa", "pascal", "pascals"),
}


def _number_variants(num: str) -> list[str]:
    """``5120`` -> ``{5120, 5,120, 5 120, 5.120}`` — the digit-group spellings a VLM may
    emit for the SAME integer. Never a different number, only a different rendering."""
    digits = re.sub(r"[^\d]", "", num)
    if not digits:
        return []
    out = {digits}
    if len(digits) > 3:
        grouped = ""
        for i, ch in enumerate(reversed(digits)):
            if i and i % 3 == 0:
                grouped = "," + grouped
            grouped = ch + grouped
        out.add(grouped)
        out.add(grouped.replace(",", " "))
        out.add(grouped.replace(",", "."))
    return sorted(out)


def _unit_follows(window: str, unit: str) -> bool:
    """Does ``window`` open with ``unit`` as a WHOLE word?

    The alias test used to be a bare ``window.lstrip().startswith(alias)``, which has no
    RIGHT boundary: the two-letter aliases swallowed any word that merely begins with them,
    so ``940 parts``/``940 pages`` scored a hit for ``940 Pa`` and ``71 dBm`` for ``71 dB``
    (fold round 2, finding F9). The aliases themselves contain ``/``, ``(``, ``)`` and
    spaces, so the boundary is "the next character is not a word character" rather than a
    regex ``\b`` on the whole alias.
    """
    rest = window.lstrip()
    alias = normalise(unit)
    if not alias or not rest.startswith(alias):
        return False
    tail = rest[len(alias) :]
    return not tail or not re.match(r"\w", tail)


def score_fact(fact: dict[str, Any], text: str) -> dict[str, Any]:
    """The pre-registered PRIMARY scorer: is this fact's VALUE present in the minted text?

    A numeric fact needs the number (in any digit-group spelling) AND its unit within
    :data:`UNIT_WINDOW_CHARS` after it. A non-numeric fact (the three schematic topology
    values ``AF-220`` / ``FB-3`` / ``DH-9``) needs the token, boundary-bounded so
    ``AF-220`` does not match ``AF-2200``.

    Two REPORT-ONLY columns ride along and never enter the gated count: ``entity_hit``
    (does any alias of the fact's entity appear at all) and ``relation_strict`` (for a
    topology fact: do the entity and the target appear in ONE sentence with a relation cue
    — the reading that is actually sensitive to what a schematic asserts).
    """
    hay = normalise(text)
    raw = str(fact.get("value_raw") or "")
    parsed = _NUM_UNIT.match(normalise(raw))
    numeric = bool(parsed and parsed.group("unit"))
    value_hit = False
    how = ""

    if parsed is not None and numeric:
        unit_norm = (parsed.group("unit") or "").strip()
        units = UNIT_ALIASES.get(unit_norm, (unit_norm,))
        for variant in _number_variants(parsed.group("num")):
            for match in re.finditer(rf"(?<![\d.,]){re.escape(variant)}(?![\d])", hay):
                window = hay[match.end() : match.end() + UNIT_WINDOW_CHARS]
                for unit in units:
                    if _unit_follows(window, unit):
                        value_hit, how = True, f"num+unit:{variant}|{unit}"
                        break
                if value_hit:
                    break
            if value_hit:
                break
    else:
        token = normalise(raw)
        if token and re.search(rf"(?<![\w-]){re.escape(token)}(?![\w-])", hay):
            value_hit, how = True, f"token:{token}"

    aliases = [normalise(a) for a in (fact.get("entity_aliases") or [])]
    entity_hit = any(alias and alias in hay for alias in aliases)

    relation: bool | None = None
    if not numeric:
        relation = False
        target = normalise(raw)
        # Boundary-bounded, exactly like the value test above. A plain `in` here scored
        # `AF-220 ... relation cue` TRUE against the text "AHU-14 feeds into AF-2200" —
        # the value column rejected it and the relation column accepted it (found by the
        # session-74 dry-run; PREREG-d1.md amendment A-2).
        target_re = re.compile(rf"(?<![\w-]){re.escape(target)}(?![\w-])")
        for sentence in re.split(r"[.;\n]", hay):
            if not target_re.search(sentence):
                continue
            named = any(alias and alias in sentence for alias in aliases)
            if named and any(cue in sentence for cue in RELATION_CUES):
                relation = True
                break

    return {
        "fact_id": fact["fact_id"],
        "channel": fact["channel"],
        "doc": fact["doc"],
        "attribute": fact.get("attribute"),
        "value_raw": raw,
        "value_hit": value_hit,
        "how": how,
        "entity_hit": entity_hit,
        "relation_strict": relation,
    }


#: A number united with a closed-list unit. The word boundary applies ONLY to the alternatives
#: that END in a word character (``m3/h``, ``db``, ``pa``, ``°c``) — it is what keeps ``pa`` out
#: of "pascals". Applying it to ``%`` and ``db(a)`` as the original single trailing ``\b`` did
#: made both alternatives DEAD (a ``\b`` after ``%`` or ``)`` demands a word character next), so
#: ``50%`` and ``62 db(a)`` were never united with their unit and leaked into the UNIT-LESS
#: column (OI-311 fold, review MINOR 1 — a pre-existing defect). ``db(a)`` is tried before ``db``
#: for the same reason. Cyrillic units (``Па``, ``м³/ч``) are outside the closed list by design;
#: the D2 corpus is EN.
_NUM_TOKEN = re.compile(r"(?<![\w.])(\d[\d\s,.]*\d|\d)\s*(db\(a\)|%|(?:m3/hr?|db|pa|°c)\b)")


def unexpected_measurements(text: str, gold_values: set[str]) -> list[str]:
    """REPORT-ONLY fabrication observation: measurement-shaped tokens in the minted text
    that are not a gold value for this figure. Not a fabrication count — a legitimate axis
    tick or an unplanted rated value lands here too — so the design reads it beside the
    legibility record, never as a gate (design §9.1).

    **A measurement token never crosses a printed-line boundary** (OI-311 fold, review MAJOR 2).
    ``_NUM_TOKEN``'s digit class carries a whitespace class exactly as ``_BARE_NUM`` did, so the whole-string
    reading united a line-per-label ladder with a unit line BELOW it (``400 / 350 / 0 / Pa``) into
    ONE measurement token — an on-prompt emission shape, since ``prompts/ocr/figure-v1.md`` asks
    for "axis tick labels, units. One line per printed line". D2 publishes this column beside
    :func:`unitless_numbers`; leaving one line-aware and the other not made the two report the
    same digits two different ways. INTRA-line behaviour is unchanged, and a single-line input
    scores exactly as it did before.
    """
    seen: list[str] = []
    for line in text.splitlines() or [""]:
        hay = normalise(line)
        for match in _NUM_TOKEN.finditer(hay):
            token = re.sub(r"\s+", " ", match.group(0)).strip()
            if re.sub(r"[^\d]", "", match.group(1)) in gold_values:
                continue
            if token not in seen:
                seen.append(token)
    return seen


_BARE_NUM = re.compile(r"(?<![\w.])(\d[\d\s,.]*\d|\d)(?![\d])")

#: A unit DESIGNATOR — a name whose numeric suffix identifies a piece of equipment
#: (``ahu-14``, ``af-220``, ``fb-3``, ``dh-9`` after :func:`normalise` lowercases). The
#: suffix is not a measurement, so it must never be reported as unit-less residue
#: (fold round 3, finding R2). Masked rather than excluded by a wider look-behind so a
#: genuine numeric RANGE ("0-400") is still seen.
_DESIGNATOR = re.compile(r"(?<![\w-])[a-z]+-\d+(?![\d])")


def _mask_designators(hay: str) -> str:
    """Blank out designator tokens, PRESERVING length so spans computed on `hay` stay valid."""
    return _DESIGNATOR.sub(lambda m: " " * len(m.group(0)), hay)


def unitless_numbers(text: str, gold_values: set[str]) -> list[str]:
    """REPORT-ONLY, added in fold round 2 (finding F8): numbers in the minted text that
    carry NO unit and are not a gold value.

    :func:`unexpected_measurements` requires a closed-list unit, so it cannot see the shape
    the model actually produced on the dp-chart — a hedged axis read ("approximately 260 …
    nearly 340") with no unit anywhere. Under L2 those numbers are extraction input, so
    "zero unexpected measurement tokens" was partly an instrument artefact. This column is
    the residual made visible.

    Unit DESIGNATOR suffixes are masked out (fold round 3, R2): ``ahu-14`` / ``af-220`` /
    ``fb-3`` / ``dh-9`` are equipment NAMES, and counting their digits reported
    fabrication-shaped residue on exactly the two figures D1b re-reads (the schematic and
    the nameplate), where the honest count is zero.

    It is still NOT a fabrication count: **a page number, a year, a quarter count or a
    legitimate ordinal lands here**. It is read beside §4's legibility record, and D1b/D2
    publish it beside the canary, never as a gate.

    **A digit run never crosses a printed-line boundary** (OI-311, D2). ``normalise`` folds
    every newline to a space and ``_BARE_NUM``'s digit class holds a thousands group
    (``5 120``) together, so the whole-string reading GLUED a line-per-label axis ladder into
    one token: D1b's nine y-axis labels scored as the single ``400350300250200150100500``,
    count 1 against a baseline of 2, and the pre-registered trigger read the tokenizer rather
    than the figure (D-IMPL-246 (c)). The scorer therefore runs ONE PRINTED LINE AT A TIME. The
    SPLIT is the only new behaviour: the distinct-token list was already global over the whole
    input, so no repeat the old reader counted is lost. INTRA-line grouping is unchanged, and a
    single-line input scores exactly as it did before.
    """
    seen: list[str] = []
    for line in text.splitlines() or [""]:
        hay = normalise(line)
        with_units = [m.span() for m in _NUM_TOKEN.finditer(hay)]
        for match in _BARE_NUM.finditer(_mask_designators(hay)):
            if any(start <= match.start() < end for start, end in with_units):
                continue
            digits = re.sub(r"[^\d]", "", match.group(1))
            if not digits or digits in gold_values or digits in seen:
                continue
            seen.append(digits)
    return seen


def cross_figure_hits(
    facts: list[dict[str, Any]],
    texts: dict[str, str],
    fixtures: tuple[FigureSpec, ...],
) -> dict[str, list[str]]:
    """The scorer-side NEGATIVE CONTROL required by build plan Rev 3 §2 A8-3, and the
    evidence for fold-round-2 finding F3.

    For every figure, score every gated fact that belongs to a DIFFERENT figure against
    that figure's text. A discriminating scorer returns nothing. This one does not: two of
    the three topology "values" are unit designators printed in unrelated chart and
    nameplate text, so the gated VALUE column on the vector class measures "does this
    designator appear anywhere", not "was the schematic read". (The two ``c4`` entries are
    the SAME PNG bytes and hit each other by construction — disclosed, not a finding.)

    Returns ``{fig_id: [fact_id, …]}`` for the figures with at least one foreign hit.
    """
    doc_to_fig = {spec.doc: spec.fig_id for spec in fixtures}
    out: dict[str, list[str]] = {}
    for fig_id, text in texts.items():
        foreign = [
            fact["fact_id"]
            for fact in facts
            if doc_to_fig.get(fact["doc"]) != fig_id and score_fact(fact, text)["value_hit"]
        ]
        if foreign:
            out[fig_id] = sorted(foreign)
    return out


# --------------------------------------------------------------------------------------
# Probing
# --------------------------------------------------------------------------------------


@dataclass
class CallResult:
    fig_id: str
    ok: bool
    text: str = ""
    conf: float | None = None
    finish_reason: str | None = None
    stop_reason: str | None = None
    endpoint: str | None = None
    usage: dict[str, Any] | None = None
    elapsed_s: float = 0.0
    error: str = ""
    chars: int = 0
    attempts: list[dict[str, Any]] = field(default_factory=list)


def _load_gold() -> list[dict[str, Any]]:
    return [json.loads(line) for line in GOLD.read_text(encoding="utf-8").splitlines() if line]


def _admitted_client(client_cls: Any) -> Any:
    """A client bound to the model plane EXPORTED in this process (OI-959): ``KM_LLM_BASE_URL`` and ``KM_DISPATCH_URL``
    must both be set in the process environment, never taken from the /etc/km/env fallback (where a plain
    ``LLMClient().dispatch_url`` guard could never fire). Refuses with SystemExit otherwise."""
    from km.common.config import PlaneUrlsRefused, driver_plane_urls, load_config

    try:
        plane = driver_plane_urls()
    except PlaneUrlsRefused as exc:
        raise SystemExit(f"{exc}: refusing to bypass km-dispatch admission") from exc
    return client_cls(plane.apply(load_config()))


def probe(
    out_dir: Path,
    width: int,
    model: str,
    *,
    prompt_kind: str = "caption-v1",
    mint_dir: Path | None = None,
    stem: str = "caption-probe",
) -> dict[str, Any]:
    """Call the model once per minted image and score.

    ``prompt_kind`` selects the prompt WITHOUT touching the frozen images: D1b (`figure-v1`)
    is the same six rasters under §6.1's two-section prompt, so ``mint_dir`` stays the D1 run
    root while ``out_dir`` is D1b's own report directory — the session-74 artifacts are read,
    never rewritten.
    """
    from km.common.llm import LLMClient  # late: `mint` must need no LLM configuration

    mint_dir = mint_dir or out_dir
    manifest = json.loads((mint_dir / "mint.json").read_text(encoding="utf-8"))
    # The caption prompt still pins the MINT (the images were exported in the same run), so a
    # drift there means the frozen inputs are no longer the ones the manifest describes.
    if manifest["caption_prompt_sha256"] != _sha256(CAPTION_PROMPT.read_bytes()):
        raise SystemExit("caption prompt changed since mint — re-mint and re-pre-register")
    if prompt_kind not in PROMPTS:
        raise SystemExit(f"--prompt must be one of {sorted(PROMPTS)}")
    prompt_path = PROMPTS[prompt_kind]
    prompt = prompt_path.read_text(encoding="utf-8").strip()

    if width > 4:
        raise SystemExit("width > 4 would contend with a drain (binding A8-3)")
    client = _admitted_client(LLMClient)

    def one(rec: dict[str, Any]) -> CallResult:
        image = mint_dir / rec["png"]
        started = time.monotonic()
        try:
            res = client.ocr_page(
                image,
                prompt=prompt,
                model=model,
                max_tokens=CAPTION_MAX_TOKENS,
                temperature=0.1,
            )
        except Exception as exc:  # noqa: BLE001 — one dead call must not void the probe
            return CallResult(
                rec["fig_id"],
                False,
                error=f"{type(exc).__name__}: {exc}",
                elapsed_s=round(time.monotonic() - started, 2),
            )
        return CallResult(
            rec["fig_id"],
            True,
            text=res.markdown,
            conf=res.conf,
            finish_reason=res.finish_reason,
            stop_reason=res.stop_reason,
            endpoint=client.last_endpoint,
            usage=client.last_usage,
            elapsed_s=round(time.monotonic() - started, 2),
            chars=len(res.markdown),
        )

    with ThreadPoolExecutor(max_workers=width) as pool:
        results = list(pool.map(one, manifest["images"]))

    report = score_calls(
        manifest,
        [asdict(r) for r in results],
        model=model,
        width=width,
        prompt_kind=prompt_kind,
    )
    report["prompt_sha256"] = _sha256(prompt_path.read_bytes())
    report["mint_dir"] = str(mint_dir)
    _write_outputs(out_dir, report, manifest, stem=stem)
    return report


def score_calls(
    manifest: dict[str, Any],
    calls: list[dict[str, Any]],
    *,
    model: str,
    width: int,
    prompt_kind: str = "caption-v1",
) -> dict[str, Any]:
    """Score a set of ALREADY-CAPTURED call texts. No model call, no network.

    Split out from :func:`probe` so `rescore` can re-run a corrected scorer over the frozen
    raw text a probe recorded, instead of re-calling the model — a re-call at temperature
    0.1 would move the reading, and choosing between two readings after the fact is exactly
    what a pre-registration exists to prevent.
    """
    by_fig = {c["fig_id"]: c for c in calls}
    gold = _load_gold()
    doc_to_fig = {r["doc"]: r["fig_id"] for r in manifest["images"]}
    gated_by_fig = {f.fig_id: f.gated for f in FIXTURES}
    scored: list[dict[str, Any]] = []
    for fact in gold:
        if fact["channel"] not in ("image", "vector", "chart"):
            continue
        fig_id = doc_to_fig.get(fact["doc"])
        if fig_id is None:
            continue
        call = by_fig[fig_id]
        row = score_fact(fact, call["text"] if call["ok"] else "")
        row["fig_id"] = fig_id
        row["gated"] = gated_by_fig[fig_id]
        scored.append(row)

    unexpected: dict[str, list[str]] = {}
    unitless: dict[str, list[str]] = {}
    sections: dict[str, dict[str, Any]] = {}
    for rec in manifest["images"]:
        gold_values = {
            re.sub(r"[^\d]", "", str(f.get("value_raw") or ""))
            for f in gold
            if doc_to_fig.get(f["doc"]) == rec["fig_id"]
        }
        call = by_fig[rec["fig_id"]]
        text = call["text"] if call["ok"] else ""
        # The WHOLE-output columns. `unexpected_measurements` is scored WITH the figure's gold
        # value set, exactly as D1 was (`:716`); the empty-set form at `:785` is the negcontrol
        # path and would fire on every legitimately transcribed rated value.
        unexpected[rec["fig_id"]] = unexpected_measurements(text, gold_values) if text else []
        unitless[rec["fig_id"]] = unitless_numbers(text, gold_values) if text else []
        if prompt_kind == "figure-v1":
            sections[rec["fig_id"]] = _section_canary(text, gold_values)

    gated = [r for r in scored if r["gated"]]
    report = {
        "probed_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "model": model,
        "width": width,
        "caption_max_tokens": CAPTION_MAX_TOKENS,
        "caption_prompt_sha256": manifest["caption_prompt_sha256"],
        "scorer_sha256": _sha256(Path(__file__).read_bytes()),
        # LLMClient.ocr_page sets extra_body["cache"]={"no-cache": True} (llm.py:1418).
        "cache_busted": True,
        "calls": calls,
        "facts": scored,
        "gated_hits": sum(1 for r in gated if r["value_hit"]),
        "gated_total": len(gated),
        "report_only_hits": sum(1 for r in scored if not r["gated"] and r["value_hit"]),
        "report_only_total": sum(1 for r in scored if not r["gated"]),
        "relation_strict_hits": sum(1 for r in gated if r.get("relation_strict") is True),
        "relation_strict_total": sum(1 for r in gated if r.get("relation_strict") is not None),
        "entity_hits": sum(1 for r in gated if r["entity_hit"]),
        "unexpected_measurements": unexpected,
        # Report-only, added in session 75 (build plan `[N3]`): the whole-output unit-less
        # number column D1's frozen JSON never carried. It is trigger 2's baseline.
        "unitless_numbers": unitless,
        "prompt_kind": prompt_kind,
        # PER-CLASS recall — the D1b bars are per class (image >= 4/6, vector >= 2/3), never a
        # bare 9/9 (`[N5]`): one figure class failing must not be hidden by the other passing.
        "by_channel": _by_channel(scored),
    }
    if sections:
        report["sections"] = sections
        report["delimiter_compliance"] = sum(1 for s in sections.values() if s["parsed"])
        report["delimiter_total"] = len(sections)
    return report


def _by_channel(scored: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Value recall split by gold channel — `image` / `vector` / `chart`."""
    out: dict[str, dict[str, int]] = {}
    for row in scored:
        cell = out.setdefault(row["channel"], {"hits": 0, "total": 0})
        cell["total"] += 1
        cell["hits"] += 1 if row["value_hit"] else 0
    return out


def _section_canary(text: str, gold_values: set[str]) -> dict[str, Any]:
    """A8 §6.1 item 3 — the PER-SECTION canary, computed over the TRANSCRIPTION half alone.

    The transcription half is the only half that becomes canonical, extraction-eligible text,
    so it is the only half whose unexpected-measurement / unit-less-number residue bears on the
    trust posture. The description half is scored too, but purely for contrast: it is the
    retrieval-only caption, exactly today's role.

    Uses the SHIPPED parser (`km.ingest.figure_stage.parse_figure_output`), never a second
    copy of the delimiter rule — a canary that disagreed with the pipeline about where the
    split is would measure a mechanism nothing runs.
    """
    from km.ingest.figure_stage import parse_figure_output

    ft = parse_figure_output(text)
    return {
        "parsed": ft.parsed,
        "description_chars": len(ft.description),
        "transcription_chars": len(ft.transcription),
        "transcription_unexpected_measurements": unexpected_measurements(
            ft.transcription, gold_values
        ),
        "transcription_unitless_numbers": unitless_numbers(ft.transcription, gold_values),
        "description_unexpected_measurements": unexpected_measurements(ft.description, gold_values),
        "description_unitless_numbers": unitless_numbers(ft.description, gold_values),
    }


def _write_outputs(
    out_dir: Path, report: dict[str, Any], manifest: dict[str, Any], *, stem: str = "caption-probe"
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{stem}.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (out_dir / f"{stem}.md").write_text(_render_md(report, manifest, stem=stem), encoding="utf-8")


def rescore(out_dir: Path) -> dict[str, Any]:
    """Re-score the frozen raw text of an existing `caption-probe.json`. NO model call.

    Exists because a scorer defect found after a probe has run must be corrected without
    re-calling the model: the raw text is the evidence, and re-generating it would let the
    reading move for reasons that have nothing to do with the fix.
    """
    manifest = json.loads((out_dir / "mint.json").read_text(encoding="utf-8"))
    previous = json.loads((out_dir / "caption-probe.json").read_text(encoding="utf-8"))
    report = score_calls(
        manifest, previous["calls"], model=previous["model"], width=previous["width"]
    )
    report["probed_utc"] = previous["probed_utc"]  # the CALLS are the originals; keep their time
    report["rescored_utc"] = datetime.now(UTC).isoformat(timespec="seconds")
    report["rescored_from"] = {
        "scorer_sha256": previous.get("scorer_sha256"),
        "gated_hits": previous["gated_hits"],
        "relation_strict_hits": previous["relation_strict_hits"],
        "report_only_hits": previous["report_only_hits"],
    }
    _write_outputs(out_dir, report, manifest)
    return report


def whole_caption_unitless(from_dir: Path, out_dir: Path) -> dict[str, Any]:
    """Re-score D1's FROZEN whole captions for `unitless_numbers`, per figure. NO model call.

    Why this exists (build plan `[N3]`): D1b's materiality trigger 2 is "the TRANSCRIPTION-half
    unit-less-number count for a figure EXCEEDS D1's WHOLE-CAPTION count for the same figure".
    `caption-probe.json` carries no such column — the column was added in fold round 2 and D1's
    report was written before it. A trigger whose baseline is computed after the fact is not a
    pre-registration, so the baseline is re-scored HERE, by the committed scorer, and written as
    NUMBERS into `PREREG-d1b.md` before the six calls.

    Reads `from_dir` and writes only into `out_dir`: the session-74 artifacts are FROZEN
    evidence and this must not rewrite them.
    """
    manifest = json.loads((from_dir / "mint.json").read_text(encoding="utf-8"))
    previous = json.loads((from_dir / "caption-probe.json").read_text(encoding="utf-8"))
    gold = _load_gold()
    doc_to_fig = {r["doc"]: r["fig_id"] for r in manifest["images"]}
    by_fig = {c["fig_id"]: c for c in previous["calls"]}
    rows: dict[str, dict[str, Any]] = {}
    for rec in manifest["images"]:
        gold_values = {
            re.sub(r"[^\d]", "", str(f.get("value_raw") or ""))
            for f in gold
            if doc_to_fig.get(f["doc"]) == rec["fig_id"]
        }
        call = by_fig[rec["fig_id"]]
        text = call["text"] if call["ok"] else ""
        tokens = unitless_numbers(text, gold_values) if text else []
        rows[rec["fig_id"]] = {
            "unitless_numbers": tokens,
            "n": len(tokens),
            "unexpected_measurements": (unexpected_measurements(text, gold_values) if text else []),
            "chars": len(text),
        }
    out = {
        "rescored_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "source": str(from_dir / "caption-probe.json"),
        "source_probed_utc": previous["probed_utc"],
        "scorer_sha256": _sha256(Path(__file__).read_bytes()),
        "prior_scorer_sha256": previous.get("scorer_sha256"),
        "model_calls": 0,
        "figures": rows,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "d1-whole-caption-unitless.json").write_text(
        json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return out


BLANK_PX = (760, 288)  # the nameplate raster's size — a blank of the shape the model saw


def _score_blank_raster(text: str, gold: list[dict[str, Any]]) -> dict[str, Any]:
    """The scorer-side half of the blank-raster control — shared by the served run and by the
    0-model-call re-score of a frozen one (fold round 3, R2)."""
    scored = [score_fact(f, text) for f in gold]
    return {
        "text": text,
        "hits": sum(1 for r in scored if r["value_hit"]),
        "hit_fact_ids": [r["fact_id"] for r in scored if r["value_hit"]],
        "unexpected_measurements": unexpected_measurements(text, set()),
        "unitless_numbers": unitless_numbers(text, set()),
    }


def negcontrol(out_dir: Path, *, with_model: bool, model: str) -> dict[str, Any]:
    """The NEGATIVE CONTROL required by build plan Rev 3 §2 A8-3, run in fold round 2.

    Three readings, the first two with NO model call:

    1. **blank text** — every gated fact scored against the empty string. A scorer that
       returns anything here is broken.
    2. **cross-figure** — every gated fact scored against every OTHER figure's frozen text
       (:func:`cross_figure_hits`). This is where the control BITES: see finding F3.
    3. **blank raster** (``--with-model``, ONE km-ocr call) — the model-side control the plan
       words literally: hand the model an empty white raster of the nameplate's shape and
       score the nine gated facts against whatever it says.

    Without ``--with-model``, a blank-raster block already recorded in ``negcontrol.json`` is
    carried forward and RE-SCORED over its frozen text (0 model calls, ``calls: 0``), exactly
    as :func:`rescore` does for the probe — a scorer fix found after the control has run must
    not silently drop the model-side reading, and must not re-call the model either (fold
    round 3, R2).

    Writes ``negcontrol.json`` beside the probe result. It never touches
    ``caption-probe.json``: the pre-registered reading is frozen, and this is a control on
    the instrument, not a re-measurement.
    """
    manifest = json.loads((out_dir / "mint.json").read_text(encoding="utf-8"))
    previous = json.loads((out_dir / "caption-probe.json").read_text(encoding="utf-8"))
    gold = [f for f in _load_gold() if f["channel"] in ("image", "vector")]
    texts = {c["fig_id"]: c["text"] for c in previous["calls"] if c["ok"]}

    result: dict[str, Any] = {
        "ran_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "scorer_sha256": _sha256(Path(__file__).read_bytes()),
        "gated_total": len(gold),
        "blank_text_hits": sum(1 for f in gold if score_fact(f, "")["value_hit"]),
        "cross_figure_hits": cross_figure_hits(gold, texts, FIXTURES),
        "blank_raster": None,
    }

    if with_model:
        from km.common.llm import LLMClient  # late, exactly like `probe`

        if manifest["caption_prompt_sha256"] != _sha256(CAPTION_PROMPT.read_bytes()):
            raise SystemExit("caption prompt changed since mint — the control would not compare")
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, *BLANK_PX))
        pix.clear_with(255)
        png = cast(bytes, pix.tobytes("png"))
        blank = out_dir / "images" / "negcontrol-blank.png"
        blank.parent.mkdir(parents=True, exist_ok=True)
        blank.write_bytes(png)
        client = _admitted_client(LLMClient)
        started = time.monotonic()
        res = client.ocr_page(
            blank,
            prompt=CAPTION_PROMPT.read_text(encoding="utf-8").strip(),
            model=model,
            max_tokens=CAPTION_MAX_TOKENS,
            temperature=0.1,
        )
        result["blank_raster"] = {
            "png": str(blank.relative_to(out_dir)),
            "png_sha256": _sha256(png),
            "px": list(BLANK_PX),
            "model": model,
            "calls": 1,
            "elapsed_s": round(time.monotonic() - started, 2),
            "finish_reason": res.finish_reason,
            "conf": res.conf,
            **_score_blank_raster(res.markdown, gold),
        }
    else:
        prior_path = out_dir / "negcontrol.json"
        prior = json.loads(prior_path.read_text(encoding="utf-8")) if prior_path.exists() else {}
        frozen = prior.get("blank_raster")
        if frozen and frozen.get("text"):
            carried = {k: v for k, v in frozen.items() if k != "rescored_from"}
            carried["calls"] = 0  # carried forward from the recorded run, NOT re-called
            carried.update(_score_blank_raster(frozen["text"], gold))
            carried["rescored_from"] = {
                "scorer_sha256": prior.get("scorer_sha256"),
                "hits": frozen.get("hits"),
                "unexpected_measurements": frozen.get("unexpected_measurements"),
                "unitless_numbers": frozen.get("unitless_numbers"),
            }
            result["blank_raster"] = carried

    (out_dir / "negcontrol.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return result


#: stem → (title leg, pre-registration filename). Round-1 review m4: the renderer used to
#: hard-code "D1" / `PREREG-d1.md` and to print the MINT pin under the label "prompt sha", so a
#: reader of `d1b.md` alone was told the run's governing documents were D1's. An unknown stem
#: falls back to `PREREG-<stem>.md`, which is the naming this family already uses.
_RENDER_LABELS = {"caption-probe": ("D1", "PREREG-d1.md"), "d1b": ("D1b", "PREREG-d1b.md")}


def _render_md(
    report: dict[str, Any], manifest: dict[str, Any], *, stem: str = "caption-probe"
) -> str:
    leg, prereg = _RENDER_LABELS.get(stem, (stem.upper(), f"PREREG-{stem}.md"))
    # The ARM's prompt is `prompt_sha256` (written by `probe`); `caption_prompt_sha256` is the
    # MINT pin carried on the manifest and is NOT what the calls used on a non-caption arm.
    arm_prompt = report.get("prompt_sha256") or report["caption_prompt_sha256"]
    lines = [
        f"# A8 / {leg} — caption-content probe result",
        "",
        f"Probed {report['probed_utc']} · model `{report['model']}` · width "
        f"{report['width']} · `caption_max_tokens` {report['caption_max_tokens']} · "
        f"prompt `{report.get('prompt_kind', 'caption-v1')}` sha `{arm_prompt[:12]}…` · "
        f"mint pin `{report['caption_prompt_sha256'][:12]}…` · cache-busted (OI-57).",
        "",
        "Generated by `eval/tools/a8_caption_probe.py`. Read against the bar pinned in",
        f"`{prereg}`.",
        "",
    ]
    if report.get("rescored_utc"):
        prev = report["rescored_from"]
        lines += [
            f"⚠ RE-SCORED {report['rescored_utc']} over the frozen raw text of the calls above"
            f" (no new model call; scorer `{report['scorer_sha256'][:12]}…`). The previous"
            f" scorer read gated {prev['gated_hits']}/{report['gated_total']},"
            f" relation-strict {prev['relation_strict_hits']}/{report['relation_strict_total']},"
            f" report-only {prev['report_only_hits']}/{report['report_only_total']}."
            f" See `{prereg}` §9.",
            "",
        ]
    lines += [
        "## Calls",
        "",
        "| figure | route | px | ok | chars | finish | conf | s |",
        "|---|---|---|---|---|---|---|---|",
    ]
    routes = {r["fig_id"]: r for r in manifest["images"]}
    for call in report["calls"]:
        rec = routes[call["fig_id"]]
        conf = "" if call["conf"] is None else round(call["conf"], 4)
        lines.append(
            f"| `{call['fig_id']}` | {rec['route']} | {rec['px'][0]}×{rec['px'][1]} | "
            f"{'yes' if call['ok'] else 'NO'} | {call['chars']} | {call['finish_reason']} | "
            f"{conf} | {call['elapsed_s']} |"
        )
    lines += [
        "",
        "## Facts (primary scorer = the value is present in the minted text)",
        "",
        "| fact | channel | gated | value | hit | how | entity | relation-strict |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in report["facts"]:
        rel = row["relation_strict"]
        lines.append(
            f"| `{row['fact_id']}` | {row['channel']} | "
            f"{'GATED' if row['gated'] else 'report'} | {row['value_raw']} | "
            f"{'HIT' if row['value_hit'] else '—'} | {row['how'] or '—'} | "
            f"{'yes' if row['entity_hit'] else '—'} | "
            f"{'—' if rel is None else ('yes' if rel else 'no')} |"
        )
    lines += [
        "",
        f"**Gated (image+vector): {report['gated_hits']}/{report['gated_total']}** · "
        f"report-only (chart): {report['report_only_hits']}/{report['report_only_total']} · "
        f"relation-strict on topology facts: {report['relation_strict_hits']}/"
        f"{report['relation_strict_total']} · entity named: {report['entity_hits']}/"
        f"{report['gated_total']}.",
        "",
        "## Report-only: measurement-shaped tokens that are not a gold value",
        "",
    ]
    for fig_id, tokens in report["unexpected_measurements"].items():
        rendered = ", ".join(f"`{t}`" for t in tokens) if tokens else "(none)"
        lines.append(f"- `{fig_id}`: {rendered}")
    if report.get("by_channel"):
        lines += [
            "",
            "## Per-class value recall (never a bare 9/9)",
            "",
            "| channel | hits | total |",
            "|---|---|---|",
        ]
        for channel, cell in sorted(report["by_channel"].items()):
            lines.append(f"| {channel} | {cell['hits']} | {cell['total']} |")
    if report.get("unitless_numbers"):
        lines += [
            "",
            "## Report-only: unit-less numbers over the WHOLE output",
            "",
        ]
        for fig_id, tokens in report["unitless_numbers"].items():
            rendered = ", ".join(f"`{t}`" for t in tokens) if tokens else "(none)"
            lines.append(f"- `{fig_id}`: {len(tokens)} — {rendered}")
    if report.get("sections"):
        lines += [
            "",
            "## §6.1 per-section canary (over the TRANSCRIPTION half alone)",
            "",
            f"Delimiter compliance: **{report['delimiter_compliance']}/"
            f"{report['delimiter_total']}**.",
            "",
            "| figure | parsed | desc chars | trans chars | trans unexpected | trans unit-less |",
            "|---|---|---|---|---|---|",
        ]
        for fig_id, cell in report["sections"].items():
            ue = ", ".join(f"`{t}`" for t in cell["transcription_unexpected_measurements"])
            ul = ", ".join(f"`{t}`" for t in cell["transcription_unitless_numbers"])
            lines.append(
                f"| `{fig_id}` | {'yes' if cell['parsed'] else 'REFUSED'} | "
                f"{cell['description_chars']} | {cell['transcription_chars']} | "
                f"{ue or '(none)'} | {ul or '(none)'} |"
            )
    lines += [
        "",
        "Not a fabrication count: a legitimate axis tick or an unplanted rated value lands",
        f"here too. Read beside the legibility record in `{prereg}` §4.",
        "",
        "## Raw text per call",
        "",
    ]
    for call in report["calls"]:
        lines += [f"### `{call['fig_id']}`", "", "```", call["text"] or call["error"], "```", ""]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A8 / D1 caption-content probe")
    sub = parser.add_subparsers(dest="cmd", required=True)
    minter = sub.add_parser("mint", help="export the rasters/clips; NO model call")
    minter.add_argument("--out-dir", required=True, type=Path)
    prober = sub.add_parser("probe", help="call km-ocr on the minted images and score")
    prober.add_argument("--out-dir", required=True, type=Path)
    prober.add_argument("--width", type=int, default=4)
    prober.add_argument("--model", default="km-ocr")
    prober.add_argument("--prompt", default="caption-v1", choices=sorted(PROMPTS))
    prober.add_argument(
        "--mint-dir",
        type=Path,
        default=None,
        help="where mint.json + the frozen PNGs live (default: --out-dir). D1b reads D1's.",
    )
    prober.add_argument("--stem", default="caption-probe", help="output basename (D1b: d1b)")
    rescorer = sub.add_parser(
        "rescore", help="re-score an existing caption-probe.json's frozen text; NO model call"
    )
    rescorer.add_argument("--out-dir", required=True, type=Path)
    neg = sub.add_parser(
        "negcontrol", help="scorer negative controls; NO model call unless --with-model"
    )
    neg.add_argument("--out-dir", required=True, type=Path)
    neg.add_argument(
        "--with-model",
        action="store_true",
        help="also spend ONE km-ocr call on a blank white raster (the model-side control)",
    )
    neg.add_argument("--model", default="km-ocr")
    baseline = sub.add_parser(
        "whole-caption-unitless",
        help="re-score a frozen probe's WHOLE captions for unitless_numbers; NO model call",
    )
    baseline.add_argument("--from-dir", required=True, type=Path)
    baseline.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args(argv)

    if args.cmd == "mint":
        manifest = mint(args.out_dir)
        for rec in manifest["images"]:
            print(
                f"{rec['fig_id']:<26} {rec['route']:<20} "
                f"{rec['px'][0]}x{rec['px'][1]:<8} {rec['png_bytes']:>7} B  "
                f"sha {rec['png_sha256'][:12]}"
            )
        print(f"\n{len(manifest['images'])} images, 0 model calls → {args.out_dir}/mint.json")
        return 0

    if args.cmd == "negcontrol":
        res = negcontrol(args.out_dir, with_model=args.with_model, model=args.model)
        print(f"blank text: {res['blank_text_hits']}/{res['gated_total']} gated hits")
        if not res["cross_figure_hits"]:
            print("cross-figure: no foreign hits")
        for fig, facts in res["cross_figure_hits"].items():
            print(f"cross-figure: {fig:<26} hits {', '.join(facts)}")
        blank = res["blank_raster"]
        if blank is not None:
            how = (
                f"{blank['calls']} model call"
                if blank["calls"]
                else "0 model calls, re-scored over the frozen text"
            )
            print(
                f"blank raster ({blank['png_sha256'][:12]}, {how}): "
                f"{blank['hits']}/{res['gated_total']} gated hits · "
                f"finish_reason {blank['finish_reason']}"
            )
        return 0

    if args.cmd == "whole-caption-unitless":
        out = whole_caption_unitless(args.from_dir, args.out_dir)
        print(f"scorer {out['scorer_sha256'][:12]}… (was {str(out['prior_scorer_sha256'])[:12]}…)")
        for fig_id, cell in out["figures"].items():
            toks = ", ".join(cell["unitless_numbers"]) or "—"
            print(f"{fig_id:<26} unitless n={cell['n']:<3} {toks}")
        return 0

    if args.cmd == "rescore":
        report = rescore(args.out_dir)
        prev = report["rescored_from"]
        print(
            f"re-scored (0 model calls): gated {report['gated_hits']}/{report['gated_total']} "
            f"(was {prev['gated_hits']}) · relation-strict {report['relation_strict_hits']}/"
            f"{report['relation_strict_total']} (was {prev['relation_strict_hits']}) · "
            f"report-only {report['report_only_hits']}/{report['report_only_total']} "
            f"(was {prev['report_only_hits']})"
        )
        return 0

    report = probe(
        args.out_dir,
        args.width,
        args.model,
        prompt_kind=args.prompt,
        mint_dir=args.mint_dir,
        stem=args.stem,
    )
    if report.get("by_channel"):
        per_class = " · ".join(
            f"{ch} {cell['hits']}/{cell['total']}"
            for ch, cell in sorted(report["by_channel"].items())
        )
        print(per_class)
    if report.get("sections"):
        print(f"delimiter compliance {report['delimiter_compliance']}/{report['delimiter_total']}")
    print(
        f"gated {report['gated_hits']}/{report['gated_total']} · "
        f"report-only {report['report_only_hits']}/{report['report_only_total']} · "
        f"relation-strict {report['relation_strict_hits']}/{report['relation_strict_total']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
