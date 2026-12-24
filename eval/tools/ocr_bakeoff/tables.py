"""OI-11 / W8-4 step 3 row 3 — the TABLE diagnostics, REPORT-ONLY.

    python -m ocr_bakeoff.tables ta   --run <run_dir> [--run <run_dir2>] \
        [--pages eval/packs/ocr-bakeoff/p4a-pages.jsonl] --out <json>
    python -m ocr_bakeoff.tables p4b  --run <run_dir> --page-id <page id> \
        [--reference eval/packs/ocr-bakeoff/p4b/reference-cells.json] --out <json>

Two readings, deliberately separate commands so they can never be pooled (task plan §2.5):

* **T-a** (§2.4, §5.8) — over a committed page-id list (by default P4a's 14 ids), the incidence
  of ``Table`` elements in the CHECKPOINTED dots layout JSON and of the subset whose HTML
  carries ``colspan=`` / ``rowspan=``, each page attributed to the leg that emitted it under
  §2.4's fixed precedence. The precedence is VACUOUS by construction (the packs partition P2
  from P3 and the tiers partition the rep sets) and is kept as a guard: the reading COMPUTES
  and reports the doubly-covered set rather than asserting it is empty.
* **P4b** (§2.5) — the PRE-CONVERSION table HTML of the P4b page parsed into a grid honouring
  ``colspan`` / ``rowspan`` and scored against ``p4b/reference-cells.json`` under §2.5's six
  rules. Labelled ``synthetic`` and NEVER pooled with P4a.

**THE LABEL-COLLAPSE RULE (pre-registered, one rule, applied uniformly).** The P4b page RENDERS
its merged leg label TWICE inside the merged cell — python-docx ``merge()`` concatenates the
merged cells' paragraphs — so a CORRECT dots transcription reads
``<td colspan="2">Supply air Supply air</td>`` (or with a ``<br>``), never the declared ``text``.
``collapse_repeated_label`` therefore collapses a cell whose normalised text is one token
sequence repeated k >= 2 times to a single copy, and that ONE comparison is used by rule 1
(merge text), rule 2 (cell text), rule 3 (the header carrying a leg label) and the facts
reading alike — never per key, never after the numbers. ``<br>`` is ONE SPACE, never dropped.

**What makes the collapse VISIBLE, key by key** (round-2 MINOR 1 — the rule collapses ANY whole
repeat, the emitted side included, so a transcription that DOUBLES a body value such as
``410 Pa 410 Pa`` is accepted under the published key and must be readable as such): every
emitted cell carries BOTH ``text_raw`` and ``text_collapsed`` (``emitted_raw`` /
``emitted_collapsed`` on cells, ``emitted_header_raw`` / ``emitted_header_collapsed`` on column
semantics, ``value_emitted_raw`` / ``value_emitted_collapsed`` on each fact), and ALL FOUR
readings carry an aggregate uncollapsed companion — ``merges.recovered_uncollapsed_text``,
``cells.matched_uncollapsed``, ``column_semantics.attributed_uncollapsed`` and
``facts_attributable.attributed_uncollapsed`` (plus ``values_matching_uncollapsed``). The
PUBLISHED numbers are the collapsed comparison (plan §2.5 rule 7); the companions are never the
headline. The rule is text-only: it cannot
rescue lost structure, and the span-stripped known-worse case still scores 0/3 merges, 0/4
column semantics and 0/8 facts (by test), while the AS-RENDERED correct transcription scores
3/3, 17/17, 4/4 and 8/8.

Neither reading carries a bound, a threshold or a ``km.strata_gates`` row, and neither emits a
verdict token — a diagnostic is not a gate (D-IMPL-278 decision 1). A unit test greps for it.
"""

from __future__ import annotations

import argparse
import datetime
import json
import sys
import unicodedata
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from ocr_bakeoff import collapse_by_unit

REPO_ROOT = Path(__file__).resolve().parents[3]
P4A_PAGES = REPO_ROOT / "eval" / "packs" / "ocr-bakeoff" / "p4a-pages.jsonl"
P4B_REFERENCE = REPO_ROOT / "eval" / "packs" / "ocr-bakeoff" / "p4b" / "reference-cells.json"

