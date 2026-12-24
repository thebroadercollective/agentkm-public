"""Session 114 lane L-KQ row KQ-2 — the KEYWORD-NEED set's two-step authoring checks and joins (PREREG-kq §3).

Model-free. The Fable authoring agents are dispatched by the CONTROLLER (texts under
eval/reports/session-114/lanes/kq/dispatch/); this module runs on their outputs:

``check-needs``     D-NEED-KQ's records against kq_draw's need units (local-only): oi341x_authoring.check_need (fields,
                    answer_type enum, ``answer_quote`` an EXACT seed substring, no 4-word seed run in the glosses — the
                    critical term's own words EXEMPT) + ``critical_term_index`` an int in range of the unit's numbered
                    candidates. The TERM is then attached BY CODE from the index — no LLM ever retypes it (OI-487).
``question-shard``  per question language: the gloss fields + the code-held ``critical_term``; never the seed or the quote.
``check-questions`` each question must CONTAIN the critical term as the leg would search it: the term's ``english`` lexeme
                    phrase (keyword_llm.term_structure) at the same relative positions inside the question's recount
                    tsvector (to_tsvector('english', <question, Han runs split by km.han_bigrams>)) — km READ ONLY,
                    synthetic-sized reads, current_database asserted. A failing question drops its WHOLE unit (every twin);
                    drops reported by priority class. This compares a question to a CODE-held source string (legal under
                    OI-487), never two LLM outputs.
``merge``           oi341x_authoring.merge on (need_id, language) -> the draw's qids (length rules there) + the ORACLE arm
                    input ``kqoracle`` {qid, terms: [{concept 0, form english, surface <term>}]} (local-only).
Text-bearing outputs must lie under a local-only/ directory; ``--report`` files carry counts / ids only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oi341x_authoring as oa  # noqa: E402

#: PREREG-kq's priority classes (R-114-5/6/8) — the drop report only; the reader takes them from the PREREG block
PRIORITY = {
    "en-ru": "P1",
    "en-zh": "P1",
    "en-en": "P1",
    "en-de": "P2",
    "ru-ru": "P2",
    "zh-zh": "P2",
    "ru-en": "P3",
    "zh-en": "P3",
}
PLACEHOLDER = " "


def _term_of(rec: Mapping[str, Any], unit: Mapping[str, Any]) -> tuple[str | None, str | None]:
    idx = rec.get("critical_term_index")
    cands = list(unit.get("candidates") or [])
    if isinstance(idx, bool) or not isinstance(idx, int) or not 0 <= idx < len(cands):
        return None, f"critical_term_index {idx!r} is not an int in 0..{len(cands) - 1}"
    return str(cands[idx]), None


def check_needs(
    needs: list[dict[str, Any]], units: Mapping[str, Mapping[str, Any]]
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """(report counts, violations [{need_id, problems}], checked records with ``critical_term`` attached by code)."""
    seen = Counter(str(n.get("need_id")) for n in needs)
    violations: list[dict[str, Any]] = []
    checked: list[dict[str, Any]] = []
    refusals: Counter[str] = Counter()
    for n in needs:
        nid = str(n.get("need_id"))
        unit = units.get(nid)
        if unit is None:
            violations.append({"need_id": nid, "problems": ["unknown need_id"]})
            continue
        if n.get("refused"):
            if n.get("reason"):
                refusals[str(n["reason"])] += 1
            else:
                violations.append({"need_id": nid, "problems": ["refusal without a reason"]})
            continue
        term, bad = _term_of(n, unit)
        if bad is not None or term is None:
            violations.append({"need_id": nid, "problems": [str(bad)]})
            continue
        # the critical term's own words are EXEMPT from the 4-word copy rule (the question must name the term)
        masked = {
            **n,
            **{
                f: str(n.get(f, "")).replace(term, PLACEHOLDER)
                for f in ("subject_gloss", "property_asked")
            },
        }
        for f in ("subject_gloss", "property_asked"):
            if n.get(f) and not masked[f].strip():
                masked[f] = "x"  # a gloss that IS the term is not a missing gloss
        problems = oa.check_need(masked, str(unit.get("text") or ""))
        if problems:
            violations.append({"need_id": nid, "problems": problems})
            continue
        checked.append({**n, "critical_term": term})
    report = {
        "need_units": len(units),
        "records": len(needs),
        "checked": len(checked),
        "refusals_by_reason": dict(sorted(refusals.items())),
        "duplicate_need_ids": sorted(k for k, v in seen.items() if v > 1),
        "missing_need_ids": sorted(set(units) - set(seen)),
        "violations": len(violations),
        "violations_by_problem": dict(
            sorted(Counter(p for v in violations for p in v["problems"]).items())
        ),
    }
    return report, violations, checked


def question_shard(
    checked: list[dict[str, Any]], units: Mapping[str, Mapping[str, Any]], language: str
) -> list[dict[str, Any]]:
    """D-QUESTION-<language>'s input: gloss fields + the code-held critical term, never the seed / quote."""
    out = []
    for n in checked:
        unit = units.get(str(n["need_id"]))
        if unit is None or language not in unit.get("question_languages", []):
            continue
        out.append(
            {
                k: n[k]
                for k in (
                    "need_id",
                    "subject_gloss",
                    "property_asked",
                    "answer_type",
                    "critical_term",
                )
            }
        )
    return out


