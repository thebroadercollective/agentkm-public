"""Session 113 lane L-DQ — the DEPTH arms as an rp_capture / rp_readings PLUGIN (seam: eval/reports/session-113/lanes/kw/SEAM.txt).

PLAN: eval/reports/session-113/lanes/dq/PLAN.txt (rev 1.1 + the Fable plan-review r1 folds, REPORT "BUILD"). REPORT-ONLY:
no lever, no verdict, no ``km.strata_gates`` row. This file NEVER imports rp_capture / rp_readings (the seam contract).

GATED: every arm here is built ONLY when the capture runs with ``--arm-input dq=<queries file>`` and the question's qid is
in that file — otherwise the read hook does nothing, every slot returns None and no other lane's capture pays for the deep
reads or reranks these arms.

Reads (all inside the capture's ONE READ ONLY / REPEATABLE READ transaction, on the capture's own query vectors — a single
embedding per question serves every arm; PLAN P3 b):
  prod     the host's base read (km.toml as shipped: dense_top_k_text 100, visual 10, ef 120 by production's own max)
  auto120  dense_top_k_text 120 at production's auto-ef (max(120, 120, 10) = 120) — the deployable read of a quota-120 flip
  auto150  dense_top_k_text 150 at production's auto-ef 150 — the deployable read of a quota-150 flip (fold 3)
  deep     dense_top_k_text 225 with hnsw_ef_search PINNED at 400 (D-DQ-1; shallower cuts are exact prefixes, PLAN P4 a)
The fts arm is the host's (ef does not touch it). After the deep reads the hook RESTORES the production session ef, so any
later read hook sees the session the host set.

Arms (pools built by PRODUCTION rrf_fuse + build_rerank_pool under each arm's TRUE config, in :func:`build_true_pools`):
  U75e / U95e / U120e / U150e   union_quotas at pool_quota_dense_text q on the deep read     (the depth grid)
  d25e      union quota 25 on the deep read                                                 (shallow known-worse)
  R150e     U75e's members + 75 SEEDED RANDOM eligible chunks (outside every read's members)  (enlargement floor)
  G150e     U75e's members + deep dense ranks 151-225 (size-matched to U150e)                (the SKIP-RANK control, D-DQ-5)
  U95a / U120a / U150a  union quota q at the PRODUCTION read for that depth (prod / auto120 / auto150) — the deployable arm
            a flip at q would run WITHOUT raising hnsw_ef_search (fold 3: U@qe vs U@qa decides the flip's ef item)
The host arms T10 (shipped) and U (union 75 on the prod read) are the baselines.

PASS-THROUGH (why the host config of these arms looks odd): the seam lets a plugin replace only the keyword SLOT of the
host's fusion, never its dense arms, so each arm's true pool is built here (above) and handed to the host AS the slot arm
under a pass-through config — union_quotas with the dense / visual / kg quotas 0, the slot quota PASS_N (fts_top_k raised to
match as an ARM override) and the dense RRF weights 0. The host's fusion then keeps exactly the slot's members in exactly
the slot's order, so the WIRE the reranker sees = the true pool in its true fused order; tests pin that identity
(tests/unit/eval_tools/test_rp_arms_dq.py) and the capture's reproduction step re-derives every pool from the recorded reads.
"""

from __future__ import annotations

import copy
import hashlib
import random
import threading
import uuid
from collections.abc import Mapping
from typing import Any

HOOK = "dq"
INPUT = "dq"
PASS_N = 1000
EF_PINNED = 400
DEEP_TOP_K = 225
GRID = (75, 95, 120, 150)
SHALLOW = 25
R_EXTRA = 75
G_RANKS = (151, 225)
UNION = {"pool_mode": "union_quotas"}

