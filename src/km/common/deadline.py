"""Budget-derived per-call read deadlines (plan TIMEOUT, sessions 122-123; OI-586, OI-591 D9).

Owner principle (session 121): "You can't just set an arbitrary timeout for any request that
generates tokens, the timeout has to take into consideration the current full-load generation
rate." This module is the arithmetic, and nothing else: PURE, no I/O, no network.

* :func:`load_deadline_params` reads km.toml's ``[llm.deadline]`` table from the RAW toml dict
  (km.toml-only BY MECHANISM: ``llm.`` is not an admin-editable prefix and no reader goes
  through ``effective_config``). ``enabled`` is a STRICT bool with CODE DEFAULT FALSE.
  ``gateway_s`` is NOT a key of that table: it is read from the ONE existing mirror of the
  external gateway value, ``[extraction].gateway_timeout_s``, so a single mirror commit moves
  every reader (R-122-29).
* :func:`derive_limits` turns (token budget, the dispatcher's full-load rate) into the read
  timeout for ONE attempt. ``max_tokens`` is ALWAYS the caller's budget — a budget is never
  shrunk to fit any limit (R-122-21 / R-122-29).
* :func:`load_observe_params` (OI-750) reads ``[llm.deadline_observe]``: for an OBSERVE-mode grant (retrieval
  phase — the dispatcher places nothing and sends no rate) on a listed alias, the client derives from its own
  live book or a measured seed (``source = "seed"``) instead of standing on the fixed value.
* :func:`breach_view` is the attribution a timeout-configuration alert carries (R-122-21 /
  R-122-22): which configured input was wrong. It decides nothing about the item.

A timeout is never a page or document fault (R-122-21/22/29): nothing here classifies an item,
re-queues anything or counts an attempt — that is plan outage's.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

#: CODE default of the gateway mirror, used only when ``[extraction].gateway_timeout_s`` is
#: absent from the toml dict a caller passes (a test config, a bare dict). km.toml carries the
#: real mirror; ``km.claims.extract._EXT_DEFAULTS["gateway_timeout_s"]`` reads THIS constant so
#: the two code defaults cannot drift.
DEFAULT_GATEWAY_TIMEOUT_S = 1800.0

#: The client ceiling sits this far ABOVE the gateway value (the extract ordering rule: a gateway
#: 408 must beat a client ReadTimeout, so the gateway's own abort ends a doomed generation). The
#: dispatcher's forward timeout is the same derived value.
CLIENT_CEILING_MARGIN_S = 100.0

#: Plan TIMEOUT row 4e: the pre-send header a CEILING-BOUND attempt carries (the un-ceilinged
#: derived T in seconds), beside plan outage's own headers. Present only when ceiling_bound.
CEILING_T_HEADER = "X-KM-Deadline-Ceiling-T-S"
#: Plan OUTAGE Row 3 (b): the two headers EVERY dispatched forward carries — its effective per-attempt read timeout (s)
#: and that timeout's kind (``derived`` | ``fixed``) — so km-dispatch can tell a client timeout from a plain disconnect.
READ_TIMEOUT_HEADER = "X-KM-Read-Timeout-S"
DEADLINE_KIND_HEADER = "X-KM-Deadline-Kind"

#: The ``source`` values a grant's rate (and so a :class:`Limits`) can carry. ``seed`` (OI-750) is the measured
#: rate ``[llm.deadline_observe]`` records for an observe-mode alias, used until the client's live book answers.
RATE_SOURCES = ("full_load", "last_full_load", "seed", "cold")
#: ``deadline_source`` values: a rate source, or why the fixed timeout stood.
DEADLINE_SOURCES = ("full_load", "last_full_load", "seed", "cold", "short_budget", "disabled")
DEADLINE_KINDS = ("derived", "fixed")

#: ``breach_view`` classes. ``gateway_408`` COUNTS toward the D-IMPL-327 cap-trim reading;
#: ``client_read_timeout`` with kind ``derived`` does NOT (R-122-28 "B").
BREACH_CLASSES = ("client_read_timeout", "gateway_408")
SUSPECTS = (
    "gateway_timeout_below_budget_at_rate",
    "fixed_timeout_value",
    "stale_rate",
    "rate_tail_or_margin",
)

_KEYS = (
    "enabled",
    "q",
    "margin_frac",
    "margin_s",
    "decode_floor_s",
    "window_s",
    "min_samples",
    "long_tokens",
    "full_load_frac",
)


@dataclass(frozen=True)
class DeadlineParams:
    """The ``[llm.deadline]`` table plus the gateway mirror.

    q, margin_frac, margin_s, decode_floor_s and full_load_frac are PRE-REGISTERED CONVENTIONS
    (the D-IMPL-253 wording), not measured optima. q / window_s / min_samples / long_tokens /
    full_load_frac are the DISPATCHER's (its rate book reads them at start-up); enabled /
    margins / decode_floor_s / long_tokens are the CLIENT's.
    """

    enabled: bool = False
    q: float = 0.10
    margin_frac: float = 0.25
    margin_s: float = 60.0
    decode_floor_s: float = 60.0
    window_s: float = 900.0
    min_samples: int = 20
    long_tokens: int = 256
    full_load_frac: float = 0.75
    gateway_s: float = DEFAULT_GATEWAY_TIMEOUT_S

    @property
    def client_ceiling_s(self) -> float:
        """No attempt's read timeout exceeds this: the gateway value + the ordering margin."""
        return self.gateway_s + CLIENT_CEILING_MARGIN_S


