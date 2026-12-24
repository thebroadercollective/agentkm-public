"""OI-433 L17 synthetic re-test (owner ruling R-145-36): the TABLE GENERATOR — seeded, invented content, KNOWN grid.

A :class:`TableSpec` is the printed table: every cell with its row, column, spans, text and kind. Everything the
scorer treats as truth is derived from the spec and from nothing else (never from a reader's emission): the full printed
grid (:meth:`TableSpec.grid`), the truth record (:meth:`TableSpec.truth`: per column its header path, per body row its
key and its cells, per row-spanned cell its extent) and the oracle emission (:meth:`TableSpec.to_html`, the HTML a
perfect reader would write, used only by the dry run's stub and the scorer's own known-good).

SHAPES (``klass`` in brackets). Row spans in the BODY (the merged-row tables R-145-36 asks for; klass ``body``):
``group`` (a leading label column, one label per group of rows), ``nested`` (two leading label columns, sub-groups
inside groups), ``mid`` (the spanned column sits between measure columns), ``tail`` (a remarks column spanning the
group at the right edge), ``long`` (group labels longer than the grid writer's fill bound) and ``both`` (a two-row
header with spans AND merged body rows). Row spans in the HEADER only (klass ``header``): ``header``. No row span at
all (klass ``control``): ``plain`` (the group label printed in every row) and ``colspan`` (a two-row header whose only
spans are column spans).

GUARANTEES the scorer relies on (asserted by :func:`audit_spec`, executed for every page of a pack by ``pack.py``):
every row key is unique in its table; no two cells of one body row carry the same text; every leaf header is unique;
any two distinct non-numeric texts of one table are at most ``MAX_SIMILARITY`` alike (so a misread cell cannot be taken
for another); a measure value is unique in its table.

RANGES are anchored on the row-spanned tables the layout reader emitted on real pages at the last ingestion sitting
(read model-free from the kept capture root, counts only): 5-40 written rows, 2-12 columns, row spans 2-10, the
spanned column mostly first, 1-10 spanned cells per table, spanned-cell text 12 characters at the median and up to 122.

Deterministic: one ``random.Random(seed)`` per table; no clock, no environment, no model.
"""

from __future__ import annotations

import difflib
import html as html_mod
import random
from dataclasses import dataclass
from typing import Any

from oi433_l17syn.lexicon import LEX, RTL

BODY_SHAPES = ("group", "nested", "mid", "tail", "long", "both")
HEADER_SHAPES = ("header",)
CONTROL_SHAPES = ("plain", "colspan")
SHAPES = BODY_SHAPES + HEADER_SHAPES + CONTROL_SHAPES
KLASS = {
    **dict.fromkeys(BODY_SHAPES, "body"),
    **dict.fromkeys(HEADER_SHAPES, "header"),
    **dict.fromkeys(CONTROL_SHAPES, "control"),
}
#: two distinct non-numeric texts of one table are never more alike than this (difflib ratio over folded text)
MAX_SIMILARITY = 0.7
PERSIAN_DIGITS = "۰۱۲۳۴۵۶۷۸۹"
ARABIC_DIGITS = "٠١٢٣٤٥٦٧٨٩"
ARABIC_PERCENT = "\u066a"
#: group sizes (rows one merged label covers), weighted like the real emitted spans: mostly 2-3, a tail to 10
GROUP_SIZES = (2, 2, 2, 2, 2, 2, 3, 3, 3, 4, 4, 5, 6, 7, 8, 10)


@dataclass(frozen=True)
class Cell:
    row: int
    col: int
    rowspan: int
    colspan: int
    text: str
    kind: str  # header | label | key | value | cat | note | empty


