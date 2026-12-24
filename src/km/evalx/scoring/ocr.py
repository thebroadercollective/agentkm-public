"""OCR suite scorer (Wave 1, Task 10).

Pure function over gold :class:`~km.evalx.goldset.OCRPage` items and predicted
transcripts keyed by gold item id. Metric contract (wave-1 plan, normative):

- ``cer`` = ``levenshtein(norm_ws(pred), norm_ws(gold)) / len(norm_ws(gold))``
  via ``rapidfuzz.distance.Levenshtein`` (gold transcripts are validated
  non-empty upstream; this module still fails loud rather than divide by zero).
- ``word_accuracy`` = ``max(0.0, 1 - word_distance / gold_word_count)``.
- ``table_cell_f1``: parse GFM pipe-tables from the prediction, POOL all cells
  on a page into one multiset (across tables — no table-pairing step), compare
  against the pooled gold ``TableGold.cells`` multiset, F1. A page with gold
  tables but no predicted table scores 0.0. The metric averages over pages
  that carry gold tables; strata (and suites) without any such page omit the
  key, with counts recorded in ``details``.

Missing prediction = scored as empty (never skipped). ``norm_ws`` collapses
whitespace runs.
"""

from __future__ import annotations

import re
from collections import Counter

from rapidfuzz.distance import Levenshtein

from km.evalx.goldset import OCRPage
from km.evalx.scoring import StratumResult, SuiteScores

__all__ = ["parse_gfm_tables", "score_ocr"]

# A GFM alignment (delimiter) cell: optional colons around one-or-more hyphens.
_ALIGNMENT_CELL_RE = re.compile(r"^:?-+:?$")
# Split on pipes not preceded by a backslash (GFM escaped pipe: ``\|``).
_UNESCAPED_PIPE_RE = re.compile(r"(?<!\\)\|")


def _norm_ws(s: str) -> str:
    """Collapse whitespace runs to single spaces and strip."""
    return " ".join(s.split())


def _split_row(line: str) -> list[str]:
    """Split one pipe-table row into normalized cells.

    Tolerant of leading/trailing pipes: one outer ``|`` on each side delimits
    the row rather than producing an empty cell. Escaped pipes (``\\|``) stay
    inside their cell and are unescaped.
    """
    cells = _UNESCAPED_PIPE_RE.split(line.strip())
    if cells and cells[0].strip() == "":
        cells = cells[1:]
    if cells and cells[-1].strip() == "":
        cells = cells[:-1]
    return [_norm_ws(c.replace("\\|", "|")) for c in cells]


def _is_alignment_row(cells: list[str]) -> bool:
    return bool(cells) and all(_ALIGNMENT_CELL_RE.fullmatch(c) for c in cells)


def parse_gfm_tables(text: str) -> list[list[list[str]]]:
    """Extract GFM pipe-tables from markdown text.

    A table is a maximal run of consecutive lines each containing a pipe;
    alignment rows (``| --- | :---: |`` …) are recognized and contribute no
    cells. Deliberately lenient — OCR output may drop outer pipes or mangle
    the delimiter row, and the pooled-multiset metric never needs the grid
    shape to be consistent.
    """
    tables: list[list[list[str]]] = []
    current: list[list[str]] = []
    for line in text.splitlines():
        if "|" in line:
            cells = _split_row(line)
            if cells and not _is_alignment_row(cells):
                current.append(cells)
        else:
            if current:
                tables.append(current)
                current = []
    if current:
        tables.append(current)
    return tables


def _pooled_cells(tables: list[list[list[str]]]) -> Counter[str]:
    """Pool all cells across all tables on a page into one multiset."""
    return Counter(cell for table in tables for row in table for cell in row)


def _multiset_f1(pred: Counter[str], gold: Counter[str]) -> float:
    matched = sum((pred & gold).values())
    n_pred = sum(pred.values())
    n_gold = sum(gold.values())
    if n_pred == 0 and n_gold == 0:
        return 1.0
    if matched == 0 or n_pred == 0 or n_gold == 0:
        return 0.0
    precision = matched / n_pred
    recall = matched / n_gold
    return 2 * precision * recall / (precision + recall)