#: §2.4's fixed precedence — the GATED leg's emission wins. Fixed BEFORE the numbers so the
#: reading cannot be chosen after them; vacuous by construction and kept only as a guard.
PRECEDENCE: tuple[str, ...] = ("rep-p3-ru", "rep-p2-light", "rep-p3-en", "full-p2-rest")

VACUITY_NOTE = (
    "§2.4's precedence is VACUOUS by construction — the packs partition P2 from P3 and the "
    "tiers partition the rep sets, so no page can be emitted by two step-3 legs. It is kept as "
    "a guard and `pages_doubly_covered` is COMPUTED, never asserted."
)
TA_NOTE = (
    "REPORT-ONLY incidence and the structural fact only (§2.4): the PREREG records that zero of "
    "the 14 P4a pages carry a parsable GFM table in their silver, because the silver is "
    "line-free and pipe-free — so there is no silver-side table to score against."
)
P4B_NOTE = (
    "REPORT-ONLY, trust label `synthetic`, NEVER pooled with P4a (§2.5). The object compared is "
    "the PRE-CONVERSION table HTML in the checkpointed dots layout JSON; production discards it "
    "(`transcribe_page`'s dots return in src/km/ingest/ocr.py yields the converted markdown only). "
    "A routing change does not "
    "fix C2 and this reading is not a reason for one (PREREG §10)."
)


# ----------------------------------------------------------------- run / layout loading


def _strip_json_fence(raw: str) -> str:
    """The SAME fence stripper production uses — a fenced body reads 0 `Table` elements."""
    from km.ingest.ocr import _strip_json_fence as strip

    return strip(raw)


def load_run(run_dir: Path) -> list[dict]:
    """The page rows of one run root's ``raw.jsonl`` (last row per unit id)."""
    path = Path(run_dir) / "raw.jsonl"
    rows = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    pages = [r for r in rows if r.get("kind") is None and r.get("page_id")]
    latest, _superseded = collapse_by_unit(pages)
    return latest


def load_page_ids(path: Path) -> list[str]:
    """Page ids of a committed page-set jsonl (its ``_header`` row is skipped)."""
    out: list[str] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("_header") or not row.get("page_id"):
            continue
        out.append(str(row["page_id"]))
    return out


def parse_layout(raw: Any) -> list[dict] | None:
    """The checkpointed dots layout JSON as a list of elements, or ``None``."""
    if not raw or not isinstance(raw, str):
        return None
    try:
        elements = json.loads(_strip_json_fence(raw))
    except Exception:  # noqa: BLE001 - an unparsable body is a counted shape, not a crash
        return None
    if not isinstance(elements, list):
        return None
    return [el for el in elements if isinstance(el, dict)]


def table_elements(elements: list[dict]) -> list[dict]:
    return [el for el in elements if el.get("category") == "Table"]


def is_spanning(element: dict) -> bool:
    text = str(element.get("text") or "").lower()
    return "colspan=" in text or "rowspan=" in text


# ------------------------------------------------------------------------------- T-a


def _leg_of(row: dict, fallback: str) -> str:
    """The leg a row is attributed to: the highest-precedence §2.4 name in the row's ``sets``.

    FALLBACK, stated because it is order-dependent (round-1 NOTE 7): a row whose ``sets`` carry
    NO §2.4 name — an E2-style pilot union over ``set-k``/``set-t``/``set-f``, never a step-3
    leg — is attributed to ``sets[0]``, i.e. the order the driver wrote. The TOTALS are
    unaffected (each page is counted once either way); only a ``by_leg`` split on such a union
    is order-dependent, and it must not be read as an attribution.
    """
    sets = [str(s) for s in (row.get("sets") or []) if s]
    for name in PRECEDENCE:
        if name in sets:
            return name
    return sets[0] if sets else fallback


def _precedence_rank(leg: str) -> int:
    return PRECEDENCE.index(leg) if leg in PRECEDENCE else len(PRECEDENCE)


