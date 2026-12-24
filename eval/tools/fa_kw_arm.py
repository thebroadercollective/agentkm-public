#!/usr/bin/env python3
"""The Farsi keyword-arm reading (session 142, lane fa-search; Farsi inventory FA-FC-A item 8; owner ruling R-142-23;
card docs/plans/session-142/farsi/TEST-CARD-FA-KW.md). An OFFLINE comparison of the LLM-keyword leg with fa enabled
against today's leg, on the Farsi query pack, with a planted known-worse arm.

TWO LEGS, run apart:
  * ``draw`` (MODEL PLANE; its own GO packet on the retrieval set): per query the production
    ``keyword_llm.draw_keywords`` (keywords-v2 + keywords-translate-v1; temperature 0, ``enable_thinking`` false and the
    gateway cache busted inside it, the client the asserted ``_NoCacheLLM``) under the SHIPPED plan with ``fa`` added to
    ``keyword_languages`` — so the translation call names fa as a target. Fanned out through ``km.common.bounded_run`` at
    ``resolve_fanout_width`` over the generate alias (``--fanout-k`` may only lower it); the peak in-flight is written.
    Output: ``<out>/local-only/draws.jsonl`` (question-derived text: local-only) and counts in ``<out>/draws.json``.
  * ``score`` (no model; ONE READ ONLY transaction on the store holding the Farsi documents, its database asserted):
    per query and arm, the SHIPPED leg's statement: ``keyword_llm.run_tiered_guarded`` at the plan's ``llm_top_k`` (the
    rows the pool admits) with the plan's statement rules built as the live arm builds them (``leg_rules`` ->
    ``keyword_llm.rules_from_record``: the proximity window, the Han unstemmed form) and the plan's statement timeout;
    the rank of the first re-located anchor chunk (``fa_fts_bench.relocate``). A draw failure, an empty or all-dropped
    term list is the production FALLBACK (today's FTS arm, ``fa_fts_bench.fts_ranking`` at the fts quota
    ``FALLBACK_TOP_K``), counted apart. Review r1 M1: before the fold every arm ran the bare phrase rule at depth 20.

THE ARMS (one frozen draw per query feeds all three):
  * ``on``  — fa ENABLED: its fence lifted (Arabic-script keywords in the Farsi fold form) and the fa translations kept;
  * ``off`` — TODAY (the control): the same keywords and translations MINUS the fa target, fa fenced;
  * ``known_worse`` — PLANTED: the ``on`` arm run with the draw of ANOTHER query of the same pair (rotation by one), i.e.
    real model output aimed at the wrong question (R-139-13).

THE RULE (proposed on the DRAFT card; constants here, never flags): per pair the discordant counts
b = queries the arm hits and ``off`` misses, c = the reverse. P1 = en->fa (R-114-5 priority class 1, "fa when added").
  PASS iff P1 has >= ``PAIR_FLOOR`` re-located queries, b - c >= ``P1_GAIN_MIN`` on P1, and c - b <= ``HARM_MAX`` on every
  other pair; NO READING under the floor; FAIL otherwise. ``known_worse`` must read FAIL under the same rule.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from fa_fts_bench import (
    BAR_PAIR,
    PAIR_FLOOR,
    PAIRS,
    BenchError,
    BenchQuery,
    _engine,
    arabic_letters,
    assert_reached,
    first_rank,
    fts_ranking,
    load_pack,
    open_read_only,
    refuse_database,
    relocate,
    seed_self_test,
)
from sqlalchemy import text

from km.common.jsonl import read_jsonl
from km.retrieval import keyword_llm as K
from km.retrieval.keyword_langs import KEYWORD_FENCED, KeywordPlan, fenced_for
from km.retrieval.qlang import detect_query_language, normalize_query

#: The fallback's depth: today's FTS arm fills the pool's fts slot (pool.py POOL_SOURCES, fts quota 20). The keyword
#: statement itself is read at the plan's ``llm_top_k`` (5 shipped): ranks beyond it never reach the pool.
FALLBACK_TOP_K = 20
P1_PAIR = "en->fa"
#: [P:] on the DRAFT card: P1 must gain at least this many discordant queries net (n = 24 in today's pack).
P1_GAIN_MIN = 3
#: [P:] on the DRAFT card: any other pair may lose at most this many discordant queries net.
HARM_MAX = 2
ARMS = ("on", "off", "known_worse")
FALLBACK = "fallback"


# --------------------------------------------------------------------------------------------------------- draws


@dataclass
class Draw:
    qid: str
    qlang: str
    keywords: list[str]
    translations: dict[int, dict[str, str]] | None
    failure: str | None = None
    translate_failure: str | None = None

    @staticmethod
    def from_row(r: dict[str, Any]) -> Draw:
        tr = r.get("translations")
        return Draw(
            str(r["qid"]),
            str(r["qlang"]),
            [str(k) for k in r.get("keywords") or []],
            {int(i): {str(t): str(s) for t, s in v.items()} for i, v in tr.items()} if tr else None,
            r.get("failure"),
            r.get("translate_failure"),
        )

    def as_row(self) -> dict[str, Any]:
        tr = {str(i): v for i, v in self.translations.items()} if self.translations else None
        return {
            "qid": self.qid,
            "qlang": self.qlang,
            "keywords": self.keywords,
            "translations": tr,
            "failure": self.failure,
            "translate_failure": self.translate_failure,
        }


def plan_with_fa(plan: KeywordPlan) -> KeywordPlan:
    """The SHIPPED plan with fa added to keyword_languages (the arm under test). Refuses a plan that is not the shipped
    leg's shape (llm_terms + translation on), because the reading compares the shipped leg with and without fa."""
    if not plan.llm_terms or not plan.llm_translate:
        raise BenchError(
            "the shipped keyword plan is not llm_terms with translation on: nothing to compare"
        )
    return plan if "fa" in plan.enabled else replace(plan, languages=plan.languages + ("fa",))


