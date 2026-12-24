"""Session 114 lane L-KQ row KQ-3 (i) — the FROZEN keyword inputs of the KQ capture (PREREG-kq §4).

Per question, in the SHIPPED configuration (R-114-7: keyword_mode llm_terms, keyword_llm_translate true, keyword_languages
en/ru/zh/es — REFUSED if the shipped plan says otherwise, because the arm under test is the shipped leg):
  1. ``keyword_llm.draw_keywords`` with the shipped plan: ONE keyword call (keywords-v2) + ONE translation call
     (keywords-translate-v1), the production role resolution, payloads, token caps and parsers -> ``llmk`` (the keywords
     in their search form) and ``llmkx`` (+ their translations as the same concept);
  2. ``kwrand``: 3 seeded random content tokens of the question in the question's own form (lane L-KW's
     ``llmk_sql.content_tokens`` / ``question_form``, km READ ONLY) — the untranslated random control (report-only);
  3. ``kwrandx``: those tokens + ONE translation call with the SAME translate prompt / payload / parser (L-EN p07's shape) ->
     the translated random control KWRandX@5.
Every call: temperature 0, enable_thinking false (thinking_kwargs), cache busted (the asserted ``_NoCacheLLM`` + extra_body
no-cache, OI-57). Fan-out k = resolve_fanout_width over the generate alias; the peak in-flight is logged (OI-390). No embed,
no km write. Outputs (local-only, question-derived text): kwterms.jsonl {qid, qlang, llmk, llmkx, kwrand, flags} (rp_arms_kw's
input) and kwrandx.jsonl {qid, qlang, kwrandx, flags} (rp_arms_en's input); the committed ``--report`` carries counts,
fan-out, prompt stamps and sha256s. A frozen temperature-0 draw is ONE draw (OI-69) — frozen on purpose.
Usage: PYTHONPATH=$PWD/src python eval/tools/kq_kwterms.py --queries Q.jsonl --out-dir DIR/local-only --report R.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "eval" / "reports" / "session-113" / "lanes" / "kw" / "probes"))

PINNED = ("en", "ru", "zh", "es")
KWRAND_N = 3


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def skipped_kwrandx(meta: dict, tokens: list[dict[str, Any]]) -> dict[str, Any]:
    """``--skip-kwrandx`` (session 130 lane CSBUILD; codesplit Row 3-4d pays 2 calls per question): the random control's
    translation call is NOT made — the row keeps the untranslated tokens and says so."""
    return {
        "qid": meta["qid"],
        "qlang": meta["qlang"],
        "kwrandx": [dict(t, target=None) for t in tokens],
        "flags": ["kwrandx_translation_skipped"],
    }


def kwrand_sample(qid: str, tokens: list[str], n: int = KWRAND_N) -> list[str]:
    """L-KW's seeded sample (``kwrand|<qid>``) — identical to lane L-EN's p02."""
    rng = random.Random(int(hashlib.sha256(f"kwrand|{qid}".encode()).hexdigest()[:16], 16))
    return rng.sample(tokens, min(n, len(tokens)))


def shipped_refusal(plan: Any) -> str | None:
    """The arm under test is the SHIPPED translated leg (R-114-7): refuse any other shipped plan."""
    if plan.mode != "llm_terms" or not plan.llm_translate or tuple(plan.enabled) != PINNED:
        return (
            f"the shipped keyword plan is not R-114-7's (mode {plan.mode}, translate {plan.llm_translate}, "
            f"enabled {tuple(plan.enabled)})"
        )
    return None


def terms_rows(terms: list[Any]) -> list[dict[str, Any]]:
    return [
        {"concept": t.concept, "form": t.form, "surface": t.surface, "target": t.target}
        for t in terms
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--queries", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--report", type=Path, required=True)
    ap.add_argument("--qids", default="", help="comma list (empty = all)")
    ap.add_argument("--budget-s", type=float, default=120.0)
    ap.add_argument("--expect-db", default="km")
    ap.add_argument(
        "--skip-kwrandx",
        action="store_true",
        help="do NOT make the random control's translation call (2 calls per question instead of 3)",
    )
    a = ap.parse_args(argv)
    if "local-only" not in a.out_dir.parts:
        print(
            "REFUSED: --out-dir carries question text — it must lie under local-only/",
            file=sys.stderr,
        )
        return 2

    import importlib

    llmk_sql = importlib.import_module(
        "llmk_sql"
    )  # L-KW's s113 probe module (sys.path above), not a package
    content_tokens, question_form = llmk_sql.content_tokens, llmk_sql.question_form
    from sqlalchemy import create_engine, text

    from km.common.config import generate_model, load_config
    from km.common.llm import LLMClient, thinking_kwargs
    from km.evalx.adapters_live_claims import _NoCacheLLM
    from km.evalx.adapters_live_retrieval import resolve_fanout_width
    from km.retrieval import keyword_llm as K
    from km.retrieval.keyword_langs import resolve_keyword_plan
    from km.retrieval.qlang import detect_query_language, normalize_query

    toml = load_config().toml
    plan = resolve_keyword_plan(toml)
    ref = shipped_refusal(plan)
    if ref:
        print(f"REFUSED: {ref}", file=sys.stderr)
        return 2
    alias = generate_model(toml)
    llm = _NoCacheLLM(LLMClient())
    assert type(llm).__name__ == "_NoCacheLLM"
    k, caps, mode = resolve_fanout_width([alias], dict(toml), None)
    want = {q for q in a.qids.split(",") if q}
    queries = [
        json.loads(x) for x in a.queries.read_text(encoding="utf-8").splitlines() if x.strip()
    ]
    if want:
        queries = [q for q in queries if q["qid"] in want]
    lock, infl = threading.Lock(), {"now": 0, "peak": 0, "calls": 0}
    print(
        f"kq_kwterms: {len(queries)} questions, fanout k={k} caps={caps} mode={mode}",
        file=sys.stderr,
        flush=True,
    )

    def tracked(fn: Any, *args: Any) -> Any:
        with lock:
            infl["now"] += 1
            infl["peak"] = max(infl["peak"], infl["now"])
        try:
            return fn(*args)
        finally:
            with lock:
                infl["now"] -= 1

    def draw(q: dict) -> tuple[dict, Any]:
        nq, qlang = normalize_query(q["query"]), detect_query_language(q["query"])
        d = tracked(K.draw_keywords, llm, toml, nq, qlang, plan, a.budget_s)
        return {"qid": q["qid"], "nq": nq, "qlang": qlang}, d

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=k) as ex:
        got = list(ex.map(draw, queries))
    # KWRand tokens (km READ ONLY)
    dsn = os.environ["KM_DATABASE_URL"]
    eng = create_engine(
        dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    )
    kwrand: dict[str, list[dict[str, Any]]] = {}
    with eng.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        db = conn.execute(
            text("SELECT current_database(), current_setting('transaction_read_only')")
        ).one()
        if tuple(db) != (a.expect_db, "on"):
            print(
                f"REFUSED: database {tuple(db)} is not ({a.expect_db!r}, read only)",
                file=sys.stderr,
            )
            return 2
        for meta, _d in got:
            form = question_form(meta["qlang"], meta["nq"])
            toks = content_tokens(conn, meta["nq"], form)
            kwrand[meta["qid"]] = [
                {"concept": i, "form": form, "surface": t}
                for i, t in enumerate(kwrand_sample(meta["qid"], toks))
            ]
        conn.rollback()
    tp = K._resolve(toml, K.ROLE_TRANSLATE)

    def translate_random(meta: dict) -> dict:
        words = [str(t["surface"]) for t in kwrand[meta["qid"]]]
        targets = K.translation_targets(plan.enabled, meta["nq"], meta["qlang"])
        out = {"qid": meta["qid"], "qlang": meta["qlang"], "kwrandx": [dict(t, target=None) for t in kwrand[meta["qid"]]],
               "flags": []}  # fmt: skip
        if not words or not targets:
            out["flags"].append("no_translation_targets" if words else "no_kwrand_words")
            return out
        payload = {"source_language": meta["qlang"], "targets": list(targets), "keywords": words}
        try:
            with lock:
                infl["now"] += 1
                infl["peak"] = max(infl["peak"], infl["now"])
            try:
                reply = llm.generate(
                    [
                        {"role": "system", "content": tp.text},
                        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                    ],
                    model=alias,
                    max_tokens=K.TRANSLATE_MAX_TOKENS,
                    temperature=0.0,
                    extra_body={"cache": {"no-cache": True}, **thinking_kwargs(False)},
                    max_retry_tokens=K.TRANSLATE_MAX_TOKENS,
                )
            finally:
                with lock:
                    infl["now"] -= 1
        except Exception as exc:  # noqa: BLE001 - recorded; the untranslated words stay
            out["flags"].append(f"translate_failure:{type(exc).__name__}")
            return out
        tr = K.parse_translations(str(reply), words, targets)
        if tr is None:
            out["flags"].append("translate_failure:Unparseable")
            return out
        for i, by_target in sorted(tr.items()):
            for t, surface in sorted(by_target.items()):
                out["kwrandx"].append(
                    {"concept": i, "form": K.term_form(surface, t), "surface": surface, "target": t}
                )
        missing = len(words) * len(targets) - sum(len(v) for v in tr.values())
        if missing:
            out["flags"].append(f"translations_missing:{missing}")
        return out

    if a.skip_kwrandx:
        rx = [skipped_kwrandx(m, kwrand[m["qid"]]) for m, _d in got]
    else:
        with ThreadPoolExecutor(max_workers=k) as ex:
            rx = list(ex.map(translate_random, [m for m, _d in got]))
    wall = round(time.time() - t0, 1)
    kw_rows, per_q = [], []
    for meta, d in got:
        flags = []
        if d.failure:
            flags.append(f"draw_failure:{d.failure}")
        if d.translate_failure:
            flags.append(f"translate_failure:{d.translate_failure}")
        if d.wall_ms > plan.llm_budget_ms:
            flags.append(f"over_shipped_budget_ms:{int(d.wall_ms)}")
        llmk = terms_rows(K.build_terms(d.keywords, meta["qlang"]))
        llmkx = terms_rows(K.build_terms(d.keywords, meta["qlang"], d.translations))
        kw_rows.append({"qid": meta["qid"], "qlang": meta["qlang"], "llmk": llmk, "llmkx": llmkx,
                        "kwrand": kwrand[meta["qid"]], "flags": flags})  # fmt: skip
        per_q.append({"qid": meta["qid"], "qlang": meta["qlang"], "n_llmk": len(llmk), "n_llmkx": len(llmkx),
                      "targets": list(d.targets), "wall_ms": round(d.wall_ms, 1), "flags": flags})  # fmt: skip
    a.out_dir.mkdir(parents=True, exist_ok=True)
    out_kw, out_rx = a.out_dir / "kwterms.jsonl", a.out_dir / "kwrandx.jsonl"
    for p, rows in ((out_kw, kw_rows), (out_rx, rx)):
        p.write_text(
            "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows),
            encoding="utf-8",
        )
    stamps = sorted({json.dumps({k2: v for k2, v in (d.prompt or {}).items() if k2 != "read_utc"}, sort_keys=True)
                     for _m, d in got if d.prompt})  # fmt: skip
    tstamps = sorted({json.dumps({k2: v for k2, v in (d.translate_prompt or {}).items() if k2 != "read_utc"},
                                 sort_keys=True) for _m, d in got if d.translate_prompt})  # fmt: skip
    report = {
        "alias": alias,
        "shipped_plan": {
            "mode": plan.mode,
            "llm_top_k": plan.llm_top_k,
            "llm_translate": plan.llm_translate,
            "enabled": list(plan.enabled),
            "llm_budget_ms": plan.llm_budget_ms,
        },  # fmt: skip
        "fanout": {"k": k, "caps": caps, "dispatcher_mode": mode, "peak_in_flight": infl["peak"]},
        "cache_busting": "_NoCacheLLM asserted + extra_body cache no-cache",
        "enable_thinking": False,
        "questions": len(kw_rows),
        "wall_s": wall,
        "llmk_flagged": sum(1 for r in kw_rows if r["flags"]),
        "kwrandx_translation_skipped": bool(a.skip_kwrandx),
        "kwrandx_flagged": sum(1 for r in rx if r["flags"]),
        "kwrandx_flags": sorted({f for r in rx for f in r["flags"]}),
        "per_question": per_q,
        "prompt_stamps": stamps,
        "translate_prompt_stamps": tstamps,
        "kwrandx_translate_prompt_stamp": {
            k2: v for k2, v in tp.as_stamp().items() if k2 != "read_utc"
        },
        "inputs_sha256": {"queries": _sha(a.queries)},
        "local_only_sha256": {out_kw.name: _sha(out_kw), out_rx.name: _sha(out_rx)},
    }
    a.report.parent.mkdir(parents=True, exist_ok=True)
    a.report.write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"questions": len(kw_rows), "wall_s": wall, "peak": infl["peak"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