def _number(name: str, value: object) -> float:
    # A bool is an int to Python; a bool here is a typo, never a number.
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"[llm.deadline].{name} must be a number, got {value!r}")
    return float(value)


def gateway_timeout_s(toml: dict | None) -> float:
    """``[extraction].gateway_timeout_s`` — the ONE mirror of the LiteLLM per-request timeout."""
    ext = toml.get("extraction") if isinstance(toml, dict) else None
    raw = (
        ext.get("gateway_timeout_s", DEFAULT_GATEWAY_TIMEOUT_S)
        if isinstance(ext, dict)
        else DEFAULT_GATEWAY_TIMEOUT_S
    )
    value = _number("gateway_timeout_s (the [extraction] mirror)", raw)
    if value <= 0:
        raise ValueError(f"[extraction].gateway_timeout_s must be > 0, got {raw!r}")
    return value


def client_ceiling_s(toml: dict | None = None) -> float:
    """The client read-timeout CEILING = the gateway mirror + :data:`CLIENT_CEILING_MARGIN_S` (OI-620).

    The ONE value every fixed-timeout generating call outside the derived-deadline path uses (it was a
    literal 1900.0 at four sites — right only while the mirror was 1800). ``toml`` None reads the live
    km.toml through :func:`km.common.config.load_config` AT CALL TIME, so a mirror change reaches every
    caller without a code edit (and with no restart for a CLI / campaign process started after it).
    """
    if toml is None:
        from km.common.config import load_config  # lazy: km.common.config is the heavier module

        toml = load_config().toml
    return gateway_timeout_s(toml) + CLIENT_CEILING_MARGIN_S


def load_deadline_params(toml: dict | None) -> DeadlineParams:
    """Read ``[llm.deadline]`` from a RAW toml dict; refuse anything malformed, loudly.

    ``enabled`` is a strict bool (``bool("false")`` is True — a silent invert is the worse
    failure). An unknown key is refused too: a typo'd ``enable = true`` must not be silently
    ignored, and ``gateway_s`` is deliberately NOT a key (the gateway value has one mirror).
    """
    if not isinstance(toml, dict):
        toml = {}
    llm = toml.get("llm") or {}
    sec = llm.get("deadline") if isinstance(llm, dict) else None
    sec = sec or {}
    if not isinstance(sec, dict):
        raise ValueError(f"[llm.deadline] must be a table, got {sec!r}")
    unknown = sorted(set(sec) - set(_KEYS))
    if unknown:
        raise ValueError(f"[llm.deadline] unknown key(s) {unknown}; known: {list(_KEYS)}")
    d = DeadlineParams()
    enabled = sec.get("enabled", d.enabled)
    if not isinstance(enabled, bool):
        raise ValueError(f"[llm.deadline].enabled must be a bool, got {enabled!r}")
    q = _number("q", sec.get("q", d.q))
    margin_frac = _number("margin_frac", sec.get("margin_frac", d.margin_frac))
    margin_s = _number("margin_s", sec.get("margin_s", d.margin_s))
    decode_floor_s = _number("decode_floor_s", sec.get("decode_floor_s", d.decode_floor_s))
    window_s = _number("window_s", sec.get("window_s", d.window_s))
    min_samples = _number("min_samples", sec.get("min_samples", d.min_samples))
    long_tokens = _number("long_tokens", sec.get("long_tokens", d.long_tokens))
    full_load_frac = _number("full_load_frac", sec.get("full_load_frac", d.full_load_frac))
    if not 0.0 < q < 1.0:
        raise ValueError(f"[llm.deadline].q must be in (0, 1), got {q}")
    if margin_frac < 0 or margin_s < 0:
        raise ValueError("[llm.deadline] margins must be >= 0")
    if decode_floor_s < 0:
        raise ValueError("[llm.deadline].decode_floor_s must be >= 0")
    if window_s <= 0:
        raise ValueError("[llm.deadline].window_s must be > 0")
    if min_samples < 1 or min_samples != int(min_samples):
        raise ValueError("[llm.deadline].min_samples must be an integer >= 1")
    if long_tokens < 0 or long_tokens != int(long_tokens):
        raise ValueError("[llm.deadline].long_tokens must be an integer >= 0")
    if not 0.0 < full_load_frac <= 1.0:
        raise ValueError("[llm.deadline].full_load_frac must be in (0, 1]")
    return DeadlineParams(
        enabled=enabled,
        q=q,
        margin_frac=margin_frac,
        margin_s=margin_s,
        decode_floor_s=decode_floor_s,
        window_s=window_s,
        min_samples=int(min_samples),
        long_tokens=int(long_tokens),
        full_load_frac=full_load_frac,
        gateway_s=gateway_timeout_s(toml),
    )


