"""Session 112 lane L-RP — B1: the FROZEN-CAPTURE driver for the out-of-sample readings on the PK pilot.

PLAN: eval/reports/session-112/lanes/rp/PLAN.txt rev 2 (rows 1-2; Fable r1 folds FR1-1..10; r2 folds 1-5). REPORT-ONLY.
Nothing here writes to ``km``; /ask is never called (it persists a trace); every km read is ``SET TRANSACTION READ ONLY``
+ ``statement_timeout`` with ``current_database()`` asserted; every model call goes through the cache-busted
``_NoCacheLLM`` (asserted, OI-57); the fan-out width comes from ``resolve_fanout_width`` and is logged with the peak
in-flight (OI-390).

``capture``    per question: the dual query embed, the arms in ONE read transaction (dense text / visual, today's FTS
               arm, then every registered read hook), the pools of ``ARMS`` built with production ``rrf_fuse`` +
               ``build_rerank_pool``, then the production rerank stage (``hybrid._rerank_stage``) once per pool. It
               REFUSES before the first call on a km.config / km.toml divergence (PLAN P-I) or when arm T / T10 is not
               today's pool.

Arms (session 112 PLAN rows 1-2): ``T`` today (rrf_truncate); ``U`` union_quotas 75/20/10; ``d25`` union with dense quota
25; ``KRand`` union with the keyword slot filled by 20 seeded random eligible chunks; ``KNear`` union with the keyword slot
filled by dense_text ranks 76-95. ``T10`` today's pool with dense_top_k_visual 10 (a bare-[retrieval] ARM override).
Session 113: the OR-legs arms (K2u, K2q5, K2u-w0) and the ``translate`` subcommand were REMOVED with the or_legs mode
(R-113-3, lane L-KW fold 11 ii); the session-112 frozen captures that carry them stay readable by rp_readings.
Session 113 (fold 6): the arms, the keyword-slot sources and the read hooks live in a REGISTRY
(``register_arm`` / ``register_slot`` / ``register_read_hook``); a lane adds its arms in its own ``rp_arms_<lane>.py``
plugin (discovered by glob, handed a ``Registrar``), never by editing this file. ``--arms`` reranks a subset; the other pools are recorded unreranked (``pools_only``), and every row carries
``arm_ranks`` (chunk -> {base arm: own rank}). KRand / KNear members are
passed AS THE ARM_FTS ARM into ``rrf_fuse`` — ``build_rerank_pool`` filters the fused list, so a member absent from it
would vanish (FR1-9).

Output (``capture``): JSONL, one row per question — ``qid``, ``pair``, ``qlang``, ``flags``, ``chunks`` {chunk_id: doc, doc_id, char_start,
char_end, language, kind} for every pooled chunk (``doc`` = the manifest path — the gold frame), ``base_arm_sizes``,
and per arm ``wire`` (pool ids in the order sent), ``reranked`` [[chunk_id, score]], ``tau``, ``identity``. No corpus
text, but manifest document PATHS — so the capture ``--out`` is REFUSED outside a local-only/
directory; the committed record is the step report (counts + sha256). The read connection runs REPEATABLE READ
(production's snapshot rule) and a KNear slot short of 20 flags the question (``knear_short``).
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import random
import sys
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

__all__ = [
    "ARMS",
    "PINNED_KEYWORD_LANGUAGES",
    "BUILTIN_ARMS",
    "READ_HOOKS",
    "READ_HOOK_INPUTS",
    "SLOTS",
    "ArmSpec",
    "ReadContext",
    "Registrar",
    "SlotContext",
    "arm_spec",
    "load_plugins",
    "register_arm",
    "register_read_hook",
    "register_slot",
    "arm_cfg",
    "build_pools",
    "capture_one",
    "config_parity",
]

#: The PREREG pin (PLAN P-J / FR1-1): R-110-4's ruled four, ``keyword_languages_extra`` ABSENT.
PINNED_KEYWORD_LANGUAGES: tuple[str, ...] = ("en", "ru", "zh", "es")
UNION = {"pool_mode": "union_quotas"}
KNEAR_RANKS = (76, 95)  # 1-based inclusive: dense_text ranks outside the dense quota 75
KRAND_N = 20


# ---------------------------------------------------------------------------
# the ARMS REGISTRY seam (session 113 fold 6): arms, keyword-slot sources and read hooks are REGISTERED BY FUNCTION, so
# a lane adds arms in its OWN plugin file (``eval/tools/rp_arms_<lane>.py``, discovered by glob at import) and never
# edits a shared dict literal. Contract (eval/reports/session-113/lanes/kw/SEAM.txt): a plugin defines
# ``register_arms(reg)`` (and/or rp_readings' ``register_readings(reg)``) and NEVER imports this module (run as
# ``__main__`` this file would be a second module copy and the plugin would register into the wrong one).
# ---------------------------------------------------------------------------


class ArmSpec(NamedTuple):
    """One arm. ``ARMS[name][0]`` / ``[1]`` keep meaning (redesign overrides, keyword-slot source)."""

    redesign: dict[str, Any]
    slot: str
    #: bare ``[retrieval]`` ARM overrides (km.toml is never edited) — mirrored into RETRIEVAL_OVERRIDES
    retrieval: dict[str, Any] | None = None
    #: the fts (keyword-slot) arm's RRF weight override; None = the config's retrieval.arm_weight_fts
    fts_weight: float | None = None
    #: per-arm parameters handed to the slot source (e.g. a KNear@N's dense ranks)
    params: dict[str, Any] | None = None


@dataclass
class SlotContext:
    """What a keyword-slot source sees: the base arms, the KRand ids, every read hook's output. (``legs_arm`` is kept for
    signature compatibility only: the OR-legs slot was removed in session 113 and it is always None.)"""

    base: Mapping[str, list[Any]]
    legs_arm: list[Any] | None
    rand_ids: list[Any]
    extras: Mapping[str, Any] = field(default_factory=dict)


@dataclass
class ReadContext:
    """What a read hook sees, INSIDE the capture's one READ ONLY / REPEATABLE READ transaction (``conn``)."""

    conn: Any
    toml: Mapping[str, Any]
    q: Mapping[str, Any]
    nq: str
    qlang: str
    base: Mapping[str, list[Any]]
    llm: Any
    #: ``--arm-input NAME=PATH`` frozen per-question inputs: NAME -> {qid: row}
    inputs: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    #: the question's embeddings: {"text": ..., "visual": ...} (a deeper dense read needs them)
    vectors: Mapping[str, Any] = field(default_factory=dict)


