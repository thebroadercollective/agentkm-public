"""OI-433 L17 synthetic re-test (owner ruling R-145-36): the SCORER — an arm's page text against the KNOWN table.

No rater and no model: the truth is the generator's own record (``gen.TableSpec.truth()``), never the reader's
emission. An arm is what the production page loop wrote for the page (``replay.py``: ``legacy`` = the switch off,
``grid`` = the switch on, ``align`` = on without the label fill, report-only).

WHAT IS SCORED: ASSOCIATIONS, not column numbers. A table is useful downstream when each value sits under its own
header in its own row and each row carries its group label. So, per arm:

1. every GFM pipe table of the page is parsed (any number of them: a table the reader split is scored piece by piece);
2. a written row is ANCHORED to a truth row by its row key, found in any cell (keys are unique by construction);
3. the rows above a table's first anchored row are its header rows; a truth column is MAPPED to the written column
   whose header rows carry that column's leaf header (leaf headers are unique by construction);
4. for every anchored row and every mapped truth column the written cell is classed against the printed cell:
   ``right``; ``missing`` (written empty, printed not); ``wrong label`` (a label column holding ANOTHER group's
   label OF THAT SAME COLUMN: a fill copies a label down its own column and nowhere else); ``misplaced`` (the cell
   holds some other text of this table: a value under the wrong header, a key in the label column, the label of
   another label column that the legacy writer slid here); ``spurious`` (text where the page prints none); ``garbled`` (text that matches nothing printed: a
   misread, the same in both arms — both arms render one emission — and so in neither error count).

The old kit's component names are kept: ``own_wrong`` / ``own_missing`` (the row that prints the merged label),
``covered_wrong`` / ``covered_missing`` (the rows a merged label covers: where the grid writer FILLS), ``misplaced``;
plus ``val_missing`` and ``spurious``. ERRORS E = misplaced + own_wrong + covered_wrong + spurious (something false is
asserted); MISSING M = own_missing + covered_missing + val_missing (something true is absent). The paired class of a
page is ``better`` / ``same`` / ``worse`` for the grid arm against legacy by (E, M), E first. WRONG FILL = the grid
arm has more wrong labels (``covered_wrong`` + ``own_wrong``) than legacy: the switch put another group's label on a
row. It is read beside ``worse`` because a wrong fill usually REPLACES many slid cells: such a page is ``better`` by
the counts and still asserts a false grouping.

WHERE THE SWITCH ACTED (:func:`pair`; review r1 M1). ``acted`` = the two arms differ in at least one BODY row as
written (the rows from a table's first anchored row down). ``acted_header`` = they differ, and in header rows only:
the reader wrote a header row span and no body row span, so the page carries nothing the switch could fill or harm.
SCORED = the legacy arm anchors at least ``ANCHOR_MIN_SHARE`` of the printed rows AND carries the key column and
every label column under their headers (m2: an unfindable label column would hide a wrong fill).

KNOWN LIMIT (review r1 m8, not removed): a label of four characters or fewer matches exactly or not at all, so a
wrong fill whose copied label is ALSO misread by one character reads ``garbled``, not ``wrong label`` — a bias toward
PASS conditional on a misread, largest on zh (most merged labels there are that short).

TOLERANCE (EVAL.03, EVAL.12: no criterion needs the reader to reproduce text exactly). Text is compared after
:func:`fold` (NFKC, case, every whitespace and every format character — zero-width and bidi marks —, dash and digit
variants, Arabic letter forms and tatweel, Markdown emphasis and escapes, a ``$...$`` wrapper). NOT folded, each
leaving a cell ``garbled`` in both arms (lost cells, no bias): non-space control characters, variation selectors, the
Hangul fillers and the Braille blank, the combining grapheme joiner, Arabic harakat. A non-numeric text of four or
more characters also matches at a difflib ratio of
``MATCH_MIN``; a numeric text (a value, a digit-only key) matches exactly or not at all. Column ORDER is irrelevant
by construction (a right-to-left table read in either order scores the same).

Pure and byte-deterministic; no model, no network, no database.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from oi433_l17syn.gen import is_numeric

from km.common.jsonl import jsonl_lines

MATCH_MIN = 0.8
#: a page whose legacy arm anchors fewer than this share of the printed rows is UNSCORED (the reader's text is too
#: far from the page for the scorer to say anything; counted, bounded by the verdict rule)
ANCHOR_MIN_SHARE = 0.5
COMPONENTS = (
    "own_wrong",
    "own_missing",
    "covered_wrong",
    "covered_missing",
    "misplaced",
    "val_missing",
    "spurious",
)
ERROR_KEYS = ("misplaced", "own_wrong", "covered_wrong", "spurious")
MISSING_KEYS = ("own_missing", "covered_missing", "val_missing")
#: Arabic tatweel (a typographic stretch, never a letter) is dropped with every FORMAT character (category Cf: the
#: zero-width and bidi marks, the soft hyphen, the word joiner, the Arabic letter mark, the BOM)
_TATWEEL = "\u0640"
_MAP = str.maketrans(
    {
        **{chr(0x06F0 + i): str(i) for i in range(10)},
        **{chr(0x0660 + i): str(i) for i in range(10)},
        "٪": "%",
        "٫": ".",
        "ي": "ی",
        "ى": "ی",
        "ك": "ک",
        **dict.fromkeys("‐‑‒–—−", "-"),
    }
)
_ESC = re.compile(r"\\([|_*`\\\[\]()#$~<>%&-])")
_MATH = re.compile(r"^\$(.+)\$$", re.S)
_BR = re.compile(r"<br\s*/?>", re.I)
_EMPH = re.compile(r"^(\*\*|__|\*|_|`)(.*)\1$", re.S)


def fold(text: str) -> str:
    """The irrelevance fold (C1): two cell texts that fold equal are the same text."""
    t = unicodedata.normalize("NFKC", _BR.sub(" ", text or ""))
    t = "".join(
        ch for ch in _ESC.sub(r"\1", t) if ch != _TATWEEL and unicodedata.category(ch) != "Cf"
    )
    t = t.translate(_MAP).strip()
    for _ in range(2):
        m = _EMPH.match(t)
        if m:
            t = m.group(2).strip()
    m = _MATH.match(t)
    if m:
        t = m.group(1).strip()
    return "".join(t.casefold().split())


def same(written: str, printed: str) -> bool:
    """Folded ``written`` is the printed text (exactly; or, for a non-numeric text of >= 4 characters, closely)."""
    if written == printed:
        return True
    if not written or not printed or len(printed) < 4 or is_numeric(printed):
        return False
    return difflib.SequenceMatcher(None, written, printed, autojunk=False).ratio() >= MATCH_MIN


def best(written: str, candidates: dict[str, Any]) -> Any | None:
    """The value of the ONE candidate (folded text -> value) the written text is: exact first, else the single best
    close match (a tie is no match)."""
    if written in candidates:
        return candidates[written]
    if not written:
        return None
    scored = sorted(
        (
            (difflib.SequenceMatcher(None, written, c, autojunk=False).ratio(), c)
            for c in candidates
            if len(c) >= 4 and not is_numeric(c)
        ),
        reverse=True,
    )
    if not scored or scored[0][0] < MATCH_MIN:
        return None
    if len(scored) > 1 and scored[1][0] >= scored[0][0] - 1e-9:
        return None
    return candidates[scored[0][1]]


# ------------------------------------------------------------------------------------------------- GFM


_ROW = re.compile(r"^\s*\|.*\|\s*$")
_DELIM = re.compile(r"\s*:?-+:?\s*")


def gfm_tables(markdown: str) -> list[list[list[str]]]:
    """Every pipe table of a page text: runs of consecutive pipe lines -> rows of raw cell texts (delimiter rows
    dropped, an escaped pipe kept in its cell)."""
    tables: list[list[list[str]]] = []
    cur: list[list[str]] = []
    for line in (markdown or "").split("\n"):
        if _ROW.match(line):
            s = line.strip()
            cells = [c.replace("\\|", "|").strip() for c in re.split(r"(?<!\\)\|", s[1:-1])]
            if all(_DELIM.fullmatch(c) for c in cells) and any(
                "---" in c or ":" in c for c in cells
            ):
                continue
            cur.append(cells)
        elif cur:
            tables.append(cur)
            cur = []
    if cur:
        tables.append(cur)
    return tables


def render_gfm(rows: list[list[str]]) -> str:
    """Rows back to a pipe table (row 0 the header) — used by the output plants, never by the scorer."""
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]

    def line(r: list[str]) -> str:
        return "| " + " | ".join(c.replace("|", "\\|") for c in r) + " |"

    return "\n".join(
        [line(rows[0]), "| " + " | ".join(["---"] * width) + " |", *[line(r) for r in rows[1:]]]
    )


# ------------------------------------------------------------------------------------------------- locating


@dataclass
class Located:
    """Where the printed table sits in one arm's page text."""

    tables: list[list[list[str]]]
    #: (table index, written row index) -> truth body row index (first written row of each truth row only)
    anchors: dict[tuple[int, int], int] = field(default_factory=dict)
    #: table index -> {truth column -> written column}
    colmap: dict[int, dict[int, int]] = field(default_factory=dict)
    #: table index -> the written row index of its first anchored row (the rows above it are its header rows)
    first_body: dict[int, int] = field(default_factory=dict)
    duplicate_anchors: int = 0


