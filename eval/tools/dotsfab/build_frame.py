"""dotsfab ROW 1 — the FRAME of record and the systematic DRAW (plan dotsfab r2 sections 1-3). Counts only on stdout.

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/dotsfab/build_frame.py \
        --out <dir>/local-only/frame.jsonl [--draw-out <dir>/local-only/draw.json] \
        (--planning-seed N | --seed-from-commit <tag commit sha>) [--expect-frame-sha S --expect-n N]

Predicate (section 1): a PageText /srv/km/derived/pagetext/<sha256>/NNNN.json whose ``hybrid_route`` is in
{"dots", "dots_selected"} — the canon markdown is km-ocr-dots' own reading. Joined to km.documents by sha256 inside
``BEGIN READ ONLY`` + ``SET LOCAL statement_timeout`` with an ASSERTED ``current_database()`` (one sha256 = ANY(list)
read, index-backed); ``--documents-json`` replaces the read (tests, offline re-runs).
Strata (section 1 F-1): SYNTHETIC = a differential-gold scan half (page-aligned gold), NATURAL = every other frame page.
Exclusions (section 2): E1 the OI-608 held-out pack's figure pages (by (doc sha256, page)); E2 GOST 116798c3 p10 (the
KF-real control). Gold-derived fields (synthetic only): gold length, page CER through the REAL scorer helper
(score_ocr_differential.score_cer_page), the invented-token share (probe 05) and KFaith eligibility (CER < 0.02 and
>= 200 gold chars). The frame file carries NO page text (ids, route, conf, lengths, shas); it is written only under a
gitignored ``local-only/`` directory or outside the repository.
Frame of record (r2 MINOR-5): sha256 over the canonical jsonl + N (rows). ``--expect-frame-sha/--expect-n`` REFUSE
(exit 3) on any difference — a re-OCR between the tag and the build is a new PREREG revision, never a silent move.
Draw (section 3): within each stratum a SYSTEMATIC sample with a seeded random start over the eligible rows ordered by
(source_type, lang_group, [synthetic: tier], sha256, page); one ``random.Random(seed)`` serves NATURAL then SYNTHETIC.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import random
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

if (
    str(Path(__file__).resolve().parents[1]) not in sys.path
):  # run as a script: eval/tools on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotsfab import common as C  # noqa: E402


class FrameRefused(Exception):
    pass


def walk_pagetext(derived: Path) -> tuple[dict[str, int], list[dict[str, Any]]]:
    """(pages by route over every PageText on disk, the dots-route rows). No text is kept in a row."""
    route_n: collections.Counter[str] = collections.Counter()
    rows: list[dict[str, Any]] = []
    root = Path(derived) / "pagetext"
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        for f in sorted(d.glob("[0-9][0-9][0-9][0-9].json")):
            pt = json.loads(f.read_text(encoding="utf-8"))
            route = pt.get("hybrid_route") or "none"
            route_n[route] += 1
            if route not in C.DOTS_TEXT_ROUTES:
                continue
            md = pt.get("markdown") or ""
            page = int(pt["page"])
            rows.append(
                {
                    "sha256": d.name,
                    "page": page,
                    "route": route,
                    "ocr_conf": pt.get("ocr_conf"),
                    "n_chars": len(md),
                    "n_alnum": sum(c.isalnum() for c in md),
                    "has_figure_fence": "```figure-text" in md,
                    "markdown_sha256": C.sha256_text(md),
                    "raster_present": C.raster_path(derived, d.name, page).is_file(),
                }
            )
    return dict(sorted(route_n.items())), rows


def read_documents(dsn: str, shas: list[str], expect_db: str) -> dict[str, dict[str, Any]]:
    """sha256 -> {doc_id, source_type, language, status}; a READ-ONLY transaction whose database is ASSERTED."""
    import psycopg

    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("BEGIN READ ONLY")
        cur.execute("SET LOCAL statement_timeout = '30s'")
        cur.execute("select current_database()")
        row = cur.fetchone()
        db = row[0] if row else None
        if db != expect_db:
            raise FrameRefused(f"connected to {db!r}, expected {expect_db!r}")
        cur.execute(
            "select sha256, doc_id::text, source_type::text, coalesce(language, '∅'), status::text "
            "from km.documents where sha256 = any(%s)",
            (shas,),
        )
        out = {
            r[0]: {"doc_id": r[1], "source_type": r[2], "language": r[3], "status": r[4]}
            for r in cur.fetchall()
        }
        cur.execute("COMMIT")
    return out


def _default_cer(gold: str, pred: str) -> float:
    import score_ocr_differential as sod

    return float(sod.score_cer_page("dotsfab", gold, pred)["cer"])


def assemble(
    rows: list[dict[str, Any]],
    docs: Mapping[str, Mapping[str, Any]],
    gold_index: Mapping[str, Mapping[str, str]],
    oi608_pages: set[tuple[str, int]],
    *,
    derived: Path,
    corpus_prep: Path,
    cer_fn: Callable[[str, str], float] = _default_cer,
) -> list[dict[str, Any]]:
    """The frame rows: the walk's fields + the document join + stratum / exclusion / gold-derived fields."""
    kf = [
        r
        for r in rows
        if r["sha256"].startswith(C.KF_REAL["sha256_prefix"]) and r["page"] == C.KF_REAL["page"]
    ]
    if len(kf) != 1:
        raise FrameRefused(f"KF-real (E2) matches {len(kf)} frame rows, expected exactly 1")
    out = []
    for r in rows:
        meta = docs.get(r["sha256"])
        if meta is None:
            raise FrameRefused("a dots-route page's document is not in km.documents")
        f = dict(r)
        f.update(
            doc_id=meta["doc_id"],
            source_type=meta["source_type"],
            language=meta["language"],
            status=meta["status"],
            lang_group=C.lang_group(meta["language"]),
        )
        g = gold_index.get(r["sha256"])
        f["stratum"] = "synthetic" if g else "natural"
        if (r["sha256"], r["page"]) in oi608_pages:
            f["excluded"] = "oi608_pack_page"
        elif r is kf[0]:
            if not str(meta["doc_id"]).startswith(C.KF_REAL["doc_id_prefix"]):
                raise FrameRefused("KF-real's doc_id prefix does not match the pin")
            f["excluded"] = "kf_real_control"
        else:
            f["excluded"] = None
        f.update(
            gold_suite=None,
            tier=None,
            gold_chars=None,
            cer=None,
            invented_share=None,
            kfaith_eligible=False,
        )
        if g:
            f["gold_suite"], f["tier"] = g["suite"], g["tier"]
            gold = C.read_gold(g["transcript_dir"], r["page"], corpus_prep)
            if gold and gold.strip():
                md = C.read_markdown(derived, r["sha256"], r["page"])
                cer = cer_fn(gold, md)
                share = C.invented_token_share(md, gold)
                f.update(
                    gold_chars=len(gold),
                    cer=round(cer, 6),
                    invented_share=None if share is None else round(share, 6),
                    kfaith_eligible=bool(
                        cer < C.KFAITH_MAX_CER and len(gold) >= C.KFAITH_MIN_GOLD_CHARS
                    ),
                )
        out.append(f)
    return sorted(out, key=C.page_key)


