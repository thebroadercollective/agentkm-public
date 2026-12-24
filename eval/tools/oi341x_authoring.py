"""OI-502 / PREREG-oi341x (DRAFT) — the TWO-STEP authoring's committed, model-free checks and joins.

PK PLAN rev 3 row 2. The Fable authoring agents are dispatched by the CONTROLLER (texts:
``eval/reports/session-111/lanes/pk/dispatch/D-NEED.txt`` and ``D-QUESTION-<L>.txt``); this module is
what runs on their outputs, with NO model and NO database:

``check-needs``  Step A's records against the seeds they were written from. Every rule is a
                 SOURCE-verbatim check (legal under OI-487 — never an LLM reproduction key):
                 ``answer_quote`` must be an EXACT substring of the seed text; ``subject_gloss`` and
                 ``property_asked`` may not contain a run of :data:`MAX_COPIED_RUN` consecutive words
                 of the seed (case-folded ``\\w+`` words); fields and enums present; one record (or
                 one refusal) per need unit.
``merge``        Step B's per-language question files + the draw's query index -> the pack's
                 ``queries.jsonl``. The join is on ``(need_id, language)`` -> the qid the DRAW minted
                 (never on text). Length rules: 4-15 words (zh 6-30 characters). A need unit with a
                 missing question is dropped WHOLE (a paired seed must keep both questions — the R2
                 gap is read on the pair) and listed.
``echo``         The ECHO statistic (report-only; PK row 2 (b)-(d)): the share of a question's tokens
                 that occur in its seed text, computed ONLY for same-script (question, seed) pairs.
                 Tokens: zh = overlapping Han bigrams (:func:`han_bigrams`, a Python port pinned
                 equal to ``km.han_bigrams`` by an integration test); Latin/Cyrillic = case-folded
                 ``\\w+`` minus a pinned per-language stopword list. zh shares are never compared
                 with Latin shares; each is read within its script.

Text-bearing inputs/outputs live under a ``local-only/`` directory; every command prints and writes
COUNTS only to its ``--report`` (committable).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

MAX_COPIED_RUN = 4
ANSWER_TYPES = ("quantity", "name", "date", "procedure", "yes_no", "definition")
NEED_FIELDS = ("need_id", "subject_gloss", "property_asked", "answer_type", "answer_quote")
GLOSS_MAX_WORDS = 12
QUESTION_WORDS = (4, 15)
ZH_QUESTION_CHARS = (6, 30)

#: Han ranges — MUST equal ``km.common.lang.SCRIPT_RANGES[Script.HAN]`` and the ``km.han_bigrams``
#: literals (pinned by tests/unit/evalx/test_oi341x_authoring.py and the integration pin).
HAN_RANGES = ((0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF), (0x20000, 0x2FA1F))
_HAN_CLASS = "".join(f"\\U{lo:08x}-\\U{hi:08x}" for lo, hi in HAN_RANGES)
_RUNS = re.compile(f"([{_HAN_CLASS}]+|[^{_HAN_CLASS}]+)")
_HAN_START = re.compile(f"^[{_HAN_CLASS}]")
_WORD = re.compile(r"\w+")

#: Pinned stopword lists (function words only; committed with the scorer — a changed list is a
#: new instrument). zh has none: Han bigrams carry no function-word class to strip.
STOPWORDS: dict[str, frozenset[str]] = {
    "en": frozenset(
        "a an the of in on at to for from by with and or is are was were be been what which who "
        "whom whose how when where why does do did can could should would will shall may might "
        "it its this that these those as than there their they them i you he she we".split()
    ),
    "es": frozenset(
        "el la los las un una unos unas de del al en con por para y o u es son fue ser que qué "
        "cual cuál cuales cuáles quien quién como cómo cuando cuándo donde dónde se su sus lo le "
        "les a ante hay este esta estos estas ese esa".split()
    ),
    "de": frozenset(
        "der die das den dem des ein eine einen einem einer eines und oder ist sind war waren "
        "sein zu von mit für auf an im in am bei aus wie was wer wann wo warum welche welcher "
        "welches es sie er wir ich man sich nicht".split()
    ),
    "ru": frozenset(
        "и в во на с со по к ко о об от до из за для у не ли же бы как что какой какая какие "
        "каков какова кто где когда почему это этот эта эти то тот та те он она они мы вы я "
        "есть был была были ли а но или".split()
    ),
}


# ---------------------------------------------------------------------------------------------
# tokens
# ---------------------------------------------------------------------------------------------


def han_bigrams(txt: str) -> str:
    """Python port of ``km.han_bigrams`` (migration 0040): maximal Han runs become overlapping
    bigrams (a lone ideograph stays itself), non-Han runs pass verbatim; space-joined."""
    parts: list[str] = []
    for run in _RUNS.findall(txt):
        if _HAN_START.match(run):
            if len(run) == 1:
                parts.append(run)
            else:
                parts += [run[i : i + 2] for i in range(len(run) - 1)]
        else:
            parts.append(run)
    return " ".join(parts)


def has_han(txt: str) -> bool:
    return any(_HAN_START.match(ch) for ch in txt)


def echo_tokens(txt: str, language: str) -> list[str]:
    """zh: the Han bigrams of the Han runs; otherwise case-folded ``\\w+`` minus stopwords."""
    if language == "zh":
        out: list[str] = []
        for run in _RUNS.findall(txt):
            if _HAN_START.match(run):
                out += [run] if len(run) == 1 else [run[i : i + 2] for i in range(len(run) - 1)]
        return out
    stop = STOPWORDS.get(language, frozenset())
    return [w for w in _WORD.findall(txt.casefold()) if w not in stop]


def same_script(question_language: str, seed_text: str) -> bool:
    """The echo is computed only when question and seed share a script (zh <-> Han seed)."""
    return (question_language == "zh") == has_han(seed_text)


def echo_share(question: str, language: str, seed_text: str) -> float | None:
    """Share of the question's tokens that occur in the seed; ``None`` across scripts / no tokens."""
    if not same_script(language, seed_text):
        return None
    q = echo_tokens(question, language)
    if not q:
        return None
    seed = set(echo_tokens(seed_text, language))
    return sum(1 for t in q if t in seed) / len(q)


