"""OI-1230: the names of the digit-map refusal's degraded region (a leaf: resolve and quarantine read it without loading
MuPDF). The check that asks for the region is ``km.ingest.pdf_digit_map``."""

from __future__ import annotations

from collections.abc import Iterable

#: ``km.doc_regions.quarantine_code`` of pages whose digits may be wrong and could not be repaired (status 'degraded').
REGION_CODE = "TEXT_LAYER_DIGIT_MAP"
#: The ``km.audit_log`` action written when such a region first appears.
REGION_AUDIT = "text_layer_digit_map_region"
#: The ``km.claims.advisory_reason`` element of a claim on such a page.
ADVISORY_REASON = "text_layer_digit_map"


def page_ranges(pages: Iterable[int]) -> list[tuple[int, int]]:
    """Page numbers as sorted inclusive runs (one ``km.doc_regions`` row each)."""
    runs: list[tuple[int, int]] = []
    for p in sorted(set(pages)):
        if runs and p == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], p)
        else:
            runs.append((p, p))
    return runs
