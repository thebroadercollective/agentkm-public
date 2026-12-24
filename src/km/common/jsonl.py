"""The shared JSONL reader (OI-740, D-IMPL-351: a JSONL reader splits on "\\n" only).

``str.splitlines()`` also splits on U+0085 (NEL), U+2028 and U+2029 (and \\x0b, \\x0c, \\x1c-\\x1e). ``json.dumps``
escapes every control character below U+0020, but with ``ensure_ascii=False`` it writes U+0085 / U+2028 / U+2029
RAW inside a string value, so a ``splitlines()`` reader cuts one JSONL row in two and ``json.loads`` raises
"Unterminated string" (the STORE-W re-pool S5 STOPs, session 136). A JSONL row ends at "\\n" and nowhere else.

``jsonl_lines`` keeps PHYSICAL lines (blank ones included) so a caller can report 1-based line numbers;
``read_jsonl`` is the common case — parse every non-blank line. A trailing "\\r" is dropped from each line (a CRLF
file reads the same as an LF one, as it did under ``splitlines()``).

``append_jsonl_lines`` is the shared APPEND side (OI-1006, from OI-903's fix d36ac26ad): before appending it ends a
torn tail (a non-empty file whose last byte is not LF: ENOSPC, or a kill between the write and the flush) with LF, so
the torn row stays ONE malformed line and never swallows the first row appended after it. It never repairs or drops
the torn row; a reader that refuses a malformed line still refuses it (loud, not silent).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

__all__ = ["append_jsonl_lines", "ends_mid_row", "iter_jsonl", "jsonl_lines", "read_jsonl"]


def jsonl_lines(text: str) -> list[str]:
    """Split JSONL ``text`` into physical lines on "\\n" only; a final newline does not add an empty line."""
    if not text:
        return []
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    return [ln[:-1] if ln.endswith("\r") else ln for ln in lines]


def iter_jsonl(path: str | Path, *, encoding: str = "utf-8") -> Iterator[Any]:
    """Yield ``json.loads`` of every non-blank line of the file at ``path``."""
    for line in jsonl_lines(Path(path).read_text(encoding=encoding)):
        if line.strip():
            yield json.loads(line)


def read_jsonl(path: str | Path, *, encoding: str = "utf-8") -> list[Any]:
    """Every non-blank line of the file at ``path``, parsed (a malformed line raises ``json.JSONDecodeError``)."""
    return list(iter_jsonl(path, encoding=encoding))


def ends_mid_row(path: str | Path) -> bool:
    """True when ``path`` is non-empty and its last byte is not LF — the tail of a torn append (OI-903). A missing
    file is not torn."""
    try:
        with Path(path).open("rb") as fh:
            if fh.seek(0, 2) == 0:
                return False
            fh.seek(-1, 2)
            return fh.read(1) != b"\n"
    except FileNotFoundError:
        return False


def append_jsonl_lines(path: str | Path, lines: Iterable[str], *, encoding: str = "utf-8") -> int:
    """Append each already-serialised row of ``lines`` + LF to ``path`` and flush; returns the count written.

    OI-1006: a torn tail is ended with LF first (see the module docstring). Writing nothing (no lines) never touches
    the file. A line must not itself contain LF (one row per line); that is refused before anything is written."""
    rows = list(lines)
    if not rows:
        return 0
    for row in rows:
        if "\n" in row:
            raise ValueError("append_jsonl_lines: a row contains LF (one JSON row per line)")
    torn = ends_mid_row(path)
    with Path(path).open("a", encoding=encoding) as fh:
        if torn:
            fh.write("\n")
        for row in rows:
            fh.write(row + "\n")
        fh.flush()
    return len(rows)
