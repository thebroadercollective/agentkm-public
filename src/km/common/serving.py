"""Reading the SERVED MODEL IDENTITY off the local plane — gateway + engine, no dispatcher.

Two machine reads, composed:

* the LiteLLM gateway's ``/model/info`` says which ENGINE each stable alias routes to
  (``litellm_params.api_base``);
* that engine's own ``/v1/models`` names the WEIGHTS it is serving (``data[].root``, with
  ``data[].id`` the served NAME — the gateway's ``litellm_params.model`` minus its provider
  prefix, which since session 130 need not equal the alias: one embed engine serves both phase
  aliases under ``km-embed-text`` / ``km-embed-visual``).

Together they answer "what model is actually behind ``km-generate`` right now" — the question
the E6 window-2 serving pin asks (``model_validator.arms.read_serving_pin``) and the question
the per-endpoint prompt registry asks (``km.common.prompts.resolve_prompt``). The code lived in
``eval/tools/model_validator/arms.py`` first and moved here UNCHANGED in behaviour when a
second, production-side reader appeared; ``arms`` re-exports these names, and a pin test holds
the two identities together.

⚠ **NOT the dispatcher.** ``km-dispatch``'s ``engine_identity`` map is an EXTRACT-ONLY concept
by design and by incident record (``km/dispatch/server.py``), so it names none of the
retrieval-side aliases. Widening it is not the fix — the soak's "served extract set" read
depends on it staying extract-only.

NFR-1 (Locality): both URLs are local — the LiteLLM gateway and the model host — and nothing
here leaves the network. Neither reader raises: an unreadable identity is a RECORDED absence
(``{}`` / ``[]``) that the caller turns into a named refusal or a fail-safe default, never a
traceback in the middle of a registration or an ``/ask``.
"""

from __future__ import annotations

import logging
from typing import Any, NamedTuple

log = logging.getLogger(__name__)

#: How the identity is read, recorded beside every pin/stamp that uses it: a number whose
#: provenance is not written down is a number that cannot be re-taken.
SERVING_READ_SOURCE = "gateway:/model/info -> engine:/v1/models"

#: Where the gateway's per-alias routing table lives, relative to the base URL's root.
MODEL_INFO_PATH = "/model/info"

#: The engine-side model list, relative to the ``api_base`` the gateway reports (which already
#: ends in ``/v1``).
MODELS_PATH = "/models"


#: Per-ENGINE bearer key, read from the environment (``/etc/km/env`` — secrets live ONLY there):
#: ``KM_ENGINE_API_KEY_<ALIAS>``, the alias upper-cased with every non-alphanumeric as ``_``.
#: Session 121 (R-121-1): the E-final extract engines sit on a key-protected remote host whose
#: ``/v1/models`` answers 401 without the key, so every host-direct identity read came back empty.
#: ``/metrics``, ``/version`` and ``/health`` answered keyless there and stay keyless here. An alias
#: with no key sends no header — the local engines are unchanged.
ENGINE_API_KEY_ENV_PREFIX = "KM_ENGINE_API_KEY_"


def engine_api_key_env(alias: str) -> str:
    """The environment variable carrying ``alias``'s engine key."""
    import re

    return ENGINE_API_KEY_ENV_PREFIX + re.sub(r"[^A-Z0-9]", "_", str(alias).upper())


def engine_auth_headers(alias: str, *, environ: Any = None) -> dict[str, str] | None:
    """``{"Authorization": "Bearer <key>"}`` for a host-direct read of ``alias``'s ENGINE, or None
    when no (non-blank) key is configured. Never logs or returns the key in any other form."""
    import os

    env = os.environ if environ is None else environ
    key = str(env.get(engine_api_key_env(alias)) or "").strip()
    return {"Authorization": f"Bearer {key}"} if key else None


