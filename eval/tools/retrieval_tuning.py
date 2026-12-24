#!/usr/bin/env python3
"""Wave 3b Task 12 (OI-3) — retrieval parameter tuning against the real stack.

⚠ OI-217 drift warning (session 35): this tool reranks with the NORMALIZED query via
its own re-implementation of the rerank leg. Production ``run_point_path`` can translate
the rerank query for RU queries (lever B — since session 111 the per-root
``[retrieval.rerank_by_model."<root>"].query_mode = "translate_ru_replace"``; the retired key
was ``retrieval.rerank_translate_query``; session 111 lane ppl added ``"per_passage_language"``,
which scores the other-of-{en, ru} passages against the translation) — with either mode on, this
tool silently measures LEVER-OFF ordering. Session 112 lane KT: its τ sweep recomputes TODAY'S cut
(``eligible[:rerank_keep_top]``) with no chunk -> document map and no knowledge-graph reservations, so under
redesign row 4 (``[retrieval.redesign] selection_mode = "document_first"``) it REFUSES at start-up
(``selection_cut.refuse_document_first``) instead of reporting a selection the stack no longer makes. The τ probe
(``oi194_tau_probe.py``) and the live km-eval adapters go through ``run_point_path``
and do reflect the lever; prefer them for any lever-era measurement.

Grid-searches the RRF arm weights (``arm_weight_{dense_text,dense_visual,fts}``
∈ {0.5, 1.0, 1.5}) and the rerank cutoff ``τ`` ∈ {0.1 … 0.6 step 0.1} over the
retrieval gold suite, with the arms/rerank run ONCE against the ingested
synthetic corpus (``km_e2e``) and fusion/cutoff recomputed offline.

Prerequisite — (re)populate the corpus DB and its canonical-text artifacts::

    set -a; source /etc/km/env; set +a
    KM_E2E=1 .venv/bin/python -m pytest tests/integration/test_pipeline_e2e.py -q

then run with ``KM_DATABASE_URL`` pointing at ``km_e2e``::

    KM_DATABASE_URL=postgresql://…/km_e2e .venv/bin/python eval/tools/retrieval_tuning.py

Model-call frugality (pinned): query embeddings are computed once per query
(both arms); arm candidate lists are weight/τ-independent and fetched once per
query; rerank scores are computed once per (query, chunk) over the union of the
fused top-``fused_top_k`` across ALL weight combos and reused across the τ sweep.

Objective (pinned): mean recall@10 across the five ``pair`` strata, computed on
the SELECTED set (post-cutoff — this is what the composer sees, so τ bites);
tie-break: (1) max min-stratum recall, (2) larger τ (more selective at equal
recall), (3) weights closest to (1,1,1), (4) deterministic grid order.

Gate floors: per-stratum and suite recall@10 of the FULL final ranking
(rerank order + RRF tail — the τ-independent metric the live km-eval adapter
reports) at the chosen weights, minus a recorded margin.

Gold offset-frame mapping is the pinned fail-loud mapping from
``km.evalx.adapters_live_retrieval``; the located fraction and every
unlocatable judgment are listed in the report.

Outputs ``eval/reports/wave-3b/retrieval-tuning.{json,md}`` and prints the
recommended ``km.toml`` values (written to km.toml by hand, with
provisional-on-synthetic comments).
"""

from __future__ import annotations

import argparse
import itertools
import json
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT))

from selection_cut import refuse_document_first  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from km.common.config import cfg_value, embed_visual_model, load_config  # noqa: E402
from km.common.db import make_engine  # noqa: E402
from km.common.llm import LLMClient  # noqa: E402
from km.evalx.adapters import RetrievalResult  # noqa: E402
from km.evalx.adapters_live_retrieval import LiveRetrievalAdapter  # noqa: E402
from km.evalx.goldset import RetrievalQuery, load_suite  # noqa: E402
from km.evalx.scoring.retrieval import recall_at_k  # noqa: E402
from km.retrieval.fuse import rrf_fuse  # noqa: E402
from km.retrieval.hybrid import (  # noqa: E402
    dense_text_arm,
    dense_visual_arm,
    fts_arm,
    retrievable_universe,
    set_retrieval_session,
)
from km.retrieval.qlang import normalize_query  # noqa: E402
from km.retrieval.types import (  # noqa: E402
    ARM_DENSE_TEXT,
    ARM_DENSE_VISUAL,
    ARM_FTS,
    RerankedCandidate,
)

