"""html excerpts: the page frame plus a run of whole block elements of the dominant container.

WHICH TREE. "Never split an html element" is judged in the tree the PRODUCTION parser builds:
`km.ingest.parse.html_to_markdown_encoded` reads a page with BeautifulSoup's `html.parser` builder,
whose rules are few (a start tag opens an element; a void tag closes at once; an end tag closes the
most recent open element of that name and everything inside it; no implied end tags, so an unclosed
<p> holds every sibling that follows it). `scan` applies exactly those rules with the same
tokenizer (`html.parser.HTMLParser`) and also records where each element ENDS in the source, which
BeautifulSoup does not. `tree_matches_bs4` then compares the two trees element by element (name,
source position, parent), and an excerpt is refused when they differ.

WHAT IS CUT. From <body> the container is found by descending while one div / main / article /
section child holds at least 90% of the visible text. Cut points are the starts of the container's
block-level child elements (and the container's inner start and end); inline children and bare text
stay with the block before them. The excerpt is parent byte ranges, in order: everything before the
container's content (doctype, head with its charset declaration, the page's own header, the open
wrapper tags), the chosen run, and everything after the content (the closing wrapper tags, the
footer). A heading child (h1 to h6, a <section>, or a wrapper whose text is one heading) starts a
section.

ENTERING A SECTION. When the block in the way of the seeded rule (the block at the chosen start, or
the block right after a run too small to keep) is larger than the cap and is itself a div / main /
article / section, the rule ENTERS it and chooses a run among ITS block children (found on the real
corpus: pages built of nested <section> elements, one of them several times the cap). The excerpt
then also carries, for each entered section, its start tag, its own leading heading and its end
tag; the entered section's other children and its sibling sections are left out WHOLE. No element
is cut: an entered section is a container whose children are chosen, exactly as the dominant
container is. A block with no boundary inside it (a list, a table, a paragraph) is never entered:
the parent is refused (`unit-over-cap` or `excerpt-too-small`).

THE BUILD CHECK. The production parser reads the parent and the excerpt, and every text line of
the excerpt must be a line of the parent, in order (`meter.lines_subsequence`). A cut inside a
paragraph fails it. Figure and dropped-graphic marker lines are left out of the comparison: they
carry the file's own sha256 or the graphic's ordinal within the file.

The bytes are never re-encoded: offsets are mapped from characters back to parent bytes through a
decode that must round-trip exactly."""

from __future__ import annotations

import bisect
import codecs
import hashlib
from dataclasses import dataclass, field
from html.parser import HTMLParser

from . import sizing, textcut
from .model import CAP_PE, Excerpt, ExcerptRefused, Measurement, Meter, Run, Unit, as_pair

#: what the production converter drops before reading text (parse.py: `soup([...]).decompose()`)
STRIPPED = frozenset({"script", "style", "nav", "noscript"})
DESCEND = frozenset({"body", "div", "main", "article", "section"})
DOMINANCE = 0.9
#: how many oversized sections the seeded rule will enter, one inside the other
_MAX_DEPTH = 12
HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
BLOCKS = HEADINGS | frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "details",
        "div",
        "dl",
        "fieldset",
        "figure",
        "footer",
        "form",
        "header",
        "hr",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "ul",
    }
)

_BOMS = (
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
)


@dataclass
class Node:
    name: str
    start: int  # character offset of '<' of the start tag
    start_end: int  # just past the start tag
    line: int
    col: int
    attrs_text: str = ""
    inner_end: int = -1  # where the content ends (the end tag's '<', or where it was closed)
    end: int = -1  # just past the end tag
    parent: Node | None = None
    children: list[Node] = field(default_factory=list)
    text_len: int = 0  # visible characters in the subtree

    def walk(self):
        yield self
        for c in self.children:
            yield from c.walk()


def _void_tags() -> frozenset[str]:
    from bs4.builder._htmlparser import HTMLParserTreeBuilder

    return frozenset(HTMLParserTreeBuilder().empty_element_tags or ())


