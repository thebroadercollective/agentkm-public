"""D5 / D6 live captures on today's store through the production retrieval stack (in process, never host-direct).

``probe``  PLANE.15 checkable-answer probe of the engines the two captures cross, through the gateway by family:
           embeds (text and visual query side: a paraphrase is nearer than an unrelated sentence), km-rerank (the
           relevant passage outscores the irrelevant one), km-generate (a fixed one-word answer). Synthetic text only.
``ask``    D5 / CITE-CAL: the production ``run_ask`` per question, with the app's effective config (km.toml merged
           with km.config, as km-api builds it). It WRITES what /ask writes and nothing else: one km.retrieval_traces
           row, one km.answers row, km.degradations rows for any warning. Per question: the answer markdown, every
           cited block WHOLE (text included), post_check, status, warnings, wall time, outcome class.
``pool``   D6 / SUBFLOOR-BROAD: the production point path (``point_retrieval``: embed, arms, fusion, pool, rerank)
           over an engine whose every connection is a READ ONLY session: the WHOLE rescored rerank pool with each
           passage's score, its tau, the selection, and every pool passage's text as a composer block shows it.
           ``qualifies`` = no pool passage at or above tau (GOLD-SPECS section 4 selection).

Every model call goes through ``km.common.llm`` wrapped in the cache-busting ``_NoCacheLLM`` (EVAL.18); the width is
``sized_fanout_width`` over the four aliases the path crosses and is logged with the peak in flight (PLANE.13); in the
retrieval phase km-dispatch only observes, so the width is the bound (PLANE.06). Outcome classes (EVAL.33): ``ok``,
``empty_selection`` (ask: the empty-answer template; pool: an empty pool), ``error`` (the exception TYPE recorded).

    PYTHONPATH=$PWD/src:$PWD/eval/tools python -m d3cap.live {probe|ask|pool} --run-root <dir> --expect-db km ...
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import math
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from d3cap.common import (
    CaptureRefused,
    assert_read_only,
    canonical,
    read_only_engine,
    require_local_only,
    sha256_file,
    write_jsonl,
)

ALIASES = ("km-embed-text-retrieval", "km-embed-visual-retrieval", "km-rerank", "km-generate")
SEED = "s143-d3cap"
OUTCOMES = ("ok", "empty_selection", "error")


# ----------------------------------------------------------------------------- pure parts


def load_questions(path: Path) -> list[dict[str, Any]]:
    """qid / question / language ONLY: no other field of a pack row is read (a gold field such as ``facts`` never
    enters this process, EVAL.14)."""
    from km.common.jsonl import read_jsonl

    out = []
    for r in read_jsonl(path):
        out.append(
            {"qid": str(r["qid"]), "question": str(r["question"]), "language": r.get("language")}
        )
    if len({q["qid"] for q in out}) != len(out):
        raise CaptureRefused(f"{path}: duplicate qid")
    return out


def seeded_order(qids: Sequence[str], seed: str = SEED) -> list[str]:
    return sorted(qids, key=lambda q: hashlib.sha256(f"{seed}|{q}".encode()).hexdigest())


def select(
    questions: Sequence[Mapping[str, Any]], n: int | None, languages: Sequence[str] | None
) -> list[dict]:
    pool = [dict(q) for q in questions if not languages or q.get("language") in languages]
    by = {q["qid"]: q for q in pool}
    order = seeded_order(list(by))
    return [by[q] for q in (order if n is None else order[:n])]


def block_record(b: Any) -> dict[str, Any]:
    """One cited / pool block, whole (``CiteBlock`` or ``CiteBlockV2``)."""
    d = dataclasses.asdict(b) if dataclasses.is_dataclass(b) else dict(b)
    return {
        k: (str(v) if k in ("chunk_id", "doc_id", "ref_id") and v is not None else v)
        for k, v in d.items()
    }


def pool_row(
    q: Mapping[str, Any],
    result: Any,
    blocks: Mapping[str, Mapping[str, Any]],
    warnings: Sequence[Mapping[str, Any]],
    wall_s: float,
) -> dict[str, Any]:
    tau = result.tau
    selected = {str(s.chunk_id) for s in result.selected}
    pool = []
    for rank, r in enumerate(result.reranked, 1):
        cid = str(r.chunk_id)
        score = float(r.rerank_score)
        pool.append(
            {
                "rank": rank,
                "chunk_id": cid,
                "score": score,
                "above_tau": tau is not None and score >= tau,
                "selected": cid in selected,
                "block": blocks.get(cid),
            }
        )
    top = max((p["score"] for p in pool), default=None)
    return {
        "qid": q["qid"],
        "question": q["question"],
        "pack_language": q.get("language"),
        "query_language": result.query_language,
        "outcome": "ok" if pool else "empty_selection",
        "tau": tau,
        "rerank_model": result.rerank_model,
        "fused_n": len(result.fused),
        "pool_n": len(pool),
        "above_tau_n": sum(1 for p in pool if p["above_tau"]),
        "selected_n": len(selected),
        "top_score": top,
        "qualifies": bool(pool) and tau is not None and top is not None and top < tau,
        "pool": pool,
        "pool_blocks_missing": sum(1 for p in pool if p["block"] is None),
        "timings_ms": dict(result.timings_ms or {}),
        "warnings": [w.get("kind") for w in warnings],
        "wall_s": round(wall_s, 3),
    }


def ask_row(q: Mapping[str, Any], oc: Any, wall_s: float) -> dict[str, Any]:
    import re

    cited = sorted({int(n) for n in re.findall(r"\[(\d+)\]", oc.markdown or "")})
    pc = oc.post_check or {}
    return {
        "qid": q["qid"],
        "question": q["question"],
        "pack_language": q.get("language"),
        "query_language": oc.query_language,
        "outcome": "empty_selection" if pc.get("empty_selection") else "ok",
        "status": oc.status,
        "markdown": oc.markdown,
        "composer_version": oc.composer_version,
        "citations": [block_record(b) for b in oc.citations],
        "cited_ids_in_markdown": cited,
        "post_check": pc,
        "warnings": [w.get("kind") for w in oc.warnings],
        "tensions_rendered": len(oc.tensions_rendered),
        "trace_id": str(oc.trace_id),
        "answer_id": str(oc.answer_id),
        "wall_s": round(wall_s, 3),
    }


def error_row(q: Mapping[str, Any], exc: BaseException, wall_s: float) -> dict[str, Any]:
    return {
        "qid": q["qid"],
        "question": q["question"],
        "pack_language": q.get("language"),
        "outcome": "error",
        "error_class": type(exc).__name__,
        "wall_s": round(wall_s, 3),
    }


def timing_summary(rows: Sequence[Mapping[str, Any]], total_s: float, k: int) -> dict[str, Any]:
    w = sorted(float(r["wall_s"]) for r in rows)
    if not w:
        return {"n": 0}

    def pct(p: float) -> float:
        return w[min(len(w) - 1, max(0, math.ceil(p * len(w)) - 1))]

    return {
        "n": len(w),
        "k": k,
        "wall_total_s": round(total_s, 1),
        "per_item_s_min": round(w[0], 2),
        "per_item_s_median": round(pct(0.5), 2),
        "per_item_s_max": round(w[-1], 2),
        "per_item_s_mean": round(sum(w) / len(w), 2),
        "throughput_items_per_h": round(len(w) / total_s * 3600.0, 1) if total_s > 0 else None,
    }


def cos(a: Sequence[float], b: Sequence[float]) -> float:
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(x * x for x in b)) or 1.0
    return sum(x * y for x, y in zip(a, b, strict=True)) / (na * nb)


PROBE_TEXTS = (
    "The pump must be serviced every twelve months.",
    "Annual maintenance of the pump is required.",
    "Paris is the capital of France.",
)


def embed_verdict(v: Sequence[Sequence[float]]) -> dict[str, Any]:
    near, far = cos(v[0], v[1]), cos(v[0], v[2])
    return {"cos_paraphrase": round(near, 4), "cos_unrelated": round(far, 4), "pass": near > far}


def rerank_verdict(scores: Sequence[float]) -> dict[str, Any]:
    return {
        "scores": [round(float(x), 4) for x in scores],
        "pass": float(scores[0]) > float(scores[1]),
    }


def generate_verdict(reply: str) -> dict[str, Any]:
    return {"reply": reply[:40], "pass": reply.strip().strip(".").lower() == "blue"}


def probe_family(fn: Callable[[], Any], verdict: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
    """One family's checkable call: its verdict, or ``answered: False`` with the error TYPE and a short reason (an
    unserved endpoint is a recorded state, never a crash, PLANE.18)."""
    t = time.perf_counter()
    try:
        got = fn()
    except Exception as exc:  # noqa: BLE001 - the state is the record
        msg = str(exc).replace("\n", " ")
        return {
            "answered": False,
            "pass": False,
            "error_class": type(exc).__name__,
            "reason": msg[:160],
        }
    return {"answered": True, **verdict(got), "wall_s": round(time.perf_counter() - t, 3)}


def probe_summary(fams: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    return {
        "families": dict(fams),
        "all_pass": all(f["pass"] for f in fams.values()),
        "unanswered": sorted(k for k, f in fams.items() if not f["answered"]),
    }


# ----------------------------------------------------------------------------- live wiring


class _Adapter:  # the shape sized_fanout_width reads
    fanout_aliases = ALIASES

    def __init__(self, llm: Any) -> None:
        self.llm = llm


def _llm():  # pragma: no cover - live
    from km.common.llm import LLMClient
    from km.evalx.adapters_live_claims import _NoCacheLLM

    llm = _NoCacheLLM(LLMClient())
    if type(llm).__name__ != "_NoCacheLLM":
        raise CaptureRefused("refusing to call the gateway without cache busting (EVAL.18)")
    return llm


def _effective_cfg(engine, expect_db: str):  # pragma: no cover - live
    """km-api's ``_effective_cfg``: km.toml merged with the km.config table, read READ ONLY."""
    from sqlalchemy import text

    from km.common.config import effective_config, load_config

    cfg = load_config()
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        assert_read_only(conn, expect_db)
        eff = effective_config(conn, cfg.toml)
        conn.rollback()
    return dataclasses.replace(cfg, toml=eff)