WEIGHT_GRID = (0.5, 1.0, 1.5)
TAU_GRID = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6)
PAIRS = ("en-en", "en-ru", "ru-en", "ru-ru", "visual")
RECALL_K = 10


@dataclass
class QueryRun:
    """Everything model/DB-dependent for one gold query, computed once."""

    query: RetrievalQuery  # canonical-frame gold (mapped)
    arms: dict[str, list]  # ArmCandidate lists (weight-independent)
    rerank_scores: dict[UUID, float]  # chunk -> score, union of fused pools


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--gold-root", type=Path, default=REPO_ROOT / "eval" / "gold")
    ap.add_argument("--corpus-root", type=Path, default=REPO_ROOT / "eval" / "corpus")
    ap.add_argument("--out-dir", type=Path, default=REPO_ROOT / "eval" / "reports" / "wave-3b")
    ap.add_argument("--derived-root", type=Path, default=None)
    ap.add_argument(
        "--margin",
        type=float,
        default=0.05,
        help="gate floor = measured recall − margin (recorded in the report)",
    )
    ap.add_argument(
        "--allow-any-db",
        action="store_true",
        help="skip the KM_DATABASE_URL-must-be-km_e2e safety check",
    )
    return ap.parse_args(argv)


# ---------------------------------------------------------------------------
# measurement (model/DB side — everything cacheable happens here, once)
# ---------------------------------------------------------------------------


def run_arms_once(engine, cfg, llm, queries: list[RetrievalQuery]) -> dict[str, dict[str, list]]:
    """Per query: embed once (both arms), run the three arms once. No fusion here."""
    from km.ingest.embed import visual_dim

    arms_by_query: dict[str, dict[str, list]] = {}
    vdim = visual_dim(cfg)
    for i, q in enumerate(queries, start=1):
        nq = normalize_query(q.query)
        qvec_text = llm.embed_texts([nq])[0]
        qvec_visual = llm.embed_texts([nq], model=embed_visual_model(cfg), dimensions=vdim)[0]
        with engine.connect() as conn, conn.begin():
            set_retrieval_session(conn, cfg)
            arms_by_query[q.id] = {
                ARM_DENSE_TEXT: dense_text_arm(conn, cfg, qvec_text),
                ARM_DENSE_VISUAL: dense_visual_arm(conn, cfg, qvec_visual),
                ARM_FTS: fts_arm(conn, cfg, nq),
            }
        if i % 20 == 0:
            print(f"  arms: {i}/{len(queries)} queries", flush=True)
    return arms_by_query


def weight_combos() -> list[dict[str, float]]:
    return [
        {ARM_DENSE_TEXT: wt, ARM_DENSE_VISUAL: wv, ARM_FTS: wf}
        for wt, wv, wf in itertools.product(WEIGHT_GRID, repeat=3)
    ]


def fused_pools(
    arms: dict[str, list], combos: list[dict[str, float]], *, rrf_k: int, fused_top_k: int
) -> tuple[dict[int, list], list[UUID]]:
    """Per-combo full fused rankings + the ordered union of the top-k pools."""
    by_combo: dict[int, list] = {}
    union: list[UUID] = []
    seen: set[UUID] = set()
    for ci, weights in enumerate(combos):
        fused = rrf_fuse(arms, k=rrf_k, weights=weights)
        by_combo[ci] = fused
        for f in fused[:fused_top_k]:
            if f.chunk_id not in seen:
                seen.add(f.chunk_id)
                union.append(f.chunk_id)
    return by_combo, union


