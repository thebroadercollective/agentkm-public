"""Lane L-KW (session 113) — the LLM-keyword leg's reading arms, registered through the rp_capture / rp_readings seam.

PLAN: eval/reports/session-113/lanes/kw/PLAN.txt rev 1.1 (D3: the stack). REPORT-ONLY readings (no verdict, no bar). This
plugin NEVER imports its hosts: everything arrives on the registrar (SEAM.txt contract).

PRIMARY (the arm that would ship today, D3): the SHIPPED rrf_truncate pool with the image cap (T10's own config), the
keyword slot REPLACED by —
  LLMK@N    the frozen keywords, the PRODUCTION leg (km.retrieval.keyword_llm.run_keyword_llm_arm, its fail-open and its
            production statement timeout keyword_llm_statement_timeout_ms), top N
  LLMKX@N   the same keywords + their frozen LLMK+x translations (concept tiers), same production path
  KWRand@N  3 seeded random content tokens of the question through the same tiered statement (the term-choice floor)
  KFLAT@N   the LLMK terms in flat ts_rank_cd order, no tiers (the tiering known-worse)
  KNear@N   T10's OWN fused ranks fused_top_k+1 .. fused_top_k+N (today's arms, just past the base's cut) — the depth
            known-worse on this base
SECONDARY (only relevant if R-POOL ever flips): the same kinds on U (union_quotas 75/20/10) with pool_quota_fts N, arm
strings prefixed "U:"; there KNear = dense_text ranks 76..75+N (session 112's definition).

INPUT: ``--arm-input kwterms=<terms.jsonl>`` (probes/p03/local-only/terms.jsonl, drawn OUTSIDE the transaction by
p02 / p03; NO model call happens in the hook). A question whose leg FELL OPEN under the production timeout is flagged
``keyword_llm_fallback:<list>:<reason>`` and its slot is today's AND arm (so that arm equals its base for it).
"""

from __future__ import annotations

import copy
from typing import Any

GRID = (5, 10, 20, 40)
D = 75
KINDS = ("LLMK", "LLMKX", "KWRand", "KFLAT", "KNear")
PINNED = ("en", "ru", "zh", "es")
T10_RETRIEVAL = {"dense_top_k_visual": 10}
#: session 115 L-PF (Fable plan r1 MAJOR 1): T10's pool, PINNED — never inherited from km.toml
PRE_FLIP_POOL = {"pool_mode": "rrf_truncate"}
SAME = ("es-es", "zh-zh", "en-en", "ru-ru")
CROSS = ("en-zh", "zh-en", "en-es", "es-en", "en-ru", "ru-en")
DISPLACE = ("en-de",)


def arm_names(prefix: str = "") -> list[str]:
    return [f"{prefix}{k}@{n}" for k in KINDS for n in GRID]


def _terms(row: dict[str, Any], key: str) -> list[Any]:
    from km.retrieval.keyword_llm import Term

    return [
        Term(int(t["concept"]), str(t["form"]), str(t["surface"]), t.get("target"))
        for t in row[key]
    ]


