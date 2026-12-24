"""The GO packet's judge-call counts, COMPUTED from the pack and the live lever (never typed in).

    python -m ctxrel.cost --out <dir> [--km-toml km.toml] [--pack <queries.jsonl>] [--kept <local-only/kept.jsonl>]
                          [--owner-bank N] [--canary-queries N] [--judge-rate CALLS_PER_S]

Two counts are printed, with their arithmetic:

* the REPORT's formula (``docs/plans/session-141/ragas-assessment.md`` §3; the OI row's "about 31,000"):
  queries x keep_top chunk judgements per arm per repeat, x 2 templates x 2 arms x 2 repeats;
* the DESIGN's count for this kit: a judgement is keyed by the view (question, passage), so the unchanged half of the
  planted arm is NOT judged twice, and the silver ladder (the known-good) is its own small set:

      views per namespace = kept + planted + silver ladder chunks + their random partners
      calls               = views per namespace x 2 templates x 2 namespaces

Before the kept lists are captured both are UPPER bounds: ``rerank_keep_top`` is a cap (the cut is
``eligible(>= tau)[:rerank_keep_top]``, km.toml), so a query may keep fewer chunks. With ``--kept`` the captured
per-query counts replace the bound. View de-duplication across queries (one chunk kept for two questions is two
views; a silver chunk that is also a kept chunk is one) can only lower the count further.

Duration is a FORMULA with the judge's measured rate as a field: ``seconds = calls / judge_rate_calls_per_s``. The rate
is read from the judge engine at the calibration's own canary (gateway ledger), never assumed here.

NOT counted here (they are not judge calls; the GO packet lists them as its own lines): the retrieval run that
captures the kept lists, and for construct (2) the ``/ask`` answers.
"""

from __future__ import annotations

import argparse
import json
import tomllib
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ctxrel.arms import plant_count
from ctxrel.pack import REPO_ROOT, SILVER_PACK, SilverQuery, load_kept, load_silver

TEMPLATES = 2
NAMESPACES = 2
DURATION_FORMULA = "seconds = calls / judge_rate_calls_per_s"


def live_keep_top(km_toml: Path) -> int:
    """``[retrieval].rerank_keep_top`` of a km.toml (KeyError when the key is absent)."""
    with Path(km_toml).open("rb") as fh:
        value = tomllib.load(fh)["retrieval"]["rerank_keep_top"]
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"rerank_keep_top must be an integer >= 1, got {value!r}")
    return value


def report_formula(*, queries: int, keep_top: int) -> dict[str, Any]:
    per = queries * keep_top
    calls = per * 2 * 2 * 2
    return {
        "per_arm_per_repeat": per,
        "calls": calls,
        "arithmetic": f"{queries} x {keep_top} = {per}; {per} x 2 templates x 2 arms x 2 repeats = {calls}",
    }


def construct1(
    *,
    queries: int,
    keep_top: int,
    silver_chunks: int,
    share: float = 0.5,
    templates: int = TEMPLATES,
    namespaces: int = NAMESPACES,
    kept_counts: Sequence[int] | None = None,
) -> dict[str, Any]:
    """The design's judge calls for one query set (see the module doc). ``kept_counts`` = the captured per-query kept
    counts; without them every query is taken at the cap (an upper bound)."""
    if kept_counts is None:
        counts = [keep_top] * queries
        bound = "upper"
    else:
        counts = [int(c) for c in kept_counts]
        if len(counts) != queries:
            raise ValueError(f"{len(counts)} kept counts for {queries} queries")
        if any(c < 0 or c > keep_top for c in counts):
            raise ValueError(f"a kept count is outside 0..{keep_top}")
        bound = "captured"
    views = {
        "kept": sum(counts),
        "planted": sum(plant_count(c, share) for c in counts),
        "ladder_silver": silver_chunks,
        "ladder_random": silver_chunks,
    }
    per_ns = sum(views.values())
    calls_ns = per_ns * templates
    calls = calls_ns * namespaces
    return {
        "queries": queries,
        "keep_top": keep_top,
        "bound": bound,
        "views": views,
        "views_per_namespace": per_ns,
        "calls_per_namespace": calls_ns,
        "calls": calls,
        "arithmetic": (
            f"{views['kept']} kept + {views['planted']} planted + {views['ladder_silver']} silver + "
            f"{views['ladder_random']} random = {per_ns} views; x {templates} templates = {calls_ns}; "
            f"x {namespaces} namespaces = {calls}"
        ),
    }