#: arm -> (read key, pool_quota_dense_text) for the plain union arms; R150e / G150e are built from U75e
UNION_ARMS: dict[str, tuple[str, int]] = {
    **{f"U{q}e": ("deep", q) for q in GRID},
    "d25e": ("deep", SHALLOW),
    "U95a": ("prod", 95),
    "U120a": ("auto120", 120),
    "U150a": ("auto150", 150),
}
PASS_ARMS: tuple[str, ...] = (*UNION_ARMS, "R150e", "G150e")
#: read key -> bare [retrieval] overrides (None = km.toml as shipped)
READS: dict[str, dict[str, int] | None] = {
    "prod": None,
    "auto120": {"dense_top_k_text": 120},
    "auto150": {"dense_top_k_text": 150},
    "deep": {"dense_top_k_text": DEEP_TOP_K, "hnsw_ef_search": EF_PINNED},
}
PASS_REDESIGN = {
    **UNION,
    "pool_quota_dense_text": 0,
    "pool_quota_dense_visual": 0,
    "pool_quota_fts": PASS_N,
    "pool_quota_kg": 0,
}
PASS_RETRIEVAL = {
    "fts_top_k": PASS_N,
    "arm_weight_dense_text": 0.0,
    "arm_weight_dense_visual": 0.0,
}


def read_cfg(toml: Mapping[str, Any], read: str) -> dict[str, Any]:
    """km.toml with the read's bare [retrieval] overrides (never written anywhere)."""
    cfg = copy.deepcopy(dict(toml))
    cfg["retrieval"].update(copy.deepcopy(READS[read] or {}))
    return cfg


def true_cfg(toml: Mapping[str, Any], arm: str) -> dict[str, Any]:
    """The config the arm REPRESENTS (what a flip would deploy): its read's overrides + union_quotas at its quota."""
    read, q = UNION_ARMS[arm]
    cfg = read_cfg(toml, read)
    red = dict(cfg["retrieval"].get("redesign") or {})
    red.update({**UNION, "pool_quota_dense_text": q})
    cfg["retrieval"]["redesign"] = red
    return cfg


def _arm(ids: list[str]) -> list[Any]:
    from km.retrieval.types import ArmCandidate

    return [
        ArmCandidate(chunk_id=uuid.UUID(str(c)), score=1.0 / (i + 1), rank=i + 1)
        for i, c in enumerate(ids)
    ]


def build_true_pools(
    toml: Mapping[str, Any],
    reads: Mapping[str, Mapping[str, list[str]]],
    fts: list[str],
    r150_rand: list[str],
) -> dict[str, list[str]]:
    """arm -> the true pool (chunk ids as str, fused order) from the RECORDED reads (ids in rank order per read and arm),
    the host's fts ids (rank order) and R150e's recorded random members. Pure: production rrf_fuse + build_rerank_pool."""
    from km.common.config import cfg_value
    from km.retrieval.fuse import rrf_fuse
    from km.retrieval.pool import build_rerank_pool
    from km.retrieval.types import ARM_DENSE_TEXT, ARM_DENSE_VISUAL, ARM_FTS

    out: dict[str, list[str]] = {}
    for arm, (read, _q) in UNION_ARMS.items():
        cfg = true_cfg(toml, arm)
        v_k = int(cfg_value(cfg, "retrieval.dense_top_k_visual"))
        arms = {
            ARM_DENSE_TEXT: _arm(list(reads[read]["dense_text"])),
            ARM_DENSE_VISUAL: _arm(list(reads[read]["dense_visual"])[:v_k]),
            ARM_FTS: _arm(list(fts)),
        }
        weights = {
            ARM_DENSE_TEXT: float(cfg_value(cfg, "retrieval.arm_weight_dense_text")),
            ARM_DENSE_VISUAL: float(cfg_value(cfg, "retrieval.arm_weight_dense_visual")),
            ARM_FTS: float(cfg_value(cfg, "retrieval.arm_weight_fts")),
        }
        fused = rrf_fuse(arms, k=int(cfg_value(cfg, "retrieval.rrf_k")), weights=weights)
        out[arm] = [str(f.chunk_id) for f in build_rerank_pool(fused, arms, cfg)]
    base75 = out["U75e"]
    out["R150e"] = base75 + [c for c in r150_rand if c not in set(base75)]
    lo, hi = G_RANKS
    tail = [c for c in list(reads["deep"]["dense_text"])[lo - 1 : hi] if c not in set(base75)]
    out["G150e"] = base75 + tail
    return out


_UNIVERSE: list[str] | None = None
_UNIVERSE_LOCK = threading.Lock()


