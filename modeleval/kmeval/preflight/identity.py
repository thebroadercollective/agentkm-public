"""The candidate's ENGINE identity behind a gateway alias (AgentKM CLAUDE.md mistake #5: an alias is not its
engine).

A LiteLLM gateway's ``/v1/models`` lists alias ids (``km-generate``) with no ``root`` and no
``max_model_len``, so reading the identity there records the ALIAS as the model. Production reads the identity
in two hops (``km.common.serving``, :data:`SOURCE_ENGINE`): the gateway's ``/model/info`` names the alias's
engine ``api_base`` and served name, then that engine's ``/v1/models`` names the weights ``root`` and the
window. This module REUSES those functions from the pinned km package (never a re-implementation), passing the
candidate key to the gateway; the engine read uses km's own per-engine keys (``KM_ENGINE_API_KEY_<ALIAS>``),
which the eval LXC does not carry.

Sources, best first (recorded beside the identity):

* :data:`SOURCE_ENGINE` — the engine's own ``/v1/models`` row (exactly one) for the gateway route;
* :data:`SOURCE_MODEL_INFO` — the engine read failed (unreachable host, keyed engine, ambiguous route); the
  ``/model/info`` row's ``model_info`` supplied a ``root`` / ``base_model`` and/or ``max_model_len`` /
  ``max_input_tokens``. The root falls back to the ``/v1/models`` value (the alias) when ``model_info`` names
  none — status ``warn`` either way;
* :data:`SOURCE_V1` — not a gateway for this alias (no ``/model/info`` row): the ``/v1/models`` row is the
  engine itself (``root`` else ``id``). On a gateway it is the last resort, status ``warn``;
* :data:`SOURCE_UNREADABLE` — nothing could be read.

Never raises. NFR-1: both hops are local (the gateway and the model host it names).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Literal

from pydantic import BaseModel

#: = ``km.common.serving.SERVING_READ_SOURCE`` (a test holds the two equal).
SOURCE_ENGINE = "gateway:/model/info -> engine:/v1/models"
SOURCE_MODEL_INFO = "model_info"
SOURCE_V1 = "v1/models"
SOURCE_UNREADABLE = "unreadable"
Source = Literal["gateway:/model/info -> engine:/v1/models", "model_info", "v1/models", "unreadable"]

Getter = Callable[[str], Any]


class ResolvedIdentity(BaseModel):
    alias: str
    root: str | None = None
    max_model_len: int | None = None
    source: Source = "unreadable"
    status: Literal["ok", "warn"] = "ok"
    detail: str = ""
    engine: str | None = None  # the gateway route's api_base, when one was read


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None


def _str(v: Any) -> str | None:
    return v.strip() if isinstance(v, str) and v.strip() else None


def _gateway_root(base_url: str) -> str:
    root = base_url.rstrip("/")
    return root[: -len("/v1")] if root.endswith("/v1") else root


def _v1_identity(v1_entry: Mapping[str, Any] | None) -> tuple[str | None, int | None]:
    if not v1_entry:
        return None, None
    return _str(v1_entry.get("root")) or _str(v1_entry.get("id")), _int(v1_entry.get("max_model_len"))


def _model_info(rows: list[dict[str, Any]]) -> tuple[str | None, int | None]:
    """root / window the alias's ``model_info`` carries — read only when every row of the alias agrees."""
    roots: set[str | None] = set()
    mmls: set[int | None] = set()
    for row in rows:
        mi = row.get("model_info")
        mi = mi if isinstance(mi, dict) else {}
        roots.add(_str(mi.get("root")) or _str(mi.get("base_model")))
        mmls.add(_int(mi.get("max_model_len")) or _int(mi.get("max_input_tokens")))
    root = roots.pop() if len(roots) == 1 else None
    mml = mmls.pop() if len(mmls) == 1 else None
    return root, mml


