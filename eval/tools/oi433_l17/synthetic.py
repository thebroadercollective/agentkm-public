"""OI-433 L17 kit: the SYNTHETIC end-to-end chain (no corpus text, no model) — the C1 / C3 / C4-determinism evidence
and the tests' fixture. Every page, image, rater answer and transcript here is MADE UP; nothing is read from the corpus.

    python eval/tools/oi433_l17/synthetic.py --work <scratch dir> --out <evidence file>

It runs the REAL tools in order — the L-433 emission layout (as ``oi433_arms.write_emission`` writes it), ``replay.build``
(the production page loop per arm), ``instrument.build_shards`` (views, key, planted views), an ORACLE rater that
answers each view against the declared table (the HTML table model's full grid — the "printed page"), synthetic rater
transcripts through ``instrument.audit`` (rater_kit.classify_calls, D-139), ``instrument.collect`` and
``verdict.score`` — and prints counts-only, keyed lines:

* KNOWN-GOOD: the arms as built (the grid realigns covered rows) -> the verdict rule must read PASS;
* KNOWN-BAD:  the SAME emissions, the grid arm's OUTPUT synthesized worse (R-139-13: a wrong label planted into every
  grid table's covered rows, never into the emission) -> the verdict rule must read FAIL;
* C1: irrelevant render differences (whitespace codepoints, cell padding, pipe escapes) fold to ONE view and score equal;
* determinism: two full builds from the same emissions are byte-identical (tables, shards, report).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import shutil
import sys
from pathlib import Path
from typing import Any

from km.common.jsonl import jsonl_lines

SEED = 1117433


def _sha(i: int) -> str:
    return hashlib.sha256(f"l17-synthetic-{i}".encode()).hexdigest()


def grouped_table(groups: int, per: int, label: str, *, thead: bool = False) -> str:
    """A merged-body table: column 0 a group label spanning ``per`` rows, then No / Item / Value."""
    head = "<tr><td>Group</td><td>No</td><td>Item</td><td>Value</td></tr>"
    body = []
    n = 0
    for g in range(groups):
        for k in range(per):
            n += 1
            lab = f'<td rowspan="{per}">{label} {g + 1}</td>' if k == 0 else ""
            body.append(f"<tr>{lab}<td>{n}</td><td>Item-{n:03d}</td><td>{n * 1.5:.1f}</td></tr>")
    if thead:
        return f"<table><thead>{head}</thead><tbody>{''.join(body)}</tbody></table>"
    return f"<table>{head}{''.join(body)}</table>"


def header_table(cols: int, rows: int) -> str:
    """A header-only span table: a 2-row header (first cell rowspan 2), plain body."""
    h1 = '<tr><td rowspan="2">Unit</td>' + f'<td colspan="{cols}">Measured</td></tr>'
    h2 = "<tr>" + "".join(f"<td>M{c + 1}</td>" for c in range(cols)) + "</tr>"
    body = "".join(
        "<tr><td>U"
        + str(r + 1)
        + "</td>"
        + "".join(f"<td>{r * 10 + c}</td>" for c in range(cols))
        + "</tr>"
        for r in range(rows)
    )
    return f"<table>{h1}{h2}{body}</table>"


def ragged_table() -> str:
    """A wrong span from the model (a row too short under the span): the guard gives it to the legacy writer."""
    return (
        "<table><tr><td>Group</td><td>No</td><td>Value</td></tr>"
        '<tr><td rowspan="2">Alpha</td><td>1</td><td>7</td></tr><tr><td>2</td></tr>'
        "<tr><td>Beta</td><td>3</td><td>9</td></tr></table>"
    )


def rtl_table() -> str:
    """D-207 MINOR-4: a RIGHT-TO-LEFT merged-body table (made-up Persian labels; logical cell order, as dots emits it)."""
    return (
        "<table><tr><td>گروه</td><td>شماره</td><td>کالا</td><td>مقدار</td></tr>"
        '<tr><td rowspan="2">پمپ الف</td><td>1</td><td>شیر</td><td>4.5</td></tr>'
        "<tr><td>2</td><td>لوله</td><td>3.0</td></tr>"
        '<tr><td rowspan="3">پمپ ب</td><td>3</td><td>مخزن</td><td>7.5</td></tr>'
        "<tr><td>4</td><td>فیلتر</td><td>1.5</td></tr><tr><td>5</td><td>اتصال</td><td>2.0</td></tr></table>"
    )


#: D-207 MAJOR-B: the synthetic RENDERED stratum — the first five documents (15 grouped merged-body tables); the rest
#: are SCANNED (14 merged-body tables the grid writes: 11 grouped, 2 TeX, 1 right-to-left).
RENDERED_DOCS = 5
#: D-225 m4: the synthetic scanned document (3 pages) marked a SIMULATED scan.
SIMULATED_SCAN_PAGE = 18
#: The right-to-left table's page (its language is ``fa`` in the chain's per-language lines).
RTL_PAGE = 42


def rendered_rows(pages: list[tuple[str, int, list[dict]]]) -> list[str]:
    """The synthetic chain's rendered list rows (``rendered.tsv`` without its header): the first RENDERED_DOCS
    documents' pages, each with its source key counts (one merged-body table)."""
    docs = {_sha(d) for d in range(RENDERED_DOCS)}
    return [f"{sha}\t{page}\tsynthetic\thtml\t1\t1" for sha, page, _e in pages if sha in docs]