class _Scanner(HTMLParser):
    """BeautifulSoup's html.parser tree rules, with end positions."""

    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=False)
        self._text = text
        self._line_starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                self._line_starts.append(i + 1)
        self._void = _void_tags()
        self.root = Node(name="[document]", start=0, start_end=0, line=0, col=0)
        self._stack = [self.root]
        self._already_closed: list[str] = []
        self._hidden = 0
        #: (character offset, visible characters) per text run outside stripped elements
        self.text_runs: list[tuple[int, str]] = []

    def _pos(self) -> tuple[int, int, int]:
        line, col = self.getpos()
        return self._line_starts[line - 1] + col, line, col

    def _open(self, tag: str) -> Node:
        at, line, col = self._pos()
        raw = self.get_starttag_text() or ""
        node = Node(
            name=tag,
            start=at,
            start_end=at + len(raw),
            line=line,
            col=col,
            attrs_text=raw,
            parent=self._stack[-1],
        )
        self._stack[-1].children.append(node)
        self._stack.append(node)
        if tag in STRIPPED:
            self._hidden += 1
        return node

    def _pop(self, inner_end: int, end: int) -> None:
        node = self._stack.pop()
        node.inner_end, node.end = inner_end, end
        if node.name in STRIPPED:
            self._hidden -= 1
        if node.parent is not None and node.name not in STRIPPED:
            node.parent.text_len += node.text_len

    def _close(self, tag: str, at: int, end: int) -> None:
        if not any(n.name == tag for n in self._stack[1:]):
            return  # a stray end tag closes nothing
        while True:
            top = self._stack[-1]
            if top.name == tag:
                self._pop(at, end)
                return
            self._pop(at, at)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = self._open(tag)
        if tag in self._void:
            self._close(tag, node.start_end, node.start_end)
            self._already_closed.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = self._open(tag)
        self._close(tag, node.start_end, node.start_end)

    def handle_endtag(self, tag: str) -> None:
        if tag in self._already_closed:
            self._already_closed.remove(tag)
            return
        at, _line, _col = self._pos()
        close = self._text.find(">", at)
        self._close(tag, at, len(self._text) if close < 0 else close + 1)

    def _data(self, shown: str) -> None:
        if self._hidden or not shown.strip():
            return
        at, _line, _col = self._pos()
        self.text_runs.append((at, shown))
        self._stack[-1].text_len += len(shown.strip())

    def handle_data(self, data: str) -> None:
        self._data(data)

    def handle_entityref(self, name: str) -> None:
        self._data("x")

    def handle_charref(self, name: str) -> None:
        self._data("x")

    def finish(self) -> None:
        self.close()
        n = len(self._text)
        while len(self._stack) > 1:
            self._pop(n, n)
        self.root.inner_end = self.root.end = n


def _scan(text: str) -> _Scanner:
    s = _Scanner(text)
    try:
        s.feed(text)
        s.finish()
    except AssertionError as exc:  # html.parser's "fatal markup" signal, as bs4 treats it
        raise ExcerptRefused(
            "unreadable-parent", f"html.parser rejects the markup: {exc}"
        ) from None
    return s


def scan(text: str) -> Node:
    """The document tree (root is a `[document]` node)."""
    return _scan(text).root


def tree_matches_bs4(text: str) -> list[str]:
    """Differences between `scan`'s tree and BeautifulSoup(html.parser)'s. Empty = identical."""
    from bs4 import BeautifulSoup
    from bs4.element import Tag

    def key(name: str, line: int | None, col: int | None) -> tuple[str, int | None, int | None]:
        return (name, line, col)

    mine = [
        (key(n.name, n.line, n.col), key(n.parent.name, n.parent.line, n.parent.col))
        for n in scan(text).walk()
        if n.parent is not None
    ]
    soup = BeautifulSoup(text, "html.parser")
    theirs = []
    for t in soup.descendants:
        if isinstance(t, Tag):
            p = t.parent
            pk = (
                key("[document]", 0, 0)
                if p is None or p is soup
                else key(p.name, p.sourceline, p.sourcepos)
            )
            theirs.append((key(t.name, t.sourceline, t.sourcepos), pk))
    if mine == theirs:
        return []
    out = [f"element count {len(mine)} vs BeautifulSoup {len(theirs)}"]
    for i, (a, b) in enumerate(zip(mine, theirs, strict=False)):
        if a != b:
            out.append(f"first difference at element {i}: {a[0]} in {a[1]} vs {b[0]} in {b[1]}")
            break
    return out


