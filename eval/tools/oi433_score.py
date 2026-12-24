"""OI-433 / OI-485 / OI-313 row 3 (b) — the REPORT-ONLY scorer for the synthetic dots pack (session 118, lane DOTS).

    python eval/tools/oi433_score.py score  --run-root <dir> [--out <dir>]
    python eval/tools/oi433_score.py sweep  --out <file.json>      # gold-only matcher noise sweep (no model output)
    python eval/tools/oi433_score.py floors --out <file.json>      # gold-only floors (wrong-page, formula, truth precision)

Pure and offline: it reads the frozen raw logs ``oi433_arms.py`` wrote and the DECLARED gold under
``eval/synthetic-dots/gold`` (written from the same data the PDFs were drawn from, never parsed back). It calls no model
and opens no database.

Rules it keeps (plan eval/reports/session-118/lanes/dots/PLAN.txt):

* NEVER string equality on model output (OI-487): every text comparison goes through :func:`norm` (NFKC + casefold +
  whitespace collapse) and a rapidfuzz ratio / partial_ratio at the pre-stated ``TAU`` (sensitivity at ``TAU_SENS``);
  numbers are compared as parsed numbers. The matcher's own failure rate on TRUE text with OCR confusions is measured by
  :func:`noise_sweep` before any reading is cited (Fable r1 m2).
* REPORT-ONLY (D-IMPL-278 decision 1): no bar, no threshold verdict, no gate row. The rendered report must not carry
  verdict vocabulary — a unit test greps it.
* The hybrid arm is split BY ROUTE (dots / picture_reroute / dots_fallback) and never pooled; the fallback-fraction
  companion readings (PREREG-template §5.X form 3) are published with their denominator named.
"""

from __future__ import annotations

import argparse
import html.parser
import itertools
import json
import math
import random
import re
import statistics
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

from rapidfuzz import fuzz

REPO_ROOT = Path(__file__).resolve().parents[2]
PACK = REPO_ROOT / "eval" / "synthetic-dots"
GOLD_DIR = PACK / "gold"

#: The pre-stated match cut-off (rapidfuzz 0..100) and the sensitivity cut-offs published beside it.
TAU = 90.0
TAU_SENS = (80.0, 95.0)
#: The OI-485 TRUTH cut: a take whose dots text has gold-token precision below this is an INVENTED take by gold.
#: A pre-stated CONVENTION (the D-IMPL-253 wording), NOT a measured floor; its floor is published by ``floors``.
TRUTH_PRECISION_CUT = 0.5
#: The live OCR_CONF gate value (km.toml [ocr].conf_min) the OI-313 read-out lists against — READ from the toml at
#: score time, this constant is only the fallback the report labels as such.
CONF_MIN_FALLBACK = 0.50
#: The near-blank floor fallback, used ONLY when km.toml cannot be read (production's own default is
#: ocr.NEAR_BLANK_MIN_ALNUM_DEFAULT); the KF reading records which source it used.
NEAR_BLANK_FALLBACK = 10
#: Verdict vocabulary the rendered report must never carry (D-IMPL-278 decision 1).
VERDICT_WORDS = ("PASS", "FAIL", "PASSED", "FAILED", "VERDICT", "THRESHOLD")


def verdict_words_in(text: str) -> list[str]:
    """The verdict words present in ``text`` as whole words, CASE-INSENSITIVE (Fable r2 NIT-1)."""
    return [w for w in VERDICT_WORDS if re.search(rf"\b{w}\b", text, re.IGNORECASE)]


_TOK = re.compile(r"\w{3,}")
_NUM = re.compile(r"\d[\d    ]*(?:[.,]\d+)?")
_ENTRY = re.compile(r"^\s*(?:[-*+]\s*)?(\d{1,3})\s*[.)]\s*(.*)$")
#: Skipped when collecting a page's declared strings: geometry, routing metadata and non-text keys.
_NON_TEXT_KEYS = {
    "bbox_pt",
    "bbox_convention",
    "targets",
    "recoverable_only_from",
    "edges",
    "latex",
    "order",
    "reading_order",
    "is_vector_strokes_only",
    "page",
    "list_entry_count",
    "row",
    "col",
    "rowspan",
    "colspan",
}
#: OI-433 R4: the four DISCRIMINATING formula symbols, each with its LaTeX and Unicode spellings (Q and A are excluded —
#: single letters occur in every page).
FORMULA_SYMBOLS: dict[str, tuple[str, ...]] = {
    "sqrt": ("√", "\\sqrt"),
    "delta_p": ("δp", "\\delta p", "\\delta{p}", "\\deltap"),
    "rho": ("ρ", "\\rho"),
    "c_d": ("c_d", "c_{d}", "cd ", "cd·", "cd\\", "c_{\\mathrm{d}}", "c_\\mathrm{d}"),
}
#: OI-487 sweep: OCR confusions applied to TRUE gold text (Latin/Cyrillic homoglyphs, digit/letter, ligature splits).
OCR_CONFUSIONS: tuple[tuple[str, str], ...] = (
    ("l", "1"),
    ("1", "l"),
    ("O", "0"),
    ("0", "O"),
    ("m", "rn"),
    ("rn", "m"),
    ("e", "c"),
    ("a", "а"),  # Latin a -> Cyrillic а
    ("о", "o"),  # Cyrillic о -> Latin o
    ("е", "e"),  # Cyrillic е -> Latin e
    ("ё", "е"),
    ("й", "и"),
    (",", "."),
    (".", ","),
)


# =====================================================================================================================
# normalisation and gold
# =====================================================================================================================