def locate(truth: dict[str, Any], markdown: str) -> Located:
    tables = gfm_tables(markdown)
    loc = Located(tables=tables)
    keys = {fold(r["key"]): i for i, r in enumerate(truth["rows"])}
    leaves = {fold(c["leaf"]): i for i, c in enumerate(truth["columns"])}
    seen: set[int] = set()
    for ti, rows in enumerate(tables):
        first: int | None = None
        for ri, cells in enumerate(rows):
            hit = None
            for x in cells:
                hit = best(fold(x), keys)
                if hit is not None:
                    break
            if hit is None:
                continue
            if first is None:
                first = ri
            if hit in seen:
                loc.duplicate_anchors += 1
                continue
            seen.add(hit)
            loc.anchors[(ti, ri)] = hit
        if first is None:
            continue
        loc.first_body[ti] = first
        cmap: dict[int, int] = {}
        for cells in rows[:first]:
            for j, x in enumerate(cells):
                c = best(fold(x), leaves)
                if c is not None and c not in cmap:
                    cmap[c] = j
        loc.colmap[ti] = cmap
    return loc


# ------------------------------------------------------------------------------------------------- scoring


def score_page(truth: dict[str, Any], markdown: str) -> dict[str, Any]:
    """One arm's page text against the printed table: the components, the counts they come from, E and M."""
    loc = locate(truth, markdown)
    comp = dict.fromkeys(COMPONENTS, 0)
    right = garbled = unmapped = 0
    label_cols = set(truth["label_cols"])
    table_texts = {fold(x) for r in truth["rows"] for x in r["cells"] if x}
    table_texts |= {fold(p) for c in truth["columns"] for p in c["path"] if p}
    # M2 (review r1): a fill can only copy a label DOWN ITS OWN COLUMN, so a wrong label is another label of the SAME
    # column. A label of another column in this slot is what the legacy slide leaves: ``misplaced``.
    col_labels = {
        c: {fold(r["cells"][c]) for r in truth["rows"] if r["cells"][c]} for c in label_cols
    }
    required = {int(truth["key_col"]), *label_cols}
    anchored_tables = sorted({ti for ti, _ri in loc.anchors})
    required_mapped = bool(anchored_tables) and all(
        required <= set(loc.colmap.get(ti, {})) for ti in anchored_tables
    )
    for (ti, ri), r in sorted(loc.anchors.items()):
        written = loc.tables[ti][ri]
        cmap = loc.colmap.get(ti, {})
        row = truth["rows"][r]
        for c in range(truth["n_cols"]):
            if c not in cmap:
                unmapped += 1
                continue
            j = cmap[c]
            x = fold(written[j]) if j < len(written) else ""
            t = fold(row["cells"][c])
            is_label = c in label_cols
            own = bool(row["own"][c])
            if not t:
                if x:
                    comp["spurious"] += 1
                else:
                    right += 1
            elif same(x, t):
                right += 1
            elif not x:
                comp[
                    ("own_missing" if own else "covered_missing") if is_label else "val_missing"
                ] += 1
            else:
                others = {o: 1 for o in table_texts if o != t}
                if best(x, others) is None:
                    garbled += 1
                elif is_label and best(x, {o: 1 for o in col_labels[c] if o != t}) is not None:
                    comp["own_wrong" if own else "covered_wrong"] += 1
                else:
                    comp["misplaced"] += 1
    n_rows = len(truth["rows"])
    return {
        "components": comp,
        "E": sum(comp[k] for k in ERROR_KEYS),
        "M": sum(comp[k] for k in MISSING_KEYS),
        "right": right,
        "garbled": garbled,
        "unmapped": unmapped,
        "tables": len(loc.tables),
        "rows_anchored": len(loc.anchors),
        "rows_printed": n_rows,
        "anchored_share": round(len(loc.anchors) / n_rows, 4) if n_rows else 0.0,
        "duplicate_anchors": loc.duplicate_anchors,
        "required_mapped": required_mapped,
    }