def frame_identity(frame: list[dict[str, Any]]) -> tuple[str, int]:
    return C.sha256_bytes(C.canonical_jsonl(frame)), len(frame)


def eligible(frame: list[dict[str, Any]], stratum: str) -> list[dict[str, Any]]:
    """The stratum's draw frame in the pinned ORDER (section 3)."""
    rows = [r for r in frame if r["stratum"] == stratum and r["excluded"] is None]
    if stratum == "synthetic":
        return sorted(
            rows,
            key=lambda r: (r["source_type"], r["lang_group"], r["tier"], r["sha256"], r["page"]),
        )
    return sorted(rows, key=lambda r: (r["source_type"], r["lang_group"], r["sha256"], r["page"]))


def systematic(rows: list[dict[str, Any]], n: int, rng: random.Random) -> list[dict[str, Any]]:
    if n > len(rows):
        raise FrameRefused(f"draw n {n} exceeds the stratum frame {len(rows)}")
    step = len(rows) / n
    start = rng.random() * step
    picked = [rows[int(start + i * step)] for i in range(n)]
    if len({C.page_key(r) for r in picked}) != n:
        raise FrameRefused("duplicate page in a systematic draw")
    return picked


def draw(frame: list[dict[str, Any]], seed: int) -> dict[str, list[dict[str, Any]]]:
    rng = random.Random(seed)
    return {s: systematic(eligible(frame, s), C.N_DRAW[s], rng) for s in C.STRATA}