def http_get_json(url: str, *, headers: dict[str, str] | None = None, timeout_s: float) -> Any:
    """One GET, JSON or None. Never raises: an identity that cannot be read is a REFUSAL with
    a named reason (or a fail-safe default), not a traceback in the middle of a registration."""
    import httpx

    try:
        r = httpx.get(url, headers=headers or {}, timeout=timeout_s)
        if r.status_code != 200:
            return None
        return r.json()
    except Exception:  # noqa: BLE001 — the caller turns "unreadable" into the refusal text
        return None


#: LiteLLM PROVIDER prefixes a ``litellm_params.model`` may carry in front of the UPSTREAM served
#: name (``openai/km-embed-text``, ``hosted_vllm/km-embed-visual``). CLOSED on purpose (session 130
#: lane SERVENAME): only the FIRST ``/``-segment is ever stripped, and only when it is one of these,
#: because a served name may itself contain ``/`` (``Qwen/Qwen3-VL-Embedding-8B`` served under its
#: weights path). An unknown prefix is NOT stripped — the name then matches no engine row and the
#: identity reads UNREAD (fail closed), never "any row".
LITELLM_PROVIDER_PREFIXES: frozenset[str] = frozenset(
    {
        "openai",
        "hosted_vllm",
        "vllm",
        "openai_like",
        "custom_openai",
        "text-completion-openai",
        "litellm_proxy",
    }
)


def upstream_served_name(model: Any) -> str | None:
    """The ENGINE-side served name in a gateway ``litellm_params.model`` — provider prefix stripped.

    ``openai/km-embed-text`` -> ``km-embed-text``; ``hosted_vllm/Qwen/Qwen3-8B`` -> ``Qwen/Qwen3-8B``
    (first segment only); ``Qwen/Qwen3-8B`` (``Qwen`` is no provider) -> unchanged; a bare
    ``km-generate`` -> unchanged. None for a missing/blank model or a prefix with nothing after it.
    PURE, never raises.
    """
    s = str(model or "").strip() if isinstance(model, str) else ""
    if not s:
        return None
    head, sep, rest = s.partition("/")
    if sep and head in LITELLM_PROVIDER_PREFIXES:
        rest = rest.strip()
        return rest or None
    return s


class GatewayRoute(NamedTuple):
    """One alias's gateway route: the ENGINE it reaches and the name that engine serves it under.

    ``served_name`` is :func:`upstream_served_name` of ``litellm_params.model``, or the alias
    itself when the row carries no model (the pre-session-130 assumption, kept as the fallback).
    Session 130: the owner re-served the embedders as ONE engine per family under the served name
    ``km-embed-text`` / ``km-embed-visual`` with BOTH phase aliases routed to it, so the served name
    is no longer the alias and an ``id == alias`` match read every embed identity as UNREAD.
    """

    api_base: str
    served_name: str


def _route_rows(body: Any) -> dict[str, list[GatewayRoute]]:
    """``{alias: [distinct GatewayRoute, ...]}`` in first-seen order — every row the gateway lists.

    An alias repeated with the SAME (api_base, served_name) collapses to one route; one repeated
    with a DIFFERENT pair keeps both (LiteLLM load-balancing two deployments under one alias).
    """
    rows = (body or {}).get("data") if isinstance(body, dict) else body
    out: dict[str, list[GatewayRoute]] = {}
    if not isinstance(rows, list):
        return out
    for row in rows:
        if not isinstance(row, dict):
            continue
        alias = str(row.get("model_name") or "")
        params = row.get("litellm_params")
        params = params if isinstance(params, dict) else {}
        api_base = str(params.get("api_base") or "")
        if not (alias and api_base):
            continue
        model = params.get("model")
        served = upstream_served_name(model)
        if served is None and model not in (None, ""):
            # A model value that is present but yields no name (``openai/``, a non-string) is an
            # UNREADABLE served name — record an impossible name so the engine match reads nothing,
            # rather than silently falling back to the alias.
            served = ""
        route = GatewayRoute(api_base=api_base, served_name=alias if served is None else served)
        seen = out.setdefault(alias, [])
        if route not in seen:
            seen.append(route)
    return out