def register_arms(reg: Any) -> None:
    from km.common.config import cfg_value
    from km.retrieval import keyword_llm as K
    from km.retrieval.fuse import rrf_fuse
    from km.retrieval.keyword_langs import resolve_keyword_plan
    from km.retrieval.types import ARM_DENSE_TEXT, ARM_DENSE_VISUAL, ARM_FTS

    nmax = max(GRID)

    def hook(ctx: Any) -> dict[str, Any]:
        if "kwterms" not in ctx.inputs:
            return {}  # not this lane's capture: every kw arm is then NOT built (its slot returns None), no flag
        row = ctx.inputs["kwterms"].get(str(ctx.q["qid"]))
        if row is None:
            return {"flags": ["kw_terms_missing"], "lists": {}}
        flags: list[str] = [f"kw_input:{f}" for f in row.get("flags", [])]
        lists: dict[str, list[Any]] = {}
        record: dict[str, Any] = {}
        # the PRODUCTION leg for LLMK / LLMKX: run_keyword_llm_arm with the production timeout default and fail-open
        for name, translate in (("llmk", False), ("llmkx", True)):
            redesign = {"keyword_mode": "llm_terms", "keyword_llm_top_k": nmax}
            if translate:
                redesign.update({"keyword_llm_translate": True, "keyword_languages": list(PINNED)})
            # the plan resolves against the REAL km.toml (its [languages] decide recognisability), the arm's keys laid over
            pcfg = copy.deepcopy(dict(ctx.toml))
            pcfg.setdefault("retrieval", {}).setdefault("redesign", {})
            pcfg["retrieval"]["redesign"] = {**(pcfg["retrieval"]["redesign"] or {}), **redesign}
            plan = resolve_keyword_plan(pcfg)
            kws = [t["surface"] for t in row["llmk"]]
            translations: dict[int, dict[str, str]] = {}
            if translate:
                for t in row["llmkx"]:
                    if t.get("target"):
                        translations.setdefault(int(t["concept"]), {})[str(t["target"])] = str(
                            t["surface"]
                        )
            draw = K.KeywordDraw(keywords=kws, translations=translations or None)
            fell_open: list[
                Any
            ] = []  # identity sentinel: the production fallback returns today() = this list
            slot, rec = K.run_keyword_llm_arm(
                ctx.conn, draw, str(row["qlang"]), plan, lambda fo=fell_open: fo
            )
            if slot is fell_open:
                flags.append(f"keyword_llm_fallback:{name}:{rec.get('fallback')}")
                lists[name] = None  # type: ignore[assignment] - today's arm is used for this question
            else:
                lists[name] = [c.chunk_id for c in slot]
            record[name] = {
                k: rec.get(k)
                for k in ("fallback", "rows", "candidates", "prefilter_only", "statement_ms")
            }
        # the known-worse lists through the SAME statement, inside a savepoint with the same production timeout
        # the known-worse lists through the SAME statement and the SAME guard as the live leg (keyword_llm's shared
        # run_tiered_guarded: a savepoint, the production timeout, the caller's timeout restored — branch review r1 NIT 5)
        for name, key, flat in (("kwrand", "kwrand", False), ("kflat", "llmk", True)):
            # NIT a (r2): the known-worse lists run under the SAME resolved timeout as the LLMK / LLMKX legs
            res, failure = K.run_tiered_guarded(
                ctx.conn, _terms(row, key), nmax, plan.llm_statement_timeout_ms, flat=flat
            )
            if res is None:
                lists[name] = None  # type: ignore[assignment] - today's arm is used for this question
                flags.append(f"keyword_llm_fallback:{name}:{failure}")
                record[name] = {"fallback": failure}
            else:
                lists[name] = [r["chunk_id"] for r in res.rows]
                record[name] = {
                    "rows": len(res.rows),
                    "candidates": res.n_candidates,
                    "fallback": None,
                }
        # KNear on the T10 base: T10's own fused list (today's arms, the visual arm cut to 10), ranks past the cut
        cfg = dict(ctx.toml)
        v_k = int(T10_RETRIEVAL["dense_top_k_visual"])
        arms = {
            ARM_DENSE_TEXT: ctx.base[ARM_DENSE_TEXT],
            ARM_DENSE_VISUAL: sorted(ctx.base[ARM_DENSE_VISUAL], key=lambda c: c.rank)[:v_k],
            ARM_FTS: ctx.base[ARM_FTS],
        }
        weights = {
            ARM_DENSE_TEXT: float(cfg_value(cfg, "retrieval.arm_weight_dense_text")),
            ARM_DENSE_VISUAL: float(cfg_value(cfg, "retrieval.arm_weight_dense_visual")),
            ARM_FTS: float(cfg_value(cfg, "retrieval.arm_weight_fts")),
        }
        fused = rrf_fuse(arms, k=int(cfg_value(cfg, "retrieval.rrf_k")), weights=weights)
        cut = int(cfg_value(cfg, "retrieval.fused_top_k"))
        lists["knear_t10"] = [f.chunk_id for f in fused[cut : cut + nmax]]
        if len(lists["knear_t10"]) < nmax:
            flags.append(f"knear_t10_short:{len(lists['knear_t10'])}")
        record["knear_t10_len"] = len(lists["knear_t10"])
        return {"lists": lists, "record": record, "flags": flags}

    reg.register_read_hook("kw", hook, inputs=("kwterms",))

    def slot(list_name: str):
        def fn(ctx: Any, spec: Any) -> list[Any] | None:
            got = ctx.extras.get("kw")
            if got is None or list_name not in got.get("lists", {}):
                return None
            ids = got["lists"][list_name]
            if ids is None:  # fell open: today's AND arm, exactly as production would
                return ctx.base[ARM_FTS]
            return reg.as_arm(list(ids)[: int(spec.params["n"])])

        return fn

    for s in ("llmk", "llmkx", "kwrand", "kflat", "knear_t10"):
        reg.register_slot(f"kw_{s}", slot(s))

    def near_u(ctx: Any, spec: Any) -> list[Any] | None:
        # built only in this lane's capture (the kw hook ran); dense_text ranks D+1..D+N (session 112's KNear definition)
        if not (ctx.extras.get("kw") or {}).get("lists"):
            return None
        dense = sorted(ctx.base[ARM_DENSE_TEXT], key=lambda c: c.rank)
        return reg.as_arm([c.chunk_id for c in dense[D : D + int(spec.params["n"])]])

    reg.register_slot("kw_near_u", near_u)
    slot_of = {
        "LLMK": "kw_llmk",
        "LLMKX": "kw_llmkx",
        "KWRand": "kw_kwrand",
        "KFLAT": "kw_kflat",
        "KNear": "kw_knear_t10",
    }
    for kind in KINDS:
        for n in GRID:
            # PRIMARY: T10's config (rrf_truncate + the image cap), the slot replaced; session 115 L-PF: the pool is
            # PINNED, never inherited from km.toml
            reg.register_arm(
                f"{kind}@{n}",
                dict(PRE_FLIP_POOL),
                slot_of[kind],
                retrieval=T10_RETRIEVAL,
                params={"n": n},
            )
    for kind in KINDS:
        for n in GRID:
            # SECONDARY: U@75 with pool_quota_fts N; KNear = dense ranks 76..75+N (the built-in "near" slot)
            if kind == "KNear":
                reg.register_arm(
                    f"U:KNear@{n}", {**reg.UNION, "pool_quota_fts": n}, "kw_near_u", params={"n": n}
                )
            else:
                reg.register_arm(
                    f"U:{kind}@{n}",
                    {**reg.UNION, "pool_quota_fts": n},
                    slot_of[kind],
                    params={"n": n},
                )