def without_fa(d: Draw) -> dict[int, dict[str, str]] | None:
    """Today's translations: the same draw minus the fa target (a concept left with none drops out, as in production)."""
    if not d.translations:
        return d.translations
    out = {i: {t: s for t, s in v.items() if t != "fa"} for i, v in d.translations.items()}
    return {i: v for i, v in out.items() if v}


def rotated(pack: Sequence[BenchQuery], draws: dict[str, Draw]) -> dict[str, Draw]:
    """The known-worse: each query gets the draw of the NEXT query of its pair (pack order; the last takes the first)."""
    out: dict[str, Draw] = {}
    for p in PAIRS:
        qs = [q.qid for q in pack if q.pair == p and q.qid in draws]
        for i, qid in enumerate(qs):
            donor = draws[qs[(i + 1) % len(qs)]]
            out[qid] = replace(donor, qid=qid, qlang=draws[qid].qlang)
    return out


# ------------------------------------------------------------------------------------------------------- scoring


@dataclass
class ArmResult:
    rank: int | None
    fallback: str | None = None


def leg_rules(plan: KeywordPlan) -> dict[str, Any]:
    """The statement rules the LIVE arm runs with: ``run_keyword_llm_arm`` writes the plan's proximity window and Han
    unstemmed flag into its record and builds its rules through ``K.rules_from_record``; this does the same, so the
    instrument cannot drift from it (review r1 M1)."""
    record: dict[str, Any] = {}
    if plan.proximity_window > 0:
        record["proximity_window"] = plan.proximity_window
    if plan.zh_unstemmed:
        record["zh_unstemmed"] = True
    return K.rules_from_record(record)


def arm_terms(arm: str, d: Draw, plan_on: KeywordPlan) -> list[K.Term]:
    if arm in ("on", "known_worse"):
        return K.build_terms(
            d.keywords, d.qlang, d.translations, fenced=fenced_for(plan_on.enabled)
        )
    if arm == "off":
        return K.build_terms(d.keywords, d.qlang, without_fa(d), fenced=KEYWORD_FENCED)
    raise BenchError(f"unknown arm {arm!r}")


def arm_ranking(conn: Any, d: Draw, arm: str, plan_on: KeywordPlan) -> list[uuid.UUID] | None:
    """The arm's keyword-leg ranking for one frozen draw: the shipped leg's statement (depth ``plan_on.llm_top_k``, the
    plan's rules and timeout), or ``None`` where the live arm falls back (a draw failure, no keyword, every term
    dropped). The ``off`` arm runs the same statement: today's plan differs from ``plan_on`` only by fa."""
    if d.failure is not None or not d.keywords:
        return None
    res, why = K.run_tiered_guarded(
        conn,
        arm_terms(arm, d, plan_on),
        plan_on.llm_top_k,
        plan_on.llm_statement_timeout_ms,
        **leg_rules(plan_on),
    )
    if res is None:
        # a statement failure or timeout is never read as a miss (the timeout principle): the reading refuses
        raise BenchError(f"leg statement failed for {d.qid} ({arm}): {why}")
    if all(r["dropped"] for r in res.terms):
        return None
    return [r["chunk_id"] for r in res.rows]


