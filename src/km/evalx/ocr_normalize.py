"""Normalize each OCR candidate's native output to the gold format:
Markdown in reading order with GFM pipe-tables (what scoring/ocr.py expects).
This is the load-bearing fairness surface of the OCR bake-off (wave-2 spec §5.2).

dots.ocr returns a JSON layout array whose `text` is ALREADY markdown-formatted
(headings as #/##/###, others as markdown) with tables as HTML; so we emit `text`
verbatim and only (a) sort to reading order, (b) convert Table HTML to GFM, (c) drop
Picture/empty. MinerU returns markdown but with HTML tables — convert those to GFM.

The gold set is PLAIN-TEXT units + GFM tables: no LaTeX, no HTML anywhere. All three
candidates' outputs are therefore put through the SAME shared pass
(:func:`normalize_ocr_markdown`) before scoring, so the comparison is symmetric
(final-review fairness findings A/B): strip a wrapping code fence, convert HTML
tables to GFM, and de-LaTeX any math-wrapped units (MinerU emits e.g.
``$45\\mathrm{kW}$`` where gold has plain ``45kW``/``45 kW``).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Literal

from bs4 import BeautifulSoup

from km.common.lang import Script, dominant_script
from km.ingest.fences import is_fence_closer, match_opener

_DROP = {"Picture"}  # empty-text categories dropped anyway; Picture is explicit

__all__ = [
    "html_table_to_gfm",
    "html_table_to_grid_gfm",
    "html_table_has_rowspan",
    "plan_table_grid",
    "render_dots_table",
    "render_dots_page",
    "TableGridPlan",
    "TableRender",
    "DotsPageRender",
    "TABLE_GRID_OUTCOMES",
    "grid_added_bytes",
    "spanned_cell_profile",
    "dots_json_to_markdown",
    "delatex_units",
    "normalize_ocr_markdown",
    "normalize_mineru_markdown",
]


def _cell_colspan(cell) -> int:
    """Parse a <td>/<th> colspan attribute; missing/invalid treated as 1."""
    raw = cell.get("colspan")
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return 1
    return n if n > 0 else 1


def html_table_to_gfm(html: str) -> str:
    """Convert an HTML <table> to a GFM pipe-table. Row 0 is the header; handles both
    dots.ocr (<thead>/<tbody>, <td> in header) and MinerU (flat <tr>) dialects.

    A cell's ``colspan`` is honored by repeating its text that many times, so
    row widths stay aligned and row 0 remains the header. ``rowspan`` is
    ignored (not repeated across rows) but never causes a crash. Cell text
    containing a literal ``|`` is escaped to ``\\|`` so the GFM row survives
    the scorer's unescaped-pipe split (see scoring/ocr.py:_split_row).
    """
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for tr in soup.find_all("tr"):
        cells: list[str] = []
        for c in tr.find_all(["td", "th"]):
            text = c.get_text(strip=True).replace("|", "\\|")
            cells.extend([text] * _cell_colspan(c))
        if cells:
            rows.append(cells)
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    out = ["| " + " | ".join(rows[0]) + " |", "| " + " | ".join(["---"] * width) + " |"]
    out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(out)


def _cell_rowspan(cell) -> int:
    """Parse a <td>/<th> rowspan attribute; missing/invalid treated as 1 (the ``_cell_colspan`` rule)."""
    raw = cell.get("rowspan")
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return 1
    return n if n > 0 else 1


#: The HTML table model's own span limits (WHATWG: colspan clamped to 1000, rowspan to 65534). Kept as the ABSOLUTE
#: ceiling of the span parse; the per-table guard below (:data:`GRID_MAX_WIDTH` / :data:`GRID_MAX_ROWSPAN`) decides
#: long before either limit binds, so no grid render ever reaches them (review D-114 M2, OI-433 r1 MAJOR-1 (b)).
_MAX_COLSPAN = 1000
_MAX_ROWSPAN = 65534

# ---- OI-433 r1 (D-120) per-table guard. PROVISIONAL constants: named, code-only (a km.toml key would be a structural
# config change), to be re-set from the real-page distribution the L17 card measures. Every bound is decided BEFORE
# any cell is placed or any render is written; a table over a bound is written by the LEGACY writer and counted.

#: Span sanity, columns: a declared ``colspan`` above this is not a table cell the model read, so the table is legacy
#: (``span_bound``). Equal to the width budget, so one cell can never be wider than a whole grid row may be.
GRID_MAX_WIDTH = 64
#: Span sanity, rows: a declared ``rowspan`` above this is legacy (``span_bound``), whatever the table's length.
GRID_MAX_ROWSPAN = 500
#: Expansion budget, PER PAGE (r2 MINOR-A, D-120 fold): the bytes the grid writer may ADD to one page over the legacy
#: render, summed over the page's tables in reading order. Each guard-passed table's added bytes are COMPUTED from its
#: plan before any render (:func:`grid_added_bytes`, exact); a table that would take the page over the budget is
#: written by the legacy writer and counted (``page_budget``). Replaces r1's per-table position count, which neither
#: bounded a page of many tables nor counted bytes.
GRID_MAX_ADDED_BYTES_PER_PAGE = 8192
#: MINOR-5: a covered position (a row BELOW the cell's own row) is written with the cell's text only when the text is at
#: most this many characters; a longer cell (a merged paragraph) stays EMPTY in its covered rows, so the alignment is
#: kept and the paragraph is not repeated on every row (every quote inside it would turn ambiguous). The cell's own
#: row keeps its colspan repeat exactly as the legacy writer writes it. ``fill_max_chars=0`` is the ALIGN-ONLY writer
#: (same grid, covered rows empty) — the L17 control arm, with no second writer to maintain.
GRID_FILL_MAX_CHARS = 64

#: The closed vocabulary of the OCR record's table counter keys (MINOR-6). Outcomes, one per table with a rowspan:
#: ``grid`` (written by the grid writer) or one ``legacy_<reason>`` (written by the legacy writer for that reason). A
#: table with no rowspan is not counted (both writers are equal). Flags, counted beside the outcome:
#: ``grid_span_clipped`` / ``legacy_span_clipped`` — a rowspan ran past its row group and was cut there (HTML's rule;
#: the model declared a span its own rows do not hold); ``legacy_rect_if_unclipped`` (r2 MINOR-B, report-only) — a
#: fallback that WOULD have been a clean rectangle had its spans run on past the row group (cut only at the table's
#: end), i.e. what the row-group clip cost; ``fill_bound_hits`` (r2 MINOR-C) — one per row-spanned cell of a grid table
#: whose text is longer than the fill bound (its covered rows were left empty).
TABLE_GRID_OUTCOMES = (
    "grid",
    "grid_span_clipped",
    "legacy_span_bound",
    "legacy_page_budget",
    "legacy_width_budget",
    "legacy_overlap",
    "legacy_not_rectangle",
    "legacy_span_clipped",
    "legacy_rect_if_unclipped",
    "fill_bound_hits",
)


@dataclass(frozen=True)
class TableGridPlan:
    """The per-table guard's decision, taken from the declared spans BEFORE either render.

    ``outcome``: ``"no_rowspan"`` (legacy, uncounted), ``"grid"`` or ``"legacy"``; ``reason`` names the bound a
    legacy table failed (a :data:`TABLE_GRID_OUTCOMES` suffix); ``clipped`` is True when a rowspan was cut at its row
    group. ``cells`` is the placement of a ``grid`` plan only: (row, col, rowspan, colspan, text), spans clipped."""

    outcome: Literal["no_rowspan", "grid", "legacy"]
    reason: str | None = None
    clipped: bool = False
    n_rows: int = 0
    width: int = 0
    cells: tuple[tuple[int, int, int, int, str], ...] = ()
    #: the rows written: a row with at least one cell of its OWN (r2 MINOR-A: a row only covered from above is dropped,
    #: as the legacy writer drops a cell-less <tr>), in order
    kept: tuple[int, ...] = ()
    #: the legacy writer's width for the same table (its widest row's colspan sum), for :func:`grid_added_bytes`
    legacy_width: int = 0
    #: r2 MINOR-B: a fallback that would have been a clean rectangle with spans cut only at the table's end
    rect_if_unclipped: bool = False
    #: r2 MINOR-C: the lengths of the table's row-spanned cells (clipped span > 1), in placement order
    spanned_lengths: tuple[int, ...] = ()

    def counter_keys(self, fill_max_chars: int = GRID_FILL_MAX_CHARS) -> tuple[str, ...]:
        """This table's keys in the OCR record (MINOR-6); empty for a table with no rowspan."""
        if self.outcome == "grid":
            keys = ["grid"] + (["grid_span_clipped"] if self.clipped else [])
            keys += ["fill_bound_hits"] * sum(1 for n in self.spanned_lengths if n > fill_max_chars)
            return tuple(keys)
        if self.outcome == "legacy":
            keys = [f"legacy_{self.reason}"]
            keys += ["legacy_span_clipped"] if self.clipped else []
            keys += ["legacy_rect_if_unclipped"] if self.rect_if_unclipped else []
            return tuple(keys)
        return ()