def comparisons() -> list[tuple[str, str, str, str, str, str]]:
    """Every registered comparison (NIT 8), head12 only. PRIMARY vs T10; SECONDARY (U:) vs U."""
    out: list[tuple[str, str, str, str, str, str]] = []
    for n in GRID:
        for base, p in (("T10", ""), ("U", "U:")):
            tag = "" if not p else "U"
            for kind in ("LLMK", "LLMKX", "KWRand", "KFLAT", "KNear"):
                for qs in ("same_all", "cross_all", "displace_en_de", "all"):
                    out.append(
                        (
                            f"KW{tag}_{kind}{n}_vs_{base}_{qs}",
                            f"{p}{kind}@{n}",
                            "head12",
                            base,
                            "head12",
                            qs,
                        )
                    )
            # S1 (depth), S3 (term choice), S4 (tiering) — the pilot's report-only readings
            out.append(
                (
                    f"KW{tag}_LLMK{n}_vs_KNear{n}_same_all",
                    f"{p}LLMK@{n}",
                    "head12",
                    f"{p}KNear@{n}",
                    "head12",
                    "same_all",
                )
            )
            out.append(
                (
                    f"KW{tag}_LLMKX{n}_vs_KNear{n}_cross_all",
                    f"{p}LLMKX@{n}",
                    "head12",
                    f"{p}KNear@{n}",
                    "head12",
                    "cross_all",
                )
            )
            out.append(
                (
                    f"KW{tag}_LLMK{n}_vs_KWRand{n}_same_all",
                    f"{p}LLMK@{n}",
                    "head12",
                    f"{p}KWRand@{n}",
                    "head12",
                    "same_all",
                )
            )
            out.append(
                (
                    f"KW{tag}_LLMK{n}_vs_KFLAT{n}_same_all",
                    f"{p}LLMK@{n}",
                    "head12",
                    f"{p}KFLAT@{n}",
                    "head12",
                    "same_all",
                )
            )
            out.append(
                (
                    f"KW{tag}_LLMKX{n}_vs_LLMK{n}_cross_all",
                    f"{p}LLMKX@{n}",
                    "head12",
                    f"{p}LLMK@{n}",
                    "head12",
                    "cross_all",
                )
            )
    return out


def register_readings(reg: Any) -> None:
    reg.register_question_set("same_all", lambda row: str(row.get("pair")) in SAME)
    reg.register_question_set("cross_all", lambda row: str(row.get("pair")) in CROSS)
    reg.register_question_set("displace_en_de", lambda row: str(row.get("pair")) in DISPLACE)
    for c in comparisons():
        reg.register_comparison(*c)
