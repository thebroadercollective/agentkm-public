"""Session 114 lane L-EN — two arms for the en/ru round, registered through the rp_capture seam (SEAM.txt contract: this
plugin NEVER imports its host; everything arrives on the registrar). REPORT-ONLY: no lever, no verdict.

T10@85    (controller decision D-EN-2, relaying L-DQ's D-DQ-4 "T10@85 pooled"): the SHIPPED rrf_truncate pool with the image
          cap (T10's config) and the fused cut raised to 85 — PREREG-oi341x §C.4's "T10-deeper" arm, third in the pinned
          arm-leave order. Keyword slot = the capture's own today's arm (PRE-FLIP, like T10). By construction its wire's
          first ``fused_top_k`` members are T10's wire.
KWRandX@N (plan review r1 MINOR 1): the TRANSLATED random-words control for LLMKX@N — L-KW's KWRand@N words (3 seeded
          random content tokens of the question) PLUS their keywords-translate-v1 translations into the other pinned
          keyword languages as the SAME concept, through the SAME production tiered statement and guard as LLMKX
          (``keyword_llm.run_tiered_guarded``, the shipped statement timeout), top N, on T10's config. A fall-open (timeout /
          failure) puts today's arm in the slot and flags the question, exactly as KWRand does.

GATED: T10@85 is built only for a qid listed in ``--arm-input t10d=<qid file>``; KWRandX@N only for a qid in
``--arm-input kwrandx=<terms file>`` (rows {qid, qlang, kwrandx: [{concept, form, surface, target}], flags}; question-
derived text -> local-only). Without those inputs every slot returns None and no other capture pays for these arms.
"""

from __future__ import annotations

from typing import Any

GRID = (5, 10, 20, 40)
T10_RETRIEVAL = {"dense_top_k_visual": 10}
#: session 115 L-PF (Fable plan r1 MAJOR 1): T10's pool, PINNED — never inherited from km.toml
PRE_FLIP_POOL = {"pool_mode": "rrf_truncate"}
T10D_RETRIEVAL = {"dense_top_k_visual": 10, "fused_top_k": 85}
HOOK_T10D, INPUT_T10D = "en_t10d", "t10d"
HOOK_KRX, INPUT_KRX = "en_kwrandx", "kwrandx"


def kwrandx_arm_names() -> list[str]:
    return [f"KWRandX@{n}" for n in GRID]


def arm_names() -> list[str]:
    return ["T10@85", *kwrandx_arm_names()]


def register_arms(reg: Any) -> None:
    from km.retrieval.types import ARM_FTS

    def t10d_hook(ctx: Any) -> dict[str, Any]:
        if str(ctx.q["qid"]) not in (ctx.inputs.get(INPUT_T10D) or {}):
            return {}
        return {"on": True}

    def t10d_slot(ctx: Any, _spec: Any) -> list[Any] | None:
        if not (ctx.extras.get(HOOK_T10D) or {}).get("on"):
            return None
        return ctx.base[ARM_FTS]

    def krx_hook(ctx: Any) -> dict[str, Any]:
        rows = ctx.inputs.get(INPUT_KRX)
        if not rows:
            return {}
        row = rows.get(str(ctx.q["qid"]))
        if row is None:
            return {"flags": ["kwrandx_terms_missing"]}
        from km.retrieval import keyword_llm as K
        from km.retrieval.keyword_langs import resolve_keyword_plan

        terms = [
            K.Term(int(t["concept"]), str(t["form"]), str(t["surface"]), t.get("target"))
            for t in row["kwrandx"]
        ]
        flags = [f"kwrandx_input:{f}" for f in row.get("flags", [])]
        timeout_ms = resolve_keyword_plan(dict(ctx.toml)).llm_statement_timeout_ms
        res, failure = K.run_tiered_guarded(ctx.conn, terms, max(GRID), timeout_ms)
        if res is None:
            flags.append(f"keyword_llm_fallback:kwrandx:{failure}")
            return {"ids": None, "flags": flags, "record": {"fallback": failure}}
        return {
            "ids": [r["chunk_id"] for r in res.rows],
            "flags": flags,
            "record": {
                "fallback": None,
                "rows": len(res.rows),
                "candidates": res.n_candidates,
                "n_terms": len(terms),
                "n_translated": sum(1 for t in terms if t.target),
            },
        }

    def krx_slot(ctx: Any, spec: Any) -> list[Any] | None:
        got = ctx.extras.get(HOOK_KRX)
        if not got or "ids" not in got:
            return None
        if got["ids"] is None:  # fell open: today's arm, exactly as KWRand / production would
            return ctx.base[ARM_FTS]
        return reg.as_arm(list(got["ids"])[: int(spec.params["n"])])

    reg.register_read_hook(HOOK_T10D, t10d_hook, inputs=(INPUT_T10D,))
    reg.register_read_hook(HOOK_KRX, krx_hook, inputs=(INPUT_KRX,))
    reg.register_slot("en_t10d", t10d_slot)
    reg.register_slot("en_kwrandx", krx_slot)
    # session 115 L-PF: pool_mode PINNED (a T10-config arm must not follow a flipped km.toml)
    reg.register_arm("T10@85", dict(PRE_FLIP_POOL), "en_t10d", retrieval=T10D_RETRIEVAL)
    for n in GRID:
        reg.register_arm(
            f"KWRandX@{n}",
            dict(PRE_FLIP_POOL),
            "en_kwrandx",
            retrieval=T10_RETRIEVAL,
            params={"n": n},
        )
