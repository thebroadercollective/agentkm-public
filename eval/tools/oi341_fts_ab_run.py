"""OI-364 — the relaxed-FTS A/B over the FROZEN OI-341 pack, READ-ONLY (plan §6).

Arm A is ``km.retrieval.hybrid.build_fts_sql`` (IMPORTED). Arm B is the same statement with the
PINNED ``oi341_fts_ab.relax_tsquery`` transformation of each leg's tsquery. Both arms are
retrieved at the stack's own ``[retrieval].fts_top_k``; the two DENSE arms are retrieved ONCE per
query and held FIXED across the arms, so the only variable is the lexical arm.

**The verdict rule reads FUSED-BEFORE-RERANK recall@10, and it must** (PREREG rule 6). An arm's
effect on retrieval is not arm-local: its candidates enter ``km.retrieval.fuse.rrf_fuse``
(imported, deterministic) at the run's own ``rrf_k`` / ``arm_weight_*``, and an OR arm returning
thousands of rows capped at ``fts_top_k`` re-ranks every dense candidate's fused position.
Arm-level and fused recall can move in OPPOSITE directions. Reranked recall is OUT OF SCOPE — it
needs ``km-rerank`` over a different pool, i.e. a second live leg.

**Relevance** is a silver grade >= 2 for the (qid, chunk_id) pair (PREREG rule 1), read from the
frozen ``silver-final.jsonl``. Every recall number here is therefore POOLED recall against the
depth-10 pool, with the bias the pool manifest states verbatim: a relevant chunk no arm ranked in
its first 10 is invisible and can never count as a miss. A candidate outside the pool carries no
grade and is scored as not relevant — which is exactly the pooled-recall denominator, not an
assumption about it.

⚠ Nothing about retrieval behaviour changes: arm B lives in ``eval/tools/``, never in
``src/km/retrieval/`` (a code change there would be a behavioural delta entering an unrepeatable
measurement — D-IMPL-191). No ``tau`` and no ``arm_weight_fts`` value is proposed by this leg.

Usage (read-only on ``km``; needs the RETRIEVAL model set served)::

    python eval/tools/oi341_fts_ab_run.py \\
        --queries eval/real/gold/retrieval/queries.jsonl \\
        --silver eval/silver/retrieval-oi341/silver/silver-final.jsonl \\
        --out-dir eval/reports/session-81/oi341/fts-ab

Exit codes: 0 ok · 2 assertion failure (no-cache wrapper missing, candidate-count invariant) ·
3 DB or model plane unavailable.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oi341_pool_build import (  # noqa: E402
    _engine,
    dense_arm,
    fts_arms,
    fused_top,
    no_cache_llm,
    substrate_fingerprint,
)

__all__ = [
    "PAIRS",
    "VERDICT_RULE_TEXT",
    "apply_verdict_rule",
    "load_relevant",
    "precision_at_k",
    "recall_at_k",
    "summarize",
]

#: The SCORED stratum axis (``RetrievalQuery.pair``).
PAIRS = ("en-en", "en-ru", "ru-en", "ru-ru", "visual")

#: The pre-registered verdict rule, VERBATIM from plan §6. It is a RECOMMENDATION, never a
#: re-pin: OI-364 requires the A/B before any re-pin, and a weight re-pin on top of a changed arm
#: would be two changes in one measurement.
VERDICT_RULE_TEXT = (
    "arm B is *recommended* iff, over ≥ 90 queries, (i) its zero-candidate rate is strictly "
    "lower, (ii) **fused-before-rerank** pooled recall@10 does not decrease in any `pair` by "
    "more than 0.02, and (iii) its precision@10 does not fall below arm A's by more than 0.05."
)

MIN_QUERIES = 90
RECALL_DROP_TOLERANCE = 0.02
PRECISION_DROP_TOLERANCE = 0.05

#: Binary-float artefact guard. ``0.50 - 0.48`` is ``0.020000000000000018`` in IEEE 754, so a
#: raw ``<=`` would read a drop of EXACTLY the tolerance as a breach. A verdict must not flip on
#: a representation artefact, so every difference is rounded to 12 decimals before comparison —
#: far finer than any difference this pack can resolve (the §1.4 power statement puts the
#: per-pair standard error at ~0.06), so the guard cannot mask a real breach.
_DECIMALS = 12


def _within(drop: float, tolerance: float) -> bool:
    return round(drop, _DECIMALS) <= tolerance


def load_relevant(path: Path, *, min_grade: int = 2) -> dict[str, set[str]]:
    """``{qid: {chunk_id, ...}}`` for every silver record at ``grade >= min_grade``."""
    out: dict[str, set[str]] = defaultdict(set)
    for line in path.read_text(encoding="utf-8").split("\n"):
        if not line.strip():
            continue
        rec = json.loads(line)
        if int(rec["grade"]) >= min_grade:
            out[str(rec["qid"])].add(str(rec["chunk_id"]))
    return dict(out)


def load_queries(path: Path) -> list[dict[str, Any]]:
    """The frozen query set. Accepts the gold ``id`` key and the authoring ``qid`` key."""
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").split("\n"):
        if not line.strip():
            continue
        rec = json.loads(line)
        rows.append({**rec, "qid": str(rec.get("qid") or rec["id"])})
    return rows


def recall_at_k(ranked: list[str], relevant: set[str], k: int) -> float | None:
    """Pooled recall@k. ``None`` when the query has no relevant judgment (PREREG rule 2)."""
    if not relevant:
        return None
    return len(set(ranked[:k]) & relevant) / len(relevant)


def precision_at_k(ranked: list[str], relevant: set[str], k: int) -> float | None:
    """Precision@k with the CONSTANT denominator ``k``.

    ⚠ The denominator is ``k``, not ``len(ranked[:k])``: a short list is a real precision cost of
    that arm (arm A returning 2 candidates is not "perfect precision at 10"), and dividing by the
    realised length would hand the zero-candidate arm the better number — the exact artefact
    OI-364 filed. A query with NO relevant judgment is excluded, as in recall.
    """
    if not relevant:
        return None
    return len(set(ranked[:k]) & relevant) / k


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Per-pair and overall macro means of every paired metric."""

    def _agg(subset: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "n": len(subset),
            "n_scored": len([r for r in subset if r["n_relevant"] > 0]),
            "arm_a_zero_rate": (
                len([r for r in subset if r["arm_a_zero"]]) / len(subset) if subset else None
            ),
            "arm_b_zero_rate": (
                len([r for r in subset if r["arm_b_zero"]]) / len(subset) if subset else None
            ),
            "arm_a_candidates_mean": _mean([float(r["arm_a_candidates"]) for r in subset]),
            "arm_b_candidates_mean": _mean([float(r["arm_b_candidates"]) for r in subset]),
            "fused_recall_a": _mean([r["fused_recall_a"] for r in subset if r["n_relevant"]]),
            "fused_recall_b": _mean([r["fused_recall_b"] for r in subset if r["n_relevant"]]),
            "fused_precision_a": _mean([r["fused_precision_a"] for r in subset if r["n_relevant"]]),
            "fused_precision_b": _mean([r["fused_precision_b"] for r in subset if r["n_relevant"]]),
            "arm_recall_a": _mean([r["arm_recall_a"] for r in subset if r["n_relevant"]]),
            "arm_recall_b": _mean([r["arm_recall_b"] for r in subset if r["n_relevant"]]),
            "arm_precision_a": _mean([r["arm_precision_a"] for r in subset if r["n_relevant"]]),
            "arm_precision_b": _mean([r["arm_precision_b"] for r in subset if r["n_relevant"]]),
            "n_negations_stripped": sum(int(r["n_negations_stripped"]) for r in subset),
            "queries_with_a_negation": len(
                [r for r in subset if int(r["n_negations_stripped"]) > 0]
            ),
        }

    by_pair = {p: _agg([r for r in rows if r.get("pair") == p]) for p in PAIRS}
    by_pair = {p: v for p, v in by_pair.items() if v["n"]}
    return {"overall": _agg(rows), "by_pair": by_pair}