_OBSERVE_KEYS = ("enabled", "models", "long_tokens", "seed_rate_tps", "seed_evidence", "seed_route")


@dataclass(frozen=True)
class ObserveDeadlineParams:
    """OI-750 — ``[llm.deadline_observe]``: a rate for OBSERVE-mode (retrieval-phase) grants, which carry none.

    km.toml-only BY MECHANISM like ``[llm.deadline]`` (read off the RAW toml; ``llm.`` is not admin-editable).
    CODE DEFAULT ``enabled = false``. It is consulted ONLY for an observe-mode ticket on a listed alias with
    ``[llm.deadline].enabled`` on; admit-mode grants (every ingestion call) never read it, so the extract
    ``long_tokens`` band-aid in ``[llm.deadline]`` is untouched. ``long_tokens`` here is this path's own sample
    and short-budget threshold. ``seeds`` maps alias -> (measured tok/s, evidence ``<probe output>#<key>``).
    ``seed_routes`` (r1 MINOR-4) maps alias -> ``"<served_name>@<api_base>"``, the GATEWAY route the seed was
    measured on (read from ``/model/info``, never host-direct — R-118-26); when set, the seed is used only while
    the live route equals it.
    """

    enabled: bool = False
    models: tuple[str, ...] = ()
    long_tokens: int = 256
    seeds: tuple[tuple[str, float, str], ...] = ()
    seed_routes: tuple[tuple[str, str], ...] = ()

    def applies(self, model: str) -> bool:
        return self.enabled and model in self.models

    def seed_rate(self, model: str) -> float | None:
        for alias, rate, _evidence in self.seeds:
            if alias == model:
                return rate
        return None

    def seed_route(self, model: str) -> str | None:
        for alias, route in self.seed_routes:
            if alias == model:
                return route
        return None