def score_arm(
    conn: Any,
    q: BenchQuery,
    d: Draw,
    arm: str,
    plan_on: KeywordPlan,
    relevant: frozenset[uuid.UUID],
) -> ArmResult:
    ranking = arm_ranking(conn, d, arm, plan_on)
    if ranking is None:
        return ArmResult(
            first_rank(fts_ranking(conn, q.query, "fa_leg", FALLBACK_TOP_K), relevant), FALLBACK
        )
    return ArmResult(first_rank(ranking, relevant))


def judge(
    on: dict[str, ArmResult], off: dict[str, ArmResult], pairs_of: dict[str, str]
) -> dict[str, Any]:
    """The rule (module docstring): discordant counts per pair and the verdict."""
    per: dict[str, dict[str, int]] = {}
    for p in PAIRS:
        ids = [qid for qid, pp in pairs_of.items() if pp == p and qid in on and qid in off]
        b = sum(1 for i in ids if on[i].rank is not None and off[i].rank is None)
        c = sum(1 for i in ids if on[i].rank is None and off[i].rank is not None)
        per[p] = {
            "n": len(ids),
            "b": b,
            "c": c,
            "hits": sum(1 for i in ids if on[i].rank is not None),
        }
    if per[P1_PAIR]["n"] < PAIR_FLOOR:
        v = "NO READING"
    elif per[P1_PAIR]["b"] - per[P1_PAIR]["c"] >= P1_GAIN_MIN and all(
        per[p]["c"] - per[p]["b"] <= HARM_MAX for p in PAIRS if p != P1_PAIR
    ):
        v = "PASS"
    else:
        v = "FAIL"
    return {"verdict": v, "pairs": per}


@dataclass
class Reading:
    results: dict[str, dict[str, ArmResult]] = field(default_factory=dict)  # arm -> qid -> result
    drops: Counter[str] = field(default_factory=Counter)


def score(
    conn: Any, pack: Sequence[BenchQuery], draws: dict[str, Draw], plan_on: KeywordPlan
) -> dict[str, Any]:
    reading = Reading({a: {} for a in ARMS})
    worse = rotated(pack, draws)
    pairs_of: dict[str, str] = {}
    for q in pack:
        if q.qid not in draws:
            reading.drops["no_draw"] += 1
            continue
        loc = relocate(conn, q)
        if loc.drop is not None:
            reading.drops[loc.drop] += 1
            continue
        pairs_of[q.qid] = q.pair
        for arm in ARMS:
            d = worse[q.qid] if arm == "known_worse" else draws[q.qid]
            reading.results[arm][q.qid] = score_arm(conn, q, d, arm, plan_on, loc.relevant)
    on, off, kw = (reading.results[a] for a in ARMS)
    return {
        "top_k": plan_on.llm_top_k,
        "rules": leg_rules(plan_on),
        "fallback_top_k": FALLBACK_TOP_K,
        "rule": {
            "p1_pair": P1_PAIR,
            "pair_floor": PAIR_FLOOR,
            "p1_gain_min": P1_GAIN_MIN,
            "harm_max": HARM_MAX,
        },
        "dropped": dict(sorted(reading.drops.items())),
        "fallbacks": {a: sum(1 for r in reading.results[a].values() if r.fallback) for a in ARMS},
        "on_vs_off": judge(on, off, pairs_of),
        "known_worse_vs_off": judge(kw, off, pairs_of),
        "off_hits": {
            p: sum(1 for i, pp in pairs_of.items() if pp == p and off[i].rank is not None)
            for p in PAIRS
        },
    }


# ---------------------------------------------------------------------------------------- the draw leg (model plane)