def html_table_has_rowspan(html: str) -> bool:
    """True when some cell of the table spans more than one row — the one shape on which
    :func:`html_table_to_grid_gfm` and :func:`html_table_to_gfm` write different text."""
    soup = BeautifulSoup(html, "html.parser")
    return any(_cell_rowspan(c) > 1 for c in soup.find_all(["td", "th"]))


def plan_table_grid(html: str) -> TableGridPlan:
    """OI-433 r1 (D-120): decide, BEFORE either render, whether a table is written by the grid writer.

    In order, and nothing is placed before the bounds pass (MAJOR-1 (b), MINOR-8):
    1. no cell spans rows -> ``no_rowspan`` (the two writers are equal; the legacy writer writes it);
    2. span sanity: any ``colspan`` > :data:`GRID_MAX_WIDTH` or ``rowspan`` > :data:`GRID_MAX_ROWSPAN` -> legacy;
    3. every rowspan is clipped at the end of its ROW GROUP (``<thead>`` / ``<tbody>`` / ``<tfoot>``, or the table's
       own rows) — HTML's rule; a header span can no longer bleed into the body (review probe A);
    4. (r2) only rows with a cell of their OWN are written (MINOR-A: a row only covered from above is dropped, as the
       legacy writer drops a cell-less ``<tr>``); the page's added-bytes budget is applied by the caller
       (:func:`render_dots_table`) from :func:`grid_added_bytes`, still before any render;
    5. placement by the HTML table model (first free column); a row wider than :data:`GRID_MAX_WIDTH` -> legacy
       (``width_budget``); a cell landing on a position a rowspan above already holds -> legacy (``overlap``);
    6. MINOR-4, the clean rectangle: every WRITTEN row covers EVERY column 0..width-1 — otherwise a wrong span from the
       model would become a wrong label in canon (review probe C), so the table is legacy (``not_rectangle``).
    Pure; never raises on any HTML."""
    soup = BeautifulSoup(html, "html.parser")
    trs = soup.find_all("tr")
    rows = [tr.find_all(["td", "th"]) for tr in trs]
    if not any(_cell_rowspan(c) > 1 for r in rows for c in r):
        return TableGridPlan("no_rowspan")
    if any(
        _cell_colspan(c) > GRID_MAX_WIDTH or _cell_rowspan(c) > GRID_MAX_ROWSPAN
        for r in rows
        for c in r
    ):
        return TableGridPlan("legacy", "span_bound")
    # the end (exclusive) of each row's row group: a run of <tr> under the same parent element
    n_rows = len(trs)
    group_end = [n_rows] * n_rows
    end = n_rows
    for i in range(n_rows - 1, -1, -1):
        if i + 1 < n_rows and trs[i + 1].parent is not trs[i].parent:
            end = i + 1
        group_end[i] = end
    declared = [
        [
            (_cell_rowspan(c), _cell_colspan(c), c.get_text(strip=True).replace("|", "\\|"))
            for c in cells
        ]
        for cells in rows
    ]
    clipped = any(rs > group_end[r] - r for r, row in enumerate(declared) for rs, _, _ in row)
    kept = tuple(
        r for r in range(n_rows) if declared[r]
    )  # MINOR-A: only rows with a cell of their own
    legacy_width = max((sum(cs for _, cs, _ in row) for row in declared), default=0)
    placed, width, reason = _place(declared, group_end, kept)
    if reason is not None:
        rect_unclipped = False
        if clipped and reason in ("overlap", "not_rectangle"):
            rect_unclipped = _place(declared, [n_rows] * n_rows, kept)[2] is None
        return TableGridPlan("legacy", reason, clipped, rect_if_unclipped=rect_unclipped)
    spanned = tuple(len(t) for _, _, rs, _, t in placed if rs > 1)
    return TableGridPlan(
        "grid", None, clipped, n_rows, width, tuple(placed), kept, legacy_width, False, spanned
    )