def phrase_match(struct: list[tuple[str, int]], positions: Mapping[str, set[int]]) -> bool:
    """The term's lexemes (with relative offsets) occur at the same relative positions in the question's tsvector."""
    if not struct:
        return False
    return any(
        all((p0 + off) in positions.get(lex, set()) for lex, off in struct)
        for p0 in positions.get(struct[0][0], set())
    )


def db_has_term(conn: Any) -> Callable[[str, str], bool]:
    """The live phrase check on a READ ONLY connection (the caller asserts it) — probe p07's machinery."""
    from sqlalchemy import text

    from km.retrieval.keyword_llm import HAN_CLASS, Term, term_structure

    def has_term(term: str, question: str) -> bool:
        struct = term_structure(conn, Term(0, "english", term))
        rows = conn.execute(
            text(
                "SELECT lexeme, positions FROM unnest(to_tsvector('english', CASE WHEN :q ~ '"
                + HAN_CLASS
                + "' THEN km.han_bigrams(:q) ELSE :q END))"
            ),
            {"q": question},
        ).all()
        pos = {str(r.lexeme): {int(p) for p in (r.positions or [])} for r in rows}
        return phrase_match(struct, pos)

    return has_term


def check_questions(
    questions: list[dict[str, Any]],
    checked: list[dict[str, Any]],
    index: list[dict[str, Any]],
    has_term: Callable[[str, str], bool],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """(the questions of every unit whose EVERY question carries the term, report) — a unit is dropped WHOLE."""
    term = {str(n["need_id"]): str(n["critical_term"]) for n in checked}
    pair_of = {(str(r["need_id"]), str(r["query_language"])): str(r["pair"]) for r in index}
    bad_units: set[str] = set()
    failing: list[tuple[str, str]] = []
    for q in questions:
        nid = str(q["need_id"])
        if nid not in term:
            continue
        if not has_term(term[nid], str(q["query"])):
            bad_units.add(nid)
            failing.append((nid, str(q["language"])))
    kept = [
        q for q in questions if str(q["need_id"]) in term and str(q["need_id"]) not in bad_units
    ]
    dropped_q = [q for q in questions if str(q["need_id"]) in bad_units]
    by_class = Counter(
        PRIORITY.get(pair_of.get((str(q["need_id"]), str(q["language"])), ""), "unclassified")
        for q in dropped_q
    )
    report = {
        "questions_in": len(questions),
        "questions_kept": len(kept),
        "units_dropped": {"term_missing": sorted(bad_units)},
        "failing_questions": len(failing),
        "dropped_questions_by_class": dict(sorted(by_class.items())),
    }
    return kept, report


def merge_kq(
    index: list[dict[str, Any]],
    questions: list[dict[str, Any]],
    checked: list[dict[str, Any]],
    *,
    refused: set[str],
) -> tuple[list[dict[str, Any]], dict[str, list[str]], dict[str, Any], list[dict[str, Any]]]:
    """oi341x_authoring.merge + the kqoracle arm input (the critical term by code, search form english)."""
    queries, groups, report = oa.merge(index, questions, refused)
    term = {str(n["need_id"]): str(n["critical_term"]) for n in checked}
    oracle = [
        {
            "qid": q["qid"],
            "need_id": q["need_id"],
            "seed_chunk_id": q["seed_chunk_id"],
            "terms": [{"concept": 0, "form": "english", "surface": term[str(q["need_id"])]}],
        }
        for q in queries
        if str(q["need_id"]) in term
    ]
    return queries, groups, report, oracle


# ------------------------------------------------------------------------------------------------ CLI


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    oa._require_local(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows),
        encoding="utf-8",
    )


