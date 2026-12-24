"""The figure number check's driver (PREREG eval/reports/session-128/figcheck/PREREG.txt). 0 model-plane calls.

Phases (each prints COUNTS ONLY to stdout; the caller redirects into the run root's out/):
  build       READ ONLY on km (BEGIN READ ONLY + statement_timeout 30s, current_database() asserted = km): the P1 documents and
              their live claims are read into MEMORY; canon / spanmap / pagetext / raw PDF are read from /srv/km. B1 classifies
              every figure-text figure; every checkable claim becomes one indicator row (no text). Writes <local>/figures.json,
              <local>/rows.json, <local>/docs.json and prints their sha256 (review r2 NIT-3).
  acceptance  B1 census + A1 mapping rate + A2 cross-tab and movers + A4 detection rates + sufficiency (no FIG-arm miss rate).
  decisive    the P6 simulation on B1's quantity population and the DECISIVE / NOT DECISIVE label (reads no FIG-arm miss).
  read        the P4/P5 primary estimate and verdict, the secondary rows and the breakdowns.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import re
import sys
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from figcheck import b1 as B
from figcheck import b3 as B3
from figcheck import score as SC
from figcheck import stats as S

CANON = Path("/srv/km/derived/canon")
PAGETEXT = Path("/srv/km/derived/pagetext")
DERIVED = Path("/srv/km/derived")
RAW = Path("/srv/km/raw")
SUPPORTED_DOC_LANGS = {"es", "de", "uk", "ja", "fr", "it", "pt", "ca", "eu", "tr", "bg"}
ELIGIBLE = ("techdoc", "standard", "paper", "textbook")
VTYPES = ("quantity", "date", "text", "identifier", "boolean")
_PAGE = re.compile(r"/(\d{4})-f\d{2,}\.png$")
_ALNUM3 = re.compile(r"\w{3,}", re.UNICODE)
A1_BAR = 0.95
SUFF_CLAIMS, SUFF_DOCS = 1000, 30

DOCS_SQL = f"""
SELECT doc_id::text, sha256, source_type::text, coalesce(language, 'null'), ext
  FROM km.documents
 WHERE status = 'active' AND source_type::text IN ({", ".join(f"'{s}'" for s in ELIGIBLE)})
   AND jsonb_typeof(meta->'figure_text_spans') = 'array' AND jsonb_array_length(meta->'figure_text_spans') > 0
"""
CLAIMS_SQL = """
SELECT c.char_start, c.char_end, c.value_type, coalesce(c.value_raw, ''), coalesce(c.quote, '')
  FROM km.claims c WHERE c.doc_id = CAST(:d AS uuid) AND c.superseded_by IS NULL
"""


# --- km read (read only, guarded) ---------------------------------------------------------------------------------


def read_km() -> tuple[
    list[tuple[str, str, str, str, str]], dict[str, list[tuple[int, int, str, str, str]]]
]:
    from sqlalchemy import text

    from km.common.db import make_engine

    eng = make_engine()
    docs: list[tuple[str, str, str, str, str]] = []
    claims: dict[str, list[tuple[int, int, str, str, str]]] = {}
    with eng.connect() as conn:
        conn.execute(text("BEGIN READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        conn.execute(text("SET LOCAL work_mem = '16MB'"))
        db, ro = conn.execute(
            text("SELECT current_database(), current_setting('transaction_read_only')")
        ).one()
        print(f"DB={db} RO={ro}")
        if db != "km" or ro != "on":
            raise SystemExit(f"REFUSED: DB={db} RO={ro}")
        docs = [
            (str(r[0]), str(r[1]), str(r[2]), str(r[3]), str(r[4]))
            for r in conn.execute(text(DOCS_SQL))
        ]
        for doc_id, *_ in docs:
            claims[doc_id] = [
                (int(r[0]), int(r[1]), str(r[2]), str(r[3]), str(r[4]))
                for r in conn.execute(text(CLAIMS_SQL), {"d": doc_id})
            ]
        conn.execute(text("COMMIT"))
    return docs, claims


# --- helpers ----------------------------------------------------------------------------------------------------


def script_of(s: str) -> str:
    han = cyr = arab = lat = 0
    for ch in s:
        o = ord(ch)
        if 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF or 0x3040 <= o <= 0x30FF:
            han += 1
        elif 0x0400 <= o <= 0x04FF:
            cyr += 1
        elif 0x0600 <= o <= 0x06FF:
            arab += 1
        elif ch.isalpha() and o < 0x0250:
            lat += 1
    best = max((han, "han"), (cyr, "cyrillic"), (arab, "arabic"), (lat, "latin"))
    return best[1] if best[0] else "none"


def q06_class(transcription: str, page_markdown: str) -> str:
    """The plan's transcription-DEPENDENT q06/q07 backing rule — for the A2 cross-tab only, never for selection."""
    from km.ingest.figure_stage import FIGURE_BLOCK_RE

    ptoks = {t.casefold() for t in _ALNUM3.findall(FIGURE_BLOCK_RE.sub(" ", page_markdown))}
    tt = {t.casefold() for t in _ALNUM3.findall(transcription)}
    sh = len(tt & ptoks) / len(tt) if tt else 0.0
    return "BACKED" if sh >= 0.60 else ("PARTIAL" if sh >= 0.20 else "UNBACKED")


