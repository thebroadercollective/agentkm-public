"""OI-512 / PREREG-oi341x — the retrieval-label PREPASS between the labelling passes.

The OI-341 labelling shape (docs/plans/session-81/oi341-fable-silver-retrieval-task-plan.md §2.2) names a
machine prepass between pass 1 and pass 2 ("substring assertion") but its only code carrier,
``fable_silver_prepass.py``, validates the E5 FACT schema (entity_surface / attribute / value_raw).
The relevance schema here is ``{label_id, qid, chunk_id, grade, quote, reason}`` (rubric-pass1*.md),
so this module is that prepass for it. Pure: no database, no model, no network.

What it asserts, per lane (every check is on the lane's OWN shard — the text the lane was shown):

``pass1``
    exactly one record per shard line (``MISSING_RECORD`` / ``DUPLICATE_RECORD`` /
    ``UNKNOWN_LABEL``); the record's ``qid``/``chunk_id`` equal the shard line's and its
    ``label_id`` is ``oi341_shards.mint_label_id(qid, chunk_id)`` (``ID_MISMATCH``); ``grade``
    in 0..3 (``BAD_GRADE``); for grade >= 2 a ``quote`` and a ``reason`` (``QUOTE_MISSING`` /
    ``REASON_MISSING``) and the quote a substring of the chunk text (``QUOTE_NOT_SUBSTRING`` — a
    SOURCE-verbatim check, legal under OI-487) by ``oi341_quote_match``: exact, or exact up to
    whitespace CODEPOINTS and run length only (ADVISORY ``QUOTE_WS_CANON``, session 133 lane QWS;
    nothing else is folded). A quote on a grade 0/1 record is ADVISORY (``QUOTE_ON_LOW_GRADE``):
    the fold ignores it.
``pass2``
    one verdict per shard ``label_id`` in the pinned vocabulary (``oi341_gold_fold.VERDICTS``),
    a reason unless ``OK``; additions name a shard line graded 0/1 (``ADDITION_ON_RELEVANT_RECORD``
    — ADVISORY: the fold disputes it as ``addition_would_regrade``, counted), grade 2/3, a verbatim quote and a reason; a second addition for one label is fatal.
``pass3``
    one verdict per addition, same vocabulary.
``census``
    the per-CHUNK-LANGUAGE readings PREREG-oi341x §5 asks for: the canary catch rate by the
    canary's chunk language (the registry row's ``(qid, chunk_id)`` joined to the pool), and the
    random negatives' grade >= 2 rate by chunk language (a NEGATIVE = a pooled candidate whose
    ONLY sources are ``negatives_same_doc`` / ``negatives_corpus``; one an arm also surfaced is
    not a random negative). ⚠ The shard maker plants canaries in proportion to what a shard
    holds — it does NOT stratify them by language — so the per-language catch is READ over the
    realised per-language count, which this census reports beside every rate.

A report never carries corpus text: violations are keyed by lane, ``label_id`` and code.
Exit codes: 0 clean, 2 fatal violations (report still written; ``lanes_to_redispatch`` names
them), 3 input error.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oi341_quote_match import quote_match  # noqa: E402
from oi341_shards import mint_label_id  # noqa: E402

__all__ = [
    "DEFECT_CLASSES",
    "NEGATIVE_SOURCES",
    "POOL_DEFECT_MARKER",
    "POOL_DEFECT_RULES",
    "VERDICTS",
    "catch_by_chunk_language",
    "main",
    "negatives_by_chunk_language",
    "pool_defect_classes",
    "pool_defects",
    "survivor_separation",
    "validate_pass1",
    "validate_pass2",
    "validate_pass3",
]

#: Pass-2 / pass-3 verdict vocabulary — the fold's own (``oi341_gold_fold.VERDICTS``), spelled
#: once there; a test pins the two equal (the fold module imports the DB-free draw module only).
VERDICTS = ("OK", "LABEL_WRONG", "SPAN_UNREACHABLE", "OTHER")

#: The pool builder's random-negative source names (``oi341_pool_build``).
NEGATIVE_SOURCES = frozenset({"negatives_same_doc", "negatives_corpus"})

#: Codes that do NOT make a lane fail (reported, never re-dispatched).
#: ``ADDITION_ON_RELEVANT_RECORD`` is advisory too (Fable r1 MINOR 1): the fold already disposes of such an
#: addition as a counted ``addition_would_regrade`` dispute, so it never re-dispatches a whole lane.
#: ``QUOTE_WS_CANON`` (session 133, lane QWS) is advisory: the quote matched the chunk ONLY up to whitespace
#: CODEPOINTS and run length (``oi341_quote_match``: e.g. U+00A0 in the chunk, U+0020 typed) — an instrument-irrelevant
#: difference (TEST CARD C1), counted so the class stays visible, never a re-dispatch.
ADVISORY_CODES = frozenset({"QUOTE_ON_LOW_GRADE", "ADDITION_ON_RELEVANT_RECORD", "QUOTE_WS_CANON"})

#: OI-522 (session 113, lane L-PKD): the CLOSED vocabulary of the OPTIONAL pass-1 ``defect`` field — a labeller
#: marks a line it cannot grade on its merits here (the machine carrier the s112 finish-report lists lacked). An
#: unknown value is FATAL (``BAD_DEFECT``). The record is still graded (grade 0 for a true defect).
DEFECT_CLASSES = (
    "heading_only",
    "empty",
    "chrome",
    "boilerplate",
    "markup",
    "refusal_text",
    "ocr_garbage",
    "other",
)

#: OI-522: the DETERMINISTIC pool-defect rules, thresholds FIXED before their first reading (lane L-PKD probe p04,
#: eval/reports/session-113/lanes/pkd/probes/p04_pool_defect_rules.py) — a changed threshold is a new instrument.
POOL_DEFECT_RULES = {
    "EMPTY": "no alphanumeric character",
    "SHORT": "fewer than 40 alphanumeric characters",
    "HEADING": "one non-empty line, <= 12 words, no sentence terminal (. ! ? and their full-width forms)",
    "MARKUP": "non-alphanumeric share of the non-space characters > 0.40",
}
SHORT_ALNUM = 40
HEADING_MAX_WORDS = 12
MARKUP_SHARE = 0.40
#: Written into every pool-defects report; ``oi341x_labelkit check`` refuses a scratch root holding it (the flags are
#: ORCHESTRATOR-side only — a labeller shown them would be told which lines to grade 0).
POOL_DEFECT_MARKER = "oi341x-pool-defects-orchestrator-only"
_ALNUM = re.compile(r"\w", re.UNICODE)
_TERMINAL = re.compile(r"[.!?\u3002\uff01\uff1f]\s*$")

_LANE_RE = re.compile(r"-lane(\d+)\.jsonl$")


def _v(label_id: Any, code: str) -> dict[str, Any]:
    return {"label_id": None if label_id is None else str(label_id), "code": code}


def _summary(violations: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    fatal = [v for v in violations if v["code"] not in ADVISORY_CODES]
    by_code: dict[str, int] = {}
    for v in violations:
        by_code[v["code"]] = by_code.get(v["code"], 0) + 1
    return {
        **extra,
        "fatal": len(fatal),
        "advisory": len(violations) - len(fatal),
        "violations_by_code": dict(sorted(by_code.items())),
        "violations": violations,
    }


def _coverage(
    shard_ids: list[str], record_ids: list[str], missing_code: str, dup_code: str
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    known = set(shard_ids)
    seen: dict[str, int] = {}
    for rid in record_ids:
        seen[rid] = seen.get(rid, 0) + 1
    for rid in shard_ids:
        if rid not in seen:
            out.append(_v(rid, missing_code))
    for rid, n in seen.items():
        if rid not in known:
            out.append(_v(rid, "UNKNOWN_LABEL"))
        elif n > 1:
            out.extend(_v(rid, dup_code) for _ in range(n))
    return out


def _grade(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _check_quote(
    violations: list[dict[str, Any]], lid: str, quote: Any, line: Mapping[str, Any]
) -> None:
    """The SOURCE-verbatim quote assertion, shared by pass 1 and pass-2 additions (and the fold's matcher)."""
    if not str(quote or "").strip():
        violations.append(_v(lid, "QUOTE_MISSING"))
        return
    mode = quote_match(str(quote), str(line.get("text") or ""))
    if mode is None:
        violations.append(_v(lid, "QUOTE_NOT_SUBSTRING"))
    elif mode == "ws_canon":
        violations.append(_v(lid, "QUOTE_WS_CANON"))


def validate_pass1(shard: list[dict[str, Any]], outputs: list[dict[str, Any]]) -> dict[str, Any]:
    """One pass-1 lane: its shard lines vs the records it wrote."""
    by_id = {str(line["label_id"]): line for line in shard}
    violations = _coverage(
        list(by_id), [str(r.get("label_id")) for r in outputs], "MISSING_RECORD", "DUPLICATE_RECORD"
    )
    hist = {"0": 0, "1": 0, "2": 0, "3": 0}
    defects: dict[str, int] = {}
    for rec in outputs:
        lid = str(rec.get("label_id"))
        line = by_id.get(lid)
        if line is None:
            continue
        qid, cid = str(rec.get("qid")), str(rec.get("chunk_id"))
        if (qid, cid) != (str(line["qid"]), str(line["chunk_id"])) or lid != mint_label_id(
            qid, cid
        ):
            violations.append(_v(lid, "ID_MISMATCH"))
            continue
        grade = _grade(rec.get("grade"))
        if grade is None or grade not in (0, 1, 2, 3):
            violations.append(_v(lid, "BAD_GRADE"))
            continue
        hist[str(grade)] += 1
        if "defect" in rec and rec["defect"] is not None:
            if rec["defect"] not in DEFECT_CLASSES:
                violations.append(_v(lid, "BAD_DEFECT"))
            else:
                defects[str(rec["defect"])] = defects.get(str(rec["defect"]), 0) + 1
        quote = rec.get("quote")
        if grade >= 2:
            _check_quote(violations, lid, quote, line)
            if not str(rec.get("reason") or "").strip():
                violations.append(_v(lid, "REASON_MISSING"))
        elif quote:
            violations.append(_v(lid, "QUOTE_ON_LOW_GRADE"))
    extra: dict[str, Any] = {"defects_marked": dict(sorted(defects.items()))} if defects else {}
    return _summary(
        violations, lines=len(shard), records=len(outputs), grade_histogram=hist, **extra
    )


def _verdicts(
    shard_ids: list[str], audits: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    violations = _coverage(
        shard_ids, [str(a.get("label_id")) for a in audits], "MISSING_VERDICT", "DUPLICATE_VERDICT"
    )
    counts = {v: 0 for v in VERDICTS}
    known = set(shard_ids)
    for audit in audits:
        lid = str(audit.get("label_id"))
        if lid not in known:
            continue
        verdict = audit.get("verdict")
        if verdict not in VERDICTS:
            violations.append(_v(lid, "BAD_VERDICT"))
            continue
        counts[str(verdict)] += 1
        if verdict != "OK" and not str(audit.get("reason") or "").strip():
            violations.append(_v(lid, "REASON_MISSING"))
    return violations, counts


def validate_pass2(
    shard: list[dict[str, Any]], audits: list[dict[str, Any]], additions: list[dict[str, Any]]
) -> dict[str, Any]:
    """One pass-2 lane: a verdict per shard label, and its additions' rules."""
    by_id = {str(line["label_id"]): line for line in shard}
    violations, counts = _verdicts(list(by_id), audits)
    seen: set[str] = set()
    for add in additions:
        lid = str(add.get("label_id"))
        line = by_id.get(lid)
        if line is None:
            violations.append(_v(lid, "UNKNOWN_LABEL"))
            continue
        if lid in seen:
            violations.append(_v(lid, "DUPLICATE_ADDITION"))
            continue
        seen.add(lid)
        if (str(add.get("qid")), str(add.get("chunk_id"))) != (
            str(line["qid"]),
            str(line["chunk_id"]),
        ):
            violations.append(_v(lid, "ID_MISMATCH"))
            continue
        source_grade = _grade(line.get("grade"))
        if source_grade is None or source_grade >= 2:
            violations.append(_v(lid, "ADDITION_ON_RELEVANT_RECORD"))
            continue
        if _grade(add.get("grade")) not in (2, 3):
            violations.append(_v(lid, "BAD_GRADE"))
            continue
        _check_quote(violations, lid, add.get("quote"), line)
        if not str(add.get("reason") or "").strip():
            violations.append(_v(lid, "REASON_MISSING"))
    return _summary(
        violations,
        lines=len(shard),
        verdicts=len(audits),
        verdict_counts=counts,
        additions=len(additions),
    )


def validate_pass3(shard: list[dict[str, Any]], audits: list[dict[str, Any]]) -> dict[str, Any]:
    """One pass-3 lane: a verdict per addition."""
    violations, counts = _verdicts([str(line["label_id"]) for line in shard], audits)
    return _summary(violations, lines=len(shard), verdicts=len(audits), verdict_counts=counts)


# ---------------------------------------------------------------------------
# census (per chunk language)
# ---------------------------------------------------------------------------


def _candidate_index(pool: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str], Mapping[str, Any]]:
    return {
        (str(entry["qid"]), str(c["chunk_id"])): c
        for entry in pool
        for c in entry.get("candidates", [])
    }


def _lang(candidate: Mapping[str, Any] | None) -> str:
    if candidate is None:
        return "(not in pool)"
    return str(candidate.get("language") or "(none)")


def catch_by_chunk_language(
    registry: Mapping[str, Any], verdicts: Mapping[str, str], pool: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Canary catch per the canary's CHUNK language (caught = a non-``OK`` verdict; the fold's
    rule, ``canary_catch_census``). Read against the REALISED count per language."""
    index = _candidate_index(pool)
    out: dict[str, dict[str, Any]] = {}
    for lane in registry.get("lanes", []):
        for canary in lane.get("canaries", []):
            lang = _lang(index.get((str(canary["qid"]), str(canary["chunk_id"]))))
            row = out.setdefault(lang, {"planted": 0, "caught": 0, "ok": 0, "missing": 0})
            row["planted"] += 1
            verdict = verdicts.get(str(canary["label_id"]))
            if verdict is None:
                row["missing"] += 1
            elif verdict == "OK":
                row["ok"] += 1
            else:
                row["caught"] += 1
    for row in out.values():
        row["catch_rate"] = round(row["caught"] / row["planted"], 4) if row["planted"] else None
    return dict(sorted(out.items()))


def negatives_by_chunk_language(
    pool: list[dict[str, Any]], grades: Mapping[tuple[str, str], int]
) -> dict[str, dict[str, Any]]:
    """Pass-1 grade >= 2 rate over the RANDOM negatives, per chunk language."""
    out: dict[str, dict[str, Any]] = {}
    for entry in pool:
        qid = str(entry["qid"])
        for c in entry.get("candidates", []):
            sources = set(c.get("sources") or [])
            if not sources or not sources <= NEGATIVE_SOURCES:
                continue
            row = out.setdefault(_lang(c), {"negatives": 0, "graded": 0, "grade_ge2": 0})
            row["negatives"] += 1
            grade = grades.get((qid, str(c["chunk_id"])))
            if grade is None:
                continue
            row["graded"] += 1
            row["grade_ge2"] += int(grade >= 2)
    for row in out.values():
        row["rate"] = round(row["grade_ge2"] / row["graded"], 4) if row["graded"] else None
    return dict(sorted(out.items()))


# ---------------------------------------------------------------------------
# OI-522 pool defects (deterministic, flag-only) and OI-521 survivor separation
# ---------------------------------------------------------------------------


def pool_defect_classes(text: str | None) -> list[str]:
    """The :data:`POOL_DEFECT_RULES` classes one candidate's text falls in (empty list = no flag)."""
    t = (text or "").strip()
    alnum = len(_ALNUM.findall(t))
    out: list[str] = []
    if alnum == 0:
        out.append("EMPTY")
    if alnum < SHORT_ALNUM:
        out.append("SHORT")
    lines = [ln for ln in t.splitlines() if ln.strip()]
    if len(lines) == 1 and len(t.split()) <= HEADING_MAX_WORDS and not _TERMINAL.search(t):
        out.append("HEADING")
    nonspace = [c for c in t if not c.isspace()]
    if nonspace and sum(1 for c in nonspace if not _ALNUM.match(c)) / len(nonspace) > MARKUP_SHARE:
        out.append("MARKUP")
    return out


def pool_defects(pool: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """FLAG-ONLY census of a labelling pool (every candidate is still labelled): ``label_id`` (the unsalted pass-1
    mint) -> classes. Ids and counts only; carries :data:`POOL_DEFECT_MARKER` so it is never rendered to a lane."""
    flags: dict[str, list[str]] = {}
    counts: dict[str, int] = {}
    total = 0
    for entry in pool:
        qid = str(entry["qid"])
        for c in entry.get("candidates", []):
            total += 1
            classes = pool_defect_classes(c.get("text"))
            if classes:
                flags[mint_label_id(qid, str(c["chunk_id"]))] = classes
                for k in classes:
                    counts[k] = counts.get(k, 0) + 1
    return {
        "marker": POOL_DEFECT_MARKER,
        "tool": "eval/tools/oi341x_prepass.py pool-defects",
        "rules": POOL_DEFECT_RULES,
        "candidates": total,
        "flagged": len(flags),
        "by_class": dict(sorted(counts.items())),
        "flags": dict(sorted(flags.items())),
    }


def survivor_separation(
    registry: Mapping[str, Any],
    shards: Mapping[str, list[dict[str, Any]]],
    verdicts: Mapping[str, str],
) -> dict[str, dict[str, Any]]:
    """OI-521: per pass-2 lane, the audit's endorsement of GENUINE grade >= 2 survivors beside the canary catch, and
    the same two numbers for a SIMULATED known-worse auditor that marks every grade-3 line wrong. Where a lane has no
    genuine grade-3 survivor the two are not separable there: ``separation`` = ``none`` (a 1.0 catch then says
    nothing about reading)."""
    out: dict[str, dict[str, Any]] = {}
    for lane in registry.get("lanes", []):
        key = f"{int(lane['lane']):02d}"
        lines = shards.get(key)
        if lines is None:
            continue
        canaries = {str(c["label_id"]) for c in lane.get("canaries", [])}
        genuine = [x for x in lines if str(x["label_id"]) not in canaries]
        g2 = [x for x in genuine if int(x.get("grade", 0)) >= 2]
        g3 = [x for x in genuine if int(x.get("grade", 0)) >= 3]
        ok2 = sum(1 for x in g2 if verdicts.get(str(x["label_id"])) == "OK")
        ok3 = sum(1 for x in g3 if verdicts.get(str(x["label_id"])) == "OK")
        caught = sum(1 for c in canaries if verdicts.get(c) not in (None, "OK"))
        can_g3 = {
            str(x["label_id"])
            for x in lines
            if str(x["label_id"]) in canaries and int(x.get("grade", 0)) >= 3
        }
        out[key] = {
            "canaries": len(canaries),
            "catch": round(caught / len(canaries), 4) if canaries else None,
            "genuine_ge2_survivors": len(g2),
            "genuine_g3_survivors": len(g3),
            # the SAME population as the known-worse line below (genuine grade-3 survivors; branch review r1 NIT 11);
            # the grade >= 2 rate is printed beside it, never compared with it
            "genuine_survivor_ok_rate": round(ok3 / len(g3), 4) if g3 else None,
            "genuine_ge2_survivor_ok_rate": round(ok2 / len(g2), 4) if g2 else None,
            "known_worse_drop_every_grade3": {
                "catch": round(len(can_g3) / len(canaries), 4) if canaries else None,
                "genuine_g3_survivor_ok_rate": 0.0 if g3 else None,
            },
            "separation": "none" if not g3 else "separable",
        }
    return dict(sorted(out.items()))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line.strip()
    ]


def _lanes(directory: Path, prefix: str) -> dict[str, Path]:
    out: dict[str, Path] = {}
    for path in sorted(directory.glob(f"{prefix}-lane*.jsonl")):
        m = _LANE_RE.search(path.name)
        if m:
            out[m.group(1)] = path
    return out


def _run_lanes(args: argparse.Namespace) -> dict[str, Any]:
    shard_prefix = {"pass1": "pass1", "pass2": "pass2", "pass3": "pass3"}[args.pass_name]
    shards = _lanes(args.shards, shard_prefix)
    if not shards:
        raise FileNotFoundError(f"no {shard_prefix}-lane*.jsonl under {args.shards}")
    lanes: dict[str, Any] = {}
    for lane, shard_path in shards.items():
        shard = _read_jsonl(shard_path)
        if args.pass_name == "pass1":
            out_path = args.outputs / f"pass1-lane{lane}.jsonl"
            if not out_path.is_file():
                lanes[lane] = _summary([_v(None, "LANE_OUTPUT_ABSENT")], lines=len(shard))
                continue
            lanes[lane] = validate_pass1(shard, _read_jsonl(out_path))
        elif args.pass_name == "pass2":
            audit_path = args.outputs / f"audit-lane{lane}.jsonl"
            add_path = args.outputs / f"additions-lane{lane}.jsonl"
            if not audit_path.is_file() or not add_path.is_file():
                lanes[lane] = _summary([_v(None, "LANE_OUTPUT_ABSENT")], lines=len(shard))
                continue
            lanes[lane] = validate_pass2(shard, _read_jsonl(audit_path), _read_jsonl(add_path))
        else:
            out_path = args.outputs / f"pass3-lane{lane}.jsonl"
            if not out_path.is_file():
                lanes[lane] = _summary([_v(None, "LANE_OUTPUT_ABSENT")], lines=len(shard))
                continue
            lanes[lane] = validate_pass3(shard, _read_jsonl(out_path))
    return {
        "tool": "eval/tools/oi341x_prepass.py",
        "pass": args.pass_name,
        "lanes": lanes,
        "fatal": sum(r["fatal"] for r in lanes.values()),
        "lanes_to_redispatch": sorted(k for k, r in lanes.items() if r["fatal"]),
    }


def _census(args: argparse.Namespace) -> dict[str, Any]:
    pool = _read_jsonl(args.pool)
    grades: dict[tuple[str, str], int] = {}
    for path in sorted(args.pass1.glob("pass1-lane*.jsonl")):
        for rec in _read_jsonl(path):
            g = _grade(rec.get("grade"))
            if g is not None:
                grades[(str(rec.get("qid")), str(rec.get("chunk_id")))] = g
    registry = {
        "lanes": [
            lane
            for path in args.registry
            for lane in json.loads(path.read_text(encoding="utf-8")).get("lanes", [])
        ]
    }
    verdicts: dict[str, str] = {}
    for path in sorted(args.pass2.glob("audit-lane*.jsonl")):
        for rec in _read_jsonl(path):
            verdicts[str(rec.get("label_id"))] = str(rec.get("verdict"))
    by_shape: dict[str, dict[str, int]] = {}
    for lane in registry.get("lanes", []):
        for canary in lane.get("canaries", []):
            row = by_shape.setdefault(str(canary.get("shape")), {"planted": 0, "caught": 0})
            row["planted"] += 1
            verdict = verdicts.get(str(canary["label_id"]))
            row["caught"] += int(verdict is not None and verdict != "OK")
    extra: dict[str, Any] = {}
    if getattr(args, "pass2_shards", None):
        shard_lines = {
            lane: _read_jsonl(path) for lane, path in _lanes(args.pass2_shards, "pass2").items()
        }
        extra["survivor_separation"] = survivor_separation(registry, shard_lines, verdicts)
    return extra | {
        "tool": "eval/tools/oi341x_prepass.py census",
        "planting_rule": (
            "oi341_shards.plant_canaries: proportional to each shard's feasible records, NOT "
            "stratified by chunk language; per-language rates are read over the realised count"
        ),
        "canary_catch_by_chunk_language": catch_by_chunk_language(registry, verdicts, pool),
        "canary_catch_by_shape": by_shape,
        "negatives_grade_ge2_by_chunk_language": negatives_by_chunk_language(pool, grades),
        "pass1_records": len(grades),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("pass_name", choices=("pass1", "pass2", "pass3", "census", "pool-defects"))
    ap.add_argument("--shards", type=Path, help="the shard directory the lanes were given")
    ap.add_argument("--outputs", type=Path, help="the directory the lanes wrote into")
    ap.add_argument("--pool", type=Path, help="census: the labelling pool")
    ap.add_argument("--pass1", type=Path, help="census: the pass-1 output directory")
    ap.add_argument("--pass2", type=Path, help="census: the pass-2 output directory")
    ap.add_argument(
        "--registry", type=Path, nargs="+", help="census: the canary registries (main + rescue)"
    )
    ap.add_argument(
        "--pass2-shards",
        type=Path,
        help="census (OI-521): the pass-2 shard directory -> survivor separation",
    )
    ap.add_argument("--report", type=Path, required=True)
    args = ap.parse_args(argv)
    try:
        if args.pass_name == "pool-defects":
            if not args.pool:
                print("pool-defects needs --pool", file=sys.stderr)
                return 3
            target = args.report.resolve()
            lane_dir = any(
                (d / ".lane.json").exists() for d in (target.parent, *target.parent.parents)
            )
            if lane_dir or any(part.endswith("-input") for part in target.parts):
                print(
                    "REFUSED: pool-defect flags are ORCHESTRATOR-side only — never in a lane input dir or a "
                    "minted lane scratch dir",
                    file=sys.stderr,
                )
                return 2
            report = pool_defects(_read_jsonl(args.pool))
            rc = 0
        elif args.pass_name == "census":
            if not (args.pool and args.pass1 and args.pass2 and args.registry):
                print("census needs --pool --pass1 --pass2 --registry", file=sys.stderr)
                return 3
            report = _census(args)
            rc = 0
        else:
            if not (args.shards and args.outputs):
                print(f"{args.pass_name} needs --shards and --outputs", file=sys.stderr)
                return 3
            report = _run_lanes(args)
            rc = 2 if report["fatal"] else 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"input error: {exc}", file=sys.stderr)
        return 3
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(
        json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    if args.pass_name == "pool-defects":
        print(json.dumps({k: report[k] for k in ("candidates", "flagged", "by_class")}))
    elif args.pass_name == "census":
        print(json.dumps({k: report[k] for k in report if k.startswith("canary_catch_by_c")}))
    else:
        print(
            f"{args.pass_name}: lanes {len(report['lanes'])}, fatal {report['fatal']}, "
            f"re-dispatch {report['lanes_to_redispatch']}"
        )
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