def draw_leg(
    pack: Sequence[BenchQuery],
    draw_one: Callable[[BenchQuery], Draw],
    *,
    k: int,
) -> tuple[list[Draw], dict[str, Any]]:
    """Every query's frozen draw at width ``k``; a unit whose draw call RAISED is an error row and the leg refuses
    (a recorded fail-open ``failure`` inside a Draw is the production behaviour and is kept)."""
    from km.common.bounded_run import bounded_run

    got: dict[str, Draw] = {}
    errors: list[str] = []

    def one(q: BenchQuery) -> dict[str, Any]:
        return {"draw": draw_one(q)}

    def append(row: dict[str, Any]) -> None:
        if row.get("error"):
            errors.append(str(row["error"].get("class")))
        else:
            got[row["unit_id"]] = row["draw"]

    stats = bounded_run(pack, one, k=k, log_append=append, decided_ids=set, unit_id=lambda q: q.qid)
    if errors:
        raise BenchError(f"draw leg: {len(errors)} unit(s) raised: {dict(Counter(errors))}")
    return [got[q.qid] for q in pack], stats.as_dict()


def live_draw_one(
    budget_s: float, requested_k: int | None
) -> tuple[Callable[[BenchQuery], Draw], int, dict[str, Any]]:
    """The production draw under the shipped plan + fa, and its width: resolve_fanout_width over the generate alias."""
    from km.common.config import generate_model, load_config
    from km.common.llm import LLMClient
    from km.evalx.adapters_live_claims import _NoCacheLLM
    from km.evalx.adapters_live_retrieval import resolve_fanout_width
    from km.retrieval.keyword_langs import resolve_keyword_plan

    toml = dict(load_config().toml)
    plan_on = plan_with_fa(resolve_keyword_plan(toml))
    llm = _NoCacheLLM(LLMClient())
    if type(llm).__name__ != "_NoCacheLLM":
        raise BenchError("the cache-busting client is not in place (OI-57)")
    alias = generate_model(toml)
    k, caps, mode = resolve_fanout_width([alias], toml, requested_k)

    def one(q: BenchQuery) -> Draw:
        nq, qlang = normalize_query(q.query), detect_query_language(q.query)
        d = K.draw_keywords(llm, toml, nq, qlang, plan_on, budget_s)
        return Draw(q.qid, qlang, d.keywords, d.translations, d.failure, d.translate_failure)

    return (
        one,
        k,
        {
            "alias": alias,
            "k": k,
            "caps": caps,
            "dispatcher_mode": mode,
            "enabled": list(plan_on.enabled),
        },
    )


# --------------------------------------------------------------------------------------------------------- self-test


def self_test_inputs() -> tuple[list[BenchQuery], dict[str, Draw], dict[str, str]]:
    """SYNTHETIC: the fa-fts-bench self-test store; 24 en->fa questions whose draws translate into fa (only the fa
    target can reach the Persian chunks), 8 fa->fa questions with Persian keywords in Arabic letters."""
    from fa_fts_bench import self_test_pack

    _pack, shas = self_test_pack()
    targets = [
        ("selftest-st-doc-1", "pressure valve", "شیر فشار"),
        ("selftest-st-doc-2", "water quality", "کیفیت آب"),
        ("selftest-st-doc-3", "short report", "گزارش کوتاه"),  # adjacent: both rules meet it
    ]
    anchors = {
        "selftest-st-doc-1": "شیر فشار باید",
        "selftest-st-doc-2": "کیفیت آب",
        "selftest-st-doc-3": "گزارش کوتاه",
    }
    pack: list[BenchQuery] = []
    draws: dict[str, Draw] = {}
    for i in range(8):
        for sha, en, fa in targets:
            qid = f"kw-en-{sha[-1]}-{i}"
            pack.append(BenchQuery(qid, P1_PAIR, en, sha, anchors[sha]))
            draws[qid] = Draw(qid, "en", [en], {0: {"fa": fa, "ru": "клапан"}})
    for i, (sha, _en, fa) in enumerate(targets * 3):
        if i >= 8:
            break
        qid = f"kw-fa-{sha[-1]}-{i}"
        pack.append(BenchQuery(qid, BAR_PAIR, arabic_letters(fa), sha, anchors[sha]))
        draws[qid] = Draw(qid, "fa", [arabic_letters(fa)], None)
    return pack, draws, shas


def shipped_plan_on() -> KeywordPlan:
    """The plan under test: the SHIPPED keyword plan (km.toml) with fa added."""
    from km.common.config import load_config
    from km.retrieval.keyword_langs import resolve_keyword_plan

    return plan_with_fa(resolve_keyword_plan(dict(load_config().toml)))


