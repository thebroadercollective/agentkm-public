"""The plan's projection model, IMPORTED from its frozen probes (never re-spelled): p10 (page rule r2, K, the per-unit
call rates), p16 (`judge`, the (y, e) GRID, the image / text item rates) and p14 (`jplan`, the hold-line arithmetic).

* :func:`pilot_pages` — the 16 pre-registered pages, labelled ``P<n>-a`` / ``P<n>-b`` (tranche A = picks 1,3; B = 2,4),
  with their cut-file page index (1-based, the order the cut script inserts them).
* :func:`j_reserved` — J_RESERVED for a page set: max(J_MIN, the p14 judgement plan's maximum over the GRID) (S2); or, once
  the candidate extractor has run, for the MEASURED item counts (fold r3 MINOR-1: recomputed for the pages actually
  ingested before J0 starts).
* :func:`hold_line` — L = STOP - J_RESERVED - MARGIN.
* :func:`project_doc` / :func:`s3_next` — the PER-DOCUMENT tranche-B gate (fold r3 MINOR-1).
"""

from __future__ import annotations

import importlib
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from figpilot import common as C

P06_TSV = C.PROBES_DIR / "p06_pages.tsv"
K = 4
RULE = "r2"
CASES = ("low", "central", "high")


def _probe(name: str) -> ModuleType:
    d = str(C.PROBES_DIR)
    if d not in sys.path:
        sys.path.insert(0, d)
    return importlib.import_module(name)


def p10() -> ModuleType:
    return _probe("p10_project")


def p14() -> ModuleType:
    return _probe("p14_judgements")


def p16() -> ModuleType:
    return _probe("p16_image_arm")


def pilot_pages(tsv: Path = P06_TSV) -> list[dict[str, Any]]:
    """Every pilot page as ``{label, doc, tranche, page, cut_page, figures, native_chars, ocr}``."""
    m = p10()
    by: dict[str, list[dict[str, str]]] = defaultdict(list)
    for r in C.read_tsv(tsv):
        by[r["doc"]].append(r)
    out: list[dict[str, Any]] = []
    for d in sorted(by):
        sel = m.pick(m.eligible(by[d], RULE), K)
        for tranche, rows in (("a", sel[0::2]), ("b", sel[1::2])):
            for i, r in enumerate(rows, start=1):
                out.append(
                    {
                        "label": f"{d}-{tranche}",
                        "doc": d,
                        "tranche": tranche,
                        "page": int(r["page"]),
                        "cut_page": i,
                        "figures": int(r["figures"]),
                        "native_chars": int(r["native_chars"]),
                        "ocr": int(r["ocr"]),
                    }
                )
    return out


def _rows(pages: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [
        {
            "figures": str(p["figures"]),
            "native_chars": str(p["native_chars"]),
            "ocr": str(p["ocr"]),
        }
        for p in pages
    ]


def j_reserved(pages: list[dict[str, Any]], case: str = "central") -> float:
    """S2's J_RESERVED projected from the pages (p14 `jplan`), never below J_MIN."""
    return max(C.J_MIN, p14().jplan(_rows(pages), case))


def j_reserved_measured(n_img: int, n_txt_pool: int, n_pages: int) -> float:
    """J_RESERVED from MEASURED candidate counts: p16 `judge(..., topup=True, r3=True)` maxed over the GRID."""
    m = p16()
    return max(
        C.J_MIN,
        max(m.judge(n_img, n_txt_pool, n_pages, y, e, topup=True, r3=True)["j"] for y, e in m.GRID),
    )


def hold_line(j_res: float) -> float:
    return C.STOP - j_res - C.MARGIN


def ingest_projection(pages: list[dict[str, Any]], case: str) -> float:
    return p14().ingest(_rows(pages), case)


# ---- S3, per document (fold r3 MINOR-1) ----------------------------------------------------------------------------------
@dataclass(frozen=True)
class Rates:
    """Rates MEASURED on the documents ingested so far (tranche A first)."""

    claimplane_per_chunk: float
    embed_per_chunk: float
    figure_per_figure: float
    ocr_per_page: float
    regen_r: float  # doc-less regen / claim-plane
    chunks_per_projected_chunk: float  # actual chunks / the p10 central chunk projection


def projected_chunks(figures: int, native_chars: int) -> float:
    m = p10()
    return native_chars / m.CHARS_PER_CHUNK + figures * m.FIG_CHUNKS["central"]


def project_doc(pages: list[dict[str, Any]], rates: Rates) -> float:
    """One document's projected plane calls at the measured rates: regen at max(R, 2.0), x1.10 on every other term (S3)."""
    figs = sum(p["figures"] for p in pages)
    chars = sum(p["native_chars"] for p in pages)
    ocr = sum(p["ocr"] for p in pages)
    chunks = projected_chunks(figs, chars) * rates.chunks_per_projected_chunk
    cp = chunks * rates.claimplane_per_chunk
    other = cp + chunks * rates.embed_per_chunk + figs * rates.figure_per_figure
    other += ocr * rates.ocr_per_page
    return 1.10 * other + max(rates.regen_r, 2.0) * cp


@dataclass(frozen=True)
class S3Decision:
    label: str
    submit: bool
    spent: float
    projected: float
    j_reserved: float
    overhead: int
    margin: int
    total: float


def s3_next(
    label: str,
    spent: float,
    ingested_pages: list[dict[str, Any]],
    doc_pages: list[dict[str, Any]],
    rates: Rates,
    case: str = "central",
) -> S3Decision:
    """Submit ``label`` iff spent + its projection + J_RESERVED(ingested + it) + OVERHEAD + MARGIN <= STOP."""
    proj = project_doc(doc_pages, rates)
    jr = j_reserved(ingested_pages + doc_pages, case)
    total = spent + proj + jr + C.OVERHEAD + C.MARGIN
    return S3Decision(label, total <= C.STOP, spent, proj, jr, C.OVERHEAD, C.MARGIN, total)
