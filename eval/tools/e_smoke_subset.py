"""Derive the E-smoke subset from the promoted manifest — plan §E, executed, never hand-picked.

`docs/plans/evolution-2/e-smoke-plan.md` §E states the selection rule (steps 0–7) and says the
subset "is re-derived (not copied) at execution time, and `smoke-subset.json` is what the submit
loop reads". This is that derivation, committed (the session-66 appendix was produced by a
scratchpad copy of this logic). Read-only over the manifest; writes ONLY the output file named.

Bucket ``L`` (the ten other-language rows, OI-272) is handled per §E "OI-272": it is EXCLUDED from
the 30-row draw (so the draw is byte-identical to the pre-merge appendix) and then ADDED whole as
clause ``L`` when ``--with-other-lang`` is given — the recorded deviation from the 25–30 band.

Step 4b — the W9 TOP-UP cells (``--topup-cells``; W9-B plan T3b, owner ruling R-116-24 / C-2 "incl. every new
top-up genre/language cell and the xls/ppt rows", Fable r1 MAJOR-1 on the W9-B plan). DEFAULT OFF: without the flag the
draw is the W8-5 rule byte for byte. With it, AFTER step 4 and BEFORE clause ``L`` (so every W8-5 clause draws exactly
the row it drew), one row — or one PAIR — is added for each cell the core draw does not already cover, sha256 order:

* ``T en-es pair`` / ``T en-zh pair`` — one translation FAMILY drawn as a pair (its lowest-sha en member and its
  lowest-sha es/zh member). Family identity is lane CP's c08 rule (``eval/reports/session-110/lanes/cp/probes/
  c08_staged_counts.py`` over ``c03_counts.py``), copied below and pinned equal by a unit test — never a new rule.
  Families carrying a top-up row (bucket S110/S116) are tried first, then family-key order.
* ``T es native`` / ``T zh native`` — one es (zh) row that is NOT a member of an en-es (en-zh) family; the pairs already
  carry a translated member, so only a native row adds coverage. Top-up (S110/S116) rows are tried first, here and
  for the format cells.
* ``T xls`` / ``T xlsx`` / ``T pptx`` — one legacy .xls, one .xlsx, one .pptx/.ppt row (step 4's "pptx-or-xlsx" class
  draws only one of them).
* ``T new <source_type>/<language>`` — owner ruling R-118-8 (option (b)): one row for every genre/language cell that is
  NEW to the manifest (carried only by top-up rows, bucket S110/S116) and not yet drawn.

A cell with no candidate in the pool REFUSES (exit 3, the cell named) — never a silent 0. The per-cell reading is
written to ``smoke-subset.json`` under ``topup_cells`` (read it BY KEY). The SAME step (``apply_topup_cells``) is wired
into the W8-5 rule as executed at sessions 104/105 (``scripts/w8-5/sheet/w8_5_smoke_subset.py --topup-cells``), which is
the rule R-116-24 names; this Evolution-2 rule carries it too.

Usage:
    python eval/tools/e_smoke_subset.py                       # print the derivation + table
    python eval/tools/e_smoke_subset.py --with-other-lang --out smoke-subset.json
    python eval/tools/e_smoke_subset.py --with-other-lang --topup-cells --out smoke-subset.json   # the W9 smoke
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
MANIFEST = REPO / "eval/real/corpus/manifest.json"
#: step 0 — the two makespan monsters (Bitwig 696 pp, skripal inquiry 179 pp), by sha256 prefix
MONSTERS = {"c2eaa918938805d7", "1d8f7768d66859da"}
PAGE_CAP = 120
R1_TYPES = [
    "techdoc",
    "standard",
    "paper",
    "textbook",
    "contract",
    "email",
    "chat",
    "spreadsheet",
    "code",
]
R2_TYPES = ["techdoc", "standard"]
FORMAT_CLASSES = ["pdf", "html", "mhtml", "txt-or-md", "docx", "pptx-or-xlsx", "eml", "png"]
OTHER_LANG_BUCKET = "L"

# ---- step 4b: the W9 top-up cells ---------------------------------------------------------------------------------
#: lane CP's family rule. FAMILY_DIRS = c03_counts.DIRS + c08's "s110-top-up"; FAMILY_URL_LANG = c08's docs.python.org
#: 3.<minor> normaliser + c03_counts.URL_LANG; family_norm_url / family_keys = c03_counts.norm_url / acquisition_keys.
#: Copied (eval/reports/session-110/lanes/cp/probes/c03_counts.py + c08_staged_counts.py); pinned equal by
#: tests/unit/eval_tools/test_e_smoke_subset_topup.py.
FAMILY_DIRS = (
    "zh-sources",
    "zh-sources-en",
    "zh-scan-converted",
    "w8-3-top-up",
    "w9-top-up",
    "s110-top-up",
)
FAMILY_URL_LANG = (
    (re.compile(r"docs\.python\.org/(?:[a-z-]+/)?3\.\d+/"), "docs.python.org/3/"),
    (re.compile(r"developer\.mozilla\.org/[A-Za-z-]+/docs/"), "developer.mozilla.org/docs/"),
    (re.compile(r"install\.[a-z-]+\.txt$"), "install.txt"),
    (re.compile(r"index\.[a-z-]+\.html$"), "index.html"),
    (re.compile(r"docs\.python\.org/[a-z-]+/3/"), "docs.python.org/3/"),
    (re.compile(r"/translations/zh_CN"), ""),
    (re.compile(r"/handbook/zh/"), "/handbook/"),
    (re.compile(r"//cn\."), "//"),
    (re.compile(r"/zh-cn/"), "/"),
)
TOPUP_BUCKETS = ("S110", "S116")
TOPUP_PAIR_CELLS = (("T en-es pair", "es"), ("T en-zh pair", "zh"))
TOPUP_NATIVE_CELLS = (("T es native", "es"), ("T zh native", "zh"))
TOPUP_FORMAT_CELLS = (("T xls", ("xls",)), ("T xlsx", ("xlsx",)), ("T pptx", ("pptx", "ppt")))
TOPUP_CELLS = tuple(c for c, _ in TOPUP_PAIR_CELLS + TOPUP_NATIVE_CELLS + TOPUP_FORMAT_CELLS)
TOPUP_RULE = (
    "W9-B T3b top-up cells (R-116-24 C-2 read by owner ruling R-118-8 as option (b); W9-B plan Fable r1 MAJOR-1): after the "
    "format-coverage step, before clause L, one row (one pair) per uncovered instrument cell, then one row per uncovered "
    "source_type/language cell NEW to the manifest; top-up buckets first then sha256 order; families = lane CP c08 rule"
)


class TopupCellUnfillable(Exception):
    """A mandatory top-up cell has no candidate in the pool (exit 3)."""


def family_norm_url(url: str) -> str:
    out = "//" + url.split("://", 1)[-1]
    for pat, rep in FAMILY_URL_LANG:
        out = pat.sub(rep, out)
    return out.lstrip("/")


def family_keys(files: list[dict]) -> dict[str, str]:
    """sha256 -> family key for every FAMILY member (a row under one of FAMILY_DIRS); c03 acquisition_keys."""
    members = [r for r in files if r["path"].split("/")[-2] in FAMILY_DIRS]
    by_norm: dict[str, str] = {}
    for m in members:
        if m.get("pair_id") and m.get("acquisition_url"):
            by_norm[family_norm_url(m["acquisition_url"])] = m["pair_id"]
    out: dict[str, str] = {}
    for m in members:
        url = m.get("acquisition_url")
        n = family_norm_url(url) if url else "no-url:" + m["path"].split("/")[-1]
        out[m["sha256"]] = m.get("pair_id") or by_norm.get(n) or n
    return out


def family_languages(files: list[dict], keys: dict[str, str]) -> dict[str, set[str]]:
    langs: dict[str, set[str]] = collections.defaultdict(set)
    for r in files:
        k = keys.get(r["sha256"])
        if k is not None and r.get("language"):
            langs[k].add(r["language"])
    return langs


def _pair_families(
    rows: list[dict], keys: dict[str, str], fam_keys: set[str], lang: str
) -> list[str]:
    """Family keys with BOTH an en and a ``lang`` member among ``rows``."""
    seen: dict[str, set[str]] = collections.defaultdict(set)
    for r in rows:
        k = keys.get(r["sha256"])
        if k in fam_keys:
            seen[k].add(str(r.get("language")))
    return sorted(k for k, v in seen.items() if {"en", lang} <= v)


def topup_cell_counts(
    rows: list[dict], keys: dict[str, str], fam_langs: dict[str, set[str]]
) -> dict[str, int]:
    """The per-cell reading of a drawn row set (pure). Pairs count FAMILIES, the rest count rows."""
    out: dict[str, int] = {}
    for cell, lang in TOPUP_PAIR_CELLS:
        fams = {k for k, v in fam_langs.items() if {"en", lang} <= v}
        out[cell] = len(_pair_families(rows, keys, fams, lang))
    for cell, lang in TOPUP_NATIVE_CELLS:
        fams = {k for k, v in fam_langs.items() if {"en", lang} <= v}
        out[cell] = sum(
            1 for r in rows if r.get("language") == lang and keys.get(r["sha256"]) not in fams
        )
    for cell, fmts in TOPUP_FORMAT_CELLS:
        out[cell] = sum(1 for r in rows if r.get("format") in fmts)
    return out


def _ext(r: dict) -> str:
    return Path(r.get("path") or r.get("filename") or "").suffix.lower().lstrip(".")


def fclass(r: dict) -> str:
    f = r.get("format")
    e = _ext(r)
    if e == "eml":
        return "eml"
    if f in ("txt", "text") or e in ("md", "txt"):
        return "txt-or-md"
    if f in ("pptx", "xlsx"):
        return "pptx-or-xlsx"
    if f == "py":
        return "py"
    return str(f)


def derive(
    files: list[dict],
    *,
    with_other_lang: bool,
    topup_cells: bool = False,
) -> tuple[list[tuple[str, dict]], dict]:
    """Return [(clause, row)] in sha256 order plus a stats dict. Pure; no I/O.

    ``topup_cells`` adds step 4b (module docstring); raises :class:`TopupCellUnfillable` when a cell has no candidate.
    """
    excluded: list[dict] = []
    pool: list[dict] = []
    other_lang: list[dict] = []
    for r in files:
        if r.get("bucket") == OTHER_LANG_BUCKET:
            other_lang.append(r)
            continue
        pg = r.get("pages")
        if r["sha256"][:16] in MONSTERS or (isinstance(pg, int) and pg > PAGE_CAP):
            excluded.append(r)
            continue
        pool.append(r)
    pool.sort(key=lambda r: r["sha256"])  # step 5 tiebreak
    chosen: dict[str, tuple[str, dict]] = {}

    def take(clause: str, pred: Callable[[dict], bool], n: int = 1) -> int:
        got = 0
        for r in pool:
            if r["sha256"] in chosen or not pred(r):
                continue
            chosen[r["sha256"]] = (clause, r)
            got += 1
            if got >= n:
                break
        return got

    # step 1 — mandatory
    take("M1 de-html", lambda r: r.get("language") == "foreign", n=99)
    take(
        "M2a scan pdf en",
        lambda r: r.get("provenance") == "scan-converted"
        and r.get("format") == "pdf"
        and r.get("language_projected") == "en",
    )
    take(
        "M2b scan pdf ru",
        lambda r: r.get("provenance") == "scan-converted"
        and r.get("format") == "pdf"
        and r.get("language_projected") == "ru",
    )
    take(
        "M2c scan png",
        lambda r: r.get("provenance") == "scan-converted" and r.get("format") == "png",
    )
    take("M3 other", lambda r: r.get("source_type") == "other")
    take("M4a html en", lambda r: r.get("source_type") == "html" and r.get("language") == "en")
    take("M4b html ru", lambda r: r.get("source_type") == "html" and r.get("language") == "ru")
    # step 2 — stratified remainder (fixed quota)
    for t in R1_TYPES:
        take(f"R1 {t}", lambda r, t=t: r.get("source_type") == t)
    for t in R2_TYPES:
        take(f"R2 {t}+1", lambda r, t=t: r.get("source_type") == t)
    # step 3 — html remainder
    take("R3 html en", lambda r: r.get("source_type") == "html" and r.get("language") == "en", n=2)
    take("R3 html ru", lambda r: r.get("source_type") == "html" and r.get("language") == "ru")
    take("R3 html null", lambda r: r.get("source_type") == "html" and r.get("language") is None)
    # step 4 — format coverage, additive
    present = collections.Counter(fclass(r) for _, r in chosen.values())
    for cls in FORMAT_CLASSES:
        if present.get(cls, 0) == 0:
            take(f"F {cls}", lambda r, c=cls: fclass(r) == c)
    core = len(chosen)
    topup: dict[str, dict[str, Any]] | None = None
    if topup_cells:
        topup = apply_topup_cells(files, pool, chosen, new_cells=True)
    if with_other_lang:
        for r in sorted(other_lang, key=lambda r: r["sha256"]):
            chosen[r["sha256"]] = (f"L other-lang {r.get('language')}", r)
    rows = sorted(chosen.values(), key=lambda cr: cr[1]["sha256"])
    st = collections.Counter(r.get("source_type") for _, r in rows)
    stats = {
        "pool": len(pool),
        "excluded": len(excluded),
        "other_lang_rows": len(other_lang),
        "core": core,
        "total": len(rows),
        "html_share": round(100 * st["html"] / len(rows), 1),
        "by_source_type": dict(st),
        "by_language": dict(collections.Counter(str(r.get("language")) for _, r in rows)),
        "scan_rows": sum(
            1
            for _, r in rows
            if r.get("provenance") == "scan-converted" or r.get("format") == "png"
        ),
        "format_classes": dict(collections.Counter(fclass(r) for _, r in rows)),
    }
    if topup is not None:
        stats["topup_added"] = sum(v["added"] for v in topup.values())
        stats["topup_cells"] = topup
        stats["topup_genre_language_cells_report_only"] = topup_bucket_coverage(files, rows)
    return rows, stats


def cell_key(r: dict) -> str:
    """The bucket-agnostic genre/language cell of a row: ``source_type/language``."""
    return f"{r.get('source_type')}/{r.get('language')}"


def new_topup_cells(files: list[dict]) -> list[str]:
    """source_type/language cells carried by a top-up row (S110/S116) and by NO other row — i.e. NEW to the manifest the
    top-up was staged on (the live prefix is exactly the non-top-up rows)."""
    top = {cell_key(r) for r in files if r.get("bucket") in TOPUP_BUCKETS}
    old = {cell_key(r) for r in files if r.get("bucket") not in TOPUP_BUCKETS}
    return sorted(top - old)


def apply_topup_cells(
    files: list[dict],
    pool: list[dict],
    chosen: dict[str, tuple[str, dict]],
    *,
    new_cells: bool = True,
) -> dict[str, dict[str, Any]]:
    """Fill every uncovered top-up cell IN PLACE on ``chosen``; return the per-cell reading.

    Shared by this rule (step 4b) and the W8-5 rule (``scripts/w8-5/sheet/w8_5_smoke_subset.py`` step 5b). ``pool`` is the
    rule's CORE pool in sha256 order; ``chosen`` is read for the cells it already covers. Candidates carrying a top-up
    bucket (S110/S116) are tried first, then sha256 order, so the smoke mints a NEW top-up row where one exists.

    ``new_cells`` (default ON — owner ruling R-118-8, option (b), the reading of R-116-24's "every new top-up genre/language
    cell"; Fable r1 MAJOR-2 on the lane-SUB branch) additionally mandates n >= 1 for every source_type/language cell NEW to
    the manifest (:func:`new_topup_cells`), clause ``T new <cell>``; an unfillable one exits 3 like the others.
    """
    keys = family_keys(files)
    fam_langs = family_languages(files, keys)
    before = topup_cell_counts([r for _, r in chosen.values()], keys, fam_langs)
    result: dict[str, dict[str, Any]] = {}

    def add(clause: str, r: dict) -> int:
        if r["sha256"] in chosen:
            return 0
        chosen[r["sha256"]] = (clause, r)
        return 1

    for cell, lang in TOPUP_PAIR_CELLS:
        fams = {k for k, v in fam_langs.items() if {"en", lang} <= v}
        present = _pair_families([r for _, r in chosen.values()], keys, fams, lang)
        entry: dict[str, Any] = {"candidates": 0, "added": 0, "family_key": None}
        cands: dict[str, dict[str, list[dict]]] = collections.defaultdict(
            lambda: collections.defaultdict(list)
        )
        for r in pool:  # sha256 order
            k = keys.get(r["sha256"])
            if k in fams and r.get("language") in ("en", lang):
                cands[k][r["language"]].append(r)
        ok = sorted(
            (k for k, by in cands.items() if by["en"] and by[lang]),
            key=lambda k: (
                0
                if any(m["bucket"] in TOPUP_BUCKETS for m in cands[k]["en"] + cands[k][lang])
                else 1,
                k,
            ),
        )
        entry["candidates"] = len(ok)
        if present:
            entry["family_key"] = present[0]
        elif not ok:
            raise TopupCellUnfillable(
                f"{cell}: no family with both an en and a {lang} row in the pool"
            )
        else:
            k = ok[0]
            entry["family_key"] = k
            entry["added"] = add(cell, cands[k]["en"][0]) + add(cell, cands[k][lang][0])
        result[cell] = entry

    def topup_first(rows: list[dict]) -> list[dict]:
        return sorted(rows, key=lambda r: (r.get("bucket") not in TOPUP_BUCKETS, r["sha256"]))

    for cell, lang in TOPUP_NATIVE_CELLS:
        fams = {k for k, v in fam_langs.items() if {"en", lang} <= v}
        cand = [r for r in pool if r.get("language") == lang and keys.get(r["sha256"]) not in fams]
        result[cell] = _fill_one(cell, topup_first(cand), before[cell], add)
    for cell, fmts in TOPUP_FORMAT_CELLS:
        cand = [r for r in pool if r.get("format") in fmts]
        result[cell] = _fill_one(cell, topup_first(cand), before[cell], add)
    after = topup_cell_counts([r for _, r in chosen.values()], keys, fam_langs)
    for cell in TOPUP_CELLS:
        result[cell]["n_core"] = before[cell]
        result[cell]["satisfied_by_core"] = before[cell] > 0
        result[cell]["n"] = after[cell]
    if new_cells:
        for ck in new_topup_cells(files):
            clause = f"T new {ck}"
            n_before = sum(1 for _, r in chosen.values() if cell_key(r) == ck)
            cand = topup_first([r for r in pool if cell_key(r) == ck])
            entry = _fill_one(clause, cand, n_before, add)
            entry["n_core"] = n_before
            entry["satisfied_by_core"] = n_before > 0
            entry["n"] = sum(1 for _, r in chosen.values() if cell_key(r) == ck)
            result[clause] = entry
    return result


def _fill_one(
    cell: str, cand: list[dict], n_before: int, add: Callable[[str, dict], int]
) -> dict[str, Any]:
    entry: dict[str, Any] = {"candidates": len(cand), "added": 0}
    if n_before > 0:
        return entry
    if not cand:
        raise TopupCellUnfillable(f"{cell}: no candidate row in the pool")
    for r in cand:  # top-up first, then sha256 order; the first row not already drawn
        if add(cell, r):
            entry["added"] = 1
            break
    return entry


def topup_bucket_coverage(files: list[dict], rows: list[tuple[str, dict]]) -> dict[str, Any]:
    """REPORT-ONLY (no bar): the top-up rows' genre/language cells, BUCKET-AGNOSTIC (``source_type/language``).

    Per cell: top-up rows, rows in the live prefix (= every non-top-up row), NEW (0 prefix rows), drawn by any row, drawn by a
    TOP-UP row. The row cost of each reading of R-116-24's "every new top-up genre/language cell" is the count of uncovered
    cells under it (one row covers exactly one cell)."""
    top = collections.Counter(cell_key(r) for r in files if r.get("bucket") in TOPUP_BUCKETS)
    prefix = collections.Counter(cell_key(r) for r in files if r.get("bucket") not in TOPUP_BUCKETS)
    drawn = collections.Counter(cell_key(r) for _, r in rows)
    drawn_top = collections.Counter(
        cell_key(r) for _, r in rows if r.get("bucket") in TOPUP_BUCKETS
    )
    cells = {
        c: {
            "topup_rows": n,
            "live_prefix_rows": prefix.get(c, 0),
            "new": prefix.get(c, 0) == 0,
            "drawn": drawn.get(c, 0),
            "drawn_by_topup_row": drawn_top.get(c, 0),
        }
        for c, n in sorted(top.items())
    }
    new = [c for c, v in cells.items() if v["new"]]
    return {
        "cells": cells,
        "n_cells": len(cells),
        "new_cells": new,
        "new_cells_uncovered": [c for c in new if cells[c]["drawn"] == 0],
        "cells_not_drawn_by_topup_row": [
            c for c, v in cells.items() if v["drawn_by_topup_row"] == 0
        ],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", type=Path, default=MANIFEST)
    ap.add_argument(
        "--with-other-lang",
        action="store_true",
        help="add every bucket-L row (plan §E, OI-272 staged branch)",
    )
    ap.add_argument(
        "--topup-cells",
        action="store_true",
        help="step 4b: the W9 top-up cells (es/zh native, en-es/en-zh pairs, xls, xlsx, pptx); default OFF = W8-5 rule",
    )
    ap.add_argument("--out", type=Path, help="write smoke-subset.json here")
    ns = ap.parse_args(argv)
    raw = ns.manifest.read_bytes()
    msha = hashlib.sha256(raw).hexdigest()
    files = json.loads(raw)["files"]
    try:
        rows, stats = derive(
            files,
            with_other_lang=ns.with_other_lang,
            topup_cells=ns.topup_cells,
        )
    except TopupCellUnfillable as exc:
        print(f"REFUSED: top-up cell unfillable — {exc}", file=sys.stderr)
        return 3
    print(f"manifest {ns.manifest} sha256 {msha}  rows {len(files)}")
    print(json.dumps(stats, ensure_ascii=False))
    print("| sha256 (16) | clause | source_type | format | language | provenance | basename |")
    print("|---|---|---|---|---|---|---|")
    for clause, r in rows:
        print(
            f"| `{r['sha256'][:16]}…` | {clause} | {r.get('source_type')} | {r.get('format')} | {r.get('language')} | {str(r.get('provenance'))[:16]} | `{Path(r.get('path', '')).name}` |"
        )
    if ns.topup_cells:
        print("| top-up cell | n | n_core | added | candidates | family_key |")
        print("|---|---|---|---|---|---|")
        for c, v in stats["topup_cells"].items():
            print(
                f"| {c} | {v['n']} | {v['n_core']} | {v['added']} | {v['candidates']} | {v.get('family_key') or ''} |"
            )
    if ns.out:
        doc: dict[str, Any] = {
            "manifest_sha256": msha,
            "rule": "docs/plans/evolution-2/e-smoke-plan.md §E",
            "with_other_lang": ns.with_other_lang,
        }
        if ns.topup_cells:
            doc["topup_rule"] = TOPUP_RULE
            doc["topup_cells"] = stats["topup_cells"]
        ns.out.write_text(
            json.dumps(
                {
                    **doc,
                    "stats": stats,
                    "rows": [
                        {
                            "sha256": r["sha256"],
                            "path": r["path"],
                            "source_type": r.get("source_type"),
                            "clause": c,
                        }
                        for c, r in rows
                    ],
                },
                ensure_ascii=False,
                indent=1,
            )
            + "\n"
        )
        print(f"wrote {ns.out} ({len(rows)} rows)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