def drawn_ids_hash(rows: list[dict[str, Any]]) -> str:
    """Probe 06's drawn-ids digest (so the dry run is comparable byte for byte with the planning probe)."""
    return C.sha256_text(json.dumps(sorted((r["sha256"], r["page"]) for r in rows)))[:16]


def census(
    route_counts: Mapping[str, int],
    frame: list[dict[str, Any]],
    drawn: Mapping[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """COUNTS ONLY: the figures probes 01 / 02 / 05 / 06 / 10 printed, recomputed by the build."""
    out: dict[str, Any] = {
        "pages_by_route_on_disk": dict(route_counts),
        "frame_pages": len(frame),
        "frame_by_route": dict(sorted(collections.Counter(r["route"] for r in frame).items())),
        "frame_docs": len({r["sha256"] for r in frame}),
        "by_doc_status": dict(sorted(collections.Counter(r["status"] for r in frame).items())),
        "without_raster": sum(not r["raster_present"] for r in frame),
        "with_figure_fence": sum(r["has_figure_fence"] for r in frame),
        "n_alnum_lt_50": sum(r["n_alnum"] < 50 for r in frame),
        "excluded": dict(
            sorted(collections.Counter(r["excluded"] for r in frame if r["excluded"]).items())
        ),
    }
    syn_all = [r for r in frame if r["stratum"] == "synthetic"]
    out["synthetic_pages_all"] = len(syn_all)
    out["synthetic_cer_buckets_all"] = dict(
        sorted(collections.Counter(C.cer_bucket(r["cer"]) for r in syn_all).items())
    )
    for s in C.STRATA:
        rows = eligible(frame, s)
        docs = collections.Counter(r["doc_id"] for r in rows)
        st: dict[str, Any] = {
            "pages": len(rows),
            "docs": len(docs),
            "by_lang_group": dict(
                sorted(collections.Counter(r["lang_group"] for r in rows).items())
            ),
            "donors_ge_200_by_lang_group": dict(
                sorted(
                    collections.Counter(
                        r["lang_group"] for r in rows if r["n_chars"] >= C.DONOR_MIN_CHARS
                    ).items()
                )
            ),
            "top5_docs_pages": [n for _d, n in docs.most_common(5)],
        }
        top3 = sum(n for _d, n in docs.most_common(3))
        st["top3_share"] = round(top3 / len(rows), 3) if rows else None
        if s == "synthetic":
            st["tier_mix"] = dict(sorted(collections.Counter(r["tier"] for r in rows).items()))
            st["kfaith_pool_by_lang_group"] = dict(
                sorted(
                    collections.Counter(
                        r["lang_group"] for r in rows if r["kfaith_eligible"]
                    ).items()
                )
            )
            st["invented_share_buckets"] = dict(
                sorted(
                    collections.Counter(
                        C.share_bucket(r["invented_share"]) for r in rows if r["cer"] is not None
                    ).items()
                )
            )
        d = drawn[s]
        cells = collections.Counter((r["source_type"], r["lang_group"]) for r in rows)
        got = collections.Counter((r["source_type"], r["lang_group"]) for r in d)
        per_doc = collections.Counter(r["doc_id"] for r in d)
        st["drawn"] = {
            "n": len(d),
            "docs_touched": len(per_doc),
            "max_pages_one_doc": max(per_doc.values()) if per_doc else 0,
            "worst_cell_abs_dev_from_proportional": round(
                max((abs(got[k] - cells[k] * len(d) / len(rows)) for k in cells), default=0.0), 2
            ),
            "by_lang_group": dict(sorted(collections.Counter(r["lang_group"] for r in d).items())),
            "ids_digest16": drawn_ids_hash(d),
            "pages_from_top3_docs": [per_doc[doc] for doc, _n in docs.most_common(3)],
        }
        if s == "synthetic":
            st["drawn"]["tier_mix"] = dict(
                sorted(collections.Counter(r["tier"] for r in d).items())
            )
        out[s] = st
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dotsfab-build-frame", description=__doc__)
    ap.add_argument("--derived-root", default=str(C.DERIVED))
    ap.add_argument("--corpus-prep", default=str(C.CORPUS_PREP))
    ap.add_argument(
        "--out", required=True, help="the frame jsonl (local-only/ or outside the repo)"
    )
    ap.add_argument("--draw-out", help="the drawn page keys (local-only/ or outside the repo)")
    ap.add_argument("--documents-json", help="sha256 -> document meta, replacing the km read")
    ap.add_argument("--expect-db", default="km")
    seed = ap.add_mutually_exclusive_group(required=True)
    seed.add_argument("--planning-seed", type=int)
    seed.add_argument("--seed-from-commit")
    ap.add_argument("--expect-frame-sha")
    ap.add_argument("--expect-n", type=int)
    args = ap.parse_args(argv)
    if (args.expect_frame_sha is None) != (args.expect_n is None):  # branch review NIT-3
        ap.error("--expect-n is required with --expect-frame-sha (and the reverse)")
    for p in (args.out, args.draw_out):
        refusal = p and C.local_only_refusal(Path(p))
        if refusal:
            print(f"REFUSE: {refusal}", file=sys.stderr)
            return 3
    derived = Path(args.derived_root)
    try:
        route_counts, rows = walk_pagetext(derived)
        shas = sorted({r["sha256"] for r in rows})
        if args.documents_json:
            docs = json.loads(Path(args.documents_json).read_text(encoding="utf-8"))
        else:
            docs = read_documents(os.environ["KM_DATABASE_URL"], shas, args.expect_db)
        frame = assemble(
            rows,
            docs,
            C.load_gold_index(),
            C.load_oi608_pages(),
            derived=derived,
            corpus_prep=Path(args.corpus_prep),
        )
        sha, n = frame_identity(frame)
        if args.expect_frame_sha is not None and (
            sha != args.expect_frame_sha or n != args.expect_n
        ):
            raise FrameRefused(
                f"rebuilt frame sha256/N {sha[:12]}…/{n} != the pinned pair (MINOR-5)"
            )
        s = (
            args.planning_seed
            if args.planning_seed is not None
            else C.seed_from_commit(args.seed_from_commit)
        )
        drawn = draw(frame, s)
    except FrameRefused as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 3
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_bytes(C.canonical_jsonl(frame))
    if args.draw_out:
        Path(args.draw_out).write_text(
            json.dumps({k: [[r["sha256"], r["page"]] for r in v] for k, v in drawn.items()}) + "\n",
            encoding="utf-8",
        )
    summary = {
        "seed_kind": "planning" if args.planning_seed is not None else "tag_commit",
        "frame_sha256": sha,
        "frame_n": n,
        "census": census(route_counts, frame, drawn),
    }
    print(json.dumps(summary, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