def apply_verdict_rule(summary: dict[str, Any], *, precision_basis: str) -> dict[str, Any]:
    """The three pre-registered conditions, evaluated and REPORTED (never applied to config).

    ``precision_basis`` selects which precision@10 condition (iii) is read on — ``"arm"`` (the
    plan §6 metrics list defines precision@10 per ARM) or ``"fused"``. Both readings are
    published; neither re-pins anything.
    """
    overall = summary["overall"]
    pkey_a = f"{precision_basis}_precision_a"
    pkey_b = f"{precision_basis}_precision_b"
    i = bool(
        overall["arm_b_zero_rate"] is not None
        and overall["arm_a_zero_rate"] is not None
        and overall["arm_b_zero_rate"] < overall["arm_a_zero_rate"]
    )
    pair_drops: dict[str, float] = {}
    for pair, agg in summary["by_pair"].items():
        if agg["fused_recall_a"] is None or agg["fused_recall_b"] is None:
            continue
        pair_drops[pair] = round(agg["fused_recall_a"] - agg["fused_recall_b"], _DECIMALS)
    ii = bool(pair_drops) and all(_within(d, RECALL_DROP_TOLERANCE) for d in pair_drops.values())
    prec_drop = (
        None
        if overall[pkey_a] is None or overall[pkey_b] is None
        else round(overall[pkey_a] - overall[pkey_b], _DECIMALS)
    )
    iii = prec_drop is not None and _within(prec_drop, PRECISION_DROP_TOLERANCE)
    enough = overall["n"] >= MIN_QUERIES
    return {
        "rule_text_verbatim": VERDICT_RULE_TEXT,
        "precision_basis": precision_basis,
        "n_queries": overall["n"],
        "n_queries_required": MIN_QUERIES,
        "n_queries_met": enough,
        "condition_i_zero_candidate_rate_strictly_lower": i,
        "condition_i_values": {
            "arm_a": overall["arm_a_zero_rate"],
            "arm_b": overall["arm_b_zero_rate"],
        },
        "condition_ii_no_pair_fused_recall_drop_gt_0_02": ii,
        "condition_ii_pair_drops": pair_drops,
        "condition_iii_precision_drop_le_0_05": iii,
        "condition_iii_drop": prec_drop,
        "recommended": bool(enough and i and ii and iii),
        "note": (
            "RECOMMENDATION ONLY (PREREG bar 6 is report-only). No tau and no arm_weight_fts "
            "value is proposed by this leg, and no retrieval code path is changed."
        ),
    }


