"""The kmeval judge client (DESIGN §7; owner R-139-6: the judge REUSES the gateway alias ``km-verify``).

One OpenAI-compatible ``/chat/completions`` call per judgement, LiteLLM cache busted
(``{"cache": {"no-cache": true}}``), strict JSON parsed and validated against a pydantic model the
caller passes per rubric. Bounded by its own concurrency.

Re-sends (:meth:`JudgeClient._post`): a failure that came before any generation (connect error, 429, 529,
a quick 5xx) is sent again up to ``max_retries`` times with exponential backoff (``Retry-After`` honoured). A
send that may have been generated, and so billed, before it failed (read timeout, 408, 504, a slow 5xx or
dropped connection, a 200 whose body cannot be read) is sent again at most :data:`MAX_BILLED_RESENDS` time
per JUDGEMENT, both turns together.

Sampling and effort: no temperature is sent unless one is stated (``KMEVAL_JUDGE_TEMPERATURE``, for a
non-Claude judge): Claude Opus 5.5 / 5.6, the model behind ``km-verify``, reject any sampling parameter
with a 400. The reasoning effort is not sent either, so it is the provider's default (``medium`` on both).
Judgements are therefore not deterministic; the calibration measures their repeatability.

Thinking: those models always think, and thinking counts toward ``max_tokens`` although it is not
returned. A request states its VISIBLE answer (:attr:`JudgeRequest.max_tokens`); the client adds
:data:`THINKING_TOKENS` on top.

Stop reasons are read before the text (:func:`stop_kind`). A refusal, an answer cut off by the token limit
or a reason this code does not know gives no verdict, no second call and its own error. A failed schema
enforcement is discarded and the ORIGINAL request is sent once more. Only a reply that ended normally and is
complete, but does not fit the schema, gets the one repair turn. So a judgement takes at most two TURNS. With
the one re-send above that is at most three sends that may be billed; sends that failed before any generation
come on top. Nothing but a validated verdict is cached.

Identity: the judge id is ``"<alias>=<served model>"``. The served model is read from the gateway's
``GET /model/info`` (the alias row's ``litellm_params.model``, verbatim); when that cannot be read it
is taken from the first response's ``model`` field. A response whose ``model`` differs from the
identity (provider prefix ignored; the alias itself, which LiteLLM echoes, is no identity) is recorded
on the result (``served_model``) and in :attr:`JudgeClient.identity_drift`.

Cache: the ``judgements`` table, keyed sha256(canonical JSON of [judge_id, prompt_sha, item_id,
candidate_output, pack id]). Identical outputs get identical labels. Nothing is written after an identity
drift. ``bypass_cache=True`` (judge canaries,
DESIGN §7.3) always calls the judge and never reads or writes the cache.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sqlite3
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_core import from_json

JUDGE_ALIAS = "km-verify"
T = TypeVar("T", bound=BaseModel)

RETRY_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504, 529})
#: The gateway or the provider gave up waiting: the reply may have been generated, and billed, all the same.
TIMEOUT_STATUS = frozenset({408, 504})
#: Refused before any generation, however long the refusal took.
UNBILLED_STATUS = frozenset({409, 425, 429, 529})
#: Never reached the model, however long it took.
UNBILLED_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
#: A 5xx or a dropped connection after this many seconds may have cost a generation, so it counts as a timeout
#: (km's own client draws the same line at the same value: ``[llm.transient_retry].late_s``).
SLOW_FAILURE_S = 30.0
#: Re-sends of a send that may have been billed, per judgement (both turns). One covers a single lost reply;
#: an engine that times out twice will time out again, at full price each time.
MAX_BILLED_RESENDS = 1

#: Added to every request's visible-answer estimate for the thinking that ``max_tokens`` also counts. A
#: starting figure, not a measurement: about twice the largest visible limit a scorer asks for (8,192).
#: ``max_tokens`` is a ceiling, not a spend, and a reply that still hits it is an explicit ``cut_off``
#: error, so a figure that is too low shows. ``KMEVAL_JUDGE_THINKING_TOKENS`` lowers it for a judge that
#: does not think or has a small window.
THINKING_TOKENS = 16_000
#: The most output Claude Opus 5.5 / 5.6 accept in one request.
MODEL_MAX_OUTPUT_TOKENS = 128_000
#: Seconds without a byte before a call is given up. The reply is not streamed, so a long think is silence.
#: The Anthropic SDK allows 3,600 s for 128,000 output tokens (a planning ceiling, not a measured rate): 680
#: s for the largest request (8,192 + 16,000 tokens), over the former 600 s. A timed-out call is sent, and
#: billed, again. 1,900 s is what km's own client waits on a route that states no gateway timeout
#: (``km.common.llm.GENERATING_DEFAULT_FALLBACK_S``).
TIMEOUT_S = 1900.0
CONNECT_TIMEOUT_S = 30.0

#: Why a call that was answered gave no verdict (:attr:`JudgeResult.error_kind`).
REFUSED = "refused"
SCHEMA_FAILED = "schema_enforcement_failed"
CUT_OFF = "cut_off"
UNKNOWN_STOP = "unknown_stop"
INVALID_JSON = "invalid_json"
TRANSPORT = "transport"
#: The judge did not judge: such a result is neither a right nor a wrong answer.
NO_JUDGEMENT = frozenset({REFUSED, SCHEMA_FAILED, CUT_OFF, UNKNOWN_STOP})

_NORMAL_STOPS = frozenset({"stop", "end_turn", "stop_sequence"})
#: Order = precedence when two signals disagree.
_STOP_KINDS: tuple[tuple[str, frozenset[str]], ...] = (
    (REFUSED, frozenset({"refusal", "content_filter"})),
    (SCHEMA_FAILED, frozenset({"schema_enforcement_failed"})),
    (CUT_OFF, frozenset({"length", "max_tokens", "model_context_window_exceeded"})),
)
_KIND_ERRORS = {
    REFUSED: "the judge refused (safety filter)",
    SCHEMA_FAILED: "the judge's output did not match the schema, also when asked again"
    " (schema_enforcement_failed)",
    CUT_OFF: "the judge's answer was cut off by the token limit",
    UNKNOWN_STOP: "the judge stopped for an unknown reason",
}


def canonical_json(obj: Any) -> str:
    """Key-sorted, compact, UTF-8 JSON: the canonical form of a candidate output."""
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def cache_key(judge_id: str, prompt_sha: str, item_id: str, candidate_output: Any, scope: str = "") -> str:
    """sha256 of the canonical JSON list [judge_id, prompt_sha, item_id, candidate_output] (+ ``scope``, the
    pack id, when given: an item id reused across pack versions with different gold never hits the old
    verdict; review finding 9)."""
    parts: list[Any] = [judge_id, prompt_sha, item_id, candidate_output]
    if scope:
        parts.append(scope)
    raw = canonical_json(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _routes(base_url: str) -> tuple[str, str]:
    base = base_url.rstrip("/")
    root = base.removesuffix("/v1")
    return root + "/v1/chat/completions", root + "/model/info"


def served_model_from_model_info(body: Any, alias: str) -> str | None:
    """``litellm_params.model`` of the alias row(s) in a ``/model/info`` body, verbatim.

    None when the alias is absent, the body is unreadable, or the alias routes to more than one
    distinct model (ambiguous). Pure.
    """
    rows = body.get("data") if isinstance(body, dict) else body
    if not isinstance(rows, list):
        return None
    models: set[str] = set()
    for r in rows:
        if isinstance(r, dict) and r.get("model_name") == alias:
            params = r.get("litellm_params")
            if isinstance(params, dict) and params.get("model"):
                models.add(str(params["model"]))
    return models.pop() if len(models) == 1 else None


_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


def extract_json_text(content: str) -> str:
    """The JSON object text in a reply: code fences stripped; else the outermost ``{...}`` span."""
    m = _FENCE.match(content)
    if m:
        return m.group(1)
    s = content.strip()
    if s.startswith("{") or s.startswith("["):
        return s
    a, b = s.find("{"), s.rfind("}")
    return s[a : b + 1] if 0 <= a < b else s


def stop_reasons(data: Mapping[str, Any]) -> frozenset[str]:
    """Every stop reason a ``/chat/completions`` body states, in either vocabulary. LiteLLM maps Anthropic's
    reason to an OpenAI ``finish_reason`` and may keep the original on the choice, on its
    ``provider_specific_fields`` or on the MESSAGE's (a refusal, in v1.108.31). A non-string ``stop_reason``
    is vLLM's stop-token id: not a reason."""
    choices = data.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    message = choice.get("message")
    places = [
        choice,
        choice.get("provider_specific_fields"),
        message.get("provider_specific_fields") if isinstance(message, dict) else None,
    ]
    return frozenset(
        v
        for p in places
        if isinstance(p, dict)
        for k in ("finish_reason", "native_finish_reason", "stop_reason")
        if isinstance(v := p.get(k), str) and v
    )


