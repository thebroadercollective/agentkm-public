"""Single-stream OCR throughput helper (Wave 2, Task 5; design resolution #9).

Bake-off runs report pages/hour per candidate alongside quality metrics.
Throughput is measured single-stream (sequential, no concurrency) so numbers
are comparable across adapters regardless of batching behavior.
"""

from __future__ import annotations

from collections.abc import Callable
from time import perf_counter

__all__ = ["bench"]


def bench(thunks: list[Callable[[], object]]) -> dict:
    """Single-stream (sequential) timing of OCR calls.

    Each thunk performs one page transcription; they are run in order and
    timed with a monotonic clock. Returns ``{'pages': n, 'seconds': total,
    'per_page_seconds': total/n, 'pages_per_hour': n/total*3600}``.

    Raises ``ValueError`` on an empty list.
    """
    if not thunks:
        raise ValueError("bench requires at least one thunk")

    start = perf_counter()
    for thunk in thunks:
        thunk()
    total = perf_counter() - start

    n = len(thunks)
    if total == 0.0:
        per_page_seconds = 0.0
        pages_per_hour = float("inf")
    else:
        per_page_seconds = total / n
        pages_per_hour = n / total * 3600

    return {
        "pages": n,
        "seconds": total,
        "per_page_seconds": per_page_seconds,
        "pages_per_hour": pages_per_hour,
    }
