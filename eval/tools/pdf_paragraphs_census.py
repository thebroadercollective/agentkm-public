#!/usr/bin/env python3
"""W1-6 / OI-1131 step (b): the FILE-ONLY early census of rule pj1 (DESIGN-W16 r1 sections 5 EARLY and 7 (b)).

Three verbs, run in order; counts only on the console and in the ``*.txt`` outputs, ids and offsets only under
``<out>/local-only/`` (LANE.09), the text-bearing cache under ``<out>/local-only/cache/``:

  extract  per raw PDF of the manifest: production's page route, the ONE behaviour-neutral seam
           (``km.ingest.parse.native_page_items``, the item list the page text is joined from) and the page's
           ``get_text("dict", flags=TEXTFLAGS_BLOCKS)`` read (timed), cached per document. Figures the seam exports go to
           a throwaway directory under ``local-only/`` that is removed per document: ``/srv/km/derived`` is never written.
  census   EARLY CENSUS (ii) at each constant setting (``draft``, ``wide`` = the draft with a wide pitch tolerance, and
           ``proposed`` when ``--proposed`` names a constants file): pages, pairs, joins, every refusal code (first and
           sole), the barriers, the audit counts of design 2.3 / 2.4 / 5 (ii), the adjacency limit of 2.11 (same-column
           continuations through the SAME guards on column pairs, split by MuPDF stream order = block number + 1 and by
           the gutter discriminator, per script and per document), each document's layout class, the two-part statement
           per language weighted by census-v's per-document come-back, and the early constant checks of (iv) (tokens per
           character of joined paragraphs, atoms over the chunk target and the hard cap). The per-page VALIDITY GATE:
           the harness's off text (the seam's items joined by a blank line, then the document-level line-artifact rules
           and the write-time normalisation, exactly as production) must equal the STORED page text byte for byte, or
           equal it after the figure stage's own edit (``figure_stage.figure_edits`` with the page's stored
           ``figure_text``), and the stored canon segment must equal the stored page; every other page is excluded from
           the projection with its facts, by class. Joined separators are located in the off text by a sentinel line
           in place of each blank separator line (removing the sentinels must give the off text exactly, else the page
           is excluded), then mapped to canon offsets through the figure edits and the spanmap.
  replay   EARLY CENSUS (v): census-v's zero-model validator replay (``census_v.py`` / p02, REV.03) on every capture of
           the manifest, re-validated on its owning chunk under ORIG (today's view), C (p02's upper rule, re-run in the
           same tree as the control) and one PROJECTED arm per setting (and its ``noSS`` twin, small_stack off): two
           support-view blocks merge exactly where a joined separator projects (never a terminator test). Chunks whose
           text differs from the stored canon, or that touch an excluded page, are excluded from every arm.
  landing  LANDING CENSUS (ii)' + (iv) (step (e)): the REAL wired parser (parse_pdf) off and "adjacent" by an in-memory
           lever override, per page: I1 against the stored page texts, the seam, HARNESS = WIRED against the harness's
           own path from the extract cache (page text and the meta stamp; a difference is a DEFECT that stops the
           build: exit 5), I2 / I3 (only line breaks move but R2's rewrite at a joined break), digit runs, the
           structure invariant, typography; then the re-chunk of every changed document on its stored canon pages
           (local labels, front matter, the chunker, Gate A / Gate B, chunk language labels, the title heading rung).
  packs    LANDING CENSUS (vi): pack records under eval/packs naming a changed PDF by document id or sha256 (files only;
           records with only chunk ids counted as unresolved).

The ``--proposed`` file is either one setting (``{constant: value}``) or several named ones (``{name: {...}}``).

Every figure "reads neither gain nor loss" (SENS.11). No model call, no network (a socket guard is installed), no DB:
the manifest is census-v's ``a1.tsv`` (read READ ONLY from production by census-v's guarded runline; each capture's
sha256 is checked against it). Heavy: run it in a capped user scope (BG.19), ``--procs`` <= 8.

Usage (from the lane checkout, PYTHONPATH=src):
  python eval/tools/pdf_paragraphs_census.py extract --manifest A1 --out DIR [--procs 6] [--limit N]
  python eval/tools/pdf_paragraphs_census.py census  --manifest A1 --out DIR --weights PERDOC [--proposed F] [--procs 6]
  python eval/tools/pdf_paragraphs_census.py replay  --manifest A1 --out DIR [--procs 6]
  python eval/tools/pdf_paragraphs_census.py landing --manifest A1 --out DIR [--procs 6] [--limit N]
  python eval/tools/pdf_paragraphs_census.py packs   --manifest A1 --out DIR
"""

from __future__ import annotations

import argparse
import collections
import dataclasses
import gzip
import hashlib
import importlib.util
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import time
import tomllib
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any
from unittest import mock

from km.common.jsonl import jsonl_lines  # OI-740: the one JSONL line splitter

#: the checkout whose km.toml and p02 probe are read (a stamped copy of this file sets PJ_CENSUS_REPO, BG.05)
REPO = Path(os.environ.get("PJ_CENSUS_REPO") or Path(__file__).resolve().parents[2])
RAW = Path("/srv/km/raw")
DERIVED = Path("/srv/km/derived")
P02 = REPO / "eval/reports/session-145/lanes/s145-fapdf/probes/p02_lever_sizing.py"
#: the sentinel standing in for each blank separator line (supplementary private use; a page holding it is excluded)
SENT = chr(0x10FFFD)
WIDE_PITCH_TOL = 1.6
#: the design's audit "joined chains whose median row is under 0.6 of the page's body width" (fixed, never a constant)
AUDIT_BODY_FRAC = 0.6
P02_TERMINATORS = ".!?:;" + chr(0x061F) + chr(0x061B) + chr(0x3002)
P02_CLOSERS = "\"')]" + chr(0x00BB) + chr(0x200F) + chr(0x200E)


def _guard_network() -> None:
    def refuse(*_a: object, **_k: object) -> None:
        raise RuntimeError("pdf_paragraphs_census: network use refused (file-only census)")

    socket.socket.connect = refuse
    socket.create_connection = refuse


# ------------------------------------------------------------------------------------------------ manifest
@dataclasses.dataclass(frozen=True)
class DocRow:
    doc_id: str
    sha: str
    lang: str
    capture: str
    capture_sha: str
    kept_rate: float


def read_manifest(path: Path) -> list[DocRow]:
    """census-v's a1.tsv: a GUARD line, then doc_id, sha256, language, capture path, capture sha256, kept_rate, ..."""
    out = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        f = ln.split("\t")
        if len(f) < 6 or ln.startswith("GUARD"):
            continue
        out.append(DocRow(f[0], f[1], f[2], f[3], f[4], float(f[5] or 0.05)))
    return out


def raw_pdf(sha: str) -> Path:
    return RAW / sha[:2] / f"{sha}.pdf"


# ------------------------------------------------------------------------------------------------ extract
def _strip_block(b: Mapping[str, Any]) -> dict[str, Any]:
    """The fields rule pj1 reads from a dict text block (the cache keeps no font names, colours or chars)."""
    return {
        "number": b["number"],
        "type": 0,
        "bbox": tuple(b["bbox"]),
        "lines": [
            {
                "bbox": tuple(ln["bbox"]),
                "dir": tuple(ln.get("dir", (1.0, 0.0))),
                "wmode": ln.get("wmode", 0),
                "spans": [
                    {
                        "text": s.get("text", ""),
                        "size": s.get("size", 0.0),
                        "flags": s.get("flags", 0),
                        "origin": tuple(s["origin"]),
                    }
                    for s in ln.get("spans", ())
                ],
            }
            for ln in b.get("lines", ())
        ],
    }


def extract_doc(args: tuple[str, str, str]) -> dict[str, Any]:
    """One document through production's PDF page loop (parse_pdf's route + the seam), cached under ``cache``."""
    sha, cache_dir, tmp_root = args
    import fitz

    from km.common.mupdf import page_text_dict
    from km.ingest import parse as P
    from km.ingest.figures import FigureExporter
    from km.ingest.pdf_digit_map import open_pdf

    cfg = tomllib.loads((REPO / "km.toml").read_text(encoding="utf-8"))
    res: dict[str, Any] = {
        "sha": sha,
        "pages": [],
        "ocr": [],
        "newly_routed": 0,
        "dict_s": 0.0,
        "error": None,
    }
    td = tempfile.mkdtemp(prefix="w16-", dir=tmp_root)
    try:
        derived = Path(td)
        exporter = FigureExporter(sha, derived, cfg)
        with open_pdf(raw_pdf(sha), cfg) as (pdf, digits):  # OI-1230: parse_pdf's own open
            xref = P._XrefDigestCache(pdf)
            for i in range(pdf.page_count):
                page = pdf[i]
                pno = i + 1
                decision = P.route_page(page, cfg, digits=digits)
                if decision.needs_ocr:
                    res["newly_routed"] += int(decision.newly_routed)
                    res["ocr"].append(pno)
                    continue
                got = P.native_page_items(pdf, page, pno, sha, derived, cfg, xref, exporter)
                t0 = time.perf_counter()
                d = page_text_dict(page, flags=fitz.TEXTFLAGS_BLOCKS)
                res["dict_s"] += time.perf_counter() - t0
                want = {it.bno for it in got.items if it.kind == "text"}
                blocks = {
                    int(b["number"]): _strip_block(b)
                    for b in d.get("blocks", ())
                    if b.get("type") == 0 and int(b["number"]) in want
                }
                res["pages"].append((pno, [tuple(it) for it in got.items], blocks))
    except Exception as exc:  # counted, never silent
        res["error"] = type(exc).__name__
    finally:
        shutil.rmtree(td, ignore_errors=True)
    # the cache is JSON (this tool's own output, under local-only/): tuples come back as lists, block keys as strings
    with gzip.open(Path(cache_dir) / f"{sha}.margin2.json.gz", "wt", encoding="utf-8") as fh:
        json.dump(res, fh)
    return {
        "sha": sha,
        "pages": len(res["pages"]),
        "ocr": len(res["ocr"]),
        "error": res["error"],
        "dict_s": res["dict_s"],
    }