def _place(
    declared: list[list[tuple[int, int, str]]], ends: list[int], kept: tuple[int, ...]
) -> tuple[list[tuple[int, int, int, int, str]], int, str | None]:
    """Place the declared cells by the HTML table model with every rowspan cut at ``ends[row]``; returns
    (placement, width, None) for a clean rectangle over the KEPT rows, else ([], 0, reason). Bounded: a row wider than
    :data:`GRID_MAX_WIDTH` and any overlap stop it before more positions are held."""
    held: set[tuple[int, int]] = set()
    placed: list[tuple[int, int, int, int, str]] = []
    for r, row in enumerate(declared):
        c = 0
        for rs_declared, cs, text in row:
            rs = min(rs_declared, ends[r] - r)
            while (r, c) in held:
                c += 1
            if c + cs > GRID_MAX_WIDTH:
                return [], 0, "width_budget"
            cover = [(r + dr, c + dc) for dr in range(rs) for dc in range(cs)]
            if any(pos in held for pos in cover):
                return [], 0, "overlap"
            held.update(cover)
            placed.append((r, c, rs, cs, text))
            c += cs
    width = max(col for _, col in held) + 1
    for r in kept:  # MINOR-4 over the rows that are WRITTEN (MINOR-A drops the rest)
        if sum(1 for col in range(width) if (r, col) in held) != width:
            return [], 0, "not_rectangle"
    return placed, width, None


def grid_added_bytes(plan: TableGridPlan, fill_max_chars: int = GRID_FILL_MAX_CHARS) -> int:
    """r2 MINOR-A: the bytes the grid render of a ``grid`` plan adds over the legacy render of the same table, EXACT,
    computed from the plan before either render (pinned: equal to ``len(grid) - len(legacy)``). Both writers write the
    same rows (rows with a cell of their own) and the same own-row cell texts; the grid adds its covered positions'
    fill in those rows and pads every line (the separator twice over) to its own width instead of the legacy width."""
    if plan.outcome != "grid":
        return 0
    kept = set(plan.kept)
    fill = 0
    for r, _c, rs, cs, text in plan.cells:
        if len(text) <= fill_max_chars:
            fill += len(text) * cs * sum(1 for dr in range(1, rs) if r + dr in kept)
    dw = plan.width - plan.legacy_width
    return fill + 3 * dw * len(plan.kept) + 6 * dw


def spanned_cell_profile(html: str) -> list[tuple[int, str]]:
    """r2 MINOR-C, REPORT-ONLY (the L17 card): (length, dominant script) of every cell whose declared rowspan > 1 —
    the distribution the provisional fill bound is re-set from, and its hits per script. Pure; never in a verdict."""
    soup = BeautifulSoup(html, "html.parser")
    out: list[tuple[int, str]] = []
    for cell in soup.find_all(["td", "th"]):
        if _cell_rowspan(cell) > 1:
            text = cell.get_text(strip=True).replace("|", "\\|")
            out.append((len(text), dominant_script(text)[0].name if text.strip() else "EMPTY"))
    return out


def html_table_to_grid_gfm(html: str, *, fill_max_chars: int = GRID_FILL_MAX_CHARS) -> str | None:
    """OI-433 (owner rulings R-118-33, R-142-125; r1 D-120): an HTML <table> to a GFM pipe-table on the SPAN-AWARE
    GRID, or ``None`` when :func:`plan_table_grid` does not give the table to the grid writer (the caller then writes
    it with :func:`html_table_to_gfm`; this function NEVER calls it, so an absurd span cannot reach the unclamped
    legacy writer from here).

    Every cell is placed at the first free column of its row (the HTML table model) and its text written into every
    position it covers: ``colspan`` columns wide in its own row (as :func:`html_table_to_gfm` already does) and
    ``rowspan`` rows deep — the covered rows only when the text is at most ``fill_max_chars`` long (MINOR-5), else they
    stay empty. The legacy writer ignores rowspan, so every later cell of a covered row slid one column left and the
    column's header path was lost. A GFM table cannot carry a span, so the structure is carried the only way plain text
    can: each column keeps its own header path and each row its row label. No text is made up: every cell of the
    output is a cell text of the input (or empty). Row 0 is the header, cell ``|`` is escaped — exactly as the writer it
    sits beside.

    PURE and NOT wired by default: ``html_table_to_gfm`` stays the OCR bake-off's fairness surface byte for byte; the
    ingest route reaches this function only under the km.toml lever ``[ocr].dots_structured_tables`` (code default
    OFF; the switch-on question is the owner's, R-142-125)."""
    return _render_grid(plan_table_grid(html), fill_max_chars)


