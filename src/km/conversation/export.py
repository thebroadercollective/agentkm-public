"""Conversation export as HTML and PDF (OI-805; owner R-141-28, R-142-151; session 145 lane s145-conv).

``GET /conversations/{id}/export.html`` and ``/export.pdf`` (``?turn=`` one turn) render the SAME content as the
Markdown export (``km.api.conversations.export_markdown``): the title, each exported visible turn's question and answer
as delivered (the coverage line kept), then Sources by global number — only the numbers the exported text cites.
Cancelled turns are never exported: ``detail["turns"]`` holds only visible turns (``store.visible_turns``, OI-807).

* :func:`render_answer_html` is a hand-rolled renderer of the subset the SPA's ``components/Markdown.tsx`` renders
  (headings, paragraphs, bullet / ordered lists, blockquotes, fenced code, ``**bold**``, `` `code` ``, GFM pipe tables,
  ``[n]`` marks) — no Markdown dependency, as in the SPA. EVERY text run is ``html.escape``d: answer text derives from
  corpus text, so no raw HTML ever passes through. A ``[n]`` mark becomes an in-page link to the Sources entry when
  ``n`` is listed, plain text otherwise.
* :func:`export_html` is a self-contained page: inline CSS, no script, no external fetch (NFR-1), a restrictive
  Content-Security-Policy ``<meta>`` as defence in depth.
* :func:`export_pdf` lays the same HTML out with PyMuPDF's ``Story`` (pymupdf is already a pinned dependency for
  ingest; no new package): A4 pages, in-page ``[n]`` links kept, fonts subset, page numbers stamped. Rendered locally,
  no external service. MuPDF is not thread-safe, so one module lock (``_PDF_LOCK``) serialises PDF renders; any future
  PyMuPDF / fitz caller inside the km-api process must take the same lock (the lock is only as good as that
  convention; today none exists — ingest uses MuPDF in the workers).

Known limits of the PDF layout engine (Story), probed in lane s145-conv: ``text-align`` in a table cell is ignored
(an end-aligned column renders start-aligned); background colours are not used (Story painted stray fragments at page
breaks), so code and quotes carry a left rule; a Persian / Arabic paragraph lays out right-to-left through
``dir="auto"``; fonts are MuPDF's built-in Noto / Droid fallbacks (Latin, Cyrillic, CJK and Arabic script render).
"""

from __future__ import annotations

import html
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from km.retrieval.post_checks import cited_ids

__all__ = [
    "export_html",
    "export_pdf",
    "export_turns",
    "render_answer_html",
]

# ---------------------------------------------------------------------------------------------------------------------
# inline + block rendering (the SPA Markdown.tsx subset)
# ---------------------------------------------------------------------------------------------------------------------

#: ``[n]`` digits as the SPA reads them (components/bidi.ts ``CITE_NUM``): ASCII, Persian and Arabic-Indic.
_CITE_NUM = "[0-9۰-۹٠-٩]+"
_CITE_IN_RUN = re.compile(rf"\[({_CITE_NUM})\]")
#: Punctuation kept on the line of the mark before it (Markdown.tsx ``TRAILING_PUNCT``).
_TRAILING_PUNCT = "[.,;:!?…)»«”’\"'。，；：！？、،؛؟]*"
_INLINE = re.compile(rf"((?:\[{_CITE_NUM}\])+)({_TRAILING_PUNCT})|\*\*([^*]+)\*\*|`([^`]+)`")
_FOLD = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789") | str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_UL = re.compile(r"^\s*[-*]\s+(.*)$")
_OL = re.compile(r"^\s*\d+[.)]\s+(.*)$")
_QUOTE = re.compile(r"^\s*>")
_QUOTE_PREFIX = re.compile(r"^\s*>\s?")
_SEP_CELL = re.compile(r"^:?-+:?$")

CiteHref = Callable[[int], str | None]

#: Blockquote nesting rendered as structure; deeper levels render as escaped text (review s145-conv m3: one recursion
#: per level, so a pathological ``>>>>…`` answer must not raise RecursionError and 500 the export).
MAX_QUOTE_DEPTH = 16


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