def _rerank_stamp(llm) -> dict[str, Any] | None:  # pragma: no cover - live
    try:
        return llm.rerank_identity("km-rerank").stamp()
    except Exception as exc:  # noqa: BLE001 - recorded, the canary decides
        return {"unread": type(exc).__name__}


def _gateway_models(llm) -> list[str]:  # pragma: no cover - live
    """The gateway's model list (through the gateway, never an engine host)."""
    import httpx

    inner = getattr(llm, "_inner", llm)
    base = str(getattr(inner, "base_url", "") or "")
    if not base:
        return []
    try:
        hdr = (
            {"Authorization": f"Bearer {inner.api_key}"} if getattr(inner, "api_key", None) else {}
        )
        r = httpx.get(base.rstrip("/") + "/models", headers=hdr, timeout=10)
        return sorted(m.get("id") for m in r.json().get("data", []))
    except Exception:  # noqa: BLE001
        return []


def _table_counts(engine, expect_db: str) -> dict[str, Any]:  # pragma: no cover - live
    """Exact max ids / row counts of the tables /ask writes, plus the km schema's write counters (report-only: other
    sessions and workers write too)."""
    from sqlalchemy import text

    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        assert_read_only(conn, expect_db)
        out = {
            "retrieval_traces": conn.execute(
                text("SELECT count(*) FROM km.retrieval_traces")
            ).scalar_one(),
            "answers": conn.execute(text("SELECT count(*) FROM km.answers")).scalar_one(),
            "degradations": conn.execute(text("SELECT count(*) FROM km.degradations")).scalar_one(),
            "audit_log_max_id": conn.execute(text("SELECT max(id) FROM km.audit_log")).scalar_one(),
        }
        stat = conn.execute(
            text(
                "SELECT relname, n_tup_ins, n_tup_upd, n_tup_del FROM pg_stat_user_tables WHERE schemaname = 'km'"
            )
        ).all()
        conn.rollback()
    out["pg_stat"] = {r[0]: [int(r[1]), int(r[2]), int(r[3])] for r in stat}
    return out


