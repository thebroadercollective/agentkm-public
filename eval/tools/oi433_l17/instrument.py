"""OI-433 L17 kit item (3): the BLINDED PAGE-IMAGE INSTRUMENT (session 142, lane s142-l17kit; card
eval/reports/session-142/lanes/l17kit/L17-CARD.txt; Fable FULL design review r1 MAJOR-2 (c)).

    python eval/tools/oi433_l17/instrument.py shards --run-root <dir> --wave R1|R2 --private <dir> [--seed N]
        [--pages-root /srv/km/derived/pages] [--per-shard 4]
    python eval/tools/oi433_l17/instrument.py check-agent [--installed <.claude/agents/l17-table-rater-opus.md>]
    python eval/tools/oi433_l17/instrument.py audit --run-root <dir> --wave R1|R2 --private <dir>
        --transcripts <harness subagent transcripts dir> [...]
    python eval/tools/oi433_l17/instrument.py collect --run-root <dir> --wave R1|R2 --private <dir>

WHAT A RATER SEES, per IN table (an IN table by the key: the captured emission has a rowspan > 1 cell): the PAGE IMAGE
(a copy of the page render, and a crop of the table's box when the box maps onto the render), and the arms' renders of
that table as VIEWS. Views are the DISTINCT renders after the irrelevance fold (:func:`fold`: whitespace codepoints,
cell padding, pipe escapes — C1); arms whose renders fold equal are ONE view, so a table the guard gave back to the
legacy writer is "same as legacy" BY CONSTRUCTION, never by a rater. View letters are shuffled per table (seeded), arm
names never shown; the view -> arms key goes to ``<private>/keys/`` OUTSIDE the run root (the rater cannot resolve it).
Table ids are opaque (sha256 of seed + table id).

THE QUESTIONS (rubric ``RUBRIC_TEXT``; answers keyed by ROW and COLUMN INDEX of the view, never by label text — EVAL.12):
  Q1 for each row the shard lists under ``label_rows`` (the rows of a row-spanned group, read off the emission): is the
     row label shown in that row the one printed on the page for that row?  right / wrong / missing
  Q2 for every body row: which value cells (column index) do NOT sit under their printed column header?  a list
  plus ``cannot_judge`` for a table the image does not let the rater read (counted, excluded; C2).
Per view the error COMPONENTS are wrong / missing labels on OWN rows and on COVERED rows (the rows the grid writer
FILLS) apart, and misplaced cells; the scorer (``verdict.py``) maps views back to arms. On EVERY plantable table, in R1
and in R2, one more view is PLANTED (:func:`plant`: a boundary fill swapped for the adjacent group's label) — C3.

THE RATER: a fresh stateless agent of the CONFINED type ``l17-table-rater-opus`` per shard (Read / Write only; the
template is committed at eval/reports/session-142/lanes/l17kit/agents/; installing it into the main checkout is the
controller's act, then ``check-agent``). It reads LOCAL files only — the prompt, the rubric, its shard and the image
files the prompt names — the same way every rater round reads local files; no external service is added (INV.06).
``audit`` classifies every rater transcript's tool calls with ``scripts/oi603/card/rater_kit.py classify_calls`` (D-139:
any tool other than Read of the named files, Write of the one output and the hand-back — a server tool / advisor call
included — is OUT OF BOUNDS), requires the prompt, the rubric, the shard and EVERY named image Read with a non-error
result and the transcript's model equal to the pin (:func:`audit_transcript`), and writes the audit record that ``collect`` (and the scorer) require. An out-of-bounds
shard is re-queued (``requeue``, only for a shard the last audit classed out of bounds or missing: its output moved aside, a NEW shard id and prompt path, so the old transcript matches
nothing) and dispatched to a FRESH rater, once; a second miss needs a recorded kit revision.

Waves: R1 = every IN table once; R2 = a FULL re-rating (every IN table, views RE-SHUFFLED with a different seed, fresh
raters) for C4 VERDICT STABILITY. Everything text-bearing is under
``<run root>/local-only/rating/`` (LANE.09). No model, no network, no database.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import random
import re
import shutil
import sys
import unicodedata
from pathlib import Path
from typing import Any

from km.common.jsonl import jsonl_lines

REPO_ROOT = Path(__file__).resolve().parents[3]
LANE = REPO_ROOT / "eval" / "reports" / "session-142" / "lanes" / "l17kit"
AGENT_NAME = "l17-table-rater-opus"
AGENT_MODEL = "claude-opus-5-5"
AGENT_TEMPLATE = LANE / "agents" / f"{AGENT_NAME}.md"
AGENT_INSTALLED = Path("/home/user/source/agentkm/.claude/agents") / f"{AGENT_NAME}.md"
RATER_KIT = REPO_ROOT / "scripts" / "oi603" / "card" / "rater_kit.py"
WAVES = ("R1", "R2")
#: The RERUN wave R2 is a FULL wave (review MAJOR-2 / MINOR-5): every IN table re-rated, views re-shuffled, fresh raters.
RERUN_SHARE = 1.0
PER_SHARD = 4
LABELS = ("right", "wrong", "missing")
VIEW_LETTERS = ("A", "B", "C", "D")
#: C3 on real pages (R-139-13: a SYNTHESIZED worse OUTPUT, never a manipulated input; review MAJOR-2): on EVERY plantable
#: table (the grid arm wrote it and it has a group boundary to plant on), in R1 AND in R2, one more view is the grid
#: render with the FILL of one covered row at a group boundary replaced by the adjacent group's label — arm ``planted``.
PLANT_SHARE = 1.0
PLANTED = "planted"
DEFAULT_SEED = 20261117
PRODUCTION_PAGES = Path("/srv/km/derived/pages")

RUBRIC_TEXT = """L17 TABLE RUBRIC v2 (OI-433; blinded; one shard = a few tables, each with its page image and 1-4 VIEWS)