def ta_reading(run_dirs: list[Path], page_ids: list[str]) -> dict:
    """§2.4's T-a reading over ``page_ids``, attributed leg by leg."""
    candidates: dict[str, list[tuple[int, str, dict]]] = {pid: [] for pid in page_ids}
    for run_dir in run_dirs:
        run_dir = Path(run_dir)
        fallback = run_dir.name
        for row in load_run(run_dir):
            pid = str(row["page_id"])
            if pid not in candidates:
                continue
            leg = _leg_of(row, fallback)
            candidates[pid].append((_precedence_rank(leg), leg, row))

    total = spanning = 0
    by_leg: dict[str, dict] = {}
    attribution: dict[str, dict] = {}
    missing: list[str] = []
    doubly: list[str] = []
    no_layout: list[str] = []
    for pid in page_ids:
        found = candidates[pid]
        if not found:
            missing.append(pid)
            continue
        if len({leg for _rank, leg, _row in found}) > 1:
            doubly.append(pid)
        _rank, leg, row = min(found, key=lambda c: c[0])
        parsed = parse_layout(row.get("dots_layout_json"))
        layout_parsed = parsed is not None
        if not layout_parsed:
            no_layout.append(pid)
        elements = parsed or []
        tabs = table_elements(elements)
        n_span = sum(1 for el in tabs if is_spanning(el))
        total += len(tabs)
        spanning += n_span
        bucket = by_leg.setdefault(
            leg, {"pages": 0, "table_elements": 0, "table_elements_spanning": 0}
        )
        bucket["pages"] += 1
        bucket["table_elements"] += len(tabs)
        bucket["table_elements_spanning"] += n_span
        attribution[pid] = {
            "leg": leg,
            "table_elements": len(tabs),
            "table_elements_spanning": n_span,
            "layout_parsed": layout_parsed,
            "candidate_legs": sorted({lg for _r, lg, _row in found}),
        }
    return {
        "reading": "t-a",
        "report_only": True,
        "pages_requested": len(page_ids),
        "pages_read": len(page_ids) - len(missing),
        "pages_missing": missing,
        "pages_without_a_parsed_layout": no_layout,
        "pages_doubly_covered": doubly,
        "table_elements": total,
        "table_elements_spanning": spanning,
        "by_leg": by_leg,
        "attribution": attribution,
        "precedence": list(PRECEDENCE),
        "precedence_note": VACUITY_NOTE,
        "note": TA_NOTE,
    }


# -------------------------------------------------------------------------- HTML grid


@dataclass
class Cell:
    row: int
    col: int
    rowspan: int
    colspan: int
    text: str

    def covers(self, row: int, col: int) -> bool:
        return (
            self.row <= row < self.row + self.rowspan and self.col <= col < self.col + self.colspan
        )


@dataclass
class Grid:
    rows: int = 0
    cols: int = 0
    cells: list[Cell] = field(default_factory=list)
    #: further ``<table>``s found in the SAME fragment — counted, never concatenated (MINOR 5).
    extra_tables: int = 0

    def anchor_at(self, row: int, col: int) -> Cell | None:
        """The cell whose rectangle covers ``(row, col)`` — a covered coordinate resolves to
        its anchor, never to a cell of its own."""
        for cell in self.cells:
            if cell.covers(row, col):
                return cell
        return None

    def cell_at(self, row: int, col: int) -> Cell | None:
        """The cell ANCHORED at ``(row, col)`` exactly."""
        for cell in self.cells:
            if cell.row == row and cell.col == col:
                return cell
        return None

    @property
    def n_cells(self) -> int:
        return len(self.cells)


def _span(value: Any) -> int:
    try:
        n = int(str(value))
    except (TypeError, ValueError):
        return 1
    return n if n > 0 else 1


