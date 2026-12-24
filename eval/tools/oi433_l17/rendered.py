"""OI-433 L17 kit — the RENDERED stratum's page list (owner direction R-142-173; controller decision D-201 option B;
supply census eval/reports/session-142/w9close/l17/L17-SUPPLY-CENSUS.txt in the s142c worktree).

    python eval/tools/oi433_l17/rendered.py --run-root <dir> --candidates <census born-digital-mb-candidates.jsonl>
        --universe <census universe.jsonl> [--seed 20261117] [--cap-per-doc 3] [--target 80] [--work <scratch dir>]

The THIRD page list: born-digital pages already on disk (the census's EXACT-KEY files — html / docx / xlsx / pptx not in
the store; PDF is NOT used, its detector is geometric), each converted LOCALLY to PDF by LibreOffice through THE
launcher ``km.common.soffice.run_convert`` (D-207 MAJOR-A, INV.06: an empty network namespace and a fresh profile —
LibreOffice fetches addresses a document names; ``ConverterUnavailable`` refuses the build, exit 2) and rendered to a
PNG at the dots route's input size (``km.common.mupdf.page_pixmap`` at km.toml ``[ocr].dpi``, read as parse reads it,
+ ``km.ingest.figures.png_safe_pixmap``: exactly the render parse writes for a scanned page). No model call, no
network. Work-dir PDFs are keyed by the file's sha256 and never reused across builds. PNGs under ``<run root>/local-only/rendered/pages/<sha256>/<NNNN>.png`` (LANE.09), the list at
``<run root>/local-only/rendered/rendered.tsv``; ``<run root>/rendered-counts.json`` holds COUNTS ONLY + the list's
sha256, a sha256 over the PNGs and the two census files' sha256 (registered like the population and widening lists).
The remote references the source files name are counted by kind (:func:`remote_references`; parse only, nothing
fetched); the per-file listing stays under local-only.

PAGE SELECTION from the source structure; the table key stays the emission (D-207 MINOR-3): the SOURCE's row spans
(html rowspan, data tables only; docx vMerge restart; xlsx merged ranges spanning rows; pptx rowSpan; merged-body = the
span starts below the table's first row and, docx, not in a tblHeader row; html, not in <thead>) only CHOOSE the pages;
every captured table is IN / MERGED-BODY by its dots emission (replay's key), as on a scanned page. A source table is LOCATED on the
PDF page holding its row-spanned cell text and >= 60% of its distinct cell texts (its best page only); a page is a
candidate when it holds >= 1 located merged-body table and no embedded image (a figure sends a page off the dots route).

THE ORDER (seeded, outcome-blind — nothing about dots or the rating is read): per language (R-142-167: every language,
no subset), candidates ordered by sha256(seed:sha256:page); languages taken round-robin (sorted), at most
``cap_per_doc`` pages per document, until ``target`` pages. Counts per language and per format are printed.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from km.common import soffice
from km.common.jsonl import jsonl_lines

EXACT_KEY = (".html", ".htm", ".docx", ".xlsx", ".pptx")
CONVERT_TIMEOUT_S = 180
CONVERTER = "km.common.soffice.run_convert (empty network namespace)"
LOCATE_SHARE = 0.6
DEFAULT_SEED = 20261117
DEFAULT_CAP = 3
DEFAULT_TARGET = 80


def _sha_text(t: str) -> str:
    return hashlib.sha256(t.encode("utf-8")).hexdigest()


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def route_dpi() -> int:
    """D-207 MINOR-2: the dots route's render dpi, read from km.toml exactly as parse reads it (``[ocr].dpi``, 200)."""
    from km.common.config import load_config

    return int(load_config().toml.get("ocr", {}).get("dpi", 200))


def png_tree_sha256(pages: Path) -> str:
    """D-207 MINOR-7: ONE sha256 over every PNG of the list — ``<relative path>\t<sha256>`` lines, sorted."""
    lines = [
        f"{f.relative_to(pages).as_posix()}\t{_sha_bytes(f.read_bytes())}"
        for f in sorted(pages.rglob("*.png"))
    ]
    return _sha_text("\n".join(lines) + "\n")


