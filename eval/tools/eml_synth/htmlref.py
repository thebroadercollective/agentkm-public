"""SC-HTML reference reader (DESIGN Rev 6 section 3.2). NOT km code: the standard library's html.parser only.

Ported from the design's probes/rev5/htmlref5.py (Rev 4's reader plus the "cell" separator). read(html) returns:
  runs          visible text runs in document order (one text node outside hidden content, whitespace collapsed and
                trimmed; an inline element boundary starts a new run);
  seps          per pair of consecutive runs: "cell" (adjacent cells of one table row), "break" (a block boundary or
                <br> between them), "space" (only whitespace), "none";
  hidden        texts of elements hidden by inline display:none or by the white-on-white rule;
  style_script  texts inside <style>, <script>, <head>, <title>.
Character references are decoded; comments (Outlook conditional comments included) are ignored."""

from __future__ import annotations

import re
from html.parser import HTMLParser

BLOCK = {
    "address", "article", "aside", "blockquote", "body", "br", "center", "dd", "div", "dl", "dt", "fieldset",
    "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "html", "li", "main", "nav",
    "ol", "p", "pre", "section", "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
}  # fmt: skip
VOID = {"area", "base", "br", "col", "hr", "img", "input", "link", "meta", "wbr"}
NONVISIBLE = {"style", "script", "head", "title"}
WHITE = {"#fff", "#ffffff", "white", "rgb(255,255,255)"}
_WS = re.compile(r"\s+")


def _style(attrs: list[tuple[str, str | None]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in attrs:
        if k == "style" and v:
            for decl in v.split(";"):
                if ":" in decl:
                    a, b = decl.split(":", 1)
                    out[a.strip().lower()] = b.strip().lower().replace(" ", "")
        if k == "bgcolor" and v:
            out.setdefault("background-color", v.strip().lower())
    return out


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool, str | None]] = []
        self.runs: list[str] = []
        self.seps: list[str] = []
        self.hidden: list[str] = []
        self.style_script: list[str] = []
        self.pending: str | None = None
        self.hbuf: list[str] | None = None
        self.hdepth = 0
        self.nbuf: list[str] | None = None
        self.ndepth = 0
        self.rowcells: list[int] = []
        self.cell_guard = False

    def _bg(self) -> str | None:
        for _, _, bg in reversed(self.stack):
            if bg:
                return bg
        return None

    def _mark(self, kind: str) -> None:
        if self.cell_guard and kind == "break" and self.pending == "cell":
            return
        if self.runs:
            if kind == "break" or self.pending == "break":
                self.pending = "break"
            elif self.pending is None:
                self.pending = kind

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        st = _style(attrs)
        if tag in BLOCK:
            self._mark("break")
        if tag == "tr":
            self.rowcells.append(0)
        if tag in ("td", "th") and self.rowcells:
            if self.rowcells[-1] > 0 and self.runs and self.hbuf is None and self.nbuf is None:
                self.pending, self.cell_guard = "cell", True
            self.rowcells[-1] += 1
        if tag in VOID:
            return
        bg = st.get("background-color") or st.get("background")
        hidden_root = False
        if self.hbuf is None and self.nbuf is None:
            if st.get("display") == "none":
                hidden_root = True
            elif st.get("color") in WHITE and (bg or self._bg()) in WHITE:
                hidden_root = True
            if hidden_root:
                self.hbuf, self.hdepth = [], len(self.stack) + 1
            elif tag in NONVISIBLE:
                self.nbuf, self.ndepth = [], len(self.stack) + 1
        self.stack.append((tag, hidden_root, bg))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in BLOCK:
            self._mark("break")

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID:
            return
        if not any(t == tag for t, _, _ in self.stack):
            return
        while self.stack:
            t, _, _ = self.stack.pop()
            if self.hbuf is not None and len(self.stack) < self.hdepth:
                txt = _WS.sub(" ", "".join(self.hbuf)).strip()
                if txt:
                    self.hidden.append(txt)
                self.hbuf = None
            if self.nbuf is not None and len(self.stack) < self.ndepth:
                txt = _WS.sub(" ", "".join(self.nbuf)).strip()
                if txt:
                    self.style_script.append(txt)
                self.nbuf = None
            if t == tag:
                break
        if tag == "tr" and self.rowcells:
            self.rowcells.pop()
        if tag in BLOCK:
            self._mark("break")

    def handle_data(self, data: str) -> None:
        if self.hbuf is not None:
            self.hbuf.append(data)
            return
        if self.nbuf is not None:
            self.nbuf.append(data)
            return
        if not data:
            return
        core = _WS.sub(" ", data).strip()
        if not core:
            self._mark("space")
            return
        if data[0].isspace():
            self._mark("space")
        if self.runs:
            self.seps.append(self.pending or "none")
        self.runs.append(core)
        self.pending = None
        self.cell_guard = False
        if data[-1].isspace():
            self._mark("space")


def read(html: str) -> dict[str, list[str]]:
    r = _Reader()
    r.feed(html)
    r.close()
    return {"runs": r.runs, "seps": r.seps, "hidden": r.hidden, "style_script": r.style_script}


SEP_TEXT = {"break": "\n", "space": " ", "cell": " | ", "none": ""}


def oracle_text(runs: list[str], seps: list[str]) -> str:
    """The oracle arm's output for an HTML body: the visible runs joined by their gold separators."""
    out = runs[0] if runs else ""
    for s, t in zip(seps, runs[1:], strict=False):
        out += SEP_TEXT[s] + t
    return out