def stop_kind(data: Mapping[str, Any]) -> str | None:
    """None when the reply ended normally (or states no reason), else the error kind; the worst signal wins
    and a reason this code does not know is :data:`UNKNOWN_STOP`, never success."""
    seen = stop_reasons(data) - _NORMAL_STOPS
    if not seen:
        return None
    return next((kind for kind, reasons in _STOP_KINDS if seen & reasons), UNKNOWN_STOP)


def cut_short(content: str) -> bool:
    """True when a reply is empty or is JSON that breaks off before its end.

    This is how a failed schema enforcement looks through LiteLLM v1.108.31: ``map_finish_reason`` turns the
    reason it does not know into ``stop`` and nothing keeps the original. There is no text to repair in such
    a reply."""
    text = content.strip()
    if not text:
        return True
    start = text.find("{")
    if start < 0:
        return False
    try:
        json.JSONDecoder().raw_decode(text[start:])
        return False  # a complete object, whatever follows it
    except ValueError:
        pass
    try:
        from_json(text[start:], allow_partial=True)
        return True
    except ValueError:
        return False  # malformed, not merely unfinished


class JudgeRequest(BaseModel):
    """One judgement to make. ``candidate_output`` is the canonicalised thing being judged; ``max_tokens`` is
    the estimate of the VISIBLE answer (the client adds the thinking allowance)."""

    model_config = ConfigDict(frozen=True)
    item_id: str
    prompt_sha: str
    messages: list[dict[str, str]]
    candidate_output: Any = None
    max_tokens: int = Field(default=4096, gt=0)
    bypass_cache: bool = False


