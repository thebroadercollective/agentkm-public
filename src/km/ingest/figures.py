"""A8 (OI-252, with OI-45 and OI-47a) — figure discovery, drop accounting, and the
shared figure export writer.

ONE home for two things the pipeline previously did in five places and did not do at
all in four more (design `docs/plans/evolution-2/a8-figure-recovery-design.md`, §3 L0
and §4.1 L1):

* **the export writer** — ``figure_rel_path`` / ``figure_token`` / ``png_safe_pixmap``
  moved here verbatim from ``parse.py`` (re-exported there, so no call site outside
  this module changed) plus :class:`FigureExporter`, which owns the per-document
  ordinal, the size floor and the caps. The path grammar is UNCHANGED, so
  ``normalize._existing_figures``'s W-1 containment rule keeps working verbatim.
* **the drop accounting** — every graphic the pipeline decides NOT to recover becomes
  a :class:`DroppedGraphic`, which four carriers then record (design §3): the
  ``[[GRAPHIC-DROPPED …]]`` marker at its position in canonical text, one
  ``km.audit_log`` row per graphic (capped, with a summary row past the cap), one
  throttled ``km.degradations`` event per document, and the uncapped
  ``documents.meta.graphics_dropped`` array beside the stored integer
  ``graphics_dropped_n``.

THE MARKER SPELLING IS LOAD-BEARING, not a style choice. Three live scanners read
figure tokens and they do not agree: ``normalize._FIGURE_TOKEN_RE`` and
``mdstruct._FIGURE_RE`` anchor on ``^\\[\\[FIGURE ``  (a SPACE), while
``frontmatter._FIGURE_RE`` is ``^\\s*\\[\\[FIGURE\\b`` — and ``\\b`` sits between the
``E`` and a ``-``. A ``[[FIGURE-DROPPED …]]`` spelling would therefore be silently
swallowed by the frontmatter furniture skip, so a page whose only content was drop
markers could hide a standalone TOC title. ``GRAPHIC`` matches none of the three.
``tests/unit/ingest/test_figures_marker.py`` pins both halves — the negative for the
chosen spelling AND the positive for the rejected one, so a later "tidy-up" back to
``FIGURE-DROPPED`` fails loudly instead of regressing quietly.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import fitz  # PyMuPDF

from km.common import mupdf
from km.common.mupdf import page_drawings, page_pixmap
from km.ingest.dots_geometry import PARAMS_LABEL, Canvas, is_bbox, reading_order
from km.ingest.pagetext import DotsCanvas, DotsPicture, Figure, atomic_write_bytes
from km.ingest.text_layer import arabic_dominant

logger = logging.getLogger(__name__)

__all__ = [
    "DROP_MARKER_RE",
    "DroppedGraphic",
    "FigureExporter",
    "collapsed_drop_marker",
    "collapse_below_size_floor_blocks",
    "marker_graphic_count",
    "FigureHarvest",
    "cluster_drawing_rects",
    "docx_figures",
    "drop_marker",
    "figure_config",
    "figure_rel_path",
    "figure_token",
    "html_figures",
    "ocr_dots_picture_drops",
    "ocr_dots_picture_enabled",
    "ocr_dots_picture_figures",
    "ocr_page_figure",
    "ocr_page_figure_drops",
    "ocr_page_figure_ordinal",
    "page_direction",
    "png_safe_pixmap",
    "pdf_vector_figures",
    "pptx_figures",
]

#: Graphic kinds. A closed vocabulary: the census, the ledger `by_kind` detail and the
#: harvest all group by it, and a free-form string would make those groupings meaningless.
#:
#: ⚠ **A kind names the GRAPHIC; the REASON names the verdict** (round-1 fold M2). Design
#: §3 (`:209-210`) spelled three of them as verdicts — `raster-below-floor`,
#: `pdf-vector-below-floor`, `unrenderable` — and that spelling is FALSE for the common
#: case: a 2,000 px raster dropped by a cap was recorded as
#: `type=raster-below-floor … reason=per-doc-cap`, and the lane's pre-fold 20-document
#: harvest sample showed 667 such drops of which only 194 were sub-floor. Corrected here
#: and in the addendum by citation (the design is a read-only baseline):
#: `raster-below-floor` → `pdf-raster`, `pdf-vector-below-floor` → `pdf-vector`,
#: `unrenderable` → `pdf-table-raster` (the oversized-table clip; the xref-less raster is
#: a `pdf-raster` / `render-failed`).
KINDS = (
    "docx-shape",
    "pptx-shape",
    "xlsx-image",
    "html-img-remote",
    "html-img-local",
    "pdf-vector",
    "pdf-raster",
    "pdf-table-raster",
    "ocr-page-figure",
    # OI-45 residual (1), packet C23 (decided by the drop-marker rule): a km-ocr-dots Picture box
    # on a scanned page — the GRAPHIC; the verdict is the reason.
    "ocr-dots-picture",
)

#: Drop reasons (design §3) — the VERDICT half of the vocabulary.
REASONS = (
    "no-raster-part",
    "remote-src-not-fetched",
    "below-size-floor",
    "render-failed",
    "per-doc-cap",
    "vector-too-complex",
    "decorative",
    # OI-45 residual (1), packet C23: the dots box itself cannot be cropped — missing / malformed
    # / degenerate, or the page's layout lies outside the pinned processor canvas (a served
    # budget that GREW). WHICH one is in the detail (`why`).
    "box-unusable",
)

#: S119 ALERTS row C2 (R-120-4 Q2 C): the reasons that mean the pipeline MEANT to keep a graphic
#: and could not — a render failure, the per-document cap, an unusable dots box, a vector page
#: over the path budget. Only these make the ledger event `warn`; the rest (never-fetched remote
#: <img>, no raster part, below the size floor, decorative) are designed outcomes -> `info`.
LOSS_REASONS = ("render-failed", "per-doc-cap", "box-unusable", "vector-too-complex")


@dataclass(frozen=True)
class DroppedGraphic:
    """One graphic the pipeline did NOT recover, and why.

    ``ordinal`` is per-document and monotone — it is the "one row per graphic"
    identity that joins the canonical marker, the audit row and the meta entry.
    ``detail`` carries sizes / shape types / part names, and for an ``<img>`` the
    ``src`` HOST ONLY: a full remote URL is provenance we deliberately do not fetch
    (NFR-1) and a query string can carry a session token.
    """

    kind: str
    reason: str
    page: int
    ordinal: int
    detail: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """The closed vocabulary is ENFORCED here, not merely documented (fold m7).

        Both strings are grouped on by three readers (the census, the ledger `by_kind` /
        `by_reason`, the harvest) and one of them is written into canonical text, where a
        typo survives every re-parse. A vocabulary that lives only in a comment is prose.
        """
        if self.kind not in KINDS:
            raise ValueError(f"unknown graphic kind {self.kind!r} (vocabulary: {KINDS})")
        if self.reason not in REASONS:
            raise ValueError(f"unknown drop reason {self.reason!r} (vocabulary: {REASONS})")

    def as_meta(self, stage: str = "parse") -> dict[str, Any]:
        """The ``documents.meta.graphics_dropped`` entry (uncapped array, design §3).

        ``stage`` is what makes the array RERUN-SAFE (fold m1): two stages write it for a
        mixed native/scanned document, so each writer replaces its OWN stage's entries and
        keeps the other's. Without the key a re-parse wiped OCR's entries and a forced OCR
        rerun duplicated its own.
        """
        return {
            "kind": self.kind,
            "reason": self.reason,
            "page": self.page,
            "ordinal": self.ordinal,
            "stage": stage,
            "marker": drop_marker(self),
            "detail": self.detail,
        }


def drop_marker(d: DroppedGraphic) -> str:
    """The canonical-text token for a dropped graphic (design §3, grammar pinned).

    OI-663 (R-122-35): BELOW-size-floor drops are written by the assembly as the
    COLLAPSED count-carrying form (:func:`collapsed_drop_marker`); this per-graphic
    form stays the grammar for every other reason (and for the ``documents.meta``
    entries of a collapsed drop, whose per-graphic identity is the join key).
    """
    return f"[[GRAPHIC-DROPPED type={d.kind} id={d.page:04d}-g{d.ordinal:02d} reason={d.reason}]]"


def collapsed_drop_marker(*, kind: str, page: int, ordinal: int, count: int) -> str:
    """The canonical-text token for a COLLAPSED below-size-floor drop (OI-663).

    ONE line per (page, kind) carrying the number of dropped graphics it stands for,
    written at the position of the FIRST such drop on the page (R-122-35 — amends
    D-IMPL-259 for below-floor drops only). ``count`` is the per-graphic count; the
    id is the first drop's own ``<page>-g<ordinal>``.
    """
    if count < 1:
        raise ValueError(f"collapsed marker count must be >= 1, got {count}")
    return (
        f"[[GRAPHIC-DROPPED type={kind} id={page:04d}-g{ordinal:02d} "
        f"reason=below-size-floor count={count}]]"
    )


#: The reader for the marker. Kept beside the writer so the two can never drift, and
#: exported so a census / the dry harvest can count markers in canonical text without
#: re-spelling the grammar.
#:
#: ⚠ OI-327 (W8-3 lane L): the ordinal is ``g\d+``, NOT ``g\d{2}``. :func:`drop_marker` formats
#: ``{ordinal:02d}``, which PADS to two digits but does not CAP at two — and the corpus reaches
#: ``g2005`` on ``schumacher_de_ferrari-team.html``. Pinned at two, this reader matched **471 of
#: the 2,759** ``[[GRAPHIC-DROPPED …]]`` markers in the E-smoke corpus, so every count taken
#: through it was silently low. The page field stays ``\d{4}``: that one is a true fixed width
#: (``{page:04d}`` over a page count that has never approached 10,000) and narrowing it is not a
#: shape this writer emits. ``test_figures_marker.py`` pins reader-against-writer across the whole
#: ordinal range rather than at a sample, so this cannot drift back.
#:
#: OI-663 (R-122-35): the optional `` count=N`` group is the COLLAPSED below-size-floor
#: form (:func:`collapsed_drop_marker`); the legacy per-graphic form (count absent)
#: still parses, because a previous corpus's canon already has it. ``count`` is a
#: named group with ``None`` when absent.
#:
#: The OI-323 census path is UNAFFECTED and always was: migration 0043 and
#: ``scripts/oi323/marker_census.sql`` count with the prefix ``LIKE '[[GRAPHIC-DROPPED %'``, and
#: ``mdstruct._GRAPHIC_DROPPED_RE`` uses ``[^\]\n]+`` — neither ever pinned the ordinal width.
DROP_MARKER_RE = re.compile(
    r"^\[\[GRAPHIC-DROPPED type=(?P<kind>[^\s\]]+) id=(?P<id>\d{4}-g\d+) "
    r"reason=(?P<reason>[^\s\]]+)(?:\scount=(?P<count>\d+))?\]\]$"
)


#: The reason that collapses (R-122-35). One spelling, shared by the writer, the
#: helper and the tests.
BELOW_SIZE_FLOOR_REASON = "below-size-floor"


def collapse_below_size_floor_spans(blocks: Sequence[str]) -> list[tuple[int, str]]:
    """Core collapse: ``[(original index, surviving block)]`` for the blocks that
    survive, in order — the PDF page assembly keeps each survivor's (y0, x0) by the
    original index. Below-size-floor drop markers group per (page, kind); the FIRST
    group member keeps its position and becomes the collapsed count marker, the rest
    are removed. Everything else passes through untouched.

    ``blocks`` may already carry the collapsed form (a re-run over canon): a
    count-form marker re-reads as one below-floor group member and re-emits the same
    collapsed marker, so the rewrite is idempotent.
    """
    out: list[str] = []
    kept: list[tuple[int, str]] = []
    # (page, kind) -> (index into out, count, kind, page)
    pending: dict[tuple[str, str], tuple[int, int, str, int]] = {}
    for idx, block in enumerate(blocks):
        m = DROP_MARKER_RE.match(block)
        if m is None or m.group("reason") != BELOW_SIZE_FLOOR_REASON:
            out.append(block)
            kept.append((idx, block))
            continue
        page = int(m.group("id").split("-", 1)[0])
        key = (m.group("id").split("-", 1)[0], m.group("kind"))
        # A marker already in the collapsed form carries the count it already stands for
        # (a re-run over canon); a legacy per-graphic marker counts 1. Both add into the
        # same group total, which makes the rewrite idempotent.
        if key in pending:
            out_idx, count, _kind, _page = pending[key]
            pending[key] = (out_idx, count + marker_graphic_count(block), m.group("kind"), page)
            continue
        out.append(block)
        kept.append((idx, block))
        pending[key] = (len(out) - 1, marker_graphic_count(block), m.group("kind"), page)
    for (_page_id, kind), (out_idx, count, _kind, page) in pending.items():
        first = DROP_MARKER_RE.match(out[out_idx])
        assert first is not None
        ordinal = int(first.group("id").split("-", 1)[1][1:])
        out[out_idx] = collapsed_drop_marker(kind=kind, page=page, ordinal=ordinal, count=count)
    # The j-th surviving block's final text is out[j]: out and kept grow in lockstep
    # (one entry per survivor), and the pending heads were replaced in place above.
    return [(i, out[j]) for j, (i, _t) in enumerate(kept)]


def collapse_below_size_floor_blocks(blocks: Sequence[str]) -> list[str]:
    """Write-time presentation (OI-663 / R-122-35): collapse below-size-floor drop
    markers into ONE marker per (page, kind) carrying the count, at the FIRST such
    drop's position.

    Runs on the assembled block list right before the markdown join, in every route
    that writes canon markers (parse's html/docx/pptx assemblies, the OCR dots crop).
    The PDF page assembly needs the surviving positions and uses the core
    ``collapse_below_size_floor_spans`` directly.

    Non-below-floor markers and ordinary content pass through untouched, in order.
    """
    return [t for _i, t in collapse_below_size_floor_spans(blocks)]


def marker_graphic_count(marker: str) -> int:
    """How many dropped graphics one canon marker stands for: its ``count`` for a
    collapsed below-size-floor marker, 1 for a legacy per-graphic marker, 0 for a
    non-marker line. Mirrors the ``scripts/oi323/marker_census.sql`` counting rule.
    """
    m = DROP_MARKER_RE.match(marker)
    if m is None:
        return 0
    if m.group("count") is None:
        return 1
    return int(m.group("count"))


# --- the export writer (moved verbatim from parse.py, re-exported there) -----------


def figure_rel_path(sha256: str, page: int, fig_no: int) -> str:
    return f"pages/{sha256}/{page:04d}-f{fig_no:02d}.png"


def figure_token(rel_path: str) -> str:
    # Pinned placeholder token — the visual chunk's span = this token's span (#11).
    return f"[[FIGURE {rel_path}]]"


def png_safe_pixmap(pix: fitz.Pixmap) -> fitz.Pixmap:
    """PNG writing accepts only gray/RGB COLORSPACES; convert everything else to RGB.

    The old ``n - alpha > 3`` guard caught CMYK but missed single-ink Separation
    (n=1) and Lab (n=3) — a Separation(...,Black) image in a cyberleninka RU paper
    was the run campaign's first failed parse job (2026-08-01). But the writer
    accepts colorspaces by TYPE, not name: ICC-tagged RGB/Gray (``ICCBased(...)``
    names) write fine today, and converting them would silently change figure PNG
    bytes → figure sha → canon spans on any re-parse (Fable review 2026-08-01). So:
    device-name fast path, then TRY the write and convert only on the writer's
    actual refusal — bit-identical by construction for everything that worked
    before. A ``colorspace is None`` pixmap passes through untouched, as before."""
    cs = pix.colorspace
    if cs is None or cs.name in (fitz.csGRAY.name, fitz.csRGB.name):
        return pix
    try:
        pix.tobytes("png")  # ICC-RGB/Gray etc.: accepted by type — keep the old bytes
        return pix
    except (ValueError, RuntimeError, fitz.mupdf.FzErrorBase):
        # Two refusal layers: pymupdf's Python pre-check raises ValueError (CMYK,
        # n > 3), while spaces that reach the C writer raise FzErrorArgument, which
        # derives from FzErrorBase -> Exception, NOT RuntimeError (pymupdf 1.25).
        return fitz.Pixmap(fitz.csRGB, pix)


def image_png_at_edge(path: Path, target_edge_px: int) -> bytes:
    """Render an image FILE to PNG bytes whose longest edge is ``target_edge_px`` pixels.

    The ingest's one image-downscale mechanism (moved out of ``parse.parse_image``, byte-identical,
    lane OI615 probe p01; also the OI-615 visual-embed shrink, ``shrunk_image_png``). The scale is
    computed against ``page.rect`` in POINTS because rendering is ``output_px = rect_pt * scale``
    — ``page.rect`` derives from the image's DPI metadata and is NOT its pixel size (see
    ``parse.parse_image``'s docstring), so the caller decides ``target_edge_px`` in pixels."""
    with fitz.open(str(path)) as img:
        page = img[0]
        scale = target_edge_px / max(page.rect.width, page.rect.height)
        return png_safe_pixmap(page_pixmap(page, matrix=fitz.Matrix(scale, scale))).tobytes("png")


