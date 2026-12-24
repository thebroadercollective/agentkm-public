"""The ONE fence grammar of the canon side (owner ruling R-122-33; lane CODELABEL row CL-1, session 126).

Before this module the ingest side carried SIX recognisers for one concept — the labeller's
(``langdetect._FENCE_RE``: an opener at any indentation, a ``startswith`` closer), the chunker's
(``mdstruct._FENCE_OPEN_RE``: 0-3 spaces, a bare closer), the OCR page terminator's copy of the
chunker's, parse's union "marker line" test and the chunk delimiter trim (backticks only). Two of
them disagreed on 4 of the 828 stored canons (eval/reports/session-126/plans/codelabel/probes/
p02_census_km.out): an mkdocs fence indented 4 spaces under an admonition or a tab was CODE to the
labeller and a PARAGRAPH to the chunker, and a closer-shaped line carrying an info string split one
fence in two for the labeller only. Every consumer now reads this module.

The grammar (pinned by ``tests/unit/ingest/test_fences.py::test_every_fence_scanner_agrees``):

* **Opener** — any indentation of spaces/tabs (R-122-33: the mkdocs 4-space-indented fences under
  admonitions/tabs count as CODE), then >= 3 backticks whose info string carries no backtick, or
  >= 3 tildes with any info string.
* **Closer** — CommonMark's: the opener's character, at least as long, NOTHING after it but
  whitespace (no info string), at any indentation. A ``startswith`` closer is what ran one stored
  document's last fence to the end of the text (zhl0 ZHL0-6 cause 1) and what let the middle line of
  an info-carrying "closer" vote as prose.
* **Unclosed** — the fence runs to the end of the text; its span ends at the last NON-blank line
  (spans never include a trailing newline). A CHOICE among three variants that existed (CL-1 branch
  review MINOR-2): the old labeller ended at the last non-blank line (taken), the old chunker at the
  LAST line (a trailing blank included), and plan 3.1's sentence said "to end of text". Stored canon
  holds 0 unclosed fences (828 canons), so nothing stored moves; a FUTURE unclosed fence followed by
  blank lines ends one line earlier than the old chunker's. The OCR page terminator applies the same
  predicates per page and closes an unclosed fence at the PAGE end by design.
* **Containers** — a list-marker- or blockquote-prefixed opener (``- ```py``, ``> ```py``) is NOT an
  opener (CommonMark would open it inside the container). A known deviation, pre-existing in both old
  scanners (CL-1 branch review NIT-1); the any-indentation rule covers the ruled mkdocs case.
* **Kind** — from the info string's first token: ``figure-text`` (:data:`FIGURE_TEXT_INFO`, the
  marker ``km.ingest.figure_stage`` writes) is ``figure_text``; every other fence, an empty info
  string included, is ``code``. CL-2 DECIDED this two-kind split (CL-1 branch review MINOR-4): a
  ``text`` / ``quote`` / ``markdown`` fence is code too — the author fenced it, so it is not
  running prose. Measured (eval/reports/session-127/cl2/d01_relabel_demo.out): 148 such fences on
  the store (``text`` 141, ``markdown`` 5, ``plaintext`` 2); letting them be content-labelled and
  VOTE moves 0 document labels and 6 chunks zh -> mixed. The labelling rules on the kind (code does
  not vote; figure text is labelled by content and does not vote) live in ``km.ingest.langdetect``.

Pure, stdlib-only, imported by the scanners themselves (``mdstruct``, ``langdetect``) — keep it free
of any km import so nothing can cycle through it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

__all__ = [
    "FIGURE_TEXT_INFO",
    "Fence",
    "FenceKind",
    "Opener",
    "fence_kind",
    "is_fence_closer",
    "is_fence_marker_line",
    "is_fence_opener",
    "match_opener",
    "scan_fences",
    "split_lines",
]

#: The info string of a machine-derived figure transcription fence. ``km.ingest.figure_stage``
#: writes it (its ``FENCE_INFO`` IS this constant); the scanner reads it to tell the kind.
FIGURE_TEXT_INFO = "figure-text"

FenceKind = Literal["code", "figure_text"]

# Opener: any spaces/tabs, then a backtick run whose info carries no backtick, or a tilde run with
# any info. Group 1/2 = backtick marker/info, group 3/4 = tilde marker/info.
_OPENER_RE = re.compile(r"^([ \t]*)(?:(`{3,})([^`]*)|(~{3,})(.*))$")
# A delimiter-SHAPED line: any leading whitespace then a 3+ run of either character. A SUPERSET of
# every opener and closer (see is_fence_marker_line).
_MARKER_LINE_RE = re.compile(r"^\s*(?:`{3,}|~{3,})")


@dataclass(frozen=True)
class Opener:
    """A fence opener line: its indentation, marker run and stripped info string."""

    indent: str
    marker: str
    info: str

    @property
    def lang(self) -> str:
        """First whitespace-delimited token of the info string ("" when none)."""
        parts = self.info.split()
        return parts[0] if parts else ""

    @property
    def kind(self) -> FenceKind:
        return fence_kind(self.info)


@dataclass(frozen=True)
class Fence:
    """One fenced block over a text, with exact char offsets.

    ``start`` = the opener line's first char (indentation included); ``end`` = the closer line's
    end (newline excluded), or for an unclosed fence the end of its last non-blank line.
    ``body_start``/``body_end`` = the lines between the delimiter lines, from the first body line's
    start to the last body line's end (newline excluded; blank body lines included when closed);
    zero-width for an empty body. For an unclosed fence ``body_end == end``.
    """

    start: int
    end: int
    body_start: int
    body_end: int
    marker: str
    info: str
    indent: str
    kind: FenceKind
    closed: bool

    @property
    def lang(self) -> str:
        parts = self.info.split()
        return parts[0] if parts else ""


def fence_kind(info: str) -> FenceKind:
    """``figure_text`` when the info string's first token is :data:`FIGURE_TEXT_INFO`, else ``code``."""
    parts = info.split()
    return "figure_text" if parts and parts[0] == FIGURE_TEXT_INFO else "code"