# ---------------------------------------------------------------------------
# the live A/B
# ---------------------------------------------------------------------------


def run_ab(  # noqa: PLR0913 - every knob is part of the pre-registered comparison
    engine,
    llm,
    queries: list[dict[str, Any]],
    relevant: dict[str, set[str]],
    *,
    cfg: dict,
    recall_k: int,
    arm_k: int | None = None,
) -> list[dict[str, Any]]:
    """One bounded READ ONLY transaction; per query: both FTS arms + the two fused rankings."""
    from km.common.config import cfg_value, embed_visual_model
    from km.ingest.embed import visual_dim
    from km.retrieval.hybrid import set_retrieval_session
    from km.retrieval.qlang import normalize_query

    dense_text_k = int(cfg_value(cfg, "retrieval.dense_top_k_text"))
    dense_visual_k = int(cfg_value(cfg, "retrieval.dense_top_k_visual"))
    fts_k = int(cfg_value(cfg, "retrieval.fts_top_k"))
    arm_k = arm_k or recall_k

    out: list[dict[str, Any]] = []
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '120s'"))
        conn.execute(text("SET LOCAL work_mem = '32MB'"))
        set_retrieval_session(conn, cfg)
        for item in queries:
            qid = item["qid"]
            nq = normalize_query(str(item["query"]))
            qvec_text = llm.embed_texts([nq])[0]
            qvec_visual = llm.embed_texts(
                [nq], model=embed_visual_model(cfg), dimensions=visual_dim(cfg)
            )[0]
            dt = dense_arm(conn, "embedding", qvec_text, dense_text_k)
            dv = dense_arm(conn, "embedding_v", qvec_visual, dense_visual_k)
            arm_a, arm_b, stripped = fts_arms(conn, nq, fts_k)
            fused_a = fused_top(cfg, dense_text=dt, dense_visual=dv, fts=arm_a, depth=recall_k)
            fused_b = fused_top(cfg, dense_text=dt, dense_visual=dv, fts=arm_b, depth=recall_k)
            rel = relevant.get(qid, set())
            out.append(
                {
                    "qid": qid,
                    "query": item["query"],
                    "normalized_query": nq,
                    "pair": item.get("pair"),
                    "language": item.get("language"),
                    "n_relevant": len(rel),
                    "n_negations_stripped_by_leg": stripped,
                    "n_negations_stripped": max(stripped.values(), default=0),
                    "arm_a_candidates": len(arm_a),
                    "arm_b_candidates": len(arm_b),
                    "arm_a_zero": not arm_a,
                    "arm_b_zero": not arm_b,
                    "dense_text_candidates": len(dt),
                    "dense_visual_candidates": len(dv),
                    "arm_recall_a": recall_at_k(arm_a, rel, arm_k),
                    "arm_recall_b": recall_at_k(arm_b, rel, arm_k),
                    "arm_precision_a": precision_at_k(arm_a, rel, arm_k),
                    "arm_precision_b": precision_at_k(arm_b, rel, arm_k),
                    "fused_recall_a": recall_at_k(fused_a, rel, recall_k),
                    "fused_recall_b": recall_at_k(fused_b, rel, recall_k),
                    "fused_precision_a": precision_at_k(fused_a, rel, recall_k),
                    "fused_precision_b": precision_at_k(fused_b, rel, recall_k),
                    "fused_a_top": fused_a,
                    "fused_b_top": fused_b,
                }
            )
        conn.rollback()
    return out