#: OI-615 / owner ruling R-136-56: the ONE shrink step applied to a figure crop the visual
#: embedder refused as over its window. Each edge x 0.5, so pixel area — and with it the vision
#: token count, which grows with area — falls to about 1/4. The worst live crop measured was
#: 48,440 vision tokens against a 16,384 window (2.96x, ``LLMClient.embed_visual_image``'s
#: docstring), inside the 4x one step buys. ONE step only: a crop still too long after it is
#: skipped, never shrunk again.
VISUAL_EMBED_SHRINK_FACTOR = 0.5


#: OI-615 r1 MAJOR-1: the served visual embedder's window in tokens (Qwen/Qwen3-VL-Embedding-8B, max_model_len 16384
#: on both km-embed-visual-{ingestion,retrieval} — docs/model-mapping.md's endpoint table). A served-model constant
#: stated here, not read live: the floor below keeps a 32x margin, so a window change would have to be drastic.
VISUAL_EMBED_WINDOW_TOKENS = 16384
#: Pixels of EDGE per vision token, CONSERVATIVE: Qwen2.5-VL's 14-px patch x 2x2 spatial merge = one token per 28x28 px
#: (Qwen3-VL's 16-px patch x 2 = 32x32 px yields FEWER tokens, so 28 over-counts). No such rate is defined in
#: the LLM client module — it is stated here for the floor's derivation only.
VISUAL_PX_PER_TOKEN_EDGE = 28
#: A crop whose longest edge is at/below this many pixels PROVABLY fits the window: its area is at most 512 x 512, i.e.
#: at most ceil(512/28)^2 = 361 vision tokens (+ the short fixed instruction) against 16,384 — 2.2 % of the window. A
#: 400 for such a crop is therefore NOT a size fault: ``km.ingest.embed`` raises it (the job fails) and opens the
#: ``orchestrator.config:visual_embed_refuses_small_image`` alert instead of skipping (controller ruling, OI-615 r1).
VISUAL_FITS_FLOOR_EDGE_PX = 512