@dataclass
class JudgeResult[V: BaseModel]:
    item_id: str
    ok: bool
    verdict: V | None
    judge_id: str
    cached: bool = False
    served_model: str | None = None
    repaired: bool = False
    attempts: int = 0  # HTTP attempts made (0 for a cache hit)
    usage: dict[str, Any] | None = None
    error: str | None = None
    #: why there is no verdict (:data:`NO_JUDGEMENT`, ``invalid_json`` or ``transport``); None when ``ok``
    error_kind: str | None = None
    #: every stop reason the LAST answered call stated, as received (sorted); empty = none was stated
    stop_reasons: tuple[str, ...] = ()

    @property
    def not_judged(self) -> bool:
        """The judge was asked and gave no judgement (refused, cut off, schema failed, unknown stop)."""
        return not self.ok and self.error_kind in NO_JUDGEMENT


class JudgeTransportError(RuntimeError):
    """The judge route did not answer successfully after all retries."""

    def __init__(self, msg: str, attempts: int) -> None:
        super().__init__(msg)
        self.attempts = attempts


@dataclass
class _Resends:
    """What is left of one judgement's :data:`MAX_BILLED_RESENDS`."""

    left: int = MAX_BILLED_RESENDS


@dataclass
class JudgeClient:
    """OpenAI-compatible judge client with a SQLite cache (see module doc)."""

    base_url: str
    api_key: str | None
    alias: str = JUDGE_ALIAS
    conn: sqlite3.Connection | None = None
    concurrency: int = 4
    timeout_s: float = TIMEOUT_S
    max_retries: int = 5
    backoff_s: float = 2.0
    backoff_max_s: float = 60.0
    use_response_format: bool = True
    #: None = no temperature in the request (Claude rejects one)
    temperature: float | None = None
    thinking_tokens: int = THINKING_TOKENS
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    clock: Callable[[], float] = time.monotonic
    transport: httpx.AsyncBaseTransport | None = None
    served_model: str | None = None
    identity_source: str | None = None  # "model_info" | "response"
    identity_drift: list[str] = field(default_factory=list)
    #: part of every cache key (the scorer sets the pack id); "" = unscoped
    cache_scope: str = ""
    _chat_url: str = field(init=False, repr=False)
    _info_url: str = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if self.concurrency < 1:
            raise ValueError("concurrency must be >= 1")
        if self.thinking_tokens < 0:
            raise ValueError("thinking_tokens must be >= 0")
        self._chat_url, self._info_url = _routes(self.base_url)

    # ------------------------------------------------------------------ identity

    @property
    def judge_id(self) -> str | None:
        """``"<alias>=<served model>"``, or None until the identity is known."""
        return f"{self.alias}={self.served_model}" if self.served_model else None

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def _client(self) -> httpx.AsyncClient:
        timeout = httpx.Timeout(self.timeout_s, connect=min(self.timeout_s, CONNECT_TIMEOUT_S))
        return httpx.AsyncClient(timeout=timeout, transport=self.transport)

    async def read_identity(
        self, client: httpx.AsyncClient | None = None, *, adopt: bool = True
    ) -> str | None:
        """Read the served model behind the alias from ``/model/info`` (never raises). With ``adopt=False``
        the reading is returned without becoming the identity (the end-of-batch re-check)."""
        own = client is None
        c = client or self._client()
        try:
            r = await c.get(self._info_url, headers=self._headers(), timeout=min(self.timeout_s, 15.0))
            model = served_model_from_model_info(r.json(), self.alias) if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            model = None
        finally:
            if own:
                await c.aclose()
        if model and adopt:
            self.served_model = model
            self.identity_source = "model_info"
        return model

    # ------------------------------------------------------------------ cache

    def _cache_get(self, key: str, schema: type[T]) -> T | None:
        if self.conn is None:
            return None
        row = self.conn.execute("SELECT verdict FROM judgements WHERE cache_key = ?", (key,)).fetchone()
        if row is None:
            return None
        try:
            return schema.model_validate_json(row[0])
        except ValidationError:
            return None  # a stale shape: re-judge and overwrite

    def cached(self, req: JudgeRequest, schema: type[T]) -> T | None:
        """The stored verdict of a request, or None (also while the judge's identity is not known). Sends
        nothing."""
        if self.judge_id is None:
            return None
        key = cache_key(self.judge_id, req.prompt_sha, req.item_id, req.candidate_output, self.cache_scope)
        return self._cache_get(key, schema)

    def _cache_put(self, key: str, req: JudgeRequest, judge_id: str, verdict: BaseModel, usage: Any) -> None:
        if self.conn is None:
            return
        self.conn.execute(
            "INSERT OR REPLACE INTO judgements (cache_key, judge_id, prompt_sha, verdict, usage, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                key,
                judge_id,
                req.prompt_sha,
                verdict.model_dump_json(),
                canonical_json(usage) if usage is not None else None,
                time.time(),
            ),
        )

    # ------------------------------------------------------------------ http

    def _body(
        self, messages: list[dict[str, str]], max_tokens: int, schema: type[BaseModel]
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.alias,
            "messages": messages,
            "max_tokens": min(max_tokens + self.thinking_tokens, MODEL_MAX_OUTPUT_TOKENS),
            "cache": {"no-cache": True},
        }
        if self.temperature is not None:
            body["temperature"] = self.temperature
        if self.use_response_format:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": schema.__name__,
                    "schema": schema.model_json_schema(),
                    "strict": True,
                },
            }
        return body

    async def _post(
        self, client: httpx.AsyncClient, body: dict[str, Any], resends: _Resends
    ) -> tuple[dict[str, Any], int]:
        """POST with retries (module doc, "Re-sends"); returns (response JSON, attempts). ``resends`` is the
        judgement's, shared by its turns. Raises JudgeTransportError."""
        last = ""
        for attempt in range(1, self.max_retries + 2):
            wait = min(self.backoff_max_s, self.backoff_s * 2 ** (attempt - 1))
            started = self.clock()
            try:
                r = await client.post(self._chat_url, json=body, headers=self._headers())
            except httpx.TransportError as e:
                last = f"transport: {type(e).__name__}"
                slow = self.clock() - started >= SLOW_FAILURE_S
                billed = isinstance(e, httpx.ReadTimeout) or (slow and not isinstance(e, UNBILLED_ERRORS))
            else:
                billed = True  # a 200 whose body cannot be read was generated
                if r.status_code == 200:
                    try:
                        data = r.json()
                    except ValueError:
                        last = "200 with a non-JSON body"
                    else:
                        if isinstance(data, dict):
                            return data, attempt
                        last = "200 with a non-object body"
                elif r.status_code in RETRY_STATUS:
                    last = f"HTTP {r.status_code}"
                    slow = self.clock() - started >= SLOW_FAILURE_S
                    unbilled = r.status_code in UNBILLED_STATUS
                    billed = r.status_code in TIMEOUT_STATUS or (slow and not unbilled)
                    ra = r.headers.get("retry-after")
                    if ra:
                        try:
                            wait = min(self.backoff_max_s, max(wait, float(ra)))
                        except ValueError:
                            pass
                else:
                    raise JudgeTransportError(f"HTTP {r.status_code} (not retried)", attempt)
            if attempt <= self.max_retries:
                if billed:
                    if resends.left <= 0:
                        raise JudgeTransportError(
                            f"gave up after {attempt} attempts: {last} (it may have been billed, so it is not"
                            " sent again)",
                            attempt,
                        )
                    resends.left -= 1
                await self.sleep(wait)
        raise JudgeTransportError(
            f"gave up after {self.max_retries + 1} attempts: {last}", self.max_retries + 1
        )

    def _note_model(self, data: dict[str, Any]) -> str | None:
        model = data.get("model")
        model = str(model) if model else None
        if model == self.alias:
            # LiteLLM echoes the requested alias in ``model``: that names no engine, so it is neither an
            # identity nor a drift (the identity stays the /model/info reading).
            return model
        if model and self.served_model is None:
            self.served_model = model
            self.identity_source = "response"
        elif (
            model
            and self.served_model
            and _bare(model) != _bare(self.served_model)
            and model not in self.identity_drift
        ):
            self.identity_drift.append(model)
        return model

    # ------------------------------------------------------------------ judge

    async def ajudge(
        self, req: JudgeRequest, schema: type[T], client: httpx.AsyncClient | None = None
    ) -> JudgeResult[T]:
        """Make (or fetch from cache) one judgement. Never raises for a model/transport failure:
        the result carries ``ok=False`` and ``error``."""
        own = client is None
        c = client or self._client()
        try:
            return await self._ajudge(req, schema, c)
        finally:
            if own:
                await c.aclose()

    async def _ajudge(self, req: JudgeRequest, schema: type[T], client: httpx.AsyncClient) -> JudgeResult[T]:
        jid = self.judge_id
        key = (
            cache_key(jid, req.prompt_sha, req.item_id, req.candidate_output, self.cache_scope)
            if jid
            else None
        )
        if key is not None and not req.bypass_cache:
            hit = self._cache_get(key, schema)
            if hit is not None:
                return JudgeResult(
                    req.item_id, True, hit, jid or "", cached=True, served_model=self.served_model
                )
        messages = list(req.messages)
        attempts = 0
        usage: dict[str, Any] | None = None
        served: str | None = None
        repaired = False
        resends = _Resends()
        stops: tuple[str, ...] = ()

        def failed(kind: str, error: str) -> JudgeResult[T]:
            return JudgeResult(
                req.item_id,
                False,
                None,
                self.judge_id or "",
                served_model=served,
                repaired=repaired,
                attempts=attempts,
                usage=usage,
                error=error,
                error_kind=kind,
                stop_reasons=stops,
            )

        for last in (False, True):  # the answer, then at most one more turn (the request again, or a repair)
            try:
                data, n = await self._post(client, self._body(messages, req.max_tokens, schema), resends)
            except JudgeTransportError as e:
                attempts += e.attempts
                stops = ()
                return failed(TRANSPORT, str(e))
            attempts += n
            served = self._note_model(data)
            u = data.get("usage")
            if isinstance(u, dict):
                usage = _sum_usage(usage, u)
            content = _content(data)
            kind = stop_kind(data)
            stops = tuple(sorted(stop_reasons(data)))
            verdict: T | None = None
            bad: ValidationError | None = None
            if kind is None:
                try:
                    verdict = schema.model_validate_json(extract_json_text(content))
                except ValidationError as e:
                    bad = e
                    if self.use_response_format and cut_short(content):
                        kind = SCHEMA_FAILED
            if kind == SCHEMA_FAILED and not last:
                messages = list(req.messages)  # the original request; the broken text is never sent back
                continue
            if kind is not None:
                reasons = ", ".join(sorted(stop_reasons(data) - _NORMAL_STOPS))
                detail = f" [{reasons[:80]}]" if kind == UNKNOWN_STOP else ""
                return failed(kind, _KIND_ERRORS[kind] + detail)
            if verdict is None:
                assert bad is not None
                if last:
                    return failed(INVALID_JSON, f"invalid judge JSON: {bad.error_count()} error(s)")
                repaired = True
                messages = [
                    *messages,
                    {"role": "assistant", "content": content},
                    {
                        "role": "user",
                        "content": "Your reply was not valid JSON for the required schema "
                        f"({_short_errors(bad)}). Reply with ONLY the corrected JSON object.",
                    },
                ]
                continue
            jid = self.judge_id or ""
            # After an identity drift no judgement is cached any more: a verdict made by another model must
            # never be served later under this judge id (the scoring records the drift; compare refuses it).
            if not req.bypass_cache and not self.identity_drift:
                self._cache_put(
                    cache_key(jid, req.prompt_sha, req.item_id, req.candidate_output, self.cache_scope),
                    req,
                    jid,
                    verdict,
                    usage,
                )
            return JudgeResult(
                req.item_id,
                True,
                verdict,
                jid,
                served_model=served,
                repaired=repaired,
                attempts=attempts,
                usage=usage,
                stop_reasons=stops,
            )
        raise AssertionError("unreachable: the second call always returns")

    async def ajudge_many(self, reqs: Sequence[JudgeRequest], schema: type[T]) -> list[JudgeResult[T]]:
        """Judge many requests at :attr:`concurrency`; results in request order.

        The identity is read first; if ``/model/info`` cannot give it, the first request runs alone so
        its response fixes the identity before any cache key is formed.
        """
        async with self._client() as client:
            if self.served_model is None:
                await self.read_identity(client)
            out: list[JudgeResult[T] | None] = [None] * len(reqs)
            start = 0
            if self.served_model is None and reqs:
                out[0] = await self._ajudge(reqs[0], schema, client)
                start = 1
            sem = asyncio.Semaphore(self.concurrency)

            async def one(i: int) -> None:
                async with sem:
                    out[i] = await self._ajudge(reqs[i], schema, client)

            await asyncio.gather(*(one(i) for i in range(start, len(reqs))))
            # LiteLLM echoes the alias in every response, so per-response drift detection sees nothing; the
            # identity is re-read once the batch is done and an engine change behind the alias is a drift
            # (review p6 MINOR-3).
            if self.identity_source == "model_info" and self.served_model and reqs:
                now = await self.read_identity(client, adopt=False)
                if now and _bare(now) != _bare(self.served_model) and now not in self.identity_drift:
                    self.identity_drift.append(now)
        return [r for r in out if r is not None]

    def judge_many(self, reqs: Sequence[JudgeRequest], schema: type[T]) -> list[JudgeResult[T]]:
        """Synchronous wrapper of :meth:`ajudge_many` (not callable from inside a running loop)."""
        return asyncio.run(self.ajudge_many(reqs, schema))


