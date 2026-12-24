"""OI-1230 deterministic TEST KIT for the PDF digit-map repair (owner R-147-125; R-147-13 two directions).

Design: DESIGN-OI1230-r0 section 4.3 as amended by REVIEW-DESIGN-OI1230-r0 (M-2, m-1, m-3, m-4, m-6). Card:
eval/reports/session-147/lanes/s147-oi1230/CARD-OI1230.txt. FORM (SENS.02): DETERMINISTIC: files in, characters out; no
sampled, model or reader noise. ZERO model calls.

    PYTHONPATH=$PWD/src python eval/tools/digit_map_kit.py --truth DIR --work DIR --out RUN.out [--workers 8]

KM_DATABASE_URL must name a km_test_<lane> database (the T4 end-to-end leg writes and removes its own documents there).
``--truth`` holds the design's object-level readings p05-*.json (an own content-stream reader, independent of MuPDF's text
device), pinned below by sha256. ``--work`` is a local-only directory for derived files.

VERDICT RULE (pinned in the card before the run; every field must hold for PASS; every bar is zero-allowance):
  V1 CURE   the three real files: exactly the pinned fonts and entries are repaired (T1); the parsed pages change in exactly
            195 / 367 / 941 characters, page by page the (wrong, true) digit pairs of the object-level truth (T2); the
            impossible four-digit runs fall as pinned (T3); canon, chunks and spans are produced end to end (T4).
  V2 KEEP   the other 297 PDFs: 0 wrong entries, 0 refusals, 0 marked pages, and everything the parser returns identical
            with the lever off and on (T5). The named hard negatives are printed one by one.
  V3 INSIDE the three files: every other character is unchanged (T6).
  V4 PLANT  the defect planted in memory on every eligible clean file, four ways: exactly the planted entries are named and
            the text comes back byte for byte (T7).
  NO READING (a fault): a manifest file missing or with another sha256, a truth file off its pin, a worker error.
Known-bad arms (C3): the lever off (V1); the repair after a first page read (V1); the design's first map parser (V4); guard
G1 asked of every font, the design's wording before the review's M-2 (V2). Counts and sha256 prefixes only (LANE.09); the
output is byte-deterministic.
"""

from __future__ import annotations

import argparse
import collections
import copy
import hashlib
import json
import logging
import os
import re
import tempfile
import tomllib
import uuid
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

import fitz

from km.common.mupdf import page_text
from km.ingest import parse as P
from km.ingest import pdf_digit_map as dm

REPO = Path(__file__).resolve().parents[2]
MANIFEST = REPO / "eval/real/corpus/manifest.json"
PDFS = 300

#: T1 / T2 / T3 pins per real file: fonts, entries, evidence, characters, pages, digits; the four-digit runs inside one
#: drawn string (all, impossible as the text reads them, impossible as the fonts read them).
CURED: dict[str, dict[str, Any]] = {
    "053fd8c4": dict(fonts=2, entries=11, evidence="own", chars=195, pages=8, digits=505, runs=(43, 32, 0)),
    "c00f15a2": dict(fonts=3, entries=10, evidence="own", chars=367, pages=32, digits=1396, runs=(6, 0, 1)),
    "126f1b3a": dict(fonts=3, entries=11, evidence="outline", chars=941, pages=21, digits=1548, runs=(84, 52, 1)),
}  # fmt: skip
TRUTH = {
    "053fd8c4": (
        "p05-053fd8c458a10d9f.json",
        "008a7d73a940db277813d38a80b318300fe2b5a4b32cca844e8e04a175e469a7",
    ),
    "c00f15a2": (
        "p05-c00f15a20f3b6d60.json",
        "2d416b33c01b2f4ee23390e6e1a343bc14d4754d8704e7c474520c07f9c20afa",
    ),
    "126f1b3a": (
        "p05-126f1b3a6e8209a0.json",
        "a817f1d271cacdd589f2d9bd049dcc7c83284a7ebff9d38a29e398c2130b823e",
    ),
}
#: T5's named hard negatives: the six clean documents whose fonts the design's unscoped G1 refused (M-2), the eleven clean
#: right-to-left documents of the faulty maps' own exporter family (four of them among the six), the design's other three
#: kinds and the two files it had not read (m-4).
NEGATIVES = {
    "0ea887a1": "unscoped-G1",
    "8c2cbdab": "unscoped-G1+same-exporter",
    "f35fcb85": "unscoped-G1+same-exporter",
    "8ae2cbd0": "unscoped-G1+same-exporter",
    "b010b418": "unscoped-G1+same-exporter",
    "7c1aff6f": "unscoped-G1",
    "fd772893": "arabic-indic-shapes-under-ascii",
    "1f207e7a": "mixed-digit-styles",
    "6432c4e5": "glyphless-ocr-layer",
    "7cc0546f": "symbol-font",
    "4232fd15": "same-exporter",
    "cd09191b": "same-exporter",
    "28e50ca2": "same-exporter",
    "2d50560b": "same-exporter",
    "500aa0ae": "same-exporter",
    "20e95aad": "same-exporter",
    "dab02213": "same-exporter",
    "320ccc10": "unread-by-the-design",
    "ff739529": "unread-by-the-design",
}
VARIANTS = ("next", "many_to_one", "arabic_indic", "persian")