def route_conflicts_from_model_info(body: Any) -> dict[str, tuple[GatewayRoute, ...]]:
    """The aliases a ``/model/info`` body routes to MORE THAN ONE distinct (api_base, served_name)
    — each with its distinct routes in first-seen order (OI-657). PURE, never raises; ``{}`` when
    every alias has one route (identical duplicate rows included)."""
    return {alias: tuple(routes) for alias, routes in _route_rows(body).items() if len(routes) > 1}


def _routes_from_model_info(body: Any) -> dict[str, GatewayRoute]:
    """``{alias: GatewayRoute}`` for every alias with exactly ONE distinct route.

    OI-657: an alias the gateway routes to two DIFFERENT (api_base, served_name) pairs is
    AMBIGUOUS and is left OUT — the module's never-raise posture, under which an identity that
    cannot be read is a RECORDED absence (every reader composed on this table then reads ``[]`` /
    None and its caller refuses). Before, the LAST row won silently, so an identity read described
    whichever deployment the gateway listed last. The conflict is logged here and NAMED by
    :func:`route_conflicts_from_model_info` for a caller that reports it.
    """
    out: dict[str, GatewayRoute] = {}
    for alias, routes in _route_rows(body).items():
        if len(routes) == 1:
            out[alias] = routes[0]
            continue
        log.warning(
            "gateway /model/info routes %r to %d distinct (api_base, served_name) rows %s — "
            "ambiguous, read as UNROUTED (OI-657)",
            alias,
            len(routes),
            [tuple(r) for r in routes],
        )
    return out


def _fetch_model_info(base_url: str, api_key: str | None, get: Any, timeout_s: float) -> Any:
    """One read of the gateway's ``/model/info`` (``get`` = the tests' seam). Never raises."""
    fetch = get or (
        lambda url: http_get_json(
            url,
            headers={"Authorization": f"Bearer {api_key}"} if api_key else None,
            timeout_s=timeout_s,
        )
    )
    root = str(base_url).rstrip("/")
    if root.endswith("/v1"):
        root = root[: -len("/v1")]
    return fetch(root + MODEL_INFO_PATH)


def gateway_alias_routes(
    base_url: str | None, api_key: str | None, *, get: Any = None, timeout_s: float = 8.0
) -> dict[str, GatewayRoute]:
    """``{alias: GatewayRoute(api_base, served_name)}`` from the gateway's ``/model/info``.

    ``get`` is the injection seam the tests use (a fake gateway); production passes None and the
    module's own httpx reader is used. NFR-1: both URLs are local — the LiteLLM gateway and the
    model host — and nothing here leaves the network. An alias repeated with IDENTICAL rows reads
    as that one route; one repeated with DIFFERENT (api_base, served_name) rows is ambiguous and is
    ABSENT from the result (OI-657 — it used to keep the LAST row silently);
    :func:`gateway_route_conflicts` names such aliases.
    """
    if not base_url:
        return {}
    return _routes_from_model_info(_fetch_model_info(base_url, api_key, get, timeout_s))


def gateway_route_conflicts(
    base_url: str | None, api_key: str | None, *, get: Any = None, timeout_s: float = 8.0
) -> dict[str, tuple[GatewayRoute, ...]]:
    """The gateway aliases routed to more than one distinct (api_base, served_name) — the aliases
    :func:`gateway_alias_routes` leaves out as ambiguous (OI-657). Same fetch and seam; ``{}``
    when ``base_url`` is unset or the gateway cannot be read. Never raises."""
    if not base_url:
        return {}
    return route_conflicts_from_model_info(_fetch_model_info(base_url, api_key, get, timeout_s))