def body_rows(truth: dict[str, Any], markdown: str) -> list[tuple[str, ...]] | None:
    """The BODY rows an arm wrote, as written (cells stripped, nothing folded): in every pipe table that carries a
    printed row key, the rows from its first anchored row down. ``None`` = no table of the page carries a row key
    (body and header cannot be told apart)."""
    loc = locate(truth, markdown)
    if not loc.first_body:
        return None
    return [
        tuple(cells)
        for ti, first in sorted(loc.first_body.items())
        for cells in loc.tables[ti][first:]
    ]


def compare(arm: dict[str, Any], legacy: dict[str, Any]) -> str:
    """``better`` / ``same`` / ``worse`` of an arm against legacy: fewer false assertions first, then fewer gaps."""
    a, b = (arm["E"], arm["M"]), (legacy["E"], legacy["M"])
    return "better" if a < b else "worse" if a > b else "same"


def _label_wrong(s: dict[str, Any]) -> int:
    return int(s["components"]["covered_wrong"]) + int(s["components"]["own_wrong"])


def pair(truth: dict[str, Any], arms: dict[str, str]) -> dict[str, Any]:
    """One page's paired reading from its arms' page texts (``legacy`` and ``grid`` required; ``align`` optional)."""
    s = {a: score_page(truth, md) for a, md in arms.items()}
    acted_any = arms["grid"] != arms["legacy"]
    # M1 (review r1): THE KEY IS THE SWITCH ACTING ON THE BODY — the two arms differ in at least one body row as
    # written. A page whose arms differ in header rows only (a header row span repaired, no body row span written)
    # carries nothing the switch could harm or fill: it is ``acted_header`` and never enters a gated term. No outcome
    # and no emission is in the key (OI-446). A page with no row key in the legacy arm cannot be split: it stays acted
    # (and is unscored).
    lb, gb = body_rows(truth, arms["legacy"]), body_rows(truth, arms["grid"])
    acted = acted_any and (lb is None or lb != gb)
    out: dict[str, Any] = {
        "acted": acted,
        "acted_any": acted_any,
        "acted_header": acted_any and not acted,
        # m2 (review r1): scored only when the key column and every label column are mapped in the LEGACY arm — a
        # label column the scorer cannot find hides a wrong fill; a table piece with no header row compares nothing.
        # The grid arm is not in this condition: a page may not leave the scored set by what the switch wrote.
        "scored": s["legacy"]["anchored_share"] >= ANCHOR_MIN_SHARE
        and s["legacy"]["required_mapped"],
        "scores": s,
        "grid": compare(s["grid"], s["legacy"]),
        # X1 (review r2): a row key the switch-on text carries on MORE rows than the switch-off text is a key the
        # switch copied onto a row that is not its own (a phantom row span on a key cell): that row's values stand
        # under the wrong key. The duplicate row is no anchor, so no cell count sees it; the flag does.
        "wrong_fill": _label_wrong(s["grid"]) > _label_wrong(s["legacy"])
        or s["grid"]["duplicate_anchors"] > s["legacy"]["duplicate_anchors"],
        # n5 (review r2), report-only: the switch-on text reads LESS than the switch-off text (it lacks the key or a
        # label column the switch-off text has, or anchors fewer rows) — the one way the legacy-only ``scored`` rule
        # could keep a page the grid arm cannot be read on
        "grid_reads_less": (s["legacy"]["required_mapped"] and not s["grid"]["required_mapped"])
        or s["grid"]["rows_anchored"] < s["legacy"]["rows_anchored"],
    }
    if "align" in s:
        out["align"] = compare(s["align"], s["legacy"])
    return out