@dataclass(frozen=True)
class TableSpec:
    lang: str
    shape: str
    header_rows: int
    n_rows: int
    n_cols: int
    cells: tuple[Cell, ...]
    key_col: int
    label_cols: tuple[int, ...]

    @property
    def klass(self) -> str:
        return KLASS[self.shape]

    @property
    def rtl(self) -> bool:
        return self.lang in RTL

    def grid(self) -> dict[tuple[int, int], Cell]:
        """The PRINTED table: every grid position holds the cell that covers it."""
        out: dict[tuple[int, int], Cell] = {}
        for c in self.cells:
            for dr in range(c.rowspan):
                for dc in range(c.colspan):
                    out[(c.row + dr, c.col + dc)] = c
        return out

    def to_html(self) -> str:
        """The ORACLE emission: the table as a perfect reader writes it (``<thead>`` / ``<tbody>``, ``<td>`` cells,
        logical column order — also for a right-to-left table)."""
        rows: dict[int, list[Cell]] = {}
        for c in sorted(self.cells, key=lambda x: (x.row, x.col)):
            rows.setdefault(c.row, []).append(c)

        def tr(r: int) -> str:
            tds = []
            for c in rows.get(r, []):
                attrs = (f' rowspan="{c.rowspan}"' if c.rowspan > 1 else "") + (
                    f' colspan="{c.colspan}"' if c.colspan > 1 else ""
                )
                tds.append(f"<td{attrs}>{html_mod.escape(c.text, quote=False)}</td>")
            return "<tr>" + "".join(tds) + "</tr>"

        head = "".join(tr(r) for r in range(self.header_rows))
        body = "".join(tr(r) for r in range(self.header_rows, self.n_rows))
        return f"<table><thead>{head}</thead><tbody>{body}</tbody></table>"

    def truth(self) -> dict[str, Any]:
        """The truth record the scorer reads (JSON-able): columns, body rows, row-spanned cells."""
        g = self.grid()
        columns = []
        for col in range(self.n_cols):
            path = []
            for r in range(self.header_rows):
                t = g[(r, col)].text
                if t and (not path or path[-1] != t):
                    path.append(t)
            body_kinds = {g[(r, col)].kind for r in range(self.header_rows, self.n_rows)} - {
                "empty"
            }
            columns.append(
                {
                    "leaf": path[-1] if path else "",
                    "path": path,
                    "kind": sorted(body_kinds)[0] if body_kinds else "empty",
                }
            )
        rows = []
        for r in range(self.header_rows, self.n_rows):
            rows.append(
                {
                    "key": g[(r, self.key_col)].text,
                    "cells": [g[(r, col)].text for col in range(self.n_cols)],
                    # a label slot is the span's OWN row or a COVERED row (the grid writer fills only the latter)
                    "own": [g[(r, col)].row == r for col in range(self.n_cols)],
                }
            )
        spans = [
            {
                "row": c.row,
                "col": c.col,
                "rowspan": c.rowspan,
                "text": c.text,
                "header": c.row < self.header_rows,
            }
            for c in self.cells
            if c.rowspan > 1
        ]
        return {
            "lang": self.lang,
            "shape": self.shape,
            "klass": self.klass,
            "header_rows": self.header_rows,
            "n_rows": self.n_rows,
            "n_cols": self.n_cols,
            "key_col": self.key_col,
            "label_cols": list(self.label_cols),
            "columns": columns,
            "rows": rows,
            "spans": spans,
        }


# ------------------------------------------------------------------------------------------------- text supply


def fold_basic(text: str) -> str:
    """The generator's own comparison fold (the scorer's ``score.fold`` is a superset)."""
    return "".join(text.casefold().split())


def similar(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, fold_basic(a), fold_basic(b), autojunk=False).ratio()


def localise_digits(text: str, lang: str, native: bool) -> str:
    if not native or lang not in RTL:
        return text
    digits = PERSIAN_DIGITS if lang == "fa" else ARABIC_DIGITS
    return "".join(digits[int(ch)] if ch.isascii() and ch.isdigit() else ch for ch in text)