_URL = re.compile(r"^\s*(?:https?:)?//", re.I)
_CSS_URL = re.compile(r"(?:@import\s+(?:url\()?|url\()\s*['\"]?\s*((?:https?:)?//[^'\")\s]+)", re.I)


_FETCHED_TAGS = ("img", "script", "iframe", "object", "embed", "video", "audio", "source")
#: The kind labels are a CLOSED list (LANE.09: a label never carries a document's own string).
_HINT_RELS = ("dns-prefetch", "preconnect", "prefetch", "preload", "modulepreload", "prerender")
_OOXML_KINDS = (
    "externalLinkPath",
    "oleObject",
    "image",
    "attachedTemplate",
    "frame",
    "audio",
    "video",
    "package",
    "subDocument",
)


_NOT_A_FETCH = ("html base", "html link resource hint", "html link other rel", "html other element")


def fetchable(kind: str) -> bool:
    """A kind a converter may LOAD over the network when it renders (anchors, hyperlinks, <base> itself, resource hints
    and other link rels are not loads; an OOXML external counts only with an http(s) / ftp target)."""
    if "(not fetched)" in kind or kind in _NOT_A_FETCH:
        return False
    if kind.startswith("ooxml external"):
        return kind.endswith("(http)")
    return True


def _link_kind(rel: str) -> str:
    rels = rel.lower().split()
    if "stylesheet" in rels:
        return "html stylesheet"
    if "icon" in rels:
        return "html link icon"
    if any(r in _HINT_RELS for r in rels):
        return "html link resource hint"
    return "html link other rel"


def remote_references(path: Path) -> collections.Counter[str]:
    """D-207 MAJOR-A: the REMOTE addresses a source file names, counted by kind — PARSE ONLY, nothing is fetched. html:
    img / stylesheet / script / iframe / object / embed / video / audio / source / css url() and @import (the kinds a
    renderer may fetch); a RELATIVE one of those kinds counted apart when a remote <base href> makes it remote; anchors
    apart (not fetched); other <link> rels by name. OOXML: every relationship with TargetMode="External" by its type and
    its target's scheme (http / file / path; hyperlinks apart: not fetched), xlsx data connections, WEBSERVICE
    formulas."""
    out: collections.Counter[str] = collections.Counter()
    suf = path.suffix.lower()
    if suf in (".html", ".htm"):
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(path.read_bytes().decode("utf-8", "replace"), "html.parser")
        base = any(
            isinstance(b.get("href"), str) and _URL.match(str(b.get("href")))
            for b in soup.find_all("base")
        )
        for el in soup.find_all(True):
            name = el.name
            for attr in ("src", "href", "data", "poster", "background"):
                v = el.get(attr)
                if not isinstance(v, str) or not v.strip():
                    continue
                rel = " ".join(el.get("rel") or []) if name == "link" else ""
                if not _URL.match(v):
                    fetchable = name in _FETCHED_TAGS or "stylesheet" in rel
                    if base and fetchable and not v.strip().lower().startswith(("data:", "#")):
                        tag = "stylesheet" if rel else name
                        out[f"html {tag} (relative, remote via <base>)"] += 1
                    continue
                if name == "a":
                    out["html anchor (not fetched)"] += 1
                elif name == "link":
                    out[_link_kind(rel)] += 1
                elif name == "base":
                    out["html base"] += 1
                elif name in _FETCHED_TAGS:
                    out[f"html {name}"] += 1
                else:
                    out["html other element"] += 1
        for st in [*soup.find_all("style"), *soup.find_all(style=True)]:
            css = st.get_text() if st.name == "style" else str(st.get("style"))
            out["html css url/@import"] += len(_CSS_URL.findall(css))
    elif suf in (".docx", ".xlsx", ".pptx"):
        with zipfile.ZipFile(path) as z:
            for n in z.namelist():
                if n.endswith(".rels"):
                    xml = z.read(n).decode("utf-8", "replace")
                    for m in re.finditer(r"<Relationship\b[^>]*>", xml):
                        tag = m.group(0)
                        if 'TargetMode="External"' not in tag:
                            continue
                        typ = re.search(r'Type="([^"]*)"', tag)
                        kind = typ.group(1).rsplit("/", 1)[-1] if typ else ""
                        kind = kind if kind in _OOXML_KINDS or kind == "hyperlink" else "other"
                        if kind == "hyperlink":
                            out["ooxml external hyperlink (not fetched)"] += 1
                            continue
                        tgt = re.search(r'Target="([^"]*)"', tag)
                        t = (tgt.group(1) if tgt else "").strip().lower()
                        scheme = (
                            "http"
                            if t.startswith(("http://", "https://", "ftp://"))
                            else "file"
                            if t.startswith(("file:", "\\\\"))
                            else "path"
                        )
                        out[f"ooxml external {kind} ({scheme})"] += 1
                elif n == "xl/connections.xml":
                    out["xlsx data connection"] += 1
                elif n.startswith("xl/worksheets/") and n.endswith(".xml"):
                    out["xlsx WEBSERVICE formula"] += len(
                        re.findall(r"WEBSERVICE\(", z.read(n).decode("utf-8", "replace"), re.I)
                    )
    return +out