#: slot source: (ctx, spec) -> the ArmCandidate list passed AS THE ARM_FTS ARM into rrf_fuse, or None = the arm is not
#: built for this question
SlotFn = Callable[[SlotContext, ArmSpec], "list[Any] | None"]
#: read hook: ctx -> a mapping stored under ``extras[<hook name>]``. Reserved keys: ``flags`` (list[str], appended to the
#: row's flags) and ``record`` (TEXT-FREE, stored in the row's ``plugin_records[<hook name>]``)
ReadHookFn = Callable[[ReadContext], Mapping[str, Any]]

#: arm -> ArmSpec (a bare ``(redesign, slot)`` 2-tuple is accepted and normalised by ``arm_spec``)
ARMS: dict[str, Any] = {}
#: arm -> bare ``[retrieval]`` overrides (an ARM override only; km.toml is never edited) — filled by register_arm
RETRIEVAL_OVERRIDES: dict[str, dict[str, Any]] = {}
SLOTS: dict[str, SlotFn] = {}
READ_HOOKS: dict[str, ReadHookFn] = {}
#: hook name -> the ``--arm-input`` NAMES it reads (a NAME no hook declares is REFUSED by cmd_capture)
READ_HOOK_INPUTS: dict[str, tuple[str, ...]] = {}


def register_arm(
    name: str,
    redesign: Mapping[str, Any] | None = None,
    slot: str = "today",
    *,
    retrieval: Mapping[str, Any] | None = None,
    fts_weight: float | None = None,
    params: Mapping[str, Any] | None = None,
) -> ArmSpec:
    """Register one arm; a duplicate name REFUSES (two lanes must never silently shadow each other), and so does a
    redesign dict that does not PIN ``pool_mode`` (session 115 L-PF: an unpinned arm follows whatever km.toml ships)."""
    if name in ARMS:
        raise ValueError(f"arm {name!r} is already registered")
    missing = [k for k in REQUIRED_REDESIGN_KEYS if k not in (redesign or {})]
    if missing:
        raise ValueError(
            f"arm {name!r} does not pin {missing} in its redesign dict — it would inherit km.toml's shipped value "
            "(pin 'rrf_truncate' for a today / T10-config arm, 'union_quotas' for a union arm)"
        )
    spec = ArmSpec(
        copy.deepcopy(dict(redesign or {})),
        slot,
        copy.deepcopy(dict(retrieval)) if retrieval else None,
        fts_weight,
        copy.deepcopy(dict(params)) if params else None,
    )
    ARMS[name] = spec
    if spec.retrieval:
        RETRIEVAL_OVERRIDES[name] = copy.deepcopy(spec.retrieval)
    return spec


def register_slot(name: str, fn: SlotFn) -> None:
    if name in SLOTS:
        raise ValueError(f"slot source {name!r} is already registered")
    SLOTS[name] = fn


def register_read_hook(name: str, fn: ReadHookFn, *, inputs: tuple[str, ...] = ()) -> None:
    """``inputs`` = the ``--arm-input`` NAMES the hook reads from ``ReadContext.inputs`` (declared, so an input no hook
    reads is refused rather than recorded with a sha and silently ignored)."""
    if name in READ_HOOKS:
        raise ValueError(f"read hook {name!r} is already registered")
    READ_HOOKS[name] = fn
    READ_HOOK_INPUTS[name] = tuple(inputs)


def declared_inputs() -> set[str]:
    return {n for names in READ_HOOK_INPUTS.values() for n in names}