def _report(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("check-needs")
    a.add_argument(
        "--units", type=Path, required=True, help="kq_draw need-units.jsonl (local-only)"
    )
    a.add_argument("--needs", type=Path, nargs="+", required=True)
    a.add_argument("--out", type=Path, required=True, help="checked needs (local-only)")
    a.add_argument("--report", type=Path, required=True)
    b = sub.add_parser("question-shard")
    b.add_argument("--units", type=Path, required=True)
    b.add_argument("--checked", type=Path, required=True)
    b.add_argument("--language", required=True, choices=("en", "ru", "zh"))
    b.add_argument("--out", type=Path, required=True)
    c = sub.add_parser("check-questions")
    c.add_argument("--checked", type=Path, required=True)
    c.add_argument("--index", type=Path, required=True, help="kq_draw query-index.jsonl")
    c.add_argument("--questions", type=Path, nargs="+", required=True)
    c.add_argument("--out", type=Path, required=True, help="kept questions (local-only)")
    c.add_argument("--report", type=Path, required=True)
    c.add_argument("--expect-db", default="km")
    d = sub.add_parser("merge")
    d.add_argument("--index", type=Path, required=True)
    d.add_argument("--checked", type=Path, required=True)
    d.add_argument(
        "--needs", type=Path, nargs="+", required=True, help="raw D-NEED outputs (refusals)"
    )
    d.add_argument("--questions", type=Path, required=True, help="check-questions --out")
    d.add_argument("--out", type=Path, required=True, help="queries.jsonl (local-only)")
    d.add_argument("--oracle-out", type=Path, required=True, help="kqoracle arm input (local-only)")
    d.add_argument("--groups-out", type=Path, required=True)
    d.add_argument("--report", type=Path, required=True)
    args = ap.parse_args(argv)
    if args.cmd == "check-needs":
        units = {str(u["need_id"]): u for u in _jsonl(args.units)}
        needs = [r for p in args.needs for r in _jsonl(p)]
        rep, viol, checked = check_needs(needs, units)
        _write_jsonl(args.out, checked)
        _report(args.report, {**rep, "violations_list": viol})
        print(json.dumps({k: rep[k] for k in ("records", "checked", "violations")}))
        return 0
    if args.cmd == "question-shard":
        units = {str(u["need_id"]): u for u in _jsonl(args.units)}
        rows = question_shard(_jsonl(args.checked), units, args.language)
        _write_jsonl(args.out, rows)
        print(json.dumps({"language": args.language, "rows": len(rows)}))
        return 0
    if args.cmd == "check-questions":
        from sqlalchemy import create_engine, text

        dsn = os.environ["KM_DATABASE_URL"]
        eng = create_engine(
            dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)
        )
        questions = [r for p in args.questions for r in _jsonl(p)]
        with eng.connect() as conn:
            conn.execute(text("BEGIN READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '30s'"))
            db = conn.execute(
                text("SELECT current_database(), current_setting('transaction_read_only')")
            ).one()
            if tuple(db) != (args.expect_db, "on"):
                print(
                    f"REFUSED: database {tuple(db)} is not ({args.expect_db!r}, read only)",
                    file=sys.stderr,
                )
                return 2
            kept, rep = check_questions(
                questions, _jsonl(args.checked), _jsonl(args.index), db_has_term(conn)
            )
            conn.rollback()
        _write_jsonl(args.out, kept)
        _report(args.report, rep)
        print(
            json.dumps({k: rep[k] for k in ("questions_in", "questions_kept", "failing_questions")})
        )
        return 0
    refused = {str(r["need_id"]) for p in args.needs for r in _jsonl(p) if r.get("refused")}
    checked = _jsonl(args.checked)
    refused |= {str(u) for u in {str(r["need_id"]) for r in _jsonl(args.index)}} - {
        str(n["need_id"]) for n in checked
    }  # a unit with no CHECKED need (violation / refusal) is dropped whole
    queries, groups, rep, oracle = merge_kq(
        _jsonl(args.index), _jsonl(args.questions), checked, refused=refused
    )
    _write_jsonl(args.out, queries)
    _write_jsonl(args.oracle_out, oracle)
    _report(args.groups_out, groups)
    _report(args.report, {**rep, "oracle_rows": len(oracle)})
    print(json.dumps({"queries_written": rep["queries_written"], "oracle_rows": len(oracle)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
