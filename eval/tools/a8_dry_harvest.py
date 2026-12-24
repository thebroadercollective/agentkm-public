"""A8 L1 — the DRY figure harvest (design §10 L1 item 10; plan binding A8-B4).

Answers the three questions the build cannot answer from a fixture: **how many figures
would A8 recover per document, how many graphics would it drop and why, and are the caps
sized right** — measured over the promoted run manifest (`eval/real/corpus/manifest.json`),
with **model calls disabled** (the routes are parse-side work; nothing here calls a model,
and nothing here writes to the database).

Four rules, each of them a trap this tool must not walk into:

* ``--derived`` is a SCRATCH root and never ``/srv/km/derived``. The export writer writes
  clips under ``pages/<sha>/`` — the same grammar the live tree uses — and
  ``normalize._existing_figures`` would treat anything it found there as a live figure of
  that document. The tool reports the bytes it wrote and DELETES the tree at the end.
* the **OI-45 route cannot be exercised with calls disabled** (no OCR ⇒ no
  ``ocr_abstained`` / ``ocr_near_blank`` to trigger on), so it is counted READ-ONLY from
  corpus A's persisted ``/srv/km/derived/pagetext/<sha>/*.json`` flags and labelled as
  such in the report. That is an observation of what the route WOULD have fired on, not a
  measurement of the route.
* the **census timing** on the live ``km`` is ``EXPLAIN`` + one bounded execution, under
  ``SET LOCAL statement_timeout`` / ``work_mem`` (OI-201). It is what earns or defers the
  §3 partial index (migration ``0042``).
* nothing is inferred about a format the manifest does not carry.

Usage::

    PYTHONPATH=$PWD/src python eval/tools/a8_dry_harvest.py \\
        --derived /tmp/a8-harvest --out eval/reports/session-75/a8-l1
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import uuid
from collections import Counter
from itertools import repeat
from pathlib import Path
from typing import Any

from km.common.config import load_config
from km.ingest.figures import figure_config
from km.ingest.parse import PARSERS, DocInfo, normalize_format

#: Formats whose parser has a figure route. Everything else is reported as "no route".
ROUTED = {"pdf", "docx", "pptx", "html", "mhtml"}


def _docinfo(row: dict[str, Any]) -> DocInfo:
    return DocInfo(
        doc_id=uuid.uuid4(),
        sha256=str(row["sha256"]),
        ext=str(row.get("format") or Path(row["path"]).suffix.lstrip(".")),
        source_type=str(row.get("source_type") or "other"),
        meta={"identified_format": str(row.get("format") or "")},
        filename=Path(row["path"]).name,
    )


def _route_of(row: dict[str, Any], cfg: dict) -> tuple[Any, str]:
    """(DocInfo, format) for a manifest row — "" when this row has no parser at all.

    ``normalize_format`` RAISES `UnsupportedFormatError` for an extension no parser
    handles (`text`, `py`, `eml`, …), and the corpus-wide run walked straight into it on
    row 173 after 45 minutes of work (the 20-row sample never reached one). An
    unroutable row is data about the corpus, not an error: it is counted under
    ``by_format`` as `unrouted` and skipped.
    """
    doc = _docinfo(row)
    try:
        return doc, normalize_format(doc, cfg)
    except Exception:
        return doc, "unrouted"


def _harvest_one(row: dict[str, Any], derived_str: str, cfg: dict) -> dict[str, Any]:
    """Parse ONE manifest row and return its record. Runs in a worker process.

    Everything it needs is picklable (a manifest row, a path string, the toml dict) and
    everything it returns is JSON — no `DroppedGraphic` crosses the process boundary.
    """
    derived = Path(derived_str)
    path = Path(row["path"])
    doc, fmt = _route_of(row, cfg)
    if fmt not in ROUTED or not path.is_file():
        return {"format": fmt, "routed": False}
    started = time.monotonic()
    try:
        parsed = PARSERS[fmt](path, doc, derived, cfg, lambda: None)
    except Exception as exc:  # a corpus file the incumbent parser also fails on
        return {
            "format": fmt,
            "routed": True,
            "error": {"file": path.name, "format": fmt, "error": type(exc).__name__},
        }
    n_figures = sum(len(pt.figures) for pt in parsed.pagetexts)
    # Bytes are accounted PER DOCUMENT and the document's clips are then removed: the
    # whole corpus at once is ~6 GB of scratch for a number we only need summed.
    # Fold m5: the FIGURE clips only. `pages/<sha>/` also holds the page RENDERS the pdf
    # parser writes for OCR-routed pages (`NNNN.png`), which are not figures and which the
    # incumbent wrote too — counting them overstated "bytes of clips".
    doc_bytes = _figure_bytes(derived / "pages" / doc.sha256)
    shutil.rmtree(derived / "pages" / doc.sha256, ignore_errors=True)
    shutil.rmtree(derived / "pagetext" / doc.sha256, ignore_errors=True)
    return {
        "format": fmt,
        "routed": True,
        "by_kind": dict(Counter(d.kind for d in parsed.drops)),
        "by_reason": dict(Counter(d.reason for d in parsed.drops)),
        "doc": {
            "file": path.name,
            "sha256": doc.sha256,
            "format": fmt,
            "source_type": doc.source_type,
            "figures": n_figures,
            # Fold m6: figures exported on a CAPPED route. `max_figures_per_doc` sizing may
            # only be read off THIS number — the incumbent PDF raster route and the OI-45
            # page route export uncapped, and counting them made one 745-figure manual look
            # "at the cap" when only its vector half was ever budgeted.
            "figures_capped_routes": getattr(parsed, "capped_figures", 0),
            "drops": len(parsed.drops),
            "drop_kinds": dict(Counter(d.kind for d in parsed.drops)),
            "figure_bytes": doc_bytes,
            "seconds": round(time.monotonic() - started, 2),
        },
    }


def harvest(
    manifest: Path, derived: Path, cfg: dict, limit: int | None, jobs: int = 1
) -> dict[str, Any]:
    """The corpus walk. ``jobs`` > 1 fans the per-document parses out across processes.

    Each document is independent (its own sha-keyed scratch subtree, pruned when its bytes
    are counted), so the aggregate is identical whatever the fan-out — the per-document
    list is sorted before it is reported, and nothing here depends on document ORDER. The
    serial run is ~2 h on this box, which is a long time to hold a lane open for a number.
    """
    rows = json.loads(manifest.read_text())["files"]
    if limit:
        rows = rows[:limit]
    per_doc: list[dict[str, Any]] = []
    by_kind: Counter[str] = Counter()
    by_reason: Counter[str] = Counter()
    by_format: Counter[str] = Counter()
    figures_by_format: Counter[str] = Counter()
    errors: list[dict[str, str]] = []
    total_bytes = 0

    def absorb(result: dict[str, Any]) -> None:
        nonlocal total_bytes
        by_format[result["format"]] += 1
        if not result.get("routed"):
            return
        if "error" in result:
            errors.append(result["error"])
            return
        doc_row = result["doc"]
        by_kind.update(result["by_kind"])
        by_reason.update(result["by_reason"])
        figures_by_format[result["format"]] += doc_row["figures"]
        total_bytes += doc_row["figure_bytes"]
        per_doc.append(doc_row)
        # A per-document progress line on STDERR: a corpus-wide run is long and its only
        # other output is the final payload, which makes "still working" and "wedged on a
        # 696-page manual" look identical from outside.
        print(
            f"[{len(per_doc)}] {doc_row['file']} ({doc_row['format']}) "
            f"figures={doc_row['figures']} drops={doc_row['drops']} {doc_row['seconds']}s",
            file=sys.stderr,
            flush=True,
        )

    if jobs > 1:
        from concurrent.futures import ProcessPoolExecutor

        with ProcessPoolExecutor(max_workers=jobs) as pool:
            for result in pool.map(_harvest_one, rows, repeat(str(derived)), repeat(cfg)):
                absorb(result)
    else:
        for row in rows:
            absorb(_harvest_one(row, str(derived), cfg))
    return {
        "documents_parsed": len(per_doc),
        "jobs": jobs,
        "by_format": dict(by_format),
        "figures_by_format": dict(figures_by_format),
        "figures_total": sum(figures_by_format.values()),
        "drops_by_kind": dict(by_kind),
        "drops_by_reason": dict(by_reason),
        "drops_total": sum(by_kind.values()),
        "errors": errors,
        "per_doc": sorted(per_doc, key=lambda d: -d["figures"])[:40],
        "cap_sizing": _cap_sizing(per_doc, cfg),
        "figure_bytes_total": total_bytes,
    }


def _cap_sizing(per_doc: list[dict[str, Any]], cfg: dict) -> dict[str, Any]:
    """Are `max_figures_per_doc` and `audit_rows_per_doc` sized for this corpus?

    Two figure counters, not one (fold m6). ``max_figures_per_doc`` binds ONLY the capped
    routes (pdf-vector, docx/pptx/html/mhtml image parts); the incumbent PDF raster route
    and the OI-45 page route export with ``enforce_caps=False``. A "documents at the cap"
    number computed over TOTAL figures therefore over-reports the sizing question the
    E-smoke §F.6 sitting will read — the corpus's worst manual carries 745 figures and
    would have been reported at the cap although only its vector half is budgeted.
    """
    settings = figure_config(cfg)
    figures = sorted((d["figures"] for d in per_doc), reverse=True)
    capped = sorted((d.get("figures_capped_routes", 0) for d in per_doc), reverse=True)
    drops = sorted((d["drops"] for d in per_doc), reverse=True)
    return {
        "max_figures_per_doc": settings["max_figures_per_doc"],
        "documents_at_or_over_the_figure_cap": sum(
            1 for n in capped if n >= int(settings["max_figures_per_doc"])
        ),
        "worst_capped_route_figure_counts": capped[:5],
        "figures_counted_for_the_cap": "capped routes only (the incumbent pdf-raster route"
        " and the OI-45 ocr-page route export uncapped)",
        "worst_figure_counts_all_routes": figures[:5],
        "audit_rows_per_doc": settings["audit_rows_per_doc"],
        "documents_over_the_audit_cap": sum(
            1 for n in drops if n > int(settings["audit_rows_per_doc"])
        ),
        "worst_drop_counts": drops[:5],
        "drop_warn_per_doc": settings["drop_warn_per_doc"],
        "documents_over_the_warn_line": sum(
            1 for n in drops if n > int(settings["drop_warn_per_doc"])
        ),
    }


def oi45_readonly_census(pagetext_root: Path) -> dict[str, Any]:
    """The OI-45 route, counted from PERSISTED flags — NOT exercised (calls disabled).

    A page whose transcription abstained or came back near-blank is exactly the page the
    v1 route turns into ONE whole-page figure. Read-only over
    ``derived/pagetext/<sha>/*.json``; no model call, no write, no database.
    """
    docs = 0
    pages = 0
    flagged_docs = 0
    abstained = 0
    near_blank = 0
    if not pagetext_root.is_dir():
        return {"available": False, "root": str(pagetext_root)}
    for sha_dir in sorted(p for p in pagetext_root.iterdir() if p.is_dir()):
        docs += 1
        hit = 0
        for artifact in sha_dir.glob("*.json"):
            pages += 1
            try:
                payload = json.loads(artifact.read_text())
            except (OSError, ValueError):
                continue
            if payload.get("ocr_abstained"):
                abstained += 1
                hit += 1
            elif payload.get("ocr_near_blank"):
                near_blank += 1
                hit += 1
        flagged_docs += 1 if hit else 0
    return {
        "available": True,
        "root": str(pagetext_root),
        "sha_dirs": docs,
        "pagetext_artifacts": pages,
        "documents_with_a_flagged_page": flagged_docs,
        "ocr_abstained_pages": abstained,
        "ocr_near_blank_pages": near_blank,
        "would_become_page_figures": abstained + near_blank,
        "labelled": (
            "READ-ONLY observation of persisted flags — the route itself was NOT exercised"
            " (model calls disabled, so no OCR runs and neither flag can be produced)"
        ),
    }


#: The census's own SQL shape, with the warn line BOUND (fold m5: it was hard-coded `20`,
#: so a `[figures].drop_warn_per_doc` change would have been timed against a stale line).
_CENSUS_SQL = (
    "SELECT count(*) FILTER (WHERE n > 0) AS docs_with_drops,"
    " count(*) FILTER (WHERE n > :warn) AS docs_over_warn"
    " FROM (SELECT COALESCE((meta->>'graphics_dropped_n')::int,"
    " jsonb_array_length(COALESCE(meta->'graphics_dropped', '[]'::jsonb))) AS n"
    " FROM km.documents) d"
)


def census_timing(dsn: str | None, cfg: dict | None = None) -> dict[str, Any]:
    """Time `figures.drop_census`'s query on the LIVE corpus (read-only, bounded).

    This is the measurement that earns or defers the §3 partial index: with the census
    moved off `km.audit_log` neither reader needs one, and the "earn it by measurement"
    rule (migrations 0026/0035/0038) wants a number before a migration.
    """
    if not dsn:
        return {"ran": False, "reason": "no DSN"}
    from sqlalchemy import (
        create_engine,  # noqa: I001
        text,
    )

    from km.common.db import _to_sqlalchemy_url  # psycopg3 URL + the km search_path

    engine = create_engine(
        _to_sqlalchemy_url(dsn), connect_args={"options": "-csearch_path=km,public"}
    )
    warn = int(figure_config(cfg or {})["drop_warn_per_doc"])
    out: dict[str, Any] = {"ran": True, "dsn_db": dsn.rsplit("/", 1)[-1], "drop_warn_per_doc": warn}
    with engine.connect() as conn:
        conn.execute(text("SET LOCAL statement_timeout = '10s'"))
        conn.execute(text("SET LOCAL work_mem = '16MB'"))
        plan = conn.execute(
            text("EXPLAIN (FORMAT JSON) " + _CENSUS_SQL), {"warn": warn}
        ).scalar_one()
        out["plan"] = plan if isinstance(plan, list) else json.loads(str(plan))
        started = time.monotonic()
        row = conn.execute(text(_CENSUS_SQL), {"warn": warn}).mappings().one()
        out["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
        out["result"] = dict(row)
        out["documents"] = conn.execute(text("SELECT count(*) FROM km.documents")).scalar_one()
    engine.dispose()
    return out


def _dir_bytes(root: Path) -> int:
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())


def _figure_bytes(root: Path) -> int:
    """Only the figure clips — `pages/<sha>/NNNN-fNN.png` (fold m5)."""
    return sum(p.stat().st_size for p in root.glob("*-f??.png") if p.is_file())


def _driver_dsn() -> str | None:
    """OI-570: the census DSN from the process environment only (no /etc/km/env fallback). An unset / empty /
    unparseable DSN routes into census_timing's own graceful "no DSN" branch (c13b r1 MINOR-3a) — never to km."""
    from km.common.config import DsnRefused, driver_dsn

    try:
        return driver_dsn(allow_production=True)
    except DsnRefused:
        return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="A8 dry figure harvest (no model calls)")
    ap.add_argument("--derived", required=True, help="SCRATCH derived root — never /srv/km/derived")
    ap.add_argument("--out", default="eval/reports/session-75/a8-l1")
    ap.add_argument("--manifest", default="eval/real/corpus/manifest.json")
    ap.add_argument(
        "--limit",
        type=int,
        default=0,
        help="parse only the FIRST N manifest rows (a sample in manifest order, not a"
        " random sample and not a rate — say so wherever its numbers are quoted)",
    )
    ap.add_argument("--keep-scratch", action="store_true")
    ap.add_argument(
        "--jobs", type=int, default=1, help="parse this many documents in parallel processes"
    )
    ap.add_argument("--no-census", action="store_true", help="skip the live km census timing")
    args = ap.parse_args(argv)

    derived = Path(args.derived).resolve()
    if str(derived).startswith("/srv/km/derived"):
        raise SystemExit(
            "refusing to write into /srv/km/derived: normalize._existing_figures would treat"
            " these clips as live figures of those documents (plan binding A8-B4)"
        )
    derived.mkdir(parents=True, exist_ok=True)
    cfg = load_config()
    started = time.monotonic()
    payload: dict[str, Any] = {
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "manifest": args.manifest,
        "scratch_root": str(derived),
        "model_calls": "DISABLED (no route in this tool calls a model)",
        # Fold m5: whether this payload is the CORPUS or the first N rows, in the payload
        # itself — a sample's numbers are not rates and must never be quoted as such.
        "limit": args.limit or None,
        "scope": (
            f"the FIRST {args.limit} manifest rows (sample, manifest order)"
            if args.limit
            else "the whole promoted run manifest"
        ),
        "figures_config": figure_config(cfg.toml),
    }
    payload["harvest"] = harvest(
        Path(args.manifest), derived, cfg.toml, args.limit or None, max(1, args.jobs)
    )
    payload["oi45_route"] = oi45_readonly_census(Path("/srv/km/derived/pagetext"))
    payload["census_timing"] = (
        {"ran": False, "reason": "--no-census"}
        if args.no_census
        else census_timing(_driver_dsn(), cfg.toml)
    )
    payload["scratch_bytes_written"] = _dir_bytes(derived)
    payload["elapsed_s"] = round(time.monotonic() - started, 1)
    if not args.keep_scratch:
        shutil.rmtree(derived, ignore_errors=True)
        payload["scratch_deleted"] = True
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "harvest.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    (out / "harvest.md").write_text(render_markdown(payload))
    print(json.dumps({k: v for k, v in payload.items() if k != "harvest"}, indent=2)[:2000])
    return 0


def render_markdown(p: dict[str, Any]) -> str:
    h = p["harvest"]
    lines = [
        "# A8 dry harvest — figures and drops over the promoted run manifest",
        "",
        f"- scope: **{p.get('scope', 'the whole promoted run manifest')}**",
        f"Generated {p['generated_utc']}. Model calls: {p['model_calls']}.",
        f"Scratch root `{p['scratch_root']}` — {p['harvest']['figure_bytes_total']:,} figure"
        f" bytes written (accounted per document and pruned as it went; residue at the end"
        f" {p['scratch_bytes_written']:,} B), tree deleted: {p.get('scratch_deleted', False)}.",
        "",
        "## Figures recovered",
        "",
        f"- documents parsed: **{h['documents_parsed']}**",
        f"- figures: **{h['figures_total']}**, by format: `{h['figures_by_format']}`",
        f"- drops: **{h['drops_total']}**, by kind: `{h['drops_by_kind']}`",
        f"- by reason: `{h['drops_by_reason']}`",
        f"- parser errors: {len(h['errors'])} — `{h['errors'][:5]}`",
        "",
        "## Cap sizing",
        "",
        "```json",
        json.dumps(h["cap_sizing"], indent=2),
        "```",
        "",
        "## OI-45 route (READ-ONLY, not exercised)",
        "",
        "```json",
        json.dumps(p["oi45_route"], indent=2),
        "```",
        "",
        "## Census timing on the live `km` (bounded, read-only)",
        "",
        "```json",
        json.dumps(p["census_timing"], indent=2)[:4000],
        "```",
        "",
        "## Per document (top 40 by figures recovered)",
        "",
        "| file | format | figures | drops | kinds | s |",
        "|---|---|---|---|---|---|",
    ]
    for d in h["per_doc"]:
        lines.append(
            f"| {d['file']} | {d['format']} | {d['figures']} | {d['drops']} |"
            f" {d['drop_kinds']} | {d['seconds']} |"
        )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())