def canary(
    *, queries: int, keep_top: int, share: float = 0.5, templates: int = TEMPLATES
) -> dict[str, Any]:
    """The canary: a few queries, real and planted arms, ONE namespace of its own (its judgements are not reused)."""
    views = queries * keep_top + queries * plant_count(keep_top, share)
    return {
        "queries": queries,
        "views": views,
        "calls": views * templates,
        "arithmetic": f"({queries} x {keep_top} + {queries} x {plant_count(keep_top, share)}) x {templates} = "
        f"{views * templates}",
    }


def duration_s(calls: int, calls_per_s: float) -> float:
    if calls_per_s <= 0:
        raise ValueError("the judge rate must be a measured positive number of calls per second")
    return calls / calls_per_s


def flag_pass(*, queries: int, keep_top: int, templates: int = TEMPLATES) -> dict[str, Any]:
    """The owner-bank FLAG LIST alone: one pass over the real kept lists in one namespace. The flag ("no kept chunk
    is graded 2 or above") is read from the real arm's dual grades; the planted arm and the replicate exist to
    calibrate the judge, and that verdict comes from the silver pack, not from the bank."""
    views = queries * keep_top
    return {
        "queries": queries,
        "views": views,
        "calls": views * templates,
        "arithmetic": f"{queries} x {keep_top} = {views} views; x {templates} templates = {views * templates}",
    }


def min_rate(calls: int, max_hours: float) -> float:
    """The DURATION BOUND turned into a number that can be checked at the canary: the smallest sustained judge rate
    (calls per second) at which ``calls`` finish inside ``max_hours`` (owner ruling R-142-19: a reading measured in
    days is out of bounds)."""
    if max_hours <= 0:
        raise ValueError("max_hours must be positive")
    return calls / (max_hours * 3600.0)


