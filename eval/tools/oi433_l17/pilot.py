"""OI-433 L17 kit — the RATER PILOT, a smoke test (Fable FULL review MINOR-14, re-review M-c): rendered MADE-UP tables
with DECLARED truth, built into 1-2 real shards for the confined rater type, so the rater's reading of a page image can be
checked against truth before ING-2. Builds only; it NEVER dispatches (the controller does); nothing here is corpus text.
It is a smoke test, not a calibration: unreadable images or schema failures -> STOP; measured rates (verdict flip,
false wrong fill, missed wrong fill, missed plant) above the assumed ones -> re-simulate before the PREREG. Two tables
carry a wrong fill in the grid view with NO planted twin (unaided sensitivity); every table has its box (a crop).

    python eval/tools/oi433_l17/pilot.py build --run-root <dir> --private <dir outside the run root and checkouts>
    python eval/tools/oi433_l17/pilot.py score --run-root <dir> --private <dir>     # after the dispatch + audit

``build``: each made-up table (HTML = the printed truth) is DRAWN as a page image (merged cells drawn merged), carried as
a synthetic L-433 emission through the REAL replay (three arms) and the REAL instrument (views, planted views, prompts,
rubric); the oracle answers (each view against the declared truth, synthetic.oracle_answers) go to
``<private>/pilot-truth.json``. ``score``: after the rater wrote its outputs and ``instrument.py audit`` passed, the
per-question agreement with the truth (labels, misplaced lists, planted rows) — counts only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from km.common.jsonl import jsonl_lines

FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")

#: The pilot's made-up tables (9): grouped merged bodies (2-4 groups), a <thead> table, a single group with another
#: printed label, a header-only span table, a ragged (fallback) table, and (D-207 MINOR-4) a RIGHT-TO-LEFT merged-body
#: table, drawn mirrored (its first logical column on the right) with shaped Persian text.
PILOT_TABLES = (
    "<table><tr><td>Region</td><td>Site</td><td>Output</td></tr>"
    '<tr><td rowspan="3">North</td><td>Alder</td><td>120</td></tr><tr><td>Birch</td><td>95</td></tr>'
    '<tr><td>Cedar</td><td>88</td></tr><tr><td rowspan="2">South</td><td>Dune</td><td>140</td></tr>'
    "<tr><td>Elm</td><td>77</td></tr></table>",
    "<table><thead><tr><td>Class</td><td>Code</td><td>Limit</td><td>Unit</td></tr></thead><tbody>"
    '<tr><td rowspan="2">Steel</td><td>S1</td><td>350</td><td>MPa</td></tr><tr><td>S2</td><td>420</td><td>MPa</td></tr>'
    '<tr><td rowspan="2">Alloy</td><td>A7</td><td>290</td><td>MPa</td></tr><tr><td>A9</td><td>310</td><td>MPa</td></tr>'
    '<tr><td rowspan="2">Polymer</td><td>P3</td><td>60</td><td>MPa</td></tr><tr><td>P4</td><td>75</td><td>MPa</td></tr>'
    "</tbody></table>",
    "<table><tr><td>Line</td><td>Stop</td><td>Minutes</td></tr>"
    '<tr><td rowspan="4">Red</td><td>Harbor</td><td>0</td></tr><tr><td>Market</td><td>6</td></tr>'
    "<tr><td>Museum</td><td>11</td></tr><tr><td>Park</td><td>17</td></tr>"
    '<tr><td rowspan="2">Blue</td><td>Depot</td><td>0</td></tr><tr><td>Quay</td><td>9</td></tr></table>',
    "<table><tr><td>Group</td><td>Item</td><td>Qty</td></tr>"
    '<tr><td rowspan="2">Tools</td><td>Hammer</td><td>4</td></tr><tr><td>Saw</td><td>2</td></tr>'
    "<tr><td>Spares</td><td>Blade</td><td>9</td></tr></table>",
    '<table><tr><td rowspan="2">Sample</td><td colspan="2">Reading</td></tr><tr><td>Day 1</td><td>Day 2</td></tr>'
    "<tr><td>K-1</td><td>3.2</td><td>3.4</td></tr><tr><td>K-2</td><td>2.9</td><td>3.0</td></tr></table>",
    "<table><tr><td>Team</td><td>Member</td><td>Role</td></tr>"
    '<tr><td rowspan="2">Ops</td><td>Ana</td><td>Lead</td></tr><tr><td>Ben</td><td>Shift</td></tr>'
    '<tr><td rowspan="3">Lab</td><td>Cai</td><td>Lead</td></tr><tr><td>Dev</td><td>Tech</td></tr>'
    "<tr><td>Eli</td><td>Tech</td></tr></table>",
    "<table><tr><td>Zone</td><td>Valve</td><td>Bar</td></tr>"
    '<tr><td rowspan="2">East</td><td>V1</td><td>4.0</td></tr><tr><td>V2</td><td>4.5</td></tr>'
    '<tr><td rowspan="2">West</td><td>V3</td><td>3.8</td></tr><tr><td>V4</td><td>3.9</td></tr>'
    '<tr><td rowspan="2">Core</td><td>V5</td><td>6.1</td></tr><tr><td>V6</td><td>6.0</td></tr></table>',
    "<table><tr><td>Group</td><td>No</td><td>Value</td></tr>"
    '<tr><td rowspan="2">Alpha</td><td>1</td><td>7</td></tr><tr><td>2</td></tr>'
    "<tr><td>Beta</td><td>3</td><td>9</td></tr></table>",
    "<table><tr><td>منطقه</td><td>ایستگاه</td><td>ظرفیت</td></tr>"
    '<tr><td rowspan="2">شمال</td><td>البرز</td><td>120</td></tr><tr><td>دماوند</td><td>95</td></tr>'
    '<tr><td rowspan="3">جنوب</td><td>کارون</td><td>140</td></tr><tr><td>دز</td><td>77</td></tr>'
    "<tr><td>کرخه</td><td>64</td></tr></table>",
)


def is_rtl(html: str) -> bool:
    """A table whose text is Arabic-script (drawn right to left)."""
    return any("\u0600" <= ch <= "\u06ff" for ch in html)


def placed_cells(html: str) -> list[tuple[int, int, int, int, str]]:
    """(row, col, rowspan, colspan, text) by the HTML table model — the printed layout."""
    from bs4 import BeautifulSoup

    from km.evalx.ocr_normalize import _cell_colspan, _cell_rowspan

    held: set[tuple[int, int]] = set()
    out = []
    for r, tr in enumerate(BeautifulSoup(html, "html.parser").find_all("tr")):
        c = 0
        for cell in tr.find_all(["td", "th"]):
            while (r, c) in held:
                c += 1
            rs, cs = _cell_rowspan(cell), _cell_colspan(cell)
            for dr in range(rs):
                for dc in range(cs):
                    held.add((r + dr, c + dc))
            out.append((r, c, rs, cs, cell.get_text(strip=True)))
            c += cs
    return out


ROW_H, X0, Y0 = 54, 60, 80

#: The two pilot tables whose GRID VIEW carries a wrong fill (labels-only, synthetic.worsen_labels_only) and NO planted
#: twin — the rater's UNAIDED sensitivity to a wrong fill (review M-c).
WRONG_FILL_TABLES = (
    "<table><tr><td>Plant</td><td>Unit</td><td>MW</td></tr>"
    '<tr><td rowspan="2">Coastal</td><td>C-1</td><td>210</td></tr><tr><td>C-2</td><td>190</td></tr>'
    '<tr><td rowspan="2">Inland</td><td>I-1</td><td>160</td></tr><tr><td>I-2</td><td>150</td></tr></table>',
    "<table><tr><td>Ward</td><td>Bed</td><td>Status</td></tr>"
    '<tr><td rowspan="3">Ward A</td><td>A1</td><td>open</td></tr><tr><td>A2</td><td>closed</td></tr>'
    '<tr><td>A3</td><td>open</td></tr><tr><td rowspan="2">Ward B</td><td>B1</td><td>open</td></tr>'
    "<tr><td>B2</td><td>open</td></tr></table>",
)

RULE = (
    "SMOKE TEST rule: unreadable images or schema failures -> STOP (fix the kit, no ING-2 rating); measured rates above "
    "the assumed ones (rates_assumed) -> re-simulate before the PREREG (verdict.py simulate with the measured rates)."
)


def _font() -> Any:
    from PIL import ImageFont

    return ImageFont.truetype(str(FONT), 26) if FONT.is_file() else ImageFont.load_default()


def layout(html: str) -> tuple[tuple[int, int], tuple[int, int, int, int], list[int]]:
    """(image size, the table's pixel box, column widths) of the drawn page."""
    cells = placed_cells(html)
    font = _font()
    n_rows = max(r + rs for r, _c, rs, _cs, _t in cells)
    n_cols = max(c + cs for _r, c, _rs, cs, _t in cells)
    col_w = [160] * n_cols
    for _r, c, _rs, cs, t in cells:
        if cs == 1:
            col_w[c] = max(col_w[c], int(_length(font, t, html)) + 40)
    w, h = X0 * 2 + sum(col_w), Y0 * 2 + ROW_H * n_rows
    size = (max(w, 900), max(h, 600))
    return size, (X0, Y0, X0 + sum(col_w), Y0 + ROW_H * n_rows), col_w


def _length(font: Any, t: str, html: str) -> float:
    return font.getlength(t, direction="rtl") if is_rtl(html) else font.getlength(t)


def canvas_bbox(html: str) -> list[float]:
    """The table's box in the dots model's canvas (smart_resize of the render), as a dots emission carries it."""
    from km.ingest.dots_geometry import smart_resize

    (w, h), (x0, y0, x1, y1), _ = layout(html)
    ch, cw = smart_resize(h, w)
    return [x0 * cw / w, y0 * ch / h, x1 * cw / w, y1 * ch / h]


def draw_table(html: str, dest: Path) -> None:
    """The printed page: the table drawn with its merged cells merged (black on white, DejaVu Sans)."""
    from PIL import Image, ImageDraw

    cells = placed_cells(html)
    font = _font()
    size, _box, col_w = layout(html)
    im = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(im)
    d.text((X0, 24), "Made-up pilot table (no corpus text)", fill="black", font=font)
    rtl = is_rtl(html)
    for r, c, rs, cs, t in cells:
        # right to left: logical column 0 is drawn rightmost, its text right-aligned and shaped (raqm)
        left = X0 + (sum(col_w[c + cs :]) if rtl else sum(col_w[:c]))
        top = Y0 + r * ROW_H
        right, bottom = left + sum(col_w[c : c + cs]), top + rs * ROW_H
        d.rectangle([left, top, right, bottom], outline="black", width=2)
        y = top + (bottom - top) // 2 - 14
        if rtl:
            x = right - 12 - _length(font, t, html)
            d.text((x, y), t, fill="black", font=font, direction="rtl")
        else:
            d.text((left + 12, y), t, fill="black", font=font)
    im.save(dest)


def rates_assumed() -> dict[str, float]:
    """The four rates the C4 simulation assumes (verdict.NOISE + the plant miss = the flip rate)."""
    from oi433_l17.verdict import NOISE

    return {
        "verdict_flip": NOISE["p_rater_flip"],
        "false_wrong_fill": NOISE["p_false_wrong"],
        "missed_wrong_fill": NOISE["p_miss_wrong"],
        "missed_plant": NOISE["p_rater_flip"],
    }


def build(run_root: Path, private: Path) -> dict[str, Any]:
    """The pilot shards (never dispatched) + the truth key in ``private``."""
    import logging

    from oi433_l17 import instrument as I
    from oi433_l17 import replay as R
    from oi433_l17 import synthetic as SY

    from km.common.config import load_config

    logging.disable(logging.WARNING)
    pages_root = run_root / "pages"
    pages: list[tuple[str, int, list[dict]]] = []
    for i, html in enumerate(PILOT_TABLES + WRONG_FILL_TABLES):
        sha = hashlib.sha256(f"l17-pilot-{i}".encode()).hexdigest()
        pages.append((sha, 1, [{"bbox": canvas_bbox(html), "category": "Table", "text": html}]))
    SY.write_capture(run_root, pages_root, pages)
    for sha, page, els in pages:  # the printed truth replaces the blank render
        draw_table(els[0]["text"], pages_root / sha / f"{page:04d}.png")
    R.build(run_root, base_toml=load_config().toml)
    htmls = I.emission_htmls(run_root)
    # the two wrong-fill tables: their GRID block made labels-only worse in the replay's tables file, never planted
    wf_ids = {f"{s[:12]}-p0001-t00" for s, _p, _e in pages[len(PILOT_TABLES) :]}
    tf = run_root / "local-only" / "replay" / "tables.jsonl"
    rows = [json.loads(x) for x in jsonl_lines(tf.read_text(encoding="utf-8")) if x.strip()]
    extra: dict[str, dict[str, Any]] = {}
    for t in rows:
        if t["table_id"] in wf_ids:
            w = SY.worsen_labels_only(htmls[t["table_id"]], t["blocks"]["grid"])
            assert w is not None
            t["blocks"]["grid"] = w
            extra[t["table_id"]] = {"wrong_fill_row": I.covered_rows(htmls[t["table_id"]])[0]}
    tf.write_text(
        "".join(json.dumps(t, ensure_ascii=False, sort_keys=True) + "\n" for t in rows),
        encoding="utf-8",
    )
    out = I.build_shards(
        run_root,
        "R1",
        private,
        pages_root=pages_root,
        html_of=htmls,
        no_plant=wf_ids,
        key_extra=extra,
        per_shard=6,  # 11 tables -> 2 shards: the review's 1-2 dispatches
    )
    wdir = I.rating_dir(run_root, "R1")
    key = json.loads((private / "keys" / "key-R1.json").read_text(encoding="utf-8"))
    truth: dict[str, Any] = {}
    for sid in json.loads((wdir / "dispatch.json").read_text(encoding="utf-8"))["shards"]:
        shard = json.loads((wdir / f"{sid}.input.json").read_text(encoding="utf-8"))
        for r in SY.oracle_answers(shard, key, htmls):
            truth[r["table"]] = r
    (private / "pilot-truth.json").write_text(
        json.dumps(truth, sort_keys=True, indent=1) + "\n", encoding="utf-8"
    )
    return {
        **out,
        "dispatched": 0,
        "wrong_fill_tables": len(extra),
        "rates_assumed": rates_assumed(),
        "rule": RULE,
        "prompts": [
            str(wdir / f"{s}.prompt.txt")
            for s in json.loads((wdir / "dispatch.json").read_text())["shards"]
        ],
    }


def _errors(view: dict[str, Any]) -> int:
    return sum(1 for x in view["labels"].values() if x != "right") + sum(
        len(c) for c in view["misplaced"].values()
    )


def score(run_root: Path, private: Path) -> dict[str, Any]:
    """The rater against the declared truth — counts and the FOUR measured rates beside the assumed ones (RULE).
    Refuses without the audit."""
    from oi433_l17 import instrument as I
    from oi433_l17.verdict import compare

    if not (private / "audit-R1.json").is_file():
        raise SystemExit("REFUSE: no audit record (instrument.py audit --wave R1 first)")
    truth = json.loads((private / "pilot-truth.json").read_text(encoding="utf-8"))
    key = json.loads((private / "keys" / "key-R1.json").read_text(encoding="utf-8"))["tables"]
    wdir = I.rating_dir(run_root, "R1")
    c: dict[str, Any] = {"labels": [0, 0], "misplaced_rows": [0, 0], "cannot_judge": 0}
    n = {
        k: [0, 0] for k in ("verdict_flip", "false_wrong_fill", "missed_wrong_fill", "missed_plant")
    }
    for sid in json.loads((wdir / "dispatch.json").read_text(encoding="utf-8"))["shards"]:
        for r in json.loads((wdir / f"{sid}.output.json").read_text(encoding="utf-8")):
            t, k = truth[r["table"]], key[r["table"]]
            if r.get("cannot_judge"):
                c["cannot_judge"] += 1
                continue
            lt_of = {arm: lt for lt, arms in k["views"].items() for arm in arms}
            for lt, v in r["views"].items():
                tv = t["views"][lt]
                for row, lab in v["labels"].items():
                    c["labels"][0] += lab == tv["labels"].get(row)
                    c["labels"][1] += 1
                for row, cols in v["misplaced"].items():
                    c["misplaced_rows"][0] += sorted(cols) == sorted(tv["misplaced"].get(row, []))
                    c["misplaced_rows"][1] += 1
            leg = lt_of["legacy"]
            for arm in ("align", "grid"):
                got = compare(_errors(r["views"][lt_of[arm]]), _errors(r["views"][leg]))
                want = compare(_errors(t["views"][lt_of[arm]]), _errors(t["views"][leg]))
                n["verdict_flip"][0] += got != want
                n["verdict_flip"][1] += 1
            g, tg = r["views"][lt_of["grid"]]["labels"], t["views"][lt_of["grid"]]["labels"]
            for row in map(str, k.get("covered_rows", [])):
                if tg.get(row) == "right":
                    n["false_wrong_fill"][0] += g.get(row) == "wrong"
                    n["false_wrong_fill"][1] += 1
            if k.get("wrong_fill_row") is not None:
                n["missed_wrong_fill"][0] += g.get(str(k["wrong_fill_row"])) == "right"
                n["missed_wrong_fill"][1] += 1
            if k.get("planted_row") is not None:
                n["missed_plant"][0] += (
                    r["views"][lt_of["planted"]]["labels"].get(str(k["planted_row"])) == "right"
                )
                n["missed_plant"][1] += 1
    assumed = rates_assumed()
    c["rates_measured"] = {k: [x, y] for k, (x, y) in n.items()}
    c["above_assumed"] = sorted(k for k, (x, y) in n.items() if y and x / y > assumed[k])
    c["action"] = (
        "re-simulate before the PREREG" if c["above_assumed"] else "rates within the assumed ones"
    )
    c["rule"] = RULE
    return c


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("stage", choices=("build", "score"))
    ap.add_argument("--run-root", required=True, type=Path)
    ap.add_argument("--private", required=True, type=Path)
    a = ap.parse_args(argv)
    if a.stage == "build":
        print("PILOT " + json.dumps(build(a.run_root, a.private), sort_keys=True))
    else:
        print("PILOT-SCORE " + json.dumps(score(a.run_root, a.private), sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