# ---------------------------------------------------------------------------------------------
# step A — need records
# ---------------------------------------------------------------------------------------------


def copied_run(gloss: str, seed_text: str, n: int = MAX_COPIED_RUN) -> str | None:
    """The first run of ``n`` consecutive gloss words that also occurs consecutively in the seed."""
    g = _WORD.findall(gloss.casefold())
    s = _WORD.findall(seed_text.casefold())
    seed_grams = {tuple(s[i : i + n]) for i in range(len(s) - n + 1)}
    for i in range(len(g) - n + 1):
        if tuple(g[i : i + n]) in seed_grams:
            return " ".join(g[i : i + n])
    return None


def check_need(record: dict[str, Any], seed_text: str) -> list[str]:
    """Violations of one need record (empty = clean)."""
    if record.get("refused"):
        return [] if record.get("reason") else ["refusal without a reason"]
    out = [f"missing {f}" for f in NEED_FIELDS if not record.get(f)]
    if out:
        return out
    if record["answer_type"] not in ANSWER_TYPES:
        out.append(f"answer_type {record['answer_type']!r} not in {ANSWER_TYPES}")
    if record["answer_quote"] not in seed_text:
        out.append("answer_quote is not an exact substring of the seed")
    for field in ("subject_gloss", "property_asked"):
        if len(_WORD.findall(record[field])) > GLOSS_MAX_WORDS:
            out.append(f"{field} longer than {GLOSS_MAX_WORDS} words")
        run = copied_run(record[field], seed_text)
        if run is not None:
            out.append(f"{field} copies a {MAX_COPIED_RUN}-word run of the seed")
    return out