# ------------------------------------------------------------------------------------------------- the emission


def span_extent(truth: dict[str, Any], table_htmls: list[str]) -> str:
    """REPORT-ONLY attribution, and the quantity the real-scan labels measure (``transfer.py``): the reader's emitted
    BODY row spans against the printed ones (a header row span is skipped: review r1 M1). ``none`` (no body cell with
    rowspan > 1 emitted), ``phantom`` (a span whose text is
    no printed merged cell), ``long`` (a span deeper than printed), ``short`` (shallower), ``exact``. The worst class
    over the page's emitted spans, in that order."""
    from bs4 import BeautifulSoup

    from km.evalx.ocr_normalize import _cell_rowspan

    printed = {fold(s["text"]): int(s["rowspan"]) for s in truth["spans"] if not s["header"]}
    header_texts = {fold(p): 1 for c in truth["columns"] for p in c["path"] if p}
    seen: set[str] = set()
    for html in table_htmls:
        for cell in BeautifulSoup(html, "html.parser").find_all(["td", "th"]):
            rs = _cell_rowspan(cell)
            if rs <= 1:
                continue
            text = fold(cell.get_text(strip=True))
            want = best(text, printed)
            if want is None and (cell.find_parent("thead") or best(text, header_texts) is not None):
                continue  # a HEADER row span (M1): not what the switch fills, not what the transfer labels measure
            if want is None:
                seen.add("phantom")
            elif rs > want:
                seen.add("long")
            elif rs < want:
                seen.add("short")
            else:
                seen.add("exact")
    for k in ("phantom", "long", "short", "exact"):
        if k in seen:
            return k
    return "none"