def _cite_number(digits: str) -> int:
    return int(digits.translate(_FOLD))


def _inline(text: str, cite_href: CiteHref) -> str:
    """Bold, inline code and ``[n]`` marks; every other character escaped."""
    out: list[str] = []
    last = 0
    for m in _INLINE.finditer(text):
        out.append(_esc(text[last : m.start()]))
        if m.group(1) is not None:
            marks = []
            for x in _CITE_IN_RUN.finditer(m.group(1)):
                n = _cite_number(x.group(1))
                href = cite_href(n)
                marks.append(
                    f'<a class="cite" href="{_esc(href)}">[{n}]</a>' if href else _esc(x.group(0))
                )
            out.append(f'<span class="cg">{"".join(marks)}{_esc(m.group(2))}</span>')
        elif m.group(3) is not None:
            out.append(f"<strong>{_inline(m.group(3), cite_href)}</strong>")
        else:
            out.append(f'<code dir="ltr">{_esc(m.group(4))}</code>')
        last = m.end()
    out.append(_esc(text[last:]))
    return "".join(out)


def _split_row(line: str) -> list[str]:
    body = line.strip()
    body = body[1:] if body.startswith("|") else body
    body = body[:-1] if body.endswith("|") else body
    cells, cur, i = [], "", 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body) and body[i + 1] == "|":
            cur += "|"
            i += 2
            continue
        if ch == "|":
            cells.append(cur.strip())
            cur = ""
        else:
            cur += ch
        i += 1
    cells.append(cur.strip())
    return cells


def _is_sep(line: str) -> bool:
    if not line.strip():
        return False
    cells = _split_row(line)
    return bool(cells) and all(_SEP_CELL.match(c) for c in cells)


def _is_row(line: str) -> bool:
    t = line.strip()
    return bool(t) and "|" in t and not t.startswith("```")


def _align(cell: str) -> str | None:
    left, right = cell.startswith(":"), cell.endswith(":")
    if left and right:
        return "center"
    if right:
        return "end"
    if left:
        return "start"
    return None