def find_container(root: Node) -> Node:
    """<body> (or the document), then down while one DESCEND child holds >= DOMINANCE of the text."""
    node = root
    for n in root.walk():
        if n.name == "body":
            node = n
            break
    while True:
        total = node.text_len
        nxt = [
            c
            for c in node.children
            if c.name in DESCEND and total > 0 and c.text_len >= DOMINANCE * total
        ]
        if len(nxt) != 1:
            return node
        node = nxt[0]


def _is_section_start(node: Node) -> bool:
    if node.name in HEADINGS or node.name == "section":
        return True
    if node.name in ("div", "header", "hgroup"):
        heads = [n for n in node.walk() if n.name in HEADINGS]
        return len(heads) == 1 and node.text_len > 0 and heads[0].text_len == node.text_len
    return False


@dataclass(frozen=True)
class Level:
    """One container and the cut points among its block children, in CHARACTERS."""

    node: Node
    edges: list[int]  # inner start, each block child's start, inner end
    heads: frozenset[int]
    starters: list[Node | None]  # per unit: the block child that starts it (None: bare text)


@dataclass(frozen=True)
class Layout:
    """A parsed parent: the exact decode, the text runs and the dominant container's level."""

    text: str
    codec: str
    bom: int
    runs: list[tuple[int, str]]
    run_keys: list[int]
    top: Level
    tree_diff: list[str]


def _decode(data: bytes, encoding: str | None) -> tuple[str, str, int]:
    """(text, codec, bom length): `data[bom:]` in the production parser's charset, exactly."""
    bom, codec = 0, (encoding or "utf-8")
    for mark, name in _BOMS:
        if data.startswith(mark):
            bom, codec = len(mark), name
            break
    try:
        text = data[bom:].decode(codec, "surrogateescape")
        exact = text.encode(codec, "surrogateescape") == data[bom:]
    except (UnicodeError, LookupError):
        exact = False
        text = ""
    if not exact:
        raise ExcerptRefused(
            "encoding-not-exact", f"the page does not round-trip through its charset {codec}"
        )
    return text, codec, bom


def _level(node: Node, run_keys: list[int]) -> Level:
    edges = [node.start_end]
    heads: set[int] = set()
    starter_at: dict[int, Node] = {}
    for child in node.children:
        if child.name not in BLOCKS:
            continue
        at = child.start
        if len(edges) == 1 and not starter_at:
            # no visible text before the first block child: it starts the first unit
            lo, hi = bisect.bisect_left(run_keys, node.start_end), bisect.bisect_left(run_keys, at)
            if lo == hi:
                at = node.start_end
        if at > edges[-1]:
            edges.append(at)
        if at == edges[-1] and at not in starter_at:
            starter_at[at] = child
            if _is_section_start(child):
                heads.add(at)
    if node.inner_end > edges[-1]:
        edges.append(node.inner_end)
    return Level(
        node=node,
        edges=edges,
        heads=frozenset(heads),
        starters=[starter_at.get(e) for e in edges[:-1]],
    )


def layout(data: bytes, encoding: str | None) -> Layout:
    text, codec, bom = _decode(data, encoding)
    s = _scan(text)
    run_keys = [r[0] for r in s.text_runs]
    return Layout(
        text=text,
        codec=codec,
        bom=bom,
        runs=s.text_runs,
        run_keys=run_keys,
        top=_level(find_container(s.root), run_keys),
        tree_diff=tree_matches_bs4(text),
    )