def visual_floor_tokens(edge_px: int = VISUAL_FITS_FLOOR_EDGE_PX) -> int:
    """Upper bound on the vision tokens of any image whose longest edge is ``edge_px`` (a square, the worst aspect)."""
    per_side = -(-edge_px // VISUAL_PX_PER_TOKEN_EDGE)
    return per_side * per_side


def image_edge_px(path: Path) -> int | None:
    """The image file's longest edge in PIXELS, or None if it cannot be decoded."""
    try:
        pix = fitz.Pixmap(str(path))
        return max(pix.width, pix.height)
    except (ValueError, RuntimeError, OSError, fitz.mupdf.FzErrorBase):
        return None


def shrunk_image_png(path: Path, factor: float = VISUAL_EMBED_SHRINK_FACTOR) -> bytes | None:
    """PNG bytes of the image at ``factor`` x its native longest edge, or None if it cannot be
    decoded (a 400 on an undecodable image is not a size problem shrinking can fix)."""
    try:
        native = fitz.Pixmap(str(path))
        target = max(1, int(max(native.width, native.height) * factor))
        return image_png_at_edge(path, target)
    except (ValueError, RuntimeError, OSError, fitz.mupdf.FzErrorBase):
        logger.warning("visual embed shrink: cannot decode %s", path, exc_info=True)
        return None


# --- configuration ---------------------------------------------------------------

#: Defaults for the ``km.toml [figures]`` block. Code-side defaults exist so a lane
#: DB / a test / an eval tool with a partial toml behaves like production; the block
#: is TOML-GOVERNED and NOT admin-editable (design §4.1, R6) — ``min_edge_px`` is a
#: behavioural delta on the working PDF path and must move by commit, not by UI.
FIGURE_DEFAULTS: dict[str, Any] = {
    "enabled": True,
    # 100 keeps the incumbent PDF raster path BYTE-IDENTICAL (parse.py's hard-coded
    # `< 100 px` floor becomes this key; design §4.1 and the L1/L2 contract).
    "min_edge_px": 100,
    "pdf_vector_min_area_frac": 0.02,
    "pdf_vector_min_paths": 3,
    "pdf_vector_cluster_gap_pt": 12,
    "pdf_vector_clip_dpi": 200,
    "pdf_vector_clip_pad_pt": 6,
    "pdf_vector_max_paths_per_page": 1500,
    "max_figures_per_page": 20,
    "max_figures_per_doc": 200,
    "audit_rows_per_doc": 50,
    "ocr_page_fallback": True,
    # OI-45 residual (1): crop the km-ocr-dots Picture boxes out of scanned pages as figures.
    # DARK by owner ruling R-109-7 — the flip is an owner act after the C4 replay + rehearsal.
    "ocr_dots_picture": False,
    "html_local_only": True,
    "drop_warn_per_doc": 20,
}


def figure_config(cfg: dict) -> dict[str, Any]:
    """The effective ``[figures]`` block: defaults overlaid by the toml."""
    block = dict(FIGURE_DEFAULTS)
    block.update({k: v for k, v in (cfg.get("figures") or {}).items() if k in FIGURE_DEFAULTS})
    return block


# --- the harvest carrier ----------------------------------------------------------


@dataclass
class FigureHarvest:
    """What one source route recovered from one page/slide/document.

    ``blocks`` are ``(order_key, markdown)`` pairs — a figure token or a drop marker
    together with whatever key the CALLER sorts its flow by (a paragraph index for
    docx, ``(top, left)`` for pptx, ``(y0, x0)`` for a PDF page). The route never
    assembles the flow itself: each parser keeps its own assembly (design §4.1).
    """

    figures: list[Figure] = field(default_factory=list)
    drops: list[DroppedGraphic] = field(default_factory=list)
    blocks: list[tuple[Any, str]] = field(default_factory=list)

    def extend(self, other: FigureHarvest) -> None:
        self.figures.extend(other.figures)
        self.drops.extend(other.drops)
        self.blocks.extend(other.blocks)


class FigureExporter:
    """Per-DOCUMENT figure export + drop accounting.

    Owns the monotone drop ordinal, the per-page figure numbering (which the path
    grammar keys on), the size floor and both caps. Every route in this module goes
    through it, which is what makes "one row per graphic" true across five sources.
    """

    def __init__(self, sha256: str, derived: Path | str, cfg: dict) -> None:
        self.sha256 = sha256
        self.derived = Path(derived)
        self.settings = figure_config(cfg)
        self.figures: list[Figure] = []
        self.drops: list[DroppedGraphic] = []
        self._fig_no: dict[int, int] = {}
        self._ordinal = 0
        self._cap_marker_emitted = False
        # A8's caps bound the NEW routes only (fold M3), so the counters they read are
        # NOT `len(self.figures)`: the incumbent PDF raster path exports uncapped, exactly
        # as it did at the plan commit (measured: 545 figures on
        # Bitwig_Studio_User_Guide_en_53.pdf, which `max_figures_per_doc = 200` turned
        # into 200 figures + 345 cap drops — a REGRESSION on a recovery item).
        self._capped_total = 0
        self._capped_page: dict[int, int] = {}

    # -- drops ---------------------------------------------------------------
    def drop(
        self,
        kind: str,
        reason: str,
        page: int,
        detail: dict[str, Any] | None = None,
        *,
        ordinal: int | None = None,
    ) -> str:
        """Record a dropped graphic; returns its canonical-text marker.

        ``ordinal`` overrides the running document ordinal. The OI-45 page-figure route
        passes ``1``: it mints at most ONE graphic per page, and its drops are RE-DERIVED
        from the complete page set in commit (crash-resume), where the running ordinal of
        the prepare-time exporter no longer exists. A fixed ordinal makes the canonical
        marker and the ``documents.meta`` entry name the SAME id instead of two ids that
        agree only when no page was skipped.
        """
        self._ordinal += 1
        d = DroppedGraphic(
            kind=kind,
            reason=reason,
            page=page,
            ordinal=self._ordinal if ordinal is None else ordinal,
            detail=detail or {},
        )
        self.drops.append(d)
        return drop_marker(d)

    # -- figures -------------------------------------------------------------
    @property
    def capped_figures(self) -> int:
        """Figures exported on a CAPPED route (i.e. counted against the budgets).

        Not ``len(self.figures)``: the incumbent PDF raster route exports with
        ``enforce_caps=False`` and so does the OI-45 page route, and a "documents at the
        figure cap" number computed over the total counts documents the caps never
        touched (fold m6 — the dry harvest reported one manual as "at the cap" on the
        strength of its uncapped rasters).
        """
        return self._capped_total

    @property
    def at_doc_cap(self) -> bool:
        return self._capped_total >= int(self.settings["max_figures_per_doc"])

    def page_at_cap(self, page: int) -> bool:
        return self._capped_page.get(page, 0) >= int(self.settings["max_figures_per_page"])

    def export(
        self,
        page: int,
        png_bytes: bytes,
        *,
        kind: str,
        detail: dict[str, Any] | None = None,
        enforce_caps: bool = True,
    ) -> str:
        """Write one figure PNG and return its ``[[FIGURE …]]`` token.

        Returns a DROP MARKER instead when a cap is reached — the caller emits
        whatever comes back at the graphic's position, so a capped document still
        shows the hole rather than losing it silently — and "" for every cap drop AFTER
        the first, which the caller skips.

        Why the first one only: measured on the run manifest, ONE 696-page manual reached
        `max_figures_per_doc` and then produced ~1,000 further cap drops. Every one of them
        as a marker LINE would put a thousand bracketed tokens into that document's
        canonical text — noise for a reader and, worse, a thousand extractor-input chunks'
        worth of nothing. The accounting is unaffected: every capped graphic still gets its
        `documents.meta.graphics_dropped` entry (the array is uncapped), still counts in the
        ledger event's `n_dropped`, and still reaches the audit rows up to their own cap.
        One marker says "this document was capped"; the count lives where counts belong.

        ``enforce_caps=False`` is the INCUMBENT PDF raster path (fold M3): those exports
        worked before A8 and the §1.2 contract promises them byte-identical, so the new
        budgets never turn one of them into a drop. They still take their figure number
        from the same per-page counter, so the path grammar is unchanged.
        """
        if enforce_caps and (self.at_doc_cap or self.page_at_cap(page)):
            # ONE reason in the vocabulary covers both caps; WHICH one fired is in the
            # detail, so a census can tell "this document has thousands of figures" from
            # "this PAGE does" without a second reason token.
            which = "max_figures_per_doc" if self.at_doc_cap else "max_figures_per_page"
            marker = self.drop(kind, "per-doc-cap", page, {**(detail or {}), "cap": which})
            if self._cap_marker_emitted:
                return ""
            self._cap_marker_emitted = True
            return marker
        fig_no = self._fig_no.get(page, 0) + 1
        self._fig_no[page] = fig_no
        if enforce_caps:
            self._capped_total += 1
            self._capped_page[page] = self._capped_page.get(page, 0) + 1
        rel = figure_rel_path(self.sha256, page, fig_no)
        atomic_write_bytes(self.derived / rel, png_bytes)
        self.figures.append(Figure(id=f"p{page:04d}-f{fig_no:02d}", path=rel))
        return figure_token(rel)

    def export_image_bytes(
        self,
        page: int,
        blob: bytes,
        *,
        kind: str,
        detail: dict[str, Any] | None = None,
        enforce_caps: bool = True,
    ) -> str:
        """Export raw image bytes from a container (docx/pptx/html/mhtml).

        The bytes are decoded once to apply the ``min_edge_px`` floor and to
        re-encode anything that is not already a PNG — the downstream readers (the
        embed stage, the figure stage) take ``<page>-fNN.png`` by contract. An
        undecodable blob is a drop (``render-failed``), never a silent skip.
        """
        detail = dict(detail or {})
        try:
            pix = fitz.Pixmap(blob)
        except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase):
            return self.drop(kind, "render-failed", page, detail)
        try:
            detail.setdefault("width", pix.width)
            detail.setdefault("height", pix.height)
            floor = int(self.settings["min_edge_px"])
            if pix.width < floor or pix.height < floor:
                return self.drop(kind, "below-size-floor", page, detail)
            png = png_safe_pixmap(pix).tobytes("png")
        finally:
            del pix
        return self.export(page, png, kind=kind, detail=detail, enforce_caps=enforce_caps)


