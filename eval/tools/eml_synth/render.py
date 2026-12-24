"""Segments -> intended text + offsets, and the HTML writer that emits a body together with its gold visible runs,
separators and hidden lists (DESIGN Rev 6 2.4, 3.1, 3.2).

A body is a list of segments joined ONCE; every offset is recorded while joining (2.4), so the gold is exact by
construction. For an HTML body the writer records, for each text node it writes, the visible run and the separator
before it (break / space / cell / none) from the structure it emits; the SC-HTML reference reader (htmlref.py) is the
independent check that the written HTML says the same (3.2). The oracle frame of an HTML body is its runs joined by
their separators (htmlref.oracle_text); HTML segment offsets are offsets into that oracle text.
"""

from __future__ import annotations

import html as _html
from dataclasses import dataclass, field
from typing import Any

from eml_synth.htmlref import BLOCK, SEP_TEXT


class RunRefused(ValueError):
    """A bank line an HTML run cannot carry as written (a line break or a doubled space inside it): the row is
    refused with this seed variant, as a RowRefused is (floor run: zh's two-line closing "此致\n敬礼")."""


@dataclass
class Seg:
    """One gold segment: its text in the intended frame, its kind and both quote layers (3.4).

    kind: fresh | attribution | quoted | mess | signature | disclaimer | forward | calendar | header
    ruled_quoted / ideal_quoted: True, False, or None (unruled: forward regions until PQ-7)."""

    text: str
    kind: str
    origin_hop: int = 0
    ruled_quoted: bool | None = False
    ideal_quoted: bool | None = False
    region: str = "body"
    origin_message: str | None = None


@dataclass
class Joined:
    text: str
    spans: list[tuple[int, int]]


def join(segs: list[Seg], seps: list[str]) -> Joined:
    """Join segments with the given separators (len(seps) == len(segs) - 1); record each segment's span."""
    if len(seps) != max(0, len(segs) - 1):
        raise ValueError("one separator between each pair of segments")
    out: list[str] = []
    spans: list[tuple[int, int]] = []
    pos = 0
    for i, s in enumerate(segs):
        if i:
            out.append(seps[i - 1])
            pos += len(seps[i - 1])
        spans.append((pos, pos + len(s.text)))
        out.append(s.text)
        pos += len(s.text)
    return Joined("".join(out), spans)


def seg_records(segs: list[Seg], spans: list[tuple[int, int]]) -> list[dict[str, Any]]:
    return [
        {
            "start": a,
            "end": b,
            "origin_hop": s.origin_hop,
            "kind": s.kind,
            "text": s.text,
            "ruled_quoted": s.ruled_quoted,
            "ideal_quoted": s.ideal_quoted,
            "region": s.region,
            "origin_message": s.origin_message,
        }
        for s, (a, b) in zip(segs, spans, strict=True)
    ]


@dataclass
class HtmlWriter:
    """Writes HTML and records the gold runs and separators by the rules the writer itself follows.

    Every visible text node is written by text(); its run is its whitespace-collapsed text. A block tag (open or
    close) or <br> between two runs is a "break"; the next cell of the same table row is a "cell"; a text node written
    with lead_space=True after an inline boundary is a "space"; otherwise "none"."""

    parts: list[str] = field(default_factory=list)
    runs: list[str] = field(default_factory=list)
    seps: list[str] = field(default_factory=list)
    run_seg: list[int] = field(default_factory=list)
    hidden: list[str] = field(default_factory=list)
    style_script: list[str] = field(default_factory=list)
    _pending: str | None = None
    _row_cells: list[int] = field(default_factory=list)
    _last_text: bool = False

    def _mark(self, kind: str) -> None:
        if not self.runs:
            return
        if self._pending == "cell" and kind == "break":
            return
        if kind == "break" or self._pending == "break":
            self._pending = "break"
        elif self._pending is None:
            self._pending = kind

    def raw(self, fragment: str) -> None:
        """Markup with no visible text and no block boundary (comments, <o:p></o:p>, <img>, inline spans)."""
        if not fragment.startswith("<") or not fragment.endswith(">"):
            raise ValueError("raw() writes markup only")
        self.parts.append(fragment)
        self._last_text = False

    def open(self, tag: str, attrs: str = "") -> None:
        if tag in BLOCK:
            self._mark("break")
        if tag == "tr":
            self._row_cells.append(0)
        if tag in ("td", "th") and self._row_cells:
            if self._row_cells[-1] > 0 and self.runs:
                self._pending = "cell"
            self._row_cells[-1] += 1
        self.parts.append(f"<{tag}{' ' + attrs if attrs else ''}>")
        self._last_text = False

    def close(self, tag: str) -> None:
        self.parts.append(f"</{tag}>")
        self._last_text = False
        if tag == "tr" and self._row_cells:
            self._row_cells.pop()
        if tag in BLOCK:
            self._mark("break")

    def br(self) -> None:
        self.parts.append("<br>")
        self._last_text = False
        self._mark("break")

    def text(self, t: str, seg: int, *, lead_space: bool = False) -> None:
        if not t or t != " ".join(t.split()):
            raise RunRefused(f"a run is written collapsed and trimmed: {t!r}")
        if self._last_text:
            raise ValueError("two text nodes without markup between them would read as one run")
        if lead_space:
            self._mark("space")
            self.parts.append(" ")
        if self.runs:
            self.seps.append(self._pending or "none")
        self.parts.append(_html.escape(t, quote=False))
        self.runs.append(t)
        self.run_seg.append(seg)
        self._pending = None
        self._last_text = True

    def hidden_block(
        self, t: str, style: str = "display:none;max-height:0;overflow:hidden"
    ) -> None:
        self._mark("break")
        self.parts.append(f'<div style="{style}">{_html.escape(t, quote=False)}</div>')
        self._last_text = False
        self._mark("break")
        self.hidden.append(" ".join(t.split()))

    def style(self, css: str) -> None:
        self.parts.append(f"<style>{css}</style>")
        self._last_text = False
        self.style_script.append(" ".join(css.split()))

    def html(self) -> str:
        return "".join(self.parts)

    def oracle(self) -> str:
        out = self.runs[0] if self.runs else ""
        for s, t in zip(self.seps, self.runs[1:], strict=True):
            out += SEP_TEXT[s] + t
        return out

    def segment_texts(self, n: int) -> tuple[list[str], list[tuple[int, int]]]:
        """Each segment's text in the oracle frame (its runs joined by their own separators) and its span."""
        starts: list[int] = []
        pos = 0
        for i, r in enumerate(self.runs):
            if i:
                pos += len(SEP_TEXT[self.seps[i - 1]])
            starts.append(pos)
            pos += len(r)
        oracle = self.oracle()
        texts: list[str] = []
        spans: list[tuple[int, int]] = []
        for k in range(n):
            idx = [i for i, s in enumerate(self.run_seg) if s == k]
            if not idx:
                raise ValueError(f"segment {k} has no run")
            if idx != list(range(idx[0], idx[-1] + 1)):
                raise ValueError(f"segment {k} runs are not contiguous")
            a, b = starts[idx[0]], starts[idx[-1]] + len(self.runs[idx[-1]])
            texts.append(oracle[a:b])
            spans.append((a, b))
        return texts, spans