def arm_spec(arm: str) -> ArmSpec:
    """The arm's spec; a bare ``(redesign, slot)`` 2-tuple (a test's monkeypatch) normalises to the defaults."""
    got = ARMS[arm]
    return got if isinstance(got, ArmSpec) else ArmSpec(*got)


def _as_arm(ids: list[Any]) -> list[Any]:
    from km.retrieval.types import ArmCandidate

    return [ArmCandidate(chunk_id=c, score=1.0 / (i + 1), rank=i + 1) for i, c in enumerate(ids)]


class Registrar:
    """The object a plugin's ``register_arms(reg)`` receives (the plugin never imports this module)."""

    register_arm = staticmethod(register_arm)
    register_slot = staticmethod(register_slot)
    register_read_hook = staticmethod(register_read_hook)
    as_arm = staticmethod(_as_arm)
    ArmSpec = ArmSpec
    SlotContext = SlotContext
    ReadContext = ReadContext
    UNION = UNION
    KNEAR_RANKS = KNEAR_RANKS


def near_ids(base: Mapping[str, list[Any]], ranks: tuple[int, int] = KNEAR_RANKS) -> list[Any]:
    """dense_text ranks ``ranks`` (1-based inclusive) of the base arm, in rank order."""
    from km.retrieval.types import ARM_DENSE_TEXT

    lo, hi = ranks
    return [c.chunk_id for c in sorted(base[ARM_DENSE_TEXT], key=lambda c: c.rank)[lo - 1 : hi]]


def _slot_today(ctx: SlotContext, _spec: ArmSpec) -> list[Any] | None:
    from km.retrieval.types import ARM_FTS

    return ctx.base[ARM_FTS]


def _slot_rand(ctx: SlotContext, _spec: ArmSpec) -> list[Any] | None:
    return _as_arm(ctx.rand_ids)


def _slot_near(ctx: SlotContext, spec: ArmSpec) -> list[Any] | None:
    lo, hi = (spec.params or {}).get("ranks", KNEAR_RANKS)
    return _as_arm(near_ids(ctx.base, (int(lo), int(hi))))


#: slot sources: "today" (production FTS arm), "rand" (20 seeded random
#: eligible), "near" (dense_text ranks ``params["ranks"]``, default KNEAR_RANKS 76-95)
register_slot("today", _slot_today)
register_slot("rand", _slot_rand)
register_slot("near", _slot_near)

#: session 114 (R-114-4 flipped km.toml keyword_mode to llm_terms; SESSION-PLAN §5 NIT 9): T / T10 are the PRE-FLIP keyword
#: arm and say so with an explicit ARM override (km.toml is never edited). Nothing on the capture's pool / rerank path reads
#: keyword_mode (T's keyword slot is the capture's own hybrid.fts_arm, slot "today") — the override makes arm_cfg(toml, "T")
#: resolve what the arm IS, so no reader of the arm config can mistake it for the shipped leg.
PRE_FLIP_KEYWORD = {"keyword_mode": "today", "pool_mode": "rrf_truncate"}
#: session 115 (lane L-PF row 1a, Fable plan r1 MAJOR 1): every arm PINS its pool_mode. arm_cfg overlays only the arm's
#: own redesign keys on km.toml, so an unpinned arm INHERITS the shipped pool_mode and would silently become a union pool
#: under a pre-flip name the moment R-POOL flips km.toml (lane probe p08: 27 of 61 arms). register_arm refuses it.
REQUIRED_REDESIGN_KEYS = ("pool_mode",)

# the session-112 arms — registration order = the former dict literal's order, so every iteration order is unchanged
register_arm("T", PRE_FLIP_KEYWORD)
register_arm("U", UNION)
register_arm("d25", {**UNION, "pool_quota_dense_text": 25})
# (the or_legs family K2u / K2q5 / K2u-w0 was here; REMOVED in session 113 with the mode, R-113-3)
register_arm("KRand", UNION, "rand")
register_arm("KNear", UNION, "near")
# R-110-8's image-slot cap as an ARM override: today's pool with dense_top_k_visual 10. R-110-8 is APPLIED on both config
# paths since session 112 (km.toml [retrieval] dense_top_k_visual = 10), so T and T10 resolve the SAME pool on the
# instrument path today; cmd_capture's config_parity refusal (PARITY_KEYS carries retrieval.dense_top_k_visual) is what
# asserts km.config agrees before any capture. A BARE [retrieval] key, so it rides RETRIEVAL_OVERRIDES, never km.toml.
register_arm("T10", PRE_FLIP_KEYWORD, retrieval={"dense_top_k_visual": 10})