def gateway_alias_engines(
    base_url: str | None, api_key: str | None, *, get: Any = None, timeout_s: float = 8.0
) -> dict[str, str]:
    """``{alias: api_base}`` from the gateway's ``/model/info`` — which engine each alias routes to.

    The ``api_base`` half of :func:`gateway_alias_routes`. A caller that goes on to match the
    engine's ``/v1/models`` row must use the route's ``served_name``, never the alias.
    """
    routes = gateway_alias_routes(base_url, api_key, get=get, timeout_s=timeout_s)
    return {alias: route.api_base for alias, route in routes.items()}


def alias_timeouts_from_model_info(body: Any) -> dict[str, float]:
    """``{alias: litellm_params.timeout}`` from a gateway ``/model/info`` answer (plan TIMEOUT row
    4f). PURE and never raises: a row without a numeric timeout is simply absent, so a caller can
    tell "this alias's setting is unreadable" from a value. The same payload shape
    :func:`gateway_alias_engines` reads ``api_base`` from.

    OI-657 class (rtools r1 MINOR-2): an alias listed on several rows reads only when EVERY row
    carries the SAME numeric timeout; rows that differ (or one without a readable timeout beside
    one with) make the alias absent = unreadable, which km-dispatch's gateway-mirror check
    reports as ``unreadable`` (and alerts on) instead of silently keeping the LAST row's value."""
    rows = (body or {}).get("data") if isinstance(body, dict) else body
    seen: dict[str, set[float | None]] = {}
    if not isinstance(rows, list):
        return {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        alias = str(row.get("model_name") or "")
        if not alias:
            continue
        params = row.get("litellm_params")
        value = params.get("timeout") if isinstance(params, dict) else None
        num = (
            float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None
        )
        seen.setdefault(alias, set()).add(num)
    out: dict[str, float] = {}
    for alias, values in seen.items():
        if len(values) == 1:
            (only,) = values
            if only is not None:
                out[alias] = only
        else:
            log.warning(
                "gateway /model/info lists %r with differing timeouts %s — read as UNREADABLE "
                "(OI-657)",
                alias,
                sorted(values, key=lambda v: (v is None, v or 0.0)),
            )
    return out


def _match_id(alias: str, served_name: str | None) -> str:
    """The engine ``data[].id`` a row must carry: the gateway's served name, else the alias."""
    return str(alias) if served_name is None else str(served_name)


def engine_weights(
    api_base: str,
    alias: str,
    *,
    served_name: str | None = None,
    get: Any = None,
    timeout_s: float = 8.0,
) -> list[str]:
    """The WEIGHTS one engine reports for ``alias`` — ``data[].root`` off its ``/v1/models``.

    The row is matched on ``id == served_name`` — the UPSTREAM name the gateway routes the alias
    to (:attr:`GatewayRoute.served_name`); ``None`` means the alias itself (the pre-session-130
    layout, where the two were equal). An engine row under any other served name is not this
    alias's engine, and recording its weights would pin the wrong model; an empty served name
    matches nothing. ``root`` is the weights path (``Qwen/Qwen3.6-35B-A3B-FP8``); ``id`` is the
    served NAME, and it is the fallback only when the engine reports no root at all. The engine's
    bearer key stays keyed by the ALIAS (``KM_ENGINE_API_KEY_<ALIAS>``).
    """
    want = _match_id(alias, served_name)
    if not want:
        return []
    fetch = get or (
        lambda url: http_get_json(url, headers=engine_auth_headers(alias), timeout_s=timeout_s)
    )
    body = fetch(str(api_base).rstrip("/") + MODELS_PATH)
    rows = (body or {}).get("data") if isinstance(body, dict) else None
    found: set[str] = set()
    for row in rows or []:
        if not isinstance(row, dict) or str(row.get("id") or "") != want:
            continue
        value = str(row.get("root") or row.get("id") or "")
        if value:
            found.add(value)
    return sorted(found)


def engine_model_rows(
    api_base: str,
    alias: str,
    *,
    served_name: str | None = None,
    get: Any = None,
    timeout_s: float = 8.0,
) -> list[dict[str, Any]]:
    """``[{"root", "max_model_len"}]`` for ``alias`` off one engine's ``/v1/models``.

    The same ``id == served_name`` match (``None`` = the alias) and ``root``-then-``id`` fallback
    as :func:`engine_weights`, plus the engine's ``max_model_len`` (an ``int``, or ``None`` when
    the engine reports none) — the reranker's input bound follows the SERVE's window (session 111
    lane rr). Distinct rows only, sorted by root. Never raises.
    """
    want = _match_id(alias, served_name)
    if not want:
        return []
    fetch = get or (
        lambda url: http_get_json(url, headers=engine_auth_headers(alias), timeout_s=timeout_s)
    )
    body = fetch(str(api_base).rstrip("/") + MODELS_PATH)
    rows = (body or {}).get("data") if isinstance(body, dict) else None
    found: set[tuple[str, int]] = set()
    for row in rows or []:
        if not isinstance(row, dict) or str(row.get("id") or "") != want:
            continue
        value = str(row.get("root") or row.get("id") or "")
        mml = row.get("max_model_len")
        if isinstance(mml, bool) or not isinstance(mml, int) or mml <= 0:
            mml = 0  # "not reported"
        if value:
            found.add((value, mml))
    return [{"root": r, "max_model_len": m or None} for r, m in sorted(found)]


def served_model_rows(
    alias: str,
    *,
    base_url: str | None,
    api_key: str | None,
    get: Any = None,
    timeout_s: float = 8.0,
) -> list[dict[str, Any]]:
    """:func:`served_model_roots` with each root's engine-reported ``max_model_len`` attached.

    ``[]`` means UNREAD, exactly as for :func:`served_model_roots`; more than one row is an
    ambiguous identity. Never raises.
    """
    route = gateway_alias_routes(base_url, api_key, get=get, timeout_s=timeout_s).get(alias)
    if route is None:
        return []
    return engine_model_rows(
        route.api_base, alias, served_name=route.served_name, get=get, timeout_s=timeout_s
    )


def served_model_roots(
    alias: str,
    *,
    base_url: str | None,
    api_key: str | None,
    get: Any = None,
    timeout_s: float = 8.0,
) -> list[str]:
    """The weights root(s) serving ONE alias — the two reads above, composed.

    Returns ``[]`` when the gateway cannot be read, when nothing routes the alias, or when the
    engine names no weights for it. That EMPTY LIST is a reading in its own right ("the identity
    could not be read"), never an assertion about which model is up: every caller must treat it
    as unknown and fall back, not as agreement with whatever it expected.

    More than one root is possible in principle (two rows carrying the same ``id``) and is
    likewise a refusal case for the caller: an ambiguous identity selects nothing.
    """
    route = gateway_alias_routes(base_url, api_key, get=get, timeout_s=timeout_s).get(alias)
    if route is None:
        return []
    return engine_weights(
        route.api_base, alias, served_name=route.served_name, get=get, timeout_s=timeout_s
    )


# ------------------------------------------------------------------ embed-pin serve identity
#
# OI-519 / session 112 lane EP (owner instruction: "Between serving configuration changes, the
# fingerprint should remain identical"). The OLD pin field ``served_model_fingerprint`` read the
# GATEWAY's ``/v1/models`` stub (``{"created": 1677610602, "owned_by": "openai"}``) and so
# identified nothing (session-112 probe p02). This record is read off the ENGINE the gateway
# routes the alias to.

#: How the serve identity is read — recorded inside every identity record.
SERVE_IDENTITY_READ_SOURCE = (
    "gateway:/model/info -> engine:/v1/models + engine:/version + engine:/metrics "
    "vllm:cache_config_info"
)

#: The record's schema tag (bump when a COMPARED field is added or removed).
SERVE_IDENTITY_SCHEMA = "serve-identity-v1"

#: The fields COMPARED between a pin and the live serve. Closed on purpose and pinned by a
#: test. ``created`` from ``/v1/models`` is EXCLUDED: it is a response timestamp that moves
#: between reads (session-112 probe p01), never identity. The three ``cache_config_info``
#: labels are the vector-bearing ones the session-112 Fable review r1 named (a KV-cache dtype
#: moves a vector; the E6 five-key attestation could not see it — CLAUDE.md, session 97).
SERVE_IDENTITY_COMPARED_FIELDS: tuple[str, ...] = (
    "served_id",
    "root",
    "max_model_len",
    "vllm_version",
    "cache_dtype",
    "block_size",
    "enable_prefix_caching",
)

#: The ``vllm:cache_config_info`` labels lifted into COMPARED fields (label == field name).
_CACHE_CONFIG_COMPARED_LABELS: tuple[str, ...] = (
    "cache_dtype",
    "block_size",
    "enable_prefix_caching",
)

#: The label vLLM puts on each data-parallel rank's ``vllm:cache_config_info`` sample
#: (``engine="0"``, ``engine="1"``). Session 146 (RV-1EP m1): the ranks' samples arrive in
#: /metrics order, which held within one engine process but flipped at a same-config re-serve.
CACHE_CONFIG_RANK_LABEL = "engine"


def cache_config_rank_key(sample: Any) -> tuple[int, int, str]:
    """The sort key that puts per-rank ``cache_config_info`` samples in RANK order.

    The order is by the rank label alone: numeric labels first, by value (so ``"2"`` comes
    before ``"10"``), then other string labels, then samples with no label. The key never
    raises, so an odd sample cannot make the reader's identity unreadable. Sorting with it is
    stable, so samples that share a label keep their arrival order (there is no content
    tiebreak). ``scripts/w9/serve_guard_canon.py`` keeps a copy of this rule for records
    already written, and a test pins the two equal.
    """
    label = sample.get(CACHE_CONFIG_RANK_LABEL) if isinstance(sample, dict) else None
    if isinstance(label, str) and label.isascii() and label.isdigit():
        return (0, int(label), "")
    if isinstance(label, str):
        return (1, 0, label)
    return (2, 0, "")


#: What NO machine read here can see, named in every record so no document can claim the
#: identity is complete. Two serves equal on every compared field can still differ in any of
#: these (session-112 probe p04: two serves with an equal {version, root, len} sit at cos
#: 0.999011).
SERVE_IDENTITY_UNREADABLE_RESIDUAL: tuple[str, ...] = (
    "weights dtype",
    "quantization",
    "attention backend",
    "batch-invariance flag",
    "GPU model",
    "tensor-parallel size",
)

#: Engine-side paths, relative to the engine ROOT (the gateway's ``api_base`` minus ``/v1``).
VERSION_PATH = "/version"
METRICS_PATH = "/metrics"

_CACHE_CONFIG_METRIC = "vllm:cache_config_info"


def http_get_text(url: str, *, timeout_s: float) -> str | None:
    """One GET, body text or None. Never raises (the ``/metrics`` exposition is not JSON)."""
    import httpx

    try:
        r = httpx.get(url, timeout=timeout_s)
        if r.status_code != 200:
            return None
        return r.text
    except Exception:  # noqa: BLE001 — unreadable is a recorded absence
        return None


def _parse_label_set(body: str) -> dict[str, str] | None:
    """Parse a Prometheus label set body (the text between ``{`` and ``}``) BY KEY.

    Walks ``name="value"`` pairs with the exposition format's escapes (``\\\\``, ``\\"``,
    ``\\n``). Returns None on a malformed body. Never a substring search: ``block_size`` must
    not match ``mamba_block_size`` or ``effective_attention_block_size`` (Fable r2 NIT 6).
    """
    out: dict[str, str] = {}
    i, n = 0, len(body)
    while i < n:
        while i < n and body[i] in " ,\t":
            i += 1
        if i >= n:
            break
        j = i
        while j < n and (body[j].isalnum() or body[j] in "_:"):
            j += 1
        name = body[i:j]
        if not name or j >= n or body[j] != "=":
            return None
        j += 1
        if j >= n or body[j] != '"':
            return None
        j += 1
        buf: list[str] = []
        while j < n and body[j] != '"':
            if body[j] == "\\" and j + 1 < n:
                nxt = body[j + 1]
                buf.append({"n": "\n", "\\": "\\", '"': '"'}.get(nxt, "\\" + nxt))
                j += 2
                continue
            buf.append(body[j])
            j += 1
        if j >= n:
            return None
        out[name] = "".join(buf)
        i = j + 1
    return out


def parse_cache_config_info(metrics_text: str | None) -> list[dict[str, str]]:
    """Every ``vllm:cache_config_info{…}`` label set in an exposition, parsed BY KEY.

    One dict per sample line (a multi-engine serve can emit several, each with its own
    ``engine`` label). ``[]`` when the text is None or carries no such sample. Comment lines
    (``# HELP`` / ``# TYPE``) are skipped; a malformed label set is skipped, never guessed.
    """
    out: list[dict[str, str]] = []
    for raw in (metrics_text or "").splitlines():
        line = raw.strip()
        if not line.startswith(_CACHE_CONFIG_METRIC + "{"):
            continue
        start = len(_CACHE_CONFIG_METRIC) + 1
        # The label set ends at the LAST '}' before the sample value (values cannot hold '}'
        # unescaped in a well-formed exposition, but a quoted value may — so scan quotes).
        depth_quote = False
        k = start
        while k < len(line):
            ch = line[k]
            if ch == "\\" and depth_quote:
                k += 2
                continue
            if ch == '"':
                depth_quote = not depth_quote
            elif ch == "}" and not depth_quote:
                break
            k += 1
        if k >= len(line):
            continue
        labels = _parse_label_set(line[start:k])
        if labels is not None:
            out.append(labels)
    return out


def _engine_root(api_base: str) -> str:
    root = str(api_base).rstrip("/")
    return root[: -len("/v1")] if root.endswith("/v1") else root


def engine_serve_identity(
    alias: str,
    *,
    base_url: str | None,
    api_key: str | None,
    get: Any = None,
    get_text: Any = None,
    timeout_s: float = 8.0,
    now: Any = None,
) -> dict[str, Any] | None:
    """The SERVE IDENTITY behind one embed alias, read off the ENGINE (never the gateway stub).

    ``{"schema", "alias", "served_id", "root", "max_model_len", "vllm_version", "cache_dtype",
    "block_size", "enable_prefix_caching", "serve_extra", "unread_fields",
    "unreadable_residual", "read_source", "read_at", "engine"}``.

    * ``served_id`` / ``root`` / ``max_model_len`` — the engine's ``/v1/models`` row whose
      ``id`` is the gateway route's served name (the :func:`engine_model_rows` match; the alias
      when the gateway row names no model); two distinct rows = ambiguous = all three None.
    * ``vllm_version`` — the engine's ``/version``.
    * ``cache_dtype`` / ``block_size`` / ``enable_prefix_caching`` — the
      ``vllm:cache_config_info`` labels, parsed by key; every OTHER label of that sample goes
      to ``serve_extra`` (informational, never compared). Several samples that DISAGREE on a
      compared label leave that label None. Several samples (one per data-parallel rank) go to
      ``serve_extra["samples"]`` in RANK order (:func:`cache_config_rank_key`), never in the
      order /metrics listed them.
    * ``unread_fields`` — the compared fields this read could not fill.

    Returns None when NOTHING can be read (no gateway route for the alias). Never raises.
    ``created`` is deliberately not read (a response timestamp — session-112 probe p01).
    """
    from datetime import UTC, datetime

    try:
        route = gateway_alias_routes(base_url, api_key, get=get, timeout_s=timeout_s).get(alias)
        if route is None:
            return None
        api_base = route.api_base
        fetch = get or (
            # Fable r1 NIT-4 (session 121): /version keyed too, in case the host ever keys it.
            lambda url: http_get_json(url, headers=engine_auth_headers(alias), timeout_s=timeout_s)
        )
        fetch_text = get_text or (lambda url: http_get_text(url, timeout_s=timeout_s))
        root_url = _engine_root(api_base)

        rows = engine_model_rows(
            api_base, alias, served_name=route.served_name, get=get, timeout_s=timeout_s
        )
        served_id = root = mml = None
        if len(rows) == 1:
            # served_id = the engine's own data[].id that matched — the gateway's upstream served
            # name (session 130), which equals the alias only on the old one-alias-per-engine layout.
            served_id, root, mml = route.served_name, rows[0]["root"], rows[0]["max_model_len"]

        vbody = fetch(root_url + VERSION_PATH)
        version = vbody.get("version") if isinstance(vbody, dict) else None
        version = str(version) if version else None

        # RANK order, never /metrics order (RV-1EP m1): a data-parallel engine's ranks can list
        # their samples in another order after a same-config restart.
        samples = sorted(
            parse_cache_config_info(fetch_text(root_url + METRICS_PATH)),
            key=cache_config_rank_key,
        )
        compared: dict[str, str | None] = {}
        for label in _CACHE_CONFIG_COMPARED_LABELS:
            values = {s.get(label) for s in samples}
            compared[label] = values.pop() if len(values) == 1 else None
        extra: dict[str, Any] = {}
        if len(samples) == 1:
            extra = {k: v for k, v in samples[0].items() if k not in _CACHE_CONFIG_COMPARED_LABELS}
        elif samples:
            extra = {
                "samples": [
                    {k: v for k, v in s.items() if k not in _CACHE_CONFIG_COMPARED_LABELS}
                    for s in samples
                ]
            }

        record: dict[str, Any] = {
            "schema": SERVE_IDENTITY_SCHEMA,
            "alias": alias,
            "served_id": served_id,
            "root": root,
            "max_model_len": mml,
            "vllm_version": version,
            **compared,
            "serve_extra": extra,
            "engine": root_url,
            "read_source": SERVE_IDENTITY_READ_SOURCE,
            "read_at": (now or datetime.now(UTC)).isoformat(),
            "unreadable_residual": list(SERVE_IDENTITY_UNREADABLE_RESIDUAL),
        }
        record["unread_fields"] = [
            f for f in SERVE_IDENTITY_COMPARED_FIELDS if record.get(f) is None
        ]
        return record
    except Exception:  # noqa: BLE001 — never raises; an unreadable identity is an absence
        return None


def compare_serve_identity(
    pinned: dict[str, Any] | None, live: dict[str, Any] | None
) -> tuple[dict[str, list[Any]], list[str]]:
    """``(changed, unread)`` over :data:`SERVE_IDENTITY_COMPARED_FIELDS`.

    ``changed`` = ``{field: [pinned, live]}`` for every field READ on BOTH sides whose values
    differ. ``unread`` = the fields that could not be compared because either side is None. A
    field unread on one side is NEVER "changed" — the known-worse direction is a "serve
    changed" reading produced by a read that failed.
    """
    changed: dict[str, list[Any]] = {}
    unread: list[str] = []
    for f in SERVE_IDENTITY_COMPARED_FIELDS:
        a = (pinned or {}).get(f)
        b = (live or {}).get(f)
        if a is None or b is None:
            unread.append(f)
        elif a != b:
            changed[f] = [a, b]
    return changed, unread