class _TableParser(HTMLParser):
    """The FIRST ``<table>`` of a fragment, as anchored cells with their spans.

    Two behaviours are load-bearing and pinned by test (round-1 MINOR 5, MAJOR 1 (i)):

    * parsing STOPS at the first ``</table>``; any further ``<table>`` in the same element's
      text is COUNTED (``extra_tables``) and never concatenated row-wise into this grid —
      concatenation is what §2.5 rule 6 forbids;
    * ``<br>`` is one SPACE, never dropped. The P4b page wraps ``differential pressure`` and
      renders its merged header label on two lines, so dropping the separator would read
      ``differentialpressure`` / ``Supply airSupply air`` and miss a CORRECT transcription.

    ⚠ LATENT, disclosed not fixed (round-2 NOTE 2): a ``<table>`` NESTED inside a ``<td>`` is
    counted as an extra table but its inner ``</table>`` closes the OUTER one, so the outer
    table's remaining rows are dropped — dots emits one flat table per ``Table`` element, so no
    step-3 input has this shape; ``extra_tables`` is the signal that one did.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cells: list[Cell] = []
        self.extra_tables = 0
        self._occupied: set[tuple[int, int]] = set()
        self._row = -1
        self._next_col = 0
        self._open: Cell | None = None
        self._depth = 0
        self._closed = False

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br":
            self.handle_data(" ")
            return
        self.handle_starttag(tag, attrs)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br":
            self.handle_data(" ")
            return
        if tag == "table":
            if self._closed or self._depth:
                self.extra_tables += 1
                return
            self._depth += 1
            return
        if self._closed:
            return
        if tag == "tr":
            self._close_cell()
            self._row += 1
            self._next_col = 0
            return
        if tag in ("td", "th"):
            self._close_cell()
            if self._row < 0:  # a cell outside any <tr>
                self._row = 0
            attrd = {k.lower(): v for k, v in attrs}
            colspan = _span(attrd.get("colspan"))
            rowspan = _span(attrd.get("rowspan"))
            col = self._next_col
            while any((self._row, col + i) in self._occupied for i in range(colspan)):
                col += 1
            self._open = Cell(self._row, col, rowspan, colspan, "")
            for dr in range(rowspan):
                for dc in range(colspan):
                    self._occupied.add((self._row + dr, col + dc))
            self._next_col = col + colspan

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th"):
            self._close_cell()
        elif tag == "table" and not self._closed and self._depth:
            self._close_cell()
            self._closed = True

    def handle_data(self, data: str) -> None:
        if self._open is not None and not (self._closed and data.strip()):
            self._open.text += data

    def _close_cell(self) -> None:
        if self._open is not None:
            self.cells.append(self._open)
            self._open = None


def html_to_grid(html: str) -> Grid:
    """Parse a table HTML fragment into a grid honouring ``colspan`` and ``rowspan``.

    Row and column indices are 0-BASED and taken from the emitted order (§2.5 rule 5). Only the
    FIRST ``<table>`` is parsed; further tables in the same fragment are counted in
    ``Grid.extra_tables`` (round-1 MINOR 5).
    """
    parser = _TableParser()
    parser.feed(html or "")
    parser.close()
    parser._close_cell()
    cells = [Cell(c.row, c.col, c.rowspan, c.colspan, normalise_text(c.text)) for c in parser.cells]
    rows = max((c.row + c.rowspan for c in cells), default=0)
    cols = max((c.col + c.colspan for c in cells), default=0)
    return Grid(rows=rows, cols=cols, cells=cells, extra_tables=parser.extra_tables)


def normalise_text(text: str) -> str:
    """§2.5 rule 4 — Unicode NFC, whitespace runs collapsed, ends stripped, case PRESERVED.

    Nothing else: no unit canonicalisation, no number rewriting.
    """
    return " ".join(unicodedata.normalize("NFC", str(text or "")).split())


def collapse_repeated_label(text: str) -> str:
    """THE label-collapse rule, pre-registered here and applied UNIFORMLY (round-1 MAJOR 1).

    A cell whose normalised text is ONE token sequence repeated k >= 2 times collapses to a
    single copy of that sequence; anything else is returned unchanged. The shortest repeating
    period wins, so ``"Supply air Supply air"`` -> ``"Supply air"`` and
    ``"a a a a"`` -> ``"a"``.

    WHY it exists: python-docx ``merge()`` CONCATENATES the merged cells' paragraphs, so the
    P4b page RENDERS its merged leg label twice and a CORRECT dots transcription reads
    ``<td colspan="2">Supply air Supply air</td>``, never the declared ``text``. The pack says
    so itself (``reference-cells.json`` `text_comparison`: "collapse the repeated leg label
    before any text comparison"). The rule is applied identically to rule 1 (merge text), rule 2
    (cell text), rule 3 (the header carrying a leg label) and the facts reading, so no reading
    can be chosen per key after the numbers; every emitted cell carries BOTH its raw and its
    collapsed text, and each reading carries its uncollapsed companion count.

    It is TEXT ONLY: it never alters a span, a coordinate or a shape, and it cannot rescue a
    table whose structure is gone (the span-stripped known-worse case still scores 0/3 merges,
    0/4 column semantics and 0/8 facts, by test).

    It is also WIDER than the leg label and deliberately so — any whole repeat collapses, on the
    EMITTED side too, so a doubled BODY value (``410 Pa 410 Pa``) reads as a match. Each of the
    four readings therefore emits an aggregate uncollapsed companion and each row its raw text,
    so an over-acceptance is visible rather than silent (round-2 MINOR 1). It is exact on case
    and punctuation: ``Supply air supply air`` and ``Supply air / Supply air`` do NOT collapse —
    stricter, not looser, and the raw text is emitted beside the reading either way.
    """
    tokens = normalise_text(text).split()
    n = len(tokens)
    if n < 2:
        return " ".join(tokens)
    for period in range(1, n // 2 + 1):
        if n % period:
            continue
        if all(tokens[i] == tokens[i % period] for i in range(n)):
            return " ".join(tokens[:period])
    return " ".join(tokens)


def _text_match(emitted: str | None, declared: str) -> bool:
    """The ONE text comparison of §2.5, with the label-collapse rule applied to both sides."""
    if emitted is None:
        return False
    return collapse_repeated_label(emitted) == collapse_repeated_label(declared)


# ------------------------------------------------------------------------------- P4b


def _bbox_area(element: dict) -> float:
    """The layout element's own bbox area (§2.5 rule 6's "largest"); 0.0 when it carries none."""
    box = element.get("bbox")
    if not isinstance(box, list) or len(box) != 4:
        return 0.0
    try:
        x0, y0, x1, y1 = (float(v) for v in box)
    except (TypeError, ValueError):
        return 0.0
    return abs(x1 - x0) * abs(y1 - y0)


def _declared_merges(reference: dict) -> list[dict]:
    return list(reference.get("merges") or [])


def _anchor_cells(reference: dict) -> list[dict]:
    """The cells that exist ON THE PAGE — a `covered_by` cell has no independent existence."""
    return [c for c in reference["grid"]["cells"] if not c.get("covered_by")]


def score_p4b(elements: list[dict], reference: dict) -> dict:
    """§2.5's six rules over the checkpointed layout elements of the P4b page."""
    tabs = table_elements(elements)
    grids = [(html_to_grid(str(el.get("text") or "")), el) for el in tabs]
    ref_rows = int(reference["grid"]["rows"])
    ref_cols = int(reference["grid"]["cols"])
    merges = _declared_merges(reference)
    anchors = _anchor_cells(reference)
    semantics = list(reference.get("column_semantics") or [])
    facts = list(reference.get("facts") or [])

    reading: dict[str, Any] = {
        "reading": "p4b",
        "report_only": True,
        "void": False,
        "trust_label": str(reference.get("trust_label") or "synthetic"),
        "pooled_with_p4a": False,
        "table_elements": len(tabs),
        "note": P4B_NOTE,
        "reference_shape": {"rows": ref_rows, "cols": ref_cols},
    }

    if not grids:
        # Rule 6, branch one: no `Table` element — a READING, never a VOID.
        reading.update(
            {
                "shape": None,
                "shape_note": "no Table element in the checkpointed layout JSON",
                "shape_matches_reference": False,
                "merges": {
                    "declared": len(merges),
                    "recovered": 0,
                    "recovered_structure_only": 0,
                    "recovered_uncollapsed_text": 0,
                    "recovered_accepting_rendered_text": 0,
                    "detail": [],
                },
                "merge_recall": 0.0,
                "cells": {"on_the_page": len(anchors), "matched": 0, "matched_uncollapsed": 0},
                "cell_match": 0.0,
                "column_semantics": {
                    "of": len(semantics),
                    "attributed": 0,
                    "attributed_uncollapsed": 0,
                    "attributed_by_text_alone": 0,
                    "detail": [],
                },
                "facts_attributable": {
                    "of": len(facts),
                    "attributed": 0,
                    "attributed_uncollapsed": 0,
                    "values_matching_uncollapsed": 0,
                },
                "other_tables": [],
            }
        )
        return reading

    # Rule 6, branch two: the LARGEST by area is scored, the others reported beside it — never
    # concatenated, never chosen by score. "Area" is the layout element's own BBOX area (round-1
    # MINOR 4), with the grid's rows x cols as the tiebreak when a bbox is absent or equal.
    grids.sort(key=lambda g: (_bbox_area(g[1]), g[0].rows * g[0].cols, g[0].n_cells), reverse=True)
    grid = grids[0][0]
    reading["scored_table_bbox_area"] = _bbox_area(grids[0][1])
    reading["other_tables"] = [
        {
            "rows": g.rows,
            "cols": g.cols,
            "cells": g.n_cells,
            "bbox_area": _bbox_area(el),
        }
        for g, el in grids[1:]
    ]
    extra = sum(g.extra_tables for g, _el in grids)
    if extra:
        reading["extra_tables_inside_an_element"] = extra
    reading["shape"] = {"rows": grid.rows, "cols": grid.cols}
    reading["shape_matches_reference"] = (grid.rows, grid.cols) == (ref_rows, ref_cols)
    if not reading["shape_matches_reference"]:
        reading["shape_note"] = (
            f"emitted {grid.rows}x{grid.cols} against the reference's {ref_rows}x{ref_cols}; "
            "every merge the emitted grid does not carry is counted missed, never re-aligned "
            "(§2.5 rule 5)"
        )

    # Rule 1 — merge recall.
    merge_detail = []
    recovered = 0
    for merge in merges:
        row, col = int(merge["anchor_row"]), int(merge["anchor_col"])
        cell = grid.cell_at(row, col)
        want_text = normalise_text(str(merge.get("text") or ""))
        rendered = normalise_text(str(merge.get("rendered_text") or ""))
        structure_ok = (
            cell is not None
            and cell.rowspan == int(merge["rowspan"])
            and cell.colspan == int(merge["colspan"])
        )
        text_ok = _text_match(None if cell is None else cell.text, want_text)
        text_ok_uncollapsed = cell is not None and cell.text == want_text
        text_ok_rendered = cell is not None and cell.text in (want_text, rendered)
        ok = bool(structure_ok and text_ok)
        recovered += int(ok)
        merge_detail.append(
            {
                "anchor": [row, col],
                "rowspan": int(merge["rowspan"]),
                "colspan": int(merge["colspan"]),
                "emitted": (
                    None
                    if cell is None
                    else {
                        "rowspan": cell.rowspan,
                        "colspan": cell.colspan,
                        "text_raw": cell.text,
                        "text_collapsed": collapse_repeated_label(cell.text),
                    }
                ),
                "structure_recovered": structure_ok,
                "text_matches_declared": text_ok,
                "text_matches_declared_uncollapsed": text_ok_uncollapsed,
                "text_matches_declared_or_rendered": text_ok_rendered,
                "recovered": ok,
            }
        )
    reading["merges"] = {
        "declared": len(merges),
        "recovered": recovered,
        "recovered_structure_only": sum(1 for d in merge_detail if d["structure_recovered"]),
        "recovered_uncollapsed_text": sum(
            1
            for d in merge_detail
            if d["structure_recovered"] and d["text_matches_declared_uncollapsed"]
        ),
        "recovered_accepting_rendered_text": sum(
            1
            for d in merge_detail
            if d["structure_recovered"] and d["text_matches_declared_or_rendered"]
        ),
        "detail": merge_detail,
        "text_rule_note": (
            "rule 1 compares the emitted anchor text against the DECLARED `text` under the ONE "
            "label-collapse rule of `collapse_repeated_label` (the pack's own `text_comparison` "
            "instruction: the page RENDERS the merged label twice, so an uncollapsed comparison "
            "scores a CORRECT transcription as a miss). `recovered_uncollapsed_text` is the "
            "strict-string companion, reported beside it."
        ),
    }
    reading["merge_recall"] = (recovered / len(merges)) if merges else None

    # Rule 2 — on-page cell match, keyed by (row, col) after the declared coverage is applied.
    matched = 0
    cell_detail = []
    for ref_cell in anchors:
        row, col = int(ref_cell["row"]), int(ref_cell["col"])
        cell = grid.cell_at(row, col)
        want = normalise_text(str(ref_cell.get("text") or ""))
        got = cell.text if cell is not None else None
        ok = _text_match(got, want)
        matched += int(ok)
        cell_detail.append(
            {
                "cell": [row, col],
                "expected": want,
                "emitted_raw": got,
                "emitted_collapsed": None if got is None else collapse_repeated_label(got),
                "matched": ok,
                "matched_uncollapsed": got == want,
            }
        )
    reading["cells"] = {
        "on_the_page": len(anchors),
        "matched": matched,
        "matched_uncollapsed": sum(1 for d in cell_detail if d["matched_uncollapsed"]),
        "detail": cell_detail,
    }
    reading["cell_match"] = (matched / len(anchors)) if anchors else None

    # Rule 3 — column semantics, from the emitted STRUCTURE alone.
    declared_cover: dict[int, set[int]] = {}
    for merge in merges:
        cols = {int(merge["anchor_col"]) + i for i in range(int(merge["colspan"]))}
        for c in cols:
            declared_cover[c] = cols
    sem_detail = []
    attributed = 0
    attributed_uncollapsed = 0
    by_text = 0
    for entry in semantics:
        col = int(entry["col"])
        label = normalise_text(str(entry.get("leg_label") or ""))
        cell = grid.anchor_at(0, col)
        emitted_cols = set(range(cell.col, cell.col + cell.colspan)) if cell is not None else set()
        text_ok = _text_match(None if cell is None else cell.text, label)
        text_ok_uncollapsed = cell is not None and cell.text == label
        structure_ok = bool(text_ok and emitted_cols == declared_cover.get(col, {col}))
        structure_ok_uncollapsed = bool(
            text_ok_uncollapsed and emitted_cols == declared_cover.get(col, {col})
        )
        attributed += int(structure_ok)
        attributed_uncollapsed += int(structure_ok_uncollapsed)
        by_text += int(text_ok)
        sem_detail.append(
            {
                "col": col,
                "leg": entry.get("leg"),
                "leg_label": label,
                "emitted_header_raw": None if cell is None else cell.text,
                "emitted_header_collapsed": (
                    None if cell is None else collapse_repeated_label(cell.text)
                ),
                "emitted_header_cols": sorted(emitted_cols),
                "declared_header_cols": sorted(declared_cover.get(col, {col})),
                "attributed": structure_ok,
                "attributed_uncollapsed": structure_ok_uncollapsed,
                "attributed_by_text_alone": text_ok,
            }
        )
    reading["column_semantics"] = {
        "of": len(semantics),
        "attributed": attributed,
        "attributed_uncollapsed": attributed_uncollapsed,
        "attributed_by_text_alone": by_text,
        "detail": sem_detail,
        "rule_note": (
            "§2.5 rule 3 asks whether a column can be attributed to its declared leg from the "
            "EMITTED STRUCTURE alone: the header covering the column must carry the leg label "
            "AND span exactly the declared pair of columns. `attributed_by_text_alone` is the "
            "weaker text-only reading, reported beside it — a flattened table that repeats the "
            "label is text-attributable while the structure that governs the pair is gone."
        ),
    }

    # The 8 facts of the PDF variant — the P4b share of the 0/24 baseline being re-asked.
    attributable = {d["col"]: d["attributed"] for d in sem_detail}
    attributable_uncollapsed = {d["col"]: d["attributed_uncollapsed"] for d in sem_detail}
    fact_detail = []
    n_facts = 0
    n_facts_uncollapsed = 0
    n_values_uncollapsed = 0
    for fact in facts:
        cell_ref = fact.get("declared_cell") or {}
        row, col = int(cell_ref.get("row", -1)), int(cell_ref.get("col", -1))
        cell = grid.cell_at(row, col)
        want_value = normalise_text(str(fact.get("value_raw")))
        emitted_raw = cell.text if cell is not None else None
        value_ok = _text_match(emitted_raw, want_value)
        value_ok_uncollapsed = emitted_raw == want_value
        ok = bool(value_ok and attributable.get(col, False))
        ok_uncollapsed = bool(value_ok_uncollapsed and attributable_uncollapsed.get(col, False))
        n_facts += int(ok)
        n_facts_uncollapsed += int(ok_uncollapsed)
        n_values_uncollapsed += int(value_ok_uncollapsed)
        fact_detail.append(
            {
                "fact_id": fact.get("fact_id"),
                "declared_cell": [row, col],
                "value_expected": want_value,
                "value_emitted_raw": emitted_raw,
                "value_emitted_collapsed": (
                    None if emitted_raw is None else collapse_repeated_label(emitted_raw)
                ),
                "value_matches": value_ok,
                "value_matches_uncollapsed": value_ok_uncollapsed,
                "column_attributed": bool(attributable.get(col, False)),
                "attributable": ok,
                "attributable_uncollapsed": ok_uncollapsed,
            }
        )
    reading["facts_attributable"] = {
        "of": len(facts),
        "attributed": n_facts,
        "attributed_uncollapsed": n_facts_uncollapsed,
        "values_matching_uncollapsed": n_values_uncollapsed,
        "detail": fact_detail,
        "baseline_being_re_asked": reference.get("baseline_being_re_asked"),
        "denominator_note": (
            "the pack carries the 8 facts of the PDF variant; the 0/24 baseline is 8 facts x 3 "
            "formats (reference-cells.json `baseline_being_re_asked`), so 24 is not a "
            "denominator this pack can carry."
        ),
    }
    return reading