def _norm(t: str) -> str:
    """Match form: NFKC (Arabic presentation forms -> base letters) with EVERY whitespace removed (CJK text extracted
    with inserted spaces, wrapped cells)."""
    import unicodedata

    return "".join(unicodedata.normalize("NFKC", str(t)).split())


def _texts(xs: list[str]) -> list[str]:
    return sorted({c for c in (_norm(x) for x in xs) if len(c) >= 2})[:200]


def _unit(mb: bool, spanned: str, row_texts: list[str]) -> dict[str, Any]:
    """One row-spanned group: its spanned cell text and the texts of the rows it covers (the region dots must read)."""
    return {"mb": mb, "spanned": _norm(spanned), "texts": _texts([spanned, *row_texts])}


def _table(
    in_: bool, mb: bool, spanned: list[str], cells: list[str], units: list[dict] | None = None
) -> dict[str, Any]:
    return {
        "in": in_,
        "mb": mb,
        "spanned": [s for s in (_norm(x) for x in spanned) if s],
        "cells": _texts(cells),
        "units": units or [],
    }


def html_source_tables(text: str) -> list[dict[str, Any]]:
    from bs4 import BeautifulSoup
    from oi433_l17.replay import merged_body

    from km.evalx.ocr_normalize import _cell_rowspan, html_table_has_rowspan

    out = []
    for t in BeautifulSoup(text, "html.parser").find_all("table"):
        trs = t.find_all("tr")
        width = max((len(tr.find_all(["td", "th"], recursive=False)) for tr in trs), default=0)
        if t.find("table") is not None or len(trs) < 3 or width < 2:
            continue
        h = str(t)
        if not html_table_has_rowspan(h):
            continue
        rows = [[c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])] for tr in trs]
        units = []
        for i, tr in enumerate(trs):
            head = i == 0 or tr.find_parent("thead") is not None
            for c in tr.find_all(["td", "th"]):
                rs = _cell_rowspan(c)
                if rs > 1:
                    cov = [x for r in rows[i : i + rs] for x in r]
                    units.append(_unit(not head, c.get_text(" ", strip=True), cov))
        cells = t.find_all(["td", "th"])
        out.append(
            _table(
                True,
                merged_body(h),
                [c.get_text(" ", strip=True) for c in cells if _cell_rowspan(c) > 1],
                [c.get_text(" ", strip=True) for c in cells],
                units,
            )
        )
    return out