def _cfg(mode: str) -> dict:
    cfg = copy.deepcopy(tomllib.loads((REPO / "km.toml").read_text(encoding="utf-8")))
    cfg[dm.LEVER_TABLE] = {dm.LEVER_KEY: mode}
    return cfg


class _Clusters(logging.Handler):
    """The parser's OI-1037 tallies (its log line, the document id left out)."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.seen: list[tuple] = []

    def emit(self, record: logging.LogRecord) -> None:
        if "OI-1037" in str(record.msg) and isinstance(record.args, tuple):
            self.seen.append(record.args[1:])


def _parse(
    path: Path, sha: str, mode: str, work: str
) -> tuple[P.ParsedFile, list[str], list[tuple]]:
    """Production's parse_pdf; also the pages as they stand BEFORE the document-level line rules, and the cluster tallies."""
    pages: list[str] = []
    rules = P._apply_line_artifact_rules

    def keep(pagetexts: list, *, newly_routed: int = 0) -> list:
        pages.extend(pt.markdown for pt in pagetexts)
        return rules(pagetexts, newly_routed=newly_routed)

    clusters = _Clusters()
    log = logging.getLogger(P.__name__)
    level = log.level
    log.setLevel(logging.INFO)
    log.addHandler(clusters)
    doc = P.DocInfo(uuid.UUID(int=0), sha, "pdf", "other", {}, "f.pdf")
    try:
        with tempfile.TemporaryDirectory(dir=work) as derived:
            with mock.patch.object(P, "_apply_line_artifact_rules", keep):
                got = P.parse_pdf(path, doc, Path(derived), _cfg(mode), lambda: None)
    finally:
        log.removeHandler(clusters)
        log.setLevel(level)
    return got, pages, clusters.seen


def _pairs(a: str, b: str) -> list[tuple[str, str]] | None:
    """The differing character pairs of two texts; None when their lengths differ. No folding, no normalising (C1)."""
    return [(x, y) for x, y in zip(a, b, strict=True) if x != y] if len(a) == len(b) else None


def _four_digit(texts: list[str]) -> tuple[int, int]:
    runs = [int(m) for t in texts for m in re.findall(r"(?<![0-9])[0-9]{4}(?![0-9])", t)]
    return len(runs), sum(1 for r in runs if r >= 2101 or r < 1000)


# --------------------------------------------------------------------------- the known-bad parts
_OLD_CHAR = re.compile(r"beginbfchar(.*?)endbfchar", re.S)
_OLD_RANGE = re.compile(r"beginbfrange(.*?)endbfrange", re.S)


def first_parser(stream: bytes) -> dict[int, str]:
    """The design's DISCARDED first map parser: every bfchar section, then every bfrange section, out of stream order."""
    text = stream.decode("latin-1")
    parts = [f"beginbfchar{s}endbfchar" for s in _OLD_CHAR.findall(text)]
    parts += [f"beginbfrange{s}endbfrange" for s in _OLD_RANGE.findall(text)]
    return _PARSER("\n".join(parts).encode("latin-1"))


_PARSER = dm.parse_tounicode