def read_canon(sha: str, canon_dir: Path = CANON) -> str:
    """The document's canon text EXACTLY as written (OI-633 / F-s128-3): never ``Path.read_text``, whose universal
    newlines fold a CRLF and slide every later offset against the spanmap, the claims and the figure-text regions."""
    from km.common.spanmap import read_canon_file

    return read_canon_file(canon_dir / f"{sha}.txt")


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


# --- phase build -------------------------------------------------------------------------------------------------


def build(local: Path, cfg: dict, *, v3: bool = False) -> None:
    """`v3` (PREREG-v3) adds the B3 census to every figure ("digit_chars", "glyph_marks", "b3") and the v3 columns to every row
    (score.score_document's b3 map); without it the build is the v1/v2 build."""
    import fitz

    from km.ingest.figure_stage import figure_kind_desc, figure_text_regions
    from km.ingest.parse import _XrefDigestCache

    docs, claims = read_km()
    docs.sort(key=lambda d: d[1])
    figures: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    doc_meta: list[dict[str, Any]] = []
    rotated = 0
    for di, (doc_id, sha, st, dlang, ext) in enumerate(docs):
        tier = "SUPPORTED" if dlang in SUPPORTED_DOC_LANGS else dlang
        doc_meta.append(
            {"doc": di, "sha256": sha, "source_type": st, "lang": dlang, "tier": tier, "ext": ext}
        )
        canon = read_canon(sha)
        segs = sorted(
            (s["canon_start"], s["canon_end"], s["page"])
            for s in json.loads((CANON / f"{sha}.spanmap.json").read_text())["segments"]
        )
        regions = figure_text_regions(canon)
        by_page: dict[int, list[str]] = collections.defaultdict(list)
        for _s, _e, path in regions:
            m = _PAGE.search(path)
            by_page[int(m.group(1)) if m else -1].append(path)
        infos: dict[str, SC.FigInfo] = {}
        b3_map: dict[str, str] = {}
        clip_res: dict[str, B.FigureB1] = {}
        census: dict[str, B3.Census3] = {}
        pt_cache: dict[int, dict[str, Any]] = {}
        for page in by_page:
            ptf = PAGETEXT / sha / f"{page:04d}.json"
            pt_cache[page] = json.loads(ptf.read_text()) if ptf.is_file() else {}
        pdf_path = RAW / sha[:2] / f"{sha}.pdf"
        if ext == "pdf" and pdf_path.is_file():
            with fitz.open(str(pdf_path)) as pdf:
                xc = _XrefDigestCache(pdf)
                for page, paths in sorted(by_page.items()):
                    if (
                        page < 1
                        or page > pdf.page_count
                        or pt_cache[page].get("source") != "native"
                    ):
                        continue
                    if pdf[page - 1].rotation:
                        rotated += 1
                    clip_res.update(
                        B.classify_page(pdf, page, {p: DERIVED / p for p in paths}, cfg, xc)
                    )
                    if v3:
                        census.update(B3.census_page(pdf, page, paths, cfg, xc))
        for page, paths in by_page.items():
            pt = pt_cache.get(page, {})
            ftx = (pt.get("figure_text") or {}) if pt else {}
            for path in paths:
                r = ftx.get(path) or {}
                q06 = (
                    q06_class(r.get("transcription") or "", pt.get("markdown") or "")
                    if r
                    else "UNKNOWN"
                )
                desc = figure_kind_desc(r.get("description") or "")["cls"] if r else "?"
                cr = clip_res.get(path)
                if cr is None:
                    why = (
                        "not-pdf"
                        if ext != "pdf"
                        else ("ocr-page" if pt.get("source") not in (None, "native") else "no-page")
                    )
                    cr = B.FigureB1(why, "NOCLIP", False, False, 0, 0, 0.0, "")
                infos[path] = SC.FigInfo(cr.cls, q06, cr.kind, desc, cr.clip_text)
                fig_row: dict[str, Any] = {
                    "doc": di,
                    "path": path,
                    "page": page,
                    "source": pt.get("source") or "?",
                    "b1": cr.cls,
                    "kind": cr.kind,
                    "valid": cr.valid,
                    "bytes_equal": cr.bytes_equal,
                    "n_words": cr.n_words,
                    "n_digit": cr.n_digit,
                    "area_frac": round(cr.area_frac, 4),
                    "q06": q06,
                    "desc_kind": desc,
                }
                if v3:
                    c3 = census.get(path, B3.Census3(0, 0))
                    fig_row["digit_chars"] = c3.digit_chars
                    fig_row["glyph_marks"] = c3.glyph_marks
                    fig_row["b3"] = B3.classify3(cr.cls, cr.kind, c3.digit_chars, c3.glyph_marks)
                    b3_map[path] = fig_row["b3"]
                figures.append(fig_row)
        cl = [SC.Claim(int(a), int(b), vt, vr, script_of(q)) for a, b, vt, vr, q in claims[doc_id]]
        for row in SC.score_document(
            di, canon, segs, regions, cl, infos, b3=b3_map if v3 else None
        ):
            row["tier"] = tier
            row["st"] = st
            rows.append(row)
        clip_res.clear()
        census.clear()
    local.mkdir(parents=True, exist_ok=True)
    for name, obj in (("figures.json", figures), ("rows.json", rows), ("docs.json", doc_meta)):
        (local / name).write_text(json.dumps(obj))
        print(f"[build] wrote local-only/{name} sha256={sha256_file(local / name)} n={len(obj)}")
    print(
        f"[build] docs={len(docs)} figures={len(figures)} checkable_rows={len(rows)} rotated_figure_pages={rotated}"
    )