#: the BUILT-IN registries, snapshotted BEFORE any plugin loads (seam review r1 MINOR 4): the host's own tests restore
#: from these, so a lane's plugin can never redden them
BUILTIN_ARMS: dict[str, Any] = dict(ARMS)
BUILTIN_RETRIEVAL_OVERRIDES: dict[str, dict[str, Any]] = copy.deepcopy(RETRIEVAL_OVERRIDES)
BUILTIN_SLOTS: dict[str, SlotFn] = dict(SLOTS)
BUILTIN_READ_HOOKS: dict[str, ReadHookFn] = dict(READ_HOOKS)
BUILTIN_READ_HOOK_INPUTS: dict[str, tuple[str, ...]] = dict(READ_HOOK_INPUTS)
#: every plugin module that registered, in load order (the capture report records it)
PLUGINS_LOADED: list[str] = []


def load_plugins(
    host: str = "register_arms", registrar: Any = Registrar, directory: Path | None = None
) -> list[str]:
    """Import every ``rp_arms_*.py`` in ``directory`` (default: beside this file; sorted by name) and call its ``host``
    function with ``registrar``; returns the module names that registered (a plugin without ``host`` is skipped)."""
    import importlib

    here = Path(directory) if directory is not None else Path(__file__).resolve().parent
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    loaded: list[str] = []
    for f in sorted(here.glob("rp_arms_*.py")):
        fn = getattr(importlib.import_module(f.stem), host, None)
        if fn is not None:
            fn(registrar)
            loaded.append(f.stem)
    if registrar is Registrar:
        PLUGINS_LOADED.extend(loaded)
    return loaded


#: PLAN P-I: the retrieval keys /ask reads through km.config and every instrument reads from km.toml.
PARITY_KEYS = (
    "retrieval.fused_top_k",
    "retrieval.dense_top_k_text",
    "retrieval.dense_top_k_visual",
    "retrieval.fts_top_k",
    "retrieval.rerank_keep_top",
    "retrieval.rrf_k",
    "retrieval.arm_weight_dense_text",
    "retrieval.arm_weight_dense_visual",
    "retrieval.arm_weight_fts",
    "retrieval.hnsw_ef_search",
    "retrieval.hnsw_iterative_scan",
)


class CaptureRefused(RuntimeError):
    """A pre-condition of the PREREG does not hold; nothing was captured."""


# ---------------------------------------------------------------------------
# pure pieces
# ---------------------------------------------------------------------------


def arm_cfg(toml: Mapping[str, Any], arm: str) -> dict[str, Any]:
    """km.toml (as the instruments read it) with ONLY the arm's ``[retrieval.redesign]`` keys laid over."""
    cfg = copy.deepcopy(dict(toml))
    red = dict(cfg.setdefault("retrieval", {}).get("redesign", {}) or {})
    red.update(copy.deepcopy(ARMS[arm][0]))
    cfg["retrieval"]["redesign"] = red
    cfg["retrieval"].update(copy.deepcopy(RETRIEVAL_OVERRIDES.get(arm, {})))
    return cfg


def config_parity(toml: Mapping[str, Any], seeded: Mapping[str, Any]) -> dict[str, Any]:
    """PLAN P-I: every PARITY_KEYS value /ask would read (km.config when seeded) equals km.toml's."""
    from km.common.config import cfg_value

    rows = {}
    for key in PARITY_KEYS:
        t = cfg_value(dict(toml), key, None)
        equal = key not in seeded or json.dumps(t) == json.dumps(seeded[key])
        rows[key] = {"km_toml": t, "km_config": seeded.get(key, "<not seeded>"), "equal": equal}
    return {"all_equal": all(r["equal"] for r in rows.values()), "keys": rows}


def today_refusal(toml: Mapping[str, Any]) -> str | None:
    """Arm T is "today" only while km.toml carries no redesign lever that moves it (Fable branch r1 NIT 6): refuse
    unless T resolves to pool_mode rrf_truncate AND takes its keyword slot from the "today" source.

    Session 114 (R-114-4): the keyword slot of T/T10 is the capture's OWN ``hybrid.fts_arm`` call (``_slot_today``),
    which never reads ``keyword_mode`` — so a shipped ``llm_terms`` does not move T and is not refused here. After that
    flip T/T10 name the PRE-FLIP keyword arm and the plugin's LLMK arms carry the shipped one."""
    from km.retrieval.pool import POOL_MODE_RRF_TRUNCATE, pool_mode

    # Session 115 L-PF (Fable plan r1 MAJOR 1): EVERY registered arm must pin pool_mode (an arm planted in ARMS past
    # register_arm's refusal is still caught here), and every arm whose NAME promises today's pool (T, T10, T10@<n>) must
    # pin rrf_truncate — so a flipped km.toml (R-POOL) moves no arm and the capture still runs.
    for arm in ARMS:
        pinned = arm_spec(arm).redesign.get("pool_mode")
        if pinned is None:
            return f"arm {arm} does not pin pool_mode — it would follow km.toml's shipped value"
        if (arm in ("T", "T10") or arm.startswith("T10@")) and pinned != POOL_MODE_RRF_TRUNCATE:
            return f"arm {arm} pins pool_mode {pinned!r}, not {POOL_MODE_RRF_TRUNCATE!r} — not today's pool"
    for arm in ("T", "T10"):
        cfg = arm_cfg(toml, arm)
        if pool_mode(cfg) != POOL_MODE_RRF_TRUNCATE:
            return f"arm {arm} resolves pool_mode {pool_mode(cfg)!r}, not {POOL_MODE_RRF_TRUNCATE!r} — not today's pool"
        slot = arm_spec(arm).slot
        if slot != "today":
            return f"arm {arm} takes its keyword slot from {slot!r}, not 'today' — not today's pool"
    return None