def load_observe_params(toml: dict | None) -> ObserveDeadlineParams:
    """Read ``[llm.deadline_observe]`` from a RAW toml dict; refuse anything malformed, loudly (an absent table
    is OFF). A seed must name its alias in ``models`` and carry evidence of the form ``<path>#<key>``."""
    if not isinstance(toml, dict):
        toml = {}
    llm = toml.get("llm") or {}
    sec = llm.get("deadline_observe") if isinstance(llm, dict) else None
    sec = sec or {}
    if not isinstance(sec, dict):
        raise ValueError(f"[llm.deadline_observe] must be a table, got {sec!r}")
    unknown = sorted(set(sec) - set(_OBSERVE_KEYS))
    if unknown:
        raise ValueError(
            f"[llm.deadline_observe] unknown key(s) {unknown}; known: {list(_OBSERVE_KEYS)}"
        )
    d = ObserveDeadlineParams()
    enabled = sec.get("enabled", d.enabled)
    if not isinstance(enabled, bool):
        raise ValueError(f"[llm.deadline_observe].enabled must be a bool, got {enabled!r}")
    models = sec.get("models", [])
    if not isinstance(models, list) or not all(isinstance(m, str) and m for m in models):
        raise ValueError(f"[llm.deadline_observe].models must be a list of aliases, got {models!r}")
    long_tokens = _number(
        "long_tokens (in [llm.deadline_observe])", sec.get("long_tokens", d.long_tokens)
    )
    if long_tokens < 0 or long_tokens != int(long_tokens):
        raise ValueError("[llm.deadline_observe].long_tokens must be an integer >= 0")
    rates = sec.get("seed_rate_tps", {})
    evidence = sec.get("seed_evidence", {})
    if not isinstance(rates, dict) or not isinstance(evidence, dict):
        raise ValueError("[llm.deadline_observe].seed_rate_tps / seed_evidence must be tables")
    seeds: list[tuple[str, float, str]] = []
    for alias, raw in sorted(rates.items()):
        rate = _number(f"seed_rate_tps.{alias}", raw)
        if rate <= 0:
            raise ValueError(f"[llm.deadline_observe].seed_rate_tps.{alias} must be > 0")
        if alias not in models:
            raise ValueError(f"[llm.deadline_observe] seed for {alias!r}, which is not in models")
        ev = evidence.get(alias)
        if (
            not isinstance(ev, str)
            or "#" not in ev
            or not ev.split("#", 1)[0]
            or not ev.split("#", 1)[1]
        ):
            raise ValueError(
                f"[llm.deadline_observe].seed_evidence.{alias} must be '<probe output>#<key>', got {ev!r}"
            )
        seeds.append((str(alias), rate, ev))
    routes = sec.get("seed_route", {})
    if not isinstance(routes, dict):
        raise ValueError("[llm.deadline_observe].seed_route must be a table")
    seed_routes: list[tuple[str, str]] = []
    for alias, route in sorted(routes.items()):
        if alias not in rates:
            raise ValueError(f"[llm.deadline_observe].seed_route.{alias} names no seed")
        if not isinstance(route, str) or "@" not in route or not all(route.split("@", 1)):
            raise ValueError(
                f"[llm.deadline_observe].seed_route.{alias} must be '<served_name>@<api_base>', got {route!r}"
            )
        seed_routes.append((str(alias), route))
    return ObserveDeadlineParams(
        enabled=enabled,
        models=tuple(models),
        long_tokens=int(long_tokens),
        seeds=tuple(seeds),
        seed_routes=tuple(seed_routes),
    )


@dataclass(frozen=True)
class Limits:
    """One attempt's deadline. ``max_tokens`` is ALWAYS the caller's budget (no cap, R-122-21).

    ``rate_n`` follows the r2 convention: the sample count for a ``full_load`` rate, the NEGATED
    age in seconds of the newest sample for a ``last_full_load`` rate, None otherwise.
    ``ceiling_t_s`` is the UN-ceilinged derived T, set only when ``ceiling_bound``.
    """

    max_tokens: int
    read_timeout_s: float
    kind: str
    source: str
    rate_tps: float | None = None
    rate_n: float | None = None
    ceiling_bound: bool = False
    ceiling_t_s: float | None = None

    def ledger_fields(self) -> dict[str, Any]:
        """The scalars the gateway ledger books for this attempt (plan row 1e)."""
        return {
            "max_tokens": self.max_tokens,
            "deadline_kind": self.kind,
            "deadline_timeout_s": round(float(self.read_timeout_s), 3),
            "deadline_rate_tps": None if self.rate_tps is None else round(self.rate_tps, 4),
            "deadline_rate_n": None if self.rate_n is None else round(float(self.rate_n), 1),
            "deadline_source": self.source,
            "deadline_ceiling_bound": bool(self.ceiling_bound),
        }

    def as_deadline(
        self, *, engine: str | None, model: str, route: str, gateway_s: float
    ) -> dict[str, Any]:
        """The ``.km_deadline`` payload an exception leaving the client carries (plan row 4a)."""
        return {
            "engine": engine,
            "model": model,
            "route": route,
            **self.ledger_fields(),
            "gateway_s": gateway_s,
        }


@dataclass(frozen=True)
class DeadlineOverride:
    """TEST / REHEARSAL HOOK ONLY (r10-ctl MINOR-1) — no production path sets it.

    The live rehearsal's forced-expiry leg (L2) must make ONE call's derived T short. ``q`` is the
    DISPATCHER's quantile parameter, so a client-side ``q`` cannot do that; this replaces the
    rate the client feeds :func:`derive_limits` (as a ``full_load`` rate) and, optionally, its
    margins, on the one client the driver builds for that call. Fields left None change nothing.
    """

    rate_tps: float | None = None
    margin_frac: float | None = None
    margin_s: float | None = None

    def apply(
        self, rate: dict | None, params: DeadlineParams
    ) -> tuple[dict | None, DeadlineParams]:
        from dataclasses import replace

        if self.rate_tps is not None:
            rate = {
                "rate_tps": float(self.rate_tps),
                "n": None,
                "source": "full_load",
                "age_s": None,
            }
        if self.margin_frac is not None:
            params = replace(params, margin_frac=float(self.margin_frac))
        if self.margin_s is not None:
            params = replace(params, margin_s=float(self.margin_s))
        return rate, params


