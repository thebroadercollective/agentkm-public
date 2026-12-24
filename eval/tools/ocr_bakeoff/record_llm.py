"""A transparent recorder around an ``LLMClient``'s ``ocr_page`` (W8-4 step 2b row 2).

Why a wrapper and not an instrumented copy of the OCR path: the arms must call the
PRODUCTION routing rule (``km.ingest.ocr.transcribe_page``), which is where
``[ocr].hybrid_enabled`` actually branches — "a bake-off of a reimplementation measures the
reimplementation" (PREREG-oi11 §2). The production path, though, DISCARDS the dots layout
JSON at ``transcribe_page``'s dots return (``src/km/ingest/ocr.py``, the
``dots_json_to_markdown`` site) and tells its caller nothing about how many calls it
made. So the observation point is the CLIENT: every ``ocr_page`` call is recorded here, and
the driver reads the arm's behaviour (one call or two, which alias, an escalation) off that
record rather than off ``ocr.py``'s internals.

Thread-safe by construction: the current page is THREAD-LOCAL (the driver fans pages out
over a ``width``-wide pool, OI-390) while the collected rows live under one lock.
``last_usage`` is likewise thread-local on ``LLMClient`` (``src/km/common/llm.py:511``), so
it is read on the SAME thread immediately after the call it belongs to.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

#: Rows recorded while no page context is open (there should be none; a call made outside
#: ``begin_page`` is still recorded rather than dropped).
UNBOUND_PAGE = "__unbound__"


class RecordingLLM:
    """Forwards every attribute to ``inner``; records every ``ocr_page`` call."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self._lock = threading.Lock()
        self._local = threading.local()
        self._pages: dict[str, list[dict]] = {}

    # --------------------------------------------------------------- transparency

    def __getattr__(self, name: str) -> Any:
        # Only reached when normal lookup fails, so ``ocr_page`` and the private
        # attributes above are never routed here. Guarded against recursion during
        # ``__init__`` (before ``_inner`` exists).
        try:
            inner = object.__getattribute__(self, "_inner")
        except AttributeError:  # pragma: no cover - construction-order guard
            raise AttributeError(name) from None
        return getattr(inner, name)

    @property
    def inner(self) -> Any:
        return self._inner

    # ------------------------------------------------------------- page scoping

    @contextmanager
    def begin_page(self, page_id: str) -> Iterator[None]:
        """Scope the calls made in this block to ``page_id`` on THIS thread."""
        previous = getattr(self._local, "page_id", None)
        self._local.page_id = page_id
        with self._lock:
            self._pages.setdefault(page_id, [])
        try:
            yield
        finally:
            self._local.page_id = previous

    def take(self, page_id: str) -> list[dict]:
        """The rows recorded for ``page_id``, removed from the recorder (in call order)."""
        with self._lock:
            return self._pages.pop(page_id, [])

    def _record(self, page_id: str, row: dict) -> None:
        with self._lock:
            rows = self._pages.setdefault(page_id, [])
            row["seq"] = len(rows) + 1
            rows.append(row)

    # ------------------------------------------------------------------ the call

    def ocr_page(self, image_path: Path, *, prompt: str, model: str = "km-ocr", **kwargs: Any):
        page_id = getattr(self._local, "page_id", None) or UNBOUND_PAGE
        started = time.monotonic()
        result = None
        error: str | None = None
        try:
            result = self._inner.ocr_page(image_path, prompt=prompt, model=model, **kwargs)
            return result
        except Exception as exc:  # recorded, then re-raised unchanged
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            wall_ms = (time.monotonic() - started) * 1000.0
            self._record(
                page_id,
                {
                    "alias": model,
                    "max_tokens": kwargs.get("max_tokens"),
                    "wall_ms": wall_ms,
                    # NOT read on an error row: ``_chat`` clears ``last_usage`` only on a parsed
                    # response, so after an exception the thread's block is the PREVIOUS call's
                    # (work review round 1, NOTE 4).
                    "completion_tokens": (None if error else _completion_tokens(self._inner)),
                    "raw_content": getattr(result, "markdown", None),
                    "conf": getattr(result, "conf", None),
                    "finish_reason": getattr(result, "finish_reason", None),
                    "stop_reason": getattr(result, "stop_reason", None),
                    "error": error,
                },
            )


def _completion_tokens(inner: Any) -> int | None:
    """``inner.last_usage['completion_tokens']`` for THIS thread's call, or None.

    ``LLMClient.last_usage`` is cleared whenever a response carries no usable ``usage``
    block, so a stale count is never attributed to a later call (``llm.py:511``).
    """
    try:
        usage = inner.last_usage
    except Exception:  # noqa: BLE001 - observability may never fail a page
        return None
    if not isinstance(usage, dict):
        return None
    value = usage.get("completion_tokens")
    return int(value) if isinstance(value, int | float) else None
