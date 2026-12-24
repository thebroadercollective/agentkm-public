#!/usr/bin/env python3
"""OI-629 Row 3 — the PAIRED READER: R1 on one split of the arm registry (pilot = report-only + the gate's effect pool; test =
THE reading, floors applied). READ ONLY on km; no model call; report-only (D-IMPL-278).

The per-page CER is the PINNED scorer's own: eval/tools/score_ocr_differential.run_channel_cer (gold transcript, the page's
post-figure markdown as the prediction, the scorer's normalisation and runaway fields) over a sub-suite of the split's pairs.
run_channel_cer drops a QUARANTINED document (its status branch); a severe arm is expected to be quarantined often and still
carries its pagetext (PLAN p10), so the reader passes each document's row with its status DISCLOSED in the output and set to
"active" for scoring only — never a write.

REFUSALS (exit 2, no verdict): the registry is not pinned (load_suite warnings); scan_absent > 0 for the split (a scan half marked
in_corpus_manifest whose sha the live manifest lacks — the T2 guard's arm the sibling must pass, PLAN F6); a scan half not in km;
any page state not_in_db / no_pagetext / gold_transcript_missing / blank_gold_undisposed; any page scored as "missing_page" (CER
1.0 on an empty prediction); a B page with no W page (or vice versa); a gateway-visible serve change for any alias across the
split's IDENTITY-BEARING calls (ledger upstream x-litellm-model-id / api_base; a failed attempt without a model id is counted in
serve_identity.identity_less and disclosed, never a change); and, for
the TEST split only, R1's floors (>= 10 documents, >= 60 kept pairs).
DISCLOSED beside the verdict, never instead: per-arm document status / quarantine code; the verdict recomputed WITHOUT arm W's
fallback pages; the verdict recomputed WITHOUT marker-bearing pages ([[FIGURE / ```figure-text in either arm's markdown).

    python eval/tools/oi629/read.py --split pilot|test --out <gitignored run dir>/read-<split>.json [--expect-db km]
"""

from __future__ import annotations

import argparse
import collections
import dataclasses
import json
import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from oi629 import common as C  # noqa: E402
from oi629 import r1 as R  # noqa: E402

REFUSING_STATES = ("not_in_db", "no_pagetext", "gold_transcript_missing", "blank_gold_undisposed")
MARKERS = ("[[FIGURE", "```figure-text")
DERIVED = Path("/srv/km/derived")
LIVE_MANIFEST = C.REPO / "eval" / "real" / "corpus" / "manifest.json"


