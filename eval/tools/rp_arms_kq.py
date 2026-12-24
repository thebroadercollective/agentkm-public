"""Session 114 lane L-KQ row KQ-3 — the KEYWORD-NEED set's arm ORACLE@5 and its LEG-LEVEL line, registered through the rp_capture
seam (SEAM.txt contract: this plugin NEVER imports its host). REPORT-ONLY instrument arms; no lever.

ORACLE@5  the unit's CODE-held critical term ALONE (search form english) through the leg's own statement and guard
          (``keyword_llm.run_tiered_guarded``, the production statement timeout), top 5, in the keyword slot on T10's config
          (rrf_truncate PINNED + the image cap) — the perfect-term REFERENCE of PREREG-kq §7. A fall-open (timeout / failure) puts
          today's arm in the slot and flags the question (``keyword_llm_fallback:kq_oracle:<reason>``).
LEG-LEVEL (record only, text-free): for the ORACLE term, the frozen LLMKX terms (``kwterms`` input, rp_arms_kw's) and the
          frozen KWRandX terms (``kwrandx`` input, rp_arms_en's), whether the SEED chunk is in that statement's own top 5
          BEFORE the reranker, its rank, and the fall-open reason — separating "the leg missed" from "the reranker dropped
          it" (PREREG-kq §7). The LLMKX / KWRandX statements are re-run here (same terms, same statement, same ordering;
          the LIMIT only truncates it), so a capture pays them twice.
GATED on ``--arm-input kqoracle=<file>`` (rows {qid, need_id, seed_chunk_id, terms}; the term is corpus text -> local-only):
without it the hook returns {} and ORACLE@5 is never built.
"""

from __future__ import annotations

from typing import Any

N = 5
T10_RETRIEVAL = {"dense_top_k_visual": 10}
#: session 115 (controller; L-PF's register_arm refuses an unpinned redesign): ORACLE@5 PINS the PRE-FLIP pool — T10's
#: rrf_truncate — so a later production pool_mode flip (union_quotas) moves no KQ arm.
PRE_FLIP_POOL = {"pool_mode": "rrf_truncate"}
HOOK, INPUT = "kq_oracle", "kqoracle"
#: leg-level lines: name -> (arm input name, row key)
LEGS = (
    ("oracle", INPUT, "terms"),
    ("llmkx", "kwterms", "llmkx"),
    ("kwrandx", "kwrandx", "kwrandx"),
)


def _terms(rows: list[dict[str, Any]]) -> list[Any]:
    from km.retrieval.keyword_llm import Term

    return [
        Term(int(t["concept"]), str(t["form"]), str(t["surface"]), t.get("target")) for t in rows
    ]


def register_arms(reg: Any) -> None:
    from km.retrieval.types import ARM_FTS

    def hook(ctx: Any) -> dict[str, Any]:
        from km.retrieval import keyword_llm as K
        from km.retrieval.keyword_langs import resolve_keyword_plan

        rows = ctx.inputs.get(INPUT)
        if not rows:
            return {}
        qid = str(ctx.q["qid"])
        row = rows.get(qid)
        if row is None:
            return {"flags": ["kqoracle_missing"]}
        seed = str(row["seed_chunk_id"])
        timeout_ms = resolve_keyword_plan(dict(ctx.toml)).llm_statement_timeout_ms
        flags: list[str] = []
        record: dict[str, Any] = {}
        ids: list[Any] | None = None
        for name, inp, key in LEGS:
            src = (ctx.inputs.get(inp) or {}).get(qid) if inp != INPUT else row
            if src is None or not src.get(key):
                record[name] = {"absent": True}
                continue
            res, fail = K.run_tiered_guarded(ctx.conn, _terms(src[key]), N, timeout_ms)
            if res is None:
                record[name] = {"fallback": fail}
                if name == "oracle":
                    flags.append(f"keyword_llm_fallback:kq_oracle:{fail}")
                continue
            top = [str(r["chunk_id"]) for r in res.rows]
            record[name] = {
                "fallback": None,
                "rows": len(top),
                "seed_in_leg_top5": seed in top,
                "seed_rank": top.index(seed) + 1 if seed in top else None,
                # PREREG-kq NIT 3 (session 115): WHICH statement ran — keyword_llm's constant marker
                # ("stored-kw-tv-v1" on km.chunk_kw_tv after 0051, "recompute" on the recompute-only paths)
                "statement": res.statement,
            }
            if name == "oracle":
                ids = [r["chunk_id"] for r in res.rows]
        return {"ids": ids, "flags": flags, "record": record}

    def slot(ctx: Any, spec: Any) -> list[Any] | None:
        got = ctx.extras.get(HOOK)
        if not got or "ids" not in got:
            return None
        if got["ids"] is None:  # fell open: today's arm, exactly as the leg would
            return ctx.base[ARM_FTS]
        return reg.as_arm(list(got["ids"])[: int(spec.params["n"])])

    reg.register_read_hook(HOOK, hook, inputs=(INPUT,))
    reg.register_slot(HOOK, slot)
    reg.register_arm(
        f"ORACLE@{N}", dict(PRE_FLIP_POOL), HOOK, retrieval=T10_RETRIEVAL, params={"n": N}
    )
