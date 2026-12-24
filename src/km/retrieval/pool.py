"""The rerank pool — which fused candidates the reranker scores (session 111, redesign row 1).

RD REDESIGN-PLAN rev 3 A.2 / owner ruling R-110-15. Today the pool is the RRF head
``fused[:retrieval.fused_top_k]``: fusion ADDS each arm's vote, so a same-language chunk (dense +
keyword votes) out-ranks a cross-language one (dense vote only) and the pool's MEMBERSHIP is
decided by cross-arm votes (OI-500). ``union_quotas`` changes membership only: each arm admits
its OWN top-``quota`` by its OWN rank, the union is deduplicated, and fusion keeps ORDERING (the
pool is the fused list filtered to the members), so the fused-before-rerank reading is unchanged.

Lever: ``[retrieval.redesign] pool_mode`` — km.toml-only (the ``retrieval.redesign.`` subtree is
in ``ADMIN_EDITABLE_EXCLUDE_PREFIXES`` since session 111 step 0). ABSENT == ``rrf_truncate`` ==
today's slice, byte for byte. Quotas live beside it (``pool_quota_<arm>``) and are read ONLY in
``union_quotas``; their code defaults are the ruled 75 / 20 / 10 and a reserved knowledge-graph
slot at 0 (lane r3 plugs its arm in as ``arms[ARM_KG]``). The 75 is an IN-SAMPLE fit (RD A.2).
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from km.common.config import DEFAULT_TOML, cfg_value
from km.retrieval.types import (
    ARM_DENSE_TEXT,
    ARM_DENSE_VISUAL,
    ARM_FTS,
    ARM_KG,
    ArmCandidate,
    FusedCandidate,
)

POOL_MODE_RRF_TRUNCATE = "rrf_truncate"
POOL_MODE_UNION_QUOTAS = "union_quotas"
POOL_MODES = frozenset({POOL_MODE_RRF_TRUNCATE, POOL_MODE_UNION_QUOTAS})

_PREFIX = "retrieval.redesign."


@dataclass(frozen=True)
class PoolSource:
    """One arm's claim on the pool: its quota key, the quota's code default, and the arm's own
    depth key (``None`` for an arm with no configured depth — the KG arm defines its own)."""

    arm: str
    quota_key: str
    default_quota: int
    top_k_key: str | None


POOL_SOURCES: tuple[PoolSource, ...] = (
    PoolSource(ARM_DENSE_TEXT, _PREFIX + "pool_quota_dense_text", 75, "retrieval.dense_top_k_text"),
    PoolSource(ARM_FTS, _PREFIX + "pool_quota_fts", 20, "retrieval.fts_top_k"),
    PoolSource(
        ARM_DENSE_VISUAL, _PREFIX + "pool_quota_dense_visual", 10, "retrieval.dense_top_k_visual"
    ),
    PoolSource(ARM_KG, _PREFIX + "pool_quota_kg", 0, None),
)

#: The arm DEPTH keys a quota is bounded by. They are admin-editable while the quotas are km.toml-only, so the admin
#: config PUT resolves the pool levers on the merged view whenever one of these is written (OI-533, session 116 lane FX).
POOL_DEPTH_KEYS: frozenset[str] = frozenset(
    s.top_k_key for s in POOL_SOURCES if s.top_k_key is not None
)


def pool_mode(cfg: dict) -> str:
    """The configured pool mode; an unknown value fails loud (a typo must not run dark)."""
    mode = cfg_value(cfg, _PREFIX + "pool_mode", default=POOL_MODE_RRF_TRUNCATE)
    if mode not in POOL_MODES:
        raise ValueError(f"{_PREFIX}pool_mode={mode!r} — must be one of {sorted(POOL_MODES)}")
    return str(mode)


def resolved_quotas(cfg: dict) -> dict[str, int]:
    """Per-arm quotas for ``union_quotas``: int >= 0, and never above the arm's own depth."""
    out: dict[str, int] = {}
    for src in POOL_SOURCES:
        q = cfg_value(cfg, src.quota_key, default=src.default_quota)
        if isinstance(q, bool) or not isinstance(q, int) or q < 0:
            raise ValueError(f"{src.quota_key}={q!r} — must be an int >= 0")
        if src.top_k_key is not None:
            top_k = int(cfg_value(cfg, src.top_k_key))
            if q > top_k:
                raise ValueError(
                    f"{src.quota_key}={q} exceeds {src.top_k_key}={top_k}: the arm can never "
                    "fill that quota, so the pool would silently be smaller than configured"
                )
        out[src.arm] = q
    return out