def _visible(lay: Layout, a: int, b: int) -> str:
    lo, hi = bisect.bisect_left(lay.run_keys, a), bisect.bisect_left(lay.run_keys, b)
    return " ".join(t for _at, t in lay.runs[lo:hi])


def _byte_map(lay: Layout, chars: list[int]) -> dict[int, int]:
    out: dict[int, int] = {}
    pos, at = 0, lay.bom
    for c in sorted(set(chars)):
        at += len(lay.text[pos:c].encode(lay.codec, "surrogateescape"))
        pos = c
        out[c] = at
    return out


def _production_encoding(data: bytes) -> str | None:
    from km.ingest.parse import html_to_markdown_encoded

    return html_to_markdown_encoded(data)[1]


def cut_points(data: bytes) -> list[int]:
    """The legal cut points of the page's dominant container, as parent byte offsets."""
    lay = layout(data, _production_encoding(data))
    at = _byte_map(lay, lay.top.edges)
    return [at[e] for e in lay.top.edges]


def _split_at(lay: Layout, data: bytes, x: int) -> str | None:
    """The text before byte offset `x`, or None when `x` is inside a character: the two halves do
    not decode to the page's text. In UTF-8 and the double-byte sets a split character decodes to
    something else; in UTF-16 half a code unit makes the decoder RAISE even under
    "surrogateescape" (fold verification, finding N2), which is the same answer."""
    try:
        left = data[lay.bom : x].decode(lay.codec, "surrogateescape")
        right = data[x:].decode(lay.codec, "surrogateescape")
    except UnicodeDecodeError:
        return None
    return left if left + right == lay.text else None


def check_record_range(data: bytes, rng: dict[str, object]) -> list[str]:
    """Problems with an html record's byte range, re-derived from the PARENT bytes (`verify`).

    Given the recorded body, the legal excerpt is ONE list of parent byte ranges: the frame before
    the content, the start tag (and heading) of each section the body lies inside, the body, those
    sections' end tags, the frame after. This rebuilds that list the way the cut does and compares
    it with the recorded segments. The body itself must start and end at cut points (between block
    elements) of the page's content container or of a section container inside it, on character
    boundaries. Empty = none."""
    pair = as_pair(rng.get("body"))
    if pair is None:
        return ["the record's range has no body [start, end]"]
    a, b = pair
    try:
        lay = layout(data, _production_encoding(data))
    except ExcerptRefused as exc:
        return [f"the parent cannot be cut ({exc.code})"]
    if lay.tree_diff:
        return ["the scanner's tree of the parent is not the production parser's"]
    if not (lay.bom <= a < b <= len(data)):
        return [f"the recorded body {a}:{b} is not inside the parent"]
    chars: list[int] = []
    for x in (a, b):
        left = _split_at(lay, data, x)
        if left is None:
            return [f"the recorded body {a}:{b} cuts through a multi-byte character (offset {x})"]
        chars.append(len(left))
    ca, cb = chars
    level, entered = lay.top, []
    while ca not in level.edges:
        inside = [
            n
            for n in level.starters
            if n is not None and n.name in DESCEND and n.start_end <= ca < n.inner_end
        ]
        if len(inside) != 1 or len(entered) >= _MAX_DEPTH:
            return [
                f"the recorded body {a}:{b} does not start at a cut point of the page's content "
                "(between block elements of the content container or of a section inside it)"
            ]
        level = _level(inside[0], lay.run_keys)
        entered = [*entered, level]
    if cb not in level.edges:
        return [
            f"the recorded body {a}:{b} does not end at a cut point of the container it starts "
            "in (between block elements): it would split an element"
        ]
    pieces, body = _pieces(lay, entered, ca, cb)
    segments, _body_bytes, _built = _to_bytes(lay, data, pieces, body)
    if rng.get("segments") != segments:
        return [
            "the recorded segments are not the page frame, the entered sections' tags and the "
            "body, in order (the one legal excerpt of this body)"
        ]
    return []


