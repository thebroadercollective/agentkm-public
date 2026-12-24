"""THE RE-SERVE GUARD OF A LONG DRIVE: THE STATEMENT AND THE GATEWAY ROUTE (OI-1320; owner R-147-285 Q3, PLANE.24).

The old guard read each ENGINE's identity at both ends of a leg (``/v1/models``, ``/version``, ``/metrics`` off the
engine host). R-147-263 forbids that read and R-147-264 makes the model the owner's statement. The owner chose
(R-147-285 Q3) a guard that needs no host: at both ends of each step compare

* the STATED entry (``km.common.modelmap.stated``: root, served name, window, when it was stated) and
* the GATEWAY's OWN ROUTE RECORD for the endpoint (``api_base`` + upstream served name from ``/model/info``, read
  from the gateway only, ``km.common.serving.gateway_alias_routes``) — never the engine it names.

A reading (:func:`read_reading`) is None when nothing is stated (refuse: nothing to hold the run to). Within one
reading, a stated served name that differs from the route's is a MISMATCH (:func:`mismatches`). Between two readings,
any compared field that moved, a restatement included, is a CHANGE (:func:`changes`); a route unread at either end is
UNREAD. The gap the owner accepted: new weights behind the same name on the same host are caught only by a
restatement. Counts and names only; no corpus text.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

__all__ = [
    "COMPARED_FIELDS",
    "READ_SOURCE",
    "changes",
    "mismatches",
    "read_reading",
    "unread",
]

READ_SOURCE = (
    "stated: the endpoint -> model record (km.common.modelmap.stated; R-147-264) + gateway:/model/info route "
    "(api_base, served name; no engine host, R-147-285 Q3)"
)
#: The fields two readings must agree on (a restatement moves ``stated_at`` and so is a change).
COMPARED_FIELDS: tuple[str, ...] = (
    "root",
    "served_id",
    "max_model_len",
    "stated_at",
    "route_api_base",
    "route_served_name",
)


def read_reading(
    alias: str,
    *,
    config: Any,
    get: Any = None,
    timeout_s: float = 8.0,
) -> dict[str, Any] | None:
    """One reading for ``alias``: the statement plus the gateway's route record, or None when NOTHING is stated.

    ``route_state`` is ``ok`` (one route read), ``no_route`` (the gateway answered and routes the alias nowhere, or
    ambiguously) or ``unread`` (the gateway did not answer). ``get`` is the gateway seam (tests). Never raises; never
    contacts an engine host."""
    from km.common import modelmap, serving

    b = modelmap.stated(alias, config=config)
    if not b.model:
        return None
    base_url = getattr(config, "llm_base_url", None)
    api_key = getattr(config, "llm_api_key", None)
    route_state, api_base, served = "unread", None, None
    try:
        body = (
            serving._fetch_model_info(base_url, api_key, get, timeout_s) if base_url else None  # noqa: SLF001
        )
        if isinstance(body, Mapping) and isinstance(body.get("data"), list):
            route = serving._routes_from_model_info(body).get(alias)  # noqa: SLF001
            if route is None:
                route_state = "no_route"
            else:
                route_state, api_base, served = "ok", route.api_base, route.served_name
    except Exception:  # noqa: BLE001 — an unread gateway is a recorded state, never a crash
        route_state = "unread"
    return {
        "alias": alias,
        "root": b.model,
        "served_id": b.served_name,
        "max_model_len": b.max_model_len,
        "stated_at": b.at,
        "status": b.status,
        "route_state": route_state,
        "route_api_base": api_base,
        "route_served_name": served,
        "read_source": READ_SOURCE,
        "read_at": datetime.now(UTC).isoformat(),
        # the stated / route fields a reader of the old engine-identity shape looks for
        "unread_fields": [] if route_state == "ok" else ["route_api_base", "route_served_name"],
    }


def mismatches(r: Mapping[str, Any] | None) -> list[str]:
    """What within ONE reading disagrees: the stated served name against the gateway route's (when both are known),
    and a gateway that routes the alias nowhere. ``[]`` = consistent (an unread route is :func:`unread`, not this)."""
    if not isinstance(r, Mapping):
        return []
    out: list[str] = []
    if r.get("route_state") == "no_route":
        out.append(f"the gateway routes {r.get('alias')} nowhere (or ambiguously)")
    stated, routed = r.get("served_id"), r.get("route_served_name")
    if stated and routed and stated != routed:
        out.append(
            f"{r.get('alias')}: the stated served name {stated!r} is not the gateway route's {routed!r}"
        )
    return out


def unread(r: Mapping[str, Any] | None) -> bool:
    """True when the reading is missing (nothing stated) or its gateway route could not be read."""
    return not isinstance(r, Mapping) or r.get("route_state") != "ok"


def changes(a: Mapping[str, Any] | None, b: Mapping[str, Any] | None) -> dict[str, list[Any]]:
    """``{field: [before, after]}`` for every :data:`COMPARED_FIELDS` member that moved between two readings (a
    missing reading compares as all-None, so a statement withdrawn mid-run is a change). PURE."""
    a = a if isinstance(a, Mapping) else {}
    b = b if isinstance(b, Mapping) else {}
    return {f: [a.get(f), b.get(f)] for f in COMPARED_FIELDS if a.get(f) != b.get(f)}