def unscoped_g1(pdf: fitz.Document) -> int:
    """Fonts the design's G1 refuses when it is asked of EVERY font with an own digit (before M-2)."""
    n = 0
    outlines = dm.load_outlines()
    by_font = collections.defaultdict(list)
    for e in dm.findings(pdf).entries:
        by_font[e.font].append(e)
    for font, entries in by_font.items():
        program = dm.font_program(pdf, font)
        assert program is not None
        own = dm.own_characters(program)
        named = [
            (e, {d for c in own.get(e.gid, ()) if (d := dm.digit_value(c)) is not None})
            for e in entries
        ]
        named = [(e, d) for e, d in named if len(d) == 1]
        if not named:
            continue
        tmap = dm.parse_tounicode(pdf.xref_stream(entries[0].tounicode) or b"")
        total, same = dm.map_agreement(tmap, {e.code: e.gid for e in entries}, own)
        if total >= dm.G1_MIN_ENTRIES:
            n += same < dm.G1_MIN_SHARE * total
        else:
            n += any(
                outlines.digit(dm.outline_hash(program, e.gid), next(iter(d))) not in d
                for e, d in named
            )
    return n


def late_repair_changes(path: Path) -> tuple[int, str | None]:
    """(characters changed, the self-check's word) when the override is written after a first read of the pages."""
    with fitz.open(path) as raw, fitz.open(path) as ruler, fitz.open(path) as late:
        before = [page_text(p) for p in late]
        found = dm.findings(late)
        dm.repair(late, found)
        changed = sum(len(_pairs(a, page_text(p)) or ()) for a, p in zip(before, late, strict=True))
        return changed, dm.verify(raw, ruler, late, found).refusal


# --------------------------------------------------------------------------- T7
def _plant_chars(entries: list[dm.Entry], variant: str) -> tuple[dict[int, str], dict[int, str]]:
    """(the wrong characters, the right ones) the plant writes for a font's correct digit entries. ``many_to_one`` takes
    the entries in pairs and lists both glyphs of a pair as ONE digit that is neither's."""
    base = {"arabic_indic": 0x660, "persian": 0x6F0}.get(variant)
    values = {e.code: v for e in entries if (v := dm.digit_value(e.said)) is not None}
    bad = {c: (v + 1) % 10 for c, v in values.items()}
    if variant == "many_to_one":
        order = sorted(values, key=lambda c: (values[c], c))
        for a, b in zip(order[::2], order[1::2], strict=False):
            bad[a] = bad[b] = min(set(range(10)) - {values[a], values[b]})
    block = {e.code: (ord(e.said) - values[e.code] if base is None else base) for e in entries}
    return (
        {c: chr(block[c] + bad[c]) for c in values},
        {c: chr(block[c] + values[c]) for c in values},
    )


def plant(path: Path) -> dict[str, Any] | None:
    data = path.read_bytes()

    def opened(chars: dict[int, str] | None, stream: int) -> fitz.Document:
        doc = fitz.open(stream=data, filetype="pdf")
        if chars:
            dm.append_override(doc, stream, chars)
        return doc

    with fitz.open(path) as doc:
        found = dm.findings(doc)
        sharers = Counter(t for f in found.fonts if (t := dm._ref(doc, f, "ToUnicode")) is not None)
    fonts = collections.defaultdict(list)
    for e in found.entries:
        if e.evidence == "own" and sharers[e.tounicode] == 1:
            fonts[e.font].append(e)
    best = max(fonts.values(), key=len, default=[])
    if len(best) < 2:
        return None
    stream = best[0].tounicode
    out: dict[str, Any] = {"pages": 0}
    for variant in VARIANTS:
        wrong, right = _plant_chars(best, variant)
        planted = {c for c in wrong if wrong[c] != right[c]}
        with (
            opened(right, stream) as good,
            opened(wrong, stream) as raw,
            opened(wrong, stream) as ruler,
            opened(wrong, stream) as fixed,
        ):
            found = dm.findings(fixed)
            exact = {(e.tounicode, e.code) for e in found.wrong} == {(stream, c) for c in planted}
            with mock.patch.object(dm, "parse_tounicode", first_parser):
                old = dm.findings(raw)
                old_exact = {(e.tounicode, e.code) for e in old.wrong} == {
                    (stream, c) for c in planted
                }
            dm.repair(fixed, found)
            check = dm.verify(raw, ruler, fixed, found)
            texts = [[page_text(p) for p in d] for d in (good, raw, fixed)]
            dm.repair(raw, found)  # the known-bad order: this handle's pages were read above
            late = [page_text(p) for p in raw]
        out["pages"] = len(texts[0])
        damaged = sum(len(_pairs(a, b) or ()) for a, b in zip(texts[0], texts[1], strict=True))
        out[variant] = {
            "codes": len(planted),
            "damaged": damaged,
            "exact": exact and not found.refused,
            "restored": texts[2] == texts[0] and check.refusal is None,
            "counted": check.chars_changed == damaged,
            "old_parser": old_exact,
            "collisions": sum(n > 1 for n in Counter(wrong[c] for c in planted).values()),
            "unrepaired": texts[1] == texts[0],
            "late": late == texts[0],
        }
    return out