def _kept_open(level: Level) -> tuple[int, int]:
    """What an ENTERED section keeps before the run chosen further down: its start tag, and its
    own heading when the heading is its first block (characters)."""
    first = level.starters[0] if level.starters else None
    if first is not None and first.name in HEADINGS and len(level.edges) > 2:
        return level.node.start, level.edges[1]
    return level.node.start, level.node.start_end


def _pieces(lay: Layout, entered: list[Level], a: int, b: int) -> tuple[list[tuple[int, int]], int]:
    """The excerpt as character ranges of the parent, and the index of the run among them:
    the frame before the dominant container's content; for each section entered below it, its
    start tag (and heading); the run; the entered sections' end tags; the frame after."""
    top = lay.top
    pieces = [(0, top.edges[0])]
    for lvl in entered:
        lo, hi = _kept_open(lvl)
        # the run may begin with the section's own heading: then only the start tag is kept here
        pieces.append((lo, hi) if hi <= a else (lvl.node.start, lvl.node.start_end))
    body = len(pieces)
    pieces.append((a, b))
    pieces.extend((lvl.node.inner_end, lvl.node.end) for lvl in reversed(entered))
    pieces.append((top.edges[-1], len(lay.text)))
    return pieces, body


def _to_bytes(
    lay: Layout, data: bytes, pieces: list[tuple[int, int]], body: int
) -> tuple[list[list[int]], tuple[int, int], bytes]:
    at = _byte_map(lay, [x for p in pieces for x in p])
    spans = [(at[lo], at[hi]) for lo, hi in pieces]
    if lay.bom and spans[0][0] == lay.bom:
        spans[0] = (0, spans[0][1])
    segments = [[lo, hi] for lo, hi in spans if hi > lo]
    return segments, spans[body], b"".join(data[lo:hi] for lo, hi in segments)