def match_opener(line: str) -> Opener | None:
    """The :class:`Opener` when ``line`` (no trailing newline) opens a fence, else None."""
    m = _OPENER_RE.match(line)
    if m is None:
        return None
    if m.group(2):
        return Opener(indent=m.group(1), marker=m.group(2), info=m.group(3).strip())
    return Opener(indent=m.group(1), marker=m.group(4), info=m.group(5).strip())


def is_fence_opener(line: str) -> bool:
    """``line`` opens a fence under the shared grammar."""
    return match_opener(line) is not None


def is_fence_closer(line: str, marker: str) -> bool:
    """``line`` closes a fence opened with ``marker``: same character, at least as long, bare.

    Any leading spaces/tabs; nothing after the run but whitespace (no info string).
    """
    if not marker:
        return False
    stripped = line.lstrip(" \t")
    ch = marker[0]
    run = len(stripped) - len(stripped.lstrip(ch))
    return run >= len(marker) and not stripped[run:].strip()


def is_fence_marker_line(line: str) -> bool:
    """``line`` is delimiter-SHAPED: any leading whitespace, then a run of >= 3 backticks or tildes.

    A deliberate SUPERSET of every opener and every closer of the shared grammar (it also matches a
    backtick line whose info carries a backtick, which opens nothing). It answers "could this line
    be read as a fence delimiter?" — the conservative question for content that must never carry
    one (``parse._pre_carries_fence_marker``) and for trimming delimiter lines off a chunk slice
    (``chunk._content_span``). Its byte behaviour equals parse's former ``_FENCE_MARKER_LINE_RE``
    exactly, so no html canon moves (plan 3.1 r2 (MINOR-6) decision (i)).
    """
    return _MARKER_LINE_RE.match(line) is not None


def split_lines(text: str) -> list[tuple[int, int, str]]:
    """``(start, end_excl_newline, content)`` per line, by ``str.splitlines`` (the scanners' split).

    ``splitlines`` also breaks on ``\\x0b``, ``\\x0c``, ``\\x1c``-``\\x1e``, ``\\x85`` and
    U+2028/2029; only ``\\n`` / ``\\r`` are stripped from the content (the separator any other
    break character leaves in place stays part of its line, exactly as before).
    """
    out: list[tuple[int, int, str]] = []
    pos = 0
    for raw in text.splitlines(keepends=True):
        content = raw.rstrip("\n").rstrip("\r")
        out.append((pos, pos + len(content), content))
        pos += len(raw)
    return out


def scan_fences(text: str) -> list[Fence]:
    """Every fenced block in ``text`` in order, under the shared grammar (module docstring)."""
    return _scan_lines(split_lines(text))


def _scan_lines(lines: list[tuple[int, int, str]]) -> list[Fence]:
    fences: list[Fence] = []
    i, n = 0, len(lines)
    while i < n:
        start, end, content = lines[i]
        op = match_opener(content)
        if op is None:
            i += 1
            continue
        j = i + 1
        last = end  # end of the last non-blank line of the fence so far
        closed = False
        while j < n:
            lc = lines[j][2]
            if is_fence_closer(lc, op.marker):
                closed = True
                break
            if lc.strip():
                last = lines[j][1]
            j += 1
        if closed:
            fence_end = lines[j][1]
            if j > i + 1:
                body_start, body_end = lines[i + 1][0], lines[j - 1][1]
            else:  # empty body: a zero-width body at the closer line
                body_start = body_end = lines[j][0]
        else:
            fence_end = last
            if last > end:
                body_start, body_end = lines[i + 1][0], last
            else:  # an opener with nothing but blank lines after it
                body_start = body_end = end
        fences.append(
            Fence(
                start=start,
                end=fence_end,
                body_start=body_start,
                body_end=body_end,
                marker=op.marker,
                info=op.info,
                indent=op.indent,
                kind=op.kind,
                closed=closed,
            )
        )
        i = j + 1
    return fences