# --------------------------------------------------------------------------- one file
def read_file(job: tuple[str, str, str]) -> dict[str, Any]:
    path, sha, work = Path(job[0]), job[1], job[2]
    pre = sha[:8]
    res: dict[str, Any] = {"pre": pre}
    try:
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != sha:
            return {**res, "fault": "file"}
        off, off_pages, off_cl = _parse(path, sha, "off", work)
        again = _parse(path, sha, "off", work)[1] if pre in CURED else off_pages
        on, on_pages, on_cl = _parse(path, sha, "repair", work)
        with dm.open_pdf(path, _cfg("detect")) as (pdf, reading):
            assert reading is not None
            found = reading.found
            res["g1_unscoped"] = unscoped_g1(pdf)
        res |= {
            "pages": off.page_count or 0,
            "ocr": len(off.ocr_pages),
            "same": on._replace(digit_map=None) == off,
            "clusters": (len(off_cl), on_cl == off_cl),
            "stamp": on.digit_map,
            "entries": len(found.entries),
            "entries_evidenced": sum(1 for e in found.entries if e.digit is not None),
            "wrong": len(found.wrong),
            "refused": len(found.refused),
        }
        if pre in CURED:
            res["pairs"] = [
                None if (d := _pairs(a, b)) is None else [x + y for x, y in d]
                for a, b in zip(off_pages, on_pages, strict=True)
            ]
            res["final"] = _final(off, on)
            read = []
            for mode in ("off", "repair"):  # the page text itself: no figure token, no table markup
                with dm.open_pdf(path, _cfg(mode)) as (pdf, _reading):
                    read.append([page_text(p) for p in pdf])
            res["digits"] = sum(1 for t in read[1] for c in t if dm.digit_value(c) is not None)
            res["tokens"] = [_four_digit(t) for t in read]
            res["late"] = late_repair_changes(path)
            res["lever_off"] = sum(
                len(_pairs(a, b) or ()) for a, b in zip(off_pages, again, strict=True)
            )
            res["space"] = [
                Counter(f"U+{ord(c):04X}" for t in ts for c in t if c.isspace())
                for ts in (off_pages, on_pages)
            ]
            res["g1"] = _agreement(path, found)
        else:
            res["plant"] = plant(path)
        if pre in CURED or pre in NEGATIVES:
            res["resaved"] = _resaved(path, work, sha, on_pages, len(found.wrong))
    except Exception as exc:  # noqa: BLE001 — a fault is a NO READING with the file named, never a skipped file
        res["fault"] = type(exc).__name__
    return res


def _final(off: P.ParsedFile, on: P.ParsedFile) -> dict[str, int]:
    """The stored pages (after the parser's document-level line rules): a corrected number can change what a rule sees."""
    c = Counter(pages_length_changed=0, chars=0, lines_dropped=0, other=0)
    for a, b in zip(off.pagetexts, on.pagetexts, strict=True):
        diff = _pairs(a.markdown, b.markdown)
        if diff is not None:
            c["chars"] += len(diff)
            continue
        c["pages_length_changed"] += 1
        kept = [ln for ln in a.markdown.split("\n") if not re.fullmatch(r"\s*\d+\s*", ln)]
        now = [ln for ln in b.markdown.split("\n") if not re.fullmatch(r"\s*\d+\s*", ln)]
        c["lines_dropped"] += len(a.markdown.split("\n")) - len(b.markdown.split("\n"))
        one = _pairs("\n".join(kept), "\n".join(now))
        bad = one is None or any(None in map(dm.digit_value, p) for p in one)
        c["other"] += bad
        c["chars"] += 0 if one is None else len(one)
    return dict(sorted(c.items()))


def _agreement(path: Path, found: dm.Findings) -> list[str]:
    """G1's reading of every wrong own-map font: agreeing / compared non-digit entries."""
    out = []
    with fitz.open(path) as pdf:
        for font in sorted({e.font for e in found.wrong if e.evidence == "own"}):
            stream = next(e.tounicode for e in found.wrong if e.font == font)
            tmap = dm.parse_tounicode(pdf.xref_stream(stream) or b"")
            program = dm.font_program(pdf, font)
            assert program is not None
            n, same = dm.map_agreement(tmap, {}, dm.own_characters(program))
            out.append(f"{same}/{n}")
    return sorted(out)


