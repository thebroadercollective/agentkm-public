"""Dispatcher configuration — one spec per vLLM engine, from km.toml and the serve-arrangement record.

WHY per engine (design Rev 4 §0a): each vLLM instance batches its own sequences; total
throughput is maximal when every engine is as full as it has work for and never above its
cap. WHY not admin-editable: admission must never be admin-edited at runtime (owner ruling,
session 50, item 4 = A) — that still stands: the arrangement record is not km.config and no
admin surface writes it.

SUPERSEDED FOR CAPS (post-ING-1 (A), owner R-142-98 / R-136-89; OI-767 first half): "a cap is an
owner-ratified hardware fact in km.toml" no longer holds. A SEQ-CAPPED engine's cap follows the
owner's STATED serve (``km.dispatch.arrangement``): engine-reported max_num_seqs > the record >
km.toml (a maintained FALLBACK, never the source). ``load_dispatch`` stays PURE (a file read, no
network); only the dispatcher injects the engine-reported value (``engine_seqs``).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from km.common.config import DECIDE_ALIAS, Config, system_phase
from km.common.hostprobe import host_ceiling
from km.dispatch.arrangement import (
    CAP_SOURCE_TOML,
    Arrangement,
    arrangement_path,
    load_arrangement,
    resolve_cap,
)

CAPABILITIES = (
    "extract",
    "ocr",
    "generate",
    "embed_text",
    "embed_visual",
    "rerank",
    # The CERTIFIED adjudication weights, served in the RETRIEVAL phase beside km-generate
    # (owner ruling 2026-09-16). Its own capability, not `generate`: the two are different
    # models on different GPUs now (km-generate is the 27B, D-IMPL-288), and a shared
    # capability would let the policy place an adjudication waiter on the generation engine.
    "adjudicate",
    # W8-4 step 1 (OI-382, session 95): the dots OCR bake-off engine. Its OWN capability, not
    # `ocr`: `Scheduler.enqueue` fills an empty waiter engine set with EVERY engine of the
    # capability and the ticketed forward rewrites body["model"] to the admitted endpoint, so a
    # shared `ocr` capability would have placed production OCR pages (model km-ocr) on dots and
    # dots pages on km-ocr — reproduced in eval/reports/session-95/w8-4/step1/
    # probe-placement-capability.txt (the PREREG-oi11 §4b A3 wording was that known-worse).
    "ocr_dots",
    # Session 138 lane L-B (R-138-13, review B-2): the km-verify second opinion. Its OWN capability so no
    # other waiter can ever be placed on it (and it on nothing else).
    "verify",
    # Session 142 lane dispatch-d3 (plan lane F-PLUMB row D3-PL-3; owner R-142-14): the d3 decision engine behind
    # the gateway PATH ROUTE km.common.config.DECIDE_ROUTE_PATH. Its OWN capability, so `Scheduler.enqueue` can
    # never widen another capability's waiter onto it nor a decide waiter onto anything else.
    "decide",
)
#: Capabilities that are ADMITTED — ticketed and counted against their engine's cap — in BOTH dispatcher modes.
#: Every other engine of the retrieval set is observe-only (admission is granted without counting). d3 is one small
#: engine with an OWNER-RULED cap (R-142-14: at most 4 in flight) that is served while the retrieval set is up, so
#: without this its cap would be decoration exactly where it is served. See `DispatchConfig.admits`.
ALWAYS_ADMIT_CAPABILITIES = frozenset({"decide"})
#: A8 / L2: `figure` is a LANE, not decoration. Two edits are needed and both are
#: load-bearing (design §5): without this one `load_dispatch` RAISES on the km-ocr floor
#: `{figure = 2}` and km-dispatch does not start; without `lane_for` the figure stage's
#: captions are admitted in lane `bench` and the new floor protects nothing — silently.
LANES = ("extract", "claim_plane", "ocr", "embed", "figure", "bench")
PLACEMENTS = ("free", "affinity")
#: Session 147 K3 CF-1 (lane L1a, D-2137): the new graph's stages `admit` and `link` are NOT claim-plane stages and
#: take lane `bench` below (their calls are not the phase-resolved claim endpoint's: `link` decides on the
#: adjudication plane's endpoint, `admit`'s default arm is code-only). km.orchestrator.requeue names `link`'s engines
#: per phase; tests/unit/test_requeue_stage_lockstep.py pins both readings.
_CLAIM_PLANE_STAGES = frozenset({"resolve", "relate", "contradict", "regen_pages"})
_INGESTION = frozenset(
    {
        "km-extract-1",
        # The SECOND extract engine — OUT of the served set again since R-146-25 (owner,
        # session 146, 2026-12-06: km-extract-1 is ONE data-parallel engine across both
        # gpu-host GPUs, cap doubled; km-extract-2 left `[hosts.map]`, `[hosts.urls]`,
        # `[dispatch.engines]` and `[extraction].endpoints`), as under OI-434 (session 100,
        # 2026-09-20 .. 2026-10-02); served from R-118-1 (session 118: one engine per gpu-host
        # GPU, cap 16 each) to R-146-25. It STAYS here as phase VOCABULARY only: this set says
        # which phase an alias belongs to — `[hosts.map]` decides what is LOADED, so the
        # dispatcher carries km-extract-2 exactly while km.toml maps it, and the free-placement
        # policy across two engines of one capability stays exercised by the test fixtures.
        "km-extract-2",
        "km-ocr",
        "km-embed-text-ingestion",
        "km-embed-visual-ingestion",
        # W8-4 step 1 (OI-382): the eleventh stable name, served beside the ingestion set for the
        # OCR bake-off (gpu-a, owner placement 2026-09-18; alone on gpu-node-4 since R-118-1, session
        # 118) and in production since the FLIP (D-IMPL-305). Unlisted here it would be skipped by
        # `load_dispatch` and every bake-off arm would run outside the admission plane.
        "km-ocr-dots",
        # VARIANT "both sets" (remainder plan queue item Q25 answered: d3 stays up while the ingestion set is
        # served). ONE engine on ONE host whatever the phase, so ONE alias in both sets — not an -ingestion /
        # -retrieval pair, which exists for the embedders only because their weights are served on different GPUs
        # per phase. Here the admit-mode scheduler caps it like any ingestion engine.
        DECIDE_ALIAS,
    }
)
_RETRIEVAL = frozenset(
    {
        "km-generate",
        "km-rerank",
        "km-embed-text-retrieval",
        "km-embed-visual-retrieval",
        # FIVE engines in the retrieval set since the owner's 2026-09-16 ruling: claim-merge
        # adjudication runs on `km-adjudication` (gpu-b :8001, the certified Qwen3.6-35B
        # weights with the extract endpoints' configuration), never on the generation serve.
        "km-adjudication",
        # Session 138 lane L-B (R-138-13): the admin-only km-verify second opinion — an answer-path tool, so
        # retrieval-phase vocabulary. It has NO GPU unit and no /metrics ([hosts.map] unit `external`, no
        # [hosts.urls] row): the host probe never scrapes it and a down episode clears only on restart.
        "km-verify",
        # Session 142 lane dispatch-d3 (R-142-14): the d3 decision route. Session 143 (lane s143-d3rec, patch 01b;
        # controller decision D-490): queue item Q25 is answered by owner ruling R-143-11 (d3 records beside the
        # INGEST sites during the re-ingest), so the alias is in BOTH sets — see _INGESTION above.
        DECIDE_ALIAS,
    }
)


@dataclass(frozen=True)
class EngineSpec:
    name: str
    gpu: str
    cap: int
    capability: str
    exempt: bool
    floors: dict[str, int] = field(default_factory=dict)
    url: str | None = None
    #: R-134-5 (owner, session 134): when True the dispatcher FORWARDS this engine's
    #: requests DIRECT to its `[hosts.urls]` host with the engine's own bearer key
    #: (KM_ENGINE_API_KEY_<ALIAS>), bypassing the LiteLLM gateway. The engine must serve the
    #: same root/window/served-name as the alias it replaces (the start-up identity check and
    #: the OI-244 fingerprint enforce it). All other engines keep the gateway path.
    direct: bool = False
    #: Post-ING-1 (A): where ``cap`` came from — ``engine`` | ``arrangement`` | ``km.toml`` (km.dispatch.arrangement).
    cap_source: str = CAP_SOURCE_TOML
    #: The record entry's ``stated_at`` when the record was consulted (None = no entry).
    arrangement_stated_at: str | None = None
    #: D-51 A-1: the one-line owner notice when the engine-reported value disagrees with the statement.
    cap_note: str | None = None


#: ``load_dispatch(arrangement=...)`` default: read the record from its path (``arrangement_path``).
FROM_FILE: object = object()


@dataclass(frozen=True)
class DispatchConfig:
    phase: str
    mode: str
    engines: dict[str, EngineSpec]
    poll_s: float
    ticket_ttl_s: float
    liveness_s: float
    hold_s: float
    age_head_s: float
    placement: str
    retry_backoff_s: tuple[float, ...]
    #: C8 (W8-4 step 4.2, owner ruling D-IMPL-297; built under R45). km.toml-only, CODE
    #: default OFF (km.toml ships it ON since R-118-4). ON, a claim-plane CHAT request (model == generate_model()) is no longer pinned to
    #: the served engine: its engine set is left empty and `Scheduler.enqueue` widens it to
    #: every engine of the capability — under FREE placement only; under `affinity` (the
    #: identity-mismatch / recovery-drift pin) the claim plane stays pinned exactly as OFF.
    #: Built as a MEASUREMENT lever; ADOPTED for E-final by owner ruling R-119-4 (session 119,
    #: amending D-IMPL-216 item 2 / D-IMPL-297 row 4.2 by citation) together with the F-15
    #: floor fix R-119-3; R-120-4 (session 120) ruled its SHAPE O2 — a `claim_plane` floor on
    #: EVERY extract engine in `[dispatch.engines]`, pinned by shape in
    #: tests/unit/dispatch/test_config.py. The lever's value and the floors live in km.toml.
    claim_plane_free_placement: bool = False
    #: OI-1323 (c1): a DOWN mark also needs this long since the failure run's first failure with no 2xx from a forward
    #: issued after it (km.dispatch.episodes.Tracker). km.toml ships 30 s; CODE default 0 = today's rule (3 consecutive
    #: counted failures alone). Restart-only.
    down_quiet_s: float = 0.0

    def engine(self, name: str) -> EngineSpec:
        return self.engines[name]

    def admits(self, name: str) -> bool:
        """True when a request for engine ``name`` is ticketed and counted against its cap in THIS process: every
        served engine in admit mode, and an engine of an :data:`ALWAYS_ADMIT_CAPABILITIES` capability in observe
        mode too. False for an engine this phase does not serve."""
        spec = self.engines.get(name)
        if spec is None:
            return False
        return self.mode == "admit" or spec.capability in ALWAYS_ADMIT_CAPABILITIES

    def engines_for(self, capability: str) -> tuple[EngineSpec, ...]:
        return tuple(e for e in self.engines.values() if e.capability == capability)

    @staticmethod
    def lane_for(stage: str | None) -> str:
        if stage in _CLAIM_PLANE_STAGES:
            return "claim_plane"
        if stage in ("extract", "ocr", "embed", "figure"):
            return stage
        return "bench"


def _url(hostport: str | None) -> str | None:
    if not hostport:
        return None
    return hostport if hostport.startswith(("http://", "https://")) else f"http://{hostport}"


def load_dispatch(
    cfg: Config,
    *,
    phase: str | None = None,
    arrangement: Arrangement | None | object = FROM_FILE,
    engine_seqs: dict[str, int] | None = None,
) -> DispatchConfig:
    """The dispatcher's configuration for ``phase`` (default: ``[system].phase``). PURE: no network.

    ``arrangement``: the serve-arrangement record — :data:`FROM_FILE` (default) reads it from ``arrangement_path``
    (a missing file = km.toml fallback; a malformed one RAISES ``ArrangementError``, a ValueError naming the path);
    ``None`` = no record (the dispatcher passes None after it caught a malformed file). ``engine_seqs``: the
    engine-reported max_num_seqs per alias — injected by the dispatcher only (D-51 A-1: it wins over the record)."""
    toml = cfg.toml
    arr: Arrangement | None
    if arrangement is FROM_FILE:
        arr = load_arrangement(arrangement_path(toml))
    else:
        arr = arrangement if isinstance(arrangement, Arrangement) else None
    seqs = engine_seqs or {}
    hosts = toml.get("hosts", {}) or {}
    d = toml.get("dispatch", {}) or {}
    ph = phase or system_phase(cfg)
    served = _INGESTION if ph == "ingestion" else _RETRIEVAL
    specs = d.get("engines", {}) or {}
    ceilings = hosts.get("ceilings", {}) or {}
    urls = hosts.get("urls", {}) or {}
    engines: dict[str, EngineSpec] = {}
    for name, gpu in (hosts.get("map", {}) or {}).items():
        if name not in served:
            continue
        spec = specs.get(name, {}) or {}
        capability = spec.get("capability")
        if capability not in CAPABILITIES:
            raise ValueError(f"[dispatch.engines.{name}] capability must be one of {CAPABILITIES}")
        floors = dict(spec.get("floors", {}) or {})
        for lane in floors:
            if lane not in LANES:
                raise ValueError(f"[dispatch.engines.{name}] floor lane {lane!r} not in {LANES}")
        direct = spec.get("direct", False)
        if not isinstance(direct, bool):
            raise ValueError(f"[dispatch.engines.{name}].direct must be a bool, got {direct!r}")
        engine_url = _url(urls.get(name))
        if name == DECIDE_ALIAS and capability != "decide":
            # Review r1 finding 4: the d3 path route names its engine by the PATH, so this row's capability is the
            # one the route is placed and booked under; any other would also slip past the `direct` refusal below.
            raise ValueError(
                f"[dispatch.engines.{name}] capability must be 'decide' (the d3 path route), got {capability!r}"
            )
        exempt = bool(spec.get("exempt", False))
        if exempt and capability in ALWAYS_ADMIT_CAPABILITIES:
            # Review r1 finding 3: an exempt engine skips its cap, and this capability's cap is owner-ruled
            # (R-142-14: at most 4 in flight) — `exempt = true` would silently unbind it.
            raise ValueError(
                f"[dispatch.engines.{name}].exempt is refused for capability {capability!r}: "
                "its cap is owner-ruled and must bind"
            )
        if direct and capability in ALWAYS_ADMIT_CAPABILITIES:
            # Owner R-142-17: the d3 engine's host is read for IDENTITY only; no decision call ever goes host-direct.
            raise ValueError(
                f"[dispatch.engines.{name}].direct is refused for capability {capability!r}: "
                "decision calls go through the gateway route only"
            )
        if direct and not engine_url:
            raise ValueError(
                f"[dispatch.engines.{name}].direct needs a [hosts.urls] row for {name}"
            )
        # km.toml's cap — the FALLBACK shape (post-ING-1 (A)): an explicit cap wins; otherwise the engine's GPU row
        # in [hosts.ceilings] (owner ruling 2026-08-23, item 4 = A) resolved through the SAME helper the probe uses,
        # and a typo'd ceiling degrades to 8 instead of refusing to serve.
        toml_cap = int(spec["cap"]) if "cap" in spec else host_ceiling(str(gpu), ceilings)
        cap, cap_source, stated_at, note = resolve_cap(
            capability, toml_cap, arr.entry(name) if arr is not None else None, seqs.get(name)
        )
        engines[name] = EngineSpec(
            name=name,
            gpu=str(gpu),
            cap=cap,
            capability=capability,
            exempt=exempt,
            floors=floors,
            url=engine_url,
            direct=direct,
            cap_source=cap_source,
            arrangement_stated_at=stated_at,
            cap_note=note,
        )
    placement = str(d.get("placement", "free"))
    if placement not in PLACEMENTS:
        raise ValueError(f"[dispatch].placement must be one of {PLACEMENTS}")
    cpfp = d.get("claim_plane_free_placement", False)
    if not isinstance(cpfp, bool):
        raise ValueError(f"[dispatch].claim_plane_free_placement must be a bool, got {cpfp!r}")
    dq = d.get("down_quiet_s", 0.0)
    if isinstance(dq, bool) or not isinstance(dq, int | float) or not 0 <= float(dq) < float("inf"):
        raise ValueError(f"[dispatch].down_quiet_s must be a number >= 0, got {dq!r}")
    return DispatchConfig(
        phase=ph,
        mode="admit" if ph == "ingestion" else "observe",
        engines=engines,
        poll_s=float(d.get("poll_s", 30)),
        ticket_ttl_s=float(d.get("ticket_ttl_s", 90)),
        liveness_s=float(d.get("liveness_s", 300)),
        hold_s=float(d.get("hold_s", 900)),
        age_head_s=float(d.get("age_head_s", 1200)),
        placement=placement,
        retry_backoff_s=tuple(float(x) for x in d.get("retry_backoff_s", [3, 10, 30])),
        claim_plane_free_placement=cpfp,
        down_quiet_s=float(dq),
    )


#: OI-590 / R-122-19 (owner, "A"): what km-dispatch HOT-RELOADS in place — each engine's cap, floors and host
#: (its [hosts.map] arbitration unit, its [hosts.urls] address and the R-134-5 ``direct`` routing flag).
#: Post-ING-1 (A): the cap's provenance (``cap_source``, ``arrangement_stated_at``) is part of the cap — a restated
#: serve with an EQUAL number is still a change, so /status never keeps an old source.
HOT_ENGINE_FIELDS = (
    "cap",
    "floors",
    "gpu",
    "url",
    "direct",
    "cap_source",
    "arrangement_stated_at",
)
#: The fields a ROUTINE cap restatement may change (``km dispatch reload --expect-alias``): anything else pending on
#: disk (a gpu/url/direct/floors change — ``direct`` is the gateway bypass) is refused as a routine act.
CAP_FIELDS = frozenset({"cap", "cap_source", "arrangement_stated_at"})
#: Per-engine fields a reload never changes in place: a capability or exemption change re-plumbs admission
#: (tickets carry their engine's exemption from the grant), so it is a restart like adding / removing an engine.
RESTART_ENGINE_FIELDS = ("capability", "exempt")
#: Process-wide fields a reload never changes in place (the ruling covers caps, floors and hosts only).
RESTART_GLOBAL_FIELDS = (
    "phase",
    "mode",
    "poll_s",
    "ticket_ttl_s",
    "liveness_s",
    "hold_s",
    "age_head_s",
    "retry_backoff_s",
    "claim_plane_free_placement",
    "down_quiet_s",
)


def reload_diff(
    old: DispatchConfig, new: DispatchConfig, *, placement_configured: str
) -> tuple[dict[str, dict[str, list]], list[str]]:
    """``(applied, refused)`` for a hot reload (OI-590). PURE.

    ``applied`` = ``{engine: {field: [old, new]}}`` over :data:`HOT_ENGINE_FIELDS` (empty = nothing changed).
    ``refused`` = one reason per change a reload cannot make in place (an engine added or removed, a
    :data:`RESTART_ENGINE_FIELDS` / :data:`RESTART_GLOBAL_FIELDS` change, ``[dispatch].placement`` against the
    LOAD-TIME value — never against an affinity pin this process took itself). Any refusal means NOTHING is
    applied: a half-reloaded dispatcher is worse than a restart."""
    refused: list[str] = []
    added = sorted(set(new.engines) - set(old.engines))
    removed = sorted(set(old.engines) - set(new.engines))
    if added:
        refused.append(f"engine(s) added {added}: a restart (R-122-19)")
    if removed:
        refused.append(f"engine(s) removed {removed}: a restart (R-122-19)")
    for f in RESTART_GLOBAL_FIELDS:
        a, b = getattr(old, f), getattr(new, f)
        if a != b:
            refused.append(f"[dispatch].{f} {a!r} -> {b!r}: restart-only")
    if new.placement != placement_configured:
        refused.append(
            f"[dispatch].placement {placement_configured!r} -> {new.placement!r}: restart-only"
        )
    applied: dict[str, dict[str, list]] = {}
    for name in sorted(set(old.engines) & set(new.engines)):
        o, n = old.engines[name], new.engines[name]
        for f in RESTART_ENGINE_FIELDS:
            if getattr(o, f) != getattr(n, f):
                refused.append(
                    f"[dispatch.engines.{name}].{f} {getattr(o, f)!r} -> {getattr(n, f)!r}: restart-only"
                )
        delta = {
            f: [getattr(o, f), getattr(n, f)]
            for f in HOT_ENGINE_FIELDS
            if getattr(o, f) != getattr(n, f)
        }
        if delta:
            applied[name] = delta
    return applied, refused
