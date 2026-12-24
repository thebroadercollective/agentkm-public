"""Row-group adjacency inference for oversized tables — ONE shared implementation.

The chunker splits an oversized table into contiguous row-group ``table`` chunks whose
groups 2+ lack the header row (span fidelity forbids repeating it in ``chunks.text`` —
``km.ingest.chunk``'s module note). Two model-facing stages want that header back on the
INPUT they send (never on the stored text, which stays the exact canonical slice):

* the embed stage (``km.ingest.embed.build_embed_inputs``, chunker review T11-R1), live;
* the dark ``[extraction].table_header_injection`` render seam (T4 leg, Deliverable B),
  which prefixes the header onto the RENDERED chunk body only.

Both consume :func:`plan_row_groups` here. There is deliberately no second copy of the
state machine: a divergence between the two would make an extraction A/B unattributable.

**A "run"** is a maximal sequence of seq-consecutive ``table`` chunks whose canonical spans
are separated by at most :data:`TABLE_RUN_MAX_GAP` == 1 char — exactly the single ``"\\n"``
that ``_table_spans`` excludes between the row groups of ONE table. A gap of 2 is the
DISTINCT-table signature (the GFM blank line between adjacent tables, and equally
``normalize.PAGE_SEPARATOR`` across a page break), so it must NOT join a run (review
T12-R1). ``visual`` chunks pass through WITHOUT breaking a run (their spans do not
interleave a table); every other kind clears the held header.

This module is intentionally dependency-free so both ``km.ingest`` and ``km.claims`` can
import it without importing each other.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import NamedTuple

#: Max canonical-span gap between row-group slices of ONE table. See the module docstring
#: (and ``km.ingest.embed``'s) before changing: 2 is the distinct-table signature.
TABLE_RUN_MAX_GAP = 1

#: A GFM pipe row -- the SAME pattern as ``km.ingest.mdstruct._PIPE_ROW_RE`` (a table block's every line
#: matches it), restated here so this module stays dependency-free.
_PIPE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")


def header_line(text: str) -> str:
    """The header row of a run-starting ``table`` chunk.

    OI-522 (``[chunk] bare_heading_merge``): the chunker may start a table's first row-group chunk at a
    pending ATX heading (``## Limits`` then the table), so the first LINE is no longer the header row.
    Only when the first line IS such a heading (``#`` after optional spaces) is the first PIPE-ROW line
    returned; every other chunk -- each one the chunker mints with the lever off starts at a pipe row --
    gets exactly ``text.split("\n", 1)[0]``, the pre-OI-522 reading byte for byte (an empty first line
    included: it stays falsy, the legacy new-holder behaviour). A heading-first chunk with no pipe line
    falls back to that first line too."""
    first = text.split("\n", 1)[0]
    if not first.lstrip(" ").startswith("#"):
        return first
    for line in text.split("\n"):
        if _PIPE_ROW_RE.match(line):
            return line
    return first


class RowGroupInput(NamedTuple):
    """The per-chunk slice the row-group inference needs, in seq order."""

    kind: str  # 'text' | 'table' | 'visual' | ...
    text: str
    char_start: int
    char_end: int


@dataclass(frozen=True)
class RowGroupSlot:
    """The inference's verdict for ONE input chunk (same index as the input)."""

    #: 1-based position of this chunk inside its table run; 0 for non-table chunks.
    group: int
    #: The run's header line to PREFIX onto this chunk's model-facing input, or None when
    #: nothing is prefixed (group 1, a non-table chunk, or a run whose header line is empty).
    header: str | None


def plan_row_groups(items: Sequence[RowGroupInput]) -> list[RowGroupSlot]:
    """Infer table row-group membership over ``items`` (SEQ ORDER — callers sort).

    Returns one :class:`RowGroupSlot` per input, positionally aligned. The state machine is
    the one embed shipped: a ``table`` chunk continues the current run iff the previous
    non-``visual`` chunk was also ``table`` and ``0 <= char_start - prev.char_end <=
    TABLE_RUN_MAX_GAP``; otherwise it starts a new run and its own first line becomes the
    held header. A held header that is EMPTY is falsy and therefore never prefixed — the
    next chunk re-enters the new-run branch and becomes the header holder itself (legacy
    behaviour, pinned by test).
    """
    out: list[RowGroupSlot] = []
    header: str | None = None
    prev: RowGroupInput | None = None
    group = 0
    for item in items:
        if item.kind == "visual":
            # a visual chunk never interleaves a table run (spans are contiguous), so it
            # neither resets the held header nor becomes `prev`; anything else does.
            out.append(RowGroupSlot(group=0, header=None))
            continue
        if item.kind == "table":
            same_run = (
                prev is not None
                and prev.kind == "table"
                and 0 <= item.char_start - prev.char_end <= TABLE_RUN_MAX_GAP
            )
            if same_run and header:
                group += 1
                out.append(RowGroupSlot(group=group, header=header))
            else:
                header = header_line(item.text)
                group = 1
                out.append(RowGroupSlot(group=group, header=None))
        else:
            header = None
            group = 0
            out.append(RowGroupSlot(group=0, header=None))
        prev = item
    return out