def _resaved(path: Path, work: str, sha: str, on_pages: list[str], wrong: int) -> bool:
    """C1: the same document in other bytes (objects renumbered, streams recompressed) reads the same."""
    with fitz.open(path) as pdf:
        data = pdf.tobytes(garbage=3, deflate=True)
    with tempfile.NamedTemporaryFile(dir=work, suffix=".pdf") as fh:
        fh.write(data)
        fh.flush()
        got, pages, _cl = _parse(Path(fh.name), sha, "repair", work)
    stamp = got.digit_map or {}
    return pages == on_pages and stamp.get("entries_repaired", 0) == wrong


# --------------------------------------------------------------------------- T4
def end_to_end(path: Path, sha: str, mode: str, work: Path) -> dict[str, Any]:
    """parse -> normalize -> langdetect -> chunk of one file on the lane database, no model client; its rows are removed."""
    from sqlalchemy import text

    from km.common.config import load_config
    from km.common.db import get_engine
    from km.common.spanmap import read_canon_text, read_spanmap
    from km.ingest.chunk import ChunkHandler
    from km.ingest.langdetect import LangdetectHandler
    from km.ingest.normalize import NormalizeHandler
    from km.ingest.pagetext import read_pagetexts
    from km.orchestrator.core import Job, StageContext

    engine = get_engine()
    cfg = replace(load_config(), toml=_cfg(mode))
    with tempfile.TemporaryDirectory(dir=work) as td:
        raw, derived = Path(td) / "raw", Path(td) / "derived"
        (raw / sha[:2]).mkdir(parents=True)
        derived.mkdir()
        (raw / sha[:2] / f"{sha}.pdf").write_bytes(path.read_bytes())
        ctx = StageContext(
            config=cfg, llm=None, derived_dir=derived, raw_dir=raw, heartbeat=lambda: None
        )
        with engine.begin() as conn:
            db = str(conn.execute(text("SELECT current_database()")).scalar_one())
            if not db.startswith("km_test_"):
                raise RuntimeError(f"refused: the end-to-end leg runs on a lane database, not {db}")
            doc_id = conn.execute(
                text(
                    "INSERT INTO km.documents (sha256, filename, ext, source_type, authority_tier, language, status)"
                    " VALUES (:s, 'digit-map-kit.pdf', 'pdf', 'other', 2, 'und', 'processing') RETURNING doc_id"
                ),
                {"s": sha},
            ).scalar_one()
        d = {"d": doc_id}
        try:
            for stage, handler in (
                ("parse", P.ParseHandler()),
                ("normalize", NormalizeHandler()),
                ("langdetect", LangdetectHandler()),
                ("chunk", ChunkHandler()),
            ):
                job = Job(job_id=1, stage=stage, doc_id=doc_id, payload={}, attempts=1, priority=5)
                prep = handler.prepare(job, ctx)
                with engine.begin() as conn:
                    handler.commit(conn, job, ctx, prep)
            canon = read_canon_text(derived, sha)
            pages = {pt.page: pt.markdown for pt in read_pagetexts(derived, sha)}
            segments = read_spanmap(derived, sha).segments
            with engine.connect() as conn:
                meta, status = conn.execute(
                    text("SELECT meta, status::text FROM km.documents WHERE doc_id = :d"), d
                ).one()
                chunks = conn.execute(
                    text(
                        "SELECT kind::text, char_start, char_end, text FROM km.chunks WHERE doc_id = :d ORDER BY seq"
                    ),
                    d,
                ).all()
                regions = conn.execute(
                    text("SELECT count(*) FROM km.doc_regions WHERE doc_id = :d"), d
                ).scalar_one()
        finally:
            with engine.begin() as conn:
                for table in ("jobs", "chunks", "doc_regions", "documents"):
                    conn.execute(text(f"DELETE FROM km.{table} WHERE doc_id = :d"), d)
                for sql in (
                    "DELETE FROM km.audit_log WHERE ref->>'doc_id' = :s",
                    "DELETE FROM km.degradations WHERE subject_id = :s",
                ):
                    conn.execute(text(sql), {"s": str(doc_id)})
    return {
        "canon": canon,
        "status": status,
        "repaired": (meta.get("digit_map") or {}).get("entries_repaired"),
        "regions": regions,
        "spans": sum(
            canon[s.canon_start : s.canon_end]
            != pages[s.page][s.raw_start : s.raw_start + s.canon_end - s.canon_start]
            for s in segments
        ),
        "segments": len(segments),
        "chunks": [(k, a, b, t) for k, a, b, t in chunks],
    }