def text_path_refusal(path: Path, what: str) -> str | None:
    """A text- or doc-path-bearing output must live under a local-only/ directory (NIT 10; gitignored)."""
    if "local-only" not in Path(path).parts:
        return f"{what} {path} carries corpus text or document paths — write it under a local-only/ directory"
    return None


def knear_flags(base_sizes: Mapping[str, int]) -> list[str]:
    """NIT 5: the KNear slot needs dense_text ranks 76-95; a short dense arm (an ef_search shortfall) flags."""
    need = KNEAR_RANKS[1]
    got = int(base_sizes.get("dense_text", 0))
    return [f"knear_short:{max(0, got - KNEAR_RANKS[0] + 1)}"] if got < need else []


def _rng(qid: str, tag: str) -> random.Random:
    return random.Random(int(hashlib.sha256(f"{tag}|{qid}".encode()).hexdigest()[:16], 16))


def krand_ids(qid: str, universe: list[str], exclude: set[str], n: int = KRAND_N) -> list[str]:
    """n seeded random eligible chunk ids, none already in ``exclude`` (deterministic per qid)."""
    pool = [c for c in universe if c not in exclude]
    return _rng(qid, "krand").sample(pool, min(n, len(pool)))


def build_pools(
    toml: Mapping[str, Any],
    base: Mapping[str, list[Any]],
    *,
    rand_ids: list[Any],
    extras: Mapping[str, Any] | None = None,
    legs_arm: list[Any] | None = None,
) -> dict[str, list[Any]]:
    """arm -> the rerank pool (chunk ids, WIRE order = the fused order build_rerank_pool keeps).

    ``base`` = {dense_text, dense_visual, fts} ArmCandidate lists (fts = today's production FTS arm). ``legs_arm`` is
    accepted for signature compatibility and must be None (the OR-legs slot was removed). ``extras`` = the read
    hooks' outputs by hook name (the registered slot sources read them). An arm whose slot source returns None is not
    built for this question."""
    from km.common.config import cfg_value
    from km.retrieval.fuse import rrf_fuse
    from km.retrieval.pool import build_rerank_pool
    from km.retrieval.types import ARM_DENSE_TEXT, ARM_DENSE_VISUAL, ARM_FTS

    if legs_arm is not None:
        raise ValueError("legs_arm: the OR-legs slot was removed in session 113 (R-113-3)")
    ctx = SlotContext(base=base, legs_arm=None, rand_ids=rand_ids, extras=dict(extras or {}))
    out: dict[str, list[Any]] = {}
    for arm in ARMS:
        spec = arm_spec(arm)
        slot_arm = SLOTS[spec.slot](ctx, spec)
        if slot_arm is None:
            continue
        cfg = arm_cfg(toml, arm)
        # the visual arm at THIS arm's depth: under hnsw strict_order the depth-10 arm is the first 10 rows of the
        # depth-50 one at the same ef_search (max(120, 100, v) = 120 either way) — R1LIVE's argument
        v_k = int(cfg_value(cfg, "retrieval.dense_top_k_visual"))
        visual = sorted(base[ARM_DENSE_VISUAL], key=lambda c: c.rank)[:v_k]
        arms = {ARM_DENSE_TEXT: base[ARM_DENSE_TEXT], ARM_DENSE_VISUAL: visual}
        arms[ARM_FTS] = slot_arm
        weights = {
            ARM_DENSE_TEXT: float(cfg_value(cfg, "retrieval.arm_weight_dense_text")),
            ARM_DENSE_VISUAL: float(cfg_value(cfg, "retrieval.arm_weight_dense_visual")),
            ARM_FTS: float(spec.fts_weight)
            if spec.fts_weight is not None
            else float(cfg_value(cfg, "retrieval.arm_weight_fts")),
        }
        fused = rrf_fuse(arms, k=int(cfg_value(cfg, "retrieval.rrf_k")), weights=weights)
        out[arm] = [f.chunk_id for f in build_rerank_pool(fused, arms, cfg)]
    return out


# ---------------------------------------------------------------------------
# one question (every side effect injected, so the composition is testable offline)
# ---------------------------------------------------------------------------


