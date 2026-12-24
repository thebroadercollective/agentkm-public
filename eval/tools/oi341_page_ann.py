"""OI-224 — the page-ANN before/after under the counterfactual render floor (plan §5). READ-ONLY.

**Why the retrieval suite cannot do this** (R-04): ``adapters_live_retrieval.py`` exercises
``run_point_path`` only; the page arm is the ROUTER's own probe, ``km.retrieval.router._ANN_PAGE_SQL``.
No retrieval-suite number can move with the render floor.

**Why the traces cannot do M1/M2** (r1 M2 — this corrects OI-224's own "computable offline" note):
``retrieval_traces.router`` persists ``probe_hits: {entities: N, pages: N}`` — COUNTS. The only page
ids in a trace are the ``selected`` rows of kind ``page``, i.e. pages that survived ``synth_select``,
not the router's ``ann_page`` match list. So M1/M2 have no trace substrate and are measured LIVE.

**Why a widened k is mandatory.** The probe is ``LIMIT :k`` at ``[router].ann_probe_top_k = 10`` and
``ann_probe_cosine_min = 0.55``. Removing r pages from a 10-row cut by set subtraction ignores ranks
11+ that would REFILL the cut, so a naive subtraction over-states displacement and makes "page_ids
still non-empty" pessimistic by construction — the ceiling of the metric would be an artefact of k,
exactly the (c) failure the construct-validity rule names. So: run the IMPORTED statement at
``k = 5 x ann_probe_top_k`` (50), apply the counterfactual, then RE-CUT at ``k = 10`` and
``cosine >= 0.55``, and diff against the un-filtered cut taken the SAME way.

**The counterfactual.** Today's floor is ``[synth].provisional_page_min_claims`` applied to
PROVISIONAL entities only (``km.synth.revision._below_provisional_claim_floor``). The extension under
consideration adds ``e.status = 'active' AND e.claim_count < floor``. This tool marks those pages
unrendered IN THE RE-RUN'S RESULT SET ONLY. No page is deleted, no floor is changed, nothing is
written.

**The metrics.**

* **M1 — page-arm displacement**: per query, ``|removed from the k=10 cut| / |k=10 cut|`` after refill.
* **M2 — synthesis-branch survival**: fraction of queries whose post-counterfactual re-cut is still
  non-empty (the router still has a page arm at all).
* **M3 — page-citation loss**: over the frozen §G.10 answers, of the citations with ``kind == "page"``,
  the fraction whose ``ref_id`` would be unrendered. ⚠ Bounded by the citation cap OI-370 names (22 =
  12 chunks + 10 pages; 14 of 31 answers sat on it), so a lost page may simply be replaced by the next
  one — which M3 CANNOT see.
* **M4 — answer-level impact: NOT COMPUTABLE OFFLINE.** It needs the composer to re-run under the
  counterfactual, i.e. a config change, i.e. an owner act. Declared report-only and not attempted.

⚠ **M1/M2 are a SAME-DAY measurement on the served RETRIEVAL embedder, not §G.10-time state.** Pages
regenerated after §G.10 (the §G.9 relight and the QA sitting both moved entities and pages) and the
embedder is the retrieval alias, not the ingestion one. The run record carries the page count,
``sum``/``max`` of ``pages.current_rev`` and the serve identity at measurement time. Never present
M1/M2 as a reading of the §G.10 run.

**Decision rule: there is none.** This measurement INFORMS OI-224; the floor extension is an owner
decision. The tool publishes M1–M3 with their denominators and stops.

Usage (read-only on ``km``; needs the RETRIEVAL model set served)::

    python eval/tools/oi341_page_ann.py \\
        --queries eval/real/gold/retrieval/queries.jsonl \\
        --queries eval/reports/session-53/redemo/queries-s53.jsonl \\
        --traces eval/reports/session-78/e-final/g10/ask \\
        --out-dir eval/reports/session-81/oi341/page-ann

Exit codes: 0 ok · 2 assertion failure (no-cache wrapper missing) · 3 DB/model plane unavailable.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import bindparam, text

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oi341_pool_build import _engine, no_cache_llm  # noqa: E402

__all__ = [
    "WIDEN_FACTOR",
    "counterfactually_unrendered",
    "displacement",
    "re_cut",
    "summarize",
]

#: The probe is re-run at ``WIDEN_FACTOR x ann_probe_top_k`` so the re-cut can REFILL (plan §5).
WIDEN_FACTOR = 5


def re_cut(rows: list[dict[str, Any]], *, k: int, cosine_min: float) -> list[str]:
    """The router's own cut, re-taken over a widened, already-ordered result set.

    ``rows`` are ``{page_id, score}`` in the statement's ``ORDER BY`` order. The cosine filter is
    applied in PYTHON exactly as ``router._ann_matches`` does it — a NaN cosine sorts above any
    number in Postgres, so an SQL-side threshold would let it through.
    """
    kept = [r for r in rows if float(r["score"]) >= cosine_min]
    return [str(r["page_id"]) for r in kept[:k]]


def counterfactually_unrendered(rows: list[dict[str, Any]], *, floor: int) -> set[str]:
    """Page ids the PROPOSED floor extension would leave unrendered.

    The extension is ``e.status = 'active' AND e.claim_count < floor`` — today's floor already
    covers ``provisional``. ``floor <= 0`` disables the lever, exactly as the live reader does.

    ⚠ **ENTITY pages only.** The live floor is entity-scoped (`revision.py`: topic pages are NOT
    floored — a topic projection draws on topic material, not on one backing entity's claim
    count), so a topic page whose optional backing concept entity happens to be thin must NOT be
    counted as unrendered. Every page in THIS run's measured sets was `kind = 'entity'` (286 of
    286, verified by a bounded read), so the guard moved no number here; it exists so a future
    re-run over a corpus with topic pages cannot silently over-state M1 and M3.
    """
    if floor <= 0:
        return set()
    return {
        str(r["page_id"])
        for r in rows
        if r.get("kind") == "entity"
        and r.get("entity_status") == "active"
        and r.get("entity_claim_count") is not None
        and int(r["entity_claim_count"]) < floor
    }


def displacement(baseline: list[str], counterfactual: list[str]) -> float | None:
    """M1 for one query: the share of the baseline cut the counterfactual removed, after refill."""
    if not baseline:
        return None
    return len(set(baseline) - set(counterfactual)) / len(baseline)


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """M1/M2 over a query set, with every denominator stated."""
    with_cut = [r for r in rows if r["baseline_cut_size"] > 0]
    m1 = [r["m1_displacement"] for r in with_cut if r["m1_displacement"] is not None]
    return {
        "n_queries": len(rows),
        "n_queries_with_a_baseline_cut": len(with_cut),
        "m1_displacement_macro_mean": _mean(m1),
        "m1_distribution": {
            "zero": len([v for v in m1 if v == 0.0]),
            "0_to_0.25": len([v for v in m1 if 0.0 < v <= 0.25]),
            "0.25_to_0.5": len([v for v in m1 if 0.25 < v <= 0.5]),
            "0.5_to_0.75": len([v for v in m1 if 0.5 < v <= 0.75]),
            "0.75_to_1": len([v for v in m1 if 0.75 < v <= 1.0]),
        },
        "m2_survival_over_all_queries": (
            len([r for r in rows if r["counterfactual_cut_size"] > 0]) / len(rows) if rows else None
        ),
        "m2_survival_over_queries_with_a_baseline_cut": (
            len([r for r in with_cut if r["counterfactual_cut_size"] > 0]) / len(with_cut)
            if with_cut
            else None
        ),
        "baseline_cut_empty": len(rows) - len(with_cut),
    }


# ---------------------------------------------------------------------------
# live substrate
# ---------------------------------------------------------------------------

_PAGE_ENTITY_SQL = text(
    "SELECT p.page_id, p.kind, p.entity_id, p.current_rev,"
    "       e.status AS entity_status, e.claim_count AS entity_claim_count"
    "  FROM km.pages p LEFT JOIN km.entities e ON e.entity_id = p.entity_id"
    " WHERE p.page_id IN :ids"
).bindparams(bindparam("ids", expanding=True))


def page_facts(conn, page_ids: list[str]) -> dict[str, dict[str, Any]]:
    """PK-keyed read of the entity status/claim_count behind each page (bounded, index-backed)."""
    if not page_ids:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for i in range(0, len(page_ids), 100):
        for r in conn.execute(_PAGE_ENTITY_SQL, {"ids": page_ids[i : i + 100]}).all():
            out[str(r.page_id)] = {
                "kind": r.kind,
                "entity_id": str(r.entity_id) if r.entity_id else None,
                "current_rev": int(r.current_rev),
                "entity_status": r.entity_status,
                "entity_claim_count": (
                    None if r.entity_claim_count is None else int(r.entity_claim_count)
                ),
            }
    return out


def page_substrate(conn) -> dict[str, Any]:
    """The measurement-time page state M1/M2 must be quoted beside (plan §5's warning)."""
    row = conn.execute(
        text(
            "SELECT count(*) AS pages, sum(current_rev) AS rev_sum, max(current_rev) AS rev_max,"
            "       count(*) FILTER (WHERE embedding IS NOT NULL) AS embedded"
            "  FROM km.pages"
        )
    ).one()
    return {
        "pages": int(row.pages),
        "current_rev_sum": int(row.rev_sum or 0),
        "current_rev_max": int(row.rev_max or 0),
        "pages_with_an_embedding": int(row.embedded),
    }


def run_probe(engine, llm, queries: list[dict[str, Any]], *, cfg: dict) -> dict[str, Any]:
    """The live, widened, read-only re-run of the router's page probe."""
    from km.common.config import cfg_value
    from km.ingest.embed import vector_literal
    from km.retrieval.qlang import normalize_query
    from km.retrieval.router import _ANN_PAGE_SQL, _set_probe_session

    top_k = int(cfg_value(cfg, "router.ann_probe_top_k"))
    cos_min = float(cfg_value(cfg, "router.ann_probe_cosine_min"))
    floor = int(cfg_value(cfg, "synth.provisional_page_min_claims", 3))
    wide_k = WIDEN_FACTOR * top_k

    rows: list[dict[str, Any]] = []
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '120s'"))
        conn.execute(text("SET LOCAL work_mem = '32MB'"))
        # ef must cover the WIDENED probe, not the configured top_k (major #8's rule).
        conn.execute(
            text("SELECT set_config('hnsw.ef_search', :ef, true)"),
            {"ef": str(max(wide_k, int(cfg_value(cfg, "retrieval.hnsw_ef_search", 64))))},
        )
        _set_probe_session(conn, cfg)
        substrate = page_substrate(conn)
        for item in queries:
            nq = normalize_query(str(item["query"]))
            qvec = llm.embed_texts([nq])[0]
            probe = conn.execute(_ANN_PAGE_SQL, {"qvec": vector_literal(qvec), "k": wide_k}).all()
            hits = [{"page_id": str(r.id), "score": float(r.score)} for r in probe]
            facts = page_facts(conn, [h["page_id"] for h in hits])
            for h in hits:
                h.update(facts.get(h["page_id"], {}))
            unrendered = counterfactually_unrendered(hits, floor=floor)
            baseline = re_cut(hits, k=top_k, cosine_min=cos_min)
            cf = re_cut(
                [h for h in hits if h["page_id"] not in unrendered], k=top_k, cosine_min=cos_min
            )
            rows.append(
                {
                    "qid": item["qid"],
                    "query": item["query"],
                    "set": item.get("set"),
                    "widened_hits": len(hits),
                    "widened_hits_above_cosine": len([h for h in hits if h["score"] >= cos_min]),
                    "baseline_cut_size": len(baseline),
                    "counterfactual_cut_size": len(cf),
                    "n_unrendered_in_widened": len(unrendered),
                    "m1_displacement": displacement(baseline, cf),
                    "baseline_cut": baseline,
                    "counterfactual_cut": cf,
                }
            )
        conn.rollback()
    return {
        "config_pin": {
            "router.ann_probe_top_k": top_k,
            "router.ann_probe_cosine_min": cos_min,
            "synth.provisional_page_min_claims": floor,
            "widened_k": wide_k,
        },
        "page_substrate_at_measurement": substrate,
        "queries": rows,
    }


def run_m3(engine, trace_dir: Path, *, cfg: dict) -> dict[str, Any]:
    """M3 — page-citation loss over the frozen §G.10 answers."""
    from km.common.config import cfg_value

    floor = int(cfg_value(cfg, "synth.provisional_page_min_claims", 3))
    answers: list[dict[str, Any]] = []
    page_ids: set[str] = set()
    for path in sorted(trace_dir.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        cites = [c for c in (data.get("citations") or []) if c.get("kind") == "page"]
        answers.append(
            {
                "qid": data.get("qid"),
                "n_citations": data.get("n_citations"),
                "n_page_citations": len(cites),
                "page_ref_ids": [str(c["ref_id"]) for c in cites],
            }
        )
        page_ids.update(str(c["ref_id"]) for c in cites)

    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '60s'"))
        facts = page_facts(conn, sorted(page_ids))
        conn.rollback()
    unrendered = counterfactually_unrendered(
        [{"page_id": pid, **f} for pid, f in facts.items()], floor=floor
    )
    missing = sorted(page_ids - set(facts))
    total = sum(a["n_page_citations"] for a in answers)
    lost = 0
    for a in answers:
        a["n_page_citations_unrendered"] = len([p for p in a["page_ref_ids"] if p in unrendered])
        a["n_page_citations_gone_from_km_pages"] = len(
            [p for p in a["page_ref_ids"] if p in missing]
        )
        lost += a["n_page_citations_unrendered"]
    return {
        "trace_dir": str(trace_dir),
        "n_answers": len(answers),
        "n_page_citations": total,
        "n_page_citations_unrendered": lost,
        "m3_page_citation_loss": (lost / total) if total else None,
        "distinct_pages_cited": len(page_ids),
        "distinct_pages_unrendered": len(unrendered),
        "distinct_pages_no_longer_in_km_pages": len(missing),
        "cap_caveat": (
            "Both runs top out at 22 citations = 12 chunks (rerank_keep_top) + 10 pages and 14 of "
            "31 answers sat on the cap (OI-370), so a lost page may simply be replaced by the "
            "next one — which M3 cannot see. M3 is an upper bound on VISIBLE loss, not an "
            "answer-level impact."
        ),
        "answers": answers,
    }


def load_queries(paths: list[Path]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for p in paths:
        for line in p.read_text(encoding="utf-8").split("\n"):
            if not line.strip():
                continue
            rec = json.loads(line)
            rows.append(
                {
                    "qid": str(rec.get("qid") or rec["id"]),
                    "query": rec["query"],
                    "set": p.stem,
                }
            )
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--queries", type=Path, action="append", default=None)
    ap.add_argument("--traces", type=Path, default=Path("eval/reports/session-78/e-final/g10/ask"))
    ap.add_argument("--out-dir", type=Path, default=Path("eval/reports/session-81/oi341/page-ann"))
    ap.add_argument("--dsn", default=os.environ.get("KM_DATABASE_URL"))
    args = ap.parse_args(argv)
    if not args.dsn:
        print("no DSN (set KM_DATABASE_URL or pass --dsn)", file=sys.stderr)
        return 3
    query_paths = args.queries or [
        Path("eval/real/gold/retrieval/queries.jsonl"),
        Path("eval/reports/session-53/redemo/queries-s53.jsonl"),
    ]

    from km.common.config import embed_text_model, load_config

    cfg = load_config().toml
    engine = _engine(args.dsn)
    llm = no_cache_llm()
    queries = load_queries(query_paths)
    probe = run_probe(engine, llm, queries, cfg=cfg)
    by_set: dict[str, list[dict[str, Any]]] = {}
    for r in probe["queries"]:
        by_set.setdefault(str(r["set"]), []).append(r)
    payload = {
        "tool": "eval/tools/oi341_page_ann.py",
        "generated_utc": datetime.now(UTC).isoformat(),
        "query_files": [str(p) for p in query_paths],
        "serve_pin": {
            "system_phase": os.environ.get("KM_SYSTEM_PHASE") or "(toml)",
            "embed_text_model": embed_text_model(cfg),
        },
        "same_day_caveat": (
            "M1/M2 are a SAME-DAY measurement on the served retrieval embedder, not §G.10-time "
            "state: pages regenerated after §G.10 (the §G.9 relight and the QA sitting both "
            "moved entities and pages) and the embedder is the retrieval alias, not the "
            "ingestion one."
        ),
        "decision_rule": "NONE — this measurement informs OI-224; the floor extension is an owner act.",
        "m4": "NOT COMPUTABLE OFFLINE (needs the composer re-run under the counterfactual).",
        **{k: probe[k] for k in ("config_pin", "page_substrate_at_measurement")},
        "summary_overall": summarize(probe["queries"]),
        "summary_by_set": {k: summarize(v) for k, v in by_set.items()},
        "m3": run_m3(engine, args.traces, cfg=cfg),
        "queries": probe["queries"],
    }
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "page-ann.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({k: payload[k] for k in ("summary_overall", "summary_by_set")}, indent=2))
    print(json.dumps({k: v for k, v in payload["m3"].items() if k != "answers"}, indent=2))
    print(f"wrote {args.out_dir}/page-ann.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
