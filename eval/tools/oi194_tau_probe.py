#!/usr/bin/env python3
"""OI-194 retrieval-half evidence: τ sensitivity + rerank-isolation probe (session 33, Task 6).

Suite recall@k is τ-INVARIANT (the adapter's fused ranking is unaffected by the
rerank cutoff — Fable plan-review mandatory fix 1), so τ evidence needs a
τ-sensitive instrument. This tool runs every retrieval-gold query ONCE through
the real point path and computes, offline from that single pass:

* **selected-set recall / size as a pure function of τ** over a grid —
  valid because ``hybrid.py`` builds ``selected = [r for r in reranked if
  r.rerank_score >= tau][:keep_top]`` (filter-then-cap, verified session 33);
  session 112 lane KT: under ``[retrieval.redesign] selection_mode = "document_first"`` the sweep replays
  the point path's OWN document-first selection per tau (``selection_cut.selected_at``, checked against
  the live selection at the applied tau) — never ``[:keep_top]``, which is not that lever's cut;
* **pre-rerank (RRF-only) recall@k vs post-rerank recall@k** per stratum —
  isolates the reranker's contribution: if RRF-only recall is HIGHER in a
  stratum, the reranker is burying evidence the fusion already surfaced
  (τ/weight tuning cannot fix that);
* per-query rows for the report (stratum, judgments, hits either side).

Read-only against the live DB apart from the model calls (embed + rerank via
the gateway, cache-busted by the eval adapter's ``_NoCacheLLM``). No writes.

CLI::

    oi194_tau_probe.py [--gold eval/synthetic-run/gold]
                       [--corpus eval/synthetic-run/corpus]
                       [--out eval/reports/session-33/oi194-tau-probe.json]
                       [--k 10]

Numbers produced here are T1 (upper-bound) like the suite run they accompany.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from selection_cut import cut_of_result, selected_at

REPO_ROOT = Path(__file__).resolve().parents[2]

TAU_GRID = (0.02, 0.05, 0.10, 0.15, 0.20, 0.30)


def _overlaps(spans: list, j) -> bool:
    return any(
        p.doc == j.doc and not (p.char_end <= j.char_start or p.char_start >= j.char_end)
        for p in spans
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--gold", type=Path, default=Path("eval/synthetic-run/gold"))
    ap.add_argument("--corpus", type=Path, default=Path("eval/synthetic-run/corpus"))
    ap.add_argument(
        "--out", type=Path, default=Path("eval/reports/session-33/oi194-tau-probe.json")
    )
    ap.add_argument("--k", type=int, default=10)
    args = ap.parse_args(argv)
    # OI-570: LiveRetrievalAdapter builds its engine from load_config(), which falls back to /etc/km/env (production
    # km) when KM_DATABASE_URL is unset — refuse that before any read. An EXPORTED km stays allowed (a live-corpus probe).
    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)

    from km.common.config import load_config
    from km.evalx.adapters_live_retrieval import LiveRetrievalAdapter
    from km.evalx.goldset import load_suite
    from km.retrieval.hybrid import run_point_path
    from km.retrieval.selection import entity_reservations_max

    suite = load_suite(args.gold, "retrieval", corpus_root=args.corpus)
    ad = LiveRetrievalAdapter(corpus_root=args.corpus)
    mapped = ad.map_gold(list(suite.items))

    cfg = load_config().toml
    keep_top = int(cfg["retrieval"]["rerank_keep_top"])
    max_reserved = entity_reservations_max(ad.cfg)
    # Session 112 lane KT: the (mode, ceiling) pairs the results RAN under — empty unless document-first ran.
    doc_first_cuts: set[tuple[str, int]] = set()
    # Session 111 lane rr: the applied tau is PER ENGINE-REPORTED ROOT and rides on each
    # PointPathResult (``res.tau`` / ``res.rerank_model``) — the retired model-blind
    # ``retrieval.tau`` key is never read. Recorded as the distinct (root, tau) pairs seen.
    applied: set[tuple[str, float]] = set()

    rows: list[dict[str, Any]] = []
    for q in mapped:
        rel = [j for j in q.judgments if j.grade >= 2]
        if not rel:
            continue
        res = run_point_path(ad.engine, ad.cfg, ad.llm, q.query)
        if res.tau is not None and res.rerank_model is not None:
            applied.add((str(res.rerank_model.get("model_root")), float(res.tau)))
        cut = cut_of_result(res, keep_top=keep_top)
        if cut.ceiling is not None:
            doc_first_cuts.add((cut.mode, cut.ceiling))
        # frame A: RRF-only head
        rrf_spans = ad._judgments([f.chunk_id for f in res.fused[: args.k]])  # noqa: SLF001
        # frame B: the adapter/suite frame (reranked head + RRF tail)
        fused_spans = ad._judgments(ad.final_ranking(res)[: args.k])  # noqa: SLF001
        # τ grid over the ONE reranked list (filter-then-cap, as hybrid.py does — or, under
        # document-first selection, the point path's own selection replayed per tau)
        tau_rows = {}
        span_cache = {r.chunk_id: ad._judgments([r.chunk_id]) for r in res.reranked}  # noqa: SLF001
        for tau in TAU_GRID:
            sel = selected_at(res, tau, keep_top=keep_top, max_reserved=max_reserved)
            sel_spans = [p for r in sel for p in span_cache[r.chunk_id]]
            covered = sum(1 for j in rel if _overlaps(sel_spans, j))
            hit_chunks = sum(
                1 for r in sel if any(_overlaps(span_cache[r.chunk_id], j) for j in rel)
            )
            tau_rows[f"{tau:.2f}"] = {
                "selected": len(sel),
                "recall": covered / len(rel),
                "chunk_precision": (hit_chunks / len(sel)) if sel else None,
            }
        # ceilings: could ANY ranking have found the relevant spans?
        pool_spans = [p for spans in span_cache.values() for p in spans]
        arm_ids = {c.chunk_id for a in res.arms.values() for c in a}
        arm_spans = ad._judgments(sorted(arm_ids, key=lambda u: u.hex))  # noqa: SLF001
        rows.append(
            {
                "id": q.id,
                "pair": q.pair,
                "relevant": len(rel),
                "recall_rrf_only": sum(1 for j in rel if _overlaps(rrf_spans, j)) / len(rel),
                "recall_post_rerank": sum(1 for j in rel if _overlaps(fused_spans, j)) / len(rel),
                "recall_pool_ceiling": sum(1 for j in rel if _overlaps(pool_spans, j)) / len(rel),
                "recall_arm_ceiling": sum(1 for j in rel if _overlaps(arm_spans, j)) / len(rel),
                "tau": tau_rows,
            }
        )
        print(f"  {q.id} {q.pair} done", file=sys.stderr)

    # aggregate per stratum
    strata: dict[str, dict[str, Any]] = {}
    for pair in sorted({r["pair"] for r in rows}):
        sub = [r for r in rows if r["pair"] == pair]
        agg: dict[str, Any] = {
            "queries": len(sub),
            "recall_rrf_only": sum(r["recall_rrf_only"] for r in sub) / len(sub),
            "recall_post_rerank": sum(r["recall_post_rerank"] for r in sub) / len(sub),
            "recall_pool_ceiling": sum(r["recall_pool_ceiling"] for r in sub) / len(sub),
            "recall_arm_ceiling": sum(r["recall_arm_ceiling"] for r in sub) / len(sub),
            "tau": {},
        }
        for tau in TAU_GRID:
            key = f"{tau:.2f}"
            cells = [r["tau"][key] for r in sub]
            precs = [c["chunk_precision"] for c in cells if c["chunk_precision"] is not None]
            agg["tau"][key] = {
                "recall": sum(c["recall"] for c in cells) / len(cells),
                "mean_selected": sum(c["selected"] for c in cells) / len(cells),
                "chunk_precision": (sum(precs) / len(precs)) if precs else None,
            }
        strata[pair] = agg

    out = {
        "tool": "oi194_tau_probe",
        "trust_level": "T1",
        "k": args.k,
        "keep_top": keep_top,
        "pinned_tau": (next(iter(applied))[1] if len({t for _, t in applied}) == 1 else None),
        "applied_tau_by_root": {root: tau for root, tau in sorted(applied)},
        "tau_grid": list(TAU_GRID),
        "note": (
            "selected-set sweep is offline from ONE live pass per query "
            "(selection is filter-then-cap on rerank scores, hybrid.py); "
            "recall_rrf_only vs recall_post_rerank isolates the reranker."
        ),
        "strata": strata,
        "per_query": rows,
    }
    if doc_first_cuts:
        # Session 112 lane KT: `keep_top` above is the CONFIG value; these results were selected document-first.
        out["selection"] = [{"mode": m, "ceiling": c} for m, c in sorted(doc_first_cuts)]
        # Fable r1 (lane KT): off the applied tau, each per-tau row is a REPLAY of km.retrieval.selection over the
        # same pool / document map / reservations — what the point path WOULD select, not a measured selection.
        out["tau_sweep"] = "replay"
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(f"# oi194_tau_probe -> {args.out}", file=sys.stderr)
    for pair, agg in strata.items():
        print(
            f"#  {pair}: rrf_only={agg['recall_rrf_only']:.4f} "
            f"post_rerank={agg['recall_post_rerank']:.4f} "
            f"pool_ceiling={agg['recall_pool_ceiling']:.4f} "
            f"arm_ceiling={agg['recall_arm_ceiling']:.4f}",
            file=sys.stderr,
        )
        for key, cell in agg["tau"].items():
            cp = cell["chunk_precision"]
            print(
                f"#    tau={key}: recall={cell['recall']:.4f} "
                f"sel={cell['mean_selected']:.1f} "
                f"prec={cp:.4f}"
                if cp is not None
                else f"#    tau={key}: empty",
                file=sys.stderr,
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