def excerpt_html(
    data: bytes,
    *,
    parent_path: str,
    meter: Meter,
    seed: str = "0",
    cap_pe: int = CAP_PE,
    byte_range: tuple[int, int] | None = None,
    min_fill: float = sizing.MIN_FILL,
    fmt: str = "html",
) -> Excerpt:
    """One excerpt of an html parent. `byte_range` (parent bytes, end exclusive; both ends must be
    cut points of the page's dominant container) replaces the seeded section run."""
    limit = sizing.cap_tokens(cap_pe)
    min_fill = sizing.check_min_fill(min_fill)
    parent_sha = hashlib.sha256(data).hexdigest()
    parent = meter.measure(data, fmt)
    lay = layout(data, parent.encoding)
    if lay.tree_diff:
        raise ExcerptRefused(
            "tree-mismatch",
            "the scanner's tree is not the production parser's: " + "; ".join(lay.tree_diff),
        )
    top = lay.top
    at = _byte_map(lay, top.edges)
    cuts = [at[e] for e in top.edges]
    char_of = {at[e]: e for e in top.edges}

    def finish(
        pieces: list[tuple[int, int]],
        body: int,
        *,
        method: str,
        chosen_seed: str | None,
        boundaries: dict[str, str],
        checks: dict[str, object],
        out: bytes | None = None,
        measured: Measurement | None = None,
    ) -> Excerpt:
        segments, body_bytes, built = _to_bytes(lay, data, pieces, body)
        return textcut.finish(
            data=data,
            fmt=fmt,
            parent_path=parent_path,
            parent_sha=parent_sha,
            parent=parent,
            out=built if out is None else out,
            measured=meter.measure(built, fmt) if measured is None else measured,
            segments=segments,
            body=body_bytes,
            method=method,
            seed=chosen_seed,
            boundaries=boundaries,
            cap_pe=cap_pe,
            meter=meter,
            checks={"tree_matches_production_parser": True, "cut_points": len(cuts), **checks},
            reported_encoding=parent.encoding,
            min_fill=None if chosen_seed is None else min_fill,
        )

    if byte_range is not None:
        a, b = byte_range
        if isinstance(a, bool) or isinstance(b, bool) or not (0 <= a < b <= len(data)):
            raise ExcerptRefused("bad-range", f"byte range {a}:{b} is not inside the file")
        for x in (a, b):
            if x < lay.bom or _split_at(lay, data, x) is None:
                raise ExcerptRefused(
                    "splits-character", f"byte offset {x} is inside a multi-byte character"
                )
        if a not in char_of or b not in char_of:
            raise ExcerptRefused(
                "splits-element",
                f"byte range {a}:{b} does not start and end between block elements of the page's "
                f"content container ({len(cuts)} legal cut points)",
            )
        pieces, body = _pieces(lay, [], char_of[a], char_of[b])
        return finish(
            pieces,
            body,
            method="byte-range",
            chosen_seed=None,
            boundaries={"start": "element", "end": "element"},
            checks={"container_depth": 0},
        )
    if parent.chunk_tokens <= limit:
        raise ExcerptRefused(
            "parent-within-cap",
            f"the parent measures {sizing.pe_of_tokens(parent.chunk_tokens)} pe, within the cap of "
            f"{cap_pe} pe: it enters whole",
        )

    frame = meter.estimate(_visible(lay, 0, top.edges[0])) + meter.estimate(
        _visible(lay, top.edges[-1], len(lay.text))
    )
    level, entered = top, []
    for _depth in range(_MAX_DEPTH):
        if len(level.edges) < 3:
            raise ExcerptRefused(
                "no-boundaries",
                "the content container has no block element to cut between "
                f"({len(level.edges) - 1} unit at depth {len(entered)})",
            )
        edges = level.edges
        offs = _byte_map(lay, edges)
        units = [
            Unit(
                start=offs[lo],
                end=offs[hi],
                est_tokens=meter.estimate(_visible(lay, lo, hi)),
                section_start=lo in level.heads,
            )
            for lo, hi in zip(edges, edges[1:], strict=False)
        ]
        byte_to_char = {offs[e]: e for e in edges}
        kept = sum(meter.estimate(_visible(lay, *_kept_open(lvl))) for lvl in entered)
        now = list(entered)

        def build(
            run: Run,
            _now: list[Level] = now,
            _b2c: dict[int, int] = byte_to_char,
            _units: list[Unit] = units,
        ) -> bytes:
            pieces, body = _pieces(
                lay, _now, _b2c[_units[run.start].start], _b2c[_units[run.end - 1].end]
            )
            return _to_bytes(lay, data, pieces, body)[2]

        try:
            run, out, measured, rounds = sizing.fit_run(
                units,
                overhead_tokens=frame + kept,
                cap_pe=cap_pe,
                parent_sha256=parent_sha,
                seed=seed,
                build=build,
                measure=lambda blob: meter.measure(blob, fmt),
                min_fill=min_fill,
            )
        except ExcerptRefused as exc:
            blocked = exc.blocked_unit
            target = level.starters[blocked] if blocked is not None else None
            if (
                exc.code not in ("unit-over-cap", "excerpt-too-small")
                or target is None
                or target.name not in DESCEND
            ):
                raise
            # the block in the way is itself a section: enter it and choose among ITS blocks
            level = _level(target, lay.run_keys)
            entered = [*entered, level]
            continue
        a, b = byte_to_char[units[run.start].start], byte_to_char[units[run.end - 1].end]
        pieces, body = _pieces(lay, entered, a, b)
        path = "/".join([top.node.name, *[lvl.node.name for lvl in entered]])
        return finish(
            pieces,
            body,
            method="html-sections",
            chosen_seed=seed,
            boundaries={"start": run.start_boundary, "end": run.end_boundary},
            checks={
                "container_depth": len(entered),
                "container_path": path,
                "units": len(units),
                "run_units": [run.start, run.end],
                "estimate_tokens": run.est_tokens,
                "frame_estimate_tokens": frame + kept,
                "fit_rounds": rounds,
            },
            out=out,
            measured=measured,
        )
    raise ExcerptRefused("no-boundaries", f"no cuttable container within {_MAX_DEPTH} levels")