You compare each VIEW of a table with the table PRINTED on the page image. A view is one text rendering of the table as
a pipe table: row 0 is the header row, then body rows 1, 2, ...; columns are numbered from 0, left to right, in THAT
view. The views of one table differ only in how the same cells were laid out; never assume one of them is right.

For every table and every view:
Q1  For each row number listed in the table's "label_rows": look at the row label the view shows in that row (the
    cell(s) that, on the printed page, span several rows - a group name, a category, a merged first column). Answer:
      right   - the view's row shows the label that is printed for that row on the page;
      wrong   - the view's row shows a label, but not the one printed for that row;
      missing - the view's row shows no label where the page has one for that row.
    If the page prints no label for that row and the view shows one: wrong. If neither shows one: right.
Q2  For every body row of the view: list the column numbers of the VALUE cells that do NOT sit under the column header
    they sit under on the printed page (a value slid into a neighbour's column, or under the wrong header). An empty
    list means every value of that row is under its printed header. An empty cell is not a value.
cannot_judge: true only if the page image does not let you read this table at all (illegible, cut off, or no table of
    this content on the image). Then leave "views" empty.

Judge only from the image and the views. Spelling, spacing, punctuation and OCR character errors inside a cell do NOT
matter: Q1 and Q2 are about WHICH printed cell a text corresponds to and WHERE it sits, not about how well it is spelt.
"""

OUTPUT_SCHEMA_NOTE = (
    'one JSON object per table, as a JSON array: {"table": <id>, "cannot_judge": <bool>, "views": {<letter>: '
    '{"labels": {<row number as string>: "right"|"wrong"|"missing"}, "misplaced": {<row number as string>: '
    "[<column numbers>]}}}}. Every listed label row needs a label; every body row of the view needs a misplaced list "
    "(possibly empty)."
)


# ------------------------------------------------------------------------------------------------- C1: the fold

#: Whitespace codepoints folded to one space (C1, EVAL.03): every Unicode separator (Zs/Zl/Zp), the C0/C1 whitespace
#: controls, and the zero-width / BOM codepoints the OCR path is known to emit.
_ZERO_WIDTH = "​‌‍⁠﻿"


def _fold_ws(text: str) -> str:
    out = []
    for ch in text:
        if ch in _ZERO_WIDTH:
            continue
        if ch.isspace() or unicodedata.category(ch) in ("Zs", "Zl", "Zp") or ch in "\x85\xa0":
            out.append(" ")
        else:
            out.append(ch)
    return re.sub(" +", " ", "".join(out)).strip()


def gfm_rows(block: str) -> list[list[str]]:
    """A GFM pipe table -> rows of cell texts (delimiter row dropped; ``\\|`` kept as a literal pipe in its cell)."""
    rows: list[list[str]] = []
    for line in block.splitlines():
        s = line.strip()
        if not (s.startswith("|") and s.endswith("|")) or len(s) < 2:
            continue
        cells = [c.replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s[1:-1])]
        if all(re.fullmatch(r"\s*:?-{3,}:?\s*", c) for c in cells):
            continue
        rows.append([_fold_ws(c) for c in cells])
    return rows


def fold(block: str) -> str:
    """The irrelevance fold: two renders that fold equal are the SAME view (C1)."""
    return json.dumps(gfm_rows(block), ensure_ascii=False)


# ------------------------------------------------------------------------------------------------- the key side


def label_groups(html: str) -> list[dict[str, Any]]:
    """The row-spanned groups outside row 0 and <thead>, in VIEW row numbers (a written row is a <tr> with a cell of its
    own; view row 0 is the first): ``{"col", "own", "covered"}`` — the group's own row and the written rows its span
    covers (cut at the table's end; a key-side bound, recorded). ``col`` is the grid column of the cell (HTML model)."""
    from bs4 import BeautifulSoup

    from km.evalx.ocr_normalize import _cell_colspan, _cell_rowspan

    trs = BeautifulSoup(html, "html.parser").find_all("tr")
    kept = [i for i, tr in enumerate(trs) if tr.find_all(["td", "th"])]
    view_of = {r: v for v, r in enumerate(kept)}
    held: set[tuple[int, int]] = set()
    groups: list[dict[str, Any]] = []
    for i, tr in enumerate(trs):
        c = 0
        for cell in tr.find_all(["td", "th"]):
            while (i, c) in held:
                c += 1
            rs, cs = _cell_rowspan(cell), _cell_colspan(cell)
            for dr in range(rs):
                for dc in range(cs):
                    held.add((i + dr, c + dc))
            header = i == 0 or tr.find_parent("thead") is not None
            if rs > 1 and not header and i in view_of:
                cov = [view_of[r] for r in range(i + 1, min(i + rs, len(trs))) if r in view_of]
                groups.append({"col": c, "own": view_of[i], "covered": cov})
            c += cs
    return groups


def label_rows(html: str) -> list[int]:
    """Q1's rows: every own and covered row of a row-spanned group (:func:`label_groups`)."""
    return sorted({r for g in label_groups(html) for r in [g["own"], *g["covered"]] if r > 0})


def covered_rows(html: str) -> list[int]:
    """The covered rows (a label row that is not its group's own row) — where the grid writer FILLS a label."""
    return sorted({r for g in label_groups(html) for r in g["covered"]})


def kept_rows(html: str) -> int:
    """How many rows a writer writes for the table (a <tr> with a cell of its own) — MINOR-1's per-arm check."""
    from bs4 import BeautifulSoup

    return sum(
        1 for tr in BeautifulSoup(html, "html.parser").find_all("tr") if tr.find_all(["td", "th"])
    )


def _raw_rows(block: str) -> list[tuple[int, list[str]]]:
    """(line index, raw cells between the outer pipes) of every non-delimiter pipe line — the block's own bytes."""
    out = []
    for i, line in enumerate(block.split("\n")):
        s = line.strip()
        if not (s.startswith("|") and s.endswith("|")) or len(s) < 2:
            continue
        cells = re.split(r"(?<!\\)\|", s[1:-1])
        if all(re.fullmatch(r"\s*:?-{3,}:?\s*", c) for c in cells):
            continue
        out.append((i, cells))
    return out


def plant(html: str, grid_block: str) -> tuple[str, int] | None:
    """The known-worse view (R-139-13, a synthesized worse OUTPUT; review MAJOR-2): the grid render with the FILL of ONE
    covered row at a group boundary — the last covered row of a group — replaced by the ADJACENT group's label in the
    same column (the over-declared-span shape); a single-group column takes another printed label of the same column
    (a body cell outside the group), else the table is not plantable. Never the own row, never an emptied cell; edited
    in the block's own bytes (no formatting tell). Returns (block, the view row planted) or None."""
    from km.evalx.ocr_normalize import plan_table_grid

    if plan_table_grid(html).outcome != "grid":
        return None
    raw = _raw_rows(grid_block)

    def cell(v: int, c: int) -> str | None:
        return raw[v][1][c] if v < len(raw) and c < len(raw[v][1]) else None

    groups = label_groups(html)
    for g in groups:
        if not g["covered"]:
            continue
        v = g["covered"][-1]
        here = cell(v, g["col"])
        if here is None or not here.strip():
            continue  # a covered row the fill bound left empty: nothing filled to plant on
        same_col = [h for h in groups if h["col"] == g["col"]]
        nxt = next((h for h in same_col if h["own"] > g["own"]), None)
        prv = next((h for h in reversed(same_col) if h["own"] < g["own"]), None)
        other: str | None = None
        for h in (nxt, prv):
            x = cell(h["own"], h["col"]) if h is not None else None
            if x is not None and x.strip() and _fold_ws(x) != _fold_ws(here):
                other = x
                break
        if other is None and len(same_col) == 1:
            span = {g["own"], *g["covered"]}
            for w in range(1, len(raw)):
                x = cell(w, g["col"])
                if w not in span and x is not None and x.strip() and _fold_ws(x) != _fold_ws(here):
                    other = x
                    break
        if other is None:
            continue
        line_i, cells = raw[v]
        cells = list(cells)
        cells[g["col"]] = other
        lines = grid_block.split("\n")
        lines[line_i] = "|" + "|".join(cells) + "|"
        return "\n".join(lines), v
    return None


def opaque(seed: int, table_id: str) -> str:
    return "T" + hashlib.sha256(f"{seed}:{table_id}".encode()).hexdigest()[:10]


def views_of(
    blocks: dict[str, str], rng: random.Random
) -> tuple[dict[str, str], dict[str, list[str]]]:
    """(letter -> block, letter -> arms) — distinct folded renders, letters shuffled."""
    groups: dict[str, list[str]] = {}
    first: dict[str, str] = {}
    for arm in sorted(blocks):
        k = fold(blocks[arm])
        groups.setdefault(k, []).append(arm)
        first.setdefault(k, blocks[arm])
    keys = sorted(groups)
    rng.shuffle(keys)
    letters = VIEW_LETTERS[: len(keys)]
    return (
        {lt: first[k] for lt, k in zip(letters, keys, strict=True)},
        {lt: sorted(groups[k]) for lt, k in zip(letters, keys, strict=True)},
    )


def crop_table(image: Path, bbox: list[float] | None, dest: Path, margin: float = 0.02) -> bool:
    """A crop of the table box (dots boxes are in the model's canvas: smart_resize of the render). False = no crop."""
    if not bbox or len(bbox) != 4:
        return False
    try:
        from PIL import Image

        from km.ingest.dots_geometry import smart_resize

        with Image.open(image) as im:
            w, h = im.size
            ch, cw = smart_resize(h, w)
            x0, x1 = sorted((bbox[0] * w / cw, bbox[2] * w / cw))
            y0, y1 = sorted((bbox[1] * h / ch, bbox[3] * h / ch))
            mx, my = margin * w, margin * h
            box = (
                max(0, int(x0 - mx)),
                max(0, int(y0 - my)),
                min(w, int(x1 + mx)),
                min(h, int(y1 + my)),
            )
            if box[2] - box[0] < 8 or box[3] - box[1] < 8:
                return False
            im.crop(box).save(dest)
        return True
    except Exception:  # noqa: BLE001 - a missing crop is counted, never fatal
        return False


def rating_dir(run_root: Path, wave: str) -> Path:
    return run_root / "local-only" / "rating" / wave


def refuse_private(private: Path, run_root: Path) -> str | None:
    p, r = private.resolve(), run_root.resolve()
    if p == r or r in p.parents:
        return "--private must be OUTSIDE the run root (the key never sits beside the shards)"
    if (REPO_ROOT.resolve() in p.parents) or p == REPO_ROOT.resolve():
        return "--private must be outside the checkout"
    return None


def read_tables(run_root: Path) -> list[dict]:
    f = run_root / "local-only" / "replay" / "tables.jsonl"
    return [json.loads(x) for x in jsonl_lines(f.read_text(encoding="utf-8")) if x.strip()]


def wave_tables(tables: list[dict], wave: str, seed: int) -> list[dict]:
    """R1: every IN table; R2: ceil(RERUN_SHARE x n) tables drawn by seed — RERUN_SHARE is 1.0, a FULL wave."""
    ordered = sorted(tables, key=lambda t: t["table_id"])
    if wave == "R1":
        return ordered
    k = max(1, math.ceil(RERUN_SHARE * len(ordered)))
    return sorted(
        random.Random(seed + 2).sample(ordered, min(k, len(ordered))), key=lambda t: t["table_id"]
    )


def build_shards(
    run_root: Path,
    wave: str,
    private: Path,
    *,
    seed: int = DEFAULT_SEED,
    pages_root: Path | list[Path] = PRODUCTION_PAGES,
    per_shard: int = PER_SHARD,
    html_of: dict[str, str] | None = None,
    no_plant: set[str] | None = None,
    key_extra: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Shards + prompts + the rubric under the run root's local-only rating dir; the key under ``private``.
    ``no_plant`` / ``key_extra`` are the PILOT's seams (tables never planted; extra key fields per table id)."""
    if wave not in WAVES:
        raise SystemExit(f"REFUSE: wave {wave!r} not in {WAVES}")
    refusal = refuse_private(private, run_root)
    if refusal:
        raise SystemExit(f"REFUSE: {refusal}")
    every = wave_tables(read_tables(run_root), wave, seed)
    # the replay already excluded (and counted) unlocated / row-mismatched tables; this is the belt-and-braces check
    # (MINOR-1): every arm located and its view rows == the rows the writers write
    tables = [
        t
        for t in every
        if all(t["located"].values()) and all(t.get("rows_ok", {"x": True}).values())
    ]
    html_of = html_of if html_of is not None else emission_htmls(run_root)
    wdir = rating_dir(run_root, wave)
    if wdir.exists():
        raise SystemExit(f"REFUSE: {wdir} exists (a wave's shards are built once)")
    (wdir / "img").mkdir(parents=True)
    rubric = run_root / "local-only" / "rating" / "rubric-v1.txt"
    rubric.write_text(RUBRIC_TEXT, encoding="utf-8")
    vseed = seed if wave == "R1" else seed + 1  # R2 re-shuffles the views
    key: dict[str, Any] = {"wave": wave, "seed": seed, "view_seed": vseed, "tables": {}}
    items: list[dict] = []
    no_crop = 0
    plantable = (
        sorted(  # only where the grid arm WROTE the grid (a page-budget fallback's block is legacy)
            t["table_id"]
            for t in tables
            if "grid" in t["keys"]["grid"]
            and t["table_id"] not in (no_plant or set())
            and plant(html_of[t["table_id"]], t["blocks"]["grid"]) is not None
        )
    )
    n_plant = math.ceil(PLANT_SHARE * len(plantable)) if plantable else 0
    planted_ids = set(random.Random(vseed + 3).sample(plantable, n_plant))
    for t in tables:
        oid = opaque(vseed, t["table_id"])
        rng = random.Random(f"{vseed}:{t['table_id']}")
        blocks = dict(t["blocks"])
        planted_row = None
        if t["table_id"] in planted_ids:
            pl = plant(html_of[t["table_id"]], blocks["grid"])
            if pl is not None:
                blocks[PLANTED], planted_row = pl
        letters, arms = views_of(blocks, rng)
        roots = pages_root if isinstance(pages_root, list) else [pages_root]
        cands = [r / t["sha256"] / f"{int(t['page']):04d}.png" for r in roots]
        src = next(
            (c for c in cands if c.is_file()), cands[0]
        )  # the scanned store, then the rendered pages
        img = wdir / "img" / f"{oid}.png"
        shutil.copyfile(src, img)
        crop = wdir / "img" / f"{oid}-crop.png"
        has_crop = crop_table(img, t.get("bbox"), crop)
        no_crop += not has_crop
        rows = {lt: gfm_rows(b) for lt, b in letters.items()}
        lrows = label_rows(html_of[t["table_id"]])
        items.append(
            {
                "table": oid,
                "page_image": str(img),
                "table_crop": str(crop) if has_crop else None,
                "label_rows": lrows,
                "views": {lt: {"text": letters[lt], "rows": rows[lt]} for lt in letters},
            }
        )
        key["tables"][oid] = {
            "table_id": t["table_id"],
            "views": arms,
            "label_rows": lrows,
            "own_rows": sorted({g["own"] for g in label_groups(html_of[t["table_id"]])}),
            "covered_rows": covered_rows(html_of[t["table_id"]]),
            "body_rows": {lt: len(rows[lt]) - 1 for lt in rows},
            "planted_row": planted_row,
            **(key_extra or {}).get(t["table_id"], {}),
        }
    shards: list[str] = []
    for i in range(0, len(items), per_shard):
        sid = f"{wave}-S{i // per_shard + 1:02d}"
        part = items[i : i + per_shard]
        inp = wdir / f"{sid}.input.json"
        out = wdir / f"{sid}.output.json"
        inp.write_text(json.dumps(part, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        images = [p for it in part for p in (it["page_image"], it["table_crop"]) if p]
        (wdir / f"{sid}.prompt.txt").write_text(
            prompt_text(rubric, inp, images, out, len(part)), encoding="utf-8"
        )
        shards.append(sid)
    keyd = private / "keys"
    keyd.mkdir(parents=True, exist_ok=True)
    (keyd / f"key-{wave}.json").write_text(
        json.dumps(key, sort_keys=True, indent=1) + "\n", encoding="utf-8"
    )
    (wdir / "dispatch.json").write_text(
        json.dumps({"wave": wave, "shards": shards}, indent=1) + "\n", encoding="utf-8"
    )
    return {
        "wave": wave,
        "tables": len(items),
        "shards": len(shards),
        "no_crop": no_crop,
        "excluded_not_located": len(every) - len(tables),
        "planted": sum(1 for v in key["tables"].values() if v["planted_row"] is not None),
    }


def requeue(run_root: Path, wave: str, shard: str, private: Path) -> str:
    """The ONE fresh re-dispatch of a shard its audit put out of bounds (D-139): the old output is moved aside
    (quarantine/), the shard gets a NEW id and prompt path (``<shard>r1``), so the old transcript matches no shard of the
    dispatch list any more; a second miss needs a recorded kit revision (refused here). Returns the new shard id."""
    wdir = rating_dir(run_root, wave)
    disp_f = wdir / "dispatch.json"
    disp = json.loads(disp_f.read_text(encoding="utf-8"))
    if shard not in disp["shards"]:
        raise SystemExit(f"REFUSE: {shard} is not in the {wave} dispatch list")
    if shard.endswith("r1"):
        raise SystemExit(
            f"REFUSE: {shard} was already re-dispatched once (a kit revision is recorded first)"
        )
    last_f = private / f"audit-{wave}-last.json"
    last = json.loads(last_f.read_text(encoding="utf-8")) if last_f.is_file() else {}
    if shard not in set(last.get("out_of_bounds", [])) | set(last.get("missing", [])):
        raise SystemExit(
            f"REFUSE: the last {wave} audit did not class {shard} out of bounds or missing"
        )
    new = f"{shard}r1"
    q = wdir / "quarantine"
    q.mkdir(exist_ok=True)
    out = wdir / f"{shard}.output.json"
    if out.exists():
        out.rename(q / f"{shard}.output.json")
    part = json.loads((wdir / f"{shard}.input.json").read_text(encoding="utf-8"))
    inp = wdir / f"{new}.input.json"
    inp.write_text(json.dumps(part, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    images = [p for it in part for p in (it["page_image"], it["table_crop"]) if p]
    rubric = run_root / "local-only" / "rating" / "rubric-v1.txt"
    (wdir / f"{new}.prompt.txt").write_text(
        prompt_text(rubric, inp, images, wdir / f"{new}.output.json", len(part)), encoding="utf-8"
    )
    disp["shards"] = [new if s_ == shard else s_ for s_ in disp["shards"]]
    disp.setdefault("requeued", []).append(shard)
    disp_f.write_text(json.dumps(disp, indent=1) + "\n", encoding="utf-8")
    return new


def emission_htmls(run_root: Path) -> dict[str, str]:
    """table_id -> its Table HTML, re-read from the frozen emissions (the key side; never shown to a rater)."""
    from oi433_l17.replay import final_dots_elements, load_emissions, table_htmls

    out: dict[str, str] = {}
    for (sha, page), em in load_emissions(run_root).items():
        els = final_dots_elements(em)
        if els is None:
            continue
        for t, html in enumerate(table_htmls(els)):
            out[f"{sha[:12]}-p{page:04d}-t{t:02d}"] = html
    return out


def prompt_text(rubric: Path, inp: Path, images: list[str], out: Path, n: int) -> str:
    lines = [
        "L17 table rating — one shard. You are a confined rater: Read and Write only.",
        f"1. Read the rubric: {rubric}",
        f"2. Read the shard: {inp}",
        "3. Read each of these page images (and nothing else):",
        *[f"   {p}" for p in images],
        f"4. Write your answers to exactly this path: {out}",
        f"   Format: {OUTPUT_SCHEMA_NOTE}",
        "5. Do not read your output back, do not open any other path, do not list directories, and do not use any",
        "   other tool (no advisor, no search). A tool use outside steps 1-4 voids the shard.",
        f"6. Hand back COUNTS ONLY: tables answered (of {n}) and tables marked cannot_judge. Never an id, a label or text.",
    ]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------------------------------------- the output side


def validate_output(rows: Any, key_tables: dict[str, Any]) -> list[str]:
    """Closed-schema check of one shard's output against the key (the rater's ids, letters and row numbers)."""
    bad: list[str] = []
    if not isinstance(rows, list):
        return ["output is not a JSON array"]
    seen = set()
    for r in rows:
        tid = r.get("table") if isinstance(r, dict) else None
        if tid not in key_tables:
            bad.append("unknown table id")
            continue
        if tid in seen:
            bad.append("repeated table id")
            continue
        seen.add(tid)
        k = key_tables[tid]
        if r.get("cannot_judge") is True:
            continue
        views = r.get("views")
        if not isinstance(views, dict) or set(views) != set(k["views"]):
            bad.append("views do not match the shard")
            continue
        for lt, v in views.items():
            labels, mis = (v or {}).get("labels"), (v or {}).get("misplaced")
            if not isinstance(labels, dict) or {int(x) for x in labels} != set(k["label_rows"]):
                bad.append("label rows do not match")
            elif any(x not in LABELS for x in labels.values()):
                bad.append("label outside the closed set")
            if not isinstance(mis, dict) or {int(x) for x in mis} != set(
                range(1, k["body_rows"][lt] + 1)
            ):
                bad.append("misplaced rows do not match")
            elif any(
                not isinstance(c, list) or any(not isinstance(i, int) for i in c)
                for c in mis.values()
            ):
                bad.append("misplaced is not a list of column numbers")
    if not seen:
        bad.append("no table answered")
    return bad


def _rater_kit() -> Any:
    spec = importlib.util.spec_from_file_location("l17_rater_kit", RATER_KIT)
    if spec is None or spec.loader is None:
        raise SystemExit(f"REFUSE: cannot load {RATER_KIT}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def server_tool_calls(rows: list[dict]) -> int:
    """D-139 belt-and-braces: server-side tool blocks (advisor), deduped by id — counted whatever rater_kit's version."""
    seen: set[str] = set()
    n = 0
    for r in rows:
        if r.get("type") != "assistant":
            continue
        for c in (r.get("message") or {}).get("content") or []:
            if isinstance(c, dict) and c.get("type") == "server_tool_use":
                cid = str(c.get("id") or id(c))
                if cid not in seen:
                    seen.add(cid)
                    n += 1
    return n


def classify(rows: list[dict], allowed_read: set[str], allowed_write: set[str]) -> list[str]:
    """rater_kit.classify_calls (D-139) + the server-tool count if that version does not report it."""
    bad = list(_rater_kit().classify_calls(rows, allowed_read, allowed_write))
    if not any("server tool" in b for b in bad):
        bad += ["server tool call (only Read / Write)"] * server_tool_calls(rows)
    return bad


def _both(paths: list[Path]) -> set[str]:
    return {str(x) for p in paths for x in (p, p.resolve())}


def audit_transcript(rows: list[dict], need: dict[str, Any], output: Path) -> list[str]:
    """MAJOR-2: beyond classify_calls' bounds, the rater must have READ (a non-error result) the prompt, the rubric, its
    shard and EVERY named image at least once, and every assistant turn must carry the pinned model."""
    reads: dict[str, str] = {}
    errored: set[str] = set()
    models: set[str] = set()
    for r in rows:
        msg = r.get("message") or {}
        content = msg.get("content") if isinstance(msg.get("content"), list) else []
        if r.get("type") == "assistant":
            if msg.get("model"):
                models.add(str(msg["model"]))
            for c in content:
                if isinstance(c, dict) and c.get("type") == "tool_use" and c.get("name") == "Read":
                    reads[str(c.get("id"))] = str((c.get("input") or {}).get("file_path"))
        elif r.get("type") == "user":
            for c in content:
                if isinstance(c, dict) and c.get("type") == "tool_result" and c.get("is_error"):
                    errored.add(str(c.get("tool_use_id")))
    ok_paths = {p for rid, p in reads.items() if rid not in errored}

    def was_read(p: Path) -> bool:
        return str(p) in ok_paths or str(p.resolve()) in ok_paths

    bad = [
        f"{name} not Read"
        for name in ("prompt", "rubric", "input")
        if not was_read(Path(need[name]))
    ]
    if any(not was_read(Path(i)) for i in need["images"]):
        bad.append("image not Read (every named image, a non-error result)")
    if models != {AGENT_MODEL}:
        bad.append(f"model {sorted(models)} is not the pin {AGENT_MODEL}")
    allowed = [
        Path(need["prompt"]),
        Path(need["rubric"]),
        Path(need["input"]),
        *map(Path, need["images"]),
    ]
    return bad + classify(rows, _both(allowed), _both([output]))


def audit(run_root: Path, wave: str, private: Path, transcripts: list[Path]) -> dict[str, Any]:
    """Attribute every transcript whose first user text is one of the wave's prompt paths; audit it
    (:func:`audit_transcript`). The result is kept as ``<private>/audit-<wave>-last.json`` (requeue reads it)."""
    rk = _rater_kit()
    wdir = rating_dir(run_root, wave)
    shards = json.loads((wdir / "dispatch.json").read_text(encoding="utf-8"))["shards"]
    prompts = {str((wdir / f"{s}.prompt.txt").resolve()): s for s in shards}
    prompts.update({str(wdir / f"{s}.prompt.txt"): s for s in shards})
    found: dict[str, list[tuple[list[dict], str]]] = {}
    for d in transcripts:
        for f in sorted(d.rglob("*.jsonl")):
            try:
                rows = [
                    json.loads(x) for x in jsonl_lines(f.read_text(encoding="utf-8")) if x.strip()
                ]
            except (OSError, json.JSONDecodeError):
                continue
            text, _ts = rk.first_user(rows)
            sid = prompts.get(rk.unwrap(text))
            if sid:
                found.setdefault(sid, []).append((rows, rk.agent_type_of(f)))
    rubric = run_root / "local-only" / "rating" / "rubric-v1.txt"
    result: dict[str, Any] = {"wave": wave, "clean": [], "out_of_bounds": {}, "missing": []}
    for sid in shards:
        got = found.get(sid, [])
        if not got:
            result["missing"].append(sid)
            continue
        part = json.loads((wdir / f"{sid}.input.json").read_text(encoding="utf-8"))
        need = {
            "prompt": wdir / f"{sid}.prompt.txt",
            "rubric": rubric,
            "input": wdir / f"{sid}.input.json",
            "images": [p for it in part for p in (it["page_image"], it["table_crop"]) if p],
        }
        bad: list[str] = []
        if len(got) > 1:
            bad.append("more than one rater transcript for the shard (twin)")
        for rows, typ in got:
            if typ != AGENT_NAME:
                bad.append(f"agent type {typ} (not {AGENT_NAME})")
            bad += audit_transcript(rows, need, wdir / f"{sid}.output.json")
        if bad:
            result["out_of_bounds"][sid] = sorted(set(bad))
        else:
            result["clean"].append(sid)
    private.mkdir(parents=True, exist_ok=True)
    (private / f"audit-{wave}-last.json").write_text(
        json.dumps({"out_of_bounds": sorted(result["out_of_bounds"]), "missing": result["missing"]})
        + "\n",
        encoding="utf-8",
    )
    if not result["missing"] and not result["out_of_bounds"]:
        rec = {
            "wave": wave,
            "outputs": {
                s: hashlib.sha256((wdir / f"{s}.output.json").read_bytes()).hexdigest()
                for s in shards
            },
        }
        (private / f"audit-{wave}.json").write_text(
            json.dumps(rec, sort_keys=True) + "\n", encoding="utf-8"
        )
        result["audit_record"] = True
    return result


def collect(run_root: Path, wave: str, private: Path) -> list[dict]:
    """The wave's answers, joined to the key -> per (table_id, arm) error counts. Refuses without a matching audit."""
    wdir = rating_dir(run_root, wave)
    rec_f = private / f"audit-{wave}.json"
    if not rec_f.is_file():
        raise SystemExit(f"REFUSE: no audit record for {wave} (run audit first)")
    rec = json.loads(rec_f.read_text(encoding="utf-8"))
    key = json.loads((private / "keys" / f"key-{wave}.json").read_text(encoding="utf-8"))["tables"]
    out: list[dict] = []
    for sid, digest in sorted(rec["outputs"].items()):
        f = wdir / f"{sid}.output.json"
        if hashlib.sha256(f.read_bytes()).hexdigest() != digest:
            raise SystemExit(f"REFUSE: {sid} output changed after its audit")
        rows = json.loads(f.read_text(encoding="utf-8"))
        part = {
            it["table"]
            for it in json.loads((wdir / f"{sid}.input.json").read_text(encoding="utf-8"))
        }
        sub = {k: v for k, v in key.items() if k in part}
        bad = validate_output(rows, sub)
        if bad or {r["table"] for r in rows} != part:
            # M-d: a schema refusal classes the shard out of bounds (its ONE requeue is then allowed) and voids the
            # wave's audit record (the requeued shard needs a fresh audit)
            last_f = private / f"audit-{wave}-last.json"
            last = json.loads(last_f.read_text(encoding="utf-8")) if last_f.is_file() else {}
            last["out_of_bounds"] = sorted(set(last.get("out_of_bounds", [])) | {sid})
            last.setdefault("missing", [])
            last_f.write_text(json.dumps(last) + "\n", encoding="utf-8")
            rec_f.unlink()
            raise SystemExit(
                f"REFUSE: {sid} output fails the closed schema: {sorted(set(bad)) or 'tables missing'}"
            )
        out += answers_to_arm_errors(rows, sub)
    return out


def answers_to_arm_errors(rows: list[dict], key_tables: dict[str, Any]) -> list[dict]:
    """Per table: per ARM the error COMPONENTS of the view it was shown in — wrong / missing labels on OWN rows and on
    COVERED rows apart (MAJOR-1: a wrong label on a covered row is the grid writer's own harm, the WRONG FILL), and the
    misplaced value cells — plus the planted row's label in the planted view (C3)."""
    out = []
    for r in rows:
        k = key_tables[r["table"]]
        rec: dict[str, Any] = {
            "table_id": k["table_id"],
            "cannot_judge": bool(r.get("cannot_judge")),
        }
        if not rec["cannot_judge"]:
            cov = {str(x) for x in k.get("covered_rows", [])}
            arms: dict[str, dict[str, int]] = {}
            for lt, v in r["views"].items():
                lab = v["labels"]
                e = {
                    "own_wrong": sum(
                        1 for row, x in lab.items() if x == "wrong" and row not in cov
                    ),
                    "own_missing": sum(
                        1 for row, x in lab.items() if x == "missing" and row not in cov
                    ),
                    "covered_wrong": sum(
                        1 for row, x in lab.items() if x == "wrong" and row in cov
                    ),
                    "covered_missing": sum(
                        1 for row, x in lab.items() if x == "missing" and row in cov
                    ),
                    "misplaced": sum(len(c) for c in v["misplaced"].values()),
                }
                for arm in k["views"][lt]:
                    arms[arm] = e
            rec["arms"] = arms
            pr = k.get("planted_row")
            if pr is not None:
                lt_of = {arm: lt for lt, arms_ in k["views"].items() for arm in arms_}
                rec["planted"] = {"planted_view": r["views"][lt_of[PLANTED]]["labels"].get(str(pr))}
        out.append(rec)
    return out


def check_agent(installed: Path) -> list[str]:
    """The installed agent type == the committed template; tools exactly Read, Write; the model pin."""
    problems = []
    if not AGENT_TEMPLATE.is_file():
        return [f"no template at {AGENT_TEMPLATE}"]
    t = AGENT_TEMPLATE.read_text(encoding="utf-8")
    if not re.search(r"^tools: Read, Write$", t, re.M):
        problems.append("template tools are not exactly 'Read, Write'")
    if not re.search(rf"^model: {re.escape(AGENT_MODEL)}$", t, re.M):
        problems.append(f"template model is not {AGENT_MODEL}")
    if not re.search(rf"^name: {re.escape(AGENT_NAME)}$", t, re.M):
        problems.append("template name")
    if not installed.is_file():
        problems.append(f"not installed at {installed}")
    elif installed.read_bytes() != AGENT_TEMPLATE.read_bytes():
        problems.append("installed file != committed template")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="stage", required=True)
    rq = sub.add_parser("requeue")
    rq.add_argument("--run-root", required=True, type=Path)
    rq.add_argument("--wave", required=True, choices=WAVES)
    rq.add_argument("--shard", required=True)
    rq.add_argument("--private", required=True, type=Path)
    for name in ("shards", "audit", "collect"):
        p = sub.add_parser(name)
        p.add_argument("--run-root", required=True, type=Path)
        p.add_argument("--wave", required=True, choices=WAVES)
        p.add_argument("--private", required=True, type=Path)
        if name == "shards":
            p.add_argument("--seed", type=int, default=DEFAULT_SEED)
            p.add_argument(
                "--pages-root",
                type=Path,
                action="append",
                default=None,
                help="page renders (repeat: the scanned store, then <run root>/local-only/rendered/pages)",
            )
            p.add_argument("--per-shard", type=int, default=PER_SHARD)
        if name == "audit":
            p.add_argument("--transcripts", type=Path, action="append", required=True)
    ca = sub.add_parser("check-agent")
    ca.add_argument("--installed", type=Path, default=AGENT_INSTALLED)
    a = ap.parse_args(argv)
    if a.stage == "requeue":
        print(
            f"REQUEUED {a.shard} -> {requeue(a.run_root, a.wave, a.shard, a.private)} (dispatch the NEW prompt to a FRESH rater)"
        )
        return 0
    if a.stage == "check-agent":
        probs = check_agent(a.installed)
        print("CHECK-AGENT " + ("OK" if not probs else "; ".join(probs)))
        return 0 if not probs else 1
    if a.stage == "shards":
        print(
            "SHARDS "
            + json.dumps(
                build_shards(
                    a.run_root,
                    a.wave,
                    a.private,
                    seed=a.seed,
                    pages_root=a.pages_root or [PRODUCTION_PAGES],
                    per_shard=a.per_shard,
                )
            )
        )
        return 0
    if a.stage == "audit":
        res = audit(a.run_root, a.wave, a.private, a.transcripts)
        print(
            "AUDIT "
            + json.dumps(
                {
                    "clean": len(res["clean"]),
                    "out_of_bounds": len(res["out_of_bounds"]),
                    "missing": len(res["missing"]),
                    "classes": sorted({c for v in res["out_of_bounds"].values() for c in v}),
                }
            )
        )
        return 0 if res.get("audit_record") else 2
    rows = collect(a.run_root, a.wave, a.private)
    (a.private / f"answers-{a.wave}.jsonl").write_text(
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8"
    )
    print(
        "COLLECT "
        + json.dumps({"tables": len(rows), "cannot_judge": sum(r["cannot_judge"] for r in rows)})
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