def render_answer_html(
    markdown: str, cite_href: CiteHref, *, demote: int = 1, min_level: int = 3, _depth: int = 0
) -> str:
    """One answer's Markdown as an HTML fragment (the SPA subset). Headings move down ``demote`` levels and never above
    ``min_level`` (the export's own ``<h2>`` is the turn's question), capped at ``<h6>``."""
    lines = (markdown or "").split("\n")
    blocks: list[str] = []
    para: list[str] = []
    items: list[str] = []
    list_tag = "ul"
    quote: list[str] = []
    code: list[str] | None = None

    def flush_para() -> None:
        if para:
            blocks.append(f'<p dir="auto">{_inline(" ".join(para), cite_href)}</p>')
            para.clear()

    def flush_list() -> None:
        if items:
            lis = "".join(f'<li dir="auto">{_inline(it, cite_href)}</li>' for it in items)
            blocks.append(f"<{list_tag}>{lis}</{list_tag}>")
            items.clear()

    def flush_quote() -> None:
        if quote:
            inner = "\n".join(_QUOTE_PREFIX.sub("", q, count=1) for q in quote)
            if _depth >= MAX_QUOTE_DEPTH:
                body = f'<p dir="auto">{_inline(" ".join(inner.split(chr(10))), cite_href)}</p>'
            else:
                body = render_answer_html(
                    inner, cite_href, demote=demote, min_level=min_level, _depth=_depth + 1
                )
            blocks.append("<blockquote>" + body + "</blockquote>")
            quote.clear()

    i = 0
    while i < len(lines):
        raw = lines[i]
        line = raw.rstrip()
        if code is not None:
            if line.strip().startswith("```"):
                blocks.append(f'<pre dir="ltr"><code>{_esc(chr(10).join(code))}</code></pre>')
                code = None
            else:
                code.append(raw)
            i += 1
            continue
        if _QUOTE.match(line):
            flush_para()
            flush_list()
            quote.append(line)
            i += 1
            continue
        flush_quote()
        if line.strip().startswith("```"):
            flush_para()
            flush_list()
            code = []
            i += 1
            continue
        h = _HEADING.match(line)
        if h:
            flush_para()
            flush_list()
            level = min(6, max(min_level, len(h.group(1)) + demote))
            blocks.append(f'<h{level} dir="auto">{_inline(h.group(2), cite_href)}</h{level}>')
            i += 1
            continue
        if _is_row(line) and i + 1 < len(lines) and _is_sep(lines[i + 1]):
            flush_para()
            flush_list()
            header = _split_row(line)
            aligns = [_align(c) for c in _split_row(lines[i + 1])]
            body: list[list[str]] = []
            j = i + 2
            while j < len(lines) and _is_row(lines[j]):
                body.append(_split_row(lines[j]))
                j += 1
            i = j
            if not body:  # Markdown.tsx review M3: a header with no rows renders nothing
                continue

            def cell(tag: str, text: str | None, ci: int, aligns: list[str | None] = aligns) -> str:
                a = aligns[ci] if ci < len(aligns) else None
                style = f' style="text-align:{a}"' if a else ""
                inner = _inline(text, cite_href) if text is not None else ""
                return f'<{tag} dir="auto"{style}>{inner}</{tag}>'

            head = "".join(cell("th", c, ci) for ci, c in enumerate(header))
            rows = "".join(
                "<tr>"
                + "".join(
                    cell("td", r[ci] if ci < len(r) else None, ci) for ci in range(len(header))
                )
                + "</tr>"
                for r in body
            )
            blocks.append(f"<table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table>")
            continue
        ul = _UL.match(line)
        item = ul or _OL.match(line)
        if item is not None:
            tag = "ul" if ul else "ol"
            flush_para()
            if items and list_tag != tag:
                flush_list()
            list_tag = tag
            items.append(item.group(1))
            i += 1
            continue
        if not line.strip():
            flush_para()
            flush_list()
            i += 1
            continue
        flush_list()
        para.append(line.strip())
        i += 1
    if code is not None:  # an unterminated fence: what there is
        blocks.append(f'<pre dir="ltr"><code>{_esc(chr(10).join(code))}</code></pre>')
    flush_para()
    flush_list()
    flush_quote()
    return "".join(blocks)


# ---------------------------------------------------------------------------------------------------------------------
# the document
# ---------------------------------------------------------------------------------------------------------------------

_HTML_CSS = """
:root { color-scheme: light; }
body { margin: 0; background: #fff; color: #1d1f23;
  font: 16px/1.55 system-ui, -apple-system, "Segoe UI", "Noto Sans", "Vazirmatn", Tahoma, sans-serif; }
main { max-width: 48rem; margin: 0 auto; padding: 2rem 1rem 4rem; }
header { border-bottom: 1px solid #d5d8de; margin-bottom: 1.5rem; }
h1 { font-size: 1.6rem; line-height: 1.25; margin: 0 0 .4rem; }
.meta { color: #5b616b; font-size: .85rem; margin: 0 0 1rem; }
.turn { margin: 0 0 2.25rem; }
.turn-label { color: #5b616b; font-size: .8rem; letter-spacing: .04em; text-transform: uppercase; margin: 0; }
h2.q { font-size: 1.2rem; margin: .15rem 0 .75rem; }
h3, h4, h5, h6 { font-size: 1rem; margin: 1.1rem 0 .4rem; }
p, li { margin: .45rem 0; }
blockquote { margin: .6rem 0; padding: .1rem 0 .1rem .9rem; border-inline-start: 3px solid #d5d8de; color: #3b4048; }
code { font-family: ui-monospace, "SFMono-Regular", Menlo, Consolas, monospace; font-size: .9em;
  background: #f1f3f6; padding: 0 .2em; border-radius: 3px; }
pre { background: #f1f3f6; padding: .75rem; border-radius: 4px; overflow-x: auto; white-space: pre-wrap; }
pre code { background: none; padding: 0; }
table { border-collapse: collapse; margin: .75rem 0; display: block; overflow-x: auto; }
th, td { border: 1px solid #d5d8de; padding: .3rem .55rem; text-align: start; vertical-align: top; }
th { background: #f6f7f9; }
a.cite { color: #1f5fbf; text-decoration: none; font-size: .85em; }
a.cite:hover { text-decoration: underline; }
.cg { white-space: nowrap; }
.sources { border-top: 1px solid #d5d8de; padding-top: 1rem; }
.sources h2 { font-size: 1.1rem; }
.sources li { margin: .3rem 0; }
.sources .n { color: #5b616b; font-variant-numeric: tabular-nums; }
.sources .kind, .gone { color: #5b616b; }
.empty { color: #5b616b; font-style: italic; }
@media print { main { max-width: none; padding: 0; } a.cite { color: inherit; } }
"""