def _markdown(summary: dict[str, Any], verdicts: list[dict[str, Any]]) -> str:
    lines = [
        "| pair | n | arm A cands (mean) | arm B cands | A zero-rate | B zero-rate | "
        "fused recall@10 A | B | fused prec@10 A | B | arm prec@10 A | B | negations stripped |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]

    def _f(v: Any, nd: int = 4) -> str:
        return "—" if v is None else f"{v:.{nd}f}"

    for name in [*summary["by_pair"], "OVERALL"]:
        agg = summary["overall"] if name == "OVERALL" else summary["by_pair"][name]
        lines.append(
            f"| {name} | {agg['n']} | {_f(agg['arm_a_candidates_mean'], 1)} | "
            f"{_f(agg['arm_b_candidates_mean'], 1)} | {_f(agg['arm_a_zero_rate'])} | "
            f"{_f(agg['arm_b_zero_rate'])} | {_f(agg['fused_recall_a'])} | "
            f"{_f(agg['fused_recall_b'])} | {_f(agg['fused_precision_a'])} | "
            f"{_f(agg['fused_precision_b'])} | {_f(agg['arm_precision_a'])} | "
            f"{_f(agg['arm_precision_b'])} | {agg['n_negations_stripped']} |"
        )
    for v in verdicts:
        lines += [
            "",
            f"**Verdict rule read on {v['precision_basis']}-level precision@10** — "
            f"recommended: `{v['recommended']}` "
            f"(n {v['n_queries']} >= {v['n_queries_required']}: {v['n_queries_met']}; "
            f"(i) {v['condition_i_zero_candidate_rate_strictly_lower']}; "
            f"(ii) {v['condition_ii_no_pair_fused_recall_drop_gt_0_02']}; "
            f"(iii) {v['condition_iii_precision_drop_le_0_05']})",
        ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--queries", type=Path, default=Path("eval/real/gold/retrieval/queries.jsonl"))
    ap.add_argument(
        "--silver",
        type=Path,
        default=Path("eval/silver/retrieval-oi341/silver/silver-final.jsonl"),
    )
    ap.add_argument("--out-dir", type=Path, default=Path("eval/reports/session-81/oi341/fts-ab"))
    ap.add_argument("--dsn", default=os.environ.get("KM_DATABASE_URL"))
    args = ap.parse_args(argv)
    if not args.dsn:
        print("no DSN (set KM_DATABASE_URL or pass --dsn)", file=sys.stderr)
        return 3

    from km.common.config import cfg_value, load_config

    cfg = load_config().toml
    recall_k = int(cfg_value(cfg, "eval.recall_k"))
    queries = load_queries(args.queries)
    relevant = load_relevant(args.silver)
    engine = _engine(args.dsn)
    llm = no_cache_llm()
    rows = run_ab(engine, llm, queries, relevant, cfg=cfg, recall_k=recall_k)
    summary = summarize(rows)
    verdicts = [
        apply_verdict_rule(summary, precision_basis="arm"),
        apply_verdict_rule(summary, precision_basis="fused"),
    ]
    payload = {
        "tool": "eval/tools/oi341_fts_ab_run.py",
        "generated_utc": datetime.now(UTC).isoformat(),
        "queries_file": str(args.queries),
        "silver_file": str(args.silver),
        "recall_k": recall_k,
        "arm_a": "km.retrieval.hybrid.build_fts_sql (imported) + NOT graphic_dropped",
        "arm_b": "the same statement with oi341_fts_ab.relax_tsquery applied per tsquery leg",
        "dense_arms": "retrieved ONCE per query and held FIXED across the arms",
        "relevance": "silver grade >= 2 (PREREG rule 1); pooled against the depth-10 pool",
        "substrate_fingerprint_at_run": substrate_fingerprint(engine),
        "config_pin": {
            k: cfg_value(cfg, k)
            for k in (
                "retrieval.dense_top_k_text",
                "retrieval.dense_top_k_visual",
                "retrieval.fts_top_k",
                "retrieval.rrf_k",
                "retrieval.arm_weight_dense_text",
                "retrieval.arm_weight_dense_visual",
                "retrieval.arm_weight_fts",
                "retrieval.hnsw_ef_search",
                "eval.recall_k",
            )
        },
        "summary": summary,
        "verdicts": verdicts,
        "queries": rows,
    }
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "fts-ab.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (args.out_dir / "fts-ab.md").write_text(_markdown(summary, verdicts), encoding="utf-8")
    print(_markdown(summary, verdicts))
    print(f"wrote {args.out_dir}/fts-ab.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