def docx_source_tables(data: bytes) -> list[dict[str, Any]]:
    import io

    from lxml import etree

    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    x = etree.fromstring(zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml"))
    out = []
    for tbl in x.iter(w + "tbl"):
        trs = tbl.findall(w + "tr")
        if tbl.find(".//" + w + "tbl") is not None or len(trs) < 3:
            continue
        rows = [
            ["".join(t.text or "" for t in tc.iter(w + "t")) for tc in tr.findall(w + "tc")]
            for tr in trs
        ]
        in_ = mb = False
        spanned: list[str] = []
        units = []
        for i, tr in enumerate(trs):
            hdr = tr.find(w + "trPr/" + w + "tblHeader") is not None
            for j, tc in enumerate(tr.findall(w + "tc")):
                vm = tc.find(w + "tcPr/" + w + "vMerge")
                if vm is not None and vm.get(w + "val") == "restart":
                    in_ = True
                    body = i >= 1 and not hdr
                    mb |= body
                    spanned.append(rows[i][j])
                    end = (
                        i + 1
                    )  # the vMerge continues while the next rows carry a non-restart vMerge
                    while end < len(trs) and any(
                        (v := c.find(w + "tcPr/" + w + "vMerge")) is not None
                        and v.get(w + "val") != "restart"
                        for c in trs[end].findall(w + "tc")
                    ):
                        end += 1
                    units.append(_unit(body, rows[i][j], [c for r in rows[i:end] for c in r]))
        if in_:
            out.append(_table(True, mb, spanned, [c for r in rows for c in r], units))
    return out


def xlsx_source_tables(path: Path) -> list[dict[str, Any]]:
    import warnings

    import openpyxl

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        wb = openpyxl.load_workbook(path, data_only=True)
    out = []
    for ws in wb.worksheets:
        if ws.max_row < 3:
            continue
        v = [m for m in ws.merged_cells.ranges if m.max_row > m.min_row]
        if not v:
            continue

        def row_texts(r0: int, r1: int, ws: Any = ws) -> list[str]:
            # string cells only: a number's printed form (format codes, rounding) is not its stored value
            return [
                str(c.value)
                for row in ws.iter_rows(min_row=r0, max_row=r1)
                for c in row
                if isinstance(c.value, str)
            ]

        units = [
            _unit(
                m.min_row > ws.min_row,
                str(ws.cell(m.min_row, m.min_col).value or ""),
                row_texts(m.min_row, m.max_row),
            )
            for m in v[:50]
        ]
        spanned = [str(ws.cell(m.min_row, m.min_col).value or "") for m in v]
        out.append(
            _table(
                True,
                any(m.min_row > ws.min_row for m in v),
                spanned,
                row_texts(1, ws.max_row),
                units,
            )
        )
    return out


def pptx_source_tables(data: bytes) -> list[dict[str, Any]]:
    import io

    from lxml import etree

    a = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    z = zipfile.ZipFile(io.BytesIO(data))
    out = []
    for n in sorted(z.namelist()):
        if not (n.startswith("ppt/slides/slide") and n.endswith(".xml")):
            continue
        for tbl in etree.fromstring(z.read(n)).iter(a + "tbl"):
            trs = tbl.findall(a + "tr")
            if len(trs) < 3:
                continue
            rows = [
                ["".join(t.text or "" for t in tc.iter(a + "t")) for tc in tr.findall(a + "tc")]
                for tr in trs
            ]
            in_ = mb = False
            spanned: list[str] = []
            units = []
            for i, tr in enumerate(trs):
                for j, tc in enumerate(tr.findall(a + "tc")):
                    rs = int(tc.get("rowSpan", "1") or 1)
                    if rs > 1:
                        in_ = True
                        mb |= i >= 1
                        spanned.append(rows[i][j])
                        units.append(
                            _unit(i >= 1, rows[i][j], [c for r in rows[i : i + rs] for c in r])
                        )
            if in_:
                out.append(_table(True, mb, spanned, [c for r in rows for c in r], units))
    return out


def source_tables(path: Path) -> list[dict[str, Any]]:
    """The row-spanned tables of one source file, by its OWN structure (the key of a rendered page)."""
    ext = path.suffix.lower()
    if ext in (".html", ".htm"):
        return html_source_tables(path.read_text(encoding="utf-8", errors="replace"))
    if ext == ".docx":
        return docx_source_tables(path.read_bytes())
    if ext == ".xlsx":
        return xlsx_source_tables(path)
    if ext == ".pptx":
        return pptx_source_tables(path.read_bytes())
    raise ValueError(f"not an exact-key format: {ext}")


def _hit(c: str, text: str) -> bool:
    return c in text or c[::-1] in text  # an RTL run may be extracted in visual order


def locate(tables: list[dict[str, Any]], page_texts: dict[int, str]) -> dict[int, list[int]]:
    """page -> the source tables located on it. A table is located by its row-spanned GROUPS (``units``: the spanned
    cell and the rows it covers; a table without units is one unit of all its cells): a unit sits on the page holding
    its spanned text and >= LOCATE_SHARE of its texts; a table goes to the page holding most of its located MERGED-BODY
    units (else its other units), once."""
    norm = {p: _norm(t) for p, t in page_texts.items()}
    out: dict[int, list[int]] = {}
    for i, t in enumerate(tables):
        units = t.get("units") or [
            {"mb": t["mb"], "spanned": s, "texts": t["cells"]} for s in t["spanned"][:1]
        ]
        score: collections.Counter[int] = collections.Counter()
        for u in units:
            if not u["spanned"]:
                continue
            best: tuple[float, int] | None = None
            for p, text in sorted(norm.items()):
                if not _hit(u["spanned"], text):
                    continue
                share = sum(1 for c in u["texts"] if _hit(c, text)) / max(1, len(u["texts"]))
                if share >= LOCATE_SHARE and (best is None or share > best[0]):
                    best = (share, p)
            if best is not None:
                score[best[1]] += 2 if u["mb"] else 1
        if score:
            page = sorted(score.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
            out.setdefault(page, []).append(i)
    return out


def select(
    cands: list[dict[str, Any]], *, seed: int, cap_per_doc: int, target: int
) -> list[dict[str, Any]]:
    """The seeded, outcome-blind order: per language by sha256(seed:sha:page), languages round-robin, a cap per document."""
    by_lang: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for c in cands:
        by_lang[str(c["lang"])].append(c)
    for v in by_lang.values():
        v.sort(key=lambda c: _sha_text(f"{seed}:{c['sha256']}:{c['page']}"))
    out: list[dict[str, Any]] = []
    per_doc: collections.Counter[str] = collections.Counter()
    idx = dict.fromkeys(by_lang, 0)
    while len(out) < target:
        moved = False
        for lang in sorted(by_lang):
            q = by_lang[lang]
            while idx[lang] < len(q) and per_doc[q[idx[lang]]["sha256"]] >= cap_per_doc:
                idx[lang] += 1
            if idx[lang] < len(q) and len(out) < target:
                c = q[idx[lang]]
                idx[lang] += 1
                per_doc[c["sha256"]] += 1
                out.append(c)
                moved = True
        if not moved:
            break
    return out


def to_pdf(src: Path, sha256: str, work: Path) -> Path | None:
    """One conversion through THE launcher (D-207 MAJOR-A): ``km.common.soffice.run_convert(src, "pdf", outdir)`` — an
    empty network namespace, a fresh profile. The output dir is keyed by the file's sha256 and emptied first (a PDF is
    never reused, so nothing converted outside the namespace can enter the list). None on a document failure (a
    non-zero exit, a timeout, no PDF: counted); ``ConverterUnavailable`` (a HOST fault) propagates and refuses the
    build."""
    out = work / "pdf" / sha256
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    try:
        proc = soffice.run_convert(src, "pdf", out, timeout_s=CONVERT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return None
    if proc.returncode != 0:
        return None
    pdfs = sorted(out.glob("*.pdf"))
    return pdfs[0] if pdfs else None


def build(
    run_root: Path,
    files: list[dict[str, Any]],
    *,
    seed: int = DEFAULT_SEED,
    cap_per_doc: int = DEFAULT_CAP,
    target: int = DEFAULT_TARGET,
    work: Path | None = None,
    census: dict[str, Path] | None = None,
) -> dict[str, Any]:
    """``files``: {sha256, path, lang, format}. Converts, locates, selects, renders; writes the list + counts.
    ``census``: the census files read (their sha256 registered). Raises ``soffice.ConverterUnavailable`` (no list)."""
    import fitz

    from km.common.mupdf import page_pixmap
    from km.ingest.figures import png_safe_pixmap

    tmp = None
    if work is None:
        tmp = tempfile.TemporaryDirectory(prefix="l17-rendered-")
        work = Path(tmp.name)
    lo = run_root / "local-only" / "rendered"
    if lo.exists():
        shutil.rmtree(lo)
    (run_root / "rendered-counts.json").unlink(
        missing_ok=True
    )  # a refused build leaves no stale registration
    lo.mkdir(parents=True)
    dpi = route_dpi()
    fails: collections.Counter[str] = collections.Counter()
    remote: collections.Counter[str] = collections.Counter()
    remote_files: collections.Counter[str] = collections.Counter()
    remote_listing: list[str] = []
    cands: list[dict[str, Any]] = []
    pdf_of: dict[str, Path] = {}
    for f in sorted(files, key=lambda x: x["sha256"]):
        src = Path(f["path"])
        try:
            refs = remote_references(src)
        except Exception:  # noqa: BLE001 - counted; the source parse below decides the file's fate
            refs = collections.Counter({"unreadable for the reference scan": 1})
        remote.update(refs)
        if any(fetchable(k) for k in refs):
            remote_files[f["format"]] += 1
        if refs:
            remote_listing.append(
                json.dumps(
                    {"sha256": f["sha256"], "format": f["format"], "kinds": dict(refs)},
                    sort_keys=True,
                )
            )
        try:
            tables = source_tables(src)
        except Exception:  # noqa: BLE001 - an unparseable source is counted, never fatal
            fails["source_unparseable"] += 1
            continue
        if not any(t["mb"] for t in tables):
            fails["no_merged_body_table"] += 1
            continue
        pdf = to_pdf(src, f["sha256"], work)
        if pdf is None:
            fails["convert_failed"] += 1
            continue
        pdf_of[f["sha256"]] = pdf
        with fitz.open(pdf) as d:
            texts = {i + 1: d[i].get_text() for i in range(d.page_count)}
            images = {i + 1: bool(d[i].get_images()) for i in range(d.page_count)}
        located = locate(tables, texts)
        if not located:
            fails["not_located"] += 1
        for page, idx in sorted(located.items()):
            mb = sum(1 for i in idx if tables[i]["mb"])
            if not mb:
                continue
            if images[page]:
                fails["page_with_image"] += 1
                continue
            cands.append(
                {
                    "sha256": f["sha256"],
                    "page": page,
                    "lang": f.get("lang") or "und",
                    "format": f["format"],
                    "source_in": len(idx),
                    "source_mb": mb,
                }
            )
    chosen = select(cands, seed=seed, cap_per_doc=cap_per_doc, target=target)
    rows = ["sha256\tpage\tlang\tformat\tsource_in\tsource_mb"]
    for c in chosen:
        with fitz.open(pdf_of[c["sha256"]]) as d:
            png = png_safe_pixmap(page_pixmap(d[c["page"] - 1], dpi=dpi)).tobytes("png")
        dest = lo / "pages" / c["sha256"] / f"{c['page']:04d}.png"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(png)
        rows.append(
            f"{c['sha256']}\t{c['page']}\t{c['lang']}\t{c['format']}\t{c['source_in']}\t{c['source_mb']}"
        )
    tsv = "\n".join(rows) + "\n"
    (lo / "rendered.tsv").write_text(tsv, encoding="utf-8")
    (lo / "remote-references.jsonl").write_text(
        "".join(x + "\n" for x in remote_listing), encoding="utf-8"
    )
    chosen_shas = {c["sha256"] for c in chosen}
    out = {
        "instrument": "oi433_l17.rendered",
        "converter": CONVERTER,
        "seed": seed,
        "cap_per_doc": cap_per_doc,
        "target": target,
        "dpi": dpi,
        "census_sha256": {
            k: _sha_bytes(Path(v).read_bytes()) for k, v in sorted((census or {}).items())
        },
        "pages_png_sha256": png_tree_sha256(lo / "pages"),
        "remote_references": {
            "by_kind": dict(sorted(remote.items())),
            "fetchable_files_by_format": dict(sorted(remote_files.items())),
            "fetchable_files": sum(remote_files.values()),
            "selected_fetchable_files_by_format": dict(
                sorted(
                    collections.Counter(
                        r["format"]
                        for r in map(json.loads, remote_listing)
                        if r["sha256"] in chosen_shas and any(fetchable(k) for k in r["kinds"])
                    ).items()
                )
            ),
        },
        "files": len(files),
        "candidate_pages": len(cands),
        "pages": len(chosen),
        "documents": len({c["sha256"] for c in chosen}),
        "source_merged_body_tables": sum(c["source_mb"] for c in chosen),
        "source_in_tables": sum(c["source_in"] for c in chosen),
        "per_language": dict(sorted(collections.Counter(c["lang"] for c in chosen).items())),
        "per_format": dict(sorted(collections.Counter(c["format"] for c in chosen).items())),
        "excluded": dict(sorted(fails.items())),
        "rendered_tsv_sha256": _sha_text(tsv),
    }
    (run_root / "rendered-counts.json").write_text(
        json.dumps(out, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    if tmp is not None:
        tmp.cleanup()
    return out


def census_files(candidates: Path, universe: Path) -> list[dict[str, Any]]:
    """The census's exact-key files NOT in the store (members B / C / D), with their on-disk paths."""
    paths = {}
    for ln in jsonl_lines(universe.read_text(encoding="utf-8")):
        if ln.strip():
            r = json.loads(ln)
            paths[r["sha256"]] = r["path"]
    out = []
    for ln in jsonl_lines(candidates.read_text(encoding="utf-8")):
        if not ln.strip():
            continue
        r = json.loads(ln)
        if r["ext"] in EXACT_KEY and r["member"] != "A-in-store" and r["sha256"] in paths:
            out.append(
                {
                    "sha256": r["sha256"],
                    "path": paths[r["sha256"]],
                    "lang": r.get("lang") or "und",
                    "format": "html" if r["ext"] in (".html", ".htm") else r["ext"].lstrip("."),
                }
            )
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--run-root", required=True, type=Path)
    ap.add_argument("--candidates", required=True, type=Path)
    ap.add_argument("--universe", required=True, type=Path)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--cap-per-doc", type=int, default=DEFAULT_CAP)
    ap.add_argument("--target", type=int, default=DEFAULT_TARGET)
    ap.add_argument("--work", type=Path, default=None)
    a = ap.parse_args(argv)
    try:
        out = build(
            a.run_root.resolve(),
            census_files(a.candidates, a.universe),
            seed=a.seed,
            cap_per_doc=a.cap_per_doc,
            target=a.target,
            work=a.work,
            census={"candidates": a.candidates, "universe": a.universe},
        )
    except soffice.ConverterUnavailable as exc:  # D-207 MAJOR-A: no isolated converter -> no list
        print(f"REFUSE: the converter cannot run without network here: {exc}", file=sys.stderr)
        return 2
    print("RENDERED " + json.dumps(out, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