# --- PDF vector graphics ----------------------------------------------------------


def _rects_near(a: fitz.Rect, b: fitz.Rect, gap: float) -> bool:
    """Interval proximity on BOTH axes, gap-tolerant.

    ⚠ The trap this exists for (design §4.1): a stroked LINE has a degenerate bbox
    (zero height or zero width), and PyMuPDF reports every intersection involving a
    degenerate rect as EMPTY. A cluster test written as ``(a & b).is_empty``
    therefore orphans every connector stroke — on the frozen ``c5`` fixture it
    silently produced no cluster at all. So the test is an explicit interval
    comparison, never an intersection.
    """
    return a.x0 - gap <= b.x1 and b.x0 - gap <= a.x1 and a.y0 - gap <= b.y1 and b.y0 - gap <= a.y1


def cluster_drawing_rects(rects: Sequence[fitz.Rect], gap: float) -> list[list[int]]:
    """Union-find over drawing bboxes with a ``gap``-pt proximity join.

    Returns index groups (in first-appearance order) rather than rects, so the
    caller can count PATHS per cluster — the ``pdf_vector_min_paths`` floor is a
    path count, not an area test.
    """
    parent = list(range(len(rects)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    # A grid CANDIDATE filter, then the exact interval test. The all-pairs form is
    # O(n^2) and `pdf_vector_max_paths_per_page` admits 1,500 paths — ~1.1 M comparisons
    # on a single page, which the corpus-wide dry harvest cannot afford. Two rects are
    # "near" iff their gap/2-inflated boxes intersect, and two intersecting boxes always
    # share the grid cell containing a point of the intersection, so this filter loses no
    # pair; the exact test still decides, so the clustering is unchanged.
    cell = max(gap, 1.0)
    buckets: dict[tuple[int, int], list[int]] = {}
    for i, r in enumerate(rects):
        for cx in range(int((r.x0 - gap / 2) // cell), int((r.x1 + gap / 2) // cell) + 1):
            for cy in range(int((r.y0 - gap / 2) // cell), int((r.y1 + gap / 2) // cell) + 1):
                buckets.setdefault((cx, cy), []).append(i)
    for members in buckets.values():
        for a in range(len(members)):
            for b in range(a + 1, len(members)):
                i, j = members[a], members[b]
                if find(i) == find(j):
                    continue
                if _rects_near(rects[i], rects[j], gap):
                    parent[find(j)] = find(i)
    groups: dict[int, list[int]] = {}
    for i in range(len(rects)):
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


#: A drawing covering this much of the page is a border/background, not a figure.
_PAGE_FURNITURE_FRAC = 0.8


def _rect_area(rect: fitz.Rect) -> float:
    return abs(rect.x1 - rect.x0) * abs(rect.y1 - rect.y0)


def _union(rects: Iterable[fitz.Rect]) -> fitz.Rect:
    out: fitz.Rect | None = None
    for r in rects:
        out = fitz.Rect(r) if out is None else (out | fitz.Rect(r))
    return out if out is not None else fitz.Rect(0, 0, 0, 0)


def _mostly_inside(rect: fitz.Rect, boxes: Sequence[fitz.Rect]) -> bool:
    """True when ≥ 50 % of ``rect``'s area lies inside one of ``boxes``.

    Used to keep a ruled TABLE's own strokes out of the vector-figure harvest: the
    table is already rendered as GFM (and rasterized when oversized), so clipping it
    again would duplicate it into canon as a picture.
    """
    area = _rect_area(rect)
    if area <= 0:
        return False
    for box in boxes:
        inter = fitz.Rect(rect) & fitz.Rect(box)
        if inter.is_empty:
            continue
        if _rect_area(inter) > 0.5 * area:
            return True
    return False


def pdf_vector_figures(
    page: fitz.Page,
    pno: int,
    exporter: FigureExporter,
    table_boxes: Sequence[fitz.Rect] = (),
) -> FigureHarvest:
    """Clip-render a native PDF page's VECTOR graphics (charts, schematics, diagrams).

    Today ``parse.py`` sees raster XObjects only, so a born-digital chart drawn as
    paths is invisible to the whole pipeline — the total, silent loss A8 exists to
    close. The mechanism is byte-for-byte the oversized-table raster's
    (``page_pixmap(clip=…)`` → the shared export writer); what is new is finding the
    box: union-find over ``page.get_drawings()`` bboxes with a proximity join, then
    the path-count and area floors that keep page furniture out.

    The parameters' defaults are the ones D1 actually ran (design §4.1): a 12 pt join,
    ≥ 3 paths, ≥ 2 % of the page, 6 pt pad, 200 dpi — measured, not guessed.
    """
    settings = exporter.settings
    harvest = FigureHarvest()
    if not settings["enabled"]:
        return harvest
    drawings = page_drawings(page)
    max_paths = int(settings["pdf_vector_max_paths_per_page"])
    if len(drawings) > max_paths:
        # A page of thousands of paths is a map or a scanned-vector artefact: clipping
        # it is neither cheap nor useful, and the union of everything is the page.
        harvest.blocks.append(
            (
                (0.0, 0.0),
                exporter.drop(
                    "pdf-vector",
                    "vector-too-complex",
                    pno,
                    {"paths": len(drawings), "max_paths_per_page": max_paths},
                ),
            )
        )
        harvest.drops = list(exporter.drops[-1:])
        return harvest
    page_area = abs(page.rect.x1 - page.rect.x0) * abs(page.rect.y1 - page.rect.y0)
    rects = [fitz.Rect(d["rect"]) for d in drawings]
    # A page BORDER / background box is furniture, and it is also a proximity bridge:
    # left in, it joins every unrelated stroke on the page into one cluster whose union
    # IS the page. Dropping the single spanning rect never costs a genuine full-page
    # diagram, whose other paths cluster on their own.
    keep = [i for i, r in enumerate(rects) if _rect_area(r) < _PAGE_FURNITURE_FRAC * page_area]
    groups = cluster_drawing_rects(
        [rects[i] for i in keep], float(settings["pdf_vector_cluster_gap_pt"])
    )
    pad = float(settings["pdf_vector_clip_pad_pt"])
    dpi = int(settings["pdf_vector_clip_dpi"])
    before_drops = len(exporter.drops)
    before_figs = len(exporter.figures)
    for group in groups:
        if len(group) < int(settings["pdf_vector_min_paths"]):
            continue
        box = _union(rects[keep[i]] for i in group)
        area = _rect_area(box)
        if page_area <= 0 or area < float(settings["pdf_vector_min_area_frac"]) * page_area:
            continue
        # The table exclusion is applied to the CLUSTER, not to each rect. Measured on the
        # frozen `c5` schematic: `find_tables` reports the schematic's own three top boxes
        # as a table, so a per-rect exclusion deletes three of its thirteen paths, shatters
        # the remainder into 4/1/1 and the whole diagram falls under the path floor — the
        # exact silent-nothing this route exists to end. At cluster level the rule says what
        # it means: a cluster that IS a ruled table is already GFM (and rasterized when
        # oversized), so clipping it again would duplicate it into canon as a picture.
        if _mostly_inside(box, table_boxes):
            continue
        clip = fitz.Rect(box) + (-pad, -pad, pad, pad)
        clip = fitz.Rect(clip) & page.rect
        try:
            png = png_safe_pixmap(page_pixmap(page, clip=clip, dpi=dpi)).tobytes("png")
        except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase):
            block = exporter.drop("pdf-vector", "render-failed", pno, {"paths": len(group)})
        else:
            block = exporter.export(pno, png, kind="pdf-vector", detail={"paths": len(group)})
        if block:
            harvest.blocks.append(((box.y0, box.x0), block))
    harvest.figures = exporter.figures[before_figs:]
    harvest.drops = exporter.drops[before_drops:]
    return harvest


# --- DOCX ---------------------------------------------------------------------------

_A_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_R_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def docx_figures(document: Any, exporter: FigureExporter) -> FigureHarvest:
    """DOCX pictures → figures, in PARAGRAPH ORDER.

    ``parse_docx`` yields tables + paragraph text only, so every embedded picture in
    the corpus's 16 docx files is lost today. The route is a relationship walk —
    paragraph → ``.//a:blip/@r:embed`` → ``part.related_parts[rId].blob`` → the shared
    export writer — which needs no soffice round trip and no re-render, so the
    position is EXACT and the bytes are the author's.

    ``blocks`` are keyed by the index of the item in ``iter_inner_content()``, which is
    the same enumeration ``parse_docx`` walks, so the caller interleaves by index
    without this module knowing anything about its flow assembly. DrawingML with no
    raster part (SmartArt, a native chart) is a drop, not a silence.
    """
    harvest = FigureHarvest()
    if not exporter.settings["enabled"]:
        return harvest
    related = getattr(getattr(document, "part", None), "related_parts", {}) or {}
    before_figs, before_drops = len(exporter.figures), len(exporter.drops)
    for idx, item in enumerate(document.iter_inner_content()):
        element = getattr(item, "_p", None)
        if element is None:  # a table: pictures inside table cells are v2 (design §4.1)
            continue
        graphics = element.findall(f".//{_A_NS}graphic")
        if not graphics:
            continue
        for graphic in graphics:
            blips = graphic.findall(f".//{_A_NS}blip")
            embed = blips[0].get(f"{_R_NS}embed") if blips else None
            part = related.get(embed) if embed else None
            blob = getattr(part, "blob", None) if part is not None else None
            if not blob:
                harvest.blocks.append(
                    (
                        idx,
                        exporter.drop(
                            "docx-shape",
                            "no-raster-part",
                            0,
                            {
                                "rel_id": embed or "",
                                "part": str(getattr(part, "partname", "") or ""),
                            },
                        ),
                    )
                )
                continue
            block = exporter.export_image_bytes(
                0, blob, kind="docx-shape", detail={"rel_id": embed, "bytes": len(blob)}
            )
            if block:
                harvest.blocks.append((idx, block))
    harvest.figures = exporter.figures[before_figs:]
    harvest.drops = exporter.drops[before_drops:]
    return harvest


# --- PPTX ---------------------------------------------------------------------------


_A_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
#: How deep a group nest may go before the walk stops descending. A malformed deck must not
#: recurse inside a stage transaction; 8 is far past anything a human authors.
PPTX_GROUP_MAX_DEPTH = 8


def _group_transform(group: Any) -> tuple[float, float, float, float] | None:
    """A group's child->slide affine, read from its own ``a:xfrm``.

    PowerPoint gives a group TWO coordinate systems: the group's own position/size
    (``a:off``/``a:ext``) and the child coordinate space its members are expressed in
    (``a:chOff``/``a:chExt``). A member's ``top``/``left`` are in the CHILD space, so
    sorting members by their raw values against slide-level shapes does not reproduce the
    visual flow. python-pptx builds groups with identity extents, but a PowerPoint-authored
    group routinely does not (OI-427 round-1 MINOR-5).

    Returns ``(off_x, off_y, scale_x, scale_y)`` relative to ``chOff``, or ``None`` when the
    element is missing or degenerate — in which case the caller falls back to identity, which
    is what the pre-OI-427 code did for every shape.
    """
    el = getattr(group, "_element", None)
    if el is None:
        return None
    xfrm = el.find(f".//{_A_NS}xfrm")
    if xfrm is None:
        return None
    off, ext = xfrm.find(f"{_A_NS}off"), xfrm.find(f"{_A_NS}ext")
    ch_off, ch_ext = xfrm.find(f"{_A_NS}chOff"), xfrm.find(f"{_A_NS}chExt")
    if off is None or ext is None or ch_off is None or ch_ext is None:
        return None
    try:
        ccx, ccy = int(ch_ext.get("cx", 0)), int(ch_ext.get("cy", 0))
        if not ccx or not ccy:
            return None
        return (
            int(off.get("x", 0)) - int(ch_off.get("x", 0)) * int(ext.get("cx", 0)) / ccx,
            int(off.get("y", 0)) - int(ch_off.get("y", 0)) * int(ext.get("cy", 0)) / ccy,
            int(ext.get("cx", 0)) / ccx,
            int(ext.get("cy", 0)) / ccy,
        )
    except (TypeError, ValueError):
        return None


def iter_pptx_shapes(
    shapes: Any,
    *,
    depth: int = 0,
    ox: float = 0.0,
    oy: float = 0.0,
    sx: float = 1.0,
    sy: float = 1.0,
) -> Iterator[tuple[Any, tuple[int, int]]]:
    """Yield ``(shape, (top, left))`` for every LEAF shape, descending into groups (OI-427).

    A ``GroupShape`` carries its members in ``.shapes`` and the pre-OI-427 one-level walk visited
    none of them: on ``edge_en_who-hiap-training-module-10-slides.pptx`` 30 of 33 slides lost
    grouped text (243 runs / 5,561 characters) while the figure side dropped the same group as
    ``no-raster-part``. So a group is ALWAYS expanded into its members — there is no
    ``has_text_frame`` guard, because ``GroupShape.has_text_frame`` is a property that is always
    False (probed, python-pptx 1.0.2), which made the guard dead code.

    Member positions are transformed into slide space by :func:`_group_transform` so the sort key
    is comparable with slide-level shapes, and BOTH passes (``parse.parse_pptx`` and
    :func:`pptx_figures`) use this one helper so a group's pictures cannot fall out of order
    against its text.

    The depth bound is :data:`PPTX_GROUP_MAX_DEPTH`; beyond it the group is yielded as itself
    (so the figure side can still record it as a drop) rather than descended into.
    """
    for shape in shapes:
        top = oy + (shape.top or 0) * sy
        left = ox + (shape.left or 0) * sx
        key = (int(top), int(left))
        members = getattr(shape, "shapes", None)
        if members is None or depth >= PPTX_GROUP_MAX_DEPTH:
            yield shape, key
            continue
        t = _group_transform(shape)
        if t is None:
            nox, noy, nsx, nsy = ox, oy, sx, sy
        else:
            gx, gy, gsx, gsy = t
            nox, noy, nsx, nsy = ox + gx * sx, oy + gy * sy, sx * gsx, sy * gsy
        yield from iter_pptx_shapes(members, depth=depth + 1, ox=nox, oy=noy, sx=nsx, sy=nsy)


def pptx_figures(slide: Any, pno: int, exporter: FigureExporter) -> FigureHarvest:
    """PPTX pictures → figures at the shape's sort position.

    ``parse_pptx`` handles table frames and text frames only. A deck whose slide is a
    picture and a title is the zero-chunk case A8 was opened on: the slide markdown
    was empty, so the document produced NO chunks at all. Shapes carrying no raster
    part (a native chart, a SmartArt group, a vector shape group) are dropped with
    ``no-raster-part``; the design's soffice clip-render fallback for those is NOT in
    L1 (declared deviation, lane report §deviations).
    """
    harvest = FigureHarvest()
    if not exporter.settings["enabled"]:
        return harvest
    before_figs, before_drops = len(exporter.figures), len(exporter.drops)
    # OI-427: descend into groups and sort the LEAVES by their slide-space position. The same
    # helper keys the text pass, so a group's pictures and its text stay in one flow.
    for shape, key in sorted(iter_pptx_shapes(slide.shapes), key=lambda sk: sk[1]):
        image = getattr(shape, "image", None)
        blob = getattr(image, "blob", None) if image is not None else None
        if blob:
            block = exporter.export_image_bytes(
                pno,
                blob,
                kind="pptx-shape",
                detail={"shape_id": getattr(shape, "shape_id", None), "bytes": len(blob)},
            )
            if block:
                harvest.blocks.append((key, block))
            continue
        if _pptx_shape_is_graphic(shape):
            harvest.blocks.append(
                (
                    key,
                    exporter.drop(
                        "pptx-shape",
                        "no-raster-part",
                        pno,
                        {
                            "shape_id": getattr(shape, "shape_id", None),
                            "shape_type": str(getattr(shape, "shape_type", "")),
                        },
                    ),
                )
            )
    harvest.figures = exporter.figures[before_figs:]
    harvest.drops = exporter.drops[before_drops:]
    return harvest


def _pptx_shape_is_graphic(shape: Any) -> bool:
    """A shape that CARRIES content the text pass cannot see.

    Deliberately narrow: a chart / SmartArt graphic frame, or a group of shapes. A
    plain autoshape with a text frame is text, not a graphic, and marking it dropped
    would flood canon with markers for every rounded rectangle on a slide.

    ⚠ OI-427: the caller now walks :func:`iter_pptx_shapes`, so an ordinary group is
    EXPANDED into its members and never reaches here — its members are judged one by one.
    The group arm below therefore fires only for a group the walk refused to descend into
    (past :data:`PPTX_GROUP_MAX_DEPTH`), which is exactly when a drop marker IS the right
    record: the text pass could not read it either.
    """
    if getattr(shape, "has_chart", False) or getattr(shape, "has_smart_art", False):
        return True
    if getattr(shape, "has_table", False) or getattr(shape, "has_text_frame", False):
        return False
    return bool(getattr(shape, "shapes", None))


# --- html / mhtml (OI-47a) -----------------------------------------------------------


def _img_is_decorative(attrs: dict[str, Any]) -> bool:
    """The author asserting the image carries no content (the parse.py:522-531 rule).

    ``alt=""`` (present-but-empty), ``role=presentation``/``none`` and
    ``aria-hidden=true`` are all the AUTHOR saying "read the sibling, not me". A
    MISSING alt is not this — it means "no legend supplied", so it is NOT decorative.
    """
    role = str(attrs.get("role") or "").strip().lower()
    if role in ("presentation", "none"):
        return True
    if str(attrs.get("aria-hidden") or "").strip().lower() == "true":
        return True
    alt = attrs.get("alt")
    return alt is not None and not str(alt).strip()


def _src_kind(low_src: str) -> str:
    """How the bytes were (not) carried — `data:` / `cid:` / a file-relative path / none."""
    if low_src.startswith("data:"):
        return "data"
    if low_src.startswith("cid:"):
        return "cid"
    if low_src.startswith(("http://", "https://")):
        return "remote"
    return "file-relative" if low_src else "no-src"


def _src_host(src: str) -> str:
    from urllib.parse import urlsplit

    return urlsplit(src).hostname or ""


def html_figures(
    soup: Any,
    exporter: FigureExporter,
    resolve_local: Any = None,
    page: int = 0,
) -> FigureHarvest:
    """``<img>`` bytes → figures, for LOCALLY-CARRIED bytes only (OI-47a).

    ``data:`` URIs, mhtml parts resolved through ``Content-Location``/``Content-ID``
    and file-relative paths inside the intake tree are recovered. An ``http(s)`` src is
    **never fetched** — NFR-1 locality and OI-47's own rule — so a remote image is
    permanently a drop marker plus a ledger row, and its ``detail`` records the HOST
    only (a full URL can carry a session token, and we are not fetching it anyway).

    ``resolve_local(src) -> bytes | None`` is the caller's archive/filesystem
    resolver: ``parse_mhtml`` passes the part map, ``parse_html`` a
    containment-checked file reader. ``None`` means "no local resolution available",
    which is a ``no-raster-part`` drop rather than a silent skip.
    """
    harvest = FigureHarvest()
    if not exporter.settings["enabled"]:
        return harvest
    before_figs, before_drops = len(exporter.figures), len(exporter.drops)
    for order, img in enumerate(soup.find_all("img")):
        attrs = dict(getattr(img, "attrs", {}) or {})
        src = str(attrs.get("src") or "").strip()
        if not src.lower().startswith(("http://", "https://", "data:")):
            # Lazy-loading templates put the real URL in data-src and leave src empty or a
            # placeholder — the same fallback the [[IMAGE: …]] text marker already makes.
            # Without it a lazy remote image is recorded as a LOCAL drop, which is a wrong
            # record, not a missing one.
            src = str(attrs.get("data-src") or "").strip() or src
        low = src.lower()
        if _img_is_decorative(attrs):
            # Fold m3: the author says this image carries no content, so NO marker goes
            # into canon (site chrome would flood it) — but the graphic is accounted, with
            # the `decorative` reason the vocabulary already carried and nothing wrote. A
            # silent skip is the shape A8 exists to end; the block is what is suppressed,
            # not the record.
            exporter.drop(
                "html-img-remote" if low.startswith(("http://", "https://")) else "html-img-local",
                "decorative",
                page,
                {"src_kind": _src_kind(low)},
            )
            continue
        if low.startswith(("http://", "https://")):
            harvest.blocks.append(
                (
                    order,
                    exporter.drop(
                        "html-img-remote",
                        "remote-src-not-fetched",
                        page,
                        {"host": _src_host(src)},
                    ),
                )
            )
            continue
        blob: bytes | None = None
        if low.startswith("data:"):
            blob = _decode_data_uri(src)
        elif src and resolve_local is not None:
            blob = resolve_local(src)
        if not blob:
            # Fold m3: an `<img>` with no resolvable local bytes is `no-raster-part` —
            # the container does not carry them. `render-failed` is for bytes we HAVE and
            # cannot decode (`export_image_bytes`), and calling a src-less `<img>` that is
            # a false record.
            harvest.blocks.append(
                (
                    order,
                    exporter.drop(
                        "html-img-local", "no-raster-part", page, {"src_kind": _src_kind(low)}
                    ),
                )
            )
            continue
        block = exporter.export_image_bytes(
            page, blob, kind="html-img-local", detail={"bytes": len(blob)}
        )
        if block:
            harvest.blocks.append((order, block))
    harvest.figures = exporter.figures[before_figs:]
    harvest.drops = exporter.drops[before_drops:]
    return harvest


def _decode_data_uri(src: str) -> bytes | None:
    import base64
    import binascii
    import urllib.parse

    head, _, payload = src.partition(",")
    if not payload:
        return None
    try:
        if head.lower().endswith(";base64"):
            return base64.b64decode(payload, validate=False)
        return urllib.parse.unquote_to_bytes(payload)
    except (binascii.Error, ValueError):
        return None


# --- OCR'd pages (OI-45) --------------------------------------------------------------


def ocr_page_figure(pagetext: Any, exporter: FigureExporter) -> FigureHarvest:
    """A picture-only scanned page → ONE whole-page figure (OI-45 v1 scope).

    Scope, per design §7 binding A8-4: **abstention / near-blank pages only**. Those
    are the pages whose transcription carries no content (``[NO_TEXT]``, or fewer
    alnum characters than ``[ocr].near_blank_min_alnum``) — today a total, silent
    loss. Every OCR'd page becoming a figure was REJECTED (it doubles km-ocr load and
    duplicates the transcription into canon). In-page localisation is
    :func:`ocr_dots_picture_figures` (OI-45 residual (1), lever ``[figures].ocr_dots_picture``);
    under owner ruling R-109-5 its crops REPLACE this whole-page figure on a flagged page that
    yields at least one crop, and this route stays the fallback when none does.

    The page render already exists at ``pages/<sha>/<NNNN>.png`` (parse wrote it for
    the ocr stage); the figure is a COPY at the figure path grammar, because
    ``normalize._existing_figures`` only admits ``pages/<sha>/<NNNN>-fNN.png`` and the
    embed stage reads the figure path, not the page render.
    """
    harvest = FigureHarvest()
    if not exporter.settings["enabled"] or not exporter.settings["ocr_page_fallback"]:
        return harvest
    if not (
        getattr(pagetext, "ocr_abstained", False) or getattr(pagetext, "ocr_near_blank", False)
    ):
        return harvest
    pno = int(pagetext.page)
    render = exporter.derived / "pages" / exporter.sha256 / f"{pno:04d}.png"
    reason = "abstained" if getattr(pagetext, "ocr_abstained", False) else "near-blank"
    if not render.is_file():
        # NO canon block for this one, deliberately (fold B1, and the only place this
        # route departs from "every drop marks canon"). An abstained page's markdown is
        # empty TODAY, and three live invariants rest on that: a single-page picture-only
        # scan quarantines PARSE_COVERAGE `empty_document`, canon carries no sentinel, and
        # an abstained page owns no chunk. A marker line would silently repeal all three on
        # a page where nothing was recovered — a record of an absence is not content. The
        # drop is still carried by the other three carriers (meta, audit rows, ledger),
        # which is where an "it could not be recovered" record belongs. A page whose figure
        # IS recovered does change canon, and that is the recovery.
        exporter.drop(
            "ocr-page-figure",
            "render-failed",
            pno,
            {"trigger": reason},
            ordinal=ocr_page_figure_ordinal(pagetext),
        )
        harvest.drops = list(exporter.drops[-1:])
        return harvest
    before_figs, before_drops = len(exporter.figures), len(exporter.drops)
    block = exporter.export_image_bytes(
        pno,
        render.read_bytes(),
        kind="ocr-page-figure",
        detail={"trigger": reason},
        # UNCAPPED (fold m1). This route mints at most ONE figure per page, and its drops
        # are re-derived in commit from the page set by `ocr_page_figure_drops`, whose only
        # expressible verdict is `render-failed`. A cap drop here would therefore be
        # persisted by NO carrier (the prepare-time exporter's drops never reach the
        # commit on this route) and then RE-LABELLED `render-failed` by the derivation —
        # a reason string false for the case. The cap could not bind honestly anyway: the
        # exporter is per `ocr_document` CALL (ocr.py), so its counter restarts on every
        # batch of a multi-batch document.
        enforce_caps=False,
    )
    # ONLY a recovered figure becomes canon (fold B1). `export_image_bytes` returns a drop
    # MARKER when the render will not decode or is under the floor, and for this route a
    # marker would repeal the three "an abstained page is empty" invariants to record an
    # absence — see the missing-render branch above. The drop itself is still recorded.
    if block and len(exporter.figures) > before_figs:
        harvest.blocks.append(((float(pno), 0.0), block))
    harvest.figures = exporter.figures[before_figs:]
    harvest.drops = exporter.drops[before_drops:]
    return harvest


# --- the four carriers: audit rows, the ledger event, documents.meta -------------------

_AUDIT_SQL = (
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:actor, :action, CAST(:ref AS jsonb))"
)

#: One spelling for the audit action AND the degradation class, so ONE grep finds both
#: carriers (design §3).
DROP_ACTION = "ingest.graphics_dropped"

#: The DEFAULT actor on the audit rows: the stage, not a person. Matches the other
#: pipeline writers (`km.claims.relate`, `km.claims.twin_sweep`). Fold m3: the actual
#: actor is the ``stage`` argument of :func:`record_drops` — this is only its default.
DROP_ACTOR = "parse"


def graphics_dropped_meta(drops: Sequence[DroppedGraphic], stage: str = "parse") -> dict[str, Any]:
    """The ``documents.meta`` patch for a document's drops.

    Two keys, deliberately: the ARRAY is uncapped (per-graphic identity is what it is
    for — it joins a dropped graphic to its canonical marker span), and the stored
    INTEGER is what ``figures.drop_census`` reads. The census asks a corpus-wide
    question, and reading a stored int is O(1) per row where
    ``jsonb_array_length`` of a thousands-entry array pays a detoast — that is the
    whole reason the count is stored rather than derived (design §3, fold round 4).
    """
    return {
        "graphics_dropped": [d.as_meta(stage) for d in drops],
        "graphics_dropped_n": len(drops),
    }


def merge_graphics_dropped(
    conn: Any, doc_id: Any, drops: Sequence[DroppedGraphic], stage: str
) -> dict[str, Any]:
    """Write this STAGE's drop entries into ``documents.meta``, keeping the other's.

    Fold m1 — the two writers were asymmetric and neither was rerun-safe: parse's
    ``meta || {…}`` REPLACED the whole array (a re-parse wiped the OCR stage's entries)
    while the OCR commit APPENDED (a forced rerun duplicated its own). Both now go through
    here: entries whose ``stage`` is this one are dropped and re-written, everything else
    survives, and the stored count is re-derived from the result — so the carrier says the
    same thing after one run, two runs, or a crash-resume.

    The row is taken ``FOR UPDATE`` because the read-modify-write must not interleave with
    a concurrent same-document batch (the OCR stage runs several batches per document).
    """
    from sqlalchemy import text as sqltext

    existing = (
        conn.execute(
            sqltext(
                "SELECT COALESCE(meta->'graphics_dropped', '[]'::jsonb) AS g"
                "  FROM km.documents WHERE doc_id = :d FOR UPDATE"
            ),
            {"d": doc_id},
        ).scalar_one()
        or []
    )
    if isinstance(existing, str):
        import json as _json

        existing = _json.loads(existing)
    kept = [e for e in existing if e.get("stage", "parse") != stage]
    if not drops and len(kept) == len(existing):
        # Nothing to write and nothing to RETRACT: the common case now that the merge is
        # unconditional (fold m2). Skipping the UPDATE keeps a clean parse/OCR commit from
        # rewriting `documents.meta` — and its WAL — on every document in the corpus.
        return {"graphics_dropped": existing, "graphics_dropped_n": len(existing)}
    merged = {
        "graphics_dropped": kept + [d.as_meta(stage) for d in drops],
        "graphics_dropped_n": len(kept) + len(drops),
    }
    conn.execute(
        sqltext("UPDATE km.documents SET meta = meta || CAST(:m AS jsonb) WHERE doc_id = :d"),
        {"m": _json_dumps(merged), "d": doc_id},
    )
    return merged


def _json_dumps(payload: dict[str, Any]) -> str:
    import json as _json

    return _json.dumps(payload, ensure_ascii=False, default=str)


def record_drops(
    conn: Any,
    doc_id: Any,
    drops: Sequence[DroppedGraphic],
    cfg: dict,
    stage: str = DROP_ACTOR,
) -> int:
    """Write the audit rows + the ledger event for one document's drops.

    ``stage`` is the stage that made the decision (``parse`` / ``ocr``). It is BOTH the
    row's ``actor`` and a ``ref.stage`` key (fold m3): before it existed every row said
    ``actor='parse'`` with nothing in the ref, so a forensic reader looking at the audit
    log alone could not tell which stage dropped a graphic — only the ``documents.meta``
    entry carried the stage, and the two carriers are read by different people.

    Everything here rides the CALLER'S transaction (``conn=``), which is the
    orchestrator's core guarantee: a rolled-back parse leaves no orphan record, and a
    committed one cannot have lost its accounting. Returns the number of audit rows
    written (per-graphic + summary), which the tests assert on.

    ⚠ RERUN semantics (fold m1): the audit rows and the ledger event are EVENTS, so a
    forced re-parse / re-OCR writes them again — the second run really did drop those
    graphics again, and an audit log that silently swallowed the repeat would hide it. The
    idempotent carrier is ``documents.meta`` (:func:`merge_graphics_dropped`), which is
    replaced per stage; the census reads that one.

    The cap is ``[figures].audit_rows_per_doc`` (50). Past it the document writes ONE
    summary row carrying the uncounted remainder by kind — the ledger never goes
    quiet, which is the half Rev 1 of the design got wrong. Graphics past the cap stay
    counted in ``documents.meta.graphics_dropped`` and in the ledger event's
    ``n_dropped``.
    """
    if not drops:
        return 0
    settings = figure_config(cfg)
    cap = max(0, int(settings["audit_rows_per_doc"]))
    kept = list(drops[:cap])
    overflow = list(drops[cap:])
    rows = [
        {
            "actor": stage,
            "action": DROP_ACTION,
            "ref": _json(
                {
                    "doc_id": str(doc_id),
                    "stage": stage,
                    "kind": d.kind,
                    "reason": d.reason,
                    "page": d.page,
                    "ordinal": d.ordinal,
                    "detail": d.detail,
                    # The cap is DISCLOSED on the per-graphic rows, so a forensic
                    # reader never has to infer it from a row count.
                    "audit_rows_per_doc": cap,
                    "n_dropped": len(drops),
                }
            ),
        }
        for d in kept
    ]
    if overflow:
        by_kind: dict[str, int] = {}
        for d in overflow:
            by_kind[d.kind] = by_kind.get(d.kind, 0) + 1
        rows.append(
            {
                "actor": stage,
                "action": DROP_ACTION,
                "ref": _json(
                    {
                        "doc_id": str(doc_id),
                        "stage": stage,
                        "summary": True,
                        "n_dropped_uncounted": len(overflow),
                        "by_kind": by_kind,
                        "audit_rows_per_doc": cap,
                        "n_dropped": len(drops),
                    }
                ),
            }
        )
    from sqlalchemy import text as sqltext

    # ONE multi-row INSERT for a document at the cap, not N round trips (design §3).
    conn.execute(sqltext(_AUDIT_SQL), rows)
    _record_ledger_event(conn, doc_id, drops)
    return len(rows)


def _record_ledger_event(conn: Any, doc_id: Any, drops: Sequence[DroppedGraphic]) -> None:
    """ONE throttled ``km.degradations`` row per document — the alertable signal.

    ``conn=`` mode on purpose: the question this row answers is "did this degradation
    take EFFECT?", and a document whose parse rolled back dropped nothing.
    """
    from km.common.degradations import record

    by_kind: dict[str, int] = {}
    by_reason: dict[str, int] = {}
    for d in drops:
        by_kind[d.kind] = by_kind.get(d.kind, 0) + 1
        by_reason[d.reason] = by_reason.get(d.reason, 0) + 1
    # S119 ALERTS row C2 (R-120-4): severity follows the REASON set, never the count — `warn`
    # iff a LOSS-reason drop is present. The count-over-`drop_warn_per_doc` reading (fold m2's
    # comparator) stays with `figures.drop_census` and the dry harvest, which are untouched;
    # the ledger no longer reads that setting.
    loss = any(r in LOSS_REASONS for r in by_reason)
    record.record(
        DROP_ACTION,
        severity="warn" if loss else "info",
        subject_type="document",
        subject_id=str(doc_id),
        detail={"n_dropped": len(drops), "by_kind": by_kind, "by_reason": by_reason},
        conn=conn,
    )


def _json(payload: dict[str, Any]) -> str:
    import json

    return json.dumps(payload, ensure_ascii=False, default=str)


def ocr_page_figure_drops(pageset: Sequence[Any], cfg: dict) -> list[DroppedGraphic]:
    """The OI-45 route's drops, DERIVED from the complete on-disk page set.

    Same discipline as the OCR_NO_TEXT / OCR_NEAR_BLANK rollups (`ocr.py`): a retried
    batch SKIPs every already-transcribed page, so anything computed per batch in
    ``prepare`` is silently empty after a crash-resume. The durable truth is the
    PageText artifact — a page flagged abstained/near-blank that carries NO figure is a
    page whose render could not be recovered, and that is a drop, not a silence.

    Ordinals are assigned in page order, which makes the derivation deterministic and
    the commit idempotent.

    ``render-failed`` is the CLOSED verdict vocabulary of this route, and that is exactly
    why ``ocr_page_figure`` exports with ``enforce_caps=False`` (fold m1): a page set is
    all this reader has, so "flagged and figure-less" can only mean the render was not
    recoverable. Were the caps live on the route, a capped page would arrive here and be
    labelled ``render-failed`` when the truth was ``per-doc-cap``.
    """
    settings = figure_config(cfg)
    if not settings["enabled"] or not settings["ocr_page_fallback"]:
        return []
    drops: list[DroppedGraphic] = []
    for pt in sorted(pageset, key=lambda p: int(p.page)):
        flagged = getattr(pt, "ocr_abstained", False) or getattr(pt, "ocr_near_blank", False)
        if not flagged or getattr(pt, "figures", None):
            continue
        drops.append(
            DroppedGraphic(
                kind="ocr-page-figure",
                reason="render-failed",
                page=int(pt.page),
                # ONE graphic per page, so the id is `<page>-g01` — unless the OI-45 crop route
                # recorded drops on this page (R-109-5 fallback), whose ordinals are 1..n: then
                # n + 1, so the two routes' ids never collide (`ocr_page_figure_ordinal`).
                ordinal=ocr_page_figure_ordinal(pt),
                detail={
                    "trigger": "abstained" if getattr(pt, "ocr_abstained", False) else "near-blank"
                },
            )
        )
    return drops


# --- OI-45 residual (1): km-ocr-dots Picture boxes cropped out of scanned pages ------------

#: The graphic kind of this route (packet C23).
OCR_DOTS_KIND = "ocr-dots-picture"
#: The two non-drop, non-figure outcomes of a ``DotsPicture`` row.
DOTS_RUNAWAY_OUTCOME = "runaway_page"
DOTS_NOT_CROPPED_OUTCOME = "not_cropped"


def ocr_dots_picture_enabled(cfg: dict) -> bool:
    """``[figures].ocr_dots_picture`` -> bool (default False, R-109-7). A non-boolean RAISES —
    ``"true"`` is truthy (the OI-438 lesson). Off whenever ``[figures].enabled`` is off."""
    raw = (cfg.get("figures") or {}).get("ocr_dots_picture", FIGURE_DEFAULTS["ocr_dots_picture"])
    if not isinstance(raw, bool):
        raise ValueError(
            f"[figures].ocr_dots_picture must be a TOML boolean (true/false), got {raw!r}"
        )
    return raw and bool(figure_config(cfg)["enabled"])


def ocr_page_figure_ordinal(pagetext: Any) -> int:
    """The v1 whole-page figure's drop ordinal on ``pagetext``: 1, or n + 1 when the crop route
    recorded drops (ordinals 1..n, one per ``DotsPicture`` row) on the same page. ONE helper, read
    by both v1 writers, so the canon marker and the derived meta entry agree."""
    rows = getattr(pagetext, "hybrid_dots_pictures", None) or []
    if any(r.outcome in REASONS for r in rows):
        return len(rows) + 1
    return 1


def _png_dims(path: Path) -> tuple[int, int] | None:
    """(width, height) from a PNG header — 24 bytes, never a decode."""
    try:
        with path.open("rb") as fh:
            head = fh.read(24)
    except OSError:
        return None
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        return None
    w = int.from_bytes(head[16:20], "big")
    h = int.from_bytes(head[20:24], "big")
    return (w, h) if w > 0 and h > 0 else None


def page_direction(text: str) -> Literal["ltr", "rtl"]:
    """The reading direction of a page from its TEXT (Farsi DESIGN §2.1.3): ``rtl`` iff the
    text is ARABIC-script dominant (:func:`km.ingest.text_layer.arabic_dominant` — marker tokens
    stripped), else ``ltr``. Default-off: an empty page, a marker-only page and every Latin /
    Cyrillic / Han page read ``ltr``, the pre-FA order. The OCR page loop passes
    ``page_direction(page_text.markdown)`` to :func:`ocr_dots_picture_figures`."""
    return "rtl" if arabic_dominant(text) else "ltr"


@dataclass
class DotsCropResult:
    """What :func:`ocr_dots_picture_figures` did on one page: the per-box records and the
    coordinate record (both persisted on the PageText), and the harvest — the exported figures,
    the drops, and the canon blocks (tokens and drop markers) in reading order."""

    records: list[DotsPicture]
    canvas: DotsCanvas
    harvest: FigureHarvest


def ocr_dots_picture_figures(
    page: int,
    pictures: Sequence[Any],
    extent: tuple[float, float] | None,
    exporter: FigureExporter,
    *,
    enabled: bool,
    runaway: bool,
    direction: Literal["ltr", "rtl"] = "ltr",
) -> DotsCropResult:
    """OI-45 residual (1): crop a scanned page's km-ocr-dots ``Picture`` boxes into figures.

    ``pictures`` are the boxes AS EMITTED (canvas space); ``extent`` is every layout element's max
    x / y. Every box ends as exactly ONE outcome (the conservation invariant): a figure, a drop
    (closed reasons), ``runaway_page`` or ``not_cropped``.

    ``direction`` is the PAGE's reading direction (:func:`page_direction` over its text; Farsi
    DESIGN §2.1.3): ``rtl`` reads a row band right to left, so the records, the figure ordinals,
    the drop ordinals and the canon blocks of an Arabic-script page follow the page. The default
    ``ltr`` is the pre-FA order, and direction changes the SEQUENCE only — never which box gets
    which outcome.

    * lever off (``enabled`` False): nothing is cropped or decoded; every box is recorded
      ``not_cropped`` (the dark deploy still collects boxes for the offline replay).
    * ``runaway``: the page's km-ocr read ran away (its OCR_RUNAWAY region hides every chunk of the
      page) — no crop, ``runaway_page``.
    * the page predicate reads ``outside`` (a served budget that GREW): no crop, every box
      ``box-unusable`` (why=outside-canvas). ``under_fill`` is recorded on the canvas and cropped.
    * otherwise the render is decoded ONCE, each box mapped (outward-rounded, clamped), checked
      against ``[figures].min_edge_px`` on the crop's shorter edge, and exported through the
      document exporter with the existing path grammar. Past ``[figures].max_figures_per_page``
      EXPORTED crops a box becomes ``per-doc-cap`` (detail cap=max_figures_per_page); only the first
      cap drop of the page carries a canon marker. An undecodable render or a crop failure is
      ``render-failed`` — never a raise (fake renders in tests; a truncated file in production).

    Drop ordinals are the row index + 1, in BOTH writers (:func:`ocr_dots_picture_drops`).
    """
    settings = exporter.settings
    order = reading_order(list(pictures), direction)
    render = exporter.derived / "pages" / exporter.sha256 / f"{page:04d}.png"
    dims = _png_dims(render)
    canvas_obj: Canvas | None = None
    if dims is not None:
        try:
            canvas_obj = Canvas.for_render(*dims)
        except (ValueError, ZeroDivisionError):
            canvas_obj = None
    predicate = canvas_obj.predicate(extent) if canvas_obj is not None else None
    canvas = DotsCanvas(
        render_w=canvas_obj.render_w if canvas_obj else None,
        render_h=canvas_obj.render_h if canvas_obj else None,
        canvas_w=canvas_obj.canvas_w if canvas_obj else None,
        canvas_h=canvas_obj.canvas_h if canvas_obj else None,
        params=PARAMS_LABEL,
        max_extent_xy=list(extent) if extent is not None else None,
        predicate=predicate,
    )
    rects: list[tuple[int, int, int, int] | None] = []
    for i in order:
        box = pictures[i]
        rect = canvas_obj.to_render_rect(box) if canvas_obj is not None and is_bbox(box) else None
        rects.append(rect)
    harvest = FigureHarvest()
    records: list[DotsPicture] = []

    def _record(pos: int, outcome: str, detail: dict[str, Any] | None = None) -> None:
        rect = rects[pos]
        records.append(
            DotsPicture(
                bbox=pictures[order[pos]],
                rect_px=list(rect) if rect is not None else None,
                outcome=outcome,
                detail=detail or {},
            )
        )

    if not enabled or runaway:
        outcome = DOTS_NOT_CROPPED_OUTCOME if not enabled else DOTS_RUNAWAY_OUTCOME
        for pos in range(len(order)):
            _record(pos, outcome)
        return DotsCropResult(records=records, canvas=canvas, harvest=harvest)

    def _drop(pos: int, reason: str, detail: dict[str, Any], *, marker: bool = True) -> None:
        m = exporter.drop(OCR_DOTS_KIND, reason, page, detail, ordinal=pos + 1)
        harvest.drops.append(exporter.drops[-1])
        if marker:
            harvest.blocks.append((pos, m))
        _record(pos, reason, detail)

    pix: fitz.Pixmap | None = None
    render_failed_why: str | None = None
    if predicate == "outside":
        for pos in range(len(order)):
            _drop(pos, "box-unusable", {"why": "outside-canvas"})
        return DotsCropResult(records=records, canvas=canvas, harvest=harvest)
    if canvas_obj is None:
        render_failed_why = "render-unreadable"
    else:
        try:
            pix = mupdf.pixmap_from_bytes(render.read_bytes())
        except (OSError, RuntimeError, ValueError, fitz.mupdf.FzErrorBase):
            render_failed_why = "render-undecodable"
    floor = int(settings["min_edge_px"])
    cap = int(settings["max_figures_per_page"])
    exported = 0
    cap_marked = False
    try:
        for pos in range(len(order)):
            box = pictures[order[pos]]
            rect = rects[pos]
            if not is_bbox(box):
                _drop(pos, "box-unusable", {"why": "malformed"})
                continue
            if render_failed_why is not None or pix is None:
                # The BOX is fine; the render is not (checked before the mapping, which has no
                # canvas without a readable render).
                _drop(pos, "render-failed", {"why": render_failed_why or "render-undecodable"})
                continue
            if rect is None:
                _drop(pos, "box-unusable", {"why": "degenerate"})
                continue
            w, h = rect[2] - rect[0], rect[3] - rect[1]
            if min(w, h) < floor:
                _drop(pos, "below-size-floor", {"width": w, "height": h})
                continue
            if exported >= cap:
                _drop(pos, "per-doc-cap", {"cap": "max_figures_per_page"}, marker=not cap_marked)
                cap_marked = True
                continue
            try:
                crop = mupdf.pixmap_crop(pix, rect)
                try:
                    png = png_safe_pixmap(crop).tobytes("png")
                finally:
                    del crop
            except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase):
                _drop(pos, "render-failed", {"why": "crop-failed"})
                continue
            token = exporter.export(
                page, png, kind=OCR_DOTS_KIND, detail={"box": pos + 1}, enforce_caps=False
            )
            exported += 1
            harvest.figures.append(exporter.figures[-1])
            harvest.blocks.append((pos, token))
            _record(pos, exporter.figures[-1].id)
    finally:
        # DECODE-ONCE-RELEASE: the page render's pixmap never outlives the page, so two renders
        # (up to 6823x9648 = 188 MiB as RGB on E-final) are never held at once by one worker.
        del pix
    return DotsCropResult(records=records, canvas=canvas, harvest=harvest)


def ocr_dots_picture_drops(pageset: Sequence[Any]) -> list[DroppedGraphic]:
    """The crop route's drops, DERIVED from the persisted per-box outcomes over the complete page
    set (never from ``prepare`` memory — a retried batch SKIPs pages already on disk). Ordinal =
    row index + 1, the same number the canon marker carries."""
    drops: list[DroppedGraphic] = []
    for pt in sorted(pageset, key=lambda p: int(p.page)):
        for i, row in enumerate(getattr(pt, "hybrid_dots_pictures", None) or []):
            if row.outcome in REASONS:
                drops.append(
                    DroppedGraphic(
                        kind=OCR_DOTS_KIND,
                        reason=row.outcome,
                        page=int(pt.page),
                        ordinal=i + 1,
                        detail=dict(row.detail),
                    )
                )
    return drops