def _stat_delta(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    d = {
        k: (after[k] or 0) - (before[k] or 0)
        for k in ("retrieval_traces", "answers", "degradations", "audit_log_max_id")
    }
    moved = {}
    for t, a in after["pg_stat"].items():
        b = before["pg_stat"].get(t, [0, 0, 0])
        diff = [a[i] - b[i] for i in range(3)]
        if any(diff):
            moved[t] = {"ins": diff[0], "upd": diff[1], "del": diff[2]}
    d["pg_stat_moved_tables"] = moved
    return d


def _drive(
    items: Sequence[Mapping[str, Any]],
    k: int,
    one: Callable[[Mapping[str, Any]], dict],
    log: Callable[[str], None],
) -> tuple[list[dict], float, int]:  # pragma: no cover - live
    lock = threading.Lock()
    infl = {"now": 0, "peak": 0}

    def wrapped(q: Mapping[str, Any]) -> dict:
        with lock:
            infl["now"] += 1
            infl["peak"] = max(infl["peak"], infl["now"])
            log(f"start {q['qid']} in_flight={infl['now']}")
        t = time.perf_counter()
        try:
            row = one(q)
        except Exception as exc:  # noqa: BLE001 - an error is an outcome class, recorded
            row = error_row(q, exc, time.perf_counter() - t)
        with lock:
            infl["now"] -= 1
            log(f"done {q['qid']} outcome={row['outcome']} wall_s={row['wall_s']}")
        return row

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=max(1, k)) as ex:
        rows = list(ex.map(wrapped, items))
    return rows, time.perf_counter() - t0, infl["peak"]


