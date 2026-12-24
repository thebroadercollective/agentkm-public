"""Bind the d3 trial harnesses to the shared model client (handoff patch 01 of lane d3-harness).

This is the ONE module of the package that imports km.common.llm. It lands with deploy train T2 (lane d3-plumb's
decide() on main), never before: on a tree without that client its imports fail, and ``cli.py run`` refuses.

What it binds (DECIDE-SIGNATURE.md at 583b7e51a): ``LLMClient.decide`` (section 3), ``decide_reading`` (section 5),
``decide_width`` (sections 7 and 9: the tighter of the running dispatcher's cap and the configured cap; a request
above it raises), the question builders (section 2), the three request errors, the identity error and, of the
request errors, the one that means the plane did not answer (DecideUnavailable: a run of it stops a leg) (section 4).
A reading calls decide() itself inside decide_reading and lets every error surface; it never calls
decide_or_fallback (section 7: "An offline harness calls decide() itself").
"""

from __future__ import annotations

from collections.abc import Callable

from d3trials.contract import Plane
from km.common.config import Config, load_config
from km.common.llm import (
    DecideIdentityError,
    DecideRejected,
    DecideResponseError,
    DecideUnavailable,
    LLMClient,
    decide_choice,
    decide_reading,
    decide_width,
    decide_yesno,
)


def real_plane(
    config: Config | None = None,
    *,
    client: LLMClient | None = None,
    status_fetch: Callable[[str], dict | None] | None = None,
    purpose: str = "d3-trial",
) -> Plane:
    """The Plane of a reading. ``client`` and ``status_fetch`` exist for the binding's own probe (a client on a
    mock transport; a stubbed dispatcher status read); a reading passes neither. ``purpose`` tags every gateway-ledger
    record of the client (OI-363: a ContextVar does not reach the harness's worker threads), so the latency of record
    of a reading can be read from the ledger by trial."""
    cfg = config if config is not None else load_config()
    llm = client if client is not None else LLMClient(cfg, purpose=purpose)
    return Plane(
        decide=llm.decide,
        bracket=lambda: decide_reading(cfg),
        width=lambda requested: decide_width(cfg, requested=requested, fetch=status_fetch),
        yesno=decide_yesno,
        choice=decide_choice,
        request_errors=(DecideUnavailable, DecideRejected, DecideResponseError),
        identity_error=DecideIdentityError,
        unavailable_error=DecideUnavailable,
    )