def t4_line(pre: str, path: Path, sha: str, work: Path) -> tuple[str, bool]:
    off, on = (end_to_end(path, sha, m, work) for m in ("off", "repair"))
    texts = [(k, t) for k, _a, _b, t in on["chunks"]]
    whole = sum(t in on["canon"] or k != "text" for k, t in texts)
    kinds = [dict(sorted(Counter(c[0] for c in r["chunks"]).items())) for r in (off, on)]
    ok = (
        off["repaired"] is None
        and on["repaired"] == CURED[pre]["entries"]
        and on["spans"] == off["spans"] == 0
        and bool(on["chunks"])
        and on["regions"] == off["regions"]
        and on["status"] == off["status"]
        and on["canon"] != off["canon"]
    )
    return (
        f"T4 file={pre} canon_chars_off={len(off['canon'])} canon_chars_on={len(on['canon'])} chunks_off={kinds[0]} "
        f"chunks_on={kinds[1]} chunk_texts_in_canon={whole}/{len(texts)} segments={on['segments']} "
        f"span_mismatches={on['spans']} entries_repaired={on['repaired']} regions_off={off['regions']} "
        f"regions_on={on['regions']} ok={_yn(ok)}",
        ok,
    )


# --------------------------------------------------------------------------- the verdict
def _yn(v: bool) -> str:
    return "yes" if v else "no"