def cmd_probe(a: argparse.Namespace) -> int:  # pragma: no cover - live
    from km.common.config import embed_visual_model, load_config
    from km.common.llm import thinking_kwargs
    from km.ingest.embed import visual_dim

    cfg = load_config()
    llm = _llm()
    vis = embed_visual_model(cfg.toml)
    q = "How often must the pump be serviced?"
    msg = [
        {
            "role": "user",
            "content": "Reply with exactly one lower-case word, the colour of a clear daytime sky.",
        }
    ]
    fams = {
        "km-embed-text-retrieval": probe_family(
            lambda: llm.embed_texts(list(PROBE_TEXTS), model="km-embed-text-retrieval"),
            embed_verdict,
        ),
        vis: probe_family(
            lambda: llm.embed_texts(list(PROBE_TEXTS), model=vis, dimensions=visual_dim(cfg.toml)),
            embed_verdict,
        ),
        "km-rerank": probe_family(
            lambda: llm.rerank(q, [PROBE_TEXTS[0], PROBE_TEXTS[2]], model="km-rerank"),
            rerank_verdict,
        ),
        "km-generate": probe_family(
            lambda: llm.generate(
                msg, model="km-generate", max_tokens=16, extra_body=thinking_kwargs(False)
            ),
            generate_verdict,
        ),
    }
    rec = {
        "at": datetime.now(UTC).isoformat(),
        "rerank_identity": _rerank_stamp(llm),
        "gateway_models": _gateway_models(llm),
        **probe_summary(fams),
    }
    out = Path(a.run_root) / "plane-probe.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rec, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8")
    print(canonical({"all_pass": rec["all_pass"], "unanswered": rec["unanswered"]}))
    return 0 if rec["all_pass"] else 1