#: The PDF variant: what PyMuPDF's Story lays out (no custom properties, no logical properties). No background
#: colours: Story painted stray background fragments at page breaks in the probe (s145-conv), so code and quotes
#: carry a left rule instead; ``pre-wrap`` keeps a long code line on the page.
_PDF_CSS = """
body { font-family: sans-serif; font-size: 10.5pt; line-height: 1.4; color: #1d1f23; }
h1 { font-size: 17pt; margin: 0 0 4pt 0; }
.meta { color: #5b616b; font-size: 8.5pt; margin: 0 0 12pt 0; }
.turn-label { color: #5b616b; font-size: 8pt; margin: 12pt 0 0 0; }
h2 { font-size: 13pt; margin: 2pt 0 6pt 0; }
h3, h4, h5, h6 { font-size: 11pt; margin: 9pt 0 3pt 0; }
p, li { margin: 3pt 0; }
blockquote { margin: 4pt 0 4pt 4pt; padding-left: 7pt; border-left: 2pt solid #c3c8cf; color: #3b4048; }
code { font-family: monospace; font-size: 9pt; }
pre { font-family: monospace; font-size: 8.5pt; white-space: pre-wrap; margin: 5pt 0 5pt 4pt; padding-left: 7pt;
  border-left: 2pt solid #c3c8cf; }
table { border-collapse: collapse; margin: 6pt 0; }
th, td { border: 0.5pt solid #9aa0a8; padding: 2pt 4pt; }
th { font-weight: bold; }
a { color: #1f5fbf; text-decoration: none; }
.kind, .gone, .n { color: #5b616b; }
.empty { color: #5b616b; font-style: italic; }
"""

_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:"


def export_turns(detail: Mapping[str, Any], turn: int | None) -> list[Mapping[str, Any]]:
    """The visible turns to export: all, or the one with ``turn_index == turn`` (cancelled turns are never in
    ``detail["turns"]``)."""
    return [t for t in detail["turns"] if turn is None or t["turn_index"] == turn]