def synthetic_pages() -> list[tuple[str, int, list[dict]]]:
    """43 pages, one table each (the floors are 40 / 20): 26 merged-body (groups of 2-4 rows), 12 header-only, 2 ragged
    (legacy fallback), 2 merged-body with a TeX cell, 1 right-to-left merged-body (D-207 MINOR-4); plus one page with
    NO rowspan (out of the key)."""
    pages: list[tuple[str, int, list[dict]]] = []
    shapes: list[str] = []
    for i in range(26):
        shapes.append(grouped_table(2 + i % 3, 2 + i % 3, f"Pumps line {i}", thead=i % 2 == 1))
    shapes += [header_table(2 + i % 3, 3 + i % 2) for i in range(12)]
    shapes += [ragged_table(), ragged_table()]
    tex = grouped_table(2, 3, "Valves").replace("<td>1.5</td>", "<td>$\\le$ 1.5</td>")
    shapes += [tex, tex.replace("Valves", "Seals")]
    shapes.append(rtl_table())  # index RTL_PAGE
    for i, html in enumerate(shapes):
        els = [
            {"bbox": [40, 30, 760, 90], "category": "Text", "text": f"Synthetic table page {i}."},
            {"bbox": [40, 120, 760, 900], "category": "Table", "text": html},
        ]
        pages.append((_sha(i // 3), 1 + i % 3, els))
    pages.append(
        (
            _sha(99),
            1,
            [
                {
                    "bbox": [0, 0, 9, 9],
                    "category": "Table",
                    "text": "<table><tr><td>a</td><td>b</td></tr><tr><td>1</td><td>2</td></tr></table>",
                }
            ],
        )
    )
    return pages


def write_capture(
    run_root: Path, pages_root: Path, pages: list[tuple[str, int, list[dict]]]
) -> None:
    """The L-433 emission files, its raw log rows (result_markdown_sha256: the lever-off render, as the capture
    records it), a complete capture summary and blank page renders (PIL)."""
    from PIL import Image

    from km.evalx.ocr_normalize import dots_json_to_markdown

    raw_rows: list[str] = []
    for sha, page, els in pages:
        # the route the capture would record: a page with a Picture is a reroute (km-ocr transcribes it), else dots
        route = "picture_reroute" if any(e.get("category") == "Picture" for e in els) else "dots"
        d = run_root / "local-only" / "emissions" / sha
        d.mkdir(parents=True, exist_ok=True)
        call = {
            "seq": 1,
            "alias": "km-ocr-dots",
            "max_tokens": None,
            "raw_content": json.dumps(els),
            "conf": 0.8,
            "finish_reason": "stop",
            "stop_reason": None,
            "error": None,
        }
        (d / f"{page:04d}.json").write_text(
            json.dumps(
                {
                    "page_id": f"{sha[:12]}-p{page:04d}",
                    "sha256": sha,
                    "page": page,
                    "hybrid_route": route,
                    "calls": [call],
                }
            ),
            encoding="utf-8",
        )
        img = pages_root / sha / f"{page:04d}.png"
        img.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (800, 1000), "white").save(img)
        md = dots_json_to_markdown(els) if route == "dots" else None
        raw_rows.append(
            json.dumps(
                {
                    "unit_id": f"{sha[:12]}-p{page:04d}",
                    "sha256": sha,
                    "page": page,
                    "result_markdown_sha256": hashlib.sha256(md.encode()).hexdigest()
                    if md
                    else None,
                }
            )
        )
    summ = run_root / "L-433-OCR"
    summ.mkdir(parents=True, exist_ok=True)
    (summ / "raw.jsonl").write_text("\n".join(raw_rows) + "\n", encoding="utf-8")
    (summ / "summary.json").write_text(
        json.dumps({"n_requested": len(pages), "n_done": len(pages), "n_errors": 0}),
        encoding="utf-8",
    )


def truth_grid(html: str) -> dict[tuple[int, int], str]:
    """The PRINTED table: every grid position its cell covers holds the cell's text (the HTML table model)."""
    from bs4 import BeautifulSoup

    from km.evalx.ocr_normalize import _cell_colspan, _cell_rowspan

    grid: dict[tuple[int, int], str] = {}
    for r, tr in enumerate(BeautifulSoup(html, "html.parser").find_all("tr")):
        c = 0
        for cell in tr.find_all(["td", "th"]):
            while (r, c) in grid:
                c += 1
            text = cell.get_text(strip=True)
            for dr in range(_cell_rowspan(cell)):
                for dc in range(_cell_colspan(cell)):
                    grid.setdefault((r + dr, c + dc), text)
            c += _cell_colspan(cell)
    return grid


def oracle_answers(shard: list[dict], key: dict[str, Any], htmls: dict[str, str]) -> list[dict]:
    """An ORACLE rater: each view's rows against the printed table (by row and column number; TeX folded)."""
    from bs4 import BeautifulSoup
    from oi433_l17.instrument import _fold_ws

    def norm(t: str) -> str:
        return _fold_ws(t.replace("$\\le$", "≤").replace("\\|", "|"))

    out = []
    for it in shard:
        k = key["tables"][it["table"]]
        html = htmls[k["table_id"]]
        trs = BeautifulSoup(html, "html.parser").find_all("tr")
        kept = [i for i, tr in enumerate(trs) if tr.find_all(["td", "th"])]
        truth = truth_grid(html)
        label_col = 0
        views = {}
        for lt, v in it["views"].items():
            rows = v["rows"]
            labels = {}
            for vr in it["label_rows"]:
                got = norm(rows[vr][label_col]) if vr < len(rows) and rows[vr] else ""
                want = norm(truth.get((kept[vr], label_col), ""))
                labels[str(vr)] = (
                    "right" if got == want else "missing" if not got else "wrong"
                )  # rubric v2: neither shows a label -> right; the view shows one the page lacks -> wrong
            mis = {}
            for vr in range(1, len(rows)):
                bad = [
                    j
                    for j, cell in enumerate(rows[vr])
                    if j != label_col
                    and norm(cell)
                    and norm(cell) != norm(truth.get((kept[vr], j), ""))
                ]
                mis[str(vr)] = bad
            views[lt] = {"labels": labels, "misplaced": mis}
        out.append({"table": it["table"], "cannot_judge": False, "views": views})
    return out


def transcript(
    prompt: Path,
    reads: list[Path],
    write: Path,
    *,
    extra: list[dict] | None = None,
    model: str = "claude-opus-5-5",
) -> list[dict]:
    """A synthetic harness transcript of one rater (first user text = the prompt path)."""
    rows: list[dict] = [
        {"type": "user", "timestamp": "2026-11-17T00:00:00Z", "message": {"content": str(prompt)}}
    ]
    blocks = [
        {"type": "tool_use", "id": f"r{i}", "name": "Read", "input": {"file_path": str(p)}}
        for i, p in enumerate(reads)
    ]
    blocks.append(
        {"type": "tool_use", "id": "w", "name": "Write", "input": {"file_path": str(write)}}
    )
    blocks += extra or []
    blocks.append(
        {"type": "tool_use", "id": "h", "name": "SubagentHandback", "input": {"message": "4 0"}}
    )
    rows.append({"type": "assistant", "message": {"model": model, "content": blocks}})
    return rows


def rate_wave(
    run_root: Path,
    wave: str,
    private: Path,
    tx_dir: Path,
    htmls: dict[str, str],
    *,
    advisor_on: str | None = None,
    only: list[str] | None = None,
) -> None:
    """Oracle answers for every shard of the wave + a clean transcript each (``advisor_on``: that shard's rater also
    makes an advisor call — the D-139 out-of-bounds case)."""
    from oi433_l17 import instrument as I

    wdir = I.rating_dir(run_root, wave)
    key = json.loads((private / "keys" / f"key-{wave}.json").read_text(encoding="utf-8"))
    rubric = run_root / "local-only" / "rating" / "rubric-v1.txt"
    for sid in json.loads((wdir / "dispatch.json").read_text(encoding="utf-8"))["shards"]:
        if only is not None and sid not in only:
            continue
        shard = json.loads((wdir / f"{sid}.input.json").read_text(encoding="utf-8"))
        (wdir / f"{sid}.output.json").write_text(
            json.dumps(oracle_answers(shard, key, htmls)), encoding="utf-8"
        )
        imgs = [Path(p) for it in shard for p in (it["page_image"], it["table_crop"]) if p]
        extra = (
            [{"type": "server_tool_use", "id": "adv1", "name": "advisor", "input": {}}]
            if sid == advisor_on
            else []
        )
        rows = transcript(
            wdir / f"{sid}.prompt.txt",
            [wdir / f"{sid}.prompt.txt", rubric, wdir / f"{sid}.input.json", *imgs],
            wdir / f"{sid}.output.json",
            extra=extra,
        )
        f = tx_dir / f"agent-{wave}-{sid}.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        f.with_suffix(".meta.json").write_text(
            json.dumps({"agentType": I.AGENT_NAME}), encoding="utf-8"
        )


def worsen_block(html: str, block: str) -> str | None:
    """KNOWN-BAD output (R-139-13; probe C's shape, a wrong span from the model): in the grid render, every COVERED row
    of every row-spanned group in column 0 carries ANOTHER group's label (or none) and its values rotated one column —
    each covered row then has more errors than the legacy writer's slid row. The groups' own rows are left as written.
    Edited in the block's own bytes; None when the table has no such group."""
    from oi433_l17.instrument import _raw_rows, label_rows

    from km.evalx.ocr_normalize import plan_table_grid

    plan = plan_table_grid(html)
    if plan.outcome != "grid":
        return None
    view_of = {r: v for v, r in enumerate(plan.kept)}
    lrows = set(label_rows(html))
    groups = [
        (r, view_of[r], rs)
        for r, c, rs, _cs, _t in plan.cells
        if rs > 1 and c == 0 and r in view_of and view_of[r] in lrows
    ]
    if not groups:
        return None
    raw = _raw_rows(block)
    labels = [raw[v][1][0] for _r, v, _ in groups]
    lines = block.split("\n")
    for gi, (r, _v0, rs) in enumerate(groups):
        other = labels[(gi + 1) % len(labels)] if len(labels) > 1 else "  "
        for dr in range(1, rs):
            v = view_of.get(r + dr)
            if v is None or v >= len(raw):
                continue
            line_i, cells = raw[v]
            vals = list(cells[1:])
            lines[line_i] = "|" + "|".join([other, *vals[-1:], *vals[:-1]]) + "|"
    return "\n".join(lines)


def worsen_labels_only(html: str, block: str) -> str | None:
    """KNOWN-BAD, LABELS-ONLY (review MAJOR-1; R-139-13): every COVERED row of every row-spanned group in column 0 carries
    ANOTHER group's label (values untouched) — the grid writer's own harm, which only the WRONG FILL term (c) sees."""
    from oi433_l17.instrument import _raw_rows, label_groups

    from km.evalx.ocr_normalize import plan_table_grid

    if plan_table_grid(html).outcome != "grid":
        return None
    groups = [g for g in label_groups(html) if g["col"] == 0 and g["covered"]]
    if len(groups) < 2:
        return None
    raw = _raw_rows(block)
    labels = [raw[g["own"]][1][0] for g in groups]
    lines = block.split("\n")
    for gi, g in enumerate(groups):
        other = labels[(gi + 1) % len(labels)]
        for v in g["covered"]:
            line_i, cells = raw[v]
            lines[line_i] = "|" + "|".join([other, *cells[1:]]) + "|"
    return "\n".join(lines)


#: D-207 MAJOR-B: the SCAN-ONLY HARM known-bad worsens this many SCANNED tables (labels-only): 5 of the 14 scanned
#: written merged-body tables (0.36 > 0.20, term (d) fails) but 5 of the 29 pooled ones (0.17 <= 0.20, pooled (c) holds).
SCAN_ONLY_HARM_TABLES = 5


def worsen_grid(run_root: Path, htmls: dict[str, str], how: str = "rotated") -> int:
    """KNOWN-BAD (R-139-13): the grid arm's OUTPUT synthesized worse (:func:`worsen_block`) in the replay's tables
    file; the emissions are untouched. ``how="scan-only"``: labels-only on the first SCAN_ONLY_HARM_TABLES SCANNED
    tables only (a harm the pooled terms do not see). Returns the tables changed."""
    f = run_root / "local-only" / "replay" / "tables.jsonl"
    rows = [json.loads(x) for x in jsonl_lines(f.read_text(encoding="utf-8")) if x.strip()]
    n = 0
    for t in rows:
        if how == "scan-only" and (t.get("stratum") != "scanned" or n >= SCAN_ONLY_HARM_TABLES):
            continue
        fn = worsen_labels_only if how in ("labels", "scan-only") else worsen_block
        w = fn(htmls[t["table_id"]], t["blocks"]["grid"])
        if w is not None and w != t["blocks"]["grid"]:
            t["blocks"]["grid"] = w
            n += 1
    f.write_text(
        "".join(json.dumps(t, ensure_ascii=False, sort_keys=True) + "\n" for t in rows),
        encoding="utf-8",
    )
    return n


PARAMS = {  # the proposed PREREG params (r3: floors set from the whole-rule simulation, c4-sim.out)
    "floor_in_min": 40,
    "floor_merged_min": 20,
    "worse_max_share": 0.15,
    "better_min_share_merged": 0.5,
    "wrong_fill_max_share": 0.20,
    "plant_detect_min": 0.75,
    "plant_min_n": 12,
    "cannot_judge_max": 0.2,
    "scanned_merged_min": 12,  # D-207 MAJOR-B: the (d) SCANS minimum, set by the controller
}


def chain(
    work: Path,
    *,
    known_bad: str | bool = False,
    advisor_on: str | None = None,
    requeue: bool = True,
) -> dict[str, Any]:
    """The whole synthetic chain in ``work`` (wiped first). Returns the counts + the verdict + the report text."""
    from oi433_l17 import instrument as I
    from oi433_l17 import replay as R
    from oi433_l17 import verdict as V

    from km.common.config import load_config

    if work.exists():
        shutil.rmtree(work)
    run_root, pages_root, private, tx = (
        work / "run",
        work / "pages",
        work / "private",
        work / "transcripts",
    )
    pages = synthetic_pages()
    write_capture(run_root, pages_root, pages)
    rl = work / "rendered.tsv"
    rl.write_text(
        "sha256\tpage\tlang\tformat\tsource_in\tsource_mb\n"
        + "".join(x + "\n" for x in rendered_rows(pages)),
        encoding="utf-8",
    )
    counts = R.build(run_root, base_toml=load_config().toml, rendered_list=rl)
    htmls = I.emission_htmls(run_root)
    how = known_bad if known_bad in ("labels", "scan-only") else "rotated"
    worsened = worsen_grid(run_root, htmls, how) if known_bad else 0
    res: dict[str, Any] = {"replay": counts, "worsened": worsened, "waves": {}}
    for wave in ("R1", "R2"):
        res["waves"][wave] = I.build_shards(
            run_root, wave, private, pages_root=pages_root, html_of=htmls
        )
        rate_wave(
            run_root, wave, private, tx, htmls, advisor_on=advisor_on if wave == "R1" else None
        )
        res["waves"][wave]["audit"] = I.audit(run_root, wave, private, [tx])
        oob = sorted(res["waves"][wave]["audit"]["out_of_bounds"])
        if oob and requeue:
            # D-139: ONE fresh re-dispatch per out-of-bounds shard under a NEW id; the old transcript matches nothing
            new = [I.requeue(run_root, wave, sid, private) for sid in oob]
            rate_wave(run_root, wave, private, tx, htmls, only=new)
            res["waves"][wave]["requeued"] = len(new)
            res["waves"][wave]["audit_after_requeue"] = I.audit(run_root, wave, private, [tx])
        if I.audit(run_root, wave, private, [tx]).get("audit_record"):
            ans = I.collect(run_root, wave, private)
            (private / f"answers-{wave}.jsonl").write_text(
                "".join(json.dumps(r, sort_keys=True) + "\n" for r in ans), encoding="utf-8"
            )
    tables = [
        json.loads(x)
        for x in jsonl_lines((run_root / "local-only/replay/tables.jsonl").read_text())
        if x
    ]
    rtl_sha, rtl_page = pages[RTL_PAGE][0], pages[RTL_PAGE][1]
    for t in tables:
        t["language"] = "fa" if (t["sha256"], t["page"]) == (rtl_sha, rtl_page) else "synthetic"
        # D-225 m4: one scanned document stands for a corpus-made SIMULATED scan (report-only lines)
        t["scan_kind"] = "simulated" if t["sha256"] == pages[SIMULATED_SCAN_PAGE][0] else "scanned"
    a1f, a2f = private / "answers-R1.jsonl", private / "answers-R2.jsonl"
    if not a1f.is_file():
        res["outcome"] = "NO AUDIT"
        return res

    def load(f: Path) -> dict[str, dict]:
        return {r["table_id"]: r for r in (json.loads(x) for x in jsonl_lines(f.read_text()) if x)}

    d, text = V.score(
        tables,
        load(a1f),
        load(a2f) if a2f.is_file() else None,
        V.load_params_dict(PARAMS),
        safety_defects=counts["safety_defects"],
        capture_complete=counts["capture_complete"],
        unchecked_pages=counts["self_check_unchecked"],
    )
    res.update(outcome=d["outcome"], decision=d, report=text)
    return res


def c1_pairs() -> list[tuple[str, bool]]:
    """C1: (pair name, folds to ONE view) for irrelevant and relevant render differences."""
    from oi433_l17.instrument import fold

    base = "| Group | No |\n| --- | --- |\n| Pumps 1 | 1 |"
    pipe = "| H | I |\n| --- | --- |\n| a \\| b | c |"
    pairs = {
        "nbsp-for-space": (base, base.replace("Pumps 1", "Pumps\u00a01")),
        "thin-space-and-zero-width": (base, base.replace("Pumps 1", "Pumps\u2009\u200b1")),
        "cell-padding": (base, base.replace("| Pumps 1 | 1 |", "|Pumps 1   |   1|")),
        "escaped-pipe-with-padding": (pipe, pipe.replace("| a \\| b | c |", "|a \\|  b|c|")),
        "RELEVANT label moved a column": (base, "| Group | No |\n| --- | --- |\n| 1 | Pumps 1 |"),
        "RELEVANT label emptied": (base, "| Group | No |\n| --- | --- |\n|  | 1 |"),
    }
    return [(name, fold(x) == fold(y)) for name, (x, y) in pairs.items()]


def committed_layouts() -> list[list[dict]]:
    """Every committed dots layout array (the r1 parity set: sessions 97-99 bake-off legs, the session-118 OI-433 pack,
    the committed dots fixtures), de-duplicated — the SAME set ``test_ocr_dots_tables_r1`` pins."""
    import subprocess

    repo = Path(__file__).resolve().parents[3]
    files = subprocess.run(
        [
            "git",
            "ls-files",
            "eval/reports/session-9[789]/w8-4/*raw.jsonl",
            "eval/reports/session-118/w9b/oi433/*raw.jsonl",
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    out: list[list[dict]] = []
    seen: set[str] = set()
    for rel in files:
        for line in jsonl_lines((repo / rel).read_text(encoding="utf-8")):
            try:
                raw = json.loads(line).get("dots_layout_json")
                els = json.loads(raw) if isinstance(raw, str) else raw
            except (json.JSONDecodeError, AttributeError, TypeError):
                continue
            key = json.dumps(els, sort_keys=True)
            if isinstance(els, list) and all(isinstance(e, dict) for e in els) and key not in seen:
                seen.add(key)
                out.append(els)
    for f in sorted((repo / "tests" / "evalx" / "fixtures" / "ocr" / "dots").glob("*.json")):
        out.append(json.loads(f.read_text(encoding="utf-8")))
    return out


def committed_replay(work: Path) -> tuple[dict[str, Any], bool]:
    """SAFETY + determinism over every committed layout, each replayed as one captured page through all three arms
    (twice: the two builds must be byte-identical). Layouts the layout reader cannot read are counted, not replayed."""
    from oi433_l17 import replay as R

    from km.common.config import load_config
    from km.evalx.ocr_normalize import dots_json_to_markdown

    pages = []
    unreadable = 0
    for i, els in enumerate(committed_layouts()):
        try:
            dots_json_to_markdown(els)
        except (AttributeError, TypeError, ValueError, KeyError, IndexError):
            unreadable += 1
            continue
        pages.append((hashlib.sha256(f"committed-{i}".encode()).hexdigest(), 1, els))
    outs = []
    for k in ("a", "b"):
        if (work / k).exists():
            shutil.rmtree(work / k)
        write_capture(work / k / "run", work / k / "pages", pages)
        outs.append(R.build(work / k / "run", base_toml=load_config().toml))
    same = all(
        (work / "a/run/local-only/replay" / f).read_bytes()
        == (work / "b/run/local-only/replay" / f).read_bytes()
        for f in ("tables.jsonl", "pages.jsonl")
    )
    outs[0]["layouts_unreadable"] = unreadable
    return outs[0], same


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--work", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument(
        "--c1-out", type=Path, default=None, help="also: the C1 fold pairs + attribution lines"
    )
    ap.add_argument(
        "--committed-out", type=Path, default=None, help="also: SAFETY over every committed layout"
    )
    a = ap.parse_args(argv)
    import logging

    logging.disable(
        logging.WARNING
    )  # the page loop's per-page warnings (synthetic text only) stay off the console
    good = chain(a.work / "good")
    good2 = chain(a.work / "good2")
    bad = chain(a.work / "bad", known_bad="labels")
    bad_rot = chain(a.work / "bad-rot", known_bad="rotated")
    scan_only = chain(a.work / "scan-only", known_bad="scan-only")
    adv = chain(a.work / "adv", advisor_on="R1-S01")
    det_tables = (a.work / "good/run/local-only/replay/tables.jsonl").read_bytes() == (
        a.work / "good2/run/local-only/replay/tables.jsonl"
    ).read_bytes()
    lines = [
        "L17 SYNTHETIC CHAIN (made-up pages; no corpus text; no model) — evidence for the card's C1 / C3 / C4 rows",
        f"replay pages {good['replay']['pages_replayed']} IN tables {good['replay']['in_tables']} merged-body "
        f"{good['replay']['merged_body_tables']} safety defects {good['replay']['safety_defects']} outcomes "
        + json.dumps(good["replay"]["outcomes"], sort_keys=True),
        f"waves R1 tables {good['waves']['R1']['tables']} shards {good['waves']['R1']['shards']} planted "
        f"{good['waves']['R1']['planted']}; R2 tables {good['waves']['R2']['tables']}",
        f"synthetic known-good arms through the real scorer: verdict {good['outcome']}",
        f"synthetic known-worse LABELS-ONLY grid output (R-139-13, wrong labels in covered rows, values untouched, "
        f"{bad['worsened']} tables): verdict {bad['outcome']}",
        f"synthetic known-worse ROTATED grid output (R-139-13, wrong labels and rotated values, "
        f"{bad_rot['worsened']} tables): verdict {bad_rot['outcome']}",
        "strata (D-207): "
        + json.dumps(good["replay"]["strata"], sort_keys=True)
        + f"; judged scanned merged-body tables the grid wrote {good['decision']['n_scanned_wrote']} (minimum "
        f"{PARAMS['scanned_merged_min']}); right-to-left tables 1 (language fa)",
        f"synthetic known-worse SCAN-ONLY HARM grid output (D-207 MAJOR-B, labels-only on {scan_only['worsened']} "
        f"SCANNED tables only): verdict {scan_only['outcome']}; pooled terms "
        + json.dumps(
            {k: v for k, v in scan_only["decision"]["terms"].items() if k != "d_scans"},
            sort_keys=True,
        )
        + f"; (d) SCANS {scan_only['decision']['terms']['d_scans']}; FAIL on (d) alone "
        f"{scan_only['decision']['fail_on_d']}",
        f"C3 planted labels read not right, pooled R1 + R2: {good['decision']['planted'][0]} of "
        f"{good['decision']['planted'][1]}",
        f"synthetic advisor call in shard R1-S01 (D-139): audit out-of-bounds "
        f"{len(adv['waves']['R1']['audit']['out_of_bounds'])} classes "
        + json.dumps(
            sorted({c for v in adv["waves"]["R1"]["audit"]["out_of_bounds"].values() for c in v})
        )
        + f"; requeued {adv['waves']['R1'].get('requeued', 0)} to a fresh rater, audit record after requeue "
        f"{bool(adv['waves']['R1'].get('audit_after_requeue', {}).get('audit_record'))}; scorer outcome {adv['outcome']}",
        f"capture self-check: checked {good['replay']['self_checked']} unchecked "
        f"{good['replay']['self_check_unchecked']} capture complete {good['replay']['capture_complete']}",
        f"deterministic rebuild: tables.jsonl byte-identical {det_tables}; report byte-identical "
        f"{good['report'] == good2['report']}",
    ]
    c1 = [
        "L17 C1 IRRELEVANCE (the instrument's fold, instrument.fold; and the scorer's mechanism attribution on the "
        "synthetic known-worse chain)",
        *[f"C1 fold pair {name}: one view {same}" for name, same in c1_pairs()],
        "C1 attribution REPORT-ONLY, synthetic rotated known-worse grid output: worse tables "
        f"{bad_rot['decision']['n_worse']}, mechanism classes: "
        + json.dumps(
            {
                r.split(", cause ")[1].split(":")[0]: int(r.rsplit(": ", 1)[1])
                for r in bad_rot["report"].splitlines()
                if r.startswith("REPORT-ONLY grid worse, cause ")
            }
        ),
    ]
    if a.c1_out is not None:
        a.c1_out.write_text("\n".join(c1) + "\n", encoding="utf-8")
    lines.append("--- known-good report ---")
    lines += good["report"].splitlines()
    lines.append("--- known-worse (labels-only) report ---")
    lines += bad["report"].splitlines()
    lines.append("--- known-worse (rotated) report ---")
    lines += bad_rot["report"].splitlines()
    lines.append("--- known-worse (scan-only harm) report ---")
    lines += scan_only["report"].splitlines()
    a.out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:14]))
    ok = (
        good["outcome"] == "PASS"
        and bad["outcome"] == "FAIL"
        and bad_rot["outcome"] == "FAIL"
        and scan_only["outcome"] == "FAIL"
        and scan_only["decision"]["fail_on_d"]
        and det_tables
    )
    if a.committed_out is not None:
        c, same = committed_replay(a.work / "committed")
        cl = [
            "L17 SAFETY HARNESS over every committed dots layout (r1 parity set; replayed through all three arms)",
            f"committed layouts replayed {c['pages_replayed']} unreadable {c['layouts_unreadable']} excluded "
            + json.dumps(c["excluded"], sort_keys=True),
            f"SAFETY defects {c['safety_defects']} classes "
            + json.dumps(c["safety_defect_classes"], sort_keys=True),
            f"IN tables {c['in_tables']} on {c['in_pages']} pages; merged-body {c['merged_body_tables']}; grid pages "
            f"bytes changed {c['pages_bytes_changed_grid']}; max page byte ratio grid/legacy "
            f"{c['max_page_byte_ratio_grid_over_legacy']}",
            "outcomes " + json.dumps(c["outcomes"], sort_keys=True),
            f"REV.10 (c) of term (c) WRONG FILL on the committed layouts: grid-written merged-body tables "
            f"{c['grid_written_merged_body_tables']}, covered rows the grid FILLED {c['grid_filled_covered_rows']}; "
            f"excluded tables "
            + json.dumps(c["excluded_tables"], sort_keys=True)
            + f"; kit defects {c['kit_defects']}",
            "blocks not located in their arm's PageText "
            + json.dumps(c["blocks_not_located"], sort_keys=True),
            f"deterministic replay: two builds byte-identical {same}",
        ]
        a.committed_out.write_text("\n".join(cl) + "\n", encoding="utf-8")
        print("\n".join(cl))
        ok = ok and same and c["safety_defects"] == 0
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover
    random.seed(SEED)
    sys.exit(main())