def load_truth(directory: Path) -> dict[str, Any]:
    out = {}
    for pre, (name, pin) in TRUTH.items():
        data = (directory / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != pin:
            raise ValueError(f"truth file {name} is off its pin")
        out[pre] = json.loads(data)
    return out


def truth_runs(seqs: list) -> tuple[int, int, int]:
    """T3 on the object-level truth: the four-digit runs inside one drawn string."""
    n = said_bad = true_bad = 0
    for _page, _font, said, true in seqs:
        for m in re.finditer(r"[0-9?]+", true):
            t, s = m.group(0), said[m.start() : m.end()]
            if len(t) == 4 and t.isdigit() and s.isdigit():
                n += 1
                said_bad += int(s) >= 2101 or int(s) < 1000
                true_bad += int(t) >= 2101 or int(t) < 1000
    return n, said_bad, true_bad


def cured_lines(r: dict[str, Any], truth: dict[str, Any]) -> tuple[list[str], bool, bool]:
    pre, want, s = r["pre"], CURED[r["pre"]], r["stamp"]
    t1 = (s["fonts_wrong"], s["entries_repaired"], s["evidence"], s["refusals"]) == (
        want["fonts"],
        want["entries"],
        {want["evidence"]: want["entries"]},
        {},
    )
    expected: dict[int, Counter] = collections.defaultdict(Counter)
    for page, _font, _code, said, true, _src in truth["rows"]:
        expected[page][said + true] += 1
    pages = r["pairs"]
    lengths = sum(p is None for p in pages)
    got = {i + 1: Counter(_ascii(x) for x in p) for i, p in enumerate(pages) if p}
    chars = sum(sum(c.values()) for c in got.values())
    matched = got == dict(expected)
    t2 = (chars, len(got), lengths) == (want["chars"], want["pages"], 0) and matched
    runs = truth_runs(truth["seqs"])
    (n0, bad0), (n1, bad1) = r["tokens"]
    # the bar is on the repaired READ: no impossible number the fonts themselves do not name, and fewer than before
    t3 = runs == want["runs"] and bad1 <= runs[2] and (bad1 < bad0 or bad0 == 0)
    nondigit = sum(None in map(dm.digit_value, x) for p in pages if p for x in p)
    unchanged = r["digits"] - chars
    t6 = nondigit == 0 and r["digits"] == want["digits"] and r["space"][0] == r["space"][1]
    f = r["final"]
    lines = [
        f"T1 file={pre} fonts_wrong={s['fonts_wrong']} entries_repaired={s['entries_repaired']} evidence={s['evidence']} "
        f"refusals={sum(s['refusals'].values())} g1_agreement={','.join(r['g1']) or 'none'} ok={_yn(t1)}",
        f"T2 file={pre} pages={r['pages']} chars_changed={chars} pages_changed={len(got)} pages_length_changed={lengths} "
        f"pairs_equal_object_truth_page_by_page={_yn(matched)} ok={_yn(t2)}",
        f"T2-STORED file={pre} (after the parser's line rules, report-only) "
        + " ".join(f"{k}={v}" for k, v in f.items()),
        f"T3 file={pre} runs_in_one_string={runs[0]} impossible_as_text={runs[1]} impossible_as_fonts={runs[2]} | "
        f"page_text_tokens_off={n0} impossible={bad0} on={n1} impossible={bad1} ok={_yn(t3)}",
        f"T6 file={pre} digits={r['digits']} digits_unchanged={unchanged} changes_not_digit_to_digit={nondigit} "
        f"whitespace_codepoints_equal={_yn(r['space'][0] == r['space'][1])} rtl_cluster_pages={r['clusters'][0]} "
        f"rtl_cluster_tallies_equal={_yn(r['clusters'][1])} ok={_yn(t6 and r['clusters'][1])}",
    ]
    return lines, t1 and t2 and t3 and f["other"] == 0, t6 and r["clusters"][1]


def _ascii(pair: str) -> str:
    return "".join(str(dm.digit_value(c)) if dm.digit_value(c) is not None else "?" for c in pair)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--truth", type=Path, required=True)
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    out: list[str] = []
    files = sorted(
        (r["sha256"], r["path"])
        for r in json.loads(MANIFEST.read_text(encoding="utf-8"))["files"]
        if r.get("format") == "pdf"
    )
    truth = load_truth(args.truth)
    jobs = [(path, sha, str(args.work)) for sha, path in files]
    with ProcessPoolExecutor(min(args.workers, 8)) as pool:
        rows = list(pool.map(read_file, jobs))
    faults = [(r["pre"], r["fault"]) for r in rows if "fault" in r]
    out.append(
        f"ITEM-AUDIT pdfs={len(files)} sha256_verified={len(rows) - len(faults)} faults={len(faults)} "
        f"cured_files_present={sum(r['pre'] in CURED for r in rows)} truth_files_on_pin={len(truth)} "
        f"asset_sha256={dm.OUTLINES_SHA256} asset_outlines={len(dm.load_outlines().digits)}"
    )
    if faults or len(files) != PDFS:
        out.append(f"VERDICT arm=good NO READING faults={faults}")
        args.out.write_text("\n".join(out) + "\n", encoding="utf-8")
        return 3
    by = {r["pre"]: r for r in rows}
    others = [r for r in rows if r["pre"] not in CURED]
    out.append(
        f"COUNTS pdfs={len(rows)} pages={sum(r['pages'] for r in rows)} ocr_routed_pages={sum(r['ocr'] for r in rows)} "
        f"digit_entries={sum(r['entries'] for r in rows)} with_evidence={sum(r['entries_evidenced'] for r in rows)} "
        f"pdfs_with_an_undecided_font={sum(bool((r['stamp'] or {}).get('fonts_undecided')) for r in rows)}"
    )
    v1 = v3 = True
    paths = {sha[:8]: (Path(path), sha) for sha, path in files}
    for pre in CURED:
        lines, cured, inside = cured_lines(by[pre], truth[pre])
        t4, e2e = t4_line(pre, *paths[pre], args.work)
        out += [*lines, t4]
        v1 &= cured and e2e
        v3 &= inside
    bad = [
        r["pre"]
        for r in others
        if r["wrong"] or r["refused"] or not r["same"] or (r["stamp"] or {}).get("refused_pages")
    ]
    v2 = not bad
    out.append(
        f"T5 others={len(others)} pages={sum(r['pages'] for r in others)} wrong_entries={sum(r['wrong'] for r in others)} "
        f"refusals={sum(r['refused'] for r in others)} marked_pages={sum(len((r['stamp'] or {}).get('refused_pages', [])) for r in others)} "
        f"parser_output_identical={sum(r['same'] for r in others)} ok={_yn(v2)}"
    )
    for pre, why in NEGATIVES.items():
        r = by[pre]
        s = r["stamp"] or {}
        out.append(
            f"T5-NEGATIVE file={pre} why={why} fonts={s.get('fonts', 0)} verified={s.get('fonts_verified', 0)} "
            f"undecided={s.get('fonts_undecided', 0)} refusals={r['refused']} identical={_yn(r['same'])} "
            f"unscoped_g1_would_refuse={r['g1_unscoped']}"
        )
    plants = [r["plant"] for r in others if r["plant"]]
    v4 = bool(plants)
    old = unrepaired = late_plants = 0
    for variant in VARIANTS:
        c = Counter()
        for p in plants:
            got = p[variant]
            c["codes"] += got["codes"]
            c["damaged"] += got["damaged"]
            c["visible"] += got["damaged"] > 0
            for k in ("exact", "restored", "counted", "old_parser", "unrepaired", "late"):
                c[k] += got[k]
            c["collide"] += got["collisions"] > 0
        ok = c["exact"] == c["restored"] == c["counted"] == len(plants)
        ok &= variant != "many_to_one" or c["collide"] == len(plants)
        v4 &= ok
        if variant == "next":
            old, unrepaired, late_plants = c["old_parser"], c["unrepaired"], c["late"]
        out.append(
            f"T7 plant={variant} files={len(plants)} pages={sum(p['pages'] for p in plants)} planted_entries={c['codes']} "
            f"files_with_two_glyphs_on_one_digit={c['collide']} characters_damaged={c['damaged']} visible_in={c['visible']} named_exactly={c['exact']} "
            f"restored_byte_for_byte={c['restored']} self_check_counts_equal={c['counted']} ok={_yn(ok)}"
        )
    resaved = [r for r in rows if "resaved" in r]
    out.append(
        f"C1-IRRELEVANT-PAIRS the same document in other bytes (renumbered, recompressed): files={len(resaved)} "
        f"same_reading={sum(r['resaved'] for r in resaved)} normalisation=none"
    )
    changed = sum(len(p) for r in rows if r["pre"] in CURED for p in r["pairs"] if p)
    out.append(
        f"ATTRIBUTION characters_changed_in_300_files={changed} at_wrong_map_entries={changed if v1 else 'NOT SHOWN'} "
        f"elsewhere={sum(not r['same'] for r in others)}"
    )
    flagged = [r for r in others if r["g1_unscoped"]]
    late = {pre: by[pre]["late"] for pre in CURED}
    arms = {
        "good": (v1, v2, v3, v4),
        "lever_off": (
            all(by[p]["lever_off"] == CURED[p]["chars"] for p in CURED),
            v2,
            v3,
            unrepaired == len(plants),
        ),
        "late_repair": (
            all(n == CURED[p]["chars"] for p, (n, _w) in late.items()),
            v2,
            v3,
            late_plants == len(plants),
        ),
        "first_parser": (v1, v2, v3, old == len(plants)),
        "unscoped_g1": (v1, not flagged, v3, v4),
    }
    out.append(
        f"ARM lever_off characters_changed={[by[p]['lever_off'] for p in CURED]} "
        f"plants_restored={unrepaired} of {len(plants)} (the plants no page draws)"
    )
    out.append(
        f"ARM late_repair characters_changed={[n for n, _w in late.values()]} self_check_says={sorted({str(w) for _n, w in late.values()})} "
        f"plants_restored={late_plants} of {len(plants)}"
    )
    out.append(f"ARM first_parser plants_named_exactly={old} of {len(plants)}")
    out.append(
        f"ARM unscoped_g1 clean_fonts_refused={sum(r['g1_unscoped'] for r in flagged)} clean_files={sorted(r['pre'] for r in flagged)}"
    )
    for arm, fields in arms.items():
        word = "PASS" if all(fields) else "FAIL"
        marks = " ".join(f"V{i}={_yn(f)}" for i, f in enumerate(fields, 1))
        out.append(f"VERDICT arm={arm} {marks} {word}")
    good = all(arms["good"])
    bad_fail = all(not all(f) for a, f in arms.items() if a != "good")
    n_bad = sum(not all(f) for a, f in arms.items() if a != "good")
    out.append(
        f"C3-KNOWN-BAD arms={len(arms) - 1} reading_the_wrong_way={len(arms) - 1 - n_bad} {'FAIL' if bad_fail else 'UNSHOWN'}"
    )
    out.append("STAGING model_calls=0 labels=0 files=read-only C0-C2 at zero model cost")
    args.out.write_text("\n".join(out) + "\n", encoding="utf-8")
    return 0 if good and bad_fail else 1


if __name__ == "__main__":
    os.environ.setdefault("KM_GATEWAY_LEDGER_REFUSE_DEFAULT", "1")
    raise SystemExit(main())