def _universe(conn) -> list[str]:
    global _UNIVERSE
    with _UNIVERSE_LOCK:
        if _UNIVERSE is None:
            from oi341_pool_build import eligible_chunk_ids

            _UNIVERSE = [str(c) for c in eligible_chunk_ids(conn)]
        return _UNIVERSE


def r150_draw(qid: str, universe: list[str], exclude: set[str], n: int = R_EXTRA) -> list[str]:
    """n seeded random eligible chunk ids outside ``exclude`` (seed "r150|<qid>"). Drawn ONCE at capture time and
    RECORDED — a later reproduction compares against the recorded members, never a redraw (fold 7)."""
    rng = random.Random(int(hashlib.sha256(f"r150|{qid}".encode()).hexdigest()[:16], 16))
    pool = [c for c in universe if c not in exclude]
    return rng.sample(pool, min(n, len(pool)))


def short_read_flags(reads: Mapping[str, Mapping[str, Any]], toml: Mapping[str, Any]) -> list[str]:
    """A read shorter than its own requested depth is a flag (an hnsw.max_scan_tuples shortfall), never silent."""
    from km.common.config import cfg_value

    flags = []
    for read, r in reads.items():
        want = int(cfg_value(read_cfg(toml, read), "retrieval.dense_top_k_text"))
        if len(r["dense_text"]) < want:
            flags.append(f"dq_short:{read}:{len(r['dense_text'])}<{want}")
    return flags


def read_hook(ctx: Any) -> dict[str, Any]:
    """The deep / auto-ef reads + every true pool, recorded TEXT-FREE (ids, ranks, efs, the query vectors)."""
    qid = str(ctx.q["qid"])
    if qid not in (ctx.inputs.get(INPUT) or {}):
        return {}
    from km.retrieval.hybrid import dense_text_arm, dense_visual_arm, set_retrieval_session
    from km.retrieval.types import ARM_DENSE_TEXT, ARM_DENSE_VISUAL, ARM_FTS

    def ids(cands: list[Any]) -> list[str]:
        return [str(c.chunk_id) for c in sorted(cands, key=lambda c: c.rank)]

    reads: dict[str, dict[str, Any]] = {
        "prod": {
            "dense_text": ids(ctx.base[ARM_DENSE_TEXT]),
            "dense_visual": ids(ctx.base[ARM_DENSE_VISUAL]),
            "ef": None,
        }
    }
    vt, vv = ctx.vectors["text"], ctx.vectors["visual"]
    for read in ("auto120", "auto150", "deep"):
        cfg = read_cfg(ctx.toml, read)
        ef = set_retrieval_session(ctx.conn, cfg)
        reads[read] = {
            "dense_text": ids(dense_text_arm(ctx.conn, cfg, vt)),
            "dense_visual": ids(dense_visual_arm(ctx.conn, cfg, vv)),
            "ef": ef,
        }
    reads["prod"]["ef"] = set_retrieval_session(
        ctx.conn, ctx.toml
    )  # RESTORE production's session ef
    fts = ids(ctx.base[ARM_FTS])
    taken = set(fts) | {
        c for r in reads.values() for a in ("dense_text", "dense_visual") for c in r[a]
    }
    rand = r150_draw(qid, _universe(ctx.conn), taken)
    pools = build_true_pools(ctx.toml, reads, fts, rand)
    record = {
        "reads": reads,
        "fts": fts,
        "r150_rand": rand,
        "pools": pools,
        "vectors": {"text": list(vt), "visual": list(vv)},
    }
    return {"flags": short_read_flags(reads, ctx.toml), "record": record, "pools": pools}


def register_arms(reg: Any) -> None:
    def slot(ctx: Any, spec: Any) -> list[Any] | None:
        pools = (ctx.extras.get(HOOK) or {}).get("pools")
        if not pools:
            return None  # gated off: no --arm-input dq row for this question
        return reg.as_arm([uuid.UUID(c) for c in pools[spec.params["arm"]]])

    reg.register_slot("dq_pass", slot)
    reg.register_read_hook(HOOK, read_hook, inputs=(INPUT,))
    for arm in PASS_ARMS:
        reg.register_arm(
            arm,
            dict(PASS_REDESIGN),
            "dq_pass",
            retrieval=dict(PASS_RETRIEVAL),
            fts_weight=1.0,
            params={"arm": arm},
        )