# --- the PREREG gates in front of the verdict word ----------------------------------------------------------------


@dataclass(frozen=True)
class Gates:
    a1: float
    a1_den: int
    sufficient: bool
    suff_claims: int
    suff_docs: int
    word: str


def gate_state(
    figs: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    docs: list[dict[str, Any]],
    *,
    rule_word: str,
) -> Gates:
    """PREREG P3: A1 (VALID mappings / figures with >= 1 checkable FIG claim on native pages of PDF documents) < 0.95 =>
    B1-FAILED; B1-BACKED checkable quantity + date claims < 1,000 or over < 30 documents => INSUFFICIENT; else the rule's word."""
    by_fig = {r["cluster"] for r in rows if r["arm"] == "FIG"}
    ext = {d["doc"]: d["ext"] for d in docs}
    den = [
        f
        for f in figs
        if f"{f['doc']}:{f['path']}" in by_fig
        and ext[f["doc"]] == "pdf"
        and f["source"] == "native"
    ]
    a1 = sum(1 for f in den if f["valid"]) / len(den) if den else 0.0
    qd = [
        r
        for r in rows
        if r["arm"] == "FIG" and r["b1"] == "BACKED" and r["vtype"] in ("quantity", "date")
    ]
    n_docs = len({r["doc"] for r in qd})
    suff = len(qd) >= SUFF_CLAIMS and n_docs >= SUFF_DOCS
    word = "B1-FAILED" if a1 < A1_BAR else ("INSUFFICIENT" if not suff else rule_word)
    return Gates(a1, len(den), suff, len(qd), n_docs, word)