def rerank_union(engine, llm, nq: str, chunk_ids: list[UUID]) -> dict[UUID, float]:
    """One rerank call per query over the union pool → chunk -> score."""
    if not chunk_ids:
        return {}
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT chunk_id, text FROM km.chunks WHERE chunk_id = ANY(:ids)"),
            {"ids": chunk_ids},
        ).all()
    texts = {r.chunk_id: r.text for r in rows}
    docs = [texts[c] for c in chunk_ids]
    scores = llm.rerank(nq, docs)
    return dict(zip(chunk_ids, [float(s) for s in scores], strict=True))


# ---------------------------------------------------------------------------
# offline sweep (pure)
# ---------------------------------------------------------------------------


def rankings_for(
    run: QueryRun, fused: list, *, fused_top_k: int
) -> tuple[list[RerankedCandidate], list[UUID]]:
    """(reranked pool sorted desc, full final ranking) for one query+combo."""
    pool = fused[:fused_top_k]
    reranked = sorted(
        (
            RerankedCandidate(chunk_id=f.chunk_id, rerank_score=run.rerank_scores[f.chunk_id])
            for f in pool
        ),
        key=lambda r: (-r.rerank_score, r.chunk_id.hex),
    )
    pool_ids = {r.chunk_id for r in reranked}
    final = [r.chunk_id for r in reranked] + [
        f.chunk_id for f in fused if f.chunk_id not in pool_ids
    ]
    return reranked, final


def recall_for_chunks(
    adapter: LiveRetrievalAdapter, query: RetrievalQuery, chunk_ids: list[UUID]
) -> float | None:
    preds = adapter._judgments(chunk_ids[:RECALL_K])
    return recall_at_k(query, RetrievalResult(arms=[], fused=preds), RECALL_K)