# ------------------------------------------------------------------------------------------------ the aligner
def separator_offsets(
    item_texts_by_page: Mapping[int, Sequence[str]], artifact: Any
) -> tuple[dict[int, str], dict[int, list[int] | None]]:
    """The off text of every page and, per page, the off-text offset of the line break that ENDS each item (the start of
    each blank separator line), in item order; ``None`` for a page whose sentinel run does not reproduce the off text.

    ``artifact`` maps ``{page: markdown}`` to ``{page: final markdown}`` through production's document-level rules. The
    sentinel stands in for the empty line of each separator; R1 never reads it as a number and R2 never matches across
    it, as neither matches across an empty line. R1's document gate (OI-1238) counts
    non-blank lines: :func:`make_artifact` hands it the pages without the sentinel."""
    off_pre = {p: "\n\n".join(ts) for p, ts in item_texts_by_page.items()}
    off = artifact(off_pre)
    usable = {p for p, ts in item_texts_by_page.items() if not any(SENT in t for t in ts)}
    sent_pre = {p: ("\n" + SENT + "\n").join(item_texts_by_page[p]) for p in usable}
    sent = artifact(sent_pre) if sent_pre else {}
    out: dict[int, list[int] | None] = {}
    for p in item_texts_by_page:
        s = sent.get(p)
        if s is None or s.replace(SENT, "") != off[p]:
            out[p] = None
            continue
        offs = []
        k = 0
        for i, ch in enumerate(s):
            if ch == SENT:
                offs.append(i - k - 1)
                k += 1
        out[p] = offs if len(offs) == max(0, len(item_texts_by_page[p]) - 1) else None
    return off, out


def make_artifact(*, newly_routed: int = 0) -> Any:
    from km.ingest import parse as P
    from km.ingest.pagetext import PageText, normalize_pagetext

    real = P._is_line_numbered_page

    def gate(text: str) -> bool:
        return real(text.replace(SENT, ""))

    def artifact(pages: Mapping[int, str]) -> dict[int, str]:
        pts = [PageText(page=p, source="native", markdown=md) for p, md in sorted(pages.items())]
        if not pts:
            return {}
        with mock.patch.object(P, "_is_line_numbered_page", gate):
            pts = P._apply_line_artifact_rules(pts, newly_routed=newly_routed)
        return {pt.page: normalize_pagetext(pt).markdown for pt in pts}

    return artifact


def figure_texts(stored: Mapping[str, Any]) -> dict[str, str]:
    """The figure stage's ``fence_text`` for one stored page (its parsed transcriptions by figure path)."""
    return {
        p: str(v.get("transcription", ""))
        for p, v in (stored.get("figure_text") or {}).items()
        if v.get("parsed")
    }


def shift_through_edits(offset: int, edits: Sequence[tuple[int, int, str]]) -> int | None:
    """An off-text offset carried across the figure stage's edits (ascending, non-overlapping); ``None`` inside one."""
    delta = 0
    for a, b, repl in edits:
        if b <= offset:
            delta += len(repl) - (b - a)
        elif a > offset:
            break
        else:
            return None
    return offset + delta


def page_validity(
    off: str, stored: Mapping[str, Any] | None
) -> tuple[str, list[tuple[int, int, str]]]:
    """``exact`` | ``figure_text`` (equal after the figure stage's own edit) | ``missing`` | ``stored_ocr`` | ``differs``."""
    from km.ingest.figure_stage import apply_edits, figure_edits

    if stored is None:
        return "missing", []
    if stored.get("source") != "native":
        return "stored_ocr", []
    s = str(stored.get("markdown", ""))
    if off == s:
        return "exact", []
    edits = figure_edits(off, figure_texts(stored))
    if edits and apply_edits(off, edits) == s:
        return "figure_text", edits
    return "differs", []


# ------------------------------------------------------------------------------------------------ census instruments
def column_pairs(items: Sequence[Any], c: Any) -> list[tuple[int, int]]:
    """The census's same-column pairing (design 2.11): each text item's last row with the NEAREST first row of another
    item below it in the same column (overlap rule pj1's); a lower item claimed twice keeps its nearest upper."""
    best: dict[int, tuple[float, int]] = {}
    for u, A in enumerate(items):
        if not A.rows:
            continue
        a = A.rows[-1]
        h = max(1.0, a.height)
        cand: tuple[float, int] | None = None
        for lo, B in enumerate(items):
            if lo == u or not B.rows:
                continue
            b = B.rows[0]
            dy = b.base - a.base
            if dy <= c.baseline_tol * h:
                continue
            ov = min(a.x1, b.x1) - max(a.x0, b.x0)
            if ov < c.column_overlap * max(0.1, min(a.width, b.width)):
                continue
            if cand is None or dy < cand[0]:
                cand = (dy, lo)
        if cand is None:
            continue
        dy, lo = cand
        if lo not in best or dy < best[lo][0]:
            best[lo] = (dy, u)
    pairs = sorted((u, lo) for lo, (_dy, u) in best.items())
    seen: set[int] = set()
    out = []
    for u, lo in pairs:
        if u in seen:
            continue
        seen.add(u)
        out.append((u, lo))
    return out