# --- phase acceptance --------------------------------------------------------------------------------------------


def load(local: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    return (
        json.loads((local / "figures.json").read_text()),
        json.loads((local / "rows.json").read_text()),
        json.loads((local / "docs.json").read_text()),
    )


def detection(rows: Iterable[dict[str, Any]]) -> dict[str, tuple[int, int]]:
    acc: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    for r in rows:
        if r["pert"] is None:
            continue
        for k in ("all", r["vtype"]):
            acc[k][0] += 1
            acc[k][1] += int(r["pert"])
    return {k: (v[0], v[1]) for k, v in acc.items()}


def acceptance(local: Path) -> None:
    figs, rows, docs = load(local)
    fig_rows = [r for r in rows if r["arm"] == "FIG"]
    by_fig = collections.Counter(r["cluster"] for r in fig_rows)
    ext = {d["doc"]: d["ext"] for d in docs}
    print(
        f"[acc] figures={len(figs)} figures_with_checkable_FIG_claim={len(by_fig)} checkable_FIG={len(fig_rows)}"
    )
    for k, n in sorted(collections.Counter((f["b1"], f["kind"]) for f in figs).items()):
        print(f"[acc-census] b1={k[0]} kind={k[1]} figures={n}")
    for k, n in sorted(collections.Counter((r["b1"], r["vtype"]) for r in fig_rows).items()):
        print(f"[acc-claims] b1={k[0]} vtype={k[1]} checkable_FIG={n}")
    # A1: VALID mappings / figures with >= 1 checkable FIG claim on native pages of PDF documents
    den = [
        f
        for f in figs
        if f"{f['doc']}:{f['path']}" in by_fig
        and ext[f["doc"]] == "pdf"
        and f["source"] == "native"
    ]
    val = sum(1 for f in den if f["valid"])
    beq = sum(1 for f in den if f["bytes_equal"])
    a1 = val / len(den) if den else 0.0
    print(
        f"[acc-A1] denominator={len(den)} valid={val} bytes_equal={beq} rate={a1:.4f} bar=0.95 {'PASS' if a1 >= 0.95 else 'FAIL'}"
    )
    for k, n in sorted(collections.Counter((f["kind"], f["valid"]) for f in den).items()):
        print(f"[acc-A1] kind={k[0]} valid={k[1]} figures={n}")
    nd = collections.Counter(
        (f["source"], ext[f["doc"]])
        for f in figs
        if f"{f['doc']}:{f['path']}" in by_fig and f not in den
    )
    for k, n in sorted(nd.items()):
        print(f"[acc-A1] outside_denominator source={k[0]} ext={k[1]} figures={n}")
    # A2: B1 x q06
    fc = {f"{f['doc']}:{f['path']}": f for f in figs}
    for k, n in sorted(
        collections.Counter(
            (f["b1"], f["q06"]) for f in figs if f"{f['doc']}:{f['path']}" in by_fig
        ).items()
    ):
        claims_n = sum(by_fig[c] for c, f in fc.items() if c in by_fig and (f["b1"], f["q06"]) == k)
        print(f"[acc-A2] b1={k[0]} q06={k[1]} figures={n} checkable_FIG={claims_n}")
    movers = collections.Counter()
    for c, f in fc.items():
        if c not in by_fig:
            continue
        b, q = f["b1"] == "BACKED", f["q06"] == "BACKED"
        if b != q:
            movers[("into_BACKED" if b else "out_of_BACKED", f["kind"], f["desc_kind"])] += 1
    for k, n in sorted(movers.items()):
        print(f"[acc-A2-movers] {k[0]} kind={k[1]} fig_kind_v0={k[2]} figures={n}")
    # A4
    for b1c in ("BACKED", "PARTIAL", "UNBACKED", "FULLPAGE"):
        det = detection(r for r in fig_rows if r["b1"] == b1c)
        for vt in ("all", *VTYPES):
            if vt in det:
                n, d = det[vt]
                print(f"[acc-A4] b1={b1c} vtype={vt} perturbed={n} detected={d} s={d / n:.4f}")
    # sufficiency
    qd = [r for r in fig_rows if r["b1"] == "BACKED" and r["vtype"] in ("quantity", "date")]
    qn = len(qd)
    qdocs = len({r["doc"] for r in qd})
    ok = qn >= 1000 and qdocs >= 30
    print(
        f"[acc-suff] BACKED quantity+date claims={qn} docs={qdocs} bar=1000/30 {'SUFFICIENT' if ok else 'INSUFFICIENT'}"
    )
    qq = [r for r in fig_rows if r["b1"] == "BACKED" and r["vtype"] == "quantity"]
    print(
        f"[acc-suff] BACKED quantity claims={len(qq)} docs={len({r['doc'] for r in qq})} figures={len({r['cluster'] for r in qq})}"
    )


# --- populations ------------------------------------------------------------------------------------------------


def population(
    rows: list[dict[str, Any]],
    fig_pred: Callable[[dict[str, Any]], bool],
    vt_pred: Callable[[dict[str, Any]], bool],
    miss_key: str = "miss",
    pert_key: str = "pert",
) -> tuple[S.Population, np.ndarray, int]:
    """(simulation population, FIG miss vector, n TXT). FIG = rows passing fig_pred and vt_pred; TXT = the same value types in
    the FIG documents. A document with no TXT claim takes the pooled TXT rate of the FIG documents. s = the mean of `pert_key`
    over the FIG rows that carry it (v1 "pert": hits only; PREREG-v2 "pert2": every claim)."""
    fig = [
        r
        for r in rows
        if r["arm"] == "FIG" and fig_pred(r) and vt_pred(r) and r.get(miss_key) is not None
    ]
    docs = sorted({r["doc"] for r in fig})
    di = {d: i for i, d in enumerate(docs)}
    clusters = sorted({r["cluster"] for r in fig})
    ci = {c: i for i, c in enumerate(clusters)}
    txt = [r for r in rows if r["arm"] == "TXT" and r["doc"] in di and vt_pred(r)]
    tn = np.zeros(len(docs))
    tm = np.zeros(len(docs))
    # the TXT comparator reads the SAME truth as the FIG arm (v2 split, v3 join); the v1 q07 column otherwise
    tkey = miss_key if miss_key in ("miss_split", "miss_join") else "miss"
    for r in txt:
        tn[di[r["doc"]]] += 1
        tm[di[r["doc"]]] += r[tkey]
    rate, n, _pooled = S.txt_rates(tn, tm)
    pert = [r for r in fig if r.get(pert_key) is not None]
    s = sum(r[pert_key] for r in pert) / len(pert) if pert else float("nan")
    pop = S.Population(
        fig_doc=np.array([di[r["doc"]] for r in fig], dtype=int),
        fig_cl=np.array([ci[r["cluster"]] for r in fig], dtype=int),
        txt_n=n,
        txt_r=rate,
        s=s,
    )
    return pop, np.array([float(r[miss_key]) for r in fig]), len(txt)


def _backed(r: dict[str, Any]) -> bool:
    return r["b1"] == "BACKED"


def _qty(r: dict[str, Any]) -> bool:
    return r["vtype"] == "quantity"


# --- phase decisive ----------------------------------------------------------------------------------------------


def decisive_phase(local: Path, reps: int) -> None:
    _figs, rows, _docs = load(local)
    pop, _miss, n_txt = population(rows, _backed, _qty)
    print(
        f"[dec] population=quantity B1=BACKED FIG claims={len(pop.fig_doc)} docs={len(pop.txt_n)} figures={int(pop.fig_cl.max()) + 1} "
        f"TXT claims(same docs)={n_txt} s={pop.s:.4f} reps={reps} seed={S.SEED} (no FIG-arm miss is read)"
    )
    rows_sim = S.simulate(pop, reps=reps)
    print("[dec] cols: variant k_doc lift | P(SUP) P(INC) P(AG) | mean_m")
    for r in rows_sim:
        print(
            f"[dec] row variant={r.variant} k_doc={r.k_doc} lift={r.lift:.2f} | {r.p_sup:.3f} {r.p_inc:.3f} {r.p_ag:.3f} | {r.mean_m:.4f}"
        )
    ok, fails = S.decisive(rows_sim)
    for f in fails:
        print(f"[dec] FAIL {f}")
    print(f"[dec] LABEL {'DECISIVE' if ok else 'NOT DECISIVE'} (PREREG P6)")


# --- phase read --------------------------------------------------------------------------------------------------


def _est_line(
    tag: str,
    rows: list[dict[str, Any]],
    fig_pred: Any,
    vt_pred: Any,
    miss_key: str = "miss",
    s_override: float | None = None,
) -> S.Estimate | None:
    pop, miss, n_txt = population(rows, fig_pred, vt_pred, miss_key)
    if len(miss) == 0:
        print(f"[read] {tag} n=0")
        return None
    est = S.estimate(pop.fig_doc, miss, pop.txt_r, pop.txt_n, len(pop.txt_n))
    s = s_override if s_override is not None else pop.s
    dc, sec, sem = est.delta / s, est.se_cluster / s, est.se_m / s
    print(
        f"[read] {tag} FIG n={est.n} docs={len(pop.txt_n)} figures={int(pop.fig_cl.max()) + 1} miss_FIG={est.fig_rate:.4f} "
        f"TXT n={n_txt} miss_TXT_rw={est.txt_rw:.4f} delta={est.delta:.4f} s={s:.4f} delta_c={dc:.4f} se_m_c={sem:.4f} "
        f"se_c(superpop)={sec:.4f} rule_reads={S.verdict(dc, sem)}"
    )
    return est


def read_phase(local: Path, reps: int) -> None:
    figs, rows, docs = load(local)
    pop, miss, _ = population(rows, _backed, _qty)
    est = S.estimate(pop.fig_doc, miss, pop.txt_r, pop.txt_n, len(pop.txt_n))
    dc, sem = est.delta / pop.s, est.se_m / pop.s
    rule = S.verdict(dc, sem)
    g = gate_state(figs, rows, docs, rule_word=rule)
    ok, _fails = S.decisive(S.simulate(pop, reps=reps))
    label = "DECISIVE" if ok else "NOT DECISIVE"
    print(
        f"[read] GATES A1={g.a1:.4f} (den {g.a1_den}, bar {A1_BAR}) SUFFICIENCY claims={g.suff_claims} "
        f"docs={g.suff_docs} (bar {SUFF_CLAIMS}/{SUFF_DOCS}) {'MET' if g.sufficient else 'NOT MET'} "
        f"DECISIVENESS={label}"
    )
    print(f"[read] VERDICT_WORD={g.word} LABEL={label} (PREREG P3/P5/P6)")
    tag = (
        "" if (g.word == rule and ok) else " REPORT-ONLY (a PREREG gate is not met; not a verdict)"
    )
    print(
        f"[read] PRIMARY quantity B1=BACKED delta_c={dc:.4f} se_m_c={sem:.4f} lower={dc - 1.645 * sem:.4f} "
        f"upper={dc + 1.96 * sem:.4f} rule_reads={rule}{tag}"
    )
    _est_line("primary quantity BACKED", rows, _backed, _qty)
    s_q = pop.s
    for vt in ("date", "text", "identifier"):
        _est_line(f"secondary vtype={vt} BACKED", rows, _backed, lambda r, vt=vt: r["vtype"] == vt)
    _est_line("secondary pooled-all BACKED", rows, _backed, lambda r: True)
    for cls in ("PARTIAL", "FULLPAGE", "UNBACKED"):
        _est_line(
            f"secondary quantity b1={cls}",
            rows,
            lambda r, c=cls: r["b1"] == c,
            _qty,
            s_override=s_q,
        )
    fig_words = {f"{f['doc']}:{f['path']}": f["n_words"] for f in figs}
    _est_line(
        "secondary quantity B1-strict(>=10 words)",
        rows,
        lambda r: _backed(r) and fig_words.get(r["cluster"], 0) >= 10,
        _qty,
        s_override=s_q,
    )
    _est_line(
        "secondary quantity q06=BACKED (plan prototype selection, L-S)",
        rows,
        lambda r: r["q06"] == "BACKED",
        _qty,
        s_override=s_q,
    )
    _est_line(
        "secondary quantity split-token scorer (both arms)",
        rows,
        _backed,
        _qty,
        miss_key="miss_split",
        s_override=s_q,
    )
    fig_q = [r for r in rows if r["arm"] == "FIG" and _backed(r) and _qty(r)]
    clip_n = sum(1 for r in fig_q if r["miss_clip"] is not None)
    clip_m = sum(r["miss_clip"] for r in fig_q if r["miss_clip"] is not None)
    print(
        f"[read] secondary quantity B2 clip-truth (FIG only, floor NOT paired) n={clip_n} miss_clip={clip_m} rate={clip_m / max(1, clip_n):.4f}"
    )
    # breakdowns (descriptive)
    tier = {d["doc"]: d["tier"] for d in docs}
    for label, key in (
        ("tier", lambda r: tier[r["doc"]]),
        ("source_type", lambda r: r["st"]),
        ("harvest_kind", lambda r: r["harvest_kind"]),
        ("fig_kind_v0", lambda r: r["desc_kind"]),
        ("quote_script", lambda r: r["script"]),
    ):
        groups = collections.defaultdict(list)
        for r in fig_q:
            groups[key(r)].append(r["miss"])
        for g, v in sorted(groups.items(), key=lambda kv: (kv[0] != "SUPPORTED", kv[0])):
            print(
                f"[read-by] {label}={g} quantity BACKED FIG n={len(v)} miss={sum(v)} rate={sum(v) / len(v):.4f}"
            )
    per_doc = collections.Counter(r["doc"] for r in fig_q)
    miss_doc = collections.Counter(r["doc"] for r in fig_q if r["miss"])
    top = per_doc.most_common(5)
    print(
        f"[read-conc] quantity BACKED FIG docs={len(per_doc)} top5_share={sum(n for _, n in top) / max(1, len(fig_q)):.3f}"
    )
    for d, n in per_doc.most_common():
        print(
            f"[read-doc] doc#{d} tier={tier[d]} n={n} miss={miss_doc[d]} rate={miss_doc[d] / n:.4f}"
        )
    loo = []
    for d in per_doc:
        keep = [r for r in rows if r["doc"] != d]
        p2, m2, _ = population(keep, _backed, _qty)
        e2 = S.estimate(p2.fig_doc, m2, p2.txt_r, p2.txt_n, len(p2.txt_n))
        loo.append((e2.delta / pop.s, e2.se_m / pop.s, d))
    lo, hi = min(loo), max(loo)
    print(
        f"[read-loo] leave-one-document-out delta_c min={lo[0]:.4f} (drop doc#{lo[2]}, reads {S.verdict(lo[0], lo[1])}) "
        f"max={hi[0]:.4f} (drop doc#{hi[2]}, reads {S.verdict(hi[0], hi[1])}) verdicts={sorted(collections.Counter(S.verdict(a, b) for a, b, _ in loo).items())}"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("phase", choices=("build", "acceptance", "decisive", "read"))
    ap.add_argument("--local", required=True, help="the run root's local-only/ directory")
    ap.add_argument("--toml", default=str(Path(__file__).resolve().parents[3] / "km.toml"))
    ap.add_argument("--reps", type=int, default=S.REPS)
    a = ap.parse_args(argv)
    local = Path(a.local)
    if a.phase == "build":
        cfg = tomllib.loads(Path(a.toml).read_text(encoding="utf-8"))
        build(local, cfg)
    elif a.phase == "acceptance":
        acceptance(local)
    elif a.phase == "decisive":
        decisive_phase(local, a.reps)
    else:
        read_phase(local, a.reps)
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONHASHSEED", "0")
    sys.exit(main())