class _Texts:
    """Draws texts for one table and keeps them apart (unique, and non-numeric ones at most MAX_SIMILARITY alike)."""

    def __init__(
        self, rng: random.Random, lang: str, latin_keys: bool, native_digits: bool
    ) -> None:
        self.rng = rng
        self.lang = lang
        self.lex = LEX[lang]
        self.latin_keys = latin_keys
        self.native_digits = native_digits
        self.words: list[str] = []
        self.numbers: set[str] = set()

    def _ok(self, text: str) -> bool:
        return all(similar(text, w) <= MAX_SIMILARITY for w in self.words)

    def word(self, pool: str) -> str:
        options = [t for t in self.lex[pool] if t not in self.words]
        self.rng.shuffle(options)
        for t in options:
            if self._ok(t):
                self.words.append(t)
                return t
        raise ValueError(f"lexicon pool {pool!r} of {self.lang!r} exhausted")

    def key(self) -> str:
        for _ in range(400):
            if self.latin_keys:
                letters = "".join(self.rng.choice("ABCDEFGHJKLMNPRSTUVWXZ") for _ in range(2))
                t = f"{letters}-{self.rng.randrange(100, 1000)}"
            else:
                t = localise_digits(
                    f"{self.rng.randrange(100, 1000)}:{self.rng.randrange(10, 100)}",
                    self.lang,
                    self.native_digits,
                )
            if t not in self.words and self._ok(t):
                self.words.append(t)
                return t
        raise ValueError("no distinct key left")

    def value(self) -> str:
        for _ in range(400):
            style = self.rng.randrange(4)
            if style == 0:
                t = str(self.rng.randrange(10, 9999))
            elif style == 1:
                t = f"{self.rng.randrange(1, 999)}.{self.rng.randrange(0, 10)}"
            elif style == 2:
                t = f"{self.rng.randrange(0, 99)}.{self.rng.randrange(10, 100)}"
            else:  # a font without Latin letters has no ASCII percent sign: the Arabic one
                t = f"{self.rng.randrange(1, 100)}{'%' if self.latin_keys else ARABIC_PERCENT}"
            if t not in self.numbers:
                self.numbers.add(t)
                return localise_digits(t, self.lang, self.native_digits)
        raise ValueError("no distinct value left")


def _group_sizes(rng: random.Random, n_rows: int, single_share: float) -> list[int]:
    sizes: list[int] = []
    left = n_rows
    while left > 0:
        if left == 1:
            sizes.append(1)
            break
        s = 1 if rng.random() < single_share else rng.choice(GROUP_SIZES)
        s = min(s, left)
        if left - s == 1 and s > 1 and rng.random() < 0.7:
            s = min(s + 1, left)  # avoid a stray single row at the end most of the time
        sizes.append(s)
        left -= s
    if all(s == 1 for s in sizes) and n_rows >= 2:
        sizes = [2] + [1] * (n_rows - 2)
    return sizes


def make_table(
    seed: int, lang: str, shape: str, *, latin_keys: bool = True, max_body_rows: int = 40
) -> TableSpec:
    """One table. ``latin_keys`` False (a font without Latin letters) gives digit-only row keys and the Arabic percent sign. A draw that runs a
    word pool dry or breaks a guarantee is redrawn (same seed, next attempt, a smaller body), so the result is a pure
    function of the arguments."""
    if shape not in SHAPES:
        raise ValueError(f"unknown shape {shape!r}")
    last: Exception | None = None
    for attempt in range(12):
        try:
            return _make_table(
                random.Random(f"{seed}:{attempt}"),
                lang,
                shape,
                latin_keys=latin_keys,
                max_body_rows=max(4, max_body_rows - 4 * attempt),
            )
        except ValueError as exc:
            last = exc
    raise ValueError(f"no valid {shape!r} table for seed {seed}: {last}")


