"""Bind the property-key legs to the shared model client. THE ONE MODULE of this package that reaches a model.

Everything else in the package runs on an injected :class:`attrkey.planes.Planes`; the tests and the dry run hand
in stubs, so building and testing the kit makes no model call. A live run (the controller's, plan step 5) calls
:func:`real_planes` once.

What it binds, and the rule behind each choice:
  * every call goes through the gateway by a stable name of ``km.common.llm`` and self-admits there (PLANE.05,
    PLANE.06); nothing here calls an engine host;
  * every request busts the response cache (EVAL.18);
  * the two chat calls state thinking OFF through ``thinking_kwargs`` (PLANE.16) at temperature 0;
  * the embedding call sends one request at a time (PLANE.11: one request in flight per embed engine; the client
    batches the inputs of that request);
  * the adjudication engine is the phase-resolved endpoint of the entity plane
    (``km.claims.adjudication.campaign.phase_endpoints``); any phase but retrieval refuses by name, a retrieval
    phase that resolves to more or fewer than one endpoint refuses, and the pack leg's door reads that endpoint's engine-reported weights root against
    ``[adjudication].certified_root`` with the entity plane's own reader (INV.03b; no bypass here);
  * d3 is bound by the d3 trial harness's binding, unchanged (``d3trials.bind.real_plane``): decide() inside the
    decide_reading identity bracket at the width decide_width gives.
The legs fan out with ``km.common.bounded_run`` at a width the operator states and this module checks against the
running dispatcher's cap (PLANE.13).
"""

from __future__ import annotations

from typing import Any

from d3trials.bind import real_plane

from attrkey.legs import LegRefused
from attrkey.planes import Door, Messages, Planes
from km.claims.adjudication import campaign
from km.common import serving
from km.common.bounded_run import default_width
from km.common.config import Config, embed_text_model, load_config
from km.common.llm import LLMClient, thinking_kwargs
from km.orchestrator.outage import Verdict, classify

PURPOSE = "attrkey"
NO_CACHE = {"cache": {"no-cache": True}}
#: the stable name the proposal leg asks (plan A3.2: the generation engine of the retrieval set)
PROPOSE_ALIAS = "km-generate"


class BindRefused(LegRefused):
    """The plane cannot be bound as the plan requires (for example the phase gives no single adjudication engine)."""


def judge_alias(cfg: Config) -> str:
    phase, endpoints = campaign.phase_endpoints(cfg.toml)
    # The phase is refused BY NAME: in ingestion the adjudication plane resolves to [extraction].endpoints, which is
    # ONE alias since R-146-25 (session 146), so the count alone no longer keeps the pack leg off the extract engine.
    if phase != "retrieval":
        raise BindRefused(
            f"the pack leg runs in the retrieval phase only; phase {phase!r} resolves the adjudication plane to "
            f"{endpoints} (the extract set in ingestion)"
        )
    if len(endpoints) != 1:  # never 1 here, so "endpoints" always reads right (0, 2, ...)
        raise BindRefused(
            f"phase 'retrieval' resolves the adjudication plane to {len(endpoints)} endpoints; the pack leg "
            "needs exactly one"
        )
    return str(endpoints[0])


def real_planes(config: Config | None = None, *, client: LLMClient | None = None) -> Planes:
    """The planes of a live run. ``client`` exists for this module's own test (a client on a mock transport)."""
    cfg = config if config is not None else load_config()
    llm = client if client is not None else LLMClient(cfg, purpose=PURPOSE)
    aliases = {"embed": embed_text_model(cfg), "propose": PROPOSE_ALIAS}

    def alias(engine: str) -> str:
        if engine == "judge":
            return judge_alias(cfg)
        if engine == "decide":
            return "km-decide"
        return aliases[engine]

    def embed(texts: list[str]) -> list[list[float]]:
        return llm.embed_texts(texts, extra_body=dict(NO_CACHE))

    def propose(messages: Messages, max_tokens: int) -> str:
        return llm.generate(
            messages,
            model=PROPOSE_ALIAS,
            max_tokens=max_tokens,
            temperature=0.0,
            extra_body={**NO_CACHE, **thinking_kwargs(False)},
        )

    def judge(messages: Messages, max_tokens: int) -> str:
        return llm.generate(
            messages,
            model=judge_alias(cfg),
            max_tokens=max_tokens,
            temperature=0.0,
            extra_body={**NO_CACHE, **thinking_kwargs(False)},
        )

    def identity(engine: str) -> dict[str, Any] | None:
        """The compared fields of the serve identity; None when the engine's weights root cannot be read."""
        rec = serving.engine_serve_identity(
            alias(engine), base_url=cfg.llm_base_url, api_key=cfg.llm_api_key
        )
        if rec is None or rec.get("root") is None:
            return None
        return {f: rec.get(f) for f in serving.SERVE_IDENTITY_COMPARED_FIELDS}

    def cap(engine: str) -> Any:
        return default_width([alias(engine)], dispatch_url=cfg.dispatch_url)

    def door() -> Door:
        ep = judge_alias(cfg)
        certified = str((cfg.toml.get("adjudication") or {}).get("certified_root") or "")
        roots = campaign.read_serve_roots((ep,), base_url=cfg.llm_base_url, api_key=cfg.llm_api_key)
        shown = roots.get(ep, campaign.SERVE_ROOT_UNREADABLE)
        return Door(ok=bool(certified) and shown == certified, shown=shown)

    def is_unavailable(exc: BaseException) -> bool:
        return classify(exc) in (Verdict.OUTAGE, Verdict.TIMEOUT)

    return Planes(
        embed=embed,
        propose=propose,
        judge=judge,
        decide=real_plane(cfg, client=llm, purpose=PURPOSE),
        identity=identity,
        cap=cap,
        door=door,
        is_unavailable=is_unavailable,
        alias=alias,
    )