def _rate_parts(rate: dict | None) -> tuple[float | None, float | None, str]:
    """(rate_tps, rate_n, source) from a grant's rate dict; anything malformed reads cold."""
    if not isinstance(rate, dict):
        return None, None, "cold"
    source = rate.get("source")
    tps = rate.get("rate_tps")
    if source not in ("full_load", "last_full_load", "seed"):
        return None, None, "cold"
    if isinstance(tps, bool) or not isinstance(tps, int | float) or tps <= 0:
        return None, None, "cold"
    n: float | None = None
    if source == "seed":
        n = None
    elif source == "full_load":
        raw_n = rate.get("n")
        n = float(raw_n) if isinstance(raw_n, int | float) and not isinstance(raw_n, bool) else None
    else:
        age = rate.get("age_s")
        if isinstance(age, int | float) and not isinstance(age, bool):
            n = -round(float(age), 1)
    return float(tps), n, str(source)


def derive_limits(
    budget: int, rate: dict | None, *, fixed_timeout_s: float, cfg: DeadlineParams
) -> Limits:
    """The read timeout for ONE attempt carrying ``budget`` output tokens. Order of rules:

    1. lever off                                    -> fixed, ``disabled`` (today, byte for byte)
    2. no usable rate (no grant rate, observe, cold) -> fixed, ``cold``
    3. budget < long_tokens or budget / rate < decode_floor_s
                                                    -> fixed, ``short_budget`` (the caller's value)
    4. otherwise T = budget / rate x (1 + margin_frac) + margin_s;
       read timeout = min(T, client ceiling); ceiling_bound = T > gateway_s.

    The budget is untouched in EVERY branch. A ceiling-bound call is sent as it is, with its
    full budget; the flag is a pre-send configuration signal (R-122-29), never a degradation.
    """
    budget = int(budget)
    fixed = float(fixed_timeout_s)
    tps, n, source = _rate_parts(rate)
    if not cfg.enabled:
        return Limits(budget, fixed, "fixed", "disabled", tps, n)
    if tps is None:
        return Limits(budget, fixed, "fixed", "cold")
    if budget < cfg.long_tokens or budget / tps < cfg.decode_floor_s:
        return Limits(budget, fixed, "fixed", "short_budget", tps, n)
    t = budget / tps * (1.0 + cfg.margin_frac) + cfg.margin_s
    bound = t > cfg.gateway_s
    return Limits(
        max_tokens=budget,
        read_timeout_s=min(t, cfg.client_ceiling_s),
        kind="derived",
        source=source,
        rate_tps=tps,
        rate_n=n,
        ceiling_bound=bound,
        ceiling_t_s=round(t, 3) if bound else None,
    )


def _suspect(deadline: dict, params: DeadlineParams) -> str:
    """The deterministic first-match hint (report-only; nothing acts on it)."""
    if deadline.get("deadline_ceiling_bound"):
        return "gateway_timeout_below_budget_at_rate"
    if deadline.get("deadline_kind") != "derived":
        return "fixed_timeout_value"
    n = deadline.get("deadline_rate_n")
    if (
        deadline.get("deadline_source") == "last_full_load"
        and isinstance(n, int | float)
        and -float(n) > params.window_s
    ):
        return "stale_rate"
    return "rate_tail_or_margin"


def breach_view(exc: BaseException, *, params: DeadlineParams | None = None) -> dict | None:
    """The timeout-configuration alert payload for ``exc``, or None when it is not a READ
    deadline breach.

    A breach is an httpx ``ReadTimeout`` carrying ``.km_deadline`` (derived or fixed), or an
    ``HTTPStatusError`` with status 408 carrying ``.km_deadline``. A WriteTimeout / ConnectTimeout
    / PoolTimeout returns None: they breach the client's constant socket phases to the LOCAL
    dispatcher, never a read deadline this module derives (an outage shape, plan outage's).
    """
    import httpx

    deadline = getattr(exc, "km_deadline", None)
    if not isinstance(deadline, dict):
        return None
    if isinstance(exc, httpx.ReadTimeout):
        breach = "client_read_timeout"
    elif isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 408:
        breach = "gateway_408"
    else:
        return None
    return {
        "breach": breach,
        **deadline,
        "suspect": _suspect(deadline, params or DeadlineParams()),
    }


def counts_toward_cap_trim(view: dict | None) -> bool:
    """R-122-28 ("B"): only a GATEWAY breach counts toward the D-IMPL-327 extract cap-trim
    reading; a derived client deadline breach is reported and alerts, never trims."""
    return view is not None and view.get("breach") == "gateway_408"