def pack_counts(silver: Sequence[SilverQuery]) -> dict[str, Any]:
    grades = Counter(str(j.grade) for q in silver for j in q.judgments)
    return {
        "queries": len(silver),
        "silver_judgments": sum(len(q.judgments) for q in silver),
        "by_grade": dict(sorted(grades.items())),
        "by_pair": dict(sorted(Counter(q.pair for q in silver).items())),
        "by_language": dict(sorted(Counter(q.language for q in silver).items())),
        "queries_with_grade2": sum(1 for q in silver if any(j.grade == 2 for j in q.judgments)),
        "queries_with_grade3": sum(1 for q in silver if any(j.grade == 3 for j in q.judgments)),
        "queries_with_both": sum(1 for q in silver if {j.grade for j in q.judgments} >= {2, 3}),
    }


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="ctxrel (OI-804) computed judge-call cost")
    ap.add_argument("--km-toml", type=Path, default=REPO_ROOT / "km.toml")
    ap.add_argument("--pack", type=Path, default=SILVER_PACK)
    ap.add_argument(
        "--kept", type=Path, default=None, help="captured kept lists (local-only): exact counts"
    )
    ap.add_argument(
        "--owner-bank", type=int, default=0, help="owner question-bank size (a committed count)"
    )
    ap.add_argument("--canary-queries", type=int, default=5)
    ap.add_argument(
        "--judge-rate", type=float, default=None, help="MEASURED judge calls per second"
    )
    ap.add_argument(
        "--max-hours", type=float, default=24.0, help="the duration bound (a reading is never days)"
    )
    ap.add_argument(
        "--sizing-cap",
        type=int,
        default=12,
        help="chunks per query of the capped sizing option (a figure only: the kit has no cap)",
    )
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)

    keep_top = live_keep_top(a.km_toml)
    silver = load_silver(a.pack)
    pc = pack_counts(silver)
    kept_counts = None
    if a.kept is not None:
        by_q = {x.qid: len(x.chunks) for x in load_kept(a.kept)}
        kept_counts = [by_q[q.qid] for q in silver]
    rf = report_formula(queries=pc["queries"], keep_top=keep_top)
    sp = construct1(
        queries=pc["queries"],
        keep_top=keep_top,
        silver_chunks=pc["silver_judgments"],
        kept_counts=kept_counts,
    )
    bank = (
        construct1(queries=a.owner_bank, keep_top=keep_top, silver_chunks=0)
        if a.owner_bank > 0
        else None
    )
    can = canary(queries=a.canary_queries, keep_top=keep_top)
    total = sp["calls"] + (bank["calls"] if bank else 0) + can["calls"]
    seconds = duration_s(total, a.judge_rate) if a.judge_rate is not None else None
    flag = flag_pass(queries=a.owner_bank, keep_top=keep_top) if a.owner_bank > 0 else None
    no_bank = sp["calls"] + can["calls"]
    with_flag = no_bank + (flag["calls"] if flag else 0)
    cap = min(a.sizing_cap, keep_top)
    capped = construct1(
        queries=pc["queries"],
        keep_top=keep_top,
        silver_chunks=pc["silver_judgments"],
        kept_counts=[cap] * pc["queries"],
    )
    capped_canary = canary(queries=a.canary_queries, keep_top=cap)
    data = {
        "keep_top": keep_top,
        "km_toml": str(a.km_toml),
        "pack": pc,
        "report_formula": rf,
        "silver_pack": sp,
        "owner_bank": bank,
        "canary": can,
        "total_calls": total,
        "duration": {
            "formula": DURATION_FORMULA,
            "judge_rate_calls_per_s": a.judge_rate,
            "seconds": seconds,
            "max_hours": a.max_hours,
            "min_rate_calls_per_s": {
                "without_owner_bank": min_rate(no_bank, a.max_hours),
                "owner_bank_flag_pass": min_rate(with_flag, a.max_hours),
                "owner_bank_whole_design": min_rate(total, a.max_hours),
            },
        },
        "owner_bank_flag_pass": flag,
        "total_calls_owner_bank_flag_pass": with_flag,
        "sizing_cap": {
            "chunks_per_query": cap,
            "built": False,
            "silver_pack": capped,
            "canary": capped_canary,
            "total_calls": capped["calls"] + capped_canary["calls"],
        },
    }
    lines = [
        f"ctxrel cost live rerank_keep_top = {keep_top} ([retrieval] of {a.km_toml.name})",
        f"ctxrel cost silver pack queries = {pc['queries']} silver judgments = {pc['silver_judgments']} "
        f"(grade 3: {pc['by_grade'].get('3', 0)}, grade 2: {pc['by_grade'].get('2', 0)})",
        f"ctxrel cost report formula: {rf['arithmetic']}",
        f"ctxrel cost design silver pack ({sp['bound']} bound): {sp['arithmetic']}",
        (
            f"ctxrel cost design owner bank ({a.owner_bank} questions, {bank['bound']} bound): {bank['arithmetic']}"
            if bank
            else "ctxrel cost design owner bank: not requested"
        ),
        f"ctxrel cost canary ({a.canary_queries} queries, one namespace): {can['arithmetic']}",
        f"ctxrel cost total calibration judge calls = {total}",
        f"ctxrel cost duration formula: {DURATION_FORMULA}; rate = "
        + (
            f"{a.judge_rate} calls/s -> {seconds:.0f} s"
            if seconds is not None
            else "NOT MEASURED (a field of the GO packet, read at the canary)"
        ),
        # ---- sizing (owner ruling R-142-19); appended so the eight lines above keep their numbers
        (
            f"ctxrel cost owner bank as a flag-list pass ({a.owner_bank} questions, real arm only, one namespace): "
            f"{flag['arithmetic']}"
            if flag
            else "ctxrel cost owner bank as a flag-list pass: not requested"
        ),
        f"ctxrel cost total with the owner bank as a flag-list pass = {sp['calls']} + {can['calls']} + "
        f"{flag['calls'] if flag else 0} = {with_flag}",
        f"ctxrel cost duration bound: at most {a.max_hours} h; without the owner bank {no_bank} calls -> at least "
        f"{min_rate(no_bank, a.max_hours):.3f} calls/s; with the flag-list pass {with_flag} calls -> at least "
        f"{min_rate(with_flag, a.max_hours):.3f} calls/s; with the owner bank through the whole design {total} "
        f"calls -> at least {min_rate(total, a.max_hours):.3f} calls/s (calls / ({a.max_hours} x 3600)); a canary "
        "rate below the figure of the chosen scope means the run does not start",
        f"ctxrel cost sizing option, lists capped at {cap} chunks per query (NOT BUILT: the kit has no cap): "
        f"{capped['arithmetic']}; canary {capped_canary['arithmetic']}; total "
        f"{capped['calls'] + capped_canary['calls']}",
    ]
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "cost.json").write_text(
        json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    (a.out / "cost.txt").write_text("".join(ln + "\n" for ln in lines), encoding="utf-8")
    for ln in lines:
        print(ln)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