def capture_one(
    q: Mapping[str, Any],
    *,
    toml: Mapping[str, Any],
    read: Callable[[Mapping[str, Any], None], dict[str, Any]],
    rerank: Callable[[str, list[Any], Mapping[str, Any]], dict[str, Any]],
    rerank_arms: frozenset[str] | None = None,
    translation: None = None,
) -> dict[str, Any]:
    """``read(q, None)`` -> {base, rand_ids, extras, chunks, texts...} (the one READ ONLY txn); ``rerank(arm, pool,
    read_out)`` -> {reranked, tau, identity} (the production rerank stage). Returns the row. ``translation`` is kept
    for signature compatibility and must be None (the OR-legs translations were removed in session 113)."""
    if translation is not None:
        raise ValueError(
            "translation: the OR-legs translations were removed in session 113 (R-113-3)"
        )
    flags: list[str] = []
    got = read(q, None)
    base_sizes = {str(a): len(v) for a, v in got["base"].items()}
    flags += knear_flags(base_sizes)
    extras = got.get("extras") or {}
    for hook in sorted(extras):
        flags += list((extras[hook] or {}).get("flags") or [])
    pools = build_pools(
        toml,
        got["base"],
        rand_ids=got["rand_ids"],
        extras=extras,
    )
    arms: dict[str, Any] = {}
    pools_only: dict[str, list[str]] = {}
    for arm, pool in pools.items():
        if rerank_arms is not None and arm not in rerank_arms:
            pools_only[arm] = [str(c) for c in pool]  # built on the same read, NOT reranked
            continue
        rr = rerank(arm, pool, got)
        arms[arm] = {
            "wire": [str(c) for c in pool],
            "reranked": [[str(c), float(s)] for c, s in rr["reranked"]],
            "tau": rr["tau"],
            "identity": rr["identity"],
        }
    return {
        "qid": q["qid"],
        "pair": q.get("pair"),
        "qlang": got.get("qlang"),
        "flags": flags,
        "base_arm_sizes": base_sizes,
        "chunks": got["chunks"],
        "arms": arms,
        "pools_only": pools_only,
        "arm_ranks": arm_ranks(got["base"]),
        # read hooks' TEXT-FREE records (the key is ABSENT when no hook recorded one: s112-arm rows are unchanged)
        **_plugin_records(extras),
    }


def _plugin_records(extras: Mapping[str, Any]) -> dict[str, Any]:
    recs = {
        h: e["record"] for h, e in sorted(extras.items()) if (e or {}).get("record") is not None
    }
    return {"plugin_records": recs} if recs else {}


def arm_ranks(base: Mapping[str, list[Any]]) -> dict[str, dict[str, int]]:
    """chunk_id -> {base arm: its OWN rank} over the full-depth base arms (dense_text 100, dense_visual 50, today's fts)
    — which arm found a chunk, and where (the owner's T10 question: found ONLY by dense_visual at rank 11-50?)."""
    out: dict[str, dict[str, int]] = {}
    for arm, cands in base.items():
        for c in cands:
            out.setdefault(str(c.chunk_id), {})[str(arm)] = int(c.rank)
    return out


# ---------------------------------------------------------------------------
# live wiring (not executed by the build lane; exercised to its first plane call by the live rehearsal)
# ---------------------------------------------------------------------------


def _engine(dsn: str):
    from sqlalchemy import create_engine

    url = dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    return create_engine(url, pool_pre_ping=True)


def _read_only(conn, expect_db: str) -> None:
    """READ ONLY in the SQL itself + a statement timeout; asserts the database NAME too (NIT 9)."""
    from sqlalchemy import text

    conn.execute(text("SET TRANSACTION READ ONLY"))
    conn.execute(text("SET LOCAL statement_timeout = '30s'"))
    db = conn.execute(
        text("SELECT current_database(), current_setting('transaction_read_only')")
    ).one()
    if db[1] != "on":
        raise CaptureRefused(f"transaction not read-only: {tuple(db)!r}")
    if db[0] != expect_db:
        raise CaptureRefused(f"current_database() {db[0]!r} != --expect-db {expect_db!r}")


def _seeded_config(engine, expect_db: str) -> dict[str, Any]:
    from sqlalchemy import bindparam, text

    with engine.connect() as conn:
        _read_only(conn, expect_db)
        rows = conn.execute(
            text("SELECT key, value FROM km.config WHERE key IN :k").bindparams(
                bindparam("k", expanding=True)
            ),
            {"k": list(PARITY_KEYS)},
        ).all()
        conn.rollback()
    return {r[0]: r[1] for r in rows}


def _no_cache_llm():
    from km.common.llm import LLMClient
    from km.evalx.adapters_live_claims import _NoCacheLLM

    llm = _NoCacheLLM(LLMClient())
    if type(llm).__name__ != "_NoCacheLLM":
        raise CaptureRefused("refusing to call the gateway without cache busting (OI-57)")
    return llm


def _width(toml: Mapping[str, Any], aliases: list[str], requested: int | None) -> tuple[int, dict]:
    from km.evalx.adapters_live_retrieval import resolve_fanout_width

    k, caps, mode = resolve_fanout_width(aliases, dict(toml), requested)
    return k, {"k": k, "caps": caps, "dispatcher_mode": mode, "requested": requested}


