"""Session 114 lane L-KQ row KQ-3 — the KQ capture's own guards and LABEL-FREE lines (PREREG-kq §7 / §8). km READ ONLY; no model.

``preflight``        REFUSES (exit 2) when the live substrate differs from the draw's (plan review r1 NIT 5): the draw
                     manifest's ``substrate_fingerprint`` {documents_eligible, eligible_chunks} vs a fresh
                     oi341_subject_draw.substrate_fingerprint, and when the shipped keyword plan is not R-114-7's
                     (the arm under test is the shipped translated leg). Run before the rehearsal and the capture.
``keyword-line``     the per-question KEYWORD LINE (PREREG-kq §7, report-only; review MINOR 2): every frozen LLMKX term (each
                     keyword and each translation) ALONE through the leg's statement (keyword_llm.run_tiered_guarded, the
                     production timeout), top 5: is the seed chunk in it; the critical term's own top 5 (ORACLE) beside it;
                     and two OWNER-SCREEN flags: ``critical_term_among_keywords`` (the code-held term's english lexeme
                     phrase inside some untranslated keyword's english tsvector — lexeme level, OI-487-safe: a code-held
                     source string against the LLM's output, never an identity key or a scored match) and
                     ``some_keyword_alone_surfaces_seed``. Committed output is text-free; the owner screen (question,
                     keywords + translations, flags) is written ONLY to a local-only file.
``random-coverage``  (c) of G2 (PREREG-kq §8), LABEL-FREE, before labels: per P1 question, whether the drawn KWRand tokens
                     cover the critical term (every lexeme of the term's english phrase is among the drawn tokens' english
                     lexemes).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import threading
import time
from collections import Counter
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from kq_authoring import PRIORITY, phrase_match  # noqa: E402

FINGERPRINT_KEYS = ("documents_eligible", "eligible_chunks")
LINE_WORKERS = 4


def fingerprint_refusal(drawn: Mapping[str, Any], live: Mapping[str, Any]) -> str | None:
    diff = {k: (drawn.get(k), live.get(k)) for k in FINGERPRINT_KEYS if drawn.get(k) != live.get(k)}
    return f"substrate differs from the draw's (drawn, live): {diff}" if diff else None


def covers(term_lexemes: list[str], token_lexemes: set[str]) -> bool:
    """Every lexeme of the critical term's english phrase is among the drawn tokens' lexemes (a bag test)."""
    return bool(term_lexemes) and all(lx in token_lexemes for lx in term_lexemes)


def _jl(p: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def _engine() -> Any:
    from sqlalchemy import create_engine

    dsn = os.environ["KM_DATABASE_URL"]
    return create_engine(
        dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    )


def _ro(conn: Any, expect_db: str) -> None:
    from sqlalchemy import text

    conn.execute(text("SET TRANSACTION READ ONLY"))
    conn.execute(text("SET LOCAL statement_timeout = '60s'"))
    db = conn.execute(
        text("SELECT current_database(), current_setting('transaction_read_only')")
    ).one()
    if tuple(db) != (expect_db, "on"):
        raise SystemExit(f"REFUSED: database {tuple(db)} is not ({expect_db!r}, read only)")


def _positions(conn: Any, s: str) -> dict[str, set[int]]:
    from sqlalchemy import text

    from km.retrieval.keyword_llm import HAN_CLASS

    rows = conn.execute(
        text(
            "SELECT lexeme, positions FROM unnest(to_tsvector('english', CASE WHEN :q ~ '"
            + HAN_CLASS
            + "' THEN km.han_bigrams(:q) ELSE :q END))"
        ),
        {"q": s},
    ).all()
    return {str(r.lexeme): {int(p) for p in (r.positions or [])} for r in rows}


def cmd_preflight(a: argparse.Namespace) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import oi341_subject_draw as base
    from kq_kwterms import shipped_refusal

    from km.common.config import load_config
    from km.retrieval.keyword_langs import resolve_keyword_plan

    drawn = json.loads(a.draw_manifest.read_text())["substrate_fingerprint"]
    live = base.substrate_fingerprint(_engine())
    out = {
        "drawn": {k: drawn.get(k) for k in FINGERPRINT_KEYS},
        "live": {k: live.get(k) for k in FINGERPRINT_KEYS},
        "km_toml": os.environ.get("KM_TOML"),
    }
    ref = fingerprint_refusal(drawn, live) or shipped_refusal(
        resolve_keyword_plan(load_config().toml)
    )
    out["refusal"] = ref
    a.report.write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")
    print(json.dumps(out))
    return 2 if ref else 0


def cmd_keyword_line(a: argparse.Namespace) -> int:
    from km.common.config import load_config
    from km.retrieval.keyword_langs import resolve_keyword_plan
    from km.retrieval.keyword_llm import Term, run_tiered_guarded, term_structure

    if "local-only" not in a.screen.parts:
        raise SystemExit("REFUSED: --screen carries question text — it must lie under local-only/")
    timeout = resolve_keyword_plan(load_config().toml).llm_statement_timeout_ms
    queries = {q["qid"]: q for q in _jl(a.queries)}
    kw = {r["qid"]: r for r in _jl(a.kwterms)}
    orc = {r["qid"]: r for r in _jl(a.oracle)}
    qids = [q for q in queries if q in kw and q in orc]
    eng = _engine()
    lock, infl = threading.Lock(), {"now": 0, "peak": 0}

    def one(qid: str) -> tuple[dict[str, Any], dict[str, Any]]:
        with lock:
            infl["now"] += 1
            infl["peak"] = max(infl["peak"], infl["now"])
        try:
            with eng.connect() as conn:
                _ro(conn, a.expect_db)
                seed = str(orc[qid]["seed_chunk_id"])
                crit = orc[qid]["terms"][0]["surface"]
                cstruct = term_structure(conn, Term(0, "english", crit))
                per = []
                for t in kw[qid]["llmkx"]:
                    res, fail = run_tiered_guarded(
                        conn,
                        [Term(0, str(t["form"]), str(t["surface"]), t.get("target"))],
                        5,
                        timeout,
                    )
                    top = [str(r["chunk_id"]) for r in res.rows] if res is not None else []
                    per.append({"concept": t["concept"], "target": t.get("target"),
                                "seed_in_top5": seed in top if res is not None else None,
                                "fallback": fail})  # fmt: skip
                ores, ofail = run_tiered_guarded(conn, [Term(0, "english", crit)], 5, timeout)
                otop = [str(r["chunk_id"]) for r in ores.rows] if ores is not None else []
                among = any(
                    phrase_match(cstruct, _positions(conn, str(t["surface"])))
                    for t in kw[qid]["llmkx"]
                    if t.get("target") is None
                )
                conn.rollback()
        finally:
            with lock:
                infl["now"] -= 1
        line = {
            "qid": qid,
            "pair": queries[qid]["pair"],
            "class": PRIORITY.get(queries[qid]["pair"]),
            "n_keywords": sum(1 for t in kw[qid]["llmkx"] if t.get("target") is None),
            "n_terms": len(kw[qid]["llmkx"]),
            "per_term": per,
            "oracle_seed_in_top5": seed in otop if ores is not None else None,
            "oracle_fallback": ofail,
            "critical_term_among_keywords": among,
            "some_keyword_alone_surfaces_seed": any(p["seed_in_top5"] for p in per),
            "keyword_flags": kw[qid].get("flags", []),
        }
        screen = {
            "qid": qid,
            "pair": queries[qid]["pair"],
            "question": queries[qid]["query"],
            "critical_term": crit,
            "keywords": [t["surface"] for t in kw[qid]["llmkx"] if t.get("target") is None],
            "translations": [
                f"{t['target']}:{t['surface']}"
                for t in kw[qid]["llmkx"]
                if t.get("target") is not None
            ],
            "critical_term_among_keywords": among,
            "some_keyword_alone_surfaces_seed": line["some_keyword_alone_surfaces_seed"],
            "oracle_seed_in_top5": line["oracle_seed_in_top5"],
        }
        return line, screen

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=LINE_WORKERS) as ex:
        got = list(ex.map(one, qids))
    lines = [g[0] for g in got]
    a.out.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in lines))
    a.screen.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(json.dumps(g[1], ensure_ascii=False, sort_keys=True) + "\n" for g in got)
    a.screen.write_text(body, encoding="utf-8")
    fb = Counter(p["fallback"] for r in lines for p in r["per_term"] if p["fallback"])
    summary = {
        "questions": len(lines),
        "workers": LINE_WORKERS,
        "peak_in_flight": infl["peak"],
        "wall_s": round(time.time() - t0, 1),
        "statement_timeout_ms": timeout,
        "critical_term_among_keywords": dict(
            Counter(str(r["critical_term_among_keywords"]) for r in lines)
        ),
        "some_keyword_alone_surfaces_seed": dict(
            Counter(str(r["some_keyword_alone_surfaces_seed"]) for r in lines)
        ),
        "oracle_seed_in_top5": dict(Counter(str(r["oracle_seed_in_top5"]) for r in lines)),
        "term_fallbacks": dict(fb),
        "by_class": {
            c: {
                "n": sum(1 for r in lines if r["class"] == c),
                "critical_term_among_keywords": sum(
                    1 for r in lines if r["class"] == c and r["critical_term_among_keywords"]
                ),
            }
            for c in ("P1", "P2", "P3")
        },
        "screen_local_only_sha256": hashlib.sha256(body.encode()).hexdigest(),
    }
    a.report.write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    print(json.dumps(summary))
    return 0


def cmd_random_coverage(a: argparse.Namespace) -> int:
    from km.retrieval.keyword_llm import Term, term_structure

    queries = {q["qid"]: q for q in _jl(a.queries)}
    kw = {r["qid"]: r for r in _jl(a.kwterms)}
    orc = {r["qid"]: r for r in _jl(a.oracle)}
    rows = []
    with _engine().connect() as conn:
        _ro(conn, a.expect_db)
        for qid, q in queries.items():
            if qid not in kw or qid not in orc:
                continue
            lex = [
                lx
                for lx, _o in term_structure(
                    conn, Term(0, "english", orc[qid]["terms"][0]["surface"])
                )
            ]
            toks: set[str] = set()
            for t in kw[qid]["kwrand"]:
                toks |= set(_positions(conn, str(t["surface"])))
            rows.append(
                {
                    "qid": qid,
                    "pair": q["pair"],
                    "class": PRIORITY.get(q["pair"]),
                    "covers": covers(lex, toks),
                }
            )
        conn.rollback()
    by = {
        c: {
            "n": sum(1 for r in rows if r["class"] == c),
            "covers": sum(1 for r in rows if r["class"] == c and r["covers"]),
        }
        for c in ("P1", "P2", "P3")
    }
    out = {"rows": rows, "by_class": by}
    a.report.write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")
    print(json.dumps(by))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("preflight")
    p.add_argument("--draw-manifest", type=Path, required=True)
    p.add_argument("--report", type=Path, required=True)
    for name in ("keyword-line", "random-coverage"):
        s = sub.add_parser(name)
        s.add_argument("--queries", type=Path, required=True)
        s.add_argument("--kwterms", type=Path, required=True)
        s.add_argument("--oracle", type=Path, required=True)
        s.add_argument("--report", type=Path, required=True)
        s.add_argument("--expect-db", default="km")
        if name == "keyword-line":
            s.add_argument(
                "--out", type=Path, required=True, help="text-free per-question line (committed)"
            )
            s.add_argument("--screen", type=Path, required=True, help="owner screen (local-only)")
    a = ap.parse_args(argv)
    return {
        "preflight": cmd_preflight,
        "keyword-line": cmd_keyword_line,
        "random-coverage": cmd_random_coverage,
    }[a.cmd](a)


if __name__ == "__main__":
    raise SystemExit(main())