# -------------------------------------------------------------------------------- CLI


def _stamp() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")


def _run_ta(args: argparse.Namespace) -> int:
    pages_path = Path(args.pages) if args.pages else P4A_PAGES
    page_ids = load_page_ids(pages_path)
    reading = ta_reading([Path(r) for r in args.run], page_ids)
    doc = {
        "kind": "ocr-bakeoff-tables",
        "reading": "t-a",
        "report_only": True,
        "generated_utc": _stamp(),
        "pages_path": str(pages_path),
        "runs": [str(r) for r in args.run],
        "ta": reading,
    }
    return _emit(doc, args.out)


def _run_p4b(args: argparse.Namespace) -> int:
    reference = json.loads(Path(args.reference or P4B_REFERENCE).read_text(encoding="utf-8"))
    elements: list[dict] = []
    page_row: dict | None = None
    for run_dir in args.run:
        for row in load_run(Path(run_dir)):
            if str(row.get("page_id")) == str(args.page_id):
                page_row = row
                break
        if page_row is not None:
            break
    if page_row is None:
        print(f"page {args.page_id} is in none of the given run roots", file=sys.stderr)
        return 2
    parsed = parse_layout(page_row.get("dots_layout_json"))
    layout_parsed = parsed is not None
    elements = parsed or []
    reading = score_p4b(elements, reference)
    reading["layout_parsed"] = layout_parsed
    doc = {
        "kind": "ocr-bakeoff-tables",
        "reading": "p4b",
        "report_only": True,
        "generated_utc": _stamp(),
        "page_id": str(args.page_id),
        "reference": str(args.reference or P4B_REFERENCE),
        "runs": [str(r) for r in args.run],
        "p4b": reading,
    }
    return _emit(doc, args.out)


def _emit(doc: dict, out: str | None) -> int:
    text = json.dumps(doc, ensure_ascii=False, indent=1)
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(text + "\n", encoding="utf-8")
        print(f"wrote {out}")
    else:
        print(text)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ocr_bakeoff.tables", description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)

    ta = sub.add_parser("ta", help="the P4a incidence reading (§2.4)")
    ta.add_argument("--run", action="append", default=[], required=True)
    ta.add_argument("--pages", default=None, help=f"default: {P4A_PAGES}")
    ta.add_argument("--out", default=None)
    ta.set_defaults(func=_run_ta)

    p4b = sub.add_parser("p4b", help="the P4b span-aware comparison (§2.5)")
    p4b.add_argument("--run", action="append", default=[], required=True)
    p4b.add_argument("--page-id", required=True)
    p4b.add_argument("--reference", default=None, help=f"default: {P4B_REFERENCE}")
    p4b.add_argument("--out", default=None)
    p4b.set_defaults(func=_run_p4b)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