def pair_meta(pairs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """pair_id -> what the join needs (pure)."""
    out = {}
    for p in pairs:
        out[p["pair_id"]] = {
            "arm": p["arm"],
            "source": Path(p["digital"]["raw_path"]).name,
            "digital_sha": p["digital"]["sha256"],
            "scan_sha": p["scan"]["sha256"],
            "thin": set(p.get("thin_pages") or []),
            "fallback": set(p["scan"].get("degrade_fallback_pages") or [])
            if p["arm"] == "W"
            else set(),
        }
    return out


def join(
    rows: list[dict[str, Any]], meta: dict[str, dict[str, Any]], markers: set[tuple[str, int]]
) -> tuple[dict[str, dict[str, list[float]]], list[str]]:
    """(views, refusals). views: {"primary"|"no_w_fallback"|"no_markers": {source: [W-B deltas]}} (pure; tests pin it).

    ``markers`` holds (scan_sha, page) of marker-bearing pages; a pair page is cut from "no_markers" when EITHER arm's page is.
    """
    refusals: list[str] = []
    bad = collections.Counter(r["state"] for r in rows if r.get("state") in REFUSING_STATES)
    if bad:
        refusals.append(f"page states {dict(bad)} — the population is not whole")
    # branch review r1 MINOR-1: the pinned scorer scores a page with no pagetext (its document present) as an empty prediction,
    # CER 1.0, state "scored" — a +1.0 delta with no OCR effect behind it. Refused like no_pagetext.
    missing = sum(
        1 for r in rows if r.get("state") == "scored" and r.get("prediction") == "missing_page"
    )
    if missing:
        refusals.append(
            f"missing_page {missing} — scored pages with no pagetext (CER 1.0 on an empty prediction)"
        )
    cer: dict[tuple[str, str, int], float] = {}
    page_meta: dict[tuple[str, str, int], dict[str, Any]] = {}
    for r in rows:
        if r.get("state") != "scored" or r.get("cer") is None:
            continue
        m = meta[r["pair_id"]]
        page = int(r["page"])
        if page in m["thin"]:
            continue
        key = (m["digital_sha"], m["arm"], page)
        cer[key] = float(r["cer"])
        page_meta[key] = m
    views: dict[str, dict[str, list[float]]] = {
        "primary": {},
        "no_w_fallback": {},
        "no_markers": {},
    }
    for (dsha, arm, page), _ in sorted(cer.items()):
        other = "W" if arm == "B" else "B"
        if (dsha, other, page) not in cer:
            refusals.append(
                f"unjoined page: {page_meta[(dsha, arm, page)]['source']} p{page} arm {arm} has no arm {other}"
            )
            continue
        if arm != "B":
            continue
        mb, mw = page_meta[(dsha, "B", page)], page_meta[(dsha, "W", page)]
        d = cer[(dsha, "W", page)] - cer[(dsha, "B", page)]
        src = mb["source"]
        views["primary"].setdefault(src, []).append(d)
        if page not in mw["fallback"]:
            views["no_w_fallback"].setdefault(src, []).append(d)
        if (mb["scan_sha"], page) not in markers and (mw["scan_sha"], page) not in markers:
            views["no_markers"].setdefault(src, []).append(d)
    return views, refusals


def scan_absent(pairs: list[dict[str, Any]], live_shas: set[str]) -> list[str]:
    return [
        p["pair_id"]
        for p in pairs
        if p["scan"].get("in_corpus_manifest") and p["scan"]["sha256"] not in live_shas
    ]


def identity_from_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """{"engines": engine -> the distinct (x-litellm-model-id, api_base) pairs, "identity_less": engine -> n} (pure).

    Only rows whose gateway upstream CARRIES a model id enter the identity set (branch review r1 MAJOR-1): a failed attempt
    (e.g. a 500 during an engine restart) carries none, and folding it in would read ('None', 'None') as a serve change and void
    the reading. Such rows are counted per engine and disclosed, never refused on (R-122-21/29: an engine failure is not an
    item fault).
    """
    seen: dict[str, set[tuple[str, str]]] = collections.defaultdict(set)
    less: collections.Counter[str] = collections.Counter()
    for r in rows:
        up = r.get("upstream") or {}
        engine = str(r.get("engine") or r.get("model"))
        mid = up.get("x-litellm-model-id")
        if not mid:
            less[engine] += 1
            continue
        seen[engine].add((str(mid), str(up.get("x-litellm-model-api-base"))))
    return {
        "engines": {k: sorted(map(list, v)) for k, v in sorted(seen.items())},
        "identity_less": dict(sorted(less.items())),
    }


def serve_changes(ident: dict[str, Any]) -> list[str]:
    """Engines whose identity-bearing rows show more than one (model id, api_base) pair."""
    return sorted(k for k, v in ident["engines"].items() if len(v) > 1)


def ledger_identity(
    doc_ids: set[str], ledger_root: Path = C.LEDGER_ROOT, since_day: str | None = None
) -> dict[str, Any]:
    """identity_from_rows over every ledger row of these documents (gateway-only)."""
    rows: list[dict[str, Any]] = []
    if not doc_ids or not ledger_root.is_dir():
        return identity_from_rows(rows)
    for f in sorted(ledger_root.glob("*/*.jsonl")):
        if since_day and f.parent.name < since_day:
            continue
        with f.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"doc_id": "' not in line or not any(d in line for d in doc_ids):
                    continue
                r = json.loads(line)
                if r.get("doc_id") not in doc_ids:
                    continue
                rows.append(r)
    return identity_from_rows(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--split", required=True, choices=tuple(C.SPLITS))
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--registry", type=Path, default=C.REGISTRY_DIR)
    ap.add_argument("--live-manifest", type=Path, default=LIVE_MANIFEST)
    ap.add_argument("--expect-db", default="km")
    ap.add_argument("--derived", type=Path, default=DERIVED)
    ap.add_argument(
        "--ledger-since",
        default=None,
        help="YYYY-MM-DD: first ledger day scanned (the drive's T0 day)",
    )
    a = ap.parse_args(argv)

    import score_ocr_differential as S
    from figpilot.meter import open_ro

    from km.ingest.pagetext import read_pagetexts

    suite = S.load_suite(a.registry)
    refusals: list[str] = [f"registry: {w}" for w in suite.warnings]
    pairs = [p for p in suite.pairs if p.get("split") == a.split and not p.get("excluded")]
    live_shas = {
        r["sha256"] for r in json.loads(a.live_manifest.read_text(encoding="utf-8"))["files"]
    }
    absent = scan_absent(pairs, live_shas)
    if absent:
        refusals.append(
            f"scan_absent {len(absent)} (T2 guard arm): scan halves marked in_corpus_manifest not in the live manifest"
        )
    shas = sorted({p["scan"]["sha256"] for p in pairs})
    conn = open_ro(os.environ["KM_DATABASE_URL"], a.expect_db)
    try:
        from sqlalchemy import text

        docs = {
            r[0]: {"doc_id": r[1], "status": r[2], "quarantine_code": r[3]}
            for r in conn.execute(
                text(
                    "SELECT sha256, doc_id::text, status::text, quarantine_code FROM km.documents "
                    "WHERE sha256 = ANY(:s) LIMIT 200"
                ),
                {"s": shas},
            ).all()
        }
    finally:
        conn.rollback()
        conn.close()
    missing = [s[:12] for s in shas if s not in docs]
    if missing:
        refusals.append(f"{len(missing)} scan half(s) not in km: {missing}")
    scoring = {
        s: {**d, "status": "active"} for s, d in docs.items()
    }  # status disclosed below, never a drop
    sub = dataclasses.replace(suite, pairs=pairs)
    rows, _agg = S.run_channel_cer(
        sub, corpus_prep_root=C.CORPUS_PREP, derived_dir=a.derived, doc_by_sha=scoring
    )
    markers: set[tuple[str, int]] = set()
    for s in shas:
        for pt in read_pagetexts(a.derived, s):
            md = pt.markdown or ""
            if any(m in md for m in MARKERS):
                markers.add((s, int(pt.page)))
    meta = pair_meta(pairs)
    views, jr = join(rows, meta, markers)
    refusals += jr
    ident = ledger_identity({d["doc_id"] for d in docs.values()}, since_day=a.ledger_since)
    moved = serve_changes(ident)
    if moved:
        refusals.append(f"serve change (gateway-visible) during the split's calls: {moved}")
    apply_floors = a.split == "test"
    out: dict[str, Any] = {
        "split": a.split,
        "registry_content_hash": suite.content_hash_recomputed,
        "registry_pinned": suite.gold_is_pinned,
        "pairs": len(pairs),
        "states": dict(collections.Counter(r.get("state") for r in rows)),
        "status_disclosed": {
            f"{meta_row['source']}:{meta_row['arm']}": [
                docs.get(meta_row["scan_sha"], {}).get(k) for k in ("status", "quarantine_code")
            ]
            for meta_row in meta.values()
        },
        "marker_pages": len(markers),
        "serve_identity": ident,
        "refusals": refusals,
        "report_only": True,
        "dns_means": "no paired effect of at least 0.10 CER (never 'no effect')",
    }
    if not refusals:
        out["primary"] = R.read(views["primary"], apply_floors=apply_floors)
        out["sensitivity_no_w_fallback"] = R.read(views["no_w_fallback"], apply_floors=False)
        out["sensitivity_no_markers"] = R.read(views["no_markers"], apply_floors=False)
        out["deltas"] = views["primary"]  # CER differences only — no text
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    for r in refusals:
        print(f"REFUSAL: {r}")
    if refusals:
        return 2
    prim = out["primary"]
    print(
        f"[read {a.split}] documents {prim['documents']} pairs {prim['pairs']} R1 {prim.get('r1')} refusals {prim['refusals']}; "
        f"no-W-fallback {out['sensitivity_no_w_fallback'].get('r1')}; no-markers {out['sensitivity_no_markers'].get('r1')} "
        f"-> {a.out}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
