"""J0 — the publisher-data MAP (plan PLAN.txt r4 section 4 J0: one judgement per ingested page — which publisher sheet /
table / series the page reports). Publisher data stays under ``local-only/`` (as downloaded; sha256 in p12).

  index   every data file of a document (``local-only/data/P<n>_*``: .xlsx sheets, .csv files, a .zip's .xlsx members) is
          dumped sheet by sheet to ``local-only/data-csv/P<n>/<file>__<sheet>.csv`` and listed in
          ``local-only/data-index/P<n>.json`` (sheet name, rows, cols, csv path). Counts only on stdout.
  j0      the J0 batches: one item per INGESTED pilot page (label, cut page): its figure crops + the document's data index.
  map     J0 outputs -> ``local-only/data-map.json`` ``{"<label>:<cut_page>": [csv paths]}`` (the J1 input); a page J0 calls
          NO_DATA maps to [] and its J1 items read no data (NO_MATCH is then the expected verdict — the yield).
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

from figpilot import batches as B
from figpilot import common as C
from figpilot import plan_model as PM

DATA = C.LOCAL_ONLY / "data"
DATA_CSV = C.LOCAL_ONLY / "data-csv"
DATA_INDEX = C.LOCAL_ONLY / "data-index"
DERIVED_PAGES = Path("/srv/km/derived/pages")
J0_STATUS = ("MAPPED", "NO_DATA", "UNSURE")


def _safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s)[:80]


def _dump_xlsx(src: Any, stem: str, out: Path) -> list[dict[str, Any]]:
    import openpyxl

    wb = openpyxl.load_workbook(src, read_only=True, data_only=True)
    rows_out: list[dict[str, Any]] = []
    for ws in wb.worksheets:
        p = out / f"{_safe(stem)}__{_safe(ws.title)}.csv"
        n = cols = 0
        with open(p, "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            for row in ws.iter_rows(values_only=True):
                vals = ["" if v is None else v for v in row]
                while vals and vals[-1] == "":
                    vals.pop()
                w.writerow(vals)
                n += 1
                cols = max(cols, len(vals))
        rows_out.append(
            {"data_file": stem, "sheet": ws.title, "rows": n, "cols": cols, "csv": str(p)}
        )
    wb.close()
    return rows_out


def index_doc(
    doc: str, data_dir: Path = DATA, csv_root: Path = DATA_CSV, idx_root: Path = DATA_INDEX
) -> dict[str, Any]:
    out = csv_root / doc
    out.mkdir(parents=True, exist_ok=True)
    sheets: list[dict[str, Any]] = []
    files = sorted(data_dir.glob(f"{doc}_*"))
    for f in files:
        if f.suffix == ".xlsx":
            sheets += _dump_xlsx(f, f.name, out)
        elif f.suffix == ".csv":
            with open(f, encoding="utf-8", errors="replace", newline="") as fh:
                rows = list(csv.reader(fh))
            sheets.append(
                {
                    "data_file": f.name,
                    "sheet": f.stem,
                    "rows": len(rows),
                    "cols": max((len(r) for r in rows), default=0),
                    "csv": str(f),
                }
            )
        elif f.suffix == ".zip":
            with zipfile.ZipFile(f) as z:
                for m in sorted(n for n in z.namelist() if n.lower().endswith(".xlsx")):
                    with z.open(m) as fh:
                        import io

                        sheets += _dump_xlsx(io.BytesIO(fh.read()), f"{f.name}!{Path(m).name}", out)
    idx = {
        "doc": doc,
        "files": [f.name for f in files],
        "files_sha256": {f.name: C.sha256_file(f) for f in files},
        "sheets": sheets,
    }
    idx_root.mkdir(parents=True, exist_ok=True)
    (idx_root / f"{doc}.json").write_text(
        json.dumps(idx, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return idx


def j0_items(
    labels: list[str],
    shas: dict[str, str],
    pages_dir: Path = DERIVED_PAGES,
    idx_root: Path = DATA_INDEX,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for p in PM.pilot_pages():
        if p["label"] not in labels:
            continue
        figs = sorted(
            str(x) for x in (pages_dir / shas[p["label"]]).glob(f"{p['cut_page']:04d}-f*.png")
        )
        key = f"{p['label']}:{p['cut_page']}"
        items.append(
            {
                "item_id": C.item_id(key, salt="j0"),
                "item_key": key,
                "modality": "image",
                "label": p["label"],
                "cut_page": p["cut_page"],
                "page_figures": figs,
                "data_index_path": str(idx_root / f"{p['doc']}.json"),
            }
        )
    return items


def write_j0(
    items: list[dict[str, Any]],
    tag: str,
    blind_root: Path | None = None,
    key_root: Path | None = None,
) -> list[str]:
    blind_root = blind_root or B.BLIND
    key_root = key_root or B.keys_root()
    ids: list[str] = []
    order = sorted(items, key=lambda it: C.sha256_hex(f"{B.SEED}:{it['item_id']}"))
    size = B.BATCH_SIZE["J0-datamap"]
    for i in range(0, len(order), size):
        b = order[i : i + size]
        bid = f"J0-datamap-{tag}-{i // size + 1:03d}"
        blind = {
            "batch_id": bid,
            "role": "J0-datamap",
            "rubric": "rubric-j0-datamap.txt",
            "items": [
                {
                    "item_id": it["item_id"],
                    "page_figures": it["page_figures"],
                    "data_index_path": it["data_index_path"],
                }
                for it in b
            ],
        }
        key = {
            "batch_id": bid,
            "role": "J0-datamap",
            "items": [{"item_id": it["item_id"], "item_key": it["item_key"]} for it in b],
        }
        for root, obj in ((blind_root, blind), (key_root, key)):
            p = root / "J0-datamap" / f"{bid}.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(
                json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8"
            )
        ids.append(bid)
    return ids


def data_map(
    out_dir: Path, key_dir: Path, idx_root: Path = DATA_INDEX
) -> tuple[dict[str, list[str]], dict[str, int]]:
    keys: dict[str, str] = {}
    for f in sorted(key_dir.glob("*.json")):
        for r in json.loads(f.read_text("utf-8"))["items"]:
            keys[r["item_id"]] = r["item_key"]
    outs = B.load_outputs(out_dir)
    dmap: dict[str, list[str]] = {}
    counts = {s: 0 for s in J0_STATUS} | {"unknown_sheet": 0, "unanswered": 0}
    for iid, key in keys.items():
        o = outs.get(iid)
        if o is None:
            counts["unanswered"] += 1
            dmap[key] = []
            continue
        st = o.get("status")
        if st not in J0_STATUS:
            raise ValueError(f"J0 {iid}: status {st!r} not in {J0_STATUS}")
        counts[st] += 1
        doc = key.split("-")[0]
        idx = json.loads((idx_root / f"{doc}.json").read_text("utf-8"))
        by = {(s["data_file"], s["sheet"]): s["csv"] for s in idx["sheets"]}
        paths: list[str] = []
        for m in o.get("maps") or []:
            p = by.get((m.get("data_file"), m.get("sheet")))
            if p is None:
                counts["unknown_sheet"] += 1
            elif p not in paths:
                paths.append(p)
        dmap[key] = paths if st == "MAPPED" else []
    return dmap, counts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="figpilot.datamap")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ix = sub.add_parser("index")
    ix.add_argument("--docs", default="P1,P2,P3,P4")
    j0 = sub.add_parser("j0")
    j0.add_argument(
        "--labels", required=True, help="the INGESTED labels (candidates.py labels_ingested)"
    )
    j0.add_argument("--staging-tsv", required=True)
    j0.add_argument("--tag", required=True)
    mp = sub.add_parser("map")
    mp.add_argument("--out-dir", required=True)
    mp.add_argument("--key-dir", default=None)
    a = ap.parse_args(argv)
    if a.cmd == "index":
        for d in a.docs.split(","):
            idx = index_doc(d)
            print(f"[datamap] index {d} files={len(idx['files'])} sheets={len(idx['sheets'])}")
        return 0
    if a.cmd == "j0":
        items = j0_items(a.labels.split(","), C.staging_labels(Path(a.staging_tsv)))
        ids = write_j0(items, a.tag)
        print(
            f"[datamap] j0 items={len(items)} batches={len(ids)} figures={sum(len(i['page_figures']) for i in items)}"
        )
        return 0
    dmap, counts = data_map(
        Path(a.out_dir), Path(a.key_dir) if a.key_dir else B.keys_root() / "J0-datamap"
    )
    p = C.LOCAL_ONLY / "data-map.json"
    p.write_text(json.dumps(dmap, indent=1, sort_keys=True), encoding="utf-8")
    print(
        f"[datamap] map pages={len(dmap)} {' '.join(f'{k}={v}' for k, v in sorted(counts.items()))} sha256={C.sha256_file(p)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