def macro(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def sweep(
    runs: list[QueryRun],
    fused_by_query_combo: dict[str, dict[int, list]],
    combos: list[dict[str, float]],
    adapter: LiveRetrievalAdapter,
    *,
    fused_top_k: int,
    keep_top: int,
) -> tuple[list[dict], dict[int, dict]]:
    """Returns (grid results per (combo, τ), per-combo full-ranking stratum recalls)."""
    grid: list[dict] = []
    fullrank_by_combo: dict[int, dict] = {}
    for ci, weights in enumerate(combos):
        # per-query rankings for this combo
        per_query: dict[str, tuple[list[RerankedCandidate], list[UUID]]] = {}
        for run in runs:
            per_query[run.query.id] = rankings_for(
                run, fused_by_query_combo[run.query.id][ci], fused_top_k=fused_top_k
            )
        # τ-independent: recall@10 of the full final ranking (gate metric)
        strata_full: dict[str, list[float]] = defaultdict(list)
        for run in runs:
            r = recall_for_chunks(adapter, run.query, per_query[run.query.id][1])
            if r is not None:
                strata_full[run.query.pair].append(r)
        fullrank_by_combo[ci] = {
            "strata": {p: macro(v) for p, v in sorted(strata_full.items())},
            "suite": macro([r for v in strata_full.values() for r in v]),
        }
        # τ sweep on the SELECTED set
        for tau in TAU_GRID:
            strata_sel: dict[str, list[float]] = defaultdict(list)
            for run in runs:
                reranked, _ = per_query[run.query.id]
                selected = [r.chunk_id for r in reranked if r.rerank_score >= tau][:keep_top]
                r = recall_for_chunks(adapter, run.query, selected)
                if r is not None:
                    strata_sel[run.query.pair].append(r)
            stratum_means = {p: macro(v) for p, v in strata_sel.items()}
            present = [m for m in stratum_means.values() if m is not None]
            grid.append(
                {
                    "combo": ci,
                    "weights": {k.replace("dense_", ""): v for k, v in weights.items()},
                    "weights_raw": dict(weights),
                    "tau": tau,
                    "objective_mean_stratum_recall": macro(present),
                    "min_stratum_recall": min(present) if present else None,
                    "strata": {p: stratum_means.get(p) for p in PAIRS},
                }
            )
        print(f"  sweep: combo {ci + 1}/{len(combos)}", flush=True)
    return grid, fullrank_by_combo


def pick_best(grid: list[dict], combos: list[dict[str, float]]) -> dict:
    """Pinned objective + documented tie-breaks (module docstring)."""

    def l1_from_default(ci: int) -> float:
        return sum(abs(w - 1.0) for w in combos[ci].values())

    def key(entry: dict) -> tuple:
        return (
            entry["objective_mean_stratum_recall"] or 0.0,
            entry["min_stratum_recall"] or 0.0,
            entry["tau"],
            -l1_from_default(entry["combo"]),
        )

    return max(grid, key=key)


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------


def render_md(payload: dict) -> str:
    best = payload["best"]
    gates = payload["gate_floors"]
    mapping = payload["gold_mapping"]
    lines = [
        "# Wave 3b Task 12 — retrieval eval + parameter tuning (OI-3)",
        "",
        f"- run: {payload['created_at']}  |  db: `{payload['database']}`  |  "
        f"queries: {payload['n_queries']} (scoreable: {payload['n_scoreable']})",
        f"- gold: retrieval `{payload['gold_version']}` (synthetic) — thresholds are "
        "**provisional-on-synthetic**, re-validated on real-corpus gold in Wave 6b",
        f"- universe (per-arm retrievable chunks): `{payload['universe']}`",
        "",
        "## Gold offset-frame mapping (pinned fail-loud)",
        "",
        f"- judgments located: {mapping['located']}/{mapping['total_judgments']} "
        f"(**{mapping['located_fraction']:.1%}**)",
    ]
    if mapping["failures"]:
        lines.append("- unlocatable judgments (dropped from scoring, per-judgment):")
        lines += [
            f"  - `{f['query_id']}` {f['doc']} [{f['char_start']},{f['char_end']}): {f['reason']}"
            for f in mapping["failures"]
        ]
    else:
        lines.append("- no failures — every judged span located in canonical text")
    counts = payload.get("stratum_counts")
    if counts:
        lines += [
            "",
            "## Per-stratum scored-query basis",
            "",
            "A query left with zero grade≥2 judgments after mapping is excluded from",
            "scoring, so each stratum's recall (and the gate floor derived from it) rests",
            "only on its *scored* queries:",
            "",
            "| stratum | queries | scored | zero-relevant (excluded) |",
            "|---|---|---|---|",
        ]
        for p in PAIRS:
            c = counts.get(p)
            if c is None:
                continue
            excluded = c["queries"] - c["scored_queries"]
            lines.append(f"| {p} | {c['queries']} | {c['scored_queries']} | {excluded} |")
        thin = [p for p in PAIRS if counts.get(p) and counts[p]["scored_queries"] < 10]
        if thin:
            lines.append("")
            lines.append(
                "- **Thin strata (scored n < 10): "
                + ", ".join(f"{p} (n={counts[p]['scored_queries']})" for p in thin)
                + "** — recall and gate floors for these strata are near-vacuous; "
                "treat them as unmeasured until the gold is re-authored (see open items)."
            )
    w = best["weights_raw"]
    lines += [
        "",
        "## Recommended parameters",
        "",
        "```toml",
        "[retrieval]",
        f"arm_weight_dense_text   = {w['dense_text']}",
        f"arm_weight_dense_visual = {w['dense_visual']}",
        f"arm_weight_fts          = {w['fts']}",
        f"tau                     = {best['tau']:.2f}",
        "```",
        "",
        f"- objective (mean per-stratum recall@10 over the selected set): "
        f"**{best['objective_mean_stratum_recall']:.4f}** "
        f"(min stratum {best['min_stratum_recall']:.4f})",
        "- per-stratum recall@10 (selected set) at the chosen point:",
    ]
    lines += [f"  - {p}: {best['strata'][p]:.4f}" for p in PAIRS if best["strata"][p] is not None]
    tau_curve = [e for e in payload["grid"] if e["weights_raw"] == best["weights_raw"]]
    lines += [
        "",
        "## τ sensitivity at the chosen weights (selected-set recall@10)",
        "",
        "The objective is recall-only (pinned), so it prefers the smallest τ whose recall",
        "is not matched by a larger one — the precision side of τ is not measured by this",
        "gold (no irrelevance judgments on selected sets). The full curve is recorded so",
        "the wave gate can trade recall for selectivity deliberately:",
        "",
        "| τ | objective | min stratum |",
        "|---|---|---|",
    ]
    lines += [
        f"| {e['tau']:.1f} | {e['objective_mean_stratum_recall']:.4f} "
        f"| {e['min_stratum_recall']:.4f} |"
        for e in sorted(tau_curve, key=lambda e: e["tau"])
    ]
    lines += [
        "",
        "## Gate floors (full final ranking, τ-independent; floor = measured − "
        f"{payload['margin']})",
        "",
        "| stratum | measured recall@10 | floor |",
        "|---|---|---|",
    ]
    for p in PAIRS:
        m = gates["measured_strata"].get(p)
        if m is not None:
            lines.append(f"| {p} | {m:.4f} | {gates['retrieval_recall_min']:.2f} |")
    lines += [
        f"| **suite** | {gates['measured_suite']:.4f} | "
        f"{gates['retrieval_recall_suite_min']:.2f} |",
        "",
        f"- `retrieval_recall_min` (per-stratum floor) = min-stratum measured − margin = "
        f"**{gates['retrieval_recall_min']:.2f}**",
        f"- `retrieval_recall_suite_min` = suite measured − margin = "
        f"**{gates['retrieval_recall_suite_min']:.2f}**",
        "",
        "## Grid (top 15 by objective)",
        "",
        "| w_text | w_visual | w_fts | τ | objective | min stratum |",
        "|---|---|---|---|---|---|",
    ]
    top = sorted(
        payload["grid"],
        key=lambda e: (e["objective_mean_stratum_recall"] or 0.0, e["min_stratum_recall"] or 0.0),
        reverse=True,
    )[:15]
    for e in top:
        w = e["weights_raw"]
        lines.append(
            f"| {w['dense_text']} | {w['dense_visual']} | {w['fts']} | {e['tau']:.1f} "
            f"| {e['objective_mean_stratum_recall']:.4f} | {e['min_stratum_recall']:.4f} |"
        )
    lines += [
        "",
        "## Model-call accounting (frugality pins)",
        "",
        f"- embed calls: {payload['calls']['embed']} (2 per query, cached across the grid)",
        f"- rerank calls: {payload['calls']['rerank']} (1 per query over the union of "
        "fused top-k across all 27 weight combos; reused across the τ sweep)",
        "- fusion/cutoff: recomputed offline, zero model calls",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = load_config()
    cfg = config.toml
    refuse_document_first(cfg, tool="retrieval_tuning")
    db = make_url(config.database_url) if config.database_url else None
    if db is None:
        print("KM_DATABASE_URL is not set", file=sys.stderr)
        return 2
    if db.database != "km_e2e" and not args.allow_any_db:
        print(
            f"KM_DATABASE_URL points at {db.database!r}, expected km_e2e "
            "(pass --allow-any-db to override)",
            file=sys.stderr,
        )
        return 2
    from km.common.config import driver_dsn

    driver_dsn(allow_production=False)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = make_engine(config)
    llm = LLMClient(config)
    llm.require_ready()

    print("loading gold retrieval suite …", flush=True)
    gold = load_suite(args.gold_root, "retrieval", corpus_root=args.corpus_root)
    queries: list[RetrievalQuery] = list(gold.items)

    adapter = LiveRetrievalAdapter(
        corpus_root=args.corpus_root,
        engine=engine,
        cfg=cfg,
        llm=llm,
        derived_root=args.derived_root,
    )
    print("mapping gold judgments to the canonical frame …", flush=True)
    mapped = adapter.map_gold(queries)
    report_mapping = adapter.last_mapping_report

    with engine.connect() as conn:
        universe = retrievable_universe(conn)

    print(f"running arms once per query ({len(mapped)} queries) …", flush=True)
    t0 = time.monotonic()
    arms_by_query = run_arms_once(engine, cfg, llm, mapped)

    rrf_k = int(cfg_value(cfg, "retrieval.rrf_k"))
    fused_top_k = int(cfg_value(cfg, "retrieval.fused_top_k"))
    keep_top = int(cfg_value(cfg, "retrieval.rerank_keep_top"))
    combos = weight_combos()

    print("fusing per weight combo + reranking the union pool once per query …", flush=True)
    runs: list[QueryRun] = []
    fused_by_query_combo: dict[str, dict[int, list]] = {}
    rerank_calls = 0
    for i, q in enumerate(mapped, start=1):
        by_combo, union = fused_pools(
            arms_by_query[q.id], combos, rrf_k=rrf_k, fused_top_k=fused_top_k
        )
        fused_by_query_combo[q.id] = by_combo
        scores = rerank_union(engine, llm, normalize_query(q.query), union)
        rerank_calls += 1 if union else 0
        runs.append(QueryRun(query=q, arms=arms_by_query[q.id], rerank_scores=scores))
        if i % 20 == 0:
            print(f"  rerank: {i}/{len(mapped)} queries", flush=True)
    measure_s = time.monotonic() - t0

    print("offline sweep over 27 weight combos × 6 τ values …", flush=True)
    grid, fullrank = sweep(
        runs, fused_by_query_combo, combos, adapter, fused_top_k=fused_top_k, keep_top=keep_top
    )
    best = pick_best(grid, combos)
    best_full = fullrank[best["combo"]]
    measured_strata = {p: v for p, v in best_full["strata"].items() if v is not None}
    floors = {
        "measured_strata": best_full["strata"],
        "measured_suite": best_full["suite"],
        "margin": args.margin,
        "retrieval_recall_min": round(min(measured_strata.values()) - args.margin, 2),
        "retrieval_recall_suite_min": round(best_full["suite"] - args.margin, 2),
    }
    n_scoreable = sum(1 for q in mapped if any(j.grade >= 2 for j in q.judgments))
    stratum_counts = {
        p: {
            "queries": sum(1 for q in mapped if q.pair == p),
            "scored_queries": sum(
                1 for q in mapped if q.pair == p and any(j.grade >= 2 for j in q.judgments)
            ),
        }
        for p in PAIRS
    }

    payload = {
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "database": db.database,
        "gold_version": gold.manifest.version,
        "n_queries": len(mapped),
        "n_scoreable": n_scoreable,
        "stratum_counts": stratum_counts,
        "universe": universe,
        "gold_mapping": report_mapping.as_dict(),
        "margin": args.margin,
        "recall_k": RECALL_K,
        "weight_grid": list(WEIGHT_GRID),
        "tau_grid": list(TAU_GRID),
        "measure_seconds": round(measure_s, 1),
        "calls": {"embed": 2 * len(mapped), "rerank": rerank_calls},
        "best": best,
        "best_full_ranking": best_full,
        "gate_floors": floors,
        "grid": grid,
    }
    args.out_dir.mkdir(parents=True, exist_ok=True)
    json_path = args.out_dir / "retrieval-tuning.json"
    md_path = args.out_dir / "retrieval-tuning.md"
    json_path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
    md_path.write_text(render_md(payload), encoding="utf-8")
    print(f"\nwrote {json_path}\nwrote {md_path}\n")
    w = best["weights_raw"]
    print(
        "recommended km.toml values:\n"
        f"  [retrieval] arm_weight_dense_text={w['dense_text']} "
        f"arm_weight_dense_visual={w['dense_visual']} arm_weight_fts={w['fts']} "
        f"tau={best['tau']:.2f}\n"
        f"  [gates] retrieval_recall_min={floors['retrieval_recall_min']} "
        f"retrieval_recall_suite_min={floors['retrieval_recall_suite_min']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