def _render_grid(plan: TableGridPlan, fill_max_chars: int) -> str | None:
    if plan.outcome != "grid":
        return None
    grid: dict[tuple[int, int], str] = {}
    for r, c, rs, cs, text in plan.cells:
        fill = text if len(text) <= fill_max_chars else ""
        for dr in range(rs):
            for dc in range(cs):
                grid[(r + dr, c + dc)] = text if dr == 0 else fill
    rows = [[grid[(r, col)] for col in range(plan.width)] for r in plan.kept]
    out = ["| " + " | ".join(rows[0]) + " |", "| " + " | ".join(["---"] * plan.width) + " |"]
    out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(out)


@dataclass(frozen=True)
class TableRender:
    """One dots table, written for canon (``canon``) and for the runaway screens (``screen`` = the legacy render, the
    text the model's emission reads as today). ``screen is canon`` unless the grid writer wrote the table."""

    canon: str
    screen: str
    plan: TableGridPlan
    #: the bytes the grid writer added to this table over the legacy render (0 unless the grid wrote it)
    added_bytes: int = 0


def render_dots_table(
    html: str,
    *,
    table_grid: bool,
    fill_max_chars: int = GRID_FILL_MAX_CHARS,
    budget_left: int = GRID_MAX_ADDED_BYTES_PER_PAGE,
) -> TableRender:
    """One Table element's HTML -> its canon block and its screen block (OI-433 r1 MAJOR-1).

    Lever off: the legacy writer, once (byte-identical to every earlier reading). Lever on: the guard decides first —
    the plan, then the page budget (``budget_left``, the page's remaining :data:`GRID_MAX_ADDED_BYTES_PER_PAGE`) against
    the table's :func:`grid_added_bytes`, all before any render; a grid table is written by the grid writer for canon
    and by the legacy writer for the screen (the guard's bounds have passed, so that legacy render is of a table with
    every span <= :data:`GRID_MAX_WIDTH` / :data:`GRID_MAX_ROWSPAN`); any other table is written ONCE by the legacy
    writer and that one string is both blocks (MINOR-8: the screen never adds a render of an unbounded span — a legacy
    table costs exactly what it costs with the lever off)."""
    if not table_grid:
        legacy = html_table_to_gfm(html)
        return TableRender(legacy, legacy, TableGridPlan("no_rowspan"))
    plan = plan_table_grid(html)
    added = grid_added_bytes(plan, fill_max_chars)
    if plan.outcome == "grid" and added > budget_left:
        plan = TableGridPlan("legacy", "page_budget", plan.clipped)
        added = 0
    grid = _render_grid(plan, fill_max_chars)
    legacy = html_table_to_gfm(html)
    return TableRender(legacy if grid is None else grid, legacy, plan, added)


@dataclass(frozen=True)
class DotsPageRender:
    """A dots layout array rendered for canon (``markdown``) and for the runaway screens (``screen_markdown``, which is
    BYTE-EQUAL to ``dots_json_to_markdown(elements)`` — the lever-off render — by construction), with every table's
    guard decision (``plans``, reading order)."""

    markdown: str
    screen_markdown: str
    plans: tuple[TableGridPlan, ...]
    fill_max_chars: int = GRID_FILL_MAX_CHARS

    @property
    def table_counts(self) -> dict[str, int]:
        """The OCR record's per-key table counts (MINOR-6); ``{}`` when no table had a rowspan."""
        counts: dict[str, int] = {}
        for p in self.plans:
            for k in p.counter_keys(self.fill_max_chars):
                counts[k] = counts.get(k, 0) + 1
        return counts


def _parse_bbox(el: dict) -> tuple[float, float, float] | None:
    """(x1, y1, x2) from a dots layout element; None when missing/malformed."""
    bbox = el.get("bbox")
    if bbox is None:  # missing key, or an explicit null in the layout JSON
        return None
    try:
        x1, y1, x2 = float(bbox[0]), float(bbox[1]), float(bbox[2])
    except (TypeError, IndexError, ValueError, KeyError):
        return None
    if x2 < x1:
        x1, x2 = x2, x1
    return (x1, y1, x2)


#: Minimum x-overlap, as a fraction of the NARROWER of (block, column) width,
#: for a block to join an existing column — and, for a block that clears it
#: against two or more columns at once, for that block to count as a SPANNER.
_COLUMN_OVERLAP_MIN = 0.5

#: dots.ocr layout labels for running page furniture. The eleven labels are the
#: ones the SERVED prompt asks for, and that prompt is in this repo twice —
#: `km.ingest.ocr.DOTS_LAYOUT_PROMPT` and `km.evalx.adapters._DOTS_PROMPT`
#: (byte-equal, pinned by a test): Caption, Footnote, Formula, List-item,
#: Page-footer, Page-header, Picture, Section-header, Table, Text, Title
#: (rednote-hilab dots.ocr `prompt_layout_all_en`). The four in-repo dots
#: fixtures only ever exercise Title/Text/Section-header/Table. These two sets
#: are pinned — `test_oi11_header_footer_labels_are_dots_categories` asserts they
#: are a subset of that prompt's list — and ANY other category, including one
#: this code has never seen, is treated as body text and is never dropped here
#: (`_DROP` above is the only drop rule).
_HEADER_CATEGORIES = frozenset({"Page-header"})
_FOOTER_CATEGORIES = frozenset({"Page-footer"})