def _common(a: argparse.Namespace, what: str):  # pragma: no cover - live
    from km.evalx.adapters_live_retrieval import sized_fanout_width

    run_root = Path(a.run_root).resolve()
    lo = require_local_only(run_root / "local-only" / f"{what}-rows.jsonl", "rows")
    if lo.exists():
        raise CaptureRefused(f"{lo} exists: a capture leg is written once (pick a new --run-root)")
    lo.parent.mkdir(parents=True, exist_ok=True)
    qs = select(
        load_questions(Path(a.questions)), a.n, a.languages.split(",") if a.languages else None
    )
    llm = _llm()
    ro = read_only_engine()
    cfg = _effective_cfg(ro, a.expect_db)
    if str(cfg.toml.get("system", {}).get("phase")) != "retrieval":
        raise CaptureRefused(
            "[system].phase is not retrieval: the retrieval stack is not the configured set"
        )
    k, caps, dmode = sized_fanout_width(_Adapter(llm), dict(cfg.toml), a.k)
    log_f = (lo.parent / f"{what}.log").open("a", encoding="utf-8")
    lock = threading.Lock()

    def log(msg: str) -> None:
        with lock:
            log_f.write(f"{datetime.now(UTC).isoformat()} {msg}\n")
            log_f.flush()

    return run_root, lo, qs, llm, ro, cfg, (k, caps, dmode), log


