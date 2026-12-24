"""BR4a — the CANDIDATE EXTRACTOR (plan PLAN.txt r4 section 7 B6): the input to every judgement. READ ONLY on km, bounded by
the pilot documents' ids (``documents_sha256_key``, ``claims_doc_idx``, ``chunks_doc_idx``, ``jobs_doc_idx``).

* MODALITY (the plan's own predicate, p15): a claim is IMAGE iff its canonical [char_start, char_end) lies inside one
  ``documents.meta.figure_text_spans`` range; TEXT otherwise. NUMERIC = ``value_type = 'quantity'``.
* IMAGE referent = the figure crop the span's ``[[FIGURE <path>]]`` names (``figure_text_regions`` over the canonical text,
  the production scanner — never re-spelled); TEXT referent = the claim's chunk text (a local-only file).
* THE HOLD OUTCOME (fold r3 MINOR-1, pre-registered): a document contributes candidates iff its ``extract`` job is DONE
  (a document held at resolve / relate still yields its minted claims — they carry the figure-text reason at extract time);
  a document whose extract is not done is LISTED as not ingested and contributes nothing.
* TEXT POOL: every text numeric claim when the pool is <= N_TXT (80), else a systematic pick (p10 ``pick``) over the pool
  ordered by (label, char_start). IMAGE: every image numeric claim (truth-read in full).
* PAGE CLASS (report breakdown, pre-registered here; FOLD-r3.txt): multi-chart = >= 2 exported figures on the source page;
  else chart-only = < 400 native chars; else chart+prose.
* The advisory-stamp assertion (section 7 ASSERT (a)) is counted here: every image claim must carry advisory_reason
  'figure_text' (``km.claims.figure_text.ADVISORY_REASON``).

Corpus text (claim fields, chunk text) goes ONLY to ``local-only/`` (gitignored); stdout is COUNTS ONLY.

    python -m figpilot.candidates --staging-tsv <s128f staging-files.tsv> [--out-dir local-only/candidates]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from figpilot import common as C
from figpilot import plan_model as PM

DERIVED = Path("/srv/km/derived")
N_TXT = 80
OUT_DIR = C.LOCAL_ONLY / "candidates"


def page_class(p: dict[str, Any]) -> str:
    if p["figures"] >= 2:
        return "multi-chart"
    return "chart-only" if p["native_chars"] < 400 else "chart+prose"


def _regions(canon: str) -> list[tuple[int, int, str]]:
    from km.ingest.figure_stage import figure_text_regions  # the production scanner

    return figure_text_regions(canon)


def default_canon_reader(derived: Path) -> Callable[[str], str]:
    """The default ``sha -> canon text`` reader of :func:`extract`: the canon EXACTLY as written (OI-633 / F-s128-3),
    never ``Path.read_text`` (universal newlines fold a CRLF and slide every later offset)."""
    from km.common.spanmap import read_canon_file

    return lambda sha: read_canon_file(derived / "canon" / f"{sha}.txt")


def doc_rows(conn: Connection, shas: dict[str, str]) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            "SELECT d.doc_id::text, d.sha256, d.language, d.status::text,"
            " CASE WHEN jsonb_typeof(d.meta->'figure_text_spans') = 'array' THEN d.meta->'figure_text_spans'"
            " ELSE '[]'::jsonb END,"
            " (SELECT string_agg(DISTINCT j.status, ',') FROM km.jobs j WHERE j.doc_id = d.doc_id AND j.stage = 'extract')"
            " FROM km.documents d WHERE d.sha256 = ANY(:s)"
        ),
        {"s": list(shas.values())},
    ).all()
    lab = {sha: label for label, sha in shas.items()}
    return [
        {
            "label": lab[r[1]],
            "doc_id": r[0],
            "sha256": r[1],
            "language": r[2],
            "status": r[3],
            "spans": [(int(a), int(b)) for a, b in r[4]],
            "extract_status": r[5] or "",
        }
        for r in rows
    ]


def claim_rows(conn: Connection, doc_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            "SELECT c.claim_id, c.chunk_id::text, c.char_start, c.char_end, c.entity_surface, c.attribute_surface,"
            " c.value_type, c.value_raw, c.value_norm, c.scope, c.effective_at::text, c.asserted_at::text,"
            " c.advisory_reason, c.language, k.page, k.char_start, k.char_end"
            " FROM km.claims c LEFT JOIN km.chunks k ON k.chunk_id = c.chunk_id"
            " WHERE c.doc_id = CAST(:d AS uuid) AND c.superseded_by IS NULL"
        ),
        {"d": doc_id},
    ).all()
    keys = (
        "claim_id chunk_id char_start char_end entity_surface attribute_surface value_type value_raw value_norm"
        " scope effective_at asserted_at advisory_reason language page chunk_start chunk_end"
    ).split()
    return [dict(zip(keys, r, strict=True)) for r in rows]


def extract(
    conn: Connection,
    shas: dict[str, str],
    *,
    derived: Path = DERIVED,
    out_dir: Path = OUT_DIR,
    pages: list[dict[str, Any]] | None = None,
    read_canon: Any = None,
) -> dict[str, Any]:
    """Write ``out_dir/candidates.jsonl`` (+ text referents) and return the COUNTS-ONLY summary."""
    from km.claims.figure_text import ADVISORY_REASON

    pages = pages if pages is not None else PM.pilot_pages()
    by_label: dict[str, list[dict[str, Any]]] = {}
    for p in pages:
        by_label.setdefault(p["label"], []).append(p)
    read_canon = read_canon or default_canon_reader(derived)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "text").mkdir(exist_ok=True)
    cnt: Counter[str] = Counter()
    img: list[dict[str, Any]] = []
    txt: list[dict[str, Any]] = []
    docs = doc_rows(conn, shas)
    seen = {d["label"] for d in docs}
    not_submitted = sorted(set(shas) - seen)
    not_ingested: list[str] = []
    for d in sorted(docs, key=lambda x: x["label"]):
        if "done" not in d["extract_status"].split(","):
            not_ingested.append(d["label"])
            continue
        canon = read_canon(d["sha256"])
        regions = _regions(canon)
        cnt["spans_meta"] += len(d["spans"])
        cnt["regions_scanner"] += len(regions)
        for c in claim_rows(conn, d["doc_id"]):
            cnt["claims_all"] += 1
            if c["value_type"] != "quantity":
                continue
            s, e = int(c["char_start"]), int(c["char_end"])
            in_span = any(a <= s and e <= b for a, b in d["spans"])
            lp = by_label.get(d["label"], [])
            cp = c["page"]
            src = next((p for p in lp if p["cut_page"] == cp), None)
            rec: dict[str, Any] = {
                "item_key": c["claim_id"],
                "item_id": C.item_id(c["claim_id"]),
                "label": d["label"],
                "doc_id": d["doc_id"],
                "modality": "image" if in_span else "text",
                "language": c["language"] or d["language"],
                "claim": {
                    "entity": c["entity_surface"],
                    "attribute": c["attribute_surface"],
                    "value_raw": c["value_raw"],
                    "unit": (c["value_norm"] or {}).get("unit")
                    if isinstance(c["value_norm"], dict)
                    else None,
                    "scope": c["scope"],
                    "effective_at": c["effective_at"],
                },
                "value_norm": c["value_norm"],
                "char_start": s,
                "cut_page": cp,
                "source_page": src["page"] if src else None,
                "page_class": page_class(src) if src else "unknown",
                "synthetic": False,
            }
            if in_span:
                reg = next((r for r in regions if r[0] <= s and e <= r[1]), None)
                rec["figure_path"] = str(derived / reg[2]) if reg else None
                cnt["img_qty"] += 1
                cnt["img_qty_no_figure_path"] += reg is None
                reasons = c["advisory_reason"] or []
                cnt["img_qty_with_figure_text_reason"] += ADVISORY_REASON in reasons
                img.append(rec)
            else:
                cs, ce = c["chunk_start"], c["chunk_end"]
                tp = out_dir / "text" / f"{c['chunk_id']}.txt"
                if cs is not None and not tp.exists():
                    tp.write_text(canon[int(cs) : int(ce)], encoding="utf-8")
                rec["text_path"] = str(tp)
                cnt["txt_qty_pool"] += 1
                txt.append(rec)
    txt.sort(key=lambda r: (r["label"], r["char_start"]))
    txt_sel = PM.p10().pick(txt, N_TXT)
    rows = img + txt_sel
    with open(out_dir / "candidates.jsonl", "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True, default=str) + "\n")
    sha = C.sha256_file(out_dir / "candidates.jsonl")
    ingested = sorted(seen - set(not_ingested))
    summary: dict[str, Any] = {
        "labels_ingested": ingested,
        "labels_not_ingested_extract_not_done": not_ingested,
        "labels_not_submitted": not_submitted,
        "n_pages_ingested": sum(len(by_label.get(lab, [])) for lab in ingested),
        "img_items": len(img),
        "txt_pool": len(txt),
        "txt_items": len(txt_sel),
        "candidates_sha256": sha,
        "by_label_modality": dict(
            sorted(Counter(f"{r['label']}:{r['modality']}" for r in rows).items())
        ),
        "by_page_class_modality": dict(
            sorted(Counter(f"{r['page_class']}:{r['modality']}" for r in rows).items())
        ),
        "by_language_modality": dict(
            sorted(Counter(f"{r['language']}:{r['modality']}" for r in rows).items())
        ),
        **{k: int(v) for k, v in sorted(cnt.items())},
    }
    summary["advisory_stamp_ok"] = summary.get("img_qty_with_figure_text_reason", 0) == len(img)
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="figpilot.candidates")
    ap.add_argument("--staging-tsv", required=True)
    ap.add_argument("--dsn", default=None)
    ap.add_argument("--expect-db", default="km")
    ap.add_argument("--out-dir", default=str(OUT_DIR))
    a = ap.parse_args(argv)
    from figpilot.meter import GuardError, open_ro

    dsn = a.dsn or os.environ.get("KM_DATABASE_URL")
    if not dsn:
        print("REFUSED: no DSN", file=sys.stderr)
        return C.EXIT_USAGE
    try:
        conn = open_ro(dsn, a.expect_db)
    except GuardError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return C.EXIT_GUARD
    try:
        s = extract(conn, C.staging_labels(Path(a.staging_tsv)), out_dir=Path(a.out_dir))
    finally:
        conn.rollback()
        conn.close()
    for k, v in s.items():
        print(f"[candidates] {k}={json.dumps(v, sort_keys=True)}")
    if not s["advisory_stamp_ok"]:
        print(
            "[candidates] ASSERT (a) MISS: an image claim lacks advisory_reason 'figure_text' — relay"
        )
    return C.EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