#: Vertical tolerance, in page units (the units of the dots/PyMuPDF bboxes; the
#: fixtures are PDF points), for "this block is on the SPANNER'S OWN ROW". A
#: row's cells rarely share a top edge: dots.ocr emits integer bbox values while
#: PyMuPDF rounds to 0.1, and — the big term — a cell whose line ABOVE is taller
#: starts lower than its neighbours on the same line. COMPUTED, not assumed
#: (D-IMPL-246 (c), OI-11 round-3 review M2): the Δy1 census over the eleven
#: frozen `multicol-*` fixtures (`eval/reports/session-75/l5/dry_run.py`,
#: section `M2 census`) finds exactly one same-row cell beyond a 3.0 tie —
#: p016's `interval between doses` at 6.4 — and NO block at all in
#: 3 < |Δy1| ≤ 12 that is not a same-row cell; the nearest non-row neighbour of
#: that spanner is 18.9 away. The constant is applied as
#: ``min(_ROW_TIE_EPS, spanner_height / 2)`` so it can never swallow the next row
#: of a page whose lines are closer together (OI-11 round-2 review M1'), and on
#: the ONE measured row it is the CAP, not the constant, that binds: p016's
#: spanner is 16.0 high, so the effective ε there is 16/2 = 8.0 exactly — 1.6
#: units of room over the observed 6.4, and a 12-point row would cap at 6.0 and
#: miss that same offset. Raising 8.0 therefore buys nothing on rows of 16 units
#: or less; the half-height cap is the lever that decides those (OI-11 round-4
#: review m11). Beyond the census this is still a convention: the fixtures are
#: eleven pages, not a distribution.
_ROW_TIE_EPS = 8.0

#: A row cell is CELL-LIKE. A column body whose top line merely happens to start
#: on the spanner's row is not a cell of that row, however tall it runs; without
#: this bound the whole paragraph is emitted between the spanner and the other
#: columns' bodies (OI-11 round-3 review m8). Every row member on the frozen
#: fixtures is within ~1.2× its spanner's height.
_ROW_MAX_HEIGHT_RATIO = 2.0

#: (x1, y1, x2), the element's index in the input list, the element itself.
_Entry = tuple[tuple[float, float, float], int, dict]


def _x_overlap_frac(a1: float, a2: float, b1: float, b2: float) -> float:
    """Overlap of two x-intervals as a fraction of the NARROWER of the two."""
    overlap = min(a2, b2) - max(a1, b1)
    narrower = max(min(a2 - a1, b2 - b1), 1e-9)
    return overlap / narrower


def _columns_of(entries: list[_Entry], *, defer_spanning: bool) -> tuple[list[dict], list[_Entry]]:
    """Cluster blocks into columns by x-overlap, narrow→wide.

    A block joins the existing column it overlaps most (ties → leftmost) when the
    overlap is ≥ :data:`_COLUMN_OVERLAP_MIN` of the narrower width, else it opens
    a new column. With ``defer_spanning`` a block that clears the bar against TWO
    OR MORE existing columns is returned in the second list instead of joining
    one — that is how a full-width banner stops silently widening the leftmost
    column into a full-page one (OI-11 fix (ii)).
    """
    columns: list[dict] = []  # {"x1", "x2", "items": [(y1, x1, el)]}
    deferred: list[_Entry] = []
    for entry in sorted(entries, key=lambda e: (e[0][2] - e[0][0], e[0][1], e[0][0])):
        (x1, y1, x2), _idx, el = entry
        matches = [
            col
            for col in sorted(columns, key=lambda c: c["x1"])
            if _x_overlap_frac(x1, x2, col["x1"], col["x2"]) >= _COLUMN_OVERLAP_MIN
        ]
        if defer_spanning and len(matches) >= 2:
            deferred.append(entry)
            continue
        best: dict | None = None
        best_frac = 0.0
        for col in matches:  # sorted by x1 → ties resolve to the leftmost column
            frac = _x_overlap_frac(x1, x2, col["x1"], col["x2"])
            if frac > best_frac:
                best, best_frac = col, frac
        if best is None:
            columns.append({"x1": x1, "x2": x2, "items": [(y1, x1, el)]})
        else:
            best["items"].append((y1, x1, el))
            best["x1"] = min(best["x1"], x1)
            best["x2"] = max(best["x2"], x2)
    return columns, deferred


def _emit_columns(entries: list[_Entry]) -> list[dict]:
    """Columns left→right, rows by (y1, x1) within a column."""
    columns, _ = _columns_of(entries, defer_spanning=False)
    out: list[dict] = []
    for col in sorted(columns, key=lambda c: c["x1"]):
        out.extend(el for _y, _x, el in sorted(col["items"], key=lambda t: (t[0], t[1])))
    return out


def _height_of(entry: _Entry) -> float:
    """Block height from its bbox; 0.0 when the bbox has no usable y2."""
    bbox = entry[2].get("bbox") or []
    try:
        return abs(float(bbox[3]) - float(bbox[1]))
    except (TypeError, IndexError, ValueError, KeyError):
        return 0.0


def _row_eps(spanner: _Entry) -> float:
    """Row tolerance for one spanner: :data:`_ROW_TIE_EPS`, never more than half
    the spanner's own height (a short block cannot claim a tall row). The cap has
    NO exception: a degenerate (zero-height) bbox takes exact ties only (OI-11
    round-3 review m9)."""
    return min(_ROW_TIE_EPS, _height_of(spanner) / 2)


