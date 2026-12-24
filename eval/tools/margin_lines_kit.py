"""OI-1238 deterministic TEST KIT for the document gate of the PDF margin-line-number rule (R-147-13, two directions).

Card: eval/reports/session-147/lanes/s147-oi1238/CARD-OI1238.txt. FORM (SENS.02): DETERMINISTIC: files in, lines out; no
sampled, model or reader noise. ZERO model calls, no database.

    PYTHONPATH=$PWD/src python eval/tools/margin_lines_kit.py --extra FILE --extra FILE --work DIR --out RUN.out [--workers 8]

``--extra`` names the two line-numbered documents of OI-167 that stand outside the corpus manifest (read by their sha256,
pinned below). ``--work`` is a local-only directory for derived files.

TODAY = the rule before OI-1238 (every document gets it). Its stored page texts were read on main 49266ea31 before the rule
changed and are pinned below by sha256; the arm ``always_strip`` must reproduce them, so "today" needs no second checkout.

VERDICT RULE (pinned in the card before the run; every field must hold for PASS; every bar is zero-allowance):
  V1 KEEP    the three line-numbered documents: the pages are today's byte for byte, and the rule still drops today's lines.
  V2 REGAIN  the files that lose lines today and are not line-numbered: every line comes back, as pinned per file, and the
             new pages are today's with bare-number lines put back and nothing else (digit-map lever off: 28 files; its
             "repair": one more file).
  V3 SAME    every other manifest PDF: today's pages byte for byte.
  V4 PLANT   synthetic PDFs of the shapes the corpus lacks, through parse_pdf: each reads as pinned, the accepted misses
             (a margin number that stays) and the one accepted loss printed as such.
  V5 LEVERS  with the paragraph join on ("adjacent") every file reads the same gate and the same dropped lines.
  NO READING (a fault): a file missing or with another sha256, ``always_strip`` off today's pins, a worker error.
D-3012 (D-IMPL-438): the arm ``good`` is production's whole rule: the document gate, then only the runs that COUNT the lines
(``parse.margin_number_lines``). The other arms are text-only controls: their gate, then every run of the page.
Known-bad arms (C3): always_strip (today's rule; V2), never_strip (the rule removed; V1), one_page (a gate that one page
opens; V2), count_only (three numbered pages with no share of the document, the first proposal; V4). Counts and sha256
prefixes only (LANE.09); the output is byte-deterministic.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import tempfile
import uuid
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any, NamedTuple
from unittest import mock

import digit_map_kit as dk
import fitz

from km.ingest import parse as P
from km.ingest import pdf_paragraphs as pj

PDFS = 300
#: sha256 over the sorted "<prefix> <sha256 of the pages>" lines of the 300 files as main 49266ea31 stores them (lever off).
TODAY_ALL = "86c545ac40a6ccd0d1b330661db9e26352be8380794d08bc0a4efc8c870f44f6"


class Numbered(NamedTuple):
    sha256: str
    pages: int
    numbered: int
    lines: int
    today: str


#: V1: the three line-numbered documents (OI-167); the last two stand outside the manifest (``--extra``).
NUMBERED = {
    "bf02bbc6": Numbered(
        "bf02bbc6a2a7e81ad0f07dfbe990883a23328bea85e6e7dcc880649390915f86",
        37,
        33,
        1355,
        "06ea4ebbb5fea513de138da84e15be3096fd279be11526cf7451628a37f130b7",
    ),
    "2648df10": Numbered(
        "2648df100ed3851898872082cd8c90bb26915285587a68bf8a6f3c0c9bea847f",
        32,
        29,
        1309,
        "9a81c22faa8824d1d6e0d6d81fcba12e87acac191c3d091c421ec8dbe4a99bb8",
    ),
    "833e218c": Numbered(
        "833e218c8416266ee599bfa216046d63ec72d312b0364ca3b315472921e2dc78",
        223,
        190,
        5416,
        "79ac528b1d1cd2416bdfd9583945af62b78dceac5114eb65e891bd38a4e3647a",
    ),
}
#: V2: the lines today's rule takes from every other file (digit-map lever off), and the one state that differs under "repair".
REGAIN = {
    "053fd8c4": 5, "0f36cb87": 54, "10333d72": 45, "137e97b9": 77, "1d8f7768": 86, "1f207e7a": 11, "20e95aad": 16,
    "2d50560b": 6, "2e84aa06": 5, "320ccc10": 5, "3a0cff6c": 168, "3b01cadc": 5, "4232fd15": 11, "500aa0ae": 12,
    "50d4611c": 5, "57afb862": 29, "5c841f2c": 7, "5e43d427": 12, "622f4c70": 6, "8f14d0e8": 8, "a4a3e083": 12,
    "a9a5bc8d": 96, "b1a11b6a": 174, "bc428fbb": 27, "bcdd039a": 10, "cc9aa482": 27, "d716214a": 10, "d8f7f59b": 11,
}  # fmt: skip
REGAIN_REPAIR = {"053fd8c4": 5, "126f1b3a": 0, "c00f15a2": 11}

Gate = Callable[[Iterable[str]], bool]


def _pages_numbered(texts: Iterable[str]) -> int:
    return sum(P._is_line_numbered_page(t) for t in texts)


GATES: dict[str, Gate] = {
    "good": P.is_line_numbered_document,
    "always_strip": lambda _texts: True,
    "never_strip": lambda _texts: False,
    "one_page": lambda texts: _pages_numbered(texts) >= 1,
    "count_only": lambda texts: _pages_numbered(texts) >= P._LINE_NUMBERED_MIN_PAGES,
}


# --------------------------------------------------------------------------- production's parse
def read(
    path: Path, sha: str, work: str, digit: str = "off", join: str = "off"
) -> tuple[list[P.PageText], list[str], int]:
    """Native pages before the rules, final texts, and the denominator-only OCR count."""
    before: list[P.PageText] = []
    extra = 0
    rules = P._apply_line_artifact_rules

    def keep(pagetexts: list[P.PageText], *, newly_routed: int = 0) -> list[P.PageText]:
        nonlocal extra
        extra = newly_routed
        before.extend(pagetexts)
        return rules(pagetexts, newly_routed=extra)

    cfg = dk._cfg(digit)
    cfg[pj.LEVER_TABLE] = {"join": join}
    doc = P.DocInfo(uuid.UUID(int=0), sha, "pdf", "other", {}, "f.pdf")
    with (
        tempfile.TemporaryDirectory(dir=work) as derived,
        mock.patch.object(P, "_apply_line_artifact_rules", keep),
    ):
        got = P.parse_pdf(path, doc, Path(derived), cfg, lambda: None)
    return before, [pt.markdown for pt in got.pagetexts], extra


def under(gate: str, before: list[P.PageText], newly_routed: int = 0) -> list[str]:
    """The final page texts of an arm: ``good`` = production's rule, else the arm's gate and then every run of a page."""
    if gate == "good":
        return [
            pt.markdown for pt in P._apply_line_artifact_rules(before, newly_routed=newly_routed)
        ]
    texts = [pt.markdown for pt in before]
    if GATES[gate](texts):
        texts = [P.strip_margin_line_numbers(t) for t in texts]
    vocab = P.doc_vocabulary(texts)
    return [P.dehyphenate(t, vocab) for t in texts]


def digest(pages: Sequence[str]) -> str:
    return hashlib.sha256("\x00".join(pages).encode()).hexdigest()


def put_back(today: Sequence[str], now: Sequence[str]) -> tuple[int, int]:
    """(bare-number lines ``now`` has and ``today`` has not, every other edit between the two): exact text, no folding."""
    lines = other = 0
    for a, b in zip(today, now, strict=True):
        if a == b:
            continue
        x, y = a.split("\n"), b.split("\n")
        for tag, _i, _j, k, m in difflib.SequenceMatcher(None, x, y, autojunk=False).get_opcodes():
            if tag == "insert" and all(P._BARE_NUMBER_LINE_RE.match(ln) for ln in y[k:m]):
                lines += m - k
            elif tag != "equal":
                other += 1
    return lines, other


def spaced(before: list[P.PageText]) -> list[P.PageText]:
    """C1: every bare-number line with other whitespace code points around its number."""
    pads = (" ", "\t", " ", " ", "　")

    def one(text: str) -> str:
        return "\n".join(
            pads[i % 5] + ln.strip() + pads[(i + 1) % 5] if P._BARE_NUMBER_LINE_RE.match(ln) else ln
            for i, ln in enumerate(text.split("\n"))
        )

    return [pt.model_copy(update={"markdown": one(pt.markdown)}) for pt in before]


def other_bytes(path: Path) -> tuple[bool, bytes]:
    """C1: the same document in other bytes: objects renumbered and streams recompressed, or (a file whose damaged xref
    MuPDF reads and cannot write) a comment after its end. The flag says which."""
    with fitz.open(path) as pdf:
        try:
            return True, pdf.tobytes(garbage=3, deflate=True)
        except fitz.mupdf.FzErrorFormat:
            return False, path.read_bytes() + b"\n% another copy\n"


def dropped(before: list[P.PageText], gate: str, newly_routed: int = 0) -> int:
    """Bare-number lines the arm takes from the pages (counted directly)."""
    if gate == "good":
        return sum(map(len, P.margin_number_lines(before, newly_routed=newly_routed)[0].values()))
    texts = [pt.markdown for pt in before]
    if not GATES[gate](texts):
        return 0
    return sum(t.count("\n") - P.strip_margin_line_numbers(t).count("\n") for t in texts)


# --------------------------------------------------------------------------- one file
def read_file(job: tuple[str, str, str]) -> dict[str, Any]:
    path, sha, work = Path(job[0]), job[1], job[2]
    pre = sha[:8]
    res: dict[str, Any] = {"pre": pre}
    try:
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != sha:
            return {**res, "fault": "file"}
        before, now, extra = read(path, sha, work)
        texts = [pt.markdown for pt in before]
        today = under("always_strip", before)
        res |= {
            "pages": len(texts),
            "newly_routed": extra,
            "numbered": _pages_numbered(texts),
            "today": digest(today),
            "now": digest(now),
            "arms": {
                g: (digest(under(g, before, extra)), dropped(before, g, extra)) for g in GATES
            },
            "back": put_back(today, now),
        }
        joined, _now, join_extra = read(path, sha, work, join=pj.JOIN_ADJACENT)
        res["join"] = {g: dropped(joined, g, join_extra) for g in GATES}
        res["join_numbered"] = _pages_numbered(pt.markdown for pt in joined)
        if pre in REGAIN_REPAIR:
            cured, cured_now, _cured_extra = read(path, sha, work, digit="repair")
            res["repair"] = (
                put_back(under("always_strip", cured), cured_now),
                dropped(cured, "always_strip"),
            )
        if pre in NUMBERED or pre in REGAIN:
            res["renumbered"], data = other_bytes(path)
            with tempfile.NamedTemporaryFile(dir=work, suffix=".pdf") as fh:
                fh.write(data)
                fh.flush()
                res["resaved"] = read(Path(fh.name), sha, work)[1] == now
            res["spaced"] = dropped(spaced(before), "good", extra) == dropped(before, "good", extra)
    except Exception as exc:  # noqa: BLE001 — a fault is a NO READING with the file named, never a skipped file
        res["fault"] = type(exc).__name__
    return res


# --------------------------------------------------------------------------- V4: the shapes the corpus lacks
_WORDS = (
    "lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor incididunt ut labore et dolore magna "
    "aliqua enim minim veniam quis nostrud exercitation ullamco laboris nisi aliquip commodo consequat duis aute irure"
).split()
_FA = "این یک سطر آزمایشی از متن فارسی است که در حاشیه آن شماره سطر چاپ شده است"
_FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def _text(i: int, width: int) -> str:
    words: list[str] = []
    while len(" ".join(words)) < width:
        words.append(_WORDS[(i * 7 + len(words)) % len(_WORDS)])
    return " ".join(words)[:width].rstrip()


def _put(page: fitz.Page, x: float, row: int, text: str) -> None:
    page.insert_text((x, 60 + 22 * row), text, fontname="cour", fontsize=9)


def _margin(
    starts: Sequence[int | None],
    *,
    rows: int = 30,
    x: float = 40,
    every: int = 1,
    columns: int = 1,
    block: bool = False,
    script: str = "latin",
    dressed: bool = False,
) -> bytes:
    """One page per entry of ``starts``: ``rows`` text lines, numbered from that value in the margin (None = no numbers).
    ``dressed``: an ordinary page: a running head, a rule under it, a ruled margin, a bare page number at the foot, short
    last lines of paragraphs and a numbered blank line."""
    doc = fitz.open()
    for p, start in enumerate(starts):
        page = doc.new_page()
        numbers = [] if start is None else [(r, start + r) for r in range(rows)]
        if block:  # two text blocks at a tight pitch: the whole number column, then the whole body
            body = [_text(p * 100 + r * 3, 76) for r in range(rows)]
            for left, column in ((x, [str(n) for _r, n in numbers]), (80, body)):
                page.insert_text((left, 60), column, fontname="cour", fontsize=9, lineheight=11 / 9)
            continue
        if dressed:
            page.insert_text((80, 30), "Draft of the rules", fontname="cour", fontsize=9)
            page.draw_line((80, 36), (520, 36))
            page.draw_line((70, 30), (70, 780))
            page.insert_text((290, 810), str(701 + p), fontname="cour", fontsize=9)
        for r in range(rows):
            if dressed and r == 12:
                continue
            if script == "fa":
                y = 46 + 22 * r
                page.insert_htmlbox(
                    fitz.Rect(90, y, 480, y + 20), f'<p dir="rtl" style="font-size:10px">{_FA}</p>'
                )
            for c in range(columns):
                if script != "fa":
                    _put(
                        page,
                        80 + c * 240,
                        r,
                        _text(
                            p * 100 + r * 3 + c,
                            38 if columns > 1 else 18 if dressed and r % 8 == 5 else 76,
                        ),
                    )
        for r, n in numbers:
            if n % every:
                continue
            if script == "fa":
                y = 46 + 22 * r
                page.insert_htmlbox(
                    fitz.Rect(530, y, 570, y + 20),
                    f'<p dir="rtl" style="font-size:10px">{str(n).translate(_FA_DIGITS)}</p>',
                )
            else:
                _put(page, x, r, str(n))
    return bytes(doc.tobytes())


def _content(kinds: Sequence[str]) -> bytes:
    """One page per entry: body / years (a chart's axis) / register (number, name) / rows (number, name, value) / notes /
    by_year (a year, what happened)."""
    doc = fitz.open()
    note = row = 0
    for p, kind in enumerate(kinds):
        page = doc.new_page()
        body = {"body": 30, "years": 10, "register": 0, "rows": 0, "notes": 12, "by_year": 0}[kind]
        for r in range(body):
            _put(page, 80, r, _text(p * 100 + r, 76))
        if kind == "years":
            for i, year in enumerate(range(1990, 2010)):
                page.insert_text((40 + 26 * i, 400), str(year), fontname="cour", fontsize=7)
        if kind == "by_year":
            for r in range(25):
                _put(page, 60, r, str(1990 + r))
                _put(page, 110, r, _text(p * 100 + r, 70))
        if kind in ("register", "rows"):
            for r in range(30):
                row += 1
                _put(page, 60, r, str(row))
                _put(page, 140, r, _text(row * 3, 30))
                if kind == "rows":
                    _put(page, 400, r, f"{row * 7 % 90}.{row % 10} kg")
        if kind == "notes":
            for r in range(16):
                note += 1
                _put(page, 60, 14 + r, str(note))
                _put(page, 110, 14 + r, _text(note * 5, 50))
    return bytes(doc.tobytes())


class Plant(NamedTuple):
    build: Callable[[], bytes]
    #: what the rule is meant to do with it, then (lines today's rule drops, lines the gated rule drops)
    meant: str
    today: int
    now: int
    #: bare-number lines that rightly stay on pages whose margin numbers go (a page number)
    left: int = 0


PLANTS: dict[str, Plant] = {
    # printed margin line numbers: they go
    "numbered_through_the_document": Plant(lambda: _margin([1, 31, 61, 91]), "strip", 120, 120),
    "numbered_from_1_on_each_page": Plant(lambda: _margin([1] * 4, rows=25), "strip", 100, 100),
    "numbers_in_the_right_margin": Plant(lambda: _margin([1] * 4, x=550), "strip", 120, 120),
    "right_to_left_page_persian_digits": Plant(
        lambda: _margin([1] * 4, script="fa"), "strip", 120, 120
    ),
    "an_unnumbered_annex_of_4_in_10": Plant(
        lambda: _margin([1 + 30 * i for i in range(6)] + [None] * 4), "strip", 180, 180
    ),
    "an_ordinary_page_with_head_foot_rules_and_short_lines": Plant(
        lambda: _margin([1 + 25 * i for i in range(4)], rows=25, dressed=True), "strip", 100, 100, 4
    ),
    # content: it stays
    "years_beside_their_text_on_every_page": Plant(
        lambda: _content(["by_year"] * 4), "keep", 100, 0
    ),
    "a_chart_of_years_on_every_page": Plant(lambda: _content(["years"] * 4), "keep", 80, 0),
    "a_long_manual_with_3_numbered_tables": Plant(
        lambda: _content(["body"] * 5 + ["register"] * 3 + ["body"] * 5), "keep", 90, 0
    ),
    "a_table_of_3_columns_on_every_page": Plant(lambda: _content(["rows"] * 4), "keep", 120, 0),
    "footnotes_on_2_pages_in_5": Plant(
        lambda: _content(["body", "notes", "body", "notes", "body"]), "keep", 32, 0
    ),
    # margin numbers the gate leaves in: the accepted misses
    "numbers_on_every_5th_line_only": Plant(lambda: _margin([1] * 4, every=5), "miss", 0, 0),
    "two_columns_of_text": Plant(lambda: _margin([1] * 4, columns=2), "miss", 120, 0),
    "a_document_of_2_pages": Plant(lambda: _margin([1, 31]), "miss", 60, 0),
    "fewer_than_15_lines_a_page": Plant(lambda: _margin([1] * 5, rows=12), "miss", 60, 0),
    "the_numbers_drawn_as_one_block": Plant(lambda: _margin([1] * 4, block=True), "miss", 120, 0),
    "4_numbered_pages_in_10": Plant(
        lambda: _margin([1 + 30 * i for i in range(4)] + [None] * 6), "miss", 120, 0
    ),
    # content that counts from 1 like a margin: the accepted loss
    "a_register_of_2_columns_on_every_page": Plant(
        lambda: _content(["register"] * 4), "loss", 120, 120
    ),
}


def plant(name: str, work: str) -> dict[str, Any]:
    with tempfile.NamedTemporaryFile(dir=work, suffix=".pdf") as fh:
        fh.write(PLANTS[name].build())
        fh.flush()
        before, now, extra = read(Path(fh.name), "0" * 64, work)
    return {
        "pages": len(before),
        "numbered": _pages_numbered(pt.markdown for pt in before),
        "arms": {g: dropped(before, g, extra) for g in GATES},
        "final": now == under("good", before, extra),
        "left": sum(1 for t in now for ln in t.split("\n") if P._BARE_NUMBER_LINE_RE.match(ln)),
    }


def plant_ok(name: str, got: dict[str, Any], arm: str = "good") -> bool:
    want = PLANTS[name]
    ok = got["arms"]["always_strip"] == want.today and got["arms"][arm] == want.now
    return ok and got["final"] and (want.meant != "strip" or got["left"] == want.left)


# --------------------------------------------------------------------------- the verdict
def _yn(v: bool) -> str:
    return "yes" if v else "no"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--extra", type=Path, action="append", required=True)
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    out: list[str] = []
    manifest = sorted(
        (r["sha256"], r["path"])
        for r in json.loads(dk.MANIFEST.read_text(encoding="utf-8"))["files"]
        if r.get("format") == "pdf"
    )
    inside = {sha[:8] for sha, _p in manifest}
    extra = {hashlib.sha256(p.read_bytes()).hexdigest(): str(p) for p in args.extra if p.is_file()}
    owed = [(n.sha256, extra.get(n.sha256, "")) for k, n in NUMBERED.items() if k not in inside]
    with ProcessPoolExecutor(min(args.workers, 8)) as pool:
        rows = list(pool.map(read_file, [(p, s, str(args.work)) for s, p in manifest + owed]))
        plants = dict(
            zip(PLANTS, pool.map(plant, PLANTS, [str(args.work)] * len(PLANTS)), strict=True)
        )
    faults = [(r["pre"], r["fault"]) for r in rows if "fault" in r]
    by = {r["pre"]: r for r in rows}
    today_all = "not read"
    if not faults:
        lines = "\n".join(f"{r['pre']} {r['today']}" for r in rows if r["pre"] in inside)
        today_all = hashlib.sha256(lines.encode()).hexdigest()
    on_pin = today_all == TODAY_ALL and all(
        by[k].get("today") == n.today for k, n in NUMBERED.items()
    )
    out.append(
        f"ITEM-AUDIT manifest_pdfs={len(manifest)} outside_the_manifest={len(owed)} sha256_verified={len(rows) - len(faults)} "
        f"faults={len(faults)} todays_pages_on_pin={_yn(on_pin)} (all {len(inside)} files + {len(NUMBERED)} line-numbered)"
    )
    if faults or len(manifest) != PDFS or not on_pin:
        out.append(f"VERDICT arm=good NO READING faults={faults} today_all={today_all}")
        args.out.write_text("\n".join(out) + "\n", encoding="utf-8")
        return 3
    rest = [r for r in rows if r["pre"] not in NUMBERED and r["pre"] not in REGAIN]
    out.append(
        f"COUNTS pdfs={len(rows)} native_pages={sum(r['pages'] for r in rows)} line_numbered={len(NUMBERED)} "
        f"losing_lines_today={len(REGAIN)} others={len(rest)} "
        f"lines_dropped_today={sum(r['arms']['always_strip'][1] for r in rows)} now={sum(r['arms']['good'][1] for r in rows)}"
    )

    def fields(arm: str) -> tuple[bool, bool, bool, bool, bool]:
        v1 = all(
            (r["pages"], r["numbered"], r["arms"][arm][1], r["arms"][arm][0])
            == (n.pages, n.numbered, n.lines, n.today)
            for k, n in NUMBERED.items()
            for r in (by[k],)
        )
        v2 = all(by[k]["arms"][arm][1] == 0 for k in REGAIN)
        v3 = all(r["arms"][arm][0] == r["today"] for r in rest)
        v4 = all(plant_ok(k, plants[k], arm) for k in PLANTS)
        v5 = all(r["join"][arm] == r["arms"][arm][1] for r in rows)
        if arm == "good":  # the wired parse itself, not the arm's replay of its last step
            v1 &= all(by[k]["now"] == n.today for k, n in NUMBERED.items())
            v2 &= all(by[k]["back"] == (n, 0) for k, n in REGAIN.items())
            v2 &= all(by[k]["repair"] == ((n, 0), n) for k, n in REGAIN_REPAIR.items())
            v3 &= all(r["now"] == r["today"] for r in rest)
            v5 &= all(r["join_numbered"] == r["numbered"] for r in rows)
        return v1, v2, v3, v4, v5

    good = fields("good")
    for k, n in NUMBERED.items():
        r = by[k]
        out.append(
            f"V1 file={k} in_manifest={_yn(k in inside)} native_pages={r['pages']} line_numbered_pages={r['numbered']} "
            f"share={r['numbered'] / r['pages']:.3f} lines_dropped={r['arms']['good'][1]} pages_byte_identical_to_today={_yn(r['now'] == n.today)}"
        )
    for k, n in REGAIN.items():
        r = by[k]
        out.append(
            f"V2 file={k} native_pages={r['pages']} line_numbered_pages={r['numbered']} lines_lost_today={r['arms']['always_strip'][1]} "
            f"lines_back={r['back'][0]} other_edits={r['back'][1]} ok={_yn(r['back'] == (n, 0))}"
        )
    for k, n in REGAIN_REPAIR.items():
        (back, other), lost = by[k]["repair"]
        out.append(
            f"V2-DIGIT-MAP-REPAIR file={k} lines_lost_today={lost} lines_back={back} other_edits={other} ok={_yn((back, other, lost) == (n, 0, n))}"
        )
    off_lines = sum(by[k]["back"][0] for k in REGAIN)
    on_lines = off_lines + sum(by[k]["repair"][0][0] - by[k]["back"][0] for k in REGAIN_REPAIR)
    out.append(
        f"V2-TOTAL digit_map_off files={len(REGAIN)} lines_back={off_lines} | digit_map_repair "
        f"files={len(set(REGAIN) | {k for k, n in REGAIN_REPAIR.items() if n})} lines_back={on_lines} ok={_yn(good[1])}"
    )
    top = max(
        rest + [by[k] for k in REGAIN], key=lambda r: (r["numbered"] / max(1, r["pages"]), r["pre"])
    )
    out.append(
        f"V3 others={len(rest)} pages_byte_identical_to_today={sum(r['now'] == r['today'] for r in rest)} "
        f"highest_share_of_line_numbered_pages_outside_V1={top['numbered']}/{top['pages']} file={top['pre']} ok={_yn(good[2])}"
    )
    for k, want in PLANTS.items():
        g = plants[k]
        out.append(
            f"V4 plant={k} meant={want.meant} pages={g['pages']} line_numbered_pages={g['numbered']} "
            f"dropped_today={g['arms']['always_strip']} dropped_now={g['arms']['good']} number_lines_left={g['left']} ok={_yn(plant_ok(k, g))}"
        )
    out.append(
        f"V5 join=adjacent files={len(rows)} same_line_numbered_pages={sum(r['join_numbered'] == r['numbered'] for r in rows)} "
        f"same_lines_dropped={sum(r['join']['good'] == r['arms']['good'][1] for r in rows)} ok={_yn(good[4])}"
    )
    seen = [r for r in rows if "resaved" in r]
    c1 = all(r["resaved"] and r["spaced"] for r in seen)
    out.append(
        f"C1-IRRELEVANT-PAIRS files={len(seen)} same_pages_in_other_bytes={sum(r['resaved'] for r in seen)} "
        f"(renumbered={sum(r['renumbered'] for r in seen)}, a damaged file only lengthened={sum(not r['renumbered'] for r in seen)}) "
        f"same_lines_with_other_whitespace_codepoints={sum(r['spaced'] for r in seen)} normalisation=none"
    )
    out.append(
        f"ATTRIBUTION edits_in_{len(rows)}_files={sum(sum(r['back']) for r in rows)} bare_number_lines_put_back={sum(r['back'][0] for r in rows)} "
        f"any_other_edit={sum(r['back'][1] for r in rows)}"
    )
    bad = 0
    for arm in GATES:
        f = good if arm == "good" else fields(arm)
        bad += arm != "good" and not all(f)
        marks = " ".join(f"V{i}={_yn(v)}" for i, v in enumerate(f, 1))
        wrong = [k for k in PLANTS if not plant_ok(k, plants[k], arm)]
        lost = sum(by[k]["arms"][arm][1] for k in REGAIN)
        kept = sum(n.lines - by[k]["arms"][arm][1] for k, n in NUMBERED.items())
        out.append(
            f"VERDICT arm={arm} {marks} content_lines_lost={lost} margin_numbers_left_in={kept} plants_wrong={len(wrong)} "
            f"{'PASS' if all(f) else 'FAIL'}"
        )
    out.append(
        f"C3-KNOWN-BAD arms={len(GATES) - 1} reading_the_wrong_way={len(GATES) - 1 - bad} "
        f"{'FAIL' if bad == len(GATES) - 1 else 'UNSHOWN'}"
    )
    out.append(
        "STAGING model_calls=0 labels=0 database=none files=read-only C0-C2 at zero model cost"
    )
    args.out.write_text("\n".join(out) + "\n", encoding="utf-8")
    return 0 if all(good) and c1 and bad == len(GATES) - 1 else 1


if __name__ == "__main__":
    raise SystemExit(main())