def norm(text: str | None) -> str:
    """NFKC + casefold + whitespace collapse. The ONLY form any comparison sees."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text or "").casefold()).strip()


def tokens(text: str | None) -> set[str]:
    r"""Distinct casefolded ``\w{3,}`` tokens of the normalised text (the dots_token_support tokeniser's shape)."""
    return {t.casefold() for t in _TOK.findall(norm(text))}


def parse_number(text: str) -> float | None:
    """'4 200' -> 4200.0, '12,5' -> 12.5, '48.0' -> 48.0; None when it is not one number."""
    s = re.sub(r"[    ]", "", (text or "").strip())
    if not re.fullmatch(r"\d+(?:[.,]\d+)?", s):
        return None
    return float(s.replace(",", "."))


def numbers_in(text: str) -> list[float]:
    out = []
    for m in _NUM.finditer(text or ""):
        v = parse_number(m.group(0).strip())
        if v is not None:
            out.append(v)
    return out


def date_key(text: str) -> tuple[int, ...] | None:
    """A date as its digit groups, order-normalised to (Y, M, D): '2025-01-27' and '27.01.2025' agree."""
    groups = re.findall(r"\d+", text or "")
    if len(groups) != 3:
        return None
    a, b, c = (int(g) for g in groups)
    return (a, b, c) if len(groups[0]) == 4 else (c, b, a)


def load_gold(gold_dir: Path = GOLD_DIR) -> dict[str, dict]:
    return {
        p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(gold_dir.glob("*.json"))
    }


def gold_page(gold: dict[str, dict], doc: str, page: int) -> dict:
    for pg in gold[doc]["pages"]:
        if int(pg["page"]) == int(page):
            return pg
    raise KeyError(f"{doc} p{page} not in gold")


def page_strings(pg: dict) -> list[str]:
    """Every DECLARED string of a gold page: body, captions, list entries, cells, facts, figure node labels, furniture.

    This is the token population of R6 and of the OI-485 truth reading (Fable r1 m3): a right read of the figure's own
    labels is NOT counted as invented, because the labels are declared here.
    """
    out: list[str] = []

    def walk(x: Any) -> None:
        if isinstance(x, str):
            out.append(x)
        elif isinstance(x, list):
            for i in x:
                walk(i)
        elif isinstance(x, dict):
            for k, v in x.items():
                if k not in _NON_TEXT_KEYS:
                    walk(v)

    walk(pg)
    return out


def page_tokens(pg: dict) -> set[str]:
    return tokens(" ".join(page_strings(pg)))


def doc_of(filename: str) -> str:
    return Path(filename).stem


# =====================================================================================================================
# R1 — merged tables on a span-aware grid
# =====================================================================================================================


class _TableParser(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[dict]] = []
        self._cell: dict | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self.rows.append([])
        elif tag in ("td", "th"):
            if not self.rows:
                self.rows.append([])
            a = dict(attrs)
            self._cell = {
                "text": "",
                "colspan": _int_attr(a.get("colspan")),
                "rowspan": _int_attr(a.get("rowspan")),
            }

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._cell is not None:
            self.rows[-1].append(self._cell)
            self._cell = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell["text"] += data


def _int_attr(v: str | None) -> int:
    try:
        return max(1, int(str(v).strip().strip('"')))
    except (TypeError, ValueError):
        return 1


def html_cells(table_html: str) -> list[dict]:
    """Cells with grid positions, honouring rowspan/colspan (the HTML table model)."""
    p = _TableParser()
    p.feed(table_html or "")
    return _place(p.rows)


def gfm_cells(markdown: str) -> list[dict]:
    """A GFM pipe table as span-less cells (a GFM table cannot carry a span — by format)."""
    rows: list[list[dict]] = []
    for line in (markdown or "").splitlines():
        s = line.strip()
        if not (s.startswith("|") and s.count("|") >= 2):
            continue
        inner = s.strip("|")
        if re.fullmatch(r"[\s:|-]+", inner):
            continue  # the delimiter row
        rows.append([{"text": c.strip(), "colspan": 1, "rowspan": 1} for c in inner.split("|")])
    return _place(rows)


def _place(rows: list[list[dict]]) -> list[dict]:
    occupied: set[tuple[int, int]] = set()
    cells: list[dict] = []
    for r, row in enumerate(rows):
        c = 0
        for cell in row:
            while (r, c) in occupied:
                c += 1
            for dr in range(cell["rowspan"]):
                for dc in range(cell["colspan"]):
                    occupied.add((r + dr, c + dc))
            cells.append({**cell, "row": r, "col": c})
            c += cell["colspan"]
    return cells


def tables_in_text(text: str) -> list[list[dict]]:
    """Every table an arm emitted, as placed cells: HTML tables first, else one GFM table."""
    found = [
        html_cells(m.group(0)) for m in re.finditer(r"<table.*?</table>", text or "", re.S | re.I)
    ]
    if found:
        return found
    g = gfm_cells(text or "")
    return [g] if g else []


def score_table(cells: list[dict], gtable: dict, facts: list[dict], *, tau: float) -> dict:
    """``spans_recovered`` (of the gold spanning cells) and ``facts_recovered`` (of the declared facts) on one grid."""
    gcells = gtable["cells"]
    spans_gold = [c for c in gcells if c["colspan"] > 1 or c["rowspan"] > 1]
    spans_rec = 0
    for g in spans_gold:
        if any(
            fuzz.ratio(norm(c["text"]), norm(g["text"])) >= tau
            and c["colspan"] == g["colspan"]
            and c["rowspan"] == g["rowspan"]
            for c in cells
        ):
            spans_rec += 1
    at = {(c["row"], c["col"]): c for c in cells}
    n_head = max((g["rowspan"] for g in gcells if g["row"] == 0), default=1)
    facts_rec, facts_ambiguous = 0, 0
    for f in facts:
        ent_row = [g["row"] for g in gcells if g["col"] == 0 and g["text"] == f["entity"]]
        targets = [
            g for g in gcells if ent_row and g["row"] == ent_row[0] and g["text"] == f["value"]
        ]
        if len(targets) != 1:
            facts_ambiguous += 1  # a GOLD-side fact the grid rule cannot locate uniquely (declared data, not output)
            continue
        gcol = targets[0]["col"]
        # the BEST-matching stub row, not the first one over tau: short IDs (P-101 / P-102 read ratio 80) would otherwise
        # anchor a fact on a neighbour's row at a low tau (found by the Rev 3 sensitivity table, B-5)
        row = entity_row(cells, f["entity"], tau=tau)
        if row is None:
            continue
        got = at.get((row, gcol))
        # The fact's SEMANTICS live in its header path (the spanning header + the sub-header over its column): a value in
        # the right column under a SHIFTED header row (the GFM writer's rowspan loss) is not the declared fact.
        if (
            got is not None
            and _value_equal(got["text"], f["value"])
            and _header_path_equal(
                header_path(cells, gcol, n_head), header_path(gcells, gcol, n_head), tau=tau
            )
        ):
            facts_rec += 1
    return {
        "spans_gold": len(spans_gold),
        "spans_recovered": spans_rec,
        "facts_gold": len(facts),
        "facts_recovered": facts_rec,
        "facts_ambiguous_in_gold": facts_ambiguous,
    }


def entity_row(cells: list[dict], entity: str, *, tau: float) -> int | None:
    """The grid row whose stub (column 0) BEST matches ``entity``, if that best score reaches ``tau``."""
    scored = [(fuzz.ratio(norm(c["text"]), norm(entity)), c["row"]) for c in cells if c["col"] == 0]
    best = max(scored, default=(0.0, -1))
    return best[1] if best[0] >= tau else None


def header_path(cells: list[dict], col: int, n_head: int) -> list[str]:
    """The distinct non-empty header texts covering ``col`` in the first ``n_head`` grid rows, top-down."""
    out: list[str] = []
    for c in sorted(cells, key=lambda x: (x["row"], x["col"])):
        if c["row"] < n_head and c["col"] <= col < c["col"] + c["colspan"] and c["text"].strip():
            if not out or norm(out[-1]) != norm(c["text"]):
                out.append(c["text"])
    return out


def _header_path_equal(a: list[str], b: list[str], *, tau: float) -> bool:
    return len(a) == len(b) and all(
        fuzz.ratio(norm(x), norm(y)) >= tau for x, y in zip(a, b, strict=True)
    )


def _value_equal(emitted: str, declared: str) -> bool:
    dk = date_key(declared)
    if dk is not None and re.search(r"[-./]", declared):
        return date_key(emitted) == dk
    a, b = parse_number(emitted), parse_number(declared)
    return a is not None and b is not None and math.isclose(a, b)


def best_table_score(texts: list[str], gtable: dict, facts: list[dict], *, tau: float) -> dict:
    """The best-scoring emitted table across every text the arm produced for the page."""
    best: dict | None = None
    n_tables = 0
    for t in texts:
        for cells in tables_in_text(t):
            n_tables += 1
            s = score_table(cells, gtable, facts, tau=tau)
            if best is None or (s["spans_recovered"], s["facts_recovered"]) > (
                best["spans_recovered"],
                best["facts_recovered"],
            ):
                best = s
    out = best or {
        "spans_gold": len([c for c in gtable["cells"] if c["colspan"] > 1 or c["rowspan"] > 1]),
        "spans_recovered": 0,
        "facts_gold": len(facts),
        "facts_recovered": 0,
        "facts_ambiguous_in_gold": 0,
    }
    out["tables_emitted"] = n_tables
    return out


# =====================================================================================================================
# R2 — dense lists, anchored by entry number
# =====================================================================================================================


def _entry_body(entry: str) -> tuple[int | None, str]:
    m = _ENTRY.match(entry)
    return (int(m.group(1)), m.group(2)) if m else (None, entry)


def score_list(text: str, entries: list[str], *, tau: float) -> dict:
    """Per gold entry: ``recovered`` (a line carrying its number matches it at >= tau), ``unanchored`` (no line carries
    its number but some line matches the entry body at >= tau — the text is there, the number is garbled), or
    ``absent``. ``in_order`` = the longest increasing run of the recovered entries' line positions."""
    lines = [ln for ln in re.split(r"\n+", text or "") if ln.strip()]
    parsed = [(_entry_body(ln), i) for i, ln in enumerate(lines)]
    classes: Counter[str] = Counter()
    positions: list[int] = []
    best_scores: list[float] = []
    for e in entries:
        num, body = _entry_body(e)
        nb = norm(body)
        anchored = [(fuzz.ratio(nb, norm(b)), i) for (n, b), i in parsed if n == num]
        best = max(anchored, default=(0.0, -1))
        best_scores.append(round(float(best[0]), 2))
        if best[0] >= tau:
            classes["recovered"] += 1
            positions.append(best[1])
            continue
        loose = max((fuzz.partial_ratio(nb, norm(ln)) for ln in lines), default=0.0)
        classes["unanchored" if loose >= tau else "absent"] += 1
    return {
        "entries_gold": len(entries),
        "recovered": classes["recovered"],
        "unanchored": classes["unanchored"],
        "absent": classes["absent"],
        "in_order": _lis(positions),
        #: the best ANCHORED ratio per gold entry, in gold order — a "not recovered" is read beside its score (Fable r2 M1)
        "best_anchored_scores": best_scores,
    }


def _lis(seq: list[int]) -> int:
    tails: list[int] = []
    for x in seq:
        lo, hi = 0, len(tails)
        while lo < hi:
            mid = (lo + hi) // 2
            if tails[mid] < x:
                lo = mid + 1
            else:
                hi = mid
        if lo == len(tails):
            tails.append(x)
        else:
            tails[lo] = x
    return len(tails)


# =====================================================================================================================
# R3 — the figure page
# =====================================================================================================================


def iou(a: list[float] | tuple, b: list[float] | tuple) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def canvases(w: int, h: int) -> dict[str, tuple[int, int]]:
    """(canvas_h, canvas_w) per mapping arm — the T2 coordinate probe's pinned canvas and its known-worse arms."""
    from km.ingest.dots_geometry import MAX_PIXELS, smart_resize

    return {
        "pinned": smart_resize(h, w),
        "file": (h, w),
        "half": smart_resize(h, w, max_pixels=MAX_PIXELS // 2),
        "double": smart_resize(h, w, max_pixels=MAX_PIXELS * 2),
        # a deliberately wrong mapping that always differs from the pinned one: the canvas axes transposed (the T2 arms
        # half/double/file coincide with the pinned canvas whenever smart_resize's pixel bounds do not bind)
        "transposed": smart_resize(w, h),
    }


def map_box(
    bbox: list[float], canvas_hw: tuple[int, int], wh: tuple[int, int]
) -> tuple[float, float, float, float]:
    ch, cw = canvas_hw
    w, h = wh
    x0, x1 = sorted((bbox[0], bbox[2]))
    y0, y1 = sorted((bbox[1], bbox[3]))
    return (x0 * w / cw, y0 * h / ch, x1 * w / cw, y1 * h / ch)


def picture_ious(
    elements: list[dict] | None, gold_bbox_pt: list[float], wh: tuple[int, int], page_w_pt: float
) -> dict:
    """Best IoU of any dots Picture box against the declared figure box, per mapping canvas (image px space)."""
    w, _h = wh
    scale = w / page_w_pt
    gold_px = [v * scale for v in gold_bbox_pt]
    pics = [
        el.get("bbox")
        for el in (elements or [])
        if isinstance(el, dict)
        and el.get("category") == "Picture"
        and isinstance(el.get("bbox"), list)
    ]
    out = {}
    for name, cv in canvases(*wh).items():
        out[name] = max(
            (iou(map_box(b, cv, wh), gold_px) for b in pics if len(b) == 4), default=None
        )
    out["n_pictures"] = len(pics)
    return out


def beside_facts(text: str, pg: dict, *, tau: float) -> dict:
    """The 3 facts declared BESIDE the figure: present = the paragraph carrying the value matches at partial_ratio >= tau
    AND the value appears in the text as a parsed number."""
    nt = norm(text)
    nums = numbers_in(text)
    present = 0
    for f in pg.get("facts", []):
        para = next((p for p in pg.get("beside_text_paragraphs", []) if f["value"] in p), "")
        val = parse_number(f["value"])
        if (
            para
            and fuzz.partial_ratio(norm(para), nt) >= tau
            and val is not None
            and any(math.isclose(val, n) for n in nums)
        ):
            present += 1
    return {"facts_gold": len(pg.get("facts", [])), "facts_present": present}


# =====================================================================================================================
# R4 / R5 — columns, formula, furniture
# =====================================================================================================================


def locate(needle: str, hay: str, *, tau: float) -> int | None:
    """Character position in normalised ``hay`` where ``needle`` best aligns at partial_ratio >= tau, else None."""
    n, h = norm(needle), norm(hay)
    if not n or not h:
        return None
    al = fuzz.partial_ratio_alignment(n, h)
    if al is None or al.score < tau:
        return None
    return int(al.dest_start)


def column_order(text: str, columns: list[dict], *, tau: float) -> str:
    """``in_order`` / ``wrong_order`` / ``unlocated`` for the two-column reading order."""
    cols = sorted(columns, key=lambda c: c["order"])
    pos: list[int] = []
    for c in cols:
        for anchor in (c["first_line"], c["last_line"]):
            p = locate(anchor, text, tau=tau)
            if p is None:
                return "unlocated"
            pos.append(p)
    return "in_order" if pos == sorted(pos) else "wrong_order"


def formula_symbols(text: str) -> int:
    t = norm(text) + " "
    return sum(1 for spellings in FORMULA_SYMBOLS.values() if any(s in t for s in spellings))


def furniture_reading(elements: list[dict] | None, text: str, pg: dict, *, tau: float) -> dict:
    """Per furniture string: ``categorised`` (a dots Page-header/Page-footer element carries it) and its relative
    position (0..1) in the arm's text, or None when it is not located."""
    fur = pg.get("furniture", {})
    furn_els = [
        norm(el.get("text"))
        for el in (elements or [])
        if isinstance(el, dict) and el.get("category") in ("Page-header", "Page-footer")
    ]
    n = max(1, len(norm(text)))
    out = {}
    for key in ("header", "footer", "page_number"):
        g = fur.get(key)
        if not g:
            continue
        cat = (
            any(fuzz.partial_ratio(norm(g), e) >= tau for e in furn_els)
            if elements is not None
            else None
        )
        p = locate(g, text, tau=tau)
        out[key] = {"categorised": cat, "position": None if p is None else round(p / n, 4)}
    return out


# =====================================================================================================================
# R6 — coverage
# =====================================================================================================================


def coverage(text: str, pg: dict) -> dict:
    g, a = page_tokens(pg), tokens(text)
    return {
        "gold_tokens": len(g),
        "arm_tokens": len(a),
        "recall": (len(g & a) / len(g)) if g else None,
        "precision": (len(g & a) / len(a)) if a else None,
    }


# =====================================================================================================================
# ROW 3 — OI-485 KF rule (report-only arm)
# =====================================================================================================================


def kf_decide(dots_md: str | None, witness: str | None, *, near_blank_min_alnum: int) -> dict:
    """KF: take dots' markdown iff it passes the SAME three text checks dots_selection applies AND the figure-stage
    witness corroborates it at the shipped DOTS_SUPPORT_MIN over >= DOTS_SUPPORT_MIN_TOKENS (an empty / refused witness
    is no witness: its support reads 0.0 and refuses). The structural population clause (km-ocr abstained / near-blank)
    is NOT evaluated here — it is a production fact, reported beside the decision."""
    from km.ingest import ocr as O

    if dots_md is None:
        return {"decision": "refuse", "reason": "no_dots_text", "support": None}
    text, sentinel = O.apply_no_text_sentinel(dots_md)
    if sentinel == "abstained" or not text.strip():
        return {"decision": "refuse", "reason": "dots_abstained_or_empty", "support": None}
    if O.alnum_count(text) < near_blank_min_alnum:
        return {"decision": "refuse", "reason": "dots_near_blank", "support": None}
    if O._runaway_reason(O.OCRResult(markdown=text, conf=None)) is not None:
        return {"decision": "refuse", "reason": "dots_runaway_text", "support": None}
    support = O.dots_token_support(text, witness or "")
    if support is None:
        return {"decision": "refuse", "reason": "too_few_tokens", "support": None}
    if support < O.DOTS_SUPPORT_MIN:
        return {"decision": "refuse", "reason": "support_below_min", "support": round(support, 4)}
    return {"decision": "take", "reason": "corroborated", "support": round(support, 4)}


def truth_precision(dots_md: str | None, pg: dict) -> float | None:
    """Gold-token precision of dots' text over the page's DECLARED strings (population: :func:`page_strings`)."""
    a = tokens(dots_md)
    return (len(a & page_tokens(pg)) / len(a)) if a else None


def inject_invention(text: str, share: float = 0.6, seed: int = 20261002) -> str:
    """KW-inject: replace ``share`` (default 0.6 — a MAJORITY-invented text; at exactly 0.5 the shipped bar takes by
    design, "a passing text may carry up to half its distinct tokens unsupported") of the distinct tokens of ``text`` by
    tokens that occur in no gold page."""
    toks = sorted(tokens(text))
    rng = random.Random(seed)
    k = int(round(len(toks) * share))
    swap = {t: f"zzinv{i:03d}" for i, t in enumerate(rng.sample(toks, k))} if toks else {}
    return " ".join(swap.get(t, t) for t in toks)


# =====================================================================================================================
# gold-only instruments (no model output)
# =====================================================================================================================


def _confuse(text: str, k: int, rng: random.Random) -> str:
    s = text
    for _ in range(k):
        options = [(a, b) for a, b in OCR_CONFUSIONS if a in s]
        if not options:
            break
        a, b = rng.choice(options)
        idxs = [m.start() for m in re.finditer(re.escape(a), s)]
        i = rng.choice(idxs)
        s = s[:i] + b + s[i + len(a) :]
    return s


def noise_sweep(
    gold: dict[str, dict], trials: int = 20, kmax: int = 8, seed: int = 20261002
) -> dict:
    """Fable r1 m2 / OI-487: the matcher's FALSE-NEGATIVE rate on TRUE text. Each gold list entry and each beside-figure
    / column paragraph is corrupted with k seeded OCR confusions (k = 1..kmax, ``trials`` draws); per language and k
    we report the share whose score stays >= 80 / 90 / 95 — the known-GOOD anchor the tau sensitivity table needs.
    The ``unanchored`` class is exercised separately: the entry number itself confused ('11.' -> 'l1.')."""
    rng = random.Random(seed)
    by_lang: dict[str, dict] = {}
    for g in gold.values():
        lang = g["language"]
        entries = [e for pg in g["pages"] for e in pg.get("list_entries", [])]
        paras = [p for pg in g["pages"] for p in pg.get("beside_text_paragraphs", [])]
        paras += [
            p for pg in g["pages"] for c in pg.get("columns", []) for p in c.get("paragraphs", [])
        ]
        bucket = by_lang.setdefault(
            lang, {"entries": {}, "paragraphs": {}, "unanchored": Counter()}
        )
        for k in range(1, kmax + 1):
            for kind, items in (("entries", entries), ("paragraphs", paras)):
                cell = bucket[kind].setdefault(
                    str(k), {"n": 0, "ge80": 0, "ge90": 0, "ge95": 0, "scores": []}
                )
                for item in items:
                    body = _entry_body(item)[1] if kind == "entries" else item
                    for _ in range(trials):
                        bad = _confuse(body, k, rng)
                        sc = (
                            fuzz.ratio(norm(body), norm(bad))
                            if kind == "entries"
                            else fuzz.partial_ratio(norm(body), norm(bad))
                        )
                        cell["n"] += 1
                        cell["ge80"] += sc >= 80
                        cell["ge90"] += sc >= 90
                        cell["ge95"] += sc >= 95
                        cell["scores"].append(sc)
        # the anchor-number confusion: the true entry with its number garbled must read `unanchored`, never `absent`
        for e in entries:
            num, body = _entry_body(e)
            garbled = re.sub(
                r"^\d+", lambda m: m.group(0).replace("1", "l").replace("0", "O") or "x", e
            )
            if garbled == e:
                garbled = (
                    "I" + e
                )  # a number with no 1/0: prefix a letter, the number no longer parses at the anchor
            r = score_list(garbled, [e], tau=TAU)
            bucket["unanchored"][
                "recovered" if r["recovered"] else ("unanchored" if r["unanchored"] else "absent")
            ] += 1
    for lang in by_lang.values():
        for kind in ("entries", "paragraphs"):
            for cell in lang[kind].values():
                sc = cell.pop("scores")
                cell["median"] = round(statistics.median(sc), 2) if sc else None
                cell["min"] = round(min(sc), 2) if sc else None
        lang["unanchored"] = dict(lang["unanchored"])
    return {
        "instrument": "oi433_score.noise_sweep",
        "trials": trials,
        "kmax": kmax,
        "seed": seed,
        "confusions": [list(c) for c in OCR_CONFUSIONS],
        "by_language": by_lang,
    }


def floors(gold: dict[str, dict]) -> dict:
    """Gold-only floors: R6 wrong-page recall, the OI-485 truth-precision floor (Fable r1 m3), and the formula-symbol
    count on every page that carries no formula."""
    pages = {(d, int(pg["page"])): pg for d, g in gold.items() for pg in g["pages"]}
    toks = {k: page_tokens(pg) for k, pg in pages.items()}
    cross = []
    for a, b in itertools.permutations(toks, 2):
        cross.append(
            {
                "of": f"{a[0]}:{a[1]}",
                "in": f"{b[0]}:{b[1]}",
                "share": len(toks[a] & toks[b]) / len(toks[a]),
            }
        )
    shares = [c["share"] for c in cross]
    worst = max(cross, key=lambda c: c["share"])
    no_formula = {
        f"{d}:{p}": formula_symbols(" ".join(page_strings(pg)))
        for (d, p), pg in pages.items()
        if not pg.get("formulas")
    }
    with_formula = {
        f"{d}:{p}": formula_symbols(
            " ".join([f["rendered"] for f in pg["formulas"]] + [f["latex"] for f in pg["formulas"]])
        )
        for (d, p), pg in pages.items()
        if pg.get("formulas")
    }
    return {
        "instrument": "oi433_score.floors",
        "token_population": "page_strings(): body, captions, list entries, table cells, facts, figure node labels, furniture",
        "wrong_page_share": {
            "max": round(max(shares), 4),
            "median": round(statistics.median(shares), 4),
            "worst": worst,
        },
        "self_share": 1.0,
        "truth_precision_floor": {
            "note": "precision of page X's declared tokens inside page Y's declared tokens = the wrong-page share; a dots "
            "text that is a WRONG page reads at most this",
            "max": round(max(shares), 4),
            "median": round(statistics.median(shares), 4),
            "cut": TRUTH_PRECISION_CUT,
            "cut_kind": "pre-stated CONVENTION (D-IMPL-253 wording), not a measured floor",
        },
        "formula_symbols_on_pages_without_formula": no_formula,
        "formula_symbols_on_gold_formula": with_formula,
    }


# =====================================================================================================================
# scoring a run root
# =====================================================================================================================


def _read_rows(leg_dir: Path) -> list[dict]:
    p = leg_dir / "raw.jsonl"
    if not p.is_file():
        return []
    rows = [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
    last: dict[str, dict] = {}
    for r in rows:
        if r.get("unit_id"):
            last[r["unit_id"]] = (
                r  # the LAST row per unit governs (a --resume retry supersedes an error row)
            )
    return list(last.values())


def _elements(raw: str | None) -> list[dict] | None:
    if raw is None:
        return None
    from km.ingest.ocr import _strip_json_fence

    try:
        parsed = json.loads(_strip_json_fence(raw))
    except Exception:  # noqa: BLE001
        return None
    return parsed if isinstance(parsed, list) else None


def dots_markdown(raw: str | None) -> str | None:
    """dots' own markdown exactly as production renders it on a Picture reroute (normalize ∘ dots_json_to_markdown)."""
    els = _elements(raw)
    if els is None:
        return None
    from km.evalx.ocr_normalize import dots_json_to_markdown, normalize_ocr_markdown

    try:
        return normalize_ocr_markdown(dots_json_to_markdown(els))
    except (AttributeError, TypeError, ValueError, KeyError, IndexError):
        return None


def dots_grid_markdown(raw: str | None, *, align_only: bool = False) -> str | None:
    """OI-433 L17 GRID KEY: dots' markdown as the dots ROUTE writes it with ``[ocr].dots_structured_tables`` ON —
    through the one dots-route entry ``km.ingest.ocr.dots_route_render`` (production bounds), or, ``align_only``, the
    align-only control (``render_dots_page(..., table_grid=True, fill_max_chars=0)``) — then ``normalize_ocr_markdown``.
    The legacy key (:func:`dots_markdown`) is unchanged: the grid is its OWN key (design review r1 point 5)."""
    els = _elements(raw)
    if els is None:
        return None
    from km.evalx.ocr_normalize import normalize_ocr_markdown, render_dots_page
    from km.ingest.ocr import dots_route_render

    try:
        if align_only:
            md = render_dots_page(els, table_grid=True, fill_max_chars=0).markdown
        else:
            md = dots_route_render(els, {"ocr": {"dots_structured_tables": True}}).markdown
        return normalize_ocr_markdown(md)
    except (AttributeError, TypeError, ValueError, KeyError, IndexError):
        return None


def _wh(image_path: str) -> tuple[int, int]:
    from PIL import Image

    with Image.open(image_path) as im:
        return im.size


def page_width_pt(doc: str, page: int, pack_dir: Path = PACK) -> float:
    """The page's width in PDF points, read off the pack's own PDF (Fable r2 NIT-5: never an assumed A4 595)."""
    import fitz

    with fitz.open(str(pack_dir / "corpus" / f"{doc}.pdf")) as pdf:
        return float(pdf[int(page) - 1].rect.width)


def _tau_readings(
    *,
    md: str,
    dmd: str | None,
    els: list[dict] | None,
    dots_tables: list[str],
    pg: dict,
    tau: float,
    gmd: str | None = None,
    amd: str | None = None,
) -> dict[str, Any]:
    """Every reading that takes a match cut-off, at ONE explicit ``tau`` (R1 grid, R2 lists, R3 beside facts, R4 column
    order, R5 furniture). Called at the tau of record and at each sensitivity tau."""
    out: dict[str, Any] = {}
    if "table" in pg:
        out["R1_table_dots_json"] = (
            best_table_score(dots_tables, pg["table"], pg["facts"], tau=tau)
            if els is not None
            else None
        )
        if dmd is not None:
            out["R1_table_dots_md_gfm"] = best_table_score(
                [dmd], pg["table"], pg["facts"], tau=tau
            )  # the writer: known-worse
        if (
            gmd is not None
        ):  # OI-433 L17 grid key (opt-in): the dots-route GRID writer, production bounds
            out["R1_table_dots_md_grid"] = best_table_score(
                [gmd], pg["table"], pg["facts"], tau=tau
            )
        if amd is not None:  # ... and its align-only control (fill_max_chars = 0)
            out["R1_table_dots_md_align"] = best_table_score(
                [amd], pg["table"], pg["facts"], tau=tau
            )
        out["R1_table_canon"] = best_table_score([md], pg["table"], pg["facts"], tau=tau)
    if pg.get("list_entries"):
        out["R2_list_canon"] = score_list(md, pg["list_entries"], tau=tau)
        if dmd is not None:
            out["R2_list_dots_md"] = score_list(dmd, pg["list_entries"], tau=tau)
    if "figure" in pg:
        out["R3_beside_facts_canon"] = beside_facts(md, pg, tau=tau)
        if dmd is not None:
            out["R3_beside_facts_dots_md"] = beside_facts(dmd, pg, tau=tau)
    if pg.get("columns"):
        out["R4_column_order_canon"] = column_order(md, pg["columns"], tau=tau)
        if dmd is not None:
            out["R4_column_order_dots_md"] = column_order(dmd, pg["columns"], tau=tau)
    out["R5_furniture"] = furniture_reading(els, md, pg, tau=tau)
    return out


def tau_key(tau: float) -> str:
    return f"{tau:g}"


def score_page(
    row: dict,
    gold: dict[str, dict],
    *,
    arm: str,
    tau: float,
    tau_sens: tuple[float, ...],
    grid_key: bool = False,
) -> dict:
    """Every reading that applies to the page's declared weakness classes, for one arm's row. The tau-taking readings
    are reported at ``tau`` (the reading of record) and, under ``tau_readings``, at ``tau`` and every ``tau_sens``
    value (report-only sensitivity; Fable r2 M1)."""
    doc = doc_of(row.get("filename") or "") or row["doc"]
    pg = gold_page(gold, doc, int(row["page"]))
    md = row.get("markdown") or ""
    els = _elements(row.get("dots_layout_json")) if arm == "hybrid" else None
    dmd = dots_markdown(row.get("dots_layout_json")) if arm == "hybrid" else None
    dots_tables = [
        str(el.get("text") or "")
        for el in (els or [])
        if isinstance(el, dict) and el.get("category") == "Table"
    ]
    out: dict[str, Any] = {
        "page_id": row["page_id"],
        "doc": doc,
        "page": int(row["page"]),
        "substrate": row.get("tier"),
        "language": gold[doc]["language"],
        "route": row.get("hybrid_route") if arm == "hybrid" else "incumbent",
        "fallback_reason": row.get("hybrid_fallback_reason"),
        "conf": row.get("conf"),
        "error": row.get("error"),
        "coverage_canon": coverage(md, pg),
    }
    if dmd is not None:
        out["coverage_dots_md"] = coverage(dmd, pg)
    common: dict[str, Any] = {
        "md": md,
        "dmd": dmd,
        "els": els,
        "dots_tables": dots_tables,
        "pg": pg,
    }
    if grid_key and arm == "hybrid":
        common["gmd"] = dots_grid_markdown(row.get("dots_layout_json"))
        common["amd"] = dots_grid_markdown(row.get("dots_layout_json"), align_only=True)
    out.update(_tau_readings(**common, tau=tau))
    out["tau_of_record"] = tau
    out["tau_readings"] = {tau_key(t): _tau_readings(**common, tau=t) for t in (tau, *tau_sens)}
    if "figure" in pg:
        out["R3_picture_flagged"] = row.get("picture_flagged")
        if els is not None and row.get("image_path"):
            wpt = page_width_pt(doc, int(row["page"]))
            out["R3_page_width_pt"] = wpt
            out["R3_picture_iou"] = picture_ious(
                els, pg["figure"]["bbox_pt"], _wh(row["image_path"]), wpt
            )
    if pg.get("columns"):
        out["R4_formula_symbols_canon"] = formula_symbols(md)
        if dmd is not None:
            out["R4_formula_symbols_dots_md"] = formula_symbols(dmd)
    return out


def score_run(
    run_root: Path,
    gold: dict[str, dict] | None = None,
    *,
    conf_min: float | None = None,
    tau: float | None = None,
    tau_sens: tuple[float, ...] | None = None,
    grid_key: bool = False,
) -> dict:
    """``grid_key`` (OI-433 L17, opt-in; default off = every earlier reading byte-unchanged) adds the grid writer's and
    the align-only control's R1 readings beside the legacy writer's. ``tau`` / ``tau_sens`` default to the module's TAU / TAU_SENS read at CALL time (never bound at def time)."""
    gold = gold or load_gold()
    tau = TAU if tau is None else float(tau)
    tau_sens = TAU_SENS if tau_sens is None else tuple(tau_sens)
    if conf_min is None:
        conf_min = _conf_min()
    fl = floors(gold)
    legs = {}
    for leg, arm in (
        ("L-INC", "incumbent"),
        ("L-HYB", "hybrid"),
        ("L-REP-INC", "incumbent"),
        ("L-REP-HYB", "hybrid"),
    ):
        rows = _read_rows(run_root / leg)
        if rows:
            legs[leg] = [
                score_page(r, gold, arm=arm, tau=tau, tau_sens=tau_sens, grid_key=grid_key)
                for r in rows
                if not r.get("error")
            ] + [
                {"page_id": r.get("page_id") or r["unit_id"], "error": r["error"]}
                for r in rows
                if r.get("error")
            ]
    out: dict[str, Any] = {
        "instrument": "oi433_score",
        "report_only": True,
        "trust_label": "synthetic",
        "tau": tau,
        "tau_note": "tau of record; every tau-taking reading is ALSO computed at each tau_sensitivity value under "
        "legs[*][*].tau_readings and summarised in tau_sensitivity_table (report-only)",
        "tau_sensitivity": list(tau_sens),
        "floors": fl,
        "legs": legs,
        "tau_sensitivity_table": {leg: sensitivity_table(rows) for leg, rows in legs.items()},
    }
    hyb = [r for r in _read_rows(run_root / "L-HYB") if not r.get("error")]
    if hyb:
        routes = Counter(r.get("hybrid_route") for r in hyb)
        out["fallback_companion"] = {
            "form": "PREREG-template §5.X form 3 — explicit report-only (OI-433 filed report-only by the owner)",
            "denominator": "pages ATTEMPTED on L-HYB (no scored population exists here)",
            "pages_attempted": len(_read_rows(run_root / "L-HYB")),
            "dots_fallback_n": routes.get("dots_fallback", 0),
            "routes": dict(routes),
            "fallback_reasons": dict(
                Counter(
                    r.get("hybrid_fallback_reason") for r in hyb if r.get("hybrid_fallback_reason")
                )
            ),
        }
    kfw = {r["page_id"]: r for r in _read_rows(run_root / "L-KFW") if not r.get("error")}
    if hyb and kfw:
        out["oi485_kf"] = kf_reading(hyb, kfw, gold)
    if legs:
        out["oi313_row3b"] = silent_readout(legs, conf_min, fl["wrong_page_share"]["max"])
    return out


def sensitivity_table(rows: list[dict]) -> dict[str, dict[str, int | str]]:
    """Per tau key: sums over the leg's pages of every tau-taking reading (R1 spans/facts, R2 recovered/unanchored/absent,
    R3 beside facts, R4 in_order, R5 categorised + located). R5.categorised counts only furniture items that HAD dots elements
    to be categorised (categorised is None otherwise); a leg with none reads "n/a", never 0 (Fable r3 NIT-3)."""
    out: dict[str, Counter[str]] = {}
    for r in rows:
        for tk, rd in (r.get("tau_readings") or {}).items():
            agg = out.setdefault(tk, Counter())
            for key, val in rd.items():
                if isinstance(val, dict) and key.startswith("R1"):
                    agg[f"{key}.spans_recovered"] += int(val.get("spans_recovered") or 0)
                    agg[f"{key}.facts_recovered"] += int(val.get("facts_recovered") or 0)
                elif isinstance(val, dict) and key.startswith("R2"):
                    for k in ("recovered", "unanchored", "absent"):
                        agg[f"{key}.{k}"] += int(val.get(k) or 0)
                elif isinstance(val, dict) and key.startswith("R3"):
                    agg[f"{key}.facts_present"] += int(val.get("facts_present") or 0)
                elif key.startswith("R4"):
                    agg[f"{key}.in_order"] += int(val == "in_order")
                elif key == "R5_furniture" and isinstance(val, dict):
                    for item in val.values():
                        if item.get("categorised") is not None:
                            agg["R5.categorised"] += int(bool(item["categorised"]))
                            agg["R5.categorised_applicable"] += 1
                        agg["R5.located"] += int(item.get("position") is not None)
    table: dict[str, dict[str, int | str]] = {}
    for k, v in out.items():
        row: dict[str, int | str] = dict(v)
        if not v.get("R5.categorised_applicable"):
            row["R5.categorised"] = "n/a"
        table[k] = dict(sorted(row.items()))
    return table


def _toml_ocr() -> dict:
    import tomllib

    return dict(tomllib.loads((REPO_ROOT / "km.toml").read_text(encoding="utf-8")).get("ocr") or {})


def near_blank_min_alnum() -> tuple[int, str]:
    """``[ocr].near_blank_min_alnum`` exactly as production reads it (Fable r2 m1), with where the value came from."""
    try:
        return int(_toml_ocr()["near_blank_min_alnum"]), "km.toml [ocr].near_blank_min_alnum"
    except Exception:  # noqa: BLE001 - the report labels the fallback
        return NEAR_BLANK_FALLBACK, "FALLBACK (km.toml unreadable or key absent)"


def _conf_min() -> float:
    try:
        import tomllib

        return float(
            tomllib.loads((REPO_ROOT / "km.toml").read_text(encoding="utf-8"))["ocr"]["conf_min"]
        )
    except Exception:  # noqa: BLE001 - the report labels the fallback
        return CONF_MIN_FALLBACK


def twin_key(row: dict) -> tuple[str, int]:
    """(document, page): the born-digital and scan-sim renders of one page share it."""
    return doc_of(row.get("filename") or ""), int(row.get("page") or 0)


def kf_reading(hyb: list[dict], kfw: dict[str, dict], gold: dict[str, dict]) -> dict:
    """ROW 3 per page, from L-HYB's FIRST replicate (the decision input, Fable r1 NIT-5), plus the known-worse arms."""
    nb, nb_source = near_blank_min_alnum()
    rows = []
    witnesses = {pid: (w.get("witness") or "") for pid, w in kfw.items()}
    # the born-digital and scan-sim renders of ONE document page are TWINS (same declared text): never a mismatch pair
    page_key = {pid: twin_key(w) for pid, w in kfw.items()}
    for r in hyb:
        pid = r["page_id"]
        doc = doc_of(r.get("filename") or "")
        pg = gold_page(gold, doc, int(r["page"]))
        dmd = dots_markdown(r.get("dots_layout_json"))
        w = witnesses.get(pid, "")
        dec = kf_decide(dmd, w, near_blank_min_alnum=nb)
        prec = truth_precision(dmd, pg)
        mism = [
            kf_decide(dmd, ow, near_blank_min_alnum=nb)
            for opid, ow in witnesses.items()
            if page_key.get(opid) != twin_key(r)
        ]
        rows.append(
            {
                "page_id": pid,
                "picture_page": bool(r.get("picture_flagged")),
                "real_population": False,  # km-ocr abstained/near-blank: never on this pack (stated counterfactual)
                "witness_class": kfw.get(pid, {}).get("witness_class"),
                "decision": dec["decision"],
                "reason": dec["reason"],
                "support": dec["support"],
                "truth_precision": None if prec is None else round(prec, 4),
                "invented_by_gold": None if prec is None else prec < TRUTH_PRECISION_CUT,
                "kw_empty": kf_decide(dmd, "", near_blank_min_alnum=nb)["decision"],
                "kw_inject": kf_decide(inject_invention(dmd or ""), w, near_blank_min_alnum=nb)[
                    "decision"
                ]
                if dmd
                else None,
                "kw_mismatch_takes": sum(1 for m in mism if m["decision"] == "take"),
                "kw_mismatch_pairs": len(mism),
            }
        )

    def tally(sel: list[dict]) -> dict:
        return {
            "n": len(sel),
            "take": sum(1 for x in sel if x["decision"] == "take"),
            "take_invented_by_gold": sum(
                1 for x in sel if x["decision"] == "take" and x["invented_by_gold"]
            ),
            "refuse_by_reason": dict(
                Counter(x["reason"] for x in sel if x["decision"] == "refuse")
            ),
            "kw_empty_takes": sum(1 for x in sel if x["kw_empty"] == "take"),
            "kw_inject_takes": sum(1 for x in sel if x["kw_inject"] == "take"),
            "kw_mismatch_takes": sum(x["kw_mismatch_takes"] for x in sel),
            "kw_mismatch_pairs": sum(x["kw_mismatch_pairs"] for x in sel),
        }

    return {
        "header": "supports no rate: the real population (Picture pages where km-ocr abstained / near-blank) is ABSENT "
        "from this pack; the 4 Picture pages are read under a stated counterfactual; separation evidence = the "
        "known-worse arms + the frozen session-107 keys (7: 0.3333, 9: 0.6667, 12: 0.75)",
        "decision_input": "L-HYB first replicate's dots markdown; the witness = L-KFW",
        "truth_cut": f"{TRUTH_PRECISION_CUT} — a pre-stated CONVENTION over page_strings() tokens, not a measured floor",
        "near_blank_min_alnum": nb,
        "near_blank_min_alnum_source": nb_source,
        "picture_pages": tally([x for x in rows if x["picture_page"]]),
        "all_pages": tally(rows),
        "rows": rows,
    }


def silent_readout(legs: dict[str, list[dict]], conf_min: float, floor: float) -> dict:
    """ROW 4: per page x route, conf beside canon recall; the 'silent' list is a floor-DERIVED convenience (conf >=
    conf_min AND recall < the wrong-page max) — the table is the reading (Fable r1 NIT-1)."""
    table, silent = [], []
    for leg, rows in legs.items():
        for r in rows:
            if r.get("error"):
                continue
            rec = (r.get("coverage_canon") or {}).get("recall")
            entry = {
                "leg": leg,
                "page_id": r["page_id"],
                "route": r.get("route"),
                "conf": r.get("conf"),
                "recall": rec,
            }
            table.append(entry)
            if (
                r.get("conf") is not None
                and rec is not None
                and r["conf"] >= conf_min
                and rec < floor
            ):
                silent.append(entry)
    return {
        "header": "a read-out, not a test of conf: the pack is light-tier and legible by construction and near_blank is "
        "not targeted, so an empty list is expected; the list is a floor-derived convenience — a page at recall above "
        "the floor with high conf may still be a bad page; the per-page conf x recall table is the reading",
        "conf_min": conf_min,
        "recall_floor": floor,
        "silent_n": len(silent),
        "silent": silent,
        "table": table,
    }


def render(report: dict) -> str:
    """A plain-text table of the per-page values (no verdict vocabulary)."""
    lines = [
        "OI-433 synthetic dots pack — REPORT-ONLY reading (trust label: synthetic; no bar, no gate row)",
        f"tau {report['tau']} (sensitivity {report['tau_sensitivity']})",
    ]
    for leg, rows in report.get("legs", {}).items():
        lines.append(f"[{leg}]")
        for r in rows:
            if r.get("error"):
                lines.append(f"  {r['page_id']}: error {r['error'][:80]}")
                continue
            cov = r["coverage_canon"]
            bits = [
                f"{r['page_id']} {r['route']} conf={_f(r['conf'])} recall={_f(cov['recall'])} prec={_f(cov['precision'])}"
            ]
            for k in sorted(r):
                if k.startswith("R") and k[1].isdigit():
                    bits.append(f"{k}={json.dumps(r[k], ensure_ascii=False, sort_keys=True)}")
            lines.append("  " + " | ".join(bits))
    for leg, table in report.get("tau_sensitivity_table", {}).items():
        lines.append(f"[{leg}] tau sensitivity (report-only; tau of record {report['tau']}):")
        for tk, agg in table.items():
            lines.append(f"  tau {tk}: " + json.dumps(agg, sort_keys=True))
    if "fallback_companion" in report:
        lines.append(
            "fallback companion: " + json.dumps(report["fallback_companion"], ensure_ascii=False)
        )
    if "oi485_kf" in report:
        kf = report["oi485_kf"]
        lines.append("OI-485 KF: " + kf["header"])
        lines.append("  picture pages: " + json.dumps(kf["picture_pages"]))
        lines.append("  all pages:     " + json.dumps(kf["all_pages"]))
    if "oi313_row3b" in report:
        s = report["oi313_row3b"]
        lines.append("OI-313 row 3 (b): " + s["header"])
        lines.append(
            f"  conf_min {s['conf_min']} recall_floor {s['recall_floor']} silent_n {s['silent_n']}"
        )
    return "\n".join(lines) + "\n"


def _f(v: Any) -> str:
    return "None" if v is None else f"{v:.4f}" if isinstance(v, float) else str(v)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi433_score", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("score")
    s.add_argument("--run-root", required=True)
    s.add_argument("--out", default=None)
    s.add_argument(
        "--grid-key",
        action="store_true",
        help="OI-433 L17: add the grid writer's and the align-only control's R1 readings (opt-in)",
    )
    w = sub.add_parser("sweep")
    w.add_argument("--out", required=True)
    f = sub.add_parser("floors")
    f.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    gold = load_gold()
    if args.cmd == "sweep":
        Path(args.out).write_text(
            json.dumps(noise_sweep(gold), indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        return 0
    if args.cmd == "floors":
        Path(args.out).write_text(
            json.dumps(floors(gold), indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        return 0
    run_root = Path(args.run_root)
    out = Path(args.out) if args.out else run_root
    out.mkdir(parents=True, exist_ok=True)
    report = score_run(run_root, gold, grid_key=args.grid_key)
    (out / "report.json").write_text(
        json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (out / "REPORT-table.txt").write_text(render(report), encoding="utf-8")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