# ------------------------------------------------------------------------------------------------- the C1 probes


def whitespace_probe() -> dict[str, int]:
    """EVERY code point that is whitespace or invisible (categories Zs, Zl, Zp, Cf, the control whitespace, tatweel)
    placed inside a cell text: the fold must give the same text as without it."""
    import sys

    pts = [
        chr(i)
        for i in range(sys.maxunicode + 1)
        if unicodedata.category(chr(i)) in ("Zs", "Zl", "Zp", "Cf")
        or chr(i).isspace()
        or chr(i) == _TATWEEL
    ]
    ok = sum(1 for ch in pts if fold(f"Pump{ch}unit 12{ch}") == "pumpunit12")
    return {"code_points": len(pts), "folded_away": ok}


def perturb(markdown: str, seed: int) -> str:
    """One page text rewritten in ways that are IRRELEVANT to a table's content: cell padding (spaces, no-break and
    thin spaces), bold / italic markers on some cells, zero-width and bidi marks inside cells, localised digits, a
    wider delimiter row, and every row's cells in REVERSE order (a right-to-left table written visually)."""
    import random

    rng = random.Random(f"perturb:{seed}")
    out = []
    for line in markdown.split("\n"):
        if not _ROW.match(line):
            out.append(line)
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip()[1:-1])]
        if all(_DELIM.fullmatch(c) for c in cells) and any("---" in c for c in cells):
            out.append("|" + "|".join(rng.choice((":---:", "-----", "---:")) for _ in cells) + "|")
            continue
        new = []
        for c in cells:
            if c and rng.random() < 0.3:
                i = rng.randrange(len(c) + 1)
                c = c[:i] + rng.choice("\u200c\u200e\u200f\u2060\u00ad\u061c") + c[i:]
            if c and rng.random() < 0.2:
                c = c.translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))
            if c and rng.random() < 0.2 and not c.startswith(("*", "_")):
                m = rng.choice(("**", "*", "__"))
                c = f"{m}{c}{m}"
            pad_l, pad_r = (
                rng.choice(("", " ", "\u00a0", "\u2009 ")),
                rng.choice(("", " ", "  ", "\u00a0")),
            )
            new.append(f"{pad_l}{c}{pad_r}")
        out.append("|" + "|".join(reversed(new)) + "|")
    return "\n".join(out)