def resolve_pool_levers(cfg: dict) -> tuple[str, dict[str, int]]:
    """Resolve the pool levers — the mode and the quotas — for km-api's BOOT check (OI-500).

    Per ask the quotas are read only under ``union_quotas``, and ``pool_mode`` was reached at boot only through
    ``keyword_mode = "or_legs"``, so a mistyped value ran dark until the day of a flip and then failed every /ask.

    Under ``union_quotas`` this IS :func:`resolved_quotas` (the /ask path's own check, code defaults included). Under
    ``rrf_truncate`` (the lever dark) only the quota keys the operator EXPLICITLY SET are checked — type and the bound
    against the arm's depth — so a bad value still refuses start, while a code default is never bounded against a
    depth it does not yet act on (session 113 Fable r1 MINOR 1: a km.toml ``dense_top_k_visual`` below the default
    10 must not refuse boot on a key nobody wrote). The returned quotas are the defaults overlaid by the set keys.
    The depth bound reads the SAME config the caller passes: km-api boot calls it on km.toml AND, when the DB is
    readable, on the km.config-merged view (OI-533 complement); the admin config PUT calls it on the merged view the PUT
    would produce. Raises ``ValueError`` exactly as
    :func:`pool_mode` / :func:`resolved_quotas` do. Key NAMES are not checked (the redesign subtree is open)."""
    mode = pool_mode(cfg)
    if mode == POOL_MODE_UNION_QUOTAS:
        return mode, resolved_quotas(cfg)
    out: dict[str, int] = {}
    for src in POOL_SOURCES:
        q = cfg_value(cfg, src.quota_key, default=None)
        if q is None:
            out[src.arm] = src.default_quota
            continue
        if isinstance(q, bool) or not isinstance(q, int) or q < 0:
            raise ValueError(f"{src.quota_key}={q!r} — must be an int >= 0")
        if src.top_k_key is not None:
            top_k = int(cfg_value(cfg, src.top_k_key))
            if q > top_k:
                raise ValueError(
                    f"{src.quota_key}={q} exceeds {src.top_k_key}={top_k}: the arm can never "
                    "fill that quota, so the pool would silently be smaller than configured"
                )
        out[src.arm] = q
    return mode, out


def build_rerank_pool(
    fused: list[FusedCandidate],
    arms: dict[str, list[ArmCandidate]],
    cfg: dict,
    *,
    quota_override: dict[str, int] | None = None,
) -> list[FusedCandidate]:
    """The candidates the reranker scores, in fused (RRF) order. ``quota_override`` (K3 lane L7, H-MAP): an arm's quota
    from another lever than its ``pool_quota_<arm>`` key (the map arm's [graph.retrieval].map_quota takes the KG slot
    it supersedes, DESIGN-KG 5.4); None = today's call."""
    if pool_mode(cfg) == POOL_MODE_RRF_TRUNCATE:
        return fused[: int(cfg_value(cfg, "retrieval.fused_top_k"))]
    quotas = resolved_quotas(cfg)
    if quota_override:
        quotas = {**quotas, **quota_override}
    members: set = set()
    for arm_name, quota in quotas.items():
        if quota == 0:
            continue
        if arm_name not in arms:
            raise ValueError(
                f"{_PREFIX}pool_quota_{arm_name}={quota} but the '{arm_name}' arm did not run — "
                "a quota for an absent arm is a configuration error, not an empty arm"
            )
        # The arm's OWN order: ArmCandidate.rank (1-based). Never another arm's rank or a vote.
        ranked = sorted(arms[arm_name], key=lambda c: c.rank)
        members.update(c.chunk_id for c in ranked[:quota])
    return [f for f in fused if f.chunk_id in members]


def pool_trace_params(cfg: dict, *, quota_override: dict[str, int] | None = None) -> dict:
    """The trace's ``stages.fusion_params`` additions: EMPTY in the default mode (byte-identical
    traces), else the mode, the resolved quotas (with the ask's ``quota_override``, as the pool applied them) and — so
    a replay needs no config — nothing else."""
    mode = pool_mode(cfg)
    if mode == POOL_MODE_RRF_TRUNCATE:
        return {}
    quotas = resolved_quotas(cfg)
    if quota_override:
        quotas = {**quotas, **quota_override}
    return {"pool_mode": mode, "pool_quotas": quotas}


def pool_identity(cfg: dict, toml_path: Path | None = None) -> dict:
    """Which pool production SHIPPED when a measurement ran (session 115 lane L-PF, Fable plan r1 MINOR 2).

    ``shipped_pool_mode`` = :func:`pool_mode` of ``cfg`` (the km.toml the caller read); ``km_toml_path`` = the km.toml FILE
    ``load_config`` reads (``toml_path``, default ``KM_TOML`` or the repo's km.toml) and ``km_toml_sha256`` its sha256
    (``None`` when absent) — the path names WHICH file (a surge / L-CT variant copy vs the shipped one).
    Stamped into the rp_capture report and the km-eval report header so a post-flip capture whose pre-flip arms are pinned
    ``rrf_truncate`` can never be mistaken for production (the surge driver's ``variant_toml_sha256`` posture)."""
    path = toml_path if toml_path is not None else Path(os.environ.get("KM_TOML") or DEFAULT_TOML)
    sha = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    return {"shipped_pool_mode": pool_mode(cfg), "km_toml_path": str(path), "km_toml_sha256": sha}