def _reading_order(elements: list[dict], direction: Literal["ltr", "rtl"] = "ltr") -> list[dict]:
    """Column-aware reading order (OI-10 multi-column fix — the Wave-2 flat
    (y1, x1) sort interleaved two-column layouts row-by-row).

    Valid-bbox blocks are clustered into columns by x-overlap (≥ 50% of the
    narrower width); columns are read left→right, rows by (y1, x1) within a
    column. Missing/malformed-bbox elements sort last, stable — the Wave-2
    contract, and it holds whatever their category says.

    The two T8-R2 caveats are FIXED here (OI-11, session 75; they were the
    prerequisite for ever flipping `ocr.hybrid_enabled`, which is what makes
    this function reachable):

    (i) **page furniture is hoisted out of the columns** — `Page-header` blocks
        are emitted FIRST and `Page-footer` blocks LAST, each in its own
        (y1, x1) order, instead of a full-width footer attaching to the leftmost
        column and landing between the left and right column bodies. Measured on
        six synthesized real multi-column pages: **4 of the 6** misplaced their
        running header or footer before this change, the other two were already
        correct (`tests/evalx/fixtures/ocr/dots/multicol-real-*.json`; the two
        hand-built minimal cases make it 5 of 8 fixtures).

    (ii) **a spanning block y-SPLITS the page** — a block overlapping ≥ 2 columns
        by ≥ :data:`_COLUMN_OVERLAP_MIN` each (a full-width banner, a foot block
        wider than a column) is not clustered into a column at all: it cuts the
        page into bands. Blocks strictly ABOVE the cut are emitted first (in
        column order), then the spanner's OWN ROW — every block whose top edge is
        within :data:`_ROW_TIE_EPS` of the spanner's AND no more than
        :data:`_ROW_MAX_HEIGHT_RATIO` × its height, the spanner included,
        **in x order** — then the band below. So a table row's left-hand cell is
        read before its row's spanning cell and a right-hand cell after it, and a
        wide foot banner follows BOTH columns instead of forming a middle column
        between them, while a banner at the top still leads the page.

    Residuals (OI-11, recorded, each pinned by a test):

    * a NARROW gutter block — one whose width is less than a column's, which is
      what a real centred page number looks like — can never clear 50 % of its
      OWN width against both columns (the two overlaps sum to less than its
      width), so fix (ii) does NOT reach it: it still forms a middle column
      unless its category is Page-header/Page-footer, which is how dots labels a
      folio in practice, and then fix (i) handles it. **Fix (ii) covers the
      wide-spanner geometry, not the page-number one.**
    * on a page of three or more columns, a block spanning only two of them still
      cuts the page for ALL columns, so an untouched column is split at the
      spanner's y as well.
    * a page whose sections stack vertically with no full-width separator is
      still read column-major inside a band, so a section heading in the left
      column can precede the previous section's right column.
    * a page that reads as single-column but carries one short two-block row (a
      letter's date and reference) is now band-split at that row — a change, and
      an improvement, on a page nobody would call multi-column.
    * the spanner's row is read left→right, which is right for a table's header
      row but not for a table whose columns each stack several header lines: those
      lines are emitted line-major, not column-major. The measured row tolerance
      (:data:`_ROW_TIE_EPS`, review M2) is what makes that statement TRUE of the
      whole header — a cell whose line above is taller starts a few units low, and
      under the round-2 tolerance it fell out of its own line into the band below,
      so the header came out line-major for some columns and column-major for the
      rest.
    * a row cell is bounded by :data:`_ROW_MAX_HEIGHT_RATIO` × the spanner's
      height (review m8), so a SHORT column body that starts on the spanner's row
      is still read as a cell of that row: the bound separates a paragraph from a
      cell only when the paragraph is tall.
    * a TALL same-row block is placed by its x-side against the spanner group
      (review M3): entirely left of the group → the band above, otherwise → the
      band below. On a page of three or more columns a tall block in a MIDDLE
      column that the spanner does not cover therefore reads after the spanner,
      because "not entirely left of it" is all this rule knows.
    """
    headers: list[_Entry] = []
    footers: list[_Entry] = []
    body: list[_Entry] = []
    unboxed: list[dict] = []
    for idx, el in enumerate(elements):
        parsed = _parse_bbox(el)
        if parsed is None:
            unboxed.append(el)
            continue
        if direction == "rtl":
            # Farsi DESIGN §2.1.3: MIRROR the x axis and run the same algorithm, so "columns
            # left→right, rows by x within a band, a spanner's row in x order" all read
            # right→left. Every rule below is x-symmetric (overlap fractions, widths), so the
            # mirrored page is ordered exactly as its LTR mirror image would be.
            parsed = (-parsed[2], parsed[1], -parsed[0])
        category = el.get("category")
        entry: _Entry = (parsed, idx, el)
        if category in _HEADER_CATEGORIES:
            headers.append(entry)
        elif category in _FOOTER_CATEGORIES:
            footers.append(entry)
        else:
            body.append(entry)

    columns, deferred = _columns_of(body, defer_spanning=True)
    spanner_idx = {
        entry[1]
        for entry in deferred
        if sum(
            1
            for col in columns
            if _x_overlap_frac(entry[0][0], entry[0][2], col["x1"], col["x2"])
            >= _COLUMN_OVERLAP_MIN
        )
        >= 2
    }
    spanners = sorted(
        (e for e in deferred if e[1] in spanner_idx), key=lambda e: (e[0][1], e[0][0])
    )
    rest = [e for e in body if e[1] not in spanner_idx]

    ordered_body: list[dict] = []
    pending = list(spanners)
    while pending:
        # Spanners whose top edges coincide (within the row tolerance) are one row.
        cut = pending[0][0][1]
        eps = _row_eps(pending[0])
        group = [s for s in pending if abs(s[0][1] - cut) <= max(eps, _row_eps(s))]
        grouped_idx = {s[1] for s in group}
        pending = [s for s in pending if s[1] not in grouped_idx]
        eps = max(_row_eps(s) for s in group)
        # No usable spanner height ⇒ no scale to compare a cell against, so the
        # cell-likeness bound is not applied (a degenerate bbox then admits only
        # exact ties anyway, because `eps` is 0).
        spanner_height = max(_height_of(s) for s in group)
        max_height = _ROW_MAX_HEIGHT_RATIO * spanner_height if spanner_height else math.inf
        # A row cell is cell-like: a tall column body that merely starts on the
        # spanner's row is not a cell of it (review m8). Which BAND it joins is
        # decided by its x-side against the spanner group's x-extent, never by
        # the bound alone: entirely left of the group → the band ABOVE (so a
        # column-1 paragraph still precedes a banner to its right — the M1'
        # principle, review M3), otherwise → the band below. A block straddling
        # the group's x-extent cannot reach here: it would itself be a spanner.
        group_x1 = min(s[0][0] for s in group)
        same_row = [e for e in rest if abs(e[0][1] - cut) <= eps]
        row = [e for e in same_row if _height_of(e) <= max_height]
        tall_left = [e for e in same_row if _height_of(e) > max_height and e[0][2] <= group_x1]
        above = [e for e in rest if e[0][1] < cut - eps] + tall_left
        placed = {e[1] for e in above} | {e[1] for e in row}
        rest = [e for e in rest if e[1] not in placed]
        ordered_body.extend(_emit_columns(above))
        # The spanner's own row, spanner included, left→right: a cell to the LEFT
        # of a spanning cell is read before it and one to the RIGHT after it
        # (OI-11 round-2 review M1' — a strict `<` cut emitted the whole row after
        # the spanner, a `<=` cut emitted the whole row before it; both are wrong
        # on one side of the spanner).
        ordered_body.extend(e[2] for e in sorted(group + row, key=lambda e: (e[0][0], e[0][1])))
    ordered_body.extend(_emit_columns(rest))

    ordered: list[dict] = [e[2] for e in sorted(headers, key=lambda e: (e[0][1], e[0][0]))]
    ordered.extend(ordered_body)
    ordered.extend(e[2] for e in sorted(footers, key=lambda e: (e[0][1], e[0][0])))
    ordered.extend(unboxed)
    return ordered