def _score_page(page: OCRPage, pred: str) -> dict[str, float]:
    """Per-page metrics; ``table_cell_f1`` present only when gold has tables."""
    gold_norm = _norm_ws(page.transcript)
    if not gold_norm:
        raise ValueError(f"OCR gold page {page.id!r} has an empty transcript")
    pred_norm = _norm_ws(pred)

    metrics: dict[str, float] = {"cer": Levenshtein.distance(pred_norm, gold_norm) / len(gold_norm)}
    gold_words = gold_norm.split(" ")
    word_dist = Levenshtein.distance(pred_norm.split(" ") if pred_norm else [], gold_words)
    metrics["word_accuracy"] = max(0.0, 1.0 - word_dist / len(gold_words))

    if page.tables:
        gold_cells = Counter(
            _norm_ws(cell) for table in page.tables for row in table.cells for cell in row
        )
        pred_cells = _pooled_cells(parse_gfm_tables(pred))
        metrics["table_cell_f1"] = _multiset_f1(pred_cells, gold_cells)
    return metrics


def _aggregate(page_metrics: list[dict[str, float]]) -> tuple[dict[str, float], int]:
    """Mean cer/word_accuracy over all pages; table_cell_f1 over table pages.

    Returns the aggregate metrics and the number of gold-table pages (0 means
    ``table_cell_f1`` was omitted).
    """
    n = len(page_metrics)
    out = {
        "cer": sum(m["cer"] for m in page_metrics) / n,
        "word_accuracy": sum(m["word_accuracy"] for m in page_metrics) / n,
    }
    table_scores = [m["table_cell_f1"] for m in page_metrics if "table_cell_f1" in m]
    if table_scores:
        out["table_cell_f1"] = sum(table_scores) / len(table_scores)
    return out, len(table_scores)


def score_ocr(
    gold: list[OCRPage], preds: dict[str, str], *, failures: dict[str, str] | None = None
) -> SuiteScores:
    """Score predicted transcripts against gold OCR pages.

    ``preds`` is keyed by gold page id; a missing prediction is scored as an
    empty transcript (never skipped).

    ``failures`` (OI-487 lane Q2, E16): page id -> failure class recorded by a live adapter
    (``transport`` | ``parse``). The failed pages still score as the empty transcript they
    returned — the CER mean is unchanged, so closed readings stay comparable — and the counts are
    REPORTED as their own class (``ocr_page_failures_transport`` / ``ocr_page_failures_parse``),
    so a parse failure no longer hides inside a CER-1.0 page. Report-only: no bar reads them.
    """
    per_page: dict[str, dict[str, float]] = {}
    strata_order: list[str] = []
    by_stratum: dict[str, list[dict[str, float]]] = {}
    for page in gold:
        metrics = _score_page(page, preds.get(page.id, ""))
        per_page[page.id] = metrics
        if page.stratum not in by_stratum:
            strata_order.append(page.stratum)
            by_stratum[page.stratum] = []
        by_stratum[page.stratum].append(metrics)

    strata: list[StratumResult] = []
    for stratum in strata_order:
        pages = by_stratum[stratum]
        metrics, table_pages = _aggregate(pages)
        strata.append(
            StratumResult(
                stratum={"stratum": stratum},
                metrics=metrics,
                details={"pages": len(pages), "table_pages": table_pages},
            )
        )

    suite_metrics, _ = _aggregate(list(per_page.values())) if per_page else ({}, 0)
    if failures is not None:
        gold_ids = {page.id for page in gold}
        for cls in ("transport", "parse"):
            suite_metrics[f"ocr_page_failures_{cls}"] = float(
                sum(1 for pid, c in failures.items() if c == cls and pid in gold_ids)
            )
    return SuiteScores(suite="ocr", metrics=suite_metrics, strata=strata)