def _arm_input_paths(specs: list[str]) -> list[tuple[str, str]]:
    out = []
    for spec in specs:
        name, sep, path = spec.partition("=")
        if not sep or not name or not path:
            raise CaptureRefused(f"--arm-input {spec!r} is not NAME=PATH")
        out.append((name, path))
    return out


def parse_arm_inputs(specs: list[str]) -> dict[str, dict[str, Any]]:
    """``--arm-input NAME=PATH`` -> {NAME: {qid: row}} (a duplicate NAME refuses)."""
    out: dict[str, dict[str, Any]] = {}
    for name, path in _arm_input_paths(specs):
        if name in out:
            raise CaptureRefused(f"--arm-input {name!r} given twice")
        out[name] = {str(r["qid"]): r for r in _read_jsonl(Path(path))}
    return out


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cmd_capture(args: argparse.Namespace) -> int:  # noqa: PLR0915 - one driver, one place
    import os

    from oi341_pool_build import chunk_records, eligible_chunk_ids

    from km.common.config import embed_text_model, embed_visual_model, load_config
    from km.evalx.adapters_live_retrieval import assert_rerank_root
    from km.ingest.embed import visual_dim
    from km.retrieval.hybrid import (
        RERANK_MODEL,
        _chunk_languages,
        _chunk_texts,
        _rerank_stage,
        dense_text_arm,
        dense_visual_arm,
        fts_arm,
        set_retrieval_session,
    )
    from km.retrieval.pool import pool_identity
    from km.retrieval.qlang import detect_query_language, normalize_query
    from km.retrieval.types import ARM_DENSE_TEXT, ARM_DENSE_VISUAL, ARM_FTS

    guard = text_path_refusal(args.out, "capture --out")
    if guard:
        raise CaptureRefused(guard)
    # before any DB / model touch: an input no registered read hook reads is refused (seam review r1 MINOR 3)
    arm_inputs = parse_arm_inputs(args.arm_input or [])
    undeclared = sorted(set(arm_inputs) - declared_inputs())
    if undeclared:
        raise CaptureRefused(
            f"--arm-input {undeclared} is read by no registered read hook (declared: {sorted(declared_inputs())})"
        )
    toml = load_config().toml
    engine = _engine(os.environ["KM_DATABASE_URL"])
    parity = config_parity(toml, _seeded_config(engine, args.expect_db))
    if not parity["all_equal"]:
        raise CaptureRefused(
            f"km.config / km.toml diverge (PLAN P-I): {json.dumps(parity['keys'], default=str)}"
        )
    refusal = today_refusal(toml)
    if refusal:
        raise CaptureRefused(refusal)
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    sha_to_path = {e["sha256"]: e.get("path") for e in manifest.get("files", []) if e.get("sha256")}
    llm = _no_cache_llm()
    k, fan = _width(
        toml,
        [embed_text_model(toml), embed_visual_model(toml), RERANK_MODEL],
        args.fanout_k,
    )
    with engine.connect() as conn:
        _read_only(conn, args.expect_db)
        universe = eligible_chunk_ids(conn)
        conn.rollback()
    lock, infl = threading.Lock(), {"now": 0, "peak": 0}
    roots: list[str] = []

    def read(q: Mapping[str, Any], _unused: None = None) -> dict[str, Any]:
        nq, qlang = normalize_query(q["query"]), detect_query_language(q["query"])
        qv_t = llm.embed_texts([nq])[0]
        qv_v = llm.embed_texts([nq], model=embed_visual_model(toml), dimensions=visual_dim(toml))[0]
        with engine.connect() as raw:
            # production pins REPEATABLE READ so every arm read and the text fetch share ONE snapshot (NIT 5)
            conn = raw.execution_options(isolation_level="REPEATABLE READ")
            _read_only(conn, args.expect_db)
            set_retrieval_session(conn, toml)
            base = {
                ARM_DENSE_TEXT: dense_text_arm(conn, toml, qv_t),
                ARM_DENSE_VISUAL: dense_visual_arm(conn, toml, qv_v),
                ARM_FTS: fts_arm(conn, toml, nq, qlang=qlang),
            }
            taken = {str(c.chunk_id) for a in base.values() for c in a}
            rand = [uuid.UUID(c) for c in krand_ids(str(q["qid"]), universe, taken)]
            # registered read hooks (plugins), in name order, inside the SAME snapshot
            rctx = ReadContext(
                conn=conn,
                toml=toml,
                q=q,
                nq=nq,
                qlang=qlang,
                base=base,
                llm=llm,
                inputs=arm_inputs,
                vectors={"text": qv_t, "visual": qv_v},
            )
            extras = {h: dict(READ_HOOKS[h](rctx)) for h in sorted(READ_HOOKS)}
            pools = build_pools(toml, base, rand_ids=rand, extras=extras)
            ids = sorted({c for p in pools.values() for c in p}, key=str)
            texts, langs = _chunk_texts(conn, ids), _chunk_languages(conn, ids)
            recs = chunk_records(conn, [str(c) for c in ids])
            conn.rollback()
        chunks = {
            cid: {
                "doc": sha_to_path.get(str(r.get("sha256") or "")),
                "doc_id": r["doc_id"],
                "char_start": int(r["char_start"]),
                "char_end": int(r["char_end"]),
                "language": r["language"],
                "kind": r["kind"],
            }
            for cid, r in recs.items()
        }
        return {
            "qlang": qlang,
            "nq": nq,
            "base": base,
            "rand_ids": rand,
            "extras": extras,
            "chunks": chunks,
            "texts": texts,
            "langs": langs,
        }

    def rerank(arm: str, pool: list[Any], got: Mapping[str, Any]) -> dict[str, Any]:
        from km.retrieval.types import FusedCandidate

        pool_f = [FusedCandidate(chunk_id=c, rrf_score=0.0, arm_ranks={}) for c in pool]
        with lock:
            infl["now"] += 1
            infl["peak"] = max(infl["peak"], infl["now"])
        try:
            st = _rerank_stage(
                llm, toml, got["nq"], got["qlang"], pool_f, got["texts"], got["langs"]
            )
        finally:
            with lock:
                infl["now"] -= 1
        stamp = st.rerank_model or {}
        with lock:
            roots.append(str(stamp.get("model_root")))
        assert_rerank_root(roots[0], stamp.get("model_root"))
        return {
            "reranked": [(r.chunk_id, r.rerank_score) for r in st.reranked],
            "tau": st.tau,
            "identity": {
                x: stamp.get(x) for x in ("model_root", "template_sha256", "tau", "query_mode")
            },
        }

    rerank_arms = frozenset(a for a in args.arms.split(",") if a) if args.arms else None
    if rerank_arms is not None and not rerank_arms <= set(ARMS):
        raise CaptureRefused(f"--arms {sorted(rerank_arms - set(ARMS))} not in {sorted(ARMS)}")
    queries = _read_jsonl(args.queries)
    print(f"rp_capture capture: fanout {json.dumps(fan)}", file=sys.stderr, flush=True)
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=k) as ex:
        rows = list(
            ex.map(
                lambda q: capture_one(
                    q,
                    toml=toml,
                    read=read,
                    rerank=rerank,
                    rerank_arms=rerank_arms,
                ),
                queries,
            )
        )
    flagged = {r["qid"]: r["flags"] for r in rows if r["flags"]}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8"
    )
    report = {
        "fanout": {**fan, "peak_in_flight_rerank": infl["peak"]},
        "cache_busting": "_NoCacheLLM asserted",
        "config_parity": parity["all_equal"],
        "rerank_roots": sorted(set(roots)),
        "rerank_calls": len(roots),
        "questions": len(rows),
        "arms": sorted({a for r in rows for a in r["arms"]}),
        "pools_only_arms": sorted({a for r in rows for a in r.get("pools_only", {})}),
        "base_arm_sizes_min": {
            a: min(r["base_arm_sizes"][a] for r in rows)
            for a in (rows[0]["base_arm_sizes"] if rows else {})
        },
        "flagged": flagged,
        "seconds": round(time.time() - t0, 1),
        "out_sha256": _sha(args.out),
        "inputs_sha256": {
            "queries": _sha(args.queries),
            **{f"arm_input:{n}": _sha(Path(p)) for n, p in _arm_input_paths(args.arm_input or [])},
        },
        # session 115 L-PF (Fable plan r1 MINOR 2): which pool production SHIPPED at capture time + the km.toml bytes
        **pool_identity(toml),
        **({"arm_plugins": list(PLUGINS_LOADED)} if PLUGINS_LOADED else {}),
        **({"arm_inputs_declared": sorted(declared_inputs())} if READ_HOOK_INPUTS else {}),
    }
    args.report.write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"questions": len(rows), "flagged": len(flagged), "rerank_calls": len(roots)}))
    return 4 if flagged and not args.allow_flagged else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("capture")
    c.add_argument("--queries", type=Path, required=True)
    c.add_argument("--manifest", type=Path, required=True)
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--report", type=Path, required=True)
    c.add_argument("--fanout-k", type=int, default=None)
    c.add_argument("--expect-db", default="km")
    c.add_argument("--allow-flagged", action="store_true")
    c.add_argument(
        "--arm-input",
        action="append",
        metavar="NAME=PATH",
        help="a frozen per-question JSONL input for a registered read hook (keyed by qid); repeatable",
    )
    c.add_argument(
        "--arms",
        default=None,
        help="comma list of arms to RERANK (default all); the others' pools are recorded unreranked (pools_only)",
    )
    args = ap.parse_args(argv)
    try:
        return cmd_capture(args)
    except CaptureRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2


#: plugin arms / slots / read hooks (eval/tools/rp_arms_*.py), registered once the module's own names all exist
load_plugins()


if __name__ == "__main__":
    # seam review r1 NIT 5: a plugin that imported the host created a SECOND module copy and registered into it
    if "rp_capture" in sys.modules:
        raise SystemExit(
            "REFUSED: a plugin imported rp_capture (the host); plugins receive a Registrar and never import it"
        )
    raise SystemExit(main())