def page_direction(elements: list[dict]) -> Literal["ltr", "rtl"]:
    """``rtl`` iff the page's element text is ARABIC-script dominant (the registry predicate,
    :func:`km.common.lang.dominant_script`), else ``ltr`` — Farsi DESIGN §2.1.3's default-off
    rule: a non-ARABIC page keeps the pre-FA order exactly."""
    text = " ".join((el.get("text") or "") for el in elements)
    if not text.strip():
        return "ltr"
    return "rtl" if dominant_script(text)[0] is Script.ARABIC else "ltr"


def render_dots_page(
    elements: list[dict],
    direction: Literal["ltr", "rtl"] | None = None,
    *,
    table_grid: bool = False,
    fill_max_chars: int = GRID_FILL_MAX_CHARS,
    page_budget: int = GRID_MAX_ADDED_BYTES_PER_PAGE,
) -> DotsPageRender:
    """Reassemble a dots.ocr layout array into one markdown document for canon AND the one the runaway screens read.

    ``direction=None`` derives it from the page's dominant script (:func:`page_direction`). ``table_grid`` (OI-433,
    default False) writes each Table through :func:`render_dots_table`'s guard; ``screen_markdown`` is assembled from
    the SAME ordered blocks with every table's legacy render, so it is byte-equal to the lever-off render whatever the
    lever says (OI-433 r1 MAJOR-1 (a): the screens read what the model wrote, not what the writer expanded).
    ``fill_max_chars`` / ``page_budget`` default to the production bounds; other values are for instruments and tests
    only (the ingest route never passes them: ``km.ingest.ocr.dots_route_render``)."""
    ordered = _reading_order(elements, direction or page_direction(elements))
    blocks: list[str] = []
    screen: list[str] = []
    plans: list[TableGridPlan] = []
    budget = page_budget  # r2 MINOR-A: the page's added-bytes budget, spent in reading order
    for el in ordered:
        cat = el.get("category", "Text")
        text = (el.get("text") or "").strip()
        if cat in _DROP or not text:
            continue
        if cat == "Table" and "<table" in text.lower():
            tr = render_dots_table(
                text, table_grid=table_grid, fill_max_chars=fill_max_chars, budget_left=budget
            )
            budget -= tr.added_bytes
            block, screen_block = tr.canon, tr.screen
            plans.append(tr.plan)
        else:
            block = screen_block = text  # dots pre-formats headings/lists/formulas/markdown
        if block:
            blocks.append(block)
        if screen_block:
            screen.append(screen_block)
    return DotsPageRender("\n\n".join(blocks), "\n\n".join(screen), tuple(plans), fill_max_chars)


def dots_json_to_markdown(
    elements: list[dict],
    direction: Literal["ltr", "rtl"] | None = None,
    *,
    table_grid: bool = False,
) -> str:
    """Reassemble a dots.ocr layout array into a single markdown document — the canon text of
    :func:`render_dots_page`. ``table_grid`` (OI-433, default False = byte-identical to every earlier reading) writes a
    guarded Table with :func:`html_table_to_grid_gfm` instead of :func:`html_table_to_gfm`.

    ⚠ The INGEST dots route renders through ``km.ingest.ocr.dots_route_render`` (it reads the lever from the toml and
    carries the screen render); a replay of the dots route must call that entry, never this function with a
    hand-set ``table_grid`` (OI-433 r1 MINOR-7)."""
    return render_dots_page(elements, direction, table_grid=table_grid).markdown


# Whole-string wrapping code fence, e.g. ```markdown\n...\n``` or ```\n...\n```.
_MD_FENCE_RE = re.compile(r"^```(?:markdown)?\s*\n(.*?)\n```\s*$", re.DOTALL)

# Any embedded HTML <table>...</table> block.
_HTML_TABLE_RE = re.compile(r"<table.*?</table>", re.DOTALL | re.IGNORECASE)