def c1_probe(pack_rows: list[dict[str, Any]], capture_roots: list[Any]) -> list[str]:
    """The C1 lines: (1) the code-point probe; (2) IRRELEVANT PAIRS — every pack page's printed table through both
    production writers, each arm then perturbed irrelevantly: the score must not move; (3) REAL READER OUTPUT — every
    table of the given real capture roots through both production writers: this scorer's pipe-table parser must read
    the rows the old kit's independent parser reads (counts only; no text is printed)."""
    from km.evalx.ocr_normalize import html_table_to_gfm, html_table_to_grid_gfm

    wp = whitespace_probe()
    ok_ws = wp["code_points"] == wp["folded_away"]
    out = [
        f"L17SYN C1 WHITESPACE whitespace and invisible code points folded away {wp['folded_away']} of "
        f"{wp['code_points']}: {'PASS' if ok_ws else 'FAIL'}",
        "L17SYN C1 COVERAGE the set probed is Unicode categories Zs, Zl, Zp and Cf, every str.isspace code point and "
        "tatweel. Outside it and not folded (a cell holding one reads garbled in BOTH arms: a lost cell, no bias): "
        "non-space control characters, variation selectors, the Hangul fillers, the Braille blank, the combining "
        "grapheme joiner, Arabic harakat",
    ]
    same = moved = 0
    for i, row in enumerate(pack_rows):
        legacy = html_table_to_gfm(row["oracle_html"])
        arms = {"legacy": legacy, "grid": html_table_to_grid_gfm(row["oracle_html"]) or legacy}
        base = pair(row["truth"], arms)
        other = pair(row["truth"], {a: perturb(md, i) for a, md in arms.items()})
        equal = all(
            base["scores"][a]["components"] == other["scores"][a]["components"]
            and base["scores"][a]["right"] == other["scores"][a]["right"]
            and base["scores"][a]["garbled"] == other["scores"][a]["garbled"]
            for a in arms
        )
        same += equal
        moved += not equal
    out.append(
        f"L17SYN C1 IRRELEVANT PAIRS pack pages whose two arms score identically after an irrelevant rewrite "
        f"{same} of {same + moved}: {'PASS' if pack_rows and not moved else 'FAIL'}"
    )
    if capture_roots:
        from oi433_l17 import replay as old_replay
        from oi433_l17.instrument import gfm_rows

        tables = agree = pages = 0
        for root in capture_roots:
            for em in old_replay.load_emissions(root).values():
                els = old_replay.final_dots_elements(em)
                if els is None:
                    continue
                pages += 1
                for html in old_replay.table_htmls(els):
                    for md in (html_table_to_gfm(html), html_table_to_grid_gfm(html)):
                        if not md:
                            continue
                        tables += 1
                        mine = [r for t in gfm_tables(md) for r in t]
                        theirs = [list(r) for r in gfm_rows(md)]
                        agree += [[fold(c) for c in r] for r in mine] == [
                            [fold(c) for c in r] for r in theirs
                        ]
        out.append(
            f"L17SYN C1 REAL READER OUTPUT capture roots {len(capture_roots)}, pages {pages}: written tables this "
            f"parser reads cell for cell as the old kit's parser does {agree} of {tables}: "
            f"{'PASS' if tables and agree == tables else 'FAIL'}"
        )
    return out


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json
    from pathlib import Path

    ap = argparse.ArgumentParser(
        prog="oi433_l17syn.score", description="the C1 probes (counts only)"
    )
    ap.add_argument("--pack-root", required=True, type=Path)
    ap.add_argument("--capture-root", type=Path, action="append", default=[])
    a = ap.parse_args(argv)
    rows = [
        json.loads(ln)
        for ln in jsonl_lines((a.pack_root / "truth.jsonl").read_text(encoding="utf-8"))
        if ln.strip()
    ]
    lines = c1_probe(rows, a.capture_root)
    print("\n".join(lines))
    verdicts = [
        ln for ln in lines if ln.endswith(("PASS", "FAIL"))
    ]  # the COVERAGE line states, it does not judge
    return 0 if verdicts and all(ln.endswith("PASS") for ln in verdicts) else 1


if __name__ == "__main__":  # pragma: no cover
    import sys

    sys.exit(main())