def page_gutter(items: Sequence[Any]) -> tuple[float | None, bool]:
    """The gutter discriminator (design 2.11): a vertical line that at most a tenth of the page's text rows cross, with
    five or more rows on each side whose NEAR edges align (within one font size) and both sides prose-like (most
    rows reach their side's far edge). Returns ``(gutter x or None, page is right-to-left)``."""
    import bisect

    rows = [r for it in items if it.kind == "text" for r in it.rows if r.horizontal]
    if len(rows) < 10:
        return None, False
    rtl = sum(r.rtl for r in rows) * 2 > len(rows)
    x1s = sorted(r.x1 for r in rows)
    x0s = sorted(r.x0 for r in rows)
    n = len(rows)
    best: tuple[int, float] | None = None
    for g in sorted({*x1s, *x0s}):
        left = bisect.bisect_right(x1s, g)
        right = n - bisect.bisect_left(x0s, g)
        if n - left - right > max(1, n // 10):
            continue
        m = min(left, right)
        if m >= 5 and (best is None or m > best[0]):
            best = (m, g)
    if best is None:
        return None, rtl
    g = best[1]
    sides = ([r for r in rows if r.x1 <= g], [r for r in rows if r.x0 >= g])
    for side in sides:
        near = Counter(round((r.x1 if rtl else r.x0) / max(1.0, r.size)) for r in side)
        if near.most_common(1)[0][1] < 5:
            return None, rtl
        far = min(r.x0 for r in side) if rtl else max(r.x1 for r in side)
        reach = 0
        for a, b in zip(side, side[1:], strict=False):
            room = (a.x0 - far) if rtl else (far - a.x1)
            reach += int(room < 2 * b.char_width + 0.1)
        if reach * 2 <= max(1, len(side) - 1):
            return None, rtl
    return g, rtl


def _side(row: Any, g: float) -> int:
    return 0 if row.x1 <= g else (1 if row.x0 >= g else -1)


def layout_class(items: Sequence[Any], g: float | None) -> str:
    rows = [r for it in items if it.kind == "text" for r in it.rows if r.horizontal]
    if len(rows) < 10:
        return "few"
    if g is None:
        return "single"
    texts = [it for it in items if it.kind == "text" and it.rows]
    cross = tot = 0
    for A, B in zip(texts, texts[1:], strict=False):
        sa, sb = _side(A.rows[-1], g), _side(B.rows[0], g)
        if sa < 0 or sb < 0:
            continue
        tot += 1
        cross += int(sa != sb)
    return "two_col_interleaved" if tot and cross / tot >= 0.3 else "two_col_stacked"


def nonneighbour_class(items: Sequence[Any], u: int, lo: int, g: float | None) -> str:
    """L1 (two columns interleaved: the continuation on one side of the gutter, every item between on the other), L3
    (every item between lies on the upper row's baseline within 1.5 font sizes of it: one printed line in pieces),
    else L2 / unknown (design 2.11)."""
    if lo < u:
        return "back"
    a, b = items[u].rows[-1], items[lo].rows[0]
    mids = items[u + 1 : lo]
    h = max(1.0, a.height)
    if mids and all(m.rows and abs(m.rows[0].base - a.base) <= 0.5 * h for m in mids):
        gaps = [max(m.rows[0].x0 - a.x1, a.x0 - m.rows[0].x1, 0.0) for m in mids]
        if min(gaps) < 1.5 * max(1.0, a.size):
            return "L3"
    if g is not None and mids:
        sa, sb = _side(a, g), _side(b, g)
        if sa >= 0 and sa == sb and all(m.rows and _side(m.rows[0], g) == 1 - sa for m in mids):
            return "L1"
    return "L2"


def chains(n: int, decisions: Sequence[Any]) -> list[list[int]]:
    """Maximal runs of joined stored neighbours (items index lists, length >= 2)."""
    joined = {d.upper for d in decisions if d.joined}
    out: list[list[int]] = []
    cur = [0] if n else []
    for i in range(1, n):
        if (i - 1) in joined:
            cur.append(i)
        else:
            if len(cur) > 1:
                out.append(cur)
            cur = [i]
    if len(cur) > 1:
        out.append(cur)
    return out


def r1_dropped_lines(
    item_texts: Mapping[int, Sequence[str]], *, newly_routed: int = 0
) -> dict[int, set[int]]:
    """Page -> the line indices production's R1 (``parse.margin_number_lines``, D-3012) drops from the document's pages."""
    from km.ingest.pagetext import PageText
    from km.ingest.parse import margin_number_lines

    return margin_number_lines(
        (
            PageText(page=p, source="native", markdown=item_texts_join(ts))
            for p, ts in item_texts.items()
        ),
        newly_routed=newly_routed,
    )[0]


def band(x: float) -> str:
    """Baseline distance over font size (design 5 (ii), m6)."""
    return (
        "<1.4"
        if x < 1.4
        else "1.4-1.6"
        if x < 1.6
        else "1.6-2.0"
        if x < 2.0
        else "2.0-2.6"
        if x < 2.6
        else ">=2.6"
    )


def pband(x: float) -> str:
    """Baseline distance over the stack's modal pitch."""
    for lim in (1.0, 1.1, 1.25, 1.4, 1.6, 2.0, 3.0):
        if x <= lim:
            return f"<={lim}"
    return ">3.0"


def rband(room: float, need: float) -> str:
    """short_row's room over need (room >= need refused)."""
    x = room / need if need else 99.0
    for lim in (1.25, 1.5, 2.0, 3.0, 5.0):
        if x < lim:
            return f"<{lim}"
    return ">=5"


# ------------------------------------------------------------------------------------------------ census (ii)
def _settings(proposed: Mapping[str, Any] | None) -> dict[str, Any]:
    from km.ingest.pdf_paragraphs import DRAFT

    out = {"draft": DRAFT, "wide": dataclasses.replace(DRAFT, pitch_tol=WIDE_PITCH_TOL)}
    if proposed and all(isinstance(v, dict) for v in proposed.values()):
        # several named settings: {name: {constant: value}} (the constants D-row's switched-off variants)
        for name, over in proposed.items():
            out[str(name)] = dataclasses.replace(DRAFT, **over)
    elif proposed:
        out["proposed"] = dataclasses.replace(DRAFT, **proposed)
    for name in [n for n in out if n in ("draft", "wide", "proposed")]:
        out[name + "_noSS"] = dataclasses.replace(out[name], min_stack_rows=0)
    return out


def census_doc(args: tuple[DocRow, str, dict[str, Any] | None]) -> dict[str, Any]:
    row, cache_dir, proposed = args
    from km.claims import support as S
    from km.common.config import count_tokens
    from km.common.lang import Script, dominant_script, sentence_split_regex
    from km.ingest import mdstruct
    from km.ingest import parse as P
    from km.ingest import pdf_paragraphs as pj
    from km.ingest.typography import normalize_typography

    cfg = tomllib.loads((REPO / "km.toml").read_text(encoding="utf-8"))
    tok = P._tokenizer_for(cfg)
    target = int(cfg["chunk"]["target_tokens_max"])
    hard = int(cfg["chunk"]["hard_cap_tokens"])
    splitter = sentence_split_regex(cfg)
    C: Counter[str] = Counter()
    PD: Counter[str] = Counter()
    worst_ratio = 0.0
    res: dict[str, Any] = {
        "sha": row.sha,
        "doc": row.doc_id,
        "lang": row.lang,
        "C": C,
        "PD": PD,
        "joins": {},
        "invalid": [],
        "layout": "none",
    }
    cp = Path(cache_dir) / f"{row.sha}.margin2.json.gz"
    if not cp.exists():
        C["docs_not_extracted"] += 1
        return res
    with gzip.open(cp, "rt", encoding="utf-8") as fh:
        cache = json.load(fh)
    if cache["error"]:
        C["docs_extract_error:" + cache["error"]] += 1
        return res
    C["docs"] += 1
    C["dict_read_ms"] += int(1000 * cache["dict_s"])
    C["pages_ocr_route"] += len(cache["ocr"])
    pages = [
        (int(pno), [tuple(it) for it in items], {int(k): b for k, b in blocks.items()})
        for pno, items, blocks in cache["pages"]
    ]
    blocks_of = {pno: blocks for pno, _items, blocks in pages}
    items_of = {pno: items for pno, items, _blocks in pages}
    if not pages:
        C["docs_no_native_page"] += 1
        return res
    artifact = make_artifact(newly_routed=cache["newly_routed"])
    item_texts = {pno: [it[2] for it in items] for pno, items, _b in pages}
    off, seps = separator_offsets(item_texts, artifact)
    # stored page texts and canon
    stored: dict[int, dict[str, Any] | None] = {}
    for pno, _items, _b in pages:
        p = DERIVED / "pagetext" / row.sha / f"{pno:04d}.json"
        stored[pno] = json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    canon_txt = DERIVED / "canon" / f"{row.sha}.txt"
    canon_map = DERIVED / "canon" / f"{row.sha}.spanmap.json"
    canon = canon_txt.read_text(encoding="utf-8") if canon_txt.exists() else None
    segs = (
        {
            int(s["page"]): (int(s["canon_start"]), int(s["canon_end"]))
            for s in json.loads(canon_map.read_text(encoding="utf-8"))["segments"]
        }
        if canon_map.exists()
        else {}
    )
    valid: dict[int, list[tuple[int, int, str]]] = {}
    for pno, _items, _b in pages:
        v, edits = page_validity(off[pno], stored[pno])
        if v in ("exact", "figure_text"):
            st = stored[pno]
            s = str(st.get("markdown", "")) if st else ""
            seg = segs.get(pno)
            if canon is None or (s and (seg is None or canon[seg[0] : seg[1]] != s)):
                v = "canon_differs"
            elif seps[pno] is None:
                v = "sentinel_unmapped"
        C["validity:" + v] += 1
        PD["validity:" + v] += 1
        if v in ("exact", "figure_text"):
            valid[pno] = edits
        elif pno in segs:
            res["invalid"].append(segs[pno])
    settings = _settings(proposed)
    # repeated rows (header / footer residue): a row text on three or more pages of the document
    page_rows: dict[int, set[str]] = collections.defaultdict(set)
    geo: dict[str, dict[int, list[Any]]] = {}
    for name, c in settings.items():
        geo[name] = {}
        for pno, items, blocks in pages:
            # the SHARED page function's item step (pj.page_items: the wired parser's own path)
            its = pj.page_items([P.NativePageItem(*it) for it in items], blocks, c)
            geo[name][pno] = its
            if name == "draft":
                for it in its:
                    for r in it.rows:
                        page_rows[pno].add(" ".join(f.text for f in r.fragments).strip())
    rep_count = Counter(t for s in page_rows.values() for t in s if t)
    repeated = {t for t, n in rep_count.items() if n >= 3}
    # per-page structure: script, layout, gutter (draft geometry)
    scripts: dict[int, str] = {}
    gutters: dict[int, tuple[float | None, bool]] = {}
    layouts: Counter[str] = Counter()
    for pno, its in geo["draft"].items():
        sc = dominant_script(" ".join(it.text for it in its if it.kind == "text"))[0]
        scripts[pno] = sc.name
        g = page_gutter(its)
        gutters[pno] = g
        lc = layout_class(its, g[0])
        layouts[lc] += 1
        C["pages_layout:" + lc] += 1
        C["pages_script:" + scripts[pno]] += 1
        for k, it in enumerate(its):
            C["items:" + it.status] += 1
            C[f"items:{it.status}:{scripts[pno]}"] += 1
            # residue: a soft hyphen at a block's end (typography strips it; the word stays split by the separator)
            blk = blocks_of[pno].get(int(it.bno)) if it.bno is not None else None
            if (
                blk
                and blk["lines"]
                and "".join(str(sp["text"]) for sp in blk["lines"][-1]["spans"])
                .rstrip(" \t")
                .endswith("\xad")
            ):
                C["soft_hyphen_block_ends"] += 1
                C["soft_hyphen_block_ends_with_text_below"] += int(
                    k + 1 < len(its) and its[k + 1].kind == "text"
                )
            if it.status == "ok":
                C[f"items_tie_differs_lines:{scripts[pno]}"] += it.tie_differs
    classed = {k: v for k, v in layouts.items() if k != "few"}
    tot = sum(classed.values())
    if tot:
        top, nmax = max(classed.items(), key=lambda kv: kv[1])
        res["layout"] = top if nmax * 2 > tot else "other"
    else:
        res["layout"] = "few_text"
    C["docs_layout:" + res["layout"]] += 1
    C["pages"] += len(pages)
    # upper rule (p02 [C]) pairs per page
    upper = 0
    for its in geo["draft"].values():
        for A, B in zip(its, its[1:], strict=False):
            if A.kind == "table" or B.kind == "table":
                continue
            tail = A.text.rstrip().rstrip(P02_CLOSERS)
            if tail and tail[-1] not in P02_TERMINATORS:
                upper += 1
    C["upper_rule_pairs"] += upper
    PD["upper_rule_pairs"] += upper
    texts_line_start: dict[int, list[int]] = {}
    for pno, items, _b in pages:
        starts = []
        ln = 0
        for it in items:
            starts.append(ln)
            ln += it[2].count("\n") + 2
        texts_line_start[pno] = starts
    vocab_pages = None
    r1_drop = r1_dropped_lines(item_texts, newly_routed=cache["newly_routed"])
    for name, c in settings.items():
        on_pre: dict[int, str] = {}
        dec_by_page: dict[int, list[Any]] = {}
        for pno in geo[name]:
            # the SHARED page function (pj.join_page), exactly as km.ingest.parse._pdf_native_page calls it
            pjoin = pj.join_page([P.NativePageItem(*it) for it in items_of[pno]], blocks_of[pno], c)
            ds = list(pjoin.decisions)
            dec_by_page[pno] = ds
            on_pre[pno] = pjoin.markdown
        on = artifact(on_pre)
        joins_canon: list[int] = []
        full = not name.endswith("_noSS")
        for pno, ds in dec_by_page.items():
            its = geo[name][pno]
            sc = scripts[pno]
            nj = sum(d.joined for d in ds)
            C[f"{name}|pairs"] += len(ds)
            C[f"{name}|joins"] += nj
            C[f"{name}|joins:{sc}"] += nj
            C[f"{name}|pairs:{sc}"] += len(ds)
            PD[f"{name}|joins"] += nj
            # projection
            if pno in valid and seps[pno] is not None:
                seg = segs.get(pno)
                for d in ds:
                    if not d.joined:
                        continue
                    o = shift_through_edits(seps[pno][d.upper], valid[pno])
                    if o is None or seg is None:
                        C[f"{name}|projection_unmapped"] += 1
                        continue
                    if canon is None or canon[seg[0] + o : seg[0] + o + 2] != "\n\n":
                        C[f"{name}|projection_not_blank_line"] += 1
                        continue
                    joins_canon.append(seg[0] + o)
            if not full:
                continue
            for d in ds:
                C[f"{name}|first:{d.code}"] += 1
                if len(d.codes) == 1:
                    C[f"{name}|sole:{d.codes[0]}"] += 1
                if d.joined:
                    A, B = its[d.upper], its[d.lower]
                    a, b = A.rows[-1], B.rows[0]
                    C[f"{name}|joins_band:{band(d.measures.get('dy_size', 0.0))}"] += 1
                    C[f"{name}|joins_both_rows_end_digit"] += int(
                        a.end.text.rstrip()[-1:].isdigit() and b.end.text.rstrip()[-1:].isdigit()
                    )
                    # N-4: a Han / kana first character that fits with one character of slack (no space follows it)
                    if pj._CJK_CHAR_RE.match(b.start.text.strip()[:1] or " "):
                        C[f"{name}|han_joins"] += 1
                        if d.measures.get("room", 0.0) >= d.measures.get("need", 0.0) / 2:
                            C[f"{name}|han_joins_room_ge_one_char"] += 1
                    if "dy_pitch" in d.measures:
                        C[f"{name}|joins_dy_over_modal:{pband(d.measures['dy_pitch'])}"] += 1
                    if len(a.fragments) > 1 or len(b.fragments) > 1:
                        C[f"{name}|joins_multi_fragment:{sc}"] += 1
                    sa = dominant_script(" ".join(f.text for f in a.fragments))[0]
                    sb = dominant_script(" ".join(f.text for f in b.fragments))[0]
                    C[f"{name}|joins_script_change"] += int(
                        sa != sb and Script.OTHER not in (sa, sb)
                    )
                    if P.hyphen_wrap_at_join(A.text, B.text):
                        C[f"{name}|r2_shape_at_join"] += 1
                    first = b.start.text.lstrip()[:1]
                    if first and not first.isalnum() and not pj.LIST_RE.match(b.start.text):
                        C[f"{name}|residue_list_nonalnum_start"] += 1
                    blk = blocks_of[pno].get(int(B.bno)) if B.bno is not None else None
                    if blk and blk["lines"] and blk["lines"][0]["spans"]:
                        s0 = blk["lines"][0]["spans"][0]
                        if (
                            str(s0["text"]).strip()[:1].isdigit()
                            and float(s0["size"]) < b.size - c.font_size_tol
                        ):
                            C[f"{name}|residue_footnote_digit_span"] += 1
                    text_idx = [k for k, it in enumerate(its) if it.kind == "text"]
                    if text_idx and (d.upper == text_idx[0] or d.lower == text_idx[-1]):
                        C[f"{name}|residue_first_or_last_text_row"] += 1
                    ra = " ".join(f.text for f in a.fragments).strip()
                    rb = " ".join(f.text for f in b.fragments).strip()
                    if ra in repeated or rb in repeated:
                        C[f"{name}|residue_repeated_line"] += 1
                elif d.codes == ("pitch",) and "dy_pitch" in d.measures:
                    C[f"{name}|sole_pitch_dy_over_modal:{pband(d.measures['dy_pitch'])}"] += 1
                elif d.codes == ("short_row",):
                    C[
                        f"{name}|sole_short_row_room_over_need:{rband(d.measures.get('room', 0.0), d.measures.get('need', 0.0))}"
                    ] += 1
                elif d.codes == ("not_prose",):
                    C[
                        f"{name}|sole_not_prose:prose={d.measures.get('prose', 0.0) > c.prose_share}"
                        f":wide={d.measures.get('width_frac', 0.0) >= c.prose_body_frac}:end={int(d.measures.get('has_end', 0.0))}"
                    ] += 1
                elif d.codes == ("small_stack",):
                    C[f"{name}|sole_small_stack:rows={int(d.measures.get('stack_rows', 0.0))}"] += 1
            # chains: audits and the (iv) checks
            body = pj.body_width(its, c)
            for ch in chains(len(its), ds):
                rows = [r for k in ch for r in its[k].rows]
                C[f"{name}|chains"] += 1
                C[
                    f"{name}|chain_rows:"
                    + (
                        "2"
                        if len(rows) == 2
                        else "3-5"
                        if len(rows) <= 5
                        else "6-20"
                        if len(rows) <= 20
                        else ">20"
                    )
                ] += 1
                rl = "2" if len(rows) == 2 else "3-5" if len(rows) <= 5 else "6+"
                # the module's median (the upper one), so the audit reads the rule's own measure
                upper_median = sorted(r.width for r in rows)[len(rows) // 2]
                if body and upper_median < AUDIT_BODY_FRAC * body:
                    C[f"{name}|audit_chain_narrow(<0.6 body)"] += 1
                    C[f"{name}|audit_chain_narrow(<0.6 body):{sc}:rows={rl}"] += 1
                # the guard's own sentence-end test (M-1: a decimal point is none); the raw-character form beside it
                if len(rows) >= 6 and not any(
                    pj.has_sentence_end(f.text) for r in rows for f in r.fragments
                ):
                    C[f"{name}|audit_chain_6plus_rows_no_sentence_end"] += 1
                    C[f"{name}|audit_chain_6plus_rows_no_sentence_end:{sc}"] += 1
                if len(rows) >= 6 and not any(
                    ch_ in pj.SENTENCE_ENDS for r in rows for f in r.fragments for ch_ in f.text
                ):
                    C[f"{name}|audit_chain_6plus_rows_no_sentence_end_raw_dots"] += 1
                if sum(r.end.text.rstrip()[-1:].isdigit() for r in rows) * 2 >= len(rows):
                    C[f"{name}|audit_chain_half_rows_end_digit"] += 1
                    C[f"{name}|audit_chain_half_rows_end_digit:{sc}:rows={rl}"] += 1
                # the m2 audit RE-SPECIFIED (M-1): chains with half or more rows set as label + number fragment
                if sum(pj.is_number_fragment_row(r) for r in rows) * 2 >= len(rows):
                    C[f"{name}|audit_chain_half_rows_number_fragment"] += 1
                    C[f"{name}|audit_chain_half_rows_number_fragment:{sc}:rows={rl}"] += 1
                if sum(bool(pj.LIST_RE.match(r.start.text)) for r in rows) >= 2:
                    C[f"{name}|audit_chain_2plus_list_lines"] += 1
                    C[f"{name}|audit_chain_2plus_list_lines:{sc}"] += 1
                # by rule zero: a list-marker line as the FIRST row of a joined (non-first) item; for a right-to-left
                # row both string ends are read (M-2)
                C[f"{name}|audit_list_line_joined_into"] += sum(
                    pj.starts_like_list_item(its[k].rows[0].start.text, its[k].rows[0].rtl)
                    for k in ch[1:]
                )
                # B-2: joins in a chain that a LITERAL budget (the paragraph's longest stretch, wherever it sits)
                # would refuse; the pinned budget reads only the stretch a join creates
                para_cuts = [
                    0,
                    *(m.end() for m in pj.CUT_RE.finditer("\n".join(its[k].text for k in ch))),
                ]
                para_len = len("\n".join(its[k].text for k in ch))
                para_cuts.append(para_len)
                C[f"{name}|b2_chains_checked"] += 1
                C[f"{name}|b2_literal_budget_would_refuse_joins"] += 0  # a counted zero prints
                if (
                    max(b - a for a, b in zip(para_cuts, para_cuts[1:], strict=False))
                    > c.stretch_max
                ):
                    C[f"{name}|b2_literal_budget_would_refuse_joins"] += len(ch) - 1
                    C[f"{name}|b2_literal_budget_would_refuse_chains"] += 1
                para = "\n".join(its[k].text for k in ch)
                nt = count_tokens(para, tok)
                worst_ratio = max(worst_ratio, nt / max(1, len(para)))
                atoms = [x for x in splitter.split(para) if x.strip()]
                big = max((count_tokens(x, tok) for x in atoms), default=0)
                C[f"{name}|chains_atom_over_target"] += int(big > target)
                C[f"{name}|chains_atom_over_hard_cap"] += int(big > hard)
                off_big = max(
                    (
                        count_tokens(x, tok)
                        for k in ch
                        for x in splitter.split(its[k].text)
                        if x.strip()
                    ),
                    default=0,
                )
                C[f"{name}|chains_atom_over_target_off"] += int(off_big > target)
            # barriers inside R1 runs, paragraphs cut by a page break
            if pno in r1_drop and any(d.code == "bare_number" for d in ds):
                dropped = r1_drop[pno]
                starts = texts_line_start[pno]
                for d in ds:
                    if d.code != "bare_number":
                        continue
                    a_last = starts[d.upper] + its[d.upper].text.count("\n")
                    b_first = starts[d.lower]
                    C[f"{name}|bare_number_barrier_in_R1_run"] += int(
                        a_last in dropped or b_first in dropped
                    )
            # invariants on the page
            # the write-time typography pass on the joined page: a DEFECT only where the off text is an identity
            # (table items carry their own un-normalised characters before any join)
            off_id = normalize_typography(item_texts_join(item_texts[pno])) == item_texts_join(
                item_texts[pno]
            )
            if normalize_typography(on_pre[pno]) != on_pre[pno]:
                C[f"{name}|typography_not_identity_on" + ("" if off_id else "_and_off")] += 1
                if off_id:
                    C[f"{name}|DEFECT_typography_not_identity_created_by_join"] += 1
            if re.findall(r"\d+", off[pno]) != re.findall(r"\d+", on[pno]):
                C[f"{name}|DEFECT_digit_runs_differ"] += 1
            nb_off = [
                (b.kind, off[pno][b.start : b.end])
                for b in mdstruct.scan_markdown(off[pno])
                if b.kind != "para"
            ]
            nb_on = [
                (b.kind, on[pno][b.start : b.end])
                for b in mdstruct.scan_markdown(on[pno])
                if b.kind != "para"
            ]
            if nb_off != nb_on:
                C[f"{name}|DEFECT_structure_blocks_differ"] += 1
            tr_off = [off[pno][u.s : u.e] for u in S._units(off[pno]) if u.table]
            tr_on = [on[pno][u.s : u.e] for u in S._units(on[pno]) if u.table]
            if tr_off != tr_on:
                C[f"{name}|DEFECT_table_rows_differ"] += 1
            if seps[pno] is not None:
                joined_at = sorted(seps[pno][d.upper] for d in ds if d.joined)
                simple = list(off[pno])
                for o in reversed(joined_at):
                    if simple[o : o + 2] == ["\n", "\n"]:
                        del simple[o]
                    else:
                        C[f"{name}|DEFECT_join_not_on_blank_line"] += 1
                simple_s = "".join(simple)
                if vocab_pages is None:
                    stripped = [
                        P._without_lines(item_texts_join(item_texts[p]), r1_drop.get(p, set()))
                        for p in item_texts
                    ]
                    vocab_pages = P.doc_vocabulary(stripped)
                expect = normalize_typography(P.dehyphenate(simple_s, vocab_pages))
                if expect != on[pno]:
                    C[f"{name}|DEFECT_I3_on_text_differs"] += 1
                C[f"{name}|r2_rewrites_at_joins"] += int(simple_s != expect)
                C[f"{name}|I3_pages_checked"] += 1
        # paragraphs cut by a page break: the last BODY row of a page (an item in a stack of min_stack_rows rows or
        # more) would pass the text and typography guards with the first body row of the next native page
        if full:

            def body_items(ds: Sequence[Any], c: Any = c) -> set[int]:
                return {
                    k
                    for d in ds
                    if d.measures.get("stack_rows", 0.0) >= c.min_stack_rows
                    for k in (d.upper, d.lower)
                }

            pnos = sorted(dec_by_page)
            for p1, p2 in zip(pnos, pnos[1:], strict=False):
                if p2 != p1 + 1:
                    continue
                b1, b2 = body_items(dec_by_page[p1]), body_items(dec_by_page[p2])
                if not b1 or not b2:
                    continue
                a_row, b_row = geo[name][p1][max(b1)].rows[-1], geo[name][p2][min(b2)].rows[0]
                C[f"{name}|page_breaks_between_body_rows"] += 1
                if (
                    not pj.ends_on_terminator(a_row.end.text)
                    and not pj.LIST_RE.match(b_row.start.text)
                    and abs(a_row.size - b_row.size) <= c.font_size_tol
                    and a_row.allbold == b_row.allbold
                    and a_row.rtl == b_row.rtl
                ):
                    C[f"{name}|paragraph_cut_by_page_break"] += 1
            # adjacency limit (2.11): same-column continuations through the same guards
            for pno, its in geo[name].items():
                cps = column_pairs(its, c)
                cds = pj.decide(its, cps, c)
                sc = scripts[pno]
                g = gutters[pno][0]
                for d in cds:
                    if not d.joined:
                        continue
                    C[f"{name}|cont"] += 1
                    C[f"{name}|cont:{sc}"] += 1
                    PD[f"{name}|cont"] += 1
                    if d.lower == d.upper + 1:
                        C[f"{name}|cont_neighbour"] += 1
                        C[f"{name}|cont_neighbour:{sc}"] += 1
                        PD[f"{name}|cont_neighbour"] += 1
                        continue
                    A, B = its[d.upper], its[d.lower]
                    so = A.bno is not None and B.bno is not None and B.bno == A.bno + 1
                    cls = nonneighbour_class(its, d.upper, d.lower, g)
                    C[f"{name}|cont_nonneighbour"] += 1
                    C[f"{name}|cont_nonneighbour:{sc}"] += 1
                    C[f"{name}|cont_nonneighbour_bno+1:{sc}"] += int(so)
                    C[f"{name}|cont_nonneighbour_class:{cls}"] += 1
                    C[f"{name}|cont_nonneighbour_class:{cls}:bno+1={int(so)}"] += 1
                    PD[f"{name}|cont_nonneighbour"] += 1
                    PD[f"{name}|cont_nonneighbour_bno+1"] += int(so)
                    PD[f"{name}|cont_nonneighbour_L1"] += int(cls == "L1")
        res["joins"][name] = sorted(set(joins_canon))
    C["worst_tokens_per_char_x1e6"] = max(C["worst_tokens_per_char_x1e6"], int(worst_ratio * 1e6))
    return res


def item_texts_join(texts: Sequence[str]) -> str:
    return "\n\n".join(texts)


# ------------------------------------------------------------------------------------------------ replay (v)
_P02: Any = None


def _p02() -> Any:
    global _P02
    if _P02 is None:
        spec = importlib.util.spec_from_file_location("p02_w16", P02)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(P02.parent))
        spec.loader.exec_module(mod)
        _P02 = mod
    return _P02


def projected_units(text: str, joined: Iterable[int], units_fn: Any = None) -> tuple[Any, ...]:
    """Today's support units, with two consecutive non-table blocks merged exactly where a joined separator projects
    (the line break that ends the upper block, followed by one blank line). Never a terminator test. ``units_fn`` is
    the UNPATCHED ``support._units`` (the replay patches the module attribute while it builds a view)."""
    from km.claims import support as S

    units = (units_fn or S._units)(text)
    jset = set(joined)
    if not jset:
        return units
    blocks = sorted({(u.ps, u.pe) for u in units})
    table = {(u.ps, u.pe) for u in units if u.table}
    remap: dict[tuple[int, int], tuple[int, int]] = {}
    cur: list[tuple[int, int]] = []

    def flush() -> None:
        if cur:
            span = (cur[0][0], cur[-1][1])
            for b in cur:
                remap[b] = span
            cur.clear()

    for b in blocks:
        if b in table:
            flush()
            remap[b] = b
            continue
        if cur and cur[-1][1] in jset and text[cur[-1][1] : b[0]] == "\n\n":
            cur.append(b)
            continue
        flush()
        cur.append(b)
    flush()
    return tuple(
        dataclasses.replace(u, ps=remap[(u.ps, u.pe)][0], pe=remap[(u.ps, u.pe)][1]) for u in units
    )


def subject_distance(view: Any, fields: Mapping[str, Any], pos: int) -> str:
    """The fact's distance to its subject in PRINTED lines (blank lines not counted): 0-1 / 2-3 / 4-5 / 6-10 / >10, the
    nearest non-blank line at or above the fact's line whose folded text holds the entity (or, for an entity broken over
    a line end, the upper of two adjacent lines read together); else ``section`` / ``not_found``."""
    from km.claims import support as S
    from km.claims.support_folds import fold_text

    f = S._read_fields(fields, view.rules)
    if not f.ent:
        return "no_entity"
    wb = view.rules.entity_word_boundary
    lines = view.text.split("\n")
    li = view.text.count("\n", 0, pos)
    printed = [k for k in range(li, -1, -1) if lines[k].strip()]

    def has(t: str) -> bool:
        return bool(S._ent_in(fold_text(t, rules=view.rules).text, f.ent, wb))

    found: int | None = None
    for dist, k in enumerate(printed):
        if has(lines[k]):
            found = dist
            break
        if dist + 1 < len(printed) and has(lines[printed[dist + 1]] + " " + lines[k]):
            found = dist + 1
            break
    if found is not None:
        d = found
        return (
            "0-1"
            if d <= 1
            else "2-3"
            if d <= 3
            else "4-5"
            if d <= 5
            else "6-10"
            if d <= 10
            else ">10"
        )
    if view.section and S._ent_in(view.section, f.ent, wb):
        return "section"
    return "not_found"


def replay_doc(args: tuple[DocRow, dict[str, Any] | None, str]) -> dict[str, Any]:
    row, proj, layout = args
    p02 = _p02()
    from km.claims import support as S
    from km.claims import support_folds as sf
    from km.claims import support_judge as sj

    orig_units = S._units
    T: Counter[str] = Counter()
    W: Counter[str] = Counter()  # weighted
    D: dict[str, dict[str, float]] = collections.defaultdict(dict)
    PDv: Counter[str] = Counter()
    out = {"doc": row.doc_id, "lang": row.lang, "T": T, "W": W, "D": D, "PD": PDv, "error": None}
    if not row.capture:
        return out
    data = open(row.capture, "rb").read()
    if hashlib.sha256(data).hexdigest() != row.capture_sha:
        out["error"] = "capture_sha_mismatch"
        return out
    grp = "fa" if row.lang == "fa" else "mixed" if row.lang == "mixed" else "nonfa"
    recs = [json.loads(x) for x in data.decode("utf-8").split("\n") if x.strip()]
    hdr = next((x for x in recs if x.get("type") == "header"), {})
    kr = float(hdr.get("kept_rate") or row.kept_rate or 0.05)
    chunks = {str(x["chunk_id"]): x for x in recs if x.get("type") == "chunk"}
    canon_p = DERIVED / "canon" / f"{row.sha}.txt"
    canon = canon_p.read_text(encoding="utf-8") if canon_p.exists() else None
    arms_pj = sorted(proj["joins"]) if proj else []
    invalid = [tuple(x) for x in (proj or {}).get("invalid", [])]
    route_cache: dict[tuple[str, int], str] = {}

    def page_route(page: object) -> str:
        if not isinstance(page, int):
            return "unknown"
        key = (row.sha, page)
        if key not in route_cache:
            p = DERIVED / "pagetext" / row.sha / f"{page:04d}.json"
            route_cache[key] = (
                str(json.loads(p.read_text(encoding="utf-8")).get("source") or "unknown")
                if p.exists()
                else "missing"
            )
        return route_cache[key]

    def chunk_ok(ch: Mapping[str, Any]) -> str:
        if proj is None:
            return "doc_not_in_census"
        cs, ce = ch.get("char_start"), ch.get("char_end")
        if not isinstance(cs, int) or not isinstance(ce, int) or canon is None:
            return "chunk_unanchored"
        if canon[cs:ce] != ch.get("text"):
            return "chunk_text_differs_from_canon"
        if any(cs < b and a < ce for a, b in invalid):
            return "chunk_on_excluded_page"
        return "ok"

    views: dict[tuple[str, Any, str], Any] = {}

    def view(own: Mapping[str, Any], rules: Any, arm: str, joined: list[int]) -> Any:
        key = (str(own["chunk_id"]), rules, arm)
        v = views.get(key)
        if v is None:
            text = str(own["text"])
            if arm == "ORIG":
                units_fn: Any = orig_units
            elif arm == "C":
                units_fn = p02.merged_units
            else:
                units_fn = lambda t, _j=joined: projected_units(t, _j, orig_units)  # noqa: E731
            S._units = units_fn
            try:
                v = S.build_view(text, str(own.get("section") or ""), _rules=rules)
            finally:
                S._units = orig_units
            views[key] = v
        return v

    def final(v: Any, fields: Mapping[str, Any], res: Any, j: object) -> tuple[str, int | None]:
        if res.verdict == S.Verdict.SUPPORTED:
            return "confirmed_validator", (res.span[0] if res.span else None)
        if res.judge_eligible:
            if isinstance(j, dict):
                ans = sj.JudgeAnswer(
                    verdict=j.get("answer"),
                    missing=tuple(j.get("missing") or ()),
                    line=j.get("line"),
                    no_answer=j.get("no_answer"),
                )
                r2, _ = sj.apply(v, fields, res, ans, "accept")
                if r2.verdict == S.Verdict.SUPPORTED:
                    line = j.get("line")
                    pos = (
                        v.units[line].s
                        if isinstance(line, int) and 0 <= line < len(v.units)
                        else None
                    )
                    return "confirmed_judge", pos
                return ("advisory" if r2.stored else "dropped"), None
            return ("advisory_unjudged" if res.stored else "dropped_unjudged"), None
        return ("advisory" if res.stored else "dropped"), None

    for rec in recs:
        if rec.get("type") != "claim":
            continue
        sv = rec.get("support_v2") or {}
        emit_id = str(rec.get("chunk_id"))
        own_id = str(sv.get("v2_owner_chunk_id") or rec.get("owner_chunk_id") or emit_id)
        own = chunks.get(own_id)
        if own is None:
            T["error:owner_chunk_missing"] += 1
            continue
        reatt = own_id != emit_id
        emitter = chunks.get(emit_id) or {}
        rules = (
            sf.rules_for_language(sf.retry_language(emitter.get("language"), own.get("language")))
            if reatt
            else sf.rules_for_language(own.get("language"))
        )
        w = (1.0 / kr) if rec.get("retained_by") == "sample" else 1.0
        fields = dict(rec.get("fields") or {})
        raw = rec.get("raw_model_claim") or {}
        sp = raw.get("span")
        hint = None
        if not reatt and isinstance(sp, dict):
            try:
                hint = int(sp["char_start"])  # census-v's fapdf_lib.hint_of
            except (KeyError, TypeError, ValueError):
                hint = None
        j = sv.get("judge")
        jc = (
            "not_judged"
            if not isinstance(j, dict)
            else ("no_answer" if j.get("no_answer") else str(j.get("answer") or "none"))
        )
        kind = str(own.get("kind"))
        route = page_route(own.get("page"))
        oc = sv.get("v2_outcome")
        rf = (
            "dropped"
            if oc == "grounding_failure"
            else "overlap_dropped"
            if oc == "overlap_dropped"
            else ("confirmed_judge" if sv.get("reason") == "judge" else "confirmed_validator")
            if sv.get("verdict") == "SUPPORTED"
            else "advisory"
            if sv.get("verdict") == "PARTIAL"
            else "other"
        )
        ok = chunk_ok(own)
        scope = f"{grp}|{kind}|{route}"
        try:
            outs: dict[str, tuple[str, int | None]] = {}
            vs: dict[str, Any] = {}
            for arm in ("ORIG", "C"):
                v = view(own, rules, arm, [])
                vs[arm] = v
                outs[arm] = final(v, fields, S.validate(v, fields, hint_start=hint), j)
            if ok == "ok":
                cs, ce = int(own["char_start"]), int(own["char_end"])
                for arm in arms_pj:
                    jl = [o - cs for o in proj["joins"][arm] if cs <= o < ce] if proj else []
                    v = view(own, rules, "PJ:" + arm, jl) if jl else vs["ORIG"]
                    vs[arm] = v
                    outs[arm] = (
                        final(v, fields, S.validate(v, fields, hint_start=hint), j)
                        if jl
                        else outs["ORIG"]
                    )
        except Exception as exc:  # counted, never silent
            T["error:" + type(exc).__name__] += 1
            continue
        T[f"records|{scope}|valid={ok}"] += 1
        o0 = outs["ORIG"][0]
        keys: list[tuple[str, float]] = []
        cid = rec.get("claim_id")
        if rf in ("confirmed_validator", "confirmed_judge", "advisory"):
            from km.claims import claimcapture as cc

            keys.append((f"cid:{cid}", (1.0 / kr) if (cid and cc.kept_sampled(cid, kr)) else 1.0))
        elif rf == "dropped":
            qh = hashlib.sha1(
                json.dumps(rec.get("model_quote") or "", ensure_ascii=False).encode()
            ).hexdigest()
            keys.append((f"quote:{own_id}:{qh}", 1.0))
        pops = ["all", "valid"] if ok == "ok" else ["all"]
        for arm, (oa, pos) in outs.items():
            for pp in pops:
                if arm not in ("ORIG", "C") and pp != "valid":
                    continue
                drop_back = rf == "dropped" and o0 == "dropped" and oa == "confirmed_judge"
                adv_val = (
                    rf == "advisory"
                    and o0 in ("advisory", "advisory_unjudged")
                    and oa == "confirmed_validator"
                )
                newly_val = o0 != "confirmed_validator" and oa == "confirmed_validator"
                k = f"{arm}|{pp}|{scope}"
                T[f"{k}|recorded={rf}|orig={o0}|arm={oa}|judge={jc}"] += 1
                W[f"{k}|recorded={rf}|orig={o0}|arm={oa}|judge={jc}"] += w
                if drop_back:
                    T[f"{k}|DROP_BACK"] += 1
                    T[f"{k}|DROP_BACK|lang={row.lang}"] += 1
                    T[f"{k}|DROP_BACK|layout={layout}"] += 1
                    if kind == "text" and route == "native":  # census-v's per-document scope
                        PDv[f"{arm}|{pp}|drop_back"] += 1
                if adv_val:
                    W[f"{k}|ADV_TO_VAL"] += w
                    W[f"{k}|ADV_TO_VAL|judge={jc}"] += w
                    W[f"{k}|ADV_TO_VAL|lang={row.lang}"] += w
                    W[f"{k}|ADV_TO_VAL|layout={layout}"] += w
                    if kind == "text" and route == "native":
                        PDv[f"{arm}|{pp}|adv_to_val"] += w
                # the check's pools (design 6 ARMS) by distinct key
                stratum = None
                if newly_val:
                    stratum = (
                        "V_S" if jc == "SUPPORTED" else "V_U" if jc == "UNSUPPORTED" else "V_other"
                    )
                elif drop_back and jc == "SUPPORTED":
                    stratum = "J"
                elif (
                    arm == "ORIG"
                    and o0 == "confirmed_validator"
                    and kind == "text"
                    and route == "native"
                ):
                    stratum = "K"
                if stratum:
                    for kk, dw in keys:
                        D[f"{arm}|{pp}|{scope}|{stratum}"][kk] = dw
                        D[f"{arm}|{pp}|{scope}|{stratum}|lang={row.lang}"][kk] = dw
                    if stratum != "K" and pos is not None and arm not in ("ORIG", "C"):
                        T[
                            f"{k}|{stratum}|subject_lines={subject_distance(vs[arm], fields, pos)}"
                        ] += 1
    S._units = orig_units
    return out


# ------------------------------------------------------------------------------------------------ verbs
def _pool(procs: int) -> ProcessPoolExecutor:
    return ProcessPoolExecutor(max_workers=max(1, min(8, procs)), initializer=_guard_network)


def cmd_extract(a: argparse.Namespace) -> int:
    rows = read_manifest(Path(a.manifest))
    out = Path(a.out)
    cache = out / "local-only" / "cache"
    tmp = out / "local-only" / "tmp-derived"
    cache.mkdir(parents=True, exist_ok=True)
    tmp.mkdir(parents=True, exist_ok=True)
    todo = [
        r.sha
        for r in rows
        if raw_pdf(r.sha).exists() and not (cache / f"{r.sha}.margin2.json.gz").exists()
    ]
    if a.limit:
        todo = todo[: a.limit]
    t0 = time.time()
    tally: Counter[str] = Counter()
    with _pool(a.procs) as ex:
        for got in ex.map(extract_doc, [(s, str(cache), str(tmp)) for s in todo], chunksize=1):
            tally["docs"] += 1
            tally["pages_native"] += got["pages"]
            tally["pages_ocr"] += got["ocr"]
            if got["error"]:
                tally["error:" + got["error"]] += 1
            print(f"extract {tally['docs']}/{len(todo)} {int(time.time() - t0)}s", flush=True)
    shutil.rmtree(tmp, ignore_errors=True)
    (out / "extract.txt").write_text(
        f"EXTRACT docs_todo={len(todo)} wall_s={int(time.time() - t0)} {json.dumps(dict(sorted(tally.items())))}\n",
        encoding="utf-8",
    )
    print((out / "extract.txt").read_text(encoding="utf-8"))
    return 0


def _weights(path: Path) -> dict[str, dict[str, float]]:
    out = {}
    for ln in jsonl_lines(path.read_text(encoding="utf-8")):
        if "\t" in ln:
            d, js = ln.split("\t", 1)
            out[d] = json.loads(js)
    return out


def cmd_census(a: argparse.Namespace) -> int:
    rows = read_manifest(Path(a.manifest))
    out = Path(a.out)
    proposed = json.loads(Path(a.proposed).read_text(encoding="utf-8")) if a.proposed else None
    cache = out / "local-only" / "cache"
    weights = _weights(Path(a.weights))
    C: Counter[str] = Counter()
    perdoc: list[dict[str, Any]] = []
    joins: list[dict[str, Any]] = []
    t0 = time.time()
    with _pool(a.procs) as ex:
        for k, res in enumerate(
            ex.map(census_doc, [(r, str(cache), proposed) for r in rows], chunksize=1)
        ):
            for key, v in res["C"].items():
                if key == "worst_tokens_per_char_x1e6":
                    C[key] = max(C[key], v)
                else:
                    C[key] += v
            perdoc.append(
                {
                    "doc": res["doc"],
                    "sha": res["sha"],
                    "lang": res["lang"],
                    "layout": res["layout"],
                    **res["PD"],
                }
            )
            joins.append(
                {
                    "doc": res["doc"],
                    "sha": res["sha"],
                    "joins": res["joins"],
                    "invalid": res["invalid"],
                    "layout": res["layout"],
                }
            )
            if k % 20 == 0:
                print(f"census {k + 1}/{len(rows)} {int(time.time() - t0)}s", flush=True)
    lo = out / "local-only"
    lo.mkdir(parents=True, exist_ok=True)
    with open(lo / "joins.jsonl", "w", encoding="utf-8") as fh:
        for j in joins:
            fh.write(json.dumps(j) + "\n")
    with open(lo / "perdoc-ii.tsv", "w", encoding="utf-8") as fh:
        for p in perdoc:
            fh.write(
                p["doc"]
                + "\t"
                + json.dumps(
                    {k: v for k, v in p.items() if k not in ("doc", "sha")}, sort_keys=True
                )
                + "\n"
            )
    # two-part statement per language, weighted by census-v's per-document come-back
    settings = sorted(
        {k.split("|", 1)[0] for k in C if "|" in k and not k.split("|", 1)[0].endswith("_noSS")}
    )
    lines = []
    for wkey in ("drop_to_judge", "adv_to_val"):
        for s in settings:
            acc: dict[str, list[float]] = collections.defaultdict(lambda: [0.0, 0.0, 0.0, 0.0])
            for p in perdoc:
                wd = weights.get(p["doc"], {}).get(wkey, 0.0)
                up = p.get("upper_rule_pairs", 0)
                if not wd or not up:
                    continue
                grp = "zh" if p["lang"] == "zh" else "non-zh"
                for g in (grp, "all"):
                    acc[g][0] += wd
                    acc[g][1] += wd * p.get(f"{s}|joins", 0) / up
                    acc[g][2] += wd * p.get(f"{s}|cont", 0) / up
                    acc[g][3] += wd * (
                        p.get(f"{s}|joins", 0) / p[f"{s}|cont"] if p.get(f"{s}|cont") else 0.0
                    )
            for g, (tw, rj, rc, rn) in sorted(acc.items()):
                lines.append(
                    f"TWO-PART weight={wkey} setting={s} group={g} weight_sum={tw:.0f} "
                    f"pj1_joins/upper_pairs={rj / tw:.3f} same_column_cont/upper_pairs={rc / tw:.3f} pj1_joins/cont={rn / tw:.3f}"
                )
    by_layout: dict[str, Counter[str]] = collections.defaultdict(Counter)
    for p in perdoc:
        for s in settings:
            by_layout[p["layout"]][f"{s}|joins"] += p.get(f"{s}|joins", 0)
            by_layout[p["layout"]][f"{s}|cont"] += p.get(f"{s}|cont", 0)
            by_layout[p["layout"]][f"{s}|cont_nonneighbour"] += p.get(f"{s}|cont_nonneighbour", 0)
            by_layout[p["layout"]][f"{s}|cont_nonneighbour_bno+1"] += p.get(
                f"{s}|cont_nonneighbour_bno+1", 0
            )
        by_layout[p["layout"]]["docs"] += 1
        by_layout[p["layout"]]["upper_rule_pairs"] += p.get("upper_rule_pairs", 0)
        for wkey in ("drop_to_judge", "adv_to_val"):
            by_layout[p["layout"]][f"censusv_{wkey}"] += int(
                weights.get(p["doc"], {}).get(wkey, 0.0)
            )
    # documents with ten or more non-neighbour continuations, by language
    many = Counter(p["lang"] for p in perdoc if p.get("draft|cont_nonneighbour", 0) >= 10)
    with open(out / "census-ii.txt", "w", encoding="utf-8") as fh:
        fh.write(
            f"CENSUS-II rule=pj1 manifest={a.manifest} settings={settings} proposed={json.dumps(proposed, sort_keys=True)} "
            f"wall_s={int(time.time() - t0)} (counts only; reads neither gain nor loss, SENS.11)\n"
        )
        for k in sorted(C):
            fh.write(f"{k}\t{C[k]}\n")
        for ln in lines:
            fh.write(ln + "\n")
        for lay, cc in sorted(by_layout.items()):
            fh.write(f"LAYOUT {lay} {json.dumps(dict(sorted(cc.items())))}\n")
        fh.write(
            f"DOCS_10PLUS_NONNEIGHBOUR_CONT_BY_LANG {json.dumps(dict(sorted(many.items())))}\n"
        )
    print(f"census-ii written: {out / 'census-ii.txt'} ({len(C)} keys)")
    return 0


def cmd_replay(a: argparse.Namespace) -> int:
    rows = read_manifest(Path(a.manifest))
    out = Path(a.out)
    joins = {}
    jp = out / "local-only" / "joins.jsonl"
    for ln in jsonl_lines(jp.read_text(encoding="utf-8")):
        j = json.loads(ln)
        joins[j["doc"]] = j
    T: Counter[str] = Counter()
    W: Counter[str] = Counter()
    D: dict[str, dict[str, float]] = collections.defaultdict(dict)
    perdoc = []
    errors: Counter[str] = Counter()
    t0 = time.time()
    todo = [
        r for r in rows if r.capture
    ]  # the non-Farsi captures and the current Farsi ones (design 5 (v))
    if a.limit:  # a dry run: the first N documents the census projected
        todo = [r for r in todo if (joins.get(r.doc_id) or {}).get("joins")][: a.limit]
    with _pool(a.procs) as ex:
        args = [
            (r, joins.get(r.doc_id), (joins.get(r.doc_id) or {}).get("layout", "none"))
            for r in todo
        ]
        for k, res in enumerate(ex.map(replay_doc, args, chunksize=1)):
            if res["error"]:
                errors[res["error"]] += 1
                continue
            T.update(res["T"])
            W.update(res["W"])
            for key, dd in res["D"].items():
                D[key].update(dd)
            perdoc.append({"doc": res["doc"], "lang": res["lang"], **res["PD"]})
            if k % 20 == 0:
                print(f"replay {k + 1}/{len(todo)} {int(time.time() - t0)}s", flush=True)
    if errors.get("capture_sha_mismatch"):
        print("REFUSED: a capture's sha256 differs from the manifest", file=sys.stderr)
    lo = out / "local-only"
    with open(lo / "perdoc-v.tsv", "w", encoding="utf-8") as fh:
        for p in perdoc:
            fh.write(
                p["doc"]
                + "\t"
                + json.dumps({k: v for k, v in p.items() if k != "doc"}, sort_keys=True)
                + "\n"
            )
    from km.claims import support as S

    rec_errors = sum(v for k, v in T.items() if k.startswith("error:"))
    with open(out / "census-v.txt", "w", encoding="utf-8") as fh:
        fh.write(
            f"CENSUS-V rule=pj1 validator={S.VALIDATOR_VERSION} docs={len(todo)} errors={dict(errors)} "
            f"record_errors={rec_errors} wall_s={int(time.time() - t0)} "
            "(counts only; reads neither gain nor loss, SENS.11; fixed chunks and facts; R2 rewrites at joins not projected)\n"
        )
        for k in sorted(T):
            fh.write(f"T\t{k}\t{T[k]}\n")
        for k in sorted(W):
            fh.write(f"W\t{k}\t{round(W[k], 1)}\n")
        for k in sorted(D):
            fh.write(f"DIST\t{k}\t{len(D[k])}\t{round(sum(D[k].values()), 1)}\n")
    print(f"census-v written: {out / 'census-v.txt'} record_errors={rec_errors}")
    if errors.get("capture_sha_mismatch"):
        return 3
    return 4 if rec_errors else 0


# ------------------------------------------------------------------------------------------------ LANDING (design 5)
def _wired(sha: str, base_cfg: Mapping[str, Any], join: str, tmp_root: str) -> Any:
    """The REAL wired parser (km.ingest.parse.parse_pdf) on one raw PDF under an IN-MEMORY lever override (never a
    km.toml edit). ``[ocr].dpi`` is lowered in the copy: the OCR-route rasters are written to a throwaway directory and
    never read here, and no native page reads the value."""
    import copy
    import uuid

    from km.ingest import parse as P

    cfg = copy.deepcopy(dict(base_cfg))
    cfg["pdf_paragraphs"] = {"join": join}
    cfg.setdefault("ocr", {})["dpi"] = 36
    td = tempfile.mkdtemp(prefix="w16l-", dir=tmp_root)
    try:
        doc = P.DocInfo(
            doc_id=uuid.uuid4(),
            sha256=sha,
            ext="pdf",
            source_type="other",
            meta={},
            filename=f"{sha}.pdf",
        )
        return P.parse_pdf(raw_pdf(sha), doc, Path(td), cfg, lambda: None)
    finally:
        shutil.rmtree(td, ignore_errors=True)


def _rechunk(pts: Sequence[Any], sha: str, cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Census (iv) for one arm: canon -> local labels -> front matter -> the chunker -> Gate B, as the stages compute
    them, from text alone (no model plane, no database)."""
    from km.claims.figure_text import figure_text_spans
    from km.ingest import chunk as CH
    from km.ingest import gates as G
    from km.ingest import langdetect as LD
    from km.ingest.frontmatter import detect_frontmatter_spans
    from km.ingest.normalize import build_canonical
    from km.titles.pick import first_section

    toml = dict(cfg)
    canon, spanmap, figs = build_canonical(list(pts), sha256=sha)
    labels = LD.label_text(canon, toml)
    plangs = [[lb.span[0], lb.span[1], lb.label] for lb in labels.labels]
    fm = detect_frontmatter_spans(list(pts), spanmap, "pdf", labels.language, toml)
    out: dict[str, Any] = {
        "language": labels.language,
        "fm": [canon[a:b].replace("\n", "") for a, b in fm],
    }
    try:
        drafts = CH.chunk_document(
            canon,
            doc_language=labels.language,
            paragraph_langs=plangs,
            figures=figs,
            quoted_spans=[],
            frontmatter_spans=[list(x) for x in fm],
            figure_text_spans=[list(x) for x in figure_text_spans(canon)],
            source_type="other",
            tokenizer=CH._tokenizer_for(toml),
            cfg=toml,
            cap_count=CH.cap_counter_for(toml),
            paragraph_context=labels.paragraph_context,
        )
    except CH.ChunkTooLong:
        out["too_long"] = True
        return out
    tmax = int(toml["chunk"]["target_tokens_max"])
    pages = {p.page for p in pts if p.page >= 1}
    gb = G.gate_b(
        G.content_chunk_count(drafts),
        len(pages) or None,
        toml.get("gates_ingest", {}),
        drafts=drafts,
    )
    lang_chars: Counter[str] = Counter()
    for d in drafts:
        lang_chars[d.language] += d.char_end - d.char_start
    out.update(
        {
            "too_long": False,
            "chunks": len(drafts),
            "content": G.content_chunk_count(drafts),
            "oversized": CH.count_oversized(drafts, tmax),
            "gate_b": bool(gb.passed),
            "lang_chars": dict(lang_chars),
            "heading": first_section([(int(d.seq), d.section_path) for d in drafts]),
        }
    )
    return out


def landing_doc(args: tuple[DocRow, str, str]) -> dict[str, Any]:
    """One document: the wired parser off and on, against the stored page texts (I1), against the harness's own path
    from the extract cache (HARNESS = WIRED, a stop condition), the invariants, and census (iv)'s re-chunk."""
    row, cache_dir, tmp_root = args
    from km.claims import support as S
    from km.ingest import gates as G
    from km.ingest import mdstruct
    from km.ingest import parse as P
    from km.ingest import pdf_paragraphs as pj
    from km.ingest.figure_stage import apply_edits, figure_edits
    from km.ingest.pagetext import normalize_pagetext, read_pagetexts
    from km.ingest.typography import normalize_typography

    C: Counter[str] = Counter()
    res: dict[str, Any] = {
        "doc": row.doc_id,
        "sha": row.sha,
        "C": C,
        "changed": False,
        "error": None,
        "defects": [],
    }

    def defect(name: str, n: int = 1) -> None:
        C["DEFECT_" + name] += n
        res["defects"].append(name)

    base = tomllib.loads((REPO / "km.toml").read_text(encoding="utf-8"))
    try:
        off_pf = _wired(row.sha, base, "off", tmp_root)
        on_pf = _wired(row.sha, base, "adjacent", tmp_root)
    except Exception as exc:  # counted, never silent
        res["error"] = type(exc).__name__
        return res
    C["docs"] += 1
    off_raw = {pt.page: pt.markdown for pt in off_pf.pagetexts}
    on_raw = {pt.page: pt.markdown for pt in on_pf.pagetexts}
    off = {pt.page: normalize_pagetext(pt).markdown for pt in off_pf.pagetexts}
    on = {pt.page: normalize_pagetext(pt).markdown for pt in on_pf.pagetexts}
    if sorted(off) != sorted(on) or list(off_pf.ocr_pages) != list(on_pf.ocr_pages):
        defect("page_routes_differ_off_on")
        return res
    if off_pf.pdf_paragraphs is not None:
        defect("stamp_with_lever_off")
    C["pages_native"] += len(off)
    C["pages_ocr_route"] += len(off_pf.ocr_pages)
    # the harness's own path, from the extract cache (the census's input)
    cp = Path(cache_dir) / f"{row.sha}.margin2.json.gz"
    with gzip.open(cp, "rt", encoding="utf-8") as fh:
        cache = json.load(fh)
    pages = [
        (int(pno), [P.NativePageItem(*it) for it in items], {int(k): b for k, b in blocks.items()})
        for pno, items, blocks in cache["pages"]
    ]
    if [p for p, _i, _b in pages] != sorted(off) or sorted(cache["ocr"]) != sorted(
        off_pf.ocr_pages
    ):
        defect("harness_page_routes_differ")
        return res
    artifact = make_artifact(newly_routed=cache["newly_routed"])
    h_off = artifact({p: "\n\n".join(it.markdown for it in items) for p, items, _b in pages})
    tally = pj.JoinTally()
    r2_by_page: dict[int, int] = {}
    h_on_pre: dict[int, str] = {}
    for p, items, blocks in pages:
        pjn = pj.join_page(items, blocks)
        r2 = sum(
            P.hyphen_wrap_at_join(items[d.upper].markdown, items[d.lower].markdown)
            for d in pjn.decisions
            if d.joined
        )
        tally.add(pjn, r2)
        r2_by_page[p] = r2
        h_on_pre[p] = pjn.markdown
    h_on = artifact(h_on_pre)
    expected_stamp = tally.stamp() if tally.pages else None
    if on_pf.pdf_paragraphs == expected_stamp:
        C["stamp_equal_docs"] += 1
    else:
        defect("stamp_differs_from_harness")
    C["joins_wired"] += int((on_pf.pdf_paragraphs or {}).get("joined", 0))
    stored = {
        p: json.loads(
            (DERIVED / "pagetext" / row.sha / f"{p:04d}.json").read_text(encoding="utf-8")
        )
        if (DERIVED / "pagetext" / row.sha / f"{p:04d}.json").exists()
        else None
        for p in off
    }
    valid: dict[int, str] = {}
    for p in sorted(off):
        # the seam and HARNESS = WIRED, page by page
        C["seam_equal_pages" if off[p] == h_off[p] else "DEFECT_seam_differs_pages"] += 1
        if on[p] == h_on[p]:
            C["harness_eq_wired_pages"] += 1
        else:
            defect("harness_ne_wired_pages")
        res["changed"] = res["changed"] or on[p] != off[p]
        C["pages_changed" if on[p] != off[p] else "pages_unchanged"] += 1
        # I1: the lever-off text against the stored page text
        v, _edits = page_validity(off[p], stored[p])
        C["I1:" + v] += 1
        if v in ("exact", "figure_text"):
            valid[p] = v
        # I2 / I3: only line breaks move, except R2's rewrite at a joined break
        if off[p].replace("\n", "") != on[p].replace("\n", ""):
            if r2_by_page[p]:
                C["pages_r2_rewrite_at_join"] += 1
            else:
                defect("I2_text_beyond_breaks_pages")
        if re.findall(r"\d+", off[p]) != re.findall(r"\d+", on[p]):
            defect("digit_runs_pages")
        # structure invariant: the non-paragraph blocks and the support view's table rows
        so = [
            (b.kind, off[p][b.start : b.end])
            for b in mdstruct.scan_markdown(off[p])
            if b.kind != "para"
        ]
        sn = [
            (b.kind, on[p][b.start : b.end])
            for b in mdstruct.scan_markdown(on[p])
            if b.kind != "para"
        ]
        if so != sn:
            defect("structure_blocks_pages")
        to = [off[p][u.s : u.e] for u in S.build_view(off[p], "").units if u.kind == "table_row"]
        tn = [on[p][u.s : u.e] for u in S.build_view(on[p], "").units if u.kind == "table_row"]
        if to != tn:
            defect("table_rows_pages")
        # typography: the write-time pass must not move text the join made
        if normalize_typography(off_raw[p]) != off_raw[p]:
            C["typography_nonidentity_off_pages"] += 1
        elif normalize_typography(on_raw[p]) != on_raw[p]:
            defect("typography_created_by_join_pages")
    # Gate A on the native pages, off and on
    ga = {
        arm: sorted(
            (o.code or "", bool(o.passed))
            for o in G.gate_a(
                [normalize_pagetext(pt).model_dump(mode="json") for pt in pf.pagetexts],
                base.get("gates_ingest", {}),
            )
        )
        for arm, pf in (("off", off_pf), ("on", on_pf))
    }
    C["gate_a_same" if ga["off"] == ga["on"] else "gate_a_crossing_docs"] += 1
    if not res["changed"]:
        C["docs_unchanged"] += 1
        return res
    C["docs_changed"] += 1
    # census (iv): the stored canon pages, the valid native pages replaced by the joined text (figure edits re-applied)
    stored_pts = read_pagetexts(DERIVED, row.sha)
    on_pts = []
    for pt in stored_pts:
        if pt.page in valid:
            md = on[pt.page]
            if valid[pt.page] == "figure_text":
                md = apply_edits(md, figure_edits(md, figure_texts(stored[pt.page] or {})))
            on_pts.append(pt.model_copy(update={"markdown": md}))
        else:
            on_pts.append(pt)
    C["iv_pages_replaced"] += len(valid)
    C["iv_pages_kept_stored"] += len(stored_pts) - len(valid)
    arms = {"off": _rechunk(stored_pts, row.sha, base), "on": _rechunk(on_pts, row.sha, base)}
    for arm, r in arms.items():
        C[f"iv_{arm}_chunk_too_long"] += int(bool(r.get("too_long")))
        if not r.get("too_long"):
            C[f"iv_{arm}_chunks"] += r["chunks"]
            C[f"iv_{arm}_content_chunks"] += r["content"]
            C[f"iv_{arm}_oversized"] += r["oversized"]
            C[f"iv_{arm}_gate_b_fail"] += int(not r["gate_b"])
    if arms["on"].get("too_long") and not arms["off"].get("too_long"):
        defect("iv_new_chunk_too_long")
    if not arms["on"].get("too_long") and not arms["off"].get("too_long"):
        a, b = arms["off"], arms["on"]
        if a["gate_b"] != b["gate_b"]:
            C["iv_gate_b_crossing_docs"] += 1
            C[f"iv_gate_b_crossing:{'pass_to_fail' if a['gate_b'] else 'fail_to_pass'}"] += 1
        if b["oversized"] > a["oversized"]:
            C["iv_oversized_rise_docs"] += 1
        C[
            "iv_doc_language_moved" if a["language"] != b["language"] else "iv_doc_language_same"
        ] += 1
        moved = sum(
            abs(a["lang_chars"].get(k, 0) - b["lang_chars"].get(k, 0))
            for k in set(a["lang_chars"]) | set(b["lang_chars"])
        )
        C["iv_chunk_language_chars_moved"] += moved // 2
        C["iv_chunk_language_chars_total"] += sum(a["lang_chars"].values())
        C["iv_chunk_language_moved_docs"] += int(moved > 0)
        C["iv_frontmatter_same" if a["fm"] == b["fm"] else "iv_frontmatter_moved_docs"] += 1
        C[
            "iv_heading_rung_same"
            if a["heading"] == b["heading"]
            else "iv_heading_rung_changed_docs"
        ] += 1
        if (
            a["heading"] != b["heading"]
            and (a["heading"] or (None, None))[1] == (b["heading"] or (None, None))[1]
        ):
            C["iv_heading_rung_seq_only_changed"] += 1
    return res


def cmd_landing(a: argparse.Namespace) -> int:
    rows = read_manifest(Path(a.manifest))
    out = Path(a.out)
    cache = out / "local-only" / "cache"
    tmp = out / "local-only" / "tmp-derived"
    tmp.mkdir(parents=True, exist_ok=True)
    if a.limit:
        rows = rows[: a.limit]
    C: Counter[str] = Counter()
    errors: Counter[str] = Counter()
    defect_docs: list[str] = []
    changed: list[str] = []
    t0 = time.time()
    with _pool(a.procs) as ex:
        for k, res in enumerate(
            ex.map(landing_doc, [(r, str(cache), str(tmp)) for r in rows], chunksize=1)
        ):
            if res["error"]:
                errors[res["error"]] += 1
                continue
            C.update(res["C"])
            if res["defects"]:
                defect_docs.append(res["doc"])
            if res["changed"]:
                changed.append(res["doc"])
            if k % 20 == 0:
                print(f"landing {k + 1}/{len(rows)} {int(time.time() - t0)}s", flush=True)
    shutil.rmtree(tmp, ignore_errors=True)
    lo = out / "local-only"
    (lo / "changed-docs.txt").write_text(
        "".join(d + "\n" for d in sorted(changed)), encoding="utf-8"
    )
    (lo / "defect-docs.txt").write_text(
        "".join(d + "\n" for d in sorted(defect_docs)), encoding="utf-8"
    )
    defects = sum(v for k, v in C.items() if k.startswith("DEFECT_"))
    verdict = (
        "HARNESS=WIRED"
        if not C.get("DEFECT_harness_ne_wired_pages")
        and not C.get("DEFECT_stamp_differs_from_harness")
        else "HARNESS!=WIRED"
    )
    with open(out / "census-landing.txt", "w", encoding="utf-8") as fh:
        fh.write(
            f"CENSUS-LANDING rule=pj1 verdict={verdict} defects={defects} docs={len(rows)} errors={dict(errors)} "
            f"defect_docs={len(defect_docs)} wall_s={int(time.time() - t0)} "
            "(counts only; reads neither gain nor loss, SENS.11; the wired parser off / adjacent by an in-memory lever)\n"
        )
        for k in sorted(C):
            fh.write(f"{k}\t{C[k]}\n")
    print(f"census-landing written: verdict={verdict} defects={defects} errors={dict(errors)}")
    if errors or verdict != "HARNESS=WIRED":
        return 5
    return 6 if defects else 0


_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_SHA_RE = re.compile(r"\b[0-9a-f]{64}\b")


def cmd_packs(a: argparse.Namespace) -> int:
    """Census (vi): pack exposure, FILES ONLY. For every pack directory under eval/packs, the text files' records (a
    JSONL line, or a whole JSON / TSV file) that name a PDF the landing census changed, by document id or raw sha256;
    records that carry only other ids (a chunk id needs the store to resolve) are counted as unresolved. Counts only."""
    rows = read_manifest(Path(a.manifest))
    out = Path(a.out)
    changed_ids = set((out / "local-only" / "changed-docs.txt").read_text(encoding="utf-8").split())
    sha_of = {r.doc_id: r.sha for r in rows}
    changed_sha = {sha_of[d] for d in changed_ids if d in sha_of}
    pdf_ids = set(sha_of)
    pdf_sha = set(sha_of.values())
    C: Counter[str] = Counter()
    for pack in sorted(p for p in (REPO / "eval" / "packs").iterdir() if p.is_dir()):
        for f in sorted(pack.rglob("*")):
            if not f.is_file() or f.suffix not in (".jsonl", ".json", ".tsv", ".csv", ".txt"):
                continue
            try:
                text = f.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                C[f"{pack.name}|unreadable_files"] += 1
                continue
            records = list(jsonl_lines(text)) if f.suffix == ".jsonl" else [text]
            for rec in records:
                ids = set(_UUID_RE.findall(rec))
                shas = set(_SHA_RE.findall(rec))
                C[f"{pack.name}|records"] += 1
                if ids & changed_ids or shas & changed_sha:
                    C[f"{pack.name}|records_on_changed_pdfs"] += 1
                elif ids & pdf_ids or shas & pdf_sha:
                    C[f"{pack.name}|records_on_unchanged_pdfs"] += 1
                elif ids:
                    C[f"{pack.name}|records_ids_unresolved_without_store"] += 1
    with open(out / "census-packs.txt", "w", encoding="utf-8") as fh:
        fh.write(
            f"CENSUS-PACKS rule=pj1 changed_pdfs={len(changed_ids)} (files only; counts only; a record with only "
            "chunk ids is unresolved without the store, which this run does not read)\n"
        )
        for k in sorted(C):
            fh.write(f"{k}\t{C[k]}\n")
    print(f"census-packs written: {out / 'census-packs.txt'}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="verb", required=True)
    for verb in ("extract", "census", "replay", "landing", "packs"):
        p = sub.add_parser(verb)
        p.add_argument("--manifest", required=True)
        p.add_argument("--out", required=True)
        p.add_argument("--procs", type=int, default=int(os.environ.get("KM_SIM_PROCS", "6")))
        if verb in ("extract", "replay", "landing"):
            p.add_argument("--limit", type=int, default=0)
        if verb == "census":
            p.add_argument("--weights", required=True)
            p.add_argument("--proposed", default="")
    a = ap.parse_args(argv)
    a.out = str(Path(a.out).resolve())
    a.manifest = str(Path(a.manifest).resolve())
    _guard_network()
    return {
        "extract": cmd_extract,
        "census": cmd_census,
        "replay": cmd_replay,
        "landing": cmd_landing,
        "packs": cmd_packs,
    }[a.verb](a)


if __name__ == "__main__":
    raise SystemExit(main())