#: the arms the readings read, and the >12-above-tau question set of each (the Ushuf rule, over each arm's own set)
READ_ARMS = ("T10", "U", "U75e", "U95e", "U120e", "U150e", "U95a", "U120a", "U150a")


def _gt12(arm: str):
    def pred(row: Mapping[str, Any]) -> bool:
        rec = row["arms"].get(arm)
        if rec is None:
            return False
        return sum(1 for _c, s in rec["reranked"] if float(s) >= float(rec["tau"])) > 12

    return pred


#: (name, arm_a, sel_a, arm_b, sel_b, question set) — PLAN row 2, the review folds applied
COMPARISONS_DQ: tuple[tuple[str, str, str, str, str, str], ...] = (
    # DEPTH (primary; same pinned ef, exact prefixes)
    *(
        (f"DQ_DEPTH_U{q}e_vs_U75e_{s}", f"U{q}e", sel, "U75e", sel, "all")
        for q in (95, 120, 150)
        for s, sel in (("h12", "head12"), ("df38", "docfirst38"))
    ),
    # STACK (each stage vs the one before)
    ("DQ_STACK_U120e_vs_U95e_h12", "U120e", "head12", "U95e", "head12", "all"),
    ("DQ_STACK_U150e_vs_U120e_h12", "U150e", "head12", "U120e", "head12", "all"),
    # SELECT (the selection lever's own contrast at each end)
    ("DQ_SELECT_U75e_df38_vs_h12", "U75e", "docfirst38", "U75e", "head12", "all"),
    ("DQ_SELECT_U150e_df38_vs_h12", "U150e", "docfirst38", "U150e", "head12", "all"),
    # EF (the ef move alone, at depth 75)
    ("DQ_EF_U75e_vs_U_h12", "U75e", "head12", "U", "head12", "all"),
    ("DQ_EF_U75e_vs_U_df38", "U75e", "docfirst38", "U", "docfirst38", "all"),
    # AUTOEF (fold 3: the pinned-ef reading vs the deployable auto-ef arm at the SAME depth — decides the flip's ef item)
    *(
        (f"DQ_AUTOEF_U{q}e_vs_U{q}a_{s}", f"U{q}e", sel, f"U{q}a", sel, "all")
        for q in (95, 120, 150)
        for s, sel in (("h12", "head12"), ("df38", "docfirst38"))
    ),
    # POOL / DEPLOY (against the SHIPPED pool T10)
    ("DQ_POOL_U_vs_T10_h12", "U", "head12", "T10", "head12", "all"),
    ("DQ_POOL_UDF_vs_T10_h12", "U", "docfirst38", "T10", "head12", "all"),
    *(
        (f"DQ_DEPLOY_U{q}{k}_vs_T10_{s}", f"U{q}{k}", sel, "T10", "head12", "all")
        for q in (95, 120, 150)
        for k in ("e", "a")
        for s, sel in (("h12", "head12"), ("df38", "docfirst38"))
    ),
    # KNOWN-WORSE
    ("DQ_KW_d25e_vs_U75e_h12", "d25e", "head12", "U75e", "head12", "all"),
    ("DQ_KW_R150e_vs_U75e_h12", "R150e", "head12", "U75e", "head12", "all"),
    ("DQ_KW_R150e_vs_U75e_df38", "R150e", "docfirst38", "U75e", "docfirst38", "all"),
    ("DQ_KW_U150e_vs_G150e_h12", "U150e", "head12", "G150e", "head12", "all"),
    ("DQ_KW_U150e_vs_G150e_df38", "U150e", "docfirst38", "G150e", "docfirst38", "all"),
    *(
        (f"DQ_KW_U{q}e_h12_vs_ushuf", f"U{q}e", "head12", f"U{q}e", "ushuf12", f"dq_gt12_U{q}e")
        for q in GRID
    ),
)


def register_readings(reg: Any) -> None:
    for arm in READ_ARMS:
        reg.register_question_set(f"dq_gt12_{arm}", _gt12(arm))
    for row in COMPARISONS_DQ:
        reg.register_comparison(*row)