def _bare(model: str) -> str:
    """A model id without its LiteLLM provider prefix (``anthropic/x`` -> ``x``)."""
    return model.rsplit("/", 1)[-1]


def _content(data: dict[str, Any]) -> str:
    try:
        c = data["choices"][0]["message"].get("content")
    except (KeyError, IndexError, TypeError, AttributeError):
        return ""
    return c if isinstance(c, str) else ""


def _sum_usage(acc: dict[str, Any] | None, u: dict[str, Any]) -> dict[str, Any]:
    out = dict(acc or {})
    for k, v in u.items():
        if isinstance(v, int | float) and not isinstance(v, bool):
            out[k] = out.get(k, 0) + v
    return out


def _short_errors(e: ValidationError) -> str:
    """Error locations and types only (never the input values, which may carry corpus text)."""
    parts = [f"{'.'.join(str(x) for x in err['loc']) or '<root>'}: {err['type']}" for err in e.errors()[:5]]
    return "; ".join(parts)


def judge_from_env(env: Mapping[str, str] | None = None, *, scope: str = "") -> JudgeClient | None:
    """THE judge wiring convention for every judged suite (extract, generate; adjudication needs no judge).
    None when ``KMEVAL_JUDGE_BASE_URL`` is unset:

    - ``KMEVAL_JUDGE_BASE_URL``: the OpenAI-compatible gateway base URL;
    - ``KMEVAL_JUDGE_API_KEY``, or ``KMEVAL_JUDGE_KEY_FILE`` (a key file readable by the service user);
    - ``KMEVAL_JUDGE_ALIAS`` (default ``km-verify``, R-139-6), ``KMEVAL_JUDGE_CONCURRENCY`` (default 4);
    - ``KMEVAL_DB``: the kmeval SQLite store whose ``judgements`` table is the judge cache;
    - ``KMEVAL_JUDGE_TEMPERATURE`` (unset = none is sent; only for a judge that takes one, never Claude) and
      ``KMEVAL_JUDGE_THINKING_TOKENS`` (default :data:`THINKING_TOKENS`; 0 for a judge that does not think);
    - ``KMEVAL_JUDGE_CACHE_SALT`` (calibration only): a separate cache namespace (fresh judgements).

    ``scope`` (the pack id) goes into every cache key.
    """
    import os
    from pathlib import Path

    e = dict(os.environ) if env is None else dict(env)
    base = e.get("KMEVAL_JUDGE_BASE_URL")
    if not base:
        return None
    key: str | None = e.get("KMEVAL_JUDGE_API_KEY") or None
    kf = e.get("KMEVAL_JUDGE_KEY_FILE")
    if not key and kf:
        key = Path(kf).read_text(encoding="utf-8").strip() or None
    conn = None
    if e.get("KMEVAL_DB"):
        from kmeval import db

        conn = db.connect(e["KMEVAL_DB"])
    return JudgeClient(
        base_url=base,
        api_key=key,
        alias=e.get("KMEVAL_JUDGE_ALIAS") or JUDGE_ALIAS,
        conn=conn,
        concurrency=int(e.get("KMEVAL_JUDGE_CONCURRENCY") or 4),
        temperature=float(e["KMEVAL_JUDGE_TEMPERATURE"]) if e.get("KMEVAL_JUDGE_TEMPERATURE") else None,
        thinking_tokens=int(e.get("KMEVAL_JUDGE_THINKING_TOKENS") or THINKING_TOKENS),
        # KMEVAL_JUDGE_CACHE_SALT (calibration only: judge repeatability with the cache off, DESIGN §7.3)
        # gives the scoring its own cache namespace: every judgement is made afresh, apart from the run's.
        cache_scope=scope
        + (f"|salt={e['KMEVAL_JUDGE_CACHE_SALT']}" if e.get("KMEVAL_JUDGE_CACHE_SALT") else ""),
    )