def resolve_identity(
    base_url: str,
    alias: str,
    api_key: str = "",
    *,
    v1_entry: Mapping[str, Any] | None = None,
    gateway_get: Getter | None = None,
    engine_get: Getter | None = None,
    timeout_s: float = 15.0,
) -> ResolvedIdentity:
    """The identity behind ``alias`` at ``base_url`` (see the module doc for the sources).

    ``v1_entry`` is the candidate's ``/v1/models`` row the caller already read (or None). ``gateway_get`` /
    ``engine_get`` are the tests' seams (``url -> JSON | None``); None = km's own ``http_get_json`` with the
    candidate key (gateway) and km's per-engine key headers (engine)."""
    from km.common import serving

    v1_root, v1_mml = _v1_identity(v1_entry)
    try:
        fetch = gateway_get or (
            lambda url: serving.http_get_json(
                url,
                headers={"Authorization": f"Bearer {api_key}"} if api_key else None,
                timeout_s=timeout_s,
            )
        )
        body = fetch(_gateway_root(base_url) + serving.MODEL_INFO_PATH)
        data = body.get("data") if isinstance(body, dict) else None
        rows = [r for r in data or [] if isinstance(r, dict) and r.get("model_name") == alias]
        if not rows:
            # not a LiteLLM gateway (or one that does not route this alias): /v1/models is the engine itself
            if v1_root is None:
                return ResolvedIdentity(
                    alias=alias,
                    status="warn",
                    detail="no /model/info row and no /v1/models row for the alias",
                )
            return ResolvedIdentity(
                alias=alias, root=v1_root, max_model_len=v1_mml, source=SOURCE_V1, detail="no gateway route"
            )

        reason: str
        engine: str | None = None
        routes = serving.gateway_alias_routes(base_url, api_key, get=lambda _url: body, timeout_s=timeout_s)
        route = routes.get(alias)
        if route is None:
            conflicts = serving.route_conflicts_from_model_info(body).get(alias)
            reason = (
                f"gateway routes the alias to {len(conflicts)} distinct engines (ambiguous)"
                if conflicts
                else "gateway /model/info row has no api_base"
            )
        else:
            engine = route.api_base
            erows = serving.engine_model_rows(
                route.api_base, alias, served_name=route.served_name, get=engine_get, timeout_s=timeout_s
            )
            if len(erows) == 1 and erows[0].get("root"):
                return ResolvedIdentity(
                    alias=alias,
                    root=str(erows[0]["root"]),
                    max_model_len=_int(erows[0].get("max_model_len")),
                    source=SOURCE_ENGINE,
                    detail=f"engine {route.api_base} serves {route.served_name!r}",
                    engine=engine,
                )
            reason = (
                f"engine {route.api_base} lists {len(erows)} rows for {route.served_name!r} (ambiguous)"
                if erows
                else f"engine {route.api_base} /models unreadable from here (unreachable, keyed, or no row "
                f"for {route.served_name!r})"
            )

        mi_root, mi_mml = _model_info(rows)
        if mi_root is not None or mi_mml is not None:
            root = mi_root or v1_root
            note = "" if mi_root else "; model_info names no root, root = the /v1/models id (the ALIAS)"
            return ResolvedIdentity(
                alias=alias,
                root=root,
                max_model_len=mi_mml,
                source=SOURCE_MODEL_INFO,
                status="warn",
                detail=f"{reason}; identity from the gateway's model_info{note}",
                engine=engine,
            )
        if v1_root is not None:
            return ResolvedIdentity(
                alias=alias,
                root=v1_root,
                max_model_len=v1_mml,
                source=SOURCE_V1,
                status="warn",
                detail=f"{reason}; model_info carries nothing; identity = the /v1/models id (the ALIAS)",
                engine=engine,
            )
        return ResolvedIdentity(
            alias=alias, status="warn", detail=f"{reason}; nothing else readable", engine=engine
        )
    except Exception as exc:  # noqa: BLE001 — never raises: unreadable is a recorded absence
        if v1_root is not None:
            return ResolvedIdentity(
                alias=alias,
                root=v1_root,
                max_model_len=v1_mml,
                source=SOURCE_V1,
                status="warn",
                detail=f"identity read failed ({type(exc).__name__}); identity = the /v1/models row",
            )
        return ResolvedIdentity(
            alias=alias, status="warn", detail=f"identity read failed ({type(exc).__name__})"
        )