def _sources(
    detail: Mapping[str, Any], turns: Sequence[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """The Sources entries the exported text CITES, by global number (the Markdown export's rule)."""
    cited: set[int] = set()
    for t in turns:
        ans = t.get("answer")
        if ans is not None:
            cited.update(cited_ids(ans.get("markdown") or ""))
    by_n = {int(s["cite_n"]): s for s in detail["sources"]}
    return [by_n[n] for n in sorted(cited) if n in by_n]


def _source_item(s: Mapping[str, Any]) -> str:
    payload = s.get("payload") or {}
    title = str(payload.get("title") or payload.get("doc_title") or "source")
    kind = str(payload.get("kind") or s.get("kind") or "chunk")
    rev = payload.get("rev")
    extra = f", revision {rev}" if kind == "page" and rev is not None else ""
    gone = "" if s.get("available", True) else ' <span class="gone">— no longer available</span>'
    n = int(s["cite_n"])
    return (
        f'<li id="src-{n}"><span class="n">[{n}]</span> <bdi>{_esc(title)}</bdi>'
        f' <span class="kind">({_esc(kind)}{_esc(extra)})</span>{gone}</li>'
    )


def _body(detail: Mapping[str, Any], turn: int | None, *, now: datetime) -> tuple[str, str]:
    """``(title, body inner HTML)`` shared by the HTML page and the PDF."""
    title = str(detail["conversation"].get("title") or "Conversation")
    turns = export_turns(detail, turn)
    sources = _sources(detail, turns)
    listed = {int(s["cite_n"]) for s in sources}

    def href(n: int) -> str | None:
        return f"#src-{n}" if n in listed else None

    scope = "one turn" if turn is not None else f"{len(turns)} turn{'s' if len(turns) != 1 else ''}"
    parts = [
        "<header>",
        f'<h1 dir="auto">{_esc(title)}</h1>',
        f'<p class="meta">AgentKM conversation export · {scope} · {now.strftime("%Y-%m-%d %H:%M")} UTC</p>',
        "</header>",
    ]
    for t in turns:
        idx = int(t["turn_index"])
        kind = t.get("turn_kind")
        label = f"Turn {idx + 1}" + (" · consolidated" if kind == "consolidated" else "")
        question = t.get("user_text") or ("Consolidate" if kind == "consolidated" else "")
        parts.append(f'<section class="turn" id="turn-{idx + 1}">')
        parts.append(f'<p class="turn-label">{_esc(label)}</p>')
        parts.append(f'<h2 class="q" dir="auto">{_esc(question)}</h2>')
        ans = t.get("answer")
        if ans is None:
            parts.append('<p class="empty">(no answer was delivered for this turn)</p>')
        else:
            parts.append(
                f'<div class="answer">{render_answer_html(ans.get("markdown") or "", href)}</div>'
            )
        parts.append("</section>")
    if sources:
        parts.append('<section class="sources"><h2>Sources</h2><ul>')
        parts.extend(_source_item(s) for s in sources)
        parts.append("</ul></section>")
    return title, "".join(parts)


def export_html(
    detail: Mapping[str, Any], *, turn: int | None = None, now: datetime | None = None
) -> str:
    """The self-contained HTML export (OI-805): inline CSS, no script, no external fetch."""
    title, body = _body(detail, turn, now=now or datetime.now(UTC))
    return (
        "<!doctype html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{_CSP}">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="generator" content="AgentKM">\n'
        f"<title>{_esc(title)}</title>\n<style>{_HTML_CSS}</style>\n</head>\n"
        f"<body>\n<main>{body}</main>\n</body>\n</html>\n"
    )


#: MuPDF's global context is not thread-safe; FastAPI runs sync routes in a thread pool.
_PDF_LOCK = threading.Lock()


def export_pdf(
    detail: Mapping[str, Any], *, turn: int | None = None, now: datetime | None = None
) -> bytes:
    """The PDF export (OI-805): the export's HTML laid out by PyMuPDF's Story on A4, links kept, fonts subset, page
    numbers stamped. Rendered in-process; nothing leaves the box."""
    import pymupdf  # lazy: a heavy import only the PDF route needs

    title, body = _body(detail, turn, now=now or datetime.now(UTC))
    page = pymupdf.paper_rect("a4")
    where = page + (54, 54, -54, -60)

    def rectfn(rect_num: int, filled: Any) -> tuple[Any, Any, Any]:
        return page, where, None

    with _PDF_LOCK:
        story = pymupdf.Story(html=f"<body>{body}</body>", user_css=_PDF_CSS)
        # Any: pymupdf attaches insert_text / set_metadata / subset_fonts at import time (pymupdf.utils), so its
        # declared classes do not carry them and tobytes() is declared with a bool `garbage` (the runtime takes 0-4).
        doc: Any = story.write_with_links(rectfn)
        total = doc.page_count
        for pno in range(total):
            doc[pno].insert_text(
                (page.width - 54 - 40, page.height - 30),
                f"{pno + 1} / {total}",
                fontsize=8,
                fontname="helv",
                color=(0.36, 0.38, 0.42),
            )
        doc.set_metadata({"title": title, "creator": "AgentKM", "producer": "AgentKM"})
        doc.subset_fonts()
        data = doc.tobytes(garbage=3, deflate=True)
        doc.close()
    return data