# Inline LaTeX math: $...$ (single line — candidates never emit multi-line math).
_INLINE_MATH_RE = re.compile(r"\$([^$\n]*)\$")
_MATHRM_RE = re.compile(r"\\mathrm\{([^}]*)\}")
_TEXT_RE = re.compile(r"\\text\{([^}]*)\}")
# Collapse runs of spaces/tabs (never newlines) left behind by the substitutions above.
_SPACE_RUN_RE = re.compile(r"[ \t]+")


def _strip_markdown_fence(md: str) -> str:
    """Strip a wrapping ```markdown / ``` code fence if the WHOLE string is fenced."""
    stripped = md.strip()
    m = _MD_FENCE_RE.match(stripped)
    return m.group(1) if m else stripped


# --- unclosed-fence hardening (session-13 CHUNK_TOO_LONG wave) -----------------
#
# An OCR page that opens a code fence and never closes it does NOT stop at the
# page: km.ingest.mdstruct.scan_markdown runs the fence to the END of the
# canonical text and km.ingest.chunk treats a fence as ONE UNBREAKABLE atom, so
# the remainder of the DOCUMENT becomes a single over-long chunk -> ChunkTooLong
# -> doc-scope CHUNK_TOO_LONG quarantine. Two walk documents were lost this way:
# ukraine_en_bucha-massacre-wikipedia.pdf (a ```markdown opener emitted mid-page
# during a repetition runaway) and conversions-fr-webinar.pdf (a stray lone ```).
#
# This is the ONLY correct place to repair it: normalize_ocr_markdown runs per
# page BEFORE the PageText artifact is written, so the persisted page and the
# canonical text agree and no span/provenance mapping is disturbed. Repairing it
# later (in build_canonical or the chunker) would insert characters that no raw
# span accounts for.
#
# The grammar is the ONE shared fence grammar (km.ingest.fences, R-122-33 / CL-1), which
# km.ingest.mdstruct (what actually chunks the text) and the labeller also read: opener =
# any indentation then >= 3 backticks (info string free of backticks) or >= 3 tildes;
# closer = the same character, at least as long, nothing but whitespace after, any
# indentation. This module is a LINE consumer: it calls the exported predicates.
# CL-1 made the opener any-indentation here (it was 0-3 spaces), so a 4+-space-indented
# unclosed opener on an OCR page is now closed at the page end — a change to FUTURE
# canon bytes only (pages OCR'd after the deploy); no stored page or canon is rewritten.


def _terminate_unclosed_fence(md: str) -> str:
    """Bound an unclosed code fence to its own page instead of the whole document.

    Four cases, in order:

    1. every fence closed -> unchanged;
    2. opener with nothing but blank lines after it -> the marker is a stray
       transcription artifact; drop the opener line (conversions-fr);
    3. opener is the FIRST non-blank line -> a truncated whole-page wrapper;
       drop it, exactly as :func:`_strip_markdown_fence` handles the closed case;
    4. otherwise -> close the fence at the end of the page with a marker of the
       same kind and length (bucha). Content is never dropped.
    """
    lines = md.split("\n")
    open_at: int | None = None
    marker = ""
    for i, line in enumerate(lines):
        if open_at is None:
            opener = match_opener(line)
            if opener is not None:
                open_at = i
                marker = opener.marker
        elif is_fence_closer(line, marker):
            open_at = None
    if open_at is None:
        return md

    tail_is_blank = not any(line.strip() for line in lines[open_at + 1 :])
    head_is_blank = not any(line.strip() for line in lines[:open_at])
    if tail_is_blank or head_is_blank:
        del lines[open_at]
        return "\n".join(lines).strip()
    return md.rstrip() + "\n" + marker


def delatex_units(text: str) -> str:
    """De-LaTeX math-wrapped units down to the gold set's plain-text form.

    - removes inline ``$…$`` math delimiters (keeps the inner content),
    - ``\\mathrm{X}`` -> ``X``, ``\\text{X}`` -> ``X``, ``\\%`` -> ``%``,
    - ``~`` -> space, ``\\,`` -> space, ``\\ `` -> space,
    - collapses runs of spaces/tabs that result (newlines are left untouched).
    """
    text = _INLINE_MATH_RE.sub(r"\1", text)
    text = _MATHRM_RE.sub(r"\1", text)
    text = _TEXT_RE.sub(r"\1", text)
    text = text.replace("\\%", "%")
    text = text.replace("~", " ")
    text = text.replace("\\,", " ")
    text = text.replace("\\ ", " ")
    return _SPACE_RUN_RE.sub(" ", text)


def normalize_ocr_markdown(md: str) -> str:
    """The single shared normalization pass applied to every candidate's raw
    output before scoring (final-review fairness fix — was asymmetric: dots
    got its own JSON->markdown path, MinerU got HTML-table conversion only,
    and Qwen got nothing).

    1. Strip a wrapping markdown code fence if the whole string is fenced.
    2. Terminate an UNCLOSED code fence at a page-local boundary
       (:func:`_terminate_unclosed_fence`) so it cannot swallow the rest of the
       document downstream (session-13 CHUNK_TOO_LONG wave).
    3. Convert every embedded HTML ``<table>…</table>`` to GFM (both dialects
       handled by :func:`html_table_to_gfm`).
    4. De-LaTeX math-wrapped units (:func:`delatex_units`).
    """
    out = _strip_markdown_fence(md)
    out = _terminate_unclosed_fence(out)
    out = _HTML_TABLE_RE.sub(lambda m: html_table_to_gfm(m.group(0)), out)
    out = delatex_units(out)
    return out


#: Back-compat alias — MinerU normalization is now just the shared pass.
normalize_mineru_markdown = normalize_ocr_markdown