def self_test(engine: Any, plan_on: KeywordPlan | None = None) -> dict[str, Any]:
    """The score leg on the synthetic store and draws, rolled back, under the SHIPPED plan + fa (its depth and rules)."""
    pack, draws, shas = self_test_inputs()
    plan_on = plan_on if plan_on is not None else shipped_plan_on()
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            db = conn.execute(text("SELECT current_database()")).scalar()
            if not str(db).startswith("km_test"):
                raise BenchError(f"self-test on {db!r}")
            seed_self_test(conn, shas)
            out = score(conn, pack, draws, plan_on)
        finally:
            tx.rollback()
    out["self_test"] = {"database": db}
    return out


# ---------------------------------------------------------------------------------------------------------- CLI


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = ap.add_subparsers(dest="leg", required=True)
    d = sub.add_parser("draw", help="MODEL PLANE: the frozen keyword draws (its own GO packet)")
    d.add_argument("--pack", type=Path, required=True)
    d.add_argument("--out", type=Path, required=True)
    d.add_argument(
        "--budget-s",
        type=float,
        default=60.0,
        help="per-draw budget (an offline draw is not an ask)",
    )
    d.add_argument("--fanout-k", type=int, default=None, help="may LOWER the width, never raise it")
    s = sub.add_parser("score", help="no model: the three arms on the store, READ ONLY")
    s.add_argument("--dsn", required=True)
    s.add_argument("--pack", type=Path)
    s.add_argument("--draws", type=Path)
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--allow-working-db", action="store_true")
    s.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    if a.leg == "draw":
        pack = load_pack(a.pack)
        one, k, width = live_draw_one(a.budget_s, a.fanout_k)
        print(f"FA-KW-ARM draw leg: {len(pack)} queries, width {width}")
        t0 = time.monotonic()
        drawn, stats = draw_leg(pack, one, k=k)
        lo = a.out / "local-only"
        lo.mkdir(exist_ok=True)
        with (lo / "draws.jsonl").open("w", encoding="utf-8") as fh:
            for dr in drawn:
                fh.write(json.dumps(dr.as_row(), ensure_ascii=False, sort_keys=True) + "\n")
        rep = {
            **width,
            **stats,
            "wall_s": round(time.monotonic() - t0, 1),
            "queries": len(drawn),
            "failures": dict(Counter(dr.failure for dr in drawn if dr.failure)),
            "translate_failures": dict(
                Counter(dr.translate_failure for dr in drawn if dr.translate_failure)
            ),
            "with_fa_translation": sum(
                1
                for dr in drawn
                if dr.translations and any("fa" in v for v in dr.translations.values())
            ),
        }
        (a.out / "draws.json").write_text(
            json.dumps(rep, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        print(
            f"FA-KW-ARM draw leg done: peak in flight {stats['max_in_flight_at_submit']} of k={k}"
        )
        return 0
    refuse_database(a.dsn, allow_working_db=a.allow_working_db, self_test=a.self_test)
    engine = _engine(a.dsn)
    if a.self_test:
        out = self_test(engine)
    else:
        if a.pack is None or a.draws is None:
            raise BenchError("--pack and --draws are required unless --self-test")
        plan_on = shipped_plan_on()
        pack = load_pack(a.pack)
        draws = {dr.qid: dr for dr in (Draw.from_row(r) for r in read_jsonl(a.draws))}
        with engine.connect() as conn, conn.begin():
            open_read_only(conn)
            db = assert_reached(conn, a.dsn, allow_working_db=a.allow_working_db)
            out = score(conn, pack, draws, plan_on)
            out["database"] = db
    (a.out / "summary.json").write_text(
        json.dumps(out, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    on, kw = out["on_vs_off"], out["known_worse_vs_off"]
    p1 = on["pairs"][P1_PAIR]
    print(
        f"FA-KW-ARM SCORE dropped={out['dropped']} fallbacks={out['fallbacks']} off_hits={out['off_hits']}"
    )
    print(f"FA-KW-ARM ARM on P1 n={p1['n']} b={p1['b']} c={p1['c']} rule={on['verdict']}")
    kp1 = kw["pairs"][P1_PAIR]
    print(
        f"FA-KW-ARM ARM known_worse P1 n={kp1['n']} b={kp1['b']} c={kp1['c']} rule={kw['verdict']}"
    )
    others = {p: (on["pairs"][p]["b"], on["pairs"][p]["c"]) for p in PAIRS if p != P1_PAIR}
    print(f"FA-KW-ARM others on (b, c): {others}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