def check_needs(
    needs: list[dict[str, Any]], units: dict[str, dict[str, Any]]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """``(report counts, violations [{need_id, problems}])`` — refuses nothing silently."""
    seen: Counter[str] = Counter(str(n.get("need_id")) for n in needs)
    violations: list[dict[str, Any]] = []
    refusals: Counter[str] = Counter()
    for n in needs:
        nid = str(n.get("need_id"))
        unit = units.get(nid)
        if unit is None:
            violations.append({"need_id": nid, "problems": ["unknown need_id"]})
            continue
        if n.get("refused"):
            refusals[str(n.get("reason"))] += 1
        problems = check_need(n, unit.get("text") or "")
        if problems:
            violations.append({"need_id": nid, "problems": problems})
    dupes = sorted(k for k, v in seen.items() if v > 1)
    missing = sorted(set(units) - set(seen))
    report = {
        "need_units": len(units),
        "records": len(needs),
        "refusals_by_reason": dict(sorted(refusals.items())),
        "duplicate_need_ids": dupes,
        "missing_need_ids": missing,
        "violations": len(violations),
        "violations_by_problem": dict(
            sorted(Counter(p for v in violations for p in v["problems"]).items())
        ),
    }
    return report, violations


# ---------------------------------------------------------------------------------------------
# step B — merge
# ---------------------------------------------------------------------------------------------


def question_length_ok(query: str, language: str) -> bool:
    if language == "zh":
        n = len(re.sub(r"\s+", "", query))
        return ZH_QUESTION_CHARS[0] <= n <= ZH_QUESTION_CHARS[1]
    n = len(_WORD.findall(query))
    return QUESTION_WORDS[0] <= n <= QUESTION_WORDS[1]


def merge(
    index: list[dict[str, Any]],
    questions: list[dict[str, Any]],
    refused_needs: set[str],
) -> tuple[list[dict[str, Any]], dict[str, list[str]], dict[str, Any]]:
    """``(queries, need groups, report)``: join on ``(need_id, language)`` -> the draw's qid."""
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    dup: list[str] = []
    for q in questions:
        key = (str(q["need_id"]), str(q["language"]))
        if key in by_key:
            dup.append(f"{key[0]}/{key[1]}")
        by_key[key] = q
    per_unit: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in index:
        per_unit[str(row["need_id"])].append(row)
    queries: list[dict[str, Any]] = []
    groups: dict[str, list[str]] = {}
    dropped: Counter[str] = Counter()
    for need_id, rows in sorted(per_unit.items()):
        if need_id in refused_needs:
            dropped["need_refused"] += 1
            continue
        got = [(r, by_key.get((need_id, str(r["query_language"])))) for r in rows]
        if any(q is None for _, q in got):
            dropped["question_missing"] += 1
            continue
        if not all(question_length_ok(str(q["query"]), str(r["query_language"])) for r, q in got):  # type: ignore[index]
            dropped["question_length"] += 1
            continue
        for r, q in got:
            assert q is not None
            queries.append(
                {
                    "qid": r["qid"],
                    "query": q["query"],
                    "language": r["query_language"],
                    "pair": r["pair"],
                    "need_id": need_id,
                    "seed_chunk_id": r["chunk_id"],
                    "stratum": r["stratum"],
                    "cell": {"source_type": r.get("source_type"), "language": r["doc_language"]},
                }
            )
        if len(rows) > 1:
            groups[need_id] = [str(r["qid"]) for r in rows]
    report = {
        "need_units_in_index": len(per_unit),
        "queries_written": len(queries),
        "need_units_dropped": dict(sorted(dropped.items())),
        "duplicate_questions": dup,
        "paired_need_units": len(groups),
        "queries_by_pair": dict(sorted(Counter(q["pair"] for q in queries).items())),
    }
    return queries, groups, report


# ---------------------------------------------------------------------------------------------
# echo
# ---------------------------------------------------------------------------------------------


def question_shard(
    needs: list[dict[str, Any]], units: dict[str, dict[str, Any]], language: str
) -> list[dict[str, Any]]:
    """Step B's input for ONE question language: the need records of every unit that needs a
    question in ``language`` — the gloss fields ONLY (a question lane never sees the seed)."""
    out: list[dict[str, Any]] = []
    for n in needs:
        unit = units.get(str(n.get("need_id")))
        if n.get("refused") or unit is None or language not in unit.get("question_languages", []):
            continue
        out.append({k: n[k] for k in ("need_id", "subject_gloss", "property_asked", "answer_type")})
    return out


def echo_report(
    queries: list[dict[str, Any]], seed_text_by_chunk: dict[str, str]
) -> dict[str, Any]:
    """Per (stratum, question language): n, n same-script, mean echo share (report-only)."""
    cells: dict[tuple[str, str], list[float]] = defaultdict(list)
    counts: Counter[tuple[str, str]] = Counter()
    for q in queries:
        key = (str(q.get("stratum")), str(q["language"]))
        counts[key] += 1
        share = echo_share(
            str(q["query"]), str(q["language"]), seed_text_by_chunk.get(str(q["seed_chunk_id"]), "")
        )
        if share is not None:
            cells[key].append(share)
    return {
        "rule": (
            "share of the question's tokens present in its seed; same-script pairs only; zh = Han "
            "bigrams, Latin/Cyrillic = casefolded \\w+ minus the pinned stopwords; never compared "
            "across scripts"
        ),
        "stopwords_sha256": hashlib.sha256(
            json.dumps({k: sorted(v) for k, v in STOPWORDS.items()}, sort_keys=True).encode()
        ).hexdigest(),
        "cells": [
            {
                "stratum": s,
                "question_language": lang,
                "questions": counts[(s, lang)],
                "same_script": len(cells[(s, lang)]),
                "mean_echo_share": (
                    round(sum(cells[(s, lang)]) / len(cells[(s, lang)]), 4)
                    if cells[(s, lang)]
                    else None
                ),
            }
            for s, lang in sorted(counts)
        ],
    }


# ---------------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------------


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").split("\n") if x.strip()]


def _require_local(path: Path) -> None:
    if "local-only" not in path.parts:
        raise SystemExit(f"{path}: text-bearing files live under a local-only/ directory")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("check-needs")
    a.add_argument("--units", type=Path, required=True, help="local-only need-units.jsonl")
    a.add_argument("--needs", type=Path, nargs="+", required=True, help="D-NEED lane outputs")
    a.add_argument("--only-need-ids", type=Path, help="JSON list: restrict (the pilot)")
    a.add_argument("--report", type=Path, required=True)
    b = sub.add_parser("merge")
    b.add_argument("--index", type=Path, required=True, help="draw query-index.jsonl")
    b.add_argument("--needs", type=Path, nargs="+", required=True)
    b.add_argument("--questions", type=Path, nargs="+", required=True)
    b.add_argument("--only-qids", type=Path, help="JSON list: restrict to these qids (the pilot)")
    b.add_argument("--out", type=Path, required=True, help="local-only queries.jsonl")
    b.add_argument("--groups-out", type=Path, required=True, help="need-groups for the fold/pool")
    b.add_argument("--report", type=Path, required=True)
    d = sub.add_parser("question-shard")
    d.add_argument("--units", type=Path, required=True, help="local-only need-units.jsonl")
    d.add_argument("--needs", type=Path, nargs="+", required=True, help="CHECKED need records")
    d.add_argument("--language", required=True, choices=("en", "zh", "es", "de", "ru"))
    d.add_argument("--only-need-ids", type=Path, help="JSON list: restrict (the pilot)")
    d.add_argument("--out", type=Path, required=True, help="local-only shard for D-QUESTION-<L>")
    c = sub.add_parser("echo")
    c.add_argument("--queries", type=Path, required=True)
    c.add_argument("--units", type=Path, required=True, help="local-only need-units.jsonl")
    c.add_argument("--report", type=Path, required=True)
    args = ap.parse_args(argv)

    if args.cmd == "check-needs":
        for p in (args.units, *args.needs):
            _require_local(p)
        units = {str(u["need_id"]): u for u in _jsonl(args.units)}
        if args.only_need_ids:
            keep = set(json.loads(args.only_need_ids.read_text(encoding="utf-8")))
            units = {k: v for k, v in units.items() if k in keep}
        needs = [r for p in args.needs for r in _jsonl(p)]
        report, violations = check_needs(needs, units)
        report["violating_need_ids"] = [v["need_id"] for v in violations]
        args.report.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
        print(json.dumps(report, indent=1))
        return 1 if violations or report["missing_need_ids"] or report["duplicate_need_ids"] else 0
    if args.cmd == "merge":
        for p in (*args.needs, *args.questions, args.out):
            _require_local(p)
        index = _jsonl(args.index)
        if args.only_qids:
            keep = set(json.loads(args.only_qids.read_text(encoding="utf-8")))
            index = [r for r in index if r["qid"] in keep]
        refused = {str(n["need_id"]) for p in args.needs for n in _jsonl(p) if n.get("refused")}
        questions = [q for p in args.questions for q in _jsonl(p)]
        queries, groups, report = merge(index, questions, refused)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        data = "".join(json.dumps(q, ensure_ascii=False) + "\n" for q in queries)
        args.out.write_text(data, encoding="utf-8")
        report["queries_sha256"] = hashlib.sha256(data.encode("utf-8")).hexdigest()
        args.groups_out.write_text(json.dumps(groups, indent=1, sort_keys=True) + "\n")
        args.report.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
        print(json.dumps(report, indent=1))
        return 0
    if args.cmd == "question-shard":
        for p in (args.units, *args.needs, args.out):
            _require_local(p)
        units = {str(u["need_id"]): u for u in _jsonl(args.units)}
        if args.only_need_ids:
            keep = set(json.loads(args.only_need_ids.read_text(encoding="utf-8")))
            units = {k: v for k, v in units.items() if k in keep}
        rows = question_shard([r for p in args.needs for r in _jsonl(p)], units, args.language)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
        )
        print(json.dumps({"language": args.language, "records": len(rows)}))
        return 0
    _require_local(args.queries)
    _require_local(args.units)
    seed_text = {str(u["seed_chunk_id"]): str(u.get("text") or "") for u in _jsonl(args.units)}
    report = echo_report(_jsonl(args.queries), seed_text)
    args.report.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