def _finish(
    a, what, run_root, lo, rows, total_s, peak, width, extra
) -> int:  # pragma: no cover - live
    import collections

    k, caps, dmode = width
    write_jsonl(lo, rows)
    summary = {
        "tool": f"d3cap.live {what}",
        "expect_db": a.expect_db,
        "questions_file_sha256": sha256_file(Path(a.questions)),
        "n": len(rows),
        "width": {"k": k, "caps": caps, "dispatcher_mode": dmode, "peak_in_flight": peak},
        "outcomes": dict(collections.Counter(r["outcome"] for r in rows)),
        "error_classes": dict(
            collections.Counter(r.get("error_class") for r in rows if r["outcome"] == "error")
        ),
        "timing": timing_summary(rows, total_s, k),
        "rows_sha256": sha256_file(lo),
        **extra,
    }
    (run_root / f"{what}-summary.json").write_text(
        json.dumps(summary, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
    )
    print(
        canonical({"n": summary["n"], "outcomes": summary["outcomes"], "timing": summary["timing"]})
    )
    return 0 if not summary["error_classes"] else 3


def cmd_ask(a: argparse.Namespace) -> int:  # pragma: no cover - live
    from sqlalchemy import text

    from km.common.db import get_engine
    from km.retrieval.ask import run_ask

    run_root, lo, qs, llm, ro, cfg, width, log = _common(a, "ask")
    rw = get_engine(
        "api"
    )  # run_ask persists its trace / answer: the app's own engine, as km-api uses it
    with rw.connect() as conn:
        db = conn.execute(text("SELECT current_database()")).scalar_one()
        conn.rollback()
    if db != a.expect_db:
        raise CaptureRefused(f"current_database() {db!r} != --expect-db {a.expect_db!r}")
    before = _table_counts(ro, a.expect_db)
    id0 = {"rerank": _rerank_stamp(llm), "gateway_models": _gateway_models(llm)}
    log(f"start ask n={len(qs)} k={width[0]} caps={width[1]} dispatcher={width[2]} db={db}")

    def one(q: Mapping[str, Any]) -> dict:
        t = time.perf_counter()
        oc = run_ask(rw, cfg, llm, query=q["question"], user_id="eval")
        return ask_row(q, oc, time.perf_counter() - t)

    rows, total, peak = _drive(qs, width[0], one, log)
    time.sleep(2.0)  # let the backends flush their stat counters (report-only)
    after = _table_counts(ro, a.expect_db)
    id1 = {"rerank": _rerank_stamp(llm), "gateway_models": _gateway_models(llm)}
    extra = {
        "identity_start": id0,
        "identity_end": id1,
        "identity_changed": id0 != id1,
        "writes": _stat_delta(before, after),
        "composer_versions": sorted(
            {r.get("composer_version") for r in rows if r.get("composer_version")}
        ),
        "cited_blocks_total": sum(len(r.get("citations") or []) for r in rows),
        "markdown_chars_total": sum(len(r.get("markdown") or "") for r in rows),
    }
    return _finish(a, "ask", run_root, lo, rows, total, peak, width, extra)


def cmd_pool(a: argparse.Namespace) -> int:  # pragma: no cover - live
    from sqlalchemy import text

    from km.retrieval.ask import point_retrieval
    from km.retrieval.composer import build_blocks

    run_root, lo, qs, llm, ro, cfg, width, log = _common(a, "pool")
    before = _table_counts(ro, a.expect_db)
    id0 = {"rerank": _rerank_stamp(llm), "gateway_models": _gateway_models(llm)}
    log(f"start pool n={len(qs)} k={width[0]} caps={width[1]} dispatcher={width[2]}")

    def one(q: Mapping[str, Any]) -> dict:
        t = time.perf_counter()
        result, warns = point_retrieval(ro, cfg, llm, q["question"])
        wall = time.perf_counter() - t
        ids = [r.chunk_id for r in result.reranked]
        with ro.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            assert_read_only(conn, a.expect_db)
            blocks = (
                {str(b.chunk_id): block_record(b) for b in build_blocks(conn, ids)} if ids else {}
            )
            conn.rollback()
        return pool_row(q, result, blocks, warns, wall)

    rows, total, peak = _drive(qs, width[0], one, log)
    time.sleep(2.0)
    after = _table_counts(ro, a.expect_db)
    id1 = {"rerank": _rerank_stamp(llm), "gateway_models": _gateway_models(llm)}
    ok = [r for r in rows if r["outcome"] != "error"]
    extra = {
        "identity_start": id0,
        "identity_end": id1,
        "identity_changed": id0 != id1,
        "writes": _stat_delta(before, after),
        "qualifying": sum(1 for r in ok if r.get("qualifies")),
        "pool_n_total": sum(r.get("pool_n", 0) for r in ok),
        "pool_n_per_question": sorted(r.get("pool_n", 0) for r in ok),
        "above_tau_n_per_question": sorted(r.get("above_tau_n", 0) for r in ok),
        "taus": sorted({r.get("tau") for r in ok if r.get("tau") is not None}),
        "pool_blocks_missing": sum(r.get("pool_blocks_missing", 0) for r in ok),
        "pool_text_chars_total": sum(
            len((p.get("block") or {}).get("text") or "") for r in ok for p in r.get("pool", [])
        ),
    }
    return _finish(a, "pool", run_root, lo, rows, total, peak, width, extra)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - live
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("probe", "ask", "pool"):
        p = sub.add_parser(name)
        p.add_argument("--run-root", required=True)
        p.add_argument("--expect-db", required=True)
        if name != "probe":
            p.add_argument(
                "--questions", required=True, help="JSONL with qid / question / language"
            )
            p.add_argument(
                "--n", type=int, default=None, help="the first n by the seeded order (a canary)"
            )
            p.add_argument("--languages", default=None, help="comma list of pack languages to keep")
            p.add_argument(
                "--k", type=int, default=None, help="lower the width below the per-engine cap"
            )
    a = ap.parse_args(argv)
    try:
        return {"probe": cmd_probe, "ask": cmd_ask, "pool": cmd_pool}[a.cmd](a)
    except CaptureRefused as exc:
        print(f"d3cap.live: REFUSED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
