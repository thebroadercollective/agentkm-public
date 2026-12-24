"""ING-2 leg L23 (OI-258; owner R-142-156 "Try synthetic pages", card C06-OI-258 option B): the driver and its reading.

    PYTHONPATH=<checkout>/src:<checkout>/eval/tools python -m oi258.l23 pages --substrate scan-sim
    PYTHONPATH=... python -m oi258.l23 drive --arm hybrid --substrate scan-sim --out <run>/oi258
    PYTHONPATH=... python -m oi258.l23 score --out <run>/oi258

SHELL. The ING-2 INSTR shell (``$PYI`` = ``env KM_SYSTEM_PHASE=ingestion PYTHONPATH=$CAND/src:$CAND/eval/tools $PY -B``):
the OCR code and the prompt are CAND's ``src`` / ``prompts``; the config is the km.toml next to that ``src``
(``km.common.config.DEFAULT_TOML``, unless ``KM_TOML`` names another) with the phase taken from ``KM_SYSTEM_PHASE``;
in the retrieval phase the OCR aliases have no cap and the drive REFUSES (rc 2) before any engine read.

WHAT IT READS. The dense-list pages of the OI-433 synthetic pack (``eval/synthetic-dots``), chosen by the pack's own
declaration and by nothing else: every page whose ``manifest.json`` ``per_page_targets`` names ``dense_list``. Card
C06-OI-258's cost line names that pool ("2 documents x 2 pages", README.md:22 "dense_list ... d2-references-en /
d5-spisok-ru | 1, 2"); the selection REFUSES unless it yields exactly ``EXPECTED_PAGES`` (4) pages, so a pack edit can
never silently change the page set. Each image is resolved inside THIS checkout (never the pilot-set jsonl's absolute
paths, which name the main checkout) and its sha256 is checked against the manifest before any call.

WHAT IT CALLS. One page = one pass through the PRODUCTION scanned-page path, ``km.ingest.ocr.transcribe_page_trusted``,
via ``ocr_bakeoff.pilot.transcribe_one`` (reused, not re-implemented: the routing rule and the escalate-once policy are
production's). ``--arm`` and ``--substrate`` are REQUIRED runline flags (EVAL.28: the instrument does not inherit the
``[ocr].hybrid_enabled`` lever it reads under); ``hybrid`` is the production route while km-ocr-dots is served
(``hybrid_enabled = "auto"``, OI-438), ``incumbent`` is km-ocr alone. The planned FIRST calls are one per page and the
driver refuses unless that is ``EXPECTED_CALLS`` (4, R-142-156 "4 reader calls"); production's own escalate-once retry
or a Picture re-route can add calls, and every call is counted in the summary. Pages fan out to the per-engine cap
(``resolve_fanout_width`` over the arm's aliases, the dispatcher's own resolver; OI-390, PLANE.13), never above the page
count; ``k``, the caps, the dispatcher mode and the PEAK in-flight are written to the summary. Every request
self-admits through the dispatcher on the client it wraps (``KM_DISPATCH_URL`` must be set). The doors of the
synthetic-pack arm driver ``oi433_arms`` are reused, not copied: the ENGINE-REPORTED identity of every alias the arm
touches is read before the first call (unreadable -> refuse) and after the last (a moved compared field -> the summary's
``engine_identity_moved`` is true and ``score`` prints the reading as VOID); the explicit-true ``hybrid`` arm skips
production's ``auto`` certified-root read, so it asserts the km-ocr-dots root itself (OI-421) and refuses otherwise.

WHAT IT WRITES. ``<out>/local-only/raw.jsonl`` (the transcripts: synthetic text, kept under local-only by LANE.09
convention), ``<out>/summary.json`` and ``<out>/reading.json`` (counts and ids only). Stdout is counts only.

THE READING (``score``; 0 model calls) is REPORT-ONLY and carries no verdict, bar or PASS/FAIL word (R-142-156 orders
the pages read and then a fourth test design by one lane; this leg is that design's input, not a test). Per page:
the declared list entries (``gold/<doc>.json`` ``pages[].list_entries``, written from the drawing data, never parsed
back) banded by the v2 matcher (``oi258.match_v2``: coverage and sibling-specific coverage, v1's K / bands), the
entry ordinals found as line ordinals in the transcript, and the v2 ordinal-gap detector D1 (``oi258.detectors_v2``).
CAVEAT carried from both v2 modules: they were fixed post hoc on the session-118 frozen pages and are pinned by no
PREREG; these synthetic pages were not among those pages.

Exit: 0 done; 2 refused before any call; 3 the score found no raw rows.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

from km.common.jsonl import jsonl_lines
from oi258 import detectors_v2, match_v2

REPO_ROOT = Path(__file__).resolve().parents[3]
PACK = Path("eval/synthetic-dots")
TARGET = "dense_list"
EXPECTED_PAGES = 4
EXPECTED_CALLS = 4
#: substrate flag -> the manifest's per-document page list
SUBSTRATES = {"scan-sim": "scan_sim_pages", "born-digital": "born_digital_pages"}
ARMS = ("hybrid", "incumbent")
#: the aliases one page holds a slot on, per arm (the width is the MIN cap over them)
ARM_ALIASES = {"hybrid": ("km-ocr-dots", "km-ocr"), "incumbent": ("km-ocr",)}


class Refusal(Exception):
    """A refusal before any model call (exit 2)."""


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_manifest(repo: Path = REPO_ROOT) -> dict:
    return json.loads((repo / PACK / "manifest.json").read_text(encoding="utf-8"))


def select_pages(
    substrate: str, repo: Path = REPO_ROOT, manifest: dict | None = None
) -> list[dict]:
    """The L23 page rows, in manifest order: every page whose ``per_page_targets`` names ``dense_list``.

    Refuses on an unknown substrate, a page count other than ``EXPECTED_PAGES``, a missing image or a sha256 that
    does not match the manifest."""
    if substrate not in SUBSTRATES:
        raise Refusal(f"--substrate must be one of {sorted(SUBSTRATES)}, got {substrate!r}")
    m = manifest if manifest is not None else load_manifest(repo)
    rows: list[dict] = []
    for doc in m.get("documents", []):
        targets = doc.get("per_page_targets") or {}
        pages = {int(p["page"]): p for p in doc.get(SUBSTRATES[substrate]) or []}
        for page_key in sorted(targets, key=int):
            if TARGET not in targets[page_key]:
                continue
            n = int(page_key)
            rec = pages.get(n)
            if rec is None:
                raise Refusal(f"{doc['doc']} page {n}: no {substrate} image in the manifest")
            image = repo / rec["path"]
            if not image.is_file():
                raise Refusal(f"{doc['doc']} page {n}: image missing at {rec['path']}")
            got = sha256_file(image)
            if got != rec["sha256"]:
                raise Refusal(
                    f"{doc['doc']} page {n}: image sha256 {got[:16]} != manifest {rec['sha256'][:16]}"
                )
            gold = repo / doc["gold"]["path"]
            if not gold.is_file() or sha256_file(gold) != doc["gold"]["sha256"]:
                raise Refusal(
                    f"{doc['doc']}: gold file missing or its sha256 moved from the manifest"
                )
            rows.append(
                {
                    "page_id": f"{doc['doc']}-p{n}-{substrate}",
                    "doc": doc["doc"],
                    "page": n,
                    "language": doc.get("language"),
                    "substrate": substrate,
                    "image_path": str(image),
                    "image_sha256": got,
                    "gold": str(gold),
                    "pack": "synthetic-dots",
                    "layout_class": TARGET,
                }
            )
    if len(rows) != EXPECTED_PAGES:
        raise Refusal(
            f"the manifest declares {len(rows)} {TARGET} pages, expected {EXPECTED_PAGES} "
            "(card C06-OI-258: 2 documents x 2 pages)"
        )
    return rows


def planned_first_calls(rows: list[dict]) -> int:
    """One reader call per page before any production retry (the routing rule's first call)."""
    return len(rows)


class PeakCounter:
    """The in-flight unit count's peak, thread-safe (the OI-390 'log the concurrency' half)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.now = 0
        self.peak = 0

    def wrap(self, fn: Any) -> Any:
        def inner(unit: Any) -> Any:
            with self._lock:
                self.now += 1
                self.peak = max(self.peak, self.now)
            try:
                return fn(unit)
            finally:
                with self._lock:
                    self.now -= 1

        return inner


def resolve_width(arm: str, toml: dict, n_pages: int) -> tuple[int, dict[str, int], str]:
    """``(width, caps, dispatcher mode)``: the MIN per-engine cap over the arm's aliases, never above the page count."""
    from km.evalx.adapters_live_retrieval import resolve_fanout_width

    k, caps, mode = resolve_fanout_width(list(ARM_ALIASES[arm]), toml, None)
    return max(1, min(int(k), n_pages)), dict(caps), str(mode)


# ------------------------------------------------------------------------------------------------------------ drive


def _counts_row(row: dict) -> dict:
    """A raw row reduced to counts and ids (no transcript text)."""
    calls = row.get("calls") or []
    return {
        "page_id": row.get("unit_id") or row.get("page_id"),
        "calls": len(calls),
        "aliases": [c.get("alias") for c in calls],
        "hybrid_route": row.get("hybrid_route"),
        "escalated": row.get("escalated"),
        "runaway_reason": row.get("runaway_reason"),
        "conf": row.get("conf"),
        "markdown_chars": len(row.get("markdown") or ""),
        "error": bool(row.get("error")),
        "error_kind": (row.get("error_kind") or "unclassified") if row.get("error") else None,
        "error_class": row.get("error_class") if row.get("error") else None,
    }


def drive(args: argparse.Namespace) -> int:
    if args.arm not in ARMS:
        raise Refusal(f"--arm must be one of {ARMS}, got {args.arm!r}")
    if not os.environ.get("KM_DISPATCH_URL"):
        raise Refusal(
            "KM_DISPATCH_URL is not set: every request self-admits through the dispatcher (PLANE.06)"
        )
    rows = select_pages(args.substrate)
    first = planned_first_calls(rows)
    if first != EXPECTED_CALLS:
        raise Refusal(f"{first} planned first calls, expected {EXPECTED_CALLS} (R-142-156)")
    out = Path(args.out).resolve()
    raw_dir = out / "local-only"
    if (out / "summary.json").exists() and not args.resume:
        raise Refusal(f"{out}/summary.json exists: a new --out, or --resume")

    import oi433_arms as arms
    from model_validator.common import open_raw_log, self_load
    from ocr_bakeoff import collapse_by_unit, pilot
    from ocr_bakeoff.record_llm import RecordingLLM

    from km.common import gateway_ledger
    from km.common.llm import LLMClient
    from km.ingest.ocr import load_ocr_prompt

    cfg = pilot.arm_config(args.arm)
    aliases = ARM_ALIASES[args.arm]
    try:  # first: a phase / served-set mismatch refuses before any engine read (rc 2, never a traceback)
        width, caps, mode = resolve_width(args.arm, cfg.toml, len(rows))
    except Exception as exc:  # noqa: BLE001 - FanoutNoCapError / FanoutWidthError / a malformed dispatch table
        raise Refusal(
            f"no per-engine cap for {list(aliases)}: {type(exc).__name__}: {str(exc)[:200]} "
            "(the INSTR shell sets KM_SYSTEM_PHASE=ingestion)"
        ) from exc
    # The doors of the synthetic-pack arm driver (oi433_arms), reused: the ENGINE-REPORTED identity of every alias the
    # arm touches is read before the first call (unreadable -> refuse), and the explicit-true hybrid arm, which skips
    # the `auto` certified-root door, asserts the dots root itself (OI-421).
    ident_before = {a: arms.live_identity_reader(a) for a in aliases}
    unread = [a for a in aliases if not (ident_before.get(a) or {}).get("root")]
    if unread:
        raise Refusal(f"engine identity unreadable for {unread}")
    if args.arm == "hybrid":
        door = arms.certification_refusal(ident_before, cfg.toml)
        if door:
            raise Refusal(door)
    prompt = load_ocr_prompt(cfg.toml)
    ctx = pilot.PilotCtx(
        config=cfg,
        llm=RecordingLLM(LLMClient(cfg, purpose=gateway_ledger.PURPOSE_EVAL)),
        heartbeat=None,
    )
    raw_dir.mkdir(parents=True, exist_ok=True)
    log = open_raw_log(
        raw_dir,
        probe=f"oi258-l23-{args.arm}",
        endpoints=list(ARM_ALIASES[args.arm]),
        resume=bool(args.resume),
        pack=str(PACK),
        trust_label="synthetic (OI-433 pack; report-only, R-142-156)",
        load_note=f"width {width}: the MIN per-engine cap {caps} over the arm's aliases, capped at {len(rows)} pages",
    )
    peak = PeakCounter()
    self_load(
        rows,
        peak.wrap(lambda row: pilot.transcribe_one(row, ctx, prompt, arm=args.arm)),
        width=width,
        log=log,
        unit_id=lambda r: str(r["page_id"]),
    )
    ident_after = {a: arms.live_identity_reader(a) for a in aliases}
    moved, moved_detail = arms.identity_moved(ident_before, ident_after, aliases)
    # D-238 fold (2): on --resume the leg spans drives, so this drive's start is compared with the FIRST drive's start
    # too (and that start is the one kept); any move, or a prior summary that cannot be read, marks the leg moved.
    ident_start = ident_before
    prior_path = out / "summary.json"
    if args.resume and prior_path.is_file():
        try:
            prior = json.loads(prior_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            prior = {}
        prior_start = prior.get("engine_identity_start") or {}
        p_moved, p_detail = arms.identity_moved(prior_start, ident_before, aliases)
        if p_moved:
            moved = True
            moved_detail = {**moved_detail, **{f"resume:{a}": v for a, v in p_detail.items()}}
        if prior.get("engine_identity_moved"):
            moved = True
        if prior_start:
            ident_start = prior_start
    unit_rows = [r for r in log.rows if r.get("unit_id")]
    # The LAST row per unit (RawLog keeps an errored row and retries it on --resume); every call ever spent is counted.
    latest, superseded = collapse_by_unit(unit_rows)
    pages = [_counts_row(r) for r in latest]
    calls_spent = sum(len(r.get("calls") or []) for r in unit_rows)
    log.close()
    summary = {
        "leg": "L23",
        "arm": args.arm,
        "substrate": args.substrate,
        "pages": len(rows),
        "planned_first_calls": first,
        "calls_total": calls_spent,
        "extra_calls": calls_spent - first,
        "errors": sum(1 for p in pages if p["error"]),
        "resumed_units": sorted(superseded),
        "width": width,
        "caps": caps,
        "dispatcher_mode": mode,
        "peak_in_flight": peak.peak,
        "engine_identity_moved": moved,
        "engine_identity_detail": moved_detail,
        "engine_identity_start": ident_start,
        "image_sha256": {r["page_id"]: r["image_sha256"] for r in rows},
        "rows": pages,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    print(
        "L23_DRIVE "
        + " ".join(
            f"{k}={summary[k]}"
            for k in (
                "arm",
                "substrate",
                "pages",
                "planned_first_calls",
                "calls_total",
                "extra_calls",
                "errors",
                "width",
                "peak_in_flight",
                "engine_identity_moved",
            )
        )
    )
    return 0


# ------------------------------------------------------------------------------------------------------------ score


def read_page(markdown: str, entries: list[str]) -> dict:
    """The counts-only reading of one transcript against its declared entries (no verdict)."""
    page = match_v2.page_grams(markdown)
    bands = {
        match_v2.RECOVERED: 0,
        match_v2.DEGRADED: 0,
        match_v2.ABSENT: 0,
        match_v2.UNREADABLE: 0,
    }
    spec = dict.fromkeys(bands, 0)
    for i, entry in enumerate(entries):
        bands[match_v2.band(match_v2.coverage(entry, page))] += 1
        siblings = entries[:i] + entries[i + 1 :]
        spec[match_v2.band(match_v2.specific_coverage(entry, siblings, page))] += 1
    want = [detectors_v2.ordinal(e) for e in entries]
    want_set = {n for n in want if n is not None}
    seen = [n for n in (detectors_v2.ordinal(ln) for ln in markdown.splitlines()) if n is not None]
    found = [n for n in seen if n in want_set]
    d1 = detectors_v2.d1_ordinal_gap(markdown)
    return {
        "entries": len(entries),
        "coverage_bands": bands,
        "specific_bands": spec,
        "ordinals_declared": len(want_set),
        "ordinals_found": len(set(found)),
        "ordinals_missing": sorted(want_set - set(found)),
        "ordinals_in_order": found == sorted(found),
        "d1_flag": d1["flag"],
        "d1_blocks": d1["blocks"],
        "d1_faults": d1["faults"],
    }


def score(args: argparse.Namespace) -> int:
    out = Path(args.out).resolve()
    raw = out / "local-only" / "raw.jsonl"
    rows = (
        [json.loads(ln) for ln in jsonl_lines(raw.read_text(encoding="utf-8")) if ln.strip()]
        if raw.is_file()
        else []
    )
    units = {}
    for r in rows:
        if r.get("unit_id"):
            units[r["unit_id"]] = r  # the LAST row per unit (a resumed error row is superseded)
    if not units:
        print("L23_SCORE no raw rows", file=sys.stderr)
        return 3
    drove = (
        json.loads((out / "summary.json").read_text(encoding="utf-8")).get("substrate")
        if (out / "summary.json").is_file()
        else None
    )
    if (
        drove != args.substrate
    ):  # D-238 fold (1): never score one substrate's raw log against another's page set
        raise Refusal(f"--substrate {args.substrate!r} but the drive's summary.json says {drove!r}")
    by_id = {r["page_id"]: r for r in select_pages(args.substrate)}
    reading: dict[str, Any] = {
        "leg": "L23",
        "report_only": True,
        "matcher": "oi258.match_v2",
        "pages": {},
    }
    for page_id, meta in by_id.items():
        r = units.get(page_id)
        gold = json.loads(Path(meta["gold"]).read_text(encoding="utf-8"))
        entries = next(p["list_entries"] for p in gold["pages"] if int(p["page"]) == meta["page"])
        if r is None or r.get("error") or r.get("markdown") is None:
            reading["pages"][page_id] = {"entries": len(entries), "read": False}
            continue
        reading["pages"][page_id] = {"read": True, **read_page(r["markdown"], entries)}
    summary_path = out / "summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
    reading["void"] = bool(summary.get("engine_identity_moved", True))
    (out / "reading.json").write_text(json.dumps(reading, indent=1) + "\n", encoding="utf-8")
    if reading["void"]:
        print(
            "L23_VOID engine identity moved or unread across the drive (summary.json); the reading below is VOID"
        )
    for page_id, p in reading["pages"].items():
        if not p.get("read"):
            print(f"L23_PAGE {page_id} read=False entries={p['entries']}")
            continue
        b = p["coverage_bands"]
        print(
            f"L23_PAGE {page_id} entries={p['entries']} recovered={b['RECOVERED']} degraded={b['DEGRADED']} "
            f"absent={b['ABSENT']} too_short={b['TOO_SHORT']} specific_absent={p['specific_bands']['ABSENT']} "
            f"ordinals_found={p['ordinals_found']}/{p['ordinals_declared']} in_order={p['ordinals_in_order']} "
            f"d1_flag={p['d1_flag']} d1_faults={p['d1_faults']}"
        )
    return 0


def pages_cmd(args: argparse.Namespace) -> int:
    rows = select_pages(args.substrate)
    for r in rows:
        print(
            f"L23_PAGESET {r['page_id']} sha256={r['image_sha256'][:16]} language={r['language']}"
        )
    print(f"L23_PAGESET n={len(rows)} planned_first_calls={planned_first_calls(rows)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="oi258.l23", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    pp = sub.add_parser("pages")
    pp.add_argument("--substrate", required=True, choices=sorted(SUBSTRATES))
    pd = sub.add_parser("drive")
    pd.add_argument("--arm", required=True, choices=list(ARMS))
    pd.add_argument("--substrate", required=True, choices=sorted(SUBSTRATES))
    pd.add_argument("--out", required=True)
    pd.add_argument("--resume", action="store_true")
    ps = sub.add_parser("score")
    ps.add_argument("--substrate", required=True, choices=sorted(SUBSTRATES))
    ps.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "pages":
            return pages_cmd(args)
        if args.cmd == "drive":
            return drive(args)
        return score(args)
    except Refusal as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