def _make_table(
    rng: random.Random, lang: str, shape: str, *, latin_keys: bool, max_body_rows: int
) -> TableSpec:
    tx = _Texts(rng, lang, latin_keys, native_digits=lang in RTL and rng.random() < 0.3)
    # body size: mostly 5-16 rows, a tail to 40 (the real emitted tables: 5-40 written rows)
    n_body = rng.choice((4, 5, 6, 6, 7, 8, 8, 9, 10, 10, 12, 12, 14, 16, 18, 20, 24, 28, 34, 40))
    n_body = min(n_body, max_body_rows, 20 if shape == "nested" else 40)
    n_values = rng.choice((1, 2, 2, 3, 3, 3, 4, 4, 5, 6))
    two_row_header = shape in ("both", "header", "colspan")
    if two_row_header:
        n_values = max(n_values, 2)
    header_rows = 2 if two_row_header else 1
    with_cat = shape in ("group", "nested", "plain", "both") and rng.random() < 0.3
    with_note = shape == "tail" or (shape in ("group", "plain") and rng.random() < 0.15)

    # ---- columns, in logical order
    cols: list[tuple[str, str]] = []  # (kind, header text)
    if shape in ("group", "long", "both", "plain"):
        cols.append(("label", tx.word("group_heads")))
    elif shape == "nested":
        cols.append(("label", tx.word("group_heads")))
        cols.append(("label", tx.word("group_heads")))
    cols.append(("key", tx.word("key_heads")))
    value_heads = [tx.word("value_heads") for _ in range(n_values)]
    for i, h in enumerate(value_heads):
        cols.append(("value", h))
        if shape == "mid" and i == 0:
            cols.append(("label", tx.word("group_heads")))
    if shape == "mid" and n_values == 1:
        cols.append(("value", tx.word("value_heads")))
    if with_cat:
        cols.append(("cat", tx.word("cat_heads")))
    if with_note:
        cols.append(("note", tx.word("note_heads")))
    n_cols = len(cols)
    label_cols = tuple(i for i, (k, _h) in enumerate(cols) if k == "label")
    key_col = next(i for i, (k, _h) in enumerate(cols) if k == "key")
    note_col = next((i for i, (k, _h) in enumerate(cols) if k == "note"), None)

    cells: list[Cell] = []
    # ---- header
    if not two_row_header:
        for c, (_k, h) in enumerate(cols):
            cells.append(Cell(0, c, 1, 1, h, "header"))
    else:
        value_cols = [i for i, (k, _h) in enumerate(cols) if k == "value"]
        cut = max(1, len(value_cols) // 2)
        blocks = [value_cols[:cut], value_cols[cut:]]
        supers = [tx.word("super_heads") for b in blocks if b]
        covered = {c for b in blocks for c in b}
        for c, (_k, h) in enumerate(cols):
            if c in covered:
                continue
            if shape == "colspan":  # no row span: an empty top cell above the leaf header
                cells.append(Cell(0, c, 1, 1, "", "header"))
                cells.append(Cell(1, c, 1, 1, h, "header"))
            else:
                cells.append(Cell(0, c, 2, 1, h, "header"))
        for b, s in zip([b for b in blocks if b], supers, strict=True):
            cells.append(Cell(0, b[0], 1, len(b), s, "header"))
            for c in b:
                cells.append(Cell(1, c, 1, 1, cols[c][1], "header"))

    # ---- body groups
    spanning = shape in BODY_SHAPES
    sizes = (
        _group_sizes(rng, n_body, single_share=0.15)
        if (spanning or shape == "plain")
        else [1] * n_body
    )
    label_pool = "long_labels" if shape == "long" else "labels"
    if shape == "long":
        sizes = sizes[: len(LEX[lang]["long_labels"])] or [min(n_body, 3)]
        n_body = sum(sizes)
    if with_note:  # one distinct remark per group: at most as many groups as the pool holds
        sizes = sizes[: len(LEX[lang]["notes"])]
        n_body = sum(sizes)
    r = header_rows
    cat_pool = [tx.word("cats") for _ in range(rng.choice((2, 3, 4)))] if with_cat else []
    for size in sizes:
        label = tx.word(label_pool) if label_cols and shape != "tail" else ""
        group_cat = rng.choice(cat_pool) if with_cat else ""
        group_note = tx.word("notes") if with_note else ""
        # nested: the second label column splits the group into sub-groups
        sub_sizes = _group_sizes(rng, size, single_share=0.2) if shape == "nested" else [size]
        sub_at = 0
        for k in range(size):
            row = r + k
            for c, (kind, _h) in enumerate(cols):
                if kind == "label":
                    first = c == label_cols[0]
                    if shape == "plain":
                        cells.append(Cell(row, c, 1, 1, label, "label"))
                    elif first or shape != "nested":
                        if k == 0:
                            cells.append(Cell(row, c, size, 1, label, "label"))
                    else:  # nested second label column
                        start = sum(sub_sizes[:sub_at])
                        if k == start:
                            cells.append(
                                Cell(row, c, sub_sizes[sub_at], 1, tx.word("labels"), "label")
                            )
                            sub_at += 1
                elif kind == "key":
                    cells.append(Cell(row, c, 1, 1, tx.key(), "key"))
                elif kind == "value":
                    cells.append(Cell(row, c, 1, 1, tx.value(), "value"))
                elif kind == "cat":
                    cells.append(Cell(row, c, 1, 1, group_cat, "cat"))
                elif kind == "note":
                    if shape == "tail":
                        if k == 0:
                            cells.append(Cell(row, c, size, 1, group_note, "note"))
                    else:
                        cells.append(
                            Cell(
                                row,
                                c,
                                1,
                                1,
                                group_note if k == 0 else "",
                                "note" if k == 0 else "empty",
                            )
                        )
        r += size
    if shape == "tail" and note_col is not None:
        label_cols = (note_col,)
    spec = TableSpec(
        lang=lang,
        shape=shape,
        header_rows=header_rows,
        n_rows=header_rows + n_body,
        n_cols=n_cols,
        cells=tuple(sorted(cells, key=lambda x: (x.row, x.col))),
        key_col=key_col,
        label_cols=label_cols,
    )
    problems = audit_spec(spec)
    if problems:
        raise ValueError(f"generated table breaks its guarantees: {problems}")
    return spec


def audit_spec(spec: TableSpec) -> list[str]:
    """The guarantees of the module docstring, checked on one table; [] when they hold (the C2 item audit)."""
    out: list[str] = []
    g = spec.grid()
    want = {(r, c) for r in range(spec.n_rows) for c in range(spec.n_cols)}
    if set(g) != want:
        out.append("grid is not a full rectangle")
        return out
    covered = sum(c.rowspan * c.colspan for c in spec.cells)
    if covered != len(want):
        out.append("cells overlap")
    t = spec.truth()
    keys = [r["key"] for r in t["rows"]]
    if len(set(keys)) != len(keys) or not all(keys):
        out.append("row keys not unique")
    leaves = [c["leaf"] for c in t["columns"]]
    if len(set(leaves)) != len(leaves) or not all(leaves):
        out.append("leaf headers not unique")
    for r in t["rows"]:
        texts = [x for x in r["cells"] if x]
        if len(set(texts)) != len(texts):
            out.append("a body row repeats a text")
            break
    has_body_span = any(not s["header"] for s in t["spans"])
    has_header_span = any(s["header"] for s in t["spans"])
    if (spec.klass == "body") != has_body_span:
        out.append("klass does not match the body row spans")
    if spec.klass == "control" and (has_body_span or has_header_span):
        out.append("a control table carries a row span")
    if spec.klass == "header" and not has_header_span:
        out.append("a header table carries no header row span")
    words = sorted({c.text for c in spec.cells if c.text and not is_numeric(c.text)})
    for i, a in enumerate(words):
        for b in words[i + 1 :]:
            if similar(a, b) > MAX_SIMILARITY:
                out.append("two texts too alike")
                return out
    return out


def is_numeric(text: str) -> bool:
    """A measure value or a digit-only key: compared exactly, never by similarity."""
    t = "".join(text.split())
    for d in (PERSIAN_DIGITS, ARABIC_DIGITS):
        for i, ch in enumerate(d):
            t = t.replace(ch, str(i))
    return (
        bool(t)
        and all(ch.isdigit() or ch in ".%/-:\u066a\u066b" for ch in t)
        and any(ch.isdigit() for ch in t)
    )
