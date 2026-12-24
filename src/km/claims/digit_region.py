"""OI-1230: the ``text_layer_digit_map`` advisory reason at the mint.

A page that draws a font whose digit map is wrong and could not be repaired carries a DEGRADED ``TEXT_LAYER_DIGIT_MAP``
region (``km.ingest.pdf_digit_map``, written by the parse stage). Its text is kept, but a digit on it may not be the digit
printed, so every claim whose span touches such a page is minted advisory (REVIEW-DESIGN-OI1230-r0 M-2: the
ENCODING_RESIDUE pattern, page-scoped). A document without the region costs nothing here.

THE LIMIT: claims only. Relations, and identifiers harvested from such a page, keep the digits as the page reads them, as
the ENCODING_RESIDUE precedent does.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from km.claims.ocr_confidence import pages_of_span
from km.common.spanmap import SpanMap, read_spanmap
from km.ingest.digit_region import ADVISORY_REASON, REGION_CODE

__all__ = ["ADVISORY_REASON", "RECORD_KEY", "REGION_CODE", "apply_to_staged"]

#: The staged-record key :func:`apply_to_staged` sets and the mint reads (never persisted in a payload).
RECORD_KEY = "text_layer_digit_region"

#: ``[page_start, page_end]`` of one region row; a NULL bound is unbounded (OI-315: document scope).
Bounds = Sequence[int | None]


def _inside(page: int, regions: Sequence[Bounds]) -> bool:
    return any((lo is None or lo <= page) and (hi is None or page <= hi) for lo, hi in regions)


def apply_to_staged(
    staged: list[dict], regions: Sequence[Bounds], *, derived: Path, sha256: str
) -> int:
    """Flag every staged claim that touches a region's page; returns how many. A span no page claims (a gap, or a
    spanmap that is not there) is flagged too: an unplaced claim of such a document degrades, never passes."""
    if not regions or not staged:
        return 0
    try:
        spanmap: SpanMap | None = read_spanmap(Path(derived), sha256)
    except FileNotFoundError:
        spanmap = None
    n = 0
    for c in staged:
        pages = pages_of_span(spanmap, int(c["char_start"]), int(c["char_end"])) if spanmap else ()
        if not pages or any(_inside(p, regions) for p in pages):
            c[RECORD_KEY] = True
            n += 1
    return n
